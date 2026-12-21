# Releasing

A release is a version number, a git tag `vX.Y.Z` on main, a GitHub release, and three images in GitHub's container registry:

| Image | What it is |
|---|---|
| `ghcr.io/alphyriver/tealeaves/app` | The `base` target: importer, API, MCP server |
| `ghcr.io/alphyriver/tealeaves/app-gpu` | The `gpu` target: the worker, with PyTorch for CUDA 12.8 |
| `ghcr.io/alphyriver/tealeaves/app-postgres` | Postgres 19 with pgvector, which upgrades Postgres 16 data by itself on its first start (`app/postgres`, [upgrading Postgres](upgrading-postgres.md)) |

Each app image has the commit it was built from baked in as `TEALEAVES_COMMIT`, so every analysis run records exactly which code produced it.

## How it works

Releases are made by [release-please](https://github.com/googleapis/release-please) from the commit messages on main, which follow [Conventional Commits](https://www.conventionalcommits.org/).

1. You merge pull requests as usual. CI runs on each: unit tests, the version check, `docker compose config`, and a build of the base image.
2. After each merge, the **Release** workflow runs the CI checks on main and then release-please, which keeps one **release pull request** open, titled `chore(main): release X.Y.Z`. It picks the next version from the commit types since the last release, bumps the version in `app/pyproject.toml`, `app/tealeaves/__init__.py` and `app/docker-compose.yml`, and adds the release notes to [CHANGELOG.md](../CHANGELOG.md). Each later merge updates it.
3. When you want to release, merge the release pull request. The workflow then:
   - tags the commit `vX.Y.Z` and creates a draft GitHub release with those notes,
   - builds the three images from that commit, from scratch, and pushes them tagged `X.Y.Z`, `X.Y`, `latest` and `sha-<commit>`, with an SBOM and build provenance attached,
   - builds them reproducibly (`SOURCE_DATE_EPOCH` fixed at 2025-01-01, timestamps rewritten), so a layer whose files didn't change keeps its digest and the server pulls only what changed: usually the app's code, a few MB, not the 7 GB PyTorch layer. The images' own creation date therefore reads 2025-01-01; the `org.opencontainers.image.created` label has the real time,
   - adds the image digests to the notes and publishes the release.

Nothing is released until you merge the release pull request, so you choose when. The release stays a draft until the images are pushed. If a run fails partway, re-run its failed jobs from the Actions tab; release-please won't make the release twice.

The version check (`python3 app/tools/release.py check`) runs in CI and fails if the three files and `.release-please-manifest.json` disagree. Don't bump versions by hand.

## Commit messages

release-please reads the messages of the commits on main. Squash merging uses the pull request's title as the message, so a conventional **pull request title** is what counts:

| Title starts with | Release notes section | Next version, while below 1.0 |
|---|---|---|
| `feat:` | New features | minor (0.1.0 → 0.2.0) |
| `fix:`, `perf:` | Fixes, Performance | patch (0.1.0 → 0.1.1) |
| `research:` | Research | patch |
| `docs:` | Docs | patch |
| `deps:`, `revert:` | Dependencies, Reverts | patch |
| `ci:`, `chore:`, `build:`, `test:`, `refactor:`, `style:` | left out | no release on their own |
| `feat!:` or a `BREAKING CHANGE:` footer | Breaking changes | minor while below 1.0, major after |

Use **feat** for new features, new metrics, a database migration, or anything that changes results or needs a config change on the server, and **fix** or **docs** for changes that leave results and setup as they were. A scope is optional (`feat(import): ...`). A metric definition change also bumps its own version (for example `STATS_VERSION`), which run records keep separately.

To release a specific version, put `Release-As: 0.3.0` in the body of a commit on main. To reword the notes, edit them in the release pull request's description just before you merge it, and in `CHANGELOG.md` on its branch to match. The GitHub release takes its notes from the description, and release-please rewrites both whenever another merge updates the pull request.

The 0.7.0 notes need one such edit. Most of their entries were merged before the repository was rebuilt on 2026-12-21, so their `(#N)` numbers are from the earlier, private repository and link to nothing or the wrong item here. Just before merging the 0.7.0 release pull request, run `python3 app/tools/fix_changelog_links.py CHANGELOG.md` on its branch, and pass its description through the same script with `-` to read standard input. The script turns those numbers into "archived PR N" and leaves later ones as they are, and running it again changes nothing. Releases after 0.7.0 don't need it.

## Running a release on the server

The images are public, so pulling them needs no login. Releases up to 0.7.0-rc.3 were published under the earlier names `ghcr.io/alphyriver/tealeaves`, `-gpu` and `-postgres`, which are private: to run one of those, log in once with a classic personal access token that has only the `read:packages` scope (`echo "<token>" | docker login ghcr.io -u alphyriver --password-stdin`) and set `TEALEAVES_IMAGE=ghcr.io/alphyriver/tealeaves`. On the server:

```bash
cd tealeaves && git fetch --tags && git checkout vX.Y.Z   # the compose file and config example that match the images
cd app
cat >> .env <<'ENV'
TEALEAVES_IMAGE=ghcr.io/alphyriver/tealeaves/app
TEALEAVES_TAG=X.Y.Z
ENV
docker compose pull
docker compose --profile ollama up -d --no-build
```

`.env` is ignored by git, so the setting stays when you update. To move to a newer release, check out its tag, change `TEALEAVES_TAG`, pull, and `up -d --no-build` again. Leave both variables out to build the images on the server as before (`TEALEAVES_COMMIT=$(git rev-parse HEAD) docker compose build`).

## Trying a release on the server first

Some changes ship switched off until they've been checked on the server, and the commands for those checks only exist in the new version. To get them there before the release is published, build pre-release images by hand:

```bash
gh workflow run prerelease.yml -f tag=0.7.0-rc.1
```

The workflow (`.github/workflows/prerelease.yml`) builds the three images from the open release pull request's branch, which is main with the next version filled in, and pushes them as `0.7.0-rc.1` and `sha-<commit>`. The tag has to be that branch's version with `-rc.N` added, or the run stops. It then creates the GitHub release `v0.7.0-rc.1` on that commit, marked as a pre-release and never as latest, with the image digests; it stops rather than replace a release that exists. It never moves the `latest` or `0.7` image tags, so release-please and the published releases are left alone. Run it again with `-rc.2` after more changes merge. Set `TEALEAVES_TAG` to the pre-release tag on the server, as in the previous section.

A pre-release may run new migrations, so going back to the previous release afterwards isn't supported: move forward to the next pre-release or the release itself.

## One-time setup on GitHub

- **Let Actions open the release pull request (required).** Settings > Actions > General > Workflow permissions: tick **Allow GitHub Actions to create and approve pull requests**. Without it, release-please can't open its pull request.
- **Squash merging with the pull request title (recommended).** Settings > General > Pull Requests: allow squash merging, set its default message to **Pull request title**, and turn off merge commits, so each merge leaves one conventional commit on main.
- **Actions minutes.** Private repositories get a monthly allowance. A release builds the CUDA image, which takes a while, so expect a release to use a few tens of minutes. Pull request CI skips the CUDA image.
- **Protect release tags (recommended).** Settings > Rules > Rulesets > New tag ruleset, target `v*`, with **Restrict updates** and **Restrict deletions**. Leave **Restrict creations** off, because the Release workflow creates the tags.
- **Immutable releases (recommended, if your plan offers it).** Settings > General > Releases > Enable release immutability. Tags then can't be moved or reused once released. The notes stay editable.
- **Require CI before merging (optional).** A branch ruleset on main that requires the "Tests and version check" check. GitHub doesn't run CI on pull requests opened with a workflow's own token, so the release pull request would never get that check. If you require it, add a fine-grained personal access token as the secret `RELEASE_PLEASE_TOKEN`, limited to this repository with Contents and Pull requests read and write; the workflow uses it in place of its own token when it's there. Without the secret nothing else is needed, because the Release workflow runs the checks on main before release-please.

Dependabot opens a weekly pull request when any of the pinned GitHub Actions has a new release. Its titles start with `ci:`, so they don't start a release on their own.

## Choices, and what's left out

- **The version bump is a reviewed pull request** written by release-please, not a tag pushed from a laptop, so every release goes through CI and leaves a record of what was released and why. The release notes come from the commit messages, so they are only as good as the pull request titles.
- **Actions are pinned to full commit SHAs**, with the version in a comment for Dependabot, and every job starts with no permissions and asks only for what it needs. Checkouts don't keep the token.
- **Release builds use no cache**, so a release is built from fresh base images and packages rather than from layers a pull request could have written.
- **No signed attestations from GitHub.** `actions/attest-build-provenance` needs GitHub Enterprise Cloud for private repositories; the images carry BuildKit's own SBOM and provenance instead.
- **Python packages aren't locked.** The Dockerfile installs the newest versions that match `pyproject.toml`, so two builds of the same commit can differ. A dependency that publishes a new version in between also gives its layer new bytes, so that release downloads it again. Each image's SBOM lists what it got. A lock file would make builds repeatable and is worth adding before results are compared across releases.
- **amd64 only**, for the home server.
