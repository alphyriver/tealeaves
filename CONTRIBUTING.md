# Contributing

Bug reports, ideas and pull requests are welcome.

- **Something is broken, or could be better:** open an [issue](https://github.com/kissahq/tealeaves/issues/new/choose).
- **A security problem:** report it [privately](SECURITY.md), never in an issue.
- **Never share real chats.** Issues, tests, screenshots and pull requests use invented data only, such as the [demo](README.md#try-it-with-demo-data). Describe a problem with counts and error messages, without names or message text.

## Making a change

1. **Start from an issue**, and say there that you're working on it. For anything larger than a small fix, wait for an answer before you build it.
2. **Branch from `main`**, with one issue in one pull request.
3. **Set up and test** as in [developing tealeaves](docs/developer/development.md). The tests empty every table, so never point them at a database with real chats. New code needs tests: CI fails below 90% coverage.
4. **Give the pull request a conventional title**, such as `fix: the import page says why a file was refused`. It becomes the commit message and the line in the release notes. [Releasing](docs/developer/releasing.md) lists the types.
5. **Fill in the template.** A change to a page needs pictures from before and after. The Screenshots workflow saves them to [tealeaves-pictures](https://github.com/kissahq/tealeaves-pictures), where they're kept. It can't for a pull request from a fork, but its run has them as a download for 30 days.

A maintainer reviews and merges. [`AGENTS.md`](AGENTS.md) has the rules on wording, privacy and planning. It is written for the AI agents that work here, but the rules are the same for everyone.

## AI-assisted changes

Much of tealeaves is written by AI agents, and a change made with one is welcome. Test it yourself, and be able to explain what it does and why. Never give an outside model real chats to work with.

## Licence

tealeaves is under the [GNU AGPL](LICENSE), version 3 or later. By contributing, you agree that your change is under the same licence. Everyone taking part follows the [code of conduct](CODE_OF_CONDUCT.md).
