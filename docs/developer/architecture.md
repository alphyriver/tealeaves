# Architecture overview

A short map of how tealeaves fits together, kept in step with the code. The first design documents are in [the history on GitHub](https://github.com/kissahq/tealeaves/tree/main/docs/developer/history); they describe the plan of December 2026, not today's app.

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
         api (web UI) ◄───┤   settings, people, chats, requests, checks, findings
         mcp server  ◄────┘   pseudonymised answers for AI clients
                               (an outside model as a route only if you opt in)
```

## Containers

| Service | Role |
|---|---|
| postgres | The one store: messages, sessions, scores, rollups, model results, pseudonyms (encrypted), settings, the job queue and the reviewing model's answers |
| importer | Watches `data/inbox` for exports; optional nightly Telegram pull, which also fetches changed profile pictures (`photos.py`, `person_photos`). They are kept in the database, or encrypted in an S3 bucket with `storage.photos: s3` (`s3.py`); between rounds the importer runs the queued S3 deletes |
| worker | Sessions, sentiment, stats, rollups, local LLM jobs, metric push. Uses the GPU for mood scoring |
| ollama | Local models and `bge-m3` embeddings. Optional (`ollama` in `COMPOSE_PROFILES`), and the worker has it download its models: any OpenAI-compatible model server, such as llama-server, can take its place |
| litellm | One endpoint for local models and, only if you opt in, an outside model |
| api | FastAPI and HTMX web UI, including the Ask page, where your own model, or the outside one on an install without, answers questions about your chats from the conversation summaries (`ask.py`, the `ask` job) |
| names | The name-detection model the anonymiser asks (offsets back, never text). Optional (`names` in `COMPOSE_PROFILES`); its one-off training job is `names-job` (`--profile train`) |
| mcp | MCP server for AI clients: ten read tools, four of which return free text and answer only while the privacy checks pass, a search of the messages themselves for a token that you let do it, and three check tools that read conversations with stand-ins and save the reviewing model's labels ([the list](../reference/stability.md#mcp-tools)). Each token, made on the Apps page, may call only the tools in its scope |
| backup | An encrypted copy of the database every night (`pg_dump` through age to your public key), kept 7 nightly and 4 weekly; Status shows the last one ([backups](../guides/backups.md)) |
| victoriametrics, grafana | Optional (`obs` in `COMPOSE_PROFILES`) if you don't already run them |

Ports bind to `127.0.0.1` by default. In `docker/docker-compose.yml`, a one-off `keys` service also runs first and makes the secrets. Setup is in [installing](../install/install.md).

## Design rules

- One importer, one store. Every source writes through the importer; every output reads from Postgres.
- Analysis never edits messages. Every finding records its model and prompt version.
- Nothing leaves your network without passing the anonymising layer.
- People are compared with their own past, never ranked against each other, and every label shows its evidence and confidence.

## Code layout (`app/tealeaves/`)

| Folder | What's in it |
|---|---|
| `importers/` | Telegram Desktop JSON and API importers, shared de-duplication |
| `analysis/` | Sessions, sentiment classifier, SQL stats and rollups, politeness strategies and values words (`wording.py`), local LLM jobs, and the token budget (`budget.py`) that fits every model call inside the model's context: the window comes from llama-server (`/props`, or `ctx-size` in `/v1/models`) or `analysis.context_tokens` (16,384 if neither), tokens from its `/tokenize`, counted with the model the call goes to (a router-mode server needs its id), or a conservative estimate. Over budget, conversations keep their first and last messages (each result keeps how many of a conversation's messages were read, `input_ref.read`, and the pages say when it was only part), follow-ups and topics split into more calls (a long history's topics are then grouped by meaning, `topic_groups.py`), and profiles drop sample messages, then the oldest summaries, then read period notes made from the summaries. A prompt that still doesn't fit is never sent. |
| `prompts/` | Versioned prompts for summaries, follow-ups, whether a saved follow-up was settled, topics and topic group names, labels, the Self profile and period notes |
| `privacy/` | Anonymiser, the name-detection model and its training (`names.py`, `names_train.py`), and the outbound gate (approvals, logging, budget) |
| `metrics/` | Push to VictoriaMetrics |
| `api/`, `mcp_server/` | Web UI and MCP server |
| `reminder.py`, `notify.py` | The reminder to look at your follow-ups: the calendar entry, when a message is due, and sending it through Apprise. The importer sends it, in a thread of its own |
| `follow_ups.py` | Follow-ups you decided about: kept, closed, snoozed or written by you, each linked to its messages. A new run matches its suggestions to them by those messages, never by similar text alone, and never changes them. Which later messages were read for each is kept (`follow_up_read_to`, and `follow_up_reads` for those beyond it), so one that comes in late is still read. "Still open" is kept by what the message is, so it holds for a copy too (`follow_up_rejections`) |
| `jobs.py` | The job queue, one queue for the CPU and one for the GPU. A summary job, which reads a whole chat, gives way between two conversations to a waiting question, and to indexing that has waited five minutes; it goes on from there (`jobs.progress`). A question indexes the newest summaries itself before it looks. The outside model's answers are kept until their job ends (`outside_answers`), so one that stops goes on without paying for them again |
| `search.py` | The search by words and by meaning, apart from its page. By words: the forms and spellings that a typed word stands for, which conversations have them, their order, and what was covered. By meaning: the passages whose vectors are closest, each less half of its closeness to ordinary questions. The person is a hint, never a filter |
| `app_messages.py` | What a connected app searches when you let it search your messages (migration 078): each conversation as an app may read it, with an index of its words that `search.py` looks in with another source of tables. Two jobs make it, one of them with your own model. Before a search reads its query, a digest of names, checks and level says whether every text still fits |
| `search_asks.py` | What the search model makes of what was typed (migration 076): the web app writes a row and notifies the worker with its id alone, and a thread of the worker's own asks the model, apart from the job queue |
| `search_index.py` | The index of the words in messages: how a message becomes words and a conversation passages, and the job that stores them in parts after an import, an update or a restore. What has to leave it goes by triggers, in the transaction that deletes, edits or keeps out (migration 065) |
| `passage_vectors.py` | The index by meaning (migrations 070 and 076): a vector for each of those passages, made without the lines that stand in many conversations, by a job that gives way to every other model job. What it sends is read just before each request, and a vector is stored only for a passage that is still there. It starts by itself only with the search model on a graphics card |
| `search_history.py` | The last searches of each account, for the list under the search box (migration 068): only that account's own, cleared for all by Forget and by deleting a chat |
| `runs.py` | Analysis-run records: code version, settings hash, models, prompt and metric versions |
| `migrations/` | Postgres schema, the read-only Grafana role and the run-record tables |

## Run records and ground truth

Every rollup and finding points to a row in `analysis_runs`, and `metric_rollups_history` keeps earlier rollups (`runs.py`, migration 003). The checks are the reviewing model's labels, blind pair judgements and trait ratings (`check_items`, migrations 014, 017 and 024), given through the MCP server's check tools with stand-ins for the names the app finds, each answer marked with the model the MCP client reported (`check_jobs.py`). The owner's own mood check-ins, closeness and TIPI ratings and hand labels were taken off the pages in #39, and their storage went in #232 (migration 037): tealeaves holds only what the models make. Read-only access for notebooks is built too (`notebooks/`, as the `grafana_ro` role), as are run exports to Parquet (`run_export.py`): see [run exports and notebooks](../guides/run-exports-and-notebooks.md).
