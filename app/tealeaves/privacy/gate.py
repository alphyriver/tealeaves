"""The gate before free text leaves this server (#3).

Free text, such as a conversation or a summary, is where a name the anonymiser missed would leak. So the reviewing
model's check tasks (check_next, #41), summaries and search over MCP (#1), and every job routed to the outside model
(#235) go out only while every check here passes. Every check is automatic and needs nothing from you but the
measurement on your own chats (`anonymiser-eval --archive`).

- recall: the latest measurement on your own chats ran with the extra check and the name model, read at least
  anonymiser.gate.min_mentions mentions, caught at least anonymiser.gate.min_recall of them with every pass on, and
  is at most anonymiser.gate.max_age_days old, with the other passes' settings unchanged since, and with the models and
  versions of the detectors that are in use now (made_with, #457). A trained model must have been
  trained on this archive (#231). For one trained with names-train --groups, the measurement is the one made while it
  was trained (#316).
- presidio: the name finder works, where it is switched on.
- name_model: the name-detection model is switched on and answering.
- extra_check: the extra check (the local model's sweep) is on and the model server is answering.
- reader: your own model is on this network. If the model gateway sends local-reader to an address that isn't
  on a home network (HOME_NETWORKS), or the gateway itself is at such an address, the app treats it as outside: your own
  model reads stand-ins only, the extra check doesn't run (it would show that model what the other passes missed), and
  the gate stays shut. The same holds while the app can't tell where it runs (reader_on_network, #464): the gateway gives
  no list of models, an address can't be looked up, or nobody has been able to ask for RECORD_MAX_SECONDS.

Without a model of your own (#8) the last two can't pass. Someone who says so twice, with LLM_READER=none in .env and in
Settings (without_own_model), has in their place:

- no_own_model: the gateway answered, and nothing it lists would answer as your own model, wherever that is (own_model_listed). While
  that can't be told, the gate stays shut. reader_place doesn't do for it: what it says longest, outside, is strict only there.

The measurement is then one that was made without the extra check too. Each way of checking has its own: a figure made in one never
opens the gate for the other, and a text made ready in one doesn't pass as made in the other (every_check, all_of_them, passes).

The embedding model reads summaries, questions and topic names with the names in them, and stand-ins would not find
what you ask about, so nothing is sent to one outside your network at all (#408): require_on_network. Your own model gets
a prompt with names in it only after the same question, right before each request (LLM.chat, #480).

Reading the gateway's routes takes its admin key, which the web app doesn't hold. So the worker records where your own
model and the embedding model run (record_place, record_embedding, once a minute) and which model answers for your own
(record_reader), and the web app reads those records (#102). So does anything that has the key, such as the MCP server,
when the gateway doesn't answer it. A record older than RECORD_MAX_SECONDS counts as unknown, unless it says outside: only
the gateway saying otherwise ends that (#467). One made for another gateway or model, or that says "on your network" by an
earlier version's rules (PLACE_RULES), counts as unknown too.
"""
from __future__ import annotations

import hashlib
import ipaddress
import json
import logging
import os
import re
import socket
import ssl
import threading
import time
import uuid
from datetime import datetime, timezone
from fnmatch import fnmatchcase
from urllib.parse import urlparse

log = logging.getLogger(__name__)

PLACE_SECONDS = 60  # how long where local-reader runs is remembered, so the gateway isn't asked on every payload
PLACE_KEY = "reader_place"  # the worker's record, in app state
READER_KEY = "reader_model"  # and which model the gateway sends that name to (#457)
EMBED_KEY = "embedding_place"  # the worker's record for the embedding model (#408)
LISTED_KEY = "own_model_listed"  # and whether the gateway lists a model of yours where LLM_READER=none says that there is none (#8)
PLACE_RULES = 2  # which rules a record was made by: before #467, more addresses than a home network's counted as one
WAS_OUTSIDE_KEY = "models_were_outside"  # when one of the two was first known to have read at an outside address (#403)
# {model alias: since when} of each that may have read names at an outside address: it wrote something from them, and then
# its place wasn't known. Until #464 it read names all the same (#552). The second is the same for the embedding model, which
# read them until #408: there are embeddings, and its place wasn't known (#572).
MAYBE_OUTSIDE_KEY = "own_model_maybe_outside"
SEARCH_MAYBE_KEY = "search_model_maybe_outside"
READ_BY_HAND_KEY = "own_model_read_by_hand"  # a command gave conversations to a model of yours, which no job counts (#296)
MAYBE_KEYS = {PLACE_KEY: MAYBE_OUTSIDE_KEY, EMBED_KEY: SEARCH_MAYBE_KEY}  # by the record of the model's place
OUTSIDE = ("outside", "gateway")  # the places in either record that are outside your network
SKIPPED_KEY = "embedding_skipped"  # when summaries or topic names last went without the embedding model (#408)
UNCHECKED_KEY = "own_model_unchecked"  # set while your own model, not known to be on your network, waits for the names service (#467)
RECORD_REFRESH_SECONDS = 600  # the worker rewrites an unchanged record this often, so readers can tell it's current
RECORD_MAX_SECONDS = 1800  # a record older than this counts as unknown: the worker has stopped or can't see it
_PLACE: dict = {}
_READER: dict = {}
_LISTED: dict = {}
_PLACE_LOCK = threading.Lock()
GROUPS_KEY = "name_model_groups"  # in app state: what names-train --groups measured (#316)
LOCAL_PROVIDERS = ("ollama", "ollama_chat")  # LiteLLM sends these to localhost when no address is given
CLOUD_TAG = re.compile(r":([^:/]*-)?cloud$", re.I)  # Ollama passes a model with such a tag on to its own servers


# What a home network uses (#467), and nothing else: Python's is_private is also true of ranges kept for tests and
# documentation. A proxy tool in "fake IP" mode answers the name of any public server with one of those, most often from
# 198.18.0.0/15. Of fc00::/7 only fd00::/8 counts, the half that networks may give themselves, without the one range in
# it that a proxy tool's documentation gives as its example, and without Tailscale's, whose 100.64.0.0/10 doesn't count
# either.
HOME_NETWORKS = [ipaddress.ip_network(n) for n in (
    "127.0.0.0/8", "::1/128", "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "fd00::/8", "169.254.0.0/16", "fe80::/10",
    "0.0.0.0/8", "::/128")]  # the last two are this machine, or its host as some Docker apps for the Mac name it
NOT_HOME = [ipaddress.ip_network(n) for n in ("fdfe:dcba:9876::/48", "fd7a:115c:a1e0::/48")]


def _at_home(address) -> bool:
    address = getattr(address, "ipv4_mapped", None) or address
    return any(address in n for n in HOME_NETWORKS) and not any(address in n for n in NOT_HOME)


