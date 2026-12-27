"""Export a pinned run to Parquet files (#9), so its numbers can be read outside the app and kept after the database
moves on.

`tealeaves export-run N` or the Export button on a pinned run writes a folder under exports.runs_dir
(./data/runs on the server), named for the day the run started: 2026-12-24-run-41/ with

- rollups.parquet: every figure as the run left it (regression._rollup_rows), one row per scope, person, chat,
  period and metric;
- findings.parquet: one row per finding the run wrote, with who and what it is about, the model and prompt
  version, but not its payload;
- finding_values.parquet: the numbers, true/false answers and labels from fixed lists in each finding's payload,
  one row per value, keyed by its path in the payload (big_five.openness.score);
- manifest.json: the run, the files with their row counts and SHA-256, and how many payload values were left out.

No message text goes in: a payload value is kept only when every key on its path is a field name tealeaves
defines and the value is a number, true or false, or one of the labels a prompt allows (a mood, a conflict style).
Summaries, quotes, evidence references, topic names and anything else a model wrote in its own words stay out.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from . import __version__
from . import checks

TABLES = ("rollups", "findings", "finding_values")
MANIFEST = "manifest.json"
RULE = ("Numbers, true or false, and labels from fixed lists only; no message text, quotes, evidence references "
        "or names a model wrote.")

# Labels a prompt allows for a key, so they can be kept; any other string is left out.
CATEGORIES: dict[str, frozenset[str]] = {
    "mood": frozenset({"positive", "neutral", "negative", "mixed"}),
    "conflict_handling": frozenset({*checks.CONFLICT_STYLES, checks.CONFLICT_UNCLEAR}),
    "style": frozenset(checks.CONFLICT_STYLES),
    "pick": frozenset({"first", "second", "same", "a", "b"}),
    "value": frozenset({"self-direction", "stimulation", "hedonism", "achievement", "power", "security",
                        "conformity", "tradition", "benevolence", "universalism"}),
}
# Field names of the payloads tealeaves asks models for that aren't in a JSON schema (person_labels, self_profile).
_PROMPT_KEYS = {"big_five", "communication_style", "values", "humour_styles", "affiliative", "self_enhancing",
                "teasing", "self_deprecating", "score", "confidence", "counts"}


def _schema_keys(schema: Any, out: set[str]) -> set[str]:
    if isinstance(schema, dict):
        for key, sub in (schema.get("properties") or {}).items():
            out.add(key)
            _schema_keys(sub, out)
        _schema_keys(schema.get("items"), out)
    return out


def known_keys() -> frozenset[str]:
    """Every field name a payload may use: the job schemas, the check fields and the prompts' own keys."""
    from . import check_jobs
    from .analysis import llm_jobs

    keys = set(_PROMPT_KEYS) | set(CATEGORIES)
    for schema in (*llm_jobs.SCHEMAS.values(), *check_jobs.SCHEMAS.values()):
        _schema_keys(schema, keys)
    for fields in (checks.SESSION_FIELDS, checks.SHORT_FIELDS, checks.POLITENESS_FIELDS):
        keys |= {k for k, _ in fields}
    keys |= {k for k, _n, _t in checks.TRAIT_FIELDS}
    return frozenset(keys - {"messages"})  # the ids of the messages a follow-up is from: evidence, which stays here


class ExportError(ValueError):
    """The run can't be exported: there is no such run, it isn't pinned or it hasn't finished."""


_INDEX = re.compile(r"\d+")


def payload_values(payload: Any, keys: frozenset[str]) -> tuple[list[tuple[str, float | None, bool | None, str | None]], int]:
    """([(path, number, flag, label)], values left out) for one payload; exactly one of number, flag and label is
    set on each row."""
    kept: list[tuple[str, float | None, bool | None, str | None]] = []
    dropped = 0

    def walk(node: Any, path: list[str]) -> None:
        nonlocal dropped
        if isinstance(node, dict):
            for k, v in node.items():
                if isinstance(k, str) and k in keys:
                    walk(v, [*path, k])
                else:
                    dropped += _leaves(v)
            return
        if isinstance(node, list):
            for i, v in enumerate(node):
                walk(v, [*path, str(i)])
            return
        if node is None:
            return
        name = ".".join(path)
        if isinstance(node, bool):
            kept.append((name, None, node, None))
        elif isinstance(node, (int, float)):
            kept.append((name, float(node), None, None))
        else:
            field = next((p for p in reversed(path) if not _INDEX.fullmatch(p)), None)
            if isinstance(node, str) and field in CATEGORIES and node in CATEGORIES[field]:
                kept.append((name, None, None, node))
            else:
                dropped += 1

    walk(payload, [])
    return kept, dropped


def _leaves(node: Any) -> int:
    if isinstance(node, dict):
        return sum(_leaves(v) for v in node.values())
    if isinstance(node, list):
        return sum(_leaves(v) for v in node)
    return 0 if node is None else 1


def _run(conn, run_id: int):
    row = conn.execute(
        """SELECT id, kind, status, pinned, notes, started_at, finished_at, code_version, config_hash, models,
                  versions FROM analysis_runs WHERE id = %s""", (run_id,)).fetchone()
    if row is None:
        raise ExportError(f"There is no run {run_id}.")
    if not row[3]:
        raise ExportError(f"Run {run_id} isn't pinned. Pin it first, so what it made is kept, then export it.")
    if row[2] != "done":
        raise ExportError(f"Run {run_id} hasn't finished, so there is nothing complete to export yet.")
    return row


