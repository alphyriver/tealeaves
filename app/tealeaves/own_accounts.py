"""Which Telegram accounts and names are yours, how tealeaves knows it, and the ones it asks about (#550).

Once you are known, nothing in an export makes another account or name yours by itself, as someone else's export of their
own chats looks like one from another account of yours. The import's page asks. Until you answer, and after a no, that
sender is someone else. The question is a mark on the sender's handle (handles.yours, migration 064), so it goes with them
when they are forgotten, or deleted with their last chat.
"""
from __future__ import annotations

import hashlib
import json
import re

from . import chats, config as cfg, db, people_merge
from .privacy import own_names

GUESS, EXPORT, SURE = HOW = ("guess", "export", "sure")  # how a handle of yours is known, the weakest first
ASK, NO = "ask", "no"                                    # on someone else's handle
BUSY = "An import is storing a long chat right now, so your answer wasn't saved. Try again in a few minutes."


class Changed(RuntimeError):
    """What a yes takes along isn't what the page said, or the page never said it."""


def typed_id(c: cfg.Config) -> str | None:
    """The id in the settings."""
    uid = str(c.get("me.telegram_user_id") or "").removeprefix("user")
    return f"user{uid}" if uid else None


def sure_ids(conn, c: cfg.Config) -> set[str]:
    """The ids of your accounts that you gave yourself: the one in the settings, and the one you signed in with."""
    row = conn.execute("SELECT user_id FROM telegram_account WHERE id = 1 AND user_id IS NOT NULL").fetchone()
    return {uid for uid in (typed_id(c), row and f"user{row[0]}") if uid}


def handles(conn) -> set[str]:
    """The Telegram ids that are stored as yours, and the names from HTML exports ("name:...")."""
    return {r[0] for r in conn.execute("SELECT platform_user_id FROM handles WHERE platform = 'telegram' AND person_id = %s",
                                       (db.me_person_id(conn),))}


def handle(conn, platform_user_id: str, platform: str = "telegram") -> int | None:
    """The number of the handle with this id."""
    row = conn.execute("SELECT id FROM handles WHERE platform = %s AND platform_user_id = %s", (platform, platform_user_id)).fetchone()
    return row and row[0]


def names(conn, c: cfg.Config) -> set[str]:
    """What you are called, in small letters: from the accounts that are yours, and what you typed in the settings. Names that
    were kept from an export of an account that isn't yours here (own_names) don't count."""
    yours = sure_ids(conn, c) | (stored := handles(conn))
    found = [n.removeprefix("name:") for n in stored if n.startswith("name:")]
    found += [r[0] for r in conn.execute(
        """SELECT value FROM own_names WHERE kind = 'name' AND 'user' || abs(user_id) = ANY(%(ids)s)
           UNION SELECT display_name FROM telegram_account WHERE id = 1 AND 'user' || user_id = ANY(%(ids)s)
           UNION SELECT report->'owner_guess'->>'name' FROM imports WHERE report->'owner_guess'->>'id' = ANY(%(ids)s)""",
        {"ids": list(yours)})]
    return {folded(n) for n in (*found, *(c.get("me.names") or []), c.get("me.display_name")) if n and not db.unnamed(n)}


def folded(name: str | None) -> str:
    return " ".join((name or "").split()).casefold()


def mark(conn, platform: str, platform_user_id: str, me: int, how: str) -> None:
    """Note how a handle of yours is known, unless it is known by something better."""
    conn.execute("""UPDATE handles SET yours = %(how)s WHERE platform = %(p)s AND platform_user_id = %(u)s AND person_id = %(me)s
                      AND coalesce(array_position(%(all)s, yours), 0) < array_position(%(all)s, %(how)s)""",
                 {"how": how, "p": platform, "u": platform_user_id, "me": me, "all": list(HOW)})


def ask(conn, platform: str, platform_user_id: str) -> int | None:
    """Ask whether this sender, who is stored as someone else, is you, unless you said no already. The handle's number, or
    None where there is nobody to ask about: nothing of them is stored, or they are you or forgotten."""
    row = conn.execute(
        """UPDATE handles h SET yours = CASE h.yours WHEN 'no' THEN 'no' ELSE 'ask' END FROM persons p WHERE p.id = h.person_id AND p.forgotten_at IS NULL
             AND h.platform = %s AND h.platform_user_id = %s AND h.person_id IS DISTINCT FROM %s RETURNING h.id""",
        (platform, platform_user_id, db.me_person_id(conn))).fetchone()
    return row and row[0]


def refused(conn, platform_user_id: str) -> bool:
    """Whether you said that this sender isn't you."""
    return conn.execute("SELECT EXISTS (SELECT 1 FROM handles WHERE platform = 'telegram' AND platform_user_id = %s "
                        "AND yours = 'no')", (platform_user_id,)).fetchone()[0]


