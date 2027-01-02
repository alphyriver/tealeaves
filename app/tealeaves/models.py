"""Which model does what, for the Models page in Settings (#391).

The app asks the model gateway for a name (local-reader), and the gateway's own config says which model that is. The web
app holds no key for the gateway, so the worker records what it routes each name to (record), next to where your own
model runs (privacy/gate.py). The page reads that record, the configuration, and what the jobs last did. It changes
nothing: models are set in files, and each role names the line and the command that change it.
"""
from __future__ import annotations

import hashlib
import os
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlsplit

from . import config as cfg, health, jobs, model_download, model_errors, outside_key, rebuild, runs
from .analysis import retrieval
from .privacy import gate, level

KEY = "models"             # the worker's record, in app state
BUNDLED = "bundled"        # get_it's word for the Ollama of the compose files, which a command here can reach
DOWN = "down"              # the record's word for a model whose server didn't answer
SERVER_SECONDS = 300       # how often the worker asks the model server which models it has
GATEWAY_TIMEOUT = 600      # seconds the gateway waits for an answer as shipped (request_timeout in its config)
TIMEOUT_LINE = "LLM_REQUEST_TIMEOUT"
COMPARISON = "local-reader-alt"  # the gateway's name for the second reader, asked for only by model-bakeoff

# The gateway's names, the .env line that says which model each one is, and the model as shipped (docker-compose.yml).
LINES = {
    "local-reader": ("LLM_READER", "ollama_chat/qwen2.5:14b"),
    COMPARISON: ("LLM_READER_ALT", "ollama_chat/qwen3:14b"),
    "local-embed": ("LLM_EMBED", "ollama/bge-m3"),
    "outside-reader": ("LLM_OUTSIDE", "anthropic/claude-sonnet-5-5"),
}
COMMAND = "docker compose up -d"  # makes a new container of each service whose settings changed, the gateway too

STATES = {"ready": "Ready", "off": "Turned off", "unset": "Not set up", "failing": "Failing",
          "restart": "Waiting for a restart", "downloading": "Downloading", "unknown": "Not known yet"}


@dataclass
class Role:
    """One row of the page. state is a key of STATES; line and file are where the model is set, commands what applies a
    change, and effect what a change does to results already made."""
    id: str
    title: str
    purpose: str
    model: str = ""
    where: str = ""
    state: str = "ready"
    note: str = ""
    last: datetime | None = None
    never: str = "Not used yet"
    source: str = ""
    lead: str = "To change it, put"
    choose: bool = True   # whether the line takes a model of your choice
    more: tuple[str, str] | None = None   # another line, and the words before it
    file: str = ""
    line: str = ""
    commands: list[str] = field(default_factory=list)
    effect: str = ""
    test: dict | None = None   # its last test (model_test.py), when that was of this model
    testing: bool = False
    can_test: bool = False

    @property
    def words(self) -> str:
        return STATES[self.state]

    def set_in(self, place: dict) -> None:
        """Take over source, file, line and commands from _gateway_line or _config_line."""
        for name, value in place.items():
            setattr(self, name, value)


# ---------------------------------------------------------------- the worker's record

def record(conn, c) -> None:
    """The worker's part: keep what the gateway routes each name to, where that runs, and whether the model server has
    it. Written when that changes, or when the record gets old, so the page can tell a current one."""
    if (routes := runs.litellm_routes(c)) is None:
        return
    mine = described(c, routes)
    old = cfg.get_state(conn, KEY) or {}
    age = time.time() - float(old.get("at") or 0)
    known = old.get("routes") or []
    looks_for = [a for a in _local(c) if health.missing(conn, a)]
    if ([{k: v for k, v in r.items() if k != "has"} for r in known] == mine and age < SERVER_SECONDS and not looks_for
            and all(r.get("has") in (True, None) for r in known)):  # one that is missing may be there by now
        return
    try:
        kind, url = runs.model_server(c)
    except ValueError:  # llm.model_server.kind isn't one: what it has isn't known, and the worker's pass goes on
        kind, url = "none", ""
    ids, served = c.get("llm.model_server.ids") or {}, _served(lambda: runs.read_model_server(c)) if url else None
    beside = url.split("/")[2:3] != runs.BUNDLED_OLLAMA.split("/")[2:3] and any(r["bundled"] for r in mine)
    bundled = _served(lambda: {"kind": "ollama", "models": runs.bundled_models()}) if beside else None
    same = [{k: v for k, v in r.items() if k != "has"} for r in known] == mine
    for i, (r, route) in enumerate(zip(mine, routes)):
        own = beside and r["bundled"]   # the reader runs elsewhere, and this one on the bundled Ollama (#397)
        its, at = (bundled, runs.BUNDLED_OLLAMA) if own else (served, url)
        if its == BUSY:  # it is up, and what it had before still holds
            r["has"] = known[i].get("has") if same and known[i].get("has") != DOWN else None
        else:
            r["has"] = _has(its, at, route, None if own else ids.get(route.get("alias")))
    if known != mine or age >= gate.RECORD_REFRESH_SECONDS:
        cfg.set_state(conn, KEY, {"routes": mine, "server": kind, "at": time.time()})
    now = by_name(mine)
    for alias in looks_for:  # it is there, or another one is set in its place
        if (now.get(alias) or {}).get("has") is True or short(str((now.get(alias) or {}).get("model"))) != health.missing(conn, alias):
            health.found(conn, alias)
    if known != mine:
        health.forget_others(conn, {r["at"] for r in now.values() if r["at"]})


def _place(route: dict, gateway: str) -> str:
    """Where a route's model runs, for a text that goes through a gateway at that place: what it passes on has left your
    network when it is outside, and may have when nobody here can say where it is."""
    place = gate.route_place(route)
    return place if gateway == "lan" or place == "outside" else gateway if gateway == "outside" else "unknown"


def described(c, routes: list[dict]) -> list[dict]:
    """What the record keeps of each route: the gateway's name, the model, where it runs, server_mark, address_mark and
    whether that is the bundled Ollama."""
    at = gate.gateway_place(c)
    return [{"alias": r.get("alias"), "model": r.get("model"), "place": _place(r, at), "server": server_mark(r),
             "at": address_mark(r), "bundled": on_bundled(r), **{k: r[k] for k in ("key_given", "quiet_log") if k in r}} for r in routes]


def on_bundled(route: dict) -> bool:
    """Whether a route goes to the Ollama of the compose files, which each model can do or not (#397)."""
    return str(route.get("api_base") or "").rstrip("/") == runs.BUNDLED_OLLAMA


