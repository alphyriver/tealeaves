"""The page for an admin's own key for an outside model (#8): add, replace and remove it. Whoever adds or replaces one proves who they
are, as for a privacy level. Nothing of the key is ever put back into the page but its last four characters."""
from __future__ import annotations

from urllib.parse import urlencode

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from ... import auth, config as cfg, db, outside_key
from .. import demo_off, settings_page, signin
from .privacy_level import _is_them
from .shared import render

router = APIRouter()
PAGE = "/settings/models/outside-key"
OTHER = "other"  # of a provider's radio buttons, the one for a model that isn't in its list


def _back(path: str, **said) -> RedirectResponse:
    page, _, part = path.partition("#")
    return RedirectResponse(page + (f"?{urlencode(said)}" if said else "") + (f"#{part}" if part else ""), status_code=303)


@router.get(PAGE, response_class=HTMLResponse)
def see(request: Request, choice: str = "", name: str = ""):
    me = request.state.account
    with db.tx() as conn:
        c = cfg.Config.load(conn)
        now, confirmed = outside_key.page(conn, c), auth.confirmed(conn, me.get("session_id"))
    provider, _, model = choice.partition(":")
    if provider not in outside_key.PROVIDERS:  # as it is kept, or the first one
        kept = now["kept"] or {"provider": "anthropic", "model": outside_key.PROVIDERS["anthropic"].models[0]}
        provider, name = kept["provider"], kept["model"]
        model = name if name in outside_key.PROVIDERS[provider].models else OTHER
    offered = demo_off.reason("model") or now["env"] is False and now["routes"] and now["quiet"]
    got = render(request, "settings_outside_key.html", sec=settings_page.BY_ID["models"], now=now, offered=bool(offered), providers=outside_key.PROVIDERS,
                  chosen=f"{provider}:{model}", other=name if model == OTHER and outside_key.MODEL.fullmatch(name) else "", OTHER=OTHER,
                  password=me["provider"] == "builtin", confirmed=confirmed)
    got.headers["Cache-Control"] = "no-store"
    return got


@router.get(PAGE + "/sign-in")
def sign_in_again(request: Request):
    return signin.sign_in_again(request, PAGE)


@router.post(PAGE)
def save(request: Request, choice: str = Form(""), name: str = Form(""), key: str = Form(""), password: str = Form("")):
    provider, _, model = choice.partition(":")
    keep = {"choice": choice[:120], "name": name[:100] if outside_key.MODEL.fullmatch(name.strip()) else ""} if provider in outside_key.PROVIDERS else {}
    # What was meant as a key can be in the wrong field, and an address is kept in logs
    if key.strip() and key.strip() in (choice, name.strip()) or name.strip().lower().startswith("sk-") or model not in (
            OTHER, *getattr(outside_key.PROVIDERS.get(provider), "models", ())):
        return _back(PAGE, error="Choose a model first. A name of a model never starts with sk-.")
    with db.tx() as conn:
        c = cfg.Config.load(conn)
        if wrong := _is_them(request, conn, password):
            return _back(PAGE, error=wrong, **keep)
        before = outside_key.kept(conn)
        try:
            outside_key.save(conn, c, provider, name if model == OTHER else model, key)
        except outside_key.Invalid as e:
            return _back(PAGE, error=str(e), **keep)
        outside_key.log.warning("the key for an outside model was %s by account %s", "changed" if before else "added", request.state.account["id"])
    who = outside_key.named(provider)
    return _back("/settings/models#outside", msg=f"Saved. {who} is the outside model now, and every kind of request asks for your OK again."
                 if not before or before["provider"] != provider else f"Saved for {who}.")


@router.post(PAGE + "/remove")
def remove(request: Request):
    with db.tx() as conn:
        gone = outside_key.remove(conn, cfg.Config.load(conn))
        if gone:
            outside_key.log.warning("the key for an outside model was removed by account %s", request.state.account["id"])
    return _back("/settings/models#outside", msg="The key is removed. What hadn't been sent yet stays here." if gone else "There is no key to remove.")
