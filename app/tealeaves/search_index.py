"""The index of the words in your messages (#295), for a search by words.

One conversation is split into passages of a few neighbouring messages, so that two words remembered from neighbours are
found together. The database keeps the words of each passage, and every different word with the number of passages it is in.
Left out: service messages, those without text, chats that may not be searched (eligible.CONVERSATION), and in groups
the messages of people you keep out. Names of people don't go in, as they would be wrong after a rename or a merge.

words() makes the words of a message and of what is searched for (search.py). Spelling and word forms are for the search, not
for the index.

The job index_passages (build) works in parts, each a transaction of its own, so that one that stops goes on where it was.
What must leave the index goes by triggers (migration 065), in the transaction that deletes, edits or keeps out.
"""
from __future__ import annotations

import re
import time
import unicodedata
from functools import lru_cache

from psycopg import errors

from . import chats, db, eligible, jobs

VERSION = 2       # of indexed() and split(): a new one has every conversation indexed again
MESSAGES = 10     # in a passage at most
CHARACTERS = 700  # in a passage about; a longer message is one by itself
SHARED = 2        # messages that a passage has in common with the one before it
LONGEST = 64      # letters of a word that count: what is longer is no word that anyone remembers
READ = 50_000     # characters of a message that are read, twelve times what Telegram takes. Postgres holds 1 MB of words in
                  # a passage at most, and more than that would fail the job, and with it everything that comes after
PART = 5_000      # messages read and stored in one transaction, about
PART_CONVERSATIONS = 500
COUNT_AFTER = 20  # parts: then the words they stored are added up, so that a search finds their spellings
PRIORITY = 36     # after the counts and their push (30, 35), which come out of the same import
MANY = 2_000      # conversations from which on the large indexes are made after the fill, not during it

JOB = "index_passages"

# ---------------------------------------------------------------- words

# Scripts written without spaces, and Korean, whose words change their endings: indexed as overlapping pairs of letters.
# Their punctuation is left out.
_PAIRS = ("\u0e01-\u0e3a\u0e40-\u0e4e\u0e50-\u0e59\u0e81-\u0eff"           # Thai, Lao
          "\u1000-\u1049\u1050-\u109f\ua9e0-\ua9ff\uaa60-\uaa7f"           # Burmese
          "\u1780-\u17d3\u17d7\u17dc-\u17e9"                               # Khmer
          "\u3005-\u3007\u3041-\u309a\u309d-\u309f\u30a1-\u30fa\u30fc-\u30ff\u31f0-\u31ff"  # Japanese
          "\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\U00020000-\U0003ffff"   # Chinese
          "\u1100-\u11ff\u3131-\u318e\ua960-\ua97f\uac00-\ud7ff")          # Korean
# Accents, on Latin, Greek and Cyrillic letters only: on others a mark makes another letter
_ACCENTS = re.compile("(?<=[a-z\u00df-\u024f\u0370-\u052f])[\u0300-\u036f\u0483-\u0487\u1dc0-\u1dff]+")
# Vowel signs, which people who write Arabic, Persian or Hebrew put in or leave out, and the line that only makes an Arabic word
# longer. The hamza and the madda (0653 to 0655) stay, as they make another letter.
_SIGNS = re.compile("[\u0591-\u05bd\u05bf\u05c1\u05c2\u05c4\u05c5\u05c7\u0610-\u061a\u0640\u064b-\u0652\u0656-\u065f\u0670"
                    "\u06d6-\u06dc\u06df-\u06e4\u06e7\u06e8\u06ea-\u06ed\u0897-\u089f\u08ca-\u08e1\u08e3-\u08ff]+")
