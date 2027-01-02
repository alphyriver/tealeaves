"""Forgetting a person: delete everything about them, and keep them out of later imports.

What goes:
- their direct chats, deleted as the Chats page's Delete does (messages from both sides, conversations,
  summaries, embeddings, rollups), each leaving a stub marked "forgotten" so imports skip it;
- their messages in group chats, with those messages' scores, reactions and embeddings, and the group
  conversations' summaries and embeddings (they read those messages); the group's conversations are
  rebuilt from what is left;
- questions asked about them, and questions whose answers read a conversation they were in;
- the recent searches of every account, as their name can stand there in any spelling (#295);
- their profile picture, findings, the follow-ups you saved with them, rollups, pseudonyms, annotations, graph edges, chat memberships and
  waiting jobs about them, and their stand-in in the records of what connected apps asked for;
- what a connected app gave as its model with an answer to a check, where that doesn't look like the name of a model;
- the error text that runs and jobs kept from model servers before 0.13.0, whoever they were about, which the page has
  cleared before it calls forget() (model_errors.clear_stored);
- check items that show them or a group conversation they wrote in, and the requests on the Requests page made from
  their conversations or showing their stand-in, waiting or decided (outbound.purge_previews, #275). The outbound
  log keeps only a hash, counts and size of what was sent;
- the names that a check found and saved, where one is exactly theirs and nobody else's here (forgotten_names.remove_finds, #598).

What stays: a tombstone person row ("Forgotten person", excluded, forgotten_at set) and their handles,
rewritten to suppression_key() hashes, which are under a key made from pseudonym.key (id_key.py). An import that meets one
of their ids resolves it to the tombstone, and importers.common.write_chats then leaves their messages and their direct chats
out. The hash needs the original id and the key to match, so the tombstone itself names nobody.

A one-to-one chat's id is the person's own, so the stubs keep only chat_key() of it, Telegram's chat list loses its row,
and the id is taken out of the settings, imports, runs and jobs that have it, with the name where an error or a file name
has it and it can't be anyone else's (#584). Migration 061 did the same for people forgotten before 0.13.0.

Also kept: a keyed hash of each of their name forms (forgotten_name_hashes), with no link to the tombstone or to
anyone, keyed with a key derived from pseudonym.key. By it their name is replaced in other people's messages when text leaves
(#598), and the name model's training leaves their mentions out of what it learns instead of teaching their names as ordinary
words (#255). Without pseudonym.key nobody can be forgotten (#596).

A trained name model still holds what it learned from their names until it is trained again; the privacy gate's
name model check counts the people forgotten since it was trained (gate.forgotten_since, #255).
"""
from __future__ import annotations

import re
import unicodedata

from psycopg.types.json import Jsonb

from .. import ask, chats, checks, db, jobs, photos, runs, search_history
from ..mcp_server import tokens
from ..model_errors import ERRORS
from . import as_written, id_key, outbound, own_names
from .anonymiser import UNSPACED
from .id_key import PREFIX


def suppression_key(platform: str, platform_user_id: str) -> str:
    """What is kept of a forgotten person's id: a hash under a key that isn't in the database (id_key.py, #596)."""
    return id_key.hide(platform, platform_user_id)


def chat_key(platform: str, platform_chat_id: str) -> str:
    """What the stub of a forgotten person's chat has in place of its id."""
    return suppression_key(platform, f"chat:{platform_chat_id}")


def is_forgotten(conn, platform: str, platform_user_id: str) -> bool:
    return conn.execute(
        """SELECT 1 FROM handles h JOIN persons p ON p.id = h.person_id
           WHERE h.platform = %s AND h.platform_user_id = ANY(%s) AND p.forgotten_at IS NOT NULL""",
        (platform, [platform_user_id, suppression_key(platform, platform_user_id)])).fetchone() is not None


def _group_ids(conn, ids: list[str]) -> set[str]:
    """Which of these numbers are a group's or a channel's here. Telegram numbers those on their own, so one can be the
    same as a person's."""
    return {r[0] for r in conn.execute(
        """SELECT split_part(platform_chat_id, '@', 1) FROM chats WHERE platform = 'telegram' AND split_part(platform_chat_id, '@', 1) = ANY(%(i)s)
             AND kind NOT IN ('direct', 'bot')
           UNION SELECT platform_chat_id FROM telegram_dialogs WHERE platform_chat_id = ANY(%(i)s)
             AND kind NOT IN ('direct', 'bot')""", {"i": ids})}


