"""The only door out of the server: the outside route and MCP responses.

The outside route is off unless a job is routed to the outside model (analysis.routes) and sending to it is on
(analysis.outside.enabled); a reviewing model reaches tealeaves through the MCP server, whose responses all go
through log_mcp. Items that carry conversation text (the Checks labelling tools, #176) also pass
hold_for_mcp: the first of each kind waits for your approval on the Requests page.

send_to_outside() takes a CleanPayload (made only by Anonymiser.pseudonymise), holds the job while the privacy
gate is shut on the level that is chosen for the outside model (gate.py, #235; level.py, #595), refuses excluded people, holds the job for preview until you approve its job type,
checks the monthly token budget, writes the outbound_log row, and only then hands the LLM client the gate it needs
to call the outside model's alias.
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
from collections.abc import Callable
from datetime import datetime, timedelta, timezone

from psycopg.types.json import Jsonb

from .. import config as cfg
from .. import outside_key
from .. import words as vocab
from ..llm import LLMError
from . import gate, level
from .anonymiser import Anonymiser, CleanPayload
from .as_written import AsWritten, left_out_now

log = logging.getLogger(__name__)


class Gate:
    """What the LLM client asks for before it calls the outside model. Made only here. still: raises when what is sent may not
    leave any more, asked again before each further try (#595). It may return the alias and the key that an admin added in Settings,
    which then go with the next try (#8). once: no second try."""

    def __init__(self, still=None, once: bool = False):
        self._still, self.once = still or (lambda: None), once
        self.alias: str | None = None
        self.key: str | None = None

    def still(self) -> None:
        self.alias, self.key = self._still() or (None, None)


GATE = Gate()  # for the app's own test, which has no text from your conversations


class SourceGone(Exception):
    """What this payload was made from was deleted or excluded while it was being made: nothing is held or sent."""


UNWANTED = "what asked for this was deleted meanwhile"
REJECTED = "payload rejected by you"   # the error of a job that ended as you declined its request


class Declined(PermissionError):
    """You said no to this payload. Unlike the other refusals here, a job may go on without what it was for."""


class HeldForApproval(Exception):
    """The job waits in the web UI until you approve its first payload."""


class GateShut(Exception):
    """The privacy checks before free text leaves don't all pass, so the job waits until they do (#235)."""


class NotAllowed(PermissionError):
    """This may not leave. The message is one of the app's own fixed sentences, so it may be kept and shown."""


class OverBudget(Exception):
    """The monthly outside model token budget would be exceeded. tokens is about how many the request needs, kept with
    the waiting job so it is released only once they fit (#283)."""

    def __init__(self, tokens: int, used: int, budget: int):
        self.tokens = tokens
        super().__init__(
            f"needs about {tokens:,} tokens, more than the whole monthly outside model budget of {budget:,}"
            if tokens > budget else
            f"needs about {tokens:,} tokens, and {max(budget - used, 0):,} of this month's outside model budget of "
            f"{budget:,} are left")


APPROVAL_DAYS = 30  # approving a whole kind of request lasts this long, then it asks again

# Kinds whose first request always waits for your OK, whatever the setting for it says, and that are over for good once you decline one,
# also when their text has changed since (#8)
YOUR_WORD = frozenset({"ask"})

# What each kind of request is called on the Requests page.
PURPOSES = {
    "session_summary": "Conversation summary", "open_loops": vocab.FOLLOW_UPS_TITLE, "topics": "Topics",
    "person_labels": "How someone comes across", "self_profile": "Your own profile", "ask": "A question you asked",
    "preview": "Privacy check preview", "model_test": "A test of the outside model, with an invented conversation",
    "check_labels": "The reviewing model's labels for a conversation",
    "check_short": "The reviewing model's labels for a short conversation",
    "check_pairs": "The reviewing model's pick between two summaries",
    "check_traits": "The reviewing model's trait ratings for a person, from summaries",
    "check_politeness": "The reviewing model's politeness ratings for a conversation",
    "messages_own": "Messages an app found, for a model on your network, as you said",
    "messages_outside": "Messages an app found, for a model outside",
}
# The kind that waits for your approval, for each answer the purpose of it in the log (mcp_server/server.py)
MESSAGES = {"mcp:search_messages_own": "messages_own", "mcp:search_messages_outside": "messages_outside"}
TO_APPS = frozenset({*cfg.CHECK_JOB_TYPES, *MESSAGES.values()})  # the kinds that go to a connected app, not to the outside model
MOST_WAITING = 10  # answers of one of those kinds that wait at once: an app can ask for any number


# In front of the purpose of a request to the outside model in the log, as it is now and as it was up to 0.10.1.
LOGGED_FOR = r"^(outside|claude):"


def purpose_label(purpose: str | None) -> str:
    purpose = re.sub(LOGGED_FOR, "", purpose or "")
    if purpose in MESSAGES:
        return "MCP search messages, " + ("on your network, as you said" if MESSAGES[purpose] == "messages_own" else "outside")
    if purpose.startswith("mcp:"):
        return "MCP " + purpose[4:].replace("_", " ")
    return PURPOSES.get(purpose, purpose.replace("_", " ").capitalize() or "Request")


_ONE = {"open_loops": vocab.FOLLOW_UP, "people": "person", "style_measures": "style measure"}  # where the first word isn't the one that changes, or not by its "s"


def _many(key: str) -> str:
    return vocab.FOLLOW_UPS if key == "open_loops" else key.replace("_", " ")


def _one(key: str) -> str:
    """A part's name for one of it: topics_so_far is "topic so far", summaries is "summary"."""
    if key in _ONE:
        return _ONE[key]
    first, *rest = key.split("_")
    if first.endswith("ies"):
        first = first[:-3] + "y"
    elif first.endswith("s") and not first.endswith("ss"):
        first = first[:-1]
    return " ".join([first, *rest])


def _found(payload) -> dict[str, int] | None:
    """What an answer to a search of messages holds."""
    if isinstance(payload, dict) and isinstance(found := payload.get("conversations"), list):
        return {"conversations": len(found), "messages": sum(len(x["messages"]) for x in found)}
    return None


def counts(payload, holds: dict[str, int] | None = None) -> str:
    """What a payload holds, as counts of its parts: "42 messages, 3 summaries". holds gives them for one that is all
    text, as a request to the outside model is: the job that wrote it knows them (#451)."""
    parts = []
    holds = holds or _found(payload)
    if holds is None and isinstance(payload, dict):
        holds = {key: len(value) for key, value in payload.items() if isinstance(value, (list, dict))}
    if holds:
        parts = [f"{n:,} {_one(key) if n == 1 else _many(key)}" for key, n in holds.items() if n]
    elif isinstance(payload, list):
        parts.append(f"{len(payload):,} item{'s' if len(payload) != 1 else ''}")
    return ", ".join(parts[:4])


def describe(purpose: str | None, payload, holds: dict[str, int] | None = None) -> str:
    """A short description of a send in structure and counts only, never names or text:
    "Conversation summary: 42 messages"."""
    held = counts(payload, holds)
    return purpose_label(purpose) + (": " + held if held else "")


def approvals(conn) -> dict[str, datetime]:
    """The kinds of request approved as a whole and still in force: {kind: when it was approved}."""
    out: dict[str, datetime] = {}
    for (kind, _on), at in approvals_by_level(conn).items():
        out[kind] = max(at, out.get(kind, at))
    return out


def approvals_by_level(conn) -> dict[tuple[str, int], datetime]:
    """The same for each kind and the privacy level that it was approved on, the only one it counts on (#595). The state has
    one that was given on Careful under the kind alone, and any other as kind@level."""
    raw = cfg.get_state(conn, "outside_approved_job_types", {}) or {}
    if isinstance(raw, list):  # from before approvals expired: their 30 days start now
        raw = {t: datetime.now(timezone.utc).isoformat() for t in raw}
    since = datetime.now(timezone.utc) - timedelta(days=APPROVAL_DAYS)
    out = {}
    for name, at in raw.items():
        kind, _, on = name.partition("@")
        try:
            on, when = int(on) if on else level.CAREFUL, datetime.fromisoformat(at)
        except (TypeError, ValueError):
            continue
        if when.tzinfo is None:
            when = when.replace(tzinfo=timezone.utc)
        if when > since:
            out[kind, on] = when
    return out


def _keep_approvals(conn, kinds: dict[tuple[str, int], datetime]) -> None:
    cfg.set_state(conn, "outside_approved_job_types", {
        kind if on == level.CAREFUL else f"{kind}@{on}": at.isoformat() for (kind, on), at in kinds.items()})


def approved_types(conn, on: int | None = None) -> list[str]:
    """The kinds approved as a whole, or only those that were approved on this privacy level."""
    return sorted({kind for kind, was in approvals_by_level(conn) if on in (None, was)})


def approve_type(conn, job_type: str, on: int = level.CAREFUL) -> None:
    """on: the privacy level that the request which was looked at was made on."""
    _keep_approvals(conn, approvals_by_level(conn) | {(job_type, on): datetime.now(timezone.utc)})


def revoke_type(conn, job_type: str, on: int | None = None) -> None:
    """on: only the approval given on this privacy level."""
    _keep_approvals(conn, {(kind, was): at for (kind, was), at in approvals_by_level(conn).items() if kind != job_type or on not in (None, was)})


def month_tokens(conn) -> int:
    """Outside model tokens used this month, the month as it runs where you are (#240)."""
    tz = cfg.tz_name(cfg.Config.load(conn))
    return conn.execute(
        """SELECT coalesce(sum(coalesce(prompt_tokens,0) + coalesce(completion_tokens,0)), 0) FROM llm_usage
           WHERE route = 'outside' AND at >= date_trunc('month', now() AT TIME ZONE %s) AT TIME ZONE %s""",
        (tz, tz)).fetchone()[0]


def release_budget_waits(conn, c: cfg.Config) -> int:
    """Requests that waited for the budget go back in the queue once what they need fits in what is left of it: a new
    month, or a higher budget set in Settings. They go in the order they would run, each counted against what is
    left, so a request larger than the whole budget stays until the budget is raised (#283) and doesn't stop a
    smaller one. One whose need isn't known (held by an earlier version, or its work asked for again since) goes when
    anything is left, and one that no longer goes to the outside model goes at once. Returns how many."""
    waiting = conn.execute("""SELECT id, type, budget_tokens FROM jobs WHERE status = 'waiting_budget'
                              ORDER BY priority, id""").fetchall()
    if not waiting:
        return 0
    budget = int(c.get("analysis.outside.monthly_token_budget") or 0)
    left = budget - month_tokens(conn)
    go = []
    for job_id, job_type, tokens in waiting:
        if budget and cfg.route(c, job_type) == "outside":
            if left <= 0 or (tokens or 0) > left:
                continue
            left -= tokens or 0
        go.append(job_id)
    return conn.execute(
        """UPDATE jobs SET status = 'pending', run_after = now(), finished_at = NULL, budget_tokens = NULL
           WHERE id = ANY(%s) AND status = 'waiting_budget'""", (go,)).rowcount


def check_gate(conn, c: cfg.Config) -> int:
    """Raise GateShut, with its reasons, unless every privacy check passes that stops text on the level chosen for the outside
    model: a job's prompt is free text, and a name the anonymiser missed would leave with it. The same gate as the
    reviewing model's label tasks (#3, #235). Returns that level."""
    st = level.status(conn, c, "outside")
    if not st["open"]:
        raise GateShut("waits until the privacy checks pass: " + "; ".join(gate.reasons(st)))
    return st["level"]


def _may_leave(conn, clean: CleanPayload | AsWritten, opened: int) -> int:
    """level.fits for the outside model, as a wait: the text is made again, and then waits if the gate is shut on the level of now."""
    try:
        return level.fits(conn, clean, "outside", opened)
    except level.Changed as e:
        raise GateShut(f"waits for a moment: {e}") from e


def _still_goes_outside(conn, c: cfg.Config, job_type: str) -> None:
    """A job keeps the settings that it began with. Set back to your own model since, or with sending switched off, it waits and is
    made again with those of now."""
    if cfg.route(c, job_type) == "outside" != cfg.route(cfg.Config.load(conn), job_type):
        raise GateShut("waits for a moment: this isn't set to the outside model any more")


def release_questions(conn, c: cfg.Config) -> int:
    """Questions whose request waited for your OK go back in the queue once your own model answers them, and the request goes:
    nobody has to approve what won't be sent (#8). Returns how many."""
    if cfg.reader_left_out() or cfg.route(c, "ask") == "outside":
        return 0
    theirs = [r[0] for r in conn.execute("SELECT id FROM outbound_pending WHERE job_type = 'ask' AND status = 'pending' ORDER BY id FOR UPDATE")]
    held = [r[0] for r in conn.execute("DELETE FROM outbound_pending WHERE id = ANY(%s) RETURNING job_id", (theirs,))]
    return conn.execute("""UPDATE jobs SET status = 'pending', run_after = now(), attempts = 0
                           WHERE id = ANY(%s) AND status = 'awaiting_approval'""", (held,)).rowcount if held else 0


def release_gate_waits(conn, c: cfg.Config) -> int:
    """Requests that waited for the privacy checks go back in the queue once those no longer stop them. A job that no
    longer goes to the outside model goes back at once. Returns how many."""
    types = [r[0] for r in conn.execute("SELECT DISTINCT type FROM jobs WHERE status = 'waiting_gate'").fetchall()]
    if types and (outside_key.target(conn, c).why or not level.status(conn, c, "outside")["open"]):
        types = [t for t in types if cfg.route(c, t) != "outside"]
    if not types:
        return 0
    return conn.execute(
        """UPDATE jobs SET status = 'pending', run_after = now(), finished_at = NULL
           WHERE status = 'waiting_gate' AND type = ANY(%s)""", (types,)).rowcount


# The checks that find names nobody told tealeaves about. What they find is replaced, and counted for the sent list.
FINDERS = ("presidio", "name_model", "llm_sweep")


def caught(clean: CleanPayload | AsWritten) -> int:
    """How many different names and other details in a payload only the privacy checks found (#226)."""
    return len({r["token"] for r in clean.replacements if r.get("source") in FINDERS})


def _log(conn, destination: str, clean: CleanPayload | AsWritten, job_id, approved_by, preview_shown, tokens=None,
         token_id=None, holds=None, on: int | None = None, provider: str | None = None) -> int:
    """on: the privacy level it left on. None for what has no text from your conversations. provider: whose outside model it went to."""
    return conn.execute(
        """INSERT INTO outbound_log (destination, purpose, job_id, payload_hash, token_count, replacements,
                                     approved_by, preview_shown, what, size_bytes, token_id, caught, level, provider)
           VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id""",
        (destination, clean.purpose, job_id, clean.hash(), tokens, len(clean.replacements), approved_by,
         preview_shown, describe(clean.purpose, clean.payload, holds), len(clean.json().encode()), token_id,
         caught(clean), on, provider or None),
    ).fetchone()[0]


def _made_for_leaving(clean, way: str) -> bool:
    """Whether a payload got the checks for text that leaves at all, or was made to go as written by this way. level.fits says
    whether that is enough now."""
    return clean.way == way if isinstance(clean, AsWritten) else clean.left_on is not None


def _model_of_now(conn, c: cfg.Config, made: str | None) -> outside_key.Target:
    """The outside model that a payload goes to: the one that it was made for, or none (#8). GateShut, so that it is made again, when that
    is another one now, and while there is none that a request could go to."""
    conn.execute("SELECT 1 FROM outside_key WHERE id = 1 FOR SHARE")  # it can't be changed or removed until this commits
    now = outside_key.settle(conn, cfg.Config.load(conn))
    if now.why:
        raise GateShut(f"waits until there is an outside model to ask: {now.why}")
    if not outside_key.made_for(made, now):
        raise GateShut("waits for a moment: the outside model was changed while this was made ready")
    return now


def _ask_gateway(conn, c: cfg.Config) -> bool:
    """For a key from Settings: the gateway says now that it has the routes, that its log can't hold a key, and that it has no outside
    model of its own. The worker's record of that can be a minute old. False where no such key is used, and then nothing is asked.
    Asked before any lock, as it can take a while. No answer, or another one, and the request waits."""
    import httpx

    from .. import models, runs
    from ..llm import ModelServerDown, ROUTES_TIMEOUT
    to = outside_key.target(conn, cfg.Config.load(conn))
    if to.kind != "page" or to.why:
        return False
    try:
        there = models.by_name(models.described(c, runs.read_routes(c, timeout=ROUTES_TIMEOUT) or []))
    except httpx.TransportError as e:
        raise ModelServerDown(f"nothing was sent, because the model gateway isn't answering: {type(e).__name__}", gateway=True) from e
    except (httpx.HTTPError, ValueError):  # another answer than its list of models says nothing
        there = {}
    if not (outside_key.routes_there(conn, there) and outside_key.log_is_quiet(conn, there)):
        raise GateShut(f"waits until there is an outside model to ask: {outside_key.LOUD}")
    if outside_key.env_has(conn, c, there) is not False:
        raise GateShut("waits for a moment: the model gateway was changed")
    return True


def _way(conn, now: outside_key.Target, asked: bool) -> tuple[str, str] | None:
    """The gateway's name and the key for a request with a key from Settings. None for the gateway's own. asked: what _ask_gateway said."""
    if now.kind != "page":
        return None
    if not asked:
        raise GateShut("waits for a moment: the outside model was changed while this was made ready")
    if not (key := outside_key.read(conn)):
        raise GateShut("waits until there is an outside model to ask: the key can't be read")
    return now.alias, key


def _minted(clean) -> bool:
    return isinstance(clean, CleanPayload | AsWritten) and clean._minted


def send_to_outside(conn, c: cfg.Config, llm, job_id: int, job_type: str, clean: CleanPayload | AsWritten,
                   messages: list[dict], schema: dict, person_ids: list[int], session_ids=(), optional: bool = False,
                   holds: dict[str, int] | None = None, wanted: Callable[[], bool] | None = None) -> dict:
    """Send a pseudonymised payload to the outside model, or hold it: while the privacy gate is shut (GateShut), or
    for your approval. session_ids names the conversations it was made from: if one of them is gone by now, nothing
    is held or sent (SourceGone). One you declined raises Declined; optional says on the held row that its job goes on
    without it, so that declining it doesn't end the job. holds says how much it holds, as counts alone: {"messages": 42}.
    wanted: whether what asked for it is still there, as a question you can delete is (#8); it locks that until the transaction ends."""
    if not _minted(clean):
        raise NotAllowed("only a payload that the anonymiser made can be sent to the outside model")
    if not _made_for_leaving(clean, "outside"):
        raise NotAllowed("this payload didn't get every check that the measurement counts")
    opened = check_gate(conn, c)  # before any lock: it asks the names service
    _ask_gateway(conn, c)
    _may_leave(conn, clean, opened)
    if _kept_out(conn, person_ids):
        raise NotAllowed("job involves an excluded person; it never goes to the outside model")
    if not lock_sources(conn, session_ids):
        raise SourceGone("a conversation this was made from was deleted meanwhile; it is made again from what is left")
    if wanted and not wanted():
        raise SourceGone(UNWANTED)
    to = _model_of_now(conn, c, clean.target)

    # This job had it answered already, and stopped at a later call (#477). A summary is stored as it comes instead.
    key = None if job_type == "session_summary" else _answer_key(conn, c, clean, schema, to)
    if key and (kept := conn.execute("SELECT answer FROM outside_answers WHERE job_id = %s AND key = %s",
                                     (job_id, key)).fetchone()):
        conn.commit()  # let go of the locks: the job's next steps can take long
        return kept[0]

    on = _may_leave(conn, clean, opened)  # again, as the locks can be waited for
    _still_goes_outside(conn, c, job_type)
    est_tokens = len(clean.json()) // 3 + 1500
    # Once you declined what a job can go on without, it isn't asked for again in that job, whatever is in it by then.
    if (optional or job_type in YOUR_WORD) and conn.execute(
            """SELECT 1 FROM outbound_pending WHERE job_id = %s AND status = 'rejected' AND (%s OR (payload->>'optional')::boolean)""",
            (job_id, job_type in YOUR_WORD)).fetchone():
        raise Declined("you rejected this kind of payload for this job")
    budget = int(c.get("analysis.outside.monthly_token_budget") or 0)
    if budget and (used := month_tokens(conn)) + est_tokens > budget:
        raise OverBudget(est_tokens, used, budget)

    mode = "always" if cfg.Config.load(conn).get("analysis.outside.require_preview") == "always" \
        else c.get("analysis.outside.require_preview") or "per_job_type"  # chosen since the job began, it holds for this one too
    if mode == "never" and job_type in YOUR_WORD:
        mode = "per_job_type"
    if conn.execute("""SELECT 1 FROM outbound_pending no WHERE job_id = %s AND status = 'rejected' AND NOT coalesce((payload->>'optional')::boolean, false)
                         AND NOT EXISTS (SELECT 1 FROM outbound_pending yes WHERE yes.job_id = no.job_id AND yes.id > no.id
                                                    AND (yes.status = 'approved_by_type' OR yes.payload ? 'kind'))""", (job_id,)).fetchone():
        mode = "always"  # you declined one of this job: with another text it asks again, until you approve its kind there
    preview_shown = False
    approved_by = "job_type_approval"
    if conn.execute(
            """SELECT 1 FROM outbound_pending WHERE job_id = %s AND payload->>'hash' = %s AND status = 'rejected'""",
            (job_id, clean.hash())).fetchone():
        # A payload you declined never goes out, even after its kind is approved or previews are switched off.
        raise Declined("you rejected this payload")
    seen = conn.execute(
        """SELECT 1 FROM outbound_pending WHERE job_id = %s AND payload->>'hash' = %s AND status = 'approved'
             AND (target = %s OR %s AND coalesce(target, 'env:') = 'env:')""",
        (job_id, clean.hash(), to.mark, to.kind == "env")).fetchone()
    if seen:  # you looked at this exact payload and said send
        preview_shown, approved_by = True, "preview"
    elif mode == "always" or (mode == "per_job_type" and job_type not in approved_types(conn, on)):
        row = conn.execute(
            """SELECT id, status FROM outbound_pending WHERE job_id = %s AND payload->>'hash' = %s
                 AND (status <> 'approved_by_type' OR coalesce(level, 1) = %s) AND (target = %s OR %s AND coalesce(target, 'env:') = 'env:') ORDER BY id DESC LIMIT 1""",
            (job_id, clean.hash(), on, to.mark, to.kind == "env"),
        ).fetchone()
        if not row or row[1] == "pending":
            if not row:
                conn.execute(
                    """INSERT INTO outbound_pending (job_id, job_type, destination, payload, replacements, person_ids,
                                                         session_ids, level, target)
                       VALUES (%s, %s, 'outside', %s, %s, %s, %s, %s, %s)""",
                    (job_id, job_type, Jsonb({"hash": clean.hash(), "body": clean.payload, "messages": messages,
                           **({"optional": True} if optional else {}), **({"holds": holds} if holds else {})}),
                     Jsonb(clean.replacements), [int(p) for p in person_ids or ()],
                     sorted({int(x) for x in session_ids or ()}), on, to.mark),
                )
            raise HeldForApproval(f"{job_type} payload waits for your approval in the web UI")
        if row[1] == "rejected":
            raise Declined("you rejected this payload")
        preview_shown = True
        approved_by = "preview"
    elif mode == "never":
        approved_by = "preview_off"

    _log(conn, "outside", clean, job_id, approved_by, preview_shown, est_tokens, holds=holds, on=on, provider=to.provider)
    conn.commit()

    def still() -> tuple[str, str] | None:
        asked = _ask_gateway(conn, c)
        _may_leave(conn, clean, on)
        _still_goes_outside(conn, c, job_type)
        if wanted and not wanted():
            raise SourceGone(UNWANTED)
        way = _way(conn, _model_of_now(conn, c, to.mark), asked)
        conn.commit()  # nothing stays open while the model reads
        return way
    gate_of_it = Gate(still)
    gate_of_it.still()  # the log and the locks can have been waited for
    try:
        answer = llm.complete_json(job_type, messages, schema, route="outside", gate=gate_of_it)
    except (LLMError, GateShut, SourceGone):
        conn.commit()  # what the answers cost counts towards the month's budget, also when the job fails on them
        raise
    if key:
        _keep_answer(conn, job_id, key, answer, person_ids, session_ids, clean)
    return answer


def declined(job_type: str, error: str | None) -> bool:
    """Whether a job that failed did so because you declined its request, and is over for good."""
    return job_type in YOUR_WORD and bool(error) and error.endswith((REJECTED, "you rejected this payload", "you rejected this kind of payload for this job"))


def _kept_out(conn, person_ids) -> bool:
    """Whether one of these people is excluded or forgotten. They stay locked until this commits, so a Forget starting now
    waits and then finds what was stored about them (#275)."""
    return bool(person_ids) and any(r[0] for r in conn.execute(
        "SELECT excluded OR forgotten_at IS NOT NULL FROM persons WHERE id = ANY(%s) ORDER BY id FOR SHARE",
        (list(person_ids),)).fetchall())


def _answer_key(conn, c: cfg.Config, clean: CleanPayload | AsWritten, schema: dict, to: outside_key.Target) -> str:
    """What an answer is kept under: any other text, form of answer or model behind the gateway's name is another request."""
    from .. import models

    alias = c.get("analysis.models.outside") or "outside-reader"
    model = (models.recorded(conn).get(alias) or {}).get("model")
    if to.kind == "page":
        alias, model = to.alias, to.mark
    return hashlib.sha256(json.dumps([clean.hash(), schema, alias, model], sort_keys=True).encode()).hexdigest()


def _keep_answer(conn, job_id: int, key: str, answer: dict, person_ids, session_ids, clean: CleanPayload | AsWritten) -> None:
    """Keep an answer until its job ends (#477), as it came. Not when what it was made from went while the
    model read it, nor when the job did, nor one with names in it once anybody was forgotten or kept out meanwhile."""
    from ..chats import hold_people

    if isinstance(clean, AsWritten):
        hold_people(conn)
        if clean.left_out != left_out_now(conn):
            return conn.commit()
    if not _kept_out(conn, person_ids) and lock_sources(conn, session_ids):
        conn.execute("""INSERT INTO outside_answers (job_id, key, answer, person_ids, session_ids)
                        SELECT id, %s, %s, %s, %s FROM jobs WHERE id = %s AND status = 'running' FOR KEY SHARE
                        ON CONFLICT DO NOTHING""",
                     (key, Jsonb(answer), [int(p) for p in person_ids or ()],
                      sorted({int(x) for x in session_ids or ()}), job_id))
    conn.commit()


def send_test(conn, c: cfg.Config, llm, job_id: int, messages: list[dict], schema: dict, made: str | None = None) -> dict:
    """Send the outside model the app's own test (#392): fixed, invented text, with nothing read from the database, so
    the privacy gate and the preview have nothing to check. It goes only while sending is allowed, counts towards the
    month's budget and is in the log like every request. With a key from Settings it is asked once, whatever comes back (#8).
    made: the mark of the outside model to test. Another one by now isn't sent anything."""
    if not cfg.outside_enabled(c):
        raise NotAllowed("nothing is sent to an outside model while that is off")
    _ask_gateway(conn, c)
    to = _model_of_now(conn, c, made or outside_key.target(conn, cfg.Config.load(conn)).mark)
    # keep: the app's own fixed text, which has no names in it
    clean = Anonymiser(conn, c, name_detector=None).pseudonymise(
        {"messages": messages}, purpose="outside:model_test", sweep=False, keep=frozenset({"messages"}))
    est_tokens = len(clean.json()) // 3 + 1500
    budget = int(c.get("analysis.outside.monthly_token_budget") or 0)
    if budget and (used := month_tokens(conn)) + est_tokens > budget:
        raise OverBudget(est_tokens, used, budget)
    _log(conn, "outside", clean, job_id, "test", False, est_tokens, provider=to.provider)
    conn.commit()

    def still() -> tuple[str, str] | None:
        if not cfg.outside_enabled(cfg.Config.load(conn)):
            raise NotAllowed("nothing is sent to an outside model while that is off")
        asked = _ask_gateway(conn, c)
        way = _way(conn, _model_of_now(conn, c, to.mark), asked)
        conn.commit()
        return way
    gate_of_it = Gate(still, once=True) if to.kind == "page" else GATE
    gate_of_it.still()
    return llm.complete_json("model_test", clean.payload["messages"], schema, route="outside", gate=gate_of_it)


def lock_sources(conn, session_ids) -> bool:
    """Whether every conversation is still there. They stay locked until the transaction ends, so deleting them waits
    and then finds the row held from them (purge_previews locks them first, #275)."""
    ids = sorted({int(x) for x in session_ids or ()})
    return not ids or len(conn.execute("SELECT id FROM sessions WHERE id = ANY(%s) ORDER BY id FOR KEY SHARE",
                                       (ids,)).fetchall()) == len(ids)


def hold_for_mcp(conn, c: cfg.Config, job_type: str, clean: CleanPayload | AsWritten, check_item_id: int | None = None,
                 person_ids=(), session_ids=(), same: str | None = None, most: int | None = None) -> str:
    """Whether an MCP item that carries conversation text may go: "go", "held" (it waits for your approval on
    the Requests page, which it is put on now), "rejected" (you declined it) or "gone" (its check item or a conversation
    it was made from was deleted, by Forget perhaps, before it could be held). The same approval as the outside route: approving the kind lasts
    APPROVAL_DAYS; with "Ask about every request", every item waits. The held row names what it was made from (the
    check item, its people and conversation), so Forget and deleting a chat delete it (purge_previews, #275).
    same: what an approval of this one holds for, where something in it changes by itself, as how many days ago it was; its hash
    otherwise. most: "full" when so many of the kind wait already."""
    if not _minted(clean) or isinstance(clean, AsWritten) and job_type not in MESSAGES.values():
        raise NotAllowed("only a pseudonymised payload can be served over MCP, but for messages on the level As written")
    if not _made_for_leaving(clean, "apps"):
        raise NotAllowed("this item didn't get every check that the measurement counts")
    on = level.fits(conn, clean, "apps")
    row = conn.execute(
        """SELECT status FROM outbound_pending WHERE job_id IS NULL AND job_type = %s AND payload->>'hash' = %s
             AND (status <> 'approved_by_type' OR coalesce(level, 1) = %s) ORDER BY id DESC LIMIT 1""", (job_type, same or clean.hash(), on)).fetchone()
    if row and row[0] == "rejected":
        return "rejected"
    if row and row[0] in ("approved", "approved_by_type"):
        return "go"
    mode = c.get("analysis.outside.require_preview") or "per_job_type"
    if mode == "never" or (mode == "per_job_type" and job_type in approved_types(conn, on)):
        return "go"
    if not row:
        if most is not None and conn.execute("SELECT count(*) FROM outbound_pending WHERE job_id IS NULL AND job_type = %s AND status = 'pending'",
                                             (job_type,)).fetchone()[0] >= most:
            return "full"
        # Lock the item while the preview is stored: a Forget deleting it right now finishes first, and then there is
        # nothing to hold. The same for its conversations.
        if not lock_sources(conn, session_ids):
            return "gone"
        if check_item_id is not None and not conn.execute(
                "SELECT 1 FROM check_items WHERE id = %s FOR KEY SHARE", (check_item_id,)).fetchone():
            return "gone"
        conn.execute(
            """INSERT INTO outbound_pending (job_id, job_type, destination, payload, replacements, check_item_id,
                                             person_ids, session_ids, level)
               VALUES (NULL, %s, 'mcp', %s, %s, %s, %s, %s, %s)""",
            (job_type, Jsonb({"hash": same or clean.hash(), "body": clean.payload}), Jsonb(clean.replacements), check_item_id,
             [int(p) for p in person_ids or ()], [int(x) for x in session_ids or ()], on))
    return "held"


# A row o of outbound_pending that purge_previews deletes
_MADE_FROM = """(o.person_ids && %(p)s::bigint[] OR o.session_ids && %(s)s::bigint[]
               OR ((o.session_ids = '{}' OR EXISTS (SELECT 1 FROM unnest(o.session_ids) u(id)
                                                      WHERE NOT EXISTS (SELECT 1 FROM sessions g WHERE g.id = u.id)))
                   AND (o.job_type = 'self_profile' OR o.person_ids && ARRAY(
                       SELECT DISTINCT ch.counterpart_person_id FROM sessions x JOIN chats ch ON ch.id = x.chat_id
                        WHERE x.id = ANY(%(s)s::bigint[]) AND ch.counterpart_person_id IS NOT NULL)))
               OR o.job_id IN (SELECT j.id FROM jobs j
                                WHERE j.scope->>'person_id' = ANY(%(p)s::bigint[]::text[])
                                   OR j.scope->>'chat_id' IN (SELECT chat_id::text FROM sessions
                                                               WHERE id = ANY(%(s)s::bigint[])))
               OR (jsonb_typeof(o.replacements) = 'array' AND EXISTS (
                       SELECT 1 FROM jsonb_array_elements(o.replacements) r
                         JOIN pseudonyms ps ON ps.token = r->>'token'
                        WHERE ps.person_id = ANY(%(p)s::bigint[]))))"""


def _naming(conn, people: list[int]) -> tuple[list[int], list[int]]:
    """The requests and the kept answers that have a name of one of these people in them: one that goes as written (#595) has no
    stand-in that would say it. As (the requests' ids, the answers' jobs)."""
    rows = conn.execute("SELECT id, payload->'body' FROM outbound_pending WHERE level >= %s", (level.AS_WRITTEN,)).fetchall() if people else []
    answers = conn.execute("SELECT DISTINCT job_id, answer FROM outside_answers").fetchall() if people else []
    if not rows and not answers:
        return [], []
    finder = Anonymiser(conn, cfg.Config.load(conn), name_detector=None).finder_of({*people})
    return [i for i, x in rows if finder(x)], sorted({i for i, x in answers if finder(x)})


def made_from(conn, person_ids=(), session_ids=()) -> tuple[int, int]:
    """How many requests purge_previews would delete: (those waiting, those decided)."""
    if not person_ids and not session_ids:
        return 0, 0
    return conn.execute(f"""SELECT count(*) FILTER (WHERE o.status = 'pending'), count(*) FILTER (WHERE o.status <> 'pending')
                            FROM outbound_pending o WHERE {_MADE_FROM} OR o.id = ANY(%(n)s)""",
                        {"p": [*person_ids], "s": [*session_ids], "n": _naming(conn, [*person_ids])[0]}).fetchone()


def purge_previews(conn, person_ids=(), session_ids=()) -> int:
    """Delete the requests on the Requests page made from these people's or conversations' text, waiting or decided
    (#275): a row linked to one of them, an outside model request of a job about one of these people or about a
    chat these conversations are in, or a row whose replacements hold a stand-in of one of these people. A row that
    doesn't name its conversations (made before they were recorded), or names one that is gone (grouped again since), goes when it is about the person these chats are
    with, and your own profile's always, as it reads every direct chat. Run before
    their pseudonyms and conversations go. The outbound log keeps what was sent as a hash, counts and size only.
    A job that waited on a deleted request runs again, on what is left: nothing else would ever release it, and it
    would block a new one like it. Returns the rows deleted."""
    p = [int(x) for x in person_ids or ()]
    s = [int(x) for x in session_ids or ()]
    if not p and not s:
        return 0
    # Wait for anything being held from them right now, then see it; what is held after this finds them gone.
    conn.execute("SELECT 1 FROM persons WHERE id = ANY(%s) ORDER BY id FOR NO KEY UPDATE", (p,))
    conn.execute("SELECT 1 FROM sessions WHERE id = ANY(%s) ORDER BY id FOR UPDATE", (s,))
    named, answers = _naming(conn, p)
    gone = conn.execute(
        f"""DELETE FROM outbound_pending o WHERE {_MADE_FROM} OR o.id = ANY(%(n)s)
           RETURNING o.job_id""", {"p": p, "s": s, "n": named}).fetchall()
    # And the answers kept for jobs that go on (#477), by what they were made from and whom they name.
    conn.execute(
        """DELETE FROM outside_answers a
            WHERE a.job_id = ANY(%(a)s) OR a.person_ids && %(p)s::bigint[] OR a.session_ids && %(s)s::bigint[]
               OR EXISTS (SELECT 1 FROM unnest(a.session_ids) u(id)
                           WHERE NOT EXISTS (SELECT 1 FROM sessions g WHERE g.id = u.id))
               OR EXISTS (SELECT 1 FROM pseudonyms ps WHERE ps.person_id = ANY(%(p)s::bigint[])
                                                        AND strpos(a.answer::text, ps.token) > 0)""", {"p": p, "s": s, "a": answers})
    conn.execute("""UPDATE jobs SET status = 'pending', run_after = now(), attempts = 0
                    WHERE id = ANY(%s) AND status = 'awaiting_approval'""", ([r[0] for r in gone if r[0]],))
    return len(gone)


def log_mcp(conn, clean: CleanPayload | AsWritten, tool: str, token_id: int | None = None, text: bool = True, parts=(),
            opened: int | None = None) -> int:
    """Record an MCP response, with the token that asked for it (None: the server token). Returns the row id. text:
    whether it has words from your conversations in it, or written from them: False only for figures and dates, and for
    an answer whose parts with such words were made ready one by one, which are then the parts. opened: the level that the gate was open on. level.Changed when what was
    made ready may not leave on the level that holds now."""
    if not _minted(clean):
        raise NotAllowed("MCP results must come from the anonymiser")
    if isinstance(clean, AsWritten) and not text:
        raise NotAllowed("an answer with real names in it counts as one with text")
    if text and not _made_for_leaving(clean, "apps"):
        raise NotAllowed("this answer didn't get every check that the measurement counts")
    return _log(conn, "mcp", clean, None, "mcp_token", False, len(clean.json()) // 4, token_id,
                on=max((level.fits(conn, x, "apps", opened) for x in ([clean] if text else parts)), default=None))
