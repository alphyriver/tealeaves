# How names are replaced

What tealeaves does to a text before it goes to an outside model, a connected app, or a model of yours that isn't on your network.

People become stand-ins such as `Person_017`, the same one each time, and you are always `Self`. Organisations become `Org_004`,
places other than countries `Place_003`, and numbers become `[PHONE]` and the like. An answer that comes back is turned into names
again on your server, and only when you look at it.

## What is looked for

Four passes read each text, one after the other:

1. **Names the app knows:** your contacts' names with their parts, usernames and nicknames, the names of people you merged, and your
    own. [Most names of people you forgot](forgetting.md#their-name-in-other-peoples-messages) are found too, by their hashes, and
    become `[NAME]`.
2. **Patterns, and names that a program finds:** email addresses, links, phone numbers, street addresses, codes and dates. Then
    Presidio looks for names, places and organisations, and so does the [name-detection model](../guides/name-model.md) once you
    turn it on.
3. **What your own model still finds** (the extra check): it lists anything else that could say who it is. What it finds is replaced
    in later texts too. This one doesn't run when your own model is outside your network.
4. **Words with a capital** that aren't ordinary English words become `[NAME]`, as they can be the name of someone who isn't a
    contact. In other languages this replaces many ordinary words too, so what a model writes from that text can be poorer.

A name that the app knows is also found with other spaces, dashes or dots between its words, with separate accents, with a digit
right beside it, or next to Chinese, Japanese, Korean or Thai. Very short names are an exception, and a misspelt one isn't found.
[The checks in detail](name-checks.md) has the exact rules.

**Requests, Review the names found** shows what the checks found. Where they replace ordinary words, you can retire those finds and
bring them back later.

## When text has to wait

On the privacy level Careful, where every install starts, conversations and summaries go to an outside model or a connected app
only while every privacy check passes. Requests, Privacy checks lists them:

- at least 95% of 100 or more names in your own chats were caught, in a measurement of the last 30 days
- the name-detection model and the extra check are on and work, and so does Presidio, unless you switched it off
- your own model is on your network, unless you [have none](#without-a-model-of-your-own)

While one of them fails, requests wait and go on by themselves later. A connected app still gets scores, counts and dates, without
quotes, summaries or topic names. It gets nothing at all while Presidio or the name-detection model is on and doesn't work. Just
before anything goes, tealeaves looks again whether someone in it was forgotten or kept out.

[The name-detection model](../guides/name-model.md) says how to measure, also with few chats.

### Without a model of your own

The extra check needs a large model of your own. If you have none, for example because you have no graphics card, text can leave
without that check, on the same level Careful:

1. Set `LLM_READER=none` in `.env` and run `docker compose up -d`.
2. In Settings, Sharing, under **Privacy checks**, switch on **I have no model of my own: go without the extra check**. It asks
    for your password, or a new sign-in.
3. [Measure](../guides/name-model.md#train-it) how many names the other checks catch on your own chats. Text leaves once that is 95%
    too. A figure from before doesn't count, and a name model trained [in groups](../guides/name-model.md#with-few-chats) is trained
    again for a new one.

- **What it costs:** a name that only your own model would have found stays in the text. The
    [name-detection model](../guides/name-model.md) has to be on.
- **Your own model is down or comes back:** it never starts this way by itself. Once you take `LLM_READER=none` out, all the checks
    are asked for again, and nothing leaves until you have measured with them.
- **Connected apps** go by it too.

### My own decision

Settings, Sharing has three privacy levels, and a choice for the outside model and another for all connected apps together. On
**My own decision**:

- The names and numbers that the same checks find still become stand-ins.
- Text also goes while too few names were caught on your chats, while that figure is old, or while there is none.
- A check that is on still has to work. One that you switched off isn't asked for, so fewer names are found.
- What holds on every level stays: nobody you forgot or kept out is sent, the first request of each kind asks, and the monthly budget
    and the list of what was sent go on.

### As written

On this level nothing is replaced and nothing is checked. Real names, numbers and messages go to the outside model or to your
connected apps, and that includes what other people wrote to you. Raise it only for a provider you would hand the chats themselves.

- **People you forgot or keep out** still aren't sent, and their names in other people's messages become `[NAME]`. So such a gap can
    say that somebody was left out. When one of them shares a name with a contact, that contact can become `[NAME]` too.
- **Some of their names can stay,** as no other check reads the text:
    - a first name or surname that is also an ordinary word, such as Grace, Ben or Tan, where it stands alone
    - a name that is written together with something else, such as "miloquorvix" or "#MiloQuorvix"
    - a first name of two letters, such as Bo, and after Forget the number of someone who was saved without a name
    - of people you forgot before 0.14.0, also a name typed without its accents, a whole name of ordinary words, such as Will Young,
        and a name that only their chat had
- **The first request of each kind** still asks, and shows the text with its names.
- **Connected apps** still ask with stand-ins such as `Person_017`, and each answer says whose they are.
- **An app that you let [search your messages](../guides/outside-models-and-mcp.md#let-an-app-search-your-messages)** gets them as written, and finds
    someone by their name too. What was prepared on this level is deleted when you leave it, and no search reads it from that moment.
- **The reviewing model's label tasks** keep the stand-ins and their checks.
- **Forget and delete** say that text left as written, as they can't take it back.

### Raising a level, and going back

What has left can't be taken back, so raising a level asks for your password, and so does switching a check off on
My own decision, and for connected apps on As written too, as their label tasks go by the checks. With single sign-on you sign in there again, which counts for 10 minutes from then. A provider that doesn't say
when you signed in can't be used for it: take the built-in admin, or the line below. While a level is raised, Settings, Requests and
Status say so at the top, with a button back to Careful. That holds from the next request on, also for a job that is running. A text
that was made ready before is made again.

An approval for 30 days counts on the level that the request was made on.

Whoever runs the server can set a level in `.env`, which then can't be changed on the page. To go back, set it to
`careful` there:

```
TEALEAVES__ANALYSIS__OUTSIDE__PRIVACY_LEVEL=own_decision
TEALEAVES__MCP__PRIVACY_LEVEL=careful
```

Any other word counts as `careful`, and Status says so.

## Your own model

On your own network it reads the real names, unless you choose stand-ins under Settings, Models. At any other address, or while
tealeaves can't tell where it runs, it reads stand-ins. Two things are then different from an outside model: the extra check doesn't
run, and no measurement or approval holds the text back. So a name that the app doesn't know is missed more easily.
[When your own model is outside your network](own-model-outside.md) has the rest.

## Known limits

- **A name can be missed.** Most often it is one that the app doesn't know, written all in small letters, all in capitals, or in a
    script without capitals, such as Chinese, Thai or Arabic.
- **Some words stay as they are,** also where they are a stranger's name: ordinary English words, countries, days and months (April,
    June and May), titles, and the app's own words such as Claude. Words that are mostly names, such as Grace and Will, are replaced
    where they have a capital.
- **Stand-ins hide who it is, not what happened.** A detailed story can still point to a person.
- **No test shows it for your chats but one of your own.** The built-in test set has 20 invented lines, and all of its 26 names and
    numbers were caught. `anonymiser-eval --archive` measures your own chats, and nothing leaves for that.

## Patterns for a country

The general patterns (emails, URLs, phone numbers with a country code, payment card numbers, street addresses, codes and dates) work anywhere. A country's own
patterns, such as its ID numbers, are used only when you list it, because they would replace ordinary numbers elsewhere. Set
`anonymiser.regions` in `config.yaml`, or `TEALEAVES__ANONYMISER__REGIONS` in `.env`, to a list of codes:

| Code | Country | What it adds |
|---|---|---|
| `sg` | Singapore | Towns, each one always the same place stand-in however it is written; phone numbers, also with letters written onto them ("hp91234567"); NRIC and FIN; postal codes, also as "sg560123"; block and unit numbers |

Other countries have none of their own yet. They are written in `app/tealeaves/privacy/anonymiser.py`, and adding one is a small
change.

**Next:** [what leaves your server](privacy.md), or [forgetting and deleting](forgetting.md).
