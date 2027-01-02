"""Find something you only half remember (#295): a search of the messages by their words (find), with what the index of words holds
(search_index.py), and by their meaning (close), with the vectors of passage_vectors.py. The first needs no model. The second needs what
the search model makes of the words typed, which search_asks.py gets from the worker.

Each typed word is looked up among the words that were ever written, for its other forms and for the word it may be a misspelling
of. A word counts by how rare it is, so "the" hardly matters. What is found are conversations, each by its best passage. A person
is a hint and never a filter: their conversations are a list of their own, and everyone else's another.

By meaning there is always something that is closest, and no score tells a right answer from none. So what is found that way is a list
of its own, called close in meaning, and never said to fit. Whether something has the words is said by the search by words alone.

A year can be chosen, which both keep to before they choose the best. Which years have the words (Lists.years) is the same whether one is
chosen or not.

The search of connected apps (app_messages.py) goes the same way through tables of its own. Which tables a search reads is its first
argument, a Source, and there is no default: PAGE here is for your own search, and only for that.

What is typed is a parameter of each query and never a part of it, nothing here logs it, and no error quotes it.
"""
from __future__ import annotations

import json
import math
import re
import threading
import time
from collections import Counter
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime

import psycopg

from . import db, eligible, passage_vectors, readiness, search_index

LONGEST = 300   # characters that can be typed
WORDS = 12      # terms that are searched for, quoted or not: of more, the rarest
LETTERS = 4     # single letters of a script without spaces, each of which is in thousands of pairs
WEIGHED = 24    # words whose forms and spellings are looked up, to choose those from
SECONDS = 3     # that a search may take, with all its queries
SHOWING = 1     # that it has at least, for showing what it found of a phrase before that time was over
COUNTING = 1    # that counting what there is to search may take, or the page doesn't say it
AT_ONCE = 3     # searches at work in this process
WAITING = 8     # and that wait for one of them to end. Each holds one of the web app's 40 threads
PATIENCE = 6    # seconds that they wait
MOST = 10       # conversations in a list
CLOSEST = 3     # up to so many when they don't have the words, or only some of them
SHOWN = 3       # messages of a conversation
FEW = 20_000    # passages: as many are compared even where fewer would do, for more of the closest
MANY = 200      # words of a term
LOOKED = 50     # conversations of a list whose messages are read, to put those first that have the words in one message
CANDIDATES = 4_000  # passages that are closest by the signs of their numbers alone, of which the whole vectors are then compared
COMMONPLACE = 0.5   # of a passage's closeness to ordinary questions, which is taken off: some are a little close to anything
NEAR = 5        # conversations of a list by meaning: fewer than MOST, as none of them is known to fit
CUT = 280       # characters of a long message that are shown, about

# How well another word stands for the one that was typed
FORM = 0.8      # another form of it
MEANT = 0.6     # what it seems to be a misspelling of, as nobody writes it as typed, or hardly anyone
LOOSE = 0.3     # what may be a form of it, or may be another word: among the closest, but it doesn't count as the word
SLIP = 0.3      # what seems to be a misspelling of it, as hardly anyone writes it that way
RARER = 10      # times rarer than another word, for it to be taken for a misspelling of that. Two that are about as common, such
                # as moved and loved, are two words
LONG = 6        # letters from which two words that differ in one are more often the same word than two (_slip)
COMMON = 0.01   # of the passages: a word in more of them is found often enough without its misspellings
STANDS = 0.5    # from here on it counts as the word
FORMS = 15      # other forms of a word whose language is looked at, the commonest first
SAMPLE = 12     # passages that tell the language of a word
SHARED = 0.7    # of the small words that the likeliest language has in a passage: another language with as many is likely too
UNLISTED = 0.12 # of a passage's words: with fewer small words of any language, it is in one that Postgres has no list of
FOREIGN = 4     # words, and no small word of any language among them: that too is hardly in a language with a list
SPOKEN = 300    # of the commonest words of the archive tell its languages
ALSO = 0.1      # of the small words of its first language: another with as many that aren't the first one's is spoken here too
SMALL = 0.25    # of its weight: a small word, such as "with". In a small archive it can be as rare as any other
MINOR = 0.25    # of the weight of the rarest word: a word below that is neither marked nor a reason to show a message

SPELLING_FROM, TWO_FROM = 4, 8  # letters of a word that may have one letter wrong, and two
SIMILAR = 0.2   # of the letter triples of two words that are the same: what pg_trgm looks up, before the letters are compared


class NothingTyped(ValueError):
    """There is no word in what was typed. The message says what to do."""


class TooLong(Exception):
    """The search was stopped after SECONDS."""


class Busy(Exception):
    """Too many searches at once."""


_turns, _queue = threading.BoundedSemaphore(AT_ONCE), threading.BoundedSemaphore(AT_ONCE + WAITING)


@contextmanager
def turn(before=lambda: None):
    """To be held while searching, and taken before a connection is. before: what to do once it is sure that this one may wait, but
    without a place among those at work; it gives what that returns. Why: only a few searches work at once, as each can take a
    processor and tens of megabytes of the database's memory. The next ones wait, and Busy is for those that wait too long or find too many waiting."""
    if not _queue.acquire(blocking=False):
        raise Busy
    try:
        known = before()
        if not _turns.acquire(timeout=PATIENCE):
            raise Busy
        try:
            yield known
        finally:
            _turns.release()
    finally:
        _queue.release()


class _Clock:
    """Stops a search after SECONDS: called before each query that can take long, it gives that one the time that is left."""

    def __init__(self, conn, began: float | None = None):
        self.conn, self.end = conn, (time.monotonic() if began is None else began) + SECONDS

    def to_show(self) -> _Clock:
        """One for the last part, which has SHOWING when less is left."""
        last = _Clock(self.conn)
        last.end = max(self.end, time.monotonic() + SHOWING)
        return last

    def __call__(self) -> None:
        left = self.end - time.monotonic()
        if left <= 0.01:
            raise TooLong
        self.conn.execute("SELECT set_config('statement_timeout', %s, true)", (str(int(left * 1000)),))


@dataclass
class Term:
    """One of the typed words, or a letter of a run in a script without spaces, with the words that stand for it."""
    ways: list[tuple[float, list[str]]]  # (how well, words), the best first. The typed word is in the first
    rarity: dict[int, float] = field(default_factory=dict, kw_only=True)  # of a way, when it isn't the term's own: a part of its weight
    weight: float
    passages: int = 0                    # that have one of them, at most
    quoted: bool = False                 # it stood in quotes: exactly this word has to be there
    letter: str = ""                     # it is this one letter, in a script that is indexed as pairs
    chats: list[int] = field(default_factory=list)  # with the person whose name it is

    def value(self, way: int) -> float:
        return self.ways[way][0] * self.rarity.get(way, 1.0)

    def worth(self, words: set[str]) -> float:
        return max((self.value(n) for n, (_, ws) in enumerate(self.ways) if not words.isdisjoint(ws)), default=0.0)


