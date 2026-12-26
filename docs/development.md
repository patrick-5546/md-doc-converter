# Development

## Package layout

```text
src/md_doc_converter/
  __main__.py               # command-line entry point with lazy command dispatch
  console.py                # what commands print: warnings by kind, errors, status
  resources.py, pandoc.py   # packaged file paths, version, typed Pandoc parsing
  executables.py            # the programs that it runs, found on PATH and never elsewhere
  gitignore.py              # which entries of a folder input Git ignores
  media_types.py            # media types of the images and fonts that rendering embeds
  download.py               # downloads of images and stylesheet files, with limits
  markdown/                 # preprocessing, headings, code regions, literal cells,
                            # file paths as the URL paths of targets
  converters/
    excel.py, csv.py
    folders.py, outputs.py  # the files of a folder input, checks of the files to write
    packages.py             # checks on the ZIP packages that Word and Excel files are
    docx/                   # responsibility-based Word conversion stages
  rendering/                # HTML/PDF orchestration, page text CSS, PDF printer
  toolchain/                # setup, doctor, toolchain locations and environment
    package.json, package-lock.json   # pinned npm packages installed by setup
  assets/                   # stylesheets, HTML fragments, Pandoc/Mermaid config, Lua filters
tests/
  conftest.py               # the suites' policies (tests/support/suites.py), shared fixtures
  support/                  # synthetic document builders, fake native tools, suite policies
  unit/                     # mirrors runtime responsibilities
  integration/              # command-line, conversion and publication workflows
  rendering/                # real browser-backed HTML/PDF and LibreOffice workflows
```

`converters/docx/pipeline.py` runs Word conversion's stages: `package.py`
reads the Word package, `prepare.py` writes the copy that Pandoc reads,
`tree.py` reads it into Pandoc's document tree and writes GFM, `transforms.py`,
`bookmarks.py`, `tables.py` and `media.py` rewrite the tree and publish the
images, `normalization.py` repairs the Markdown, `navigation.py` settles heading
IDs and links, `validation.py` checks the result, and `publication.py` and
`diagnostics.py` write the outputs and the report. The other modules there are
the command line and what the stages share. `rendering/pipeline.py` renders: `markdown/preprocess.py`
prepares the Markdown, Pandoc writes the HTML with `assets/pandoc-defaults.yaml`
and its filters, and `rendering/print-pdf.mjs` prints a PDF. The docstrings
tell how each part works.

## Conventions

- **Layers:** `console.py`, `markdown/`, `pandoc.py` and `resources.py`, which
  every command shares, import no converter, rendering or toolchain module, and
  the toolchain imports no converter, rendering or Markdown module.
  `tests/unit/test_package.py` checks these layers, and that the imports form no
  cycle.
- **Messages:** commands print through `console.py`, which groups warnings by
  kind. Shared code reports a warning with
  `console.active().warning(message, kind=..., where=...)`. Word conversion
  reports with `report.warn` or `report.skipped`, giving the warning's kind and
  its section: `word` or `markdown`, the summary's two parts, or `detail`, which
  only `--verbose` shows. A missing program, such as LibreOffice, gets one
  `report.warn` with no kind, which the summary does not count.
- **Packaged files:** adding, renaming or removing a file in `assets/` also
  changes `ASSETS` in `tests/unit/test_package.py`.
- **Programs:** run each program, such as Pandoc, Node.js or Git, by the path
  that `executables.py` finds on `PATH`, never by its bare name, which Windows
  would look for in the current folder first. Lua filters get the paths they
  need from `render_environment`, such as `MD_DOC_CONVERTER_NODE`.
- **Word conversion:** the Markdown shows the document as Word shows it. Where
  a document has a mistake, such as a heading that skips a level, the
  conversion keeps it and reports it under "to check in Word", for its author
  to fix in Word, rather than correcting it; what Markdown cannot show is
  reported under "expected in Markdown". It adds nothing that the document
  lacks, such as alt text taken from a nearby heading, and prefers a report to
  a guess at what the author meant. Where it is unclear what Word shows, check
  in Word with a made-up document, for example by having Word export it to PDF.
- **Confidential documents:** the documents converted with md-doc-converter are
  often confidential, so nothing from a real document goes into the repository
  or its history: not its text, notation, names, numbers or counts, in code,
  tests, docs or commit messages. Tests build made-up documents with
  `tests/support`, and a commit message describes what a document did in
  general terms. Keep real documents and their conversions outside the
  checkout, or in a folder listed in `.git/info/exclude`, and stage changes by
  path.