def hide_excluded(conn, exclude):
    """filters.exclude as it may be stored: with chat_key() for each forgotten person's chat, as config.yaml can still list
    the id. A number that is a group's here too stays."""
    out = exclude.get("chats") if isinstance(exclude, dict) else None
    if not out or not isinstance(out, list):
        return exclude
    keys = {str(x): chat_key("telegram", str(x)) for x in out}
    theirs = {x: suppression_key("telegram", f"user{x}") for x in keys}  # someone forgotten whose chat was never met
    known = {r[0] for r in conn.execute(
        """SELECT platform_chat_id FROM chats WHERE platform_chat_id = ANY(%s)
           UNION SELECT platform_user_id FROM handles WHERE platform_user_id = ANY(%s)""",
        (list(keys.values()), list(theirs.values())))}
    groups = _group_ids(conn, list(keys))
    return {**exclude, "chats": [keys[str(x)] if str(x) not in groups and known & {keys[str(x)], theirs[str(x)]} else x
                                 for x in out]}


def hide_chats(conn, conf: dict) -> dict:
    """A run's settings as they may be stored with it (hide_excluded). Without the list while it can't be told whose a chat is."""
    filters = conf.get("filters")
    if not isinstance(filters, dict) or not filters.get("exclude"):
        return conf
    if id_key.some_unknown(conn):
        return {**conf, "filters": {k: v for k, v in filters.items() if k != "exclude"}}
    return {**conf, "filters": {**filters, "exclude": hide_excluded(conn, filters["exclude"])}}


def _own_chats(conn, pid: int) -> tuple[list[tuple[int, str, str, bool]], set[tuple[str, str]]]:
    """The one-to-one chats with this person, bots included, as (id, platform, platform id, already deleted), and
    (platform, id) of every such chat they could have, stored or not. A chat you deleted or kept out before anything
    of it was stored isn't linked to them, but its id is theirs. Of every account: also one whose chat doesn't count (#668)."""
    from ..importers.telegram_html import title_hash

    ids = set()
    for platform, uid in conn.execute("SELECT platform, platform_user_id FROM handles WHERE person_id = %s", (pid,)):
        if uid.startswith("user"):
            ids.add((platform, uid.removeprefix("user")))
        elif uid.startswith("name:"):  # an HTML export knows a chat by its title, which is the person's name
            ids.add((platform, title_hash(uid.removeprefix("name:"))))
    # A chat linked to someone else is theirs: two people of an HTML export can differ only in the case of their names
    ids -= {(r[0], r[1]) for r in conn.execute(
        """SELECT platform, split_part(platform_chat_id, '@', 1) FROM chats WHERE counterpart_person_id <> %s AND platform_chat_id LIKE 'html-%%'
             AND (platform, split_part(platform_chat_id, '@', 1)) IN (SELECT * FROM unnest(%s::text[], %s::text[]))""",
        (pid, [p for p, _ in ids], [i for _, i in ids]))}
    found = conn.execute(
        """SELECT id, platform, split_part(platform_chat_id, '@', 1), deleted_at IS NOT NULL FROM chats
           WHERE counterpart_person_id = %s OR (counterpart_person_id IS NULL AND kind IN ('direct', 'bot') AND (platform, split_part(platform_chat_id, '@', 1)) IN
                 (SELECT * FROM unnest(%s::text[], %s::text[]))) ORDER BY id""",
        (pid, [p for p, _ in ids], [i for _, i in ids])).fetchall()
    return found, ids | {(platform, cid) for _, platform, cid, _ in found if not cid.startswith(PREFIX)}


def accounts_chats(conn, pid: int) -> list[tuple[int, str, str]]:
    """The chats that came with an export of this person's own account and don't count, as it isn't yours: (id, platform,
    Telegram's id). They go when the person does (#668)."""
    return conn.execute(
        """SELECT ch.id, ch.platform, split_part(ch.platform_chat_id, '@', 1) FROM chats ch JOIN handles h ON h.id = ch.account
           WHERE h.person_id = %s AND ch.deleted_at IS NULL
             AND (ch.platform_chat_id LIKE '%%@%%' OR ch.shared_numbers AND ch.skipped_reason IS NOT NULL) ORDER BY ch.id""", (pid,)).fetchall()


