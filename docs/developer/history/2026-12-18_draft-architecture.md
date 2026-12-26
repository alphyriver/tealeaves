> **No longer current.** Kept as a record of how tealeaves was planned, with the names and paths of that time. For today's app, see [architecture](../architecture.md).

<!-- Snapshot of the Claude Doc "Chat analysis app: draft architecture" (https://claude.ai/artifact/Ep3ByMw92BoajnckD32pyG), revision 52, taken 2026-12-18 06:31 SGT. The live doc is the working copy; diagrams are not included in Markdown exports. -->

# Chat analysis app: draft architecture

Dec 18, 2026 · @Alph

## Summary

The app is a personal, self-hosted service that imports exported chats from Telegram, WhatsApp and Instagram into one store and analyses what has already happened, per person and across all chats. Bulk analysis runs on a local GPU. When you send work to Claude, it goes through a pseudonymising layer first, so names and contact details never leave the home server.

**Why build it:** to learn what conversations reveal about people and how they relate, and to turn that into a few habits to work on in your own life. Social deduction games such as Blood on the Clocktower show those dynamics in sharp form, so game videos become a second input in a later phase.

- **Scope:** one person at a time, or all chats; groups above a size you set (default 50) are skipped.
- **Range:** any slice by date or message count, or the whole history, from export files only.
- **Analysis:** on the self-hosted LLM, or on Claude with everything pseudonymised and previewed first.
- **Outputs:** Grafana dashboards via VictoriaMetrics, an MCP server so Claude can query results, and n8n for follow-on workflows.
- **Experimental:** a social graph of how the people in your chats connect, seen from your side only.
- **Much later:** a public dataset, only if people want to contribute. It needs its own architecture.

This is a discussion draft to iterate on before the design doc. Open questions are collected in the last section.

## Reference projects

No open-source project combines multi-platform chat imports, LLM analysis and metrics export, so this app fills a real gap. Now that the app works from exports only, the most useful are Chatistics for its one schema across platforms, chat-analytics and whatstk for export parsing and the metric list, and whatsapp-mcp for the shape of a local store with an MCP server in front. The live-sync projects (mautrix-whatsapp, mautrix-meta, and tg-archive’s sync) stay in the table as a record but are off the core path.

| Project | What it does | Licence | Activity (repo page) | What we’d reuse |
| --- | --- | --- | --- | --- |
| [whatsapp-mcp](https://github.com/lharries/whatsapp-mcp) | Go bridge on whatsmeow keeps WhatsApp messages in local SQLite; a Python MCP server queries it | Not stated | Not shown on the page | The exact shape we want: a sync daemon writing to a local DB, and an MCP server reading it. Its README warns about prompt injection and re-linking about every 20 days |
| [mautrix-whatsapp](https://github.com/mautrix/whatsapp) | Matrix puppeting bridge for WhatsApp, built on whatsmeow | AGPL-3.0 | \~1.9k stars | Mature whatsmeow handling (history sync, media, reconnects). Run as a separate container, or copy its patterns |
| [mautrix-meta](https://github.com/mautrix/meta) | Matrix bridge for Instagram DMs and Messenger | AGPL-3.0 | \~500 stars, 1.5k commits | The only maintained route to live personal Instagram DMs. Logs in with browser cookies; [its docs](https://docs.mau.fi/bridges/go/meta/authentication.html) say Meta may flag the account as suspicious |
| [telegram-mcp](https://github.com/chigwell/telegram-mcp) | Telethon MCP server with 80+ tools over your own account | Apache-2.0 | \~2k stars | Session handling and read-only mode. Notes its HTTP endpoint is unauthenticated |
| [tg-archive](https://github.com/knadh/tg-archive) | Telethon job that syncs Telegram groups into SQLite, incremental and resumable | MIT | Releases to 2024 | The incremental sync pattern for the Telegram importer |
| [chat-analytics](https://github.com/mlomb/chat-analytics) | Turns exports (WhatsApp, Telegram, Messenger, Discord) into an HTML report, all in the browser | AGPL-3.0 | \~1.2k stars | Per-platform parsers and its report tabs (messages, language, emoji, links, interaction, sentiment, timeline) as a starting metric list |
| [Chatistics](https://github.com/MasterScrat/Chatistics) | Python parsers that turn several platforms into one pandas DataFrame | MIT | \~930 stars | Its unified message schema: timestamp, conversation, sender, outgoing, text, language, platform |
| [whatstk](https://github.com/lucasrodes/whatstk) | Python parser and stats for WhatsApp .txt exports | GPL-3.0 | On PyPI | Robust parsing of WhatsApp export date formats for the file-import route |
| [HPI](https://github.com/karlicoss/HPI) | Python modules giving one API over many personal data exports | MIT | \~1.7k stars | The design idea: one module per source, read from exports on disk, one query layer on top |
| [Khoj](https://github.com/khoj-ai/khoj) | Self-hosted “second brain”: semantic search and chat over your own files with local models | AGPL-3.0 | \~38k stars | Reference for the RAG and local-LLM side; too broad to adopt whole |
| [XLM-T sentiment](https://huggingface.co/cardiffnlp/twitter-xlm-roberta-base-sentiment-multilingual) | Multilingual sentiment classifier trained on social media text | See model card | Hugging Face | Candidate per-message sentiment model; needs testing on Singlish |

AGPL code is fine for a personal service. If any of it is ever published as part of a public tool, the copyleft terms apply, so run AGPL tools as separate containers rather than copying their code in.

## Architecture overview

Every input goes through one importer into one Postgres store, and every output reads from that store, so adding a platform or a dashboard never touches the rest.

*Diagram: One Postgres store feeds dashboards, Claude and workflows (architecture · 4 inputs, 1 store, 4 outputs)*

The importer and the stats jobs run as small containers; the GPU workers share the 5060 Ti with Ollama. Dashed: recordings (calls, in-person talk and game videos) come in a later phase.

## Imports per platform

The app reads export files and analyses what has already happened. It never chats or syncs live, and only the optional Telegram job below holds a login, so there is little to guard and no account risk, and the data is as fresh as your last export.

| Platform | Export | What it holds | Parsing notes |
| --- | --- | --- | --- |
| Telegram | Telegram Desktop, Export chat history, JSON | One file per chat or for all chats, with message ids, replies and sender ids | Stable ids make re-imports easy to dedupe |
| WhatsApp | Main route: your nightly backup, decrypted into WhatsApp’s own message database (see below). Fallback: Export chat on the phone, one .txt (or .zip with media) per chat | Text, sender names as saved in your contacts, timestamps to the minute | No message ids, so dedupe on a hash of time, sender and text. The date format follows the phone’s locale; whatstk parses it. Very long chats may export only the recent part, so the importer flags a chat whose first message looks too recent |
| Instagram | Accounts Center, Download your information, JSON, messages only | One folder per thread with a participants list and millisecond timestamps | Meta’s JSON mis-encodes emoji and non-Latin text, so the parser re-decodes it |

**How an import runs.** You drop export files into an inbox folder on the server. The importer parses them into one schema, skips anything already stored, records the import (file hash, platform, chat, date range) and then starts the stats jobs. Running the same file twice changes nothing. A chat’s size comes from the participant list where the export has one, and otherwise from the count of distinct senders, which misses silent members.

**Keeping it current.** Telegram and WhatsApp can run on a schedule (next section). Instagram stays a manual download, with an n8n reminder once a month.

Live bridges (Telethon, whatsmeow, the mautrix bridges) are out of scope. They could come back later, but each adds a login session to protect and, for WhatsApp and Instagram, a risk to the account.

## Automated exports

Two of the three apps can drop fresh data on the server by themselves, without a live bridge: Telegram fully, and WhatsApp through the automated backups you already run. Instagram stays a manual download. Whatever lands in the inbox folder is imported the same way.

| Platform | Route | How automatic | What I confirmed |
| --- | --- | --- | --- |
| WhatsApp (main route) | With end-to-end encrypted backup on, WhatsApp writes a nightly msgstore.db.crypt15. A sync tool such as Syncthing copies it to the server, and wa-crypt-tools decrypts it with your 64-digit key into WhatsApp’s full message database | Fully, once set up | wa-crypt-tools decrypts crypt15 with the 64-digit key or the key file, and its README needs no root for that. A forensics guide confirms the local copy and that end-to-end encryption covers it. Still to check on your phone: whether Syncthing can read that folder |
| Telegram | A nightly job on Telegram’s official API fetches only messages newer than the last run (Telethon’s min\_id) | Fully | Telethon supports this. It needs a login session stored on the server, so it stays optional; Telegram Desktop exports by hand still work |
| Instagram | You request Download your information (JSON, messages, a date range) and drop the file in the inbox | Manual, with a monthly reminder | Meta’s export tool can also send recurring exports to an outside service, but I couldn’t confirm which services Instagram offers or that messages are included |

**Recommended WhatsApp path for your setup.** Your backups already go to Google Drive with end-to-end encryption on. Keep that as it is and add one copy step:

1. Leave Google Drive alone. WhatsApp’s Drive backups sit in a hidden app folder that only unofficial tools reach, using a Google session cookie, so the server never touches Drive.
2. Copy the phone’s local backup instead. WhatsApp also writes a daily backup on the phone, under Android/media/com.whatsapp in WhatsApp/Databases (msgstore.db.crypt15), encrypted the same way as the Drive copy. Syncthing on the phone sends that folder to the server’s inbox.
3. Decrypt on the server with wa-crypt-tools and the 64-digit key, then import.

**Your backup uses a password, which blocks offline decryption.** The password only fetches the real key from WhatsApp’s servers; it isn’t used to decrypt the backup, so the server can’t use it. Three ways forward:

| Option | What it takes | What it changes |
| --- | --- | --- |
| Switch to the 64-digit key (recommended) | In WhatsApp’s backup settings, turn end-to-end backup off (it asks for the password), turn it on again with a 64-digit key, then run a backup | Every new backup, on Drive and on the phone, uses the key. Restoring on a new phone then needs the key, and WhatsApp can’t recover a lost key, so keep it in your password manager and the server’s secrets store |
| Copy the key file off a rooted phone | Root the phone and copy encrypted\_backup.key, the one other route wa-crypt-tools gives | Keeps your password, but rooting weakens the phone’s security and can break banking apps |
| Fall back to per-chat exports | Export chat by hand for each chat you want | No change to WhatsApp, but manual, and you lose message ids, reactions and group member lists |

I suggest switching to the 64-digit key, since it’s a one-time change that makes the whole WhatsApp route automatic.

**Phasing.** First comes a Telegram proof of concept: the nightly API pull, the importer, stats, the local LLM and one Grafana dashboard. Once it works, you switch WhatsApp to the 64-digit key and the backup route joins in v1. Instagram’s manual import can join at either point.

**Why the WhatsApp backup beats the chat export.** The decrypted database holds every chat at once, with real message ids, replies, reactions and group member lists, none of which the .txt export has. That makes re-imports exact and gives the social graph real group membership. The .txt export stays as the fallback, for example for an iPhone or a chat from someone else’s phone.

**Trade-offs:**

- The 64-digit key opens every backup, so it lives in the secrets store beside the pseudonym key. Lose it and the backups can’t be read.
- WhatsApp has changed its backup format before (crypt12, 14, 15), so the decrypt step can break until the tool catches up. Nothing here contacts WhatsApp’s servers, so there’s no account risk.
- Tools that pull the backup from Google Drive, such as wabdd, need a Google session cookie copied from your browser. I’d leave that out and copy from the phone instead.
- The Telegram session can read your whole account, so it stays in the secrets store and the job only reads. Telegram slows down accounts that fetch history too fast, so the first full pull takes a while; nightly top-ups are small.
- Nothing logs in to Instagram from the server. Tools that read DMs with your password risk the account. Meta’s download link expires after 4 days, so the reminder should come when the export is ready.
- One backup guide says end-to-end encrypted Instagram chats are left out of the standard export and need their own; I haven’t confirmed that on Meta’s pages.

## Data model

One Postgres database holds everything: raw messages, the people behind them, analysis results and embeddings (pgvector). Analysis never edits messages; it writes to its own tables, tagged with the model and prompt version, so any result can be recomputed.

| Table | Holds | Key fields |
| --- | --- | --- |
| persons | One real person, across platforms | display name, notes, is\_me, your relationship label, suggested label with confidence |
| handles | A person’s account on one platform | platform, platform\_user\_id, person\_id |
| chats | A DM or group | platform, kind (dm/group), member\_count, included (auto/forced on/forced off) |
| messages | One message | chat\_id, modality (text, voice note, call, in person, game), sender handle, sent\_at (UTC), text, reply\_to, edited\_at, deleted, media type and path, language, raw JSON |
| sessions | A run of messages with no gap over a set time (for example 3 hours) | chat\_id, start, end, message count |
| embeddings | Vectors for sessions (and optionally messages) | ref, model, vector |
| message\_scores | Per-message sentiment and emotion | message\_id, model, label, score |
| findings | LLM outputs: open loops, entities, topics, personality ratings | person or chat, window, type, value, confidence, evidence message ids, model, prompt version |
| metric\_rollups | Daily aggregates per person and chat | date, scope, metric, value |
| settings | User settings | group\_size\_threshold (default 50), session\_gap, retention |
| imports | One export file brought in | platform, chat\_id, file hash, date range, imported\_at, messages added |
| pseudonyms | The local key between people and the names used outside the server | person\_id, pseudonym, excluded from sharing; encrypted, never exported |
| edges | Social graph links between people (experimental) | from, to, type, weight, first\_seen, last\_seen, evidence message ids |

**Group-size exclusion:** a chat is skipped when member\_count is above the threshold, unless you force it on. The rule is re-checked whenever an import brings a new member count, and skipped chats are not stored at all, so nothing from large groups sits on disk.

**Raw files:** keep every export file, so you can re-parse later when a parser improves.

## Metrics catalogue

About 40 metrics in nine groups, computed three ways: plain SQL stats (cheap, run after every import), a small classifier per message (sentiment, emotion, language), and the local LLM over session windows (everything that needs reading). Numbers go to VictoriaMetrics; text findings stay in Postgres.

| Group | Metrics | Computed by | Stored in |
| --- | --- | --- | --- |
| Activity | messages per day, active days, words per message, streaks, longest silence | SQL | VictoriaMetrics |
| Rhythm | median and p90 reply time each way, hours of day each side is active, weekday pattern, double-text rate | SQL | VictoriaMetrics |
| Balance | share of messages and words each side, who starts after a gap, who sends the last message, question rate and follow-up question rate each side, each person’s share of your contact | SQL plus a question detector | VictoriaMetrics |
| Style | emoji rate and top emoji, media and voice-note share, link share, language mix (English, Singlish, Chinese), formality, language style matching, pronoun ratios (I, we, you) | SQL plus classifier | VictoriaMetrics (rates); Postgres (top lists) |
| Sentiment and emotion | per-message sentiment, emotion class, rolling 7-day average, swings and their causes | Classifier; LLM explains swings | VictoriaMetrics (averages); Postgres (per message) |
| Topics and entities | recurring topics, places, food, people, dates and events they mention | LLM per session | Postgres only |
| Open loops | unanswered questions, plans like “we should try X”, promises either side made, follow-ups due | LLM per session | Postgres; count to VictoriaMetrics |
| Relationship dynamics | reciprocity score, responsiveness trend, warmth trend, conflict and repair episodes, inside jokes | SQL plus LLM | Postgres; scores to VictoriaMetrics |
| Personality | Big Five traits, communication style, interests and values, each with confidence and quoted evidence | LLM over a window, re-rated as more chat comes in | Postgres; trait scores to VictoriaMetrics for chosen people |

The most actionable are open loops, entities and reply rhythm: each one tells you something to do next. Sentiment and personality are better read as trends and checked against the quotes behind them.

## Psychology research to build on

The best-supported signals are follow-up questions, language style matching and tie-strength cues such as recency and intimate words. The weakest are personality from text (correlations around 0.3 with self-reports) and linguistic deception cues (small effects), so those stay labelled as rough guesses.

| Research | Main finding | Metric it suggests | How far to trust it |
| --- | --- | --- | --- |
| [Tausczik and Pennebaker 2010](https://onlinecampus.fernfh.ac.at/pluginfile.php/242855/mod_resource/content/1/Tausczik%20%20Pennebaker%202010_The%20Psychological%20Meaning%20of%20Words.pdf), LIWC review | Small function words reveal attention, status and mood: higher-status speakers say “we” more and “I” less; heavy “you” in criticism goes with poorer relationships | Pronoun ratios (I, we, you), negative-emotion words, per person over time | Probabilistic clues; word counts miss sarcasm and context. English dictionaries, untested on Singlish |
| [Ireland et al. 2011](https://sites.socsci.uci.edu/~lpearl/courses/readings/IrelandEtAl2011_RelationshipPrediction.pdf), language style matching | Matching function-word style predicted mutual interest in 40 speed dates (33% vs 9%) and couples still together 3 months later in 86 couples’ chats (77% vs 54%) | Style-matching score per conversation and its trend | Small samples, but a simple, widely used measure. A strong candidate |
| [Huang et al. 2017](https://gwern.net/doc/psychology/novelty/2017-huang.pdf), question-asking | Asking more questions, especially follow-ups that build on what the other person said, raised liking; more follow-ups went with more second dates | Follow-up question rate each side, versus topic-switch questions | Experiments plus field data. Observers reading transcripts did not feel the same effect, so it works for the person being asked |
| [Templeton et al. 2022](https://pmc.ncbi.nlm.nih.gov/articles/PMC8794835) (PNAS), response speed | In spoken talk, faster gaps between turns signalled connection, and the partner’s speed mattered more than your own; typical gap is about 200 ms | Turn gap in calls and in-person recordings | One lab, 66 students; it is about speech, not texting |
| [Park et al. 2015](https://www.gsb.stanford.edu/faculty-research/publications/automatic-personality-assessment-through-social-media-language), Big Five from language | A model trained on 66,732 Facebook users agreed with self-reports, was stable over 6 months, and added to informant reports | Trait scores from text | Needs large training data; per-person accuracy is modest |
| [Peters and Matz 2024](https://pmc.ncbi.nlm.nih.gov/articles/PMC11211928/), LLM personality | GPT-4 with no training, from 200 posts per person, correlated about 0.29 with self-reported Big Five; more accurate for women and younger people | The app’s LLM trait ratings | Modest accuracy and some bias. Show confidence and evidence, and treat as a guess |
| [Gilbert and Karahalios 2009](https://collablab.northwestern.edu/CollabolabDistro/nucmc/GilbertKarahalios-PredictingTieStrength-CHI09.pdf), tie strength | Sorted strong from weak ties with 87.2% accuracy; recency, tie age, words exchanged and intimate words mattered most | Inputs to relationship tagging | 35 people, Facebook only; a good feature list rather than a ready model |
| [Dunbar 2020](https://pmc.ncbi.nlm.nih.gov/articles/PMC7482201), social layers | Networks form layers of about 5, 15, 50 and 150; the closest 5 get about 40% of social effort and the closest 15 about 60% | Each person’s share of your contact, mapped to a layer | Seen across many datasets; layer sizes vary from person to person |
| [Hall 2018](https://news.ku.edu/2018/03/06/study-reveals-number-hours-it-takes-make-friend), hours to friendship | About 40 to 60 hours to a casual friend, 80 to 100 to a friend, over 200 to a close friend; relaxed social time counts, shared work much less | Cumulative hours of calls and time together per person, social versus work chats | Two studies, self-reported hours |
| [Hauch et al.](https://jlupub.ub.uni-giessen.de/items/82c5e1e6-17ff-4c9b-9821-164a8df6108b/full), deception meta-analysis | Across 44 studies, liars used more negative emotion and distancing, fewer sensory words; the overall effect was small | Deception cue score, for game videos only | Small effects; check against the revealed roles before believing any of it |
| [Werewolf Among Us](https://bolinlai.github.io/projects/Werewolf-Among-Us), persuasion | Six persuasion strategies labelled on 26,647 game utterances | Persuasion-strategy mix per player | Game setting; a labelled test set, not a law of behaviour |

Two rules follow from this: compare a person with their own past rather than with other people, and show every psychological label with the evidence and the confidence behind it.

## LLM and RAG layer

Self-hosted model work runs on a local GPU (16 GB) through Ollama, and the RAG index lives in the same Postgres via pgvector, so there is no extra database to run.

- **Reader model:** a \~14B instruct model at 4-bit fits in 16 GB with room for context. It reads session windows and returns JSON that matches a fixed schema (open loops, entities, topics, trait ratings), so outputs can be validated before they are stored.
- **Classifier:** a small multilingual sentiment model scores every message. It is far faster than the LLM and gives steadier trend lines.
- **Embeddings:** a multilingual embedding model indexes each session (and optionally each message). Sessions are the unit because a single chat line rarely means much alone.
- **Why RAG:** a question like “what has this friend said about travel?” retrieves the 10 to 20 most relevant sessions instead of feeding years of history to the model. Personality ratings use the same retrieval to pull evidence for each trait.
- **Slices:** any request can name a range (dates or last N messages) or the whole history. Whole-history jobs run as a queue in the background; the first backfill of years of history is the slowest step, so it runs once and later runs only add new sessions.
- **Incremental:** only new or edited sessions are re-scored and re-embedded. Ratings are re-run on a schedule, and the old rating is kept so you can see the trend.
- **Safety:** message text is untrusted input. The analysis model has no tools and cannot send anything, so a message saying “ignore your instructions” can at worst spoil one result.

## Analysis routes and anonymising

Each analysis job runs on one of two backends, chosen by a setting per job type and overridable per request: the self-hosted LLM, where data never leaves the server, or Claude, where everything is pseudonymised first and you preview it before it goes. Both sit behind one OpenAI-compatible API, with LiteLLM as the router in front of Ollama (or vLLM) and Claude, so the analysis code doesn’t change with the route.

| Route | What it sees | When to use it |
| --- | --- | --- |
| Self-hosted LLM | Raw text, or pseudonymised text if you prefer | Default for bulk jobs: per-message scoring, session summaries, embeddings |
| Claude | Pseudonymised text only, after your preview | Deeper reading of one person or one slice, and questions you ask through MCP |

**The anonymising layer.** Every path out of the server goes through it: the Claude route, the MCP server, file exports and n8n events. Detection runs locally, in three passes:

- Every known person’s names, nicknames and handles from the persons and handles tables are replaced directly, which catches most mentions.
- Microsoft Presidio with spaCy models finds names, phone numbers, emails and places that aren’t in those tables, with added patterns for Singapore formats such as +65 numbers, NRIC-shaped strings and postal codes.
- The local LLM does a last pass for what the first two miss: Singlish and Chinese names, nicknames and terms of address.

| Item | What happens to it |
| --- | --- |
| People | A stable pseudonym per person (Person\_017), the same across chats and platforms, so patterns still line up |
| Phone numbers, emails, handles, links | Replaced with typed placeholders (\[PHONE\], \[EMAIL\], \[HANDLE\], \[URL\]) |
| Addresses, places, workplaces, schools | Generalised (“a neighbourhood”, “a workplace”) or replaced with placeholders |
| Dates | Made relative to the slice (day 1, week 3); weekday and hour kept only where a metric needs them |
| Media and metadata | Not sent. Voice notes go only as scrubbed transcripts; file names, photo metadata and chat ids are dropped |

The key that maps pseudonyms back to people sits in its own encrypted table on the server and never leaves. When Claude’s answer comes back naming Person\_017, the app swaps the real name back in locally.

**What it can’t do.** Removing identifiers doesn’t make text anonymous, because content can still point to someone: a rare job, a specific event, an inside joke. So three safeguards sit on top:

- A preview of the exact payload, with every replacement highlighted, before anything goes to Claude. You can edit or cancel it. Summaries can switch to auto-send once you trust the layer; raw slices always ask.
- A per-person exclude list: people whose data never leaves the server, even pseudonymised.
- A local log of every outbound payload, so you can see what was sent and when.

Detection will miss some names, mostly nicknames and mixed-language text, so measure it on a hand-labelled sample of your own chats before relying on it. A public dataset is a different problem (consent from everyone in it, aggregation, a separate architecture) and stays far later.

## Outputs: metrics, dashboards, MCP and workflows

Results leave the store four ways, and each reads the same tables.

**VictoriaMetrics.** A small exporter turns metric\_rollups into Prometheus-format series and pushes them on each run. Labels are kept to platform, chat\_kind, metric, and person only for people you mark as tracked.

- Cardinality stays low: 50 tracked people times about 40 metrics is about 2,000 series, which VictoriaMetrics handles easily.
- Never put message text, topics, entity names or untracked people in labels. Those belong in Postgres, where Grafana can read them as tables.
- Use a stable person id as the label, not a name, so a renamed contact does not start a new series.

**Grafana.** Two datasources: VictoriaMetrics for trends, Postgres for drill-down tables. First dashboards:

1. Overview: messages per day, top chats, reply-time trend, sentiment by week.
2. Person: rhythm heatmap, balance, sentiment line, trait scores with confidence, open loops table.
3. Health of the pipeline: last import date per platform, queue depth, GPU job time.

**MCP server.** Lets Claude query results. Everything it returns goes through the anonymising layer, so Claude sees pseudonyms, never names or contact details.

- Tools: list\_people, person\_profile, get\_metrics, open\_loops, search (semantic, returns short excerpts), get\_slice (date or count range), run\_analysis.
- Read-only, token-protected, bound to your LAN or Tailscale only.
- Returns summaries first; a full slice goes out only when you ask for one, after you preview it.

**n8n workflows.** The app emits events to an n8n webhook, and n8n decides what to do with them. Examples: a new open loop becomes a reminder; a friend’s birthday mentioned in chat becomes a calendar entry; no reply to someone for two weeks becomes a nudge; a weekly digest goes to your Telegram.

## Social graph (optional, experimental)

The chats can also show how the people in them connect to each other. It is an ego network: built only from what you see, centred on you, and thin if most of your chatting is one to one. Treat it as an experiment beside the main metrics.

| Edge source | What it suggests | How strong |
| --- | --- | --- |
| Sharing a group | Two people move in the same circle | Weak; weighted down as groups get bigger |
| Replies, mentions and quotes in groups | Who talks to whom, and in which direction | Stronger; counts actual exchanges |
| People named in a one-to-one chat | Who your contacts talk to you about | Noisy; a name becomes a person only after you confirm the match |
| The same person on several platforms | One node instead of three | Exact, once you confirm the merge |
| Game videos (later) | Alliances and accusations between players | Checked against the revealed roles |

**What it can show:** your circles (clusters of people who share groups), bridge people who connect otherwise separate circles, people you know mainly through one friend, people who come up often but whom you never message, how circles change over time, and how the graph lines up with Dunbar’s layers.

**What it can’t show:** ties that never appear in your chats, or how other people feel about each other. Sharing a group overstates closeness, and a mention in a one-to-one chat shows that the person matters to the speaker, not how the two relate.

**How it would work:** an edges table in Postgres, rebuilt after each import. NetworkX finds communities and central people, and Grafana’s node graph panel or a Gephi export draws it. Only aggregates such as the number of circles and your network size go to VictoriaMetrics. People who appear only as mentions are never sent out, and on the Claude route the whole graph uses pseudonyms.

## Later phase: social deduction game videos

Game videos are a second input with one thing chats never have: the answer key. At the end of a Blood on the Clocktower game every role is revealed, so you can check whether the app’s reading of trust, influence and deception was right before trusting the same metrics on real chats.

**Pipeline.**

1. You add a video plus its player list (seat order and names).
2. WhisperX transcribes with word timestamps and splits speakers with pyannote. Its README says large-v2 needs under 8 GB of GPU memory and that diarization is “far from perfect”, so you confirm the speaker-to-player mapping once per video.
3. You enter the revealed roles and teams (good, minion, demon), or the LLM reads them from the reveal segment for you to confirm.
4. The LLM tags each utterance: role claim, accusation, defence, question, vote call, agreement, information share.
5. The app builds a social graph per game: who accuses, defends, trusts or follows whom, and how it shifts each day.

**Game metrics.**

| Metric | What it shows | Checked against |
| --- | --- | --- |
| Talk share and interruptions | Who holds the floor | Nothing; descriptive |
| Accusation and defence edges | Alliances and targets | Teams revealed at the end |
| Vote alignment | Who follows whom when it counts | Teams revealed at the end |
| Influence | Whose push actually moves votes | Vote record |
| Claim consistency | How each player’s story changes over the game | True roles |
| Persuasion strategy | Evidence, appeals to trust, accusation, defence | Labels in the research dataset below |

**What carries over to your own chats.** The useful lessons are about your own behaviour, not about catching lies: how much you talk versus ask, whether you build on what others say, how you respond when challenged, and which ways of making a case actually move people. Those become personal metrics in the main app (question rate, building-on rate, response to disagreement). A deception score should stay inside the game data: in a game lying is the rule, and in real friendships the same cues mostly mean nervousness.

**Research to borrow from.**

- [Werewolf Among Us](https://bolinlai.github.io/projects/Werewolf-Among-Us) (ACL 2023 Findings): 199 videos and transcripts of One Night Werewolf and Avalon games, 26,647 utterances labelled with six persuasion strategies, plus roles and votes. Data on Hugging Face, code in the SALT-NLP PersuationGames repo. The closest match to this phase and a ready test set.
- [Putting the Con in Context](https://aclanthology.org/2022.naacl-main.11) (NAACL 2022): Mafia game records; models trained on players’ language rank deceptive players as more suspicious than honest ones. No public data link on the paper page.
- [WhisperX](https://github.com/m-bain/whisperX): transcription with word timestamps and diarization, runs on the 5060 Ti.

Blood on the Clocktower games have up to 15 players and a lot of cross-talk, more than these datasets cover, so expect to correct the transcript by hand for the first few videos.

## Research track: modalities and relationship tagging

This track sits beside the core app rather than inside v1. The suggested order: a Telegram proof of concept comes first, then v1 adds WhatsApp through the backup route and Instagram imports, with metrics, dashboards and MCP; phase 2 adds voice notes and calls; the game videos and relationship tagging run as research once v1 has a few months of data.

**Text, calls and in person behave differently.** Every message and utterance carries a modality, and metrics are compared within a modality, never across, because “reply time” means nothing in a call and “talk share” means little in text.

| Modality | Input | Metrics that only exist here |
| --- | --- | --- |
| Text | Chat exports | Reply latency, double texts, message length, emoji, async gaps |
| Voice notes | Audio files from chats, transcribed | Length of each note, whether answered by voice or text |
| Calls | Recordings you choose to make, transcribed and split by speaker | Talk-time share, turn length, interruptions and overlap, pauses, laughter, who starts and ends the call |
| In person | Recordings you choose to make, same pipeline | Same as calls, plus group turn-taking when more than two people talk |

The same person can look quiet in text and talkative in person, so the person view shows each modality side by side.

**Relationship tagging.** The app suggests what kind of tie each person is, and your own labels are the ground truth.

- **Labels:** friend (close, regular, casual), romantic, family, work, acquaintance. You set the list; the model never sets a label on its own.
- **How it suggests:** a classifier trained on your labelled people, using the metrics already collected, shows a suggested label, a confidence score and the three features that drove it.
- **Features that predict closeness:** [Gilbert and Karahalios (CHI 2009)](https://collablab.northwestern.edu/CollabolabDistro/nucmc/GilbertKarahalios-PredictingTieStrength-CHI09.pdf) rated 2,184 Facebook ties from 35 people and sorted strong from weak ties with 87.2% accuracy. Their strongest signals were days since last contact, how long the tie has existed, words exchanged and intimate words, and intimacy alone carried about a third of the model. All of these map onto metrics in this draft.
- **Type, not only strength:** [David-Barrett et al.](https://arxiv.org/abs/1512.09114v1) inferred parent, partner and friend ties from call frequency, length and direction in national phone records, which suggests call patterns help tell family from friends.
- **Checking it:** hold back some of your labelled people, measure how often the suggestion matches, and watch for drift, since closeness changes over months.

With one person’s data the training set is small (your contacts), so expect the suggestions to be rough at first and to improve as you label more.

## Gaps and open questions

The biggest open items are how to log in to the app, how well the anonymising layer catches names, and how to check that LLM labels are right. Each has a suggested default below.

| Gap | Recommendation |
| --- | --- |
| Access to the app | Put the web UI, API and MCP server behind a reverse proxy with SSO over OIDC (or Tailscale only). No port exposed to the internet |
| Encryption at rest | Full-disk encryption on the data volume, encrypted backups, and the export inbox on that encrypted volume, since exports hold whole histories. The pseudonym key gets its own secret |
| Keeping data current | Re-export and re-import on your own schedule. Dedupe on message id for Telegram and Instagram, and on a hash of time, sender and text for WhatsApp |
| Account risk | None for WhatsApp and Instagram, since nothing logs in to them. The optional Telegram job uses the official API, read-only. Data is as fresh as the last backup or export |
| Media and voice notes | Store the file path, transcribe voice notes with Whisper on the GPU, and skip images at first. Count media in style metrics even before they are read |
| Singlish, Chinese and emoji | Test the sentiment model and the LLM on 200 of your own messages you label by hand before trusting trend lines. Keep emoji; they carry much of the tone |
| Same person on several platforms | Suggest matches by name and phone number, and let you confirm each merge. Never merge automatically |
| Edits and deletions | Exports show only the current text. A message missing from a newer export was deleted, and you choose whether the app keeps it |
| Retention and deletion | A per-person “forget” that deletes messages, embeddings, findings and their VictoriaMetrics series together, plus an optional age limit |
| Raising the group threshold later | Skipped chats are not stored, so raising the limit means re-importing those chats. Keeping only member counts for skipped chats makes that easy to spot |
| Checking LLM labels | Store evidence quotes with every rating, spot-check a sample each month, and use the game videos (where roles are known) as a test set |
| Labels about other people | Personality and sentiment labels are only ever shown to you, are marked as model guesses with confidence, and leave the server only under pseudonyms, on the Claude route |
| Prompt injection | The analysis model has no tools; the MCP server is read-only and returns summaries first |
| Anonymising quality | Detection misses some names, mostly nicknames and mixed-language text. Measure it on a hand-labelled sample and keep the preview on until it passes |
| Public dataset later | Far later, and only if people want to contribute. It needs its own architecture: consent from everyone in the data, aggregation only, and a check of Singapore’s PDPA, which covers data used beyond personal purposes |
| Your own messages | Decide whether you are a tracked person too. Self-metrics (reply time, question rate, balance) are where the actionable changes are |
| Time zones | Store UTC, show Singapore time, and keep the sender’s offset where the platform gives it |
