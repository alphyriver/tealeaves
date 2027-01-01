"""Nightly encrypted backups (#4): the backup service in the compose file and the Postgres image, and what the
Status page says about the newest backup. The backup and restore themselves run end to end in tools/check_backup.sh
(CI job "Backup and restore"); these tests read the files and the page.
"""
import os
import re
import subprocess
import time
from datetime import datetime, timedelta, timezone
from html import unescape
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
import yaml

APP = Path(__file__).resolve().parents[1]
REPO = APP.parent
needs_db = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")


def test_the_backup_service_runs_the_postgres_image_with_the_secrets_and_a_folder():
    services = yaml.safe_load((APP / "docker-compose.yml").read_text())["services"]
    b = services["backup"]
    assert b["image"] == services["postgres"]["image"] and b["build"] == {"context": "./postgres"}
    assert b["entrypoint"] == ["tealeaves-backup.sh"] and b["command"] == ["run"]
    assert "${BACKUP_DIR:-./backups}:/backups" in b["volumes"]
    # only its two secrets, read-only, never the whole folder with pseudonym.key and session.key; and not as root
    mounts = [v for v in b["volumes"] if isinstance(v, dict)]
    assert sorted(m["target"].rsplit("/", 1)[1] for m in mounts) == ["backup_age_recipient", "postgres_password"]
    assert all(m["read_only"] and m["bind"]["create_host_path"] is False for m in mounts)
    assert not any(isinstance(v, str) and "secrets" in v for v in b["volumes"])
    assert b["user"] == "999:999" and b["group_add"] == ["10001"]
    assert b["environment"]["BACKUP_AT"] == "${BACKUP_AT:-02:30}" and b["environment"]["PGHOST"] == "postgres"
    assert b["depends_on"] == {"postgres": {"condition": "service_healthy"}}
    line = next(row for row in (APP / "docker-compose.yml").read_text().splitlines()
                if "-postgres:${TEALEAVES_TAG" in row and "backup" not in row and row.strip().startswith("image"))
    assert line.rstrip().endswith("# x-release-please-version")


def test_the_image_has_age_and_the_backup_script():
    dockerfile = (APP / "postgres" / "Dockerfile").read_text()
    assert "apt-get install -y --no-install-recommends age" in dockerfile
    assert "COPY backup.sh /usr/local/bin/tealeaves-backup.sh" in dockerfile
    script = APP / "postgres" / "backup.sh"
    assert os.access(script, os.X_OK)
    subprocess.run(["bash", "-n", str(script)], check=True)
    text = script.read_text()
    # encrypted to a public key only, kept 7 nightly and 4 weekly, weekly copies as hard links
    assert 'pg_dump -Fc --compress=zstd:3 "${LEFT_OUT[@]/#/--exclude-table-data=public.}" | age -R "$RECIPIENT"' in text
    assert "KEEP_DAILY=${BACKUP_KEEP_DAILY:-7}" in text and "KEEP_WEEKLY=${BACKUP_KEEP_WEEKLY:-4}" in text
    assert "ln -f --" in text and "umask 077" in text
    assert "flock -n -E 75 9" in text and "-name '.tealeaves-*.dump.age.part' -delete" in text   # one at a time, no leftovers
    assert "Sunday" not in text


@pytest.mark.parametrize("compose", [APP / "docker-compose.yml", REPO / "docker" / "docker-compose.yml"], ids=["app", "docker"])
def test_every_backup_setting_reaches_the_backup_service(compose):
    # .env only fills in the compose file: a setting it doesn't pass on does nothing (#330).
    env = yaml.safe_load(compose.read_text())["services"]["backup"]["environment"]
    script = (APP / "postgres" / "backup.sh").read_text()
    settings = dict(re.findall(r"^\w+=\$\{(BACKUP_(?:AT|KEEP_\w+)):-([^}]+)\}", script, re.M))
    assert set(settings) == {"BACKUP_AT", "BACKUP_KEEP_DAILY", "BACKUP_KEEP_WEEKLY"}
    for name, default in settings.items():
        assert env[name] == f"${{{name}:-{default}}}", name
    listed = dict(re.findall(r"^# (BACKUP_\w+)=(\S+)", (REPO / "docker" / "example.env").read_text(), re.M))
    assert {n: listed.get(n) for n in settings} == settings
    docs = (REPO / "docs" / "guides" / "backups.md").read_text()
    assert all(f"`{n}`" in docs for n in settings)


