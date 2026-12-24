#!/usr/bin/env bash
# Starts Postgres 19 for tealeaves. If the data folder is empty and Postgres 16 data is mounted at OLD_DATA (the
# compose file mounts the pgdata volume there), the old data is upgraded first with pg_upgrade, copying files, so
# the old data stays as it was and rolling back is pointing Postgres 16 at it again. Then the image's own entry
# point starts the server as usual. docs/upgrading-postgres.md.
#
# Nothing here runs when the data folder already holds a database, or when no Postgres 16 data is mounted (a new
# install): the server starts exactly as pgvector/pgvector:0.8.7-pg19 would.
set -Eeuo pipefail

OLD_DATA=${TEALEAVES_PG16_DATA:-/var/lib/postgresql-16}
NEW_DATA=${PGDATA:-/var/lib/postgresql/19/docker}
OLD_BIN=/usr/lib/postgresql/16/bin
NEW_BIN=/usr/lib/postgresql/19/bin
DB_USER=${POSTGRES_USER:-postgres}

say() { echo "tealeaves postgres: $*" >&2; }

# pg_upgrade keeps each database's recorded collation version, which is the old image's system library (glibc). When
# this image's is newer, text may sort differently, so an index built under the old one can be wrong and Postgres
# warns on every connection (#196). Rebuild the indexes of each such database, then record the new version.
refresh_collations() {
  local stale db
  stale=$(gosu postgres "$NEW_BIN/psql" -U "$DB_USER" -d postgres -XAtc "SELECT datname FROM pg_database
          WHERE datcollversion IS NOT NULL  -- template0 records none
            AND datcollversion IS DISTINCT FROM pg_database_collation_actual_version(oid) ORDER BY datname")
  [ -n "$stale" ] || return 0
  say "The system library's collation version changed; rebuilding indexes in: $(echo $stale)."
  for db in $stale; do
    if [ "$(gosu postgres "$NEW_BIN/psql" -U "$DB_USER" -d postgres -XAtc "SELECT datallowconn FROM pg_database WHERE datname = '$db'")" = t ]; then
      gosu postgres "$NEW_BIN/reindexdb" -U "$DB_USER" -d "$db" --quiet
    fi
    gosu postgres "$NEW_BIN/psql" -U "$DB_USER" -d postgres -Xq -v ON_ERROR_STOP=1 \
      -c "ALTER DATABASE \"$db\" REFRESH COLLATION VERSION" >/dev/null
  done
}

upgrade() {
  say "Postgres 16 data found at $OLD_DATA and no Postgres 19 data yet: upgrading it once, copying the files."
  if [ -e "$OLD_DATA/postmaster.pid" ]; then
    say "Stopped: $OLD_DATA has a postmaster.pid, so a Postgres 16 server is still running on it or did not stop cleanly."
    say "Stop every container that uses that data (docker compose stop), then start this one again."
    exit 1
  fi
  local password
  if [ -n "${POSTGRES_PASSWORD_FILE:-}" ]; then password=$(cat "$POSTGRES_PASSWORD_FILE")
  else password=${POSTGRES_PASSWORD:-}; fi
  [ -n "$password" ] || { say "Stopped: no POSTGRES_PASSWORD_FILE or POSTGRES_PASSWORD to set on the new server."; exit 1; }

  # chmod before chown, as the stock entry point does: once a file is the postgres user's, root may change its mode
  # only with CAP_FOWNER, which a hardened container drops (#16).
  mkdir -p "$NEW_DATA"
  chmod 700 "$NEW_DATA"
  chown postgres:postgres "$NEW_DATA"
  # From here on, a failure empties the new folder again, so the next start tries again from the start instead
  # of serving an empty database. Only pg_upgrade opens the old folder, to read it.
  trap 'status=$?; say "Upgrade failed (exit $status). The Postgres 16 data is unchanged; the new folder was emptied. pg_upgrade logs, if any, are above."; find "$NEW_DATA" -mindepth 1 -delete; exit $status' ERR

  local work pwfile
  work=$(mktemp -d)
  chown postgres:postgres "$work"
  pwfile="$work/pw"
  printf '%s' "$password" > "$pwfile"
  chmod 600 "$pwfile"
  chown postgres:postgres "$pwfile"

  # The same settings as the image's own first start (UTF8, en_US.utf8), and data checksums only if the old server
  # has them: Postgres 18 and later turn them on by default, and pg_upgrade needs both servers to agree.
  local checksums=--no-data-checksums controldata
  # Read it whole first: with pipefail, a grep -q that stops reading early can make the pipe fail (SIGPIPE).
  controldata=$(gosu postgres "$OLD_BIN/pg_controldata" "$OLD_DATA")
  if grep -Eq '^Data page checksum version:[[:space:]]+[1-9]' <<<"$controldata"; then
    checksums=--data-checksums
  fi
  gosu postgres "$NEW_BIN/initdb" -D "$NEW_DATA" --username="$DB_USER" --pwfile="$pwfile" "$checksums" \
    ${POSTGRES_INITDB_ARGS:-} >/dev/null 2>&1
  rm -f "$pwfile"
  # Who may connect from other containers, as the old server allowed (the image wrote it on its first start).
  cp "$OLD_DATA/pg_hba.conf" "$NEW_DATA/pg_hba.conf"
  chown postgres:postgres "$NEW_DATA/pg_hba.conf"

  cd "$work"   # pg_upgrade writes its working files in the folder it runs in
  say "Checking that the two servers can be upgraded."
  gosu postgres "$NEW_BIN/pg_upgrade" -U "$DB_USER" -b "$OLD_BIN" -B "$NEW_BIN" -d "$OLD_DATA" -D "$NEW_DATA" \
    --copy --check -o "-c jit=off"
  say "Upgrading."
  gosu postgres "$NEW_BIN/pg_upgrade" -U "$DB_USER" -b "$OLD_BIN" -B "$NEW_BIN" -d "$OLD_DATA" -D "$NEW_DATA" \
    --copy -o "-c jit=off"
  cd /

  say "Gathering statistics on the new server."
  gosu postgres "$NEW_BIN/pg_ctl" -D "$NEW_DATA" -o "-c listen_addresses=''" -w start >/dev/null
  gosu postgres "$NEW_BIN/vacuumdb" -U "$DB_USER" --all --analyze-only --quiet
  refresh_collations
  gosu postgres "$NEW_BIN/pg_ctl" -D "$NEW_DATA" -m fast -w stop >/dev/null

  date -u +%Y-%m-%dT%H:%M:%SZ > "$NEW_DATA/upgraded_from_postgres_16"
  chown postgres:postgres "$NEW_DATA/upgraded_from_postgres_16"
  trap - ERR
  rm -rf "$work"
  say "Upgrade done. The Postgres 16 data at $OLD_DATA is kept, unchanged, for rolling back."
}

if [ "$(id -u)" = 0 ] && [ ! -s "$NEW_DATA/PG_VERSION" ] && [ -s "$OLD_DATA/PG_VERSION" ]; then
  version=$(cat "$OLD_DATA/PG_VERSION")
  if [ "$version" = 16 ]; then
    upgrade
  else
    say "The data at $OLD_DATA is Postgres $version, not 16, so it is left alone and a new database is set up."
  fi
fi

# On a database that is set up already, start as postgres straight away. The stock entry point would first chmod
# the data and socket folders as root, which fails without CAP_FOWNER (#16) and logs two errors on every start,
# though both are already the postgres user's with the right modes (#105).
if [ "$(id -u)" = 0 ] && [ -s "$NEW_DATA/PG_VERSION" ] && [ "$(stat -c %U "$NEW_DATA")" = postgres ] \
   && [ "$(stat -c %U /run/postgresql)" = postgres ]; then
  exec gosu postgres docker-entrypoint.sh "$@"
fi
exec docker-entrypoint.sh "$@"
