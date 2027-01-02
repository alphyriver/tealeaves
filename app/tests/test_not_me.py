"""Taking back an account or name that counts as yours but isn't you (#547): afterwards everything is as in a database where it
never was. Invented names only. Needs DATABASE_URL (see conftest.py).
"""
import os
import re

import pytest
from psycopg.errors import ForeignKeyViolation
from psycopg.types.json import Jsonb
from test_search_index import as_from_nothing, complete
from test_whose_export import (ARI, KAI, NAMES, ROBIN, SAM, _answer, _chat, _full, _handle, _one, _text, _web, _yes,  # noqa: F401
                               cleaned, load)

from tealeaves import config as cfg
from tealeaves import db, not_me, own_accounts, people_merge
from tealeaves.analysis.sessions import build_sessions

pytestmark = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")

GROUP = 700


def _here(conn):
    """What is stored, by names: who is here with which ids, whose each message and chat is, who is in it, who started."""
    for (chat,) in conn.execute("SELECT id FROM chats ORDER BY id").fetchall():
        build_sessions(conn, chat, 3)
    me = db.me_person_id(conn)
    name = f"CASE WHEN p.id = {me} THEN 'You' ELSE p.display_name END"
    chat = "(split_part(ch.platform_chat_id, '@', 1), coalesce(a.platform_user_id, ''))::text"
    out = {what: sorted(conn.execute(sql).fetchall(), key=str) for what, sql in {
        "people": f"SELECT {name}, array_remove(p.nicknames, 'Sam Orlo'), p.tracked, ARRAY(SELECT platform_user_id FROM handles h WHERE h.person_id = p.id ORDER BY 1) FROM persons p",
        "handles": f"SELECT platform_user_id, CASE WHEN yours IN ('ask', 'no') THEN yours END, person_id = {me} OR came_with IS NULL FROM handles",
        "messages": f"""SELECT {chat}, m.platform_message_id, {name}, m.is_me, m.sent_as IS NULL OR m.is_me FROM messages m JOIN chats ch ON ch.id = m.chat_id
                        LEFT JOIN handles a ON a.id = ch.account LEFT JOIN persons p ON p.id = m.sender_person_id""",
        "chats": f"SELECT {chat}, ch.title, {name}, ch.skipped_reason FROM chats ch LEFT JOIN handles a ON a.id = ch.account LEFT JOIN persons p ON p.id = ch.counterpart_person_id",
        "members": f"""SELECT {chat}, {name}, cm.first_seen, cm.last_seen FROM chat_members cm JOIN chats ch ON ch.id = cm.chat_id
                       LEFT JOIN handles a ON a.id = ch.account JOIN persons p ON p.id = cm.person_id""",
        "started": f"""SELECT {chat}, s.started_at, s.message_count, {name}, s.initiator_is_me FROM sessions s JOIN chats ch ON ch.id = s.chat_id
                       LEFT JOIN handles a ON a.id = ch.account LEFT JOIN persons p ON p.id = s.initiator_person_id"""}.items()}
    conn.commit()
    return out


def _back(conn, uid, shown=None):
    """Take it back as the page does it."""
    c, handle = cfg.Config.load(conn), _handle(conn, uid)[0]
    done = not_me.take_back(conn, c, handle, shown or not_me.preview(conn, c, handle)["shown"])
    conn.commit()
    return done


def _join(conn, uid):
    assert _yes(conn, _handle(conn, uid)[0]).status_code == 303 and _handle(conn, uid)[1]


def _emptied(conn):
    conn.execute("TRUNCATE persons, chats, imports, own_names, jobs, findings, questions RESTART IDENTITY CASCADE")
    conn.execute("DELETE FROM settings WHERE key = 'state.me_person_id'")
    conn.commit()


def _group(*senders, first=1):
    return _chat(GROUP, senders, "private_group", "Book club", first)


YOURS = _full(SAM, _chat(KAI, [SAM, KAI]), _chat(ROBIN, [ROBIN, SAM, ROBIN]), _group(SAM, ROBIN, KAI))
THEIRS = _full(ROBIN, _chat(ARI, [ROBIN, ARI, ROBIN]), _chat(SAM, [ROBIN, SAM]))
HTML = [(KAI, [SAM, KAI]), (ROBIN, [ROBIN, SAM])], (ARI, [ROBIN, ARI])


@pytest.mark.parametrize("yours, theirs, uid", [([YOURS], THEIRS, "user33"), ([YOURS], _chat(ARI, [ROBIN, ARI]), "user33"),
                                                (*HTML, "name:Robin Vale")], ids=["full", "one chat", "html"])
def test_a_wrong_yes_is_undone_whole(conn, load, yours, theirs, uid):  # noqa: F811
    """Robin is a contact of yours, and a yes on the page of their export joined them to you."""
    def both():
        for data in yours:
            load(data)
        return load(theirs)
    both()
    assert _answer(_handle(conn, uid)[0], "no").status_code == 303
    never = _here(conn)
    _emptied(conn)
    both()
    before = _here(conn)
    _join(conn, uid)
    assert _here(conn) != before
    assert _back(conn, uid)["name"] == "Robin Vale"
    assert _here(conn) == never


@pytest.mark.parametrize("theirs, uid", [(_chat(ARI, [ROBIN, ARI]), "user33"), (THEIRS, "user33"), ((ARI, [ROBIN, ARI]), "name:Robin Vale")],
                         ids=["one chat", "full", "html"])
def test_a_wrong_first_export_is_undone_whole(conn, load, theirs, uid):  # noqa: F811
    """Someone else's export came first, so they were taken as you. Then came yours."""
    load(YOURS)
    load(theirs)
    _answer(_handle(conn, uid)[0], "no")
    never = _here(conn)
    _emptied(conn)
    load(theirs)
    assert _handle(conn, uid)[1]
    load(YOURS)
    if not _handle(conn, "user11")[1]:
        _join(conn, "user11")
    _back(conn, uid)
    assert _here(conn) == never


def test_a_person_with_two_ids_goes_back_with_both(conn, load):  # noqa: F811
    load(YOURS)
    load((KAI, [SAM, KAI]))
    load((ROBIN, [ROBIN, SAM]))  # the same contact, by name
    by_id, by_name = (_one(conn, "SELECT person_id FROM handles WHERE platform_user_id = %s", u) for u in ("user33", "name:Robin Vale"))
    people_merge.merge(conn, by_id, by_name)
    conn.commit()
    before = _here(conn)
    load(THEIRS)
    _join(conn, "user33")
    page = _text(f"/settings/account/not-me/{_handle(conn, 'name:Robin Vale')[0]}")
    assert "Robin Vale (Telegram id 33)" in page and "Robin Vale and" not in page.split("After this")[1].split(".")[0]
    _back(conn, "name:Robin Vale")
    after = _here(conn)
    assert [h[:2] for h in after["handles"] if "33" in h[0] or "Robin" in h[0]] == [("name:Robin Vale", "no"), ("user33", "no")]
    assert [p[0] for p in after["people"]] == ["Ari Stone", "Kai Moreau", "Kai Moreau", "Robin Vale", "You"]
    assert [m for m in after["messages"] if "33" not in m[0] or "44" not in m[0]] and all(m in after["messages"] for m in before["messages"])


