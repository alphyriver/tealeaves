"""MCP server for AI clients (streamable HTTP, bearer token, on your own network only).

The reviewing model sees pseudonyms (Person_017) and Self for the names that are found; a name can be missed. Every response passes pseudonymise() and is
written to outbound_log. Excluded people return nothing and are never listed. The read tools write nothing
except the outbound log and the call record, and never return message text.

The check tools (#41, check_jobs) are the exception, in their own scope ("Checks by the reviewing model"): check_next serves the
items of the reviewing model's Checks batches (conversations with stand-ins for the names that are found, never a subject line), the
first of each kind held for your approval, and check_submit saves the reviewing model's answers on those items and nowhere else.
A refused answer is recorded in mcp_calls as refused, with the reason.

Each app has its own token, made on the Apps page (tokens.py): a token lists and calls only the tools
in its scope, and every call is recorded in mcp_calls with the token that made it, refused and failed calls too.
The mcp_token secret, if there is one, works as the server token, until the Apps page turns it off.
"""
from __future__ import annotations

import contextlib
import contextvars
import hashlib
import json
import logging
import os
import re
import time
import unicodedata
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone

import anyio
import anyio.to_thread
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.routing import Mount, Route

from .. import check_jobs, check_status, search as words_search
from .. import config as cfg
from .. import app_index, app_messages, db, eligible, embedding, logs
from ..analysis import llm_jobs
from ..analysis.sessions import SUMMARY_READ
from ..chats import hold_people
from ..api import guard
from ..privacy import gate, level, outbound
from ..privacy.anonymiser import Anonymiser, ExtraCheckNotRun, ForgottenUnknown
from . import tokens

log = logging.getLogger(__name__)

INSTRUCTIONS = """Access to the owner's personal chat analysis. People appear as stable tokens such as Person_017;
the owner is Self. Tokens are stable across conversations. An answer with names says whose tokens are in it, and tools
still ask for the token. Ratings are model guesses from text with evidence, not
measurements, and a confidence is the number the model gave itself, held lower where little backs the rating, not a
measured chance of being right; compare a person with their own past rather than with others. With the check tools,
check the local model's work: check_list, then check_next for tasks and check_submit for each answer, following
each task's instructions and answer_schema, until check_next has nothing left."""

# What the tool running now has sent back: {"outbound_id": ..., "size": ...}, filled in by _respond.
_CALL: contextvars.ContextVar[dict | None] = contextvars.ContextVar("tealeaves_mcp_call", default=None)


# Whether nothing about the request says that it came from outside your home network (guard.from_home)
_FROM_HOME: contextvars.ContextVar[bool] = contextvars.ContextVar("tealeaves_mcp_from_home", default=False)
_KNOWN = {**tokens.TOOLS, tokens.MESSAGES_TOOL: ""}


def _allowed(name: str) -> bool:
    caller = tokens.CURRENT.get()
    if name == tokens.MESSAGES_TOOL:
        return caller is not None and caller.id is not None and caller.message_search in (tokens.OWN, tokens.OUTSIDE)
    return caller is not None and tokens.REMOVED_TOOLS.get(name, name) in caller.scope


class ScopedServer(MCPServer):
    """Lists and runs only the tools the calling token may use, and records every call."""

    async def list_tools(self):
        return [t for t in await super().list_tools() if _allowed(t.name)]

    async def call_tool(self, name, arguments, context=None):
        caller = tokens.CURRENT.get()
        args = dict(arguments or {})
        if not _allowed(name):
            if caller is not None and (name in _KNOWN or name in tokens.REMOVED_TOOLS):
                await anyio.to_thread.run_sync(_record, caller, name, args, "refused", tokens.NOT_IN_SCOPE)
            shown = name if name in _KNOWN or name in tokens.REMOVED_TOOLS else "that tool"
            raise ToolError(f"This token may not use {shown}. Its scope is set on the Apps page.")
        if name in tokens.REMOVED_TOOLS:
            why = f"{name} was removed in 0.13.0. Use {tokens.REMOVED_TOOLS[name]} instead."
            await anyio.to_thread.run_sync(_record, caller, name, args, "refused", why)
            raise ToolError(why)
        state: dict = {}
        mark = _CALL.set(state)
        try:
            result = await super().call_tool(name, arguments, context)
        except Exception as exc:
            # The SDK wraps what a tool raises in a ToolError; Refused is a tool turning the call down, anything else
            # a failure, recorded by its type only.
            why = exc.__cause__ if isinstance(exc.__cause__, Refused) else None
            await anyio.to_thread.run_sync(_record, caller, name, args, "refused" if why else "failed",
                                           str(why) if why else type(exc).__name__)
            raise
        finally:
            _CALL.reset(mark)
        await anyio.to_thread.run_sync(_record, caller, name, args, "ok", None, state.get("size"),
                                       state.get("outbound_id"))
        return result


class Refused(ToolError):
    """A call the tool turns down, such as an answer to a task that isn't open: recorded as refused, with the reason,
    and returned to the app as an error. The reason is the app's own words."""


def _record(caller, name, args, status, detail=None, size=None, outbound_id=None) -> None:
    try:
        with db.tx() as conn:
            tokens.record_call(conn, caller, name, args, status, detail, size, outbound_id)
    except Exception:  # a call must not fail because its record couldn't be written; the log says so
        log.exception("could not record an MCP call to %s", name)


# The only words of a request that may be in the log: what an app sends as a name or an address can be any text (logs.py)
logs.OWN_NAMES.update(_KNOWN, tokens.REMOVED_TOOLS, """
initialize ping tools/list tools/call prompts/list prompts/get resources/list resources/read resources/templates/list resources/subscribe
resources/unsubscribe completion/complete logging/setLevel notifications/initialized notifications/cancelled notifications/progress
""".split())
_PATHS = ("/mcp", "/mcp/", "/healthz")


def _known_paths(record: logging.LogRecord) -> bool:
    """The access log has the path of a request, which an app can make up too."""
    if isinstance(record.args, tuple) and len(record.args) == 5 and str(record.args[2]).partition("?")[0] not in _PATHS:
        record.args = (*record.args[:2], "(another path)", *record.args[3:])
    return True


server = ScopedServer("tealeaves", instructions=INSTRUCTIONS)

# Weekly counts that add up across weeks; every ratio in a summary is rebuilt from these.
SUM_METRICS = ("messages.sent", "messages.received", "words.sent", "words.received", "sessions",
               "sessions_started_by_me", "questions.sent", "questions.received", "emoji.sent", "emoji.received",
               "formal.sent", "formal.received", "informal.sent", "informal.received", "scored.sent",
               "scored.received", "turns.sent", "turns.received")
# Weekly values that can't be added: medians and means, combined with a weight from SUM_METRICS.
WEIGHTED = {"reply_latency_median.sent": "turns.sent", "reply_latency_median.received": "turns.received",
            "sentiment_mean.sent": "scored.sent", "sentiment_mean.received": "scored.received",
            "style_matching": "sessions"}
PLATFORMS = ("telegram",)  # where messages come from, as the importers write it
SHOWN_SUMS = ("messages.sent", "messages.received", "words.sent", "words.received", "sessions")
MAX_WINDOW_DAYS = 3650


def _today(c) -> date:
    """The day it is in the app's time zone, which the rollups' days are in too (#618)."""
    return datetime.now(cfg.tz(c)).date()


def _since(c, window_days: int) -> date:
    return _today(c) - timedelta(days=max(1, min(int(window_days), MAX_WINDOW_DAYS)))


def _weighted_median(pairs: list[tuple[float, float]]) -> float:
    """Median of weekly medians, each week counting as often as it had replies, so one slow week with a
    single reply can't pull the result away from the weeks that hold most of the conversation."""
    pairs = sorted(pairs)
    half = sum(w for _v, w in pairs) / 2
    run = 0.0
    for v, w in pairs:
        run += w
        if run >= half:
            return v
    return pairs[-1][0]


def _combine(rows) -> dict:
    """Weekly (metric, value) rows grouped by week -> one summary for the whole window."""
    sums: dict[str, float] = {}
    weekly: dict[object, dict[str, float]] = {}
    for metric, start, value in rows:
        weekly.setdefault(start, {})[metric] = value
        if metric in SUM_METRICS:
            sums[metric] = sums.get(metric, 0.0) + value
    g = lambda m: sums.get(m, 0.0)  # noqa: E731
    out = {m: round(g(m), 3) for m in SHOWN_SUMS if m in sums}
    if g("sessions"):
        out["initiation_ratio"] = round(g("sessions_started_by_me") / g("sessions"), 3)
    if g("words.sent") + g("words.received"):
        out["word_share"] = round(g("words.sent") / (g("words.sent") + g("words.received")), 3)
    for d in ("sent", "received"):
        if g(f"messages.{d}") and f"questions.{d}" in sums:
            out[f"question_ratio.{d}"] = round(g(f"questions.{d}") / g(f"messages.{d}"), 3)
        if g(f"words.{d}") and f"emoji.{d}" in sums:
            out[f"emoji_rate.{d}"] = round(100.0 * g(f"emoji.{d}") / g(f"words.{d}"), 3)
    for metric, weight in WEIGHTED.items():
        pairs = [(w[metric], w.get(weight) or 1.0) for w in weekly.values() if metric in w]
        if not pairs:
            continue
        if "median" in metric:
            out[metric] = round(_weighted_median(pairs), 3)
        else:
            out[metric] = round(sum(v * w for v, w in pairs) / sum(w for _v, w in pairs), 3)
    return out


