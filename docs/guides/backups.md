# Backups

How to set up the nightly encrypted backup, and which keys to keep somewhere else. [Restoring a backup](restoring.md) has a
page of its own.

The backup service runs in every [install](../install/install.md), from its first start. It makes a copy of the database every
night, while the app runs. You may already back up the whole machine. This copy can also be restored on its own, and unlike a
snapshot of a running database's files it is always consistent.

Every command on this page runs from the folder with your compose file. Paths such as `backups/` are in that folder too. An
older install that uses [`app/docker-compose.yml`](../install/older-installs.md) has both in `app/`, and this page says where
the two differ.

## Setting it up

No backup is made until the service has a public key to encrypt to.

1. **Make a key pair** on a computer other than the server:

    ```bash
    age-keygen -pq=false -o tealeaves-backup-key.txt   # the private key: keep it safe, never on the server
    age-keygen -y tealeaves-backup-key.txt             # prints the public key, age1...
    ```

    Keep the file with the private key off the server, for example in your password manager. `age-keygen` comes with
    [age](https://age-encryption.org). Version 1.2 and older don't know `-pq=false`, so leave it out there.

2. **Set the public key** on the server, as `BACKUP_AGE_RECIPIENT` in `.env`. With
    `app/docker-compose.yml` [it is a file](../install/older-installs.md#the-backups-key) instead.

3. **Take a first backup** now rather than tonight:

    ```bash
    docker compose up -d
    docker compose exec backup tealeaves-backup.sh once
    ```

    The last line should say "backed up to", the name of a file in `backups/daily` and its size. The Status page should then show a
    backup that finished just now.

4. **Copy it to another place,** and [try to restore it](restoring.md) once before you need one. A
    backup that you have never opened may not open, for example because the key you kept is the wrong one.

> **Without the private key, no backup can be opened,** and nobody can make it again for you.

`-pq=false` is there because newer versions of age make post-quantum keys by default, whose public keys start with `age1pq1`. The
backup service can't use those. With such a key every backup fails, and the Status page and the service's log say why.

## Copying a backup off the server

Copy the newest backup somewhere else now and then, as old ones are deleted after a while. The folder belongs to root, and the
files to the service's user, so your own account gets "Permission denied". Let the service give you the file, with its name, such as
`tealeaves-2026-12-22-023000.dump.age`, in place of `NAME`:

```bash
docker compose exec backup ls -l /backups/daily /backups/weekly
docker compose cp backup:/backups/daily/NAME .
```

If the service doesn't run, use `sudo`: `sudo cp backups/daily/NAME . && sudo chown "$USER" NAME`.

To keep the backups on another disk, set `BACKUP_DIR` in `.env` to a folder there and run `docker compose up -d`. Copies that are
made already stay in the old folder. The `keys` service makes the new one writable for the backup service if it can. With
`app/docker-compose.yml`, run `sudo chown 999:999 /path/to/backups`.

## When it runs, and what it keeps

It runs at `BACKUP_AT`, 02:30 by default, in the time zone `TZ`, which is UTC unless `.env` sets it, for
example `TZ=America/New_York`. **Settings, Schedules**
shows when the next one runs, and says so when its time zone isn't the one that the rest of tealeaves uses.

The newest 7 nightly copies are kept in `backups/daily`, and one from each of the last 4 weeks in `backups/weekly`.
`BACKUP_KEEP_DAILY` (at least 1) and `BACKUP_KEEP_WEEKLY` (0 for none) in `.env` change how many. Run
`docker compose up -d backup` after changing any of these.

**Status** shows when the last backup finished and how large it was. It warns when the last try failed, and when the newest good
backup is 2 days old or more. A backup that is still marked as running after 6 hours counts as failed. When only the weekly copy
went wrong, the daily one still counts as a good backup, and the page says which copy is missing.

## What a backup doesn't hold

A backup holds the database and nothing else. If you lose the server, you also need:

- the backup file itself, and the private key that opens it
- `pseudonym.key` and `session.key` ([keeping the keys](#keeping-the-keys))
- your `.env`, and the `secrets` folder if you have one, as they hold the keys from other services
- on an older install, also `config/config.yaml` and your own LiteLLM file
- where you use them, the pictures in S3 and the name model

**See what else a recovery needs** on Status opens a checklist of what your install needs, with what the backup has and what it
doesn't. The app can't see what you keep elsewhere, so the list can't say whether you have a copy. You can record there when
you last tried a restore; after six months the page says how long ago that was.

## Keeping the keys

Three keys are kept away from the backups, each in its own place. Someone who has a backup and the backup key can read the names
and messages in it, so guard the backup key most.

**The backup key** is the age private key from [Setting it up](#setting-it-up). It is never on the server, so a backup can be
written there but not read there. Keep two copies, for example in your password manager and on paper or a USB stick in a
drawer. If you lose it, the backups made so far can't be read: make a new key pair, set the new public key as above, and take a
backup now. If someone else may have a copy of it, do the same and delete the old backup files.

**`pseudonym.key`** encrypts the table that links each pseudonym to the name it stands for. tealeaves makes it on the first
start and never changes it, so one copy is enough:

- with `docker-compose.yml`: `docker compose exec api cat /run/secrets/tealeaves/pseudonym.key`
- with `app/docker-compose.yml`: it is the file `secrets/pseudonym.key`

People's names and messages in a restored database read as before without it. But the stand-ins made so far can't be turned
back into names, and nothing goes to the reviewing model or a connected app while saved name finds can't be read. If you ever
forgot anyone, nothing is imported and nothing is sent, as nobody you forgot can be recognised, until you
[go on without it](../reference/threat-model.md#when-pseudonymkey-is-gone-for-good).

**`session.key`** encrypts the Telegram login, the single sign-on client secret saved on the Settings page, and the address of the
service that sends your [reminder](reminder.md). Copy it once, the same way as `pseudonym.key`. If you lose it, nothing in the
chats is lost: sign in to Telegram again on the Import page, and enter the client secret again in Settings and the address on the
reminder's page.

[On a new server](restoring.md#on-a-new-server) says where the copies go.

## Restoring

Decrypt the backup on the computer that has the private key, and restore it with `pg_restore`.
[Restoring a backup](restoring.md) has the steps: next to the live database, in its place, on a
[new server](restoring.md#on-a-new-server), and what to do again [after a restore](restoring.md#after-a-restore).

## How it works

The service runs `pg_dump` from the same Postgres image as the server, so the versions match, and encrypts the dump with age to
your public key as it is written. The index of the words in your messages is left out and made again after a restore.
So is their index by meaning, which takes longer: [how long](../install/requirements.md#indexing-by-meaning). Without a graphics card, press **Start** in Settings, Models.
Each account's recent searches are left out too. A dump you make with `pg_dump` yourself has all of these, unless you leave them out.

It runs as the image's `postgres` user (uid 999), not root, and reads only two secrets: `postgres_password` and
`backup_age_recipient`. It can't read `pseudonym.key` or `session.key`. Two backups never run at once, and a backup stopped
halfway leaves a `.part` file that the next one deletes. Each one is recorded in the `backups` table. A restored database
doesn't list the backup it came from, because that one was still being made when it was copied.

**Next:** [restore one](restoring.md) into a new database, to see that it opens. If a backup fails, see
[troubleshooting](troubleshooting.md#backups).
