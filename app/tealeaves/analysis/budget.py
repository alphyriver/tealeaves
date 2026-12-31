"""Token budget (#81): every model call fits the model's context window, with room for the answer.

A call's budget is the route's context size (llm.LLM.context_tokens) minus the system prompt, minus the room the
answer needs, minus a 10% margin and a little for the chat template. Jobs pack what they send into that budget:
session transcripts lose middle messages, open-loop transcripts are chunked by tokens, topics batch summaries by
tokens and by how many the answer has room to list (#48), and profiles drop sample messages first, then the oldest
summaries, and past that read period notes made from the summaries in chunks. What was left out is recorded as counts on the finding and on the run.

Ctx.run checks every prompt against its budget before it is sent, and raises PromptTooLong instead of sending one
that would overflow. Should the server refuse one all the same, that is a PromptTooLong too.
"""
from __future__ import annotations

import hashlib
from collections.abc import Callable

from ..llm import OUTSIDE_CONTEXT_TOKENS, DEFAULT_CONTEXT_TOKENS, PromptTooLong, estimate_tokens

MARGIN = 0.10            # of the context, kept free for tokenizer differences and stand-ins
TEMPLATE_TOKENS = 64     # the chat template's own tokens around the two messages
ANSWER_TOKENS = {        # room kept for each job's answer
    "session_summary": 1024, "open_loops": 2048, "topics": 4096, "person_labels": 3072, "self_profile": 3072,
    "period_notes": 2048, "topic_group": 256, "ask": 1024,
}
DEFAULT_ANSWER = 2048


class Budget:
    """The token budget of one kind of call, and a cached counter for the text packed into it."""

    def __init__(self, llm, route: str, job_type: str, system: str, models: tuple[str, ...] | None = None,
                 counts: dict[str, int] | None = None, as_sent: Callable[[str], str] | None = None):
        """models: the aliases the prompt will go to, when not just the route's usual model; the budget is the
        smallest of their windows, so each reads the same input (the bake-off's two models, #187). Text is counted
        with the first of them: counting with each in turn would make a GPU that holds one model at a time swap
        models on every count, and the margin covers the difference between their tokenizers (#186).
        counts: what the same job counted before for this route. A prompt keeps the count it was packed with, so it
        isn't refused when the model server stops counting and the estimate is higher (#480).
        as_sent: gives a text about as long as it goes out, when it isn't sent as it is packed: [NAME_12] is longer than most
        words that it stands for (#575). What that adds is estimated, on top of the text's own count."""
        self.llm, self.route, self.job_type = llm, route, job_type
        self._cache = {} if counts is None else counts
        self.model = models[0] if models else None  # counted with the route's usual model when None
        # A client without these (a stand-in in tests, an older client) gets the default window and the estimate.
        context = getattr(llm, "context_tokens", None)
        if context and models:
            self.context = min(context(route, m) for m in models)
        else:
            self.context = context(route) if context else (OUTSIDE_CONTEXT_TOKENS if route == "outside"
                                                             else DEFAULT_CONTEXT_TOKENS)
        self._counter = getattr(llm, "count_tokens", None)
        self.answer = ANSWER_TOKENS.get(job_type, DEFAULT_ANSWER)
        self._as_sent = None
        self.system = self.count(system)  # nothing in the app's own words is replaced
        self._as_sent = as_sent
        self.tokens = self.context - self.system - self.answer - int(self.context * MARGIN) - TEMPLATE_TOKENS

    def count(self, text: str) -> int:
        longer = max(0, estimate_tokens(self._as_sent(text)) - estimate_tokens(text)) if self._as_sent else 0
        return self._count(text) + longer

    def _count(self, text: str) -> int:
        key = hashlib.sha1(text.encode()).hexdigest()
        if key not in self._cache:
            if not self._counter:
                self._cache[key] = estimate_tokens(text)
            elif self.model:
                self._cache[key] = self._counter(text, self.route, self.model)
            else:
                self._cache[key] = self._counter(text, self.route)
        return self._cache[key]

    def fits(self, text: str) -> bool:
        return self.count(text) <= self.tokens

    def check(self, text: str, into_margin: bool = False) -> int:
        """The prompt's tokens; PromptTooLong when it is over budget. into_margin: it may take up the margin, as one that was
        packed before it had to go out with stand-ins."""
        n = self.count(text)
        if self.tokens <= 0 or n > self.tokens + (int(self.context * MARGIN) if into_margin else 0):
            raise PromptTooLong(f"{self.job_type}: the prompt needs {n:,} tokens but only {max(self.tokens, 0):,} fit "
                                f"(context {self.context:,}, system prompt {self.system:,}, answer {self.answer:,}, "
                                f"margin {int(self.context * MARGIN):,}); it was not sent")
        return n


