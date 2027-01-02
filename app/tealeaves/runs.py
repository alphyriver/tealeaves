"""Run records: what produced each set of numbers, so a result can be traced and reproduced.

Every rollups rebuild and every LLM job gets a row in analysis_runs with the code version, a hash and
copy of the settings that shape the analysis, the models and the prompt or metric-definition versions.
metric_rollups and findings rows carry the run_id that wrote them. Before a rebuild changes or removes a rollup,
the old row is copied to metric_rollups_history with the run that replaced it (#103), so the figures of the last
analysis.rollup_history_runs runs, and of any run you pin, can still be put back together.

Pin a run from Status or its page (/runs/N), or with `tealeaves pin N --note '...'`. A pinned run is a baseline
(#55, #86): its rollups stay in metric_rollups_history whatever the history limit, and its findings stay, marked
superseded, when a later run of the same job would replace them. Unpinning drops what a rerun would have dropped.
"""
from __future__ import annotations

import copy
import hashlib
import json
import os
import subprocess
from pathlib import Path
from datetime import datetime
from typing import Any

from psycopg.types.json import Jsonb

from . import __version__
from . import config as cfg
from . import logs, model_errors, outside_key
from . import words as vocab

# Settings that change what the analysis produces. Connection details, secrets and UI-only keys stay out.
RUN_CONFIG_KEYS = ("timezone", "filters", "analysis", "anonymiser")


def code_version() -> str:
    """The git commit the code came from: TEALEAVES_COMMIT (set at image build), else git, else the package version."""
    env = os.environ.get("TEALEAVES_COMMIT", "").strip()
    if env and env != "unknown":
        return env
    try:
        out = subprocess.run(
            ["git", "-C", str(Path(__file__).resolve().parent), "rev-parse", "HEAD"],
            capture_output=True, text=True, timeout=5, check=True,
        ).stdout.strip()
        if out:
            dirty = subprocess.run(
                ["git", "-C", str(Path(__file__).resolve().parent), "status", "--porcelain", "--", "."],
                capture_output=True, text=True, timeout=5,
            ).stdout.strip()
            return out + ("-dirty" if dirty else "")
    except (OSError, subprocess.SubprocessError):
        pass
    return f"tealeaves {__version__} (commit unknown)"


def run_config(c) -> dict[str, Any]:
    return {k: copy.deepcopy(c.get(k)) for k in RUN_CONFIG_KEYS}


def config_hash(conf: dict[str, Any]) -> str:
    blob = json.dumps(conf, sort_keys=True, separators=(",", ":"), default=str, ensure_ascii=False)
    return hashlib.sha256(blob.encode()).hexdigest()[:16]


def start(conn, kind: str, c, job_id: int | None = None, models: dict | None = None,
          versions: dict | None = None) -> int:
    """Record a run and commit it, so it is kept even if the work then fails and rolls back."""
    from .privacy.forget import hide_chats

    conf, models = hide_chats(conn, run_config(c)), models or {}
    alias = c.get("analysis.models.local") or "local-reader"
    reader, revision = model_behind(models.get("litellm"), models.get("model_server"), alias, server_id(c, alias))
    run_id = conn.execute(
        """INSERT INTO analysis_runs (kind, job_id, code_version, config_hash, config, models, versions, reader_model,
                                      reader_revision)
           VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id""",
        (kind, job_id, code_version(), config_hash(conf), Jsonb(conf), Jsonb(models), Jsonb(versions or {}), reader,
         revision),
    ).fetchone()[0]
    conn.commit()
    return run_id


def finish(conn, run_id: int, status: str, result: Any = None, models: dict | None = None,
           versions: dict | None = None) -> None:
    conn.execute(
        """UPDATE analysis_runs SET status = %s, finished_at = now(), result = %s,
                  models = models || %s, versions = versions || %s
           WHERE id = %s""",
        (status, Jsonb(_plain(result)) if result is not None else None, Jsonb(_plain(models or {})),
         Jsonb(_plain(versions or {})), run_id),
    )


MODEL_SERVER_KINDS = ("ollama", "openai", "none")

# What an OpenAI-style /v1/models entry can say about the weights behind a model id. A single-model
# llama-server gives `meta` (parameter count, size, quantisation type); in router mode it gives
# `context_length` and the preset as ini text under status.preset, of which only the keys below are kept
# (a preset can hold anything, keys included). Other servers may give none of this, and then the id is
# all a run can record.
OPENAI_MODEL_FIELDS = ("meta", "context_length")
PRESET_KEYS = ("model", "hf-repo", "hf-file", "ctx-size", "cache-type-k", "cache-type-v", "reasoning-budget",
               "chat-template", "chat-template-file")