@dataclass
class Read:
    """What an answer was made from, looked up again just before it goes out."""
    people: set[int] = field(default_factory=set)
    findings: set[int] = field(default_factory=set)
    events: set[int] = field(default_factory=set)   # life events
    labels: list[tuple[list[int], int | None]] = field(default_factory=list)  # (conversations, person) as _left_out takes
    tasks: list[dict] = field(default_factory=list)  # check tasks
    made: list = field(default_factory=list)         # and each of them as it was made ready (a CleanPayload)


def _left_out(conn, sessions: list[int], pid: int | None) -> bool:
    """eligible.rests_on_left_out for a reading made from these conversations; pid None for your own profile."""
    return conn.execute(f"SELECT {eligible.rests_on_left_out('%(ids)s::bigint[]', '%(pid)s::bigint')}",
                        {"ids": sessions, "pid": pid}).fetchone()[0]


def _still_there(conn, read: Read) -> bool:
    """Whether nobody and nothing the answer was made from was forgotten, deleted or kept out since it was read. The
    people stay locked until this commits, so that a Forget starting now waits until the answer is logged."""
    people = sorted(read.people)
    if len(conn.execute("SELECT id FROM persons WHERE id = ANY(%s) AND NOT excluded AND forgotten_at IS NULL "
                        "ORDER BY id FOR SHARE", (people,)).fetchall()) != len(people):
        return False
    found = conn.execute(
        f"""SELECT count(*) FROM findings f WHERE f.id = ANY(%s) AND NOT CASE f.kind
              WHEN 'topic' THEN {_TOPIC_LEFT_OUT} WHEN 'open_loop' THEN {_LOOP_LEFT_OUT}
              WHEN 'summary' THEN {eligible.read_left_out("ARRAY[f.session_id]")} ELSE false END""",
        (sorted(read.findings),)).fetchone()[0]
    events = conn.execute("SELECT count(*) FROM annotations WHERE id = ANY(%s)", (sorted(read.events),)).fetchone()[0]
    return (found == len(read.findings) and events == len(read.events)
            and not any(_left_out(conn, ids, pid) for ids, pid in read.labels)
            and (not read.tasks or check_jobs.still_open(conn, read.tasks)))


def _respond(tool: str, payload, keep: frozenset[str] = frozenset(), text: bool = True, read: Read | None = None,
             transcripts: frozenset[str] = frozenset(), whole=None, cut: dict[str, int] | None = None, stand_ins: bool = False,
             without: frozenset[str] = frozenset(), last_look=None) -> dict:
    """keep: fields of the app's own fixed text that go out unchanged, and transcripts: those with a transcript (both
    Anonymiser.pseudonymise). text: whether the
    answer has any words from your conversations, or written from them. It then gets every check that the measurement
    behind the privacy gate counts (#453), and False is only for figures, dates and the app's own words. read: what it
    was made from, which an answer with text must say: your own model can take minutes over it, and by then the gate may
    have shut or someone in it may have been forgotten. whole: looks at the answer as it would go out, and raises if it may not; what it
    returns goes in its place, if it returns something, which can only be a part of it.
    cut: {field: characters that each text in it is cut to}, once it has its stand-ins: none is cut through. On the privacy level
    As written (level.py, #595) the answer goes with the real names, and says whom each Person_017 in it stands for. stand_ins:
    for one that never does, as the label tasks. without: as in level.status. last_look: called with the answer when nothing else can
    stop it, while nobody can be forgotten, deleted, kept out or merged; it raises if it may not go."""
    if text and read is None:
        raise PermissionError("an answer with text must say what it was made from")
    caller = tokens.CURRENT.get()
    with db.tx() as conn:
        c = cfg.Config.load(conn)
        as_written = not stand_ins and level.of(c, "apps") >= level.AS_WRITTEN
        llm = None if as_written else _sweep_llm(c, conn, text)
        anon = Anonymiser(conn, c, llm=llm)
        anon.before_the_wait = conn.commit  # new stand-ins, which other work would wait for while your model reads
        payload = {k: anon.owner_as_self(v) if k in BY_A_MODEL else v for k, v in payload.items()}
        try:
            if as_written:
                text, read = True, read or Read()  # with names in it, figures are no longer only figures
                payload, people = _with_names(conn, anon, payload)
                read.people |= people
                clean = anon.as_written(payload, purpose=f"mcp:{tool}", way="apps", keep=keep, transcripts=transcripts)
            else:
                clean = anon.pseudonymise(payload, purpose=f"mcp:{tool}", keep=keep, every_check=text, transcripts=transcripts,
                                          own_decision="apps" if level.of(c, "apps") >= level.OWN_DECISION else None)
        except level.Changed as e:
            raise Refused(f"{str(e)[0].upper()}{str(e)[1:]}. Ask again.") from None
        except (ExtraCheckNotRun, ForgottenUnknown) as e:  # so that the app and its calls on the Apps page say why (#464)
            raise Refused(str(e)) from None
        finally:
            if llm is not None:
                llm.http.close()
        clean.payload = _cut(clean.payload, cut or {})
        if whole:
            conn.commit()  # what was found stays found
            clean.payload = whole(clean.payload) or clean.payload
        size = len(clean.json().encode())
        if size > MAX_REPLY_CHARS:  # refused before the sent log: it never leaves
            raise TooLong(f"The answer is {size} characters, over the {MAX_REPLY_CHARS} one reply may hold. Ask for "
                          "less: a shorter window, fewer metrics or people, or the next page.")
        opened = None
        if text or (read and read.tasks):
            opened = _gate(conn, cfg.Config.load(conn), level.OWN_DECISION if stand_ins else level.AS_WRITTEN, without)  # before any lock: it asks the names service
        if as_written or last_look:
            hold_people(conn)  # before the people's rows, as Forget does
        if read and not _still_there(conn, read):
            raise Refused("Someone or something in this answer was removed or changed in tealeaves while it was being "
                          "made. Ask again.")
        try:
            if last_look:
                last_look(conn, clean)
            oid = outbound.log_mcp(conn, clean, tool, caller.id if caller else None, text=text, parts=read.made if read else (), opened=opened)
        except level.Changed as e:
            raise Refused(f"{str(e)[0].upper()}{str(e)[1:]}. Ask again.") from None
    state = _CALL.get()
    if state is not None:
        state.update(outbound_id=oid, size=size)
    return clean.payload


def _with_names(conn, anon, payload: dict) -> tuple[dict, set[int]]:
    """payload with the name of everyone whose stand-in is in it, as names: {"Person_017": "Ana Lim"}, and who they are. The
    stand-ins stay what an app asks with. Nobody you keep out or forgot is among them, and no contact without a name."""
    tokens = sorted(set(re.findall(r"\bPerson_\d{3,}\b", json.dumps(payload, ensure_ascii=False, default=str))))
    people = {t: pid for t in tokens if (pid := anon.person_for_token(t)) is not None}
    names = dict(conn.execute("SELECT id, display_name FROM persons WHERE id = ANY(%s) AND NOT excluded AND forgotten_at IS NULL "
                              "AND display_name !~* '^unknown '",
                              ([*people.values()],)).fetchall())
    called = {t: names[pid] for t, pid in people.items() if names.get(pid)}
    return ({**payload, "names": called} if called else payload), {people[t] for t in called}


def _cut(v, cuts: dict[str, int], chars: int | None = None):
    if isinstance(v, dict):
        return {k: _cut(x, cuts, cuts.get(k, chars)) for k, x in v.items()}
    if isinstance(v, list):
        return [_cut(x, cuts, chars) for x in v]
    return app_index.cut(v, chars) if isinstance(v, str) and chars is not None else v


# The parts of an answer that a model wrote, which may call you Me
BY_A_MODEL = frozenset({"labels", "topics", "open_loops", "owes", "loops", "summaries", "matches"})
MAX_REPLY_CHARS = 60_000  # one answer, as JSON after stand-ins; large replies were the trouble in archived issue 34
PAGE = 20                 # items a page in the tools that list (#1); next_cursor asks for the next page


class TooLong(Refused):
    """An answer over MAX_REPLY_CHARS: refused rather than sent, so a client never gets a reply it can't hold."""


def _page(items: list, cursor: str | int | None, size: int = PAGE) -> tuple[list, str | None]:
    """One page of items from cursor (an offset this server gave out), and the cursor of the next page or None."""
    try:
        start = max(0, int(cursor or 0))
    except (TypeError, ValueError):
        start = 0
    page = items[start:start + size]
    return page, (str(start + size) if start + size < len(items) else None)


def _sweep_llm(c, conn, text: bool = False):
    if not text and not c.get("anonymiser.llm_sweep_mcp"):
        return None
    from ..llm import LLM
    return LLM(c, conn)


def _resolve(conn, c, token: str) -> int | None:
    anon = Anonymiser(conn, c)
    pid = anon.person_for_token(token)
    if pid is None:
        return None
    if conn.execute("SELECT excluded FROM persons WHERE id = %s", (pid,)).fetchone()[0]:
        return None
    return pid


def _summary(conn, scope: str, pid: int | None, since: date) -> dict:
    rows = conn.execute(
        """SELECT metric, period_start, value FROM metric_rollups
           WHERE scope = %s AND coalesce(person_id, 0) = coalesce(%s, 0) AND period = 'week' AND period_start >= %s
             AND metric = ANY(%s)""",
        (scope, pid, since, list(SUM_METRICS) + list(WEIGHTED))).fetchall()
    return _combine(rows)


