<h1>
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/logo/tealeaves-dark.svg">
  <img src="docs/logo/tealeaves-light.svg" alt="tealeaves" height="84">
</picture>
</h1>

tealeaves is a self-hosted app for studying your own chat history: who you talk to, how, and how that changes over time. You run it on your own server. It imports your chat exports, works out conversation statistics, has a local language model write summaries and ratings, and shows the results in a web app and Grafana dashboards. Message text stays on your server.

It is early, pre-1.0 software. Every result records the model, prompt and run that made it, so it can be checked. It reads Telegram today. WhatsApp and Instagram exports are planned (see [Roadmap](#roadmap)).

## Try it with demo data

The quick start runs the web app on invented demo data, so you can look around before setting anything up. It needs only Docker with Compose: no GPU, no model server and no chats of your own.

```bash
git clone https://github.com/alphyriver/tealeaves.git
cd tealeaves/app/quickstart
cp .env.example .env              # then set POSTGRES_PASSWORD in .env to any value
docker compose up -d --build      # the first build takes a few minutes
```

Then open <http://127.0.0.1:8080> and sign in as `admin`, with the password that `docker compose exec web cat /data/secrets/admin_password` prints. Three people are tracked, with summaries, topics, open loops, the models' readings of each person, life events, Claude's checks and analysis runs to look at. Everyone in the demo is invented.

The demo shows what is already in its database: the worker, the local model and the importer don't run, so nothing new gets imported or analysed, and the Status page shows the worker's steps as unfinished. It is its own Compose project with its own database, so it can't touch a real install. `docker compose down` stops it and keeps the demo data; `docker compose down -v` deletes it. More in [`app/quickstart/compose.yaml`](app/quickstart/compose.yaml).

## What it does

1. **Imports your history.** Export your Telegram history from Telegram Desktop (JSON or HTML, or the export's zip) and upload it on the Import page or drop it in the inbox folder. Importing the same export again adds nothing; a newer one adds only new and edited messages. An optional nightly pull through Telegram's own API is off until you log in. Channels, bots and groups over 50 members are skipped.
2. **Counts.** Messages are split into conversations, scored for mood, and counted per person and over your whole history: activity and rhythm, balance and responsiveness, tone. Each count says how far research supports it ([metrics reference](docs/metrics-reference.md)).
3. **Reads with a local model.** For the 10 to 20 people you choose to track, and for yourself, a model on your own hardware writes conversation summaries, topics, open loops (things someone said they would do) and ratings of communication style, each with the quotes behind it and a confidence. The model runs in the bundled Ollama or in any OpenAI-compatible server you already have (llama.cpp, vLLM).
4. **Shows it.** The web app has a page for each person, your chats, life events, the reviewing model's checks of the local model, privacy and settings. Six Grafana dashboards chart the numbers over time.
5. **Answers AI clients, pseudonymised.** An optional MCP server lets an AI client ask about people, metrics and open loops. Every answer has names and identifiers replaced, and every call is logged.
6. **Keeps a record.** Every count and every model job is saved as an analysis run with the code version, models, prompt versions and settings that made it. You can pin a run as a baseline and check a later run against it.

## Privacy

- **Your messages stay on your server.** Only the code there and the local model you run read them as written, real names included. There is no telemetry.
- **Outside models only ever see pseudonymised text.** Names, phone and ID numbers, addresses, places and organisations are replaced with tokens before anything leaves. Sending analysis work to an outside model is off for every job until you turn it on; by default the first payload of each kind waits for your approval, and every payload that leaves is listed on the Requests page.
- **Grafana can't read text from your chats.** Its database role reads only views of numbers, counts, labels and people's names: no messages, summaries, topics, open loops or quotes.
- **You can forget someone completely**, and their messages are kept out of later imports.
- **No guesses about sensitive matters.** The model's prompts tell it never to guess at anyone's health, sexuality, religion or politics, and nothing it writes is diagnostic.

How each of these works, and where it still depends on you: [privacy and anonymisation](docs/privacy.md) and the [threat model](docs/threat-model.md).

## Running it on your own chats

You need:

- A server with Docker and Compose.
- An NVIDIA GPU with the NVIDIA container toolkit, registered with Docker as the `nvidia` runtime, driver 580 or later. PyTorch's builds run on cards from the GTX 16 and RTX 20 series on. The worker uses it for the mood model, and the bundled Ollama for the local language models. With a model server of your own, Ollama can stay off, but the worker still needs the GPU.
- Disk for the images (the worker's first build downloads PyTorch for CUDA 13.2, about 3 GB) and for the models (two readers of about 14B parameters and an embedding model).

The short version, from the `app` folder:

```bash
cd app
sudo bash tools/make_secrets.sh                      # random secrets in ./secrets; back up pseudonym.key and session.key
sudo mkdir -p data/inbox && sudo chown -R 10001:10001 data
cp config/config.example.yaml config/config.yaml     # set your name and time zone
TEALEAVES_COMMIT=$(git rev-parse HEAD) docker compose build   # each analysis run records this commit
docker compose --profile ollama up -d                # add --profile obs for a VictoriaMetrics and Grafana of its own
docker compose exec ollama ollama pull qwen2.5:14b
docker compose exec ollama ollama pull qwen3:14b
docker compose exec ollama ollama pull bge-m3
```

Then drop your Telegram export into `app/data/inbox/`, open <http://127.0.0.1:8080> and choose who to track.

To run the released images from a single compose file and `.env` instead, with every setting set there, follow [installing with Docker Compose](docs/install.md).

The full guide, with your own model server, your own Grafana, the sign-in proxy in front of the web app, connecting an AI client through MCP and the Telegram pull, is [`app/README.md`](app/README.md). To run a released image instead of building, see [running a release](docs/releasing.md#running-a-release-on-the-server).

## Status

Pre-1.0 and Telegram only. Each release is listed in the [release notes](CHANGELOG.md). Summary and rating quality depend on the model you run. Every reading of a person comes from a model: your own local model, with a reviewing model as a second rater through the MCP server. The app doesn't ask you for ratings. The Checks page shows how far each metric is checked, and two models agreeing shows they are consistent, not that they are right. The [metrics reference](docs/metrics-reference.md#where-reading-people-from-chats-is-weak-evidence) says where reading people from chats is weak evidence. What is built, missing and untested is in the [stock-take](docs/stock-take.md).

## Docs

| Doc | What it covers |
|---|---|
| [Installing with Docker Compose](docs/install.md) | The released images from one compose file and `.env`: secrets, settings from the environment, moving an install |
| [Setup guide](app/README.md) | Installing on a server, importing, the local model, outside models and MCP, development and tests |
| [Architecture](docs/architecture.md) | How the containers and data fit together |
| [Metrics reference](docs/metrics-reference.md) | Every metric and rating, the research behind it, and how far to trust it |
| [Privacy and anonymisation](docs/privacy.md) | What can leave the server and how |
| [Threat model](docs/threat-model.md) | What tealeaves protects, from whom, how, what is left to you, and rotating secrets |
| [Stock-take](docs/stock-take.md) | What's built, what's missing, what's untested |
| [What 1.x keeps stable](docs/stability.md) | The config keys, migrations and MCP tools 1.x keeps, and how one is retired |
| [Releasing](docs/releasing.md) | How versions, images and GitHub releases are made, and how to run a released image |
| [Postgres](docs/postgres.md) | The database image, coming from tealeaves 0.6.0 or older, and rebuilding text indexes |
| [Release notes](CHANGELOG.md) | What each release changed |
| [Design changelog](docs/CHANGELOG.md) | Dated history of the design docs |

Dated snapshots of the design doc and draft architecture are in `docs/` too.

## Roadmap

The roadmap lives in the [milestones](https://github.com/alphyriver/tealeaves/milestones). Each one has a tracking issue that gives the order of the work and a decisions log.

| Milestone | What it brings | Plan |
|---|---|---|
| 0.7.0 (released) | Faster and just as accurate, with more metrics: run provenance and a regression check, a token budget, one model switch | [#5](https://github.com/alphyriver/tealeaves/issues/5) |
| 0.8.0 (released) | The privacy gate and local analysis: a trained name-detection model, topic grouping, questions answered locally, backups, the Postgres upgrade | [#10](https://github.com/alphyriver/tealeaves/issues/10) |
| 0.9.0 (released) | The reviewing model's labels and picks through the MCP work queue, the anonymiser fixes they needed, locked packages, fewer metrics pushes | [#14](https://github.com/alphyriver/tealeaves/issues/14) |
| 0.10.0 (released) | The second round of metrics: emotions and word categories, a trained formality model, a check status for every metric with a reviewing model as a second rater, and the models' readings in place of your ratings. Then sign-in and hardening, MCP for outside clients, faster model jobs | [#125](https://github.com/alphyriver/tealeaves/issues/125) |
| 0.11.0 (released) | Security: the security review and its fixes, dependency, image and secret scans in CI | [#166](https://github.com/alphyriver/tealeaves/issues/166) |
| 0.12.0 | Quality, efficiency and the 1.0 blockers: profile pictures, optional S3 storage, settings from the environment, the stability rules, the logo | [#167](https://github.com/alphyriver/tealeaves/issues/167) |
| 0.13.0 | Conversations first: follow-ups and recent conversations lead Overview, Person and You, with saved follow-ups. Then the feature freeze | [#297](https://github.com/alphyriver/tealeaves/issues/297) |
| 1.0.0 | The release checks: upgrade and restore tests, a seven-day trial, the docs | [#31](https://github.com/alphyriver/tealeaves/issues/31) |
| 1.1.0 | More sources (WhatsApp, Instagram), a weekly review, one communication habit at a time | |
| Later | Voice notes and calls, the social graph, relationship tagging, social deduction game videos | |

What each release changed is in the [release notes](CHANGELOG.md).

## Development

The test suite needs Python 3.12 and a throwaway Postgres 19 with pgvector, the same image CI uses. It empties every table, so never point it at a database with real chats. The setup is in [`CLAUDE.md`](CLAUDE.md), with how work is planned and merged, and under Development in [`app/README.md`](app/README.md#development).
