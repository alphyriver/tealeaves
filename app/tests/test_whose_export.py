"""Whose export it is, once tealeaves knows you (#550): nobody becomes you by an export, and the import's page asks. Invented
names only. Needs DATABASE_URL (see conftest.py).
"""
import asyncio
import json
import os
import re
import threading
import types
from pathlib import Path

import pytest
from test_beside_other_scripts import _anon

from tealeaves import config as cfg
from tealeaves import db, own_accounts
from tealeaves.importers import telegram_desktop, telegram_html

pytestmark = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")

SAM, KAI, ROBIN, ARI, OLD_SAM, SHORT = 11, 22, 33, 44, 55, 66
NAMES = {SHORT: "Sam", SAM: "Sam Orlo", KAI: "Kai Moreau", ROBIN: "Robin Vale", ARI: "Ari Stone", OLD_SAM: "Sam Before"}


def _chat(cid, senders, kind="personal_chat", name=None, first=1, text="hello"):
    return {"name": name or NAMES.get(cid, "Book club"), "type": kind, "id": cid, "messages": [
        {"id": i, "type": "message", "date": f"2026-12-01T09:{i:02d}:00", "from": NAMES[s], "from_id": f"user{s}", "text": text}
        for i, s in enumerate(senders, first)]}


def _full(who, *chats):
    first, last = NAMES[who].split()
    return {"personal_information": {"user_id": who, "first_name": first, "last_name": last, "username": f"@{first.lower()}_{who}"},
            "chats": {"list": list(chats)}}


def _page(title, senders):
    messages = "".join(
        f'<div class="message default" id="message{i}"><div class="body"><div class="date details" title="01.12.2026 09:{i:02d}:00">'
        f'</div><div class="from_name">{NAMES[s]}</div><div class="text">hello</div></div></div>' for i, s in enumerate(senders, 1))
    return f'<div class="page_header"><div class="text bold">{NAMES[title]}</div></div><div class="history">{messages}</div>'


@pytest.fixture()
def load(conn, tmp_path):
    """Import a JSON export (a dict) or an HTML export of one chat ((title, senders)), with these settings."""
    def load(data, **me):
        at = tmp_path / f"export{len(list(tmp_path.iterdir()))}"
        c = cfg.Config.load(conn)
        c.data["me"].update(me)
        if isinstance(data, tuple):
            at.mkdir()
            (at / "messages.html").write_text(_page(*data))
            res = telegram_html.import_dir(conn, at, c)
        else:
            at.write_text(json.dumps(data))
            res = telegram_desktop.import_file(conn, at, c)
        conn.commit()
        return res["import_id"]
    return load


def _one(conn, sql, *args):
    row = conn.execute(sql, args).fetchone()
    conn.commit()
    return row and row[0]


def _handle(conn, uid):
    """(the number, whether it is yours, the mark) of a handle."""
    row = conn.execute("SELECT id, person_id = %s, yours FROM handles WHERE platform_user_id = %s",
                       (db.me_person_id(conn), uid)).fetchone()
    conn.commit()
    return row


def _asked(conn, iid):
    """The id of the sender this import asks about."""
    return _one(conn, """SELECT h.platform_user_id FROM imports i JOIN handles h ON h.id = (i.report->>'asked')::bigint
                         WHERE i.id = %s AND h.yours = 'ask'""", iid)


def _mine(conn):
    """The ids that the messages counted as yours came under, one for each."""
    rows = conn.execute("""SELECT h.platform_user_id FROM messages m LEFT JOIN handles h ON h.id = m.sent_as
                           WHERE m.is_me ORDER BY 1""").fetchall()
    conn.commit()
    return [r[0] for r in rows]


def _web():
    from fastapi.testclient import TestClient

    from tealeaves.api.app import app
    return TestClient(app, headers={"origin": "http://testserver"})


def _text(path):
    r = _web().get(path)
    assert r.status_code == 200
    return " ".join(re.sub(r"<[^>]+>", " ", r.text).replace("&#39;", "'").split())


def _answer(handle, answer, **more):
    return _web().post(f"/import/whose/{handle}", data={"answer": answer, **more}, follow_redirects=False)


def _yes(conn, handle):
    """A yes on the page that says what goes."""
    shown = own_accounts.question(conn, handle)["shown"]
    conn.commit()
    return _answer(handle, "yes", shown=shown)


YOURS = [(KAI, [SAM, KAI]), _full(SAM, _chat(KAI, [SAM, KAI])), _chat(KAI, [SAM, KAI])]
THEIRS = [((ARI, [ROBIN, ARI]), "name:Robin Vale"), (_full(ROBIN, _chat(ARI, [ROBIN, ARI])), "user33"),
          (_chat(ARI, [ROBIN, ARI]), "user33"), (_chat(ROBIN, [ROBIN], "saved_messages"), None)]


@pytest.mark.parametrize("yours", YOURS, ids=["html", "full", "one chat"])
@pytest.mark.parametrize("theirs, who", THEIRS, ids=["html", "full", "one chat", "saved"])
def test_someone_elses_export_makes_nobody_you_and_asks(conn, load, yours, theirs, who):
    load(yours)
    before = _mine(conn)
    iid = load(theirs)
    assert _mine(conn) == before
    assert _asked(conn, iid) == who  # Saved Messages aren't stored, so there is nobody to ask about
    assert _one(conn, "SELECT report->>'owner' FROM imports WHERE id = %s", iid) is None  # one question at a time


@pytest.mark.parametrize("theirs", [(SAM, [ROBIN, SAM]), _chat(SAM, [ROBIN, SAM])], ids=["html", "json"])
def test_in_a_chat_with_you_the_other_sender_is_your_contact(conn, load, theirs):
    load(_full(SAM, _chat(KAI, [SAM, KAI])))
    iid = load(theirs)
    assert _asked(conn, iid) is None and not _handle(conn, "user33" if isinstance(theirs, dict) else "name:Robin Vale")[1]


def test_a_chat_with_you_by_name_asks_nothing_while_only_your_name_is_known(conn, load):
    load((KAI, [SAM, KAI]))
    assert _asked(conn, load(_chat(SAM, [ROBIN, SAM]))) is None


@pytest.mark.parametrize("theirs, uid", [((ARI, [ROBIN, ARI]), "name:Robin Vale"),
                                         (_full(ROBIN, _chat(ARI, [ROBIN, ARI])), "user33")], ids=["html", "full"])
def test_a_contact_keeps_everything_when_their_export_is_uploaded(conn, load, theirs, uid):
    load(_full(SAM, _chat(ROBIN, [SAM, ROBIN])))
    if uid.startswith("name:"):
        load((ROBIN, [SAM, ROBIN]))
    pid = _one(conn, "SELECT person_id FROM handles WHERE platform_user_id = %s", uid)
    conn.execute("UPDATE persons SET notes = 'met at the pool', relationship_tag = 'friend', tracked = true WHERE id = %s", (pid,))
    conn.commit()
    before = _mine(conn)
    iid = load(theirs)
    assert _one(conn, "SELECT notes FROM persons WHERE id = %s", pid) == "met at the pool" and _mine(conn) == before
    q = own_accounts.question(conn, _handle(conn, uid)[0])
    conn.commit()
    assert q["before"] == 1 and q["lost"] == ["your notes", "the tag", "tracking"]
    # A yes says first what goes, and nothing changes until it is given there
    r = _answer(q["id"], "yes")
    assert r.headers["location"] == f"/import/whose/{q['id']}" and _mine(conn) == before
    said = _text(r.headers["location"])
    assert "2 messages from Robin Vale count as yours, 1 of them from other imports" in said
    assert "with your notes, the tag and tracking. You can take Robin Vale back later" in said
    r = _yes(conn, q["id"])
    assert r.headers["location"] == f"/import/history/{iid}" and _handle(conn, uid)[1:] == (True, "sure")
    assert _one(conn, "SELECT count(*) FROM persons WHERE id = %s", pid) == 0 and _mine(conn).count(uid) == 2


def test_a_second_account_of_yours_is_joined_by_a_yes(conn, load):
    load(_full(SAM, _chat(KAI, [SAM, KAI])))
    iid = load(_full(OLD_SAM, _chat(KAI, [OLD_SAM, KAI], first=11)))
    said = _text(f"/import/history/{iid}")
    assert "Is this your export? It is from Sam Before (Telegram id 55), who counts as someone else until you answer." in said
    assert "Sam Before. Is that also you?" in _text("/") and "Is Sam Before also you?" in _text("/import")
    assert _mine(conn) == ["user11"]
    _answer(_handle(conn, "user55")[0], "yes")
    assert _mine(conn) == ["user11", "user55"] and _handle(conn, "user55")[1:] == (True, "sure")
    assert "You said that Sam Before (Telegram id 55) is also you" in _text(f"/import/history/{iid}")
    assert "also you?" not in _text("/") + _text("/import")
    # and from here on it counts, with no question
    iid = load(_full(OLD_SAM, _chat(KAI, [OLD_SAM, KAI, OLD_SAM], first=21)))
    assert _asked(conn, iid) is None and _mine(conn).count("user55") == 3


