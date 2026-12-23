# Privacy and anonymisation

tealeaves holds years of private conversations, most of them half written by other people. The rule is simple: **message text stays on your server**. Everything below is how that rule is kept, and where it still depends on you.

## What can leave the server

| Path | What leaves | Default |
|---|---|---|
| Grafana | Numbers and findings shown on your LAN; people appear by name. The `grafana_ro` database role cannot read message text, pseudonyms, embeddings, payloads waiting for approval, mood check-ins, hand labels, your ratings of people or the questions you ask about your chats | On (LAN only) |
| MCP server (Claude) | Metrics, labels, open loops and summaries, with every name and identifier replaced by a token; each call is written to the outbound log | On, bound to 127.0.0.1 until you change `MCP_BIND` |
| Claude as an analysis route | Pseudonymised payloads for a job type you routed to Claude, held for your approval the first time. There is no Anthropic API key, so this stays off: Claude reaches tealeaves only through the MCP server | Off for every job |
| Claude's ratings and picks, through the MCP server's work tools (#41) | The items of Claude's work queue, one task at a time: the conversations of the checks titled Claude's labels (with the two summaries for a model comparison pair), for Claude to label the way you would on the Checks page. `work_list` lists the open batches as counts, `work_next` serves tasks and `work_submit` takes an answer. Only to a token you gave "Ratings and picks", which no other preset includes; the server token never gets them. Each task is built from a fixed list (the instructions, the answer's schema, the conversation and any summaries), never from the item's subject line or the person's name; the instructions name you as Self. It goes through the anonymiser with the local model's sweep and the capitalised-word pass, is refused if any name the app knows is left in it, and goes out only while the privacy checks pass (#3). Excluded and forgotten people are never served. The first task of each kind waits for your approval on the Privacy page, and every response is written to the outbound log. An answer is saved only for an open task, only if it matches the schema, and only on that item, as Claude's (`labelled_by`, with the model it reported, the prompt version, its batch and the token); a refused answer is recorded in the token's calls with the reason. tealeaves never starts Claude: you paste the prompt from the Checks page into a Claude session | Off until you switch a kind on under Settings, Privacy and sharing, Ratings and picks by Claude (`analysis.routes.check_labels`, `check_short`, `check_pairs`), and only while the MCP server is on |
| Anything else | Nothing. No telemetry, no live bridges, no logins to WhatsApp or Instagram | |

## How pseudonymising works

Every payload bound for Claude passes `privacy/anonymiser.py` in three passes:

1. **Known names**: each person's display name and its parts, Telegram usernames, the nicknames you add on the People page, and your own names from Settings, You, which become Self.
2. **Patterns and NER**: Singapore towns, each one always the same place stand-in however it is written; Singapore phone numbers, NRIC and FIN, postal codes, block and unit numbers, street addresses, emails, URLs, booking-style codes and dates; then Presidio with spaCy for names, places and organisations; then, once you turn it on (`anonymiser.name_model.enabled`), the name-detection model, which finds names written in lower case too (below).
3. **Local LLM sweep**: the local model lists anything still identifying, and its finds are saved so pass 1 catches them next time. Saved finds from Presidio, the name model and the sweep are counted by source on the Privacy page, under Names found by the checks. If a batch of them starts replacing ordinary words, retire the finds from one check saved on or after a day there: they are no longer replaced in every text, a check that finds one again still replaces it, and nothing is deleted, so you can restore them. A long text is read in overlapping pieces of 6,000 characters, so nothing past the first piece goes unread.
4. **Capitalised words**, for the conversations and summaries in Claude's label tasks only: any capitalised word, accented ones included, that isn't an ordinary English word (about 10,600, from SCOWL, without the words that are common names), a country on that list, the app's own wording, a day, a month, a family word such as Mum, a title, a chat word or a stand-in becomes `[NAME]`, in case it is the name of someone who isn't a contact. Words that are also common names (Grace, Will, Tan, Jun) are replaced even so. The task's notes say how many words were replaced, and `[NAME]` is never saved.

Presidio and sweep finds that are among the most common English words (about 3,900, from SCOWL, without the words that are common names), a single letter, a town or country on that list, or the app's own wording (Claude, tealeaves, page names) are never saved or matched, and no such find is replaced inside a town or country name, so a town becomes one place stand-in and a country stays whole. A find that reaches beyond one, such as a street address in that town or a park named after it, still counts. No find is saved or matched across a transcript's line headers (`[Day 3 Sun 18:00]`), a speaker's colon, a line break or a stand-in. A Presidio, name-model or sweep find that starts or ends inside a longer word isn't replaced there (spaCy reads "haven't" as "have" and "n't", and Presidio can take the second piece for a place), and a code such as a task id, a bus or unit number or a time (`C379`, `C441.1`, `B2`, `3pm`) is never saved or matched. Contacts' names, usernames and nicknames are matched everywhere, inside a town name too and when they look like app words. The check tools' own instructions and answer schema go out exactly as written, with Self for you; only the conversation and the summaries in a task get stand-ins. The whole task is then checked for the names of the people in it and yours, and the conversation and summaries for every name the app knows: any contact's name, its parts, nickname or username, and every saved Presidio or sweep find. A task with a hit is left out. The conversation's layout is checked too: it must keep the same lines, the same line headers and one label per speaker, or the task is left out, since a stand-in that ate part of the layout could hide a name.

**The name-detection model** is a small model trained on your own archive (`tealeaves names-train`), or GLiNER, an off-the-shelf model, as the baseline to compare it with. It runs on your server in a container of its own (`names`), on the CPU unless you choose the GPU, and the anonymiser sends it the text and gets back only where the names are. Every name it finds is replaced and saved like a Presidio find, unless it is one of the words above that are never saved. Training reads your contacts' names in your messages as examples, leaves out of the lesson any word the other detectors read as a name (so other people's names aren't taught as ordinary words, while the messages it tests on are kept whole), holds some people out to test on, prints counts only and writes the weights once to the models volume. The weights are learned from your chats, so they stay on the server like the database and are never published. While the model is on and doesn't answer, nothing that would leave the server is sent: MCP answers and Claude's label tasks are refused until it answers again, and the Preview page shows text without it.

**The gate before free text goes out.** Conversations and summaries are where a missed name would leak, so Claude's label tasks go out only while every check passes; the Privacy page lists them (`privacy/gate.py`). Each is automatic:

- names caught on your own chats: the latest `anonymiser-eval --archive`, run with the extra check and the name model on, read at least 100 names, caught at least 95% of them with every pass on (`anonymiser.gate.min_recall`, set from the baseline you measure first), is at most 30 days old, and measured the model the names service runs now (same model, threshold and training). For a trained model only the names of the people it held out of training count, as it learned the others; GLiNER learned none, so all count;
- the name model is on and answering;
- the extra check is on and your model is answering;
- your own model is on this network. Reading where the gateway sends it takes the gateway's admin key, which only the worker holds, so the worker checks once a minute and records the answer, and the web app and the MCP server read that record. A record over 30 minutes old counts as not checked, and the gate stays shut.

The MCP work tools for free text and summaries and search will go through the same gate when they are built. While it is shut, label tasks wait and nothing of them is sent.

**Your own model at an outside address.** If the model gateway sends `local-reader` to an address that isn't loopback, private or link-local (a cloud model, say), the app treats it as outside: your own model reads stand-ins only, as if Settings said so, the extra check doesn't run (it would show that model whatever the other passes missed), the gate stays shut, and the Server settings say why. Where the gateway doesn't answer, nothing changes until it does, and the gate stays shut. Tailscale and other carrier-grade NAT addresses (100.64.0.0/10) count as outside too, as they aren't private addresses: point the gateway at the model's address on your own network instead.

People become stable tokens (`Person_017`), you are always `Self`, organisations become `Org_004`, places other than countries, Singapore towns included, become `Place_003`, and numbers become typed placeholders such as `[PHONE]`. Real values are stored encrypted with a key in `secrets/pseudonym.key`, never in Postgres in the clear. Answers that come back are swapped to names only when shown to you locally.

**Known limits.** The anonymiser caught 100% of 26 identifying strings in a 20-line synthetic test set, after nicknames were added (88% before). `anonymiser-eval --archive` measures recall on your own chats without any text leaving the server: your contacts' first names and nicknames stand in for unknown names, the messages that mention them are cleaned without the known-names pass, and only counts of what was caught and missed are printed. Someone who isn't one of your contacts and is called by an app word (Claude, Telegram), a listed town or country or a common English word is not caught by Presidio or the sweep; in Claude's label tasks the capitalised-word pass catches such a name only when it is written with a capital and isn't an ordinary word, a day or a month (April, June and May stay as written). A name written all in lower case or all in capitals is left to Presidio, the sweep and, once it is on, the name-detection model. `anonymiser-eval --archive` measures that model too: on its own, with the other passes, for names written in lower case, for the people a trained model never saw, and by how many ordinary English words it replaces in random messages. Pseudonymising removes identifiers, not context: a detailed enough story can still point to a person. That is why slices of raw text (`get_slice`) stay off and need your approval per request when they are built.

## At rest

| Protection | Status |
|---|---|
| Postgres and the import inbox on an encrypted disk | Yours to set up on the server |
| Pseudonym real values encrypted with their own key | Built |
| Secrets as files with tight permissions, mounted read-only | Built (`tools/make_secrets.sh`) |
| Web UI only reachable through the sign-in proxy (`API_TRUSTED_PROXIES`, `API_AUTH_HEADER`) | Built; off until you set them |
| Telegram login session encrypted | Built (only if you turn on the API pull) |
| Nightly `pg_dump` backups encrypted with age to a public key, so the server can't read them (`docs/backups.md`) | Built; each night fails, and Status says so, until `secrets/backup_age_recipient` holds the public key |

Back up `secrets/pseudonym.key` and `secrets/session.key` separately. Without them the pseudonym table and the Telegram login can't be read.

## Forgetting someone

The People page's Forget action deletes everything about a person and keeps them out of later imports. It can't be undone.

- Your direct chats with them are deleted as the Chats page's Delete does: both sides of the conversation, its conversations, summaries, embeddings and rollups. Each leaves a nameless stub so imports skip it.
- Their messages in group chats are deleted, with their scores and embeddings. The summaries of the group conversations they took part in go too, and those conversations are rebuilt from what is left.
- Their findings, rollups, pseudonyms, annotations, chat memberships and metric series are deleted.
- Questions you asked about them on the Ask page are deleted, and so are questions whose answers read a conversation they were in, since an answer can repeat what was said.

What remains is a tombstone ("Forgotten person", hidden from the People page) and their platform ids, stored only as SHA-256 hashes. An import that meets one of those ids recognises it without knowing who it was: it stores none of their messages and never brings back a direct chat with them. The Telegram pull doesn't even fetch those chats.

## Asking about your chats

The Ask page answers a question with your own model, from the conversation summaries closest to it (by their bge-m3 embeddings). The job runs on the local route only and refuses to run if `analysis.routes.ask` is set to anything else, so neither the question nor the summaries leave the server. When your own model reads stand-ins (`analysis.own_model_reads`), the summaries it reads have names replaced as for any other local job. Questions are kept in their own table, which the `grafana_ro` role can't read. Each answer is a finding, with the conversations it read, and the dashboards' role can read it as it reads the summaries it came from. The MCP server has no tool that returns either. Both stay until you delete them.

## Deleting a chat

The Chats page's Delete action removes a chat's messages and everything made from them: scores, conversations, summaries, embeddings, the chat's rollups and the answers to your questions that read its conversations. Metrics are recalculated without it. People who appear in no other chat are deleted with it, including their notes and nicknames. That is how a contact stored twice (once from an uploaded export, which knows senders only by name, and once from the Telegram pull) loses the duplicate. The confirmation page lists who goes before you type *delete*. It can't be undone.

By default a stub of the chat stays so that later pulls and uploads skip it. The stub holds only the chat's platform id and kind: no title, members or messages. The Telegram page lists it without its title too. "Include again" under Deleted chats lets it back in. Untick "Keep it out of future imports" (or Remove a stub) to drop the chat completely, so that the next import that includes it brings it back. Once every chat from an upload is deleted, uploading the same file again imports it instead of reporting a duplicate.

## Other people's messages

- The archive is for your own reflection. Findings about a contact are not shared, not used to confront anyone, and not used to make decisions about a person.
- Singapore's PDPA does not impose its obligations on an individual acting in a personal or domestic capacity (section 4(1)(a)). Publishing results about identifiable people, or using them for anything else, steps outside that.
- Ratings never cover health, sexuality, religion or politics, and nothing diagnostic. MBTI, dark-triad and attachment labels are left out on purpose.
