"""What the reminder sends, and through what (#593): every service that can be used, each as the library writes it, caught before it
leaves. The addresses are made up."""
import json
import logging
import re
import socket
import threading
from urllib.parse import unquote_plus

import pytest

pytest.importorskip("apprise")
import requests  # noqa: E402

from tealeaves import notify  # noqa: E402

LINK = "https://tea.example.com/follow-ups/next"
SECRET = "qwertyuiopasdfghjklzxcvbnmqwerty"
# An address for each service, and what it answers when it took the message
SERVICES = {
    "apprise": ("apprises://a.example/" + SECRET, {}), "bark": ("barks://bark.example/" + SECRET, {}),
    "json": ("jsons://h.example/" + SECRET, {}), "discord": ("discord://4174216298/" + SECRET, {}),
    "gchat": ("gchat://space/key/" + SECRET, {}), "gotify": ("gotifys://gotify.example/" + SECRET, {}),
    "hassio": ("hassios://ha.example/" + SECRET, {}), "join": ("join://" + SECRET + "/device", {}), "line": ("line://" + SECRET + "/someone", {}),
    "mmost": ("mmosts://mm.example/" + SECRET[:26], {}), "ncloud": (f"nclouds://me:{SECRET}@nc.example/me", {}),
    "nctalk": (f"nctalks://me:{SECRET}@nc.example/room", {}), "ntfy": (f"ntfys://me:{SECRET}@ntfy.example/topic", {}),
    "prowl": ("prowl://" + "a1" * 20, {}), "pbul": ("pbul://o." + SECRET, {}), "pover": ("pover://" + "u" * 30 + "@" + "t" * 30, {}),
    "rocket": (f"rockets://me:{SECRET}@rc.example/#room", {"status": "success", "success": True, "data": {"authToken": "x", "userId": "y"}}),
    "signal": ("signals://signal.example/+15555550100/+15555550101", {}), "spush": ("spush://" + SECRET[:10], {}),
    "slack": ("slack://T1JJ3T3L2/A1BRTD4JD/TIiajkdnlazkcOXrIdevi7FQ/#general", "ok"), "tgram": ("tgram://123456789:abcdefg_hijklmnop/12315544/", {"ok": True}),
    "threema": ("threema://*GATEWAY@abcdef0123456789/ABCD1234", {}), "wxteams": ("wxteams://" + "a" * 80, {}),
    "workflows": ("workflows://w.example:443/flow/" + SECRET, {}), "zulip": ("zulip://bot@org/" + "a" * 32 + "/stream", {})}


@pytest.fixture()
def caught(monkeypatch):
    """Every request that would leave, as (method, address, headers, body, what goes with it), and what it gets."""
    sent = []
    sent_back = {"status": 200, "body": {}, "error": None}

    def send(self, request, **more):
        sent.append((request.method, request.url, dict(request.headers), request.body, more))
        if sent_back["error"]:
            raise sent_back["error"]
        r = requests.Response()
        r.status_code, r.url, r.request = sent_back["status"], request.url, request
        r._content = sent_back["body"].encode() if isinstance(sent_back["body"], str) else json.dumps(sent_back["body"]).encode()
        r.headers.update(sent_back.get("headers", {}))
        return r
    monkeypatch.setattr(requests.Session, "send", send)
    sent_back["sent"] = sent
    return sent_back


@pytest.mark.parametrize("scheme", SERVICES)
def test_it_holds_the_number_the_link_and_nothing_else(caught, scheme, caplog):
    address, caught["body"] = SERVICES[scheme]
    caplog.set_level(logging.DEBUG)
    assert notify.name(address) == notify.SERVICES[scheme][2] and not caught["sent"]
    assert notify.send(address, 3, False, LINK) == notify.SENT
    whole = ""
    for _method, url, headers, body, more in caught["sent"]:
        whole += " ".join((url, *headers.values(), body.decode() if isinstance(body, bytes) else body or "")) + "\n"
        assert more["allow_redirects"] is False and more["verify"] is not False and more["timeout"]
    plain = unquote_plus(whole)
    assert "3 things to follow up on" in plain and LINK in plain
    assert not re.search(r"apprise|github|caronc|\.png|image_url\W+http", plain.replace("X-Apprise", "").replace("/apprise", ""), re.I) or scheme == "apprise"
    assert caplog.text == ""


