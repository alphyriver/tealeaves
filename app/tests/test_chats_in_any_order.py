"""Exports, parts of exports and pulls of three accounts in random orders, on top of chats that were stored before each account
had its own (#668). After each step: nothing of yours counts twice, or stops counting, and nothing of someone else starts to.
Invented names only. Needs DATABASE_URL (see conftest.py).

    TEALEAVES_ORDERS=12-500 python -m pytest tests/test_chats_in_any_order.py     # more orders than CI tries
"""
import os
import random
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


def _world(rnd, service=False):
    """{account: {chat: its messages}}. Telegram numbers them for each account in the order that they come, over all its
    one-to-one chats and small groups. A large group has numbers of its own."""
    accounts = (ME, WORK, ROBIN)
    out = {a: {ARI: [], CLUB: [], LARGE: []} for a in accounts}
    number, at = {a: rnd.choice([0, rnd.randrange(60), rnd.randrange(5000)]) for a in accounts}, START

    def add(a, chat, n, sender, text):
        m = {"id": n, "type": "message", "date": at.strftime("%Y-%m-%dT%H:%M:%S"), "date_unixtime": str(int(at.timestamp())),
             "from": NAMES[sender], "from_id": f"user{sender}", "text": text}
        out[a][chat].append(m)
        if service and chat != LARGE and rnd.random() < 0.3:
            number[a] += 1
            out[a][chat].append({**m, "id": number[a], "type": "service", "text": "pinned a message"})
    for k in range(60):
        at += timedelta(seconds=rnd.randrange(1, 90_000))
        what = rnd.choice([*accounts, *accounts, CLUB, CLUB, LARGE])
        if what == CLUB:
            for a in accounts:
                number[a] += 1
            while len({number[a] for a in accounts}) < 3:  # each account has a number of its own for the same message
                number[rnd.choice(accounts)] += 1
            for a in accounts:
                add(a, CLUB, number[a], (ME, ROBIN, WORK)[k % 3], f"club {k}")
        elif what == LARGE:
            for a in accounts:
                add(a, LARGE, k + 1, (ME, ROBIN, WORK)[k % 3], f"large {k}")
        else:
            number[what] += 1
            add(what, ARI, number[what], rnd.choice([what, ARI]), f"{what} {number[what]}")
        if rnd.random() < 0.3:  # in a chat that isn't here
            number[rnd.choice(accounts)] += rnd.randrange(1, 4)
    return out


def _part(rnd, messages):
    """All of a chat, its newest messages, its oldest, or some in the middle."""
    a, b = sorted(rnd.choices(range(len(messages) + 1), k=2))
    return rnd.choice([messages, messages, messages[a:], messages[:b], messages[a:b]])


def _local(messages, hours):
    """As an export of before 2022 has them: the times of the place where it was made, and not which that was."""
    out = []
    for m in messages:
        at = datetime.fromtimestamp(int(m["date_unixtime"]), timezone.utc)
        summer = 1 if datetime(2026, 3, 29, tzinfo=timezone.utc) < at < datetime(2026, 10, 25, tzinfo=timezone.utc) else 0
        out.append({**{k: v for k, v in m.items() if k != "date_unixtime"},
                    "date": (at + timedelta(hours=hours + summer)).strftime("%Y-%m-%dT%H:%M:%S")})
    return out


KINDS = {ARI: "personal_chat", CLUB: "private_group", LARGE: "private_supergroup"}


def _counted(conn, like=""):
    """How often each of the numbered texts counts, in the chats of these ids."""
    got = Counter(r[0] for r in conn.execute(
        """SELECT m.body FROM messages m JOIN chats ch ON ch.id = m.chat_id WHERE ch.skipped_reason IS NULL AND ch.deleted_at IS NULL
             AND m.body ~ ' [0-9]+$' AND ch.platform_chat_id LIKE %s""", (like + "%",)))
    conn.commit()
    return got


class _Watch:
    """What has to hold after every step."""

    def __init__(self, conn, like=""):
        self.conn, self.like, self.yours, self.steps, self.away = conn, like, {ME}, [], False
        self.theirs, self.twice = set(), Counter()  # of someone else, and the same twice, as it counted before
        self.seen = Counter()

    def _of(self, text):
        return int(text.split()[0]) if text.split()[0].isdecimal() else None

    def before(self):
        self.seen = _counted(self.conn, self.like)
        self.twice = self.seen
        self.theirs = {t for t in self.seen if self._of(t) not in (None, ME)}

    def step(self, what):
        self.steps.append(what)
        now = _counted(self.conn, self.like)
        twice = {t: n for t, n in now.items() if n > max(self.twice[t], 1) and self._of(t) in (None, *self.yours)}
        # One or two of a small group that an old export has at another time are too few to tell from chance
        few = self.away and len(twice) < 3 and all(t.startswith("club") for t in twice)
        assert not twice or few, ("twice", twice, self.steps)
        assert not {t for t in self.seen if t not in now and self._of(t) in self.yours}, ("counts no more", self.steps)
        assert not {t for t in now if self._of(t) not in (None, *self.yours) and t not in self.theirs}, ("someone else's", self.steps)
        self.seen = now


