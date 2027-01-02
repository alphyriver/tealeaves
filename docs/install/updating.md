# Updating

How to move an install to the newest version, and how to go back. You can update straight from the version you have, with
[one exception](#from-an-older-version). [What each kind of release may change](../reference/stability.md#what-each-kind-of-release-may-change)
says what to expect.

These steps are for an install from the released compose file. If you run `app/docker-compose.yml` from a copy of the
repository, follow [its own steps](older-installs.md#updating-it) instead, whichever version you have.

> **To 0.14.0, take the new compose file** (step 3), also where you keep one of your own. It gives the import service
> `pseudonym.key`. Without it, imports pause if you ever forgot anyone. Nothing is lost, and they go on once it has the key.
> A key for an outside model can be added in Settings only with the new file too.

1. **Read the [release notes on GitHub](https://github.com/kissahq/tealeaves/releases)** of every version since yours.
    "Before you upgrade" and "After you upgrade" at the top say when a release changes the compose file, removes data, or needs a step of its own. From 0.12.0 on, a version without them needs none. Older notes can name a step further down.
2. **Take a [backup](../guides/backups.md),** and [copy it to another place](../guides/backups.md#copying-a-backup-off-the-server),
    because old ones are deleted after a while:

    ```bash
    docker compose exec backup tealeaves-backup.sh once
    ```

    The last line should say "backed up to", the name of the file and its size. If it fails on 0.12.0, see
    [From 0.12.0](#from-0120).

3. **Keep your compose file and get the new one.** You need the old one if you ever [go back](#going-back). `.env` stays as it
    is, so don't download that again. If your file is called `compose.yaml`, or you changed it, read [From 0.12.0](#from-0120)
    first:

    ```bash
    cp docker-compose.yml docker-compose.old.yml
    curl -fsSLo docker-compose.yml https://github.com/kissahq/tealeaves/releases/latest/download/compose.yaml
    ```

    Each release carries its own, with that version as the default `TEALEAVES_TAG`. Remove `TEALEAVES_TAG` from `.env` if you
    set it. If you changed the compose file, set `TEALEAVES_TAG` in `.env` to the new version instead, and make any change the
    release notes name in yours.

4. **Pull and start:**

    ```bash
    docker compose pull
    docker compose up -d
    ```

    If `.env` has no `COMPOSE_PROFILES` line, add it before these two, with the profiles you use, such as
    `COMPOSE_PROFILES=ollama` for the bundled Ollama. Without it, they leave those services out.

5. **Open Status.** It says when a setting needs a look and shows the worker carrying on. When a release counts some figures
    differently, the worker counts them all again by itself, once, and the pages show the new ones when it is done.
6. **Remove the old images** once all is well. `docker image ls` lists them; `docker image rm` with the old tag removes
    one. `docker image prune -a` is quicker, but deletes every image on the machine that no container uses.

## From an older version

| You have | What to do |
| --- | --- |
| 0.12.0 or newer | The steps above, or [the ones for `app/docker-compose.yml`](older-installs.md#updating-it) if you run that file. |
| 0.6.1 to 0.11.0 | [The steps for `app/docker-compose.yml`](older-installs.md#updating-it), the only file these versions had, straight to the newest version. Before 0.8.0 the backup is another command, which is there too. The notes of 0.12.0 name data it deletes, and a measurement to repeat before anything goes to an outside model again. |
| 0.6.0 or older | [Go to 0.11.0 first](postgres.md#coming-from-060-or-older). Your chats are still in Postgres 16, and 0.11.0 is the last version that can move them to Postgres 19. Then follow the row above. |

`docker compose images` shows the version you run, and from 0.13.0 on so does the foot of the Status page. For an install that
builds its own image, `git describe --tags` in the repository does.

## From 0.12.0

Two things have another name from 0.13.0 on:

- **The compose file.** 0.12.0 called it `compose.yaml`. If yours has that name, the first line of step 3 is
    `mv compose.yaml compose.old.yaml`, because Docker Compose keeps using a `compose.yaml` that is still there. Nothing else
    changes: the containers, volumes and `.env` stay the same.
- **The images.** They come from `ghcr.io/kissahq/tealeaves`, and the new file has that address. In a compose file of your own, or
    in `TEALEAVES_IMAGE` in an [older install](older-installs.md), change it from `ghcr.io/alphyriver/tealeaves` when you move to
    0.13.0, and not before.

Two faults in 0.12.0 can stop the backup in step 2. 0.13.0 fixes both, and neither harms your data:

- **It says "another backup is running", and none is.** Run `docker compose restart backup`, then the command again.
- **The backup fails because Postgres doesn't start again after a restart.** `docker compose logs postgres` then says
    `postgres_password: Permission denied`. Do step 3 now, then make the backup with the new version, before you start the rest of it:

    ```bash
    docker compose pull
    docker compose up -d postgres backup
    docker compose exec backup tealeaves-backup.sh once
    ```

    Copy the newest file to another place, and go on with step 4.

## Going back

An older version can't use the database once a newer one has started, because the newer one changes it. So going back means
going back to the backup from step 2, and losing what was imported and analysed since. From 0.14.0 on, an older version that is
started on the newer database imports nothing, and an export that it took from the inbox goes to `failed/`: upload that one again.

1. **Put the older version's compose file back.** Setting `TEALEAVES_TAG` in the new file isn't enough: the new file can use
    commands that the older version doesn't have, and it looks for the images at an address that has none before 0.13.0.
    Remove `TEALEAVES_TAG` from `.env` too, if it is there.

    - **To 0.13.0 or later:** `mv docker-compose.old.yml docker-compose.yml`
    - **To 0.12.0:** `mv compose.old.yaml compose.yaml`, then delete `docker-compose.yml`.

    If you didn't keep the old file, get it from its release. For 0.12.0, delete `docker-compose.yml` and run the line below. For a
    later version, put its number in the address and save the file as `docker-compose.yml`.

    ```bash
    curl -fsSLo compose.yaml https://github.com/kissahq/tealeaves/releases/download/v0.12.0/compose.yaml
    ```

    With a compose file of your own, undo the changes you made for the new version, the image address included, and set
    `TEALEAVES_TAG` to the older version.

2. **To 0.12.0 only, keep the newer Postgres.** 0.12.0's own doesn't start on a database that is there already, so starting the
    older version after the restore would fail, with `postgres_password: Permission denied` in the log of `postgres`. Save this as
    `docker-compose.override.yml`, beside the compose file, with the version you are leaving in place of `X.Y.Z`. If you
    have that file already, add the `postgres` part to it:

    ```yaml
    services:
      postgres:
        image: ghcr.io/kissahq/tealeaves/app-postgres:X.Y.Z
    ```

    Then start Postgres. The second command should say `healthy`:

    ```bash
    docker compose up -d --wait postgres
    docker compose ps postgres
    ```

    With your next update to 0.13.0 or later, take the `postgres` part out again before you start the new version, or
    delete the file if nothing else is in it.

3. **[Restore the backup](../guides/restoring.md#in-place-of-the-live-database)** you made before the update in place of the live database. Its last
    commands start the older version on it.
4. **Redo what the backup doesn't know about,** such as access you withdrew: [after a restore](../guides/restoring.md#after-a-restore)
    has the list.

With `app/docker-compose.yml`, [going back](older-installs.md#going-back) has its own steps.

## Checking where an image came from

To check that an image was built by this repository's workflow from the tagged commit, before you run it, use the GitHub
CLI on any computer:

```bash
gh attestation verify oci://ghcr.io/kissahq/tealeaves/app:X.Y.Z -R kissahq/tealeaves
```

The same works for `app-gpu` and `app-postgres`, and for a pre-release tag. GitHub's docs suggest running
`docker login ghcr.io` first if it can't read the image. It checks the build provenance that the release workflow signed
and pushed beside the image, and prints the workflow and commit it names. Images built after 0.8.0-rc.1 have one.

The repository moved to `kissahq` before 0.13.0. **Images up to 0.12.0 stay at `ghcr.io/alphyriver/tealeaves`**, signed under
that name, so check one of those with the signature kept beside the image:

```bash
gh attestation verify oci://ghcr.io/alphyriver/tealeaves/app:0.12.0 -R alphyriver/tealeaves --bundle-from-oci
```

**Next:** [what each release changed, on GitHub](https://github.com/kissahq/tealeaves/releases). If something doesn't start, see
[troubleshooting](../guides/troubleshooting.md).