_FORMALITY_NOTES = {  # which formality the style shift reports (#18)
    "words": "formality is the share of formal words among formal and informal ones (a word list).",
    "model": "formality is a classifier model's probability that Self's English messages are formal, over all "
             "time rather than the window, since it agrees with the reviewing model's ratings better than the word list.",
}


def _style_shift(conn, anon, since: date, wanted: set[int] | None) -> dict:
    """How Self writes with each tracked contact over the window, against Self's average with everyone."""
    rows = conn.execute(
        """SELECT r.person_id, r.metric, sum(r.value), p.tracked AND NOT p.excluded
           FROM metric_rollups r JOIN persons p ON p.id = r.person_id
           WHERE r.scope = 'person' AND r.period = 'week' AND r.period_start >= %s
             AND r.metric = ANY(%s) AND p.forgotten_at IS NULL
           GROUP BY r.person_id, r.metric, p.tracked, p.excluded""",
        (since, ["messages.sent", "words.sent", "emoji.sent", "formal.sent", "informal.sent"])).fetchall()
    per: dict[int, dict[str, float]] = {}
    shown: set[int] = set()
    for pid, metric, value, show in rows:
        per.setdefault(pid, {})[metric] = value
        if show:
            shown.add(pid)
    lsm = conn.execute(
        """SELECT person_id, sum(value * coalesce(w.weight, 1)) / sum(coalesce(w.weight, 1)) FROM (
             SELECT r.person_id, r.period_start, r.value,
                    (SELECT s.value FROM metric_rollups s WHERE s.scope = 'person' AND s.period = 'week'
                       AND s.person_id = r.person_id AND s.period_start = r.period_start
                       AND s.metric = 'sessions') AS weight
             FROM metric_rollups r WHERE r.scope = 'person' AND r.period = 'week' AND r.period_start >= %s
               AND r.metric = 'style_matching') w GROUP BY person_id""", (since,)).fetchall()
    lsm_by = {pid: v for pid, v in lsm}
    tot = {m: sum(p.get(m, 0.0) for p in per.values()) for m in ("messages.sent", "words.sent", "emoji.sent",
                                                                    "formal.sent", "informal.sent")}
    if not tot["messages.sent"]:
        return {}
    avg_len = tot["words.sent"] / tot["messages.sent"]
    avg_emoji = 100.0 * tot["emoji.sent"] / max(tot["words.sent"], 1)
    fi = tot["formal.sent"] + tot["informal.sent"]
    avg_formal = tot["formal.sent"] / fi if fi else None
    avg_lsm = sum(lsm_by.values()) / len(lsm_by) if lsm_by else None
    model_formality: dict[int, dict[str, float]] = {}
    if check_status.formality_source(check_status.latest(conn)) == "model":  # #18: all time, not per week
        for pid, metric, value in conn.execute(
                """SELECT person_id, metric, value FROM metric_rollups WHERE scope = 'self_by_person'
                     AND period = 'all' AND metric IN ('formality_model', 'formality_model_diff')""").fetchall():
            model_formality.setdefault(pid, {})[metric] = value
    out = {}
    for pid in sorted(shown):
        p = per[pid]
        msgs = p.get("messages.sent", 0.0)
        if msgs < 5 or (wanted is not None and pid not in wanted):
            continue
        ln = p.get("words.sent", 0.0) / msgs
        em = 100.0 * p.get("emoji.sent", 0.0) / max(p.get("words.sent", 0.0), 1)
        row = {"messages_sent": int(msgs), "msg_length": round(ln, 3), "msg_length_diff": round(ln - avg_len, 3),
               "emoji_rate": round(em, 3), "emoji_rate_diff": round(em - avg_emoji, 3)}
        pfi = p.get("formal.sent", 0.0) + p.get("informal.sent", 0.0)
        if model_formality:
            if "formality_model_diff" in model_formality.get(pid, {}):
                row["formality"] = round(model_formality[pid]["formality_model"], 3)
                row["formality_diff"] = round(model_formality[pid]["formality_model_diff"], 3)
        elif pfi and avg_formal is not None:
            row["formality"] = round(p["formal.sent"] / pfi, 3)
            row["formality_diff"] = round(p["formal.sent"] / pfi - avg_formal, 3)
        if pid in lsm_by and avg_lsm is not None:
            row["style_matching"] = round(lsm_by[pid], 3)
            row["style_matching_diff"] = round(lsm_by[pid] - avg_lsm, 3)
        out[anon.person_token(pid)] = row
    return out


def _evidence_ids(v, out: set[int]) -> None:
    if isinstance(v, dict):
        for k, x in v.items():
            if k == "evidence" and isinstance(x, list):
                out.update(i for i in x if isinstance(i, int))
            else:
                _evidence_ids(x, out)
    elif isinstance(v, list):
        for x in v:
            _evidence_ids(x, out)


def _drop_empty(v):
    if isinstance(v, dict):
        return {k: _drop_empty(x) for k, x in v.items() if x not in ({}, [], None, "")}
    if isinstance(v, list):
        return [_drop_empty(x) for x in v]
    return v


def _numbers_only(v):
    """v without its free text: numbers, true/false and lists of them stay, every string goes (#234)."""
    if isinstance(v, dict):
        return {k: _numbers_only(x) for k, x in v.items() if not isinstance(x, str)}
    if isinstance(v, list):
        return [_numbers_only(x) for x in v if not isinstance(x, str)]
    return v


EVIDENCE_CHARS = 400  # of the summary of each conversation that a rating rests on


def _labels(conn, kind: str, pid: int, read: Read, text: bool = True) -> dict | None:
    """The latest labels of a kind for a person. text=False (the privacy gate is shut, #234): no quotes, summaries
    or other words the model wrote, only scores, confidences, evidence and when. None too when it read a conversation
    in a chat kept out since (#307): its scores were made from all it read, so none of it can be told apart."""
    row = conn.execute(
        """SELECT payload, confidence, route, model, prompt_version, created_at, input_ref, id FROM findings
           WHERE kind = %s AND person_id = %s AND superseded_by IS NULL ORDER BY id DESC LIMIT 1""",
        (kind, pid)).fetchone()
    if not row:
        return None
    payload, conf, route, model, version, created, source, fid = row
    ids: set[int] = set()
    _evidence_ids(payload, ids)
    every = sorted(ids | set((source or {}).get("session_ids") or []))
    about = pid if kind == "label" else None
    if _left_out(conn, every, about):
        return None
    read.findings.add(fid)
    read.labels.append((every, about))
    now = datetime.now(timezone.utc)
    sessions = {}
    for sid, started, summary in conn.execute(
            """SELECT s.id, s.started_at, f.payload->>'summary' FROM sessions s
               LEFT JOIN findings f ON f.session_id = s.id AND f.kind = 'summary' AND f.superseded_by IS NULL
               WHERE s.id = ANY(%s) ORDER BY s.started_at""", (sorted(ids),)).fetchall():
        sessions[str(sid)] = {"days_ago": (now - started).days}
        if text:
            sessions[str(sid)]["summary"] = summary or "not summarised yet"
    return {"ratings": _drop_empty(payload if text else _numbers_only(payload)), "overall_confidence": conf,
            "made_by": route,
            "prompt_version": version, "days_since_made": (now - created).days,
            "evidence_sessions": sessions,
            "note": "Each evidence number is a session; evidence_sessions says when it was and what it was about. "
                    "Ratings describe how this person writes. A confidence (0-1) is the number the model gave itself, "
                    f"not a measured chance of being right. It is held to {llm_jobs.CONF_CAP_BY_EVIDENCE[1]} where one session backs a "
                    f"rating, {llm_jobs.CONF_CAP_BY_EVIDENCE[2]} where two do, {llm_jobs.CONF_CAP_BAD_QUOTE} where its quote wasn't found word "
                    f"for word in their messages, and {llm_jobs.CONF_CAP_MAX} at most; such a quote isn't shown. overall_confidence "
                    "is the average over the ratings."}


# Topics whose conversations include one in a chat kept out since: left out until the topics job has run again (#307).
_TOPIC_LEFT_OUT = eligible.rests_on_left_out(eligible.session_ids("f.payload"), "f.person_id")


# The same for open loops, by every conversation the model read to find them, not only the one a loop is cited from.
_LOOP_LEFT_OUT = eligible.rests_on_left_out(f"(ARRAY[f.session_id] || {eligible.session_ids('f.input_ref')})",
                                            "f.person_id")


def _topics(conn, pid: int, read: Read, n: int = 10, text: bool = True) -> list[dict]:
    """A person's busiest topics; text=False leaves the names out (#234)."""
    rows = conn.execute(
        f"""SELECT payload, id FROM findings f WHERE kind = 'topic' AND person_id = %s AND superseded_by IS NULL
             AND NOT {_TOPIC_LEFT_OUT}
           ORDER BY (payload->>'count')::int DESC LIMIT %s""", (pid, n)).fetchall()
    read.findings.update(fid for _p, fid in rows)
    today = datetime.now(timezone.utc)
    return [{**({"topic": p["name"]} if text else {}), "sessions": p["count"],
             "last_seen_days_ago": (today - datetime.fromisoformat(p["last_seen"])).days} for p, _fid in rows]


