"""The only door out of the server: the Claude route and MCP responses.

send_to_claude() takes a CleanPayload (made only by Anonymiser.pseudonymise), refuses excluded people,
holds the job for preview until you approve its job type, checks the monthly token budget, writes the
outbound_log row, and only then hands the LLM client the gate it needs to call the Claude alias.
"""
from __future__ import annotations

import logging

from psycopg.types.json import Jsonb

from .. import config as cfg
from .anonymiser import CleanPayload

log = logging.getLogger(__name__)

GATE = object()  # never exported elsewhere: the LLM client checks identity against this


class HeldForApproval(Exception):
    """The job waits in the web UI until you approve its first payload."""


class OverBudget(Exception):
    """The monthly Claude token budget would be exceeded."""


def approved_types(conn) -> list[str]:
    return cfg.get_state(conn, "claude_approved_job_types", []) or []


def approve_type(conn, job_type: str) -> None:
    types = set(approved_types(conn))
    types.add(job_type)
    cfg.set_state(conn, "claude_approved_job_types", sorted(types))


def revoke_type(conn, job_type: str) -> None:
    cfg.set_state(conn, "claude_approved_job_types", sorted(set(approved_types(conn)) - {job_type}))


def month_tokens(conn) -> int:
    return conn.execute(
        """SELECT coalesce(sum(coalesce(prompt_tokens,0) + coalesce(completion_tokens,0)), 0) FROM llm_usage
           WHERE route = 'claude' AND at >= date_trunc('month', now())"""
    ).fetchone()[0]


def _log(conn, destination: str, clean: CleanPayload, job_id, approved_by, preview_shown, tokens=None):
    conn.execute(
        """INSERT INTO outbound_log (destination, purpose, job_id, payload_hash, token_count, replacements,
                                     approved_by, preview_shown) VALUES (%s,%s,%s,%s,%s,%s,%s,%s)""",
        (destination, clean.purpose, job_id, clean.hash(), tokens, len(clean.replacements), approved_by,
         preview_shown),
    )


def send_to_claude(conn, c: cfg.Config, llm, job_id: int, job_type: str, clean: CleanPayload,
                   messages: list[dict], schema: dict, person_ids: list[int]) -> dict:
    if not isinstance(clean, CleanPayload) or not clean._minted:
        raise PermissionError("only a pseudonymised payload can be sent to Claude")
    if person_ids:
        ex = conn.execute("SELECT count(*) FROM persons WHERE id = ANY(%s) AND excluded", (person_ids,)).fetchone()[0]
        if ex:
            raise PermissionError("job involves an excluded person; it never goes to Claude")

    est_tokens = len(clean.json()) // 3 + 1500
    budget = int(c.get("analysis.claude.monthly_token_budget") or 0)
    if budget and month_tokens(conn) + est_tokens > budget:
        raise OverBudget(f"monthly Claude budget {budget} would be exceeded")

    mode = c.get("analysis.claude.require_preview") or "per_job_type"
    preview_shown = False
    approved_by = "job_type_approval"
    seen = conn.execute(
        """SELECT 1 FROM outbound_pending WHERE job_id = %s AND payload->>'hash' = %s AND status = 'approved'""",
        (job_id, clean.hash())).fetchone()
    if seen:  # you looked at this exact payload and said send
        preview_shown, approved_by = True, "preview"
    elif mode == "always" or (mode == "per_job_type" and job_type not in approved_types(conn)):
        row = conn.execute(
            """SELECT id, status FROM outbound_pending WHERE job_id = %s AND payload->>'hash' = %s
               ORDER BY id DESC LIMIT 1""",
            (job_id, clean.hash()),
        ).fetchone()
        if not row or row[1] == "pending":
            if not row:
                conn.execute(
                    """INSERT INTO outbound_pending (job_id, job_type, destination, payload, replacements)
                       VALUES (%s, %s, 'claude', %s, %s)""",
                    (job_id, job_type, Jsonb({"hash": clean.hash(), "body": clean.payload, "messages": messages}),
                     Jsonb(clean.replacements)),
                )
            raise HeldForApproval(f"{job_type} payload waits for your approval in the web UI")
        if row[1] == "rejected":
            raise PermissionError("you rejected this payload")
        preview_shown = True
        approved_by = "preview"
    elif mode == "never":
        approved_by = "preview_off"

    _log(conn, "claude", clean, job_id, approved_by, preview_shown, est_tokens)
    conn.commit()
    return llm.complete_json(job_type, messages, schema, route="claude", gate=GATE)


def log_mcp(conn, clean: CleanPayload, tool: str) -> None:
    if not isinstance(clean, CleanPayload) or not clean._minted:
        raise PermissionError("MCP results must be pseudonymised")
    _log(conn, "mcp", clean, None, "mcp_token", False, len(clean.json()) // 4)
