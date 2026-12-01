"""pytest hooks for the test suites' policies (see tests/support/suites.py), and shared fixtures."""

from __future__ import annotations

import os
from collections.abc import Generator, Iterator
from pathlib import Path

import pytest
from hypothesis import settings

from tests.support import suites, web_server
from tests.support.fake_tools import FakeTools

# Properties that run Pandoc take tens of milliseconds an example, so they have no deadline
# and fewer examples than Hypothesis's default; HYPOTHESIS_PROFILE=thorough runs many more.
settings.register_profile("md-doc-converter", deadline=None, max_examples=50)
settings.register_profile("thorough", deadline=None, max_examples=1000)
settings.load_profile(os.environ.get("HYPOTHESIS_PROFILE", "md-doc-converter"))


def pytest_configure(config: pytest.Config) -> None:
    del config
    suites.use_project_toolchain()


def pytest_sessionstart(session: pytest.Session) -> None:
    config = session.config
    # Check once, in the main process, and only when tests are going to run.
    if hasattr(config, "workerinput") or config.option.collectonly:
        return
    render = suites.selects_rendering(config.args, config.invocation_params.dir)
    missing = suites.missing_prerequisites(render=render)
    if missing:
        pytest.exit("prerequisites missing: " + ", ".join(missing))


@pytest.hookimpl(wrapper=True)
def pytest_runtest_makereport() -> Generator[None, pytest.TestReport, pytest.TestReport]:
    report = yield
    if report.skipped and not hasattr(report, "wasxfail"):
        reason = report.longrepr[2] if isinstance(report.longrepr, tuple) else report.longrepr
        report.outcome = "failed"
        report.longrepr = f"tests must not skip: {reason}"
    return report


@pytest.fixture(scope="session")
def pandoc() -> str:
    """The pinned Pandoc, which every suite requires before it runs."""
    return suites.pinned_pandoc()


@pytest.fixture
def fake_tools(tmp_path: Path) -> FakeTools:
    """Fake pandoc, node and npm, written with `write`; `toolchain` installs a fake toolchain,
    and `calls` reads what they recorded."""
    return FakeTools(tmp_path / "fake-bin", tmp_path / "tools.jsonl")


@pytest.fixture
def no_proxy(monkeypatch: pytest.MonkeyPatch) -> None:
    """Send requests straight to their hosts, whatever proxy the environment sets."""
    monkeypatch.setenv("no_proxy", "*")


@pytest.fixture
def web(no_proxy: None) -> Iterator[web_server.WebServer]:
    """A local web server; tests set the files that it serves."""
    del no_proxy
    with web_server.serve() as server:
        yield server
