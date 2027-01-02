"""Keeping a chat out, letting it back in, and deleting one.

Keeping a chat out (excluded, in the database) leaves its messages stored and out of analysis, and imports skip it.
Deleting a chat removes its messages, everything derived from them, and the people found nowhere else.

The usual reason is a chat stored twice, once from an uploaded export and once from the Telegram pull.
An HTML export names senders only by display name, so it creates its own person for the contact, and
deleting the uploaded copy should take that duplicate person with it.

With keep_out, a stub of the chat stays behind: its platform id and kind, nothing that names anyone, and
deleted_at set. Importers skip a chat whose stub exists (importers.common.gone). Without keep_out, a
later pull or upload brings the chat back.
"""
from __future__ import annotations

import psycopg

from . import ask, chat_accounts, checks, db, eligible, jobs, search_history, search_index
from .analysis import classifier
from .mcp_server import tokens
from .privacy import outbound

# Jobs that are not running yet; a job that is already running finishes or fails on its own.
_WAITING = ("pending", "awaiting_approval", "waiting_budget", "waiting_gate", "failed")

# Why an import leaves a chat out by its kind (chats.skipped_reason); a group over the limit says group_size>N.
LEFT_OUT = ("channel", "bot", "saved_messages")


# How long a page waits for an import that is storing a chat, which can take minutes for a very long one.
PAGE_WAITS_S = 20
BUSY = "An import is storing a long chat right now, so nothing was deleted. Try again in a few minutes."


NOT_MERGED = "An import is storing a long chat right now, so nothing was merged. Try again in a few minutes."


class Busy(RuntimeError):
    """An import held a lock for longer than a page waits. The transaction can only be rolled back."""


def _lock(conn, name: str, shared: bool = False, wait_s: int | None = None) -> None:
    """An advisory lock until the transaction ends. wait_s: raise Busy after that long, instead of waiting for good."""
    if wait_s is not None:
        before = conn.execute("SELECT current_setting('lock_timeout')").fetchone()[0]
        conn.execute("SELECT set_config('lock_timeout', %s, true)", (f"{wait_s}s",))
    try:
        conn.execute(f"SELECT pg_advisory_xact_lock{'_shared' if shared else ''}(hashtextextended(%s, 0))", (name,))
    except psycopg.errors.LockNotAvailable as e:
        raise Busy(BUSY) from e
    if wait_s is not None:
        conn.execute("SELECT set_config('lock_timeout', %s, true)", (before,))


# Everyone takes these in one order, so that nobody waits in a circle: hold_people, then hold, then hold_words, then any row.
# An import and the choices for chats hold rows before the last one: see hold_words.

def hold_people(conn, alone: bool = False, wait_s: int | None = None) -> None:
    """Keep anyone from being forgotten until the transaction ends. What stores something about people takes this before it
    reads who is forgotten: an import for each chat and at its end, Telegram's chat list for each row, and the choices on
    the Chats page. Forget, a chat's delete and a merge take it alone, so they wait for one chat of a running import at
    most, and what comes after them finds the person or the chat gone."""
    _lock(conn, "tealeaves.people", shared=not alone, wait_s=wait_s)


def hold(conn, platform: str, platform_chat_id: str, wait_s: int | None = None) -> None:
    """Wait until nobody else imports, deletes or forgets this chat, and keep them waiting until the transaction ends. An
    import that is in the middle of the chat would otherwise bring back what was just deleted. Every account's chat with the
    same Telegram id is held together, as an import looks at all of them (chat_accounts.place)."""
    _lock(conn, f"tealeaves.chat:{platform}:{chat_accounts.telegram_id(platform_chat_id)}", wait_s=wait_s)


def hold_words(conn) -> None:
    """Hold the index of the words in messages (#295, migration 065) until the transaction ends. What takes something out of it
    calls this before it locks any row and before it queues a job, or could wait in a circle with someone who does the same.

    Two hold rows by then. An import that brings edits takes it by a trigger as each chat ends, or everyone would wait while it
    stores a long one, and takes it as the last of all when a chat of it counts no more. So nobody who has it may wait for a row
    that an import holds: Forget, a chat's delete, a merge and an account that becomes yours are alone with hold_people, and
    Keep out, Include and Track wait for a person's row, of which an import only uses the key (FOR KEY SHARE), so it may lock none (#709). A choice for
    chats waits for the rows of all of them first (hold_rows), which only an import and those four change."""
    conn.execute("SELECT search_index_hold()")


