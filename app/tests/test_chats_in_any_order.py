"""Exports, parts of exports and pulls of three accounts in random orders, on top of chats that were stored before each account
had its own (#668). After each step: none of yours is lost, nothing of someone else starts to count, and nothing counts twice at the
same time. That is judged by who sent what when, not by the functions that decide it. Invented names only. Needs DATABASE_URL (see
conftest.py).

    TEALEAVES_ORDERS=12-500 python -m pytest tests/test_chats_in_any_order.py     # more orders than CI tries
    TEALEAVES_BEFORE=../../v0.13.0/app python -m pytest …      # what was there before is stored by the code of that checkout
"""
import copy
import json
import os
import random
import subprocess
import sys
from collections import Counter
from datetime import datetime, timedelta, timezone

import pytest

from tealeaves import config as cfg, own_accounts
from tealeaves.importers import telegram_html
from test_chats_by_account import (ARI, CLUB, KIM, LARGE, ME, NAMES, ROBIN, WORK, _chat, _full, _yes,  # noqa: F401
                                   before_accounts, load, pull)

pytestmark = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")
ORDERS = range(*map(int, (os.environ.get("TEALEAVES_ORDERS") or "12").split("-")))
START = datetime(2026, 3, 1, tzinfo=timezone.utc)
ACCOUNTS = (ME, WORK, ROBIN)
AWAY = (5, -3, 2.5)  # where old exports were made


def _world(rnd, service=False, words=True):
    """{account: {chat: its messages}}. Telegram numbers them for each account in the order that they come, over all its
    one-to-one chats and small groups. A large group has numbers of its own. words: some just say "ok"."""
    out = {a: {ARI: [], CLUB: [], LARGE: []} for a in ACCOUNTS}
    number, at = {a: rnd.choice([0, rnd.randrange(60), rnd.randrange(5000)]) for a in ACCOUNTS}, START

    def add(a, chat, n, sender, text, uid):
        m = {"id": n, "type": "message", "date": at.strftime("%Y-%m-%dT%H:%M:%S"), "date_unixtime": str(int(at.timestamp())),
             "from": NAMES[sender], "from_id": f"user{sender}", "text": text, "uid": uid}
        out[a][chat].append(m)
        if service and chat != LARGE and rnd.random() < 0.3:
            number[a] += 1
            out[a][chat].append({**m, "id": number[a], "type": "service", "text": "pinned a message"})
    for k in range(60):
        # Often a whole number of quarters of an hour apart, as the times of two places are
        at += timedelta(seconds=rnd.choice([rnd.randrange(1, 90_000), 900 * rnd.randrange(1, 100), rnd.randrange(1, 3)]))
        what, ok = rnd.choice([*ACCOUNTS, *ACCOUNTS, CLUB, CLUB, LARGE]), words and rnd.random() < 0.3
        who = rnd.choice([what, ARI]) if what in ACCOUNTS else (ME, ROBIN, WORK)[k % 3]
        text = "ok" if ok else f"{ {CLUB: 'club', LARGE: 'large'}.get(what, what)} {k}"
        for twin in range(rnd.choice([1] * 9 + [2, 3])):  # two or three of the same second, alike, as in an album
            if what == CLUB:
                for a in ACCOUNTS:
                    number[a] += 1
                while len({number[a] for a in ACCOUNTS}) < 3:  # each account has a number of its own for the same message
                    number[rnd.choice(ACCOUNTS)] += 1
            elif what != LARGE:
                number[what] += 1
            for a in ACCOUNTS if what in (CLUB, LARGE) else (what,):
                add(a, what if what in (CLUB, LARGE) else ARI, len(out[a][LARGE]) + 1 if what == LARGE else number[a], who, text, f"{k}.{twin}")
        if rnd.random() < 0.3:  # in a chat that isn't here
            number[rnd.choice(ACCOUNTS)] += rnd.randrange(1, 4)
    return out


def _part(rnd, messages):
    """All of a chat, its newest messages, its oldest, or some in the middle."""
    a, b = sorted(rnd.choices(range(len(messages) + 1), k=2))
    return rnd.choice([messages, messages, messages[a:], messages[:b], messages[a:b]])


