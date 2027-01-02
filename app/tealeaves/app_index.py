"""What the search of a connected app compares with: each conversation's summary as an app may read it, and its vector.

An app's search uses nothing but this table, app_summaries. Your own search and Ask have their vectors in embeddings.

- words: the summary with stand-ins, after every check that text for an app gets, the extra check included, cut to CHARS after that. A
  summary that one of them couldn't read has no words and no vector. vector is made from words alone, by a model on your network
  (embedding.py).
- mark: a keyed hash of what the names known then made of the summary. It says whether words and vector still count: with another
  mark now, they are made again.
- The state app_names has one keyed digest of all that decides the marks: the names, the finds, the settings. When it is another one
  now, fresh() looks at every mark once and drops what doesn't hold. A search calls it before it reads the query.

An answer goes through the checks once more. What they then take out of a summary is taken out of words too, and the search starts
again (take), so that the closeness is that of the text that is shown.

A job of its own (JOB) makes them while an app may search, after your own work of every kind: between two requests to a model it gives
way to whatever waits with a better place. They go with their summary, and with a person whose stand-in they have (forget_people).

Who takes more than one lock takes them in this order: the marks, hold_people, rows in the order of their conversations, jobs. A Forget, a
merge and a chat's delete have hold_people alone and never take the marks. fresh() goes without hold_people, so that they don't wait for it,
and it never waits for a row while it has another (_drop_soon).
"""
from __future__ import annotations

import functools
import json
import logging
import re
import time
from collections import defaultdict

import psycopg

from . import config as cfg
from . import chats, embedding, jobs, logs
from .config import Config
from .llm import NotOnYourNetwork, PlaceUnknown, embed_alias
from .privacy import anonymiser as an
from .privacy import gate, level
from .privacy.as_written import left_out_now
from .privacy.names import NameModelUnavailable

log = logging.getLogger(__name__)

CHARS = 1200        # an app reads this much of a summary
AT_ONCE = 64        # summaries a job prepares at most; the next one carries on
PORTION = 5000      # characters prepared and stored together, which your own model reads in one request (anonymiser.SWEEP_CHARS)
AGAIN_AFTER = "1 hour"  # one that couldn't be prepared is tried again
MARKS = 2000        # marks looked at together
WAIT_S = 5          # a search waits this long for another one, or the job, to look at the marks
JOB_WAIT_S = 120
STATE = "app_names"
JOB, PRIORITY = "prepare_for_apps", 95

# The sessions whose summaries may go out: a current summary of a direct chat with a tracked person, neither the
# chat nor the person excluded, forgotten or deleted.
READABLE = """FROM findings f JOIN sessions s ON s.id = f.session_id JOIN chats ch ON ch.id = s.chat_id
              JOIN persons p ON p.id = f.person_id
              WHERE f.kind = 'summary' AND f.superseded_by IS NULL AND NOT ch.excluded
                AND ch.deleted_at IS NULL AND ch.skipped_reason IS NULL AND NOT p.excluded
                AND p.forgotten_at IS NULL AND p.tracked"""
_CURRENT = "a.finding_id = f.id AND a.vector IS NOT NULL AND a.model = %(alias)s AND a.embedding_model_id IS NOT DISTINCT FROM "


class Waiting(RuntimeError):
    """Somebody else is looking at the marks, or a person is being forgotten."""


class NotWhole(RuntimeError):
    """The checks took more out of an answer than its summaries had lost when they were searched. {session: text as it is now}"""

    def __init__(self, now: dict[int, str]):
        super().__init__("a summary has changed")
        self.now = now


def wanted(conn, c: Config) -> bool:
    """Whether an app may search: then its index is kept up."""
    return bool(c.get("mcp.enabled", True) and c.get("analysis.embeddings", True) and conn.execute(
        """SELECT EXISTS (SELECT 1 FROM mcp_tokens WHERE revoked_at IS NULL AND (expires_at IS NULL OR expires_at > now())
                            AND 'search' = ANY(scope))""").fetchone()[0])