def _host_place(host: str | None) -> str:
    """lan when every address host has is on a home network, outside when any isn't, unknown when it can't be looked
    up."""
    if not host:
        return "unknown"
    try:
        addrs = [ipaddress.ip_address(host)]
    except ValueError:
        try:
            addrs = [ipaddress.ip_address(info[4][0].split("%")[0]) for info in socket.getaddrinfo(host, None)]
        except (OSError, ValueError):
            return "unknown"
    if addrs and all(map(_at_home, addrs)):
        return "lan"
    return "outside"


def route_place(route: dict | None) -> str:
    """Where one LiteLLM route sends requests: lan, outside, unknown (no route, or an address that can't be looked up)
    or unlisted. It is unlisted when it has a stored credential: that can hold an address too, which /model/info doesn't
    show and LiteLLM can use before the route's own (#467). And when it has fallbacks of its own, which LiteLLM follows for
    chat even when a request says disable_fallbacks, or a silent model, which gets a copy of each chat. A base_url can only
    make it stricter: LiteLLM goes by it for chat, before api_base, and leaves it out for embeddings. One of Ollama's
    cloud models is outside whatever the address."""
    if not route:
        return "unknown"
    places = [address_place(route[k]) for k in ("api_base", "base_url") if route.get(k)]
    if CLOUD_TAG.search(str(route.get("model") or "").strip()):
        places.append("outside")
    if route.get("credential") or route.get("also"):
        places.append("unlisted")
    elif not route.get("api_base"):
        provider = route.get("provider") or str(route.get("model") or "").partition("/")[0]
        places.append("lan" if provider in LOCAL_PROVIDERS else "outside")
    return _strictest(places)


def address_place(url: str) -> str:
    """Where a server's address is: lan, outside, unknown when its name can't be looked up, or unlisted when it isn't an
    address at all."""
    try:
        host = urlparse(url if "//" in url else "//" + url).hostname
    except ValueError:  # such as an IPv6 address with a bracket missing
        return "unlisted"
    return _host_place(host)


def straight() -> dict:
    """httpx options for a request that no proxy may see, whatever HTTP_PROXY and ALL_PROXY name: it may be elsewhere,
    and would read the names in the text (#467). The certificates that the environment names still count."""
    file, folder = os.environ.get("SSL_CERT_FILE"), os.environ.get("SSL_CERT_DIR")
    if not file and not folder:
        return {"trust_env": False}
    return {"trust_env": False, "verify": ssl.create_default_context(cafile=file or None, capath=None if file else folder)}


def way_to(url: str) -> dict:
    """httpx options for a request that may have names or a key in it: a proxy is only for an address that is surely
    outside. One that can't be looked up from here doesn't answer then."""
    return {} if address_place(url) == "outside" else straight()


def _strictest(places: list[str]) -> str:
    """One place for all of them: lan only when every one is. unknown when there are none."""
    return next((p for p in ("outside", "unlisted", "unknown") if p in places), "lan" if places else "unknown")


def _place_from_routes(routes: list[dict], alias: str) -> str:
    return _strictest([route_place(r) for r in routes if r.get("alias") == alias])


def _reader_from_routes(routes: list[dict], alias: str) -> str:
    """_place_from_routes for your own model, with unlisted also for one that the gateway doesn't list: a route such as
    "*" may still take it anywhere. LiteLLM shows such a route by its own name only when it knows no models of that
    provider, and otherwise as a row for each one it knows (#467)."""
    if any(r.get("alias") == alias for r in routes):
        return _place_from_routes(routes, alias)
    taken = [route_place(r) for r in routes if "*" in str(r.get("alias")) and fnmatchcase(alias, str(r["alias"]))]
    return "outside" if "outside" in taken or (taken and CLOUD_TAG.search(alias)) else "unlisted"


def _reader_by_gateway(c, alias: str) -> str | None:
    """Where the gateway says that your own model runs, as _reader_from_routes does: None when it doesn't answer, so that
    an earlier record still counts for a while, and unknown when what it answers isn't a list of models."""
    import httpx

    from .. import runs

    try:
        routes = runs.read_routes(c)
    except httpx.HTTPStatusError as e:
        return None if _may_say_soon(e) else "unknown"
    except ValueError:
        return "unknown"
    except Exception:
        return None
    return None if routes is None else _reader_from_routes(routes, alias)


def _may_say_soon(e) -> bool:
    """Whether an error status from the gateway is one that passes by itself, rather than its answer."""
    return e.response.status_code >= 500 or e.response.status_code in (408, 429)


def gateway_place(c) -> str:
    """Where the model gateway itself is, as address_place says it. Everything a model reads goes through it, so a model
    behind it is on your network only when the gateway is too, whatever address it gives for the model (#408)."""
    return address_place(str(os.environ.get("LLM_BASE_URL") or c.get("llm.base_url") or ""))


def gateway_outside(c) -> bool:
    return gateway_place(c) == "outside"


def _whose(c) -> tuple[str, str]:
    """(gateway, model alias) that a place is about."""
    return str(c.get("llm.base_url") or ""), str(c.get("analysis.models.local") or "local-reader")


def _keep(conn, key: str, place: str, base: str, alias: str, sure: bool = True) -> None:
    """Write a record of where a model runs, only when it changes or is RECORD_REFRESH_SECONDS old, so the database
    isn't written every minute. sure: False when it is only treated as outside, because the gateway doesn't say where it
    runs. What it read is then not said to have left, which would be kept for good."""
    from .. import config as cfg

    old = cfg.get_state(conn, key) or {}
    # Earlier rules said outside of one whose address isn't shown too, so while it still isn't, that isn't known
    before = _surely_outside(old) or (old.get("place") in OUTSIDE and old.get("rules") != PLACE_RULES and sure)
    if (before or (sure and place in OUTSIDE)) and not cfg.get_state(conn, WAS_OUTSIDE_KEY) \
            and (key != EMBED_KEY or cfg.get_state(conn, SEARCH_MAYBE_KEY) or _embedded_before(conn, old)):
        cfg.set_state(conn, WAS_OUTSIDE_KEY, {"at": time.time()})  # kept: what was read there can't be called back
    new = {"place": place, "base_url": base, "alias": alias, "sure": sure, "rules": PLACE_RULES}
    if place == "lan" and (maybe := cfg.get_state(conn, MAYBE_KEYS[key]) or {}):
        # That the embedding model was seen at home counts whatever it is called, as _was_lan does
        left = {k: v for k, v in maybe.items() if key == PLACE_KEY and k != alias}
        if left != maybe:
            cfg.set_state(conn, MAYBE_KEYS[key], left)
    if any(old.get(k) != v for k, v in new.items()) or time.time() - float(old.get("at") or 0) >= RECORD_REFRESH_SECONDS:
        if (key == PLACE_KEY and place == "unknown") or (key == EMBED_KEY and place not in ("lan", *OUTSIDE)):
            _note_maybe_outside(conn, key, old, alias)
        seen = {"homes": sorted({*_homes(old), *([alias] if place == "lan" else [])})} if key == PLACE_KEY else \
            {"was_lan": place == "lan" or _was_lan(old)}
        cfg.set_state(conn, key, {**new, "at": time.time(), **seen})


