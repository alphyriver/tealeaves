# A person's page

Everything tealeaves knows about your contact with one person: when you talk, about what, and what is still open.

![Part of a person's page: a dot for each message by date and time of day, then bars that compare the two sides](../assets/person-light.png#gh-light-mode-only)
![Part of a person's page: a dot for each message by date and time of day, then bars that compare the two sides](../assets/person-dark.png#gh-dark-mode-only)

## Where it is

Open **People** and select a name. The page has the people you track first, then everyone else in a table that you can search,
filter and sort. Names on other pages lead to the same place.

## Choose who to track

Press **Track** on the person's page, or select several people on People. Start with one or two, and add more later.

By default, a language model writes summaries, suggested follow-ups and ratings only for the people you track. **Who gets summaries**, under
Settings, Analysis, can include everyone, which takes much longer. The mood of messages is scored for everyone, tracked or not, and
so are emotions if you turned them on.

## What the page shows

The box at the top [searches your messages](search.md) and shows the conversations with this person first.

**On this page** lists the parts. A part without data is left out.

| Part | What it answers |
|---|---|
| **Where you left off** | What was your last conversation about? |
| **Follow-ups** | What is still open between you? |
| **Recent conversations** | What did you talk about before that? |
| **The years together** | How did your contact change over time? |
| **What you talk about** | Which topics come back, and when? |
| **Communication patterns** | When do you talk, and who writes, asks and starts more? |
| **How the models read them** | How do they come across in their messages to you? |

Green is always you, and brown is always the other person.

In **The years together** you can add a life event, such as a move or a new job. It marks the charts, so that a change has a
reason beside it. All of them are on the **Life events** page.

## Names, merging and forgetting

At the end of the page you can:

- **Save nicknames** that you use for them. They are replaced too when text leaves your server.
- **Merge** two copies of the same person.
- **Forget** them. This deletes your chats with them, their messages in group chats, your questions about them, and what was
    made from all of those. It can't be undone.
    [Forgetting someone](../reference/forgetting.md#forgetting-someone) says what goes and what stays.

**Keep out**, at the top, leaves someone out of the analysis. It deletes no messages, but it deletes their profile picture at
once. **Undo** doesn't bring the picture back; a later Telegram pull can.

## What it needs

Counts and charts need only an [import](../guides/importing.md). Summaries, topics, suggested follow-ups and most of How the models read
them need a [language model](../install/setups.md), and that you track the person or have everyone summarised. Ratings also need
about 2,000 words from them in your one-to-one chat in the last 180 days. Both numbers are under Settings, Analysis.

## How far to trust it

The tag beside a heading says how that part was made:

- **Counted**: from your messages, with no model involved.
- **Model, not checked**: read by one model.
- **Read by two models**: a score that both gave is compared beside it. If the two agree, they are consistent, but that
    doesn't make them right.

**How this was made**, under a part, names the model and the run. A rating describes how someone writes to you. It doesn't say who
they are, and it isn't a diagnosis. The
[metrics reference](../reference/metrics-reference.md#where-reading-people-from-chats-is-weak-evidence) explains the limits.

**Next:** [your own page](you.md), or [the conversations](conversations.md) behind the summaries.