def _openai_model(entry: dict) -> dict[str, Any]:
    out = {f: entry[f] for f in OPENAI_MODEL_FIELDS if f in entry}
    status = entry.get("status")
    preset = status.get("preset") if isinstance(status, dict) else None
    if isinstance(preset, str):
        kept = {}
        for line in preset.splitlines():
            key, sep, value = line.partition("=")
            if sep and key.strip() in PRESET_KEYS:
                kept[key.strip()] = value.strip()
        if kept:
            out["preset"] = kept
    return out


OLLAMA_PROVIDERS = ("ollama", "ollama_chat")  # what LiteLLM calls an Ollama, before the / in a model's name
BUNDLED_OLLAMA = "http://ollama:11434"  # the url for kind ollama when llm.model_server.url is unset


def model_server(c) -> tuple[str, str]:
    """(kind, url) of the server that runs the reader model. Unset, it is the one docker-compose.yml sends the reader
    to (READER_API_BASE and READER_MODEL, #397), else the bundled Ollama for kind ollama.
    A config.yaml's retired llm.ollama_url is read as llm.model_server.url (config.upgrade_old_names)."""
    kind = c.get("llm.model_server.kind") or "ollama"
    alone = cfg.reader_left_out()  # then the server is the search model's (#296)
    reader = ((os.environ.get("LLM_EMBED_API_BASE") if alone else "") or os.environ.get("READER_API_BASE") or "").strip()
    if reader and kind != "none" and not c.get("llm.model_server.url"):
        provider = (os.environ.get("LLM_EMBED" if alone else "READER_MODEL") or "").partition("/")[0]
        return "ollama" if provider in ("", *OLLAMA_PROVIDERS) else "openai", reader.rstrip("/")
    if kind not in MODEL_SERVER_KINDS:
        raise cfg.SettingError(f"llm.model_server.kind must be one of {', '.join(MODEL_SERVER_KINDS)}, not {kind!r}")
    url = c.get("llm.model_server.url") or (BUNDLED_OLLAMA if kind == "ollama" else None) or ""
    return kind, url.rstrip("/")


def model_server_models(c) -> dict[str, Any] | None:
    """What the model server has, so a run records exactly which weights were there.

    ollama: every pulled model with its digest (/api/tags). openai: every model id from /v1/models on any
    OpenAI-compatible server (llama.cpp, vLLM, ...), with the fields that identify its weights when the
    server gives them. The key, if the server needs one, is config.server_key.
    None when the kind is none, no URL is set, or the server can't be reached: the run still goes ahead.
    """
    model_server(c)  # a kind that isn't one is a mistake in the settings, and stays an error
    try:
        return read_model_server(c)
    except Exception:
        return None


def read_model_server(c) -> dict[str, Any] | None:
    """model_server_models, with the failure raised: None only when there is no server to ask."""
    kind, url = model_server(c)
    if kind == "none" or not url:
        return None
    import httpx

    from .privacy.gate import way_to

    if kind == "ollama":
        models = _pulled(url)
    else:
        key = cfg.server_key(url)
        r = httpx.get(f"{url if url.endswith('/v1') else url + '/v1'}/models", timeout=3, **way_to(url),
                      headers={"Authorization": f"Bearer {key}"} if key else {})
        r.raise_for_status()
        models = {m["id"]: _openai_model(m) for m in r.json().get("data", []) if m.get("id")}
    return {"kind": kind, "models": models}


def bundled_models() -> dict[str, Any]:
    """What the bundled Ollama has, whatever server the reader runs on: each model can have an address of its own (#397).
    Raises httpx.HTTPError or ValueError when it doesn't answer."""
    return _pulled(BUNDLED_OLLAMA)


def serves(c, alias: str, routes: list[dict] | None) -> bool:
    """Whether the server of model_server is the one that one of your models runs on, by the gateway's routes (#397). Where
    docker-compose.yml doesn't say where the reader is, that server is the reader's, under whatever name it is asked, and
    so that of each model at the reader's address. True when the gateway names no address."""
    def at(name: str) -> set[str]:
        return {str(r["api_base"]) for r in routes or [] if r.get("alias") == name and r.get("api_base")}

    url, mine = model_server(c)[1], at(alias)
    if not mine or all(cfg.same_server(a, url) for a in mine):
        return True
    return not os.environ.get("READER_API_BASE") and mine == at(c.get("analysis.models.local") or "local-reader")


