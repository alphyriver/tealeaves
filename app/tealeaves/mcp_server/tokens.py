"""Tokens for apps that call the MCP server (#44), shared by the Apps page and the MCP server.

A token is a long random value. tealeaves keeps only its SHA-256 hash and its last 4 characters: the value is
shown once, when it is made, and can't be shown again. A token is random and 256 bits long, so a plain hash is
enough (a slow password hash protects guessable secrets, which these are not). Rotating makes a new value and
keeps the old hash working for ROTATE_GRACE, so the app using it can be updated. Revoking stops it at once.

Each token may call only the tools in its scope. Every token sees stand-ins (Person_017) for the names that are found: there
is no option to send real names to any outside app (#46, 2026-12-19). The check tools (#41) read conversation text
with stand-ins and save the reviewing model's checks of the local model's work, so they are in no preset but their
own ("Checks by the reviewing model"), and the server token doesn't get them: you give them to a token on purpose.
They were the work tools from migration 022 until 0.12.0 (#162). Those names are gone since 0.13.0, and a token given one
keeps its access under the check name (REMOVED_TOOLS).

The mcp_token secret, which every install had before 0.13.0, still works as "the server token" until the Apps page turns
it off (mcp.server_token, #372). New installs have none, unless MCP_TOKEN in .env gives one.
"""
from __future__ import annotations

import contextvars
import hashlib
import hmac
import json
import re
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from psycopg.types.json import Jsonb

from .. import words as vocab

PREFIX = "tl_"
ROTATE_GRACE = timedelta(minutes=10)
NAME_MAX = 40
NOT_IN_SCOPE = "not in this token's scope"
DETAIL_MAX = 600   # why a call was refused, which the Apps page shows: a whole sentence or two

# Every tool the MCP server offers, in the order the page lists them, with what it gives in plain words.
READ_TOOLS = {
    "list_people": "List people (as stand-ins)",
    "person_profile": "A person's profile",
    "self_profile": "Your own profile",
    "get_metrics": "Metrics over time",
    "open_loops": vocab.FOLLOW_UPS_TITLE,
    "import_status": "Import status (counts)",
}
# The server token keeps the tools it had before new ones came (#1): a new tool reaches an app only on a token made
# or changed on the Apps page with it ticked, as tokens made before it don't list it either.
SERVER_TOOLS = ("list_people", "person_profile", "self_profile", "get_metrics", "open_loops")
# Free text with stand-ins (#1): conversation summaries, topic names, life events and search over summaries. A name
# the anonymiser misses would go out with them, so they have their own preset, like the check tools, and every one
# of them refuses while the privacy gate (#3, privacy/gate.py) is shut.
TEXT_TOOLS = {
    "summaries": "Conversation summaries (free text with stand-ins)",
    "topics": "Topics (free text with stand-ins)",
    "life_events": "Life events (free text with stand-ins)",
    "search": "Search the conversation summaries",
}
CHECK_TOOLS = {
    "check_list": "Checks waiting for the reviewing model",
    "check_next": "Checks to do (conversation text with stand-ins)",
    "check_submit": "Save the reviewing model's answers to checks",
}
# Every kind of task the reviewing model does is a check of the local model's work, named check_* in config, jobs
# and pages, so the MCP tools say so too (#162). The old names are no longer tools (#579, docs/reference/stability.md):
# a call to one is refused with the name to use, and a token's scope that holds one is read as the new name.
REMOVED_TOOLS = {"work_list": "check_list", "work_next": "check_next", "work_submit": "check_submit"}
TOOLS = {**READ_TOOLS, **TEXT_TOOLS, **CHECK_TOOLS}
# Ready-made scopes offered when making a token. "custom" lets you tick tools one by one.
PRESETS = {
    "all": ("All read tools", tuple(READ_TOOLS)),
    "text": ("Summaries and search", tuple(TEXT_TOOLS)),
    "checks": ("Checks by the reviewing model", tuple(CHECK_TOOLS)),
    "metrics": ("Metrics only", ("get_metrics",)),
}
EXPIRY_CHOICES = {"": "Never", "30": "After 30 days", "90": "After 90 days", "365": "After a year"}
SERVER_TOKEN = "the server token"
# Searching the messages themselves (#295) is in no scope and no preset: it is a question of its own on the Apps page
MESSAGES_TOOL = "search_messages"
OFF, OWN, OUTSIDE = "off", "own", "outside"  # mcp_tokens.message_search: no, for a model on your own network, or for one outside


