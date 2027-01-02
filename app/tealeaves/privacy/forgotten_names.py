"""The names of people you forgot, in other people's messages.

Forget keeps a keyed hash of each of a person's name forms, with no link to anyone (#255). A word, or up to three in a row, is
hashed the same way and looked up, so a name is found without being known: where a text may leave it becomes [NAME], as a
stranger's does (#598), and training leaves it out of what it learns instead of teaching it as an ordinary word. The key is
made from pseudonym.key, and each hash says which key it needs (id_key.mark). While one needs a key that isn't here, a text that
leaves waits, as nobody can say then whether such a name is in it.
"""
from __future__ import annotations

import base64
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
    """_keep for a forgotten person's names: also those of two letters in Hangul, kana, Thai and the like (#537), and a name of two
    words or more that are all ordinary words, as "Ah Boy" or "Will Young". Alone, such a word is left out."""
    return _keep_part(form) or _of_words(form)


def _keep_part(form: str) -> bool:
    """_keep_forgotten for a part of a name: of ordinary words alone, only common surnames and the like, as "Ben Lim", and not
    the "tan may" of Tan May Ling."""
    return _keep(form) or (len(form) == 2 and all(map(an.UNSPACED.match, form))) \
        or (_of_words(form) and _NAMES_TOO.issuperset(form.lower().split()))


def _of_words(form: str) -> bool:
    words = form.lower().split()
    return sum(len(w) > 1 and w.isalpha() for w in words) > 1 and not _SMALL_WORDS.issuperset(words)


_SMALL_WORDS = an.STOPWORDS - (an.COMMON_WORDS - {"the", "and", "can"})
_NAMES_TOO = an.COMMON_WORDS - an.ORDINARY_ENGLISH - an.STOPWORDS - {"will", "april", "june", "jun", "rose", "jade", "joy"}  # Lim, Tan
_ASKS_A_CAPITAL = an.STOPWORDS | {"will", "may", "can", "the", "and"}  # beside those too: "he will tan easily"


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
    whole = {an.composed(n) for n in (display, *(" ".join(n.split()) for n in nicknames or [] if n))} if forgotten else set()
    return {f.lower() for f in map(an.composed, cands) if f and (_keep_forgotten if f in whole else _keep_part if forgotten else _keep)(f)}


FORGOTTEN_LABEL = b"tealeaves forgotten names\0"


def forgotten_key() -> bytes | None:
    """The key forgotten names are hashed with, or None when pseudonym.key can't be read."""
    return next(iter(forgotten_keys()), None)


def forgotten_keys() -> list[bytes]:
    """forgotten_key(), and the one that this file gave before 0.14.0 if that was another. It was made from the text in
    pseudonym.key, and a file with a line break in the key is the same key to everything else, so it is made from the key as
    Fernet writes it."""
    try:
        secret = cfg.read_secret("pseudonym.key", required=False)
    except Exception:  # an unreadable secrets folder: nothing is hashed
        return []
    if not secret:
        return []
    raw = id_key.secret_in(secret)
    texts = dict.fromkeys([*([base64.urlsafe_b64encode(raw).decode()] if raw else []), secret])
    return [hashlib.sha256(FORGOTTEN_LABEL + text.encode()).digest() for text in texts]


def form_hash(key: bytes, form: str) -> bytes:
    return _hash(key, an.composed(form))


def _hash(key: bytes, form: str) -> bytes:
    return hmac.digest(key, " ".join(form.split()).lower().encode(), "sha256")


def _plain(form: str) -> str:
    """form in small letters, with the usual one of the signs that can be between two words, and a straight apostrophe."""
    return an.signs_read(form).translate(_READ_TOO).lower().replace("i\u0307", "i").replace(an.HIDDEN, "")


_READ_TOO = an._LIKE_ASCII | {0x2019: "'"}


def _also(form: str) -> set[str]:
    """form, and the other ways that a contact's name is found in: with a space for a low line or a dot between its words, and
    without the signs around it, each also without its accents."""
    plain = _plain(form)
    spaced, keep = " ".join(_LINES_AND_DOTS.sub(" ", plain).split()), _keep_forgotten if " " in form else _keep_part
    return {form, *(f for w in (plain, spaced) for t in (w, _trimmed(w)) for f in (t, an.without_accents(t)) if keep(f))}


_LINES_AND_DOTS = re.compile(f"_|{an._DOT}")


def _trimmed(form: str) -> str:
    """form without what isn't a letter, a vowel sign or a digit at its ends."""
    there = [i for i, ch in enumerate(form) if ch.isalnum() or unicodedata.category(ch).startswith("M")]
    return form[there[0]:there[-1] + 1] if there else ""


