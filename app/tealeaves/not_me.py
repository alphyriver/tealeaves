"""Taking an account or a name back that counts as yours but isn't you (#547): the opposite of people_merge.claim_own_handle.

tealeaves takes the first sender it can for you while it knows nobody, and a yes on an import's page can be a wrong one. What
came under that account or name goes back to its sender, who is a person of their own again, marked "no" (own_accounts.py), so
that no later export makes them you or asks. An account and what became yours together with it (handles.came_with) go
back together, as they were one person.

Each message of yours says which handle it counts as yours by (messages.sent_as). One from before 0.14.0 doesn't, until an export
says it (who_sent.py): those stay yours, and the page says how many there are. Where an export says it of someone you took back
before that, they can be taken back once more, with what is left.
"""
from __future__ import annotations

import hashlib
import json
import logging

from . import ask, chat_accounts, chats, config as cfg, db, eligible, jobs, own_accounts, people_actions, photos
from .importers.telegram_html import title_hash
from .privacy import outbound, own_names

log = logging.getLogger(__name__)

BUSY = "tealeaves is busy with an import or another change. Look again in a few minutes."
SIGNED_IN, SETTING, NAME = "signed in", "setting", "name"  # why one can't be taken back here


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
    return [{"id": hs[0][0], "handles": [(h, uid) for h, uid, _ in hs], "called": _all_called(conn, [uid for _, uid, _ in hs]),
             "how": max((h for *_, h in hs), key=_strength), "why_not": next((w for _, uid, _ in hs if (w := _known_from(conn, c, uid))), None)}
            for hs in together.values()]


def yours(conn, c: cfg.Config) -> list[dict]:
    """known(), with how many "messages" each sent. It looks at every message of yours."""
    sent = dict(conn.execute("SELECT sent_as, count(*) FROM messages WHERE sender_person_id = %s GROUP BY 1",
                             (db.me_person_id(conn),)).fetchall())
    return [y | {"messages": sum(sent.get(h, 0) for h, _ in y["handles"])} for y in known(conn, c)]


def _strength(how: str | None) -> int:
    return own_accounts.HOW.index(how) if how in own_accounts.HOW else -1


def _called(conn, uid: str) -> str:
    name = next(iter(_named(conn, uid)), None) or _signed_in_as(conn, uid)
    number = uid.removeprefix("user") if uid.startswith("user") else None
    return f"{name} (Telegram id {number})" if name and number else name or f"Telegram id {number}"


def _signed_in_as(conn, uid: str) -> str | None:
    row = conn.execute("SELECT display_name FROM telegram_account WHERE id = 1 AND 'user' || user_id = %s", (uid,)).fetchone()
    return row and row[0]


def _all_called(conn, uids: list[str]) -> list[str]:
    """What these are called, without a name that one of the ids has too."""
    out = list(dict.fromkeys(_called(conn, uid) for uid in uids))
    return [n for n in out if not any(o.startswith(f"{n} (Telegram id ") for o in out)]


def _guesses(conn, uid: str) -> list[str]:
    """What the imports that took this sender as you called them, the newest first."""
    return [r[0] for r in conn.execute("""SELECT report->'owner_guess'->>'name' FROM imports WHERE report->'owner_guess'->>'id' = %s
                                            AND report->'owner_guess'->>'name' IS NOT NULL ORDER BY id DESC""", (uid,))]


def _named(conn, uid: str) -> list[str]:
    """Every name that an export gives this account or name of yours, the one it is called by first."""
    return [n for n in (own_names.of_account(conn, uid), *_guesses(conn, uid)) if n]


def _known_from(conn, c: cfg.Config, uid: str) -> str | None:
    """Where you said yourself that this is you, so that you change it there first."""
    if uid == own_accounts.typed_id(c):
        return SETTING
    if uid in own_accounts.sure_ids(conn, c):
        return SIGNED_IN
    typed = {own_accounts.folded(n) for n in (*(c.get("me.names") or []), c.get("me.display_name")) if n}
    return NAME if uid.startswith("name:") and own_accounts.folded(uid.removeprefix("name:")) in typed else None


