"""What a connected app searches when you let it search your messages (#295): each conversation as an app may read it, with an index of
the words in that (migration 078). search.py looks in it with APPS, as your own search does in the index of search_index.py with PAGE.

Everything in an answer, its refusals and the time it takes depends only on text that an app may read. So nothing here is made from
the messages themselves:

- app_texts has the messages with stand-ins, after every check that text for an app gets, your own model's extra check included. What
  isn't fully read yet isn't there. On the privacy level As written (privacy/level.py) it has them as they are, without the names of
  people you forgot or keep out, as such an answer has them (Anonymiser.as_written).
- app_passages are split by the length of those texts, and app_words counts the words in those.
- The state app_texts has one digest of all that decides what such a text looks like: the names, the finds, the checks that are needed,
  the level. ready() compares it before a search reads its query, and while it is another one every search is refused in the same words.
  The job JOB then replaces the new names in every text (_learn). That needs no model.

Made while a token may search messages, newest conversations first, and emptied when none may any more. What needs your own model to
read it is a job of its own (READ_JOB), after all your own work, which gives way between two requests. The rest is ready in minutes
(JOB).

What must leave the index goes with its conversation in the index of your own search, by the triggers of migration 065 and the foreign
key. Forget and a chat's delete also take out every conversation in which the person's stand-in is (forget_people).

Who takes more than one lock takes them in this order: the writers' lock here (_writing), then those of chats.py (hold_people,
hold_words), then rows. An answer takes hold_people, the people, the conversations and then their texts.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import re
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime

import psycopg

from . import __version__, app_index, chats, db, eligible, jobs, logs, search, search_index
from . import config as cfg
from .config import Config
from .llm import NotOnYourNetwork, PlaceUnknown
from .mcp_server import tokens
from .privacy import anonymiser as an
from .privacy import gate, level
from .privacy import names as name_model
from .privacy.as_written import left_out_now

log = logging.getLogger(__name__)

VERSION = 1         # of what is made here from a text: a new one has all of it made again
STATE = "app_texts"
JOB, PRIORITY = "app_messages", 37            # after the index of your own search (36), which it follows
READ_JOB, READ_PRIORITY = "app_messages_read", 96  # after everything else that asks a model
PORTION = app_index.PORTION   # characters read and stored together where your own model reads them: one request
QUICK_PORTION = 100_000       # and where it doesn't
JOB_SECONDS = 600   # a job goes on so long, and then the next one
AGAIN_AFTER = "1 hour"  # a conversation that couldn't be read is tried again
MANY_NEW = 200      # new forms of names from which on every text is read again, as looking for each takes longer
WAIT_S = 5          # an answer waits so long for the writers' lock, or for a row
JOB_WAIT_S = 120
CLEAR_WAIT_S = 2    # a page waits so long to empty the tables, and the job
JOB_CLEAR_WAIT_S = 10
AT_ONCE = 200       # conversations whose texts are changed in one transaction, as a Forget waits for that
MOST = 20           # conversations that a search gives
SHOWN_CHARS = 400   # of a message in an answer
TABLES = ("app_texts", "app_passages", "app_words", "app_words_due", "app_names")

# ---------------------------------------------------------------- how a search reads it

# As search._MESSAGES, from the texts. Of the messages themselves only when and by whom they were sent, as an app gets that too. In the
# place of a name is the person's number, which the answer gives a stand-in for. Somebody who is kept out is in none of these texts.
_MESSAGES = f"""SELECT g.id, m.id, m.sent_at, m.is_me, m.sender_person_id::text, x.text
    FROM app_passages g JOIN app_texts t ON t.session_id = g.session_id JOIN chats ch ON ch.id = g.chat_id
    LEFT JOIN persons p ON p.id = ch.counterpart_person_id
    CROSS JOIN LATERAL unnest(t.messages[g.first:g.last], t.texts[g.first:g.last]) AS x(id, text) JOIN messages m ON m.id = x.id
    WHERE g.id = ANY(%s) AND {eligible.CONVERSATION}
    ORDER BY g.id, m.sent_at, m.id"""
_TEXTS = """SELECT g.id, x.text FROM app_passages g JOIN app_texts t ON t.session_id = g.session_id
    CROSS JOIN LATERAL unnest(t.texts[g.first:g.last]) AS x(text)
    WHERE g.id = ANY(%(ids)s)
      AND (%(pattern)s::text IS NULL OR octet_length(x.text) <> length(x.text) OR lower(x.text) ~ %(pattern)s)"""
_ABOUT = """SELECT s.id, ch.id, CASE WHEN ch.kind = 'direct' THEN ch.counterpart_person_id END, NULL, ch.kind <> 'direct', s.started_at
    FROM sessions s JOIN chats ch ON ch.id = s.chat_id WHERE s.id = ANY(%s)"""
APPS = search.Source("app_passages", "app_words", _MESSAGES, _TEXTS, _ABOUT, MOST, None)


class Preparing(RuntimeError):
    """The texts don't fit the names, the checks or the level of now, or there are none yet. The same for every search."""


