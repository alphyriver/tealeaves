"""Forgetting a person: delete everything about them, and keep them out of later imports.

What goes:
- their direct chats, deleted as the Chats page's Delete does (messages from both sides, conversations,
  summaries, embeddings, rollups), each leaving a stub marked "forgotten" so imports skip it;
- their messages in group chats, with those messages' scores, reactions and embeddings, and the group
  conversations' summaries and embeddings (they read those messages); the group's conversations are
  rebuilt from what is left;
- questions asked about them, and questions whose answers read a conversation they were in;
- their profile picture, findings, the follow-ups you saved with them, rollups, pseudonyms, annotations, graph edges, chat memberships and
  waiting jobs about them;
- the error text that runs and jobs kept from model servers before 0.13.0, whoever they were about, which the page has
  cleared before it calls forget() (model_errors.clear_stored);
- check items that show them or a group conversation they wrote in, and the requests on the Requests page made from
  their conversations or showing their stand-in, waiting or decided (outbound.purge_previews, #275). The outbound
  log keeps only a hash, counts and size of what was sent.

What stays: a tombstone person row ("Forgotten person", excluded, forgotten_at set) and their handles,
rewritten to suppression_key() hashes. An import that meets one of their ids resolves it to the
tombstone, and importers.common.write_chats then leaves their messages and their direct chats out. The
hash needs the original id to match, so the tombstone itself names nobody.

Also kept: a keyed hash of each of their name forms (forgotten_name_hashes), with no link to the tombstone or to
anyone, keyed with a key derived from pseudonym.key. It is read only by the name model's training, to leave their
mentions in other people's messages out of what it learns instead of teaching their names as ordinary words
(#255). Without pseudonym.key nothing is kept.

A trained name model still holds what it learned from their names until it is trained again; the privacy gate's
name model check counts the people forgotten since it was trained (gate.forgotten_since, #255).
"""
from __future__ import annotations

import hashlib

from psycopg.types.json import Jsonb

from .. import ask, chats, db, jobs, photos
from . import outbound

PREFIX = "forgotten:"


def suppression_key(platform: str, platform_user_id: str) -> str:
    return PREFIX + hashlib.sha256(f"{platform}:{platform_user_id}".encode()).hexdigest()


def forgotten_ids(conn) -> set[int]:
    return {r[0] for r in conn.execute("SELECT id FROM persons WHERE forgotten_at IS NOT NULL")}


