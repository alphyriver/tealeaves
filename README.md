<h1>
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/logo/tealeaves-dark.svg">
  <img src="docs/logo/tealeaves-light.svg" alt="tealeaves" height="84">
</picture>
</h1>

tealeaves is a self-hosted app for studying your own chat history: who you talk to, how, and how that changes over time. You run it on your own server. It imports your chat exports, works out conversation statistics, has a local language model write summaries and ratings, and shows the results in a web app and Grafana dashboards. Message text stays on your server.

It is early, pre-1.0 software. Every result records the model, prompt and run that made it, so it can be checked. It reads Telegram today. WhatsApp and Instagram exports are planned (see [Roadmap](#roadmap)).

## Install

You need a machine with Docker and Compose. No graphics card is needed to start.

1. **Make a folder and download two files** from the [latest release](https://github.com/kissahq/tealeaves/releases/latest):

   ```bash
   mkdir tealeaves && cd tealeaves
   curl -fsSLo docker-compose.yml https://github.com/kissahq/tealeaves/releases/latest/download/compose.yaml
   curl -fsSLo .env https://github.com/kissahq/tealeaves/releases/latest/download/example.env
   ```

2. **Set two things in `.env`**: `ADMIN_PASSWORD`, the password you will sign in with, and your time zone.

3. **Start it:**

   ```bash
   docker compose up -d
   ```

4. **Open <http://127.0.0.1:8080>** and sign in as `admin`.

5. **Get a language model**, if you want summaries, ratings and answers to questions. Everything that is counted works without one.
   Put `COMPOSE_PROFILES=ollama` in `.env`, and `GPU=nvidia` too if the machine has an NVIDIA card, then run
   `docker compose up -d` again. Its two models, about 10 GB, download by themselves, and Status shows how far they are. To
   download them yourself:

   ```bash
   docker compose exec ollama ollama pull qwen2.5:14b
   docker compose exec ollama ollama pull bge-m3
   ```

   On [a model server of your own](docs/install/setups.md#your-own-model-server), put the models there first. While one is
   missing, Overview and Status say which, and its jobs wait and then start by themselves.

[Installing](docs/install/install.md) says what you should see after each step, and [first steps](docs/install/first-steps.md) imports your chats. [Local models](docs/install/local-models.md) says which machine a model needs. These steps are for release 0.13.0 and later.

## Try it with demo data

The demo runs the web app on invented data. It is one file, needs only Docker with Compose, and downloads about 500 MB:

```bash
curl -fsSLO https://github.com/kissahq/tealeaves/releases/latest/download/docker-compose.demo.yml
docker compose -f docker-compose.demo.yml up -d
```

Then open <http://127.0.0.1:8080> and sign in as `admin`, with the password `tealeaves-demo`. [Try the demo](docs/install/demo.md) says what you can see, and how to stop and remove it.

## Docs

**[tealeaves.pages.dev](https://tealeaves.pages.dev/)** has all the docs for the newest release, with menus and a search. The same pages are here on GitHub:

- [Install](docs/README.md#install): requirements, the first start, settings, local models, updating
- [Guides](docs/README.md#guides): importing, signing in, a reverse proxy, backups, AI clients, troubleshooting
- [Reference](docs/README.md#reference): privacy, the threat model, every metric, what stays stable
- [Developer](docs/README.md#developer): architecture, building from source, tests, releasing

## What it does

1. **Imports your history.** Export your Telegram history from Telegram Desktop (JSON or HTML, or the export's zip) and upload it on the Import page or drop it in the inbox folder. Importing the same export again adds nothing; a newer one adds only new and edited messages. An optional nightly pull through Telegram's own API is off until you log in. Channels, bots and groups over 50 members are skipped.
2. **Counts.** Messages are split into conversations, scored for mood, and counted per person and over your whole history: activity and rhythm, balance and responsiveness, tone. Each count says how far research supports it ([metrics reference](docs/reference/metrics-reference.md)).
3. **Reads with a local model.** For the 10 to 20 people you choose to track, and for yourself, a model on your own hardware writes conversation summaries, topics, follow-ups (what one of you still has to do) and ratings of communication style, each with the quotes behind it and the model's own confidence. The model runs in the bundled Ollama or in any OpenAI-compatible server you already have (llama.cpp, vLLM).
4. **Shows it.** The web app has a page for each person, your chats, life events, the reviewing model's checks of the local model, privacy and settings. Six Grafana dashboards chart the numbers over time.
5. **Answers AI clients, pseudonymised.** An optional MCP server lets an AI client ask about people, metrics and follow-ups. Every answer has names and identifiers replaced, and every call is logged.
6. **Keeps a record.** Every count and every model job is saved as an analysis run with the code version, models, prompt versions and settings that made it. You can pin a run as a baseline and check a later run against it.

## Privacy

- **Your messages are kept on your server.** Only the code there and a model on your own network read them as written, real names included. There is no telemetry.
- **Outside models only ever see pseudonymised text.** Names, phone and ID numbers, addresses, places and organisations are replaced with tokens before anything leaves. Sending analysis work to an outside model is off for every job until you turn it on; by default the first payload of each kind waits for your approval, and every payload that leaves is listed on the Requests page. If you point your own model at an address outside your network, it gets such text too, [without that switch, approval or list](docs/reference/privacy.md#how-pseudonymising-works).
- **Grafana can't read text from your chats.** Its database role reads only views of numbers, counts, labels and people's names: no messages, summaries, topics, follow-ups or quotes.
- **You can forget someone completely**, and their messages are kept out of later imports.
- **No guesses about sensitive matters.** The model's prompts tell it never to guess at anyone's health, sexuality, religion or politics, and nothing it writes is diagnostic.

How each of these works, and where it still depends on you: [privacy and anonymisation](docs/reference/privacy.md) and the [threat model](docs/reference/threat-model.md).

## Status

Pre-1.0 and Telegram only. Each release is listed in the [release notes](CHANGELOG.md), and the [versioning policy](docs/reference/stability.md#what-each-kind-of-release-may-change) says what an update may change. Summary and rating quality depend on the model you run. Every reading of a person comes from a model: your own local model, with a reviewing model as a second rater through the MCP server. The app doesn't ask you for ratings. The Checks page shows how far each metric is checked, and two models agreeing shows they are consistent, not that they are right. The [metrics reference](docs/reference/metrics-reference.md#where-reading-people-from-chats-is-weak-evidence) says where reading people from chats is weak evidence.

## Roadmap

The roadmap lives in the [milestones](https://github.com/kissahq/tealeaves/milestones). Each one has a tracking issue that gives the order of the work and a decisions log.

| Milestone | What it brings | Plan |
|---|---|---|
| 0.7.0 (released) | Faster and just as accurate, with more metrics: run provenance and a regression check, a token budget, one model switch | [#5](https://github.com/kissahq/tealeaves/issues/5) |
| 0.8.0 (released) | The privacy gate and local analysis: a trained name-detection model, topic grouping, questions answered locally, backups, the Postgres upgrade | [#10](https://github.com/kissahq/tealeaves/issues/10) |
| 0.9.0 (released) | The reviewing model's labels and picks through the MCP work queue, the anonymiser fixes they needed, locked packages, fewer metrics pushes | [#14](https://github.com/kissahq/tealeaves/issues/14) |
| 0.10.0 (released) | The second round of metrics: emotions and word categories, a trained formality model, a check status for every metric with a reviewing model as a second rater, and the models' readings in place of your ratings. Then sign-in and hardening, MCP for outside clients, faster model jobs | [#125](https://github.com/kissahq/tealeaves/issues/125) |
| 0.11.0 (released) | Security: the security review and its fixes, dependency, image and secret scans in CI | [#166](https://github.com/kissahq/tealeaves/issues/166) |
| 0.12.0 (released) | Quality, efficiency and the 1.0 blockers: profile pictures, optional S3 storage, settings from the environment, the stability rules, the logo | [#167](https://github.com/kissahq/tealeaves/issues/167) |
| 0.13.0 | Conversations first: follow-ups and recent conversations lead Overview, Person and You, with saved follow-ups | [#297](https://github.com/kissahq/tealeaves/issues/297) |
| 0.14.0 | What the app centres on, decided from feedback on 0.13.0. Then the feature freeze | [#506](https://github.com/kissahq/tealeaves/issues/506) |
| 1.0.0 | The release checks: upgrade and restore tests, a seven-day trial, the docs | [#31](https://github.com/kissahq/tealeaves/issues/31) |
| 1.1.0 | More sources (WhatsApp, Instagram), a weekly review, one communication habit at a time | |
| Later | Voice notes and calls, the social graph, relationship tagging, social deduction game videos | |

What each release changed is in the [release notes](CHANGELOG.md).

## Development

The test suite needs Python 3.12 and a throwaway Postgres 19 with pgvector, the same image CI uses. It empties every table, so never point it at a database with real chats. The setup is in [`AGENTS.md`](AGENTS.md), with how work is planned and merged, and in [development](docs/developer/development.md).

Contributions are welcome: [contributing](CONTRIBUTING.md) says how a change gets in. Report a security problem [privately](SECURITY.md).

## Licence

Copyright 2026 the tealeaves authors. tealeaves is free software under the [GNU Affero General Public License](LICENSE), version 3 or, at your choice, any later version: you may use, change and share it, and if you offer a changed version to others, over a network too, you share its source with them. The word lists, font and models it uses have [licences of their own](THIRD_PARTY.md). Each image keeps both texts in `/usr/share/licenses/tealeaves/`, and the foot of the Status page links the source of the version that is running. If you run a changed version for others, point that link at your source (`SOURCE_URL` in [`shared.py`](app/tealeaves/api/pages/shared.py)).
