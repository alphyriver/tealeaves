"""Which model does what, for the Models page in Settings (#391).

The app asks the model gateway for a name (local-reader), and the gateway's own config says which model that is. The web
app holds no key for the gateway, so the worker records what it routes each name to (record), next to where your own
model runs (privacy/gate.py). The page reads that record, the configuration, and what the jobs last did. It changes
nothing: models are set in files, and each role names the line and the command that change it.
"""
from __future__ import annotations

import os
import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
from urllib.parse import urlparse

from . import config as cfg, health
from .privacy import gate

KEY = "models"             # the worker's record, in app state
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
GATEWAY_COMMAND = "docker compose up -d --force-recreate litellm"  # it reads its lines only when its container is made
APP_COMMAND = "docker compose up -d"

STATES = {"ready": "Ready", "off": "Turned off", "unset": "Not set up", "failing": "Failing",
          "restart": "Waiting for a restart", "unknown": "Not known yet"}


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
    file: str = ""
    line: str = ""
    commands: list[str] = field(default_factory=list)
    effect: str = ""

    @property
    def words(self) -> str:
        return STATES[self.state]

    def set_in(self, place: dict) -> None:
        """Take over source, file, line and commands from _gateway_line or _config_line."""
        for name, value in place.items():
            setattr(self, name, value)


# ---------------------------------------------------------------- the worker's record

def record(conn, c, routes: list[dict] | None) -> None:
    """The worker's part: keep what the gateway routes each name to, where that runs, and whether the model server has
    it. Written when that changes, or when the record gets old, so the page can tell a current one."""
    from . import runs
    if routes is None:
        return
    mine = [{"alias": r.get("alias"), "model": r.get("model"), "place": gate.route_place(r)} for r in routes]
    old = cfg.get_state(conn, KEY) or {}
    age = time.time() - float(old.get("at") or 0)
    known = old.get("routes") or []
    if ([{k: v for k, v in r.items() if k != "has"} for r in known] == mine and age < SERVER_SECONDS
            and all(r.get("has") is not False for r in known)):  # one that is missing may be there by now
        return
    served = runs.model_server_models(c)
    kind, url = runs.model_server(c)
    for r, route in zip(mine, routes):
        r["has"] = _has(served, url, route)
    if known != mine or age >= gate.RECORD_REFRESH_SECONDS:
        cfg.set_state(conn, KEY, {"routes": mine, "server": kind, "at": time.time()})


def _has(served: dict | None, url: str, route: dict) -> bool | None:
    """Whether the model server lists the model a route goes to; None when it isn't that server's, or it didn't say."""
    if served is None or urlparse(str(route.get("api_base") or "")).netloc != urlparse(url).netloc:
        return None
    name = str(route.get("model") or "").split("/", 1)[-1]
    return name in served["models"] or f"{name}:latest" in served["models"]


def _routes(conn) -> tuple[dict[str, dict], str, bool]:
    """({alias: its route}, the kind of model server, whether the record is current)."""
    rec = cfg.get_state(conn, KEY) or {}
    fresh = 0 <= time.time() - float(rec.get("at") or 0) <= gate.RECORD_MAX_SECONDS
    return {r["alias"]: r for r in rec.get("routes") or []}, rec.get("server") or "", fresh


# ---------------------------------------------------------------- where a model is set

def older_install() -> bool:
    """app/docker-compose.yml, whose settings are in config.yaml and the gateway's in a file of its own. The compose
    file in docker/ names no config.yaml and sets everything in .env."""
    return "TEALEAVES_CONFIG" in os.environ


def _gateway_line(alias: str, model: str) -> dict:
    """Where the model behind a gateway name is set."""
    if older_install() or alias not in LINES:
        path = os.environ.get("LITELLM_CONFIG") or "./litellm/config.yaml"
        return {"source": f"The {alias} entry in {path} sets it.", "file": path,
                "line": f"model: {model or LINES.get(alias, ('', 'provider/model'))[1]}",
                "commands": ["docker compose restart litellm"]}
    name, shipped = LINES[alias]
    return {"source": f"{name} in .env sets it." if os.environ.get(name) else f"It is the default, as {name} isn't set.",
            "file": ".env", "line": f"{name}={os.environ.get(name) or model or shipped}",
            "commands": [GATEWAY_COMMAND]}


def _config_line(c, key: str, value: Any, command: str = APP_COMMAND) -> dict:
    """Where a config key is set: the environment when that sets it, else config.yaml on an install that has one."""
    text = "true" if value is True else str(value)
    if key in c.env:
        return {"source": f"{c.env[key]} in the server's environment sets it.", "file": ".env", "line": f"{c.env[key]}={text}",
                "commands": [command]}
    if older_install():
        in_file = cfg.get_path(cfg.load_yaml(), key) != cfg.get_path(cfg.DEFAULTS, key)
        return {"source": f"{key} in config.yaml sets it." if in_file else "It is the default.", "file": "config.yaml",
                "line": f"{key}: {text}", "commands": [command, "docker compose restart worker"]}
    name = cfg.env_name(key)
    return {"source": f"It is the default, as {name} isn't set.", "file": ".env", "line": f"{name}={text}",
            "commands": [command]}


