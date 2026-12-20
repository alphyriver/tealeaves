"""What the words themselves show (#94): politeness strategies in English messages, and Schwartz values from the
Personal Values Dictionary.

Politeness follows Danescu-Niculescu-Mizil et al. 2013 ("A computational approach to politeness"), whose Table 3
lists strategies people use in requests and how polite the requests holding each were rated (from -1 to 1, on
Wikipedia requests rated by five people each). Each strategy is found here with a plain pattern, and a message's
score is the sum of the ratings of the strategies it holds, each counted once. The paper's two sentiment-lexicon
strategies are left out: they need a licensed word list. The ratings were made on requests, not on every chat
message, so the score is descriptive. Chinese and Singlish messages aren't scored.

Values use the Personal Values Dictionary (Ponizovskiy et al. 2020), about 1,000 words in ten values. The authors
publish it with their study materials but state no licence, so it isn't copied into this repository: it is read
from a file you download (LIWC .dic format) and name in analysis.values_dictionary. Without one, values aren't
scored.
"""
from __future__ import annotations

import re
from collections import Counter
from pathlib import Path

# (strategy, mean politeness rating of requests holding it, from Table 3)
STRATEGIES = {
    "gratitude": 0.87, "deference": 0.78, "greeting": 0.43, "apologizing": 0.36, "please": 0.49,
    "please_start": -0.30, "indirect_btw": 0.63, "direct_question": -0.27, "direct_start": -0.43,
    "counterfactual_modal": 0.47, "indicative_modal": 0.09, "first_person_start": 0.12, "first_person_plural": 0.08,
    "first_person": 0.08, "second_person": 0.05, "second_person_start": -0.30, "hedges": 0.14, "factuality": -0.38,
}
STRATEGY_NAMES = {
    "gratitude": "Thanks", "deference": "Opens with praise", "greeting": "Greets", "apologizing": "Apologises",
    "please": "Please, mid-sentence", "please_start": "Please, to open a sentence", "indirect_btw": "By the way",
    "direct_question": "Opens with a direct question", "direct_start": "Opens with so, then, and, but or or",
    "counterfactual_modal": "Could you or would you", "indicative_modal": "Can you or will you",
    "first_person_start": "Opens with I or my", "first_person_plural": "We or our", "first_person": "I or me",
    "second_person": "You or your", "second_person_start": "Opens with you or your", "hedges": "Hedges",
    "factuality": "In fact or actually",
}

_SENTENCE_RE = re.compile(r"[.!?\n]+")
_WORD = r"(?<![a-z'])"
_END = r"(?![a-z'])"


def _words(*ws: str) -> re.Pattern:
    return re.compile(_WORD + "(?:" + "|".join(ws) + ")" + _END)


def _start(*ws: str) -> re.Pattern:
    return re.compile(r"^\W*(?:" + "|".join(ws) + ")" + _END)


ANYWHERE = {
    "gratitude": _words("thanks", "thank you", "thank u", "thx", "tks", "ty", "appreciate", "appreciated", "grateful"),
    "apologizing": _words("sorry", "apologi[sz]e", "apologies", "oops", "my bad", "excuse me", "pardon"),
    "indirect_btw": _words("by the way", "btw"),
    "counterfactual_modal": _words("could you", "would you", "could u", "would u"),
    "indicative_modal": _words("can you", "will you", "can u", "will u"),
    "first_person_plural": _words("we", "our", "ours", "us", "ourselves"),
    "hedges": _words("i think", "i guess", "i suppose", "i believe", "i suggest", "maybe", "perhaps", "probably",
                     "possibly", "sort of", "kind of", "kinda", "might", "seems?", "apparently", "somewhat",
                     "presumably", "a bit", "abit"),
    "factuality": _words("in fact", "actually", "really", "honestly", "surely", "the point is", "the truth is",
                         "the reality is"),
}
AT_START = {
    "deference": _start("great", "good", "nice", "interesting", "cool", "excellent", "awesome"),
    "please_start": _start("please", "pls", "plz"),
    "direct_question": _start("what", "why", "who", "how", "where", "when", "which"),
    "direct_start": _start("so", "then", "and", "but", "or"),
    "first_person_start": _start("i", "my", "mine", "myself"),
    "second_person_start": _start("you", "your", "yours", "u", "ur"),
}
_PLEASE = _words("please", "pls", "plz")
_GREETING = _start("hi", "hello", "hey", "heya", "hiya", "morning", "good morning", "evening", "good evening")
_FIRST = _words("i", "me", "my", "mine", "myself")
_SECOND = _words("you", "your", "yours", "yourself", "u", "ur")


