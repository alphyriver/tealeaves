# Settings

How to change a setting of an install: each one is a line in `.env`. Passwords and keys are lines there too, and have
[a page of their own](keys.md).

## Settings

1. Look up the setting in [every setting](../reference/settings.md). It says what each one does, its default, and what a change
    makes again.
2. Write its line in `.env`:
    - One in capitals, such as `BACKUP_AT` or `LLM_READER`, is the name of the line as it stands.
    - Any other is a setting of the app. Its line is `TEALEAVES__` followed by the name in capitals, with a double underscore
        for each dot. `storage.photos` becomes `TEALEAVES__STORAGE__PHOTOS`, and `analysis.session_gap_hours` becomes
        `TEALEAVES__ANALYSIS__SESSION_GAP_HOURS`. A single underscore stays part of the name.
3. Run `docker compose up -d`. If a name matches no setting, is retired, or has a value that the setting can't take, the log and the
    Status page say so.

For the settings that the Settings page has a control for, it shows the line with the value now, under Details. Server lists the
others.

**How to write a value**

- Values are read as YAML: `true`, `4`, `[Alex, Al]`, `{local-reader: my-reader}`. A setting whose value is text keeps exactly what
    you wrote, so `TEALEAVES__IMPORT__SCHEDULE=0 3 * * *` needs no quotes.
- Put a value with a `$`, a `#` or a backslash in it between single quotes, or Compose can read it as something else. The lines
    that the Settings page shows are quoted where they need it.
- An older name of a time zone, such as `US/Eastern`, counts as its current name, `America/New_York`. With a name that isn't
    known, everything is in UTC, and the Status page shows the line to correct.

**Which value counts:** a line in `.env` wins over the Settings page and over `config.yaml`. The Settings page shows such a setting as
set in the server's environment, and can't change it.

Single sign-on keeps the names it already had: `TEALEAVES_OIDC_ISSUER`, `TEALEAVES_OIDC_CLIENT_ID` and the others in
[Signing in](../guides/signing-in.md#set-up-in-the-deploy-config).

## Keeping the install in git

Everything about an install is in `docker-compose.yml` and `.env`, and nothing after the start needs a click or a command. So
the two files can live in a repository, and any tool that runs Docker Compose can deploy them.

- **Safe in git:** `docker-compose.yml`, and every setting in `.env`.
- **Never in git:** the lines under a `KEY` note in `example.env`. They are the ones in the [list of keys](keys.md), except
    `BACKUP_AGE_RECIPIENT`, which is a public key.

Leave the keys out of the `.env` in the repository, and let the deploy tool set them as environment variables with the same
names, from whatever secret store it uses. A variable in the environment that runs Compose wins over the same line in
`.env`, for settings as well as keys. An empty one also wins: it clears a setting, except those of [what may leave the
server](#what-may-leave-the-server), and removes a key, also one that a file in `secrets` holds. A setting given to one service in a Compose override file, or with `docker compose run -e`, gives way to
the same line in `.env`, so take that line out first. By hand, a second file outside the repository does the same:

```bash
docker compose --env-file .env --env-file /path/to/keys.env up -d
```

[Keeping the keys](../guides/backups.md#keeping-the-keys) says which of them need a copy of their own. Set `ADMIN_PASSWORD`, and copies of `PSEUDONYM_KEY`, `SESSION_KEY` and `SEALING_KEY`, among the keys, and a new server comes up with the same
sign-in and can read a restored backup.

## When a value can't be read

When a `TEALEAVES__` line has the wrong kind of value, such as a word where a number belongs, the line is ignored, and the log and the
Status page name it. A wrong `BACKUP_AT`, `BACKUP_KEEP_DAILY` or `BACKUP_KEEP_WEEKLY` stops the backup service:
**Settings, Schedules** and `docker compose logs backup` say why.

Two kinds of settings are stricter, so that a typing mistake never lets in or sends out more than you meant.

### What keeps chats and messages out

While one of these can't be read, or is in `config.yaml` twice, nothing is imported. Exports and Telegram pulls wait, and the log and
the Status page say what to correct.

| Setting | What it takes |
| --- | --- |
| `filters.exclude` | The ids of chats, as in `{chats: [1234, 5678]}`. An id is the number that a Telegram export has for the chat, without the `-100` or the minus sign that some apps put in front |
| `filters.history_from` | A date, written as `2020-01-01` |
| `filters.include_channels`, `filters.include_bots`, `filters.include_saved_messages` | `true` or `false`, without quotes in `config.yaml` |
| `import.platforms.telegram.selection` | `ask`, `only` or `all_except` |

- `filters.exclude` and `filters.history_from` also stop imports when they are in the wrong place.
- A misspelled name for one of the three switches or for the choice of new chats stops imports only when it asks for less than the
    value that is used, such as `include_bot: false` beside `include_bots: true`. Otherwise the log names it. A choice saved in
    Settings wins over a misspelled line in `config.yaml`, but not over a misspelled variable.
- On the Settings page, a switch that can't be read has an unticked box, with a line that says why. Saving the page stores each box
    as it is shown.

### What may leave the server

These take only the values listed for them in [every setting](../reference/settings.md), and a switch only `true` or `false`, without
quotes in `config.yaml`. Any other value counts as the careful choice, and the log and the Status page name the line to correct:

| Setting | The careful choice |
| --- | --- |
| `analysis.outside.enabled` | `false` |
| `analysis.outside.require_preview` | `always` |
| `analysis.outside.monthly_token_budget` | The default limit, or a lower one that is set, also when it is written as `500000.0` |
| `analysis.own_model_reads` | `stand_ins` |
| `import.platforms.telegram.api_pull` | `false` |
| `anonymiser.presidio`, `anonymiser.llm_sweep_mcp`, `anonymiser.name_model.enabled` | `true` |
| `anonymiser.dates` | `relative` |
| `mcp.enabled`, `mcp.server_token` | `false` |

- A setting that is in `config.yaml` twice, or in a map that is there twice, counts as the careful choice too.
- An empty variable for one of these counts as not there. One with only spaces or quotes in it can't be read, and neither can one that
    is named after a group of them.

## In config.yaml

Only an [older install](older-installs.md) has its settings in `config.yaml`. With the released `docker-compose.yml`, nothing reads
that file.

- Each part of a name goes on a line of its own, indented under the one before. `analysis.session_gap_hours: 4` as one name sets
    nothing, and of a name that is there twice only the last is read. The log names both.
- After a change of `timezone` there, run `docker compose restart`, as `up -d` restarts nothing when only that file changed. Pulls
    and the Grafana dashboards keep to the old time zone until then.

**Next:** [keys and passwords](keys.md), or [local models](local-models.md) for the lines that choose a model.
