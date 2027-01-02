# What leaves your server

tealeaves holds years of private conversations, most of them half written by other people. Until you connect something, or give your
own model an address outside your network, nothing from them leaves that network. tealeaves has no telemetry, no live bridges, and
no logins to WhatsApp or Instagram.

## In short

- **You decide what is connected.** An AI client needs a token that you make. An outside model needs its key, and gets only the jobs
    that you give it. Neither is set up in a new install.
- **They get stand-ins for the names that the app finds.** Now and then [a name is missed](how-names-are-replaced.md#known-limits),
    and a detailed story can still point to a person. They get the real names only on the privacy level [As written](how-names-are-replaced.md#as-written), which
    you choose yourself.
- **Each send is listed.** Requests shows what kind of request went to an outside model or a connected app, when and how large, but
    not its text. What your own model reads outside your network isn't listed.
- **The dashboards show figures and people's names,** never what anyone wrote.
- **Forget and Delete can't be undone,** and [don't reach everything](forgetting.md#what-neither-can-reach).
- **Some things are left to you:** an encrypted disk, HTTPS before you open it to other devices, a safe place for the keys, and who
    can sign in. The [threat model](threat-model.md#what-is-left-to-you) has the list.

## Who can read your chats

| | Your own model, on your network | Your own model, anywhere else | An outside model | A connected app |
|---|---|---|---|---|
| **It is set up** | By you, or with the bundled Ollama | When you give it such an address, or the app can't tell where it runs | By you, for each job | By you, with a token |
| **It reads** | The real names, or stand-ins if you choose them | Stand-ins | Stand-ins, unless you choose [As written](how-names-are-replaced.md#as-written) | The same |
| **Text waits for** | Nothing | Presidio and the name-detection model, where they are switched on | Every privacy check, unless you [raise its level](how-names-are-replaced.md#raising-a-level-and-going-back) | The same. Figures and dates wait only while a check that is switched on doesn't work |
| **You approve** | Nothing | Nothing | The first request of each kind, every one, or none, as you choose | The token. For the check tasks, also the first of each kind, and for [searching your messages](../guides/outside-models-and-mcp.md#let-an-app-search-your-messages) each answer or the kind |
| **Listed on Requests** | No | No | Yes | Yes |
| **It can cost** | Nothing | What its provider asks. The monthly budget doesn't count it | What its provider asks, up to your monthly budget of tokens | Nothing here. Its own provider can ask for it |

**Where text can go** in Settings, Sharing, says this for your own install: what each way gets now, its limit, and what was used this
month.

[Outside models and AI clients](../guides/outside-models-and-mcp.md) says how to set them up, and
[when your own model is outside your network](own-model-outside.md) what that changes. The reviewing model is a connected app too,
which checks your own model's work and gets [one task at a time](name-checks.md#the-reviewing-models-check-tasks).

An app can search your messages themselves only if you let it, for each token apart. Then what other people wrote to you can go to where the
app's model runs, with stand-ins, or as written on that privacy level. You say whether that is on your own network: tealeaves can't see it.

## Every outside connection

What tealeaves connects to outside your server, and what goes there. The web pages load nothing from another site. The services that
you download from can send the large files from storage addresses of their own, so a firewall has to allow those too.

| Connects to | When | What goes there |
|---|---|---|
| `ghcr.io` and Docker Hub | You install or update | Nothing of yours: Docker downloads the images |
| PyPI, `download.pytorch.org`, GitHub, and the package servers of Debian and Postgres | You [build from source](../developer/build-from-source.md) | Nothing of yours: the build downloads what goes into the images |
| Hugging Face (`huggingface.co`) | The worker starts to score moods with the mood model: with `GPU=nvidia`, with an `.env` from before 0.13.0 that has no `GPU` line, or with `app/docker-compose.yml`. Also when you train a name model or use GLiNER 2 or GLiNER | The name of the model it downloads. The mood model is about 2 GB, once, as its library fetches it in two formats; after that it only asks whether there is a newer one |
| Ollama (`registry.ollama.ai`, `ollama.com`) | With the bundled Ollama: a model is missing. With `OLLAMA_NO_CLOUD=0`, it also fetches a public list of suggested models every few hours, and runs the cloud models you choose | The name of the model it downloads. A cloud model also gets what it is asked to read |
| Telegram | You connect your account to pull chats | Your login, and which chats to fetch. Nothing that tealeaves made |
| Your model server | You set `LLM_API_BASE` | What your own model reads: real names at an address known to be on your network, stand-ins at any other |
| The outside model's provider: Anthropic or OpenAI with a key from Settings, or the one that `.env` sets | You switch it on for a job, or press its test | Requests with stand-ins, or as written if you choose that. The test sends invented text. The key goes along |
| Your notification service, or your mail server | You switch the [reminder](../guides/reminder.md) on, or send a test | How many things there are to follow up on, or are due today, and a link to your tealeaves. No name and no text. The service also sees your server's internet address and when it was sent |
| The sign-in provider | You set up single sign-on | What signing in needs |
| Your S3 server | You keep profile pictures there | The pictures, encrypted |
| Your VictoriaMetrics | You set its address for the dashboards | Figures, with a number in place of each name |

An AI client isn't in the list because it connects to tealeaves, and not the other way round. The Grafana that comes with an install
[built from source](../developer/build-from-source.md) or with `app/docker-compose.yml` downloads the plugin that draws some of the
dashboards' panels from `grafana.com` and its storage, the first time it starts.

The compose files switch off what else the model gateway (LiteLLM), the bundled Ollama and that Grafana would fetch or send by
themselves: lists of models and prices, suggested models, usage statistics, update checks, other plugins, plugin signing keys,
profile pictures and news. If you run one of these programs from your own files, it does as you set it up.

## What can leave the server

[Who can read your chats](#who-can-read-your-chats) has each way out. The dashboards get figures from VictoriaMetrics, with a number
for each person, and counts, labels and people's names through a database role that
[can't read any text](what-is-kept.md#what-the-dashboards-can-read).

## How pseudonymising works

Four passes look for names and numbers before a text goes to an outside model or a connected app, and while one of them can't run,
no text goes there. Your own model outside your network [gets fewer checks](how-names-are-replaced.md#your-own-model).
[How names are replaced](how-names-are-replaced.md) explains them, and [the checks in detail](name-checks.md) has every rule.

### Known limits

A name that the app doesn't know can be missed, above all in small letters or in a script without capitals. Stand-ins hide who it
is, not what happened. [The limits](how-names-are-replaced.md#known-limits) has the rest.

### Patterns for a country

A country's own phone numbers, postal codes and ID numbers are replaced only once you list it. So far there is Singapore.
[How to list it](how-names-are-replaced.md#patterns-for-a-country).

## Profile pictures

The Telegram pull fetches small pictures of you and the people you track, or of more people where summaries are written for
everyone, over the connection it has already. They are shown to whoever is signed in, and no model or connected app gets them.
[What is kept, and how to turn them off](what-is-kept.md#profile-pictures).

## Forgetting someone

Forget deletes everything about a person and keeps them out of later imports. It can't be undone.
[Forgetting and deleting](forgetting.md) says what goes and what can stay.

## Asking about your chats

What you type on the Search page goes to no outside model and no connected app. Your search model reads it, for
[what is close in meaning](../using/search.md#find-it-in-other-words), and only while it is on your own network.

The Ask page answers a question with your own model, from the conversation summaries closest to it (by their bge-m3 embeddings).
Neither the question nor the summaries go to an outside model, unless you say that you have no model of your own and choose the
outside one for questions. [Ask](../using/ask.md) says how to use it.

- **Where it can go:** nowhere, with your own model on your network. Elsewhere, or while the app can't tell where it runs, that
    model reads the question and the summaries with stand-ins, and a name that the app doesn't know
    [can be missed](how-names-are-replaced.md#known-limits). With a model of your own, Ask never uses an outside one, whatever
    `analysis.routes.ask` says. The log and Status say so when it asks for one.
- **Without one,** which `LLM_READER=none` says, `analysis.routes.ask: outside` sends the question and the summaries that fit it
    to the outside model, like any other job: as its privacy level says, after your OK, and listed on Requests. The search for
    those summaries stays on your network. Deleting a question deletes its request too, also while that waits.
- **What is kept:** your questions, and each answer with the conversations it read and which version of their summaries. They stay
    until you delete them. The dashboards' role can't read them and no connected app gets them.
- **What you type** is never put in a page's address, so it isn't in the browser's history or an access log.
- **When a summary is written again,** an answer that read the earlier one says so and offers to ask again. The page shows only the
    current summaries, and Ask keeps no copy of the earlier ones.
- **What is left out:** every conversation in a chat you keep out, and every one-to-one conversation with someone you keep out or
    have forgotten. They are in none of the numbers on the page.

## Other people's messages

- The archive is for your own reflection. What it finds about a contact is not shared, not used to confront anyone, and not used to
    make decisions about a person.
- Data protection laws often exempt an individual acting in a personal or domestic capacity, for example the EU GDPR (Article
    2(2)(c)) and Singapore's PDPA (section 4(1)(a)). Check the law where you live. Publishing results about identifiable people, or
    using them for anything else, steps outside that.
- For summaries and ratings, the model is told never to guess at anyone's health, sexuality, religion or politics. Nothing checks
    its answer for that. The word counts on a person's page do include words about health and religion. Ratings are not diagnoses:
    MBTI, dark-triad and attachment labels are left out on purpose.

**Next:** [how names are replaced](how-names-are-replaced.md), or [forgetting and deleting](forgetting.md).
