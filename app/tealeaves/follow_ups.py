"""Follow-ups the owner decided about (#289): kept, done, handled elsewhere, snoozed or dismissed, and those written from
a message the model missed.

A model only suggests a follow-up (a finding of kind open_loop, made again by every run). A choice about one saves it
here, with the messages it comes from, and from then on it is the owner's: no run changes or removes it, and falling
out of the days a run reads never counts as done. Three things keep the two apart:

- **match()**, after a run: a finding that is one the owner already decided about is linked to it and not suggested
  again. It has to come from the same message, for the same person, with the same one to act. The same words are never
  enough: a second booking is another follow-up. Where that can't be told, it is suggested again, since a suggestion too
  many can be dismissed and one hidden by mistake can't be seen.
- **possibly()**, from the same run: a later message that may have settled a saved one is linked to it, with what it
  seems to say. The follow-up stays as it is until the owner says so.
- Nothing here is ever used to score a model.

It goes with the chat it comes from, and with the person (Forget). Deleting another chat with a later message in it takes
only that link.
"""
from __future__ import annotations

import hashlib
import logging
import re
from datetime import date, datetime

from . import db, eligible
from .privacy.anonymiser import Keyring

log = logging.getLogger(__name__)

STATES = {"kept": "Kept", "done": "Done", "elsewhere": "Handled elsewhere", "snoozed": "Snoozed", "dismissed": "Dismissed"}
KINDS = ("promise", "question", "plan")
SAYS = {"done": "Possibly done", "moved": "Possibly moved to another time", "dropped": "Possibly called off"}
SHOWS = {"kept": "Kept by you", "snoozed": "Snoozed", "closed": "Closed"}
TEXT_MOST = 300


class Changed(ValueError):
    """An Undo for a choice that isn't the last thing said about the follow-up any more."""


# What each list holds; a snooze that has ended counts as kept again without anything having to run.
_SHOW = {"kept": "(u.state = 'kept' OR (u.state = 'snoozed' AND u.snoozed_until <= %(today)s))",
         "snoozed": "(u.state = 'snoozed' AND u.snoozed_until > %(today)s)",
         "closed": "u.state IN ('done', 'elsewhere', 'dismissed')"}
# Its chat isn't kept out, or after a merge the other copy of that chat, which has the same message, isn't (link_copies).
_IN_CHAT = f"""EXISTS (SELECT 1 FROM chats ch WHERE {eligible.CHAT} AND (ch.id = u.chat_id OR ch.id IN (
                 SELECT m.chat_id FROM follow_up_messages l JOIN messages m ON m.id = l.message_id
                 WHERE l.follow_up_id = u.id AND l.role = 'source')))"""
_FROM = f"""FROM follow_ups u JOIN persons p ON p.id = u.person_id
            WHERE {eligible.PERSON} AND {_IN_CHAT} AND (%(pid)s::bigint IS NULL OR u.person_id = %(pid)s)
              AND (%(mine)s::boolean IS NULL OR (u.owner = 'me') = %(mine)s)"""
# The conversation a message is in now: conversations are grouped again after an import, messages stay.
_SESSION = """SELECT s.id FROM sessions s WHERE s.chat_id = m.chat_id AND m.sent_at BETWEEN s.started_at AND s.ended_at
              ORDER BY s.started_at DESC LIMIT 1"""
# When the last message a follow-up u comes from was sent; the time kept when it was saved, should that message be gone.
_FROM_WHEN = """coalesce((SELECT max(s.sent_at) FROM follow_up_messages l JOIN messages s ON s.id = l.message_id
                          WHERE l.follow_up_id = u.id AND l.role = 'source' AND s.chat_id = u.chat_id), u.checked_to)"""
# Whether a message m of a chat ch still has to be read for u, given how far that chat was read for it (t, or none): up to
# read_id everything is read, whenever it was sent, or, where a time is given with it, everything sent up to then. Beyond
# that, what was read is kept one by one in follow_up_reads. Ids go by when a message came in, so one that comes in late has
# a higher one than everything read (#484). What a follow-up comes from needn't be read.
_TO_READ = """m.sent_at >= u.start AND coalesce(m.media_type, '') <> 'service'
              AND (t.read_id IS NULL OR m.id > t.read_id OR m.sent_at > t.until)
              AND NOT EXISTS (SELECT 1 FROM follow_up_reads r WHERE r.follow_up_id = u.id AND r.message_id = m.id)
              AND NOT EXISTS (SELECT 1 FROM follow_up_messages l
                              WHERE l.follow_up_id = u.id AND l.message_id = m.id AND l.role = 'source')"""
