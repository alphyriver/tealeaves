"""The anonymising layer. Every byte that leaves the server goes through pseudonymise().

Passes, in order:
1. Known names: every person's display name (and its parts), Telegram usernames, saved nicknames
   and your own names, which become Self: those your export or Telegram account gives (own_names.py) and those from
   Settings, Account (me.names). With them go the names of people you forgot, found by their hashes (forgotten_names.py):
   those become [NAME], as the app can't say whose they are, nor that it knows them.
2. Pattern and NER pass: emails, URLs, international phone numbers, street addresses, codes and dates; the
   patterns of each country set in anonymiser.regions (#204), such as Singapore's (sg: towns, phone numbers, NRIC
   and FIN, postal codes, block and unit numbers); then Presidio with spaCy for names, places and organisations when installed.
   With anonymiser.name_model.enabled on, the name-detection model (names.py, #67) reads the text too, and every
   name it finds is replaced, lower case included.
3. Local LLM sweep: the local reader model lists anything still identifying; its finds are saved so
   pass 1 catches them next time.

People become stable tokens (Person_017), the account owner is always Self, organisations become Org_004,
places become Place_003 (countries stay as written; the towns of a region that is switched on always become
one), and numbers, emails,
URLs and ID numbers become typed placeholders such as [PHONE]. Real values are stored encrypted with a key
that lives in the secrets folder, never in Postgres.
"""
from __future__ import annotations

import copy
import ctypes
import hashlib
import hmac
import json
import logging
import re
import functools
import itertools
import threading
import time
import unicodedata
from bisect import bisect_left, bisect_right
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass, field, replace

import psycopg
from cryptography.fernet import Fernet

from .. import __version__, config as cfg
from .. import logs
from ..db import NO_NAME
from ..llm import PlaceUnsaid
from . import names as name_model
from . import own_names
from .as_written import AsWritten, left_out_now, names_of

log = logging.getLogger(__name__)

SELF_TOKEN = "Self"


def composed(text: str) -> str:
    """text with each accented letter as one character (Unicode NFC), the form that names and texts are compared in (#526).
    A letter with a separate accent after it looks the same but is another string, and no pattern here reads the accent as
    part of a word."""
    return unicodedata.normalize("NFC", text)


def apart(text: str) -> str:
    """text with each accent as a character of its own (NFD)."""
    return unicodedata.normalize("NFD", text)


# Accents for any letter, and the two of kana. Thai, Hindi, Burmese and others have marks of their own in most words, which
# are the same in both forms, so reading those apart would find nothing more.
_LOOSE_ACCENT = re.compile("[\u0300-\u036f\u1ab0-\u1aff\u1dc0-\u1dff\u20d0-\u20ff\u3099\u309a\ufe20-\ufe2f]")


def has_loose_accents(text: str) -> bool:
    """Whether an accent in text is a character of its own, also one that no letter takes, as in a lower-case "İ"."""
    return not unicodedata.is_normalized("NFC", text) or _LOOSE_ACCENT.search(text) is not None


class ApartView:
    """A composed text with its accents apart again, for one that was written that way. A loose accent ends a word, so some
    things are found only here: "vexmar" in "zoëvexmar", and "jose" in "josé". What either form shows is replaced."""

    def __init__(self, text: str):
        self.text = apart(text)
        self.starts: list[int] = []  # for each character of self.text, where its letter starts and ends in text
        self.ends: list[int] = []
        start = 0
        while start < len(text):
            end = start + 1
            while end < len(text) and unicodedata.combining(text[end]):  # an accent that has no letter to become one with
                end += 1
            n = len(apart(text[start:end]))
            self.starts += [start] * n
            self.ends += [end] * n
            start = end

    def composed_spans(self, spans) -> list[tuple]:
        """spans of self.text as spans of the composed text, each letter in them whole."""
        return [(self.starts[s], self.ends[e - 1], *rest) for s, e, *rest in spans]

    def mid_word(self, s: int, e: int) -> bool:
        """mid_word of the composed text's s and e, where a loose accent ends a word."""
        return mid_word(self.text, bisect_left(self.starts, s), bisect_right(self.ends, e))


# Where a word ends (#489). Not \b or \w: to those a Chinese character is a letter like any other, so a name in Latin
# letters written right beside one would be the middle of a longer word.
_LATIN_LETTERS = r"A-Za-z\u00aa\u00ba\u00c0-\u00d6\u00d8-\u00f6\u00f8-\u02af\u1e00-\u1eff"  # accented ones too: Zoë, Nguyễn
_LATIN = _LATIN_LETTERS + "0-9_"
# Scripts whose words run on into what is beside them: Thai, Lao, Tibetan, Burmese, Khmer, Chinese, Japanese, and Korean,
# whose particles are written onto a name.
_UNSPACED = (r"\u0e00-\u0fff\u1000-\u109f\u1100-\u11ff\u1780-\u17ff\u3005-\u3007\u3040-\u31ff\u3400-\u4dbf\u4e00-\u9fff"
             r"\ua960-\ua97f\uac00-\ud7ff\uf900-\ufaff\uff66-\uffdc\U00020000-\U0003ffff")
_LATIN_CHAR = re.compile(f"[{_LATIN}]")
UNSPACED = re.compile(f"[{_UNSPACED}]")
WORD_START, WORD_END = f"(?<![{_LATIN}])", f"(?![{_LATIN}])"  # around a word that starts and ends with a Latin letter or digit
_LETTER = rf"[^\W\d_{_UNSPACED}]"  # of a word written with spaces around it, in any script


def _longer(ch: str, digits: bool = True) -> str:
    """The characters that make a word longer where it starts or ends with ch, for a pattern's []."""
    if _LATIN_CHAR.match(ch):
        return _LATIN if digits else _LATIN_LETTERS
    return ("^\\W" if digits else "^\\W\\d_") + _UNSPACED + (_LATIN_LETTERS if ch.isalnum() else "")


def whole_words(words, spaces: bool | str = False, before: str = "", not_after: str = "@", digits: bool = True) -> str:
    """A pattern for any of words, the longest first, where it isn't part of a longer word. A word ends where the script
    changes: Latin letters go on only with Latin ones, and others, such as Cyrillic, only with letters that aren't Latin;
    digits and _ go with both. One with a letter of a script without spaces in it is found anywhere. spaces: any run of
    spaces between its words, or of what this pattern says. before: a pattern that may come before a word. not_after: signs
    that a word doesn't count after. digits: False where a digit or _ after a word doesn't make it longer. Nothing is found for no words."""
    groups: dict[str, list[str]] = {"": []}
    for w in sorted(filter(None, words), key=len, reverse=True):
        escaped = re.escape(w).replace(r"\ ", r"\s+" if spaces is True else spaces) if spaces else re.escape(w)
        if UNSPACED.search(w):
            groups[""].append(escaped)
            continue
        groups.setdefault(_longer(w[0]), []).append(f"{escaped}(?![{_longer(w[-1], digits)}])")
    after = f"(?<![{not_after}])" if not_after else ""
    return "|".join((f"(?<![{start}]){after}{before}" if start else "") + f"(?:{'|'.join(alts)})"
                    for start, alts in groups.items() if alts) or "(?!)"


# How a known name is found (#489, #534). As whole_words finds it, and also with a digit right beside it: "vexmar3". A
# pattern of whole_words takes ten times as long to make as one with \w, which counts when there is one for each of
# thousands of names. So most names have one with \w, for a reading of the text without the letters and digits that don't
# make them longer: each of those is a sign that no name has, and every other character stays where it was.
_READINGS = {
    "latin": re.compile(rf"[^\W{_LATIN}]|\d"), "latin with digits": re.compile(rf"[^\W{_LATIN}]"),
    "other": re.compile(rf"(?!\u30fb)[{_LATIN_LETTERS}{_UNSPACED}]|\d"),  # but for the dot between two words of kana
    "other with digits": re.compile(rf"(?!\u30fb)[{_LATIN_LETTERS}{_UNSPACED}]"),
}
SHORT = 3  # letters of a name that is too short to be told from a unit or a code beside a digit: "10min", "B2"


@dataclass(frozen=True, slots=True)
class NameFinder:
    """How one known name is found in a text."""
    pattern: re.Pattern
    reading: str                                          # which of readings() the pattern is for
    fits: Callable[[str, int, int], bool] | None = None   # whether text[s:e], which the pattern found, is the name there
    plain: str = ""                                       # an ASCII name in lower case, to pass over most texts quickly
    as_written: bool = False                              # whether it reads the text's own signs, not those of signs_read()
    letters: str = ""                                     # letters_of() the name
    spread: Callable[[], "NameFinder"] | None = None      # what finds it with signs that don't show between its letters

    def find(self, readings: dict[str, str]):
        """The matches in a text, given as readings() has it."""
        if readings[LETTERS] and self.spread and self.letters in readings[LETTERS]:
            for m in self.spread().pattern.finditer(readings[self.reading]):
                if HIDDEN in m.group(0) and (self.fits is None or self.fits(readings[AS_IT_IS], *m.span())):
                    yield m
        if self.plain not in readings[LOWER]:
            return
        reading = self.reading
        if self.as_written and (reading := f"{reading}, {AS_WRITTEN}") not in readings:
            left_out = _READINGS.get(self.reading)
            readings[reading] = left_out.sub("\0", readings[AS_WRITTEN]) if left_out else readings[AS_WRITTEN]
        for m in self.pattern.finditer(readings[reading]):
            if self.fits is None or self.fits(readings[AS_IT_IS], *m.span()):
                yield m


AS_IT_IS, LOWER, AS_WRITTEN, LETTERS = "as it is", "lower case", "as written", "letters"
# The letters that a pattern in any case takes for an ASCII one and lower() doesn't: a dotted capital I, a dotless i, a long s
_LIKE_ASCII = str.maketrans("\u0130\u0131\u017f", "iis")


def readings(text: str) -> dict[str, str]:
    """text as each NameFinder reads it, its signs as signs_read() has them but for AS_WRITTEN. All but LOWER and
    LETTERS have every character where it is in text. LETTERS is empty unless a sign that doesn't show is inside a word."""
    written, text = text, signs_read(text)
    return {AS_WRITTEN: written, AS_IT_IS: text, LOWER: text.translate(_LIKE_ASCII).lower(),
            LETTERS: letters_of(text) if _IN_A_WORD.search(text) else "",
            **{reading: left_out.sub("\0", text) for reading, left_out in _READINGS.items()}}


_DIGIT = re.compile("[0-9]")


def _short_name_fits(text: str, s: int, e: int) -> bool:
    """Whether a short name is one there: right beside a digit only with a capital, and never as a single letter."""
    beside = _DIGIT.match(text, e) or (s and _DIGIT.match(text, s - 1))
    return not beside or (e - s > 1 and not text[s:e].islower())


def _number_fits(text: str, s: int, e: int) -> bool:
    """Whether a contact's name with a number beside a low line ("Team_2") is one there. Where the text has another sign between
    them, the number is a word of its own, which a digit beside it makes longer: in "Team_20", but not in "team 20" (#656).
    There the contact is found by "Team" alone, which it isn't after an @. Not for a name such as "Chan_2", whose word is found alone
    only with a capital."""
    found = text[s:e].replace(HIDDEN, "")
    longer = (re.match(r"\d", text[e:e + 1]) and re.search(r"(?<!\w)\d+$", found)
              or s and re.match(r"\d", text[s - 1]) and re.match(r"\d+(?!\w)", found))
    return not longer or (s > 0 and text[s - 1] == "@")


# What can be written between the words of a name: the one list of signs, for every place that reads names or texts (#651). Each
# is read as the first of its row, and every character stays where it is.
_SIGNS = {
    # Spaces of any width, a tab, and the characters that show as a blank
    " ": "\u00a0\u1680\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200a\u202f\u205f\u3000\t\x0b\x0c\x1f"
         "\u115f\u1160\u2800\u3164\uffa0",
    "\n": "\r\x1c\x1d\x1e\x85\u2028\u2029",
    "_": "\u203f\u2040\u2054\ufe33\ufe34\ufe4d\ufe4e\ufe4f\uff3f",
    # Everything that Unicode calls a dash, and the minus signs, bullets and lines that look like one
    "-": "\u058a\u05be\u1400\u1806\u2010\u2011\u2012\u2013\u2014\u2015\u2e17\u2e1a\u2e3a\u2e3b\u2e40\u2e5d\u301c\u3030\u30a0\ufe31"
         "\ufe32\ufe58\ufe63\uff0d\U00010d6e\U00010ead\u02d7\u2043\u207b\u208b\u2212\u2500\u2501",
    # What doesn't show at all: a zero-width space or joiner, a soft hyphen, marks of direction, variation selectors
    "\xad": "\u034f\u061c\u180b\u180c\u180d\u180e\u180f\u200b\u200c\u200d\u200e\u200f\u202a\u202b\u202c\u202d\u202e"
              "\u2060\u2061\u2062\u2063\u2064\u2066\u2067\u2068\u2069\u206a\u206b\u206c\u206d\u206e\u206f"
              "\ufe00\ufe01\ufe02\ufe03\ufe04\ufe05\ufe06\ufe07\ufe08\ufe09\ufe0a\ufe0b\ufe0c\ufe0d\ufe0e\ufe0f\ufeff",
}
_READ_AS = str.maketrans({sign: read_as for read_as, signs in _SIGNS.items() for sign in signs})
_BLANK = "".join(first + _SIGNS[first] for first in " \n\xad")
_UNUSUAL = re.compile("[" + "".join(_SIGNS.values()) + "\n\xad]")
_ANY = " \n_\xad-"  # the first of each row, for a pattern's []
_SIGN_RUN = re.compile(f"[{_ANY}]+")
_BETWEEN_WORDS = re.compile(f"(?<=[^{_ANY}])[{_ANY}]+(?=[^{_ANY}])")
_SIGNS_AROUND = re.compile(f"([{_ANY}]*)(.*?)([{_ANY}]*)", re.DOTALL)
_LOW_LINES = re.compile(f"(?<=[^{_ANY}])_+(?=[^{_ANY}])")
_ON_A_LINE = re.compile(f"[^{_ANY}](?:[^\n]*[^{_ANY}])?")
MOST_SIGNS = 20  # between a word and a number that are one name
HIDDEN = "\xad"  # what signs_read() has for a sign that doesn't show
_IN_A_WORD = re.compile(rf"(?<=\w){HIDDEN}+(?=\w)")
# The dots that are written between two names without a space: "Rose.Hill", and the middle dots of Chinese and Japanese
_DOT = r"[.\u00b7\u2022\u2024\u2027\u2219\u22c5\u30fb\uff0e\uff65]"
_BETWEEN_WITH_DOTS = re.compile(rf"(?<=[^{_ANY}])(?:[{_ANY}]*(?<!\d){_DOT}(?!\d)[{_ANY}]*|[{_ANY}]+)(?=[^{_ANY}])")
# Such a dot alone, and what isn't parted at it: an address of a website or for mail
_DOT_IN_A_NAME = re.compile(rf"(?<=[^\W\d_]){_DOT}(?=[^\W\d_])")
_AN_ADDRESS = re.compile(r"[@/]|^www\.|\.(?:com|sg|net|org|io|me|co)$", re.IGNORECASE)
_SIGNS_AND_DOTS = re.compile(rf"(?:[{_ANY}]|{_DOT})+")  # everything that can be between two words of a name


def words_of(name: str) -> list[str]:
    """The words of a name in lower case, parted by any sign that can be between them: what says whether they are everyday words
    reads the same signs as what finds them."""
    return [w for w in _SIGNS_AND_DOTS.split(name.lower()) if w]


def signs_read(text: str) -> str:
    """text with every space, dash and other sign of _SIGNS as the first of its row."""
    return text.translate(_READ_AS)


def as_stored(name: str) -> str:
    """A name as signs_read() has it, without blanks around it other than ordinary spaces, and without what doesn't show except
    between two words. Empty when nothing in it shows."""
    if not _UNUSUAL.search(name):  # nearly every one, of the thousands that there can be
        return name if name.strip(" ") else ""
    shown = name.strip(_BLANK)
    before, _name, after = name.partition(shown) if shown else ("", "", "")
    name = ("" if before.strip(" ") else before) + signs_read(shown) + ("" if after.strip(" ") else after)
    return _SIGN_RUN.sub(lambda run: run.group(0).replace("\xad", "") or run.group(0), name)


def letters_of(text: str) -> str:
    """text in lower case without the signs and dots that can be between words: a name is in no text whose letters don't have
    its own."""
    return _SIGNS_AND_DOTS.sub("", signs_read(text)).translate(_LIKE_ASCII).lower().replace("\u03c2", "\u03c3")


def _between(run: str, spaces: bool = True, may_go: bool = True, dots: bool = False, needs_dot: bool = False) -> str:
    """A pattern for any signs in the place of run, the ones between two words. spaces: False where a space or a line break
    counts only if run has one. dots: whether a single dot counts too, without a space, as "rose. Hill" can be two sentences.
    may_go: whether signs that don't show may also be left out. needs_dot: whether one of run may not."""
    if dot := re.search(_DOT, run):
        before, after = (_between(signs) if signs else "" for signs in (run[:dot.start()], run[dot.end():]))
        return f"(?:{before}{_DOT}{after}|{HIDDEN}*{_DOT}{HIDDEN}*" + ("" if needs_dot else f"|[{_ANY}]+") + ")"
    any_sign = f"[{_ANY}]" if spaces or " " in run or "\n" in run else "[_\xad-]"
    signs = any_sign + ("*" if may_go and run.strip(HIDDEN) == "" else "+")
    return f"(?:{signs}|{HIDDEN}*{_DOT}{HIDDEN}*)" if dots else signs


def _written_with_signs(surface: str, spread: bool = False) -> str:
    """A pattern for a find in a text that signs_read() has read, as an answer can have other signs than the text it quotes.
    spread: also with signs that don't show between its letters."""
    def letters(part: str) -> str:
        return f"{HIDDEN}*".join(map(re.escape, part)) if spread else re.escape(part)

    out, pos = [], 0
    surface = signs_read(surface)
    for run in _BETWEEN_WORDS.finditer(surface):
        out += [letters(surface[pos:run.start()]), _between(run.group(0), spaces=False)]
        pos = run.end()
    return "".join([*out, letters(surface[pos:])])


def name_finder(name: str, any_case: bool = True, spaces: bool = True, as_written: bool = False,
                parted: bool = False, dots: bool = True, spread: bool = False) -> NameFinder:
    """What finds name in the readings() of a text wherever it isn't part of a longer word. A digit beside it doesn't make it
    longer, except where the name has a digit and no more than SHORT letters, or a number that is a word of its own
    ("Block 12"). Nor does a _. Between the words of a name, any run of signs (_SIGNS) is read as any other (#649,
    #651). spaces: False for a username, or a find that is an ordinary phrase, where one written without a space isn't read
    as one with it: "call_me" is in no "call me". as_written: only with the signs that it has itself. parted: never without
    any where it has only signs that don't show, as in an "in" and a "to" with one between them. dots: whether a
    dot can be between two words of it. spread: also with signs that don't show between its letters."""
    flags = re.IGNORECASE if any_case else 0
    name = name if as_written else as_stored(name)
    # Not between initials alone: "P. M." and "E G" are in "3 p.m." and "e.g." then
    dots = dots and spaces and not as_written and any(
        not w.isdigit() and w not in STOPWORDS and (len(w) > 1 or UNSPACED.match(w)) for w in words_of(name))
    between = _BETWEEN_WITH_DOTS if dots else _BETWEEN_WORDS
    before, name_only, after = _SIGNS_AROUND.fullmatch(name).groups()
    words = between.split(name_only)
    # A dot in the name stays one after an initial, as "S. Long" is in no "it's long", and between everyday words
    only_words = dots and not {*words_of(name)}.isdisjoint(STOPWORDS) and _reads_as_text(name)
    signs = [_between(m.group(0), spaces, not parted,
                      dots and not re.search(r"\d", name_only[m.start() - 1] + name_only[m.end()]),
                      only_words or any(len(w) == 1 and not UNSPACED.match(w) for w in beside))
             for m, *beside in zip(between.finditer(name_only), words, words[1:])]
    written = "".join((f"{HIDDEN}*".join(map(re.escape, w)) if spread else re.escape(w)) + sign
                      for w, sign in zip(words, [*signs, ""]))
    # Signs with a space at an end of it, as in "- Ana", are only looked for: at least as many, of any kind. To take them in,
    # a long row would be read again from each one (#652).
    if not name_only:
        written = f"[ _-]{{{len(before)},}}" if " " in before else re.escape(before)
    else:
        written = (f"(?<=[ _-]{{{len(before)}}})" if " " in before else re.escape(before)) + written
        written += f"(?=[ _-]{{{len(after)}}})" if " " in after else re.escape(after)
    more = {"as_written": as_written, "letters": letters_of(name),
            "spread": None if as_written or spread else
            functools.partial(name_finder, name, any_case, spaces, parted=parted, dots=dots, spread=True)}
    if UNSPACED.search(name):
        return NameFinder(re.compile(written, flags), AS_IT_IS, **more)
    short = sum(ch.isalpha() for ch in name) <= SHORT
    has_digit = re.search(r"\d", name) is not None
    parting = _SIGNS_AND_DOTS if dots else _SIGN_RUN
    plain = max(parting.split(name.lower()), key=len) if name.isascii() and not as_written else ""
    fits = _short_name_fits if short and not has_digit and _LATIN_CHAR.search(name) else None
    first = has_digit and (short or re.match(r"\d+(?!\w)", name) is not None)  # a digit makes it longer
    last = has_digit and (short or re.search(r"(?<!\w)\d+$", name) is not None)
    # After an @, one word is a username, and "Tan Åsa" is still the name
    two = re.search(r"\s", name) or (spaces and signs) or (as_written and _BETWEEN_WORDS.search(signs_read(name)))
    not_at = "" if two else "(?<!@)"
    for reading in ("latin", "other"):
        if _READINGS[f"{reading} with digits"].search(name):
            continue
        if not has_digit:
            return NameFinder(re.compile(rf"(?<![^\W_]){not_at}{written}(?![^\W_])", flags), reading, fits, plain, **more)
        before, after = (r"[^\W_]" if longer else r"[^\W\d_]" for longer in (first, last))
        return NameFinder(re.compile(rf"(?<!{before}){not_at}{written}(?!{after})", flags),
                          f"{reading} with digits", fits, plain, **more)
    before, after = _longer(name[0], first), _longer(name[-1], last)  # letters of two kinds, such as Latin and Cyrillic
    return NameFinder(re.compile(f"(?:(?<=_)|(?<![{before}])){not_at}{written}(?:(?=_)|(?![{after}]))", flags), AS_IT_IS, fits,
                      **more)