def models_behind(c, alias: str, routes: list[dict] | None) -> dict[str, Any] | None:
    """What the server that one of your models runs on has, as model_server_models gives it: the known one or the bundled
    Ollama. None for another, as only the gateway has its key."""
    if serves(c, alias, routes):
        return model_server_models(c)
    if any(cfg.same_server(str(r.get("api_base") or ""), BUNDLED_OLLAMA) for r in routes or [] if r.get("alias") == alias):
        try:
            return {"kind": "ollama", "models": bundled_models()}
        except Exception:
            pass
    return None


def answers(url: str) -> bool:
    """Whether anything answers at a model server's address, asked without a key. A proxy that can't reach it doesn't count."""
    import httpx

    from .privacy.gate import way_to
    try:
        return httpx.get(url, timeout=3, **way_to(url)).status_code not in (502, 503, 504)
    except (httpx.HTTPError, httpx.InvalidURL):
        return False


def _pulled(url: str) -> dict[str, Any]:
    import httpx

    from .privacy.gate import way_to
    r = httpx.get(f"{url}/api/tags", timeout=3, **way_to(url))
    r.raise_for_status()
    return {m["name"]: (m.get("digest") or "")[:12] for m in r.json().get("models", []) if m.get("name")}


def litellm_routes(c) -> list[dict[str, Any]] | None:
    """Which model each alias (local-reader, ...) goes to, read from LiteLLM. litellm/config.yaml is covered
    by code_version, but a config of your own (LITELLM_CONFIG) is not, so the run records the routes.
    Only the alias, model, provider, server address, and whether a stored credential (never its name) and models that
    may get its text too are set are kept; keys are never read back. None if LiteLLM is down."""
    try:
        return read_routes(c)
    except Exception:
        return None


def read_routes(c, timeout: float = 3) -> list[dict[str, Any]] | None:
    """litellm_routes, with the failure raised: httpx's, or ValueError for an answer of any shape but LiteLLM's."""
    base = (os.environ.get("LLM_BASE_URL") or c.get("llm.base_url") or "").rstrip("/")
    if not base:
        return None
    root = base[: -len("/v1")] if base.endswith("/v1") else base
    key = cfg.read_secret("litellm_master_key", required=False) or "sk-local"
    import httpx

    from .privacy import gate
    r = httpx.get(f"{root}/model/info", headers={"Authorization": f"Bearer {key}"}, timeout=timeout,
                  **gate.way_to(root))
    r.raise_for_status()
    said = r.json()
    listed = said.get("data") if isinstance(said, dict) else None
    if not isinstance(listed, list) or not all(
            isinstance(d, dict) and isinstance(d.get("litellm_params") or {}, dict) for d in listed):
        raise ValueError("not a list of models")
    routes = []
    for d in listed:
        params = d.get("litellm_params") or {}
        route = {"alias": d.get("model_name"), "model": params.get("model")}
        for k in ("api_base", "base_url"):  # LiteLLM takes either
            if params.get(k):
                route[k] = params[k]
        # A provider set apart from the model's name goes before it, and use_litellm_proxy before both
        if provider := "litellm_proxy" if params.get("use_litellm_proxy") else params.get("custom_llm_provider"):
            route["provider"] = provider
        if params.get("litellm_credential_name"):  # that there is one, which may hold an address; not its name
            route["credential"] = True
        if params.get("silent_model") or any("fallback" in k and v and isinstance(v, (list, dict))
                                             for k, v in params.items()):
            route["also"] = True
        if (given := (d.get("model_info") or {}).get("key_given") if isinstance(d.get("model_info"), dict) else None) in ("yes", "no"):
            route["key_given"] = given  # whether the gateway has a key of its own for an outside model (outside_key.py)
        if prefix := next((p for p in outside_key.ROUTES if str(route["alias"]).startswith(p)), None):
            # The gateway lists each model that it knows of it. One with an address, or anything else of its own, would take the key elsewhere
            theirs = prefix.removeprefix("outside-")
            plain = str(route["model"]).startswith(theirs) and not {"api_base", "base_url", "credential", "also"} & {*route} \
                and route.get("provider") in (None, theirs[:-1])
            quiet = isinstance(d.get("model_info"), dict) and d["model_info"].get("quiet_log") == "yes"  # as quiet_errors.py sets it
            route = {"alias": prefix + ("*" if plain else outside_key.ELSEWHERE), "model": theirs + "*", "quiet_log": "yes" if quiet else "no"}
            if route in routes:
                continue
        routes.append(route)
    return sorted(routes, key=lambda x: (str(x["alias"]), str(x["model"])))