_STARTS = f"(SELECT u.id, u.person_id, {_FROM_WHEN} AS start FROM follow_ups u WHERE u.id = ANY(%(ids)s) OFFSET 0) u"
# The messages m not read yet for each follow-up u of ids, the first ones sent and at most so many (most): those with its
# person, one to one, from when the last message it comes from was sent. That second is read too: of two messages with the
# same time, either can be the later one. It is worked out from what is here now, so it doesn't matter how a message came
# in: with a later import, in another chat, in a chat that is allowed again, or by a merge. One that isn't in a
# conversation yet waits. OFFSET 0 keeps the steps apart: when it starts is worked out once, and a conversation is looked
# up only until there are enough.
_UNREAD = f"""FROM {_STARTS}
    CROSS JOIN LATERAL (
        SELECT m.id, m.sent_at FROM (
            SELECT m.id, m.chat_id, m.sent_at FROM chats ch JOIN messages m ON m.chat_id = ch.id
            LEFT JOIN follow_up_read_to t ON t.follow_up_id = u.id AND t.chat_id = ch.id
            WHERE ch.counterpart_person_id = u.person_id AND ch.kind = 'direct' AND {eligible.CHAT}
              AND (%(only)s::bigint[] IS NULL OR m.id = ANY(%(only)s)) AND {_TO_READ}
            ORDER BY m.sent_at, m.id OFFSET 0) m
        WHERE ({_SESSION}) IS NOT NULL ORDER BY m.sent_at, m.id LIMIT %(most)s) m"""
# What makes two messages the same one, in two copies of a chat or after a new import: sent at the same second by the same
# side, with the very same text (none, for a photo).
_SAME = """date_trunc('second', {a}.sent_at) = date_trunc('second', {b}.sent_at) AND {a}.is_me = {b}.is_me
             AND coalesce({a}.body, '') = coalesce({b}.body, '')"""

def counts(conn, today: date, pid: int | None = None, mine: bool | None = None) -> dict[str, int]:
    """{list: how many} for every list of SHOWS, in its order."""
    row = conn.execute("SELECT " + ", ".join(f"count(*) FILTER (WHERE {_SHOW[k]})" for k in SHOWS) + f" {_FROM}",
                       {"today": today, "pid": pid, "mine": mine}).fetchone()
    return dict(zip(SHOWS, row))


def kept_with(conn, today: date) -> dict[int, tuple[int, int]]:
    """{person: (how many you keep where the next step is yours, and where it is theirs)}."""
    return {pid: (mine, n - mine) for pid, mine, n in conn.execute(
        f"SELECT u.person_id, count(*) FILTER (WHERE u.owner = 'me'), count(*) {_FROM} AND {_SHOW['kept']} GROUP BY 1",
        {"today": today, "pid": None, "mine": None})}


_BACK = "(u.state = 'snoozed' AND u.snoozed_until <= %(today)s)"
# The groups of the page with the next few (#593), in its order, and what puts one in each. What you wait for from someone
# else comes only once it is late, or on the day you put it off to.
NEXT = {"overdue": "u.owner = 'me' AND u.due < %(today)s",
        "soon": "u.owner = 'me' AND u.due <= %(today)s + 7",
        "back": f"u.owner = 'me' AND {_BACK}",
        "waiting": f"u.owner = 'them' AND (u.due < %(today)s OR {_BACK})",
        "undated": "u.owner = 'me' AND u.due IS NULL"}
_NEXT = "CASE " + " ".join(f"WHEN {is_in} THEN {n}" for n, is_in in enumerate(NEXT.values())) + " END"
AT_ONCE = 3