@dataclass
class Message:
    id: int
    sent_at: datetime
    who: str | None
    me: bool
    parts: list[tuple[str, bool]]  # the text in parts, and whether each is one of the words


@dataclass
class Conversation:
    id: int
    chat_id: int
    person_id: int | None  # of a one-to-one chat
    who: str | None        # the person, or the group's title
    group: bool
    started_at: datetime
    fits: bool             # it has the words, or it is only among the closest
    messages: list[Message]
    best: int              # the message that fits best


@dataclass
class Found:
    """One list of results."""
    conversations: list[Conversation]
    fitting: int | None  # how many conversations have the words in all; None when not all were looked at
    stopped: bool = False  # the time was over before all were looked at


class Lists(dict[str, Found]):
    """What find() gives: {"theirs": the conversations with the person that was chosen, "others": all the rest}, or only "others"."""
    years: dict[int, int | None]  # the years with conversations that fit, the newest first, and how many; None when not all were counted


@dataclass(frozen=True)
class Source:
    """What a search reads."""
    passages: str  # the table of passages and their words
    words: str     # of every word, with its number of passages
    messages: str  # a query for the messages of some passages: (passage, id, when, yours, who, text)
    texts: str     # for their texts alone
    about: str     # for what a Conversation has between its id and whether it fits
    most: int      # conversations in a list
    cut: int | None  # characters of a long message that are shown, about. None: all


@dataclass
class Covered:
    """What a search could look at."""
    messages: int      # that may be searched
    ready: int         # those that are in the index
    chats_out: int     # chats that you keep out
    people_out: int    # and people, in the groups that are searched
    coming: bool       # messages of an import that aren't grouped into conversations yet


# ---------------------------------------------------------------- what was typed

_PHRASE = re.compile('(?<!\\w)["\u201c\u201d\u201e\u00ab]([^"\u201c\u201d\u201e\u00ab\u00bb]+)["\u201c\u201d\u00bb](?!\\w)')


def _apart(typed: str) -> tuple[list[str], str]:
    """What stands in quotes, and the rest. A quotation mark inside a word, as in a Hebrew abbreviation, is none."""
    phrases = [p for p in _PHRASE.findall(typed) if search_index.words(p)]
    return phrases, _PHRASE.sub(" ", typed) if phrases else typed


def _weight(passages: int, of: int) -> float:
    """How much a word counts, by the passages it is in: the inverse document frequency of BM25 (Robertson and Zaragoza,
    2009, The Probabilistic Relevance Framework)."""
    passages = min(passages, of)
    return math.log(1 + (of - passages + 0.5) / (passages + 0.5))


def _off(a: str, b: str, most: int) -> int:
    """How many letters are wrong, missing, extra or swapped with the next between two words; more than most: most + 1."""
    if abs(len(a) - len(b)) > most:
        return most + 1
    before, row = [], list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        last, before, row = before, row, [i]
        for j, y in enumerate(b, 1):
            row.append(min(before[j] + 1, row[-1] + 1, before[j - 1] + (x != y)))
            if i > 1 and j > 1 and x == b[j - 2] and y == a[i - 2]:
                row[j] = min(row[j], last[j - 2] + 1)
        if min(row) > most and min(before) > most:
            return most + 1
    return row[-1]


def _forms(of: Source, conn, word: str) -> tuple[dict[str, tuple[int, set[str]]], bool]:
    """The words with the same stem in any language that Postgres has the stems of, and the same first three letters, as {word:
    (its passages, those languages)}. And whether this is a small word, such as "the" or "with", in one of the languages. As it can
    be another word elsewhere (war is a small word in German), its forms are those that two languages agree on."""
    # And the stem of the stem, as one look leaves an ending on some: the Dutch fietsen gives fiets, and fiets gives fiet
    stems = conn.execute("""SELECT d.name, d.stem, ts_lexize(d.name::regdictionary, d.stem[1]) FROM (
                                SELECT d.oid::regdictionary::text AS name, ts_lexize(d.oid::regdictionary, %s) AS stem FROM pg_ts_dict d
                                JOIN pg_ts_template t ON t.oid = d.dicttemplate WHERE t.tmplname = 'snowball' OFFSET 0) d""", (word,)).fetchall()
    small = any(stem == [] for _, stem, _ in stems)
    if len(word) < 3 or any(c.isdigit() for c in word):
        return {}, small
    # A stem's last letter can change from one form to another, what is before it doesn't
    known = [(name, stem[0], last := (again or stem)[0], word[:max(3, len(last) - 1)]) for name, stem, again in stems if stem]
    return {w: (n, {*names}) for w, n, names in conn.execute(
        f"""SELECT s.word, s.passages, array_agg(k.dict) FROM unnest(%s::text[], %s::text[], %s::text[], %s::text[]) AS k(dict, stem, again, start)
           JOIN {of.words} s ON s.word >= k.start COLLATE "C" AND s.word < (k.start || chr(1114111)) COLLATE "C"
           CROSS JOIN LATERAL (SELECT ts_lexize(k.dict::regdictionary, s.word) AS stem OFFSET 0) o
           WHERE s.word <> %s AND (o.stem[1] IN (k.stem, k.again) OR length(o.stem[1]) BETWEEN length(k.again) + 1 AND length(k.again) + 4
                                 AND ts_lexize(k.dict::regdictionary, o.stem[1]) = ARRAY[k.again])
           GROUP BY s.word, s.passages HAVING count(*) >= %s""", (*map(list, zip(*known)), word, 1 + small))} if known else {}, small


# Letters that languages without a list of small words share with those that have one. In another script the letters tell the language
_SHARED_SCRIPT = re.compile("[a-z\u00df-\u024f\u0400-\u052f\u1e00-\u1eff]")


def _spoken(small: dict[str, set[str]], passage: set[str]) -> set[str] | None:
    """The languages that a passage may be in, by the small words in it; "" is one without a list of them. None: it doesn't tell."""
    counts = Counter(name for w in passage for name in small.get(w, ()))
    most = max(counts.values(), default=0)
    if len(passage) >= 20 and most < UNLISTED * len(passage):
        return {""}
    return {name for name, n in counts.items() if n >= SHARED * most} if most else None