def server_mark(route: dict) -> str:
    """A short mark that changes with a route's address, which itself isn't kept."""
    return hashlib.sha256(f"{route.get('api_base') or ''} {route.get('base_url') or ''}".encode()).hexdigest()[:8]


def address_mark(route: dict) -> str:
    """A short mark that two routes share when one server answers for both, whatever path they have (config.same_server).
    "" when the gateway gives no address."""
    try:
        at = urlsplit(str(route.get("api_base") or route.get("base_url") or ""))
        return hashlib.sha256(f"{at.scheme} {at.hostname} {at.port}".encode()).hexdigest()[:8] if at.hostname else ""
    except ValueError:  # such as an IPv6 address with a bracket missing
        return ""


BUSY = "busy"


def _served(ask: Callable[[], dict | None]) -> dict | str | None:
    """The models of a model server, which ask reads: DOWN when nothing answers there, nor behind a proxy in front of it,
    BUSY when it took too long to say, as one that does one thing at a time may while it writes, and None when it won't
    say, as one that wants a key or keeps no list."""
    import httpx
    try:
        return ask()
    except httpx.HTTPStatusError as e:
        return DOWN if e.response.status_code in (502, 503, 504) else None
    except httpx.ConnectTimeout:
        return DOWN
    except httpx.TimeoutException:
        return BUSY
    except (httpx.NetworkError, httpx.RemoteProtocolError):
        return DOWN
    except Exception:
        return None


def same_server(url: str, route: dict) -> bool:
    """Whether a route goes to the model server the app knows (llm.model_server)."""
    return cfg.same_server(str(route.get("api_base") or ""), url)


def _has(served: dict | str | None, url: str, route: dict, own_id: str | None = None) -> bool | str | None:
    """Whether the model server lists the model a route goes to, under own_id (llm.model_server.ids) where that is set.
    DOWN when it didn't answer, and None when it isn't that server's, or it didn't say: one with a single model may list
    it under a name of its own and answer to any."""
    if served is None or not same_server(url, route):
        return None
    if served == DOWN:
        return DOWN
    name, there = str(own_id or str(route.get("model") or "").split("/", 1)[-1]), served["models"]
    if name in there or model_download._tag(name) in there:
        return True
    return None if served.get("kind") != "ollama" and len(there) == 1 else False


def listed(c, routes: list[dict]) -> bool | None:
    """Whether the model that routes, all of one name, lead to is on its server's list now. None when that isn't known: only
    the server the app knows and the bundled Ollama are asked, as only the gateway has another one's key."""
    try:
        _kind, url = runs.model_server(c)
    except ValueError:
        url = ""
    ids, found = c.get("llm.model_server.ids") or {}, []
    for route in routes:
        if on_bundled(route):
            got = _has(_served(lambda: {"kind": "ollama", "models": runs.bundled_models()}), runs.BUNDLED_OLLAMA, route)
        else:
            its = _served(lambda: runs.read_model_server(c)) if url and same_server(url, route) else None
            got = None if its == BUSY else _has(its, url, route, ids.get(route.get("alias")))
        found.append(None if got == DOWN else got)
    return False if False in found else None if None in found or not found else True


def recorded(conn) -> dict[str, dict]:
    """{gateway name: what the worker last recorded of its route}."""
    return _routes(conn)[0]


def _routes(conn) -> tuple[dict[str, dict], str, bool]:
    """({alias: its route}, the kind of model server, whether the record is current)."""
    rec = cfg.get_state(conn, KEY) or {}
    fresh = 0 <= time.time() - float(rec.get("at") or 0) <= gate.RECORD_MAX_SECONDS
    return by_name(rec.get("routes") or []), rec.get("server") or "", fresh


def by_name(records: list[dict]) -> dict[str, dict]:
    """{alias: its route}. A name that goes to several models counts as outside when one of them is, as the gate has it,
    and as missing when one of them is."""
    out: dict[str, dict] = {}
    for r in records:
        if (one := out.get(r["alias"])) is None:
            out[r["alias"]] = dict(r)
            continue
        one["model"] = " and ".join(sorted({*str(one["model"]).split(" and "), str(r["model"])}))
        one["server"] = " ".join(sorted({*str(one.get("server")).split(), str(r.get("server"))}))
        one["place"] = gate._strictest([one["place"], r["place"]])
        one["at"] = " ".join(sorted({*str(one.get("at") or "").split(), *str(r.get("at") or "").split()})) \
            if one.get("at") and r.get("at") else ""
        one["bundled"] = one.get("bundled") and r.get("bundled")
        if "quiet_log" in one:  # only if each of them says so (#8)
            one["quiet_log"] = min(one["quiet_log"], r.get("quiet_log") or "no")
        one["has"] = next((h for h in (DOWN, False, None) if h in (one.get("has"), r.get("has"))), True)
    return out


# ---------------------------------------------------------------- whether there is a model at all (#586)

NO_MODEL = "No language model is set up."
CHOSEN = ("llm.base_url", "llm.model_server.kind", "llm.model_server.url", "llm.model_server.ids", "analysis.models.local",
          "analysis.models.embed", "analysis.models.outside")   # one that isn't the default points at a model
SERVER_LINES = ("LLM_API_BASE", "LLM_BASE_URL", *(f"{line}_API_BASE" for line, _model in LINES.values()))


def has_reader(conn, c) -> bool:
    """Whether this install has, or ever had, a reading model of its own: the large one, for Ask and the extra check, and for the
    readings that no outside model makes."""
    return not cfg.reader_left_out() and _any(conn, c)


def has_search(conn, c) -> bool:
    """The same for the search model, which runs without a graphics card too. With the reading model left out, what speaks for an
    outside model says nothing of this one."""
    if not cfg.reader_left_out():
        return _any(conn, c)
    if {"ollama", "*"} & _profiles() or any((os.environ.get(name) or "").strip() for name in ("LLM_API_BASE", "LLM_EMBED", "LLM_EMBED_API_BASE")):
        return True
    if any(c.get(key) not in (cfg.get_path(cfg.DEFAULTS, key), None, "") for key in CHOSEN if key not in ("analysis.models.local", "analysis.models.outside")):
        return True
    alias = _local(c)[1]
    route = recorded(conn).get(alias)
    if route and (not route.get("bundled") or route.get("model") != _shipped(alias) or route.get("has") is True):
        return True
    return gate.search_ever_at_home(conn) or "search" in {use for uses in (model_download.state(conn) or {"for": {}})["for"].values() for use in uses} \
        or conn.execute("SELECT EXISTS (SELECT 1 FROM embeddings) OR EXISTS (SELECT 1 FROM passage_vectors)").fetchone()[0]