def hold_rows(conn, chat_ids) -> None:
    """Hold these chats' rows, in one order, until the transaction ends: all of them before the first is changed, so that
    none is waited for with the index of words held. An import holds the row of the chat it is storing."""
    conn.execute("SELECT 1 FROM chats WHERE id = ANY(%s) ORDER BY id FOR NO KEY UPDATE", (list(chat_ids),))


def requeue(conn, chat_ids: list[int], classify: bool = False) -> None:
    """After chats are kept out or let back in, the figures are counted again. For a direct chat its person's open
    loops, topics and labels are worked out again too, from the chats that count now (#237): through their summaries,
    which queue those jobs when they end. Once for all of them, so that the jobs are queued in the order everyone has."""
    hold_words(conn)
    people = [r[0] for r in conn.execute(
        """SELECT DISTINCT counterpart_person_id FROM chats
           WHERE id = ANY(%s) AND kind = 'direct' AND counterpart_person_id IS NOT NULL
             AND counterpart_person_id IS DISTINCT FROM %s ORDER BY 1""", (chat_ids, db.me_person_id(conn)))]
    for pid in people:
        jobs.enqueue(conn, "track_changed", {"person_id": pid}, priority=15)
    if classify:
        jobs.enqueue(conn, "classify", {}, priority=20)  # kept out before its messages had a mood (#599)
    jobs.enqueue(conn, "rollups", {}, priority=30)
    search_index.queue(conn)
    for pid in people:
        for job in ("open_loops", "topics", "person_labels"):
            jobs.enqueue(conn, job, {"person_id": pid}, priority=60)
    if people:
        # your own profile read those chats too (#307); later, once the summaries and figures it reads are done
        jobs.enqueue(conn, "self_profile", {}, priority=80, delay_seconds=300)


def group_again(conn, chat_ids) -> None:
    """Messages went from one of these chats to another: their conversations are grouped again, and one that is empty now goes."""
    jobs.enqueue(conn, "post_import", {"chat_ids": sorted(chat_ids)}, priority=10)


def keep_out_all(conn, chat_ids) -> list[int]:
    """Leave stored chats out of analysis and of every later import. Returns those that are out now, also the ones that
    were already; one that is deleted, or gone, stays as it is."""
    hold_people(conn)
    hold_rows(conn, chat_ids)
    changed = [r[0] for r in conn.execute(
        """UPDATE chats SET excluded = true, skipped_reason = 'excluded'
           WHERE id = ANY(%s) AND deleted_at IS NULL AND NOT excluded RETURNING id""", (list(chat_ids),))]
    if changed:
        requeue(conn, changed)
    return [r[0] for r in conn.execute("SELECT id FROM chats WHERE id = ANY(%s) AND deleted_at IS NULL", (list(chat_ids),))]


def keep_out(conn, chat_id: int) -> bool:
    """The same for one chat. False if there is no such chat, or it is deleted."""
    return bool(keep_out_all(conn, [chat_id]))


def keep_out_unstored(conn, platform_chat_id: str) -> int | None:
    """Keep out a chat Telegram lists that nothing is stored from: it gets a row of its own, so a pull and an upload
    both skip it. An import that is storing it for the first time is waited for; the row is the import's then, and the
    caller keeps it out with keep_out_all. Returns the row's id, or None for a chat Telegram doesn't list, as one with
    someone you just forgot."""
    from .privacy import forget

    hold_people(conn)
    if forget.is_forgotten(conn, "telegram", f"user{platform_chat_id}") and not conn.execute(
            "SELECT 1 FROM telegram_dialogs WHERE platform_chat_id = %s AND kind NOT IN ('direct', 'bot')", (platform_chat_id,)).fetchone():
        return None
    stored = chat_accounts.listed(conn, platform_chat_id)
    if stored is None:
        stored = _add_kept_out(conn, platform_chat_id, platform_chat_id, None) or chat_accounts.listed(conn, platform_chat_id)
    if stored is None:  # the id is taken by the chat of another account of yours
        hold(conn, "telegram", platform_chat_id)
        stored = _add_kept_out(conn, platform_chat_id, chat_accounts.free_id(conn, "telegram", platform_chat_id),
                               chat_accounts.signed_in(conn))
    return stored


def _add_kept_out(conn, listed: str, platform_chat_id: str, account: int | None) -> int | None:
    row = conn.execute(
        """INSERT INTO chats (platform, platform_chat_id, kind, title, member_count, member_count_source, excluded,
                              skipped_reason, account)
           SELECT 'telegram', %s, kind, title, member_count,
                  CASE WHEN member_count IS NOT NULL THEN 'api' END, true, 'excluded', %s
           FROM telegram_dialogs WHERE platform_chat_id = %s
           ON CONFLICT (platform, platform_chat_id) DO NOTHING RETURNING id""", (platform_chat_id, account, listed)).fetchone()
    return row and row[0]


