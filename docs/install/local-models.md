# Local models

tealeaves reads your chats with models that run on your own hardware. This page says where they can run, what works
without a GPU, and how to make them faster.

Paths and commands are for an [install](install.md) with `docker-compose.yml` and `.env`. An older install that uses
[`app/docker-compose.yml`](older-installs.md) sets the same keys in
`config/config.yaml` and the model server in LiteLLM's file, as [below](#with-appdocker-composeyml).

## What each model does

Most installs need two models, one that reads and one for search. The rest are optional or come with tealeaves. "Your
model server" below is where the first two run: the [bundled Ollama](#the-bundled-ollama), or
[a server of your own](#your-own-model-server).

| Model | What it does | Do you need it? | Where it runs |
| --- | --- | --- | --- |
| Reading model | Writes summaries, topics, follow-ups and ratings, and answers your questions | Yes, for anything beyond counts and mood | Your model server |
| Search model | Finds the conversations closest to a question, and groups topics that mean the same | Yes, for Ask | Your model server |
| Mood model | Scores the mood of each message | Optional. It needs an NVIDIA GPU; [without one](#without-an-nvidia-gpu), a word list scores mood | In tealeaves |
| Name model | Finds names, so they can be replaced before anything leaves ([guide](../guides/name-model.md)) | Only to send text to an outside model or an AI client | In tealeaves, trained on your chats |

The app never names a model itself. It asks LiteLLM, the model gateway in the stack, for one of the names in brackets,
and the `LLM_*` lines in `.env` say which model that is. **Settings, Models** shows which model does each job, whether it
works, and the line that changes it.

## The bundled Ollama

Set `COMPOSE_PROFILES=ollama` in `.env`, leave the `LLM_*` lines out, and run `docker compose up -d`. The reading
model and the search model then download by themselves, about 10 GB. The search model doesn't while `analysis.embeddings` is off. Status shows how far they are. Summaries start once the reading
model is there, and questions and search by meaning once both are. If a download stops, the other goes on, and it is tried
again every minute and carries on from where it was.

To use another model from Ollama's library, set `LLM_READER`, for example `LLM_READER=ollama_chat/qwen3:14b`, and run
`docker compose up -d`. It is downloaded the same way.

Ollama's cloud models, which run on its own servers, are off in the bundled one. To use one, set `OLLAMA_NO_CLOUD=0` in
`.env`, run `docker compose up -d`, and sign in with `docker compose exec ollama ollama signin`. The app counts a cloud
model as [outside your network](../reference/privacy.md#how-pseudonymising-works).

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

What the three model lines set, with the name the app asks the model gateway for:

- `LLM_READER`: the reading model (`local-reader`).
- `LLM_READER_ALT`: the second reading model (`local-reader-alt`), for [comparing two](#compare-two-models).
- `LLM_EMBED`: the search model (`local-embed`), an embedding model.

About these lines:

- `LLM_API_BASE` ends in `/v1`. After `openai/`, each model is an id your server lists at `/v1/models`.
- The readers need at least 16,384 tokens of context, set on your server.
- The embedding model must give 1024-dimension vectors, as bge-m3 does, and be served with embeddings on
    (`--embeddings` for llama-server).
- If the server needs a key, set it as `MODEL_SERVER_API_KEY`.
- tealeaves also asks the reader's server which models it has, and each model job records them: llama-server in router
    mode gives the settings that pick the weights and shape the output, a single-model llama-server gives size, parameter
    count and quantisation, and other servers may give only the model id.
- Keep it on your own network, and the model gateway too. When the reader's address or the gateway's is outside it, the
    app treats that model as an outside one: it reads stand-ins only, which can miss a name that the app doesn't know,
    and nothing is sent to an outside model or the reviewing model. The same holds while the app can't tell where the
    reader runs: the gateway gives no list of its models, or an address can't be looked up. When the embedding model's
    address or the gateway's is outside it, nothing is sent to that model, so questions and search by meaning are off
    ([privacy](../reference/privacy.md#how-pseudonymising-works)).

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

### With app/docker-compose.yml

1. Copy `litellm/config.openai-compatible.yaml`, or edit it in place: set each `api_base` and `model` as above, and keep
    the aliases.
2. In `.env`: `LITELLM_CONFIG=./litellm/config.openai-compatible.yaml`.
3. In `config/config.yaml`:
    ```yaml
    llm:
      model_server:
        kind: openai
        url: http://192.168.1.20:8080
    ```
4. `docker compose up -d`, without `ollama` in `COMPOSE_PROFILES`.

A LiteLLM file of your own isn't covered by the commit a run records, so each model job also records which model every
alias led to.

## Without an NVIDIA GPU

Leave `GPU` empty in `.env`, as it is in a new one. Everything then runs on the processor, and the worker scores mood with a
small word list instead of a model.

If you add a card later, set `GPU=nvidia`, run `docker compose up -d`, and then score everything again with the mood model:
`docker compose exec worker python -m tealeaves rescore`.

To have only Ollama use the processor, set `OLLAMA_RUNTIME=runc`. For only the worker, set `WORKER_RUNTIME=runc` and
`TEALEAVES__ANALYSIS__CLASSIFIER__BACKEND=lexicon`. The second line keeps the word list: with `GPU=nvidia` alone, the mood model
would run on the processor, which takes days for a long history.

What works then:

| Works as with a GPU | Rougher or slower | Needs a model server |
| --- | --- | --- |
| Importing, counts, reply times, style matching, search by words, the web app, dashboards, backups | Mood: a word list instead of a model | Summaries, topics, suggested follow-ups, ratings, Ask, search by meaning |

For the last column, the best choice is [a model server](#your-own-model-server) on another machine that has a GPU.

The bundled Ollama can also run on the processor. Expect it to be slow. Models of the
default size (14B) were [measured](https://github.com/geerlingguy/ai-benchmarks) writing 1 to 11 tokens a second on
processors, depending on the machine, so one summary can take minutes, and reading a long conversation takes more. A
request that takes over 10 minutes is stopped. A job that this happens to three times fails and the others go on, so a
long conversation may never get a summary.

`app/docker-compose.yml` has no such setting for the worker, which needs a GPU there.

## Test a model

Settings, under Models, has **Test this model** beside each model. The same test as a command:

```bash
docker compose exec worker python -m tealeaves test-model            # the reading and the search model
docker compose exec worker python -m tealeaves test-model reading    # or second, search, outside, mood, names
```

It sends invented text only, and says which step failed and what to change:

- **The server answers:** the address, the key, whether the model is there, and whether the address is on your network.
- **The model did the job:** a summary of an invented conversation in the form the app needs, with structured output
    when that is on; a request as long as the app may send; and for the search model, 1,024 dimensions.

The long request is there because some servers, Ollama for one, cut a request that is longer than the model's context
and say nothing. On a processor that step can take minutes. A server that reports its context isn't sent one: the app
goes by what it reports, which has to be at least 8,192 tokens.

The worker runs the test once the model has finished the job it is doing. It also tests the reading and the search model
by itself when they are new or have changed, and Status says when one failed. It never does that for an address outside
your network, so nothing goes to an outside model unless you ask for its test. That test is one invented conversation:
it is in the list of what was sent on Requests, and counts towards the monthly budget.

## Compare two models

A second reading model (`LLM_READER_ALT`) is only for this: you need one only to see whether another model reads your
chats better than yours. To compare them:

```bash
docker compose exec worker python -m tealeaves model-bakeoff -n 20 --model-a local-reader --model-b local-reader-alt
```

The bundled Ollama downloads the second model first, about 9 GB. The command summarises the same 20 conversations with both
models and shows them on the Checks page as a blind comparison. The
reviewing model judges each pair without knowing which model wrote which, and its labels of 50 conversations are the main
measure: the local model whose counts and disagreements match them best is the better one, and the blind comparison only
breaks a tie. The command also prints seconds per summary and how many answers weren't valid. You rate nothing yourself.

The reviewing model is an AI client that you connect ([how](../guides/outside-models-and-mcp.md#checks-by-the-reviewing-model)).
Without one, the command still gives the speed and the failed answers.

[Switching a model](switching-models.md) says how to put the better one in place. New summaries then come from the new
model, and those already written stay until you choose to make them again.

## Faster mood scoring

```bash
docker compose exec worker python -m tealeaves sentiment-check -n 2000
```

It scores 2,000 messages with the mood model at full and at half precision, stores nothing, and says whether half
precision keeps at least 99.5% of the labels and every person's mean score within 0.01, with messages per second for
each. If it passes, set `TEALEAVES__ANALYSIS__CLASSIFIER__HALF_PRECISION=true`
(`analysis.classifier.half_precision` in `config.yaml`), start the worker with it, and score everything again:

```bash
docker compose up -d
docker compose exec worker python -m tealeaves rescore
```

## Two model jobs at once

On llama-server, run the reader with `--parallel 2`. That splits the context between the two slots, so give it twice the
`--ctx-size` to keep each request's window. For the bundled Ollama, set `OLLAMA_NUM_PARALLEL=2` in `.env`. Then:

```bash
docker compose exec worker python -m tealeaves slots-check -n 20
```

It summarises the same 20 conversations one at a time and two at once, stores nothing, and says whether the answers are
identical, how much faster two at once are, and the GPU memory in use. If they are identical, set
`TEALEAVES__ANALYSIS__MODEL_SLOTS=2` (`analysis.model_slots` in `config.yaml`) and run `docker compose up -d`.
