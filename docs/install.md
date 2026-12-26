<picture>
  <source media="(prefers-color-scheme: dark)" srcset="logo/tealeaves-dark.svg">
  <img src="logo/tealeaves-light.svg" alt="tealeaves" height="48">
</picture>

# Installing with Docker Compose

This guide sets up tealeaves from the released images, starting in an empty folder. It needs no copy of the
repository and no build. Everything is configured in two files: `compose.yaml` and `.env`. A few secrets go in a
`secrets` folder. Because the whole install lives in those files, it can be kept in git (without the secrets) and
deployed the same way every time.

To try tealeaves on invented data first, use the [demo](../README.md#try-it-with-demo-data). To build the images
yourself and change the code, use [`app/README.md`](../app/README.md).

## What you need

- Docker Engine 26 or later, with Compose 2.30 or later (`docker compose version`). The compose file mounts single
  files out of a volume, and older versions can't do that.
- For the worker, an NVIDIA GPU (GTX 16 or RTX 20 series, or newer) with driver 580 or later and the NVIDIA container toolkit, registered with Docker as the `nvidia` runtime. The
  worker uses it for the mood model, and the bundled Ollama uses it for the local language models.
  [`app/README.md`](../app/README.md#setup-on-the-home-server) shows how to check this. If you have no GPU, set
  `WORKER_RUNTIME=runc` and `TEALEAVES__ANALYSIS__CLASSIFIER__BACKEND=lexicon`; mood scores are then rougher. The
  language models then need [another place to run](#without-an-nvidia-gpu).
- Disk space for the images (about 3 GB for the worker's) and for the models.

## From an empty folder to a running app

1. Get the two files of the latest release. They need 0.12.0 or later: until that is on the
   [releases page](https://github.com/alphyriver/tealeaves/releases/latest), the downloads below answer 404, and
   you can try the [demo](../README.md#try-it-with-demo-data) instead.

   ```bash
   mkdir tealeaves && cd tealeaves
   curl -fsSLo compose.yaml https://github.com/alphyriver/tealeaves/releases/latest/download/compose.yaml
   curl -fsSLo .env https://github.com/alphyriver/tealeaves/releases/latest/download/example.env
   ```

   They are `compose.example.yaml` and `.env.example` as they were at that release, so they fit its images. Don't
   take them from `main`, which can be ahead of the released images.

2. Edit `.env`. Every line is optional, and each one is explained in the file. Most installs set these:
   - `TZ` and `TEALEAVES__TIMEZONE`, your time zone, such as `Europe/Berlin`. The first sets when the nightly
     backup runs, and the second sets the time zone every date and week is counted in.
   - Where the models run. With no changes, the bundled Ollama is used. For a model server of your own, set the
     `LLM_*` lines and `TEALEAVES__LLM__MODEL_SERVER__*`. See [Where the models run](#where-the-models-run).
   - `TEALEAVES__METRICS__VICTORIAMETRICS_URL`, if you already run VictoriaMetrics. Otherwise, start the `obs`
     profile in step 4.

3. Put in `secrets/` the secrets that come from elsewhere, one file each. Each one is needed only for what it
   names:

   | File | What it is |
   | --- | --- |
   | `telegram_api_id`, `telegram_api_hash` | The Telegram app's id and hash from <https://my.telegram.org>, for the nightly pull |
   | `backup_age_recipient` | The public key that nightly backups are encrypted to ([backups](backups.md)) |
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

   Add `--profile obs` to also start a VictoriaMetrics of its own. Grafana isn't part of this file. Use your
   own, as [`app/README.md`](../app/README.md#setup-on-the-home-server) describes, pointed at Postgres on
   `127.0.0.1:5433`, or run `app/docker-compose.yml --profile obs` from the repository.

5. Sign in. Open <http://127.0.0.1:8080> and sign in as `admin` with the password this prints:

   ```bash
   docker compose exec api cat /run/secrets/tealeaves/admin_password
   ```

   To reach the web app from other machines, set `API_BIND` in `.env` to the server's LAN address. Put an HTTPS
   reverse proxy in front of it. [Signing in](../app/README.md#signing-in) covers single sign-on.

6. Back up `pseudonym.key`. It is made on the first start. Without it, the pseudonymised data in the database
   can't be read, so keep a copy apart from the database backups, for example in your password manager:

   ```bash
   docker compose exec api cat /run/secrets/tealeaves/pseudonym.key
   ```

   To restore it on a new server, put the copy in `secrets/pseudonym.key` before the first start. The same works
   for any other secret tealeaves makes.

To import chats, use the Import page in the web app. You can also copy an export into the data volume:
`docker compose cp result.json importer:/data/inbox/`.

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
- Values are read as YAML: `true`, `4`, `[sg]`, `{local-reader: my-reader}`. A key whose value is text keeps
  exactly what you wrote, so `TEALEAVES__IMPORT__SCHEDULE=0 3 * * *` needs no quotes.
- A key set in the environment wins over the Settings page and over `config.yaml`. The Settings page shows it as
  set in the server's environment and can't change it.
- Every key and its name are listed in [What 1.x keeps stable](stability.md#config-keys), and what each one does
  is in [`config.example.yaml`](../app/config/config.example.yaml).
- If a name matches no key, is retired, or has a value the key can't take, the log and the Status page say so.

Single sign-on keeps the names it already had: `TEALEAVES_OIDC_ISSUER`, `TEALEAVES_OIDC_CLIENT_ID` and the
others in [Signing in](../app/README.md#signing-in). Its client secret goes in `secrets/oidc_client_secret`.

`.env` also holds the stack's own settings: the release (`TEALEAVES_TAG`), addresses and ports (`API_BIND`,
`API_PUBLISH_PORT`), the backup folder, time and number of copies (`BACKUP_DIR`, `BACKUP_AT`, `BACKUP_KEEP_DAILY`,
`BACKUP_KEEP_WEEKLY`) and the model server (`LLM_*`). Their names never clash with what the app reads.

## Where the models run

LiteLLM, the model gateway, is configured inside `compose.yaml`. It offers the four names the app asks for
(`local-reader`, `local-reader-alt`, `local-embed` and `outside-reader`), and the `LLM_*` lines in `.env` say
where each one runs. With none set, they run on the bundled Ollama.

For a model server of your own with an OpenAI-compatible API, such as llama.cpp's llama-server or vLLM:

```bash
LLM_API_BASE=http://192.168.1.20:8080/v1
LLM_READER=openai/qwen2.5-14b-instruct
LLM_READER_ALT=openai/qwen3-14b
LLM_EMBED=openai/bge-m3
TEALEAVES__LLM__MODEL_SERVER__KIND=openai
TEALEAVES__LLM__MODEL_SERVER__URL=http://192.168.1.20:8080
```

The embedding model must give 1024-dimension vectors. [Your own model server](../app/README.md#your-own-model-server)
has the rest, such as context length and embeddings.

### Without an NVIDIA GPU

Use a model server on another machine that has a GPU, with the lines above, and leave the `ollama` profile off.

The bundled Ollama can also run on the processor: set `OLLAMA_RUNTIME=runc`. Expect it to be slow. Models of the
default size (14B) were [measured](https://github.com/geerlingguy/ai-benchmarks) writing 1 to 11 tokens a second on
processors, depending on the machine, so one summary can take minutes, and reading a long conversation takes more. A
request that takes over 10 minutes is stopped. A job that this happens to three times fails and the others go on, so a
long conversation may never get a summary.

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
  [backups](backups.md) describes.

A value saved on the Settings page stays in the database. A line in `.env` for the same key wins over it, and the
Settings page shows that key as set in the environment.

## Updating

Each release carries its own `compose.yaml`, with that version as the default `TEALEAVES_TAG`. To update, download
it again as in step 1; keep your `.env`, and remove `TEALEAVES_TAG` from it if you set it. Then run:

```bash
docker compose pull && docker compose up -d
```

If you changed `compose.yaml`, set `TEALEAVES_TAG` in `.env` to the new version instead. The release notes say when a
release changes the compose file itself, and you then need to make the same change in yours.