def test_a_no_is_remembered_and_lists_the_chats_it_added(conn, load):
    load(_full(SAM, _chat(KAI, [SAM, KAI])))
    iid = load(_full(ROBIN, _chat(ARI, [ROBIN, ARI])))
    handle = _handle(conn, "user33")[0]
    assert _answer(handle, "no").headers["location"] == f"/import/history/{iid}"
    said, chat = _text(f"/import/history/{iid}"), _one(conn, "SELECT id FROM chats WHERE title = 'Ari Stone'")
    assert "who you said is someone else. No export with this Telegram id asks again" in said and "These chats came with it" in said and "Ari Stone , 2 messages" in said
    assert f'href="/chats/{chat}"' in _web().get(f"/import/history/{iid}").text
    again = load(_full(ROBIN, _chat(ARI, [ROBIN, ARI, ROBIN])))
    assert _asked(conn, again) is None and _handle(conn, "user33")[1:] == (False, "no") and _mine(conn) == ["user11"]
    assert "who you said is someone else" in _text(f"/import/history/{again}")
    # Pressed by mistake: it can still be a yes
    _yes(conn, handle)
    assert _handle(conn, "user33")[1:] == (True, "sure")


@pytest.mark.parametrize("theirs, uid", [((ARI, [ROBIN, ARI]), "name:Robin Vale"), (_full(ROBIN, _chat(ARI, [ROBIN, ARI])), "user33"),
                                         (_chat(ARI, [ROBIN, ARI]), "user33")], ids=["html", "full", "one chat"])
def test_someone_who_isnt_you_is_never_guessed_either(conn, load, theirs, uid):
    """Also while nobody is known, as after an account was taken back (#547)."""
    pid = _one(conn, "INSERT INTO persons (display_name) VALUES ('Robin Vale') RETURNING id")
    conn.execute("INSERT INTO handles (person_id, platform, platform_user_id, yours) VALUES (%s, 'telegram', %s, 'no')", (pid, uid))
    conn.commit()
    iid = load(theirs)
    assert _mine(conn) == [] and _handle(conn, uid)[1:] == (False, "no") and _asked(conn, iid) is None
    said = _text(f"/import/history/{iid}")  # and the page doesn't say how to make it yours
    assert "who you said is someone else" in said and "Your messages" not in said


@pytest.mark.parametrize("data, uid, how", [
    ((KAI, [SAM, KAI]), "name:Sam Orlo", "guess"), (_chat(KAI, [SAM, KAI]), "user11", "guess"),
    (_full(SAM, _chat(KAI, [SAM, KAI])), "user11", "export")], ids=["html", "one chat", "full"])
def test_the_first_export_still_says_who_you_are_and_how_it_is_known(conn, load, data, uid, how):
    iid = load(data)
    assert _handle(conn, uid)[1:] == (True, how) and _mine(conn) == [uid] and _asked(conn, iid) is None


def test_something_better_replaces_how_it_is_known_and_nothing_worse(conn, load):
    load(_chat(KAI, [SAM, KAI]))
    load(_full(SAM, _chat(KAI, [SAM, KAI, SAM])))
    assert _handle(conn, "user11")[2] == "export"
    load(_chat(KAI, [SAM, KAI, SAM, SAM]), telegram_user_id=SAM)
    assert _handle(conn, "user11")[2] == "sure"
    load(_full(SAM, _chat(KAI, [SAM, KAI, SAM, SAM, SAM])))
    assert _handle(conn, "user11")[2] == "sure"


@pytest.mark.parametrize("how", ["setting", "connected"])
@pytest.mark.parametrize("theirs", [t for t, _ in THEIRS[:3]], ids=["html", "full", "one chat"])
def test_an_id_you_gave_is_knowing_you_before_anything_is_imported(conn, load, how, theirs):
    if how == "connected":
        conn.execute("INSERT INTO telegram_account (id, user_id, display_name) VALUES (1, %s, 'Sam Orlo') "
                     "ON CONFLICT (id) DO UPDATE SET user_id = EXCLUDED.user_id", (SAM,))
        conn.commit()
    iid = load(theirs, **({"telegram_user_id": SAM} if how == "setting" else {}))
    assert _mine(conn) == [] and _asked(conn, iid)


@pytest.mark.parametrize("known", ["account", "typed", "shown"])
def test_your_own_name_in_an_html_chat_is_you(conn, load, known):
    if known == "account":
        load(_full(SAM, _chat(KAI, [SAM, KAI])))
    elif known == "shown":
        load((KAI, [SAM, KAI]))
    iid = load((ARI, [SAM, ARI]), names=["Sam Orlo"] if known == "typed" else [])
    assert _handle(conn, "name:Sam Orlo")[1:] == (True, "sure" if known == "typed" else "guess") and _asked(conn, iid) is None


@pytest.mark.parametrize("known", ["account", "shown"])
def test_a_contact_who_shares_a_name_you_typed_stays_a_contact(conn, load, known):
    """Your own export, of your chat with someone you saved as Sam, which people call you too."""
    load(_full(SAM, _chat(KAI, [SAM, KAI])) if known == "account" else (KAI, [SAM, KAI]))
    before = _mine(conn)
    iid = load((SHORT, [SAM, SHORT, SHORT]), names=["Sam"])
    assert _mine(conn) == sorted([*before, "name:Sam Orlo"]) and _asked(conn, iid) is None
    assert _handle(conn, "name:Sam")[1:] == (False, None)
    if known == "shown":  # a JSON export of the same chat asks about your account rather than saying nothing
        assert _asked(conn, load(_chat(SHORT, [SAM, SHORT]), names=["Sam"])) == "user11"


def test_a_name_kept_from_someone_elses_account_isnt_yours(conn, load):
    from tealeaves import chats
    load(_full(SAM, _chat(KAI, [SAM, KAI])))
    load(_full(ROBIN, _chat(ROBIN, [ROBIN], "saved_messages")))  # nothing of it was stored but the name
    assert _asked(conn, load((ARI, [ROBIN, ARI]))) == "name:Robin Vale" and _mine(conn) == ["user11"]
    chats.delete(conn, _one(conn, "SELECT id FROM chats WHERE title = 'Ari Stone'"), keep_out=False)
    conn.commit()
    assert _asked(conn, load((ARI, [ROBIN, ARI, ROBIN]))) == "name:Robin Vale"


def test_after_a_no_a_chat_with_messages_of_yours_is_marked(conn, load):
    load(_full(SAM, _chat(ARI, [SAM, ARI, SAM])))
    iid = load(_full(ROBIN, _chat(ARI, [ROBIN, ARI], first=11)))
    _answer(_handle(conn, "user33")[0], "no")
    said = _text(f"/import/history/{iid}")
    assert "Ari Stone , 2 messages" in said and "from others" not in said  # a chat of its own (#668)
    load(_full(SAM, _chat(99, [SAM, ARI, SAM], "private_supergroup")))
    iid = load(_full(ROBIN, _chat(99, [ROBIN, ARI], "private_supergroup", first=11)))
    said = _text(f"/import/history/{iid}")
    assert "These chats came with it" not in said and "Delete removes those too" in said
    assert "Book club , 2 messages from this export and 3 from others" in said


def test_a_yes_first_says_what_else_hangs_on_a_contact(conn, load):
    load(_full(SAM, _chat(ROBIN, [SAM, SAM])))  # who never answered
    load(_full(ROBIN, _chat(ARI, [ROBIN, ARI])))
    handle, pid = _handle(conn, "user33")[0], _one(conn, "SELECT person_id FROM handles WHERE platform_user_id = 'user33'")
    conn.execute("INSERT INTO annotations (at, person_id, kind, text) VALUES (now(), %s, 'life_event', 'moved')", (pid,))
    conn.commit()
    said = _text(_answer(handle, "yes").headers["location"])
    assert "Your one-to-one chat with Robin Vale becomes a chat with yourself" in said and "Life events and follow-ups saved with" in said
    assert _handle(conn, "user33")[1:] == (False, "ask")


