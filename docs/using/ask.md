# Ask

Answers to questions about your chats, in a few sentences, with the conversations behind them.

![An answered question: the answer, then the conversations it came from, with their dates and summaries](../assets/ask-light.png#gh-light-mode-only)
![An answered question: the answer, then the conversations it came from, with their dates and summaries](../assets/ask-dark.png#gh-dark-mode-only)

## Where it is

**Ask** is in the menu, under Explore. In the [demo](../install/demo.md) you can read examples, but not ask a question of your own.

## Ask a question

1. Write the question in your own words, for example "When did we last talk about moving?" It can have up to 500 characters.
2. If you can, choose a person under **Conversations with**, or a **From** and **To** date. The answer then reads only those
    conversations.
3. Press **Ask**. The question goes ahead of other work for the model. Its page shows the answer when it is ready.
4. Open a conversation under **From these conversations** to check the answer.

Your questions stay on the page until you delete them. Forgetting a person or deleting a chat also deletes the questions whose
answers read those conversations. When summaries that an answer read were written again since, its page says so and may offer
**Ask again**.

Good questions are about what was said: what was planned, when something came up, who recommended something. For how often or how
fast you write, [a person's page](person.md) has exact counts.

## What it needs

- A language model and a search model: [three ways to set up](../install/setups.md) has both. The search model has to be on your
    own network.
- Conversation summaries. Only one-to-one conversations have them: those with people you track, unless you have everyone
    summarised. The page says how many can be searched so far.

Chats and people you keep out are never read.

## Who reads your question

Only your own model answers, never the outside model that you can set up for other jobs. With both models on your own network,
nothing leaves it.

- **The language model** may run outside your network. It then gets the question and the summaries with stand-ins for the names the app finds, but a name [can be missed](../reference/how-names-are-replaced.md#known-limits).
- **The search model** may not, because it reads the real names. If it is outside, or tealeaves can't tell where it runs, every
    question is refused and nothing is sent to it.

[Asking about your chats](../reference/privacy.md#asking-about-your-chats) has the details.

## How far to trust it

An answer rests on the summaries, by default at most 12 of them, and not on the messages themselves. So it can miss a detail that a
summary leaves out, or a conversation that wasn't among the closest. Two signs tell you more:

- **The answer names no conversation.** The page says to treat it as unsupported.
- **Nothing was read.** No conversation with a summary matches your choices. Widen the dates, or choose another person.

## What it can't do yet

Ask isn't a chat: each question stands alone, and it doesn't remember the one before. It can't count messages or read group
chats. [Search](search.md) finds the exact words of a message, in groups too.

**Next:** [Search](search.md) has the other ways to find something.
