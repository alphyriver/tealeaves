> **No longer current.** Kept as a record of how tealeaves was planned, with the names and paths of that time. For today's app, see the [milestones](https://github.com/alphyriver/tealeaves/milestones) and the [metrics reference](../../reference/metrics-reference.md#check-status-built-in-36).

# Stock-take: what is built and what is missing

As of 2026-12-18, against the design doc (revision 19, `2026-12-18_design-doc_v2.md`) and the POC build notes. Updated 2026-12-20 for the real-data run: the summary, the compose row and the acceptance-check line below.

**In one line:** the Telegram proof of concept is built, runs on the home server, and has been running on the owner's own Telegram history since 2026-12-20, but nothing it produces has been checked against ground truth yet.

Status key: **Done** (built and tested here), **Untested** (built, not yet run where it matters), **Partial**, **Missing**.

## Proof of concept components

| Component | Status | Notes |
|---|---|---|
| Telegram Desktop JSON import | Untested | Works on a synthetic export of 14,149 messages and follows the documented format. The owner's own Telegram history has been in use since 2026-12-20; this table doesn't record which import route brought it in |
| Telegram nightly API pull | Untested | Built, off by default, needs `telegram-login` |
| De-duplication and edits from later exports | Done | |
| Group-size filter, channels, bots | Done | Default limit 50 |
| Sessions | Done | Fixed 3-hour gap; no sensitivity check yet |
| Sentiment (XLM-T on GPU) | Untested | Only the word-list fallback ran here. XLM-T is not trained on Chinese or Singlish |
| Emotion | Missing | Model setting exists, off by default |
| SQL stats and rollups | Done | Chinese multi-character function words fixed (stats version 2); each rebuild is recorded as an analysis run |
| VictoriaMetrics push | Done | |
| Local LLM jobs: summaries, open loops, topics, labels, Self profile, embeddings | Untested | Ran against a stand-in that returns fixed JSON, so output quality is unknown |
| Model bake-off (decision 4) | Untested | Command exists; needs your real sessions |
| Anonymiser (names, SG patterns, Presidio, LLM sweep) | Partial | 100% on a 20-line synthetic test set; real recall unknown until you write your own test lines |
| Claude route, approvals, outbound log | Done | Tested with a stand-in model |
| MCP: list_people, person_profile, self_profile, get_metrics, open_loops, import_status; summaries, topics, life_events, search (behind the privacy gate; the profiles and open loops leave out their free text while it is shut) | Done | Token, pseudonymised answers, call log |
| MCP work queue: work_list, work_next, work_submit (#41) | Done | Claude's ratings and picks on the Checks batches; own token scope, a switch per kind, first task of each kind approved, refusals logged |
| Web UI (settings, people, chats, approvals, outbound, preview, annotations) | Done | |
| Forget a person | Done | |
| Grafana: six POC dashboards | Partial | 49 panel queries run; radar and calendar panels need the plugin, untested; topics stream graph left out |
| Full `docker compose up` with NVIDIA runtime | Done | Running on the home server since the 0.6.1 deploy (2026-12-20) |
| Encrypted nightly backups (pg_dump with age) | Untested | Built in 0.8.0 (#4): the backup service, the Status line and a restore drill that CI runs on synthetic data (`docs/backups.md`); not yet run on the home server |
| Automated test suite | Done | Updated 2026-12-20: 66 test files in `app/tests`, many against a real Postgres 19 with pgvector. CI runs them on every pull request, with coverage at about 99.8% and a 90% minimum (archived issue 103); it also restores a backup and takes screenshots of every page on the demo seed |

Whether each of the eight POC acceptance checks in the design doc passes isn't recorded here yet.

## After the POC (as planned, not started)

| Item | Status |
|---|---|
| WhatsApp backup route, Instagram import, cross-platform identity | Missing (v1) |
| MCP search (RAG), get_slice, run_analysis | Missing; session embeddings already exist |
| n8n webhook | Missing (v1) |
| Voice notes and calls | Missing (phase 2) |
| Social graph | Missing; `edges` table is a placeholder |
| Relationship tagging, Clocktower videos | Missing (research tracks) |

## What checking the metrics needs that the design did not cover

The design treats the metrics as outputs to look at. To learn anything about yourself from them, they need to be checked. Only the run records exist so far:

| Gap | Why it matters |
|---|---|
| **Ground truth you supply** (questionnaires, closeness ratings, hand labels, mood check-ins) | Without it there is no way to tell whether a rating is right |
| ~~Analysis-run records~~ (built) | `analysis_runs` records the commit, settings, models, the model server's model list (Ollama digests, or llama.cpp ids with their preset's model source), LiteLLM routes and prompt and metric versions for every rollups rebuild and LLM job; rollups and findings carry the run id, and the figures of the last 10 rollups runs (plus pinned runs) can be put back together from `metric_rollups_history`, which keeps only the versions a later run changed (#103). Runs are listed on Status and `/runs` with Pin and a note; pinned runs keep their findings too, and person pages name the run behind each section (archived issue 55). Untested against a live database with the full stack |
| **Evaluation reports** (agreement of the classifier and LLM with your labels) | Turns "moderate support in the literature" into "this is how well it works on my chats" |
| **Notebook access** | A read-only way to pull rollups and findings into Python for analysis |


## Metric issues found while writing the metrics reference

1. ~~**Style matching misses Chinese function words.**~~ Fixed: Chinese runs are now split by longest match against the word lists (`analysis/text.py`), so 我们, 但是, 因为, 所以, 没有, 一些 and 很多 count, and 很多 counts as a quantity word, not the adverb 很. Other Chinese words still count one character each.
2. **Style matching is computed per session over all turns**, which research shows inflates scores; a turn-by-turn version (rLSM) fits chat better.
3. **Formality uses small marker-word lists**, the kind of measure that correlates weakly with human judgement.
4. **Four metrics have no research basis as signals**: initiation ratio, word share, left-unanswered rate and emoji rate. They are fine as descriptions.
5. **Conflict handling has no validated way to read it from text**, and humour styles are weak even as a questionnaire.
