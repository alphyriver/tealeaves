# Ask

Answers to questions about your chats, in a few sentences, with the conversations behind them.

![An answered question: the answer, then the conversations it came from, with their dates and summaries](../assets/ask-light.png#gh-light-mode-only)
![An answered question: the answer, then the conversations it came from, with their dates and summaries](../assets/ask-dark.png#gh-dark-mode-only)

## Where it is

**Ask** is in the menu, under Explore. In the [demo](../install/demo.md) you can read examples, but not ask a question of your own.

## Ask a question

1. Write the question in your own words, for example "When did we last talk about moving?" It can have up to 500 characters.
2. If you can, choose a person under **Conversations with**, or a **From** and **To** date. The answer then reads only those
    conversations. A person means your one-to-one chats with them.
3. Press **Ask**. The question goes ahead of other work for the model. Its page shows the answer when it is ready.
4. Open a conversation under **From these conversations** to check the answer.

Your questions stay on the page until you delete them. Forgetting a person or deleting a chat also deletes the questions whose
answers read those conversations. When summaries that an answer read were written again since, its page says so and may offer
**Ask again**.

Good questions are about what was said: what was planned, when something came up, who recommended something. For how often or how
fast you write, [a person's page](person.md) has exact counts.

## What it needs

- A language model and a search model: [four ways to set up](../install/setups.md) says where they can run. The search model has to be on your
    own network.
- Conversation summaries. Only one-to-one conversations have them: those with people you track, unless you have everyone
    summarised. Group chats have none, so Ask doesn't read them. The page says how many of your conversations it can read.

Chats and people you keep out are never read.

## Who reads your question

Your own model answers, never the outside model that you can set up for other jobs. With both models on your own network,
nothing leaves it. Only without a model of your own [can the outside one answer](#without-a-large-model-of-your-own).

- **The language model** may run outside your network. It then gets the question and the summaries with stand-ins for the names the app finds, but a name [can be missed](../reference/how-names-are-replaced.md#known-limits).
- **The search model** may not, because it reads the real names. If it is outside, or tealeaves can't tell where it runs, every
    question is refused and nothing is sent to it.

[Asking about your chats](../reference/privacy.md#asking-about-your-chats) has the details.

## Without a large model of your own

`LLM_READER=none` in `.env` says that you have no large model of your own, for example because you have no graphics card. Only then
can the [outside model](../guides/outside-models-and-mcp.md#send-a-job-to-an-outside-model) answer questions. Choose it for
**Questions you ask** in Settings, Sharing, under **Where each job runs**.

- **What leaves:** your question, and the summaries that fit it, by default at most 12. They go as the
    [privacy level](../reference/how-names-are-replaced.md#raising-a-level-and-going-back) says: with stand-ins for the names the
    app finds, unless you chose As written.
- **Your OK:** the question's page first shows exactly what would go, with **Approve** and **Decline**. Approve lets your questions
    go for 30 days. You can stop that on the Requests page.
- **What stays home:** the search for those summaries. So you still need the search model, which
    [runs without a graphics card](../install/setups.md#search-without-a-graphics-card).
    Your messages don't go anywhere to be searched.
- **On the levels Careful and My own decision** you first say in Settings that the checks
    [go without your own model](../reference/how-names-are-replaced.md#without-a-model-of-your-own). On Careful, questions then wait
    until the other checks catch enough names. On My own decision, switching off the extra check alone does too.

How good such answers are hasn't been measured. Once you set up a model of your own, it answers again.

## How far to trust it

An answer rests on the summaries, by default at most 12 of them, and not on the messages themselves. So it can miss a detail that a
summary leaves out, or a conversation that wasn't among the closest. The question's page tells you more:

- **How much it could look at,** for example "Read 4 of 10 conversations with a summary. 2,390 more have none." The numbers are of
    the person and dates you chose, when it was answered. Groups count among those without a summary, also the ones you share with
    the person. Chats and people you keep out are in no number. Answers from before tealeaves kept these numbers don't have the line.
- **The answer names no conversation.** The page says to treat it as unsupported.
- **Nothing was read.** No conversation with a summary matches your choices. Widen the dates, or choose another person.

"Nothing found" in few conversations doesn't mean that it isn't there. **Search the messages instead** looks for the question's
words in the messages themselves, in groups too, and starts with the person you chose. Like any [search](search.md), it is then
among your recent ones.

## What it can't do yet

Ask isn't a chat: each question stands alone, and it doesn't remember the one before. It can't count messages or read group
chats. [Search](search.md) finds the exact words of a message, in groups too.

**Next:** [Search](search.md) has the other ways to find something.