def test_what_is_yours_from_elsewhere_isnt_taken_back(conn, load):  # noqa: F811
    load(YOURS)
    load((KAI, [SAM, KAI]))
    c = cfg.Config.load(conn)
    sam, name = _handle(conn, "user11")[0], _handle(conn, "name:Sam Orlo")[0]
    assert not_me.preview(conn, c, sam)["why_not"] is None
    conn.execute("""INSERT INTO telegram_account (id, user_id, display_name) VALUES (1, 11, 'Sam Orlo')
                    ON CONFLICT (id) DO UPDATE SET user_id = 11, display_name = 'Sam Orlo'""")
    assert not_me.preview(conn, c, sam)["why_not"] == "signed in"
    c.data["me"]["names"] = ["sam orlo"]
    assert not_me.preview(conn, c, name)["why_not"] == "name"
    c.data["me"]["telegram_user_id"] = 11
    assert not_me.preview(conn, c, sam)["why_not"] == "setting"
    for handle in (sam, name):
        with pytest.raises(not_me.Changed):
            not_me.take_back(conn, c, handle, "")
        conn.rollback()


def test_the_page_says_what_goes_and_a_later_change_is_asked_again(conn, load):  # noqa: F811
    load(YOURS)
    load(THEIRS)
    _join(conn, "user33")
    _here(conn)
    handle = _handle(conn, "user33")[0]
    session = _one(conn, "SELECT s.id FROM sessions s JOIN chats ch ON ch.id = s.chat_id WHERE ch.platform_chat_id = '33'")
    url = f"/settings/account/not-me/{handle}"
    before = _text(url)
    for says in ("Robin Vale (Telegram id 33) counts as you now", "6 messages count as written by Robin Vale, not by you, also in Book club",
                 "Your one-to-one chat with Robin Vale is with them again", "Robin Vale's own chats (Ari Stone and Sam Orlo) stop counting"):
        assert says in before, says
    assert "on Ask" not in before
    old = not_me.preview(conn, cfg.Config.load(conn), handle)["shown"]
    conn.execute("INSERT INTO questions (question, read_session_ids) VALUES ('Where?', %s)", ([session],))
    conn.commit()
    assert "1 question on Ask, with its answer, which read these conversations" in _text(url)
    r = _web().post(url, data={"shown": old}, follow_redirects=False)
    assert r.headers["location"] == url + "?changed=1" and _handle(conn, "user33")[1]
    assert "changed since you opened the page" in _text(url + "?changed=1")
    now = not_me.preview(conn, cfg.Config.load(conn), handle)["shown"]
    conn.commit()
    r = _web().post(url, data={"shown": now})
    assert "They are someone else again, with 6 messages." in r.text and "You said that you aren" in r.text
    assert not _handle(conn, "user33")[1] and _one(conn, "SELECT count(*) FROM questions") == 0


def _finding(conn, kind, person=None, session=None, read=()):
    return conn.execute("""INSERT INTO findings (kind, job_key, person_id, session_id, route, model, prompt_version, payload)
                           VALUES (%s, %s, %s, %s, 'local', 'm', '1', %s) RETURNING id""",
                        (kind, f"{kind}{person}{session}", person, session, Jsonb({"session_ids": list(read)}))).fetchone()[0]


def test_what_was_read_with_them_as_you_goes_and_is_made_again(conn, load):  # noqa: F811
    load(YOURS)
    load(THEIRS)
    _join(conn, "user33")
    _here(conn)
    sessions = {(pid, who): s for pid, who, s in conn.execute(
        "SELECT split_part(ch.platform_chat_id, '@', 1), h.platform_user_id, s.id FROM sessions s JOIN chats ch ON ch.id = s.chat_id LEFT JOIN handles h ON h.id = ch.account")}
    kai, ari = (_one(conn, "SELECT person_id FROM handles WHERE platform_user_id = %s", u) for u in ("user22", "user44"))
    with_kai, with_ari, with_robin, group = sessions["22", "user11"], sessions["44", "user33"], sessions["33", "user11"], sessions["700", "user11"]
    stays = [_finding(conn, "summary", None, with_kai), _finding(conn, "label", kai, None, [with_kai])]
    for s in (with_ari, with_robin, group):
        _finding(conn, "summary", None, s)
        conn.execute("INSERT INTO embeddings (scope, ref_id, model, vector) VALUES ('session', %s, 'm', %s)", (s, str([0.0] * 1024)))
    _finding(conn, "label", ari, None, [with_ari])
    _finding(conn, "self_profile", None, None, [with_kai, with_ari])
    conn.execute("INSERT INTO questions (question, read_session_ids) VALUES ('With Kai?', %s), ('With Ari?', %s)", ([with_kai], [with_ari, with_kai]))
    me = db.me_person_id(conn)
    conn.execute("INSERT INTO person_photos (person_id, telegram_photo_id, mime, bytes) VALUES (%s, 1, 'image/png', 'x')", (me,))
    conn.execute("DELETE FROM jobs")
    conn.commit()
    page = _text(f"/settings/account/not-me/{_handle(conn, 'user33')[0]}")
    for says in ("The figures are counted again.", "Your own profile is written again.", "The topics, suggested follow-ups and readings of Ari Stone.", "1 question on Ask",
                 "3 summaries. For people you track, chats that count get new ones.",
                 "The picture kept as yours"):
        assert says in page, says
    _back(conn, "user33")
    assert sorted(r[0] for r in conn.execute("SELECT id FROM findings")) == sorted(stays)
    assert [r[0] for r in conn.execute("SELECT question FROM questions")] == ["With Kai?"]
    assert _one(conn, "SELECT count(*) FROM embeddings") == 0 == _one(conn, "SELECT count(*) FROM person_photos")
    queued = {(kind, scope.get("person_id")) for kind, scope in conn.execute("SELECT type, scope FROM jobs")}
    robin = _one(conn, "SELECT person_id FROM handles WHERE platform_user_id = 'user33'")
    assert {("post_import", None), ("rollups", None), ("self_profile", None), ("person_labels", ari), ("person_labels", robin)} <= queued
    assert _one(conn, "SELECT count(*) FROM jobs WHERE type = 'post_import' AND scope->'chat_ids' @> to_jsonb((SELECT id FROM chats WHERE platform_chat_id = '33'))") == 1


def test_their_name_stays_replaced_and_isnt_yours_any_more(conn, load, cleaned):  # noqa: F811
    load(YOURS)
    load(THEIRS)
    asked = cleaned()
    _join(conn, "user33")
    assert cleaned() == "Self and Self came, says Self to Self."
    _back(conn, "user33")
    again = cleaned()
    assert re.fullmatch(r"(Person_\d+) and \1 came, says \1 to Self\.", again) and re.fullmatch(r"(Person_\d+) and \1 came, says \1 to Self\.", asked)
    assert _one(conn, "SELECT nicknames FROM persons WHERE id = %s", db.me_person_id(conn)) == []


