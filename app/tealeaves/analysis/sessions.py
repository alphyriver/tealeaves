"""Split each chat into sessions on a time gap (default 3 hours).

Sessions are matched to existing rows by their first message, so a rebuild keeps the ids (and the
summaries) of sessions that did not change; a session whose messages changed gets a new content_hash,
which makes its summary rerun.
"""
from __future__ import annotations

import hashlib
import logging
from datetime import timedelta

log = logging.getLogger(__name__)


def build_sessions(conn, chat_id: int, gap_hours: float) -> dict:
    rows = conn.execute(
        """SELECT id, sent_at, sender_person_id, is_me, coalesce(extract(epoch FROM edited_at), 0)
           FROM messages WHERE chat_id = %s AND coalesce(media_type, '') <> 'service'
           ORDER BY sent_at, id""",
        (chat_id,),
    ).fetchall()
    gap = timedelta(hours=gap_hours)
    groups: list[list[tuple]] = []
    for r in rows:
        if not groups or r[1] - groups[-1][-1][1] > gap:
            groups.append([r])
        else:
            groups[-1].append(r)

    existing = {fm: (sid, h) for sid, fm, h in conn.execute(
        "SELECT id, first_message_id, content_hash FROM sessions WHERE chat_id = %s", (chat_id,)).fetchall()}
    keep: set[int] = set()
    created = changed = 0
    for g in groups:
        first, last = g[0], g[-1]
        h = hashlib.sha1("|".join(f"{m[0]}:{m[4]}" for m in g).encode()).hexdigest()
        if first[0] in existing:
            sid, old_h = existing[first[0]]
            keep.add(sid)
            if old_h != h:
                conn.execute(
                    """UPDATE sessions SET ended_at = %s, last_message_id = %s, message_count = %s,
                              content_hash = %s WHERE id = %s""",
                    (last[1], last[0], len(g), h, sid),
                )
                # The summary reruns for the new content; its embedding is made again from that.
                conn.execute("DELETE FROM embeddings WHERE scope = 'session' AND ref_id = %s", (sid,))
                changed += 1
        else:
            sid = conn.execute(
                """INSERT INTO sessions (chat_id, started_at, ended_at, first_message_id, last_message_id,
                                         message_count, initiator_person_id, initiator_is_me, gap_hours, content_hash)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id""",
                (chat_id, first[1], last[1], first[0], last[0], len(g), first[2], first[3], gap_hours, h),
            ).fetchone()[0]
            keep.add(sid)
            created += 1
    stale = [sid for sid, _ in existing.values() if sid not in keep]
    if stale:
        # Embeddings point at sessions without a foreign key, so they don't cascade.
        conn.execute("DELETE FROM embeddings WHERE scope = 'session' AND ref_id = ANY(%s)", (stale,))
        conn.execute("DELETE FROM sessions WHERE id = ANY(%s)", (stale,))
    return {"chat_id": chat_id, "sessions": len(groups), "created": created, "changed": changed,
            "removed": len(stale)}


# A session's messages: the chat's messages between its first and last, without service messages. Every reader of a
# conversation's messages uses this, so they agree on what a conversation holds.
SESSION_MESSAGES = """FROM sessions s JOIN messages m ON m.chat_id = s.chat_id
                AND m.sent_at BETWEEN s.started_at AND s.ended_at
           LEFT JOIN persons p ON p.id = m.sender_person_id
           WHERE s.id = %s AND coalesce(m.media_type, '') <> 'service'"""


def session_messages(conn, session_id: int, limit: int | None = None) -> list[tuple]:
    """(message id, sent_at, sender_person_id, is_me, body, display_name) for a session, in order."""
    q = ("SELECT m.id, m.sent_at, m.sender_person_id, m.is_me, m.body, p.display_name, m.media_type "
         + SESSION_MESSAGES + " ORDER BY m.sent_at, m.id")
    rows = conn.execute(q, (session_id,)).fetchall()
    if limit and len(rows) > limit:
        # Keep the start and the end of very long sessions.
        half = limit // 2
        rows = rows[:half] + rows[-half:]
    return rows
