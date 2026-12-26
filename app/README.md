<picture>
  <source media="(prefers-color-scheme: dark)" srcset="../docs/logo/tealeaves-dark.svg">
  <img src="../docs/logo/tealeaves-light.svg" alt="tealeaves" height="48">
</picture>

# tealeaves: Telegram proof of concept

A self-hosted service that imports your Telegram history, works out per-person and whole-history
statistics, runs summaries and labels on a local model, and shows it all in Grafana. An AI client can
query it through MCP, and only ever sees pseudonymised text. Design: the "tealeaves app" design
doc (snapshots in `../docs/`).

## What runs where

| Service | What it does | Port (host) |
|---|---|---|
| postgres | Messages, scores, rollups, model results, pseudonyms (encrypted), settings | 127.0.0.1:5433 |
| importer | Watches `data/inbox` for Telegram exports (JSON, HTML or a zip of either); optional nightly pull (off) | none |
| worker | Sessions, sentiment, stats, rollups, local LLM jobs, metrics push (GPU) | none |
| api | Settings, tracking, exclusions, approvals, outbound log, anonymiser preview | 127.0.0.1:8080 |
| mcp | MCP server for AI clients: list_people, person_profile, self_profile, get_metrics, open_loops, import_status; summaries, topics, life_events and search (free text, behind the privacy gate); and the check tools check_list, check_next and check_submit for the reviewing model's checks | 127.0.0.1:8081 |
| backup | An encrypted copy of the database every night into `backups/`, kept 7 nightly and 4 weekly ([backups](../docs/backups.md)) | none |
| names | The name-detection model the anonymiser asks. Only with `--profile names`, once trained (below) | none |
| ollama | Local models on a local GPU. Only with `--profile ollama`; skip if you run your own model server | internal |
| litellm | One endpoint for local models and, only if you opt in, an outside model | internal |
| victoriametrics, grafana | Only with `--profile obs`; skip if you use your own | 8428, 3000 |

## Setup on the home server

To run the released images without this folder, from one compose file and `.env`, see
[installing with Docker Compose](../docs/install.md). Any config key can also be set in `.env` here, as
`TEALEAVES__` and the key in capitals with a double underscore for each dot; such a line wins over `config.yaml`
and the Settings page.

