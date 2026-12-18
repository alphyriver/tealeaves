"""Read-only MCP server for Claude (streamable HTTP, bearer token, LAN or Tailscale only).

Claude sees pseudonyms (Person_017) and Self, never names. Every response passes pseudonymise() and is
written to outbound_log. Excluded people return nothing and are never listed. No tool writes anything
except the outbound log. The POC tools never return message text.
"""
from __future__ import annotations

import contextlib
import hmac
import json
import logging
import os
import time
from collections import deque
from datetime import date, datetime, timedelta, timezone

from mcp.server.mcpserver import MCPServer
from starlette.applications import Starlette
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import JSONResponse
from starlette.routing import Mount, Route

from .. import config as cfg
from .. import db
from ..privacy import outbound
from ..privacy.anonymiser import Anonymiser

log = logging.getLogger(__name__)

INSTRUCTIONS = """Read-only access to the owner's personal chat analysis. People appear as stable tokens such as
Person_017; the owner is Self. Tokens are stable across conversations. Ratings are model guesses from text with
evidence and confidence, not measurements; compare a person with their own past rather than with others."""

server = MCPServer("chat-analysis", instructions=INSTRUCTIONS)

SUMMARY_METRICS = ["messages.sent", "messages.received", "words.sent", "words.received", "sessions",
                   "initiation_ratio", "word_share", "reply_latency_median.sent", "reply_latency_median.received",
                   "sentiment_mean.sent", "sentiment_mean.received", "style_matching", "question_ratio.sent",
                   "question_ratio.received", "emoji_rate.sent", "emoji_rate.received"]
SUM_METRICS = {"messages.sent", "messages.received", "words.sent", "words.received", "sessions"}


def _respond(tool: str, payload) -> dict:
    with db.tx() as conn:
        c = cfg.Config.load(conn)
        anon = Anonymiser(conn, c, llm=_sweep_llm(c, conn))
        clean = anon.pseudonymise(payload, purpose=f"mcp:{tool}")
        outbound.log_mcp(conn, clean, tool)
    return clean.payload


def _sweep_llm(c, conn):
    if not c.get("anonymiser.llm_sweep_mcp"):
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
        (scope, pid, since, SUMMARY_METRICS)).fetchall()
    sums: dict[str, float] = {}
    vals: dict[str, list[float]] = {}
    for metric, _start, value in rows:
        if metric in SUM_METRICS:
            sums[metric] = sums.get(metric, 0) + value
        else:
            vals.setdefault(metric, []).append(value)
    out = {k: round(v, 3) for k, v in sums.items()}
    out.update({k: round(sum(v) / len(v), 3) for k, v in vals.items() if v})
    return out


def _labels(conn, kind: str, pid: int) -> dict | None:
    row = conn.execute(
        """SELECT payload, confidence, route, model, prompt_version, created_at FROM findings
           WHERE kind = %s AND person_id = %s AND superseded_by IS NULL ORDER BY id DESC LIMIT 1""",
        (kind, pid)).fetchone()
    if not row:
        return None
    payload, conf, route, model, version, created = row
    return {"ratings": payload, "overall_confidence": conf, "made_by": route, "prompt_version": version,
            "days_since_made": (datetime.now(timezone.utc) - created).days,
            "note": "Evidence lists session references; ratings describe how this person writes, with confidence 0-1."}


def _topics(conn, pid: int, n: int = 10) -> list[dict]:
    rows = conn.execute(
        """SELECT payload FROM findings WHERE kind = 'topic' AND person_id = %s AND superseded_by IS NULL
           ORDER BY (payload->>'count')::int DESC LIMIT %s""", (pid, n)).fetchall()
    today = datetime.now(timezone.utc)
    return [{"topic": p["name"], "sessions": p["count"],
             "last_seen_days_ago": (today - datetime.fromisoformat(p["last_seen"])).days} for (p,) in rows]


def _loops(conn, pid: int | None, owner: str, status: str, me: int) -> list[dict]:
    rows = conn.execute(
        """SELECT f.person_id, f.payload, s.started_at FROM findings f
           LEFT JOIN sessions s ON s.id = f.session_id
           JOIN persons p ON p.id = f.person_id AND NOT p.excluded
           WHERE f.kind = 'open_loop' AND f.superseded_by IS NULL
             AND (%s::bigint IS NULL OR f.person_id = %s)
             AND (%s = 'any' OR f.payload->>'owner' = %s)
             AND (%s = 'any' OR f.payload->>'status' = %s)
           ORDER BY s.started_at""",
        (pid, pid, owner, owner, status, status)).fetchall()
    today = datetime.now(timezone.utc)
    return [{"person_id": p, "text": pl.get("text"), "owed_by": "Self" if pl.get("owner") == "me" else "them",
             "kind": pl.get("kind"), "status": pl.get("status"),
             "age_days": (today - started).days if started else None} for p, pl, started in rows]


