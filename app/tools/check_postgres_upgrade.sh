#!/usr/bin/env bash
# End-to-end check of both ways from Postgres 16 to 19 on synthetic data, for CI and for trying it before a real
# upgrade. Fills a Postgres 16 volume (migrations, a synthetic export, embeddings for the hnsw index), then:
#   1. runs tools/upgrade_postgres.sh and starts Postgres 19 on the copy, with the stock image and with the tealeaves
#      one, which the script uses when it is on the machine;
#   2. starts the tealeaves Postgres image (postgres/Dockerfile) with the old volume mounted, as an install still on
#      0.6.0 or older does for one start (docs/upgrading-postgres.md), so it upgrades by itself; then restarts it
#      (nothing to do the second time) and starts it once more with no old data, as a new install would. Each of
#      these runs with every capability dropped but CHOWN, SETUID, SETGID and DAC_OVERRIDE, and no-new-privileges.
# Each time it checks that the app connects with its password, finds nothing left to migrate and sees the same
# data; at the end, Postgres 16 still opens the old volume with the same data. Needs docker and the app installed
# (pip install ".[test]"). Run from the app folder. PG_IMAGE skips the build and uses that image instead.
set -euo pipefail
cd "$(dirname "$0")/.."

RUN=tlcheck$$
WORK=$(mktemp -d)
OLD_VOL=${RUN}_pgdata
NEW_VOL=${RUN}_pgdata19
OWN_VOL=${RUN}_pgdata19own
AUTO_VOL=${RUN}_pgdata19auto
FRESH_VOL=${RUN}_pgdata19fresh
EMPTY_VOL=${RUN}_pgdataempty
PORT=${PORT:-55432}
cleanup() {
  docker rm -f "$RUN-old" "$RUN-new" "$RUN-auto" "$RUN-fresh" >/dev/null 2>&1 || true
  docker volume rm -f "$OLD_VOL" "$NEW_VOL" "$OWN_VOL" "$AUTO_VOL" "$FRESH_VOL" "$EMPTY_VOL" >/dev/null 2>&1 || true
  rm -rf "$WORK"
}
trap cleanup EXIT

mkdir -p "$WORK/secrets" "$WORK/backups"
python3 -c "import secrets; print(secrets.token_urlsafe(24), end='')" > "$WORK/secrets/postgres_password"
chmod 644 "$WORK/secrets/postgres_password"
PW=$(cat "$WORK/secrets/postgres_password")
export DATABASE_URL="postgresql://tealeaves:$PW@127.0.0.1:$PORT/tealeaves"

wait_ready() {  # TCP: see upgrade_postgres.sh
  for _ in $(seq 1 180); do docker exec "$1" pg_isready -h 127.0.0.1 -U tealeaves -d tealeaves -q 2>/dev/null && return; sleep 1; done
  docker logs "$1" | tail -40; exit 1
}
checks() {  # $1: the container
  python3 -m tealeaves migrate
  AFTER=$(counts); echo "$AFTER"
  [ "$BEFORE" = "$AFTER" ] || { echo "data differs after the upgrade"; exit 1; }
  [ "$(docker exec "$1" psql -U tealeaves -d tealeaves -XAtc "SELECT count(*) FROM pg_roles WHERE rolname = 'grafana_ro'")" = 1 ] \
    || { echo "the grafana_ro role is missing"; exit 1; }
  [ "$(docker exec "$1" psql -U tealeaves -d tealeaves -XAtc "SHOW server_version_num" | cut -c1-2)" = 19 ]
  # The hnsw index answers a nearest-neighbour search.
  [ -n "$(docker exec "$1" psql -U tealeaves -d tealeaves -XAtc "SET enable_seqscan = off;
    SELECT id FROM embeddings ORDER BY vector <=> (SELECT vector FROM embeddings LIMIT 1) LIMIT 1")" ] \
    || { echo "the vector index gave no answer"; exit 1; }
  # No database recorded with a collation version other than the one the server's C library has (#196).
  [ "$(docker exec "$1" psql -U tealeaves -d tealeaves -XAtc "SELECT count(*) FROM pg_database WHERE datcollversion
    IS NOT NULL AND datcollversion IS DISTINCT FROM pg_database_collation_actual_version(oid)")" = 0 ] \
    || { echo "a database records an old collation version"; exit 1; }
}
write_settings() {  # $1: a container of the tealeaves image (#105)
  [ "$(docker exec "$1" psql -U tealeaves -d tealeaves -XAtc "SHOW wal_compression; SHOW checkpoint_timeout; SHOW shared_buffers" \
       | tr '\n' ' ')" = "zstd 15min 256MB " ] || { echo "the image's write settings aren't on"; exit 1; }
}
counts() { python3 - <<'EOF'
from tealeaves import db
with db.connect() as c:
    print({t: c.execute(f"SELECT count(*) FROM {t}").fetchone()[0]
           for t in ("persons", "chats", "messages", "embeddings", "schema_migrations")})
EOF
}

echo "== Postgres 16 with synthetic data"
docker volume create "$OLD_VOL" >/dev/null
docker run -d --name "$RUN-old" -p "127.0.0.1:$PORT:5432" -e POSTGRES_DB=tealeaves -e POSTGRES_USER=tealeaves \
  -e POSTGRES_PASSWORD="$PW" -v "$OLD_VOL:/var/lib/postgresql/data" pgvector/pgvector:0.8.7-pg16 >/dev/null
