# Privacy and anonymisation

tealeaves holds years of private conversations, most of them half written by other people. The rule is simple: **message text stays on your server**. Everything below is how that rule is kept, and where it still depends on you.

## What can leave the server

| Path | What leaves | Default |
|---|---|---|
| Grafana | Numbers and findings shown on your LAN; people appear by name. The `grafana_ro` database role cannot read message text, pseudonyms, embeddings or payloads waiting for approval | On (LAN only) |
| MCP server (Claude) | Metrics, labels, open loops and summaries, with every name and identifier replaced by a token; each call is written to the outbound log | On, bound to 127.0.0.1 until you change `MCP_BIND` |
| Claude as an analysis route | Pseudonymised payloads for a job type you routed to Claude, held for your approval the first time | Off for every job |
| Anything else | Nothing. No telemetry, no live bridges, no logins to WhatsApp or Instagram | |

## How pseudonymising works

Every payload bound for Claude passes `privacy/anonymiser.py` in three passes:

1. **Known names**: each person's display name and its parts, Telegram usernames and the nicknames you add on the People page.
2. **Patterns and NER**: Singapore phone numbers, NRIC and FIN, postal codes, block and unit numbers, street addresses, emails, URLs, booking-style codes and dates; then Presidio with spaCy for names, places and organisations.
3. **Local LLM sweep**: the local model lists anything still identifying, and its finds are saved so pass 1 catches them next time.

People become stable tokens (`Person_017`), you are always `Self`, organisations become `Org_004`, places outside a short list of Singapore towns and countries become `Place_003`, and numbers become typed placeholders such as `[PHONE]`. Real values are stored encrypted with a key in `secrets/pseudonym.key`, never in Postgres in the clear. Answers that come back are swapped to names only when shown to you locally.

**Known limits.** The anonymiser caught 100% of 26 identifying strings in a 20-line synthetic test set, after nicknames were added (88% before). Real recall is unknown until you write test lines from your own chats (`anonymiser-eval`). Pseudonymising removes identifiers, not context: a detailed enough story can still point to a person. That is why slices of raw text (`get_slice`) stay off and need your approval per request when they are built.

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

The People page's Forget action blanks that person's message text, deletes their scores, findings, rollups, pseudonyms and metric series, and excludes them from future imports. It can't be undone.

## Deleting a chat

The Chats page's Delete action removes a chat's messages and everything made from them: scores, conversations, summaries, embeddings and the chat's rollups. Metrics are recalculated without it. People who appear in no other chat are deleted with it, including their notes and nicknames. That is how a contact stored twice (once from an uploaded export, which knows senders only by name, and once from the Telegram pull) loses the duplicate. The confirmation page lists who goes before you type *delete*. It can't be undone.

By default a stub of the chat stays, marked excluded, so later pulls and uploads skip it; "Include again" on the Chats page lets it back in. Untick "Keep it out of future imports" to remove the chat completely, so that the next import that includes it brings it back. Once every chat from an upload is deleted, uploading the same file again imports it instead of reporting a duplicate.

## Other people's messages

- The archive is for your own reflection. Findings about a contact are not shared, not used to confront anyone, and not used to make decisions about a person.
- Singapore's PDPA does not impose its obligations on an individual acting in a personal or domestic capacity (section 4(1)(a)). Publishing results about identifiable people, or using them for anything else, steps outside that.
- Ratings never cover health, sexuality, religion or politics, and nothing diagnostic. MBTI, dark-triad and attachment labels are left out on purpose.