def _tokenise_ids(conn, c, items: list[dict]) -> list[dict]:
    anon = Anonymiser(conn, c)
    for it in items:
        pid = it.pop("person_id", None)
        if pid is not None:
            it["person"] = anon.person_token(pid)
    return items


@server.tool(description="List people in the chat archive as stable tokens, with platform, message counts and "
                         "days since last contact. tracked_only (default true) limits it to people you analyse.")
def list_people(tracked_only: bool = True) -> dict:
    with db.tx() as conn:
        c = cfg.Config.load(conn)
        me = db.me_person_id(conn)
        rows = conn.execute(
            """SELECT p.id, array_agg(DISTINCT h.platform), count(m.id),
                      max(m.sent_at) AS last, p.tracked
               FROM persons p JOIN chats ch ON ch.counterpart_person_id = p.id AND ch.kind = 'direct'
                    AND NOT ch.excluded AND ch.skipped_reason IS NULL
               LEFT JOIN handles h ON h.person_id = p.id
               LEFT JOIN messages m ON m.chat_id = ch.id
               WHERE NOT p.excluded AND p.id <> %s AND (p.tracked OR NOT %s)
               GROUP BY p.id ORDER BY count(m.id) DESC""", (me, tracked_only)).fetchall()
        now = datetime.now(timezone.utc)
        anon = Anonymiser(conn, c)
        people = [{"person": anon.person_token(pid), "platforms": plats, "messages": n,
                   "last_contact_days_ago": (now - last).days if last else None, "tracked": tracked}
                  for pid, plats, n, last, tracked in rows]
    return _respond("list_people", {"people": people, "self": "Self"})


@server.tool(description="Profile of one person (token from list_people) over the last window_days: metric "
                         "summary, labels with evidence and confidence, top topics and open loops.")
def person_profile(person: str, window_days: int = 180) -> dict:
    with db.tx() as conn:
        c = cfg.Config.load(conn)
        pid = _resolve(conn, c, person)
        me = db.me_person_id(conn)
        if pid is None or pid == me:
            return _respond("person_profile", {"error": "unknown person token"})
        since = date.today() - timedelta(days=window_days)
        last = conn.execute(
            """SELECT max(m.sent_at) FROM messages m JOIN chats ch ON ch.id = m.chat_id
               WHERE ch.counterpart_person_id = %s""", (pid,)).fetchone()[0]
        payload = {
            "person": person, "window_days": window_days,
            "last_contact_days_ago": (datetime.now(timezone.utc) - last).days if last else None,
            "metrics": _summary(conn, "person", pid, since),
            "metric_notes": "sent = Self, received = this person; reply latency in seconds; sentiment -1 to 1; "
                            "initiation_ratio = share of sessions Self started; word_share = Self's share of words.",
            "labels": _labels(conn, "label", pid),
            "topics": _topics(conn, pid),
            "open_loops": _tokenise_ids(conn, c, _loops(conn, pid, "any", "open", me)),
        }
    return _respond("person_profile", payload)


@server.tool(description="Profile of Self (the archive owner): metrics, labels with evidence, how Self's style "
                         "shifts by contact, and open loops Self owes. compare_with: optional person tokens.")