_LOOP_STATUS = """CASE WHEN u.id IS NULL THEN f.payload->>'status' WHEN u.state IN ('done', 'elsewhere') THEN 'done'
                       ELSE 'open' END"""


def _loops(conn, pid: int | None, owner: str, status: str, me: int, text: bool = True) -> list[dict]:
    """Open loops; text=False leaves each loop's words out (#234). What the owner decided about one outranks the model
    (#289): kept or snoozed is open, done or handled elsewhere is done, and a dismissed one was never a follow-up."""
    rows = conn.execute(
        f"""SELECT f.person_id, f.payload, s.started_at, f.input_ref->'read', {_LOOP_STATUS}, f.id FROM findings f
           LEFT JOIN follow_ups u ON u.id = f.follow_up_id
           LEFT JOIN sessions s ON s.id = f.session_id
           JOIN persons p ON p.id = f.person_id AND NOT p.excluded
             AND NOT {_LOOP_LEFT_OUT}
           WHERE f.kind = 'open_loop' AND f.superseded_by IS NULL AND u.state IS DISTINCT FROM 'dismissed'
             AND (%s::bigint IS NULL OR f.person_id = %s)
             AND (%s = 'any' OR f.payload->>'owner' = %s)
             AND (%s = 'any' OR {_LOOP_STATUS} = %s)
           ORDER BY s.started_at""",
        (pid, pid, owner, owner, status, status)).fetchall()
    today = datetime.now(timezone.utc)
    return [{"person_id": p, "finding_id": fid, **({"text": pl.get("text")} if text else {}),
             "owed_by": "Self" if pl.get("owner") == "me" else "them",
             "kind": pl.get("kind"), "status": now,
             "age_days": (today - started).days if started else None,
             "conversation_messages": (read or {}).get("original"), "messages_read": (read or {}).get("sent")}
            for p, pl, started, read, now, fid in rows]


def _tokenise_ids(conn, c, items: list[dict], read: Read) -> list[dict]:
    """_loops' items as they go out: the person's token for the ids, which are noted in read."""
    anon = Anonymiser(conn, c)
    for it in items:
        read.findings.add(it.pop("finding_id"))
        pid = it.pop("person_id", None)
        if pid is not None:
            read.people.add(pid)
            it["person"] = anon.person_token(pid)
    return items


@server.tool(description="List people in the chat archive as stable tokens, busiest first: messages in your "
                         "one-to-one chat (both directions, the same count as the People page), messages they sent "
                         "in groups, platforms and days since last contact. tracked_only (default true) limits it to "
                         "people you analyse; false adds everyone, people you only share groups with included. "
                         "limit: at most this many in all (default 100). 20 come a page; pass next_cursor as cursor "
                         "for the next.")
def list_people(tracked_only: bool = True, limit: int = 100, cursor: str = "") -> dict:
    limit = max(1, min(int(limit), 1000))
    with db.tx() as conn:
        c = cfg.Config.load(conn)
        me = db.me_person_id(conn)
        rows = conn.execute(
            """WITH direct AS (
                 SELECT ch.counterpart_person_id AS pid, count(m.id) AS n, max(m.sent_at) AS last
                 FROM chats ch JOIN messages m ON m.chat_id = ch.id
                 WHERE ch.kind = 'direct' AND NOT ch.excluded AND ch.skipped_reason IS NULL AND ch.deleted_at IS NULL
                 GROUP BY 1),
               grp AS (
                 SELECT m.sender_person_id AS pid, count(m.id) AS n, max(m.sent_at) AS last
                 FROM messages m JOIN chats ch ON ch.id = m.chat_id
                 WHERE ch.kind = 'group' AND NOT ch.excluded AND ch.skipped_reason IS NULL AND ch.deleted_at IS NULL
                 GROUP BY 1),
               plats AS (SELECT person_id AS pid, array_agg(DISTINCT platform ORDER BY platform) AS p
                         FROM handles GROUP BY 1)
               SELECT p.id, coalesce(pl.p, '{}'), coalesce(d.n, 0), coalesce(g.n, 0), greatest(d.last, g.last),
                      p.tracked, d.pid IS NOT NULL, count(*) OVER ()
               FROM persons p
               LEFT JOIN direct d ON d.pid = p.id
               LEFT JOIN grp g ON g.pid = p.id
               LEFT JOIN plats pl ON pl.pid = p.id
               WHERE NOT p.excluded AND p.forgotten_at IS NULL AND p.id <> coalesce(%s, 0)
                 AND (p.tracked OR NOT %s) AND (d.pid IS NOT NULL OR g.pid IS NOT NULL)
               ORDER BY coalesce(d.n, 0) DESC, coalesce(g.n, 0) DESC, p.id
               LIMIT %s""", (me, tracked_only, limit)).fetchall()
        now = datetime.now(timezone.utc)
        anon = Anonymiser(conn, c)
        people = [{"person": anon.person_token(pid), "platforms": [x for x in plats if x in PLATFORMS], "messages": n, "group_messages_sent": g,
                   "has_direct_chat": direct, "last_contact_days_ago": (now - last).days if last else None,
                   "tracked": tracked}
                  for pid, plats, n, g, last, tracked, direct, _total in rows]
        total = rows[0][7] if rows else 0
    people, more = _page(people, cursor)
    return _respond("list_people", {"people": people, "total": total, "self": "Self", "next_cursor": more},
                    keep=frozenset({"platforms"}), text=False)


@server.tool(description="Profile of one person (token from list_people) over the last window_days: metric "
                         "summary, labels with evidence and the model's own confidence, top topics and open loops. Quotes, summaries, topic "
                         "names and loop texts come only while the privacy checks let text out; else withheld says why.")
def person_profile(person: str, window_days: int = 180) -> dict:
    with db.tx() as conn:
        c = cfg.Config.load(conn)
        pid = _resolve(conn, c, person)
        me = db.me_person_id(conn)
        if pid is None or pid == me:
            return _respond("person_profile", {"error": "unknown person token"}, text=False)
        since = _since(c, window_days)
        read = Read(people={pid})
        withheld = _withheld(conn, c)
        last = conn.execute(
            f"""SELECT max(m.sent_at) FROM messages m JOIN chats ch ON ch.id = m.chat_id
               WHERE ch.counterpart_person_id = %s AND {eligible.CHAT}""", (pid,)).fetchone()[0]
        payload = {
            "person": person, "window_days": window_days,
            "last_contact_days_ago": (datetime.now(timezone.utc) - last).days if last else None,
            "metrics": _summary(conn, "person", pid, since),
            "metric_notes": "sent = Self, received = this person; reply latency in seconds; sentiment -1 to 1; "
                            "initiation_ratio = share of sessions Self started; word_share = Self's share of words. "
                            "Ratios are worked out from the window's totals; reply latency is the median of weekly "
                            "medians, each week weighted by its replies.",
            "labels": _labels(conn, "label", pid, read, text=not withheld),
            "topics": _topics(conn, pid, read, text=not withheld),
            "open_loops": _tokenise_ids(conn, c, _loops(conn, pid, "any", "open", me, text=not withheld), read),
        }
        if withheld:
            payload["withheld"] = withheld
    return _respond("person_profile", payload, keep=_WITHHELD_KEEP, text=not withheld, read=read, cut={"evidence_sessions": EVIDENCE_CHARS})


@server.tool(description="Profile of Self (the archive owner) over the last window_days: metrics, labels with "
                         "evidence, how Self's style shifts by contact in that window, and open loops Self owes. "
                         "compare_with: optional person tokens. Quotes, summaries and loop texts come only while the "
                         "privacy checks let text out; else withheld says why.")
def self_profile(window_days: int = 180, compare_with: list[str] | None = None) -> dict:
    with db.tx() as conn:
        c = cfg.Config.load(conn)
        me = db.me_person_id(conn)
        anon = Anonymiser(conn, c)
        since = _since(c, window_days)
        withheld = _withheld(conn, c)
        wanted = None
        if compare_with:
            wanted = {p for p in (_resolve(conn, c, t) for t in compare_with) if p}
        shift = _style_shift(conn, anon, since, wanted)
        read = Read(people={anon.person_for_token(t) for t in shift})
        payload = {
            "person": "Self", "window_days": window_days,
            "metrics_all_chats_sent_side": {k: v for k, v in _summary(conn, "all", None, since).items() if "sent" in k or k in ("sessions",)},
            "labels": _labels(conn, "self_profile", me, read, text=not withheld),
            "style_shift_by_contact": shift,
            "style_notes": "Over the same window_days. Each *_diff is Self's value with that contact minus Self's "
                           "average with everyone in the window. Contacts with fewer than 5 messages from Self in "
                           "the window are left out. " + _FORMALITY_NOTES[
                               check_status.formality_source(check_status.latest(conn))],
            "owes": _tokenise_ids(conn, c, _loops(conn, None, "me", "open", me, text=not withheld), read),
        }
        if withheld:
            payload["withheld"] = withheld
    return _respond("self_profile", payload, keep=_WITHHELD_KEEP, text=not withheld, read=read, cut={"evidence_sessions": EVIDENCE_CHARS})


@server.tool(description="Time series from the rollups. metrics: names such as messages.sent, sentiment_mean.received, "
                         "reply_latency_median.sent, initiation_ratio, word_share, style_matching. person: a token, "
                         "Self, or all. period: day, week, month or quarter. Points are given as days ago.")
