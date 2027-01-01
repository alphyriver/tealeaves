"""The names of people you forgot, in other people's messages.

Forget keeps a keyed hash of each of a person's name forms, with no link to anyone (#255). A word, or up to three in a row, is
hashed the same way and looked up, so a name is found without being known: where a text may leave it becomes [NAME], as a
stranger's does (#598), and training leaves it out of what it learns instead of teaching it as an ordinary word. The key is
made from pseudonym.key, and each hash says which key it needs (id_key.mark). While one needs a key that isn't here, a text that
leaves waits, as nobody can say then whether such a name is in it.
"""
from __future__ import annotations

import hashlib
import hmac
import logging
import re
import unicodedata

from .. import config as cfg
from . import anonymiser as an
from . import id_key

log = logging.getLogger(__name__)

# Words a name is never learned from, nor kept: a contact called Joy or Will would teach the name model that every "joy" and
# "will" is a name.
ORDINARY = (an.COMMON_WORDS | an.COMMON_ENGLISH | an.ORDINARY_ENGLISH | an.STOPWORDS | an.ALL_TOWNS | an.COUNTRIES
            | an.APP_WORDS | an.CAPS_ALLOW)
_CJK = re.compile(r"[\u3400-\u9fff]")
_PLACEHOLDER = re.compile(r"unknown(?:\s+\S+)?", re.IGNORECASE)


def _keep(form: str) -> bool:
    if _CJK.search(form):
        return len(form) >= 2
    words = form.lower().split()
    return len(form) >= 3 and any(ch.isalpha() for ch in form) and not all(w in ORDINARY for w in words)


def _keep_forgotten(form: str) -> bool:
    """_keep for a forgotten person's names: also those of two letters in Hangul, kana, Thai and the like (#537)."""
    return _keep(form) or (len(form) == 2 and all(map(an.UNSPACED.match, form)))


def person_forms(display: str | None, nicknames, usernames, forgotten: bool = False) -> set[str]:
    """One person's name forms, lower-cased: the display name, its parts and runs of parts, nicknames and usernames,
    without ordinary words, very short words or the importer's "Unknown 123" placeholder. name_forms reads every
    person's with it, and Forget hashes a person's with it before their names go (#255). forgotten: for that, also the
    two-letter names and given names in scripts without spaces, which are too much of a piece of other words to learn from."""
    cands: set[str] = set()
    display = an.composed(" ".join((display or "").split()))
    if display and not _PLACEHOLDER.fullmatch(display):
        parts = display.split()
        cands |= {display, *parts}
        cands |= {" ".join(parts[i:i + n]) for n in range(2, len(parts)) for i in range(len(parts) - n + 1)}
    cands |= {" ".join(n.split()) for n in (nicknames or []) if n and n.strip()}
    cands |= {u.lstrip("@") for u in (usernames or []) if u}
    if forgotten and not _PLACEHOLDER.fullmatch(display):
        words = display.split()
        cands |= {*an.given_names(display), an.run_together(display) or ""}  # as the anonymiser finds them (#536)
        cands |= {w[-2:] for w in words if len(w) >= 3 and _CJK.search(w)}  # the given name of "陈小明" (#251)
        cands -= {"".join(words)} if an.only_roles(words) else set()
        cands -= {"우리"} if words[:1] == ["우리"] and len(words) > 1 else set()
        cands = {c for c in cands if not an.only_roles(c.split())}  # "엄마" in "민준 엄마" is an ordinary word
    return {f.lower() for f in map(an.composed, cands) if f and (_keep_forgotten if forgotten else _keep)(f)}


FORGOTTEN_LABEL = b"tealeaves forgotten names\0"


def forgotten_key() -> bytes | None:
    """The key forgotten names are hashed with, or None when pseudonym.key can't be read."""
    try:
        secret = cfg.read_secret("pseudonym.key", required=False)
    except Exception:  # an unreadable secrets folder: nothing is hashed
        return None
    return hashlib.sha256(FORGOTTEN_LABEL + secret.encode()).digest() if secret else None


