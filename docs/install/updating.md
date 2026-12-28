# Updating

[What each kind of release may change](../reference/stability.md#what-each-kind-of-release-may-change) says what to expect from an
update.

1. **Read the [release notes on GitHub](https://github.com/kissahq/tealeaves/blob/main/CHANGELOG.md)** of every version since yours. They say when a release changes the
    compose file, removes data, or needs a step of its own.
2. **Take a backup:** `docker compose exec backup tealeaves-backup.sh once`.
3. **Get the new `docker-compose.yml`**, as in step 1 of [installing](install.md). Each release carries its own,
    with that version as the default `TEALEAVES_TAG`. Keep your `.env`, and remove `TEALEAVES_TAG` from it if you set it.
    If you changed the compose file, set `TEALEAVES_TAG` in `.env` to the new version instead, and make any change the
    release notes name in yours.

    From 0.13.0 on, the images come from `ghcr.io/kissahq/tealeaves`. The new file has that address. In a compose file of
    your own, or in `TEALEAVES_IMAGE` in an [older install](older-installs.md), change it from
    `ghcr.io/alphyriver/tealeaves` when you move to 0.13.0, and not before.

    Releases before 0.13.0 called the file `compose.yaml`. If yours has that name, delete it once the new one is there, or
    Docker Compose keeps using it. Nothing else changes: the containers, volumes and `.env` stay the same.

4. **Pull and start:**

    ```bash
    docker compose pull
    docker compose up -d
    ```

    If `.env` has no `COMPOSE_PROFILES` line, add the profiles you use to both, such as `docker compose --profile ollama up -d`,
    or add the line.

5. **Open Status.** It says when a setting needs a look and shows the worker carrying on.
6. **Remove the old images** once all is well. `docker image ls` lists them; `docker image rm` with the old tag removes
    one. `docker image prune -a` is quicker, but deletes every image on the machine that no container uses.

Going back to an older version isn't supported once the new one has started, because it changes the database when it
starts. To go back, restore the backup from step 2 into the older version.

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
