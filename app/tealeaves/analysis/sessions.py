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
    if conn.execute("SELECT EXISTS (SELECT 1 FROM sessions WHERE chat_id = %s)", (chat_id,)).fetchone()[0]:
        from .. import chats  # here: it reads this module while it loads
        chats.hold_words(conn)  # what changes below changes the index of words too. Before it reads what it goes by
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
                              content_hash = %s, summary_failed_at = NULL WHERE id = %s""",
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


def made_anew(conn, ids: list[int]) -> list[int]:
    """Each of these conversations again, with an id of its own, and nothing that was read of it: for when who wrote the
    messages changed, and not what they say. It keeps its passages and their vectors (#721), which hold what was written and
    nobody's name: the search model would take hours to read the same text again. Returns the new ids. The caller holds the
    words (chats.hold_words) and takes care of the embeddings of summaries, as for any conversation that goes."""
    conn.execute("UPDATE sessions SET first_message_id = -first_message_id WHERE id = ANY(%s)", (ids,))  # only one may start there
    pairs = conn.execute(
        """WITH made AS (
               INSERT INTO sessions (chat_id, started_at, ended_at, first_message_id, last_message_id, message_count,
                                     initiator_person_id, initiator_is_me, gap_hours, content_hash)
               SELECT s.chat_id, s.started_at, s.ended_at, m.id, s.last_message_id, s.message_count, m.sender_person_id, m.is_me,
                      s.gap_hours, s.content_hash
               FROM sessions s JOIN messages m ON m.id = -s.first_message_id WHERE s.id = ANY(%s) RETURNING id, chat_id, first_message_id)
           SELECT s.id, made.id FROM made JOIN sessions s ON s.chat_id = made.chat_id AND s.first_message_id = -made.first_message_id""",
        (ids,)).fetchall()
    old, new = [a for a, _ in pairs], [b for _, b in pairs]
    for table in ("passages", "passage_sessions"):
        conn.execute(f"UPDATE {table} t SET session_id = u.new FROM unnest(%s::bigint[], %s::bigint[]) u(old, new) WHERE t.session_id = u.old",
                     (old, new))
    conn.execute("DELETE FROM sessions WHERE id = ANY(%s)", (ids,))
    return new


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
    return ends(conn.execute(q, (session_id,)).fetchall(), limit)


def ends(rows: list, limit: int | None) -> list:
    """The start and the end of a very long session's messages: at most limit of them, the middle left out."""
    if limit and len(rows) > limit:
        half = limit // 2
        return rows[:half] + rows[-half:]
    return rows


# ---------- how much of a conversation a model read (#282) ----------

def read_counts(original: int, selected: int, sent: int, cut: bool = False) -> dict:
    """What a model call read of one conversation, kept on what it found (input_ref.read): its messages, those left
    by the job's own limit, and those sent once they fit the model's window. cut: a message's text was cut too."""
    return {"original": original, "selected": selected, "sent": sent, **({"cut": True} if cut else {})}


def in_part(read: dict) -> bool:
    return read["sent"] < read["original"] or bool(read.get("cut"))


def read_totals(reads: list[dict]) -> dict:
    """read_counts() of every conversation a job read, added up for its run's result."""
    return {"conversations": len(reads), "in_part": sum(map(in_part, reads)),
            **{k: sum(r[k] for r in reads) for k in ("original", "selected", "sent")}}


# What the model read of the conversation behind a summary f of session s, as read_counts() gives it. Summaries from
# before the counts were kept hold the ids of the messages sent, which say the same while the conversation is as it was
# then: messages that came in since weren't left out of the middle.
SUMMARY_READ = """jsonb_build_object(
    'original', coalesce(f.input_ref->'read'->'original', to_jsonb(CASE
        WHEN f.input_ref->>'content_hash' = s.content_hash THEN s.message_count
        ELSE jsonb_array_length(f.input_ref->'message_ids') END)),
    'sent', coalesce(f.input_ref->'read'->'sent', to_jsonb(jsonb_array_length(f.input_ref->'message_ids'))),
    'cut', f.input_ref->'read'->'cut')"""