def missing(conn, alias: str) -> bool:
    """Whether a summary that an app may read can't be found by one yet."""
    return conn.execute(f"SELECT EXISTS (SELECT 1 {READABLE} AND NOT EXISTS (SELECT 1 FROM app_summaries a WHERE {_CURRENT}{embedding.CURRENT}))",
                        {"alias": alias}).fetchone()[0]


def _due(conn, alias: str, limit: int) -> list[tuple[int, int, str]]:
    """(conversation, summary id, text) of those to prepare now, newest first."""
    return conn.execute(
        f"""SELECT s.id, f.id, f.payload->>'summary' {READABLE} AND NOT EXISTS (
              SELECT 1 FROM app_summaries a WHERE ({_CURRENT}{embedding.CURRENT})
                 OR (a.finding_id = f.id AND a.vector IS NULL AND a.tried_at > now() - interval '{AGAIN_AFTER}'))
            ORDER BY s.started_at DESC, s.id DESC LIMIT %(n)s""", {"alias": alias, "n": limit}).fetchall()


def waits(conn, c: Config) -> bool:
    """Whether the job has something to prepare that it could prepare now."""
    return wanted(conn, c) and bool(_due(conn, embed_alias(c), 1)) and level.status(conn, c, "apps")["open"]


def queue(conn, c: Config) -> None:
    if waits(conn, c):
        jobs.enqueue(conn, JOB, {}, priority=PRIORITY)


def cut(text: str, chars: int) -> str:
    """The start of a text that has its stand-ins already, with none of them cut through."""
    for m in an.TOKEN_RE.finditer(text):
        if m.end() > chars:
            chars = min(chars, m.start())
            break
    return text[:chars]


_LATIN_WORD = re.compile(f"[{an._LATIN_LETTERS}]+")


class _Later:
    """What finds one name, made when a text has its letters: with thousands of names, making all of them takes seconds."""
    def __init__(self, name: str, make):
        self.letters, self.make = an.letters_of(name), make
        # A name that starts with a Latin letter is only where a word starts and ends as its first one does
        word = None if an.HIDDEN in an.signs_read(name) else _LATIN_WORD.match(an.signs_read(name).strip(" _-."))
        self.word = word.group(0).translate(an._LIKE_ASCII).lower() if word else ""

    def find(self, readings):
        return self.finder.find(readings)

    @functools.cached_property
    def finder(self) -> an.NameFinder:
        return self.make()


class Names(an.Anonymiser):
    """The names as they are known at one moment, quick for thousands of texts: each is read only for those that can have it."""
    START = 2  # letters that a name without a first word in Latin letters is looked up by

    def __init__(self, conn, c: Config):
        super().__init__(conn, c, name_detector=None)
        # On the privacy level My own decision, a summary can be read by fewer checks (#595). It is read again once there are more
        on = gate.left_on(c, "apps") if level.of(c, "apps") == level.OWN_DECISION else gate.all_of_them(c) | gate.left_on(c, "apps")
        self.checks = "" if on >= gate.ALL_OF_THEM else "|".join(["fewer", *sorted(on)])
        # On As written it has the real names, without those of people you forgot or keep out
        if level.of(c, "apps") >= level.AS_WRITTEN:
            self.checks = "as written"
        self._at: dict[bool, tuple[dict[str, list[int]], dict[str, list[int]]]] = {}  # {accents apart: (by first word, by first letters)}

    def _finder(self, surface: str, tok: str, form=str):
        return _Later(form(surface), functools.partial(super()._finder, surface, tok, form))

    def _may_be_in(self, text: str, names, accents_apart: bool):
        if accents_apart not in self._at:
            by_word, by_letters = self._at[accents_apart] = defaultdict(list), defaultdict(list)
            for i, (finder, *_rest) in enumerate(names):
                if word := getattr(finder, "word", ""):
                    by_word[word].append(i)
                else:
                    by_letters[finder.letters[:self.START]].append(i)
        by_word, by_letters = self._at[accents_apart]
        if an._IN_A_WORD.search(read := an.signs_read(text)):  # a sign that doesn't show can part a word
            return names
        letters = an.letters_of(text)
        found = [i for w in {*_LATIN_WORD.findall(read.translate(an._LIKE_ASCII).lower())} for i in by_word.get(w, ())]
        found += [i for start, those in by_letters.items() if start in letters for i in those]
        return [names[i] for i in sorted(found) if names[i][0].letters in letters]

    def mark(self, text: str) -> str:
        return self.keys.hash_as_written(f"app-summary|{self.checks}{self.as_shown(text)}")

    def as_shown(self, text: str) -> str:
        """with_known_names, or on As written what such an answer makes of a text."""
        if self.checks != "as written":
            return self.with_known_names(text)
        return self.as_written([self.owner_as_self(text)], purpose="mcp:search", way="apps").payload[0]

    def names_digest(self) -> str:
        return super().names_digest() + self.checks + (left_out_now(self.conn) if self.checks == "as written" else "")


