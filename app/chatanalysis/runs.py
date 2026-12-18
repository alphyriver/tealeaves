"""Run records: what produced each set of numbers, so a result can be traced and reproduced.

Every rollups rebuild and every LLM job gets a row in analysis_runs with the code version, a hash and
copy of the settings that shape the analysis, the models and the prompt or metric-definition versions.
metric_rollups and findings rows carry the run_id that wrote them. Before a rebuild replaces the rollups,
the old rows are copied to metric_rollups_history, which keeps the last analysis.rollup_history_runs runs
plus any run you pin (UPDATE analysis_runs SET pinned = true, notes = '...' WHERE id = ...).
"""
from __future__ import annotations

import copy
import hashlib
import json
import os
import subprocess
from pathlib import Path
from typing import Any

from psycopg.types.json import Jsonb

from . import __version__
from . import config as cfg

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
    return f"chatanalysis {__version__} (commit unknown)"


def run_config(c) -> dict[str, Any]:
    return {k: copy.deepcopy(c.get(k)) for k in RUN_CONFIG_KEYS}


def config_hash(conf: dict[str, Any]) -> str:
    blob = json.dumps(conf, sort_keys=True, separators=(",", ":"), default=str, ensure_ascii=False)
    return hashlib.sha256(blob.encode()).hexdigest()[:16]


def start(conn, kind: str, c, job_id: int | None = None, models: dict | None = None,
          versions: dict | None = None) -> int:
    """Record a run and commit it, so it is kept even if the work then fails and rolls back."""
    conf = run_config(c)
    run_id = conn.execute(
        """INSERT INTO analysis_runs (kind, job_id, code_version, config_hash, config, models, versions)
           VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING id""",
        (kind, job_id, code_version(), config_hash(conf), Jsonb(conf), Jsonb(models or {}), Jsonb(versions or {})),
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


def model_server(c) -> tuple[str, str]:
    """(kind, url) of the server that runs the local models. llm.ollama_url is the older name for the
    Ollama URL and still works when llm.model_server.url is not set."""
    kind = c.get("llm.model_server.kind") or "ollama"
    if kind not in MODEL_SERVER_KINDS:
        raise ValueError(f"llm.model_server.kind must be one of {', '.join(MODEL_SERVER_KINDS)}, not {kind!r}")
    url = c.get("llm.model_server.url") or (c.get("llm.ollama_url") if kind == "ollama" else None) or ""
    return kind, url.rstrip("/")


def model_server_models(c) -> dict[str, Any] | None:
    """What the model server has, so a run records exactly which weights were there.

    ollama: every pulled model with its digest (/api/tags). openai: every model id from /v1/models on any
    OpenAI-compatible server (llama.cpp, vLLM, ...), with the fields that identify its weights when the
    server gives them. The key, if the server needs one, is the model_server_api_key secret.
    None when the kind is none, no URL is set, or the server can't be reached: the run still goes ahead.
    """
    kind, url = model_server(c)
    if kind == "none" or not url:
        return None
    try:
        import httpx

        if kind == "ollama":
            tags = httpx.get(f"{url}/api/tags", timeout=3).json().get("models", [])
            models: dict[str, Any] = {m["name"]: (m.get("digest") or "")[:12] for m in tags if m.get("name")}
        else:
            key = cfg.read_secret("model_server_api_key", required=False)
            r = httpx.get(f"{url if url.endswith('/v1') else url + '/v1'}/models", timeout=3,
                          headers={"Authorization": f"Bearer {key}"} if key else {})
            r.raise_for_status()
            models = {m["id"]: _openai_model(m) for m in r.json().get("data", []) if m.get("id")}
    except Exception:
        return None
    return {"kind": kind, "models": models}


def litellm_routes(c) -> list[dict[str, Any]] | None:
    """Which model each alias (local-reader, ...) goes to, read from LiteLLM. litellm/config.yaml is covered
    by code_version, but a config of your own (LITELLM_CONFIG) is not, so the run records the routes.
    Only the alias, model and server address are kept; keys are never read back. None if LiteLLM is down."""
    base = (os.environ.get("LLM_BASE_URL") or c.get("llm.base_url") or "").rstrip("/")
    if not base:
        return None
    root = base[: -len("/v1")] if base.endswith("/v1") else base
    key = cfg.read_secret("litellm_master_key", required=False) or "sk-local"
    try:
        import httpx

        r = httpx.get(f"{root}/model/info", headers={"Authorization": f"Bearer {key}"}, timeout=3)
        r.raise_for_status()
        routes = []
        for d in r.json().get("data", []):
            params = d.get("litellm_params") or {}
            route = {"alias": d.get("model_name"), "model": params.get("model")}
            if params.get("api_base"):
                route["api_base"] = params["api_base"]
            routes.append(route)
    except Exception:
        return None
    return sorted(routes, key=lambda x: (str(x["alias"]), str(x["model"])))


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