def _shift(at, hours) -> int:
    """What an export of before 2022 from another place adds to a time, in seconds, with its summer."""
    return 0 if hours is None else int(3600 * (hours + (datetime(2026, 3, 29, tzinfo=timezone.utc) < at < datetime(2026, 10, 25, tzinfo=timezone.utc))))


def _at(m) -> datetime:
    return datetime.fromtimestamp(int(m["date_unixtime"]), timezone.utc)


def _local(messages, hours):
    """As an export of before 2022 has them: the times of the place where it was made, and not which that was."""
    return [{**{k: v for k, v in m.items() if k != "date_unixtime"},
             "date": (_at(m) + timedelta(seconds=_shift(_at(m), hours))).strftime("%Y-%m-%dT%H:%M:%S")} for m in messages]


def _first_text(text: str) -> str:
    return text.partition(" (edited")[0]


def _change(rnd, world):
    """What happens in Telegram between two exports: each account can delete messages of its own copy, and the sender can edit one for
    everybody."""
    for chats in world.values():
        for chat in chats:
            chats[chat] = [m for m in chats[chat] if m["type"] == "service" or rnd.random() > 0.03]
    sent = [m for chats in world.values() for ms in chats.values() for m in ms if m["type"] == "message"]
    for one in rnd.sample(sent, min(len(sent), rnd.randrange(4))):
        at = str(int(START.timestamp()) + 20_000_000 + rnd.randrange(1_000_000))
        for m in sent:
            if (m["date_unixtime"], m["from_id"], m["text"]) == (one["date_unixtime"], one["from_id"], one["text"]) and m is not one:
                m |= {"text": f"{_first_text(one['text'])} (edited {at})", "edited": "2026-12-01T00:00:00", "edited_unixtime": at}
        one |= {"text": f"{_first_text(one['text'])} (edited {at})", "edited": "2026-12-01T00:00:00", "edited_unixtime": at}


KINDS = {ARI: "personal_chat", CLUB: "private_group", LARGE: "private_supergroup"}


