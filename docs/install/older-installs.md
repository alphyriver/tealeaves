# An older install from app/docker-compose.yml

Before 0.13.0, a copy of the repository ran from `app/docker-compose.yml`, with its settings in `app/config/config.yaml`
and its secrets in `app/secrets/`. That file still works. Only an install that runs the released images has
something to change, their address, in step 3 below. The file will be removed in a later release, whose notes will say so.

With this file, a key is always a file in `app/secrets/`, never a line in `.env`. Where a guide names one, such as
`TELEGRAM_API_ID`, use the file with that name in lower case, `app/secrets/telegram_api_id`, and restart the services that
read it. Two have a dot in the file's name: `PSEUDONYM_KEY` is `pseudonym.key` and `SESSION_KEY` is `session.key`.

## Updating it

1. Read the [release notes on GitHub](https://github.com/kissahq/tealeaves/blob/main/CHANGELOG.md), take a [backup](../guides/backups.md), and check out the new version's tag.
2. From the `app` folder, add the secret files a new version mounts. The script keeps the files you have. Without it,
    `docker compose up` can stop with "bind source path does not exist":

    ```bash
    sudo bash tools/make_secrets.sh
    ```

3. Build and start:

    ```bash
    TEALEAVES_COMMIT=$(git rev-parse HEAD) docker compose build
    docker compose --profile ollama up -d
    ```

    To run the released images instead of building, set `TEALEAVES_IMAGE=ghcr.io/kissahq/tealeaves/app` and
    `TEALEAVES_TAG` to the version in `app/.env`, and run `docker compose pull` and
    `docker compose --profile ollama up -d --no-build` here.

    If `TEALEAVES_IMAGE` is already set to `ghcr.io/alphyriver/tealeaves/app`, change it to the address above when you move
    to 0.13.0. The old address only has the images up to 0.12.0.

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