def hash_chat_ids(conn, ids: set[tuple[str, str]]) -> None:
    """Take the ids of a forgotten person's chats out of every table that has them; a stub keeps chat_key()."""
    groups = _group_ids(conn, [cid for _, cid in ids])
    for platform, cid in sorted(ids):
        key = chat_key(platform, cid)
        # One stub is enough for the chats of several accounts, whichever there are
        stubs = [r[0] for r in conn.execute(
            """SELECT id FROM chats WHERE platform = %s AND split_part(platform_chat_id, '@', 1) = %s AND kind IN ('direct', 'bot')
                 AND deleted_at IS NOT NULL ORDER BY platform_chat_id <> %s, id""", (platform, cid, cid))]
        conn.execute("DELETE FROM chats WHERE id = ANY(%s)", (stubs[1:],))
        if stubs:  # one from the first time, where an import brought them back without the key (id_key.give_up)
            conn.execute("DELETE FROM chats WHERE platform = %s AND platform_chat_id = %s", (platform, key))
        # One you had deleted before can't be included again either now
        conn.execute("UPDATE chats SET platform_chat_id = %s, skipped_reason = 'forgotten' WHERE id = ANY(%s)", (key, stubs[:1]))
        if platform != "telegram":
            continue
        conn.execute("DELETE FROM telegram_dialogs WHERE platform_chat_id = %s AND kind IN ('direct', 'bot')", (cid,))
        conn.execute("""UPDATE imports SET report = jsonb_set(report #- '{owner_guess,name}', '{owner_guess,chat}',
                                                                to_jsonb(%s::text))
                        WHERE report->'owner_guess'->>'chat' = %s
                          AND coalesce(report->'owner_guess'->>'kind', 'direct') IN ('direct', 'bot')""", (key, cid))
        if cid in groups:  # nothing says which of the two is meant
            continue
        conn.execute("UPDATE imports SET current_chat = NULL WHERE current_chat = %s", (cid,))
        changed = conn.execute(
            """UPDATE analysis_runs SET config = jsonb_set(config, '{filters,exclude,chats}',
                      (SELECT jsonb_agg(CASE WHEN x #>> '{}' = %(id)s THEN to_jsonb(%(key)s::text) ELSE x END ORDER BY n)
                       FROM jsonb_array_elements(config #> '{filters,exclude,chats}') WITH ORDINALITY AS l(x, n)))
               WHERE jsonb_typeof(config #> '{filters,exclude,chats}') = 'array'
                 AND EXISTS (SELECT 1 FROM jsonb_array_elements_text(config #> '{filters,exclude,chats}') v
                             WHERE v = %(id)s)
               RETURNING id, config""", {"id": cid, "key": key}).fetchall()
        for rid, conf in changed:  # a run's fingerprint is that of what is kept with it
            conn.execute("UPDATE analysis_runs SET config_hash = %s WHERE id = %s", (runs.config_hash(conf), rid))
    if row := conn.execute("SELECT value FROM settings WHERE key = 'filters.exclude'").fetchone():
        if (hidden := hide_excluded(conn, row[0])) != row[0]:
            conn.execute("UPDATE settings SET value = %s WHERE key = 'filters.exclude'", (Jsonb(hidden),))


def _all_names(conn, pid: int, chat_ids: list[int], short: bool = False) -> set[str]:
    """Every name this person has here, read before Forget takes them away: also the titles of their one-to-one chats, what
    an HTML export called them, and the names of whoever was merged into them. short: also those of one character."""
    found = conn.execute(
        """SELECT unnest(display_name || coalesce(nicknames, '{}')) FROM persons WHERE id = %(p)s AND forgotten_at IS NULL
           UNION SELECT username FROM handles WHERE person_id = %(p)s
           UNION SELECT substr(platform_user_id, 6) FROM handles WHERE person_id = %(p)s AND platform_user_id LIKE 'name:%%'
           UNION SELECT title FROM chats WHERE id = ANY(%(c)s)
           UNION SELECT o.value FROM own_names o JOIN handles h ON h.platform = 'telegram' AND h.platform_user_id = 'user' || abs(o.user_id)
                 WHERE h.person_id = %(p)s
           UNION SELECT e->>'name' FROM person_merges, jsonb_array_elements(entries) e WHERE person_id = %(p)s""", {"p": pid, "c": chat_ids})
    names = {(n or "").strip().lstrip("@") for (n,) in found}
    return {n for n in names if len(n) > (not short) and not n.lower().startswith("unknown ")}


def _joined(name: str, between: str) -> str:
    return between.join(map(re.escape, re.findall(r"[^\W_]+", name)))


def _whole(name: str, between: str) -> str:
    """A pattern for the name with no letter or digit beside it: "Ana" isn't in "Diana", nor 明华 in 陈明华."""
    return rf"(?<![^\W_]){_joined(name, between)}(?![^\W_])"