def _small(conn, words: list[str]) -> tuple[dict[str, set[str]], set[str]]:
    """Which of these words are small words, each with its languages, and all the languages that have a list of them."""
    small: dict[str, set[str]] = {}
    lists = set()
    for name, own in conn.execute(
            """SELECT d.name, ARRAY(SELECT w FROM unnest(%s::text[]) AS w WHERE ts_lexize(d.name::regdictionary, w) = '{}')
               FROM (SELECT d.oid::regdictionary::text AS name FROM pg_ts_dict d JOIN pg_ts_template t ON t.oid = d.dicttemplate
                     WHERE t.tmplname = 'snowball' AND d.dictinitoption LIKE '%%stopwords%%') d""", (words,)):
        lists.add(name)
        for w in own:
            small.setdefault(w, set()).add(name)
    return small, lists


def _cyrillic(word: str) -> bool:
    return "\u0400" <= word[0] <= "\u052f"


def _mostly(of: Source, conn, cyrillic: bool) -> set[str]:
    """The languages that most of the archive is in, of those in this script, by the small words among its commonest words. Empty
    when there are none."""
    common = {w: n for w, n in conn.execute(f"SELECT word, passages FROM {of.words} WHERE length(word) <= 5 ORDER BY passages DESC LIMIT %s", (SPOKEN,))
              if _cyrillic(w) == cyrillic}
    small, _ = _small(conn, [*common])
    out, first = set(), 0
    while True:  # languages share small words, so a word counts only for the first that has it
        counts = Counter()
        for w, names in small.items():
            if not names & out:
                counts.update(dict.fromkeys(names, common[w]))
        if not counts or (most := max(counts.values())) < ALSO * first:
            return out
        first = first or most
        out |= {name for name, n in counts.items() if n == most}


def _true_forms(of: Source, conn, found: list[dict[str, tuple[int, set[str]]]]) -> set[str]:
    """Which of the forms of some words are forms in a language that people here use them in. What two words have in common in one
    language says nothing in another: salad and salt have the same stem in some, and not in English. So the passages with a form
    are looked at, and the small words in them, such as "the" and "und", tell their language. Many messages are too short to have
    one. Then it is a language that the archive is mostly in, and where that isn't known either, any."""
    asked = {w: names for forms in found for w, (_, names) in sorted(forms.items(), key=lambda f: -f[1][0])[:FORMS]}
    true = {w for w in asked if not _SHARED_SCRIPT.search(w)}
    asked = {w: names for w, names in asked.items() if w not in true}
    if not asked:
        return true
    samples: dict[str, list[set[str]]] = {}
    for w, words in conn.execute(
            f"""SELECT k.word, tsvector_to_array(p.words) FROM unnest(%s::text[]) AS k(word)
               CROSS JOIN LATERAL (SELECT o.words FROM {of.passages} o WHERE o.words @@ quote_literal(k.word)::tsquery LIMIT %s) p""", ([*asked], SAMPLE)):
        samples.setdefault(w, []).append({*words} - {w})
    small, lists = _small(conn, [*{w for sample in samples.values() for passage in sample for w in passage if len(w) <= 5}])
    mostly: dict[bool, set[str]] = {}
    for w, names in asked.items():
        said = [languages for passage in samples.get(w, ()) if (languages := _spoken(small, passage))]
        names = names & lists | ({""} if names - lists else set())
        if not said:
            letters = _cyrillic(w)
            if letters not in mostly:
                mostly[letters] = _mostly(of, conn, letters)
            like = [x for passage in samples.get(w, ()) for x in passage if _SHARED_SCRIPT.match(x) and _cyrillic(x) == letters]
            if not mostly[letters] or names & mostly[letters] or len(like) >= FOREIGN * len(samples.get(w, ())):
                true.add(w)
        elif any(sum(name in languages for languages in said) >= max(1, len(said) / 4) for name in names):
            true.add(w)
    return true


def _alike(of: Source, conn, word: str) -> dict[str, int]:
    """The words that differ from this one by a letter, or from a long one by two. A number is only itself."""
    most = 0 if len(word) < SPELLING_FROM or any(c.isdigit() for c in word) else 1 if len(word) < TWO_FROM else 2
    if not most:
        return {}
    conn.execute("SELECT set_config('pg_trgm.similarity_threshold', %s, true)", (str(SIMILAR),))
    return {w: n for w, n in conn.execute(f"SELECT word, passages FROM {of.words} WHERE word %% %s AND word <> %s", (word, word))
            if _off(word, w, most) <= most}


def _counts(of: Source, conn, words: list[str]) -> dict[str, int]:
    return dict(conn.execute(f"SELECT word, passages FROM {of.words} WHERE word = ANY(%s)", (words,)).fetchall())


def _slip(a: str, b: str) -> bool:
    """Whether one of two words that are nearly the same is likely a slip for the other, rather than another word. In short words the
    end makes another word (tax and taxi, casa and caso), and so does another letter in place of one (house and horse). A letter
    that is missing, doubled or swapped is a slip in any."""
    shared = next((n for n, (x, y) in enumerate(zip(a, b)) if x != y), min(len(a), len(b)))
    if max(len(a), len(b)) - shared <= 2 and (min(len(a), len(b)) == shared or max(len(a), len(b)) - shared == 1):
        return shared >= LONG and max(len(a), len(b)) - shared == 1
    return min(len(a), len(b)) >= LONG or len(a) != len(b) or sorted(a) == sorted(b)


def _term(of: Source, conn, word: str, forms: dict[str, tuple[int, set[str]]], small: bool, true: set[str], total: int) -> Term:
    """A typed word with its other forms and spellings. One that hardly anyone writes that way is taken for what it may be a
    misspelling of. That can be several words: each counts by how rare it is itself, so "lader" finds a ladder before all that is
    later."""
    own = _counts(of, conn, [word]).get(word, 0)
    good = {w: n for w, (n, _) in forms.items() if w in true}
    known = own + sum(good.values())
    # Of two that are about as common, such as book and look, neither is written for the other
    alike = {w: n for w, n in _alike(of, conn, word).items() if w not in good and (n >= RARER * known or n * RARER <= known)
             } if known <= COMMON * total else {}
    meant = {w: n for w, n in alike.items() if n >= RARER * known and _slip(word, w)}
    slips = {w: n for w, n in alike.items() if n * RARER <= known and _slip(word, w) and w not in meant}
    loose = {w: n for w, n in {**alike, **{w: n for w, (n, _) in forms.items()}}.items()
             if w not in good and w not in meant and w not in slips and (w in forms or not _slip(word, w))}
    most = min([known + n for n in meant.values()], default=known)
    weight = _weight(most, total)
    ways, rarity = [(1.0, [word]), (FORM, [*good])], {}
    groups: dict[float, list[str]] = {}
    for w, n in meant.items():
        groups.setdefault(max(0.1, round(_weight(known + n, total) / weight, 1)) if weight else 1.0, []).append(w)
    for part, ws in sorted(groups.items(), reverse=True):
        ways.append((MEANT, ws))
        rarity[len(ways) - 1] = part
    ways += [(LOOSE, [*loose]), (SLIP, [*slips])]
    kept = [(way, rarity.get(n)) for n, way in enumerate(ways) if way[1]]
    return Term([way for way, _ in kept], weight * (SMALL if small else 1),
                known + sum(meant.values()) + sum(loose.values()) + sum(slips.values()),
                rarity={n: part for n, (_, part) in enumerate(kept) if part is not None})


