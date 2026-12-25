#!/usr/bin/env bash
# Copies the tealeaves database from a Postgres 16 data folder into a new Postgres 19 one (docs/upgrading-postgres.md).
#
#   docker compose stop                  # every tealeaves service, postgres included
#   bash tools/upgrade_postgres.sh       # from the app folder
#   docker compose up -d                 # starts on Postgres 19 with the new data folder
#
# The old data folder is not changed (Postgres 16 is started on it only to read it): rolling back is pointing the
# postgres service at it again.
# Before anything is copied, a full backup is written to ./backups (roles and the database, pg_dump custom format).
# After the copy, every table's row count, the vector extension and every index are checked against the old server;
# any difference stops the script and leaves the old data as it was.
#
# Settings (environment variables), with their defaults:
#   OLD_DATA     the Postgres 16 data: a volume name or an absolute host path    <project>_pgdata
#   NEW_DATA     where Postgres 19 keeps its data: a volume name or a host path  <project>_pgdata19
#   OLD_IMAGE    pgvector/pgvector:0.8.7-pg16
#   NEW_IMAGE    the postgres service's image in docker-compose.yml when it is on this machine (so the data
#                is set up with the same C library that serves it, #196), else pgvector/pgvector:0.8.7-pg19
#   SECRETS      the folder with postgres_password                               ./secrets
#   BACKUPS      where the backup goes                                            ./backups
#   PROJECT      the compose project name, for the default volume names          this folder's name
# A host path for OLD_DATA is the folder that holds PG_VERSION. A host path for NEW_DATA is mounted at
# /var/lib/postgresql, as the Postgres 18 and later images expect; Postgres 19 keeps its files in 19/docker inside it.
set -euo pipefail
cd "$(dirname "$0")/.."

PROJECT=${PROJECT:-$(basename "$PWD" | tr '[:upper:]' '[:lower:]' | tr -cd 'a-z0-9_-')}
OLD_DATA=${OLD_DATA:-${PROJECT}_pgdata}
NEW_DATA=${NEW_DATA:-${PROJECT}_pgdata19}
OLD_IMAGE=${OLD_IMAGE:-pgvector/pgvector:0.8.7-pg16}
if [ -z "${NEW_IMAGE:-}" ]; then
  NEW_IMAGE=$(docker compose config --images postgres 2>/dev/null | head -1 || true)
  if [ -z "$NEW_IMAGE" ] || ! docker image inspect "$NEW_IMAGE" >/dev/null 2>&1; then
    NEW_IMAGE=pgvector/pgvector:0.8.7-pg19
  fi
fi
SECRETS=${SECRETS:-$PWD/secrets}
BACKUPS=${BACKUPS:-$PWD/backups}
DB=tealeaves
USER_=tealeaves
OLD=tealeaves-pg-upgrade-old
NEW=tealeaves-pg-upgrade-new
STAMP=$(date -u +%Y%m%dT%H%M%SZ)

say() { printf '\n== %s\n' "$*"; }
die() { printf '\nStopped: %s\n' "$*" >&2; exit 1; }
cleanup() { docker rm -f "$OLD" "$NEW" >/dev/null 2>&1 || true; }
trap cleanup EXIT