def test_every_service_has_been_looked_at():
    """A new one needs its address above, so that what it sends is read."""
    assert {notify.SERVICES[s][0] for s in SERVICES} | {"email"} == {module for module, _, _ in notify.SERVICES.values()}


@pytest.mark.parametrize("number, due, says", [(1, False, "1 thing to follow up on"), (2, False, "2 things to follow up on"), (0, False, "0 things to follow up on"),
                                               (1, True, "1 thing is due today"), (2, True, "2 things are due today")])
def test_the_words(number, due, says):
    assert notify.words(number, due) == says


def test_only_a_number_can_be_sent(caught):
    with pytest.raises(ValueError):
        notify.send(SERVICES["ntfy"][0], "Ines wrote", False, LINK)
    assert not caught["sent"]


@pytest.mark.parametrize("status, headers", [(401, {}), (404, {}), (500, {}), (301, {"Location": "https://elsewhere.example/"}), (307, {"Location": "https://elsewhere.example/"})])
def test_an_answer_that_isnt_a_yes_is_a_no_and_a_redirect_isnt_followed(caught, caplog, status, headers):
    caught.update(status=status, headers=headers, body="a secret page of the home network")
    caplog.set_level(logging.DEBUG)
    for scheme in ("ntfy", "gotify", "json", "hassio"):
        caught["sent"].clear()
        assert notify.send(SERVICES[scheme][0], 3, False, LINK) == notify.REFUSED
        assert len(caught["sent"]) == 1
    assert caplog.text == ""


@pytest.mark.parametrize("error", [requests.ConnectionError("https://me:secret@ntfy.example"), requests.Timeout("slow"), requests.exceptions.SSLError("no")])
def test_no_answer(caught, caplog, error):
    caught["error"] = error
    caplog.set_level(logging.DEBUG)
    assert notify.send(SERVICES["ntfy"][0], 3, False, LINK) == notify.NO_ANSWER and caplog.text == ""


def test_an_error_inside_the_library_says_nothing(caught, caplog):
    caught["error"] = RuntimeError("https://me:secret@ntfy.example")
    assert notify.send(SERVICES["ntfy"][0], 3, False, LINK) == notify.REFUSED and "secret" not in caplog.text


@pytest.mark.parametrize("address", ["syslog://", "dbus://", "windows://", "macosx://", "gnome://", "growl://127.0.0.1", "lp://printer", "file:///etc/passwd", "https://x.example",
                                     "matrixs://me:pass@matrix.example/#room", "http://ntfy.sh/topic", "xyz", "", "ntfy", "ntfys://[::1", "ntfys://a.example/b\nc",
                                     "ntfys://a.example/" + "b" * 1000, "gotifys://gotify.example", "tgram://123456789:abcdefg_hijklmnop/"])
def test_what_cant_be_used_is_refused_without_repeating_it(address):
    with pytest.raises(ValueError) as e:
        notify.name(address)
    assert "pass" not in str(e.value) and "example" not in str(e.value)


@pytest.mark.parametrize("option", ["verify=no", "redirect=yes", "template=/etc/passwd", "attach=/etc/passwd", "image=yes", "avatar_url=https://x.example/a.png", "rto=9999",
                                    "+X-Header=1", "-get=1", ":key=1", "overflow=split", "store=yes", "pgp=sign", "bcc=x@y.example", "VERIFY=no", "%76erify=no"])
def test_an_option_that_isnt_on_the_list_is_refused(option):
    """Some read a file, switch a check off or send more."""
    for address in ("ntfys://ntfy.example/topic?", "ntfys://ntfy.example/topic?priority=high&"):
        with pytest.raises(ValueError, match="can't be used here"):
            notify.name(address + option)
    assert notify.name("ntfys://ntfy.example/topic?priority=high&tags=tea") == "ntfy"