def let_in_all(conn, chat_ids) -> list[int]:
    """Undo keep_out_all: the chats are analysed again and later imports bring them up to date. Returns those that were
    kept out."""
    hold_people(conn)
    hold_rows(conn, chat_accounts.every_copy(conn, chat_ids))
    changed = [r[0] for r in conn.execute(
        """UPDATE chats SET excluded = false, skipped_reason = NULL
           WHERE id = ANY(%s) AND deleted_at IS NULL AND skipped_reason = 'excluded' RETURNING id""", (list(chat_ids),))]
    chat_accounts.settle(conn, db.me_person_id(conn), changed, let_in=True)  # someone else's still doesn't count
    if left := {mixed for cid in changed for mixed in chat_accounts.take_out(conn, cid)[0]}:
        group_again(conn, left | set(changed))
    if changed:
        requeue(conn, changed, classify=any(classifier.waiting(conn, i) for i in changed))
    return changed


def let_in(conn, chat_id: int) -> bool:
    """The same for one chat. False if it wasn't kept out."""
    return bool(let_in_all(conn, [chat_id]))


def _people_only_here(conn, chat_id: int, me: int | None) -> list[tuple[int, str]]:
    """People who appear in this chat and in no other chat: they go with it."""
    return conn.execute(
        """WITH here AS (
               SELECT person_id AS id FROM chat_members WHERE chat_id = %(c)s
               UNION SELECT sender_person_id FROM messages WHERE chat_id = %(c)s AND sender_person_id IS NOT NULL
               UNION SELECT counterpart_person_id FROM chats WHERE id = %(c)s AND counterpart_person_id IS NOT NULL
               UNION SELECT h.person_id FROM chats ch JOIN handles h ON h.id = ch.account WHERE ch.id = %(c)s)
           SELECT p.id, p.display_name FROM persons p JOIN here ON here.id = p.id
           WHERE p.id IS DISTINCT FROM %(me)s
             AND NOT EXISTS (SELECT 1 FROM chat_members cm WHERE cm.person_id = p.id AND cm.chat_id <> %(c)s)
             AND NOT EXISTS (SELECT 1 FROM messages m WHERE m.sender_person_id = p.id AND m.chat_id <> %(c)s)
             AND NOT EXISTS (SELECT 1 FROM chats ch WHERE ch.counterpart_person_id = p.id AND ch.id <> %(c)s)
             AND NOT EXISTS (SELECT 1 FROM chats ch JOIN handles h ON h.id = ch.account
                             WHERE h.person_id = p.id AND ch.id <> %(c)s AND ch.deleted_at IS NULL)
           ORDER BY p.display_name""",
        {"c": chat_id, "me": me},
    ).fetchall()


def preview(conn, chat_id: int) -> dict | None:
    """What delete() would remove, for the confirmation page."""
    row = conn.execute(
        """SELECT ch.id, ch.title, ch.kind, ch.platform,
                  (SELECT count(*) FROM messages WHERE chat_id = ch.id),
                  (SELECT count(*) FROM sessions WHERE chat_id = ch.id),
                  (SELECT count(*) FROM findings f WHERE f.chat_id = ch.id
                      OR f.session_id IN (SELECT id FROM sessions WHERE chat_id = ch.id)),
                  (SELECT string_agg(DISTINCT CASE WHEN i.source = 'api' THEN 'Telegram pulls'
                                                   ELSE 'uploaded exports' END, ' and ') FROM imports i
                      WHERE i.id IN (SELECT import_id FROM messages WHERE chat_id = ch.id)),
                  (SELECT count(*) FROM follow_ups WHERE chat_id = ch.id)
           FROM chats ch WHERE ch.id = %s""", (chat_id,)).fetchone()
    if not row:
        return None
    from .privacy import own_names

    people = _people_only_here(conn, chat_id, db.me_person_id(conn))
    return {"id": row[0], "title": row[1], "kind": row[2], "platform": row[3], "messages": row[4],
            "sessions": row[5], "findings": row[6], "sources": row[7] or "", "follow_ups": row[8],
            "people": [p[1] for p in people], "asked": own_names.asked_about(conn, [p[0] for p in people])}


