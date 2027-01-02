# Versions, and what 1.x keeps stable

From 1.0.0, tealeaves promises to keep its config keys, its database migrations and its MCP tools. Within 1.x, an
upgrade never needs you to edit `config.yaml`, never loses data without a release note, and never breaks an app
connected to the MCP server. This page lists what is covered and how anything in it is retired. Tests in
`app/tests/test_stability.py` fail when the code and this page disagree, so a change to the list is always a
deliberate one.

## What each kind of release may change

Versions are numbered major.minor.patch, as in 1.4.2. From 1.0.0:

| | Patch: 1.4.1 to 1.4.2 | Minor: 1.4 to 1.5 | Major: 1.x to 2.0 |
| --- | --- | --- | --- |
| **What it brings** | Fixes, security updates and docs | New features as well | Removals and other changes that ask something of you |
| **Settings and MCP tools** | None added, removed or renamed | May be added, or retired with the old name still working. A default may change, and the notes say so | A name retired in an earlier release may stop working |
| **Database** | No migration | May have migrations, which run by themselves. One that deletes data is named in the notes | The same, and may need a step of its own, such as a new major version of Postgres |
| **What it needs to run** | The same | May need a newer Docker, Compose or graphics driver, and the notes say so | May need something new |
| **What you do to update** | [The usual steps](../install/updating.md), backup included | The same | The same, and any step the notes name |

For a minor or patch release, no setting has to be added or changed in `config.yaml` or `.env`, apart from the version
itself if you set it there. A new version may come with a newer `docker-compose.yml`. [Updating](../install/updating.md) has
the steps: read the notes, take a backup, get the new file, then start it.