def forget_names(conn, display: str | None, nicknames, usernames, also=()) -> int:
    """Keep the hashes of one person's name forms (Forget calls this before it blanks them); how many there were.
    also: other names they go by whose parts count too, as those of an export's account. Without pseudonym.key nothing is
    kept, and Forget goes on."""
    key = forgotten_key()
    # Its words count with a _ (#651) or a dot between them too, and those of "J.Z. Vexmar" as it is
    names = [n for name in (display, *also) if name for n in {name, name.replace("_", " "), _LINES_AND_DOTS.sub(" ", name)}]
    forms = person_forms(None, nicknames, usernames, forgotten=True).union(*(person_forms(n, None, None, forgotten=True) for n in names))
    if key is None:
        if forms:
            log.warning("pseudonym.key can't be read, so %d name forms of a forgotten person weren't kept", len(forms))
        return 0
    k = id_key.key()
    with conn.cursor() as cur:
        cur.executemany("""INSERT INTO forgotten_name_hashes (hash, key_mark) VALUES (%s, %s)
                           ON CONFLICT (hash) DO UPDATE SET key_mark = EXCLUDED.key_mark""",
                        [(form_hash(key, f), k and id_key.mark(k)) for f in sorted(set().union(*map(_also, forms)))])
    return len(forms)


FINDS_REMOVED = "forgotten_finds_removed"  # in app state: the finds from before 0.14.0 were looked through


def _someones_names(conn) -> set[str]:
    """Every name of the people who are here, and yours, with its parts. Also what they were called before they were merged."""
    from ..db import unnamed
    from ..people_merge import other_names
    from . import own_names

    names = [n for n, in conn.execute(
        """SELECT display_name FROM persons WHERE forgotten_at IS NULL
           UNION SELECT unnest(nicknames) FROM persons WHERE forgotten_at IS NULL
           UNION SELECT h.username FROM handles h JOIN persons p ON p.id = h.person_id WHERE p.forgotten_at IS NULL
           UNION SELECT substr(h.platform_user_id, 6) FROM handles h JOIN persons p ON p.id = h.person_id
                 WHERE p.forgotten_at IS NULL AND h.platform_user_id LIKE 'name:%'""") if n and not unnamed(n)]
    names += [n for _pid, n in other_names(conn) if n] + [title for _id, title in an.unlinked_titles(conn)] + [value for _id, _kind, value in own_names.of_others(conn)]
    names += [n for kind in own_names.known(conn) for n in kind] + [n for n in cfg.Config.load(conn).get("me.names") or [] if n]
    return {f for name in names for n in (name, _PARTS_A_NAME.sub(" ", name))
            for form in {n.lower(), *person_forms(n, [n], [n], forgotten=True)} for f in _whole(form)}


_PARTS_A_NAME = re.compile(rf"[-_/]|{an._DOT}")


def _whole(name: str) -> set[str]:
    """Every way that a whole name can have been kept in."""
    name = name.lower().lstrip("@")
    return {*_also(name), " ".join(_SIGNS.sub(" ", _plain(name)).split())}


def remove_finds(conn) -> int | None:
    """Delete the saved finds that are exactly the name of someone you forgot and nobody else's here, and say how many (#598).
    They had no link to a person, so Forget couldn't tell. From then on the name is replaced by its hash, so one stays that is found
    less often that way: one with a word in it that isn't found on its own, as it is an everyday word too or has two letters. None when
    it can't be told, as names wait for another key."""
    there = Forgotten.load(conn)
    if there.waiting:
        return None
    if not there:
        return 0
    keys, others, gone = an.Keyring.load(), None, []
    for rid, enc in conn.execute("SELECT id, real_value_enc FROM pseudonyms WHERE source IN ('presidio', 'llm_sweep', 'name_model')").fetchall():
        try:
            name = an.composed(keys.dec(enc)).strip()
        except Exception:  # noqa: S112 - saved with another key: nobody can read it
            continue
        forms = _whole(name)
        if not any(map(there.is_kept, forms)) or not there.finds_alone(name):
            continue
        others = _someones_names(conn) if others is None else others
        if not forms & others:
            gone.append(rid)
    conn.execute("DELETE FROM pseudonyms WHERE id = ANY(%s)", (gone,))
    return len(gone)


def remove_finds_once(conn) -> None:
    """remove_finds for people forgotten before 0.14.0, at the first start with the right key. For later ones, Forget does it."""
    if cfg.get_state(conn, FINDS_REMOVED):
        return
    if (n := remove_finds(conn)) is None:
        return  # at a later start
    if n:
        log.info("%d saved finds that were the name of someone you forgot are deleted", n)
    cfg.set_state(conn, FINDS_REMOVED, True)


