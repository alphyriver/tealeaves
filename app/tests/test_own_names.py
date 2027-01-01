"""Your own names, from an export's account information and the connected Telegram account, become Self without a setting,
and the placeholder "Me" is no name (#548). Made-up names and numbers only. The tests with conn need DATABASE_URL."""
import asyncio
import io
import json
import re
import time
import zipfile
from datetime import datetime, timezone
from types import SimpleNamespace

import httpx
import pytest
from cryptography.fernet import Fernet

from tealeaves import chats, check_jobs, db, importer_service, people_merge, telegram_account as tg
from tealeaves import config as cfg
from tealeaves.analysis import llm_jobs
from tealeaves.api.pages import imports
from tealeaves.importers import telegram_api, telegram_desktop, telegram_html
from tealeaves.privacy import forget, gate, names_train, own_names
from tealeaves.privacy.anonymiser import Anonymiser, Keyring
from test_beside_other_scripts import _anon, _person, needs_db
from test_cov_html_import import _msg as _html, _page, _write
from test_error_states import _client, _flat

pytestmark = needs_db
ACCOUNT = {"user_id": 11, "first_name": "Zephyrine", "last_name": "Quillfeather", "username": "@zquill", "phone_number": "+65 0000 0000"}
TEXT = "Thanks Zephyrine Quillfeather, ask zephyrine or @zquill. Tell me."
CLEAN = "Thanks Self, ask Self or Self. Tell me."


@pytest.fixture(autouse=True)
def _key(monkeypatch):
    key = Keyring(Fernet.generate_key().decode())
    monkeypatch.setattr(Keyring, "load", classmethod(lambda _cls: key))


def _message(n, sender, name, text="see you there"):
    return {"id": n, "type": "message", "date": f"2026-03-01T10:0{n}:00", "date_unixtime": str(1772330400 + n), "from": name,
            "from_id": f"user{sender}", "text": text}


def _chat(cid=22, name="Orlan Vask", owner=11):
    return {"type": "personal_chat", "id": cid, "name": name,
            "messages": [_message(1, owner, "Zephyrine Quillfeather"), _message(2, cid, name, "fine by me")]}


def _export(tmp_path, account=ACCOUNT, name="result.json", **chat):
    path = tmp_path / name
    data = {"about": "x", "personal_information": account, "chats": {"list": [_chat(**chat)]}} if account else _chat(**chat)
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return path


def _import(conn, path):
    return telegram_desktop.import_file(conn, path, cfg.Config(cfg.DEFAULTS))


def _clean(conn, text=TEXT):
    return _anon(conn).clean_text(text, False)[0]


def _me(conn, name="Me"):
    pid = _person(conn, name)
    cfg.set_state(conn, "me_person_id", pid)
    return pid


def test_a_full_export_says_who_you_are(conn, tmp_path):
    _import(conn, _export(tmp_path))
    assert _clean(conn) == CLEAN
    a = _anon(conn)
    assert a.known_left(TEXT) and not a.known_left(CLEAN)


def test_the_placeholder_is_no_name_and_a_name_you_set_is(conn):
    me = _me(conn)
    assert _clean(conn, "Tell me, Me too") == "Tell me, Me too" and not _anon(conn).known_left("Tell me, Me too")
    assert check_jobs._names(conn, [], me) == []
    conn.execute("UPDATE persons SET display_name = 'Zephyrine' WHERE id = %s", (me,))
    assert _clean(conn, "Tell zephyrine, not me") == "Tell Self, not me" and check_jobs._names(conn, [], me) == ["Zephyrine"]


def test_a_contact_who_is_called_me_is_still_replaced(conn):
    _me(conn)
    a = _anon(conn)
    assert a.clean_text("ask Me", False)[0] == "ask Me"
    pid = _person(conn, "Me Linh")
    a = _anon(conn)
    assert a.clean_text("ask Me Linh or linh, tell me", False)[0] == "ask {0} or {0}, tell me".format(a.person_token(pid))


