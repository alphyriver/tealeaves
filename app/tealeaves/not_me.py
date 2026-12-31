"""Taking an account or a name back that counts as yours but isn't you (#547): the opposite of people_merge.claim_own_handle.

tealeaves takes the first sender it can for you while it knows nobody, and a yes on an import's page can be a wrong one. What
came under that account or name goes back to its sender, who is a person of their own again, marked "no" (own_accounts.py), so
that no later export makes them you or asks. An account and what became yours together with it (handles.came_with) go
back together, as they were one person.

Each message of yours says which handle it counts as yours by (messages.sent_as). One from before 0.14.0 doesn't, unless its
chat is known to be that account's (chats.account): those stay yours, and the page says how many there are.
"""
from __future__ import annotations

import hashlib
import json
import logging

from . import ask, chat_accounts, chats, config as cfg, db, eligible, jobs, own_accounts, photos
from .importers.telegram_html import title_hash
from .privacy import outbound, own_names

log = logging.getLogger(__name__)

BUSY = "An import is storing a long chat right now, so nothing was changed. Try again in a few minutes."
SIGNED_IN, SETTING, NAME = "signed in", "setting", "name"  # why one can't be taken back here


# Whose a message m of yours in chat ch is, by the handle: what it says itself, or else the account whose one-to-one chat with
# someone else it is, where nobody but that account can have written it.
_BY = """coalesce(m.sent_as, CASE WHEN ch.kind = 'direct' AND ch.counterpart_person_id IS DISTINCT FROM m.sender_person_id THEN ch.account END)"""
_THEIRS = f"m.sender_person_id = %(me)s AND {_BY} = ANY(%(h)s)"


class Changed(RuntimeError):
    """What goes isn't what the page said."""


def known(conn, c: cfg.Config) -> list[dict]:
    """The accounts and names that count as you, those that became yours together as one: {"id" (the number of a handle),
    "handles" ([(number, id)]), "called" (what each is called, or its Telegram id), "how" (own_accounts.HOW, None: from before
    0.14.0), "why_not" (SIGNED_IN, SETTING or NAME where it is known from there, so that comes first)}, the oldest first."""
    together: dict[int, list[tuple]] = {}
    for hid, uid, how, root in conn.execute(
            """SELECT id, platform_user_id, yours, coalesce(came_with, id) FROM handles
               WHERE person_id = %s AND platform = 'telegram' ORDER BY id""", (db.me_person_id(conn),)):
        together.setdefault(root, []).append((hid, uid, how))
    return [{"id": hs[0][0], "handles": [(h, uid) for h, uid, _ in hs], "called": [_called(conn, uid) for _, uid, _ in hs],
             "how": max((h for *_, h in hs), key=_strength), "why_not": next((w for _, uid, _ in hs if (w := _known_from(conn, c, uid))), None)}
            for hs in together.values()]


def yours(conn, c: cfg.Config) -> list[dict]:
    """known(), with how many "messages" each sent. It looks at every message of yours."""
    sent = dict(conn.execute(f"SELECT {_BY}, count(*) FROM messages m JOIN chats ch ON ch.id = m.chat_id WHERE m.sender_person_id = %s GROUP BY 1",
                             (db.me_person_id(conn),)).fetchall())
    return [y | {"messages": sum(sent.get(h, 0) for h, _ in y["handles"])} for y in known(conn, c)]


def _strength(how: str | None) -> int:
    return own_accounts.HOW.index(how) if how in own_accounts.HOW else -1


def _called(conn, uid: str) -> str:
    name = own_names.of_account(conn, uid) or _guessed(conn, uid)
    number = uid.removeprefix("user") if uid.startswith("user") else None
    return f"{name} (Telegram id {number})" if name and number else name or f"Telegram id {number}"


def _guessed(conn, uid: str) -> str | None:
    """What the import that took this sender as you called them."""
    row = conn.execute("""SELECT report->'owner_guess'->>'name' FROM imports WHERE report->'owner_guess'->>'id' = %s
                            AND report->'owner_guess'->>'name' IS NOT NULL ORDER BY id DESC LIMIT 1""", (uid,)).fetchone()
    return row and row[0]