def _others_names(conn, pid: int, own: set[tuple[str, str]] = frozenset()) -> list[str]:
    """Every name that someone or something else has here. own: the person's own chats, as (platform, id), while they are
    still here."""
    return [n for (n,) in conn.execute(
        """SELECT unnest(display_name || coalesce(nicknames, '{}')) FROM persons WHERE id <> %(p)s AND forgotten_at IS NULL
           UNION SELECT username FROM handles WHERE person_id <> %(p)s
           UNION SELECT substr(platform_user_id, 6) FROM handles WHERE person_id <> %(p)s AND platform_user_id LIKE 'name:%%'
           UNION SELECT title FROM chats WHERE (platform, split_part(platform_chat_id, '@', 1)) NOT IN (SELECT * FROM unnest(%(pl)s::text[], %(id)s::text[]))
              OR kind NOT IN ('direct', 'bot')
           UNION SELECT title FROM telegram_dialogs WHERE platform_chat_id <> ALL(%(id)s) OR kind NOT IN ('direct', 'bot')""",
        {"p": pid, "pl": [p for p, _ in own], "id": [i for _, i in own]}) if n]


def _numbers(conn, ids: set[tuple[str, str]]) -> set[str]:
    """The Telegram numbers among the ids of someone's own chats, without one that is a group's here too."""
    numbers = {cid for platform, cid in ids if platform == "telegram" and cid.isdecimal()}
    return numbers - _group_ids(conn, list(numbers))


def _to_take_out(names: set[str], ids: set[str], others: list[str]) -> tuple[re.Pattern | None, re.Pattern | None]:
    """What Forget takes out of an error text, and out of a file's name: the names and the ids, only where they can't be
    anyone or anything else. A name that is in someone else's stays, and so does one of a single word unless it is a
    file's whole name, as "Max" is also in max_tokens. An upload has the time before its name (inbox.put)."""
    names = {n for n in names if (inside := _joined(n, r"[\W_]+")) 
             and not any(re.search(inside, o, re.IGNORECASE) for o in others)}
    several = sorted((n for n in names if len(re.findall(r"[^\W_]+", n)) > 1), key=len, reverse=True)
    one = [_joined(n, "") for n in names if n not in several]
    number = [rf"(?P<id>(?<![0-9])(?:{'|'.join(sorted(ids))})(?![0-9]))"] if ids else []
    return tuple(re.compile("|".join(p), re.IGNORECASE) if p else None for p in (
        number + [_whole(n, r"[\s_]+") for n in several],
        number + [_whole(n, r"[\W_]+") for n in several]
        + ([rf"(?:\A|(?<=\A\d{{8}}-\d{{6}}-))(?:{'|'.join(one)})(?=(?:\s*\(\d+\)|-\d+)?(?:\.\w+)?\Z)"] if one else [])))


def _without(find: re.Pattern | None, text: str) -> str:
    return find.sub(lambda m: "(an id)" if m.groupdict().get("id") else "(forgotten)", text) if find else text


def _plain(text: str) -> str:
    """text in small letters and without accents, as a file's name can have them apart from their letters or lose them."""
    return "".join(ch for ch in unicodedata.normalize("NFKD", text) if not unicodedata.combining(ch)).casefold()


def _readable(name: str) -> str:
    """A pattern for a name that someone can read in a file's name: also with its words written as one, or beside a digit,
    and anywhere in a script without spaces between words. An upload has a _ for an accent that stood apart from its letter.
    Wider than what _to_take_out replaces. For _plain text."""
    found = r"[\W_]*".join("_?".join(map(re.escape, word)) for word in re.findall(r"[^\W_]+", _plain(name)))
    return found if not found or UNSPACED.search(name) else rf"(?<![^\W\d_]){found}(?![^\W\d_])"


def file_names_kept(conn, pid: int) -> list[str]:
    """The names of uploaded files that hold one of this person's names and will still do after Forget, for its page."""
    own, ids = _own_chats(conn, pid)
    names = _all_names(conn, pid, [r[0] for r in own])
    files = [f for (f,) in conn.execute("SELECT DISTINCT file_name FROM imports WHERE file_name IS NOT NULL ORDER BY 1")]
    forms = [form for n in names if (form := _readable(n))]
    theirs = re.compile("|".join(forms)) if forms else None
    if not theirs or not (files := [f for f in files if theirs.search(_plain(f))]):
        return []
    find = _to_take_out(names, _numbers(conn, ids), _others_names(conn, pid, ids))[1]
    return [f for f in files if theirs.search(_plain(_without(find, f)))]