def test_every_name_that_an_export_gave_them_goes_back(conn, load, cleaned):  # noqa: F811
    with pytest.MonkeyPatch.context() as m:
        m.setattr("test_whose_export.NAMES", {**NAMES, ROBIN: "Bobby Tarn"})
        load(_chat(ARI, [ROBIN, ARI]))
    load(THEIRS)
    _back(conn, "user33")
    assert conn.execute("SELECT p.display_name, p.nicknames FROM persons p JOIN handles h ON h.person_id = p.id WHERE h.platform_user_id = 'user33'").fetchone() == ("Robin Vale", ["Bobby Tarn"])
    assert re.fullmatch(r"(Person_\d+) came with \1\.", cleaned("Bobby Tarn came with Robin Vale."))


def test_a_name_that_you_have_too_stays_yours(conn, load):  # noqa: F811
    """Both of you are called Robin Vale: your own account says so."""
    NAMES_ = {**NAMES, SAM: "Robin Vale"}
    with pytest.MonkeyPatch.context() as m:
        m.setattr("test_whose_export.NAMES", NAMES_)
        load(_full(SAM, _chat(KAI, [SAM, KAI])))
        load(_full(ROBIN, _chat(ARI, [ROBIN, ARI])))
        _join(conn, "user33")
        _back(conn, "user33")
    assert _one(conn, "SELECT nicknames FROM persons WHERE id = %s", db.me_person_id(conn)) == ["Robin Vale"]


def test_no_later_export_makes_them_you_again(conn, load):  # noqa: F811
    load(_chat(ARI, [ROBIN, ARI]))
    page = _text(f"/import/history/{_one(conn, 'SELECT max(id) FROM imports')}")
    assert "Not you? Take it back" in page
    _back(conn, "user33")
    assert "You said since that this isn't you" in _text(f"/import/history/{_one(conn, 'SELECT max(id) FROM imports')}")
    assert _one(conn, "SELECT count(*) FROM messages WHERE is_me") == 0 and own_accounts.handles(conn) == set()
    load(_chat(ARI, [ROBIN, ARI, ROBIN], text="hello again"))
    load(_full(ROBIN, _chat(KAI, [ROBIN, KAI])))
    assert _handle(conn, "user33")[1:] == (False, "no") and _one(conn, "SELECT count(*) FROM messages WHERE is_me") == 0
    # and a yes still can
    page = _text("/settings/account")
    assert "You said that you aren't Robin Vale" in page and "None yet." in page
    _join(conn, "user33")
    assert _one(conn, "SELECT count(*) FROM messages WHERE NOT is_me AND sender_person_id = %s", db.me_person_id(conn)) == 0


def test_another_copy_of_a_small_group_counts_in_its_place(conn, load):  # noqa: F811
    """Robin's copy of your group came first and counts while Robin is you, so yours doesn't."""
    load(_full(ROBIN, _chat(ARI, [ROBIN, ARI]), _group(ROBIN, SAM, ARI, first=5)))
    load(_full(SAM, _chat(KAI, [SAM, KAI]), _group(SAM, ROBIN, first=20)))
    _join(conn, "user11")
    load(_full(SAM, _chat(KAI, [SAM, KAI, SAM]), _group(SAM, ROBIN, SAM, first=20)))
    copies = "SELECT array_agg((h.platform_user_id, ch.skipped_reason)::text ORDER BY h.platform_user_id) FROM chats ch JOIN handles h ON h.id = ch.account WHERE ch.kind = 'group'"
    assert _one(conn, copies) == ["(user11,second_copy)", "(user33,)"]
    _back(conn, "user33")
    assert _one(conn, copies) == ["(user11,)", "(user33,other_account)"]
    mine = _one(conn, "SELECT ch.id FROM chats ch JOIN handles h ON h.id = ch.account WHERE ch.kind = 'group' AND h.platform_user_id = 'user11'")
    assert _one(conn, "SELECT count(*) FROM jobs WHERE type = 'post_import' AND scope->'chat_ids' @> to_jsonb(%s::bigint)", mine)


def test_messages_from_before_that_say_nothing_stay_yours(conn, load):  # noqa: F811
    load(YOURS)
    load(THEIRS)
    _join(conn, "user33")
    conn.execute("UPDATE messages SET sent_as = NULL")
    conn.commit()
    page = _text(f"/settings/account/not-me/{_handle(conn, 'user33')[0]}")
    mine = _one(conn, "SELECT count(*) FROM messages WHERE is_me")
    assert "No message is known to be from Robin Vale" in page and "Messages from before 0.14.0 that nothing says the account of yet." in page
    assert page.count(f"{mine} messages") == 1
    _back(conn, "user33")
    assert _one(conn, "SELECT count(*) FROM messages WHERE is_me") == mine


@pytest.mark.parametrize("sure", ["yes", "signed in", "typed"])
def test_an_earlier_guess_is_asked_about_once_you_are_known(conn, load, sure):  # noqa: F811
    load(_chat(ARI, [ROBIN, ARI]))
    ask = "Is Robin Vale (Telegram id 33) also you?"
    assert ask not in _text("/import") and ask not in _text("/")
    load(YOURS)
    assert ask not in _text("/import")  # the question about the new account comes first
    if sure == "yes":
        _join(conn, "user11")
    elif sure == "signed in":
        conn.execute("INSERT INTO telegram_account (id, user_id, display_name) VALUES (1, 11, 'Sam Orlo') ON CONFLICT (id) DO UPDATE SET user_id = 11")
        people_merge.claim_own_handle(conn, "telegram", "user11", db.me_person_id(conn))
    else:
        cfg.set_ui_setting(conn, "me.telegram_user_id", 11)
        people_merge.claim_own_handle(conn, "telegram", "user11", db.me_person_id(conn))
    conn.commit()
    handle = _handle(conn, "user33")[0]
    assert ask in _text("/import") and "before tealeaves knew you as Sam Orlo (Telegram id 11)" in _text("/import")
    assert ask + " Their messages count as yours." in _text("/")
    assert f'href="/settings/account/not-me/{handle}">No, this isn\'t me' in _web().get("/import").text.replace("&#39;", "'")
    assert _web().post(f"/settings/account/me/{handle}", data={"back": "import"}, follow_redirects=False).headers["location"] == "/import"
    assert ask not in _text("/import") and _handle(conn, "user33")[1:] == (True, "sure")


@pytest.mark.parametrize("name, asks", [("Robin Vale", True), ("Sam Orlo", False)])
def test_a_guessed_name_is_asked_about_when_none_of_your_accounts_has_it(conn, load, name, asks):  # noqa: F811
    with pytest.MonkeyPatch.context() as m:
        m.setattr("test_whose_export.NAMES", {**NAMES, ROBIN: name})
        load((ARI, [ROBIN, ARI]))
    load(YOURS)
    _join(conn, "user11")
    assert (f"Is {name} also you?" in _text("/import")) == asks


def test_a_read_only_account_sees_no_button(conn, load, monkeypatch):  # noqa: F811
    from types import SimpleNamespace

    from starlette.requests import Request
    load(YOURS)
    monkeypatch.setattr(Request, "state", property(lambda self: SimpleNamespace(account={"access": "user", "name": "Kim", "id": 2})), raising=False)
    handle = _handle(conn, "user11")[0]
    for path in (f"/settings/account/not-me/{handle}", "/settings/account"):
        assert "not-me" not in _web().get(path).text.split("<main")[-1], path