def _known_from(conn, c: cfg.Config, uid: str) -> str | None:
    """Where you said yourself that this is you, so that you change it there first."""
    if uid == own_accounts.typed_id(c):
        return SETTING
    if uid in own_accounts.sure_ids(conn, c):
        return SIGNED_IN
    typed = {own_accounts.folded(n) for n in (*(c.get("me.names") or []), c.get("me.display_name")) if n}
    return NAME if uid.startswith("name:") and own_accounts.folded(uid.removeprefix("name:")) in typed else None


def in_doubt(conn, c: cfg.Config) -> list[dict]:
    """Those that tealeaves took for you before it knew better: you signed in, typed your id or said yes since, and that is
    another account or name. As known() has them, with "surely" for what you are known to be. Two are the same when they have a
    name in common, and nothing is asked where one is only a name and no name is known of the other."""
    listed = known(conn, c)
    guesses = [y for y in listed if y["how"] == own_accounts.GUESS and not y["why_not"]]
    sure = [y for y in listed if y["why_not"] in (SIGNED_IN, SETTING) or y["how"] == own_accounts.SURE]
    if not guesses or not sure:
        return []
    called = {own_accounts.folded(n) for n in c.get("me.names") or []}.union(*(_all_names(conn, y["handles"]) for y in sure))
    by_id = any(uid.startswith("user") for y in sure for _, uid in y["handles"])
    out = []
    for y in guesses:
        names, has_id = _all_names(conn, y["handles"]), any(uid.startswith("user") for _, uid in y["handles"])
        if not names & called and (names and called or by_id and has_id):
            out.append(y | {"surely": sure[0]["called"][0]})
    return out


def _all_names(conn, handles: list[tuple[int, str]]) -> set[str]:
    """What these are called, in small letters."""
    ids = [uid for _, uid in handles]
    return {own_accounts.folded(n) for n in (*(x for uid in ids for x in (own_names.of_account(conn, uid), _guessed(conn, uid))), *(r[0] for r in conn.execute(
        """SELECT value FROM own_names WHERE kind = 'name' AND 'user' || abs(user_id) = ANY(%(i)s)
           UNION SELECT display_name FROM telegram_account WHERE id = 1 AND 'user' || user_id = ANY(%(i)s)""", {"i": ids}))) if n}


def keep(conn, handle: int) -> bool:
    """It is you: nothing asks about it any more. False when it isn't yours."""
    chats.hold_people(conn)
    me = db.me_person_id(conn)
    together = _together(conn, handle, me)
    for _, uid in together:
        own_accounts.mark(conn, "telegram", uid, me, own_accounts.SURE)
    return bool(together)


def _together(conn, handle: int, me: int | None) -> list[tuple[int, str]]:
    """This handle of yours and those that became yours with it, as (number, id), itself first."""
    return conn.execute(
        """SELECT o.id, o.platform_user_id FROM handles h JOIN handles o ON o.person_id = h.person_id AND o.platform = h.platform
             AND (o.id = h.id OR coalesce(o.came_with, o.id) = coalesce(h.came_with, h.id))
           WHERE h.id = %s AND h.person_id = %s AND h.platform = 'telegram' ORDER BY o.id <> h.id, o.id""", (handle, me)).fetchall()