def test_an_everyday_word_in_your_name_is_treated_as_in_a_contacts(conn):
    _me(conn)
    own_names.keep(conn, 11, "Will Tan Quillfeather", [])
    text = "Will Tan Quillfeather said Tan will come, a tan coat, Will"
    assert _clean(conn, text) == "Self said [NAME] will come, a tan coat, [NAME]"
    conn.execute("DELETE FROM own_names")
    pid = _person(conn, "Will Tan Quillfeather")
    a = _anon(conn)
    assert a.clean_text(text, False)[0] == f"{a.person_token(pid)} said [NAME] will come, a tan coat, [NAME]"


def test_a_name_you_share_with_a_contact_stays_theirs(conn):
    _me(conn)
    pid = _person(conn, "Zephyrine Vask")
    own_names.keep(conn, 11, "Zephyrine Quillfeather", [])
    a = _anon(conn)
    assert a.clean_text("zephyrine, Zephyrine Quillfeather", False)[0] == f"{a.person_token(pid)}, Self"


def test_done_is_looked_at_again_when_it_or_a_file_couldnt_be_opened(conn, tmp_path, monkeypatch, caplog):
    importer_service.names_in_read_exports(conn, tmp_path / "gone")  # a disk that isn't there yet
    assert "can't be looked at" in caplog.text
    caplog.clear()
    importer_service.names_in_read_exports(conn, tmp_path)  # the first start: the inbox has no done/ yet (#587)
    assert not caplog.records and not cfg.get_state(conn, importer_service.OWN_NAMES_READ)
    (tmp_path / "done").mkdir()
    _export(tmp_path / "done")
    opened = telegram_desktop.account_information

    def fails(_f):
        raise PermissionError("no")

    monkeypatch.setattr(telegram_desktop, "account_information", fails)
    importer_service.names_in_read_exports(conn, tmp_path)
    assert own_names.known(conn) == ([], []) and not cfg.get_state(conn, importer_service.OWN_NAMES_READ)
    monkeypatch.setattr(telegram_desktop, "account_information", opened)
    importer_service.names_in_read_exports(conn, tmp_path)
    assert _clean(conn) == CLEAN and cfg.get_state(conn, importer_service.OWN_NAMES_READ)


def test_a_username_right_beside_your_stand_in(conn):
    _me(conn)
    own_names.keep(conn, 11, "Zephyrine", ["zquill"])
    a = _anon(conn)
    assert a.clean_text("Self@zquill, ok", False)[0] == "Self Self, ok"
    assert a.known_left("Self@zquill")


def test_what_is_no_name_isnt_kept(conn):
    own_names.keep(conn, 11, " . ", [None, "", "@"])
    for name in ("Me", "Z", "Unknown 12", "🌸", None):
        own_names.keep(conn, 11, name)
    own_names.keep(conn, None, "Zephyrine")
    own_names.keep(conn, "x", "Zephyrine")
    own_names.keep_from_export(conn, None)
    assert own_names.known(conn) == ([], [])
    own_names.keep(conn, "11", "岚")
    assert own_names.known(conn) == (["岚"], [])


# ---------- the Telegram account ----------

def test_the_connected_account_counts_at_once_and_after_it_is_disconnected(conn):
    _me(conn)
    store = tg.DbStore(conn)
    conn.execute("INSERT INTO telegram_account (id, user_id, display_name, username) VALUES (1, 11, 'Zephyrine Quillfeather', 'zquill')")
    assert _clean(conn) == CLEAN and conn.execute("SELECT count(*) FROM own_names").fetchone()[0] == 0
    asyncio.run(tg.logout(store, None))
    assert store.load()["display_name"] is None and _clean(conn) == CLEAN
    store.save(user_id=12, display_name="Zephyrine Marl", username=None)
    assert _clean(conn, "marl and quillfeather") == "Self and Self"


def _beats_during(work) -> tuple:
    """(what work() gave, the longest time in seconds in which the event loop did nothing else)."""
    async def both():
        gaps, last, loop = [0.0], time.monotonic(), asyncio.get_running_loop()
        going = loop.create_task(work())
        while not going.done():
            await asyncio.sleep(0.02)
            gaps.append(time.monotonic() - last)
            last = time.monotonic()
        return await going, max(gaps)
    return asyncio.run(both())