def strategies(text: str) -> set[str]:
    """The politeness strategies in one English message (lower-cased here)."""
    lower = (text or "").lower()
    found = {name for name, pattern in ANYWHERE.items() if pattern.search(lower)}
    sentences = [s for s in _SENTENCE_RE.split(lower) if s.strip()]
    for name, pattern in AT_START.items():
        if any(pattern.search(s) for s in sentences):
            found.add(name)
    if _GREETING.search(lower):
        found.add("greeting")  # only as the message opens
    # "please", "I" and "you" count apart from their sentence-opening forms (Table 3 rates them apart)
    if any(_PLEASE.search(re.sub(AT_START["please_start"], "", s, count=1)) for s in sentences):
        found.add("please")
    if any(_FIRST.search(re.sub(AT_START["first_person_start"], "", s, count=1)) for s in sentences):
        found.add("first_person")
    if any(_SECOND.search(re.sub(AT_START["second_person_start"], "", s, count=1)) for s in sentences):
        found.add("second_person")
    return found


def politeness(found: set[str]) -> float:
    """A message's score: the Table 3 ratings of the strategies it holds, summed."""
    return sum(STRATEGIES[s] for s in found)


# ---------------------------------------------------------------- the Personal Values Dictionary

VALUES = ("self_direction", "stimulation", "hedonism", "achievement", "power", "security", "conformity",
          "tradition", "benevolence", "universalism")
VALUE_NAMES = {"self_direction": "Self-direction", "stimulation": "Stimulation", "hedonism": "Hedonism",
               "achievement": "Achievement", "power": "Power", "security": "Security", "conformity": "Conformity",
               "tradition": "Tradition", "benevolence": "Benevolence", "universalism": "Universalism"}


class DictionaryError(ValueError):
    """A values dictionary that can't be read; the message says what is wrong."""


class ValuesDictionary:
    """Words and word stems (ending in *) for each of the ten values, from a LIWC-format .dic file: a header of
    numbered categories between % lines, then one word a line followed by its category numbers."""

    def __init__(self, words: dict[str, set[str]], stems: dict[str, set[str]]):
        self.words, self.stems = words, stems
        self.stem_lengths = sorted({len(s) for s in stems}, reverse=True)

    @classmethod
    def load(cls, path: str | Path) -> ValuesDictionary:
        try:
            lines = Path(path).read_text(encoding="utf-8-sig").splitlines()
        except OSError as e:
            raise DictionaryError(f"can't read the values dictionary at {path}: {e.strerror}") from e
        marks = [i for i, line in enumerate(lines) if line.strip() == "%"]
        if len(marks) < 2:
            raise DictionaryError("the values dictionary has no category header between two % lines")
        cats = {}
        for line in lines[marks[0] + 1:marks[1]]:
            num, _, name = line.strip().partition("\t") if "\t" in line else line.strip().partition(" ")
            key = re.sub(r"[^a-z]+", "_", name.strip().lower()).strip("_")
            if num.strip().isdigit() and key in VALUES:
                cats[num.strip()] = key
        if not cats:
            raise DictionaryError("none of the dictionary's categories is one of the ten values")
        words: dict[str, set[str]] = {}
        stems: dict[str, set[str]] = {}
        for line in lines[marks[1] + 1:]:
            parts = line.split()
            if len(parts) < 2:
                continue
            values = {cats[p] for p in parts[1:] if p in cats}
            if not values:
                continue
            entry = parts[0].lower()
            (stems if entry.endswith("*") else words).setdefault(entry.rstrip("*"), set()).update(values)
        return cls(words, stems)

    def count(self, tokens: list[str]) -> Counter:
        """Hits per value in a list of tokens: an exact word, else the longest stem it starts with."""
        out: Counter = Counter()
        for t in tokens:
            hit = self.words.get(t)
            if hit is None:
                for n in self.stem_lengths:
                    if len(t) >= n and t[:n] in self.stems:
                        hit = self.stems[t[:n]]
                        break
            for v in hit or ():
                out[v] += 1
        return out


def load_values(path: str | None) -> ValuesDictionary | None:
    """The dictionary named in analysis.values_dictionary, or None when none is named."""
    return ValuesDictionary.load(path) if path else None
