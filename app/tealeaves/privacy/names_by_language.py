"""How many names the checks catch in invented chats of several languages (#8): `anonymiser-eval --by-language`.

The chats are tests/names_by_language.jsonl: one message a line, {"lang", "text", "names"}, where names has every name in
it as it is written, in the order of the text. Nobody in them is real. Names in small letters are counted apart, as the
check of the capitalised words can't see those. What the checks replace beside the names is counted too: a check that
replaces half of each text finds every name, and leaves nothing to write a summary from.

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
        self.weights, self.library = names._weights_of(model), names._library("gliner2")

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
    """The messages of a file. ValueError says which line can't be read, and why."""
    rows = []
    for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
            lang, text, called = row["lang"], an.composed(row["text"]), [an.composed(name) for name in row["names"]]
        except (ValueError, KeyError, TypeError):
            raise ValueError(f'line {n} isn\'t {{"lang": ..., "text": ..., "names": [...]}}') from None
        if lang not in LANGUAGES:
            raise ValueError(f"line {n} has no language that is known here: {', '.join(LANGUAGES)}")
        rows.append({"lang": lang, "text": text, "names": called, "at": _places(text, called, n)})
    if not rows:
        raise ValueError("there is no message in it")
    return rows


def _places(text: str, called: list[str], n: int) -> list[tuple[int, int]]:
    """Where each name is: one after the other, so that a name that is there twice is two places."""
    out, pos = [], 0
    for name in called:
        s = text.find(name, pos)
        if s < 0 or not name:
            raise ValueError(f"line {n} doesn't have {name!r} in its text, after the names before it")
        pos = s + len(name)
        out.append((s, pos))
    return out


def in_small_letters(name: str) -> bool:
    """Whether a name could have been written with capitals and has none. Chinese and Japanese have no capitals."""
    return name == name.lower() != name.upper()


def replaced(text: str, cleaned: str) -> list[tuple[int, int]] | None:
    """The parts of text that have a stand-in in cleaned, or None when that can't be told."""
    kept = an.TOKEN_RE.split(cleaned)
    for space in (" ", " ?"):  # first as it stands: the anonymiser puts a space beside a stand-in only where it touches a letter
        between = [re.escape(part).replace(r"\ ", " ") for part in kept]
        between = [(space + p[1:] if i and p.startswith(" ") else p) for i, p in enumerate(between)]
        between = [(p[:-1] + space if i < len(kept) - 1 and p.endswith(" ") else p) for i, p in enumerate(between)]
        if m := re.fullmatch("(.+?)".join(between), text, re.DOTALL):
            return [m.span(i) for i in range(1, len(kept))]
    return None


def _in(spans, text: str, s: int, e: int) -> bool:
    """Whether every letter and digit of text[s:e] is in one of spans: a name half replaced isn't caught."""
    return all(any(a <= i < b for a, b, *_ in spans) for i in range(s, e) if text[i].isalnum())


def other_words(text: str, called: list[tuple[int, int]]) -> list[tuple[int, int]]:
    """Every word that no name is in or hangs on ("Rosie's"), and every letter of a script without spaces."""
    out = []
    for m in re.finditer(r"[^\W\d_]+(?:['’][^\W\d_]+)*", text):
        each = [(i, i + 1) for i in range(*m.span())] if an.UNSPACED.search(m.group(0)) else [m.span()]
        out += [(s, e) for s, e in each if not any(a < e and s < b for a, b in called)]
    return out


def measure(anon: an.Anonymiser, rows: list[dict], sweep: bool) -> tuple[dict[str, Counter], list[dict], float]:
    """({language: counts}, what was missed, the seconds for 1,000 such messages). anon knows nobody here, neither your
    contacts nor saved finds. Stops with PresidioUnavailable or NameModelUnavailable as soon as one of those can't run; a
    message that your own model didn't read is counted without it, which can only make the share smaller."""
    anon._known_names = lambda: []
    counts = {lang: Counter() for lang in LANGUAGES if any(r["lang"] == lang for r in rows)}
    missed = []
    seconds = 0.0
    anon.clean_steps("Hello there.", sweep, caps=True)  # loads what loads at the first text
    for row in rows:
        text, n = row["text"], counts[row["lang"]]
        anon.sweep_down = None
        began = time.perf_counter()
        _before, cleaned, _ = anon.clean_steps(text, sweep, caps=True)
        seconds += time.perf_counter() - began
        anon.stop_without_presidio()
        found = anon._name_model_spans(text)
        if anon.name_model_down:
            raise names.NameModelUnavailable(anon.name_model_down)
        gone = replaced(text, cleaned) or []  # where it can't be told, nothing counts as caught
        n.update(messages=1, without_own_model=sweep and (bool(anon.sweep_down) or not anon.swept))
        for s, e in row["at"]:
            caught, small = _in(gone, text, s, e), in_small_letters(text[s:e])
            n.update(names=1, caught=caught, small=small, small_caught=small and caught, model_caught=_in(found, text, s, e))
            if not caught:
                missed.append({"lang": row["lang"], "name": text[s:e], "text": text})
        for s, e in other_words(text, row["at"]):
            n.update(words=1, words_lost=any(a < e and s < b for a, b in gone))
    return counts, missed, 1000 * seconds / len(rows)


def lowest(counts: dict[str, Counter]) -> float:
    """The smallest share of names caught in any language that has names."""
    return min((n["caught"] / n["names"] for n in counts.values() if n["names"]), default=1.0)


def table(counts: dict[str, Counter], with_model: bool) -> str:
    """The counts as a Markdown table, a line for each language and one for all. Words of the one and letters of the other
    don't add up, so the last has no share of other words."""
    def share(part: int, whole: int) -> str:
        return f"{part} of {whole} ({part / whole:.0%})" if whole else "-"

    head = ["Language", "Names caught", "In small letters", *(["By the name finder alone"] if with_model else []),
            "Other words replaced"]
    lines = [head, ["---"] * len(head)]
    for lang, n in [*counts.items(), ("all", sum(counts.values(), Counter()))]:
        lines.append([LANGUAGES.get(lang, "**All**"), share(n["caught"], n["names"]), share(n["small_caught"], n["small"]),
                      *([share(n["model_caught"], n["names"])] if with_model else []),
                      "" if lang == "all" else share(n["words_lost"], n["words"])])
    return "\n".join("| " + " | ".join(cells) + " |" for cells in lines)
