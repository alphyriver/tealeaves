#!/usr/bin/env bash
# Starts Postgres 19 for tealeaves, through the image's own entry point. Postgres 16 data, from tealeaves 0.6.0 or
# older, stops it first: 0.11.0 was the last version that could move that data to Postgres 19 (#368), and a start
# with a new, empty database would look as if the data was lost. docs/install/postgres.md.
set -Eeuo pipefail

DATA=${PGDATA:-/var/lib/postgresql/19/docker}

say() { echo "tealeaves postgres: $*" >&2; }

# Where the old data can be mounted: the folder 0.11.0 upgraded it from, and the two a data volume is mounted at.
# Once there is Postgres 19 data, an old volume that is still mounted is left alone.
if [ ! -s "$DATA/PG_VERSION" ]; then
  for old in "${TEALEAVES_PG16_DATA:-/var/lib/postgresql-16}" /var/lib/postgresql /var/lib/postgresql/data; do
    if [ -s "$old/PG_VERSION" ] && [ "$(cat "$old/PG_VERSION")" = 16 ]; then
      say "Stopped: the data in $old is from Postgres 16, which this version of tealeaves can't read."
      say "Nothing was changed. Run tealeaves 0.11.0 first, the last version that upgrades this data, then this one."
      say "The steps: https://github.com/alphyriver/tealeaves/blob/v0.11.0/docs/upgrading-postgres.md"
      exit 1
    fi
  done
fi

# On a database that is set up already, start as postgres straight away. The stock entry point would first chmod
# the data and socket folders as root, which fails without CAP_FOWNER (#16) and logs two errors on every start,
# though both are already the postgres user's with the right modes (#105).
if [ "$(id -u)" = 0 ] && [ -s "$DATA/PG_VERSION" ] && [ "$(stat -c %U "$DATA")" = postgres ] \
   && [ "$(stat -c %U /run/postgresql)" = postgres ]; then
  exec gosu postgres docker-entrypoint.sh "$@"
fi
exec docker-entrypoint.sh "$@"
