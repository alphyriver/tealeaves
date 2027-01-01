"""Run the whole test suite in shards, side by side, each with a database of its own (#461): what CI runs.

    DATABASE_URL=... python tools/run_tests.py [--shards 4]     # from the app folder; empties those databases

The shards' databases are made on DATABASE_URL's server, named after its database (tealeaves_shard0 and so on). Every
test file runs exactly once. Their coverage is added up, and the run fails below the bar in pyproject.toml.
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

APP = Path(__file__).resolve().parents[1]
# After the others, one at a time: the first reads how far the whole server has written, and the second drops a database
# while every migrate() looks at all of them.
ALONE = {"test_settings_writes.py", "test_cov_db.py"}
SECONDS = {"test_search_index.py": 157, "test_models_on_your_network.py": 65, "test_chats_by_account.py": 64,
           "test_signs_in_names.py": 55, "test_own_model_capitals.py": 53, "test_settings_read_strictly.py": 53,
           "test_status_steps.py": 50, "test_search.py": 49, "test_demo_notice.py": 45, "test_search_forms.py": 43,
           "test_long_lists.py": 40, "test_whose_export.py": 37, "test_cov_cli.py": 36, "test_person_order.py": 33,
           "test_check_status.py": 31, "test_names_train.py": 30, "test_model_missing.py": 28,
           "test_model_download.py": 27, "test_model_test.py": 27, "test_gone_stays_gone.py": 25,
           "test_follow_ups.py": 24, "test_overview.py": 20, "test_cov_desktop_import.py": 18,
           "test_recent_searches.py": 18, "test_every_check.py": 17, "test_screenshots_workflow.py": 15,
           "test_check_jobs.py": 14, "test_ask.py": 13, "test_chats_page.py": 13, "test_labels.py": 12,
           "test_people_selection.py": 12, "test_sign_in.py": 12, "test_written_onto.py": 12,
           "test_chats_in_any_order.py": 11, "test_demo_copy.py": 11, "test_backups.py": 10,
           "test_cov_mcp_server.py": 10, "test_model_switch.py": 10, "test_readiness.py": 10,
           "test_settings_misread.py": 10}  # the slow ones, as measured for #703; the rest go by size


def split(files: list[Path], shards: int) -> list[list[Path]]:
    """files in shards that take about as long: the longest first, each to the shard with the least so far."""
    def cost(f: Path) -> float:
        return SECONDS.get(f.name) or f.stat().st_size / 4500
    out: list[list[Path]] = [[] for _ in range(shards)]
    for f in sorted(files, key=lambda f: (-cost(f), f.name)):
        min(out, key=lambda s: sum(map(cost, s))).append(f)
    return [s for s in out if s]


def database(url: str, name: str) -> str:
    """The address of an empty database called <url's own>_<name>, on the same server."""
    import psycopg
    from psycopg import sql
    parts = urlsplit(url)
    new = f"{parts.path.lstrip('/')}_{name}"
    with psycopg.connect(url, autocommit=True) as conn:
        conn.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(new)))
        conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(new)))
    return urlunsplit(parts._replace(path=f"/{new}"))


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--shards", type=int, default=4)
    shards = max(1, p.parse_args(argv).shards)
    url = os.environ.get("DATABASE_URL")
    if not url:
        sys.exit("Set DATABASE_URL to a Postgres the tests may empty (docs/developer/development.md).")
    files = sorted((APP / "tests").rglob("test_*.py"))
    groups = split([f for f in files if f.name not in ALONE], shards)
    last = [f for f in files if f.name in ALONE]
    assert sorted(sum(groups, last)) == files
    for old in APP.glob(".coverage.shard*"):
        old.unlink()

    # The role for Grafana belongs to the server, so on a new one, shards that migrate at once would each try to make it.
    # Made in a new database, as the one in DATABASE_URL may hold what another branch's migrations left.
    subprocess.run([sys.executable, "-c", "from tealeaves import db; db.migrate()"], cwd=APP, check=True,
                   env={**os.environ, "DATABASE_URL": database(url, "role")})
    databases = [database(url, f"shard{i}") for i in range(len(groups) + 1)]

    def start(i: int, group: list[Path]) -> tuple[subprocess.Popen, Path]:
        log = APP / f".shard{i}.log"
        env = {**os.environ, "DATABASE_URL": databases[i], "COVERAGE_FILE": str(APP / f".coverage.shard{i}")}
        with open(log, "w") as f:
            return subprocess.Popen([sys.executable, "-m", "pytest", "-ra", "-p", "no:cacheprovider", "--cov", "--cov-report=",
                                     "--cov-fail-under=0", *(str(x.relative_to(APP)) for x in group)],
                                    cwd=APP, env=env, stdout=f, stderr=subprocess.STDOUT), log

    def finish(i: int, run: subprocess.Popen, log: Path) -> bool:
        code = run.wait()
        text = log.read_text(errors="replace")
        log.unlink()
        print(f"--- shard {i}: {'passed' if code == 0 else f'FAILED (exit {code})'}, after {time.monotonic() - began:.0f} s")
        print(text if code else text.rstrip().rsplit("\n", 1)[-1], flush=True)
        return code == 0

    began = time.monotonic()
    running = [(i, *start(i, group)) for i, group in enumerate(groups)]
    good = [finish(*r) for r in running]
    if last:
        good.append(finish(len(groups), *start(len(groups), last)))

    def coverage(*args: str) -> subprocess.CompletedProcess:
        return subprocess.run([sys.executable, "-m", "coverage", *args], cwd=APP, capture_output=True, text=True)
    combined = coverage("combine", *(str(f) for f in sorted(APP.glob(".coverage.shard*"))))
    report = coverage("report")
    print(combined.stderr + report.stdout + report.stderr)
    if summary := os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(summary, "a") as f:
            f.write(coverage("report", "--format=markdown").stdout)
    return 0 if all(good) and combined.returncode == 0 and report.returncode == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
