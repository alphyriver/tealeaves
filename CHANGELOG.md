# Changelog

Release notes for each version, newest first. The release pull request adds each entry from the conventional commit messages merged since the last release (see [docs/releasing.md](docs/releasing.md)). Dated notes on the design docs are in [docs/CHANGELOG.md](docs/CHANGELOG.md).

## [0.7.0](https://github.com/alphyriver/tealeaves/compare/v0.6.1...v0.7.0) (2026-12-20)


### New features

* Checks page for blind pairs and hand labels ([#149](https://github.com/alphyriver/tealeaves/issues/149)) ([2c79954](https://github.com/alphyriver/tealeaves/commit/2c7995480129d60cce3b57097188d9ce3b029c56))
* Claude labels the Checks batches through the MCP server ([#180](https://github.com/alphyriver/tealeaves/issues/180)) ([f9eb0d1](https://github.com/alphyriver/tealeaves/commit/f9eb0d1bc1d850e0adbfa1020d0e3f0136f45791))
* fit every model call inside the model's context ([#124](https://github.com/alphyriver/tealeaves/issues/124)) ([cf3db80](https://github.com/alphyriver/tealeaves/commit/cf3db801c5a0048d81dcd2c70a58d5bf9fb9533c))
* pin analysis runs from Status and show which run made each number ([#117](https://github.com/alphyriver/tealeaves/issues/117)) ([78bae35](https://github.com/alphyriver/tealeaves/commit/78bae3505bc239daf2a60f94f9ae0155969c1d7e))
* ratings at temperature 0, and the model switch's server settings ([#157](https://github.com/alphyriver/tealeaves/issues/157)) ([3f0bcc2](https://github.com/alphyriver/tealeaves/commit/3f0bcc26b739853a308b252393c95c5d66a23e46))
* regression check comparing any run with a pinned baseline ([#118](https://github.com/alphyriver/tealeaves/issues/118)) ([a256a06](https://github.com/alphyriver/tealeaves/commit/a256a065991894032b9fed5dfb46199b6a2de13f))
* the bake-off and the regression check score models against your labels ([#156](https://github.com/alphyriver/tealeaves/issues/156)) ([538b469](https://github.com/alphyriver/tealeaves/commit/538b4695b507451ceda26e9af41a210ee670f3ba))
* your closeness and trait ratings on a person's page ([#169](https://github.com/alphyriver/tealeaves/issues/169)) ([b1de5a5](https://github.com/alphyriver/tealeaves/commit/b1de5a5a331149b697273ba8ee022e91de56999a))
* your share of messaging per person, with Dunbar's layers ([#172](https://github.com/alphyriver/tealeaves/issues/172)) ([87698d3](https://github.com/alphyriver/tealeaves/commit/87698d3b43f017cfa1ff55c922dab24d52131018))


### Fixes

* each job uses its own model's window on a shared llama-server router ([#189](https://github.com/alphyriver/tealeaves/issues/189)) ([741e254](https://github.com/alphyriver/tealeaves/commit/741e254fd7ca082253aa70ccca93d444355d7af2))
* read output whole before grep -q in the Postgres upgrade and its check ([#120](https://github.com/alphyriver/tealeaves/issues/120)) ([cd1e68b](https://github.com/alphyriver/tealeaves/commit/cd1e68ba5bdc975e661043931790eefa0f1aeed5))
* the bake-off sends the summary schema, as the summary job does ([#158](https://github.com/alphyriver/tealeaves/issues/158)) ([4b2531a](https://github.com/alphyriver/tealeaves/commit/4b2531a7cef14b6a7214b3aa7d78d15a5e140c5c))
* the model bake-off runs one model at a time ([#178](https://github.com/alphyriver/tealeaves/issues/178)) ([6300f31](https://github.com/alphyriver/tealeaves/commit/6300f31303043895281b43d218d475b56945562e))
* the token budget counts with each job's model on a router-mode llama-server ([#192](https://github.com/alphyriver/tealeaves/issues/192)) ([c4d2cdd](https://github.com/alphyriver/tealeaves/commit/c4d2cdd3eba3f8583626ac6f7e9a790026f0ae4f))


### Performance

* long jobs can read the closest and a spread of conversations ([#166](https://github.com/alphyriver/tealeaves/issues/166)) ([30325e5](https://github.com/alphyriver/tealeaves/commit/30325e5885699093fa376a0379308f0e59f89602))
* model jobs can run two at once, checked first with tealeaves slots-check ([#164](https://github.com/alphyriver/tealeaves/issues/164)) ([00b3ee1](https://github.com/alphyriver/tealeaves/commit/00b3ee1998c2a668b2b12a331a566c5ae374e554))
* score sentiment shortest first, with half precision behind a check ([#159](https://github.com/alphyriver/tealeaves/issues/159)) ([d07b49c](https://github.com/alphyriver/tealeaves/commit/d07b49c817adb06d82be88089858ff973f23033f))
* short conversations can go without a summary, checked first on the Checks page ([#160](https://github.com/alphyriver/tealeaves/issues/160)) ([0ae954f](https://github.com/alphyriver/tealeaves/commit/0ae954fc1171bd5464313068f584f11dbb7389d7))


### Docs

* a CLAUDE.md with the working rules ([#148](https://github.com/alphyriver/tealeaves/issues/148)) ([803e727](https://github.com/alphyriver/tealeaves/commit/803e727ca119aa779d464c6278bf3e9225c64feb))
* a README for new users, and a quick start on the demo data ([#165](https://github.com/alphyriver/tealeaves/issues/165)) ([718ecbe](https://github.com/alphyriver/tealeaves/commit/718ecbec76ff4c87af064565563333fd3f8f3c36))
* the roadmap moves into milestones ([#142](https://github.com/alphyriver/tealeaves/issues/142)) ([ffb2a75](https://github.com/alphyriver/tealeaves/commit/ffb2a756ce06ad756c204d6aee2ac32c4a393f40))
* the stock-take is brought up to date ([#168](https://github.com/alphyriver/tealeaves/issues/168)) ([a7d45e9](https://github.com/alphyriver/tealeaves/commit/a7d45e9600d9eda794d8834a7d4aadde51d1efed))
* the test suite notes match CI ([#125](https://github.com/alphyriver/tealeaves/issues/125)) ([e585de8](https://github.com/alphyriver/tealeaves/commit/e585de84ab9cf1cb30e70d3f37d1067832957744))

## [0.6.1](https://github.com/alphyriver/tealeaves/compare/v0.6.0...v0.6.1) (2026-12-20)


### Fixes

* life event labels no longer overlap, and lines of one kind look alike ([#112](https://github.com/alphyriver/tealeaves/issues/112)) ([8fdcbc6](https://github.com/alphyriver/tealeaves/commit/8fdcbc6723e852cc839f7556ac2f99f36849babe))
* plurals, the Import page's link to every import, and the Forget box ([#99](https://github.com/alphyriver/tealeaves/issues/99)) ([69228b9](https://github.com/alphyriver/tealeaves/commit/69228b946611ef3af89fec3ec730ba166c38cf76))
* professional wording across the pages ([#98](https://github.com/alphyriver/tealeaves/issues/98)) ([74d62f8](https://github.com/alphyriver/tealeaves/commit/74d62f8bd37f873ea6e3688f5fa5814575403d46))
* the bugs the coverage tests found ([#110](https://github.com/alphyriver/tealeaves/issues/110)) ([224e70c](https://github.com/alphyriver/tealeaves/commit/224e70c0cbd9db13a54767f2072fd6cff70066b3))
* the database upgrades from Postgres 16 to 19 by itself on first start ([#114](https://github.com/alphyriver/tealeaves/issues/114)) ([cc2e20d](https://github.com/alphyriver/tealeaves/commit/cc2e20d37ca1e4b98fd5f631b0a37ec0c9412793))
* the Privacy opening follows the settings, and the MCP link says it reloads ([#102](https://github.com/alphyriver/tealeaves/issues/102)) ([a62f109](https://github.com/alphyriver/tealeaves/commit/a62f109de9640a986f6b25333abbe656b063469d))
* **worker:** take back every job a stopped worker left running, at the next start ([#79](https://github.com/alphyriver/tealeaves/issues/79)) ([9feea73](https://github.com/alphyriver/tealeaves/commit/9feea73a398af779253612e21dcd6fbc7615a247))
* your messages from before your account was known become yours ([#116](https://github.com/alphyriver/tealeaves/issues/116)) ([594a630](https://github.com/alphyriver/tealeaves/commit/594a6304a48522e40e5322c82913ef89a19cd6a3))


### Dependencies

* Postgres 19, with a checked upgrade from Postgres 16 ([#106](https://github.com/alphyriver/tealeaves/issues/106)) ([570b111](https://github.com/alphyriver/tealeaves/commit/570b111065ab32871ed8f960ccf2e593e2c5d167))

## [0.6.0](https://github.com/alphyriver/tealeaves/compare/v0.5.0...v0.6.0) (2026-12-20)


### New features

* contents list in three groups, and Import as a page of its own ([#58](https://github.com/alphyriver/tealeaves/issues/58)) ([e99da2f](https://github.com/alphyriver/tealeaves/commit/e99da2fdfd944cf620eb6d337cc8a8b8098ce803))
* daily mood check-in ([#60](https://github.com/alphyriver/tealeaves/issues/60)) ([191ba35](https://github.com/alphyriver/tealeaves/commit/191ba354f7277c8ea3205e0e9cb3a909185869a8))
* first-run and error states: each page says what happened and what you can do ([#75](https://github.com/alphyriver/tealeaves/issues/75)) ([db70376](https://github.com/alphyriver/tealeaves/commit/db70376ed0b075a982d1e6be9a0c2534605c88ea))
* keep the Status page up to date while it is open ([#28](https://github.com/alphyriver/tealeaves/issues/28)) ([cae31ea](https://github.com/alphyriver/tealeaves/commit/cae31ead2c3f5e625c553baf92e53c6148de74f3))
* Life events page: add, edit and delete, grouped by year, and add one from a person's strip ([#70](https://github.com/alphyriver/tealeaves/issues/70)) ([018e54b](https://github.com/alphyriver/tealeaves/commit/018e54b875d976b68546c1a6cb5d713a1cd27b3e))
* merge two people who are the same person ([#68](https://github.com/alphyriver/tealeaves/issues/68)) ([3623275](https://github.com/alphyriver/tealeaves/commit/36232757e73ed84a15038b606ee80f19bd4bc5bb))
* one Privacy page: what's waiting, what has left, what an outside model sees ([#69](https://github.com/alphyriver/tealeaves/issues/69)) ([70a3dc5](https://github.com/alphyriver/tealeaves/commit/70a3dc5d20565bd5ea1a1b2155634e3dad18bbfc))
* Settings in six sections, in plain words, with Sending to Claude as a real on/off ([#72](https://github.com/alphyriver/tealeaves/issues/72)) ([253da0b](https://github.com/alphyriver/tealeaves/commit/253da0b338b1c1cad63328d74d93dcef762f6697))
* Status takes in the Telegram pull history ([#59](https://github.com/alphyriver/tealeaves/issues/59)) ([16aaea5](https://github.com/alphyriver/tealeaves/commit/16aaea50e16c2c940814c6eb3c9d7154342a9bc1))
* summaries only overnight, your own model on stand-ins, and a new gap that regroups, each confirmed with an estimate ([#73](https://github.com/alphyriver/tealeaves/issues/73)) ([c547b59](https://github.com/alphyriver/tealeaves/commit/c547b598628738f6febb88bd8c931ddd38161ed0))
* tables keep their actions in view at phone width ([#76](https://github.com/alphyriver/tealeaves/issues/76)) ([b7e381f](https://github.com/alphyriver/tealeaves/commit/b7e381f7a00638670a1ce163a75241c9fba7fcb5))
* the Chats page: where each chat came from, plain states, exclude with Undo ([#62](https://github.com/alphyriver/tealeaves/issues/62)) ([7dcc615](https://github.com/alphyriver/tealeaves/commit/7dcc615ef67de692a1e796d85e864afe2bf8975a))
* the Integrations page: a token for each app, kept only as a hash, with its own tools and a record of every call ([#74](https://github.com/alphyriver/tealeaves/issues/74)) ([8694026](https://github.com/alphyriver/tealeaves/commit/8694026df6c93b50fda2e412672d6ed341e06123))
* the People page for hundreds of people, and a fairer quieter-than-usual ([#63](https://github.com/alphyriver/tealeaves/issues/63)) ([6f4c620](https://github.com/alphyriver/tealeaves/commit/6f4c620a762e25f7c76430645a4e75507d1a6109))
* the Telegram page: a switch per chat, and an answer for new chats ([#61](https://github.com/alphyriver/tealeaves/issues/61)) ([7febe45](https://github.com/alphyriver/tealeaves/commit/7febe45004fc865096db60da54dc500528987fc0))


### Fixes

* labels keep only quotes that check out, with confidence the evidence can carry ([#49](https://github.com/alphyriver/tealeaves/issues/49)) ([e2d8bec](https://github.com/alphyriver/tealeaves/commit/e2d8bec8d4bb70e49293cc1b339730acc4e51f25))
* **mcp:** count each message once, list group members, honest medians and windows ([#47](https://github.com/alphyriver/tealeaves/issues/47)) ([75c22b0](https://github.com/alphyriver/tealeaves/commit/75c22b011b419a6f96f40e95874a96ad408534d8))
* **mcp:** one anonymiser engine per process, so parallel calls don't run the MCP server out of memory ([#77](https://github.com/alphyriver/tealeaves/issues/77)) ([6629cb4](https://github.com/alphyriver/tealeaves/commit/6629cb43466b463674550075e3026084b65ddb3d))
* Remove that did nothing, the Life events count, and the Telegram pull list ([#29](https://github.com/alphyriver/tealeaves/issues/29)) ([5dd0b0d](https://github.com/alphyriver/tealeaves/commit/5dd0b0d07489b210133e7388558175634ea83929))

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