# A two-letter given name in Hangul or kana (#536) is also a piece of many ordinary words, so on its own it counts only at the
# start of a word, before the word's end or before what is written onto a name: a particle or a form of address. Those are
# listed by how they start.
_HANGUL, _HIRAGANA, _KATAKANA = r"\uac00-\ud7a3", r"\u3041-\u3096\u309d\u309e\u30fc", r"\u30a1-\u30fa\u30fc-\u30fe"
_AFTER_HANGUL = ("[이가은는을를와과랑도만의에께야아여로으네요씨님군양형]|한테|하고|하구|부터|까지|보다|보고|처럼|같[이은]|마저|조차|밖에"
                 "|[다면지니잖]|거든|든지|예요|라[고는서도]|인[데가지]|입니|였|누나|언니|오빠|선배|선생|쌤|삼촌|이모")
# に, か and だ aren't particles in "まいにち", "ともかく", "あいかわらず", "ともだち", "ゆきだるま" and "あいだに"
_AFTER_KANA = ("[はがをへともでやねよなー]|の|に(?!ち(?![ゃゅょ]))|か(?!く|わら)|だ(?!ち|るま|に|を)|まで|まだ|より|です|って|った|っち|じゃ"
               "|ば|しか|さ[んま]|ちゃ|ちん|たん|くん|せん|けど|みたい|らしい|サン|サマ|チャ|クン")
_JOINS_KANA = "はがをにへともでやかねよて"  # Japanese has no spaces, so a word can also start after one of these: "今日はゆいと"
# (a script's letter, what comes before such a name in it, what comes after it)
_AROUND_GIVEN = [(re.compile(f"[{letters}]"), re.compile(before), re.compile(f"(?![{letters}])|{after}")) for letters, before, after in (
    (_HANGUL, f"(?<![{_HANGUL}])", _AFTER_HANGUL),
    (_HIRAGANA, f"(?<![{_HIRAGANA}])|(?<=[{_JOINS_KANA}])", _AFTER_KANA),
    (_KATAKANA, f"(?<![{_KATAKANA}])", _AFTER_KANA))]
_HANGUL_WORD, _KANA_WORD = re.compile(f"[{_HANGUL}]{{2,}}"), re.compile(f"[{_HIRAGANA}]{{2,}}|[{_KATAKANA}]{{2,}}")
_RUN_TOGETHER = re.compile(f"[{_HANGUL}]+|[{_HIRAGANA}{_KATAKANA}]+")
# What a contact is saved with beside a name, or instead of one, and isn't a given name: "민준 엄마", "택배기사". No word here that is
# also someone's given name.
NOT_GIVEN = frozenset("""
엄마 아빠 형님 누나 언니 오빠 이모 고모 삼촌 누님 형부 처제 매형 장모 할매 할배 조카 사촌 동생 아들 남편 아내 신랑 신부 와이프 여친 남친 애기 아기
선배 후배 친구 동창 동료 학생 조교 고객 손님 직원 담당 부장 과장 차장 대리 팀장 사장 회장 실장 국장 반장 원장 이사 총무 감독 코치
교수 박사 선생 의사 기사 약사 간호 변호 목사 집사 스님 회사 학교 학원 교회 가게 식당 약국 병원 은행 카페 마트 호텔 본사 센터 택배 배달 피자 치킨
さん くん さま ちゃん ママ パパ
""".split())
# Longer words of that kind, whose last two letters are no name either, and how a form of address ends
_ROLES = ("할머니|할아버지|어머니|외숙모|아버지|미용실|편의점|부동산|세탁소|유치원|경비원|배달원|간호사|변호사|관리실|사무실|정육점|노래방|와이프|"
          "おとうと|いもうと|せんせい|せんぱい|お(?:かあ|とう|ばあ|じい|ねえ|にい)(?:さん|ちゃん)|コンビニ|タクシー|レストラン|スーパー")
_ROLE = re.compile(_ROLES)
_NOT_A_NAME = re.compile(_ROLES + "|.*(?:님|さん|ちゃん|くん|さま|せんせい|せんぱい)")


def only_roles(words: list[str]) -> bool:
    """Whether the words of a contact's name, or some of them, say what someone is and hold no name: "우리 엄마", "선생님"."""
    return all(w in NOT_GIVEN or _ROLE.fullmatch(w) or w.removesuffix("님") in NOT_GIVEN or (w == "우리" and w is not words[-1])
               for w in words)


def given_names(name: str) -> set[str]:
    """The two-letter given names in a display name in Hangul or kana, which are found on their own as _given_name_fits says:
    each part of two letters, and the last two of a name written without a space ("김민준"), as for Chinese names."""
    parts = name.split()
    out = {p for p in parts if len(p) == 2 and len(parts) > 1 and (_HANGUL_WORD.fullmatch(p) or _KANA_WORD.fullmatch(p))}
    if len(parts) > 1 and parts[0] == "우리":  # "our", as in "우리 엄마"; after a surname it is a given name
        out.discard("우리")
    out |= {p[-2:] for p in parts if _HANGUL_WORD.fullmatch(p) and len(p) in (3, 4) and not _NOT_A_NAME.fullmatch(p)}
    if len(parts) == 1 and _KANA_WORD.fullmatch(parts[0]) and len(parts[0]) >= 4 and not _NOT_A_NAME.fullmatch(parts[0]):
        out.add(parts[0][-2:])  # not of "さくら", which is a given name whole
    return out - NOT_GIVEN


def _given_name_fits(text: str, s: int, e: int) -> bool:
    """Whether text[s:e], a two-letter given name in Hangul or kana, is a word there and not a piece of one."""
    return any(letter.match(text, s) and before.match(text, s) and after.match(text, e) for letter, before, after in _AROUND_GIVEN)


def given_name_finder(name: str, spread: bool = False) -> NameFinder:
    """What finds one of given_names in a text. spread: as for name_finder."""
    return NameFinder(re.compile(f"{HIDDEN}*".join(name) if spread else re.escape(name)), AS_IT_IS, _given_name_fits,
                      letters=letters_of(name),
                      spread=None if spread else functools.partial(given_name_finder, name, spread=True))


def run_together(name: str) -> str | None:
    """A name in Hangul or kana with spaces in it as it is written without them: "김민준" for "김 민준"."""
    joined = "".join(name.split())
    return joined if joined != name.strip() and _RUN_TOGETHER.fullmatch(joined) else None


def _like_a_stand_in(name: str) -> str | None:
    """A name with the form of a numbered stand-in, whichever signs it has, as that is written in lower case: "person_002"."""
    form = _BETWEEN_WORDS.sub("_", as_stored(name).strip()).lower()
    return form if _NUMBERED.fullmatch(form) else None


def _on_each_line(text: str, s: int, e: int) -> list[tuple[int, int]]:
    """text[s:e], a known name, as a span for each line that it is on, so that a stand-in leaves the lines as they are. Only a
    "\n" ends a line of a transcript (structure_kept); a name with another line break in it is one name there."""
    return [(s + m.start(), s + m.end()) for m in _ON_A_LINE.finditer(signs_read(text[s:e]))] if "\n" in text[s:e] else [(s, e)]


_HAS_ID = re.compile(r"\d")  # in the placeholder of someone without a name, after "Unknown"


def _like_nobody(name: str) -> bool:
    """Whether a name is written like the importer's placeholder but for the sign in it: "unknown_user", in no "unknown user"."""
    return re.fullmatch(r"unknown_+[^\s_]+", as_stored(name).strip(), re.IGNORECASE) is not None


def names_in(text: str, names) -> bool:
    """Whether any of names is in text, found as the anonymiser finds a known name. A stand-in holds none: "Person" isn't in
    "Person_002" (#652), unless a name is written like one itself."""
    names = [n for n in names if as_stored(n)]
    names += [f"@{n}" for n in names if _like_nobody(n)]  # read as a username is, so not found after an @ without it
    for form in [composed, apart] if has_loose_accents(text) else [composed]:
        read = readings(form(text))
        stand_ins = [m.span() for m in TOKEN_RE.finditer(form(text))]
        starts = [s for s, _e in stand_ins]
        for n in names:
            for m in name_finder(form(n), spaces=not _like_nobody(n.lstrip("@"))).find(read):
                at = bisect_right(starts, m.start()) - 1  # the last stand-in that starts at or before it
                if at < 0 or m.end() > stand_ins[at][1] or _like_a_stand_in(n):
                    return True
    return False


_STAND_IN_WORD = rf"(?:(?:Person|Place|Org|Handle|Name)_[0-9]{{3,}}|Self){WORD_END}"
# The labels that the app writes for what gets no stand-in of its own, [NAME] also with a number: one list for every check (#649)
LABELS = ("ADDRESS", "CODE", "DATE", "EMAIL", "ID", "NAME", "PHONE", "POSTCODE", "URL")
TOKEN_RE = re.compile(WORD_START + _STAND_IN_WORD + rf"|\[(?:{'|'.join(LABELS)}|NAME_[0-9]+)\]")
_NUMBERED_NAME = re.compile(r"\[NAME_\d+\]", re.IGNORECASE)
_LIKE_NUMBERED = re.compile(rf"(?:person|place|org|handle|name)[{_ANY}]+[0-9]+", re.IGNORECASE)  # in a text that may say anything
_NUMBERED = re.compile(r"(?:person|place|org|handle|name)_[0-9]{3,}", re.IGNORECASE)

SG_TOWNS = {
    "ang mo kio", "bedok", "bishan", "boon lay", "bukit batok", "bukit merah", "bukit panjang", "bukit timah",
    "changi", "choa chu kang", "clementi", "geylang", "hougang", "jurong", "jurong east", "jurong west",
    "kallang", "lim chu kang", "mandai", "marine parade", "novena", "orchard", "pasir ris", "paya lebar",
    "pioneer", "punggol", "queenstown", "sembawang", "sengkang", "serangoon", "tampines", "tanglin",
    "toa payoh", "woodlands", "yishun", "outram", "downtown", "sentosa", "tengah", "bukit gombak",
    "macpherson", "marina bay", "chinatown", "little india", "holland village", "east coast", "loyang",
    "singapore", "sg",
}
COUNTRIES = {
    "singapore",
    "malaysia", "indonesia", "thailand", "vietnam", "philippines", "japan", "korea", "south korea", "china",
    "taiwan", "hong kong", "india", "australia", "new zealand", "usa", "us", "america", "united states",
    "uk", "united kingdom", "england", "france", "germany", "italy", "spain", "canada", "cambodia", "myanmar",
    "laos", "brunei", "kuala lumpur", "kl", "tokyo", "osaka", "bangkok", "bali", "seoul", "taipei", "europe",
}
COMMON_WORDS = {
    "may", "june", "jun", "april", "will", "mark", "rose", "jade", "hope", "joy", "faith", "grace", "ray",
    "sky", "sun", "kim", "ben", "dan", "the", "and", "can", "lee", "tan", "lim", "ong", "ng", "goh", "teo",
    "chan", "wong", "ho", "chua", "koh", "low", "yeo", "sim", "toh", "boon", "ah",
}  # surnames and everyday words are only matched as part of a full name, never alone
# Those of them that the name model can find alone (#8): it reads the sentence, so it tells "ask grace" from "grace period". Such a
# find is replaced there and never saved, or the word would go from every later text.
NAMED_LIKE_WORDS = frozenset(COMMON_WORDS - {"the", "and", "can"})
# English function words and chat particles. A Presidio or sweep find that is one of these (spaCy sometimes tags
# "for" as a person) is never saved, so it can't replace that word in every later text (#51).
STOPWORDS = frozenset("""
a about above after again against all also am an and any are as at be the can because been before being below between both
but by could did do does doing down during each even few for from further get got had has have having he her here
hers herself him himself his how i if in into is it its itself just me more most my myself no nor not now of off on
once only or other our ours ourselves out over own same she should so some such than that their theirs them
themselves then there these they this those through to too under until up very was we were what when where which
while who whom why with would you your yours yourself yourselves ok okay yes yeah still lah leh lor meh sia hor eh
wah lol haha
""".split())
# The app's own wording, which goes out with every MCP answer: check tool titles and instructions name tealeaves,
# notes name pages. A Presidio or sweep find that is one of these isn't saved, and a saved find never matches inside
# one, so "Checks" stays as written (#51). Contacts' names are still matched everywhere. No model or product name is
# on the list (#203): the app's text doesn't use one, so a contact called by one is caught like any other name.
APP_WORDS = frozenset({
    "tealeaves", "telegram", "mcp", "people", "checks", "status", "settings", "privacy",
    "integrations", "import", "apps", "chats", "life events", "mood", "you page", "json", "schema", "boolean", "array", "enum",
})


def _word_list(name: str) -> frozenset[str]:
    """A word list from SCOWL, without the words people are named after (built by tools/build_common_words.py)."""
    from importlib import resources
    text = resources.files("tealeaves.privacy").joinpath(name).read_text(encoding="utf-8")
    return frozenset(w for w in text.split("\n") if w and not w.startswith("#"))


COMMON_ENGLISH = _word_list("common_words.txt")  # about 3,900 words: finds that are one of these are refused (#56)
ORDINARY_ENGLISH = _word_list("ordinary_words.txt")  # about 10,600: the capitalised-word pass keeps these (#60)
_CJK = re.compile(r"[\u3400-\u9fff]")


def _phrases(words, between: bool | str = True) -> re.Pattern:
    """Any of the phrases as whole words, case-insensitive, with any run of spaces between their words, or of what between
    says."""
    return re.compile(whole_words(words, spaces=between), re.IGNORECASE)


APP_RE = _phrases(APP_WORDS)


# What no name holds but a transcript's structure does: a line break, a bracket ("[Day 3"), an angle bracket
# ("<photo>"), a speaker's colon ("Ana: hi") or a stand-in already in place (#130).
STRUCTURE_RE = re.compile(r"[\n\r\[\]<>]|:\s|:$")
# A code, not a name (#134): a task or message id, a unit or bus number, a time ("C379", "C441.1", "B2", "3pm",
# "12:30").
CODE_RE = re.compile(r"[a-z]{0,3}\d+(?:[.:/-]\d+)*[a-z]{0,2}")
# A letter or digit of a Latin-script word. Chinese has no spaces between words, so only these count when
# telling whether a find starts or ends inside a word. Narrower than _LATIN: a find refused here isn't replaced at all.
_LATIN_WORD = re.compile(r"[A-Za-z0-9\u00c0-\u024f]")
_ONTO = re.compile(r"[A-Za-z0-9_\u00c0-\u024f]")


def mid_word(text: str, s: int, e: int) -> bool:
    """Whether text[s:e] starts or ends inside a longer Latin-script word (#134). spaCy splits "haven't" into
    "have" and "n't", and Presidio can tag such a piece as a place; replacing it would leave "havePlace_001". A digit right
    beside a find is no part of its word (#567), unless the find is as short as a unit ("10min") or has a digit itself."""
    alone = len(letters_of(text[s:e])) > SHORT and not _DIGIT.search(text, s, e)

    def joined(a: str, b: str) -> bool:
        return bool(_LATIN_WORD.match(a) and _LATIN_WORD.match(b)) and not (alone and (_DIGIT.match(a) or _DIGIT.match(b)))
    return (s > 0 and joined(text[s - 1], text[s])) or (e < len(text) and joined(text[e - 1], text[e]))


def _mid_word(text: str, s: int, e: int, view: ApartView | None) -> bool:
    """mid_word, but not where the text had a loose accent there: "quorlen" in "zoëquorlen" is a find of its own."""
    return mid_word(text, s, e) and not (view and not view.mid_word(s, e))


def _one_syllable(surface: str, view: ApartView | None) -> bool:
    """Whether a find is one Hangul syllable in a text with its accents apart, where that is two or three characters: too
    little to save, as it is in many words, but replaced there."""
    return view is not None and re.fullmatch("[\uac00-\ud7a3]", surface) is not None


def ordinary_phrase(surface: str) -> bool:
    """Whether a saved find is made only of ordinary English words (#138): the likeliest mistakes among the finds
    replaced everywhere, flagged on the Requests page for you to retire. A word that is also a name (Grace, Mark, Will)
    is never flagged."""
    s = " ".join(surface.split()).lower()
    if not s or _CJK.search(s) or any(ch.isdigit() for ch in s):
        return False
    return all(w in ORDINARY_ENGLISH and w not in COMMON_WORDS and w not in CAPS_NAME_WORDS for w in s.split())


def refused_find(surface: str, loc: "Locale | None" = None) -> bool:
    """A Presidio or sweep find that is never saved or matched: a single letter (two-letter names such as "Jo" still
    count), a stopword or a run of them, one of the most common English words (#56), a surname or everyday word, a
    town or country on the allow-list, or the app's own wording (#51). Also any find that reaches into a
    transcript's structure (#130): a saved find such as "[Day" or "Ana:" would otherwise be matched in every later
    text, eating line headers and speakers' colons. Finds like that saved before #130 stay in pseudonyms but are
    never matched again. And a code such as a task id or a bus number (#134), which is never a name."""
    loc = loc or GENERAL
    if STRUCTURE_RE.search(surface) or TOKEN_RE.search(surface):
        return True
    s = " ".join(surface.split()).lower()
    if len(s) < 2 and not _CJK.search(s):
        return True
    if CODE_RE.fullmatch(s):
        return True
    return (s in COMMON_WORDS or s in COMMON_ENGLISH or s in loc.towns or s in COUNTRIES or s in APP_WORDS
            or all(w in STOPWORDS for w in s.split()))


# A sign that doesn't show between two letters that either have capitals or are Chinese, Japanese or Korean. In other scripts, such
# as Persian or Hindi, one is part of how words are spelled.
_WITH_CAPITALS = _LATIN_LETTERS + r"\u0370-\u03ff\u1f00-\u1fff\u0400-\u052f\u0531-\u0587"
_EAST_ASIAN = r"\u3041-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7a3"
_NOT_SHOWN = HIDDEN + _SIGNS[HIDDEN]
_HIDDEN_BETWEEN = re.compile("|".join(f"(?<=[{letters}])[{_NOT_SHOWN}]+(?=[{letters}])" for letters in (_WITH_CAPITALS, _EAST_ASIAN)))
_REST_AFTER, _REST_BEFORE = re.compile(rf"(?:[{_NOT_SHOWN}]+[{_WITH_CAPITALS}]+)+"), re.compile(rf"(?:[{_WITH_CAPITALS}]+[{_NOT_SHOWN}]+)+\Z")


def _as_shown(text: str) -> tuple[str, list[int]] | None:
    """text without the signs that don't show inside its words (_HIDDEN_BETWEEN), and where each of its characters is in text. None
    when it has none. One beside a stand-in stays, as that would be one word with what follows."""
    if not _HIDDEN_BETWEEN.search(text):
        return None
    ends = {x for m in TOKEN_RE.finditer(text) for x in m.span()}
    out = [m for m in _HIDDEN_BETWEEN.finditer(text) if ends.isdisjoint(m.span())]
    if not out:
        return None
    left_out = {i for m in out for i in range(*m.span())}
    where = [i for i in range(len(text)) if i not in left_out]
    return "".join(text[i] for i in where), where


def _in_written(spans, where: list[int]) -> list[tuple]:
    """spans of what _as_shown() gave as spans of the text itself."""
    return [(where[s], where[e - 1] + 1, *rest) for s, e, *rest in spans]


def _shown(word: str) -> str:
    return re.sub(f"[{_NOT_SHOWN}]", "", word)


def _named_like_a_word(text: str, s: int, e: int) -> bool:
    """Whether a find is one of NAMED_LIKE_WORDS and nothing else. With more in it, such as an 's or a sign that doesn't show, it
    is saved as any find is, as no plain word is written so. One that such a sign joins to more letters, as "Hope" in
    "Hope\u200bwell", is none: the whole word is read by its capital."""
    return text[s:e].lower() in NAMED_LIKE_WORDS and not (_REST_AFTER.match(text, e) or _REST_BEFORE.search(text[:s]))


def _rest_of_words(text: str, spans: list[tuple], loc: Locale) -> list[tuple]:
    """[NAME] for what a sign that doesn't show joins to a name of spans: the whole of it can be a longer name. Not where that, or
    what is left of it, is an ordinary word."""
    if not _HIDDEN_BETWEEN.search(text):
        return []
    stand_ins = Places(m.span() for m in TOKEN_RE.finditer(text))
    out = []
    for s, e, kind, *_rest in spans:
        if kind not in _NAME_KINDS:
            continue
        before, after = _REST_BEFORE.search(text, max(0, s - 100), s), _REST_AFTER.match(text, e, e + 100)
        start, end = before.start() if before else s, after.end() if after else e
        if not _may_be_a_name(_shown(text[start:end]).lower(), loc):
            continue
        for b, f in ((start, s), (e, end)):
            while b < f and text[b] in _NOT_SHOWN:
                b += 1
            while b < f and text[f - 1] in _NOT_SHOWN:
                f -= 1
            if b < f and _may_be_a_name(_shown(text[b:f]).lower(), loc) and not _WORD_CHAR.match(text, end) \
                    and not (start and _WORD_CHAR.match(text, start - 1)) and not stand_ins.over(b, f):
                out.append((b, f, "name", "[NAME]", "caps"))
    return out


_NAME_KINDS = frozenset(("person", "place", "org", "handle", "name", "other"))
_WORD_CHAR = re.compile(r"[\d_]")
# The capitalised-word pass (#60), for all text from your conversations that leaves (gate.EVERY_CHECK): a capitalised word that isn't known
# to be an ordinary word may be the name of someone who isn't a contact, so it becomes [NAME]. Recall matters more
# than precision here: an ordinary word replaced costs a label little, a name sent out can't be taken back.
# Any letters, accented ones too (Zoë, José); caps_spans keeps those that start upper case and aren't all capitals.
CAPS_RE = re.compile(rf"(?<![^\W_{_UNSPACED}])(?<![@#/])({_LETTER}{{2,}})(?:['’]{_LETTER}{{1,2}})?"
                     rf"(?!{_LETTER}|['’](?!{_STAND_IN_WORD}){_LETTER})")
