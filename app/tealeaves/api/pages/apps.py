"""Apps: the MCP server's tokens and calls."""
from __future__ import annotations

import os
from datetime import datetime, timedelta
from urllib.parse import quote_plus

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from ... import app_index, app_messages, check_jobs, config as cfg, db
from ...mcp_server import tokens
from ...privacy import level
from .privacy_level import _caught
from .shared import _paged, render

router = APIRouter()

MCP_PORT = 8081   # as docker-compose.yml publishes it, unless MCP_PUBLISH_PORT says another
MCP_SILENT = timedelta(minutes=11)  # two missed beats (one every 5 minutes, #104) and a minute to spare
MCP_CHECK_SECONDS = 2.0  # the live check (#17) waits this long for the MCP server's /healthz


def _mcp_live(c, now: datetime) -> dict | None:
    """Ask the MCP server's /healthz at mcp.internal_url (#17). None when that isn't set; otherwise
    {"ok": bool, "why": what went wrong, "at": when it was asked}. Never follows a redirect."""
    url = (c.get("mcp.internal_url") or "").strip().rstrip("/")
    if not url:
        return None
    out = {"ok": False, "why": "", "at": f"{now:%H:%M}"}
    if not url.startswith(("http://", "https://")):
        out["why"] = "mcp.internal_url isn't an http:// or https:// address"
        return out
    import httpx
    try:
        r = httpx.get(url + "/healthz", timeout=MCP_CHECK_SECONDS, follow_redirects=False)
    except httpx.TimeoutException:
        out["why"] = f"no answer within {MCP_CHECK_SECONDS:g} seconds"
        return out
    except httpx.HTTPError as e:
        out["why"] = f"couldn't connect ({type(e).__name__})"
        return out
    try:
        answered = r.status_code == 200 and r.json().get("ok") is True
    except ValueError:
        answered = False
    out.update(ok=answered, why="" if answered else f"it answered HTTP {r.status_code}, not the health check")
    return out