Needs Docker with the NVIDIA container toolkit, and its `nvidia` runtime registered with Docker:
the worker and Ollama get the GPU through `runtime: nvidia` (the compose file says why). If
`docker info | grep -i runtimes` doesn't list `nvidia`, run
`sudo nvidia-ctk runtime configure --runtime=docker && sudo systemctl restart docker`. Then
`docker run --rm --runtime=nvidia -e NVIDIA_VISIBLE_DEVICES=all nvidia/cuda:12.8.0-base-ubuntu24.04 nvidia-smi`
should list the card. Without a card, Ollama can run on the processor with `OLLAMA_RUNTIME=runc` in `.env`, which is
[slow](../docs/install.md#without-an-nvidia-gpu); the worker here still needs one.

1. Copy this `app` folder to the server, for example `/opt/tealeaves`, and `cd` into it.
2. Make the secrets and data folders:
   ```bash
   sudo bash tools/make_secrets.sh
   sudo mkdir -p data/inbox && sudo chown -R 10001:10001 data
   ```
   `secrets/admin_password` is the password of the built-in admin, the account the web pages start with.
   Back up `secrets/pseudonym.key` and `secrets/session.key` somewhere safe. Without them the
   pseudonym table (and the optional Telegram login) cannot be read. If your secrets come from a
   store that only allows letters, digits and underscores in file names, name them
   `pseudonym_key` and `session_key`; the app finds either spelling (this compose file mounts the dotted names).

   Each service mounts only the secret files it reads, one read-only file at a time, so the MCP server, for
   one, can't read the Telegram login key. Every file therefore has to exist: the script makes the ones you
   don't use yet as empty files, and an empty file counts as not set. Run it again after each update. It keeps
   the files you have and adds any that a new version mounts. Without that, `docker compose up` stops with
   "bind source path does not exist".
3. Make your config:
   ```bash
   cp config/config.example.yaml config/config.yaml
   ```
   Set `metrics.victoriametrics_url` to your existing VictoriaMetrics (for example
   `http://192.168.1.10:8428`), or leave it as is and start the `obs` profile in step 4.
   Set `timezone` to yours (it is UTC until you do; every date, hour and week is counted in it), and list
   your country in `anonymiser.regions` if the anonymiser has patterns for it (`sg` for Singapore so far).
   The nightly backup runs at 02:30 in `TZ`, also UTC unless you set it in `.env` (for example `TZ=Europe/Berlin`).
4. Build and start:
   ```bash
   TEALEAVES_COMMIT=$(git rev-parse HEAD) docker compose build   # records the commit on every analysis run;
                                                                 # first build downloads PyTorch for CUDA 12.8, about 3 GB
   docker compose --profile ollama up -d   # add --profile obs for a VictoriaMetrics and Grafana of its own
   docker compose exec ollama ollama pull qwen2.5:14b
   docker compose exec ollama ollama pull qwen3:14b
   docker compose exec ollama ollama pull bge-m3
   ```
   With your own model server instead, start without `--profile ollama` and skip the pulls (next section).
5. Your own VictoriaMetrics: the dashboards go back years, so it needs a long retention, for
   example `-retentionPeriod=100y`. Metrics older than the retention are dropped on import. The worker sends the
   rollups again only when they change, so after pointing tealeaves at a new or emptied VictoriaMetrics, run
   `docker compose exec worker python -m tealeaves push-metrics` once to send them all.
6. Your own Grafana:
   - Install the Business Charts plugin: `grafana cli plugins install volkovlabs-echarts-panel`
     (or `GF_INSTALL_PLUGINS=volkovlabs-echarts-panel` on the container). It draws the radar and
     calendar panels; everything else is built in.
   - Copy `grafana/provisioning/datasources/tealeaves.yaml` and `grafana/provisioning/dashboards/tealeaves.yaml`
     into Grafana's provisioning folders, and `grafana/dashboards/*.json` into the folder the second
     file names (`/var/lib/grafana/dashboards/tealeaves`).
   - Give Grafana these environment variables: `TEALEAVES_VM_URL` (your VictoriaMetrics URL) and
     `TEALEAVES_PG_HOST` (`127.0.0.1:5433` if Grafana runs on the host; if Grafana runs in another
     container, publish Postgres on the server's LAN IP in `docker-compose.yml` and use that).
   - Mount `secrets/grafana_db_password` at `/run/secrets/tealeaves/grafana_db_password`, or replace
     the `$__file{...}` line with the password. Grafana logs in as `grafana_ro`, which reads only
     the views in schema `grafana`: numbers, counts, dates, labels and people's names, no text from the chats.
7. Open `http://<server>:8080` (only on the server itself by default; set `API_BIND=0.0.0.0` in a `.env`
   file, ideally behind your HTTPS reverse proxy, to reach it from elsewhere) and sign in as `admin` with the
   password in `secrets/admin_password`. [Signing in](#signing-in) has single sign-on and the rest.
8. Nightly backups: make an age key pair on another computer, keep the private key off the server, and put the
   public key in `secrets/backup_age_recipient` ([backups](../docs/backups.md) has the commands and the restore
   drill). Until then each night is recorded as failed and the Status page says so.

## Signing in

Every page needs a session; only the sign-in page, the static files and the health check are open. Sessions
last `auth.session_days` (7) without use and are renewed while you use them, but never longer than
`auth.session_max_days` (30) after signing in, so the sign-in provider checks the account and its groups again.
Turning single sign-on off ends its sessions. A page left open after its session ends stops refreshing and says
so, with a link back to it after signing in again.

- **The built-in admin** (`admin`) signs in with the password in `secrets/admin_password` (at least 12
  characters). Nobody types a password into a setup page, and none is stored in the database. Five wrong tries
  for a username, or twenty from one address, in 15 minutes make it wait until the oldest try is 15 minutes old.
- **Single sign-on, with any OpenID Connect provider:** in the provider, make a client for tealeaves
  (confidential or public, the redirect URI that Settings, Account, Sign-in shows, scopes `openid profile
  email`). Then fill in the issuer URL, client ID, client secret (left empty for a public client) and the allowed
  group or user in Settings, Account, Sign-in, and run Test sign-in. The client secret is stored encrypted with
  `secrets/session.key`; a `secrets/oidc_client_secret` file, if present, is used instead. The sign-in uses the
  authorization code flow with PKCE, and the ID token's signature, issuer, audience, expiry and nonce are checked.
  A public client needs a provider signing key (RS256 or ES256), since HS256 tokens are checked with the secret.
- **Or from the deploy config (#190):** set `TEALEAVES_OIDC_ISSUER` and `TEALEAVES_OIDC_CLIENT_ID` on the API
  container (or `auth.oidc` in `config.yaml`; the environment wins), plus `TEALEAVES_OIDC_CLIENT_SECRET_FILE` for a
  confidential client. Settings, Account, Sign-in then shows the setup read-only. With `TEALEAVES_OIDC_ADMIN_GROUPS` and/or
  `TEALEAVES_OIDC_USER_GROUPS` (comma-separated), the ID token's `groups` claim (`TEALEAVES_OIDC_GROUPS_CLAIM`)
  decides access at every sign-in: admin, user (reads every page but the admin ones, changes nothing) or turned
  away. Removing someone from a group takes effect at their next sign-in. `TEALEAVES_OIDC_PROVIDER_NAME` names
  the sign-in button (default: Sign in with SSO).
- **New single sign-on accounts wait** (without admin or user groups). The first sign-in of an allowed user makes an account that sees only a
  waiting page, until an admin chooses Make admin in Settings, Account, Sign-in, Accounts (or Turn away).
- **Then turn the built-in admin off** in Settings, Account, Sign-in. That's allowed only while a single sign-on account is an
  admin, so you can't lock yourself out.

From the server, when no admin can sign in:

```bash
docker compose exec api python -m tealeaves auth accounts          # every account and its access
docker compose exec api python -m tealeaves auth make-admin NAME   # let an account in (a username or id)
docker compose exec api python -m tealeaves auth turn-away NAME
docker compose exec api python -m tealeaves auth admin on          # bring the built-in admin back
```

Sign out ends the session in tealeaves only; the provider's own session stays, so signing in with single sign-on
comes straight back in. Connected apps (MCP) keep their own tokens and don't sign in.

Every response also carries a Content-Security-Policy (scripts only from `/static`, no framing, forms post only
to tealeaves, plus the provider on Settings, Account, Sign-in for Test sign-in), `X-Content-Type-Options: nosniff` and
`Referrer-Policy: same-origin`. The Telegram login steps have their own limit: three phone numbers (each makes
Telegram send a code) and eight codes or two-step passwords in 15 minutes.

Behind a forward-auth proxy you can still refuse requests that skip it: set `API_TRUSTED_PROXIES` (the
addresses the proxy connects from) and `API_AUTH_HEADER` (the header it sets once someone has signed in) in
`.env`. Anything else then gets 403. The header without the addresses is refused at start, since anything on the
LAN could send it.

Password tries are limited per username and per address: 5 wrong tries for a username, or 20 from one address,
in 15 minutes. Behind a reverse proxy every request comes from the proxy's address, so set `API_TRUSTED_PROXIES`
even without forward auth (it then also refuses requests that skip the proxy): the limit counts the client's
address, which the proxy passes in `X-Forwarded-For`, and one client's wrong tries don't lock everyone out. The MCP server limits wrong or missing
tokens the same way, 20 from one address in 15 minutes; set `MCP_TRUSTED_PROXIES` to the proxy's addresses for
it.

## Your own model server

The bundled Ollama is optional. If you already run llama.cpp's `llama-server`, vLLM or any other
server with an OpenAI-compatible API, the app can use it: the worker only ever talks to LiteLLM,
and LiteLLM can route to any such server.

1. Copy `litellm/config.openai-compatible.yaml` (or edit it in place): set `api_base` to your
   server, ending in `/v1`, and each `model` to an id your server lists at `/v1/models`. Keep the
   aliases (`local-reader`, `local-reader-alt`, `local-embed`).
   - Reader models need at least 16384 tokens of context, set on your server.
   - The embedding model must give 1024-dimension vectors (bge-m3 does) and be served with
     embeddings on (`--embeddings` for llama-server).
2. If your server needs a key, put it in `secrets/model_server_api_key`.
3. In `.env`, next to `docker-compose.yml`: `LITELLM_CONFIG=./litellm/config.openai-compatible.yaml`.
4. In `config/config.yaml`, so each LLM run records which models the server had:
   ```yaml
   llm:
     model_server:
       kind: openai
       url: http://192.168.1.20:8080   # with or without /v1
   ```
   What gets recorded depends on what the server lists. llama-server in router mode gives each
   preset's settings, and runs keep the ones that pick the weights and shape the output (`hf-repo`,
   `hf-file` or `model`, `ctx-size`, KV cache types, `reasoning-budget`, chat template), never the
   rest of the preset. A single-model llama-server gives size, parameter count and quantisation.
   Other servers may give only the model id.
5. `docker compose up -d`, without `--profile ollama`.

Every LLM run also records LiteLLM's alias-to-model routes, since a LiteLLM config of your own is
not covered by the recorded git commit.

## Import your history

1. In Telegram Desktop: Settings, Advanced, Export Telegram data. Tick personal chats, private
   groups and "Account information", untick media (photos, videos, files) to keep it small,
   choose **Machine-readable JSON**, and set the date range to all time.
2. Upload `result.json`, or the export's `.zip`, on the Import page, or copy
   the file, the zip or the export folder to `data/inbox/`. The importer picks it up within a
   minute. From a zip it takes only the chat data (`result.json` or the `messages*.html` pages),
   never the media, and at most `import.max_extract_bytes` of it (2 GiB). Importing the same
   export again does nothing; a newer export only adds new and edited messages.

   HTML exports (Export chat history, format HTML) work too, with less detail: they have the
   real message ids but no ids for chats or people, only names. So an HTML import doesn't merge
   with a JSON export or the API pull of the same chat, and edits aren't recorded. In a one-to-one
   chat the app works out which name is yours; for group chats, put your display name in
   `me.names` on the settings page.
3. On the People page, select the 10 to 20 people you want tracked and press Track (you are always tracked as Self).
   A selection stays while you page, search and filter. Keep out leaves people out of every analysis, and Merge joins
   two or more copies of the same person into one, after a page that says what goes and what stays.
   Open a name to read their profile once the worker has summarised your conversations, and add the
   nicknames people use for each other there; the anonymiser uses them.
4. On the Chats page, confirm or keep out groups close to the size limit (default 50 members;
   bigger groups, channels and bots are skipped).
5. The worker builds sessions, sentiment and stats, then queues local summaries, open loops,
   topics, labels and your Self profile. Progress shows on the home page and the Pipeline dashboard.
   Labels need about 2,000 words from a person before they are made.

## Check the anonymiser before you trust it

```bash
docker compose exec worker python -m tealeaves anonymiser-eval
```
It runs the built-in test set (20 lines, 26 identifying strings) with the local LLM sweep on and
prints the share caught. The set is written with Singapore's patterns in mind, so it runs with `sg` added to
`anonymiser.regions`; a file of your own runs with your regions as they are. The result also shows on the
Pipeline dashboard. A string counts as caught only if neither it nor any word of it of three or more characters is left, in any case. Write your own test file
in the same format (`tests/anonymiser_testset.jsonl`) with real-looking lines from your chats to
get an honest number; keep that file on the server. The Privacy checks page shows exactly what a line
would look like after pseudonymising.

## Train the name-detection model

Most chats are typed in lower case, and the word lists and Presidio miss most names written that way. The
name-detection model learns what a name looks like in your own chats: your contacts' names, nicknames and usernames
in your messages are its examples, so nothing is labelled by hand. Everything runs on the server, and only counts
are printed.

1. Measure the baseline first, GLiNER, an off-the-shelf model (downloaded once into the models volume):
   ```bash
   docker compose --profile train run --rm names-job anonymiser-eval --archive --name-model gliner
   ```
   It prints how many of your contacts' names it finds, treated as unknown names: on its own, with the other
   passes, written in lower case, and how many ordinary English words it replaces in random messages.
2. Train once:
   ```bash
   docker compose --profile train run --rm names-job
   ```
   It holds 20% of your contacts out, trains on messages that name the others (fine-tuning XLM-R base on the GPU),
   prints how many names of the held-out people it finds, and writes the weights once to
   `/models/names/v1` in the models volume. It runs in a container of its own with its own memory limit
   (`NAMES_JOB_MEMORY`, 10 GB by default), not in the worker. Once the data is built (before it, with
   `--flag-with-gliner`, as GLiNER flags on the GPU) it waits until no job is waiting for the GPU, then holds the
   GPU queue while it trains and measures, so the worker starts no GPU job meanwhile (questions included); Status
   and Ask say so while it does. Stopping the job (`docker stop`) lets go of the GPU and leaves no half-written
   weights. If it is killed instead, for example when it runs out of memory, the hold runs out by itself three hours
   after its last epoch, and the next run clears what was left. One job holds the GPU at a time: another that needs
   it waits for the hold to end, or stops with `--no-wait`.
   Running it again stops, as the weights are written once; `--replace` trains again and replaces them, and keeps the
   ones from before until the new ones are in place. Only one run at a time writes to a folder: a second one stops.
   Names that aren't your contacts' are not taught as "not a name": words that Presidio or the capitalised-word
   pass read as a name are left out of training, and so are training messages without a contact's name in which
   they find one (the held-out messages keep them, so the count of ordinary words replaced stays honest).
   `--flag-with-gliner` adds GLiNER's finds to those; it runs on the training device and is let go before
   training starts.

   On a small archive, the people held out may be mentioned fewer than the 100 times the privacy gate needs. Train
   in groups there:
   ```bash
   docker compose --profile train run --rm names-job names-train --groups
   ```
   It splits the people your messages name into 5 groups (`--groups N` for another number), trains one model without
   each group, and then trains the model that is served on everyone. That is 6 training runs instead of 1, so it
   takes about 6 times as long, with the GPU queue held throughout. The messages of each group then go through every
   pass, the extra check by your own model included, and the counts are added up. The run stops before training if
   the extra check is off, your model isn't answering, or your chats name people fewer times than
   `anonymiser.gate.min_mentions` (100). The models trained only to measure are never written to
   disk. Restart the names service afterwards. The figure can't be measured again on its own: after 30 days, or a
   change to the threshold, Presidio, the regions or your own model, train again with `--replace --groups`. `docs/privacy.md` has
   the details.
3. Compare it with the baseline:
   ```bash
   docker compose --profile train run --rm names-job anonymiser-eval --archive --name-model trained
   ```
   With `device: cuda` in `anonymiser.name_model`, this holds the GPU queue in the same way while it reads.
4. Start the names service with the model you choose, and turn it on in `config/config.yaml`:
   ```yaml
   anonymiser:
     name_model:
       enabled: true
       kind: trained        # or gliner
   ```
   ```bash
   docker compose --profile names up -d names
   docker compose restart worker api mcp
   ```
   The service runs on the CPU and reads the models volume read-only. While it is on and the service doesn't
   answer, MCP answers and the reviewing model's label tasks are refused rather than sent without it.
5. Measure again with everything on (`anonymiser-eval --archive`, with the extra check and the service). The reviewing
   model's label tasks go out only once that measurement catches `anonymiser.gate.min_recall` of the names (95% by
   default; set it from the baseline in step 1), the name model and the extra check answer, and your own model is
   on this network. For a trained model only the names its training left out count; one trained with `--groups`
   was measured while it was trained and needs no measurement here. Measure again after you retrain, switch models
   or change the threshold, Presidio, the regions or your own model: a measurement of another model or of other
   settings doesn't count. After
   wiping the database, train again with `--replace` or switch to GLiNER, and restart the names service: weights
   trained on another archive, or before the archive was recorded with them, keep the label tasks waiting. The
   Privacy checks page lists each one.

## Faster mood scoring

```bash
docker compose exec worker python -m tealeaves sentiment-check -n 2000
```
Scores 2,000 messages (spread across English, Singlish and Chinese) with the mood model at full and at half
precision, without storing anything, and says whether half precision keeps at least 99.5% of the labels and
every person's mean score within 0.01, with messages per second for each. If it passes, set
`analysis.classifier.half_precision: true` in `config.yaml`, `docker compose restart worker`, and run
`tealeaves rescore` to score every message again and count again. Messages are always
scored shortest first, so each batch pads less.

## Two model jobs at once

Run the reader on llama-server with `--parallel 2` (continuous batching is on by default), which splits the
context between the two slots, so give it twice the `--ctx-size` to keep each request's window. Then:
```bash
docker compose exec worker python -m tealeaves slots-check -n 20
```
It summarises the same 20 conversations one at a time and two at once at temperature 0, stores nothing, and
says whether the answers are identical, how much faster two at once are, and the GPU memory in use. If they
are identical, set `analysis.model_slots: 2` in `config.yaml` and `docker compose restart worker`. For the
bundled Ollama, also set `OLLAMA_NUM_PARALLEL=2`.

## Choose the local model (decision 4)

```bash
docker compose exec worker python -m tealeaves model-bakeoff -n 20 --model-a local-reader --model-b local-reader-alt
```
Summarises the same 20 conversations (spread across English, Singlish and Chinese where the archive has
them) with both models and puts the pairs on the Checks page as a blind model comparison: you judge each
pair without knowing which model wrote which, and see the result once every pair is judged.

Label 50 conversations on the same page first: the bake-off also runs both models on every conversation
you labelled and prints how closely each one's counts (follow-up questions, personal sharing) and
disagreement match yours. The model is picked by that agreement, and the blind comparison only breaks a
tie. It also prints seconds per summary and how many answers weren't valid. Nothing is written to a file.
Change the `local-reader` line in `litellm/config.yaml` to the winner and `docker compose restart litellm`.

Your labels for 200 messages score the mood model the same way: the Checks page shows how often it gives
your label, per language. Every regression check (`tealeaves regression`) shows both sides' agreement with
your labelled conversations.

## Export a run

Pin a run on Status or its page, then press Export there, or run `tealeaves export-run N` in the app
container. The run's figures and results go to Parquet files in `./data/runs/<day it started>-run-N/`
(`exports.runs_dir` in the config): `rollups.parquet`, `findings.parquet` (who and what each result is
about, the model and prompt version), `finding_values.parquet` (one row per number, true or false
answer, or label from a fixed list in a result) and `manifest.json` (the run, each file's rows and
SHA-256, and how many values were left out). Message text, quotes, evidence references, topic names
and anything else a model wrote in its own words are never written. Exporting again replaces the files.

## Findings

Before you look at a run's numbers, open Findings in the menu and write the question, what you
expect to find and the run it is about. Add what you found once you have looked. The question and the
expectation can't be changed after they are saved, so each entry shows what was expected before the data
was opened. Entries are kept in the database, so they are backed up with the rest; the dashboards' role
can't read them.

## Report notebooks

`tealeaves/notebooks/` holds the first reports (#9): `agreement` (the local model against the reviewing model for each
metric a model makes, from the check status) and `stability` (each metric against its own earlier and later
halves, and trait ratings and topics across repeat passes, from the regression checks). They are
percent-format scripts, so they open as notebooks in Jupyter or VS Code, and they also run as modules:

    docker compose exec api python -m tealeaves.notebooks.agreement
    docker compose exec api python -m tealeaves.notebooks.stability

Each one connects only as `grafana_ro`, the dashboards' role, which reads only the views in schema `grafana`,
and refuses any other connection. It prints a Markdown report that names the run it is
about. From another machine, set `TEALEAVES_RO_URL` to the role's address. Write the question and what you
expect on the Findings page before you run one, and add what you found there afterwards.

## Sending work to an outside model (off by default)

Every job runs locally until you change its route on the Settings page. To use an outside model for a job:
point the `outside-reader` alias in `litellm/config.yaml` at any model LiteLLM supports, put that provider's API
key in `secrets/outside_model_api_key` (the shipped file reads it as `OUTSIDE_MODEL_API_KEY`;
`tools/make_secrets.sh` copies an older `secrets/anthropic_api_key` into it once), `docker compose restart
litellm`, then set the route. With the default "per job type" preview, the first payload of each job type waits on the
Requests page; approving the type lets the rest of that type through until you revoke it. Every
payload that leaves is listed on the Requests page. Results come back with the pseudonyms swapped
back to names on the server.

## Connect an AI client through MCP

The MCP endpoint is `http://<server>:8081/mcp` (streamable HTTP). Make a token for each app on
the Apps page: it shows the value once, keeps only a hash, and lets you limit the token to some tools,
rotate it (the old value works for 10 more minutes) or revoke it. Send it as `Authorization: Bearer <token>`.
The token in `secrets/mcp_token`, if present, still works as "the server token", with the read tools it had
before newer ones came (newer tools go only to tokens made on the page with them ticked); once every app
uses a token made on the page, remove that file and restart the MCP server.

To reach the server from elsewhere, set `MCP_BIND` and `MCP_ALLOWED_HOSTS` (for example
`tealeaves-mcp.example.home:443`) in `.env`, put it behind your reverse proxy, and set `mcp.public_url` in
config.yaml so the Apps page shows that address. Set `mcp.internal_url` (for example
`http://mcp:8081`) too, and the Apps page asks the server's `/healthz` each time it opens, instead of going by
the note the server writes every 5 minutes. Everything it returns uses pseudonyms, for every
token. Each call is recorded on the Apps page with its token, and what it returned is listed on
the Requests page. Clients that add servers from a terminal take the same three things: the name `tealeaves`, the address
and the `Authorization` header.

## Optional: pull straight from Telegram

Instead of exporting by hand, tealeaves can read your chats through Telegram's own API, logged in as
you. Off until you log in:
1. Create an app at my.telegram.org (any name, platform "Other") and save its api_id and api_hash in
   `secrets/telegram_api_id` and `secrets/telegram_api_hash` (the setup script made them empty), then restart
   the api and importer.
2. Open **Import**, enter your phone number, then the code Telegram sends to your app, then
   your two-step verification password if you have one (it goes straight to Telegram, never stored).
   The login is stored in the database, encrypted with `secrets/session.key`, and shows in Telegram
   under Settings › Devices. "Disconnect" ends it there too. (`python -m tealeaves telegram-login` does
   the same from a terminal.)
3. "Get my chat list", then switch on each chat to pull on **Chats**; a switch saves as you press it. Select several to
   pull them, stop pulling them or keep them out (their messages stay stored but out of analysis, and no import adds to
   them); a chat's own page has Keep out too. A chat that is new on Telegram is pulled, asked about
   first or left alone, as you choose there. Channels, bots, Saved Messages and groups over the size limit are always
   skipped.
4. "Pull now" starts a pull within a minute; tick "Pull every night" for the 03:00 run. Each pull
   fetches messages newer than the last one stored and rechecks the last 7 days for edits. Messages
   are only read, never sent or marked as read.
5. Each pull also fetches the profile pictures of the people you track, and your own, when they have
   changed. They stay on the server and show beside the names; Settings, Importing turns them off.
   They are kept in the database, or, with `storage.photos: s3` in config.yaml, encrypted in an
   S3-compatible bucket (keys in `secrets/s3_access_key` and `secrets/s3_secret_key`; `docs/privacy.md`).

## Forgetting someone

A person's profile page (People, then their name), Forget: blanks their message text, deletes their profile picture, scores, results,
pseudonyms and metrics, and excludes them from future imports. It cannot be undone.

## Tested before handover, and what was not

Tested in a sandbox without a GPU, on a synthetic export (`python -m tealeaves synth`:
12 people, 18 chats, 14,149 messages over 2 years, with fake phone numbers, NRICs and addresses):

- Import, file and message de-duplication, edits from a later export, group-size filter and
  the size confirmation, skipping channels, bots and saved messages.
- Sessions, lexicon sentiment, all stats and rollups, metrics push to VictoriaMetrics.
- Local LLM jobs through LiteLLM (summaries, open loops, topics, labels, Self profile,
  embeddings) against a stand-in for Ollama that returns fixed JSON.
- The outside model path against a stand-in model: jobs held for approval with nothing sent,
  approve-type releasing the rest, and no real names, phones, NRICs or addresses in what arrived.
- Anonymiser test set: 100% caught after adding nicknames (88% before), with and without Presidio.
- MCP: token required, five tools, pseudonymised answers, calls logged.
- All 49 Grafana panel queries run without errors and return data where data exists.
- `docker compose config`, and the base image build and run (importer, api, Presidio, spaCy).

Not tested here, only on your server:
- The GPU image (PyTorch cu128), the XLM-T sentiment model, and Ollama with real models,
  so summary quality, labels and the LLM sweep's recall are unknown until you run them.
- The full `docker compose up` stack, the LiteLLM container image and the NVIDIA runtime.
- The radar and calendar panels (the plugin could not be installed here; their queries ran).
- The Telegram API pull and login against real Telegram (no Telegram account was used; the web
  login was tested end to end with a stand-in for Telegram).

## Development

```bash
python -m venv .venv && . .venv/bin/activate && pip install -e ".[test]"
python tools/build_dashboards.py         # regenerate grafana/dashboards/*.json
python -m tealeaves synth --out /tmp/synth.json
```

The images and CI install the packages pinned, with hashes, in `requirements/image.txt` and
`requirements/test.txt`. The images also install the spaCy models in `models.txt`, and the GPU image the packages in
`torch.txt` and `gpu.txt`. After changing a dependency in `pyproject.toml`, run `bash tools/lock.sh` and commit
`requirements/` with it; CI fails if the lock files don't match. `bash tools/lock.sh --upgrade` moves every pin
to the newest version `pyproject.toml` allows; PyTorch's own version is in `requirements/torch.in`. Without Python 3.12 it resolves inside `python:3.12-slim` with Docker.

### Tests

Many tests need a database: Postgres 19 with pgvector, the same image and settings CI uses. The tests empty
every table in it, so give them a throwaway container, never the one with your chats:

```bash
docker run -d --name tealeaves-test -p 5432:5432 \
  -e POSTGRES_USER=tealeaves -e POSTGRES_PASSWORD=tealeaves -e POSTGRES_DB=tealeaves \
  pgvector/pgvector:1.0.0-pg19
export DATABASE_URL=postgresql://tealeaves:tealeaves@localhost:5432/tealeaves
python -m pytest tests -ra --cov --cov-report=term   # what CI runs; fails below 90% coverage
```

Without `DATABASE_URL` the database tests skip themselves: the run still passes, but it tests less and reports
lower coverage than CI. CI uses Python 3.12, the Dockerfile's version.

Screenshots of every page on the demo seed (invented people only), at 1280px and 390px wide, as the Screenshots
workflow takes them for each pull request. They also empty the database:

```bash
pip install -e ".[e2e]" && python -m playwright install --with-deps chromium
python -m e2e.screenshots --out screenshots
```

The same workflow then checks every page for contrast, names for tables and controls, use by keyboard alone, and
nothing wider than the screen from 320px up. It runs the rules of [axe-core](https://github.com/dequelabs/axe-core)
in the browser, so it needs that package's script:

```bash
npm pack axe-core@4.14.1 && tar -xzf axe-core-4.14.1.tgz package/axe.min.js
python -m e2e.accessibility --axe package/axe.min.js --only people chats   # leave out --only for every page
```

`tests/fake_ollama.py` is a stand-in for Ollama used by the end-to-end test (start the stack
with `--profile ollama`, or point LiteLLM at the stand-in).