def get_metrics(metrics: list[str], person: str = "all", window_days: int = 365, period: str = "week") -> dict:
    with db.tx() as conn:
        c = cfg.Config.load(conn)
        me = db.me_person_id(conn)
        if person == "all":
            scope, pid = "all", None
        elif person == "Self":
            scope, pid = "self", me
        else:
            pid = _resolve(conn, c, person)
            scope = "person"
            if pid is None:
                return _respond("get_metrics", {"error": "unknown person token"}, text=False)
        if period not in ("day", "week", "month", "quarter"):
            period = "week"
        since = _since(c, window_days)
        # "messages" means both directions: messages.sent and messages.received
        wanted = [x for m in list(metrics)[:20] for x in ((m,) if "." in m else (m, f"{m}.sent", f"{m}.received"))]
        rows = conn.execute(
            """SELECT metric, period_start, value FROM metric_rollups
               WHERE scope = %s AND coalesce(person_id,0) = coalesce(%s,0) AND period = %s AND period_start >= %s
                 AND metric = ANY(%s) ORDER BY period_start""",
            (scope, pid, period, since, wanted)).fetchall()
        today = _today(c)
        series: dict[str, list] = {}
        for metric, start, value in rows:
            series.setdefault(metric, []).append({"days_ago": (today - start).days, "value": round(value, 4)})
    return _respond("get_metrics", {"person": person, "period": period, "series": series},
                    keep=frozenset({"period"}), text=False)


@server.tool(description="Open loops (promises, questions, plans) with who owes them, oldest first. person: token or "
                         "all. owner: me (Self owes), them, or any. status: open, done, dropped or any. 20 come a "
                         "page; pass next_cursor as cursor for the next. They are what a model found in the conversations it "
                         "last read; follow-ups that Self wrote, or keeps from before those, aren't among them. "
                         "messages_read below conversation_messages means the middle of that conversation wasn't read, so a later change may be missing. Each loop's "
                         "words come only while the privacy checks let text out; else withheld says why.")
def open_loops(person: str = "all", owner: str = "any", status: str = "open", cursor: str = "") -> dict:
    with db.tx() as conn:
        c = cfg.Config.load(conn)
        me = db.me_person_id(conn)
        pid = None
        if person != "all":
            pid = _resolve(conn, c, person)
            if pid is None:
                return _respond("open_loops", {"error": "unknown person token"}, text=False)
        owner = owner if owner in ("me", "them", "any") else "any"
        status = status if status in ("open", "done", "dropped", "any") else "open"
        withheld = _withheld(conn, c)
        found = _loops(conn, pid, owner, status, me, text=not withheld)
        page, more = _page(found, cursor)
        read = Read()
        loops = _tokenise_ids(conn, c, page, read)
    payload = {"loops": loops, "total": len(found), "next_cursor": more}
    if withheld:
        payload["withheld"] = withheld
    return _respond("open_loops", payload, keep=_WITHHELD_KEEP, text=not withheld, read=read)


IMPORT_SOURCES = {"api": "Telegram pull", "desktop_json": "Telegram Desktop export", "backup": "backup"}


def _hours_ago(when: datetime | None, now: datetime) -> float | None:
    return round((now - when).total_seconds() / 3600, 1) if when else None


def _import_row(row, now: datetime) -> dict | None:
    if row is None:
        return None
    platform, source, status, when, new, updated, skipped = row
    return {**({"platform": platform} if platform in PLATFORMS else {}), "how": IMPORT_SOURCES.get(source, source), "status": status,
            "hours_ago": _hours_ago(when, now), "messages_new": new, "messages_updated": updated,
            "chats_skipped": skipped}


@server.tool(description="Where imports and analysis stand, as counts and no message text: whether an import is "
                         "running, the last import and the last Telegram pull (hours ago, status, messages new and "
                         "updated), the Telegram login and nightly pull, and analysis jobs running, waiting and "
                         "failed in the last day, by type.")
def import_status() -> dict:
    from .. import telegram_account as tg
    with db.tx() as conn:
        c = cfg.Config.load(conn)
        now = datetime.now(timezone.utc)
        cols = "platform, source, status, coalesce(finished_at, started_at), messages_new, messages_updated, chats_skipped"
        running = conn.execute(f"SELECT {cols} FROM imports WHERE status = 'running' ORDER BY id DESC LIMIT 1").fetchone()
        last = conn.execute(f"SELECT {cols} FROM imports WHERE status <> 'running' ORDER BY id DESC LIMIT 1").fetchone()
        pull = conn.execute(f"""SELECT {cols} FROM imports WHERE source = 'api' AND status <> 'running'
                                ORDER BY id DESC LIMIT 1""").fetchone()
        waiting: dict[str, dict[str, int]] = {}
        for typ, status, n in conn.execute(
                """SELECT type, status, count(*) FROM jobs
                   WHERE status IN ('running', 'pending', 'awaiting_approval', 'waiting_budget', 'waiting_gate')
                   GROUP BY 1, 2 ORDER BY 1, 2""").fetchall():
            waiting.setdefault(status, {})[typ] = n
        failed = dict(conn.execute(
            """SELECT type, count(*) FROM jobs WHERE status = 'failed' AND finished_at > now() - interval '1 day'
               GROUP BY 1 ORDER BY 1""").fetchall())
        account = tg.DbStore(conn).load()
        signed_out = cfg.get_state(conn, "telegram_signed_out") is not None
    payload = {
        "importing_now": _import_row(running, now),
        "last_import": _import_row(last, now),
        "last_telegram_pull": _import_row(pull, now),
        "telegram": {"logged_in": bool(account.get("session_enc")), "signed_out_by_telegram": signed_out,
                     "nightly_pull": bool(c.get("import.platforms.telegram.api_pull"))},
        "jobs": {"running": waiting.get("running", {}), "waiting": waiting.get("pending", {}),
                 "waiting_for_approval": waiting.get("awaiting_approval", {}),
                 "waiting_for_budget": waiting.get("waiting_budget", {}),
                 "waiting_for_privacy_checks": waiting.get("waiting_gate", {}), "failed_last_day": failed},
        "notes": "Times are hours ago. Job types are tealeaves' own names for its analysis steps. A failed job's "
                 "error isn't given: it can hold text from the chats.",
    }
    return _respond("import_status", payload, keep=frozenset({"notes", "how", "platform", "status"}), text=False)


# ---- free text with stand-ins (#1): summaries, topics, life events, search ----

SUMMARY_CHARS = app_index.CHARS   # one summary or life event, cut to this many characters once it has its stand-ins
SEARCH_TRIES = 3
SEARCH_MATCHES = 40    # the closest summaries a search returns, in pages of PAGE
QUERY_CHARS = 300
STAND_INS = ("Summaries have stand-ins for the names that tealeaves finds. Ask about a person by their stand-in: a name that is typed "
             "finds nothing by itself.")
NAMED = "Ask about a person by their stand-in: names says whom each stands for."
NO_QUERY = "Give query: what to look for, in plain words."
QUERY_SENT = "(as you sent it)"
PREPARING = "Your conversations are still being prepared for connected apps, so search can't find them yet. Try again later."
BUSY = "Search is busy with something else. Ask again in a minute."
NOT_INDEXED = "Indexing conversations is off in tealeaves, so connected apps can't search them."


def _checks(st: dict) -> str:
    return ("every privacy check before free text leaves passes" if st["level"] == level.CAREFUL else
            "each privacy check that is switched on works")


def _gate(conn, c, most: int = level.AS_WRITTEN, without: frozenset[str] = frozenset()) -> int:
    """The free-text tools answer only while no check stops free text on the level that connected apps have (#3, #595), which
    is returned. most, without: level.status."""
    from .. import models
    st = level.status(conn, c, "apps", most, without)
    if not st["open"]:
        raise Refused(f"This tool answers only once {_checks(st)}, and now "
                      + "; ".join(gate.reasons(st, models.has_reader(conn, c))) + ". The Requests page in tealeaves shows the checks.")
    return st["level"]


_WITHHELD_KEEP = frozenset({"withheld"})  # the note is the app's own words: no stand-ins needed


def _withheld(conn, c) -> str | None:
    """None while the privacy checks let free text out on the level of connected apps; else what the structured tools leave out of
    their answers, and why (#234). They still answer with scores, counts and dates, which carry no words."""
    from .. import models
    st = level.status(conn, c, "apps")
    if st["open"]:
        return None
    return (f"Quotes, summaries, topic names and the words of open loops are left out until {_checks(st)}, and now " + "; ".join(gate.reasons(st, models.has_reader(conn, c))) + ". The Requests page in "
            "tealeaves shows the checks.")


def _when(c, at: datetime | None, now: datetime) -> dict:
    """When something was, as days ago or as a date, as anonymiser.dates says for everything that leaves."""
    if at is None:
        return {}
    if (c.get("anonymiser.dates") or "relative") == "relative":
        return {"days_ago": (now - at).days}
    return {"date": at.astimezone(cfg.tz(c)).date().isoformat()}


def _who(conn, c, person: str) -> tuple[int | None, dict | None]:
    """A person token -> (id, None); "all" -> (None, None); unknown, excluded or Self -> (None, an error answer)."""
    if person in ("", "all"):
        return None, None
    pid = _resolve(conn, c, person)
    if pid is None or pid == db.me_person_id(conn):
        return None, {"error": "unknown person token"}
    return pid, None


