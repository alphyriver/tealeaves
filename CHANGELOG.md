# Changelog

Release notes for each version, newest first. The release pull request adds each entry from the conventional commit messages merged since the last release (see [docs/releasing.md](docs/releasing.md)). Dated notes on the design docs are in [docs/CHANGELOG.md](docs/CHANGELOG.md).

## [0.5.0](https://github.com/alphyriver/tealeaves/compare/v0.4.1...v0.5.0) (2026-12-19)


### New features

* resume a Telegram pull that a restart stopped ([#26](https://github.com/alphyriver/tealeaves/issues/26)) ([5c5da09](https://github.com/alphyriver/tealeaves/commit/5c5da092be040892941282c505e06bfc2fbd72ef))

## [0.4.1](https://github.com/alphyriver/tealeaves/compare/v0.4.0...v0.4.1) (2026-12-19)


### Fixes

* serve each release's stylesheet fresh and match the canvas layout ([#24](https://github.com/alphyriver/tealeaves/issues/24)) ([f59497e](https://github.com/alphyriver/tealeaves/commit/f59497e7bee45ad0b5aa1d42a5f4b46e22ed4cc3))

## [0.4.0](https://github.com/alphyriver/tealeaves/compare/v0.3.1...v0.4.0) (2026-12-19)


### New features

* draw the figures into the Person, People and Status pages ([#22](https://github.com/alphyriver/tealeaves/issues/22)) ([9c94085](https://github.com/alphyriver/tealeaves/commit/9c940851087da4ceb750514b96f830308fcd0d5a))

## [0.3.1](https://github.com/alphyriver/tealeaves/compare/v0.3.0...v0.3.1) (2026-12-19)


### Fixes

* count only the people you track ([#21](https://github.com/alphyriver/tealeaves/issues/21)) ([06879e1](https://github.com/alphyriver/tealeaves/commit/06879e19c467cceb965c3fa159adda004565a800))
* finish imports the importer was stopped in the middle of ([#18](https://github.com/alphyriver/tealeaves/issues/18)) ([0145ece](https://github.com/alphyriver/tealeaves/commit/0145ece4f67f2a69316ef3f626f4613922e1e3a5))
* forget and delete leave nothing identifying and keep it out of imports ([#20](https://github.com/alphyriver/tealeaves/issues/20)) ([7669375](https://github.com/alphyriver/tealeaves/commit/766937507a7d00b9b476b72a6756ca5c987a5429))

## [0.3.0](https://github.com/alphyriver/tealeaves/compare/v0.2.0...v0.3.0) (2026-12-19)


### New features

* delete a chat from the Chats page ([#17](https://github.com/alphyriver/tealeaves/issues/17)) ([b51f8ef](https://github.com/alphyriver/tealeaves/commit/b51f8ef0180544be0f85d18bcc8af374850508b6))


### Fixes

* forget deletes only tealeaves' own metric series ([#15](https://github.com/alphyriver/tealeaves/issues/15)) ([77b177f](https://github.com/alphyriver/tealeaves/commit/77b177ff4b6a47ae68669f434b554b79ddc580c7))

## [0.2.0](https://github.com/alphyriver/tealeaves/compare/v0.1.1...v0.2.0) (2026-12-18)


### ⚠ BREAKING CHANGES

* existing installs must rename (or recreate) the database and role chat -> tealeaves and update their compose environment.

### New features

* editorial redesign of the web UI, with a profile page per person ([96a0f96](https://github.com/alphyriver/tealeaves/commit/96a0f965f00162c11a9324194ed071614681c4ff))
* import Telegram Desktop exports as a zip, and read HTML exports ([069f0ac](https://github.com/alphyriver/tealeaves/commit/069f0ac1ef2c7d82ef94c4e0f4ecac59a31342ba))
* log in to Telegram and choose chats to pull from the web UI ([ee5584a](https://github.com/alphyriver/tealeaves/commit/ee5584ad40f1fa4162a5a8cde89a63cbefe890c5))


### Refactoring

* rename chatanalysis to tealeaves ([940e23f](https://github.com/alphyriver/tealeaves/commit/940e23f6657db2a7a0d81361a44c70b17b126ca1))

## 0.1.1 (2026-12-18)

### Fixes

* A secret whose file name has a dot (`pseudonym.key`, `session.key`) is also found under underscores (`pseudonym_key`, `session_key`), for secret stores that allow only letters, digits and underscores in names. The name as given wins when both exist. ([#6](https://github.com/alphyriver/tealeaves/pull/6))

### New features

* The web UI can refuse requests that skip the sign-in proxy: with `API_TRUSTED_PROXIES` and `API_AUTH_HEADER` set, anything else gets 403, apart from loopback health checks. Both unset, nothing changes. ([#6](https://github.com/alphyriver/tealeaves/pull/6))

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
