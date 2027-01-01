"""Messages of yours from before 0.14.0 don't say which account sent them (#550). Reading the exports again finds it out and
changes nothing else, and then an account that isn't you can be taken back with them. Invented names only. Needs DATABASE_URL.
"""
import asyncio
import json
import os
import re

import pytest
from test_cov_api_import import FakeTelegram, secrets, telegram  # noqa: F401  (fixtures)
from test_not_me import HTML, THEIRS, YOURS, _back, _emptied, _join
from test_not_me import _here as _stored
from test_whose_export import ARI, KAI, OLD_SAM, ROBIN, SAM, _answer, _chat, _full, _handle, _one, _page, _text, _web, load  # noqa: F401

from tealeaves import config as cfg
from tealeaves import db, importer_service as svc, not_me, who_sent
from tealeaves.importers import telegram_api as ta

pytestmark = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")


def _older(conn):
    """As if all that is here came with a version before 0.14.0, which noted neither."""
    conn.execute("UPDATE messages SET sent_as = NULL")
    conn.execute("UPDATE chats SET account = NULL, mixed = NOT shared_numbers, pulled_to = NULL")
    conn.execute("""UPDATE handles SET came_with = NULL, yours = CASE WHEN platform_user_id LIKE 'name:%%' AND person_id = %s THEN 'guess' END""",
                 (db.me_person_id(conn),))
    conn.commit()


def _here(conn) -> dict:
    """As in test_not_me.py. Nothing notes that an older chat is your own account's, which it is where it is nobody else's."""
    return {what: sorted(re.sub(r',(user11|"name:Sam Orlo")\)', ',"")', str(r)) for r in rows) for what, rows in _stored(conn).items()}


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
    assert "An export told that older messages are Robin Vale's too" in page and "The picture kept as yours" not in page
    people = _one(conn, "SELECT count(*) FROM persons")
    _back(conn, "user33")
    assert _one(conn, "SELECT count(*) FROM persons") == people
    assert _here(conn) == never
    assert not_me.left_over(conn) == {} and _web().get(f"/settings/account/not-me/{handle}", follow_redirects=False).status_code == 303


@pytest.mark.parametrize("newer", [True, False], ids=["a newer export", "one more chat was known"])
def test_someone_can_be_taken_back_again(conn, load, done, newer):  # noqa: F811
    """The first time left some, as the exports had told only a part."""
    load(YOURS)
    load(THEIRS)
    _join(conn, "user33")
    _older(conn)
    handle = _handle(conn, "user33")[0]
    if not newer:
        conn.execute("UPDATE messages SET sent_as = %s WHERE is_me AND chat_id = (SELECT min(chat_id) FROM messages WHERE sender_person_id <> %s)",
                     (handle, db.me_person_id(conn)))
        conn.commit()
    _back(conn, "user33")
    if newer:
        load(_full(ROBIN, _chat(ARI, [ROBIN, ARI, ROBIN, ARI])))
    else:
        done(THEIRS, YOURS)
    shown = not_me.preview(conn, cfg.Config.load(conn), handle)["shown"]
    conn.commit()
    assert _web().post(f"/settings/account/not-me/{handle}", data={"shown": shown}, follow_redirects=False).status_code == 303
    assert _one(conn, "SELECT count(*) FROM messages m JOIN chats ch ON ch.id = m.chat_id WHERE ch.title LIKE 'Ari%%' AND ch.skipped_reason IS NULL") == 0
    assert not_me.left_over(conn) == {}