def _chats(conn):
    """(Telegram id, whose, kind, why it doesn't count, with whom) of each chat."""
    rows = conn.execute("""SELECT split_part(ch.platform_chat_id, '@', 1), h.platform_user_id, ch.kind, ch.skipped_reason, p.display_name FROM chats ch
                           LEFT JOIN handles h ON h.id = ch.account LEFT JOIN persons p ON p.id = ch.counterpart_person_id ORDER BY 1, 2""").fetchall()
    conn.commit()
    return rows


def test_your_chat_with_them_isnt_taken_for_their_saved_messages(conn, load):  # noqa: F811
    """Saved Messages have the id of their owner, and so has your chat with them."""
    from tealeaves.privacy import forget
    friend = _full(ROBIN, _chat(ROBIN, [ROBIN, ROBIN], "saved_messages"), _chat(ARI, [ROBIN, ARI]))
    load(friend)
    load(_full(SAM, _chat(KAI, [SAM, KAI]), _chat(ROBIN, [SAM, ROBIN, SAM], first=10)), telegram_user_id=SAM)
    assert ("33", "user11", "direct", None) in [c[:4] for c in _chats(conn)]
    _back(conn, "user33")
    assert ("33", "user11", "direct", None, "Robin Vale") in _chats(conn)
    forget.forget(conn, _one(conn, "SELECT person_id FROM handles WHERE platform_user_id = 'user33'"))
    assert _one(conn, "SELECT count(*) FROM chats WHERE title = 'Robin Vale' OR platform_chat_id = '33'") == 0


def test_a_chat_that_went_into_their_saved_messages_is_put_right(conn, load):  # noqa: F811
    load(_full(ROBIN, _chat(ARI, [ROBIN, ARI])))
    load(_full(SAM, _chat(KAI, [SAM, KAI]), _chat(ROBIN, [SAM, ROBIN, SAM], first=10)), telegram_user_id=SAM)
    conn.execute("UPDATE chats SET kind = 'saved' WHERE platform_chat_id = '33'")  # as an import before did it
    conn.commit()
    assert "Your one-to-one chat with Robin Vale is with them again" in _text(f"/settings/account/not-me/{_handle(conn, 'user33')[0]}")
    _back(conn, "user33")
    assert ("33", "user11", "direct", None, "Robin Vale") in _chats(conn)


@pytest.mark.parametrize("first, then", [(_chat(ARI, [ROBIN, ARI]), (KAI, [ROBIN, KAI])), ((ARI, [ROBIN, ARI]), _chat(KAI, [ROBIN, KAI])),
                                         ((ARI, [ROBIN, ARI]), _full(ROBIN, _chat(KAI, [ROBIN, KAI])))], ids=["then html", "then one chat", "then full"])
def test_an_export_of_another_kind_asks(conn, load, first, then):  # noqa: F811
    """A no is on an id or a name, and the other kind of export knows them by the other."""
    load(first)
    _back(conn, "name:Robin Vale" if isinstance(first, tuple) else "user33")
    load(then)
    assert _one(conn, "SELECT count(*) FROM messages WHERE is_me") == 0
    assert "Is Robin Vale also you?" in _text("/import")


def _odd(chat):
    """The same numbers, sent at other moments: another account's copy."""
    messages = [{**m, "date": f"2026-12-01T09:{10 + 3 * n:02d}:{17 + 5 * n:02d}"} for n, m in enumerate(chat["messages"])]
    return {**chat, "messages": messages}


def test_a_group_that_stood_back_for_theirs_counts_again(conn, load):  # noqa: F811
    """An export of one group doesn't say whose it is, so it didn't count beside the copy of the account that was you."""
    load(_full(ROBIN, _chat(ARI, [ROBIN, ARI]), _odd(_group(ROBIN, SAM, ROBIN, first=9))))
    load(_group(SAM, KAI, SAM, first=9))
    load(_full(SAM, _chat(KAI, [SAM, KAI])))
    _join(conn, "user11")
    assert [c[1:4] for c in _chats(conn) if c[0] == "700"] == [("user33", "group", None), (None, "group", "other_account")]
    assert "Book club counts from now on." in _text(f"/settings/account/not-me/{_handle(conn, 'user33')[0]}")
    _back(conn, "user33")
    assert [c[1:4] for c in _chats(conn) if c[0] == "700"] == [("user33", "group", "other_account"), (None, "group", None)]
    assert _one(conn, "SELECT platform_chat_id FROM chats WHERE kind = 'group' AND skipped_reason IS NULL") == "700"


def test_with_nobody_known_any_more_the_rest_counts_as_it_would_have(conn, load):  # noqa: F811
    load(_chat(ARI, [ROBIN, ARI]))
    load(_chat(ROBIN, [SAM, ROBIN, SAM]))  # your own chat with the friend whose export came first
    assert ("33", "user11", "direct", "other_account") in [c[:4] for c in _chats(conn)]
    _back(conn, "user33")
    assert ("33", "user11", "direct", None, "Robin Vale") in _chats(conn) and ("44", "user33", "direct", "other_account", "Ari Stone") in _chats(conn)


def test_your_own_chat_that_their_export_went_into_stays_yours(conn, load):  # noqa: F811
    load((KAI, [SAM, KAI]))
    conn.execute("UPDATE chats SET account = NULL")
    conn.execute("UPDATE messages SET sent_as = NULL")  # as 0.13 stored them
    conn.commit()
    load((ARI, [ROBIN, ARI]))
    _join(conn, "name:Robin Vale")
    load((KAI, [SAM, KAI, ROBIN, KAI]))  # says nothing of whose it is, so it goes into the chat that is there
    kais = [c for c in _chats(conn) if c[4] == "Kai Moreau"]
    assert [c[1:4] for c in kais] == [(None, "direct", None)]
    page = _text(f"/settings/account/not-me/{_handle(conn, 'name:Robin Vale')[0]}")
    assert "2 messages count as written by Robin Vale, not by you, also in Kai Moreau" in page and "Robin Vale's own chat (Ari Stone) stops counting" in page
    _back(conn, "name:Robin Vale")
    assert [c for c in _chats(conn) if c[4] == "Kai Moreau"] == kais
    assert _one(conn, """SELECT array_agg(CASE WHEN m.is_me THEN 'You' ELSE p.display_name END ORDER BY m.id) FROM messages m
                         JOIN chats ch ON ch.id = m.chat_id JOIN persons p ON p.id = m.sender_person_id
                         WHERE ch.title = 'Kai Moreau'""") == ["You", "Kai Moreau", "Robin Vale", "Kai Moreau"]


def test_your_copy_of_a_group_that_was_left_out_can_be_uploaded_again(conn, load):  # noqa: F811
    load(_full(SAM, _chat(KAI, [SAM, KAI])))
    load(_full(ROBIN, _group(SAM, ROBIN, KAI, first=40)))
    _join(conn, "user33")
    yours = _full(SAM, _chat(KAI, [SAM, KAI, SAM]), _group(SAM, ROBIN, KAI))
    status = "SELECT status FROM imports WHERE id = %s"
    assert [_one(conn, status, load(yours)) for _ in range(2)] == ["done", "duplicate"]
    assert [c[1] for c in _chats(conn) if c[0] == str(GROUP)] == ["user33"]
    page = _text(f"/settings/account/not-me/{_handle(conn, 'user33')[0]}")
    assert "In Book club too? Upload your newest export again" in page
    _back(conn, "user33")
    assert _one(conn, status, load(yours)) == "done"
    assert [c[1:4:2] for c in _chats(conn) if c[0] == str(GROUP)] == [("user11", None), ("user33", "other_account")]


