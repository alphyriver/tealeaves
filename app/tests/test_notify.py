"""What the reminder sends, and through what (#593): every service that can be used, each as the library writes it, caught before it
leaves. The addresses are made up."""
import json
import logging
import re
import signal
import socket
import subprocess
import sys
import threading
import time
import zlib
from pathlib import Path
from urllib.parse import unquote_plus

import pytest

pytest.importorskip("apprise")
import requests  # noqa: E402

from tealeaves import notify  # noqa: E402

LINK = "https://tea.example.com/follow-ups/next"
SECRET = "qwertyuiopasdfghjklzxcvbnmqwerty"
JWT = ".".join(("a" * 36, "b" * 100, "c" * 43))  # how Home Assistant writes one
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
    assert notify._send(address, 3, False, LINK) == notify.SENT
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
        notify._send(SERVICES["ntfy"][0], "Ines wrote", False, LINK)
    assert not caught["sent"]


@pytest.mark.parametrize("status, headers", [(401, {}), (404, {}), (500, {}), (301, {"Location": "https://elsewhere.example/"}), (307, {"Location": "https://elsewhere.example/"})])
def test_an_answer_that_isnt_a_yes_is_a_no_and_a_redirect_isnt_followed(caught, caplog, status, headers):
    caught.update(status=status, headers=headers, body="a secret page of the home network")
    caplog.set_level(logging.DEBUG)
    for scheme in ("ntfy", "gotify", "json", "hassio"):
        caught["sent"].clear()
        assert notify._send(SERVICES[scheme][0], 3, False, LINK) == notify.REFUSED
        assert len(caught["sent"]) == 1
    assert caplog.text == ""


@pytest.mark.parametrize("error", [requests.ConnectionError("https://me:secret@ntfy.example"), requests.Timeout("slow"), requests.exceptions.SSLError("no")])
def test_no_answer(caught, caplog, error):
    caught["error"] = error
    caplog.set_level(logging.DEBUG)
    assert notify._send(SERVICES["ntfy"][0], 3, False, LINK) == notify.NO_ANSWER and caplog.text == ""


def test_an_error_inside_the_library_says_nothing(caught, caplog):
    caught["error"] = RuntimeError("https://me:secret@ntfy.example")
    assert notify._send(SERVICES["ntfy"][0], 3, False, LINK) == notify.REFUSED and "secret" not in caplog.text


@pytest.mark.parametrize("address", ["syslog://", "dbus://", "windows://", "macosx://", "gnome://", "growl://127.0.0.1", "lp://printer", "file:///etc/passwd", "https://x.example",
                                     "matrixs://me:pass@matrix.example/#room", "http://ntfy.sh/topic", "xyz", "", "ntfy", "ntfys://[::1", "ntfys://a.example/b\nc",
                                     "ntfys://a.example/" + "b" * 1000, "gotifys://gotify.example", "tgram://123456789:abcdefg_hijklmnop/"])
def test_what_cant_be_used_is_refused_without_repeating_it(address):
    with pytest.raises(ValueError) as e:
        notify.name(address)
    assert ":pass" not in str(e.value) and "example" not in str(e.value)


@pytest.mark.parametrize("option", ["verify=no", "redirect=yes", "template=/etc/passwd", "attach=/etc/passwd", "image=yes", "avatar_url=https://x.example/a.png", "rto=9999",
                                    "+X-Header=1", "-get=1", ":key=1", "overflow=split", "store=yes", "pgp=sign", "bcc=x@y.example", "VERIFY=no", "%76erify=no", "to=me;verify=no", "#?verify=no", "#?template=/etc/passwd"])
def test_an_option_that_isnt_on_the_list_is_refused(option):
    """Some read a file, switch a check off or send more."""
    for address in ("ntfys://ntfy.example/topic?", "ntfys://ntfy.example/topic?priority=high&", "ntfys://ntfy.example/topic#?"):
        with pytest.raises(ValueError, match="only these options"):
            notify.name(address + option)
    assert notify.name("ntfys://ntfy.example/topic?priority=high&tags=tea") == "ntfy"


def test_the_addresses_in_the_guide_work():
    from pathlib import Path
    guide = (Path(__file__).resolve().parents[2] / "docs" / "guides" / "reminder.md").read_text()
    rows = [[cell.strip() for cell in line.strip("|").split("|")] for line in guide.splitlines() if "://" in line and line.startswith("| ") and not line.startswith("| **")]
    real = {"webhook-id": "4174216298", "webhook-token": SECRET, "user-key": "u" * 30, "app-token": "t" * 30, "token-a": "T1JJ3T3L2", "token-b": "A1BRTD4JD",
            "token-c": "c" * 24, "bot-token": "123456789:" + "b" * 17, "chat-id": "12315544", "access-token": JWT}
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
    assert notify._send(address, 3, False, LINK) == notify.SENT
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
    assert notify._send(address, 3, False, LINK) == notify.REFUSED
    assert notify._send("mailto://me:x@localhost:1/?from=tea@home.example&to=me@home.example", 3, False, LINK) == notify.NO_ANSWER
    assert SECRET not in caplog.text


@pytest.mark.parametrize("address, says", [
    ("ntfys://ntfy.example/mine/other", "more than one"), ("nclouds://me:x@nc.example/all", "more than one"), ("nclouds://me:x@nc.example/%23team", "more than one"),
    ("mailtos://me:x@mail.example/?from=tea@home.example&to=a@home.example,b@home.example", "more than one"),
    (f"hassios://ha.example/{JWT}/light.turn_off", "begins with notify"),
    ("mailtos://me:x@mail.example/?from=tea@home.example&to=a@home.example&mode=insecure", "can't be used with mailtos")])