def in_doubt(conn, c: cfg.Config) -> list[dict]:
    """Those that tealeaves took for you from an export before it knew better: you signed in or typed your id since, or said yes
    to another where this one was only a guess. As known() has them, with "surely" for what you are known to be. Two are the same
    when they have a name in common, and nothing is asked where one is only a name and no name is known of the other."""
    listed = known(conn, c)
    open_to = [y for y in listed if not y["why_not"] and y["how"] in (own_accounts.GUESS, own_accounts.EXPORT)]
    if not open_to:
        return []
    here = {uid for y in listed for _, uid in y["handles"]}
    # One you signed in with or typed says it before anything of it is stored
    given = [y for y in listed if y["why_not"] in (SIGNED_IN, SETTING)] + [
        {"handles": [(0, uid)], "called": [_called(conn, uid)]} for uid in sorted(own_accounts.sure_ids(conn, c) - here)]
    said = given + [y for y in listed if y["why_not"] == NAME or y["how"] == own_accounts.SURE and not y["why_not"]]
    out = []
    for y in open_to:
        sure = said if y["how"] == own_accounts.GUESS else given
        called = {own_accounts.folded(n) for n in c.get("me.names") or []}.union(*(_all_names(conn, x["handles"]) for x in sure))
        names = _all_names(conn, y["handles"])
        by_id = all(any(uid.startswith("user") for _, uid in hs) for hs in (y["handles"], [h for x in sure for h in x["handles"]]))
        if sure and not names & called and (names and called or by_id):
            out.append(y | {"surely": sure[0]["called"][0]})
    return out