# ---------------------------------------------------------------- what the jobs last did

def _last_call(conn, where: str, *args) -> datetime | None:
    return conn.execute(f"SELECT max(at) FROM llm_usage WHERE valid IS NOT FALSE AND {where}", args).fetchone()[0]


def _failed(conn, types: list[str], since: datetime | None) -> str | None:
    """Why the newest job of these types failed for good, when nothing has worked since: the first line."""
    row = conn.execute(
        """SELECT last_error FROM jobs WHERE type = ANY(%s) AND status = 'failed'
             AND finished_at > coalesce(%s::timestamptz, '-infinity') ORDER BY finished_at DESC LIMIT 1""",
        (types, since)).fetchone()
    return ((row[0] or "").strip().splitlines() or ["The last job failed."])[0][:240] if row else None


def _through_gateway(role: Role, conn, alias: str, routes: dict, server: str, fresh: bool) -> Role:
    """Fill in what is common to the models behind the gateway: the model, where it runs, and what is wrong with it."""
    route = routes.get(alias) or {}
    given = os.environ.get(LINES[alias][0]) if alias in LINES and not older_install() else None
    model = str(route.get("model") or "")
    role.model = short(model or given or _shipped(alias))
    role.where = {"lan": "Your own server, through the model gateway",
                  "outside": "Outside your network, through the model gateway"}.get(route.get("place") or "", "")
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
        role.note = f".env says {given}, but the model gateway still runs {model}. Run the command under Change it."
    elif route.get("has") is False:
        role.state = "failing"
        role.note = "The model server doesn't have this model." + (
            f" Download it with docker compose exec ollama ollama pull {short(model)}" if server == "ollama" else
            " Check the name, or add the model there.")
    return role


def _shipped(alias: str) -> str:
    """The model behind a name as shipped, where the .env line that would change it can be seen; "" otherwise."""
    return LINES[alias][1] if alias in LINES and not older_install() else ""


def short(model: str) -> str:
    """A model's own name, without the provider LiteLLM wants in front."""
    return model.split("/", 1)[-1]


# ---------------------------------------------------------------- the roles

def roles(conn, c) -> list[Role]:
    """Every role a model has, in the order the page shows them."""
    routes, server, fresh = _routes(conn)
    return [_reader(conn, c, routes, server, fresh), _embeddings(conn, c, routes, server, fresh),
            _comparison(conn, routes, server, fresh), _outside(conn, c, routes, server, fresh), *_scoring(conn, c),
            _names(c), _reviewer(conn, c)]


def _reader(conn, c, routes, server, fresh) -> Role:
    alias = c.get("analysis.models.local") or "local-reader"
    role = Role("reader", "Reading model", "Writes summaries, topics and follow-ups, and answers your questions. It "
                "can also check a request for names before it leaves.",
                effect="Everything written from then on uses the new model. What is already written stays until it is "
                       "next made again.")
    role.last = _last_call(conn, "route = 'local' AND model = %s AND job_type IS DISTINCT FROM 'embed'", alias)
    _through_gateway(role, conn, alias, routes, server, fresh)
    down = health.state(conn)["down_since"]
    mine = [j for j in cfg.JOB_TYPES_WITH_ROUTE if cfg.route(c, j) == "local"]
    if role.state in ("ready", "unknown") and down:
        role.state, role.note = "failing", "The model server isn't answering. Its jobs wait, and carry on once it does."
    elif role.state == "ready" and (why := _failed(conn, mine, role.last)):
        role.state, role.note = "failing", why
    if gate.reader_outside(c):
        role.note = (role.note + " " if role.note else "") + (
            "It is at an address outside your network, so it reads stand-ins only, the extra check doesn't run and the "
            "reviewing model's label tasks wait.")
    return role


def _embeddings(conn, c, routes, server, fresh) -> Role:
    alias = c.get("analysis.models.embed") or "local-embed"
    role = Role("embeddings", "Search model", "Finds the conversations closest to a question, from their summaries. It "
                "has to be an embedding model with 1,024 dimensions.",
                effect="The search index is made again in the background with the new model.")
    if not c.get("analysis.embeddings", True):
        role.state, role.note = "off", f"{cfg.env_name('analysis.embeddings')} is false, so questions find no conversations."
    role.last = _last_call(conn, "route = 'local' AND model = %s AND job_type = 'embed'", alias)
    _through_gateway(role, conn, alias, routes, server, fresh)
    if role.state == "ready" and (why := _failed(conn, ["embed_sessions"], role.last)):
        role.state, role.note = "failing", why
    return role