class _Telegram:
    """Telethon's client, as far as ending a session and making one need it."""
    def __init__(self, ends=lambda: None):
        self.ends, self.asked, self.session = ends, [], SimpleNamespace(save=lambda: "new session")

    async def connect(self):
        self.asked.append("connect")

    async def log_out(self):
        self.asked.append("log_out")
        self.ends()

    async def sign_in(self, **kw):
        self.asked.append("sign_in")
        self.ends()

    async def get_me(self):
        return SimpleNamespace(id=12, first_name="Zephyrine", last_name="Marl", username=None)

    async def disconnect(self):
        pass


@pytest.fixture
def login_key(monkeypatch):
    key = Fernet(Fernet.generate_key())
    monkeypatch.setattr(tg, "fernet", lambda: key)


@pytest.fixture
def importer():
    """Another connection, that can hold what a page needs."""
    with db.connect() as other:
        yield other
        other.rollback()


def _connected(conn, **more):
    tg.DbStore(conn).save(**{"session_enc": tg.encrypt("old"), "user_id": 11, "display_name": "Zephyrine Quillfeather", "username": "zquill", **more})
    conn.commit()


def test_disconnecting_waits_in_a_thread_and_ends_nothing_while_the_names_are_held(conn, monkeypatch, importer, login_key):
    _me(conn)
    _connected(conn)
    client = _Telegram()
    monkeypatch.setattr(tg, "telethon_client", lambda session: client)
    monkeypatch.setattr(chats, "PAGE_WAITS_S", 1)
    chats.hold_people(importer, alone=True)
    answer, longest = _beats_during(imports.telegram_logout)
    assert longest < 0.7 and "An+import+is+storing+a+long+chat" in answer.headers["location"]
    assert client.asked == [] and tg.state(tg.DbStore(conn)) == "logged_in"
    importer.rollback()
    conn.rollback()
    assert "Disconnected" in asyncio.run(imports.telegram_logout()).headers["location"]
    assert client.asked == ["connect", "log_out"] and tg.state(tg.DbStore(conn)) == "logged_out" and _clean(conn) == CLEAN


def test_what_telegram_ended_or_made_is_stored_while_the_names_are_held(conn, monkeypatch, importer, login_key):
    """Nothing waits any more once Telegram has answered."""
    _me(conn)
    _connected(conn)
    monkeypatch.setattr(chats, "PAGE_WAITS_S", 1)
    client = _Telegram(ends=lambda: chats.hold_people(importer, alone=True))
    monkeypatch.setattr(tg, "telethon_client", lambda session: client)
    assert "Disconnected" in asyncio.run(imports.telegram_logout()).headers["location"]
    assert tg.DbStore(conn).load()["user_id"] is None and _clean(conn) == CLEAN
    importer.rollback()
    _connected(conn, session_enc=None, pending_step="password", pending_at=datetime.now(timezone.utc),
               pending_phone_enc=tg.encrypt("+6500000000"), pending_session_enc=tg.encrypt("half"))
    assert "Connected" in asyncio.run(imports.telegram_password("x")).headers["location"]
    conn.rollback()
    account = tg.DbStore(conn).load()
    assert (account["user_id"], account["pending_step"]) == (12, None) and tg.decrypt(account["session_enc"]) == "new session"


@pytest.fixture
def terminal(monkeypatch, login_key):
    """Signs in from the command line as another account. meanwhile: what happens while Telegram waits for its code."""
    import telethon

    asked = []

    def sign_in(meanwhile=lambda: None):
        class Client(_Telegram):
            async def __aenter__(self):
                return self

            async def __aexit__(self, *exc):
                return False

            async def start(self):
                asked.append("start")
                meanwhile()

            async def get_me(self):
                return SimpleNamespace(id=12, first_name="Zephyrine", last_name="Marl", username=None, phone=None)
        monkeypatch.setattr(telethon, "TelegramClient", lambda *a: Client())
        monkeypatch.setattr(telegram_api, "cfg", SimpleNamespace(read_secret=lambda name: "12345"))
        asyncio.run(telegram_api.interactive_login())
    sign_in.asked = asked
    return sign_in


def test_signing_in_on_the_command_line_keeps_what_the_account_before_is_called(conn, terminal):
    _me(conn)
    _connected(conn)
    terminal()
    assert tg.DbStore(conn).load()["user_id"] == 12
    assert _clean(conn) == CLEAN and _clean(conn, "marl and quillfeather") == "Self and Self"