def next_ones(conn, now: datetime, after: int = 0) -> dict:
    """The next few to deal with, so that a long list never comes at once. At most AT_ONCE a day, less those you closed or put off
    today; after: how many of those you had done when you asked for more. Only what you kept or wrote: a suggestion is never
    among them, and one you decide about right away isn't counted. now: in the owner's time zone. Returns {"groups": [(a key of NEXT,
    its follow-ups)], "shown": how many, "decided": how many today, "others": whether there are more, "kept": how many you keep}."""
    today = now.date()
    p = {"today": today, "pid": None, "mine": None}
    decided = conn.execute(f"""SELECT count(*) {_FROM} AND NOT {_SHOW['kept']}
                                 AND u.changed_at >= %(since)s AND u.changed_at > u.created_at""",
                           p | {"since": now.replace(hour=0, minute=0, second=0, microsecond=0)}).fetchone()[0]
    left = min(AT_ONCE, max(0, AT_ONCE + after - decided))
    found = conn.execute(f"""SELECT u.id, {_NEXT} {_FROM} AND {_SHOW['kept']} AND {_NEXT} IS NOT NULL
                             ORDER BY 2, u.due, {_FROM_WHEN}, u.id LIMIT %(most)s""", p | {"most": left + 1}).fetchall()
    which = dict(found[:left])
    rows = {o["id"]: o for o in _with_messages(conn, "(SELECT * FROM follow_ups WHERE id = ANY(%(ids)s)) u", "u.id",
                                               {"ids": list(which)}, today)}
    groups = [(key, its) for n, key in enumerate(NEXT) if (its := [rows[fid] for fid in which if which[fid] == n])]
    return {"groups": groups, "shown": len(which), "decided": decided, "others": len(found) > left, "kept": counts(conn, today)["kept"]}


def for_today(conn, today: date) -> int:
    """How many have today as their day: yours that are due, and those you put off until today."""
    return conn.execute(f"""SELECT count(*) {_FROM} AND {_SHOW['kept']} AND (u.owner = 'me' AND u.due = %(today)s
                              OR u.state = 'snoozed' AND u.snoozed_until = %(today)s)""",
                        {"today": today, "pid": None, "mine": None}).fetchone()[0]


def any_next(conn, today: date) -> bool:
    return conn.execute(f"SELECT EXISTS (SELECT 1 {_FROM} AND {_SHOW['kept']} AND {_NEXT} IS NOT NULL)",
                        {"today": today, "pid": None, "mine": None}).fetchone()[0]


def listed(conn, show: str, today: date, pid: int | None = None, mine: bool | None = None, limit: int = 50, offset: int = 0) -> list[dict]:
    """One list of saved follow-ups. Kept and snoozed ones come by their date, the nearest first, then the newest; closed
    ones by when they were closed. Each with whose step is next, the conversation it is from (sid, None when it is
    gone), when it last came up, and the newest later message that may have settled it."""
    order = ("u.changed_at DESC, u.id DESC" if show == "closed" else
             "coalesce(u.snoozed_until, u.due) NULLS LAST, u.id DESC" if show == "snoozed" else "u.due NULLS LAST, u.id DESC")
    return _with_messages(conn, f"(SELECT u.* {_FROM} AND {_SHOW[show]} ORDER BY {order} LIMIT %(limit)s OFFSET %(offset)s) u", order,
                          {"pid": pid, "mine": mine, "limit": limit, "offset": offset}, today)


def _with_messages(conn, which: str, order: str, p: dict, today: date) -> list[dict]:
    """These follow-ups u for a page, each with the last message it comes from and the newest one that may have settled it."""
    rows = conn.execute(
        f"""SELECT u.id, u.text, p.id, p.display_name, u.owner = 'me', u.kind, u.state, u.snoozed_until, u.due, u.due_by,
                   u.found_by, u.named, source.at, source.sid, source.mid, source.body, source.is_me, later.at, later.sid, later.mid, later.says,
                   later.body, later.is_me
            FROM {which}
            JOIN persons p ON p.id = u.person_id
            LEFT JOIN LATERAL (SELECT m.id AS mid, m.sent_at AS at, ({_SESSION}) AS sid, m.body, m.is_me FROM follow_up_messages l
                                 JOIN messages m ON m.id = l.message_id JOIN chats ch ON ch.id = m.chat_id AND {eligible.CHAT}
                               WHERE l.follow_up_id = u.id AND l.role = 'source'
                               ORDER BY m.chat_id = u.chat_id DESC, m.sent_at DESC, m.id DESC
                               LIMIT 1) source ON true
            LEFT JOIN LATERAL (SELECT m.id AS mid, m.sent_at AS at, ({_SESSION}) AS sid, l.says, m.body, m.is_me
                               FROM follow_up_messages l JOIN messages m ON m.id = l.message_id JOIN chats ch ON ch.id = m.chat_id AND {eligible.CHAT}
                               WHERE l.follow_up_id = u.id AND l.role = 'later' ORDER BY m.sent_at DESC, m.id DESC
                               LIMIT 1) later ON true
            ORDER BY {order}""", p | {"today": today}).fetchall()
    out = []
    for (fid, text, person, name, mine, kind, state, until, due, due_by, found_by, named, at, sid, mid, said, said_by_me, later_at,
         later_sid, later_mid, says, body, later_mine) in rows:
        woke = state == "snoozed" and until <= today
        out.append({"id": fid, "text": text, "pid": person, "name": name, "mine": mine, "kind": kind,
                    "state": "kept" if woke else state, "until": None if woke else until, "due": due,
                    "due_by": due_by, "found_by": found_by, "at": at, "sid": sid, "mid": mid, "named": named, "said": said, "said_by_me": said_by_me, "read": None,
                    "later": {"at": later_at, "sid": later_sid, "mid": later_mid, "says": SAYS[says], "text": body,
                              "mine": later_mine} if says else None})
    return out


