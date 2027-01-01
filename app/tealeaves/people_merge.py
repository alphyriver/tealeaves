"""Merging two or more people who are the same person.

The usual case: an HTML export names senders only by display name (handle "name:<display name>"), so the
same contact arriving through the Telegram pull or a JSON export (a numeric id) becomes a second person.
Merging moves everything from one person onto the other and deletes the emptied one.

What moves: their handles (so later imports from either source land on the kept person), messages, chats,
group memberships, conversation summaries, life events, saved follow-ups, questions on Ask with their answers and pseudonyms (both
names stay anonymised), and their profile picture when the kept person has none (an excluded person keeps none).
tests/test_merge_people.py has the list of every table with a person in it, and what a merge does with each.
What is rebuilt: the profile made from summaries (topics, labels, open loops) and the counted figures, since
both were worked out for each person separately. What the owner decided about a follow-up (#289) holds: it moves, and is
linked to the same message in the other copy of a chat too, so that a run doesn't suggest it again from there.
Each merge is recorded with what every entry held before (#406). It can't be undone. The other person's VictoriaMetrics series are the caller's
to delete, after commit.
"""
from __future__ import annotations

import json
import logging
import re

from . import ask, chat_accounts, chats, config as cfg, db, follow_ups, jobs, photos, search_index
from .privacy import own_names

log = logging.getLogger(__name__)

# Findings worked out over all of one person's summaries: deleted for the person who goes, then made again
# for the person kept. Summaries belong to one conversation each and simply move.
_REBUILT = ("topic", "label", "open_loop")
_REBUILD_JOBS = ("open_loops", "topics", "person_labels")
# Tables that list the people a row is about: what Forget and Keep out find such a row by.
_LISTS = ("check_items", "outbound_pending", "outside_answers")


def _person(conn, pid: int):
    return conn.execute(
        """SELECT id, display_name, nicknames, notes, relationship_tag, tracked, excluded, forgotten_at
           FROM persons WHERE id = %s""", (pid,)).fetchone()


def has_platform_id(conn, pid: int) -> bool:
    """Whether a pull or JSON export knows this person by id, not only by a display name from an HTML export."""
    return bool(conn.execute(
        "SELECT 1 FROM handles WHERE person_id = %s AND platform_user_id NOT LIKE 'name:%%' LIMIT 1", (pid,)).fetchone())


def keeper(conn, pids) -> int:
    """Who stays when these people are merged: one known by a platform id, so later pulls keep landing on them, and
    of those the one seen first."""
    return min(pids, key=lambda p: (not has_platform_id(conn, p), p))


def which_stays(conn, a: int, b: int) -> tuple[int, int]:
    """(kept, merged in) for two people."""
    keep = keeper(conn, (a, b))
    return keep, b if keep == a else a


def preview(conn, *pids: int) -> dict | None:
    """What merging these people would do, for the confirmation page; None if there are fewer than two, or any of
    them can't be merged (missing, forgotten or you)."""
    ids = sorted(set(pids))
    if len(ids) < 2 or db.me_person_id(conn) in ids:
        return None
    rows = {pid: _person(conn, pid) for pid in ids}
    if any(r is None or r[7] is not None for r in rows.values()):
        return None
    keep, tz = keeper(conn, ids), cfg.tz(cfg.Config.load(conn))

    def about(pid):
        held, r = _held(conn, pid), rows[pid]
        return {"id": pid, "name": r[1], **held,
                **{k: held[k] and held[k].astimezone(tz) for k in ("first", "last")}, "tracked": r[5], "excluded": r[6],
                "nicknames": r[2] or [], "by_id": has_platform_id(conn, pid)}

    return {"keep": about(keep), "gone": [about(p) for p in ids if p != keep],
            "names": list(dict.fromkeys(rows[p][1] for p in (keep, *ids))),
            "decided": follow_ups.decided(conn, [p for p in ids if p != keep]),
            **_goes(conn, keep, [p for p in ids if p != keep], excluded := any(r[6] for r in rows.values())),
            "rebuild": any(r[5] for r in rows.values()) and not excluded, "excluded": excluded}