def _forget_readings(conn, chat_id: int, session_ids: list[int]) -> list[int]:
    """Delete what the models made from a one-to-one chat about to be deleted, beyond its own conversations: the
    person's labels, topics and open loops, and your own profile, when they read one of its conversations (#307).
    After the delete nothing could tell that they did. One that read a conversation since grouped again, or doesn't
    say what it read, goes too, as it can't be told to be clean. Returns the person, whose jobs make them again
    from what is left."""
    person = conn.execute("SELECT counterpart_person_id FROM chats WHERE id = %s AND kind = 'direct'",
                          (chat_id,)).fetchone()
    if not person or person[0] is None:
        return []
    read = f"""({eligible.session_ids("f.input_ref")} || {eligible.session_ids("f.payload")})"""
    gone = [r[0] for r in conn.execute(
        f"""SELECT f.id FROM findings f
            WHERE ((f.kind IN ('label', 'topic', 'open_loop') AND f.person_id = %(p)s) OR f.kind = 'self_profile')
              AND ({read} && %(s)s::bigint[] OR cardinality({read}) = 0
                   OR EXISTS (SELECT 1 FROM unnest({read}) r(id) WHERE NOT EXISTS (
                                SELECT 1 FROM sessions s WHERE s.id = r.id)))""",
        {"p": person[0], "s": list(session_ids)})]
    if gone:  # older ones retired by these would count as current again (ON DELETE SET NULL)
        conn.execute("UPDATE findings SET superseded_by = id WHERE superseded_by = ANY(%s)", (gone,))
        conn.execute("DELETE FROM findings WHERE id = ANY(%s)", (gone,))
    return [person[0]]