def _letters(of: Source, conn, run: str, total: int) -> list[Term]:
    """The terms of a run in a script without spaces. Which letters make a word isn't known, so each letter has to be there with
    the one before it or the one after it: 周末爬山 is found in 周末去爬山, though 末爬 isn't in that. Two letters count as much
    as one word of another script."""
    if len(run) == 1:  # it is in the index only as part of a pair
        held = conn.execute(f"SELECT word, passages FROM {of.words} WHERE length(word) <= 2 AND strpos(word, %s) > 0", (run,)).fetchall()
        n = min(sum(n for _, n in held), total)
        return [Term([(1.0, [run, *(w for w, _ in held if w != run)])], _weight(n, total), n, letter=run)]
    pairs = search_index.pairs(run)
    counts, out = _counts(of, conn, pairs), {}
    for n in range(len(run)):
        ways = tuple(dict.fromkeys(pairs[max(n - 1, 0):n + 1]))
        known = [counts[w] for w in ways if w in counts]
        term = out.setdefault(ways, Term([(1.0, [*ways])], 0.0, sum(known)))
        term.weight += _weight(min(known, default=0), total) / 2
    return [*out.values()]


def _terms(of: Source, conn, phrases: list[str], loose: str, total: int, clock=lambda: None) -> list[Term]:
    out: dict[tuple, Term] = {}

    def add(term: Term) -> None:
        out.setdefault(tuple(sorted(term.ways[0][1])), term)

    quoted = [*dict.fromkeys(r for phrase in phrases for r in search_index.runs(phrase))]
    unquoted = [*dict.fromkeys(search_index.runs(loose))]
    # A letter by itself needs a look through all the pairs
    single = [r for r in quoted + unquoted if len(r[0]) == 1][LETTERS:]
    quoted, unquoted = ([r for r in rs if r not in single] for rs in (quoted, unquoted))
    parts = [*dict.fromkeys(w for run, word in quoted for w in ([word] if word else search_index.pairs(run)) if len(run) != 1)]
    counts = _counts(of, conn, parts + [word for _, word in unquoted if word])
    for run, _ in quoted:  # as it was typed, and only so
        if len(run) == 1:
            for term in _letters(of, conn, run, total):
                term.quoted = True
                add(term)
    halves = {w for run, _ in quoted if len(run) > 1 for w in search_index.pairs(run)}
    for w in parts:
        add(Term([(1.0, [w])], _weight(counts.get(w, 0), total) / (2 if w in halves else 1), counts.get(w, 0), quoted=True))
    words = sorted((word for _, word in unquoted if word), key=lambda w: counts.get(w, 0))[:WEIGHED]
    found = {}
    for word in words:
        clock()
        found[word] = _forms(of, conn, word)
    clock()
    true = _true_forms(of, conn, [forms for forms, _ in found.values()])
    for run, word in unquoted:
        clock()
        for term in ([_term(of, conn, word, *found[word], true, total)] if word in found else []) if word else _letters(of, conn, run, total):
            add(term)
    # Of a phrase too the rarest are enough to find it by: the whole of it is looked for in the messages
    return sorted(out.values(), key=lambda t: (not t.quoted, -t.weight))[:WORDS]


def _named(conn, terms: list[Term]) -> None:
    """A typed word that is a name of someone, or a nickname you saved, is in every one-to-one conversation with them."""
    typed = {w: t for t in terms for w in t.ways[0][1]}
    people: dict[int, list[Term]] = {}
    for pid, names in conn.execute(
            """SELECT id, array_prepend(display_name, nicknames) FROM persons
               WHERE NOT excluded AND forgotten_at IS NULL AND id IS DISTINCT FROM %s""", (db.me_person_id(conn),)):
        for w in {w for name in names or () if name for w in search_index.words(name)} & typed.keys():
            people.setdefault(pid, []).append(typed[w])
    if people:
        for chat, pid in conn.execute("SELECT id, counterpart_person_id FROM chats WHERE kind = 'direct' AND counterpart_person_id = ANY(%s)",
                                      ([*people],)):
            for t in people[pid]:
                if chat not in t.chats:
                    t.chats.append(chat)


# ---------------------------------------------------------------- which conversations

def _query(words) -> str:
    """A tsquery for any of these words. They are letters, digits and marks only, so nothing in them needs escaping."""
    return "|".join(f"'{w}'" for w in words)


def _looked_at(terms: list[Term]) -> list[tuple[list[Term], bool]]:
    """Which passages to compare, as (terms, whether they have to have each of them), to try until a list is full. Without any of
    the heaviest words a passage can't have more than half of what was typed, so only those with one of them are looked at, and
    "the" doesn't bring in half of the archive. Where even these words are common, first the passages with every word, as they
    come first anyway."""
    spare = sum(t.weight for t in terms) / 2 - sum(t.weight for t in terms if t.chats)
    needed = sorted(terms, key=lambda t: t.weight)
    left = []
    while needed[0].weight <= spare and not needed[0].chats:
        spare -= needed[0].weight
        left.append(needed.pop(0))
    many = sum(t.passages for t in needed)
    if many > FEW and len(terms) > 1 and (unnamed := [t for t in terms if not t.chats]):
        return [(unnamed, True), (needed, False)]
    while left and many + left[-1].passages <= FEW:  # the closest too
        many += left[-1].passages
        needed.append(left.pop())
    return [(needed, False)]


@dataclass
class _Hit:
    session_id: int
    passage_id: int
    first: bool      # one of the person's
    every: bool      # all of the words
    fits: bool       # more than half of them, counted by their weight
    score: float
    started_at: datetime
    of: int | None   # how many of its list fit, if that is known
    year: int


@dataclass
class _Tally:
    """How many conversations of a list and a year there are, whichever year was chosen."""
    first: bool
    year: int
    every: int
    fits: int


# The year of a conversation: that of its start, in the app's time zone
_YEAR = "date_part('year', s.started_at AT TIME ZONE %(tz)s)::int"  # quicker than extract()


def year_of(conn, typed: str, tz: str) -> int | None:
    """The year that was chosen, or None for anything that isn't one with conversations that may be searched."""
    if not re.fullmatch("[1-9][0-9]{3}", typed):
        return None
    there = conn.execute(f"""SELECT EXISTS (SELECT 1 FROM sessions s JOIN chats ch ON ch.id = s.chat_id LEFT JOIN persons p ON p.id = ch.counterpart_person_id
                                 WHERE {_YEAR} = %(year)s AND {eligible.CONVERSATION})""", {"tz": tz, "year": int(typed)}).fetchone()[0]
    return int(typed) if there else None