def forget(conn, pid: int) -> dict:
    """Forget person pid. Raises LookupError for an unknown person and ValueError for yourself.

    The caller removes their VictoriaMetrics series after commit (metrics.push.forget_people) and shows what it returns:
    what is left to do where that failed.
    """
    if pid == db.me_person_id(conn):
        raise ValueError("you can't forget yourself")
    if not conn.execute("SELECT 1 FROM persons WHERE id = %s", (pid,)).fetchone():
        raise LookupError(pid)

    direct = [r[0] for r in conn.execute(
        "SELECT id FROM chats WHERE counterpart_person_id = %s AND deleted_at IS NULL", (pid,))]
    # The conversations they were in, for the questions whose answers read them (#68), deleted below.
    their_sessions = [r[0] for r in conn.execute(
        """SELECT s.id FROM sessions s WHERE s.chat_id = ANY(%s) OR EXISTS (
             SELECT 1 FROM messages m WHERE m.chat_id = s.chat_id AND m.sender_person_id = %s
               AND m.sent_at BETWEEN s.started_at AND s.ended_at)""", (direct, pid))]
    # The requests on the Requests page made from their conversations or showing their stand-in, waiting or decided
    # (#275). First, while their pseudonyms are still there to recognise them.
    outbound.purge_previews(conn, [pid], their_sessions)
    deleted_messages = 0
    for chat_id in direct:
        deleted_messages += chats.delete(conn, chat_id, keep_out=True, delete_people=False,
                                         reason="forgotten")["messages"]

    # Their messages in group chats. The conversations those messages sat in are summarised from them,
    # so their summaries and embeddings go too; post_import rebuilds the conversations from what is left.
    groups = [r[0] for r in conn.execute(
        "SELECT DISTINCT chat_id FROM messages WHERE sender_person_id = %s", (pid,))]
    if groups:
        conn.execute(
            """DELETE FROM embeddings WHERE scope = 'message'
                 AND ref_id IN (SELECT id FROM messages WHERE sender_person_id = %s)""", (pid,))
        conn.execute(
            """DELETE FROM embeddings WHERE scope = 'session'
                 AND ref_id IN (SELECT id FROM sessions WHERE chat_id = ANY(%s))""", (groups,))
        conn.execute(
            """DELETE FROM findings WHERE chat_id = ANY(%(g)s)
                 OR session_id IN (SELECT id FROM sessions WHERE chat_id = ANY(%(g)s))""", {"g": groups})
        deleted_messages += conn.execute(
            "DELETE FROM messages WHERE sender_person_id = %s", (pid,)).rowcount
        jobs.enqueue(conn, "post_import", {"chat_ids": sorted(groups), "reason": "forget"}, priority=10)

    for sql in ("DELETE FROM findings WHERE person_id = %(p)s",
                "DELETE FROM follow_ups WHERE person_id = %(p)s",  # what you decided about theirs (#289)
                "DELETE FROM person_merges WHERE person_id = %(p)s",  # the names they were merged from (#406)
                "DELETE FROM check_items WHERE %(p)s = ANY(person_ids)",  # pairs and labels that show them (#50)
                # and those of a group conversation with their messages in it (#275)
                "DELETE FROM check_items WHERE session_id = ANY(%(s)s)",
                "DELETE FROM metric_rollups WHERE person_id = %(p)s",
                "DELETE FROM metric_rollups_history WHERE person_id = %(p)s",
                "DELETE FROM pseudonyms WHERE person_id = %(p)s",
                # an account of yours that you forget as a person (#548)
                """DELETE FROM own_names o USING handles h WHERE h.person_id = %(p)s AND h.platform = 'telegram'
                     AND h.platform_user_id = 'user' || o.user_id""",
                "DELETE FROM annotations WHERE person_id = %(p)s",
                "DELETE FROM edges WHERE person_a = %(p)s OR person_b = %(p)s",
                "DELETE FROM reactions WHERE person_id = %(p)s",
                "DELETE FROM chat_members WHERE person_id = %(p)s",
                "UPDATE chats SET counterpart_person_id = NULL WHERE counterpart_person_id = %(p)s",
                "UPDATE sessions SET initiator_person_id = NULL WHERE initiator_person_id = %(p)s",
                """DELETE FROM jobs WHERE scope->>'person_id' = %(ps)s
                     AND status IN ('pending', 'awaiting_approval', 'waiting_budget', 'waiting_gate', 'failed')"""):
        conn.execute(sql, {"p": pid, "ps": str(pid), "s": their_sessions})

    # Their name forms, hashed and linked to nobody, before the names go: a later training run of the name model
    # leaves their mentions in other people's messages out of what it learns, instead of teaching their names as
    # ordinary words (#255).
    from .names_train import forget_names
    display, nicks, gone = conn.execute(
        "SELECT display_name, nicknames, forgotten_at IS NOT NULL FROM persons WHERE id = %s", (pid,)).fetchone()
    usernames = [r[0] for r in conn.execute(
        "SELECT username FROM handles WHERE person_id = %s AND username IS NOT NULL", (pid,))]
    names_kept = 0 if gone else forget_names(conn, display, nicks, usernames)

    # Handles become hashes: enough to recognise them in a later import, not enough to name them.
    for hid, platform, uid in conn.execute(
            "SELECT id, platform, platform_user_id FROM handles WHERE person_id = %s", (pid,)).fetchall():
        if not uid.startswith(PREFIX):
            conn.execute(
                "UPDATE handles SET platform_user_id = %s, username = NULL, phone_hash = NULL WHERE id = %s",
                (suppression_key(platform, uid), hid))

    conn.execute(
        """UPDATE persons SET display_name = 'Forgotten person', nicknames = '{}', notes = NULL,
                  relationship_tag = NULL, tracked = false, excluded = true, forgotten_at = now()
           WHERE id = %s""", (pid,))
    # An import's report lists the ids of people with one name (#404): beside a namesake's, theirs would say who they were.
    # After the row's update, which waits for an import that is writing one (common.same_name).
    for iid, same in conn.execute("SELECT id, report->'same_name' FROM imports WHERE report->'same_name' @> %s",
                                  (Jsonb([[pid]]),)).fetchall():
        left = [ids for group in same if len(ids := [i for i in group if i != pid]) > 1]
        conn.execute("UPDATE imports SET report = jsonb_set(report, '{same_name}', %s) WHERE id = %s", (Jsonb(left), iid))
    # Their row stays, as the tombstone, so nothing cascades to the picture. After the row's update, which waits for
    # a pull that is saving one right now (photos.save).
    photos.delete(conn, pid)
    # Questions about them, and those whose answers read conversations they were in (#68). Last, so an answer that a
    # running job saves meanwhile (it locks the summaries it read) is found too.
    ask.forget_person(conn, pid, their_sessions)
    jobs.enqueue(conn, "rollups", {}, priority=30)
    return {"chats": len(direct), "messages": deleted_messages, "groups": len(groups), "name_hashes": names_kept}