def writes(conn, c, *types: str) -> bool:
    """Whether something writes one of these here (summaries, ratings, topics or suggestions by default): your own model, or the
    outside one without it."""
    return has_reader(conn, c) or any(cfg.route(c, t) == "outside" and not _wants_reader(c, t) for t in types or cfg.JOB_TYPES_WITH_ROUTE)


def _wants_reader(c, job_type: str) -> bool:
    """Whether a job can't do without a reading model of your own. One for the outside model needs it for the extra check of what
    it sends, unless the privacy level goes without that (#595), and so does what is made ready for connected apps."""
    way = "apps" if job_type in ("prepare_for_apps", "app_messages_read") else "outside" if cfg.route(c, job_type) == "outside" else None
    if way is None:
        return True
    if cfg.without_own_model(c):  # the checks go without it then (#8)
        return False
    on = level.of(c, way)
    return on < level.OWN_DECISION or on == level.OWN_DECISION and "extra_check" in gate.left_on(c, way)


def no_answers(conn, c) -> str:
    """Why nothing here can answer a question (#8), or "": model, as there is none; route, as questions aren't set to the
    outside model, which does other jobs here; checks, as those of the privacy level need one of your own; search, as the search model is missing,
    which finds what a question is about, at home."""
    if has_reader(conn, c):
        return ""
    if not (cfg.reader_left_out() and cfg.outside_enabled(c)):
        return "model"
    if cfg.route(c, "ask") != "outside":
        return "route"
    return "checks" if _wants_reader(c, "ask") else "" if has_search(conn, c) else "search"


def _any(conn, c) -> bool:
    """Whether this install has, or ever had, a language model. Without one, only what is counted works, which is a normal
    way to run it (docs/install/setups.md), so the pages say that instead of what is wrong. Anything that was set for a
    model or seen of one counts: one that is down has to say so. For what the pages say, and so that the worker doesn't ask a
    model that isn't there. What may be sent never goes by it."""
    if os.environ.get("TEALEAVES_DEMO") == "1" or cfg.older_install():  # the second starts its Ollama by a flag, unseen here
        return True
    if any((os.environ.get(name) or "").strip() for name in (*SERVER_LINES, *(line for line, _model in LINES.values()))
           if not (name == LINES["local-reader"][0] and cfg.reader_left_out())):
        return True
    if {"ollama", "*"} & _profiles() or cfg.outside_enabled(c):
        return True
    if any(c.get(key) not in (cfg.get_path(cfg.DEFAULTS, key), None, "") for key in CHOSEN):
        return True
    routes = recorded(conn)
    if any(r and (not r.get("bundled") or r.get("model") != _shipped(a)) for a in _local(c) if (r := routes.get(a))):
        return True   # a configuration of the gateway of one's own
    return gate.ever_at_home(conn) or model_download.state(conn) is not None or health.ever_answered(conn) or conn.execute(
        """SELECT EXISTS (SELECT 1 FROM llm_usage) OR EXISTS (SELECT 1 FROM findings)
               OR EXISTS (SELECT 1 FROM embeddings)""").fetchone()[0]


def _profiles() -> set[str]:
    return {p.strip() for p in os.environ.get("COMPOSE_PROFILES", "").split(",") if p.strip()}


def search_line() -> str:
    """The line of .env that runs the search model at home."""
    return f"COMPOSE_PROFILES={','.join([*sorted(_profiles()), 'ollama'])}"


def _not_set_up(role: Role) -> Role:
    """A row of the page on an install without a model: the reading model's says what sets one up, for all of them."""
    role.state = "unset"
    if role.id == "reader" and cfg.reader_left_out():
        role.note = "Left out by LLM_READER=none."
        role.set_in({**_gateway_line("local-reader", ""), "line": f"LLM_READER={_shipped('local-reader')}"})
        role.effect = "What was imported before is read then too, for the people you track."
        return role
    if role.id == "embeddings":
        role.note = "Optional. " + ("COMPOSE_PROFILES=ollama in .env runs it on the bundled Ollama." if cfg.reader_left_out() else
                                    "The lines for the reading model set this one up too.")
    if role.id != "reader":
        return role
    role.note = "Optional. Everything that is counted works without one."
    role.file, role.commands = ".env", [COMMAND]
    role.line = search_line()
    role.more = ("That runs the bundled Ollama, which downloads its models by itself. For a model server of your own, put these "
                 "in its place, with your server's address and models:",
                 "LLM_API_BASE=http://192.168.1.20:8080/v1\nLLM_READER=openai/qwen2.5-14b-instruct\nLLM_EMBED=openai/bge-m3")
    role.effect = "What was imported before is read then too, for the people you track. docs/install/setups.md says what each way needs."
    return role


# ---------------------------------------------------------------- where a model is set

def _gateway_line(alias: str, model: str) -> dict:
    """Where the model behind a gateway name is set."""
    if cfg.older_install() or alias not in LINES:
        path = os.environ.get("LITELLM_CONFIG") or "./litellm/config.yaml"
        return {"source": f"The {alias} entry in {path} sets it.", "file": path,
                "line": f"model: {model or LINES.get(alias, ('', 'provider/model'))[1]}",
                "commands": ["docker compose restart litellm"]}
    name, shipped = LINES[alias]
    return {"source": f"{name} sets it." if os.environ.get(name) else f"It is the default, as {name} isn't set.",
            "file": ".env", "line": f"{name}={os.environ.get(name) or model or shipped}",
            "commands": [COMMAND]}


def model_place(alias: str) -> str:
    """Where a name of the gateway is set, in a few words."""
    if cfg.older_install() or alias not in LINES:
        return f"the {alias} entry in {os.environ.get('LITELLM_CONFIG') or './litellm/config.yaml'}"
    return f"{LINES[alias][0]} in .env"


def own_address(alias: str) -> str:
    """The .env line that gives a model an address of its own (#397), or "" when none does."""
    line = f"{LINES[alias][0]}_API_BASE" if alias in LINES and not cfg.older_install() else ""
    return line if (os.environ.get(line) or "").strip() else ""


def gateway_address(alias: str) -> str:
    """Where the address of a model's server is set, in a few words."""
    return f"api_base in {os.environ.get('LITELLM_CONFIG') or './litellm/config.yaml'}" if cfg.older_install() else \
        f"{own_address(alias) or 'LLM_API_BASE'} in .env"