# What says which weights an OpenAI-style server has under a model id; the other fields kept (OPENAI_MODEL_FIELDS,
# PRESET_KEYS) are settings, which can change while the weights stay.
WEIGHT_PRESETS = ("model", "hf-repo", "hf-file")
WEIGHT_META = ("n_params", "size", "n_embd", "n_vocab")


def _weights(entry: Any) -> str | None:
    """A model server's entry (model_server_models) as a short revision: Ollama's digest, or a hash of the fields that
    name the weights. None when it gives neither."""
    if isinstance(entry, str):
        return entry or None
    entry = entry if isinstance(entry, dict) else {}
    preset, meta = (entry[k] if isinstance(entry.get(k), dict) else {} for k in ("preset", "meta"))
    known = {k: preset[k] for k in WEIGHT_PRESETS if k in preset} or {k: meta[k] for k in WEIGHT_META if k in meta}
    return hashlib.sha256(json.dumps(known, sort_keys=True).encode()).hexdigest()[:12] if known else None


def server_id(c, alias: str) -> str | None:
    """The model server's own name for an alias, when it is set (llm.model_server.ids)."""
    given = (c.get("llm.model_server.ids") or {}).get(alias)
    return str(given) if given else None


def model_behind(routes: list[dict] | None, served: dict | None, alias: str,
                 server_name: str | None = None) -> tuple[str | None, str | None]:
    """(model, revision) behind an alias (#390), from litellm_routes and model_server_models: the model it is routed
    to, and the revision of the weights the model server has under it, or None. (None, None) when the gateway doesn't
    name one. server_name is the server's own name for the model (server_id), when it isn't the routed one."""
    routed = sorted({str(r["model"]) for r in routes or [] if r.get("alias") == alias and r.get("model")})
    if not routed:
        return None, None
    model = " and ".join(routed)
    has = (served or {}).get("models") or {}
    wanted = server_name or model.split("/", 1)[-1]
    return model, _weights(has.get(wanted) or has.get(f"{wanted}:latest"))


def _plain(obj: Any) -> Any:
    """JSON-safe copy (dates and other objects become strings), so recording a run never fails the job."""
    return json.loads(json.dumps(obj, default=str))


def finding_provenance(conn, run_id: int) -> tuple[dict, dict]:
    """Models and prompt versions an LLM run actually used, read back from the findings it wrote."""
    rows = conn.execute(
        "SELECT DISTINCT kind, route, model, prompt_version FROM findings WHERE run_id = %s ORDER BY 1, 2, 3, 4",
        (run_id,),
    ).fetchall()
    models: dict[str, list[str]] = {}
    versions: dict[str, list[str]] = {}
    for kind, route, model, version in rows:
        models.setdefault(kind, []).append(f"{route}:{model}")
        versions.setdefault(f"prompt.{kind}", []).append(version)
    return ({k: sorted(set(v)) for k, v in models.items()}, {k: sorted(set(v)) for k, v in versions.items()})


# ---------------------------------------------------------------- pins and what each run made (#55)

# What a run of each kind did, in the words Status uses for the job behind it.
RUN_KINDS = {
    "rollups": "Counting messages", "session_summary": "Summarising conversations", "topics": "Finding topics",
    "open_loops": f"Finding {vocab.FOLLOW_UPS}", "person_labels": "Describing how someone writes",
    "self_profile": "Your own profile", "embed_sessions": "Indexing conversations for search",
    "prepare_for_apps": "Preparing conversations for connected apps",
    "app_messages_read": "Preparing messages for connected apps",
    "embed_passages": "Indexing messages by meaning",
    "check_labels": "Reviewing model labelling conversations",
    "check_short": "Reviewing model labelling short conversations",
    "check_pairs": "Reviewing model judging summary pairs", "check_traits": "Reviewing model rating traits",
    "check_politeness": "Reviewing model rating politeness",
    "ask": "Answering a question",
}
RUN_PAGES = {"self_profile": "/you"}
STATUS_WORDS = {"running": "Running", "done": "Finished", "failed": "Failed", "held": "Held"}
NOTE_MAX = 200
STATUS_RUNS = 8   # rows of the runs table on Status; the rest are on /runs


