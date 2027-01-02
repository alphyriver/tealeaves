# Every setting

<!-- Made from app/tealeaves/settings_list.py by `python -m tealeaves config reference`. Change the list, not this page. -->

What each setting does, what it is without a change, and what a change makes again. [Settings](../install/settings.md)
says how to set one, and [Keys and passwords](../install/keys.md) lists the keys.

- **In small letters**, such as `filters.group_size_limit`: a setting of the app. Its line in `.env` is `TEALEAVES__` and the
    name in capitals, with two underscores for each dot: `TEALEAVES__FILTERS__GROUP_SIZE_LIMIT=50`. It can be in `config.yaml`
    too.
- **In capitals**, such as `BACKUP_AT`: a line in `.env` as it stands. With `app/docker-compose.yml`, that file says which of
    them it reads.
- **On the page** says where the app changes it too. Settings has the value now, where it comes from and its line for `.env`,
    under Details.

**Which value wins:** the environment, `.env` included, then what you changed in the app, then `config.yaml`, then the default.

**When a change is used:** a line in `.env` with `docker compose up -d`, and a change in the app right away, unless the text says
otherwise. What a change makes again starts by itself when you make it in the app. After a change in `.env` or `config.yaml`,
each chat follows with its next import.

## Everyday settings

Who you are, what is imported, and what the worker writes about it.

| Setting | Default | What it does | On the page |
| --- | --- | --- | --- |
| `me.names` | `[]` | Names and nicknames people use for you. They find your messages, and are replaced with Self in anything sent to an outside model or a connected app. | Settings, Account |
| `me.telegram_user_id` | not set | Your Telegram user id. Only an export of a single chat needs it, because it doesn't say which account is yours. A change is used with the next import. | Settings, Account |
| `me.display_name` | `Me` | Your name as the pages show it. An outside model or a connected app gets Self. |  |
| `timezone` | `UTC` | The time zone that every date, hour and week is counted in, such as America/New_York or Europe/Berlin. The figures follow with the next import. |  |
| `import.schedule` | `0 3 * * *` | When the Telegram pull runs, as a cron line in your time zone. The Settings page sets a time of day. | Settings, Schedules |
| `import.platforms.telegram.api_pull` | `false` | Whether the Telegram pull runs on its schedule. Connect Telegram first. | Import |
| `import.platforms.telegram.selection` | `ask` | What happens to a new chat: ask waits for your answer, all_except pulls it, only leaves it out. A change is used with the next pull. | Chats |
| `import.platforms.telegram.profile_pictures` | `true` | Whether the pull fetches the pictures of people you track or analyse, and yours. Off deletes them. | Settings, Importing |
| `import.edit_recheck_days` | `7` | Messages from this many days back are fetched again, so edits replace the stored copy. 0 never looks. A change is used with the next pull. | Settings, Importing |
| `filters.group_size_limit` | `50` | Groups with more members than this are left out. A change is used with the next import. The figures are worked out again. | Settings, Importing |
| `filters.include_channels` | `false` | Import channels too. A change is used with the next import. The figures are worked out again. | Settings, Importing |
| `filters.include_bots` | `false` | Import chats with bots too. A change is used with the next import. The figures are worked out again. | Settings, Importing |
| `filters.include_saved_messages` | `false` | Import Saved Messages too. A change is used with the next import. The figures are worked out again. | Settings, Importing |
| `filters.history_from` | not set | Messages before this date are not read. Not set reads the whole history. A change is used with the next import. The figures are worked out again. | Settings, Importing |
| `filters.exclude` | `{"chats": []}` | Chats that are never imported, by their ids: {chats: [1234, 5678]}. |  |
| `analysis.tracked_only_llm` | `true` | Summaries and ratings only for people you track, or for everyone, which takes much longer. A change is used with the worker's next job. With everyone, a chat gets its summaries after its next import. The figures are worked out again. | Settings, Analysis |
| `analysis.llm_hours` | not set | The hours in which the language model works, such as 01:00-07:00. Not set is any time. Imports and mood scoring run at any time. | Settings, Schedules |
| `analysis.session_gap_hours` | `3` | A longer pause starts a new conversation. Every chat is grouped again, and conversations that change get a new summary. The figures are worked out again. | Settings, Analysis |
| `analysis.max_session_messages` | `200` | A conversation longer than this is summarised from its first and last messages. A change is used with the worker's next job. The figures are worked out again. | Settings, Analysis |
| `analysis.summary_min_messages` | `1` | A conversation shorter than this gets no summary, unless one of its messages asks a question or names a day or a time. A change is used with the worker's next job. The figures are worked out again. | Settings, Analysis |
| `analysis.label_window_days` | `180` | How far back ratings of a person look, in days. A change is used the next time someone's ratings are made, after new messages. The figures are worked out again. | Settings, Analysis |
| `analysis.label_min_words` | `2000` | Someone who wrote fewer words than this in that time gets no ratings. A change is used the next time someone's ratings are made, after new messages. The figures are worked out again. | Settings, Analysis |
| `analysis.open_loops_window_days` | `90` | How far back follow-ups look, in days. A change is used after new messages. The figures are worked out again. | Settings, Analysis |
| `analysis.rollup_history_runs` | `10` | How many past runs keep their figures for comparing. 0 keeps none. A change is used with the worker's next job. The figures are worked out again. | Settings, Analysis |
| `analysis.values_dictionary` | not set | The path of a values dictionary (.dic) that you downloaded. Not set, values aren't counted. The figures follow with the next import. |  |
| `import.inbox_poll_seconds` | `60` | How often the import folder is looked at, in seconds. |  |
| `import.max_extract_bytes` | `2147483648` | The most chat data that is taken out of one export, in bytes. |  |

