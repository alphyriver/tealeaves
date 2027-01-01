"""Messages of yours from before 0.14.0 don't say which account sent them (#550). Reading the exports again finds it out and
changes nothing else, and then an account that isn't you can be taken back with them. Invented names only. Needs DATABASE_URL.
"""
import asyncio
import json
import os

import pytest
from test_cov_api_import import FakeTelegram, secrets, telegram  # noqa: F401  (fixtures)
from test_not_me import HTML, THEIRS, YOURS, _back, _emptied, _here, _join
from test_whose_export import KAI, ROBIN, SAM, _answer, _chat, _full, _handle, _one, _page, _text, _web, load  # noqa: F401

from tealeaves import config as cfg
from tealeaves import db, importer_service as svc, not_me, who_sent
from tealeaves.importers import telegram_api as ta

pytestmark = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")


def _older(conn):
    """As if all that is here came with a version before 0.14.0, which noted neither."""
    conn.execute("UPDATE messages SET sent_as = NULL")
    conn.execute("UPDATE chats SET account = NULL")
    conn.execute("""UPDATE handles SET came_with = NULL, yours = CASE WHEN platform_user_id LIKE 'name:%%' AND person_id = %s THEN 'guess' END""",
                 (db.me_person_id(conn),))
    conn.commit()


def _all(conn) -> dict:
    """Every row of every table, without the two notes and the state of the reading itself."""
    out = {t: sorted(r[0] for r in conn.execute(f'SELECT (to_jsonb(t) - %s::text[])::text FROM "{t}" t', (
        {"messages": ["sent_as"], "chats": ["account"]}.get(t, []),))) for (t,) in conn.execute(
            "SELECT tablename FROM pg_tables WHERE schemaname = 'public'").fetchall()}
    out["settings"] = [s for s in out["settings"] if "state.who_sent" not in s]
    conn.commit()
    return out


@pytest.fixture()
def done(conn, tmp_path, monkeypatch):
    """The importer's done folder, with these exports in it, and one round of reading them again."""
    inbox = tmp_path / "inbox"
    (inbox / "done").mkdir(parents=True)
    monkeypatch.setenv("TEALEAVES__IMPORT__INBOX_DIR", str(inbox))

    def read(*exports, press=True):
        for n, data in enumerate(exports):
            at = inbox / "done" / f"{n}"
            if isinstance(data, tuple):
                at.mkdir(exist_ok=True)
                (at / "messages.html").write_text(_page(*data))
            else:
                at.with_suffix(".json").write_text(json.dumps(data))
        if press:
            assert _web().post("/settings/account/who-sent", follow_redirects=False).status_code == 303
        svc.read_again(cfg.Config.load(conn))
        return who_sent.state(conn)
    read.folder = inbox / "done"
    return read


@pytest.mark.parametrize("yours, theirs, uid", [([YOURS], THEIRS, "user33"), (*HTML, "name:Robin Vale")], ids=["json", "html"])
def test_a_wrong_yes_from_before_is_undone_whole_once_the_exports_are_read_again(conn, load, done, yours, theirs, uid):  # noqa: F811
    for data in (*yours, theirs):
        load(data)
    _answer(_handle(conn, uid)[0], "no")
    never = _here(conn)
    _emptied(conn)
    for data in (*yours, theirs):
        load(data)
    _join(conn, uid)
    _older(conn)
    assert who_sent.unknown(conn)
    before = _all(conn)
    assert done(*yours, theirs)["found"] and who_sent.unknown(conn) == 0
    assert _all(conn) == before
    _back(conn, uid)
    assert _here(conn) == never


def test_a_wrong_first_export_from_before_is_undone_whole(conn, load, done):  # noqa: F811
    load(YOURS)
    load(THEIRS)
    _answer(_handle(conn, "user33")[0], "no")
    never = _here(conn)
    _emptied(conn)
    load(THEIRS)
    load(YOURS)
    _join(conn, "user11")
    _older(conn)
    before = _all(conn)
    done(THEIRS, YOURS)
    assert _all(conn) == before
    _back(conn, "user33")
    assert _here(conn) == never