def key_place(secret: str, alias: str = "") -> str:
    """Where a key for a model is set, in a few words. alias: a model that can have a key of its own (#397), which is the
    only one it gets at an address of its own. At the shared one, the worker can only see whether the reader has one."""
    if cfg.older_install():
        return f"app/secrets/{secret}"
    if secret != "model_server_api_key" or alias not in LINES:
        return f"{secret.upper()} in .env"
    own = f"{LINES[alias][0]}_API_KEY"
    if own_address(alias) or alias == "local-reader" and cfg.read_secret(own.lower(), required=False):
        return f"{own} in .env"
    return f"{secret.upper()} in .env" + ("" if alias == "local-reader" else f", or in {own} if this model has a key of its own")


def setting_place(key: str) -> str:
    """The line that sets a setting, in a few words: it wins over config.yaml on an install that has one."""
    return f"{cfg.env_name(key)} in .env"


def _config_line(c, key: str, value: Any, command: str = COMMAND) -> dict:
    """Where a config key is set, and the .env line that changes it. That line wins over config.yaml on an install that
    has one, and makes a new container of each service that reads it."""
    text = "true" if value is True else str(value)
    if key in c.env:
        return {"source": f"{c.env[key]} in the server's environment sets it.", "file": ".env", "line": f"{c.env[key]}={text}",
                "commands": [command]}
    if cfg.older_install():
        in_file = cfg.get_path(cfg.load_yaml(), key) != cfg.get_path(cfg.DEFAULTS, key)
        source = f"{key} in config.yaml sets it, and a line in .env wins over that." if in_file else "It is the default."
    else:
        source = f"It is the default, as {cfg.env_name(key)} isn't set."
    return {"source": source, "file": ".env", "line": f"{cfg.env_name(key)}={text}", "commands": [command]}


# ---------------------------------------------------------------- what the jobs last did

NO_FAILURE = f"payload rejected by you|you rejected this payload|{model_errors.COPY[2:]}"  # what else ends a job as failed


def _last_call(conn, where: str, *args) -> datetime | None:
    return conn.execute(f"SELECT max(at) FROM llm_usage WHERE valid IS NOT FALSE AND {where}", args).fetchone()[0]


def _search_failed(c) -> str:
    """How the error of a job starts that stopped at the search model, before it asked its own: a pattern."""
    return rf"^({model_errors.ABOUT_SEARCH}|nothing was sent, because.*{re.escape(_local(c)[1])})"


def _failed(conn, types: list[str], since: datetime | None, sent: bool = False, like: str = "", unlike: str = "",
            provider: str = "") -> str | None:
    """Why the newest job of these types failed for good, when nothing has worked since: the first line. One that you
    declined, that a newer copy replaced or whose work was done since says nothing about the model. sent: whether it
    had been sent to the outside model, whatever its route is by now. like, unlike: patterns for the error.
    provider: only where the last request went to this one, or to one that isn't known."""
    row = conn.execute(
        f"""SELECT last_error FROM ({jobs.NOT_REDONE} OFFSET 0) r, LATERAL (SELECT * FROM jobs j WHERE j.id = r.id OFFSET 0) f
           WHERE r.type = ANY(%s) AND finished_at > coalesce(%s::timestamptz, '-infinity') AND coalesce(last_error, '') !~ %s
             AND EXISTS (SELECT 1 FROM outbound_log o WHERE o.job_id = f.id AND o.destination = 'outside') = %s
             AND (%s = '' OR coalesce((SELECT provider FROM outbound_log o WHERE o.job_id = f.id AND o.destination = 'outside'
                                       ORDER BY id DESC LIMIT 1), %s) = %s)
             AND coalesce(last_error, '') ~* %s AND (%s = '' OR coalesce(last_error, '') !~* %s)
           ORDER BY finished_at DESC LIMIT 1""", (types, since, NO_FAILURE, sent, provider, provider, provider, like, unlike, unlike)).fetchone()
    return ((row[0] or "").strip().splitlines() or ["The last job failed."])[0][:240] if row else None


def _local(c) -> tuple[str, str]:
    """The gateway's names for the models that your own servers run all day, the reading model first; health.state() is
    about their servers."""
    return c.get("analysis.models.local") or "local-reader", c.get("analysis.models.embed") or "local-embed"


def _worked_today(role: Role) -> bool:
    """A server that isn't Ollama may answer to names it doesn't list."""
    return role.last is not None and (datetime.now(timezone.utc) - role.last).total_seconds() < 86400


SERVER_DOWN = "The model server isn't answering. Its jobs wait, and carry on once it does."


# ---------------------------------------------------------------- what stops the jobs (#428, #533)

def _needed(c) -> list[tuple[str, str]]:
    """The models that jobs wait for: the gateway's name of each and its use, a key of model_download.NEEDED_BY."""
    return [(a, use) for a, use in zip(_local(c), ("reading", "search")) if not (use == "reading" and cfg.reader_left_out())]


def _uses(c, job_type: str) -> set[str]:
    """Which of your own models a type of job can't do without, as in _needed(). A job for the outside model needs the
    reading model too: that makes the extra check of what it sends."""
    also = {"search"} if _also_search(c) and job_type in retrieval.QUERIES else set()
    return {use for use, types in model_download.NEEDED_BY.items() if job_type in types} | also


def held(conn, c) -> set[str]:
    """The types of job that wait now, because a model they need isn't there or its server isn't answering."""
    if not _any(conn, c):
        return set(jobs.MODEL_TYPES)
    away = {use for uses in (model_download.state(conn) or {"for": {}})["for"].values() for use in uses}
    away |= {use for alias, use in _needed(c) if health.waiting(conn, alias)}
    never = set()
    if cfg.reader_left_out():
        never = {t for t in model_download.NEEDED_BY["reading"] if _wants_reader(c, t)} | (
            set() if has_search(conn, c) else {t for t in jobs.MODEL_TYPES | {jobs.GROUPING} if "search" in _uses(c, t)})
        if _gateway_waits(conn, c):  # the outside model is behind it too
            never |= jobs.CHAT_TYPES
    return never | {t for t in model_download.NEEDED_BY["reading"] | model_download.NEEDED_BY["search"] if _uses(c, t) & away}


def _gateway_waits(conn, c) -> bool:
    return health.gateway_down(conn) and health.waiting(conn, _local(c)[1])


def left(conn, c) -> dict[str, set[str]]:
    """The types of job that the worker leaves alone now, by what they wait for. Status goes by the same (readiness)."""
    return {"model": held(conn, c),
            # They would only be refused, one after another (#467)
            "names": {t for t in jobs.CHAT_TYPES if cfg.route(c, t) == "local"} if gate.unchecked(conn) else set(),
            "hours": set() if rebuild.in_llm_hours(c) else set(jobs.MODEL_TYPES)}