class NotWhole(RuntimeError):
    """The checks took more out of an answer than the index had lost when it was searched. {(conversation, message): text as it is now}"""

    def __init__(self, now: dict[tuple[int, int], str]):
        super().__init__("a message has changed")
        self.now = now


# ---------------------------------------------------------------- who may, and what it takes

_LIVE = "revoked_at IS NULL AND (expires_at IS NULL OR expires_at > now())"


def wanted(conn) -> bool:
    """Whether a token may search messages."""
    return conn.execute(f"SELECT EXISTS (SELECT 1 FROM mcp_tokens WHERE {_LIVE} AND message_search IN ('own', 'outside'))").fetchone()[0]


def as_written(c: Config) -> bool:
    return level.of(c, "apps") >= level.AS_WRITTEN


def needed(c: Config) -> frozenset[str]:
    """What a text here must have been made with: stand-ins and the checks, of those that can be switched off, or as written."""
    if as_written(c):
        return frozenset({"as written"})
    on = gate.left_on(c, "apps") | {"stand-ins"}
    return on if level.of(c, "apps") == level.OWN_DECISION else on | gate.all_of_them(c)


def reads_with_own_model(c: Config) -> bool:
    return "extra_check" in needed(c)


@dataclass
class Basis:
    """What a text has to be made with now."""
    digest: str        # of everything
    rules: str         # of all but the names
    checks: frozenset[str]
    names: app_index.Names | None  # None on As written


def basis(conn, c: Config) -> Basis:
    checks = needed(c)
    if as_written(c):
        digest = hashlib.sha256(f"{VERSION}|{__version__}|as written|{left_out_now(conn)}".encode()).hexdigest()
        return Basis(digest, digest, checks, None)
    names = app_index.Names(conn, c)
    digest = names.names_digest()
    gone = [h.hex() for h in names.gone.hashes] if names.gone else []
    rules = json.dumps([VERSION, __version__, sorted(checks), names.unreadable_finds, names.loc.regions, c.get("anonymiser.dates"), sorted(gone)])
    rules = hmac.new(names.keys.hmac_key, b"app texts|" + rules.encode(), hashlib.sha256).hexdigest()
    return Basis(hashlib.sha256(f"{rules}|{digest}".encode()).hexdigest(), rules, checks, names)


def ready(conn, c: Config) -> str:
    """The digest that all the texts fit now. Preparing if they don't, and then the job sees to it. To be asked before a query is read."""
    now = basis(conn, c).digest
    if (cfg.get_state(conn, STATE) or {}).get("digest") != now:
        queue(conn)
        conn.commit()
        raise Preparing
    return now


def queue(conn) -> None:
    jobs.enqueue(conn, JOB, {}, priority=PRIORITY)


# What to read: conversations that are whole in the index of your own search, and not here
_DUE = f"""{search_index._FROM} AND {search_index._DONE} IS TRUE
           AND NOT EXISTS (SELECT 1 FROM app_texts a WHERE a.session_id = s.id AND a.whole)"""
_NOW = f"""AND NOT EXISTS (SELECT 1 FROM app_texts a WHERE a.session_id = s.id AND a.failed_at > now() - interval '{AGAIN_AFTER}')"""


def _any_due(conn) -> bool:
    return conn.execute(f"SELECT EXISTS (SELECT 1 {_DUE} {_NOW})").fetchone()[0]


def queue_due(conn, c: Config) -> None:
    """The same as the worker looks now and then: for a token that ran out, a name that was learned, and messages that are new."""
    if not wanted(conn):
        if anything(conn):
            queue(conn)
        return
    if (cfg.get_state(conn, STATE) or {}).get("digest") != basis(conn, c).digest:
        queue(conn)
    elif reads_with_own_model(c):
        queue_reading(conn, c)
    elif _any_due(conn) and _open(conn, c):
        queue(conn)


def queue_reading(conn, c: Config) -> None:
    """Have your own model read on, where there is something to read."""
    if wanted(conn) and _any_due(conn) and _open(conn, c):
        jobs.enqueue(conn, READ_JOB, {}, priority=READ_PRIORITY)


def _open(conn, c: Config) -> bool:
    """Whether the checks that read a text work. The share that they caught isn't asked for: it decides what leaves, and nothing does here."""
    return level.status(conn, c, "apps", without=frozenset({"recall"}))["open"]


def anything(conn) -> bool:
    return conn.execute("SELECT EXISTS (SELECT 1 FROM app_texts) OR EXISTS (SELECT 1 FROM app_names)").fetchone()[0]


@dataclass
class Progress:
    """How far it is."""
    done: int             # conversations that an app can find
    of: int               # of those that it may
    back_to: datetime | None  # everything since then is there


