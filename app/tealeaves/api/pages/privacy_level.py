"""The privacy level of a way out (#595): what raising it changes, the proof of who asks, and the way back to Careful.

Raising a level lets text go that would have stayed here, so whoever does it proves who they are once more: the built-in admin
with the password, and anyone from single sign-on by signing in there again. Going back is one press.
"""
from __future__ import annotations

import copy
import os
from datetime import datetime
from urllib.parse import quote_plus

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from ... import auth, config as cfg, db
from ...privacy import gate, level
from .. import guard, settings_page, signin
from .shared import render

router = APIRouter()
# Where the button Back to Careful is, and so where it leads
FROM = {"requests": "/requests", "status": "/status", "settings": "/settings/sharing"}
SWITCHES = {"presidio": "Presidio, the name finder", "name_model": "the name model", "extra_check": "the extra check"}


def _page(way: str, to: str = "") -> str:
    """The page for a way out. to: the one that asks before this level."""
    return f"/settings/privacy-level/{way}" + ("/as-written" if to == "as_written" else "")


def _to(path: str, **said) -> RedirectResponse:
    return RedirectResponse(path + "".join(f"?{k}={quote_plus(v)}" for k, v in said.items()), status_code=303)


def _caught(conn, c) -> dict | None:
    """What the last test on your own chats caught, in whole names, and why that doesn't count, if it doesn't. None without one."""
    recall = next((ch for ch in gate.status(conn, c)["checks"] if ch["key"] == "recall"), {})
    if not recall.get("mentions"):
        return None
    of, at = recall["mentions"], recall["at"].astimezone(cfg.tz(c))
    caught = round(recall["recall"] * of)
    why = "" if recall["state"] in ("ok", "low") else gate.REASONS[("recall", recall["state"])]
    return {"names": caught, "of": of, "one_in": round(of / (of - caught)) if caught < of else 0, "why": why,
            "on": f"{at:%-d %b}" + (f" {at:%Y}" if at.year != datetime.now(at.tzinfo).year else "")}


@router.get("/settings/privacy-level/{way}", response_class=HTMLResponse)
def see(request: Request, way: str):
    if way not in level.WAYS:
        return _to("/settings/sharing")
    me = request.state.account
    with db.tx() as conn:
        c = cfg.Config.load(conn)
        on = level.of(c, way)
        return render(request, "settings_privacy_level.html", sec=settings_page.BY_ID["sharing"], way=way, to=level.TITLES[way],
                      on=level.NAMES[on], careful=on == level.CAREFUL, as_written=on >= level.AS_WRITTEN, line=c.env.get(level.WAYS[way]),
                      off=[words for key, words in SWITCHES.items() if key not in gate.left_on(c, way)],
                      caught=_caught(conn, c) if on == level.CAREFUL else None,
                      # Presidio can have been off then too: a figure with another setting of it doesn't count
                      tested_with=[SWITCHES[key] for key in sorted(gate.all_of_them(c), reverse=True) if key not in gate.left_on(c, way)], password=me["provider"] == "builtin",
                      confirmed=auth.confirmed(conn, me.get("session_id")))


@router.get("/settings/privacy-level/{way}/as-written", response_class=HTMLResponse)
def see_as_written(request: Request, way: str):
    if way not in level.WAYS:
        return _to("/settings/sharing")
    me = request.state.account
    with db.tx() as conn:
        c = cfg.Config.load(conn)
        on = level.of(c, way)
        if on >= level.AS_WRITTEN or c.env.get(level.WAYS[way]):
            return _to(_page(way))
        return render(request, "settings_as_written.html", sec=settings_page.BY_ID["sharing"], way=way, to=level.TITLES[way],
                      on=level.NAMES[on], password=me["provider"] == "builtin", confirmed=auth.confirmed(conn, me.get("session_id")))


@router.get("/settings/privacy-level/{way}/sign-in")
def sign_in_again(request: Request, way: str, to: str = ""):
    return signin.sign_in_again(request, _page(way, to) if way in level.WAYS else "/settings/sharing")


def _on_own_decision(c) -> list[dict]:
    """The ways out that the checks' switches matter to beside Careful. As written has none of the checks, but for the reviewing
    model's label tasks: they go to connected apps with stand-ins on every level, and then with the checks that are on."""
    return [w for w in level.ways(c) if w["level"] == level.OWN_DECISION or w["way"] == "apps" and w["level"] >= level.AS_WRITTEN]