def set_pin(conn, run_id: int, pinned: bool, note: str | None = None) -> bool:
    """Pin or unpin a run and keep its note (blank clears it). False when there is no such run."""
    note = (note or "").strip()[:NOTE_MAX] or None
    row = conn.execute("UPDATE analysis_runs SET pinned = %s, notes = %s WHERE id = %s RETURNING kind",
                       (pinned, note, run_id)).fetchone()
    if row is None:
        return False
    if not pinned:
        drop_kept(conn, run_id, row[0])
    return True


def drop_kept(conn, run_id: int, kind: str, c=None) -> dict:
    """What a pin kept that nothing else would have: the run's findings that a later run of the same job
    replaced, and its rollups history once it is older than the last analysis.rollup_history_runs runs."""
    replaced = conn.execute(
        """SELECT f.id, (SELECT g.id FROM findings g WHERE g.job_key = f.job_key AND g.superseded_by IS NULL
                         ORDER BY g.id DESC LIMIT 1)
           FROM findings f WHERE f.run_id = %s AND f.superseded_by IS NOT NULL""", (run_id,)).fetchall()
    gone = [(fid, now) for fid, now in replaced if now is not None]
    for fid, now in gone:  # rows it superseded point at the current row instead, so they stay superseded
        conn.execute("UPDATE findings SET superseded_by = %s WHERE superseded_by = %s", (now, fid))
    # rows a later run retired with nothing newer (superseded_by is their own id, #238) go too; rows pointing at
    # them retire themselves rather than become current again through ON DELETE SET NULL
    retired = [r[0] for r in conn.execute(
        "SELECT id FROM findings WHERE run_id = %s AND superseded_by = id", (run_id,))]
    if retired:
        conn.execute("UPDATE findings SET superseded_by = id WHERE superseded_by = ANY(%s) AND NOT id = ANY(%s)",
                     (retired, retired))
    dropped = [fid for fid, _ in gone] + retired
    if dropped:
        conn.execute("DELETE FROM findings WHERE id = ANY(%s)", (dropped,))
    history = 0
    if kind == "rollups":
        from .analysis import stats
        history = stats.prune_history(conn, c or cfg.Config.load(conn))
    return {"findings": len(dropped), "history_rows": history}


def short_model(name: str | None) -> str:
    """cardiffnlp/twitter-xlm-roberta-base-sentiment@abc123 -> twitter-xlm-roberta-base-sentiment;
    openai/qwen2.5:14b -> qwen2.5:14b."""
    if not name:
        return ""
    return str(name).split("@")[0].rsplit("/", 1)[-1]


def model_label(route: str, model: str, run_models: dict | None) -> str:
    """The model a finding names, with the weights behind its alias when the run recorded LiteLLM's routes:
    local-reader (qwen2.5:14b). Findings read from stand-ins say so."""
    stand_ins = model.endswith("+stand-ins")
    alias = model.removesuffix("+stand-ins")
    behind = next((r.get("model") for r in ((run_models or {}).get("litellm") or [])
                   if isinstance(r, dict) and r.get("alias") == alias), None)
    label = f"{alias} ({short_model(behind)})" if behind and short_model(behind) != alias else alias
    if route == "outside":
        label = f"Outside model: {label}"
    return label + (", reading stand-ins" if stand_ins else "")


def made_with(kind: str, models: dict | None, versions: dict | None) -> str:
    """One line on the models and versions a run used."""
    models, versions = models or {}, versions or {}
    if kind == "rollups":
        parts = []
        if models.get("sentiment"):
            parts.append(f"mood model {short_model(models['sentiment'])}")
        if versions.get("stats"):
            parts.append(f"metric definitions version {versions['stats']}")
        return ", ".join(parts)
    names = []
    for key, used in models.items():
        if key in ("model_server", "litellm") or not isinstance(used, list):
            continue
        for u in used:
            route, _, model = str(u).partition(":")
            label = model_label(route, model, models)
            if label not in names:
                names.append(label)
    prompts = sorted({v for key, vs in versions.items() if key.startswith("prompt.") and isinstance(vs, list)
                      for v in vs})
    line = ", ".join(names)
    if prompts:
        line += (", " if line else "") + ("prompt " if len(prompts) == 1 else "prompts ") + ", ".join(prompts)
    return line