def _comparison(conn, routes, server, fresh) -> Role:
    role = Role("comparison", "Second reading model", "Used only while you compare two models.",
                never="Not used yet: no comparison has run", effect="Only the next comparison uses it.")
    role.last = _last_call(conn, "route = 'local' AND model = %s", COMPARISON)
    _through_gateway(role, conn, COMPARISON, routes, server, fresh)
    if role.state == "failing":  # nothing waits for it
        role.state = "unset"
    return role


def _outside(conn, c, routes, server, fresh) -> Role:
    alias = c.get("analysis.models.outside") or "outside-reader"
    role = Role("outside", "Outside model", "Does the jobs you choose under Sharing in place of your reading model. It "
                "gets stand-ins such as Person_001, never names.",
                effect="The next request uses it. What the earlier model wrote stays. The key for its provider goes in "
                       "secrets/outside_model_api_key.")
    theirs = [j for j in cfg.JOB_TYPES_WITH_ROUTE if cfg.route(c, j) == "outside"]
    if not cfg.outside_enabled(c):
        role.state, role.note = "off", "Nothing is sent to an outside model."
    elif not theirs:
        role.state, role.note = "off", "Sending is allowed, but no job is set to use it."
    role.last = _last_call(conn, "route = 'outside'")
    _through_gateway(role, conn, alias, routes, server, fresh)
    role.commands = [APP_COMMAND, *role.commands]  # the first copies a new key in
    if role.state == "ready" and (why := _failed(conn, theirs, role.last)):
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
            role.model = "A short word list" if id_ == "sentiment" else ""
            role.state = "ready" if id_ == "sentiment" else "off"
            role.note = f"The worker uses a word list, which needs no GPU, because {_backend_source(c)}. The model set " \
                        "here isn't used."
        elif not value:
            role.state, role.last = "unset", None
            role.note = "Optional. Set one up names a model that works."
        if role.state == "ready" and why:
            role.state, role.note = "failing", why
        out.append(role)
    return out


def _backend_source(c) -> str:
    key = "analysis.classifier.backend"
    return f"{c.env.get(key) or key} is {c.get(key)}"


def _names(c) -> Role:
    from .privacy import names
    role = Role("names", "Name model", "Finds people's names, so they can be replaced before anything leaves this server. "
                "Without it, no summary or conversation can be sent.", where="Your own server, in a service of its own",
                effect="The privacy checks stay shut until names caught on your own chats are measured with the new "
                       "model. docs/guides/name-model.md goes through it.")
    trained = (c.get("anonymiser.name_model.kind") or "trained") == "trained"
    role.model = "Trained on your own chats" if trained else short(str(c.get("anonymiser.name_model.gliner_model")))
    command = "docker compose --profile names up -d"
    detector = names.for_anonymiser(c)
    if detector is None:
        role.state, role.model, role.where = "unset", "", ""
        role.note = "Optional, and needed only to send something out."
        role.set_in(_config_line(c, "anonymiser.name_model.enabled", True, command))
        return role
    role.set_in(_config_line(c, "anonymiser.name_model.kind", "trained" if trained else "gliner", command))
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
                where="Outside, in the AI client you connect. It gets stand-ins, never names.",
                source="The model is chosen in that client, not by LLM_OUTSIDE.",
                effect="The next checks it answers use the new one.")
    if not any(cfg.check_route(c, j) == "mcp" for j in cfg.CHECK_JOB_TYPES):
        role.state, role.note = "off", "No check is switched on for it."
    return role


# ---------------------------------------------------------------- how long a request may take

def timeouts(c) -> dict:
    """Seconds one request to a model may take: the app's limit, the gateway's, and the lower of the two, which is
    the one that applies. The gateway's is read from the .env line that sets it, or taken as shipped."""
    app = int(float(c.get("llm.timeout_seconds") or GATEWAY_TIMEOUT))
    try:
        gateway = int(os.environ.get(TIMEOUT_LINE) or GATEWAY_TIMEOUT)
    except ValueError:
        gateway = GATEWAY_TIMEOUT
    older = older_install()
    return {"app": app, "gateway": gateway, "applies": min(app, gateway), "over": app > gateway,
            "shipped": older or not os.environ.get(TIMEOUT_LINE),
            "file": (os.environ.get("LITELLM_CONFIG") or "./litellm/config.yaml") if older else ".env",
            "line": f"request_timeout: {app}" if older else f"{TIMEOUT_LINE}={app}",
            "command": "docker compose restart litellm" if older else GATEWAY_COMMAND}


def reader_words(conn, c) -> str:
    """The reader's model in a few words, for the list of sections."""
    alias = c.get("analysis.models.local") or "local-reader"
    routes, _server, _fresh = _routes(conn)
    model = (routes.get(alias) or {}).get("model") or os.environ.get("LLM_READER") or _shipped(alias)
    return f"{short(str(model))} writes summaries" if model else "Which model does what"
