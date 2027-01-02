# Changelog

Release notes for each version, newest first. The release pull request adds each entry from the conventional commit messages merged since the last release (see [docs/developer/releasing.md](docs/developer/releasing.md)). Dated notes on the design docs are in [docs/developer/history/CHANGELOG.md](docs/developer/history/CHANGELOG.md).

The repository was rebuilt on 2026-12-21. "archived PR N" names a pull request in the earlier repository, which is private; the commit link beside it opens the same change here.

## [0.14.0](https://github.com/kissahq/tealeaves/compare/v0.13.0...v0.14.0) (2027-01-01)


### New features

* figures are counted again by themselves after an update that counts them differently ([#619](https://github.com/kissahq/tealeaves/issues/619)) ([0986200](https://github.com/kissahq/tealeaves/commit/0986200c00a7911500bb8f96aa1259c283113a54))
* index the words in messages for a later search ([#669](https://github.com/kissahq/tealeaves/issues/669)) ([39ad8ca](https://github.com/kissahq/tealeaves/commit/39ad8cad595025cbbd9aed3b0d0a26ab9f85192a))
* long tables show 20 rows at first, and you choose how many ([#627](https://github.com/kissahq/tealeaves/issues/627)) ([1de6e67](https://github.com/kissahq/tealeaves/commit/1de6e67fa44dc829b77a8a68faa62f7d2a63f709))
* search all messages by their words ([#686](https://github.com/kissahq/tealeaves/issues/686)) ([e53655f](https://github.com/kissahq/tealeaves/commit/e53655fb7a933264986abd93ed41562c758fdee7))


### Fixes

* a contact called Team_2 leaves "team 20" whole ([#692](https://github.com/kissahq/tealeaves/issues/692)) ([4bdce74](https://github.com/kissahq/tealeaves/commit/4bdce749cabf80e7aa74487089aaac05fbd2f800))
* a contact with the surname Sun no longer holds up check tasks from a Sunday ([#637](https://github.com/kissahq/tealeaves/issues/637)) ([0eee715](https://github.com/kissahq/tealeaves/commit/0eee715cf5802c60e7ea99b9aad6d37b769b78e5))
* a date in config.yaml no longer needs quotes for the app to start ([#636](https://github.com/kissahq/tealeaves/issues/636)) ([a7c119d](https://github.com/kissahq/tealeaves/commit/a7c119d625c54af3a38c0cd4a418a0b0c26c3f76))
* a model gateway slow to list its models holds only the job that embeds ([#641](https://github.com/kissahq/tealeaves/issues/641)) ([ed91306](https://github.com/kissahq/tealeaves/commit/ed9130660b2d8fdae125aa6f145b26aff9887443))
* a person's page and You count from the right month, day and group ([#609](https://github.com/kissahq/tealeaves/issues/609)) ([4233be3](https://github.com/kissahq/tealeaves/commit/4233be30c88752ddc5391700eb107ba3bcd0f10e))
* Ask says that group chats aren't searched, and You that nothing checks the readings of you ([#626](https://github.com/kissahq/tealeaves/issues/626)) ([79a7e3e](https://github.com/kissahq/tealeaves/commit/79a7e3efc5709e382064f23b962fc919de44fdb1))
* ask whose export it is, once tealeaves knows you ([#666](https://github.com/kissahq/tealeaves/issues/666)) ([841865f](https://github.com/kissahq/tealeaves/commit/841865fdc3276e31e887d7aa77f9f3cdd888e1ea))
* Check the time zone once, against the names the database knows ([#632](https://github.com/kissahq/tealeaves/issues/632)) ([c787f8f](https://github.com/kissahq/tealeaves/commit/c787f8f99099e0c31eee361a16e47d0118f3967a))
* Checks names the outside model for the metrics that it made ([#642](https://github.com/kissahq/tealeaves/issues/642)) ([c8329fc](https://github.com/kissahq/tealeaves/commit/c8329fc8c6c1a14b83b12b52712baf6c3b327a2c))
* enlarge the text of buttons and fields, and keep the header apart on a phone ([#665](https://github.com/kissahq/tealeaves/issues/665)) ([8590559](https://github.com/kissahq/tealeaves/commit/85905597f2a767290f82c5fee26c48ab0040ccbb))
* Grafana, the agreement notebook and the MCP server count days in your time zone ([#624](https://github.com/kissahq/tealeaves/issues/624)) ([9f61ed5](https://github.com/kissahq/tealeaves/commit/9f61ed59e752d097bd00529d5b80c8cf0b938d6d))
* keep every page inside a phone's screen with enlarged text ([#659](https://github.com/kissahq/tealeaves/issues/659)) ([7bfebb8](https://github.com/kissahq/tealeaves/commit/7bfebb8b6aa2594e2d7412f3942361f372b55fc4))
* keep names replaced in more cases when people are joined, deleted or forgotten ([#681](https://github.com/kissahq/tealeaves/issues/681)) ([76fea0e](https://github.com/kissahq/tealeaves/commit/76fea0e3c31d433bfdb50931391b5e498b699194))
* months and days on pages are in your time zone, whatever the database's ([#617](https://github.com/kissahq/tealeaves/issues/617)) ([e8b1183](https://github.com/kissahq/tealeaves/commit/e8b11832a8d2f0266da30c82945609d474781ff2))
* nothing is imported while a setting that keeps chats out can't be read ([#645](https://github.com/kissahq/tealeaves/issues/645)) ([a471c5a](https://github.com/kissahq/tealeaves/commit/a471c5ac230f9dd9ea77d89ebdf662b1aca161fd))
* nothing is imported while a setting that lets chats in can't be read ([#654](https://github.com/kissahq/tealeaves/issues/654)) ([1b2d77b](https://github.com/kissahq/tealeaves/commit/1b2d77bc5296eaee60f0c56809405934baf9b179))
* pages name the line for .env, not a config.yaml that a new install doesn't have ([#620](https://github.com/kissahq/tealeaves/issues/620)) ([964756b](https://github.com/kissahq/tealeaves/commit/964756b65ac762521f883626088250ac04892245))
* read the sharing settings more strictly in a few more ways of writing them ([#661](https://github.com/kissahq/tealeaves/issues/661)) ([094eb64](https://github.com/kissahq/tealeaves/commit/094eb648bc20f014c52bfa243e8b07601c85f59d))
* read the sharing settings more strictly, and name a value that can't be read ([#657](https://github.com/kissahq/tealeaves/issues/657)) ([1d1f9c0](https://github.com/kissahq/tealeaves/commit/1d1f9c00b8749e64ff68f37b9b58d6badde7ea2f))
* replace capitalised words that could be a name for your own model outside your network too ([#676](https://github.com/kissahq/tealeaves/issues/676)) ([7bd6d33](https://github.com/kissahq/tealeaves/commit/7bd6d3317038b2241670a00e8a849cfdfb1c4574))
* say in Settings that a switch can't be read, and stop imports for a misspelled one that asks for less ([#672](https://github.com/kissahq/tealeaves/issues/672)) ([4177486](https://github.com/kissahq/tealeaves/commit/417748607e951df741ef6f90480956eb7569a326))
* say when the search model may have read names outside your network ([#680](https://github.com/kissahq/tealeaves/issues/680)) ([70bd47a](https://github.com/kissahq/tealeaves/commit/70bd47a6e93eb80b9c4c946b72295e227e25c2c4))
* Settings asks before "Use the default" clears your names ([#628](https://github.com/kissahq/tealeaves/issues/628)) ([96a5b8b](https://github.com/kissahq/tealeaves/commit/96a5b8b6e8779757db42bd4ef09ecea63d3e8f9b))
* small things from the trials of 0.13.0 ([#611](https://github.com/kissahq/tealeaves/issues/611)) ([8b6f5f8](https://github.com/kissahq/tealeaves/commit/8b6f5f882604f41549024a02cbffb3d09b350b63))
* Status says what summaries wait for, and its steps reach their end ([#608](https://github.com/kissahq/tealeaves/issues/608)) ([9ec75dd](https://github.com/kissahq/tealeaves/commit/9ec75ddeba31d193229d80aa42ae22c266518c29))
* the checks find names and phone numbers in more ways of writing them ([#678](https://github.com/kissahq/tealeaves/issues/678)) ([551dfce](https://github.com/kissahq/tealeaves/commit/551dfcee0d3eb606f6be643be2aa365a39f6dcbd))
* the checks for names cover a second rare case ([#650](https://github.com/kissahq/tealeaves/issues/650)) ([cef64d5](https://github.com/kissahq/tealeaves/commit/cef64d522650434526e4d9fd225b47086adaa1c3))
* the checks for names cover more rare cases, and hold less back for nothing ([#653](https://github.com/kissahq/tealeaves/issues/653)) ([cafdaaa](https://github.com/kissahq/tealeaves/commit/cafdaaa604526d89977ba2bff94e7dd9f7608947))
* the checks for names find them in more ways of writing them ([#667](https://github.com/kissahq/tealeaves/issues/667)) ([8ef2ab3](https://github.com/kissahq/tealeaves/commit/8ef2ab35bb928cd8b4ddcf03c6e9aa34f672571b))
* the checks for names read everything in a text that the app didn't write itself ([#644](https://github.com/kissahq/tealeaves/issues/644)) ([04e16fb](https://github.com/kissahq/tealeaves/commit/04e16fb07beaee63c2deec153773da1be3fb26a7))
* the pages and docs say that a name can be missed ([#664](https://github.com/kissahq/tealeaves/issues/664)) ([2d925a7](https://github.com/kissahq/tealeaves/commit/2d925a7502fff144d4c1202ab3b49b68bbea2a42))
* two Grafana panels no longer promise a check against ratings ([#634](https://github.com/kissahq/tealeaves/issues/634)) ([76a41ff](https://github.com/kissahq/tealeaves/commit/76a41ffddba02a42f534f3078188f7a86f1ac810))
* wait for a model or the database only as long as it helps, and take the work up again ([#689](https://github.com/kissahq/tealeaves/issues/689)) ([57fe28e](https://github.com/kissahq/tealeaves/commit/57fe28e0c9c4823323a611ebe69e35083273ab36))
* weekly backup copies are seven days apart, however long a backup takes ([#615](https://github.com/kissahq/tealeaves/issues/615)) ([5d2befd](https://github.com/kissahq/tealeaves/commit/5d2befddd6d431a81a47244eac072077737b9930))
* what is written onto a number, a name or a stand-in is replaced ([#691](https://github.com/kissahq/tealeaves/issues/691)) ([22e7ec0](https://github.com/kissahq/tealeaves/commit/22e7ec03db556cb0b8b58e7de51c47ad747dd829))


### Docs

* a quick start, a page for each feature, and questions and help ([#606](https://github.com/kissahq/tealeaves/issues/606)) ([52a68ad](https://github.com/kissahq/tealeaves/commit/52a68add0d1640dbe63769a780318014443f03ba))
* a text font, larger headings and one side menu for the website ([#607](https://github.com/kissahq/tealeaves/issues/607)) ([f6aa0ac](https://github.com/kissahq/tealeaves/commit/f6aa0acb5b68f0be8d7e8d2f04aa0e88e37c88d0))
* a version menu on the docs website ([#621](https://github.com/kissahq/tealeaves/issues/621)) ([5a74435](https://github.com/kissahq/tealeaves/commit/5a74435b462ac31dd62f116553c9167c88fbef4e))
* put what a new install needs first, and keep old notes out of the search ([#684](https://github.com/kissahq/tealeaves/issues/684)) ([0749fd7](https://github.com/kissahq/tealeaves/commit/0749fd7eb39426d3661f07870b898d6fed1c71aa))
* the website opens on the quick start and uses the width of the window ([#612](https://github.com/kissahq/tealeaves/issues/612)) ([67b400b](https://github.com/kissahq/tealeaves/commit/67b400bafd93d1a5f9c0508a23cac529b254193b))


### Dependencies

* bump fastapi from 0.168.4 to 0.168.5 ([#574](https://github.com/kissahq/tealeaves/issues/574)) ([a41677d](https://github.com/kissahq/tealeaves/commit/a41677d7accda2fec701d96e5bec8a20c4c9f1d0))

## [0.13.0](https://github.com/kissahq/tealeaves/compare/v0.12.0...v0.13.0) (2026-12-29)


### ⚠ BREAKING CHANGES

* the old MCP tool names work_list, work_next and work_submit are gone ([#581](https://github.com/kissahq/tealeaves/issues/581))

### New features

* a list of the parts of a person's page, beside the text or folded above it ([#554](https://github.com/kissahq/tealeaves/issues/554)) ([cf8cbbc](https://github.com/kissahq/tealeaves/commit/cf8cbbc62ade273cdd2d01e37ff6d8965c89be5a))
* a merge keeps what you decided about follow-ups, and is recorded ([#452](https://github.com/kissahq/tealeaves/issues/452)) ([5f24e5e](https://github.com/kissahq/tealeaves/commit/5f24e5e8b792ad005401d2a24be378e1d1b0dd95))
* a person's page starts with where you left off and what is left to do ([#388](https://github.com/kissahq/tealeaves/issues/388)) ([5b56990](https://github.com/kissahq/tealeaves/commit/5b56990ff3d4854c886f7f61a9d4dcd8f9145fa6))
* a recovery checklist says what a backup doesn't hold ([#437](https://github.com/kissahq/tealeaves/issues/437)) ([80d9f3e](https://github.com/kissahq/tealeaves/commit/80d9f3ee7178b905e71dca18bc16bb10d080d173))
* a setup list for a new install, and one set of words for what is ready ([#415](https://github.com/kissahq/tealeaves/issues/415)) ([d4ceea7](https://github.com/kissahq/tealeaves/commit/d4ceea7a1defc152e5651486049a1f6c2156a1a9))
* a start without a graphics card, models that download by themselves, and a one-file demo ([#515](https://github.com/kissahq/tealeaves/issues/515)) ([4f5987b](https://github.com/kissahq/tealeaves/commit/4f5987bdd730d0c4a4cf18f4d8cf51b53a5061c5))
* an address and a key of its own for each model ([#522](https://github.com/kissahq/tealeaves/issues/522)) ([89ac685](https://github.com/kissahq/tealeaves/commit/89ac6855432af2a091a129aa9a9d37723085e897))
* deleting a chat or forgetting someone says what can stay ([#424](https://github.com/kissahq/tealeaves/issues/424)) ([090d3e6](https://github.com/kissahq/tealeaves/commit/090d3e6d4f48a8e4d13aa18e50035cefa9449651))
* each import has a page that says what it read, added and skipped, and why ([#482](https://github.com/kissahq/tealeaves/issues/482)) ([174b23f](https://github.com/kissahq/tealeaves/commit/174b23f95726ec378bdccd6ab2c6c046e764d3e2))
* each setting's default, source and effect, on the page and in the docs ([#576](https://github.com/kissahq/tealeaves/issues/576)) ([5449813](https://github.com/kissahq/tealeaves/commit/5449813a4be4649ba0259b8b37e05d43901eac82))
* every conversation can be reached from its chat and its person ([#494](https://github.com/kissahq/tealeaves/issues/494)) ([09f90d0](https://github.com/kissahq/tealeaves/commit/09f90d0b8a91254701ba2c5543e23606a2fec12d))
* every key and the admin password can be set in .env ([#423](https://github.com/kissahq/tealeaves/issues/423)) ([58d6caa](https://github.com/kissahq/tealeaves/commit/58d6caa106a59276235fe3da835f39fb26951f46))
* follow-ups and recent conversations lead to the conversation they are from ([#385](https://github.com/kissahq/tealeaves/issues/385)) ([7ec4f32](https://github.com/kissahq/tealeaves/commit/7ec4f32218634dd353563e47098734bb8edb1d26))
* keep, close, snooze or add a follow-up, and a later run respects it ([#410](https://github.com/kissahq/tealeaves/issues/410)) ([9c1f2a4](https://github.com/kissahq/tealeaves/commit/9c1f2a4d944fee86d63f5ac85d6750dc471238fb))
* one docker folder, and an install that fits on one screen ([#381](https://github.com/kissahq/tealeaves/issues/381)) ([c7b4ec4](https://github.com/kissahq/tealeaves/commit/c7b4ec4c14f95f1071650478a8f152c2c0d78ff4))
* one way to search and filter every long list ([#421](https://github.com/kissahq/tealeaves/issues/421)) ([c37d8b7](https://github.com/kissahq/tealeaves/commit/c37d8b75741aa88441fa843ad9398c7144d525b4))
* pull a chat with one press of a switch on Chats ([#382](https://github.com/kissahq/tealeaves/issues/382)) ([2106977](https://github.com/kissahq/tealeaves/commit/21069778c9e49ffd293aa526ea25a9887455eba7))
* say a model's confidence is its own number, not a chance of being right ([#413](https://github.com/kissahq/tealeaves/issues/413)) ([a2d7a67](https://github.com/kissahq/tealeaves/commit/a2d7a6755f9fc7cfbd5a8b0aa6d8cb2e3f47b0a3))
* say models agreed on sampled examples, with how many and when ([#386](https://github.com/kissahq/tealeaves/issues/386)) ([8e7e95a](https://github.com/kissahq/tealeaves/commit/8e7e95a6b786d4a4157af668a7478f0cc8e4fc00))
* Settings shows which model does what, and the line that changes it ([#416](https://github.com/kissahq/tealeaves/issues/416)) ([615dadf](https://github.com/kissahq/tealeaves/commit/615dadfd4e9e8f9347f4d4b9bef4774f886e46f8))
* test a model before relying on it ([#516](https://github.com/kissahq/tealeaves/issues/516)) ([c596de4](https://github.com/kissahq/tealeaves/commit/c596de453b68c9f8d3ea71a9c6612357e538ad22))
* the demo has ten conversations that differ from each other ([#460](https://github.com/kissahq/tealeaves/issues/460)) ([1388bf4](https://github.com/kissahq/tealeaves/commit/1388bf42cd5334c408aa855e991b17d8ab90e5e0))
* the demo says what doesn't run, and where to start ([#531](https://github.com/kissahq/tealeaves/issues/531)) ([3066b46](https://github.com/kissahq/tealeaves/commit/3066b46a499ce23bfc507ed051e6aee4773e30d2))
* the images carry the licence text, and Status links the source ([#500](https://github.com/kissahq/tealeaves/issues/500)) ([b55a868](https://github.com/kissahq/tealeaves/commit/b55a868b12b3c48a5fa58040e16cd05f870e89ed))
* the old MCP tool names work_list, work_next and work_submit are gone ([#581](https://github.com/kissahq/tealeaves/issues/581)) ([b9bf383](https://github.com/kissahq/tealeaves/commit/b9bf383276179460fe94ebb41682d5296edf5bc9))
* the Overview starts with follow-ups and recent conversations ([#414](https://github.com/kissahq/tealeaves/issues/414)) ([79207ef](https://github.com/kissahq/tealeaves/commit/79207ef29d62f7524603918a473a785f44f35a88))
* the pages say what another model changes, and offer to make the summaries again ([#546](https://github.com/kissahq/tealeaves/issues/546)) ([e0e4f8b](https://github.com/kissahq/tealeaves/commit/e0e4f8be593b68c913d484a5307468206f8ee0c9))
* Your follow-ups come first on You, in three kinds ([#387](https://github.com/kissahq/tealeaves/issues/387)) ([e3e9e9c](https://github.com/kissahq/tealeaves/commit/e3e9e9c4bc9ff83d5c1dfb31e902a49628a12474))
* your own hours for analysis, and every schedule with its time zone and next run ([#432](https://github.com/kissahq/tealeaves/issues/432)) ([5826d6d](https://github.com/kissahq/tealeaves/commit/5826d6dfe6b25802530a1d25ee9d32385a2faef3))


### Fixes

* a backup made by hand works after the nightly one ([#473](https://github.com/kissahq/tealeaves/issues/473)) ([52af13a](https://github.com/kissahq/tealeaves/commit/52af13aeb1135af7f5b43b38bbc15418fb994563))
* a failed model call keeps the kind of error, not the model server's text ([#569](https://github.com/kissahq/tealeaves/issues/569)) ([94ef383](https://github.com/kissahq/tealeaves/commit/94ef38339f841f6598e11ad2a5514627a372e9f0))
* a first install with another MCP port, without a model, or that knows who you are says the right thing ([#590](https://github.com/kissahq/tealeaves/issues/590)) ([89a3496](https://github.com/kissahq/tealeaves/commit/89a34969c2e3457b24c054120ac1d8287ce3e1c6))
* a JSON export of one chat no longer stores your messages under a second person ([#543](https://github.com/kissahq/tealeaves/issues/543)) ([7fda697](https://github.com/kissahq/tealeaves/commit/7fda69797bab8097a7c523e52267014aebff5d6c))
* a known export uploaded again gives your name, and Forget's placeholder is no name ([#591](https://github.com/kissahq/tealeaves/issues/591)) ([f41e5d3](https://github.com/kissahq/tealeaves/commit/f41e5d339172932576eeb8d3f49766c8fe4dba6c))
* a long prompt is no longer sent when it doesn't fit the model's window ([#508](https://github.com/kissahq/tealeaves/issues/508)) ([f189204](https://github.com/kissahq/tealeaves/commit/f189204818c48d398256a6d38fb12e9cb1c4ec56))
* a message that comes in late is still checked against saved follow-ups ([#530](https://github.com/kissahq/tealeaves/issues/530)) ([8cdf25f](https://github.com/kissahq/tealeaves/commit/8cdf25fe5cb10775e2adf99420581ec9843db184))
* a missing model, or one model server that is down, holds only the jobs that need it ([#557](https://github.com/kissahq/tealeaves/issues/557)) ([1a6845e](https://github.com/kissahq/tealeaves/commit/1a6845e683b41f454081d28a04256732b910c07e))
* a name model run that is cut off keeps the model and the figure from before ([#377](https://github.com/kissahq/tealeaves/issues/377)) ([8411aa3](https://github.com/kissahq/tealeaves/commit/8411aa37331f7f80e9ad3b511cbd3ead3fec504c))
* a name right beside Chinese characters is replaced ([#527](https://github.com/kissahq/tealeaves/issues/527)) ([c14a2e7](https://github.com/kissahq/tealeaves/commit/c14a2e72939393c66aecaf552cfeafc6d0e1a0af))
* a new embedding model never searches the old model's index ([#412](https://github.com/kissahq/tealeaves/issues/412)) ([1016d29](https://github.com/kissahq/tealeaves/commit/1016d29b43dcf86263fc599eacbb769f74ea9f43))
* a night whose backup goes wrong is recorded as failed, with its reason ([#475](https://github.com/kissahq/tealeaves/issues/475)) ([8529700](https://github.com/kissahq/tealeaves/commit/8529700a3843a0a27a63daf5d927897969db739c))
* a prompt with names isn't sent once your own model is outside ([#566](https://github.com/kissahq/tealeaves/issues/566)) ([8ef1ced](https://github.com/kissahq/tealeaves/commit/8ef1cedf054db82e98b3143646fb8150698a5b6a))
* a request to the outside model says how much it holds, and its preview reads line by line ([#493](https://github.com/kissahq/tealeaves/issues/493)) ([685a7fb](https://github.com/kissahq/tealeaves/commit/685a7fbc02f9446d9d21b7f19debb99c587d7fce))
* a summary never keeps stand-ins when your own model moves while it reads ([#544](https://github.com/kissahq/tealeaves/issues/544)) ([8c61598](https://github.com/kissahq/tealeaves/commit/8c615980a49e36b6ff36b388fb4dfcfff29032e1))
* an app whose token stopped working no longer locks out the others at its address ([#498](https://github.com/kissahq/tealeaves/issues/498)) ([ba8bd68](https://github.com/kissahq/tealeaves/commit/ba8bd68800931b3f515067a49761af5f205c7ca3))
* an HTML export of a group says when it can't tell which messages are yours ([#551](https://github.com/kissahq/tealeaves/issues/551)) ([9d9e1fa](https://github.com/kissahq/tealeaves/commit/9d9e1fa65e5ff69120405f21fab5c75dcdad3dba))
* an odd number in a form no longer shows an error page ([#366](https://github.com/kissahq/tealeaves/issues/366)) ([b1bbb92](https://github.com/kissahq/tealeaves/commit/b1bbb925b1c547ccf0bbbd892d04f5890a8ef749))
* an upload that breaks off leaves no hidden copy in the inbox ([#492](https://github.com/kissahq/tealeaves/issues/492)) ([61911d7](https://github.com/kissahq/tealeaves/commit/61911d76ab5317d814ca7f9e66ee9915992dd194))
* analyse the chats an upload stored before it failed ([#518](https://github.com/kissahq/tealeaves/issues/518)) ([da8e8ad](https://github.com/kissahq/tealeaves/commit/da8e8adc5e0d51b0c629d6bdfda6b72462921f39))
* compare both models on this person, not the test over everyone ([#549](https://github.com/kissahq/tealeaves/issues/549)) ([c9e53c3](https://github.com/kissahq/tealeaves/commit/c9e53c33f49a708ee8aa65f6c67217f992c952a9))
* every word of finds that overlap is replaced ([#514](https://github.com/kissahq/tealeaves/issues/514)) ([5c89536](https://github.com/kissahq/tealeaves/commit/5c8953647ceede666b28ae7ff665a17ddcbcc5ac))
* images come from ghcr.io/kissahq/tealeaves, the repository's new home ([#440](https://github.com/kissahq/tealeaves/issues/440)) ([7eaffce](https://github.com/kissahq/tealeaves/commit/7eaffce237bbd318d958627a9a76951ecd6db71d))
* keep both uploads that have one name in the same second ([#520](https://github.com/kissahq/tealeaves/issues/520)) ([893ce12](https://github.com/kissahq/tealeaves/commit/893ce1267418e879e5969c5c707fb27f9311ed18))
* LiteLLM, Ollama and Grafana no longer contact the internet for things the app doesn't use ([#571](https://github.com/kissahq/tealeaves/issues/571)) ([decbb04](https://github.com/kissahq/tealeaves/commit/decbb04fd2208f72d8852d0d0d5a0ad048ecb770))
* long file names no longer stop the import inbox's scan ([#532](https://github.com/kissahq/tealeaves/issues/532)) ([006dd0d](https://github.com/kissahq/tealeaves/commit/006dd0d8de9279f0e14d80c9e90978d335b639dd))
* names and numbers are found the way people write them ([#563](https://github.com/kissahq/tealeaves/issues/563)) ([2b0d0b6](https://github.com/kissahq/tealeaves/commit/2b0d0b642175db706667ebe3424eac76417ab9c6))
* nothing leaves while Presidio is switched on and doesn't work ([#510](https://github.com/kissahq/tealeaves/issues/510)) ([1abad29](https://github.com/kissahq/tealeaves/commit/1abad29c6ab5aa148b231e7dfd0a1f2bcc3b19ae))
* one set of words for follow-ups and for traits, on every page and in the docs ([#556](https://github.com/kissahq/tealeaves/issues/556)) ([c5796b6](https://github.com/kissahq/tealeaves/commit/c5796b636b9a6127bf6ba047e13cb62da6c23cd4))
* only a model that surely runs on your network counts as on it ([#474](https://github.com/kissahq/tealeaves/issues/474)) ([5278c85](https://github.com/kissahq/tealeaves/commit/5278c85e2402f6fce7e4f7cd6c1642abecd4375f))
* pages name the model that wrote a summary, and a picture no longer depends on the scroll ([#561](https://github.com/kissahq/tealeaves/issues/561)) ([e276b19](https://github.com/kissahq/tealeaves/commit/e276b19535b8976547f9b84bdb04fed43db454c7))
* Postgres can read its password on every start ([#505](https://github.com/kissahq/tealeaves/issues/505)) ([a6f216a](https://github.com/kissahq/tealeaves/commit/a6f216ac0674365156c4eb186a62804aaea78a26))
* questions are always answered by your own model ([#409](https://github.com/kissahq/tealeaves/issues/409)) ([3eac5ee](https://github.com/kissahq/tealeaves/commit/3eac5ee5473884565430b635d3cc60d71b5587df))
* questions are answered while summaries are written, and no outside call is paid for twice ([#564](https://github.com/kissahq/tealeaves/issues/564)) ([2b5fe2f](https://github.com/kissahq/tealeaves/commit/2b5fe2fe8e9e5b13d824297c4264b046326ef4b6))
* Requests names what went to the outside model as the rest of the page does ([#445](https://github.com/kissahq/tealeaves/issues/445)) ([3a3da85](https://github.com/kissahq/tealeaves/commit/3a3da85d6a60b1fa2fdce817bdc64b4ecfc388b4))
* signing in with the password works in a browser again ([#427](https://github.com/kissahq/tealeaves/issues/427)) ([c50b026](https://github.com/kissahq/tealeaves/commit/c50b026e718b82d16dc5e597bfea400e18a7a62a))
* Status figures that never finished or misled on a new install ([#446](https://github.com/kissahq/tealeaves/issues/446)) ([5bf09b3](https://github.com/kissahq/tealeaves/commit/5bf09b3a2f252ecfddcc7aa0c72de76551e5f773))
* text that the privacy gate lets out gets every check that was measured ([#486](https://github.com/kissahq/tealeaves/issues/486)) ([d8f66cc](https://github.com/kissahq/tealeaves/commit/d8f66cce79614e94ac85c29f9ec575a734bddf69))
* text with names goes only to models on your network ([#444](https://github.com/kissahq/tealeaves/issues/444)) ([589bcd0](https://github.com/kissahq/tealeaves/commit/589bcd0f61dc09ab17032605e858a10718fd1499))
* the event form stays inside the page with a wider font ([#420](https://github.com/kissahq/tealeaves/issues/420)) ([78749ce](https://github.com/kissahq/tealeaves/commit/78749ce065740a625fdcf4a75656e887ed0980b3))
* the log and a job's error leave out the password of an address ([#497](https://github.com/kissahq/tealeaves/issues/497)) ([583c044](https://github.com/kissahq/tealeaves/commit/583c0449fbc30d01231e8d01dc0023c68cf2e89e))
* the note beside a failed export says what went wrong without quoting a message ([#491](https://github.com/kissahq/tealeaves/issues/491)) ([195533e](https://github.com/kissahq/tealeaves/commit/195533ea52720d6d600e915ed00513c0f6c16160))
* the pages say what your own model reads and where, also when that isn't known ([#570](https://github.com/kissahq/tealeaves/issues/570)) ([9282bf6](https://github.com/kissahq/tealeaves/commit/9282bf6aca097f0d3d3f8e3ea9211baf49325db3))
* the pieces of a long text overlap with or without spaces ([#513](https://github.com/kissahq/tealeaves/issues/513)) ([247538c](https://github.com/kissahq/tealeaves/commit/247538c2de38339a0cf3e994360a7453da34519c))
* the privacy checks notice another model behind the same name ([#509](https://github.com/kissahq/tealeaves/issues/509)) ([168c37e](https://github.com/kissahq/tealeaves/commit/168c37efe5c45a0669b57513c01d7ed35c27c175))
* topics from the outside model are kept when the gateway is slow at the last step ([#512](https://github.com/kissahq/tealeaves/issues/512)) ([ae19fe5](https://github.com/kissahq/tealeaves/commit/ae19fe5b6337033fe1364cd64d60bd0beca7f72e))
* what is deleted or forgotten stays gone, and the logs have no names ([#592](https://github.com/kissahq/tealeaves/issues/592)) ([229cb82](https://github.com/kissahq/tealeaves/commit/229cb82743ea1afc70bdcda28bee0e1a4c232acc))
* your own model reads stand-ins while the app can't tell where it runs ([#553](https://github.com/kissahq/tealeaves/issues/553)) ([ec672b5](https://github.com/kissahq/tealeaves/commit/ec672b536ec4ec4a383ea47d72ff1fc192ffb279))
* your own name is replaced without a setting, and two new names at once get two stand-ins ([#573](https://github.com/kissahq/tealeaves/issues/573)) ([230f781](https://github.com/kissahq/tealeaves/commit/230f781b03a19a58d996122295c63e1c672f5873))


### Docs

* 0.14.0 comes between 0.13.0 and 1.0.0 ([#507](https://github.com/kissahq/tealeaves/issues/507)) ([d1ac940](https://github.com/kissahq/tealeaves/commit/d1ac94082285b22b73b76afb4152c32b338aef95))
* a shorter README, with pictures of the app and plain words on privacy ([#577](https://github.com/kissahq/tealeaves/issues/577)) ([78bd5cd](https://github.com/kissahq/tealeaves/commit/78bd5cddff166805f1113fb05193e9fde6010d6d))
* a website for the docs, at tealeaves.pages.dev ([#383](https://github.com/kissahq/tealeaves/issues/383)) ([e114f34](https://github.com/kissahq/tealeaves/commit/e114f34d487932420e83412558c60488bd7bd41c))
* sort the docs by who reads them, and bring the old ones up to date ([#376](https://github.com/kissahq/tealeaves/issues/376)) ([e1416f4](https://github.com/kissahq/tealeaves/commit/e1416f4ac5b698a05bdd3483faf45d50dcd01638))
* tealeaves is under the AGPL, with a security policy and a contributing guide ([#441](https://github.com/kissahq/tealeaves/issues/441)) ([55033f6](https://github.com/kissahq/tealeaves/commit/55033f6504b8a6ded7dc703145da4bc75c307c6c))
* the demo has a page on the website ([#499](https://github.com/kissahq/tealeaves/issues/499)) ([51c9358](https://github.com/kissahq/tealeaves/commit/51c93588cda4341b665c51ba3c14bc8953ef9e33))
* the install's download command works with the newest release ([#398](https://github.com/kissahq/tealeaves/issues/398)) ([ebb0403](https://github.com/kissahq/tealeaves/commit/ebb04035a8fcb783cb4541ba3259700d8b1b1a91))
* the shared rules are in AGENTS.md, for every coding agent ([#495](https://github.com/kissahq/tealeaves/issues/495)) ([40cf7af](https://github.com/kissahq/tealeaves/commit/40cf7af0c8ea0cce0e1f2549c8e621f49ca1e96a))
* the table of models says what each does and whether you need it ([#496](https://github.com/kissahq/tealeaves/issues/496)) ([68a98df](https://github.com/kissahq/tealeaves/commit/68a98df24deb6f4c63f1d868e2d7693511822245))
* the updating pages say how to get past two faults that stop a backup ([#582](https://github.com/kissahq/tealeaves/issues/582)) ([c1f433c](https://github.com/kissahq/tealeaves/commit/c1f433c0479e7c8711e358971241ddc089271d04))
* updating from any older version, going back, and what to do after a restore ([#540](https://github.com/kissahq/tealeaves/issues/540)) ([2211bc3](https://github.com/kissahq/tealeaves/commit/2211bc31ea9b8d30e2ffd5f7d090e9c20de1508f))
* what a first install didn't say, from download sizes to outside connections ([#523](https://github.com/kissahq/tealeaves/issues/523)) ([6162f62](https://github.com/kissahq/tealeaves/commit/6162f62a3424b3aac0882d1470983d848feddeba))
* what a major, minor and patch release may change, and clearer issue and PR forms ([#539](https://github.com/kissahq/tealeaves/issues/539)) ([fda0abb](https://github.com/kissahq/tealeaves/commit/fda0abbffe3b63b1bc9290f046a0fc1dd3ad1650))


### Dependencies

* Bump the images group across 2 directories with 1 update ([#517](https://github.com/kissahq/tealeaves/issues/517)) ([47599fd](https://github.com/kissahq/tealeaves/commit/47599fd6bbc488ba6d7331d556450b8e1168b6f7))
* move the GPU image to PyTorch 2.14.1 for CUDA 13.2 ([#379](https://github.com/kissahq/tealeaves/issues/379)) ([9ada964](https://github.com/kissahq/tealeaves/commit/9ada964d5067724c387052be010de7eee884a26a))

## [0.12.0](https://github.com/alphyriver/tealeaves/compare/v0.11.0...v0.12.0) (2026-12-26)


### ⚠ BREAKING CHANGES

* Postgres 16 data is upgraded by 0.11.0 and older only ([#371](https://github.com/alphyriver/tealeaves/issues/371))

### New features

* a danger style for destructive buttons, and status tags on Checks ([#267](https://github.com/alphyriver/tealeaves/issues/267)) ([20f43fe](https://github.com/alphyriver/tealeaves/commit/20f43feb3a2e4a4c32b5ecf98948bb0a0edf0b09))
* contents in five labelled groups, with permanent redirects ([#259](https://github.com/alphyriver/tealeaves/issues/259)) ([aafd6f7](https://github.com/alphyriver/tealeaves/commit/aafd6f757f9087106de33f3286ff71ace020fbac))
* Forget keeps salted hashes of name forms so training leaves their mentions out ([#268](https://github.com/alphyriver/tealeaves/issues/268)) ([bdb191d](https://github.com/alphyriver/tealeaves/commit/bdb191d236d41c64ae08bc53c31743e01b340c48))
* make every page work by keyboard, by screen reader and on a narrow phone ([#367](https://github.com/alphyriver/tealeaves/issues/367)) ([51bf883](https://github.com/alphyriver/tealeaves/commit/51bf88382ef27e7e8f130c4a27b84858dff9dac3))
* measure a trained name model in groups on a small archive ([#344](https://github.com/alphyriver/tealeaves/issues/344)) ([2fb6684](https://github.com/alphyriver/tealeaves/commit/2fb66847ab39e25b92149373af4a2931988c250c))
* motion that explains a change, with three speeds and one curve ([#274](https://github.com/alphyriver/tealeaves/issues/274)) ([a81be08](https://github.com/alphyriver/tealeaves/commit/a81be0867c19ff4059d7000cef1f83a741e5b7b0))
* name the MCP check tools check_* again, with the work_* names retired until 0.13.0 ([#266](https://github.com/alphyriver/tealeaves/issues/266)) ([15d5c24](https://github.com/alphyriver/tealeaves/commit/15d5c24be685b36ea9ddffa21ca63c0cdd0e5dc2))
* one list of chats, and Add chats for Telegram and uploads ([#308](https://github.com/alphyriver/tealeaves/issues/308)) ([ffa2fd7](https://github.com/alphyriver/tealeaves/commit/ffa2fd73ae744f7ebd3667f5bfa2c95a53e68890))
* one look for buttons, tables, tags and folds, and a one-line top bar on phones ([#353](https://github.com/alphyriver/tealeaves/issues/353)) ([bfe3806](https://github.com/alphyriver/tealeaves/commit/bfe380607d4cdec878c52517924fa6227086df2c))
* optional S3 storage for profile pictures, encrypted with a key per picture ([#273](https://github.com/alphyriver/tealeaves/issues/273)) ([2bc8bf9](https://github.com/alphyriver/tealeaves/commit/2bc8bf9f16e4858c7aee03925fa1732b474c1411))
* page every long list instead of Show all opening it whole ([#272](https://github.com/alphyriver/tealeaves/issues/272)) ([f79617c](https://github.com/alphyriver/tealeaves/commit/f79617c1b1981ce9e174514f9e053de429ad779a))
* People acts on selected rows ([#299](https://github.com/alphyriver/tealeaves/issues/299)) ([c5a6495](https://github.com/alphyriver/tealeaves/commit/c5a6495909e2ba7bd345ac693f2950a5c4df0122))
* Postgres 16 data is upgraded by 0.11.0 and older only ([#371](https://github.com/alphyriver/tealeaves/issues/371)) ([2b7b961](https://github.com/alphyriver/tealeaves/commit/2b7b96177e5ec2e6c1aa0a8e00911e95b94f7083))
* profile pictures from Telegram, with initials where there are none ([#263](https://github.com/alphyriver/tealeaves/issues/263)) ([5376d46](https://github.com/alphyriver/tealeaves/commit/5376d46ec9160a1de1e9f6d350931fd77f1dcdb3))
* requests to the outside model wait until every privacy check passes ([#310](https://github.com/alphyriver/tealeaves/issues/310)) ([1f32027](https://github.com/alphyriver/tealeaves/commit/1f3202758be8c102c83a16bb69b92b54b3642361))
* say when a model read only part of a conversation ([#313](https://github.com/alphyriver/tealeaves/issues/313)) ([cc77da3](https://github.com/alphyriver/tealeaves/commit/cc77da3a45f7abf0f73dd8fc6db708a8eef0b536))
* set any setting from the environment, with a production compose example and an install guide ([#298](https://github.com/alphyriver/tealeaves/issues/298)) ([dc34753](https://github.com/alphyriver/tealeaves/commit/dc34753210455cacc5b49845a0ca26ea617ef9de))
* Settings in five sections, with a bar that counts unsaved changes ([#342](https://github.com/alphyriver/tealeaves/issues/342)) ([59bdebd](https://github.com/alphyriver/tealeaves/commit/59bdebdec4220262d85abefc092ad7c544f2bae0))
* shorter, clearer page names in the menu, with no old names left behind ([#362](https://github.com/alphyriver/tealeaves/issues/362)) ([4454c2b](https://github.com/alphyriver/tealeaves/commit/4454c2b873c6275cecfb74c052233c6b37722e4b))
* the Overview as the home page, with Status under System ([#264](https://github.com/alphyriver/tealeaves/issues/264)) ([8910a23](https://github.com/alphyriver/tealeaves/commit/8910a2325d4e355e910c32df49334f60bf482671))
* the tealeaves logo in the app, the browser tab and the README ([#304](https://github.com/alphyriver/tealeaves/issues/304)) ([d829f25](https://github.com/alphyriver/tealeaves/commit/d829f25b01d45f9324ab1fa7fcc06e9c47f61d8a))
* Waiting and sent, and Connected apps, in place of Privacy and Integrations ([#345](https://github.com/alphyriver/tealeaves/issues/345)) ([765ff60](https://github.com/alphyriver/tealeaves/commit/765ff605d4e60d4612e0ea387284e642019ed6df))
* what 1.x keeps stable, with a deprecation rule and tests ([#261](https://github.com/alphyriver/tealeaves/issues/261)) ([d592fbb](https://github.com/alphyriver/tealeaves/commit/d592fbb01b59416c8f1dd01bbad9d6bfd6a9e6f6))


### Fixes

* a backup restores on a new, empty server ([#306](https://github.com/alphyriver/tealeaves/issues/306)) ([ae5f149](https://github.com/alphyriver/tealeaves/commit/ae5f1493483f0cb06bdb866d3c6bf8e2838df74b))
* a chat you keep out or delete also takes what was made from it ([#317](https://github.com/alphyriver/tealeaves/issues/317)) ([ee52d12](https://github.com/alphyriver/tealeaves/commit/ee52d1224ec0de54c9e51df2013f24e9a6ec5130))
* a job that is always too slow for the model fails after three tries ([#340](https://github.com/alphyriver/tealeaves/issues/340)) ([ad2c492](https://github.com/alphyriver/tealeaves/commit/ad2c4925551396641db3be2339933a94ec4c2f14))
* a name held out of training no longer reaches it inside a longer name ([#359](https://github.com/alphyriver/tealeaves/issues/359)) ([208dc7d](https://github.com/alphyriver/tealeaves/commit/208dc7db8802aa5c86a02c13fa1c982b06e53b82))
* a request over the monthly budget waits until it fits ([#325](https://github.com/alphyriver/tealeaves/issues/325)) ([3672b80](https://github.com/alphyriver/tealeaves/commit/3672b8051a173aab204dca8c3d03c983c53d7aa7))
* Ask cites the summary text it actually read ([#278](https://github.com/alphyriver/tealeaves/issues/278)) ([#301](https://github.com/alphyriver/tealeaves/issues/301)) ([a8ab7f0](https://github.com/alphyriver/tealeaves/commit/a8ab7f008ffae6bf3f2819e88d380b95cf306f64))
* Ask keeps the question out of addresses and counts what it can search ([#311](https://github.com/alphyriver/tealeaves/issues/311)) ([dd03910](https://github.com/alphyriver/tealeaves/commit/dd03910af6afcf06d4a3bec8e4b49743fef11ee1))
* close five ways a name could get past the anonymiser ([#253](https://github.com/alphyriver/tealeaves/issues/253)) ([b427f50](https://github.com/alphyriver/tealeaves/commit/b427f50a70cd1f35d0363ff950d975a94fe316b9))
* count days and months in your timezone; give refused exports a reason code ([#247](https://github.com/alphyriver/tealeaves/issues/247)) ([a9353bf](https://github.com/alphyriver/tealeaves/commit/a9353bf9bbe405a99a103d979d4cc629cee43339))
* end sessions that outlive single sign-on or a group change ([#254](https://github.com/alphyriver/tealeaves/issues/254)) ([c8d8c6e](https://github.com/alphyriver/tealeaves/commit/c8d8c6e62d7f54cd1d08bbe1353c30e5d6aa4e6e))
* fetch a profile picture again when S3 has lost it ([#303](https://github.com/alphyriver/tealeaves/issues/303)) ([75e7fa4](https://github.com/alphyriver/tealeaves/commit/75e7fa4cba73cad9e34f7692a25eafae22fe4133))
* Forget and chat delete remove held approval previews ([#275](https://github.com/alphyriver/tealeaves/issues/275)) ([#302](https://github.com/alphyriver/tealeaves/issues/302)) ([1dab23f](https://github.com/alphyriver/tealeaves/commit/1dab23f06e7c49e5bc65a625a9cddf9827c76e8e))
* Grafana and People leave out chats that aren't analysed ([#319](https://github.com/alphyriver/tealeaves/issues/319)) ([b661df6](https://github.com/alphyriver/tealeaves/commit/b661df61b7573a503f35fe8a3207c2cbe6cf953e))
* keep a confirmed group size through later imports ([#244](https://github.com/alphyriver/tealeaves/issues/244)) ([c0e0d32](https://github.com/alphyriver/tealeaves/commit/c0e0d32deb28a6f02c421c4c14bb7d6070668ee7))
* keep the privacy gate shut for a name model trained on another archive ([#314](https://github.com/alphyriver/tealeaves/issues/314)) ([8751aff](https://github.com/alphyriver/tealeaves/commit/8751aff0c1760bba2bb94eca4e481289a9ff5f2f))
* leave excluded chats out of open loops, topics and labels ([#243](https://github.com/alphyriver/tealeaves/issues/243)) ([e6e7c2b](https://github.com/alphyriver/tealeaves/commit/e6e7c2b5a7b6a6ee15d59ba8db9cfbc8593eb1e0)), refs [#237](https://github.com/alphyriver/tealeaves/issues/237)
* **mcp:** leave free text out of the profiles and open loops while the privacy gate is shut ([#242](https://github.com/alphyriver/tealeaves/issues/242)) ([ec07297](https://github.com/alphyriver/tealeaves/commit/ec0729718b13e867edb5e760816f552f97228081))
* name every value in a Settings row that holds several ([#230](https://github.com/alphyriver/tealeaves/issues/230)) ([e43afed](https://github.com/alphyriver/tealeaves/commit/e43afed64a2453c17cdeec25561c03a560566998))
* one check for the addresses a form can send you back to ([#364](https://github.com/alphyriver/tealeaves/issues/364)) ([f19cbd4](https://github.com/alphyriver/tealeaves/commit/f19cbd4659f814815b0c3b54af07fa3bc3f69d07))
* one conversation the model can't summarise doesn't hold up its chat ([#346](https://github.com/alphyriver/tealeaves/issues/346)) ([e11d034](https://github.com/alphyriver/tealeaves/commit/e11d034a332de04463194a5da9c255314877868b))
* recovery after an interrupted import also rebuilds chats whose messages were only edited ([#300](https://github.com/alphyriver/tealeaves/issues/300)) ([04ff5c3](https://github.com/alphyriver/tealeaves/commit/04ff5c3fe399889b762389249cd648b8d9086888))
* retire older findings when a rerun finds nothing ([#248](https://github.com/alphyriver/tealeaves/issues/248)) ([1073761](https://github.com/alphyriver/tealeaves/commit/1073761ba8aa6c483be7f405b2b42ed432ab1669))
* say when the name model predates a Forget, and leave no weights after a failed run ([#257](https://github.com/alphyriver/tealeaves/issues/257)) ([8cce5e9](https://github.com/alphyriver/tealeaves/commit/8cce5e943693495734d050e10d4015a73766eeb7))
* self-disclosure and your totals leave out chats you keep out ([#318](https://github.com/alphyriver/tealeaves/issues/318)) ([34adc11](https://github.com/alphyriver/tealeaves/commit/34adc11fe5caa45f1ef810fdfda8b037e48912ae))
* small fixes from the code review (worker, jobs, analysis, pages, import) ([#246](https://github.com/alphyriver/tealeaves/issues/246)) ([02da1d0](https://github.com/alphyriver/tealeaves/commit/02da1d0c3c9e2971ef2d0886b8831deac97eb16e))
* small sign-in and MCP fixes from the review ([#256](https://github.com/alphyriver/tealeaves/issues/256)) ([b41f14b](https://github.com/alphyriver/tealeaves/commit/b41f14b586b1c0ef8fd312fd03275c29a07ad991))
* the backup service keeps as many copies as .env says ([#332](https://github.com/alphyriver/tealeaves/issues/332)) ([5c3e50c](https://github.com/alphyriver/tealeaves/commit/5c3e50cf94f98cb5bc70931ad3e46ce675582f87))
* the bundled Ollama can start without an NVIDIA GPU ([#333](https://github.com/alphyriver/tealeaves/issues/333)) ([42a4f8b](https://github.com/alphyriver/tealeaves/commit/42a4f8b08b5657ef43904b258b9504f9c2c17773))
* the install guide downloads its files from the release, not from main ([#335](https://github.com/alphyriver/tealeaves/issues/335)) ([c9ad171](https://github.com/alphyriver/tealeaves/commit/c9ad171568ce569f807f4ae3138c290fc2fcaf11))
* the Overview counts only what is open, and says what jobs wait for ([#336](https://github.com/alphyriver/tealeaves/issues/336)) ([3eeab39](https://github.com/alphyriver/tealeaves/commit/3eeab391d9774343eca801f1223f3a61146d8cf6))
* the privacy gate counts only names the model never saw, as it is set up now ([#361](https://github.com/alphyriver/tealeaves/issues/361)) ([99a4756](https://github.com/alphyriver/tealeaves/commit/99a4756400d522857ebf98b51c1d54bfc72626f8))
* **worker:** reconnect after a lost database instead of stopping the queue ([#245](https://github.com/alphyriver/tealeaves/issues/245)) ([64d9a4a](https://github.com/alphyriver/tealeaves/commit/64d9a4ae5a118c7f579d7e9a0a7a4869ff3e7767))


### Performance

* several long conversations at once no longer take the MCP server past 1 GB ([#349](https://github.com/alphyriver/tealeaves/issues/349)) ([0579bf3](https://github.com/alphyriver/tealeaves/commit/0579bf360ebe0590317ff59110dec92e5ab7fb0a))
* start Postgres with 256 MB of shared buffers ([#262](https://github.com/alphyriver/tealeaves/issues/262)) ([eb9c4ad](https://github.com/alphyriver/tealeaves/commit/eb9c4ad9c9f83a4e1ac3b45b64af8e9cc5b51864))
* write import rows only when they change, and run the Privacy example only when asked ([#260](https://github.com/alphyriver/tealeaves/issues/260)) ([97f169c](https://github.com/alphyriver/tealeaves/commit/97f169cab420083e345af946ed77a377a298626b))


### Docs

* from 1.0.0 a retired name works until the next major release ([#305](https://github.com/alphyriver/tealeaves/issues/305)) ([9f81870](https://github.com/alphyriver/tealeaves/commit/9f81870fe5659c6ceffcf12568bbbd9b13881e8b))


### Dependencies

* bump LiteLLM to 1.115.1 and Grafana to 13.4.1 ([#360](https://github.com/alphyriver/tealeaves/issues/360)) ([bc0671f](https://github.com/alphyriver/tealeaves/commit/bc0671fa3051860fc1b3e7cbb03d2cfcf623d166))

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
