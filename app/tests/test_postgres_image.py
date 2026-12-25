"""The tealeaves Postgres image (postgres/Dockerfile) and how the compose file and the release use it.

The upgrade itself runs end to end in tools/check_postgres_upgrade.sh (CI job "Postgres 16 to 19 upgrade"); these
tests read the files, so a change that would break the automatic upgrade shows up in the unit tests too.
"""
import re
from pathlib import Path

import yaml

APP = Path(__file__).resolve().parents[1]
REPO = APP.parent


def _compose():
    return yaml.safe_load((APP / "docker-compose.yml").read_text())


def test_postgres_service_runs_the_tealeaves_image_and_the_old_data_only_for_an_upgrade():
    pg = _compose()["services"]["postgres"]
    assert pg["build"] == {"context": "./postgres"}
    assert pg["image"] == "${TEALEAVES_IMAGE:-tealeaves}-postgres:${TEALEAVES_TAG:-%s}" % (
        re.search(r'__version__ = "([^"]+)"', (APP / "tealeaves" / "__init__.py").read_text()).group(1))
    assert "pgdata19:/var/lib/postgresql" in pg["volumes"]
    # The Postgres 16 data is no longer mounted (#16); docker-compose.pg16.yml adds it for an install on 0.6.0 or older.
    assert not any("postgresql-16" in v for v in pg["volumes"]) and "pgdata" not in _compose()["volumes"]
    override = yaml.safe_load((APP / "docker-compose.pg16.yml").read_text())
    assert override == {"services": {"postgres": {"volumes": ["pgdata:/var/lib/postgresql-16"]}},
                        "volumes": {"pgdata": None}}


def test_the_image_line_follows_each_release():
    line = next(row for row in (APP / "docker-compose.yml").read_text().splitlines() if "-postgres:${TEALEAVES_TAG" in row)
    assert line.rstrip().endswith("# x-release-please-version")


def test_healthcheck_waits_over_tcp_and_allows_a_long_upgrade():
    pg = _compose()["services"]["postgres"]
    assert "pg_isready -h 127.0.0.1" in pg["healthcheck"]["test"][1]
    assert pg["healthcheck"]["start_period"] == "1h"
    assert pg["stop_grace_period"] == "1m"


def test_dockerfile_carries_postgres_16_with_the_same_pgvector():
    df = (APP / "postgres" / "Dockerfile").read_text()
    froms = re.findall(r"^FROM pgvector/pgvector:(\S+)-pg(\d+)", df, re.M)
    assert [v for _, v in froms] == ["16", "19"]
    assert len({p for p, _ in froms}) == 1  # pg_upgrade needs pgvector at one version on both sides
    assert "COPY --from=pg16 /usr/lib/postgresql/16 /usr/lib/postgresql/16" in df
    assert "COPY --from=pg16 /usr/share/postgresql/16 /usr/share/postgresql/16" in df


def test_entrypoint_upgrades_only_once_and_safely():
    sh = (APP / "postgres" / "entrypoint.sh").read_text()
    assert '[ ! -s "$NEW_DATA/PG_VERSION" ] && [ -s "$OLD_DATA/PG_VERSION" ]' in sh  # only an empty new folder
    assert '[ "$version" = 16 ]' in sh
    assert 'postmaster.pid' in sh                       # never beside a running Postgres 16
    assert "--copy --check" in sh and sh.count("--copy") == 2  # the old files are read, never linked or moved
    assert 'find "$NEW_DATA" -mindepth 1 -delete' in sh  # a failure leaves no half-made database behind
    assert sh.rstrip().endswith('exec docker-entrypoint.sh "$@"')
    # a database that is set up already starts as postgres, with no chmod as root (#105)
    assert 'exec gosu postgres docker-entrypoint.sh "$@"' in sh and '[ -s "$NEW_DATA/PG_VERSION" ]' in sh


def test_the_image_keeps_writes_low():
    """#105: WAL compression on, checkpoints every 15 minutes; #161: 256 MB of shared buffers. The CI check reads
    them back."""
    dockerfile = (APP / "postgres" / "Dockerfile").read_text()
    assert ('CMD ["postgres", "-c", "wal_compression=zstd", "-c", "checkpoint_timeout=15min", '
            '"-c", "log_checkpoints=off", \\\n     "-c", "shared_buffers=256MB"]') in dockerfile
    sh = (APP / "tools" / "check_postgres_upgrade.sh").read_text()
    assert '= "zstd 15min 256MB " ]' in sh and '"Operation not permitted"' in sh


def test_entrypoint_needs_no_fowner():
    """Root may chmod a file it owns, but one already chown'd to postgres only with CAP_FOWNER, which a hardened
    container drops (#16): every chmod comes before the chown of the same path."""
    lines = (APP / "postgres" / "entrypoint.sh").read_text().splitlines()
    for i, line in enumerate(lines):
        m = re.match(r'\s*chmod \d+ (\S+)', line)
        if m:
            path = m.group(1)
            assert not any(re.match(rf'\s*chown postgres:postgres {re.escape(path)}$', earlier) for earlier in lines[:i]), line


def test_ci_runs_the_image_upgrade_hardened():
    sh = (APP / "tools" / "check_postgres_upgrade.sh").read_text()
    assert ('HARDENED=(--cap-drop ALL --cap-add CHOWN --cap-add SETUID --cap-add SETGID --cap-add DAC_OVERRIDE\n'
            '          --security-opt no-new-privileges:true)') in sh
    assert 'docker run -d --name "$1" "${HARDENED[@]}"' in sh


def test_release_pushes_the_postgres_image():
    wf = (REPO / ".github" / "workflows" / "release.yml").read_text()
    assert "context: app/postgres" in wf
    assert "postgres-digest: ${{ steps.postgres.outputs.digest }}" in wf
    assert "${image}-postgres:${VERSION}" in wf


def test_ci_checks_both_upgrades():
    sh = (APP / "tools" / "check_postgres_upgrade.sh").read_text()
    assert "bash tools/upgrade_postgres.sh" in sh
    assert "docker build -q -t \"$PG_IMAGE\" postgres" in sh
    assert "A restart has nothing to upgrade" in sh and "A new install" in sh


def test_no_grep_q_reads_from_a_pipe():
    """With pipefail, `cmd | grep -q` fails at random when grep stops reading before cmd has finished writing
    (SIGPIPE): main's upgrade check failed this way after #117. Output is read whole, then searched."""
    import re
    for path in (APP / "postgres" / "entrypoint.sh", APP / "tools" / "check_postgres_upgrade.sh",
                 APP / "tools" / "upgrade_postgres.sh"):
        code = "\n".join(line for line in path.read_text().splitlines() if not line.lstrip().startswith("#"))
        assert not re.search(r"\|\s*grep\s+-[A-Za-z]*q", code), path.name