def _script(tmp_path, mode: str = "once", **env) -> dict:
    """How to start the script in a folder of its own, with stand-ins for the database and age."""
    tools = tmp_path / "bin"
    tools.mkdir(exist_ok=True)
    for name, does in (("psql", "exit 0"), ("pg_dump", "echo dump"), ("age", 'cat > "$4"')):  # age -R key -o file
        (tools / name).write_text(f"#!/bin/sh\n{does}\n")
        (tools / name).chmod(0o755)
    (tmp_path / "key").write_text("age1synthetic\n")
    return {"args": ["bash", str(APP / "postgres" / "backup.sh"), mode], "text": True,
            "env": {"PATH": f"{tools}:{os.environ['PATH']}", "BACKUP_DIR": str(tmp_path / "backups"),
                    "BACKUP_RECIPIENT_FILE": str(tmp_path / "key"), **env}}


def _backup_once(tmp_path, **env) -> subprocess.CompletedProcess:
    return subprocess.run(**_script(tmp_path, **env), capture_output=True)


@needs_db
def test_the_service_says_when_it_runs_once_the_tables_are_there(tmp_path, conn):
    """#396: its clock is TZ, not the app's time zone, so Settings shows what this service says of itself."""
    script = (APP / "postgres" / "backup.sh").read_text()
    statement = re.search(r"\ntell\(\) \{.*?<<'SQL'\n(.*?)SQL\n", script, re.S)[1]
    from tealeaves import config as cfg

    def tell(at, tz):
        values = {"at": at, "tz": tz, "problem": "", "next": "1790000000", "known": "true", "then": "+0200", "later": "+0100"}
        conn.execute(re.sub(r":'(\w+)'", r"%(\1)s::text", statement), values)
    for at, tz in (("02:30", "Etc/UTC"), ("04:00", "Europe/Berlin"), ("04:00", "Europe/Berlin")):
        tell(at, tz)
        assert cfg.get_state(conn, "backup_schedule") == {
            "at": at, "tz": tz, "next": 1790000000, "known": True, "offsets": ["+0200", "+0100"]}
    # a setting it stops at takes the schedule's place, so Settings promises no backup that won't come
    assert script.count(" refuse ") == 3
    refuse = re.search(r"^refuse\(\) .*$", script, re.M)[0]
    for mode, told in (("run", "told no\n"), ("once", "")):   # a one-off backup leaves the service's record alone
        out = subprocess.run(["bash", "-euc", f'MODE={mode}; say() {{ :; }}; tell() {{ echo "told $1"; }}\n{refuse}\nrefuse no'],
                             capture_output=True, text=True)
        assert (out.returncode, out.stdout) == (1, told)
    # it is said again every night, also when nothing changed, so that Settings can tell when the service is gone
    conn.execute("UPDATE settings SET updated_at = now() - interval '9 days' WHERE key = 'state.backup_schedule'")
    tell("04:00", "Europe/Berlin")
    assert conn.execute("SELECT updated_at = now() FROM settings WHERE key = 'state.backup_schedule'").fetchone()[0]
    # and it doesn't hold up the nights: the first try can come before the app has made the tables
    assert re.search(r'while true; do\n.*record_schedule "\$next" 9>&- & recorder=\$!.*\n    sleep \$\(\(next - now\)\) & wait \$![^\n]*\n    once', script, re.S)


@pytest.mark.parametrize("tz, known", [("JST-9", True), ("<+09>-9", True), ("Nowhere/Town", False), ("Nowhere/Town3", False), ("A1", False)])
def test_the_service_tells_a_zone_it_knows_from_one_date_takes_for_utc(tz, known):
    """#396: date never complains. tools/check_backup.sh tries the zones that the image has."""
    script = (APP / "postgres" / "backup.sh").read_text()
    function = re.search(r"^zone_known\(\) \{.*?^\}", script, re.M | re.S)[0]
    out = subprocess.run(["bash", "-uc", f"{function}\nzone_known"], env={**os.environ, "TZ": tz})
    assert (out.returncode == 0) is known


def _old_copies(tmp_path, n: int = 9) -> None:
    for folder in ("daily", "weekly"):
        (tmp_path / "backups" / folder).mkdir(parents=True)
        for d in range(1, n + 1):
            f = tmp_path / "backups" / folder / f"tealeaves-2026-01-0{d}-023000.dump.age"
            f.touch()
            os.utime(f, (0, 0))


def _kept(tmp_path) -> tuple[int, int]:
    return tuple(len(list((tmp_path / "backups" / f).glob("tealeaves-*.dump.age"))) for f in ("daily", "weekly"))


