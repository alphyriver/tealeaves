"""Your own ratings of the people you talk to (#54): ground truth for the app's readings.

- Closeness: the Inclusion of Other in the Self scale (Aron, Aron & Smollan 1992), one item, seven pairs of
  circles from apart (1) to almost one (7). Asked again every 3 months.
- How you see them: the Ten-Item Personality Inventory (Gosling, Rentfrow & Swann 2003), ten items from 1
  (disagree strongly) to 7 (agree strongly), scored into the Big Five. Half the items are reverse-scored.

Every save adds a row, so earlier ratings stay and changes over time show. Ratings stay on this server: nothing
here is sent out, offered over MCP or readable by the Grafana role (migration 016), and Forget deletes them.
"""
from __future__ import annotations

from datetime import date, datetime

from . import db

IOS_POINTS = 7
IOS_EVERY_DAYS = 91  # about 3 months
RANKS_FROM = 5  # ranks show once this many people have both your TIPI and the app's reading

# The TIPI items in the published order, worded for rating someone else ("I see this person as ...").
TIPI_ITEMS = (
    "Extraverted, enthusiastic",
    "Critical, quarrelsome",
    "Dependable, self-disciplined",
    "Anxious, easily upset",
    "Open to new experiences, complex",
    "Reserved, quiet",
    "Sympathetic, warm",
    "Disorganised, careless",
    "Calm, emotionally stable",
    "Conventional, uncreative",
)
# Trait: (item number of the plain item, item number of the reverse-scored item), counted from 1.
TIPI_KEY = {
    "extraversion": (1, 6),
    "agreeableness": (7, 2),
    "conscientiousness": (3, 8),
    "emotional_stability": (9, 4),
    "openness": (5, 10),
}
TRAITS = ("openness", "conscientiousness", "extraversion", "agreeableness", "emotional_stability")
TRAIT_NAMES = {"openness": "Open to new ideas", "conscientiousness": "Conscientious", "extraversion": "Outgoing",
               "agreeableness": "Agreeable", "emotional_stability": "Even-keeled"}


class RatingError(ValueError):
    """A rating that can't be saved; the message says what to fix."""


def score_tipi(items: list[int]) -> dict[str, float]:
    """The five traits from the ten TIPI answers: the mean of the plain item and the reversed one (8 - answer)."""
    if len(items) != len(TIPI_ITEMS) or any(not 1 <= v <= 7 for v in items):
        raise RatingError("TIPI needs ten answers from 1 to 7.")
    return {t: (items[plain - 1] + 8 - items[rev - 1]) / 2 for t, (plain, rev) in TIPI_KEY.items()}


def model_on_seven(score: float) -> float:
    """The app's 1-5 rating put on TIPI's 1-7 scale, so the two can share a line: 1 stays 1, 5 becomes 7."""
    return score * 1.5 - 0.5


def _answers(raw: list, n: int, top: int) -> list[int] | None:
    out = []
    for v in raw:
        try:
            v = int(v)
        except (TypeError, ValueError):
            return None
        if not 1 <= v <= top:
            return None
        out.append(v)
    return out if len(out) == n else None


def save_closeness(conn, pid: int, value) -> None:
    items = _answers([value], 1, IOS_POINTS)
    if items is None:
        raise RatingError("Pick the pair of circles that fits best.")
    _insert(conn, pid, "ios", items)


def save_tipi(conn, pid: int, answers: list) -> None:
    items = _answers(answers, len(TIPI_ITEMS), 7)
    if items is None:
        missing = [str(i + 1) for i, v in enumerate(answers) if _answers([v], 1, 7) is None]
        if not missing:
            raise RatingError("TIPI needs ten answers from 1 to 7.")
        listed = missing[0] if len(missing) == 1 else ", ".join(missing[:-1]) + " and " + missing[-1]
        raise RatingError(f"Pick a number from 1 to 7 for line{'s' if len(missing) > 1 else ''} {listed}.")
    _insert(conn, pid, "tipi", items)


def _insert(conn, pid: int, instrument: str, items: list[int]) -> None:
    """Raises LookupError for an unknown or forgotten person, and for yourself (#162 rates you, not these)."""
    if pid == db.me_person_id(conn) or not conn.execute("SELECT 1 FROM persons WHERE id = %s AND forgotten_at IS NULL", (pid,)).fetchone():
        raise LookupError(pid)
    conn.execute("INSERT INTO ratings (person_id, instrument, items) VALUES (%s, %s, %s)", (pid, instrument, items))


def history(conn, pid: int, instrument: str) -> list[tuple[list[int], datetime]]:
    """Every rating of one kind for a person, newest first."""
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


def compared(conn) -> dict[int, tuple[dict[str, float], dict[str, float]]]:
    """Everyone with both your latest TIPI and a current reading by the app: {person: (yours, the app's on 1-7)}."""
    rows = conn.execute(
        """SELECT DISTINCT ON (r.person_id) r.person_id, r.items, f.payload
           FROM ratings r JOIN persons p ON p.id = r.person_id AND p.forgotten_at IS NULL
           JOIN LATERAL (SELECT payload FROM findings WHERE kind = 'label' AND person_id = r.person_id
                           AND superseded_by IS NULL ORDER BY created_at DESC LIMIT 1) f ON true
           WHERE r.instrument = 'tipi'
           ORDER BY r.person_id, r.created_at DESC, r.id DESC""").fetchall()
    out = {}
    for pid, items, payload in rows:
        model = model_big_five(payload)
        if model:
            out[pid] = (score_tipi(list(items)), {t: model_on_seven(v) for t, v in model.items()})
    return out


def ranks(conn, pid: int) -> tuple[dict[str, dict], int]:
    """Per trait, where pid ranks among the people compared, by you and by the app, once RANKS_FROM people have
    both for that trait. Also returns how many people have both ratings at all."""
    everyone = compared(conn)
    out = {}
    if pid in everyone:
        for t in TRAITS:
            pool = {p: (y[t], m[t]) for p, (y, m) in everyone.items() if t in m}
            if pid in pool and len(pool) >= RANKS_FROM:
                out[t] = {"n": len(pool),
                          "you": _rank({p: v[0] for p, v in pool.items()}, pid),
                          "app": _rank({p: v[1] for p, v in pool.items()}, pid)}
    return out, len(everyone)


def ios_due(last: datetime | None, today: date) -> bool:
    return last is not None and (today - last.date()).days >= IOS_EVERY_DAYS


def section(conn, pid: int, labels: dict | None, today: date) -> dict:
    """Everything the person page's "How you see them" section shows."""
    ios = history(conn, pid, "ios")
    tipi = history(conn, pid, "tipi")
    model = model_big_five(labels)
    yours = score_tipi(tipi[0][0]) if tipi else None
    rk, n_compared = ranks(conn, pid) if yours else ({}, len(compared(conn)))
    rows = []
    for t in TRAITS:
        if yours is None and t not in model:
            continue
        rows.append({"key": t, "name": TRAIT_NAMES[t],
                     "you": yours[t] if yours else None,
                     "app": model_on_seven(model[t]) if t in model else None,
                     "rank": rk.get(t)})
    return {
        "closeness": ios[0][0][0] if ios else None, "closeness_at": ios[0][1] if ios else None,
        "closeness_before": [(items[0], at) for items, at in ios[1:6]],
        "closeness_due": ios_due(ios[0][1] if ios else None, today),
        "tipi": tipi[0][0] if tipi else None, "tipi_at": tipi[0][1] if tipi else None,
        "tipi_times": len(tipi), "rows": rows, "has_model": bool(model),
        "compared": n_compared, "ranks_from": RANKS_FROM,
    }