def test_the_page_says_which_older_chats_go_on_counting(conn, load, done):  # noqa: F811
    """A message that the newest export doesn't have any more, and a chat that they only read."""
    load(YOURS)
    load(_full(ROBIN, _chat(ARI, [ROBIN, ARI, ROBIN]), _chat(OLD_SAM, [OLD_SAM] * 2)))
    _join(conn, "user33")
    _older(conn)
    newest = _chat(ARI, [ROBIN, ARI, ROBIN, ROBIN])
    del newest["messages"][0]
    done(_full(ROBIN, newest, _chat(OLD_SAM, [OLD_SAM] * 2)))
    page = _text(f"/settings/account/not-me/{_handle(conn, 'user33')[0]}")
    _back(conn, "user33")
    assert "The chat with Ari Stone. Isn't it yours? Delete it on the Chats page." in page
    assert "1 older chat in which only the other side wrote. Delete" in page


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
    yours = _full(SAM, _chat(KAI, [SAM, KAI, SAM, KAI]))
    for m in yours["chats"]["list"][0]["messages"]:
        m["text"] = f"hello {m['id']}"
    load(yours)
    _older(conn)
    conn.execute("UPDATE messages SET sent_at = sent_at - interval '8 hours'")
    conn.commit()
    done(yours)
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


@pytest.mark.parametrize("kind", ["private_supergroup", "private_group", "html"])
def test_a_group_goes_on_counting_as_nothing_tells_whether_you_are_in_it(conn, load, done, kind):  # noqa: F811
    """Also where only their export is read, and at the imports after that. The page says so."""
    def group(*senders):
        return _chat(701, senders, kind, "Quill Club")
    if kind == "html":
        yours, theirs, newer, uid = (KAI, [SAM, KAI]), (ARI, [ROBIN, ARI]), (ARI, [ROBIN, ARI, ROBIN]), "name:Robin Vale"
    else:
        yours = _full(SAM, _chat(KAI, [SAM, KAI]))
        theirs, newer, uid = _full(ROBIN, group(ROBIN, KAI)), _full(ROBIN, group(ROBIN, KAI, KAI)), "user33"
    load(yours)
    load(theirs)
    _join(conn, uid)
    if kind == "html":  # an HTML export doesn't say whether a group is large
        conn.execute("UPDATE chats SET kind = 'group', counterpart_person_id = NULL, title = 'Quill Club' WHERE title = 'Ari Stone'")
    _older(conn)
    before = _all(conn)
    done(theirs)
    assert _all(conn) == before
    assert "The group Quill Club. Not in it? Keep it out on the Chats page." in _text(f"/settings/account/not-me/{_handle(conn, uid)[0]}")
    _back(conn, uid)
    counts = "SELECT count(*) FROM chats WHERE title = 'Quill Club' AND skipped_reason IS NULL"
    assert _one(conn, counts) == 1
    if kind == "private_supergroup":  # a small one is theirs once a newer export has all of it
        load(newer)
        assert _one(conn, counts) == 1


def test_a_chat_you_kept_out_isnt_brought_back_by_your_other_account(conn, load, done):  # noqa: F811
    from tealeaves import chats
    load(_full(SAM, _chat(KAI, [SAM, KAI])))
    load(_full(ROBIN, _chat(ARI, [ROBIN, ARI])))
    _join(conn, "user33")
    _older(conn)
    chats.keep_out_all(conn, [_one(conn, "SELECT id FROM chats WHERE platform_chat_id = '22'")])
    conn.commit()
    done(_full(SAM, _chat(KAI, [SAM, KAI])))
    load(_full(ROBIN, _chat(KAI, [ROBIN, KAI, KAI])))
    assert _one(conn, "SELECT count(*) FROM chats WHERE split_part(platform_chat_id, '@', 1) = '22' AND skipped_reason IS NULL") == 0


def test_a_group_isnt_counted_twice_before_the_rest_is_given_back(conn, load, done):  # noqa: F811
    theirs, yours = (_full(who, _chat(700, [who, KAI], "private_group", "Book club", first)) for who, first in ((ROBIN, 1), (SAM, 30)))
    load(theirs)
    load(yours)
    _join(conn, "user11")
    _older(conn)
    _back(conn, "user33")
    done(theirs)
    load(_full(SAM, _chat(700, [SAM, KAI, SAM], "private_group", "Book club", 30)))
    each = conn.execute("""SELECT count(*), count(DISTINCT sent_at) FROM messages m JOIN chats ch ON ch.id = m.chat_id
                           WHERE split_part(platform_chat_id, '@', 1) = '700' AND skipped_reason IS NULL""").fetchone()
    assert each[0] == each[1] >= 3