def _surely_outside(record: dict) -> bool:
    return record.get("place") in OUTSIDE and record.get("rules") == PLACE_RULES and bool(record.get("sure"))


def _embedded_before(conn, old: dict) -> bool:
    """Whether an embedding model at an outside address, or at one that isn't known, may have read text there. Since #408
    one gets none, so only what was embedded before then counts: there are embeddings, and the model has never been seen on
    your network."""
    return not _was_lan(old) and conn.execute("SELECT EXISTS (SELECT 1 FROM embeddings)").fetchone()[0]


def _homes(record: dict) -> list[str]:
    """The names of your own model, by the record of its place, that were seen on your network by these rules."""
    if record.get("rules") != PLACE_RULES:
        return []
    return record.get("homes") or ([record["alias"]] if record.get("place") == "lan" else [])


def _may_have_read_names(conn, record: dict, alias: str) -> bool:
    """Whether this model wrote something from real names and has never been seen on your network (#552). Since #464 it
    reads names only there, so once it was seen there, a place that isn't known adds nothing. What it writes from
    stand-ins has another model name (llm_jobs.STAND_INS_MARK)."""
    return alias not in _homes(record) and conn.execute(
        "SELECT EXISTS (SELECT 1 FROM findings WHERE route = 'local' AND model = %s)", (alias,)).fetchone()[0]


def _note_maybe_outside(conn, key: str, record: dict, alias: str) -> None:
    """Keep that a model whose place isn't known may have read names, for when what it made of them is deleted or made
    again. key and record: which of the two models, and what was known of its place until now."""
    from .. import config as cfg

    maybe = cfg.get_state(conn, MAYBE_KEYS[key]) or {}
    if alias not in maybe and (_embedded_before(conn, record) if key == EMBED_KEY else _may_have_read_names(conn, record, alias)):
        cfg.set_state(conn, MAYBE_KEYS[key], {**maybe, alias: time.time()})


def before_a_delete(conn, c) -> None:
    """Keep it before a chat's or a person's findings and embeddings go, in the same transaction: the worker may not have
    looked since the update (#552). Without any record nobody has looked yet, as in the demo."""
    from .. import config as cfg
    from ..llm import embed_alias

    rec, embed = cfg.get_state(conn, PLACE_KEY), cfg.get_state(conn, EMBED_KEY)
    if rec and reader_place(c) == "unknown":
        _note_maybe_outside(conn, PLACE_KEY, rec, _whose(c)[1])
    if (rec or embed) and _embedding_unknown(conn, c):
        _note_maybe_outside(conn, EMBED_KEY, embed or {}, embed_alias(c))


def _embedding_unknown(conn, c) -> bool:
    """Whether the worker's record doesn't say now where the embedding model runs."""
    from ..llm import embed_alias

    return _kept(conn, EMBED_KEY, _whose(c)[0], embed_alias(c)) not in ("lan", *OUTSIDE)


def _was_lan(record: dict) -> bool:
    return record.get("rules") == PLACE_RULES and bool(record.get("was_lan") or record.get("place") == "lan")


def ever_at_home(conn) -> bool:
    """Whether your own model or the embedding model was ever seen on your network, by the worker's records. For what the
    pages say, and never for what is sent."""
    from .. import config as cfg

    return bool(_homes(cfg.get_state(conn, PLACE_KEY) or {})) or _was_lan(cfg.get_state(conn, EMBED_KEY) or {})


def search_ever_at_home(conn) -> bool:
    """The same for the embedding model alone (#296)."""
    from .. import config as cfg

    return _was_lan(cfg.get_state(conn, EMBED_KEY) or {})


def _kept(conn, key: str, base: str, alias: str) -> str | None:
    """The place in a record about this gateway and model, when it is current. For your own model, outside
    holds however old it is, since it says what that model may not read."""
    from .. import config as cfg

    rec = cfg.get_state(conn, key) or {}
    place = rec.get("place")
    if (rec.get("base_url"), rec.get("alias")) != (base, alias):
        return None
    if key == PLACE_KEY and place in OUTSIDE:
        return place
    if place == "lan" and rec.get("rules") != PLACE_RULES:
        return None
    return place if 0 <= time.time() - float(rec.get("at") or 0) <= RECORD_MAX_SECONDS else None


def record_place(conn, c) -> str | None:
    """The worker's part (#102): read the gateway's routes and record where your own model runs, for the web app,
    which holds no key for the gateway, and for anyone it doesn't answer. None, and no record written, when the gateway doesn't answer here
    either: the last record then ages out to unknown, unless it says outside."""
    from .. import config as cfg

    base, alias = _whose(c)
    if gateway_outside(c):
        place = "outside"
    elif (place := _reader_by_gateway(c, alias)) is None:
        if _kept(conn, PLACE_KEY, base, alias) is None:  # so its place isn't known now (#552)
            _note_maybe_outside(conn, PLACE_KEY, cfg.get_state(conn, PLACE_KEY) or {}, alias)
        return None
    elif place == "lan" and gateway_place(c) != "lan":  # it answered, but nobody here can say where it is
        place = "unknown"
    if place == "unknown" and _kept(conn, PLACE_KEY, base, alias) == "outside":
        return "outside"  # it can't be told now: the record stays as it is until the gateway says otherwise (#467)
    sure = place != "unlisted"
    place = place if sure else "outside"
    _keep(conn, PLACE_KEY, place, base, alias, sure)
    return place


def _recorded_place(c) -> tuple[str, bool]:
    """Your own model's place in the worker's record, or unknown, and whether that is sure (_keep)."""
    from .. import config as cfg
    from .. import db

    try:
        with db.tx() as conn:
            place = _kept(conn, PLACE_KEY, *_whose(c))
            sure = _surely_outside(cfg.get_state(conn, PLACE_KEY) or {})
    except Exception:
        return "unknown", False
    return (place, sure) if place in ("lan", "outside") else ("unknown", False)


