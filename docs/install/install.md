<picture>
  <source media="(prefers-color-scheme: dark)" srcset="../logo/tealeaves-dark.svg">
  <img src="../logo/tealeaves-light.svg" alt="tealeaves" height="48">
</picture>

# Installing with Docker Compose

This guide sets up tealeaves from the released images, starting in an empty folder, and ends with your first chats
imported. It needs no copy of the repository and no build. Everything is configured in two files: `compose.yaml` and
`.env`. A few secrets go in a `secrets` folder. Because the whole install lives in those files, it can be kept in git
(without the secrets) and deployed the same way every time.

To try tealeaves on invented data first, use the [demo](../../README.md#try-it-with-demo-data). To build the images
yourself, see [building from source](build-from-source.md).

## What you need

- **Docker** Engine 26 or later, with Compose 2.30 or later (`docker compose version`). The compose file mounts single
  files out of a volume, and older versions can't do that.
- **An amd64 (x86-64) machine.** The images aren't built for arm64.
- **A place for the language models to run.** The bundled Ollama wants an NVIDIA GPU. A model server you already have,
  on this machine or another, works too. [Local models](local-models.md) has both, how to check that Docker can use the
  GPU, and what works without one.
- **Memory:** 8 GB free for tealeaves itself. On an archive of about 800,000 messages the services used about 5 GB
  together, and the worker's own peak was just under 6 GB. Models that don't fit on the GPU need more.
- **GPU memory:** a 14B reader at the default context length used about 10 GB, so a 16 GB card has room for it, the mood
  model and the embeddings. The second reader is only loaded for a [model comparison](local-models.md#compare-two-models).
- **Disk:** about 5 GB to download for the images, which take roughly twice that unpacked, and about 20 GB for the
  bundled Ollama's three models. The database of those 800,000 messages was about 600 MB.

The memory and database figures come from one install (0.11.0), so take them as a guide.

## From an empty folder to a running app

1. Get the two files of the latest release. They need 0.12.0 or later: until that is on the
   [releases page](https://github.com/alphyriver/tealeaves/releases/latest), the downloads below answer 404, and
   you can try the [demo](../../README.md#try-it-with-demo-data) instead.

   ```bash
   mkdir tealeaves && cd tealeaves
   curl -fsSLo compose.yaml https://github.com/alphyriver/tealeaves/releases/latest/download/compose.yaml
   curl -fsSLo .env https://github.com/alphyriver/tealeaves/releases/latest/download/example.env
   ```

   They are `compose.example.yaml` and `.env.example` as they were at that release, so they fit its images. Don't
   take them from `main`, which can be ahead of the released images.

2. Edit `.env`. Every line is optional, and each one is explained in the file. Most installs set these:
   - `TZ` and `TEALEAVES__TIMEZONE`, your time zone, as a name such as `America/New_York` or `Europe/Berlin`. The first
     sets when the nightly backup runs, and the second sets the time zone every date and week is counted in. Both are
     UTC until you set them.
   - Where the models run. With no changes, the bundled Ollama is used. For a model server of your own, set the
     `LLM_*` lines and `TEALEAVES__LLM__MODEL_SERVER__*`, as [local models](local-models.md) shows.
   - `TEALEAVES__METRICS__VICTORIAMETRICS_URL`, if you want the dashboards and already run VictoriaMetrics. Otherwise,
     start the `obs` profile in step 4. [Dashboards](../guides/dashboards.md) has the rest.

3. Put in `secrets/` the secrets that come from elsewhere, one file each. Each one is needed only for what it
   names:

   | File | What it is |
   | --- | --- |
   | `telegram_api_id`, `telegram_api_hash` | The Telegram app's id and hash from <https://my.telegram.org>, for the [Telegram pull](../guides/importing.md#pull-straight-from-telegram) |
   | `backup_age_recipient` | The public key that nightly backups are encrypted to ([backups](../guides/backups.md)) |
   | `model_server_api_key` | Your model server's key, if it needs one |
   | `outside_model_api_key` | The outside model's key, if you route any job to it |
   | `s3_access_key`, `s3_secret_key` | S3 keys, if profile pictures are kept in S3 |
   | `oidc_client_secret` | The client secret from your sign-in provider, if it gives one |

   You can leave the folder empty for now. Add a file later and run `docker compose up -d`, and it takes effect.
   To remove a secret, empty its file; deleting the file leaves the copy already made in place.

4. Start it:

   ```bash
   docker compose --profile ollama up -d      # with your own model server, leave out --profile ollama
   docker compose exec ollama ollama pull qwen2.5:14b
   docker compose exec ollama ollama pull qwen3:14b
   docker compose exec ollama ollama pull bge-m3
   ```

   Add `--profile obs` to also start a VictoriaMetrics of its own for the [dashboards](../guides/dashboards.md).

5. Sign in. Open <http://127.0.0.1:8080> and sign in as `admin` with the password this prints:

   ```bash
   docker compose exec api cat /run/secrets/tealeaves/admin_password
   ```

   The web app listens on this machine only. To open it from others, put it behind an HTTPS
   [reverse proxy](../guides/reverse-proxy.md). [Signing in](../guides/signing-in.md) covers single sign-on.

6. Back up `pseudonym.key`. It is made on the first start. Without it, the pseudonymised data in the database
   can't be read, so keep a copy apart from the database backups, for example in your password manager:

   ```bash
   docker compose exec api cat /run/secrets/tealeaves/pseudonym.key
   ```

   To restore it on a new server, put the copy in `secrets/pseudonym.key` before the first start. The same works
   for any other secret tealeaves makes.

## First steps

1. **Export your chats.** In Telegram Desktop: Settings, Advanced, Export Telegram data. Tick personal chats and private
   groups, leave photos and files out, and choose **Machine-readable JSON**.
2. **Import them.** Upload `result.json` on the Import page. The importer picks it up within a minute, and Status shows
   how far it is. [Importing](../guides/importing.md) has the other kinds of export and the nightly pull.
3. **Choose who to track.** On the People page, select 10 to 20 people and press Track. Everyone is counted, but only the
   people you track, and you, get summaries and a profile.
4. **Wait for the readings.** Counts and activity show within minutes of the import. Summaries, topics and open loops
   follow one conversation at a time as the local model reads them, which can take hours on a long history. Status shows
   what is left. Ratings of a person need about 2,000 words from them.
5. **Turn on backups.** Each night's backup is recorded as failed until it has a public key to encrypt to:
   [backups](../guides/backups.md#setting-it-up) makes one and takes the first copy.

After that, each part has its own guide: [signing in](../guides/signing-in.md), a
[reverse proxy](../guides/reverse-proxy.md), the [name-detection model](../guides/name-model.md),
[outside models and AI clients](../guides/outside-models-and-mcp.md) and
[troubleshooting](../guides/troubleshooting.md).

## Secrets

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

## Settings

Every config key can be set in `.env`:

- The name is `TEALEAVES__` followed by the key in capitals, with a double underscore for each dot.
  `storage.photos` becomes `TEALEAVES__STORAGE__PHOTOS`, and `analysis.session_gap_hours` becomes
  `TEALEAVES__ANALYSIS__SESSION_GAP_HOURS`. A single underscore stays part of the name.
- Values are read as YAML: `true`, `4`, `[Alex, Al]`, `{local-reader: my-reader}`. A key whose value is text keeps
  exactly what you wrote, so `TEALEAVES__IMPORT__SCHEDULE=0 3 * * *` needs no quotes.
- A key set in the environment wins over the Settings page and over `config.yaml`. The Settings page shows it as
  set in the server's environment and can't change it.
- Every key and its name are listed in [What 1.x keeps stable](../reference/stability.md#config-keys), and what each one
  does is in [`config.example.yaml`](../../app/config/config.example.yaml).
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

## Moving an existing install into compose

An install made from `app/docker-compose.yml` with a `config.yaml` can move its settings into `.env`:

```bash
cd app
docker compose exec api python -m tealeaves config env
```

This prints a `TEALEAVES__*` line for each setting that differs from its default: from `config.yaml`, the
Settings page and the environment. Secrets are files and never config keys, so none is printed. Paste the
lines into `.env`.

- Settings in `.env` reach `app/docker-compose.yml` too, so you can keep that file and delete `config.yaml`.
- To move to the release's `compose.yaml` instead (the [first steps](#from-an-empty-folder-to-a-running-app)
  download it), copy each file in `app/secrets/` into the new `secrets/` folder before the first start. The `keys`
  service then uses them instead of making new ones. This includes `pseudonym.key`, `session.key`,
  `postgres_password` and the admin password.
- The new stack starts with its own empty database, so restore your newest backup into it, as
  [backups](../guides/backups.md#on-a-new-server) describes.

A value saved on the Settings page stays in the database. A line in `.env` for the same key wins over it, and the
Settings page shows that key as set in the environment.

## Updating

1. **Read the [release notes](../../CHANGELOG.md)** of every version since yours. They say when a release changes the
   compose file, removes data, or needs a step of its own.
2. **Take a backup:** `docker compose exec backup tealeaves-backup.sh once`.
3. **Get the new `compose.yaml`**, as in [step 1](#from-an-empty-folder-to-a-running-app). Each release carries its own,
   with that version as the default `TEALEAVES_TAG`. Keep your `.env`, and remove `TEALEAVES_TAG` from it if you set it.
   If you changed `compose.yaml`, set `TEALEAVES_TAG` in `.env` to the new version instead, and make any change the
   release notes name in yours.
4. **Pull and start**, with the profiles you use:

   ```bash
   docker compose --profile ollama pull
   docker compose --profile ollama up -d
   ```

5. **Open Status.** It says when a setting needs a look and shows the worker carrying on.
6. **Remove the old images** once all is well. `docker image ls` lists them; `docker image rm` with the old tag removes
   one. `docker image prune -a` is quicker, but deletes every image on the machine that no container uses.

Going back to an older version isn't supported once the new one has started, because it changes the database when it
starts. To go back, restore the backup from step 2 into the older version.

## Checking where an image came from

To check that an image was built by this repository's workflow from the tagged commit, before you run it, use the GitHub
CLI on any computer:

```bash
gh attestation verify oci://ghcr.io/alphyriver/tealeaves/app:X.Y.Z -R alphyriver/tealeaves
```

The same works for `app-gpu` and `app-postgres`, and for a pre-release tag. GitHub's docs suggest running
`docker login ghcr.io` first if it can't read the image. It checks the build provenance that the release workflow signed
and pushed beside the image, and prints the workflow and commit it names. Images built after 0.8.0-rc.1 have one.