def progress(conn) -> Progress:
    done, of, missing, first = conn.execute(
        f"""SELECT count(*) FILTER (WHERE a.whole), count(*), max(s.started_at) FILTER (WHERE a.whole IS NOT TRUE AND a.failed_at IS NULL), min(s.started_at)
            {search_index._FROM.replace("WHERE", "LEFT JOIN app_texts a ON a.session_id = s.id WHERE")}""").fetchone()
    if missing is None:
        return Progress(done, of, first)
    back = conn.execute("SELECT min(s.started_at) FROM app_texts a JOIN sessions s ON s.id = a.session_id WHERE a.whole AND s.started_at > %s",
                        (missing,)).fetchone()[0]
    return Progress(done, of, back)


# ---------------------------------------------------------------- emptying it

def clear(conn, wait_s: int = CLEAR_WAIT_S) -> bool:
    """Empty it, in the caller's transaction. False when somebody reads it for longer than that: then no search can read it any more, and
    the job empties it."""
    cfg.set_state(conn, STATE, None)
    try:
        with conn.transaction():
            conn.execute(f"SET LOCAL lock_timeout = '{wait_s}s'")
            conn.execute(f"TRUNCATE {', '.join(TABLES)}")
            conn.execute("SET LOCAL lock_timeout TO DEFAULT")
        return True
    except (psycopg.errors.LockNotAvailable, psycopg.errors.ObjectInUse):
        queue(conn)
        return False


def not_wanted(conn) -> None:
    """After a token was turned off or revoked: empty it if that was the last one."""
    if not wanted(conn) and (anything(conn) or cfg.get_state(conn, STATE)):
        clear(conn)


def forget_people(conn, ids) -> None:
    """Take out every conversation that has a stand-in of these people. Before their pseudonyms go, by who has hold_people alone and
    hold_words. On As written their names stand there themselves, so all of it goes, and is made again without them."""
    if (cfg.get_state(conn, STATE) or {}).get("as_written"):
        if not clear(conn):
            conn.execute("DELETE FROM app_texts")
        return
    theirs = [r[0] for r in conn.execute("SELECT token FROM pseudonyms WHERE person_id = ANY(%s) AND kind = 'person'", (list(ids),))]
    if theirs:
        conn.execute("DELETE FROM app_texts WHERE session_id = ANY(%s)", (_with_stand_ins(conn, theirs),))


def _with_stand_ins(conn, stand_ins) -> list[int]:
    """The conversations with one of these in their texts."""
    return [r[0] for r in conn.execute(
        """SELECT session_id FROM app_passages WHERE words @@ %(q)s::tsquery UNION
           SELECT session_id FROM app_texts WHERE NOT whole AND array_to_string(texts, ' ') ~ %(r)s ORDER BY 1""",
        {"q": "|".join(f"'{t.lower()}'" for t in stand_ins), "r": f"({'|'.join(map(re.escape, stand_ins))})(?![0-9])"})]


# ---------------------------------------------------------------- words and passages

def _words(text: str) -> set[str]:
    """The words of a text. A stand-in is one, and [NAME] and the like are none."""
    found = {m.group().lower() for m in an.TOKEN_RE.finditer(text) if m.group()[0] != "["}
    return {*found, *search_index.indexed(an.TOKEN_RE.sub(" ", text))}


def _store_passages(conn, rows: list[tuple[int, int, list[str]]]) -> None:
    """The passages of these (conversation, chat, texts)."""
    out = []
    for sid, chat_id, texts in rows:
        made = [_words(t) for t in texts]
        out += [(sid, chat_id, a + 1, b, " ".join(set().union(*made[a:b]))) for a, b in search_index.split([len(t) for t in texts])]
    if out:
        conn.execute("""INSERT INTO app_passages (session_id, chat_id, first, last, words)
                        SELECT s, c, f, l, array_to_tsvector(array_remove(string_to_array(w, ' '), ''))
                        FROM unnest(%s::bigint[], %s::bigint[], %s::int[], %s::int[], %s::text[]) t(s, c, f, l, w)""", [list(x) for x in zip(*out)])


# ---------------------------------------------------------------- locks

@contextmanager
def _writing(conn, wait_s: int):
    """Nobody else writes here meanwhile, over as many transactions as it takes. Commits what the caller did before, and undoes what isn't
    committed in the end."""
    conn.commit()
    conn.execute("SELECT set_config('lock_timeout', %s, true)", (f"{wait_s}s",))
    try:
        conn.execute("SELECT pg_advisory_lock(hashtextextended('tealeaves.app_texts', 0))")
    except psycopg.errors.LockNotAvailable:
        conn.rollback()
        raise app_index.Waiting from None
    conn.commit()
    try:
        yield
    finally:
        if not conn.closed and not conn.broken:  # the lock goes with a lost connection
            conn.rollback()
            conn.execute("SELECT pg_advisory_unlock(hashtextextended('tealeaves.app_texts', 0))")
            conn.commit()


