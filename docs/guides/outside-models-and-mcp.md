# Outside models and AI clients

Everything runs on your own hardware until you set up one of the ways out on this page. There are three:

1. **An outside model does a job** in place of your own model, such as writing summaries.
2. **An AI client asks tealeaves questions** through the MCP server.
3. **A reviewing model checks your local model's work**, also through the MCP server.

In all three, the names and identifiers that the app finds are replaced by stand-ins such as `Person_017` before anything leaves,
and what left is listed on the Requests page. A name [can be missed](../reference/how-names-are-replaced.md#known-limits). A stand-in hides who, not what: a detailed enough story can still point to a person. Only on the
privacy level [As written](../reference/how-names-are-replaced.md#as-written) do the real names go. Read
[privacy](../reference/privacy.md) before you turn one on.

On the level Careful, free text such as a conversation or a summary goes out only while every privacy check passes. That needs the
[name-detection model](name-model.md). **Test the checks** on the Requests page lists what is missing. You can also
[let text go without that](../reference/how-names-are-replaced.md#my-own-decision), and more names are missed then.

## Send a job to an outside model

There are two ways to set one up: a key that an admin adds in Settings, for Anthropic or OpenAI, or lines in `.env`, for any provider.
The lines in `.env` win, and Settings says so. Either way nothing is sent until you allow it under Sharing.

### Add a key in Settings

1. In Settings, Models, under Outside model, choose **Add a key**. Pick a model, or name another one, and enter the key. You prove who
    you are with your password, or by signing in again with single sign-on.
2. The page then lists what is still missing before anything can be sent, with a link to each.
3. **Test the outside model** sends one invented sentence. It counts in the budget and is listed under Sent, like any other request.

- **Another provider starts every OK anew.** What was waiting is made again and asks again. Another key or model of the same provider
    keeps your OK.
- **Removing takes one press.** What hasn't been sent yet then stays here. Also end the key at the provider: a backup from before has it still, encrypted.
- **The budget counts tokens.** tealeaves knows no prices, so set a spending limit with the provider too.
- **On an install from before this release**, the model gateway needs new lines first. Take the new `docker-compose.yml` and run
    `docker compose up -d`. With `app/docker-compose.yml`, take its `litellm` folder too and run
    `sudo bash tools/make_secrets.sh` first. If you have a LiteLLM file of your own, copy into it what `app/litellm/config.yaml` has
    from `outside-reader` to `litellm_settings`.
- **The gateway's log** then says only where an error was and what kind it is. Without that, the app sends it no key from Settings.

### Set it in `.env`

1. Choose the model with `LLM_OUTSIDE` in `.env`. Any model LiteLLM supports works, written as its
    [provider and model](https://docs.litellm.ai/docs/providers), such as `openai/<model>`, `anthropic/<model>` or
    `mistral/<model>`. With `app/docker-compose.yml`, change the `outside-reader` lines in LiteLLM's file instead.
2. Set that provider's API key as `OUTSIDE_MODEL_API_KEY` in `.env`, then run `docker compose up -d`.
3. In Settings, Sharing, set Sending to an outside model to Yes, then choose which jobs it does under Where each job runs.
    A monthly budget limits its tokens, or choose **No limit**. **Where text can go**, on the same page, says what each way gets now,
    which limit holds there and what was used this month. The budget doesn't count your own model, also where that one runs at a
    provider's address.
4. The first request of each kind waits on the Requests page. Preview shows exactly what would be sent. Approve sends it,
    and can let that kind go without asking for 30 days. That approves the others of that kind that are waiting too, and the
    page says how many there are.

Answers come back with the stand-ins turned into names again on your server.

## Connect an AI client

Any client that speaks MCP over HTTP with a bearer token can ask about people, metrics and follow-ups.

1. On the Apps page, make a token for each app. It shows the value once and keeps only a fingerprint. Choose what the token
    may use:

    | Can use | What it gives |
    | --- | --- |
    | All read tools | People, profiles, follow-ups, metrics and import status |
    | Summaries and search | Conversation summaries, topics and life events, and search over the summaries |
    | Checks by the reviewing model | The conversations the reviewing model labels, and saving its answers |
    | Metrics only | Figures over time |

2. Give the client three things: the name `tealeaves`, the address the Apps page shows
    (`http://127.0.0.1:8081/mcp` on the server itself), and the header `Authorization: Bearer <token>`. The page also has them
    as a config to paste.

From another device, put the MCP server [behind your reverse proxy](reverse-proxy.md#the-mcp-server).

- An app can search your messages only if [you let it](#let-an-app-search-your-messages).
- Every answer uses stand-ins, for every token, unless the privacy level of connected apps is As written. Every call is listed under Apps, with what it returned under Requests.
- The list of calls has no words that an app sent, such as what it searched for, only how long they were.
- A search is compared with summaries that have stand-ins, so a name finds nothing by itself. An AI client asks about someone by
    their stand-in.
- Once a token has "Summaries and search", tealeaves prepares your conversations for its searches in the background. With many
    conversations that takes hours, and until then the search says so. Your own model and the embedding model have to run for it.
- Rotate gives a token a new value; the old one works for 10 more minutes. Revoke stops it at once.
- To have the Apps page ask the server whether it is up each time it opens, set
    `TEALEAVES__MCP__INTERNAL_URL=http://mcp:8081`.
- An install made before 0.13.0 also has one token that every app can share, which the Apps page calls "the server token". It
    has the read tools that existed before tokens were made on the page. Once each app has a token of its own, press **Turn
    off** beside it. A new install has none, unless you set `MCP_TOKEN` in `.env`.

The tools and their parameters are listed in [what 1.x keeps stable](../reference/stability.md#mcp-tools).

## Let an app search your messages

With "Summaries and search" an app finds conversation summaries. You can also let it search the messages themselves, by their
words. That is a question of its own for each token, **Search your messages** on the Apps page, and the answer is No until you change it:

| Answer | What it means |
| --- | --- |
| No | The app can't search them. When no token may any more, what was prepared is deleted at once |
| Yes, and its model runs on my own network | Answers don't wait for the measurement of how many names the checks catch. Every other check has to pass. A call that visibly comes from another address is refused |
| Yes, and its model runs outside | Messages that other people wrote to you leave your network, and can't be taken back. A page asks you before it is saved, and the measurement counts too |

**tealeaves can't see where an app's model runs, so it goes by what you say.** An app on your own computer can use a model at a provider.
If you aren't sure, choose outside. The refusal of other addresses catches mistakes and protects from nothing else: a proxy may not say where
a call came from. An address of Tailscale or another VPN counts as outside here, so use the address that tealeaves has at home.

- **What the app gets:** up to 20 conversations, five at a time, each with its date, whom it is with and up to three messages with who wrote
    each. One-to-one chats and groups are searched, also with people you don't track. A chat's title is never in it, and nothing of chats and
    people that you keep out.
- **Names:** on the privacy levels Careful and My own decision they are stand-ins, as in every answer, and a typed name finds nothing because of it.
    On [As written](../reference/how-names-are-replaced.md#as-written) the messages go as they are, and a name finds who is called so.
- **Your OK:** each answer waits on Requests first, where you see it as it would go. The app asks the same again once you approved it. You can
    let them go without asking for 30 days, for your own network and for outside apart.
- **The words, not the meaning:** other forms of a word and small misspellings are found, `film` doesn't find "movie".
- **Before the first search** tealeaves prepares the messages. On Careful your own model reads each one, the newest first, which can take
    days with many messages. The app can search what is ready, and the Apps page says how far back that is. Where your own model doesn't read
    them, as on As written, it takes minutes. It needs about 320 MB on the disk for each million messages.
- **Changing the privacy level to or from As written** stops these searches at once, until the messages are prepared for the new level.

## Checks by the reviewing model

Two models that agree show that a reading is consistent, though not that it is right. An AI client that you connect can act
as the second one: it labels conversations, rates people and compares summaries, and the Checks page sets its answers beside
your local model's.

1. In Settings, Sharing, Checks by the reviewing model, switch on the kinds you want.
2. On the Apps page, make a token with Checks by the reviewing model.
3. On the Checks page, open a check and copy the prompt it shows into your client. tealeaves never starts the client itself.
4. Approve the first task of each kind on the Requests page.

What exactly goes out is in [privacy](../reference/name-checks.md#the-reviewing-models-check-tasks), and what an agreement means is in the
[metrics reference](../reference/metrics-reference.md#check-status-built-in-36).
