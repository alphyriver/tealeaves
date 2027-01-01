# Backups

The backup service makes an encrypted copy of the database every night. It runs in every [install](../install/install.md), from its first start. You may already back up the whole machine, but a nightly copy of the database adds two things: it is at most a day old, and it can be restored on its own, without restoring the whole host. Postgres writes it while the app runs, and the copy is consistent, unlike a snapshot of a running database's files.

## What it does

At `BACKUP_AT` (02:30 by default, in `TZ`, which is UTC unless `.env` sets it, for example `TZ=America/New_York`), it:

1. runs `pg_dump -Fc` with zstd compression, from the same Postgres image as the server, so the versions match. It leaves out the index of the words in your messages, which is made again after a restore. A dump you make with `pg_dump` yourself has it, unless you leave it out too;
2. encrypts the dump with [age](https://age-encryption.org) to your public key, `BACKUP_AGE_RECIPIENT` in `.env`, and writes it to `backups/daily/tealeaves-YYYY-MM-DD-HHMMSS.dump.age`;
3. keeps one copy every seven days in `backups/weekly`, as a hard link to that night's file, so it costs no extra disk writes (a copy, where the disk has no hard links);
4. deletes all but the newest 7 daily and 4 weekly copies. `BACKUP_KEEP_DAILY` (at least 1) and `BACKUP_KEEP_WEEKLY` (0 for none) in `.env` change how many; run `docker compose up -d backup` after changing them;
5. records the backup's start, end and size, or why it failed, in the `backups` table.

**Settings > Schedules** shows when the next one runs and in which time zone, and says so when that isn't the one the rest of tealeaves uses.

The Status page shows when the last database backup finished and how large it was. It warns when the last try failed, or when the newest good backup is 2 days old or more. A backup still marked as running after 6 hours counts as failed. A restored database doesn't list the backup it came from, because that one was still being made when it was copied. When only the weekly copy went wrong, the daily one still counts as a good backup, and the page says which copy is missing.

The backup holds the database and nothing else. If you lose the server, you also need the backup file itself, the private key that opens it, `pseudonym.key`, `session.key`, your `.env` (and `config/config.yaml` and your own LiteLLM file on an older install), the keys from other services, in `.env` or in `secrets/`, and, where you use them, the pictures in S3 and the name model. **See what else a recovery needs** on Status opens a checklist of what your install needs, with what the backup has and what it doesn't. The app can't see what you keep elsewhere, so the list can't say whether you have a copy. You can record there when you last [tried a restore](#restoring); after six months the page says how long ago that was.

Only the public key is on the server. A backup can be written there but not read there, so someone with the server's disk can't open the backups either.

The service runs as the image's `postgres` user (uid 999), not root, and reads only two secrets: `postgres_password` and `backup_age_recipient`. It can't read `pseudonym.key` or `session.key`. Two backups never run at once, and a backup stopped halfway leaves a `.part` file that the next one deletes.

Paths on this page, such as `backups/`, are in the folder with your compose file, and every command on this page runs from there. That is the install folder, or `app/` for an older install that uses [`app/docker-compose.yml`](../install/older-installs.md). Where the two differ, this page says so.

## Setting it up

On a computer other than the server, make a key pair and keep the private half off the server, for example in your password manager:

```bash
age-keygen -pq=false -o tealeaves-backup-key.txt   # the private key: keep it safe, never on the server
age-keygen -y tealeaves-backup-key.txt             # prints the public key, age1...
```

The backup service encrypts with the age that comes with its Debian image, which can't use the post-quantum keys that age 1.4 and later make by default (their public keys start `age1pq1`). `-pq=false` makes the kind it can use. age 1.3 also takes the flag; age 1.2 and older don't know it and make only that kind, so leave it out there. With a post-quantum key every backup fails, and the Status page and the service's log say why.

On the server, set the public key as `BACKUP_AGE_RECIPIENT` in `.env`. Then take a first backup now rather than tonight:

```bash
docker compose up -d
docker compose exec backup tealeaves-backup.sh once
```

With `app/docker-compose.yml`, the key is a file. From `app/`, `tools/make_secrets.sh` makes the empty key file and a `backups` folder that uid 999 can write. Run it again on an install made before 0.8.0; it keeps the files that are there:

```bash
sudo bash tools/make_secrets.sh
printf '%s\n' 'age1...' | sudo tee secrets/backup_age_recipient >/dev/null
sudo chgrp 10001 secrets/backup_age_recipient && sudo chmod 640 secrets/backup_age_recipient
docker compose up -d backup
docker compose restart backup
docker compose exec backup tealeaves-backup.sh once
```

`BACKUP_DIR` in `.env` puts the backups somewhere other than `backups/`, such as a disk that the host's own backups cover. With `docker-compose.yml`, the `keys` service makes that folder writable for the backup service if it can; with `app/docker-compose.yml`, run `sudo chown 999:999 /path/to/backups`.

Three keys are kept apart from the backups, each in its own place: see [Keeping the keys](#keeping-the-keys).

## Restoring

The backups on the server aren't your own account's: the folder belongs to root and the files to the service's user. So opening the folder, or copying a file out of it, says "Permission denied". Let the `backup` container do it, from the folder with your compose file:

```bash
docker compose exec backup ls -l /backups/daily /backups/weekly
docker compose exec -T backup cat /backups/daily/tealeaves-2026-12-22-023000.dump.age > tealeaves-2026-12-22-023000.dump.age
```

The copy is yours, so you can take it to another computer. If the container doesn't run, use `sudo`, such as `sudo cp backups/daily/tealeaves-2026-12-22-023000.dump.age . && sudo chown "$USER" tealeaves-2026-12-22-023000.dump.age`.

Then decrypt the backup on the computer that has the private key. Copy `tealeaves.dump` to the server's install folder.

To restore into a new database next to the live one, for a drill or to look something up:

```bash
age -d -i tealeaves-backup-key.txt tealeaves-2026-12-22-023000.dump.age > tealeaves.dump   # on the computer with the key
docker compose exec -T postgres createdb -U tealeaves tealeaves_restore
docker compose exec -T postgres pg_restore -U tealeaves -d tealeaves_restore --exit-on-error < tealeaves.dump
```

Delete `tealeaves.dump` when you're done: it isn't encrypted.

To replace the live database, stop the app first (`docker compose stop api worker importer mcp backup`), and Grafana if it runs, because a database can't be renamed while something is connected to it. Then restore into a database called `tealeaves_restore` as above, swap the names, and start only the web app:

```bash
docker compose exec -T postgres psql -U tealeaves -d postgres \
  -c "ALTER DATABASE tealeaves RENAME TO tealeaves_old" -c "ALTER DATABASE tealeaves_restore RENAME TO tealeaves"
docker compose up -d api
```

Sign in and go through [after a restore](#after-a-restore) before you start the rest with `docker compose up -d`.

If a rename says the database is being accessed by other users, stop what is connected and run both renames again before starting the app.

When the app starts, it points the dashboards' role at its views in the restored database again, for queries typed in Grafana's Explore. That setting belongs to the server, not the database, so a backup doesn't carry it. Keep `tealeaves_old` until the app has run well on the restored data, then drop it: `docker compose exec postgres dropdb -U tealeaves tealeaves_old`.

### On a new server

A backup holds one database: its tables, except what is in the index of words, and what each role may read in them. It doesn't hold the roles, which belong to the whole Postgres server, so a restore stops at the first grant to the dashboards' role, `grafana_ro`, unless that role exists first. The tealeaves Postgres image makes it on its first start with an empty data folder. The step below makes it on any other server, and does nothing where it exists.

1. If the old server still runs, stop tealeaves there: Telegram can sign out a login that is used from two places.
2. Set up the install as [installing](../install/install.md) describes, up to but not including the first start. Bring over your `.env`, and `config/config.yaml` if you have one: a backup holds neither. If this computer also runs your real install, set another `COMPOSE_PROJECT_NAME` in `.env` now: with `docker-compose.yml`, every folder otherwise shares the same containers and volumes.
3. Before the first start, set your copies of `pseudonym.key` and `session.key` as `PSEUDONYM_KEY` and `SESSION_KEY` in `.env` (see [Keeping the keys](#keeping-the-keys)). Also set `GRAFANA_DB_PASSWORD` if your Grafana should keep the password it has, and `MCP_TOKEN` if apps still use the server token. The other keys can be new: the backup doesn't hold the database passwords. With `app/docker-compose.yml`, copy them into `app/secrets/` as files instead and run `sudo bash tools/make_secrets.sh`; it keeps them.
4. Start only the database, make the roles, and restore into the empty `tealeaves` database:

    ```bash
    docker compose up -d --wait postgres
    docker compose exec -T postgres psql -U tealeaves -d postgres -v ON_ERROR_STOP=1 -f /usr/local/share/tealeaves/roles.sql
    docker compose exec -T postgres pg_restore -U tealeaves -d tealeaves --single-transaction < tealeaves.dump
    ```

    If the restore stops, it leaves the database empty, so it can be run again. Images before 0.12.0 don't have `roles.sql`. With one of those, run `-c "CREATE ROLE grafana_ro LOGIN"` in place of `-f ...` once.

5. Start only the web app: `docker compose up -d api`. If the backup is from an older release, the app applies the migrations since then. It sets the dashboards' password from `GRAFANA_DB_PASSWORD` and points the role at its views.
6. Sign in. The Chats page should show the chats and messages you had. Go through [after a restore](#after-a-restore), then start the rest: `docker compose up -d`. Last, delete `tealeaves.dump`, which isn't encrypted, here and on the computer that decrypted it.

If you started the new install before copying the keys in, it has made new ones. Nothing is lost yet, because its database is empty. Stop it with `docker compose down`, remove its database volume (`pgdata` for `docker-compose.yml`, `pgdata19` for `app/docker-compose.yml`) and, with `docker-compose.yml`, its `keys` volume. Then go back to step 3. `docker volume ls` shows the names. With `docker-compose.yml` they start with `tealeaves_` in every folder (or with `COMPOSE_PROJECT_NAME`), so on a computer that also runs your real install, check that yours start with the other name from step 2 before removing any.

### After a restore

The database is back to the time of the backup, and so is everything you decided since. Redo these while only the web app runs
(`docker compose up -d api`), because the other services import, analyse and answer connected apps as soon as they start:

- **Withdraw access again.** On **Apps**, a token you revoked after the backup works again, one you rotated has its old
    value back, and one you gave fewer tools has the earlier ones.
- **Keep out again.** Chats and people you chose to keep out after the backup count like the others again: they are imported and analysed, and can be in what goes out.
- **Forget people again.** Anyone you forgot after the backup is back, with their messages, and so is a chat you deleted.
- **Check who can sign in.** In **Settings > Account**, under Sign-in, an account you turned away can come back in, the built-in admin and single
    sign-on are on or off as they were, and devices you signed out are signed in again.
- **Check the other settings** you changed since, above all whether any job may use an outside model.

Then start the rest with `docker compose up -d`, and:

- **Import again.** Upload your newest export. What is already there is skipped. With the Telegram pull, the next one fetches what is missing.
- **Check the login.** If Import no longer shows Telegram as connected, connect it again.
- **Leave the index of words to the worker.** It makes it again from the messages, which can take a few minutes. Status shows how far it is.
- **If you trained a name model,** Requests says whether the privacy checks still pass. If they don't, [train again](name-model.md#training-again).

Try a restore once, into a new database as [above](#restoring), before you need one. A backup you have never opened may not open, for example because the key you kept is the wrong one.

## Keeping the keys

Three keys are kept away from the backups. Each one is kept on its own and recovered on its own. Someone who has a backup and the backup key can read the names and messages in it, so guard the backup key most.

**The backup key** is the age private key from [Setting it up](#setting-it-up). It is never on the server. Keep two copies, for example in your password manager and on paper or a USB stick in a drawer. If you lose it, the backups made so far can't be read. Make a new key pair, set the new public key as above, and take a backup now. If someone else may have a copy of it, do the same and delete the old backup files.

> **Without the backup key, no backup can be opened,** and nobody can make it again for you.

**`pseudonym.key`** encrypts the table that links each pseudonym to the name it stands for. People's names and messages in a restored database read as before without it, but the stand-ins made so far can't be turned back into names, and nothing goes to the reviewing model or a connected app while saved name finds can't be read. tealeaves makes it on the first start and never changes it, so one copy is enough. To make that copy:

- with `docker-compose.yml`: `docker compose exec api cat /run/secrets/tealeaves/pseudonym.key`
- with `app/docker-compose.yml`: it is the file `secrets/pseudonym.key`

To recover it, set the copy as `PSEUDONYM_KEY` in `.env` on the new server before the first start, as in [On a new server](#on-a-new-server).

**`session.key`** encrypts the Telegram login, the single sign-on client secret saved on the Settings page and the address of the [reminder](reminder.md)'s service. Copy it once, the same way as `pseudonym.key`. If you lose it, nothing in the chats is lost: sign in to Telegram again on the Import page, and enter the client secret again in Settings, and the address on the reminder's page.

## The drill

`app/tools/check_backup.sh` runs a whole backup and restore on synthetic data, in throwaway containers. CI runs it on every pull request. It:

1. starts the Postgres image, applies the migrations, and imports a synthetic export with embeddings;
2. runs the backup service's `once` as uid 999 with only its two secrets and a key it has just made, and checks the daily and weekly files, that only uid 999 can read them, and the `done` row;
3. decrypts the file, restores it into a new database, and checks the row counts and the vector index against the original. The index of words has to come back empty, and to be the same as before once it is made again;
4. starts a second, empty Postgres from the image, as on a new server. It checks that the dashboards' role is there, runs `roles.sql` again, restores the backup in one transaction, and compares the row counts. Then it starts the app on it and checks four things. The dashboards' role reads the counts through its views. It is refused message text. Signing in as the admin shows the chats and their messages. An import adds new messages;
5. adds old copies and backs up again, and checks that only the newest 7 daily and 4 weekly are left;
6. leaves a half-written `.part` file and backs up again, and checks that it is gone;
7. starts the service itself, lets it make a nightly backup, and runs `once` beside it, as you would before an update;
8. checks that a night whose file can't be put in place, or whose folder can't be written, is recorded as failed with its reason, and that the copies stay as they were;
9. runs `once` without a key, and with a post-quantum key, and checks that each try is recorded as failed and no file is written.

Run it from `app/` with docker and the app installed: `bash tools/check_backup.sh`.