# ---------------------------------------------------------------- the owner's choices

def _state(state: str, until: date | None, today: date) -> tuple[str, date | None]:
    if state not in STATES:
        raise ValueError("no such choice")
    if state != "snoozed":
        return state, None
    if until is None or until <= today:
        raise ValueError("a snooze needs a day after today")
    return state, until


def save(conn, finding_id: int, state: str, today: date, until: date | None = None) -> dict:
    """Save a suggestion with the owner's first choice about it. A second press on the same one changes the saved one, so
    it is never saved twice. LookupError when the suggestion is gone, as after a run that no longer found it."""
    state, until = _state(state, until, today)
    row = conn.execute(
        """SELECT f.follow_up_id, f.person_id, f.payload, s.chat_id, s.first_message_id, s.started_at, s.ended_at,
                  f.model, f.prompt_version, f.run_id
           FROM findings f JOIN sessions s ON s.id = f.session_id
           WHERE f.id = %s AND f.kind = 'open_loop' AND f.superseded_by IS NULL FOR UPDATE OF f""", (finding_id,)).fetchone()
    if row is None:
        raise LookupError(finding_id)
    saved, pid, payload, chat_id, first, started, ended, model, version, run_id = row
    if saved is not None:
        return change(conn, saved, state, today, until)
    named = [r[0] for r in conn.execute(
        """SELECT id FROM messages WHERE id = ANY(%s) AND chat_id = %s AND sent_at BETWEEN %s AND %s""",
        (_ids(payload.get("messages")), chat_id, started, ended))]
    due = day(payload.get("due"))
    fid, at = conn.execute(
        """INSERT INTO follow_ups (person_id, chat_id, text, owner, kind, state, snoozed_until, due, due_by, found_by,
                                   model, prompt_version, run_id, named, checked_to)
           VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, 'model', %s, %s, %s, %s,
                   coalesce((SELECT max(sent_at) FROM messages WHERE id = ANY(%s)), %s)) RETURNING id, changed_at""",
        (pid, chat_id, str(payload.get("text") or "").strip()[:TEXT_MOST] or "Follow-up", payload.get("owner") or "them",
         payload.get("kind") if payload.get("kind") in KINDS else "promise", state, until, due,
         "model" if due else None, model, version, run_id, bool(named), named, started)).fetchone()
    _link(conn, fid, named or [first])
    conn.execute("UPDATE findings SET follow_up_id = %s WHERE id = %s", (fid, finding_id))
    return {"id": fid, "was": None, "until": None, "state": state, "at": at}


def write(conn, message_id: int, text: str, owner: str, kind: str, due: date | None = None) -> int:
    """A follow-up the owner writes from a message in a one-to-one chat. Returns its id."""
    text = text.strip()
    if not text or len(text) > TEXT_MOST:
        raise ValueError(f"say what the follow-up is, in up to {TEXT_MOST} characters")
    if owner not in ("me", "them") or kind not in KINDS:
        raise ValueError("no such choice")
    row = conn.execute(
        f"""SELECT ch.id, p.id, m.sent_at FROM messages m JOIN chats ch ON ch.id = m.chat_id AND ch.kind = 'direct'
            JOIN persons p ON p.id = ch.counterpart_person_id
            WHERE m.id = %s AND {eligible.CHAT} AND {eligible.PERSON}""", (message_id,)).fetchone()
    if row is None:
        raise LookupError(message_id)
    fid = conn.execute(
        """INSERT INTO follow_ups (person_id, chat_id, text, owner, kind, state, due, due_by, found_by, checked_to)
           VALUES (%s, %s, %s, %s, %s, 'kept', %s, %s, 'you', %s) RETURNING id""",
        (row[1], row[0], text, owner, kind, due, "you" if due else None, row[2])).fetchone()[0]
    _link(conn, fid, [message_id])
    return fid