def test_an_account_connected_on_the_page_during_a_sign_in_on_the_command_line_keeps_its_name(conn, terminal):
    _me(conn)
    conn.commit()
    terminal(lambda: _connected(conn))
    conn.rollback()
    assert tg.DbStore(conn).load()["user_id"] == 12 and _clean(conn) == CLEAN


@pytest.mark.parametrize("new", [{"display_name": "Zephyrine Ombrelle"}, {"username": "ombrelle"}])
def test_a_new_name_from_the_page_during_a_sign_in_on_the_command_line_is_kept(conn, terminal, new):
    _me(conn)
    _connected(conn)
    terminal(lambda: _connected(conn, **new))
    conn.rollback()
    assert tg.DbStore(conn).load()["user_id"] == 12 and _clean(conn) == CLEAN and _clean(conn, "ask ombrelle") == "ask Self"


def test_the_command_line_asks_telegram_nothing_while_the_names_are_held(conn, monkeypatch, importer, terminal):
    _me(conn)
    _connected(conn)
    monkeypatch.setattr(chats, "PAGE_WAITS_S", 1)
    chats.hold_people(importer, alone=True)
    with pytest.raises(tg.LoginError, match="An import is storing a long chat"):
        terminal()
    assert terminal.asked == [] and tg.DbStore(conn).load()["user_id"] == 11


def test_the_dashboards_role_cant_read_them(conn):
    assert not conn.execute("SELECT has_table_privilege('grafana_ro', 'own_names', 'SELECT')").fetchone()[0]


# ---------- an install that has imported already ----------

def _before(conn):
    """As an import before 0.13.0 left it."""
    conn.execute("DELETE FROM own_names")
    conn.commit()


def test_the_same_export_again_is_enough(conn, tmp_path):
    path = _export(tmp_path)
    _import(conn, path)
    _before(conn)
    assert _clean(conn) == TEXT
    assert _import(conn, path)["status"] == "duplicate" and _clean(conn) == CLEAN


def test_exports_in_done_are_looked_at_once(conn, tmp_path):
    done = tmp_path / "done"
    (done / "folder").mkdir(parents=True)
    _export(done, ACCOUNT, "20260301-a.json")
    _export(done / "folder", {**ACCOUNT, "user_id": 12, "first_name": "Marlo", "last_name": "", "username": ""})
    _export(done, None, "one-chat.json")
    (done / "notes.txt").write_text("x")
    (done / "broken.zip").write_text("x")
    with zipfile.ZipFile(done / "b.zip", "w") as z:
        z.writestr("Export/result.json", json.dumps({"personal_information": {"user_id": 13, "first_name": "Kelvane"}, "chats": {"list": []}}))
    with zipfile.ZipFile(done / "html.zip", "w") as z:
        z.writestr("Export/messages.html", "<html></html>")
    importer_service.names_in_read_exports(conn, tmp_path)
    assert own_names.known(conn) == (["Kelvane", "Marlo", "Zephyrine Quillfeather"], ["zquill"])
    conn.execute("DELETE FROM own_names")
    importer_service.names_in_read_exports(conn, tmp_path)
    assert own_names.known(conn) == ([], [])


@pytest.mark.parametrize("start,found", [
    (b'{"personal_information": {"user_id": 5}, "chats"', {"user_id": 5}),
    (b'{"personal_information": {"user_id": 5, "bio"', None),  # cut short
    (b'{"messages": [{"text": "\\"personal_information\\": {\\"user_id\\": 5}"}]}', None),  # someone's words
    (b"\xff{}", None)])
def test_only_the_start_of_an_export_is_read(start, found):
    f = SimpleNamespace(read=lambda n: start)
    assert telegram_desktop.account_information(f) == found


def test_the_sender_an_export_was_taken_to_be_you_by_goes_with_the_chat(conn, tmp_path):
    _import(conn, _export(tmp_path, None))
    assert _clean(conn, "ask quillfeather") == "ask Self"
    chats.delete(conn, conn.execute("SELECT id FROM chats").fetchone()[0])
    assert _clean(conn, "ask quillfeather") == "ask quillfeather"