def _look(conn, handles: list[tuple[int, str]], me: int) -> dict:
    """The chats that change: "wrote" ({chat: how many messages of theirs}), "with" (your one-to-one chats with them), "own"
    (the chats of their account), and "sessions", the conversations that a model read with them as you."""
    p = {"me": me, "h": [h for h, _ in handles]}
    ids = [chat_id for _, uid in handles for chat_id in _direct_ids(uid)]
    wrote = dict(conn.execute(f"SELECT m.chat_id, count(*) FROM messages m JOIN chats ch ON ch.id = m.chat_id WHERE {_THEIRS} GROUP BY 1", p).fetchall())
    own = [r[0] for r in conn.execute("SELECT id FROM chats WHERE account = ANY(%(h)s) ORDER BY id", p)]
    rest = [chat_id for (uid,) in conn.execute("SELECT platform_user_id FROM handles WHERE person_id = %(me)s AND platform = 'telegram' "
                                               "AND NOT id = ANY(%(h)s)", p) for chat_id in _direct_ids(uid)]
    # A chat with yourself, as they were you: theirs by its id, or one that isn't yours by it and that they wrote in
    with_them = [r[0] for r in conn.execute(
        """SELECT id FROM chats WHERE platform = 'telegram' AND kind = 'direct' AND counterpart_person_id = %s AND NOT id = ANY(%s)
             AND (split_part(platform_chat_id, '@', 1) = ANY(%s) OR id = ANY(%s) AND NOT split_part(platform_chat_id, '@', 1) = ANY(%s))
           ORDER BY id""", (me, own, ids, list(wrote), rest))]
    whole = sorted({*own, *with_them, *(r[0] for r in conn.execute(
        "SELECT id FROM chats WHERE id = ANY(%s) AND kind = 'direct'", (list(wrote),)))})
    sessions = [r[0] for r in conn.execute(
        f"""SELECT s.id FROM sessions s WHERE s.chat_id = ANY(%(whole)s)
            UNION SELECT s.id FROM sessions s JOIN chats ch ON ch.id = s.chat_id WHERE s.chat_id = ANY(%(groups)s) AND EXISTS (
              SELECT 1 FROM messages m WHERE m.chat_id = s.chat_id AND m.sent_at BETWEEN s.started_at AND s.ended_at AND {_THEIRS})
            ORDER BY 1""", p | {"whole": whole, "groups": sorted(wrote.keys() - set(whole))})]
    return {"wrote": wrote, "with": with_them, "own": own, "sessions": sessions, "chats": sorted({*wrote, *own, *with_them})}


def _direct_ids(uid: str) -> list[str]:
    """The id that a one-to-one chat with this account or name has here, before any "@"."""
    return [uid.removeprefix("user")] if uid.startswith("user") else [title_hash(uid.removeprefix("name:"))]


def _names(conn, c: cfg.Config, handles: list[tuple[int, str]]) -> tuple[str, list[str]]:
    """(what they are called here from now on, their other names)."""
    found = [n for _, uid in handles if (n := own_names.of_account(conn, uid) or _guessed(conn, uid))]
    found += [r[0] for r in conn.execute(
        "SELECT value FROM own_names WHERE kind = 'name' AND 'user' || user_id = ANY(%s) ORDER BY kept_at DESC, value", ([u for _, u in handles],))]
    found = [n for n in dict.fromkeys(found) if not db.unnamed(n)]
    return (found[0], found[1:]) if found else (f"Unknown {handles[0][1]}", [])


def preview(conn, c: cfg.Config, handle: int) -> dict | None:
    """What taking this one back does, for the page that asks. "shown" stands for all of it (Changed). None when it isn't
    yours any more, and only "why_not" beside its name where it is known from elsewhere (yours)."""
    me = db.me_person_id(conn)
    handles = _together(conn, handle, me)
    if not handles:
        return None
    name, _ = _names(conn, c, handles)
    out = {"id": handle, "name": name, "called": [_called(conn, uid) for _, uid in handles],
           "why_not": next((w for _, uid in handles if (w := _known_from(conn, c, uid))), None)}
    if out["why_not"]:
        return out
    at = _look(conn, handles, me)
    titles = {i: (title or "a chat without a name", kind, counts) for i, title, kind, counts in conn.execute(
        "SELECT id, title, kind, skipped_reason IS NULL FROM chats ch WHERE id = ANY(%s) AND deleted_at IS NULL", (at["chats"],))}
    readings, people = _read_by(conn, at)
    stays = [n for n in conn.execute("SELECT nicknames FROM persons WHERE id = %s", (me,)).fetchone()[0] or []
             if n not in _leaves(conn, c, handles, me)]
    goes = {"messages": sum(at["wrote"].values()), "stop": [titles[i][0] for i in at["own"] if i in titles and titles[i][2]],
            "with": len(at["with"]), "groups": [titles[i][0] for i in at["wrote"] if i in titles and titles[i][1] != "direct" and i not in at["own"]],
            "people": people, "profile": any(kind == "self_profile" for kind in readings.values()),
            "questions": conn.execute("SELECT count(*) FROM questions WHERE read_session_ids && %s::bigint[]", (at["sessions"],)).fetchone()[0],
            "checks": conn.execute("SELECT count(*) FROM check_items WHERE session_id = ANY(%s)", (at["sessions"],)).fetchone()[0],
            "requests": conn.execute("SELECT count(*) FROM outbound_pending WHERE status = 'pending' AND session_ids && %s::bigint[]", (at["sessions"],)).fetchone()[0],
            "picture": _picture(conn, handles, me), "nicknames": stays,
            "joined": conn.execute("SELECT bool_or(came_with IS NOT NULL) FROM handles WHERE id = ANY(%s)", ([h for h, _ in handles],)).fetchone()[0],
            "unknown": conn.execute(f"""SELECT count(*) FROM messages m JOIN chats ch ON ch.id = m.chat_id
                                          WHERE m.sender_person_id = %s AND {_BY} IS NULL""", (me,)).fetchone()[0]}
    return out | goes | {"shown": hashlib.sha256(json.dumps([out["called"], goes, at["chats"]]).encode()).hexdigest()[:32]}


