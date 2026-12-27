#!/usr/bin/env bash
# Checks how the tealeaves Postgres image starts (app/postgres), for CI: a new install with the container flags of a
# hardened deploy, a restart that keeps its data, and Postgres 16 data, which must stop the image without a new
# database being made (#368). Needs docker and the app installed (pip install ".[test]"). Run from the app folder.
# PG_IMAGE skips the build.
set -euo pipefail
cd "$(dirname "$0")/.."

RUN=tlpgimage$$
PORT=${PORT:-55433}
PW=check-only
export DATABASE_URL="postgresql://tealeaves:$PW@127.0.0.1:$PORT/tealeaves"
cleanup() {
  docker rm -fv "$RUN" >/dev/null 2>&1 || true
  docker volume rm "$RUN-new" "$RUN-old" "$RUN-empty" "$RUN-key" >/dev/null 2>&1 || true
}
trap cleanup EXIT

if [ -z "${PG_IMAGE:-}" ]; then PG_IMAGE=tealeaves-postgres:check; docker build -q -t "$PG_IMAGE" postgres >/dev/null; fi

# As the compose files run it (#16): every capability dropped but the four a Postgres container needs, and the password in
# a file that only root and group 10001 may read (#501).
HARDENED=(--cap-drop ALL --cap-add CHOWN --cap-add SETUID --cap-add SETGID --cap-add DAC_OVERRIDE
          --security-opt no-new-privileges:true --group-add 10001)
start() {  # the volumes, as docker run flags
  docker rm -fv "$RUN" >/dev/null 2>&1 || true
  docker run -d --name "$RUN" "${HARDENED[@]}" -p "127.0.0.1:$PORT:5432" -e POSTGRES_DB=tealeaves \
    -e POSTGRES_USER=tealeaves -e POSTGRES_PASSWORD_FILE=/run/secrets/tealeaves/postgres_password \
    -v "$RUN-key:/run/secrets/tealeaves:ro" "$@" "$PG_IMAGE" >/dev/null
}
wait_ready() {
  for _ in $(seq 1 120); do
    if docker exec "$RUN" pg_isready -h 127.0.0.1 -U tealeaves -d tealeaves -q 2>/dev/null; then return 0; fi
    sleep 0.5
  done
  docker logs "$RUN" 2>&1; echo "the image didn't start"; exit 1
}
query() { docker exec "$RUN" psql -U tealeaves -d tealeaves -XAtc "$1"; }
in_volume() {  # $1: volume, $2: a shell command, run in it
  docker run --rm -v "$1:/v" -w /v --entrypoint sh "$PG_IMAGE" -c "$2"
}

in_volume "$RUN-key" "echo $PW > postgres_password; chown -R 0:10001 . ; chmod 750 . ; chmod 640 postgres_password"

echo "== A new install"
start -v "$RUN-new:/var/lib/postgresql"
wait_ready
python3 -m tealeaves migrate 2>/dev/null
[ "$(query "SELECT count(*) FROM messages")" = 0 ] || { echo "a new install isn't empty"; exit 1; }
[ "$(query "SELECT current_setting('wal_compression') || ' ' || current_setting('checkpoint_timeout') || ' ' ||
            current_setting('shared_buffers')")" = "zstd 15min 256MB" ] || { echo "the image's write settings aren't on"; exit 1; }
query "INSERT INTO persons (display_name) VALUES ('Kept')" >/dev/null

echo "== A restart"
FIRST=$(docker logs "$RUN" 2>&1 | wc -l)
docker restart "$RUN" >/dev/null
wait_ready
[ "$(query "SELECT count(*) FROM persons WHERE display_name = 'Kept'")" = 1 ] || { echo "a restart lost data"; exit 1; }
# The restart's own lines (the first start does log a chmod it isn't allowed). They are read whole, then searched:
# with pipefail, `docker logs | grep -q` fails whenever grep stops first.
LOG=$(docker logs "$RUN" 2>&1 | tail -n +"$((FIRST + 1))")
! grep -q "Operation not permitted" <<<"$LOG" || { printf '%s\n' "$LOG"; echo "a chmod failed on a restart"; exit 1; }

echo "== Postgres 16 data stops it"
in_volume "$RUN-old" "echo 16 > PG_VERSION; chown -R 999:999 . ; chmod 700 ."
stops() {  # the volumes, as docker run flags
  start "$@"
  STATUS=$(timeout 60 docker wait "$RUN") || { docker logs "$RUN" 2>&1; echo "the image started: $*"; exit 1; }
  LOG=$(docker logs "$RUN" 2>&1)
  [ "$STATUS" = 1 ] && grep -q "Run tealeaves 0.11.0 first" <<<"$LOG" \
    || { printf '%s\n' "$LOG"; echo "no clear stop (exit $STATUS): $*"; exit 1; }
}
stops -v "$RUN-empty:/var/lib/postgresql" -v "$RUN-old:/var/lib/postgresql-16"        # as 0.11.0 mounted it
[ -z "$(in_volume "$RUN-empty" "find . -type f")" ] || { echo "a new database was made beside the old data"; exit 1; }
stops -v "$RUN-old:/var/lib/postgresql"            # the old volume in the new one's place
stops -v "$RUN-old:/var/lib/postgresql/data"       # where Postgres 16 kept it
[ "$(in_volume "$RUN-old" "find . -type f")" = ./PG_VERSION ] || { echo "the old data was changed"; exit 1; }

echo "== An old volume still mounted after the upgrade is left alone"
start -v "$RUN-new:/var/lib/postgresql" -v "$RUN-old:/var/lib/postgresql-16"
wait_ready
[ "$(query "SELECT count(*) FROM persons WHERE display_name = 'Kept'")" = 1 ] || { echo "the data is gone"; exit 1; }

echo "Postgres image check passed: a new install starts empty with the hardened container flags, a restart keeps its"
echo "data and logs no failed chmod, and Postgres 16 data stops the image with what to do and no new database."