RUN_COLUMNS = """r.id, r.kind, r.status, r.pinned, r.notes, r.started_at, r.finished_at, r.models, r.versions,
                 r.result, r.code_version, r.config_hash, j.scope,
                 (SELECT jsonb_build_object('id', g.id, 'passed', g.passed, 'baseline', g.baseline)
                  FROM regression_reports g WHERE r.id = ANY(g.candidate_runs) ORDER BY g.id DESC LIMIT 1)"""


def _who(conn, scope: dict | None) -> str | None:
    """The person or chat a run was about, from its job's scope."""
    scope = scope or {}
    row = None
    if scope.get("person_id"):
        row = conn.execute("SELECT display_name FROM persons WHERE id = %s AND forgotten_at IS NULL",
                           (scope["person_id"],)).fetchone()
    elif scope.get("chat_id"):
        row = conn.execute(
            """SELECT coalesce(p.display_name, ch.title) FROM chats ch
               LEFT JOIN persons p ON p.id = ch.counterpart_person_id AND ch.kind = 'direct' AND p.forgotten_at IS NULL
               WHERE ch.id = %s AND ch.deleted_at IS NULL""", (scope["chat_id"],)).fetchone()
    return row[0] if row else None


def took(started: datetime | None, finished: datetime | None) -> str:
    if not started or not finished:
        return ""
    s = (finished - started).total_seconds()
    if s < 60:
        return f"{max(1, round(s))} s"
    if s < 3600:
        return f"{round(s / 60)} min"
    return f"{s / 3600:.1f} h".replace(".0 h", " h")


def describe(conn, row, tz) -> dict:
    """A run as the pages show it."""
    (rid, kind, status, pinned, notes, started, finished, models, versions, result, code, chash, scope, check) = row
    if isinstance(result, dict) and isinstance(result.get("error"), str):  # one kept before #479 may have a password
        result = {**result, "error": logs.clean_addresses(result["error"])}
    if isinstance(result, dict):
        result = {k: v for k, v in result.items() if k != model_errors.OWN_WORDS}
    return {
        "id": rid, "kind": kind, "what": RUN_KINDS.get(kind, kind.replace("_", " ").capitalize()),
        "who": _who(conn, scope), "status": status, "status_word": STATUS_WORDS.get(status, status.capitalize()),
        "why": result.get("reason") if status == "held" and isinstance(result, dict) else None,
        "pinned": pinned, "note": notes, "started": started.astimezone(tz) if started else None,
        "finished": finished.astimezone(tz) if finished else None, "took": took(started, finished),
        "made_with": made_with(kind, models, versions), "models": models or {}, "versions": versions or {},
        "result": result, "code_version": code, "config_hash": chash,
        "check": check,  # the newest regression check of this run against a baseline (#86)
        "href": RUN_PAGES.get(kind),  # the page that shows what it made, where one does (#162)
    }


def status_runs(conn, tz, limit: int = STATUS_RUNS) -> list[dict]:
    """For Status: the latest run of each kind and every pinned run, newest first."""
    rows = conn.execute(
        f"""SELECT {RUN_COLUMNS} FROM analysis_runs r LEFT JOIN jobs j ON j.id = r.job_id
            WHERE r.pinned OR r.id IN (SELECT max(id) FROM analysis_runs GROUP BY kind)
            ORDER BY r.id DESC LIMIT %s""", (limit,)).fetchall()
    return [describe(conn, r, tz) for r in rows]


RUN_SHOWS = {"all": ("", ()), "pinned": ("WHERE r.pinned", ())}
RUN_SHOWS.update({k: ("WHERE r.kind = %s", (k,)) for k in RUN_KINDS})


def count_runs(conn, show: str = "all") -> int:
    where, params = RUN_SHOWS.get(show, RUN_SHOWS["all"])
    return conn.execute(f"SELECT count(*) FROM analysis_runs r {where}", params).fetchone()[0]


def list_runs(conn, tz, show: str = "all", limit: int = 50, offset: int = 0) -> list[dict]:
    where, params = RUN_SHOWS.get(show, RUN_SHOWS["all"])
    rows = conn.execute(
        f"""SELECT {RUN_COLUMNS} FROM analysis_runs r LEFT JOIN jobs j ON j.id = r.job_id {where}
            ORDER BY r.id DESC LIMIT %s OFFSET %s""", params + (limit, offset)).fetchall()
    return [describe(conn, r, tz) for r in rows]