@pytest.mark.parametrize("env, kept", [({}, (7, 4)), ({"BACKUP_KEEP_DAILY": "3", "BACKUP_KEEP_WEEKLY": "2"}, (3, 2)),
                                       ({"BACKUP_KEEP_DAILY": "1", "BACKUP_KEEP_WEEKLY": "0"}, (1, 0))])
def test_as_many_copies_stay_as_the_settings_say(tmp_path, env, kept):
    _old_copies(tmp_path)
    r = _backup_once(tmp_path, **env)
    assert r.returncode == 0, r.stderr
    assert _kept(tmp_path) == kept
    newest = max((tmp_path / "backups" / "daily").glob("tealeaves-*.dump.age"))
    assert newest.name > "tealeaves-2026-02" and newest.read_text() == "dump\n"   # tonight's copy is one of them


@pytest.mark.parametrize("name, value", [("BACKUP_KEEP_DAILY", "0"), ("BACKUP_KEEP_DAILY", "week"),
                                         ("BACKUP_KEEP_DAILY", "-1"), ("BACKUP_KEEP_DAILY", "08"),
                                         ("BACKUP_KEEP_WEEKLY", "none"), ("BACKUP_KEEP_WEEKLY", "1.5")])
def test_a_number_of_copies_that_makes_no_sense_stops_before_anything_is_deleted(tmp_path, name, value):
    _old_copies(tmp_path)
    r = _backup_once(tmp_path, **{name: value})
    assert r.returncode == 1 and f"{name} must be a whole number" in r.stderr and f"not {value}" in r.stderr
    assert _kept(tmp_path) == (9, 9)


WAITS = "command -p sleep 20"   # what the service's stand-in sleep does from the night that a test doesn't wait for