def _all_names(conn, handles: list[tuple[int, str]]) -> set[str]:
    """What these are called, in small letters."""
    ids = [uid for _, uid in handles]
    return {own_accounts.folded(n) for n in (*(x for uid in ids for x in _named(conn, uid)), *(r[0] for r in conn.execute(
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


def left_over(conn) -> dict[int, int]:
    """{handle of someone you took back: how many messages of theirs still count as yours}, as an export said since."""
    return dict(conn.execute("""SELECT m.sent_as, count(*) FROM messages m JOIN handles h ON h.id = m.sent_as
                                WHERE m.sender_person_id = %s AND h.person_id <> m.sender_person_id AND h.yours = 'no' GROUP BY 1""",
                             (db.me_person_id(conn),)).fetchall())


def give_back(conn, pid: int) -> None:
    """Before someone you took back is forgotten or deleted: what an export said since is theirs becomes theirs. The caller holds
    the people alone, and the index of words (chats.hold_words)."""
    if ids := [h for (h,) in conn.execute("SELECT id FROM handles WHERE person_id = %s AND yours = 'no'", (pid,))]:
        conn.execute("UPDATE messages SET sender_person_id = %s, is_me = false, sent_as = NULL WHERE sender_person_id = %s AND sent_as = ANY(%s)",
                     (pid, db.me_person_id(conn), ids))


def _taken_back(conn, handles: list[tuple[int, str]], me: int | None) -> int | None:
    """The person whom these went back to, where they did."""
    row = conn.execute("SELECT person_id FROM handles WHERE id = %s AND person_id <> %s", (handles[0][0], me)).fetchone()
    return row and row[0]


def _together(conn, handle: int, me: int | None) -> list[tuple[int, str]]:
    """This handle of yours and those that became yours with it, as (number, id), itself first. Or those of someone you took
    back of whom something is left."""
    if handle in (left := left_over(conn)):
        return conn.execute("""SELECT id, platform_user_id FROM handles WHERE platform = 'telegram' AND id = ANY(%(l)s)
                                 AND person_id = (SELECT person_id FROM handles WHERE id = %(h)s) ORDER BY id <> %(h)s, id""",
                            {"l": list(left), "h": handle}).fetchall()
    return conn.execute(
        """SELECT o.id, o.platform_user_id FROM handles h JOIN handles o ON o.person_id = h.person_id AND o.platform = h.platform
             AND (o.id = h.id OR coalesce(o.came_with, o.id) = coalesce(h.came_with, h.id))
           WHERE h.id = %s AND h.person_id = %s AND h.platform = 'telegram' ORDER BY o.id <> h.id, o.id""", (handle, me)).fetchall()


_THEIRS = "m.sender_person_id = %(me)s AND m.sent_as = ANY(%(h)s)"  # a message m that counts as yours by one of these handles


def _look(conn, handles: list[tuple[int, str]], me: int) -> dict:
    """The chats that change: "wrote" ({chat: how many messages of theirs}), "with" (your one-to-one chats with them), "own"
    (the chats of their account), "mine" (your chats with someone else that their export was taken into, and large groups that you
    wrote in too, which count as of their account), and "sessions", the conversations that a model read with them as you."""
    p = {"me": me, "h": [h for h, _ in handles], "ids": [chat_id for _, uid in handles for chat_id in _direct_ids(uid)]}
    wrote = dict(conn.execute(f"SELECT m.chat_id, count(*) FROM messages m WHERE {_THEIRS} GROUP BY 1", p).fetchall())
    not_theirs = "EXISTS (SELECT 1 FROM messages m WHERE m.chat_id = ch.id AND m.sender_person_id = %(me)s AND NOT coalesce(m.sent_as = ANY(%(h)s), false))"
    mine, large = {}, set()
    for i, m, shared in conn.execute(  # a large group is one chat for every account in it, and has the first that it was seen with
        f"""SELECT ch.id, (ch.kind = 'direct' AND ch.counterpart_person_id IS DISTINCT FROM %(me)s OR ch.shared_numbers) AND {not_theirs},
                   ch.shared_numbers FROM chats ch WHERE ch.account = ANY(%(h)s) ORDER BY ch.id""", p):
        mine[i] = m
        large |= {i} if shared and m else set()
    p |= {"wrote": list(wrote), "rest": [chat_id for (uid,) in conn.execute(
        "SELECT platform_user_id FROM handles WHERE person_id = %(me)s AND platform = 'telegram' AND NOT id = ANY(%(h)s)", p) for chat_id in _direct_ids(uid)]}
    # One from before, whose account isn't noted. Of the chats of two, theirs are those with you, which have your id, and those in
    # which you didn't write. Nothing tells it of a group, which you can be in without writing, so that goes on counting
    mine |= {r[0]: False for r in conn.execute(
        f"""SELECT ch.id FROM chats ch WHERE ch.platform = 'telegram' AND ch.account IS NULL AND ch.kind IN ('direct', 'bot') AND ch.deleted_at IS NULL
              AND NOT ch.excluded AND ch.id = ANY(%(wrote)s) AND (split_part(ch.platform_chat_id, '@', 1) = ANY(%(rest)s)
                OR ch.counterpart_person_id IS DISTINCT FROM %(me)s AND NOT split_part(ch.platform_chat_id, '@', 1) = ANY(%(ids)s) AND NOT {not_theirs})
            ORDER BY ch.id""", p) if not chat_accounts.looks_mixed(conn, r[0], me, _taken_back(conn, handles, me))}
    own = p["own"] = [i for i, m in mine.items() if not m]
    # A chat with yourself, as they were you: theirs by its id, or one that isn't yours by it and that they wrote in. Yours
    # with them can have gone into the row of their Saved Messages, which has the same id
    with_them = [r[0] for r in conn.execute(
        f"""SELECT ch.id FROM chats ch WHERE ch.platform = 'telegram' AND ch.counterpart_person_id = %(me)s AND NOT ch.id = ANY(%(own)s)
              AND (ch.kind = 'direct' OR ch.kind = 'saved' AND {not_theirs})
              AND (split_part(ch.platform_chat_id, '@', 1) = ANY(%(ids)s)
                   OR ch.id = ANY(%(wrote)s) AND NOT split_part(ch.platform_chat_id, '@', 1) = ANY(%(rest)s))
            ORDER BY ch.id""", p)]
    whole = sorted({*(mine.keys() - large), *with_them, *(r[0] for r in conn.execute("SELECT id FROM chats WHERE id = ANY(%(wrote)s) AND kind = 'direct'", p))})
    sessions = [r[0] for r in conn.execute(
        f"""SELECT s.id FROM sessions s WHERE s.chat_id = ANY(%(whole)s)
            UNION SELECT s.id FROM sessions s WHERE s.chat_id = ANY(%(groups)s) AND EXISTS (
              SELECT 1 FROM messages m WHERE m.chat_id = s.chat_id AND m.sent_at BETWEEN s.started_at AND s.ended_at AND {_THEIRS})
            ORDER BY 1""", p | {"whole": whole, "groups": sorted(wrote.keys() - set(whole))})]
    return {"wrote": wrote, "with": with_them, "own": own, "mine": [i for i, m in mine.items() if m], "sessions": sessions,
            "chats": sorted({*wrote, *mine, *with_them})}


def _stood_back(conn, at: dict, handles: list[tuple[int, str]], me: int) -> tuple[list[int], list[int]]:
    """The chats that may count once theirs don't: another copy of a small group, or one whose export didn't say whose it was
    where you have no copy, and with nobody known to be you any more, those of accounts that nothing is asked about. Then
    those that stay out, as you kept the copy that counted out."""
    h = [n for n, _ in handles]
    rows = conn.execute(
        """SELECT o.id, bool_or(ch.excluded), o.account IS NULL, bool_or(EXISTS (
                    SELECT 1 FROM chats y JOIN handles yh ON yh.id = y.account WHERE y.platform = o.platform AND y.kind = o.kind AND y.deleted_at IS NULL
                      AND split_part(y.platform_chat_id, '@', 1) = split_part(o.platform_chat_id, '@', 1) AND yh.person_id = %s AND NOT yh.id = ANY(%s)))
           FROM chats o JOIN chats ch ON ch.id = ANY(%s) AND ch.platform = o.platform AND ch.kind = o.kind
             AND split_part(ch.platform_chat_id, '@', 1) = split_part(o.platform_chat_id, '@', 1)
           WHERE NOT o.id = ANY(%s) AND o.deleted_at IS NULL AND (o.skipped_reason = %s OR o.skipped_reason = %s AND o.account IS NULL)
           GROUP BY o.id ORDER BY o.id""", (me, h, at["own"], at["own"], chat_accounts.SECOND, chat_accounts.OTHER)).fetchall()
    rows = [r for r in rows if not (r[2] and r[3])]
    back = [r[0] for r in rows if not r[1]]
    if not conn.execute("SELECT EXISTS (SELECT 1 FROM handles WHERE person_id = %s AND NOT id = ANY(%s))", (me, h)).fetchone()[0]:
        back += [r[0] for r in conn.execute(
            """SELECT ch.id FROM chats ch JOIN handles h ON h.id = ch.account WHERE ch.skipped_reason = %s AND NOT h.id = ANY(%s)
                 AND coalesce(h.yours, '') NOT IN ('ask', 'no') ORDER BY ch.id""", (chat_accounts.OTHER, h))]
    return back, [r[0] for r in rows if r[1]]


def _left_out(conn, stop: list[int], handles: list[tuple[int, str]], me: int) -> list[str]:
    """Groups of theirs that counted, where no account of yours has a copy here: you can be in them too. Then yours was left out while
    theirs counted (chat_accounts.SECOND), or what you had of it from before 0.14.0 went as theirs had the same (take_out)."""
    return [r[0] for r in conn.execute(
        """SELECT DISTINCT coalesce(ch.title, 'a chat without a name') FROM chats ch WHERE ch.id = ANY(%(stop)s) AND ch.kind = 'group'
             AND NOT EXISTS (SELECT 1 FROM chats o JOIN handles h ON h.id = o.account WHERE o.platform = ch.platform AND o.id <> ch.id
               AND split_part(o.platform_chat_id, '@', 1) = split_part(ch.platform_chat_id, '@', 1)
               AND EXISTS (SELECT 1 FROM messages WHERE chat_id = o.id) AND h.person_id = %(me)s AND NOT h.id = ANY(%(h)s)) ORDER BY 1""",
        {"stop": stop, "me": me, "h": [h for h, _ in handles]})]


def _direct_ids(uid: str) -> list[str]:
    """The id that a one-to-one chat with this account or name has here, before any "@"."""
    return [uid.removeprefix("user")] if uid.startswith("user") else [title_hash(uid.removeprefix("name:"))]


def _names(conn, c: cfg.Config, handles: list[tuple[int, str]]) -> tuple[str, list[str]]:
    """(what they are called here from now on, their other names)."""
    named = [_named(conn, uid) for _, uid in handles]
    found = [n[0] for n in named if n] + [x for n in named for x in n[1:]]
    found += [r[0] for r in conn.execute(
        "SELECT value FROM own_names WHERE kind = 'name' AND 'user' || user_id = ANY(%s) ORDER BY kept_at DESC, value", ([u for _, u in handles],))]
    found += [r[0] for r in conn.execute(  # what you call them, where nothing else has a name
        """SELECT title FROM chats WHERE platform = 'telegram' AND kind IN ('direct', 'saved') AND split_part(platform_chat_id, '@', 1) = ANY(%s)
             AND deleted_at IS NULL AND title IS NOT NULL AND counterpart_person_id = %s AND NOT coalesce(account = ANY(%s), false) ORDER BY id""",
        ([i for _, uid in handles for i in _direct_ids(uid)], db.me_person_id(conn), [h for h, _ in handles]))] if not found else []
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
    known_by = next(((uid, w) for _, uid in handles if (w := _known_from(conn, c, uid))), (None, None))
    person = _taken_back(conn, handles, me)
    name = conn.execute("SELECT display_name FROM persons WHERE id = %s", (person,)).fetchone()[0] if person else name
    out = {"id": handle, "name": name, "called": _all_called(conn, [uid for _, uid in handles]), "why_not": known_by[1], "again_for": person}
    if known_by[1]:
        return out | {"called": [_called(conn, known_by[0])]}
    at = _look(conn, handles, me)
    titles = {i: (title or "a chat without a name", kind, counts) for i, title, kind, counts in conn.execute(
        "SELECT id, title, kind, skipped_reason IS NULL FROM chats ch WHERE id = ANY(%s) AND deleted_at IS NULL", (at["chats"],))}
    readings, people = _read_by(conn, at)
    stop, back = [i for i in at["own"] if i in titles and titles[i][2]], _stood_back(conn, at, handles, me)[0]
    joined, kept_out = conn.execute("SELECT bool_or(came_with IS NOT NULL), CASE WHEN bool_or(kept_out) THEN true WHEN bool_or(kept_out IS NULL) THEN NULL ELSE false END "
                                    "FROM handles WHERE id = ANY(%s)", ([h for h, _ in handles],)).fetchone()
    again = {r[0] for r in conn.execute("""SELECT p.display_name FROM persons p JOIN chats ch ON ch.counterpart_person_id = p.id
                                           WHERE ch.kind = 'direct' AND ch.skipped_reason IS NULL AND NOT ch.id = ANY(%s)""", (stop,))}
    stays = [n for n in conn.execute("SELECT nicknames FROM persons WHERE id = %s", (me,)).fetchone()[0] or []
             if n not in _leaves(conn, c, handles, me)]
    elsewhere = [titles[i][0] for i in at["wrote"] if i in titles and i not in at["own"] and i not in at["with"]]
    # Groups from before in which you wrote nothing else: nothing says whether you are in them too
    maybe = [title or "a chat without a name" for (title,) in conn.execute(
        """SELECT title FROM chats ch WHERE id = ANY(%(w)s) AND kind = 'group' AND account IS NULL AND skipped_reason IS NULL AND NOT EXISTS (
              SELECT 1 FROM messages m WHERE m.chat_id = ch.id AND m.sender_person_id = %(me)s AND NOT coalesce(m.sent_as = ANY(%(h)s), false))
            ORDER BY title, id""", {"w": list(at["wrote"]), "me": me, "h": [h for h, _ in handles]})]
    counting = [i for i in at["chats"] if i in titles and i not in at["own"] and (titles[i][2] or i in back)]
    # And chats of two that go on counting, as messages in them are from nobody knows which account
    unsure = [titles[i][0] for i in counting if i not in at["with"] and titles[i][1] in ("direct", "bot") and not conn.execute(
        "SELECT EXISTS (SELECT 1 FROM messages WHERE chat_id = %s AND sender_person_id = %s AND sent_as IS NOT NULL AND NOT sent_as = ANY(%s))",
        (i, me, [h for h, _ in handles])).fetchone()[0]]
    silent = conn.execute("""SELECT count(*) FROM chats ch WHERE kind = 'direct' AND mixed AND account IS NULL AND skipped_reason IS NULL AND counterpart_person_id <> %s
                               AND EXISTS (SELECT 1 FROM messages WHERE chat_id = ch.id)
                               AND NOT EXISTS (SELECT 1 FROM messages WHERE chat_id = ch.id AND sender_person_id = %s)""", (me, me)).fetchone()[0]
    p = {"s": at["sessions"], "f": list(readings), "stop": stop, "h": [h for h, _ in handles], "me": me}

    def count(sql: str) -> int:
        return conn.execute(f"SELECT count(*) FROM {sql}", p).fetchone()[0]

    goes = {"messages": sum(at["wrote"].values()), "stop": [titles[i][0] for i in stop], "elsewhere": elsewhere,
            "maybe": maybe, "unsure": unsure, "silent": silent, "only_elsewhere": len(elsewhere) == len(at["wrote"]), "with": sum(i in titles and (titles[i][2] or i in back) for i in at["with"]),
            "back": sorted({title or "a chat without a name" for (title,) in conn.execute("SELECT title FROM chats WHERE id = ANY(%s)", (back,))}),
            "left_out": _left_out(conn, stop, handles, me),
            "people": [n for n in people if n in again], "people_gone": [n for n in people if n not in again],
            "profile": any(kind == "self_profile" for kind in readings.values()), "you_stay": count("handles WHERE person_id = %(me)s AND NOT id = ANY(%(h)s)") > 0,
            "summaries": count("findings WHERE kind = 'summary' AND superseded_by IS NULL AND session_id = ANY(%(s)s)"),
            "questions": count("questions WHERE read_session_ids && %(s)s::bigint[]"),
            "checks": count("check_items WHERE session_id = ANY(%(s)s) OR finding_id = ANY(%(f)s)"),
            "requests": outbound.made_from(conn, [], at["sessions"]),
            "follow_ups": count("follow_ups WHERE chat_id = ANY(%(stop)s) AND state IN ('kept', 'snoozed')"),
            "kept": count("""follow_ups u WHERE u.state IN ('kept', 'snoozed') AND NOT u.chat_id = ANY(%(stop)s) AND EXISTS (
                             SELECT 1 FROM follow_up_messages l JOIN messages m ON m.id = l.message_id WHERE l.follow_up_id = u.id AND l.role = 'source' AND """ + _THEIRS + ")"),
            "picture": person is None and _picture(conn, handles, me), "signed_in": count("telegram_account WHERE id = 1 AND user_id IS NOT NULL") > 0, "nicknames": stays,
            "joined": joined, "kept_out": kept_out,
            "unknown": count("messages WHERE sender_person_id = %(me)s AND sent_as IS NULL")}
    return out | goes | {"shown": hashlib.sha256(json.dumps([out["called"], goes, at["chats"]]).encode()).hexdigest()[:32]}


def _picture(conn, handles, me: int) -> bool:
    """Whether the picture kept as yours can be theirs: a pull takes the one of any account of yours."""
    return any(uid.startswith("user") for _, uid in handles) and bool(photos.stored(conn, [me]))


def _leaves(conn, c: cfg.Config, handles, me: int) -> set[str]:
    """The names that go back with them: theirs, unless you have the same one from somewhere else."""
    name, others = _names(conn, c, handles)
    rest = {own_accounts.folded(n) for (uid,) in conn.execute(
        "SELECT platform_user_id FROM handles WHERE person_id = %s AND platform = 'telegram' AND NOT id = ANY(%s)",
        (me, [h for h, _ in handles])) for n in _named(conn, uid)}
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
    conn.execute("DELETE FROM check_items WHERE session_id = ANY(%s) OR finding_id = ANY(%s)", (at["sessions"], list(readings)))
    if readings:  # older ones retired by these would count as current again (ON DELETE SET NULL)
        conn.execute("UPDATE findings SET superseded_by = id WHERE superseded_by = ANY(%s)", (list(readings),))
        conn.execute("DELETE FROM findings WHERE id = ANY(%s)", (list(readings),))

    name, others = _names(conn, c, handles)
    leaves = _leaves(conn, c, handles, me)
    them = q["again_for"]
    if them is None and _picture(conn, handles, me):
        photos.delete(conn, me)  # the next pull brings yours
    them = them or conn.execute("INSERT INTO persons (display_name, nicknames) VALUES (%s, %s) RETURNING id", (name, others)).fetchone()[0]
    p["them"] = them
    moved = conn.execute(f"UPDATE messages m SET sender_person_id = %(them)s, is_me = false, sent_as = NULL WHERE m.chat_id = ANY(%(chats)s) AND {_THEIRS}", p).rowcount
    # What a model said of later messages, by who wrote them, and that it read them: it reads them again
    conn.execute("DELETE FROM follow_up_messages l USING messages m WHERE m.id = l.message_id AND m.chat_id = ANY(%(chats)s) AND l.role = 'later'", p)
    conn.execute("DELETE FROM follow_up_reads r USING messages m WHERE m.id = r.message_id AND m.chat_id = ANY(%(chats)s)", p)
    conn.execute("DELETE FROM follow_up_read_to WHERE chat_id = ANY(%(chats)s)", p)
    back, stay_out = _stood_back(conn, at, handles, me)
    if q["left_out"]:  # the same files can be uploaded again, for your copy
        conn.execute("UPDATE imports SET file_hash = NULL WHERE file_hash IS NOT NULL")
    conn.execute("UPDATE handles SET person_id = %(them)s, yours = 'no', came_with = NULL, kept_out = false WHERE id = ANY(%(h)s)", p)
    conn.execute("UPDATE chats SET counterpart_person_id = %s, kind = 'direct' WHERE id = ANY(%s)", (them, at["with"]))
    # One that has yours too is as one from before, which two accounts were mixed in: it counts as long as anything is left in it
    conn.execute("""UPDATE chats ch SET pulled_to = CASE WHEN shared_numbers THEN 0 END, mixed = NOT shared_numbers, account = CASE WHEN shared_numbers THEN (
                      SELECT m.sent_as FROM messages m WHERE m.chat_id = ch.id AND m.is_me GROUP BY 1 ORDER BY m.sent_as IS NULL, count(*) DESC, 1 LIMIT 1) END
                    WHERE id = ANY(%s)""", (at["mine"],))
    conn.execute("UPDATE follow_ups SET person_id = %s WHERE person_id = %s AND chat_id = ANY(%s)", (them, me, at["with"]))
    # The conversations are made anew, with ids of their own: a job that is reading one of them now can't store what it read
    # with them as you, as nothing else about the conversation would tell it
    conn.execute("DELETE FROM embeddings WHERE scope = 'session' AND ref_id = ANY(%(s)s)", p)
    ask.forget_sessions(conn, at["sessions"])
    conn.execute("DELETE FROM sessions WHERE id = ANY(%(s)s)", p)
    conn.execute("DELETE FROM chat_members WHERE chat_id = ANY(%(chats)s) AND person_id IN (%(me)s, %(them)s)", p)
    conn.execute("""INSERT INTO chat_members (chat_id, person_id, first_seen, last_seen)
                    SELECT chat_id, sender_person_id, min(sent_at), max(sent_at) FROM messages
                    WHERE chat_id = ANY(%(chats)s) AND sender_person_id IN (%(me)s, %(them)s) AND media_type IS DISTINCT FROM 'service'
                    GROUP BY 1, 2""", p)
    conn.execute("UPDATE persons SET nicknames = ARRAY(SELECT n FROM unnest(nicknames) WITH ORDINALITY u(n, i) WHERE NOT n = ANY(%s) ORDER BY i) "
                 "WHERE id = %s", (list(leaves), me))

    # The chats of their account don't count any more, and what stood back for them may, as if they had never been yours
    conn.execute("UPDATE chats SET account = %s WHERE id = ANY(%s) AND account IS NULL", (handles[0][0], at["own"]))
    chat_accounts.settle(conn, me, at["own"])
    conn.execute("UPDATE chats SET excluded = true, skipped_reason = 'excluded' WHERE id = ANY(%s)", (stay_out,))
    chat_accounts.take_plain_id(conn, [*at["mine"], *back])
    counts = chat_accounts.settle(conn, me, {*at["mine"], *back})
    again = sorted({*at["chats"], *counts})
    if again:
        jobs.enqueue(conn, "post_import", {"chat_ids": again, "reason": "not_me"}, priority=35)
        chats.requeue(conn, again, classify=bool(counts))
    if q["kept_out"]:
        people_actions.act(conn, "exclude", [them])
    log.info("an account that counted as yours is person %s: %s messages in %s chats", them, moved, len(at["wrote"]))
    return {"person": them, "name": q["name"], "messages": moved}
