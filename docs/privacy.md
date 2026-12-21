# Privacy and anonymisation

tealeaves holds years of private conversations, most of them half written by other people. The rule is simple: **message text stays on your server**. Everything below is how that rule is kept, and where it still depends on you.

## What can leave the server

| Path | What leaves | Default |
|---|---|---|
| Grafana | Numbers and findings shown on your LAN; people appear by name. The `grafana_ro` database role cannot read message text, pseudonyms, embeddings, payloads waiting for approval, mood check-ins, hand labels or your ratings of people | On (LAN only) |
| MCP server (Claude) | Metrics, labels, open loops and summaries, with every name and identifier replaced by a token; each call is written to the outbound log | On, bound to 127.0.0.1 until you change `MCP_BIND` |
| Claude as an analysis route | Pseudonymised payloads for a job type you routed to Claude, held for your approval the first time. There is no Anthropic API key, so this stays off: Claude reaches tealeaves only through the MCP server | Off for every job |
| Claude's labels for the Checks batches (archived issue 176), through the MCP server | The conversations of Claude's Checks batches (with the two summaries for a model comparison pair), one task at a time, for Claude to label the way you would on the Checks page. Only to a token you gave the "Label checks" tools, which no other preset includes; the server token never gets them. Each task is built from the conversation only, never from the item's subject line or the person's name, goes through the anonymiser with the local model's sweep, and is refused if any display name of the people in it is left. The first task of each kind waits for your approval on the Privacy page; every answer is logged. Claude's answers are stored as Claude's (`labelled_by`, with the model it reported, the prompt version and the token) | On while the MCP server is on, unless `analysis.routes.check_labels`, `check_short` or `check_pairs` is `none` |
| Anything else | Nothing. No telemetry, no live bridges, no logins to WhatsApp or Instagram | |

## How pseudonymising works

Every payload bound for Claude passes `privacy/anonymiser.py` in three passes:

1. **Known names**: each person's display name and its parts, Telegram usernames and the nicknames you add on the People page.
2. **Patterns and NER**: Singapore phone numbers, NRIC and FIN, postal codes, block and unit numbers, street addresses, emails, URLs, booking-style codes and dates; then Presidio with spaCy for names, places and organisations.
3. **Local LLM sweep**: the local model lists anything still identifying, and its finds are saved so pass 1 catches them next time.

Presidio and sweep finds that are among the most common English words (about 3,900, from SCOWL, without the words that are common names), a single letter, a town or country on that list, or the app's own wording (Claude, tealeaves, page names) are never saved or matched, and no such find is replaced inside a town or country name, so a town name stays whole. A find that reaches beyond one, such as a street address in that town, still counts. Contacts' names, usernames and nicknames are matched everywhere, inside a town name too and when they look like app words. The check tools' own instructions and answer schema go out exactly as written, with Self for you; only the conversation and the summaries in a task get stand-ins, and the whole task is then checked for any name left.

People become stable tokens (`Person_017`), you are always `Self`, organisations become `Org_004`, places outside a short list of Singapore towns and countries become `Place_003`, and numbers become typed placeholders such as `[PHONE]`. Real values are stored encrypted with a key in `secrets/pseudonym.key`, never in Postgres in the clear. Answers that come back are swapped to names only when shown to you locally.

**Known limits.** The anonymiser caught 100% of 26 identifying strings in a 20-line synthetic test set, after nicknames were added (88% before). Real recall is unknown until you write test lines from your own chats (`anonymiser-eval`). Someone who isn't one of your contacts and is called by an app word (Claude, Telegram), a listed town or a common English word is not caught by Presidio or the sweep. Pseudonymising removes identifiers, not context: a detailed enough story can still point to a person. That is why slices of raw text (`get_slice`) stay off and need your approval per request when they are built.

## At rest

| Protection | Status |
|---|---|
| Postgres and the import inbox on an encrypted disk | Yours to set up on the server |
| Pseudonym real values encrypted with their own key | Built |
| Secrets as files with tight permissions, mounted read-only | Built (`tools/make_secrets.sh`) |
| Web UI only reachable through the sign-in proxy (`API_TRUSTED_PROXIES`, `API_AUTH_HEADER`) | Built; off until you set them |
| Telegram login session encrypted | Built (only if you turn on the API pull) |
| Nightly `pg_dump` backups encrypted with age | Planned in the design, not built yet |

Back up `secrets/pseudonym.key` and `secrets/session.key` separately. Without them the pseudonym table and the Telegram login can't be read.

## Forgetting someone

The People page's Forget action deletes everything about a person and keeps them out of later imports. It can't be undone.

- Your direct chats with them are deleted as the Chats page's Delete does: both sides of the conversation, its conversations, summaries, embeddings and rollups. Each leaves a nameless stub so imports skip it.
- Their messages in group chats are deleted, with their scores and embeddings. The summaries of the group conversations they took part in go too, and those conversations are rebuilt from what is left.
- Their findings, rollups, pseudonyms, annotations, chat memberships and metric series are deleted.

What remains is a tombstone ("Forgotten person", hidden from the People page) and their platform ids, stored only as SHA-256 hashes. An import that meets one of those ids recognises it without knowing who it was: it stores none of their messages and never brings back a direct chat with them. The Telegram pull doesn't even fetch those chats.

## Deleting a chat

The Chats page's Delete action removes a chat's messages and everything made from them: scores, conversations, summaries, embeddings and the chat's rollups. Metrics are recalculated without it. People who appear in no other chat are deleted with it, including their notes and nicknames. That is how a contact stored twice (once from an uploaded export, which knows senders only by name, and once from the Telegram pull) loses the duplicate. The confirmation page lists who goes before you type *delete*. It can't be undone.

By default a stub of the chat stays so that later pulls and uploads skip it. The stub holds only the chat's platform id and kind: no title, members or messages. The Telegram page lists it without its title too. "Include again" under Deleted chats lets it back in. Untick "Keep it out of future imports" (or Remove a stub) to drop the chat completely, so that the next import that includes it brings it back. Once every chat from an upload is deleted, uploading the same file again imports it instead of reporting a duplicate.

## Other people's messages

- The archive is for your own reflection. Findings about a contact are not shared, not used to confront anyone, and not used to make decisions about a person.
- Singapore's PDPA does not impose its obligations on an individual acting in a personal or domestic capacity (section 4(1)(a)). Publishing results about identifiable people, or using them for anything else, steps outside that.
- Ratings never cover health, sexuality, religion or politics, and nothing diagnostic. MBTI, dark-triad and attachment labels are left out on purpose.
