# Changelog

Release notes for each version, newest first. The release pull request adds each entry from the conventional commit messages merged since the last release (see [docs/releasing.md](docs/releasing.md)). Dated notes on the design docs are in [docs/CHANGELOG.md](docs/CHANGELOG.md).

The repository was rebuilt on 2026-12-21. "archived PR N" names a pull request in the earlier repository, which is private; the commit link beside it opens the same change here.

## [0.6.1](https://github.com/alphyriver/tealeaves/compare/v0.6.0...v0.6.1) (2026-12-20)


### Fixes

* life event labels no longer overlap, and lines of one kind look alike (archived PR 112) ([18f20e0](https://github.com/alphyriver/tealeaves/commit/18f20e0db3fe8439074a082602b31248ba6dd85f))
* plurals, the Import page's link to every import, and the Forget box (archived PR 99) ([f7ac802](https://github.com/alphyriver/tealeaves/commit/f7ac802522e139356f347d8b63c91b32cdba33e8))
* professional wording across the pages (archived PR 98) ([c5cbe94](https://github.com/alphyriver/tealeaves/commit/c5cbe945994ced0ca21d20b3d22be15383f27f5b))
* the bugs the coverage tests found (archived PR 110) ([0342efc](https://github.com/alphyriver/tealeaves/commit/0342efcaebbeb290e7b88b808ee8a570a344a12b))
* the database upgrades from Postgres 16 to 19 by itself on first start (archived PR 114) ([0bd3707](https://github.com/alphyriver/tealeaves/commit/0bd3707fe14508b70bf87aeec20f3a00e191aabe))
* the Privacy opening follows the settings, and the MCP link says it reloads (archived PR 102) ([9bef6cc](https://github.com/alphyriver/tealeaves/commit/9bef6ccc07c4be3c4d7d72fbc9f2d17e9d466b07))
* **worker:** take back every job a stopped worker left running, at the next start (archived PR 79) ([85e1202](https://github.com/alphyriver/tealeaves/commit/85e1202d69daa410fcef23ddd24f4ebc8b1116bc))
* your messages from before your account was known become yours (archived PR 116) ([cdf1ad9](https://github.com/alphyriver/tealeaves/commit/cdf1ad9f78774c0bad73344ddcd8039edab96ef1))


### Dependencies

* Postgres 19, with a checked upgrade from Postgres 16 (archived PR 106) ([565df08](https://github.com/alphyriver/tealeaves/commit/565df08e4bfbebd76e3d4cc6f1fb11da46638948))

## [0.6.0](https://github.com/alphyriver/tealeaves/compare/v0.5.0...v0.6.0) (2026-12-20)


### New features

* contents list in three groups, and Import as a page of its own (archived PR 58) ([1644b90](https://github.com/alphyriver/tealeaves/commit/1644b90c56bdea35aab7f6eea624747e1983ef23))
* daily mood check-in (archived PR 60) ([62d1cd6](https://github.com/alphyriver/tealeaves/commit/62d1cd6acf584c98038bc949b5d975f922c6e323))
* first-run and error states: each page says what happened and what you can do (archived PR 75) ([917f8c3](https://github.com/alphyriver/tealeaves/commit/917f8c37005bfa0b6135a8b5c17783b3696cca0b))
* keep the Status page up to date while it is open (archived PR 28) ([a9bb4cb](https://github.com/alphyriver/tealeaves/commit/a9bb4cbb485f63bf8a899b860a621581c1180960))
* Life events page: add, edit and delete, grouped by year, and add one from a person's strip (archived PR 70) ([be9e861](https://github.com/alphyriver/tealeaves/commit/be9e861ccd28b42963522709a33b672f820e9f9e))
* merge two people who are the same person (archived PR 68) ([07b7719](https://github.com/alphyriver/tealeaves/commit/07b77198279d61b084795632b2bbf243710a4efa))
* one Privacy page: what's waiting, what has left, what an outside model sees (archived PR 69) ([cd3c2e7](https://github.com/alphyriver/tealeaves/commit/cd3c2e70a4832c8de97051144c794546cebc7055))
* Settings in six sections, in plain words, with Sending to Claude as a real on/off (archived PR 72) ([92ef243](https://github.com/alphyriver/tealeaves/commit/92ef2430ff87be3f567e92e6e30b476f34036f94))
* Status takes in the Telegram pull history (archived PR 59) ([ed2bc26](https://github.com/alphyriver/tealeaves/commit/ed2bc262153f6ec714638f29c5f6d85c93949ac8))
* summaries only overnight, your own model on stand-ins, and a new gap that regroups, each confirmed with an estimate (archived PR 73) ([e4a4795](https://github.com/alphyriver/tealeaves/commit/e4a4795719f357fcc2295360ddf3367bb7d64d0a))
* tables keep their actions in view at phone width (archived PR 76) ([e219ecd](https://github.com/alphyriver/tealeaves/commit/e219ecdb66f8b9fe6421ba3f895d9e5f3347f26a))
* the Chats page: where each chat came from, plain states, exclude with Undo (archived PR 62) ([50745ad](https://github.com/alphyriver/tealeaves/commit/50745ad51f8e893051ff7ddbe4e825f782c504f9))
* the Integrations page: a token for each app, kept only as a hash, with its own tools and a record of every call (archived PR 74) ([4500856](https://github.com/alphyriver/tealeaves/commit/45008563abd15231befff2fecae1e8993597f05b))
* the People page for hundreds of people, and a fairer quieter-than-usual (archived PR 63) ([eb4cd09](https://github.com/alphyriver/tealeaves/commit/eb4cd09fac44751755958f6ceddf247fc1bd5d49))
* the Telegram page: a switch per chat, and an answer for new chats (archived PR 61) ([0c544cb](https://github.com/alphyriver/tealeaves/commit/0c544cbf22d49be700557760664b9a01a88d2945))


### Fixes

* labels keep only quotes that check out, with confidence the evidence can carry (archived PR 49) ([4b071e7](https://github.com/alphyriver/tealeaves/commit/4b071e7e33b90b62ae3f906a311ea65cef454e1b))
* **mcp:** count each message once, list group members, honest medians and windows (archived PR 47) ([4ab8b08](https://github.com/alphyriver/tealeaves/commit/4ab8b086d8b398fc60f3a78821e13eba8c6a3e22))
* **mcp:** one anonymiser engine per process, so parallel calls don't run the MCP server out of memory (archived PR 77) ([4ae4302](https://github.com/alphyriver/tealeaves/commit/4ae4302146f3c681d68ff68f753bdd0a8ed3b88a))
* Remove that did nothing, the Life events count, and the Telegram pull list (archived PR 29) ([6b68aed](https://github.com/alphyriver/tealeaves/commit/6b68aedd82950cd5b81445874d542b632935140b))

## [0.5.0](https://github.com/alphyriver/tealeaves/compare/v0.4.1...v0.5.0) (2026-12-19)


### New features

* resume a Telegram pull that a restart stopped (archived PR 26) ([86b3b08](https://github.com/alphyriver/tealeaves/commit/86b3b08bad6108249960a627a0f7d8e24c442c50))

## [0.4.1](https://github.com/alphyriver/tealeaves/compare/v0.4.0...v0.4.1) (2026-12-19)


### Fixes

* serve each release's stylesheet fresh and match the canvas layout (archived PR 24) ([6c95928](https://github.com/alphyriver/tealeaves/commit/6c95928e3b8c88499ee6d61c5e4261c79b302bc1))

## [0.4.0](https://github.com/alphyriver/tealeaves/compare/v0.3.1...v0.4.0) (2026-12-19)


### New features

* draw the figures into the Person, People and Status pages (archived PR 22) ([e7ee2f9](https://github.com/alphyriver/tealeaves/commit/e7ee2f94a4e5f5cb5af1f391af077ce46379c7fb))

## [0.3.1](https://github.com/alphyriver/tealeaves/compare/v0.3.0...v0.3.1) (2026-12-19)


### Fixes

* count only the people you track (archived PR 21) ([a5531e8](https://github.com/alphyriver/tealeaves/commit/a5531e8aa3cc708780ee9a84b065ab94d1be84c8))
* finish imports the importer was stopped in the middle of (archived PR 18) ([7389c63](https://github.com/alphyriver/tealeaves/commit/7389c63194462de39f20117b43aa757143b2a1ab))
* forget and delete leave nothing identifying and keep it out of imports (archived PR 20) ([fe1c43e](https://github.com/alphyriver/tealeaves/commit/fe1c43e7a612a3ea6a251d57623390bdda1a53a2))

## [0.3.0](https://github.com/alphyriver/tealeaves/compare/v0.2.0...v0.3.0) (2026-12-19)


### New features

* delete a chat from the Chats page (archived PR 17) ([8369480](https://github.com/alphyriver/tealeaves/commit/8369480d0fbc7f15340a4405dfbab5a011723325))


### Fixes

* forget deletes only tealeaves' own metric series (archived PR 15) ([ae2beb4](https://github.com/alphyriver/tealeaves/commit/ae2beb44a3f5d25b86c267aeb158c42a2dc09637))

## [0.2.0](https://github.com/alphyriver/tealeaves/compare/v0.1.1...v0.2.0) (2026-12-18)


### ⚠ BREAKING CHANGES

* existing installs must rename (or recreate) the database and role chat -> tealeaves and update their compose environment.

### New features

* editorial redesign of the web UI, with a profile page per person ([a7d2734](https://github.com/alphyriver/tealeaves/commit/a7d2734c1e281230ab671c7d2417e500bfc9df96))
* import Telegram Desktop exports as a zip, and read HTML exports ([6ef4920](https://github.com/alphyriver/tealeaves/commit/6ef4920fd68e213eeb6203b2f9efc984fc194fb2))
* log in to Telegram and choose chats to pull from the web UI ([deb1521](https://github.com/alphyriver/tealeaves/commit/deb152173a797a7eead9c0d94005d21c5920dd70))


### Refactoring

* rename chatanalysis to tealeaves ([026d4f6](https://github.com/alphyriver/tealeaves/commit/026d4f6b8de12dfe5e3d37fb94a79ccf224d4fb0))

## 0.1.1 (2026-12-18)

### Fixes

* A secret whose file name has a dot (`pseudonym.key`, `session.key`) is also found under underscores (`pseudonym_key`, `session_key`), for secret stores that allow only letters, digits and underscores in names. The name as given wins when both exist. (archived PR 6)

### New features

* The web UI can refuse requests that skip the sign-in proxy: with `API_TRUSTED_PROXIES` and `API_AUTH_HEADER` set, anything else gets 403, apart from loopback health checks. Both unset, nothing changes. (archived PR 6)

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

* Research docs: architecture, metrics reference with evidence strength, privacy, stock-take (archived PR 1).
* Analysis-run records with the build commit, model server models and LiteLLM routes; Chinese multi-character function words counted in style matching (archived PR 2).

### Running it

* Bring your own OpenAI-compatible model server; the bundled Ollama is optional (archived PR 3).
* GPU through the `nvidia` runtime, so a host `systemctl daemon-reload` no longer takes the GPU away (archived PR 4).
* CI on every pull request, and released images on GHCR (archived PR 5).
