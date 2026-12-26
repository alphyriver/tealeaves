# What is in this folder

The tealeaves app and what is needed to build and run it from source. To install tealeaves, you don't need this folder: see
[installing with Docker Compose](../docs/install/install.md).

| Path | What it is |
|---|---|
| `tealeaves/` | The app: importer, worker, web app and MCP server in one Python package ([architecture](../docs/developer/architecture.md)) |
| `tests/`, `e2e/` | The tests, and the demo data, screenshots and browser checks ([development](../docs/developer/development.md)) |
| `docker-compose.yml` | The whole stack, built from this folder ([building from source](../docs/install/build-from-source.md)) |
| `quickstart/` | The [demo](../README.md#try-it-with-demo-data), on invented data |
| `config/config.example.yaml` | Every config key, explained |
| `litellm/` | Where the models run, for `docker-compose.yml` ([local models](../docs/install/local-models.md)) |
| `grafana/` | The dashboards and how Grafana finds them ([dashboards](../docs/guides/dashboards.md)) |
| `postgres/` | The database image and the nightly backup ([Postgres](../docs/install/postgres.md), [backups](../docs/guides/backups.md)) |
| `tools/` | Scripts for secrets, locked packages, releases and checks |
| `requirements/` | The locked packages the images and CI install |

All the docs are listed in [`docs/README.md`](../docs/README.md).
