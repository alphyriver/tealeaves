#!/usr/bin/env bash
# The backup and restore drill (#4, docs/developer/development.md) on synthetic data, for CI and for trying before relying on
# the backups. Starts the tealeaves Postgres image with a synthetic export and embeddings, runs the backup service's
# `once` with a key made here, decrypts the backup, restores it into a new database on the same server and checks
# the row counts and the vector index, and that the index of words and the recent searches aren't in it; restores it again on a second, empty server, as on a new machine (#276), and
# checks the dashboards' access, signing in, the counts and an import there, and that the index of words is made again; checks that old copies are pruned and that
# a backup by hand works after a nightly one; then checks that a night whose file can't be put in place, whose folder
# can't be written, without a key, or with a post-quantum key, is recorded as failed and leaves the copies as they were. Needs docker and the app installed (pip install ".[test]"). Run from the app
# folder. PG_IMAGE skips the build.
set -euo pipefail
cd "$(dirname "$0")/.."

RUN=tlbackup$$
WORK=$(mktemp -d)
PORT=${PORT:-55433}
PORT2=${PORT2:-$((PORT + 1))}   # the second, empty server
cleanup() {
  docker rm -fv "$RUN-db" "$RUN-new" "$RUN-nightly" >/dev/null 2>&1 || true
  docker network rm "$RUN" >/dev/null 2>&1 || true
  docker run --rm -v "$WORK:/work" --entrypoint rm "$PG_IMAGE" -rf /work/backups /work/key.txt >/dev/null 2>&1 || true
  rm -rf "$WORK"
}
trap cleanup EXIT

if [ -z "${PG_IMAGE:-}" ]; then PG_IMAGE=tealeaves-postgres:check; docker build -q -t "$PG_IMAGE" postgres >/dev/null; fi
mkdir -p "$WORK/secrets" "$WORK/backups"
python3 -c "import secrets; print(secrets.token_urlsafe(24), end='')" > "$WORK/secrets/postgres_password"
for s in grafana_db_password admin_password; do   # for the new server's checks
  python3 -c "import secrets; print(secrets.token_urlsafe(24), end='')" > "$WORK/secrets/$s"
done
for s in pseudonym.key other.key; do   # the ids of someone forgotten are under the first (#596)
  python3 -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode(), end='')" > "$WORK/secrets/$s"
done
chmod 644 "$WORK/secrets/"*
PW=$(cat "$WORK/secrets/postgres_password")
export DATABASE_URL="postgresql://tealeaves:$PW@127.0.0.1:$PORT/tealeaves"

docker network create "$RUN" >/dev/null
docker run -d --name "$RUN-db" --network "$RUN" --network-alias postgres -p "127.0.0.1:$PORT:5432" \
  -e POSTGRES_DB=tealeaves -e POSTGRES_USER=tealeaves -e POSTGRES_PASSWORD_FILE=/run/secrets/tealeaves/postgres_password \
  -v "$WORK/secrets:/run/secrets/tealeaves:ro" "$PG_IMAGE" >/dev/null
for _ in $(seq 1 120); do docker exec "$RUN-db" pg_isready -h 127.0.0.1 -U tealeaves -d tealeaves -q 2>/dev/null && break; sleep 1; done
psql_db() { docker exec "$RUN-db" psql -U tealeaves -d "$1" -XAtc "$2"; }
# The service writes as the image's postgres user (uid 999) with umask 077, so look at the backups from a container.
in_backups() { docker run --rm -v "$WORK/backups:/backups" --entrypoint sh "$PG_IMAGE" -c "$1"; }
in_backups "chown 999:999 /backups"   # as tools/make_secrets.sh leaves the folder