def downloading(conn, c, job_type: str) -> dict[str, str | None]:
    """The missing models that a type of job waits for, each with why its download failed, or None."""
    now = model_download.state(conn) or {"for": {}, "failed": {}}
    return {name: now["failed"].get(name) for name, uses in now["for"].items() if _uses(c, job_type) & set(uses)}


def _also_search(c) -> bool:
    """Whether follow-ups, ratings and your own profile ask the search model which conversations to read (#87)."""
    return retrieval.on(c)


def lacking(conn, c, alias: str) -> dict | None:
    """The model behind a gateway name when its server is known not to have it: {"model", "fix", "command"}, with what puts it there.
    A request that was refused shows that, or the list of an Ollama; another server may answer to a name it doesn't list.
    None while the worker downloads it, which model_download.state says."""
    routes, server, fresh = _routes(conn)
    route = routes.get(alias) or {}
    model = health.missing(conn, alias)
    ollama = route.get("bundled") or server == "ollama"
    if not model and fresh and route.get("has") is False and ollama:
        model = short(str(route.get("model")))
    if not model or model in (model_download.state(conn) or {"for": {}})["for"]:
        return None
    if route.get("bundled") and alias in _local(c) and _by_ollama(route):
        return {"model": model, "fix": COMES, "command": ""}
    fix, command = _pull(_kind(route, server), model)
    return {"model": model, "fix": f"{fix}:" if command else f"Check the name, which is {model_place(alias)}, or add the model there.",
            "command": command}


def _by_ollama(route: dict) -> bool:
    return str(route.get("model")).split("/")[0] in runs.OLLAMA_PROVIDERS


def _kind(route: dict, server: str) -> str:
    """get_it's word for the server of a route: the record's, when that one was asked for its list, else what the route
    says of itself."""
    return BUNDLED if route.get("bundled") else server if route.get("has") is not None else "ollama" if _by_ollama(route) else ""


def stops(conn, c) -> list[dict]:
    """What stops the reading and the search model, for the notices on Overview and Status: {"kind": "missing", "model",
    "reads", "fix", "command"} or {"kind": "model", "model", "reads", "last_ok"}, the second with "model" empty when the
    gateway or the one server is down. reads: whether it is the reading model. also: whether more than questions and
    search wait for the search model (retrieval)."""
    routes = _routes(conn)[0]
    wanted = [(a, use == "reading") for a, use in _needed(c) if use == "reading" or has_search(conn, c) and (
        _also_search(c) or c.get("analysis.embeddings", True))]
    own = has_reader(conn, c)
    alone = {} if own or not no_answers(conn, c) else {"alone": True}   # nothing answers questions here, so none waits either
    if not own and writes(conn, c) and _gateway_waits(conn, c):  # what the outside model writes does
        return [{"kind": "model", "last_ok": health.state(conn)["last_ok"], "model": "", "reads": True, "also": False}]
    apart = len({health.server_of(conn, a) for a, _reads in wanted}) > 1
    out = []
    for alias, reads in wanted:
        also = not reads and _also_search(c) and writes(conn, c, *retrieval.QUERIES)
        if gone := lacking(conn, c, alias):
            out.append({"kind": "missing", "reads": reads, "also": also, **alone, **gone})
            continue
        s = health.state(conn, alias)
        whole = own and (not apart or health.server_down_for_all(conn))
        # Not while it is downloading: the server is up, and has no model to answer with yet
        if not s["down_since"] or model_download.held_by(conn, "session_summary" if reads or whole else "embed_sessions"):
            continue
        if whole and any(o["kind"] == "model" for o in out):  # said already
            continue
        model = "" if whole else short(str((routes.get(alias) or {}).get("model") or alias))
        out.append({"kind": "model", "last_ok": s["last_ok"], "model": model, "reads": reads or whole, "also": also, **alone})
    return out


SERVER_WAITS = "For the model server, which isn't answering. The worker tries it again every minute."


def stopped(conn, c, job_type: str) -> str:
    """What this type of job waits for while a model it needs isn't there, in words for the parts list, or ""."""
    uses = _uses(c, job_type)
    if cfg.reader_left_out() and "reading" in uses and _wants_reader(c, job_type):
        return "For a large model of your own, which LLM_READER=none leaves out."
    if cfg.reader_left_out() and _gateway_waits(conn, c):
        return SERVER_WAITS
    for alias, use in _needed(c):
        if use not in uses:
            continue
        if gone := lacking(conn, c, alias):
            return f"For the {'language' if use == 'reading' else 'search'} model {gone['model']}, which the model server " \
                   "doesn't have. The notice on Status says how it gets there."
        if health.state(conn, alias)["down_since"]:
            return SERVER_WAITS
    return ""


def _through_gateway(role: Role, conn, c, alias: str, routes: dict, server: str, fresh: bool) -> Role:
    """Fill in what is common to the models behind the gateway: the model, where it runs, and what is wrong with it."""
    route = routes.get(alias) or {}
    given = os.environ.get(LINES[alias][0]) if alias in LINES and not cfg.older_install() else None
    model = str(route.get("model") or "")
    role.model = short(model or given or _shipped(alias))
    role.where = {"lan": "Your own server, through the model gateway",
                  "outside": "Outside your network, through the model gateway",
                  "unlisted": "The model gateway doesn't show where"}.get(route.get("place") or "", "")
    role.set_in(_gateway_line(alias, model))
    if role.state != "ready":
        return role
    if not fresh:
        role.state = "unknown"
        role.note = ("The model gateway hasn't answered the worker lately, so what is shown may be out of date."
                     if routes else "The worker hasn't read this from the model gateway yet.")
    elif not route:
        role.state, role.note = "unset", f"The model gateway has no model named {alias}."
    elif given and given != model:
        role.state = "restart"
        role.note = f"{LINES[alias][0]} says {given}, but the model gateway still runs {model}. Run the command under Change it."
    elif route.get("has") == DOWN or alias in _local(c) and health.state(conn, alias)["down_since"] \
            and not (route.get("has") is False and short(model) in (model_download.state(conn) or {"for": {}})["for"]):
        role.state, role.note = "failing", SERVER_DOWN
    elif alias in _local(c) and (gone := health.missing(conn, alias)):
        role.state, role.note = "failing", f"{NOT_THERE} {get_it(_kind(route, server), gone)}"
    elif route.get("has") is False and not (
            not route.get("bundled") and server != "ollama" and _worked_today(role)):
        role.state = "failing"
        if route.get("bundled") and alias in _local(c) and model.split("/")[0] in runs.OLLAMA_PROVIDERS:
            role.state, role.note = _download(conn, short(model))
            return role
        role.note = f"{NOT_THERE} {get_it(_kind(route, server), short(model))}"
    return role


