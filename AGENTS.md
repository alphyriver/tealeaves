# Working on tealeaves

The rules for everyone who changes tealeaves, AI agents above all. `CLAUDE.md` imports this file, so change a rule here.

tealeaves is a self-hosted app that analyses its owner's own chat history (Telegram now; WhatsApp and Instagram
exports planned). The app is in `app/`, the docs in `docs/`, sorted by who reads them
(`docs/README.md` lists every page).

## Before you start
- Read `README.md` and `docs/` (start with `docs/developer/architecture.md`). `docs/developer/history/` is no longer
  current.
- Read the open milestone's tracker issue (titled "X.Y.Z plan: ... (tracking)"). It lists the order of work and a
  decisions log. Read it again after any compaction.

## Tests
- Setup is in `docs/developer/development.md`: a virtualenv with `pip install -e ".[test]"` and a throwaway
  Postgres 19 with pgvector (`pgvector/pgvector:1.0.0-pg19`, database `tealeaves`) behind `DATABASE_URL`. The
  tests empty every table, so never point them at a database with real chats. Without `DATABASE_URL` the
  database tests skip and the run tests less than CI.
- Before every push, run the full suite and `ruff check .`, both in `app/`. `python tools/run_tests.py` is the suite as
  CI runs it: it fails below 90% coverage (it is close to 100%), so new code needs tests. Never run two test runs
  against the same Postgres server: each empties its database, and a few tests look at the whole server.
- A change to the dependencies in `app/pyproject.toml` needs `bash tools/lock.sh` (in `app/`) and the rewritten
  `app/requirements/` in the same PR; CI checks they match.
- CI's Screenshots workflow takes every page on the demo seed at desktop width and 390px and commits those that differ
  from `main`'s to the repository `kissahq/tealeaves-pictures`, in a folder per PR (`pr-N`). The before picture is in
  the folder `main` of the same commit, and the folder's README shows both side by side. Use those for before and after
  pictures. Link to them by commit, as the run's summary does: a folder is replaced by the PR's next run, but its
  commits are kept. Older pictures are in `kissahq/tealeaves-screenshots`.

## How work runs
- One issue per change, one PR per issue, branched from main. No stacked PRs. An agent has at most three PRs of new
  work open at a time, so that reviews keep up.
- PRs are squash-merged with the PR title as the commit message, so the title must be a conventional commit
  (`feat:`, `fix:`, `docs:` ...; `docs/developer/releasing.md` says which types reach the
  release notes).
- The reviewing agent keeps the milestone's tracker: it ticks it as PRs merge, and adds decisions to its log.
- File any other bug you find as an issue; don't add it to the PR. The owner says whether it goes in the current release.
- A PR that changes a page gets before and after screenshots in its description.
- Commit with a GitHub no-reply address, never a private one.
- Don't edit release-please's files (`CHANGELOG.md`, `.release-please-manifest.json` and the version numbers) in a PR of
  your own, and don't use `Release-As`. Until 1.0.0 there are minor releases only. `docs/developer/releasing.md` says
  how the notes are reworded and how 1.0.0 is released.
- Agents build each change and send the PR to the reviewing agent. It checks code style, consistency with the
  existing code and best practice, and squash-merges once CI is green, all tests pass, coverage is OK and the
  screenshots are verified. The agent that built a PR never merges it, and never closes someone else's.
- Release PRs (`chore(main): release X.Y.Z`, opened by release-please) are the owner's to merge. Deploying to the
  home server goes through the deploy repo, by the reviewing agent and only with the owner's OK; cloud agents can't
  reach the server. While a release PR is open, every merge to main goes into that release.

## When a PR is ready
Review it yourself first, as a reader who didn't write it, and answer and resolve every security thread on it. Then take
it out of draft and comment, starting with "Ready for review":
1. the commit, and the result of the full suite on it;
2. CI: green, or which check failed and why;
3. for a page change, before and after pictures at desktop width and 390px that you have looked at yourself;
4. anything you chose yourself, and anything you're unsure about.

Then leave the branch alone until the reviewing agent answers there, with "Approved" or the changes needed. After those,
comment "Ready for review" again with the new commit. If you're blocked, comment "Blocked", with the question.

## Privacy
- The repository is public and the app reads private chats. Use invented or demo data only, everywhere: never a real
  person's name, initials, phone number, username, town or address.
- Text for an outside model or a connected app goes through the anonymiser and fails closed: when it can't be checked,
  nothing is sent. The privacy level (`privacy/level.py`) says which failing checks stop it; new code asks it, never
  `gate.status` alone. On its third level, As written,
  `Anonymiser.as_written` makes the text instead, and the owner alone chooses that. `docs/reference/privacy.md` lists everything that may leave the server, and `name-checks.md` beside it how; name any new outside
  connection in the PR.
- Real names from the owner's chats must never reach Claude or any outside LLM. Only the local model may see
  them, and only when the owner has allowed it, or an outside one on the level As written, which the owner sets in the app.
- Claude reaches tealeaves only through the tealeaves MCP server, whose responses all pass through
  `Anonymiser.pseudonymise` (or `as_written`, on that level) and the outbound log. Never add a path around that. There is no API key for
  Anthropic or another provider unless an admin adds one (#8), and everything for an outside model goes through the one door,
  `outbound.send_to_outside`.
- Report a security weakness on main or in a release [privately](SECURITY.md), never in an issue or a PR. A scanner's
  thread about code that your PR adds is answered there.
- Tests and screenshots use synthetic data and the demo seed (`app/tealeaves/demo.py`), never real chats.
- Issues and PRs describe structure and counts only, never message content.

## Data
- Migrations only add: tables, columns, indexes, or a constraint in place of a narrower one. Never delete anyone's data
  in one without the owner's OK. Ask the reviewing agent for a
  migration's number before you use it, because open PRs may hold the next ones.

## Pages and wording
- Pages are Jinja, htmx and plain CSS, with no JavaScript framework or build step. They work at 390px and on a desktop,
  in light and dark. Reuse the shared tables, filters and words; consistency is key.
- App wording stays professional and gender-neutral about other people.
- Descriptions are generic, in the app and in the docs: no single vendor, country or home setup.
- No feature asks a person to rate a model's output.
- The name check on what goes out (#9) stays as it is: every missed name counts, also a word that both models take for
  something else.
- UI copy stands on its own: explain behaviour where it happens, never "as on <page>"; links name the action,
  not a page.
- Long lists: a section shows 6 to 8 rows plus a link; full lists show 20 rows at first, or the 50 or 100
  that the account chose, with page numbers (page and filters in the URL). Cut them with `_paged()` or `_page_of()` in
  `api/pages/shared.py`, which every list shares, and show the footer in `_pager.html`.
- The design canvas (claude.ai artifact 58k8AhasZoL64RpKZ1SjNV) is a mockup baseline: use it to check layout,
  not as a spec.
- Research before any UI design or new metric, and cite the sources in the issue or PR.

## Pipeline changes
- A speed-up states its expected effect before it is built (identical output, or within a stated tolerance), and
  its PR attaches the regression check (`python -m tealeaves regression`) against a pinned baseline run.
- Analysis never edits messages, and every finding records its model, prompt version and run.
