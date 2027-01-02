"""Configuration: defaults <- config.yaml <- values changed on the Settings page <- the server's environment.

config.yaml seeds the settings table, and a value changed on the Settings page wins over it. A key set in the
server's environment (TEALEAVES__ and the key's path, #271) wins over both, so a deployment kept in git stays the
source of truth; the Settings page shows such a key and can't change it.

Secrets are files in SECRETS_DIR (default /run/secrets/tealeaves), never in config.yaml or a service's environment.
With docker/docker-compose.yml, .env can hold them: only the one-off keys service gets them, to write those files (keys.py).
"""
from __future__ import annotations

import contextlib
import copy
import difflib
import functools
import json
import logging
import os
import re
import uuid
from collections import Counter
from dataclasses import dataclass, field
from datetime import date
from importlib import resources
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo, available_timezones

import psycopg
import yaml

DEFAULTS: dict[str, Any] = {
    "me": {"display_name": "Me", "telegram_user_id": None, "names": []},
    "timezone": "UTC",  # an IANA name such as Europe/Berlin; every date, hour and week is counted in it
    "import": {
        "schedule": "0 3 * * *",
        "inbox_dir": "/data/inbox",
        "inbox_poll_seconds": 60,
        "max_extract_bytes": 2 * 1024 ** 3,
        "edit_recheck_days": 7,
        "platforms": {
            "telegram": {"api_pull": False,
                         # which chats the API pull fetches (SELECTION_MODES): each chat is
                         # switched on or off on the Chats page; a new chat is pulled under all_except,
                         # left out under only, and left out but asked about under ask (the default)
                         "selection": "ask",
                         # fetch and show the pictures of the people you track or analyse, and your own (#156)
                         "profile_pictures": True},
        },
    },
    "filters": {
        "group_size_limit": 50,
        "include_channels": False,
        "include_bots": False,
        "include_saved_messages": False,
        "exclude": {"chats": []},
        "history_from": None,
    },
    "analysis": {
        "session_gap_hours": 3,
        "tracked_only_llm": True,
        "label_window_days": 180,
        "label_min_words": 2000,
        "open_loops_window_days": 90,
        "max_session_messages": 200,
        "context_tokens": None,      # the model's context per request when the server doesn't report it; None = 16,384
        "values_dictionary": None,   # path to the Personal Values Dictionary (.dic) you downloaded (#94); None = no values
        "rollup_history_runs": 10,   # rollups runs whose figures metric_rollups_history keeps (only what changed, #103; pinned runs always kept); 0 = off
        "llm_hours": None,           # e.g. "01:00-07:00": model jobs wait outside these hours; None = any time
        "retrieval": False,  # #87: long jobs read the closest and a spread of conversations, not the newest
        "retrieval_sessions": 200,
        "topics_max": 15,  # #69: a person with more topics than this gets them grouped by meaning, to at most this many
        "topics_group_distance": 0.2,  # #69: topics closer than this cosine distance always merge
        "ask_sessions": 12,  # #68: conversation summaries a question's answer reads at most
        "model_slots": 1,  # model jobs the worker runs at once (#90); match llama-server's --parallel
        "summary_min_messages": 1,  # conversations shorter than this get no summary (#89); 1 summarises all
        "own_model_reads": "names",  # names or stand_ins: what your own model reads (anything sent out: stand-ins)
        "embeddings": True,
        "classifier": {
            "backend": "transformers",  # transformers or lexicon (no-GPU fallback, for tests)
            "sentiment_model": "cardiffnlp/twitter-xlm-roberta-base-sentiment",
            # e.g. tabularisai/multilingual-emotion-classification (#19); then `tealeaves rescore`
            "emotion_model": None,
            # e.g. s-nlp/mdistilbert-base-formality-ranker (#18), read on English messages; then `tealeaves rescore`
            "formality_model": None,
            "batch_size": 64,
            "device": "auto",
            "half_precision": False,  # on the GPU only; turn on once `tealeaves sentiment-check` agrees (#88)
        },
        "routes": {
            "session_summary": "local",
            "open_loops": "local",
            "topics": "local",
            "person_labels": "local",
            "self_profile": "local",
            "ask": "local",
        },
        "models": {
            "local": "local-reader",
            "outside": "outside-reader",
            "embed": "local-embed",
        },
        # enabled: whether any job may use the outside model. None (unset) means "yes if any route is outside",
        # so a config.yaml written before this key keeps working; the settings page stores true or false.
        # privacy_level: careful, own_decision or as_written (privacy/level.py, #595), and mcp.privacy_level for connected apps.
        "outside": {"enabled": None, "privacy_level": "careful", "require_preview": "per_job_type",
                    "monthly_token_budget": 2_000_000},
    },
    "anonymiser": {
        # regions (#204): the countries whose own patterns the anonymiser also runs, such as ["sg"] for Singapore's
        # towns, phone numbers, NRIC and FIN, postal codes and block and unit numbers. Empty: only the general
        # patterns (emails, URLs, international phone numbers, street addresses, codes, dates).
        "regions": [],
        "dates": "relative",
        "llm_sweep": True,        # the extra check of all text that leaves, which the privacy gate needs (#453)
        "llm_sweep_mcp": False,   # and of answers to connected apps that have only figures in them
        "without_own_model": False,  # with LLM_READER=none: go without the extra check, as there is no model of your own to make it (#8)
        "presidio": True,
        # The name-detection model (#67), served by the names container (`tealeaves names`). enabled: the anonymiser
        # asks it, and refuses anything that would leave the server while it doesn't answer. kind: trained (the
        # weights `tealeaves names-train` writes to path, once) gliner2 (an off-the-shelf model, the baseline)
        # or gliner (the one before it, whose model gliner_model names).
        # threshold: None = names.thresholds, by the kind.
        # device: cpu leaves the GPU to the local language model; auto or cuda uses the GPU.
        "name_model": {"enabled": False, "url": "http://names:8082", "kind": "trained", "path": "/models/names/v1",
                       "gliner_model": "urchade/gliner_multi-v2.1", "threshold": None, "device": "cpu",
                       "timeout_seconds": 60},
        # The gate before free text leaves (#3, privacy/gate.py): the latest `anonymiser-eval --archive`, run with
        # the extra check and the name model, must have read at least min_mentions names, caught min_recall of them
        # and be at most max_age_days old. Set min_recall from the baseline measured first (#67).
        "gate": {"min_recall": 0.95, "min_mentions": 100, "max_age_days": 30},
    },
    # model_server: where the local models run, read on each LLM run to record which weights were used.
    # kind: ollama (the bundled one), openai (any OpenAI-compatible server) or none. url: the server's address;
    # unset, the address docker-compose.yml gives the reader model (runs.model_server, #397), else the bundled
    # Ollama (http://ollama:11434) for kind ollama. llm.ollama_url is its retired name (#162).
    # temperature: every call but ratings; rating_temperature: person labels and your profile (ratings
    # use 0). json_schema, cache_prompt and thinking come with the model switch (#82) and act on the local
    # route only: the job's JSON schema in response_format, so the server keeps the answer to it; llama-server's
    # prompt cache; thinking "off" for a model that thinks by default (Qwen4).
    # model_server.ids: the model server's own id for a LiteLLM alias, when LiteLLM can't say (#187), e.g.
    # {"local-reader": "tealeaves-reader"}; a shared llama-server router lists other apps' models too.
    "llm": {"base_url": "http://litellm:4000/v1", "model_server": {"kind": "ollama", "url": None, "ids": {}},
            "timeout_seconds": 600,
            "temperature": 0.2, "rating_temperature": 0.0, "json_schema": False, "cache_prompt": False,
            "thinking": None},
    "metrics": {
        "victoriametrics_url": "",  # where the figures for the dashboards go (metrics.push.address); empty = nowhere
        "push_after_import": True,
        "min_messages_for_series": 20,
    },
    # internal_url (#17): where the API reaches the MCP server inside the stack, such as http://mcp:8081; set, the
    # The Apps page asks its /healthz each time it opens. Empty: the page goes by the MCP server's heartbeat.
    "mcp": {"enabled": True, "privacy_level": "careful", "rate_limit_per_minute": 60, "public_url": "", "internal_url": "",
            "calls_keep_days": 180,  # the record of each call is kept this many days; 0 keeps it all (#252)
            "server_token": True},  # whether the mcp_token secret, if there is one, still works (#372)
    # where `tealeaves export-run` and the Export button write a run's Parquet files (#9); ./data/runs on the server
    "exports": {"runs_dir": "/data/runs"},
    # sign-in (#6): how long a session lasts without use; the single sign-on (OIDC) setup is in Settings, Account, Sign-in
    "auth": {"session_days": 7, "session_max_days": 30},
    # where profile pictures are kept (#270): database (the default) or s3. In S3 each picture is encrypted with a
    # key of its own, which stays in the database, under a random name. s3 also needs storage.s3.endpoint and bucket
    # and the secret files s3_access_key and s3_secret_key; until all are set, pictures stay in the database.
    "storage": {"photos": "database",
                "s3": {"endpoint": "", "bucket": "", "prefix": "photos/", "region": "us-east-1"}},
}