def _hits(of: Source, conn, terms: list[Term], person_id: int | None, clock, year: int | None, tz: str) -> tuple[list[_Hit], dict[int, int | None]]:
    """The conversations with these words, the best LOOKED of each list first, each with its best passage. And the years that have some."""
    first, *then = _looked_at(terms)
    clock()
    hits, tallies = _compared(of, conn, terms, person_id, LOOKED, *first, year, tz)
    some = None
    if then:
        lists = (True, False) if person_id is not None else (False,)

        def full(year: int | None) -> bool:
            return all(sum(t.every for t in tallies if t.first == one and year in (None, t.year)) >= of.most for one in lists)

        if full(None):  # there are more, which weren't looked at
            some = {t.year: None for t in tallies if t.fits}
        if full(year):
            for h in hits:
                h.of = None
            return hits, some
        clock()
        hits, tallies = _compared(of, conn, terms, person_id, LOOKED, *then[0], year, tz)
    if some is None:
        some = Counter()
        for t in tallies:
            if t.fits:
                some[t.year] += t.fits
    return hits, some


# Whether a conversation is one with the person that was chosen
_THEIRS = """(%(person)s::bigint IS NOT NULL AND (ch.counterpart_person_id = %(person)s OR EXISTS (
                           SELECT 1 FROM chat_members cm WHERE cm.chat_id = ch.id AND cm.person_id = %(person)s)))"""


# What _compared gives: all of them, or the first of each list and then the tallies
_ALL = "SELECT session_id, id, first, every, fits, score, started_at, fitting, year FROM placed"
_SOME = f"""{_ALL.replace(" FROM", ", place, NULL::bigint AS n FROM")} WHERE place <= %(most)s
            UNION ALL SELECT NULL, NULL, first, NULL, NULL, NULL, NULL, count(*) FILTER (WHERE fits), year, NULL, count(*) FILTER (WHERE every)
            FROM listed GROUP BY first, year"""


def _compared(of: Source, conn, terms: list[Term], person_id: int | None, most: int | None, among: list[Term], each: bool,
              year: int | None = None, tz: str = "UTC") -> tuple[list[_Hit], list[_Tally]]:
    """The conversations with a passage that has one of the terms in among, or each of them; each conversation with its best one. Only
    those of a year, if one is given, but the tallies are of all. most: of a list. None: all of them, and no tallies."""
    many = {id(t): n for n, t in enumerate(terms) if len(t.ways[0][1]) > MANY}
    few = [_query(w for _, ws in t.ways for w in ws) for t in among if id(t) not in many]
    params: dict = {"person": person_id, "most": most, "year": year, "tz": tz, "every": sum(t.weight for t in terms),
                    "among": (" & ".join(f"({q})" for q in few) if each else "|".join(few)) or None}
    # A letter that is in thousands of pairs: one look for each is far quicker than one for all of them
    looks = [f"""b{n} AS MATERIALIZED (SELECT DISTINCT o.id FROM unnest(%(b{n})s::text[]) AS w JOIN {of.passages} o ON o.words @@ quote_literal(w)::tsquery),
            """ for n in many.values()]
    where = "p.words @@ %(among)s::tsquery"
    if not few or not each and len(few) < len(among):
        where = f"p.id IN (SELECT id FROM {of.passages} p WHERE {where} {' '.join(f'UNION ALL SELECT id FROM b{many[id(t)]}' for t in among if id(t) in many)})"
    values, has = [], []
    for n, t in enumerate(terms):
        params[f"w{n}"] = t.weight
        cases = []
        if t.chats:
            params[f"c{n}"] = t.chats
            cases.append((-1.0, f"p.chat_id = ANY(%(c{n})s)"))
        if n in many.values():
            params[f"b{n}"] = t.ways[0][1]
            cases.append((-1.0, f"p.id IN (SELECT id FROM b{n})"))
        for k, (well, ws) in enumerate(t.ways if n not in many.values() else ()):
            params[f"q{n}_{k}"] = _query(ws)
            match = f"words @@ %(q{n}_{k})s::tsquery"  # with several words it is quicker to look all passages up once
            cases.append((-t.value(k) if well >= STANDS else t.value(k), f"p.id IN (SELECT id FROM {of.passages} WHERE {match})" if len(ws) > 16 else f"p.{match}"))
        # One that stands for the word is below 0, and comes first. As float8, as sums of numeric are slow
        values.append(f"CASE {' '.join(f'WHEN {when} THEN {well:.4f}::float8' for well, when in sorted(cases, key=lambda c: (c[0] > 0, -abs(c[0]))))} ELSE 0 END AS v{n}")
        has.append(f"v{n} < 0")
    rows = conn.execute(
        f"""WITH {''.join(looks)}hit AS MATERIALIZED (
                SELECT p.id, p.session_id, {', '.join(values)} FROM {of.passages} p WHERE {where}),
            valued AS (
                SELECT id, session_id, {' AND '.join(has)} AS every,
                       {' + '.join(f'%(w{n})s::float8 * abs(v{n})' for n in range(len(terms)))} AS score,
                       {' + '.join(f'CASE WHEN {h} THEN %(w{n})s::float8 ELSE 0 END' for n, h in enumerate(has))} AS has FROM hit),
            best AS (SELECT DISTINCT ON (session_id) * FROM valued ORDER BY session_id, every DESC, score DESC, id),
            listed AS (
                SELECT b.*, s.started_at, every OR has > %(every)s::float8 / 2 AS fits,
                       {_THEIRS} AS first, {_YEAR} AS year
                FROM best b JOIN sessions s ON s.id = b.session_id JOIN chats ch ON ch.id = s.chat_id
                LEFT JOIN persons p ON p.id = ch.counterpart_person_id WHERE {eligible.CONVERSATION}),
            placed AS (
                SELECT *, count(*) FILTER (WHERE fits) OVER (PARTITION BY first) AS fitting,
                       row_number() OVER (PARTITION BY first ORDER BY every DESC, fits DESC, score DESC, started_at DESC, session_id) AS place
                FROM listed WHERE %(year)s::int IS NULL OR year = %(year)s)
            {_ALL if most is None else _SOME} ORDER BY first DESC, place""", params).fetchall()
    if most is None:
        return [_Hit(*r) for r in rows], []
    return [_Hit(*r[:9]) for r in rows if r[0] is not None], [_Tally(r[2], r[8], r[10], r[7]) for r in rows if r[0] is None]


