"""Who you are in an export that doesn't say (#528): the JSON export of one chat. Invented names only.
Needs DATABASE_URL (see conftest.py).
"""
import json
import os

import pytest

from tealeaves import config as cfg
from tealeaves import db
from tealeaves.importers import telegram_desktop
from tealeaves.privacy.forget import suppression_key

pytestmark = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")

ME, KAI, ROBIN, OLD_ME = 11, 22, 33, 44
NAMES = {ME: "Sam Orlo", KAI: "Kai Moreau", ROBIN: "Robin Vale", OLD_ME: "Sam Before"}


def _chat(cid, senders, kind="personal_chat", name="Kai Moreau", text="hello"):
    return {"name": name, "type": kind, "id": cid, "messages": [
        {"id": i, "type": "message", "date": f"2026-12-01T09:{i:02d}:00", "from": NAMES[s], "from_id": f"user{s}",
         "text": text} for i, s in enumerate(senders, 1)]}


def _group(senders, cid=99):
    return _chat(cid, senders, "private_group", "Book club")


def _full(chats):
    return {"personal_information": {"user_id": ME}, "chats": {"list": chats}}


@pytest.fixture()
def load(conn, tmp_path):
    def load(data, me_setting=None, include_bots=False):
        path = tmp_path / "result.json"
        path.write_text(json.dumps(data))
        c = cfg.Config.load(conn)
        c.data["filters"]["include_bots"] = include_bots
        if me_setting:
            c.data["me"]["telegram_user_id"] = me_setting
        res = telegram_desktop.import_file(conn, path, c)
        conn.commit()
        return res
    return load


def _one(conn, sql, *args):
    row = conn.execute(sql, args).fetchone()
    conn.commit()
    return row and row[0]


def _mine(conn):
    """is_me of each message, chat by chat."""
    return _one(conn, """SELECT array_agg(m.is_me ORDER BY c.platform_chat_id::bigint, m.platform_message_id::int)
                         FROM messages m JOIN chats c ON c.id = m.chat_id""")


def _whose(conn, uid):
    return _one(conn, "SELECT person_id FROM handles WHERE platform_user_id = %s", f"user{uid}")


def _people(conn):
    return _one(conn, "SELECT count(*) FROM persons")


def _report(conn, res, key):
    return _one(conn, "SELECT report->>%s FROM imports WHERE id = %s", key, res["import_id"])


def _owner(conn, res):
    return _report(conn, res, "owner")


@pytest.mark.parametrize("senders", [[ME, KAI], [KAI, ME], [ME, ME]])
@pytest.mark.parametrize("kind", ["personal_chat", "bot_chat"])
def test_in_a_one_to_one_chat_the_other_sender_is_you(conn, load, senders, kind):
    res = load(_chat(KAI, senders, kind), include_bots=True)
    assert _mine(conn) == [s == ME for s in senders]
    stored = 1 if kind == "bot_chat" and KAI not in senders else 2  # a bot that wrote nothing is nobody
    assert _people(conn) == stored and _owner(conn, res) is None


def test_a_chat_where_only_the_other_wrote_names_nobody_as_you(conn, load):
    res = load(_chat(KAI, [KAI, KAI]))
    assert _mine(conn) == [False, False] and _owner(conn, res) is None
    assert _one(conn, "SELECT count(*) FROM handles WHERE person_id = %s", db.me_person_id(conn)) == 0


def test_a_deleted_account_has_no_name_and_still_tells(conn, load):
    chat = _chat(KAI, [KAI, ME], name=None)
    chat["messages"][0]["from"] = None
    load(chat)
    assert _mine(conn) == [False, True] and _people(conn) == 2


def test_saved_messages_are_your_own(conn, load):
    load(_chat(ME, [ME], "saved_messages"))  # not stored by default, and still says who you are
    assert _whose(conn, ME) == db.me_person_id(conn)


def test_a_group_by_itself_says_it_cannot_tell(conn, load):
    res = load(_group([ME, KAI]))
    assert _mine(conn) == [False, False] and _owner(conn, res) == "unknown"


def test_chats_that_disagree_name_nobody(conn, load):
    res = load({"chats": {"list": [_chat(KAI, [KAI, ME]), _chat(ROBIN, [ROBIN, KAI], name="Robin Vale")]}})
    assert not any(_mine(conn)) and _owner(conn, res) == "unknown"


def test_a_full_export_without_account_information_uses_its_one_to_one_chats_for_its_groups(conn, load):
    res = load({"chats": {"list": [_chat(KAI, [KAI, ME]), _group([ROBIN, ME])]}})
    assert _mine(conn) == [False, True, False, True] and _owner(conn, res) is None


def test_an_owner_already_known_is_used_first(conn, load):
    load(_full([_chat(KAI, [KAI, ME])]))
    res = load(_group([ROBIN, ME]))
    assert _mine(conn) == [False, True, False, True] and _owner(conn, res) is None
    res = load(_group([ROBIN, KAI], cid=100))  # you didn't write: nothing of yours to tell, and you are a member
    assert _owner(conn, res) is None
    assert _one(conn, "SELECT member_count FROM chats WHERE platform_chat_id = '100'") == 3