def test_deleting_a_chat_leaves_the_names_of_your_account(conn, tmp_path):
    _import(conn, _export(tmp_path))
    chats.delete(conn, conn.execute("SELECT id FROM chats").fetchone()[0])
    assert _clean(conn) == CLEAN


def test_the_name_that_an_html_export_showed(conn, tmp_path):
    folder = _write(tmp_path / "chat", {"messages.html": _page("Orlan Vask", _html(1, "Orlan Vask", "hi"),
                                                               _html(2, "Zephyrine Quillfeather", "hello"))})
    telegram_html.import_dir(conn, folder, cfg.Config(cfg.DEFAULTS))
    assert _clean(conn, "ask quillfeather") == "ask Self"


def test_a_name_an_earlier_import_had_you_under_counts_with_its_parts(conn):
    me = _me(conn)
    pid = _person(conn, "Zephyrine Quillfeather")
    conn.execute("UPDATE persons SET nicknames = '{My Other Phone}' WHERE id = %s", (pid,))
    conn.execute("INSERT INTO handles (person_id, platform, platform_user_id) VALUES (%s, 'telegram', 'user11')", (pid,))
    people_merge.claim_own_handle(conn, "telegram", "user11", me)
    assert _clean(conn, "Zephyrine Quillfeather, quillfeather") == "Self, Self"
    assert _clean(conn, "my other phone, the phone is broken") == "Self, the phone is broken"


def test_your_nicknames_are_matched_whole(conn):
    me = _me(conn)
    conn.execute("UPDATE persons SET nicknames = '{My Other Phone,Best Friend}' WHERE id = %s", (me,))
    assert _clean(conn, "Best Friend, the phone is broken, my best shoes") == "Self, the phone is broken, my best shoes"


# ---------- someone else who has one of your names ----------

class _Finds:
    """A name model that finds these, written like this."""
    def __init__(self, *names):
        self.names = names

    def find(self, texts):
        return [[(m.start(), m.end(), .9) for n in self.names for m in re.finditer(re.escape(n), t)] for t in texts]


class _Reads(_Finds):
    """An extra check that finds them."""
    def complete_json(self, _job, messages, **_k):
        return {"items": [{"text": n, "kind": "person"} for n in self.names if n in messages[1]["content"]]}


@pytest.mark.parametrize("yours,theirs,texts,clean", [
    ("Zorbina Quellmark", "Zorbina Vexley", ["Met Zorbina Vexley today", "zorbina vexley is late"], ["Met Self [NAME] today", "{0} is late"]),
    ("Zorbina Quellmark", "Zorbina Hope", ["Met Zorbina Hope today", "zorbina hope is late"], ["Met Self [NAME] today", "{0} is late"]),
    ("Orlan Ng", "Ng Ho", ["Saw Ng Ho", "Ng Ho and ng ho"], ["Saw {0}", "{0} and {0}"]),
    ("Quellmark Zorbina", "Vexley Zorbina", ["Met Vexley Zorbina", "hi vexley zorbina, zorbina"], ["Met [NAME] Self", "hi {0}, Self"]),
    ("Zorbina Quellmark", "Zorbina Vexley", ["Met Zorbina Vexley. zorbina vexley is late"], ["Met {0}. {0} is late"]),
    ("Zorbina Quellmark", "Zorbina Vexley", ["Zorbina Vexley", "zorbina vexley e\u0301t"], ["Self [NAME]", "{0} \u00e9t"]),
])
@pytest.mark.parametrize("caps", [False, True])
@pytest.mark.parametrize("contact", [False, True])
def test_someone_with_your_first_name_keeps_nothing_in_the_text(conn, yours, theirs, texts, clean, caps, contact):
    _me(conn)
    pid = _person(conn, yours) if contact else own_names.keep(conn, 11, yours, [])
    a = Anonymiser(conn, cfg.Config(cfg.DEFAULTS), llm=None, name_detector=_Finds(theirs))
    out = a.pseudonymise(texts, "mcp:x", sweep=False, caps=caps).payload
    them = a.token_for("person", theirs, "name_model")
    mine = a.person_token(pid) if contact else "Self"
    assert out == [t.format(them).replace("Self", mine) for t in clean]
    assert not any(map(a.known_left, out))