def test_an_import_that_was_stopped_has_its_question(conn, load, monkeypatch):
    from tealeaves.importers import common
    load(_full(SAM, _chat(KAI, [SAM, KAI])))
    monkeypatch.setattr("tealeaves.importers.telegram_desktop.finish_import", lambda *a: 1 / 0)
    monkeypatch.setattr("tealeaves.importers.telegram_desktop.fail_import", lambda conn, *a: conn.rollback())  # killed: nothing is said
    with pytest.raises(ZeroDivisionError):
        load(_full(ROBIN, _chat(ARI, [ROBIN, ARI])))
    common.recover_interrupted(conn)
    conn.commit()
    iid = _one(conn, "SELECT max(id) FROM imports")
    assert _asked(conn, iid) == "user33" and "Is this your export?" in _text(f"/import/history/{iid}")
    assert not own_accounts.question(conn, _handle(conn, "user33")[0])["confirm"]


def test_the_groups_of_a_full_export_count_its_own_account(conn, load):
    load(_full(SAM, _chat(KAI, [SAM, KAI])))
    load(_full(ROBIN, _chat(99, [KAI, ARI], "private_group")))
    assert _one(conn, "SELECT member_count FROM chats WHERE platform_chat_id LIKE %s", "99@%") == 3  # and you aren't in it


@pytest.mark.parametrize("theirs", [t for t, _ in THEIRS[:3]], ids=["html", "full", "one chat"])
def test_an_import_that_breaks_halfway_still_asks(conn, load, monkeypatch, theirs):
    from tealeaves.importers import common
    load(_full(SAM, _chat(KAI, [SAM, KAI])))
    if isinstance(theirs, dict) and "chats" in theirs:
        theirs = {**theirs, "chats": {"list": [*theirs["chats"]["list"], _chat(KAI, [ROBIN, KAI])]}}
    real, seen = common.queue_post_import, []
    monkeypatch.setattr(common, "word_count", lambda body: seen.append(1) or (1 / 0 if len(seen) == 4 else 1))
    for name in ("telegram_desktop", "telegram_html"):  # one chat: it breaks once that is stored
        monkeypatch.setattr(f"tealeaves.importers.{name}.queue_post_import", lambda *a: 1 / 0 if len(seen) < 4 else real(*a))
    with pytest.raises(ZeroDivisionError):
        load(theirs)
    conn.rollback()
    assert [q["name"] for q in own_accounts.open_questions(conn)] == ["Robin Vale"]
    assert _asked(conn, _one(conn, "SELECT max(id) FROM imports"))


def test_a_yes_while_an_import_stores_a_chat_changes_nothing_and_says_so(conn, load, monkeypatch):
    import psycopg

    from tealeaves import chats
    load(_full(SAM, _chat(KAI, [SAM, KAI])))
    load(_full(ROBIN, _chat(ARI, [ROBIN, ARI])))
    handle = _handle(conn, "user33")[0]
    monkeypatch.setattr(chats, "PAGE_WAITS_S", 1)
    with psycopg.connect(os.environ["DATABASE_URL"]) as importer:
        chats.hold_people(importer)
        to = _answer(handle, "yes").headers["location"]
    assert to.startswith(f"/import/whose/{handle}?error=") and _handle(conn, "user33")[1:] == (False, "ask")
    assert "your answer wasn't saved" in _text(to)


def test_a_name_is_kept_only_after_a_forget_that_came_first(conn, load, tmp_path):
    """Their export is read while they are being forgotten: it waits, and then knows it."""
    import psycopg

    from tealeaves.privacy import forget, own_names
    load(_full(SAM, _chat(KAI, [SAM, KAI])))
    load(_full(ROBIN, _chat(ARI, [ROBIN, ARI])))
    pid = _one(conn, "SELECT person_id FROM handles WHERE platform_user_id = 'user33'")
    path, c, imported = tmp_path / "theirs", cfg.Config.load(conn), []
    path.write_text(json.dumps(_full(ROBIN, _chat(ARI, [ROBIN, ARI, ROBIN]))))
    conn.commit()

    def read():
        with psycopg.connect(os.environ["DATABASE_URL"]) as importer:
            telegram_desktop.import_file(importer, path, c)
            imported.append(True)
    forget.forget(conn, pid)
    reading = threading.Thread(target=read)
    reading.start()
    reading.join(1.5)
    waited = not imported
    conn.commit()
    reading.join(60)
    assert waited and imported and _one(conn, "SELECT count(*) FROM own_names WHERE abs(user_id) = 33") == 0
    assert own_names.known(conn) == (["Sam Orlo"], ["sam_11"])


def test_the_question_goes_with_the_person(conn, load):
    from tealeaves import chats
    from tealeaves.privacy import forget
    load(_full(SAM, _chat(KAI, [SAM, KAI])))
    first = load(_full(ROBIN, _chat(ARI, [ROBIN, ARI])))
    second = load(_full(OLD_SAM, _chat(KAI, [OLD_SAM], first=31)))
    forget.forget(conn, _one(conn, "SELECT person_id FROM handles WHERE platform_user_id = 'user33'"))
    for (cid,) in conn.execute("SELECT id FROM chats WHERE title = 'Kai Moreau'").fetchall():
        chats.delete(conn, cid)
    conn.commit()
    assert own_accounts.open_questions(conn) == []
    assert "Is this your export?" not in _text(f"/import/history/{first}") + _text(f"/import/history/{second}")
    assert _answer(12345, "yes").headers["location"] == "/import"


# ---- what a yes takes along ----

def _contact(conn, uid, **columns):
    """The person with this handle, with these columns set."""
    pid = _one(conn, "SELECT person_id FROM handles WHERE platform_user_id = %s", uid)
    for column, value in columns.items():
        conn.execute(f"UPDATE persons SET {column} = %s WHERE id = %s", (value, pid))
    conn.commit()
    return pid


@pytest.mark.parametrize("known", [True, False], ids=["you are known", "nobody is"])
@pytest.mark.parametrize("theirs", [(ARI, [SHORT, ARI]), (KAI, [SHORT, ARI, ROBIN])], ids=["one-to-one", "group"])
def test_a_name_of_yours_that_a_contact_has_is_asked_about(conn, load, known, theirs):
    """You typed Sam under your names, and a contact is called Sam."""
    if known:
        load((SHORT, [SAM, SHORT]))
    else:
        load((ROBIN, [SHORT, ARI, KAI]))
    pid = _contact(conn, "name:Sam", notes="met at the pool")
    before = _mine(conn)
    iid = load(theirs, names=["Sam"])
    assert _asked(conn, iid) == "name:Sam" and _mine(conn) == before
    assert _one(conn, "SELECT notes FROM persons WHERE id = %s", pid) == "met at the pool"
    _answer(_handle(conn, "name:Sam")[0], "no")
    assert _asked(conn, load((theirs[0], [*theirs[1], SHORT]), names=["Sam"])) is None
    assert _handle(conn, "name:Sam")[1:] == (False, "no")


def test_a_group_asks_only_whether_that_sender_is_you(conn, load):
    """Your own export of a group in which a contact with a name of yours wrote: a yes to "Is this your export?" would be true,
    and would join them to you."""
    load((ROBIN, [SAM, ROBIN]))
    load((SHORT, [SAM, SHORT]))
    iid = load((KAI, [SHORT, ARI, ROBIN]), names=["Sam"])
    handle = _handle(conn, "name:Sam")[0]
    said, whose, everywhere = _text(f"/import/history/{iid}"), _text(f"/import/whose/{handle}"), _text("/import") + _text("/")
    assert "Is Sam you? Sam wrote in this export. That is one of your names" in said
    assert "Sam wrote in an HTML export you uploaded, and that is one of your names." in whose
    assert "Sam wrote in an export you uploaded, and that is one of your names. Is that you?" in everywhere
    for page in (said, whose, everywhere):
        assert "your export?" not in page and "from Sam" not in page.replace("messages from Sam", "") and "someone else's" not in page
    _answer(handle, "no")
    said = _text(f"/import/history/{iid}")
    assert "You said that Sam in this export is someone else." in said
    assert "These chats came with it" not in said and "It also added messages" not in said and "is from Sam" not in said


def test_an_export_from_them_is_asked_about_as_theirs_also_after_a_group(conn, load):
    load((ROBIN, [SAM, ROBIN]))
    load((SHORT, [SAM, SHORT]))
    group = load((KAI, [SHORT, ARI, ROBIN]), names=["Sam"])
    theirs = load((ARI, [SHORT, ARI]), names=["Sam"])
    assert "Is Sam you?" in _text(f"/import/history/{group}")
    assert "Is this your export? It is from Sam" in _text(f"/import/history/{theirs}")
    assert "An export you uploaded is from Sam. Is that also you?" in _text("/")
    _answer(_handle(conn, "name:Sam")[0], "no")
    assert "These chats came with it" in _text(f"/import/history/{theirs}")
    assert "These chats came with it" not in _text(f"/import/history/{group}")