def change(conn, follow_up_id: int, state: str, today: date, until: date | None = None) -> dict:
    """Another choice about a saved one. Returns what it was and when it was changed (at), for Undo."""
    state, until = _state(state, until, today)
    was = conn.execute("SELECT state, snoozed_until FROM follow_ups WHERE id = %s FOR UPDATE", (follow_up_id,)).fetchone()
    if was is None:
        raise LookupError(follow_up_id)
    return {"id": follow_up_id, "was": was[0], "until": was[1], "state": state, "at": _set(conn, follow_up_id, state, until)}


def _set(conn, follow_up_id: int, state: str, until: date | None) -> datetime:
    return conn.execute("UPDATE follow_ups SET state = %s, snoozed_until = %s, changed_at = clock_timestamp() WHERE id = %s "
                        "RETURNING changed_at", (state, until, follow_up_id)).fetchone()[0]


def undo(conn, follow_up_id: int, was: str, until: date | None, at: datetime | None) -> None:
    """Take the choice made at that time back: a saved one gets its state again, and one that was only a suggestion is one
    again. Changed when the owner has done anything to it since, as an Undo from an older page would take that away too."""
    if was and (was not in STATES or (was == "snoozed") != (until is not None)):
        raise ValueError("no such choice")
    row = conn.execute("SELECT changed_at, found_by FROM follow_ups WHERE id = %s FOR UPDATE", (follow_up_id,)).fetchone()
    if row is None or row[0] != at or (not was and row[1] != "model"):
        raise Changed("this follow-up has changed since")
    if was:
        _set(conn, follow_up_id, was, until)
    else:
        conn.execute("DELETE FROM follow_ups WHERE id = %s", (follow_up_id,))


def set_due(conn, follow_up_id: int, due: date | None) -> None:
    """The owner's own date, or none; from then on it isn't the model's guess. One that is closed or put off keeps the day it was
    (next_ones counts those), but for the smallest step, by which an older Undo knows that something changed."""
    conn.execute("""UPDATE follow_ups SET due = %s, due_by = %s, changed_at = CASE WHEN state = 'kept' THEN clock_timestamp()
                      ELSE changed_at + interval '1 microsecond' END WHERE id = %s""",
                 (due, "you" if due else None, follow_up_id))


def still_open(conn, follow_up_id: int, message_id: int) -> None:
    """This later message didn't settle it: its link goes, and so does that of a copy of it in another chat. They count as
    read, so they aren't brought up again. What the message is is kept too (follow_up_rejections), for a copy that comes in
    later; without pseudonym.key that is left out. Another one that may have shows in its place."""
    gone = conn.execute(
        f"""DELETE FROM follow_up_messages l USING messages m, messages shown, follow_up_messages its
            WHERE its.follow_up_id = %s AND its.message_id = %s AND its.role = 'later' AND shown.id = its.message_id
              AND l.follow_up_id = its.follow_up_id AND l.role = 'later' AND m.id = l.message_id
              AND {_SAME.format(a="m", b="shown")}
            RETURNING m.id, date_trunc('second', m.sent_at), m.is_me, m.body""", (follow_up_id, message_id)).fetchall()
    if not gone:
        return
    conn.execute("""INSERT INTO follow_up_reads (follow_up_id, message_id) SELECT %s, unnest(%s::bigint[])
                    ON CONFLICT DO NOTHING""", (follow_up_id, [r[0] for r in gone]))
    _mid, at, mine, body = gone[0]
    if keys := _keys("a copy of the message that is imported later can be brought up again"):
        conn.execute("""INSERT INTO follow_up_rejections (follow_up_id, sent_at, is_me, text_hash) VALUES (%s, %s, %s, %s)
                        ON CONFLICT DO NOTHING""", (follow_up_id, at, mine, _text_hash(keys, follow_up_id, body)))


def _keys(without: str) -> Keyring | None:
    """The key the owner's rejections are hashed with, or None, with a line in the log, when it can't be read."""
    try:
        return Keyring.load()
    except Exception:  # none, one that isn't a key, or a secrets folder that can't be read
        log.warning("pseudonym.key can't be read, so %s", without)
        return None