# Keys the web UI may change (stored in the settings table with source='ui'). The settings page
# (api/settings_page.py) says what each one does.
UI_KEYS = {
    "analysis.outside.privacy_level",
    "mcp.privacy_level",
    "mcp.server_token",
    "analysis.routes.check_labels",
    "analysis.routes.check_short",
    "analysis.routes.check_pairs",
    "analysis.routes.check_traits",
    "analysis.routes.check_politeness",
    "me.names",
    "me.telegram_user_id",
    "import.platforms.telegram.api_pull",
    "import.platforms.telegram.selection",
    "import.platforms.telegram.profile_pictures",
    "import.schedule",
    "import.edit_recheck_days",
    "filters.group_size_limit",
    "filters.include_channels",
    "filters.include_bots",
    "filters.include_saved_messages",
    "filters.history_from",
    "analysis.tracked_only_llm",
    "analysis.session_gap_hours",
    "analysis.label_window_days",
    "analysis.label_min_words",
    "analysis.open_loops_window_days",
    "analysis.max_session_messages",
    "analysis.summary_min_messages",
    "analysis.rollup_history_runs",
    "analysis.llm_hours",
    "analysis.own_model_reads",
    "analysis.outside.enabled",
    "analysis.outside.require_preview",
    "analysis.outside.monthly_token_budget",
    "anonymiser.llm_sweep",
    "anonymiser.llm_sweep_mcp",
    "anonymiser.without_own_model",
    "anonymiser.presidio",
    "anonymiser.dates",
    "llm.timeout_seconds",
    "metrics.min_messages_for_series",
}

# Jobs that only your own model does, whatever their route says (#400): a question you ask never goes to another one. The only
# exception is an install that says it has none (reader_left_out), where the outside model may do them (#8). Their keys stay,
# as config.yaml files hold them, and any other value is read as local (Config.load).
OWN_MODEL_ONLY = {"analysis.routes.ask": "ask"}
JOB_TYPES_WITH_ROUTE = tuple(k for k in DEFAULTS["analysis"]["routes"] if k not in OWN_MODEL_ONLY.values())
UI_KEYS |= {f"analysis.routes.{k}" for k in JOB_TYPES_WITH_ROUTE} | set(OWN_MODEL_ONLY)

WITHOUT_OWN_MODEL = "anonymiser.without_own_model"  # means something only there too (without_own_model)


def outside_jobs() -> tuple[str, ...]:
    """The jobs that may be set to the outside model here."""
    return (*JOB_TYPES_WITH_ROUTE, *(OWN_MODEL_ONLY.values() if reader_left_out() else ()))


def outside_enabled(c: "Config") -> bool:
    """Whether any job may use the outside model. Unset means yes only if some job is routed to the reviewing model."""
    on = c.get("analysis.outside.enabled")
    if on is None:
        return any(c.get(f"analysis.routes.{j}") == "outside" for j in outside_jobs())
    return on is True  # as Config.load leaves it (CAREFUL)


# The kinds of check the reviewing model does through the tealeaves MCP server's check tools (#41), with the reviewing model as the MCP client:
# work kind -> the Checks batch kind it labels. Each is mcp or none (a model can't be checked against its own labels,
# so there is no local choice), switched on the Settings page and off until you switch it on.
CHECK_JOB_TYPES = {"check_labels": "session_labels", "check_short": "short_sessions", "check_pairs": "pairs",
                   "check_traits": "traits", "check_politeness": "politeness"}


def check_route(c: "Config", job_type: str) -> str:
    """mcp or none for a kind of check. mcp only when it is switched on and the MCP server is on (mcp.enabled)."""
    if c.get(f"analysis.routes.{job_type}") != "mcp":
        return "none"
    return "mcp" if c.get("mcp.enabled", True) else "none"


def whole(c: "Config", key: str) -> int:
    """A setting that is a whole number, as the jobs read it, and its default when it isn't one: a page says what it can
    where a job stops and names the setting."""
    default = get_path(DEFAULTS, key)
    try:
        return int(c.get(key) or default)
    except (TypeError, ValueError):
        return default


def route(c: "Config", job_type: str) -> str:
    """Where a job runs: outside only when its route says so and sending to an outside model is on."""
    wanted = c.get(f"analysis.routes.{job_type}") if job_type in outside_jobs() else "local"
    return "outside" if wanted == "outside" and outside_enabled(c) else "local"


def _zone_set(c: "Config") -> str:
    """timezone as it is written, UTC when it is unset or empty."""
    return str(c.get("timezone") or "").strip() or DEFAULTS["timezone"]


def tz_name(c: "Config") -> str:
    """The time zone every figure is counted in (#204): the one that timezone names, under the name that the database
    knows (known_zone), and UTC when it is unset or names none."""
    return _zone_set(c) if c.zone is None else c.zone or DEFAULTS["timezone"]


def unknown_zone(c: "Config") -> str:
    """timezone as it is written when it names no zone that is known, so that UTC is used in its place, or nothing."""
    return _zone_set(c) if c.zone == "" else ""


_zones: dict[str, str] = {}  # each name looked up since this process started, and what known_zone said


def known_zone(conn, name: str) -> str:
    """The name to use for a time zone, one that Postgres and Python both know (#625): the name itself, the current one for
    an older name (US/Eastern is America/New_York), which Python knows and the Postgres image doesn't, or nothing
    when it names no zone. Looked up once for each name, as Postgres reads all its zone files for the list."""
    if name not in _zones:
        known = {r[0] for r in conn.execute("SELECT name FROM pg_timezone_names")} & available_timezones()
        found = name
        while found and found not in known:
            found = _current_names().get(found, "")
        _zones[name] = found
    return _zones[name]


# Older names that the IANA database keeps as zones of their own, with the clock of these since 1967
_US_ZONES = {"EST5EDT": "America/New_York", "CST6CDT": "America/Chicago", "MST7MDT": "America/Denver",
             "PST8PDT": "America/Los_Angeles"}


@functools.cache
def _current_names() -> dict[str, str]:
    """{an older name of a time zone: the name it stands for now}: the links in the IANA database, as the tzdata package
    has it, and _US_ZONES."""
    lines = (resources.files("tzdata") / "zoneinfo" / "tzdata.zi").read_text().splitlines()
    return _US_ZONES | {older: now for _, now, older in (line.split() for line in lines if line.startswith("L "))}


def tz(c: "Config") -> ZoneInfo:
    return ZoneInfo(tz_name(c))


