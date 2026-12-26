# Changelog

Release notes for each version, newest first. The release pull request adds each entry from the conventional commit messages merged since the last release (see [docs/developer/releasing.md](docs/developer/releasing.md)). Dated notes on the design docs are in [docs/developer/history/CHANGELOG.md](docs/developer/history/CHANGELOG.md).

The repository was rebuilt on 2026-12-21. "archived PR N" names a pull request in the earlier repository, which is private; the commit link beside it opens the same change here.

## [0.11.0](https://github.com/alphyriver/tealeaves/compare/v0.10.2...v0.11.0) (2026-12-25)


### Fixes

* count password tries and refused MCP tokens per real client ([#218](https://github.com/alphyriver/tealeaves/issues/218)) ([a377272](https://github.com/alphyriver/tealeaves/commit/a3772728bf31b2c5f94ff9af092abe9a472c7339))
* drop capabilities and privilege gain in the compose file ([#216](https://github.com/alphyriver/tealeaves/issues/216)) ([53f9b69](https://github.com/alphyriver/tealeaves/commit/53f9b6993afe2a712d7fff8d1f0e0f045efe257b))
* give each service only the secret files it reads ([#213](https://github.com/alphyriver/tealeaves/issues/213)) ([3b56829](https://github.com/alphyriver/tealeaves/commit/3b56829220cd3fda3d9b7e9b8f123d5846b4f736))
* give the Grafana role views of numbers and labels, not tables ([#217](https://github.com/alphyriver/tealeaves/issues/217)) ([3725cef](https://github.com/alphyriver/tealeaves/commit/3725cef439c50154606556db1f9a07940e394e17))
* keep error messages out of container logs ([#215](https://github.com/alphyriver/tealeaves/issues/215)) ([ad9464b](https://github.com/alphyriver/tealeaves/commit/ad9464b4d8ac07671bafbc521143ecfa0cf7dcc0))


### Docs

* a threat model, with what is left to you and how to rotate each secret ([#219](https://github.com/alphyriver/tealeaves/issues/219)) ([6904b4f](https://github.com/alphyriver/tealeaves/commit/6904b4fc3a1d06035973fa605102f95b8dadf1b6))
* **privacy:** what a fresh database does to the name-model gate ([#233](https://github.com/alphyriver/tealeaves/issues/233)) ([11faf30](https://github.com/alphyriver/tealeaves/commit/11faf30b3dbc059b9c2a6b129507ce018a6136bf))

## [0.10.2](https://github.com/alphyriver/tealeaves/compare/v0.10.1...v0.10.2) (2026-12-24)


### New features

* make locale-specific defaults configurable, general by default ([#206](https://github.com/alphyriver/tealeaves/issues/206)) ([cd1f94a](https://github.com/alphyriver/tealeaves/commit/cd1f94a81c71674c305d92ff3bca53f010c2ab71))


### Fixes

* describe the outside and reviewing models without naming a product ([#202](https://github.com/alphyriver/tealeaves/issues/202)) ([d7a7c4a](https://github.com/alphyriver/tealeaves/commit/d7a7c4ae607bce3cee77dec88c6c20bfc8b5289e))
* refresh collation versions after an upgrade and show any mismatch ([#207](https://github.com/alphyriver/tealeaves/issues/207)) ([ad9a028](https://github.com/alphyriver/tealeaves/commit/ad9a028224722114d406da097b359ea1d5a2b267))
* rename the config names and stored values that named a product ([#205](https://github.com/alphyriver/tealeaves/issues/205)) ([b7d3735](https://github.com/alphyriver/tealeaves/commit/b7d3735eae5bfaaf00b7e101ad9ef5065450e5aa))
* **sign-in:** speak of single sign-on with any OIDC provider, not Authentik ([#200](https://github.com/alphyriver/tealeaves/issues/200)) ([09b8b1e](https://github.com/alphyriver/tealeaves/commit/09b8b1ef252af4d69cb96bbc1a3d632fd5e7ff44))

## [0.10.1](https://github.com/alphyriver/tealeaves/compare/v0.10.0...v0.10.1) (2026-12-24)


### New features

* **sign-in:** set up Authentik from environment variables, with admin and user groups ([#194](https://github.com/alphyriver/tealeaves/issues/194)) ([12bd2de](https://github.com/alphyriver/tealeaves/commit/12bd2de2d35617a13c3e765227fa616ed0206e62))


### Fixes

* **sign-in:** allow a public OIDC client with no client secret ([#192](https://github.com/alphyriver/tealeaves/issues/192)) ([4bd6606](https://github.com/alphyriver/tealeaves/commit/4bd6606f919d062fccab587d9e116dd25cf95725))


### Docs

* **release:** a patch milestone with a feat needs Release-As ([#195](https://github.com/alphyriver/tealeaves/issues/195)) ([25a4755](https://github.com/alphyriver/tealeaves/commit/25a4755c993aa3055bcd61deed2dcc12299bbbeb))

## [0.10.0](https://github.com/alphyriver/tealeaves/compare/v0.9.0...v0.10.0) (2026-12-24)


### New features

* a check status for every metric, worked out from Claude's checks against the local model ([#149](https://github.com/alphyriver/tealeaves/issues/149)) ([a4b00f3](https://github.com/alphyriver/tealeaves/commit/a4b00f3a01fb2669eea055c0e3c07c8210c46e83))
* a person's page shows the models' readings first; the rating forms and the mood check-in leave the pages ([#150](https://github.com/alphyriver/tealeaves/issues/150)) ([4cd9159](https://github.com/alphyriver/tealeaves/commit/4cd9159eeae6bdd584d20e5e3c73b5d50f421ac9))
* a trained formality model beside the word list, checked against Claude's ratings ([#154](https://github.com/alphyriver/tealeaves/issues/154)) ([fef7c35](https://github.com/alphyriver/tealeaves/commit/fef7c3517ec72976a70902a5bbb3c6706cfbbcc4))
* an analysis log page for questions, expectations and findings ([#169](https://github.com/alphyriver/tealeaves/issues/169)) ([32068db](https://github.com/alphyriver/tealeaves/commit/32068db28646d778d8a4e4dc57d6db16ef09a44d))
* Claude checks the politeness word list, rating each side of English conversations ([#152](https://github.com/alphyriver/tealeaves/issues/152)) ([e1c9e7d](https://github.com/alphyriver/tealeaves/commit/e1c9e7d629cfb3a8cd8a375d99521a9877e90526))
* Claude rates people's traits as a second rater, and the local model rates closeness ([#148](https://github.com/alphyriver/tealeaves/issues/148)) ([2baa3d5](https://github.com/alphyriver/tealeaves/commit/2baa3d5ddd0e498d2f510a7b52b995f6daa254f9))
* conflict handling gets a check, from Claude reading each person's conflict style ([#155](https://github.com/alphyriver/tealeaves/issues/155)) ([77a2925](https://github.com/alphyriver/tealeaves/commit/77a2925b3a687f5020277ab71627e34f07668f1f))
* emotion mix per message, counted per quarter and over all time ([#146](https://github.com/alphyriver/tealeaves/issues/146)) ([3619cf8](https://github.com/alphyriver/tealeaves/commit/3619cf861ebacb833de189e3f9630beecdedfb29))
* Empath word categories in English messages ([#147](https://github.com/alphyriver/tealeaves/issues/147)) ([d0c2f63](https://github.com/alphyriver/tealeaves/commit/d0c2f63c3b1855b3fa15e24cf4c2ed6db6a2e919))
* export a pinned run's rollups and findings to Parquet files ([#168](https://github.com/alphyriver/tealeaves/issues/168)) ([c28e914](https://github.com/alphyriver/tealeaves/commit/c28e914911814b37fde5e28cb0e6505ec423c1f5))
* import_status MCP tool, pages of 20 and a size cap on every answer ([#183](https://github.com/alphyriver/tealeaves/issues/183)) ([9f6c27d](https://github.com/alphyriver/tealeaves/commit/9f6c27dc6420e8c6636de8bd16ee6e241e0b9a1a))
* Integrations asks the MCP server's /healthz when mcp.internal_url is set ([#185](https://github.com/alphyriver/tealeaves/issues/185)) ([0722c8d](https://github.com/alphyriver/tealeaves/commit/0722c8dd4cc47b115c6d51c94ccce8dd2660ada5))
* MCP summaries, topics, life events and search, behind the privacy gate ([#184](https://github.com/alphyriver/tealeaves/issues/184)) ([a4725ac](https://github.com/alphyriver/tealeaves/commit/a4725acae7b73563b901133e643cc40c9e8ae8a9))
* report notebooks for model agreement and stability, read as grafana_ro ([#170](https://github.com/alphyriver/tealeaves/issues/170)) ([a52f21e](https://github.com/alphyriver/tealeaves/commit/a52f21e2a78c31db5194bc2a51d7aa6815edc669))
* security headers, no inline scripts, Telegram login limits and pinned images ([#175](https://github.com/alphyriver/tealeaves/issues/175)) ([afd121d](https://github.com/alphyriver/tealeaves/commit/afd121d696a5eef9596ddff38b823c8608afe643))
* show every judged pair with each version named ([#141](https://github.com/alphyriver/tealeaves/issues/141)) ([48d9f80](https://github.com/alphyriver/tealeaves/commit/48d9f805b3d8985fdde724ed03006ce1abd5563e))
* sign-in for every page, with a built-in admin and Authentik ([#174](https://github.com/alphyriver/tealeaves/issues/174)) ([74c14d5](https://github.com/alphyriver/tealeaves/commit/74c14d532cc02fe249503c93601e44cfb4320270))
* style matching is stable or not across the halves of each history ([#153](https://github.com/alphyriver/tealeaves/issues/153)) ([eccd3b0](https://github.com/alphyriver/tealeaves/commit/eccd3b098a9fa3ba880bf1a665fc71f5aad6f360))
* the checks page holds only Claude's checks; your own labels from before stay unshown until you delete them ([#151](https://github.com/alphyriver/tealeaves/issues/151)) ([e4be24c](https://github.com/alphyriver/tealeaves/commit/e4be24cff1a9a897f71f8e4a3f97b47d79e699ed))


### Fixes

* count the rewrite after a model change, and drop failures that were redone ([#144](https://github.com/alphyriver/tealeaves/issues/144)) ([606995a](https://github.com/alphyriver/tealeaves/commit/606995ab273a83b9a7e0f306e8935bedf32fad69))


### Docs

* the metrics reference and README for readings made only by models ([#158](https://github.com/alphyriver/tealeaves/issues/158)) ([c467189](https://github.com/alphyriver/tealeaves/commit/c4671890422d8e830a2686aaabe5ea4f9001b5e9))


### Dependencies

* bump berriai/litellm from 1.114.2 to 1.115.0 in /app ([#177](https://github.com/alphyriver/tealeaves/issues/177)) ([e09d2df](https://github.com/alphyriver/tealeaves/commit/e09d2dfa682963189d5cf7b51fa4985a84827da5))
* bump pgvector/pgvector from 0.8.7-pg19 to 1.0.0-pg19 in /app/postgres in the pgvector group ([#90](https://github.com/alphyriver/tealeaves/issues/90)) ([2a343f4](https://github.com/alphyriver/tealeaves/commit/2a343f4cb7a00a1dda1b2ee9d3badf8dbe1ae16e))
* bump victoriametrics/victoria-metrics from v1.158.0 to v1.159.0 in /app ([#176](https://github.com/alphyriver/tealeaves/issues/176)) ([d1561cf](https://github.com/alphyriver/tealeaves/commit/d1561cf1c5b61449f4004b28a90fd0627c9bbfa3))
* refresh the lock files, and skip updates another dependency rules out ([#186](https://github.com/alphyriver/tealeaves/issues/186)) ([1316c64](https://github.com/alphyriver/tealeaves/commit/1316c646fd1a6ce4cd1d8560f8edb8fccd2a0556))
* update gliner requirement from &lt;0.2.25,&gt;=0.2.23 to &gt;=0.2.24,&lt;0.2.25 in /app ([#187](https://github.com/alphyriver/tealeaves/issues/187)) ([657af22](https://github.com/alphyriver/tealeaves/commit/657af22f5ca217dd77225f2a9f76a0b931fd212d))
* update playwright requirement from &gt;=1.50 to &gt;=1.66.1 in /app ([#181](https://github.com/alphyriver/tealeaves/issues/181)) ([7757a9e](https://github.com/alphyriver/tealeaves/commit/7757a9e0cb73d65f74f2372e2c6b7fff31a0238b))
* update transformers requirement from &gt;=4.57.3 to &gt;=5.27.1 in /app ([#179](https://github.com/alphyriver/tealeaves/issues/179)) ([dff3589](https://github.com/alphyriver/tealeaves/commit/dff3589a57c3a40a822728e960a4c7d7c55f4c12))

## [0.9.0](https://github.com/alphyriver/tealeaves/compare/v0.8.0...v0.9.0) (2026-12-23)


### New features

* a work queue on the MCP server for Claude's ratings and picks ([#129](https://github.com/alphyriver/tealeaves/issues/129)) ([d7542b8](https://github.com/alphyriver/tealeaves/commit/d7542b88eb4e90d2b42c285ef98d60130eb4f0f8))
* check a task's layout before it goes out, and retire bad batches of saved finds ([#133](https://github.com/alphyriver/tealeaves/issues/133)) ([7b34ebc](https://github.com/alphyriver/tealeaves/commit/7b34ebc97caa10108aaec93afcc3a95da4fe0455))
* flag saved finds that are ordinary words, and retire just those ([#139](https://github.com/alphyriver/tealeaves/issues/139)) ([cc2940c](https://github.com/alphyriver/tealeaves/commit/cc2940c6b3df1c009780256309ea4ae61a7be872))


### Fixes

* keep anonymiser finds out of transcript structure and replace Singapore towns ([#131](https://github.com/alphyriver/tealeaves/issues/131)) ([1883d86](https://github.com/alphyriver/tealeaves/commit/1883d8674edb53131885c399994bd08cfde54dce))
* push the rollups to VictoriaMetrics only when they changed ([#126](https://github.com/alphyriver/tealeaves/issues/126)) ([6c83c02](https://github.com/alphyriver/tealeaves/commit/6c83c026f504db4e23f653513eb8ca22296311a2))
* replace your names from Settings, You with Self ([#137](https://github.com/alphyriver/tealeaves/issues/137)) ([9759fc7](https://github.com/alphyriver/tealeaves/commit/9759fc74e458915b17d00f30428fd68902715bb5))
* skip finds inside a word or that are codes, and a left-out pair's other look ([#135](https://github.com/alphyriver/tealeaves/issues/135)) ([5554b94](https://github.com/alphyriver/tealeaves/commit/5554b940a15d8e4d39172f54e9b30db03ce64b69))

## [0.8.0](https://github.com/alphyriver/tealeaves/compare/v0.7.0...v0.8.0) (2026-12-22)


### New features

* a name-detection model, trained on the archive, finds names written in lower case ([#74](https://github.com/alphyriver/tealeaves/issues/74)) ([ab0c56e](https://github.com/alphyriver/tealeaves/commit/ab0c56ec1468d8e6082be1e1ce3fd17617dff161))
* a privacy gate holds Claude's label tasks until every automatic check passes ([#85](https://github.com/alphyriver/tealeaves/issues/85)) ([9fae1c1](https://github.com/alphyriver/tealeaves/commit/9fae1c169f5b502b0fe6633b0ca764870b6dae26))
* ask a question about your chats, answered locally from conversation summaries ([#75](https://github.com/alphyriver/tealeaves/issues/75)) ([1c89ffa](https://github.com/alphyriver/tealeaves/commit/1c89ffa13aa5feb274739a625a1647b9557a0677))
* encrypted nightly backups, with the last one on Status ([#76](https://github.com/alphyriver/tealeaves/issues/76)) ([1aaba35](https://github.com/alphyriver/tealeaves/commit/1aaba35a720c5bf447efafb88abf9df6137317fd))
* group a long history's topics by meaning ([#72](https://github.com/alphyriver/tealeaves/issues/72)) ([7e6962f](https://github.com/alphyriver/tealeaves/commit/7e6962f61a4ba9c40db36dfa916324ab5bd106e5))
* name model training holds the GPU queue while it runs, and Status says so ([#83](https://github.com/alphyriver/tealeaves/issues/83)) ([a71f414](https://github.com/alphyriver/tealeaves/commit/a71f4149bf70a0040e4911a444c13c22ac16f506))
* sign build provenance attestations for the released images ([#100](https://github.com/alphyriver/tealeaves/issues/100)) ([0000845](https://github.com/alphyriver/tealeaves/commit/0000845e39ea61aa782cf1f590e45102e2c763cf))


### Fixes

* a time after midnight carries its date, and the Status tests no longer depend on the hour ([#111](https://github.com/alphyriver/tealeaves/issues/111)) ([48b4276](https://github.com/alphyriver/tealeaves/commit/48b4276707e469c6570e5785e94c38002cfabbba))
* compare rollups without a temp table, so a rebuild writes no temp file ([#122](https://github.com/alphyriver/tealeaves/issues/122)) ([17c1201](https://github.com/alphyriver/tealeaves/commit/17c1201f6f264e00827e9507e504921a17bb2824))
* compress the WAL, checkpoint every 15 minutes and start Postgres without failed chmods ([#109](https://github.com/alphyriver/tealeaves/issues/109)) ([378ca87](https://github.com/alphyriver/tealeaves/commit/378ca876b4cb53e0bb3f4c4995fa201d751c71fd))
* keep the messages waiting for a mood score in a table of their own ([#113](https://github.com/alphyriver/tealeaves/issues/113)) ([6886657](https://github.com/alphyriver/tealeaves/commit/68866576052cd1fbe825b4307937790d46f65dc0))
* make the backup key with age-keygen -pq=false ([#88](https://github.com/alphyriver/tealeaves/issues/88)) ([2118e57](https://github.com/alphyriver/tealeaves/commit/2118e5704b45b7afb0d6bba26989f31f1aebad92))
* name model training leaves names the other detectors find out of the loss ([#82](https://github.com/alphyriver/tealeaves/issues/82)) ([57e34ca](https://github.com/alphyriver/tealeaves/commit/57e34ca2aa221922c4a38a6bff3bef1ee83f11ec))
* rollups write only the figures that changed, and the history keeps only their old versions ([#114](https://github.com/alphyriver/tealeaves/issues/114)) ([485eba4](https://github.com/alphyriver/tealeaves/commit/485eba4f5e53255c7ab7f7ee819a71b9d1dc6924))
* **settings:** keep server setting names and keys whole ([#89](https://github.com/alphyriver/tealeaves/issues/89)) ([8682d5a](https://github.com/alphyriver/tealeaves/commit/8682d5a2cac311eed16edc53d2130277b25aa3fa))
* smaller name-model requests and torch threads that match the container's CPUs ([#107](https://github.com/alphyriver/tealeaves/issues/107)) ([663a206](https://github.com/alphyriver/tealeaves/commit/663a2069c716e91ca66f74d6a8f07612113cfe63))
* the example config's display name is Me, like the default ([#118](https://github.com/alphyriver/tealeaves/issues/118)) ([fcdd7d5](https://github.com/alphyriver/tealeaves/commit/fcdd7d59be0538eb250e99b127a046b71a9a15c2))
* the Postgres upgrade needs no FOWNER, and the old Postgres 16 data is no longer mounted ([#79](https://github.com/alphyriver/tealeaves/issues/79)) ([26da75f](https://github.com/alphyriver/tealeaves/commit/26da75f8580333264e633a2f0494cd28ed6631eb))
* the worker records where your own model runs for the web app and MCP server ([#108](https://github.com/alphyriver/tealeaves/issues/108)) ([6b76636](https://github.com/alphyriver/tealeaves/commit/6b766360c1ad43d32bd685644f9b6dc889926ea9))
* write settings only when they change, and beat every 5 minutes instead of 30 seconds ([#112](https://github.com/alphyriver/tealeaves/issues/112)) ([e89986e](https://github.com/alphyriver/tealeaves/commit/e89986e71495d38096f07f0486478f6c68fc20ce))


### Docs

* CLAUDE.md states the reviewing agent's merge rule ([#71](https://github.com/alphyriver/tealeaves/issues/71)) ([e4b725b](https://github.com/alphyriver/tealeaves/commit/e4b725b0ef6497faa9c07c24a5f5f0afed016183))
* describe the GitHub settings as they are now applied ([#98](https://github.com/alphyriver/tealeaves/issues/98)) ([f58e607](https://github.com/alphyriver/tealeaves/commit/f58e607b1fa9020023370911df18e73eb53ecba6))

## [0.7.0](https://github.com/alphyriver/tealeaves/compare/v0.6.1...v0.7.0) (2026-12-21)


### New features

* a You page with the app's profile of you, your style with each person and what you owe ([#42](https://github.com/alphyriver/tealeaves/issues/42)) ([30480d3](https://github.com/alphyriver/tealeaves/commit/30480d3e5278f9c00c6cd9b0309915699d13f0d7))
* Checks page for blind pairs and hand labels (archived PR 149) ([13f6533](https://github.com/alphyriver/tealeaves/commit/13f65331395008e0a2e6a67f18e082296e6e4d38))
* Claude labels the Checks batches through the MCP server (archived PR 180) ([5e83996](https://github.com/alphyriver/tealeaves/commit/5e83996f30cdba2b5f93751028b68940eea21196))
* fit every model call inside the model's context (archived PR 124) ([c0f3de0](https://github.com/alphyriver/tealeaves/commit/c0f3de06e664c41e9a226c293dc360e1661e84a8))
* People checks your share of messaging against your closeness ratings (archived PR 199) ([84d44c3](https://github.com/alphyriver/tealeaves/commit/84d44c33aa4d3bccc64934a16a0e2d309d4b99a5))
* pin analysis runs from Status and show which run made each number (archived PR 117) ([cd03225](https://github.com/alphyriver/tealeaves/commit/cd03225a623e44293bf1814f918ff53918cf7fbe))
* politeness in English messages and values words, from published word lists (archived PR 196) ([6b72329](https://github.com/alphyriver/tealeaves/commit/6b7232915a28fffda5f7a89770e6846e33faa3a7))
* ratings at temperature 0, and the model switch's server settings (archived PR 157) ([e72beac](https://github.com/alphyriver/tealeaves/commit/e72beac225e146e49cdae8f6e8e82bb328142956))
* regression check comparing any run with a pinned baseline (archived PR 118) ([2c2a03a](https://github.com/alphyriver/tealeaves/commit/2c2a03a1e1428845fd4708e23578d5dc26a38873))
* style matching turn by turn, in each direction (archived PR 195) ([8a6c10d](https://github.com/alphyriver/tealeaves/commit/8a6c10d757f439255dedaebaa66d386cd42ba71f))
* the bake-off and the regression check score models against your labels (archived PR 156) ([fdcc68e](https://github.com/alphyriver/tealeaves/commit/fdcc68e8776e8305e843d8917cdd5aab89fae6f4))
* tie strength per person, beside your closeness rating (archived PR 194) ([d052712](https://github.com/alphyriver/tealeaves/commit/d0527123abaa5d111bd3533d2811dc782629b605))
* your closeness and trait ratings on a person's page (archived PR 169) ([bb09e07](https://github.com/alphyriver/tealeaves/commit/bb09e078f960340b22dea31ce3887b513f1bca8c))
* your share of messaging per person, with Dunbar's layers (archived PR 172) ([5f19720](https://github.com/alphyriver/tealeaves/commit/5f19720db4f78d21814c2b50a552c87eac75cfd8))


### Fixes

* a model answer's error names the rule that failed and counts, never the answer ([#64](https://github.com/alphyriver/tealeaves/issues/64)) ([c5bbc5d](https://github.com/alphyriver/tealeaves/commit/c5bbc5dea383bdb66d0a04d217afdc3a26bfe6c1))
* cap local answers at the job's answer room and retry cut-off answers fresh (archived PR 201) ([9d217ee](https://github.com/alphyriver/tealeaves/commit/9d217ee36828d4e72a9ae5e23c53dd846fc1f12f))
* check tasks keep their instructions and answer schema as written, and common English words are never saved as names ([#57](https://github.com/alphyriver/tealeaves/issues/57)) ([235566d](https://github.com/alphyriver/tealeaves/commit/235566d8160b3147aee339c06e8e49f4168b61a9))
* Claude takes over a batch of labels you made but never answered (archived PR 193) ([69de42c](https://github.com/alphyriver/tealeaves/commit/69de42c25b29551e678ea63440994ae144cc3234))
* each job uses its own model's window on a shared llama-server router (archived PR 189) ([62361bc](https://github.com/alphyriver/tealeaves/commit/62361bc58bd5c49c19e56053a3eea9c8b67cb0d2))
* no name that isn't a contact's reaches Claude in a label task ([#65](https://github.com/alphyriver/tealeaves/issues/65)) ([a8fc909](https://github.com/alphyriver/tealeaves/commit/a8fc909a59eae3776376fc12f4f4e8f96c25b671))
* read output whole before grep -q in the Postgres upgrade and its check (archived PR 120) ([a0e6db8](https://github.com/alphyriver/tealeaves/commit/a0e6db891752652b6ed74cfec45bf81db4704737))
* the anonymiser keeps common words, the app's own wording and town names whole ([#52](https://github.com/alphyriver/tealeaves/issues/52)) ([eb725ae](https://github.com/alphyriver/tealeaves/commit/eb725aec2cbab23aea8c6c358ab29282adbbbe13))
* the bake-off sends the summary schema, as the summary job does (archived PR 158) ([71d3b6f](https://github.com/alphyriver/tealeaves/commit/71d3b6f5cd934bdc8c5ca9c973c986f1ae4156bb))
* the model bake-off runs one model at a time (archived PR 178) ([b38d15a](https://github.com/alphyriver/tealeaves/commit/b38d15ae536fbd065df5c4dcfd7e1dfdd259f038))
* the token budget counts with each job's model on a router-mode llama-server (archived PR 192) ([6dc3452](https://github.com/alphyriver/tealeaves/commit/6dc34528e02e8d68002cfdee09a2a009b9b0fc9c))
* topics names its topics once and lists each conversation under at most 3, so the server bounds the answer ([#61](https://github.com/alphyriver/tealeaves/issues/61)) ([726fe2b](https://github.com/alphyriver/tealeaves/commit/726fe2b4042b6541677bcd908235158413786868))
* topics reads only as many summaries a call as its answer has room to list ([#53](https://github.com/alphyriver/tealeaves/issues/53)) ([f7bc85a](https://github.com/alphyriver/tealeaves/commit/f7bc85a97f6e19622ad4401bdfa54d0693e3848e))


### Performance

* long jobs can read the closest and a spread of conversations (archived PR 166) ([fc61f77](https://github.com/alphyriver/tealeaves/commit/fc61f77b69bc08fa09a44a5d343638e834e6375d))
* model jobs can run two at once, checked first with tealeaves slots-check (archived PR 164) ([3a98d2a](https://github.com/alphyriver/tealeaves/commit/3a98d2ae915c5d1c5c2f3ad4407d01393728c3d1))
* score sentiment shortest first, with half precision behind a check (archived PR 159) ([155649d](https://github.com/alphyriver/tealeaves/commit/155649debb7a4087abf7291dc682a19bb8da85c1))
* short conversations can go without a summary, checked first on the Checks page (archived PR 160) ([09abdd8](https://github.com/alphyriver/tealeaves/commit/09abdd8cf5afc711b3c8cfb7ffc773ec50576ce1))


### Docs

* a CLAUDE.md with the working rules (archived PR 148) ([4187af0](https://github.com/alphyriver/tealeaves/commit/4187af0e0b0c6b37258d9367578ed62975498cb3))
* a README for new users, and a quick start on the demo data (archived PR 165) ([96c73ac](https://github.com/alphyriver/tealeaves/commit/96c73ac6bf8d03c0c63ec14e9fa9d9f0b93c4496))
* changelog links from before the rebuild point at the rewritten commits ([#47](https://github.com/alphyriver/tealeaves/issues/47)) ([04cc2b9](https://github.com/alphyriver/tealeaves/commit/04cc2b97c1f5552f7c2a735530b2cece811f514b))
* the architecture page lists the MCP check tools and token scopes, and docs drop pre-rebuild numbers ([#50](https://github.com/alphyriver/tealeaves/issues/50)) ([287f7b9](https://github.com/alphyriver/tealeaves/commit/287f7b976f1049c93fdfaa832294cdcd0f161d53))
* the roadmap moves into milestones (archived PR 142) ([e1a3281](https://github.com/alphyriver/tealeaves/commit/e1a32816125a2e818b07c55fb97e026654e3ead5))
* the stock-take is brought up to date (archived PR 168) ([a06a033](https://github.com/alphyriver/tealeaves/commit/a06a033660f6ed540e69211ba5acd556b8a4bc2c))
* the test suite notes match CI (archived PR 125) ([f25dcb1](https://github.com/alphyriver/tealeaves/commit/f25dcb11ae08bb6a7004cd74c72fb11042c666a2))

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