wait_ready "$RUN-old"
python3 -m tealeaves migrate
python3 -m tealeaves synth --out "$WORK/synthetic.json" >/dev/null
python3 -m tealeaves import-file "$WORK/synthetic.json" >/dev/null
python3 - <<'EOF'
import random
from tealeaves import db
with db.connect() as c:
    ids = [r[0] for r in c.execute("SELECT id FROM messages ORDER BY id LIMIT 200")]
    for i in ids:
        vec = "[" + ",".join(f"{random.random():.4f}" for _ in range(1024)) + "]"
        c.execute("INSERT INTO embeddings (scope, ref_id, model, vector) VALUES ('message', %s, 'check', %s)", (i, vec))
    c.commit()
EOF
BEFORE=$(counts); echo "$BEFORE"
docker stop "$RUN-old" >/dev/null && docker rm "$RUN-old" >/dev/null

if [ -z "${PG_IMAGE:-}" ]; then PG_IMAGE=tealeaves-postgres:check; docker build -q -t "$PG_IMAGE" postgres >/dev/null; fi

script_upgrade() {  # $1: the Postgres 19 image, $2: its volume
  echo "== Upgrade with the script, to $1"
  OLD_DATA="$OLD_VOL" NEW_DATA="$2" NEW_IMAGE="$1" SECRETS="$WORK/secrets" BACKUPS="$WORK/backups" bash tools/upgrade_postgres.sh

  echo "== Postgres 19 on the copy"
  docker run -d --name "$RUN-new" -p "127.0.0.1:$PORT:5432" -e POSTGRES_DB=tealeaves -e POSTGRES_USER=tealeaves \
    -e POSTGRES_PASSWORD_FILE=/run/secrets/tealeaves/postgres_password -v "$2:/var/lib/postgresql" \
    -v "$WORK/secrets:/run/secrets/tealeaves:ro" "$1" >/dev/null
  wait_ready "$RUN-new"
  checks "$RUN-new"
  docker rm -f "$RUN-new" >/dev/null
}
script_upgrade pgvector/pgvector:0.8.7-pg19 "$NEW_VOL"
script_upgrade "$PG_IMAGE" "$OWN_VOL"
echo "Script upgrade passed."

echo "== The tealeaves Postgres image upgrades by itself"
# As a hardened deploy runs it (#16): every capability dropped but the four a Postgres container needs, so the upgrade
# must work without CAP_FOWNER.
HARDENED=(--cap-drop ALL --cap-add CHOWN --cap-add SETUID --cap-add SETGID --cap-add DAC_OVERRIDE
          --security-opt no-new-privileges:true)
auto_run() {  # $1: container name, $2: data volume, $3: volume mounted as the Postgres 16 data
  docker run -d --name "$1" "${HARDENED[@]}" -p "127.0.0.1:$PORT:5432" -e POSTGRES_DB=tealeaves -e POSTGRES_USER=tealeaves \
    -e POSTGRES_PASSWORD_FILE=/run/secrets/tealeaves/postgres_password -v "$2:/var/lib/postgresql" \
    -v "$3:/var/lib/postgresql-16" -v "$WORK/secrets:/run/secrets/tealeaves:ro" "$PG_IMAGE" >/dev/null
}
auto_run "$RUN-auto" "$AUTO_VOL" "$OLD_VOL"
wait_ready "$RUN-auto"
# Read the whole log before searching it: with pipefail, `docker logs | grep -q` fails whenever grep stops reading
# early while docker logs is still writing (SIGPIPE), which made this check fail at random.
AUTO_LOG=$(docker logs "$RUN-auto" 2>&1)
grep -q "Upgrade done" <<<"$AUTO_LOG" || { printf '%s\n' "$AUTO_LOG"; echo "no upgrade in the log"; exit 1; }
docker logs "$RUN-auto" 2>&1 | grep "tealeaves postgres:"
docker exec "$RUN-auto" test -s /var/lib/postgresql/19/docker/upgraded_from_postgres_16
checks "$RUN-auto"

echo "== A restart has nothing to upgrade"
docker restart "$RUN-auto" >/dev/null
wait_ready "$RUN-auto"
[ "$(docker logs "$RUN-auto" 2>&1 | grep -c "Upgrade done")" = 1 ] || { echo "upgraded twice"; exit 1; }
AUTO_LOG=$(docker logs "$RUN-auto" 2>&1)
! grep -q "Operation not permitted" <<<"$AUTO_LOG" || { echo "a chmod failed on start"; exit 1; }
checks "$RUN-auto"
write_settings "$RUN-auto"
docker rm -f "$RUN-auto" >/dev/null

echo "== A new install: nothing in the Postgres 16 volume"
docker volume create "$EMPTY_VOL" >/dev/null
auto_run "$RUN-fresh" "$FRESH_VOL" "$EMPTY_VOL"
wait_ready "$RUN-fresh"
python3 -m tealeaves migrate
[ "$(docker exec "$RUN-fresh" psql -U tealeaves -d tealeaves -XAtc "SELECT count(*) FROM messages")" = 0 ]
FRESH_LOG=$(docker logs "$RUN-fresh" 2>&1)
! grep -q "upgrading" <<<"$FRESH_LOG" || { echo "a new install tried to upgrade"; exit 1; }
docker rm -f "$RUN-fresh" >/dev/null
echo "== Postgres 16 still opens the old data"
docker run -d --name "$RUN-old" -p "127.0.0.1:$PORT:5432" -e POSTGRES_PASSWORD="$PW" \
  -v "$OLD_VOL:/var/lib/postgresql/data" pgvector/pgvector:0.8.7-pg16 >/dev/null
wait_ready "$RUN-old"
[ "$(counts)" = "$BEFORE" ] || { echo "the Postgres 16 data changed"; exit 1; }
echo "Upgrade check passed: the script and the image (with hardened container flags) each give the same data on"
echo "Postgres 19, the app connects, migrations are up to date, a restart upgrades nothing, a new install starts"
echo "empty, and Postgres 16 still opens the old data unchanged."
