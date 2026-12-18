# Changelog

Release notes for each version, newest first. The release pull request adds each entry from the conventional commit messages merged since the last release (see [docs/releasing.md](docs/releasing.md)). Dated notes on the design docs are in [docs/CHANGELOG.md](docs/CHANGELOG.md).

## 0.1.0 (2026-12-18)

The first release: the Telegram proof of concept, packaged as `ghcr.io/alphyriver/tealeaves` and `tealeaves-gpu`. Built and tested end to end on a synthetic export; not yet run on a real export, real models or the home server's GPU, and nothing checked against ground truth.

### Telegram analysis pipeline

* Imports Telegram Desktop JSON exports with dedupe, and a small web UI to pick who to track.
* Sessions and conversation metrics per person and overall, with rollups pushed to VictoriaMetrics.
* Summaries and ratings (Big Five, communication style, responsiveness, politeness, self-disclosure and others) on a local model through LiteLLM.
* A Self profile for the account owner, six Grafana dashboards, and an MCP server so Claude can query results.

### Privacy

* Message text never leaves the server; anything sent to Claude is pseudonymised, held for approval the first time, and logged.
* Grafana can't read message text, anyone can be forgotten completely, and nothing is diagnostic.

### Research and reproducibility

* Research docs: architecture, metrics reference with evidence strength, privacy, stock-take ([#1](https://github.com/alphyriver/tealeaves/pull/1)).
* Analysis-run records with the build commit, model server models and LiteLLM routes; Chinese multi-character function words counted in style matching ([#2](https://github.com/alphyriver/tealeaves/pull/2)).

### Running it

* Bring your own OpenAI-compatible model server; the bundled Ollama is optional ([#3](https://github.com/alphyriver/tealeaves/pull/3)).
* GPU through the `nvidia` runtime, so a host `systemctl daemon-reload` no longer takes the GPU away ([#4](https://github.com/alphyriver/tealeaves/pull/4)).
* CI on every pull request, and released images on GHCR ([#5](https://github.com/alphyriver/tealeaves/pull/5)).
