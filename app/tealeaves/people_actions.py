"""Track, stop tracking, keep out and include again: for one person from their page, or for everyone selected on
People (#227).

Each action says the state it wants instead of switching the one it finds, so pressing twice, or acting on a list that
changed since it was drawn, never undoes anything. You and forgotten people are never touched. What the page then says,
and its Undo, are worked out from the people as they are, so neither can claim something that isn't so.
"""
from __future__ import annotations

from . import config as cfg
from . import chats, db, jobs, photos, readiness, search_index

MOST = 500  # people an action takes at once: their ids travel in the address of the page that says what happened
UNDO = {"track": "untrack", "untrack": "track", "exclude": "include", "include": "exclude"}
# action: (the flags it sets, who it leaves as they are because they have that state already)
SETS = {"track": ("tracked = true", lambda tracked, excluded: tracked),
        "untrack": ("tracked = false", lambda tracked, excluded: not tracked),
        "exclude": ("tracked = false, excluded = true", lambda tracked, excluded: excluded),
        "include": ("excluded = false", lambda tracked, excluded: not excluded)}


def act(conn, action: str, ids) -> dict:
    """Do action for these people, in the caller's transaction, so for all of them or none. Returns the ids it changed,
    which of those were tracked before (for Undo), and how many it left as they are: already in that state, kept out
    (someone kept out can't be tracked until they are included again), or no longer here (merged, forgotten or you)."""
    sets, has = SETS[action]
    ids = sorted(set(ids))
    if action in ("exclude", "include"):
        chats.hold_words(conn)
    rows = conn.execute(
        """SELECT id, tracked, excluded FROM persons
           WHERE id = ANY(%s) AND forgotten_at IS NULL AND id IS DISTINCT FROM %s ORDER BY id FOR NO KEY UPDATE""",
        (ids, db.me_person_id(conn))).fetchall()
    out = [r for r in rows if action == "track" and r[2]]
    same = [r for r in rows if r not in out and has(r[1], r[2])]
    changed = [r for r in rows if r not in out and r not in same]
    done = [r[0] for r in changed]
    if done:
        conn.execute(f"UPDATE persons SET {sets} WHERE id = ANY(%s)", (done,))
        for pid, tracked, _ in changed:
            if action == "track" or (action == "include" and tracked):
                jobs.enqueue(conn, "track_changed", {"person_id": pid}, priority=15)
            if action == "exclude":
                photos.delete(conn, pid)
        jobs.enqueue(conn, "rollups", {}, priority=30)
        if action in ("exclude", "include"):  # their words are out by a trigger; the rest of those groups, or theirs, go in again
            search_index.queue(conn)
    return {"changed": done, "tracked": [r[0] for r in changed if r[1]], "same": len(same), "out": len(out),
            "missing": len(ids) - len(rows)}


def undo(conn, action: str, ids, tracked) -> dict:
    """Take action back for these people; tracked are those to track again after they were kept out."""
    res = act(conn, UNDO[action], ids)
    if action == "exclude" and tracked:
        act(conn, "track", set(tracked) & set(ids))
    return res


def _people(n: int) -> str:
    return "1 person" if n == 1 else f"{n:,} people"


def _is(n: int) -> str:
    return "is" if n == 1 else "are"


def _have_direct_chat(conn, ids) -> int:
    """How many of these people have a one-to-one chat that is analysed: what their summaries are written from."""
    return conn.execute(
        """SELECT count(DISTINCT counterpart_person_id) FROM chats
           WHERE counterpart_person_id = ANY(%s) AND kind = 'direct' AND skipped_reason IS NULL AND NOT excluded
             AND deleted_at IS NULL""", (list(ids),)).fetchone()[0]