# Letters of any scripts with nothing between them, and the words in them, each in letters of one kind.
_RUN_RE = re.compile(r"(?<![\w@#/])[^\W\d_]{2,}")
_ONE_KIND_RE = re.compile(f"[{_LATIN_LETTERS}]{{2,}}|(?:(?![{_LATIN_LETTERS}]){_LETTER}){{2,}}")
# Kept: days, months, chat words, family words, titles and a few brands.
CAPS_ALLOW = frozenset("""
monday tuesday wednesday thursday friday saturday sunday mon tue tues wed thu thur thurs fri sat
january february march april may june july august september october november december
jan feb mar apr jul aug sep sept oct nov dec day
lol haha hahaha hehe omg ok okay alright yup yep yeah yea ya yah nope nah hmm hmmm thx thanks bye
wah lah leh lor meh hor ah eh aiyo aiya walao sian shiok ugh oops wow nice cool sure bruh dude damn shit fuck
unknown media photo video sticker voice
don won isn aren wasn weren doesn didn hasn haven hadn shouldn wouldn couldn ain let
mum mom mummy mommy dad daddy papa mama pa bro sis grandma grandpa granny auntie aunty uncle
chinese english malay malaysian indian japanese korean singaporean tamil hokkien cantonese mandarin teochew
american british filipino thai vietnamese indonesian taiwanese european
christmas easter deepavali diwali raya ramadan halloween cny
google netflix whatsapp instagram facebook youtube spotify shopee lazada amazon ikea covid zoom uber gojek tiktok
iphone android microsoft
mr mrs ms mdm dr prof sir madam miss
hi hey hii heyy yo nvm idk tbh ikr omw btw brb jk np pls plz ty fyi asap imo smh wth wtf ttyl cya tmr tmrw
gonna wanna gotta kinda sorta dunno alrighty congrats um uh erm huh
""".split())
# Laughter and drawn-out chat words (Hahaha, Hehe, Awww, Ohhh, Hmmm, Okok, Lmao, Kk): kept whatever their length.
# Two-letter surnames (Hu, Ye) are not chat words.
CHAT_WORD_RE = re.compile(r"(?:h[aeiu]){2,}h?|a+w+|o+h+|h+m+|e+h+|(?:ok)+|k+|lo+l|lm+f?a+o+|ro+fl|ye+a+h*|ye+h+|no+"
                          r"|so+o")
# Function words that COMMON_WORDS lists as name parts: at the start of a sentence they are just words.
CAPS_WORDS_KEPT = frozenset({"the", "and", "can"})
# Short words for a day, a month or a chat particle that are also surnames or given names: replaced when capitalised.
CAPS_NAME_WORDS = frozenset({"sun", "jun", "sia", "ma"})
# Everyday words that are also surnames or given names (the common names that SCOWL has among its everyday words too, without
# those that are mostly names). Replaced when capitalised, but a capital at the start of a sentence says too little about
# the same word in lower case: that stays, unless it has a capital elsewhere too ("dinner with Drew") or a check that reads
# the sentence finds it to be a name.
EVERYDAY_NAMES = frozenset("""
apple art autumn bass battle beach bean beard bend best bill bond brain branch carrier case chance charity cheer closure
colon cotton craft cruise dial dodge dole dot drew dusty enterprise flowers forest gap glass golden good guy ham hay head
holder innocent king lane lean little love miles moon noble normal onion pace page peace petty post powers prince rather
rich root rush sale sang sharp shell short small sterling strong summer target temple ups urban wake wall walls waters
weeks wise
""".split())
TITLES = frozenset({"mr", "ms", "dr", "st"})  # two-letter parts of a display name that aren't names
# The app's own line headers in conversation text ("[Day 3 Sun 18:00]", with "#12 " before it where a job numbers the
# messages), whose day stays as written: the seven that strftime's %a gives.
LINE_HEADER_RE = re.compile(r"^(?:#\d+ )?\[(?:Day -?\d+|\d{4}-\d{2}-\d{2}) (?:Mon|Tue|Wed|Thu|Fri|Sat|Sun) \d{1,2}:\d{2}\]",
                            re.MULTILINE)
# What comes before the first word of a line or a sentence: nothing but signs, a reference ("[S3]", "S3 (with Self):"), or the app's
# header and speaker; or the end of the sentence before, which the dot of a title isn't.
_LINE_STARTS_RE = re.compile(r"\W*(S\d+)( \([^)]*\):)?|" + LINE_HEADER_RE.pattern + r" [^:]+(:)", re.IGNORECASE | re.MULTILINE)
_SENTENCE_ENDS_RE = re.compile(r"(?<!\bmr)(?<!\bms)(?<!\bdr)(?<!\bst)(?<!\bmrs)(?<!\bprof)[.!?\u2026\u3002\uff01\uff1f]", re.IGNORECASE)


def no_headers(text: str) -> str:
    """text that the app wrote no line headers in, such as a message, so that no check takes any of it for one: a space goes
    before what would match (#638)."""
    return LINE_HEADER_RE.sub(r" \g<0>", text)


_OF_A_HEADER = re.compile(r"Day -?\d|\d{4}-\d{2}-\d{2}|(?:.* )?(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun) \d{1,2}:\d{2}\Z")


def _in_brackets(text: str, s: int, e: int) -> tuple[int, int]:
    """text[s:e], a find, without the square brackets and spaces at its ends, unless it is of a line header: that is no name,
    and with its bracket it is refused (#130)."""
    m = re.compile(r"[\[\] ]*(.*?)[\[\] ]*\Z", re.DOTALL).match(text, s, e)
    return (s, e) if _OF_A_HEADER.match(m.group(1)) else m.span(1)


# What parts the words of a find beside the app's own line headers and stand-ins: what STRUCTURE_RE finds, and the words of a
# line header. What the app writes for a message without text, such as "<photo>", is no word.
_PARTS_A_FIND = re.compile(r"<(?:photo|sticker|animation|file|poll|location|contact|media|(?:video|voice|audio)_(?:file|message))>"
                           r"|[\n\r\[\]<>]|:(?=\s|\Z)|\bDay -?\d+\b|\b\d{4}-\d{2}-\d{2}\b|\b(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun) \d{1,2}:\d{2}\b")


# What the importer calls someone who has no name
_PLACEHOLDER = re.compile(r"unknown(?: (?:user|channel|chat)?-?\d+)?", re.IGNORECASE)


def _around_structure(text: str, s: int, e: int, protected: list[tuple[int, int]]) -> list[tuple[int, int]] | None:
    """The words on each side of what parts text[s:e], a find that reaches past a bracket, a line break or one of protected,
    the app's own stand-ins and line headers there (#651). They are without the signs and spaces at their ends, and without
    the 's of a stand-in. None for a find that nothing parts."""
    parting = sorted([(max(ps, s), min(pe, e)) for ps, pe in protected if ps < e and pe > s]
                     + [(s + m.start(), s + m.end()) for m in _PARTS_A_FIND.finditer(text[s:e])])
    if not parting:
        return None
    out, start = [], s
    for ps, pe in [*parting, (e, e)]:
        end = ps
        if start < end and (ending := _ENDING_FIRST.match(text, start, end)):
            start = ending.end()
        while start < end and unicodedata.category(text[start])[0] in "PSZ":
            start += 1
        while start < end and unicodedata.category(text[end - 1])[0] in "PSZ":
            end -= 1
        out += [(start, end)] if start < end else []
        start = max(start, pe)
    return out


class SentenceStarts:
    """Whether a word of text is the first of its line or sentence, where any word has a capital. Each line is read once,
    however many of its words are asked about."""

    def __init__(self, text: str):
        self.text = text
        self.lines = [0, *(m.end() for m in re.finditer("\n", text))]
        self.after: dict[int, list[int]] = {}  # for a line: where its first word can start, but for the signs before that

    def at(self, s: int) -> bool:
        line = self.lines[bisect_right(self.lines, s) - 1]
        signs = s  # where the signs before the word start
        while signs > line and not (self.text[signs - 1].isalnum() or self.text[signs - 1] == "_"):
            signs -= 1
        if signs == line or _SENTENCE_ENDS_RE.search(self.text, signs, s):
            return True
        if line not in self.after:
            m = _LINE_STARTS_RE.match(self.text, line, self._end(line))
            self.after[line] = [m.end(n) for n in (1, 2, 3) if m.group(n)] if m else []
        return any(signs <= x <= s for x in self.after[line])

    def _end(self, line: int) -> int:
        at = bisect_right(self.lines, line)
        return self.lines[at] - 1 if at < len(self.lines) else len(self.text)


def starts_sentence(text: str, s: int) -> bool:
    """Whether the word at s is the first of its line or sentence."""
    return SentenceStarts(text).at(s)


def structure_kept(raw: str, clean: str) -> bool:
    """Whether stand-ins left a transcript's layout as it was (#132): the same lines, the same line headers on the same
    lines, and every speaker one label of their own. A conversation that fails goes nowhere, as a damaged one could
    hide a name the last checks can't see."""
    raw_lines, clean_lines = raw.split("\n"), clean.split("\n")
    if len(raw_lines) != len(clean_lines):
        return False
    speakers: dict[str, str] = {}
    for r, c in zip(raw_lines, clean_lines):
        rh, ch = LINE_HEADER_RE.match(r), LINE_HEADER_RE.match(c)
        if bool(rh) != bool(ch) or (rh and rh.group(0) != ch.group(0)):
            return False
        if not rh:
            continue
        r_rest, c_rest = r[rh.end():], c[ch.end():]
        if not r_rest.startswith(" ") or ": " not in r_rest:
            continue  # no speaker in the app's own line: nothing to compare
        if not c_rest.startswith(" ") or ": " not in c_rest:
            return False
        rs, cs = r_rest[1:].split(": ", 1)[0], c_rest[1:].split(": ", 1)[0]
        if not cs.strip() or speakers.setdefault(rs, cs) != cs:
            return False
    return len(set(speakers.values())) == len(speakers)


_CALLED_ME = re.compile(rf"(?<![\w@#/]){NO_NAME}(?![\w@])")


def _any_stand_in(surface: str, spread: bool = False) -> str:
    """A pattern for surface in what signs_read() returns, with any stand-in where it has one. spread: as for _written_with_signs."""
    out, pos = [], 0
    for m in TOKEN_RE.finditer(surface):
        out += [_written_with_signs(surface[pos:m.start()], spread), f"(?:{TOKEN_RE.pattern}|{re.escape(m.group(0))})"]
        pos = m.end()
    return "".join([*out, _written_with_signs(surface[pos:], spread)])


class Places:
    """The places of spans (start, end, ...) in a text, sorted, so that a find isn't compared with each of them in a long
    text."""

    def __init__(self, spans):
        self.spans = sorted({(x[0], x[1]) for x in spans})
        self.starts = [s for s, _e in self.spans]
        self.ends = sorted(e for _s, e in self.spans)
        self.furthest = list(itertools.accumulate((e for _s, e in self.spans), max))  # where any up to each one ends

    def over(self, s: int, e: int) -> bool:
        """Whether one of them has a part of text[s:e]."""
        n = bisect_left(self.starts, e)
        return n > 0 and self.furthest[n - 1] > s

    def around(self, s: int, e: int) -> bool:
        """Whether one of them has all of text[s:e]."""
        n = bisect_right(self.starts, s)
        return n > 0 and self.furthest[n - 1] >= e

    def another_over(self, s: int, e: int) -> bool:
        """over(), by another one than text[s:e] itself."""
        n = bisect_left(self.spans, (s, e))
        if self.spans[n:n + 1] != [(s, e)]:
            return self.over(s, e)
        return (n > 0 and self.furthest[n - 1] > s) or bisect_left(self.starts, e) > n + 1

    def another_around(self, s: int, e: int) -> bool:
        """around(), by another one than text[s:e], which is one of them."""
        n = bisect_left(self.spans, (s, e))
        return (n > 0 and self.furthest[n - 1] >= e) or self.starts[n + 1:n + 2] == [s]

    def part_of(self, s: int, e: int) -> bool:
        """Whether one of them has a part of text[s:e] and not all of it: it starts or ends inside."""
        return (bisect_left(self.starts, e) > bisect_right(self.starts, s)
                or bisect_left(self.ends, e) > bisect_right(self.ends, s))

    def within(self, s: int, e: int) -> list[tuple[int, int]]:
        """Those that text[s:e] has all of."""
        return [x for x in self.spans[bisect_left(self.starts, s):bisect_left(self.starts, e)] if x[1] <= e]


def _those_over(found: list[re.Match], s: int, e: int) -> list[re.Match]:
    """Those of found, the matches of one pattern in the order of the text, that have a part of text[s:e]."""
    return found[bisect_right(found, s, key=re.Match.end):bisect_left(found, e, key=re.Match.start)]


# For the patterns: every sign of _SIGNS as the first of its row, and the wide forms of ASCII characters and the like as those
_PLAIN = _READ_AS | {0xff01 + n: chr(0x21 + n) for n in range(94)} | str.maketrans("\u2044\u2215\ufe62\ufe6b", "//+@")
_NOT_PLAIN = re.compile("[" + "".join(re.escape(chr(c)) for c in _PLAIN if not chr(c).isspace()) + HIDDEN + "]")


def _plainly(text: str) -> tuple[str, list[int]] | None:
    """text as the patterns are written, without the signs that don't show, and where each of its characters is in text. None
    when that is text itself, but for its spaces, which the patterns read as they are."""
    if not _NOT_PLAIN.search(text):
        return None
    read = text.translate(_PLAIN)
    where = [i for i, ch in enumerate(read) if ch != HIDDEN]
    return "".join(read[i] for i in where), where


# Each pattern, in the order they are tried, with the country it belongs to (#204): None for the general ones, which
# always run, or a region code, run only when anonymiser.regions lists it.
PATTERNS: list[tuple[str, re.Pattern, str | None]] = [
    ("EMAIL", re.compile(r"\b[\w.+-]+@[\w-]+\.[\w.-]+\b"), None),
    ("URL", re.compile(rf"{WORD_START}https?://\S+|{WORD_START}www\.\S+|{WORD_START}[\w-]+\.(?:com|sg|net|org|io|me|co)"
                       rf"(?:(?:/\S*)?\b|{WORD_END})", re.I), None),
    ("ID", re.compile(rf"{WORD_START}[STFGM]\d{{7}}[A-Z]{WORD_END}", re.I), "sg"),                 # NRIC and FIN shapes
    # the number of a payment card, in its groups or in one. In doubt it goes: an order number can have that shape too. Before the phone numbers, which would take a part of it.
    # Not four years in a row
    ("CODE", re.compile(rf"{WORD_START}(?!(?:(?:19|20)\d\d[ -]){{3}})(?:\d{{4}}([^\S\r\n]{{1,2}}|-|)\d{{4}}\1\d{{4}}\1\d{{4}}(?:\1\d{{1,3}})?|"
                        rf"3[47]\d{{2}}([^\S\r\n]{{1,2}}|-|)\d{{6}}\2\d{{5}}){WORD_END}"), None),
    # mobiles and landlines, the country code also written onto them (#535), and letters before and after them, as in
    # "hp91234567" (#567). In doubt it goes: an order number can have that shape too
    ("PHONE", re.compile(r"(?:(?:\+?65[\s-]?)?(?<![0-9_])|(?:(?<![0-9_])|\+)65)[3689]\d{3}[\s-]?\d{4}(?![0-9_])"), "sg"),
    ("PHONE", re.compile(rf"\+\d{{1,3}}[\s-]?\d{{2,4}}[\s-]?\d{{3,4}}[\s-]?\d{{3,4}}{WORD_END}"), None),
    # with a country code, 9 to 15 digits in groups of any size: "+65 9123 4567", "0044 (0)20 7946 0958"
    ("PHONE", re.compile(r"(?:\+(?!\d{1,2}[^\S\r\n](?:19|20)\d\d-[01]\d-[0-3]\d(?!\d))|(?<![\d.,/-])(?<!\d:)00[^\S\r\n]?)[1-9](?:[^\S\r\n]?[()./-]{0,2}[^\S\r\n]?\d){8,14}(?!\d)"), None),
    ("ADDRESS", re.compile(rf"{WORD_START}\d{{1,4}}[a-z]?\s+(?:[A-Z][a-z]+\s+){{1,4}}(?:Avenue|Ave|Street|St|Road|Rd|Drive|Dr|"
                           r"Crescent|Cres|Lane|Ln|Way|Walk|Close|Link|Central|Rise|Place|Pl|Terrace|Ter|Grove|View)"
                           rf"{WORD_END}\.?(?:\s+\d{{1,3}}[a-z]?{WORD_END})?"), None),  # "221 Baker Street", "456 Kings Road 3"
    ("ADDRESS", re.compile(rf"{WORD_START}(?:blk|block)\s*\d{{1,4}}[a-z]?{WORD_END}(?:[^\n,.]{{0,30}}#\d{{1,3}}-\d{{1,5}}[a-z]?)?",
                           re.I), "sg"),
    ("ADDRESS", re.compile(rf"#\d{{1,3}}-\d{{1,5}}[a-z]?{WORD_END}", re.I), "sg"),
    ("POSTCODE", re.compile(rf"{WORD_START}(?:singapore\s*|sg[^\S\r\n]*|s\(?)?\d{{6}}{WORD_END}\)?", re.I), "sg"),
    # booking refs, OTP-like codes
    ("CODE", re.compile(rf"{WORD_START}(?=[A-Z0-9]*\d)(?=[A-Z0-9]*[A-Z])[A-Z0-9]{{8,}}{WORD_END}"), None),
    ("DATE", re.compile(rf"{WORD_START}(?:\d{{1,2}}[/-]\d{{1,2}}[/-]\d{{2,4}}|\d{{4}}-\d{{2}}-\d{{2}}){WORD_END}"), None),
]

# One of these is in every match of the pattern: without any, a long row of letters and signs isn't read again from each one
_HAS = {"EMAIL": ("@",), "URL": (".", ":")}

# The towns of each region: each becomes a place stand-in, one per town however it is written (#130), since with
# where someone lives or works a town narrows them down.
REGION_TOWNS: dict[str, frozenset[str]] = {"sg": frozenset(SG_TOWNS)}
REGIONS = frozenset(REGION_TOWNS) | {r for *_x, r in PATTERNS if r}
ALL_TOWNS = frozenset().union(*REGION_TOWNS.values())


@dataclass(frozen=True)
class Locale:
    """What the regions switched on add: their towns and patterns (#204)."""
    regions: tuple[str, ...]
    towns: frozenset[str]
    patterns: tuple[tuple[str, re.Pattern], ...]
    place_re: re.Pattern            # a town or a country: never a name, and no find is replaced inside one
    town_re: re.Pattern | None      # a town, with any signs between its words: becomes a place stand-in


@functools.lru_cache(maxsize=None)
def locale(regions: tuple[str, ...] = ()) -> Locale:
    unknown = sorted(set(regions) - REGIONS)
    if unknown:
        raise cfg.SettingError(f"anonymiser.regions: no patterns for {', '.join(unknown)} (known: {', '.join(sorted(REGIONS))})")
    towns = frozenset().union(*(REGION_TOWNS.get(r, frozenset()) for r in regions))
    return Locale(regions=tuple(regions), towns=towns,
                  patterns=tuple((k, p) for k, p, r in PATTERNS if r is None or r in regions),
                  place_re=_phrases(towns | COUNTRIES), town_re=_phrases(towns, rf"[\s{_ANY}]+") if towns else None)


def locale_for(c: cfg.Config) -> Locale:
    """The locale anonymiser.regions asks for; none by default, so only the general patterns run."""
    regions = c.get("anonymiser.regions") or ()
    if isinstance(regions, str):
        regions = [regions]
    return locale(tuple(sorted({str(r).strip().lower() for r in regions if str(r).strip()})))


GENERAL = locale(())


@dataclass
class Replacement:
    kind: str
    token: str
    source: str

    def as_dict(self) -> dict:
        return {"kind": self.kind, "token": self.token, "source": self.source}


@dataclass
class CleanPayload:
    """A payload that has been through pseudonymise(). Only this type may be sent to an outside model or MCP."""
    payload: object
    replacements: list[dict]
    purpose: str
    # Whether it was made with every check that the measurement counts (gate.EVERY_CHECK): the doors in outbound.py ask
    # for it before text from your conversations goes out (#453).
    every_check: bool = False
    # The checks that can be switched off and read it (gate.left_on), for text that got every check or was made ready on the privacy
    # level "My own decision" (level.py, #595). None for any other payload.
    left_on: frozenset[str] | None = None
    target: str | None = None  # the outside model it was made for (outside_key.Target.mark), and the only one it goes to (#8)
    names: dict[str, str] = field(default_factory=dict, repr=False)  # what each [NAME_1] stands for; it never leaves
    _minted: bool = field(default=False, repr=False)

    def json(self) -> str:
        return json.dumps(self.payload, ensure_ascii=False, sort_keys=True, default=str)

    def hash(self) -> str:
        return hashlib.sha256(self.json().encode()).hexdigest()

    def put_back(self, text: str) -> str:
        """An outside model's answer with each [NAME_1] as the word it stood for, for showing it here."""
        return _NUMBERED_NAME.sub(lambda m: self.names.get(m.group(0).upper(), m.group(0)), text)


class Keyring:
    def __init__(self, key: str):
        self.fernet = Fernet(key.encode())
        self.hmac_key = hashlib.sha256(b"pseudonym-hash|" + key.encode()).digest()

    @classmethod
    def load(cls) -> "Keyring":
        return cls(cfg.read_secret("pseudonym.key"))

    def h(self, value: str) -> str:
        """The hash a value is found again by, the same for both ways to store an accent (composed)."""
        return self.hash_as_written(composed(value))

    def hash_as_written(self, value: str) -> str:
        return hmac.new(self.hmac_key, value.strip().lower().encode(), hashlib.sha256).hexdigest()

    def enc(self, value: str) -> bytes:
        return self.fernet.encrypt(value.encode())

    def dec(self, blob: bytes) -> str:
        return self.fernet.decrypt(bytes(blob)).decode()