def reader_place(c) -> str:
    """Where your own model (analysis.models.local, through the model gateway) runs: lan, outside, or unknown.
    Read from the gateway where this process holds its key, otherwise from the worker's record (#102). Remembered
    for PLACE_SECONDS."""
    from .. import config as cfg

    key = _whose(c)
    with _PLACE_LOCK:
        hit = _PLACE.get(key)
        if hit and time.monotonic() - hit[1] < PLACE_SECONDS:
            return hit[0]
    sure = True  # whether one that is outside surely is (reader_surely_outside)
    # Without the gateway's key (the web app) the gateway would only answer 401, once a minute in its log, so go straight
    # to the worker's record. The worker asks with the key, or the default one without it.
    if gateway_outside(c):
        place = "outside"
    else:
        said = _reader_by_gateway(c, key[1]) if cfg.read_secret("litellm_master_key", required=False) else None
        if said == "lan" and gateway_place(c) != "lan":
            said = "unknown"
        place, sure = "outside" if said == "unlisted" else said, said != "unlisted"
        if place in (None, "unknown"):  # as record_place has it
            before, before_sure = _recorded_place(c)
            if place is None or before == "outside":
                place, sure = before, before_sure
        place = place if place in ("lan", "outside") else "unknown"
    with _PLACE_LOCK:
        _PLACE[key] = (place, time.monotonic(), sure)
    return place


def record_reader(conn, c) -> dict | None:
    """The worker's part (#457): record which model the gateway has behind your own model's name, for the web app and the
    MCP server. None, and nothing written, when the gateway doesn't say: the last record then ages out."""
    from .. import config as cfg

    now, seen = _ask_reader(conn, c)
    if now is None:
        return None
    base, alias = _whose(c)
    said = {"base_url": base, "alias": alias, **now}
    old = cfg.get_state(conn, READER_KEY) or {}
    if seen is not None and (seen, now["revision"]) == (old.get("seen"), old.get("revision")):
        return now  # the server gave no revision this time: what it said before gets no new time, and ages out (#511)
    if {k: old.get(k) for k in said} != said or time.time() - float(old.get("at") or 0) >= RECORD_REFRESH_SECONDS:
        cfg.set_state(conn, READER_KEY, {**said, "at": time.time(), "seen": seen})
    return now


def _ask_reader(conn, c) -> tuple[dict | None, float | None]:
    """What reader_model tells, asked now, and when the model server last gave that revision. A server that doesn't give
    it, as while it is busy, is taken to have the one it gave last, but only for RECORD_MAX_SECONDS."""
    from .. import config as cfg
    from .. import runs

    base, alias = _whose(c)
    routes = runs.litellm_routes(c)
    try:
        served = runs.model_server_models(c)
    except ValueError:  # a kind of server it doesn't know
        served = None
    model, revision = runs.model_behind(routes, served, alias, runs.server_id(c, alias))
    if model is None:
        return None, None
    # a hash, as an address can hold a key
    route = hashlib.sha256(json.dumps(sorted([str(r.get(k) or "") for k in ("provider", "api_base", "base_url")]
                                             for r in routes if r.get("alias") == alias)).encode()).hexdigest()[:12]
    now, seen = {"model": model, "route": route, "revision": revision}, time.time()
    if revision is None:
        old, seen = cfg.get_state(conn, READER_KEY) or {}, None
        if ({"base_url": base, "alias": alias, "model": model, "route": route}.items() <= old.items()
                and 0 <= time.time() - float(old.get("seen") or 0) <= RECORD_MAX_SECONDS):
            now["revision"], seen = old.get("revision"), old["seen"]
    return now, seen


def reader_model(c) -> dict | None:
    """What is behind your own model's name (analysis.models.local): {"model", "route" (a hash of where the gateway sends
    it), "revision" (of the weights, None when the model server doesn't say)}. None when that can't be told now. Read as
    reader_place reads the place, and remembered as long."""
    from .. import config as cfg
    from .. import db

    key = _whose(c)
    with _PLACE_LOCK:
        hit = _READER.get(key)
        if hit and time.monotonic() - hit[1] < PLACE_SECONDS:
            return hit[0]
    now = None
    try:
        with db.tx() as conn:
            if cfg.read_secret("litellm_master_key", required=False):
                now, _seen = _ask_reader(conn, c)
            rec = cfg.get_state(conn, READER_KEY) or {}
        if now is None and (rec.get("base_url"), rec.get("alias")) == key \
                and 0 <= time.time() - float(rec.get("at") or 0) <= RECORD_MAX_SECONDS:
            now = {k: rec.get(k) for k in ("model", "route", "revision")}
    except Exception:
        now = None
    with _PLACE_LOCK:
        _READER[key] = (now, time.monotonic())
    return now


def reader_on_network(c) -> bool:
    """Whether your own model may read names. One whose place isn't known may not (#464)."""
    return reader_place(c) == "lan"


def reader_outside(c) -> bool:
    """For what the pages say, and never for what is sent: reader_on_network decides that."""
    return reader_place(c) == "outside"


def reader_surely_outside(c) -> bool:
    """Whether the gateway says that your own model is outside, rather than not saying where it is. Only for which
    summaries count as current (llm_jobs.current_models), and never for what is sent."""
    if not reader_outside(c):
        return False
    with _PLACE_LOCK:
        hit = _PLACE.get(_whose(c))
    return hit is None or hit[2]


def why_stand_ins(c) -> str:
    """Why your own model reads stand-ins whatever the setting says, in words for the middle of a sentence."""
    return "your own model counts as outside your network" if reader_outside(c) else \
        "the app can't tell where your own model runs"


_NOT_FOUND: dict[str, float] = {}  # a gateway's address that couldn't be looked up, and until when that is taken as known
NOT_FOUND_SECONDS = 60


def _gateway_said_outside(c) -> bool:
    """gateway_outside, for what a page says and never for what is sent: a name that can't be looked up takes seconds each
    time, as while the gateway is stopped, so that is remembered for a minute (#161)."""
    url = str(os.environ.get("LLM_BASE_URL") or c.get("llm.base_url") or "")
    if time.monotonic() < _NOT_FOUND.get(url, 0):
        return False
    place = gateway_place(c)
    _NOT_FOUND.clear()
    if place == "unknown":
        _NOT_FOUND[url] = time.monotonic() + NOT_FOUND_SECONDS
    return place == "outside"


def were_outside(conn, c) -> str | None:
    """did when your own model runs at an outside address or did once, or the embedding model read text at one (#403).
    may while your own model is only treated as outside, because the gateway doesn't say where it runs. And when its place
    isn't known, or once wasn't (MAYBE_OUTSIDE_KEY), and it wrote something from real names: until that model is found on
    your network. And the same for the embedding model, by what was embedded before #408 (#572). Without any record nobody
    has looked yet, as in the demo. Or None."""
    from .. import config as cfg

    if os.environ.get("TEALEAVES_DEMO") == "1":  # no model there, and looking for its gateway takes seconds
        return None
    if cfg.get_state(conn, WAS_OUTSIDE_KEY) or _surely_outside(cfg.get_state(conn, PLACE_KEY) or {}) or _gateway_said_outside(c):
        return "did"
    return "may" if may_have_read(conn, c) else None