@dataclass(frozen=True)
class Caller:
    """Who is calling: a token made on the page (id set) or the server token from secrets (id None)."""
    id: int | None
    name: str
    scope: tuple[str, ...]
    message_search: str = "off"  # off, own or outside (app_messages.py); always off for the server token


# Set by the MCP server's auth middleware for the length of one request.
CURRENT: contextvars.ContextVar[Caller | None] = contextvars.ContextVar("tealeaves_mcp_caller", default=None)


def hash_value(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def new_value() -> str:
    return PREFIX + secrets.token_urlsafe(32)


def current_names(tools) -> list[str]:
    """Tool names as they are now: a removed name read as the name that replaced it."""
    return [REMOVED_TOOLS.get(t, t) for t in tools or ()]


def scope_label(scope) -> str:
    scope = tuple(t for t in TOOLS if t in set(current_names(scope)))
    for label, tools in PRESETS.values():
        if scope == tools:
            return label
    return ", ".join(TOOLS[t] for t in scope) or "Nothing"


def clean_scope(tools) -> list[str]:
    """The tools asked for, known ones only, in page order."""
    wanted = set(current_names(tools))
    return [t for t in TOOLS if t in wanted]


def choice(value) -> str:
    """Anything that isn't known counts as off."""
    return value if value in (OWN, OUTSIDE) else OFF


def clean_name(name: str) -> str:
    return " ".join((name or "").split())[:NAME_MAX]


def create(conn, name: str, scope, days: int | None = None, message_search: str = "off") -> tuple[int, str]:
    """Make a token. Returns (id, value); the value is not stored and can't be read back."""
    from .. import app_messages  # here: it reads this module while it loads
    value = new_value()
    expires = datetime.now(timezone.utc) + timedelta(days=days) if days else None
    tid = conn.execute(
        """INSERT INTO mcp_tokens (name, token_hash, last4, scope, expires_at, message_search) VALUES (%s, %s, %s, %s, %s, %s)
           RETURNING id""", (clean_name(name), hash_value(value), value[-4:], clean_scope(scope), expires, choice(message_search))
    ).fetchone()[0]
    if choice(message_search) != OFF:
        app_messages.queue(conn)
    return tid, value


def rotate(conn, token_id: int) -> str | None:
    """A new value for a live token; the old one keeps working for ROTATE_GRACE. None if no such live token."""
    value = new_value()
    row = conn.execute(
        """UPDATE mcp_tokens SET prev_hash = token_hash, prev_valid_until = now() + %s,
                  token_hash = %s, last4 = %s, rotated_at = now()
           WHERE id = %s AND revoked_at IS NULL RETURNING id""",
        (ROTATE_GRACE, hash_value(value), value[-4:], token_id)).fetchone()
    return value if row else None


def revoke(conn, token_id: int) -> str | None:
    """Stop a token at once, its rotated-out value too. Returns its name, or None if it wasn't live."""
    from .. import app_messages  # here: it reads this module while it loads
    row = conn.execute(
        """UPDATE mcp_tokens SET revoked_at = now(), prev_valid_until = NULL
           WHERE id = %s AND revoked_at IS NULL RETURNING name""", (token_id,)).fetchone()
    app_messages.not_wanted(conn)
    return row[0] if row else None


def set_scope(conn, token_id: int, scope) -> bool:
    row = conn.execute("UPDATE mcp_tokens SET scope = %s WHERE id = %s AND revoked_at IS NULL RETURNING id",
                       (clean_scope(scope), token_id)).fetchone()
    return bool(row)


def set_message_search(conn, token_id: int, value: str) -> bool:
    """Whether a live token may search messages, and for a model that runs where. Anything unknown turns it off."""
    from .. import app_messages  # here: it reads this module while it loads
    row = conn.execute("UPDATE mcp_tokens SET message_search = %s WHERE id = %s AND revoked_at IS NULL RETURNING id",
                       (choice(value), token_id)).fetchone()
    if choice(value) == OFF:
        app_messages.not_wanted(conn)
    elif row:
        app_messages.queue(conn)
    return bool(row)


def lookup(conn, value: str) -> Caller | None:
    """The live token with this value, or with this value as its rotated-out one still in its 10 minutes."""
    if not value or not value.startswith(PREFIX):
        return None
    h = hash_value(value)
    row = conn.execute(
        """SELECT id, name, scope, token_hash, prev_hash, message_search FROM mcp_tokens
           WHERE revoked_at IS NULL AND (expires_at IS NULL OR expires_at > now())
             AND (token_hash = %s OR (prev_hash = %s AND prev_valid_until > now()))
           LIMIT 1""", (h, h)).fetchone()
    if not row:
        return None
    tid, name, scope, current, prev, message_search = row
    # The lookup is by hash; compare again in constant time so no code path compares the raw value.
    if not (hmac.compare_digest(current, h) or (prev and hmac.compare_digest(prev, h))):
        return None
    return Caller(tid, name, tuple(current_names(scope)), choice(message_search))


def stopped(conn, value: str) -> bool:
    """Whether this value was a token's and no longer works: revoked, expired, or rotated out more than ROTATE_GRACE ago.
    Only a token's last two values are kept, so one rotated out twice isn't known any more. Ask lookup() first."""
    h = hash_value(value)
    return bool(conn.execute("SELECT 1 FROM mcp_tokens WHERE token_hash = %s OR prev_hash = %s LIMIT 1", (h, h)).fetchone())


def server_token_matches(value: str, secret: str | None) -> bool:
    return bool(secret) and hmac.compare_digest(value.encode(), secret.encode())


def touch(conn, token_id: int | None) -> None:
    if token_id is not None:
        conn.execute("UPDATE mcp_tokens SET last_used_at = now() WHERE id = %s", (token_id,))


# The record of a call has no free text of an app, as it is kept for months. A value is kept only where it can't be that: a
# stand-in that is in use, a small number, the name of a metric that there is, or a word from a tool's own list. Of anything
# else, only how long it was.
_PEOPLE = ("person", "compare_with")
_WORDS = {"person": ("all",), "owner": ("me", "them", "any"), "status": ("open", "done", "dropped", "any"),
          "period": ("day", "week", "month", "quarter")}
_NUMBERS = ("window_days", "limit", "batch")
_ARGS = frozenset({*_PEOPLE, *_WORDS, *_NUMBERS, "tracked_only", "cursor", "metrics", "kind", "task", "query", "answer", "model"})
_STAND_IN = re.compile(r"Person_[0-9]{3,}")
_SMALL = re.compile(r"[0-9]{1,5}")  # shorter than a phone number or a date of birth
_TASK = re.compile(r"C[0-9]{1,6}(?:\.[12])?")
LIST_MAX = 20
LENGTH_MAX = 99_999  # what is longer counts as this long: a length has no more digits than any other number here
FORGOTTEN = "someone forgotten"  # in place of the stand-in of a person who was forgotten or deleted since


def _length(v) -> dict:
    return {"characters": min(LENGTH_MAX, len(v if isinstance(v, str) else json.dumps(v, ensure_ascii=False, default=str)))}


def _is_length(v) -> bool:
    return isinstance(v, dict) and v.keys() == {"characters"} and isinstance(v["characters"], int) and _SMALL.fullmatch(str(v["characters"])) is not None


def kept_args(conn, args: dict, stored: bool = False) -> dict:
    """The arguments of a call as its record may have them. stored: they come from a record, which can have lengths in it
    already, and one from before this rule can have text."""
    from .. import check_jobs

    def each(v) -> list:
        return v[:LIST_MAX] if isinstance(v, list) else [v]

    typed = {x for k in _PEOPLE for x in each(args.get(k)) if isinstance(x, str) and _STAND_IN.fullmatch(x)}
    # Held until this is committed, so that a Forget at the same time finds it in the record (forget_people)
    people = {r[0] for r in conn.execute("SELECT token FROM pseudonyms WHERE kind = 'person' AND token = ANY(%s) ORDER BY id"
                                         + ("" if stored else " FOR KEY SHARE"), (sorted(typed),))} if typed else set()
    asked = {m for m in each(args.get("metrics")) if isinstance(m, str)}
    metrics = {r[0] for r in conn.execute(
        """SELECT m FROM unnest(%s::text[]) m WHERE EXISTS (
             SELECT 1 FROM metric_rollups r WHERE r.metric IN (m, m || '.sent', m || '.received'))""",
        ([m for m in asked if "\0" not in m],))} if asked else set()

    def is_kind(v: str) -> bool:
        try:
            return check_jobs.kind_for(v) is not None
        except check_jobs.TaskError:
            return False

    def kept(k: str, v):
        if v is None or isinstance(v, bool) or v == "" or (stored and _is_length(v)):
            return v
        if isinstance(v, list) and k in ("compare_with", "metrics"):
            return [kept(k, x) for x in v[:LIST_MAX] if not isinstance(x, list)]
        fits = False
        if isinstance(v, int):
            fits = k in _NUMBERS and _SMALL.fullmatch(str(v))
        elif isinstance(v, str):
            fits = (v in _WORDS.get(k, ()) or (k in _PEOPLE and (v == "Self" or v in people or (stored and v == FORGOTTEN)))
                    or (k == "metrics" and v in metrics) or (k == "cursor" and _SMALL.fullmatch(v))
                    or (k == "task" and _TASK.fullmatch(v)) or (k == "kind" and is_kind(v)))
        return v if fits else _length(v)

    out = {k: kept(k, v) for k, v in args.items() if k in _ARGS}
    if others := {k: v for k, v in args.items() if k not in _ARGS and not (stored and k == "other")}:  # no tool has these
        out["other"] = _length(others)
    elif stored and _is_length(args.get("other")):
        out["other"] = args["other"]
    return out


def forget_people(conn, ids) -> None:
    """Take the stand-ins of these people out of the records of calls. Before their pseudonyms go."""
    theirs = [r[0] for r in conn.execute(
        "SELECT token FROM pseudonyms WHERE person_id = ANY(%s) AND kind = 'person' ORDER BY id FOR UPDATE", (list(ids),))]
    if theirs:
        conn.execute("""UPDATE mcp_calls SET args = regexp_replace(args::text, %(r)s, %(w)s, 'g')::jsonb WHERE args::text ~ %(r)s""",
                     {"r": f'"({"|".join(theirs)})"', "w": f'"{FORGOTTEN}"'})


def record_call(conn, caller: Caller | None, tool: str, args: dict, status: str, detail: str | None = None,
                size: int | None = None, outbound_id: int | None = None) -> None:
    """One row per call, with what the app asked for as kept_args() has it: never text that it sent."""
    conn.execute(
        """INSERT INTO mcp_calls (token_id, tool, args, status, detail, size_bytes, outbound_id)
           VALUES (%s, %s, %s, %s, %s, %s, %s)""",
        (caller.id if caller else None, tool, Jsonb(kept_args(conn, args or {})), status,
         (detail or None) and detail[:DETAIL_MAX], size, outbound_id))
    touch(conn, caller.id if caller else None)


def args_text(tool: str, args: dict) -> str:
    """What a call asked for, in a line: "person_profile, Person_002", "search, query (23 characters)"."""
    def one(v) -> str:
        return f"({v['characters']:,} characters)" if _is_length(v) else str(v)

    shown = []
    for k, v in (args or {}).items():
        if v in (None, "", [], {}):
            continue
        if isinstance(v, str) and (v.startswith("Person_") or v in ("Self", FORGOTTEN)):
            shown.append(v)
        elif isinstance(v, list):
            shown.append(f"{k} {', '.join(map(one, v[:4]))}{'…' if len(v) > 4 else ''}")
        else:
            shown.append(f"{'something else' if k == 'other' else k} {one(v)}")
    return ", ".join([tool, *shown])