# One Presidio engine per process (#34). Building it loads the spaCy models, more than 900 MB at
# its peak. Built per Anonymiser, every MCP call loaded them again, and a few calls at once (MetaMCP sends them in
# parallel) went past the MCP container's 1 GiB limit and got it killed mid-request. The lock makes callers that
# arrive while it is being built wait for that one build instead of starting their own.
_PRESIDIO_LOCK = threading.Lock()
_PRESIDIO_TURN = threading.Lock()  # one text at a time: see presidio_finds
_PRESIDIO: dict = {}


def _hand_back_memory() -> None:
    """Return the memory the models have finished with to the system. glibc keeps it otherwise, once for each thread
    that read a text, so the MCP server stayed hundreds of MB larger after a few long ones (#161). Does nothing where
    the C library has no malloc_trim."""
    try:
        ctypes.CDLL(None).malloc_trim(0)
    except (OSError, AttributeError):
        pass


def _suffix_list_from_package() -> None:
    """Presidio's URL and e-mail checks ask tldextract for the public suffix list. By default tldextract reads it
    from a disk cache and takes a lock file there even to read, which fails on the read-only filesystem the web app,
    MCP server and importer run on (#209), and fetches it from the internet when the cache is empty. Use the list
    that ships with tldextract instead: no disk, no lock, no network."""
    try:
        import tldextract.tldextract as tx
    except ImportError:
        return
    tx.TLD_EXTRACTOR = tx.TLDExtract(cache_dir=None, suffix_list_urls=(), fallback_to_snapshot=True)


ANY = "xx"  # spaCy's code for the model that was made from Wikipedia in many languages (#8)


def _build_presidio():
    _suffix_list_from_package()
    try:
        import spacy
        from presidio_analyzer import AnalyzerEngine
        from presidio_analyzer.nlp_engine import NlpEngineProvider

        logging.getLogger("presidio-analyzer").setLevel(logging.ERROR)

        models = [{"lang_code": "en", "model_name": "en_core_web_sm"}]
        try:
            import zh_core_web_sm  # noqa: F401
            models.append({"lang_code": "zh", "model_name": "zh_core_web_sm"})
        except ImportError:
            pass
        provider = NlpEngineProvider(nlp_configuration={
            "nlp_engine_name": "spacy",
            "models": models,
            "ner_model_configuration": {
                "model_to_presidio_entity_mapping": {
                    "PERSON": "PERSON", "PER": "PERSON", "GPE": "LOCATION", "LOC": "LOCATION",
                    "FAC": "LOCATION", "ORG": "ORGANIZATION",
                },
                "labels_to_ignore": ["CARDINAL", "ORDINAL", "QUANTITY", "MONEY", "PERCENT", "TIME", "DATE",
                                     "NORP", "MISC", "LANGUAGE", "EVENT", "PRODUCT", "WORK_OF_ART", "LAW"],
            },
        })
        engine = provider.create_engine()
        try:
            import xx_ent_wiki_sm  # noqa: F401
        except ModuleNotFoundError as e:
            if e.name != "xx_ent_wiki_sm":
                raise
        else:  # one that is there and doesn't load makes Presidio unavailable: nothing may be read without it unsaid
            # Without the words it was made from: 1.4 million, which it never looks at, and 280 MB of memory instead of 20
            engine.nlp[ANY] = spacy.load("xx_ent_wiki_sm", exclude=["vocab"])
        return AnalyzerEngine(nlp_engine=engine, supported_languages=[*engine.nlp])
    except Exception as e:  # not installed in this image or model missing
        log.warning("Presidio not available (%s): text that would leave the server is refused, and local text is read without it", e)
        return None


# What Presidio's finds depend on beside its settings (#457).
_DETECTORS = ("presidio-analyzer", "spacy", "en-core-web-sm", "zh-core-web-sm", "xx-ent-wiki-sm")

# Which models read which text (presidio_finds), kept with the versions: a change of it needs another value here
_WHO_READS = {"text with Chinese": "all three, two of them without the Chinese"}


@functools.lru_cache(maxsize=1)
def _installed() -> dict[str, str | None]:
    return {name: name_model.version(name) for name in _DETECTORS}


def detector_versions() -> dict[str, str | None]:
    """{package: version} of what finds names here beside the models; None for one that isn't installed. With them,
    which of them read which text. A measurement counts only while all of this is the same."""
    return {**_installed(), **_WHO_READS}


def shared_presidio():
    """This process's Presidio engine, built on first use; None when it can't be, which is tried again after a while."""
    with _PRESIDIO_LOCK:
        if "engine" not in _PRESIDIO or (_PRESIDIO["engine"] is None
                                         and time.monotonic() - _PRESIDIO.get("at", 0.0) >= PRESIDIO_RETRY_SECONDS):
            _PRESIDIO.update(engine=_build_presidio(), at=time.monotonic())
            _hand_back_memory()
        return _PRESIDIO["engine"]


def presidio_works() -> bool:
    """Whether this process's Presidio reads a text, tried on made-up ones: Chinese has a model of its own."""
    try:
        engine = shared_presidio()
        for text in ("Ana met Ben in the park.", "小明在公园见了小红。"):
            presidio_finds(engine, text, ["PERSON"])
    except PresidioFailed:
        return False
    return engine is not None


class PresidioFailed(RuntimeError):
    """Presidio raised an error while it read a text. Only the error's type is in the message, as its own words could
    quote the text."""


class PresidioUnavailable(RuntimeError):
    """Presidio is switched on but doesn't work, so a payload that would leave the server isn't made (#454)."""


_IN_WORD = re.compile(rf"[^\W{_UNSPACED}]")
_STAND_IN = re.compile(r"(?:Person|Place|Org|Handle|Name)_\d{3}|Self(?![A-Za-z])")
_STAND_IN_BEFORE = re.compile(r"(?:(?:Person|Place|Org|Handle|Name)_\d{3,}|(?<![A-Za-z])Self)\Z")
_BETWEEN = frozenset("of the a with from to in at on for".split())
_ENDING = r"['’](?:s|ll|d|re|ve|m|t)\b"
_LEFT_WORD = re.compile(rf"(?<!\w)(?<!\w['’])\w+(?:(?:(?!{_ENDING})['’]|-)\w+)*", re.IGNORECASE)
_ENDING_FIRST = re.compile(rf"(?<=\w){_ENDING}", re.IGNORECASE)


def _left_over(text: str, start: int, end: int) -> list[tuple[int, int]]:
    """The words in text[start:end], which a find has beside another one: a span for each line, without an ending such as
    the 's of "Ana's", without an "and" at either end, and without an "in" before other words."""
    out = []
    for line in re.finditer(r"[^\n]+", text[start:end]):
        at = start + line.start()
        if ending := _ENDING_FIRST.match(text, at, start + line.end()):  # right after a letter; 'Jo' in quotes is a word
            at = ending.end()
        words = list(_LEFT_WORD.finditer(text[at:start + line.end()]))
        while words and words[0].group(0) in (_BETWEEN | {"and", "or"} if words[1:] else ("and", "or")):
            words.pop(0)
        while words and words[-1].group(0) in ("and", "or"):
            words.pop()
        if words:
            last = at + words[-1].end()
            while last < end and unicodedata.category(text[last])[0] == "M":  # a vowel above or below a letter, as in Thai
                last += 1
            out.append((at + words[0].start(), last))
    return out


def _free_in(text: str, taken: list[re.Match]) -> Callable[[int, int], bool]:
    """Whether text[start:end] is clear of every one of taken, without going through them all for each find."""
    marks = bytearray(len(text))
    for m in taken:
        marks[m.start():m.end()] = b"x" * (m.end() - m.start())
    return lambda start, end: marks.find(b"x", start, end) < 0


def _around_stand_ins(text: str, s: int, e: int, stand_ins: list[re.Match], headers: list[re.Match]) -> list[tuple]:
    """The stand-ins in text[s:e], each as a span that puts itself back, for a find that takes in more than those: they stay,
    and the rest of the find is replaced as what is left over (#489). Empty when nothing is left, or when it reaches into
    one of the app's line headers."""
    inside = _those_over(stand_ins, s, e)
    if _those_over(headers, s, e) or any(m.start() <= s and e <= m.end() for m in inside):
        return []
    return [(*m.span(), "person", m.group(0), "known") for m in inside]


def _a_part(span: tuple) -> bool:
    """Whether a span is a part of a find that was read in parts (Anonymiser._in_parts): a name found whole there goes first."""
    return span[2] == "name" and span[4] not in ("caps", GONE)


def _beside_letters(text: str, s: int, e: int, source: str, stand_ins: list[re.Match], headers: list[re.Match]
                    ) -> list[tuple]:
    """The spans for a name in text[s:e] that takes in stand-ins written with no space beside other letters. It isn't saved:
    who it is can't be said."""
    if STRUCTURE_RE.search(text[s:e]) or not all(re.search(r"\w", text[m.start() - 1:m.start()] + text[m.end():m.end() + 1])
                                                 for m in _those_over(stand_ins, s, e)):
        return []
    around = _around_stand_ins(text, s, e, stand_ins, headers)
    return [*around, (s, e, "person", "[NAME]", source)] if around else []


PRESIDIO_ENTITIES = ("PERSON", "LOCATION", "ORGANIZATION", "EMAIL_ADDRESS", "PHONE_NUMBER", "URL")
_NAMED = ("PERSON", "LOCATION", "ORGANIZATION")
PRESIDIO_MIN_SCORE = 0.5  # Presidio finds below this score are not counted
NOT_STARTED = "it couldn't be started"
PRESIDIO_RETRY_SECONDS = 300  # an engine that couldn't be built is tried again this much later


# Chinese characters, and kana, which are Japanese beside them: the other two models were made from neither
_NOT_FOR_THEM = re.compile(r"[\u3400-\u9fff々〆\u3041-\u309f\u30a1-\u30fa\u30fc-\u30ff\uff66-\uff9f]+")
_AT_A_GAP = " \t\n,;:!?.()，、。；：！？（）「」"  # what a part of a find doesn't start or end with


def _for_the_others(text: str) -> str | None:
    """What the models that don't read Chinese are given of a text that has some, each character at its place in text; None when
    it has no letters but those and kana. They would find only pieces of words there, which are saved and then replaced everywhere."""
    without = _NOT_FOR_THEM.sub(lambda m: " " * len(m.group(0)), text)
    return without if any(map(str.isalpha, without)) else None


def _as_in(text: str, read: str, found) -> list:
    """Finds in read as finds in text. One that goes on past Chinese which read has spaces for is one for each part around it:
    its model never saw that there is something between them."""
    out = []
    for r in found:
        if text[r.start:r.end] == read[r.start:r.end]:
            out.append(r)
            continue
        at = r.start
        for gap in [*_NOT_FOR_THEM.finditer(text, r.start, r.end), None]:
            s, e = at, gap.start() if gap else r.end
            at = gap.end() if gap else e
            s, e = e - len(text[s:e].lstrip(_AT_A_GAP)), s + len(text[s:e].rstrip(_AT_A_GAP))
            if s < e:
                part = copy.copy(r)
                part.start, part.end = s, e
                out.append(part)
    return out


def presidio_finds(engine, text: str, entities) -> list:
    """Presidio's results for entities in text at or above PRESIDIO_MIN_SCORE. A text is read as English and, for names, by the
    model for many languages too: nothing has to tell which language it is, and the two find more than either does, in English as
    well (#8). One with Chinese in it is read by the Chinese model, and by those two without the Chinese characters
    (_for_the_others). Where there is no model for Chinese, they read all of it.
    What several find is all returned, overlaps too: _apply joins them.
    PresidioFailed when any of them fails: nobody may take that for a text with no names in it (#454). The anonymiser and the name
    model's training (#77) both read Presidio here.

    Threads take turns. A long conversation needs 100 MB or more while it is read, so four calls at once could take
    the MCP server past its 1 GB limit (#161); what is found is the same either way."""
    if engine is None or not text.strip():
        return []
    others = [x for x in ("en", ANY) if x in engine.supported_languages]
    asked = [(lang, text) for lang in others]
    if _CJK.search(text) and "zh" in engine.supported_languages:
        rest = _for_the_others(text)
        asked = [("zh", text), *((lang, rest) for lang in others if rest is not None)]
    with _PRESIDIO_TURN:
        try:
            results = [r for lang, read in asked if (wanted := [x for x in entities if lang != ANY or x in _NAMED])
                       for r in _as_in(text, read, engine.analyze(text=read, language=lang, entities=wanted))]
        except Exception as e:
            log.warning("presidio failed: %s", type(e).__name__)
            raise PresidioFailed(type(e).__name__) from None
        finally:
            _hand_back_memory()
    return [r for r in results if r.score >= PRESIDIO_MIN_SCORE]


def caps_spans(text: str, loc: Locale = GENERAL, own: frozenset[str] = frozenset()) -> list[tuple]:
    """_caps_spans of text, and of text without the signs that don't show in its words: "Vor", and also the whole word."""
    spans = _caps_spans(text, loc, own)
    if shown := _as_shown(text):
        spans += set(_in_written(_caps_spans(shown[0], loc, own), shown[1])) - {*spans}
    return spans


def _caps_spans(text: str, loc: Locale, own: frozenset[str]) -> list[tuple]:
    """[NAME] for each capitalised word that isn't a stand-in, a known ordinary word (the common-words list,
    stopwords, the app's own wording, a town or country, a day, a month or a chat word) or part of a town name. A
    word that is also a common name (COMMON_WORDS: Grace, Mark, Will) is replaced even so. A word with 's or 't
    goes by the word before the apostrophe, and the whole of it is replaced (#60). own: words of the app's own text in
    it, spelled as there, which stay."""
    protected = Places(m.span() for r in (TOKEN_RE, LINE_HEADER_RE) for m in r.finditer(text))
    guarded = Places(m.span() for r in (loc.place_re, APP_RE) for m in r.finditer(text))
    spans = []
    for m in CAPS_RE.finditer(text):
        s, e = m.start(), m.end()
        word = m.group(1)
        if not word[0].isupper() or not any(ch.islower() for ch in word[1:]):
            continue  # lower case, all capitals or a script without case: left to the other passes
        if word in own or protected.over(s, e) or guarded.around(s, e) \
                or not _may_be_a_name(word.lower(), loc):
            continue
        spans.append((s, e, "name", "[NAME]", "caps"))
    return spans


def _may_be_a_name(w: str, loc: Locale) -> bool:
    """Whether a word that is written like a name, here in lower case, isn't known to be an ordinary one."""
    if w in CAPS_ALLOW or w in CAPS_WORDS_KEPT or CHAT_WORD_RE.fullmatch(w):
        return False
    return w in COMMON_WORDS or w in CAPS_NAME_WORDS or not (
        w in ORDINARY_ENGLISH or w in STOPWORDS or w in APP_WORDS or w in loc.towns or w in COUNTRIES)


def run_on_spans(raw: str, text: str, loc: Locale = GENERAL) -> list[tuple]:
    """_run_on_spans of text, and of text without the signs that don't show in its words."""
    spans = _run_on_spans(raw, text, loc)
    if shown := _as_shown(text):
        spans += set(_in_written(_run_on_spans((_as_shown(raw) or (raw,))[0], shown[0], loc), shown[1])) - {*spans}
    return spans


def _run_on_spans(raw: str, text: str, loc: Locale) -> list[tuple]:
    """[NAME] for each word that is written with no space beside other letters or a stand-in in text, if it was so in raw, the
    text before any check, in a run of letters that starts like a name: "vexley" and "KIT" in "Zorbina和vexley、KIT和Ann去".
    Before #489 such a run was one capitalised word and went whole, so whatever in it could be a name or a town still goes,
    however it is written. One all in capitals went too when a stand-in in it had brought small letters: "KIT和陈美玲"."""
    words = {m.group(0).lower() for run in _RUN_RE.findall(raw)
             if run[0].isupper() and (any(ch.islower() for ch in run[1:]) or run not in text)
             for m in _ONE_KIND_RE.finditer(run) if m.group(0) != run}
    words = {w for w in words if w in loc.towns or _may_be_a_name(w, loc)}
    if not words:
        return []
    stand_ins = [m.span() for m in TOKEN_RE.finditer(text)]
    kept = Places(stand_ins + [m.span() for r in (LINE_HEADER_RE, loc.place_re, APP_RE) for m in r.finditer(text)])
    starts, ends = {s for s, _e in stand_ins}, {e for _s, e in stand_ins}
    spans = []
    for m in _ONE_KIND_RE.finditer(text):
        s, e = m.span()
        if m.group(0).lower() not in words or kept.over(s, e):
            continue
        if s and s not in ends and re.match(r"[\d_@#/]", text[s - 1]):
            continue  # "3pm"
        if (s and text[s - 1].isalpha()) or text[e:e + 1].isalpha() or {s, s - 1} & ends or {e, e + 1} & starts:
            spans.append((s, e, "name", "[NAME]", "caps"))
    return spans


class _AnyCase(dict):
    """For str.translate: each letter as one that stands for all that a pattern in any case takes for the same."""

    def __missing__(self, code: int) -> str:
        ch = chr(code)
        one = next((x for x in (ch.casefold(), ch.lower()) if len(x) == 1), ch)
        self[code] = one
        return one


_ANY_CASE = _AnyCase({0x130: "i", 0x131: "i", 0x1fd3: "\u0390", 0x1fe3: "\u03b0", 0xfb05: "\ufb06"})


class _Words:
    """Words as _ANY_CASE has them, sorted, so that those that a text goes on with at some place are found by one search."""
    START = 3  # characters that each word has at least

    def __init__(self):
        self.ends: dict[str, set[re.Pattern | None]] = {}  # for each word: what makes it longer, None for nothing

    def add(self, word: str, longer: re.Pattern | None) -> None:
        self.ends.setdefault(word.translate(_ANY_CASE), set()).add(longer)

    def sort(self) -> None:
        self.sorted = sorted(self.ends)
        self.starts = {w[:self.START] for w in self.sorted}
        self.longest = max(map(len, self.sorted))
        self.lengths: list[tuple[int, ...]] = []  # for each word: of those that it starts with, and its own
        open_words: list[str] = []
        for w in self.sorted:
            while open_words and not w.startswith(open_words[-1]):
                open_words.pop()
            open_words.append(w)
            self.lengths.append(tuple(map(len, open_words)))

    def at(self, read: str, s: int) -> list[int]:
        """The lengths of the words that read has at s, the longest first. All of them start the last word that isn't sorted
        after what read has there."""
        here = read[s:s + self.longest]
        n = bisect_right(self.sorted, here) - 1
        if n < 0:
            return []
        word = self.sorted[n]
        same = len(word) if here.startswith(word) else bisect_left(range(len(word)), True, key=lambda k: word[:k + 1] != here[:k + 1])
        return [*reversed(self.lengths[n][:bisect_right(self.lengths[n], same)])]


class WordsAgain:
    """Any of these words, of three or more characters each, written in any case: what the pattern
    whole_words(words, not_after="@#/", digits=False) finds. A long text with thousands of them isn't compared with each one at
    each place. What makes a word longer goes by its own first and last letter, as another one of the text can stand for it."""

    def __init__(self, words):
        groups: dict[re.Pattern | None, _Words] = {None: _Words()}  # by what makes them longer before them
        for w in sorted(words, key=len, reverse=True):
            before, after = (None, None) if UNSPACED.search(w) else (_longer_re(w[0], True), _longer_re(w[-1], False))
            groups.setdefault(before, _Words()).add(w, after)
        self.groups = [(before, group) for before, group in groups.items() if group.ends]
        for _before, group in self.groups:
            group.sort()

    def find(self, text: str) -> list[tuple[int, int]]:
        read, out, at = text.translate(_ANY_CASE), [], 0
        while at <= len(read) - _Words.START:
            end = self._end(text, read, at)
            if end:
                out.append((at, end))
            at = end or at + 1
        return out

    def _end(self, text: str, read: str, s: int) -> int | None:
        """Where the longest word ends that starts at s, if one does."""
        start, ends = read[s:s + _Words.START], []
        for before, group in self.groups:
            if start not in group.starts or (before and s and (text[s - 1] in "@#/" or before.match(text, s - 1))):
                continue
            ends += next(([s + n] for n in group.at(read, s)
                          if any(after is None or not after.match(text, s + n) for after in group.ends[read[s:s + n]])), [])
        return max(ends, default=None)


def _longer_re(ch: str, digits: bool) -> re.Pattern:
    """What makes a word longer that starts or ends with ch."""
    return _LONGER_RE[_LATIN_CHAR.match(ch) is not None, ch.isalnum(), digits]


_LONGER_RE = {(_LATIN_CHAR.match(ch) is not None, ch.isalnum(), digits): re.compile(f"[{_longer(ch, digits)}]", re.IGNORECASE)
              for ch in ("a", "_", "\u044f", "\u0301") for digits in (True, False)}


_FROM_CONFIG = object()
SAVE_WAIT_MS = 2000  # the longest that saving a stand-in apart waits for a lock, which the caller itself can hold


def _name_parts(name: str) -> tuple[set[str], set[str]]:
    """(the forms of a display name that are matched in any case: whole, its longer parts and runs of parts; its parts that
    are matched only with their capital, as they are also everyday words or have two letters)."""
    forms, exact = {name.strip()} if name.strip() else set(), set()
    parts = name.split()
    if len(parts) > 1:
        for p in parts:
            if _CJK.search(p) and len(p) >= 2:
                forms.add(p)  # a name in Chinese characters: two of them are a whole given name
            elif len(p) >= 3 and p.lower() not in COMMON_WORDS:
                forms.add(p)
            elif (p.lower() in COMMON_WORDS or (len(p) == 2 and p.lower() not in TITLES)) and p[:1].isupper():
                # "Tan" alone could be anyone called Tan, so it gets a generic token, not this person's; a two-letter part is
                # a surname or a short given name, never left out (#251)
                exact.add(p)
    # a name in Chinese characters has no spaces: its last two characters are usually the given name, what people are called
    # by, so they are matched on their own too (#251)
    forms |= {p[-2:] for p in parts if _CJK.search(p) and len(p) >= 3}
    # runs of two or more name parts ("Mei Ling" from "Mei Ling Tan"), so they become one token
    forms |= {" ".join(parts[i:i + n]) for n in range(2, len(parts)) for i in range(len(parts) - n + 1)}
    return forms, exact