def may_have_read(conn, c) -> list[str]:
    """Which models may have read names at an outside address: own, your own model, and search, the embedding model."""
    from .. import config as cfg

    if os.environ.get("TEALEAVES_DEMO") == "1":
        return []
    rec = cfg.get_state(conn, PLACE_KEY) or {}
    own = rec.get("place") in OUTSIDE or bool(cfg.get_state(conn, MAYBE_OUTSIDE_KEY))
    if not own:
        place = reader_place(c)
        own = place == "outside" or (place == "unknown" and bool(rec) and _may_have_read_names(conn, rec, _whose(c)[1]))
    # By the note alone, which the worker makes as it looks: most often it finds the model at home a moment after an update
    return ["own"] * own + ["search"] * bool(cfg.get_state(conn, SEARCH_MAYBE_KEY))


def names_ready(conn, c) -> bool:
    """Whether what finds names can read a text now: Presidio in this process, the names service, and the names of people you forgot. One that is
    switched off doesn't count."""
    from . import names

    if PROCESS in _presidio_check(conn, c).get("where", ()) or _forgotten_names(conn):
        return False
    if _name_model_check(conn, c)[0]["state"] in ("outside", "down"):
        return False
    detector = names.for_anonymiser(c)
    return detector is None or detector.reads()


def note_unchecked(conn) -> None:
    """Your own model isn't known to be on your network, and the names service can't read a text for it, so its jobs wait (#467)."""
    from .. import config as cfg

    cfg.set_state(conn, UNCHECKED_KEY, time.time())


def unchecked(conn) -> bool:
    from .. import config as cfg

    return cfg.get_state(conn, UNCHECKED_KEY) is not None


def clear_unchecked(conn, c) -> None:
    """The worker's part, once a minute: those jobs go on once the service answers or your own model is on your
    network."""
    if unchecked(conn) and (reader_on_network(c) or names_ready(conn, c)):
        conn.execute("DELETE FROM settings WHERE key = %s", (f"state.{UNCHECKED_KEY}",))


# ---------------------------------------------------------------- models that read names (#408)

WHY = {"gateway": "the model gateway, which passes text on to the model {}, is at an address outside your network",
       "outside": "the model {} runs at an address outside your network",
       "gateway_unknown": "the address of the model gateway, which passes text on to the model {}, can't be looked up "
                          "from here, so it may be outside your network",
       "unlisted": "the model gateway doesn't say where the model {} runs, or has a stored credential or fallbacks for it "
                   "that can send text elsewhere",
       "unknown": "the address of the model {} can't be looked up from here, so it may be outside your network"}


def network_place(c, alias: str, timeout: float = 3) -> str:
    """Where a model that would read names runs, asked of the gateway now: lan, outside, gateway (the gateway itself is
    outside), gateway_unknown (it answers, but its own address can't be looked up here, as behind a proxy), unlisted (it
    gives no address, or none that can be read) or unknown (it gives an address that can't be looked up here).
    ModelServerDown when the gateway doesn't answer in timeout seconds."""
    import httpx

    from .. import runs
    from ..llm import ModelServerDown

    if gateway_outside(c):
        return "gateway"
    try:
        routes = runs.read_routes(c, timeout=timeout)
    except httpx.HTTPStatusError as e:
        if _may_say_soon(e):
            raise ModelServerDown(f"the model gateway isn't answering ({e.response.status_code})", gateway=True) from e
        return "unlisted"
    except httpx.HTTPError as e:
        raise ModelServerDown(f"the model gateway isn't answering: {type(e).__name__}", gateway=True) from e
    except Exception:  # an answer that isn't a list of models
        return "unlisted"
    if (at := gateway_place(c)) != "lan":  # looked up after it answered, so a gateway that was starting is there by now
        return "gateway" if at == "outside" else "gateway_unknown"
    if not any(r.get("alias") == alias for r in routes or []):
        return "unlisted"
    return _place_from_routes(routes, alias)


def require_on_network(c, alias: str, timeout: float = 3) -> None:
    """Return only when the model gateway says that alias runs on your network, asked now and never remembered, as a
    changed address must hold from the next call on. NotOnYourNetwork otherwise. For what may pass by itself the job
    waits, as it does for any model that can't be reached: PlaceUnknown when an address can't be looked up now, and
    ModelServerDown when the gateway doesn't answer."""
    from ..llm import NotOnYourNetwork, PlaceUnknown

    if (place := network_place(c, alias, timeout)) != "lan":
        raise (PlaceUnknown if place in ("unknown", "gateway_unknown") else NotOnYourNetwork)(
            "nothing was sent, because " + WHY[place].format(alias))


def record_embedding(conn, c) -> str | None:
    """The worker's part (#408): record where the embedding model runs, for the pages. None, and nothing written, when
    the gateway doesn't answer. It gets more time while something waits for the answer (note_skipped), or a gateway that is
    always slow would hold that for good though the model can be used (#565). And while the answer would end that the model
    may have read names (#572)."""
    from .. import config as cfg
    from ..llm import ModelServerDown, ROUTES_TIMEOUT, embed_alias

    alias = embed_alias(c)
    try:
        place = network_place(c, alias, ROUTES_TIMEOUT if cfg.get_state(conn, SKIPPED_KEY) or cfg.get_state(
            conn, SEARCH_MAYBE_KEY) or _embedded_before(conn, cfg.get_state(conn, EMBED_KEY) or {}) else 3)
    except ModelServerDown:
        if _embedding_unknown(conn, c):
            _note_maybe_outside(conn, EMBED_KEY, cfg.get_state(conn, EMBED_KEY) or {}, alias)
        return None
    _keep(conn, EMBED_KEY, place, _whose(c)[0], alias)
    return place


def note_skipped(conn) -> None:
    """A job kept summaries or topic names from the embedding model: the worker does that part again once it may. The
    time makes each note a new one, so that none is taken away with an earlier one (worker._pass)."""
    from .. import config as cfg

    cfg.set_state(conn, SKIPPED_KEY, time.time())


def embedding_refused(conn, c) -> str | None:
    """Why the pages say that nothing is sent to the embedding model, from the worker's record: gateway,
    gateway_unknown, outside, unlisted or unknown, as network_place says it, or None. None too without a current record, as before the worker has
    looked: each call looks for itself."""
    from ..llm import embed_alias

    place = _kept(conn, EMBED_KEY, _whose(c)[0], embed_alias(c))
    return place if place in WHY else None


def _forget_place() -> None:
    with _PLACE_LOCK:
        _PLACE.clear()
        _READER.clear()
        _LISTED.clear()


def archive_problem(conn, model: dict) -> str | None:
    """Why no held-out figure of this model (names.identity) can count here (#231): other_archive when it was trained
    on another archive, unknown_archive when its weights don't say on which. The people a trained model held out are
    picked by their ids, and after a wipe the same ids are other people. None when it was trained on this one, and
    for a ready-made one, which was trained on none."""
    from .. import config as cfg
    from .names import READY_MADE

    if model.get("kind") in READY_MADE:
        return None
    if not model.get("archive_id"):
        return "unknown_archive"
    return None if model["archive_id"] == cfg.get_state(conn, "archive_id") else "other_archive"