def _hold_marks(conn, wait_s: int) -> None:
    """Nobody else looks at the marks or stores one until the caller commits. Commits what the caller did before."""
    conn.commit()
    conn.execute("SELECT set_config('lock_timeout', %s, true)", (f"{wait_s}s",))
    try:
        conn.execute("SELECT pg_advisory_xact_lock(hashtext('app_summaries'))")
    except psycopg.errors.LockNotAvailable:
        conn.rollback()
        raise Waiting from None
    conn.execute("SET LOCAL lock_timeout TO DEFAULT")


def _drop(conn, which: str, *values, wait: bool = True) -> None:
    conn.execute(f"""DELETE FROM app_summaries WHERE session_id = ANY(ARRAY(
                       SELECT session_id FROM app_summaries WHERE {which} ORDER BY session_id FOR UPDATE {'' if wait else 'NOWAIT'}))""", values)


def fresh(conn, c: Config, wait_s: int = WAIT_S) -> None:
    """Drop every vector that the names known now don't fit. Commits what the caller did before."""
    if Names(conn, c).names_digest() == cfg.get_state(conn, STATE):
        return
    _hold_marks(conn, wait_s)
    names, last, old = Names(conn, c), 0, []
    if (digest := names.names_digest()) != cfg.get_state(conn, STATE):
        while rows := conn.execute(
                f"""SELECT a.session_id, f.payload->>'summary', a.mark FROM app_summaries a JOIN findings f ON f.id = a.finding_id
                    WHERE a.vector IS NOT NULL AND a.session_id > %s ORDER BY a.session_id LIMIT {MARKS}""", (last,)).fetchall():
            last = rows[-1][0]
            old += [sid for sid, text, mark in rows if names.mark(text or "") != mark]
        if old:
            _drop_soon(conn, old, wait_s)
        cfg.set_state(conn, STATE, digest)
    conn.commit()
    if old:
        queue(conn, c)
        conn.commit()


def _drop_soon(conn, sessions: list[int], wait_s: int) -> None:
    """Drop these, and hold none of them while another one is waited for: a Forget or a chat's delete takes rows in an order of its own."""
    until = time.monotonic() + wait_s
    while True:
        try:
            with conn.transaction():
                return _drop(conn, "session_id = ANY(%s)", sessions, wait=False)
        except psycopg.errors.LockNotAvailable:
            if time.monotonic() > until:
                conn.rollback()
                raise Waiting from None
        time.sleep(0.05)


def _people_in(text: str) -> set[str]:
    return {m.group() for m in an.TOKEN_RE.finditer(text) if m.group().startswith("Person_")}


def forget_people(conn, ids) -> None:
    """Drop what has a stand-in of these people. Before their pseudonyms go, by who has hold_people alone."""
    theirs = [r[0] for r in conn.execute("SELECT token FROM pseudonyms WHERE person_id = ANY(%s) AND kind = 'person'", (list(ids),))]
    if theirs:
        _drop(conn, "words ~ %s", f"({'|'.join(theirs)})(?![0-9])")


