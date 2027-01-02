<!--
The title becomes the commit message on main (squash merge) and the release notes line, so make it conventional:
feat: / fix: / perf: / research: / docs: / deps: show in the notes; ci: / chore: / build: / test: / refactor: don't.
Describe structure and counts only, never message content from real chats.
-->

Before: what a reader saw or what happened before this change.

After: what they see or what happens now.

<!-- One sentence on what the change does, if it isn't obvious from the above. -->

## How
<!-- A short paragraph: the parts that changed (migrations, settings, jobs, pages). -->

## Tests
<!-- Full suite with DATABASE_URL set (docs/developer/development.md): N passed, coverage X%. Name the new tests. -->

## Screenshots
<!--
Only for a PR that changes a page. From the demo seed (invented people), taken by the Screenshots workflow on this
PR's latest commit (folder pr-N in kissahq/tealeaves-pictures). Before is the same page from main's folder.
Link to both by commit, as the run's summary does: those links go on working when the folder changes or goes.
Delete this section if no page changed.
-->

| Page | Before | After (desktop) | After (390px) |
|---|---|---|---|
|  |  |  |  |

## Checklist
- [ ] One issue, one PR, branched from main
- [ ] Full suite passes locally with `DATABASE_URL` set; coverage stays above 90%
- [ ] Page changes: before and after screenshots above; a maintainer checks them before merging
- [ ] No real names or message content in the code, tests, screenshots or this description
- [ ] Wording on pages stays professional and gender-neutral about other people
- [ ] Docs updated where behaviour or setup changed
- [ ] A setting or MCP tool added, retired or removed, or a migration that deletes data: `docs/reference/stability.md` says so
- [ ] Any new migration: a line in `app/tests/stability/migrations.txt`

Closes #
<!-- For a change in a milestone, add: Part of #N, its tracker issue -->