def _text_hash(keys: Keyring, follow_up_id: int, body: str | None) -> str:
    """A message's text for follow_up_rejections. With the follow-up's id in it, so that the same text rejected for two of
    them doesn't show as the same; hashed first, as Keyring.h takes upper and lower case as one."""
    return keys.h(f"follow-up rejection|{follow_up_id}|{hashlib.sha256((body or '').encode()).hexdigest()}")


def _rejected(conn, follow_up_id: int, message_id: int) -> bool:
    """Whether the owner said of this message, or of the one it is a copy of, that it didn't settle the follow-up."""
    rows = conn.execute("""SELECT x.text_hash, m.body FROM messages m JOIN follow_up_rejections x ON x.is_me = m.is_me
                             AND x.sent_at = date_trunc('second', m.sent_at)
                           WHERE m.id = %s AND x.follow_up_id = %s""", (message_id, follow_up_id)).fetchall()
    keys = _keys("a message you said didn't settle a follow-up can't be told from another") if rows else None
    return bool(keys) and _text_hash(keys, follow_up_id, rows[0][1]) in {r[0] for r in rows}


# ---------------------------------------------------------------- what a run does with them

def match(conn, pid: int) -> int:
    """Link this person's current suggestions to the saved follow-ups they are, so they aren't suggested again.
    A pair shares a source message and the one to act, and says the same thing (_alike), the two people's names and
    nicknames aside, as a merge leaves the other entry's name there;
    each saved one takes at most one suggestion of a conversation, the closest in words, so two follow-ups from one message
    stay two, and one whose chat is here twice (link_copies) is known in both. Where a model
    named no message for one of the two, as before the prompt asked for it, the same conversation is enough.
    Returns how many were linked."""
    names = {w for row in conn.execute("SELECT display_name, nicknames FROM persons WHERE id = %s OR id = %s",
                                       (pid, db.me_person_id(conn))) for name in (row[0], *(row[1] or ())) for w in _words(name)}
    saved = conn.execute(
        f"""SELECT u.id, u.owner, u.text, u.named, array_agg(l.message_id), array_agg(({_SESSION})) FROM follow_ups u
           JOIN follow_up_messages l ON l.follow_up_id = u.id AND l.role = 'source' JOIN messages m ON m.id = l.message_id
           WHERE u.person_id = %s GROUP BY u.id ORDER BY u.id""", (pid,)).fetchall()
    found = conn.execute(
        """SELECT id, payload->>'owner', payload->>'text', payload->'messages', session_id FROM findings
           WHERE kind = 'open_loop' AND person_id = %s AND superseded_by IS NULL AND follow_up_id IS NULL
           ORDER BY id""", (pid,)).fetchall()
    pairs = []
    for fid, owner, text, messages, sid in found:
        for uid, its_owner, its_text, named, sources, sids in saved:
            together = set(_ids(messages)) & set(sources) if named and _ids(messages) else sid is not None and sid in sids
            if owner == its_owner and together and (near := _alike(text, its_text, names)):
                pairs.append((-near, uid, fid, sid))
    taken: set[tuple] = set()
    linked = 0
    for _near, uid, fid, sid in sorted(pairs, key=lambda p: p[:3]):
        if ("saved", uid, sid) in taken or ("found", fid) in taken:
            continue
        taken |= {("saved", uid, sid), ("found", fid)}
        conn.execute("UPDATE findings SET follow_up_id = %s WHERE id = %s", (uid, fid))
        linked += 1
    return linked


def decided(conn, pids: list[int]) -> dict[str, int]:
    """How many follow-ups were saved for these people, and how many of those have no message left to be known by (lost):
    a run can't tell that a suggestion is one of them."""
    total, lost = conn.execute(
        """SELECT count(*), count(*) FILTER (WHERE NOT EXISTS (SELECT 1 FROM follow_up_messages l
                                                              WHERE l.follow_up_id = u.id AND l.role = 'source'))
           FROM follow_ups u WHERE u.person_id = ANY(%s)""", (pids,)).fetchone()
    return {"total": total, "lost": lost}


def link_copies(conn, pid: int) -> int:
    """After a merge the same chat can be here twice, once from an export and once from a pull. Link each saved follow-up
    of this person to the same message in the other copy (_SAME). Returns how many links were added."""
    return conn.execute(
        f"""INSERT INTO follow_up_messages (follow_up_id, message_id, role)
           SELECT DISTINCT u.id, twin.id, 'source' FROM follow_ups u
           JOIN follow_up_messages l ON l.follow_up_id = u.id AND l.role = 'source'
           JOIN messages m ON m.id = l.message_id
           JOIN chats ch ON ch.counterpart_person_id = u.person_id AND ch.kind = 'direct' AND ch.id <> m.chat_id AND {eligible.YOURS}
           JOIN messages twin ON twin.chat_id = ch.id AND {_SAME.format(a="twin", b="m")}
           WHERE u.person_id = %s
           ON CONFLICT DO NOTHING""", (pid,)).rowcount


