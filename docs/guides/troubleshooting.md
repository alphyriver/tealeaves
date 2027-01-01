# Troubleshooting

What a message or a fault means, and what to do about it. Look for the words you see on the screen or in the log.

## Where to look

1. **The Status page.** It says what is paused, which jobs failed and why, how the last backup went, and which settings need a
    look.
2. **`docker compose ps -a`.** Every service should be running, except `keys`, which exits with 0 when it is done.
3. **The log of the service that has the problem:** `docker compose logs --tail 100 worker`. The others are `api` (the web
    app), `importer`, `mcp`, `litellm`, `ollama`, `postgres` and `backup`.

Before you share a log, read it through. tealeaves leaves names, chat titles, searches and messages out of its own logs, but
other programs' logs can hold addresses and host names, and a reverse proxy's log can hold
[names and searches](reverse-proxy.md#what-the-proxys-log-can-hold). Never attach a chat export to a bug report.

## Starting

**"unknown or invalid runtime name: nvidia".** The worker or Ollama asks for an NVIDIA GPU, and Docker has no `nvidia`
runtime. [Register it](../install/local-models.md#the-graphics-card), give them the card
[as a CDI device](#the-graphics-card-as-a-cdi-device) instead, or
[run without a GPU](../install/local-models.md#without-an-nvidia-gpu).

**Compose says the file isn't valid, or doesn't know `subpath` or `content`.** It is too old for the file. `docker compose
version` should say 2.30 or later. The older command `docker-compose`, with a hyphen, can't read it at all.

**"no matching manifest for linux/arm64".** The images are for amd64 (x86-64) machines only.

**"bind source path does not exist"** (`app/docker-compose.yml` only). A secret file is missing. Run
`sudo bash tools/make_secrets.sh` in `app/`: it adds the missing ones and keeps the rest.

**"port is already allocated".** Something else uses the port. Set `API_PUBLISH_PORT`, `MCP_PUBLISH_PORT` or
`POSTGRES_PUBLISH_PORT` in `.env` to a free one.

**Postgres stops and says it found Postgres 16 data.** The install comes from tealeaves 0.6.0 or older. It takes
[one step more](../install/postgres.md#coming-from-060-or-older); nothing is lost.

**The API stops with "API_AUTH_HEADER is set without API_TRUSTED_PROXIES".** Set the proxy's address too, or remove the
header ([why](reverse-proxy.md#if-the-proxy-signs-people-in)).

### The graphics card as a CDI device

The NVIDIA container toolkit can describe the card in a CDI spec, a file that Docker reads. Version 1.18 and later makes one
when it is installed. With it, `docker-compose.yml` doesn't need the `nvidia` runtime, and from Engine 28.2 Docker needs no
change and no restart. An older Engine needs `"features": {"cdi": true}` in `/etc/docker/daemon.json` and a restart first.

1. `nvidia-ctk cdi list` should list `nvidia.com/gpu=all`.
2. In `.env`, set the card, and Docker's ordinary runtime for both services:

    ```bash
    GPU=nvidia
    WORKER_RUNTIME=runc
    OLLAMA_RUNTIME=runc
    ```

3. Save this as `docker-compose.override.yml`, beside `docker-compose.yml`. Compose reads both, unless you name the files
    yourself with `-f` or `COMPOSE_FILE`: then add this one there too.

    ```yaml
    services:
      worker:
        devices: ["nvidia.com/gpu=all"]
      ollama:
        devices: ["nvidia.com/gpu=all"]
    ```

4. Run `docker compose up -d`. Then `docker compose exec worker nvidia-smi` should list the card.

Without that second file, `runc` means the processor. If you train the [name-detection model](name-model.md), add `names-job` to
it in the same way. With `app/docker-compose.yml`, `WORKER_RUNTIME` does nothing: put `runtime: runc` beside `devices` for
`worker` and `names-job` in the second file.

## Summaries and other model jobs

**Status says a model couldn't be downloaded.** It gives Ollama's reason. The disk may be full (the models need about
10 GB), the server can't reach the internet, or the name in `LLM_READER` or `LLM_EMBED` is mistyped. Only the jobs that need that
model wait. It is tried again every minute. Only the bundled Ollama downloads by itself:
on a model server of your own, load the models the `LLM_*` lines name there.

**"The model server doesn't have the language model"**, or the search model. The server in `LLM_API_BASE`, or in the model's own
address line, answers, but has no model of that name. On an Ollama, run the command that Status shows. On another server, compare the
name in `LLM_READER` or `LLM_EMBED` with what it lists at `/v1/models`. Only the jobs that need that model wait. One of them
tries every minute, and they carry on by themselves once it is there. A server that refuses a request in words the app
can't be sure about makes the job fail after three tries instead, and Status shows its answer.

**"No language model is set up."** That is right for an install with [counts only](../install/setups.md#counts-only). If you did
set one up, its lines don't reach the app: they go in the `.env` next to your compose file, without a `#` in front, and take
effect with `docker compose up -d`. If you started the bundled Ollama with `--profile ollama`, it hasn't answered yet, and the
app can't see that flag. Put `COMPOSE_PROFILES=ollama` in `.env` and run `docker compose up -d`: Status then says what it
waits for.

**"Summaries are paused: the model server isn't answering."** Nothing is lost, and they carry on by themselves once it
answers. Check that Ollama runs (it starts only with `ollama` in `COMPOSE_PROFILES`), or that the server in `LLM_API_BASE`, or in the model's
own address line such as `LLM_READER_API_BASE`, can be reached from a container. `127.0.0.1` there means the container itself: use the machine's own address. When the
models have servers of their own, the notice names the model whose server is down, and only the jobs that need it wait.

**A job fails after three slow tries.** The model took over 10 minutes for one answer, which happens to long conversations
[without a GPU](../install/local-models.md#without-an-nvidia-gpu). The timeout is under Settings, Server.

**Nothing is summarised.** Only the people you track get summaries, and Settings, Schedules can limit them to some hours of the
day.

**A person has no ratings.** They need about 2,000 words from that person (`analysis.label_min_words`).

## Importing

**"That file isn't a Telegram export."** Upload the `result.json`, the whole export folder as a `.zip`, or one
`messages.html`.

**The upload fails with 413, or stops after a minute.** The proxy refused it: see below.

**Some chats are missing.** Channels, bots, Saved Messages and groups over the size limit are skipped. On the Chats page, "See
what is left out" lists them.

**"Nothing is imported, because a setting can't be read."** The setting says which chats or messages stay out, so nothing comes
in while tealeaves can't tell what it means. Correct it as the page shows, and what waits is imported by itself
([settings](../install/settings.md#what-keeps-chats-and-messages-out)).

**The same person shows up twice.** One copy came from an HTML export, which has no ids for people. Merge them on the People
page.

## Behind a reverse proxy

The [reverse proxy guide](reverse-proxy.md) has an example for nginx, Caddy and Traefik.

| What you see | Why | What to do |
| --- | --- | --- |
| "Forbidden: open this page through the sign-in proxy." (403) on every page | The request didn't come from an address in `API_TRUSTED_PROXIES`, or the header in `API_AUTH_HEADER` is missing | `docker compose logs api` names the address it came from. If that is your proxy, [put it in](reverse-proxy.md#tell-tealeaves-about-the-proxy) |
| "Forbidden: this form was sent from another site." (403) on saving or signing in | The proxy doesn't pass on the `Host` header | In nginx, add `proxy_set_header Host $host;` |
| 413 on an upload | The proxy limits the size of a request | In nginx, raise `client_max_body_size` |
| An upload stops after about a minute | The proxy limits how long a request may take | In Traefik, raise `readTimeout` |
| Single sign-on returns to an `http://` address, or the provider refuses the redirect URI | tealeaves doesn't believe the proxy's headers yet | Set `API_TRUSTED_PROXIES`, then register the redirect URI that Settings, Account, Sign-in shows |
| Sign-in makes everyone wait after a few wrong passwords | Every client counts as the proxy's address | Set `API_TRUSTED_PROXIES` |
| An AI client gets 421, "Invalid Host header" | The host name isn't in `MCP_ALLOWED_HOSTS` | Add it as the client uses it, without `https://` |

## Backups

**Every backup is marked failed: "no age public key".** The backup service needs a public key to encrypt to:
[make one](backups.md#setting-it-up).

**"The public key is a post-quantum one".** The service can't use that kind. Make a new key with
`age-keygen -pq=false`.

**"pg_dump or age stopped".** `docker compose logs backup` has the reason. The disk that `BACKUP_DIR` is on may be full, or the
folder may not be writable for user 999.

**"Can't be written", "can't be made" or "couldn't be put in".** The backup service couldn't use the folder that the message
names. Check that the disk is there and not full, and that
user 999 can write to the folder and owns the `.lock` in it.

## Signing in

**The admin password is lost, or is refused.** `docker compose exec api cat /run/secrets/tealeaves/admin_password` prints the one
in use. To set another, change `ADMIN_PASSWORD` in `.env` (at least 12 characters) and run `docker compose up -d`.
`docker compose logs keys` says when the one you set is too short. Two setups keep it elsewhere:

- **With `app/docker-compose.yml`**, it is the file `app/secrets/admin_password`. Write another there, then run
    `docker compose restart api` in `app/`.
- **In the demo**, it is `tealeaves-demo`.

**No admin can sign in**, for example because single sign-on is broken and the built-in admin is off. From the server, bring the
built-in admin back:

```bash
docker compose exec api python -m tealeaves auth admin on
```

**A new single sign-on account only sees a waiting page.** An admin has to
[let it in](signing-in.md#single-sign-on).

## Requests and AI clients

**Requests wait although you approved them, or an AI client gets answers without summaries.** Not every privacy check passes.
Test the checks, on the Requests page, lists each one with what is missing. Most installs need the
[name-detection model](name-model.md).

**An AI client gets 401.** The token is wrong, was revoked or has expired. Make another on the Apps page.

**An AI client gets 429.** It asked too often in a minute (`mcp.rate_limit_per_minute`), or its address sent 20 wrong tokens and
has to wait up to 15 minutes. A token that was revoked or has expired gets 401 and doesn't count as a wrong one, so it doesn't
hold up the other apps at its address.

## Something else

Look through the [open issues on GitHub](https://github.com/kissahq/tealeaves/issues), or open one with the version from
`docker compose exec api python -c "import tealeaves; print(tealeaves.__version__)"` and what the log says.
