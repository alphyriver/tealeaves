> **No longer current.** Kept as a record of how tealeaves was planned, with the names and paths of that time. For today's app, see [architecture](../architecture.md).

<!-- Build notes for the Telegram proof of concept, written 2026-12-18 15:40 SGT against the design doc snapshot 2026-12-18_design-doc_v2.md (revision 19). The live design doc was not edited; these notes record where the code differs from it. Code: ../app/ -->

# Chat analysis app: Telegram POC build notes

Dec 18, 2026

The proof of concept is in `../app/` as a Docker Compose stack. It follows the design doc (revision 19) except for the points below. What was and wasn't tested is at the end.

## Scope as built

- **Import routes.** Following decision 1, the Telegram Desktop JSON export is the main route. The nightly API pull (Telethon) is built but off by default (`import.platforms.telegram.api_pull: false`) and needs a one-time `telegram-login`. Because a `min_id` pull never sees edits to older messages, the pull also re-reads the last 7 days (`import.edit_recheck_days`).
- **Dashboards.** Six POC dashboards, 50 panels rather than about 60. The topics stream graph is left out; topics show as tables on the Topics and Person dashboards. The social graph dashboard stays for later.
- **One community plugin.** Business Charts (ECharts) draws both the radar and the calendar heatmap, so the separate calendar heatmap plugin isn't needed.
- **Anonymiser test set.** A synthetic set of 20 lines with 26 identifying strings ships with the code. The 200-message set from your own chats is still to be written, on the server.
- **Labels** are made only once a person has about 2,000 words in the window (`analysis.label_min_words`); below that they are skipped, not guessed.

## Schema additions

- `outbound_pending`: payloads held for approval on the Claude route (already pseudonymised), with status pending, approved, approved_by_type or rejected.
- `llm_usage`: tokens per job, route and model, for the monthly Claude budget and the Pipeline dashboard.
- `settings.source`: whether a value came from the YAML file, the web UI, or internal state (for example the last anonymiser score).
- `annotations` and the `grafana_ro` role are as the doc describes; the role also cannot read `embeddings` or `outbound_pending`.

## Anonymiser details

- Names match as whole names, single parts of three letters or more, and runs of parts ("Mei Ling" in "Tan Mei Ling"), so a partial name never leaves half a name behind.
- A surname that is also a common word (Tan, Lim, Koh, Lee and the like) is replaced only when capitalised, and becomes `[NAME]` rather than a person token, because on its own it doesn't say which person.
- Places are generalised by an allow-list: Singapore towns and countries pass through; any other place becomes `Place_NNN`. Street addresses ("456 Ang Mo Kio Ave 3", "Blk 123 #04-56") become `[ADDRESS]`.
- Results from Claude have tokens swapped back to names on the server before they are stored, so stored findings read the same whatever the route.

## Approvals

- Approving a job type also releases every payload of that type already waiting, and the jobs behind them run without a second click. Revoking the type on the Settings page puts the first-payload check back.

## Metrics push

- Rollups are rebuilt in full and pushed to VictoriaMetrics with their own timestamps, after deleting the previous push, so a recomputed history replaces the old one.
- Per-import and per-day pipeline counters are rebuilt the same way; gauges read at push time (jobs pending, anonymiser score, last import) are appended so they keep a history.
- After each push the app asks VictoriaMetrics to flush and clear its query cache, otherwise Grafana can show empty panels for a while. Graphs still lag up to one step (an hour on the Pipeline dashboard) because Grafana rounds the end of the range down.
- VictoriaMetrics needs a long retention (`-retentionPeriod=100y`) for the multi-year history.

## Model aliases

- `local-reader-alt` (Qwen3 14B) is added next to `local-reader` (Qwen2.5 14B) for the side-by-side test in decision 4 (`model-bakeoff`).

## Tested before handover, and what was not

Tested in a sandbox without a GPU, on a synthetic export (`python -m tealeaves synth`:
12 people, 18 chats, 14,149 messages over 2 years, with fake phone numbers, NRICs and addresses):

- Import, file and message de-duplication, edits from a later export, group-size filter and
    the size confirmation, skipping channels, bots and saved messages.
- Sessions, lexicon sentiment, all stats and rollups, metrics push to VictoriaMetrics.
- Local LLM jobs through LiteLLM (summaries, open loops, topics, labels, Self profile,
    embeddings) against a stand-in for Ollama that returns fixed JSON.
- The outside model path against a stand-in model: jobs held for approval with nothing sent,
    approve-type releasing the rest, and no real names, phones, NRICs or addresses in what arrived.
- Anonymiser test set: 100% caught after adding nicknames (88% before), with and without Presidio.
- MCP: token required, five tools, pseudonymised answers, calls logged.
- All 49 Grafana panel queries run without errors and return data where data exists.
- `docker compose config`, and the base image build and run (importer, api, Presidio, spaCy).

Not tested here, only on your server:

- The GPU image (PyTorch cu128), the XLM-T sentiment model, and Ollama with real models,
    so summary quality, labels and the LLM sweep's recall are unknown until you run them.
- The full `docker compose up` stack, the LiteLLM container image and the NVIDIA runtime.
- The radar and calendar panels (the plugin could not be installed here; their queries ran).
- The Telegram API pull and login against real Telegram (no Telegram account was used; the web
    login was tested end to end with a stand-in for Telegram).