def to_check(conn, pid: int) -> list[dict]:
    """The saved follow-ups of a person that are still open, for a run to look for later messages about, each with the
    conversations it is from (sids). One from a chat that is kept out isn't read, like the chat itself."""
    return [{"id": r[0], "text": r[1], "mine": r[2], "from": r[3], "checked_to": r[4], "sids": r[5]} for r in conn.execute(
        f"""SELECT u.id, u.text, u.owner = 'me', max(m.sent_at), u.checked_to,
                  array_remove(array_agg(DISTINCT ({_SESSION})), NULL) FROM follow_ups u
           LEFT JOIN follow_up_messages l ON l.follow_up_id = u.id AND l.role = 'source'
           LEFT JOIN messages m ON m.id = l.message_id
           WHERE u.person_id = %s AND u.state IN ('kept', 'snoozed') AND {_IN_CHAT} GROUP BY u.id ORDER BY u.id""", (pid,)).fetchall()]


def first_unread(conn, ids: list[int]) -> dict[int, tuple[datetime, int]]:
    """{follow-up: (when the first message not yet read for it was sent, that message's id)}, without those that have none."""
    return {fid: (at, mid) for fid, at, mid in conn.execute(
        f"SELECT u.id, m.sent_at, m.id {_UNREAD}", {"ids": ids, "only": None, "most": 1})}


def unread(conn, ids: list[int], most: int) -> tuple[list[tuple[datetime, int]], bool]:
    """The first messages not yet read for one or more of these follow-ups, at most so many: ([(when sent, id)], whether
    there are more)."""
    rows = conn.execute(f"SELECT DISTINCT m.sent_at, m.id {_UNREAD} ORDER BY m.sent_at, m.id LIMIT %(most)s",
                        {"ids": ids, "only": None, "most": most + 1}).fetchall()
    return rows[:most], len(rows) > most


def possibly(conn, follow_up_id: int, message_id: int, says: str, model: str, version: str, run_id: int | None) -> bool:
    """Link a later message that may have settled a saved follow-up. One from before it doesn't count, nor does one that
    was read for it already. The message a follow-up comes from can't settle it, and one the owner said didn't stays off:
    a copy of either is the same message."""
    if says not in SAYS or _rejected(conn, follow_up_id, message_id):
        return False
    return conn.execute(
        f"""INSERT INTO follow_up_messages (follow_up_id, message_id, role, says, model, prompt_version, run_id)
           SELECT u.id, m.id, 'later', %(says)s, %(model)s, %(version)s, %(run)s
           FROM {_STARTS} JOIN messages m ON m.id = %(mid)s
           LEFT JOIN follow_up_read_to t ON t.follow_up_id = u.id AND t.chat_id = m.chat_id
           WHERE {_TO_READ}
             AND NOT EXISTS (SELECT 1 FROM follow_up_messages l JOIN messages s ON s.id = l.message_id
                             WHERE l.follow_up_id = u.id AND l.role = 'source' AND {_SAME.format(a="s", b="m")})
           ON CONFLICT DO NOTHING""", {"ids": [follow_up_id], "mid": message_id, "says": says, "model": model,
                                       "version": version, "run": run_id}).rowcount > 0


