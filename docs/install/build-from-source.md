# Building from source

Most installs don't need this page: [installing with Docker Compose](install.md) runs the released images from one
compose file and `.env`, with no copy of the repository. Build the images yourself to run a change of your own, or use
this setup to run the stack from a checkout, with Grafana in it.

It uses `app/docker-compose.yml`. Settings go in `config/config.yaml` (or `.env`, as `TEALEAVES__*` lines, which win over
it), secrets are files in `secrets/`, and every command below runs from the `app` folder.

## What you need

The same as [installing](install.md#what-you-need), but the worker needs an NVIDIA GPU here, with
[Docker set up to use it](local-models.md#the-bundled-ollama). The first build downloads PyTorch for CUDA 12.8, about
3 GB.

## From a checkout to a running app

1. Get the code, at a release or on `main`:
   ```bash
   git clone https://github.com/alphyriver/tealeaves.git
   cd tealeaves/app
   ```
2. Make the secrets and data folders:
   ```bash
   sudo bash tools/make_secrets.sh
   sudo mkdir -p data/inbox && sudo chown -R 10001:10001 data
   ```
   Back up `secrets/pseudonym.key` and `secrets/session.key` somewhere safe. Without them, the pseudonym table and the
   optional Telegram login can't be read. If your secrets come from a store that only allows letters, digits and
   underscores in file names, the app also finds `pseudonym_key` and `session_key` (this compose file mounts the dotted
   names).

   Each service mounts only the secret files it reads, one read-only file at a time, so the MCP server, for one, can't
   read the Telegram login key. Every file therefore has to exist: the script makes the ones you don't use yet as empty
   files, and an empty file counts as not set. Run it again after each update. It keeps the files you have and adds any
   that a new version mounts. Without that, `docker compose up` stops with "bind source path does not exist".
3. Make your config:
   ```bash
   cp config/config.example.yaml config/config.yaml
   ```
   Each key is explained in the file. Most installs set `timezone` (UTC until you do; every date, hour and week is
   counted in it), `me.display_name`, and `anonymiser.regions` if the anonymiser has
   [patterns for your country](../reference/privacy.md#patterns-for-a-country). The nightly backup runs at 02:30 in `TZ`,
   which is also UTC unless you set it in `.env`.
4. Build and start:
   ```bash
   TEALEAVES_COMMIT=$(git rev-parse HEAD) docker compose build   # records the commit on every analysis run
   docker compose --profile ollama up -d   # add --profile obs for a VictoriaMetrics and Grafana of its own
   docker compose exec ollama ollama pull qwen2.5:14b
   docker compose exec ollama ollama pull qwen3:14b
   docker compose exec ollama ollama pull bge-m3
   ```
   With [your own model server](local-models.md#with-appdocker-composeyml) instead, start without `--profile ollama` and
   skip the pulls.
5. Open <http://127.0.0.1:8080> and sign in as `admin` with the password in `secrets/admin_password`. To reach it from
   other machines, set `API_BIND` in `.env` and put it behind a [reverse proxy](../guides/reverse-proxy.md).

Then follow the [first steps](install.md#first-steps). An export can also go straight into `data/inbox/`.

## Running a release from a checkout

The same compose file can run the released images, so nothing is built on the server. The images are public and need no
login.

```bash
cd tealeaves && git fetch --tags && git checkout vX.Y.Z   # the compose file and config example that match the images
cd app
cat >> .env <<'ENV'
TEALEAVES_IMAGE=ghcr.io/alphyriver/tealeaves/app
TEALEAVES_TAG=X.Y.Z
ENV
sudo bash tools/make_secrets.sh
docker compose pull
docker compose --profile ollama up -d --no-build
```

`.env` is ignored by git, so the setting stays when you update. To move to a newer release, read its
[release notes](../../CHANGELOG.md), take a [backup](../guides/backups.md), check out its tag, change `TEALEAVES_TAG`, and
run the last three commands again. Leave both variables out to build the images yourself.