echo "== Synthetic data"
python3 -m tealeaves migrate
python3 -m tealeaves synth --out "$WORK/synthetic.json" >/dev/null
python3 -m tealeaves import-file "$WORK/synthetic.json" >/dev/null
SECRETS_DIR=$WORK/secrets python3 - <<'PY'
import random
from tealeaves import db
from tealeaves.privacy import forget
with db.connect() as c:
    forget.forget(c, c.execute("SELECT counterpart_person_id FROM chats WHERE kind = 'direct' AND counterpart_person_id IS NOT NULL ORDER BY id DESC LIMIT 1").fetchone()[0])
    c.commit()
    for (i,) in c.execute("SELECT id FROM messages ORDER BY id LIMIT 200").fetchall():
        vec = "[" + ",".join(f"{random.random():.4f}" for _ in range(1024)) + "]"
        c.execute("INSERT INTO embeddings (scope, ref_id, model, vector) VALUES ('message', %s, 'check', %s)", (i, vec))
    c.commit()
PY
# The index of the words in messages (#295): made here, left out of the backup, and made again after a restore.
index_words() {  # $1: the database's address
  DATABASE_URL=$1 python3 -c 'from tealeaves import db, search_index
with db.connect() as c: search_index.build(c)'
}
words() {  # $1: a command that runs SQL, $2: database
  "$1" "$2" "SELECT (SELECT count(*) FROM passages), (SELECT count(*) FROM passage_sessions), (SELECT count(*) FROM search_words),
                    (SELECT coalesce(sum(passages), 0) FROM search_words), (SELECT count(*) FROM search_words_due)"
}
python3 - <<'PY'
from tealeaves import db
from tealeaves.analysis.sessions import build_sessions
with db.connect() as c:
    for (i,) in c.execute("SELECT id FROM chats ORDER BY id").fetchall():
        build_sessions(c, i, 3)
    c.commit()
PY
index_words "$DATABASE_URL"
# What a search model made of one of its passages (#295): left out too, and checked on its own, as no model runs here.
psql_db tealeaves "WITH m AS (INSERT INTO embedding_models (name) VALUES ('check') RETURNING id)
  INSERT INTO passage_vectors (passage_id, embedding_model_id, bits, vector, closeness) SELECT (SELECT min(id) FROM passages), id, repeat('1', 1024)::bit(1024),
    array_fill(1, ARRAY[1024])::halfvec(1024), 0 FROM m" >/dev/null
[ "$(psql_db tealeaves "SELECT count(*) FROM passage_vectors")" = 1 ] || { echo "no vector of a passage was stored"; exit 1; }
psql_db tealeaves "WITH a AS (INSERT INTO accounts (provider, subject, username, access, keep_searches) VALUES ('oidc', 'check', 'check', 'user', false) RETURNING id)
  INSERT INTO recent_searches (account_id, typed) SELECT id, 'kayak' FROM a" >/dev/null
psql_db tealeaves "INSERT INTO search_asks (typed) VALUES ('kayak')" >/dev/null   # a search that waits for the search model
# What a connected app may search (#295): left out too. Only the tables are checked, as reading the messages needs a model.
psql_db tealeaves "WITH t AS (INSERT INTO app_texts (session_id, chat_id, messages, texts, whole) SELECT session_id, 1, '{1}', '{kayak}', true FROM passage_sessions LIMIT 1 RETURNING session_id),
  p AS (INSERT INTO app_passages (session_id, chat_id, first, last, words) SELECT session_id, 1, 1, 1, 'kayak' FROM t)
  INSERT INTO app_names (form, how, stand_in) VALUES ('a', 'a', 'Person_001')" >/dev/null
