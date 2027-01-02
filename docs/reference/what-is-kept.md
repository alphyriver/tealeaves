# What is kept on your server

What tealeaves stores, how it is protected, and who can read it there.

It keeps what you import (messages, chat titles, people's names, usernames and Telegram ids), what is made from it, and people's
profile pictures. [Forgetting and deleting](forgetting.md) says how any of it goes.

## How it is protected

| Protection | Status |
|---|---|
| Postgres and the import inbox on an encrypted disk | Yours to set up on the server |
| Pseudonym real values encrypted with their own key | Built |
| Secrets as files with tight permissions, mounted read-only, each service getting only the files it reads | Built (`tools/make_secrets.sh`, #208) |
| Web app only reachable through your [reverse proxy](../guides/reverse-proxy.md) (`API_TRUSTED_PROXIES`, `API_AUTH_HEADER`) | Built; off until you set them |
| Telegram login session encrypted | Built (only if you turn on the API pull) |
| An outside model's key from Settings encrypted with a key of its own | Built (only if you add one) |
| Nightly `pg_dump` backups encrypted with age to a public key, so the server can't read them ([backups](../guides/backups.md)) | Built; each night fails, and Status says so, until `BACKUP_AGE_RECIPIENT` holds the public key |

Back up `pseudonym.key`, `session.key` and `sealing.key` separately ([how](../guides/backups.md#keeping-the-keys)). Without them the pseudonym
table, the Telegram login, the address of the reminder's service and an outside model's key from Settings can't be read.

## What the dashboards can read

They show numbers, counts and labels on your network, and people by name. The `grafana_ro` database role reads only the views in
schema `grafana`, not the tables: message counts and word counts, metric rollups, trait scores, follow-ups and topics as counts,
session moods, import and job status, the check reports, and the name of your time zone. Messages, follow-ups and moods from a chat
that is kept out, skipped or deleted leave the charts at once.

It can't read message text, summaries, topic names, follow-ups' text, the quotes a model gives as evidence, notes, life events'
text, error text, any other setting, pseudonyms, embeddings, the index of the words in your messages, what connected apps may search, payloads waiting for approval,
what you searched for, an outside model's answers kept for a job, mood check-ins, hand labels, your ratings of people, profile pictures, your questions,
what you wrote on Findings, or the sign-in tables. A new table stays out of Grafana until a migration adds a view for it.

## The index of words

Search by words uses an index of the words in your messages. It holds the words of every few neighbouring messages, not in their
order, and how often each word comes up. Of a very long message, only the first 50,000 characters are in it. The words of a message
are in it as written, without accents and vowel signs. The worker makes it on this server without a model, and nothing from it goes
to connected apps, outside models or the dashboards. Service messages, chats that are kept out or not read, and what people you keep
out wrote in groups aren't in it. Only the Search page uses it. What you type there is in no address or error, and in no log unless
you turn on Postgres' own log of slow queries. Your browser's tab keeps the last search until you close the tab, sign out or someone
else signs in.

## What connected apps may search

While you let an app [search your messages](../guides/outside-models-and-mcp.md#let-an-app-search-your-messages), the server keeps them a second
time as the app may read them: with stand-ins, or as written on that privacy level, without the names of people you forgot or keep out. With
them are an index of their words and a keyed hash of each name that was looked for. They go with the messages, in the same step: with Forget,
Delete, keeping someone or a chat out, and an edit. Forget also takes every conversation in which the person was named. When no token may search messages any more, and when
you go to or from As written, all of it is deleted at once. If something reads it at that moment, the worker deletes it right after, and no search reads it in between.
It is in no nightly backup, and the dashboards' role can't read it. What an app searched for isn't kept: the list of calls says only how long it was.

## The index by meaning

For the same passages of a few messages, the server keeps what the search model made of them: 1,024 numbers each, which can give away
what was written, so they are treated like the messages. They go with the messages, in the same step: with Forget, Delete, keeping
someone or a chat out, and an edit. They are in no nightly backup, no connected app or outside model gets them, and the dashboards'
role can't read them. Only the Search page uses them, for **Close in meaning**. A line that stands in five or more conversations isn't in what
the model gets. Beside them are the numbers for 20 ordinary questions, such as "plans for the weekend", which are the same for everyone.

What you type on the Search page goes to the search model too. The web app writes it to the database, the worker asks the model and puts
numbers in place of the words, and the web app deletes the row as it reads it. One that nobody reads is deleted within a minute, by the web
app or the worker. If both stop before that, it is deleted when one of them starts again. Signing out takes the account's own, and a Forget
or a deleted chat takes all of them. They are in no nightly backup, log or error, and the message to the worker has only the row's id.

## Recent searches

The server keeps the last 10 searches of each account: the words and the time, not the person chosen or what was found. One stays
until ten newer ones push it out. Only that account sees them, and the pages ask for them when the search box is used. They are in
no nightly backup, no connected app or outside model gets them, and the dashboards' role can't read them. Each account can remove
one, clear them all or switch this off, which deletes them. Forgetting a person and deleting a chat delete those of every account,
as a name can stand there in any spelling; a search made while that runs isn't kept. They are also deleted when an account is turned
away, and when the built-in admin or single sign-on, by which it signs in, is turned off in Settings. Keeping someone out deletes
none. The demo is one account for every visitor, so it keeps none and shows three invented ones.

## Your own names

The names and usernames of your own accounts are kept as they are written, in a table of their own (`own_names`) that the
dashboards' role can't read, so that they can be replaced with Self (#548). They come from the account information in a full JSON
export and from the Telegram account you connect. Nothing new is asked of Telegram for it.

- An earlier name stays when you change it or disconnect the account, as your older messages still have it. Deleting a chat doesn't
    remove it either. No page removes one.
- An export that was imported before 0.13.0 counts too, as long as it is still in the inbox's `done` folder. Otherwise upload the
    same export again: nothing is imported twice, and the Import page says when it learned your name from it.
- An HTML export and an export of one chat have no account information. There the sender who was taken to be you counts. From an
    export of one chat, that name goes when you delete the chat.
- An export's account information is kept before you say
    [whose export it is](../guides/importing.md#an-export-from-another-account). While that account is someone else here, its names
    get that person's stand-in instead of Self (#550), so they are replaced either way. If you delete that person's last chat before
    you answer, the names stay, as the account may be yours, and are replaced with Self from then on. The name that an HTML export
    or an export of one chat asks about is kept then in the same way. They aren't listed as your names, and go once that person is
    here again and is deleted after a no, or forgotten. Forgetting anyone of the same name takes them too, whichever kind of export
    that person came in, as nothing says who is who. Names of your own accounts stay, and so do those of someone else who is still
    here.
- An account of yours that you forgot as a person isn't kept.
- When you say that someone is you, what they are called here is kept too, as a name of yours. When you take them back (Settings,
    Account, **This isn't me**, #547), their names are theirs again and get their stand-in. A nickname that came with them stays
    yours, as nothing says whose it was, and is still replaced with Self.
- Parts of these names count too, as for a contact, and so do parts of the names you add under Settings, Account, but only where a
    text writes them with a capital, as one can be a word such as "Dad". One of ordinary words only, such as "My Other Phone", is
    matched whole. A nickname of yours is matched whole only.
- Someone else can have one of your names. Once a check finds their whole name, it is replaced whole in the other texts of the same
    request too, also in lower case. In the text where it was found, the part you share can read Self, as a part shared with a
    contact reads as that contact's stand-in.
- While you have set no name, the app calls you Me, and your own model can write that in a summary. Where a summary, a reading or a
    follow-up goes out with stand-ins, it says Self instead.
- When you train the name model, your names are marked as names in the messages it learns from, as your contacts' are.

## Profile pictures

The Telegram pull also fetches profile pictures, over the connection it already has to Telegram: your own and those of the people
you track. If summaries are written for everyone (Settings, Analysis, Who gets summaries), it fetches one for everyone whose
one-to-one chat is analysed. People you keep out or have forgotten are never asked about.

- **What is kept:** Telegram's small version (160 pixels), its Telegram photo id and when it was fetched, in the `person_photos`
    table, or in S3 if you choose ([how](../guides/pictures-in-s3.md)). Only JPEG and PNG up to 64 KB are accepted. A picture is
    fetched again only when its id changes or S3 has lost it, and deleted at the next pull once Telegram no longer shows one.
- **Where it shows:** on the web pages, to someone signed in, and nowhere else. The MCP server, the reviewing model's label tasks,
    the outbound gate and the dashboards have no path to it. The browser may keep its copy for up to a day, also after you forget
    the person; clear its cache to remove it sooner.
- **When they are deleted:** a picture is kept only while its person is one of those above.
    - Forgetting someone or keeping them out, or deleting the only chat they are in, deletes theirs at once.
    - Once you stop tracking someone, or summaries go back to tracked people only, the next pull deletes theirs.
- **Turning them off:** Settings, Importing, Profile pictures (`import.platforms.telegram.profile_pictures`). Turning it off there
    deletes every picture at once; turned off in config.yaml, the next pull does. None are fetched or shown while it is off, and
    everyone gets their initials.

A Telegram Desktop export holds no profile pictures, so people known only from one get their initials.

**Next:** [forgetting and deleting](forgetting.md), or [what leaves your server](privacy.md).
