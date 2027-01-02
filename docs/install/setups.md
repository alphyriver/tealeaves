# Four ways to set up

Everything that is counted works on any machine. Search by meaning also needs a small model, and summaries, ratings and the Ask
page a large one. So choose what you want and where it runs before you start [installing](install.md). You can change it later
without losing anything.

| | You need | You get |
| --- | --- | --- |
| [Counts only](#counts-only) | No model and no graphics card | Who you talk to, when, who starts, how fast each of you answers, and how that changes. You can also search your messages and save follow-ups of your own |
| [Search without a graphics card](#search-without-a-graphics-card) | The small search model, which runs on the processor | All of that, and search by meaning: `film` can find a message about a movie |
| [Your own model server](#your-own-model-server) | A server with an OpenAI-compatible API, here or on another machine | All of that, and summaries, topics, suggested follow-ups, ratings, search by meaning and Ask |
| [The bundled Ollama](#the-bundled-ollama) | An NVIDIA graphics card with 16 GB, or [8 GB](#a-card-with-8-gb) and a smaller model, or a lot of patience | The same, with nothing else to run |

The first start downloads about 5 GB of images, or about 9 GB with the bundled Ollama, which the search model alone uses too. Not
sure? Start with counts only and add a model when you want one: whatever was imported by then is read afterwards.

## Counts only

**Hardware:** any machine with 8 GB of memory free. No graphics card.

**What works:** importing, everything that is counted, [searching your messages](../using/search.md) by their words, the dashboards and backups. The mood of messages comes from a word
list, which is rougher than a model.

**What doesn't:** summaries, topics, suggested follow-ups, ratings, search by meaning and Ask. You can still
[save a follow-up](../using/overview-and-follow-ups.md#use-a-follow-up) of your own from a message.

**In `.env`:** nothing more than the [four steps](install.md) say.

**Start:** `docker compose up -d`

**Downloads:** the images, about 5 GB.

**It is ready when** the Overview opens after you sign in. Status says that no language model is set up and what that leaves
out. Nothing else waits for one. On the Overview, the two steps that need one stand apart, under "If you add a large model later".

## Search without a graphics card

**Hardware:** 8 GB of memory free for tealeaves, and some more for the search model. No graphics card.

**What works:** everything that works with [counts only](#counts-only), and [search by meaning](../using/search.md#find-it-in-other-words)
once the search model has read your messages.

**What doesn't:** summaries, topics, suggested follow-ups, ratings and Ask. They need a large model.

**In `.env`,** from release 0.14.0:

```bash
COMPOSE_PROFILES=ollama
LLM_READER=none
```

Leave `GPU` empty. The second line leaves the large model out, so it isn't downloaded. If you have a model server, it can run the search
model instead: put the `LLM_API_BASE` and `LLM_EMBED` lines of [the next way](#your-own-model-server) in place of the first line.

**Start:** `docker compose up -d`

**Downloads:** the images, about 9 GB with Ollama's own, and then the search model by itself, about 1 GB.

**It is ready when** you have imported a chat, pressed **Start** under "Your messages by meaning" in Settings, Models, and the same place
says that all conversations are indexed. That took about 4.5 hours for 800,000 messages on a processor with six cores, and longer on a busy one
([how long](requirements.md#indexing-by-meaning)). The newest are read first, so you can search those before it is done.

To add a large model later, take `LLM_READER=none` out or put a model in its place, and run `docker compose up -d` again.

## Your own model server

**Hardware:** 8 GB of memory free for tealeaves. The model runs on the server you already have, such as llama.cpp's
llama-server or vLLM.

**What works:** everything. If the machine tealeaves runs on has an NVIDIA graphics card, add `GPU=nvidia` to have a model read
the mood of messages too. Otherwise a word list does.

**In `.env`,** with your server's address and the ids it lists at `/v1/models`:

```bash
LLM_API_BASE=http://192.168.1.20:8080/v1
LLM_READER=openai/qwen2.5-14b-instruct
LLM_EMBED=openai/bge-m3
```

If it needs a key, add `MODEL_SERVER_API_KEY`. The embedding model can also run
[somewhere else](local-models.md#each-model-on-its-own-server), such as in the bundled Ollama. [What the server has to offer](local-models.md#your-own-model-server) says how much
context the reader needs and which embedding models fit.

**Start:** `docker compose up -d`

**Downloads:** the images, about 5 GB. tealeaves never downloads a model to your own server.

**It is ready when** you have imported a chat and tracked someone in it, and the count of summaries on Status goes up. If the
server can't be reached, Status says so.

## The bundled Ollama

**Hardware:** an NVIDIA graphics card with 16 GB, from the GTX 16 or RTX 20 series or newer, with driver 580 or later and
[set up for Docker](local-models.md#the-graphics-card). With 8 GB, use [a smaller model](#a-card-with-8-gb). It also runs without a card, but then one summary can take minutes, and a
long conversation may never get one ([how slow](local-models.md#without-an-nvidia-gpu)).

**What works:** everything.

**In `.env`:**

```bash
GPU=nvidia
COMPOSE_PROFILES=ollama
```

Without a card, leave `GPU` empty.

**Start:** `docker compose up -d`

**Downloads:** the images, about 9 GB with Ollama's own, and then its models by themselves, about 10 GB. Keep about 30 GB of
disk free for them, as the images take roughly twice their download once unpacked.

**It is ready when** Status no longer shows a model downloading. Summaries of the people you track start by themselves after
that.

### A card with 8 GB

The default reading model, a 14B one, needs about 10 GB, so on a smaller card a part of it runs on the processor, which is much
slower. Use a 7B model instead, with one more line in `.env`, and run `docker compose up -d`:

```bash
LLM_READER=ollama_chat/qwen2.5:7b
```

Ollama then downloads about 6 GB of models instead of 10. On a card with 8 GB, this model wrote about 10 summaries a minute in
one trial. A smaller model can miss more. If you get a larger card later, take the line out and run `docker compose up -d` again:
new summaries then come from the 14B model.

**Next:** [installing with Docker Compose](install.md).