def test_the_extra_check_finds_someone_with_part_of_your_name(conn, monkeypatch):
    monkeypatch.setattr(gate, "reader_on_network", lambda *_a, **_k: True)
    _me(conn)
    own_names.keep(conn, 11, "Orlan Ng", [])
    a = Anonymiser(conn, cfg.Config(cfg.DEFAULTS), llm=_Reads("ng vexley", "Kelvane"), name_detector=None)
    out = a.pseudonymise(["saw ng vexley and Kelvane", "Ng Vexley and Kelvane left"], "mcp:x", sweep=True).payload
    them, other = (a.token_for("person", n, "llm_sweep") for n in ("ng vexley", "Kelvane"))
    assert out == [f"saw {them} and {other}", f"{them} and {other} left"]


# ---------- what a model wrote while you were called Me ----------

def test_a_models_text_says_self_where_it_goes_out(conn):
    _me(conn)
    pid = _person(conn, "Me Linh")
    a = _anon(conn)
    said = {"summary": "Me asked Me Linh; Me's reply, tell me", "quote": "Me too", "refs": [1, "S1"], "by": "x@Me @Me Me@x"}
    assert a.owner_as_self(said) == {"summary": "Self asked Me Linh; Self's reply, tell me", "quote": "Me too", "refs": [1, "S1"],
                                     "by": "x@Me @Me Me@x"}
    assert a.clean_text(a.owner_as_self("Me asked Me Linh"), False)[0] == f"Self asked {a.person_token(pid)}"


@pytest.mark.parametrize("route,stand_ins,out", [("outside", False, "Self"), ("local", True, "Self"), ("local", False, "Me")])
def test_a_prompt_has_the_same_word_for_you_in_a_summary(conn, route, stand_ins, out):
    _me(conn)
    c = cfg.Config(cfg._deep_merge(cfg.DEFAULTS, {"analysis": {"own_model_reads": "stand_ins" if stand_ins else "names"}}))
    ctx = llm_jobs.Ctx(conn, c, None, job_id=None)
    assert ctx.by_a_model(route, "S1: Me asked Orlan") == f"S1: {out} asked Orlan"


def test_a_check_task_says_self_in_the_texts_to_compare(conn, monkeypatch):
    _me(conn)
    ctx = llm_jobs.Ctx(conn, cfg.Config(cfg.DEFAULTS), None, job_id=None)
    monkeypatch.setattr(check_jobs, "_transcript", lambda *_a: ("", {}))
    task, _headers = check_jobs._raw_task(ctx, "check_pairs", (1, 1, [], "Me asked", "Orlan told Me", True, None), 1)
    assert (task["summary_1"], task["summary_2"]) == ("Self asked", "Orlan told Self")


# ---------- a known export uploaded again on the Import page (#588) ----------

@pytest.fixture
def upload(conn, tmp_path, monkeypatch):
    """upload(path, zipped) as the Import page does it: where it leads, and what that page says."""
    inbox = tmp_path / "inbox"
    (tmp_path / "config.yaml").write_text(f"import:\n  inbox_dir: {inbox}\n")
    monkeypatch.setenv("TEALEAVES_CONFIG", str(tmp_path / "config.yaml"))

    def post(path, zipped=False):
        name, body = "result.json", path.read_bytes()
        if zipped:
            name, buf = "export.zip", io.BytesIO()
            with zipfile.ZipFile(buf, "w") as z:
                z.writestr("ChatExport/result.json", body)
            body = buf.getvalue()
        c = _client()
        conn.commit()
        to = c.post("/import", files={"file": (name, body)}, follow_redirects=False).headers["location"]
        assert "duplicate=" not in to or not [p for p in inbox.iterdir() if not p.name.startswith(".")]
        return to, _flat(c.get(to).text)

    return post


@pytest.mark.parametrize("zipped", [False, True])
def test_a_known_export_uploaded_on_the_page_gives_your_name(conn, tmp_path, upload, zipped):
    path = _export(tmp_path)
    _import(conn, path)
    _before(conn)
    assert _clean(conn) == TEXT
    to, page = upload(path, zipped)
    assert _clean(conn) == CLEAN and own_names.known(conn) == (["Zephyrine Quillfeather"], ["zquill"])
    assert to.endswith("&own_name=1#upload") and "quill" not in to.lower() and "your name was learned from it" in page
    to, page = upload(path, zipped)  # nothing new this time
    assert "own_name" not in to and "Nothing new was found in it." in page and "was learned" not in page