def test_an_answer_leads_to_the_export_that_lists_its_chats(conn, load):
    load((ROBIN, [SAM, ROBIN]))
    load((SHORT, [SAM, SHORT]))
    theirs = load((ARI, [SHORT, ARI]), names=["Sam"])
    load((KAI, [SHORT, ARI, ROBIN]), names=["Sam"])
    assert _answer(_handle(conn, "name:Sam")[0], "no").headers["location"].startswith(f"/import/history/{theirs}")


def test_a_sender_you_renamed_is_asked_about_by_the_name_in_the_export(conn, load):
    load((ROBIN, [SAM, ROBIN]))
    load((SHORT, [SAM, SHORT]))
    _contact(conn, "name:Sam", display_name="Samuel Lee")
    iid = load((KAI, [SHORT, ARI, ROBIN]), names=["Sam"])
    assert "Is Sam you? Sam wrote in this export, and is Samuel Lee here. That is one of your names" in _text(f"/import/history/{iid}")
    assert "Sam wrote in an export you uploaded" in _text("/")
    assert "Is Samuel Lee also you?" in _text("/import") and "Sam wrote in an HTML export" in _text("/import")


def test_the_contact_of_a_chat_isnt_asked_about(conn, load):
    """Only they wrote in it, and you have the same name."""
    load((SHORT, [SAM, SHORT]))
    iid = load((SHORT, [SHORT] * 3), names=["Sam"])
    assert _asked(conn, iid) is None and _handle(conn, "name:Sam")[1:] == (False, None)


def test_a_guess_never_takes_a_contact_either(conn, load):
    load((KAI, [ROBIN, ARI, SAM]))  # a group, which doesn't tell who you are
    pid = _contact(conn, "name:Robin Vale", notes="met at the pool")
    assert _asked(conn, load((ARI, [ROBIN, ARI]))) == "name:Robin Vale" and _mine(conn) == []
    assert _one(conn, "SELECT notes FROM persons WHERE id = %s", pid) == "met at the pool"


def test_your_other_name_still_counts_beside_one_that_a_contact_has(conn, load):
    load((SHORT, [SAM, SHORT]))
    iid = load((KAI, [SAM, SHORT, ARI]), names=["Sam", "Sam Orlo"])
    assert _asked(conn, iid) is None and _mine(conn) == ["name:Sam Orlo"] * 2 and _handle(conn, "name:Sam")[1:] == (False, None)


def test_a_yes_names_your_questions_about_them_and_takes_their_answers_along(conn, load):
    load(_full(SAM, _chat(KAI, [SAM, KAI])))
    load(_full(ROBIN, _chat(ARI, [ROBIN, ARI])))
    handle, pid = _handle(conn, "user33")[0], _contact(conn, "user33")
    assert not own_accounts.question(conn, handle)["confirm"]
    answer = _one(conn, """INSERT INTO findings (kind, job_key, route, model, prompt_version, payload)
                           VALUES ('answer', 'k', 'local', 'm', '1', '{}') RETURNING id""")
    conn.execute("INSERT INTO questions (question, person_id, finding_id) VALUES ('Where do we swim?', %s, %s)", (pid, answer))
    conn.commit()
    r = _answer(handle, "yes")
    assert r.headers["location"] == f"/import/whose/{handle}" and _handle(conn, "user33")[1] is False
    assert "1 question about Robin Vale on Ask is deleted, with its answer." in _text(r.headers["location"])
    _yes(conn, handle)
    assert _handle(conn, "user33")[1] and _one(conn, "SELECT count(*) FROM questions") == 0
    assert _one(conn, "SELECT count(*) FROM findings WHERE id = %s", answer) == 0


def test_a_yes_names_the_rest_that_goes(conn, load):
    from tealeaves import people_merge
    load(_full(SAM, _chat(KAI, [SAM, KAI])))
    load(_full(ROBIN, _chat(ARI, [ROBIN, ARI])))
    pid, other = _contact(conn, "user33", excluded=True), _one(conn, "INSERT INTO persons (display_name) VALUES ('Robbie') RETURNING id")
    conn.execute("INSERT INTO handles (person_id, platform, platform_user_id) VALUES (%s, 'telegram', 'user77')", (other,))
    people_merge.merge_all(conn, [pid, other], pid)
    for who in (pid, db.me_person_id(conn)):
        conn.execute("INSERT INTO person_photos (person_id, telegram_photo_id, mime, bytes) VALUES (%s, 1, 'image/png', 'x')", (who,))
    conn.commit()
    said = _text(_answer(_handle(conn, "user33")[0], "yes").headers["location"])
    assert "Robin Vale is kept out now. These messages would be read and counted like your others." in said
    assert "Telegram id 77 becomes yours too, as Robin Vale is known by it here." in said
    assert "with their picture and the list of who was merged into them. You can take Robin Vale back later" in said


@pytest.mark.parametrize("then", ["notes", "other notes", "merge", "a silent one", "question", "nickname"])
def test_a_yes_to_an_older_list_is_asked_again(conn, load, then):
    from tealeaves import people_merge
    load(_full(SAM, _chat(KAI, [SAM, KAI])))
    load(_full(ROBIN, _chat(ARI, [ROBIN, ARI])))
    handle, pid = _handle(conn, "user33")[0], _contact(conn, "user33", relationship_tag="friend", notes="swims" if then == "other notes" else None)
    page = _web().get(f"/import/whose/{handle}").text
    shown = re.search(r'name="shown" value="(\w+)"', page).group(1)
    if "notes" in then:
        _contact(conn, "user33", notes="met at the pool")
    elif then == "nickname":
        _contact(conn, "user33", nicknames=["Robbie"])
    elif then == "question":
        conn.execute("INSERT INTO questions (question, person_id) VALUES ('Where do we swim?', %s)", (pid,))
    elif then == "a silent one":  # who has no message, and becomes yours too
        conn.execute("INSERT INTO handles (person_id, platform, platform_user_id) VALUES (%s, 'telegram', 'user88')", (pid,))
    else:
        ari = _contact(conn, "user44")
        people_merge.merge_all(conn, [pid, ari], people_merge.keeper(conn, [pid, ari]))
    conn.commit()
    to = _answer(handle, "yes", shown=shown).headers["location"]
    assert to == f"/import/whose/{handle}?changed=1" and _handle(conn, "user33")[1:] == (False, "ask")
    assert "changed since you opened this page, so nothing was saved" in _text(to)
    _yes(conn, handle)
    assert _handle(conn, "user33")[1:] == (True, "sure")


def test_a_yes_waits_for_what_is_being_added(conn, load):
    """Notes that aren't saved yet when you press Yes."""
    import threading

    import psycopg
    load(_full(SAM, _chat(KAI, [SAM, KAI])))
    load(_full(ROBIN, _chat(ARI, [ROBIN, ARI])))
    handle, pid, to = _handle(conn, "user33")[0], _contact(conn, "user33"), []
    pressed = threading.Thread(target=lambda: to.append(_answer(handle, "yes").headers["location"]))
    with psycopg.connect(os.environ["DATABASE_URL"]) as other:
        other.execute("UPDATE persons SET notes = 'met at the pool' WHERE id = %s", (pid,))
        pressed.start()
        pressed.join(1.5)
        assert to == []
    pressed.join(20)
    assert to == [f"/import/whose/{handle}"] and _handle(conn, "user33")[1:] == (False, "ask")


@pytest.mark.parametrize("theirs, uid", [((ARI, [ROBIN, ARI]), "name:Robin Vale"), (_full(ROBIN, _chat(ARI, [ROBIN, ARI])), "user33"),
                                         (_chat(ARI, [ROBIN, ARI]), "user33")], ids=["html", "full", "one chat"])
def test_nobody_you_forgot_becomes_you(conn, load, theirs, uid):
    """Also while nobody is known."""
    from tealeaves.privacy import forget
    load((KAI, [ROBIN, ARI, SAM]) if uid.startswith("name:") else _chat(99, [ROBIN, ARI, SAM], "private_group"))
    forget.forget(conn, _contact(conn, uid))
    conn.commit()
    iid = load(theirs)
    assert _mine(conn) == [] and _asked(conn, iid) is None
    assert _one(conn, "SELECT count(*) FROM messages WHERE import_id = %s", iid) == 1  # Ari's


@pytest.mark.parametrize("notes", [None, "met at the pool"])
def test_the_first_full_export_asks_only_where_you_added_something(conn, load, notes):
    load(_chat(99, [ROBIN, ARI, SAM], "private_group"))
    pid = _contact(conn, "user33", notes=notes)
    iid = load(_full(ROBIN, _chat(ARI, [ROBIN, ARI])))
    assert _asked(conn, iid) == ("user33" if notes else None) and _mine(conn) == ([] if notes else ["user33"] * 2)
    assert _one(conn, "SELECT count(*) FROM persons WHERE id = %s", pid) == bool(notes)


