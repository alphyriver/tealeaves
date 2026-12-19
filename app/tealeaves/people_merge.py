"""Merging two people who are the same person.

The usual case: an HTML export names senders only by display name (handle "name:<display name>"), so the
same contact arriving through the Telegram pull or a JSON export (a numeric id) becomes a second person.
Merging moves everything from one person onto the other and deletes the emptied one.

What moves: their handles (so later imports from either source land on the kept person), messages, chats,
group memberships, conversation summaries, life events and pseudonyms (both names stay anonymised).
What is rebuilt: the profile made from summaries (topics, labels, open loops) and the counted figures, since
both were worked out for each person separately. The other person's VictoriaMetrics series are the caller's
to delete, after commit.
"""
from __future__ import annotations

from . import db, jobs

# Findings worked out over all of one person's summaries: deleted for the person who goes, then made again
# for the person kept. Summaries belong to one conversation each and simply move.
_REBUILT = ("topic", "label", "open_loop")
_REBUILD_JOBS = ("open_loops", "topics", "person_labels")


def _person(conn, pid: int):
    return conn.execute(
        """SELECT id, display_name, nicknames, notes, relationship_tag, tracked, excluded, forgotten_at
           FROM persons WHERE id = %s""", (pid,)).fetchone()


def has_platform_id(conn, pid: int) -> bool:
    """Whether a pull or JSON export knows this person by id, not only by a display name from an HTML export."""
    return bool(conn.execute(
        "SELECT 1 FROM handles WHERE person_id = %s AND platform_user_id NOT LIKE 'name:%%' LIMIT 1", (pid,)).fetchone())


def which_stays(conn, a: int, b: int) -> tuple[int, int]:
    """(kept, merged in): the person known by a platform id stays, so later pulls keep landing on them;
    otherwise the one seen first."""
    ida, idb = has_platform_id(conn, a), has_platform_id(conn, b)
    if ida != idb:
        return (a, b) if ida else (b, a)
    return (min(a, b), max(a, b))


def preview(conn, a: int, b: int) -> dict | None:
    """What merge() would do, for the confirmation page; None if either person can't be merged."""
    me = db.me_person_id(conn)
    if a == b or me in (a, b):
        return None
    rows = {pid: _person(conn, pid) for pid in (a, b)}
    if any(r is None or r[7] is not None for r in rows.values()):
        return None
    keep, gone = which_stays(conn, a, b)

    def about(pid):
        msgs, chats = conn.execute(
            """SELECT count(*), count(DISTINCT chat_id) FROM messages
               WHERE sender_person_id = %(p)s OR chat_id IN (SELECT id FROM chats WHERE counterpart_person_id = %(p)s)""",
            {"p": pid}).fetchone()
        r = rows[pid]
        return {"id": pid, "name": r[1], "messages": msgs, "chats": chats, "tracked": r[5], "excluded": r[6],
                "nicknames": r[2] or [], "by_id": has_platform_id(conn, pid)}

    return {"keep": about(keep), "gone": about(gone),
            "rebuild": rows[keep][5] or rows[gone][5]}


def merge(conn, keep: int, gone: int, name: str | None = None) -> dict:
    """Move everything from person gone onto person keep and delete gone. name, if given, must be one of the
    two names and becomes the kept person's name; the other name is kept as a nickname. Raises LookupError
    when either person is missing or forgotten, ValueError for yourself or the same person twice."""
    me = db.me_person_id(conn)
    if keep == gone or me in (keep, gone):
        raise ValueError("pick two different people, neither of them you")
    k, g = _person(conn, keep), _person(conn, gone)
    if k is None or g is None or k[7] is not None or g[7] is not None:
        raise LookupError((keep, gone))
    if name not in (None, k[1], g[1]):
        raise ValueError("the name must be one of the two")
    p = {"k": keep, "g": gone}

    moved = conn.execute("UPDATE messages SET sender_person_id = %(k)s WHERE sender_person_id = %(g)s", p).rowcount
    conn.execute(
        """INSERT INTO chat_members (chat_id, person_id, first_seen, last_seen)
           SELECT chat_id, %(k)s, first_seen, last_seen FROM chat_members WHERE person_id = %(g)s
           ON CONFLICT (chat_id, person_id) DO UPDATE SET
               first_seen = LEAST(chat_members.first_seen, EXCLUDED.first_seen),
               last_seen = GREATEST(chat_members.last_seen, EXCLUDED.last_seen)""", p)
    conn.execute("DELETE FROM findings WHERE person_id = %(g)s AND kind = ANY(%(r)s)", p | {"r": list(_REBUILT)})
    for sql in ("UPDATE handles SET person_id = %(k)s WHERE person_id = %(g)s",
                "UPDATE chats SET counterpart_person_id = %(k)s WHERE counterpart_person_id = %(g)s",
                "DELETE FROM chat_members WHERE person_id = %(g)s",
                "UPDATE sessions SET initiator_person_id = %(k)s WHERE initiator_person_id = %(g)s",
                "UPDATE findings SET person_id = %(k)s WHERE person_id = %(g)s",
                "UPDATE reactions SET person_id = %(k)s WHERE person_id = %(g)s",
                "UPDATE annotations SET person_id = %(k)s WHERE person_id = %(g)s",
                "UPDATE pseudonyms SET person_id = %(k)s WHERE person_id = %(g)s",
                "DELETE FROM metric_rollups WHERE person_id IN (%(k)s, %(g)s)",
                "DELETE FROM metric_rollups_history WHERE person_id = %(g)s",
                "DELETE FROM edges WHERE person_a = %(g)s OR person_b = %(g)s",
                """DELETE FROM jobs WHERE scope->>'person_id' = %(gs)s
                     AND status IN ('pending', 'awaiting_approval', 'waiting_budget', 'failed')"""):
        conn.execute(sql, p | {"gs": str(gone)})

    kept_name = name or k[1]
    other = g[1] if kept_name == k[1] else k[1]
    nicknames = list(dict.fromkeys([*(k[2] or []), *(g[2] or []), *([other] if other != kept_name else [])]))
    notes = "\n\n".join(n for n in (k[3], g[3]) if n) or None
    excluded = bool(k[6] or g[6])
    tracked = bool(k[5] or g[5]) and not excluded
    conn.execute(
        """UPDATE persons SET display_name = %s, nicknames = %s, notes = %s,
                  relationship_tag = coalesce(relationship_tag, %s), tracked = %s, excluded = %s
           WHERE id = %s""", (kept_name, nicknames, notes, g[4], tracked, excluded, keep))
    conn.execute("DELETE FROM persons WHERE id = %s", (gone,))

    if tracked:
        for t in _REBUILD_JOBS:
            jobs.enqueue(conn, t, {"person_id": keep}, priority=60)
    jobs.enqueue(conn, "rollups", {}, priority=30)
    return {"kept": keep, "gone": gone, "messages": moved, "name": kept_name, "rebuild": tracked}