def _goes(conn, keep: int, gone: list[int], excluded: bool) -> dict:
    """What the merge takes away and may not make again, for the confirmation page: "profile" whose topics, labels or
    suggestions, which only a tracked person gets again, "requests" how many wait for your approval that jobs about them
    made, and "pictures" whose picture (every one, when the merged person stays kept out: excluded)."""
    people = [keep, *gone]
    pictures = dict(conn.execute("""SELECT p.id, p.display_name FROM person_photos ph JOIN persons p ON p.id = ph.person_id
                                    WHERE p.id = ANY(%s)""", (people,)).fetchall())
    stays = None if excluded else next((p for p in people if p in pictures), None)
    return {"profile": [r[0] for r in conn.execute(
                """SELECT p.display_name FROM persons p WHERE p.id = ANY(%s) AND EXISTS (
                     SELECT 1 FROM findings f WHERE f.person_id = p.id AND f.kind = ANY(%s)) ORDER BY p.id""", (gone, list(_REBUILT)))],
            "requests": conn.execute("""SELECT count(*) FROM outbound_pending o JOIN jobs j ON j.id = o.job_id
                                        WHERE j.status = 'awaiting_approval' AND j.scope->>'person_id' = ANY(%s)""",
                                     ([str(p) for p in gone],)).fetchone()[0],
            "pictures": [pictures[p] for p in people if p in pictures and p != stays]}


CHATS_NAMED = 3  # of each entry, on the confirmation page


def _held(conn, pid: int) -> dict:
    """What one entry holds: {"messages", "chats", "first", "last" (its messages' times), "one_to_one" (whether it has
    such a chat), "groups" (names, most messages first), "more" (groups not named)}."""
    rows = conn.execute(
        """SELECT ch.kind = 'direct', coalesce(ch.title, 'a group without a name'), count(*), min(m.sent_at), max(m.sent_at)
           FROM messages m JOIN chats ch ON ch.id = m.chat_id
           WHERE m.sender_person_id = %(p)s OR ch.counterpart_person_id = %(p)s
           GROUP BY ch.id ORDER BY count(*) DESC, ch.id""", {"p": pid}).fetchall()
    groups = [r[1] for r in rows if not r[0]]
    return {"messages": sum(r[2] for r in rows), "chats": len(rows), "first": min((r[3] for r in rows), default=None),
            "last": max((r[4] for r in rows), default=None), "one_to_one": len(groups) < len(rows),
            "groups": groups[:CHATS_NAMED], "more": len(groups[CHATS_NAMED:])}


def merges(conn, pid: int) -> list[dict]:
    """The merges this person came out of, the latest first: {"at", "entries": what each held before, the kept one first}."""
    return [{"at": at, "entries": entries} for at, entries in conn.execute(
        "SELECT merged_at, entries FROM person_merges WHERE person_id = %s ORDER BY merged_at DESC, id DESC", (pid,))]


def other_names(conn) -> list[tuple[int, str]]:
    """(person, name) of everyone who was merged, for each name that an entry had and they aren't called by now."""
    return conn.execute("""SELECT DISTINCT m.person_id, e->>'name' FROM person_merges m JOIN persons p ON p.id = m.person_id,
                             jsonb_array_elements(m.entries) e WHERE p.forgotten_at IS NULL AND e->>'name' <> p.display_name ORDER BY 1, 2""").fetchall()


