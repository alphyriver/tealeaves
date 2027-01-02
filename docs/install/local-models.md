# Local models

Where the models that read your chats can run, how to set that up, and what works without a graphics card.
[Testing and tuning models](tuning-models.md) says how to check them and make them faster.

Settings here are lines in `.env`; run `docker compose up -d` after changing one. An older install that uses
`app/docker-compose.yml` sets its model server [in LiteLLM's file](older-installs.md#a-model-server-of-your-own).

## What each model does

Most installs need two models, one that reads and one for search. The rest are optional or come with tealeaves. "Your
model server" below is where the first two run: the [bundled Ollama](#the-bundled-ollama), or
[a server of your own](#your-own-model-server).

| Model | What it does | Do you need it? | Where it runs |
| --- | --- | --- | --- |
| Reading model | Writes summaries, topics, follow-ups and ratings, and answers your questions | Yes, for anything beyond counts, mood and search | Your model server |
| Search model | Finds the conversations closest to a question, groups topics that mean the same, and indexes your messages by meaning | Yes, for Ask and search by meaning | Your model server |
| Mood model | Scores the mood of each message | Optional. It needs an NVIDIA GPU; [without one](#without-an-nvidia-gpu), a word list scores mood | In tealeaves |
| Name model | Finds names, so they can be replaced before anything leaves ([guide](../guides/name-model.md)) | Only to send text to an outside model or an AI client | In tealeaves, trained on your chats |

The app never names a model itself. It asks LiteLLM, the model gateway in the stack, for one of the names in brackets,
and the `LLM_*` lines in `.env` say which model that is. **Settings, Models** shows which model does each job, whether it
works, and the line that changes it.

## The bundled Ollama

Set `COMPOSE_PROFILES=ollama` in `.env`, leave the `LLM_*` lines out, and run `docker compose up -d`. The reading
model and the search model then download by themselves, about 10 GB. The search model doesn't while `analysis.embeddings` is off. Status shows how far they are. Summaries start once the reading
model is there, questions once both are, and search by meaning needs only the search model. If a download stops, the other goes on, and it is tried
again every minute and carries on from where it was.

For the search model alone, about 1 GB, add `LLM_READER=none`: [search without a graphics card](setups.md#search-without-a-graphics-card).

To use another model from Ollama's library, set `LLM_READER`, for example `LLM_READER=ollama_chat/qwen3:14b`, and run
`docker compose up -d`. It is downloaded the same way.

Ollama's cloud models, which run on its own servers, are off in the bundled one. To use one, set `OLLAMA_NO_CLOUD=0` in
`.env`, run `docker compose up -d`, and sign in with `docker compose exec ollama ollama signin`. The app counts a cloud
model as [outside your network](../reference/own-model-outside.md).

## The graphics card

`GPU=nvidia` in `.env` lets the bundled Ollama and the worker use an NVIDIA graphics card. They reach it through Docker's
`nvidia` runtime, which comes with the
[NVIDIA container toolkit](https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/latest/install-guide.html).

The worker's PyTorch needs a card from the GTX 16 or RTX 20 series or newer, and NVIDIA driver 580 or later. `nvidia-smi`
shows the driver's version.

To check the runtime, `docker info | grep -i runtimes` should list `nvidia`. If it doesn't, register it:

```bash
sudo nvidia-ctk runtime configure --runtime=docker && sudo systemctl restart docker
```

Then this should list the card:

```bash
docker run --rm --runtime=nvidia -e NVIDIA_VISIBLE_DEVICES=all nvidia/cuda:12.8.0-base-ubuntu24.04 nvidia-smi
```

## Your own model server

Any server with an OpenAI-compatible API works, such as llama.cpp's llama-server or vLLM, on this machine or another.
Leave `ollama` out of `COMPOSE_PROFILES` and set these in `.env`:

```bash
LLM_API_BASE=http://192.168.1.20:8080/v1
LLM_READER=openai/qwen2.5-14b-instruct
LLM_READER_ALT=openai/qwen3-14b
LLM_EMBED=openai/bge-m3
```

The three model lines, with the name the app asks the model gateway for:

- `LLM_READER`: the reading model (`local-reader`).
- `LLM_READER_ALT`: the second reading model (`local-reader-alt`), for [comparing two](tuning-models.md#compare-two-models).
- `LLM_EMBED`: the search model (`local-embed`), an embedding model.

What they need:

- `LLM_API_BASE` ends in `/v1`. After `openai/`, each model is an id your server lists at `/v1/models`.
- The readers need at least 16,384 tokens of context, set on your server.
- The embedding model must give 1024-dimension vectors, as bge-m3 does, and be served with embeddings on
    (`--embeddings` for llama-server).
- If the server needs a key, set it as `MODEL_SERVER_API_KEY`.

tealeaves also asks the reader's server which models it has, and each model job records them. llama-server in router mode gives
the settings that pick the weights and shape the output, a single-model llama-server gives size, parameter count and
quantisation, and other servers may give only the model id.

Keep the server on your own network, and the model gateway too. When an address is outside it, the app holds back by itself ([privacy](../reference/own-model-outside.md)):

- **The reader's or the gateway's:** the app treats that model as an outside one. It reads stand-ins only, which can miss a name that
    the app doesn't know, and on the privacy level Careful nothing is sent to an outside model or the reviewing model. The same
    holds while the app can't tell where the reader runs: the gateway gives no list of its models, or an address can't be looked up.
- **The embedding model's or the gateway's:** nothing is sent to that model, so questions and search by meaning are off.

### Each model on its own server

A model that runs somewhere else gets a line with its own address, and one with its own key if that server needs one. The
others stay at `LLM_API_BASE`. For example, with the reader on one machine and the embedding model on another:

```bash
LLM_API_BASE=http://192.168.1.20:8080/v1
LLM_READER=openai/qwen2.5-14b-instruct
LLM_EMBED=openai/bge-m3
LLM_EMBED_API_BASE=http://192.168.1.22:8080/v1
```

| Model | Its address | Its key |
| --- | --- | --- |
| The reader | `LLM_READER_API_BASE` | `LLM_READER_API_KEY` |
| The second reader | `LLM_READER_ALT_API_BASE` | `LLM_READER_ALT_API_KEY` |
| The embedding model | `LLM_EMBED_API_BASE` | `LLM_EMBED_API_KEY` |

- `MODEL_SERVER_API_KEY` goes only to models at `LLM_API_BASE`, so no server sees another one's key.
- **To keep the embedding model in the bundled Ollama** and the reader on your own server, set `COMPOSE_PROFILES=ollama`,
    and give only the reader an address: `LLM_READER` and `LLM_READER_API_BASE`. The embedding model then downloads by
    itself, about 1 GB, and works without a graphics card.
- **If `.env` has `TEALEAVES__LLM__MODEL_SERVER__URL` and `TEALEAVES__LLM__MODEL_SERVER__KIND`** from an earlier version,
    remove both. They still win, so the app would go on asking the old address about the reader. It never sends that address
    the reader's own key.
- The app asks only the reader's server how much a model reads at once. If another reader has less than 16,384 tokens of
    context, set `TEALEAVES__ANALYSIS__CONTEXT_TOKENS` to what it has.
- When a model moves back to `LLM_API_BASE`, leave its key line there but empty. A line that is missing keeps the old key.

## Without an NVIDIA GPU

Leave `GPU` empty in `.env`, as it is in a new one. Everything then runs on the processor, and the worker scores mood with a
small word list instead of a model.

If you add a card later, set `GPU=nvidia`, run `docker compose up -d`, and then score everything again with the mood model:
`docker compose exec worker python -m tealeaves rescore`.

To have only Ollama use the processor, set `OLLAMA_RUNTIME=runc`. For only the worker, set `WORKER_RUNTIME=runc` and
`TEALEAVES__ANALYSIS__CLASSIFIER__BACKEND=lexicon`. The second line keeps the word list: with `GPU=nvidia` alone, the mood model
would run on the processor, which takes days for a long history.

What works then:

| Works as with a GPU | Rougher or slower | Needs a large model |
| --- | --- | --- |
| Importing, counts, reply times, style matching, search by words, the web app, dashboards, backups | Mood: a word list instead of a model. Search by meaning: the search model first takes [hours to read a long history](requirements.md#indexing-by-meaning) | Summaries, topics, suggested follow-ups, ratings, Ask |

Search by meaning needs only the small search model: [how to set it up](setups.md#search-without-a-graphics-card).
For the last column, the best choice is [a model server](#your-own-model-server) on another machine that has a GPU.

The bundled Ollama can also run a large model on the processor. Expect it to be slow. Models of the
default size (14B) were [measured](https://github.com/geerlingguy/ai-benchmarks) writing 1 to 11 tokens a second on
processors, depending on the machine, so one summary can take minutes, and reading a long conversation takes more. A
request that takes over 10 minutes is stopped. A job that this happens to three times fails and the others go on, so a
long conversation may never get a summary.

`app/docker-compose.yml` has no setting to run the worker without a GPU.

## Test a model

**Settings, Models** has **Test this model** beside each model. It sends invented text only, and says which step failed and what
to change. [Testing and tuning models](tuning-models.md#test-a-model) has the same as a command, and what is tested.

## Compare two models

A second reading model (`LLM_READER_ALT`) shows whether another model reads your chats better than yours.
[How to compare them](tuning-models.md#compare-two-models).

**Next:** once the models answer, [import your chats and choose whom to track](first-steps.md). To put another model in place
later, see [switching a model](switching-models.md).
