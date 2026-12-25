"""The Big Five as the models read them, and the helpers the pages use to place a score among everyone's."""
from __future__ import annotations

TRAITS = ("openness", "conscientiousness", "extraversion", "agreeableness", "emotional_stability")
TRAIT_NAMES = {"openness": "Open to new ideas", "conscientiousness": "Conscientious", "extraversion": "Outgoing",
               "agreeableness": "Agreeable", "emotional_stability": "Even-keeled"}


def model_big_five(labels: dict | None) -> dict[str, float]:
    """The app's Big Five for a person from its label payload, on its own 1-5 scale; traits it left out are absent."""
    out = {}
    for t, r in ((labels or {}).get("big_five") or {}).items():
        if t in TRAITS and isinstance(r, dict) and isinstance(r.get("score"), (int, float)):
            out[t] = float(max(1, min(5, r["score"])))
    return out


def ordinal(n: int) -> str:
    suffix = "th" if 10 <= n % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suffix}"


def rank(values: dict[int, float], pid: int) -> str:
    """Where pid sits among values, highest first; people on the same score share a place ("joint 2nd")."""
    mine = values[pid]
    place = 1 + sum(1 for v in values.values() if v > mine)
    joint = sum(1 for v in values.values() if v == mine) > 1
    return ("joint " if joint else "") + ordinal(place)
