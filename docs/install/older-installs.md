# An older install from app/docker-compose.yml

Before 0.13.0, a copy of the repository ran from `app/docker-compose.yml`, with its settings in `app/config/config.yaml`
and its secrets in `app/secrets/`. That file still works. Only an install that runs the released images has
something to change, their address, in step 5 below. The file will be removed in a later release, whose notes will say so.

With this file, a key is always a file in `app/secrets/`, never a line in `.env`. Where a guide names one, such as
`TELEGRAM_API_ID`, use the file with that name in lower case, `app/secrets/telegram_api_id`, and restart the services that
read it. Two have a dot in the file's name: `PSEUDONYM_KEY` is `pseudonym.key` and `SESSION_KEY` is `session.key`.

## Updating it

1. Read the [release notes on GitHub](https://github.com/kissahq/tealeaves/releases) of every version since yours, and note the
    version you have: `git describe --tags`.
2. Take a [backup](../guides/backups.md) from the `app` folder, and copy it to another place, because old ones are deleted after a
    while:

    ```bash
    docker compose exec backup tealeaves-backup.sh once
    ```

    The folder on the server belongs to root. To copy a file out of it without `sudo`, see its name and take it through the
    service, with that name in place of `NAME`:

    ```bash
    docker compose exec backup ls -t /backups/daily
    docker compose cp backup:/backups/daily/NAME .
    ```

    Two faults in 0.8.0 to 0.12.0 can stop this. 0.13.0 fixes both, and neither harms your data:

    - **It says "another backup is running", and none is.** Run `docker compose restart backup`, then the command above again.
    - **The backup fails because Postgres doesn't start again after a restart.** `docker compose logs postgres` then says
        `postgres_password: Permission denied`. Do steps 3 and 4 now, and the build in step 5. Then make the backup with the new
        version, before you start the rest of it:

        ```bash
        docker compose up -d postgres backup
        docker compose exec backup tealeaves-backup.sh once
        ```

        With the released images, first set `TEALEAVES_IMAGE` and `TEALEAVES_TAG` as step 5 says, then run its
        `docker compose pull` in place of the build, and add `--no-build` to `docker compose up`. Copy the newest file to another place as above, and go on with the rest of step 5.

    Versions before 0.8.0 have no `backup` service. With one of those, let Postgres write the copy. It isn't encrypted, so keep it
    somewhere safe:

    ```bash
    docker compose exec -T postgres pg_dump -U tealeaves -Fc tealeaves > tealeaves.dump
    ```

3. Check out the new version's tag.
4. From the `app` folder, add the secret files a new version mounts. The script keeps the files you have. Without it,
    `docker compose up` can stop with "bind source path does not exist":

    ```bash
    sudo bash tools/make_secrets.sh
    ```

5. Build and start:

    ```bash
    TEALEAVES_COMMIT=$(git rev-parse HEAD) docker compose build
    docker compose --profile ollama up -d
    ```

    To run the released images instead of building, set `TEALEAVES_IMAGE=ghcr.io/kissahq/tealeaves/app` and
    `TEALEAVES_TAG` to the version in `app/.env`, and run `docker compose pull` and
    `docker compose --profile ollama up -d --no-build` here.

    If `TEALEAVES_IMAGE` is already set to `ghcr.io/alphyriver/tealeaves/app`, change it to the address above when you move
    to 0.13.0. The old address only has the images up to 0.12.0.

### Going back

An older version can't use the database once a newer one has started, so this goes back to the backup from step 2. What was
imported and analysed since is lost.

1. Check out the older version's tag, such as `git checkout v0.12.0`.
2. From the `app` folder, add the secret files that version mounts, and build it:

    ```bash
    sudo bash tools/make_secrets.sh
    TEALEAVES_COMMIT=$(git rev-parse HEAD) docker compose build
    ```

    If you run the released images instead, set `TEALEAVES_TAG` in `app/.env` to the older version, and up to 0.12.0 also
    `TEALEAVES_IMAGE=ghcr.io/alphyriver/tealeaves/app`. Then run `docker compose pull` in place of the build, and add
    `--no-build` to every `docker compose up` below.

3. Going back to 0.8.0 to 0.12.0, keep the newer Postgres. Their own doesn't start on a database that is there already, so
    starting the older version after the restore would fail, with `postgres_password: Permission denied` in the log of `postgres`.
    Save this as `docker-compose.override.yml` in `app`, with the version you are leaving in place of `X.Y.Z`. If you have
    that file already, add the `postgres` part to it:

    ```yaml
    services:
      postgres:
        image: ghcr.io/kissahq/tealeaves/app-postgres:X.Y.Z
        build: !reset null
    ```

    Then start Postgres. The second command should say `healthy`:

    ```bash
    docker compose up -d --wait postgres
    docker compose ps postgres
    ```

    With your next update to 0.13.0 or later, take the `postgres` part out again before you build or pull the new version, or
    delete the file if nothing else is in it.

4. [Restore the backup](../guides/backups.md#restoring) in place of the live database, and go through
    [after a restore](../guides/backups.md#after-a-restore). Add `--profile ollama` to the last `docker compose up -d` if you use it. A
    `tealeaves.dump` from before 0.8.0 isn't encrypted, so it skips the `age` line.

## With this file

The worker needs an NVIDIA graphics card with this file, and the models are downloaded by hand, with
`docker compose exec ollama ollama pull` and the model's name. Every secret file has to exist, and an empty one
counts as not set. If your secrets come from a store that only allows letters, digits and underscores in file names, the
app also finds `pseudonym_key` and `session_key`.

## Moving it to docker-compose.yml

1. Print its settings, from the `app` folder:

    ```bash
    docker compose exec api python -m tealeaves config env
    ```

    This gives a `TEALEAVES__*` line for each setting that differs from its default: from `config.yaml`, the Settings page
    and the environment. Secrets are files and never config keys, so none is printed.

2. Follow [installing](install.md) in a new folder up to the start, and paste the lines into its `.env`.
3. Make a `secrets` folder there and copy each file in `app/secrets/` into it before the first start. The `keys` service
    then uses them instead of making new ones. This includes `pseudonym.key`, `session.key`, `postgres_password` and the
    admin password. Let the `keys` service read them, through its group:

    ```bash
    sudo chgrp -R 10001 secrets && sudo chmod -R g+rX secrets
    ```

4. The new stack starts with its own empty database, so restore your newest backup into it, as
    [backups](../guides/backups.md#on-a-new-server) describes.

A value saved on the Settings page stays in the database. A line in `.env` for the same key wins over it, and the
Settings page shows that key as set in the environment.
