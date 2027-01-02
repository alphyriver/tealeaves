# Releasing

A release is a version number, a git tag `vX.Y.Z` on main, a GitHub release, and three images in GitHub's container registry:

| Image | What it is |
|---|---|
| `ghcr.io/kissahq/tealeaves/app` | The `base` target: importer, API, MCP server |
| `ghcr.io/kissahq/tealeaves/app-gpu` | The `gpu` target: the worker, with PyTorch for CUDA 13.2 |
| `ghcr.io/kissahq/tealeaves/app-postgres` | Postgres 19 with pgvector (`app/postgres`, [Postgres](../install/postgres.md)) |

Each app image has the commit it was built from baked in as `TEALEAVES_COMMIT`, so every analysis run records exactly which code produced it.

## How it works

Releases are made by [release-please](https://github.com/googleapis/release-please) from the commit messages on main, which follow [Conventional Commits](https://www.conventionalcommits.org/).

1. You merge pull requests as usual. CI runs on each: unit tests, the version check, `docker compose config`, and a build of the base image. The **Security** workflow runs too (see [Security checks](#security-checks)).
2. After each merge, the **Release** workflow runs the CI checks and the security checks on main and then release-please, which keeps one **release pull request** open, titled `chore(main): release X.Y.Z`. It picks the next version from the commit types since the last release, bumps the version in `app/pyproject.toml`, `app/tealeaves/__init__.py`, `app/docker-compose.yml`, `docker/docker-compose.yml`, `docker/docker-compose.demo.yml`, `docker/example.env` and `zensical.toml`, and adds the release notes to [CHANGELOG.md on GitHub](https://github.com/kissahq/tealeaves/blob/main/CHANGELOG.md). Each later merge updates it.
3. When you want to release, merge the release pull request. The workflow then:
    - tags the commit `vX.Y.Z` and creates a draft GitHub release with those notes,
    - builds the three images from that commit, from scratch, and pushes them tagged `X.Y.Z`, `X.Y`, `latest` and `sha-<commit>`, with an SBOM and build provenance attached,
    - builds them reproducibly (`SOURCE_DATE_EPOCH` fixed at 2025-01-01, timestamps rewritten), so a layer whose files didn't change keeps its digest and the server pulls only what changed: usually the app's code, a few MB, not the 7 GB PyTorch layer. The images' own creation date therefore reads 2025-01-01; the `org.opencontainers.image.created` label has the real time,
    - adds the image digests to the notes, and `docker-compose.yml`, `docker-compose.demo.yml` and `example.env` for the [install guide](../install/install.md) (and the first also as `compose.yaml`, its name in 0.12.0), and publishes the release,
    - starts the **Docs website** workflow, which builds the [docs website](https://tealeaves.pages.dev/) from the tag and publishes it.

If people have to do something before or after updating, or the release deletes data, write it at the top of the GitHub
release's notes, under "Before you upgrade" and "After you upgrade", as 0.12.0 does. The [updating](../install/updating.md) page
sends people there. These two sections go in the release's notes only, not in `CHANGELOG.md`.

Nothing is released until you merge the release pull request, so you choose when. The release stays a draft until the images are pushed. If a run fails partway, re-run its failed jobs from the Actions tab; release-please won't make the release twice.

The version check (`python3 app/tools/release.py check`) runs in CI and fails if those seven files and `.release-please-manifest.json` disagree. Don't bump versions by hand.

## The docs website

The **Docs website** workflow (`.github/workflows/docs-site.yml`) publishes it to Cloudflare Pages. `app/tools/docs_site.py` decides what goes where:

| What | When | Address |
|---|---|---|
| Latest | after each release, from its tag | <https://tealeaves.pages.dev/> |
| Each release from 0.13.0 on | after the release, and twice a month | its own, such as `https://v0-13-0.tealeaves.pages.dev/` |
| Next | when a change to the docs reaches `main`, and twice a month | `https://preview.tealeaves.pages.dev/` |

The menu in the header lists them. The releases in it come from `CHANGELOG.md`, so nobody keeps a list, and a release's pages keep the list of their time. Only the website is for search engines.

The runs twice a month are there because Cloudflare deletes what is older than 30 days and not among the project's 100 newest, and each change to Next counts.

To publish one again, run the workflow by hand:

```bash
gh workflow run docs-site.yml -f docs_tag=v0.13.0
```

A release that isn't the newest goes to its own address only, and `main` there means Next. The publishing job uses the `docs-site` environment, which only `main` can use and which holds `CLOUDFLARE_ACCOUNT_ID` and `CLOUDFLARE_API_TOKEN` (a token that can only edit Pages). Without the token, the job says so and publishes nothing. The version of wrangler, Cloudflare's tool, is in the workflow; Dependabot doesn't update it.

## Security checks

The **Security** workflow (`.github/workflows/security.yml`, #159) runs on every pull request and push to main, every Monday (new advisories appear without a code change), and inside the Release workflow, so nothing is released while it fails:

- **Dependency audit:** `pip-audit` over the lock files (`app/requirements/image.txt`, `test.txt`, `audit.txt`, its own tools, and `docs.txt`, for the docs website). They are pinned with hashes, so nothing is resolved. Any known vulnerability fails, since PyPI advisories often carry no severity.
- **Image scan:** Trivy over the base and Postgres images, built from the pull request. It fails on a HIGH or CRITICAL finding that has a fixed version; findings with no fix yet are counted in the job summary but don't fail. The Postgres image runs `apt-get upgrade` when it is built, so Debian's fixes since the base image are in. The GPU image is only built at release, so the Release workflow scans it after the push, as a report.
- **Secret scan:** gitleaks over a pull request's own commits, or the whole history on main and on the weekly run. Found values are redacted in the log.

An accepted finding goes in `.github/security-exceptions.yaml`, the only place for exceptions, with a reason and a `review_by` date. `python app/tools/security_exceptions.py check` fails when an entry has no reason or its date has passed, and every scan runs it first. Look again by that date, then remove the entry or move the date with a new reason. The scanners' own versions (Trivy and gitleaks images) are at the top of the workflow; Dependabot doesn't update them.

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

[What each kind of release may change](../reference/stability.md#what-each-kind-of-release-may-change) is the promise these
types keep. From 1.0.0 on, these never go out in a patch release, so each is a `feat:` even when it comes with a fix: a migration,
a new setting or MCP tool, retiring one, and needing a newer Docker, Compose or graphics driver.

Use **feat** for new features, new metrics, a database migration, or anything that changes results or needs a config change on the server, and **fix** or **docs** for changes that leave results and setup as they were. A scope is optional (`feat(import): ...`). A metric definition change also bumps its own version (for example `STATS_VERSION`), which run records keep separately. The worker sees the new version at its next start and counts every figure again, once.

Until 1.0.0 there are minor releases only, one for each milestone. release-please works out the number, so don't use its `Release-As` footer to choose another, and leave its files alone in other pull requests. 1.0.0 is the exception, because release-please stays below it whatever the commits are: when the owner decides to release it, `Release-As: 1.0.0` goes in the body of a commit on main. A milestone with one `feat` in it is a minor release; if the release pull request shows a patch number, nothing merged since the last release was a feature, and the owner decides whether to wait for one.

To reword the notes, edit them in the release pull request's description just before you merge it, and reword the same entries in `CHANGELOG.md` on its branch to match. Only "Before you upgrade" and "After you upgrade" stay out of `CHANGELOG.md`. The GitHub release takes its notes from the description, and release-please rewrites both whenever another merge updates the pull request.

The 0.7.0 notes need one such edit. Most of their entries were merged before the repository was rebuilt on 2026-12-21, so their `(#N)` numbers are from the earlier, private repository and link to nothing or the wrong item here. Just before merging the 0.7.0 release pull request, run `python3 app/tools/fix_changelog_links.py CHANGELOG.md` on its branch, and pass its description through the same script with `-` to read standard input. The script turns those numbers into "archived PR N" and leaves later ones as they are, and running it again changes nothing. Releases after 0.7.0 don't need it.

## Trying a release before it is published

Some changes ship switched off until they've been checked on a real install, and the commands for those checks only exist in the new version. To get them there before the release is published, build pre-release images by hand:

```bash
gh workflow run prerelease.yml -f tag=0.7.0-rc.1
```

The workflow (`.github/workflows/prerelease.yml`) builds the three images from the open release pull request's branch, which is main with the next version filled in, and pushes them as `0.7.0-rc.1` and `sha-<commit>`. The tag has to be that branch's version with `-rc.N` added, or the run stops. It then creates the GitHub release `v0.7.0-rc.1` on that commit, marked as a pre-release and never as latest, with the image digests; it stops rather than replace a release that exists. It never moves the `latest` or `0.7` image tags, so release-please and the published releases are left alone. Run it again with `-rc.2` after more changes merge. Set `TEALEAVES_TAG` in `.env` to the pre-release tag, with the compose file from that commit ([updating](../install/updating.md)).

A pre-release may run new migrations, so going back to the previous release afterwards isn't supported: move forward to the next pre-release or the release itself.

## One-time setup on GitHub

The repository is public and set up as below. The list says where each setting lives, so a fork can repeat it. GitHub-hosted runners cost nothing on a public repository, so the CUDA image a release builds uses no paid minutes.

- **Actions can open the release pull request.** Settings > Actions > General > Workflow permissions: **Allow GitHub Actions to create and approve pull requests** is ticked. Without it, release-please can't open its pull request.
- **Actions must be pinned to a full commit SHA.** Settings > Actions > General, under the allowed actions policy: **Require actions to be pinned to a full-length commit SHA** is ticked. A workflow that uses an action by tag or branch fails, so a new action goes in pinned, with its version in a comment for Dependabot.
- **Squash merging only, with the pull request title.** Settings > General > Pull Requests: squash merging is the only method, its commit title is the **Pull request title** and its message is blank, and branches are deleted after merging. Each merge leaves one conventional commit on main.
- **main takes only pull requests with green checks.** Settings > Rules > Rulesets, the branch ruleset `main`: changes arrive only as squash-merged pull requests, with linear history, no force pushes and no deletion. Four checks must pass: **Tests and version check**, **Backup and restore**, **Base image builds** and **Page screenshots**. No approving review is required. Repository admins can bypass the ruleset, but only when merging a pull request.
- **The release pull request and the required checks.** GitHub doesn't run CI on pull requests opened with a workflow's own token, so the release pull request gets none of the four checks. Either an admin merges it through the bypass, or a fine-grained personal access token is added as the secret `RELEASE_PLEASE_TOKEN`, limited to this repository with Contents and Pull requests read and write. The workflow uses that token in place of its own when it's there, and then CI runs on the release pull request. Either way, the Release workflow runs the checks on main again before release-please tags the release.
- **Screenshots go to a repository of their own.** The Screenshots workflow commits to `tealeaves-pictures` of the same owner, on `main`: every picture in the folder `main`, and in a folder for each pull request those that differ from it. It does so with an SSH key: its public half is a deploy key with write access there, and its private half is the Actions secret `PICTURES_DEPLOY_KEY` here. It can write to nothing else. Without the secret, as in a fork, the pictures are only in the run's artifacts, for 30 days. The pictures' repository has a branch ruleset `main` too, which blocks force pushes and deletion: every commit is kept, so a link to a picture by commit goes on working. The repository's name is set once, as `PICTURES_REPOSITORY` in `.github/workflows/screenshots.yml`. Older pictures are in `tealeaves-screenshots`, which nothing writes to any more (#597).
- **The images are public.** An organisation's packages start private, so the first images published under a new owner can't be pulled by anyone else. Publish a [pre-release](#trying-a-release-before-it-is-published) first, then open the organisation's Packages page and, for each of `tealeaves/app`, `tealeaves/app-gpu` and `tealeaves/app-postgres`, choose Package settings > Change visibility > **Public**. `docker logout ghcr.io` and then `docker pull` shows that it worked. Do this before the release itself, which becomes the latest one as soon as its images are pushed.
- **Release tags can't be moved or deleted.** Settings > Rules > Rulesets, the tag ruleset `release tags` on `refs/tags/v*`: updates, deletions and force pushes are blocked. Creating tags is allowed, because the Release and pre-release workflows create them.
- **Releases are immutable.** Settings > General > Releases: release immutability is on. Once a release or pre-release is published, its tag and files can't change and its tag can't be used again; the notes stay editable. So a pre-release number is never reused: if a `-rc.N` run fails after its release was created, run the next number.
- **Secret scanning with push protection.** Settings > Advanced Security: secret scanning is on, and push protection blocks a push that contains a recognised secret. Dependabot security updates are on, and CodeQL's default setup checks the Python, the JavaScript and the workflows on every pull request. Its checks aren't among the required four.

Dependabot opens a weekly pull request when any of the pinned GitHub Actions has a new release. Its titles start with `ci:`, so they don't start a release on their own.

## Choices, and what's left out

- **The version bump is a reviewed pull request** written by release-please, not a tag pushed from a laptop, so every release goes through CI and leaves a record of what was released and why. The release notes come from the commit messages, so they are only as good as the pull request titles.
- **Actions are pinned to full commit SHAs**, with the version in a comment for Dependabot, and every job starts with no permissions and asks only for what it needs. Checkouts don't keep the token.
- **Release builds use no cache**, so a release is built from fresh base images and packages rather than from layers a pull request could have written.
- **Signed build provenance from GitHub as well as BuildKit's.** Each image carries BuildKit's SBOM and provenance, which say what went in, and `actions/attest` adds a SLSA build provenance attestation signed by GitHub, which anyone can check came from this repository's workflow. Attestations are free on a public repository.
- **Python packages are locked** (#33). The images and CI install from `app/requirements/image.txt` and `app/requirements/test.txt`, which pin every package to a version and its hashes, so two builds of the same commit get the same packages and a release that changes only app code reuses the dependency layer. `bash tools/lock.sh` in `app/` rewrites them after a change to the dependencies in `pyproject.toml` (`--upgrade` moves every pin to the newest allowed version), and CI fails if they no longer match. Dependabot's pip updates change the lock files too. The two spaCy models the anonymiser finds names with are locked in `models.txt` (#351), as release wheels with their hashes, for the spaCy in `image.txt`: when that moves to a version they don't fit, CI fails until `bash tools/lock.sh` has run. Nothing else is installed in either image but the app itself. The GPU image adds two locks (#161), written by the same script: `torch.txt`, PyTorch and its CUDA libraries, and `gpu.txt`, the GPU extra on top (transformers, GLiNER). `torch.txt` takes three packages from PyPI in place of PyTorch's own index: setuptools, at the newest version PyTorch allows, and Jinja2 and MarkupSafe, which that index lists without a hash. PyTorch's 7 GB layer depends on `torch.txt` alone, so it stays the same from release to release, `--upgrade` included. To move it, change `app/requirements/torch.in`, run `bash tools/lock.sh`, check that the worker's models still load on the GPU, and expect the server to pull the layer once.
- **amd64 only.** The GPU image is built for NVIDIA cards on x86-64.