for_apps() {  # $1: a command that runs SQL, $2: database
  "$1" "$2" "SELECT (SELECT count(*) FROM app_texts) + (SELECT count(*) FROM app_passages) + (SELECT count(*) FROM app_words) + (SELECT count(*) FROM app_words_due) + (SELECT count(*) FROM app_names)"
}
[ "$(for_apps psql_db tealeaves)" = 4 ] || { echo "nothing was stored for connected apps to search"; exit 1; }
no_searches() {  # $1: a command that runs SQL, $2: database. What was searched for isn't in the backup, and the account's choice is (#295)
  [ "$("$1" "$2" "SELECT (SELECT count(*) FROM recent_searches) + (SELECT count(*) FROM search_asks), (SELECT keep_searches FROM accounts WHERE subject = 'check')")" = "0|f" ] \
    || { echo "the backup holds recent searches, or not the choice to keep none"; exit 1; }
  [ "$(for_apps "$1" "$2")" = 0 ] || { echo "the backup holds the messages that connected apps may search"; exit 1; }
}
WORDS=$(words psql_db tealeaves); echo "$WORDS"
[ "${WORDS%%|*}" -gt 0 ] || { echo "the index of words wasn't made"; exit 1; }
counts() {  # $1: database
  psql_db "$1" "SELECT (SELECT count(*) FROM persons), (SELECT count(*) FROM chats), (SELECT count(*) FROM messages),
                       (SELECT count(*) FROM embeddings), (SELECT count(*) FROM schema_migrations)"
}
BEFORE=$(counts tealeaves); echo "$BEFORE"

backup() {  # runs the backup service's `once`, as the compose file does
  docker run --rm --network "$RUN" --user 999:999 --group-add 10001 -e PGHOST=postgres -e TZ=UTC \
    -e POSTGRES_PASSWORD_FILE=/run/secrets/tealeaves/postgres_password \
    -v "$WORK/secrets/postgres_password:/run/secrets/tealeaves/postgres_password:ro" \
    -v "$WORK/secrets/backup_age_recipient:/run/secrets/tealeaves/backup_age_recipient:ro" \
    -v "$WORK/backups:/backups" --entrypoint tealeaves-backup.sh "$PG_IMAGE" once
}

echo "== A backup with a key"
docker run --rm -v "$WORK:/work" --entrypoint age-keygen "$PG_IMAGE" -o /work/key.txt 2>/dev/null
docker run --rm -v "$WORK:/work" --entrypoint age-keygen "$PG_IMAGE" -y /work/key.txt > "$WORK/secrets/backup_age_recipient"
backup
FILE=$(psql_db tealeaves "SELECT file FROM backups WHERE status = 'done' ORDER BY id DESC LIMIT 1")
[ -n "$FILE" ] || { echo "no backup recorded as done"; exit 1; }
in_backups "[ -s /backups/daily/$FILE ] && [ -s /backups/weekly/$FILE ]" || { echo "the daily or weekly file is missing"; exit 1; }
[ "$(psql_db tealeaves "SELECT bytes FROM backups WHERE file = '$FILE'")" = "$(in_backups "stat -c %s /backups/daily/$FILE")" ]
[ "$(in_backups "stat -c '%a %u' /backups/daily /backups/daily/$FILE" | tr '\n' ' ')" = "700 999 600 999 " ] \
  || { echo "the backups can be read by others, or aren't the postgres user's"; exit 1; }
HEAD=$(in_backups "head -c 2000 /backups/daily/$FILE" | tr -d '\0')
! grep -aq "PGDMP" <<<"$HEAD" || { echo "the backup isn't encrypted"; exit 1; }

echo "== Restore into a new database"
docker exec "$RUN-db" createdb -U tealeaves tealeaves_restore
docker run --rm -v "$WORK:/work" --entrypoint age "$PG_IMAGE" -d -i /work/key.txt "/work/backups/daily/$FILE" \
  | docker exec -i "$RUN-db" pg_restore -U tealeaves -d tealeaves_restore --exit-on-error
AFTER=$(counts tealeaves_restore); echo "$AFTER"
[ "$BEFORE" = "$AFTER" ] || { echo "the restored data differs"; exit 1; }
[ "$(words psql_db tealeaves_restore)" = "0|0|0|0|0" ] || { echo "the backup holds the index of words"; exit 1; }
no_searches psql_db tealeaves_restore
[ "$(psql_db tealeaves_restore "SELECT count(*) FROM passage_vectors")" = 0 ] || { echo "the backup holds the index by meaning"; exit 1; }
[ -n "$(psql_db tealeaves_restore "SET enable_seqscan = off;
  SELECT id FROM embeddings ORDER BY vector <=> (SELECT vector FROM embeddings LIMIT 1) LIMIT 1")" ] \
  || { echo "the vector index gave no answer after the restore"; exit 1; }

