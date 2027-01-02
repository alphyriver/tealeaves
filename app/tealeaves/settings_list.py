"""Every setting in one list: what it does, and what a change does (#395).

The Settings page shows these facts, and docs/reference/settings.md is made from them:

    python -m tealeaves config reference > ../docs/reference/settings.md

tests/test_settings_list.py fails when the list, config.py, the page, the example files or the docs disagree. Defaults
aren't written here: they are DEFAULTS in config.py, and docker-compose.yml's for the lines only that file reads. Keys and
passwords aren't settings; docs/install/keys.md lists them.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from . import config as cfg

GROUPS = {
    "everyday": ("Everyday settings", "Who you are, what is imported, and what the worker writes about it."),
    "models": ("Models", "Which models run, where, and how they are asked. Settings, Models shows which one does "
               "each job, and whether it works."),
    "privacy": ("Privacy and sharing", "What may be sent to an outside model or a connected app, and what checks it first."),
    "deployment": ("Deployment", "Addresses, ports, backups, sign-in and storage."),
}

# When a change made in the app is used. A line in .env or config.yaml is used from the next start of the containers.
NOW = "right away"
IMPORT = "with the next import"
JOB = "with the worker's next job"
RATINGS = "the next time someone's ratings are made, after new messages"

RESCORE = "Messages that are already scored keep their score until `python -m tealeaves rescore`."
MEASURE = "The privacy checks have to be measured again before anything is sent, except on the privacy level My own decision."
MEASURE_READER = "If the reading model is there: " + MEASURE[0].lower() + MEASURE[1:]
SENDS = "That can send those conversations, and counts towards the monthly budget."


@dataclass(frozen=True)
class Setting:
    key: str          # a config key; in capitals, a line in .env that only docker-compose.yml reads
    group: str
    what: str
    name: str = ""    # its name on the Settings page, where it has no control of its own there
    when: str = ""    # for a setting the app can change: when a change is used
    again: str = ""   # what a change makes again, or what has to be made again by hand
    later: str = ""   # the same after a change in a file, where the app doesn't start it at once
    unless: str = ""  # when the default is the other one


S = Setting
SETTINGS = [
    # --- everyday
    S("me.names", "everyday", "Names and nicknames people use for you. They find your messages, and are replaced with Self in "
      "anything sent to an outside model or a connected app", when=NOW),
    S("me.telegram_user_id", "everyday", "Your Telegram user id. Only an export of a single chat needs it, because it doesn't "
      "say which account is yours", when=IMPORT),
    S("me.display_name", "everyday", "Your name as the pages show it. An outside model or a connected app gets Self", "Your name on the pages"),
    S("timezone", "everyday", "The time zone that every date, hour and week is counted in, such as America/New_York or "
      "Europe/Berlin", "Time zone", again="The figures follow with the next import."),
    S("import.schedule", "everyday", "When the Telegram pull runs, as a cron line in your time zone. The Settings page sets a "
      "time of day", when=NOW),
    S("import.platforms.telegram.api_pull", "everyday", "Whether the Telegram pull runs on its schedule. Connect Telegram first",
      "Nightly pull", when=NOW),
    S("import.platforms.telegram.selection", "everyday", "What happens to a new chat: ask waits for your answer, all_except "
      "pulls it, only leaves it out", "New chats", when="with the next pull"),
    S("import.platforms.telegram.profile_pictures", "everyday", "Whether the pull fetches the pictures of people you track or "
      "analyse, and yours. Off deletes them", when=NOW),
    S("import.edit_recheck_days", "everyday", "Messages from this many days back are fetched again, so edits replace the "
      "stored copy. 0 never looks", when="with the next pull"),
    S("filters.group_size_limit", "everyday", "Groups with more members than this are left out", when=IMPORT),
    S("filters.include_channels", "everyday", "Import channels too", when=IMPORT),
    S("filters.include_bots", "everyday", "Import chats with bots too", when=IMPORT),
    S("filters.include_saved_messages", "everyday", "Import Saved Messages too", when=IMPORT),
    S("filters.history_from", "everyday", "Messages before this date are not read. Not set reads the whole history",
      when=IMPORT),
    S("filters.exclude", "everyday", "Chats that are never imported, by their ids: {chats: [1234, 5678]}", "Chats never imported"),
    S("analysis.tracked_only_llm", "everyday", "Summaries and ratings only for people you track, or for everyone, which takes "
      "much longer", when=JOB, again="With everyone, a chat gets its summaries after its next import."),
    S("analysis.llm_hours", "everyday", "The hours in which the language model works, such as 01:00-07:00. Not set is any time. "
      "Imports and mood scoring run at any time", when=NOW),
    S("analysis.session_gap_hours", "everyday", "A longer pause starts a new conversation", when=NOW,
      again="Every chat is grouped again, and conversations that change get a new summary.",
      later="Each chat is grouped again with its next import, and conversations that change get a new summary."),
    S("analysis.max_session_messages", "everyday", "A conversation longer than this is summarised from its first and last "
      "messages", when=JOB),
    S("analysis.summary_min_messages", "everyday", "A conversation shorter than this gets no summary, unless one of its messages "
      "asks a question or names a day or a time", when=JOB),
    S("analysis.label_window_days", "everyday", "How far back ratings of a person look, in days", when=RATINGS),
    S("analysis.label_min_words", "everyday", "Someone who wrote fewer words than this in that time gets no ratings",
      when=RATINGS),
    S("analysis.open_loops_window_days", "everyday", "How far back follow-ups look, in days", when="after new messages"),
    S("analysis.rollup_history_runs", "everyday", "How many past runs keep their figures for comparing. 0 keeps none", when=JOB),
    S("analysis.values_dictionary", "everyday", "The path of a values dictionary (.dic) that you downloaded. Not set, values "
      "aren't counted", "Values dictionary", again="The figures follow with the next import."),
    S("import.inbox_poll_seconds", "everyday", "How often the import folder is looked at, in seconds", "Import folder, looked at"),
    S("import.max_extract_bytes", "everyday", "The most chat data that is taken out of one export, in bytes",
      "Largest export"),
    # --- models
    S("COMPOSE_PROFILES", "models", "What else to run, with commas between: `ollama`, `obs`, and `names` for the "
      "[name model](../guides/name-model.md)"),
    S("GPU", "models", "`nvidia` to use an NVIDIA graphics card. If an older `.env` has no such line, `nvidia` is used"),
    S("LLM_API_BASE", "models", "Your own model server's address, ending in `/v1`", again=MEASURE_READER),
    S("LLM_READER", "models", "The reading model: it writes summaries and ratings, and answers questions. After a "
      "change, what the old one wrote stays until you [make it again](../install/switching-models.md). `none` leaves it out, and the "
      "search model can still run", again=MEASURE),
    S("LLM_READER_ALT", "models", "A second reading model, for [comparing two](../install/tuning-models.md#compare-two-models)"),
    S("LLM_EMBED", "models", "The search model: an embedding model with 1024 dimensions. The search index is made again when it changes"),
    S("LLM_READER_API_BASE", "models", "The reading model's own address, when it runs on "
      "[another server](../install/local-models.md#each-model-on-its-own-server)", again=MEASURE),
    S("LLM_READER_ALT_API_BASE", "models", "The second reading model's"),
    S("LLM_EMBED_API_BASE", "models", "The search model's"),
    S("LLM_OUTSIDE", "models", "The outside model, used only by jobs you route to it. Any model LiteLLM supports, as "
      "`provider/model`. Once set, no key from Settings is used"),
    S("LLM_REQUEST_TIMEOUT", "models", "Seconds the model gateway waits for one answer. The app has a limit of its own, "
      "`llm.timeout_seconds`"),
    S("WORKER_RUNTIME", "models", "`runc` runs the worker alone on the processor. Set "
      "`TEALEAVES__ANALYSIS__CLASSIFIER__BACKEND=lexicon` with it, or the mood model runs there too, which takes days for a long history"),
    S("OLLAMA_RUNTIME", "models", "`runc` runs the bundled Ollama alone on the processor, slowly"),
    S("OLLAMA_NUM_PARALLEL", "models", "Requests the bundled Ollama answers at once, to match `analysis.model_slots`"),
    S("OLLAMA_NO_CLOUD", "models", "The bundled Ollama's cloud models are off, and it fetches no list of suggested models from "
      "`ollama.com`. `0` allows both"),
    S("NAMES_JOB_MEMORY", "models", "The memory limit of the job that trains the [name model](../guides/name-model.md)"),
    S("llm.timeout_seconds", "models", "How long to wait for one answer, in seconds. The gateway's own limit, `LLM_REQUEST_TIMEOUT`, applies too: the lower of the two counts",
      when=JOB),
    S("analysis.models.local", "models", "The gateway's name for the reading model", "Name for the reading model", again="Each chat's summaries are written again after its next import. " + MEASURE),
    S("analysis.models.embed", "models", "The gateway's name for the search model", "Name for the search model",
      again="Every summary is indexed again."),
    S("analysis.models.outside", "models", "The gateway's name for the outside model", "Name for the outside model",
      again="If summaries are set to it, each chat's older ones are written again after its next import. " + SENDS),
    S("analysis.embeddings", "models", "Index summaries and messages by meaning, for Ask, search and topics. Without it, a long list of topics stays ungrouped", "Index by meaning"),
    S("analysis.model_slots", "models", "How many model jobs run at once, 1 to 4. The model server has to answer as many",
      "Model jobs at once"),
    S("analysis.context_tokens", "models", "The most tokens in one request, for a model server that doesn't say. Not set is "
      "16,384", "Longest request"),
    S("analysis.retrieval", "models", "Long jobs read the conversations closest to what they look for and a spread of others, "
      "instead of the newest", "Choose conversations by meaning"),
    S("analysis.retrieval_sessions", "models", "How many conversations such a job reads", "Conversations a long job reads"),
    S("analysis.ask_sessions", "models", "The most conversation summaries that one answer reads", "Summaries an answer reads"),
    S("analysis.topics_max", "models", "Someone with more topics than this gets them grouped by meaning, to at most this many",
      "Most topics for each person"),
    S("analysis.topics_group_distance", "models", "Topics closer than this always become one, from 0 for the same meaning to 1",
      "Topics that become one"),
    S("analysis.classifier.backend", "models", "How the mood of a message is scored: transformers for a model, lexicon for a word "
      "list. Without a graphics card (`GPU`), the word list", "Mood scoring", again=RESCORE),
    S("analysis.classifier.sentiment_model", "models", "The mood model", "Mood model", again=RESCORE),
    S("analysis.classifier.emotion_model", "models", "A model for emotions, if you want them scored", "Emotion model",
      again=RESCORE),
    S("analysis.classifier.formality_model", "models", "A model for how formal English messages are", "Formality model",
      again=RESCORE),
    S("analysis.classifier.device", "models", "Where the mood model runs: auto, cpu, cuda, or cuda:1 for the second graphics card", "Mood model's device"),
    S("analysis.classifier.batch_size", "models", "How many messages the mood model scores at once",
      "Messages scored at once"),
    S("analysis.classifier.half_precision", "models", "Score faster on a graphics card, once `python -m tealeaves "
      "sentiment-check` agrees", "Half precision", again=RESCORE),
    S("llm.base_url", "models", "The model gateway's address", "Model gateway", again=MEASURE),
    S("llm.model_server.kind", "models", "What answers for your own models: ollama, openai for any OpenAI-compatible server, or "
      "none. It is asked which model it has, never sent a message", "Kind of model server"),
    S("llm.model_server.url", "models", "That server's address. Not set, the address in `LLM_READER_API_BASE` or `LLM_API_BASE`",
      "Model server"),
    S("llm.model_server.ids", "models", "That server's own name for each of the gateway's, such as {local-reader: my-model}, "
      "where it can't be worked out", "Model server's names"),
    S("llm.temperature", "models", "How much answers may vary, from 0", "Temperature"),
    S("llm.rating_temperature", "models", "The same for ratings", "Temperature for ratings"),
    S("llm.json_schema", "models", "Send the form of the answer with each request, so that the server keeps to it",
      "Answer form sent"),
    S("llm.cache_prompt", "models", "Reuse the part that a job's requests share. For llama.cpp's server", "Prompt cache"),
    S("llm.thinking", "models", "off, for a model that thinks before it answers. Not set leaves it to the model", "Thinking"),
    # --- privacy and sharing
    S("analysis.outside.enabled", "privacy", "Whether any job may use the outside model. With No, every job runs on your own",
      when=JOB, again="If summaries are set to the outside model, each chat's older ones are written again after its next "
      "import. With Yes, t" + SENDS[1:], unless="a job is set to the outside model"),
    S("analysis.outside.privacy_level", "privacy", "What has to hold before text goes to the outside model. careful: every "
      "[privacy check](how-names-are-replaced.md#when-text-has-to-wait) passes. own_decision: the checks that are on have to work, "
      "but how many names they caught on your chats no longer decides. as_written: real names and messages go, and nothing is checked", "Privacy level of the outside model", when=NOW),
    S("mcp.privacy_level", "privacy", "The same for connected apps", "Privacy level of connected apps", when=NOW),
    S("analysis.outside.require_preview", "privacy", "Asking before a send: per_job_type approves a kind of request for 30 "
      "days, always asks about each one, never sends without asking, but for the first question on Ask", when=NOW),
    S("analysis.outside.monthly_token_budget", "privacy", "The most tokens sent to the outside model in a month. Requests over "
      "it wait. 0 is No limit. Your own model at an outside address isn't counted", when=NOW),
    S("analysis.routes.session_summary", "privacy", "Where summaries are written: local or outside", when=JOB,
      again="Each chat's older summaries are written again after its next import. With outside, that can send those "
      "conversations, and counts towards the monthly budget."),
    S("analysis.routes.person_labels", "privacy", "The same for how someone comes across", when=JOB),
    S("analysis.routes.open_loops", "privacy", "The same for follow-ups", when=JOB),
    S("analysis.routes.topics", "privacy", "The same for topics", when=JOB),
    S("analysis.routes.self_profile", "privacy", "The same for your own profile", when=JOB),
    S("analysis.routes.ask", "privacy", "Where the questions you ask are answered. Your own model does, whatever this "
      "says, unless `LLM_READER=none` says that you have none", when=JOB),
    S("analysis.own_model_reads", "privacy", "What your own model reads: names, or stand_ins such as Person_001. It "
      "reads stand-ins anyway while it runs outside your network, or while the app can't tell where it runs", when=JOB,
      again="Every summary is written again.", later="Each chat's summaries are written again after its next import."),
    S("anonymiser.presidio", "privacy", "A second look for names, places and numbers in anything sent out (Presidio)",
      when=NOW, again=MEASURE),
    S("anonymiser.llm_sweep", "privacy", "Your own model reads each request to the outside model again and replaces what was "
      "missed. While it is off, nothing is sent on the privacy level careful", when=NOW),
    S("anonymiser.llm_sweep_mcp", "privacy", "The same for answers to connected apps, which then take longer", when=NOW),
    S("anonymiser.without_own_model", "privacy", "With `LLM_READER=none`, the other checks are enough, as no model of yours can make the "
      "extra one. They have to catch as many names on your own chats as with it", when=NOW, again=MEASURE),
    S("anonymiser.dates", "privacy", "Dates in anything sent out: relative (3 days ago) or exact", when=NOW),
    S("analysis.routes.check_labels", "privacy", "The reviewing model labels 50 conversations: mcp, or none for off", when=IMPORT),
    S("analysis.routes.check_short", "privacy", "The same for short conversations", when=IMPORT),
    S("analysis.routes.check_pairs", "privacy", "The same for pairs from comparing two models", when=IMPORT),
    S("analysis.routes.check_traits", "privacy", "The same for trait ratings", when=IMPORT),
    S("analysis.routes.check_politeness", "privacy", "The same for politeness ratings", when=IMPORT),
    S("mcp.server_token", "privacy", "Whether the token in `MCP_TOKEN`, if there is one, works for apps", "Server token",
      when=NOW),
    S("mcp.enabled", "privacy", "Whether the server for connected apps runs", "Server for connected apps"),
    S("mcp.calls_keep_days", "privacy", "How many days the record of each app's calls is kept. 0 keeps it all",
      "Record of calls, days"),
    S("mcp.rate_limit_per_minute", "privacy", "The most calls a minute for each token", "Calls a minute"),
    S("anonymiser.regions", "privacy", "Countries whose own patterns run too, such as [sg]. "
      "[How names are replaced](how-names-are-replaced.md#patterns-for-a-country) lists them", "Country patterns", again=MEASURE),
    S("anonymiser.gate.min_recall", "privacy", "The share of names that the checks must have caught when they were last "
      "measured, before anything is sent", "Names to catch"),
    S("anonymiser.gate.min_mentions", "privacy", "The fewest names a measurement must have read", "Names to measure on"),
    S("anonymiser.gate.max_age_days", "privacy", "How many days a measurement counts", "Days a measurement counts"),
    S("anonymiser.name_model.enabled", "privacy", "Ask the [name model](../guides/name-model.md) too. While it doesn't "
      "answer, nothing is sent", "Name model", again=MEASURE),
    S("anonymiser.name_model.kind", "privacy", "trained for the one you train, gliner2 for a ready-made one, gliner for the one before it",
      "Name model: kind", again=MEASURE),
    S("anonymiser.name_model.path", "privacy", "Where training writes the model", "Name model: folder"),
    S("anonymiser.name_model.gliner_model", "privacy", "The model for the kind gliner", "Name model: for gliner", again=MEASURE),
    S("anonymiser.name_model.threshold", "privacy", "Lower finds more names, and replaces more ordinary words. Not set "
      "is 0.5, and for `gliner2` 0.35, or 0.2 in text with Chinese, Japanese, Korean or Thai",
      "Name model: threshold", again=MEASURE),
    S("anonymiser.name_model.device", "privacy", "Where it runs: cpu, cuda or auto", "Name model: device"),
    S("anonymiser.name_model.url", "privacy", "Its address", "Name model: address"),
    S("anonymiser.name_model.timeout_seconds", "privacy", "How long to wait for it, in seconds", "Name model: timeout"),
    # --- deployment
    S("TEALEAVES_TAG", "deployment", "The release to run"),
    S("COMPOSE_PROJECT_NAME", "deployment", "The name the containers and volumes start with. Set another for a second install on "
      "the same machine"),
    S("TZ", "deployment", "The time zone `BACKUP_AT` is in"),
    S("BACKUP_AT", "deployment", "When the nightly backup runs"),
    S("BACKUP_DIR", "deployment", "Where the backups go, best on another disk"),
    S("BACKUP_KEEP_DAILY", "deployment", "Nightly copies to keep, at least 1"),
    S("BACKUP_KEEP_WEEKLY", "deployment", "Weekly copies to keep, 0 for none"),
    S("API_BIND", "deployment", "The address the web app listens on"),
    S("API_PUBLISH_PORT", "deployment", "The web app's port"),
    S("API_TRUSTED_PROXIES", "deployment", "The addresses your [reverse proxy](../guides/reverse-proxy.md) connects from. "
      "Requests from anywhere else are then refused"),
    S("API_AUTH_HEADER", "deployment", "A header your proxy sets once someone has signed in there. Requests without it are "
      "refused"),
    S("MCP_BIND", "deployment", "The address the server for connected apps listens on"),
    S("MCP_PUBLISH_PORT", "deployment", "That server's port, also in the address on the Apps page"),
    S("MCP_ALLOWED_HOSTS", "deployment", "The host names apps may reach it by. By default, only this machine at "
      "`MCP_PUBLISH_PORT`"),
    S("MCP_TRUSTED_PROXIES", "deployment", "The addresses the proxy in front of it connects from"),
    S("POSTGRES_BIND", "deployment", "The address Postgres listens on, for a Grafana outside this stack"),
    S("POSTGRES_PUBLISH_PORT", "deployment", "Postgres' port"),
    S("mcp.public_url", "deployment", "The address that connected apps use, as the Apps page shows it", "Address for apps"),
    S("mcp.internal_url", "deployment", "Where the web app reaches that server inside the stack, to say whether it answers. "
      "Empty, it goes by the server's own sign of life", "Address for apps, inside the stack"),
    S("auth.session_days", "deployment", "How many days a sign-in lasts without use", "Sign-in without use, days"),
    S("auth.session_max_days", "deployment", "How many days a sign-in lasts at most", "Longest sign-in, days"),
    S("storage.photos", "deployment", "Where profile pictures are kept: database or s3", "Profile pictures kept in",
      again="The pictures in the other place are deleted, and the next pull fetches them again."),
    S("storage.s3.endpoint", "deployment", "The S3 server's address", "S3 address"),
    S("storage.s3.bucket", "deployment", "An existing bucket", "S3 bucket"),
    S("storage.s3.prefix", "deployment", "What each object's name starts with", "S3 prefix"),
    S("storage.s3.region", "deployment", "The region the server expects", "S3 region"),
    S("metrics.victoriametrics_url", "deployment", "The VictoriaMetrics that figures are sent to, for the "
      "[dashboards](../guides/dashboards.md). Empty, none are sent. Without this line, an install from before 0.13.0 that sent "
      "them to the bundled one goes on doing so", "Dashboards' database"),
    S("metrics.push_after_import", "deployment", "Send figures there after each import", "Send figures to the dashboards"),
    S("metrics.min_messages_for_series", "deployment", "Chats with fewer messages than this get no figures of their own on the "
      "dashboards", when=JOB),
    S("import.inbox_dir", "deployment", "The folder inside the container that exports are read from", "Import folder"),
    S("exports.runs_dir", "deployment", "The folder inside the container that exported runs are written to",
      "Folder for exported runs"),
]
BY_KEY = {s.key: s for s in SETTINGS}

# Where the app changes a setting that has no control on the Settings page: the page, and what its link says.
ELSEWHERE = {"analysis.outside.privacy_level": ("Settings, Sharing", "/settings/privacy-level/outside", "See or change it"),
             "mcp.privacy_level": ("Settings, Sharing", "/settings/privacy-level/apps", "See or change it"),
             "mcp.server_token": ("Apps", "/apps", "Turn it on or off"),
             "import.platforms.telegram.api_pull": ("Import", "/import#telegram", "Turn it on or off"),
             "import.platforms.telegram.selection": ("Chats", "/chats", "Choose what happens")}


def in_env_only(key: str) -> bool:
    """Whether the line is read by docker-compose.yml alone, so the app doesn't know its value."""
    return key.isupper()


