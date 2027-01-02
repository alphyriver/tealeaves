# Threat model

What tealeaves protects, from whom, how, and what it leaves to you. [What leaves your server](privacy.md) lists what can leave it; this page is about everyone who might try to get at the data. It holds for the released `docker-compose.yml` ([installing](../install/install.md)) and for `app/docker-compose.yml`, and was written for the 0.11.0 security review (#22).

## What there is to protect

| Asset | Where it lives | Who needs it |
|---|---|---|
| Message text, and the summaries, topics, follow-ups and quotes made from it | Postgres | worker, api, mcp (pseudonymised) |
| The index of the words in your messages | Postgres; not in the nightly backups | worker |
| The index of your messages by meaning, made from real names | Postgres; not in the nightly backups | api, worker, and the search model on your network |
| The last 10 searches of each account | Postgres; not in the nightly backups | api |
| A search that waits for the search model, for a minute at most | Postgres; not in the nightly backups. The dashboards' role can see that there is one, and not what it says | api, worker, and the search model on your network |
| Follow-ups you saved, and the messages each links to | Postgres | worker, api, mcp (only what you decided) |
| Profile pictures | Postgres; or, with `storage.photos: s3`, an S3 bucket, each encrypted with a key of its own kept in Postgres | importer, api |
| Real names and identifiers behind the stand-ins | Postgres, encrypted with `pseudonym.key` | worker, importer, api, mcp |
| The ids of the people you forgot, and their names | Postgres, as hashes under a key made from `pseudonym.key` | importer, api, worker, mcp |
| The Telegram login (a session gives full access to the account) | Postgres, encrypted with `session.key` | importer, api |
| The address of the reminder's notification service (often a password in itself) | Postgres, encrypted with `session.key` | importer, api |
| The outside model's key, if an admin added it in Settings | Postgres, encrypted with `sealing.key`, which opens nothing else | api, worker |
| The single sign-on client secret | Postgres, encrypted with `session.key`, or `OIDC_CLIENT_SECRET` in `.env` | api |
| Sign-in sessions and MCP tokens | Postgres, as SHA-256 hashes only | api, mcp |
| Secret files: database passwords, keys, the admin password, model API keys | With `docker-compose.yml`, the `keys` volume, and the ones you set also in `.env` or your deploy tool; with `app/docker-compose.yml`, `app/secrets/`. One file each, group 10001, mode 640 | only the services that read each one |
| Backups | `backups/`, or `BACKUP_DIR`, encrypted with age to a public key | you, with the private key, off the server |

## Who might try

- **Someone else on your network.** They can reach any port the containers publish. They have no account.
- **A signed-in user who isn't an admin.** The user role reads pages and changes nothing but how many rows its own lists show.
- **An AI client with an MCP token.** A token lists and calls only the tools in its scope.
- **A Grafana user** who can query the tealeaves data source in Explore.
- **The outside model provider**, if you route a job to it or give a token the reviewing model's check tools.
- **Whoever reads the container logs**, such as a log shipper or a shared log server.
- **A compromised dependency or a bug in one service.** It gets what that container can read.
- **Someone with root on the server.** Out of scope: they can read every secret file and the database. Encrypt the disk, keep the server patched, and keep the backup key off it.

## Boundaries and what guards them

### The web app (port 8080)

- **Exposure.** It listens on 127.0.0.1 until you set `API_BIND`. Put it behind an HTTPS [reverse proxy](../guides/reverse-proxy.md) before you open it to the network.
- **Sign-in.** Every page needs a session: either the built-in admin (`ADMIN_PASSWORD`) or single sign-on with an allowed group or user.
    - The session token is random, sent in an `HttpOnly`, `SameSite=Lax` cookie (also `Secure` over HTTPS), and stored only as its hash.
    - Password tries are limited to 5 a username and 20 an address in 15 minutes. Behind a proxy, `API_TRUSTED_PROXIES` makes the address the client's, not the proxy's (#211).
- **Requests that skip the proxy.** With `API_TRUSTED_PROXIES` and `API_AUTH_HEADER` set, anything that didn't come through the proxy gets 403 (`api/guard.py`).
- **Every response:**
    - a Content-Security-Policy (scripts only from `/static`, no framing);
    - `X-Content-Type-Options: nosniff` and `Referrer-Policy: same-origin`.
- **Forms:** they post only to tealeaves. A redirect after sign-in stays on the site.
- **User role:** pages that change anything are admin only.

### The MCP server (port 8081)

- **Exposure.** It listens on 127.0.0.1 until you set `MCP_BIND`. With `MCP_ALLOWED_HOSTS` set, other `Host` headers are refused (DNS rebinding).
- **Tokens.** Each token is 256 random bits, stored as its hash and compared in constant time. A token lists and calls only the tools in its scope.
- **Limits:**
    - each token has a rate limit;
    - each address may present 20 wrong or missing tokens in 15 minutes, then waits (#211);
    - `MCP_TRUSTED_PROXIES` makes that address the client's behind a proxy.
- **Records.** Every call is recorded with its token, refused and failed calls too. Its record has stand-ins, small numbers and fixed words, and of any other text only the length. The log has no text that an app sent.
- **Searches.** An app's search compares with summaries that have stand-ins, and its answer rests on that text alone. What is left to you: what the summaries say, and a name that every check missed ([details](name-checks.md#what-a-connected-apps-search-compares-with)). Give a token "Summaries and search" only to an app that you trust with them.
- **What it sends:** the names and identifiers the app finds become stand-ins, and every response is written to the outbound log.

### Grafana

- **Database role.** Grafana logs in as `grafana_ro`, which reads only the views in schema `grafana` (#210): numbers, counts, dates, labels from fixed lists, people's display names, and the name of the app's time zone. It can't read message text, the index of its words, the index by meaning, searches, summaries, topic names, follow-ups' text, quotes, notes, error text, any other setting, pseudonyms, profile pictures or the sign-in tables.
- **New tables.** A new table stays out of Grafana until a migration adds a view for it, and a test fails on any text column not on a short named list.
- **Who sees it.** Anyone who can open the dashboards sees people's names. Put Grafana behind your sign-in, or in a Grafana organization only you can open.

### Postgres (port 5433)

- **Exposure.** Published on 127.0.0.1 only, for a Grafana on the host.
- **Roles.** The app's role owns the tables. `grafana_ro` is as above.

### S3, if you keep profile pictures there

- **Off by default.** With `storage.photos` left at `database`, tealeaves never contacts S3.
- **What the bucket holds.** Each picture encrypted with a key of its own, which stays in Postgres, under a random name. Someone who can read the bucket gets encrypted blobs, their sizes and times, and nothing that says whose they are.
- **Keys.** Only the importer and the web app mount `s3_access_key` and `s3_secret_key`. Give that key access to this one bucket only.
- **Deleting.** Deleting a picture's row destroys its key, so the object is unreadable at once; the object's deletion is queued and tried until S3 confirms it ([more](../guides/pictures-in-s3.md)).

### The outside model

- **Off by default.** Nothing goes to an outside model unless you route a job type to it or give a token the check tools.
- **What goes out.** Payloads are pseudonymised, checked for names the app knows, and sent only while the privacy checks pass (#3). The first of each kind waits for your approval.
- **Raising the privacy level.** On My own decision, text also goes while the checks caught too few names or weren't measured (#595). On As written it goes with the real names, unchecked, but for those of people who were forgotten or kept out, where [a few can stay](how-names-are-replaced.md#as-written). Only an admin can switch to either, with the password or a new sign-in at the provider. Who is an admin, and which provider is asked, are an admin's to change. Switching a check off asks the same where it decides what leaves. A provider that doesn't say when its user signed in (`auth_time`) can't show that, so there it takes the built-in admin or `.env`. Whoever can change `.env` can set the level too, and the pages then say so.
- **Records.** The outbound log records each one by hash, with its kind, provider, size and time, and never the text.
- **A key from Settings (#8).** Only an admin adds or replaces one, with the password or a new sign-in, for Anthropic, OpenAI or another service. Pages show its last four characters to admins only. It is encrypted with a key file of its own, so the worker, which sends it, can open neither the Telegram login nor the sign-on secret. A key for Anthropic or OpenAI goes with each request to the model gateway, on a route that has no key of its own, and only through the same door as every request: a test checks that nothing else can use those routes. Changing the provider starts every approval anew, and a request made for one provider never goes to the other.
- **Another service's address (#8).** An admin types it, and it is encrypted together with the key, so neither can be swapped in the database. The worker asks the service itself, as the gateway would follow a redirect and look the name up again. It takes https alone, with the certificate checked against the name, and no switch turns that off. For every request the name is looked up once, and each address in the answer has to be public: not private, loopback, link-local, carrier-grade, multicast or reserved, and no IPv6 one with an IPv4 address inside. Then it connects to one of exactly those. It follows no redirect, reads no proxy, netrc or certificate setting from the environment, and limits the time and the size of an answer. Of an error only the kind and status are kept. Not stopped: a service that answers at your own public address, if your router leads that back home, and what the service does with what it gets.
- **The key in errors.** A provider can repeat a key in an error. The worker takes it out of an answer before reading it. The gateway is started by a file of ours that replaces every line of its log by the place, the kind of error and its status; only the lines about its start and the addresses asked for stay whole. The gateway tells the app that this is in place. The worker asks it right before each try with a key from Settings, and without that answer the key isn't sent and the request waits. That answer is the gateway's own word: whoever can put another program in its place can have it say the same, and reads what is sent.

### Container logs

- **Errors.** A failed job, import or request logs the exception's class and where it was raised, not its message, which can quote data (#212).
- **Addresses.** The name and password in an address, such as `http://user:password@host`, are taken out of every line the app's containers log and of a job's error (#479).
- **Names and searches.** No line has a person's name, a chat's title, an export's file name or what was searched for. A chat is named by its kind, an export by when it arrived, and the access log has each page's address without the part after the question mark (#585). A reverse proxy's own log can have [the whole address](../guides/reverse-proxy.md#what-the-proxys-log-can-hold).
- **Errors outside a request.** One that ends a task or a thread has its class and place, and Telegram's client logs warnings only, without the ids and data that would fill them (#585).
- **Model output.** A model's answer that fails its schema is logged by rule and place, not content (#63).
- **Model errors.** The gateway's and the model server's own error text can quote a prompt, so it is neither logged nor stored: only the kind of error, in the app's words, and the HTTP status (#568).
- **Where the full text goes.** Any other full error stays in the database, for signed-in users.

### Inside the containers

- **Secrets.** Each service mounts only the secret files it reads (#208). Keys in `.env` go to the one-off `keys` service alone, which has no network, writes those files and exits. Every app service reads `.env` for its settings, so the keys' names are emptied for them, and a test fails when a new one isn't (#369). No key is written to a log. The MCP server, the one other apps talk to, can't read the Telegram keys, `session.key`, `sealing.key`, the outside model's key or the admin password.
- **Privileges:**
    - the app images run as uid 10001, not root;
    - every container drops all Linux capabilities and can't gain privileges; Postgres adds back four it needs to own its data directory (#209);
    - the web app, the MCP server and the importer run on a read-only root filesystem.
- **Build checks.** CI audits dependencies, scans the images and the repository for secrets, and runs CodeQL on every pull request.

## What is left to you

- **The disk.** Encrypt it. The database holds message text in the clear, and the secret files sit beside it.
- **`.env`.** It holds the keys you set, so let only its owner read it (`chmod 600 .env`), and keep keys out of git ([how](../install/settings.md#keeping-the-install-in-git)).
- **Docker.** Anyone who may run Docker on the server, which includes everyone in its `docker` group and any tool given its socket, can read everything: every key, with `docker inspect` on the `keys` container or by opening the volume, and the whole database. Treat that access as root.
- **The backup key.** Keep the age private key off the server: anyone with it and a backup can read everything.
- **The proxy.** Set `API_TRUSTED_PROXIES` (and `MCP_TRUSTED_PROXIES`) to its addresses, or the limits count every client as one.
- **Grafana.** Decide who can open it: its users see people's names, and the counts and moods they have.
- **Stand-ins aren't anonymity.** The anonymiser misses some names; its recall on the test set is on the Pipeline dashboard. What it misses can reach an MCP client or the outside model. The checks and the approval step are there to catch it, not to guarantee it.
- **Sign-in redirects.** Single sign-on builds its redirect address from the request's host. This is safe because the provider accepts only the exact addresses you registered. Register only your real one.
- **Uploads.** Chat export uploads have no size limit. Only admins can upload.

## Rotating secrets

Replace the secret, then do what the table says:

- **With `app/docker-compose.yml`**, replace the file in `app/secrets/`, and keep group 10001 and mode 640. Then always restart the services that read it. Each file is mounted by itself, so a running service goes on reading the old one, and a leaked key keeps working.
- **With `docker-compose.yml`**, change its line in `.env` and run `docker compose up -d`. That covers `ADMIN_PASSWORD` and every key that comes from elsewhere, and nothing needs a restart. The ones tealeaves made on its first start are never replaced that way, because the database was set up with them. Write the new value where they are kept:

    ```bash
    printf '%s' 'the-new-value' | docker compose run --rm -T --entrypoint sh keys -c 'cat > /keys/grafana_db_password'
    ```

    This works for `grafana_db_password`, `grafana_admin_password`, `postgres_password`, `litellm_master_key`, `session.key`, `sealing.key` and `pseudonym.key`. Your shell keeps the line in its history, so remove it there. If `.env` has a line for the same key, change it too.

A new `ADMIN_PASSWORD` under 12 characters isn't used: the one from before still works, and `docker compose logs keys` says so.

For the ones made on the first start, a file the app reads at each use takes effect at once; one read at start needs that service restarted. Where the table names no restart, that is for `docker-compose.yml`.

| Secret | After replacing it |
|---|---|
| `admin_password` | Takes effect at the next sign-in; with `app/docker-compose.yml`, once `api` is restarted. Sessions already open stay open; end them with Sign out on other devices, under Settings, Account, Sign-in. |
| `grafana_db_password` | Restart `api`; it sets the role's password at start. Give Grafana the new one. |
| `grafana_admin_password` | Grafana reads it only when it sets up its own database. Change the password in Grafana, under your profile, and write the new one here too, so that the two agree. |
| `postgres_password` | Change the role's password in Postgres first (`ALTER ROLE`), then replace the file and restart every service that reads it. |
| `mcp_token` | Takes effect at the next call. With `app/docker-compose.yml`, restart `mcp` and `api`: the old token works until then. Tokens made on the Apps page rotate there instead; the old value works for 10 more minutes. |
| `litellm_master_key`, `model_server_api_key`, `outside_model_api_key`, and a model's own key, such as `llm_reader_api_key` | Restart `litellm`, then the services that read them. |
| `telegram_api_id`, `telegram_api_hash` | Restart `importer` and `api`; log in to Telegram again if Telegram ends the session. |
| `oidc_client_secret` | Replace it at the provider and here, or enter it again in Settings, Account, Sign-in. |
| `session.key` | The stored Telegram login, the stored single sign-on secret and the address of the reminder's service can't be read with a new key. Replace it only if it leaked, then log in to Telegram again and enter the client secret and that address again. |
| `sealing.key` | The outside model's key from Settings can't be read with a new key, and nothing is sent until you enter it again. |
| The outside model's key from Settings | Make a new one at the provider, enter it in Settings, Models, and end the old one there. |
| `pseudonym.key` | Don't, unless it leaked: the stand-ins' real values can't be read with a new key, so names can't be shown again until you re-import into a fresh database. If you forgot anyone, imports pause too, as nobody you forgot can be recognised with a new key ([when it is gone for good](#when-pseudonymkey-is-gone-for-good)), and nothing goes to an outside model or a connected app, as their names can't be looked for. Nor can anyone else be forgotten until the names saved with the old one are retired. |
| `backup_age_recipient` | The next backup uses the new public key. Keep the old private key for the backups made before. |
| `s3_access_key`, `s3_secret_key` | Make the new key at the S3 server and replace both here. They are read at each use, so no restart is needed; with `app/docker-compose.yml`, restart `api` and `importer`. Then remove the old key there. The pictures' own keys are in the database and don't change. |

### Putting an earlier pseudonym.key back

After a move or a restore without your copy of the key, tealeaves runs with a new `pseudonym.key`. The names it saved before
can't be read then. The Names found page, under Requests, says how many, and nothing goes to the reviewing model or a connected app
until they can. Nobody can be forgotten until then either. If you forgot anyone under the earlier key, imports pause as well, and
nothing that needs stand-ins leaves, as their names can't be looked for. Import and Privacy checks say so. If you have a copy of the earlier key, put it back:

1. Print the key in use now and keep it until everything works. What was saved with it since can't be read with the earlier
    one.

    ```bash
    docker compose exec api cat /run/secrets/tealeaves/pseudonym.key
    ```

2. Write the earlier key where the keys are kept, then restart the services that read it:

    ```bash
    printf '%s' 'the-earlier-key' | docker compose run --rm -T --entrypoint sh keys -c 'cat > /keys/pseudonym.key'
    docker compose restart api mcp worker importer
    ```

    Changing `PSEUDONYM_KEY` in `.env` isn't enough, because a key that was made is never replaced from there. If the line has a
    value, change it too, so that the two agree. With `app/docker-compose.yml`, replace the file `app/secrets/pseudonym.key`
    instead.

3. Open Names found again, and Import if imports were paused. If there is no message about the key on either, you are done; imports
    go on within a minute. If one says that no key works, write the key again: it wasn't copied whole.
4. If it says that finds can't be read, it counts what was saved with the newer key, which can't be read now, and nothing goes out until that is
    retired. Press **Retire the finds that can't be read** there. Those names are replaced in every text again once a check
    finds them.

### When pseudonym.key is gone for good

If you forgot anyone, imports stay paused without the key that their ids are kept under. When you have no copy of it anywhere, this
command on the server goes on without it:

```bash
docker compose exec api python -m tealeaves forgotten-key
```

It says how many people it is about, and asks you to type that the key is gone. After that:

- **Imports go on, without recognising those people.** An export or a pull that has their messages brings them back, with those messages.
    Telegram's list of chats on Import shows them again too.
- **Their names in other people's messages** are treated like a stranger's when text leaves. In small letters, one can stay.
- **You can forget them again** once the names that were saved with that key are retired on Names found.
- **A later training of the name model** can't leave their names out any more.
- **Nothing is deleted.** If the earlier key turns up, put it back as above, and they are recognised again. Whoever came back meanwhile
    stays, without anything new, until you forget them again. Imports then pause for anyone you forgot with the newer key, and the same
    command goes on without that one.

If there is no key at all that works, the command says so. Have a new one made first, after taking any value of `PSEUDONYM_KEY` out of `.env`:

```bash
docker compose run --rm -T --entrypoint sh keys -c 'rm -f /keys/pseudonym.key'
docker compose up -d
docker compose restart api mcp worker importer
```

With `app/docker-compose.yml`, delete `app/secrets/pseudonym.key`, run `sudo bash tools/make_secrets.sh` in `app/`, and restart the same services there.

There is no button for it, as it can't be undone once an import has brought someone back.