class _Judge:
    """What has to hold after every step. A message is who sent it, what it says and when: at its own moment, or at that of the place
    where an old export was made."""

    def __init__(self, conn, world, like="", by_name=False):
        self.live, world = world, copy.deepcopy(world)  # what is in Telegram now, and what ever was
        self.conn, self.world, self.like, self.yours, self.steps, self.by_name = conn, world, like, {ME}, [], by_name
        self.had, self.brought, self.away = Counter(), {}, {None}
        # Before, an edit of another account's message with the same number took the place of the text: what it was isn't here any more
        self.spoiled, self.numbers, self.stored = set(), {}, {}
        # What each account's message ever said, which were edited, which of a small group are here, and which each account's imports had
        self.texts, self.edited, self.here, self.alike = {}, set(), {}, {}
        self._said()

    def counted(self) -> Counter:
        """{(sender, text, when): how often it counts}"""
        got = Counter((r[0], _first_text(r[1]), r[2]) for r in self.conn.execute(
            """SELECT CASE WHEN m.is_me THEN %s ELSE coalesce((SELECT min(platform_user_id) FROM handles WHERE person_id = m.sender_person_id), '') END,
                      m.body, extract(epoch FROM m.sent_at)::bigint
               FROM messages m JOIN chats ch ON ch.id = m.chat_id
               WHERE ch.skipped_reason IS NULL AND ch.deleted_at IS NULL AND m.media_type IS DISTINCT FROM 'service' AND ch.platform_chat_id LIKE %s""",
            (self._id(ME), self.like + "%")) if r[1].split()[0] not in ("hi",))
        self.conn.commit()
        return got

    def _id(self, who) -> str:
        who = ME if who in self.yours else who
        return f"name:{NAMES[who]}" if self.by_name else f"user{who}"

    def _can_be(self, m) -> list[tuple]:
        """The ways in which a message can be stored, its own moment first."""
        return [(self._id(int(m["from_id"][4:])), _first_text(m["text"]), int(m["date_unixtime"]) + _shift(_at(m), h)) for h in sorted(self.away, key=lambda h: (h is not None, h))]

    def before(self):
        self.had = self.counted()
        true = {(key[2], key[1]) for chats in self.world.values() for ms in chats.values() for m in ms for key in self._can_be(m)}
        self.spoiled = {at for who, text, at in self.had if (at, text) not in true}
        self.numbers = {c: {r[0] for r in self.conn.execute("SELECT platform_message_id::int FROM messages m JOIN chats ch ON ch.id = m.chat_id "
                                                            "WHERE ch.platform_chat_id = %s", (str(c),))} for c in (ARI, CLUB, LARGE)}
        self.stored = self._whose()
        if not self.by_name:
            self.here = self._pictures()

    def _said(self):
        for a, chats in self.live.items():
            for chat, messages in chats.items():
                for m in messages:
                    self.texts.setdefault((a, chat, m["id"]), set()).add(m["text"])
                    self.edited.update(self._can_be(m) if "edited" in m else ())

    def _keeps_its_words(self):
        """An account's own chat has nothing but what that account's messages said."""
        for account, chat, n, body in self.conn.execute(
                """SELECT substr(h.platform_user_id, 5)::int, split_part(ch.platform_chat_id, '@', 1)::int, m.platform_message_id::int, m.body
                   FROM messages m JOIN chats ch ON ch.id = m.chat_id JOIN handles h ON h.id = ch.account
                   WHERE NOT ch.mixed AND NOT ch.shared_numbers AND h.platform_user_id LIKE 'user%%' AND m.body <> ''""").fetchall():
            assert chat == KIM or body in self.texts.get((account, chat, n), ()), str(("other words", account, chat, n, body, self.steps))
        self.conn.commit()

    def sees(self, account, chats):
        """An import of this account, now or before, has these messages."""
        for m in chats.get(CLUB, ()):
            for key in self._can_be(m) if m["type"] == "message" else ():
                self.alike.setdefault((account, key), set()).add(m["uid"])

    def _pictures(self) -> dict:
        """{(sender, text, when): the messages of a small group that are here}, where the number says which one it is. Of those that are
        alike in one second too, each is one of its own."""
        known, out = {}, {}
        for chats in self.world.values():
            for m in chats[CLUB]:
                for key in self._can_be(m) if m["type"] == "message" else ():
                    known.setdefault((m["id"], *key), set()).add(m["uid"])
        for n, who, body, at in self.conn.execute(
                """SELECT m.platform_message_id::int, CASE WHEN m.is_me THEN %s ELSE coalesce((SELECT min(platform_user_id) FROM handles WHERE person_id = m.sender_person_id), '') END,
                          m.body, extract(epoch FROM m.sent_at)::bigint
                   FROM messages m JOIN chats ch ON ch.id = m.chat_id WHERE ch.skipped_reason IS NULL AND split_part(ch.platform_chat_id, '@', 1) = %s""",
                (self._id(ME), str(CLUB))).fetchall():
            if len(uid := known.get((n, who, _first_text(body), at), ())) == 1:
                out.setdefault((who, _first_text(body), at), set()).update(uid)
        self.conn.commit()
        return out

    def _every_picture(self, now):
        """One that is alone on each side can't be told from the same message (chat_accounts._copies). Any other stays."""
        several = {key for (_, key), uids in self.alike.items() if len(uids) > 1}
        for key, uids in self.here.items():
            assert now[key] >= (len(uids) if key in several else 1), str(("a picture is gone", key, uids, now[key], self.steps))
        self.here = self._pictures()

    def _whose(self) -> dict:
        """{account: how many of its messages are here under their own number, as counted() has them}"""
        rows = {(int(n), _first_text(body), at) for n, body, at in self.conn.execute(
            """SELECT m.platform_message_id, m.body, extract(epoch FROM m.sent_at)::bigint FROM messages m JOIN chats ch ON ch.id = m.chat_id
               WHERE m.media_type IS DISTINCT FROM 'service' AND m.body <> '' AND ch.skipped_reason IS NULL AND ch.platform_chat_id LIKE %s""", (self.like + "%",))}
        self.conn.commit()
        return {a: Counter(key for messages in chats.values() for m in messages if m["type"] == "message"
                           for key in set(self._can_be(m)) if (m["id"], *key[1:]) in rows) for a, chats in self.world.items()}

    def says_yes(self, account):
        def mine(key):
            return (self._id(ME) if key[0] == f"user{account}" else key[0], *key[1:])
        self.here, self.alike = {mine(key): uids for key, uids in self.here.items()}, {(a, mine(key)): uids for (a, key), uids in self.alike.items()}

        def now_me(counter):
            return Counter({(self._id(ME) if who == f"user{account}" else who, *rest): n for (who, *rest), n in counter.items()})
        self.had, self.stored = now_me(self.had), {a: now_me(c) for a, c in self.stored.items()}
        self.yours.add(account)
        self.step("yes")

    def brings(self, account, chats, hours=None):
        """An import of this account with these messages. It is yours, or will be if you say so."""
        self.away.add(hours)
        self.sees(account, chats)
        for chat, messages in chats.items():
            self.brought |= {(account, chat, m["id"]): dict(m) for m in messages if m["type"] == "message"}

    def _of_yours(self) -> list[dict]:
        """Each message that an import of yours brought, once."""
        out = {}
        for (account, chat, n), m in self.brought.items():
            if account in self.yours and not self.spoiled & {k[2] for k in self._can_be(m)} and (chat != CLUB or len(self.yours) == 1):  # of two copies of a group, the one that was first counts
                out[(chat, m["date_unixtime"], m["from_id"], _first_text(m["text"])) if chat == CLUB else (chat, n) if chat == LARGE else (account, chat, n)] = m
        return list(out.values())

    def step(self, what):
        self.steps.append(what)
        now = self.counted()
        self._said()
        if not self.by_name:
            self._keeps_its_words()
            self._every_picture(now)
        # None of yours is lost: each has a stored message of its own, and so has each that counted before
        left, missing = Counter(now), []
        for m in self._of_yours():
            if key := next((k for k in self._can_be(m) if left[k]), None):
                left[key] -= 1
            else:
                missing.append(m)
        assert not self._unmatched(missing, now), str(("lost", [(m["id"], m["from_id"], m["text"], m["date_unixtime"]) for m in missing], self.steps))
        # None of theirs starts to count, and nothing counts twice at the same time, where it didn't before
        may = Counter()
        for account in ACCOUNTS:
            for chat, messages in self.world[account].items():
                if account in self.yours and (chat == ARI or account == ME):
                    for m in messages:
                        for key in set(self._can_be(m)) if m["type"] == "message" else ():
                            may[key] += 1 if chat == LARGE or key not in self.edited else len(ACCOUNTS) + 1  # an edited one may count twice
        # and so may one that could be another one of the same second, as in an album: two alike, or two accounts with close numbers
        numbers: dict[tuple, dict] = {}
        for account, chats in self.world.items():
            for m in chats[CLUB]:
                for key in set(self._can_be(m)):
                    numbers.setdefault(key, {}).setdefault(account, []).append(m["id"])
        alike = {key for key, by in numbers.items() if any(len(ids) > 1 for ids in by.values())
                 or any(abs(a - b) <= 20 for x in by for y in by if x != y for a in by[x] for b in by[y])}
        for key in alike:
            may[key] *= len(ACCOUNTS)
        more = {k: (n, may[k], self.had[k]) for k, n in now.items() if n > max(may[k], self.had[k]) and k[2] not in self.spoiled}
        assert not more, str(("counts that shouldn't", more, self.steps))
        gone = {k: (now[k], n) for k, n in self.had.items() if now[k] < max(1, *(self.stored[a][k] for a in self.yours)) and not self._theirs(k) and k[2] not in self.spoiled}
        assert not gone, str(("counts no more", gone, self.steps))

    def _unmatched(self, missing, now) -> bool:
        """Whether there is really no way to give each its own, as one message can take what another needs."""
        if not missing:
            return False
        slots = [k for k, n in now.items() for _ in range(n)]
        by_key = {}
        for i, k in enumerate(slots):
            by_key.setdefault(k, []).append(i)
        taken: dict[int, int] = {}
        mine = self._of_yours()

        def give(at, seen):
            for k in self._can_be(mine[at]):
                for slot in by_key.get(k, ()):
                    if slot not in seen:
                        seen.add(slot)
                        if slot not in taken or give(taken[slot], seen):
                            taken[slot] = at
                            return True
            return False
        return not all(give(i, set()) for i in range(len(mine)))

    def _theirs(self, key) -> bool:
        """Whether someone else has this message in their chat with Ari, and you don't: that may go to their chat."""
        def has(accounts):
            return any(key in self._can_be(m) for a in accounts for c, ms in self.world[a].items() if a not in accounts or c == ARI for m in ms)
        return has(set(ACCOUNTS) - self.yours) and not any(
            key in self._can_be(m) for a in self.yours for ms in self.world[a].values() for m in ms)


