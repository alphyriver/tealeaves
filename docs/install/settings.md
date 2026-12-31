# Settings and keys

Everything you can set in an install is a line in `.env`: settings, and the keys and passwords. After a change, run
`docker compose up -d`.

## Settings

[Every setting](../reference/settings.md) says what each one does, its default, and what a change makes again. Those in capitals,
such as `BACKUP_AT` and `LLM_READER`, are lines in `.env` as they stand. The others are settings of the app, and each can be a
line in `.env` too:

- The name is `TEALEAVES__` followed by the key in capitals, with a double underscore for each dot.
    `storage.photos` becomes `TEALEAVES__STORAGE__PHOTOS`, and `analysis.session_gap_hours` becomes
    `TEALEAVES__ANALYSIS__SESSION_GAP_HOURS`. A single underscore stays part of the name.
- Values are read as YAML: `true`, `4`, `[Alex, Al]`, `{local-reader: my-reader}`. A key whose value is text keeps
    exactly what you wrote, so `TEALEAVES__IMPORT__SCHEDULE=0 3 * * *` needs no quotes.
- Put a value with a `$`, a `#` or a backslash in it between single quotes, or Compose can read it as something else. The lines
    that the Settings page shows are quoted where they need it.
- A key set in the environment wins over the Settings page and over `config.yaml`. The Settings page shows it as
    set in the server's environment and can't change it.
- After a change of `timezone` in `config.yaml`, run `docker compose restart`, as `up -d` restarts nothing when only that
    file changed. Pulls and the Grafana dashboards keep to the old time zone until then.
- An older name of a time zone, such as `US/Eastern`, counts as its current name, `America/New_York`. With a name that isn't
    known, everything is in UTC, and the Status page shows the line to correct.
- Some settings keep chats and messages out. While one of them can't be read or is in `config.yaml` twice, nothing is imported:
    exports and Telegram pulls wait, and the log and the Status page say what to correct.
    - `filters.exclude` takes the ids of chats, as in `{chats: [1234, 5678]}`. An id is the number that a Telegram export has for
        the chat, without the `-100` or the minus sign that some apps put in front.
    - `filters.history_from` takes a date written as `2020-01-01`. This and `filters.exclude` also stop imports in the wrong place.
    - `filters.include_channels`, `filters.include_bots` and `filters.include_saved_messages` take `true` or `false`, without quotes
        in `config.yaml`.
    - `import.platforms.telegram.selection` takes `ask`, `only` or `all_except`.
    - A misspelled name for one of the three switches or for the choice of new chats stops imports only when it asks for less than
        the value that is used, such as `include_bot: false` beside `include_bots: true`. Otherwise the log names it. A choice saved
        in Settings wins over a misspelled line in `config.yaml`, but not over a misspelled variable.
    - On the Settings page, a switch that can't be read has an unticked box, with a line that says why. Saving the page stores each
        box as it is shown.
- Settings of what may leave the server, such as `analysis.outside.enabled` and `analysis.outside.require_preview`, and
    `import.platforms.telegram.api_pull` take only the values listed for them, and a switch only `true` or `false`, without quotes in
    `config.yaml`. Any other value counts as the careful choice, such as `always` for `require_preview`, and the log and the
    Status page name the line to correct. So does a setting that is in `config.yaml` twice, or in a map that is there twice.
    For `analysis.outside.monthly_token_budget`, that is the default limit, or a lower one that is set, also when it is
    written as `500000.0`. An empty variable for one of these settings counts as not there, but one with only spaces or quotes in it
    can't be read, and neither can one that is named after a group of them.
- In `config.yaml`, each part of a name goes on a line of its own, indented under the one before. `analysis.session_gap_hours: 4` as
    one name sets nothing, and of a name that is there twice only the last is read. The log names both.
- For the settings it has a control for, the Settings page shows the line with the value now, under Details. Server lists the
    others.
- If a name matches no key, is retired, or has a value the key can't take, the log and the Status page say so.