def _picture(conn, handles, me: int) -> bool:
    """Whether the picture kept as yours can be theirs: a pull takes the one of any account of yours."""
    return any(uid.startswith("user") for _, uid in handles) and bool(photos.stored(conn, [me]))


def _leaves(conn, c: cfg.Config, handles, me: int) -> set[str]:
    """The names that go back with them: theirs, unless you have the same one from somewhere else."""
    name, others = _names(conn, c, handles)
    rest = {own_accounts.folded(n) for (uid,) in conn.execute(
        "SELECT platform_user_id FROM handles WHERE person_id = %s AND platform = 'telegram' AND NOT id = ANY(%s)",
        (me, [h for h, _ in handles])) for n in (own_names.of_account(conn, uid), _guessed(conn, uid)) if n}
    rest |= {own_accounts.folded(n) for n in (*(c.get("me.names") or []), c.get("me.display_name")) if n}
    return {n for n in (name, *others) if own_accounts.folded(n) not in rest}


def _read_by(conn, at: dict) -> tuple[dict[int, str], list[str]]:
    """({reading: its kind}, whose), for what was worked out over several conversations with one of these among them: the
    labels, topics and open loops of the people these one-to-one chats are with, and your own profile."""
    read = f"""({eligible.session_ids("f.input_ref")} || {eligible.session_ids("f.payload")})"""
    rows = conn.execute(
        f"""SELECT f.id, f.kind, CASE WHEN f.superseded_by IS NULL THEN p.display_name END
            FROM findings f LEFT JOIN persons p ON p.id = f.person_id
            WHERE (f.kind = 'self_profile' OR f.kind IN ('label', 'topic', 'open_loop')
                     AND f.person_id IN (SELECT counterpart_person_id FROM chats WHERE id = ANY(%(c)s) AND kind = 'direct'))
              AND ({read} && %(s)s::bigint[] OR cardinality({read}) = 0
                   OR EXISTS (SELECT 1 FROM unnest({read}) r(id) WHERE NOT EXISTS (SELECT 1 FROM sessions s WHERE s.id = r.id)))
            ORDER BY f.id""", {"c": at["chats"], "s": at["sessions"]}).fetchall() if at["sessions"] else []
    return {i: kind for i, kind, _ in rows}, sorted({name for _, kind, name in rows if name and kind != "self_profile"})


