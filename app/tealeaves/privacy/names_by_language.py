"""How many names the checks catch in invented chats of several languages (#8): `anonymiser-eval --by-language`.

The chats are tests/names_by_language.jsonl: one message a line, {"lang", "text", "names"}, where names has every name in
it as it is written. Nobody in them is real. Names in small letters are counted apart, as the check of the capitalised
words can't see those. What the checks replace beside the names is counted too, as a summary suffers from it.

Nothing here decides what may leave the server: that goes by the measurement on your own chats (gate.py), and this one
isn't kept. GLiNER 2 is only for this measurement too. The names service doesn't offer it, and no image has it.
"""
from __future__ import annotations

import json
import re
import time
from collections import Counter
from pathlib import Path

from . import anonymiser as an
from . import names

LANGUAGES = {"en": "English", "de": "German", "es": "Spanish", "ms": "Malay", "id": "Indonesian", "zh": "Chinese",
             "ja": "Japanese", "mixed": "Mixed"}
CHATS = Path(__file__).resolve().parents[2] / "tests" / "names_by_language.jsonl"
GLINER_2 = "fastino/gliner2.5-multi-v1"
COUNTS = ("messages", "names", "caught", "small", "small_caught", "model_caught", "words", "words_lost")


class Gliner2Detector:
    """GLiNER 2, asked for people's names as names.GlinerDetector asks the first one. It reads words that stand between
    spaces, so a text in a script without spaces is given to it letter by letter."""

    kind = "gliner2"

    def __init__(self, model: str = GLINER_2, threshold: float = 0.5, device: str = "cpu", batch_size: int = 16):
        import torch
        from gliner2 import AutoExtractor

        self.name, self.threshold, self.batch_size = model, threshold, batch_size
        self.device = names._device(torch, device)
        names._threads(torch, self.device)
        self.model = AutoExtractor.from_pretrained(model, map_location=self.device)
        self.model.eval()

    def find(self, texts: list[str]) -> list[list[tuple[int, int, float]]]:
        spans: list[list] = [[] for _ in texts]
        pieces = [(i, off, piece) for i, text in enumerate(texts) for off, piece in names.windows(text) if piece.strip()]
        for splitter in ("whitespace", "char"):
            part = [p for p in pieces if bool(an.UNSPACED.search(p[2])) == (splitter == "char")]
            if not part:
                continue
            self.model.set_word_splitter(splitter)
            found = self.model.batch_extract_entities(
                [piece for _i, _off, piece in part], [names.LABEL], batch_size=self.batch_size, threshold=self.threshold,
                include_confidence=True, include_spans=True)
            for (i, off, _piece), got in zip(part, found):
                spans[i] += [(off + int(e["start"]), off + int(e["end"]), float(e["confidence"]))
                             for e in got["entities"].get(names.LABEL, [])]
        return [names.to_words(text, names._merge(s)) for text, s in zip(texts, spans)]


def read(path: Path = CHATS) -> list[dict]:
    """The messages of a file. ValueError says which line has a language that isn't known, or a name that isn't in its text."""
    rows = []
    for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        row = json.loads(line)
        if row.get("lang") not in LANGUAGES:
            raise ValueError(f"line {n} has no language that is known here: {', '.join(LANGUAGES)}")
        if missing := [name for name in row["names"] if name not in row["text"]]:
            raise ValueError(f"line {n} doesn't have {missing[0]!r} in its text")
        rows.append(row)
    return rows


def in_small_letters(name: str) -> bool:
    """Whether a name could have been written with capitals and has none. Chinese and Japanese have no capitals."""
    return name == name.lower() != name.upper()


def _words(text: str) -> Counter:
    """The words of a text, and each letter of a script without spaces."""
    return Counter(w.lower() for run in re.findall(r"[^\W\d_]+", an.TOKEN_RE.sub(" ", text))
                   for w in (run if an.UNSPACED.search(run) else [run]))


def measure(anon: an.Anonymiser, rows: list[dict], left, sweep: bool) -> tuple[dict[str, Counter], list[dict], float]:
    """({language: counts}, what was missed, the seconds for 1,000 messages). anon knows nobody here, neither your contacts nor
    saved finds. left(name, text): whether a name, or a word of it, is still in a text. Stops with PresidioUnavailable or
    NameModelUnavailable as soon as a check can't run."""
    anon._known_names = lambda: []
    counts = {lang: Counter() for lang in LANGUAGES if any(r["lang"] == lang for r in rows)}
    missed = []
    seconds = 0.0
    if rows:
        anon.clean_steps("Hello there.", sweep, caps=True)  # loads what loads at the first text
    for row in rows:
        text, n = row["text"], counts[row["lang"]]
        began = time.perf_counter()
        _before, cleaned, _ = anon.clean_steps(text, sweep, caps=True)
        seconds += time.perf_counter() - began
        anon.stop_without_presidio()
        spans = anon._name_model_spans(text)
        if anon.name_model_down:
            raise names.NameModelUnavailable(anon.name_model_down)
        if sweep and (anon.sweep_down or not anon.swept):
            raise names.NameModelUnavailable(f"your own model didn't read a text ({anon.sweep_down or 'not asked'})")
        rest = text
        n["messages"] += 1
        for name in row["names"]:
            rest = rest.replace(name, " ", 1)
            caught, small = not left(name, cleaned), in_small_letters(name)
            s = text.index(name)
            n.update(names=1, caught=caught, small=small, small_caught=small and caught,
                     model_caught=all(any(a <= i < b for a, b, _p in spans)
                                      for i in range(s, s + len(name)) if text[i].isalnum()))
            if not caught:
                missed.append({"lang": row["lang"], "name": name, "text": text})
        was = _words(rest)
        n.update(words=was.total(), words_lost=(was - _words(cleaned)).total())
    return counts, missed, 1000 * seconds / len(rows) if rows else 0.0


def table(counts: dict[str, Counter], with_model: bool) -> str:
    """The counts as a Markdown table, a line for each language and one for all."""
    def share(part: int, whole: int) -> str:
        return f"{part} of {whole} ({part / whole:.0%})" if whole else "-"

    head = ["Language", "Names caught", "In small letters", *(["By the name finder alone"] if with_model else []),
            "Other words replaced"]
    lines = [head, ["---"] * len(head)]
    for lang, n in [*counts.items(), ("all", sum(counts.values(), Counter()))]:
        lines.append([LANGUAGES.get(lang, "**All**"), share(n["caught"], n["names"]), share(n["small_caught"], n["small"]),
                      *([share(n["model_caught"], n["names"])] if with_model else []), share(n["words_lost"], n["words"])])
    return "\n".join("| " + " | ".join(cells) + " |" for cells in lines)