def test_the_first_full_export_asks_about_someone_you_gave_a_nickname(conn, load):
    load(_chat(99, [ROBIN, ARI, SAM], "private_group"))
    pid = _contact(conn, "user33", nicknames=["Robbie"])
    iid = load(_full(ROBIN, _chat(ARI, [ROBIN, ARI])))
    assert _asked(conn, iid) == "user33" and _mine(conn) == []
    assert _one(conn, "SELECT nicknames FROM persons WHERE id = %s", pid) == ["Robbie"]
    assert "The nicknames of Robin Vale become yours." in _text(_answer(_handle(conn, "user33")[0], "yes").headers["location"])


@pytest.mark.parametrize("known", [False, True], ids=["nobody is known", "you are, by a name"])
def test_an_export_of_your_own_entry_that_you_forgot_says_what_works(conn, load, known, cleaned):
    """You were stored as someone else, and forgot that person before tealeaves knew you by that account."""
    from tealeaves.privacy import forget
    group = _chat(99, [ROBIN, ARI, SAM], "private_group")
    if known:
        load((KAI, [SAM, KAI]))
    load(group)
    forget.forget(conn, _contact(conn, "user33"))
    conn.commit()
    said = _text(f"/import/history/{load(_full(ROBIN, _chat(ARI, [ROBIN, ARI]), group))}")
    assert "user33" not in _mine(conn)
    assert "This export is from someone you forgot, so tealeaves doesn't take them as you" in said
    assert "enter your Telegram user id" in said and "doesn't say who you are" not in said and "ticked" not in said
    newer = _full(ROBIN, _chat(ARI, [ROBIN, ARI, ROBIN]), group)
    said = _text(f"/import/history/{load(newer, telegram_user_id=ROBIN)}")
    assert _mine(conn).count("user33") == 3 and "someone you forgot" not in said
    cleaned()  # your names are replaced again


def test_settings_dont_call_you_by_an_export_with_every_chat_skipped(conn, load):
    """You are known by the name of an HTML export only."""
    load((KAI, [SAM, KAI]))
    load(_full(ROBIN, _chat(99, [ROBIN, ARI, KAI], "public_channel")))
    assert _handle(conn, "user33") is None and _one(conn, "SELECT count(*) FROM own_names WHERE user_id = 33") > 0
    assert "Robin" not in _text("/settings/account")


def test_settings_dont_call_you_by_an_account_that_nobody_has_here(conn, load):
    """Nothing of the export was stored, or its owner wrote nothing: the name is replaced, but it isn't shown as yours."""
    load(_full(SAM, _chat(KAI, [SAM, KAI])))
    load(_full(ROBIN, _chat(ROBIN, [ROBIN], "saved_messages")))
    said = _text("/settings/account")
    assert "Sam Orlo" in said and "Robin" not in said


def test_an_export_read_before_brings_no_name_back(conn, load):
    from tealeaves import chats
    load(_full(SAM, _chat(KAI, [SAM, KAI]), _chat(99, [KAI, ARI], "private_supergroup")))  # so the large group is yours too
    theirs = _full(ROBIN, _chat(ARI, [ROBIN, ARI]), _chat(99, [KAI, ARI, KAI], "private_supergroup"))
    load(theirs)
    _answer(_handle(conn, "user33")[0], "no")
    chats.delete(conn, _one(conn, "SELECT id FROM chats WHERE title = 'Ari Stone'"))
    conn.commit()
    load(theirs)
    assert _one(conn, "SELECT status FROM imports ORDER BY id DESC LIMIT 1") == "duplicate"
    assert _one(conn, "SELECT count(*) FROM own_names WHERE user_id = 33") == 0


def test_handles_that_became_yours_together_say_so(conn, load):
    """A contact known by an id and by a name: taking one back has to take the other too (#547)."""
    from tealeaves import people_merge
    load(_full(SAM, _chat(KAI, [SAM, KAI])))
    load((ARI, [ROBIN, ARI]))
    load(_full(ROBIN, _chat(ARI, [ROBIN, ARI])))
    load(_full(OLD_SAM, _chat(KAI, [OLD_SAM, KAI], first=11)))
    pids = [_contact(conn, uid) for uid in ("user33", "name:Robin Vale")]
    people_merge.merge_all(conn, pids, people_merge.keeper(conn, pids))
    conn.commit()
    handle, other = _handle(conn, "user33")[0], _handle(conn, "user55")[0]
    _yes(conn, handle)
    _yes(conn, other)
    came = dict(conn.execute("SELECT platform_user_id, came_with FROM handles WHERE person_id = %s", (db.me_person_id(conn),)).fetchall())
    conn.commit()
    assert came == {"user11": None, "user33": handle, "name:Robin Vale": handle, "user55": other}


def test_each_message_keeps_the_account_it_was_sent_from(conn, load):
    """Two accounts of yours in one group."""
    load(_full(SAM, _chat(KAI, [SAM, KAI])))
    load(_full(OLD_SAM, _chat(KAI, [OLD_SAM], first=11)))
    _yes(conn, _handle(conn, "user55")[0])
    load(_full(SAM, _chat(99, [SAM, OLD_SAM, OLD_SAM, KAI], "private_group")))
    assert _mine(conn) == ["user11", "user11", "user55", "user55", "user55"]


def test_nothing_of_their_account_stays_when_they_are_deleted_with_their_last_chat(conn, load):
    from tealeaves import chats
    from tealeaves.privacy import own_names
    load(_full(SAM, _chat(KAI, [SAM, KAI])))
    load(_full(ROBIN, _chat(ARI, [ROBIN, ARI])))
    _answer(_handle(conn, "user33")[0], "no")
    chats.delete(conn, _one(conn, "SELECT id FROM chats WHERE title = 'Ari Stone'"))
    conn.commit()
    assert _handle(conn, "user33") is None and own_names.known(conn) == (["Sam Orlo"], ["sam_11"])
    assert _one(conn, "SELECT count(*) FROM own_names WHERE user_id = 33") == 0
    assert "Robin" not in _text("/settings/account")


def test_the_names_of_an_account_asked_about_stay_when_its_last_chat_is_deleted(conn, load, cleaned):
    """It may be your own second account, which other messages can still name. Forgetting them is what takes the names."""
    from tealeaves import chats
    load(_full(SAM, _chat(KAI, [SAM, KAI])))
    load(_full(ROBIN, _chat(ARI, [ROBIN, ARI])))
    chat = _one(conn, "SELECT id FROM chats WHERE title = 'Ari Stone'")
    assert "This can stay Robin Vale, as a name replaced before text goes out." in _text(f"/chats/{chat}/delete")
    chats.delete(conn, chat)
    conn.commit()
    assert _handle(conn, "user33") is None and "Robin" not in _text("/settings/account")
    assert "Robin" not in cleaned("Robin Vale wrote that")


@pytest.mark.parametrize("answer", ["ask", "no"])
def test_a_forgotten_persons_handle_keeps_no_answer(conn, load, answer):
    from tealeaves.privacy import forget
    load(_full(SAM, _chat(KAI, [SAM, KAI])))
    load(_full(ROBIN, _chat(ARI, [ROBIN, ARI])))
    handle = _handle(conn, "user33")[0]
    if answer == "no":
        _answer(handle, "no")
    forget.forget(conn, _contact(conn, "user33"))
    conn.commit()
    assert _one(conn, "SELECT count(*) FROM handles WHERE id = %s AND yours IS NULL", handle) == 1


def test_a_no_to_an_id_leaves_the_name_of_an_html_export_open(conn, load):
    load(_full(SAM, _chat(KAI, [SAM, KAI])))
    load(_full(ROBIN, _chat(ARI, [ROBIN, ARI])))
    _answer(_handle(conn, "user33")[0], "no")
    iid = load((ARI, [ROBIN, ARI]))
    assert _asked(conn, iid) == "name:Robin Vale" and "An HTML export you uploaded is from someone of this name." in _text("/import")
    _answer(_handle(conn, "name:Robin Vale")[0], "no")
    assert "No HTML export under this name asks again" in _text(f"/import/history/{iid}")
    assert _asked(conn, load((ARI, [ROBIN, ARI, ROBIN]))) is None


