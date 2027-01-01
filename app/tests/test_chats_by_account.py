"""Two accounts number their messages with the same contact on their own, so each account's chat stays apart (#668). Invented
names only. Needs DATABASE_URL (see conftest.py).
"""
import asyncio
import difflib
import json
import os
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from cryptography.fernet import Fernet

from tealeaves import chat_accounts, chats, config as cfg, db, own_accounts, people_actions, people_merge, worker
from tealeaves.importers import common, telegram_desktop, telegram_html
from tealeaves.privacy import forget

pytestmark = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")

ME, ROBIN, ARI, WORK, KIM = 11, 33, 44, 55, 66
NAMES = {ME: "Sam Orlo", ROBIN: "Robin Vale", ARI: "Ari Lind", WORK: "Sam at Work", KIM: "Kim Sato"}
CLUB, LARGE = 900, 901
START = datetime(2026, 11, 2, 9, tzinfo=timezone.utc)


def _msgs(who, texts, first=1, day=0, edited=None, unix=True):
    """Messages numbered from first, a minute apart, by turns of the two in who. unix: with their exact time, as exports of
    2022 and later have it."""
    out = []
    for i, text in enumerate(texts):
        at, sender = START + timedelta(days=day, minutes=i, seconds=day * 7), who[i % len(who)]
        m = {"id": first + i, "type": "message", "date": at.strftime("%Y-%m-%dT%H:%M:%S"), "from": NAMES[sender],
             "from_id": f"user{sender}", "text": text}
        if unix:
            m["date_unixtime"] = str(int(at.timestamp()))
        if edited and i in edited:
            m |= {"edited": "2026-12-01T00:00:00", "edited_unixtime": "1796083200"}
        out.append(m)
    return out


def _chat(cid, msgs, kind="personal_chat", name=None):
    return {"name": name or NAMES.get(cid, "Book club"), "type": kind, "id": cid, "messages": msgs}


def _full(account, *chats):
    first, _, last = NAMES[account].partition(" ")
    return {"personal_information": {"user_id": account, "first_name": first, "last_name": last}, "chats": {"list": list(chats)}}


MINE = ["my first", "to me", "my third", "to me again"]
ROBINS = ["from Robin", "to Robin", "Robin's third", "to Robin again", "Robin's fifth"]
WORKS = ["from work", "to work", "work's third"]
mine = _chat(ARI, _msgs((ME, ARI), MINE))
robins = _chat(ARI, _msgs((ROBIN, ARI), ROBINS, day=1))
works = _chat(ARI, _msgs((WORK, ARI), WORKS, day=2))


@pytest.fixture()
def load(conn, tmp_path):
    def load(data, me_setting=ME):
        path = tmp_path / f"{len(list(tmp_path.iterdir()))}.json"
        path.write_text(json.dumps(data))
        c = cfg.Config.load(conn)
        c.data["me"]["telegram_user_id"] = me_setting
        res = telegram_desktop.import_file(conn, path, c)
        conn.commit()
        return res | {"report": _one(conn, "SELECT report FROM imports WHERE id = %s", res["import_id"])}
    return load


def _one(conn, sql, *args):
    row = conn.execute(sql, args).fetchone()
    conn.commit()
    return row and row[0]


def _stored(conn, base=ARI):
    """{(account, why it doesn't count): its texts} of the chats with this Telegram id, and that none is there twice. Without what is
    left of a mixed one with nothing in it, which the job after an import takes away."""
    rows = conn.execute(
        """SELECT coalesce(nullif(replace(h.platform_user_id, 'user', ''), ''), '?'), ch.skipped_reason,
                  array_remove(array_agg(m.body ORDER BY m.platform_message_id::int), NULL)
           FROM chats ch LEFT JOIN handles h ON h.id = ch.account LEFT JOIN messages m ON m.chat_id = ch.id
           WHERE split_part(ch.platform_chat_id, '@', 1) = %s AND ch.deleted_at IS NULL
           GROUP BY ch.id, 1, 2 HAVING count(m.id) > 0 OR NOT (ch.mixed AND ch.account IS NULL AND NOT ch.excluded)""", (str(base),)).fetchall()
    conn.commit()
    out = {(int(a) if a.isdecimal() else a, why): texts for a, why, texts in rows}
    assert len(out) == len(rows)
    return out


def _person(conn, who):
    return _one(conn, "SELECT person_id FROM handles WHERE platform_user_id = %s", f"user{who}")


def _chat_id(conn, account, base=ARI):
    return _one(conn, """SELECT ch.id FROM chats ch JOIN handles h ON h.id = ch.account
                         WHERE h.platform_user_id = %s AND split_part(ch.platform_chat_id, '@', 1) = %s""", f"user{account}", str(base))


def _yes(conn, who):
    handle = own_accounts.handle(conn, f"user{who}")
    q = own_accounts.question(conn, handle)
    res = own_accounts.say_yes(conn, cfg.Config.load(conn), handle, q["shown"])
    conn.commit()
    return res


OTHER, SECOND = chat_accounts.OTHER, chat_accounts.SECOND
BOTH = {(ME, None): MINE, (ROBIN, OTHER): ROBINS}


# ---------------------------------------------------------------- one-to-one chats

@pytest.mark.parametrize("robins_way", ["account", "all chats", "one chat"])
@pytest.mark.parametrize("order", ["mine first", "Robin's first"])
def test_someone_elses_chat_with_your_contact_stays_apart_whichever_comes_first(conn, load, order, robins_way):
    theirs = {"account": _full(ROBIN, robins), "all chats": {"chats": {"list": [robins]}}, "one chat": robins}[robins_way]
    both = [_full(ME, mine), theirs]
    for data in both if order == "mine first" else both[::-1]:
        load(data)
    assert _stored(conn) == BOTH
    for data in both:  # again: nothing more
        assert load(data | {"again": 1})["messages_new"] == 0
    assert _stored(conn) == BOTH
    counterparts = _one(conn, "SELECT array_agg(DISTINCT counterpart_person_id) FROM chats")
    assert counterparts == [_person(conn, ARI)]  # it is still a chat with Ari, for whatever protects Ari


def test_deleting_someone_elses_leaves_yours_as_it_was(conn, load):
    load(_full(ME, mine))
    before = conn.execute("SELECT * FROM messages ORDER BY id").fetchall()
    load(_full(ROBIN, robins))
    robin = own_accounts.handle(conn, f"user{ROBIN}")
    chats.delete(conn, _chat_id(conn, ROBIN))
    conn.commit()
    assert conn.execute("SELECT * FROM messages ORDER BY id").fetchall() == before
    assert _one(conn, "SELECT count(*) FROM handles WHERE id = %s", robin) == 0
    assert _one(conn, "SELECT count(*) FROM chats WHERE account = %s", robin) == 0
    # Kept out: Robin's isn't stored again, though nothing says any more that it was Robin's. Yours goes on
    assert load(_full(ROBIN, robins) | {"again": 1})["report"]["skipped"] == {"deleted": 1}
    assert load(_full(ME, _chat(ARI, _msgs((ME, ARI), [*MINE, "my fifth"]))))["messages_new"] == 1


def test_a_deleted_chat_of_someone_else_can_be_let_in_again(conn, load, client):
    load(_full(ME, mine))
    load(_full(ROBIN, robins))
    chats.delete(conn, cid := _chat_id(conn, ROBIN))
    conn.commit()
    client.post(f"/chats/{cid}/include-again")
    assert load(_full(ROBIN, robins) | {"again": 1})["messages_new"] == len(ROBINS)
    assert _stored(conn) == BOTH


def test_deleting_yours_keeps_only_yours_out(conn, load):
    load(_full(ME, mine))
    chats.delete(conn, _chat_id(conn, ME))
    conn.commit()
    assert load(_full(ME, mine) | {"again": 1})["report"]["skipped"] == {"deleted": 1}
    load(_full(ROBIN, robins))
    assert _stored(conn) == {(ROBIN, OTHER): ROBINS}


def test_two_accounts_of_yours_make_one_history(conn, load):
    load(_full(ME, mine))
    load(_full(WORK, works))
    assert _stored(conn) == {(ME, None): MINE, (WORK, OTHER): WORKS}
    _yes(conn, WORK)
    assert _stored(conn) == {(ME, None): MINE, (WORK, None): WORKS}
    ari = _person(conn, ARI)
    assert _one(conn, "SELECT count(*) FROM chats WHERE counterpart_person_id = %s", ari) == 2
    job = _one(conn, "SELECT scope->'chat_ids' FROM jobs WHERE type = 'post_import' AND scope->>'reason' = 'own_handle'")
    assert _chat_id(conn, WORK) in job  # its conversations are read from now on
    assert load(_full(WORK, works) | {"again": 1})["messages_new"] == 0
    assert _stored(conn) == {(ME, None): MINE, (WORK, None): WORKS}


def test_an_edit_reaches_its_own_chat_and_no_other(conn, load):
    load(_full(ME, mine))
    load(_full(ROBIN, robins))
    edited = _msgs((ROBIN, ARI), ["Robin's new words", *ROBINS[1:]], day=1, edited=[0])
    assert load(_full(ROBIN, _chat(ARI, edited)))["messages_updated"] == 1
    assert _stored(conn) == {(ME, None): MINE, (ROBIN, OTHER): ["Robin's new words", *ROBINS[1:]]}
    edited = _msgs((ME, ARI), [*MINE[:3], "to me, corrected"], edited=[3])
    assert load(_full(ME, _chat(ARI, edited)))["messages_updated"] == 1
    assert _stored(conn)[(ME, None)] == [*MINE[:3], "to me, corrected"]


def test_an_edit_never_changes_a_message_sent_at_another_moment(conn, load):
    """Also where a chat was taken for another: only the contact wrote, and the numbers don't meet. Yours then
    gets its own message, and the other one moves out, and goes on to count."""
    load(_full(ME, mine))
    load(_chat(ARI, _msgs((ARI,), ["only Ari"], first=50, day=3)))
    assert _stored(conn) == {(ME, None): [*MINE, "only Ari"]}
    load(_full(ME, _chat(ARI, [*mine["messages"], *_msgs((ARI,), ["something else"], first=50, day=4, edited=[0])])))
    assert _stored(conn) == {("?", None): ["only Ari"], (ME, None): [*MINE, "something else"]}


# ---------------------------------------------------------------- an export that doesn't say whose it is

def test_the_moments_decide_where_only_the_contact_wrote(conn, load):
    load(_full(ME, mine))
    load(_full(ROBIN, robins))
    aris = [m for m in robins["messages"] if m["from_id"] == f"user{ARI}"]
    more = _msgs((ARI,), ["and one more"], first=9, day=2)
    assert load(_chat(ARI, aris + more))["report"]["someone_elses"] == 1
    assert _stored(conn) == {(ME, None): MINE, (ROBIN, OTHER): [*ROBINS, "and one more"]}
    of_mine = [m for m in mine["messages"] if m["from_id"] == f"user{ARI}"]
    res = load(_chat(ARI, of_mine + _msgs((ARI,), ["mine too"], first=7, day=3)))
    assert (res["messages_new"], res["report"]["someone_elses"], res["report"]["unsure"]) == (1, 0, 0)
    # Moments that agree with nobody's are another account's, also where some of them do
    stranger = [of_mine[0], *_msgs((ARI,), ["to Kim"], first=4, day=5)]
    load(_chat(ARI, stranger))
    assert _stored(conn) == {(ME, None): [*MINE, "mine too"], (ROBIN, OTHER): [*ROBINS, "and one more"], ("?", OTHER): ["to me", "to Kim"]}


def test_with_no_number_in_common_it_goes_into_the_known_chat_and_the_page_says_so(conn, load, client):
    load(_full(ME, mine))
    res = load(_chat(ARI, _msgs((ARI,), ["later words"], first=70, day=9)))
    assert _stored(conn) == {(ME, None): [*MINE, "later words"]} and res["report"]["unsure"] == 1
    page = " ".join(client.get(f"/import/history/{res['import_id']}").text.split())
    assert "Nothing says whose 1 of them is, so it joined the chat here." in page


# ---------------------------------------------------------------- chats from before

def _as_before(conn):
    """As an update leaves them: no chat has its account, and each id is Telegram's."""
    conn.execute("UPDATE chats SET account = NULL, mixed = true")
    conn.commit()


@pytest.fixture()
def before_accounts(conn, monkeypatch):
    """Store as tealeaves did before: by Telegram's id alone, whose number comes first."""
    def run(step):
        def place(conn, platform, chat_id, *_a, **_k):
            row = conn.execute("SELECT id, skipped_reason FROM chats WHERE platform = %s AND platform_chat_id = %s", (platform, chat_id)).fetchone()
            return chat_accounts.Place(row and row[0], chat_id, row and row[1])
        with monkeypatch.context() as m:
            m.setattr(common.chat_accounts, "place", place)
            m.setattr(common.chat_accounts, "take_out", lambda *a: ([], set()))
            m.setattr(common.chat_accounts, "move_out", lambda *a: [])
            m.setattr(common.chat_accounts, "same_times", lambda conn, cid, sent: [p.shift for p in chat_accounts._pairs(conn, cid, sent)])
            step()
        conn.execute("UPDATE chats SET account = NULL, skipped_reason = NULL, shared_numbers = false, mixed = true")
        conn.commit()
    return run


def test_your_export_goes_on_in_a_chat_from_before(conn, load):
    load(_full(ME, mine))
    _as_before(conn)
    assert load(_full(ME, _chat(ARI, _msgs((ME, ARI), [*MINE, "my fifth"]))))["messages_new"] == 1
    assert _stored(conn) == {(ME, None): [*MINE, "my fifth"]}


def test_someone_elses_doesnt_go_into_a_chat_from_before(conn, load):
    load(_full(ME, mine))
    _as_before(conn)
    load(_full(ROBIN, robins))
    assert _stored(conn) == {("?", None): MINE, (ROBIN, OTHER): ROBINS}
    # None in common either: only yours goes on there
    load(_full(KIM, _chat(ARI, _msgs((KIM, ARI), ["from Kim"], first=80, day=6))))
    assert _stored(conn) == {("?", None): MINE, (ROBIN, OTHER): ROBINS, (KIM, OTHER): ["from Kim"]}


def test_someone_elses_chat_from_before_is_known_again(conn, load):
    """It was counted as a chat of yours until now."""
    load(robins, me_setting=None)
    conn.execute("DELETE FROM handles WHERE platform_user_id = %s", (f"user{ROBIN}",))
    conn.execute("UPDATE messages SET is_me = false, sender_person_id = NULL WHERE is_me")
    _as_before(conn)
    load(_full(ME))
    assert load(_full(ROBIN, robins) | {"again": 1})["messages_new"] == 0
    assert _stored(conn) == {(ROBIN, OTHER): ROBINS}
    load(_full(ME, mine))
    assert _stored(conn) == BOTH


def test_a_chat_that_two_accounts_were_mixed_in_is_left_and_yours_counts_once(conn, load):
    load(_full(ME, mine, _club(ME, 10)))
    cid, robin = _chat_id(conn, ME), _person(conn, ROBIN)
    conn.execute("DELETE FROM messages WHERE platform_message_id = '3'")
    conn.execute("""INSERT INTO messages (chat_id, platform_message_id, sender_person_id, sent_at, body)
                    SELECT %s, n, %s, %s, 'Robin in the middle' FROM unnest('{3,40}'::text[]) n""",
                 (cid, robin, START + timedelta(days=1, seconds=7)))
    _as_before(conn)
    load(_full(ME, mine) | {"again": 1})
    assert _stored(conn) == {("?", None): ["Robin in the middle"] * 2, (ME, None): MINE}  # nothing is lost, and nothing counts twice


@pytest.mark.parametrize("by", ["an export", "a pull after you cleared the chat"])
def test_what_only_the_mixed_chat_from_before_has_goes_on_to_count(conn, load, pull, by):
    """Yours up to 40, and Robin's from 41 on. Your next export starts at 38, and has all of its messages in a chat of its own. What
    it doesn't have goes on to count in the one from before."""
    texts = [f"mine {i}" for i in range(1, 61)]
    yours, robins_later = _msgs((ME, ARI), texts), _msgs((ROBIN, ARI), [f"Robin's {i}" for i in range(41, 46)], first=41, day=1)
    load(_full(ME, _chat(ARI, [*yours[:40], *robins_later])))
    _as_before(conn)
    load(_full(ME, _chat(ARI, yours[37:]))) if by == "an export" else pull(ME, {ARI: yours[37:]})
    counts = [t for (_, why), ts in _stored(conn).items() if why is None for t in ts]
    assert sorted(t for t in counts if t.startswith("mine")) == sorted(texts) and _stored(conn)[(ME, None)] == texts[37:]
    load(_full(ME, _chat(ARI, yours)))
    assert _stored(conn) == {(ME, None): texts, ("?", None): [m["text"] for m in robins_later]}