def _since_words(then: datetime | None, now: datetime) -> str:
    """How long ago, to the minute when recent: "just now", "4 minutes ago", "3 hours ago", "2 Dec"."""
    if then is None:
        return "Never"
    secs = (now - then).total_seconds()
    if secs < 60:
        return "Just now"
    if secs < 3600:
        n = int(secs // 60)
        return f"{n} minute{'s' if n != 1 else ''} ago"
    if secs < 86400:
        n = int(secs // 3600)
        return f"{n} hour{'s' if n != 1 else ''} ago"
    days = int(secs // 86400)
    if days < 14:
        return f"{days} day{'s' if days != 1 else ''} ago"
    if days < 60:
        return f"{days // 7} weeks ago"
    return f"{then:%-d %b}" if then.year == now.year else f"{then:%-d %b %Y}"


def _mcp_address(request: Request, c: cfg.Config) -> tuple[str, bool]:
    """(address, guessed): mcp.public_url when it is set, else this page's host on the port that the MCP server is
    published on. app/docker-compose.yml always publishes the same one."""
    url = (c.get("mcp.public_url") or "").strip()
    if url:
        return url, False
    port = "" if cfg.older_install() else os.environ.get("MCP_PUBLISH_PORT", "").strip()
    return f"http://{request.url.hostname or 'localhost'}:{port if port.isdecimal() else MCP_PORT}/mcp", True


def _call_rows(conn, tz, limit: int, offset: int = 0) -> list[dict]:
    rows = conn.execute(
        """SELECT k.at, k.tool, k.args, k.status, k.detail, k.size_bytes, k.token_id, t.name
           FROM mcp_calls k LEFT JOIN mcp_tokens t ON t.id = k.token_id
           ORDER BY k.at DESC, k.id DESC LIMIT %s OFFSET %s""", (limit, offset)).fetchall()
    now = datetime.now(tz)
    out = []
    for at, tool, args, status, detail, size, token_id, name in rows:
        local = at.astimezone(tz)
        day = ("Today" if local.date() == now.date() else "Yesterday" if (now.date() - local.date()).days == 1
               else f"{local:%-d %b}" if local.year == now.year else f"{local:%-d %b %Y}")
        if status == "ok":
            result = "Returned, " + (f"{max(1, round(size / 1024)):,} KB" if (size or 0) >= 512 else f"{size or 0:,} bytes")
        elif status == "refused":
            if detail and detail.startswith(check_jobs.NO_MATCH + ":"):  # recorded before 0.13.0, with words of the answer
                detail = check_jobs.NO_MATCH
            result = "Refused: " + (detail if detail and detail != tokens.NOT_IN_SCOPE else "this token may not use that tool")
        else:
            result = f"Failed: {detail or 'an error on this server'}"
        out.append({"when": f"{day}, {local:%H:%M}", "token": name if token_id else tokens.SERVER_TOKEN,
                    "asked": tokens.args_text(tool, tokens.kept_args(conn, args, stored=True)), "result": result, "status": status})
    return out


def _token_rows(conn, tz) -> list[dict]:
    rows = conn.execute(
        """SELECT id, name, last4, scope, created_at, last_used_at, expires_at, prev_valid_until, message_search
           FROM mcp_tokens WHERE revoked_at IS NULL ORDER BY lower(name)""").fetchall()
    now = datetime.now(tz)
    out = []
    for tid, name, last4, scope, created, used, expires, grace, messages in rows:
        out.append({"id": tid, "name": name, "last4": last4, "scope": tokens.current_names(scope),
                    "can": tokens.scope_label(scope), "messages": tokens.choice(messages), "created": created.astimezone(tz),
                    "used": _since_words(used.astimezone(tz) if used else None, now),
                    "expired": bool(expires and expires.astimezone(tz) <= now),
                    "expires": expires.astimezone(tz) if expires else None,
                    "grace": grace.astimezone(tz) if grace and grace.astimezone(tz) > now else None})
    return out


# What each answer to "Search your messages" does, in one line beside it
MESSAGE_SEARCH = {tokens.OFF: "No", tokens.OWN: "Yes, and its model runs on my own network",
                  tokens.OUTSIDE: "Yes, and its model runs outside, such as in a web or phone app"}
BYTES_A_MESSAGE = 320  # what an app's search takes on the disk, measured with 1.5 million invented messages


def _size(n: int) -> str:
    return f"{n / 1e9:.1f} GB" if n >= 1e9 else f"{max(1, round(n / 1e6)):,} MB"


def _message_search(conn, c, tz, rows: list[dict]) -> dict:
    """What the page says about searching messages: how far it is, or what it takes before the first token has it."""
    using = [t for t in rows if t["messages"] != tokens.OFF and not t["expired"]]
    written = app_messages.as_written(c)
    out = {"choices": MESSAGE_SEARCH, "using": len(using), "only": using[0]["id"] if len(using) == 1 else None, "reads": app_messages.reads_with_own_model(c),
           "as_written": written, "size": "", "far": ""}
    if not using:
        n = conn.execute("SELECT count(*) FROM messages WHERE body <> ''").fetchone()[0]
        return out | {"size": _size(n * BYTES_A_MESSAGE)}
    far = app_messages.progress(conn)
    if far.done >= far.of:
        out["far"] = "All conversations are prepared."
    elif far.back_to:
        out["far"] = f"Prepared back to {far.back_to.astimezone(tz):%B %Y}."
    else:
        out["far"] = "Nothing is prepared yet, so an app finds nothing."
    return out


def _apps(request: Request, created: dict | None = None, error: str | None = None, form: dict | None = None):
    with db.tx() as conn:
        c = cfg.Config.load(conn)
        tz = cfg.tz(c)
        rows = _token_rows(conn, tz)
        messages = _message_search(conn, c, tz, rows)
        total, bad = conn.execute("SELECT count(*), count(*) FILTER (WHERE status <> 'ok') FROM mcp_calls").fetchone()
        last = conn.execute("SELECT max(at) FROM mcp_calls WHERE status = 'ok'").fetchone()[0]
        server_used = conn.execute("SELECT max(at) FROM mcp_calls WHERE token_id IS NULL").fetchone()[0]
        beat = cfg.get_state(conn, "mcp_heartbeat")
    now = datetime.now(tz)
    try:
        beat = datetime.fromisoformat(beat).astimezone(tz) if beat else None
    except (TypeError, ValueError):
        beat = None
    # The MCP server notes it is up every 5 minutes; 11 minutes without a note means it isn't answering. With
    # mcp.internal_url set, the page asks it directly instead (#17).
    live = _mcp_live(c, now) if c.get("mcp.enabled", True) else None
    down = bool(c.get("mcp.enabled", True)) and (
        not live["ok"] if live else (beat is None or now - beat > MCP_SILENT))
    address, guessed = _mcp_address(request, c)
    response = render(request, "apps.html", tokens=rows, messages=messages, calls_total=total, calls_bad=bad,
                      last_call=_since_words(last.astimezone(tz), now).lower() if last else None,
                      address=address, guessed=guessed, as_written=level.of(c, "apps") >= level.AS_WRITTEN, mcp_on=c.get("mcp.enabled", True),
                      server_token=bool(cfg.read_secret("mcp_token", required=False)),
                      server_token_on=bool(c.get("mcp.server_token", True)), server_token_env=c.env.get("mcp.server_token"),
                      server_used=_since_words(server_used.astimezone(tz) if server_used else None, now),
                      server_scope=tokens.scope_label(tokens.SERVER_TOOLS),
                      tools=tokens.TOOLS, check_tools={**tokens.TEXT_TOOLS, **tokens.CHECK_TOOLS}, presets=tokens.PRESETS,
                      expiry=tokens.EXPIRY_CHOICES,
                      created=created, error=error, form=form or {}, mcp_down=down, mcp_live=live,
                      mcp_beat=(f"{beat:%H:%M}" if beat.date() == now.date() else f"{beat:%-d %b, %H:%M}") if beat else None)
    response.headers["Cache-Control"] = "no-store"  # a page that shows a new token must not be kept
    return response


@router.get("/apps", response_class=HTMLResponse)
def apps_page(request: Request):
    """Apps that ask tealeaves questions: The reviewing model Code over MCP with its tokens, the reviewing model and ChatGPT, recent calls."""
    return _apps(request)


def _scope_from(form) -> list[str]:
    preset = form.get("preset") or "all"
    if preset in tokens.PRESETS:
        return list(tokens.PRESETS[preset][1])
    return tokens.clean_scope(form.getlist("tool"))


@router.post("/apps/tokens", response_class=HTMLResponse)
async def apps_new_token(request: Request):
    """Make a token. The page that comes back shows its value once; it is not stored and can't be shown again."""
    form = await request.form()
    name = tokens.clean_name(form.get("name") or "")
    scope = _scope_from(form)
    days = form.get("expires") or ""
    keep = {"name": name, "preset": form.get("preset") or "all", "expires": days,
            "message_search": tokens.choice(form.get("message_search"))}
    if not name:
        return _apps(request, error="Give the token a name, such as the app or computer that will use it.",
                             form=keep)
    if not scope:
        return _apps(request, error="Tick at least one tool the token may use.", form=keep)
    if days not in tokens.EXPIRY_CHOICES:
        return _apps(request, error="Pick when the token stops working.", form=keep)
    with db.tx() as conn:
        taken = conn.execute("SELECT 1 FROM mcp_tokens WHERE lower(name) = lower(%s) AND revoked_at IS NULL",
                             (name,)).fetchone()
        if taken:
            return _apps(request, error=f'A token called "{name}" already exists. Pick another name, or '
                                                f'rotate that one.', form=keep)
        if keep["message_search"] == tokens.OUTSIDE and form.get("sure") != tokens.OUTSIDE:
            return _ask_outside(request, conn, name, "/apps/tokens", [(k, v) for k, v in form.multi_items() if k != "sure"])
        tid, value = tokens.create(conn, name, scope, int(days) if days else None, keep["message_search"])
        app_index.queue(conn, cfg.Config.load(conn))
    return _apps(request, created={"id": tid, "name": name, "value": value, "rotated": False})


@router.post("/apps/tokens/{tid}/rotate", response_class=HTMLResponse)
def apps_rotate(request: Request, tid: int):
    with db.tx() as conn:
        value = tokens.rotate(conn, tid)
        name = conn.execute("SELECT name FROM mcp_tokens WHERE id = %s", (tid,)).fetchone()
    if not value:
        return RedirectResponse("/apps?error=" + quote_plus("That token was revoked, so it can't be rotated."),
                                status_code=303)
    return _apps(request, created={"id": tid, "name": name[0], "value": value, "rotated": True})


@router.post("/apps/tokens/{tid}/revoke")
def apps_revoke(tid: int):
    with db.tx() as conn:
        name = tokens.revoke(conn, tid)
    msg = (f'Token "{name}" revoked. Apps using it are refused from now on.' if name
           else "That token was already revoked.")
    return RedirectResponse("/apps?msg=" + quote_plus(msg) + "#tokens", status_code=303)


@router.post("/apps/server-token")
async def apps_server_token(request: Request):
    """Turn the server token off or on (#372). The MCP server looks at each call, so it holds from the next one."""
    on = (await request.form()).get("on") == "1"
    with db.tx() as conn:
        try:
            cfg.set_ui_setting(conn, "mcp.server_token", on)
        except ValueError as e:
            return RedirectResponse("/apps?error=" + quote_plus(f"{str(e)[:1].upper()}{str(e)[1:]}.") + "#tokens",
                                    status_code=303)
    msg = ("The server token works again." if on
           else "The server token is off. Apps using it are refused from now on.")
    return RedirectResponse("/apps?msg=" + quote_plus(msg) + "#tokens", status_code=303)


@router.post("/apps/tokens/{tid}/scope")
async def apps_scope(request: Request, tid: int):
    scope = _scope_from(await request.form())
    if not scope:
        return RedirectResponse("/apps?error=" + quote_plus("Tick at least one tool, or revoke the token.")
                                + "#tokens", status_code=303)
    with db.tx() as conn:
        ok = tokens.set_scope(conn, tid, scope)
    msg = f"Saved. The token can now use: {tokens.scope_label(scope)}." if ok else "That token was revoked."
    return RedirectResponse("/apps?msg=" + quote_plus(msg) + "#tokens", status_code=303)


def _ask_outside(request: Request, conn, name: str, action: str, fields: list[tuple[str, str]]):
    """The page that asks before messages can go to a model outside your network. fields: the form that it goes on with."""
    c = cfg.Config.load(conn)
    on = level.of(c, "apps")
    return render(request, "apps_outside.html", who=name, action=action, fields=fields, level=level.NAMES[on], as_written=on >= level.AS_WRITTEN,
                  caught=_caught(conn, c) if on < level.AS_WRITTEN else None, asks=(c.get("analysis.outside.require_preview") or "per_job_type") != "never")


@router.post("/apps/tokens/{tid}/messages", response_class=HTMLResponse)
async def apps_messages(request: Request, tid: int):
    """Whether an app with this token may search your messages, and where its model runs."""
    form = await request.form()
    to = tokens.choice(form.get("message_search"))
    with db.tx() as conn:
        row = conn.execute("SELECT name, message_search FROM mcp_tokens WHERE id = %s AND revoked_at IS NULL", (tid,)).fetchone()
        if row and to == tokens.OUTSIDE != row[1] and form.get("sure") != tokens.OUTSIDE:
            return _ask_outside(request, conn, row[0], f"/apps/tokens/{tid}/messages", [("message_search", tokens.OUTSIDE)])
        ok = bool(row) and tokens.set_message_search(conn, tid, to)
    msg = ("That token was revoked." if not ok else f"Saved. {row[0]} can't search your messages." if to == tokens.OFF else
           f"Saved. {row[0]} can search your messages once they are prepared.")
    return RedirectResponse("/apps?msg=" + quote_plus(msg) + "#tokens", status_code=303)


@router.get("/apps/calls", response_class=HTMLResponse)
def apps_calls(request: Request):
    """Every call from a connected app, newest first."""
    with db.tx() as conn:
        tz = cfg.tz(cfg.Config.load(conn))
        paged = _paged(request, conn.execute("SELECT count(*) FROM mcp_calls").fetchone()[0])
        rows = _call_rows(conn, tz, paged["size"], paged["offset"])
    return render(request, "apps_calls.html", calls=rows, paged=paged)