def _parted_at_dots(name: str) -> str:
    """name with a space for each dot between two of its words, as in "Rose.Hill", but not in an address, nor in everyday words
    such as "lunch.Will", whose dot has to stay (name_finder)."""
    parted = re.sub(r"\S+", lambda m: m.group(0) if _AN_ADDRESS.search(m.group(0)) else _DOT_IN_A_NAME.sub(" ", m.group(0)), name)
    words = words_of(parted)
    return name if words[:1] == ["unknown"] or not STOPWORDS.isdisjoint(words) and _reads_as_text(parted) else parted


def _parts_at_dots(name: str) -> tuple[set[str], set[str]]:
    """_name_parts of a name that _parted_at_dots() gave, without a run that has an initial in it, as the dot after that has to
    stay (name_finder), and without an initial on its own."""
    forms, exact = _name_parts(name)
    return ({f for f in forms if " " not in f or all(len(w) > 1 or UNSPACED.match(w) for w in words_of(f))},
            {w for w in exact if sum(map(str.isalpha, w)) > 1})


def _with_capitals(form: str) -> set[str]:
    """form with a space between its words and a capital at the start of each, and also with all the capitals that it has."""
    words = _BETWEEN_WORDS.split(form)
    return {" ".join(w.capitalize() for w in words), " ".join(w[:1].upper() + w[1:] for w in words)}


def _is_joined(text: str, s: int, e: int) -> bool:
    """Whether the words in text[s:e] are joined by more than spaces and line breaks: "i - will" and "goodman" are, "i will"
    isn't."""
    return re.search(rf"[_{HIDDEN}-]", text[s:e]) is not None or re.search(r"[ \n]", text[s:e]) is None


def _capital_fits(text: str, s: int, e: int) -> bool:
    """Whether a capital says that text[s:e], words such as "Do A", is a name there: not that of an "I", nor the one that any
    first word of a sentence has."""
    first, *others = _BETWEEN_WORDS.split(text[s:e])
    if any(w[:1].isupper() and w != "I" for w in others):
        return True
    return first[:1].isupper() and first != "I" and not starts_sentence(text[max(0, s - 200):], min(s, 200))


def _longer_number_fits(text: str, s: int, e: int, number: str, after: bool) -> bool:
    """Whether text[s:e], a word of a name that has this number right after it (or before it), has a longer one there with that in
    it: "tan" in "tan 20", of "Tan 2"."""
    if after:
        return re.compile(rf"[{_ANY}]{{1,{MOST_SIGNS}}}{number}\d").match(text, e) is not None
    return re.search(rf"\d{number}[{_ANY}]{{1,{MOST_SIGNS}}}$", text[max(0, s - MOST_SIGNS - len(number) - 1):s]) is not None


def _numbers_beside(name: str, surnames: set[str]) -> set[tuple[str, str, bool]]:
    """(a word, the number beside it in a name, whether that comes after it) for each of its surnames that is no everyday word:
    alone it is found only with a capital, and so nothing would say that "tan 20" has it in it."""
    parts = name.split()
    return {(w, n, after) for a, b in zip(parts, parts[1:]) for w, n, after in ((a, b, True), (b, a, False))
            if w in surnames and re.fullmatch("[0-9]+", n) and not _a_word(w.lower())}


_BESIDE_A_DASH = re.compile(rf"(?<!\S)(\S*[^\d{_ANY}])([{_ANY}]+)([0-9]+)(?!\w)|(?<!\w)([0-9]+)([{_ANY}]+)([^\W\d_]\S*)")


def _numbers_at_dashes(name: str) -> set[tuple[str, str, bool]]:
    """_numbers_beside for the words of a name with a dash between them and a number, as in "Tan-2": those that would be found
    alone with a space there, but for everyday and chat words."""
    found = {(m[1], m[3], True) if m[1] else (m[6], m[4], False) for m in _BESIDE_A_DASH.finditer(name) if "-" in (m[2] or m[5])}
    return {(w, n, after) for w, n, after in found if unicodedata.category(w[-1])[0] in "LM" and not _reads_as_text(w)
            and any(w in forms for forms in _name_parts(f"{w} {n}"))}


def _starts_with_capital(text: str, s: int, e: int) -> bool:
    """Whether text[s:e] starts with a capital, or in a script that has none."""
    return not text[s].islower() and _short_name_fits(text, s, e)


def _squeezed(name: str) -> str:
    """name in small letters, without the signs between its words."""
    return _SIGN_RUN.sub("", name).lower()


def _says_who(form: str) -> bool:
    """Whether a part of a name holds a word that can say whose it is: not only numbers and words such as "in" and "a"."""
    return any(not w.isdigit() and w not in STOPWORDS for w in _SIGN_RUN.split(form.lower()) if w)


# Those of COMMON_WORDS that are ordinary words
_WORDS_AND_NAMES = frozenset("april faith grace hope jade joy june low mark may ray rose sky sun will".split())


def _only_a_word(w: str) -> bool:
    """Whether a word, in lower case, is an everyday one that nobody is named after."""
    return w in STOPWORDS or (ordinary_phrase(w) and w not in EVERYDAY_NAMES)


def _a_word(w: str) -> bool:
    """Whether a word, in lower case, is an everyday one, also one that is a name too, such as "rose", but no surname such as "tan"."""
    return _only_a_word(w) or w in EVERYDAY_NAMES or w in _WORDS_AND_NAMES


def _reads_as_text(name: str) -> bool:
    """Whether every word of a name is an everyday or a chat word, so that with a dot between them it is mostly the end of one
    sentence and the start of the next: "lunch.Will"."""
    return all(_a_word(w) or w in CAPS_ALLOW or w in ("go", "us") or CHAT_WORD_RE.fullmatch(w) for w in words_of(name))


def _everyday(find: str) -> bool:
    """Whether a find is made of everyday words, one or more of which nobody is named after: "I-Will", but not "Rose-Hope", nor
    "An-Lee", which has a surname in it."""
    words = words_of(find)
    return any(map(_only_a_word, words)) and all(map(_a_word, words))


GONE = "forgotten"  # the source of a name of someone you forgot, which nothing outside this file says: a log has it as caps
GONE_NAME = "forgotten-name:"  # with its hash, what a stand-in for such a name is saved for: never the name
CHAT_TITLE = "chat-title:"  # with the chat's id, what the stand-in of someone known only by it is saved for: never the name


def unlinked_titles(conn) -> list[tuple[int, str]]:
    """(chat, title) of each one-to-one chat whose person nobody added, as nothing of it is stored: the title is their name."""
    return conn.execute("""SELECT id, title FROM chats WHERE kind = 'direct' AND counterpart_person_id IS NULL
                             AND deleted_at IS NULL AND title IS NOT NULL ORDER BY id""").fetchall()


def _without_headers(v, headed: frozenset[str], keep: frozenset[str]):
    """v with no line that looks like a transcript's header, but under the keys of headed, where the app made it (#638)."""
    if isinstance(v, str):
        return no_headers(v)
    if isinstance(v, dict):
        return {k: x if k in keep or (k in headed and isinstance(x, str)) else _without_headers(x, headed, keep) for k, x in v.items()}
    return [_without_headers(x, headed, keep) for x in v] if isinstance(v, (list, tuple)) else v


def _strings(v, keep: frozenset[str]):
    """Every text in v, at any depth, but those under the keys of keep."""
    if isinstance(v, str):
        yield v
    elif isinstance(v, dict):
        for k, x in v.items():
            if k not in keep:
                yield from _strings(x, keep)
    elif isinstance(v, (list, tuple)):
        for x in v:
            yield from _strings(x, keep)


def _map_strings(v, change, keep: frozenset[str]):
    """v with change() of every text that _strings gives."""
    if isinstance(v, str):
        return change(v)
    if isinstance(v, dict):
        return {k: x if k in keep else _map_strings(x, change, keep) for k, x in v.items()}
    return [_map_strings(x, change, keep) for x in v] if isinstance(v, (list, tuple)) else v


def without_accents(text: str) -> str:
    """text with Latin letters as they are typed without their accents: "Zoe Muller"."""
    return text if text.isascii() else _ACCENTED.sub(lambda m: unicodedata.normalize("NFD", m.group(0))[0].translate(_PLAIN_LATIN), text)


_ACCENTED = re.compile(f"(?![ -~])[{_LATIN_LETTERS}]")
_PLAIN_LATIN = str.maketrans("øØłŁđĐıßþÞðÐ", "oOlLdDistTdD")


def _as_typed(name: str) -> set[str]:
    """A name, and how people write it who don't look for the right keys."""
    name = composed(name)
    both = {name, without_accents(name)}
    return both | {n.replace("'", "\u2019") for n in both} | {n.replace("\u2019", "'") for n in both}


def _plain_words(name: str) -> str:
    """A name in small letters, with one space between its words whatever stands there."""
    return " ".join(re.findall(r"\w+", _LOW_LINES.sub(" ", composed(name)).lower()))