_GAP = re.compile(f"(?<=[{_PAIRS}])\u200b(?=[{_PAIRS}])")  # shows where a line may end, in Khmer above all
# Letters that are one with their stroke or joined, which Unicode doesn't take apart. And what shows nothing: the joiners,
# the soft hyphen and the signs that choose a variant of a letter.
_PLAIN = {ord(a): b for a, b in {"ø": "o", "ł": "l", "đ": "d", "ħ": "h", "ı": "i", "æ": "ae", "œ": "oe", "\u200c": None, "\u200d": None,
                                 "\u00ad": None, "\u2060": None}.items()} | dict.fromkeys([*range(0xFE00, 0xFE10), *range(0xE0100, 0xE01F0)])
_ASCII = re.compile("[a-z0-9]+")
_NOT = re.compile("n['\u2019]t(?![a-z])")  # don't is typed as dont too


@lru_cache(maxsize=1)
def _runs() -> re.Pattern:
    """Letters and digits with the marks on them, in runs that become pairs and in words. Python's own \\w leaves out the
    marks that are vowels in Hindi, Tamil and others."""
    marks = "".join(c for c in map(chr, range(0x300, 0x1F000)) if unicodedata.category(c)[0] == "M")
    return re.compile(f"([{_PAIRS}]+)|((?:(?![{_PAIRS}])[^\\W_])(?:(?![{_PAIRS}])[^\\W_]|[{marks}])*)")


def _plain(text: str) -> str:
    """Lower case, compatibility forms made equal, and without accents and vowel signs."""
    apart = unicodedata.normalize("NFD", unicodedata.normalize("NFKC", text).casefold())
    return _GAP.sub("", unicodedata.normalize("NFC", _SIGNS.sub("", _ACCENTS.sub("", apart))).translate(_PLAIN))


def runs(text: str) -> list[tuple[str, str]]:
    """The words of a text in their order, each as ("", word) or, in a script that is indexed as pairs, (all its letters in
    a row, "")."""
    if text.isascii():
        return [("", w[:LONGEST]) for w in _ASCII.findall(_NOT.sub("nt", text.lower()))]
    return [(run, word[:LONGEST]) for run, word in _runs().findall(_NOT.sub("nt", _plain(text)))]


def pairs(run: str) -> list[str]:
    return [run[i:i + 2] for i in range(len(run) - 1)] or [run]


def words(text: str) -> list[str]:
    """The words of a message, or of what is searched for, in their order: "Café Zoë" gives cafe and zoe, 周末爬山 gives
    周末, 末爬 and 爬山."""
    return [w for run, word in runs(text) for w in ([word] if word else pairs(run))]


def indexed(text: str) -> set[str]:
    """The words that a message is found by. What the Persian joiner holds together is one word, as someone who leaves the joiner
    out writes it, and its parts are words too, as when a space stands there."""
    return {*words(text), *(words(text.replace("\u200c", " ")) if "\u200c" in text else ())}


@lru_cache(maxsize=1)
def _written() -> re.Pattern:
    """A word as it stands in a message, with the signs and the joiners that its plain form is without."""
    marks = "".join(c for c in map(chr, range(0x300, 0x1F000)) if unicodedata.category(c)[0] == "M")
    hidden = "\u00ad\u200b\u200c\u200d\u2060\ufe00-\ufe0f\U000e0100-\U000e01ef"
    return re.compile(f"[{_PAIRS}](?:[{hidden}]*[{_PAIRS}])*|(?:(?![{_PAIRS}])[^\\W_])"
                      f"(?:(?![{_PAIRS}])[^\\W_]|[{marks}{hidden}\u0640]|(?<=[nN])['\u2019](?=[tT](?![a-zA-Z])))*")


def places(text: str) -> list[tuple[int, int, str]]:
    """Where each of the words of a message stands in it, as (start, end, word), to mark what was found."""
    out = []
    for m in _written().finditer(text):
        found, (start, end) = words(m[0]), m.span()
        if len(found) > 1 and len(found) == end - start - 1:
            out += [(start + n, start + n + 2, w) for n, w in enumerate(found)]
        else:
            out += [(start, end, w) for w in found]
    return out