def _deep_merge(base: dict, override: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in (override or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def flatten(d: dict, prefix: str = "") -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in d.items():
        key = f"{prefix}{k}"
        if isinstance(v, dict) and v and not key.endswith("exclude"):
            out.update(flatten(v, key + "."))
        else:
            out[key] = v
    return out


def set_path(d: dict, dotted: str, value: Any) -> None:
    parts = dotted.split(".")
    cur = d
    for p in parts[:-1]:
        if not isinstance(cur.get(p), dict):  # not there, or a value that is no map, which what is set here replaces
            cur[p] = {}
        cur = cur[p]
    cur[parts[-1]] = value


def get_path(d: dict, dotted: str, default: Any = None) -> Any:
    cur: Any = d
    for p in dotted.split("."):
        if not isinstance(cur, dict) or p not in cur:
            return default
        cur = cur[p]
    return cur


ONCE = ("filters", "exclude", "chats", "history_from")  # an earlier one could keep a chat out (#639)


class Repeated(list):
    """The values of a name that a map has more than once. No setting of ONCE takes such a list."""


yaml.SafeDumper.add_representer(Repeated, yaml.SafeDumper.represent_list)


class _YamlLoader(yaml.SafeLoader):
    """YAML with each date and time as the text that is written, quotes or not (#635): 2020-01-01 is no date object, which
    the settings table can't hold, and 13:30 isn't 810. A name of ONCE that a map has more than once, of which YAML keeps the
    last alone, has all its values, as a Repeated."""

    def construct_mapping(self, node, deep=False):
        all_of = {name: values for name in ONCE if len(values := [v for k, v in node.value if k.value == name]) > 1}
        out = super().construct_mapping(node, deep=deep)
        return out | {name: Repeated(self.construct_object(v, deep=True) for v in values) for name, values in all_of.items()}


def _number(read):
    """A number, or the text that is written when it is a time or no number at all (0x_)."""
    def construct(loader, node):
        with contextlib.suppress(ValueError):
            if ":" not in node.value:
                return read(loader, node)
        return loader.construct_yaml_str(node)
    return construct


_YamlLoader.add_constructor("tag:yaml.org,2002:timestamp", yaml.SafeLoader.construct_yaml_str)
_YamlLoader.add_constructor("tag:yaml.org,2002:int", _number(yaml.SafeLoader.construct_yaml_int))
_YamlLoader.add_constructor("tag:yaml.org,2002:float", _number(yaml.SafeLoader.construct_yaml_float))


def read_yaml(source) -> Any:
    """The value of a text or an open file. An error names the file and the place in it."""
    return yaml.load(source, Loader=_YamlLoader)  # a SafeLoader


@functools.lru_cache(maxsize=1)
def _names_in(text: bytes) -> tuple[frozenset[str], frozenset[str], tuple]:
    """The settings, and the maps that hold them, that a config.yaml has, and those it has more than once (#647), also when
    each is in a map of its own that is there twice. A value in place of a map, such as outside: false, has each key of
    CAREFUL that goes under it. The last is each value of LIMIT."""
    seen: Counter[tuple[str, ...]] = Counter()  # a name as it is written, as one with dots is another than the setting
    limits = []

    def walk(node, above: tuple[str, ...]) -> None:
        if isinstance(node, yaml.MappingNode):
            for k, v in node.value:
                if isinstance(k, yaml.ScalarNode) and k.tag != "tag:yaml.org,2002:merge":
                    seen[names := (*above, k.value)] += 1
                    key = ".".join(names)
                    read_as = _retired_as(key) or key
                    if read_as == LIMIT and isinstance(v, yaml.ScalarNode):
                        limits.append(_YamlLoader(b"").construct_object(v))
                    if not isinstance(get_path(DEFAULTS, read_as), dict):
                        continue  # so that an alias of itself ends
                    if isinstance(v, yaml.MappingNode):
                        walk(v, names)
                    elif v.value and v.tag != "tag:yaml.org,2002:null":
                        seen.update((*names, *k[len(read_as) + 1:].split(".")) for k in CAREFUL if _under(k, read_as))

    walk(yaml.compose(text, Loader=_YamlLoader), ())
    return frozenset(map(".".join, seen)), frozenset(".".join(names) for names, n in seen.items() if n > 1), tuple(limits)


def _names() -> tuple[frozenset[str], frozenset[str], tuple]:
    return _names_in(config_path().read_bytes()) if has_yaml() else (frozenset(), frozenset(), ())


def more_than_once() -> frozenset[str]:
    return _names()[1]


def config_path() -> Path:
    return Path(os.environ.get("TEALEAVES_CONFIG", "/config/config.yaml"))


def has_yaml() -> bool:
    """Whether this install has a config.yaml. One set up since 0.13.0 has .env alone, so nothing may send its owner there."""
    return config_path().exists()


def older_install() -> bool:
    """Whether this runs from app/docker-compose.yml, where a key is a file and never a line in .env, and the model
    gateway's models are in a file of its own, so that pages can say where one goes. That file names a config.yaml,
    whether or not there is one. The demo isn't one, though its pictures are taken with a config.yaml."""
    return "TEALEAVES_CONFIG" in os.environ and os.environ.get("TEALEAVES_DEMO") != "1"


def reader_left_out() -> bool:
    """Whether LLM_READER=none in .env says that there is no reading model of your own (#296): the gateway then lists no
    local-reader. app/docker-compose.yml has a file of the gateway's own for that, and doesn't read the line."""
    return not older_install() and (os.environ.get("LLM_READER") or "").strip().lower() == "none"


def without_own_model(c: "Config") -> bool:
    """Whether the checks of what leaves go without the extra check, which only a model of your own makes (#8). It takes both: LLM_READER=none
    says that there is none, and you said in Settings that the other checks are to do. A model of yours that is down, or that is
    there again, never brings it about, and only true itself counts."""
    return c.get(WITHOUT_OWN_MODEL) is True and reader_left_out()


def secrets_dir() -> Path:
    return Path(os.environ.get("SECRETS_DIR", "/run/secrets/tealeaves"))


def secret_env_name(name: str) -> str:
    """The environment variable that may give a secret file's path instead (#271): TEALEAVES_SECRET_<NAME>_FILE, with
    the name in capitals and anything but letters and digits as an underscore (session.key: TEALEAVES_SECRET_SESSION_KEY_FILE)."""
    return "TEALEAVES_SECRET_" + re.sub(r"[^A-Z0-9]", "_", name.upper()) + "_FILE"


def secret_file(name: str) -> Path:
    """The file read_secret reads for a name, whether or not it is there."""
    if elsewhere := (os.environ.get(secret_env_name(name)) or "").strip():
        return Path(elsewhere)
    p, alt = secrets_dir() / name, secrets_dir() / name.replace(".", "_")
    return alt if not p.exists() and alt.exists() else p


class SettingError(ValueError):
    """A setting has a value that can't be used. The message names the setting and that value only, so it may be kept and
    shown (model_errors.told)."""


class SecretMissing(RuntimeError):
    """A secret that is needed isn't there. The message is its path."""


def read_secret(name: str, required: bool = True) -> str | None:
    """The secret in SECRETS_DIR/<name>, or in the file TEALEAVES_SECRET_<NAME>_FILE names (secret_env_name), for a
    secret kept elsewhere. A secret's value never comes from this process's environment, which docker inspect and logs
    can show. A name with dots (pseudonym.key) is also found with underscores (pseudonym_key), for secret stores that only
    allow letters, digits and underscores in file names. The name as given wins when both exist. An empty file counts
    as not set."""
    p = secret_file(name)
    value = p.read_text().strip() if p.is_file() else ""
    if not value:  # missing, or empty: tools/make_secrets.sh creates unused secrets as empty files (#208)
        if required:
            raise SecretMissing(f"secret file missing or empty: {p}")
        return None
    return value


def same_server(a: str, b: str) -> bool:
    """Whether two addresses are of one server, whatever path they have. False for one that is no address."""
    try:
        one, other = urlsplit(a), urlsplit(b)
        return bool(one.hostname) and (one.scheme, one.hostname, one.port) == (other.scheme, other.hostname, other.port)
    except ValueError:  # such as an IPv6 address with a bracket missing
        return False


def server_key(url: str) -> str | None:
    """The key for the model server at url, if it needs one. The reader's own only goes to the address that
    docker-compose.yml sends the reader to, and the shared one not there when that is the reader's own address (#397)."""
    if same_server(url, os.environ.get("READER_API_BASE") or ""):
        own = read_secret("llm_reader_api_key", required=False)
        if own or os.environ.get("READER_OWN_SERVER"):
            return own
    return read_secret("model_server_api_key", required=False)


# Retired config keys (docs/reference/stability.md): the old key -> (the key it is read as, the release that
# retired it). A retired key keeps working, with a warning: from 1.0.0 until the next major release, before it for one
# minor release (#284). The route value claude (now outside) was retired with analysis.claude.
RETIRED_KEYS = {
    "analysis.claude": ("analysis.outside", "0.10.2"),
    "analysis.models.claude": ("analysis.models.outside", "0.10.2"),
    "llm.ollama_url": ("llm.model_server.url", "0.12.0"),
}
_OLD_ROUTE = "claude"
_warned_old_names = False
_warned_unknown = False


def upgrade_old_names(data: dict) -> list[str]:
    """Rename the retired keys and route values of an older config.yaml in place (RETIRED_KEYS). A new key set beside
    its old one wins. Returns the old names found, so the caller can say so."""
    found: list[str] = []
    llm = data.get("llm")
    if isinstance(llm, dict) and "ollama_url" in llm:
        found.append("llm.ollama_url")
        old = llm.pop("ollama_url")
        server = llm.get("model_server")
        server = server if isinstance(server, dict) else {}
        # it was only ever read for the bundled kind, so it says nothing about another kind's server
        if old and not server.get("url") and (server.get("kind") or "ollama") == "ollama":
            llm["model_server"] = {**server, "url": old}
    analysis = data.get("analysis")
    if not isinstance(analysis, dict):
        return found
    if "claude" in analysis:
        old = analysis.pop("claude")
        found.append("analysis.claude")
        if isinstance(old, dict):
            new = analysis.get("outside")
            if new is None or new == "" or isinstance(new, dict):  # any other value, such as false, stays (_take_care)
                analysis["outside"] = _deep_merge(old, new or {})
    models = analysis.get("models")
    if isinstance(models, dict) and "claude" in models:
        found.append("analysis.models.claude")
        old = models.pop("claude")
        models.setdefault("outside", old)
    routes = analysis.get("routes")
    if isinstance(routes, dict):
        for job, value in routes.items():
            if value == _OLD_ROUTE:
                routes[job] = "outside"
                found.append(f"analysis.routes.{job}: {_OLD_ROUTE}")
    return found


def public_keys() -> set[str]:
    """The config keys 1.x keeps (docs/reference/stability.md): every key with a default, and the Settings page's keys."""
    return set(flatten(DEFAULTS)) | UI_KEYS


def _open(dotted: str) -> bool:
    """Whether any key may go under dotted: a map with no default keys (llm.model_server.ids) or an exclude list."""
    value = get_path(DEFAULTS, dotted)
    return dotted.endswith("exclude") or (isinstance(value, dict) and not value)


def unknown_keys(data: dict) -> list[str]:
    """The keys in a config.yaml (after upgrade_old_names) that tealeaves doesn't read: a misspelling, or a key
    retired so long ago that it is no longer read as its new name, or a key written with dots as one name (#647)."""
    return sorted(key for key, _ in _not_read(data))


def _not_read(data: dict) -> list[tuple[str, Any]]:
    """unknown_keys, each with its value."""
    known = public_keys()
    out: list[tuple[str, Any]] = []

    def walk(d: dict, prefix: str) -> None:
        for k, v in d.items():
            key = f"{prefix}{k}"
            if key in known and "." not in str(k):
                continue
            if "." not in str(k) and isinstance(v, dict) and v and any(p.startswith(f"{key}.") for p in known):
                walk(v, key + ".")
            else:
                out.append((key, v))

    walk(data or {}, "")
    return out


def _file() -> dict:
    """What config.yaml says, as it is written; nothing when there is none."""
    if not has_yaml():
        return {}
    with config_path().open("rb") as f:
        data = read_yaml(f) or {}
    if not isinstance(data, dict):
        raise SettingError("config.yaml has no settings that can be read. Each is a name, a colon, a space and a value, such as "
                           "timezone: Europe/Berlin.")
    return data


def is_set(c: "Config", dotted: str) -> bool:
    """Whether the environment or config.yaml sets a key, to its default too: what tells a choice from a default."""
    return dotted in c.env or get_path(_file(), dotted, _ABSENT) is not _ABSENT


def in_yaml(key: str) -> bool:
    """Whether config.yaml itself has this top-level key: load_yaml has every default in it too."""
    return key in _file()


def own_yaml() -> dict:
    """What config.yaml sets, without the defaults. Retired names are read as the new ones."""
    global _warned_old_names, _warned_unknown
    data = _file()
    now = {k: new for k, (new, _) in RETIRED_KEYS.items()}
    if not isinstance(get_path(data, "analysis.claude", {}), dict):
        now["analysis.claude"] = _that_works("analysis.outside")
    found = upgrade_old_names(data)
    log = logging.getLogger(__name__)
    if found and not _warned_old_names:
        _warned_old_names = True
        log.warning("config.yaml uses retired names, read as the new ones: %s. Rename them; a retired name stops "
                    "working in a later release (docs/reference/stability.md).",
                    ", ".join(f"{k} (now {now[k]})" if k in now else f"{k} (now outside)"
                              for k in found))
    unknown = unknown_keys(data)
    if unknown and not _warned_unknown:
        _warned_unknown = True
        log.warning("config.yaml has keys tealeaves doesn't read: %s. Check their spelling against "
                    "config.example.yaml. A name with dots in it sets nothing: write each part on a line of its own, "
                    "indented under the one before.", ", ".join(unknown))
    several = more_than_once()
    names = ", ".join(sorted(key for key in several if not any(_under(key, k) for k in several - {key})
                             # which stops imports, or counts as the careful choice, and is named there
                             and not isinstance(get_path(data, key), Repeated) and (_retired_as(key) or key) not in CAREFUL))
    if names and f"several:{names}" not in _warned_env:
        _warned_env.add(f"several:{names}")
        log.warning("config.yaml has these names more than once, and only the last of each is read: %s. Put what "
                    "belongs under one name together, and take the others out.", names)
    return data


def no_gpu() -> bool:
    """Whether GPU in .env is empty. A compose file that doesn't pass it on is one for a graphics card."""
    return not os.environ.get("TEALEAVES_GPU", "nvidia")


def load_yaml() -> dict:
    return _deep_merge(defaults_here(), own_yaml())


def yaml_alone() -> dict:
    """What load_yaml gives, with the careful choice for each of CAREFUL that can't be read: what holds when nothing is
    saved and no variable is set."""
    data = load_yaml()
    _take_care(copy.deepcopy(data), data, EnvSettings(), {})
    return data


def defaults_here() -> dict:
    """DEFAULTS, with the word list in place of the mood model where the compose file says there is no graphics card
    (GPU in .env, #369): on a processor the model would take days for a long history. A backend you set wins."""
    if not no_gpu():
        return DEFAULTS
    return _deep_merge(DEFAULTS, {"analysis": {"classifier": {"backend": "lexicon"}}})


# --------------------------------------------------------------------------------------------------- environment
# Any config key can be set in the server's environment (#271), so a docker compose file can set up and own a
# deployment: TEALEAVES__ and the key's dotted path in capitals, each dot written as a double underscore
# (storage.photos is TEALEAVES__STORAGE__PHOTOS; single underscores stay part of a name). Values are read as YAML
# (true, 42, [a, b]); a key whose default is text keeps exactly what was written. The environment wins over
# config.yaml and the Settings page. docs/install/settings.md has examples, and docs/reference/stability.md keeps these
# names with the keys.
ENV_PREFIX = "TEALEAVES__"
_warned_env: set[str] = set()


def env_name(dotted: str) -> str:
    """The environment variable that sets a config key: TEALEAVES__ANALYSIS__TRACKED_ONLY_LLM for
    analysis.tracked_only_llm."""
    return ENV_PREFIX + dotted.upper().replace(".", "__")


@dataclass
class EnvSettings:
    """What the environment sets: {key: value}, and the names it couldn't use, for the log and for Status."""
    values: dict[str, Any] = field(default_factory=dict)
    names: dict[str, str] = field(default_factory=dict)      # key -> the variable that set it
    retired: list[str] = field(default_factory=list)          # "OLD (now NEW)"
    unknown: list[str] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)
    limits: list = field(default_factory=list)                # each value of LIMIT, also one that another wins over


# What read_yaml raises for a text that is no YAML, or whose tag doesn't fit its value, such as !!bool a
NOT_READ = (yaml.YAMLError, ValueError, LookupError, TypeError, RecursionError)


def _env_value(dotted: str, raw: str) -> Any:
    """A variable's text as the key's value, or ValueError saying what is wrong with it."""
    default = 0.5 if dotted == "anonymiser.name_model.threshold" else get_path(DEFAULTS, dotted, _ABSENT)  # a number, not set
    as_it_is = dotted in CAREFUL or any(_under(dotted, key) for key in KEEPS_OUT)
    if isinstance(default, str):
        return raw  # text as written: a schedule, a time zone or an address isn't read as YAML
    try:
        value = read_yaml(raw) if raw.strip() else None
    except NOT_READ:
        if as_it_is:
            return raw
        raise ValueError("isn't valid YAML") from None
    if as_it_is:  # _unread or _take_care says what is wrong with it
        return value
    want = {bool: "true or false", int: "a whole number", float: "a number", list: "a list such as [a, b]",
            dict: "a map such as {a: b}"}
    if default is _ABSENT or default is None or value is None:
        return value
    kind = bool if isinstance(default, bool) else type(default)
    ok = (isinstance(value, bool) if kind is bool
          else isinstance(value, int) and not isinstance(value, bool) if kind is int
          else isinstance(value, (int, float)) and not isinstance(value, bool) if kind is float
          else isinstance(value, kind))
    if not ok:
        raise ValueError(f"takes {want.get(kind, kind.__name__)}")
    return value


def _under(dotted: str, key: str) -> bool:
    return dotted == key or dotted.startswith(key + ".")


def _env_key(name: str) -> str:
    return name[len(ENV_PREFIX):].lower().replace("__", ".")


def _retired_as(dotted: str) -> str | None:
    """The key a retired key (or a key under one) is read as now, or None."""
    for old, (new, _) in RETIRED_KEYS.items():
        if dotted == old or dotted.startswith(old + "."):
            return new + dotted[len(old):]
    return None


def _that_works(key: str) -> str:
    """A key, or for the name of a group of them the first of CAREFUL in it, as the group's name takes no value."""
    return next((k for k in CAREFUL if k.startswith(key + ".")), key)


COMPOSE_SETTINGS = "SETTINGS_FROM_COMPOSE"
LIMIT_IN_ENV = "LIMIT_FROM_ENV_FILE"  # the line in .env for LIMIT, when one from Compose takes its place


def take_compose_settings(environ=None) -> None:
    """Settings set in the environment that runs Compose, which docker/docker-compose.yml passes on as NAME=value lines in
    one variable (#369): each one that is set, also to nothing, takes the place of the same name from .env. Compose can't
    do both itself: a name listed without a value also hides the one in .env when Compose was given another --env-file."""
    environ = os.environ if environ is None else environ
    for m in re.finditer(r"^((?:TEALEAVES|LLM)_[A-Z0-9_]+)=(.*(?:\n(?!(?:TEALEAVES|LLM)_[A-Z0-9_]+=).*)*)",
                         environ.get(COMPOSE_SETTINGS) or "", re.M):
        key, value = _env_key(m[1]), m[2].strip()
        if not value and (_retired_as(key) or key) in CAREFUL:
            value = m[2].partition("\n")[0]  # spaces alone stay, which from_env looks at
            if not value:  # an empty one of those is as if it weren't there
                continue
        if (_retired_as(key) or key) == LIMIT and _tokens(_env_limit(before := environ.get(m[1], ""))):
            environ[LIMIT_IN_ENV] = before
        environ[m[1]] = value


def _env_limit(raw: str) -> Any:
    with contextlib.suppress(ValueError, LookupError):
        return _env_value(LIMIT, raw)


def from_env(environ=None) -> EnvSettings:
    """The config keys the environment sets (TEALEAVES__*), read afresh each time: a few dictionary lookups."""
    environ = os.environ if environ is None else environ
    out = EnvSettings(limits=[_env_limit(environ.get(LIMIT_IN_ENV, ""))])
    known = public_keys()
    names = [n for n in environ if n.startswith(ENV_PREFIX) and n != ENV_PREFIX]
    # current names first, so a new name set beside its retired one wins
    for name in sorted(names, key=lambda n: (_retired_as(_env_key(n)) is not None, n)):
        raw, dotted = str(environ[name]), _env_key(name)
        if (new := _retired_as(dotted)) is not None:
            out.retired.append(f"{name} (now {env_name(_that_works(new))})")
            dotted = new
        if dotted == LIMIT:
            out.limits.append(_env_limit(raw))
        if new in out.values:
            continue
        if dotted not in known and not any(dotted.startswith(f"{o}.") for o in known if _open(o)):
            if raw.strip() and (under := [key for key in CAREFUL if _under(key, dotted)]):
                for key in under:  # a value in place of a map, which none of them can take; one set by its own name wins
                    out.values.setdefault(key, [])  # the name says it, so not the value
                    out.names.setdefault(key, name)
                with contextlib.suppress(*NOT_READ):
                    value = read_yaml(raw)
                    out.limits += [get_path(value, k[len(dotted) + 1:]) for k in (LIMIT, OLD_LIMIT) if _under(k, dotted)]
            else:
                out.unknown.append(name)
            continue
        try:
            value = _env_value(dotted, raw)
        except ValueError as e:
            out.problems.append(f"{name} {e}")
            continue
        if dotted in CAREFUL:
            if re.fullmatch(r"['\"\s]+", raw):  # quotes or spaces alone can't be read
                value = raw
            elif value is None or value == "":  # not there: what is set elsewhere holds
                continue
        if dotted.startswith("analysis.routes.") and value == _OLD_ROUTE:
            out.retired.append(f"{name}={_OLD_ROUTE} (now outside)")
            value = "outside"
        out.values[dotted] = value
        out.names[dotted] = name
    return out


def _warn_env(env: EnvSettings) -> None:
    log = logging.getLogger(__name__)
    for kind, items, words in (
            ("retired", env.retired, "The environment uses retired names, read as the new ones: %s. Rename them; a "
                                     "retired name stops working in a later release (docs/reference/stability.md)."),
            ("unknown", env.unknown, "The environment sets names tealeaves doesn't read: %s. Check their spelling "
                                     "against docs/reference/settings.md."),
            ("problems", env.problems, "The environment sets values tealeaves can't use, so those keys keep their "
                                       "config.yaml or Settings value: %s.")):
        text = ", ".join(items)
        if items and f"{kind}:{text}" not in _warned_env:
            _warned_env.add(f"{kind}:{text}")
            log.warning(words, text)


def _keep_local(data: dict, env: dict[str, str], saved: dict) -> dict[str, str]:
    """Set the routes of OWN_MODEL_ONLY to local, and say which asked for something else: {key: where}. None does where no model
    of your own could do them."""
    out = {}
    if reader_left_out():
        return out
    for key, job in OWN_MODEL_ONLY.items():
        if get_path(data, key) in ("local", None):
            continue
        set_path(data, key, "local")
        out[key] = env.get(key) or ("Settings" if key in saved else "config.yaml")
        if f"local:{key}:{out[key]}" not in _warned_env:
            _warned_env.add(f"local:{key}:{out[key]}")
            logging.getLogger(__name__).warning(
                "%s (set in %s) asks for another model, but your own model does this job, so it is read as local.",
                key, out[key])
    return out


def _warn_zone(c: "Config") -> None:
    if (name := unknown_zone(c)) and f"zone:{name}" not in _warned_env:
        _warned_env.add(f"zone:{name}")
        logging.getLogger(__name__).warning("timezone is %s, which is no time zone that tealeaves knows, so every date "
                                            "and time is in UTC. Use a name such as Europe/Berlin.", name)


def _is_chat_list(value: Any) -> bool:
    """Whether filters.exclude is unset or {chats: [ids]}. An id is a number, as Telegram's exports have it, or what
    telegram_html.title_hash makes of a chat's name. Any other entry would match no chat. A name beside chats: is fine
    while it is empty, as people: was in the example before 0.6.0."""
    if value is None or value == []:
        return True
    if not isinstance(value, dict) or any(v not in ([], {}) and (k, v) != ("people", None) for k, v in value.items() if k != "chats"):
        return False
    ids = value.get("chats")
    return ids is None or isinstance(ids, list) and all(
        type(x) is int and x > 0 or type(x) is str and re.fullmatch(r"[1-9][0-9]*|html-[0-9a-f]{16}", x) for x in ids)


def _is_start_date(value: Any) -> bool:
    """Whether filters.history_from is unset or a day written as 2020-01-01, as it is compared with each message's as text."""
    if value is None or isinstance(value, str) and not value.strip():
        return True
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        return False
    with contextlib.suppress(ValueError):
        return bool(date.fromisoformat(value))
    return False


# How the Telegram pull picks chats: what each one does is in telegram_account.py.
SELECTION_MODES = ("all", "only", "all_except", "ask")


def _is_selection(value: Any) -> bool:
    """Whether import.platforms.telegram.selection is one of the choices, or unset or empty, which is read as ask."""
    return value is None or isinstance(value, str) and value in ("", *SELECTION_MODES)


def _is_switch(value: Any) -> bool:
    """Whether a setting is unset, or true or false as YAML has them: "false" in quotes is text, and counted as yes."""
    return value is None or isinstance(value, bool)


# What keeps chats and messages out: the key -> (whether a value can be read, one that can, what a name that tealeaves
# doesn't read has in it when it was meant to be this key). Nothing is imported while one can't be read, as going on
# without it would bring in what is meant to stay out (#639, #640, #647). The last is None for a key whose default lets
# nothing more in: a misspelled name is only logged, unless it asks for less than the value that is used (_misspelled, #655).
A_DAY = "2020-01-01"
KEEPS_OUT = {
    "filters.exclude": (_is_chat_list, {"chats": [1234, 5678]}, re.compile(r"exclu|(^|\.)chats$|^filters$", re.I)),
    "filters.history_from": (_is_start_date, A_DAY, re.compile(r"history.?from|^filters$", re.I)),
    "filters.include_channels": (_is_switch, False, None),
    "filters.include_bots": (_is_switch, False, None),
    "filters.include_saved_messages": (_is_switch, False, None),
    "import.platforms.telegram.selection": (_is_selection, "ask", None),
}


# Settings of what leaves the server, or of what a model may read: the key -> (its choices, the one that is used in place
# of a value that is none of them). Only true and false themselves are switches: in quotes they are text.
SWITCH = (True, False)
BUDGET = range(10 ** 18)  # 0 is no limit
LIMIT, OLD_LIMIT = "analysis.outside.monthly_token_budget", "analysis.claude.monthly_token_budget"
PRIVACY_LEVELS = ("careful", "own_decision", "as_written")
CAREFUL = {
    "analysis.outside.enabled": (SWITCH, False),
    "analysis.outside.privacy_level": (PRIVACY_LEVELS, "careful"),
    "mcp.privacy_level": (PRIVACY_LEVELS, "careful"),
    "analysis.outside.require_preview": (("always", "per_job_type", "never"), "always"),
    LIMIT: (BUDGET, DEFAULTS["analysis"]["outside"]["monthly_token_budget"]),
    "analysis.own_model_reads": (("names", "stand_ins"), "stand_ins"),
    "import.platforms.telegram.api_pull": (SWITCH, False),
    "anonymiser.presidio": (SWITCH, True),
    "anonymiser.llm_sweep": (SWITCH, True),  # off lets text go without it on the privacy level own_decision
    "anonymiser.llm_sweep_mcp": (SWITCH, True),
    "anonymiser.without_own_model": (SWITCH, False),
    "anonymiser.name_model.enabled": (SWITCH, True),
    "anonymiser.dates": (("relative", "exact"), "relative"),
    "mcp.enabled": (SWITCH, False),
    "mcp.server_token": (SWITCH, False),
}


def _set_in(key: str, file: dict, data: dict) -> tuple[str, Any]:
    """The name that gives key its value, and that value: key itself, or a name above it that holds no map in config.yaml,
    such as outside: false, or claude: false as it was called."""
    if (value := get_path(data, key)) is not None and value != "":
        return key, value
    parts = key.split(".")
    for above in (".".join(parts[:n]) for n in range(1, len(parts))):
        if (value := get_path(file, above)) is not None and not isinstance(value, dict):
            return above, value
    if key == "analysis.outside.enabled":
        old = get_path(_file(), "analysis.claude")
        if old is not None and old != "" and not isinstance(old, dict):
            return "analysis.claude", old
    return key, None


def _there_twice(key: str) -> str | None:
    """The name that config.yaml has more than once, when it has key and that name is key or a map above it."""
    written, several, _ = _names()
    if not any((_retired_as(name) or name) == key for name in written):
        return None
    return min((name for name in several if _under(key, _retired_as(name) or name)), key=len, default=None)


def _is_whole(value: Any) -> bool:
    """Whether a value is a number of tokens, also in quotes, and not 0."""
    return type(value) is int and value > 0 or isinstance(value, str) and bool(re.fullmatch("[1-9][0-9]{0,17}", value))


def _tokens(value: Any) -> int | None:
    """The limit that a value comes to, also written as 500000.0 or '500_000', or None when that is not 1 or more."""
    with contextlib.suppress(TypeError, ValueError, OverflowError):
        if not isinstance(value, bool) and (n := int(value)) > 0:
            return n
    return None


def _may_show(key: str, value: Any, own: bool) -> bool:
    """Whether a notice may show a value that can't be read: a word or a number for the setting's own name, but true or
    false alone for a name above it. For anything else, and under mcp, the name alone says it."""
    if not own:
        return isinstance(value, bool)
    if key.startswith("mcp.") or not isinstance(value, (str, int, float)):
        return False
    return not (isinstance(value, str) and value.lstrip().startswith(("[", "{")))  # a list or a map that is no YAML


def _take_care(file: dict, data: dict, env: EnvSettings, saved: dict) -> list[str]:
    """Set each key of CAREFUL that can't be read, or that config.yaml has more than once, to its careful choice, and say
    which line to correct. An empty one is unset, which no line is said for. file is as for _unread."""
    said = []
    for key, (choices, careful) in CAREFUL.items():
        name, value = _set_in(key, file, data)
        if choices is BUDGET:
            if name == key and _is_whole(value):
                set_path(data, key, value := int(value))
            # the lowest limit that is set stays, wherever it is and in whichever way it is written
            limits = (*env.limits, saved.get(key), saved.get(OLD_LIMIT), get_path(file, key), get_path(_file(), OLD_LIMIT),
                      *_names()[2])
            careful = min(careful, *(_tokens(v) or careful for v in limits))
        twice = None if key in saved or key in env.names else _there_twice(key)
        if twice:
            set_path(data, key, careful)
            said.append(f"{twice} is in config.yaml more than once, so {key} counts as {_as_yaml(careful)}. Put what belongs "
                        "under one name together, and take the others out.")
            continue
        if value is None or value == "":
            if get_path(DEFAULTS, key) == CAREFUL[key][1]:
                set_path(data, key, careful)
            continue
        if name == key and type(value) is type(careful) and value in choices:  # 1 == True
            continue
        set_path(data, key, careful)
        if key in env.names:
            line, where, right = env.names[key], "the environment", env_name(key)
            own = (_retired_as(_env_key(line)) or _env_key(line)) == key
            if _may_show(key, value, own):
                line += f"={os.environ[line][:60]}"
        else:
            line, where, right, own = name, "Settings" if key in saved else "config.yaml", key, name == key
            if _may_show(key, value, own):
                line += f": {_in_quotes(value)[:60]}"
        takes = ("true or false, without quotes" if choices is SWITCH else "a whole number, and 0 is no limit" if choices is BUDGET
                 else f"{', '.join(choices[:-1])} or {choices[-1]}")
        said.append(f"{line} in {where} can't be read, so {key} counts as {_as_yaml(careful)}. "
                    f"{'It' if own else right} takes {takes}.")
    return said


@dataclass(frozen=True)
class Unread:
    """What config.yaml or a variable has of KEEPS_OUT that can't be read. set_as is how it stands there, without the value
    of an exclude list, as people write names in one. example is how to write it, and short is that in one line. keys has
    each setting it is about, with how that one stands there. Or a name that is no setting but looks_like one, which is used."""
    set_as: str
    example: str = ""
    short: str = ""
    in_env: bool = False
    keys: dict[str, str] = field(default_factory=dict)
    looks_like: str = ""
    used: str = ""

    @property
    def under(self) -> str:
        """The names at the top of config.yaml that the example goes under."""
        return " and the one ".join(re.findall(r"^\w+:", self.example, re.M))

    @property
    def choices(self) -> str:
        """The values to pick from, as the example has only one of them."""
        switches = re.findall(r"include_\w+(?=[:=])", self.example, re.I)
        said = [f"{' and '.join(switches)} {'take' if len(switches) > 1 else 'takes'} either true or false, without quotes. The "
                "example has false: write true if you want them imported."] if switches else []
        if re.search("selection[:=]", self.example, re.I):
            said.append("The choices for new chats are ask, only and all_except.")
        return "".join(f" {s}" for s in said)

    @property
    def misspelled(self) -> str:
        """What is wrong with a name that looks_like a setting."""
        return (f"{self.set_as} in {'the environment' if self.in_env else 'config.yaml'} looks like a misspelled {self.looks_like}, "
                f"which is {self.used}.")

    def __str__(self) -> str:
        if self.looks_like:
            return f"{self.misspelled} Nothing is imported until that line is corrected or taken out."
        return (f"{self.set_as} in {'the environment' if self.in_env else 'config.yaml'} can't be read, so nothing is "
                f"imported until it is corrected.{self.choices} It is written like this: {self.short}")


def _block(tree: dict, indent: str = "") -> str:
    """Settings as config.yaml has them, each on a line of its own."""
    return "\n".join(f"{indent}{k}:\n{_block(v, indent + '  ')}" if isinstance(v, dict) else f"{indent}{k}: {_as_yaml(v)}"
                     for k, v in tree.items())


def _in_line(tree: dict) -> str:
    """Settings between the braces of a map in one line. A single one is a line of config.yaml as it is."""
    return ", ".join(f"{k}: {{{_in_line(v)}}}" if isinstance(v, dict) else f"{k}: {_as_yaml(v)}" for k, v in tree.items())


def _wrong_values(key: str, file: dict, data: dict, env: EnvSettings) -> dict[str, Any]:
    """What is wrong when the value of key in data can't be read, {name: value}: the variables that can't, or else
    config.yaml's key."""
    can_read = KEEPS_OUT[key][0]
    if can_read(get_path(data, key)):
        return {}
    wrong = {}
    for k, value in env.values.items():
        alone: dict = {}
        set_path(alone, k, value)
        if _under(k, key) and not can_read(get_path(alone, key)):
            wrong[env.names[k]] = value
    return wrong or {key: get_path(file, key)}


def _misplaced(key: str, file: dict, env: EnvSettings, unknown: list[str]) -> dict[str, Any]:
    """The names that nothing reads and that were meant to be key, {name: value}: chats: beside exclude: and not under it,
    exclude.chats: as one name, a misspelling. One without a value in config.yaml sets nothing either way. unknown is
    unknown_keys of file."""
    meant = KEEPS_OUT[key][2]
    filters = file.get("filters") if isinstance(file.get("filters"), dict) else {}
    out = {path: get_path(file, path, file.get(path)) for path in unknown if meant.search(path)}
    out |= {str(k): v for k, v in file.items() if _under(str(k), key)}
    out |= {path: v for k, v in filters.items() if "." in str(k) and _under(path := f"filters.{k}", key)}
    return {path: v for path, v in out.items() if v} | {n: None for n in env.unknown if meant.search(_env_key(n))}


def _close(a: str, b: str) -> bool:
    return a == b or difflib.SequenceMatcher(None, a, b).ratio() > 0.9


def _looks_like(name: str, key: str) -> bool:
    """Whether a name that nothing reads was meant to be key: its last part is key's, but for a letter or two or the include_
    of a switch, and what stands before that is no other place than key's. FILTERS_INCLUDE_BOTS has one underscore too few."""
    *above, last = name.lower().replace("-", "_").split(".")
    *places, want = key.split(".")
    short = want.removeprefix("include_")
    if not above and f"_{key.replace('.', '_')}".endswith(f"_{last}") and last.endswith(short):
        return True
    said = (_close(last, want) or _close(last, short) or last == short[:-1]
            or short.startswith(last.removeprefix("include_") + "_"))  # saved, for saved_messages
    return said and all(any(difflib.SequenceMatcher(None, a, p).ratio() > 0.8 for p in places) for a in above)


def _asks_for_less(key: str, value: Any, used: Any) -> bool:
    """Whether a value would let fewer chats in than the one that is used, or can't be read, so that nobody can tell."""
    lets_in = (True,) if KEEPS_OUT[key][0] is _is_switch else ("all_except", "all")  # more than the default does
    if value in (None, "", [], {}) or used not in lets_in:
        return False
    return value not in lets_in or lets_in.index(value) < lets_in.index(used)


def _misspelled(key: str, used: Any, not_read: list[tuple[str, Any]], env: EnvSettings) -> list[Unread]:
    """The names that nothing reads, that look like key and ask for less than the value that is used: include_bot: false
    beside include_bots: true, which would let in what the first was meant to keep out (#655)."""
    def less(name: str, value: Any) -> list[tuple[str, Any]]:
        inside = {name: value}
        if isinstance(value, dict):
            with contextlib.suppress(RecursionError):  # an alias of itself
                inside = flatten(value, f"{name}.")
        return [(path, v) for path, v in inside.items() if _looks_like(path, key) and _asks_for_less(key, v, used)]

    def says(value: Any) -> bool:
        """Whether a value is one that the setting takes. Any other may be a name or a key, and isn't shown."""
        return isinstance(value, bool) or value in ("true", "false", *SELECTION_MODES)

    out = [Unread(f"{path}: {_in_quotes(v)}" if says(v) else path, looks_like=key, used=_as_yaml(used))
           for name, value in not_read for path, v in less(name, value)]
    for name in env.unknown:
        value: Any = os.environ[name]
        with contextlib.suppress(*NOT_READ):
            value = read_yaml(value)
        if less(_env_key(name), value):
            written = os.environ[name].strip()
            shown = says(value) and re.fullmatch(r"""["']?\w+["']?""", written)  # nothing beside the value, such as a comment
            out.append(Unread(f"{name}={written}" if shown else name, in_env=True, looks_like=key, used=_as_yaml(used)))
    return out


def _unread(file: dict, data: dict, env: EnvSettings, saved: dict) -> list[Unread]:
    """What can't be read of KEEPS_OUT. file is what load_yaml gave, before what is saved and the environment were set in data."""
    out: list[Unread] = []
    in_file: list[str] = []
    right_file: dict = {}
    keys_in_file: dict[str, str] = {}
    not_read, several = _not_read(file), more_than_once()
    unknown = sorted(name for name, _ in not_read)
    for key, (_, example, meant) in KEEPS_OUT.items():
        with_value = key != "filters.exclude"
        found = _wrong_values(key, file, data, env)
        by_env = any(_under(k, key) for k in env.names)
        if not found and key not in saved and not by_env:
            if meant:
                found = _misplaced(key, file, env, unknown)
            elif key in several and "filters (there more than once)" not in in_file:  # an earlier one could keep more out
                found = {key: None}
        if not found and not meant:  # a value from Settings or a variable wins over config.yaml, but over no other variable
            out += _misspelled(key, get_path(data, key), [] if key in saved or by_env else not_read, env)
        for name in [n for n in found if n.startswith(ENV_PREFIX)]:
            del found[name]
            chats = name == env_name("filters.exclude.chats")
            right = env_line("filters.exclude.chats", example["chats"]) if chats else env_line(key, example)
            set_as = f"{name}={os.environ[name][:60]}" if with_value else name
            out.append(Unread(set_as, right, right, in_env=True, keys={key: set_as}))
        here = len(in_file)
        for name, value in found.items():
            if name in several or any(isinstance(v, Repeated) for v in (value, *(value.values() if isinstance(value, dict) else ()))):
                name += " (there more than once)"
            elif with_value and name != "filters":
                name += f": {(_as_yaml(value) if example == A_DAY else _in_quotes(value))[:60]}"
            in_file.append(name)
        if found:
            set_path(right_file, key, example)
            keys_in_file[key] = " and ".join(in_file[here:])
    if in_file:  # one example for all of them, as a second filters: in the file would undo the first
        out.insert(0, Unread(" and ".join(dict.fromkeys(in_file)), _block(right_file),
                             "\n".join(_in_line({top: tree}) for top, tree in right_file.items()), keys=keys_in_file))
    return out


def _warn_unread(c: "Config") -> None:
    for u in c.unread:
        if f"unread:{u}" not in _warned_env:
            _warned_env.add(f"unread:{u}")
            logging.getLogger(__name__).error("%s", u)


def _warn_careful(c: "Config") -> None:
    for line in c.careful:
        if f"careful:{line}" not in _warned_env:
            _warned_env.add(f"careful:{line}")
            logging.getLogger(__name__).warning("%s", line)


def may_import(c: "Config") -> None:
    """Raises SettingError while a setting that keeps chats or messages out can't be read."""
    if c.unread:
        raise SettingError("\n".join(str(u) for u in c.unread))


def zone_line(c: "Config") -> str:
    """The line that sets timezone, as it stands in .env or in config.yaml."""
    if "timezone" in c.env:
        return env_line("timezone", c.get("timezone"))
    return yaml.safe_dump({"timezone": c.get("timezone")}, allow_unicode=True).strip()


# Keys whose default can be a choice: UTC, or Status says that no zone is set, and no address for the figures, or an
# install from before 0.13.0 goes on sending them (#430).
CHOSEN = ("timezone", "metrics.victoriametrics_url")


def _quoted(text: str) -> str:
    """Text as a .env file takes it, so that Compose reads back the same. It takes a $, a # after a space, a quote at the
    start and spaces at the ends for something else. Between single quotes nothing changes, but they can't hold a quote
    of their own or end in a backslash."""
    if text and text == text.strip() and not re.search(r"""[$#'"\\\n]""", text):
        return text
    if text and not re.search(r"'|\n|\\$", text) and text == text.strip():
        return f"'{text}'"
    for plain, escaped in (("\\", "\\\\"), ('"', '\\"'), ("$", "\\$"), ("\n", "\\n")):
        text = text.replace(plain, escaped)
    return f'"{text}"'


def _as_yaml(value: Any) -> str:
    """A value in one line, text as it is."""
    text = value if isinstance(value, str) else yaml.safe_dump(value, default_flow_style=True, width=10 ** 6).strip()
    return text[:-4].strip() if text.endswith("\n...") else text


def _in_quotes(value: Any) -> str:
    """A value in one line, with quotes around a text that would be another value without them, such as 'false' or an empty one."""
    try:
        return " ".join(yaml.safe_dump(value, default_flow_style=True, width=10 ** 6).removesuffix("\n...\n").split())
    except ValueError:  # Python writes no number of more than 4300 digits, such as a long 0xfff
        return "(a number that is too long)"


def env_line(key: str, value: Any) -> str:
    """The TEALEAVES__* line that sets key to value."""
    return f"{env_name(key)}={_quoted(_as_yaml(value))}"


def env_lines(c: "Config") -> list[str]:
    """TEALEAVES__* lines for every key whose effective value differs from its default, and those of CHOSEN that are set,
    to move a config.yaml (and the Settings page's values) into a compose file. Secrets are files and never config
    keys, so none is printed."""
    lines = []
    defaults = flatten(DEFAULTS)
    for key in sorted(public_keys()):
        value = c.get(key, defaults.get(key))
        if key in defaults and json.dumps(value, default=str) == json.dumps(defaults[key], default=str) \
                and not (key in CHOSEN and is_set(c, key)):
            continue
        if key not in defaults and value is None:
            continue
        lines.append(env_line(key, value))
    return lines


class Config:
    """Effective config: defaults <- config.yaml <- settings rows with source='ui' <- the environment (TEALEAVES__*).
    env holds the keys the environment set, {key: variable name}. kept_local holds the keys of OWN_MODEL_ONLY that ask
    for another model, {key: where that is set}: the variable, "Settings" or "config.yaml". zone is what known_zone said of
    timezone, None while no database has been asked. unread is what stops every import (KEEPS_OUT). careful says which
    lines can't be read and count as the careful choice (CAREFUL)."""

    def __init__(self, data: dict, env: dict[str, str] | None = None, kept_local: dict[str, str] | None = None,
                 zone: str | None = None, unread: list[Unread] | None = None,
                 careful: list[str] | None = None):
        self.data = data
        self.env = env or {}
        self.kept_local = kept_local or {}
        self.zone = zone
        self.unread = unread or []
        self.careful = careful or []

    def get(self, dotted: str, default: Any = None) -> Any:
        return get_path(self.data, dotted, default)

    def __getitem__(self, dotted: str) -> Any:
        return self.get(dotted)

    @classmethod
    def load(cls, conn=None) -> "Config":
        data = load_yaml()
        file = copy.deepcopy(data)  # as it is written there, for _unread
        saved = {}
        if conn is not None:
            saved = dict(conn.execute("SELECT key, value FROM settings WHERE source = 'ui'").fetchall())
            for key, value in saved.items():
                set_path(data, key, value)
        env = from_env()
        _warn_env(env)
        for key, value in env.values.items():
            set_path(data, key, value)
        c = cls(data, env.names, _keep_local(data, env.names, saved), unread=_unread(file, data, env, saved),
                careful=_take_care(file, data, env, saved))
        _warn_unread(c)
        _warn_careful(c)
        if conn is not None:
            c.zone = known_zone(conn, _zone_set(c))
            _warn_zone(c)
        return c


def sync_yaml_to_settings(conn) -> None:
    """Keep config.yaml's list of chats to leave out in the settings table, with what stands there for a forgotten person's chat.
    Nothing else of the file is copied, as every setting is read from the file itself: what an earlier version copied goes. A
    start with nothing changed writes nothing (#104)."""
    from .privacy import id_key
    from .privacy.forget import hide_excluded

    flat, key = flatten(load_yaml()), "filters.exclude"
    if not _can_be_kept(conn, flat):  # a run keeps the settings that it was made with
        wrong = next(k for k, v in flat.items() if not _can_be_kept(conn, {k: v}))
        raise SettingError(f"{wrong} in config.yaml has a value that can't be kept. A value is text, a number other "
                           "than .inf and .nan, true, false, a list or a map.") from None
    conn.execute("DELETE FROM settings WHERE source = 'yaml' AND key <> %s", (key,))
    if key not in flat or id_key.some_unknown(conn):  # nothing says which chat is a forgotten person's: what is stored stays (#596)
        return
    if not _is_chat_list(flat[key]):
        conn.execute("DELETE FROM settings WHERE source = 'yaml' AND key = %s", (key,))
        return
    value = json.dumps(hide_excluded(conn, flat[key]))  # the file can still list the chat of someone forgotten
    # Read first: an upsert that changes nothing still locks its row, which is a WAL record of its own
    if (have := conn.execute("SELECT value FROM settings WHERE key = %s", (key,)).fetchone()) and have[0] == json.loads(value):
        return
    conn.execute(
        """INSERT INTO settings (key, value, source) VALUES (%s, %s, 'yaml')
           ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_at = now()
           WHERE settings.source = 'yaml' AND settings.value IS DISTINCT FROM EXCLUDED.value""", (key, value))


def _can_be_kept(conn, value: Any) -> bool:
    """Whether the database can hold a value: not !!binary, .nan or "\\0", which JSON or Postgres can't."""
    try:
        with conn.transaction():
            conn.execute("SELECT %s::jsonb", (json.dumps(value),))
    except (TypeError, ValueError, psycopg.DataError):
        return False
    return True


def set_ui_setting(conn, key: str, value: Any) -> None:
    if key not in UI_KEYS or key in (*OWN_MODEL_ONLY, WITHOUT_OWN_MODEL) and not reader_left_out():
        raise ValueError(f"setting {key} cannot be changed from the web UI")
    if key in from_env().values:
        raise ValueError(f"setting {key} is set in the server's environment ({env_name(key)})")
    conn.execute(  # a save that changes nothing writes nothing (#104)
        """INSERT INTO settings (key, value, source) VALUES (%s, %s, 'ui')
           ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, source = 'ui', updated_at = now()
           WHERE settings.value IS DISTINCT FROM EXCLUDED.value OR settings.source <> 'ui'""",
        (key, json.dumps(value)),
    )


_ABSENT = object()


def get_state(conn, key: str, default: Any = None) -> Any:
    """Internal runtime state kept in settings under the state. prefix."""
    row = conn.execute("SELECT value FROM settings WHERE key = %s", (f"state.{key}",)).fetchone()
    return row[0] if row else default


def archive_id(conn) -> str:
    """This database's own random id, made the first time it is asked for (db.migrate asks at every start) and never
    changed (#231). It tells which archive the name model was trained on: a restored backup carries it, and a wiped
    database gets another."""
    if (known := get_state(conn, "archive_id")) is None:
        conn.execute("""INSERT INTO settings (key, value, source) VALUES ('state.archive_id', %s, 'state')
                        ON CONFLICT (key) DO NOTHING""", (json.dumps(uuid.uuid4().hex),))
        known = get_state(conn, "archive_id")  # another process's, when it was first
    return known


def claim_state(conn, key: str, value: dict) -> bool:
    """Write a claim kept in state, value = {"id": ..., "until": an ISO time with its zone, ...}, unless another id's
    claim stands there: one whose until hasn't passed. The same id pushes its own claim on. The row stays locked to
    the end of the transaction, so two callers can't both take it. True when value was written."""
    from datetime import datetime, timezone

    conn.execute("""INSERT INTO settings (key, value, source) VALUES (%s, 'null', 'state')
                    ON CONFLICT (key) DO NOTHING""", (f"state.{key}",))
    held = conn.execute("SELECT value FROM settings WHERE key = %s FOR UPDATE", (f"state.{key}",)).fetchone()[0]
    try:
        stands = held["id"] != value["id"] and datetime.fromisoformat(held["until"]) > datetime.now(timezone.utc)
    except (TypeError, KeyError, ValueError):
        stands = False  # none, or one that can't be read: free
    if stands:
        return False
    set_state(conn, key, value)
    return True


def clear_state(conn, key: str, claim_id: str | None = None) -> None:
    """Delete the state kept under key; with claim_id, only a claim (claim_state) of that id."""
    if claim_id is None:
        conn.execute("DELETE FROM settings WHERE key = %s", (f"state.{key}",))
    else:
        conn.execute("DELETE FROM settings WHERE key = %s AND value->>'id' = %s", (f"state.{key}", claim_id))


def set_state(conn, key: str, value: Any) -> None:
    if get_state(conn, key, _ABSENT) == json.loads(json.dumps(value)):
        return  # the same value again writes nothing, not even a row lock (#104)
    conn.execute(
        """INSERT INTO settings (key, value, source) VALUES (%s, %s, 'state')
           ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_at = now()
           WHERE settings.value IS DISTINCT FROM EXCLUDED.value""",
        (f"state.{key}", json.dumps(value)),
    )
