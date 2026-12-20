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


def test_postgres_service_runs_the_tealeaves_image_with_both_volumes():
    pg = _compose()["services"]["postgres"]
    assert pg["build"] == {"context": "./postgres"}
    assert pg["image"] == "${TEALEAVES_IMAGE:-tealeaves}-postgres:${TEALEAVES_TAG:-%s}" % (
        re.search(r'__version__ = "([^"]+)"', (APP / "tealeaves" / "__init__.py").read_text()).group(1))
    assert "pgdata19:/var/lib/postgresql" in pg["volumes"]
    assert "pgdata:/var/lib/postgresql-16" in pg["volumes"]


def test_the_image_line_follows_each_release():
    line = next(ln for ln in (APP / "docker-compose.yml").read_text().splitlines() if "-postgres:${TEALEAVES_TAG" in ln)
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