def default(key: str, here: bool = False) -> Any:
    """A config key's default. here: on this machine, where the word list scores mood without a graphics card."""
    if key == "analysis.outside.enabled" or key.removeprefix("analysis.routes.") in cfg.CHECK_JOB_TYPES:
        return False if key == "analysis.outside.enabled" else "none"  # unset is off
    return cfg.get_path(cfg.defaults_here() if here else cfg.DEFAULTS, key)


def after(key: str, figures: bool = False, in_file: bool = False) -> str:
    """What follows a change, in whole sentences. figures: whether saving it works them out again. in_file: the change is
    made in .env, where nothing starts until the next import."""
    s = BY_KEY[key]
    parts = [f"A change is used {s.when}." if s.when != NOW else "", in_file and s.later or s.again,
             ("The figures follow with the next import." if in_file else "The figures are worked out again.") if figures else ""]
    return " ".join(p for p in parts if p)


def as_written(value: Any) -> str:
    """A value as .env takes it."""
    if value is None:
        return "not set"
    if value == "":
        return "empty"
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)


def source(c: cfg.Config, ui: set[str], yaml: set[str], key: str) -> str:
    """Where the value in use comes from: the environment, then this app, then config.yaml, then the default."""
    def sets(k: str) -> bool:
        return k == key or k.startswith(key + ".")  # a map can be set one part at a time

    if any(map(sets, c.env)):
        return "environment"
    if key in ui:
        return "app"
    return "config.yaml" if any(map(sets, yaml)) else "default"


