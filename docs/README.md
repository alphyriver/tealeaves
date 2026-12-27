# tealeaves docs

New here? Try the [demo](install/demo.md), then follow [installing](install/install.md) from an empty
folder to your first imported chats. The guides cover the rest, one at a time.

## Install

| Page | What it covers |
|---|---|
| [Requirements](install/requirements.md) | What the machine needs |
| [Try the demo](install/demo.md) | The web app on invented data: start it, sign in, stop it, remove it |
| [Three ways to set up](install/setups.md) | Counts only, your own model server, or the bundled Ollama: what each needs and does |
| [Installing with Docker Compose](install/install.md) | Four steps from an empty folder to the sign-in page |
| [First steps](install/first-steps.md) | Importing your first chats, who to track, turning on backups |
| [Settings and keys](install/settings.md) | Every line in `.env`, and keeping the install in git |
| [Updating](install/updating.md) | Moving to a new release, and checking where an image came from |
| [Local models](install/local-models.md) | The bundled Ollama, your own model server, running without a GPU, comparing models, speed |
| [Switching a model](install/switching-models.md) | What another reading or search model changes, how long it takes, going back |
| [An older install](install/older-installs.md) | Updating or moving one that uses `app/docker-compose.yml` |
| [Postgres](install/postgres.md) | The database image, coming from tealeaves 0.6.0 or older, rebuilding text indexes |

## Guides

| Page | What it covers |
|---|---|
| [Importing your chats](guides/importing.md) | Telegram exports, the nightly pull, who to track, forgetting someone |
| [Signing in](guides/signing-in.md) | The built-in admin, single sign-on, getting back in |
| [Behind a reverse proxy](guides/reverse-proxy.md) | HTTPS with nginx, Caddy or Traefik, for the web app and the MCP server |
| [Backups](guides/backups.md) | The nightly encrypted backup, restoring, a new server, keeping the keys |
| [Dashboards](guides/dashboards.md) | Grafana and VictoriaMetrics, in the stack or your own |
| [The name-detection model](guides/name-model.md) | Training and measuring the model that finds names before anything leaves |
| [Outside models and AI clients](guides/outside-models-and-mcp.md) | Sending jobs to an outside model, connecting an app over MCP, checks by a reviewing model |
| [Findings, run exports and notebooks](guides/run-exports-and-notebooks.md) | Getting the numbers out, and the report notebooks |
| [Troubleshooting](guides/troubleshooting.md) | What you see, why, and what to do |

## Reference

| Page | What it covers |
|---|---|
| [Privacy and anonymisation](reference/privacy.md) | A summary, every outside connection, what can leave the server and how, and what Forget and Delete remove |
| [Threat model](reference/threat-model.md) | What tealeaves protects, from whom, what is left to you, replacing secrets |
| [Every setting](reference/settings.md) | What each setting does, its default, and what a change makes again |
| [Metrics reference](reference/metrics-reference.md) | Every metric and rating, the research behind it, how far to trust it |
| [Versions, and what 1.x keeps stable](reference/stability.md) | What a major, minor and patch release may change; config keys, migrations and MCP tools, and how one is retired |
| [Release notes on GitHub](https://github.com/kissahq/tealeaves/releases) | What each release changed, and what to do before and after you update |

## Developer

| Page | What it covers |
|---|---|
| [Architecture](developer/architecture.md) | How the containers, the code and the data fit together |
| [Building from source](developer/build-from-source.md) | Running tealeaves from a checkout, with images you build |
| [Development](developer/development.md) | Setup, tests, screenshots, and how the docs are sorted |
| [Releasing](developer/releasing.md) | How versions, images and releases are made |
| [Logo](logo/README.md) | The logo files and their colours |
| [History](developer/history/README.md) | The first plans and design documents, no longer current |

## Where a page moved

The pages were sorted into folders in 0.13.0. Older versions still name the old paths on their pages and in their logs.

| Old path | Now |
|---|---|
| `docs/install.md` | [install/install.md](install/install.md), and the other pages in [install](#install) |
| `docs/postgres.md`, `docs/upgrading-postgres.md` | [install/postgres.md](install/postgres.md) |
| `docs/backups.md` | [guides/backups.md](guides/backups.md) |
| `docs/metrics-reference.md` | [reference/metrics-reference.md](reference/metrics-reference.md) |
| `docs/privacy.md` | [reference/privacy.md](reference/privacy.md) |
| `docs/stability.md` | [reference/stability.md](reference/stability.md) |
| `docs/threat-model.md` | [reference/threat-model.md](reference/threat-model.md) |
| `docs/architecture.md` | [developer/architecture.md](developer/architecture.md) |
| `docs/releasing.md` | [developer/releasing.md](developer/releasing.md). Running a release is in [installing](install/install.md), or in [an older install](install/older-installs.md) |
| `docs/stock-take.md`, `docs/CHANGELOG.md`, `docs/2026-12-18_*.md` | [developer/history](developer/history/README.md) |
| `app/README.md`: setup, your own model server | [developer/build-from-source.md](developer/build-from-source.md), [install/local-models.md](install/local-models.md) |
| `app/README.md`: signing in, importing, the name model, MCP, exports | the [guides](#guides) |
| `app/README.md`: development | [developer/development.md](developer/development.md) |