## Models

Which models run, where, and how they are asked. Settings, Models shows which one does each job, and whether it works.

| Setting | Default | What it does | On the page |
| --- | --- | --- | --- |
| `COMPOSE_PROFILES` | empty | What else to run, with commas between: `ollama`, `obs`, and `names` for the [name model](../guides/name-model.md). |  |
| `GPU` | empty | `nvidia` to use an NVIDIA graphics card. If an older `.env` has no such line, `nvidia` is used. |  |
| `LLM_API_BASE` | `http://ollama:11434` | Your own model server's address, ending in `/v1`. If the reading model is there: the privacy checks have to be measured again before anything is sent, except on the privacy level My own decision. |  |
| `LLM_READER` | `ollama_chat/qwen2.5:14b` | The reading model: it writes summaries and ratings, and answers questions. After a change, what the old one wrote stays until you [make it again](../install/switching-models.md). `none` leaves it out, and the search model can still run. The privacy checks have to be measured again before anything is sent, except on the privacy level My own decision. |  |
| `LLM_READER_ALT` | `ollama_chat/qwen3:14b` | A second reading model, for [comparing two](../install/tuning-models.md#compare-two-models). |  |
| `LLM_EMBED` | `ollama/bge-m3` | The search model: an embedding model with 1024 dimensions. The search index is made again when it changes. |  |
| `LLM_READER_API_BASE` | `LLM_API_BASE` | The reading model's own address, when it runs on [another server](../install/local-models.md#each-model-on-its-own-server). The privacy checks have to be measured again before anything is sent, except on the privacy level My own decision. |  |
| `LLM_READER_ALT_API_BASE` | `LLM_API_BASE` | The second reading model's. |  |
| `LLM_EMBED_API_BASE` | `LLM_API_BASE` | The search model's. |  |
| `LLM_OUTSIDE` | `anthropic/claude-sonnet-5-5` | The outside model, used only by jobs you route to it. Any model LiteLLM supports, as `provider/model`. Once set, no key from Settings is used. |  |
| `LLM_REQUEST_TIMEOUT` | `600` | Seconds the model gateway waits for one answer. The app has a limit of its own, `llm.timeout_seconds`. |  |
| `WORKER_RUNTIME` | as GPU | `runc` runs the worker alone on the processor. Set `TEALEAVES__ANALYSIS__CLASSIFIER__BACKEND=lexicon` with it, or the mood model runs there too, which takes days for a long history. |  |
| `OLLAMA_RUNTIME` | as GPU | `runc` runs the bundled Ollama alone on the processor, slowly. |  |
| `OLLAMA_NUM_PARALLEL` | `1` | Requests the bundled Ollama answers at once, to match `analysis.model_slots`. |  |
| `OLLAMA_NO_CLOUD` | `1` | The bundled Ollama's cloud models are off, and it fetches no list of suggested models from `ollama.com`. `0` allows both. |  |
| `NAMES_JOB_MEMORY` | `10g` | The memory limit of the job that trains the [name model](../guides/name-model.md). |  |
| `llm.timeout_seconds` | `600` | How long to wait for one answer, in seconds. The gateway's own limit, `LLM_REQUEST_TIMEOUT`, applies too: the lower of the two counts. A change is used with the worker's next job. | Settings, Server |
| `analysis.models.local` | `local-reader` | The gateway's name for the reading model. Each chat's summaries are written again after its next import. The privacy checks have to be measured again before anything is sent, except on the privacy level My own decision. |  |
| `analysis.models.embed` | `local-embed` | The gateway's name for the search model. Every summary is indexed again. |  |
| `analysis.models.outside` | `outside-reader` | The gateway's name for the outside model. If summaries are set to it, each chat's older ones are written again after its next import. That can send those conversations, and counts towards the monthly budget. |  |
| `analysis.embeddings` | `true` | Index summaries and messages by meaning, for Ask, search and topics. Without it, a long list of topics stays ungrouped. |  |
| `analysis.model_slots` | `1` | How many model jobs run at once, 1 to 4. The model server has to answer as many. |  |
| `analysis.context_tokens` | not set | The most tokens in one request, for a model server that doesn't say. Not set is 16,384. |  |
| `analysis.retrieval` | `false` | Long jobs read the conversations closest to what they look for and a spread of others, instead of the newest. |  |
| `analysis.retrieval_sessions` | `200` | How many conversations such a job reads. |  |
| `analysis.ask_sessions` | `12` | The most conversation summaries that one answer reads. |  |
| `analysis.topics_max` | `15` | Someone with more topics than this gets them grouped by meaning, to at most this many. |  |
| `analysis.topics_group_distance` | `0.2` | Topics closer than this always become one, from 0 for the same meaning to 1. |  |
| `analysis.classifier.backend` | `transformers` | How the mood of a message is scored: transformers for a model, lexicon for a word list. Without a graphics card (`GPU`), the word list. Messages that are already scored keep their score until `python -m tealeaves rescore`. |  |
| `analysis.classifier.sentiment_model` | `cardiffnlp/twitter-xlm-roberta-base-sentiment` | The mood model. Messages that are already scored keep their score until `python -m tealeaves rescore`. |  |
| `analysis.classifier.emotion_model` | not set | A model for emotions, if you want them scored. Messages that are already scored keep their score until `python -m tealeaves rescore`. |  |
| `analysis.classifier.formality_model` | not set | A model for how formal English messages are. Messages that are already scored keep their score until `python -m tealeaves rescore`. |  |
| `analysis.classifier.device` | `auto` | Where the mood model runs: auto, cpu, cuda, or cuda:1 for the second graphics card. |  |
| `analysis.classifier.batch_size` | `64` | How many messages the mood model scores at once. |  |
| `analysis.classifier.half_precision` | `false` | Score faster on a graphics card, once `python -m tealeaves sentiment-check` agrees. Messages that are already scored keep their score until `python -m tealeaves rescore`. |  |
| `llm.base_url` | `http://litellm:4000/v1` | The model gateway's address. The privacy checks have to be measured again before anything is sent, except on the privacy level My own decision. |  |
| `llm.model_server.kind` | `ollama` | What answers for your own models: ollama, openai for any OpenAI-compatible server, or none. It is asked which model it has, never sent a message. |  |
| `llm.model_server.url` | not set | That server's address. Not set, the address in `LLM_READER_API_BASE` or `LLM_API_BASE`. |  |
| `llm.model_server.ids` | `{}` | That server's own name for each of the gateway's, such as {local-reader: my-model}, where it can't be worked out. |  |
| `llm.temperature` | `0.2` | How much answers may vary, from 0. |  |
| `llm.rating_temperature` | `0.0` | The same for ratings. |  |
| `llm.json_schema` | `false` | Send the form of the answer with each request, so that the server keeps to it. |  |
| `llm.cache_prompt` | `false` | Reuse the part that a job's requests share. For llama.cpp's server. |  |
| `llm.thinking` | not set | off, for a model that thinks before it answers. Not set leaves it to the model. |  |

## Privacy and sharing

What may be sent to an outside model or a connected app, and what checks it first.

| Setting | Default | What it does | On the page |
| --- | --- | --- | --- |
| `analysis.outside.enabled` | `false`, unless a job is set to the outside model | Whether any job may use the outside model. With No, every job runs on your own. A change is used with the worker's next job. If summaries are set to the outside model, each chat's older ones are written again after its next import. With Yes, that can send those conversations, and counts towards the monthly budget. | Settings, Sharing |
| `analysis.outside.privacy_level` | `careful` | What has to hold before text goes to the outside model. careful: every [privacy check](how-names-are-replaced.md#when-text-has-to-wait) passes. own_decision: the checks that are on have to work, but how many names they caught on your chats no longer decides. as_written: real names and messages go, and nothing is checked. | Settings, Sharing |
| `mcp.privacy_level` | `careful` | The same for connected apps. | Settings, Sharing |
| `analysis.outside.require_preview` | `per_job_type` | Asking before a send: per_job_type approves a kind of request for 30 days, always asks about each one, never sends without asking, but for the first question on Ask. | Settings, Sharing |
| `analysis.outside.monthly_token_budget` | `2000000` | The most tokens sent to the outside model in a month. Requests over it wait. 0 is No limit. Your own model at an outside address isn't counted. | Settings, Sharing |
| `analysis.routes.session_summary` | `local` | Where summaries are written: local or outside. A change is used with the worker's next job. Each chat's older summaries are written again after its next import. With outside, that can send those conversations, and counts towards the monthly budget. | Settings, Sharing |
| `analysis.routes.person_labels` | `local` | The same for how someone comes across. A change is used with the worker's next job. | Settings, Sharing |
| `analysis.routes.open_loops` | `local` | The same for follow-ups. A change is used with the worker's next job. | Settings, Sharing |
| `analysis.routes.topics` | `local` | The same for topics. A change is used with the worker's next job. | Settings, Sharing |
| `analysis.routes.self_profile` | `local` | The same for your own profile. A change is used with the worker's next job. | Settings, Sharing |
| `analysis.routes.ask` | `local` | Where the questions you ask are answered. Your own model does, whatever this says, unless `LLM_READER=none` says that you have none. A change is used with the worker's next job. | Settings, Sharing |
| `analysis.own_model_reads` | `names` | What your own model reads: names, or stand_ins such as Person_001. It reads stand-ins anyway while it runs outside your network, or while the app can't tell where it runs. A change is used with the worker's next job. Every summary is written again. | Settings, Sharing |
| `anonymiser.presidio` | `true` | A second look for names, places and numbers in anything sent out (Presidio). The privacy checks have to be measured again before anything is sent, except on the privacy level My own decision. | Settings, Sharing |
| `anonymiser.llm_sweep` | `true` | Your own model reads each request to the outside model again and replaces what was missed. While it is off, nothing is sent on the privacy level careful. | Settings, Sharing |
| `anonymiser.llm_sweep_mcp` | `false` | The same for answers to connected apps, which then take longer. | Settings, Sharing |
| `anonymiser.without_own_model` | `false` | With `LLM_READER=none`, the other checks are enough, as no model of yours can make the extra one. They have to catch as many names on your own chats as with it. The privacy checks have to be measured again before anything is sent, except on the privacy level My own decision. | Settings, Sharing |
| `anonymiser.dates` | `relative` | Dates in anything sent out: relative (3 days ago) or exact. | Settings, Sharing |
| `analysis.routes.check_labels` | `none` | The reviewing model labels 50 conversations: mcp, or none for off. A change is used with the next import. | Settings, Sharing |
| `analysis.routes.check_short` | `none` | The same for short conversations. A change is used with the next import. | Settings, Sharing |
| `analysis.routes.check_pairs` | `none` | The same for pairs from comparing two models. A change is used with the next import. | Settings, Sharing |
| `analysis.routes.check_traits` | `none` | The same for trait ratings. A change is used with the next import. | Settings, Sharing |
| `analysis.routes.check_politeness` | `none` | The same for politeness ratings. A change is used with the next import. | Settings, Sharing |
| `mcp.server_token` | `true` | Whether the token in `MCP_TOKEN`, if there is one, works for apps. | Apps |
| `mcp.enabled` | `true` | Whether the server for connected apps runs. |  |
| `mcp.calls_keep_days` | `180` | How many days the record of each app's calls is kept. 0 keeps it all. |  |
| `mcp.rate_limit_per_minute` | `60` | The most calls a minute for each token. |  |
| `anonymiser.regions` | `[]` | Countries whose own patterns run too, such as [sg]. [How names are replaced](how-names-are-replaced.md#patterns-for-a-country) lists them. The privacy checks have to be measured again before anything is sent, except on the privacy level My own decision. |  |
| `anonymiser.gate.min_recall` | `0.95` | The share of names that the checks must have caught when they were last measured, before anything is sent. |  |
| `anonymiser.gate.min_mentions` | `100` | The fewest names a measurement must have read. |  |
| `anonymiser.gate.max_age_days` | `30` | How many days a measurement counts. |  |
| `anonymiser.name_model.enabled` | `false` | Ask the [name model](../guides/name-model.md) too. While it doesn't answer, nothing is sent. The privacy checks have to be measured again before anything is sent, except on the privacy level My own decision. |  |
| `anonymiser.name_model.kind` | `trained` | trained for the one you train, gliner2 for a ready-made one, gliner for the one before it. The privacy checks have to be measured again before anything is sent, except on the privacy level My own decision. |  |
| `anonymiser.name_model.path` | `/models/names/v1` | Where training writes the model. |  |
| `anonymiser.name_model.gliner_model` | `urchade/gliner_multi-v2.1` | The model for the kind gliner. The privacy checks have to be measured again before anything is sent, except on the privacy level My own decision. |  |
| `anonymiser.name_model.threshold` | not set | Lower finds more names, and replaces more ordinary words. Not set is 0.5, and for `gliner2` 0.35, or 0.2 in text with Chinese, Japanese, Korean or Thai. The privacy checks have to be measured again before anything is sent, except on the privacy level My own decision. |  |
| `anonymiser.name_model.device` | `cpu` | Where it runs: cpu, cuda or auto. |  |
| `anonymiser.name_model.url` | `http://names:8082` | Its address. |  |
| `anonymiser.name_model.timeout_seconds` | `60` | How long to wait for it, in seconds. |  |

## Deployment

Addresses, ports, backups, sign-in and storage.

| Setting | Default | What it does | On the page |
| --- | --- | --- | --- |
| `TEALEAVES_TAG` | this file's release | The release to run. |  |
| `COMPOSE_PROJECT_NAME` | `tealeaves` | The name the containers and volumes start with. Set another for a second install on the same machine. |  |
| `TZ` | `UTC` | The time zone `BACKUP_AT` is in. |  |
| `BACKUP_AT` | `02:30` | When the nightly backup runs. |  |
| `BACKUP_DIR` | `./backups` | Where the backups go, best on another disk. |  |
| `BACKUP_KEEP_DAILY` | `7` | Nightly copies to keep, at least 1. |  |
| `BACKUP_KEEP_WEEKLY` | `4` | Weekly copies to keep, 0 for none. |  |
| `API_BIND` | `127.0.0.1` | The address the web app listens on. |  |
| `API_PUBLISH_PORT` | `8080` | The web app's port. |  |
| `API_TRUSTED_PROXIES` | empty | The addresses your [reverse proxy](../guides/reverse-proxy.md) connects from. Requests from anywhere else are then refused. |  |
| `API_AUTH_HEADER` | empty | A header your proxy sets once someone has signed in there. Requests without it are refused. |  |
| `MCP_BIND` | `127.0.0.1` | The address the server for connected apps listens on. |  |
| `MCP_PUBLISH_PORT` | `8081` | That server's port, also in the address on the Apps page. |  |
| `MCP_ALLOWED_HOSTS` | `localhost:8081,127.0.0.1:8081` | The host names apps may reach it by. By default, only this machine at `MCP_PUBLISH_PORT`. |  |
| `MCP_TRUSTED_PROXIES` | empty | The addresses the proxy in front of it connects from. |  |
| `POSTGRES_BIND` | `127.0.0.1` | The address Postgres listens on, for a Grafana outside this stack. |  |
| `POSTGRES_PUBLISH_PORT` | `5433` | Postgres' port. |  |
| `mcp.public_url` | empty | The address that connected apps use, as the Apps page shows it. |  |
| `mcp.internal_url` | empty | Where the web app reaches that server inside the stack, to say whether it answers. Empty, it goes by the server's own sign of life. |  |
| `auth.session_days` | `7` | How many days a sign-in lasts without use. |  |
| `auth.session_max_days` | `30` | How many days a sign-in lasts at most. |  |
| `storage.photos` | `database` | Where profile pictures are kept: database or s3. The pictures in the other place are deleted, and the next pull fetches them again. |  |
| `storage.s3.endpoint` | empty | The S3 server's address. |  |
| `storage.s3.bucket` | empty | An existing bucket. |  |
| `storage.s3.prefix` | `photos/` | What each object's name starts with. |  |
| `storage.s3.region` | `us-east-1` | The region the server expects. |  |
| `metrics.victoriametrics_url` | empty | The VictoriaMetrics that figures are sent to, for the [dashboards](../guides/dashboards.md). Empty, none are sent. Without this line, an install from before 0.13.0 that sent them to the bundled one goes on doing so. |  |
| `metrics.push_after_import` | `true` | Send figures there after each import. |  |
| `metrics.min_messages_for_series` | `20` | Chats with fewer messages than this get no figures of their own on the dashboards. A change is used with the worker's next job. The figures are worked out again. | Settings, Server |
| `import.inbox_dir` | `/data/inbox` | The folder inside the container that exports are read from. |  |
| `exports.runs_dir` | `/data/runs` | The folder inside the container that exported runs are written to. |  |