- **Commits:** one change per commit, with its tests and docs, and `make lint`,
  `make test` and `make test-render` passing, plus `make links` when it adds or
  changes a link to another site. The subject says what changes, in the
  imperative and without a final period, such as "Leave HTML comments out of
  rendered HTML"; the body says what happened before, what happens now, and
  why.
- **Pull requests:** every change reaches `main` through a pull request, which
  is squash-merged, so its title becomes the commit's subject and is written as
  one. A release's notes list the pull requests by title; label each for what
  it changes for users, as [Releasing](#releasing) describes. A ruleset on
  `main` refuses direct pushes, force pushes and deleting the branch, and
  requires every CI check to pass and every conversation to be resolved before
  merging; a repository admin may merge a pull request whose checks have not
  passed.

## Documentation

- The README covers what md-doc-converter does, installing it, its commands,
  settings and messages. Each guide in `docs/` covers its commands for their
  users: what they produce, and the options and messages that need more than a
  line. `--help` is the reference for every option: a guide names an option only
  where it explains it, and lists none. This file covers the layout, the
  conventions and the workflows for changing the code, and `AGENTS.md` points
  coding agents to it.
- Change the README or a guide when what users see or do changes. How a module
  works belongs in its docstrings, why a setting has its value in a comment
  beside it, and why something changed in the commit message. A policy that
  several files carry out, such as the week-long release age, is explained in
  this file, and their comments point to it.
- Say each thing in one place, and link to it from the others. Name a version
  only where readers need it; `tests/unit/test_docs.py` checks the versions,
  limits, commands and options that the docs name against the code.
- Say only what readers need. A guide says what a command does and what to do
  about its messages. It leaves out how the code works, and the rare cases that
  a message explains when they happen. A docstring says what its code does, and
  a comment why, where the code does not show it. Neither repeats the code.
  Keep each sentence to one fact.
- The README is also the package's page on PyPI, where a link relative to the
  repository leads nowhere, so it links to another file by its address on
  GitHub, under `https://github.com/patrick-5546/md-doc-converter/blob/main/`;
  `tests/unit/test_docs.py` checks that the file and the heading it names
  exist. The guides link to each other and to the README relatively.

## Environment

Development needs Linux x86_64, macOS arm64 or Windows x86_64,
[uv](https://docs.astral.sh/uv/), GNU make 4 or newer and Git, plus Node.js
22.21 or newer for the render suite, and LibreOffice 7.4 or newer and Poppler
for its drawing tests. uv installs Python (version from `.python-version`) and
the locked dependencies in `uv.lock`. The `Makefile` runs each task through uv
and sets `MD_DOC_CONVERTER_HOME` to `.toolchain/` in the checkout unless it is
already set, so the toolchain that the tests use stays out of your home
directory. `.gitattributes` gives every file LF line endings, on Windows too.

```sh
make              # lists every task
make format       # format Python, and fix what rumdl can in Markdown
make lint         # Ruff, ty, Pyrefly, rumdl, typos, actionlint and zizmor
make test         # core suite; installs the pinned Pandoc first
make test-render  # render suite; installs the toolchain first
make links        # links to other sites, with lychee
```

`uv run`, which each task uses, creates or updates `.venv` from `uv.lock` first,
so every checker is a locked development dependency. Their settings are in
`pyproject.toml`; `.editorconfig` gives editors the indentation and line
endings. To try the command as users get it, install the checkout with
`uv tool install .`, which replaces an installed md-doc-converter, and run it
outside the checkout.

On macOS, the tasks stop at once under its own make, GNU make 3.81, which is
too old. Install a newer one with `brew install make`, which names it `gmake`;
to run it as `make`, put `$(brew --prefix make)/libexec/gnubin` first on
`PATH`.

On Windows, install make with `winget install ezwinports.make`. There make runs
each task's commands with cmd.exe, whichever shell starts it, so the tasks run
alike from PowerShell, cmd and Git Bash. `make -n TASK` prints a task's commands
without running them.

### Package mirrors

`uv.lock` records PyPI's URLs. Given a mirror as its index, with
`--default-index`, `UV_DEFAULT_INDEX` or a `uv.toml`, uv's project commands,
such as `uv run` and `uv lock`, lock again through the mirror and write its URLs
into `uv.lock`, which other machines and the CI cannot use. So never set a
mirror as the index machine-wide, and do not commit a lock that names one.
uv 0.13.10 and newer can use a mirror as a
[proxy index](https://docs.astral.sh/uv/concepts/indexes/#proxy-indexes)
instead, a preview feature that keeps PyPI's URLs, but only for a mirror whose
file addresses match PyPI's after a prefix.

Otherwise, on a network that allows only a mirror, `uv run`, and every task that
uses it, fails as it syncs `.venv`. Install the locked packages through the
mirror instead, with the lock's hashes, and again whenever `uv.lock` changes;
`uv run` then finds `.venv` in sync:

```sh
mirror=https://mirror.example/pypi/simple/
uv export --frozen --all-groups --no-emit-project |
  uv pip sync --index-url "$mirror" --exclude-newer false -
uv pip install --index-url "$mirror" --exclude-newer false --no-deps -e .
```

In PowerShell, set the variable with
`$mirror = "https://mirror.example/pypi/simple/"`; the other lines are the same.
`--exclude-newer false` turns off `pyproject.toml`'s week-long limit: the locked
versions meet it already, and a mirror may date a file by when it took it in.
For npm, set its registry, as the README's
[Package mirrors](../README.md#package-mirrors) shows.

## Test suites

The tests run with [pytest](https://docs.pytest.org/): the core suite in
`tests/unit` and `tests/integration`, which plain `uv run pytest` runs, and the
render suite in `tests/rendering`. `make test` runs the core suite in parallel
with pytest-xdist; `uv run pytest -k NAME` runs matching tests on their own.

`tests/conftest.py` applies the suites' policies, defined in
`tests/support/suites.py`. Tests use `.toolchain/` unless `MD_DOC_CONVERTER_HOME`
is set, with its `bin/` first on `PATH`, as the command does. They leave out the
other [settings](../README.md#settings), such as `MD_DOC_CONVERTER_LANG`, so
that yours cannot change their results. A run stops before collecting when the
selected suites miss a prerequisite, and a skipped test fails, so a missing tool
never quietly reduces coverage. Only the tests of [Pandoc's bugs](#pandocs-bugs)
are expected to fail. Where the systems differ, a test expects what each does; a
test of what only one has, such as Linux's `/dev/shm`, is defined there alone.
pytest runs in strict mode, and a warning fails the test that raises it.

The core suite needs Git and the pinned Pandoc, which `make test` installs
first, because some converter tests compare exact Pandoc output. On Windows, it
also needs permission to create symbolic links, which administrators have, as do
other users in Developer Mode. It needs nothing else: command-line and pipeline
tests use fake `pandoc`, `node` and `npm` executables, fake scripts for the
`mmdc` and `puppeteer` commands that the fake `node` runs, and a fake toolchain,
and drawings are converted with LibreOffice and Poppler mocked. The render
suite runs the real tools: the installed toolchain, Node.js, LibreOffice
(`libreoffice` or `soffice`) and Poppler's `pdftocairo`, `pdfinfo`,
`pdftotext`, `pdftohtml` and `pdffonts`.

Tests are plain pytest functions. A test asks for what it needs as fixtures:
pytest's own, such as `tmp_path`, `monkeypatch` and `capsys`; the shared ones in
`tests/conftest.py`, `pandoc` (the pinned Pandoc) and `fake_tools` (writes fake
executables, which `tests/support/fake_tool.py` implements, installs a fake
toolchain and reads the calls they recorded); and its module's own. Converter
fixtures are synthetic documents built by `tests/support`. Independent cases are
`pytest.mark.parametrize` cases with readable ids.

pytest-randomly runs the tests in a random order, printed as `--randomly-seed`
in the header, so no test depends on another; `--randomly-seed=N` repeats an
order, and `-p no:randomly` turns it off. Properties of the escaping that keeps
text literal, such as table cells, CSV rows, link titles, page header text and
the text of Word documents, are [Hypothesis](https://hypothesis.readthedocs.io/)
tests, which read the generated text back through Pandoc's GFM reader. They run
50 examples each, or 5 where each converts a Word document;
`HYPOTHESIS_PROFILE=thorough` runs 20 times as many. The Word conversions that
`tests/integration/test_docx_workflow.py` runs in-process also check their
Markdown with rumdl, against the rules in `tests/support/converted.rumdl.toml`.

`make coverage` measures the core suite's line and branch coverage, including
the command-line processes that tests start, and lists the lines it misses. No
minimum is enforced; use it to find untested code.

## Updating dependencies

Dependabot (`.github/dependabot.yml`) proposes weekly updates for the Python
packages, the bundled npm manifests and the workflow's actions, in one pull
request per ecosystem; major Python and npm updates come separately.

Every update takes only releases at least a week old. Most compromised releases
are found and pulled within days, and a mirror that holds new releases for a
week then has every locked release. Dependabot waits a week, `exclude-newer` in
`pyproject.toml` sets the limit for uv, and `min-release-age` in the `.npmrc`
beside the npm manifests sets it for npm 11.10 or newer. A minimum version in
`pyproject.toml` or `package.json` must be a week old too, or locking fails. To
update by hand:

- **Python:** edit `pyproject.toml`, then run `uv lock`.
- **npm packages:** edit `src/md_doc_converter/toolchain/package.json`, then run
  `make lock-npm`; the next `setup` reinstalls the packages. When a package
  needs a newer Node.js, raise `NODE_MINIMUM` in `toolchain/environment.py`,
  which `setup` and `doctor` check, and the version in CI's `render-linux` job.
  The manifest lists Mermaid, so that
  Dependabot updates it: Dependabot updates only the manifest's own npm
  packages, and mermaid-cli accepts any newer Mermaid of its major. Dependabot
  leaves the major updates of Mermaid and its tidy-tree layout to a mermaid-cli
  update that needs them, which must raise both too. Dependabot leaves
  Puppeteer's major updates alone as well: `npm ci` refuses a Puppeteer outside
  the majors that mermaid-cli accepts as its peer. A mermaid-cli update that
  accepts a new major must raise Puppeteer too. Tests check that every package
  resolves from `registry.npmjs.org`, that the lock holds one Mermaid, the one
  that mermaid-cli renders with, that it holds the newest Puppeteer major that
  mermaid-cli accepts, and that the manifest keeps:
  - the override that gives every package the math filter's KaTeX, so that
    Mermaid draws math as KaTeX's stylesheet expects;
  - a direct dependency on each package that rendering needs but that is
    optional elsewhere, such as Mermaid's tidy-tree layout, since `setup`
    installs no optional packages.
- **Pandoc:** update `PANDOC_VERSION` in `toolchain/environment.py` and the
  checksums in `PANDOC_ARCHIVES` in `toolchain/install.py`, one for each
  platform's release archive, which
  `gh api repos/jgm/pandoc/releases/tags/VERSION --jq '.assets[] | [.name, .digest] | @tsv'`
  lists; then update tests that compare exact Pandoc output, and remove the
  workarounds for the [bugs](#pandocs-bugs) that the update fixes.

Dependabot's security updates, which the repository's settings turn on, propose
a fix for each alert without waiting, but the lockfiles' limits still apply. To
take a release less than a week old, lift the limit for that package alone:

- **Python:** add it to `pyproject.toml`'s `[tool.uv.exclude-newer-package]`
  table with the value `false` and run `uv lock`; once the release is a week
  old, remove the entry and run `uv lock` again.
- **npm packages:** run `npm_config_min_release_age=0 make lock-npm`.

Dismiss an alert, saying why, when its vulnerable code never runs, such as when
a dependency bundles its own copy of the package.

## Pandoc's bugs

Where Pandoc reads or writes a document wrongly, the code works around the bug
until a Pandoc release fixes it, and a test follows the bug:

1. Report the bug to [Pandoc](https://github.com/jgm/pandoc/issues), unless it
   is reported already, with a made-up example that shows it.
2. Work around it in the step that reads or writes what it affects. The
   workaround's docstring, or its comment in a stylesheet or filter, says what
   Pandoc does wrong and links to the report, without naming Pandoc's version.
3. Add a test to `tests/unit/test_pandoc_bugs.py` that runs Pandoc on the
   example and checks what Pandoc should do, such as that the Markdown reads
   back unchanged. Mark it with the module's `bug` and the report's number, and
   name the workaround in its docstring.

`bug` marks the test as an expected failure, so the core suite lists each bug
that Pandoc has not fixed, and the module is the list of them; no issue tracks
them. A test in the module checks that the bugs that the code links to are
those that it tests. Once a Pandoc update fixes a bug, its test passes, which
fails the suite: mark it `bug(N, fixed=True)` in the update's commit, which runs
it as an ordinary test. Then remove the test, and the workaround or the part of
it that only the bug needed, in a commit of its own, with a conversion or
rendering test that shows Pandoc handling the case. If Pandoc declines the
report, remove only the test and the link, and keep the workaround.

## Continuous integration

`.github/workflows/ci.yml` runs on pushes to `main` and on pull requests, and
for each release on the tagged commit (see [Releasing](#releasing)); a
newer push to a pull request cancels its run in progress. The macOS jobs don't
run on pull requests: a macOS runner can take long to start, and they rarely
fail where Linux and Windows pass. To run them for a branch, such as one that
changes how programs are found on macOS, start the workflow from the Actions tab
or with `gh workflow run ci.yml --ref BRANCH`. Actions are pinned by commit SHA,
checkouts keep no credentials, and each job has a time limit. The jobs:

- `lint-and-core`: on Linux, macOS and Windows, lint, then the core suite, with
  the pinned Pandoc cached, GNU make from Homebrew on macOS and make from
  Chocolatey on Windows;
- `render-linux`: on Linux, installs the oldest Node.js that `setup` accepts,
  LibreOffice and Poppler, runs `setup` (cached) and the render suite;
- `render-macos`: the same on macOS, with a newer Node.js, and GNU make,
  LibreOffice and Poppler from Homebrew;
- `render-windows`: the same on Windows, with a newer Node.js, and make,
  LibreOffice and Poppler from Chocolatey;
- `build`: on Linux, builds the wheel and sdist, checks their contents and
  keeps them as the run's `dist` artifact, which a release publishes; the wheel
  is the same on every system;
- `install`: on Linux, macOS and Windows, installs that wheel with
  `uv tool install`, without a checkout, and runs the installed command.

The lint and test jobs run the same make tasks on every system, in each runner's
default shell: bash on Linux and macOS, and PowerShell on Windows. The `install`
job runs its checks with bash on all of them.

The ruleset on `main` requires each Linux and Windows job's check by its name,
such as "Lint and core tests (Linux)", so renaming, adding or removing a job
also changes the ruleset's required checks, in the repository's settings.

`.github/workflows/links.yml` runs `make links` weekly and on demand, since
links to other sites can break without any change here. It also runs on pull
requests that change it or `pyproject.toml`, which has lychee's settings. It is
not a required check, so a site's outage cannot block a merge or a release.
GitHub turns the schedule off after 60 days without activity in the repository;
turn it back on from the Actions tab.

## Releasing

A release publishes the package to
[PyPI](https://pypi.org/project/md-doc-converter/) and makes a GitHub release
with the same files. Pushing a tag `vX.Y.Z` starts
`.github/workflows/release.yml`, which:

1. checks that the tag names the version in `pyproject.toml`, on a commit of
   `main`;
2. runs the CI workflow on the tagged commit;
3. uploads the `build` job's files to PyPI from the `pypi` environment, by
   trusted publishing, with attestations that tie each file to the run;
4. makes the GitHub release, with notes that say how to install it and list the
   pull requests merged since the last release.

The notes list each pull request under a heading for its label, as
`.github/release.yml` sets: `breaking-change`, `enhancement`, `bug`, `renderer`,
or none, for other changes. They leave out a pull request labeled
`ignore-for-release`, for a change that users never see. Dependabot labels its
own, as `.github/dependabot.yml` sets; take `ignore-for-release` off one that
changes what users see.

To release:

1. Raise the version with `uv version --bump major`, `minor` or `patch`, and
   merge the change into `main`: `major` after a pull request labeled
   `breaking-change`, such as one that changes or removes a command, an option
   or what a command writes; otherwise `minor` after one labeled `enhancement`;
   otherwise `patch`.

2. Tag the merged commit and push the tag; the release runs once the CI jobs
   pass:

   ```sh
   git switch main
   git pull
   git tag -a v1.2.3 -m "md-doc-converter 1.2.3"
   git push origin v1.2.3
   ```

3. Edit the release's notes, if they need it.

The bundled `package.json`'s `version` is unused: changing it would only make
`setup` reinstall the npm packages and the browser.

A version is published once: PyPI never takes a file name again, and the
repository's releases are immutable, so a release's tag and files cannot
change, though its notes can. To withdraw a broken release, yank it on PyPI
and release a new version. If a release's run fails, re-run its failed jobs; a
job that succeeded, such as the upload to PyPI, does not run again.
`gh release verify v1.2.3` checks a release against GitHub's attestation.

Releasing depends on settings made once: PyPI's trusted publisher, for the
workflow `release.yml` and the environment `pypi`; that environment, which only
`v*` tags may deploy to; and immutable releases. Once anyone else can push to
the repository, add required reviewers to the environment, since whoever can
push can change the release workflow.