def _why_it_matters(c) -> str:
    """Why more names can leave, for the page that asks who you are."""
    ways = _on_own_decision(c)
    own = [w["to"] for w in ways if w["level"] == level.OWN_DECISION]
    return " and ".join([f"My own decision is on for {' and '.join(own)}"] * bool(own)
                        + ["the label tasks of connected apps go with the checks that are on"] * (len(own) < len(ways))
                        or ["nothing looks for the names that the other checks miss"])


def drops(c, changes: dict) -> list[str]:
    """The checks that these new settings switch off for a way out that goes by them (_on_own_decision), in words. There a check that is off isn't
    asked for, so more names leave: as big a step as raising the level. On Careful nothing leaves without the checks that were measured on your chats. To go without a model of your own asks there too:
    with a figure from before, text leaves at once (#8)."""
    after = copy.deepcopy(c.data)
    for key, value in changes.items():
        cfg.set_path(after, key, value)
    gone = set().union(*(gate.left_on(c, w["way"]) - gate.left_on(cfg.Config(after), w["way"]) for w in _on_own_decision(c)))
    if cfg.without_own_model(cfg.Config(after)) and not cfg.without_own_model(c):
        gone |= {"extra_check"}
    return [words for key, words in SWITCHES.items() if key in gone]


def proof(request: Request, conn, c, sec, form, off: list[str], action: str):
    """The page that asks who you are before a check is switched off (drops), with the form kept, or None when it is known. The
    password is never put back into it."""
    wrong = _is_them(request, conn, str(form.get("password") or ""))
    if not wrong:
        return None
    me = request.state.account
    return render(request, "settings_switch_off.html", sec=sec, action=action, off=off, password=me["provider"] == "builtin",
                  error=wrong if "password" in form else "", why=_why_it_matters(c),
                  fields=[(k, v) for k, v in form.multi_items() if k != "password"])


@router.get("/settings/privacy-level/sign-in/{section}")
def sign_in_for_settings(request: Request, section: str):
    """Sign in again on the way to a section of Settings, to switch a check off there."""
    return signin.sign_in_again(request, f"/settings/{section}" if section in settings_page.BY_ID else "/settings")


def _is_them(request: Request, conn, password: str) -> str:
    """Why this isn't known to be the user who is signed in here, or nothing when it is."""
    me = request.state.account
    if me["provider"] != "builtin":
        return "" if auth.confirmed(conn, me.get("session_id")) else "Sign in again first. That counts for 10 minutes."
    address = guard.client_address(request.scope, guard.parse_networks(os.environ.get("API_TRUSTED_PROXIES")))
    result, until = auth.check_password(conn, me["username"], password[:1000], address)
    if result == "ok":
        return ""
    if result == "locked":
        return f"Too many tries. You can try again at {until.astimezone(cfg.tz(cfg.Config.load(conn))):%H:%M}."
    return "That password isn't right, so nothing was changed."


@router.post("/settings/privacy-level/{way}")
def raise_it(request: Request, way: str, to: str = Form(""), password: str = Form("")):
    if way not in level.WAYS or level.LEVELS.get(to, level.CAREFUL) == level.CAREFUL:
        return _to("/settings/sharing")
    with db.tx() as conn:
        if level.WAYS[way] in cfg.from_env().values:
            return _to(_page(way))  # which says what the line in .env does
        if wrong := _is_them(request, conn, password):
            return _to(_page(way, to), error=wrong)
        level.choose(conn, way, to, request.state.account["id"])
    return _to("/settings/sharing", msg=f"{level.NAMES[level.LEVELS[to]]} is on for {level.TITLES[way]}.")


@router.post("/settings/privacy-level/{way}/careful")
def back_to_careful(request: Request, way: str, page: str = Form("")):
    if way not in level.WAYS:
        return _to("/settings/sharing")
    with db.tx() as conn:
        if level.WAYS[way] in cfg.from_env().values:
            return _to(_page(way))
        level.choose(conn, way, "careful", request.state.account["id"])
    return _to(FROM.get(page, FROM["settings"]), msg=f"Back to Careful for {level.TITLES[way]}. It holds from the next request on.")