def test_an_old_export_and_the_pulls_after_it_are_one_chat_of_yours(conn, load, pull):
    """The export has the times of a place eight hours away, what was pulled later the right ones. A newer export has only these."""
    texts = [f"mine {i}" for i in range(12)]
    yours = _msgs((ME, ARI), texts)
    for m in yours[:6]:
        m["date"] = (datetime.fromisoformat(m["date"]) + timedelta(hours=8)).isoformat()
    load(_full(ME, _chat(ARI, [{k: v for k, v in m.items() if k != "date_unixtime"} for m in yours[:6]])))
    pull(ME, {ARI: yours})
    _as_before(conn)
    load(_full(ME, _chat(ARI, yours)))
    assert _stored(conn) == {(ME, None): texts}


def test_an_old_export_from_where_the_clocks_change_on_other_days_is_the_same_chat(conn, load):
    """Three differences: one for winter, one for summer, and one for the weeks in which only one of the two places has changed."""
    texts = [f"mine {i}" for i in range(12)]
    yours = _msgs((ME, ARI), texts)
    old = [{k: v for k, v in m.items() if k != "date_unixtime"} | {"date": (datetime.fromisoformat(m["date"]) + timedelta(hours=5 + i // 4)).isoformat()}
           for i, m in enumerate(yours)]
    load(_full(ME, _chat(ARI, old)))
    _as_before(conn)
    load(_full(ME, _chat(ARI, yours)))
    assert _stored(conn) == {(ME, None): texts}


def test_a_second_account_of_yours_doesnt_take_the_first_ones_chat_from_before(conn, load):
    """All its numbers are higher and later than the first one's, and it is here first after the update."""
    load(_full(ME, mine))
    _as_before(conn)
    load(_full(WORK, _chat(KIM, _msgs((WORK, KIM), ["hi Kim"]))))
    _yes(conn, WORK)
    load(_full(WORK, _chat(ARI, _msgs((WORK, ARI), WORKS, first=100, day=9))))
    load(_full(ME, _chat(ARI, _msgs((ME, ARI), [*MINE, "my fifth"]))))
    assert _stored(conn) == {(ME, None): [*MINE, "my fifth"], (WORK, None): WORKS}


def test_an_old_export_with_the_times_of_another_place_is_the_same_chat(conn, load):
    """Local times without their zone, a summer apart."""
    old = _msgs((ME, ARI), MINE, unix=False)
    old[0]["date"] = "2026-07-01T09:00:00"
    exact = [dict(m, date_unixtime=str(int(datetime.fromisoformat(m["date"]).replace(tzinfo=timezone.utc).timestamp())
                                       - (2 if i == 0 else 1) * 3600)) for i, m in enumerate(old)]
    load(_full(ME, _chat(ARI, exact)))
    _as_before(conn)
    more = _msgs((ME, ARI), [*MINE[:3], "to me, corrected"], unix=False, edited=[3])
    more[0]["date"] = "2026-07-01T09:00:00"
    del more[3]["edited_unixtime"]
    load(_full(ME, _chat(ARI, more)))
    assert _stored(conn) == {(ME, None): [*MINE[:3], "to me, corrected"]}


# ---------------------------------------------------------------- groups

def _club(whose, first, kind="private_group", words=("one", "two", "three")):
    return _chat(CLUB, _msgs((ME, ROBIN, WORK), words, first=first), kind)


@pytest.mark.parametrize("order", ["mine first", "Robin's first"])
def test_someone_elses_copy_of_a_small_group_never_stops_yours(conn, load, order):
    load(_full(ME))
    both = [_full(ME, _club(ME, 10)), _full(ROBIN, _club(ROBIN, 11, words=("one", "two", "three", "after I left")))]
    for data in both if order == "mine first" else both[::-1]:
        load(data)
    assert _stored(conn, CLUB) == {(ME, None): ["one", "two", "three"], (ROBIN, OTHER): ["one", "two", "three", "after I left"]}
    chats.delete(conn, _chat_id(conn, ROBIN, CLUB))
    conn.commit()
    assert load(both[0] | {"again": 1})["messages_new"] == 0
    assert _stored(conn, CLUB) == {(ME, None): ["one", "two", "three"]}


def test_your_own_copy_of_a_small_group_takes_the_place_of_one_from_before(conn, load):
    load(_club(ROBIN, 11), me_setting=ME)  # one chat's export: nothing says whose
    assert _stored(conn, CLUB) == {("?", None): ["one", "two", "three"]}
    load(_full(ME, _club(ME, 10)))
    assert _stored(conn, CLUB) == {(ME, None): ["one", "two", "three"]}


def test_your_group_from_before_and_your_second_accounts_copy_count_once(conn, load, pull):
    load(_full(ME, mine, _club(ME, 10)))
    _as_before(conn)
    load(_full(WORK, _club(WORK, 500)))
    _yes(conn, WORK)
    pull(ME, {ARI: mine["messages"]})
    counting = [t for (_, why), ts in _stored(conn, CLUB).items() if why is None for t in ts]
    assert counting == ["one", "two", "three"]
    assert _stored(conn, CLUB) == {(WORK, None): ["one", "two", "three"]}


@pytest.mark.parametrize("how", ["an export", "a pull", "a yes"])
def test_a_large_group_of_someone_else_counts_once_you_have_it_too(conn, load, pull, how):
    """It has one numbering for everyone, so it is one chat, which is theirs only as long as nobody else brought it."""
    group = _chat(LARGE, _msgs((KIM, WORK), ["one", "two", "three"]), "private_supergroup")
    load(_full(ME, mine))
    load(_full(WORK, group))
    assert _stored(conn, LARGE) == {(WORK, OTHER): ["one", "two", "three"]}
    assert _one(conn, "SELECT platform_chat_id FROM chats WHERE skipped_reason = %s", OTHER) == str(LARGE)
    if how == "a yes":
        _yes(conn, WORK)
    elif how == "a pull":
        pull(ME, {LARGE: group["messages"]})
    else:
        load(_full(ME, group))
    assert _stored(conn, LARGE) == {(WORK if how == "a yes" else ME, None): ["one", "two", "three"]}


def test_a_deleted_large_group_of_someone_else_doesnt_keep_yours_out(conn, load):
    group = _chat(LARGE, _msgs((KIM, WORK), ["one", "two", "three"]), "private_supergroup")
    load(_full(ME, mine))
    load(_full(WORK, group))
    chats.delete(conn, _chat_id(conn, WORK, LARGE))
    conn.commit()
    load(_full(ME, group))
    assert _stored(conn, LARGE) == {(ME, None): ["one", "two", "three"]}


def test_a_second_account_of_yours_adds_no_second_copy_and_the_page_says_why(conn, load, client):
    load(_full(ME, _club(ME, 10)))
    load(_full(WORK, works))
    _yes(conn, WORK)
    res = load(_full(WORK, _club(WORK, 12)))
    assert res["messages_new"] == 0 and res["report"]["skipped"] == {"second_copy": 1}
    page = " ".join(client.get(f"/import/history/{res['import_id']}").text.split())
    assert "1 group that is here from another account of yours" in page and "a second copy would count them twice" in page
    # Deleted for good, the other copy may come in. Kept out, neither may
    chats.delete(conn, _chat_id(conn, ME, CLUB), keep_out=False)
    conn.commit()
    assert load(_full(WORK, _club(WORK, 12)) | {"again": 1})["messages_new"] == 3
    chats.delete(conn, _chat_id(conn, WORK, CLUB))
    conn.commit()
    assert load(_full(ME, _club(ME, 10)) | {"again": 2})["report"]["skipped"] == {"deleted": 1}


def test_a_copy_that_was_here_before_your_yes_counts_only_without_the_other(conn, load):
    load(_full(ME, _club(ME, 10)))
    load(_full(WORK, _club(WORK, 12)))
    _yes(conn, WORK)
    club = ["one", "two", "three"]
    assert _stored(conn, CLUB) == {(ME, None): club, (WORK, SECOND): club}
    chats.keep_out(conn, work := _chat_id(conn, WORK, CLUB))
    chats.let_in(conn, work)
    conn.commit()
    assert _stored(conn, CLUB) == {(ME, None): club, (WORK, SECOND): club}
    chats.delete(conn, _chat_id(conn, ME, CLUB), keep_out=False)
    conn.commit()
    assert _stored(conn, CLUB) == {(WORK, None): club}


def test_a_large_group_stays_one_chat(conn, load):
    load(_full(ME, _club(ME, 10, "private_supergroup")))
    load(_full(ROBIN, _club(ROBIN, 10, "private_supergroup", words=("one", "two", "three", "four"))))
    assert _stored(conn, CLUB) == {(ME, None): ["one", "two", "three", "four"]}


# ---------------------------------------------------------------- HTML exports, which have names in place of ids

def _html(root, title, msgs):
    folder = root / "chats" / f"chat_{len(list((root / 'chats').glob('*'))) + 1:03d}" if (root / "chats").exists() else root / "chats" / "chat_001"
    folder.mkdir(parents=True)
    body = "".join(f"""<div class="message default clearfix" id="message{m['id']}"><div class="body">
      <div class="pull_right date details" title="{datetime.fromtimestamp(int(m['date_unixtime']), timezone.utc):%d.%m.%Y %H:%M:%S} UTC+00:00">x</div>
      <div class="from_name">{m['from']}</div><div class="text">{m['text']}</div></div></div>""" for m in msgs)
    (folder / "messages.html").write_text(f"""<html><body><div class="page_header"><div class="content"><div class="text bold">{title}</div>
      </div></div><div class="history">{body}</div></body></html>""")


@pytest.fixture()
def load_html(conn, tmp_path):
    def load(*chats, names=("Sam Orlo",)):
        root = tmp_path / f"html{len(list(tmp_path.iterdir()))}"
        for ch in chats:
            _html(root, ch["name"], ch["messages"])
        c = cfg.Config.load(conn)
        c.data["me"]["names"] = list(names)
        res = telegram_html.import_dir(conn, root, c)
        conn.commit()
        return res | {"report": _one(conn, "SELECT report FROM imports WHERE id = %s", res["import_id"])}
    return load


@pytest.mark.parametrize("order", ["mine first", "Robin's first"])
def test_html_chats_stay_apart_too(conn, load_html, order):
    load_html(_chat(KIM, _msgs((ME, KIM), ["hi Kim", "hi Sam"])))  # so that tealeaves knows you
    for ch in [mine, robins] if order == "mine first" else [robins, mine]:
        load_html(ch)
    base = telegram_html.title_hash("Ari Lind")
    assert {k[1]: v for k, v in _stored(conn, base).items()} == {None: MINE, OTHER: ROBINS}
    assert load_html(robins, _chat(KIM, _msgs((ROBIN, KIM), ["hi Kim", "hi Robin"], day=3)))["messages_new"] == 2


def test_your_html_export_stays_yours_where_a_line_has_no_time(conn, tmp_path):
    """Service lines have none there, and get that of the message before them, which can be another one after a delete."""
    yours = _msgs((ME, ARI), [*MINE, "pinned", "my last"])
    gone = [m for m in yours if m["id"] != 4]
    for n, msgs in enumerate((yours, gone)):
        _html(tmp_path / str(n), "Ari Lind", msgs)
        page = tmp_path / str(n) / "chats" / "chat_001" / "messages.html"
        text = page.read_text()
        a = text.index('<div class="message default clearfix" id="message5">')
        b = text.index('<div class="message default clearfix" id="message6">')
        page.write_text(text[:a] + '<div class="message service" id="message5"><div class="body details">pinned</div></div>' + text[b:])
        c = cfg.Config.load(conn)
        c.data["me"]["names"] = ["Sam Orlo"]
        assert telegram_html.import_dir(conn, tmp_path / str(n), c)["status"] == "done"
        conn.commit()
        if not n:
            _as_before(conn)
    assert list(_stored(conn, telegram_html.title_hash("Ari Lind")).items()) == [(("name:Sam Orlo", None), [*MINE, "pinned", "my last"])]


def test_your_html_export_goes_on_after_you_changed_your_name(conn, load_html):
    load_html(mine)
    renamed = [dict(m, **({"from": "Sam O."} if m["from"] == "Sam Orlo" else {})) for m in _msgs((ME, ARI), [*MINE, "my fifth"])]
    load_html(_chat(ARI, renamed), names=("Sam Orlo", "Sam O."))
    load_html(_chat(ARI, renamed[:0] + [dict(m, **{"from": "Sam O."}) if m["from"] == "Sam Orlo" else m
                                        for m in _msgs((ME, ARI), ["later", "yes"], first=30, day=8)]), names=("Sam Orlo", "Sam O."))
    assert list(_stored(conn, telegram_html.title_hash("Ari Lind")).values()) == [[*MINE, "my fifth", "later", "yes"]]


# ---------------------------------------------------------------- pulls

@pytest.fixture()
def pull(conn, monkeypatch):
    """Pull as an account whose chats these are: {contact or group: its messages as an export has them}. Returns the
    numbers of messages it looked up, and from where it read each chat."""
    import telethon
    from telethon.tl.types import Channel, Chat, User

    from tealeaves.importers import telegram_api

    monkeypatch.setattr(cfg, "read_secret", lambda name, required=True: "1")
    monkeypatch.setattr(telegram_api, "load_session", lambda conn=None: "")

    def message(m):
        return SimpleNamespace(id=m["id"], date=datetime.fromtimestamp(int(m["date_unixtime"]), timezone.utc),
                               sender_id=int(m["from_id"].removeprefix("user")), message=m["text"], media=None,
                               edit_date=datetime.fromtimestamp(int(m["edited_unixtime"]), timezone.utc) if "edited_unixtime" in m else None,
                               reply_to=None, fwd_from=None, sender=None)

    def run(account, chats):
        looked, read = [], {}

        class Client:
            def __init__(self, *args, **kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *exc):
                return False

            async def is_user_authorized(self):
                return True

            async def get_me(self):
                return SimpleNamespace(id=account, first_name=NAMES[account], last_name=None)

            async def iter_dialogs(self):
                for cid in chats:
                    yield SimpleNamespace(date=START, entity=User(id=cid, first_name=NAMES[cid], is_self=False, bot=False) if cid in NAMES
                                          else Channel(id=cid, title="Large club", photo=None, date=None, megagroup=True, participants_count=9) if cid == LARGE
                                          else Chat(id=cid, title="Book club", photo=None, participants_count=3, date=None, version=1))

            async def get_messages(self, entity, ids=None, limit=None, reverse=False):
                if ids is None:
                    return [message(m) for m in chats[entity.id][:limit]]
                looked.extend(ids)
                by_id = {m["id"]: message(m) for m in chats[entity.id]}
                return [by_id.get(i) for i in ids]

            async def iter_messages(self, entity, min_id=0, **kwargs):
                read[entity.id] = min_id
                for m in chats[entity.id]:
                    if m["id"] > min_id:
                        yield message(m)

        monkeypatch.setattr(telethon, "TelegramClient", Client)
        cfg.set_ui_setting(conn, "import.platforms.telegram.selection", "all_except")
        conn.commit()
        res = asyncio.run(telegram_api.pull(conn, cfg.Config.load(conn)))
        assert res["status"] == "done"
        return looked, read, _one(conn, "SELECT report FROM imports WHERE id = %s", res["import_id"])
    return run


@pytest.mark.parametrize("order", ["pull first", "Robin's first"])
def test_a_pull_and_someone_elses_export_stay_apart(conn, load, pull, order):
    if order == "Robin's first":
        load(_full(ME))
        load(_full(ROBIN, robins))
    pull(ME, {ARI: mine["messages"]})
    if order == "pull first":
        load(_full(ROBIN, robins))
    assert _stored(conn) == BOTH
    more = _msgs((ME, ARI), [*MINE, "my fifth"])
    looked, read, _ = pull(ME, {ARI: more})
    assert (looked, read) == ([], {ARI: 4}) and _stored(conn) == {(ME, None): [*MINE, "my fifth"], (ROBIN, OTHER): ROBINS}


def test_a_pull_goes_on_in_your_chat_from_before(conn, load, pull):
    load(_full(ME, mine))
    _as_before(conn)
    looked, read, _ = pull(ME, {ARI: _msgs((ME, ARI), [*MINE, "my fifth"])})
    assert (looked, read) == ([1, 2, 3, 4], {ARI: 4}) and _stored(conn) == {(ME, None): [*MINE, "my fifth"]}
    assert pull(ME, {ARI: mine["messages"]})[0] == []  # it looks once


def test_a_pull_fetches_all_of_yours_where_the_chat_from_before_is_another_accounts(conn, load, pull):
    load(_full(ME))
    load(_chat(ARI, [m for m in robins["messages"] if m["from_id"] == f"user{ARI}"]))  # nothing said whose it was
    assert _stored(conn) == {("?", None): ["to Robin", "to Robin again"]}
    long = _msgs((ME, ARI), [f"mine {i}" for i in range(250)])  # more than a page, and the first has none of its numbers
    looked, read, _ = pull(ME, {ARI: [m for m in long if m["id"] != 2]})
    assert looked == [2, 4] and read == {ARI: 0}
    assert _stored(conn) == {("?", None): ["to Robin", "to Robin again"], (ME, None): [m["text"] for m in long if m["id"] != 2]}


def test_a_pull_of_another_account_of_yours(conn, load, pull):
    load(_full(ME, mine, _club(ME, 10)))
    _, read, rep = pull(WORK, {ARI: works["messages"], CLUB: _club(WORK, 12)["messages"]})
    assert _stored(conn) == {(ME, None): MINE, (WORK, None): WORKS}
    assert read == {ARI: 0} and rep["skipped"] == {"second_copy": 1}
    # What you keep out or delete holds for the account it is of; a small group is one group for both
    chats.keep_out(conn, _chat_id(conn, ME))
    chats.delete(conn, _chat_id(conn, ME, CLUB))
    conn.commit()
    _, read, rep = pull(WORK, {ARI: _msgs((WORK, ARI), [*WORKS, "one more"], day=2), CLUB: _club(WORK, 12)["messages"]})
    assert read == {ARI: 3} and rep["not_pulled"] == {"deleted": 1}


def test_a_pull_goes_on_in_a_large_group(conn, pull):
    large = _msgs((ME, ROBIN, KIM), ["one", "two", "three"])
    assert pull(ME, {LARGE: large})[1] == {LARGE: 0}
    assert pull(ME, {LARGE: large})[1] == {LARGE: 3}  # not from its first message again, each night
    assert _stored(conn, LARGE) == {(ME, None): ["one", "two", "three"]}


def _strangers(conn, load, first):
    """Robin's messages with Ari in a chat from before, under numbers that yours never had."""
    load(robins | {"messages": _msgs((ROBIN, ARI), ROBINS, first=first, day=1)}, me_setting=None)
    conn.execute("UPDATE messages SET is_me = false, sender_person_id = NULL WHERE is_me")
    conn.execute("DELETE FROM handles WHERE platform_user_id = %s", (f"user{ROBIN}",))
    _as_before(conn)
    load(_full(ME))


def test_a_pull_misses_nothing_where_the_chat_from_before_has_other_numbers(conn, load, pull):
    _strangers(conn, load, 1000)
    yours = [*mine["messages"], *_msgs((ME, ARI), ["later"], first=5, day=2)]
    looked, read, _ = pull(ME, {ARI: yours})
    assert looked and read == {ARI: 0}
    assert _stored(conn) == {("?", None): ROBINS, (ME, None): [*MINE, "later"]}


def test_an_export_that_covers_the_time_doesnt_go_into_a_chat_with_other_numbers(conn, load):
    _strangers(conn, load, 1000)
    load(_full(ME, _chat(ARI, [*mine["messages"], *_msgs((ME, ARI), ["later"], first=5, day=2)])))
    assert _stored(conn) == {("?", None): ROBINS, (ME, None): [*MINE, "later"]}


def test_a_pull_leaves_a_chat_from_before_that_it_cant_compare(conn, load, pull, client):
    """You cleared it in Telegram, so nothing says whose the messages are that are here. They count, and the import's page says so."""
    load(_full(ME, mine))
    _as_before(conn)
    looked, read, report = pull(ME, {ARI: _msgs((ME, ARI), ["a new start"], first=90, day=8)})
    page = " ".join(client.get(f"/import/history/{_one(conn, 'SELECT max(id) FROM imports')}").text.split())
    assert report["beside"] == 1 and "1 of them has other messages here too. Both chats count." in page
    assert looked == [1, 2, 3, 4] and read == {ARI: 0} and _stored(conn) == {("?", None): MINE, (ME, None): ["a new start"]}
    looked, read, _ = pull(ME, {ARI: _msgs((ME, ARI), ["a new start"], first=90, day=8)})
    assert looked == [] and read == {ARI: 90}  # it goes on where the first one ended


# ---------------------------------------------------------------- what a chat counts as stays right

def test_an_account_doesnt_start_to_count_when_the_size_of_groups_changes(conn, load):
    load(_full(ME))
    load(_full(ROBIN, club := _club(ROBIN, 11)))
    for limit, why in ((2, "group_size>2"), (50, OTHER)):
        cfg.set_ui_setting(conn, "filters.group_size_limit", limit)
        conn.commit()
        load(_full(ROBIN, club) | {"again": limit})
        assert _one(conn, "SELECT skipped_reason FROM chats") == why


def test_your_html_copy_of_a_large_group_counts_also_after_someone_elses(conn, load_html):
    hello = _chat(KIM, _msgs((ME, KIM), ["hi Kim", "hi Sam"]))
    load_html(hello)
    large = ["one", "two", "three", "four", "five"]
    load_html(_chat(LARGE, _msgs((ME, ROBIN, WORK), large[:3]), name="Large club"),
              _chat(ARI, _msgs((ROBIN, ARI), ROBINS, day=1)))
    base = telegram_html.title_hash("Large club")
    assert list(_stored(conn, base)) == [("name:Robin Vale", OTHER)]
    load_html(_chat(LARGE, _msgs((ME, ROBIN, WORK), large), name="Large club"), hello)
    assert _stored(conn, base) == {("name:Sam Orlo", None): large}


def test_what_no_longer_counts_is_counted_again(conn, load):
    """A chat from before turns out to be Robin's: nothing new came in, but the figures and what was read of it have to change."""
    _strangers(conn, load, 1)
    conn.execute("DELETE FROM jobs")
    conn.commit()
    assert load(_full(ROBIN, robins) | {"again": 1})["messages_new"] == 0
    assert _stored(conn) == {(ROBIN, OTHER): ROBINS}
    types = {t for (t,) in conn.execute("SELECT type FROM jobs")}
    conn.commit()
    assert {"rollups", "classify", "topics", "person_labels", "self_profile"} <= types


def test_a_copy_that_counts_after_a_delete_is_read(conn, load):
    load(_full(ME, _club(ME, 10)))
    load(_full(WORK, _club(WORK, 12)))
    _yes(conn, WORK)
    _work(conn)
    conn.execute("DELETE FROM jobs")
    chats.delete(conn, _chat_id(conn, ME, CLUB), keep_out=False)
    conn.commit()
    assert {t for (t,) in conn.execute("SELECT type FROM jobs")} >= {"rollups", "classify", "index_passages"}


def test_someone_elses_chat_with_you_doesnt_count_twice_and_goes_with_them(conn, load):
    load(_full(ME, _chat(ROBIN, _msgs((ME, ROBIN), ["hi Robin", "hi Sam"]))))
    load(_full(ROBIN, _chat(ME, _msgs((ME, ROBIN), ["hi Robin", "hi Sam"], first=70))))
    assert _stored(conn, ME) == {(ROBIN, OTHER): ["hi Robin", "hi Sam"]}
    forget.forget(conn, _person(conn, ROBIN))
    conn.commit()
    assert _one(conn, "SELECT count(*) FROM messages") == 0


@pytest.mark.parametrize("first", ["it alone too", "your whole export"])
def test_an_export_of_a_group_alone_adds_what_isnt_here_yet(conn, load, first):
    """Nothing says whose it is, and both have the same messages."""
    def counts():
        return sorted(r[0] for r in conn.execute("SELECT m.body FROM messages m JOIN chats ch ON ch.id = m.chat_id WHERE ch.kind = 'group' AND ch.skipped_reason IS NULL"))
    load(_club(ME, 10) if first == "it alone too" else _full(ME, mine, _club(ME, 10)))
    for _ in range(2):
        load(_club(ROBIN, 500, words=("one", "two", "three", "four")) | {"n": _})
        assert counts() == ["four", "one", "three", "two"]
    load(_full(ROBIN, _club(ROBIN, 500)))
    assert counts() == ["four", "one", "three", "two"]
    load(_full(ME, _club(ME, 10, words=("one", "two", "three", "four"))))
    assert _stored(conn, CLUB) == {(ME, None): ["one", "two", "three", "four"], (ROBIN, OTHER): ["one", "two", "three"]}


def test_an_export_that_only_isnt_someone_elses_counts(conn, load):
    """It says nothing, and only Robin's is here: it can be yours."""
    load(_full(ME))
    load(_full(ROBIN, _club(ROBIN, 11)))
    load(_club(ME, 10))
    assert _stored(conn, CLUB) == {(ROBIN, OTHER): ["one", "two", "three"], ("?", None): ["one", "two", "three"]}
    load(_full(ME, _club(ME, 10)))
    assert _stored(conn, CLUB) == {(ROBIN, OTHER): ["one", "two", "three"], (ME, None): ["one", "two", "three"]}


def test_a_chat_that_never_counted_holds_no_result_back(conn, load):
    from tealeaves import eligible
    load(_full(ME, mine))
    load(_full(ROBIN, robins))
    held = f"SELECT {eligible.rests_on_left_out('ARRAY[]::bigint[]', 'NULL::bigint')}"
    assert _one(conn, held) is False
    chats.keep_out(conn, _chat_id(conn, ME))
    conn.commit()
    assert _one(conn, held) is True


def test_a_pull_takes_no_chat_whose_numbers_are_in_another_order_than_yours(conn, load, pull):
    """Robin's messages were sent before yours, and have higher numbers: no account gives them out like that."""
    _strangers(conn, load, 1000)
    yours = _msgs((ME, ARI), MINE, day=5)
    assert pull(ME, {ARI: yours})[1] == {ARI: 0}
    assert _stored(conn) == {("?", None): ROBINS, (ME, None): MINE}


def test_a_pull_that_leaves_a_group_out_doesnt_note_whose_it_is(conn, load, pull):
    """It hasn't looked whose the messages are that are here."""
    load(_club(ROBIN, 500))
    conn.execute("DELETE FROM handles WHERE platform_user_id = %s", (f"user{ROBIN}",))
    _as_before(conn)
    load(_full(ME))
    yours, club = {CLUB: _club(ME, 10)["messages"]}, ["one", "two", "three"]
    for limit, read, stored in ((2, {}, {("?", "group_size>2"): club}),
                                # Robin is someone else since, as their handle was deleted
                                (50, {CLUB: 0}, {("?", None): ["two"], (ME, None): club})):
        cfg.set_ui_setting(conn, "filters.group_size_limit", limit)
        conn.commit()
        assert pull(ME, yours)[1] == read and _stored(conn, CLUB) == stored


def test_a_pull_of_a_chat_that_the_settings_keep_out_doesnt_either(conn, load, pull, monkeypatch):
    _strangers(conn, load, 1000)
    with monkeypatch.context() as m:
        m.setattr(cfg.Config, "load", classmethod(_with_excluded(cfg.Config.load.__func__)))
        assert pull(ME, {ARI: mine["messages"]})[1] == {}
    chats.let_in_all(conn, [r[0] for r in conn.execute("SELECT id FROM chats")])
    conn.commit()
    assert pull(ME, {ARI: mine["messages"]})[1] == {ARI: 0}
    assert _stored(conn) == {("?", None): ROBINS, (ME, None): MINE}


@pytest.mark.parametrize("first", ["from before", "an export of the group alone"])
def test_someone_elses_html_export_never_takes_your_large_group(conn, load_html, first):
    hello, large = _chat(KIM, _msgs((ME, KIM), ["hi Kim", "hi Sam"])), ["one", "two", "three", "four", "five"]
    group = _chat(LARGE, _msgs((ME, ROBIN, WORK), large[:3]), name="Large club")
    if first == "from before":
        load_html(group, hello)
        _as_before(conn)
    else:
        load_html(hello)
        load_html(group)
    load_html(_chat(LARGE, _msgs((ME, ROBIN, WORK), large), name="Large club"), _chat(ARI, _msgs((ROBIN, ARI), ROBINS, day=1)))
    assert _stored(conn, telegram_html.title_hash("Large club")) == {("?", None): large[:3], ("name:Robin Vale", OTHER): large}


def test_a_newer_export_of_someone_else_adds_nothing_that_counts(conn, load):
    """It starts later than their chat from before, which goes on to count where the export doesn't have it."""
    _strangers(conn, load, 1)
    newer = _msgs((ROBIN, ARI), [*ROBINS, "to Robin", "new from Robin"], day=1)[2:]
    assert load(_full(ROBIN, _chat(ARI, newer)))["report"]["someone_elses"] == 1
    assert _stored(conn) == {("?", None): ROBINS[:2], (ROBIN, OTHER): [*ROBINS[2:], "to Robin", "new from Robin"]}


@pytest.mark.parametrize("how", ["delete", "keep out"])
def test_what_you_do_with_the_second_copy_doesnt_stop_the_first(conn, load, pull, how):
    load(_full(ME, _club(ME, 10)))
    load(_full(WORK, _club(WORK, 12)))
    _yes(conn, WORK)
    chats.delete(conn, work := _chat_id(conn, WORK, CLUB)) if how == "delete" else chats.keep_out(conn, work := _chat_id(conn, WORK, CLUB))
    conn.commit()
    club = ["one", "two", "three", "four", "five"]
    assert pull(ME, {CLUB: _msgs((ME, ROBIN, KIM), club[:4], first=10)})[1] == {CLUB: 12}
    load(_full(ME, _club(ME, 10) | {"messages": _msgs((ME, ROBIN, KIM), club, first=10)}))
    assert _stored(conn, CLUB)[(ME, None)] == club
    assert pull(WORK, {CLUB: _club(WORK, 12)["messages"]})[1] == {}  # that copy stays out
    chats.keep_out(conn, me := _chat_id(conn, ME, CLUB))
    chats.let_in(conn, me)
    conn.commit()
    assert (ME, None) in _stored(conn, CLUB)  # you let it in, and no other copy counts
    chats.delete(conn, me)
    conn.commit()
    assert load(_full(WORK, _club(WORK, 12)) | {"again": 1})["report"]["skipped"]  # now it is the group that you deleted
    assert work and not any(why is None for _, why in _stored(conn, CLUB))


def test_a_deleted_second_copy_that_you_allow_again_doesnt_count_twice(conn, load, client):
    load(_full(ME, _club(ME, 10)))
    load(_full(WORK, _club(WORK, 12)))
    _yes(conn, WORK)
    chats.delete(conn, work := _chat_id(conn, WORK, CLUB))
    conn.commit()
    client.post(f"/chats/{work}/include-again")
    load(_full(WORK, _club(WORK, 12)) | {"again": 1})
    club = ["one", "two", "three"]
    assert _stored(conn, CLUB) == {(ME, None): club, (WORK, SECOND): club}


def test_one_copy_counts_after_both_were_too_large(conn, load):
    load(_full(ME, _club(ME, 10)))
    load(_full(WORK, _club(WORK, 12)))
    _yes(conn, WORK)
    for limit in (2, 50):
        cfg.set_ui_setting(conn, "filters.group_size_limit", limit)
        conn.commit()
        load(_full(ME, _club(ME, 10)) | {"again": limit})
        if limit == 2:
            load(_full(WORK, _club(WORK, 12)) | {"again": limit})
    club = ["one", "two", "three"]
    assert _stored(conn, CLUB) == {(ME, None): club, (WORK, "group_size>2"): club}
    load(_full(WORK, _club(WORK, 12)) | {"again": 3})
    assert _stored(conn, CLUB) == {(ME, None): club, (WORK, SECOND): club}


# ---------------------------------------------------------------- what protects someone covers every copy

def _everything(conn):
    """Every value in every table, as text."""
    tables = [r[0] for r in conn.execute("SELECT table_name FROM information_schema.tables WHERE table_schema = 'public' "
                                         "AND table_type = 'BASE TABLE'")]
    return "\n".join(str(r) for t in tables for r in conn.execute(f'SELECT to_jsonb(t) FROM "{t}" t'))


def test_forgetting_the_contact_takes_both_chats(conn, load):
    load(_full(ME, mine))
    load(_full(ROBIN, robins))
    forget.forget(conn, _person(conn, ARI))
    conn.commit()
    left = _everything(conn)
    assert "Ari" not in left and not any(t in left for t in ROBINS + MINE) and f'"{ARI}' not in left.replace("'", '"')
    assert _one(conn, "SELECT count(*) FROM chats") == 1  # one stub, with a hash
    for data in (_full(ME, mine), _full(ROBIN, robins)):
        assert load(data | {"again": 1})["report"]["skipped"] == {"forgotten": 1}


def test_forgetting_the_contact_of_someone_elses_chat_alone_keeps_it_out(conn, load_html):
    load_html(_chat(KIM, _msgs((ME, KIM), ["hi Kim", "hi Sam"])))
    load_html(robins)  # there is no chat of yours with Ari
    forget.forget(conn, _one(conn, "SELECT person_id FROM handles WHERE platform_user_id = 'name:Ari Lind'"))
    conn.commit()
    assert "Ari" not in _everything(conn)
    # Only the owner wrote in the next one, so nothing but its title says whose chat it is
    res = load_html(_chat(ARI, _msgs((ROBIN,), ["are you there?"], first=30, day=5)), _chat(KIM, _msgs((ROBIN, KIM), ["hi Kim", "hi Robin"], day=3)))
    assert res["report"]["skipped"] == {"forgotten": 1}
    assert _one(conn, "SELECT count(*) FROM messages WHERE body = 'are you there?'") == 0


def test_forgetting_whose_account_it_was_takes_its_chats_and_nothing_of_them_stays(conn, load, tmp_path):
    load(_full(ME, mine, _club(ME, 10)))
    before = _stored(conn)
    load(_full(ROBIN, robins, _club(ROBIN, 11)))
    robin = own_accounts.handle(conn, f"user{ROBIN}")
    forget.forget(conn, _person(conn, ROBIN))
    conn.commit()
    left = _everything(conn)
    assert "Robin" not in left and f"user{ROBIN}" not in left and not any(t in left for t in ROBINS)
    assert _stored(conn) == before and _one(conn, "SELECT count(*) FROM chats WHERE account = %s", robin) == 0
    assert _stored(conn, CLUB) == {(ME, None): ["one", "three"]}  # what Robin wrote in yours goes, as ever
    res = load(_full(ROBIN, robins, _club(ROBIN, 11)) | {"again": 1})
    assert res["report"]["skipped"] == {"forgotten": 2} and _stored(conn) == before


def test_deleting_the_last_chat_of_an_account_leaves_nothing_of_it(conn, load):
    load(_full(ME, mine))
    load(_full(ROBIN, robins))
    chats.delete(conn, _chat_id(conn, ROBIN), keep_out=False)
    conn.commit()
    left = _everything(conn)
    assert "Robin" not in left.replace("own_names", "") or not _one(conn, "SELECT count(*) FROM persons WHERE display_name LIKE 'Robin%%'")
    assert f"user{ROBIN}" not in str(conn.execute("SELECT array_agg(to_jsonb(h)) FROM handles h").fetchone())


def test_an_account_with_another_chat_here_stays_and_its_chats_are_known(conn, load):
    """Robin wrote nothing in the chat with Kim."""
    load(_full(ME, mine))
    load(_full(ROBIN, robins, _chat(KIM, _msgs((KIM,), ["hello?"]))))
    chats.delete(conn, _chat_id(conn, ROBIN))
    conn.commit()
    assert _stored(conn, KIM) == {(ROBIN, OTHER): ["hello?"]}
    assert load(_full(ROBIN, robins) | {"again": 1})["report"]["skipped"] == {"deleted": 1}
    assert load(_full(KIM, _chat(ARI, _msgs((KIM, ARI), ["Kim's own"], day=7))))["messages_new"] == 1  # nor does it stop Kim's


def test_keeping_the_contact_out_covers_both(conn, load):
    load(_full(ME, mine))
    load(_full(WORK, works))
    _yes(conn, WORK)
    people_actions.act(conn, "exclude", [_person(conn, ARI)])
    conn.commit()
    from tealeaves import eligible
    assert _one(conn, f"""SELECT count(*) FROM chats ch LEFT JOIN persons p ON p.id = ch.counterpart_person_id
                          WHERE {eligible.CONVERSATION}""") == 0


def test_the_setting_that_excludes_a_chat_excludes_every_accounts(conn, load, monkeypatch):
    monkeypatch.setattr(cfg.Config, "load", classmethod(_with_excluded(cfg.Config.load.__func__)))
    for data in (_full(ME, mine), _full(ROBIN, robins)):
        assert load(data)["report"]["skipped"] == {"excluded": 1}
    assert _one(conn, "SELECT count(*) FROM messages") == 0


def _with_excluded(real):
    def load(cls, *a, **kw):
        c = real(cls, *a, **kw)
        c.data["filters"]["exclude"] = {"chats": [ARI]}
        return c
    return load


def test_merging_the_account_into_someone_keeps_its_chats_apart(conn, load):
    load(_full(ME, mine, _chat(KIM, _msgs((ME, KIM), ["hi Kim"]))))
    load(_full(ROBIN, robins))
    ids = [_person(conn, ROBIN), _person(conn, KIM)]
    people_merge.merge_all(conn, ids, people_merge.keeper(conn, ids))
    conn.commit()
    load(_full(ROBIN, robins) | {"again": 1})
    assert _stored(conn) == BOTH


# ---------------------------------------------------------------- the pages

@pytest.fixture()
def client(conn):
    from fastapi.testclient import TestClient

    from tealeaves.api.app import app
    return TestClient(app)


def _work(conn):
    c = cfg.Config.load(conn)
    ids = [r[0] for r in conn.execute("SELECT id FROM chats ORDER BY id")]
    worker.h_post_import(conn, c, 0, {"chat_ids": ids})
    worker.h_rollups(conn, c, 0, {})
    conn.commit()


def _long(who, words, day, n=30):
    return _msgs(who, [f"{words} number {i}" for i in range(n)], day=day)


def test_no_figure_or_answer_uses_someone_elses_chat_before_the_yes(conn, load, client, tmp_path_factory, monkeypatch):
    """Every page and tool about the contact says what it said before Robin's export came in."""
    from tealeaves import search_index
    from tealeaves.api.pages.people import _people_rows
    from tealeaves.mcp_server import server
    from tealeaves.metrics import push
    monkeypatch.setenv("SECRETS_DIR", str(keys := tmp_path_factory.mktemp("keys")))
    (keys / "pseudonym.key").write_text(Fernet.generate_key().decode())
    load(_full(ME, _chat(ARI, _long((ME, ARI), "mine", 0, 90)), _club(ME, 400)))
    _work(conn)
    ari, me = _person(conn, ARI), _person(conn, ME)
    people_actions.act(conn, "track", [ari])
    conn.commit()
    pages = [f"/people/{ari}", "/ask", "/ask/all", "/events", "/findings", "/you", "/you/follow-ups", "/you/style"]

    def seen():
        c = cfg.Config.load(conn)
        got = {p: client.get(p, follow_redirects=True) for p in pages}
        assert {p for p, r in got.items() if r.status_code != 200} == set()
        rows = [r for r in _people_rows(conn, me, timezone.utc) if r["id"] == ari]
        out = {p: r.text.splitlines() for p, r in got.items()} | {
            "people": [str(rows)], "tools": [str(server.list_people(False)), str(server.get_metrics(["words.sent"]))],
            "series": [str(x) for x in sorted(push.rollup_series(conn, c), key=str)],
            "figures": sorted(str(r) for r in conn.execute("SELECT scope, person_id, period, period_start, metric, value FROM metric_rollups")),
            "grafana": [str(r) for r in conn.execute("SELECT count(*) FROM grafana.messages")]}
        conn.commit()
        return out
    seen()  # the first call of a tool is itself something to show
    before = seen()
    load(_full(ROBIN, _chat(ARI, _long((ROBIN, ARI), "Robin's", 1, 90)), _club(ROBIN, 500)))
    _work(conn)
    search_index.build(conn)
    conn.commit()
    after = seen()
    assert {p: list(difflib.unified_diff(before[p], after[p], lineterm="", n=0)) for p in before if before[p] != after[p]} == {}
    assert before["figures"] and before["series"]
    assert _one(conn, "SELECT count(*) FROM passages WHERE chat_id = %s", _chat_id(conn, ROBIN)) == 0
    assert _one(conn, "SELECT count(*) FROM passages") > 0
    _yes(conn, ROBIN)  # and with it everything does
    _work(conn)
    now = seen()
    assert all(now[p] != before[p] for p in (f"/people/{ari}", "people", "tools", "figures", "grafana"))


def test_chats_shows_whose_it_is_and_only_yours_follows_the_switch(conn, load, client):
    load(_full(ME, mine))
    load(_full(ROBIN, robins))
    conn.execute("INSERT INTO telegram_account (id, user_id) VALUES (1, %s) ON CONFLICT (id) DO UPDATE SET user_id = EXCLUDED.user_id", (ME,))
    conn.execute("INSERT INTO telegram_dialogs (platform_chat_id, kind, title, include) VALUES (%s, 'direct', 'Ari Lind', true)", (str(ARI),))
    conn.commit()
    from tealeaves.api import chats_page
    c = cfg.Config.load(conn)
    rows = {r["id"]: r for r in chats_page.rows(conn, c, timezone.utc)}
    yours, theirs = rows[_chat_id(conn, ME)], rows[_chat_id(conn, ROBIN)]
    assert (yours["pull"], theirs["pull"], theirs["word"], len(rows)) == ("night", "left", "Not yours", 2)
    assert "as Robin Vale's account has it" in theirs["note"]
    page = client.get(f"/chats/{theirs['id']}").text
    assert "as Robin Vale&#39;s account has it" in page and f"/chats/{theirs['id']}/delete" in page
    # The switch, asked for by Telegram's id or by the chat's, changes your chat alone
    client.post("/chats/pulling", data={"pull": "out", "pid": str(ARI)})
    assert _one(conn, "SELECT array_agg(excluded ORDER BY id) FROM chats") == [True, False]
    client.post("/chats/pulling", data={"pull": "in", "chat": yours["id"]})
    conn.execute("UPDATE telegram_dialogs SET include = true, exclude = false")
    conn.commit()
    client.post("/chats/pulling", data={"pull": "out", "chat": theirs["id"]})
    client.post("/chats/pulling", data={"pull": "in", "chat": theirs["id"]})
    assert _stored(conn) == BOTH
    assert _one(conn, "SELECT include FROM telegram_dialogs") is True


def test_a_pull_lists_the_chats_of_its_own_account(conn, load):
    """Also when you signed in with another one meanwhile, which deleted this chat."""
    from tealeaves import telegram_account
    load(_full(ME, mine))
    load(_full(WORK, works))
    _yes(conn, WORK)
    chats.delete(conn, _chat_id(conn, WORK), keep_out=True)
    _signed_in(conn, WORK)
    handle = own_accounts.handle(conn, f"user{ME}")
    for account, title in ((None, None), (handle, "Ari Lind")):
        telegram_account.record_dialog(conn, str(ARI), "direct", "Ari Lind", None, None, account)
        assert _one(conn, "SELECT title FROM telegram_dialogs") == title


def test_the_imports_page_says_that_nothing_counts_them(conn, load, client):
    load(_full(ME, mine))
    res = load(_full(ROBIN, robins))
    page = " ".join(client.get(f"/import/history/{res['import_id']}").text.split())
    assert '1 of them is from an account not known as yours. <a href="/chats?show=left">It doesn&#39;t count</a>.' in page
    res = load(_chat(ARI, _msgs((ARI,), ["not this"], first=2, day=6)))  # a stranger's, and nothing to ask about
    assert "It doesn&#39;t count</a>." in " ".join(client.get(f"/import/history/{res['import_id']}").text.split())


# ---------------------------------------------------------------- chats from before, and what can go wrong with them

def _large(words=("one", "two", "three"), who=(KIM, WORK)):
    return _chat(LARGE, _msgs(who, words), "private_supergroup")


def _counting(conn, base=ARI):
    return sorted(t for (_, why), ts in _stored(conn, base).items() if why is None for t in ts)


def _signed_in(conn, who):
    conn.execute("INSERT INTO telegram_account (id, user_id) VALUES (1, %s) ON CONFLICT (id) DO UPDATE SET user_id = EXCLUDED.user_id", (who,))
    conn.commit()


@pytest.mark.parametrize("by", ["a pull", "an export"])
def test_the_same_word_a_quarter_of_an_hour_later_is_another_message(conn, load, pull, by):
    """Also in a group from before, where the copies of two accounts can be in one."""
    first = _msgs((ME, ROBIN), ["who comes?", "ok"], first=10)
    later = [dict(first[1], id=20, date_unixtime=str(int(first[1]["date_unixtime"]) + 900), **{"from": NAMES[WORK], "from_id": f"user{WORK}"})]
    load(_full(ME, _chat(CLUB, first, "private_group")))
    _as_before(conn)
    pull(ME, {CLUB: first + later}) if by == "a pull" else load(_full(ME, _chat(CLUB, later, "private_group")))
    assert _counting(conn, CLUB) == ["ok", "ok", "who comes?"]


def test_a_bot_that_says_the_same_each_hour_loses_nothing(conn, load):
    def hours(a, b):
        at = int(START.timestamp())
        return [{"id": i, "type": "message", "from": "Robin Vale", "from_id": f"user{ROBIN}", "text": "all is well",
                 "date": "2026-03-01T00:00:00", "date_unixtime": str(at + 3600 * i)} for i in range(a, b)]
    load(_full(ME, _chat(CLUB, hours(1, 40), "private_group")))
    _as_before(conn)
    load(_full(ME, _chat(CLUB, hours(40, 80), "private_group")))
    assert len(_counting(conn, CLUB)) == 79


def test_a_yes_takes_nothing_from_chats_that_were_never_mixed(conn, load):
    """Both accounts have an "ok" as number 5, a quarter of an hour apart."""
    theirs = [dict(m, date_unixtime=str(int(m["date_unixtime"]) + 900)) for m in _msgs((WORK, ARI), ["from work", "ok"], first=4)]
    load(_full(ME, _chat(ARI, _msgs((ME, ARI), ["from me", "ok"], first=4))))
    load(_full(WORK, _chat(ARI, theirs)))
    _yes(conn, WORK)
    assert _stored(conn) == {(ME, None): ["from me", "ok"], (WORK, None): ["from work", "ok"]}


def _mixed(load, before_accounts):
    """A chat from before with three messages of Work's and then two of yours, 13 and 14. Returns yours from 5 on."""
    yours = _msgs((ME, ARI), [f"m{i}" for i in range(5, 15)], first=5, day=3)
    load(_full(ME, _chat(KIM, [])))
    before_accounts(lambda: load(_full(WORK, _works(10, 13))))
    before_accounts(lambda: load(_full(ME, _chat(ARI, yours[-2:]))))
    return yours


def _works(a, b, **given):
    return _chat(ARI, _msgs((WORK, ARI), [f"w{i}" for i in range(a, b)], first=a, **given))


def test_what_another_account_of_yours_has_only_in_the_mixed_chat_goes_on_to_count(conn, load, before_accounts):
    yours, had = _mixed(load, before_accounts), _counting(conn)
    load(_full(WORK, _works(10, 16)))
    _yes(conn, WORK)
    load(_full(ME, _chat(ARI, yours)))
    now = _counting(conn)
    assert had == ["m13", "m14", "w10", "w11", "w12"] and {*had, "w13", "w14", "w15"} <= set(now) and len(now) == len(set(now))


def test_a_second_copy_is_whole_when_the_first_goes(conn, load):
    load(_full(ME, mine, _club(ME, 10)))
    _as_before(conn)
    load(_full(WORK, _club(WORK, 500)))
    _yes(conn, WORK)
    chats.delete(conn, _one(conn, "SELECT id FROM chats WHERE platform_chat_id = %s", str(CLUB)), keep_out=False)
    conn.commit()
    assert _counting(conn, CLUB) == ["one", "three", "two"]


@pytest.mark.parametrize("whose", [ME, WORK])
def test_the_next_part_of_a_group_goes_on_where_its_first_part_is_from_before(conn, load, pull, whose):
    """Two accounts are yours, and nothing says which of them the first part is from."""
    load(_full(whose, _club(whose, 10), works), me_setting=whose)
    _as_before(conn)
    load(_full(WORK if whose == ME else ME, mine, works))
    _yes(conn, WORK) if whose == ME else pull(ME, {ARI: mine["messages"]})
    if whose == WORK:
        _signed_in(conn, ME)
    load(_full(whose, _chat(CLUB, _msgs((whose, ROBIN), ["four", "five"], first=20, day=30), "private_group")), me_setting=whose)
    assert _counting(conn, CLUB) == ["five", "four", "one", "three", "two"]


def test_your_whole_copy_of_a_group_counts_in_place_of_a_part_from_before(conn, load):
    load(_full(ME, mine, _chat(CLUB, _msgs((ROBIN,), ["one"], first=500), "private_group")))
    _as_before(conn)
    load(_full(WORK, works))
    _yes(conn, WORK)
    load(_full(ME, _chat(CLUB, _msgs((ROBIN, ME, KIM), ["one", "two", "three"], first=10), "private_group")))
    assert _counting(conn, CLUB) == ["one", "three", "two"]


@pytest.mark.parametrize("first", ["an export", "the pull"])
def test_a_pull_misses_nothing_below_the_numbers_of_another_account(conn, load, pull, first):
    """Robin's in the chat from before have higher numbers than yours. The first pull reads yours whole."""
    yours = _msgs((ME, ARI), [f"mine {i}" for i in range(1, 8)])
    load(_full(ME, _chat(ARI, [*yours[:3], *_msgs((ROBIN, ARI), ["Robin's 50", "Robin's 51"], first=50, day=2)])))
    _as_before(conn)
    if first == "an export":
        load(_full(ME, _chat(ARI, yours[:3])))
    assert pull(ME, {ARI: yours[:5]})[1] == {ARI: 0}
    assert pull(ME, {ARI: yours})[1] == {ARI: 5}  # and so does the next one
    assert {m["text"] for m in yours} <= set(_counting(conn))


def test_an_edit_reaches_the_message_where_it_counts(conn, load, before_accounts):
    _mixed(load, before_accounts)
    load(_full(WORK, _works(10, 13)) | {"again": 1})
    _yes(conn, WORK)
    edited = _works(10, 13, edited=[0])
    edited["messages"][0]["text"] = "w10, corrected"
    load(_full(WORK, edited))
    assert _counting(conn) == ["m13", "m14", "w10, corrected", "w11", "w12"]


def test_forgetting_whose_account_it_is_takes_their_large_group_too(conn, load):
    load(_full(ME, mine))
    load(_full(ROBIN, _large(who=(KIM, ROBIN, WORK))))
    forget.forget(conn, _person(conn, ROBIN))
    conn.commit()
    assert _stored(conn, LARGE) == {}
    load(_full(WORK, _large(who=(KIM, ROBIN, WORK))))
    assert _counting(conn, LARGE) == []


def test_a_large_group_that_was_deleted_and_allowed_again_comes_back_as_one(conn, load, client):
    load(_full(ME, mine))
    load(_full(WORK, _large(), works))
    chats.delete(conn, cid := _chat_id(conn, WORK, LARGE))
    conn.commit()
    client.post(f"/chats/{cid}/include-again")
    load(_full(WORK, _large(), works) | {"again": 1})
    _yes(conn, WORK)
    assert _stored(conn, LARGE) == {(WORK, None): ["one", "two", "three"]}


def test_someone_elses_large_group_that_you_kept_out_and_deleted_doesnt_stop_yours(conn, load):
    load(_full(ME, mine))
    load(_full(WORK, _large()))
    chats.keep_out(conn, cid := _chat_id(conn, WORK, LARGE))
    chats.delete(conn, cid)
    conn.commit()
    load(_full(ME, _large()))
    assert _stored(conn, LARGE) == {(ME, None): ["one", "two", "three"]}


def test_your_html_chat_from_before_goes_on_to_count_under_your_new_name(conn, load_html):
    load_html(mine)
    _as_before(conn)
    renamed = [dict(m, **({"from": "Sam O."} if m["from"] == "Sam Orlo" else {})) for m in _msgs((ME, ARI), [*MINE, "my fifth"])]
    load_html(_chat(ARI, renamed))
    assert _counting(conn, telegram_html.title_hash("Ari Lind")) == sorted([*MINE, "my fifth"])


def test_the_chats_page_has_a_large_group_once(conn, load, pull):
    from tealeaves.api import chats_page
    load(_full(ME, mine))
    load(_full(WORK, _large(), works))
    _yes(conn, WORK)
    _signed_in(conn, ME)
    pull(ME, {LARGE: _large()["messages"], ARI: mine["messages"]})
    rows = [r for r in chats_page.rows(conn, cfg.Config.load(conn), timezone.utc) if r["pid"] == str(LARGE)]
    assert [(r["messages"], r["switch"]) for r in rows] == [(3, True)]


def test_no_page_has_someone_elses_large_group_among_yours(conn, load):
    from tealeaves import eligible
    load(_full(ME, mine))
    load(_full(ROBIN, _large(who=(KIM, ROBIN))))
    assert _one(conn, f"SELECT count(*) FROM chats ch WHERE {eligible.YOURS} AND skipped_reason = %s", OTHER) == 0


def _in_group(conn):
    return _one(conn, "SELECT count(*) FROM messages m JOIN chats ch ON ch.id = m.chat_id WHERE ch.kind = 'group' AND ch.skipped_reason IS NULL")


@pytest.mark.parametrize("text", ["", "ok"])
def test_messages_of_the_same_second_are_not_copies(conn, load, pull, text):
    """An album, or the same word, where the pull stores one part of it after the other (100 messages at a time)."""
    full = _msgs((ME, ROBIN), [f"m{i}" for i in range(1, 401)])
    for m in full[247:253]:
        m |= {"text": text, "date_unixtime": full[247]["date_unixtime"], "from": NAMES[ROBIN], "from_id": f"user{ROBIN}"}
    load(_full(ME, _chat(CLUB, full[:150], "private_group")))
    _as_before(conn)
    pull(ME, {CLUB: full})
    assert _in_group(conn) == 400


@pytest.mark.parametrize("by", ["a pull", "an export"])
def test_what_a_bot_says_each_day_at_the_same_time_is_new_each_day(conn, load, pull, by):
    def said(days):
        out = []
        for d in days:
            for i, text in enumerate(("stand up", "lunch", "time sheets")):
                at = START + timedelta(days=d, hours=3 * i)
                out.append({"id": 1 + d * 3 + i, "type": "message", "date": at.strftime("%Y-%m-%dT%H:%M:%S"),
                            "date_unixtime": str(int(at.timestamp())), "from": NAMES[KIM], "from_id": f"user{KIM}", "text": text})
        return out
    load(_full(ME, mine, _chat(CLUB, said(range(30)), "private_group")))
    _as_before(conn)
    for day in (30, 31, 32):
        pull(ME, {CLUB: said(range(day + 1))}) if by == "a pull" else load(_full(ME, _chat(CLUB, said([day]), "private_group")))
    assert _in_group(conn) == 99


def test_an_edited_message_of_the_other_copy_stays_as_well(conn, load):
    """Under another number, nothing says for sure that it is the same one."""
    words = ["one", "two", "three", "four", "five"]
    load(_full(ME, mine, _club(ME, 10, words=words)))
    _as_before(conn)
    load(_full(WORK, works))
    _yes(conn, WORK)
    load(_full(WORK, _chat(CLUB, _msgs((ME, ROBIN, WORK), ["one", "two, corrected", "three", "four"], first=500, edited=[1]), "private_group")))
    assert _counting(conn, CLUB) == sorted(["one", "two", "two, corrected", "three", "four", "five"])


@pytest.mark.parametrize("out", ["the mixed chat, before the export", "the mixed chat, after it", "the other, before the yes"])
def test_a_chat_that_you_allow_again_adds_nothing_twice(conn, load, before_accounts, out):
    _mixed(load, before_accounts)
    mixed = _one(conn, "SELECT chat_id FROM messages WHERE body = 'm13'")
    if out == "the mixed chat, before the export":
        chats.keep_out(conn, mixed)
        conn.commit()
    load(_full(WORK, _works(10, 16)))
    cid = mixed if out.startswith("the mixed") else _chat_id(conn, WORK)
    if out != "the mixed chat, before the export":
        chats.keep_out(conn, cid)
        conn.commit()
    _yes(conn, WORK)
    load(_full(WORK, _works(10, 16)) | {"again": 1})
    chats.let_in(conn, cid)
    conn.commit()
    assert _counting(conn) == ["m13", "m14", *(f"w{i}" for i in range(10, 16))]


def test_what_you_wrote_and_deleted_in_telegram_goes_on_to_count(conn, load, pull):
    yours = _msgs((ME, ARI), [f"mine {i}" for i in range(1, 21)])
    load(_full(ME, _chat(ARI, [*yours[:10], *_msgs((ROBIN, ARI), ["Robin's 11"], first=11, day=2)])))
    _as_before(conn)
    pull(ME, {ARI: [m for m in yours if m["id"] != 5]})
    assert "mine 5" in _counting(conn)


@pytest.mark.parametrize("signed", [True, False])
def test_your_part_of_a_group_doesnt_stop_the_longer_copy_of_your_other_account(conn, load, pull, signed):
    words = [f"g{i}" for i in range(1, 9)]
    load(_full(WORK, _club(WORK, 500, words=words), works), me_setting=WORK)
    _as_before(conn)
    load(_full(WORK, _chat(KIM, [])), me_setting=WORK)
    if signed:
        _signed_in(conn, ME)
    yours = _club(ME, 10, words=[*words, "g9"])["messages"][4:]
    assert pull(ME, {CLUB: yours})[1] == {CLUB: 0}
    assert _counting(conn, CLUB) == [*words, "g9"]
    assert pull(ME, {CLUB: yours})[1] == {CLUB: 18}  # and not from the start again each night


def test_an_edit_is_found_where_an_old_export_had_local_times(conn, load, before_accounts):
    def local(msgs):
        return [{k: v for k, v in m.items() if k != "date_unixtime"} | {"date": (datetime.fromisoformat(m["date"]) + timedelta(hours=8)).isoformat()} for m in msgs]
    load(_full(ME, _chat(KIM, [])))
    before_accounts(lambda: load(_full(WORK, _chat(ARI, local(_works(10, 16)["messages"])))))
    before_accounts(lambda: load(_full(ME, _chat(ARI, _msgs((ME, ARI), ["m21", "m22"], first=21, day=3)))))
    load(_full(WORK, _chat(ARI, _works(10, 16)["messages"][:1])))
    _yes(conn, WORK)
    now = _works(10, 16, edited=[2])
    now["messages"][2]["text"] = "w12, corrected"
    load(_full(WORK, now))
    # The times differ, so both are there, and the text from before is as it was
    assert _stored(conn) == {(WORK, None): ["w10", "w11", "w12, corrected", "w13", "w14", "w15"], ("?", None): [*(f"w{i}" for i in range(10, 16)), "m21", "m22"]}


def test_a_yes_keeps_both_texts_of_an_edited_message(conn, load, before_accounts):
    _mixed(load, before_accounts)
    edited = _works(10, 13, edited=[0])
    edited["messages"][0]["text"] = "w10, corrected"
    load(_full(WORK, edited))
    _yes(conn, WORK)
    assert _counting(conn) == ["m13", "m14", "w10", "w10, corrected", "w11", "w12"]


def test_after_you_delete_the_mixed_chat_a_pull_brings_back_what_was_only_there(conn, load, pull, before_accounts):
    _mixed(load, before_accounts)
    load(_full(WORK, _works(10, 16)))
    _yes(conn, WORK)
    chats.delete(conn, _one(conn, "SELECT chat_id FROM messages WHERE body = 'm13'"), keep_out=False)
    conn.commit()
    _signed_in(conn, WORK)
    assert pull(WORK, {ARI: _works(10, 16)["messages"]})[1] == {ARI: 0}
    assert _counting(conn) == [f"w{i}" for i in range(10, 16)]
    assert pull(WORK, {ARI: _works(10, 16)["messages"]})[1] == {ARI: 15}


def test_what_is_from_before_the_history_starts_goes_on_to_count(conn, load):
    """The setting leaves it out of new imports, and your whole copy, with other numbers, doesn't have it then."""
    words = ["a1", "a2", "a3", "a4"]
    load(_full(ME, mine, _chat(CLUB, _msgs((ROBIN, ME), words, first=500), "private_group")))
    _as_before(conn)
    cfg.set_ui_setting(conn, "filters.history_from", "2026-11-03")
    conn.commit()
    load(_full(ME, _chat(CLUB, [*_msgs((ROBIN, ME), words, first=10), *_msgs((ROBIN, ME), ["b1"], first=14, day=5)], "private_group")))
    assert _counting(conn, CLUB) == [*words, "b1"]


def test_a_pull_looks_for_edits_also_where_another_account_has_higher_numbers(conn, load, pull):
    recent = (datetime.now(timezone.utc) - START).days - 2
    yours = [*_msgs((ME, ARI), ["old 1", "old 2"]), *_msgs((ME, ARI), ["new 3", "new 4"], first=3, day=recent)]
    load(_full(ME, _chat(ARI, [*yours, *_msgs((ROBIN, ARI), ["Robin's 50"], first=50, day=2)])))
    _as_before(conn)
    assert [pull(ME, {ARI: yours})[1] for _ in range(2)] == [{ARI: 0}, {ARI: 2}]


# ---------------------------------------------------------------- each account's own chat is whole, and only what is there too leaves a mixed one

def test_your_part_of_a_group_leaves_what_only_the_mixed_one_has(conn, load, before_accounts):
    """Yours from 10 to 15, and the other copy of 13 to 20 under its own numbers. Your next export starts at 16."""
    words = [f"g{i}" for i in range(10, 21)]
    yours, theirs = _club(ME, 10, words=words)["messages"], _club(WORK, 14, words=words)["messages"]
    load(_full(ME, _chat(KIM, [])))
    before_accounts(lambda: load(_full(ME, _chat(CLUB, yours[:6], "private_group"))))
    before_accounts(lambda: load(_full(WORK, _chat(CLUB, theirs[3:], "private_group"))))
    load(_full(ME, _chat(CLUB, yours[6:], "private_group")))
    assert _stored(conn, CLUB)[(ME, None)] == words[6:] and set(_counting(conn, CLUB)) == set(words)
    load(_full(ME, _chat(CLUB, yours, "private_group")))
    assert _stored(conn, CLUB) == {(ME, None): words}


def test_an_html_chat_in_which_only_one_side_wrote_goes_on_to_count(conn, load_html):
    """It is read as a group, as only names say who is in it."""
    load_html(_chat(ARI, _msgs((ME,), [f"mine {i}" for i in range(6)])), _chat(KIM, _msgs((ME, KIM), ["hi", "hi Sam"])))
    _as_before(conn)
    load_html(_chat(ARI, _msgs((ME,), [f"mine {i}" for i in range(4, 9)], first=5, day=0)[2:]), _chat(KIM, _msgs((ME, KIM), ["hi", "hi Sam"])))
    assert set(_counting(conn, telegram_html.title_hash("Ari Lind"))) == {f"mine {i}" for i in range(9)}


def test_the_same_word_with_the_same_number_hours_apart_is_two_messages(conn, load, before_accounts):
    """Two accounts have an "ok" as number 5, two and a half hours apart."""
    def at(who, hours):
        return [dict(m, date_unixtime=str(int(m["date_unixtime"]) + int(hours * 3600))) for m in _msgs((who, ARI), ["from me", "ok"], first=4)]
    load(_full(ME, _chat(KIM, [])))
    before_accounts(lambda: load(_full(ME, _chat(ARI, at(ME, 0)))))
    load(_full(WORK, _chat(ARI, at(WORK, 2.5))))
    _yes(conn, WORK)
    load(_full(ME, _chat(ARI, at(ME, 0))) | {"again": 1})
    assert _stored(conn) == {(ME, None): ["from me", "ok"], (WORK, None): ["from me", "ok"]}


def test_two_whole_exports_make_both_chats_whole(conn, load, before_accounts):
    """Nobody has to delete the mixed one before: what is left in it is what no export has."""
    yours, works = _msgs((ME, ARI), [f"m{i}" for i in range(1, 9)]), _msgs((WORK, ARI), [f"w{i}" for i in range(1, 9)], day=2)
    load(_full(ME, _chat(KIM, [])))
    before_accounts(lambda: load(_full(WORK, _chat(ARI, works[:6]))))
    before_accounts(lambda: load(_full(ME, _chat(ARI, yours))))
    assert _counting(conn) == ["m7", "m8", *(f"w{i}" for i in range(1, 7))]
    load(_full(WORK, _chat(ARI, [m for m in works if m["id"] != 3])))
    _yes(conn, WORK)
    load(_full(ME, _chat(ARI, yours)) | {"again": 1})
    assert _stored(conn) == {(ME, None): [m["text"] for m in yours], (WORK, None): [m["text"] for m in works if m["id"] != 3], ("?", None): ["w3"]}


def _follow_up(conn, text):
    """A saved follow-up about the message with this text, read up to the chat's end."""
    mid, cid = conn.execute("SELECT id, chat_id FROM messages WHERE body = %s", (text,)).fetchone()
    fid = conn.execute("""INSERT INTO follow_ups (person_id, chat_id, text, owner, kind, state, found_by, checked_to)
                          VALUES (%s, %s, 'send the book', 'me', 'promise', 'kept', 'you', now()) RETURNING id""", (_person(conn, ARI), cid)).fetchone()[0]
    conn.execute("INSERT INTO follow_up_messages (follow_up_id, message_id, role) VALUES (%s, %s, 'source')", (fid, mid))
    conn.execute("INSERT INTO follow_up_read_to (follow_up_id, chat_id, read_id) SELECT %s, %s, max(id) FROM messages WHERE chat_id = %s", (fid, cid, cid))
    conn.commit()
    return fid


def _about(conn, fid):
    """The account whose chat it is in, the texts of its messages, and how many of that chat's were read for it."""
    row = conn.execute("""SELECT (SELECT platform_user_id FROM handles WHERE id = ch.account),
                                 (SELECT array_agg(m.body) FROM follow_up_messages l JOIN messages m ON m.id = l.message_id AND m.chat_id = ch.id WHERE l.follow_up_id = u.id),
                                 (SELECT count(*) FROM follow_up_reads r JOIN messages m ON m.id = r.message_id AND m.chat_id = ch.id WHERE r.follow_up_id = u.id)
                          FROM follow_ups u JOIN chats ch ON ch.id = u.chat_id WHERE u.id = %s""", (fid,)).fetchone()
    conn.commit()
    return row


@pytest.mark.parametrize("kept_out", [False, True])
def test_a_saved_follow_up_goes_along_with_its_message(conn, load, before_accounts, kept_out):
    _mixed(load, before_accounts)
    mixed, fid = _one(conn, "SELECT chat_id FROM messages WHERE body = 'w11'"), _follow_up(conn, "w11")
    conn.execute("INSERT INTO message_scores (message_id, model, model_version, sentiment) SELECT id, 'some', '1', 0.5 FROM messages WHERE body = 'w11'")
    conn.execute("DELETE FROM message_rescore")
    if kept_out:
        chats.keep_out(conn, mixed)
    conn.commit()
    load(_full(WORK, _works(10, 16)))
    _yes(conn, WORK)
    chats.let_in(conn, mixed)
    conn.commit()
    assert _about(conn, fid) == (f"user{WORK}", ["w11"], 3)  # and the two around it stay read
    assert _one(conn, "SELECT s.sentiment FROM message_scores s JOIN messages m ON m.id = s.message_id WHERE m.body = 'w11'") == 0.5
    assert _one(conn, "SELECT count(*) FROM message_rescore r JOIN messages m ON m.id = r.message_id WHERE m.body = 'w11'") == 0


@pytest.mark.parametrize("kept_out", [False, True])
def test_a_mixed_chat_goes_when_nothing_is_left_in_it(conn, load, kept_out):
    """With the job after the import, which groups the conversations anew. A follow-up that has lost its message is yours all the
    same, and goes to the other chat first. One that you keep out stays, as it says so for every import."""
    robins_two = _msgs((ROBIN, ARI), ["Robin's 50", "Robin's 51"], first=50, day=2)
    load(_full(ME, _chat(ARI, [*mine["messages"], *robins_two])))
    _as_before(conn)
    fid, old = _follow_up(conn, "Robin's 50"), _one(conn, "SELECT id FROM chats")
    conn.execute("DELETE FROM follow_up_messages")
    _work(conn)
    load(_full(ME, mine))
    _work(conn)
    assert _stored(conn) == {(ME, None): MINE, ("?", None): ["Robin's 50", "Robin's 51"]} and _about(conn, fid)[0] is None
    if kept_out:
        chats.keep_out(conn, old)
        conn.commit()
    load(_full(ROBIN, _chat(ARI, robins_two)))
    assert _about(conn, fid)[0] == f"user{ROBIN}" and _one(conn, "SELECT count(*) FROM chats WHERE id = %s", old) == 1
    _work(conn)
    assert _one(conn, "SELECT count(*) FROM chats WHERE id = %s", old) == int(kept_out)
    assert _one(conn, "SELECT count(*) FROM sessions WHERE chat_id = %s", old) == 0


def test_a_number_that_two_messages_want_moves_the_one_from_before(conn, load):
    """Also a second time, where the first one that moved has that number already."""
    load(_full(ME, mine))
    _as_before(conn)
    load(_full(ME, mine) | {"again": 1})
    cid = _chat_id(conn, ME)
    for text in ("first stranger", "second stranger"):
        conn.execute("UPDATE chats SET mixed = true WHERE id = %s", (cid,))
        conn.execute("UPDATE messages SET body = %s, sent_at = sent_at + interval '7 seconds' WHERE chat_id = %s AND platform_message_id = '2'", (text, cid))
        conn.commit()
        load(_full(ME, mine) | {"again": text})
    left = [r[0] for r in conn.execute("SELECT m.body FROM messages m JOIN chats ch ON ch.id = m.chat_id WHERE ch.skipped_reason IS NULL AND ch.id <> %s", (cid,))]
    assert sorted(left) == ["first stranger", "second stranger"]
    assert [r[0] for r in conn.execute("SELECT body FROM messages WHERE chat_id = %s ORDER BY platform_message_id::int", (cid,))] == MINE
    assert _one(conn, "SELECT count(*) FROM chat_members cm JOIN chats ch ON ch.id = cm.chat_id WHERE ch.account IS NULL AND ch.platform_chat_id LIKE %s", f"{ARI}@%") == 2


@pytest.mark.parametrize("why, kept", [("three of both sides", 1), ("one number says otherwise", 2), ("only yours agree", 2), ("two agree", 2)])
def test_when_other_times_are_another_time_zones(conn, load, why, kept):
    """Three messages that differ, of both sides, and nothing that says otherwise. Else the old ones stay beside yours, and nothing is lost."""
    texts = MINE if why != "two agree" else MINE[:2]
    old = [{k: v for k, v in m.items() if k != "date_unixtime"} | {"date": (datetime.fromisoformat(m["date"]) + timedelta(hours=8)).isoformat()}
           for m in _msgs((ME, ARI), texts)]
    if why == "one number says otherwise":
        old[3]["date"] = (datetime.fromisoformat(old[3]["date"]) + timedelta(seconds=40)).isoformat()
    if why == "only yours agree":
        for i, m in enumerate(old):
            m["text"] = m["text"] if i % 2 == 0 else f"{m['text']}, another"
        old += [dict(m, id=5 + i, text=f"more {i}") for i, m in enumerate(old[:1] * 2)]
    load(_full(ME, _chat(ARI, old)))
    _as_before(conn)
    now = _msgs((ME, ARI), texts)
    now += [dict(now[0], id=m["id"], text=m["text"]) for m in old[4:]]
    load(_full(ME, _chat(ARI, now)))
    assert len(_stored(conn)) == kept and {m["text"] for m in (*old, *now)} == set(_counting(conn))


@pytest.mark.parametrize("edited", [None, "before"])
def test_an_accounts_own_import_keeps_its_text(conn, load, edited):
    """One with the same number, moment and sender but other words is no exact copy, and stays where it is."""
    was = "the later edit" if edited else "as it was"
    first = _msgs((ROBIN, ARI), [was, "hi"], edited=[0] if edited else None)
    load(_full(ME, _chat(KIM, [])))
    load(_full(ROBIN, _chat(ARI, first)))
    _as_before(conn)
    conn.execute("UPDATE chats SET skipped_reason = NULL")
    conn.commit()
    load(_full(ROBIN, _chat(ARI, _msgs((ROBIN, ARI), ["the newer export's", "hi"]))))
    assert _stored(conn) == {(ROBIN, OTHER): ["the newer export's", "hi"], ("?", None): [was]}


def test_an_older_export_takes_back_no_later_edit(conn, load, pull):
    """Nor is the chat made two. A newer one, or a pull, goes on to say what is right."""
    yours = _msgs((ME, ARI), [f"mine {i}" for i in range(1, 30)])
    now = [dict(yours[0], text="the later edit", edited="2026-12-01T00:00:00", edited_unixtime="1796083200"), *yours[1:]]
    pull(ME, {ARI: now})
    _as_before(conn)
    pull(ME, {ARI: now})
    for some in (yours, yours[:3]):
        load(_full(ME, _chat(ARI, some)))
        assert _stored(conn) == {(ME, None): [m["text"] for m in now]}
    later = [dict(now[0], text="the last edit", edited_unixtime="1796083300"), *now[1:]]
    load(_full(ME, _chat(ARI, later)))
    assert _stored(conn) == {(ME, None): [m["text"] for m in later]}


def test_an_edit_that_your_own_account_doesnt_have_moves_out_after_a_newer_export(conn, load):
    """An older one can't know of it, so the chat stays mixed until one can say it."""
    yours = _msgs((ME, ARI), ["mine 1", "mine 2"])
    was = [dict(yours[0], text="another's edit", edited="2026-12-01T00:00:00", edited_unixtime="1796083200"), yours[1]]
    load(_full(ME, _chat(ARI, was)))
    _as_before(conn)
    load(_full(ME, _chat(ARI, yours)))
    assert _counting(conn) == ["another's edit", "mine 2"]
    newer = [*yours, dict(yours[1], id=3, text="mine 3", date="2026-12-02T00:00:00", date_unixtime="1796169600")]
    load(_full(ME, _chat(ARI, newer)))
    assert _stored(conn) == {(ME, None): ["mine 1", "mine 2", "mine 3"], ("?", None): ["another's edit"]}


@pytest.mark.parametrize("since, says", [("before", "These 2 messages are from before 0.14.0. An import with the same messages can move them."),
                                         ("later", "Nothing says whose these 2 messages are. An import with the same messages can move them.")])
def test_the_chats_page_says_how_many_are_left(conn, load, client, since, says):
    load(_full(ME, _chat(ARI, [*mine["messages"], *_msgs((ROBIN, ARI), ["Robin's 50", "Robin's 51"], first=50, day=2)])))
    _as_before(conn)
    if since == "before":
        conn.execute("UPDATE chats SET created_at = '2026-01-01'")
        conn.commit()
    old = _one(conn, "SELECT id FROM chats")
    assert "from-before" not in client.get(f"/chats/{old}").text
    load(_full(ME, mine))
    assert says in client.get(f"/chats/{old}").text
    assert "from-before" not in client.get(f"/chats/{_chat_id(conn, ME)}").text


def test_what_is_left_of_a_group_that_is_too_large_is_left_out_too(conn, load):
    words = ["one", "two", "three", "four"]
    load(_full(ME, mine, _club(ME, 10, words=words)))
    _as_before(conn)
    for limit, counts in ((2, []), (50, sorted(words))):
        cfg.set_ui_setting(conn, "filters.group_size_limit", limit)
        conn.commit()
        if limit == 2:
            cfg.set_ui_setting(conn, "filters.group_size_limit", 50)
            conn.commit()
            load(_full(ME, _club(ME, 10, words=words[:3])))  # four is left
            assert _counting(conn, CLUB) == sorted(words)
            cfg.set_ui_setting(conn, "filters.group_size_limit", 2)
            conn.commit()
        load(_full(ME, _club(ME, 10, words=words[:3])) | {"again": limit})
        assert _counting(conn, CLUB) == counts


def test_a_large_group_of_two_strangers_counts_when_one_of_them_is_you(conn, load):
    load(_full(ME, mine))
    load(_full(ROBIN, _large()))
    load(_full(WORK, _large(), works))  # brings nothing new of it
    assert _counting(conn, LARGE) == []
    _yes(conn, WORK)
    assert _counting(conn, LARGE) == ["one", "three", "two"]


def test_a_pull_that_was_stopped_goes_on_where_it_was(conn, load, pull, monkeypatch):
    from tealeaves.importers import telegram_api
    load(_full(ME, _chat(ARI, [*mine["messages"], *_msgs((ROBIN, ARI), ["Robin's 50", "Robin's 51"], first=50, day=2)])))
    _as_before(conn)
    long, write = _msgs((ME, ARI), [f"mine {i}" for i in range(250)]), telegram_api._write_page
    long[:4] = mine["messages"]

    def stops(conn, base, page, *rest):
        write(conn, base, page, *rest)
        raise RuntimeError("stopped")
    with monkeypatch.context() as m:
        m.setattr(telegram_api, "_write_page", stops)
        with pytest.raises(RuntimeError):
            pull(ME, {ARI: long})
    assert pull(ME, {ARI: long})[1] == {ARI: 100}
    assert _stored(conn) == {(ME, None): [m["text"] for m in long], ("?", None): ["Robin's 50", "Robin's 51"]}


def _alike(ms, a, b, text):
    """The messages from a to b are of one second, one sender and alike, as an album is."""
    return [dict(m, **{k: ms[a][k] for k in ("date", "date_unixtime", "from", "from_id")}, text=text) if a <= i < b else m for i, m in enumerate(ms)]


@pytest.mark.parametrize("by", ["a pull", "an export"])
@pytest.mark.parametrize("text, n", [("", 2), ("ok", 3)])
def test_one_of_an_album_that_you_deleted_in_telegram_goes_on_to_count(conn, load, pull, by, text, n):
    full = _alike(_msgs((ME, ROBIN), [f"m{i}" for i in range(1, 11)]), 4, 4 + n, text)
    load(_full(ME, mine, _chat(CLUB, full, "private_group")))
    _as_before(conn)
    now = [m for m in full if m["id"] != 5]
    for again in range(2):
        pull(ME, {CLUB: now}) if by == "a pull" else load(_full(ME, _chat(CLUB, now, "private_group")) | {"again": again})
        assert _in_group(conn) == 10


@pytest.mark.parametrize("text, count", [("", 2), ("ok", 1)])
def test_a_picture_that_is_alone_in_its_second_in_both_is_no_copy(conn, load, before_accounts, text, count):
    """Two came in one second. One account deleted the first of them, the other the second. Words are taken for the same message."""
    club = _alike(_msgs((ME, ROBIN), ["a", "b", "c", "d"]), 1, 3, text)
    before_accounts(lambda: load(_full(WORK, works, _chat(CLUB, [dict(m, id=m["id"] + 500) for m in club if m["id"] != 2], "private_group"))))
    load(_full(ME, mine, _chat(CLUB, [m for m in club if m["id"] != 3], "private_group")))
    assert _in_group(conn) == 2 + count
    _yes(conn, WORK)
    assert _in_group(conn) == 2 + count


def test_nothing_is_taken_for_a_copy_where_another_account_has_more_alike(conn, load, before_accounts):
    """Robin's has two of a second, yours one: one of them can be a message that you don't have."""
    club = _alike(_msgs((ME, ROBIN), ["a", "b", "c", "d"]), 1, 3, "ok")
    before_accounts(lambda: load(_full(ROBIN, robins, _chat(CLUB, [dict(m, id=m["id"] + 500) for m in club], "private_group"))))
    load(_full(ME, mine, _chat(CLUB, [m for m in club if m["id"] != 3], "private_group")))
    assert _counting(conn, CLUB) == ["a", "d", "ok", "ok", "ok"]


def test_the_sender_has_to_be_the_same_too(conn, load):
    load(_full(ME, _chat(ARI, _msgs((ROBIN, ARI), ["same words"]))))
    _as_before(conn)
    load(_full(ME, _chat(ARI, [*_msgs((ME, ARI), ["same words"]), *_msgs((ME, ARI), ["mine"], first=2, day=1)])))
    assert _counting(conn) == ["mine", "same words", "same words"]


def test_a_service_line_of_another_account_hides_no_message_of_yours(conn, load_html):
    """An HTML export has no time for it, so only what it is says that the two are not the same."""
    yours = _msgs((ME, ARI), [f"mine {i}" for i in range(1, 9)])
    load_html(_chat(ARI, yours[:6]))
    conn.execute("""INSERT INTO messages (chat_id, platform_message_id, sent_at, body, media_type)
                    SELECT id, '7', (SELECT max(sent_at) FROM messages), 'pinned a message', 'service' FROM chats""")
    _as_before(conn)
    load_html(_chat(ARI, yours))
    assert _counting(conn, telegram_html.title_hash("Ari Lind")) == [*(f"mine {i}" for i in range(1, 9)), "pinned a message"]


def test_a_service_line_with_other_words_is_no_other_message(conn, load, pull, monkeypatch):
    """A pull has other words for a call than an export."""
    from tealeaves.importers import telegram_api
    now, real = _msgs((ME, ARI), [f"mine {i}" for i in range(1, 13)]), telegram_api._msg
    old = [{k: v for k, v in m.items() if k != "date_unixtime"} | {"date": (datetime.fromisoformat(m["date"]) + timedelta(hours=8)).isoformat()} for m in now]
    old[9] |= {"type": "service", "action": "phone_call", "actor": old[9]["from"], "actor_id": old[9]["from_id"], "text": ""}
    load(_full(ME, _chat(ARI, old)))
    _as_before(conn)

    def msg(m):
        got = real(m)
        if got.platform_message_id == "10":
            got.media_type, got.body = "service", "MessageActionPhoneCall"
        return got
    monkeypatch.setattr(telegram_api, "_msg", msg)
    pull(ME, {ARI: now})
    assert len(_stored(conn)) == 1


def test_a_pull_misses_nothing_after_an_export_that_doesnt_say_whose_it_is(conn, load, pull):
    """It brought some that the last pull didn't have yet, and there are others between them."""
    yours = _msgs((ME, ARI), [f"mine {i}" for i in range(1, 46)])
    for m in yours[38:41]:
        m |= {"from": NAMES[ARI], "from_id": f"user{ARI}"}
    pull(ME, {ARI: yours[:33]})
    assert load(_chat(ARI, yours[38:41]))["report"]["unsure"]
    pull(ME, {ARI: yours})
    assert _counting(conn) == sorted(m["text"] for m in yours)


def test_what_is_left_and_kept_out_stops_no_other_account(conn, load):
    load(_full(ME, _chat(ARI, [*mine["messages"], *_msgs((ROBIN, ARI), ["Robin's 50", "Robin's 51"], first=50, day=2)])))
    _as_before(conn)
    load(_full(ME, mine) | {"again": 1})
    chats.keep_out(conn, _one(conn, "SELECT id FROM chats WHERE account IS NULL"))
    conn.commit()
    _signed_in(conn, WORK)
    load(_full(WORK, works))
    assert _counting(conn) == sorted([*MINE, *WORKS])


def test_the_size_that_you_confirm_is_also_that_of_what_is_left(conn, load, client):
    words = ["one", "two", "three", "four"]
    load(_full(ME, mine, _club(ME, 10, words=words)))
    _as_before(conn)
    load(_full(ME, _club(ME, 10, words=words[:3])))  # four is left
    cfg.set_ui_setting(conn, "filters.group_size_limit", 2)
    conn.commit()
    load(_full(ME, _club(ME, 10, words=words[:3])) | {"again": 1})
    assert _counting(conn, CLUB) == []
    client.post(f"/chats/{_chat_id(conn, ME, CLUB)}/confirm-size", data={"members": 2})
    assert _counting(conn, CLUB) == sorted(words)


def _jobs(conn):
    """The jobs that wait, as the worker runs them"""
    for jid, scope in conn.execute("SELECT id, scope FROM jobs WHERE type = 'post_import' AND status = 'pending' ORDER BY id").fetchall():
        worker.h_post_import(conn, cfg.Config.load(conn), jid, scope)
        conn.execute("DELETE FROM jobs WHERE id = %s", (jid,))
    conn.commit()


def test_conversations_are_grouped_again_where_messages_left(conn, load):
    """Your copy goes, Work's counts from then on, and takes out of the chat from before what was left there."""
    words = ["one", "two", "three", "four"]
    load(_full(ME, mine, _club(ME, 10, words=words)))
    _as_before(conn)
    load(_full(WORK, works, _club(WORK, 500, words=words)))
    load(_full(ME, _club(ME, 10, words=words[:3])) | {"again": 1})
    _yes(conn, WORK)
    _jobs(conn)
    chats.delete(conn, _chat_id(conn, ME, CLUB), keep_out=False)
    conn.commit()
    _jobs(conn)
    assert _counting(conn, CLUB) == sorted(words)
    assert _one(conn, "SELECT count(*) FROM chats ch WHERE account IS NULL AND NOT EXISTS (SELECT 1 FROM messages WHERE chat_id = ch.id)") == 0
    assert conn.execute("""SELECT s.id FROM sessions s WHERE message_count <> (
        SELECT count(*) FROM messages WHERE chat_id = s.chat_id AND sent_at BETWEEN s.started_at AND s.ended_at)""").fetchall() == []


def test_an_import_says_how_many_are_new(conn, load, before_accounts):
    club = _alike(_msgs((ME, ROBIN), [f"m{i}" for i in range(1, 7)]), 2, 5, "ok")
    before_accounts(lambda: load(_full(ROBIN, robins, _chat(CLUB, [dict(m, id=m["id"] + 500) for m in club], "private_group"))))
    for part in (club[:3], club):
        assert load(_full(ME, mine, _chat(CLUB, part, "private_group")))["messages_new"] >= 0


@pytest.mark.parametrize("updated", [False, True])
def test_another_account_that_signs_in_reads_a_large_group_from_the_start(conn, pull, updated):
    """Who joined earlier has more of it than who was signed in before."""
    from tealeaves.telegram_account import DbStore
    whole = _large([f"m{i}" for i in range(1, 21)], (KIM, ARI))["messages"]
    for account, messages in ((WORK, whole[10:]), (ME, whole)):
        DbStore(conn).save(user_id=account)
        conn.commit()
        pull(account, {LARGE: messages})
        if updated and account == WORK:
            conn.execute("UPDATE chats SET account = NULL, pulled_to = NULL, mixed = true, shared_numbers = false")
            conn.commit()
    assert len(_counting(conn, LARGE)) == 20


def test_a_pull_reads_what_the_setting_no_longer_leaves_out(conn, pull):
    yours = _msgs((ME, ARI), [f"mine {i}" for i in range(1, 31)])
    for start, n in (("2026-12-01", 0), ("", 30)):
        cfg.set_ui_setting(conn, "filters.history_from", start)
        conn.commit()
        pull(ME, {ARI: yours})
        assert len(_counting(conn)) == n


@pytest.mark.parametrize("page", ["keep both out", "let yours in"])
def test_a_page_and_an_import_of_the_same_chats_wait_for_each_other(conn, load, monkeypatch, page):
    """Messages can go from one of them to another: the import holds them all, as the page does."""
    load(_full(ME, _chat(ARI, [*mine["messages"], *_msgs((ROBIN, ARI), ["Robin's 50", "Robin's 51"], first=50, day=2)])))
    _as_before(conn)
    load(_full(ME, mine) | {"again": 1})
    yours, left = _chat_id(conn, ME), _one(conn, "SELECT id FROM chats WHERE account IS NULL")
    failed, real = [], chat_accounts.take_out

    def press():
        with db.connect() as other:
            try:
                chats.keep_out_all(other, [yours, left]) if page == "keep both out" else chats.let_in_all(other, [yours])
                other.commit()
            except Exception as e:
                failed.append(e)
    pressed = threading.Thread(target=press)

    def slow(c, *rest):
        if c is conn and not pressed.ident:
            pressed.start()
            pressed.join(0.5)  # it waits for the import
        return real(c, *rest)
    monkeypatch.setattr(chat_accounts, "take_out", slow)
    load(_full(ME, _chat(ARI, [*mine["messages"], *_msgs((ME, ARI), ["x"], first=49, day=2), *_msgs((ROBIN, ARI), ["Robin's 50"], first=50, day=2)])))
    pressed.join(20)
    assert pressed.ident and not failed


def test_your_copy_doesnt_count_in_what_your_second_account_has_emptied(conn, load):
    """The old chat goes with the next job. An import can come before that."""
    load(_full(ME, mine, _club(ME, 10)))
    _as_before(conn)
    load(_full(WORK, works, _club(WORK, 500)))
    _yes(conn, WORK)
    load(_full(ME, _club(ME, 10)))
    assert _counting(conn, CLUB) == ["one", "three", "two"]


def test_a_pull_reads_what_someone_elses_kept_out_of_the_old_chat(conn, load, pull):
    """Robin's took two numbers there. Once they are gone it looks like yours alone, with two missing."""
    yours = _msgs((ME, ARI), [f"mine {i}" for i in range(1, 9)])
    robins_too = _msgs((ROBIN, ARI), ["Robin's 5", "Robin's 6"], first=5, day=4)
    load(_full(ME, _chat(ARI, [*yours[:4], *robins_too, *yours[6:]])))
    _as_before(conn)
    conn.execute("UPDATE chats SET pulled_to = 8")
    load(_full(ROBIN, _chat(ARI, robins_too)))
    pull(ME, {ARI: yours})
    assert _counting(conn) == [m["text"] for m in yours]


def test_no_shift_in_time_where_one_message_says_otherwise():
    def pairs(*shifts):
        return [chat_accounts.Pair(str(i), s, True, False, True, f"text {i}", 1 + i % 2, False) for i, s in enumerate(shifts)]
    assert chat_accounts._zones(pairs(28800, 28800, 28800, 0), 2) == {0, 28800}
    assert chat_accounts._zones(pairs(28800, 28800, 28800, 28840), 2) == {0}


def test_one_of_an_album_stays_also_when_you_let_the_group_in_again(conn, load):
    full = _alike(_msgs((ME, ROBIN), [f"m{i}" for i in range(1, 11)]), 4, 6, "ok")
    load(_full(ME, mine, _chat(CLUB, full, "private_group")))
    _as_before(conn)
    load(_full(ME, _chat(CLUB, [m for m in full if m["id"] != 5], "private_group")))
    cid = _chat_id(conn, ME, CLUB)
    chats.keep_out_all(conn, [cid])
    chats.let_in_all(conn, [cid])
    conn.commit()
    assert _in_group(conn) == 10


def test_one_of_an_album_stays_where_the_others_number_was_taken(conn, load, before_accounts):
    """Nothing says whether it is yours or the same as the other one, which came under another number."""
    full = _alike(_msgs((ME, ROBIN), [f"m{i}" for i in range(1, 11)]), 4, 6, "ok")
    before_accounts(lambda: load(_full(WORK, works, _chat(CLUB, _msgs((WORK,), ["from Work's copy"], first=6, day=5), "private_group"))))
    before_accounts(lambda: load(_full(ME, mine, _chat(CLUB, full, "private_group"))))
    load(_full(ME, _chat(CLUB, [m for m in full if m["id"] != 5], "private_group")))
    assert _counting(conn, CLUB).count("ok") == 2


def test_a_pull_reads_what_your_second_accounts_kept_out_of_the_old_chat(conn, load, pull, before_accounts):
    """Nothing in it shows that two accounts are in there, as both are you."""
    yours = _msgs((ME, ARI), [f"mine {i}" for i in range(1, 9)])
    at_work = [dict(m, text=f"work {m['id']}", date_unixtime=str(int(m["date_unixtime"]) + 7), **{"from": NAMES[w], "from_id": f"user{w}"})
               for m, w in zip(yours[4:6], (WORK, ARI))]
    load(_full(WORK, _chat(KIM, _msgs((WORK, KIM), ["hi Kim"]))))
    _yes(conn, WORK)
    before_accounts(lambda: load(_full(WORK, _chat(ARI, at_work))))
    before_accounts(lambda: load(_full(ME, _chat(ARI, yours))))
    load(_full(ME, _chat(ARI, yours[:3])))
    for _ in range(2):
        pull(ME, {ARI: yours})
    assert {m["text"] for m in yours} <= set(_counting(conn))


def test_a_group_that_you_keep_out_stays_out_whoever_brings_it(conn, load):
    load(_full(ME, mine, _club(ME, 10)))
    chats.keep_out(conn, _chat_id(conn, ME, CLUB))
    conn.commit()
    load(_club(ROBIN, 500))
    assert _counting(conn, CLUB) == []


def test_a_later_part_of_a_group_doesnt_count_twice_once_yours_has_it(conn, load, pull):
    """Nothing says whose the part is, and it has no moment in common with yours."""
    words = ["one", "two", "three", "four", "five"]
    load(_full(ME, mine, _club(ME, 10, words=words[:3])))
    robins_ = _club(ROBIN, 500, words=words)
    for _ in range(2):
        load(robins_ | {"messages": robins_["messages"][3:], "n": _})
        load(robins_ | {"n": _})
    assert sorted(r[0] for r in conn.execute("SELECT body FROM messages m JOIN chats ch ON ch.id = m.chat_id WHERE kind = 'group'")) == sorted(words)
    assert _one(conn, "SELECT count(*) FROM chats WHERE kind = 'group'") == 2
    pull(ME, {CLUB: _club(ME, 10, words=words)["messages"]})
    assert _counting(conn, CLUB) == sorted(words)


def test_an_export_of_a_group_that_is_here_leaves_no_empty_chat(conn, load):
    load(_full(ME, mine, _club(ME, 10)))
    for n in range(2):
        assert load(_club(ROBIN, 500) | {"n": n})["messages_new"] == 0
    assert _one(conn, "SELECT count(*) FROM chats WHERE kind = 'group'") == 1


def test_another_accounts_album_with_almost_the_same_numbers_keeps_none_of_yours_out(conn, load, before_accounts):
    full = _alike(_msgs((ME, ROBIN), [f"m{i}" for i in range(1, 9)]), 4, 6, "ok")  # yours are 5 and 6, Robin's 6 and 7
    before_accounts(lambda: load(_full(ROBIN, robins, _chat(CLUB, [dict(m, id=m["id"] + 1) for m in full[4:6]], "private_group"))))
    for part in (full[:6], full):
        load(_full(ME, mine, _chat(CLUB, part, "private_group")))
    assert {m["text"] for m in full} <= set(_counting(conn, CLUB))


def test_two_albums_stay_as_one_does(conn, load, before_accounts):
    full = _alike(_alike(_msgs((ME, ROBIN), [f"m{i}" for i in range(1, 21)]), 4, 6, "ok"), 14, 16, "fine")
    at_work = [dict(m, id=n) for m, n in zip(_msgs((WORK,), ["work a", "work b"], day=5), (6, 16))]
    before_accounts(lambda: load(_full(WORK, works, _chat(CLUB, at_work, "private_group"))))
    before_accounts(lambda: load(_full(ME, mine, _chat(CLUB, full, "private_group"))))
    load(_full(ME, _chat(CLUB, [m for m in full if m["id"] not in (5, 15)], "private_group")))
    got = _counting(conn, CLUB)
    assert got.count("ok") == got.count("fine") == 2


def test_a_first_pull_fills_what_two_exports_left_out(conn, load, pull):
    yours = _msgs((ME, ARI), [f"mine {i}" for i in range(1, 46)])
    load(_full(ME, _chat(ARI, yours[:30])))
    load(_full(ME, _chat(ARI, yours[37:41])))
    _as_before(conn)
    pull(ME, {ARI: yours})
    assert _counting(conn) == sorted(m["text"] for m in yours)


def _beside(conn, monkeypatch, during, other, step):
    """step, and other on a connection of its own, begun when step is at `during`"""
    failed, real = [], getattr(chat_accounts, during)

    def run():
        with db.connect() as o:
            try:
                other(o)
                o.commit()
            except Exception as e:
                failed.append(e)
    beside = threading.Thread(target=run)

    def slow(c, *rest):
        if during == "move_out":
            out = real(c, *rest)
        if c is conn and not beside.ident:
            beside.start()
            beside.join(0.7)
        return out if during == "move_out" else real(c, *rest)
    monkeypatch.setattr(chat_accounts, during, slow)
    step()
    beside.join(20)
    assert beside.ident and not beside.is_alive() and not failed


@pytest.mark.parametrize("into", ["an export that doesn't say whose", "what moves out"])
def test_the_job_that_takes_an_empty_chat_away_waits_for_an_import(conn, load, before_accounts, monkeypatch, into):
    if into == "what moves out":
        part = [*mine["messages"], *_msgs((ROBIN, ARI), ["Robin's 50"], first=50, day=2)]
        load(_full(ME, _chat(ARI, part)))
        _as_before(conn)
        load(_full(ME, mine) | {"n": 1})
        load(_chat(ARI, _msgs((ARI,), ["strange 60"], first=60, day=4)))
        load(_full(ME, _chat(ARI, part)) | {"n": 2})
        new, want = _full(ME, _chat(ARI, [*mine["messages"], *_msgs((ME,), ["my 60"], first=60, day=5)])), {"strange 60", "my 60"}
    else:
        before_accounts(lambda: load(_full(WORK, works)))
        load(_full(ME, _chat(KIM, _msgs((ME, KIM), ["hi"]))))
        load(_full(WORK, works) | {"n": 1})
        _yes(conn, WORK)
        new, want = _chat(ARI, _msgs((ARI,), ["later 1", "later 2"], first=70, day=9)), {"later 1", "later 2"}
    empty = _one(conn, "SELECT id FROM chats ch WHERE mixed AND account IS NULL AND NOT EXISTS (SELECT 1 FROM messages WHERE chat_id = ch.id)")
    _beside(conn, monkeypatch, "move_out" if into == "what moves out" else "take_out",
            lambda o: worker.h_post_import(o, cfg.Config.load(o), 0, {"chat_ids": [empty]}), lambda: load(new))
    assert want <= set(_counting(conn))


def test_conversations_are_grouped_while_your_export_gets_its_own_chat(conn, load, monkeypatch):
    """The old chat gets another id then, and what refers to it waits for that."""
    load(_full(ME, _chat(ARI, [*mine["messages"], *_msgs((ROBIN, ARI), ["Robin's 50", "Robin's 51"], first=50, day=2)])))
    _as_before(conn)
    old = _one(conn, "SELECT id FROM chats")
    _jobs(conn)
    conn.execute("INSERT INTO messages (chat_id, platform_message_id, sent_at, body) VALUES (%s, '52', '2026-11-20 10:00+00', 'new')", (old,))
    conn.commit()
    _beside(conn, monkeypatch, "take_out", lambda o: worker.h_post_import(o, cfg.Config.load(o), 0, {"chat_ids": [old]}), lambda: load(_full(ME, mine)))


# ---------------------------------------------------------------- what the third look found

def _album(ms, *starts, n=2):
    for a in starts:
        ms = _alike(ms, a, a + n, "")
    return ms


def test_a_first_pull_goes_on_in_a_small_group_with_albums(conn, load, pull):
    """It looks up some of the numbers. Another picture of an album that it didn't ask for is no sign of another account."""
    full = _album(_msgs((ME, ROBIN), [f"m{i}" for i in range(1, 401)]), *range(5, 400, 10), n=3)
    load(_full(ME, mine, _chat(CLUB, full[:390], "private_group")))
    _as_before(conn)
    cfg.set_state(conn, "telegram_pulled_as", own_accounts.handle(conn, f"user{ME}"))  # as the update notes it
    cid = _one(conn, "SELECT id FROM chats WHERE platform_chat_id = %s", str(CLUB))
    looked, read, _ = pull(ME, {CLUB: full})
    assert len(looked) < 100 and read[CLUB] >= 380 and _chat_id(conn, ME, CLUB) == cid and _in_group(conn) == 400


def test_a_picture_that_you_deleted_in_telegram_stays_where_an_album_is_on_two_pages(conn, load, pull):
    """55 of one second, from 72 to 126. A pull stores 100 messages at a time."""
    full = _album(_msgs((ME, ROBIN), [f"m{i}" for i in range(1, 131)]), 71, n=55)
    load(_full(ME, mine, _chat(CLUB, [*full, *_msgs((WORK,), ["from Work's copy"], first=500, day=5)], "private_group")))
    _as_before(conn)
    _signed_in(conn, ME)
    conn.execute("UPDATE messages SET sent_at = sent_at + interval '9 days' WHERE platform_message_id = '3'")  # so yours gets a chat of its own
    now = [m for m in full if m["id"] != 126]
    for _ in range(2):
        pull(ME, {CLUB: now})
        assert _one(conn, """SELECT count(*) FROM messages m JOIN chats ch ON ch.id = m.chat_id
                             WHERE ch.kind = 'group' AND ch.skipped_reason IS NULL AND m.body IS NULL""") == 55


@pytest.mark.parametrize("more", [0, 3])
def test_words_of_another_account_never_take_the_place_of_yours(conn, load, before_accounts, more):
    """Before, Robin's edited 12 took the place of the text of yours. Where nothing else of Robin's is there, only an export from after that
    edit can say that it isn't yours."""
    yours = _msgs((ME, ARI), [f"m{i}" for i in range(5, 15)], first=5, day=3)
    robins_ = _msgs((ROBIN, ARI), [f"r{i}" for i in range(10, 13 + more)], first=10, day=1, edited=[2])[2:]
    load(_full(ME, _chat(KIM, [])))
    before_accounts(lambda: load(_full(ME, _chat(ARI, yours[5:9]))))
    before_accounts(lambda: load(_full(ROBIN, _chat(ARI, robins_))))
    assert _counting(conn)[:4] == ["m10", "m11", "m13", "r12"]
    if not more:
        load(_full(ME, _chat(ARI, yours)))
        assert _stored(conn) == {(ME, None): [m["text"] if m["id"] != 12 else "r12" for m in yours]}
        yours.append(dict(yours[-1], id=99, text="later", date="2026-12-02T00:00:00", date_unixtime="1796169600"))
    for n in range(2):
        load(_full(ME, _chat(ARI, yours)) | {"n": n})
        assert _stored(conn) == {(ME, None): [m["text"] for m in yours], ("?", None): [m["text"] for m in robins_ if m["id"] != 13]}


def test_an_edited_message_counts_once_whatever_comes_first(conn, load, before_accounts):
    yours = _msgs((ME, ARI), MINE)
    now = [dict(yours[0], text="my first, corrected", edited="2026-12-01T00:00:00", edited_unixtime="1796083200"), *yours[1:]]
    load(_full(ME, _chat(KIM, [])))
    before_accounts(lambda: load(_full(ME, _chat(ARI, now))))
    load(_full(ME, _chat(ARI, yours)))
    assert _stored(conn) == {(ME, None): [m["text"] for m in now]}
    load(_full(ME, _chat(ARI, now)) | {"again": 1})
    assert _stored(conn) == {(ME, None): [m["text"] for m in now]}


@pytest.mark.parametrize("same", [False, True])
def test_two_html_groups_with_one_title_both_count_unless_they_are_the_same(conn, load_html, same):
    """An HTML export has no id for a group. Two accounts of yours can each have another one called Family."""
    both = (NAMES[ME], NAMES[WORK])
    home, office = (_msgs((who, KIM), [f"{w} one", f"{w} two"], first=n, day=d) for who, w, n, d in ((ME, "home", 10, 0), (WORK, "office", 70, 3)))
    if same:
        office = [dict(m, id=m["id"] + 90) for m in home] + office
    load_html(_chat(ARI, mine["messages"]), _chat(CLUB, home, name="Family"), names=both)
    load_html(_chat(ARI, works["messages"]), _chat(CLUB, office, name="Family"), names=both)
    counts = {r[0] for r in conn.execute("""SELECT m.body FROM messages m JOIN chats ch ON ch.id = m.chat_id
                                            WHERE ch.title = 'Family' AND ch.skipped_reason IS NULL""")}
    assert counts == ({"home one", "home two"} if same else {"home one", "home two", "office one", "office two"})


def _two_copies(load, before_accounts, theirs, ours):
    """A group from before, with the copy of Robin's account, and then an export of yours. Each is {number: text}, all of one second."""
    def club(words):
        one = _msgs((KIM,), ["x"])[0]
        return _chat(CLUB, [*_msgs((ROBIN, KIM), ["before", "it"], first=min(words) - 2, day=-1), *(dict(one, id=n, text=t) for n, t in words.items())], "private_group")
    load(_full(ME, mine))
    before_accounts(lambda: load(_full(ROBIN, robins, club(theirs))))
    load(_full(ME, mine, club(ours)) | {"n": 1})


@pytest.mark.parametrize("theirs, ours, left", [
    ({500: "", 501: ""}, {11: "", 12: ""}, 4),      # of three pictures each can have deleted another one
    ({500: ""}, {11: "", 12: ""}, 3),
    ({500: "", 501: ""}, {11: ""}, 3),
    ({500: "ok"}, {11: "ok"}, 1),                   # nothing says that there was more than one
    ({61: "ok"}, {11: "ok"}, 1),
    ({26: "ok"}, {11: "ok"}, 2)])                   # one account can have both numbers in a second
def test_messages_that_are_alike_in_one_second_stay_where_they_can_be_two(conn, load, before_accounts, theirs, ours, left):
    _two_copies(load, before_accounts, theirs, ours)
    assert _one(conn, """SELECT count(*) FROM messages m JOIN chats ch ON ch.id = m.chat_id WHERE ch.kind = 'group' AND ch.skipped_reason IS NULL
                           AND coalesce(m.body, 'ok') = 'ok'""") == left


def test_one_that_stayed_isnt_taken_when_you_let_the_group_in_again(conn, load):
    """Nothing but its number, 40 from the one that is left here, said that it can be another one."""
    full = _alike(_msgs((ME, ROBIN), [f"m{i}" for i in range(1, 51)]), 4, 50, "ok")
    full = [m for m in full if m["id"] in (1, 2, 3, 5, 45)]
    load(_full(ME, mine, _chat(CLUB, full, "private_group")))
    _as_before(conn)
    load(_full(ME, _chat(CLUB, [m for m in full if m["id"] != 45], "private_group")))
    cid = _chat_id(conn, ME, CLUB)
    chats.keep_out_all(conn, [cid])
    chats.let_in_all(conn, [cid])
    conn.commit()
    assert _in_group(conn) == 5


def test_an_import_that_gives_your_chat_its_id_waits_for_nobody_in_a_circle(conn, load, monkeypatch):
    """Another import adds someone whom this one meets too, and ends with the index of words."""
    load(_full(ME, _chat(ARI, [*mine["messages"], *_msgs((ROBIN, ARI), ["Robin's 50"], first=50, day=2)])))
    _as_before(conn)
    _beside(conn, monkeypatch, "move_out", _adds_kim, lambda: load(_full(ME, _chat(ARI, [*mine["messages"], *_msgs((KIM,), ["hi"], first=60, day=3)]))))
    assert _one(conn, "SELECT h.platform_user_id FROM chats ch JOIN handles h ON h.id = ch.account WHERE ch.platform_chat_id = %s", str(ARI)) == f"user{ME}"


def test_the_size_of_someone_elses_group_says_nothing_about_what_is_left_of_yours(conn, load, client):
    words = ["one", "two", "three", "four"]
    load(_full(ME, mine, _club(ME, 10, words=words)))
    _as_before(conn)
    load(_full(ROBIN, robins, _club(ROBIN, 500, words=["other", "words"])))
    client.post(f"/chats/{_chat_id(conn, ROBIN, CLUB)}/confirm-size", data={"members": 900})
    assert _counting(conn, CLUB) == sorted(words)


def _updates(conn):
    """As migration 066 leaves it."""
    conn.execute("UPDATE chats SET account = NULL, pulled_to = NULL, mixed = true, shared_numbers = false")
    conn.execute("DELETE FROM settings WHERE key = 'state.telegram_pulled_as'")
    sql = (Path(db.__file__).parent / "migrations" / "066_chats_by_account.sql").read_text()
    conn.execute(sql[sql.index("INSERT INTO settings"):sql.index("-- The stored chat that Telegram")])
    conn.commit()


def test_the_update_notes_whose_the_last_pull_was(conn, load, pull):
    """Else the first pull after it would read every large group from the start."""
    large = _large([f"m{i}" for i in range(1, 21)], (KIM, ARI))["messages"]
    _signed_in(conn, ME)
    conn.execute("UPDATE telegram_account SET logged_in_at = %s", (START,))
    pull(ME, {LARGE: large})
    _updates(conn)
    assert pull(ME, {LARGE: large})[1] == {LARGE: 20}


@pytest.mark.parametrize("cut", ["at the page's end", "by a wait", "not at all"])
def test_an_album_isnt_cut_while_nothing_says_how_many_there_were(conn, load, before_accounts, pull, monkeypatch, cut):
    """Pictures 100 to 102. You deleted the second in Telegram, and the only copy of it has another account's number. A page has 100."""
    from tealeaves.importers import telegram_api
    at = 99 if cut == "at the page's end" else 50
    full = _album(_msgs((ME, ROBIN), [f"m{i}" for i in range(1, 131)]), at, n=3)
    before_accounts(lambda: load(_full(ROBIN, robins, _chat(CLUB, [dict(full[at + 1], id=5000)], "private_group"))))
    load(_full(ME, mine))
    if cut == "by a wait":
        from telethon.errors import FloodWaitError
        waited, message = [], telegram_api._msg

        def waits(m):
            if m.id == at + 3 and not waited:
                waited.append(m.id)
                raise FloodWaitError(request=None, capture=0)
            return message(m)
        monkeypatch.setattr(telegram_api, "_msg", waits)
    pull(ME, {CLUB: [m for m in full if m["id"] != at + 2]})
    assert _one(conn, """SELECT count(*) FROM messages m JOIN chats ch ON ch.id = m.chat_id
                         WHERE ch.kind = 'group' AND ch.skipped_reason IS NULL AND m.body IS NULL""") == 3


def _adds_kim(o):
    """Another import adds someone, and ends with the index of words."""
    chats.hold_people(o)
    pid = o.execute("INSERT INTO persons (display_name) VALUES ('Kim Sato') RETURNING id").fetchone()[0]
    o.execute("INSERT INTO handles (person_id, platform, platform_user_id) VALUES (%s, 'telegram', %s)", (pid, f"user{KIM}"))
    chats.hold_words(o)


def test_an_import_whose_chat_counts_from_now_on_waits_for_nobody_in_a_circle(conn, load, monkeypatch):
    """What the other chats from before have of it is taken out at its end, as that takes the index of words."""
    club = _chat(CLUB, _msgs((ME, ROBIN, ARI), ["one", "two", "three", "four", "five"], first=10), "private_group")
    load(_full(ME, mine, club | {"messages": club["messages"][:3]}))
    _as_before(conn)
    load(club | {"messages": club["messages"][3:]})
    load(club | {"n": 2})
    yours = club | {"messages": club["messages"] + _msgs((KIM,), ["hi"], first=60, day=3)}
    _beside(conn, monkeypatch, "move_out", _adds_kim, lambda: load(_full(ME, yours)))
    assert _counting(conn, CLUB) == sorted(["one", "two", "three", "four", "five", "hi"])


def _second_of_yours(conn, load, messages):
    """A group from before, your copy of it without the last one, and your second account's with other numbers."""
    load(_full(WORK, _chat(KIM, _msgs((WORK, KIM), ["hi Kim"]))))
    load(_full(ME, mine, _chat(CLUB, messages, "private_group")))
    conn.execute("UPDATE chats SET account = NULL, mixed = true WHERE platform_chat_id = %s", (str(CLUB),))
    conn.commit()
    load(_full(ME, _chat(CLUB, messages[:-1], "private_group")))


def test_one_that_stayed_isnt_taken_after_your_other_copy_goes(conn, load):
    full = _alike(_msgs((ME, ROBIN), [f"m{i}" for i in range(1, 51)]), 4, 50, "ok")
    full = [m for m in full if m["id"] in (1, 2, 3, 5, 45)]
    _second_of_yours(conn, load, full)
    load(_full(WORK, _chat(CLUB, [dict(m, id=m["id"] + 900) for m in full[:3]], "private_group")))
    _yes(conn, WORK)
    yours, works_ = _chat_id(conn, ME, CLUB), _chat_id(conn, WORK, CLUB)
    for choose, cid in ((chats.keep_out_all, yours), (chats.keep_out_all, works_), (chats.let_in_all, works_), (chats.let_in_all, yours)):
        choose(conn, [cid])
        conn.commit()
    chats.delete(conn, works_, keep_out=False)
    conn.commit()
    assert _counting(conn, CLUB).count("ok") == 2


@pytest.mark.parametrize("how", ["allowed again", "its size"])
def test_a_copy_that_begins_to_count_leaves_nothing_twice(conn, load, client, how):
    words = ["one", "three", "two"]
    _second_of_yours(conn, load, [_club(ME, 10, words=words)["messages"][i] for i in (0, 1, 2)])
    load(_full(WORK, _club(WORK, 500, words=words)))
    yours, works_ = _chat_id(conn, ME, CLUB), _chat_id(conn, WORK, CLUB)
    if how == "its size":
        client.post(f"/chats/{works_}/confirm-size", data={"members": 900})
    _yes(conn, WORK)
    chats.keep_out_all(conn, [yours])
    if how == "allowed again":
        chats.keep_out_all(conn, [works_])
        chats.let_in_all(conn, [works_])
    conn.commit()
    if how == "its size":
        client.post(f"/chats/{works_}/confirm-size", data={"members": 9})
    assert _counting(conn, CLUB) == words


def test_a_deleted_html_group_doesnt_stop_another_one_with_its_title(conn, load_html):
    both = (NAMES[ME], NAMES[WORK])
    office = _msgs((WORK, KIM), ["office one", "office two", "office three"], first=70, day=3)
    load_html(_chat(ARI, mine["messages"]), _chat(CLUB, _msgs((ME, KIM), ["home one", "home two"], first=10), name="Family"), names=both)
    load_html(_chat(ARI, works["messages"]), _chat(CLUB, office[:2], name="Family"), names=both)
    chats.delete(conn, _one(conn, "SELECT chat_id FROM messages WHERE body = 'home one'"))
    conn.commit()
    load_html(_chat(ARI, works["messages"]), _chat(CLUB, office, name="Family"), names=both)
    assert _one(conn, "SELECT count(*) FROM messages WHERE body = 'office three'") == 1


def test_a_pull_that_looked_up_nothing_doesnt_say_what_telegram_has(conn, load, pull, monkeypatch):
    """One that is stopped before its first page has made room for your own chat, which has nothing to look up yet."""
    from tealeaves.importers import telegram_api
    load(_full(ME, _chat(ARI, [*mine["messages"], *_msgs((ROBIN, ARI), ["Robin's 50"], first=50, day=2)])))
    _as_before(conn)

    def stops(*_a):
        raise RuntimeError("stopped")
    with monkeypatch.context() as m:
        m.setattr(telegram_api, "_write_page", stops)
        with pytest.raises(RuntimeError):
            pull(ME, {ARI: mine["messages"]})
    conn.rollback()
    assert not pull(ME, {ARI: mine["messages"]})[2]["beside"] and _counting(conn) == sorted([*MINE, "Robin's 50"])


def test_an_account_that_signed_in_and_never_pulled_reads_a_large_group_from_the_start(conn, load, pull):
    large = _large([f"m{i}" for i in range(1, 31)], (KIM, ARI))["messages"]
    _signed_in(conn, WORK)
    pull(WORK, {LARGE: large[10:20]})
    load(_full(ME, mine))
    _signed_in(conn, ME)
    _updates(conn)
    assert pull(ME, {LARGE: large})[1] == {LARGE: 0}
