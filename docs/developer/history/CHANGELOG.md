> **No longer current.** Kept as a record of how tealeaves was planned, with the names and paths of that time. For today's app, see the [release notes](https://github.com/alphyriver/tealeaves/blob/main/CHANGELOG.md).

# tealeaves docs: changelog

Live docs (working copies):

- Draft architecture: https://claude.ai/artifact/Ep3ByMw92BoajnckD32pyG
- Design doc: https://claude.ai/artifact/HDt5CsVKganpsYFEq3nk2t

Snapshots in this folder are named YYYY-MM-DD_<doc>.md. A new snapshot and a line here are added whenever either doc changes materially. Times are Singapore time.

## 2026-12-18

### Draft architecture
- 13:50 First draft: goals, open-source references, architecture diagram, connectors per platform, data model, metrics, local LLM work, RAG, MCP, n8n, research tracks (game videos, modalities, relationship tagging, psychology papers), gaps and open questions.
- 14:06 Switched to exports only (no live sync, retrospective analysis). Added the optional, experimental ego social graph. Made anonymising core, with a new "Analysis routes and anonymising" section: local LLM or Claude, pseudonyms, preview, exclude list, outbound log. Public dataset moved to far later.
- 14:12 Added "Automated exports": WhatsApp nightly local backup via Syncthing plus wa-crypt-tools, Telegram nightly API pull or Desktop export, Instagram manual download. Noted that a password-protected WhatsApp backup cannot be decrypted offline; options table with the 64-digit key recommended.
- 14:15 Phasing: Telegram proof of concept first, WhatsApp backup route and Instagram import in v1, voice and calls in phase 2.
- Snapshot: 2026-12-18_draft-architecture.md (revision 52). The draft is frozen; further work goes into the design doc.

### Design doc
- 14:16 to 14:21 First version, build-ready for the Telegram proof of concept: overview and POC scope, components and containers with diagram, Postgres schema (18 tables), Telegram import and dedupe, anonymising layer, LLM routing through LiteLLM, metrics catalogue (VictoriaMetrics vs Postgres), MCP tools, Grafana dashboards, YAML config, security and privacy, phases after the POC with acceptance checks, nine open decisions.
- 14:18 Added the Self profile (asked for while the first version was being written) for the account owner: same metrics as contacts plus style shift by person, reply speed by person, self-disclosure, open loops owed, change over time. Owner shown by name locally and as "Self" in anything sent to Claude. self_profile job, MCP tool and Grafana dashboard added to the POC.
- 14:29 Grafana section rewritten: seven dashboards (Overview, Person, Compare people, Self, Topics and memory, Social graph later, Pipeline), about 60 panels, each with visual type and data source. Added life-event annotations (one small table) and two community plugins (Business Charts, calendar heatmap). POC criteria and acceptance checks updated to six dashboards.
- Snapshot: 2026-12-18_design-doc.md (revision 18).

- 14:33 Decisions recorded: all nine settled (Desktop export first, eventually everyone on Telegram with the POC starting at 10 to 20 people plus Self, group limit 50, test two ~14B models, whole history, approve each Claude job type once, small web UI, extra rating frameworks, WhatsApp key switch after the POC). "Open decisions" replaced by a "Decisions" section with a plan for scaling to all Telegram contacts. New "Ratings and labels" section: Big Five, communication style, LIWC-style dimensions, responsiveness, politeness, self-disclosure, Schwartz values, humour styles and conflict handling, each tagged with research support; MBTI, dark-triad, attachment style and anything diagnostic left out.
- Snapshot: 2026-12-18_design-doc_v2.md (revision 19).

### Telegram POC build
- 15:40 Proof of concept built in ../app/ and tested on synthetic data. The live design doc was not changed; differences from revision 19 are recorded in 2026-12-18_poc-build-notes.md: Desktop export as the main route with the API pull off by default, three schema additions (outbound_pending, llm_usage, settings.source), one ECharts plugin for radar and calendar, the topics stream graph left out, anonymiser handling of name parts, common-word surnames, places and street addresses, approve-type releasing waiting payloads, and how metrics are pushed to VictoriaMetrics.

