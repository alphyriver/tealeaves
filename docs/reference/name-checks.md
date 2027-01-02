# The name checks in detail

What exactly is looked for in a text before it leaves, and when nothing leaves at all.
[How names are replaced](how-names-are-replaced.md) is the short version, and enough for most people.

## The four passes

Every text bound for an outside model or a connected app passes `privacy/anonymiser.py`:

1. **Known names**: each person's display name and its parts, Telegram usernames, the nicknames you add on the People page, and your
    own names, which become Self. Those are the names and usernames of your Telegram account and in an export's account information
    ([kept](what-is-kept.md#your-own-names) since 0.13.0), and what you add under Settings, Account. Of people you merged, the names
    that you didn't choose count too, with their parts, until you forget the person or delete their last chat. The names of people
    you forgot are found too, [by their hashes](forgetting.md#their-name-in-other-peoples-messages), and become `[NAME]` (#598).
2. **Patterns and NER**: emails, URLs, international phone numbers, street addresses, booking-style codes and dates; the
    [patterns of each country](how-names-are-replaced.md#patterns-for-a-country) you list in `anonymiser.regions` (none by default);
    then Presidio with spaCy for names, places and organisations. Since 0.14.0 two models read
    any text but Chinese, one for English and one for many languages (#8). Then, once you turn it on
    (`anonymiser.name_model.enabled`), the name-detection model, which finds names written in lower case too.
3. **Local LLM sweep**: the local model lists anything still identifying, and its finds are saved so pass 1 catches them next time.
    Saved finds from Presidio, the name model and the sweep are counted by source on the Requests page, under Review the names
    found. If a batch of them starts replacing ordinary words, retire the finds from one check saved on or after a day there: they
    are no longer replaced in every text, a check that finds one again still replaces it, and nothing is deleted, so you can restore
    them. The same section counts the finds replaced everywhere that are only ordinary English words (from the same word list,
    leaving out words that are also names, such as Grace or Mark), lists them in a fold on that page only, and retires or restores
    just those. A long text is read in overlapping pieces of 6,000 characters, so nothing past the first piece goes unread.
4. **Capitalised words**, for all text from your conversations that leaves, and what was written from them, also when your own model
    reads it outside your network or while the app can't tell where it runs (#575): any capitalised word, accented ones included,
    that isn't an ordinary English word (about 10,600, from SCOWL, without the words that are common names), a country on that list,
    the app's own wording, a day, a month, a family word such as Mum, a title, a chat word or a stand-in becomes `[NAME]`, in case
    it is the name of someone who isn't a contact. That word is replaced in lower case too, wherever it comes up in the same
    request, except in the app's own instructions. An everyday word that is a surname too (Little, Good) is left in lower case when
    its only capitals are at the start of a line or sentence. Words that are also common names (Grace, Will, Tan, Jun) are replaced
    even so. `[NAME]` is never saved. The notes of a label task say how many words were replaced. For an outside model, and for your
    own, each word gets a number (`[NAME_1]`), so that its answer can be shown to you with the word in place. This check goes by
    capital letters, so it doesn't help in a script without them, such as Chinese, Thai or Arabic, or with a name that is written
    all in small letters or all in capitals. In a language other than English it also replaces many ordinary words, as only the
    English ones are known, so what a model writes from that text can be poorer.

People become stable tokens (`Person_017`), you are always `Self`, organisations become `Org_004`, places other than countries, the
towns of any region you switched on included, become `Place_003`, and numbers become typed placeholders such as `[PHONE]`. Real
values are stored encrypted with a key in `secrets/pseudonym.key`, never in Postgres in the clear. Answers that come back are
swapped to names only when shown to you locally.

## What counts as the same name

When the finds of two checks overlap, every word of both is replaced (#455). A known first name inside a full name that a model
found keeps that person's stand-in, and the rest of the name becomes `[NAME]`, as it could be someone else's. So does what is left
of a place's name beside a person, as the place's stand-in is for the whole of it (#511). A town keeps its own. The full name is
saved, so it has a stand-in of its own from then on.

A name in Latin letters is found with or without a space between it and Chinese, Japanese, Korean or Thai (#489). The same goes for
towns, phone numbers and the other patterns. A name inside a longer word in the same letters isn't: "Zoe" doesn't match in "Zoey". A
name in letters of a script without spaces is found wherever they stand. Only a two-letter given name in Hangul or kana, taken from
a longer name (민준 from 김민준), has to stand at the start of a word, with the word's end, a particle or a form of address after it, as
two such letters are also a piece of many ordinary words (#536).

Your name is treated as a contact's: its parts count too, and a part that is also an everyday word or a common surname (Will, Tan)
becomes `[NAME]`, and only with a capital. A contact who shares a name with you keeps their stand-in for it. While you have set no
display name, the app calls you "Me". That is no name, so "me" stays as written (#548).

Every stand-in has its own number, which no one else gets later, also when its person is forgotten (#487). A new one is saved at
once, so it stays when the text it was made for isn't sent in the end.

A known name is found with a digit right beside it too: "zoe3" and "3zoe" (#534). When "zoe3" is itself a name the app knows, such
as someone's username, it is that one. A name of up to three letters counts there only with a capital, so that "min" doesn't match
in "10min", and a single letter never does. A Presidio, name-model or sweep find of more than three letters with a digit right
beside it is replaced and saved like any other (#567). Of a contact called "Tan 2" or "Tan-2", the "tan" in "tan 20" becomes `[NAME]` in lower
case too, unless it is an everyday word such as "will". What was written right onto something that is replaced is read once more by
itself, for known names and the patterns.

Between the words of a name, all kinds of spaces, dashes and underscores, line breaks, and characters that don't show, such as a
zero-width space, are read as the same, however many there are and whichever the name is stored with. So is a single dot with no
space beside it, as in "Rose.Hill", unless a digit is beside it, or the name there is initials alone. The parts of a contact called
"Rose.Hill" are found as those of "Rose Hill" are, but not those of an address such as "vexorra.com", nor of everyday words
("lunch.Do"). The dot of an initial ("S. Vex") is never left out. Characters that don't show are also passed over inside a word.
That holds for a name that nobody knows too: it is found as it is without them and replaced whole, and what such a character joins
to a name goes with it, unless that is an ordinary word. In scripts that are spelled with such characters, such as Persian and
Hindi, a word is read as it is written. The towns and the patterns, such as those for phone numbers, are read with any kind of dash,
without what doesn't show, and in the wide forms that East Asian keyboards have. A name on two lines gets its stand-in on each. A
part of a name that is only words such as "do" and "a" (Do-A) counts with a space in it only where its capitals show that it is a
name. A username, and a find that is only everyday words ("pick-up", or "I" and "Will" with a long dash between them), is the
exception: written with a space instead, it isn't that one, as "call me" is no `call_me`. A dot stays a dot in such a find
("lunch.Will"), but for one with a capital at each word, such as "Rose.Garden", which is also "Rose Garden". When two people's names
differ only in these signs, a name counts as the one that is written that way (#652).

An accented letter can be stored as one character or as a letter with a separate accent after it. Both are read as the first form,
in names and in texts, so either finds the other, and that is how the text comes out (#526). A text that had separate accents is
also read with them apart, where an accent ends a word, and what either reading shows is replaced: "Jose" is found in "josé" there.

## What is never taken for a name

Presidio and sweep finds that are among the most common English words (about 3,900, from SCOWL, without the words that are common
names), a single letter, a town or country on that list, or the app's own wording (Claude, tealeaves, page names) are never saved or
matched, and no such find is replaced inside a town or country name, so a town becomes one place stand-in and a country stays whole.
A find that reaches beyond one, such as a street address in that town or a park named after it, still counts. No find is saved with
a line header that the app writes in a transcript (`[Day 3 Sun 18:00]`), a speaker's colon, a bracket, a line break or a stand-in in
it. It is read in parts then: each part that isn't refused itself becomes `[NAME]`, or its own stand-in when the app knows it. An
"and" at a part's start or end stays. Each check that runs on a text reads everything in it that the app didn't write itself (#638,
#649). A Presidio, name-model or sweep find that starts or ends inside a longer word isn't replaced there (spaCy reads "haven't" as
"have" and "n't", and Presidio can take the second piece for a place), and a code such as a task id, a bus or unit number or a time
(`C379`, `C441.1`, `B2`, `3pm`) is never saved or matched. Contacts' names, usernames and nicknames are matched everywhere, inside a
town name too and when they look like app words. The check tools' own instructions and answer schema go out exactly as written, with
Self for you; only the conversation and the summaries in a task get stand-ins. The whole task is then checked for the names of the
people in it and yours, and the conversation and summaries for every name the app knows: any contact's name, its parts, nickname or
username, and every saved Presidio or sweep find. Only the header that the app itself wrote before each message is passed over, so
its "Sun" doesn't count as a contact with that surname; a line in a message that looks like one is read like any other. A task with
a hit is left out. The conversation's layout is checked too: it must keep the same lines, the same line headers and one label per
speaker, or the task is left out, since a stand-in that ate part of the layout could hide a name.

## The name-detection model

It is a small model trained on your own archive (`tealeaves names-train`), or GLiNER 2, an off-the-shelf model, as the baseline to
compare it with. It runs on your server in a container of its own (`names`), on the CPU unless you choose the GPU, and the
anonymiser sends it the text and gets back only where the names are. Every name it finds is replaced and saved like a Presidio find,
unless it is one of the words that [are never saved](#what-is-never-taken-for-a-name) or a name that is also a word (below). Training reads your contacts' names in your
messages as examples, leaves out of the lesson any word the other detectors read as a name (so other people's names aren't taught as
ordinary words, while the messages it tests on are kept whole), holds some people out to test on, prints counts only and writes the
weights once to the models volume. The weights are learned from your chats, so they stay on the server like the database and are
never published.

Some names are also words: grace, mark, will, or a surname such as Lim. The model reads the sentence, so where it takes one for a name,
that place becomes `[NAME]`. The word isn't saved, and stays everywhere else.

GLiNER 2 is one fixed version of one model, `fastino/gliner2-multi-v1`. tealeaves downloads only its settings, words and weights, and
no code. Each time it loads them it checks that every file is the one it knows and that no other is there, and it loads them
without a network.

While the model is on and doesn't answer, nothing that would leave the server is sent: MCP answers and the
reviewing model's label tasks are refused until it answers again, and the Privacy checks page shows text without it.

## When a check can't run

When a check can't run, nothing leaves. A payload for the reviewing model or a connected app isn't made while Presidio is switched
on but doesn't work (#454), while the name model is switched on but doesn't answer, while the extra check is switched on but doesn't
answer or can't run, or while saved finds can't be decrypted with the current `pseudonym.key` (#251). Text from your conversations
isn't sent either while the name model or the extra check is switched off, unless the privacy level is
[My own decision](how-names-are-replaced.md#my-own-decision). The process in which Presidio doesn't work tries it again
every five minutes and when it restarts, and what waits goes on once it works. If Presidio fails on one text only, that text alone
isn't sent. A measurement stops when Presidio is on and doesn't work. The Requests page counts finds it can't read; put back the key
they were saved with, or retire them. Local uses (the preview on the Requests page, your own model while it is known to be on your
network) go on without the missing check.

## Answers to connected apps

The figure of [the gate](#the-gate-before-free-text-goes-out) counts all four passes, or three
[without a model of your own](how-names-are-replaced.md#without-a-model-of-your-own), so everything the gate lets out gets every one
of them: label tasks, jobs for an outside model, and the answers to connected apps that have text in them (#453). On the privacy level
My own decision, that is every one that is switched on. For connected apps, either switch of the extra check has it read their text.
`anonymiser.llm_sweep_mcp` adds the local model's sweep to the answers that hold only figures and dates, which go out also while the
gate is shut. With it on, such an answer is refused while the sweep can't run, also when your own model is outside your network or
the app can't tell where it runs (#464). The sweep reads the short texts of one answer together, up to 6,000 characters at a time.
An answer waits for it, so the first one with much text in it can take a while on a slow model. Just before an answer or a label
task goes out, the app checks again that the gate is open and that nobody and nothing in it was forgotten, deleted or kept out
meanwhile; if not, it is refused.

The MCP tools go through the same gate. While it is shut, label tasks wait and nothing of them is sent; `summaries`, `topics`,
`life_events` and `search` refuse; and `person_profile`, `self_profile` and `open_loops` still answer with scores, counts and dates
but leave out quotes, summaries, topic names and the words of follow-ups, with a `withheld` note that says why (#234).

## What a connected app types

The record of a call, on the Apps page, keeps the stand-ins, small numbers and fixed words that an app sent. Of any other text,
such as a search or an answer to a check, it keeps only the length. Why an answer to a check was refused is kept without the
words of that answer. The model that an app gives with an answer is kept with it, and only when every part of it is known from
the names of models. The log of the MCP server has no text from an app either. The update to 0.14.0 takes such text out of the
records of earlier calls. Backups made before it still have it.

What an app searches for goes to your embedding model as it was typed. tealeaves doesn't store or log it, and no check reads it.

## What a connected app's search compares with

An app's search has vectors of its own, made from each summary as an app may read it: with stand-ins, after every check that
text for an app gets. The matches, their order, their closeness and their number come from that text. Your own search and Ask
use other vectors.

- They are made in the background while an app may search: after you give a token "Summaries and search", and after the update
    to 0.14.0 if one has it already. Your own model reads each summary for them, so this can take hours with many conversations.
    Your questions and every other job go first. Until they are there, the search says that conversations are still being
    prepared.
- When the app learns a name, or a name changes, each summary that it is in is left out of an app's search until its vector is
    made again. That is settled before a search is read.
- A summary that the checks couldn't read has no such vector, and an app can't find it.
- Like the others, they are only made by an embedding model on your network, and they go with their summary. The text with
    stand-ins is kept beside each. When you forget someone, the ones with their stand-in go at once.

**Messages.** An app that [may search your messages](../guides/outside-models-and-mcp.md#let-an-app-search-your-messages) searches texts that were
made the same way: each message with stand-ins after every check, and an index of the words in those texts. An answer goes through the checks once more. If they then
find another name, the texts change first and the search is made again. When a name is learned or changes, every search is refused until it is
replaced in all of them. That needs no model and takes seconds to minutes. For an app on your own network the measurement isn't asked for, and
every other check is. On As written the texts are the messages as they are, without the names of people you forgot or keep out.

What an app can still learn is what the summaries say, and a name that every check missed is part of that. If only the last
check of an answer finds such a name, that one answer takes longer.

## The gate before free text goes out

Conversations and summaries are where a missed name would leak, so the reviewing model's label tasks, and every job routed to an
outside model, go out only while every check passes; the Privacy checks page lists them (`privacy/gate.py`). On the privacy level
[My own decision](how-names-are-replaced.md#my-own-decision), only a check that is on and doesn't work stops them
(`privacy/level.py`, #595). Each is automatic:

- names caught on your own chats: the latest `anonymiser-eval --archive`, run with the extra check and the name model on, read at
    least 100 names, caught at least 95% of them with every pass on (`anonymiser.gate.min_recall`, set from the baseline you measure
    first), is at most 30 days old, and measured the model the names service runs now (same model, weights, library version,
    threshold and training) with the Presidio, regions and extra-check settings of now. It must also have been made with the model
    that the gateway has behind `local-reader` now, and with the installed versions of Presidio, spaCy and its models (#457): after
    a change of any of them, measure again. A change behind the name is noticed within two minutes, and saved answers of the extra
    check go with the model that gave them. Other weights under the same name are noticed when the model server says which weights
    it has, as Ollama does (`llm.model_server`); where it doesn't, the page says so, and measuring again after such a change is up
    to you. It reads the messages training reads: no service lines, and nothing from chats that are kept out or skipped. For a
    trained model only the names its training left out count, as it learned the others; a ready-made one learned none, so all count. Training
    keeps those names as keyed hashes, so a contact added or merged later doesn't change which ones they are. A model trained in
    groups goes by the measurement made while it was trained ([in groups](#measuring-in-groups-for-a-small-archive)). A trained
    model must also have been trained on this archive ([why](#after-a-wiped-database));
- the name finder (Presidio) works, unless you had switched it off when the names were counted;
- the name model is on and answering;
- the extra check is on and your model is answering;
- your own model is on this network. Reading where the gateway sends it takes the gateway's admin key, which the web app doesn't
    hold. So the worker checks once a minute and records the answer and which model it is, and the web app reads that record. The
    worker, the MCP server and `names-job` hold the key and ask the gateway themselves; when it doesn't answer, they go by the
    record too. A record over 30 minutes old counts as not checked, and the gate stays shut.

[Without a model of your own](how-names-are-replaced.md#without-a-model-of-your-own), which takes `LLM_READER=none` and
`anonymiser.without_own_model` (#8), the last two give way to one: the gateway answers, and lists nothing that would answer as
`local-reader` or `local-reader-alt`, wherever it runs. A model at home under any other name can't be told from the rest. What the
gateway said counts for 30 minutes while it doesn't answer, and the gate shuts after that. The measurement must then have been made without the extra check, which `anonymiser-eval --archive` and `names-train --groups` leave out
by themselves while the setting is on. A figure made one way never counts for the other, and a text made ready without the extra
check is refused at the door once the setting is off. All that leaves then gets three passes, whatever `anonymiser.llm_sweep` and
`anonymiser.llm_sweep_mcp` say.

Where the gate says shut below, a check stops text on the privacy level that is chosen for that way out.

A job routed to an outside model waits while the gate is shut, even one whose request you already approved: no name is replaced,
nothing is put up for approval and nothing is sent. The Requests page says which requests wait and why, and they carry on by
themselves within a minute of the checks letting them go (#235).

### Measuring in groups, for a small archive

Training normally holds out 20% of the people and measures on their names. On a small archive those people may be mentioned fewer
than the 100 times the gate needs, and training again doesn't change that. `names-train --groups` measures in another way:

1. The people your messages name are split into 5 groups (`--groups N` for another number), or one each when there are fewer people.
2. For each group, a model is trained without anyone in it, and reads up to 300 messages for that group's names (shared between the
    groups; more only if `anonymiser.gate.min_mentions` is above 300). People who share a name are left out together when that name
    is measured, and each mention is counted once.
3. The model that is served is trained on everyone.
4. The messages go through every pass, the extra check included, with the finds of the model that never saw those names. The counts
    are added up.

The gate reads the summed figure with the same bar: 95% of at least 100 mentions. It measures the way the model is trained, not the
exact weights that are served, and the privacy checks say so. The models trained only to measure stay in memory and are never
written to disk, so none is left behind, also when a run fails. A run that fails while it trains keeps the weights and the figure
from before. The measuring at the end is tried again for about 20 minutes while Presidio or the database doesn't answer. When it
ends for good, or you stop it, the new weights are written without a figure, so the gate stays shut. Only when the ones from before
have a figure that counts, or may count, do those stay instead.

The figure counts only for the weights made in the same run, on the same archive, with the same threshold, Presidio and regions
settings and extra-check model (`analysis.models.local` at `llm.base_url`), with the same model behind that name and the same
versions as for `anonymiser-eval --archive` above, and for 30 days. `anonymiser-eval --archive` can't renew it, as the served model
learned everyone's names: train again with `names-train --replace --groups`. If your chats name people fewer than 100 times in all,
the run stops before it trains anything, as the gate would stay shut.

### After a wiped database

Which names a trained model never saw is recorded in the database it was trained on. A wiped database no longer knows, so a model
trained before the wipe can't be measured on the new one. Each database therefore has a random id of its own, made once and never
changed, and training writes it next to the weights. While the names service runs weights trained on another archive, the gate stays
shut however many names were read, the privacy checks say so instead of showing a figure, and `anonymiser-eval --archive` keeps no
held-out figure. Weights trained before the id was recorded are treated the same way, as it isn't known which archive they were
trained on. The model goes on replacing the names it finds meanwhile. To measure it again:

1. Train the model again on the new archive with `names-train --replace`, or switch to GLiNER 2, which wasn't trained on any archive,
    with `TEALEAVES__ANONYMISER__NAME_MODEL__KIND=gliner2` in `.env`.
2. After training, restart the names service, so it loads the new model: `docker compose restart names`. After a change in `.env`,
    run `docker compose --profile names up -d` instead, as a restart keeps the old settings.
3. Run `anonymiser-eval --archive` with the extra check and the names service on.

The gate then opens only if that measurement passes. On a small archive it can stay shut, as too few names may belong to held-out
people, or GLiNER 2 may catch too few. In that case train with `names-train --replace --groups`
([in groups](#measuring-in-groups-for-a-small-archive)), which makes step 3 unnecessary.

A restored backup carries the id with it, so weights trained on that archive still count after a restore, also on a new server, if
the backup was made after they were trained. After an older one the privacy checks say that it isn't known which names the model
never saw: train again. The weights are in the models volume, not in the backup: copy them too, or train again. A backup made before
the id existed gets a new one when it is restored, so train again after restoring it.

## Jobs of an outside model

**A job that stops between two requests** doesn't send the first ones again. The outside model's answers to a job that makes
several, such as topics for a long history, are kept in the database until the job ends, whether it is done, fails or is deleted
(#477). They are kept as they came, with stand-ins for the names that were found, and no page or tool shows them. Forgetting a
person or deleting a chat deletes those made from their conversations or naming them, and an answer isn't used once the request
would be a different one. A backup made meanwhile has them in it.

**Testing an outside model.** The test button on the Models page, and `test-model outside`, send the outside model one invented
conversation that is part of the app's code, with nothing read from your chats. So the gate and the preview, which guard your own
text, don't hold it. It goes only when you ask for it and only while sending is on, counts towards the monthly budget, and is in the
list of what was sent. The automatic test after a model changes never goes to an address outside your network: where the model runs
is asked again when that test runs, and it isn't sent when that can't be told.

## The reviewing model's check tasks

The reviewing model gets the items of its checks, one task at a time: the conversations of the checks titled “The reviewing model's
labels” (with the two summaries for a model comparison pair), for the reviewing model to label the way you would on the Checks page.
`check_list` lists the open batches as counts, `check_next` serves tasks and `check_submit` takes an answer. Only to a token you
gave "Checks by the reviewing model", which no other preset includes; the server token never gets them.

Each task is built from a fixed list (the instructions, the answer's schema, the conversation and any summaries), never from the
item's subject line or the person's name; the instructions name you as Self. It goes through the anonymiser with the local model's
sweep and the capitalised-word pass, is refused if any name the app knows is left in it, and goes out only while the privacy checks
pass (#3). People kept out or forgotten are never served.

The first task of each kind waits for your approval on the Requests page, and every response is written to the outbound log. An
answer is saved only for an open task, only if it matches the schema, and only on that item, as the reviewing model's
(`labelled_by`, with the model it reported, the prompt version, its batch and the token); a refused answer is recorded in the
token's calls with the reason.

tealeaves never starts the reviewing model: you paste the prompt from the Checks page into your MCP client.

## How the limits were measured

The anonymiser caught 100% of 26 identifying strings in a 20-line synthetic test set, after nicknames were added (88% before).
`anonymiser-eval --archive` measures recall on your own chats without any text leaving the server: your contacts' first names and
nicknames stand in for unknown names, the messages that mention them are cleaned without the known-names pass, and only counts of
what was caught and missed are printed.

Someone who isn't one of your contacts and is called by an app word (Claude, Telegram), a listed town or country or a common English
word is not caught by Presidio or the sweep; in text that leaves, the capitalised-word pass catches such a name only when it is
written with a capital and isn't an ordinary word, a day or a month (April, June and May stay as written). A name written all in
lower case or all in capitals is left to Presidio, the sweep and, once it is on, the name-detection model. `anonymiser-eval
--archive` measures that model too: on its own, with the other passes, for names written in lower case, for the people a trained
model never saw, and by how many ordinary English words it replaces in random messages.

**Next:** [when your own model is outside your network](own-model-outside.md), or the [threat model](threat-model.md).