def _clean_texts(conn, pid: int, names: set[str], ids: set[str]) -> None:
    """Take the names and the ids out of the error texts and file names that are kept with jobs, runs and imports, where
    _to_take_out finds them. An error can quote either, and an export's file is often called after its chat. After the
    person's own chats are gone."""
    in_error, in_file = _to_take_out(names, ids, _others_names(conn, pid))
    if in_file is None:
        return

    def clean(text, find=in_error):
        if isinstance(text, list):
            return [clean(x, find) for x in text]
        return _without(find, text) if isinstance(text, str) else text

    for iid, name, error in conn.execute(
            "SELECT id, file_name, error FROM imports WHERE file_name IS NOT NULL OR error IS NOT NULL ORDER BY id").fetchall():
        if (new := (clean(name, in_file), clean(error))) != (name, error):
            conn.execute("UPDATE imports SET file_name = %s, error = %s WHERE id = %s", (*new, iid))
    for rid, result in conn.execute("SELECT id, result FROM analysis_runs WHERE result ?| %s ORDER BY id",
                                    (list(ERRORS),)).fetchall():
        if (new := {k: clean(v) if k in ERRORS else v for k, v in result.items()}) != result:
            conn.execute("UPDATE analysis_runs SET result = %s WHERE id = %s", (Jsonb(new), rid))
    # Only the rows that change are held, and not a running job's, whose end writes its error anew (model_errors.clear_stored)
    for jid, error in conn.execute("SELECT id, last_error FROM jobs WHERE last_error IS NOT NULL AND status <> 'running' "
                                   "ORDER BY id").fetchall():
        if (new := clean(error)) != error:
            conn.execute("UPDATE jobs SET last_error = %s WHERE id = %s", (new, jid))


def forgotten_ids(conn) -> set[int]:
    return {r[0] for r in conn.execute("SELECT id FROM persons WHERE forgotten_at IS NOT NULL")}


