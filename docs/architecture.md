# Architecture overview

A short map of how tealeaves fits together. The full design, with every table, metric and dashboard, is the design doc (snapshot `2026-12-18_design-doc_v2.md`); where the code differs, see `2026-12-18_poc-build-notes.md`.

## Flow

```
 Telegram Desktop export ─┐
 (nightly API pull, off) ─┤
                          ▼
                     importer ──► Postgres (pgvector)
                                   │  messages, sessions, scores,
                                   │  rollups, findings, pseudonyms
                                   ▼
                     worker (GPU) ── sessions, sentiment, stats, rollups
                          │          local LLM jobs via LiteLLM → Ollama or your own model server
                          ├────────► VictoriaMetrics ──► Grafana dashboards
                          │
         api (web UI) ◄───┤   settings, tracking, approvals, outbound log, preview
         mcp server  ◄────┘   pseudonymised answers for AI clients
                               (an outside model as a route only if you opt in)
```

## Containers

| Service | Role |
|---|---|
| postgres | The one store: messages, sessions, scores, rollups, findings, pseudonyms (encrypted), settings, the job queue and the Checks labels |
| importer | Watches `data/inbox` for exports; optional nightly Telegram pull, which also fetches changed profile pictures (`photos.py`, `person_photos`). They are kept in the database, or encrypted in an S3 bucket with `storage.photos: s3` (`s3.py`); between rounds the importer runs the queued S3 deletes |
| worker | Sessions, sentiment, stats, rollups, local LLM jobs, metric push. Needs the GPU |
| ollama | Local models and `bge-m3` embeddings. Optional (`--profile ollama`): any OpenAI-compatible model server, such as llama-server, can take its place |
| litellm | One endpoint for local models and, only if you opt in, an outside model |
| api | FastAPI and HTMX web UI, including the Ask page, where your own model answers questions about your chats from the conversation summaries (`ask.py`, the `ask` job) |
| names | The name-detection model the anonymiser asks (offsets back, never text). Optional (`--profile names`); its one-off training job is `names-job` (`--profile train`) |
| mcp | MCP server for AI clients: five read tools, and three check tools that read conversations with stand-ins and save the reviewing model's labels. Each token, made on the Connected apps page, may call only the tools in its scope |
| backup | An encrypted copy of the database every night (`pg_dump` through age to your public key), kept 7 nightly and 4 weekly; Status shows the last one. `docs/backups.md` |
| victoriametrics, grafana | Optional (`--profile obs`) if you don't already run them |

Ports bind to `127.0.0.1` by default. Setup is in `app/README.md`.

## Design rules

- One importer, one store. Every source writes through the importer; every output reads from Postgres.
- Analysis never edits messages. Every finding records its model and prompt version.
- Nothing leaves the server without passing the anonymising layer.
- People are compared with their own past, never ranked against each other, and every label shows its evidence and confidence.

## Code layout (`app/tealeaves/`)

| Folder | What's in it |
|---|---|
| `importers/` | Telegram Desktop JSON and API importers, shared de-duplication |
| `analysis/` | Sessions, sentiment classifier, SQL stats and rollups, politeness strategies and values words (`wording.py`), local LLM jobs, and the token budget (`budget.py`) that fits every model call inside the model's context: the window comes from llama-server (`/props`, or `ctx-size` in `/v1/models`) or `analysis.context_tokens` (16,384 if neither), tokens from its `/tokenize`, counted with the model the call goes to (a router-mode server needs its id), or a conservative estimate. Over budget, conversations keep their first and last messages (each result keeps how many of a conversation's messages were read, `input_ref.read`, and the pages say when it was only part), open loops and topics split into more calls (a long history's topics are then grouped by meaning, `topic_groups.py`), and profiles drop sample messages, then the oldest summaries, then read period notes made from the summaries. A prompt that still doesn't fit is never sent. |
| `prompts/` | Versioned prompts for summaries, open loops, topics and topic group names, labels, the Self profile and period notes |
| `privacy/` | Anonymiser, the name-detection model and its training (`names.py`, `names_train.py`), and the outbound gate (approvals, logging, budget) |
| `metrics/` | Push to VictoriaMetrics |
| `api/`, `mcp_server/` | Web UI and MCP server |
| `runs.py` | Analysis-run records: code version, settings hash, models, prompt and metric versions |
| `migrations/` | Postgres schema, the read-only Grafana role and the run-record tables |

## Run records and ground truth

Built: an `analysis_runs` table that every rollup and finding points to, and `metric_rollups_history` for earlier rollups (`runs.py`, migration 003). Checks built since: the reviewing model's labels, blind pair judgements and trait ratings (`check_items`, migrations 014, 017 and 024), given through the MCP server's work tools with stand-ins in place of every name, each answer marked with the model the MCP client reported (`check_jobs.py`). The owner's own mood check-ins, closeness and TIPI ratings and hand labels were taken off the pages in #39, and their storage went in #232 (migration 037): tealeaves holds only what the models make. Still planned: read-only notebook access.
