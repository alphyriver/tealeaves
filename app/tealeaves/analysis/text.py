"""Splitting chat text into tokens for the style metrics.

English (and Singlish) words are runs of letters. Chinese has no spaces, so a run of Chinese characters
is split by greedy longest match against a small vocabulary of multi-character words (the Chinese entries
of the function-word and formality lists); any character not covered stays a token of its own.

Without this, 我们 or 但是 came out as two single characters and never matched their category.
This is not a full Chinese segmenter: a word that only appears inside a longer phrase can be matched by
mistake (rare for these function words), and other Chinese words still count one character each.
"""
from __future__ import annotations

import re
from collections.abc import Iterable

CJK = "\u3400-\u9fff"
CJK_ONLY_RE = re.compile(rf"^[{CJK}]+$")
TOKEN_RE = re.compile(rf"[a-z']+|[{CJK}]+")


class Tokenizer:
    def __init__(self, vocab: Iterable[str]):
        self.cjk_words = frozenset(w for w in vocab if len(w) > 1 and CJK_ONLY_RE.match(w))
        self.max_len = max((len(w) for w in self.cjk_words), default=1)

    def _split_cjk(self, run: str) -> list[str]:
        out, i, n = [], 0, len(run)
        while i < n:
            for size in range(min(self.max_len, n - i), 1, -1):
                if run[i:i + size] in self.cjk_words:
                    out.append(run[i:i + size])
                    i += size
                    break
            else:
                out.append(run[i])
                i += 1
        return out

    def tokens(self, lower: str) -> list[str]:
        """Tokens of already lower-cased text."""
        out: list[str] = []
        for tok in TOKEN_RE.findall(lower):
            if CJK_ONLY_RE.match(tok):
                out.extend(self._split_cjk(tok))
            else:
                out.append(tok)
        return out
