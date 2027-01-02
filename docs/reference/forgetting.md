# Forgetting and deleting

What goes when you forget a person, delete a chat or keep one out, and what can stay. [What is kept on your server](what-is-kept.md)
says what there is.

| | Forget a person | Delete a chat | Keep a chat or a person out |
|---|---|---|---|
| **Where** | The person's page | The chat's own page | Chats, or the person's page |
| **What goes** | Everything about them. [Their name in other messages](#their-name-in-other-peoples-messages) stays | Its messages, and what was made from them | No message. Of a person, their picture. What a model made from it is left out or made again |
| **Later imports** | Leave them out, [with a few exceptions](#when-someone-can-come-back) | Skip it, unless you untick that | Skip a chat that you keep out. What a person you keep out writes in groups is stored, and not analysed |
| **Can it be undone?** | No | No | Yes. A picture comes back with the next Telegram pull |

Forget and Delete first show what goes and what can stay. Neither reaches [copies made earlier](#what-neither-can-reach).

## Forgetting someone

This goes from the database:

- Your direct chats with them are deleted as [deleting a chat](#deleting-a-chat) does: both sides of the conversation, its
    conversations, summaries, embeddings and rollups. Each leaves a nameless stub so imports skip it.
- Their messages in group chats are deleted, with their scores and embeddings. The summaries of the group conversations they took
    part in go too, and those conversations are rebuilt from what is left.
- What the index of words and the index by meaning hold of those messages goes in the same step. The passages of a group that they wrote in are made again
    without them.
- The recent searches of every account, and any that waits for the search model, are deleted in the same step, as their name can stand there in any spelling.
- Their profile picture, results, follow-ups you saved about them, rollups, pseudonyms, annotations, chat memberships and metric
    series are deleted. Their figures in your VictoriaMetrics and their picture in your S3 server go too. If one of them can't be
    reached, tealeaves says so or tries again later.
- Questions you asked about them on the Ask page are deleted, and so are questions whose answers read a conversation they were in,
    since an answer can repeat what was said.
- The requests on the Requests page made from their conversations or showing their stand-in are deleted, whether they are still
    waiting or you already approved or declined them, and so are the reviewing model's check items that show them or a group
    conversation they wrote in. The outbound log keeps only what it records for anything sent: what kind of request it was and how
    much it held (such as 42 messages), a hash of the payload, the token and replacement counts, and when it went, never the text.
- Error text that model servers sent before 0.13.0 is replaced by the kind of error, in every run and job, whoever it was about.
    Such text can quote what the model was asked. Since 0.13.0 only the kind of error and its HTTP status are stored. The upgrade
    itself changes no stored error, so the older ones stay until you first forget someone or delete a chat. That also takes the
    harmless reasons of older failed runs, such as a model that was too slow, as nothing tells them apart from the others.
- What an AI client gave as its model with an answer to a check is replaced by "another model" wherever it doesn't look like the
    name of one. Since 0.14.0 it is only kept when it does.
- Their stand-in is taken out of the records of what connected apps asked for. Those records have no other word that says whom a
    call was about.

That includes every account's one-to-one chat with them, also one that isn't yours and doesn't count (#668). Where an export of
their own account was uploaded, the chats that came with it go too, whoever they are with, and a later import of that account's
chats stores nothing.

What remains is a nameless "Forgotten person", hidden from the People page, and their Telegram ids as hashes under a key. So an
import that meets one of those ids knows that it is someone you forgot, and not who. It stores none of their messages and never
brings back a one-to-one chat with them. The Telegram pull doesn't even fetch it. Afterwards the page says what is left for you to
do.

### When someone can come back

What was forgotten is recognised by what the export or the pull knew the person by:

- An HTML export has names only, and a JSON export and the pull have ids. If someone you forgot was here from one of them only, an
    export in the other format can bring them back. Forget them again then, or leave that chat out of the export.
- An HTML export never takes the name of someone you forgot as you: what was written under it is left out, and the import's page
    says so. If that was you, enter your Telegram user id under Settings, Account, and upload a JSON export. A first JSON export
    whose sender has such a name asks whether that is you.
- A chat you had deleted before you forgot its person stays out too, and can't be included again any more.
- If you forget someone while an import runs, Forget waits until the chat being stored is done, and the import leaves them out from
    there on. When that chat is very long, the page says after 20 seconds that nothing was deleted, and you can try again. Deleting
    a chat waits in the same way.

### Their name in other people's messages

Their name forms (the name, its parts, nicknames, usernames, and what their chat was called) are also kept as keyed hashes, with a key derived from
`pseudonym.key`, in a table that holds little else: no link to the "Forgotten person" or to anyone, and no date. Other people's
messages that mention them stay, and without these hashes a later training run of the name model would read those mentions as
ordinary words and learn to miss exactly the names that should never leave. Training hashes the words of each message, and the runs
of letters in scripts written without spaces, and leaves any match out of what it learns.

Every text that leaves is read the same way (#598): a match becomes `[NAME]`, as a stranger's name does, also in small letters.
Nothing says that it was someone you forgot: the outbound log counts it with the capitalised words, and the app's own instructions,
and the box for trying a text, are left out of this check, as a word missing there would say so.
Some of their names aren't found, and are treated like a stranger's:

- **Everyday words, and the commonest surnames** (Lim, Tan). Forget keeps no hash of one alone. One that is mostly a surname (Good,
    Little) is replaced only with a capital inside a sentence.
- **A full name of everyday words** (Grace Summer), in small letters. Inside a sentence it is replaced with its capitals, and with
    a common surname in it (Mark Tan) also in small letters. A contact's is replaced in small letters too.
- **People you forgot before 0.12.0.** Nothing of their names was kept.
- **People deleted with a chat.** Nothing of their names is kept, on purpose.
- **Names of two Latin letters** (Jo), and a single Chinese character.
- **Some ways of writing a name, for people you forgot before 0.14.0.** A name saved with a low line, a dot or another sign in it or
    beside it (Zorbina_Vexley) is found only as it was saved, and one with accents only where they are typed.

Two-letter names in Hangul, kana, Thai and the like are kept since 0.13.0 only (#537): those of someone forgotten before that are
gone, so they can't be left out. The checks also save the names that they find, encrypted and without saying whose they are. Forget
deletes those that are exactly one of the person's names and nobody else's here (#598): from then on the hash replaces the name. One
stays where the hash would find it less often: a name with an everyday word (Flowers) or a word of two letters in it, and a nickname
of several words. Such a name, when a check finds it, is also saved again after Forget, and so is one saved in the moment in which
Forget ends: that one stays until you forget someone again. The first start of 0.14.0 does the same once for everyone you forgot before, if the key is the right one, and the
log says how many it deleted. That can't be undone.

### What the key is for

Telegram's ids are numbers, so a plain hash could be checked by trying all of them. Since 0.14.0 the hashes are under a key made
from `pseudonym.key`, which is in no backup (#596). Whoever has only the database or a backup can't tell whom you forgot. Whoever
has `pseudonym.key` as well can still check an id. The first start of 0.14.0 puts the hashes of everyone you forgot earlier under
the key too. Backups made before that still hold the plain ones until they are gone. So can a copy of the database's volume:
Postgres leaves what a row held before in the files of the table and its indexes until it writes them anew (`VACUUM FULL`). A `pg_dump` doesn't
have it.

Without the key, or with another one, nobody you forgot can be recognised, and an import would bring them back. So exports and
Telegram pulls then wait, and nobody else can be forgotten. Import and Status say why, and
[how to put the earlier key back](threat-model.md#putting-an-earlier-pseudonymkey-back). What waits goes on by itself. If that key
is gone for good, [a command on the server](threat-model.md#when-pseudonymkey-is-gone-for-good) lets imports go on without
recognising those people. Where you forgot nobody, no import needs the key, only Forget does: the same key that the names found so
far were saved with.

Once the hashes are under the key, a version before 0.14.0 that is started on the same database can add no chat and no import, as it
would recognise nobody. An export that it took from the inbox goes to `failed/`:
[upload it again](../install/updating.md#going-back).

Each hash of a name also says which key it needs, and the dashboards' role can't read the table. While a hash needs a key that isn't
here, no text that needs stand-ins leaves, as nobody could say whether such a name is in it. Requests, Privacy checks says so, and
how to put that key back. Forget needs `pseudonym.key` for the names, as for the ids. The names each of the last five training runs
held out are kept as keyed hashes in the same way, a forgotten person's among them, with no link to anyone.

### Where their id and name are taken out

The id of a one-to-one chat is the person's own id, so the stub of that chat has only a hash of it, and the chat is no longer in the
list of your Telegram chats. The id is also taken out of the settings kept in the database and the records of earlier imports, runs
and jobs, and so is the name where an error or an upload's file name has it (#584). The name goes only where it can't be anyone
else's: one that is part of someone else's name here stays, and one of a single word goes only from a file called just that, with or
without the time that an upload gets before its name, as such a word can be part of an ordinary one. Before you confirm, Forget's
page says which file names it finds one in that stays, three of them and how many more there are (#594). If you listed a chat in
`filters.exclude.chats` in `config.yaml`, its id stays in that file until you take it out. Where a group has the same number, an
entry in that setting that could mean either stays.

The upgrade to 0.13.0 does the same once for everyone you forgot earlier: their ids become hashes in these places, and the names
left over are deleted (the title and size of a chat you kept out before anything of it was stored, the chat's row in Telegram's
list, and the name in an import's report). The name of an uploaded file loses it only where such a title was still there to say what
to look for, as Forget had deleted the name itself. Names in older errors stay, for the same reason: those of runs and jobs that are
from before 0.13.0 go the next time you forget someone or delete a chat, and an import's own error stays. This can't be undone. It
deletes no messages and leaves a chat that still holds any as it is. That can be the chat with a bot you forgot, which stayed until
0.13.0; delete it on its own page. A file name that also fits someone you haven't forgotten stays. People forgotten with 0.3.0 stay
as they are, as nothing says which rows were theirs.

### The name model

A trained name model learned from your contacts' names, so it still holds what it learned from a forgotten person's names until it
is trained again. It answers with positions in a text only, so nothing about them leaves through it, but the Name model check on the
Privacy checks page says when the model was trained before someone was forgotten, also when that happened during the training run.
Train it again with `names-train --replace`. A run that fails while it trains leaves no weights behind.

## Deleting a chat

Delete, on a chat's own page, removes its messages and everything made from them: scores, conversations, summaries, embeddings,
their part of the index of words and of the index by meaning, the chat's rollups, the answers to your questions that read its conversations, and the requests
on the Requests page made from its conversations, waiting or decided.

- The recent searches of every account, and any that waits for the search model, go too, as they may be about this chat.
- For a one-to-one chat, the person's labels, topics and follow-ups and your own profile go too when they read it, baselines kept by
    a pinned run included, and are made again from what is left. Metrics are recalculated without it. The figures that earlier runs
    kept for comparison, about a person or your whole archive, are numbers only and stay until those runs are cleared.
- Follow-ups you saved from the chat are deleted too. One saved from another chat stays, and only loses its link to a message in
    this one. If you answered "Still open" about that message, the follow-up keeps when it was sent, by which side, and a hash of
    its text (not the text), so a new import doesn't bring it up again. The hash is keyed with `pseudonym.key`, so a backup alone
    can't be used to guess the text; when that key is replaced, a message imported again can come up again. Deleting the follow-up's
    own chat, or forgetting its person, deletes that too.
- People who appear in no other chat are deleted with it, including their notes, nicknames and profile picture, their figures in
    your VictoriaMetrics and their picture in your S3 server. tealeaves no longer knows their names then, so in other people's
    messages it treats them like a stranger's. That is how a contact stored twice (once from an uploaded export, which knows senders
    only by name, and once from the Telegram pull) loses the duplicate.
- As with Forget, error text that model servers sent before 0.13.0 is replaced everywhere.

The confirmation page lists who goes, and what can stay, before you type the chat's name. It can't be undone.

### The stub that keeps it out

By default a stub of the chat stays so that later pulls and uploads skip it. The stub holds only the chat's platform id and kind,
and which of the accounts known here it was of, while that account is here: no title, members or messages. It holds for that
account's chat alone, so deleting someone else's chat with a contact of yours never stops yours (#668). Once the account isn't here
any more, the stub keeps out every account's chat with that contact but yours. The Chats page lists it without its title too, under
Kept out, where "Include again" lets it back in.

Untick "Keep it out of future imports" to drop the chat completely, so that the next import that includes it brings it back.

An import adds nobody for a chat that it leaves out, whether you deleted it, keep it out, or its kind or size isn't read: only
someone you already have from another chat is linked to it (#583). While you keep a one-to-one chat out, its title still counts as a
known name, so that it is replaced where others mention it. Once every chat from an upload is deleted, uploading the same file again
imports it instead of reporting a duplicate.

## What neither can reach

Neither reaches a copy made earlier:

- **A backup.** Restoring one brings the data back, so [forget them again](../guides/restoring.md#after-a-restore) then. The nightly
    backups drop it after about four weeks, the age of the oldest of the four weekly copies kept, or later if you keep more of them.
    Old copies are deleted only after a new backup succeeds, so while backups fail or are off, it stays. So does a copy you keep
    elsewhere, until you delete it.
- **An export file you uploaded.** It stays in the inbox's `done` folder, or in `failed` if its import stopped.
- **Results you exported** to files.
- **What was already sent** to an outside model or read by a connected app.
- **What your own models read at an outside address,** which can include names.

Both confirmations list the ones that apply to your install.

While the gateway doesn't show your own model's address, or doesn't list it, they say that it may have read them there. They say so
too when the app can't tell where that model runs and it wrote something from real names, as versions before 0.13.0 gave it names
then (#552). That line stays, also when what it wrote is gone, until that model, by the name the app asks the gateway for, is found
on your network. They say the same of the search model (`local-embed`), as versions before 0.13.0 sent it names wherever it ran
(#572): when something is indexed, the model was never found on your network, and the app can't tell where it runs, also because the
gateway doesn't answer. That line stays too, also when the index is gone, until the search model is found on your network. If the
app couldn't tell only before the update to 0.13.0, nothing recorded it, so they don't say it.

## Keeping a chat out

Keeping a chat out deletes none of its messages, conversations or summaries, but connected apps stop getting anything a model made
from it at once. `summaries` and `search` leave it out. A topic, follow-up, label or profile that read any of its conversations is
left out whole, also when it read other chats too, and a check task built on it is dropped. The jobs then make them again from the
chats that are left, or retire them when too little is left to read. Counted figures, such as messages sent, follow when the metrics
are recalculated, usually within minutes.

Its messages leave the index of words and the index by meaning at once. When you keep a person out, so do those of your one-to-one chat with them, and of what
they wrote in groups. When you let either back in, the worker adds them again.

Letting the chat back in brings its summaries back at once, and the jobs make the rest again. A label or profile needs enough recent
words for that (`analysis.label_min_words`).

While a one-to-one chat is kept out, your own profile is also left out when it read a conversation that has been grouped again
since, as nothing says any more which chat that was. It comes back when it is next made.

**Next:** [what is kept on your server](what-is-kept.md), or [how names are replaced](how-names-are-replaced.md).