@pytest.mark.parametrize("answer", ["ask", "no"])
def test_a_read_only_account_sees_no_answer_buttons(conn, load, monkeypatch, answer):
    from tealeaves.api.pages import shared
    load(_full(SAM, _chat(ROBIN, [SAM, ROBIN])))
    iid = load(_full(ROBIN, _chat(ARI, [ROBIN, ARI])))
    handle = _handle(conn, "user33")[0]
    if answer == "no":
        _answer(handle, "no")
    pages = ("/", "/import", f"/import/history/{iid}", f"/import/whose/{handle}")
    assert any("/import/whose/" in _web().get(p).text for p in pages)
    real = shared.templates.TemplateResponse

    def as_user(request, *a, **kw):
        request.state.account = types.SimpleNamespace(access="user", name="Kim", id=2, provider="oidc", username="kim")
        return real(request, *a, **kw)
    monkeypatch.setattr(shared.templates, "TemplateResponse", as_user)
    for path in pages:
        page = _web().get(path)
        assert page.status_code == 200 and (answer == "no" or "Robin Vale" in page.text), path
        assert "/import/whose/" not in page.text and "Yes, that" not in page.text, path


# ---- names stay replaced ----

@pytest.fixture()
def cleaned(conn, monkeypatch):
    """What a text reads when it goes out."""
    from cryptography.fernet import Fernet

    from tealeaves.privacy.anonymiser import Keyring
    key = Keyring(Fernet.generate_key().decode())
    monkeypatch.setattr(Keyring, "load", classmethod(lambda _cls: key))

    def cleaned(text=TEXT):
        out = _anon(conn).clean_text(text, False)[0]
        conn.commit()
        assert not re.search("robin|vale|sam|orlo", out, re.IGNORECASE), out
        return out
    return cleaned


TEXT = "Robin Vale and Vale came, says @robin_33 to Sam Orlo."


def test_the_names_of_an_exports_account_are_replaced_whatever_the_answer(conn, load, cleaned):
    load(_full(SAM, _chat(KAI, [SAM, KAI])))
    load(_full(ROBIN, _chat(ARI, [ROBIN, ARI])))
    asked = cleaned()
    assert re.fullmatch(r"(Person_\d+) and \1 came, says \1 to Self\.", asked)
    _answer(_handle(conn, "user33")[0], "no")
    assert cleaned() == asked
    _yes(conn, _handle(conn, "user33")[0])
    assert cleaned() == "Self and Self came, says Self to Self."


def test_a_name_with_nobody_here_is_replaced_too(conn, load, cleaned):
    """Every chat of the export was skipped: nobody has the name, and it is still in other people's messages."""
    load(_full(SAM, _chat(KAI, [SAM, KAI])))
    iid = load(_full(ROBIN, _chat(ROBIN, [ROBIN], "saved_messages")))
    assert _handle(conn, "user33") is None and _asked(conn, iid) is None
    assert cleaned() == "Self and Self came, says Self to Self."


def test_forgetting_them_takes_the_names_of_their_account_too(conn, load, cleaned, tmp_path, monkeypatch):
    """You saved them under another name than their account has."""
    from tealeaves.privacy import forget, forgotten_names
    monkeypatch.setattr(forgotten_names, "forgotten_key", lambda: b"k")
    load(_full(SAM, _chat(ROBIN, [SAM, ROBIN], name="Bobby Swim")))
    conn.execute("UPDATE persons SET display_name = 'Bobby Swim' WHERE display_name = 'Robin Vale'")
    load(_full(ROBIN, _chat(ARI, [ROBIN, ARI])))
    conn.execute("UPDATE imports SET file_name = 'Robin Vale.json' WHERE id = (SELECT max(id) FROM imports)")
    forget.forget(conn, _one(conn, "SELECT person_id FROM handles WHERE platform_user_id = 'user33'"))
    conn.commit()
    hashes = {h for h, in conn.execute("SELECT hash FROM forgotten_name_hashes")}
    assert {forgotten_names.form_hash(b"k", f) for f in ("robin vale", "robin", "vale", "robin_33", "bobby swim")} <= hashes
    assert _one(conn, "SELECT count(*) FROM imports WHERE file_name ILIKE '%%robin%%'") == 0


def test_the_name_model_learns_the_names_of_an_exports_account_as_names(conn, load):
    """You saved them under another name than their account has."""
    from tealeaves.privacy import names_train
    load(_full(SAM, _chat(KAI, [SAM, KAI])))
    load(_full(ROBIN, _chat(ARI, [ROBIN, ARI])))
    pid = _contact(conn, "user33", display_name="Bobby Swim")
    forms = names_train.name_forms(conn)
    conn.commit()
    assert {f for f in ("robin vale", "robin", "vale", "robin_33") if pid in forms.get(f, ())} == {"robin vale", "robin", "vale", "robin_33"}


def test_settings_list_only_your_own_names(conn, load):
    from tealeaves.privacy import own_names
    load(_full(SAM, _chat(KAI, [SAM, KAI])))
    load(_full(ROBIN, _chat(ARI, [ROBIN, ARI])))
    assert own_names.known(conn) == (["Sam Orlo"], ["sam_11"])


def _delete(conn, title, keep_out=True):
    from tealeaves import chats
    chats.delete(conn, _one(conn, "SELECT id FROM chats WHERE title = %s", title), keep_out=keep_out)
    conn.commit()


@pytest.mark.parametrize("answered", ["name:Robin Vale", "user33"])
def test_every_name_of_someone_who_is_you_stays_replaced(conn, load, cleaned, answered):
    """A contact known by an id and by a name, whichever of the two you say yes to."""
    from tealeaves import people_merge
    load(_full(SAM, _chat(ROBIN, [SAM, ROBIN], name="Bobby Swim")))
    load((ARI, [ROBIN, ARI]))
    pids = [_contact(conn, uid) for uid in ("user33", "name:Robin Vale")]
    keep = people_merge.keeper(conn, pids)
    people_merge.merge_all(conn, pids, keep, "Bobby Swim")
    _contact(conn, "user33", nicknames=["Robin Vale", "Captain Bob"])
    own_accounts.ask(conn, "telegram", answered)
    conn.commit()
    text = "Bobby said hi. Swim too, and Bobby Swim. Captain Bob is Robin Vale."
    asked = cleaned(text)
    assert _yes(conn, _handle(conn, answered)[0]).status_code == 303 and _handle(conn, answered)[1]
    assert not re.search("bob|swim|captain", asked, re.IGNORECASE)
    assert cleaned(text) == re.sub(r"Person_\d+", "Self", asked)
    assert cleaned("Robin said hi. Vale too.") == "Self said hi. Self too."


@pytest.mark.parametrize("theirs, uid", [((ARI, [ROBIN, ARI]), "name:Robin Vale"), (_chat(ARI, [ROBIN, ARI]), "user33"),
                                         (_full(ROBIN, _chat(ARI, [ROBIN, ARI])), "user33")], ids=["html", "one chat", "full"])
@pytest.mark.parametrize("answer", ["ask", "no", "asked again, then no"])
def test_a_name_stays_kept_while_it_is_asked_about(conn, load, cleaned, theirs, uid, answer):
    """Whatever kind of export asks. A no lets the name go with the person, also when an earlier delete had kept it."""
    from tealeaves.privacy import own_names
    load(_full(SAM, _chat(KAI, [SAM, KAI])))
    load(theirs)
    if answer == "no":
        _answer(_handle(conn, uid)[0], "no")
    chat = _one(conn, "SELECT id FROM chats WHERE title = 'Ari Stone'")
    assert ("This can stay Robin Vale, as a name replaced before text goes out." in _text(f"/chats/{chat}/delete")) == (answer != "no")
    _delete(conn, "Ari Stone", keep_out=False)
    if answer == "asked again, then no":
        assert _asked(conn, load(theirs)) == uid
        assert re.fullmatch(r"(Person_\d+) and \1 met Self\.", cleaned("Robin Vale and Vale met Sam."))
        _answer(_handle(conn, uid)[0], "no")
        _delete(conn, "Ari Stone")
    assert _handle(conn, uid) is None and "Robin" not in _text("/settings/account")
    if answer == "ask":
        assert cleaned("I met Robin Vale today, and Vale.") == "I met Self today, and Self."
    else:
        assert own_names.known(conn) == (["Sam Orlo"], ["sam_11"]) and _one(conn, "SELECT count(*) FROM own_names WHERE value ~ 'Robin'") == 0