def _store(conn, c: Config, llm, rows: list[tuple[int, int, str, str, str]], wait_s: int) -> None:
    """Make and keep the vector of each (conversation, summary id, its text, words, mark), and commit. One whose mark is another by then, or
    that has the stand-in of someone who is gone, is left for the next time."""
    conn.commit()  # the model call can take a while
    model, vectors = embedding.vectors(conn, llm, [words for _s, _f, _t, words, _m in rows])
    _hold_marks(conn, wait_s)
    try:
        chats.hold_people(conn, wait_s=wait_s)
    except chats.Busy:
        conn.rollback()
        raise Waiting from None
    names, again = Names(conn, c), False
    if cfg.get_state(conn, STATE) not in (None, names.names_digest()):
        cfg.set_state(conn, STATE, None)  # the next fresh() looks at the others, also when the names are by then what they were before
    people = {r[3]: _people_in(r[3]) - _people_in(r[2]) for r in rows}
    there = {r[0] for r in conn.execute("SELECT token FROM pseudonyms WHERE token = ANY(%s)", (sorted(set().union(*people.values())),))}
    for (sid, fid, text, words, mark), v in sorted(zip(rows, vectors), key=lambda x: x[0][0]):
        if names.mark(text) != mark or people[words] - there:
            again = True
            continue
        conn.execute(
            """INSERT INTO app_summaries (session_id, finding_id, words, mark, vector, model, embedding_model_id)
               SELECT %s, f.id, %s, %s, %s::vector, %s, %s FROM findings f WHERE f.id = %s AND f.superseded_by IS NULL
               ON CONFLICT (session_id) DO UPDATE SET finding_id = EXCLUDED.finding_id, words = EXCLUDED.words, mark = EXCLUDED.mark,
                   vector = EXCLUDED.vector, model = EXCLUDED.model, embedding_model_id = EXCLUDED.embedding_model_id, tried_at = now()""",
            (sid, words, mark, json.dumps(v), llm.embed_alias, model, fid))
    conn.commit()
    if again:
        queue(conn, c)
        conn.commit()


def _not_now(conn, rows: list[tuple[int, int, str]]) -> None:
    """Keep that these couldn't be prepared, so that the next ones have their turn."""
    try:
        conn.commit()
        chats.hold_people(conn, wait_s=JOB_WAIT_S)
    except chats.Busy:
        conn.rollback()
        return
    for sid, fid, _text in sorted(rows):
        conn.execute("""INSERT INTO app_summaries (session_id, finding_id) SELECT %s, f.id FROM findings f WHERE f.id = %s
                        ON CONFLICT (session_id) DO UPDATE SET finding_id = EXCLUDED.finding_id, words = NULL, mark = NULL, vector = NULL,
                            tried_at = now()""", (sid, fid))
    conn.commit()


def _prepare(conn, c: Config, llm, rows: list[tuple[int, int, str]]) -> None:
    texts = [text or "" for _s, _f, text in rows]
    had = {(sid, fid): (words, mark) for sid, fid, words, mark in conn.execute(
        "SELECT session_id, finding_id, words, mark FROM app_summaries WHERE words IS NOT NULL AND session_id = ANY(%s)",
        ([r[0] for r in rows],))}
    names = Names(conn, c)
    marks = [names.mark(t) for t in texts]
    # Another embedding model needs a new vector, and no second reading
    words = {i: had[r[:2]][0] for i, r in enumerate(rows) if had.get(r[:2], ("", ""))[1] == marks[i]}
    if names.checks == "as written":
        words = {i: names.as_shown(t) for i, t in enumerate(texts)}
    elif todo := [i for i in range(len(rows)) if i not in words]:
        people = [_people_in(names.with_known_names(t)) for t in texts]
        anon = an.Anonymiser(conn, c, llm=llm)
        anon.before_the_wait = conn.commit
        clean = anon.pseudonymise([anon.owner_as_self(texts[i]) for i in todo], purpose="mcp:search", every_check=True,
                                 own_decision="apps" if level.of(c, "apps") >= level.OWN_DECISION else None).payload
        conn.commit()
        # By the names of one moment after that: nothing that is known then is left in words, and mark says which they were
        names = Names(conn, c)
        words = {i: names.with_known_names(w) for i, w in (words | dict(zip(todo, clean))).items()}
        # No mark fits one with somebody who isn't in it any more: it is read again
        marks = ["" if people[i] - _people_in(names.with_known_names(t)) else names.mark(t) for i, t in enumerate(texts)]
    _store(conn, c, llm, [(r[0], r[1], texts[i], cut(words[i], CHARS), marks[i]) for i, r in enumerate(rows)], JOB_WAIT_S)