def test_someone_taken_back_before_the_exports_were_read_gives_the_rest_back_too(conn, load, done):  # noqa: F811
    load(YOURS)
    load(THEIRS)
    _answer(_handle(conn, "user33")[0], "no")
    never = _here(conn)
    _emptied(conn)
    load(THEIRS)
    load(YOURS)
    _join(conn, "user11")
    _older(conn)
    handle = _handle(conn, "user33")[0]
    assert "Do that first" in _text(f"/settings/account/not-me/{handle}")
    _back(conn, "user33")
    assert _here(conn) != never and "Give them back" not in _text("/settings/account")
    before = _all(conn)
    done(THEIRS, YOURS)
    assert _all(conn) == before
    assert "You said that you aren't Robin Vale, but" in _text("/settings/account") and "Give them back" in _text("/settings/account")
    page = _text(f"/settings/account/not-me/{handle}")
    assert "You said already that you aren't Robin Vale" in page and "The picture kept as yours" not in page
    people = _one(conn, "SELECT count(*) FROM persons")
    _back(conn, "user33")
    assert _one(conn, "SELECT count(*) FROM persons") == people
    assert _here(conn) == never
    assert not_me.left_over(conn) == {} and _web().get(f"/settings/account/not-me/{handle}", follow_redirects=False).status_code == 303


def test_a_second_account_of_yours_loses_nothing_while_the_question_is_open(conn, load, done):  # noqa: F811
    """The project manager's condition: whoever isn't known to be someone else isn't corrected by a reading."""
    load(YOURS)
    load(THEIRS)
    handle = _handle(conn, "user33")
    assert not handle[1] and handle[2] == "ask"
    before, notes = _all(conn), conn.execute("SELECT id, sent_as, account FROM messages JOIN LATERAL (SELECT account FROM chats WHERE id = chat_id) c ON true ORDER BY id").fetchall()
    done(THEIRS, YOURS)
    assert _all(conn) == before
    assert conn.execute("SELECT id, sent_as, account FROM messages JOIN LATERAL (SELECT account FROM chats WHERE id = chat_id) c ON true ORDER BY id").fetchall() == notes
    _join(conn, "user33")
    _older(conn)
    done(THEIRS, YOURS)
    assert {r[0] for r in conn.execute("SELECT DISTINCT h.platform_user_id FROM messages m JOIN handles h ON h.id = m.sent_as WHERE m.is_me")} == {"user11", "user33"}


def test_a_message_that_the_export_tells_differently_gets_no_note(conn, load, done):  # noqa: F811
    load(YOURS)
    _older(conn)
    mine = [r[0] for r in conn.execute("SELECT id FROM messages WHERE is_me ORDER BY id")]
    conn.execute("UPDATE messages SET sent_at = sent_at + interval '7 minutes' WHERE id = %s", (mine[0],))
    conn.execute("UPDATE messages SET is_me = true, sender_person_id = %s WHERE id = (SELECT id FROM messages WHERE NOT is_me ORDER BY id LIMIT 1)", (db.me_person_id(conn),))
    conn.commit()
    done(YOURS)
    left = {r[0] for r in conn.execute("SELECT id FROM messages WHERE is_me AND sent_as IS NULL")}
    assert mine[0] in left and len(left) == 2 == who_sent.unknown(conn)
    assert "2 messages of yours from before tealeaves 0.14.0 don't say which account sent them" in _text("/settings/account")


def test_a_chat_that_was_deleted_or_forgotten_stays_gone(conn, load, done):  # noqa: F811
    from tealeaves import chats
    from tealeaves.privacy import forget
    load(YOURS)
    _older(conn)
    chats.delete(conn, _one(conn, "SELECT id FROM chats WHERE platform_chat_id = %s", str(KAI)), keep_out=True)
    conn.commit()
    forget.forget(conn, _one(conn, "SELECT person_id FROM handles WHERE platform_user_id = 'user33'"))
    conn.commit()
    before = _all(conn)
    done(YOURS)
    assert _all(conn) == before