@id_key.one_key()
def forget(conn, pid: int) -> dict:
    """Forget person pid. Raises LookupError for an unknown person and ValueError for yourself.

    Raises chats.Busy when an import stores one chat for longer than a page waits, and id_key.CantTell, before anything is
    changed, without the key that the ids of those forgotten before are under: no single key could read them all then. The caller removes their VictoriaMetrics
    series after commit (metrics.push.forget_people) and shows what it returns: what is left to do where that failed.
    """
    from .. import app_index, app_messages, config as cfg, own_accounts, people_merge  # here: it reads this module while it loads

    if pid == db.me_person_id(conn):
        raise ValueError("you can't forget yourself")
    chats.hold_people(conn, alone=True, wait_s=chats.PAGE_WAITS_S)
    id_key.ready(conn)
    if not conn.execute("SELECT 1 FROM persons WHERE id = %s", (pid,)).fetchone():
        raise LookupError(pid)

    for platform, cid in sorted(_own_chats(conn, pid)[1] | {(p, cid) for _, p, cid in accounts_chats(conn, pid)}):
        chats.hold(conn, platform, cid, wait_s=chats.PAGE_WAITS_S)  # a delete in the middle of one is waited for
    chats.hold_words(conn)
    app_index.forget_people(conn, [pid])
    app_messages.forget_people(conn, [pid])
    own_accounts.give_back(conn, pid)
    search_history.clear_all(conn)  # also where they had no chat of their own: a name can stand there in any spelling (#295)
    own, own_ids = _own_chats(conn, pid)
    names, every_name = (_all_names(conn, pid, [r[0] for r in own], short) for short in (False, True))
    merged = [name for p, name in people_merge.other_names(conn) if p == pid]  # what they were called before they were merged
    called = [name for _p, name, whole in as_written.names_of(conn, [pid]) if not whole]  # all of those, for the hashes: also what a chat was called
    exported = [(kind, value) for p, kind, value in own_names.of_others(conn) if p == pid]  # from an export of their account (#550)
    from_theirs = [r[0] for r in accounts_chats(conn, pid) if r[0] not in {r[0] for r in own}]
    direct = [chat_id for chat_id, _, _, deleted in own if not deleted] + from_theirs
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
        deleted_messages += chats.delete(conn, chat_id, keep_out=chat_id not in from_theirs, delete_people=False,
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

    tokens.forget_people(conn, [pid])
    checks.clean_model_names(conn)
    for sql in ("DELETE FROM findings WHERE person_id = %(p)s",
                "DELETE FROM follow_ups WHERE person_id = %(p)s",  # what you decided about theirs (#289)
                "DELETE FROM person_merges WHERE person_id = %(p)s",  # the names they were merged from (#406)
                "DELETE FROM check_items WHERE %(p)s = ANY(person_ids)",  # pairs and labels that show them (#50)
                # and those of a group conversation with their messages in it (#275)
                "DELETE FROM check_items WHERE session_id = ANY(%(s)s)",
                "DELETE FROM metric_rollups WHERE person_id = %(p)s",
                "DELETE FROM metric_rollups_history WHERE person_id = %(p)s",
                "DELETE FROM pseudonyms WHERE person_id = %(p)s",
                "DELETE FROM annotations WHERE person_id = %(p)s",
                "DELETE FROM edges WHERE person_a = %(p)s OR person_b = %(p)s",
                "DELETE FROM reactions WHERE person_id = %(p)s",
                "DELETE FROM chat_members WHERE person_id = %(p)s",
                "UPDATE chats SET counterpart_person_id = NULL WHERE counterpart_person_id = %(p)s",
                "UPDATE chats SET account = NULL WHERE account IN (SELECT id FROM handles WHERE person_id = %(p)s)",
                "UPDATE sessions SET initiator_person_id = NULL WHERE initiator_person_id = %(p)s",
                """DELETE FROM jobs WHERE scope->>'person_id' = %(ps)s
                     AND status IN ('pending', 'awaiting_approval', 'waiting_budget', 'waiting_gate', 'failed')"""):
        conn.execute(sql, {"p": pid, "ps": str(pid), "s": their_sessions})
    own_names.forget_names(conn, pid, every_name, own_accounts.sure_ids(conn, cfg.Config.load(conn)))
    own_names.forget_accounts(conn, [pid])  # an account of yours that you forget as a person (#548), or an export's (#550)

    # Their name forms, hashed and linked to nobody, before the names go: a later training run of the name model
    # leaves their mentions in other people's messages out of what it learns, instead of teaching their names as
    # ordinary words (#255).
    from .forgotten_names import forget_names, remove_finds
    display, nicks, gone = conn.execute(
        "SELECT display_name, nicknames, forgotten_at IS NOT NULL FROM persons WHERE id = %s", (pid,)).fetchone()
    usernames = [r[0] for r in conn.execute(
        "SELECT username FROM handles WHERE person_id = %s AND username IS NOT NULL", (pid,))]
    names_kept = 0 if gone else forget_names(conn, display, nicks, usernames + [v for k, v in exported if k == "username"],
                                             also=called + merged + [v for k, v in exported if k == "name"])

    # Handles become hashes: enough to recognise them in a later import, not enough to name them.
    for hid, platform, uid in conn.execute(
            "SELECT id, platform, platform_user_id FROM handles WHERE person_id = %s", (pid,)).fetchall():
        if not uid.startswith(PREFIX):
            # Forgotten a second time: one hash is enough, as for the chat (hash_chat_ids)
            conn.execute("DELETE FROM handles WHERE platform = %s AND platform_user_id = %s", (platform, suppression_key(platform, uid)))
            conn.execute(
                "UPDATE handles SET platform_user_id = %s, username = NULL, phone_hash = NULL, yours = NULL WHERE id = %s",
                (suppression_key(platform, uid), hid))
            # An import that was stopped before it stored anything may have taken them as you
            conn.execute("""UPDATE imports SET report = jsonb_set(report #- '{owner_guess,name}', '{owner_guess,id}', to_jsonb(%s::text))
                            WHERE platform = %s AND report->'owner_guess'->>'id' = %s""", (suppression_key(platform, uid), platform, uid))

    hash_chat_ids(conn, own_ids)  # after the handles, by which hide_excluded knows them
    _clean_texts(conn, pid, names, _numbers(conn, own_ids))

    conn.execute(
        """UPDATE persons SET display_name = 'Forgotten person', nicknames = '{}', notes = NULL,
                  relationship_tag = NULL, tracked = false, excluded = true, forgotten_at = now()
           WHERE id = %s""", (pid,))
    remove_finds(conn)  # now that nobody here has those names but for someone else with the same one
    # An import's report lists the ids of people with one name (#404): beside a namesake's, theirs would say who they were.
    # An import that is writing one has hold_people until it is stored (common.same_name), so none is missed.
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