def test_forgetting_them_takes_what_is_left_too(conn, load, done):  # noqa: F811
    from tealeaves.privacy import forget
    load(YOURS)
    load(THEIRS)
    _join(conn, "user33")
    _older(conn)
    _back(conn, "user33")
    done(THEIRS, YOURS)
    left = [r[0] for r in conn.execute("SELECT id FROM messages WHERE is_me AND sent_as = ANY(%s)", (list(not_me.left_over(conn)),))]
    assert left
    forget.forget(conn, _one(conn, "SELECT person_id FROM handles WHERE platform_user_id = 'user33'"))
    conn.commit()
    assert _one(conn, "SELECT count(*) FROM messages WHERE id = ANY(%s)", left) == 0 and not_me.left_over(conn) == {}


def test_deleting_their_chats_leaves_no_note_of_someone_who_is_gone(conn, load, done):  # noqa: F811
    from tealeaves import chats
    load(_full(ROBIN, _chat(ARI, [ROBIN, ARI]), _chat(SAM, [ROBIN, SAM])))
    load(_full(SAM, _chat(KAI, [SAM, KAI])))
    _join(conn, "user11")
    _older(conn)
    _back(conn, "user33")
    done(_full(ROBIN, _chat(ARI, [ROBIN, ARI]), _chat(SAM, [ROBIN, SAM])))
    assert not_me.left_over(conn)
    for chat in [r[0] for r in conn.execute("SELECT id FROM chats WHERE split_part(platform_chat_id, '@', 1) IN ('11', '33')")]:
        chats.delete(conn, chat, keep_out=False)
    conn.commit()
    assert _one(conn, "SELECT count(*) FROM messages WHERE sent_as IS NOT NULL AND sent_as NOT IN (SELECT id FROM handles)") == 0


def test_with_nobody_known_any_more_the_exports_can_still_be_read(conn, load, done):  # noqa: F811
    load(THEIRS)
    _older(conn)
    _back(conn, "user33")
    assert "Read the exports again" in _web().get("/settings/account").text
    done(THEIRS)
    assert "Give them back" in _text("/settings/account")


@pytest.mark.parametrize("wrapped", [False, True], ids=["json", "zip"])
def test_the_import_page_takes_the_same_file_again_for_it(conn, load, done, wrapped, monkeypatch):  # noqa: F811
    import io
    import zipfile
    load(YOURS)
    data = json.dumps(YOURS).encode()
    if wrapped:
        with zipfile.ZipFile(packed := io.BytesIO(), "w") as z:
            z.writestr("ChatExport/result.json", data)
        data = packed.getvalue()
    name = "export.zip" if wrapped else "result.json"

    def post():
        return _web().post("/import", files={"file": (name, data)}, follow_redirects=False).headers["location"]
    assert "duplicate=" in post()
    _older(conn)
    assert "read_again=1" in (to := post())
    assert "for who sent your older messages" in _text(to.partition("#")[0])
    monkeypatch.setattr(svc.time, "sleep", lambda s: None)
    (done.folder.parent / "failed").mkdir()
    assert [r["status"] for r in svc.scan_inbox(cfg.Config.load(conn))] == ["read again"]
    assert who_sent.unknown(conn) == 0 and _one(conn, "SELECT count(*) FROM imports") == 1


def test_an_error_in_it_leaves_the_import_done(conn, load, monkeypatch):  # noqa: F811
    load(_full(SAM, _chat(KAI, [SAM, KAI])))
    _older(conn)
    monkeypatch.setattr(who_sent, "read", lambda conn, chats: 1 / 0)
    load(_full(SAM, _chat(KAI, [SAM, KAI, SAM])))
    assert _one(conn, "SELECT status FROM imports ORDER BY id DESC LIMIT 1") == "done"