def form_hash(key: bytes, form: str) -> bytes:
    return _hash(key, an.composed(form))


def _hash(key: bytes, form: str) -> bytes:
    return hmac.digest(key, " ".join(form.split()).lower().encode(), "sha256")


def _plain(form: str) -> str:
    """form with the usual one of the signs that can be between two words, and a straight apostrophe."""
    return an.signs_read(form).replace("\u2019", "'").replace(an.HIDDEN, "")


def forget_names(conn, display: str | None, nicknames, usernames, also=()) -> int:
    """Keep the hashes of one person's name forms (Forget calls this before it blanks them); how many there were.
    also: other names they go by whose parts count too, as those of an export's account. Without pseudonym.key nothing is
    kept, and Forget goes on."""
    key = forgotten_key()
    forms = person_forms(display, nicknames, usernames, forgotten=True).union(
        *(person_forms(name, None, None, forgotten=True) for name in also))
    if key is None:
        if forms:
            log.warning("pseudonym.key can't be read, so %d name forms of a forgotten person weren't kept", len(forms))
        return 0
    k = id_key.key()
    with conn.cursor() as cur:
        cur.executemany("""INSERT INTO forgotten_name_hashes (hash, key_mark) VALUES (%s, %s)
                           ON CONFLICT (hash) DO UPDATE SET key_mark = EXCLUDED.key_mark""",
                        [(form_hash(key, f), k and id_key.mark(k)) for f in sorted(forms | set(map(_plain, forms)))])
    return len(forms)


# ---------------------------------------------------------------- finding them

CHINESE_CHARS, UNSPACED_CHARS = 4, 16  # of the longest name looked for inside a run of Chinese characters, or of others too
WORDS, PIECES = 3, 8  # the longest name looked for, in words with a space between them and in all its pieces
_MARKS = "".join(chr(c) for c in range(0x300, 0xac00) if unicodedata.category(chr(c)).startswith("M")  # vowel signs, as in Hindi
                 and not an._LOOSE_ACCENT.match(chr(c)) and not an.UNSPACED.match(chr(c)))
_PIECE = re.compile(rf"[{an._LATIN_LETTERS}]+|\d+|(?:(?![{an._LATIN_LETTERS}]){an._LETTER}[{_MARKS}]*)+|[{an._UNSPACED}]+")
_UNSPACED_RUN = re.compile(f"[{an._UNSPACED}]+")
_SIGNS = re.compile(rf"(?:[ _-]|{an._DOT})+")
_DIGIT = re.compile(r"\d")