# ---------------------------------------------------------------- finding them

# Of the longest name looked for inside a run of Chinese characters, of Hangul, or of others too
CHINESE_CHARS, HANGUL_CHARS, UNSPACED_CHARS = 4, 8, 16
WORDS, PIECES = 5, 10  # the longest name looked for, in words with a space between them and in all its pieces
_MARKS = "".join(chr(c) for c in range(0x300, 0xac00) if unicodedata.category(chr(c)).startswith("M")  # vowel signs, as in Hindi
                 and not an._LOOSE_ACCENT.match(chr(c)) and not an.UNSPACED.match(chr(c)))
_PIECE = re.compile(rf"[{an._LATIN_LETTERS}]+|\d+|(?:(?![{an._LATIN_LETTERS}]){an._LETTER}[{_MARKS}]*)+|[{an._UNSPACED}]+")
_UNSPACED_RUN = re.compile(f"[{an._UNSPACED}]+")
_SIGNS = re.compile(rf"(?:[ _-]|{an._DOT})+")
_DIGIT = re.compile(r"\d")
_HANGUL_ONLY = re.compile(f"[{an._HANGUL}]+")
_BELONGS = re.compile(r"['\u2019]s$", re.IGNORECASE)
TEXTS = 64  # read last, whose names are kept: a text is read again after each of the checks


def _read_alone(name: str) -> list[str]:
    """What has to be found on its own for a name to be found however it is written: its words or, of a username, all of them
    with spaces between them."""
    words = an.words_of(name)
    return [" ".join(words)] if re.search(r"[_\d]", name) and not re.search(r"\s", name) else words


