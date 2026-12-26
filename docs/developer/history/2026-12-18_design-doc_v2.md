> **No longer current.** Kept as a record of how tealeaves was planned, with the names and paths of that time. For today's app, see [architecture](../architecture.md).

<!-- Snapshot of the Claude Doc "Chat analysis app: design doc" (https://claude.ai/artifact/HDt5CsVKganpsYFEq3nk2t), revision 19, taken 2026-12-18 14:33 SGT. The live doc is the working copy; the component diagram is not included in Markdown exports. -->

# Chat analysis app: design doc

Dec 18, 2026 · @Alph

## Overview

A personal, self-hosted service on the home server that imports your chat history, computes metrics per person and across chats, and lets Grafana, Claude (through MCP) and n8n read the results. No raw conversation leaves the server unless you preview and approve it. Background, research and the options weighed are in [Chat analysis app: draft architecture](https://claude.ai/artifact/Ep3ByMw92BoajnckD32pyG); this doc is what gets built.

**Proof of concept: Telegram only.** It is done when all six of these work end to end:

1. A nightly job pulls new Telegram messages through the official API, and a Telegram Desktop JSON export can be imported too.
2. Messages land in Postgres once each, with groups above the size limit skipped.
3. The SQL stats and the sentiment classifier run after each import.
4. The local LLM writes session summaries, open loops and topics for people you mark as tracked, and a Self profile for you as the account owner.
5. Grafana has six dashboards: Overview, Person, Compare people, Self, Topics and memory, and Pipeline.
6. The MCP server answers list\_people, person\_profile, self\_profile, get\_metrics and open\_loops, with pseudonymised output.

**Not in the POC:** WhatsApp and Instagram imports, voice notes and calls, game videos, relationship tagging, the social graph, n8n workflows, and sending raw slices to Claude. **Never in scope:** live bridges, logging in to WhatsApp or Instagram, and a public dataset.

**Design rules:**

- One importer, one store. Every source writes through the importer, and every output reads from Postgres.
- Analysis never edits messages. Every result records its model and prompt version, so it can be recomputed.
- Nothing leaves the server without passing the anonymising layer.
- People are compared with their own past, never ranked against each other, and every label shows its evidence and confidence.

## Components and containers

*Diagram: Every source enters through the importer; every output reads Postgres (POC components · one importer, one store, three readers)*

Everything runs as one Docker Compose project on the home server, beside your existing VictoriaMetrics and Grafana. Only the web UI and the MCP server listen on the network, and only on the LAN or Tailscale. Grafana also reads Postgres directly, through a read-only role, for drill-down tables.

| Container | Built from | Does | Listens on (proposed) |
| --- | --- | --- | --- |
| postgres | pgvector/pgvector image, Postgres 16 | The one store: messages, people, results, embeddings, job queue, pseudonym key | Internal network only |
| importer | Own Python 3.12 service, Telethon | Nightly Telegram pull, watches the inbox folder, parses, dedupes, records each import, queues jobs | Nothing |
| worker | Own Python service, same codebase | Runs queued jobs: stats, classifier, sessions, embeddings, LLM jobs, metrics push | Nothing |
| ollama | ollama/ollama with GPU access | Local reader model and embedding model | Internal only |
| litellm | LiteLLM proxy | One OpenAI-compatible endpoint that routes each job to Ollama or Claude | Internal only |
| api | Own FastAPI service | Web UI and REST: people, settings, outbound preview and approval, import status | 8080, behind your reverse proxy with OIDC |
| mcp | Own MCP server, Python SDK, streamable HTTP | Read-only tools for Claude; every result passes the anonymising layer | 8081, LAN or Tailscale only, token required |
| victoriametrics, grafana | Your existing obs stack | Trend series and dashboards | Already running |

**One codebase.** A single Python package with modules for importers, analysis, privacy, metrics, api and mcp. The anonymising layer is a library module that the api, the MCP server and the Claude route all call, not a container of its own, so no outbound path can skip it.

**Job queue.** A jobs table in Postgres, claimed with SELECT … FOR UPDATE SKIP LOCKED, so there is no extra broker. Two queues: cpu (stats, metrics push) and gpu (classifier, embeddings, LLM) with a concurrency of 1, so the 16 GB card never loads two large models at once. Each job is keyed by type, scope, window, model and prompt version, so re-running it replaces its own results and never duplicates them.

**GPU budget.** A 14B model at 4-bit takes roughly 9 GB, which leaves room for its context, a small multilingual classifier and an embedding model. Ollama unloads the reader model when idle, so other GPU work on the server is not blocked overnight.

## Data model

One Postgres 16 database with the pgvector extension. Ids are bigint identity columns unless noted; every table has created\_at. Raw message text lives only in messages.body and never leaves the server except through the anonymising layer. Tables marked later exist in the schema from day one so the POC needs no migration when WhatsApp and Instagram arrive.

| Table | Key columns | Notes |
| --- | --- | --- |
| persons | id, display\_name, tracked bool, excluded bool, relationship\_tag (later), notes | One row per real person, across platforms. tracked means it gets per-person metrics and labels; excluded means it is never analysed or sent anywhere |
| handles | id, person\_id, platform, platform\_user\_id, username, phone\_hash | Links platform accounts to a person. Phone numbers are stored as a salted hash only, for matching |
| chats | id, platform, platform\_chat\_id, kind (direct, group, channel), title, member\_count, member\_count\_at, skipped\_reason | Unique on (platform, platform\_chat\_id). skipped\_reason is set when the group-size rule or the exclude list blocks it |
| chat\_members | chat\_id, person\_id, first\_seen, last\_seen | Who was in a group, for the later social graph |
| messages | id, chat\_id, platform\_message\_id, sender\_person\_id, is\_me, sent\_at timestamptz, edited\_at, body, reply\_to\_message\_id, forwarded bool, media\_type, import\_id | Unique on (chat\_id, platform\_message\_id). Media is kept as a type only; files are not stored |
| reactions (later) | message\_id, person\_id, emoji, at | Telegram exports carry reactions only partly; WhatsApp backups carry them fully |
| sessions | id, chat\_id, started\_at, ended\_at, message\_count, initiator\_person\_id | Built after each import by splitting on the session gap (default 3 hours) |
| message\_scores | message\_id, model, model\_version, sentiment (-1 to 1), sentiment\_label, emotion, toxicity, language | One row per message per classifier version |
| embeddings | id, scope (message or session), ref\_id, model, vector vector(1024) | HNSW index on vector. Session-level embeddings are the main RAG unit |
| findings | id, kind (summary, open\_loop, topic, label, personality), person\_id, chat\_id, session\_id, window\_start, window\_end, route (local or claude), model, prompt\_version, payload jsonb, confidence, superseded\_by | Every LLM output, with what it was based on. open\_loop payload carries status (open, done, dropped) |
| metric\_rollups | person\_id, chat\_id, period (day, week, month), period\_start, metric, value | Precomputed values behind Grafana tables and MCP get\_metrics |
| imports | id, platform, source (api, desktop\_json, backup), file\_hash, started\_at, finished\_at, messages\_new, messages\_seen, chats\_skipped, status, error | One row per run. file\_hash stops the same export being imported twice |
| jobs | id, queue (cpu or gpu), type, scope jsonb, dedupe\_key, status, attempts, run\_after, last\_error | The work queue. Unique on dedupe\_key while pending |
| pseudonyms | id, kind (person, place, org, handle, other), real\_value\_enc bytea, real\_value\_hash, token, first\_seen | token is the stable placeholder such as Person\_017. real\_value\_enc is encrypted with a key held outside the database |
| outbound\_log | id, at, destination (claude, mcp), job\_id, payload\_hash, token\_count, approved\_by, preview\_shown bool | Every payload that left the server, hashed, never stored in clear |
| settings | key, value jsonb, updated\_at | Mirrors the YAML config so the web UI can change it |
| edges (later) | person\_a, person\_b, weight, kind, window | Ego social graph from shared groups and mentions |

**Me.** The account owner is a persons row like any other, flagged in settings as me\_person\_id, and messages carry is\_me so every metric can be split into what you sent and what you received.

**Deleting.** Removing a person deletes their handles, scores, findings, rollups and pseudonym rows, and blanks their message bodies, so they can be forgotten without breaking chat history for others.

## Telegram import

Two routes feed the same parser output, so everything after parsing is shared. Both are batch imports of what already happened; nothing listens for new messages.

**Route A: nightly API pull (main route).** Telethon logs in once as your own account through the official API with your own api\_id and api\_hash from my.telegram.org. The session file is stored encrypted in the secrets folder; the login is a manual one-time step you do yourself. Each night at 03:00:

1. List dialogs. For each chat, read its type and participant count. Skip channels, bots, and groups above the size limit, recording skipped\_reason, before any message is fetched.
2. For each allowed chat, fetch messages with min\_id set to the highest platform\_message\_id already stored for that chat, oldest first, in pages of 100.
3. On a FloodWait error, sleep for the time Telegram asks plus a margin, then resume from the last stored id. The first full pull of years of history may take several nights; that is expected.
4. Write each page in one transaction, then record the import row and queue the analysis jobs for the chats that changed.

**Route B: Telegram Desktop export (fallback and first backfill).** Settings, Advanced, Export Telegram data, machine-readable JSON, text only. Drop result.json into the inbox folder; the importer picks it up, checks file\_hash against imports, and parses it. This route needs no stored session, which makes it the safer way to load the whole history once.

**Mapping.** Telegram ids map directly: chat id to platform\_chat\_id, message id to platform\_message\_id, from\_id to a handle. Text entities (bold, links, mentions) are flattened to plain text, keeping mentions as handles. Service messages (joins, pins, calls) become rows with media\_type set to service and are left out of text metrics. Voice notes, photos and stickers keep their type only.

**Dedupe.** messages has a unique key on (chat\_id, platform\_message\_id), so inserts use ON CONFLICT DO NOTHING, except when edited\_at is newer than the stored one, which updates body and marks the message’s scores, embeddings and findings for recompute. An export overlapping an API pull therefore adds nothing twice. A message deleted on Telegram stays in the archive; that is intended for a retrospective tool and noted under Security and privacy.

**Group-size rule.** A group is skipped when its member count is above group\_size\_limit (default 50). The check uses the participant count from the API, or for a Desktop export the number of distinct senders, which undercounts, so an export-only group near the limit is flagged for you to confirm in the web UI. If a group grows past the limit later, its stored messages are kept but no new ones are imported and it drops out of aggregates; lowering the limit hides groups from analysis without deleting them.

**People.** The first sight of a sender creates a handles row and, unless it matches an existing person, a new persons row with tracked false. You pick who is tracked in the web UI; untracked people still count in aggregates such as total messages, but get no labels or LLM work.

**Acceptance for this part.** Re-running the same export imports zero new messages; a group of 51 members with a limit of 50 is skipped with a reason; editing a message on Telegram and pulling again updates it and requeues its scores.

## Anonymising layer

Every byte that leaves the server, to Claude through LiteLLM or through MCP, passes through one function: pseudonymise(payload, purpose). It returns the cleaned payload and a list of what it replaced. Nothing else in the codebase can call the Claude model alias or return MCP results, which is enforced by keeping the Claude API key and the MCP response writer inside this module.

**Detection passes, in order.**

1. Known names. Every persons.display\_name, handle username and saved nickname, matched case-insensitively on word boundaries. This catches most names, because the people in your chats are mostly already in the persons table.
2. Presidio with spaCy (English model, plus the Chinese model for Chinese text) for names, emails, URLs, phone numbers and places, with custom recognisers for Singapore: +65 and 8-digit mobile and landline numbers, NRIC and FIN shapes (S, T, F, G or M, seven digits, a letter), six-digit postal codes, and block and unit numbers such as Blk 123 #04-56.
3. Local LLM sweep. The local reader model gets the text after passes 1 and 2 and lists anything still identifying: Singlish nicknames, Chinese names in romanised or character form, workplaces, schools, distinctive events. Its finds are added to the pseudonym table so pass 1 catches them next time.

**Replacement rules.**

- People become stable tokens: Person\_017 is always the same person in every payload, so Claude can follow a relationship across sessions.
- Places are generalised one level: a street or block becomes the town, a town stays a town, and a country stays as it is.
- Organisations become Org\_004, keeping a type hint where safe (Employer\_A, School\_B).
- Exact dates become relative to the window (Day 0, Day 12) unless the job needs weekdays, in which case weekday and hour are kept and the date is dropped.
- Phone numbers, emails, URLs, ID numbers and codes are replaced with typed placeholders such as \[PHONE\] and never tokenised, since nothing needs to follow them.
- Media, file names, reply ids and platform ids are dropped.

**Your own account.** You are shown by name in every local view: the web UI, Grafana and local LLM jobs. In anything sent to Claude you are Self, a fixed token, because your name in a payload would identify every other person’s chats with you.

**The key.** The pseudonyms table holds the real value encrypted with a key kept in the secrets folder, not in Postgres, plus a keyed hash for lookups. Claude’s answers come back with tokens; the api swaps tokens back to names only when showing them to you locally.

**Preview and approval.** For the Claude route, each job is held until you approve its first payload in the web UI, which shows the cleaned text with every replacement highlighted. You can approve that job type for future runs (for example weekly summaries for tracked people) or keep approving each time. MCP results are cleaned the same way; MCP tools that would return message text are off until you turn them on.

**Exclude list.** A person or chat with excluded set is never sent anywhere and never shown through MCP, whatever the route setting says. Excluded people’s names are still detected and tokenised when they appear in someone else’s chat.

**Outbound log.** Every outbound payload gets an outbound\_log row with its hash, size, destination and approval. The web UI lists them, and a Grafana panel counts them.

**Quality check.** A test set of 200 real messages you label by hand. A release of the anonymiser must find every name and number in it; the score is shown on the pipeline dashboard. This is the one place in the project where a miss matters more than speed.

## LLM routing

The worker never calls a model directly. It calls LiteLLM with a model alias, and the route setting for that job type decides which alias it uses. Switching a job from local to Claude is a config change, not a code change.

| Alias | Backend | Used for |
| --- | --- | --- |
| local-reader | Ollama, a \~14B instruction model at 4-bit (Qwen 2.5 14B or similar; pick by a quick test on your own chats in English, Singlish and Chinese) | Summaries, open loops, topics, labels, the anonymiser’s third pass |
| local-embed | Ollama, a multilingual embedding model (bge-m3, 1024 dimensions) | Session and message embeddings for search |
| claude-reader | Claude through the Anthropic API, called only from the anonymising module | The same jobs as local-reader when you route them to Claude |
| classifier | Not in LiteLLM: a Hugging Face multilingual sentiment model (XLM-T) run in the worker on the GPU | Per-message sentiment and emotion |

**Job types.**

| Job | Input | Output (stored in findings) | Default route |
| --- | --- | --- | --- |
| session\_summary | One session’s messages | 2 to 4 sentences, topics, mood | local |
| open\_loops | Sessions in a window | Promises, questions and plans with who owes what, and status | local |
| topics | Session summaries in a window | Topic list with counts and first and last seen | local |
| person\_labels | Summaries and metrics for one person over a window | Big Five ratings 1 to 5 with confidence and quoted evidence, communication style, interests | local (Claude once approved) |
| self\_profile | Your own messages and metrics, across chats | As person\_labels, plus how you differ by contact (see Self profile) | local |
| ask | A question plus retrieved sessions (RAG) | An answer with session references | per request |

**Contract for every LLM job.** A versioned prompt file in the repo, a JSON schema the output must match (LiteLLM’s response\_format where the backend supports it, otherwise validate and retry once), the window and the message ids it read, and the route, model and prompt version stored with the result. Labels must quote evidence by session reference; a label without evidence is dropped. A change of prompt version marks older findings superseded, not deleted, so you can compare.

**Slices and long histories.** A job never reads more than its window. Whole-history work runs as a map step over sessions (summaries) and a reduce step over summaries (labels, topics), so a ten-year chat costs one summary per session once, and later runs only add the new sessions.

**Limits.** The GPU queue runs one job at a time. The Claude route has a monthly token budget in config; a job that would exceed it waits and shows on the pipeline dashboard. No job is ever sent to Claude for an excluded person or chat.

## Metrics catalogue

The rule for where a metric goes: VictoriaMetrics gets numbers you want as a line over time, with a label set that stays small; Postgres keeps everything, including per-message detail, text-based findings and anything per chat. VictoriaMetrics labels are limited to platform, person (a stable id like p017, only for tracked people and Self, never a name), direction (sent or received) and scope (person or all). With a few dozen tracked people that stays under a few thousand series.

All series are pushed once per import as daily values, with the timestamp set to the day they describe, so a backfill draws history correctly. Names use the prefix chat\_.

**Activity and rhythm.**

| Metric | Definition | Where |
| --- | --- | --- |
| chat\_messages\_total | Messages per day, by person and direction | VictoriaMetrics and rollups |
| chat\_words\_total | Words per day, by person and direction | VictoriaMetrics and rollups |
| chat\_active\_days | Days in the period with at least one message | Rollups only |
| chat\_sessions\_total | Sessions started per day | VictoriaMetrics and rollups |
| chat\_session\_length\_median | Median messages per session, weekly | Rollups only |
| Hour-of-day and weekday profile | Message counts by hour and weekday | Postgres (computed on query) |
| Gap since last contact | Days since the last message either way | Postgres, shown in Grafana tables |

**Balance and responsiveness.**

| Metric | Definition | Where |
| --- | --- | --- |
| chat\_initiation\_ratio | Share of sessions you started, per person, weekly | VictoriaMetrics and rollups |
| chat\_reply\_latency\_median\_seconds | Median time to the first reply after the other side’s last message in a turn, within a session, by direction, weekly | VictoriaMetrics and rollups |
| chat\_word\_share | Your words divided by total words, per person, weekly | VictoriaMetrics and rollups |
| chat\_question\_ratio | Share of messages that ask a question, by direction | Rollups only |
| Follow-up questions | Questions that build on the other person’s last message (local LLM tag) | Postgres findings |
| Left-unanswered rate | Share of turns that ended a session with no reply | Rollups only |

**Tone.**

| Metric | Definition | Where |
| --- | --- | --- |
| chat\_sentiment\_mean | Mean classifier sentiment, -1 to 1, by person and direction, daily | VictoriaMetrics and rollups |
| chat\_sentiment\_negative\_share | Share of messages labelled negative | VictoriaMetrics and rollups |
| Emotion mix | Counts by emotion label | Rollups only |
| chat\_emoji\_rate | Emoji per 100 words, by direction | VictoriaMetrics and rollups |
| Style matching | Function-word similarity between the two sides per session (LIWC-style, 0 to 1) | Rollups only, weekly mean in VictoriaMetrics as chat\_style\_matching |
| Formality | Ratio of formal to informal markers, by direction | Rollups only |

**Content and memory (Postgres only).** Session summaries, topics, open loops with who owes what, personality ratings with evidence, interests. These are text and stay in findings; Grafana reads them through the read-only Postgres role.

**Pipeline health (VictoriaMetrics).** chat\_import\_last\_success\_timestamp by platform, chat\_import\_messages\_new, chat\_jobs\_pending by queue, chat\_llm\_tokens\_total by route, chat\_outbound\_payloads\_total, chat\_anonymiser\_recall from the test set.

**Cross-chat (scope all).** The same activity, tone and latency metrics summed or averaged over every allowed chat, so the overview shows your whole messaging life as one line.

## Self profile

You are in every chat, so you are the best-covered person in the dataset. Self gets every metric a tracked contact gets, from your sent side, plus measures that only make sense for the one person present everywhere.

**Same as contacts.** Sentiment trend, activity rhythm, initiation, word share, personality ratings with quoted evidence, interests and topics.

**Self-only measures.**

| Measure | Definition | Where |
| --- | --- | --- |
| Style shift by contact | Your message length, formality, emoji rate and style matching with each tracked person, compared with your own average | Rollups, shown as a table |
| Style by relationship type | The same, grouped by relationship tag once tagging exists (friend, family, partner, work) | Rollups, later |
| Reply latency by contact | Your median reply time to each person, and how it changed | VictoriaMetrics (chat\_reply\_latency\_median\_seconds with direction sent) and rollups |
| Self-disclosure | Share of your messages that share feelings, plans or personal facts, tagged by the local model, per contact | Postgres findings and rollups |
| What you owe | Open loops where you are the one who promised, asked to follow up or left a question unanswered | Postgres findings |
| Change over time | Each self measure by quarter, so you can see how you have changed in a year | Rollups, Grafana |

**How it is shown.** Self has its own Grafana dashboard and MCP tool. Locally it is shown by your name. When a self\_profile job or an MCP answer goes to Claude, you are the token Self and your contacts are their pseudonyms, so Claude can say how you write to Person\_017 compared with Person\_022 without learning who either is.

**Caveats.** A model rating your own personality from text is a guess, not a measurement, and your messages to different people are written for different readers. Ratings are shown with their evidence and confidence, and changes over time matter more than any one score.

## MCP server

A read-only MCP server over streamable HTTP, reachable on the LAN or Tailscale only, with a bearer token. Claude sees pseudonyms and Self, never names. Every response goes through pseudonymise() and is written to outbound\_log. Tools that never return message text are on by default; the two that can are off until you turn them on.

| Tool | Inputs | Returns | POC | Default |
| --- | --- | --- | --- | --- |
| list\_people | tracked\_only (default true) | Tokens, platforms, message counts, last contact as days ago | Yes | On |
| person\_profile | person token, window | Metric summary, labels with evidence references, top topics, open loops | Yes | On |
| self\_profile | window, compare\_with (optional tokens) | Your metrics, labels, style shift by contact, what you owe | Yes | On |
| get\_metrics | metric names, person token or all, window, period | Time series values from rollups | Yes | On |
| open\_loops | person token or all, owner (me, them, any), status | Open loops with session references | Yes | On |
| search | query, person token, window, k | Matching session summaries from RAG, with references | After POC | On |
| get\_slice | person token, window, max\_messages (default 50) | Pseudonymised message text, previewed by you before release | After POC | Off |
| run\_analysis | job type, person token, window | Queues a local job and returns its id; never routes to Claude | After POC | Off |

**Guards.** Excluded people and chats return nothing and are not listed. get\_slice holds its answer in the web UI until you approve it, so a request from Claude waits for you. Rate limit of 60 calls a minute. No tool writes to messages, persons or settings. Tokens are stable, so Claude can call person\_profile on a token it got from list\_people in an earlier conversation.

**n8n.** The api exposes the same read endpoints as REST, plus a webhook that fires after each import with counts and new open loops, so an n8n workflow can, for example, remind you of what you owe. This is after the POC.

## Grafana dashboards

Seven dashboards, provisioned as JSON from the repo. Every panel answers one question, written as its title, so a glance tells you what to look at. Grafana runs on your LAN, so people show by name here.

**Data sources.** VictoriaMetrics (Prometheus type) for trend lines with long history. Postgres through a read-only role for anything per message, per chat, per hour or text-based. That role can read every table except messages.body and pseudonyms, so no dashboard can show raw message text.

**Shared conventions.**

- Variables on every dashboard: person (tracked people and Self), compare (several people), platform, window (30 days to all time) and direction.
- Colours stay fixed across dashboards: you are always one colour and the other person another, positive sentiment is green and negative red, and Claude-routed work is marked in a third colour.
- Annotations from Postgres on every time series: imports, long silences (no contact for more than 3 times the usual gap), first and last mention of big topics, and life events you add yourself in the web UI, such as a job change or a trip. This adds one small annotations table (at, person\_id, kind, text).
- Every person name links to the Person dashboard, every topic to Topics and memory, and every number to the panel it comes from.
- Each panel has a short description saying how the number is computed, taken from the metrics catalogue.
- Two community plugins are used, both installed through Grafana’s plugin catalogue: Business Charts (Apache ECharts) for the radar and stream graph, and a calendar heatmap. Every other panel is built in.

### 1. Overview: how is my messaging life going? (POC)

| Panel | Visual | Source | What it shows |
| --- | --- | --- | --- |
| This month at a glance | Stat row with sparklines and change against last month | VictoriaMetrics | Messages sent and received, active contacts, sessions, median reply time, mean sentiment |
| Messages over time | Stacked time series, sent vs received, with annotations | VictoriaMetrics | Volume trend across all chats, with imports and life events marked |
| Year in squares | Calendar heatmap, one square per day | Postgres | Daily message count over the last 365 days, so busy and quiet stretches stand out |
| When you talk | Heatmap, hour of day by weekday | Postgres | Your messaging rhythm across all chats |
| Mood across all chats | Time series with a band for the 25th to 75th percentile and a 7-day moving average | VictoriaMetrics | Overall sentiment and how spread out it is |
| Who you talk to | Bar gauge, top 15 people this window, split sent and received | Postgres | Where your attention goes |
| Share of attention | Pie or donut by person, top 10 plus others | Postgres | How concentrated your conversations are |
| Drifting contacts | Table with sparkline cells, coloured by drop size | Postgres | Tracked people whose messages fell by more than half against their 6-month average, with days since last contact |
| Warming up | Table with sparkline cells | Postgres | People whose messages or sentiment rose the most this month |
| You owe | Stat with count, plus a table of the oldest open loops you own | Postgres | Promises and questions you have not closed |

### 2. Person: what is this relationship like? (POC)

| Panel | Visual | Source | What it shows |
| --- | --- | --- | --- |
| Summary strip | Stat row: messages, last contact, sessions, initiation, your and their reply time, mean sentiment | VictoriaMetrics and Postgres | The relationship in six numbers, each with a trend arrow |
| Volume over time | Time series, you vs them, mirrored around zero, with annotations | VictoriaMetrics | Whether the conversation is balanced and when it changed |
| Who starts conversations | Stacked bar per month, sessions you started vs they started | Postgres | Initiation balance over time |
| Word share | Bar gauge, your words vs theirs, this window and all time | VictoriaMetrics | Who carries the conversation |
| Reply speed | Two histograms side by side, your and their reply times on a log scale | Postgres | Typical reply speed and how long the slow tail is |
| When replies are slow | Heatmap of median reply time by hour of day and weekday, one for each side | Postgres | The times of day when replies lag |
| Mood trend | Time series per side with a confidence band, plus a state timeline underneath of each session’s dominant emotion | VictoriaMetrics and Postgres | How the tone moves over time, session by session |
| Style matching | Time series, weekly, 0 to 1 | VictoriaMetrics | How closely your word use mirrors each other’s |
| Personality | Radar chart of the Big Five, with the confidence shown as a second lighter outline and a table of quoted evidence beneath | Postgres (Business Charts) | The model’s current read of this person and how sure it is |
| Personality over time | State timeline, one row per trait, coloured low to high per half year | Postgres | Whether the read is stable or shifting |
| Topics | Bar gauge of top topics this window, and a table of first and last seen | Postgres | What you mostly talk about |
| Open loops | Two counters (you owe, they owe) and a table with age and status | Postgres | Unfinished promises in both directions |
| Recent sessions | Table: date, length, who started, mood, one-line summary | Postgres | A readable log of the latest conversations |

### 3. Compare people: how do my relationships differ? (POC)

| Panel | Visual | Source | What it shows |
| --- | --- | --- | --- |
| Relationship table | Table, one row per tracked person, with sparkline cells for 90-day volume and sentiment, gauge cells for initiation and word share, and coloured cells for reply times | Postgres | Every relationship side by side, sortable by any column |
| Balance map | XY chart: initiation ratio on one axis, word share on the other, point size by message volume | Postgres | Which relationships you drive and which drive themselves |
| Responsiveness map | XY chart: your median reply time vs theirs, one point per person, with the equal line drawn | Postgres | Where replies are uneven |
| Mood ranking over time | Status history, one row per person, coloured by monthly mean sentiment | Postgres | Which relationships are warming or cooling |
| Contact gaps | Bar gauge of days since last contact, coloured against each person’s usual gap | Postgres | Who you have not spoken to in longer than normal |

### 4. Self: how do I come across? (POC)

| Panel | Visual | Source | What it shows |
| --- | --- | --- | --- |
| Your summary strip | Stat row: messages sent, mean sentiment, median reply time, self-disclosure rate, open loops you owe | VictoriaMetrics and Postgres | You in five numbers with change against last quarter |
| Your mood over time | Time series with a percentile band, a 30-day moving average and life-event annotations | VictoriaMetrics | How your own tone has moved |
| How your style shifts by person | Grouped bar chart, one group per tracked person, bars for message length, formality, emoji rate and style matching, each shown as difference from your average | Postgres | Who brings out a longer, more formal or more playful version of you |
| Style shift heatmap | Heatmap, people by style measure, coloured by difference from your average | Postgres | The same shift for everyone at once |
| Your reply speed by person | Bar chart sorted fastest to slowest, with each bar’s change against last quarter | Postgres | Who you answer quickly and who waits |
| When you reply slowly | Heatmap of your median reply time by hour and weekday | Postgres | Your own slow hours |
| What you share | Stacked bar per person: messages sharing feelings, plans or personal facts | Postgres | Who you open up to |
| By relationship type (later) | Grouped bar chart of the same style measures by relationship tag | Postgres | How you write to friends, family, partner and work |
| Your personality | Radar chart with confidence outline, and the same radar for each of the last four quarters as small multiples | Postgres (Business Charts) | The model’s read of you and how it has changed |
| You owe | Counter plus table of your open loops, oldest first, with the person and age | Postgres | What you have promised and not done |
| Your rhythm | Heatmap of your sent messages by hour and weekday, this year against last year | Postgres | Whether your habits have changed |

### 5. Topics and memory: what do we talk about? (POC)

| Panel | Visual | Source | What it shows |
| --- | --- | --- | --- |
| Topic stream | Stream graph of topic share by month | Postgres (Business Charts; stacked area as fallback) | How topics rise and fade over time |
| Topics by person | Heatmap, top topics by tracked person, coloured by share of that person’s sessions | Postgres | Which topics belong to which relationships |
| New this month | Table of topics first seen this month, with who raised them | Postgres | What is new in your life |
| Open loops board | Counters for open, done and dropped, a bar of open loops by age bucket, and a table filtered by person | Postgres | Everything unfinished in one place |

### 6. Social graph: who is connected to whom? (later)

| Panel | Visual | Source | What it shows |
| --- | --- | --- | --- |
| Your network | Node graph, you in the centre, node size by message volume, edge thickness by shared groups and mentions, node colour by relationship tag | Postgres (edges) | The shape of your social world from your chats |
| Layers | Bar gauge of people per closeness layer (5, 15, 50, 150) | Postgres | How your contacts spread across closeness levels |
| Bridges | Table of people who connect otherwise separate groups | Postgres | Who links your circles |

### 7. Pipeline: is the system healthy? (POC)

| Panel | Visual | Source | What it shows |
| --- | --- | --- | --- |
| Last import | Stat per platform, red after 48 hours, with an alert | VictoriaMetrics | Whether the nightly import ran |
| Messages per import | Bar chart per run | VictoriaMetrics | Import size and gaps |
| Job queue | Time series of pending jobs by queue, and a state timeline of the GPU queue | VictoriaMetrics and Postgres | Whether analysis is keeping up |
| Tokens by route | Stacked bar per day, local vs Claude, with the monthly budget as a threshold line | VictoriaMetrics | Claude spend against budget |
| Outbound payloads | Time series per day, plus a table of the latest entries from the outbound log | VictoriaMetrics and Postgres | What left the server and when |
| Anonymiser quality | Gauge of test-set recall, red below 100 percent | VictoriaMetrics | Whether pseudonymising is still catching everything |
| Skipped chats | Table of chats skipped by the size limit or the exclude list, with reason | Postgres | What the filters are hiding |

**Data needed for these panels.** Most come straight from the metrics catalogue. The hour-by-weekday heatmaps and reply-time histograms query messages and sessions directly by sent\_at, which the read-only role can see. Style shift, self-disclosure and topic share are written to metric\_rollups by the worker after each import, so dashboards stay fast.

## Configuration

One YAML file, config.yaml, read at start and mirrored into the settings table so the web UI can change it. Secrets are not in this file; they are files in a secrets folder mounted read-only (Telegram api\_id, api\_hash and session, Anthropic API key, pseudonym encryption key, MCP token).

```yaml
me:
  display_name: "Alph"            # shown locally; Self in anything sent out

import:
  schedule: "0 3 * * *"           # nightly, server time (Asia/Singapore)
  inbox_dir: /data/inbox           # drop Desktop JSON exports here
  platforms:
    telegram: { enabled: true, route: api }   # api or desktop_json
    whatsapp: { enabled: false }              # v1
    instagram: { enabled: false }             # v1, manual import

filters:
  group_size_limit: 50              # skip groups with more members; try 1000 for wider
  include_channels: false
  include_bots: false
  exclude:
    people: []                      # person ids, never analysed or sent
    chats: []                       # chat ids
  history_from: null                # e.g. "2020-01-01"; null means everything

analysis:
  session_gap_hours: 3
  tracked_only_llm: true            # LLM jobs only for tracked people and Self
  label_window_days: 180
  routes:                           # local or claude, per job type
    session_summary: local
    open_loops: local
    topics: local
    person_labels: local
    self_profile: local
    ask: local
  claude:
    require_preview: per_job_type   # always, per_job_type or never
    monthly_token_budget: 2000000

anonymiser:
  places_level: town
  dates: relative                   # relative or weekday_hour
  llm_sweep: true

metrics:
  victoriametrics_url: http://victoriametrics:8428
  push_after_import: true

mcp:
  enabled: true
  text_tools: false                 # get_slice off until you turn it on
  rate_limit_per_minute: 60
```

**Changing the group-size limit** takes effect at the next import and on the next metrics rebuild: groups newly over the limit stop being imported and drop out of aggregates, and groups newly under it are imported from their earliest message the next night.

## Security and privacy

- **Network.** Only the api and the MCP server listen outside the Docker network, both bound to the LAN or Tailscale. The web UI sits behind your reverse proxy with OIDC; the MCP server needs its bearer token. Nothing is exposed to the internet.
- **At rest.** The Postgres data volume and the inbox folder live on an encrypted disk. Pseudonym real values are encrypted again with their own key. Nightly pg\_dump backups are encrypted with age before they leave the server.
- **Secrets.** Kept as files in a secrets folder with 600 permissions, mounted read-only into the containers that need them. The Telegram session file is the most sensitive: it is a logged-in session to your account, so it never leaves the server and you can end it from Telegram’s active sessions list at any time.
- **Account risk.** Telethon uses the official API as a normal client, but heavy pulls can trigger FloodWait and, rarely, account limits. The importer pulls slowly, once a night, and the Desktop export route avoids the API entirely if you prefer.
- **What goes to Claude.** Only pseudonymised payloads, only for job types you routed to Claude and approved, and never for excluded people. The outbound log lets you check this afterwards.
- **Other people’s data.** The archive holds messages other people sent you, including ones they later deleted. It is for your own reflection, kept on your server, under the personal and household exemption in Singapore’s PDPA. Anything shared beyond that, including the far-later public dataset, needs consent and a separate design.
- **Forgetting.** Deleting a person removes their scores, findings, rollups and pseudonym rows and blanks their message text, as described under Data model. VictoriaMetrics series for that person id are deleted with its delete API.
- **Licences.** Run AGPL tools as separate containers rather than importing their code, so this codebase keeps the licence you choose.

## Phases after the POC and acceptance checks

**Proof of concept: Telegram.** Everything marked POC above. It is done when all of these pass on your real data:

1. A Desktop JSON export of your full history imports, and importing it again adds zero messages.
2. The nightly API pull runs for a week with no manual fixes and its last-success time shows in Grafana.
3. A group above the size limit is skipped with its reason shown, and changing the limit changes the result at the next run.
4. Sentiment, rhythm, initiation, latency and style metrics appear in VictoriaMetrics with history drawn from the right dates.
5. Session summaries, open loops and labels with evidence exist for every tracked person and for Self, made by the local model.
6. The six POC dashboards (Overview, Person, Compare people, Self, Topics and memory, Pipeline) load in under 3 seconds over a 1-year window.
7. From Claude, list\_people, person\_profile, self\_profile, get\_metrics and open\_loops return results with no real names, numbers or places in them, checked against the anonymiser test set and by reading the outbound log.
8. One job routed to Claude stops for preview, and goes through only after you approve it.

**v1: WhatsApp and Instagram.**

- WhatsApp through the nightly local backup: you switch the backup encryption from the password to the 64-digit key, Syncthing copies msgstore.db.crypt15 from the phone to the inbox, and wa-crypt-tools decrypts it on the server. The importer reads the decrypted SQLite database, which gives message ids, replies, reactions and group members. Per-chat .txt export stays as the fallback.
- Instagram through Meta’s JSON download, imported by hand, with the encoding fixed on import. Encrypted Instagram chats may be missing from the download; this is checked with a real export.
- Cross-platform identity: merging a person’s Telegram, WhatsApp and Instagram handles into one persons row, suggested by name and phone hash and confirmed by you.
- search and get\_slice MCP tools, RAG over session embeddings, and the n8n webhook.
- Acceptance: the same person’s messages from two platforms show as one line in Grafana; a WhatsApp backup from the night before is imported by 04:00.

**Phase 2: other modalities.** Voice notes and calls transcribed locally with Whisper, kept as a separate modality so text and voice metrics can be compared. In-person notes you write yourself as a third modality.

**Research tracks (each its own mini design when started).**

- Relationship tagging and closeness levels, proposed from metrics and confirmed by you.
- The ego social graph from shared groups and mentions, in the Grafana node graph and Gephi.
- Blood on the Clocktower videos: transcripts with speaker labels, then trust, accusation and alliance metrics per player.
- Checking the metrics against psychology research, such as style matching and responsiveness studies, before treating any of them as meaningful.
- A public anonymised dataset, far later, with its own consent and architecture.

## Ratings and labels

person\_labels and self\_profile produce more than the Big Five. Each framework below is tagged with how well research supports reading it from chat text, and every rating is shown with its evidence (quoted session references) and the model’s confidence. Nothing here is clinical: no diagnoses, no mental-health labels, and no guesses about health, sexuality, religion or politics. Ratings describe how someone writes to you, not who they are.

| Framework | What it rates | Support for reading it from text | How it is shown |
| --- | --- | --- | --- |
| Big Five (openness, conscientiousness, extraversion, agreeableness, emotional stability) | Broad personality traits, 1 to 5 | Moderate: language-based models match self-reports moderately well in studies such as Park et al. 2015 | Radar with confidence outline; trend by half year |
| Communication style | Directness, warmth, formality, verbosity, humour frequency, question-asking | Strong: these are observed in the text itself, not inferred | Bars against your other contacts |
| Language dimensions (LIWC-style) | Word-category rates: emotion words, certainty, tentativeness, we vs I, social and cognitive words | Strong as measures of word use (Pennebaker’s LIWC research); weak as a guide to inner states | Table and trends; the raw basis for style matching |
| Responsiveness | Follow-up questions, acknowledging the other person, staying on their topic | Moderate to strong: follow-up questions predict liking (Huang et al. 2017); responsiveness is central in relationship research | Score per side per month |
| Politeness | Hedging, gratitude, apologies, direct requests | Moderate to strong: politeness markers are well modelled (Danescu-Niculescu-Mizil et al. 2013) | Score per side |
| Self-disclosure | Sharing feelings, plans and personal facts | Moderate: observable, though depth is harder to judge than frequency | Rate per side; part of the Self profile |
| Personal values (Schwartz) | Which of ten values show up in what people talk about: achievement, benevolence, security, self-direction and others | Weak to moderate: some studies find values in word use (Boyd et al. 2015), but signals are faint in casual chat | Top three values with evidence, marked low confidence |
| Humour styles | Affiliative, self-enhancing, teasing, self-deprecating | Weak: humour is easy to spot but its style is hard to judge from text | Shares of each style, marked experimental |
| Conflict handling | During disagreements: collaborating, compromising, accommodating, avoiding, competing | Weak to moderate: visible only in chats with disagreements; little direct validation | Shown only when there are at least five disagreement sessions |

**Left out on purpose.** MBTI and similar type schemes (poor validity), dark-triad traits, attachment style and anything resembling a diagnosis. They are easy to misread from text and could do harm if wrong. More frameworks can be added later when they give better information, as long as each carries a support tag and evidence.

**Guard rails.** A rating needs a minimum amount of text (default 2,000 words from that person in the window) or it is not shown. Weak-support frameworks never appear on the Overview, only on the Person and Self dashboards, and they are labelled experimental. You can hide any framework per person.

## Decisions

All nine open decisions were settled on 2026-12-18.

| # | Decision | Choice | Notes |
| --- | --- | --- | --- |
| 1 | First load of Telegram history | Desktop JSON export first, then the nightly API pull for new messages |  |
| 2 | Who is tracked | Eventually everyone on Telegram; the POC starts with 10 to 20 people plus Self to prove it out | Design for all contacts: see below |
| 3 | Default group-size limit | 50 | Can be raised later |
| 4 | Local reader model | Test two \~14B models on 20 of your own sessions in English, Singlish and Chinese, then pick | First week of the POC |
| 5 | How far back | The whole history | One-off cost per session |
| 6 | Claude preview mode | Approve each job type once, after reading its first payloads |  |
| 7 | Web UI | A small FastAPI and HTMX page for settings, tracking and approvals |  |
| 8 | Personality ratings | Big Five and communication style, plus further frameworks that add information | See Ratings and labels |
| 9 | WhatsApp key switch | Switch to the 64-digit key after the Telegram POC works | Start of v1 |

**Scaling to everyone on Telegram.** After the POC, tracked becomes the default for every direct-chat contact. The design already handles this: imports and SQL metrics cover everyone; GPU work runs from a priority queue ordered by recent message volume, so the people you talk to most are analysed first; whole-history summaries are a one-off map step per session, and later runs only add new sessions; contacts with too little text get metrics but no ratings. The pipeline dashboard shows how far the backlog has got. VictoriaMetrics series stay manageable because per-person series are written only for people above a minimum activity level, with everyone else counted in the all-chats totals.
