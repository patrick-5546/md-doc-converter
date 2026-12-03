# Instructions for coding agents

md-doc-converter converts Word, Excel and CSV files to GitHub Flavored Markdown
and renders Markdown to HTML and PDF. The [README](README.md) describes it, and
the guides in [`docs/`](docs/) cover its commands.

[The development guide](docs/development.md) is the reference for changing it:
the package's layout, the conventions, the documentation, the test suites, the
dependencies, CI and releases. Read it before changing anything.

## Checks

Set up a checkout as [Environment](docs/development.md#environment) describes.
Before each commit, run `make lint`, `make test` and `make test-render`, plus
`make links` when it adds or changes a link to another site, as the
[Conventions](docs/development.md#conventions) require. Don't run the tests
from a Git hook, or from `git rebase --exec` in a worktree: Git sets `GIT_DIR`
there, which reaches the tests' own `git` commands, and they then change this
repository's settings.

## Working with the owner

- Ask before deciding what users will see, such as a command's output or
  options, where the request leaves it open.
- Push fixes for review comments as new commits. Don't amend or force-push a
  branch under review unless the owner agrees.
- Reply to each review comment, and leave resolving it to the reviewer.
- The owner merges pull requests.
