# Backups

The backup service in `app/docker-compose.yml` makes an encrypted copy of the database every night. The home server may also back up the whole disk, but a nightly copy of the database adds two things: it is at most a day old, and it can be restored on its own, without restoring the whole host. Postgres writes it while the app runs, and the copy is consistent, unlike a snapshot of a running database's files.

## What it does

At `BACKUP_AT` (02:30 by default, in `TZ`, which is UTC unless `.env` sets it, for example `TZ=Europe/Berlin`), `postgres/backup.sh`:

1. runs `pg_dump -Fc` with zstd compression, from the same Postgres image as the server, so the versions match;
2. encrypts the dump with [age](https://age-encryption.org) to the public key in `secrets/backup_age_recipient`, and writes it to `backups/daily/tealeaves-YYYY-MM-DD-HHMMSS.dump.age`;
3. keeps one copy every seven days in `backups/weekly`, as a hard link to that night's file, so it costs no extra disk writes;
4. deletes all but the newest 7 daily and 4 weekly copies. `BACKUP_KEEP_DAILY` (at least 1) and `BACKUP_KEEP_WEEKLY` (0 for none) in `.env` change how many; run `docker compose up -d backup` after changing them;
5. records the backup's start, end and size, or why it failed, in the `backups` table.

The Status page shows when the last backup finished and how large it was. It warns when the last try failed, or when the newest good backup is 2 days old or more. A backup still marked as running after 6 hours counts as failed.

Only the public key is on the server. A backup can be written there but not read there, so someone with the server's disk can't open the backups either.

The service runs as the image's `postgres` user (uid 999), not root, and reads only two secrets: `postgres_password` and `backup_age_recipient`. It can't read `pseudonym.key` or `session.key`. Two backups never run at once, and a backup stopped halfway leaves a `.part` file that the next one deletes.

## Setting it up

On a computer other than the server, make a key pair and keep the private half off the server, for example in your password manager:

```bash
age-keygen -pq=false -o tealeaves-backup-key.txt   # the private key: keep it safe, never on the server
age-keygen -y tealeaves-backup-key.txt             # prints the public key, age1...
```

The backup service encrypts with the age that Debian 12 packages (1.1.1), which can't use the post-quantum keys that age 1.4 and later make by default (their public keys start `age1pq1`). `-pq=false` makes the kind it can use. age 1.3 also takes the flag; age 1.2 and older don't know it and make only that kind, so leave it out there. With a post-quantum key every backup fails, and the Status page and the service's log say why.

On the server, put the public key where the service reads it, and start the service. `tools/make_secrets.sh` makes the empty key file and a `backups` folder that uid 999 can write; run it again on an install made before 0.8.0 (it keeps the files that are there):

```bash
sudo bash tools/make_secrets.sh
printf '%s\n' 'age1...' | sudo tee app/secrets/backup_age_recipient >/dev/null
sudo chgrp 10001 app/secrets/backup_age_recipient && sudo chmod 640 app/secrets/backup_age_recipient
docker compose up -d backup
docker compose exec backup tealeaves-backup.sh once   # a first backup now, rather than tonight
```

`BACKUP_DIR` puts the backups somewhere other than `app/backups`, such as a disk that the host's own backups cover. Make that folder writable by uid 999: `sudo chown 999:999 /path/to/backups`.

The backups hold the database only. Back up `secrets/pseudonym.key` and `secrets/session.key` once, separately: without them the pseudonym table and the Telegram login can't be read. Keep them apart from the backup key.

## Restoring

To restore into a new database next to the live one, for a drill or to look something up:

```bash
age -d -i tealeaves-backup-key.txt tealeaves-2026-12-22-023000.dump.age > tealeaves.dump   # on the computer with the key
docker compose exec -T postgres createdb -U tealeaves tealeaves_restore
docker compose exec -T postgres pg_restore -U tealeaves -d tealeaves_restore --exit-on-error < tealeaves.dump
```

Delete `tealeaves.dump` when you're done: it isn't encrypted.

To replace the live database, stop the app first (`docker compose stop api worker importer mcp backup`), restore into a database called `tealeaves_restore` as above, then swap the names and start the app:

```bash
docker compose exec -T postgres psql -U tealeaves -d postgres \
  -c "ALTER DATABASE tealeaves RENAME TO tealeaves_old" -c "ALTER DATABASE tealeaves_restore RENAME TO tealeaves"
docker compose up -d
```

Keep `tealeaves_old` until the app has run well on the restored data, then drop it.

On a new server, start the postgres service once, so the database and the `grafana_ro` role exist, and then restore as above.

## The drill

`app/tools/check_backup.sh` runs a whole backup and restore on synthetic data, in throwaway containers. CI runs it on every pull request. It:

1. starts the Postgres image, applies the migrations, and imports a synthetic export with embeddings;
2. runs the backup service's `once` as uid 999 with only its two secrets and a key it has just made, and checks the daily and weekly files, that only uid 999 can read them, and the `done` row;
3. decrypts the file, restores it into a new database, and checks the row counts and the vector index against the original;
4. adds old copies and backs up again, and checks that only the newest 7 daily and 4 weekly are left;
5. leaves a half-written `.part` file and backs up again, and checks that it is gone;
6. runs `once` without a key, and checks that the try is recorded as failed and no file is written.

Run it from `app/` with docker and the app installed: `bash tools/check_backup.sh`.