def keep_ends(items: list, render, budget: Budget) -> tuple[list, str]:
    """The most items from the start and the end of items whose rendering fits, dropping the middle.
    Returns (kept items, rendering). Keeps at least one item from each end when there are two or more."""
    text = render(items)
    if budget.fits(text) or len(items) <= 2:
        return items, text
    lo, hi = 1, len(items) // 2  # items kept from each end
    best = None
    while lo <= hi:
        k = (lo + hi) // 2
        kept = items[:k] + items[-k:]
        t = render(kept)
        if budget.fits(t):
            best, lo = (kept, t), k + 1
        else:
            hi = k - 1
    if best is None:
        kept = items[:1] + items[-1:]
        return kept, render(kept)
    return best


def keep_newest(items: list, render, budget: Budget, floor: int = 0) -> tuple[list, str] | None:
    """The most of the newest items whose rendering fits, keeping at least floor; None when floor items don't."""
    text = render(items)
    if budget.fits(text):
        return items, text
    lo, hi, best = max(floor, 1), len(items) - 1, None
    while lo <= hi:
        k = (lo + hi) // 2
        t = render(items[-k:])
        if budget.fits(t):
            best, lo = (items[-k:], t), k + 1
        else:
            hi = k - 1
    if best is None and floor == 0:
        return [], render([])
    return best


def pack(blocks: list[str], budget: Budget, sep: str = "\n\n", max_blocks: int | None = None) -> list[list[int]]:
    """Group blocks, in order, into chunks that each fit the budget and hold at most max_blocks blocks (for a job
    whose answer grows with each block it reads). Returns the block indexes of each chunk.
    A block that doesn't fit even alone is a chunk of its own; the caller must shorten it."""
    chunks: list[list[int]] = []
    cur: list[int] = []
    for i, b in enumerate(blocks):
        if cur and ((max_blocks and len(cur) >= max_blocks)
                    or not budget.fits(sep.join([blocks[j] for j in cur] + [b]))):
            chunks.append(cur)
            cur = []
        cur.append(i)
    if cur:
        chunks.append(cur)
    return chunks


def pieces(items: list, render, budget: Budget, most: int) -> list[tuple[list, str]]:
    """All of items in order, in pieces of at most `most` whose rendering fits: [(items, rendering)]. For a job that has to
    read everything, where keep_ends would leave the middle out. An item too long for a call of its own is cut."""
    text = render(items)
    if len(items) == 1:
        return [(items, shorten(text, budget))]
    if len(items) <= most and budget.fits(text):
        return [(items, text)]
    half = len(items) // 2
    return pieces(items[:half], render, budget, most) + pieces(items[half:], render, budget, most)


def shorten(text: str, budget: Budget, note: str = " […]") -> str:
    """Cut text from the end until it fits: the last resort for a single message longer than a whole window."""
    if budget.fits(text):
        return text
    lo, hi = 0, len(text)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if budget.fits(text[:mid] + note):
            lo = mid
        else:
            hi = mid - 1
    return text[:lo] + note