def get_run(conn, run_id: int, tz) -> dict | None:
    row = conn.execute(f"SELECT {RUN_COLUMNS} FROM analysis_runs r LEFT JOIN jobs j ON j.id = r.job_id WHERE r.id = %s",
                       (run_id,)).fetchone()
    if row is None:
        return None
    run = describe(conn, row, tz)
    made = conn.execute(
        """SELECT count(*) FILTER (WHERE superseded_by IS NULL), count(*) FILTER (WHERE superseded_by IS NOT NULL)
           FROM findings WHERE run_id = %s""", (run_id,)).fetchone()
    rollups = conn.execute("SELECT count(*) FROM metric_rollups WHERE run_id = %s", (run_id,)).fetchone()[0]
    history = conn.execute("SELECT count(*) FROM metric_rollups_history WHERE run_id = %s", (run_id,)).fetchone()[0]
    run["made"] = {"findings_current": made[0], "findings_replaced": made[1], "rollups_current": rollups,
                   "rollups_history": history}
    return run


def _made(conn, sql: str, params: tuple, tz) -> dict | None:
    """Group what made a set of findings: the runs, the models and prompts, and when the latest was written."""
    rows = conn.execute(
        f"""SELECT f.run_id, f.route, f.model, f.prompt_version, f.created_at, r.models
            FROM findings f LEFT JOIN analysis_runs r ON r.id = f.run_id {sql}""", params).fetchall()
    if not rows:
        return None
    run_ids = sorted({r[0] for r in rows if r[0] is not None})
    models, prompts = [], []
    for _, route, model, version, _, run_models in rows:
        label = model_label(route, model, run_models)
        if label not in models:
            models.append(label)
        if version not in prompts:
            prompts.append(version)
    latest = max(r[4] for r in rows)
    return {"runs": run_ids, "unrecorded": any(r[0] is None for r in rows), "models": models,
            "prompts": sorted(prompts), "routes": sorted({r[1] for r in rows}), "latest": latest.astimezone(tz) if latest else None, "count": len(rows)}


def person_route(conn, job: str, pid: int) -> str | None:
    """The route the latest finished run of a job about this person took, from the settings recorded with it: for a run that
    stored nothing which could say. None without such a run."""
    row = conn.execute("""SELECT config FROM analysis_runs WHERE kind = %s AND status = 'done'
                            AND result->>'person_id' = %s ORDER BY started_at DESC, id DESC LIMIT 1""",
                       (job, str(pid))).fetchone()
    if not row:
        return None
    cfg.upgrade_old_names(row[0])  # a run from before #203 names the outside route by its old value
    if (on := cfg.get_path(row[0], "analysis.outside.enabled")) is not None:
        cfg.set_path(row[0], "analysis.outside.enabled", bool(on))  # until #657, any value such as 1 or a text was a yes
    return cfg.route(cfg.Config(row[0]), job)


def person_provenance(conn, pid: int, session_ids: list[int], tz) -> dict:
    """Which runs made what a person page shows (#55): the counts behind its figures, the ratings, topics,
    open loops and the summaries listed."""
    out: dict[str, Any] = {}
    row = conn.execute(
        """SELECT r.id, coalesce(r.finished_at, r.started_at) FROM analysis_runs r
           WHERE r.id = (SELECT max(run_id) FROM metric_rollups WHERE scope = 'person' AND person_id = %s)""",
        (pid,)).fetchone()
    out["counts"] = {"runs": [row[0]], "latest": row[1].astimezone(tz) if row[1] else None} if row else None
    out["label"] = _made(conn, """WHERE f.id = (SELECT id FROM findings WHERE kind = 'label' AND person_id = %s
                                  AND superseded_by IS NULL ORDER BY created_at DESC LIMIT 1)""", (pid,), tz)
    for key, kind in (("topics", "topic"), ("loops", "open_loop")):
        out[key] = _made(conn, "WHERE f.kind = %s AND f.person_id = %s AND f.superseded_by IS NULL", (kind, pid), tz)
    out["summaries"] = _made(
        conn, "WHERE f.kind = 'summary' AND f.superseded_by IS NULL AND f.session_id = ANY(%s)",
        (list(session_ids),), tz) if session_ids else None
    return out