class Anonymiser:
    def __init__(self, conn, c: cfg.Config, keyring: Keyring | None = None, llm=None, name_detector=_FROM_CONFIG,
                 saves: bool = True):
        """name_detector: the name-detection model to ask (#67), or None for none; by default the names service
        when anonymiser.name_model.enabled is on. saves: False for a measurement, whose finds only this object knows, and which
        runs without the names of people you forgot, as what it counts is how well a stranger's name is found."""
        self.conn = conn
        self.saves = saves
        self._only: set[int] | None = None  # _only_names_of
        self._titles = self._finds = True
        self._left_out: tuple | None = None  # as_written
        self._unsaved: dict[tuple[str, str], tuple[str, str, str]] = {}  # {(kind, hash): (value, stand-in, source)} without saves
        self._not_saved: dict[str, str] = {}  # {stand-in: what it was given for}, where that has the name of someone you forgot
        self._own_transaction = False  # new stand-ins can't be saved apart from the caller's work
        self.c = c
        self.loc = locale_for(c)
        self.keys = keyring or Keyring.load()
        self.llm = llm
        self.name_detector = name_model.for_anonymiser(c) if name_detector is _FROM_CONFIG else name_detector
        self.name_model_down: str | None = None  # why the name model didn't answer, once it hasn't
        self.sweep_down: str | None = None  # why the extra check didn't answer, once it hasn't (#251)
        self.swept = False  # whether the last texts went through the extra check
        self.before_the_wait = None  # called before your own model reads them, which can take minutes
        self._capitalised: set[str] = set()  # words that the capitalised-word pass replaced in an earlier payload
        self.gone = None  # the names of people you forgot (forgotten_names.Forgotten), read with the known ones
        self.unreadable_finds = 0  # saved finds the key can't decrypt: they can't be replaced (#251)
        self._found: dict[str, list[tuple[int, int, float]]] = {}  # the name model's spans per text, this payload
        self._names: list[tuple[NameFinder, str, str, str]] | None = None
        self._surfaces: list[tuple[str, str, str, str]] = []  # what _names was made from
        self._names_apart: list[tuple[NameFinder, str, str, str]] | None = None
        self._as_one: set[str] = set()  # known names in which a _ or a - is no space
        self._as_saved: set[str] = set()  # saved finds that count only with the signs they were written with
        self._no_dots: set[str] = set()  # saved finds of everyday words, which are read with the dots that they have and no others
        self._joined: set[str] = set()  # saved finds of everyday words that count only with a sign in them that isn't a space
        self._numbered: set[str] = set()  # saved finds such as "Person_1", which is none in "Person_12"
        self._parted: set[str] = set()  # saved finds that would be refused without the signs in them that don't show
        self._by_capitals: list[tuple[str, str, str, str]] = []  # words that are a name only by their capitals, as _surfaces
        self._by_numbers: list[tuple[str, str, bool]] = []  # surnames in a name with a number (_numbers_beside)
        self._written: set[tuple[str, str]] = set()  # (a known name in lower case, its stand-in)
        self._need_capital: set[tuple[str, str]] = set()  # (part of a name you typed, Self), found only with a capital
        self._like_stand_ins: set[str] = set()  # known names, in lower case, with the form of a stand-in (#649)
        self._saved: dict[tuple[str, str], str] = {}  # {(kind, a saved find in lower case): its stand-in}
        self.presidio_down: str | None = None  # why Presidio didn't read a text, once it hasn't (#454)
        self._presidio_read = False  # whether it read one of this payload's
        self._leaves = False         # whether this payload would leave the server

    # ---------- tokens ----------
    def _next_token(self, prefix: str) -> str:
        """A stand-in that nobody has had: a sequence gives each number once, also to two pieces of work at the same time
        and after a person who had one was forgotten (#487)."""
        while True:
            n = self.conn.execute("SELECT nextval(%s::regclass)", (f"pseudonym_numbers_{prefix.lower()}",)).fetchone()[0]
            tok = f"{prefix}_{n:03d}"
            if not self.conn.execute("SELECT 1 FROM pseudonyms WHERE token = %s", (tok,)).fetchone():
                return tok

    def _unsaved_token(self, prefix: str) -> str:
        """The next stand-in for a find that isn't saved: past the saved ones, and taking no number from them."""
        n = self.conn.execute("SELECT coalesce(max(substring(token FROM '_([0-9]{1,18})$')::bigint), 0) FROM pseudonyms "
                              "WHERE token LIKE %s", (prefix + "\\_%",)).fetchone()[0]
        return f"{prefix}_{n + 1 + len(self._unsaved):03d}"

    def token_for(self, kind: str, real: str, source: str, person_id: int | None = None) -> str:
        h = self.keys.h(real)
        # One saved before #526 with its accents as separate characters, some or all, has the hash of that, and keeps its
        # stand-in. With only some it isn't known which, but its value is read with the known names.
        before = [self.keys.hash_as_written(v) for v in (real, apart(real))]
        real = composed(real)
        row = self.conn.execute(
            "SELECT token FROM pseudonyms WHERE kind = %s AND real_value_hash = ANY(%s) ORDER BY real_value_hash <> %s",
            (kind, [h, *before], h)).fetchone()
        if token := row[0] if row else self._saved.get((kind, as_stored(real).lower())) or self._saved.get((kind, real.lower())):
            return token
        prefix = {"person": "Person", "place": "Place", "org": "Org", "handle": "Handle"}.get(kind, "Name")
        find = source in ("presidio", "name_model", "llm_sweep")
        if find and self.saves and self.gone is not None and self.gone.more_since(self.conn):
            self._read_gone()  # Forget deletes the saved finds with the name once, so none may be saved after it
        if find and self._was_forgotten(real):
            # The name isn't saved again, only its hash: whoever gets the text sees the same stand-in each time, as for any other
            token = self.token_for(kind, GONE_NAME + self.gone.as_hash(real), "known")
            self._not_saved[token] = real
            return token
        if not self.saves:
            if (kind, h) not in self._unsaved:
                self._unsaved[kind, h] = (real, self._unsaved_token(prefix), source)
            return self._unsaved[kind, h][1]
        return self._save([(kind, prefix, real, h, source, person_id)])[0]

    def _was_forgotten(self, name: str) -> bool:
        """Whether this is the name of someone you forgot, and found as such wherever it is."""
        if self.gone is None:
            self._read_gone()
        return bool(self.gone) and self.gone.finds_alone(name)

    def _read_gone(self) -> None:
        if self.saves:
            from .forgotten_names import Forgotten
            self.gone = Forgotten.load(self.conn)

    def _save(self, new: list[tuple]) -> list[str]:
        """The stand-in of each (kind, prefix, value, hash, source, person id), saved in a short transaction of its own.
        The caller's can go on for minutes while your own model reads: work that found the same name would wait for its end,
        and two that wait for each other fail (#487). In the caller's transaction only when that can't be, as for a person
        whom that one has just added."""
        new = [(*x, self._next_token(x[1])) for x in new]
        if not self._own_transaction:
            try:
                with psycopg.connect(self.conn.info.dsn, password=self.conn.info.password or None) as aside:
                    # Without waiting for the disk: the caller's commit, before anything is sent, puts these on it too
                    aside.execute(f"SET LOCAL lock_timeout = '{SAVE_WAIT_MS}ms'; SET LOCAL synchronous_commit = off")
                    return [self._insert(aside, *x) for x in new]
            except psycopg.Error as e:
                log.info("new stand-ins are saved with the work that found them: %s", type(e).__name__)
                self._own_transaction = not isinstance(e, psycopg.errors.ForeignKeyViolation)
        return [self._insert(self.conn, *x) for x in new]

    def _insert(self, conn, kind: str, prefix: str, real: str, h: str, source: str, person_id: int | None, tok: str) -> str:
        while True:
            row = conn.execute(
                """INSERT INTO pseudonyms (kind, real_value_enc, real_value_hash, token, person_id, source)
                   VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT DO NOTHING RETURNING token""",
                (kind, self.keys.enc(real), h, tok, person_id, source)).fetchone()
            # Nothing written: someone else has just saved this name, and has given it its stand-in
            row = row or conn.execute("SELECT token FROM pseudonyms WHERE kind = %s AND real_value_hash = %s", (kind, h)).fetchone()
            if row:
                return row[0]
            tok = self._next_token(prefix)  # that number was put into the table by hand

    def person_token(self, person_id: int) -> str:
        return self._person_tokens([person_id])[person_id]

    def _person_tokens(self, ids: list[int]) -> dict[int, str]:
        """The stand-in of each of these people. New ones are saved together, and in one order, so that two pieces of work
        that do this at once never wait for each other in a circle."""
        from ..db import me_person_id

        out = dict(self.conn.execute(
            """SELECT DISTINCT ON (person_id) person_id, token FROM pseudonyms
               WHERE kind = 'person' AND source = 'known' AND person_id = ANY(%s) ORDER BY person_id, id""", (ids,)).fetchall())
        if (me := me_person_id(self.conn)) in ids:
            out[me] = SELF_TOKEN
        new = [(pid, f"person-id:{pid}") for pid in sorted({*ids} - {*out})]
        if not self.saves:
            return out | {pid: self.token_for("person", value, "known", pid) for pid, value in new}
        # One that is saved by its value already belongs to someone merged into another person since
        hashes = {pid: self.keys.h(value) for pid, value in new}
        had = dict(self.conn.execute("SELECT real_value_hash, token FROM pseudonyms WHERE kind = 'person' AND "
                                     "real_value_hash = ANY(%s)", (list(hashes.values()),)).fetchall()) if new else {}
        out |= {pid: had[h] for pid, h in hashes.items() if h in had}
        if new := [x for x in new if x[0] not in out]:
            out |= zip([pid for pid, _v in new],
                       self._save([("person", "Person", value, hashes[pid], "known", pid) for pid, value in new]))
        return out

    def person_for_token(self, token: str) -> int | None:
        from ..db import me_person_id

        if token == SELF_TOKEN:
            return me_person_id(self.conn)
        row = self.conn.execute(
            "SELECT person_id FROM pseudonyms WHERE token = %s AND kind = 'person'", (token,)
        ).fetchone()
        return row[0] if row else None

    # ---------- pass 1: known names ----------
    def _known_names(self) -> list[tuple[NameFinder, str, str, str]]:
        """(what finds it, stand-in, source, kind) for every name the app knows, longest first."""
        if self._names is not None:
            return self._names
        from .. import people_merge
        from ..db import me_person_id, name_gone, unnamed

        me = me_person_id(self.conn)
        entries: list[tuple[str, ...]] = []  # (surface form, token), then with its source and kind
        given: list[tuple[str, str]] = []  # the same, for given_names
        in_apart: list[tuple[str, str]] = []  # the same, only for a text with its accents apart
        exact: set[str] = set()  # surnames that are also everyday words: matched only when capitalised
        usernames: set[str] = set()
        names_too: set[str] = set()  # the names in entries that aren't usernames
        no_words: set[str] = set()   # those of them in which a _ or a - is no space all the same
        by_capitals: set[tuple[str, str, str, str]] = set()  # words such as "Do A", found only as _capital_fits says
        numbers: set[tuple[str, str, bool]] = set()  # _numbers_beside, _numbers_at_dashes
        number_apart: set[str] = set()  # those with a _ before or after a number, that are found without it in any case as well
        as_called: set[str] = set()  # nicknames, and what you typed as yours: matched whole
        made_up: set[tuple[str, str]] = set()  # (a form that no name is stored with, its stand-in)

        def whose() -> tuple[list, ...]:
            return (*own_names.known(self.conn), own_names.of_others(self.conn), self.conn.execute(
                "SELECT person_id, username FROM handles WHERE username IS NOT NULL ORDER BY id").fetchall(), people_merge.other_names(self.conn))

        # Before the people and after them: whoever becomes you or stops being you meanwhile (#547) is yours or a person in one of the two
        earlier = whose()
        rows = [r for r in self.conn.execute("SELECT id, display_name, nicknames, forgotten_at FROM persons ORDER BY id").fetchall()
                if self._only is None or r[0] in self._only]
        tokens = self._person_tokens([pid for pid, *_ in rows])
        names, own_usernames, of_others, handles, merged = (list(dict.fromkeys(now + was)) for now, was in zip(whose(), earlier, strict=True))
        if self._only is not None:
            names, own_usernames = [], []

        def add(name: str, tok: str) -> None:
            """A display name in every form that is matched. "Unknown 12345" is the importer's placeholder for someone with
            no name: its parts ("Unknown", the bare id) are no names, and the whole of it is matched only as it is written."""
            written, stored, name = composed(name).strip(), as_stored(name), as_stored(composed(name))
            if re.fullmatch(r"unknown(?:\s+\S+)?", written, re.IGNORECASE):
                if _HAS_ID.search(written):  # not "unknown caller", which is two words
                    entries.append((written, tok))
                return
            if re.fullmatch(r"unknown \S+", name.strip(), re.IGNORECASE):  # with a sign that the importer doesn't write
                entries.append((name.strip(), tok))
                return
            forms, surnames = _name_parts(name)
            # A part that is only words such as "in" and "a" is read with the signs it has, as "In-A" is in no "in a", and with
            # any others only where its capitals say that it is a name
            only_words = {f for f in forms if f != name.strip() and not _says_who(f)}
            # Its words count too when a _ (#651) or a dot is all that is between them
            spaced = _LOW_LINES.sub(" ", name)
            if spaced != name and re.fullmatch(r"unknown \S+", spaced.strip(), re.IGNORECASE):  # _like_nobody
                entries.append((name.strip(), tok))
                no_words.add(name.strip())
                return
            if (parted := _parted_at_dots(spaced)) != name:
                more, surnames_too = _name_parts(spaced)
                if parted != spaced:
                    at_dots = _parts_at_dots(parted)
                    more, surnames_too = more | at_dots[0], surnames_too | at_dots[1]
                if (alone := re.sub(r"^\d+ | \d+$", "", spaced.strip())) != spaced.strip() and alone in more and _says_who(alone):
                    number_apart.add(name.strip())
                surnames |= surnames_too
                as_one = {f for f in more - forms if not _says_who(f) and _BETWEEN_WORDS.search(f) and " " not in f}
                only_words |= as_one
                made = {f for f in more - forms if _says_who(f)} | as_one
                made_up.update((f.lower(), tok) for f in made)
                forms |= made
                stored = _LOW_LINES.sub(" ", stored)
                stored, name = stored if parted == spaced else _parted_at_dots(stored), parted
            no_words.update(only_words)
            by_capitals.update((words, tok, "known", "person") for f in only_words if any(ch.isalpha() for ch in f)
                               for words in _with_capitals(f))
            if self._only is not None:
                capitals = {s.upper() for s in surnames}
                surnames, forms = surnames | capitals, forms | capitals
            exact.update(surnames)
            numbers.update(_numbers_beside(name, surnames) | _numbers_at_dashes(name))
            if stored != name:  # "Lệ" has four characters with its accents apart: enough to be matched in any case
                longer = {composed(f) for f in _name_parts(stored)[0]} - forms
                # Two letters of Hangul or kana are too much of a piece of other words for that: only in a text like it.
                in_apart.extend((f, tok) for f in longer if UNSPACED.search(f))
                forms |= {f for f in longer if not UNSPACED.search(f)}
            given.extend((g, tok) for g in given_names(name) - forms)
            if joined := run_together(name):
                given.extend([(joined, tok)] if len(joined) == 2 else [])
                forms |= {joined} if len(joined) > 2 else set()
            names_too.update(forms)
            whole = {name.strip()} if not written.lower().startswith("unknown ") else set()
            entries.extend((f, tok) for f in forms if f and (f in whole or not f.lower().startswith("unknown ")))

        def add_username(username: str, tok: str) -> None:
            username = as_stored(composed(username)).lstrip("@")
            entries.extend([("@" + username, tok), (username, tok)])
            usernames.update(("@" + username, username))

        for pid, name, nicks, forgotten_at in rows:
            tok = tokens[pid]
            # "me" is an ordinary word (#548), and so are those of the placeholder that Forget leaves (#589)
            if not (pid == me and unnamed(name)) and not name_gone(name, forgotten_at):
                add(name or "", tok)
            nicknames = {as_stored(composed(n)) for n in nicks or [] if n and not n.lower().startswith("unknown ")} - {""}
            entries += [(n, tok) for n in nicknames]
            names_too.update(nicknames)
            as_called.update(nicknames)
        # Both names of someone who was merged are theirs, and so are the parts of both. After everyone's names of today, so that one
        # somebody else has stays theirs
        for pid, name in merged:
            if pid in tokens:
                add(name, tokens[pid])
        if self._only is not None:  # no other check reads a text that goes as written
            for pid, name, whole_only in names_of(self.conn, self._only):
                for form in _as_typed(name):
                    if whole_only:
                        entries.append((as_stored(form).lstrip("@"), tokens[pid]))
                    else:
                        add(form, tokens[pid])
        # Your names from Settings, Account (me.names): what people call you, initials too, become Self (#136).
        mine = [n for n in (as_stored(composed(n or "")).strip() for n in self.c.get("me.names") or []) if n and self._only is None]
        entries += [(n, SELF_TOKEN) for n in mine]
        names_too.update(mine)
        as_called.update(mine)
        # A contact whose chat you keep out has no person, and other people's messages can name them all the same (#583)
        contacts = {n for n, in self.conn.execute("SELECT display_name FROM persons WHERE NOT excluded")} if self._only is not None else ()
        for chat_id, title in unlinked_titles(self.conn) if self._titles else ():
            if title in contacts:
                continue  # the same name as a contact's whom you don't keep out
            add(title, self.token_for("person", f"{CHAT_TITLE}{chat_id}", "known"))
        for pid, username in handles:
            if username.strip("@ ") and pid in tokens:
                add_username(username, tokens[pid])
        # The names your accounts have, and their parts, as those you typed (#548). After the contacts', so that one you share stays theirs.
        for pid, kind, value in of_others:  # an export's account that is someone else's here (#550)
            if pid in tokens:
                (add if kind == "name" else add_username)(value, tokens[pid])
        # Not one such as "My Other Phone", which is matched whole only, as a nickname is
        typed = [n for n in self.c.get("me.names") or [] if self._only is None and not all(w in STOPWORDS or ordinary_phrase(w) for w in (n or "").lower().split())]
        for name in names:
            add(name, SELF_TOKEN)
        before = len(entries)
        for name in typed:
            add(name, SELF_TOKEN)
        # A part of what you typed can be a word such as "Dad", so it is found only with a capital, unless it is a name of yours anyway
        as_one = {_squeezed(n) for n in mine}
        self._need_capital = {e for e in entries[before:] if _squeezed(e[0]) not in as_one} - set(entries[:before])
        for username in own_usernames:
            add_username(username, SELF_TOKEN)
        self._read_gone()  # after the people: whoever is forgotten in between is found by one or the other
        # Saved finds from earlier Presidio and LLM sweeps.
        # A find refused now (a stopword, the app's own wording) stays in pseudonyms but is never matched again, so
        # rows saved before #51 stop replacing ordinary words without a migration that would need the key. A find
        # retired on the Requests page (#132) isn't matched either.
        saved: list[tuple[str, str, str, str]] = []
        no_spaces: set[str] = set()  # those of everyday words that were written with another sign than a - or a _
        with_spaces: set[str] = set()
        self._as_saved, self._parted, self._no_dots, self._numbered = set(), set(), set(), set()
        unreadable = 0

        def add_find(value: str, tok: str, kind: str) -> None:
            """A find is refused, or not, as it was written when it was found, and that is found again. It is found with other
            signs too, unless it would be refused with the usual ones, as "Grace" with a mark after it that doesn't show. One of
            everyday words, such as "I" and "Will" with a long dash between them, is found with a space only by its capitals."""
            if refused_find(value, self.loc):
                return
            read = as_stored(value)
            if _LIKE_NUMBERED.fullmatch(read):
                self._numbered |= {value, read}
            if read != value:
                self._as_saved.add(value)
                saved.append((value, tok, "saved", kind))
            if refused_find(read.replace("\n", " "), self.loc):
                return
            if HIDDEN in read and refused_find(read.replace(HIDDEN, ""), self.loc):
                self._parted.add(read)
            saved.append((read, tok, "saved", kind))
            if _reads_as_text(read):
                self._no_dots.add(read)
                words = [w for w in _SIGNS_AND_DOTS.split(read) if w]
                if len(words) > 1 and all(w[0].isupper() for w in words) and STOPWORDS.isdisjoint(words_of(read)):
                    by_capitals.add((" ".join(words), tok, "saved", kind))  # "Rose.Hill" can be a name
            if _UNUSUAL.search(value.strip(_BLANK)) and _everyday(read) and not re.search(_DOT, read):
                no_spaces.add(read)
                by_capitals.update((words, tok, "saved", kind) for words in _with_capitals(read) | {_BETWEEN_WORDS.sub(" ", read)})
            else:
                with_spaces.add(read)

        for kind, enc, tok in self.conn.execute(
                "SELECT kind, real_value_enc, token FROM pseudonyms WHERE source IN ('presidio', 'llm_sweep', "
                "'name_model') AND retired_at IS NULL ORDER BY id") if self._finds else ():
            try:
                value = composed(self.keys.dec(enc))
            except Exception:  # pseudonym.key was replaced: counted, and nothing with it leaves the server (#251)
                unreadable += 1
                continue
            add_find(value, tok, kind)
        for (kind, _h), (value, tok, source) in self._unsaved.items():
            if source in ("presidio", "llm_sweep", "name_model"):
                add_find(value, tok, kind)
        self.unreadable_finds = unreadable
        if unreadable:
            log.warning("%d saved finds can't be decrypted with this pseudonym.key, so they can't be replaced",
                        unreadable)
        known = {e[0].lower() for e in entries + saved}
        # The names in which a _ or a - is no space (name_finder): usernames and finds such as "pick-up", unless one is
        # also a name or a find that is none of that
        ordinary = {v for v, *_x in saved
                    if not re.search(_DOT, v) and all(w in STOPWORDS or ordinary_phrase(w) for w in words_of(v))}
        self._no_dots -= names_too
        self._numbered -= names_too | usernames
        self._joined = {v for v in no_spaces - with_spaces - names_too
                        if any(re.search("[ \n]", run) is None for run in _BETWEEN_WORDS.findall(v))}
        self._as_one = (usernames | ordinary - self._joined) - names_too - {v for v, *_x in saved if v not in ordinary} | no_words
        self._number_apart = {n for n in number_apart if n.lower() not in {w.lower() for w in usernames | as_called}}
        entries += [(w, "[NAME]") for w in exact if w.lower() not in known]
        entries = [(f, tok, "known", "person") for f, tok in entries] + saved
        entries.sort(key=lambda e: -len(e[0]))
        out = []
        for surface, tok, src, kind in entries:
            out.append((self._finder(surface, tok), tok, src, kind))
        out += [(given_name_finder(g), tok, "known", "person") for g, tok in given]
        self._by_capitals, self._by_numbers = sorted(by_capitals), sorted(numbers)
        out += self._capital_finders()
        self._surfaces = entries + [(f, tok, "known", "person") for f, tok in in_apart]
        self._names_apart = None
        self._written = {(f.lower(), tok) for f, tok, *_x in entries} - made_up
        like = {form for f, *_x in entries if f not in self._as_saved and (form := _like_a_stand_in(f.lstrip("@")))}
        self._like_stand_ins = like and like - {t for t, in self.conn.execute(
            "SELECT lower(token) FROM pseudonyms WHERE lower(token) = ANY(%s)", (list(like),))}
        self._saved = {(kind, value.lower()): tok for value, tok, _src, kind in saved}
        self._names = out
        return out

    def _finder(self, surface: str, tok: str, form: Callable[[str], str] = str) -> NameFinder:
        """name_finder for one of the known names, in form (apart). An everyday surname is found only as written."""
        finder = name_finder(form(surface), any_case=tok != "[NAME]", spaces=surface not in self._as_one,
                             as_written=surface in self._as_saved, parted=surface in self._parted, dots=surface not in self._no_dots)
        if (surface, tok) in self._need_capital:
            return replace(finder, fits=_starts_with_capital)
        if surface in self._numbered:
            return replace(finder, fits=lambda text, _s, e: not _DIGIT.match(text, e))
        if surface in self._joined:
            fits = finder.fits
            return replace(finder, fits=lambda text, s, e: _is_joined(text, s, e) and (fits is None or fits(text, s, e)))
        if surface in self._number_apart and finder.fits is None:
            return replace(finder, fits=_number_fits)
        return finder

    def _capital_finders(self) -> list[tuple[NameFinder, str, str, str]]:
        """What finds the parts of a name that are only words such as "do" and "a", by their capitals; and a surname in any case
        where it has a longer number beside it than in the name."""
        return [(replace(name_finder(words, any_case=False), fits=_capital_fits), tok, src, kind)
                for words, tok, src, kind in self._by_capitals] + [
            (replace(name_finder(w), fits=functools.partial(_longer_number_fits, number=number, after=after)), "[NAME]", "known", "person")
            for w, number, after in self._by_numbers]

    def _a_name(self, stand_in: re.Match) -> bool:
        """Whether this is one of the known names instead."""
        return stand_in.group(0).strip("[]").lower() in self._like_stand_ins

    def _stand_ins(self, text: str) -> list[re.Match]:
        """The stand-ins in text that the app put there."""
        self._known_names()
        return [m for m in TOKEN_RE.finditer(text) if not self._a_name(m)]

    def _known_names_apart(self) -> list[tuple[NameFinder, str, str, str]]:
        """_known_names for a text with its accents apart (ApartView), made when the first one comes."""
        self._known_names()  # the surfaces
        if self._names_apart is None:
            self._names_apart = [(self._finder(w, tok, apart), tok, src, kind) for w, tok, src, kind in self._surfaces]
            self._names_apart += self._capital_finders()
        return self._names_apart

    def owner_as_self(self, written):
        """What a model wrote, at any depth, with Self for you where it says Me: your own model is shown that word as your
        name while you have none, and no other pass takes it for one (#548). Not in someone's words that it quotes, nor in a
        longer known name."""
        if isinstance(written, dict):
            return {k: v if k == "quote" else self.owner_as_self(v) for k, v in written.items()}
        if isinstance(written, list):
            return [self.owner_as_self(v) for v in written]
        if not isinstance(written, str) or not _CALLED_ME.search(text := composed(written)):
            return written
        names = Places(x for x in self._known_spans(text) if x[1] - x[0] > len(NO_NAME))
        return _CALLED_ME.sub(lambda m: m.group(0) if names.around(*m.span()) else SELF_TOKEN, text)

    # ---------- pass 2: Presidio ----------
    def _presidio_engine(self):
        if not self.c.get("anonymiser.presidio", True):
            return None
        engine = shared_presidio()
        if engine is None:
            self.presidio_down = NOT_STARTED
        return engine

    def _presidio_finds(self, text: str) -> list:
        """Presidio's finds. When it fails, the reason is kept: pseudonymise() then refuses a payload that would leave
        the server, and anything local goes on without it."""
        engine = self._presidio_engine()
        try:
            finds = presidio_finds(engine, text, PRESIDIO_ENTITIES)
        except PresidioFailed as e:
            self.presidio_down = f"it failed ({e})"
            return []
        self._presidio_read = self._presidio_read or (engine is not None and bool(text.strip()))
        return finds

    def _check_presidio(self) -> None:
        """For a payload that would leave: an error when Presidio didn't read all of it. When it failed here but reads a
        made-up text, only this payload is at fault: that is no reason to hold back every other text, so the gate isn't
        told."""
        from . import gate

        if self.presidio_down:
            if not presidio_works():
                gate.note_presidio(self.conn, self.c, self.presidio_down)
            elif self.presidio_down != NOT_STARTED:  # else it has started since, and can read this one next time
                raise PresidioFailed(f"the name finder (Presidio) can't read this text: {self.presidio_down}")
            raise PresidioUnavailable(f"the name finder (Presidio) isn't working: {self.presidio_down}")
        # One text read isn't enough to say that it works again: the Chinese model alone can be down.
        if self._presidio_read and gate.presidio_noted(self.conn) and presidio_works():
            gate.note_presidio(self.conn, self.c, None)

    def stop_without_presidio(self) -> None:
        """For a measurement, after each message: stop when Presidio doesn't work, as the counts would say that the
        checks missed what one of them never read (#454). A message that it can't read counts without it, which can
        only make the share caught too low."""
        if self.presidio_down and not presidio_works():
            raise PresidioUnavailable(f"the name finder (Presidio) isn't working: {self.presidio_down}")
        self.presidio_down = None

    # ---------- the name-detection model (#67) ----------
    def _ask_name_model(self, texts: list[str]) -> None:
        """The name model's spans for texts not asked about yet, in one request. When it doesn't answer, the reason
        is kept: pseudonymise() then refuses a payload that would leave the server, and anything local goes on
        without it."""
        todo = list(dict.fromkeys(t for t in texts if t.strip() and t not in self._found))
        if self.name_detector is None or not todo or self.name_model_down:
            return
        if len(self._found) > 1000:  # a long run of clean_text calls, as in anonymiser-eval
            self._found.clear()
        try:
            for t, spans in zip(todo, self.name_detector.find(todo)):
                self._found[t] = spans
        except Exception as e:
            self.name_model_down = (str(e) if isinstance(e, name_model.NameModelUnavailable)
                                    else f"the name model failed ({type(e).__name__})")
            log.warning("a text was read without the name model: %s", self.name_model_down)

    def _name_model_spans(self, text: str) -> list[tuple[int, int, float]]:
        self._ask_name_model([text])
        return self._found.get(text, [])

    def new_request(self) -> None:
        """Forget which capitalised words earlier payloads had replaced: what follows has nothing to do with them, and
        would otherwise come out differently after another payload than on its own."""
        self._capitalised.clear()

    # ---------- core ----------
    def _known_matches(self, text: str, accents_apart: bool = False):
        """(match, stand-in, source, kind) wherever a name that the app knows is in text, which is composed or, with
        accents_apart, an ApartView's."""
        # A stand-in is no part of the word beside it, also not one that ends with a letter: "Self@zorb"
        names = self._known_names_apart() if accents_apart else self._known_names()
        text = TOKEN_RE.sub(lambda m: m.group(0) if self._a_name(m) else "\0" * len(m.group(0)), text)
        read = readings(text)
        for finder, tok, src, kind in self._may_be_in(text, names, accents_apart):
            for m in finder.find(read):
                yield m, tok, src, kind

    def _may_be_in(self, _text: str, names: list[tuple[NameFinder, str, str, str]], _accents_apart: bool):
        return names

    def _known_spans(self, text: str, view: ApartView | None = None, gone: bool = True) -> list[tuple[int, int, str, str, str]]:
        """The part of _spans that needs no detection: contacts' names, those of people you forgot and saved finds. view: text's,
        when its accents were apart. gone: False for text in which a missing word would say who was forgotten."""
        spans = self._known_in(text) + (view.composed_spans(self._known_in(view.text, True)) if view else [])
        if not gone or not (them := self._gone_in(text) + (view.composed_spans(self._gone_in(view.text, True)) if view else [])):
            return spans
        # After a contact with the same name, who keeps their stand-in, and before a saved find: one that has such a name in it
        # goes with it, whole
        return [x for x in spans if x[4] != "saved"] + them + [
            (*x[:2], "name", "[NAME]", GONE) if any(x[0] < e and x[1] > s for s, e, *_ in them) else x for x in spans if x[4] == "saved"]

    def _gone_in(self, text: str, accents_apart: bool = False) -> list[tuple[int, int, str, str, str]]:
        """The names of people you forgot."""
        self._known_names()
        if not self.gone:
            return []
        free = _free_in(text, [*self._stand_ins(text), *LINE_HEADER_RE.finditer(text)])
        guarded = Places(m.span() for r in (self.loc.place_re, APP_RE) for m in r.finditer(text))
        return [(s, e, "name", "[NAME]", GONE) for s, e in self.gone.spans(text) if free(s, e) and not guarded.around(s, e)]

    def _known_in(self, text: str, accents_apart: bool = False) -> list[tuple[int, int, str, str, str]]:
        free = _free_in(text, [*self._stand_ins(text), *LINE_HEADER_RE.finditer(text)])
        guarded = Places(m.span() for r in (self.loc.place_re, APP_RE) for m in r.finditer(text))
        spans = [(m.start(), m.end(), kind, tok, src) for m, tok, src, kind in self._known_matches(text, accents_apart)
                 if free(*m.span())
                 and not (src == "saved" and guarded.around(*m.span()))]
        # _apply takes the first of spans in the same place: a known name before a saved find, and of two people whose names
        # differ only in the signs between their words, the one whose name is written so (#652)
        spans.sort(key=lambda x: (x[4] == "saved", (signs_read(composed(text[x[0]:x[1]])).lower(), x[3]) not in self._written))
        return [(s, e, *rest) for start, end, *rest in spans for s, e in _on_each_line(text, start, end)]

    def with_known_names(self, text: str) -> str:
        """text, composed, with the names that are known now replaced, and what is the same for everyone. The same text and names
        always give the same."""
        read = composed(text)
        view = ApartView(read) if has_loose_accents(text) else None
        spans = self._known_spans(read, view) + self._fixed_spans(read) + (view.composed_spans(self._fixed_spans(view.text)) if view else [])
        return self._apply(read, spans)[0]

    def names_digest(self) -> str:
        """A keyed digest of all that decides what with_known_names() makes of a text: the names, their stand-ins and how each is
        found, the settings, and the release, whose rules these are."""
        names = self._known_names()
        found = [[(f.letters, *rest) for f, *rest in names], self._surfaces, self._by_capitals, self._by_numbers, self._written,
                 self._need_capital, self._as_one, self._as_saved, self._no_dots, self._joined, self._numbered, self._number_apart,
                 self._parted, self._like_stand_ins, [h.hex() for h in self.gone.hashes] if self.gone else []]
        read = json.dumps([[sorted(map(json.dumps, x)) for x in found], self.unreadable_finds, self.loc.regions,
                           self.c.get("anonymiser.dates"), __version__])
        return hmac.new(self.keys.hmac_key, b"names|" + read.encode(), hashlib.sha256).hexdigest()

    def _fixed_spans(self, text: str) -> list[tuple[int, int, str, str, str]]:
        """The part of _spans that is the same for everyone: the towns and the patterns."""
        stand_ins, headers = list(TOKEN_RE.finditer(text)), list(LINE_HEADER_RE.finditer(text))
        free = _free_in(text, stand_ins + headers)
        spans = []
        # A town of a region that is switched on becomes a stable place stand-in, one per town however it is written
        # (#130, #204). Countries stay as written.
        plainly = _plainly(text)
        for s, e, town in self._towns(text, plainly):
            if free(s, e):
                spans.append((s, e, "place", self.token_for("place", town, "town"), "town"))
        for kind, pat in self.loc.patterns:
            if kind == "DATE" and self.c.get("anonymiser.dates") != "relative":
                continue
            found = []
            for read, where in [(text, range(len(text)))] + ([plainly] if plainly else []):
                if any(sign in read for sign in _HAS.get(kind, ("",))):
                    found += [(where[m.start()], where[m.end() - 1] + 1) for m in pat.finditer(read)]
            for s, e in dict.fromkeys(found):
                around = [] if free(s, e) else _around_stand_ins(text, s, e, stand_ins, headers)
                if around or free(s, e):
                    spans += [*around, (s, e, kind.lower(), f"[{kind}]", "regex")]
        return spans

    def _towns(self, text: str, plainly: tuple[str, list[int]] | None) -> list[tuple[int, int, str]]:
        """(start, end, town) for each town in text that becomes a place stand-in. plainly: what _plainly() has for text."""
        if not self.loc.town_re:
            return []
        same = range(len(text))
        readings_of = [(read, same) for read in dict.fromkeys((text, signs_read(text)))] + ([plainly] if plainly else [])
        return list(dict.fromkeys(
            (where[m.start()], where[m.end() - 1] + 1, " ".join(w for w in _SIGN_RUN.split(m.group(0).lower()) if w))
            for read, where in readings_of for m in self.loc.town_re.finditer(read)))

    def _in_parts(self, text: str, s: int, e: int, source: str, stand_ins: list[re.Match], headers: list[re.Match],
                  guarded: Places, view: ApartView | None) -> list[tuple] | None:
        """The spans for text[s:e], a find that takes in some of the text's structure (_around_structure), which is refused whole:
        the words on each side that aren't refused themselves. They aren't saved, as whose name each of them is can't be said
        (#651). None for any other find."""
        if spans := _beside_letters(text, s, e, source, stand_ins, headers):
            return spans
        parts = _around_structure(text, s, e, [m.span() for m in _those_over(stand_ins, s, e) + _those_over(headers, s, e)])
        return None if parts is None else [
            (start, stop, "name", "[NAME]", source) for b, end in parts
            if not _PLACEHOLDER.fullmatch(text, b, end) and not refused_find(text[b:end], self.loc)
            and not guarded.around(b, end) and not _mid_word(text, b, end, view)
            for start, stop in _left_over(text, b, end) if not guarded.around(start, stop)]  # the "and" of "and May" stays, and says that "May" is a name

    def _spans(self, text: str, view: ApartView | None = None, gone: bool = True) -> list[tuple[int, int, str, str, str]]:
        """(start, end, kind, replacement, source) for every detection, overlaps not yet resolved. view: text's, when its
        accents were apart. gone: as for _known_spans."""
        spans = self._known_spans(text, view, gone) + self._fixed_spans(text)

        def someone_gone(s: int, e: int) -> bool:
            """Whether a find is the name of someone you forgot. Saved, it would bring the name back, and its hash finds it."""
            return gone and any(map(self._was_forgotten, {text[s:e], _shown(text[s:e])}))

        if view:
            spans += view.composed_spans(self._fixed_spans(view.text))
        # Stand-ins already in place, and the app's own line headers ("[Day 3 Sun 18:00]"): nothing replaces them.
        stand_ins, headers = list(TOKEN_RE.finditer(text)), list(LINE_HEADER_RE.finditer(text))
        free = _free_in(text, stand_ins + headers)
        # No saved, Presidio or sweep find counts wholly inside a town or country name (the last word of a two-word
        # town) or the app's own wording; one that reaches beyond it (a park named after the town) still counts (#51).
        # Contacts' names, usernames and nicknames are matched everywhere, inside a town name too: over-matching is the
        # safe side.
        guarded = Places([*(m.span() for r in (self.loc.place_re, APP_RE) for m in r.finditer(text)),
                          *self._towns(text, _plainly(text))])  # it gets its stand-in as a town

        # Both read a text with signs that don't show in its words without those too. What they find only so is saved as they read it
        shown = _as_shown(text)

        def with_hidden(finds) -> list[tuple]:
            return [(s, e, *rest) for s, e, *rest in _in_written(finds, shown[1]) if _HIDDEN_BETWEEN.search(text[s:e])
                    and not refused_find(_shown(text[s:e]), self.loc)]

        def saved_as(s: int, e: int, kind: str, source: str, only_shown: bool) -> tuple:
            return s, e, kind, self.token_for(kind, _shown(text[s:e]) if only_shown else text[s:e], source), source

        found = [(r.start, r.end, r.entity_type) for r in self._presidio_finds(text)]
        as_written = {x[:2] for x in found}
        if shown:
            found += with_hidden((r.start, r.end, r.entity_type) for r in self._presidio_finds(shown[0]) if r.entity_type in _NAMED)
        for s, e, entity in found:
            named, only_shown = entity in _NAMED, (s, e) not in as_written
            s, e = _in_brackets(text, s, e) if named else (s, e)
            surface = text[s:e]
            if not free(s, e) and not named:
                if not (around := _around_stand_ins(text, s, e, stand_ins, headers)):
                    continue
                spans += around
            if named and _one_syllable(surface, view):
                spans.append((s, e, "person", "[NAME]", "presidio"))
                continue
            if named and (parts := self._in_parts(text, s, e, "presidio", stand_ins, headers, guarded, view)) is not None:
                spans += parts
                continue
            if named and (TOKEN_RE.fullmatch(surface) or refused_find(surface, self.loc) or guarded.around(s, e)
                          or _mid_word(text, s, e, view)):
                continue  # checked before token_for, so a refused find is never saved
            if named and someone_gone(s, e):
                spans.append((s, e, "name", "[NAME]", "presidio"))
                continue
            if entity == "PERSON":
                spans.append(saved_as(s, e, "person", "presidio", only_shown))
            elif entity == "LOCATION":
                spans.append(saved_as(s, e, "place", "presidio", only_shown))
            elif entity == "ORGANIZATION":
                spans.append(saved_as(s, e, "org", "presidio", only_shown))
            elif entity == "EMAIL_ADDRESS":
                spans.append((s, e, "email", "[EMAIL]", "presidio"))
            elif entity == "PHONE_NUMBER":
                spans.append((s, e, "phone", "[PHONE]", "presidio"))
            elif entity == "URL":
                spans.append((s, e, "url", "[URL]", "presidio"))
        # Every name the model finds is replaced and saved like a Presidio find, written in lower case too; the same
        # words are refused (a stopword, a common English word, a town, the app's own wording).
        found = self._name_model_spans(text)
        as_written = {x[:2] for x in found}
        for s, e, _score in [*found, *(with_hidden(self._name_model_spans(shown[0])) if shown else ())]:
            only_shown = (s, e) not in as_written
            s, e = _in_brackets(text, s, e)
            surface = text[s:e]
            if _one_syllable(surface, view):
                spans.append((s, e, "person", "[NAME]", "name_model"))
                continue
            if _named_like_a_word(text, s, e):
                if free(s, e) and not guarded.around(s, e) and not _mid_word(text, s, e, view):
                    spans.append((s, e, "name", "[NAME]", "name_model"))
                continue
            if (parts := self._in_parts(text, s, e, "name_model", stand_ins, headers, guarded, view)) is not None:
                spans += parts
                continue
            if (TOKEN_RE.fullmatch(surface) or refused_find(surface, self.loc) or guarded.around(s, e)
                    or _mid_word(text, s, e, view)):
                continue
            if someone_gone(s, e):
                spans.append((s, e, "name", "[NAME]", "name_model"))
                continue
            spans.append(saved_as(s, e, "person", "name_model", only_shown))
        return spans

    @staticmethod
    def _apply(text: str, spans, rest=None) -> tuple[str, list[Replacement]]:
        """text with every span replaced. Earlier passes win; then longer spans. Of a span that overlaps those, the words
        that they don't cover are replaced as well (#455): beside a person, or someone you forgot, by rest(words) or [NAME], and otherwise by the
        span's own stand-in. Nobody can say here whose the rest of another person's name is, and the stand-in of a place is
        for its whole name: "Quellmark Street" beside a known Quellmark was put back as "Quellmark Quellmark Street" (#511)."""
        order = {"known": 0, GONE: 0, "saved": 0, "regex": 1, "town": 2, "presidio": 2, "name_model": 2, "llm_sweep": 3}

        def rank(s) -> int:
            """An everyday surname on its own says less than a full name that was found, and a part of a find least."""
            if _a_part(s):
                return 4
            return 2 if s[3] == "[NAME]" and s[4] == "known" else order.get(s[4], 9)

        chosen, overlapping = [], []  # chosen: in the order of the text, none over another
        starts, ends = [], []         # where each of chosen starts and ends

        def choose(s) -> None:
            at = bisect_left(starts, s[0])
            chosen.insert(at, s)
            starts.insert(at, s[0])
            ends.insert(at, s[1])

        def under(s) -> list[tuple]:
            return chosen[bisect_right(ends, s[0]):bisect_left(starts, s[1])]

        for s in sorted(spans, key=lambda s: (rank(s), -(s[1] - s[0]), s[0])):
            if under(s):
                overlapping.append(s)
            else:
                choose(s)
        for s in overlapping:
            covered = under(s)
            whole = s[2] == "person" or s[4] != "town" and _STAND_IN.match(s[3])  # a town's is the same however it is written
            beside = any(c[2] == "person" or c[4] == GONE for c in covered)
            edges = [s[0], *(x for c in covered for x in c[:2]), s[1]]
            for start, end in zip(edges[::2], edges[1::2]):
                for b, e in _left_over(text, start, end):
                    if whole and beside:
                        choose((b, e, "name", "[NAME]", s[4]))
                    else:
                        choose((b, e, *s[2:]))
        chosen = sorted((s, e, kind, rest(text[s:e], src) if rest and kind == "name" else rep, src) for s, e, kind, rep, src in chosen)
        out, pos, reps = [], 0, []
        begin = {s[0] for s in chosen}
        for s, e, kind, rep, src in chosen:
            # Chinese has no spaces, and two stand-ins written as one word would be none. Nor would one right beside a
            # letter or a digit, as in "3pm" after a name in Chinese characters (#489).
            word = bool(_STAND_IN.match(rep))
            apart = s and (s == pos or _STAND_IN_BEFORE.search(text, max(pos, s - 20), s)
                           or (word and _IN_WORD.match(text, s - 1)))
            after = e not in begin and (_STAND_IN.match(text, e) or (word and _IN_WORD.match(text, e)))
            out += [text[pos:s], " " if apart else "", rep, " " if after else ""]
            if rep != text[s:e]:
                reps.append(Replacement(kind, rep, "caps" if src == GONE else src))
            pos = e
        out.append(text[pos:])
        return "".join(out), reps

    def clean_text(self, text: str, sweep: bool, caps: bool = False) -> tuple[str, list[Replacement]]:
        _before, cleaned, reps = self.clean_steps(text, sweep, caps)
        return cleaned, reps

    def clean_steps(self, text: str, sweep: bool, caps: bool = False) -> tuple[str, str, list[Replacement]]:
        """(text after every check but the capitalised words, text after that one too, the replacements)."""
        return self._clean_all([text], sweep, caps, set())[text]

    def _clean_all(self, texts: list[str], sweep: bool, caps: bool, seen: set[str],
                   own: dict[str, frozenset[str]] | None = None, numbered: dict[str, str] | None = None,
                   as_written: frozenset[str] = frozenset()) -> dict[str, tuple[str, str, list[Replacement]]]:
        """clean_steps for each text, which is read as composed() has it and comes out so. The extra check reads short ones together, several to a
        request, as an answer to a connected app can hold a hundred of them; what any check finds in one is replaced in all. seen: the
        capitalised words replaced so far that aren't ordinary words in lower case either, which are then replaced
        however they are written, as a topic is all in lower case; the ones found here are added. own: for a text of the
        app's own, the capitalised words in it that are the app's (caps_spans); its lower-case words all stay. numbered:
        filled with {[NAME_1]: word}, so that each word can be told apart and put back; without it each is [NAME].
        as_written: texts that whoever gets them wrote. Neither those nor the app's own are looked through for the names of
        people you forgot: a word missing there would say which one it was."""
        tokens = {word.lower(): token for token, word in (numbered or {}).items()}
        # One that somebody typed stands for no word, so put_back() must not find one for it (#651)
        typed = {m.group(0).upper() for text in texts for m in _NUMBERED_NAME.finditer(text)} if numbered is not None else set()
        numbers = (n for i in itertools.count(len(tokens) + 1) if (n := f"[NAME_{i}]") not in typed)

        def number(word: str) -> str:
            if word.lower() not in tokens:
                tokens[word.lower()] = next(numbers)
                numbered[tokens[word.lower()]] = word
            return tokens[word.lower()]

        def gone(text: str) -> bool:
            return text not in (own or {}) and text not in as_written

        apps_own = {w.lower() for words in (own or {}).values() for w in words}

        def note(word: str) -> None:
            if len(word) > 2 and word not in COMMON_WORDS and word not in CAPS_NAME_WORDS \
                    and word not in ORDINARY_ENGLISH and not refused_find(word, self.loc) and word not in CAPS_ALLOW \
                    and word not in CAPS_WORDS_KEPT and not CHAT_WORD_RE.fullmatch(word) and word not in apps_own:
                seen.add(word)

        def capitalised(text: str, form: str, view: ApartView | None = None, after_digits: bool = False) -> list[tuple]:
            """caps_spans of form, which is what text has become, without those over a stand-in that only view shows.
            after_digits: also a word that starts right after a digit."""
            kept = view.composed_spans([m.span() for m in TOKEN_RE.finditer(view.text)]) if view else []
            if after_digits:
                kept += [m.span() for r in (TOKEN_RE, LINE_HEADER_RE) for m in r.finditer(form)]
                form = re.sub(r"\d", " ", form)
            return not_in(caps_spans(form, self.loc, (own or {}).get(text, frozenset())), kept)

        def not_in(spans: list[tuple], others: list[tuple]) -> list[tuple]:
            places = Places(others)
            return [x for x in spans if not places.over(*x[:2])]

        def first_word(found: str) -> str:
            return _shown(re.split("['’]", found)[0]).lower()

        def note_starts(text: str, spans: list[tuple]) -> None:
            """note for each of spans, but for an everyday word whose capital only says that a sentence starts."""
            starts = SentenceStarts(text)
            for s, e, *_ in spans:
                if not ((word := first_word(text[s:e])) in EVERYDAY_NAMES and starts.at(s)):
                    note(word)

        def rest(words: str, source: str = "") -> str:
            """What stands for the words that a find has beside another one. They were found, so they are replaced here
            whatever they are; elsewhere only those that a capitalised word would be replaced for."""
            for word in re.findall(f"{_LETTER}+|[{_UNSPACED}]+", words.lower()) if source != GONE else ():
                note(word)
            return "[NAME]" if numbered is None else number(words)

        def view(text: str, cleaned: str) -> ApartView | None:
            """Of what text has become, when its accents were apart."""
            return ApartView(cleaned) if has_loose_accents(text) else None

        def put(text: str, form: str, spans: list[tuple], beside=rest) -> tuple[str, list[Replacement]]:
            """form, which is what text has become, with its spans replaced. What was written onto one of them stands alone
            then, and is read again: a short known name on a number, or a number on a name (#567). beside: rest, or None where
            the words are only capitalised, as rest has them replaced in lower case too."""
            if beside:
                spans = spans + _rest_of_words(form, spans, self.loc)
            cleaned, reps = self._apply(form, spans, beside)
            if any(_ONTO.search(form[max(x[0] - 1, 0):x[0]] + form[x[1]:x[1] + 1]) for x in spans):
                spans = self._known_spans(cleaned, view(text, cleaned), gone(text)) + self._fixed_spans(cleaned)
                cleaned, more = self._apply(cleaned, spans, rest)
                reps += more
            return cleaned, reps

        def replaced(text: str, read: str, seen_apart: ApartView | None, spans: list[tuple]) -> tuple[str, list[Replacement]]:
            """read, which is text composed, with its spans replaced."""
            if caps:
                # The rest of a word goes when a name was found only in a part of it, also after a number, which can be
                # replaced itself.
                words = capitalised(text, read, seen_apart, after_digits=True)
                if seen_apart:
                    words += seen_apart.composed_spans(capitalised(text, seen_apart.text, after_digits=True))
                places = Places(spans)
                spans = spans + [
                    (s, e, "person", "[NAME]" if numbered is None else number(read[s:e]), "caps") for s, e, *_ in words
                    if not _HIDDEN_BETWEEN.search(read, s, e) and places.part_of(s, e)]
            return put(text, read, spans)

        def like_words(read: str, spans: list[tuple]) -> list[tuple]:
            """Of spans, the finds of the name model that are one of NAMED_LIKE_WORDS and nothing else."""
            return [x for x in spans if x[3:] == ("[NAME]", "name_model") and _named_like_a_word(read, *x[:2])]

        out, originals, unread = {}, {}, {}
        self.swept = sweep and self.llm is not None and self._reader_here()
        for text in dict.fromkeys(texts):
            read = composed(text)
            seen_apart = view(text, read)
            spans = self._spans(read, seen_apart, gone(text))
            if caps:
                # Known names, which go first, take capitalised words from the check for those. Its other effect stays: a word
                # replaced with its capital goes in lower case too, wherever no known name is found in that.
                note_starts(read, capitalised(text, read, seen_apart))
                if seen_apart:
                    note_starts(seen_apart.text, capitalised(text, seen_apart.text))
            originals[text] = read, seen_apart, spans
            out[text] = replaced(text, read, seen_apart, spans)
            if self.swept and (words := like_words(read, spans)):
                # With [NAME] in its place the extra check couldn't see that "grace quorlen" is one name, and the rest would stay
                unread[text] = replaced(text, read, seen_apart, [x for x in spans if x not in words])[0]
        if self._leaves:
            self._check_presidio()  # before the extra check, which can take minutes
        # A name that was found around a shorter one that is known, "Zorbina Vexley" for one: the known one went first
        around = any(x[4] in ("presidio", "name_model") and x[3] != "[NAME]" and places.another_over(*x[:2])
                     and not by_name.around(*x[:2])
                     for spans, places, by_name in ((spans, Places(spans), Places(x for x in spans if x[4] in ("known", "saved")))
                                                    for _read, _view, spans in originals.values()) for x in spans)
        parts = any(_a_part(x) for _read, _view, spans in originals.values() for x in spans)
        hidden = any(map(_as_shown, (read for read, *_x in originals.values())))  # one of them can have a name with and without it
        new = around or (parts or hidden or len(out) > 1) and any(
            r.source in ("presidio", "name_model") for _cleaned, reps in out.values() for r in reps)
        finds: list[dict] = []
        if self.swept:
            if self.before_the_wait:
                self.before_the_wait()
            self.sweep_down = None
            for piece in _together([form for text, (cleaned, _reps) in out.items() if (form := unread.get(text, cleaned)).strip()]):
                finds += self._sweep_finds(piece)
                if self.sweep_down:  # each piece could wait as long again, for a payload that is refused anyway
                    break
            joined = {}
            for text in unread if finds else ():  # both finds are joined in the text as it was written
                read, seen_apart, before = originals[text]
                if found := self._sweep_spans(read, finds, seen_apart):
                    places, words = Places(found), like_words(read, before)
                    joined[text] = [x for x in before if x not in words or not places.around(*x[:2])] + found
                    out[text] = replaced(text, read, seen_apart, joined[text])
            spans = {text: self._sweep_spans(cleaned, finds, view(text, cleaned)) for text, (cleaned, _reps) in out.items()}
            for text, (cleaned, reps) in out.items():
                cleaned, more = put(text, cleaned, spans[text])
                out[text] = (cleaned, reps + more)
            for text, (read, seen_apart, before) in originals.items() if finds else ():
                self._save_around_numbers(read, finds, before, seen_apart)
                originals[text] = read, seen_apart, joined.get(text, before)
            new = new or bool(finds)
        if new:  # as saved finds are matched: another text can have it in lower case, or be one where it was missed
            self._names = None
            redone = []
            for text, (read, seen_apart, before) in originals.items():
                # Where one reaches over something that was replaced already, it is matched in the text as it was written,
                # longest first: a shorter name in it, your own or a contact's, would leave the rest of it as it is. Where a
                # check found it there itself, the rest went already and the known person keeps their stand-in (#455)
                now = self._known_spans(read, seen_apart, gone(text))
                had = {x[:2] for x in before if not _a_part(x)}
                in_parts = {x[:2] for x in before if _a_part(x)} - had
                places = Places(before)
                if any(x[:2] in in_parts or x[:2] not in had and places.another_over(*x[:2]) for x in now):
                    out[text] = replaced(text, read, seen_apart, now + [x for x in before if x[4] not in ("known", GONE, "saved")])
                    redone.append(text)
            for text in redone if finds else ():
                cleaned, reps = out[text]
                cleaned, more = put(text, cleaned, self._sweep_spans(cleaned, finds, view(text, cleaned)))
                out[text] = cleaned, reps + more
            for text, (cleaned, reps) in out.items():
                cleaned, more = put(text, cleaned, self._known_spans(cleaned, view(text, cleaned), gone(text)))
                out[text] = (cleaned, reps + more)
        if not caps:
            return {text: (cleaned, cleaned, reps) for text, (cleaned, reps) in out.items()}
        # Each text in one or two forms: as it is now and, when its accents were apart, with them apart again
        forms = {text: [(composed(text), cleaned, None)] + ([(apart(text), v.text, v)] if (v := view(text, cleaned)) else [])
                 for text, (cleaned, _reps) in out.items()}
        found = {}
        for text, both in forms.items():
            for _raw, form, v in both:
                found[text, v is not None] = spans = capitalised(text, form, None if v else both[-1][2])
                note_starts(form, spans)
        again = {False: WordsAgain(seen), True: WordsAgain(map(apart, seen))} if seen else {}
        done = {}
        for text, (cleaned, reps) in out.items():
            extra: list[tuple] = []
            for raw, form, v in forms[text]:
                here = list(found[text, v is not None])
                if text not in (own or {}):  # "warmth" there is a key the answer must have
                    here += not_in(run_on_spans(raw, form, self.loc), here)
                    if again:
                        kept = [m.span() for r in (TOKEN_RE, LINE_HEADER_RE, self.loc.place_re, APP_RE) for m in r.finditer(form)]
                        found_again = again[v is not None].find(form)
                        if shown := _as_shown(form):
                            found_again += _in_written(again[v is not None].find(shown[0]), shown[1])
                        here += not_in([(s, e, "name", "[NAME]", "caps") for s, e in found_again], kept + here)
                extra += not_in(v.composed_spans(here), extra) if v else here
            if numbered is not None:  # the word alone, so that "Zorbina's" and "Zorbina" are one
                named = []
                if _as_shown(cleaned):  # a part of a word that goes whole has no number of its own
                    places = Places(extra)
                    extra = [x for x in extra if not places.another_around(*x[:2])]
                for s, _e, kind, _token, source in sorted(extra):
                    word = re.split("['’]", cleaned[s:_e])[0]
                    named.append((s, s + len(word), kind, number(word), source))
                extra = named
            capped, more = put(text, cleaned, extra, None) if extra else (cleaned, [])
            done[text] = (cleaned, capped, reps + more)
        return done

    def _reader_here(self) -> bool:
        """The extra check only runs while your own model is known to be on your network (#3, #464): it shows that model
        whatever the other passes missed."""
        from . import gate

        return gate.reader_on_network(self.c)

    def _sweep_finds(self, text: str) -> list[dict]:
        try:
            return _sweep_cached(self.llm, text)
        except SweepFailed as e:  # pseudonymise() refuses a payload that would leave the server without it (#251)
            self.sweep_down = str(e)
            return []

    def _save_around_numbers(self, text: str, finds: list[dict], spans: list[tuple], view: ApartView | None) -> None:
        """Save the finds of the extra check that are in text, as it was before any check, around a number that a pattern then
        replaced: _sweep_spans, which reads what came out, can't see those."""
        numbers = Places(x for x in spans if x[4] == "regex")
        if not numbers.spans:
            return
        others = Places([x for x in spans if x[4] != "regex"] + [m.span() for m in LINE_HEADER_RE.finditer(text)])
        read = signs_read(text)
        for item in finds:
            surface = composed(x.strip()) if isinstance(x := item.get("text"), str) else ""
            if not surface or refused_find(surface, self.loc) or not any(map(str.isalpha, surface)):
                continue
            for m in re.finditer(_written_with_signs(surface), read):
                s, e = m.span()
                if any(x != (s, e) for x in numbers.within(s, e)) and not _mid_word(text, s, e, view) \
                        and not others.over(s, e):
                    kind = item.get("kind", "other")
                    self.token_for(kind if kind in ("person", "place", "org", "handle") else "other", surface, "llm_sweep")
                    self._names = None
                    break

    def _sweep_spans(self, text: str, finds: list[dict], view: ApartView | None = None) -> list[tuple]:
        if not finds:
            return []
        spans = []
        stand_ins, headers = list(TOKEN_RE.finditer(text)), list(LINE_HEADER_RE.finditer(text))
        inside = Places(m.span() for r in (self.loc.place_re, APP_RE) for m in r.finditer(text))
        read = signs_read(text)
        spread = _IN_A_WORD.search(read) is not None
        for item in finds:
            surface = item.get("text")
            if not isinstance(surface, str):
                continue  # a malformed find is no find (#251)
            surface = composed(surface.strip())
            if not TOKEN_RE.search(surface):
                surface = surface[slice(*_in_brackets(surface, 0, len(surface)))]
            if not surface:
                continue
            kind = item.get("kind", "other")
            hits = []
            # Whichever stand-in is there: another one can have come in its place since the text was read
            for m in re.finditer(_any_stand_in(surface, spread), read):
                if (parts := self._in_parts(text, *m.span(), "llm_sweep", stand_ins, headers, inside, view)) is not None:
                    spans += parts
                elif not inside.around(*m.span()) and not _mid_word(text, m.start(), m.end(), view):
                    hits.append(m)
            if not (one := _one_syllable(surface, view)) and refused_find(surface, self.loc):
                continue
            if not hits:
                continue  # only ever seen inside a town name or the app's wording: not saved
            kind = kind if kind in ("person", "place", "org", "handle") else "other"
            tok = "[NAME]" if one else self.token_for(kind, surface, "llm_sweep")
            spans += [(m.start(), m.end(), kind, tok, "llm_sweep") for m in hits]
        self._names = None  # include the new finds in pass 1 next time
        return spans

    def pseudonymise(self, payload, purpose: str, sweep: bool | None = None,
                     keep: frozenset[str] = frozenset(), every_check: bool = False, caps: bool = False,
                     own: dict[str, frozenset[str]] | None = None, numbered: bool = False,
                     leaves: bool = False, transcripts: frozenset[str] = frozenset(), own_decision: str | None = None) -> CleanPayload:
        """Every string in payload with stand-ins, its accented letters each as one character (composed). keep: dict keys,
        at any depth, whose values are the app's own fixed
        text with no names in it (instructions, an answer schema) and pass through unchanged, so a find that is an
        everyday word can't alter them (#56). The caller checks those values hold no names.

        every_check: for text that the privacy gate lets out, such as conversations and what was written from them. It
        gets every check that the measurement behind the gate counts, whatever the settings say (gate.every_check, #453, #8):
        the extra check, and capitalised words that aren't known ordinary words become [NAME] (#60). When one of them
        can't run, nothing is made. own_decision: the way out (level.WAYS) that is on that privacy level (level.py, #595):
        the same, but without a check that is switched off in the settings. caps: the last of them alone, for showing you here what would go out. own: {dict key: capitalised words in its value that are the app's own}. numbered: each
        of those words gets a [NAME_1] of its own, which put_back() turns back in the answer.
        transcripts: dict keys whose values llm_jobs.transcript() made. Only there are line headers the app's own, which stay
        as they are; every other string is read whole (no_headers, #638).
        leaves: the caller knows that this may leave your network, as your own model wasn't known to be on it when it
        asked (#488, #464). It only ever adds: without it, a text for your own model ("local:") still counts as one that
        leaves when that can't be told by now.

        With the name model switched on (#67), every string is first read by it in one request. If it doesn't
        answer, before or while the payload is cleaned, a payload that would leave the server (an MCP answer, an outside
        model job, or one for your own model unless that is known to be on your network) raises NameModelUnavailable rather than go out
        without it; local uses (the text you try on Privacy checks, your own model on your network) go on without it."""
        from . import gate

        target = self._outside_now() if purpose.startswith("outside:") else None
        wanted = None  # what own_decision asks for
        if every_check:
            every = gate.every_check(self.c)
            sweep, caps = every["sweep"], every["caps"]
            if own_decision:
                wanted = gate.left_on(self.c, own_decision)
                every_check, sweep = wanted >= gate.all_of_them(self.c), "extra_check" in wanted
            if self.name_detector is None and (wanted is None or "name_model" in wanted):
                raise name_model.NameModelUnavailable("the name model is off")
            if sweep and (self.llm is None or not self._reader_here()):
                raise ExtraCheckNotRun(self._why_not_swept(wanted is None, wanted is not None))
        elif sweep is None:
            sweep = bool(self.c.get("anonymiser.llm_sweep_mcp" if purpose.startswith("mcp")
                                    else "anonymiser.llm_sweep")) and not cfg.without_own_model(self.c)
        reps: list[Replacement] = []

        payload = _without_headers(payload, keep | transcripts, keep)

        def strings(v):
            return _strings(v, keep)

        def walk(v):
            if isinstance(v, str):
                _before, t, r = done[v]
                reps.extend(r)
                return t
            if isinstance(v, dict):
                return {k: x if k in keep else walk(x) for k, x in v.items()}
            if isinstance(v, (list, tuple)):
                return [walk(x) for x in v]
            return v

        self.name_model_down = None  # each payload tries the name model and the extra check again
        self.sweep_down = None
        self.presidio_down, self._presidio_read = None, False
        leaves = self._leaves = leaves or purpose.startswith(name_model.LEAVES_SERVER) \
            or (purpose.startswith("local:") and not gate.reader_on_network(self.c))
        read = [composed(t) for t in strings(payload)]
        self._ask_name_model(read + [shown[0] for t in read if (shown := _as_shown(t))])
        if self.name_model_down and leaves:
            raise name_model.NameModelUnavailable(self.name_model_down)
        words: dict[str, str] = {}
        as_written = frozenset()
        if purpose == "preview":  # the box for trying a text: it would tell whoever signs in whether a name was forgotten
            as_written = frozenset(strings(payload))
        done = self._clean_all(list(strings(payload)), sweep, caps, self._capitalised,
                               {payload[k]: w for k, w in (own or {}).items()}, words if numbered else None, as_written)
        if sweep and leaves and not self.swept:  # asked for, and it didn't run: nothing goes out without it
            raise ExtraCheckNotRun(self._why_not_swept(every_check and wanted is None, wanted is not None))
        cleaned = walk(payload)
        self._found.clear()
        # Again after cleaning: if anything asked the model while cleaning and it failed, those strings were cleaned
        # without it, so the payload doesn't go out. The same for the extra check when it is on, and for saved finds
        # the key can't read, which can't be replaced (#251).
        if self.name_model_down and leaves:
            raise name_model.NameModelUnavailable(self.name_model_down)
        if self.sweep_down and leaves:
            raise ExtraCheckUnavailable(self.sweep_down)
        if self.unreadable_finds and leaves:
            raise UnreadableFinds(f"{self.unreadable_finds} saved finds can't be decrypted with this pseudonym.key")
        if self.gone is not None and self.gone.waiting and leaves:
            raise ForgottenUnknown("tealeaves can't look for every name with the pseudonym.key that it has now. Privacy checks says more")
        if every_check and wanted is None:  # the two others read it whether they are switched on or not
            wanted = gate.all_of_them(self.c) | gate.left_on(self.c, "outside")
        return CleanPayload(cleaned, [r.as_dict() for r in reps], purpose, every_check=every_check, left_on=wanted,
                            target=target, names=words, _minted=True)

    def as_written(self, payload, purpose: str, way: str, keep: frozenset[str] = frozenset(), own: frozenset[str] = frozenset(),
                   transcripts: frozenset[str] = frozenset()) -> AsWritten:
        """payload for this way out (level.WAYS) with the real names in it, which only the privacy level As written lets go
        (level.py, #595): level.Changed when it isn't on. Every name of someone you forgot or keep out becomes [NAME] all the same,
        also one that somebody else has too, and ForgottenUnknown stops it when those can't be looked for. Who that is, is read
        anew each time, as a job can go on for hours. own: dict keys whose values are the app's own text. keep and transcripts as in
        pseudonymise."""
        from . import level

        if level.now(self.conn, way) < level.AS_WRITTEN:
            raise level.Changed("the privacy level was changed while this was made ready")
        target = self._outside_now() if way == "outside" else None
        stamp = left_out_now(self.conn)  # before the names, so that someone who is forgotten in between is noticed at the door
        payload = _without_headers(payload, keep | transcripts, keep)
        fixed, reps = keep | own, []
        if self._left_out is None or self._left_out[0] != stamp:
            names = names_of(self.conn)
            theirs = self._only_names_of({pid for pid, *_n in names}, titles=True)
            theirs._known_names()
            if theirs.gone is not None:
                theirs.gone.any_case = True  # no other check reads the text, and a word too many is the smaller harm
            self._left_out = stamp, theirs, {_plain_words(f) for n in [*(n for _p, n, _w in names), *(t for _c, t in unlinked_titles(self.conn))]
                                             for f in _as_typed(n)}, self._only_names_of(None)
        _stamp, theirs, whole, everyone = self._left_out
        if theirs.gone is not None and theirs.gone.waiting:
            raise ForgottenUnknown("tealeaves can't look for every name with the pseudonym.key that it has now. Privacy checks says more")
        out = {tok for *_x, tok, _src, _kind in theirs._surfaces} | {"[NAME]"}

        def text(raw: str) -> str:
            t, apart = composed(raw), ApartView(composed(raw)) if has_loose_accents(raw) else None
            found = [(s, e, src != GONE and _plain_words(t[s:e]) not in whole) for s, e, _kind, _tok, src in theirs._known_spans(t, apart)]
            if any(part for *_x, part in found):
                # A surname that they share is the other one's in that one's longer name. Their whole name never is: "Milo's mum"
                others = [(s, e) for s, e, _kind, tok, src in everyone._known_spans(t, apart, gone=False) if src == "known" and tok not in out]
                found = [(s, e, part) for s, e, part in found if not (part and any(b <= s and e <= f and (b, f) != (s, e) for b, f in others))]
            out_, replaced = self._apply(t, [(s, e, "name", "[NAME]", GONE) for s, e, _part in found])
            reps.extend(replaced)
            return out_

        cleaned = _map_strings(payload, text, fixed)
        return AsWritten(cleaned, [r.as_dict() for r in reps], purpose, way, stamp, target, _minted=True)

    def _outside_now(self) -> str:
        """The outside model that a payload is made for, read before its text is."""
        from .. import outside_key
        return outside_key.target(self.conn, cfg.Config.load(self.conn)).mark

    def _only_names_of(self, people: set[int] | None, titles: bool = False) -> Anonymiser:
        """Another one that finds these people's names alone, or everybody's for None, as they are now, and no saved find. titles: and
        those of the chats you keep out whose person nobody added (#583)."""
        one = Anonymiser(self.conn, self.c, self.keys, name_detector=None)
        one._only, one._titles = people, titles
        one._finds = False
        return one

    def finder_of(self, people: set[int]) -> Callable[[object], bool]:
        """Whether a payload names one of these people, by any name that the app knows."""
        one = self._only_names_of(people)
        one._known_names()

        def bare(text: str) -> str:
            return without_accents(composed(signs_read(text).replace(HIDDEN, ""))).lower()
        # Most texts name none of them, and looking for one word of each name is enough to see that
        words = {max(re.findall(r"[^\W_]+", bare(f)) or [""], key=len) for f, *_x in one._surfaces}

        def names_one(text: str) -> bool:
            there = bare(text)
            if not any(w in there for w in words):
                return False
            read = composed(text)
            return any(True for _ in one._known_matches(read)) or has_loose_accents(text) and any(True for _ in one._known_matches(apart(read), True))
        return lambda payload: any(map(names_one, _strings(payload, frozenset())))

    def _why_not_swept(self, always: bool, of_text: bool = False) -> str:
        """always: the text may not go without the extra check, so switching it off wouldn't help. of_text: it is asked for only as
        it is switched on, on the privacy level My own decision."""
        if self.llm is None:
            return "The extra check was asked for, but no model was given to run it."
        from . import gate
        if cfg.reader_left_out():
            return ("The extra check needs a model of your own, and LLM_READER=none says that you have none. Under Settings, Sharing, "
                    "you can say that the other checks are enough.")
        return (f"The extra check is on but can't run, as {gate.why_stand_ins(self.c)}. List that model in the model "
                "gateway with an address on your network"
                + ("." if always else f", or switch off the extra check{'' if of_text else ' of figures'} under Settings, Sharing."))

    # ---------- local display ----------
    def unreadable_ids(self) -> list[int]:
        """The saved finds replaced everywhere that this pseudonym.key can't decrypt: another one saved them (#251)."""
        out = []
        for pid, enc in self.conn.execute("SELECT id, real_value_enc FROM pseudonyms WHERE source IN ('presidio', "
                                          "'llm_sweep', 'name_model') AND retired_at IS NULL ORDER BY id"):
            try:
                self.keys.dec(enc)
            except Exception:
                out.append(pid)
        return out

    def ordinary_finds(self, retired: bool = False) -> list[tuple[int, str, str]]:
        """(id, source, value) of the saved finds, replaced everywhere or retired, that are only ordinary English
        words (#138). Values are decrypted here for the Requests page only and never leave the server."""
        rows = self.conn.execute(
            "SELECT id, source, real_value_enc FROM pseudonyms WHERE source IN ('presidio', 'llm_sweep', "
            "'name_model') AND (retired_at IS NOT NULL) = %s ORDER BY id", (retired,)).fetchall()
        out = []
        unreadable = 0
        for pid, source, enc in rows:
            try:
                value = self.keys.dec(enc)
            except Exception:
                unreadable += 1
                continue
            # a find refused already (#51, #56) isn't replaced everywhere, so there is nothing to retire
            if ordinary_phrase(value) and (retired or not refused_find(value, self.loc)):
                out.append((pid, source, " ".join(value.split())))
        if not retired:
            self.unreadable_finds = unreadable  # replaced everywhere if they could be read (#251)
        return out

    def known_left(self, text: str, accents_apart: bool = False) -> bool:
        """Whether any name the app knows (a contact's name, its parts and runs, a nickname or username, or a saved
        Presidio or sweep find) is in text outside a stand-in: the last check before a task goes out (#60)."""
        if not accents_apart and has_loose_accents(text) and self.known_left(apart(text), True):
            return True
        text = text if accents_apart else composed(text)
        free = _free_in(text, self._stand_ins(text))
        guarded = Places(m.span() for r in (self.loc.place_re, APP_RE) for m in r.finditer(text))
        for m, _tok, src, _kind in self._known_matches(text, accents_apart):
            if free(*m.span()) and not (src == "saved" and guarded.around(*m.span())):
                return True
        return bool(self._gone_in(text, accents_apart))

    def detokenise(self, text: str, only_self: bool = False) -> str:
        """Swap tokens back to real names, for showing an outside model's answer to you locally. only_self: yours alone."""
        from ..db import me_person_id

        me = me_person_id(self.conn)
        me_name = self.conn.execute("SELECT display_name FROM persons WHERE id = %s", (me,)).fetchone()

        def sub(m):
            tok = m.group(0)
            if tok == SELF_TOKEN:
                return me_name[0] if me_name else tok
            if only_self:
                return tok
            row = self.conn.execute(
                """SELECT ps.real_value_enc, ps.person_id, p.display_name FROM pseudonyms ps
                   LEFT JOIN persons p ON p.id = ps.person_id WHERE ps.token = %s""", (tok,)).fetchone()
            if tok in self._not_saved or not row:
                return self._not_saved.get(tok, tok)
            if row[2]:
                return row[2]
            try:
                real = self.keys.dec(row[0])
            except Exception:
                return tok
            if real.startswith(GONE_NAME):
                return tok
            if not real.startswith(CHAT_TITLE):
                return real
            title = self.conn.execute("SELECT title FROM chats WHERE id = %s", (int(real.removeprefix(CHAT_TITLE)),)).fetchone()
            return title[0] if title and title[0] else tok

        return TOKEN_RE.sub(sub, text)


