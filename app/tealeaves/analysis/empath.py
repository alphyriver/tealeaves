"""Word categories in the style of LIWC (#19), from Empath's open word lists.

Empath (Fast, Chen and Bernstein 2016, CHI) grew about 200 categories of English words from seed words with a
neural embedding of fiction, then had crowd workers prune them. Its categories correlated at 0.906 on average with
similar LIWC categories, which are licensed and not open. The word lists (lexicons/empath_categories.tsv, from the
empath-client package, MIT licence in lexicons/EMPATH-LICENSE.txt) are copied here, rather than installing the client,
which needs a network service for anything beyond counting.

A message's words are counted against a chosen set of categories that say something about a chat: what it is
about (family, work, money, food...) and its tone (positive and negative emotion, affection, swearing). A word
counts once per category however often a list repeats it. English messages only: the lists are English, and
neither they nor LIWC have been tested on Singlish.
"""
from __future__ import annotations

from collections import Counter
from functools import lru_cache
from importlib import resources

# The categories counted, in the order the pages list ties in. Each is a row of lexicons/empath_categories.tsv.
CATEGORIES = ("positive_emotion", "negative_emotion", "affection", "swearing_terms", "family", "friends", "home",
              "work", "school", "money", "achievement", "leisure", "eating", "sleep", "health", "religion")
NAMES = {"positive_emotion": "Positive emotion", "negative_emotion": "Negative emotion", "affection": "Affection",
         "swearing_terms": "Swearing", "family": "Family", "friends": "Friends", "home": "Home", "work": "Work",
         "school": "School", "money": "Money", "achievement": "Achievement", "leisure": "Leisure",
         "eating": "Food and eating", "sleep": "Sleep", "health": "Health", "religion": "Religion"}


@lru_cache(maxsize=1)
def lexicon() -> dict[str, tuple[str, ...]]:
    """Each word of the chosen categories, with the categories it belongs to."""
    text = resources.files("tealeaves.analysis").joinpath("lexicons/empath_categories.tsv").read_text(encoding="utf-8")
    by_word: dict[str, set[str]] = {}
    for line in text.splitlines():
        cat, *words = line.rstrip("\n").split("\t")
        if cat in CATEGORIES:
            for w in words:
                if w:
                    by_word.setdefault(w.lower(), set()).add(cat)
    return {w: tuple(sorted(cats)) for w, cats in by_word.items()}


def count(tokens: list[str]) -> Counter:
    """Hits per category in a message's lower-cased tokens."""
    words = lexicon()
    out: Counter = Counter()
    for t in tokens:
        for cat in words.get(t, ()):
            out[cat] += 1
    return out