def split(lengths: list[int]) -> list[tuple[int, int]]:
    """Which messages of a conversation make a passage, as (first, one after the last), from the length of each: up to
    MESSAGES in a row or about CHARACTERS, whichever comes first. The next one starts SHARED messages earlier, so nothing
    falls between two."""
    out, start, reached = [], 0, 0
    while reached < len(lengths):
        end, long = start + 1, lengths[start]
        while end < len(lengths) and end - start < MESSAGES and long + lengths[end] <= CHARACTERS:
            long += lengths[end]
            end += 1
        if end > reached:  # or it is only the end of the one before
            out.append((start, end))
            reached = end
        start = max(start + 1, end - SHARED)
    return out


# ---------------------------------------------------------------- what is to be indexed

_FROM = f"""FROM sessions s JOIN chats ch ON ch.id = s.chat_id LEFT JOIN persons p ON p.id = ch.counterpart_person_id
            LEFT JOIN passage_sessions d ON d.session_id = s.id
            WHERE {eligible.CONVERSATION}"""
_DONE = f"(d.content_hash = s.content_hash AND d.version = {VERSION} AND d.next_message_id IS NULL)"
_DUE = f"{_FROM} AND {_DONE} IS NOT TRUE"


def due(conn) -> bool:
    """Whether a conversation that may be searched isn't in the index as it is now, or words were left uncounted by a stop."""
    return conn.execute(f"SELECT EXISTS (SELECT 1 FROM search_words_due) OR EXISTS (SELECT 1 {_DUE})").fetchone()[0]


def anything(conn) -> bool:
    """Whether a search can find anything yet."""
    return conn.execute(f"""SELECT EXISTS (SELECT 1 FROM passages x JOIN chats ch ON ch.id = x.chat_id
                            LEFT JOIN persons p ON p.id = ch.counterpart_person_id WHERE {eligible.CONVERSATION})""").fetchone()[0]


def progress(conn) -> tuple[int, int]:
    """How many of the conversations that may be searched are in the index, and how many there are."""
    return conn.execute(f"SELECT count(*) FILTER (WHERE {_DONE}), count(*) {_FROM}").fetchone()


def queue(conn) -> None:
    """Index what isn't, after a change of what may be searched."""
    jobs.enqueue(conn, JOB, {}, priority=PRIORITY)


def queue_due(conn) -> None:
    """The same at the worker's start and now and then: after the update that brought the index, after a restore, whose
    backup doesn't have it, and for a chat that a setting let in. Not after a job that failed: Status has that one."""
    newest = conn.execute("SELECT status FROM jobs WHERE type = %s ORDER BY id DESC LIMIT 1", (JOB,)).fetchone()
    if (newest is None or newest[0] != "failed") and due(conn):
        queue(conn)


# ---------------------------------------------------------------- the job

LOCK = "tealeaves.search_index"  # as search_index_hold() in migration 065 takes it
WAIT = 0.5  # seconds until the next try, while something that takes messages out of the index is at work


def _alone(conn) -> bool:
    """Take the two locks under which conversations are read and stored, until the transaction ends. A Forget or a delete
    waits for this part, and this for it. A merge, or someone being kept out, holds the other lock: it isn't waited for in
    line, where everyone who comes later would have to wait too."""
    chats.hold_people(conn)
    if conn.execute("SELECT pg_try_advisory_xact_lock(hashtextextended(%s, 0))", (LOCK,)).fetchone()[0]:
        return True
    conn.rollback()
    return False