echo "== Restore on a new, empty server"
# A second server from the same image, as on a new machine: its first start makes the roles (postgres/roles.sql),
# which a one-database dump doesn't carry. Then the steps docs/guides/restoring.md gives for a new server.
docker run -d --name "$RUN-new" -p "127.0.0.1:$PORT2:5432" \
  -e POSTGRES_DB=tealeaves -e POSTGRES_USER=tealeaves -e POSTGRES_PASSWORD_FILE=/run/secrets/tealeaves/postgres_password \
  -v "$WORK/secrets/postgres_password:/run/secrets/tealeaves/postgres_password:ro" "$PG_IMAGE" >/dev/null
for _ in $(seq 1 120); do docker exec "$RUN-new" pg_isready -h 127.0.0.1 -U tealeaves -d tealeaves -q 2>/dev/null && break; sleep 1; done
psql_new() { docker exec "$RUN-new" psql -U tealeaves -d "$1" -XAtc "$2"; }
[ "$(psql_new postgres "SELECT count(*) FROM pg_roles WHERE rolname = 'grafana_ro'")" = 1 ] \
  || { echo "a new server started from the image has no grafana_ro role"; exit 1; }
docker exec "$RUN-new" psql -U tealeaves -d postgres -Xq -v ON_ERROR_STOP=1 -f /usr/local/share/tealeaves/roles.sql \
  || { echo "roles.sql failed when run again"; exit 1; }
docker run --rm -v "$WORK:/work" --entrypoint age "$PG_IMAGE" -d -i /work/key.txt "/work/backups/daily/$FILE" \
  | docker exec -i "$RUN-new" pg_restore -U tealeaves -d tealeaves --single-transaction \
  || { echo "the backup didn't restore on a new server"; exit 1; }
