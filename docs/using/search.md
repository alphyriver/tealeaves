# Search

How to find a person, a chat or a conversation. There is no search page in tealeaves yet: each kind of search is where you need it.

## Where it is

| You look for | Go to | It looks at |
|---|---|---|
| A person | **People**, "Find a person", under Everyone else | Names, and the nicknames you saved |
| A chat | **Chats**, "Find a chat" | The chat's title |
| Something you talked about | **Ask** | The meaning of the conversation summaries |
| A conversation by its date | **Chats**, then the chat | The list of its conversations, newest first |

## Find a person or a chat

Type a part of the name and press **Find**. Capital letters don't matter. The search stays while you filter the list or go to
another page of it.

"Find a person" doesn't look through the people you track. For those, select **See all** under Tracked. Someone you keep out is
found once you choose **Kept out** above the list.

## Find a conversation by what it was about

1. Open **Ask** and write what you remember, such as "Who recommended a dentist?"
2. If you know them, choose the person and the dates. This helps most when you have many chats.
3. Open the answer. **From these conversations** lists those it used. Under those, **Show the other conversations it read** has the
    next closest ones.

The search goes by meaning, so your words don't have to be the ones in the chat.

## Search from an AI client

A connected AI client has a search tool that lists the closest conversation summaries, with stand-ins for the names the app finds, but a name
[can be missed](../reference/privacy.md#known-limits). Its token
needs "Summaries and search", and every privacy check has to pass.
[Outside models and AI clients](../guides/outside-models-and-mcp.md#connect-an-ai-client) explains how to connect one, and what
leaves your server when you do.

## What it needs

Finding people and chats needs only an [import](../guides/importing.md). Search by meaning needs a language model, a search model
on your own network, and summaries. It finds only one-to-one conversations with people you track, unless you have everyone
summarised. It is off while the search model is outside your network, or tealeaves can't tell where it runs. [Three ways to set
up](../install/setups.md) has both models. The Ask page says how many conversations can be searched so far.

## How far to trust it

Finding a name is exact. Search by meaning looks at summaries, not at messages. A detail that the summary leaves out can't be found,
and the closest match isn't always a good one. No result doesn't mean that it was never said.

## What it can't do yet

You can't search the messages for a word or a phrase, or search inside group chats. To look for a word in one conversation, open it
and use your browser's own search on each of its pages. For a word in any chat, use the search in Telegram itself.

**Next:** [Ask](ask.md) in detail, or [how conversations are split](conversations.md#what-a-conversation-is).