def build(conn, others=lambda: False) -> dict:
    """Index every conversation that isn't, in parts, each committed. others: asked between two parts whether another job is
    to go first (jobs.GaveWay). Returns counts only."""
    todo = conn.execute(f"SELECT s.id, s.message_count {_DUE} ORDER BY s.chat_id, s.started_at").fetchall()
    if len(todo) >= MANY:
        _without_indexes(conn)
    conn.commit()
    done = stored = at = parts = 0
    while at < len(todo):
        if others():
            raise jobs.GaveWay("another job", {})
        if not _alone(conn):
            time.sleep(WAIT)
            continue
        ids, size = [], 0
        for sid, count in todo[at:at + PART_CONVERSATIONS]:
            if ids and size + count > PART:
                break
            ids.append(sid)
            size += count
        finished, passages = _part(conn, ids)
        conn.commit()
        parts += 1
        if parts % COUNT_AFTER == 0:
            _count(conn)
        at, done, stored = at + finished, done + finished, stored + passages
    _count(conn)
    _indexes()
    return {"conversations": done, "passages": stored}


def _count(conn) -> None:
    conn.execute("SELECT search_words_count()")
    conn.commit()


def _part(conn, ids: list[int]) -> tuple[int, int]:
    """Index these conversations, as many as PART messages hold, the last one perhaps only in part. Returns how many of them
    are finished with, the ones that are gone or may not be searched any more included, and the passages stored."""
    found = conn.execute(
        f"""SELECT s.id, s.chat_id, s.content_hash, (d.content_hash = s.content_hash AND d.version = {VERSION}) IS TRUE,
                   d.next_sent_at, d.next_message_id
            {_DUE} AND s.id = ANY(%(i)s) ORDER BY array_position(%(i)s::bigint[], s.id)""", {"i": ids}).fetchall()
    # Each conversation's own LIMIT keeps one that is very long from being read whole
    rows = conn.execute(
        """SELECT u.n, m.id, m.sent_at, m.body
           FROM unnest(%s::bigint[], %s::timestamptz[], %s::bigint[]) WITH ORDINALITY u(session_id, next_at, next_id, n)
           JOIN sessions s ON s.id = u.session_id CROSS JOIN LATERAL (
               SELECT m.id, m.sent_at, left(m.body, %s) AS body FROM messages m
               WHERE m.chat_id = s.chat_id AND m.sent_at BETWEEN coalesce(u.next_at, s.started_at) AND s.ended_at
                 AND (u.next_at IS NULL OR (m.sent_at, m.id) >= (u.next_at, u.next_id))
                 AND m.body <> '' AND coalesce(m.media_type, '') <> 'service'
                 AND NOT EXISTS (SELECT 1 FROM persons p WHERE p.id = m.sender_person_id
                                   AND (p.excluded OR p.forgotten_at IS NOT NULL))
               ORDER BY m.sent_at, m.id LIMIT %s) m
           ORDER BY u.n, m.sent_at, m.id LIMIT %s""",
        ([f[0] for f in found], *[[f[k] if f[3] else None for f in found] for k in (4, 5)], READ, PART + 1, PART + 1)).fetchall()
    by: dict[int, list[tuple]] = {}
    for n, *message in rows:
        by.setdefault(n - 1, []).append(message)
    cut = max(by) if len(rows) > PART else None  # the conversation of which not every message was read
    if cut is not None:  # it is begun in the next part, unless it is the only one
        found = found[:max(cut, 1)]
    out, notes, looked = [], [], []
    for n, (sid, chat_id, content_hash, *_) in enumerate(found):
        messages = by.get(n, [])
        spans, goes_on = split([len(m[2]) for m in messages]), (None, None)
        if cut == n:
            first = messages[spans.pop()[0]]  # the last passage may take in what comes next
            goes_on = (first[1], first[0])
        made = [indexed(m[2]) for m in messages]
        out += [(chat_id, sid, messages[a][0], messages[b - 1][0], messages[a][1], messages[b - 1][1], b - a,
                 {w for ws in made[a:b] for w in ws}) for a, b in spans]
        looked.append((sid, *(found[n][4:6] if found[n][3] else (None, None)), *goes_on))
        notes.append((sid, content_hash, *goes_on))
    out = _new(conn, looked, out)
    if out:
        conn.execute(
            """INSERT INTO passages (chat_id, session_id, first_message_id, last_message_id, started_at, ended_at, message_count, words)
               SELECT c, s, f, l, b, e, n, array_to_tsvector(string_to_array(w, ' '))
               FROM unnest(%s::bigint[], %s::bigint[], %s::bigint[], %s::bigint[], %s::timestamptz[], %s::timestamptz[], %s::int[],
                           %s::text[]) t(c, s, f, l, b, e, n, w)""", [list(column) for column in zip(*[(*row[:-1], " ".join(row[-1])) for row in out])])
    if notes:
        conn.execute(
            """INSERT INTO passage_sessions (session_id, content_hash, version, next_sent_at, next_message_id)
               SELECT s, h, %s, a, m FROM unnest(%s::bigint[], %s::text[], %s::timestamptz[], %s::bigint[]) t(s, h, a, m)
               ON CONFLICT (session_id) DO UPDATE SET content_hash = EXCLUDED.content_hash, version = EXCLUDED.version,
                   next_sent_at = EXCLUDED.next_sent_at, next_message_id = EXCLUDED.next_message_id""",
            (VERSION, *[list(column) for column in zip(*notes)]))
    if cut is None:
        return len(ids), len(out)
    return ids.index(found[-1][0]) + (cut != 0), len(out)