def self_profile(window_days: int = 180, compare_with: list[str] | None = None) -> dict:
    with db.tx() as conn:
        c = cfg.Config.load(conn)
        me = db.me_person_id(conn)
        anon = Anonymiser(conn, c)
        since = date.today() - timedelta(days=window_days)
        wanted = None
        if compare_with:
            wanted = {p for p in (_resolve(conn, c, t) for t in compare_with) if p}
        shift = {}
        for pid, metric, value in conn.execute(
                """SELECT r.person_id, r.metric, r.value FROM metric_rollups r JOIN persons p ON p.id = r.person_id
                   WHERE r.scope = 'self_by_person' AND r.period = 'all' AND p.tracked AND NOT p.excluded""").fetchall():
            if wanted is not None and pid not in wanted:
                continue
            shift.setdefault(anon.person_token(pid), {})[metric] = round(value, 3)
        payload = {
            "person": "Self", "window_days": window_days,
            "metrics_all_chats_sent_side": {k: v for k, v in _summary(conn, "all", None, since).items() if "sent" in k or k in ("sessions",)},
            "labels": _labels(conn, "self_profile", me),
            "style_shift_by_contact": shift,
            "style_notes": "Each *_diff is Self's value with that contact minus Self's own average.",
            "owes": _tokenise_ids(conn, c, _loops(conn, None, "me", "open", me)),
        }
    return _respond("self_profile", payload)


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
                return _respond("get_metrics", {"error": "unknown person token"})
        if period not in ("day", "week", "month", "quarter"):
            period = "week"
        since = date.today() - timedelta(days=window_days)
        # "messages" means both directions: messages.sent and messages.received
        wanted = [x for m in list(metrics)[:20] for x in ((m,) if "." in m else (m, f"{m}.sent", f"{m}.received"))]
        rows = conn.execute(
            """SELECT metric, period_start, value FROM metric_rollups
               WHERE scope = %s AND coalesce(person_id,0) = coalesce(%s,0) AND period = %s AND period_start >= %s
                 AND metric = ANY(%s) ORDER BY period_start""",
            (scope, pid, period, since, wanted)).fetchall()
        today = date.today()
        series: dict[str, list] = {}
        for metric, start, value in rows:
            series.setdefault(metric, []).append({"days_ago": (today - start).days, "value": round(value, 4)})
    return _respond("get_metrics", {"person": person, "period": period, "series": series})


@server.tool(description="Open loops (promises, questions, plans) with who owes them. person: token or all. "
                         "owner: me (Self owes), them, or any. status: open, done, dropped or any.")
def open_loops(person: str = "all", owner: str = "any", status: str = "open") -> dict:
    with db.tx() as conn:
        c = cfg.Config.load(conn)
        me = db.me_person_id(conn)
        pid = None
        if person != "all":
            pid = _resolve(conn, c, person)
            if pid is None:
                return _respond("open_loops", {"error": "unknown person token"})
        owner = owner if owner in ("me", "them", "any") else "any"
        status = status if status in ("open", "done", "dropped", "any") else "open"
        loops = _tokenise_ids(conn, c, _loops(conn, pid, owner, status, me))
    return _respond("open_loops", {"loops": loops})


class AuthAndRateLimit(BaseHTTPMiddleware):
    def __init__(self, app, token: str, per_minute: int):
        super().__init__(app)
        self.token = token
        self.per_minute = per_minute
        self.calls: deque[float] = deque()

    async def dispatch(self, request, call_next):
        if request.url.path == "/healthz":
            return await call_next(request)
        auth = request.headers.get("authorization", "")
        if not self.token or not hmac.compare_digest(auth, f"Bearer {self.token}"):
            return JSONResponse({"error": "unauthorised"}, status_code=401)
        now = time.time()
        while self.calls and now - self.calls[0] > 60:
            self.calls.popleft()
        if len(self.calls) >= self.per_minute:
            return JSONResponse({"error": "rate limited"}, status_code=429)
        self.calls.append(now)
        return await call_next(request)


def build_app():
    from mcp.server.transport_security import TransportSecuritySettings

    c = cfg.Config.load()
    token = cfg.read_secret("mcp_token")
    allowed = [h.strip() for h in os.environ.get("MCP_ALLOWED_HOSTS", "").split(",") if h.strip()]
    security = TransportSecuritySettings(enable_dns_rebinding_protection=bool(allowed),
                                         allowed_hosts=allowed, allowed_origins=[])
    mcp_app = server.streamable_http_app(streamable_http_path="/mcp", stateless_http=True, json_response=True,
                                         transport_security=security, host="0.0.0.0")

    @contextlib.asynccontextmanager
    async def lifespan(app):
        async with mcp_app.router.lifespan_context(mcp_app):
            yield

    async def healthz(request):
        return JSONResponse({"ok": True})

    app = Starlette(routes=[Route("/healthz", healthz), Mount("/", app=mcp_app)], lifespan=lifespan)
    app.add_middleware(AuthAndRateLimit, token=token, per_minute=int(c.get("mcp.rate_limit_per_minute") or 60))
    return app


def main() -> None:
    import uvicorn

    db.wait_for_db()
    db.migrate()
    with db.tx() as conn:
        if not cfg.Config.load(conn).get("mcp.enabled", True):
            log.info("mcp.enabled is false in config.yaml; the MCP server is not started")
            return
    uvicorn.run(build_app(), host="0.0.0.0", port=int(os.environ.get("MCP_PORT", "8081")), log_level="info")


_ = json