def folder_name(run_id: int, started: datetime | None, tz: ZoneInfo) -> str:
    day = (started.astimezone(tz) if started else datetime.now(tz)).strftime("%Y-%m-%d")
    return f"{day}-run-{run_id}"


def _tables(conn, run_id: int) -> tuple[dict, int]:
    import pyarrow as pa

    from .regression import _rollup_rows

    rollups = sorted(_rollup_rows(conn, run_id).items(),
                     key=lambda kv: tuple("" if x is None else str(x) for x in kv[0]))
    rollup_table = pa.table({
        "scope": pa.array([k[0] for k, _ in rollups], pa.string()),
        "person_id": pa.array([k[1] for k, _ in rollups], pa.int64()),
        "chat_id": pa.array([k[2] for k, _ in rollups], pa.int64()),
        "period": pa.array([k[3] for k, _ in rollups], pa.string()),
        "period_start": pa.array([k[4] for k, _ in rollups], pa.date32()),
        "metric": pa.array([k[5] for k, _ in rollups], pa.string()),
        "value": pa.array([v for _, v in rollups], pa.float64()),
    })
    rows = conn.execute(
        """SELECT id, kind, person_id, chat_id, session_id, window_start, window_end, route, model, prompt_version,
                  confidence, superseded_by IS NOT NULL, created_at, payload
           FROM findings WHERE run_id = %s ORDER BY id""", (run_id,)).fetchall()
    stamp = pa.timestamp("us", tz="UTC")
    findings = pa.table({
        "finding_id": pa.array([r[0] for r in rows], pa.int64()),
        "kind": pa.array([r[1] for r in rows], pa.string()),
        "person_id": pa.array([r[2] for r in rows], pa.int64()),
        "chat_id": pa.array([r[3] for r in rows], pa.int64()),
        "session_id": pa.array([r[4] for r in rows], pa.int64()),
        "window_start": pa.array([r[5] for r in rows], stamp),
        "window_end": pa.array([r[6] for r in rows], stamp),
        "route": pa.array([r[7] for r in rows], pa.string()),
        "model": pa.array([r[8] for r in rows], pa.string()),
        "prompt_version": pa.array([r[9] for r in rows], pa.string()),
        "confidence": pa.array([r[10] for r in rows], pa.float64()),
        "superseded": pa.array([r[11] for r in rows], pa.bool_()),
        "created_at": pa.array([r[12] for r in rows], stamp),
    })
    keys = known_keys()
    ids, paths, numbers, flags, labels = [], [], [], [], []
    dropped = 0
    for r in rows:
        kept, left = payload_values(r[13], keys)
        dropped += left
        for path, number, flag, label in kept:
            ids.append(r[0])
            paths.append(path)
            numbers.append(number)
            flags.append(flag)
            labels.append(label)
    values = pa.table({
        "finding_id": pa.array(ids, pa.int64()), "key": pa.array(paths, pa.string()),
        "number": pa.array(numbers, pa.float64()), "flag": pa.array(flags, pa.bool_()),
        "label": pa.array(labels, pa.string()),
    })
    return {"rollups": rollup_table, "findings": findings, "finding_values": values}, dropped


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def export_run(conn, run_id: int, runs_dir: str | os.PathLike, tz: ZoneInfo) -> dict:
    """Write the run's folder and return its manifest (with "folder", the path written). Exporting a run again
    replaces the files in its folder."""
    import pyarrow.parquet as pq

    row = _run(conn, run_id)
    tables, dropped = _tables(conn, run_id)
    folder = Path(runs_dir) / folder_name(row[0], row[5], tz)
    folder.mkdir(parents=True, exist_ok=True)
    files = {}
    for name in TABLES:
        path = folder / f"{name}.parquet"
        part = path.with_suffix(".parquet.part")
        pq.write_table(tables[name], part, compression="zstd")
        os.replace(part, path)
        files[path.name] = {"rows": tables[name].num_rows, "sha256": _sha256(path)}
    manifest = {
        "tealeaves": __version__,
        "exported_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "run": {"id": row[0], "kind": row[1], "status": row[2], "pinned": row[3], "note": row[4],
                "started_at": row[5].isoformat() if row[5] else None,
                "finished_at": row[6].isoformat() if row[6] else None,
                "code_version": row[7], "config_hash": row[8], "models": row[9], "versions": row[10]},
        "files": files,
        "payload_values_left_out": dropped,
        "rule": RULE,
    }
    part = folder / (MANIFEST + ".part")
    part.write_text(json.dumps(manifest, indent=2, default=str) + "\n")
    os.replace(part, folder / MANIFEST)
    return {**manifest, "folder": str(folder)}


def exported(runs_dir: str | os.PathLike, run_id: int) -> str | None:
    """The folder a run was last exported to, or None."""
    base = Path(runs_dir)
    found = sorted(base.glob(f"*-run-{run_id}/{MANIFEST}")) if base.is_dir() else []
    return str(found[-1].parent) if found else None