def _store_before(conn, before_accounts, load, data, path, html=False):  # noqa: F811
    """Store as tealeaves did before each account had its own chats."""
    if not (code := os.environ.get("TEALEAVES_BEFORE")):
        return before_accounts(load)
    conn.commit()
    if not html:
        path.write_text(json.dumps(data))
    run = f"""
import sys, pathlib
sys.path.insert(0, {os.path.abspath(code)!r})
from tealeaves import config as cfg, db
from tealeaves.importers import telegram_desktop, telegram_html
with db.connect() as conn:
    c = cfg.Config.load(conn)
    c.data["me"]["telegram_user_id"], c.data["me"]["names"] = {None if html else ME}, {[NAMES[ME]] if html else []}
    path = pathlib.Path({str(path)!r})
    (telegram_html.import_dir if {html} else telegram_desktop.import_file)(conn, path, c)
    conn.commit()
"""
    subprocess.run([sys.executable, "-c", run], check=True, cwd=code)
    conn.execute("UPDATE chats SET account = NULL, mixed = true WHERE platform_chat_id NOT LIKE '%@%'")
    conn.commit()


@pytest.mark.parametrize("seed", ORDERS)
def test_none_of_yours_is_lost_in_any_order(conn, load, pull, before_accounts, seed, tmp_path_factory):  # noqa: F811
    rnd = random.Random(seed)
    world = _world(rnd)
    judge, files = _Judge(conn, world), tmp_path_factory.mktemp("before")

    def export(a, chats, hours=None):
        return _full(a, *(_chat(c, m if hours is None else _local(m, hours), KINDS[c]) for c, m in chats.items() if m)) | {"n": rnd.random()}

    def some(a):
        return {c: _part(rnd, world[a][c]) for c in rnd.sample([ARI, CLUB, LARGE], rnd.randrange(1, 4))}

    def ids(chats):
        return {c: [m["id"] for m in ms] for c, ms in chats.items()}
    _store_before(conn, before_accounts, lambda: load(_full(ME, _chat(KIM, []))), _full(ME, _chat(KIM, [])), files / "first.json")
    for i in range(rnd.choice([0, 1, 2, 3])):  # what was here before, of one account or mixed
        _change(rnd, world)
        a, hours = rnd.choice([ME, ME, WORK, ROBIN]), rnd.choice([None, None, rnd.choice(AWAY)])
        chats = some(a)
        judge.away.add(hours)
        data = export(a, chats, hours)
        _store_before(conn, before_accounts, lambda: load(data), data, files / f"{i}.json")
        judge.sees(a, chats)
        judge.steps.append(("before", a, hours, ids(chats)))
    load(_full(ME, _chat(KIM, [])) | {"after": 1})
    judge.before()
    for _ in range(rnd.randrange(2, 7)):
        _change(rnd, world)
        a = rnd.choice([ME, ME, WORK, ROBIN, "pull", "yes"])
        if a == "yes":
            if WORK not in judge.yours and (h := own_accounts.handle(conn, f"user{WORK}")) and own_accounts.question(conn, h):
                _yes(conn, WORK)
                judge.says_yes(WORK)
        elif a == "pull":
            newest = {c: max((n for (b, chat, n) in judge.brought if (b, chat) == (ME, c)), default=0) for c in world[ME]}
            _, read, _ = pull(ME, {c: world[ME][c] for c in (ARI, CLUB, LARGE) if world[ME][c]})
            # What came since, and what has a number that another account's message could have had here
            judge.brings(ME, {c: [m for m in world[ME][c] if m["id"] > max([newest[c], *judge.numbers[c]]) or c == ARI and m["id"] in judge.numbers[c]]
                              for c in read})
            judge.sees(ME, {c: world[ME][c] for c in read})
            judge.step("pull")
        else:
            hours, chats = rnd.choice([None, None, None, rnd.choice(AWAY)]), some(a)
            load(export(a, chats, hours))
            judge.brings(a, chats, hours)
            judge.step((a, hours, ids(chats)))
    load(export(ME, world[ME]))
    judge.brings(ME, world[ME])
    judge.step("all of yours")