def _hold(conn, c: Config, sessions: list[int], wait_s: int) -> bool:
    """Nobody is forgotten, deleted, kept out or merged, and none of these texts goes, until the caller commits. False when no app may
    search any more, or the level is another one than in c: then nothing may be stored. None of the locks is waited for while another
    one is held, as others take them in an order of their own."""
    until = time.monotonic() + wait_s
    while True:
        try:
            with conn.transaction():
                chats.hold_people(conn)
                conn.execute("SET LOCAL lock_timeout = '200ms'")
                conn.execute("SELECT search_index_hold()")
                conn.execute("LOCK TABLE app_texts IN ROW EXCLUSIVE MODE")
                conn.execute("SELECT 1 FROM app_texts WHERE session_id = ANY(%s) ORDER BY session_id FOR UPDATE", (sessions,))
                conn.execute("SET LOCAL lock_timeout TO DEFAULT")
            break
        except psycopg.errors.LockNotAvailable:
            if time.monotonic() > until:
                conn.rollback()
                raise app_index.Waiting from None
        time.sleep(0.1)
    # After those locks: whoever turns it off, or changes the level, empties the tables in the same transaction (clear)
    now = Config.load(conn)
    return wanted(conn) and as_written(now) == as_written(c)


# ---------------------------------------------------------------- names

def _letters(text: str) -> str:
    return an.letters_of(an.composed(text))


def _forms(names: app_index.Names) -> dict[bytes, tuple[bytes, str, str, str]]:
    """Every form in which a name is found: {its hash: (hash of how it is found, stand-in, its letters, as it is written)}."""
    finders = names._known_names()
    signs = (names._as_one, names._as_saved, names._no_dots, names._joined, names._numbered, names._parted, names._number_apart)
    out: dict[bytes, tuple[bytes, str, str, str]] = {}

    def add(what: str, form: str, tok: str, letters: str, *how) -> None:
        key, way = (hmac.new(names.keys.hmac_key, json.dumps([what, *x]).encode(), hashlib.sha256).digest()[:16]
                    for x in ((form, tok), (form, tok, *how)))
        out[key] = (way, tok, letters, form if what == "name" else "")

    for form, tok, source, kind in names._surfaces:
        add("name", form, tok, an.letters_of(form), source, kind, [form in s for s in signs], (form, tok) in names._need_capital,
            (form.lower(), tok) in names._written, form.lstrip("@").lower() in names._like_stand_ins)
    for finder, tok, source, kind in finders:
        add("finder", finder.letters, tok, finder.letters, source, kind)
    for form, tok, source, kind in names._by_capitals:
        add("capitals", form, tok, an.letters_of(form), source, kind)
    for form, number, after in names._by_numbers:
        add(f"number {number} {after}", form, "[NAME]", an.letters_of(form))
    return out


@dataclass
class _Change:
    """What _learn has to do to the texts."""
    texts: list[tuple[int, int, bool, list[str], list[str]]] = field(default_factory=list)  # (conversation, chat, whole, as it was, as it is)
    drop: list[int] = field(default_factory=list)  # conversations that are read again from the start


def _compare(conn, now: Basis, had: dict, known: dict[bytes, tuple[bytes, str]], forms: dict) -> _Change:
    """What the names of now change in the texts. had: the state they were made with, known: and the forms."""
    out = _Change()
    gone = {tok for form, (_how, tok) in known.items() if form not in forms and tok[0] != "["}
    if gone:  # a name that isn't one any more, or is somebody else's
        out.drop = _with_stand_ins(conn, sorted(gone))
    new = {form: x for form, x in forms.items() if known.get(form, (None,))[0] != x[0]}
    everything = had.get("rules") != now.rules or len(new) > MANY_NEW
    if not new and not everything:
        return out
    letters = None if everything else _any_of(x[2] for x in new.values())
    # A new name with a known one in it, as "Ana Tan" where Ana was known: the texts have "Person_001 Tan" there. Read again from the
    # start, as the two are one person's name now
    before = app_index.Names(conn, now.names.c)
    before._known_names()
    fresh = {(x[1], x[2]) for form, x in new.items() if form not in known}
    before._names = [f for f in before._names if (f[1], f[0].letters) not in fresh]
    inside: dict[str, set[str]] = {}  # {stand-in: the letters of such names with it}
    for form, x in new.items():
        if form not in known and x[3] and _stand_ins([rest := before.with_known_names(x[3])]) and not an.TOKEN_RE.fullmatch(rest.strip()):
            inside.setdefault(min(_stand_ins([rest])), set()).add(_letters(rest))
    drop = set(out.drop)
    with conn.cursor("app_texts") as rows:
        rows.itersize = 1000
        rows.execute("SELECT session_id, chat_id, whole, texts FROM app_texts WHERE texts <> '{}'")
        for sid, chat_id, whole, texts in rows:
            if sid in drop:
                continue
            together = "\n".join(texts)
            look = an.letters_of(together)
            if inside and any(part in look for tok in _stand_ins(texts) for part in inside.get(tok, ())):
                drop.add(sid)
            elif letters is None or letters.search(look) or an.has_loose_accents(together):
                if (read := [now.names.with_known_names(t) for t in texts]) != texts:
                    out.texts.append((sid, chat_id, whole, texts, read))
    out.drop = sorted(drop)
    return out


