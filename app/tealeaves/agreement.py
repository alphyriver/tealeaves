"""Agreement with your hand labels (#82, #86): how closely a model's output matches what you labelled on the
Checks page (#50).

- Conversations: each model's session summary has counts of follow-up questions and personal sharing on each side,
  and whether the two sides disagreed. For every conversation you labelled, the counts are compared by rank
  (Spearman) and by the average gap, and the yes/no for disagreement by Cohen's kappa.
- Messages: the mood model's label for each message you labelled (Positive, Neutral, Negative; Can't tell is left
  out) is compared by Cohen's kappa and the share that match, overall and per language.

The model that agrees better with your labels is picked; which summary reads better only breaks a tie.
Labels may be Claude's (#176): where you and Claude both labelled a conversation, yours is used, and label_sources()
says whose labels a figure was worked out against, so it is never passed off as yours.
Only numbers leave this module: no message text and no summary.
"""
from __future__ import annotations

import math
from collections import Counter, defaultdict
from typing import Any, Iterable

from .checks import LANGUAGES, SESSION_FIELDS

SENTIMENT_VALUES = ("positive", "neutral", "negative")
TOO_FEW = 5  # fewer labelled items than this and a figure isn't given


# ---------------------------------------------------------------- statistics

def kappa(pairs: Iterable[tuple[Any, Any]]) -> float | None:
    """Cohen's kappa for two raters' labels; None with no pairs, 1.0 when both always give the same one label."""
    pairs = list(pairs)
    n = len(pairs)
    if not n:
        return None
    observed = sum(1 for a, b in pairs if a == b) / n
    ca, cb = Counter(a for a, _ in pairs), Counter(b for _, b in pairs)
    expected = sum(ca[k] * cb[k] for k in set(ca) | set(cb)) / (n * n)
    if expected >= 1:
        return 1.0 if observed == 1 else 0.0
    return (observed - expected) / (1 - expected)


def _ranks(xs: list[float]) -> list[float]:
    order = sorted(range(len(xs)), key=lambda i: xs[i])
    ranks = [0.0] * len(xs)
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and xs[order[j + 1]] == xs[order[i]]:
            j += 1
        for k in range(i, j + 1):
            ranks[order[k]] = (i + j) / 2 + 1
        i = j + 1
    return ranks


def pearson(xs: list[float], ys: list[float]) -> float | None:
    n = len(xs)
    if n < 2:
        return None
    mx, my = sum(xs) / n, sum(ys) / n
    sxy = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    sx = math.sqrt(sum((x - mx) ** 2 for x in xs))
    sy = math.sqrt(sum((y - my) ** 2 for y in ys))
    if sx == 0 or sy == 0:
        return None  # one side gave the same count every time: rank agreement says nothing
    return sxy / (sx * sy)


def spearman(xs: list[float], ys: list[float]) -> float | None:
    return pearson(_ranks(xs), _ranks(ys))


def _round(v: float | None, places: int = 3) -> float | None:
    return None if v is None else round(v, places)


# ---------------------------------------------------------------- your labels

LABELS_SQL = """SELECT i.session_id, i.answer, coalesce(i.labelled_by, 'you'), i.label_model
                FROM check_items i JOIN check_batches b ON b.id = i.batch_id
                WHERE b.kind = 'session_labels' AND i.answered_at IS NOT NULL AND i.session_id IS NOT NULL
                ORDER BY coalesce(i.labelled_by, 'you') = 'you', i.answered_at"""


def session_labels(conn) -> dict[int, dict]:
    """{session id: answer} for every labelled conversation. Your answer wins over Claude's for the same one, and
    a later answer wins over an earlier one by the same labeller."""
    return {sid: answer for sid, answer, _by, _model in conn.execute(LABELS_SQL).fetchall()}


def label_sources(conn) -> dict:
    """Whose labels session_labels() gives: counts for you and for Claude, and Claude's models."""
    used: dict[int, tuple[str, str | None]] = {}
    for sid, _answer, by, model in conn.execute(LABELS_SQL).fetchall():
        used[sid] = (by, model)
    claude = [m for by, m in used.values() if by == "claude"]
    return {"you": len(used) - len(claude), "claude": len(claude), "models": sorted({m for m in claude if m})}