def test_your_copy_of_a_group_from_before_can_be_uploaded_again(conn, load):  # noqa: F811
    """It went when theirs came whole, as both have the same messages."""
    load(YOURS)
    conn.execute("UPDATE chats SET account = NULL, mixed = true")
    conn.commit()
    group = _group(SAM, ROBIN, KAI)
    load(_full(ROBIN, {**group, "messages": [{**m, "id": m["id"] + 40} for m in group["messages"]]}))
    _join(conn, "user33")
    assert _one(conn, "SELECT count(*) FROM messages m JOIN chats ch ON ch.id = m.chat_id WHERE ch.kind = 'group' AND ch.skipped_reason IS NULL") == 3
    page = _text(f"/settings/account/not-me/{_handle(conn, 'user33')[0]}")
    assert "In Book club too? Upload your newest export again" in page
    _back(conn, "user33")
    assert _one(conn, "SELECT status FROM imports WHERE id = %s", load(YOURS)) == "done"
    assert _one(conn, "SELECT count(*) FROM messages m JOIN chats ch ON ch.id = m.chat_id WHERE ch.kind = 'group' AND ch.skipped_reason IS NULL") == 3


def test_no_export_is_named_where_none_left_a_group_out(conn, load):  # noqa: F811
    load(YOURS)
    load(_full(ROBIN, _group(SAM, ROBIN, KAI, first=40)))
    _join(conn, "user33")
    assert "your own copy" not in _text(f"/settings/account/not-me/{_handle(conn, 'user33')[0]}")
    _back(conn, "user33")
    assert _one(conn, "SELECT status FROM imports WHERE id = %s", load(YOURS)) == "duplicate"


@pytest.mark.parametrize("first", [SAM, ROBIN])
def test_a_large_group_that_both_are_in_stays_yours(conn, load, first):  # noqa: F811
    """It is one chat for every account in it, whoever's export came first."""
    large = [_full(a, _chat(KAI if a == SAM else ARI, [a]), _chat(901, [SAM, ROBIN, KAI, SAM], "private_supergroup", "Choir")) for a in (SAM, ROBIN)]
    for data in large if first == SAM else large[::-1]:
        load(data)
    if not _handle(conn, "user33")[1]:
        _join(conn, "user33")
    if not _handle(conn, "user11")[1]:
        _join(conn, "user11")
    _back(conn, "user33")
    assert [c[1:4] for c in _chats(conn) if c[4] is None and c[0] == "901"] == [("user11", "group", None)]
    assert _one(conn, """SELECT count(*) FROM messages m JOIN chats ch ON ch.id = m.chat_id WHERE ch.title = 'Choir' AND m.is_me""") == 2


def test_a_summary_that_is_being_written_isnt_kept(conn, load):  # noqa: F811
    """Its conversation is made anew, so what the model read with them as you has nowhere to go."""
    load(YOURS)
    load(THEIRS)
    _join(conn, "user33")
    _here(conn)
    old = _one(conn, "SELECT s.id FROM sessions s JOIN chats ch ON ch.id = s.chat_id WHERE ch.platform_chat_id = '33'")
    kai = _one(conn, "SELECT s.id FROM sessions s JOIN chats ch ON ch.id = s.chat_id WHERE ch.platform_chat_id = '22'")
    _back(conn, "user33")
    _here(conn)
    assert not _one(conn, "SELECT EXISTS (SELECT 1 FROM sessions WHERE id = %s)", old) and _one(conn, "SELECT EXISTS (SELECT 1 FROM sessions WHERE id = %s)", kai)
    with pytest.raises(ForeignKeyViolation):
        _finding(conn, "summary", None, old)
    conn.rollback()


def test_a_name_that_wasnt_known_is_learned(conn, load, cleaned):  # noqa: F811
    load(_chat(ARI, [ROBIN, ARI]), telegram_user_id=ROBIN)  # typed wrongly, so nothing was guessed
    _back(conn, "user33")
    assert _one(conn, "SELECT count(*) FROM persons WHERE display_name = 'Unknown user33'") == 1
    load(_full(SAM, _chat(ROBIN, [ROBIN, SAM, ROBIN])))
    assert re.fullmatch(r"(Person_\d+) and \1 came to Self\.", cleaned("Robin Vale and Vale came to Sam Orlo."))
    assert _one(conn, "SELECT count(*) FROM persons WHERE display_name = 'Robin Vale'") == 1


def test_your_chat_with_them_says_their_name(conn, load):  # noqa: F811
    load(_chat(ARI, [ROBIN, ARI]), telegram_user_id=ROBIN)
    load(_chat(ROBIN, [ROBIN, SAM]))
    c = cfg.Config.load(conn)
    assert not_me.preview(conn, c, _handle(conn, "user33")[0])["name"] == "Robin Vale"


@pytest.mark.parametrize("given", ["signed in", "typed"])
def test_a_whole_export_taken_for_yours_is_asked_about_when_you_give_your_account(conn, load, given):  # noqa: F811
    """Right away, before anything of your account is stored, but not after a yes to another account: both can be yours."""
    load(_full(ROBIN, _chat(ARI, [ROBIN, ARI])))
    ask = "Is Robin Vale (Telegram id 33) also you?"
    assert ask not in _text("/import")
    load(YOURS)
    _join(conn, "user11")
    assert ask not in _text("/import")
    if given == "typed":
        cfg.set_ui_setting(conn, "me.telegram_user_id", 77)
    else:
        conn.execute("INSERT INTO telegram_account (id, user_id, display_name) VALUES (1, 77, 'Sam O') ON CONFLICT (id) DO UPDATE SET user_id = 77")
    conn.commit()
    assert ask in _text("/import") and f"before tealeaves knew you as {'Telegram id 77' if given == 'typed' else 'Sam O (Telegram id 77)'}" in _text("/import")


def test_the_page_names_the_rest_that_goes(conn, load):  # noqa: F811
    load(YOURS)
    load(THEIRS)
    _join(conn, "user33")
    _here(conn)
    ari = _one(conn, "SELECT person_id FROM handles WHERE platform_user_id = 'user44'")
    chat, session = conn.execute("SELECT ch.id, s.id FROM sessions s JOIN chats ch ON ch.id = s.chat_id WHERE ch.counterpart_person_id = %s", (ari,)).fetchone()
    label = _finding(conn, "label", ari, None, [session])
    batch = conn.execute("INSERT INTO check_batches (kind, purpose, title) VALUES ('traits', 'labels', 't') RETURNING id").fetchone()[0]
    conn.execute("INSERT INTO check_items (batch_id, position, person_ids, finding_id, subject) VALUES (%s, 1, %s, %s, 'how they write'), (%s, 2, %s, %s, 'again')",
                 (batch, [ari], label, batch, [ari], label))
    conn.execute("""INSERT INTO follow_ups (person_id, chat_id, text, owner, kind, state, found_by, checked_to) VALUES (%s, %s, 'Call Ari', 'me', 'promise', 'kept', 'you', now())""", (ari, chat))
    conn.commit()
    page = _text(f"/settings/account/not-me/{_handle(conn, 'user33')[0]}")
    assert "2 answers or open questions in Checks" in page and "1 follow-up that you kept from Robin Vale's chats isn't listed any more" in page
    assert "Notes, a tag and tracking from before don't come back." in page and "kept out" not in page.lower()
    conn.execute("DELETE FROM jobs")
    _back(conn, "user33")
    assert _one(conn, "SELECT count(*) FROM check_items") == 0
    assert not _one(conn, "SELECT count(*) FROM jobs WHERE scope->>'person_id' = %s", str(db.me_person_id(conn)))