# The sessions whose summaries may go out (app_index.py), of one person or all
_SUMMARY_FROM = app_index.READABLE + " AND (%s::bigint IS NULL OR f.person_id = %s)"


def _summary_item(c, anon, row, now: datetime) -> dict:
    sid, started, count, pid, text, read = row[:6]
    return {"session": sid, **_when(c, started, now), "messages": count, "messages_read": read["sent"],
            "person": anon.person_token(pid), "summary": text or ""}


@server.tool(description="Conversation summaries, newest first: one per conversation (a session of "
                         "messages) in the last window_days (default 30). person: a token from list_people, or all for "
                         "every tracked person. messages_read below messages means the summary was written from the "
                         "start and end of a long conversation, or before its newest messages came in. 20 come a page; pass next_cursor as cursor for the next. "
                         "Answers only while tealeaves' privacy checks let text out.")
def summaries(person: str = "all", window_days: int = 30, cursor: str = "") -> dict:
    with db.tx() as conn:
        c = cfg.Config.load(conn)
        _gate(conn, c)
        pid, error = _who(conn, c, person)
        if error:
            return _respond("summaries", error, text=False)
        now = datetime.now(timezone.utc)
        rows = conn.execute(
            f"""SELECT s.id, s.started_at, s.message_count, f.person_id, f.payload->>'summary', {SUMMARY_READ}, f.id
                  {_SUMMARY_FROM}
                  AND s.started_at >= %s ORDER BY s.started_at DESC, s.id DESC LIMIT 2000""",
            (pid, pid, now - timedelta(days=max(1, min(int(window_days), MAX_WINDOW_DAYS))))).fetchall()
        page, more = _page(rows, cursor)
        anon = Anonymiser(conn, c)
        items = [_summary_item(c, anon, r, now) for r in page]
    return _respond("summaries", {"summaries": items, "total": len(rows), "next_cursor": more,
                                  "window_days": window_days}, cut={"summary": SUMMARY_CHARS},
                    read=Read(people={r[3] for r in page}, findings={r[-1] for r in page}))


@server.tool(description="Topics a model found in conversations: each with its person, how "
                         "many conversations it came up in and when it last did, most frequent first. person: a token "
                         "or all. 20 come a page; pass next_cursor as cursor for the next. Answers only while "
                         "tealeaves' privacy checks let text out.")
def topics(person: str = "all", cursor: str = "") -> dict:
    with db.tx() as conn:
        c = cfg.Config.load(conn)
        _gate(conn, c)
        pid, error = _who(conn, c, person)
        if error:
            return _respond("topics", error, text=False)
        now = datetime.now(timezone.utc)
        rows = conn.execute(
            f"""SELECT f.person_id, f.payload->>'name', (f.payload->>'count')::int, f.payload->>'last_seen', f.id
               FROM findings f JOIN persons p ON p.id = f.person_id
               WHERE f.kind = 'topic' AND f.superseded_by IS NULL AND NOT p.excluded AND p.forgotten_at IS NULL
                 AND p.tracked AND (%s::bigint IS NULL OR f.person_id = %s) AND NOT {_TOPIC_LEFT_OUT}
               ORDER BY (f.payload->>'count')::int DESC, f.id LIMIT 2000""", (pid, pid)).fetchall()
        page, more = _page(rows, cursor)
        anon = Anonymiser(conn, c)
        items = [{"person": anon.person_token(p), "topic": name, "conversations": n,
                  **{f"last_{k}": v for k, v in _when(c, datetime.fromisoformat(last) if last else None, now).items()}}
                 for p, name, n, last, _fid in page]
    return _respond("topics", {"topics": items, "total": len(rows), "next_cursor": more},
                    read=Read(people={r[0] for r in page}, findings={r[-1] for r in page}))


@server.tool(description="Life events written in tealeaves, newest first: when, what, and the person "
                         "it is about if any. person: a token or all. 20 come a page; pass next_cursor as cursor for "
                         "the next. Answers only while tealeaves' privacy checks let text out.")
def life_events(person: str = "all", cursor: str = "") -> dict:
    with db.tx() as conn:
        c = cfg.Config.load(conn)
        _gate(conn, c)
        pid, error = _who(conn, c, person)
        if error:
            return _respond("life_events", error, text=False)
        now = datetime.now(timezone.utc)
        rows = conn.execute(
            """SELECT a.at, a.text, a.person_id, a.id FROM annotations a LEFT JOIN persons p ON p.id = a.person_id
               WHERE a.kind = 'life_event' AND (a.person_id IS NULL OR (NOT p.excluded AND p.forgotten_at IS NULL))
                 AND (%s::bigint IS NULL OR a.person_id = %s)
               ORDER BY a.at DESC, a.id DESC LIMIT 2000""", (pid, pid)).fetchall()
        page, more = _page(rows, cursor)
        anon = Anonymiser(conn, c)
        items = [{**_when(c, at, now), "event": text,
                  "person": anon.person_token(p) if p else None} for at, text, p, _id in page]
    return _respond("life_events", {"events": items, "total": len(rows), "next_cursor": more}, cut={"event": SUMMARY_CHARS},
                    read=Read(people={r[2] for r in page if r[2]}, events={r[-1] for r in page}))


@server.tool(description="Search the conversation summaries by meaning (the local embedding model, not word match), "
                         "closest first. query: what to look for, in plain words (up to 300 "
                         "characters). person: a token from list_people, or all. Up to 40 matches, 20 a page; pass next_cursor as "
                         "cursor for the next. Answers only while tealeaves' privacy checks let text out.")
def search(query: str, person: str = "all", cursor: str = "") -> dict:
    # It is compared as it was typed, with text that has stand-ins (app_index.py)
    query = _typed(query)
    if not query:
        raise Refused(NO_QUERY)
    with db.tx() as conn:
        c = cfg.Config.load(conn)
        _gate(conn, c)
        pid, error = _who(conn, c, person)
        if error:
            return _respond("search", error, text=False)
        from ..llm import LLM, NotOnYourNetwork, PlaceUnknown
        llm = LLM(c, conn)
        try:
            try:
                app_index.fresh(conn, c)
            except (app_index.Waiting, level.Changed):
                raise Refused(BUSY) from None
            except ForgottenUnknown as e:
                raise Refused(str(e)) from None
            try:
                # only to an embedding model on this network (#408)
                model, (vector,) = embedding.vectors(conn, llm, [query])
            except (NotOnYourNetwork, PlaceUnknown) as e:
                raise Refused(f"Search can't run: {e}.") from None
            except Exception as e:
                raise Refused(f"The search model isn't answering, so search can't run now ({type(e).__name__}).") from None
            notes = _not_found_yet(conn, c, llm.embed_alias)  # once: what the last check finds below changes nothing in it
            for _try in range(SEARCH_TRIES):
                try:
                    return _matches(conn, c, vector, llm.embed_alias, model, pid, cursor, notes)
                except app_index.NotWhole as e:  # a check took out more than the search knew: it is made again from what is left
                    try:
                        app_index.take(conn, c, llm, e.now)
                    except (app_index.Waiting, level.Changed):
                        raise Refused(BUSY) from None
                    except Exception as why:
                        raise Refused(f"The search model isn't answering, so search can't run now ({type(why).__name__}).") from None
            raise Refused("The privacy checks changed this answer while it was being made. Ask again.")
        finally:
            llm.http.close()


def _typed(query: str) -> str:
    return " ".join("".join(" " if unicodedata.category(ch) in ("Cc", "Cs") else ch for ch in query or "").split())[:QUERY_CHARS]


def _not_found_yet(conn, c, alias: str) -> str:
    """What the notes say about conversations that no search finds yet, or Refused while there is nothing to search."""
    indexing = c.get("analysis.embeddings", True)
    if not app_index.missing(conn, alias):
        return ""
    if not conn.execute("SELECT EXISTS (SELECT 1 FROM app_summaries WHERE vector IS NOT NULL)").fetchone()[0]:
        raise Refused(PREPARING if indexing else NOT_INDEXED)
    return (" Some conversations are still being prepared for connected apps and can't be found yet." if indexing else
            " Indexing conversations is off in tealeaves, so some can't be found.")


def _matches(conn, c, vector: list[float], alias: str, model: int, pid: int | None, cursor: str, notes: str) -> dict:
    """The answer of search(): the order, closeness and total come from the words that the answer shows, and nothing else."""
    near = app_index.closest(conn, vector, alias, model, pid, SEARCH_MATCHES)
    page, more = _page(near, cursor)
    now = datetime.now(timezone.utc)
    rows = {r[0]: r for r in conn.execute(
        f"""SELECT s.id, s.started_at, s.message_count, f.person_id, NULL, {SUMMARY_READ} FROM findings f
            JOIN sessions s ON s.id = f.session_id WHERE f.id = ANY(%s)""", ([n[1] for n in page],)).fetchall()}
    page = [n for n in page if n[0] in rows]
    anon = Anonymiser(conn, c)
    items = [{**_summary_item(c, anon, rows[sid], now), "summary": words, "closeness": round(1 - distance, 3)} for sid, _f, words, distance in page]
    conn.commit()

    def whole(answer: dict) -> None:
        if now := {m["session"]: m["summary"] for m, (_s, _f, words, _d) in zip(answer["matches"], page) if m["summary"] != words}:
            raise app_index.NotWhole(now)
    return _respond("search", {"query": QUERY_SENT, "matches": items, "total": len(near), "next_cursor": more,
                               "notes": (NAMED if level.of(c, "apps") >= level.AS_WRITTEN else STAND_INS) + " closeness is 1 minus the cosine distance between the query's embedding and "
                                        "that of the summary as it is here: higher is closer." + notes},
                    keep=frozenset({"notes", "query"}), whole=whole, cut={"summary": SUMMARY_CHARS},
                    read=Read(people={rows[n[0]][3] for n in page}, findings={n[1] for n in page}))