def test_an_upload_waits_in_a_thread_while_the_names_are_held(conn, tmp_path, upload, monkeypatch, importer):
    path = _export(tmp_path)
    _import(conn, path)
    _before(conn)
    monkeypatch.setattr(chats, "PAGE_WAITS_S", 1)
    chats.hold_people(importer, alone=True)

    async def post():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=_client().app), base_url="http://testserver") as c:
            return await c.post("/import", files={"file": ("result.json", path.read_bytes())})
    answer, longest = _beats_during(post)
    assert longest < 0.7 and answer.headers["location"] == "/import?upload_error=busy#upload"
    assert "An import is storing a long chat right now." in _flat(_client().get("/import?upload_error=busy").text) and _clean(conn) == TEXT
    importer.rollback()
    assert upload(path)[0].endswith("&own_name=1#upload")


@pytest.mark.parametrize("zipped", [False, True])
def test_a_known_export_of_one_chat_gives_no_name(conn, tmp_path, upload, zipped):
    path = _export(tmp_path, None)
    _import(conn, path)
    to, _page = upload(path, zipped)
    assert "duplicate=" in to and "own_name" not in to and not conn.execute("SELECT 1 FROM own_names").fetchone()


def test_an_export_that_waits_in_the_inbox_gives_the_name_when_it_is_read(conn, tmp_path, upload):
    path = _export(tmp_path)
    assert upload(path)[0] == upload(path)[0] == "/import?uploaded=1#upload"
    assert own_names.known(conn) == ([], [])
    for waiting in importer_service._candidates(tmp_path / "inbox"):
        _import(conn, waiting)
    assert _clean(conn) == CLEAN


def test_a_known_export_of_an_account_that_isnt_yours_gives_no_name(conn, tmp_path, upload):
    path = _export(tmp_path)
    _import(conn, path)
    _before(conn)
    conn.execute("UPDATE handles SET person_id = %s WHERE platform_user_id = 'user11'", (_person(conn, "Marlo"),))
    to, _page = upload(path)
    assert "duplicate=" in to and "own_name" not in to and own_names.known(conn) == ([], [])


def test_a_known_export_of_an_account_you_forgot_gives_no_name(conn, tmp_path, upload):
    path = _export(tmp_path)
    _import(conn, path)
    pid = _person(conn, "Zephyrine Quillfeather")  # the account, stored as someone else
    conn.execute("UPDATE handles SET person_id = %s WHERE platform_user_id = 'user11'", (pid,))
    forget.forget(conn, pid)
    to, _page = upload(path)
    assert "duplicate=" in to and "own_name" not in to and own_names.known(conn) == ([], [])


# ---------- Forget and training ----------

def test_what_forget_leaves_in_place_of_a_name_is_no_name(conn):
    me = _me(conn)
    pid = _person(conn, "Orlan Vask", ["Vasko"], "ovask")
    old = _person(conn, "Forgotten person", ["Marlo"], "kelvane")  # forgotten by an earlier version, with names left
    conn.execute("UPDATE persons SET forgotten_at = '2026-01-01' WHERE id = %s", (old,))
    forget.forget(conn, pid)
    assert conn.execute("SELECT display_name FROM persons WHERE id = %s", (pid,)).fetchone()[0] == db.FORGOTTEN
    text = "I met this person, a forgotten person. The Forgotten person had forgotten the Person"
    a = _anon(conn)
    assert a.clean_text(text, False)[0] == text and not a.known_left(text)
    assert a.clean_text(text.lower(), False, caps=True)[0] == text.lower()
    assert a.clean_text("marlo and @kelvane", False)[0] == "{0} and {0}".format(a.person_token(old))
    assert check_jobs._names(conn, [pid, old], me) == []
    assert not {"person", "forgotten", "forgotten person"} & names_train.name_forms(conn).keys()


