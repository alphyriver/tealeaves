# Switching a model

How to put another reading or search model in place, what that makes again, how long it takes, and how to go back.
[Compare two models](tuning-models.md#compare-two-models) first if you aren't sure that the new one reads better.

## Put another model in place

1. Set the model in `.env`: `LLM_READER` for the reading model, `LLM_EMBED` for the search model. The search model must
    give 1,024 dimensions.
2. Run `docker compose up -d`. With [`app/docker-compose.yml`](older-installs.md), change the `local-reader` or
    `local-embed` entry in LiteLLM's file instead, and run `docker compose restart litellm`.
3. Open Settings, Models. It names the new model within a few minutes, and [**Test this model**](tuning-models.md#test-a-model)
    says whether it works.

While results of the earlier model are left, the Models page and Status name both models and say how many conversations
that is.

A newer version of the same model counts as another one where the model server says which version it has, as after
`ollama pull`.

## What is made again

| Result | Another reading model | Another search model |
| --- | --- | --- |
| Summaries | Only if you choose it | Stay |
| Topics, follow-ups and ratings | For each person after their summaries, or when new conversations with them come in | Stay |
| Your own profile | After the summaries, or with the next new conversations | Stays |
| Search index of the summaries | Stays. A summary that is made again is indexed again | By itself, in the background |
| Index of your messages by meaning | Stays | By itself with a graphics card. Without one, when you press **Start** |
| Answers to earlier questions | Stay | Stay |
| Moods and counts | Stay | Stay |

New conversations are read by the new model from the start.

### After another reading model

No summary is made again by itself, as a long history can take days. **Make the summaries again**, on the Models page, first
says how many there are and about how long they take. **Keep the summaries as they are**, on Status, stops Status from asking. The
Models page can still make them again later.

There is one exception. When the new model runs [outside your network](../reference/privacy.md#how-pseudonymising-works), it
reads stand-ins, and every summary written from real names is then made again without asking, the next time messages
are imported for its chat. Status says so. It has no button to keep them, but **Hide this** puts the notice away. The same happens on the way
back.

While the app can't tell where the new model runs, it reads stand-ins too, but the summaries already there stay. Settings,
Models says what to check.

If topics, follow-ups, ratings or your profile go to an outside model, they follow there for each person whose summaries
are made again, which can cost money. The page says for how many people before you confirm.

An old summary stays on the pages until its new one is there. A conversation's page names the model that wrote its
summary, and on a person's page **How this was made** names the models behind each section.

New conversations go first while the rest is made again. If the new model can't summarise a conversation, the old
summary stays, and the Models page goes on counting it.

Up to 0.12.0, tealeaves didn't record which version of a model wrote a summary, only its name. So after the update it can
tell that such a summary is by another model, but not that it is by another version of the same one.

### After another search model

The worker notices it within five minutes and starts the index again. Until that is done, a question finds only the
conversations that the new model has indexed, and the Ask page says how many those are. The earlier model's part of the
index isn't searched, as the two can't be compared. Your messages are indexed again after that, newest conversations first.

## How long it takes

- **Summaries** take about 13 seconds each with a 14B model on a recent graphics card, so 1,000 take about 4 hours and
    10,000 about a day and a half. On a processor each can take minutes. The Models page goes by your own recent
    summaries. If model jobs have set hours, they run only in those.
- **The search index** is much quicker, as the model writes nothing. For your messages, see
    [indexing by meaning](requirements.md#indexing-by-meaning).

## Go back

Put the old line back in `.env` and run `docker compose up -d`.

- **Reading model:** what the old model wrote counts as current again. Summaries that were still waiting to be made
    again are left as they are. Those the other model had already written stay, and the Models page offers to make them
    again with the old one. The old text itself is kept only where its run was pinned.
- **Search model:** the conversations that the other model had indexed are indexed again, and the rest is used as it is.

**Next:** [testing and tuning models](tuning-models.md), to check the new one or make it faster.
