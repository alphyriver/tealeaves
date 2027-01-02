# First steps

You have signed in after [installing](install.md). These steps get your chats in and read, and each says what you
should see.

The Overview of a new install has a list of its own, "Setting up", which ticks each step once it has happened. It has most of
the steps below, and also asks who you are and whether the models answer. It can't see whether you have copied the key, so that
step is only here. Status says at any time which parts are ready, and what the others wait for.

1. **Copy the key that can't be made again.** `pseudonym.key` is made on the first start. Without it, the stand-ins
    saved in the database can't be turned back into names. This prints it:

    ```bash
    docker compose exec api cat /run/secrets/tealeaves/pseudonym.key
    ```

    You should see one line of 44 characters. Keep it apart from the backups, for example in your password manager.
    [Keeping the keys](../guides/backups.md#keeping-the-keys) has a list of what else to keep.

2. **Turn on backups** before you bring in everything. Each night's backup is recorded as failed until it has a public key to
    encrypt to: [backups](../guides/backups.md#setting-it-up) makes one and takes the first copy. Status then shows when the last
    backup was made.
3. **Export your chats.** In Telegram Desktop: Settings, Advanced, Export Telegram data. Tick "Account
    information", so the export says which messages are yours, and personal chats and private groups. Leave photos and files
    out, and choose **Machine-readable JSON**. You should get a folder with a `result.json`.
4. **Import them.** Upload `result.json` on the Import page. The importer picks it up within a minute, and Status then
    shows the number of messages under Imported. [Importing](../guides/importing.md) has the other kinds of export and the nightly
    pull.

Counts and activity show within minutes of the import. **Without a language model you are done here.** With
[the search model alone](setups.md#search-without-a-graphics-card), press **Start** in Settings, Models, to search by meaning too. With
[a large one](local-models.md), two steps are left:

1. **Choose who to track.** Start with one or two people you know well: on the People page, select them and press Track. Everyone is
    counted, but only the people you track, and you, get summaries and a profile. The menu then shows how many you track beside
    People. Add more once you have seen what their pages show.
2. **Wait for the readings.** Summaries come one conversation at a time, which can take hours on a long history. Under Reading
    through your chats, Status shows how many are done. A person's topics and suggested follow-ups come after their summaries,
    and their ratings need about 2,000 words from them.

**What leaves your server:** nothing from your chats, until you connect something. The app sends no telemetry, and an outside
model or an AI client gets only what you set it up for, with stand-ins for the names the app finds, unless you choose [As written](../reference/how-names-are-replaced.md#as-written). A name [can be missed](../reference/how-names-are-replaced.md#known-limits).
[Every outside connection](../reference/privacy.md#every-outside-connection) has the whole list, downloads included.

If something looks different, see [troubleshooting](../guides/troubleshooting.md). After that, each part has its own guide:
[signing in](../guides/signing-in.md), a [reverse proxy](../guides/reverse-proxy.md), the
[name-detection model](../guides/name-model.md) and
[outside models and AI clients](../guides/outside-models-and-mcp.md).