def test_it_goes_to_one_and_nothing_is_read_or_switched_on_the_way(address, says):
    with pytest.raises(ValueError, match=says):
        notify.name(address)


def test_a_part_of_a_password_isnt_repeated():
    with pytest.raises(ValueError) as e:
        notify.name("ntfys://me:one?twotwo@ntfy.example/topic")
    assert "twotwo" not in str(e.value) and "%3F" in str(e.value)


@pytest.fixture()
def service():
    """A service at home on a real socket. how: what it does with each connection once it has the whole request."""
    got = {"how": None, "calls": []}
    server = socket.create_server(("127.0.0.1", 0))

    def run():
        while True:
            try:
                c, _ = server.accept()
            except OSError:
                return
            with c:
                said = b""
                while b"\r\n\r\n" not in said or len(said.split(b"\r\n\r\n", 1)[1]) < int(re.search(rb"(?i)content-length: (\d+)", said)[1]):
                    said += c.recv(9999)
                got["calls"].append(said.decode())
                try:
                    got["how"](c)
                except OSError:
                    pass
    threading.Thread(target=run, daemon=True).start()
    got["address"] = f"ntfy://me:{SECRET}@127.0.0.1:{server.getsockname()[1]}/topic"
    yield got
    server.close()


YES = b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\n{}"


def test_it_is_sent_by_a_process_that_gets_nothing_else(service, monkeypatch, caplog):
    monkeypatch.setenv("DATABASE_URL", "postgresql://x:y@z/w")
    run, ran = notify.subprocess.run, []
    monkeypatch.setattr(notify.subprocess, "run", lambda *a, **more: ran.append((a, more)) or run(*a, **more))
    service["how"] = lambda c: c.sendall(YES)
    assert notify.send(service["address"], 3, False, LINK) == notify.SENT
    assert len(service["calls"]) == 1 and "3 things to follow up on" in service["calls"][0] and LINK in service["calls"][0]
    (args,), more = ran[0]
    assert SECRET not in " ".join(args) and SECRET not in str(more["env"]) and "DATABASE_URL" not in more["env"]
    service["how"] = lambda c: c.sendall(b"HTTP/1.1 403 No\r\nContent-Length: 0\r\n\r\n")
    assert notify.send(service["address"], 3, False, LINK) == notify.REFUSED
    assert notify.send("ntfy://127.0.0.1:1/topic", 3, False, LINK) == notify.NO_ANSWER
    assert caplog.text == ""


def test_a_service_that_answers_bit_by_bit_is_left_after_a_minute(service, monkeypatch):
    def slowly(c):
        for _ in range(60):
            c.sendall(b"H")
            time.sleep(0.5)
    service["how"] = slowly
    monkeypatch.setattr(notify, "MOST_S", 4)
    began = time.monotonic()
    assert notify.send(service["address"], 3, False, LINK) == notify.UNCLEAR and time.monotonic() - began < 8


@pytest.mark.parametrize("how", [lambda c: time.sleep(3), lambda c: None], ids=["says nothing", "hangs up"])
def test_what_was_handed_over_without_an_answer_may_have_arrived(service, monkeypatch, how):
    monkeypatch.setattr(notify, "READ_S", 1)
    service["how"] = how
    assert notify._send(service["address"], 3, False, LINK) == notify.UNCLEAR


@pytest.mark.parametrize("scheme", SERVICES)
def test_a_proxy_that_waited_in_vain_may_have_handed_it_on(caught, scheme):
    caught["status"] = 504
    assert notify._send(SERVICES[scheme][0], 3, False, LINK) == notify.UNCLEAR and len(caught["sent"]) == 1
    caught["status"] = 502  # it says this also when the service is down
    assert notify._send(SERVICES[scheme][0], 3, False, LINK) == notify.REFUSED


def test_no_memory_left_for_an_answer_means_that_it_may_have_arrived(caught, caplog):
    caught["error"] = MemoryError()
    assert notify._send(SERVICES["gotify"][0], 3, False, LINK) == notify.UNCLEAR and caplog.text == ""


def test_an_answer_without_end_or_that_unpacks_to_gigabytes_may_have_arrived(service):
    packed = zlib.compressobj(9, zlib.DEFLATED, 31)
    bomb = b"".join(packed.compress(bytes(1 << 20)) for _ in range(1100)) + packed.flush()
    service["how"] = lambda c: c.sendall(b"HTTP/1.1 200 OK\r\nContent-Encoding: gzip\r\nContent-Length: %d\r\n\r\n" % len(bomb) + bomb)
    assert notify.send(service["address"], 3, False, LINK) == notify.UNCLEAR and len(service["calls"]) == 1

    def endless(c):
        c.sendall(b"HTTP/1.1 200 OK\r\n\r\n")
        while True:
            c.sendall(bytes(1 << 20))
    service["how"] = endless
    assert notify.send(service["address"], 3, False, LINK) == notify.UNCLEAR and len(service["calls"]) == 2


def test_it_ends_by_itself_when_whoever_started_it_is_gone(service):
    service["how"] = lambda c: time.sleep(20)
    began = time.monotonic()
    code = "import runpy, signal; alarm = signal.alarm; signal.alarm = lambda s: alarm(2); runpy.run_module('tealeaves.notify', run_name='__main__')"
    alone = subprocess.run([sys.executable, "-c", code], input=json.dumps([service["address"], 3, False, LINK]).encode(), timeout=15,
                           capture_output=True, cwd=Path(notify.__file__).parents[1])
    assert alone.returncode == -signal.SIGALRM and time.monotonic() - began < 10


def test_a_certificate_that_nobody_knows_is_a_no(caught):
    caught["error"] = requests.exceptions.SSLError("[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed: self-signed certificate")
    assert notify._send(SERVICES["ntfy"][0], 3, False, LINK) == notify.REFUSED