def test_a_contact_called_like_the_placeholder_is_still_replaced(conn):
    a = _anon(conn)
    pid = _person(conn, "Forgotten person")
    assert a.clean_text("Forgotten person", False)[0] == a.person_token(pid)
    assert check_jobs._names(conn, [pid], 0) == ["Forgotten person"]


def test_forgetting_someone_leaves_yours_and_an_account_you_forgot_doesnt_come_back(conn, tmp_path):
    _import(conn, _export(tmp_path))
    pid = conn.execute("SELECT id FROM persons WHERE display_name = 'Orlan Vask'").fetchone()[0]
    own_names.keep(conn, 22, "Orlan Vask", ["ovask"])  # an account of yours, stored as a person too
    forget.forget(conn, pid)
    assert own_names.known(conn) == (["Zephyrine Quillfeather"], ["zquill"])
    own_names.keep(conn, 22, "Orlan Vask", ["ovask"])
    conn.execute("INSERT INTO telegram_account (id, user_id, display_name) VALUES (1, 22, 'Orlan Vask')")
    assert own_names.known(conn) == (["Zephyrine Quillfeather"], ["zquill"])


def test_training_marks_your_names_and_measures_nobody_by_them(conn):
    me = _me(conn)
    own_names.keep(conn, 11, "Zephyrine Joy Quillfeather", ["zquill"])
    forms = names_train.name_forms(conn)
    assert {f for f, who in forms.items() if who == {me}} >= {"zephyrine", "quillfeather", "zquill"}
    assert "joy" not in forms and "me" not in forms  # everyday words, never learned from
    assert names_train.measured_names(conn) == {}
    pid = _person(conn, "Zephyrine Vask")
    assert names_train.name_forms(conn)["zephyrine"] == {me, pid}


# ---------- what a prompt calls you ----------

@pytest.mark.parametrize("name,route,stand_ins,called", [
    ("Me", "outside", False, "Self"), ("Me", "local", True, "Self"), ("Me", "local", False, "Me"), ("Zephyrine", "outside", True, "Zephyrine")])
def test_a_prompt_with_stand_ins_says_self(conn, name, route, stand_ins, called):
    _me(conn, name)
    c = cfg.Config(cfg._deep_merge(cfg.DEFAULTS, {"analysis": {"own_model_reads": "stand_ins" if stand_ins else "names"}}))
    ctx = llm_jobs.Ctx(conn, c, None, job_id=None)
    assert ctx.owner(route) == called
    row = (1, datetime.now(timezone.utc), 1, True, "tell me", name, None)
    assert llm_jobs.transcript(ctx, [row], None, owner=ctx.owner(route)).endswith(f"] {called}: tell me")


def test_settings_say_the_names_that_no_setting_gave(conn):
    """#587: Account said "No names", though the name from an export is known and used."""
    assert "No names, Telegram" in _client().get("/settings").text
    own_names.keep(conn, 11, "Zephyrine Quillfeather", ["zquill"])
    conn.commit()
    page = _flat(_client().get("/settings/account").text)
    assert "1 name, Telegram not connected" in page
    assert "Used too, from your Telegram account or an export: Zephyrine Quillfeather." in page
    _client().post("/settings/account", data={"me.names": "zephyrine quillfeather, Zeph", "me.telegram_user_id": ""})
    page = _flat(_client().get("/settings/account").text)
    assert "2 names, Telegram not connected" in page and "Used too" not in page   # the one that is set isn't said twice


# ---------- a contact without a name ----------

def test_a_contact_without_a_name_has_a_stand_in_as_the_others_do(conn):
    ids = [conn.execute("INSERT INTO persons (display_name) VALUES (%s) RETURNING id", (n,)).fetchone()[0]
           for n in ("Unknown user12345", "Unknown 1234", "Unknown caller", "Unknown")]
    a = _anon(conn)
    one, two = (a.person_token(pid) for pid in ids[:2])
    text = "[Day 0 Wed 18:35] Unknown user12345: hi\n[Day 0 Wed 18:36] Unknown 1234: an unknown caller, 1234 or 12345"
    out = a.clean_text(text, False)[0]
    assert out == text.replace("Unknown user12345", one).replace("Unknown 1234", two)
    assert a.clean_text("Unknown 12345 and unknown", False)[0] == "Unknown 12345 and unknown"  # a longer number is another's
