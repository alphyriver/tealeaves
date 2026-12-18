# Releasing

A release is a version number, a git tag `vX.Y.Z` on main, a GitHub release, and two images in GitHub's container registry:

| Image | What it is |
|---|---|
| `ghcr.io/alphyriver/tealeaves` | The `base` target: importer, API, MCP server |
| `ghcr.io/alphyriver/tealeaves-gpu` | The `gpu` target: the worker, with PyTorch for CUDA 12.8 |

Each image has the commit it was built from baked in as `TEALEAVES_COMMIT`, so every analysis run records exactly which code produced it.

## How it works

The version lives in three places that must agree: `app/pyproject.toml`, `app/chatanalysis/__init__.py`, and the default image tag in `app/docker-compose.yml`. `app/tools/release.py` checks and bumps all three together.

1. You open a pull request that bumps the version.
2. CI runs on it: unit tests, the version check, `docker compose config`, and a build of the base image.
3. You merge it. The **Release** workflow sees that the version in `app/pyproject.toml` changed and:
   - runs the same CI checks on the merged commit,
   - builds both images from scratch and pushes them tagged `X.Y.Z`, `X.Y`, `latest` and `sha-<commit>`, with an SBOM and build provenance attached,
   - creates the tag `vX.Y.Z` on that commit and a GitHub release whose notes list the image digests and the merged pull requests.

Nothing is published when the version is already tagged or didn't change, so a re-run is safe. Nothing is ever tagged or released before the images are pushed.

## Cutting a release

From an up-to-date main:

```bash
git switch -c release/next
python3 app/tools/release.py bump minor        # or patch, major, or an exact version like 0.3.0
git commit -am "Release v$(python3 app/tools/release.py check)"
git push -u origin release/next
```

Open the pull request, let CI pass, and merge. The bump also adds a `### Release vX.Y.Z` entry to [CHANGELOG.md](CHANGELOG.md) under today's date; edit it in the pull request if you want to say more about what the release changes.

Which part to bump, while tealeaves is below 1.0:

- **minor** for new features, new metrics, a database migration, or anything that changes results or needs a config change on the server;
- **patch** for fixes and docs that leave results and setup as they were.

A metric definition change also bumps its own version (for example `STATS_VERSION`), which run records keep separately.

### The first release

Version 0.1.0 has never been released. To publish it as it is, open **Actions > Release > Run workflow** on main. Running the workflow by hand works the same way later, to finish a release whose run failed partway.

## Running a release on the server

The images are private, like the repository, so the server needs to log in once. Make a classic personal access token with only the `read:packages` scope, then on the server:

```bash
echo "<token>" | docker login ghcr.io -u alphyriver --password-stdin
cd tealeaves && git fetch --tags && git checkout v0.2.0   # the compose file and config example that match the images
cd app
cat >> .env <<'ENV'
TEALEAVES_IMAGE=ghcr.io/alphyriver/tealeaves
TEALEAVES_TAG=0.2.0
ENV
docker compose pull
docker compose --profile ollama up -d --no-build
```

`.env` is ignored by git, so the setting stays when you update. To move to a newer release, check out its tag, change `TEALEAVES_TAG`, pull, and `up -d --no-build` again. Leave both variables out to build the images on the server as before (`TEALEAVES_COMMIT=$(git rev-parse HEAD) docker compose build`).

## One-time setup on GitHub

None of this needs a secret: the workflows use the token GitHub gives each run, with only the permissions each job asks for.

- **Actions minutes.** Private repositories get a monthly allowance. A release builds the CUDA image, which takes a while, so expect a release to use a few tens of minutes. Pull request CI skips the CUDA image.
- **Protect release tags (recommended).** Settings > Rules > Rulesets > New tag ruleset, target `v*`, with **Restrict updates** and **Restrict deletions**. Leave **Restrict creations** off, because the Release workflow creates the tags.
- **Immutable releases (recommended, if your plan offers it).** Settings > General > Releases > Enable release immutability. Tags then can't be moved or reused once released.
- **Require CI before merging (optional).** A branch ruleset on main that requires the "Tests and version check" check.
- **Labels for release notes (optional).** Release notes group pull requests by label (`.github/release.yml`): `breaking`, `enhancement`, `bug`, `documentation` or `research`. Unlabelled ones go under "Other changes", and `skip-changelog` leaves one out.

Dependabot opens a weekly pull request when any of the pinned GitHub Actions has a new release.

## Choices, and what's left out

- **The version bump is a reviewed pull request**, not a tag pushed from a laptop, so every release goes through CI and leaves a record of what was released and why.
- **Actions are pinned to full commit SHAs**, with the version in a comment for Dependabot, and every job starts with no permissions and asks only for what it needs. Checkouts don't keep the token.
- **Release builds use no cache**, so a release is built from fresh base images and packages rather than from layers a pull request could have written.
- **No signed attestations from GitHub.** `actions/attest-build-provenance` needs GitHub Enterprise Cloud for private repositories; the images carry BuildKit's own SBOM and provenance instead.
- **Python packages aren't locked.** The Dockerfile installs the newest versions that match `pyproject.toml`, so two builds of the same commit can differ. Each image's SBOM lists what it got. A lock file would make builds repeatable and is worth adding before results are compared across releases.
- **amd64 only**, for the home server.