### Research docs and stock-take
- 16:21 Added living docs to the repo's `docs/` (architecture.md, metrics-reference.md, privacy.md, stock-take.md) and rewrote the top-level README. The metrics reference ties every metric and rating to its research, with evidence strength and what could check or replace it. Found while writing: Chinese two-character function words never match in style matching, formality uses weak marker lists, four metrics have no research basis as signals, conflict handling has no text-based validation. Dated copies: 2026-12-18_architecture.md, 2026-12-18_metrics-reference.md, 2026-12-18_2026-12-18_privacy.md, 2026-12-18_stock-take.md.

### Chinese function words and run records
- 17:05 Style matching now matches Chinese multi-character function words (我们, 但是, 因为, 所以, 没有, 一些, 很多) as one word, by longest match in `analysis/text.py`; metric definition version 2. Added analysis-run records: migration 003 (`analysis_runs`, `run_id` on rollups and findings, `metric_rollups_history`), `runs.py`, the commit passed in at image build, and Ollama model digests on LLM runs. First pytest unit tests in `tests/test_text_and_runs.py`. Updated stock-take, metrics reference, architecture and README. Dated copies: 2026-12-18_stock-take.md, 2026-12-18_metrics-reference.md, 2026-12-18_2026-12-18_architecture.md (replacing the 16:21 copies).

