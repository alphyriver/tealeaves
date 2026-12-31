# Postgres

tealeaves keeps everything in one Postgres 19 database. The postgres service runs the tealeaves Postgres image (`app/postgres`, released as `ghcr.io/kissahq/tealeaves/app-postgres`): Postgres 19 with pgvector, the roles a restore needs, and the tools the [nightly backup](../guides/backups.md) uses. Its data is in a Docker volume mounted at `/var/lib/postgresql`, and Postgres keeps its files in `19/docker` under that folder.

## Coming from 0.6.0 or older

tealeaves 0.6.0 and older kept its data in Postgres 16, which Postgres 19 can't read. 0.11.0 is the last version that upgrades that data, so such an install takes two steps: first to 0.11.0, then to a newer version. An install that has run 0.6.1 or later was upgraded then, and needs nothing.

1. Move to 0.11.0 and upgrade the data, as [its instructions on GitHub](https://github.com/kissahq/tealeaves/blob/v0.11.0/docs/upgrading-postgres.md) describe. They also cover rolling back.
2. Open tealeaves 0.11.0 and check that your chats are there.
3. Update to the newer version as usual.

If the image finds Postgres 16 data and no Postgres 19 data, it stops and says so in its log, so it never starts an empty database in its place. It looks where the old volume can be mounted: `/var/lib/postgresql-16`, `/var/lib/postgresql` and `/var/lib/postgresql/data`.

It can't see a volume that isn't mounted. `app/docker-compose.yml` no longer mounts the old one, so an install on 0.6.0 or older that skips 0.11.0 starts with a new, empty database. The old data is still safe in `<project>_pgdata`. The 0.11.0 instructions say how to recover, under "If it started without the second file".

## Collation versions

Postgres sorts text with the C library of the system it runs on, and records that library's version in each database. When the data was set up under one version and the server now runs on another, an index on text may be in an order the server no longer uses, so a lookup can miss rows. Postgres then warns on every connection that the database "has a collation version mismatch". The app writes the same warning to its log when it migrates, and the Status page shows it.

This happens when the data moves to an image with a newer system, for example data made with the stock `pgvector/pgvector` image and then served by the tealeaves Postgres image.

To fix it, rebuild the text indexes, then record the new version. From the folder with your compose file, with only postgres running so nothing writes meanwhile:

```sh
docker compose stop                      # every service
docker compose up -d postgres             # postgres alone
docker compose exec postgres reindexdb -U tealeaves --all
for db in tealeaves postgres template1; do
  docker compose exec postgres psql -U tealeaves -d tealeaves -c "ALTER DATABASE \"$db\" REFRESH COLLATION VERSION"
done
docker compose up -d
```

`reindexdb` reads every table and writes every index again, so it takes a while on a large database. `template0` takes no connections and records no version, so it needs nothing.

## A Postgres of your own

tealeaves needs two extensions, `vector` (pgvector) and `pg_trgm`. The tealeaves image has both. On another Postgres, `pg_trgm` comes with the server, on some systems in a package called `postgresql-contrib`. The app makes the extensions when it starts. If its user may not, it stops, and its log says what to run:

```sql
CREATE EXTENSION pg_trgm;
```

Run it in the tealeaves database as its owner or a superuser, then start tealeaves again. Nothing is changed until then.

## Checking the image

`app/tools/check_postgres_image.sh` starts the image with the container flags of a hardened deploy: as a new install, on its own data, and on Postgres 16 data, which must stop it. CI runs it on every pull request, before the backup and restore drill. Run it from `app/` with docker and the app installed.