def may_be_refused(conn, called) -> bool:
    """Whether someone you said isn't you has one of these names: an export of another kind knows them by another id, so
    that nobody is taken as you by it, and the page asks."""
    names = {folded(n) for n in called if n}
    return bool(names) and any(folded(n) in names for (n,) in conn.execute(
        """WITH no AS (SELECT h.person_id, h.platform_user_id AS uid FROM handles h JOIN persons p ON p.id = h.person_id
                       WHERE h.platform = 'telegram' AND h.yours = 'no' AND p.forgotten_at IS NULL)
           SELECT p.display_name FROM persons p JOIN no ON no.person_id = p.id
           UNION SELECT unnest(p.nicknames) FROM persons p JOIN no ON no.person_id = p.id
           UNION SELECT substr(uid, 6) FROM no WHERE uid LIKE 'name:%'
           UNION SELECT o.value FROM own_names o JOIN no ON no.uid = 'user' || abs(o.user_id) WHERE o.kind = 'name'"""))


def someone_elses(conn, platform_user_id: str) -> bool:
    """Whether this sender is stored as another person, who isn't forgotten."""
    return conn.execute("""SELECT EXISTS (SELECT 1 FROM handles h JOIN persons p ON p.id = h.person_id WHERE h.platform = 'telegram'
                             AND h.platform_user_id = %s AND p.forgotten_at IS NULL AND p.id IS DISTINCT FROM %s)""",
                        (platform_user_id, db.me_person_id(conn))).fetchone()[0]


def has_yours_on_it(conn, platform_user_id: str) -> bool:
    """Whether something you added hangs on the person this sender is stored as, which joining them to you would take."""
    return conn.execute(
        """SELECT EXISTS (SELECT 1 FROM handles h JOIN persons p ON p.id = h.person_id WHERE h.platform = 'telegram'
                AND h.platform_user_id = %s AND p.forgotten_at IS NULL AND p.id IS DISTINCT FROM %s
                AND (p.notes IS NOT NULL OR p.relationship_tag IS NOT NULL OR p.tracked OR p.excluded OR cardinality(p.nicknames) > 0
                     OR EXISTS (SELECT 1 FROM questions q WHERE q.person_id = p.id)
                     OR EXISTS (SELECT 1 FROM annotations a WHERE a.person_id = p.id)
                     OR EXISTS (SELECT 1 FROM follow_ups u WHERE u.person_id = p.id)
                     OR EXISTS (SELECT 1 FROM person_merges m WHERE m.person_id = p.id)))""",
        (platform_user_id, db.me_person_id(conn))).fetchone()[0]


def question(conn, handle: int) -> dict | None:
    """What an import's page and the question's own page say about a sender it asked about: who they are, your answer
    ("ask" while there is none, "yes" or "no"), whether they only wrote in a group, so that no export need be theirs
    ("in_group"), and what a yes joins to you and takes away, all of it (#550). "shown" stands for that list, so that a yes
    given to an older one is told apart. None when they are gone or forgotten."""
    row = conn.execute(
        """SELECT h.platform_user_id, h.yours, p.id, p.display_name, p.tracked, p.notes, p.relationship_tag,
                  (SELECT count(*) FROM messages m WHERE m.sender_person_id = p.id),
                  (SELECT count(*) FROM messages m WHERE m.sender_person_id = p.id AND NOT EXISTS (
                     SELECT 1 FROM imports i WHERE i.id = m.import_id AND i.report->>'asked' = h.id::text)),
                  EXISTS (SELECT 1 FROM findings f WHERE f.person_id = p.id),
                  EXISTS (SELECT 1 FROM annotations a WHERE a.person_id = p.id) OR EXISTS (SELECT 1 FROM follow_ups u WHERE u.person_id = p.id),
                  (SELECT count(DISTINCT ch.id) FROM chats ch JOIN messages m ON m.chat_id = ch.id
                   WHERE ch.counterpart_person_id = p.id AND NOT EXISTS (
                     SELECT 1 FROM imports i WHERE i.id = m.import_id AND i.report->>'asked' = h.id::text)),
                  p.excluded, (SELECT count(*) FROM questions qu WHERE qu.person_id = p.id),
                  EXISTS (SELECT 1 FROM person_merges pm WHERE pm.person_id = p.id),
                  EXISTS (SELECT 1 FROM person_photos ph WHERE ph.person_id = p.id) AND EXISTS (
                    SELECT 1 FROM person_photos ph WHERE ph.person_id = %s),
                  ARRAY(SELECT o.platform_user_id FROM handles o WHERE o.person_id = p.id AND o.id <> h.id ORDER BY o.id),
                  p.nicknames, (SELECT bool_and(coalesce(i.report->>'asked_in_group', 'false') = 'true') FROM imports i
                                WHERE i.report->>'asked' = h.id::text)
           FROM handles h JOIN persons p ON p.id = h.person_id
           WHERE h.id = %s AND h.platform = 'telegram' AND p.forgotten_at IS NULL""", (me := db.me_person_id(conn), handle)).fetchone()
    if row is None:
        return None
    (uid, yours, pid, name, tracked, notes, tag, messages, before, read, saved, chats_before, kept_out, questions, merged,
     photo, others, nicknames, in_group) = row
    q = {"id": handle, "number": uid.removeprefix("user") if uid.startswith("user") else None, "in_group": bool(in_group),
         "called": uid.removeprefix("name:")}  # in an HTML export, also where you renamed them here
    if pid == me:
        return q | {"answer": "yes", "name": own_names.of_account(conn, uid)}
    if yours not in (ASK, NO):  # a later merge or import settled it otherwise
        return None
    if re.fullmatch(r"unknown(?:\s+\S+)?", name.strip(), re.IGNORECASE):  # the importer's placeholder
        name = "a sender without a name"
    lost = [words for there, words in ((notes, "your notes"), (tag, "the tag"), (tracked, "tracking"),
                                       (photo, "their picture"), (merged, "the list of who was merged into them"),
                                       (read, "what was read from their conversations")) if there]
    goes = {"before": before, "lost": lost, "saved": saved, "chats": chats_before, "questions": questions, "kept_out": kept_out,
            "nicknames": bool(nicknames),
            "others": ["Telegram id " + o.removeprefix("user") if o.startswith("user") else "the name " + o.removeprefix("name:")
                       for o in others]}
    return q | goes | {"answer": "no" if yours == NO else "ask", "person": pid, "name": name, "messages": messages,
                       "confirm": any(goes.values()),
                       "shown": hashlib.sha256(json.dumps([pid, name, goes, notes, tag, nicknames], sort_keys=True).encode()).hexdigest()[:32]}


