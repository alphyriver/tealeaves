# Keys and passwords

Where the passwords, tokens and API keys of an install go, how to change one, and who can read them. Each is a line in `.env`, and
is needed only for what it names. [Settings](settings.md) are lines there too. With
[`app/docker-compose.yml`](older-installs.md), a key is always a file in `app/secrets/` instead.

| Line in `.env` | What it is |
| --- | --- |
| `ADMIN_PASSWORD` | The password of the built-in account, `admin`. Made on the first start if empty |
| `MODEL_SERVER_API_KEY` | Your own model server's key, if it needs one. It goes with every model at `LLM_API_BASE` |
| `LLM_READER_API_KEY`, `LLM_READER_ALT_API_KEY`, `LLM_EMBED_API_KEY` | The key of one model's server, in place of the shared one. A model with an address of its own only ever gets its own key |
| `BACKUP_AGE_RECIPIENT` | The public key that nightly backups are encrypted to ([backups](../guides/backups.md)). Not a secret |
| `TELEGRAM_API_ID`, `TELEGRAM_API_HASH` | The Telegram app's id and hash from <https://my.telegram.org>, for the [Telegram pull](../guides/importing.md#pull-straight-from-telegram) |
| `OUTSIDE_MODEL_API_KEY` | The outside model's key, if you route any job to it. A key for Anthropic, OpenAI or another service can be [added in Settings](../guides/outside-models-and-mcp.md#add-a-key-in-settings) instead; this line wins |
| `OIDC_CLIENT_SECRET` | The client secret from your sign-in provider, if it gives one |
| `S3_ACCESS_KEY`, `S3_SECRET_KEY` | S3 keys, if profile pictures are kept in S3 |
| `MCP_TOKEN` | One token for every AI client. Tokens made on the Apps page are better: one for each app |
| `PSEUDONYM_KEY`, `SESSION_KEY`, `SEALING_KEY`, `POSTGRES_PASSWORD`, `GRAFANA_DB_PASSWORD`, `GRAFANA_ADMIN_PASSWORD`, `LITELLM_MASTER_KEY` | Made on the first start. Set one only before that, to restore a copy or choose your own |

## Add, change or remove one

- A key you add or change takes effect with `docker compose up -d`.
- To remove a key, keep its line and leave it empty, as in `S3_ACCESS_KEY=`. A key whose line is missing stays as it is, so a
    command you run by hand, without your deploy tool's variables, never erases one. The admin password can't be removed.
- A value that can't be right stops the start before any key is changed: a comment in place of the value, or a
    `PSEUDONYM_KEY`, `SESSION_KEY` or `SEALING_KEY` that isn't whole. `docker compose logs keys` names the line.
- The keys in the last row are made or read once. If you change one later, the one in use is kept, and
    `docker compose logs keys` says so. The [threat model](../reference/threat-model.md#rotating-secrets) says how to replace
    one.
- Put a value with a `$` or a `#` in it between single quotes, or Compose reads it as something else. One that starts with a `#`
    and a space is refused, because that is what a comment looks like.

## Who can read them

On every `docker compose up`, the one-off `keys` service runs first. Only it gets the keys. It writes
each one to a file of its own in the `keys` volume, makes the ones that are missing, and exits. Every other service mounts only
the files it reads, one read-only file at a time: the MCP server, for example, can't read the Telegram login key. The files can
be read by their owner and group 10001 only. No key is written to a log. Anyone who may run Docker on the server can read all
of them, as the [threat model](../reference/threat-model.md) explains.

## Keys as files

Before 0.13.0, each key was a file in a `secrets` folder next to the compose file, named as in the table but in lower case
(`secrets/s3_access_key`), except `secrets/pseudonym.key`, `secrets/session.key` and `secrets/sealing.key`. Those files still work.

- The `keys` service reads them through its group, so after adding one, run:

    ```bash
    sudo chgrp -R 10001 secrets && sudo chmod -R g+rX secrets
    ```

- A line in `.env`, or a variable in the environment, with a value wins over the file, and an empty one removes the key whatever the
    file holds. That stays so when a later command runs without the line or variable, also for a file you add or bring back
    afterwards, because it may be an old one. To use a file's value then, put it on the key's line, or change the file once the
    line is gone.
- To remove a key by its file, empty the file. Deleting it leaves the copy in the volume.
- `docker compose logs keys` names the files that aren't used. You can delete those.
- The update from 0.12 keeps the MCP server token in use, not a different one in `secrets/mcp_token`, because 0.12 read that file on
    its first start only. If you changed the file to replace the token, the old token still works: put the new one on the
    `MCP_TOKEN` line.

To read a key from a file somewhere else, set `TEALEAVES_SECRET_<NAME>_FILE` to its path, with the name from the table: for
example, `TEALEAVES_SECRET_PSEUDONYM_KEY_FILE`. The file must be mounted into the services that read it.
This works for every key that tealeaves itself reads, so not for `OUTSIDE_MODEL_API_KEY`, `BACKUP_AGE_RECIPIENT` and
`GRAFANA_ADMIN_PASSWORD`, which belong to other services.

**Next:** keep copies of two of them [away from the server](../guides/backups.md#keeping-the-keys). To keep `.env` in a repository, see
[keeping the install in git](settings.md#keeping-the-install-in-git).