@pytest.mark.parametrize("hard", [False, True])
def test_a_reading_that_was_stopped(conn, load, done, monkeypatch, hard):  # noqa: F811
    """A restart starts it anew. One that the importer didn't survive isn't tried at each start."""
    load(YOURS)
    _older(conn)
    (done.folder / "1.json").write_text(json.dumps(YOURS))
    _web().post("/settings/account/who-sent", follow_redirects=False)
    with monkeypatch.context() as m:
        if hard:
            m.setattr(svc, "import_path", lambda *a: (_ for _ in ()).throw(KeyboardInterrupt))
        else:
            m.setattr(svc, "_stopping", True)
        with pytest.raises(KeyboardInterrupt if hard else SystemExit):
            svc.read_again(cfg.Config.load(conn))
    svc.read_again(cfg.Config.load(conn))
    assert bool(who_sent.state(conn).get("failed")) is hard and not who_sent.waits(conn)
    assert (who_sent.unknown(conn) == 0) is not hard


def test_a_restart_in_the_middle_of_a_file_starts_it_anew(conn, load, done, monkeypatch):  # noqa: F811
    """One large file takes longer than Docker waits, so it stops between two chats, with what it has read."""
    both = _full(SAM, _chat(KAI, [SAM, KAI]), _chat(ROBIN, [SAM, ROBIN]))
    load(both)
    _older(conn)
    here = who_sent.unknown(conn)
    (done.folder / "1.json").write_text(json.dumps(both))
    _web().post("/settings/account/who-sent", follow_redirects=False)
    read = who_sent.Reading.read

    def then_stop(self, chat):
        read(self, chat)
        m.setattr(svc, "_stopping", True)
    with monkeypatch.context() as m:
        m.setattr(who_sent.Reading, "read", then_stop)
        with pytest.raises(SystemExit):
            svc.read_again(cfg.Config.load(conn))
    conn.rollback()
    assert 0 < who_sent.unknown(conn) < here and who_sent.waits(conn)
    svc.read_again(cfg.Config.load(conn))
    assert who_sent.unknown(conn) == 0 and who_sent.state(conn)["done"] and not who_sent.state(conn).get("failed")


@pytest.mark.parametrize("large", [False, True])
def test_a_chat_noted_as_another_accounts_isnt_looked_at(conn, load, large):  # noqa: F811
    """Two accounts number their messages on their own, so one number at the same second is two messages. A large group has one
    number for everyone."""
    load(YOURS)
    theirs = conn.execute("""INSERT INTO handles (person_id, platform, platform_user_id)
                             SELECT id, 'telegram', 'user77' FROM persons ORDER BY id LIMIT 1 RETURNING id""").fetchone()[0]
    conn.execute("UPDATE messages SET sent_as = NULL")
    conn.execute("UPDATE chats SET account = %s, shared_numbers = %s", (theirs, large))
    conn.commit()
    before = who_sent.unknown(conn)
    from tealeaves.importers import telegram_desktop as td
    chats, _ = td.parse_export(YOURS, cfg.tz(cfg.Config.load(conn)), None)
    td._say_whose(chats, td.account_id(YOURS), None)
    assert all(c.account == "user11" for c in chats)
    found = who_sent.read(conn, chats)
    assert (found == before > 0) is large and (found == 0) is not large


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
    assert "Reading the exports again finds it out" in _text(here)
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
    assert "were read again today at" in page and "1 of the 2 files couldn't be read" in page and "You can upload an export again on Import" in page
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
        m.setattr(who_sent, "Reading", lambda conn: 1 / 0)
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
    monkeypatch.setattr(Request, "state", property(lambda self: SimpleNamespace(account={"access": "user", "name": "Kim", "id": 2})), raising=False)
    for path in (f"/settings/account/not-me/{_handle(conn, 'user11')[0]}", "/settings/account"):
        page = _web().get(path).text
        assert "from before tealeaves 0.14.0" in page and "who-sent\"" not in page.replace('data-key="who-sent"', ""), path