def test_two_ids_that_are_you_are_named_once(conn, load):  # noqa: F811
    load((KAI, [SAM, KAI]))
    load((ARI, [ROBIN, ARI]))
    load(_full(ROBIN, _chat(KAI, [ROBIN, KAI])))
    a, b = (_one(conn, "SELECT person_id FROM handles WHERE platform_user_id = %s", u) for u in ("name:Robin Vale", "user33"))
    people_merge.merge(conn, b, a)
    conn.commit()
    _join(conn, "user33")
    assert ["Robin Vale (Telegram id 33)"] in [y["called"] for y in not_me.yours(conn, cfg.Config.load(conn))]


@pytest.mark.parametrize("out", [False, True])
def test_a_chat_in_the_row_of_saved_messages_isnt_stored_twice(conn, load, out):  # noqa: F811
    from tealeaves import chats
    mine = _full(SAM, _chat(KAI, [SAM, KAI]), _chat(ROBIN, [SAM, ROBIN, SAM], first=10))
    load(mine, telegram_user_id=SAM)
    conn.execute("UPDATE chats SET kind = 'saved' WHERE platform_chat_id = '33'")
    if out:
        chats.keep_out(conn, _one(conn, "SELECT id FROM chats WHERE platform_chat_id = '33'"))
    conn.commit()
    load(_full(SAM, _chat(KAI, [SAM, KAI]), _chat(ROBIN, [SAM, ROBIN, SAM, SAM], first=10)), telegram_user_id=SAM)
    assert [c for c in _chats(conn) if c[0] == "33"] == [("33", "user11", "direct", "excluded" if out else None, "Robin Vale")]


def test_saved_messages_have_one_row(conn, load):  # noqa: F811
    """Also where a chat with you, of the account that was taken for you, has your id."""
    load(_full(ROBIN, _chat(ARI, [ROBIN, ARI]), _chat(SAM, [ROBIN, SAM])))
    for n in range(3):
        load(_full(SAM, _chat(SAM, [SAM], "saved_messages"), _chat(KAI, [SAM, KAI] + [SAM] * n)), telegram_user_id=SAM)
    assert _one(conn, "SELECT count(*) FROM chats WHERE split_part(platform_chat_id, '@', 1) = '11'") == 2


@pytest.mark.parametrize("how", ["keep out", "delete"])
def test_a_group_you_kept_out_stays_out(conn, load, how):  # noqa: F811
    from tealeaves import chats
    load(_full(ROBIN, _chat(ARI, [ROBIN, ARI]), _group(ROBIN, SAM, ARI, first=5)))
    load(_full(SAM, _chat(KAI, [SAM, KAI]), _group(SAM, ROBIN, first=20)))
    _join(conn, "user11")
    load(_full(SAM, _chat(KAI, [SAM, KAI, SAM]), _group(SAM, ROBIN, SAM, first=20)))
    copy = "SELECT ch.id FROM chats ch JOIN handles h ON h.id = ch.account WHERE ch.kind = 'group' AND h.platform_user_id = "
    conn.execute(f"UPDATE chats SET skipped_reason = 'second_copy' WHERE id = ({copy} 'user11')")
    theirs = _one(conn, f"{copy} 'user33'")
    chats.keep_out(conn, theirs) if how == "keep out" else chats.delete(conn, theirs)
    conn.commit()
    assert "Book club" not in _text(f"/settings/account/not-me/{_handle(conn, 'user33')[0]}").split("from now on")[0].split("What changes")[1].split("stop")[-1]
    _back(conn, "user33")
    assert _one(conn, "SELECT count(*) FROM chats WHERE kind = 'group' AND skipped_reason IS NULL") == 0
    assert _one(conn, f"SELECT excluded FROM chats WHERE id = ({copy} 'user11')")


def test_one_copy_of_a_group_counts_afterwards(conn, load):  # noqa: F811
    """Yours, and not also one whose export didn't say whose it was."""
    kais = _odd(_group(KAI, SAM, KAI, first=9))
    load(_full(ROBIN, _chat(ARI, [ROBIN, ARI]), _group(ROBIN, SAM, ROBIN, first=9)))
    load(kais)
    load(_full(SAM, _chat(KAI, [SAM, KAI]), {**kais, "messages": [{**m, "id": m["id"] + 100} for m in kais["messages"]]}))
    _join(conn, "user11")
    page = _text(f"/settings/account/not-me/{_handle(conn, 'user33')[0]}")
    assert page.count("Book club counts from now on") == 1
    _back(conn, "user33")
    assert [c[1] for c in _chats(conn) if c[2] == "group" and c[3] is None] == ["user11"]


def test_the_page_says_what_counts_with_nobody_known(conn, load):  # noqa: F811
    load(_chat(ARI, [ROBIN, ARI]))
    load(_chat(ROBIN, [SAM, ROBIN, SAM]))
    _here(conn)
    _finding(conn, "self_profile", None, None, [_one(conn, "SELECT min(id) FROM sessions")])
    conn.commit()
    page = _text(f"/settings/account/not-me/{_handle(conn, 'user33')[0]}")
    for says in ("Robin Vale counts from now on.", "Your one-to-one chat with Robin Vale is with them again",
                 "What is deleted Your own profile, until tealeaves knows you."):
        assert says in page, says


def test_later_messages_are_read_again_for_a_kept_follow_up(conn, load):  # noqa: F811
    load(YOURS)
    load(THEIRS)
    _join(conn, "user33")
    me = db.me_person_id(conn)
    chat, first, last = conn.execute("""SELECT ch.id, min(m.id), max(m.id) FROM chats ch JOIN messages m ON m.chat_id = ch.id
                                        WHERE ch.platform_chat_id = '33' GROUP BY 1""").fetchone()
    kept = conn.execute("""INSERT INTO follow_ups (person_id, chat_id, text, owner, kind, state, found_by, checked_to)
                           VALUES (%s, %s, 'Bring the book', 'me', 'promise', 'kept', 'model', now()) RETURNING id""", (me, chat)).fetchone()[0]
    conn.execute("INSERT INTO follow_up_messages (follow_up_id, message_id, role, says) VALUES (%s, %s, 'source', NULL), (%s, %s, 'later', 'done')",
                 (kept, first, kept, last))
    conn.execute("INSERT INTO follow_up_reads VALUES (%s, %s)", (kept, last))
    conn.execute("INSERT INTO follow_up_read_to (follow_up_id, chat_id, read_id) VALUES (%s, %s, %s)", (kept, chat, last))
    conn.commit()
    assert "1 follow-up from messages of Robin Vale. Is the next step still yours?" in _text(
        f"/settings/account/not-me/{_handle(conn, 'user33')[0]}")
    _back(conn, "user33")
    robin = _one(conn, "SELECT person_id FROM handles WHERE platform_user_id = 'user33'")
    assert conn.execute("SELECT person_id, state FROM follow_ups").fetchall() == [(robin, "kept")]
    assert conn.execute("SELECT role FROM follow_up_messages").fetchall() == [("source",)]
    assert _one(conn, "SELECT (SELECT count(*) FROM follow_up_reads) + (SELECT count(*) FROM follow_up_read_to)") == 0