def merge_all(conn, pids, keep: int, name: str | None = None) -> dict:
    """Merge two or more people into keep, all of them or none: the caller's transaction is rolled back on any error.
    Raises LookupError when someone is missing or forgotten, or when keep is no longer the one who stays (an import
    since the confirmation page); ValueError as merge() does; chats.Busy when an import stores one chat for longer than a page waits."""
    ids = sorted(set(pids))
    # Alone: a Forget of one of them would miss what is moved meanwhile, and an import changes the same rows in its own order
    chats.hold_people(conn, alone=True, wait_s=chats.PAGE_WAITS_S)
    chats.hold_words(conn)
    # Locked in one order, so a second press waits here and then finds them gone, instead of merging twice.
    found = conn.execute("SELECT id FROM persons WHERE id = ANY(%s) AND forgotten_at IS NULL ORDER BY id FOR UPDATE",
                         (ids,)).fetchall()
    if len(ids) < 2:
        raise ValueError("merging takes at least two people")
    if len(found) != len(ids) or keeper(conn, ids) != keep:
        raise LookupError(ids)
    names = {p: _person(conn, p)[1] for p in ids}
    if name not in (None, *names.values()):
        raise ValueError("the name must be one of theirs")
    entries = [{"name": names[p], "kept": p == keep, "by_id": has_platform_id(conn, p),
                **{k: v for k, v in _held(conn, p).items() if k in ("messages", "chats")}}
               for p in sorted(ids, key=lambda p: (p != keep, p))]
    out = [merge(conn, keep, p, name if name == names[p] else None) for p in ids if p != keep]
    follow_ups.link_copies(conn, keep)
    conn.execute("INSERT INTO person_merges (person_id, entries) VALUES (%s, %s)", (keep, json.dumps(entries)))
    return {"kept": keep, "gone": [r["gone"] for r in out], "messages": sum(r["messages"] for r in out),
            "name": out[-1]["name"], "rebuild": out[-1]["rebuild"]}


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
                "UPDATE follow_ups SET person_id = %(k)s WHERE person_id = %(g)s",
                "UPDATE questions SET person_id = %(k)s WHERE person_id = %(g)s",
                "UPDATE person_merges SET person_id = %(k)s WHERE person_id = %(g)s",
                "UPDATE pseudonyms SET person_id = %(k)s WHERE person_id = %(g)s",
                "DELETE FROM metric_rollups WHERE person_id IN (%(k)s, %(g)s)",
                "DELETE FROM metric_rollups_history WHERE person_id = %(g)s",
                "DELETE FROM edges WHERE person_a = %(g)s OR person_b = %(g)s",
                """DELETE FROM jobs WHERE scope->>'person_id' = %(gs)s
                     AND status IN ('pending', 'awaiting_approval', 'waiting_budget', 'waiting_gate', 'failed')"""):
        conn.execute(sql, p | {"gs": str(gone)})
    for table in _LISTS:
        conn.execute(f"""UPDATE {table} SET person_ids = CASE WHEN %(k)s = ANY(person_ids) THEN array_remove(person_ids, %(g)s)
                                                              ELSE array_replace(person_ids, %(g)s, %(k)s) END
                         WHERE %(g)s = ANY(person_ids)""", p)

    photos.move(conn, gone, keep)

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
    if excluded:
        photos.delete(conn, keep)
    conn.execute("DELETE FROM persons WHERE id = %s", (gone,))

    jobs.enqueue(conn, "rollups", {}, priority=30)
    if k[6] != g[6]:  # one of them was kept out, so now both are
        search_index.queue(conn)
    if tracked:
        for t in _REBUILD_JOBS:
            jobs.enqueue(conn, t, {"person_id": keep}, priority=60)
    return {"kept": keep, "gone": gone, "messages": moved, "name": kept_name, "rebuild": tracked}


def to_claim(conn, platform: str, platform_user_id: str, me: int | None) -> bool:
    """Whether claim_own_handle has something to do."""
    return conn.execute("""SELECT EXISTS (SELECT 1 FROM handles h JOIN persons p ON p.id = h.person_id
                             WHERE h.platform = %s AND h.platform_user_id = %s AND p.id IS DISTINCT FROM %s AND p.forgotten_at IS NULL)""",
                        (platform, platform_user_id, me)).fetchone()[0]