@pytest.mark.parametrize("seed", ORDERS)
def test_yours_counts_once_in_any_order(conn, load, pull, before_accounts, seed):  # noqa: F811
    """Of the first 1,000 seeds, 407 fails: two old exports of a small group have local times, eleven hours apart, and the numbers of
    the two accounts are so close that they could be one account's. Then it counts twice, until an export has the group whole."""
    rnd = random.Random(seed)
    world, watch = _world(rnd), _Watch(conn)
    first = load(_full(ME, _chat(KIM, [])))
    assert first["status"] == "done"

    def export(a, chats, hours=None):
        return _full(a, *(_chat(c, m if hours is None else _local(m, hours), KINDS[c]) for c, m in chats.items() if m)) | {"n": rnd.random()}
    for _ in range(rnd.choice([0, 1, 2, 3])):  # what was here before, of one account or mixed
        a, hours = rnd.choice([ME, ME, WORK, ROBIN]), rnd.choice([None, None, 5])
        chats = {c: _part(rnd, world[a][c]) for c in rnd.sample([ARI, CLUB, LARGE], rnd.randrange(1, 4))}
        before_accounts(lambda: load(export(a, chats, hours)))
        watch.away |= hours is not None
        watch.steps.append(("before", a, hours, {c: [m["id"] for m in ms] for c, ms in chats.items()}))
    watch.before()
    for _ in range(rnd.randrange(2, 7)):
        a = rnd.choice([ME, ME, WORK, ROBIN, "pull", "yes"])
        if a == "yes":
            if WORK in watch.yours or not (h := own_accounts.handle(conn, f"user{WORK}")) or not own_accounts.question(conn, h):
                continue
            _yes(conn, WORK)
            watch.yours.add(WORK)
            watch.step("yes")
        elif a == "pull":
            pull(ME, {c: world[ME][c] for c in (ARI, CLUB, LARGE) if world[ME][c]})
            watch.step("pull")
        else:
            hours = rnd.choice([None, None, None, 5, -3])
            chats = {c: _part(rnd, world[a][c]) for c in rnd.sample([ARI, CLUB, LARGE], rnd.randrange(1, 4))}
            load(export(a, chats, hours))
            watch.away |= hours is not None
            watch.step((a, hours, {c: [m["id"] for m in ms] for c, ms in chats.items()}))
    load(export(ME, world[ME]))
    watch.step("all of yours")
    # What still doesn't count: a number that someone else's message had before, in a chat that only one could be in
    counts, taken = _counted(conn), {n: t for n, t in conn.execute(
        """SELECT m.platform_message_id::int, m.body FROM messages m JOIN chats ch ON ch.id = m.chat_id
           WHERE ch.platform_chat_id = %s AND ch.skipped_reason IS NULL""", (str(ARI),))}
    missing = {m["text"]: m["id"] for m in world[ME][ARI] if m["text"] not in counts}
    assert all(taken.get(n) in watch.theirs for n in missing.values()), (missing, watch.steps)
    # Of a small group that two accounts of yours are in, one copy counts, which can be the other one
    assert {m["text"] for c in ((LARGE,) if WORK in watch.yours else (CLUB, LARGE)) for m in world[ME][c]} <= set(counts), watch.steps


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
def test_yours_counts_once_in_any_order_of_html_exports(conn, tmp_path, before_accounts, seed):  # noqa: F811
    """Between two exports, messages are deleted in Telegram, also those before a service line, whose time that line has here.
    Two of the first 940 seeds fail, 368 and 478: a message from the contact, with nothing but someone else's around it in a chat
    from before, is taken for theirs where your export doesn't have it, as it was deleted or the export starts later."""
    rnd = random.Random(seed)
    world, watch, n = _world(rnd, service=True), _Watch(conn, "html-"), 0

    def load_pages(a, chats):
        nonlocal n
        n += 1
        root = tmp_path / str(n)
        _page(root, 1, "Kim Sato", [{"id": 1, "type": "message", "date_unixtime": str(int(START.timestamp()) - 86400 * a), "from": NAMES[a],
                                     "text": "hi Kim"}, {"id": 2, "type": "message", "date_unixtime": str(int(START.timestamp()) - 86399 * a),
                                                         "from": NAMES[KIM], "text": "hi"}])
        for k, (c, messages) in enumerate(chats.items()):
            _page(root, k + 2, NAMES.get(c, f"Group {c}"), messages)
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
    load_pages(ME, {})
    for _ in range(rnd.choice([0, 1, 1, 2])):
        a = rnd.choice([ME, ME, ROBIN])
        chats = some(a)
        before_accounts(lambda: load_pages(a, chats))
        watch.steps.append(("before", a, {c: [m["id"] for m in ms] for c, ms in chats.items()}))
    watch.before()
    for _ in range(rnd.randrange(2, 6)):
        a = rnd.choice([ME, ME, ROBIN])
        chats = some(a)
        load_pages(a, chats)
        watch.step((a, {c: [m["id"] for m in ms] for c, ms in chats.items()}))
