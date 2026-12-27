# Settings and secrets

Everything you can set in an install: the lines in `.env`, and the files in `secrets/`. After a change, run
`docker compose up -d`.

## Settings

Every config key can be set in `.env`:

- The name is `TEALEAVES__` followed by the key in capitals, with a double underscore for each dot.
    `storage.photos` becomes `TEALEAVES__STORAGE__PHOTOS`, and `analysis.session_gap_hours` becomes
    `TEALEAVES__ANALYSIS__SESSION_GAP_HOURS`. A single underscore stays part of the name.
- Values are read as YAML: `true`, `4`, `[Alex, Al]`, `{local-reader: my-reader}`. A key whose value is text keeps
    exactly what you wrote, so `TEALEAVES__IMPORT__SCHEDULE=0 3 * * *` needs no quotes.
- A key set in the environment wins over the Settings page and over `config.yaml`. The Settings page shows it as
    set in the server's environment and can't change it.
- After a change of `timezone` in `config.yaml`, run `docker compose restart`, as `up -d` restarts nothing when only that
    file changed. The importer reads it when it starts, and pulls keep to the old time zone until then.
- Every key and its name are listed in [What 1.x keeps stable](../reference/stability.md#config-keys), and what each one
    does is in [`config.example.yaml`](https://github.com/kissahq/tealeaves/blob/main/app/config/config.example.yaml).
- If a name matches no key, is retired, or has a value the key can't take, the log and the Status page say so.

Single sign-on keeps the names it already had: `TEALEAVES_OIDC_ISSUER`, `TEALEAVES_OIDC_CLIENT_ID` and the
others in [Signing in](../guides/signing-in.md#set-up-in-the-deploy-config). Its client secret goes in
`secrets/oidc_client_secret`.

### The stack's own settings

These lines in `.env` set up the containers. Their names never clash with what the app reads.

| Setting | Default | What it does |
| --- | --- | --- |
| `TEALEAVES_TAG` | this file's release | The release to run |
| `COMPOSE_PROJECT_NAME` | `tealeaves` | The name the containers and volumes start with. Set another for a second install on the same machine |
| `TZ` | `UTC` | The time zone `BACKUP_AT` is in |
| `BACKUP_AT` | `02:30` | When the nightly backup runs |
| `BACKUP_DIR` | `./backups` | Where the backups go, best on another disk |
| `BACKUP_KEEP_DAILY` | `7` | Nightly copies to keep, at least 1 |
| `BACKUP_KEEP_WEEKLY` | `4` | Weekly copies to keep, 0 for none |
| `API_BIND` | `127.0.0.1` | The address the web app listens on |
| `API_PUBLISH_PORT` | `8080` | The web app's port |
| `API_TRUSTED_PROXIES` | empty | The addresses your [reverse proxy](../guides/reverse-proxy.md) connects from. Requests from anywhere else are then refused |
| `API_AUTH_HEADER` | empty | A header your proxy sets once someone has signed in there. Requests without it are refused |
| `MCP_BIND` | `127.0.0.1` | The address the MCP server listens on |
| `MCP_PUBLISH_PORT` | `8081` | The MCP server's port |
| `MCP_ALLOWED_HOSTS` | `localhost:8081,127.0.0.1:8081` | The host names AI clients may reach the MCP server by |
| `MCP_TRUSTED_PROXIES` | empty | The addresses the proxy in front of the MCP server connects from |
| `POSTGRES_BIND` | `127.0.0.1` | The address Postgres listens on, for a Grafana outside this stack |
| `POSTGRES_PUBLISH_PORT` | `5433` | Postgres' port |
| `WORKER_RUNTIME` | `nvidia` | `runc` on a machine without an NVIDIA GPU |
| `OLLAMA_RUNTIME` | `nvidia` | `runc` runs the bundled Ollama on the processor, slowly |
| `OLLAMA_NUM_PARALLEL` | `1` | Requests the bundled Ollama answers at once, to match `analysis.model_slots` |
| `NAMES_JOB_MEMORY` | `10g` | The memory limit of the job that trains the [name-detection model](../guides/name-model.md) |
| `LLM_API_BASE` | `http://ollama:11434` | Your own model server's address, ending in `/v1` |
| `LLM_READER` | `ollama_chat/qwen2.5:14b` | The model that writes summaries and ratings |
| `LLM_READER_ALT` | `ollama_chat/qwen3:14b` | The second model, for comparing two |
| `LLM_EMBED` | `ollama/bge-m3` | The embedding model, with 1024 dimensions |
| `LLM_OUTSIDE` | `anthropic/claude-sonnet-5-5` | The outside model, used only by jobs you route to it. Any model LiteLLM supports, as `provider/model` |

## Secrets

Secrets that come from elsewhere go in the `secrets` folder next to the compose file, one file each. Each one is needed only
for what it names:

| File | What it is |
| --- | --- |
| `telegram_api_id`, `telegram_api_hash` | The Telegram app's id and hash from <https://my.telegram.org>, for the [Telegram pull](../guides/importing.md#pull-straight-from-telegram) |
| `backup_age_recipient` | The public key that nightly backups are encrypted to ([backups](../guides/backups.md)) |
| `model_server_api_key` | Your model server's key, if it needs one |
| `outside_model_api_key` | The outside model's key, if you route any job to it |
| `s3_access_key`, `s3_secret_key` | S3 keys, if profile pictures are kept in S3 |
| `oidc_client_secret` | The client secret from your sign-in provider, if it gives one |

After adding or changing a file later, run
`docker compose up -d` and then `docker compose restart`: a running service keeps the file it started with.
To remove a secret, empty its file; deleting the file leaves the copy already made in place.

On every `docker compose up`, the one-off `keys` service runs first. It does two things:

- It makes each secret tealeaves can make itself, if it doesn't exist yet: the database and gateway passwords, the
    MCP token, `pseudonym.key`, `session.key` and the admin password. A secret that exists is never changed.
- It copies the secrets you put in `secrets/` into the `keys` volume.

Then it exits. Each service mounts only the secret files it reads, one read-only file at a time. The MCP server,
for example, can't read the Telegram login key. The files can be read by their owner and group 10001 only. The
`keys` service runs as root only so that it owns the files it writes. It has no Linux capabilities and no network.

Secrets are never set as environment variables. To keep one somewhere other than the secrets folder, set
`TEALEAVES_SECRET_<NAME>_FILE` to the file's path. `<NAME>` is the file name in capitals, with anything other than
a letter or digit written as an underscore. For example, `TEALEAVES_SECRET_PSEUDONYM_KEY_FILE` is the path for
`pseudonym.key`. The file must be mounted into the services that read it.