# ------------------------------------------------------------------------------------------------ the docs' page

INTRO = """# Every setting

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
"""


def _cell(s: Setting, page: str, figures: bool) -> str:
    value = STACK[s.key] if in_env_only(s.key) else as_written(default(s.key))
    value = value if value in ("not set", "empty", "as GPU", "this file's release") else f"`{value}`"
    value += f", unless {s.unless}" if s.unless else ""
    text = f"{s.what}. {after(s.key, figures) if s.when else s.again}".strip()
    return f"| `{s.key}` | {value} | {text} | {page} |"


# docker-compose.yml's defaults; the test compares them with the file.
STACK = {
    "TEALEAVES_TAG": "this file's release", "COMPOSE_PROJECT_NAME": "tealeaves", "TZ": "UTC", "BACKUP_AT": "02:30",
    "BACKUP_DIR": "./backups", "BACKUP_KEEP_DAILY": "7", "BACKUP_KEEP_WEEKLY": "4", "API_BIND": "127.0.0.1",
    "API_PUBLISH_PORT": "8080", "API_TRUSTED_PROXIES": "empty", "API_AUTH_HEADER": "empty", "MCP_BIND": "127.0.0.1",
    "MCP_PUBLISH_PORT": "8081", "MCP_ALLOWED_HOSTS": "localhost:8081,127.0.0.1:8081", "MCP_TRUSTED_PROXIES": "empty",
    "POSTGRES_BIND": "127.0.0.1", "POSTGRES_PUBLISH_PORT": "5433", "GPU": "empty", "COMPOSE_PROFILES": "empty",
    "WORKER_RUNTIME": "as GPU", "OLLAMA_RUNTIME": "as GPU", "OLLAMA_NUM_PARALLEL": "1", "OLLAMA_NO_CLOUD": "1",
    "NAMES_JOB_MEMORY": "10g",
    "LLM_API_BASE": "http://ollama:11434", "LLM_READER_API_BASE": "LLM_API_BASE", "LLM_READER_ALT_API_BASE": "LLM_API_BASE",
    "LLM_EMBED_API_BASE": "LLM_API_BASE", "LLM_READER": "ollama_chat/qwen2.5:14b", "LLM_READER_ALT": "ollama_chat/qwen3:14b",
    "LLM_EMBED": "ollama/bge-m3", "LLM_OUTSIDE": "anthropic/claude-sonnet-5-5", "LLM_REQUEST_TIMEOUT": "600",
}


def reference() -> str:
    """docs/reference/settings.md."""
    from .api.settings_page import SECTIONS, works_out_figures
    pages = {f.key: f"Settings, {s.title}" for s in SECTIONS for r in s.rows for f in r.fields}
    pages |= {key: page for key, (page, _url, _words) in ELSEWHERE.items()}
    figures = {f.key for s in SECTIONS for r in s.rows for f in r.fields if works_out_figures(s.id, f.key)}
    out = [INTRO]
    for group, (title, about) in GROUPS.items():
        out += [f"## {title}\n", f"{about}\n", "| Setting | Default | What it does | On the page |", "| --- | --- | --- | --- |"]
        out += [_cell(s, pages.get(s.key, ""), s.key in figures) for s in SETTINGS if s.group == group]
        out.append("")
    return "\n".join(out)