def _any_of(letters) -> re.Pattern:
    return re.compile("|".join(map(re.escape, sorted({*letters}, key=len, reverse=True))))


def _learn(conn, c: Config, now: Basis, wait_s: int) -> bool:
    """Bring every text in line with the names, the checks and the level of now, and say so in the state. By who is _writing. Commits.
    False when nothing may be stored any more."""
    had = cfg.get_state(conn, STATE) or {}
    if had.get("digest") == now.digest:
        return True
    if not had or now.names is None or had.get("as_written"):
        # Made on another level, or nobody knows with what. On As written also when someone was forgotten, kept out or let back in
        done = clear(conn, JOB_CLEAR_WAIT_S)
        conn.commit()
        if not done:
            return False
        change, forms = _Change(), _forms(now.names) if now.names else {}
    else:
        forms = _forms(now.names)
        known = {bytes(form): (bytes(how), tok) for form, how, tok in conn.execute("SELECT form, how, stand_in FROM app_names")}
        change = _compare(conn, now, had, known, forms)
        cfg.set_state(conn, STATE, had | {"digest": ""})  # no search reads what is only half in line
        conn.commit()
    for at in range(0, len(change.drop), AT_ONCE):
        if not _hold(conn, c, some := change.drop[at:at + AT_ONCE], wait_s):
            return False
        conn.execute("DELETE FROM app_texts WHERE session_id = ANY(%s)", (some,))
        conn.commit()
    for at in range(0, len(change.texts), AT_ONCE):
        some = change.texts[at:at + AT_ONCE]
        if not _hold(conn, c, [x[0] for x in some], wait_s):
            return False
        done = []
        for (sid, chat_id, whole, was, read), ok in zip(some, _true_stand_ins(conn, [(x[4], x[3]) for x in some])):
            if not ok:
                conn.execute("DELETE FROM app_texts WHERE session_id = %s", (sid,))
            elif conn.execute("UPDATE app_texts SET texts = %s WHERE session_id = %s AND texts = %s::text[] RETURNING 1", (read, sid, was)).fetchone() and whole:
                done.append((sid, chat_id, read))
        _replace_passages(conn, done)
        conn.commit()
    if not _hold(conn, c, [], wait_s) or now.names is None and basis(conn, c).digest != now.digest:
        return False
    conn.execute("DELETE FROM app_texts WHERE NOT checks @> %s", (sorted(now.checks),))
    conn.execute("DELETE FROM app_names WHERE NOT form = ANY(%s)", ([*forms],))
    conn.execute("""INSERT INTO app_names (form, how, stand_in) SELECT * FROM unnest(%s::bytea[], %s::bytea[], %s::text[])
                    ON CONFLICT (form) DO UPDATE SET how = EXCLUDED.how, stand_in = EXCLUDED.stand_in WHERE app_names.how <> EXCLUDED.how""",
                 ([*forms], [x[0] for x in forms.values()], [x[1] for x in forms.values()]))
    cfg.set_state(conn, STATE, {"digest": now.digest, "rules": now.rules, "as_written": now.names is None})
    conn.commit()
    return True


def _replace_passages(conn, rows: list[tuple[int, int, list[str]]]) -> None:
    if rows:
        conn.execute("DELETE FROM app_passages WHERE session_id = ANY(%s)", ([r[0] for r in rows],))
        _store_passages(conn, rows)


def _stand_ins(texts) -> set[str]:
    return {m.group() for t in texts for m in an.TOKEN_RE.finditer(t) if "_" in m.group() and m.group()[0] != "["}


def _true_stand_ins(conn, pairs: list[tuple[list[str], list[str]]]) -> list[bool]:
    """For each (texts, what they were made from): whether every stand-in that was put there is still the one of somebody. One of a person
    who was forgotten meanwhile isn't, nor the other one of two people who were merged, nor one of somebody who is
    you by now."""
    new = [_stand_ins(now) - _stand_ins(was) for now, was in pairs]
    there = {r[0] for r in conn.execute(
        """SELECT p.token FROM pseudonyms p WHERE p.token = ANY(%s) AND (p.kind <> 'person' OR p.person_id IS DISTINCT FROM %s) AND NOT EXISTS (
             SELECT 1 FROM pseudonyms o WHERE o.person_id = p.person_id AND o.kind = 'person' AND o.source = 'known' AND o.id < p.id)""",
        (sorted(set().union(*new)) if new else [], db.me_person_id(conn)))}
    return [x <= there for x in new]