def open_questions(conn) -> list[dict]:
    """The questions you haven't answered, the oldest first."""
    ids = [r[0] for r in conn.execute("SELECT id FROM handles WHERE platform = 'telegram' AND yours = 'ask' ORDER BY id")]
    return [q for i in ids if (q := question(conn, i)) and q["answer"] == "ask"]


def refused_ones(conn) -> list[dict]:
    """The senders you said aren't you, the oldest first."""
    ids = [r[0] for r in conn.execute("SELECT id FROM handles WHERE platform = 'telegram' AND yours = 'no' ORDER BY id")]
    return [q for i in ids if (q := question(conn, i)) and q["answer"] == "no"]


def import_of(conn, handle: int) -> int | None:
    """The newest import that asked about this handle, before those where they only wrote in a group: its page lists the chats."""
    row = conn.execute("""SELECT id FROM imports WHERE report->>'asked' = %s
                          ORDER BY coalesce(report->>'asked_in_group', 'false') = 'true', id DESC LIMIT 1""", (str(handle),)).fetchone()
    return row and row[0]


def say_no(conn, handle: int) -> bool:
    """They are someone else, and no later export asks again. False when there is no such question any more."""
    chats.hold_people(conn)
    return conn.execute("""UPDATE handles SET yours = 'no' WHERE id = %s AND platform = 'telegram' AND yours IN ('ask', 'no')
                             AND person_id IS DISTINCT FROM %s RETURNING id""", (handle, db.me_person_id(conn))).fetchone() is not None


def say_yes(conn, c: cfg.Config, handle: int, shown: str = "") -> dict | None:
    """They are you: what they wrote becomes yours, as when your account is known from the start. What was joined
    (people_merge.claim_own_handle), or None when there is no such question any more. shown: question()["shown"] of the page
    you answered on. Raises Changed when more than the export's own messages goes along and that page didn't say so, or what
    goes has changed since. Alone, as an import may be storing what they wrote right now: raises chats.Busy when it stores one
    chat for longer than a page waits."""
    chats.hold_people(conn, alone=True, wait_s=chats.PAGE_WAITS_S)
    chats.hold_words(conn)  # before the person's row, which keeping them out waits for with this held
    row = conn.execute("""SELECT h.platform_user_id FROM handles h JOIN persons p ON p.id = h.person_id
                          WHERE h.id = %s AND h.platform = 'telegram' AND h.yours IN ('ask', 'no') FOR UPDATE""", (handle,)).fetchone()
    q = row and question(conn, handle)  # with the person held, nothing is added to them from here on
    if not q:
        return None
    if q["confirm"] and shown != q["shown"]:
        raise Changed(handle)
    return people_merge.claim_own_handle(conn, "telegram", row[0], db.ensure_me(conn, c), SURE)


def give_back(conn, pid: int) -> None:
    """Before someone you took back is forgotten or deleted: what an export said since is theirs becomes theirs. The caller holds
    the people alone, and the index of words (chats.hold_words)."""
    if ids := [h for (h,) in conn.execute("SELECT id FROM handles WHERE person_id = %s AND yours = 'no'", (pid,))]:
        conn.execute("UPDATE messages SET sender_person_id = %s, is_me = false, sent_as = NULL WHERE sender_person_id = %s AND sent_as = ANY(%s)",
                     (pid, db.me_person_id(conn), ids))
