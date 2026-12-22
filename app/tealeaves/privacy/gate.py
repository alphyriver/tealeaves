"""The gate before free text leaves this server (#3).

Free text, such as a conversation or a summary, is where a name the anonymiser missed would leak. So Claude's
label tasks (check_next), and later the MCP work tools for free text (#41) and summaries and search (#1), go out only
while every check here passes. Every check is automatic and needs nothing from you but the measurement on your
own chats (`anonymiser-eval --archive`).

- recall: the latest measurement on your own chats ran with the extra check and the name model, read at least
  anonymiser.gate.min_mentions mentions, caught at least anonymiser.gate.min_recall of them with every pass on, and
  is at most anonymiser.gate.max_age_days old.
- name_model: the name-detection model is switched on and answering.
- extra_check: the extra check (the local model's sweep) is on and the model server is answering.
- reader: your own model is on this network. If the model gateway sends local-reader to an address that isn't
  loopback, private or link-local, the app treats it as outside: your own model reads stand-ins only, the extra
  check doesn't run (it would show that model what the other passes missed), and the gate stays shut.
"""
from __future__ import annotations

import ipaddress
import logging
import socket
import threading
import time
from datetime import datetime, timezone
from urllib.parse import urlparse

log = logging.getLogger(__name__)

PLACE_SECONDS = 60  # how long where local-reader runs is remembered, so the gateway isn't asked on every payload
_PLACE: dict = {}
_PLACE_LOCK = threading.Lock()
LOCAL_PROVIDERS = ("ollama/", "ollama_chat/")  # LiteLLM sends these to localhost when no address is given


def _host_place(host: str | None) -> str:
    """lan when every address host has is loopback, private or link-local, outside when any isn't, unknown when it
    can't be looked up."""
    if not host:
        return "unknown"
    try:
        addrs = [ipaddress.ip_address(host)]
    except ValueError:
        try:
            addrs = [ipaddress.ip_address(info[4][0].split("%")[0]) for info in socket.getaddrinfo(host, None)]
        except (OSError, ValueError):
            return "unknown"
    if addrs and all(a.is_loopback or a.is_private or a.is_link_local for a in addrs):
        return "lan"
    return "outside"


def route_place(route: dict | None) -> str:
    """Where one LiteLLM route sends requests: lan, outside or unknown (no route)."""
    if not route:
        return "unknown"
    base = route.get("api_base")
    if not base:
        return "lan" if str(route.get("model") or "").startswith(LOCAL_PROVIDERS) else "outside"
    return _host_place(urlparse(base if "//" in base else "//" + base).hostname)


def reader_place(c) -> str:
    """Where your own model (analysis.models.local, through the model gateway) runs: lan, outside, or unknown when
    the gateway doesn't answer. Remembered for PLACE_SECONDS."""
    from .. import runs

    alias = c.get("analysis.models.local") or "local-reader"
    key = (c.get("llm.base_url"), alias)
    with _PLACE_LOCK:
        hit = _PLACE.get(key)
        if hit and time.monotonic() - hit[1] < PLACE_SECONDS:
            return hit[0]
    routes = runs.litellm_routes(c)
    if routes is None:
        place = "unknown"
    else:
        places = [route_place(r) for r in routes if r.get("alias") == alias]
        place = "outside" if "outside" in places else "lan" if places and all(p == "lan" for p in places) \
            else "unknown"
    with _PLACE_LOCK:
        _PLACE[key] = (place, time.monotonic())
    return place


def reader_outside(c) -> bool:
    return reader_place(c) == "outside"


def _forget_place() -> None:
    with _PLACE_LOCK:
        _PLACE.clear()


def _recall_check(conn, c) -> dict:
    from .. import config as cfg

    need = float(c.get("anonymiser.gate.min_recall") or 0.95)
    least = int(c.get("anonymiser.gate.min_mentions") or 100)
    days = int(c.get("anonymiser.gate.max_age_days") or 30)
    r = cfg.get_state(conn, "anonymiser_archive_recall") or {}
    check = {"key": "recall", "ok": False, "need": need}
    if not r.get("sweep") or not r.get("name_model") or "missed_with_model_caps" not in r:
        return {**check, "state": "not_measured"}
    mentions = int(r.get("mentions") or 0)
    at = datetime.fromtimestamp(float(r.get("at") or 0), timezone.utc)
    age = (datetime.now(timezone.utc) - at).days
    recall = 1 - int(r["missed_with_model_caps"]) / mentions if mentions else 0.0
    lower = mentions - int(r.get("capitalised") or 0)
    lower_recall = 1 - int(r.get("missed_with_model_caps_lower") or 0) / lower if lower else None
    check.update(recall=recall, mentions=mentions, at=at, lower_recall=lower_recall)
    if mentions < least:
        return {**check, "state": "too_few", "least": least}
    if age > days:
        return {**check, "state": "old", "days": days}
    return {**check, "ok": recall >= need, "state": "ok" if recall >= need else "low"}


def _name_model_check(c) -> dict:
    from . import names

    detector = names.for_anonymiser(c)
    if detector is None:
        return {"key": "name_model", "ok": False, "state": "off"}
    h = detector.health()
    if not h.get("ok"):
        return {"key": "name_model", "ok": False, "state": "down"}
    return {"key": "name_model", "ok": True, "state": "ok", "model": f"{h.get('kind')}, {h.get('model')}"}


def _extra_check(conn, c, place: str) -> dict:
    from .. import health

    if not c.get("anonymiser.llm_sweep"):
        return {"key": "extra_check", "ok": False, "state": "off"}
    if place == "outside":
        return {"key": "extra_check", "ok": False, "state": "outside"}
    if health.state(conn)["down_since"]:
        return {"key": "extra_check", "ok": False, "state": "down"}
    return {"key": "extra_check", "ok": True, "state": "ok"}


def status(conn, c) -> dict:
    """{"open": every check passes, "checks": [{"key", "ok", "state", ...}]} in the order the Privacy page shows."""
    place = reader_place(c)
    checks = [_recall_check(conn, c), _name_model_check(c), _extra_check(conn, c, place),
              {"key": "reader", "ok": place == "lan", "state": place}]
    return {"open": all(ch["ok"] for ch in checks), "checks": checks}


REASONS = {
    ("recall", "not_measured"): "names caught on your own chats haven't been measured with the extra check and "
                                "the name model",
    ("recall", "too_few"): "the measurement on your own chats read too few names",
    ("recall", "old"): "the measurement on your own chats is out of date",
    ("recall", "low"): "too few names were caught on your own chats",
    ("name_model", "off"): "the name model is off",
    ("name_model", "down"): "the name model isn't answering",
    ("extra_check", "off"): "the extra check is off",
    ("extra_check", "outside"): "your own model is at an outside address, so the extra check doesn't run",
    ("extra_check", "down"): "your model isn't answering, so the extra check can't run",
    ("reader", "outside"): "your own model is at an outside address",
    ("reader", "unknown"): "where your own model runs couldn't be checked",
}


def reasons(st: dict) -> list[str]:
    """Why the gate is shut, in words with no names or numbers from the chats."""
    return [REASONS[(ch["key"], ch["state"])] for ch in st["checks"] if not ch["ok"]]