def test_a_no_to_one_of_their_handles_counts_for_what_you_call_them(conn, load):
    """A merged contact: the id isn't you, and the name of an HTML export is still asked about."""
    from tealeaves import people_merge
    load(_full(SAM, _chat(KAI, [SAM, KAI])))
    load(_chat(ARI, [ROBIN, ARI]))
    load((ARI, [ROBIN, ARI]))
    _answer(_handle(conn, "user33")[0], "no")
    pids = [_contact(conn, uid) for uid in ("user33", "name:Robin Vale")]
    conn.execute("UPDATE persons SET display_name = 'Bobby Swim' WHERE id = %s", (pids[0],))
    people_merge.merge_all(conn, pids, people_merge.keeper(conn, pids), "Bobby Swim")
    conn.commit()
    for _ in range(2):
        _delete(conn, "Ari Stone")
    assert conn.execute("SELECT user_id, value FROM own_names WHERE user_id <> 11").fetchall() == [(-33, "Robin Vale")]  # goes with that id


def test_forgetting_someone_takes_a_name_that_was_kept(conn, load):
    from tealeaves.privacy import forget
    load((KAI, [SAM, KAI]))
    load((ARI, [ROBIN, ARI]))
    _delete(conn, "Ari Stone", keep_out=False)
    assert _one(conn, "SELECT count(*) FROM own_names") == 1
    load((KAI, [SAM, KAI, ROBIN]))
    forget.forget(conn, _contact(conn, "name:Robin Vale"))
    conn.commit()
    assert _one(conn, "SELECT count(*) FROM own_names") == 0


_OWN = _full(SAM, _chat(KAI, [SAM, KAI]))
_BACK_BY_ID = _chat(99, [KAI, ROBIN], "private_group")
_BACK_BY_NAME = (KAI, [ROBIN, ARI, KAI])


@pytest.mark.parametrize("asked, back, uid", [((ARI, [ROBIN, ARI]), _BACK_BY_ID, "user33"), (_chat(ARI, [ROBIN, ARI]), _BACK_BY_NAME, "name:Robin Vale"),
                                              (_full(ROBIN, _chat(ARI, [ROBIN, ARI])), _BACK_BY_NAME, "name:Robin Vale")], ids=["html", "one chat", "full"])
@pytest.mark.parametrize("called", ["Robin Vale", "robin  VALE"])
def test_forgetting_someone_takes_a_kept_name_whatever_export_they_came_back_in(conn, load, cleaned, asked, back, uid, called):
    from tealeaves.privacy import forget
    load(_OWN)
    load(asked)
    _delete(conn, "Ari Stone", keep_out=False)
    assert cleaned("I met Vale") == "I met Self"
    load(back)
    _contact(conn, uid, display_name=called)
    forget.forget(conn, _contact(conn, uid))
    conn.commit()
    assert conn.execute("SELECT user_id, value FROM own_names ORDER BY kind").fetchall() == [(11, "Sam Orlo"), (11, "sam_11")]


def test_a_merged_persons_kept_names_go_when_they_are_forgotten(conn, load):
    from tealeaves import people_merge
    from tealeaves.privacy import forget
    load(_OWN)
    load(_chat(99, [ROBIN, ARI], "private_group"))
    load((ARI, [ROBIN, ARI]))
    pids = [_contact(conn, uid) for uid in ("user33", "name:Robin Vale")]
    conn.execute("UPDATE persons SET display_name = 'Bobby Swim' WHERE id = %s", (pids[0],))
    people_merge.merge_all(conn, pids, people_merge.keeper(conn, pids), "Bobby Swim")
    conn.commit()
    for title in ("Book club", "Ari Stone"):
        _delete(conn, title, keep_out=False)
    assert conn.execute("SELECT user_id, value FROM own_names WHERE user_id <> 11 ORDER BY 2").fetchall() == [(-33, "Bobby Swim"), (-33, "Robin Vale")]
    load(_chat(99, [ROBIN, ARI, KAI], "private_group"))
    forget.forget(conn, _contact(conn, "user33"))
    conn.commit()
    assert _one(conn, "SELECT count(*) FROM own_names WHERE user_id <> 11") == 0


@pytest.mark.parametrize("called", ["Robin\u200b Vale", "Ro\xadbin Vale", "Robin Vale\ufe0f", "Robin\u200bVale", "Robin\xa0Vale"])
def test_a_kept_name_goes_also_when_its_signs_differ(conn, load, called):
    from tealeaves.privacy import forget
    load(_OWN)
    load((ARI, [ROBIN, ARI]))
    _delete(conn, "Ari Stone", keep_out=False)
    pid = conn.execute("INSERT INTO persons (display_name) VALUES (%s) RETURNING id", (called,)).fetchone()[0]
    forget.forget(conn, pid)
    assert _one(conn, "SELECT count(*) FROM own_names WHERE user_id <> 11") == 0


@pytest.mark.parametrize("handles", [("user33", "user55"), ("name:Robin Vale", "name:Bobby Swim"), ("user33", "name:Bobby Swim")],
                         ids=["ids", "names", "both"])
@pytest.mark.parametrize("asked", [0, 1])
@pytest.mark.parametrize("back", [0, 1])
@pytest.mark.parametrize("again", [False, True], ids=["once", "deleted twice"])
def test_a_merged_persons_kept_names_go_whichever_they_come_back_as(conn, cleaned, handles, asked, back, again):
    from tealeaves import people_merge
    from tealeaves.privacy import forget, own_names

    def person(name, handle, yours=None):
        pid = conn.execute("INSERT INTO persons (display_name) VALUES (%s) RETURNING id", (name,)).fetchone()[0]
        conn.execute("INSERT INTO handles (person_id, platform, platform_user_id, yours) VALUES (%s, 'telegram', %s, %s)", (pid, handle, yours))
        return pid

    def delete(pid):
        own_names.forget_accounts(conn, [pid], but_asked=True)
        conn.execute("DELETE FROM persons WHERE id = %s", (pid,))

    called = ("Robin Vale", "Bobby Swim")
    pids = [person(called[i], handles[i], "ask" if i == asked else None) for i in (0, 1)]
    delete(people_merge.merge_all(conn, pids, people_merge.keeper(conn, pids), "Robin Vale")["kept"])
    assert cleaned("Vale") == "Self"
    if again:
        delete(person(called[back], handles[back], "ask"))
        assert cleaned("Vale") == "Self"
    forget.forget(conn, person("Lou" if handles[back].startswith("user") else called[back], handles[back]))
    assert conn.execute("SELECT * FROM own_names").fetchall() == []


def test_a_kept_name_of_one_character_goes_too(conn):
    from tealeaves.privacy import forget, own_names
    conn.execute("INSERT INTO own_names (user_id, kind, value) VALUES (0, 'name', '岚')")
    pid = conn.execute("INSERT INTO persons (display_name) VALUES ('岚') RETURNING id").fetchone()[0]
    forget.forget(conn, pid)
    assert own_names.known(conn) == ([], [])


@pytest.mark.parametrize("known_by", ["handle", "setting", "account", "account disconnected"])
def test_forgetting_someone_with_your_name_leaves_yours(conn, load, known_by):
    from tealeaves.privacy import forget, own_names
    if known_by == "handle":
        load(_OWN)
    elif known_by == "account disconnected":
        from tealeaves import telegram_account as tg
        store = tg.DbStore(conn)
        store.save(user_id=SAM, display_name="Sam Orlo", username="sam_11")
        asyncio.run(tg.logout(store, None))
    else:  # nothing of yours is imported yet
        own_names.keep(conn, SAM, "Sam Orlo")
        if known_by == "setting":
            cfg.set_ui_setting(conn, "me.telegram_user_id", str(SAM))
        else:
            conn.execute("INSERT INTO telegram_account (id, user_id) VALUES (1, %s)", (SAM,))
    pid = conn.execute("INSERT INTO persons (display_name) VALUES ('Sam Orlo') RETURNING id").fetchone()[0]
    forget.forget(conn, pid)
    conn.commit()
    assert own_names.known(conn)[0] == ["Sam Orlo"]
    assert known_by != "account disconnected" or own_names.known(conn)[1] == ["sam_11"]


def test_forgetting_someone_leaves_the_names_of_a_namesake_who_is_here(conn, load, cleaned):
    from tealeaves.privacy import forget
    load(_OWN)
    load(_full(ROBIN, _chat(ARI, [ROBIN, ARI])))
    _contact(conn, "user33", display_name="Bobby Swim")
    load(_BACK_BY_NAME)
    forget.forget(conn, _contact(conn, "name:Robin Vale"))
    conn.commit()
    assert re.fullmatch(r"(Person_\d+), or \1", cleaned("Robin Vale, or @robin_33"))