def delete(conn, chat_id: int, keep_out: bool = True, delete_people: bool = True,
           reason: str = "deleted") -> dict:
    """Delete the chat's messages and analysis, and (with delete_people) the people who appear only in it.

    reason is the stub's skipped_reason: "deleted", or "forgotten" when Forget deletes a forgotten person's
    chats (that stub cannot be included again). Returns the ids of the deleted people (their
    VictoriaMetrics series are the caller's to remove, after commit) and counts for the message shown
    afterwards. Raises LookupError if the chat does not exist, and Busy when an import doesn't let go of it.
    """
    from . import app_index, app_messages
    from .privacy import forget, own_names

    hold_people(conn, alone=True, wait_s=PAGE_WAITS_S)
    row = conn.execute("SELECT platform, platform_chat_id, kind FROM chats WHERE id = %s", (chat_id,)).fetchone()
    if not row:
        raise LookupError(chat_id)
    platform, platform_chat_id, kind = row
    hold(conn, platform, platform_chat_id, wait_s=PAGE_WAITS_S)
    hold_words(conn)
    search_history.clear_all(conn)  # of every account: what was searched may be about this chat or who goes with it (#295)
    # An import that took you from this chat keeps the sender's name (importers/telegram_desktop.py), which goes with it.
    conn.execute("""UPDATE imports SET report = report #- '{owner_guess,name}' WHERE report->'owner_guess'->>'chat' =
                      (SELECT split_part(platform_chat_id, '@', 1) FROM chats WHERE id = %s AND platform = 'telegram')""", (chat_id,))
    people = [p[0] for p in _people_only_here(conn, chat_id, db.me_person_id(conn))] if delete_people else []
    app_index.forget_people(conn, people)
    app_messages.forget_people(conn, people)
    import_ids = [r[0] for r in conn.execute(
        "SELECT DISTINCT import_id FROM messages WHERE chat_id = %s AND import_id IS NOT NULL", (chat_id,))]
    messages = conn.execute("SELECT count(*) FROM messages WHERE chat_id = %s", (chat_id,)).fetchone()[0]

    sessions = [r[0] for r in conn.execute("SELECT id FROM sessions WHERE chat_id = %s", (chat_id,))]
    # Embeddings point at messages and sessions by id, without a foreign key, so nothing cascades to them.
    conn.execute(
        """DELETE FROM embeddings
           WHERE (scope = 'message' AND ref_id IN (SELECT id FROM messages WHERE chat_id = %(c)s))
              OR (scope = 'session' AND ref_id IN (SELECT id FROM sessions WHERE chat_id = %(c)s))""",
        {"c": chat_id})
    # The requests on the Requests page made from this chat's conversations or showing a stand-in of someone deleted with
    # it, waiting or decided (#275); before the pseudonyms cascade away.
    outbound.purge_previews(conn, people, sessions)
    # Waiting jobs for this chat (summaries and the like); outbound_pending rows go with them.
    conn.execute("DELETE FROM jobs WHERE scope->>'chat_id' = %s AND status = ANY(%s)",
                 (str(chat_id), list(_WAITING)))

    # Its conversations are locked by now (purge_previews): a job storing a reading of them is waited for and found.
    readers = _forget_readings(conn, chat_id, sessions)
    chat_accounts.read_again(conn, chat_id)
    if keep_out:
        # Messages take their scores and reactions with them; sessions take their findings.
        conn.execute("DELETE FROM messages WHERE chat_id = %s", (chat_id,))
        conn.execute("DELETE FROM sessions WHERE chat_id = %s", (chat_id,))
        conn.execute("DELETE FROM findings WHERE chat_id = %s", (chat_id,))
        # What you decided about its follow-ups goes with it; the chat's row stays as a stub, so it doesn't cascade (#289).
        conn.execute("DELETE FROM follow_ups WHERE chat_id = %s", (chat_id,))
        conn.execute("DELETE FROM metric_rollups WHERE chat_id = %s", (chat_id,))
        conn.execute("DELETE FROM metric_rollups_history WHERE chat_id = %s", (chat_id,))
        conn.execute("DELETE FROM chat_members WHERE chat_id = %s", (chat_id,))
        chat_accounts.keep_apart(conn, chat_id, db.me_person_id(conn))
        # The stub keeps only what an importer needs to recognise the chat (platform and platform id;
        # an HTML export's id is a hash of the title). Importers skip it until "Include again".
        conn.execute(
            """UPDATE chats SET excluded = true, skipped_reason = %s, deleted_at = now(), title = NULL,
                      member_count = NULL, member_count_source = NULL, counterpart_person_id = NULL,
                      size_confirm_needed = false, pulled_to = NULL WHERE id = %s""", (reason, chat_id))
        # Telegram's chat list keeps the selection flags but loses the title.
        conn.execute(
            """UPDATE telegram_dialogs SET title = NULL WHERE platform_chat_id =
                 (SELECT split_part(platform_chat_id, '@', 1) FROM chats WHERE id = %s AND platform = 'telegram')
                 AND telegram_listed_chat(platform_chat_id) = %s""", (chat_id, chat_id))
    else:
        conn.execute("DELETE FROM chats WHERE id = %s", (chat_id,))  # everything else cascades
    # A bot you forgot before 0.13.0 kept its chat, which has the bot's own id: now that goes as Forget would have done it.
    if reason != "forgotten" and kind in ("direct", "bot") and forget.is_forgotten(conn, platform, f"user{chat_accounts.telegram_id(platform_chat_id)}"):
        forget.hash_chat_ids(conn, {(platform, chat_accounts.telegram_id(platform_chat_id))})
    if kind == "group":  # another account's copy of it may count now
        if counts := chat_accounts.settle(conn, db.me_person_id(conn), chat_accounts.copies(conn, platform, platform_chat_id)):
            group_again(conn, counts)
            jobs.enqueue(conn, "classify", {}, priority=20)
            search_index.queue(conn)

    if people:
        own_names.forget_accounts(conn, people, but_asked=True)  # from an export of their account (#550): no foreign key takes them
        # Messages that still count as yours, and that an export said are theirs, say nothing again (who_sent.py, #550)
        if conn.execute("SELECT EXISTS (SELECT 1 FROM handles WHERE person_id = ANY(%s) AND yours = 'no')", (people,)).fetchone()[0]:
            conn.execute("UPDATE messages SET sent_as = NULL WHERE sender_person_id = %s AND sent_as IN (SELECT id FROM handles WHERE person_id = ANY(%s))",
                         (db.me_person_id(conn), people))
        tokens.forget_people(conn, people)
        checks.clean_model_names(conn)
        # Handles, pseudonyms, findings, rollups and annotations cascade from persons.
        conn.execute("DELETE FROM persons WHERE id = ANY(%s)", (people,))

    # An import with nothing left (every chat it brought in is deleted) stops counting as a finished
    # import, so uploading the same file again imports it instead of reporting a duplicate.
    if import_ids:
        conn.execute(
            """UPDATE imports i SET status = 'emptied', error = 'every chat from this import was deleted'
               WHERE i.id = ANY(%s) AND i.status = 'done'
                 AND NOT EXISTS (SELECT 1 FROM messages m WHERE m.import_id = i.id)""", (import_ids,))

    # Answers to your questions that read this chat's conversations go with it (#68): they can repeat what it said.
    # Last, so an answer that a running job saves meanwhile (it locks the summaries it read) is found too.
    ask.forget_sessions(conn, sessions)
    jobs.enqueue(conn, "rollups", {}, priority=30)
    for pid in set(readers) - set(people):
        for job in ("open_loops", "topics", "person_labels"):
            jobs.enqueue(conn, job, {"person_id": pid}, priority=60)
    if readers:
        jobs.enqueue(conn, "self_profile", {}, priority=80, delay_seconds=300)
    return {"messages": messages, "people": people, "kept_out": keep_out}