# ---- searching the messages themselves (#295), for a token that you let do it ----

MESSAGES_PAGE = 5
NO_WORD = "Give query: at least one word or number to look for."
NOT_HOME = ("This token may search messages for a model on your own network, and this call came from another address. Have the app use the "
            "address that tealeaves has at home, or say on the Apps page that its model runs outside.")
MESSAGES_PREPARING = "Messages are being prepared for connected apps, so they can't be searched now. Ask again in a few minutes."
TOO_LONG = "This search takes too long. Ask for fewer or rarer words."
WAITS = "This answer waits for approval on the Requests page in tealeaves. Ask the same again once it is approved."
CHANGED = "Something in this answer was changed in tealeaves while it was being made. Ask again."
_NO_MEASUREMENT = frozenset({"recall"})


@server.tool(name=tokens.MESSAGES_TOOL,
             description="Search the messages themselves by their words (not by meaning): other forms and small misspellings are found, and "
                         "words in quotation marks only as they stand. query: up to 300 characters. person: a token from list_people, or all. "
                         "Gives the 20 conversations that fit best, 5 a page, each with up to three messages and who wrote them; pass "
                         "next_cursor as cursor for the next. searched says how many conversations were looked at and since when. An answer "
                         "can wait for approval in tealeaves first.")
def search_messages(query: str, person: str = "all", cursor: str = "") -> dict:
    """Every step before the query is read is the same for any query, and from then on only app_messages.py is read: what an answer
    says, and how long it takes, depends on no text that an app may not read."""
    caller = tokens.CURRENT.get()
    where = caller.message_search if caller and caller.id is not None else tokens.OFF
    if where not in (tokens.OWN, tokens.OUTSIDE):
        raise Refused(tokens.NOT_IN_SCOPE)
    if where == tokens.OWN and not _FROM_HOME.get():
        raise Refused(NOT_HOME)
    without = _NO_MEASUREMENT if where == tokens.OWN else frozenset()
    with db.tx() as conn:
        c = cfg.Config.load(conn)
        _gate(conn, c, without=without)
        pid, error = _who(conn, c, person)
        if error:
            raise Refused(f"{error['error']}: ask with a token from list_people, or all.")
        try:
            for _try in range(SEARCH_TRIES):
                with words_search.turn():
                    found = app_messages.find(conn, c, _typed(query), pid)
                    how_far = app_messages.progress(conn)
                conn.commit()
                try:
                    return _found_messages(conn, c, caller, found, how_far, cursor, without)
                except app_messages.NotWhole as e:  # a check took out more than the search knew: it is made again from what is left
                    app_messages.take(conn, c, found.digest, e.now)
        except app_messages.Preparing:
            raise Refused(MESSAGES_PREPARING) from None
        except words_search.NothingTyped:
            raise Refused(NO_WORD) from None
        except words_search.TooLong:
            raise Refused(TOO_LONG) from None
        except (words_search.Busy, app_index.Waiting, level.Changed):
            raise Refused(BUSY) from None
        except ForgottenUnknown as e:
            raise Refused(str(e)) from None
    raise Refused("The privacy checks changed this answer while it was being made. Ask again.")


def _found_messages(conn, c, caller, found: app_messages.Found, how_far: app_messages.Progress, cursor: str, without: frozenset[str]) -> dict:
    page, more = _page(found.conversations, cursor, MESSAGES_PAGE)
    now, anon = datetime.now(timezone.utc), Anonymiser(conn, c)
    senders = {int(m.who) for x in page for m in x.messages if m.who and not m.me}
    people = senders | {x.person_id for x in page if x.person_id is not None}
    called = anon._person_tokens(sorted(people)) if people else {}
    conn.commit()
    places = {(x.id, m.id): app_messages.place(m) for x in page for m in x.messages}
    texts = {(x.id, m.id): app_messages.whole_text(m) for x in page for m in x.messages}
    items = [{"session": x.id, **_when(c, x.started_at, now), "person": called.get(x.person_id), "group": x.group,
              "messages": [{"from": "Self" if m.me else called[int(m.who)] if m.who else "unknown", "text": texts[x.id, m.id]} for m in x.messages]}
             for x in page]
    keys = [(x.id, [m.id for m in x.messages]) for x in page]

    def whole(answer: dict) -> dict:
        read = {(sid, mid): m["text"] for (sid, ids), x in zip(keys, answer["conversations"]) for mid, m in zip(ids, x["messages"])}
        if now := {k: t for k, t in read.items() if t != texts[k]}:
            raise app_messages.NotWhole(now)
        return {**answer, "conversations": [
            {**x, "messages": [{**m, "text": app_messages.excerpt(m["text"], places[sid, mid])} for mid, m in zip(ids, x["messages"])]}
            for (sid, ids), x in zip(keys, answer["conversations"])]}

    def last_look(conn, clean) -> None:
        now = cfg.Config.load(conn)
        if app_messages.choice_now(conn, caller.id) != caller.message_search:  # before the texts, as who turns it off takes them in this order
            raise Refused(CHANGED)
        if page:  # an answer without a message has nothing to approve
            _approved(conn, now, caller, clean, people, sorted(x.id for x in page))
        if not app_messages.still(conn, now, found, texts):
            raise Refused(CHANGED)

    return _respond(f"{tokens.MESSAGES_TOOL}_{caller.message_search}", {
        "conversations": items, "total": len(found.conversations), "next_cursor": more,
        "searched": {"conversations": how_far.done, "of": how_far.of, "since": _when(c, how_far.back_to, now) or None},
        "notes": (NAMED if found.as_written else MESSAGES_STAND_INS) + ("" if how_far.done >= how_far.of else " Older conversations are still being prepared.")},
        keep=frozenset({"notes"}), read=Read(people=people), whole=whole, last_look=last_look, without=without)


MESSAGES_STAND_INS = ("Messages have stand-ins for the names that tealeaves finds. Ask about a person by their stand-in: a name that is typed "
                      "finds nothing by itself.")


def _approved(conn, c, caller, clean, people: set[int], sessions: list[int]) -> None:
    """Refused unless this answer may go without asking you, or was approved: you see it on the Requests page just as it would go."""
    anon = Anonymiser(conn, c)
    named = {pid for t in set(re.findall(r"\bPerson_\d{3,}\b", clean.json())) if (pid := anon.person_for_token(t)) is not None}
    # An approval holds for the same messages on another day too
    same = json.dumps([[{k: v for k, v in x.items() if k not in ("days_ago", "date")} for x in clean.payload["conversations"]],
                       clean.payload.get("names"), type(clean).__name__], ensure_ascii=False, sort_keys=True, default=str)
    held = outbound.hold_for_mcp(conn, c, outbound.MESSAGES[clean.purpose], clean, person_ids=sorted(people | named), session_ids=sessions,
                                 same=hashlib.sha256(same.encode()).hexdigest(), most=outbound.MOST_WAITING)
    if held == "go":
        return
    conn.commit()
    raise Refused({"held": WAITS, "rejected": "This answer was declined in tealeaves.",
                   "full": f"{outbound.MOST_WAITING} answers wait for approval on the Requests page in tealeaves already. Ask again after that."}.get(held, CHANGED))


def _check_llm(c, conn):
    """The local model for the extra check of conversation text, which every task gets (gate.EVERY_CHECK)."""
    from ..llm import LLM
    return LLM(c, conn)


@server.tool(description="The reviewing model's open checks in tealeaves, as stand-ins and counts: each batch, its "
                         "kind and how many tasks it has left. kind keeps to one kind. Take tasks with check_next and "
                         "answer each with check_submit.")
def check_list(kind: str = "") -> dict:
    with db.tx() as conn:
        try:
            batches = check_jobs.listing(conn, cfg.Config.load(conn), check_jobs.kind_for(kind))
        except check_jobs.TaskError as e:
            raise Refused(str(e)) from None
    return _respond("check_list", {"batches": batches}, text=False, stand_ins=True)


@server.tool(description="Up to limit (1 to 5) tasks from the reviewing model's open checks; kind or batch (from check_list) "
                         "keeps to one. Each task has instructions, answer_schema and its material with stand-ins: a "
                         "conversation, and for a pair also summary_1 and summary_2. Answer each with check_submit. "
                         "notes say when a kind waits for approval in tealeaves.")
def check_next(kind: str = "", batch: int | None = None, limit: int = 3) -> dict:
    with db.tx() as conn:
        c = cfg.Config.load(conn)
        try:
            want = check_jobs.kind_for(kind)
        except check_jobs.TaskError as e:
            raise Refused(str(e)) from None
        llm = _check_llm(c, conn)
        made: list = []
        try:
            out = check_jobs.next_tasks(llm_jobs.Ctx(conn, c, llm, job_id=None), batch, limit, want, made)
        except llm_jobs.NoOwner:
            out = {"tasks": [], "notes": ["Nothing to do yet."]}
        finally:
            llm.http.close()
    # Each task got every check on its own (check_jobs.next_tasks), and the notes are the app's words.
    return _respond("check_next", out, keep=check_jobs.FIXED_FIELDS, text=False, read=Read(tasks=out["tasks"], made=made),
                    transcripts=check_jobs.TRANSCRIPTS, stand_ins=True)


