# The name-detection model

How to train the model that finds names in your chats, measure it, and turn it on.

Before a text leaves the server, the anonymiser replaces the names in it. It always knows your contacts' names. Names of
other people are harder, above all in chats typed in lower case, where word lists and Presidio miss most of them. The
name-detection model learns what a name looks like in your own chats, so it finds those too.

You need it only to send jobs to an outside model, or conversations and summaries to an AI client
([how](outside-models-and-mcp.md)). Those wait until the names caught on your own chats pass a measurement. How the whole
gate works is in [the checks in detail](../reference/name-checks.md#the-gate-before-free-text-goes-out). Everything below runs on your server and
prints only counts.

Settings are shown as `.env` lines. In `config.yaml` they are under `anonymiser`.

## Try the anonymiser first

```bash
docker compose exec worker python -m tealeaves anonymiser-eval
```

It runs a built-in test set of 20 invented lines with the extra check by your local model on, and prints the share caught.
A string counts as caught only if neither it nor any word of it of three or more characters is left. The lines use the
[Singapore patterns](../reference/how-names-are-replaced.md#patterns-for-a-country), whatever your own setting.

The invented lines can't show how it does on your chats. For that, write a file in the same format as
[`anonymiser_testset.jsonl` on GitHub](https://github.com/kissahq/tealeaves/blob/main/app/tests/anonymiser_testset.jsonl), keep it on the server and add its path to the
command, or measure on your own archive as below. To see what one line looks like after pseudonymising, open **Test
the checks** on the Requests page.

### In several languages

This measures the checks on invented chats in English, German, Spanish, Malay, Indonesian, Chinese, Japanese and a mix of them,
and on texts with Chinese characters among other letters:

```bash
docker compose exec worker python -m tealeaves anonymiser-eval --by-language
```

- **Names caught:** the share of the names that are replaced whole. **In small letters** is the same for names without a capital.
- **Other words replaced:** ordinary words that went too. Where this is high, little is left to read, however many names were caught.
- **With Chinese in it:** three lines, for other languages with a Chinese character or word in them, and for Chinese and for
    Japanese with Latin names. Several models read such a text. In the last two, other words are counted by the letter.
- **With another check:** add `--no-sweep` to leave out your own model, or `--name-model gliner2` to read with GLiNER 2,
    in the `names-job` container as [below](#train-it).
- `--missed` prints the messages with a name that stayed. So use it with the invented chats, not with a file of your own.

Most messages are short and have a name in them, so your own chats can give other figures. Nothing is kept, and it
decides nothing about what may be sent.

## Train it

1. **Measure a baseline.** GLiNER 2 is an off-the-shelf model for many languages. This downloads it once into the models volume,
    1.2 GB, and measures it:
    ```bash
    docker compose --profile train run --rm names-job anonymiser-eval --archive --name-model gliner2
    ```
    It prints how many of your contacts' names it finds when they are treated as unknown names: on its own, with the other
    passes, and written in lower case. It also counts the ordinary English words it replaces by mistake.
2. **Train once:**
    ```bash
    docker compose --profile train run --rm names-job
    ```
    Your contacts' names, nicknames and usernames in your messages are the examples, so you label nothing. It holds 20% of
    your contacts out, fine-tunes a small multilingual model on the GPU, prints how many names of the held-out people it
    finds, and writes the weights to `/models/names/v1`. If you have few chats, [train in groups](#with-few-chats) instead.
    While the names of people you forgot wait for an earlier `pseudonym.key`, it doesn't start, and Privacy checks says what to do.
3. **Compare it with the baseline:**
    ```bash
    docker compose --profile train run --rm names-job anonymiser-eval --archive --name-model trained
    ```
4. **Turn it on.** Add `names` to `COMPOSE_PROFILES` in `.env`, and these lines, with `gliner2` in place of `trained` if the baseline did better:
    ```bash
    TEALEAVES__ANONYMISER__NAME_MODEL__ENABLED=true
    TEALEAVES__ANONYMISER__NAME_MODEL__KIND=trained
    ```
    ```bash
    docker compose up -d
    ```
    If you set them in `config.yaml`, also run `docker compose restart worker api mcp`.
    `gliner` is the model that tealeaves offered before 0.14.0. It goes on working as it did, and catches fewer names in small letters.

    Each says how sure it is that a word is a name. `anonymiser.name_model.threshold` is how sure it has to be: a lower one catches
    more names, and takes more ordinary words for names. `gliner2` starts with 0.35, and with 0.2 in text with Chinese, Japanese,
    Korean or Thai, where it is less sure of a name. One that you set holds for both.

    The service runs on the processor and reads the models volume read-only. While it is on and doesn't answer, nothing
    that would leave the server is sent.

5. **Measure with everything on:**
    ```bash
    docker compose exec worker python -m tealeaves anonymiser-eval --archive
    ```
    Requests go out only once this catches 95% of at least 100 names (`anonymiser.gate.min_recall` and `min_mentions`). For a
    trained model, only the names it never saw in training count. **Test the checks** on the Requests page lists every check and
    what is missing.

The measurement counts for 30 days. Measure again after that, and after you train again, switch models, or change the
threshold, Presidio, the regions or your own model. The same when you say that you
[have no model of your own](../reference/how-names-are-replaced.md#without-a-model-of-your-own), or have one again.

## With few chats

The people held out may be mentioned fewer than the 100 times that are needed. Train in groups then:

```bash
docker compose --profile train run --rm names-job names-train --groups
```

It splits the people your messages name into 5 groups, trains one model without each group, trains the model that is
served on everyone, and adds up what each one found of the people it never saw. That is 6 runs in place of 1, so it
takes about 6 times as long. It needs the extra check on and your own model answering, unless you go without one, and at least 100 mentions of people
in your chats (`anonymiser.gate.min_mentions`), and stops before training without them. Restart the names service
afterwards; step 5 isn't needed. After 30 days, or one of the changes above, train again with `--replace --groups`. If
your chats name people fewer than 100 times in all, requests stay on hold.

If the measuring at the end stops for good, hours of training aren't lost: the command says whether the new model is in
place. It has no figure then, so requests stay on hold until you train again with `--replace --groups`. A model from
before whose figure counts stays instead.

## Training again

The weights are written once, so running it again stops. `--replace` trains again and keeps the weights from before
until the new ones are in place. Only one run at a time writes to a folder. Restart the names service afterwards
(`docker compose restart names`), then measure again.

Train again after wiping the database, or after restoring a backup made before the last training: which names the model
never saw is recorded in the database it was trained on. Train again after forgetting someone too, because the model still
holds what it learned from their name.

## While it trains

- It runs in a container of its own, with its own memory limit (`NAMES_JOB_MEMORY`, 10 GB by default).
- It waits until no job is waiting for the GPU, then holds the GPU while it trains and measures, so questions, summaries and
    mood scoring wait. Status and Ask say so. Stopping the job (`docker stop`) lets go of the GPU and leaves no
    half-written weights. While a run in groups measures, it can leave the new model without a figure (above). If it is
    killed, for example when it runs out of memory, the hold runs out by itself three hours after its last epoch, and the
    next run clears what was left. `--no-wait` stops instead of waiting.
- Words that Presidio or the capitalised-word pass read as a name, but that aren't your contacts', are left out of training,
    so other people's names aren't taught as ordinary words. `--flag-with-gliner` adds what the first
    GLiNER finds to those.

**Next:** [send a job to an outside model, or connect an app](outside-models-and-mcp.md).