NOT_THERE = "The model server doesn't have this model."
COMES = "The worker downloads it within a minute or two."


def get_it(server: str, model: str) -> str:
    """What puts a missing model on a model server, by the record's word for its kind."""
    fix, command = _pull(server, model)
    return f"{fix} {command}" if command else "Check the name, or add the model there."


def pull_command(model: str) -> str:
    """The command that downloads a model to the bundled Ollama."""
    return _pull(BUNDLED, model)[1]


def _pull(server: str, model: str) -> tuple[str, str]:
    """The words before the command that downloads a model to a server, and the command; two empty ones where there is none."""
    return ("Download it with", f"docker compose exec ollama ollama pull {model}") if server == BUNDLED else \
        ("Download it there with", f"ollama pull {model}") if server == "ollama" else ("", "")


def _download(conn, name: str) -> tuple[str, str]:
    """The state and the words for a model that the bundled Ollama doesn't have yet: the worker downloads it."""
    now = model_download.state(conn) or {}
    if why := now.get("failed", {}).get(name):
        return "failing", f"It couldn't be downloaded: {why}. The worker tries again every minute."
    if name in (now.get("model"), *now.get("next", [])):
        return "downloading", "The worker is downloading it. The Status page shows how far it is."
    return "downloading", f"The model server doesn't have this model yet. {COMES}"


def _shipped(alias: str) -> str:
    """The model behind a name as shipped, where the .env line that would change it can be seen; "" otherwise."""
    return LINES[alias][1] if alias in LINES and not cfg.older_install() else ""


def short(model: str) -> str:
    """A model's own name, without the provider LiteLLM wants in front. Of several that share one of the gateway's names
    (by_name), each one's."""
    return " and ".join(sorted({m.split("/", 1)[-1] for m in model.split(" and ")}))


# ---------------------------------------------------------------- the roles

def roles(conn, c) -> list[Role]:
    """Every role a model has, in the order the page shows them."""
    routes, server, fresh = _routes(conn)
    out = [_reader(conn, c, routes, server, fresh), _embeddings(conn, c, routes, server, fresh),
           _comparison(conn, c, routes, server, fresh), _outside(conn, c, routes, server, fresh), *_scoring(conn, c),
           _names(c), _reviewer(conn, c)]
    _tests(conn, c, out, routes)
    return out


def _tests(conn, c, out: list[Role], routes: dict) -> None:
    """Each role's last test (#392). One that failed says so in the row, until a test of the same model passes. One that got
    no answer from the server is left out once the model has worked for a job since."""
    from . import model_test
    done, now = model_test.results(conn), model_test.running(conn)
    for role in out:
        role.can_test = role.id in model_test.ROLES and role.state not in ("off", "unset")
        role.testing = role.id in now
        last = done.get(role.id)
        if not role.can_test or not last:
            continue
        if last["of"] and last["of"] != (role.id == "outside" and model_test.about_key(conn, c) or model_test.about(c, role.id, routes)):
            continue
        if not last["server"] and role.last and role.last.timestamp() > last["at"]:
            continue
        role.test = last
        if not last["ok"] and role.state in ("ready", "unknown"):
            role.state = "failing"
            role.note = (f"{role.note} " if role.note else "") + model_test.failure(last)


def _reader(conn, c, routes, server, fresh) -> Role:
    alias = c.get("analysis.models.local") or "local-reader"
    role = Role("reader", "Reading model", "Writes summaries, topics and follow-ups, and answers your questions. It "
                "can also check a request for names before it leaves.",
                effect="Everything written from then on uses the new model. What is already written stays, and this page "
                       "then offers to make the summaries again and says how long that takes.")
    if not has_reader(conn, c):
        return _not_set_up(role)
    role.last = _last_call(conn, "route = 'local' AND model = %s AND job_type IS DISTINCT FROM 'embed'", alias)
    _through_gateway(role, conn, c, alias, routes, server, fresh)
    down = health.state(conn, alias)["down_since"]
    mine = [j for j in (*cfg.JOB_TYPES_WITH_ROUTE, *cfg.OWN_MODEL_ONLY.values()) if cfg.route(c, j) == "local"]
    if role.state == "unknown" and down:
        role.state, role.note = "failing", SERVER_DOWN
    elif role.state == "ready" and (why := _failed(conn, mine, role.last, unlike=_search_failed(c))):
        role.state, role.note = "failing", why
    here = gate.reader_place(c)
    if here == "outside" or (here == "unknown" and os.environ.get("TEALEAVES_DEMO") != "1"):  # no model runs in the demo
        place = (routes.get(alias) or {}).get("place")
        if here == "unknown":
            role.where = ""  # from the last list the gateway gave, which doesn't count any more
        why = (_place_unknown(c, alias, place) if here == "unknown" else
               "The model gateway is at an address outside your network." if gate.gateway_outside(c) else
               "It is at an address outside your network." if place == "outside" else
               "The model gateway doesn't show where it runs, so it counts as outside your network." if place == "unlisted" else
               "It counts as outside your network until the model gateway says where it runs.")
        role.note = (role.note + " " if role.note else "") + (
            f"{why} It reads stand-ins only" + (", the extra check doesn't run and the reviewing model's label tasks wait."
                                                if level.of(c, "apps") == level.CAREFUL or "extra_check" in gate.left_on(c, "apps")
                                                else " and the extra check doesn't run."))
        if gate.unchecked(conn):
            role.note += " Its jobs wait until the name model can read their text first."
    return role


def _place_unknown(c, alias: str, place: str | None) -> str:
    """What to check while the app can't tell where your own model runs (#464). place: as described() has it."""
    if gate.gateway_place(c) != "lan":
        what = f"The model gateway's address can't be looked up from here: check that the gateway runs, and " \
               f"{setting_place('llm.base_url')}."
    elif place == "unknown":
        what = f"Its address can't be looked up from here: check {gateway_address(alias)}."
    else:
        what = "The model gateway has to answer and list it with an address on your network."
    return f"The app can't tell where it runs. {what}"


# Why nothing is sent to the search model (#408), by what gate.embedding_refused says.
REFUSED = {"gateway": "The model gateway is at an address outside your network",
           "gateway_unknown": "The model gateway's own address can't be looked up from here",
           "outside": "It runs at an address outside your network",
           "unlisted": "The model gateway doesn't say where it runs",
           "unknown": "Its address can't be looked up from here"}