def test_a_forgotten_name_that_came_back_and_was_deleted_isnt_yours(conn, load, cleaned):
    """Nobody is known, and the question was never answered."""
    from tealeaves import readiness
    from tealeaves.privacy import forget
    load((KAI, [ROBIN, ARI, SAM]))
    forget.forget(conn, _contact(conn, "name:Robin Vale"))
    conn.commit()
    data = _full(ROBIN, _chat(ARI, [ROBIN, ARI]))
    assert _asked(conn, load(data)) == "user33"
    c = cfg.Config(cfg.DEFAULTS)
    assert not readiness._known(conn, c)  # while the page asks, too
    _delete(conn, "Ari Stone")
    assert not readiness._known(conn, c) and "Robin" not in _text("/settings/account")
    assert cleaned("I met Robin Vale today, and @robin_33.") == "I met Self today, and Self."


def test_a_kept_name_counts_as_yours_after_a_later_yes(conn, load):
    load(_OWN)
    load((ARI, [ROBIN, ARI]))
    load(_chat(ARI, [ROBIN, ARI]))
    _delete(conn, "Ari Stone", keep_out=False)
    _delete(conn, "Ari Stone", keep_out=False)
    load(_chat(ARI, [ROBIN, ARI, ROBIN]))
    _yes(conn, _handle(conn, "user33")[0])
    assert "Robin Vale" in _text("/settings/account") and "robin vale" in own_accounts.names(conn, cfg.Config(cfg.DEFAULTS))


@pytest.mark.parametrize("names, text, clean", [
    (["Sam Orlo"], "Sam said Orlo came with sam orlo", "Self said Self came with Self"),
    (["Dad of Kai"], "Dad said my dad knows Kai, dad of kai", "Self said my dad knows Self, Self"),
    (["Captain Orlo"], "the captain asked Orlo", "the captain asked Self"),
    (["best friend sam"], "my best friend is here with Sam", "my best friend is here with Self"),
    (["Orlo Tan"], "Tan came, in a tan coat", "[NAME] came, in a tan coat"),  # an everyday word, as in a contact's name
    (["My Other Phone"], "my other phone, the phone is broken", "Self, the phone is broken")])
def test_the_parts_of_a_name_you_typed_count_as_a_contacts_do(conn, names, text, clean):
    a = _anon(conn)
    a.c.data["me"] = {**a.c.data["me"], "names": names}
    assert a.clean_text(text, False)[0] == clean and a.known_left(text) and not a.known_left(clean)


def test_an_accounts_name_that_you_typed_too_counts_in_any_case(conn):
    from tealeaves.privacy import own_names
    own_names.keep(conn, SAM, "Sam Orlo")
    a = _anon(conn)
    a.c.data["me"] = {**a.c.data["me"], "names": ["Sam Orlo"]}
    assert a.clean_text("orlo came", False)[0] == "Self came"


def test_a_contact_keeps_the_part_of_a_name_that_you_typed_too(conn):
    pid = conn.execute("INSERT INTO persons (display_name) VALUES ('Sam Vale') RETURNING id").fetchone()[0]
    a = _anon(conn)
    a.c.data["me"] = {**a.c.data["me"], "names": ["Sam Orlo"]}
    assert a.clean_text("Sam met Orlo", False)[0] == f"{a.person_token(pid)} met Self"


@pytest.mark.parametrize("known, names, theirs", [
    (_full(SAM, _chat(KAI, [SAM, KAI])), [], (SAM, [ROBIN, SAM])),  # the title is a name of yours too
    (None, ["robin vale"], (KAI, [ROBIN, ARI, KAI]))], ids=["title", "case"])
def test_the_page_never_says_to_add_a_forgotten_name(conn, load, known, names, theirs):
    from tealeaves.privacy import forget
    load((KAI, [ROBIN, ARI, SHORT]))
    forget.forget(conn, _contact(conn, "name:Robin Vale"))
    conn.commit()
    if known:
        load(known)
    said = _text(f"/import/history/{load(theirs, names=names)}")
    assert "Someone you forgot wrote in this export" in said and "add your name" not in said


def test_a_kept_name_doesnt_say_who_you_are(conn, load):
    """Nobody is known, and the one who was asked about is deleted."""
    from tealeaves import readiness
    load((KAI, [ROBIN, ARI, SAM]))
    load((ARI, [ROBIN, ARI]))
    for title in ("Kai Moreau", "Ari Stone"):
        _delete(conn, title)
    assert _one(conn, "SELECT value FROM own_names") == "Robin Vale"
    assert not readiness._known(conn, cfg.Config(cfg.DEFAULTS)) and "Robin" not in _text("/settings/account")


@pytest.mark.parametrize("known", [False, True], ids=["nobody is known", "you are"])
@pytest.mark.parametrize("theirs", [(ARI, [SHORT, ARI]), (KAI, [SHORT, ARI, ROBIN])], ids=["one-to-one", "group"])
def test_a_forgotten_name_is_left_out_and_the_page_says_so(conn, load, known, theirs):
    from tealeaves.privacy import forget
    if known:
        load(_full(SAM, _chat(KAI, [SAM, KAI])))
    load((ROBIN, [SHORT, ARI, KAI]))
    forget.forget(conn, _contact(conn, "name:Sam"))
    conn.commit()
    before = _mine(conn)
    iid = load(theirs, names=["sam"] if theirs[0] == ARI else ["Sam"])
    assert _mine(conn) == before and _asked(conn, iid) is None and _handle(conn, "name:Sam") is None
    whole_chat = known and theirs[0] == ARI  # a chat of the account that you forgot stays out whole (#668)
    assert _one(conn, "SELECT count(*) FROM messages WHERE import_id = %s", iid) == (0 if whole_chat else len(theirs[1]) - 1)
    assert _one(conn, "SELECT count(*) FROM persons WHERE display_name = 'Sam'") == 0
    said = _text(f"/import/history/{iid}")
    assert "Someone you forgot wrote in this export" in said and "upload a JSON export" in said and "add your name" not in said


def test_a_forgotten_name_is_left_out_also_beside_a_handle_of_yours(conn, load):
    from tealeaves.privacy import forget
    load((ROBIN, [SHORT, ARI, KAI]))
    forget.forget(conn, _contact(conn, "name:Sam"))
    conn.execute("INSERT INTO handles (person_id, platform, platform_user_id) VALUES (%s, 'telegram', 'name:Sam')", (db.ensure_me(conn, cfg.Config.load(conn)),))
    conn.commit()
    load((KAI, [SHORT, ARI, ROBIN]), names=["Sam"])
    assert _mine(conn) == []


def test_your_other_name_is_you_beside_a_forgotten_one(conn, load):
    from tealeaves.privacy import forget
    load((ROBIN, [SHORT, ARI, KAI]))
    forget.forget(conn, _contact(conn, "name:Sam"))
    conn.commit()
    iid = load((KAI, [SHORT, ARI, SAM]), names=["Sam", "Sam Orlo"])
    assert _mine(conn) == ["name:Sam Orlo"] and "you forgot" not in _text(f"/import/history/{iid}").replace("people you asked to forget", "")


@pytest.mark.parametrize("theirs", [_full(ROBIN, _chat(ARI, [ROBIN, ARI])), _chat(ARI, [ROBIN, ARI])], ids=["full", "one chat"])
def test_a_first_json_export_asks_about_a_forgotten_name(conn, load, theirs):
    """It has an id that nobody here had, so only the name says that it may be them."""
    from tealeaves.privacy import forget
    load((KAI, [ROBIN, ARI, SAM]))
    forget.forget(conn, _contact(conn, "name:Robin Vale"))
    conn.commit()
    assert _asked(conn, load(theirs)) == "user33" and _mine(conn) == []


# ---- the upgrade ----

def test_the_upgrade_marks_what_it_can_tell(conn, load):
    load(_full(SAM, _chat(KAI, [SAM, KAI])))
    me = db.me_person_id(conn)
    conn.execute("""INSERT INTO handles (person_id, platform, platform_user_id) VALUES
        (%(me)s, 'telegram', 'name:Sam Orlo'), (%(me)s, 'telegram', 'user55'), (%(me)s, 'telegram', 'user66'), (%(me)s, 'telegram', 'user77')""",
                 {"me": me})
    conn.execute("""INSERT INTO telegram_account (id, user_id) VALUES (1, 55) ON CONFLICT (id) DO UPDATE SET user_id = 55""")
    conn.execute("""INSERT INTO imports (platform, source, report) VALUES ('telegram', 'desktop_json', '{"owner_guess": {"id": "user66"}}')""")
    conn.execute("UPDATE handles SET yours = NULL")
    sql = (Path(db.__file__).parent / "migrations" / "064_whose_export.sql").read_text()
    conn.execute(sql[sql.index("UPDATE handles h"):])
    marks = dict(conn.execute("SELECT platform_user_id, yours FROM handles").fetchall())
    conn.commit()
    assert marks == {"user11": "export", "name:Sam Orlo": "guess", "user55": "sure", "user66": "guess", "user77": None, "user22": None}