def _what_next(conn, c: cfg.Config, action: str, ids) -> str:
    """What follows from the action, in a sentence or two."""
    n = len(ids)
    tracked_only = c.get("analysis.tracked_only_llm", True)
    if action == "track":
        direct = _have_direct_chat(conn, ids)
        if not direct:
            return ("Summaries are written from one-to-one chats, and you have none with "
                    f"{'them' if n == 1 else 'any of them'} yet.")
        if direct < n:
            return f"Summaries are queued for the {'one' if direct == 1 else f'{direct:,}'} you have a one-to-one chat with."
        return "Summaries of your conversations with them are queued."
    if action == "untrack":
        return ("No more summaries are written for them, and those still queued are skipped. What was already written "
                "stays." if tracked_only else
                "Summaries are still written for them, because Settings has summaries on for everyone.")
    if action == "exclude":
        return ("They are left out of every count and analysis and never sent anywhere. Their messages stay stored, "
                "and you can include them again at any time." + f" {readiness.figures('')}".rstrip()
                + (" Any profile picture of them is deleted. Undo doesn't bring it back, but the next Telegram pull "
                   "does for anyone you track again." if photos.on(c) else ""))
    return readiness.figures("They are counted again from the next figures on.")


STATE = {"track": "tracked AND NOT excluded", "untrack": "NOT tracked", "exclude": "excluded",
         "include": "NOT excluded"}
SAYS = {"track": "Tracked", "untrack": "Stopped tracking", "exclude": "Kept out", "include": "Included again:"}


def _left(same: int, out: int, missing: int, action: str) -> list[str]:
    """One sentence for each group of people the action left as they are."""
    already = {"track": "already tracked", "untrack": "not tracked", "exclude": "already kept out",
               "include": "not kept out"}[action]
    said = []
    if same:
        said.append(f"{_people(same)} {'was' if same == 1 else 'were'} {already}.")
    if out:
        said.append(f"{_people(out)} {_is(out)} kept out, so {_is(out)} not tracked. Include them again first.")
    if missing:
        said.append(f"{_people(missing)} {_is(missing)} no longer here.")
    return said


def note(conn, c: cfg.Config, done: str, ids, tracked=(), same: int = 0, out: int = 0, missing: int = 0) -> dict | None:
    """What the page says after an action: {"says", "people" (the first three), "more", "next", "left", "undo"}. Only
    people who are in that state now are named, so an old address never says something that has since been undone.
    None when there is nothing to say."""
    if done in PLAIN:
        return {"says": PLAIN[done], "people": [], "more": 0, "next": "", "left": [], "undo": None, "acted": False}
    if done == "merge":
        row = conn.execute("SELECT id, display_name FROM persons WHERE id = ANY(%s) AND forgotten_at IS NULL",
                           (list(ids),)).fetchone()
        return row and {"says": "Merged into", "people": [{"id": row[0], "name": row[1]}], "more": 0,
                        "next": readiness.figures("Figures are counted again."), "left": [], "undo": None, "acted": True}
    if done not in SETS:
        return None
    rows = conn.execute(
        f"""SELECT id, display_name FROM persons WHERE id = ANY(%s) AND forgotten_at IS NULL AND {STATE[done]}
              AND id IS DISTINCT FROM %s ORDER BY lower(display_name), id""",
        (list(ids), db.me_person_id(conn))).fetchall()
    left = _left(same, out, missing, done)
    if not rows:
        return {"says": "Nothing changed.", "people": [], "more": 0, "next": "", "left": left, "undo": None,
                "acted": True} if left and not ids else None
    now = [r[0] for r in rows]
    return {"says": SAYS[done], "people": [{"id": r[0], "name": r[1]} for r in rows[:3]], "more": len(rows) - 3
            if len(rows) > 3 else 0, "next": _what_next(conn, c, done, now), "left": left, "acted": True,
            "undo": {"action": done, "ids": now, "tracked": [p for p in tracked if p in set(now)]}}


PLAIN = {"nobody": "Nobody was selected, so nothing changed.",
         "many": f"Nothing changed: an action takes up to {MOST} people at once.",
         "few": "Nothing was merged. Merging takes at least two people who are still here."}