# The checks beside contacts' names, the patterns, Presidio and the name model that the figure behind this gate counts:
# the extra check, and the capitalised words that could be a name. The measurements clean text with these
# (anonymiser-eval --archive and names-train --groups), and so does everything that the gate lets out
# (Anonymiser.pseudonymise with every_check), so neither can have a check that the other doesn't (#453).
EVERY_CHECK = {"sweep": True, "caps": True}
ALL_OF_THEM = frozenset({"name_model", "extra_check"})  # those of them that can be switched off


def without_own_model(c) -> bool:
    """Whether what leaves goes without the extra check, which needs a model of your own (#8)."""
    from .. import config as cfg

    return cfg.without_own_model(c)


def every_check(c) -> dict[str, bool]:
    """EVERY_CHECK, or what stands for it without a model of your own (without_own_model): the same without the extra check."""
    return {**EVERY_CHECK, "sweep": EVERY_CHECK["sweep"] and not without_own_model(c)}


def all_of_them(c) -> frozenset[str]:
    """ALL_OF_THEM here. With these on, a text on "My own decision" gets every check that is measured."""
    return ALL_OF_THEM - {"extra_check"} if without_own_model(c) else ALL_OF_THEM


def left_on(c, way: str) -> frozenset[str]:
    """Which of the checks that can be switched off are on: those that a text needs on the level "My own decision" (level.py). The
    extra check has a switch of its own for connected apps, for their figures; either of the two has it read their text. Neither counts
    where there is no model of your own to make it (without_own_model)."""
    return frozenset(key for key, on in (("presidio", c.get("anonymiser.presidio", True)),
                                         ("name_model", c.get("anonymiser.name_model.enabled")),
                                         ("extra_check", not without_own_model(c) and (
                                             c.get("anonymiser.llm_sweep") or way == "apps" and c.get("anonymiser.llm_sweep_mcp")))) if on)


def passes(c) -> dict:
    """The settings of the passes beside the name model that change what they catch. Every measurement is kept with
    them, and counts only while they are the same (#316, #337)."""
    from .anonymiser import locale_for

    settings = {"presidio": bool(c.get("anonymiser.presidio", True)), "regions": list(locale_for(c).regions)}
    if without_own_model(c):
        return {**settings, "without_own_model": True}
    return {**settings,
            # which model answers the extra check, at the address LLM uses; what the name stands for is in made_with
            "extra_check": [os.environ.get("LLM_BASE_URL") or _whose(c)[0], _whose(c)[1]]}


UNKNOWN_READER = ("note: which model answers for your own model can't be told now, as the model gateway doesn't answer or "
                  "doesn't say, so this figure won't open the privacy gate")

UNKNOWN_READER_LEFT_OUT = ("note: LLM_READER=none says that you have no model of your own to make the extra check, so this figure won't "
                           "open the privacy gate. Say under Settings, Sharing, that the checks go without it, and run this again")


def made_with(c, fresh: bool = False) -> dict:
    """What finds names beside the name model, whose own identity is kept apart: the model behind your own model's name, and
    the versions of Presidio, spaCy and its models. Kept with every measurement, which counts only while they are the
    same (#457). Without a model of your own no reader had a part in it. fresh: ask the gateway again."""
    from .anonymiser import detector_versions

    if fresh:
        _forget_place()
    return {"reader": None if without_own_model(c) else reader_model(c), "parts": detector_versions() if c.get("anonymiser.presidio", True) else {}}


def _made_with_others(measured, now: dict, place: str, without: bool = False) -> str | None:
    """Why a measurement made with these doesn't count now, or None when it does. The model behind your own model's name
    is compared only while it is on your network, as the gate says why it is shut otherwise, and not without one."""
    if not isinstance(measured, dict) or not (measured.get("reader") or without):
        return "unknown_models"
    if without:
        return None if measured.get("parts") == now["parts"] else "other_versions"
    then, reader = measured["reader"], now["reader"]
    if place == "lan" and then != reader:
        if not reader:
            return "unknown_reader"
        if {**then, "revision": None} != {**reader, "revision": None}:
            return "other_reader"
        # the same name at the same place: whether the weights are, only both revisions can tell
        return "unknown_models" if not then.get("revision") else "other_reader" if reader["revision"] else "unknown_reader"
    return None if measured.get("parts") == now["parts"] else "other_versions"


def _recall_check(conn, c, serving: dict | None = None, place: str = "lan") -> dict:
    """The last anonymiser-eval --archive measurement against the gate's bar. For a trained model only the people it
    held out of training count, as it learned the others' names; GLiNER saw none of them, so all count. serving is
    what the names service says it runs now: a measurement of another model, threshold or training doesn't count.
    For weights trained on another archive, or on one they don't name, there is no figure at all, whatever was
    measured (archive_problem). Weights trained with names-train --groups learned everyone's names, so only the
    figure from that training counts (#316). Any figure counts only while the other passes' settings are the same, and only for
    the way it was made: with the extra check, or without a model of your own (#8)."""
    from .. import config as cfg
    from . import names, names_train

    need = float(c.get("anonymiser.gate.min_recall") or 0.95)
    least = int(c.get("anonymiser.gate.min_mentions") or 100)
    days = int(c.get("anonymiser.gate.max_age_days") or 30)
    r = cfg.get_state(conn, "anonymiser_archive_recall") or {}
    check = {"key": "recall", "ok": False, "need": need}
    model = r.get("model")
    running = serving if serving is not None else model  # the service isn't answering: the model measured last
    if isinstance(running, dict) and (problem := archive_problem(conn, running)):
        return {**check, "state": problem}
    groups = running.get("groups") if isinstance(running, dict) else None
    if isinstance(running, dict) and running.get("kind") == "trained" and not groups \
            and names_train.load_unseen(conn, running.get("trained_at")) is None:
        return {**check, "state": "unknown_names"}  # said before any measurement, as none can help (#337)
    if groups:
        r = cfg.get_state(conn, GROUPS_KEY) or {}
        model = r.get("model")
        check["groups"] = groups
    without = without_own_model(c)
    if bool(r.get("sweep")) == without or not isinstance(model, dict) or not (groups or "missed_with_model_caps" in r):
        return {**check, "state": "not_measured_without" if without else "not_measured"}
    at = datetime.fromtimestamp(float(r.get("at") or 0), timezone.utc)
    age = (datetime.now(timezone.utc) - at).days
    held_out = bool(groups) or model.get("kind") == "trained"
    if held_out:
        mentions = int(r.get("held_out_mentions") or 0)
        recall = 1 - int(r.get("held_out_missed") or 0) / mentions if mentions else 0.0
        lower_recall = None
    else:
        mentions = int(r.get("mentions") or 0)
        recall = 1 - int(r["missed_with_model_caps"]) / mentions if mentions else 0.0
        lower = mentions - int(r.get("capitalised") or 0)
        lower_recall = 1 - int(r.get("missed_with_model_caps_lower") or 0) / lower if lower else None
    check.update(recall=recall, mentions=mentions, at=at, lower_recall=lower_recall, held_out=held_out,
                 measured=f"{model.get('kind')}, {model.get('model')}")
    if serving is not None and any(model.get(k) != serving.get(k) for k in names.IDENTITY_KEYS):
        return {**check, "state": "other_model"}
    if r.get("passes") != passes(c):
        return {**check, "state": "other_settings"}
    now = made_with(c)
    if others := _made_with_others(r.get("made_with"), now, place, without):
        return {**check, "state": others}
    check["no_revision"] = bool(now["reader"]) and not now["reader"].get("revision")
    if held_out and r.get("held_out_mentions") is None:
        return {**check, "state": "unknown_names"}
    if mentions < least:
        return {**check, "state": "too_few", "least": least}
    if age > days:
        return {**check, "state": "old", "days": days}
    return {**check, "ok": recall >= need, "state": "ok" if recall >= need else "low"}