def _embeddings(conn, c, routes, server, fresh) -> Role:
    alias = c.get("analysis.models.embed") or "local-embed"
    role = Role("embeddings", "Search model", "Finds what fits a question, and reads your messages for "
                "search by meaning. It has to be an embedding model with 1,024 dimensions.",
                effect="The search index is made again in the background with the new model.")
    if c.get("analysis.embeddings", True) and not has_search(conn, c):
        return _not_set_up(role)
    if not c.get("analysis.embeddings", True):
        role.state, role.note = "off", f"{cfg.env_name('analysis.embeddings')} is false, so questions find no conversations."
    role.last = _last_call(conn, "route = 'local' AND model = %s AND job_type = 'embed'", alias)
    _through_gateway(role, conn, c, alias, routes, server, fresh)
    if role.state != "off" and (refused := gate.embedding_refused(conn, c)):
        fix = role.note + " " if role.state in ("unset", "restart") else ""   # it says what to do about it
        role.state = role.state if fix else "failing"
        role.note = f"{fix}{REFUSED[refused]}, so nothing is sent to it, and questions and search by meaning are off."
    elif role.state == "ready":
        asked = [*cfg.JOB_TYPES_WITH_ROUTE, *cfg.OWN_MODEL_ONLY.values()]   # these can stop at it, like a question
        if why := _failed(conn, ["embed_sessions", "embed_passages"], role.last) or _failed(conn, asked, role.last, like=_search_failed(c)):
            role.state, role.note = "failing", why
    return role


def _comparison(conn, c, routes, server, fresh) -> Role:
    role = Role("comparison", "Second reading model", "Used only while you compare two models.",
                never="Not used yet: no comparison has run", effect="Only the next comparison uses it.")
    if not has_reader(conn, c):
        return _not_set_up(role)
    role.last = conn.execute(  # model-bakeoff keeps no usage: its comparison is a batch on the Checks page
        """SELECT max(created_at) FROM check_batches WHERE purpose = 'model'
             AND EXISTS (SELECT 1 FROM jsonb_each(sides) s WHERE s.value->>'label' = %s)""", (COMPARISON,)).fetchone()[0]
    _through_gateway(role, conn, c, COMPARISON, routes, server, fresh)
    if role.note == SERVER_DOWN:  # nothing waits for it
        role.state, role.note = "unknown", "The model server isn't answering, so whether it has this model isn't known."
    elif role.state == "failing":
        role.state = "unset"
    return role


def _outside(conn, c, routes, server, fresh) -> Role:
    alias = c.get("analysis.models.outside") or "outside-reader"
    role = Role("outside", "Outside model", "Does the jobs you choose under Sharing in place of your reading model. It "
                "gets stand-ins such as Person_001 for the names the app finds, but a name can be missed.",
                effect="The next request uses it. What the earlier model wrote stays. The key for its provider goes in "
                       + ("app/secrets/outside_model_api_key." if cfg.older_install() else
                          ".env, as OUTSIDE_MODEL_API_KEY."))
    theirs = [j for j in cfg.outside_jobs() if cfg.route(c, j) == "outside"]
    to = outside_key.target(conn, c)
    if not cfg.outside_enabled(c):
        role.state, role.note = "off", "Nothing is sent to an outside model."
    elif not theirs:
        role.state, role.note = "off", "Sending is allowed, but no job is set to use it."
    added = outside_key.kept(conn) if to.kind != "env" else None
    # of the one that the row names: a request to another provider says nothing about it
    role.last = _last_call(conn, "route = 'outside' AND model LIKE %s", f"outside-{to.provider}/%") if added else \
        _last_call(conn, "route = 'outside' AND NOT coalesce(model, '') LIKE ANY(%s)", [r + "%" for r in outside_key.ROUTES])
    if added:
        role.model, role.where = to.model, f"{to.name}, with the key added in Settings"
        if to.why and role.state == "ready":
            role.state, role.note = "failing", f"Nothing is sent, because {to.why}."
    else:
        _through_gateway(role, conn, c, alias, routes, server, fresh)
        if to.name and role.where:
            role.where = f"{to.name}, through the model gateway"
        if to.why and role.state == "ready":
            role.state, role.note = "unset", f"Nothing is sent, because {to.why}."
        elif role.state == "ready" and not role.note and (routes.get(alias) or {}).get("key_given") == "no":
            role.note = "The model gateway has no key from OUTSIDE_MODEL_API_KEY. Add one, unless it gets a key in another way."
    if role.state == "ready" and (why := _failed(
            conn, theirs, max(filter(None, (role.last, added and added["added"])), default=None), sent=True, provider=to.provider)):
        role.state, role.note = "failing", why
    return role


SCORE_AGAIN = "docker compose exec worker python -m tealeaves rescore"


def _scoring(conn, c) -> list[Role]:
    """The three small models that score each message, all in the worker."""
    row = conn.execute("SELECT max(finished_at) FROM jobs WHERE type = 'classify' AND status = 'done'").fetchone()
    why = _failed(conn, ["classify"], row[0])
    lists = c.get("analysis.classifier.backend") != "transformers"
    out = []
    for id_, title, purpose, key, example in (
            ("sentiment", "Mood model", "Scores the mood of each message: positive, neutral or negative.",
             "sentiment_model", ""),
            ("emotion", "Emotion model", "Names the strongest emotion in a message, such as joy or anger.", "emotion_model",
             "tabularisai/multilingual-emotion-classification"),
            ("formality", "Formality model", "Scores how formal an English message is.", "formality_model",
             "s-nlp/mdistilbert-base-formality-ranker")):
        full = f"analysis.classifier.{key}"
        value = c.get(full)
        role = Role(id_, title, purpose, short(value or ""), "Your own server, in the worker", last=row[0],
                    effect="Messages are scored with the new model from then on. The last command scores every earlier "
                           "message again.")
        role.set_in(_config_line(c, full, value or example))
        role.commands = role.commands + [SCORE_AGAIN]
        if lists:
            role.source, role.lead = "", "To use a model instead, put"
            key = "analysis.classifier.backend"
            needs = [] if cfg.no_gpu() and key not in c.env else [_config_line(c, key, "transformers")["line"]]
            if cfg.no_gpu():  # on the processor the model would take days for a long history (#369)
                needs.append("GPU=nvidia")
            role.more = (("And this, for which the machine needs an NVIDIA graphics card, as the word list is used without it:"
                          if cfg.no_gpu() else "And this one, as the word list is used without it:"), "\n".join(needs))
            role.model = "A short word list" if id_ == "sentiment" else ""
            role.state = "ready" if id_ == "sentiment" else "off"
            role.last = role.last if id_ == "sentiment" else None
            role.note = f"The worker uses a word list, which needs no GPU, because {_backend_source(c)}."
        elif not value:
            role.state, role.last = "unset", None
            role.note = "Optional. A model that works is under Set one up."
        if id_ == "sentiment" and (old := _counted_with(conn, c)):
            role.note = " ".join(filter(None, (role.note, f"The figures still use the scores of {old}. This one takes over "
                                               "once it has scored your earlier messages too, which the last command starts.")))
        if role.state == "ready" and why:
            role.state, role.note = "failing", why
        out.append(role)
    return out