class Forgotten:
    """Finds forgotten people's names in a text by their hashes: each run of one to WORDS words on a line, with any signs between
    them, and each run of letters of scripts without spaces, that could have been a name form (_keep_forgotten) is hashed and
    looked up: two to CHINESE_CHARS Chinese characters, or up to UNSPACED_CHARS letters where others, such as kana, Hangul or
    Thai, are among them (#537). waiting: how many hashes need another key than the one here."""

    def __init__(self, key: bytes | None, hashes: set[bytes], waiting: int = 0):
        self.key, self.hashes, self.waiting = key, hashes, waiting
        self._looked: dict[str, bool] = {}

    @classmethod
    def load(cls, conn) -> Forgotten:
        rows = conn.execute("SELECT hash, key_mark FROM forgotten_name_hashes").fetchall()
        if not rows:
            return cls(None, set())
        k = id_key.key()
        here, over = k and id_key.mark(k), set(cfg.get_state(conn, id_key.GIVEN_UP, []))
        return cls(forgotten_key(), {bytes(h) for h, mark in rows if mark in (None, here)},
                   sum(mark not in (None, here) and mark not in over for _h, mark in rows))

    def __bool__(self) -> bool:
        return bool(self.key and self.hashes)

    def _kept(self, form: str) -> bool:
        """Whether form is one of them, also when it was kept before #526 with its accents as separate characters."""
        if (known := self._looked.get(form)) is None:
            if len(self._looked) > 200_000:
                self._looked.clear()
            apart = unicodedata.normalize("NFD", form)
            known = self._looked[form] = _hash(self.key, an.composed(form)) in self.hashes \
                or (apart != form and _hash(self.key, apart) in self.hashes)
        return known

    def is_one(self, name: str) -> bool:
        """Whether name, as a check found it, is one of them as a whole."""
        name = an.composed(name).strip().lstrip("@").lower()
        return bool(self) and any(_keep_forgotten(f) and self._kept(f) for f in {name, _plain(name), _SIGNS.sub(" ", _plain(name))})

    def spans(self, text: str) -> list[tuple[int, int]]:
        """Where they are in text, which is as composed() has it or an ApartView's."""
        if not self:
            return []
        return sorted({*self._in_words(text), *self._in_runs(text)})

    def _in_words(self, text: str):
        read = an.signs_read(text).replace("\u2019", "'")
        pieces = [(*m.span(), m.group(0).lower()) for m in _PIECE.finditer(read)]
        ordinary = [w in ORDINARY or w.isdigit() for _s, _e, w in pieces]
        for i, (s, e, w) in enumerate(pieces):
            if not ordinary[i] and self._is_name(read, s, e, {w, text[s:e].lower()}):
                yield self._with_at(read, s), e
            # Longer ones, each as it is written and, whatever signs are between its words, with a space or a - there
            written, others, words, nothing_but = w, {" ": w, "-": w}, 1, ordinary[i]
            for j in range(i + 1, min(i + PIECES, len(pieces))):
                start, end, word = pieces[j]
                gap = read[pieces[j - 1][1]:start]
                if len(gap) > 4 or "\n" in gap or ":" in gap:
                    break  # another line, or what a speaker says
                shown = gap.replace(an.HIDDEN, "")
                words += " " in shown
                if words > WORDS:
                    break
                written += " ".join(shown.split(" ")) + word
                for sign in others:
                    others[sign] += (sign if _SIGNS.fullmatch(shown) else shown) + word
                nothing_but = nothing_but and ordinary[j]
                if not nothing_but and self._is_name(read, s, end, {written, *others.values(), text[s:end].lower()}):
                    yield self._with_at(read, s), end

    @staticmethod
    def _with_at(read: str, s: int) -> int:
        return s - 1 if s and read[s - 1] == "@" and not (s > 1 and read[s - 2].isalnum()) else s

    def _is_name(self, read: str, s: int, e: int, forms: set[str]) -> bool:
        """Whether read[s:e] is one in any of these forms, and isn't an ordinary word there."""
        if not any(_keep_forgotten(f) and self._kept(f) for f in forms):
            return False
        words = an.words_of(read[s:e])
        if all(w in an.EVERYDAY_NAMES or w in ORDINARY or w.isdigit() for w in words):
            return an._capital_fits(read, s, e)  # "good" and "love" are words; "dinner with Good" has a name
        if an.UNSPACED.fullmatch(read[s]) and e - s == 2:
            return _given_fits(read, s, e)
        short = sum(ch.isalpha() for ch in read[s:e]) <= an.SHORT and not _DIGIT.search(read, s, e)
        return not short or an._short_name_fits(read, s, e)

    def _in_runs(self, text: str):
        for m in _UNSPACED_RUN.finditer(text):
            run = m.group(0)
            other = [i for i, ch in enumerate(run) if not _CJK.match(ch)] + [len(run)]  # where letters but Chinese ones are
            for i in range(len(run)):
                if other[0] < i:
                    other.pop(0)
                for n in range(2, min(UNSPACED_CHARS, len(run) - i) + 1):
                    if n > CHINESE_CHARS and other[0] >= i + n:
                        continue
                    if self._kept(run[i:i + n]) and (n > 2 or _given_fits(text, m.start() + i, m.start() + i + n)):
                        yield m.start() + i, m.start() + i + n


def _given_fits(text: str, s: int, e: int) -> bool:
    """Whether two letters are a name there: in Hangul or kana only as a word, as they are a piece of many others (#536)."""
    return not any(letter.match(text, s) for letter, _before, _after in an._AROUND_GIVEN) or an._given_name_fits(text, s, e)
