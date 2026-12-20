# Upgrading Postgres 16 to 19

From 0.6.1, tealeaves runs on Postgres 19 (`pgvector/pgvector:0.8.7-pg19`). A Postgres 19 server can't open a Postgres 16 data folder, so existing data is copied over once with `app/tools/upgrade_postgres.sh`. The old data folder is kept as it was, so rolling back is pointing the postgres service at it again.

## What the script does

1. Checks before it starts: the old data is there and is Postgres 16, no running container uses it, the new location is empty, and `secrets/postgres_password` exists.
2. Starts Postgres 16 on the old data in a container with no network, and writes a backup to `./backups`: the roles (`pg_dumpall --roles-only`) and the database (`pg_dump`, custom format). It reads the backup's table of contents back to make sure it can be restored.
3. Records every table's row count, every index (name, kind, valid) and the extensions.
4. Starts Postgres 19 on the new location with the same password, restores the roles and the database, and runs `ANALYZE`.
5. Compares row counts and indexes with the old server, checks the vector extension, and runs a nearest-neighbour search on `embeddings` so the hnsw index is known to answer. Any difference stops the script with the old data unchanged.

Both versions use pgvector 0.8.7, so vectors and the hnsw index are restored as they were. pgvector can move to 1.0 later, on its own.

## Upgrading with this repository's docker-compose.yml

From the `app` folder:

```sh
docker compose stop                 # every service, postgres included
bash tools/upgrade_postgres.sh      # copies pgdata (16) into pgdata19 (19)
docker compose up -d                # starts on Postgres 19
```

The compose file names its volumes after the project (the folder's name), for example `app_pgdata`. If yours differ, set `PROJECT`, or `OLD_DATA` and `NEW_DATA`.

## Upgrading another setup

The script works with any Docker setup. Tell it where things are:

| Variable | What it is | Default |
|---|---|---|
| `OLD_DATA` | The Postgres 16 data: a volume name, or the host folder that holds `PG_VERSION` | `<project>_pgdata` |
| `NEW_DATA` | Where Postgres 19 keeps its data: a new volume name, or an empty host folder | `<project>_pgdata19` |
| `SECRETS` | The folder with `postgres_password` | `./secrets` |
| `BACKUPS` | Where the backup and the check files go | `./backups` |

Then change the postgres container to the Postgres 19 image with the new data mounted at `/var/lib/postgresql` (not `/var/lib/postgresql/data`: from Postgres 18 the images keep their files in `19/docker` under that folder, and refuse to start if old data is mounted at the old place).

Stop the import before you upgrade: the script refuses to run while a container still uses the old data.

## Rolling back

Point the postgres container at `pgvector/pgvector:0.8.7-pg16` with the old data mounted at `/var/lib/postgresql/data`, as before, and start it. Anything written after the upgrade is not in the old data. The backup in `./backups` is a second way back: `pg_restore` it into an empty Postgres 16.

## Trying it first

`app/tools/check_postgres_upgrade.sh` runs the whole upgrade on synthetic data in throwaway volumes: it fills Postgres 16, upgrades, starts Postgres 19 on the copy, and checks that the app connects with its password, finds no migration left to run and sees the same data. CI runs it on every pull request.
