"""Whose export it is, once tealeaves knows you (#550): nobody becomes you by an export, and the import's page asks. Invented
names only. Needs DATABASE_URL (see conftest.py).
"""
import json
import os
import re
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
    assert "with your notes, the tag and tracking. This can't be undone" in said
    r = _answer(q["id"], "yes", confirmed="1")
    assert r.headers["location"] == f"/import/history/{iid}" and _handle(conn, uid)[1:] == (True, "sure")
    assert _one(conn, "SELECT count(*) FROM persons WHERE id = %s", pid) == 0 and _mine(conn).count(uid) == 2


def test_a_second_account_of_yours_is_joined_by_a_yes(conn, load):
    load(_full(SAM, _chat(KAI, [SAM, KAI])))
    iid = load(_full(OLD_SAM, _chat(KAI, [OLD_SAM, KAI], first=11)))
    said = _text(f"/import/history/{iid}")
    assert "Is this your export? It is from Sam Before (Telegram id 55), who isn't you here. Until you answer, Sam Before" in said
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
    assert "this is someone else's export" in said and "These chats came with it" in said and "Ari Stone , 2 messages" in said
    assert f'href="/chats/{chat}"' in _web().get(f"/import/history/{iid}").text
    again = load(_full(ROBIN, _chat(ARI, [ROBIN, ARI, ROBIN])))
    assert _asked(conn, again) is None and _handle(conn, "user33")[1:] == (False, "no") and _mine(conn) == ["user11"]
    assert "this is someone else's export" in _text(f"/import/history/{again}")
    # Pressed by mistake: it can still be a yes
    _answer(handle, "yes", confirmed="1")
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
    assert "this is someone else's export" in said and "Your messages" not in said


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
    assert "These chats came with it" not in said and "Delete removes those too" in said
    assert "Ari Stone , 2 messages from this export and 3 from others" in said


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
    assert _one(conn, "SELECT member_count FROM chats WHERE platform_chat_id = '99'") == 3  # and you aren't in it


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
    assert "import" in _text(to)


def test_the_question_goes_with_the_person(conn, load):
    from tealeaves import chats
    from tealeaves.privacy import forget
    load(_full(SAM, _chat(KAI, [SAM, KAI])))
    first = load(_full(ROBIN, _chat(ARI, [ROBIN, ARI])))
    second = load(_full(OLD_SAM, _chat(KAI, [OLD_SAM], first=31)))
    forget.forget(conn, _one(conn, "SELECT person_id FROM handles WHERE platform_user_id = 'user33'"))
    chats.delete(conn, _one(conn, "SELECT id FROM chats WHERE title = 'Kai Moreau'"))
    conn.commit()
    assert own_accounts.open_questions(conn) == []
    assert "Is this your export?" not in _text(f"/import/history/{first}") + _text(f"/import/history/{second}")
    assert _answer(12345, "yes").headers["location"] == "/import"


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
    _answer(_handle(conn, "user33")[0], "yes", confirmed="1")
    assert cleaned() == "Self and Self came, says Self to Self."


def test_a_name_with_nobody_here_is_replaced_too(conn, load, cleaned):
    """Every chat of the export was skipped: nobody has the name, and it is still in other people's messages."""
    load(_full(SAM, _chat(KAI, [SAM, KAI])))
    iid = load(_full(ROBIN, _chat(ROBIN, [ROBIN], "saved_messages")))
    assert _handle(conn, "user33") is None and _asked(conn, iid) is None
    assert cleaned() == "Self and Self came, says Self to Self."


def test_forgetting_them_takes_the_names_of_their_account_too(conn, load, cleaned, tmp_path, monkeypatch):
    """You saved them under another name than their account has."""
    from tealeaves.privacy import forget, names_train
    monkeypatch.setattr(names_train, "forgotten_key", lambda: b"k")
    load(_full(SAM, _chat(ROBIN, [SAM, ROBIN], name="Bobby Swim")))
    conn.execute("UPDATE persons SET display_name = 'Bobby Swim' WHERE display_name = 'Robin Vale'")
    load(_full(ROBIN, _chat(ARI, [ROBIN, ARI])))
    conn.execute("UPDATE imports SET file_name = 'Robin Vale.json' WHERE id = (SELECT max(id) FROM imports)")
    forget.forget(conn, _one(conn, "SELECT person_id FROM handles WHERE platform_user_id = 'user33'"))
    conn.commit()
    hashes = {h for h, in conn.execute("SELECT hash FROM forgotten_name_hashes")}
    assert {names_train.form_hash(b"k", f) for f in ("robin vale", "robin", "vale", "robin_33", "bobby swim")} <= hashes
    assert _one(conn, "SELECT count(*) FROM imports WHERE file_name ILIKE '%%robin%%'") == 0


def test_settings_list_only_your_own_names(conn, load):
    from tealeaves.privacy import own_names
    load(_full(SAM, _chat(KAI, [SAM, KAI])))
    load(_full(ROBIN, _chat(ARI, [ROBIN, ARI])))
    assert own_names.known(conn) == (["Sam Orlo"], ["sam_11"])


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
