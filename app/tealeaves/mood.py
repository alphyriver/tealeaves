"""Daily mood check-in (#51): a valence slider and the international PANAS short form, one row a day.

Only today and yesterday can be filled in, because moods recalled days later are unreliable. Check-ins stay on
this server: nothing here is sent out, offered over MCP, or readable by the Grafana role (migration 009).
"""
from __future__ import annotations

from datetime import date, timedelta

# The I-PANAS-SF items (Thompson 2007) in the order the form shows them, which is the board's order.
ITEMS = ("upset", "hostile", "alert", "ashamed", "inspired", "nervous", "determined", "attentive", "afraid", "active")
POSITIVE = ("alert", "inspired", "determined", "attentive", "active")
NEGATIVE = ("upset", "hostile", "ashamed", "nervous", "afraid")
STRIP_DAYS = 56  # the last 8 weeks
SHADES = 5  # a deeper green is a better day


class CheckInError(ValueError):
    """A check-in that can't be saved; the message says what to fix."""


def fillable(today: date) -> tuple[date, date]:
    """The days that can be filled in: today and yesterday."""
    return today, today - timedelta(days=1)


def get(conn, day: date) -> dict | None:
    row = conn.execute(f"SELECT valence, {', '.join(ITEMS)}, note FROM mood_entries WHERE day = %s",
                       (day,)).fetchone()
    if not row:
        return None
    return {"valence": row[0], "items": dict(zip(ITEMS, row[1:11])), "note": row[11]}


def save(conn, day: date, today: date, valence, items: dict, note: str | None) -> None:
    """Store the check-in for day, replacing an earlier one for the same day."""
    if day not in fillable(today):
        raise CheckInError("Only today and yesterday can be filled in.")
    try:
        valence = int(valence)
    except (TypeError, ValueError):
        raise CheckInError("Move the slider to say how the day was.") from None
    if not 0 <= valence <= 100:
        raise CheckInError("Move the slider to say how the day was.")
    scores, missing = {}, []
    for item in ITEMS:
        try:
            v = int(items.get(item))
        except (TypeError, ValueError):
            v = None
        if v is None or not 1 <= v <= 5:
            missing.append(item)
        else:
            scores[item] = v
    if missing:
        names = [m.capitalize() for m in missing]
        listed = names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]
        raise CheckInError(f"Pick a number from 1 to 5 for {listed}.")
    note = (note or "").strip()[:500] or None
    cols = ", ".join(ITEMS)
    conn.execute(
        f"""INSERT INTO mood_entries (day, valence, {cols}, note) VALUES (%s, %s, {', '.join(['%s'] * len(ITEMS))}, %s)
            ON CONFLICT (day) DO UPDATE SET valence = EXCLUDED.valence,
                {', '.join(f'{c} = EXCLUDED.{c}' for c in ITEMS)}, note = EXCLUDED.note, updated_at = now()""",
        (day, valence, *[scores[i] for i in ITEMS], note))


def delete(conn, day: date) -> bool:
    return conn.execute("DELETE FROM mood_entries WHERE day = %s", (day,)).rowcount > 0


def delete_all(conn) -> int:
    return conn.execute("DELETE FROM mood_entries").rowcount


def strip(conn, today: date) -> dict:
    """The last 8 weeks, oldest first: one square a day, shaded by how the day was (darker is better)."""
    start = today - timedelta(days=STRIP_DAYS - 1)
    got = dict(conn.execute("SELECT day, valence FROM mood_entries WHERE day BETWEEN %s AND %s",
                            (start, today)).fetchall())
    days = []
    for i in range(STRIP_DAYS):
        d = start + timedelta(days=i)
        v = got.get(d)
        shade = None if v is None else min(SHADES - 1, v * SHADES // 101)
        days.append({"day": d, "shade": shade,
                     "title": f"{d:%a %-d %b}: " + ("not filled in" if v is None else f"{v} of 100")})
    filled = len(got)
    return {"days": days, "filled": filled,
            "summary": f"{filled} of the last {STRIP_DAYS} days filled in"}


def done_today(conn, today: date) -> bool:
    return conn.execute("SELECT 1 FROM mood_entries WHERE day = %s", (today,)).fetchone() is not None