# ---------------------------------------------------------------- HTML exports

def _page(root, n, title, messages):
    """A chat's folder as Telegram Desktop writes it. A service line has no time, only a number."""
    folder = root / "chats" / f"chat_{n:03d}"
    folder.mkdir(parents=True)
    body = "".join(f"""<div class="message service" id="message{m['id']}"><div class="body details">{m['text']}</div></div>""" if m["type"] == "service" else
                   f"""<div class="message default clearfix" id="message{m['id']}"><div class="body"><div class="pull_right date details"
      title="{datetime.fromtimestamp(int(m['date_unixtime']), timezone.utc):%d.%m.%Y %H:%M:%S} UTC+00:00">x</div>
      <div class="from_name">{m['from']}</div><div class="text">{m['text']}</div></div></div>""" for m in messages)
    (folder / "messages.html").write_text(f"""<html><body><div class="page_header"><div class="content"><div class="text bold">{title}</div>
      </div></div><div class="history">{body}</div></body></html>""")


@pytest.mark.parametrize("seed", ORDERS)
def test_none_of_yours_is_lost_in_any_order_of_html_exports(conn, tmp_path, before_accounts, seed):  # noqa: F811
    """Between two exports, messages are deleted in Telegram, also those before a service line, whose time that line has here."""
    rnd = random.Random(seed)
    world, n = _world(rnd, service=True), 0
    judge = _Judge(conn, world, "html-", by_name=True)

    def pages(a, chats):
        nonlocal n
        n += 1
        root = tmp_path / str(n)
        _page(root, 1, "Kim Sato", [{"id": 1, "type": "message", "date_unixtime": str(int(START.timestamp()) - 86400 * a), "from": NAMES[a],
                                     "text": "hi Kim"}, {"id": 2, "type": "message", "date_unixtime": str(int(START.timestamp()) - 86399 * a),
                                                         "from": NAMES[KIM], "text": "hi"}])
        for k, (c, messages) in enumerate(chats.items()):
            _page(root, k + 2, NAMES.get(c, f"Group {c}"), messages)
        return root

    def load_pages(root):
        c = cfg.Config.load(conn)
        c.data["me"]["names"] = [NAMES[ME]]
        res = telegram_html.import_dir(conn, root, c)
        conn.commit()
        assert res["status"] in ("done", "duplicate")  # the same files as before

    def some(a):
        for c in (ARI, CLUB, LARGE):
            gone = {m["id"] for m in world[a][c] if m["type"] == "message" and rnd.random() < 0.05}
            world[a][c] = [m for m in world[a][c] if m["id"] not in gone]
        return {c: _part(rnd, world[a][c]) for c in rnd.sample([ARI, CLUB, LARGE], rnd.randrange(1, 4))}

    def ids(chats):
        return {c: [m["id"] for m in ms] for c, ms in chats.items()}
    load_pages(pages(ME, {}))
    for _ in range(rnd.choice([0, 1, 1, 2])):
        chats = some(a := rnd.choice([ME, ME, ROBIN]))
        root = pages(a, chats)
        _store_before(conn, before_accounts, lambda: load_pages(root), None, root, html=True)
        judge.steps.append(("before", a, ids(chats)))
    judge.before()
    for _ in range(rnd.randrange(2, 6)):
        chats = some(a := rnd.choice([ME, ME, ROBIN]))
        load_pages(pages(a, chats))
        judge.brings(a, chats)
        judge.step((a, ids(chats)))