def _portions(rows: list[tuple[int, int, str]]) -> list[list[tuple[int, int, str]]]:
    """These in portions that your own model reads in one request, where they aren't longer than that."""
    out, size = [], PORTION
    for row in rows:
        size += len(row[2] or "")
        if not out or size > PORTION:
            out.append([])
            size = len(row[2] or "")
        out[-1].append(row)
    return out


def prepare(conn, c: Config, llm, goes_first=lambda: None) -> tuple[int, bool]:
    """Prepare the newest summaries that an app can't find yet: (how many, whether there is more to do now). Raises jobs.GaveWay between two
    portions when goes_first() names a job to stop for."""
    try:
        conn.commit()
        chats.hold_people(conn, wait_s=JOB_WAIT_S)
        _drop(conn, "finding_id IN (SELECT id FROM findings WHERE superseded_by IS NOT NULL)")
        conn.commit()
        if wanted(conn, c):
            fresh(conn, c, JOB_WAIT_S)
    except (chats.Busy, Waiting, an.ForgottenUnknown, level.Changed):
        conn.rollback()
        return 0, False  # the worker looks again every few minutes (embedding.queue_missing)
    if not waits(conn, c):
        return 0, False
    rows = _due(conn, llm.embed_alias, AT_ONCE)
    parts, n, some = _portions(rows)[::-1], 0, False
    while parts:
        if some and (first := goes_first()):
            raise jobs.GaveWay(first, {})
        part = parts.pop()
        try:
            _prepare(conn, c, llm, part)
            n, some = n + len(part), True
        except an.PresidioFailed:  # one of them can't be read: the others can
            conn.rollback()
            if len(part) == 1:
                _not_now(conn, part)
                some = True
            else:
                parts += [part[len(part) // 2:], part[:len(part) // 2]]
        except (an.ExtraCheckUnavailable, an.PresidioUnavailable, an.UnreadableFinds, an.ForgottenUnknown, NameModelUnavailable) as e:
            conn.rollback()
            log.warning("summaries couldn't be prepared for connected apps: %s", logs.what(e))
            _not_now(conn, part)
            return n, False
        except (NotOnYourNetwork, PlaceUnknown, Waiting, level.Changed):
            conn.rollback()
            return n, False
    return n, len(rows) == AT_ONCE


def closest(conn, vector: list[float], alias: str, model: int, person_id: int | None, limit: int) -> list[tuple[int, int, str, float]]:
    """(conversation, summary id, words, distance) of the summaries closest to a query, closest first: those an app may read. fresh() comes
    first."""
    # Every distance is worked out before the sort, as for a question (llm_jobs._closest)
    return conn.execute(
        f"""WITH fits AS MATERIALIZED (
              SELECT a.session_id, a.finding_id, a.words, a.vector <=> %(v)s::vector AS distance FROM app_summaries a
              JOIN (SELECT f.id AS fid {READABLE} AND (%(pid)s::bigint IS NULL OR f.person_id = %(pid)s)) q ON q.fid = a.finding_id
              WHERE a.vector IS NOT NULL AND a.model = %(alias)s AND a.embedding_model_id = %(model)s)
            SELECT session_id, finding_id, words, distance FROM fits ORDER BY distance, session_id LIMIT %(n)s""",
        {"v": json.dumps(vector), "pid": person_id, "alias": alias, "model": model, "n": limit}).fetchall()


def take(conn, c: Config, llm, now: dict[int, str]) -> None:
    """Keep what the checks made of these summaries just now as their words, with the vector of that."""
    rows = conn.execute("""SELECT a.session_id, a.finding_id, f.payload->>'summary' FROM app_summaries a JOIN findings f ON f.id = a.finding_id
                           WHERE a.session_id = ANY(%s)""", (sorted(now),)).fetchall()
    names = Names(conn, c)
    if rows:
        _store(conn, c, llm, [(sid, fid, text or "", cut(names.as_shown(now[sid]), CHARS), names.mark(text or ""))
                              for sid, fid, text in rows], WAIT_S)