def test_the_service_stops_as_soon_as_it_is_asked_to(tmp_path):
    """#587: bash runs a trap only after the command it waits for, and in a container it ignores TERM without one, so
    `docker compose stop` took ten seconds and ended it by force."""
    start = _script(tmp_path, "run")
    (tmp_path / "bin" / "sleep").write_text(f"#!/bin/sh\necho waiting\n{WAITS}\n")
    (tmp_path / "bin" / "sleep").chmod(0o755)
    with subprocess.Popen(**start, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as service:
        try:
            assert service.stdout.readline() == "waiting\n"
            service.terminate()
            assert service.wait(timeout=5) == 0
        finally:
            service.kill()
    assert not (tmp_path / "backups").exists()   # it doesn't make tonight's on its way out


@pytest.mark.parametrize("key", ["age1synthetic\n", ""], ids=["a backup", "a failed one"])
def test_a_backup_by_hand_works_after_the_nightly_one(tmp_path, key):
    """#468: the service that runs every night kept its lock, so `once` beside it was refused until a restart."""
    start = _script(tmp_path, "run")
    (tmp_path / "key").write_text(key)
    # it waits for its first night no time at all, and then says that it waits for the next
    (tmp_path / "bin" / "sleep").write_text(
        f'#!/bin/sh\nif [ -e "{tmp_path}/slept" ]; then echo waiting; {WAITS}; else : > "{tmp_path}/slept"; fi\n')
    (tmp_path / "bin" / "sleep").chmod(0o755)
    with subprocess.Popen(**start, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as service:
        try:
            assert service.stdout.readline() == "waiting\n"
            (tmp_path / "key").write_text("age1synthetic\n")
            # with the same stand-ins: written anew, one could be busy, as the service may still be running it
            once = {**start, "args": [*start["args"][:-1], "once"]}
            by_hand = subprocess.run(**once, capture_output=True, stdin=subprocess.DEVNULL)
        finally:
            service.kill()
            service.stdin.close()
    assert by_hand.returncode == 0 and "backed up to" in by_hand.stderr, by_hand.stderr


def test_a_backup_is_refused_while_another_one_runs(tmp_path):
    start = _script(tmp_path)
    (tmp_path / "bin" / "pg_dump").write_text("#!/bin/sh\necho dumping >&2\nread -r _\necho dump\n")
    with subprocess.Popen(**start, stdin=subprocess.PIPE, stderr=subprocess.PIPE) as first:
        assert first.stderr.readline() == "dumping\n"
        # with the same stand-ins: written anew, one could be cut short just as the first run starts it
        second = subprocess.run(**start, capture_output=True, stdin=subprocess.DEVNULL)
        assert second.returncode == 1 and "another backup is running" in second.stderr
        first.communicate("go on\n", timeout=30)
    assert first.returncode == 0 and _kept(tmp_path) == (1, 1)


# What stands in for a step that fails, the reason that is recorded, and the (daily, weekly) copies left of nine each.
STOPS = {
    "the folder can't be made": ("mkdir", "exit 1", "the folder daily can't be made in {dir}", (9, 9)),
    "the folder can't be written": (None, "mkdir {dir}/.lock", "{dir}/.lock can't be written", (9, 9)),
    "the folder can't be locked": ("flock", "exit 71", "{dir}/.lock can't be locked (exit 71)", (9, 9)),
    "the file can't be read": ("stat", "exit 1", "the finished backup couldn't be put in {dir}/daily", (9, 9)),
    "the file isn't put in place": ("mv", "exit 1", "the finished backup couldn't be put in {dir}/daily", (9, 9)),
    "no weekly copy": ("ln", "rm -r {dir}/weekly; exit 1", "the daily copy is good, but the weekly copy couldn't be put in {dir}/weekly", (7, 0)),
    "no weekly folder": ("mkdir", "case $2 in */weekly) rm -rf {dir}/weekly; exit 1;; esac",
                         "the daily copy is good, but the weekly copy couldn't be put in {dir}/weekly", (7, 0))}


@pytest.mark.parametrize("mode", ["once", "run"])
@pytest.mark.parametrize("tool, does, why, kept", STOPS.values(), ids=STOPS)
def test_a_backup_that_goes_wrong_is_recorded_as_failed_with_its_reason(tmp_path, mode, tool, does, why, kept):
    """#470: under `run`, set -e is off inside a backup, so such a night counted as done or left no trace at all."""
    _old_copies(tmp_path)
    start, folder, said = _script(tmp_path, mode), tmp_path / "backups", tmp_path / "said"
    does, why = does.format(dir=folder), why.format(dir=folder)
    if tool is None:
        subprocess.run(does.split(), check=True)
    else:
        (tmp_path / "bin" / tool).write_text(f"#!/bin/sh\n{does}\n")
        (tmp_path / "bin" / tool).chmod(0o755)
    # a row is started, and then ends as the last values say; the schedule is another matter
    (tmp_path / "bin" / "psql").write_text(
        f'#!/bin/sh\ncase "$*" in *INSERT*) echo started >> "{said}"; echo 7;; *status=*) echo "$*" >> "{said}";; esac\n')
    nights = 1
    if mode == "once":
        r = subprocess.run(**start, capture_output=True)
        assert r.returncode == 1 and "the backup failed: " in r.stderr and why in r.stderr, r.stderr
    else:   # two nights come at once: the second is tried although the first went wrong
        nights = 2
        (tmp_path / "bin" / "sleep").write_text(
            f'#!/bin/sh\necho >> "{tmp_path}/slept"\n[ $(wc -l < "{tmp_path}/slept") -lt 3 ] || {{ echo waiting; {WAITS}; }}\n')
        (tmp_path / "bin" / "sleep").chmod(0o755)
        with subprocess.Popen(**start, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as service:
            assert service.stdout.readline() == "waiting\n"
            service.kill()
            service.stdin.close()
    rows = said.read_text().splitlines()
    assert rows[::2] == ["started"] * nights and len(rows) == 2 * nights
    for row in rows[1::2]:
        assert "id=7 " in row and "status=failed" in row and row.endswith(why)
        assert ("file= bytes=0" if "the daily copy is good" not in row else "bytes=5") in row.replace("-v ", "")
    assert _kept(tmp_path) == kept and not list(folder.rglob("*.part"))   # what is no use doesn't take up the disk


def test_a_disk_without_hard_links_gets_a_weekly_copy_of_its_own(tmp_path):
    start = _script(tmp_path)
    (tmp_path / "bin" / "ln").write_text("#!/bin/sh\nexit 1\n")
    (tmp_path / "bin" / "ln").chmod(0o755)
    r = subprocess.run(**start, capture_output=True)
    assert r.returncode == 0, r.stderr
    [daily], [weekly] = ([*(tmp_path / "backups" / f).iterdir()] for f in ("daily", "weekly"))
    assert daily.name == weekly.name and weekly.read_text() == "dump\n" and daily.stat().st_ino != weekly.stat().st_ino


def test_no_weekly_copy_is_tried_when_none_is_asked_for(tmp_path):
    start = _script(tmp_path, BACKUP_KEEP_WEEKLY="0")
    for tool, does in (("ln", "exit 1"), ("cp", "exit 1"), ("mkdir", 'case $2 in */weekly) exit 1;; esac; exec /bin/mkdir "$@"')):
        (tmp_path / "bin" / tool).write_text(f"#!/bin/sh\n{does}\n")
        (tmp_path / "bin" / tool).chmod(0o755)
    r = subprocess.run(**start, capture_output=True)
    assert r.returncode == 0 and _kept(tmp_path) == (1, 0), r.stderr


def _weekly_after(tmp_path, nights: range, took) -> list[int]:
    """Back up once a night, as if the dump of night n had taken took(n) minutes, and say which nights' copies are in weekly."""
    start = _script(tmp_path)
    for night in nights:
        (tmp_path / "bin" / "date").write_text(f"#!/bin/sh\necho night-{night:02}\n")
        (tmp_path / "bin" / "date").chmod(0o755)
        for f in (tmp_path / "backups").glob("*/tealeaves-*"):   # as old as each is when tonight's dump is done
            before = int(f.name[16:18])
            then = time.time() - 60 * ((night - before) * 1440 + took(night) - took(before))
            os.utime(f, (then, then))
        r = subprocess.run(**start, capture_output=True)
        assert r.returncode == 0, r.stderr
    return sorted(int(f.name[16:18]) for f in (tmp_path / "backups" / "weekly").iterdir())


TOOK = {"as long every night": lambda n: 20, "longer every night": lambda n: 20 + n, "shorter every night": lambda n: 60 - n,
        "now longer, now shorter": lambda n: 20 + 180 * (n % 4 < 2)}


@pytest.mark.parametrize("took", TOOK.values(), ids=TOOK)
def test_weekly_copies_are_seven_nights_apart_however_long_a_dump_takes(tmp_path, took):
    """#578: a copy was due after six days to the minute, so a dump that took longer than the last one made it a night early."""
    assert _weekly_after(tmp_path, range(1, 8), took) == [1]   # six nights later there is none yet
    assert _weekly_after(tmp_path, range(8, 9), took) == [1, 8]
    assert _weekly_after(tmp_path, range(9, 30), took) == [8, 15, 22, 29]


def test_weekly_copies_from_before_that_are_six_nights_apart_go_one_by_one(tmp_path):
    (tmp_path / "backups" / "weekly").mkdir(parents=True)
    for night in (1, 7, 13, 19):
        (tmp_path / "backups" / "weekly" / f"tealeaves-night-{night:02}.dump.age").touch()
    assert _weekly_after(tmp_path, range(20, 26), lambda n: 20 + n) == [1, 7, 13, 19]
    assert _weekly_after(tmp_path, range(26, 34), lambda n: 20 + n) == [13, 19, 26, 33]


def test_the_new_copy_stays_when_an_older_one_has_a_later_name(tmp_path):
    """As after the clock was ahead, or TZ changed to one further west."""
    ahead = tmp_path / "backups" / "daily" / "tealeaves-2099-01-01-023000.dump.age"
    ahead.parent.mkdir(parents=True)
    ahead.write_text("old\n")
    r = _backup_once(tmp_path, BACKUP_KEEP_DAILY="1")
    assert r.returncode == 0, r.stderr
    assert "dump\n" in [f.read_text() for f in ahead.parent.glob("tealeaves-*")] and _kept(tmp_path)[1] == 1


def test_a_failed_dump_is_recorded_though_what_it_wrote_cant_be_deleted(tmp_path):
    start = _script(tmp_path)
    for tool, does in (("age", 'echo half > "$4"; exit 1'), ("rm", "exit 1")):
        (tmp_path / "bin" / tool).write_text(f"#!/bin/sh\n{does}\n")
    (tmp_path / "bin" / "rm").chmod(0o755)
    r = subprocess.run(**start, capture_output=True)
    assert r.returncode == 1 and "the backup failed: pg_dump or age stopped with exit 1" in r.stderr


def test_an_old_copy_that_cant_be_deleted_doesnt_fail_the_backup(tmp_path):
    _old_copies(tmp_path)
    start = _script(tmp_path)
    (tmp_path / "bin" / "rm").write_text("#!/bin/sh\nexit 1\n")
    (tmp_path / "bin" / "rm").chmod(0o755)
    r = subprocess.run(**start, capture_output=True)
    assert r.returncode == 0 and "could not delete" in r.stderr and "backed up to" in r.stderr


def test_a_post_quantum_key_is_named_as_the_reason_and_the_docs_make_the_kind_that_works():
    # The image's age, Debian's own, can't encrypt to the post-quantum keys that age 1.4 makes by default (#87).
    text = (APP / "postgres" / "backup.sh").read_text()
    assert "grep -q '^age1pq1' \"$RECIPIENT\"" in text
    assert "the public key is a post-quantum one; make a new key with age-keygen -pq=false" in text
    docs = (APP.parent / "docs" / "guides" / "backups.md").read_text()
    assert "age-keygen -pq=false -o tealeaves-backup-key.txt" in docs
    assert "age-keygen -o" not in docs
    # The image takes whatever age its Debian has, so a version here goes stale (#586)
    assert not re.search(r"Debian 1\d|\b1\.[12]\.\d", docs)
    assert "docker compose exec -T backup cat /backups/daily/" in (APP.parent / "docs" / "guides" / "restoring.md").read_text()


def test_make_secrets_prepares_the_key_file_and_the_folder():
    sh = (APP / "tools" / "make_secrets.sh").read_text()
    assert "[ -e secrets/backup_age_recipient ] || : > secrets/backup_age_recipient" in sh
    assert "chown 999:999 backups" in sh


def test_the_drill_runs_in_ci_and_the_backups_folder_is_never_committed():
    ci = (REPO / ".github" / "workflows" / "ci.yml").read_text()
    assert "run: bash tools/check_backup.sh" in ci
    subprocess.run(["bash", "-n", str(APP / "tools" / "check_backup.sh")], check=True)
    assert "**/backups/" in (REPO / ".gitignore").read_text()
    assert "bash tools/check_backup.sh" in (REPO / "docs" / "developer" / "development.md").read_text()


def _granted_roles() -> set[str]:
    """Every role a migration grants to or revokes from, other than PUBLIC: the roles a restore needs first."""
    roles = set()
    for f in sorted((APP / "tealeaves" / "migrations").glob("*.sql")):
        for statement in re.sub(r"--[^\n]*", "", f.read_text()).split(";"):
            m = re.search(r"\b(?:GRANT\b.*\bTO|REVOKE\b.*\bFROM)\s+([\w, ]+?)\s*$", statement.strip(), re.S | re.I)
            if m:
                roles |= {r.strip().lower() for r in m.group(1).split(",")}
    return roles - {"public"}


def test_a_new_server_gets_every_role_the_database_grants_to():
    # A one-database dump carries the grants but not the roles, so a restore on a new server stopped at the first
    # GRANT ... TO grafana_ro (#276). roles.sql makes them, on the image's first start and by hand before a restore.
    roles = _granted_roles()
    assert roles == {"grafana_ro"}
    sql = (APP / "postgres" / "roles.sql").read_text()
    for role in roles:
        assert f"IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{role}')" in sql   # safe to run again
        assert f"CREATE ROLE {role} LOGIN;" in sql
    assert "PASSWORD" not in re.sub(r"--[^\n]*", "", sql).upper()   # the app sets it from secrets/grafana_db_password
    dockerfile = (APP / "postgres" / "Dockerfile").read_text()
    assert "COPY roles.sql /docker-entrypoint-initdb.d/00-tealeaves-roles.sql" in dockerfile
    assert "COPY roles.sql /usr/local/share/tealeaves/roles.sql" in dockerfile
    docs = (REPO / "docs" / "guides" / "restoring.md").read_text()
    assert "-f /usr/local/share/tealeaves/roles.sql" in docs
    assert "start the postgres service once, so the database and the `grafana_ro` role exist" not in docs


def test_the_drill_restores_on_a_second_empty_server():
    sh = (APP / "tools" / "check_backup.sh").read_text()
    section = sh.split("== Restore on a new, empty server")[1].split("== Only the newest")[0]
    assert '"$RUN-new"' in section and "PORT2" in sh
    assert "-f /usr/local/share/tealeaves/roles.sql" in section
    assert "pg_restore -U tealeaves -d tealeaves --single-transaction" in section
    assert 'user="grafana_ro"' in section and "SELECT count(body) FROM public.messages" in section
    assert '"/sign-in"' in section and "import-file" in section
    assert 'docker rm -fv "$RUN-db" "$RUN-new"' in sh   # no volumes left behind


def test_sizes_read_as_people_say_them():
    from tealeaves.api.pages.status import _size
    assert [_size(n) for n in (0, 2048, 5 * 1024 ** 2, 1288490189, 12 * 1024 ** 3)] == \
        ["1 KB", "2 KB", "5.0 MB", "1.2 GB", "12 GB"]


def _row(conn, status, ago, bytes_=None, error=None, finished=True, file=None):
    started = datetime.now(timezone.utc) - ago
    conn.execute("INSERT INTO backups (status, started_at, finished_at, bytes, error, file) VALUES (%s, %s, %s, %s, %s, %s)",
                 (status, started, started + timedelta(minutes=4) if finished else None, bytes_, error, file))


def _status(conn):
    from fastapi.testclient import TestClient
    from tealeaves.api.app import app
    from tealeaves.importers.common import ParsedChat, ParsedMessage
    from test_chat_delete import _import
    if not conn.execute("SELECT 1 FROM messages LIMIT 1").fetchone():  # Status says nothing about backups when empty
        _import(conn, "api", [ParsedChat(platform_chat_id="1", kind="direct", title="Ana", member_count=2,
                                         member_count_source="api", counterpart_platform_id="u1", counterpart_name="Ana",
                                         messages=[ParsedMessage(platform_message_id="1",
                                                                 sent_at=datetime.now(timezone.utc),
                                                                 sender_platform_id="u1", sender_name="Ana",
                                                                 body="hello")])])
    conn.commit()
    return TestClient(app).get("/status").text


@needs_db
def test_before_any_backup_status_says_how_they_start(conn):
    page = _status(conn)
    assert "No backup has run yet." in page and 'data-key="backup"' in page


@needs_db
def test_a_recent_backup_is_one_quiet_line(conn):
    _row(conn, "failed", timedelta(days=3), error="no age public key; set BACKUP_AGE_RECIPIENT in .env, or the file secrets/backup_age_recipient")
    _row(conn, "done", timedelta(hours=1), 1288490189)
    page = _status(conn)
    assert re.search(r"Last database backup: (today|yesterday) at \d\d:\d\d, 1\.2 GB, encrypted\.", page)
    assert "failed" not in page.split("Last database backup")[0][-400:]


@needs_db
def test_a_failed_last_try_is_a_warning_with_the_last_good_one(conn):
    _row(conn, "done", timedelta(days=1, hours=1), 5 * 1024 ** 2)
    _row(conn, "failed", timedelta(hours=1), error="pg_dump or age stopped with exit 1")
    page = _status(conn)
    assert "The last backup failed: pg_dump or age stopped with exit 1." in page
    assert re.search(r"The newest good backup is from (yesterday|\d+ \w+) at \d\d:\d\d, 5\.0 MB\.", page)
    assert 'data-key="backup" role="alert"' in page and "Last database backup:" not in page


@needs_db
def test_a_night_without_only_its_weekly_copy_has_a_good_backup(conn):
    """#470: its daily copy can be restored, so every page counts it, and Status and Settings say what is missing."""
    from fastapi.testclient import TestClient
    from tealeaves import leftovers
    from tealeaves.api.app import app
    from tealeaves import config as cfg
    why = "the daily copy is good, but the weekly copy couldn't be put in /backups/weekly"
    _row(conn, "failed", timedelta(hours=1), 5 * 1024 ** 2, why, file="tealeaves-2026-12-27-023000.dump.age")
    page = unescape(_status(conn))
    assert "The last backup has no weekly copy." in page and f"The backup service says: {why}." in page
    assert re.search(r"The daily copy is from (today|yesterday) at \d\d:\d\d, 5\.0 MB\.", page)
    assert "The last backup failed" not in page and "There is no good backup yet." not in page
    recovery = unescape(TestClient(app).get("/status/recovery").text)
    assert "The newest good backup is from" in recovery and "No backup is made until there is a key pair" not in recovery
    assert "backups" in {x.key for x in leftovers.can_stay(conn, cfg.Config.load(conn))}
    # a later one that failed altogether, and one this old, are the greater trouble
    conn.execute("UPDATE backups SET started_at = started_at - interval '4 days', finished_at = finished_at - interval '4 days'")
    assert "The newest backup is 4 days old." in _status(conn)
    _row(conn, "failed", timedelta(minutes=30), error="pg_dump or age stopped with exit 1")
    assert "The last backup failed: pg_dump or age stopped with exit 1." in _status(conn)


@needs_db
def test_no_good_backup_at_all_and_one_stopped_halfway(conn):
    _row(conn, "running", timedelta(hours=7), finished=False)
    page = _status(conn)
    assert "The last backup failed: it stopped before it finished." in page and "There is no good backup yet." in page


@needs_db
def test_the_first_backup_running_and_an_old_one_that_is_stale(conn):
    _row(conn, "running", timedelta(minutes=2), finished=False)
    assert "The first database backup is running now." in _status(conn)
    conn.execute("DELETE FROM backups")
    _row(conn, "done", timedelta(days=3, hours=2), 2048)
    _row(conn, "running", timedelta(minutes=1), finished=False)   # tonight's, still going: the old one still counts
    page = _status(conn)
    assert "The newest backup is 3 days old." in page and "2 KB" in page


@needs_db
@pytest.mark.parametrize("earlier", [True, False], ids=["one before it", "the first"])
def test_a_restored_database_says_nothing_of_the_backup_it_was_copied_in(conn, earlier):
    """#587: a backup holds its own row as still running, so a restored database said that its first backup runs now, and
    six hours later that it failed. A copy made by hand after a backup that was cut off holds the same, so it can't count
    as a good one either."""
    from tealeaves import config as cfg, db
    db.migrate()
    here = cfg.get_state(conn, db.DATABASE)
    assert here and not db.note_restore(conn)
    if earlier:
        _row(conn, "done", timedelta(days=1), 5 * 1024 ** 2)
    _row(conn, "running", timedelta(hours=7), finished=False)
    conn.commit()
    db.migrate()   # a start on the same database: the backup did stop halfway
    assert "it stopped before it finished" in _status(conn)
    cfg.set_state(conn, db.DATABASE, "1/2")   # as in a copy, which is another database
    conn.commit()
    db.migrate()
    conn.commit()
    page = _status(conn)
    assert "backup is running now" not in page and "it stopped before it finished" not in page
    assert (re.search(r"Last database backup: (yesterday|\d+ \w+) at \d\d:\d\d, 5\.0 MB, encrypted\.", page) if earlier else "No backup has run yet." in page)
    assert conn.execute("SELECT status FROM backups").fetchall() == [("done",)] * earlier
    assert cfg.get_state(conn, db.DATABASE) == here


@needs_db
def test_a_restore_leaves_what_ended_before_it(conn):
    from tealeaves import config as cfg, db
    _row(conn, "running", timedelta(days=9), finished=False)   # cut off, long before
    _row(conn, "failed", timedelta(days=1), error="no key")
    cfg.set_state(conn, db.DATABASE, "1/2")
    assert db.note_restore(conn)
    assert conn.execute("SELECT status FROM backups ORDER BY id").fetchall() == [("running",), ("failed",)]


@needs_db
def test_a_database_from_before_it_was_noted_is_only_noted(conn):
    from tealeaves import config as cfg, db
    _row(conn, "running", timedelta(minutes=2), finished=False)
    assert not db.note_restore(conn) and cfg.get_state(conn, db.DATABASE)
    assert conn.execute("SELECT status FROM backups").fetchone() == ("running",)


def test_day_and_time():
    from tealeaves.api.pages.status import _day_and_time
    tz = ZoneInfo("Asia/Singapore")
    now = datetime(2026, 12, 22, 9, 0, tzinfo=tz)
    assert _day_and_time(now.replace(hour=2, minute=30), now) == "today at 02:30"
    assert _day_and_time(now - timedelta(days=1), now) == "yesterday at 09:00"
    assert _day_and_time(now - timedelta(days=4), now) == "18 Dec at 09:00"


@needs_db
def test_starting_the_app_points_the_dashboards_role_at_its_views_after_a_restore(conn):
    # The role's search_path belongs to the server, so a restored database comes without it (#276).
    from psycopg import sql
    from tealeaves import db
    name = conn.execute("SELECT current_database()").fetchone()[0]
    conn.execute(sql.SQL("ALTER ROLE grafana_ro IN DATABASE {} RESET search_path").format(sql.Identifier(name)))
    assert db.grafana_search_path(conn) is True
    assert db.grafana_search_path(conn) is False   # written only when missing
    [config] = conn.execute(
        """SELECT s.setconfig FROM pg_db_role_setting s JOIN pg_roles r ON r.oid = s.setrole
           JOIN pg_database d ON d.oid = s.setdatabase WHERE r.rolname = 'grafana_ro' AND d.datname = %s""",
        (name,)).fetchone()
    assert "search_path=grafana" in config


def test_a_time_the_clocks_skip_still_has_its_night():
    """date refuses 02:30 on the night the clocks go forward, which used to stop the service until the next day."""
    script = (APP / "postgres" / "backup.sh").read_text()
    moment = script[script.index("moment() {"):script.index("run() {")]

    def at(day, time):
        out = subprocess.run(["bash", "-euc", f'AT={time}\n{moment}\ndate -d "@$(moment {day})" "+%F %H:%M"'],
                             capture_output=True, text=True, check=True, env={**os.environ, "TZ": "Europe/Berlin"})
        return out.stdout.strip()
    assert at("2026-03-28", "02:30") == "2026-03-28 02:30"
    assert at("2026-03-29", "02:30") == "2026-03-29 01:30"   # an hour off, and not skipped
    assert at("2026-10-25", "09:08") == "2026-10-25 09:08"