def test_the_addresses_in_the_guide_work():
    from pathlib import Path
    guide = (Path(__file__).resolve().parents[2] / "docs" / "guides" / "reminder.md").read_text()
    rows = [[cell.strip() for cell in line.strip("|").split("|")] for line in guide.splitlines() if "://" in line and line.startswith("| ") and not line.startswith("| **")]
    real = {"webhook-id": "4174216298", "webhook-token": SECRET, "user-key": "u" * 30, "app-token": "t" * 30, "token-a": "T1JJ3T3L2", "token-b": "A1BRTD4JD",
            "token-c": "TIiajkdnlazkcOXrIdevi7FQ", "bot-token": "123456789:abcdefg_hijklmnop", "chat-id": "12315544", "access-token": "a" * 40}
    for service, _, address, _ in rows:
        address = re.search("`([^`]+://[^`]+)`", address)[1]
        for part, value in real.items():
            address = address.replace(part, value)
        assert notify.name(address).startswith(service), address
    named = guide.split("These work too:")[1].split("tealeaves sends")[0]
    for name in {name for _, _, name in notify.SERVICES.values()}:
        assert name.split(" (")[0].replace("JSON webhook", "a webhook that takes JSON").replace("Telegram bot", "| Telegram |") in guide, (name, named)
    assert set(re.findall("`([a-z]+)`", guide.split("**Only some options**")[1].split("\n")[0])) == notify.OPTIONS


def test_the_librarys_other_ways_in_are_closed():
    """Only the classes named here are used, so a plugin that a new version brings, or a file that lies about, never is."""
    for module, cls, _ in notify.SERVICES.values():
        source = __import__(f"apprise.plugins.{module}", fromlist=[cls])
        assert getattr(source, cls).__module__.startswith("apprise.plugins.")
    from pathlib import Path
    text = Path(notify.__file__).read_text()
    assert "Apprise(" not in text.replace("NotifyApprise", "") and "AppriseConfig" not in text and "plugin_paths" not in text


@pytest.fixture()
def mail():
    """A mail server that takes one message, or turns the password down."""
    got = {"said": "", "password": True}
    server = socket.create_server(("127.0.0.1", 0))

    def run():
        c, _ = server.accept()
        with c, c.makefile("rwb") as f:
            def say(line):
                f.write(line.encode() + b"\r\n")
                f.flush()
            say("220 mail.example")
            data = False
            for raw in f:
                line = raw.decode()
                got["said"] += line
                if data:
                    if line == ".\r\n":
                        data = False
                        say("250 taken")
                elif line.upper().startswith("EHLO"):
                    say("250-mail.example\r\n250 AUTH PLAIN LOGIN")
                elif line.upper().startswith("AUTH"):
                    say("235 yes" if got["password"] else "535 5.7.8 Authentication credentials invalid")
                elif line.upper().startswith("DATA"):
                    data = True
                    say("354 go on")
                elif line.upper().startswith("QUIT"):
                    return say("221 bye")
                else:
                    say("250 ok")
    threading.Thread(target=run, daemon=True).start()
    got["port"] = server.getsockname()[1]
    yield got
    server.close()


def test_an_email_holds_the_same(mail, caplog):
    caplog.set_level(logging.DEBUG)
    address = f"mailto://me:{SECRET}@localhost:{mail['port']}/?from=tea@home.example&to=me@home.example"
    assert notify.name(address) == "Email"
    assert notify.send(address, 3, False, LINK) == notify.SENT
    import email
    from email import policy
    m = email.message_from_string(mail["said"].split("data\r\n")[1].split("\r\n.\r\n")[0], policy=policy.default)
    assert m["Subject"] == "3 things to follow up on" and m["To"] == "me@home.example" and "tea@home.example" in m["From"]
    body = m.get_body(("plain", "html"))
    assert LINK in body.get_content() and not re.search("apprise|github|<img", mail["said"], re.I)
    assert caplog.text == ""


def test_a_mail_server_that_says_no(mail, caplog):
    mail["password"] = False
    address = f"mailto://me:{SECRET}@localhost:{mail['port']}/?from=tea@home.example&to=me@home.example"
    assert notify.send(address, 3, False, LINK) == notify.REFUSED
    assert notify.send("mailto://me:x@localhost:1/?from=tea@home.example&to=me@home.example", 3, False, LINK) == notify.NO_ANSWER
    assert SECRET not in caplog.text