def test_an_export_with_local_times_is_matched_by_its_words(conn, load, done):  # noqa: F811
    """An older export gives the time of a place, without its zone."""
    load(YOURS)
    _older(conn)
    conn.execute("UPDATE messages SET sent_at = sent_at - interval '8 hours'")
    conn.commit()
    done(YOURS)
    assert who_sent.unknown(conn) == 0


def test_a_mixed_chat_isnt_said_to_be_anyones(conn, load, done):  # noqa: F811
    """Before, two accounts' chats with the same contact went into one."""
    load(_full(SAM, _chat(KAI, [SAM, KAI])))
    load(_full(ROBIN, _chat(KAI, [ROBIN, KAI, ROBIN], first=50)))
    _join(conn, "user33")
    one, other = [r[0] for r in conn.execute("SELECT id FROM chats ORDER BY id")]
    conn.execute("UPDATE messages SET chat_id = %s WHERE chat_id = %s", (one, other))
    conn.execute("DELETE FROM chats WHERE id = %s", (other,))
    _older(conn)
    done(_full(SAM, _chat(KAI, [SAM, KAI])), _full(ROBIN, _chat(KAI, [ROBIN, KAI, ROBIN], first=50)))
    assert who_sent.unknown(conn) == 0 and _one(conn, "SELECT account FROM chats") is None


@pytest.mark.parametrize("both", [True, False])
def test_a_large_group_is_theirs_only_where_no_export_of_yours_has_it(conn, load, done, both):  # noqa: F811
    """It has one numbering for everyone, so both exports have the same messages."""
    large = _chat(701, [ROBIN, KAI, ROBIN], "private_supergroup", "Quill Club")
    yours, theirs = _full(SAM, _chat(KAI, [SAM, KAI]), *([large] if both else [])), _full(ROBIN, large)
    load(yours)
    load(theirs)
    _join(conn, "user33")
    _older(conn)
    before = _all(conn)
    done(yours, theirs)
    assert _all(conn) == before
    account = _one(conn, "SELECT account FROM chats WHERE platform_chat_id = '701'")
    assert account == (None if both else _handle(conn, "user33")[0])
    _back(conn, "user33")
    assert _one(conn, "SELECT skipped_reason FROM chats WHERE split_part(platform_chat_id, '@', 1) = '701'") == (None if both else "other_account")


def test_the_same_file_uploaded_again_is_read_for_it_and_not_listed(conn, load):  # noqa: F811
    first = load(YOURS)
    _older(conn)
    assert load(YOURS) == first and who_sent.unknown(conn) == 0
    assert _one(conn, "SELECT count(*) FROM imports") == 1
    load(YOURS)  # with nothing left to find out it is a duplicate, as ever
    assert _one(conn, "SELECT status FROM imports ORDER BY id DESC LIMIT 1") == "duplicate"


@pytest.mark.parametrize("kind", ["json", "html"])
def test_a_newer_export_tells_it_too(conn, load, kind):  # noqa: F811
    first, newer = ((KAI, [SAM, KAI]), (KAI, [SAM, KAI, SAM])) if kind == "html" else (
        _full(SAM, _chat(KAI, [SAM, KAI])), _full(SAM, _chat(KAI, [SAM, KAI, SAM])))
    load(first)
    _older(conn)
    load(newer)
    assert who_sent.unknown(conn) == 0


