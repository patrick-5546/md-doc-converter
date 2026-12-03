# Development tasks for md-doc-converter; `make help` lists them.
# Each task runs through uv, which first creates or updates .venv from uv.lock.

# The tasks need GNU make 4 or newer: the shell settings below use its .SHELLFLAGS and MAKE_HOST.
# An older one, such as macOS's own 3.81, would run them without failing on an error inside a
# pipeline.
ifneq ($(filter 0 1 2 3,$(firstword $(subst ., ,$(MAKE_VERSION)))),)
$(error The tasks need GNU make 4 or newer, not $(MAKE_VERSION); see docs/development.md)
endif

# Recipes run with bash, which fails a recipe on its first failing command, including inside a
# pipeline. GNU make built for Windows, unlike MSYS2's or Cygwin's, would run them with whichever
# sh.exe is on PATH, or else cmd.exe, so there they always run with cmd.exe: each recipe line is
# commands joined by &&, which both shells run alike. Flag undefined variables; no implicit rules,
# which a task runner never needs.
ifneq ($(filter Windows32 %-mingw32,$(MAKE_HOST)),)
SHELL := cmd.exe
else
SHELL := bash
.SHELLFLAGS := -eu -o pipefail -c
endif
MAKEFLAGS += --warn-undefined-variables --no-builtin-rules
.SUFFIXES:

# Keep the toolchain that `setup` installs inside the checkout, unless already set.
export MD_DOC_CONVERTER_HOME ?= $(CURDIR)/.toolchain

UV_RUN := uv run

.DEFAULT_GOAL := help
.PHONY: help setup setup-pandoc doctor format lint links test test-render test-all coverage lock-npm

# Python, which uv runs on every system, lists the tasks without updating .venv first.
help: ## List the tasks
	@$(UV_RUN) --quiet --no-project python -c "import re, sys; [print(f'  {name:<13} {text}') for path in sys.argv[1:] for name, text in re.findall(r'^([a-z-]+):.*## (.*)', open(path, encoding='utf-8').read(), re.M)]" $(MAKEFILE_LIST)

setup: ## Install the toolchain into .toolchain/; rendering needs Node.js
	$(UV_RUN) md-doc-converter setup

setup-pandoc: ## Install only the pinned Pandoc into .toolchain/
	$(UV_RUN) md-doc-converter setup --no-render

doctor: ## Check the prerequisites
	$(UV_RUN) md-doc-converter doctor

format: ## Format Python with Ruff, and fix what rumdl can in Markdown
	$(UV_RUN) ruff format src tests
	$(UV_RUN) rumdl fmt .

# actionlint also runs shellcheck on the workflow's scripts. zizmor audits the workflow's
# security, including the online audits when GH_TOKEN is set.
lint: ## Python (Ruff, ty, Pyrefly), Markdown, spelling and the GitHub workflow
	$(UV_RUN) ruff format --check src tests
	$(UV_RUN) ruff check src tests
	$(UV_RUN) ty check src tests
	$(UV_RUN) pyrefly check
	$(UV_RUN) rumdl check .
	$(UV_RUN) typos
	$(UV_RUN) actionlint
	$(UV_RUN) zizmor --quiet $(if $(filter undefined,$(origin GH_TOKEN)),--offline) .github

# lychee is large, so it has its own dependency group. This task installs that group alone, so a
# download that only the other tools need can't fail it.
links: ## The README's and the guides' links to other sites, with lychee
	$(UV_RUN) --only-group links lychee --config .github/lychee.toml README.md docs

test: setup-pandoc ## Core suite: unit and integration tests, in parallel
	$(UV_RUN) pytest -n auto

test-render: setup ## Real rendering suite; also needs LibreOffice and Poppler
	$(UV_RUN) pytest tests/rendering

test-all: test test-render ## Both suites

coverage: setup-pandoc ## Core suite's line and branch coverage, with the lines it misses
	$(UV_RUN) pytest -n auto --cov --cov-report=term-missing:skip-covered

lock-npm: ## Refresh package-lock.json after editing the bundled package.json
	cd src/md_doc_converter/toolchain && npm install --package-lock-only --ignore-scripts \
		--no-audit --no-fund --registry=https://registry.npmjs.org/