@pytest.mark.parametrize("data", [_chat(ROBIN, [ROBIN, OLD_ME], name="Robin Vale"),
                                  _chat(OLD_ME, [OLD_ME], "saved_messages"),
                                  _chat(ME, [ROBIN], name="Sam Orlo", text="theirs")])
@pytest.mark.parametrize("stored", [False, True])
def test_once_you_are_known_nobody_else_is_taken_as_you(conn, load, data, stored):
    """Someone else's export: their chat with a third person, their Saved Messages, their chat with you."""
    load(_full([_chat(KAI, [KAI, ME])]))
    if stored:  # met in a group of yours before
        load(_group([ROBIN, OLD_ME]))
    res = load(data)
    assert db.me_person_id(conn) not in (_whose(conn, ROBIN), _whose(conn, OLD_ME))
    assert _owner(conn, res) is None and _report(conn, res, "owner_guess") is None


def test_a_bare_number_is_never_compared_with_the_chats_id(conn, load):
    chat = _chat(KAI, [KAI, ME])
    chat["messages"][0]["from_id"] = str(KAI)  # the other side, without "user" before it
    chat["messages"] = chat["messages"][:1]
    load(chat)
    assert _whose(conn, KAI) != db.me_person_id(conn) and _mine(conn) == [False]


def test_the_page_names_who_was_taken_as_you_and_from_which_chat(conn, load):
    from fastapi.testclient import TestClient

    from tealeaves import chats
    from tealeaves.api.app import app
    res = load(_chat(KAI, [KAI, ME]))

    def page():
        return TestClient(app).get(f"/import/history/{res['import_id']}").text.replace("&#39;", "'")
    assert "<b>Sam Orlo</b> (Telegram id 11) as you" in page() and "your chat with Kai Moreau" in page()
    # deleting the chat takes the name from the import, and leaves the sender counted as you: what the page says
    chats.delete(conn, _one(conn, "SELECT id FROM chats"), keep_out=False)
    conn.commit()
    assert "Sam Orlo" not in page() and "sender with Telegram id 11 as you, from a chat that isn't here" in page()
    assert _whose(conn, ME) == db.me_person_id(conn)


@pytest.mark.parametrize("data,words", [(_chat(ME, [ME], "saved_messages"), "from your Saved Messages"),
                                        (_full([_chat(KAI, [KAI, ME])]), None)])
def test_the_page_says_saved_messages_told_and_nothing_where_the_export_said(conn, load, data, words):
    from fastapi.testclient import TestClient

    from tealeaves.api.app import app
    res = load(data)
    page = TestClient(app).get(f"/import/history/{res['import_id']}").text
    assert ("<h2>Who you are</h2>" in page) is bool(words) and (words is None or words in page)


def test_a_second_person_from_before_is_left_until_something_names_you(conn, load):
    load(_group([ME]))  # who you are isn't known yet
    res = load(_chat(KAI, [KAI, ME]))
    assert not any(_mine(conn)) and _people(conn) == 3 and _owner(conn, res) == "apart"
    load(_full([_chat(KAI, [KAI, ME], text="newer")]))
    assert _mine(conn) == [False, True, True] and _people(conn) == 2


def test_the_setting_joins_them_as_before(conn, load):
    load(_group([ME]))
    res = load(_chat(KAI, [KAI, ME]), me_setting=ME)
    assert _mine(conn) == [False, True, True] and _people(conn) == 2 and _owner(conn, res) is None


def test_a_forgotten_persons_id_is_never_taken_for_yours(conn, load):
    gone = _one(conn, "INSERT INTO persons (display_name, forgotten_at) VALUES ('forgotten', now()) RETURNING id")
    conn.execute("INSERT INTO handles (person_id, platform, platform_user_id) VALUES (%s, 'telegram', %s)",
                 (gone, suppression_key("telegram", f"user{ROBIN}")))
    conn.commit()
    load(_chat(KAI, [KAI, ROBIN]))
    assert _whose(conn, ROBIN) is None


@pytest.mark.parametrize("earlier,data,said", [
    (None, _group([ME, KAI]), "doesn't say who you are"),
    (_group([ME]), _chat(KAI, [KAI, ME]), "under a separate person here"),
    (None, _chat(KAI, [KAI, ME]), None)])
def test_the_imports_page_says_when_your_messages_may_not_count_as_yours(conn, load, earlier, data, said):
    from fastapi.testclient import TestClient

    from tealeaves.api.app import app
    if earlier:
        load(earlier)
    res = load(data)
    page = TestClient(app).get(f"/import/history/{res['import_id']}").text.replace("&#39;", "'")
    assert ("<h2>Your messages</h2>" in page) is bool(said)
    assert said is None or said in page