def test_the_page_says_how_far_it_is(conn, load, done, monkeypatch):  # noqa: F811
    load(YOURS)
    _older(conn)
    here = f"/settings/account/not-me/{_handle(conn, 'user11')[0]}"
    assert "The exports do. Reading them again finds it out" in _text(here)
    r = _web().post("/settings/account/who-sent", data={"back": str(_handle(conn, "user11")[0])}, follow_redirects=False)
    assert r.headers["location"] == here
    asked = who_sent.state(conn)
    assert "being read again now" in _text(here) and "being read again now" in _text("/settings/account")
    _web().post("/settings/account/who-sent", follow_redirects=False)  # a second press changes nothing
    assert who_sent.state(conn) == asked
    (done.folder / "broken.json").write_text("{")
    (done.folder / "notes.txt").write_text("x")
    done(_full(SAM, _chat(KAI, [SAM, KAI])), press=False)
    page = _text(here)
    assert "were read again today at" in page and "1 of the 2 files couldn't be read" in page and "can be uploaded again on Import" in page
    for f in done.folder.iterdir():
        f.unlink()
    done()
    assert "none was left in the inbox's done folder" in _text(here)
    done(YOURS)
    assert "0.14.0" not in _text(here) and who_sent.unknown(conn) == 0


def test_an_error_isnt_met_again_each_round(conn, load, done, monkeypatch):  # noqa: F811
    load(YOURS)
    _older(conn)
    _web().post("/settings/account/who-sent", follow_redirects=False)

    class Stop(BaseException):
        pass

    def idle(seconds):
        raise Stop
    monkeypatch.setattr(svc, "_idle", idle)
    monkeypatch.setattr(svc.signal, "signal", lambda *a: None)
    monkeypatch.setattr(svc, "scan_inbox", lambda c: [])
    with monkeypatch.context() as m:
        m.setattr(who_sent.Reading, "end", lambda self: 1 / 0)
        with pytest.raises(Stop):
            svc.main()
    assert not who_sent.waits(conn) and "stopped on an error" in _text("/settings/account")
    _web().post("/settings/account/who-sent", follow_redirects=False)
    with pytest.raises(Stop):
        svc.main()
    assert who_sent.state(conn)["done"]


def test_the_next_pull_asks_telegram_about_the_rest(conn, load, telegram, monkeypatch):  # noqa: F811
    from types import SimpleNamespace as NS

    from telethon.tl.types import User
    load(YOURS)
    _older(conn)
    at = {n: when for n, when in conn.execute(
        "SELECT platform_message_id, sent_at FROM messages m JOIN chats ch ON ch.id = m.chat_id WHERE ch.platform_chat_id = %s", (str(KAI),))}
    fake = FakeTelegram([User(id=KAI, first_name="Kai", last_name="Moreau", access_hash=1)], {})
    fake.me = NS(id=SAM)
    asked = []

    async def get_messages(self, ent, ids=None, **kw):
        asked.append(list(ids or []))
        return [NS(id=n, date=at[str(n)], sender_id=SAM, message="", media=None, edit_date=None, reply_to=None, fwd_from=None, sender=None)
                for n in ids or [] if str(n) in at]
    cls = fake.client_class()
    cls.get_messages = get_messages
    monkeypatch.setattr(fake, "client_class", lambda: cls)
    telegram(fake)
    cfg.set_ui_setting(conn, "import.platforms.telegram.selection", "all")
    conn.commit()
    asyncio.run(ta.pull(conn, cfg.Config.load(conn)))
    unknown, asked[:] = who_sent.unknown(conn), []
    who_sent.ask(conn)
    conn.commit()
    asyncio.run(ta.pull(conn, cfg.Config.load(conn)))
    assert asked and who_sent.unknown(conn) < unknown
    assert not who_sent.state(conn)["pull"]
    asked.clear()
    asyncio.run(ta.pull(conn, cfg.Config.load(conn)))
    assert asked == []


def test_a_read_only_account_sees_no_button(conn, load, monkeypatch):  # noqa: F811
    from types import SimpleNamespace

    from starlette.requests import Request
    load(YOURS)
    _older(conn)
    monkeypatch.setattr(Request, "state", property(lambda self: SimpleNamespace(account=SimpleNamespace(access="user", name="Kim", id=2))), raising=False)
    for path in (f"/settings/account/not-me/{_handle(conn, 'user11')[0]}", "/settings/account"):
        page = _web().get(path).text
        assert "from before tealeaves 0.14.0" in page and "who-sent\"" not in page.replace('data-key="who-sent"', ""), path
