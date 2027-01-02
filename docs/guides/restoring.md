# Restoring a backup

How to open a [backup](backups.md) and put it back: next to the live database to look something up, in its place, or on a new
server. You need the backup file and the private key that opens it.

Every command runs from the folder with your compose file, except the one that decrypts the backup.

## Decrypt the backup

1. **Copy the backup off the server.** See its name, and let the service give you the file:

    ```bash
    docker compose exec backup ls -l /backups/daily /backups/weekly
    docker compose exec -T backup cat /backups/daily/tealeaves-2026-12-22-023000.dump.age > tealeaves-2026-12-22-023000.dump.age
    ```

    If the service doesn't run, [use `sudo`](backups.md#copying-a-backup-off-the-server).

2. **Decrypt it** on the computer that has the private key:

    ```bash
    age -d -i tealeaves-backup-key.txt tealeaves-2026-12-22-023000.dump.age > tealeaves.dump
    ```

3. **Copy `tealeaves.dump`** to the server's install folder. Delete it on both computers when you're done: it isn't encrypted.

## Next to the live database

For a drill, or to look something up, restore into a new database. The app goes on as before. First
[decrypt the backup](#decrypt-the-backup), so that `tealeaves.dump` is in the folder with your compose file. Then:

```bash
docker compose exec -T postgres createdb -U tealeaves tealeaves_restore
docker compose exec -T postgres pg_restore -U tealeaves -d tealeaves_restore --exit-on-error < tealeaves.dump
```

Both should say nothing. Afterwards, `docker compose exec postgres dropdb -U tealeaves tealeaves_restore` removes it again.

## In place of the live database

The app then no longer has what was imported and analysed since the backup. First [decrypt the backup](#decrypt-the-backup), so that
`tealeaves.dump` is in the folder with your compose file.

1. **Stop the app,** and Grafana if it runs, as a database can't be renamed while something is connected to it:

    ```bash
    docker compose stop api worker importer mcp backup
    ```

2. **Restore into a new database** called `tealeaves_restore`, [as above](#next-to-the-live-database).

3. **Swap the names,** and start only the web app:

    ```bash
    docker compose exec -T postgres psql -U tealeaves -d postgres \
      -c "ALTER DATABASE tealeaves RENAME TO tealeaves_old" -c "ALTER DATABASE tealeaves_restore RENAME TO tealeaves"
    docker compose up -d api
    ```

    If a rename says the database is being accessed by other users, stop what is connected and run both renames again before
    starting the app.

4. **Sign in and go through [after a restore](#after-a-restore),** before you start the rest with `docker compose up -d`.

Keep `tealeaves_old` until the app has run well on the restored data, then drop it:
`docker compose exec postgres dropdb -U tealeaves tealeaves_old`.

When the app starts, it points the dashboards' role at its views in the restored database again, for queries typed in Grafana's
Explore. That setting belongs to the server, not the database, so a backup doesn't carry it.

## On a new server

You need the backup, [decrypted](#decrypt-the-backup), and your copies of three keys ([keeping the keys](backups.md#keeping-the-keys)).

1. **If the old server still runs, stop tealeaves there:** Telegram can sign out a login that is used from two places.

2. **Set up the install** as [installing](../install/install.md) describes, up to but not including the first start. Bring over
    your `.env`, and `config/config.yaml` if you have one, as a backup holds neither. If this computer also runs your real install,
    set another `COMPOSE_PROJECT_NAME` in `.env` now: with `docker-compose.yml`, every folder otherwise shares the same containers
    and volumes.

3. **Put your keys in, before the first start:** set your copies of `pseudonym.key`, `session.key` and `sealing.key` as `PSEUDONYM_KEY`,
    `SESSION_KEY` and `SEALING_KEY` in `.env`. With another `sealing.key`, an outside model's key from Settings can't be read, and nothing is sent until you enter it again. With another `pseudonym.key`, imports pause if you ever forgot anyone, and nothing goes to an outside model or a connected app. Also set
    `GRAFANA_DB_PASSWORD` if your Grafana should keep the password it has, and `MCP_TOKEN` if apps still use the server token. The
    other keys can be new, as the backup doesn't hold the database passwords.

    With `app/docker-compose.yml`, copy them into `app/secrets/` as files instead, and run `sudo bash tools/make_secrets.sh`; it keeps
    them.

4. **Copy `tealeaves.dump` into the new folder,** start only the database, make the roles, and restore into the empty `tealeaves`
    database:

    ```bash
    docker compose up -d --wait postgres
    docker compose exec -T postgres psql -U tealeaves -d postgres -v ON_ERROR_STOP=1 -f /usr/local/share/tealeaves/roles.sql
    docker compose exec -T postgres pg_restore -U tealeaves -d tealeaves --single-transaction < tealeaves.dump
    ```

    If the restore stops, it leaves the database empty, so it can be run again. The second command makes the dashboards' role,
    `grafana_ro`, where the server doesn't have it: a backup holds one database, and roles belong to the whole server. Images before
    0.12.0 don't have `roles.sql`. With one of those, run `-c "CREATE ROLE grafana_ro LOGIN"` in place of `-f ...` once.

5. **Start only the web app:** `docker compose up -d api`. If the backup is from an older release, the app applies the migrations
    since then. It also sets the dashboards' password from `GRAFANA_DB_PASSWORD`, and points the role at its views.

6. **Sign in.** The Chats page should show the chats and messages you had. Go through [after a restore](#after-a-restore), then
    start the rest: `docker compose up -d`.

7. **Delete `tealeaves.dump`,** here and on the computer that decrypted it.

### If it started before the keys were in

The new install has then made keys of its own. Nothing is lost yet, because its database is empty:

1. Stop it with `docker compose down`.
2. Look up its volumes with `docker volume ls`. With `docker-compose.yml` their names start with `tealeaves_` in every folder, or with
    `COMPOSE_PROJECT_NAME`. On a computer that also runs your real install, check that yours start with the other name from step 2
    above before you remove any.
3. Remove its database volume (`pgdata` for `docker-compose.yml`, `pgdata19` for `app/docker-compose.yml`) and, with
    `docker-compose.yml`, its `keys` volume. Then go back to step 3 above.

## After a restore

The database is back to the time of the backup, and so is everything you decided since. Redo these while only the web app runs
(`docker compose up -d api`), because the other services import, analyse and answer connected apps as soon as they start:

- **Withdraw access again.** On **Apps**, a token you revoked after the backup works again, one you rotated has its old
    value back, and one you gave fewer tools has the earlier ones.
- **Keep out again.** Chats and people you chose to keep out after the backup count like the others again: they are imported and
    analysed, and can be in what goes out.
- **Forget people again.** Anyone you forgot after the backup is back, with their messages, and so is a chat you deleted.
- **Check who can sign in.** In **Settings > Account**, under Sign-in, an account you turned away can come back in, the built-in
    admin and single sign-on are on or off as they were, and devices you signed out are signed in again.
- **Check the [reminder](reminder.md).** A service whose address you deleted or changed gets its message again.
- **Remove an outside model's key again.** One you removed or replaced in Settings after the backup is back, and so are the
    approvals you gave for it. Remove it in **Settings > Models**, and end it at the provider too.
- **Check the other settings** you changed since, above all whether any job may use an outside model.

Then start the rest with `docker compose up -d`, and:

- **Import again.** Upload your newest export. What is already there is skipped. With the Telegram pull, the next one fetches what is
    missing.
- **Check the login.** If Import no longer shows Telegram as connected, connect it again.
- **Leave the index of words to the worker.** It makes it again from the messages, which can take a few minutes. Status shows how
    far it is.
- **Apps that may search your messages** wait until those are prepared again. The Apps page shows how far that is. Where your own model reads
    them it can take days.
- **If you trained a name model,** Requests says whether the privacy checks still pass. If they don't,
    [train again](name-model.md#training-again).

**Next:** open Status, then **See what else a recovery needs**, and save the day under **Try a restore**. After six months that page
says that it is time to try again.
