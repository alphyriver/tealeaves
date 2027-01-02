# Quick start

tealeaves is a private journal of your Telegram conversations, on your own server. It shows who you talk to and how that changes,
and you can note what is still open. With a language model, which you can add later, it also writes summaries and suggests follow-ups.

**Want to look first?** The [demo](install/demo.md) runs on invented data, with nothing to set up.

These steps go from an empty folder to your first imported chat. You need a machine with Docker and Compose, and Telegram Desktop.
No graphics card and no language model are needed yet: [requirements](install/requirements.md) has the details.

## Step 1: Get the files

Make a folder and download two files:

```bash
mkdir tealeaves && cd tealeaves
curl -fsSLo docker-compose.yml https://github.com/kissahq/tealeaves/releases/latest/download/compose.yaml
curl -fsSLo .env https://github.com/kissahq/tealeaves/releases/latest/download/example.env
```

`ls -A` should list `.env` and `docker-compose.yml`.

## Step 2: Set a password and time zone

Open `.env` in a text editor. After `ADMIN_PASSWORD=`, write a password of at least 12 characters.
Remove the `#` in front of `TZ` and `TEALEAVES__TIMEZONE`, and set both, for example to `Europe/Berlin`.
`docker compose config --quiet` should print nothing.

## Step 3: Start tealeaves

In the same folder, run:

```bash
docker compose up -d
```

The first start downloads about 5 GB. `docker compose ps` should then list seven services as `Up`:

```text
NAME                     STATUS
tealeaves-api-1          Up 2 minutes
tealeaves-backup-1       Up 2 minutes
tealeaves-importer-1     Up 2 minutes
tealeaves-litellm-1      Up 2 minutes
tealeaves-mcp-1          Up 2 minutes
tealeaves-postgres-1     Up 2 minutes (healthy)
tealeaves-worker-1       Up 2 minutes
```

It shows more columns than these two. An eighth one, `keys`, makes the keys on the first start and then ends, so it isn't in the list.

## Step 4: Sign in

Open <http://127.0.0.1:8080> on the same machine. The user name is `admin`, with your password. You should see the
Overview, with "Nothing has been read yet."

## Step 5: Export one chat

In Telegram Desktop, signed in to your own account, open a one-to-one chat in which you have both written.
Open its three-dot menu, then **Export chat history**. Leave photos and files out, and choose **Machine-readable JSON**. You
should get a folder with a `result.json` in it.

## Step 6: Upload the chat

In tealeaves, open **Import** and go to **Upload an export**. Choose the `result.json` and press **Upload**.
You should see "Export saved." The importer picks the file up within a minute.

## Step 7: Check who you are

Open **Chats** and select the import under **Recent imports**. When it is done, the page should show how many
messages were added and, under **Who you are**, your own name.
If that part is missing, nobody was recognised as you yet: upload a chat in which you wrote too.
A later export from another account doesn't change who you are: its page [asks](guides/importing.md#an-export-from-another-account).
[Someone else was taken as you](guides/importing.md#if-someone-else-was-taken-as-you) says what to do if it is another name.

## Step 8: Open the person

Go to **People** and select their name. You should see how many messages you have exchanged and since when.
Charts follow within minutes. The one of who writes more covers the last 12 months, so it is missing for an older chat.

That is a working install. It counts your messages, and nothing from your chats has left your server.

## Next

- [First steps](install/first-steps.md): copy the key that can't be made again, turn on backups and import the rest of your chats.
- [Four ways to set up](install/setups.md): add a small model for search by meaning, or a large one for summaries, suggested follow-ups and answers to questions.
- [A person's page](using/person.md): what the page you just opened can show.

If a step shows something else, see [troubleshooting](guides/troubleshooting.md).
