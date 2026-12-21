# Changelog

Release notes for each version, newest first. The release pull request adds each entry from the conventional commit messages merged since the last release (see [docs/releasing.md](docs/releasing.md)). Dated notes on the design docs are in [docs/CHANGELOG.md](docs/CHANGELOG.md).

## [0.7.0](https://github.com/alphyriver/tealeaves/compare/v0.6.1...v0.7.0) (2026-12-21)


### New features

* a You page with the app's profile of you, your style with each person and what you owe ([#42](https://github.com/alphyriver/tealeaves/issues/42)) ([30480d3](https://github.com/alphyriver/tealeaves/commit/30480d3e5278f9c00c6cd9b0309915699d13f0d7))
* Checks page for blind pairs and hand labels ([#149](https://github.com/alphyriver/tealeaves/issues/149)) ([13f6533](https://github.com/alphyriver/tealeaves/commit/13f65331395008e0a2e6a67f18e082296e6e4d38))
* Claude labels the Checks batches through the MCP server ([#180](https://github.com/alphyriver/tealeaves/issues/180)) ([5e83996](https://github.com/alphyriver/tealeaves/commit/5e83996f30cdba2b5f93751028b68940eea21196))
* fit every model call inside the model's context ([#124](https://github.com/alphyriver/tealeaves/issues/124)) ([c0f3de0](https://github.com/alphyriver/tealeaves/commit/c0f3de06e664c41e9a226c293dc360e1661e84a8))
* People checks your share of messaging against your closeness ratings ([#199](https://github.com/alphyriver/tealeaves/issues/199)) ([84d44c3](https://github.com/alphyriver/tealeaves/commit/84d44c33aa4d3bccc64934a16a0e2d309d4b99a5))
* pin analysis runs from Status and show which run made each number ([#117](https://github.com/alphyriver/tealeaves/issues/117)) ([cd03225](https://github.com/alphyriver/tealeaves/commit/cd03225a623e44293bf1814f918ff53918cf7fbe))
* politeness in English messages and values words, from published word lists ([#196](https://github.com/alphyriver/tealeaves/issues/196)) ([6b72329](https://github.com/alphyriver/tealeaves/commit/6b7232915a28fffda5f7a89770e6846e33faa3a7))
* ratings at temperature 0, and the model switch's server settings ([#157](https://github.com/alphyriver/tealeaves/issues/157)) ([e72beac](https://github.com/alphyriver/tealeaves/commit/e72beac225e146e49cdae8f6e8e82bb328142956))
* regression check comparing any run with a pinned baseline ([#118](https://github.com/alphyriver/tealeaves/issues/118)) ([2c2a03a](https://github.com/alphyriver/tealeaves/commit/2c2a03a1e1428845fd4708e23578d5dc26a38873))
* style matching turn by turn, in each direction ([#195](https://github.com/alphyriver/tealeaves/issues/195)) ([8a6c10d](https://github.com/alphyriver/tealeaves/commit/8a6c10d757f439255dedaebaa66d386cd42ba71f))
* the bake-off and the regression check score models against your labels ([#156](https://github.com/alphyriver/tealeaves/issues/156)) ([fdcc68e](https://github.com/alphyriver/tealeaves/commit/fdcc68e8776e8305e843d8917cdd5aab89fae6f4))
* tie strength per person, beside your closeness rating ([#194](https://github.com/alphyriver/tealeaves/issues/194)) ([d052712](https://github.com/alphyriver/tealeaves/commit/d0527123abaa5d111bd3533d2811dc782629b605))
* your closeness and trait ratings on a person's page ([#169](https://github.com/alphyriver/tealeaves/issues/169)) ([bb09e07](https://github.com/alphyriver/tealeaves/commit/bb09e078f960340b22dea31ce3887b513f1bca8c))
* your share of messaging per person, with Dunbar's layers ([#172](https://github.com/alphyriver/tealeaves/issues/172)) ([5f19720](https://github.com/alphyriver/tealeaves/commit/5f19720db4f78d21814c2b50a552c87eac75cfd8))


### Fixes

* cap local answers at the job's answer room and retry cut-off answers fresh ([#201](https://github.com/alphyriver/tealeaves/issues/201)) ([9d217ee](https://github.com/alphyriver/tealeaves/commit/9d217ee36828d4e72a9ae5e23c53dd846fc1f12f))
* Claude takes over a batch of labels you made but never answered ([#193](https://github.com/alphyriver/tealeaves/issues/193)) ([69de42c](https://github.com/alphyriver/tealeaves/commit/69de42c25b29551e678ea63440994ae144cc3234))
* each job uses its own model's window on a shared llama-server router ([#189](https://github.com/alphyriver/tealeaves/issues/189)) ([62361bc](https://github.com/alphyriver/tealeaves/commit/62361bc58bd5c49c19e56053a3eea9c8b67cb0d2))
* read output whole before grep -q in the Postgres upgrade and its check ([#120](https://github.com/alphyriver/tealeaves/issues/120)) ([a0e6db8](https://github.com/alphyriver/tealeaves/commit/a0e6db891752652b6ed74cfec45bf81db4704737))
* the bake-off sends the summary schema, as the summary job does ([#158](https://github.com/alphyriver/tealeaves/issues/158)) ([71d3b6f](https://github.com/alphyriver/tealeaves/commit/71d3b6f5cd934bdc8c5ca9c973c986f1ae4156bb))
* the model bake-off runs one model at a time ([#178](https://github.com/alphyriver/tealeaves/issues/178)) ([b38d15a](https://github.com/alphyriver/tealeaves/commit/b38d15ae536fbd065df5c4dcfd7e1dfdd259f038))
* the token budget counts with each job's model on a router-mode llama-server ([#192](https://github.com/alphyriver/tealeaves/issues/192)) ([6dc3452](https://github.com/alphyriver/tealeaves/commit/6dc34528e02e8d68002cfdee09a2a009b9b0fc9c))


### Performance

* long jobs can read the closest and a spread of conversations ([#166](https://github.com/alphyriver/tealeaves/issues/166)) ([fc61f77](https://github.com/alphyriver/tealeaves/commit/fc61f77b69bc08fa09a44a5d343638e834e6375d))
* model jobs can run two at once, checked first with tealeaves slots-check ([#164](https://github.com/alphyriver/tealeaves/issues/164)) ([3a98d2a](https://github.com/alphyriver/tealeaves/commit/3a98d2ae915c5d1c5c2f3ad4407d01393728c3d1))
* score sentiment shortest first, with half precision behind a check ([#159](https://github.com/alphyriver/tealeaves/issues/159)) ([155649d](https://github.com/alphyriver/tealeaves/commit/155649debb7a4087abf7291dc682a19bb8da85c1))
* short conversations can go without a summary, checked first on the Checks page ([#160](https://github.com/alphyriver/tealeaves/issues/160)) ([09abdd8](https://github.com/alphyriver/tealeaves/commit/09abdd8cf5afc711b3c8cfb7ffc773ec50576ce1))


### Docs

* a CLAUDE.md with the working rules ([#148](https://github.com/alphyriver/tealeaves/issues/148)) ([4187af0](https://github.com/alphyriver/tealeaves/commit/4187af0e0b0c6b37258d9367578ed62975498cb3))
* a README for new users, and a quick start on the demo data ([#165](https://github.com/alphyriver/tealeaves/issues/165)) ([96c73ac](https://github.com/alphyriver/tealeaves/commit/96c73ac6bf8d03c0c63ec14e9fa9d9f0b93c4496))
* the roadmap moves into milestones ([#142](https://github.com/alphyriver/tealeaves/issues/142)) ([e1a3281](https://github.com/alphyriver/tealeaves/commit/e1a32816125a2e818b07c55fb97e026654e3ead5))
* the stock-take is brought up to date ([#168](https://github.com/alphyriver/tealeaves/issues/168)) ([a06a033](https://github.com/alphyriver/tealeaves/commit/a06a033660f6ed540e69211ba5acd556b8a4bc2c))
* the test suite notes match CI ([#125](https://github.com/alphyriver/tealeaves/issues/125)) ([f25dcb1](https://github.com/alphyriver/tealeaves/commit/f25dcb11ae08bb6a7004cd74c72fb11042c666a2))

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