# The messages of some passages: those that the index has the words of (search_index._part), and only while they may be searched.
_MESSAGES = f"""SELECT g.id, m.id, m.sent_at, m.is_me, w.display_name, m.body
    FROM passages g JOIN sessions s ON s.id = g.session_id JOIN chats ch ON ch.id = g.chat_id
    LEFT JOIN persons p ON p.id = ch.counterpart_person_id
    JOIN messages m ON m.chat_id = g.chat_id AND m.sent_at BETWEEN g.started_at AND g.ended_at
         AND (m.sent_at, m.id) >= (g.started_at, g.first_message_id) AND (m.sent_at, m.id) <= (g.ended_at, g.last_message_id)
    LEFT JOIN persons w ON w.id = m.sender_person_id
    WHERE g.id = ANY(%s) AND {eligible.CONVERSATION} AND m.body <> '' AND coalesce(m.media_type, '') <> 'service'
      AND NOT coalesce(w.excluded OR w.forgotten_at IS NOT NULL, false)
    ORDER BY g.id, m.sent_at, m.id"""


def _messages(of: Source, conn, passages: list[int]) -> dict[int, list[tuple]]:
    out: dict[int, list[tuple]] = {}
    for passage, *message in conn.execute(of.messages, (passages,)):
        out.setdefault(passage, []).append(tuple(message))
    return out


# ---------------------------------------------------------------- phrases

def _units(text: str) -> list[str]:
    """The words in their order, and in a script without spaces the letters: what a phrase has in the same row."""
    return [u for run, word in search_index.runs(text) for u in ([word] if word else run)]


def _has(units: list[str], phrase: list[str]) -> bool:
    first, n = phrase[0], len(phrase)
    return any(u == first and units[i:i + n] == phrase for i, u in enumerate(units))


def _pattern(phrases: list[list[str]]) -> str | None:
    """A pattern for Postgres that is in every message in plain letters with one of these phrases, so that the others needn't be
    read. None where there is none."""
    words = [w for p in phrases for w in p]
    if not all(w.isascii() and len(w) < search_index.LONGEST for w in words):
        return None
    return "|".join("[^a-z0-9]+".join(re.sub("nt$", "n'?t", w) for w in p) for p in phrases)


# The texts alone, of the same messages as _MESSAGES, as thousands may have to be read
_TEXTS = """SELECT g.id, m.body FROM passages g
    JOIN messages m ON m.chat_id = g.chat_id AND m.sent_at BETWEEN g.started_at AND g.ended_at
         AND (m.sent_at, m.id) >= (g.started_at, g.first_message_id) AND (m.sent_at, m.id) <= (g.ended_at, g.last_message_id)
    WHERE g.id = ANY(%(ids)s) AND m.body <> '' AND coalesce(m.media_type, '') <> 'service'
      AND (%(pattern)s::text IS NULL OR octet_length(m.body) <> length(m.body) OR lower(m.body) ~ %(pattern)s)
      AND NOT EXISTS (SELECT 1 FROM persons w WHERE w.id = m.sender_person_id AND (w.excluded OR w.forgotten_at IS NOT NULL))"""


class _Phrases:
    """Looks in the messages for conversations in which each phrase is in a message, a phrase as it was typed but for capitals, accents and
    what stands between the words. What was read once isn't read again."""

    def __init__(self, of: Source, conn, phrases: list[str], clock):
        self.of, self.conn, self.clock = of, conn, clock
        self.wanted = [_units(p) for p in phrases]
        self.pattern = _pattern(self.wanted)
        self.has: dict[int, bool] = {}  # of the passages that were read
        self.stopped: set[bool] = set()  # the lists, as _Hit.first, for which the time was over

    def _read(self, hits: list[_Hit]) -> None:
        left = {h.passage_id: {*range(len(self.wanted))} for h in hits if h.passage_id not in self.has}
        if not left:
            return
        self.clock()
        try:
            with self.conn.transaction():  # so that the search can go on after one that was stopped
                rows = self.conn.execute(self.of.texts, {"ids": [*left], "pattern": self.pattern}).fetchall()
        except psycopg.errors.QueryCanceled:
            raise TooLong from None
        for passage, body in rows:
            if missing := left[passage]:
                units = _units(body)
                missing -= {n for n in missing if _has(units, self.wanted[n])}
        self.has.update((passage, not missing) for passage, missing in left.items())

    def best(self, hits: list[_Hit]) -> tuple[list[_Hit], bool]:
        """Those that have them, until a list is full, or the time is over and there is something to show. And whether all were looked at."""
        out, whole = [], True
        for first in (True, False):
            todo, kept = [h for h in hits if h.first == first], []
            while todo and len(kept) <= self.of.most:
                try:
                    self._read(todo[:500])
                except TooLong:
                    if not out and not kept:
                        raise
                    self.stopped.add(first)
                    break
                kept += [h for h in todo[:500] if self.has[h.passage_id]]
                todo = todo[500:]
            whole = whole and not todo
            out += kept
        return out, whole

    def years(self, hits: list[_Hit]) -> dict[int, int | None]:
        """The years that have some, and how many. Where not all are read, or the time is over, those that have its words: better one too
        many than one that is missing."""
        try:
            out, whole = self.best(hits)
        except TooLong:
            whole = False
        return Counter(h.year for h in out) if whole else dict.fromkeys(h.year for h in hits)


# ---------------------------------------------------------------- what is shown of them

def _in_message(terms: list[Term], runs: list[str], body: str) -> float:
    """How much of what was typed one message has, and more for a run of a script without spaces that is in it as typed."""
    words = search_index.indexed(body)
    plain = "".join(_units(body)) if runs else ""
    return sum(t.weight * t.worth(words) for t in terms) + sum(t.weight for t in terms for r in runs if r in plain and t.ways[0][1][0] in r)