def was_read(conn, ids: list[int], message_ids: list[int]) -> None:
    """Note that these messages were read for these follow-ups, so no later run reads them for those again. A chat that is
    read without a gap up to some message, in the order they came in, needs only that one (follow_up_read_to)."""
    conn.execute(f"INSERT INTO follow_up_reads (follow_up_id, message_id) SELECT u.id, m.id {_UNREAD} ON CONFLICT DO NOTHING",
                 {"ids": ids, "only": message_ids, "most": None})
    # Up to the message before the first unread one, or the last one read; never less than was known before, also when
    # another run went further while this one waited for it.
    conn.execute(
        f"""INSERT INTO follow_up_read_to (follow_up_id, chat_id, read_id)
            SELECT u.id, c.chat_id, gap.upto FROM {_STARTS}
            CROSS JOIN LATERAL (SELECT m.chat_id, max(m.id) AS last FROM follow_up_reads r JOIN messages m ON m.id = r.message_id
                                WHERE r.follow_up_id = u.id GROUP BY m.chat_id) c
            LEFT JOIN follow_up_read_to t ON t.follow_up_id = u.id AND t.chat_id = c.chat_id
            CROSS JOIN LATERAL (SELECT coalesce(min(m.id) - 1, c.last) AS upto FROM messages m
                                WHERE m.chat_id = c.chat_id AND {_TO_READ}) gap
            WHERE t.read_id IS NULL OR gap.upto >= t.read_id
            ON CONFLICT (follow_up_id, chat_id) DO UPDATE
            SET read_id = greatest(follow_up_read_to.read_id, EXCLUDED.read_id), until = NULL""", {"ids": ids})
    conn.execute("""DELETE FROM follow_up_reads r USING messages m, follow_up_read_to t
                    WHERE r.follow_up_id = ANY(%s) AND m.id = r.message_id AND t.follow_up_id = r.follow_up_id
                      AND t.chat_id = m.chat_id AND m.id <= t.read_id AND (t.until IS NULL OR m.sent_at <= t.until)""", (ids,))


# ---------------------------------------------------------------- helpers

def _link(conn, follow_up_id: int, message_ids: list[int]) -> None:
    conn.execute("""INSERT INTO follow_up_messages (follow_up_id, message_id, role)
                    SELECT %s, unnest(%s::bigint[]), 'source' ON CONFLICT DO NOTHING""", (follow_up_id, message_ids))


def _ids(value) -> list[int]:
    return [v for v in value if isinstance(v, int) and not isinstance(v, bool)] if isinstance(value, list) else []


def day(value) -> date | None:
    try:
        return date.fromisoformat(value) if isinstance(value, str) else None
    except ValueError:
        return None


_SMALL = frozenset("a an and are as at be by for from has have he her him his i in is it its me my of on or our she so "
                   "that the their them they this to up us was we were will with would you your s t d m ll re ve 一 个 的 了".split())
# Words for one step, put in other words by another run. Two first words that aren't in one line are two steps.
_STEPS = [frozenset(line.split()) for line in (
    "book reserve", "send share forward email mail", "pay repay transfer settle", "call phone ring", "buy get pick order",
    "reply answer respond", "ask check confirm", "tell inform message text write", "meet see visit", "give bring",
    "plan arrange organise organize schedule")]
# Words that say when, or how many, as numbers do: one run may say them and another not, but where both say them and they
# differ, it is about another time or amount. "next" isn't one: "this month" and "next month" are two times.
_WHICH = frozenset("today tomorrow tonight morning noon afternoon evening night week weekend month soon monday tuesday wednesday thursday friday saturday sunday january february march april may june july "
                   "august september october november december one two three four five six seven eight nine ten eleven "
                   "twelve".split())


def _said(text) -> list[str]:
    """The words that carry meaning, in order and without a plural s; each Chinese character counts as one, as it has no
    spaces between words."""
    found = re.findall(r"[\u3400-\u9fff]|[^\W_\u3400-\u9fff]+", str(text or "").casefold())
    return [w[:-1] if len(w) > 3 and w.endswith("s") else w for w in found if w not in _SMALL]


def _words(text) -> set[str]:
    return set(_said(text))


def _alike(a, b, names=frozenset()) -> float:
    """How much of two descriptions is the same, 0 to 1, and 0 as soon as they may be about two things: "Book a table for
    Friday" and "Book a cab for Friday" share most words and are two follow-ups. The first word is taken as the step, which
    has to be the same or a word for it (_STEPS). The words after it have to be the same ones, except for when it is.
    names: words that say nothing about the matter, as both may hold them."""
    if str(a or "").casefold().split() == str(b or "").casefold().split():
        return 1.0   # also when all of it is small words and names
    x, y = ([w for w in _said(t) if w not in names] for t in (a, b))
    if not x or not y or not (x[0] == y[0] or any(x[0] in step and y[0] in step for step in _STEPS)):
        return 0.0
    (which_x, what_x), (which_y, what_y) = (
        ({w for w in rest if w in _WHICH or w[0].isdigit()}, {w for w in rest if not (w in _WHICH or w[0].isdigit())})
        for rest in (x[1:], y[1:]))
    if what_x != what_y or not (which_x <= which_y or which_y <= which_x):
        return 0.0
    return max(len(set(x) & set(y)) / len(set(x) | set(y)), 0.01)