def forgotten_since(conn, serving: dict | None) -> int:
    """How many people were forgotten after the serving model was trained (#255): a trained model still holds what it
    learned from their names until it is trained again. 0 for GLiNER, which learned nothing from the archive."""
    if not serving or serving.get("kind") != "trained" or not serving.get("trained_at"):
        return 0
    try:
        trained = datetime.fromisoformat(str(serving["trained_at"]))
    except ValueError:
        return 0
    if trained.tzinfo is None:
        trained = trained.replace(tzinfo=timezone.utc)
    return conn.execute("SELECT count(*) FROM persons WHERE forgotten_at > %s", (trained,)).fetchone()[0]


# ---------------------------------------------------------------- the name finder (#454)

PRESIDIO_KEY = "presidio_down."  # in app state, with the process it doesn't work in: since when, and why
PRESIDIO_AGAIN_SECONDS = 300     # that process tries it again this often
PRESIDIO_MAX_SECONDS = 900       # after this long without a word from it, the record doesn't count: it has stopped
PROCESSES = {"worker": "worker", "mcp": "MCP server", "other": "command that was run"}
PROCESS = "other"                # which of them this one is, set as it starts
RUN = uuid.uuid4().hex           # tells a record of this run from one made before a restart


def note_presidio(conn, c, down: str | None) -> None:
    """Keep that Presidio didn't work here for a text that would leave (why, without any of the text), or that it did.
    Only the process that reads the text knows, and the Requests page is another; each has a record of its own. Written
    in a transaction of its own: after a failure the caller's work is undone, and after a success it can go on for
    minutes with the row locked."""
    from .. import config as cfg
    from .. import db

    key = PRESIDIO_KEY + PROCESS
    if not c.get("anonymiser.presidio", True) or not (down or cfg.get_state(conn, key)):
        return
    with db.tx() as own:
        cfg.set_state(own, key, {"at": time.time(), "run": RUN, "why": down} if down else None)


def presidio_noted(conn) -> bool:
    """Whether there is a record that Presidio doesn't work in this process."""
    from .. import config as cfg

    return bool(cfg.get_state(conn, PRESIDIO_KEY + PROCESS))


def try_presidio(conn, c) -> None:
    """For the worker and the MCP server, now and then: where it didn't work, try it again, so that what waits for it goes
    on once it does. A record from before a restart is tried at once."""
    from .. import config as cfg
    from .anonymiser import presidio_works

    rec = cfg.get_state(conn, PRESIDIO_KEY + PROCESS)
    if rec and c.get("anonymiser.presidio", True) \
            and (rec.get("run") != RUN or time.time() - rec["at"] >= PRESIDIO_AGAIN_SECONDS):
        note_presidio(conn, c, None if presidio_works() else rec["why"])


def _presidio_check(conn, c) -> dict:
    """Off is no failure: the measurement counts only while the setting is what it was then (passes)."""
    from .. import config as cfg

    if not c.get("anonymiser.presidio", True):
        return {"key": "presidio", "ok": True, "state": "off"}
    recs = {p: cfg.get_state(conn, PRESIDIO_KEY + p) for p in PROCESSES}
    down = [p for p, rec in recs.items() if rec and time.time() - rec["at"] <= PRESIDIO_MAX_SECONDS]
    return {"key": "presidio", "ok": not down, "state": "down" if down else "ok", "where": down}


def _name_model_check(conn, c) -> tuple[dict, dict | None]:
    """(the check, what the names service says it serves, or None when it is off or not answering). A model trained
    before someone was forgotten still passes, as it answers with offsets only, but the check counts them so
    The Requests page can ask for it to be trained again."""
    from . import names

    detector = names.for_anonymiser(c)
    if detector is None:
        return {"key": "name_model", "ok": False, "state": "off"}, None
    if address_place(detector.url) == "outside":
        return {"key": "name_model", "ok": False, "state": "outside"}, None
    h = detector.health()
    if not h.get("ok"):
        return {"key": "name_model", "ok": False, "state": "down"}, None
    return {"key": "name_model", "ok": True, "state": "ok", "model": f"{h.get('kind')}, {h.get('model')}",
            "forgotten_since": forgotten_since(conn, h)}, h


def _extra_check(conn, c, place: str) -> dict:
    from .. import health

    if not c.get("anonymiser.llm_sweep"):
        return {"key": "extra_check", "ok": False, "state": "off"}
    if place != "lan":  # the words for it cover an address that isn't known
        return {"key": "extra_check", "ok": False, "state": "outside"}
    if health.state(conn)["down_since"] or health.missing(conn, c.get("analysis.models.local") or "local-reader"):
        return {"key": "extra_check", "ok": False, "state": "down"}
    return {"key": "extra_check", "ok": True, "state": "ok"}


def _own_names(c) -> list[str]:
    """The gateway's names for a reading model of your own."""
    from .. import models

    return sorted({"local-reader", models.COMPARISON, _whose(c)[1]})


def _lists_one(conn, c, routes: list[dict]) -> bool:
    """Whether a request for a reading model of your own would be answered by one of these, wherever it goes. docker-compose.yml always
    has a line for the second one: that is none while nobody chose it and its server isn't known to have it."""
    from .. import models

    for r in routes:
        alias = str(r.get("alias") or "")
        if not any(name == alias or "*" in alias and fnmatchcase(name, alias) for name in _own_names(c)):
            continue
        if (alias == models.COMPARISON != _whose(c)[1] and not any((os.environ.get(line) or "").strip()
                                                                         for line in ("LLM_READER_ALT", "LLM_READER_ALT_API_BASE"))
                and r.get("model") == models.LINES[alias][1] and not r.get("credential") and not r.get("also")
                and models.recorded(conn).get(alias, {}).get("has") is not True):
            continue
        return True
    return False