@server.tool(description="Save the answer to one task from check_next. task: its task value. answer: JSON that "
                         "matches its answer_schema. model: the model you are, as its name and version. Returns how many "
                         "tasks its batch has left; an answer that can't be saved comes back as an error saying why.")
def check_submit(task: str, answer: dict, model: str = "") -> dict:
    caller = tokens.CURRENT.get()
    with db.tx() as conn:
        try:
            out = check_jobs.submit(conn, cfg.Config.load(conn), task, answer, model,
                                    caller.id if caller else None)
        except check_jobs.TaskError as e:
            refused = str(e)
        else:
            refused = None
    if refused is not None:
        raise Refused(refused)
    # It is saved by now, so this answer has no words that a check could refuse: "saved" is the task's own id.
    return _respond("check_submit", out, keep=frozenset({"saved"}), text=False, stand_ins=True)


FAILED_TOKENS = 20         # wrong or missing tokens from one address in FAILED_WINDOW, then that address waits (#211)
FAILED_WINDOW = 15 * 60    # seconds, as for password tries
TURNED_OFF = "turned off"  # a token that worked once and no longer does


class TokenAuth:
    """ASGI middleware: a bearer token made on the Apps page, or the server token from secrets.
    Each token has its own rate limit, and each address its own limit on refused tokens, so nobody can try tokens
    without end. Behind a reverse proxy, set MCP_TRUSTED_PROXIES to the addresses it connects from, so the address
    is the client's (from X-Forwarded-For) and one client's wrong tokens don't lock out the rest. The caller is
    known to the tools for the length of the request."""

    def __init__(self, app, server_token: Callable[[], str | None], per_minute: int, trusted: list[guard.Network] | None = None):
        self.app = app
        self.server_token = server_token
        self.per_minute = per_minute
        self.trusted = trusted or []
        self.calls: dict[object, deque[float]] = {}
        self.failed: dict[str, deque[float]] = {}

    def _refused_recently(self, address: str, now: float) -> deque[float]:
        if len(self.failed) > 4096:  # forget addresses whose refusals are all old, so the map can't grow forever
            self.failed = {a: d for a, d in self.failed.items() if d and now - d[-1] <= FAILED_WINDOW}
        recent = self.failed.setdefault(address, deque())
        while recent and now - recent[0] > FAILED_WINDOW:
            recent.popleft()
        return recent

    def _who(self, value: str) -> tokens.Caller | str | None:
        """The token's caller, None for one nobody has, or TURNED_OFF for one that worked once (#462)."""
        if tokens.server_token_matches(value, self.server_token()):  # read at each call: the file can change (#374)
            with db.tx() as conn:
                if not cfg.Config.load(conn).get("mcp.server_token", True):  # turned off on the Apps page (#372)
                    return TURNED_OFF
            return tokens.Caller(None, tokens.SERVER_TOKEN, tokens.SERVER_TOOLS)  # newer and check tools: page tokens only
        if not value.startswith(tokens.PREFIX):
            return None
        with db.tx() as conn:
            return tokens.lookup(conn, value) or (TURNED_OFF if tokens.stopped(conn, value) else None)

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope.get("path") == "/healthz":
            return await self.app(scope, receive, send)
        now = time.time()
        address = guard.client_address(scope, self.trusted)
        refused = self._refused_recently(address, now)
        if len(refused) >= FAILED_TOKENS:
            return await JSONResponse({"error": "too many refused tokens; try again later"},
                                      status_code=429)(scope, receive, send)
        auth = dict(scope.get("headers") or []).get(b"authorization", b"").decode("latin-1")
        value = auth[7:].strip() if auth[:7].lower() == "bearer " else ""
        caller = await anyio.to_thread.run_sync(self._who, value) if value else None
        if caller == TURNED_OFF:  # not a guess: an app that still has it mustn't lock out the others at its address
            return await JSONResponse({"error": "unauthorised"}, status_code=401)(scope, receive, send)
        if caller is None:
            refused.append(now)
            if len(refused) == FAILED_TOKENS:
                log.warning("refused %s tokens from %s in %s minutes: it waits", FAILED_TOKENS, address,
                            FAILED_WINDOW // 60)
            return await JSONResponse({"error": "unauthorised"}, status_code=401)(scope, receive, send)
        recent = self.calls.setdefault(caller.id, deque())
        while recent and now - recent[0] > 60:
            recent.popleft()
        if len(recent) >= self.per_minute:
            return await JSONResponse({"error": "rate limited"}, status_code=429)(scope, receive, send)
        recent.append(now)
        mark, home = tokens.CURRENT.set(caller), _FROM_HOME.set(guard.from_home(scope, gate._at_home))
        try:
            await self.app(scope, receive, send)
        finally:
            tokens.CURRENT.reset(mark)
            _FROM_HOME.reset(home)


HEARTBEAT_SECONDS = 300  # every 5 minutes: each beat is a database write, so not every 30 seconds (#104)


def beat() -> None:
    """Note that the MCP server is up, so the Apps page can tell when it isn't, and drop the records of
    calls older than mcp.calls_keep_days (#252)."""
    with db.tx() as conn:
        cfg.set_state(conn, "mcp_heartbeat", datetime.now(timezone.utc).isoformat())
        prune_calls(conn, cfg.Config.load(conn))


def prune_calls(conn, c) -> int:
    """Delete the records of calls older than mcp.calls_keep_days; 0 or less keeps them all."""
    try:
        days = int(c.get("mcp.calls_keep_days") or 0)
    except (TypeError, ValueError):
        return 0
    if days <= 0:
        return 0
    return conn.execute("DELETE FROM mcp_calls WHERE at < now() - make_interval(days => %s)", (days,)).rowcount


async def _heartbeat() -> None:
    while True:
        try:
            await anyio.to_thread.run_sync(beat)
        except Exception:
            log.exception("could not note the MCP server's heartbeat")
        await anyio.sleep(HEARTBEAT_SECONDS)


def _try_presidio() -> None:
    with db.tx() as conn:
        gate.try_presidio(conn, cfg.Config.load(conn))


def _load_presidio() -> None:
    with db.tx() as conn:
        c = cfg.Config.load(conn)
    if c.get("anonymiser.presidio", True):
        from ..privacy import anonymiser, gate
        works = anonymiser.presidio_works()
        with db.tx() as conn:
            gate.note_presidio(conn, c, None if works else anonymiser.NOT_STARTED)


async def _warm_presidio() -> None:
    """Load the anonymiser's models once at start, so the first calls don't wait for them."""
    try:
        await anyio.to_thread.run_sync(_load_presidio)
    except Exception:
        log.exception("could not load the anonymiser's models at start; the first call loads them")


async def _retry_presidio() -> None:
    while True:
        await anyio.sleep(60)
        try:
            await anyio.to_thread.run_sync(_try_presidio)
        except Exception:
            log.exception("could not try the name finder (Presidio) again")


def build_app():
    from mcp.server.transport_security import TransportSecuritySettings


    gate.PROCESS = "mcp"
    c = cfg.Config.load()
    allowed = [h.strip() for h in os.environ.get("MCP_ALLOWED_HOSTS", "").split(",") if h.strip()]
    # Port 80 is http's own, so clients leave it out of the Host header (#586)
    allowed += [m[1] for h in allowed if (m := re.fullmatch(r"([^:\[\]]+|\[[^\[\]]+\]):80", h))]
    security = TransportSecuritySettings(enable_dns_rebinding_protection=bool(allowed),
                                         allowed_hosts=allowed, allowed_origins=[])
    mcp_app = server.streamable_http_app(streamable_http_path="/mcp", stateless_http=True, json_response=True,
                                         transport_security=security, host="0.0.0.0")

    @contextlib.asynccontextmanager
    async def lifespan(app):
        async with mcp_app.router.lifespan_context(mcp_app), anyio.create_task_group() as tg:
            tg.start_soon(_heartbeat)
            tg.start_soon(_warm_presidio)
            tg.start_soon(_retry_presidio)
            yield
            tg.cancel_scope.cancel()

    async def healthz(request):
        return JSONResponse({"ok": True})

    app = Starlette(routes=[Route("/healthz", healthz), Mount("/", app=mcp_app)], lifespan=lifespan)
    app.add_middleware(TokenAuth, server_token=lambda: cfg.read_secret("mcp_token", required=False),
                       per_minute=int(c.get("mcp.rate_limit_per_minute") or 60),
                       trusted=guard.parse_networks(os.environ.get("MCP_TRUSTED_PROXIES")))
    return app


def main() -> None:
    import uvicorn

    db.wait_for_db()
    db.migrate()
    with db.tx() as conn:
        if not cfg.Config.load(conn).get("mcp.enabled", True):
            log.info("The MCP server is off, so it is not started. To turn it on, set %s in .env.", cfg.env_line("mcp.enabled", True))
            return
    logging.getLogger("uvicorn.access").addFilter(_known_paths)  # uvicorn leaves it on the logger
    uvicorn.run(build_app(), host="0.0.0.0", port=int(os.environ.get("MCP_PORT", "8081")), log_level="info",
                proxy_headers=False)  # it would put what a header says in place of the address that connects (TokenAuth)


_ = json