class SweepFailed(RuntimeError):
    """The local model didn't answer the extra check."""


class ExtraCheckUnavailable(RuntimeError):
    """The extra check is switched on but didn't answer, so a payload that would leave the server isn't made (#251)."""


class ExtraCheckNotRun(ExtraCheckUnavailable):
    """The extra check was asked for and never ran, as your own model isn't known to be on your network (#464). The
    message is for the owner: why, and what to do. No names in it."""


class ForgottenUnknown(RuntimeError):
    """Nobody can say whether the name of someone you forgot is in a text, as that needs another pseudonym.key (#598)."""


class UnreadableFinds(RuntimeError):
    """Saved finds can't be decrypted with this pseudonym.key, so they can't be replaced: a payload that would leave
    the server isn't made (#251)."""


SWEEP_PROMPT = """You check text that has already been partly anonymised for a privacy filter.
Tokens like Person_012, Place_003, Org_002, Self and [PHONE] are already safe: ignore them.
List anything still left that could identify a real person or place: names or nicknames (including Singlish
and Chinese names in romanised or character form), workplaces, schools, street names, buildings,
distinctive events. Return JSON: {"items": [{"text": "<exact substring>", "kind": "person|place|org|other"}]}.
Return {"items": []} if nothing is left. Do not explain."""


