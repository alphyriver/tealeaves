# Building from source

Build the images yourself to run a change of your own. To use tealeaves as it is released, you don't need this page:
[installing with Docker Compose](../install/install.md) downloads the images.

Everything is as in a normal install, `.env` and `secrets/` included. One more file, `docker/docker-compose.build.yml`,
builds the images from your checkout instead of downloading them.

## What you need

The same as [any install](../install/requirements.md), with git, and more disk for the builds. The first build
downloads PyTorch for CUDA 13.2, about 3 GB.

## From a checkout to a running app

1. Get the code and go to the `docker` folder:
    ```bash
    git clone https://github.com/kissahq/tealeaves.git
    cd tealeaves/docker
    cp example.env .env
    ```
2. In `.env`, add the line that makes Compose read both files, so the commands in the other guides work as they are
    written:
    ```bash
    COMPOSE_FILE=docker-compose.yml:docker-compose.build.yml
    ```
    The rest of `.env` is as in [any install](../install/settings.md).
3. Build and start:
    ```bash
    TEALEAVES_COMMIT=$(git rev-parse HEAD) docker compose build   # records the commit on every analysis run
    docker compose up -d
    ```
    `obs` in `COMPOSE_PROFILES` starts a VictoriaMetrics and also a Grafana with the [dashboards](../guides/dashboards.md),
    which are in the checkout. To send them the figures, set
    `TEALEAVES__METRICS__VICTORIAMETRICS_URL=http://victoriametrics:8428` in `.env`.
4. Sign in, as in the last step of [installing](../install/install.md).

After changing the code, run step 3 again. [Development](development.md) has the tests, and how to run the web app on the
demo data.

## Running a changed version for others

tealeaves is under the GNU AGPL, version 3 or later: if you offer a changed version to others, over a network too, you share
its source with them. The foot of the Status page links the source of the version that is running. Point that link at your
source, with `SOURCE_URL` in
[`shared.py` on GitHub](https://github.com/kissahq/tealeaves/blob/main/app/tealeaves/api/pages/shared.py). Each image keeps the
licence and the notices of what it uses in `/usr/share/licenses/tealeaves/`.