**Before 1.0.0** there is no such promise. Until then there are minor releases only, and one such as 0.13.0 may change
anything, except as [the deprecation rule](#the-deprecation-rule) says. Its notes say what to do. The last patch releases were
0.10.1 and 0.10.2, and they didn't follow this table: both brought features and migrations, and 0.10.2 renamed settings.

Pages, their addresses and wording, the database's tables, the Python code and what a model writes are not covered. They can
change in any minor release.

Fixes are made for [the newest release only, as the policy on GitHub says](https://github.com/kissahq/tealeaves/blob/main/SECURITY.md).

## The deprecation rule

- **Nothing covered here is removed or renamed without being retired first.** A retired config key or MCP tool keeps
    working, read as its new name, with a warning in the log.
- **From 1.0.0, a retired name works until the next major release.** One retired in any 1.x release works in every
    later 1.x release and may be removed in 2.0.0 at the earliest. The release notes say when a name is retired and when
    it is removed.
- **Before 1.0.0, a retired name may be removed one minor release later.** One that still works in 1.0.0 is covered
    from then on, so it works until 2.0.0 too.
- **Additions are free.** A new config key, MCP tool, optional tool parameter or answer field may come in any minor
    release.
- **A default may change** in a minor release when the old value was a mistake. The release notes say so, and the old
    value can still be set.
- Before 0.12.0, names changed without these rules. Those still read are listed under [Retired config keys](#retired-config-keys).

## Config keys

Every key below is read from `config.yaml` ([what each one does](settings.md)), and those
on the Settings page can also be set there. On start, the log warns about a retired key (read as its new name) and
about a key tealeaves doesn't read, such as a misspelling, a name written with dots, or a name that is there twice.

Every key can also be set in the server's environment, under a name that follows the key: `TEALEAVES__`, then the
key in capitals with each dot written as a double underscore, so `storage.photos` is `TEALEAVES__STORAGE__PHOTOS`
and `analysis.session_gap_hours` is `TEALEAVES__ANALYSIS__SESSION_GAP_HOURS` ([settings](../install/settings.md#settings)). These names are kept
with the keys: when a key is retired, its old name keeps working in the environment too, for as long as in
`config.yaml`. The environment wins over the Settings page and `config.yaml`; the log and Status say when it uses a
retired name, a name tealeaves doesn't read, or a value a key can't take.

Some keys take a map or list of your own: `llm.model_server.ids` (any alias), `filters.exclude` and the lists
`me.names` and `anonymiser.regions`. What goes inside them isn't checked against this list.
In `filters.exclude`, tealeaves reads `chats` only, and anything else there stops imports until it is corrected.

- analysis: `analysis.ask_sessions`, `analysis.classifier.backend`, `analysis.classifier.batch_size`, `analysis.classifier.device`, `analysis.classifier.emotion_model`, `analysis.classifier.formality_model`, `analysis.classifier.half_precision`, `analysis.classifier.sentiment_model`, `analysis.context_tokens`, `analysis.embeddings`, `analysis.label_min_words`, `analysis.label_window_days`, `analysis.llm_hours`, `analysis.max_session_messages`, `analysis.model_slots`, `analysis.models.embed`, `analysis.models.local`, `analysis.models.outside`, `analysis.open_loops_window_days`, `analysis.outside.enabled`, `analysis.outside.monthly_token_budget`, `analysis.outside.privacy_level`, `analysis.outside.require_preview`, `analysis.own_model_reads`, `analysis.retrieval`, `analysis.retrieval_sessions`, `analysis.rollup_history_runs`, `analysis.routes.ask`, `analysis.routes.check_labels`, `analysis.routes.check_pairs`, `analysis.routes.check_politeness`, `analysis.routes.check_short`, `analysis.routes.check_traits`, `analysis.routes.open_loops`, `analysis.routes.person_labels`, `analysis.routes.self_profile`, `analysis.routes.session_summary`, `analysis.routes.topics`, `analysis.session_gap_hours`, `analysis.summary_min_messages`, `analysis.topics_group_distance`, `analysis.topics_max`, `analysis.tracked_only_llm`, `analysis.values_dictionary`
- anonymiser: `anonymiser.dates`, `anonymiser.gate.max_age_days`, `anonymiser.gate.min_mentions`, `anonymiser.gate.min_recall`, `anonymiser.llm_sweep`, `anonymiser.llm_sweep_mcp`, `anonymiser.name_model.device`, `anonymiser.name_model.enabled`, `anonymiser.name_model.gliner_model`, `anonymiser.name_model.kind`, `anonymiser.name_model.path`, `anonymiser.name_model.threshold`, `anonymiser.name_model.timeout_seconds`, `anonymiser.name_model.url`, `anonymiser.presidio`, `anonymiser.regions`, `anonymiser.without_own_model`
- auth: `auth.session_days`, `auth.session_max_days`
- exports: `exports.runs_dir`
- filters: `filters.exclude`, `filters.group_size_limit`, `filters.history_from`, `filters.include_bots`, `filters.include_channels`, `filters.include_saved_messages`
- import: `import.edit_recheck_days`, `import.inbox_dir`, `import.inbox_poll_seconds`, `import.max_extract_bytes`, `import.platforms.telegram.api_pull`, `import.platforms.telegram.profile_pictures`, `import.platforms.telegram.selection`, `import.schedule`
- llm: `llm.base_url`, `llm.cache_prompt`, `llm.json_schema`, `llm.model_server.ids`, `llm.model_server.kind`, `llm.model_server.url`, `llm.rating_temperature`, `llm.temperature`, `llm.thinking`, `llm.timeout_seconds`
- mcp: `mcp.calls_keep_days`, `mcp.enabled`, `mcp.internal_url`, `mcp.privacy_level`, `mcp.public_url`, `mcp.rate_limit_per_minute`, `mcp.server_token`
- me: `me.display_name`, `me.names`, `me.telegram_user_id`
- metrics: `metrics.min_messages_for_series`, `metrics.push_after_import`, `metrics.victoriametrics_url`
- storage: `storage.photos`, `storage.s3.bucket`, `storage.s3.endpoint`, `storage.s3.prefix`, `storage.s3.region`
- timezone: `timezone`

### Retired config keys

The route value `claude` (now `outside`) was retired with `analysis.claude`.

| Retired key | Read as | Retired in |
| --- | --- | --- |
| `analysis.claude` | `analysis.outside` | 0.10.2 |
| `analysis.models.claude` | `analysis.models.outside` | 0.10.2 |
| `llm.ollama_url` | `llm.model_server.url` | 0.12.0 |

## Database migrations

- Migrations are forward-only. They are applied in name order, each once, and recorded in `schema_migrations`.
    A database from any earlier release holds a leading part of them, so an upgrade applies the rest in order. Data from
    0.6.0 or older is still on Postgres 16 and goes through 0.11.0 first ([Postgres](../install/postgres.md)).
- **A released migration never changes.** `app/tests/stability/migrations.txt` holds each file's SHA-256. A new
    migration is added to it, and its name must sort after every released one.
- **A migration that deletes data** (`DROP TABLE`, `DROP COLUMN`, `DELETE FROM`, `TRUNCATE`) is listed below with
    what it removes, and the release that ships it says so in its notes.

| Migration | What it removes |
| --- | --- |
| `011_settings_tidy.sql` | Settings rows for keys that were no longer read |
| `020_message_rescore.sql` | The `messages.needs_rescore` flag, moved to a table of its own |
| `037_drop_human_input.sql` | The mood check-in and own-rating tables, self-labelled Checks batches and the labeller columns, all unused since human input was removed |
| `044_outbound_pending_sources.sql` | Approval previews of the reviewing model's check tasks whose check item is already gone (deleted, by Forget perhaps), which nothing can serve and which may show a forgotten person; and outside model requests about someone already forgotten or a chat already deleted |
| `048_readings_of_deleted_chats.sql` | Labels and topics of someone with no one-to-one chat left. For someone with another one left: those made before you deleted a chat with them that cite a conversation that no longer exists. Your own profile, old copies included, if it was made before you deleted a one-to-one chat or forgot someone and cites such a conversation. They can hold quotes from what was deleted. A conversation also goes missing when a chat is grouped again, so this can delete a reading made only from a chat you still have. What still has something to read is made again, also where a reading stayed but cites a conversation that no longer exists: after a chat deleted without keeping it out, or a deleted HTML copy |
| `061_forgotten_ids.sql` | Of people forgotten before 0.13.0: the chat's row in Telegram's chat list, a second empty stub of the same chat, and the names left in a chat you kept out and in an import's report, and in its file name where a title still gave the name. Names in older errors stay. Their ids become hashes. No messages |
| `065_search_index.sql` | Nothing when it runs. What it adds takes the words of a message out of the new index of words when the message is deleted, edited or kept out |
| `076_search_by_meaning.sql` | The index of your messages by meaning, which no release had. The worker makes it again from the messages |
| `078_messages_for_apps.sql` | Nothing when it runs. What it adds holds the messages that connected apps may search, once you let one. They go with the message they were made from |

`067_call_records.sql` deletes no row. It takes the words that connected apps sent out of the records of their calls and keeps how long
they were, and it takes the quotes out of why an answer to a check was refused. Neither can be undone. It also adds the table that an
app's search uses, which is filled in the background.
`071_forgotten_ids_key.sql` removes nothing. At the first start after it, the app replaces the hashes of the people you forgot with ones
under a key ([why](forgetting.md#what-the-key-is-for)).

## MCP tools

Connected apps can rely on these tool names and parameters. Within 1.x, a tool's required parameters don't change,
optional ones may be added, and the fields of its answer may be added to but are not removed or renamed. A field keeps
its type too. `app/tests/stability/mcp_answers.json` holds what each tool answers on made-up data, field by field, and
a test compares the tools with it.

| Tool | Parameters (? = optional) |
| --- | --- |
| `list_people` | `tracked_only`?, `limit`?, `cursor`? |
| `person_profile` | `person`, `window_days`? |
| `self_profile` | `window_days`?, `compare_with`? |
| `get_metrics` | `metrics`, `person`?, `window_days`?, `period`? |
| `open_loops` | `person`?, `owner`?, `status`?, `cursor`? |
| `import_status` | none |
| `summaries` | `person`?, `window_days`?, `cursor`? |
| `topics` | `person`?, `cursor`? |
| `life_events` | `person`?, `cursor`? |
| `search` | `query`, `person`?, `cursor`? |
| `search_messages` | `query`, `person`?, `cursor`? |
| `check_list` | `kind`? |
| `check_next` | `kind`?, `batch`?, `limit`? |
| `check_submit` | `task`, `answer`, `model`? |

Since 0.14.0, the `query` that `search` answers with is a fixed text. `closeness` is that of the summary as the app reads it. While conversations are still being prepared, `search` refuses or says so in `notes`.

`search_messages` is listed only for a token that you let [search your messages](../guides/outside-models-and-mcp.md#let-an-app-search-your-messages). It goes by words, not by meaning.

### Removed MCP tools

No tool is retired at the moment. The names below are gone, so 1.x never has them. A call to one is refused, with an
error that says which tool to use instead. A token that was given one keeps its access under the new name.

| Removed tool | Use instead | Retired in | Removed in |
| --- | --- | --- | --- |
| `work_list` | `check_list` | 0.12.0 | 0.13.0 |
| `work_next` | `check_next` | 0.12.0 | 0.13.0 |
| `work_submit` | `check_submit` | 0.12.0 | 0.13.0 |
