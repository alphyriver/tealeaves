# Testing and tuning models

How to check that a model does its job, find out whether another one reads your chats better, and make the work go faster. The
commands run from the folder with your compose file. [Local models](local-models.md) says how to set one up.

## Test a model

**Settings, Models** has **Test this model** beside each model. The same test as a command:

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
chats better than yours. With your own model server, first set `LLM_READER_ALT` in `.env` and run `docker compose up -d`. Then
compare them:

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
`--ctx-size` to keep each request's window. For the bundled Ollama, set `OLLAMA_NUM_PARALLEL=2` in `.env` and run
`docker compose up -d`. Then:

```bash
docker compose exec worker python -m tealeaves slots-check -n 20
```

It summarises the same 20 conversations one at a time and two at once, stores nothing, and says whether the answers are
identical, how much faster two at once are, and the GPU memory in use. If they are identical, set
`TEALEAVES__ANALYSIS__MODEL_SLOTS=2` (`analysis.model_slots` in `config.yaml`) and run `docker compose up -d`.

**Next:** [switching a model](switching-models.md) says what another model makes again.
