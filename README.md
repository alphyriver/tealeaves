<div align="center">

[![Licence: AGPL-3.0](https://img.shields.io/badge/licence-AGPL--3.0-5d8432?style=for-the-badge&labelColor=ececec&logoColor=000000&logo=gnu)](LICENSE)
[![Latest release](https://img.shields.io/github/v/release/kissahq/tealeaves?style=for-the-badge&labelColor=ececec&logoColor=000000&logo=github&label=release&color=8a5a2b)](https://github.com/kissahq/tealeaves/releases/latest)
[![Tests on main](https://img.shields.io/github/actions/workflow/status/kissahq/tealeaves/ci.yml?branch=main&event=push&style=for-the-badge&labelColor=ececec&logoColor=000000&logo=githubactions&label=tests)](https://github.com/kissahq/tealeaves/actions/workflows/ci.yml?query=branch%3Amain)

<h1>
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/logo/tealeaves-dark.svg">
  <img src="docs/logo/tealeaves-light.svg" alt="tealeaves" height="84">
</picture>
</h1>

A private journal for your Telegram conversations. Remember what you promised, revisit the exchange, and see how your communication changes over time.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/overview-dark.png">
  <img src="docs/assets/overview-light.png" alt="The Overview: follow-ups you keep, with one that may be done, and new suggestions, each with a link to its conversation" width="860">
</picture>

<table>
<tr valign="top">
<td width="33%">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/conversation-dark.png">
  <img src="docs/assets/conversation-light.png" alt="A conversation: its summary, then the messages it was written from" width="270">
</picture>

**The conversation behind it.** Every summary and follow-up links to the messages it came from.

</td>
<td width="33%">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/person-dark.png">
  <img src="docs/assets/person-light.png" alt="A person's page: a dot for each message by date and time of day, then bars that compare the two of you" width="270">
</picture>

**A person's page.** When you talk, and who writes, asks and starts more.

</td>
<td width="33%">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/status-dark.png">
  <img src="docs/assets/status-light.png" alt="The Status page: which parts are ready, and how far the reading of the chats is" width="270">
</picture>

**Status.** What is ready, and how far it is through your chats.

</td>
</tr>
</table>

The people and chats in these pictures are invented.

</div>

You run tealeaves on your own server. It reads Telegram today, and it is early, pre-1.0 software: the [versioning policy](docs/reference/stability.md#what-each-kind-of-release-may-change) says what an update may change.

> [!IMPORTANT]
> Set up [backups](docs/guides/backups.md), and keep a copy of `pseudonym.key` away from the server. Without that key, the stand-ins saved in the database can't be turned back into names.

[Docs](https://tealeaves.pages.dev/) ([on GitHub](docs/README.md)) · [Install](docs/install/install.md) · [Roadmap](https://github.com/kissahq/tealeaves/milestones) · [Release notes](https://github.com/kissahq/tealeaves/releases) · [Contributing](CONTRIBUTING.md) · [Security](SECURITY.md)

## Try it with demo data

The demo runs the web app on invented data. It is one file, needs only Docker with Compose, and downloads about 500 MB:

```bash
curl -fsSLO https://github.com/kissahq/tealeaves/releases/latest/download/docker-compose.demo.yml
docker compose -f docker-compose.demo.yml up -d
```

Then open <http://127.0.0.1:8080> and sign in as `admin`, with the password `tealeaves-demo`. [Try the demo](docs/install/demo.md) says what you can see, and how to stop and remove it.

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

## What it does

| | What you get | What it needs |
|---|---|---|
| **After an import** | Who you talk to, when, who starts, how fast each of you answers, and how that changes over the years | Nothing extra |
| **For the people you track** | Summaries of conversations, what you talk about, follow-ups (what one of you still has to do), and how each of you comes across, with the quotes behind it | A [language model](docs/install/local-models.md) on your own hardware. A graphics card makes it fast enough for a long history |
| **When you search** | Conversations with everyone, by their words or their meaning | Words: nothing. Meaning: a [small model](docs/install/setups.md#search-without-a-graphics-card), no graphics card |
| **When you ask** | Answers to questions about your chats, from their summaries | Both models |
| **In other apps** | [Grafana dashboards](docs/guides/dashboards.md), and an [MCP server](docs/guides/outside-models-and-mcp.md) that lets an AI client ask about your chats | Grafana, or an AI client |

Readings of a person come from a model and can be wrong. Each one shows its evidence, and the [metrics reference](docs/reference/metrics-reference.md#where-reading-people-from-chats-is-weak-evidence) says how far to trust it.

## Privacy

- **Your messages are kept on your server.** Only the code there and a model on your own network read them as written, unless you choose As written below. There is no telemetry.
- **If you connect an outside model or an AI client, text can leave.** Choose the [privacy level](docs/reference/how-names-are-replaced.md#when-text-has-to-wait):
    - **Careful** (default): names, numbers and places become stand-ins, which can miss one. Text leaves only while every privacy check passes.
    - **My own decision**: the same, also while the checks catch too few names.
    - **As written**: real names, numbers and messages.

    By default, an outside model's first request of each kind waits for approval, and everything that leaves is listed. Your own model at an address outside your network always gets stand-ins, [without approval or list](docs/reference/privacy.md#who-can-read-your-chats).
- **You can make tealeaves forget someone.** Their messages and what was made from them are deleted from the database, and hashes stay so that later imports can recognise them. It doesn't reach earlier backups, export files you uploaded, other people's messages that mention them, or what was already sent. [What stays](docs/reference/forgetting.md#what-neither-can-reach).
- **No guesses about sensitive matters.** For summaries and ratings, the model is told never to guess at anyone's health, sexuality, religion or politics. Word counts do include words about health and religion.

[Privacy](docs/reference/privacy.md) has the details, and the [threat model](docs/reference/threat-model.md) says what is left to you.

## Contributing and licence

Bug reports, ideas and pull requests are welcome: [contributing](CONTRIBUTING.md) says how, and everyone follows the [code of conduct](CODE_OF_CONDUCT.md). Report a security problem [privately](SECURITY.md).

Copyright 2026 the tealeaves authors. tealeaves is free software under the [GNU Affero General Public License](LICENSE), version 3 or later. The word lists, font and models it uses keep [their own licences](THIRD_PARTY.md). If you run a changed version for others, [link its source](docs/developer/build-from-source.md#running-a-changed-version-for-others).
