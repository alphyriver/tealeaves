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
         mcp server  ◄────┘   pseudonymised answers for Claude
                               (Claude as an analysis route only if you opt in)
```

## Containers

| Service | Role |
|---|---|
| postgres | The one store: messages, sessions, scores, rollups, findings, pseudonyms (encrypted), settings |
| importer | Watches `data/inbox` for exports; optional nightly Telegram pull |
| worker | Sessions, sentiment, stats, rollups, local LLM jobs, metric push. Needs the GPU |
| ollama | Local models (two ~14B candidates plus `bge-m3` embeddings). Optional (`--profile ollama`): any OpenAI-compatible model server can take its place |
| litellm | One endpoint for local models and, only if you opt in, Claude |
| api | FastAPI and HTMX settings page |
| mcp | Read-only MCP server with five tools |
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
| `analysis/` | Sessions, sentiment classifier, SQL stats and rollups, politeness strategies and values words (`wording.py`), local LLM jobs, and the token budget (`budget.py`) that fits every model call inside the model's context: the window comes from llama-server (`/props`, or `ctx-size` in `/v1/models`) or `analysis.context_tokens` (16,384 if neither), tokens from its `/tokenize`, counted with the model the call goes to (a router-mode server needs its id), or a conservative estimate. Over budget, conversations keep their first and last messages, open loops and topics split into more calls, and profiles drop sample messages, then the oldest summaries, then read period notes made from the summaries. A prompt that still doesn't fit is never sent. |
| `prompts/` | Versioned prompts for summaries, open loops, topics, labels, the Self profile and period notes |
| `privacy/` | Anonymiser and the outbound gate (approvals, logging, budget) |
| `metrics/` | Push to VictoriaMetrics |
| `api/`, `mcp_server/` | Web UI and MCP server |
| `runs.py` | Analysis-run records: code version, settings hash, models, prompt and metric versions |
| `migrations/` | Postgres schema, the read-only Grafana role and the run-record tables |

## Planned additions for research use

Built: an `analysis_runs` table that every rollup and finding points to, and `metric_rollups_history` for earlier rollups (`runs.py`, migration 003). Ground truth built since: mood check-ins (`mood_entries`, migration 009), hand labels (`check_items`, migration 014; by default Claude labels them through the MCP server's check tools, with stand-ins, each answer marked with who gave it, `check_jobs.py`, migration 017) and your closeness and TIPI ratings of people (`ratings`, migration 016). Still planned: the IPIP-NEO-120 for yourself (#162, same table) and read-only notebook access.