class Forgotten:
    """Finds forgotten people's names in a text by their hashes: each run of one to WORDS words on a line, with any signs between
    them, and each run of letters of scripts without spaces, that could have been a name form (_keep_forgotten) is hashed and
    looked up: two to CHINESE_CHARS Chinese characters, up to HANGUL_CHARS of Hangul alone, or up to UNSPACED_CHARS letters where
    others, such as kana or Thai, are among them (#537). waiting: how many hashes need another key than the one here."""

    def __init__(self, key: bytes | None, hashes: set[bytes], waiting: int = 0, before: bytes | None = None):
        """before: the key that this pseudonym.key gave before 0.14.0, if that was another one."""
        self.key, self.hashes, self.waiting = key, hashes, waiting
        self.keys = [k for k in (key, before) if k]
        self.rows = len(hashes)  # how many there were when they were read, also those that need another key
        self.any_case = False  # whether a name of ordinary words, as "Will Young", counts in small letters too
        self._looked: dict[str, bool] = {}
        self._read: dict[str, list[tuple[int, int]]] = {}

    @classmethod
    def load(cls, conn) -> Forgotten:
        rows = conn.execute("SELECT hash, key_mark FROM forgotten_name_hashes").fetchall()
        if not rows:
            return cls(None, set())
        k, waits = id_key.key(), id_key.names_wait_for(conn)
        here = k and id_key.mark(k)
        there = cls(forgotten_key(), {bytes(h) for h, mark in rows if mark in (None, here)}, sum((mark or "") in waits for _h, mark in rows),
                    *forgotten_keys()[1:])
        there.rows = len(rows)
        return there

    def more_since(self, conn) -> bool:
        """Whether someone was forgotten since these were read."""
        return conn.execute("SELECT count(*) FROM forgotten_name_hashes").fetchone()[0] != self.rows

    def __bool__(self) -> bool:
        return bool(self.key and self.hashes)

    def _kept(self, form: str) -> bool:
        """Whether form is one of them, also when it was kept before #526 with its accents as separate characters."""
        if (known := self._looked.get(form)) is None:
            if len(self._looked) > 200_000:
                self._looked.clear()
            apart = unicodedata.normalize("NFD", form)
            known = self._looked[form] = any(_hash(k, f) in self.hashes for k in self.keys for f in {an.composed(form), apart})
        return known

    def is_kept(self, form: str) -> bool:
        """Whether a name in this form, whole, is one of them."""
        return _keep_forgotten(form) and self._kept(form)

    def finds_alone(self, name: str) -> bool:
        """Whether name, as a check found it, needs no stand-in of its own, as all of it is found here wherever it is: whole, and
        each word of it too. Another one is saved as any find is, or a later text would show the rest of it: the surname of
        somebody else, or a word that is found only with a capital."""
        name = _BELONGS.sub("", an.composed(name).strip()).lstrip("@")
        return bool(self) and bool(name) and all(self.spans(w) == [(0, len(w))] for w in (name, *_read_alone(name)))

    def as_hash(self, name: str) -> str:
        return form_hash(self.key, _plain(name)).hex()

    def spans(self, text: str) -> list[tuple[int, int]]:
        """Where they are in text, which is as composed() has it or an ApartView's."""
        if not self:
            return []
        if text not in self._read:
            while len(self._read) >= TEXTS:
                del self._read[next(iter(self._read))]
            found, longest = [], 0
            for s, e in sorted({*self._in_words(text), *self._in_runs(text)}, key=lambda x: (x[0], -x[1])):
                if e > longest:  # not one inside another
                    found.append((s, e))
                    longest = e
            self._read[text] = found
        return self._read[text]

    def _in_words(self, text: str):
        read = an.signs_read(text).translate(_READ_TOO)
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
                if "\n" in gap or ":" in gap or len(gap) > 4 and gap.strip(" _-\xad"):
                    break  # another line, or what a speaker says
                shown = gap.replace(an.HIDDEN, "")
                words += " " in shown
                if words > WORDS:
                    break
                written += " ".join(shown.split(" ")) + word
                for sign in others:
                    others[sign] += (sign if _SIGNS.fullmatch(shown) else shown) + word
                nothing_but = nothing_but and ordinary[j]
                forms = {written, *others.values(), text[s:end].lower()}
                if nothing_but:  # a name such as "sunny_day" is only found as it is written
                    spaced = others[" "]
                    others_too = set(spaced.split())
                    found = (" " not in written and self._kept(written)) or (
                        _of_words(spaced) and ". " not in written and self._kept(spaced) and (
                            self.any_case or not _NAMES_TOO.isdisjoint(others_too) and _ASKS_A_CAPITAL.isdisjoint(others_too)
                            or an._capital_fits(read, s, end)))
                else:
                    found = self._is_name(read, s, end, forms)
                if found:
                    yield self._with_at(read, s), end

    @staticmethod
    def _with_at(read: str, s: int) -> int:
        return s - 1 if s and read[s - 1] == "@" and not (s > 1 and read[s - 2].isalnum()) else s

    def _is_name(self, read: str, s: int, e: int, forms: set[str]) -> bool:
        """Whether read[s:e] is one in any of these forms, and isn't an ordinary word there."""
        if not any(_keep_forgotten(f) and self._kept(f) for f in forms):
            return False
        words = an.words_of(read[s:e])
        if (len(words) == 1 or " " in read[s:e]) and not _DIGIT.search(read, s, e) and all(w in an.EVERYDAY_NAMES or w in ORDINARY or w.isdigit() for w in words):
            return an._capital_fits(read, s, e)  # "good" and "love" are words; "dinner with Good" has a name
        if an.UNSPACED.fullmatch(read[s]) and e - s == 2:
            return _given_fits(read, s, e)
        short = sum(ch.isalpha() for ch in read[s:e]) <= an.SHORT and not _DIGIT.search(read, s, e)
        return not short or an._short_name_fits(read, s, e)

    def _in_runs(self, text: str):
        where = range(len(text) + 1)
        if an.HIDDEN in (read := an.signs_read(text)):  # signs that don't show can be between any two letters
            where = [i for i, ch in enumerate(read) if ch != an.HIDDEN] + [len(text)]
            text = "".join(text[i] for i in where[:-1])
        for m in _UNSPACED_RUN.finditer(text):
            run = m.group(0)
            most = HANGUL_CHARS if _HANGUL_ONLY.fullmatch(run) else UNSPACED_CHARS
            other = [i for i, ch in enumerate(run) if not _CJK.match(ch)] + [len(run)]  # where letters but Chinese ones are
            for i in range(len(run)):
                if other[0] < i:
                    other.pop(0)
                for n in range(2, min(most, len(run) - i) + 1):
                    if n > CHINESE_CHARS and other[0] >= i + n:
                        continue
                    if self._kept(run[i:i + n]) and (n > 2 or _given_fits(text, m.start() + i, m.start() + i + n)):
                        yield where[m.start() + i], where[m.start() + i + n - 1] + 1


def _given_fits(text: str, s: int, e: int) -> bool:
    """Whether two letters are a name there: in Hangul or kana only as a word, as they are a piece of many others (#536)."""
    return not any(letter.match(text, s) for letter, _before, _after in an._AROUND_GIVEN) or an._given_name_fits(text, s, e)