def _marked(body: str, terms: list[Term], phrases: list[list[str]], cut: int | None = CUT) -> list[tuple[str, bool]]:
    """The text in parts, with the words that were found apart from the rest; of a long one what is around the first."""
    least = MINOR * max(t.weight for t in terms)
    wanted = {w for t in terms if t.weight > least and not t.letter for _, ws in t.ways for w in ws}
    letters = {t.letter for t in terms if t.letter}
    if phrases:  # the phrase itself, with its small words
        wanted |= {w for p in phrases if _has(_units(body), p) for w in search_index.words(" ".join(p))}
    spans: list[list[int]] = []
    found = [(start, end) for start, end, w in search_index.places(body) if w in wanted]
    for start, end in sorted(found + [(n, n + 1) for n, c in enumerate(body) if c in letters]):
        if spans and start <= spans[-1][1]:
            spans[-1][1] = max(end, spans[-1][1])
        else:
            spans.append([start, end])
    first, last = 0, len(body)
    if cut is not None and last > cut:
        at = spans[0][0] if spans else 0
        first = max(0, min(at - cut // 3, last - cut))
        first = 0 if first == 0 else (body.find(" ", first, at) + 1 or first)
        last = first + cut if first + cut < last else last
    parts, at = [("\u2026", False)] if first else [], first
    for start, end in spans:
        if start >= last:
            break
        parts += [(body[at:start], False), (body[start:min(end, last)], True)]
        at = min(end, last)
    parts.append((body[at:last] + ("\u2026" if last < len(body) else ""), False))
    return [p for p in parts if p[0]]


_ABOUT = """SELECT s.id, ch.id, CASE WHEN ch.kind = 'direct' THEN p.id END, CASE WHEN ch.kind = 'direct' THEN coalesce(p.display_name, ch.title) ELSE ch.title END,
                  ch.kind <> 'direct', s.started_at
           FROM sessions s JOIN chats ch ON ch.id = s.chat_id LEFT JOIN persons p ON p.id = ch.counterpart_person_id
           WHERE s.id = ANY(%s)"""

PAGE = Source("passages", "search_words", _MESSAGES, _TEXTS, _ABOUT, MOST, CUT)


def _about(of: Source, conn, sessions: list[int]) -> dict[int, list]:
    """What a Conversation has between its id and whether it fits."""
    return {sid: row for sid, *row in conn.execute(of.about, (sessions,))}


def _conversations(of: Source, conn, hits: list[_Hit], terms: list[Term], phrases: list[str], loose: str, clock=lambda: None) -> list[Conversation]:
    """The best of one list, in the order they are shown, with the messages that made them fit."""
    clock()
    texts = _messages(of, conn, [h.passage_id for h in hits])
    runs = [run for run, _ in search_index.runs(loose) if len(run) > 2]
    rated = []
    for h in hits:
        if messages := texts.get(h.passage_id):  # or it may not be searched any more, since a moment ago
            worth = [_in_message(terms, runs, m[-1]) for m in messages]
            rated.append((h, messages, worth))
    least = MINOR * max(t.weight for t in terms)
    rated = [r for r in rated if r[0].fits or r[0].score > least]  # one that only has "the" isn't close
    rated.sort(key=lambda r: (r[0].every, r[0].fits, r[0].score + max(r[2]) / 2), reverse=True)
    fitting = sum(h.fits for h, _, _ in rated)
    rated = rated[:min(max(fitting, CLOSEST), of.most)]
    clock()
    about = _about(of, conn, [h.session_id for h, _, _ in rated])
    wanted = [_units(p) for p in phrases]
    out = []
    for h, messages, worth in rated:
        best = max(range(len(messages)), key=lambda n: (any(_has(_units(messages[n][-1]), p) for p in wanted), worth[n]))
        others = sorted((n for n in range(len(messages)) if n != best and worth[n] > MINOR * worth[best]), key=lambda n: -worth[n])
        shown = sorted([best, *others[:SHOWN - 1]])
        out.append(Conversation(h.session_id, *about[h.session_id], h.fits, [
            Message(mid, at, who, me, _marked(body, terms, wanted, of.cut)) for mid, at, me, who, body in (messages[n] for n in shown)], messages[best][0]))
    return out


# ---------------------------------------------------------------- the search

def find(of: Source, conn, typed: str, person_id: int | None = None, names: bool = True, year: int | None = None, tz: str = "UTC") -> Lists:
    """What is found. of: PAGE, or what connected apps search. names: whether a typed name brings up the conversations with that person. year: only what began in it (year_of), in
    the time zone tz. NothingTyped when there is no word in it, TooLong when it takes more than SECONDS, but for a phrase that was found by then, of which
    that much is shown. To be called in a
    turn(). The transaction goes on as it was, with neither this limit nor the other settings."""
    try:
        with conn.transaction(force_rollback=True):
            return _find(of, conn, typed[:LONGEST], person_id, names, year, tz)
    except psycopg.errors.QueryCanceled:
        raise TooLong from None


def _find(of: Source, conn, typed: str, person_id: int | None, names: bool, year: int | None, tz: str) -> Lists:
    phrases, loose = _apart(typed)
    # Until find() ends. Postgres can't tell how many passages have some words, as it keeps no statistics of them, and
    # would read the whole table where the index has the answer at once
    conn.execute("SELECT set_config('jit', 'off', true), set_config('work_mem', '16MB', true), set_config('enable_seqscan', 'off', true)")
    clock = _Clock(conn)
    clock()
    total = conn.execute(f"SELECT count(*) FROM {of.passages}").fetchone()[0]
    terms = _terms(of, conn, phrases, loose, total, clock)
    if not terms:
        raise NothingTyped("Type at least one word or number.")
    if names:
        _named(conn, terms)
    whole = True
    if phrases:
        clock()
        having, _ = _compared(of, conn, terms, person_id, None, [t for t in terms if t.quoted], True, tz=tz)
        quoted = _Phrases(of, conn, phrases, clock)
        hits, whole = quoted.best([h for h in having if year in (None, h.year)])
        for h in hits:
            h.fits = True
        if not hits:  # nobody wrote it so: the closest are those with its words, in any form
            terms = _terms(of, conn, [], typed, total, clock)
            if names:
                _named(conn, terms)
    last = clock.to_show() if phrases and hits else None
    if not last:
        hits, years = _hits(of, conn, terms, person_id, clock, year, tz)
        for h in hits if phrases else ():
            h.fits = h.every = False
        clock()
    out = Lists()
    for name, first in (("theirs", True), ("others", False)):
        if first and person_id is None:
            continue
        own = [h for h in hits if h.first == first]
        fitting = sum(h.fits for h in own) if phrases else (own[0].of if own else 0)
        out[name] = Found(_conversations(of, conn, own[:LOOKED], terms, phrases, loose, *([last] if last else [])), fitting if whole else None,
                          bool(last) and first in quoted.stopped)
    if phrases:  # after what is shown, as it may take the time that is left
        years = quoted.years(having)
    out.years = dict(sorted(years.items(), reverse=True))
    return out


# ---------------------------------------------------------------- by meaning

def has_phrase(typed: str) -> bool:
    """Whether something stands in quotes: that asks for exactly these words, and nothing that is only close to them."""
    return bool(_apart(typed[:LONGEST])[0])


def has_words(typed: str) -> bool:
    return bool(search_index.words(typed[:LONGEST]))


def close(conn, vector: list[float], model: int, person_id: int | None = None, without=(), began: float | None = None,
          year: int | None = None, tz: str = "UTC") -> dict[str, list[Conversation]]:
    """The conversations closest in meaning to what was typed, in the lists that find() gives. vector: what the search model made of
    it, and model: which one that was, as only its own vectors can be compared. without: the conversations that are shown already. began:
    when the search began, if this is a part of it. year, tz, TooLong, and the rest, as for find()."""
    try:
        with conn.transaction(force_rollback=True):
            # Every passage is looked at, so no index of one of these tables is quicker than the whole of it
            conn.execute("SELECT set_config('jit', 'off', true), set_config('work_mem', '16MB', true)")
            clock = _Clock(conn, began)
            return {name: _close(conn, vector, model, person_id, first, [*without], clock, year, tz)
                    for name, first in (("theirs", True), ("others", False)) if person_id is not None or not first}
    except psycopg.errors.QueryCanceled:
        raise TooLong from None


def _close(conn, vector, model: int, person_id: int | None, first: bool, without: list[int], clock,
           year: int | None, tz: str) -> list[Conversation]:
    clock()
    best = conn.execute(
        f"""WITH may AS MATERIALIZED (
                SELECT ch.id FROM chats ch LEFT JOIN persons p ON p.id = ch.counterpart_person_id
                WHERE {eligible.CONVERSATION} AND {_THEIRS} = %(first)s),
            near AS MATERIALIZED (
                SELECT v.passage_id, t.session_id, v.closeness, v.vector FROM may JOIN passages t ON t.chat_id = may.id
                JOIN passage_vectors v ON v.passage_id = t.id {f"JOIN sessions s ON s.id = t.session_id AND {_YEAR} = %(year)s" if year else ""}
                WHERE v.embedding_model_id = %(model)s AND v.bits IS NOT NULL AND t.session_id <> ALL(%(without)s::bigint[])
                ORDER BY v.bits <~> binary_quantize(%(typed)s::halfvec(1024))::bit(1024) LIMIT %(candidates)s),
            rated AS (SELECT *, 1 - (vector <=> %(typed)s::halfvec(1024)) - %(off)s * closeness AS score FROM near),
            best AS (SELECT DISTINCT ON (session_id) session_id, passage_id, score FROM rated ORDER BY session_id, score DESC, passage_id)
            SELECT session_id, passage_id FROM best ORDER BY score DESC, session_id LIMIT %(most)s""",
        {"model": model, "person": person_id, "first": first, "without": without, "typed": json.dumps(vector), "off": COMMONPLACE,
         "candidates": CANDIDATES, "most": NEAR, "year": year, "tz": tz}).fetchall()
    clock()
    texts = _messages(PAGE, conn, [passage for _, passage in best])
    about = _about(PAGE, conn, [sid for sid, _ in best])
    again = passage_vectors.repeated(conn, {m[-1] for messages in texts.values() for m in messages})
    out = []
    for sid, passage in best:
        if sid not in about or not (messages := texts.get(passage)):  # it may not be searched any more, since a moment ago
            continue
        # What the model read of it. Which of these is the close one isn't known, so the longest are shown, as they say the most
        said = sorted((n for n, m in enumerate(messages) if m[-1] not in again), key=lambda n: -len(messages[n][-1]))[:SHOWN] or [0]
        out.append(Conversation(sid, *about[sid], False, [
            Message(mid, at, who, me, [(body[:CUT] + ("\u2026" if len(body) > CUT else ""), False)])
            for mid, at, me, who, body in (messages[n] for n in sorted(said))], messages[said[0]][0]))
    return out


def covered(conn) -> Covered | None:
    """How many messages a search looks at, of those there are, and what is left out. A photo without words counts, and
    nothing is found by it. None when counting them takes more than COUNTING."""
    try:
        with conn.transaction(force_rollback=True):  # which ends the limit too
            conn.execute("SELECT set_config('statement_timeout', %s, true), set_config('jit', 'off', true), set_config('work_mem', '16MB', true)",
                         (str(int(COUNTING * 1000)),))
            return _covered(conn)
    except psycopg.errors.QueryCanceled:
        return None


def _covered(conn) -> Covered:
    done = search_index._DONE
    # Conversations of a chat don't overlap, so a message is in the last one that began before it, or in none yet. They are put in
    # one row with the messages, as a look for each message would be too slow where someone wrote a hundred thousand
    ready, messages, chats_out, people_out = conn.execute(
        f"""WITH away AS MATERIALIZED (  -- what people who are kept out wrote in groups: in no figure
                SELECT m.sender_person_id AS person, m.chat_id, m.sent_at FROM messages m JOIN chats ch ON ch.id = m.chat_id
                LEFT JOIN persons p ON p.id = ch.counterpart_person_id
                WHERE m.sender_person_id IN (SELECT id FROM persons WHERE excluded OR forgotten_at IS NOT NULL)
                  AND coalesce(m.media_type, '') <> 'service' AND {eligible.CONVERSATION}),
            theirs AS MATERIALIZED (
                SELECT chat_id, began, count(*) AS n FROM (
                    SELECT chat_id, at, NOT message AS start, max(began) OVER earlier AS began, max(ended) OVER earlier AS ended FROM (
                        SELECT chat_id, sent_at AS at, true AS message, NULL::timestamptz AS began, NULL::timestamptz AS ended FROM away
                        UNION ALL SELECT chat_id, started_at, false, started_at, ended_at FROM sessions WHERE chat_id IN (SELECT chat_id FROM away)) x
                    WINDOW earlier AS (PARTITION BY chat_id ORDER BY at, message ROWS UNBOUNDED PRECEDING)) y
                WHERE NOT start AND at <= ended GROUP BY chat_id, began),
            counted AS (  -- FULL, as Postgres joins two long lists row by row where it expects short ones, and can't for this kind (#739).
                SELECT s.n - coalesce(t.n, 0) AS n, s.done FROM (  -- One of theirs is always in s too
                    SELECT s.chat_id, s.started_at AS began, s.message_count AS n, {done} IS TRUE AS done {search_index._FROM}) s
                FULL JOIN theirs t ON t.chat_id = s.chat_id AND t.began = s.began)
            SELECT coalesce(sum(n) FILTER (WHERE done), 0)::bigint, coalesce(sum(n), 0)::bigint,
                   (SELECT count(*) FROM chats ch LEFT JOIN persons p ON p.id = ch.counterpart_person_id
                     WHERE NOT {eligible.CONVERSATION} AND EXISTS (SELECT 1 FROM messages m WHERE m.chat_id = ch.id)),
                   (SELECT count(DISTINCT person) FROM away) FROM counted""").fetchone()
    coming = not readiness.demo() and conn.execute("""SELECT EXISTS (SELECT 1 FROM jobs WHERE type = 'post_import' AND status IN ('pending', 'running'))
                                 OR EXISTS (SELECT 1 FROM imports WHERE status = 'running')""").fetchone()[0]
    return Covered(messages, ready, chats_out, people_out, coming)
