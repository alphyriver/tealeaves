# Search

How to find a conversation you only half remember, a person or a chat.

## Where it is

| You look for | Go to | It looks at |
|---|---|---|
| Something that was written | **Search** in the menu, or the box on the **Overview** and on a person's page | The words of your messages and, with a search model, their meaning, in one-to-one chats and groups |
| An answer from what you talked about | **Ask** | The meaning of the conversation summaries |
| A person | **People**, "Find a person", under Everyone else | Names, and the nicknames you saved |
| A chat | **Chats**, "Find a chat" | The chat's title |
| A conversation by its date | **Chats**, then the chat | The list of its conversations, newest first |

## Find a conversation by its words

1. Type the words you remember, such as `dentist station`. Capital letters, accents and vowel signs don't matter.
2. If you think you know who it was, choose them under **Start with**. Their conversations and the groups you share come
    first, and those with other people follow. A wrong guess hides nothing.
3. Press **Search**. Each result has the messages that match, with your words marked.

**Read the conversation** opens it at that message. **Follow up** saves a [follow-up](overview-and-follow-ups.md#use-a-follow-up)
from the message, in one-to-one conversations.

| You type | It also finds |
|---|---|
| A word in one form, such as `moved` | Its other forms, such as "moving", in about 30 languages |
| A misspelt word, such as `dentsit` | The words you may have meant, the rarest first |
| Several words | Conversations with most of them, when none has them all |
| `"see you at the red boat"`, in quotes | Only these words in this order, in one message |
| A person's name and a word | Your one-to-one conversations with them, though the name is in no message |
| 爬山, or another script without spaces | The letters inside a longer row |

When no conversation has your words, the page says so and shows the closest ones it has, three at most.

## Choose a year

Over the results is a button for each year in which conversations have your words, the newest first, with their number: "2024, 12". Press
one to see only that year, in **Close in meaning** too, and **All years** to go back. With one year only, there are no buttons.

- A conversation belongs to the year it began in, in the app's [time zone](../install/settings.md).
- Where the page shows "The 10 that fit best" without saying of how many, the years have no numbers. They are then those with all of your words, and for
    something in quotes, those with its words, though maybe not in that order.
- **Search**, or Enter in the box, looks at all years again. The year isn't kept with your recent searches.

## Find it in other words

With a [search model](../install/local-models.md) on your own network, the page also has **Close in meaning**, under what has your words: `film` can
find a message about a movie, also in another language. Without a graphics card, press **Start**
in Settings, Models first.

- It always shows the five closest conversations there are, also when none is about what you typed. So look at them before you rely on
    one. Only the lists above it say whether something has your words.
- It leaves the lists above it as they are, and has nothing that is in them already.
- A line that stands in five or more conversations, such as "haha ok", doesn't count for it.
- While the messages are still being read, the page says how far back it looks. The newest are read first.
- If the model takes longer than a moment, what has your words comes first, and **Close in meaning** is filled in below it. That needs JavaScript.
- For something in quotes it isn't used, as you asked for exactly those words.

We tested it on invented messages only, and how well it does on yours can differ.

## Search for the same again

Press the search box, or the Down key in it, and your last 10 searches open under it. Press one to search for it again, or
**Remove** to take it off the list. As you type, only those that fit stay, without **Remove**. Enter always searches what is in the box, unless you went to a row with the
arrow keys.

The list belongs to your account and is the same on your phone and computer. No other account sees it, the admin's included.
**Stop keeping my searches**, under the list, deletes it and keeps nothing from then on. The same switch is in **Settings**, **Account**.
An account that only reads finds it on the Search page. While there is nothing to show, the box opens no list.
Without JavaScript, **Recent searches** on the Search page opens the list.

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

Ask goes by meaning, so your words don't have to be the ones in the chat.

## Search from an AI client

A connected AI client has a search tool that lists the closest conversation summaries, with stand-ins for the names the app finds, but a name
[can be missed](../reference/how-names-are-replaced.md#known-limits). It asks about a person by their
stand-in: a name finds nothing by itself. A summary that is still being prepared for it can't be found yet. Its token
needs "Summaries and search", and the privacy checks have to pass. It searches the words of your messages only if you
[let it](../guides/outside-models-and-mcp.md#let-an-app-search-your-messages).
[Outside models and AI clients](../guides/outside-models-and-mcp.md#connect-an-ai-client) explains how to connect one, and what
leaves your server when you do.

## What it needs

Search by words, and finding people and chats, need only an [import](../guides/importing.md) and no language model. After a first import
the words are made ready in the background. Until then the Search page says how many messages are ready.

**Close in meaning** needs a search model on your own network that has [read your messages](../install/requirements.md#indexing-by-meaning). It
needs no other model, and [no graphics card](../install/setups.md#search-without-a-graphics-card).
While the search model is outside your network, or can't be reached, you get what has your words.

Ask needs a language model, a search model on your own network, and summaries. It finds only one-to-one conversations with people
you track, unless you have everyone summarised. It is off while the search model is outside your network, or tealeaves can't
tell where it runs. [Four ways to set up](../install/setups.md) says where both can run. The Ask page says how many conversations can
be searched so far.

## What happens to what you type

Your words go to your own server, and from there only to the search model, if you have one: it has to be on your network, which is
asked each time. For that they wait in the database until the model has answered, [for a minute at most](../reference/what-is-kept.md). They are not in the page's
address, so your browser's history doesn't have them, and no log does, as long as you don't turn on Postgres' own log of slow
queries. The server keeps your last 10 searches, without the person you chose, unless you switch that off. Forgetting a person or
deleting a chat deletes the searches of every account, and no nightly backup has them. The tab keeps your last search until you
close it, sign out or someone else signs in, so that **Back** brings the results again.

## How far to trust it

The page says how many messages it looked at, unless counting them takes too long, and how many chats and people were left out
because you keep them out or tealeaves doesn't read them. Nothing found means that nobody wrote these words in those messages. It
doesn't mean that you never talked about it: they may have used other words, or a voice message or picture, which can't be searched.
**Close in meaning** may have it in other words, but it can't tell you that nothing is there.

Ask looks at summaries, not at messages. A detail that the summary leaves out can't be found, and the closest match isn't always
a good one.

## What it can't do yet

Without a search model, search goes by words alone: `film` doesn't find "movie". You can choose a year, but no other dates. Of a text with many
words, it uses the 12 rarest. A search that takes longer than 3 seconds is stopped. For something in quotes, the page
then shows what it found by that time and says so.

**Next:** [Ask](ask.md) in detail, or [how conversations are split](conversations.md#what-a-conversation-is).