Single sign-on keeps the names it already had: `TEALEAVES_OIDC_ISSUER`, `TEALEAVES_OIDC_CLIENT_ID` and the
others in [Signing in](../guides/signing-in.md#set-up-in-the-deploy-config). Its client secret is `OIDC_CLIENT_SECRET`.

## Keys

Passwords, tokens and API keys are lines in `.env` too. Each one is needed only for what it names:

| Line in `.env` | What it is |
| --- | --- |
| `ADMIN_PASSWORD` | The password of the built-in account, `admin`. Made on the first start if empty |
| `MODEL_SERVER_API_KEY` | Your own model server's key, if it needs one. It goes with every model at `LLM_API_BASE` |
| `LLM_READER_API_KEY`, `LLM_READER_ALT_API_KEY`, `LLM_EMBED_API_KEY` | The key of one model's server, in place of the shared one. A model with an address of its own only ever gets its own key |
| `BACKUP_AGE_RECIPIENT` | The public key that nightly backups are encrypted to ([backups](../guides/backups.md)). Not a secret |
| `TELEGRAM_API_ID`, `TELEGRAM_API_HASH` | The Telegram app's id and hash from <https://my.telegram.org>, for the [Telegram pull](../guides/importing.md#pull-straight-from-telegram) |
| `OUTSIDE_MODEL_API_KEY` | The outside model's key, if you route any job to it |
| `OIDC_CLIENT_SECRET` | The client secret from your sign-in provider, if it gives one |
| `S3_ACCESS_KEY`, `S3_SECRET_KEY` | S3 keys, if profile pictures are kept in S3 |
| `MCP_TOKEN` | One token for every AI client. Tokens made on the Apps page are better: one for each app |
| `PSEUDONYM_KEY`, `SESSION_KEY`, `POSTGRES_PASSWORD`, `GRAFANA_DB_PASSWORD`, `GRAFANA_ADMIN_PASSWORD`, `LITELLM_MASTER_KEY` | Made on the first start. Set one only before that, to restore a copy or choose your own |

- A key you add or change takes effect with `docker compose up -d`.
- To remove a key, keep its line and leave it empty, as in `S3_ACCESS_KEY=`. A key whose line is missing stays as it is, so a
    command you run by hand, without your deploy tool's variables, never erases one. The admin password can't be removed.
- A value that can't be right stops the start before any key is changed: a comment in place of the value, or a
    `PSEUDONYM_KEY` or `SESSION_KEY` that isn't whole. `docker compose logs keys` names the line.
- The keys in the last row are made or read once. If you change one later, the one in use is kept, and
    `docker compose logs keys` says so. The [threat model](../reference/threat-model.md#rotating-secrets) says how to replace
    one.
- Put a value with a `$` or a `#` in it between single quotes, or Compose reads it as something else. One that starts with a `#`
    and a space is refused, because that is what a comment looks like.

**Who can read them.** On every `docker compose up`, the one-off `keys` service runs first. Only it gets the keys. It writes
each one to a file of its own in the `keys` volume, makes the ones that are missing, and exits. Every other service mounts only
the files it reads, one read-only file at a time: the MCP server, for example, can't read the Telegram login key. The files can
be read by their owner and group 10001 only. No key is written to a log. Anyone who may run Docker on the server can read all
of them, as the [threat model](../reference/threat-model.md) explains.

**Keys as files.** Before 0.13.0, each key was a file in a `secrets` folder next to the compose file, named as in the table but
in lower case (`secrets/s3_access_key`), except `secrets/pseudonym.key` and `secrets/session.key`. Those files still work. The `keys`
service reads them through its group, so after adding one run `sudo chgrp -R 10001 secrets && sudo chmod -R g+rX secrets`. A line in `.env`, or a variable
in the environment, with a value wins over the file, and an empty one removes the key whatever the file holds. That stays so when a later command runs without
the line or variable, also for a file you add or bring back afterwards, because it may be an old one. To use a file's value then, put it
on the key's line, or change the file once the line is gone. The update
from 0.12 also keeps the MCP server token in use, not a different one in `secrets/mcp_token`, because 0.12 read that file on its first start only.
If you changed the file to replace the token, the old token still works: put the new one on the `MCP_TOKEN` line. `docker compose logs keys` names the files that aren't used, and you can
delete those. To remove a key by its file, empty the file: deleting it leaves the copy in the volume.

To read a key from a file somewhere else, set `TEALEAVES_SECRET_<NAME>_FILE` to its path, with the name from the table: for
example, `TEALEAVES_SECRET_PSEUDONYM_KEY_FILE`. The file must be mounted into the services that read it.
This works for every key that tealeaves itself reads, so not for `OUTSIDE_MODEL_API_KEY`, `BACKUP_AGE_RECIPIENT` and
`GRAFANA_ADMIN_PASSWORD`, which belong to other services.

## Keeping the install in git

Everything about an install is in `docker-compose.yml` and `.env`, and nothing after the start needs a click or a command. So
the two files can live in a repository, and any tool that runs Docker Compose can deploy them.

- **Safe in git:** `docker-compose.yml`, and every setting in `.env`.
- **Never in git:** the lines under a `KEY` note in `example.env`. They are the ones in the [table above](#keys), except
    `BACKUP_AGE_RECIPIENT`, which is a public key.

Leave the keys out of the `.env` in the repository, and let the deploy tool set them as environment variables with the same
names, from whatever secret store it uses. A variable in the environment that runs Compose wins over the same line in
`.env`, for settings as well as keys. An empty one also wins: it clears a setting, except those of [what may leave the
server](#settings), and removes a key, also one that a file in `secrets` holds. A setting given to one service in a Compose override file, or with `docker compose run -e`, gives way to
the same line in `.env`, so take that line out first. By hand, a second file outside the repository does the same:

```bash
docker compose --env-file .env --env-file /path/to/keys.env up -d
```

Set `ADMIN_PASSWORD`, and copies of `PSEUDONYM_KEY` and `SESSION_KEY`, among the keys, and a new server comes up with the same
sign-in and can read a restored backup.
