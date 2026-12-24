"""Ratings of the people you talk to, and the helpers the pages use to place a score among everyone's.

Your own closeness and trait ratings (#54) were taken off the pages in #39: tealeaves shows what the models read
from your chats instead. The ones you gave stay in the ratings table, unshown and unused, until you delete them on
the Privacy page; Forget deletes a person's, merging people keeps both histories, and nothing here is sent out,
offered over MCP or readable by the Grafana role (migration 016).
"""
from __future__ import annotations

from datetime import datetime

TRAITS = ("openness", "conscientiousness", "extraversion", "agreeableness", "emotional_stability")
TRAIT_NAMES = {"openness": "Open to new ideas", "conscientiousness": "Conscientious", "extraversion": "Outgoing",
               "agreeableness": "Agreeable", "emotional_stability": "Even-keeled"}


def history(conn, pid: int, instrument: str) -> list[tuple[list[int], datetime]]:
    """Every saved rating of one kind for a person, newest first."""
    return [(list(r[0]), r[1]) for r in conn.execute(
        """SELECT items, created_at FROM ratings WHERE person_id = %s AND instrument = %s
           ORDER BY created_at DESC, id DESC""", (pid, instrument)).fetchall()]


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


def _rank(values: dict[int, float], pid: int) -> str:
    """Where pid sits among values, highest first; people on the same score share a place ("joint 2nd")."""
    mine = values[pid]
    place = 1 + sum(1 for v in values.values() if v > mine)
    joint = sum(1 for v in values.values() if v == mine) > 1
    return ("joint " if joint else "") + ordinal(place)