def test_a_name_you_typed_leaves_the_question(conn, load):  # noqa: F811
    load((ARI, [ROBIN, ARI]))
    load((KAI, [SAM, KAI]))
    c = cfg.Config.load(conn)
    assert not not_me.in_doubt(conn, c)
    _join(conn, "name:Sam Orlo")
    for typed in ([], ["Sam Orlo"]):
        c.data["me"]["names"] = typed
        assert [y["called"] for y in not_me.in_doubt(conn, c)] == [["Robin Vale"]]


class _InBetween:
    """A connection on which something else happens just before the statement with this number."""

    def __init__(self, conn, number, happens):
        self.conn, self.left, self.happens = conn, number, happens

    def __getattr__(self, name):
        return getattr(self.conn, name)

    def execute(self, *args, **more):
        self.left -= 1
        if self.left == 0:
            self.happens()
        return self.conn.execute(*args, **more)


@pytest.mark.parametrize("wrong, uid, back", [
    ([(ARI, [ROBIN, ARI])], "name:Robin Vale", True), ([_chat(ARI, [ROBIN, ARI])], "user33", True), ([THEIRS], "user33", True),
    ([YOURS, THEIRS], "user33", True), ([THEIRS], "user33", False)],
    ids=["a guess from html", "a guess from one chat", "a first full export", "a wrong yes", "a yes again"])
def test_their_name_is_replaced_at_every_moment(conn, load, cleaned, wrong, uid, back):  # noqa: F811
    """The names are read in several statements: whoever becomes you or someone else between two of them is replaced all the same."""
    import psycopg

    from tealeaves.privacy.anonymiser import Anonymiser
    c, number, happened = cfg.Config.load(conn), 0, [True]
    while happened:  # until it has fewer statements
        number, happened = number + 1, []
        _emptied(conn)
        for data in wrong:
            load(data)
        if len(wrong) > 1:
            _join(conn, uid)
        if not back:  # someone with a second name from a merge, who has a stand-in already
            them = _back(conn, uid)["person"]
            other = conn.execute("INSERT INTO persons (display_name) VALUES ('Bobby Tarn') RETURNING id").fetchone()[0]
            conn.execute("INSERT INTO handles (person_id, platform, platform_user_id) VALUES (%s, 'telegram', 'name:Bobby Tarn')", (other,))
            people_merge.merge_all(conn, [them, other], them, "Robin Vale")
            conn.commit()
            Anonymiser(conn, c)._known_names()
            conn.commit()
        handle = _handle(conn, uid)[0]

        def happens():
            happened.append(True)
            with psycopg.connect(os.environ["DATABASE_URL"]) as other:
                other.execute("SET lock_timeout = '5s'")
                if back:
                    not_me.take_back(other, c, handle, not_me.preview(other, c, handle)["shown"])
                else:
                    own_accounts.say_yes(other, c, handle, own_accounts.question(other, handle)["shown"])
        anonymiser = Anonymiser(_InBetween(conn, number, happens), c)
        try:
            anonymiser._known_names()
        except ForeignKeyViolation:  # a yes between two of them takes the person whose stand-in is saved: nothing is sent, and the job runs again
            conn.rollback()
            assert not back
            continue
        anonymiser.conn = conn
        out = anonymiser.clean_text("Robin Vale and Vale came" + (", says @robin_33." if THEIRS in wrong else "."), False)[0]
        conn.rollback()
        assert re.fullmatch(r"(Self|Person_\d+) and (Self|Person_\d+) came(, says (Self|Person_\d+))?\.", out), (number, out)
        assert back or "Tarn" not in anonymiser.clean_text("Bobby Tarn and Tarn came.", False)[0], number
    assert number > 8


def test_the_page_counts_every_request_that_goes(conn, load):  # noqa: F811
    """As the delete finds them (outbound.purge_previews): also those that don't name their conversations, and the decided ones."""
    load(YOURS)
    load(THEIRS)
    _join(conn, "user33")
    _here(conn)
    handle = _handle(conn, "user33")[0]
    chat, session = conn.execute("""SELECT ch.id, s.id FROM sessions s JOIN chats ch ON ch.id = s.chat_id WHERE ch.platform_chat_id = '33'""").fetchone()
    kai, with_kai = conn.execute("""SELECT ch.counterpart_person_id, s.id FROM sessions s JOIN chats ch ON ch.id = s.chat_id
                                    WHERE split_part(ch.platform_chat_id, '@', 1) = '22'""").fetchone()
    job = conn.execute("INSERT INTO jobs (type, scope, status, queue, dedupe_key) VALUES ('session_summary', %s, 'awaiting_approval', 'gpu', 'x') RETURNING id", (Jsonb({"chat_id": chat}),)).fetchone()[0]
    me = db.me_person_id(conn)
    for kind, people, sessions, job_id, status in (
            ("person_labels", [], [session], None, "pending"), ("self_profile", [], [], None, "pending"), ("self_profile", [], [999999], None, "approved"),
            ("session_summary", [], [with_kai], job, "pending"), ("person_labels", [me], [], None, "rejected"),
            ("person_labels", [kai], [with_kai], None, "pending")):  # the last one stays
        conn.execute("""INSERT INTO outbound_pending (job_type, destination, payload, replacements, person_ids, session_ids, job_id, status)
                        VALUES (%s, 'claude', '{}', '[]', %s, %s, %s, %s)""", (kind, people, sessions, job_id, status))
    conn.commit()
    page = _text(f"/settings/account/not-me/{handle}")
    assert "3 requests waiting for your approval." in page and "2 requests that you decided." in page
    _back(conn, "user33")
    assert [r[0] for r in conn.execute("SELECT person_ids FROM outbound_pending")] == [[kai]]


@pytest.mark.parametrize("noted", [True, False])
def test_someone_kept_out_before_a_yes_is_kept_out_again(conn, load, noted):  # noqa: F811
    from tealeaves import people_actions
    load(YOURS)
    load(THEIRS)
    robin = _one(conn, "SELECT person_id FROM handles WHERE platform_user_id = 'user33'")
    people_actions.act(conn, "exclude", [robin])
    conn.commit()
    _join(conn, "user33")
    if not noted:  # by a version that didn't
        conn.execute("UPDATE handles SET kept_out = NULL")
        conn.commit()
    page = _text(f"/settings/account/not-me/{_handle(conn, 'user33')[0]}")
    assert ("Robin Vale is kept out again." in page, "Keep them out again on their page." in page) == (noted, not noted)
    them = _back(conn, "user33")["person"]
    assert _one(conn, "SELECT excluded FROM persons WHERE id = %s", them) is noted
    assert _one(conn, "SELECT count(*) FROM jobs WHERE type = 'index_passages'") == 1
    # and who wasn't isn't
    people_actions.act(conn, "include", [them])
    conn.commit()
    _join(conn, "user33")
    assert "kept out" not in _text(f"/settings/account/not-me/{_handle(conn, 'user33')[0]}").lower()
    assert not _one(conn, "SELECT excluded FROM persons WHERE id = %s", _back(conn, "user33")["person"])