NEW=$(docker exec "$RUN-new" psql -U tealeaves -d tealeaves -XAtc "SELECT (SELECT count(*) FROM persons),
  (SELECT count(*) FROM chats), (SELECT count(*) FROM messages), (SELECT count(*) FROM embeddings),
  (SELECT count(*) FROM schema_migrations)"); echo "$NEW"
[ "$BEFORE" = "$NEW" ] || { echo "the data restored on a new server differs"; exit 1; }
NEW_URL="postgresql://tealeaves:$PW@127.0.0.1:$PORT2/tealeaves"
# The app's start: nothing to migrate, and it sets the dashboards' password and their search_path in this database.
[ "$(psql_new tealeaves "SELECT status FROM backups ORDER BY id DESC LIMIT 1")" = running ] \
  || { echo "the copy doesn't hold its own backup as still running, which the app's start is to correct"; exit 1; }
APPLIED=$(DATABASE_URL=$NEW_URL SECRETS_DIR=$WORK/secrets python3 -c 'from tealeaves import db; print(*db.migrate())')
[ -z "$APPLIED" ] || { echo "the restored database still had migrations to apply: $APPLIED"; exit 1; }
[ "$(psql_new tealeaves "SELECT count(*) FROM backups WHERE status = 'running'")" = 0 ] \
  || { echo "the restored database still says that the backup it came from is running"; exit 1; }
[ "$(words psql_new tealeaves)" = "0|0|0|0|0" ] || { echo "the backup holds the index of words"; exit 1; }
no_searches psql_new tealeaves
index_words "$NEW_URL"
[ "$(words psql_new tealeaves)" = "$WORDS" ] || { echo "the index of words made again after the restore differs"; exit 1; }
as_grafana() {  # through the published port, where Postgres asks for the password (inside the container it doesn't)
  PORT2=$PORT2 PWFILE=$WORK/secrets/grafana_db_password python3 - "$1" <<'PY'
import os
import sys

import psycopg
with psycopg.connect(host="127.0.0.1", port=os.environ["PORT2"], user="grafana_ro", dbname="tealeaves",
                     password=open(os.environ["PWFILE"]).read()) as c:
    try:
        print(c.execute(sys.argv[1]).fetchone()[0])
    except psycopg.errors.InsufficientPrivilege:
        print("refused")
PY
}
SEEN=$(as_grafana "SELECT count(*) FROM persons" || true)   # the view grafana.persons, through the search_path
[ "${SEEN:-0}" -gt 0 ] && [ "$SEEN" = "$(psql_db tealeaves "SELECT count(*) FROM grafana.persons")" ] \
  || { echo "the dashboards' role can't read the counts on the new server"; exit 1; }
[ "$(as_grafana "SELECT count(body) FROM public.messages")" = refused ] \
  || { echo "the dashboards' role can read message text on the new server"; exit 1; }
[ "$(as_grafana "SELECT count(*) FROM public.search_words")" = refused ] \
  || { echo "the dashboards' role can read the index of words on the new server"; exit 1; }
[ "$(as_grafana "SELECT count(*) FROM public.app_texts")" = refused ] \
  || { echo "the dashboards' role can read the messages for connected apps on the new server"; exit 1; }
DATABASE_URL=$NEW_URL SECRETS_DIR=$WORK/secrets MESSAGES=$(psql_new tealeaves "SELECT max(n) FROM (SELECT count(*) AS n FROM messages GROUP BY chat_id) c") python3 - <<'PY'
import os
from fastapi.testclient import TestClient
from tealeaves.api.app import app
with TestClient(app) as web:
    pw = open(os.path.join(os.environ["SECRETS_DIR"], "admin_password")).read()
    r = web.post("/sign-in", data={"username": "admin", "password": pw, "next": "/chats"}, follow_redirects=False)
    assert r.status_code == 303, f"signing in on the new server answered {r.status_code}"
    page = web.get("/chats")
    assert page.status_code == 200, f"Chats answered {page.status_code} on the new server"
    total = f"{int(os.environ['MESSAGES']):,}"
    assert total in page.text, f"Chats doesn't show the {total} restored messages of the longest chat"
PY
python3 -m tealeaves synth --later --out "$WORK/later.json" >/dev/null
mkdir "$WORK/other"; cp "$WORK/secrets/other.key" "$WORK/other/pseudonym.key"
people() { psql_new tealeaves "SELECT (SELECT count(*) FROM persons), (SELECT count(*) FROM messages), (SELECT count(*) FROM chats)"; }
WAS=$(people)
! DATABASE_URL=$NEW_URL SECRETS_DIR=$WORK/other python3 -m tealeaves import-file "$WORK/later.json" >"$WORK/refused" 2>&1 \
  && grep -q "saved with a different pseudonym.key" "$WORK/refused" && [ "$(people)" = "$WAS" ] \
  || { echo "an import ran on the new server with another pseudonym.key, which would bring back who was forgotten"; exit 1; }
DATABASE_URL=$NEW_URL SECRETS_DIR=$WORK/secrets python3 -m tealeaves import-file "$WORK/later.json" >/dev/null
[ "$(people | cut -d'|' -f1)" = "${WAS%%|*}" ] && [ "$(people | cut -d'|' -f3)" = "${WAS##*|}" ] \
  || { echo "an import on the new server brought back who was forgotten"; exit 1; }
[ "$(psql_new tealeaves "SELECT count(*) FROM messages")" -gt "$(cut -d'|' -f3 <<<"$NEW")" ] \
  || { echo "an import on the new server added no messages"; exit 1; }
docker rm -fv "$RUN-new" >/dev/null

echo "== The service says when it runs, by its own clock"
# a zone this image has, one written as its own hours, and one it hasn't, though other systems do: that one is UTC here
while read -r TZ_SET KNOWN READ_AS; do
  psql_db tealeaves "DELETE FROM settings WHERE key = 'state.backup_schedule'" >/dev/null
  docker run -d --name "$RUN-nightly" --network "$RUN" --user 999:999 --group-add 10001 -e PGHOST=postgres \
    -e TZ="$TZ_SET" -e BACKUP_AT=04:15 -e POSTGRES_PASSWORD_FILE=/run/secrets/tealeaves/postgres_password \
    -v "$WORK/secrets/postgres_password:/run/secrets/tealeaves/postgres_password:ro" \
    -v "$WORK/backups:/backups" --entrypoint tealeaves-backup.sh "$PG_IMAGE" run >/dev/null
  SAID=
  for _ in $(seq 1 30); do
    SAID=$(psql_db tealeaves "SELECT concat_ws(' ', value->>'at', value->>'tz', value->>'known',
        to_char(to_timestamp((value->>'next')::bigint) AT TIME ZONE '$READ_AS', 'HH24:MI'))
      FROM settings WHERE key = 'state.backup_schedule'")
    [ -n "$SAID" ] && break; sleep 1
  done
  docker rm -fv "$RUN-nightly" >/dev/null
  [ "$SAID" = "04:15 $TZ_SET $KNOWN 04:15" ] || { echo "the backup service didn't record when it runs at TZ=$TZ_SET: $SAID"; exit 1; }
done <<'ZONES'
Europe/Berlin true Europe/Berlin
JST-9 true Asia/Tokyo
US/Eastern false UTC
ZONES

echo "== Only the newest 7 daily and 4 weekly copies stay"
in_backups '
  for d in 01 02 03 04 05 06 07 08; do touch -d "2026-01-$d" "/backups/daily/tealeaves-2026-01-$d-0230.dump.age"; done
  for d in 01 08 15 22 29; do touch -d "2026-01-$d" "/backups/weekly/tealeaves-2026-01-$d-0230.dump.age"; done
  touch -d "2026-02-01" /backups/weekly/*'
backup
[ "$(in_backups "find /backups/daily -type f | wc -l")" = 7 ] || { echo "daily copies weren't pruned to 7"; exit 1; }
[ "$(in_backups "find /backups/weekly -type f | wc -l")" = 4 ] || { echo "weekly copies weren't pruned to 4"; exit 1; }
in_backups "[ ! -e /backups/daily/tealeaves-2026-01-02-0230.dump.age ]" || { echo "an old daily copy was kept"; exit 1; }

echo "== A run stopped halfway leaves nothing behind"
in_backups "su postgres -s /bin/sh -c 'umask 077; echo partial > /backups/daily/.tealeaves-2026-01-09-023000.dump.age.part'"
backup
in_backups "[ -z \"\$(find /backups/daily -name '*.part')\" ]" || { echo "a leftover .part file was kept"; exit 1; }

echo "== A backup by hand beside the service, after its nightly one"
# The service's own waiting: its first night comes at once, and the next as late as ever.
printf '%s\n' '#!/bin/sh' '[ -e /tmp/slept ] && exec /usr/bin/sleep "$@"' ': > /tmp/slept' > "$WORK/sleep"
chmod 755 "$WORK/sleep"
docker run -d --name "$RUN-nightly" --network "$RUN" --user 999:999 --group-add 10001 -e PGHOST=postgres -e TZ=UTC \
  -e POSTGRES_PASSWORD_FILE=/run/secrets/tealeaves/postgres_password \
  -v "$WORK/secrets/postgres_password:/run/secrets/tealeaves/postgres_password:ro" \
  -v "$WORK/secrets/backup_age_recipient:/run/secrets/tealeaves/backup_age_recipient:ro" \
  -v "$WORK/sleep:/usr/local/bin/sleep:ro" \
  -v "$WORK/backups:/backups" --entrypoint tealeaves-backup.sh "$PG_IMAGE" run >/dev/null
nightly_done() { [[ "$(docker logs "$RUN-nightly" 2>&1)" == *"backed up to"* ]]; }
for _ in $(seq 1 60); do nightly_done && break; sleep 1; done
nightly_done || { docker logs "$RUN-nightly"; echo "the service made no nightly backup"; exit 1; }
docker exec "$RUN-nightly" tealeaves-backup.sh once || { echo "a backup by hand was refused after the nightly one"; exit 1; }
docker stop -t 30 "$RUN-nightly" >/dev/null   # it stops by itself, not by force (137)
[ "$(docker inspect -f '{{.State.ExitCode}}' "$RUN-nightly")" = 0 ] || { echo "the service didn't stop when asked to"; exit 1; }
docker rm -fv "$RUN-nightly" >/dev/null

echo "== Nights whose file can't be put in place, and whose folder can't be written"
FILES=$(in_backups "find /backups -type f | wc -l")
printf '%s\n' '#!/bin/sh' 'exit 1' > "$WORK/mv"
chmod 755 "$WORK/mv"
nightly_failed() {  # $1 the reason to be recorded, then what makes the service's first night fail
  local why=$1 got=; shift
  docker run -d --name "$RUN-nightly" --network "$RUN" --user 999:999 --group-add 10001 -e PGHOST=postgres -e TZ=UTC \
    -e POSTGRES_PASSWORD_FILE=/run/secrets/tealeaves/postgres_password \
    -v "$WORK/secrets/postgres_password:/run/secrets/tealeaves/postgres_password:ro" \
    -v "$WORK/secrets/backup_age_recipient:/run/secrets/tealeaves/backup_age_recipient:ro" \
    -v "$WORK/sleep:/usr/local/bin/sleep:ro" "$@" --entrypoint tealeaves-backup.sh "$PG_IMAGE" run >/dev/null
  for _ in $(seq 1 60); do
    got=$(psql_db tealeaves "SELECT status || ': ' || error FROM backups WHERE id > $LAST AND status <> 'running'")
    [ -n "$got" ] && break; sleep 1
  done
  docker logs "$RUN-nightly" 2>&1 | tail -n 3
  docker rm -fv "$RUN-nightly" >/dev/null
  [ "$got" = "failed: $why" ] || { echo "the night was recorded as: ${got:-nothing}"; exit 1; }
}
LAST=$(psql_db tealeaves "SELECT max(id) FROM backups")
nightly_failed "the finished backup couldn't be put in /backups/daily" -v "$WORK/backups:/backups" -v "$WORK/mv:/usr/local/bin/mv:ro"
LAST=$(psql_db tealeaves "SELECT max(id) FROM backups")
nightly_failed "/backups/.lock can't be written" -v "$WORK/backups:/backups:ro"
[ "$(in_backups "find /backups -type f | wc -l")" = "$FILES" ] || { echo "a night that failed changed the copies"; exit 1; }

echo "== A night without a key"
: > "$WORK/secrets/backup_age_recipient"   # empty, as tools/make_secrets.sh leaves it
FILES=$(in_backups "find /backups -type f | wc -l")
! backup 2>/dev/null || { echo "a backup without a key reported success"; exit 1; }
[ "$(psql_db tealeaves "SELECT status FROM backups ORDER BY id DESC LIMIT 1")" = failed ]
[ "$(in_backups "find /backups -type f | wc -l")" = "$FILES" ] || { echo "a file was written without a key"; exit 1; }

echo "== A post-quantum key"
echo 'age1pq1qqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqq' > "$WORK/secrets/backup_age_recipient"
! backup 2>/dev/null || { echo "a backup to a post-quantum key reported success"; exit 1; }
[ "$(psql_db tealeaves "SELECT error FROM backups ORDER BY id DESC LIMIT 1")" \
  = "the public key is a post-quantum one; make a new key with age-keygen -pq=false" ] \
  || { echo "a post-quantum key wasn't named as the reason"; exit 1; }
[ "$(in_backups "find /backups -type f | wc -l")" = "$FILES" ] || { echo "a file was written to a post-quantum key"; exit 1; }

echo "Backup check passed: the backup is encrypted and only the postgres user's, kept daily and weekly, recorded with"
echo "its size, restores to the same data with a working vector index, restores on a new, empty server where the"
echo "dashboards read counts but no message text, signing in shows the counts and an import runs, without whoever was forgotten, old copies are"
echo "pruned to 7 daily and 4 weekly, a run stopped halfway leaves nothing behind, one by hand works after a nightly one,"
echo "and a night that can't write its file, without a key, or with a post-quantum key, is recorded as failed with no file."
