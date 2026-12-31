"""Two accounts number their messages with the same contact on their own, so each account's chat stays apart (#668). Invented
names only. Needs DATABASE_URL (see conftest.py).
"""
import asyncio
import difflib
import json
import os
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from cryptography.fernet import Fernet

from tealeaves import chat_accounts, chats, config as cfg, own_accounts, people_actions, people_merge, worker
from tealeaves.importers import telegram_desktop, telegram_html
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
    """{(account, why it doesn't count): its texts} of the chats with this Telegram id, and that none is there twice."""
    rows = conn.execute(
        """SELECT coalesce(nullif(replace(h.platform_user_id, 'user', ''), ''), '?'), ch.skipped_reason,
                  array_remove(array_agg(m.body ORDER BY m.platform_message_id::int), NULL)
           FROM chats ch LEFT JOIN handles h ON h.id = ch.account LEFT JOIN messages m ON m.chat_id = ch.id
           WHERE split_part(ch.platform_chat_id, '@', 1) = %s AND ch.deleted_at IS NULL GROUP BY ch.id, 1, 2""", (str(base),)).fetchall()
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
    """Also where a chat was taken for another: only the contact wrote, and the numbers don't meet."""
    load(_full(ME, mine))
    load(_chat(ARI, _msgs((ARI,), ["only Ari"], first=50, day=3)))
    assert _stored(conn) == {(ME, None): [*MINE, "only Ari"]}
    load(_full(ME, _chat(ARI, [*mine["messages"], *_msgs((ARI,), ["something else"], first=50, day=4, edited=[0])])))
    assert _stored(conn) == {(ME, None): [*MINE, "only Ari"]}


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
    assert "Nothing says whose account 1 of them is from, so its messages went into the chat that was here already" in page


# ---------------------------------------------------------------- chats from before

def _as_before(conn):
    """As an update leaves them: no chat has its account, and each id is Telegram's."""
    conn.execute("UPDATE chats SET account = NULL")
    conn.commit()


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
    load(_full(ME, mine))
    cid = _chat_id(conn, ME)
    conn.execute("DELETE FROM messages WHERE platform_message_id = '3'")
    conn.execute("""INSERT INTO messages (chat_id, platform_message_id, sender_person_id, sent_at, body)
                    SELECT %s, n, %s, %s, 'Robin in the middle' FROM unnest('{3,40}'::text[]) n""",
                 (cid, _person(conn, ARI), START + timedelta(days=1, seconds=7)))
    _as_before(conn)
    load(_full(ME, mine) | {"again": 1})
    mixed = ["my first", "to me", "Robin in the middle", "to me again", "Robin in the middle"]
    assert _stored(conn) == {("?", OTHER): mixed, (ME, None): MINE}  # nothing is lost, and nothing counts twice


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


def test_a_small_group_from_before_gives_way_to_your_own_copy(conn, load):
    load(_club(ROBIN, 11), me_setting=ME)  # one chat's export: nothing says whose
    assert _stored(conn, CLUB) == {("?", None): ["one", "two", "three"]}
    load(_full(ME, _club(ME, 10)))
    assert _stored(conn, CLUB) == {("?", OTHER): ["one", "two", "three"], (ME, None): ["one", "two", "three"]}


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
    assert _stored(conn, CLUB) == {("?", None): ["one", "two", "three", "four"]}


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

    monkeypatch.setattr(cfg, "read_secret", lambda name: "1")
    monkeypatch.setattr(telegram_api, "load_session", lambda conn=None: "")

    def message(m):
        return SimpleNamespace(id=m["id"], date=datetime.fromtimestamp(int(m["date_unixtime"]), timezone.utc),
                               sender_id=int(m["from_id"].removeprefix("user")), message=m["text"], media=None, edit_date=None,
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
    assert _stored(conn, LARGE) == {("?", None): ["one", "two", "three"]}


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


def test_a_pull_goes_on_in_your_chat_after_you_cleared_it_in_telegram(conn, load, pull):
    load(_full(ME, mine))
    _as_before(conn)
    looked, read, _ = pull(ME, {ARI: _msgs((ME, ARI), ["a new start"], first=90, day=8)})
    assert looked == [1, 2, 3, 4] and read == {ARI: 4} and _stored(conn) == {(ME, None): [*MINE, "a new start"]}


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


def test_a_group_that_two_copies_were_mixed_in_stays_as_it_is(conn, load):
    load(_club(ME, 10))
    load(_club(ROBIN, 500))  # nothing says whose either is
    assert _stored(conn, CLUB) == {("?", None): ["one", "two", "three"] * 2}
    load(_full(ROBIN, _club(ROBIN, 500)))
    assert _stored(conn, CLUB) == {("?", None): ["one", "two", "three"] * 2}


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
                                (50, {CLUB: 0}, {("?", "group_size>2"): club, (ME, None): club})):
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
    assert _stored(conn, telegram_html.title_hash("Large club")) == {("?", None): large}


def test_a_newer_export_of_someone_else_adds_nothing_that_counts(conn, load):
    """It starts later than their chat from before, in which you wrote nothing."""
    _strangers(conn, load, 1)
    newer = _msgs((ROBIN, ARI), [*ROBINS, "to Robin", "new from Robin"], day=1)[2:]
    assert load(_full(ROBIN, _chat(ARI, newer)))["report"]["someone_elses"] == 1
    assert _stored(conn) == {(ROBIN, OTHER): [*ROBINS, "to Robin", "new from Robin"]}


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


def test_the_imports_page_says_that_nothing_counts_them(conn, load, client):
    load(_full(ME, mine))
    res = load(_full(ROBIN, robins))
    page = " ".join(client.get(f"/import/history/{res['import_id']}").text.split())
    assert "1 of them is from an account that isn't yours, as far as tealeaves knows." in page
    assert "nothing counts or reads it unless you say below that the account is yours." in page
    res = load(_chat(ARI, _msgs((ARI,), ["not this"], first=2, day=6)))  # a stranger's, and nothing to ask about
    page = " ".join(client.get(f"/import/history/{res['import_id']}").text.split())
    assert "nothing counts or reads it. Is it your own? Then connect Telegram and pull" in page