def test_a_second_click_says_what_is_so_and_no_address_has_their_name(conn, load, monkeypatch):  # noqa: F811
    from urllib.parse import unquote_plus

    from tealeaves import chats
    monkeypatch.setattr(chats, "PAGE_WAITS_S", 1)
    load(YOURS)
    load(THEIRS)
    _join(conn, "user33")
    handle = _handle(conn, "user33")[0]
    url = f"/settings/account/not-me/{handle}"
    assert "This can take a few minutes." in _text(url)
    shown = not_me.preview(conn, cfg.Config.load(conn), handle)["shown"]
    chats.hold_people(conn, alone=True)  # the first click is at work
    to = _web().post(url, data={"shown": shown}, follow_redirects=False).headers["location"]
    conn.commit()
    assert unquote_plus(to) == f"{url}?error=tealeaves is busy with an import or another change. Look again in a few minutes."
    to = _web().post(url, data={"shown": shown}, follow_redirects=False).headers["location"]
    assert "someone else again" in unquote_plus(to) and not re.search("robin|vale", to, re.IGNORECASE)


def test_the_page_shows_the_same_however_the_database_reads_it(conn, load):  # noqa: F811
    """What you confirmed on is compared with what goes now, and the database gives groups in any order."""
    load(_full(SAM, *(_chat(x, [SAM, ROBIN], "private_group", f"Club {x}") for x in range(500, 512))))
    load(THEIRS)
    _join(conn, "user33")
    handle, c, shown = _handle(conn, "user33")[0], cfg.Config.load(conn), set()
    for off in ("enable_sort", "enable_hashagg"):
        conn.execute(f"SET LOCAL {off} = off")
        shown.add(not_me.preview(conn, c, handle)["shown"])
        conn.execute(f"SET LOCAL {off} = on")
    assert len(shown) == 1 and len(not_me.preview(conn, c, handle)["elsewhere"]) == 12


def _index(conn):
    """Your messages in both indexes, as the worker leaves them: the vectors are made up, and each is another one."""
    for (chat,) in conn.execute("SELECT id FROM chats ORDER BY id").fetchall():
        build_sessions(conn, chat, 3)
    complete(conn)
    made = conn.execute("""INSERT INTO embedding_models (name, revision, current_since, alias) VALUES ('m', 'r', now(), 'local-embed')
                           ON CONFLICT DO NOTHING RETURNING id""").fetchone() or conn.execute("SELECT id FROM embedding_models").fetchone()
    conn.execute("""INSERT INTO passage_vectors (passage_id, embedding_model_id, bits, vector)
                    SELECT id, %s, binary_quantize(v)::bit(1024), v FROM (SELECT id, array_fill(id::real, ARRAY[1024])::halfvec(1024) AS v FROM passages) t
                    ON CONFLICT DO NOTHING""", made)
    conn.commit()
    return {pid: (chat, kept) for pid, chat, kept in conn.execute(
        """SELECT p.id, split_part(ch.platform_chat_id, '@', 1), (p.session_id, p.chat_id, v.vector::text)
           FROM passages p JOIN chats ch ON ch.id = p.chat_id JOIN passage_vectors v ON v.passage_id = p.id""")}


def _still_read(conn):
    """{passage: its chat} of those that the search model needn't read again."""
    return dict(conn.execute("""SELECT p.id, split_part(ch.platform_chat_id, '@', 1) FROM passages p JOIN chats ch ON ch.id = p.chat_id
                                JOIN passage_vectors v ON v.passage_id = p.id AND v.vector::text = array_fill(p.id::real, ARRAY[1024])::halfvec(1024)::text"""))


def test_what_the_search_model_read_is_kept_where_it_says_the_same(conn, load):  # noqa: F811
    """The chats of their account go out, and all the others keep their passages and vectors (#721)."""
    load(YOURS)
    load(THEIRS)
    _join(conn, "user33")
    before = _index(conn)
    assert {chat for chat, _ in before.values()} == {"22", "33", "44", "11", "700"}
    numbers = dict(conn.execute("SELECT id, chat_id FROM sessions"))
    _back(conn, "user33")
    after = _still_read(conn)
    counts = dict(conn.execute("SELECT split_part(platform_chat_id, '@', 1), bool_and(skipped_reason IS NULL) FROM chats GROUP BY 1"))
    assert counts == {"22": True, "33": True, "44": False, "11": False, "700": True}
    assert after == {pid: chat for pid, (chat, _) in before.items() if counts[chat]}
    # Nothing stays of a chat that stopped counting, and a job that was reading one of the others finds it gone
    gone = "SELECT count(*) FROM {} s JOIN chats ch ON ch.id = s.chat_id WHERE ch.skipped_reason IS NOT NULL"
    assert _one(conn, gone.format("sessions")) == 0 == _one(conn, gone.format("passages"))
    assert _one(conn, "SELECT count(*) FROM passage_sessions") == _one(conn, "SELECT count(*) FROM sessions") == 3
    kept = {s for (s,) in conn.execute("SELECT id FROM sessions")} & set(numbers)
    assert len(kept) == 1 and _one(conn, "SELECT ch.platform_chat_id FROM sessions s JOIN chats ch ON ch.id = s.chat_id WHERE s.id = ANY(%s)", list(kept)).startswith("22")
    # The next grouping has nothing to change, and the index is as one that is made anew
    assert all(build_sessions(conn, chat, 3).items() >= {"created": 0, "changed": 0, "removed": 0}.items()
               for (chat,) in conn.execute("SELECT id FROM chats WHERE skipped_reason IS NULL").fetchall())
    assert _still_read(conn) == after
    as_from_nothing(conn)


def test_a_passage_with_someone_who_is_kept_out_again_goes(conn, load):  # noqa: F811
    from tealeaves import people_actions
    load(_full(SAM, _chat(KAI, [SAM, KAI]), _group(*[KAI, SAM] * 15, ROBIN)))
    people_actions.act(conn, "exclude", [_one(conn, "SELECT person_id FROM handles WHERE platform_user_id = 'user33'")])
    conn.commit()
    load(THEIRS)
    _join(conn, "user33")
    before = _index(conn)
    of_group = {pid for pid, (chat, _) in before.items() if chat == "700"}
    _back(conn, "user33")
    after = set(_still_read(conn))
    assert len(of_group) > 2 and len(of_group - after) == 1  # the one with their message
    assert _one(conn, "SELECT count(*) FROM passages WHERE id = ANY(%s)", list(of_group - after)) == 0
    assert _one(conn, "SELECT count(*) FROM passages p JOIN chats ch ON ch.id = p.chat_id WHERE ch.platform_chat_id LIKE '33%%'") == 0
    as_from_nothing(conn)
