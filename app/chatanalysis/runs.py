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


def ollama_models(c) -> dict[str, str] | None:
    """Names and digests of the models Ollama has pulled, so a run records exactly which weights were there.
    Which alias (local-reader, ...) maps to which model is in litellm/config.yaml, covered by code_version."""
    url = (c.get("llm.ollama_url") or "").rstrip("/")
    if not url:
        return None
    try:
        import httpx

        tags = httpx.get(f"{url}/api/tags", timeout=3).json().get("models", [])
        return {m["name"]: (m.get("digest") or "")[:12] for m in tags if m.get("name")}
    except Exception:  # Ollama down or unreachable: the run still goes ahead
        return None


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