# ---------------------------------------------------------------- reading

class Reader(app_index.Names):
    """Every check for text that an app gets, kept for the whole of a job: reading all names anew for each text would take longer than
    everything else."""

    def __init__(self, conn, c: Config, llm):
        super().__init__(conn, c)
        self.llm, self.name_detector = llm, name_model.for_anonymiser(c)
        self.before_the_wait = conn.commit

    def _known_names(self):
        if self._names is None:
            self._at.clear()
        return super()._known_names()


@dataclass
class _Part:
    """Some messages of a conversation, on their way into the index."""
    session_id: int
    chat_id: int
    start: int         # how many of its messages are there already
    messages: list[tuple[int, str]]  # (id, text)
    last: bool         # whether these are the last of it


def _bodies(conn, sessions: list[int]) -> dict[int, list[tuple[int, str]]]:
    """The messages of some conversations that may be searched, those that the index of your own search has the words of. Not one of more
    than search_index.READ characters, which nobody writes: its end would have to be cut off before it is checked."""
    out: dict[int, list[tuple[int, str]]] = {sid: [] for sid in sessions}
    for sid, mid, body in conn.execute(
            f"""SELECT s.id, m.id, m.body {search_index._FROM.replace("WHERE", '''JOIN messages m ON m.chat_id = s.chat_id AND m.sent_at BETWEEN s.started_at AND s.ended_at
                WHERE''')} AND {search_index._DONE} IS TRUE AND s.id = ANY(%s) AND m.body <> '' AND length(m.body) <= {search_index.READ}
                AND coalesce(m.media_type, '') <> 'service'
                AND NOT EXISTS (SELECT 1 FROM persons w WHERE w.id = m.sender_person_id AND (w.excluded OR w.forgotten_at IS NOT NULL))
                ORDER BY s.id, m.sent_at, m.id""", (sessions,)):
        out[sid].append((mid, body))
    return out


