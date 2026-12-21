# Upgrading Postgres 16 to 19

From 0.6.1, tealeaves runs on Postgres 19. A Postgres 19 server can't open a Postgres 16 data folder, so the data is upgraded once. The tealeaves Postgres image does that by itself when it finds the old data mounted.

From 0.8.0 the compose file no longer mounts the old data (#16). An install already on 0.6.1 or later has been upgraded and needs nothing. An install still on 0.6.0 or older adds `docker-compose.pg16.yml` for the one start that upgrades it, as below.

## The automatic upgrade

The postgres service runs the tealeaves Postgres image (`app/postgres`, released as `ghcr.io/alphyriver/tealeaves/app-postgres`): Postgres 19 with pgvector, plus the Postgres 16 server files. The compose file mounts the `pgdata19` volume as its data. `docker-compose.pg16.yml` adds the old `pgdata` volume at `/var/lib/postgresql-16`, read only by the upgrade.

On a start with an empty `pgdata19` and Postgres 16 data in `pgdata`, the image upgrades before the server starts:

1. Refuses if the old data has a `postmaster.pid`, which means a Postgres 16 server is still running on it or didn't stop cleanly. Nothing is written then.
2. Sets up the new data folder with the same user, password, settings and access rules as the old one.
3. Runs `pg_upgrade --check`, then `pg_upgrade` in copy mode: the old files are read, not moved or linked, so the old data stays as it was.
4. Gathers statistics (`vacuumdb --analyze-only`) and writes `upgraded_from_postgres_16` with the time into the new folder.

If any step fails, the new folder is emptied again, so the next start tries again from the beginning instead of serving an empty database; the log says what failed. The app's services wait for the database to be ready (the health check allows an hour for a large upgrade), and the app's own migrations run when they start, as after any update.

A start with data already in `pgdata19` upgrades nothing, and a new install (nothing in `pgdata`) starts with an empty database as before.

From 0.6.0 or older, the update is then:

```sh
docker compose pull      # or build, if you build the images on the server
docker compose -f docker-compose.yml -f docker-compose.pg16.yml up -d   # stops Postgres 16, starts the new image, which upgrades once
```

The next `docker compose up -d`, without the second file, starts on Postgres 19 as usual.

The upgrade works in a hardened container too: with every capability dropped but `CHOWN`, `SETUID`, `SETGID` and `DAC_OVERRIDE`, and `no-new-privileges`, it needs no `FOWNER` (#16).

`docker compose up -d` stops the old postgres container before it starts the new one, with a minute to stop cleanly (`stop_grace_period`). Pulling released images: the token that pulls `tealeaves` from GitHub's registry also needs read access to `tealeaves-postgres` (a classic token with `read:packages` has it).

### With a compose file of your own

Use the `tealeaves-postgres` image for the postgres service, with the new data mounted at `/var/lib/postgresql` (not `/var/lib/postgresql/data`: from Postgres 18 the images keep their files in `19/docker` under that folder) and, for the one start that upgrades, the old Postgres 16 data at `/var/lib/postgresql-16`. `TEALEAVES_PG16_DATA` changes where the image looks for it. Give the healthcheck `pg_isready -h 127.0.0.1` (over TCP) and a long `start_period`.

## Upgrading by hand with the script

`app/tools/upgrade_postgres.sh` does the same job outside the image, by dump and restore, and writes a backup to `./backups` first. Use it if you want that backup, or to upgrade before you deploy.

### What the script does

1. Checks before it starts: the old data is there and is Postgres 16, no running container uses it, the new location is empty, and `secrets/postgres_password` exists.
2. Starts Postgres 16 on the old data in a container with no network, and writes a backup to `./backups`: the roles (`pg_dumpall --roles-only`) and the database (`pg_dump`, custom format). It reads the backup's table of contents back to make sure it can be restored.
3. Records every table's row count, every index (name, kind, valid) and the extensions.
4. Starts Postgres 19 on the new location with the same password, restores the roles and the database, and runs `ANALYZE`.
5. Compares row counts and indexes with the old server, checks the vector extension, and runs a nearest-neighbour search on `embeddings` so the hnsw index is known to answer. Any difference stops the script with the old data unchanged.

Both versions use pgvector 0.8.7, so vectors and the hnsw index are restored as they were. pgvector can move to 1.0 later, on its own.

### With this repository's docker-compose.yml

From the `app` folder:

```sh
docker compose stop                 # every service, postgres included
bash tools/upgrade_postgres.sh      # copies pgdata (16) into pgdata19 (19)
docker compose up -d                # starts on Postgres 19; the image sees data in pgdata19 and upgrades nothing
```

The compose file names its volumes after the project (the folder's name), for example `app_pgdata`. If yours differ, set `PROJECT`, or `OLD_DATA` and `NEW_DATA`.

### Another setup

The script works with any Docker setup. Tell it where things are:

| Variable | What it is | Default |
|---|---|---|
| `OLD_DATA` | The Postgres 16 data: a volume name, or the host folder that holds `PG_VERSION` | `<project>_pgdata` |
| `NEW_DATA` | Where Postgres 19 keeps its data: a new volume name, or an empty host folder | `<project>_pgdata19` |
| `SECRETS` | The folder with `postgres_password` | `./secrets` |
| `BACKUPS` | Where the backup and the check files go | `./backups` |

Then change the postgres container to the Postgres 19 image with the new data mounted at `/var/lib/postgresql` (not `/var/lib/postgresql/data`: from Postgres 18 the images keep their files in `19/docker` under that folder, and refuse to start if old data is mounted at the old place).

Stop the import before you upgrade: the script refuses to run while a container still uses the old data.

## Deleting the Postgres 16 data

Once the server has run well on Postgres 19, the old volume is only a way back, and it can go. With this repository's compose file, from the `app` folder:

```sh
docker volume ls | grep pgdata          # the old one is <project>_pgdata, for example app_pgdata; keep <project>_pgdata19
docker volume rm app_pgdata
```

After that, rolling back to Postgres 16 is no longer possible except from a backup (`docs/backups.md`).

## Rolling back

While the old volume is still there, point the postgres container at `pgvector/pgvector:0.8.7-pg16` with the old data mounted at `/var/lib/postgresql/data`, as before, and start it. Anything written after the upgrade is not in the old data. The backup in `./backups` is a second way back: `pg_restore` it into an empty Postgres 16.

## Trying it first

`app/tools/check_postgres_upgrade.sh` runs both upgrades on synthetic data in throwaway volumes: it fills Postgres 16, upgrades it with the script and with the image, and each time checks that the app connects with its password, finds no migration left to run, sees the same data and gets answers from the vector index. The image runs with the hardened flags above. It also checks that a restart upgrades nothing, that a new install starts empty, and that Postgres 16 still opens the old data with the same rows. CI runs it on every pull request.
