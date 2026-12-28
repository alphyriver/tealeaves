# Privacy and anonymisation

tealeaves holds years of private conversations, most of them half written by other people. This page starts with a summary. The rest says exactly how each part works, and where it still depends on you.

## In short

- **Your chats are kept on your own server.** Your own model reads them with the real names, there or on a model server that you choose on your network. Until you connect something, nothing from them leaves that network.
- **You decide what is connected.** An AI client needs a token that you make. An outside model needs its key, and gets only the jobs that you give it. Neither is set up in a new install.
- **What they get has stand-ins for names.** Names, phone numbers, addresses and places are replaced first. Conversations, and what a model wrote about them, go out only while every privacy check passes. Otherwise a connected AI client still gets figures and dates, and nothing else is sent. The first request of each kind to an outside model waits for your approval. The Requests page lists everything that was sent.
- **Stand-ins hide who it is, not what happened.** A detailed story can still point to a person, and now and then a name is missed.
- **The dashboards show figures and people's names**, never what anyone wrote.
- **Forget and Delete can't be undone, but don't reach everything.** They clear this server, and for everyone who goes also the figures in your VictoriaMetrics and the pictures in your S3 server. Earlier backups, exported files, and what an outside model or an AI client already got stay as they are.
- **Some things are left to you:** an encrypted disk, HTTPS before you open it to other devices, a safe place for the keys, and who can sign in. The [threat model](threat-model.md#what-is-left-to-you) has the list.

## Every outside connection

What tealeaves connects to outside your server, and what goes there. The web pages load nothing from another site. The services that you download from can send the large files from storage addresses of their own, so a firewall has to allow those too.

| Connects to | When | What goes there |
|---|---|---|
| `ghcr.io` and Docker Hub | You install or update | Nothing of yours: Docker downloads the images |
| PyPI, `download.pytorch.org`, GitHub, and the package servers of Debian and Postgres | You [build from source](../developer/build-from-source.md) | Nothing of yours: the build downloads what goes into the images |
| GitHub (`raw.githubusercontent.com`) | The model gateway, LiteLLM, starts | Nothing of yours: it fetches a public list of models and their prices, and with some outside models one of request headers. It uses the copies it comes with when it can't |
| Hugging Face (`huggingface.co`) | The worker starts to score moods with the mood model: with `GPU=nvidia`, with an `.env` from before 0.13.0 that has no `GPU` line, or with `app/docker-compose.yml`. Also when you train a name model or use GLiNER | The name of the model it downloads. The mood model is about 2 GB, once, as its library fetches it in two formats; after that it only asks whether there is a newer one |
| Ollama (`registry.ollama.ai`, `ollama.com`) | With the bundled Ollama: a model is missing. Every few hours it also fetches a public list of suggested models | The name of the model it downloads |
| Telegram | You connect your account to pull chats | Your login, and which chats to fetch. Nothing that tealeaves made |
| Your model server | You set `LLM_API_BASE` | What your own model reads: real names at an address on your network, stand-ins at any other |
| The outside model's provider | You switch it on for a job | Requests with stand-ins |
| The sign-in provider | You set up single sign-on | What signing in needs |
| Your S3 server | You keep profile pictures there | The pictures, encrypted |
| Your VictoriaMetrics | You set its address for the dashboards | Figures, with a number in place of each name |

An AI client isn't in the list because it connects to tealeaves, and not the other way round. The Grafana that comes with an install [built from source](../developer/build-from-source.md) or with `app/docker-compose.yml` is a program of its own that also downloads a plugin, checks for updates, and sends its maker anonymous usage statistics. `GF_ANALYTICS_REPORTING_ENABLED=false` in its environment stops the statistics.

## What can leave the server

What each path carries from your chats, and whether it is on.

| Path | What leaves | Default |
|---|---|---|
| Grafana | Numbers, counts and labels shown on your LAN; people appear by name. The `grafana_ro` database role reads only the views in schema `grafana`, not the tables: message counts and word counts, metric rollups, trait scores, open loops and topics as counts, session moods, import and job status, and the check reports. Messages, open loops and moods from a chat that is kept out, skipped or deleted leave the charts at once. It can't read message text, summaries, topic names, open loops' text, the quotes a model gives as evidence, notes, life events' text, error text, settings, pseudonyms, embeddings, payloads waiting for approval, mood check-ins, hand labels, your ratings of people, profile pictures, your questions, what you wrote on Findings, or the sign-in tables. A new table stays out of Grafana until a migration adds a view for it | On (LAN only) |
| MCP server (AI clients) | Metrics, labels, open loops and summaries, with every name and identifier replaced by a token; each call is written to the outbound log | On, bound to 127.0.0.1 until you change `MCP_BIND` |
| An outside model as an analysis route | Pseudonymised payloads for a job type you routed to the outside model, only while the privacy checks below pass and held for your approval the first time. It needs an API key in LiteLLM for that model; without one, an outside model reaches tealeaves only through the MCP server | Off for every job |
| The reviewing model's checks, through the MCP server's check tools (#41) | The items of the reviewing model's checks, one task at a time: the conversations of the checks titled “The reviewing model's labels” (with the two summaries for a model comparison pair), for the reviewing model to label the way you would on the Checks page. `check_list` lists the open batches as counts, `check_next` serves tasks and `check_submit` takes an answer. Only to a token you gave "Checks by the reviewing model", which no other preset includes; the server token never gets them. Each task is built from a fixed list (the instructions, the answer's schema, the conversation and any summaries), never from the item's subject line or the person's name; the instructions name you as Self. It goes through the anonymiser with the local model's sweep and the capitalised-word pass, is refused if any name the app knows is left in it, and goes out only while the privacy checks pass (#3). People kept out or forgotten are never served. The first task of each kind waits for your approval on the Requests page, and every response is written to the outbound log. An answer is saved only for an open task, only if it matches the schema, and only on that item, as the reviewing model's (`labelled_by`, with the model it reported, the prompt version, its batch and the token); a refused answer is recorded in the token's calls with the reason. tealeaves never starts the reviewing model: you paste the prompt from the Checks page into your MCP client | Off until you switch a kind on under Settings, Sharing, Checks by the reviewing model (`analysis.routes.check_labels`, `check_short`, `check_pairs`), and only while the MCP server is on |
| Anything else | Nothing from your chats. tealeaves has no telemetry, no live bridges and no logins to WhatsApp or Instagram | |

## How pseudonymising works

Every payload bound for an outside model passes `privacy/anonymiser.py` in three passes:

1. **Known names**: each person's display name and its parts, Telegram usernames, the nicknames you add on the People page, and your own names from Settings, Account, which become Self.
2. **Patterns and NER**: emails, URLs, international phone numbers, street addresses, booking-style codes and dates; the [patterns of each country](#patterns-for-a-country) you list in `anonymiser.regions` (none by default); then Presidio with spaCy for names, places and organisations; then, once you turn it on (`anonymiser.name_model.enabled`), the name-detection model, which finds names written in lower case too (below).
3. **Local LLM sweep**: the local model lists anything still identifying, and its finds are saved so pass 1 catches them next time. Saved finds from Presidio, the name model and the sweep are counted by source on the Requests page, under Review the names found. If a batch of them starts replacing ordinary words, retire the finds from one check saved on or after a day there: they are no longer replaced in every text, a check that finds one again still replaces it, and nothing is deleted, so you can restore them. The same section counts the finds replaced everywhere that are only ordinary English words (from the same word list, leaving out words that are also names, such as Grace or Mark), lists them in a fold on that page only, and retires or restores just those. A long text is read in overlapping pieces of 6,000 characters, so nothing past the first piece goes unread.
4. **Capitalised words**, for all text from your conversations that leaves, and what was written from them: any capitalised word, accented ones included, that isn't an ordinary English word (about 10,600, from SCOWL, without the words that are common names), a country on that list, the app's own wording, a day, a month, a family word such as Mum, a title, a chat word or a stand-in becomes `[NAME]`, in case it is the name of someone who isn't a contact. That word is replaced in lower case too, wherever it comes up in the same request, except in the app's own instructions. An everyday word that is a surname too (Little, Good) is left in lower case when its only capitals are at the start of a line or sentence. Words that are also common names (Grace, Will, Tan, Jun) are replaced even so. `[NAME]` is never saved. The notes of a label task say how many words were replaced. For an outside model each word gets a number (`[NAME_1]`), so that its answer can be shown to you with the word in place.

When the finds of two checks overlap, every word of both is replaced (#455). A known first name inside a full name that a model found keeps that person's stand-in, and the rest of the name becomes `[NAME]`, as it could be someone else's. The full name is saved, so it has a stand-in of its own from then on.

A name in Latin letters is found with or without a space between it and Chinese, Japanese, Korean or Thai (#489). The same goes for towns, phone numbers and the other patterns. A name inside a longer word in the same letters isn't: "Zoe" doesn't match in "Zoey". A name in letters of a script without spaces is found wherever they stand.

Presidio and sweep finds that are among the most common English words (about 3,900, from SCOWL, without the words that are common names), a single letter, a town or country on that list, or the app's own wording (Claude, tealeaves, page names) are never saved or matched, and no such find is replaced inside a town or country name, so a town becomes one place stand-in and a country stays whole. A find that reaches beyond one, such as a street address in that town or a park named after it, still counts. No find is saved or matched across a transcript's line headers (`[Day 3 Sun 18:00]`), a speaker's colon, a line break or a stand-in. A Presidio, name-model or sweep find that starts or ends inside a longer word isn't replaced there (spaCy reads "haven't" as "have" and "n't", and Presidio can take the second piece for a place), and a code such as a task id, a bus or unit number or a time (`C379`, `C441.1`, `B2`, `3pm`) is never saved or matched. Contacts' names, usernames and nicknames are matched everywhere, inside a town name too and when they look like app words. The check tools' own instructions and answer schema go out exactly as written, with Self for you; only the conversation and the summaries in a task get stand-ins. The whole task is then checked for the names of the people in it and yours, and the conversation and summaries for every name the app knows: any contact's name, its parts, nickname or username, and every saved Presidio or sweep find. A task with a hit is left out. The conversation's layout is checked too: it must keep the same lines, the same line headers and one label per speaker, or the task is left out, since a stand-in that ate part of the layout could hide a name.

**The name-detection model** is a small model trained on your own archive (`tealeaves names-train`), or GLiNER, an off-the-shelf model, as the baseline to compare it with. It runs on your server in a container of its own (`names`), on the CPU unless you choose the GPU, and the anonymiser sends it the text and gets back only where the names are. Every name it finds is replaced and saved like a Presidio find, unless it is one of the words above that are never saved. Training reads your contacts' names in your messages as examples, leaves out of the lesson any word the other detectors read as a name (so other people's names aren't taught as ordinary words, while the messages it tests on are kept whole), holds some people out to test on, prints counts only and writes the weights once to the models volume. The weights are learned from your chats, so they stay on the server like the database and are never published. While the model is on and doesn't answer, nothing that would leave the server is sent: MCP answers and the reviewing model's label tasks are refused until it answers again, and the Privacy checks page shows text without it.

**When a check can't run, nothing leaves.** A payload for the reviewing model or a connected app isn't made while Presidio is switched on but doesn't work (#454), while the name model is switched on but doesn't answer, while the extra check is switched on but doesn't answer, or while saved finds can't be decrypted with the current `pseudonym.key` (#251). Text from your conversations isn't sent either while the name model or the extra check is switched off. The process in which Presidio doesn't work tries it again every five minutes and when it restarts, and what waits goes on once it works. If Presidio fails on one text only, that text alone isn't sent. A measurement stops when Presidio is on and doesn't work. The Requests page counts finds it can't read; put back the key they were saved with, or retire them. Local uses (the preview on the Requests page, your own model) go on without the missing check.

**The same checks as were measured.** The figure below counts every pass above, so everything the gate lets out gets every one of them: label tasks, jobs for an outside model, and the answers to connected apps that have text in them (#453). `anonymiser.llm_sweep_mcp` adds the local model's sweep to the answers that hold only figures and dates, which go out also while the gate is shut. The sweep reads the short texts of one answer together, up to 6,000 characters at a time. An answer waits for it, so the first one with much text in it can take a while on a slow model. Just before an answer or a label task goes out, the app checks again that the gate is open and that nobody and nothing in it was forgotten, deleted or kept out meanwhile; if not, it is refused.

**The gate before free text goes out.** Conversations and summaries are where a missed name would leak, so the reviewing model's label tasks, and every job routed to an outside model, go out only while every check passes; the Privacy checks page lists them (`privacy/gate.py`). Each is automatic:

- names caught on your own chats: the latest `anonymiser-eval --archive`, run with the extra check and the name model on, read at least 100 names, caught at least 95% of them with every pass on (`anonymiser.gate.min_recall`, set from the baseline you measure first), is at most 30 days old, and measured the model the names service runs now (same model, weights, library version, threshold and training) with the Presidio, regions and extra-check settings of now. It must also have been made with the model that the gateway has behind `local-reader` now, and with the installed versions of Presidio, spaCy and its models (#457): after a change of any of them, measure again. A change behind the name is noticed within two minutes, and saved answers of the extra check go with the model that gave them. Other weights under the same name are noticed when the model server says which weights it has, as Ollama does (`llm.model_server`); where it doesn't, the page says so, and measuring again after such a change is up to you. It reads the messages training reads: no service lines, and nothing from chats that are kept out or skipped. For a trained model only the names its training left out count, as it learned the others; GLiNER learned none, so all count. Training keeps those names as keyed hashes, so a contact added or merged later doesn't change which ones they are. A model trained in groups goes by the measurement made while it was trained (below). A trained model must also have been trained on this archive (below);
- the name finder (Presidio) works, unless you had switched it off when the names were counted;
- the name model is on and answering;
- the extra check is on and your model is answering;
- your own model is on this network. Reading where the gateway sends it takes the gateway's admin key, which only the worker holds, so the worker checks once a minute and records the answer and which model it is, and the web app and the MCP server read that record. A record over 30 minutes old counts as not checked, and the gate stays shut.

**Measuring in groups, for a small archive.** Training normally holds out 20% of the people and measures on their names. On a small archive those people may be mentioned fewer than the 100 times the gate needs, and training again doesn't change that. `names-train --groups` measures in another way:

1. The people your messages name are split into 5 groups (`--groups N` for another number), or one each when there are fewer people.
2. For each group, a model is trained without anyone in it, and reads up to 300 messages for that group's names (shared between the groups; more only if `anonymiser.gate.min_mentions` is above 300). People who share a name are left out together when that name is measured, and each mention is counted once.
3. The model that is served is trained on everyone.
4. The messages go through every pass, the extra check included, with the finds of the model that never saw those names. The counts are added up.

The gate reads the summed figure with the same bar: 95% of at least 100 mentions. It measures the way the model is trained, not the exact weights that are served, and the privacy checks say so. The models trained only to measure stay in memory and are never written to disk, so none is left behind, also when a run fails. A failed run keeps the weights and the figure from before.

The figure counts only for the weights made in the same run, on the same archive, with the same threshold, Presidio and regions settings and extra-check model (`analysis.models.local` at `llm.base_url`), with the same model behind that name and the same versions as for `anonymiser-eval --archive` above, and for 30 days. `anonymiser-eval --archive` can't renew it, as the served model learned everyone's names: train again with `names-train --replace --groups`. If your chats name people fewer than 100 times in all, the run stops before it trains anything, as the gate would stay shut.

**After a wiped database.** Which names a trained model never saw is recorded in the database it was trained on. A wiped database no longer knows, so a model trained before the wipe can't be measured on the new one. Each database therefore has a random id of its own, made once and never changed, and training writes it next to the weights. While the names service runs weights trained on another archive, the gate stays shut however many names were read, the privacy checks say so instead of showing a figure, and `anonymiser-eval --archive` keeps no held-out figure. Weights trained before the id was recorded are treated the same way, as it isn't known which archive they were trained on. The model goes on replacing the names it finds meanwhile. To measure it again:

1. Train the model again on the new archive with `names-train --replace`, or switch to GLiNER, which wasn't trained on any archive, with `anonymiser.name_model.kind: gliner` in `config.yaml`.
2. Restart the names service, so it loads the new model.
3. Run `anonymiser-eval --archive` with the extra check and the names service on.

The gate then opens only if that measurement passes. On a small archive it can stay shut, as too few names may belong to held-out people, or GLiNER may catch too few. In that case train with `names-train --replace --groups` (above), which makes step 3 unnecessary.

A restored backup carries the id with it, so weights trained on that archive still count after a restore, also on a new server, if the backup was made after they were trained. After an older one the privacy checks say that it isn't known which names the model never saw: train again. The weights are in the models volume, not in the backup: copy them too, or train again. A backup made before the id existed gets a new one when it is restored, so train again after restoring it.

A job routed to an outside model waits while the gate is shut, even one whose request you already approved: no name is replaced, nothing is put up for approval and nothing is sent. The Requests page says which requests wait and why, and they carry on by themselves within a minute of every check passing (#235).

The MCP tools go through the same gate. While it is shut, label tasks wait and nothing of them is sent; `summaries`, `topics`, `life_events` and `search` refuse; and `person_profile`, `self_profile` and `open_loops` still answer with scores, counts and dates but leave out quotes, summaries, topic names and the words of open loops, with a `withheld` note that says why (#234).

**Testing an outside model.** The test button on the Models page, and `test-model outside`, send the outside model one invented conversation that is part of the app's code, with nothing read from your chats. So the gate and the preview, which guard your own text, don't hold it. It goes only when you ask for it and only while sending is on, counts towards the monthly budget, and is in the list of what was sent. The automatic test after a model changes never goes to an address outside your network: where the model runs is asked again when that test runs, and it isn't sent when that can't be told.

**Your own model at an outside address.** If the model gateway sends `local-reader` to an address that isn't on a home network (a cloud model, say), or the gateway itself is at such an address, the app treats it as outside: your own model reads stand-ins only, as if Settings said so, the extra check doesn't run (it would show that model whatever the other passes missed), the gate stays shut, and **Settings, Models** says why. The same holds when the gateway lists it without showing its address, or doesn't list it at all, as with only a `*` route. With the name-detection model on, nothing is sent to your own model there without it: while the names service doesn't answer, or is itself outside your network, those jobs wait, and Status and Ask say so. They wait in the same way while Presidio is switched on but doesn't work (#454). A job whose own text the service takes but doesn't answer waits three times; after that its tries count, so it can't hold up the others for ever. A job also fails, rather than send a name, when a saved name can't be read with this `pseudonym.key`. Where the gateway doesn't answer, nothing changes until it does, and the gate stays shut. Where it answers without a list of models, where your model runs counts as not known from then on, which changes nothing in what it reads, and one that was outside stays outside, for as long as it takes the gateway to say otherwise. On a home network means this machine itself (loopback, `0.0.0.0/8` and `::`), link-local, `10.0.0.0/8`, `172.16.0.0/12`, `192.168.0.0/16` and `fd00::/8`. Every other address counts as outside. That includes the addresses Tailscale gives (`100.64.0.0/10`, which other VPNs and mobile providers use too, and `fd7a:115c:a1e0::/48`): point the gateway at the model's address on your own network instead. It also includes ranges kept for tests, such as `198.18.0.0/15`, because a proxy tool that hands out "fake IPs" answers for any public server with one of those. If yours is set to hand them out from one of your network's own ranges, the app can't tell, so change that range. Conversations are counted in tokens before any name is replaced, so the model server's own counter is asked only at an address on your network; anywhere else the length is estimated here.

**Models that read names, so must be on your network.** Some text is sent as it is, with the names in it, so it goes only to a model at an address on your network. The app asks the model gateway where the model runs before every call, and sends nothing when that address or the gateway's own is outside or can't be looked up from here, or when the gateway doesn't say (#408):

- **The embedding model** (`local-embed`) reads each conversation summary, each question on the Ask page, each search from a connected app, and topic names. Without it, questions and search by meaning are off, topics aren't grouped, and Status, Ask and the Server settings say why. Once the model is on your network, summaries written meanwhile are indexed, and topics are grouped.
- **`model-bakeoff` and `slots-check`** send conversations as they are, so they stop when a model they would use is outside.

While the gateway itself doesn't answer, nothing is sent either, and the work waits. Only topics that the outside model just found are stored at once and grouped later, also when a model server is down or the gate shuts just then, so that it isn't paid for them twice. While the model's address or the gateway's can't be looked up, as when a container is being replaced, questions and the readings that choose conversations by meaning wait too, for an hour at most. Then a question fails and says why, and a reading goes on with an even spread of conversations. Indexing and grouping are done later, and a connected app's search is refused. A gateway that only a proxy can find counts as not answering, since its key would go through the proxy, so set an address for it that this machine can look up.

LiteLLM can fall back to another model when one is down. The app only knows where the model it named runs, so every request also says `disable_fallbacks`, which LiteLLM 1.115.1 obeys for chat and embeddings. The `fallbacks` under `router_settings` and `litellm_settings` do nothing for tealeaves. LiteLLM still follows `fallbacks` set on a model itself, under its `litellm_params`, and sends a copy of each chat to its `silent_model`, so a model with either never counts as on your network. With a gateway other than LiteLLM, make sure that it never passes text on to another model by itself.

The app goes by the addresses in the gateway's config. Give the address as `api_base`: a `base_url` is checked too, but never makes a model count as on your network, since LiteLLM doesn't use it for embeddings. An `ollama/` or `ollama_chat/` model without an `api_base` counts as on your network, since LiteLLM then asks this machine. Ollama passes its cloud models, whose tag is `cloud` or ends in `-cloud`, on to its own servers, so these are outside whatever the address. A copy that you gave another name can't be told apart, so don't make one. If you set LiteLLM's own `OLLAMA_API_BASE`, put that address in `api_base` instead, so that the app can check it. Don't give a model of your own a `litellm_credential_name`: the credential can hold an address that the gateway doesn't show, and LiteLLM can use it before the model's own. Such an embedding model counts as not listed, and such a `local-reader` as outside. Put its address and key on the model instead. Never set `api_base` under `litellm_settings`: LiteLLM then sends every Ollama model there, even one with an `api_base` of its own, and the app can't see it. The same goes for `use_litellm_proxy` there and `USE_LITELLM_PROXY` in its environment, which send every model to another LiteLLM. Never put an address, a provider, a credential or fallbacks in `default_litellm_params` under `router_settings` either: they go before every model's own.

A proxy that `HTTP_PROXY` or `ALL_PROXY` names in the container never gets text with names in it. The app goes straight to the model gateway, the model server and the names service, and uses the proxy only for a gateway or a model server that is outside your network, which get no names. Text to check for names is never sent to a names service outside your network. Its privacy check then says so and stays shut, so nothing goes to an outside model. The app can't see the environment of LiteLLM's own container: if you set a proxy there, list your models' addresses in its `NO_PROXY`.

People become stable tokens (`Person_017`), you are always `Self`, organisations become `Org_004`, places other than countries, the towns of any region you switched on included, become `Place_003`, and numbers become typed placeholders such as `[PHONE]`. Real values are stored encrypted with a key in `secrets/pseudonym.key`, never in Postgres in the clear. Answers that come back are swapped to names only when shown to you locally.

**Known limits.** The anonymiser caught 100% of 26 identifying strings in a 20-line synthetic test set, after nicknames were added (88% before). `anonymiser-eval --archive` measures recall on your own chats without any text leaving the server: your contacts' first names and nicknames stand in for unknown names, the messages that mention them are cleaned without the known-names pass, and only counts of what was caught and missed are printed. Someone who isn't one of your contacts and is called by an app word (Claude, Telegram), a listed town or country or a common English word is not caught by Presidio or the sweep; in text that leaves, the capitalised-word pass catches such a name only when it is written with a capital and isn't an ordinary word, a day or a month (April, June and May stay as written). A name written all in lower case or all in capitals is left to Presidio, the sweep and, once it is on, the name-detection model. `anonymiser-eval --archive` measures that model too: on its own, with the other passes, for names written in lower case, for the people a trained model never saw, and by how many ordinary English words it replaces in random messages. Pseudonymising removes identifiers, not context: a detailed enough story can still point to a person. That is why slices of raw text (`get_slice`) stay off and need your approval per request when they are built.

### Patterns for a country

The general patterns (emails, URLs, international phone numbers, street addresses, codes and dates) work anywhere. A country's own patterns, such as its ID numbers, are used only when you list it, because they would replace ordinary numbers elsewhere. Set `anonymiser.regions` in `config.yaml`, or `TEALEAVES__ANONYMISER__REGIONS` in `.env`, to a list of codes:

| Code | Country | What it adds |
|---|---|---|
| `sg` | Singapore | Towns, each one always the same place stand-in however it is written; phone numbers; NRIC and FIN; postal codes; block and unit numbers |

Other countries have none of their own yet. They are written in `app/tealeaves/privacy/anonymiser.py`, and adding one is a small change.

## Profile pictures

The Telegram pull also fetches profile pictures, over the connection it already has to Telegram: your own and those of the people you track. If summaries are written for everyone (Settings, Analysis, Who gets summaries), it fetches one for everyone whose one-to-one chat is analysed. People you keep out or have forgotten are never asked about.

- **What is kept:** Telegram's small version (160 pixels), its Telegram photo id and when it was fetched, in the `person_photos` table, or in S3 if you choose (below). Only JPEG and PNG up to 64 KB are accepted. A picture is fetched again only when its id changes or S3 has lost it (below), and deleted at the next pull once Telegram no longer shows one.
- **Where it shows:** on the web pages, to someone signed in, and nowhere else. The MCP server, the reviewing model's label tasks, the outbound gate and the dashboards have no path to it. The browser may keep its copy for up to a day, also after you forget the person; clear its cache to remove it sooner.
- **When they are deleted:** a picture is kept only while its person is one of those above.
    - Forgetting someone or keeping them out, or deleting the only chat they are in, deletes theirs at once.
    - Once you stop tracking someone, or summaries go back to tracked people only, the next pull deletes theirs.
- **Turning them off:** Settings, Importing, Profile pictures (`import.platforms.telegram.profile_pictures`). Turning it off there deletes every picture at once; turned off in config.yaml, the next pull does. None are fetched or shown while it is off, and everyone gets their initials.

A Telegram Desktop export holds no profile pictures, so people known only from one get their initials.

### Keeping them in S3 (optional)

By default the pictures are in the database. With `storage.photos: s3` (config.yaml, with `storage.s3.endpoint` and
`bucket`, and the keys `S3_ACCESS_KEY` and `S3_SECRET_KEY`), they go to an S3-compatible bucket
instead. These can also be set in the server's environment (`TEALEAVES__STORAGE__PHOTOS=s3` and so on,
[settings](../install/settings.md#settings)). While S3 is asked for but any of the four is missing, pictures pause: none is fetched or
shown, so pages show initials, and none is deleted, so a key file missing for a moment doesn't empty the bucket.
Status says what is missing.

- **What S3 sees:** an encrypted blob for each picture (Fernet: AES-128 with an HMAC), its size, and when it was
    written, read and deleted. Each picture has a key of its own, made when it is uploaded and kept only in its row in
    the database. Each object has a random name. The bucket holds nothing readable, and nothing that says whose a
    picture is.
- **Who talks to S3:** the importer uploads pictures and deletes them, and the web app reads them. Your browser never
    does: the picture still comes from tealeaves' own address, after sign-in, with no link to the bucket. Nothing else
    in tealeaves has the S3 keys.
- **Forget and the other deletes still hold.** Deleting a picture deletes its row, and with it the only copy of its
    key, so the object can't be read from that moment, even if S3 is down or the bucket keeps old versions. The object
    itself is queued for deletion and tried every minute or so, less often after each failure, until S3 confirms it.
    Status shows how many are waiting. An upload is queued for deletion before it starts and taken off the queue once
    it is written down, so a stop in between leaves nothing behind.
- **If the bucket loses a picture:** the web app notices when a page asks for it. It deletes the picture's row, the
    person gets their initials, and the next pull fetches the picture from Telegram again and uploads it with a new key
    under a new name. The same goes for one that doesn't open with its key. Only S3 saying that the object doesn't
    exist counts: while S3 can't be reached or answers with an error, every picture is kept. AWS says so only to a key
    that may also list the bucket (`s3:ListBucket`); without that it answers 403, and the picture stays missing.
- **Changing where they go:** setting `storage.photos` to the other place deletes the pictures kept in the old one
    within a minute (those in S3 are queued for deletion), and the next pull fetches them into the new one.
- **Backups:** the nightly backup holds the keys, not the pictures. Restoring it without the bucket's objects gives
    initials, and each picture is fetched again by the first pull after a page asked for it. Turn the bucket's
    versioning off, or old encrypted copies stay until the bucket expires them.

## At rest

The server keeps what you import (messages, chat titles, people's names, usernames and Telegram ids), what is made from it, and people's profile pictures.

| Protection | Status |
|---|---|
| Postgres and the import inbox on an encrypted disk | Yours to set up on the server |
| Pseudonym real values encrypted with their own key | Built |
| Secrets as files with tight permissions, mounted read-only, each service getting only the files it reads | Built (`tools/make_secrets.sh`, #208) |
| Web app only reachable through your [reverse proxy](../guides/reverse-proxy.md) (`API_TRUSTED_PROXIES`, `API_AUTH_HEADER`) | Built; off until you set them |
| Telegram login session encrypted | Built (only if you turn on the API pull) |
| Nightly `pg_dump` backups encrypted with age to a public key, so the server can't read them ([backups](../guides/backups.md)) | Built; each night fails, and Status says so, until `BACKUP_AGE_RECIPIENT` holds the public key |

Back up `pseudonym.key` and `session.key` separately ([how](../guides/backups.md#keeping-the-keys)). Without them the pseudonym table and the Telegram login can't be read.

## Forgetting someone

The People page's Forget action deletes everything about a person and keeps them out of later imports. It can't be undone. The page lists what it removes and what can stay, such as earlier backups, before you confirm, and afterwards says what is left for you to do.

- Your direct chats with them are deleted as deleting a chat does (below): both sides of the conversation, its conversations, summaries, embeddings and rollups. Each leaves a nameless stub so imports skip it.
- Their messages in group chats are deleted, with their scores and embeddings. The summaries of the group conversations they took part in go too, and those conversations are rebuilt from what is left.
- Their profile picture, results, follow-ups you saved about them, rollups, pseudonyms, annotations, chat memberships and metric series are deleted.
- Questions you asked about them on the Ask page are deleted, and so are questions whose answers read a conversation they were in, since an answer can repeat what was said.
- The requests on the Requests page made from their conversations or showing their stand-in are deleted, whether they are still waiting or you already approved or declined them, and so are the reviewing model's check items that show them or a group conversation they wrote in. The outbound log keeps only what it records for anything sent: what kind of request it was and how much it held (such as 42 messages), a hash of the payload, the token and replacement counts, and when it went, never the text.

What remains is a tombstone ("Forgotten person", hidden from the People page) and their platform ids, stored only as SHA-256 hashes. An import that meets one of those ids recognises it without knowing who it was: it stores none of their messages and never brings back a direct chat with them. The Telegram pull doesn't even fetch those chats.

Their name forms (the name, its parts, nicknames and usernames) are also kept as keyed hashes, with a key derived from `pseudonym.key`, in a table that holds nothing else: no link to the tombstone or to anyone, and no date. Other people's messages that mention them stay, and without these hashes a later training run of the name model would read those mentions as ordinary words and learn to miss exactly the names that should never leave. Training hashes the words of each message and leaves any match out of what it learns. Nothing else reads the table, and the dashboards' role can't. Without `pseudonym.key` nothing is kept, and Forget still completes. The names each of the last five training runs held out are kept as keyed hashes in the same way, a forgotten person's among them, with no link to anyone.

A trained name model learned from your contacts' names, so it still holds what it learned from a forgotten person's names until it is trained again. It answers with positions in a text only, so nothing about them leaves through it, but the Name model check on the Privacy checks page says when the model was trained before someone was forgotten, also when that happened during the training run. Train it again with `names-train --replace`. A training run that fails leaves no weights behind.

## Asking about your chats

The Ask page answers a question with your own model, from the conversation summaries closest to it (by their bge-m3 embeddings). Only your own model does this job, so neither the question nor the summaries leave the server. `analysis.routes.ask` is read as `local` whatever it is set to, and the log and Status say so when it asks for something else. When your own model reads stand-ins (`analysis.own_model_reads`), the summaries it reads have names replaced as for any other local job. Questions are kept in their own table, which the `grafana_ro` role can't read. What you type is never put in a page's address, so it isn't in the browser's history or an access log. Each answer is a finding, with the conversations it read and which version of each summary it read; the dashboards' role can read neither. When a summary is written again (by another reader model or prompt, or after a message is edited), its embedding is made again from the new text, and an answer that read the earlier version says so and offers to ask again. The answer page shows only the current summaries; Ask keeps no copy of earlier summary text. The MCP server has no tool that returns either. Both stay until you delete them.

Ask leaves out every conversation in a chat you keep out, and every one-to-one conversation with someone you keep out or have forgotten. The page says how many summarised conversations that is. Keeping a chat out deletes nothing, so once you allow it again the summaries it still has can be searched straight away.

## Keeping a chat out

Keeping a chat out deletes none of its messages, conversations or summaries, but connected apps stop getting anything a model made from it at once. `summaries` and `search` leave it out. A topic, open loop, label or profile that read any of its conversations is left out whole, also when it read other chats too, and a check task built on it is dropped. The jobs then make them again from the chats that are left, or retire them when too little is left to read. Counted figures, such as messages sent, follow when the metrics are recalculated, usually within minutes.

Letting the chat back in brings its summaries back at once, and the jobs make the rest again. A label or profile needs enough recent words for that (`analysis.label_min_words`).

While a one-to-one chat is kept out, your own profile is also left out when it read a conversation that has been grouped again since, as nothing says any more which chat that was. It comes back when it is next made.

## Deleting a chat

Delete, on a chat's own page, removes its messages and everything made from them: scores, conversations, summaries, embeddings, the chat's rollups, the answers to your questions that read its conversations, and the requests on the Requests page made from its conversations, waiting or decided. For a one-to-one chat, the person's labels, topics and open loops and your own profile go too when they read it, baselines kept by a pinned run included, and are made again from what is left. Metrics are recalculated without it. The figures that earlier runs kept for comparison, about a person or your whole archive, are numbers only and stay until those runs are cleared. Follow-ups you saved from the chat are deleted too. One saved from another chat stays, and only loses its link to a message in this one. People who appear in no other chat are deleted with it, including their notes, nicknames and profile picture. That is how a contact stored twice (once from an uploaded export, which knows senders only by name, and once from the Telegram pull) loses the duplicate. The confirmation page lists who goes, and what can stay, before you type *delete*. It can't be undone.

Neither reaches a copy made earlier: a backup (restoring one brings the data back), an export file you uploaded (it stays in the inbox's `done` folder, or in `failed` if its import stopped), results you exported to files, what was already sent to an outside model or read by a connected AI client, and what your own models read at an outside address, which can include names. Both confirmations list the ones that apply to your install. While the gateway doesn't say where your own model runs, they say that it may have read them there.

By default a stub of the chat stays so that later pulls and uploads skip it. The stub holds only the chat's platform id and kind: no title, members or messages. The Chats page lists it without its title too, under Kept out, where "Include again" lets it back in. Untick "Keep it out of future imports" to drop the chat completely, so that the next import that includes it brings it back. Once every chat from an upload is deleted, uploading the same file again imports it instead of reporting a duplicate.

## Other people's messages

- The archive is for your own reflection. What it finds about a contact is not shared, not used to confront anyone, and not used to make decisions about a person.
- Data protection laws often exempt an individual acting in a personal or domestic capacity, for example the EU GDPR (Article 2(2)(c)) and Singapore's PDPA (section 4(1)(a)). Check the law where you live. Publishing results about identifiable people, or using them for anything else, steps outside that.
- Ratings never cover health, sexuality, religion or politics, and nothing diagnostic. MBTI, dark-triad and attachment labels are left out on purpose.