is_path() { [[ "$1" == /* ]]; }
exists() { if is_path "$1"; then [ -e "$1" ]; else docker volume inspect "$1" >/dev/null 2>&1; fi; }
in_use() {  # a running container that mounts this data
  if is_path "$1"; then
    docker ps -q | xargs -r docker inspect --format '{{.Name}} {{range .Mounts}}{{.Source}} {{end}}' | grep -F " $1 " || true
  else
    docker ps --filter "volume=$1" --format '{{.Names}}'
  fi
}
wait_ready() {
  for _ in $(seq 1 120); do
    # Over TCP: while a new data folder is set up, the image runs a socket-only server and then shuts it down,
    # so a socket check can answer before the real server has started.
    docker exec "$1" pg_isready -h 127.0.0.1 -U "$USER_" -d "$DB" -q 2>/dev/null && return 0
    sleep 1
  done
  docker logs --tail 30 "$1" >&2
  die "$1 did not start"
}
q() { docker exec "$1" psql -U "$USER_" -d "$DB" -XAtq -v ON_ERROR_STOP=1 -c "$2"; }

# --- checks before anything runs -----------------------------------------------------------------------------
command -v docker >/dev/null || die "docker is not installed"
[ -s "$SECRETS/postgres_password" ] || die "$SECRETS/postgres_password is missing (set SECRETS)"
exists "$OLD_DATA" || die "no Postgres 16 data at $OLD_DATA (set OLD_DATA to the volume name or folder)"
if is_path "$OLD_DATA"; then
  [ "$(cat "$OLD_DATA/PG_VERSION" 2>/dev/null)" = 16 ] || die "$OLD_DATA/PG_VERSION is not 16"
fi
[ -z "$(in_use "$OLD_DATA")" ] || die "a running container uses $OLD_DATA: run 'docker compose stop' first ($(in_use "$OLD_DATA" | tr '\n' ' '))"
if exists "$NEW_DATA"; then
  if is_path "$NEW_DATA"; then
    [ -z "$(ls -A "$NEW_DATA" 2>/dev/null)" ] || die "$NEW_DATA is not empty: remove it or choose another NEW_DATA"
  else
    die "the volume $NEW_DATA already exists: remove it (docker volume rm $NEW_DATA) or choose another NEW_DATA"
  fi
fi
mkdir -p "$BACKUPS"
cleanup

# --- the old server, read only for us ------------------------------------------------------------------------
say "Starting Postgres 16 on $OLD_DATA"
docker run -d --name "$OLD" --network none -v "$OLD_DATA:/var/lib/postgresql/data" "$OLD_IMAGE" >/dev/null
wait_ready "$OLD"
OLD_VERSION=$(q "$OLD" "SHOW server_version_num")
[ "${OLD_VERSION:0:2}" = 16 ] || die "the old server reports version $OLD_VERSION, not 16"

say "Writing the backup to $BACKUPS"
ROLES="$BACKUPS/tealeaves-pg16-$STAMP-roles.sql"
DUMP="$BACKUPS/tealeaves-pg16-$STAMP.dump"
docker exec "$OLD" pg_dumpall -U "$USER_" --roles-only > "$ROLES"
docker exec "$OLD" pg_dump -U "$USER_" -d "$DB" -Fc > "$DUMP"
docker exec -i "$OLD" pg_restore -l < "$DUMP" > /dev/null || die "the backup can't be read back"
echo "roles: $ROLES"
echo "database: $DUMP ($(du -h "$DUMP" | cut -f1))"

COUNT_SQL="SELECT string_agg(format('%s %s', t, (xpath('/row/n/text()',
             query_to_xml(format('SELECT count(*) AS n FROM public.%I', t), false, true, '')))[1]::text), E'\n' ORDER BY t)
           FROM (SELECT tablename AS t FROM pg_tables WHERE schemaname = 'public') s"
INDEX_SQL="SELECT string_agg(format('%s %s %s', i.relname, am.amname, x.indisvalid), E'\n' ORDER BY i.relname)
           FROM pg_index x JOIN pg_class i ON i.oid = x.indexrelid JOIN pg_am am ON am.oid = i.relam
           JOIN pg_namespace n ON n.oid = i.relnamespace WHERE n.nspname = 'public'"
EXT_SQL="SELECT string_agg(extname || ' ' || extversion, E'\n' ORDER BY extname) FROM pg_extension"
q "$OLD" "$COUNT_SQL" > "$BACKUPS/tealeaves-pg16-$STAMP-counts.txt"
q "$OLD" "$INDEX_SQL" > "$BACKUPS/tealeaves-pg16-$STAMP-indexes.txt"
q "$OLD" "$EXT_SQL" > "$BACKUPS/tealeaves-pg16-$STAMP-extensions.txt"
echo "$(wc -l < "$BACKUPS/tealeaves-pg16-$STAMP-counts.txt") tables, $(awk '{s+=$2} END {print s+0}' "$BACKUPS/tealeaves-pg16-$STAMP-counts.txt") rows"
docker stop "$OLD" >/dev/null

# --- the new server ------------------------------------------------------------------------------------------
say "Starting Postgres 19 on $NEW_DATA"
docker run -d --name "$NEW" --network none -e POSTGRES_DB="$DB" -e POSTGRES_USER="$USER_" \
  -e POSTGRES_PASSWORD_FILE=/run/secrets/tealeaves/postgres_password \
  -v "$NEW_DATA:/var/lib/postgresql" -v "$SECRETS/postgres_password:/run/secrets/tealeaves/postgres_password:ro" "$NEW_IMAGE" >/dev/null
wait_ready "$NEW"
NEW_VERSION=$(q "$NEW" "SHOW server_version_num")
[ "${NEW_VERSION:0:2}" = 19 ] || die "the new server reports version $NEW_VERSION, not 19"

say "Restoring roles and the database"
# The roles the new server already has are left out: tealeaves (POSTGRES_USER), and from the tealeaves image
# grafana_ro too (postgres/roles.sql, #276). Every other role is created as it was; all get their settings and password.
HAVE=$(q "$NEW" "SELECT string_agg(rolname, '|') FROM pg_roles")
grep -v -E "^CREATE ROLE ($HAVE);$" "$ROLES" | docker exec -i "$NEW" psql -U "$USER_" -d postgres -Xq -v ON_ERROR_STOP=1 >/dev/null
docker exec -i "$NEW" pg_restore -U "$USER_" -d "$DB" --exit-on-error < "$DUMP"
q "$NEW" "ANALYZE" >/dev/null

say "Checking the copy"
q "$NEW" "$COUNT_SQL" > "$BACKUPS/tealeaves-pg19-$STAMP-counts.txt"
q "$NEW" "$INDEX_SQL" > "$BACKUPS/tealeaves-pg19-$STAMP-indexes.txt"
q "$NEW" "$EXT_SQL" > "$BACKUPS/tealeaves-pg19-$STAMP-extensions.txt"
diff -u "$BACKUPS/tealeaves-pg16-$STAMP-counts.txt" "$BACKUPS/tealeaves-pg19-$STAMP-counts.txt" \
  || die "row counts differ (above). The old data at $OLD_DATA is untouched; remove $NEW_DATA and try again."
diff -u "$BACKUPS/tealeaves-pg16-$STAMP-indexes.txt" "$BACKUPS/tealeaves-pg19-$STAMP-indexes.txt" \
  || die "indexes differ (above). The old data at $OLD_DATA is untouched; remove $NEW_DATA and try again."
grep -q '^vector ' "$BACKUPS/tealeaves-pg19-$STAMP-extensions.txt" || die "the vector extension is missing in Postgres 19"
if ! grep -q ' f$' "$BACKUPS/tealeaves-pg19-$STAMP-indexes.txt"; then
  echo "row counts match, every index is valid, vector $(awk '$1 == "vector" {print $2}' "$BACKUPS/tealeaves-pg19-$STAMP-extensions.txt")"
else
  die "an index is not valid in Postgres 19 (see $BACKUPS/tealeaves-pg19-$STAMP-indexes.txt)"
fi
# The search the app runs on embeddings, so the hnsw index is known to answer.
q "$NEW" "SET enable_seqscan = off; SELECT count(*) FROM (SELECT id FROM embeddings
          ORDER BY vector <=> (SELECT vector FROM embeddings LIMIT 1) LIMIT 5) s" >/dev/null
docker stop "$NEW" >/dev/null

say "Done"
cat <<EOF
Postgres 19 now holds a checked copy at $NEW_DATA. The data in $OLD_DATA is as it was.

Next: point the postgres service at Postgres 19 ($NEW_IMAGE, or the tealeaves-postgres image) with $NEW_DATA
mounted at /var/lib/postgresql (the docker-compose.yml in this folder already does), then: docker compose up -d
The app's own migrations run at start, as after any upgrade.

To roll back: point the postgres service at $OLD_IMAGE with $OLD_DATA mounted at /var/lib/postgresql/data again
and start it. The backup in $BACKUPS is a second way back: pg_restore it into an empty Postgres 16.
EOF
