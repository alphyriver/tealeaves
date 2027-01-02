"""The tealeaves Postgres image (postgres/Dockerfile) and how the compose file and the release use it.

The image itself is started in tools/check_postgres_image.sh (CI job "Backup and restore"); these tests read the files
and run the entry point with stand-ins for the programs it starts.
"""
import os
import re
import subprocess
from pathlib import Path

import pytest
import yaml

APP = Path(__file__).resolve().parents[1]
REPO = APP.parent


def _compose():
    return yaml.safe_load((APP / "docker-compose.yml").read_text())


def test_postgres_service_runs_the_tealeaves_image():
    pg = _compose()["services"]["postgres"]
    assert pg["build"] == {"context": "./postgres"}
    assert pg["image"] == "${TEALEAVES_IMAGE:-tealeaves}-postgres:${TEALEAVES_TAG:-%s}" % (
        re.search(r'__version__ = "([^"]+)"', (APP / "tealeaves" / "__init__.py").read_text()).group(1))
    assert "pgdata19:/var/lib/postgresql" in pg["volumes"]


def test_the_image_line_follows_each_release():
    line = next(row for row in (APP / "docker-compose.yml").read_text().splitlines() if "-postgres:${TEALEAVES_TAG" in row)
    assert line.rstrip().endswith("# x-release-please-version")


def test_healthcheck_waits_over_tcp_and_allows_a_long_recovery():
    pg = _compose()["services"]["postgres"]
    assert "pg_isready -h 127.0.0.1" in pg["healthcheck"]["test"][1]
    assert pg["healthcheck"]["start_period"] == "1h"
    assert pg["stop_grace_period"] == "1m"


def test_one_pgvector_version_everywhere():
    """CI, the screenshots and the documents use the version the released image has (#368)."""
    found = {}
    for path in ("app/postgres/Dockerfile", ".github/workflows/ci.yml", ".github/workflows/screenshots.yml",
                 "docs/developer/development.md", "AGENTS.md"):
        found[path] = set(re.findall(r"pgvector/pgvector:([\w.-]+)", (REPO / path).read_text()))
    assert len(set.union(*found.values())) == 1 and all(found.values()), found
    assert re.fullmatch(r"[\d.]+-pg19", *set.union(*found.values()))


def _start(tmp_path, version=None, new=False):
    """Run the entry point with a stand-in for the stock one. version: of the data mounted as the old one; new:
    whether there is Postgres 19 data already. Returns the finished process and the new data folder."""
    old, data, bin_ = tmp_path / "old", tmp_path / "19" / "docker", tmp_path / "bin"
    for d in (old, data, bin_):
        d.mkdir(parents=True)
    if version:
        (old / "PG_VERSION").write_text(f"{version}\n")
    if new:
        (data / "PG_VERSION").write_text("19\n")
    for name, does in (("docker-entrypoint.sh", 'echo "started $*"'), ("gosu", 'shift; exec "$@"')):
        (bin_ / name).write_text(f"#!/bin/sh\n{does}\n")
        (bin_ / name).chmod(0o755)
    done = subprocess.run(["bash", str(APP / "postgres" / "entrypoint.sh"), "postgres"], capture_output=True, text=True,
                          env={"PATH": f"{bin_}:{os.environ['PATH']}", "PGDATA": str(data), "TEALEAVES_PG16_DATA": str(old)})
    return done, data


def test_postgres_16_data_stops_the_image_with_what_to_do(tmp_path):
    done, data = _start(tmp_path, version=16)
    assert done.returncode == 1 and "started" not in done.stdout
    assert "is from Postgres 16, which this version of tealeaves can't read" in done.stderr
    assert "Nothing was changed. Run tealeaves 0.11.0 first" in done.stderr
    assert "/blob/v0.11.0/docs/upgrading-postgres.md" in done.stderr  # at a tag, so the steps never move
    assert not list(data.iterdir())  # no new database in its place


@pytest.mark.parametrize("old", [{}, {"version": 16, "new": True}, {"new": True}])
def test_the_image_starts_on_nothing_and_on_its_own_data(tmp_path, old):
    """An old volume that is still mounted once there is Postgres 19 data changes nothing."""
    done, _ = _start(tmp_path, **old)
    assert (done.returncode, done.stdout, done.stderr) == (0, "started postgres\n", "")


def test_a_set_up_database_starts_as_postgres():
    """Straight away, with no chmod as root (#105)."""
    sh = (APP / "postgres" / "entrypoint.sh").read_text()
    assert 'exec gosu postgres docker-entrypoint.sh "$@"' in sh and '[ -s "$DATA/PG_VERSION" ]' in sh
    assert sh.rstrip().endswith('exec docker-entrypoint.sh "$@"')


def test_the_image_keeps_writes_low():
    """#105: WAL compression on, checkpoints every 15 minutes; #161: 256 MB of shared buffers. The CI check reads
    them back."""
    dockerfile = (APP / "postgres" / "Dockerfile").read_text()
    assert ('CMD ["postgres", "-c", "wal_compression=zstd", "-c", "checkpoint_timeout=15min", '
            '"-c", "log_checkpoints=off", \\\n     "-c", "shared_buffers=256MB"]') in dockerfile
    sh = (APP / "tools" / "check_postgres_image.sh").read_text()
    assert '= "zstd 15min 256MB" ]' in sh and '"Operation not permitted"' in sh


def test_ci_starts_the_image_hardened_on_each_kind_of_data():
    ci = yaml.safe_load((REPO / ".github" / "workflows" / "ci.yml").read_text())["jobs"]["backup"]
    assert ci["name"] == "Backup and restore" and "if" not in ci   # a required check, so it runs on every pull request
    assert [s["run"] for s in ci["steps"][-3:-1]] == ["bash tools/check_postgres_image.sh", "bash tools/check_backup.sh"]
    assert ci["steps"][-1]["run"] == "python tools/check_gateway_key.py"   # the key for an outside model (#8)
    sh = (APP / "tools" / "check_postgres_image.sh").read_text()
    assert ('HARDENED=(--cap-drop ALL --cap-add CHOWN --cap-add SETUID --cap-add SETGID --cap-add DAC_OVERRIDE\n'
            '          --security-opt no-new-privileges:true --group-add 10001)') in sh
    assert "chown -R 0:10001 ." in sh and "chmod 640 postgres_password" in sh   # the password as the compose files give it (#501)
    assert 'docker run -d --name "$RUN" "${HARDENED[@]}"' in sh
    for old in ("/var/lib/postgresql-16", "/var/lib/postgresql", "/var/lib/postgresql/data"):
        assert re.search(rf'^stops .*-v "\$RUN-old:{old}"', sh, re.M), old


def test_release_pushes_the_postgres_image():
    wf = (REPO / ".github" / "workflows" / "release.yml").read_text()
    assert "context: app/postgres" in wf
    assert "postgres-digest: ${{ steps.postgres.outputs.digest }}" in wf
    assert "${image}-postgres:${VERSION}" in wf


def test_no_grep_q_reads_from_a_pipe():
    """With pipefail, `cmd | grep -q` fails at random when grep stops reading before cmd has finished writing
    (SIGPIPE): main's checks failed this way after #117. Output is read whole, then searched."""
    for path in (APP / "postgres" / "entrypoint.sh", APP / "tools" / "check_postgres_image.sh",
                 APP / "tools" / "check_backup.sh"):
        code = "\n".join(line for line in path.read_text().splitlines() if not line.lstrip().startswith("#"))
        assert not re.search(r"\|\s*grep\s+-[A-Za-z]*q", code), path.name