def _counted_with(conn, c) -> str:
    """The classifier whose scores the last count used, where another one is set by now (classifier.active_model)."""
    from .analysis import classifier
    row = conn.execute("SELECT models->>'sentiment' FROM analysis_runs WHERE kind = 'rollups' AND status = 'done' ORDER BY id DESC LIMIT 1").fetchone()
    used, _, version = ((row and row[0]) or "").rpartition("@")
    if not used or version == "demo" or used == classifier.set_model(c):
        return ""
    return "the word list" if used == classifier.LexiconClassifier.name else short(used)


def _backend_source(c) -> str:
    key = "analysis.classifier.backend"
    if cfg.no_gpu() and key not in c.env:
        return "GPU is empty in .env"
    return f"{c.env.get(key) or key} is {c.get(key)}"


def _names(c) -> Role:
    from .privacy import names
    role = Role("names", "Name model", "Finds people's names, so they can be replaced before anything leaves this server. "
                "On the privacy level Careful, no summary or conversation can be sent without it.", where="Your own server, in a service of its own",
                effect="The privacy checks stay shut until names caught on your own chats are measured with the new "
                       "model. docs/guides/name-model.md goes through it.")
    kind = c.get("anonymiser.name_model.kind") or "trained"
    trained = kind == "trained"
    role.model = "Trained on your own chats" if trained else short(
        names.GLINER_2 if kind == "gliner2" else str(c.get("anonymiser.name_model.gliner_model")))
    command, job = "docker compose --profile names up -d", "docker compose --profile train run --rm names-job"
    detector = names.for_anonymiser(c)
    if detector is None:
        role.state, role.model, role.where = "unset", "", ""
        role.note = "Optional, and needed only to send something out."
        role.set_in(_config_line(c, "anonymiser.name_model.enabled", True, command))
        role.commands = [job, command]   # trained first: the service only loads what is there
        return role
    other = _config_line(c, "anonymiser.name_model.kind", "gliner2" if trained else "trained", command)
    if trained:
        role.set_in(other)
        role.lead, role.choose = "To use GLiNER 2 instead, a ready-made model that needs no training, put", False
    elif kind == "gliner2":
        role.set_in(other)
        role.lead, role.choose = "To use a model that you have trained on your own chats instead, put", False
        role.commands = [command]
    else:
        role.set_in(_config_line(c, "anonymiser.name_model.gliner_model", c.get("anonymiser.name_model.gliner_model"), command))
        role.more = ("Or, to use one that you have trained on your own chats instead, only this line and the last command:",
                     other["line"])
    if kind != "gliner2":
        ready = "gliner2" if trained else "gliner"
        role.commands = [f"{job} anonymiser-eval --archive --name-model {ready}", command]   # downloads it, and measures it
    if gate.address_place(detector.url) == "outside":
        role.where, role.state, role.never = "At an address outside your network", "failing", ""
        role.note = "No text is sent to it there, so nothing with free text is sent out. Run it on your own network."
        return role
    said = detector.health()
    if not said.get("ok"):
        role.state, role.never = "failing", ""
        role.note = "Its service isn't answering, or has no model loaded yet, so nothing with free text is sent out."
        return role
    role.never = "Answering now"
    return role


def _reviewer(conn, c) -> Role:
    """The model in the connected AI client: the app never names it, and only learns it from the answers it sent."""
    row = conn.execute("""SELECT label_model, answered_at FROM check_items WHERE label_model IS NOT NULL
                          ORDER BY answered_at DESC LIMIT 1""").fetchone()
    role = Role("reviewing", "Reviewing model", "Checks your own model's work: it labels the same conversations, and "
                "the two are compared.", model=row[0] if row else "", last=row[1] if row else None,
                where="Outside, in the AI client you connect. It gets stand-ins for the names the app finds, but a name can be missed.",
                source="The model is chosen in that client, not by LLM_OUTSIDE.",
                effect="The next checks it answers use the new one.")
    if not any(cfg.check_route(c, j) == "mcp" for j in cfg.CHECK_JOB_TYPES):
        role.state, role.note = "off", "No check is switched on for it."
    return role


# ---------------------------------------------------------------- how long a request may take

def timeouts(c) -> dict:
    """Seconds one request to a model may take: the app's limit, the gateway's, and the lower of the two, which is
    the one that applies. The gateway's is read from the .env line that sets it, or taken as shipped. On an older install
    its own file sets it, which can't be read from here: gateway and applies are None then."""
    app = int(float(c.get("llm.timeout_seconds") or GATEWAY_TIMEOUT))
    if cfg.older_install():
        return {"app": app, "gateway": None, "applies": None, "over": False, "shipped": False,
                "file": os.environ.get("LITELLM_CONFIG") or "./litellm/config.yaml", "line": f"request_timeout: {app}",
                "command": "docker compose restart litellm"}
    try:
        gateway = int(os.environ.get(TIMEOUT_LINE) or GATEWAY_TIMEOUT)
    except ValueError:
        gateway = GATEWAY_TIMEOUT
    return {"app": app, "gateway": gateway, "applies": min(app, gateway), "over": app > gateway,
            "shipped": not os.environ.get(TIMEOUT_LINE), "file": ".env", "line": f"{TIMEOUT_LINE}={app}", "command": COMMAND}


def needs_a_look(roles: list[Role]) -> str:
    """The sentence for the box at the top: which models something is wrong with. "" when nothing is."""
    wrong = [f"the {r.title[0].lower()}{r.title[1:]}" for r in roles if r.state in ("failing", "restart")]
    if not wrong:
        return ""
    names = " and ".join([", ".join(wrong[:-1]), wrong[-1]] if wrong[1:] else wrong)
    return f"{names[0].upper()}{names[1:]} {'need' if wrong[1:] else 'needs'} a look."


def reader_words(conn, c) -> str:
    """The reader's model in a few words, for the list of sections."""
    if not has_reader(conn, c):
        return "Search model only" if cfg.reader_left_out() and has_search(conn, c) else "No model set up"
    alias = c.get("analysis.models.local") or "local-reader"
    routes, _server, _fresh = _routes(conn)
    model = (routes.get(alias) or {}).get("model") or (
        not cfg.older_install() and alias in LINES and os.environ.get(LINES[alias][0])) or _shipped(alias)
    return f"{short(str(model))} writes summaries" if model else "Which model does what"
