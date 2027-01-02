# tealeaves docs

tealeaves is a private journal of your Telegram conversations, on your own server. It shows who you talk to and how that changes,
and you can note what is still open. With a language model, it also writes summaries and suggests follow-ups.

**Three ways in:**

- **Look around first:** the [demo](install/demo.md) runs on invented data, with nothing to set up.
- **Set it up now:** the [quick start](index.md) goes from an empty folder to your first imported chat.
- **Find a page:** the lists below have all of them, and [questions and help](help.md) has short answers.

## Start

| Page | What it covers |
|---|---|
| [Quick start](index.md) | One path from an empty folder to your first imported chat |
| [First steps](install/first-steps.md) | The key to keep, turning on backups, importing your chats, who to track |
| [Questions and help](help.md) | Short answers to common questions, and where to go when something doesn't work |
| [Try the demo](install/demo.md) | The web app on invented data: start it, sign in, stop it, remove it |

## Using tealeaves

| Page | What it covers |
|---|---|
| [Overview and follow-ups](using/overview-and-follow-ups.md) | What needs your attention, and keeping, closing or snoozing it |
| [Conversations](using/conversations.md) | Reading the messages behind a summary or a follow-up |
| [A person's page](using/person.md) | Your contact with one person, choosing who to track, merging and forgetting |
| [You](using/you.md) | How you write to each person, and how you come across |
| [Search](using/search.md) | Finding a conversation by its words or its meaning, a person or a chat |
| [Ask](using/ask.md) | Questions about your chats, answered from their summaries |
| [Findings and checks](using/findings-and-checks.md) | How each reading was made and tested, and noting what you expect first |
| [Importing your chats](guides/importing.md) | Telegram exports, the nightly pull, who to track, forgetting someone |
| [Outside models and AI clients](guides/outside-models-and-mcp.md) | Sending jobs to an outside model, connecting an app over MCP, checks by a reviewing model |
| [Findings, run exports and notebooks](guides/run-exports-and-notebooks.md) | Getting the numbers out, and the report notebooks |

## Install

| Page | What it covers |
|---|---|
| [Requirements](install/requirements.md) | What the machine needs |
| [Four ways to set up](install/setups.md) | Counts only, search without a graphics card, your own model server, or the bundled Ollama: what each needs and does |
| [Installing with Docker Compose](install/install.md) | Four steps from an empty folder to the sign-in page |
| [Settings](install/settings.md) | Writing a setting in `.env`, keeping the install in git, what a mistyped value does |
| [Keys and passwords](install/keys.md) | Every key, how to change one, who can read them |
| [Local models](install/local-models.md) | The bundled Ollama, your own model server, running without a GPU |
| [Testing and tuning models](install/tuning-models.md) | Checking that a model works, comparing two, speed |
| [Switching a model](install/switching-models.md) | What another reading or search model changes, how long it takes, going back |
| [Updating](install/updating.md) | Moving to a new release, and checking where an image came from |
| [An older install](install/older-installs.md) | Updating or moving one that uses `app/docker-compose.yml` |
| [Postgres](install/postgres.md) | The database image, coming from tealeaves 0.6.0 or older, rebuilding text indexes |

## Running it

<a id="guides"></a>

| Page | What it covers |
|---|---|
| [Backups](guides/backups.md) | The nightly encrypted backup, copying one off the server, keeping the keys |
| [Restoring a backup](guides/restoring.md) | Next to the live database, in its place or on a new server, and what to do again afterwards |
| [A reminder that comes to you](guides/reminder.md) | In your calendar, on your phone or by email |
| [Signing in](guides/signing-in.md) | The built-in admin, single sign-on, getting back in |
| [Behind a reverse proxy](guides/reverse-proxy.md) | HTTPS with nginx, Caddy or Traefik, for the web app and the MCP server |
| [Dashboards](guides/dashboards.md) | Grafana and VictoriaMetrics, in the stack or your own |
| [The name-detection model](guides/name-model.md) | Training and measuring the model that finds names before anything leaves |
| [Profile pictures in S3](guides/pictures-in-s3.md) | Keeping them in a bucket in place of the database |
| [Troubleshooting](guides/troubleshooting.md) | What you see, why, and what to do |

## Privacy

| Page | What it covers |
|---|---|
| [What leaves your server](reference/privacy.md) | Who can read your chats, what each costs and waits for, and every outside connection |
| [Forgetting and deleting](reference/forgetting.md) | What goes when you forget a person, delete a chat or keep one out, and what can stay |
| [How names are replaced](reference/how-names-are-replaced.md) | What is looked for before a text leaves, when nothing leaves, and what can be missed |
| [What is kept on your server](reference/what-is-kept.md) | What is stored, how it is protected, and who can read it there |
| [Threat model](reference/threat-model.md) | What tealeaves protects, from whom, what is left to you, replacing secrets |
| [The name checks in detail](reference/name-checks.md) | Every rule by which names are found, and the measurement that has to pass |
| [When your own model is outside your network](reference/own-model-outside.md) | What it reads then, and how to set up the model gateway |

## Reference

| Page | What it covers |
|---|---|
| [Every setting](reference/settings.md) | What each setting does, its default, and what a change makes again |
| [Metrics reference](reference/metrics-reference.md) | Every metric and rating, the research behind it, how far to trust it |
| [Versions, and what 1.x keeps stable](reference/stability.md) | What a major, minor and patch release may change; config keys, migrations and MCP tools, and how one is retired |
| [Release notes on GitHub](https://github.com/kissahq/tealeaves/releases) | What each release changed, and what to do before and after you update |

## Developer

| Page | What it covers |
|---|---|
| [Architecture](developer/architecture.md) | How the containers, the code and the data fit together |
| [Development](developer/development.md) | Setup, tests, screenshots, and how the docs are sorted |
| [Building from source](developer/build-from-source.md) | Running tealeaves from a checkout, with images you build |
| [Releasing](developer/releasing.md) | How versions, images and releases are made |
| [Logo](logo/README.md) | The logo files and their colours |
| [History](developer/history/README.md) | The first plans and design documents, no longer current |
