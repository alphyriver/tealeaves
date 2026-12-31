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
ARG_TEXT_MAX = 64   # an argument recorded with a call is cut to this many characters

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


@dataclass(frozen=True)
class Caller:
    """Who is calling: a token made on the page (id set) or the server token from secrets (id None)."""
    id: int | None
    name: str
    scope: tuple[str, ...]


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


def clean_name(name: str) -> str:
    return " ".join((name or "").split())[:NAME_MAX]


def create(conn, name: str, scope, days: int | None = None) -> tuple[int, str]:
    """Make a token. Returns (id, value); the value is not stored and can't be read back."""
    value = new_value()
    expires = datetime.now(timezone.utc) + timedelta(days=days) if days else None
    tid = conn.execute(
        """INSERT INTO mcp_tokens (name, token_hash, last4, scope, expires_at) VALUES (%s, %s, %s, %s, %s)
           RETURNING id""", (clean_name(name), hash_value(value), value[-4:], clean_scope(scope), expires)
    ).fetchone()[0]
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
    row = conn.execute(
        """UPDATE mcp_tokens SET revoked_at = now(), prev_valid_until = NULL
           WHERE id = %s AND revoked_at IS NULL RETURNING name""", (token_id,)).fetchone()
    return row[0] if row else None


def set_scope(conn, token_id: int, scope) -> bool:
    row = conn.execute("UPDATE mcp_tokens SET scope = %s WHERE id = %s AND revoked_at IS NULL RETURNING id",
                       (clean_scope(scope), token_id)).fetchone()
    return bool(row)


def lookup(conn, value: str) -> Caller | None:
    """The live token with this value, or with this value as its rotated-out one still in its 10 minutes."""
    if not value or not value.startswith(PREFIX):
        return None
    h = hash_value(value)
    row = conn.execute(
        """SELECT id, name, scope, token_hash, prev_hash FROM mcp_tokens
           WHERE revoked_at IS NULL AND (expires_at IS NULL OR expires_at > now())
             AND (token_hash = %s OR (prev_hash = %s AND prev_valid_until > now()))
           LIMIT 1""", (h, h)).fetchone()
    if not row:
        return None
    tid, name, scope, current, prev = row
    # The lookup is by hash; compare again in constant time so no code path compares the raw value.
    if not (hmac.compare_digest(current, h) or (prev and hmac.compare_digest(prev, h))):
        return None
    return Caller(tid, name, tuple(current_names(scope)))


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


def _short(v):
    if isinstance(v, str):
        return v[:ARG_TEXT_MAX]
    if isinstance(v, list):
        return [_short(x) for x in v[:20]]
    if isinstance(v, dict):
        return {str(k)[:ARG_TEXT_MAX]: _short(x) for k, x in list(v.items())[:20]}
    return v if isinstance(v, (int, float, bool)) or v is None else str(v)[:ARG_TEXT_MAX]


def record_call(conn, caller: Caller | None, tool: str, args: dict, status: str, detail: str | None = None,
                size: int | None = None, outbound_id: int | None = None) -> None:
    """One row per call. The arguments are what the app sent: person tokens, numbers and words like "all",
    no names but one that was missed in what the app was given."""
    conn.execute(
        """INSERT INTO mcp_calls (token_id, tool, args, status, detail, size_bytes, outbound_id)
           VALUES (%s, %s, %s, %s, %s, %s, %s)""",
        (caller.id if caller else None, tool[:ARG_TEXT_MAX], Jsonb(_short(args or {})), status,
         (detail or None) and detail[:DETAIL_MAX], size, outbound_id))
    touch(conn, caller.id if caller else None)


def args_text(tool: str, args: dict) -> str:
    """What a call asked for, in a line: "person_profile, Person_002"."""
    shown = []
    for k, v in (args or {}).items():
        if v in (None, "", [], {}):
            continue
        if isinstance(v, str) and (v.startswith("Person_") or v == "Self"):
            shown.append(str(v))
        elif isinstance(v, list):
            shown.append(f"{k} {', '.join(map(str, v[:4]))}{'…' if len(v) > 4 else ''}")
        else:
            shown.append(f"{k} {v}")
    return ", ".join([tool, *shown])