### Bring your own model server
- 17:20 The bundled Ollama is now optional (`--profile ollama`). Any OpenAI-compatible model server (llama.cpp's llama-server, vLLM) can take its place: `litellm/config.openai-compatible.yaml`, chosen with `LITELLM_CONFIG`, with its key in `secrets/model_server_api_key`. New setting `llm.model_server` (`kind`: ollama, openai or none, and `url`); `llm.ollama_url` still works as the older name. LLM run records now store the model server's model list under `model_server` (Ollama digests, or for llama.cpp the model ids with their preset's model source and settings) instead of `ollama`, plus LiteLLM's alias-to-model routes under `litellm`, since a LiteLLM config of your own is outside the recorded commit. Unit tests in `tests/test_model_server.py`.

### GPU through the NVIDIA runtime
- 17:30 The worker and Ollama get the GPU through `runtime: nvidia` instead of `deploy.resources.reservations.devices`. With the old way, on a host with the systemd cgroup driver, a `systemctl daemon-reload` revokes the GPU from running containers ("Failed to initialize NVML: Unknown Error") while they keep running. Setup now checks that the `nvidia` runtime is registered with Docker.

### Automated releases
- 17:30 Added an automated release process (proposed in a pull request). Merging a version bump made with `app/tools/release.py bump` runs the tests, builds and pushes `ghcr.io/alphyriver/tealeaves` and `tealeaves-gpu` with the commit baked in, then tags `vX.Y.Z` and creates a GitHub release with the image digests and the merged pull requests. CI now runs the unit tests, a version check, `docker compose config` and a base image build on every pull request. The compose file can run released images through `TEALEAVES_IMAGE` and `TEALEAVES_TAG`. How to cut and run a release: `docs/releasing.md`.

### Release v0.1.1
- 17:49 Version 0.1.1: a secret whose file name has a dot (`pseudonym.key`, `session.key`) is also found with underscores (`pseudonym_key`, `session_key`), for secret stores that only allow letters, digits and underscores in file names. The name as given wins when both exist. Nothing changes for existing setups. The web UI can also refuse requests that skip the sign-in proxy: with `API_TRUSTED_PROXIES` (addresses or networks the proxy connects from) and `API_AUTH_HEADER` (the header it sets once someone has signed in) set, anything else gets 403, apart from loopback health checks (`chatanalysis/api/guard.py`, tests in `tests/test_api_guard.py`); both unset, nothing changes. The GitHub release lists the merged pull requests and the image digests.

### Release pull requests
- 17:55 First release, v0.1.0, published with its two images. Releases now come from release-please (proposed in a pull request): it keeps a release pull request open that bumps the version and writes the notes from conventional pull request titles, and merging it tags, builds the images and publishes the release. Release notes now live in the top-level `CHANGELOG.md`, starting with v0.1.0. `app/tools/release.py` keeps only its version check. Setup and commit message types: `docs/releasing.md`.

## 2026-12-19

### Renamed to tealeaves
- 00:40 The app is now called tealeaves everywhere, not just in its image names (proposed in a pull request). The Python package and CLI are `tealeaves` (`python -m tealeaves api`), the MCP server reports itself as `tealeaves`, and the web UI, Grafana folder, dashboards (`tealeaves-overview` and the rest), datasource uids (`tealeaves-vm`, `tealeaves-pg`) and metric names (`tealeaves_messages_total` and the rest) follow. The Postgres database and role are `tealeaves`, the config path variable is `TEALEAVES_CONFIG`, Grafana's are `TEALEAVES_VM_URL` and `TEALEAVES_PG_HOST`, and the default secrets folder is `/run/secrets/tealeaves`. Chat, message and person tables keep their names. Existing installs need the database renamed (or recreated) and their compose environment updated; the dated design docs keep the old name.

### Zip uploads and HTML exports
- 00:55 Telegram Desktop exports can be imported as a .zip, uploaded on the status page or dropped in the inbox, and exports in HTML format are read too (proposed in a pull request). From a zip only the chat files are extracted (`result.json`, or `messages*.html` for each chat), with unsafe member names ignored and the extracted size capped while copying (`import.max_extract_bytes`, 2 GiB); the zip then moves to `inbox/done/`. An export folder dropped in the inbox works the same way. HTML exports carry real message ids but only names for people and chats, so chats are keyed by title and people by name: they dedupe against later HTML imports but not against JSON exports or the API pull, and edits aren't recorded. In a one-to-one chat the other sender name is taken as yours; for group chats, set `me.names` (now on the settings page). Tested on a real single-chat HTML export: every message, reply link and media item came through, and a second import of the same zip was recognised as a duplicate.

### Telegram login and chat picker in the web UI
- 01:20 The Telegram API pull no longer needs a terminal (proposed in a pull request). A new Telegram page logs in with phone number, code and two-step password, each step a separate request: the half-made session, phone number and phone_code_hash are kept in the new telegram_account table between steps (migration 005), encrypted with session.key like the finished session, and lapse after 15 minutes; the password is never stored. The page lists your chats (telegram_dialogs) and chooses what the pull fetches with `import.platforms.telegram.selection`: all, only the chats ticked under Pull, or all except those ticked under Skip, keeping both lists. "Pull now" sets a flag the importer picks up within a minute, and the nightly pull is a tick box. Logging out ends the session on Telegram's side. Every form post must now come from the app's own pages (an Origin/Referer check), since one of them can log your account in. The pull also records each chat it sees, so new chats appear on the page. A session file from the old terminal login is still read when the database has none.

### Editorial redesign of the web UI
- 02:10 The web UI reads like a journal (proposed in a pull request). One stylesheet (`api/static/tealeaves.css`) replaces the inline styles: paper-and-tea colours, light and dark following the system setting, and Newsreader for titles, names and prose (bundled under the SIL Open Font License, so nothing loads from outside). Navigation is a table of contents down the side, with counts for tracked people, analysed chats and life events, and waiting approvals marked; on a phone it folds away. Every page has a title and a one-sentence introduction, and the Status page opens with a sentence instead of a row of counts. People is now a list of names, each linking to a new profile page (`/people/{id}`): a sentence on how long and how much you've talked, then what you talk about (topics), what's left open (open loops, yours hollow and theirs filled), how they come across (label ratings as 1 to 5 marks, with interests and values), and recent conversations with their dates in the margin, built from findings already stored. Nicknames and Forget moved to the profile page. Checked in a local stack with synthetic data, light and dark, desktop and phone widths.

### Forget, on a shared VictoriaMetrics
- 03:05 Forgetting a person now deletes only tealeaves' own series for them (`job=~"tealeaves_.*"` and their `person` token), not every series with that `person` label (proposed in a pull request). It matters once tealeaves writes to a VictoriaMetrics that other exporters share.