def _new(conn, looked: list[tuple], out: list[tuple]) -> list[tuple]:
    """Those of the passages in out that aren't stored yet. One that is stored just so keeps its row and its id, as most do
    when a message comes in at the end of a conversation, and any other goes. looked: each conversation, and from which
    message to which it was split."""
    stored = conn.execute(
        """SELECT p.id, p.chat_id, p.session_id, p.first_message_id, p.last_message_id, p.started_at, p.ended_at, p.message_count,
                  tsvector_to_array(p.words)
           FROM unnest(%s::bigint[], %s::timestamptz[], %s::bigint[], %s::timestamptz[], %s::bigint[]) u(session_id, at, message, end_at, end_message)
           JOIN passages p ON p.session_id = u.session_id
            AND (u.at IS NULL OR (p.started_at, p.first_message_id) >= (u.at, u.message))
            AND (u.end_at IS NULL OR (p.started_at, p.first_message_id) < (u.end_at, u.end_message))""",
        [list(column) for column in zip(*looked)]).fetchall() if looked else []
    made = {row[2]: row for row in out}
    same = {row[3] for row in stored if made.get(row[3]) == (*row[1:-1], set(row[-1]))}
    if gone := [row[0] for row in stored if row[3] not in same]:
        conn.execute("DELETE FROM passages WHERE id = ANY(%s)", (gone,))
    return [row for row in out if row[2] not in same]


# ---------------------------------------------------------------- the two large indexes

_INDEXES = {"passages_words": "ON passages USING gin (words)", "search_words_spelling": "ON search_words USING gin (word gin_trgm_ops)"}


def _without_indexes(conn) -> None:
    """Before a first fill: without the indexes that a restored database has already, as they are made faster and with far
    less written once it is done. Where someone is using them just now, they stay."""
    if conn.execute("SELECT EXISTS (SELECT 1 FROM passages)").fetchone()[0]:
        return
    try:
        with conn.transaction():
            conn.execute("SET LOCAL lock_timeout = '2s'")
            conn.execute(f"DROP INDEX IF EXISTS {', '.join(_INDEXES)}")
    except errors.LockNotAvailable:
        pass


def _indexes() -> None:
    """Make those that aren't there, or that a stop left half made, while everything else goes on."""
    with db.connect(autocommit=True) as conn:
        whole = {name for (name,) in conn.execute(
            """SELECT c.relname FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid
               WHERE i.indisvalid AND i.indrelid IN ('passages'::regclass, 'search_words'::regclass)""")}
        conn.execute("SET max_parallel_maintenance_workers = 0")  # they would need more shared memory than a container has
        for name in _INDEXES.keys() - whole:
            conn.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {name}")
            conn.execute(f"CREATE INDEX CONCURRENTLY {name} {_INDEXES[name]}")
