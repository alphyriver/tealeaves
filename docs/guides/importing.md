# Importing your chats

There are two ways in: upload an export from Telegram Desktop, or connect Telegram once and let tealeaves pull. Both can
be used together. WhatsApp and Instagram exports are planned.

## Upload an export

1. In Telegram Desktop, open Settings, Advanced, Export Telegram data.
2. Tick "Account information", so the export says which messages are yours, and personal chats and private groups. Leave
    photos, videos and files unticked to keep it small. Choose **Machine-readable JSON**, and set the dates to all time.
3. On the Import page, upload `result.json`, or the export's folder as a `.zip`. The importer picks it up within a minute.

If an upload breaks off, upload the export again. The half that was saved is deleted by itself within a quarter of an hour.

Importing the same export again does nothing, and a newer one adds only new and edited messages. A message deleted in
Telegram since then stays in tealeaves. From a zip, only the chat
data is read, never the media, and at most 2 GiB of it (`import.max_extract_bytes`).

By default, channels, bots and groups of more than 50 members are skipped. To change that, use "Also import" and "Largest group
to analyse" under Settings, Importing (`filters.include_channels`, `filters.include_bots` and `filters.group_size_limit`).

**An export of one chat** (the chat's menu, Export chat history) doesn't say who you are. **Upload only exports you made
yourself.** While tealeaves doesn't know you yet, it takes the sender of a one-to-one chat who isn't the chat as you, and
the import's page names them. Once it knows you, it [asks](#an-export-from-another-account) instead. A group on its own
doesn't show which messages are yours, and the import's page says so. Upload your account data with "Account information"
ticked, connect Telegram and pull, or set your Telegram user id under Settings, Account: the messages become yours at that
import or pull.

If an earlier version already stored you as a second person, the same three join the two. Where you added something to that
person, such as notes, the export's page asks first. Uploading the same file again
adds nothing, and a one-to-one export alone never joins people. If you had tealeaves forget that person, an export alone no
longer makes them you: set your Telegram user id under Settings, Account first, then upload a newer export.

### An export from another account

Once tealeaves knows you, no export makes anyone else you by itself, whatever kind it is. Where one is from an account or
under a name that isn't yours yet, it asks "Is this your export?", on the import's page, on Import and on the Overview. Until
you answer, that sender counts as someone else. It asks too where an HTML export has a name of yours that is already someone
else's here, as a contact can have the same name. Where that sender only wrote in a group, the export can still be your
own, so it asks "Is Sam you?" instead, with their name.

- **Yes, that's me too** joins them to you: an account you no longer use, or an earlier name. Their messages count as yours, and
    so do [the chats of that account](#two-accounts-with-the-same-contact). Their
    entry on the People page goes. If more than this export hangs on it, such as notes, an earlier chat or questions on Ask, a page
    first says what goes, and asks again if that changes while it is open.
    If that was wrong, [take them back](#if-someone-else-was-taken-as-you).
- **No, it's someone else's** leaves them as they are, and no later export with the same Telegram id asks about them again while
    they are here. An HTML export has only names, so it can still ask once, and a no to that one covers the name. Where the
    export is theirs, the import's page then lists the chats it added messages to. One that also holds messages from your other imports,
    such as a large group you are both in, is marked, as deleting it removes those too.

An HTML export shows names only. In a one-to-one chat, a name you already have here counts as you without asking. A
Telegram pull and the Telegram user id under Settings, Account never ask, as you signed in or typed it yourself.

### Two accounts with the same contact

Telegram numbers messages for each account on its own. So your chat with someone and another account's chat with them are two
chats here, each with its own messages (#668). Large groups and channels have one numbering for everyone, and stay one chat. One
that only someone else's export has brought is "Not yours" until an export or a pull of yours has it too.

- **Two accounts of yours:** the contact's page adds up both chats, so it shows one history.
- **An account that isn't yours,** or that you haven't answered about yet: its chats are stored and listed on the Chats page as
    "Not yours", and nothing counts or reads them. Is it your own? Then connect Telegram and pull, or upload an export with
    **Account information** ticked. They still belong to the contact: forgetting them deletes these chats too. Forgetting the
    person whose account it is deletes that account's chats, and later exports of that account are skipped whole, with their groups.
- **A small group** that two accounts are in has the same messages twice. Your own copy counts. A second account of yours adds
    no second copy, and the import's page says so.
- **Delete** with "Keep it out of future imports" holds for that account's chat. Deleting someone else's never stops yours.
    The copy of a small group that counts keeps every copy of yours out. The one that doesn't count keeps only itself out.

An export of one chat doesn't always say whose it is. Then the times decide: where the messages that both have were sent at
the same moments, it is the same chat. Where other messages have the same numbers, it is stored as "Not yours". Where they have none in
common, the messages go into the chat that is there, and the import's page says so. What a later export or pull of yours shows to be
another account's moves out of it. Of a small group, only what isn't here yet is stored, in a chat of its own.

Before 0.14.0, both accounts' messages went into one chat, and where they had the same number, only one was kept. After the update:

- **Your next export or pull** makes your own chat whole, whatever the old one has. Where the old one shows only your messages, it
    becomes your chat as it is. Else yours is a new one beside it.
- **What an account's own chat has too** leaves the old one, with your follow-ups about it: the same number, moment, sender and
    text. Everything else stays there and goes on counting. Its page says how many messages are left, and the old chat goes when none is.
- **Some can count twice,** as nothing says for sure that they are the same. They stay in the old chat:
    - an edited message, until an import brings the same text. An older export never takes back an edit in your own chat
    - messages of an export from before 2022, which has the times of where it was made
    - in a small group, pictures and others without a text, and several that are alike in one second

You don't have to delete anything first. Once the exports of your accounts are in, you can delete the old chat if you don't want what is
left in it, without "Keep it out of future imports".

### If someone else was taken as you

This happens when the first export uploaded was someone else's, or after a yes that should have been a no. **Settings, Account** lists
the accounts and names that count as you. Press **This isn't me** beside the wrong one. The page then says what changes,
before anything does:

- Its messages go back to whoever sent them, and so does your one-to-one chat with them.
- The chats of that account stay on the Chats page as "Not yours", and nothing counts or reads them.
- If you are in a group of theirs too, your own copy may not be here whole, as theirs counted instead. The page names such groups.
    Upload your newest export again afterwards, or pull from Telegram, and yours is.
- Figures that were made with them as you are counted again. Summaries of those conversations are deleted, and the chats that count
    with people you track get new ones. Answers on Ask that read those conversations are deleted,
    and so are requests made from them, also those you decided already.
- If you had kept them out before they became you, they are kept out again. Where nothing was noted, as in an older version, the page
    tells you to keep them out again on their page.
- No later export makes them you by itself. One of another kind can still ask once, as an HTML export knows them by name and a
    JSON export by their Telegram id. If you were wrong, the same list has the way back.

With many messages it can take a few minutes. tealeaves goes on working meanwhile, and the change is made whole or not at all.

What you had added to a contact before they became you, such as notes and a tag, doesn't come back. Life events and follow-ups saved
with them stay, so look whether a follow-up's next step is still yours. A nickname that came with them stays one of yours, as nothing
says whose it was. It also stays when you forget that person later.

An account you signed in with, or one that is in your settings, has to be taken out there first. When you sign in or add your
Telegram user id after an export was read, tealeaves asks by itself about a sender it had taken for you before.

**Messages from before 0.14.0** don't say which account sent them, so at first they stay yours. The exports do say it. Press **Read
the exports again**, on the same page or under **Settings, Account**, before you take anyone back:

- It reads the exports that are still in the inbox's `done` folder. One that isn't there any more can be uploaded again. Import
    says so, and lists no new import then.
- With Telegram connected, the next pull asks Telegram about the rest.
- It only notes who sent what. No message is added or changed, and nothing starts or stops counting by it.
- What no export has, or has with another time or sender, stays yours. The page says how many messages that is.
- An older group with their messages goes on counting, as nothing tells whether you are in it too. The page names it. If you aren't
    in it, keep it out on the Chats page.
- So does a chat with a contact in which some messages say nothing of who sent them, or in which you wrote nothing. The page says so.
    If it isn't yours, delete it on the Chats page.

If you took someone back before that, **Settings, Account** says so once an export shows that more is theirs, and gives it back too.

**HTML exports** work too, with less detail. They carry no ids for people, only names, so someone who also comes in through
JSON or a pull can show up as two people, and edits aren't recorded. In a one-to-one chat the app works out which name is
yours, or asks. For group chats, add your display name under Settings, Account, Your names, before uploading. Where tealeaves
couldn't tell which messages are yours, the import's page says so: add the name, then upload a newer export of the chat,
one with messages since the last, and answer its question with yes.

### Without the web app

A very large export is quicker to copy straight into the inbox, which also avoids a proxy's upload limit. The file, the zip
or the export folder all work:

```bash
docker compose cp result.json importer:/data/inbox/     # any install
cp result.json data/inbox/                              # or, with app/docker-compose.yml, from app/
```

## Pull straight from Telegram

tealeaves can also read your chats through Telegram's own API, signed in as you. It is off until you connect it. Messages
are only read, never sent or marked as read.

1. **Get two keys.** Create an app at <https://my.telegram.org/apps>, with any name and the platform "Other". It then shows an
    api_id, which is a number, and an api_hash.
2. **Give them to tealeaves.** In the `.env` beside your `docker-compose.yml`, fill in `TELEGRAM_API_ID` and
    `TELEGRAM_API_HASH`, and remove the `#` in front of them. Then run `docker compose up -d` there. The Import page should now
    ask for your phone number. If it doesn't, it says which of the two it can't find. With `app/docker-compose.yml`, the
    keys are [files](../install/older-installs.md).
3. On the Import page, enter your phone number, the code Telegram sends to your app, and your two-step verification
    password if you have one. It goes straight to Telegram and isn't stored.
4. Press **Get my chat list**, then switch on each chat to pull on the Chats page. A switch saves as you press it. To
    keep a chat out, select it there or open its own page, which also lists every conversation in it. A chat kept out keeps what is stored, but is left out of the
    analysis, and no import adds to it. You also choose there what happens when a new chat appears.
5. Press **Pull now**, or **Pull each night** for a run at 03:00. **Settings > Schedules** changes the time (`import.schedule`).

Each pull fetches messages newer than the last one stored and looks at the last 7 days again for edits. It also fetches the
profile pictures of the people you track, and your own. They stay on your server;
[privacy](../reference/what-is-kept.md#profile-pictures) says where they are kept and how to turn them off.

The login is stored encrypted with `session.key`, and shows in Telegram under Settings, Devices. Disconnect Telegram on the
Import page ends it there too. `python -m tealeaves telegram-login` in the api container does the same as the page.

## What is left out

Channels, bots, Saved Messages and groups of more than 50 people are skipped. Settings, Importing changes this. For a group
close to the limit, the Chats page asks how many people are in it.

Each import has a page of its own: select it under **Recent imports** on the Chats page, or in the import history. It says
which chats were read and which were skipped, with a link to the setting that decides it, what came with the messages that
isn't text, and who has the same name as someone already there. The counts are kept with the import, so changing a setting
later doesn't change them.

## Choose who to track

Everyone is counted. For the people you track, and you, a [language model](../install/setups.md) also writes summaries and a
profile, so without one you can skip this. On the People page, select one or two people to start with and press Track. Add
more once you have seen what their pages show. The selection stays while you page, search and filter.

- **Keep out** leaves people out of every analysis.
- **Merge** joins two or more copies of the same person, after a page that says what goes and what stays.
- On a person's page, add the nicknames people use for them. The anonymiser replaces those too.

## Removing someone

At the end of a person's page, **Forget** deletes your chats with them (both sides), their messages in group chats, and
everything made from those, and keeps them out of later imports. It can't be undone. Backups made before still hold them.
[Privacy](../reference/forgetting.md#forgetting-someone) lists what goes and the little that stays. To remove one chat, use
Delete on the chat's own page.