def _ask_listed(conn, c) -> str | None:
    """ok when the gateway answers with a list that has none (_lists_one), here when it has one, and unknown for an answer that is no
    list. None when it doesn't answer, so that the last record still counts for a while."""
    import httpx

    from .. import runs

    try:
        routes = runs.read_routes(c)
    except httpx.HTTPStatusError as e:
        return None if _may_say_soon(e) else "unknown"
    except ValueError:
        return "unknown"
    except Exception:
        return None
    return "unknown" if routes is None else "here" if _lists_one(conn, c, routes) else "ok"


def record_listed(conn, c) -> None:
    """The worker's part: what _ask_listed says, for the web app and for when the gateway doesn't answer."""
    from .. import config as cfg

    if not cfg.reader_left_out() or (now := _ask_listed(conn, c)) is None:
        return
    said, old = {"listed": now, "base_url": _whose(c)[0], "names": _own_names(c)}, cfg.get_state(conn, LISTED_KEY) or {}
    if {k: old.get(k) for k in said} != said or time.time() - float(old.get("at") or 0) >= RECORD_REFRESH_SECONDS:
        cfg.set_state(conn, LISTED_KEY, {**said, "at": time.time()})


def own_model_listed(conn, c) -> str:
    """ok, here or unknown, as _ask_listed has it: asked now where this process holds the gateway's key, and otherwise, or while it
    doesn't answer, by the worker's record, which counts for RECORD_MAX_SECONDS and no longer."""
    from .. import config as cfg

    key = (_whose(c)[0], *_own_names(c))
    if cfg.read_secret("litellm_master_key", required=False):
        with _PLACE_LOCK:
            hit = _LISTED.get(key)
        if not hit or time.monotonic() - hit[1] >= PLACE_SECONDS:
            hit = (_ask_listed(conn, c), time.monotonic())
            with _PLACE_LOCK:
                _LISTED[key] = hit
        if hit[0] is not None:
            return hit[0]
    rec = cfg.get_state(conn, LISTED_KEY) or {}
    if (rec.get("base_url"), *(rec.get("names") or ())) != key or not 0 <= time.time() - float(rec.get("at") or 0) <= RECORD_MAX_SECONDS:
        return "unknown"
    return rec["listed"] if rec.get("listed") in ("ok", "here") else "unknown"


def _no_own_model(conn, c) -> dict:
    """In place of the two checks that need a model of your own. One that the gateway lists could make the extra check, whatever
    LLM_READER says: text waits until it does, or until the gateway says that there is none."""
    state = own_model_listed(conn, c)
    return {"key": "no_own_model", "ok": state == "ok", "state": state}


def _forgotten_names(conn) -> list[dict]:
    """A check only while it fails: names of people you forgot can't be looked for without the key that they need (#598)."""
    from . import id_key

    return [{"key": "forgotten_names", "ok": False, "state": "other_key"}] if id_key.names_wait_for(conn) else []


def status(conn, c) -> dict:
    """{"open": every check passes, "checks": [{"key", "ok", "state", ...}]} in the order the Privacy checks page shows."""
    place = reader_place(c)
    model_check, serving = _name_model_check(conn, c)
    own = [_no_own_model(conn, c)] if without_own_model(c) else [
        _extra_check(conn, c, place), {"key": "reader", "ok": place == "lan", "state": place}]
    checks = [_recall_check(conn, c, serving, place), _presidio_check(conn, c), model_check, *own, *_forgotten_names(conn)]
    return {"open": all(ch["ok"] for ch in checks), "checks": checks}


REASONS = {
    ("recall", "not_measured"): "names caught on your own chats haven't been measured with the extra check and "
                                "the name model",
    ("recall", "not_measured_without"): "names caught on your own chats haven't been measured without a model of your own",
    ("recall", "other_model"): "names caught on your own chats were measured with another name model than the one "
                               "running now",
    ("recall", "other_archive"): "the name model was trained on another archive, so how many names it catches on your "
                                 "own chats can't be measured",
    ("recall", "unknown_archive"): "it isn't known which archive the name model was trained on, so how many names it "
                                   "catches on your own chats can't be measured",
    ("recall", "other_settings"): "names caught on your own chats were measured with other settings than the ones "
                                  "in use now",
    ("recall", "unknown_models"): "it isn't known which models the names caught on your own chats were measured with",
    ("recall", "unknown_reader"): "which model answers for your own model couldn't be checked",
    ("recall", "other_reader"): "names caught on your own chats were measured while your own model was another one",
    ("recall", "other_versions"): "names caught on your own chats were measured with other versions of what finds names",
    ("recall", "unknown_names"): "it isn't known which names the name model never saw, so how many it catches on your "
                                 "own chats can't be measured",
    ("recall", "too_few"): "the measurement on your own chats read too few names",
    ("recall", "old"): "the measurement on your own chats is out of date",
    ("recall", "low"): "too few names were caught on your own chats",
    ("presidio", "down"): "the name finder (Presidio) isn't working",
    ("name_model", "off"): "the name model is off",
    ("name_model", "down"): "the name model isn't answering",
    ("name_model", "outside"): "the names service is at an address outside your network, so it is sent nothing",
    ("extra_check", "off"): "the extra check is off",
    ("extra_check", "outside"): "your own model is at an outside address, or its address isn't known, so the "
                                "extra check doesn't run",
    ("extra_check", "down"): "your model isn't answering, so the extra check can't run",
    ("reader", "outside"): "your own model is at an outside address, or the model gateway doesn't list it or doesn't "
                           "show its address",
    ("reader", "unknown"): "where your own model runs couldn't be checked",
    ("no_own_model", "here"): "the checks are set to go without a model of your own, and the model gateway lists one",
    ("no_own_model", "unknown"): "whether the model gateway lists a model of your own couldn't be checked",
    ("forgotten_names", "other_key"): "the names of people you forgot can't be looked for with the pseudonym.key that is here",
}


NO_MODEL = "no language model is set up, so the extra check can't run"
LEFT_OUT = "the extra check needs a model of your own, and Settings doesn't say yet to go without it"


def reasons(st: dict, model: bool = True) -> list[str]:
    """Why the gate is shut, in words with no names or numbers from the chats. model: False on an install that has none
    (models.has_reader), where it isn't at an outside address either (#587). One that says it has none in LLM_READER is told what
    it can do (#8). It changes these words only, and never st."""
    from .. import config as cfg

    left_out = cfg.reader_left_out()
    return list(dict.fromkeys(
        LEFT_OUT if left_out and ch["key"] in ("extra_check", "reader") else
        NO_MODEL if not model and ch["key"] in ("extra_check", "reader") and ch["state"] != "off" else REASONS[(ch["key"], ch["state"])]
        for ch in st["checks"] if not ch["ok"]))