SWEEP_CHARS = 6000  # the extra check reads a long text in overlapping pieces of this size (#3)
SWEEP_OVERLAP = 500
SWEEP_CACHE_SIZE = 4096
_SWEEP_CACHE: OrderedDict[tuple, str] = OrderedDict()
_SWEEP_LOCK = threading.Lock()
_SWEEP_BEHIND: dict = {}  # {gateway and name: the model last seen behind it}


def _sweep_key(llm, text: str) -> tuple | None:
    """The same text read by the same model gives the same answer. A real client is known by its gateway, its model's name
    and the model behind that name (#457); any other object by itself (the key holds it, so its id can't be reused while
    the answer is cached). None when the model behind the name can't be told now: an answer could be another model's."""
    alias = getattr(llm, "local_alias", None)
    if not alias:
        return ("object", llm), text
    behind = ()
    if (c := getattr(llm, "c", None)) is not None:
        from . import gate
        now = gate.reader_model(c)
        if now is None:
            return None
        behind = tuple(now.values())
    who = ("model", getattr(llm, "base", None), alias)
    with _SWEEP_LOCK:
        if _SWEEP_BEHIND.setdefault(who, behind) != behind:
            _SWEEP_CACHE.clear()  # it changed a while before this was seen, so the last answers may be the new model's
            _SWEEP_BEHIND[who] = behind
    return (*who, behind), text


def _sweep_cache_clear() -> None:
    with _SWEEP_LOCK:
        _SWEEP_CACHE.clear()


def _together(texts: list[str]) -> list[str]:
    """The texts, short ones joined line by line up to SWEEP_CHARS, so that the extra check reads them in few requests."""
    out: list[str] = []
    for text in texts:
        if out and len(out[-1]) + 1 + len(text) <= SWEEP_CHARS:
            out[-1] += "\n" + text
        else:
            out.append(text)
    return out


def _sweep_cached(llm, text: str) -> list[dict]:
    """The local model's finds in text. A text longer than SWEEP_CHARS is read in overlapping pieces, each asked
    on its own, so nothing past the first piece goes unread (#3)."""
    if len(text) <= SWEEP_CHARS:
        return _sweep_piece(llm, text)
    out, seen = [], set()
    for _off, piece in name_model.windows(text, SWEEP_CHARS, SWEEP_OVERLAP):
        for item in _sweep_piece(llm, piece):
            key = json.dumps(item, sort_keys=True, default=str)
            if key not in seen:  # a find in the overlap of two pieces comes back from both
                seen.add(key)
                out.append(item)
    return out


def _sweep_piece(llm, text: str) -> list[dict]:
    key = _sweep_key(llm, text)
    with _SWEEP_LOCK:
        raw = _SWEEP_CACHE.get(key) if key else None
        if raw is not None:
            _SWEEP_CACHE.move_to_end(key)
    if raw is None:
        try:
            res = llm.complete_json("anonymiser_sweep", [
                {"role": "system", "content": SWEEP_PROMPT},
                {"role": "user", "content": text},
            ], schema={"type": "object", "properties": {"items": {"type": "array"}}, "required": ["items"]},
                route="local")
            raw = json.dumps(res.get("items", []))
        except PlaceUnsaid:  # the gateway is only slow, and the job waits (#480)
            raise
        except Exception as e:  # not cached: the next time this text comes up, the sweep is tried again
            log.warning("the extra check didn't answer: %s", logs.what(e))
            raise SweepFailed(logs.what(e)) from None
        same = key is not None and _sweep_key(llm, text) == key  # not if the model was seen to change meanwhile
        with _SWEEP_LOCK:
            if same:
                _SWEEP_CACHE[key] = raw
            while len(_SWEEP_CACHE) > SWEEP_CACHE_SIZE:
                _SWEEP_CACHE.popitem(last=False)
    try:
        return [x for x in json.loads(raw) if isinstance(x, dict)]
    except Exception:
        return []