def _parts(conn, size: int) -> list[_Part]:
    """The next conversations to read, newest first, as many as size characters hold, the last one perhaps only in part."""
    due = conn.execute(f"SELECT s.id, s.chat_id {_DUE} {_NOW} ORDER BY s.started_at DESC, s.id DESC LIMIT %s", (max(50, size // 200),)).fetchall()
    had = {sid: n for sid, n in conn.execute("SELECT session_id, cardinality(messages) FROM app_texts WHERE session_id = ANY(%s)", ([d[0] for d in due],))}
    out, left = [], size
    for at in range(0, len(due), 50):
        some = due[at:at + 50]
        bodies = _bodies(conn, [sid for sid, _chat in some])
        for sid, chat_id in some:
            start = had.get(sid, 0)
            todo, taken = bodies[sid][start:], []
            for mid, body in todo:
                if (taken or out) and len(body) > left:
                    break
                taken.append((mid, body))
                left -= len(body)
            whole = len(taken) == len(todo)
            if taken or whole:
                out.append(_Part(sid, chat_id, start, taken, whole))
            if not whole or left <= 0:
                return out
    return out


def _store(conn, parts: list[_Part], texts: list[list[str]], checks: frozenset[str], left_out: str | None) -> bool:
    """Put these texts in the index, in line with the names of now, and commit. What changed since it was read is left for the next time.
    left_out: whose names a text as written was made without (AsWritten.left_out). Whether any of them was stored."""
    stored = False
    with _writing(conn, JOB_WAIT_S):
        c = Config.load(conn)
        now = basis(conn, c)
        if not now.checks <= checks or not _learn(conn, c, now, JOB_WAIT_S):
            return False
        if now.names:
            texts = [[now.names.with_known_names(t) for t in some] for some in texts]
            conn.commit()
        sessions = [p.session_id for p in parts]
        if not _hold(conn, c, sessions, JOB_WAIT_S) or now.names is None and left_out_now(conn) != left_out:
            return False
        bodies = _bodies(conn, sessions)
        had = dict(conn.execute("SELECT session_id, cardinality(messages) FROM app_texts WHERE session_id = ANY(%s)", (sessions,)).fetchall())
        # Not one that is being grouped anew just now: who does that holds no lock of those above
        there = {r[0] for r in conn.execute("SELECT session_id FROM passage_sessions WHERE session_id = ANY(%s) ORDER BY session_id FOR KEY SHARE SKIP LOCKED", (sessions,))}
        true = _true_stand_ins(conn, [(t, [b for _m, b in p.messages]) for p, t in zip(parts, texts)]) if now.names else [True] * len(parts)
        whole = []
        for p, some, ok in zip(parts, texts, true):
            left = bodies[p.session_id][p.start:]
            as_read = left == p.messages if p.last else left[:len(p.messages)] == p.messages
            if not (ok and as_read and p.session_id in there and had.get(p.session_id, 0) == p.start):
                continue
            conn.execute(
                """INSERT INTO app_texts (session_id, chat_id, messages, texts, checks, whole) VALUES (%s, %s, %s, %s, %s, %s)
                   ON CONFLICT (session_id) DO UPDATE SET messages = app_texts.messages || EXCLUDED.messages, texts = app_texts.texts || EXCLUDED.texts,
                       checks = CASE WHEN app_texts.messages = '{}' THEN EXCLUDED.checks
                                     ELSE ARRAY(SELECT unnest(app_texts.checks) INTERSECT SELECT unnest(EXCLUDED.checks)) END,
                       whole = EXCLUDED.whole, failed_at = NULL""",
                (p.session_id, p.chat_id, [m for m, _b in p.messages], some, sorted(checks), p.last))
            stored = True
            if p.last:
                whole.append(p.session_id)
        _store_passages(conn, conn.execute("SELECT session_id, chat_id, texts FROM app_texts WHERE session_id = ANY(%s)", (whole,)).fetchall())
        conn.commit()
        conn.execute("SELECT app_words_count()")
        conn.commit()
    return stored


def _failed(conn, c: Config, parts: list[_Part]) -> None:
    """Keep that these couldn't be read, so that the next ones have their turn."""
    sessions = [p.session_id for p in parts]
    with _writing(conn, JOB_WAIT_S):
        if _hold(conn, c, sessions, JOB_WAIT_S):
            there = [r[0] for r in conn.execute("SELECT session_id FROM passage_sessions WHERE session_id = ANY(%s) ORDER BY session_id FOR KEY SHARE SKIP LOCKED", (sessions,))]
            conn.execute(
                """INSERT INTO app_texts (session_id, chat_id, checks, failed_at) SELECT id, chat_id, %s, now() FROM sessions WHERE id = ANY(%s)
                   ON CONFLICT (session_id) DO UPDATE SET failed_at = now()""", (sorted(needed(c)), there))
            conn.commit()


def _read(conn, c: Config, reader: Reader, parts: list[_Part]) -> bool:
    """Have the checks read these, and store them. Whether any of them was."""
    written = [[body for _m, body in p.messages] for p in parts]
    conn.commit()
    if as_written(c):
        reader.c = c
        clean = reader.as_written(written, purpose="mcp:search_messages", way="apps")
        texts, checks, left_out = clean.payload, needed(c), clean.left_out
    else:
        reader.new_request()
        clean = reader.pseudonymise(written, purpose="mcp:search_messages", every_check=True,
                                    own_decision="apps" if level.of(c, "apps") >= level.OWN_DECISION else None)
        texts, checks, left_out = clean.payload, (clean.left_on or frozenset()) | {"stand-ins"}, None
    conn.commit()
    return _store(conn, parts, texts, checks, left_out)


def work(conn, c: Config, llm, goes_first=lambda: None, with_model: bool = False) -> bool:
    """Bring the index in line with the names of now and read what isn't in it, for JOB_SECONDS. with_model: as the job that may ask your
    own model. Whether there is more to do for this job now. Raises jobs.GaveWay between two portions when goes_first() names a job."""
    if not wanted(conn):
        if anything(conn) or cfg.get_state(conn, STATE):
            conn.commit()
            clear(conn, JOB_CLEAR_WAIT_S)
        conn.commit()
        return False
    try:
        with _writing(conn, JOB_WAIT_S):
            fits = _learn(conn, c, basis(conn, c), JOB_WAIT_S)
        if not fits or reads_with_own_model(c) != with_model or not _open(conn, c):
            return False
        conn.commit()
        return _go_on(conn, c, llm, goes_first, QUICK_PORTION if not with_model else PORTION)
    except (app_index.Waiting, chats.Busy, an.ForgottenUnknown, level.Changed):
        conn.rollback()
        return False  # the worker looks again every few minutes (queue_due)


def _go_on(conn, c: Config, llm, goes_first, size: int) -> bool:
    until, some, for_nothing = time.monotonic() + JOB_SECONDS, False, 0
    reader, knows = Reader(conn, c, llm), cfg.get_state(conn, STATE)
    while for_nothing < 3:  # what changes again and again while it is read has its turn later
        if some and (first := goes_first()):
            conn.commit()
            raise jobs.GaveWay(first, {})
        if some and time.monotonic() > until:
            return True
        todo = [_parts(conn, size)]
        conn.commit()
        if not todo[0]:
            return False
        while todo:
            parts = todo.pop()
            try:
                for_nothing = 0 if _read(conn, c, reader, parts) else for_nothing + 1
                some = True
            except an.PresidioFailed:  # one of them can't be read: the others can
                conn.rollback()
                if len(parts) == 1:
                    _failed(conn, c, parts)
                    some = True
                else:
                    todo += [parts[len(parts) // 2:], parts[:len(parts) // 2]]
            except (an.ExtraCheckUnavailable, an.PresidioUnavailable, an.UnreadableFinds, name_model.NameModelUnavailable, NotOnYourNetwork, PlaceUnknown) as e:
                conn.rollback()
                log.warning("messages couldn't be prepared for connected apps: %s", logs.what(e))
                return False
        now = Config.load(conn)  # a check that was switched on, or another level: from the start, with those
        conn.commit()
        if needed(now) != needed(c) or not wanted(conn):
            conn.commit()
            queue(conn)
            conn.commit()
            return False
        if (state := cfg.get_state(conn, STATE)) != knows:  # a name was learned: the reader knows it from now on
            reader, knows = Reader(conn, c, llm), state
        conn.commit()
    return False


# ---------------------------------------------------------------- an answer

@dataclass
class Found:
    """What a search found, as an answer may have it."""
    digest: str
    as_written: bool
    conversations: list[search.Conversation]
    fitting: int | None  # how many have the words, None when not all were looked at


def find(conn, c: Config, typed: str, person_id: int | None) -> Found:
    """Search the texts. Preparing when they don't fit what is known now: that is asked before typed is looked at. person_id: only what was
    said with them. Raises what search.find does."""
    digest = ready(conn, c)
    if not conn.execute("SELECT EXISTS (SELECT 1 FROM app_passages)").fetchone()[0]:
        raise Preparing
    lists = search.find(APPS, conn, an.TOKEN_RE.sub(" ", typed), person_id, names=False)
    found = lists["others" if person_id is None else "theirs"]
    return Found(digest, as_written(c), found.conversations, found.fitting)


def excerpt(text: str, at: int, chars: int = SHOWN_CHARS) -> str:
    """About so many characters of a text that has its stand-ins already, around the place at, with none of them cut through. This is where
    the text of a message in an answer is made."""
    if len(text) <= chars:
        return text
    first = max(0, min(at - chars // 3, len(text) - chars))
    last = first + chars
    for m in an.TOKEN_RE.finditer(text):
        if m.start() < first < m.end():
            first = m.end()
        if m.start() < last < m.end():
            last = m.start()
    return ("\u2026" if first else "") + text[first:last] + ("\u2026" if last < len(text) else "")


def place(message: search.Message) -> int:
    """Where the first word that was found stands in a message."""
    at = 0
    for text, marked in message.parts:
        if marked:
            return at
        at += len(text)
    return 0


def whole_text(message: search.Message) -> str:
    return "".join(text for text, _marked in message.parts)


def take(conn, c: Config, digest: str, now: dict[tuple[int, int], str]) -> None:
    """Keep what the checks made of these messages just now as their texts. Preparing when a name was learned by that: then every text is
    looked through first."""
    if ready(conn, c) != digest:
        raise Preparing
    sessions = sorted({sid for sid, _m in now})
    with _writing(conn, WAIT_S):
        if (cfg.get_state(conn, STATE) or {}).get("digest") != digest or not _hold(conn, c, sessions, WAIT_S):
            raise Preparing
        done = []
        for sid, chat_id, ids, texts in conn.execute(
                "SELECT session_id, chat_id, messages, texts FROM app_texts WHERE session_id = ANY(%s) AND whole", (sessions,)).fetchall():
            done.append((sid, chat_id, [now.get((sid, mid), t) for mid, t in zip(ids, texts)]))
            conn.execute("UPDATE app_texts SET texts = %s WHERE session_id = %s", (done[-1][2], sid))
        _replace_passages(conn, done)
        conn.commit()


def still(conn, c: Config, found: Found, messages: dict[tuple[int, int], str]) -> bool:
    """Right before an answer goes: whether these texts are still in the index as they were found, and it still fits what is known. They stay
    until the caller commits, so that whatever takes one out waits until the answer is logged. By who holds the people already."""
    there = {(sid, mid): t for sid, ids, texts in conn.execute(
        "SELECT session_id, messages, texts FROM app_texts WHERE session_id = ANY(%s) AND whole ORDER BY session_id FOR SHARE",
        (sorted({sid for sid, _m in messages}),)) for mid, t in zip(ids, texts)}
    if any(there.get(k) != t for k, t in messages.items()) or as_written(c) != found.as_written:
        return False
    return (cfg.get_state(conn, STATE) or {}).get("digest") == found.digest == basis(conn, c).digest


def choice_now(conn, token_id: int | None) -> str:
    """What a token may search, as it is at this moment, held until the transaction ends. Anything that isn't known counts as off."""
    row = conn.execute(f"SELECT message_search FROM mcp_tokens WHERE id = %s AND {_LIVE} FOR SHARE", (token_id,)).fetchone()
    return tokens.choice(row[0]) if row else tokens.OFF