def take_back(conn, c: cfg.Config, handle: int, shown: str) -> dict | None:
    """This account or name isn't you: what came under it is its sender's again, who becomes a new person. shown: preview()["shown"]
    of the page you confirmed on; raises Changed when it does something else by now, and chats.Busy when an import stores one chat
    for longer than a page waits. None when it isn't yours any more. Returns {"person", "name", "messages"}."""
    chats.hold_people(conn, alone=True, wait_s=chats.PAGE_WAITS_S)
    chats.hold_words(conn)
    me = db.me_person_id(conn)
    q = preview(conn, c, handle)
    if q is None:
        return None
    if q["why_not"] or q["shown"] != shown:
        raise Changed(handle)
    handles = _together(conn, handle, me)
    at = _look(conn, handles, me)
    p = {"me": me, "h": [h for h, _ in handles], "chats": at["chats"], "s": at["sessions"]}
    chats.hold_rows(conn, at["chats"])

    # What was read with them as you goes first, while the chats still say whom they were with. Its conversations are
    # locked by it, so a job that is storing a reading of them is waited for and found.
    outbound.purge_previews(conn, [], at["sessions"])
    readings, _ = _read_by(conn, at)
    if readings:  # older ones retired by these would count as current again (ON DELETE SET NULL)
        conn.execute("UPDATE findings SET superseded_by = id WHERE superseded_by = ANY(%s)", (list(readings),))
        conn.execute("DELETE FROM findings WHERE id = ANY(%s)", (list(readings),))
    conn.execute("DELETE FROM findings WHERE session_id = ANY(%(s)s)", p)
    conn.execute("DELETE FROM embeddings WHERE scope = 'session' AND ref_id = ANY(%(s)s)", p)
    conn.execute("DELETE FROM check_items WHERE session_id = ANY(%(s)s)", p)

    name, others = _names(conn, c, handles)
    leaves = _leaves(conn, c, handles, me)
    if _picture(conn, handles, me):
        photos.delete(conn, me)  # the next pull brings yours
    them = conn.execute("INSERT INTO persons (display_name, nicknames) VALUES (%s, %s) RETURNING id", (name, others)).fetchone()[0]
    p["them"] = them
    moved = conn.execute(f"""UPDATE messages m SET sender_person_id = %(them)s, is_me = false, sent_as = NULL FROM chats ch
                             WHERE ch.id = m.chat_id AND ch.id = ANY(%(chats)s) AND {_THEIRS}""", p).rowcount
    conn.execute("UPDATE handles SET person_id = %(them)s, yours = 'no', came_with = NULL WHERE id = ANY(%(h)s)", p)
    conn.execute("UPDATE chats SET counterpart_person_id = %s WHERE id = ANY(%s)", (them, at["with"]))
    conn.execute("UPDATE follow_ups SET person_id = %s WHERE person_id = %s AND chat_id = ANY(%s)", (them, me, at["with"]))
    # A rebuild keeps who started a conversation that is there (analysis/sessions.py), so it is set here
    conn.execute("""UPDATE sessions s SET initiator_person_id = %(them)s, initiator_is_me = false FROM messages m
                    WHERE s.chat_id = ANY(%(chats)s) AND m.id = s.first_message_id AND m.sender_person_id = %(them)s""", p)
    conn.execute("DELETE FROM chat_members WHERE chat_id = ANY(%(chats)s) AND person_id = %(me)s", p)
    conn.execute("""INSERT INTO chat_members (chat_id, person_id, first_seen, last_seen)
                    SELECT chat_id, sender_person_id, min(sent_at), max(sent_at) FROM messages
                    WHERE chat_id = ANY(%(chats)s) AND sender_person_id IN (%(me)s, %(them)s) AND media_type IS DISTINCT FROM 'service'
                    GROUP BY 1, 2""", p)
    conn.execute("UPDATE persons SET nicknames = ARRAY(SELECT n FROM unnest(nicknames) WITH ORDINALITY u(n, i) WHERE NOT n = ANY(%s) ORDER BY i) "
                 "WHERE id = %s", (list(leaves), me))
    ask.forget_sessions(conn, at["sessions"])

    # The chats of their account don't count any more, and another copy of a small group may do so in their place
    copies = [r[0] for r in conn.execute(
        """SELECT o.id FROM chats o JOIN chats ch ON ch.id = ANY(%s) AND ch.kind = 'group' AND ch.platform = o.platform
             AND split_part(ch.platform_chat_id, '@', 1) = split_part(o.platform_chat_id, '@', 1)
           WHERE o.skipped_reason = %s AND NOT o.id = ANY(%s) ORDER BY o.id""", (at["own"], chat_accounts.SECOND, at["own"]))]
    chat_accounts.settle(conn, me, at["own"])
    counts = chat_accounts.settle(conn, me, copies)
    again = sorted({*at["chats"], *counts})
    if again:
        jobs.enqueue(conn, "post_import", {"chat_ids": again, "reason": "not_me"}, priority=35)
        chats.requeue(conn, again, classify=bool(counts))
    log.info("an account that counted as yours is person %s: %s messages in %s chats", them, moved, len(at["wrote"]))
    return {"person": them, "name": name, "messages": moved}