def whose(sources: dict) -> str:
    """'your labels', "Claude's labels" or "your and Claude's labels", for a line about agreement."""
    if sources.get("claude") and sources.get("you"):
        return "your and Claude's labels"
    return "Claude's labels" if sources.get("claude") else "your labels"


def _count(payload: dict, key: str) -> float | None:
    counts = payload.get("counts") if isinstance(payload, dict) else None
    v = counts.get(key) if isinstance(counts, dict) else None
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    return float(v)


def session_agreement(labels: dict[int, dict], outputs: dict[int, dict]) -> dict:
    """How a model's summaries (outputs: {session id: summary payload}) agree with your conversation labels."""
    shared = sorted(set(labels) & set(outputs))
    out: dict[str, Any] = {"labelled": len(labels), "compared": len(shared), "fields": {}}
    if len(shared) < TOO_FEW:
        out["note"] = (f"Only {len(shared)} of your labelled conversations have a summary from this model; "
                       f"agreement needs {TOO_FEW} or more.")
        return out
    for key, label in SESSION_FIELDS:
        mine, theirs = [], []
        for sid in shared:
            v = _count(outputs[sid], key)
            if v is not None:
                mine.append(float(labels[sid].get(key, 0)))
                theirs.append(v)
        out["fields"][key] = {"label": label, "n": len(mine), "spearman": _round(spearman(mine, theirs)),
                              "mean_gap": _round(sum(abs(a - b) for a, b in zip(mine, theirs)) / len(mine), 2)
                              if mine else None}
    said = {sid: outputs[sid].get("disagreement") if isinstance(outputs[sid], dict) else None for sid in shared}
    pairs = [(bool(labels[sid].get("disagreement")), said[sid]) for sid in shared if isinstance(said[sid], bool)]
    out["disagreement"] = {"n": len(pairs), "kappa": _round(kappa(pairs)),
                           "share_same": _round(sum(a == b for a, b in pairs) / len(pairs)) if pairs else None}
    rhos = [f["spearman"] for f in out["fields"].values() if f["spearman"] is not None]
    out["score"] = _round(sum(rhos) / len(rhos)) if rhos else None
    return out


def sentiment_agreement(conn) -> list[dict]:
    """For each mood model that scored the messages you labelled: kappa and the share that match, overall and by
    language. Can't tell is left out."""
    rows = conn.execute(
        """SELECT ms.model, ms.model_version, i.language, i.answer->>'label', ms.sentiment_label
           FROM check_items i JOIN check_batches b ON b.id = i.batch_id
           JOIN message_scores ms ON ms.message_id = i.message_id
           WHERE b.kind = 'sentiment' AND i.answered_at IS NOT NULL AND i.answer->>'label' = ANY(%s)""",
        (list(SENTIMENT_VALUES),)).fetchall()
    by_model: dict[tuple, list] = defaultdict(list)
    for model, version, lang, mine, theirs in rows:
        by_model[(model, version)].append((lang or "english", mine, theirs))
    out = []
    for (model, version), items in sorted(by_model.items()):
        pairs = [(m, t) for _, m, t in items]
        langs = {}
        for lang in LANGUAGES:
            sub = [(m, t) for lg, m, t in items if lg == lang]
            langs[lang] = {"n": len(sub), "share_same": _round(sum(m == t for m, t in sub) / len(sub)) if sub else None}
        out.append({"model": model, "version": version, "n": len(pairs), "kappa": _round(kappa(pairs)),
                    "share_same": _round(sum(m == t for m, t in pairs) / len(pairs)), "by_language": langs,
                    "enough": len(pairs) >= TOO_FEW})
    return out


def summaries_from_runs(conn, run_ids: list[int]) -> dict[int, dict]:
    """{session id: summary payload} written by these runs (the newest when a session was summarised twice)."""
    rows = conn.execute(
        """SELECT session_id, payload FROM findings WHERE kind = 'summary' AND run_id = ANY(%s)
             AND session_id IS NOT NULL ORDER BY id""", (run_ids,)).fetchall()
    return {sid: payload for sid, payload in rows}


def better(a: dict, b: dict) -> str | None:
    """'a', 'b' or None (no figure on one side, or the same score): which side agrees better with your labels."""
    sa, sb = a.get("score"), b.get("score")
    if sa is None or sb is None or sa == sb:
        return None
    return "a" if sa > sb else "b"
