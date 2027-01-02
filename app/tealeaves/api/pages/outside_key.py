"""The page for an admin's own key for an outside model (#8): add, replace and remove it. Whoever adds or replaces one proves who they
are, as for a privacy level. Nothing of the key is ever put back into the page but its last four characters."""
from __future__ import annotations

import re
from urllib.parse import urlencode

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from ... import auth, config as cfg, db, outside_key, outside_service
from .. import demo_off, settings_page, signin
from .privacy_level import _is_them
from .shared import render

router = APIRouter()
PAGE = "/settings/models/outside-key"
OTHER = "other"  # of a provider's radio buttons, the one for a model that isn't in its list


def _back(path: str, **said) -> RedirectResponse:
    page, _, part = path.partition("#")
    return RedirectResponse(page + (f"?{urlencode(said)}" if said else "") + (f"#{part}" if part else ""), status_code=303)


def _address(typed: str) -> str:
    """An address that can be put back into the form. "" for any other, which could be a key in the wrong field."""
    try:
        return str(outside_service.parse(typed))
    except outside_service.BadAddress:
        return ""


@router.get(PAGE, response_class=HTMLResponse)
def see(request: Request, choice: str = "", name: str = "", address: str = "", theirs: str = ""):
    me = request.state.account
    with db.tx() as conn:
        c = cfg.Config.load(conn)
        now, confirmed = outside_key.page(conn, c), auth.confirmed(conn, me.get("session_id"))
    provider, _, model = choice.partition(":")
    if provider not in (*outside_key.PROVIDERS, outside_key.SERVICE):  # as it is kept, or the first one
        kept = now["kept"] or {"provider": "anthropic", "model": outside_key.PROVIDERS["anthropic"].models[0]}
        provider, address = kept["provider"], now["address"]
        name, theirs = ("", kept["model"]) if provider == outside_key.SERVICE else (kept["model"], "")
        model = name if provider != outside_key.SERVICE and name in outside_key.PROVIDERS[provider].models else OTHER
    offered = demo_off.reason("model") or now["env"] is False and now["routes"] and now["quiet"]
    got = render(request, "settings_outside_key.html", sec=settings_page.BY_ID["models"], now=now, offered=bool(offered), providers=outside_key.PROVIDERS,
                  chosen=f"{provider}:{model}", other=name if model == OTHER and outside_key.MODEL.fullmatch(name) else "", OTHER=OTHER,
                  address=_address(address), theirs=theirs if outside_key.SERVICES_MODEL.fullmatch(theirs) else "",
                  password=me["provider"] == "builtin", confirmed=confirmed)
    got.headers["Cache-Control"] = "no-store"
    return got


@router.get(PAGE + "/sign-in")
def sign_in_again(request: Request):
    return signin.sign_in_again(request, PAGE)


@router.post(PAGE)
def save(request: Request, choice: str = Form(""), name: str = Form(""), key: str = Form(""), password: str = Form(""),
         address: str = Form(""), theirs: str = Form("")):
    provider, _, model = choice.partition(":")
    keep = {"choice": choice[:120], "name": name[:100] if outside_key.MODEL.fullmatch(name.strip()) else ""} if provider in outside_key.PROVIDERS else {}
    # What was meant as a key can be in the wrong field, and an address is kept in logs
    if key.strip() and (key.strip() in (choice, name.strip(), theirs.strip()) or len(key.strip()) >= 16 and key.strip() in address) or any(
            x.strip().lower().startswith("sk-") for x in (name, theirs)) or model not in (
            OTHER, *getattr(outside_key.PROVIDERS.get(provider), "models", ())):
        return _back(PAGE, error="Choose a model first. A name of a model never starts with sk-.")
    service = provider == outside_key.SERVICE
    if service:
        # A long part of an address can be a key too
        name, keep = theirs, {"choice": choice, "address": "" if re.search("/[^/]{16}", (at := _address(address))[8:]) else at, "theirs": theirs if outside_key.SERVICES_MODEL.fullmatch(theirs.strip()) else ""}
    with db.tx() as conn:
        c = cfg.Config.load(conn)
        if wrong := _is_them(request, conn, password):
            return _back(PAGE, error=wrong, **keep)
        before, was = outside_key.kept(conn), outside_key.service(conn)
        if not service and address.strip() and address.strip() != str(was or ""):
            return _back(PAGE, error="To use that address, choose Another service.", **keep)
        try:
            outside_key.save(conn, c, provider, name if model == OTHER else model, key, address)
        except outside_key.Invalid as e:
            return _back(PAGE, error=str(e), **keep)
        outside_key.log.warning("the key for an outside model was %s by account %s", "changed" if before else "added", request.state.account["id"])
        now_at = outside_key.service(conn)
    who = now_at.name if now_at else outside_key.named(provider)
    return _back("/settings/models#outside", msg=f"Saved. {who} is the outside model now, and every kind of request asks for your OK again."
                 if not before or before["provider"] != provider or was != now_at else f"Saved for {who}.")


@router.post(PAGE + "/remove")
def remove(request: Request):
    with db.tx() as conn:
        gone = outside_key.remove(conn, cfg.Config.load(conn))
        if gone:
            outside_key.log.warning("the key for an outside model was removed by account %s", request.state.account["id"])
    return _back("/settings/models#outside", msg="The key is removed. What hadn't been sent yet stays here." if gone else "There is no key to remove.")