def claim_own_handle(conn, platform: str, platform_user_id: str, me: int, how: str = "sure") -> dict | None:
    """Your own account id, once known, belongs to you. If an earlier import made it someone else (an export
    without the owner's id, before me.telegram_user_id was set), that person was you all along: their messages
    become yours (is_me), their handles, names, life events and the follow-ups you saved move to you, and the person is deleted,
    with your questions about them on Ask.

    The conversations those messages sit in had you as someone else, so their summaries are deleted and the
    chats are queued to be grouped and summarised again; the counted figures are rebuilt. how: by what the id is known to
    be yours (handles.yours, own_accounts.py). Each message that moves keeps the handle it became yours by, and so does each
    handle of theirs, as a merged person has several, with whether you kept them out: for taking all of it back later (#547). Returns what moved,
    or None when there was nothing to claim (no such handle, already yours, or a forgotten person's). The caller is alone
    (chats.hold_people), as an import that is storing one of those chats changes the same rows in its own order."""
    row = conn.execute("SELECT person_id, id FROM handles WHERE platform = %s AND platform_user_id = %s",
                       (platform, platform_user_id)).fetchone()
    if row is None or row[0] == me:
        return None
    gone, handle = row
    g = _person(conn, gone)
    if g is None or g[7] is not None:  # a forgotten person's handle stays theirs: nothing of it may come back
        log.warning("your account id belongs to a forgotten person; left as it is")
        return None
    p = {"me": me, "g": gone, "h": handle, "how": how}
    chats.hold_words(conn)

    chat_ids = [r[0] for r in conn.execute(
        "SELECT DISTINCT chat_id FROM messages WHERE sender_person_id = %(g)s ORDER BY chat_id", p).fetchall()]
    # Conversations with a message from them: summarised with you as someone else, so written again.
    session_ids = [r[0] for r in conn.execute(
        """SELECT DISTINCT s.id FROM sessions s JOIN messages m ON m.chat_id = s.chat_id
           WHERE m.sender_person_id = %(g)s AND m.sent_at BETWEEN s.started_at AND s.ended_at""", p).fetchall()]
    if session_ids:
        conn.execute("DELETE FROM findings WHERE kind = 'summary' AND session_id = ANY(%s)", (session_ids,))
        conn.execute("DELETE FROM embeddings WHERE scope = 'session' AND ref_id = ANY(%s)", (session_ids,))

    moved = conn.execute(
        "UPDATE messages SET sender_person_id = %(me)s, is_me = true, sent_as = %(h)s WHERE sender_person_id = %(g)s", p).rowcount
    conn.execute(
        """INSERT INTO chat_members (chat_id, person_id, first_seen, last_seen)
           SELECT chat_id, %(me)s, first_seen, last_seen FROM chat_members WHERE person_id = %(g)s
           ON CONFLICT (chat_id, person_id) DO UPDATE SET
               first_seen = LEAST(chat_members.first_seen, EXCLUDED.first_seen),
               last_seen = GREATEST(chat_members.last_seen, EXCLUDED.last_seen)""", p)
    conn.execute("DELETE FROM findings WHERE person_id = %(g)s AND kind = ANY(%(r)s)", p | {"r": list(_REBUILT)})
    ask.forget_person(conn, gone, [])
    moved_handles = [r[0] for r in conn.execute("SELECT id FROM handles WHERE person_id = %(g)s", p)]
    known_by = [r[0] for r in conn.execute("SELECT platform_user_id FROM handles WHERE person_id = %(g)s AND platform = 'telegram'", p)]
    for sql in ("""UPDATE handles SET person_id = %(me)s, yours = %(how)s, came_with = %(h)s,
                     kept_out = (SELECT excluded FROM persons WHERE id = %(g)s) WHERE person_id = %(g)s""",
                "UPDATE chats SET counterpart_person_id = %(me)s WHERE counterpart_person_id = %(g)s",
                "DELETE FROM chat_members WHERE person_id = %(g)s",
                """UPDATE sessions SET initiator_person_id = %(me)s, initiator_is_me = true
                   WHERE initiator_person_id = %(g)s""",
                "UPDATE findings SET person_id = %(me)s WHERE person_id = %(g)s",
                "UPDATE reactions SET person_id = %(me)s WHERE person_id = %(g)s",
                "UPDATE annotations SET person_id = NULL WHERE person_id = %(g)s",  # no person: your own events
                "UPDATE follow_ups SET person_id = %(me)s WHERE person_id = %(g)s",  # yours, so never deleted here
                "DELETE FROM pseudonyms WHERE person_id = %(g)s",  # you are Self, not their stand-in
                "DELETE FROM metric_rollups WHERE person_id = %(g)s",
                "DELETE FROM metric_rollups_history WHERE person_id = %(g)s",
                "DELETE FROM edges WHERE person_a = %(g)s OR person_b = %(g)s",
                """DELETE FROM jobs WHERE scope->>'person_id' = %(gs)s
                     AND status IN ('pending', 'awaiting_approval', 'waiting_budget', 'waiting_gate', 'failed')"""):
        conn.execute(sql, p | {"gs": str(gone)})

    photos.move(conn, gone, me)

    # Their names were your names: kept as your nicknames so the anonymiser replaces them with Self. A
    # placeholder like "Unknown 123" is no name.
    mine = conn.execute("SELECT nicknames FROM persons WHERE id = %s", (me,)).fetchone()[0] or []
    names = [n for n in (g[1], *(g[2] or [])) if n and not re.fullmatch(r"unknown(?:\s+\S+)?", n.strip(), re.I)]
    conn.execute("UPDATE persons SET nicknames = %s WHERE id = %s", (list(dict.fromkeys([*mine, *names])), me))
    # Their name here, and those they had before they were merged, so that their parts count too, whichever of their handles it
    # was; a nickname is matched whole (#548)
    if platform == "telegram":
        for name in dict.fromkeys([g[1], *(n for pid, n in other_names(conn) if pid == gone)]):
            own_names.keep_of_person(conn, [platform_user_id] if platform_user_id.startswith("user") else known_by, name)
    conn.execute("DELETE FROM persons WHERE id = %s", (gone,))

    chat_ids = sorted({*chat_ids, *chat_accounts.now_yours(conn, me, moved_handles)})  # that account's chats count from now on (#668)
    if chat_ids:
        jobs.enqueue(conn, "post_import", {"chat_ids": chat_ids, "reason": "own_handle"}, priority=35)
    jobs.enqueue(conn, "rollups", {}, priority=30)
    log.info("your account id was person %s: %s messages in %s chats are now yours", gone, moved, len(chat_ids))
    return {"gone": gone, "messages": moved, "chats": len(chat_ids), "sessions": len(session_ids)}
