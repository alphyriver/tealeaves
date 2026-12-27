# Working on tealeaves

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
- Run the full suite before every push. CI fails below 90% coverage (it is close to 100%), so new code needs tests.
- A change to the dependencies in `app/pyproject.toml` needs `bash tools/lock.sh` (in `app/`) and the rewritten
  `app/requirements/` in the same PR; CI checks they match.
- CI's Screenshots workflow takes every page on the demo seed at desktop width and 390px and commits them to the
  repository `kissahq/tealeaves-screenshots` in a folder per PR (`pr-N`). Use those for before and after pictures.

## How work runs
- One issue per change, one PR per issue, branched from main. No stacked PRs.
- PRs are squash-merged with the PR title as the commit message, so the title must be a conventional commit
  (`feat:`, `fix:`, `docs:` ...; `docs/developer/releasing.md` says which types reach the
  release notes).
- Keep the milestone's tracker ticked as PRs merge, and add decisions to its log.
- File any bug you find as an issue, and ask the owner whether it goes in the current release.
- A PR that changes a page gets before and after screenshots in its description.
- Agents build each change and send the PR to the reviewing agent. It checks code style, consistency with the
  existing code and best practice, and squash-merges once CI is green, all tests pass, coverage is OK and the
  screenshots are verified. The agent that built a PR never merges it.
- Release PRs (`chore(main): release X.Y.Z`, opened by release-please) are the owner's to merge. Deploying to the
  home server goes through the deploy repo, by the reviewing agent and only with the owner's OK; cloud agents can't
  reach the server. While a release PR is open, every merge to main goes into that release.

## Privacy
- Real names from the owner's chats must never reach Claude or any outside LLM. Only the local model may see
  them, and only when the owner has allowed it. `docs/reference/privacy.md` says what may leave the server and
  how.
- Claude reaches tealeaves only through the tealeaves MCP server, whose responses all pass through
  `Anonymiser.pseudonymise` and the outbound log. Never add a path around that. There is no Anthropic API key, and the
  app's Claude API route stays off.
- Tests and screenshots use synthetic data and the demo seed (`app/e2e/seed.py`), never real chats.
- Issues and PRs describe structure and counts only, never message content.

## Pages and wording
- App wording stays professional and gender-neutral about other people.
- UI copy stands on its own: explain behaviour where it happens, never "as on <page>"; links name the action,
  not a page.
- Long lists: a section shows 6 to 8 rows plus a link; full lists are tables with page numbers (50 a page, page
  and filters in the URL).
- The design canvas (claude.ai artifact 58k8AhasZoL64RpKZ1SjNV) is a mockup baseline: use it to check layout,
  not as a spec.
- Research before any UI design or new metric, and cite the sources in the issue or PR.

## Pipeline changes
- A speed-up states its expected effect before it is built (identical output, or within a stated tolerance), and
  its PR attaches the regression check (`python -m tealeaves regression`) against a pinned baseline run.
- Analysis never edits messages, and every finding records its model, prompt version and run.
