# Questions and help

Short answers to what people ask most, each with a link to the whole answer. If something doesn't work, start with
[troubleshooting](guides/troubleshooting.md).

## Before you install

**Can I look at it without my own chats?** Yes. The [demo](install/demo.md) runs the web app on invented data, from one file.

**Do I need a graphics card or a language model?** No. Everything that is counted works without either. Summaries, follow-up
suggestions, ratings and Ask need a large model, and a graphics card makes it fast enough for a long history. Search by meaning needs only
a small one, which runs without a card. [Four ways to set up](install/setups.md) compares the choices.

**Which chats can it read?** Telegram, from an export or by connecting your account. WhatsApp and Instagram exports are planned.
See [importing your chats](guides/importing.md).

**Does it run on a computer with an ARM processor?** The images are for amd64 (x86-64) only. See
[requirements](install/requirements.md).

## Your chats and privacy

**Does anything leave my server?** Nothing from your chats, until you connect something. Inside your network, a model server on
another machine gets the real names. Outside it, a model of your own, an outside model or an AI client gets stand-ins for the names
the app finds. Only on the privacy level [As written](reference/how-names-are-replaced.md#as-written), which you would have to choose, do the last two get the real ones. A name [can be missed](reference/how-names-are-replaced.md#known-limits), and a detailed story can still point to a person. Wherever they run, a VictoriaMetrics that you connect gets figures, and
an S3 server gets encrypted profile pictures: see [every outside connection](reference/privacy.md#every-outside-connection).

**Will others see that I use it?** A Telegram pull only reads. It never sends a message or marks one as read, and it shows up only in
your own list of devices. See [pulling from Telegram](guides/importing.md#pull-straight-from-telegram).

**Can I leave a chat or a person out?** Yes. **Keep out**, on the chat's page or the person's page, leaves them out of the
analysis. It deletes no messages, so you can include them again. For a person, it deletes their profile picture at once.

**How do I remove someone for good?** Use **Forget**, at the end of [their page](using/person.md#names-merging-and-forgetting). It
can't be undone, and [some things stay](reference/forgetting.md#what-neither-can-reach), such as earlier backups.

**Can I open it on my phone?** Yes, once it is behind a [reverse proxy with HTTPS](guides/reverse-proxy.md). A new install answers
only on the machine it runs on.

## What the pages show

**Why does someone have no summaries?** By default, only people you track get them, and only for one-to-one chats. They also need a
language model, and a long history can take hours. **Status** shows how far it is.

**Why does someone have no ratings?** They need about 2,000 words from that person in your one-to-one chat in the last 180 days.
See [what the page needs](using/person.md#what-it-needs).

**How right are the readings?** They are a model's opinion of how someone writes to you, and they can be wrong. The tag beside a
heading says how each part was made. See [how far to trust it](using/person.md#how-far-to-trust-it).

**Can I search my messages for a word?** Yes, on the **Search** page, without a model. With a small one it also finds what is close in meaning. See [Search](using/search.md).

**Does it remind me of a follow-up?** Yes, in your calendar, on your phone or by email, once you
set it up. See [A reminder that comes to you](guides/reminder.md).

**Why is the same person there twice?** One copy probably came from an HTML export, which has no ids for people. You can
[merge the two](using/person.md#names-merging-and-forgetting).

## Running it

**What must I keep safe?** Backups, the key that opens them, and `pseudonym.key`, which can't be made again.
See [keeping the keys](guides/backups.md#keeping-the-keys).

**I forgot the admin password.** You can print it or set another from the server.
See [signing in](guides/troubleshooting.md#signing-in).

**How do I update?** [Updating](install/updating.md) has the steps. Read the notes of the new release first.

## If your question isn't here

Look through the [open issues on GitHub](https://github.com/kissahq/tealeaves/issues), or open a new one. Never put real chats, names
or keys in it. A security problem goes [to the maintainers in private, on GitHub](https://github.com/kissahq/tealeaves/blob/main/SECURITY.md).

**Next:** the [quick start](index.md), or the [first steps](install/first-steps.md) after it.
