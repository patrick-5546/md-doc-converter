"""The docs name the versions, limits, commands, options and files that the project has.

`--help` is the reference for the options: the docs name an option only where they explain it,
so these tests check that each option they name exists, not that they list them all.
"""

from __future__ import annotations

import contextlib
import io
import re
import subprocess
import tomllib

import pytest

from md_doc_converter import __main__ as _main
from md_doc_converter.__main__ import COMMANDS
from md_doc_converter.converters import excel, packages
from md_doc_converter.converters.docx import drawings as _drawings
from md_doc_converter.rendering.pipeline import PDF_TIMEOUT_DEFAULT
from md_doc_converter.toolchain.environment import NODE_MINIMUM, PANDOC_VERSION
from tests.support.project import PROJECT_ROOT

VERSION = r"\d+(?:\.\d+)*"
# An option, such as -o or --pdf-timeout, but not a word with a hyphen in it.
OPTION = re.compile(r"(?<![\w-])(--?[a-z][a-z0-9-]*)")
# An example command line: the word after md-doc-converter, and its arguments up to a comment.
COMMAND_LINE = re.compile(r"md-doc-converter ([^\s`]+)([^`\n#]*)")
# development.md shows the tools of development, such as make and pytest, with their options.
CONTRIBUTORS = {"docs/development.md", "AGENTS.md"}
# The options of other programs that the user docs show: uv's, to install through a mirror, and
# Homebrew's, to install LibreOffice.
OTHER_OPTIONS = {"--default-index", "--cask"}
# A fenced code block, which can show Markdown with headings of its own.
FENCED_CODE = re.compile(r"^ *(`{3,}|~{3,}).*?^ *\1", re.MULTILINE | re.DOTALL)
HEADING = re.compile(r"^#{1,6} +(.+?) *$", re.MULTILINE)


def user_docs() -> dict[str, str]:
    """The tracked Markdown files that describe md-doc-converter for its users, by path."""
    return {name: text for name, text in docs().items() if name not in CONTRIBUTORS}


@pytest.fixture(scope="module")
def options() -> dict[str, set[str]]:
    """Each command's options, and under "" md-doc-converter's own, as --help lists them."""
    found: dict[str, set[str]] = {}
    with pytest.MonkeyPatch.context() as patch:
        # Help needs no toolchain: leave PATH as it is. Help is plain text, without color.
        patch.setattr(_main, "prefer_installed_tools", lambda: None)
        patch.setenv("PYTHON_COLORS", "0")
        for command in ("", *COMMANDS):
            written = io.StringIO()
            with contextlib.redirect_stdout(written), pytest.raises(SystemExit):
                _main.main([command, "--help"] if command else ["--help"])
            help_text = written.getvalue()
            found[command] = {
                name.split()[0]
                for line in help_text[help_text.index("\noptions:\n") :].splitlines()
                if line.startswith("  -")
                for name in re.split(r"\s{2,}", line.strip())[0].split(", ")
            }
    return found


def docs() -> dict[str, str]:
    """The tracked Markdown files, by path."""
    names = subprocess.run(
        ["git", "ls-files", "*.md"], cwd=PROJECT_ROOT, capture_output=True, text=True, check=True
    ).stdout.splitlines()
    return {name: (PROJECT_ROOT / name).read_text(encoding="utf-8") for name in names}


def mentions(pattern: str) -> dict[str, set[str]]:
    """What *pattern*'s group matches in each doc that has a match, wherever its lines wrap, with
    each run of whitespace read as a space; at least one doc must match."""
    found = {
        name: set(re.findall(pattern, " ".join(text.split()))) for name, text in docs().items()
    }
    found = {name: matches for name, matches in found.items() if matches}
    assert found, f"no doc matches {pattern!r}: update the docs or this test"
    return found


def repository_files() -> str:
    """The address under which GitHub shows the files on the repository's main branch."""
    project = tomllib.loads((PROJECT_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    return project["project"]["urls"]["Repository"] + "/blob/main/"


def github_sections(markdown: str) -> dict[str, str]:
    """A page's text under each heading, up to the next one, by the anchor GitHub gives it."""
    code = [match.span() for match in FENCED_CODE.finditer(markdown)]
    headings = [
        match
        for match in HEADING.finditer(markdown)
        if not any(start <= match.start() < end for start, end in code)
    ]
    ends = [match.start() for match in headings[1:]] + [len(markdown)]
    return {
        re.sub(r"[^\w\- ]", "", match[1].lower()).replace(" ", "-"): markdown[match.end() : end]
        for match, end in zip(headings, ends, strict=True)
    }


def linked_text(target: str) -> str:
    """What a link of the README leads to: a section of the README, or a tracked page or section."""
    path, _, anchor = target.removeprefix(repository_files()).partition("#")
    page = docs().get(path or "README.md")
    assert page is not None, f"README.md: {target} leads to no tracked Markdown file"
    sections = github_sections(page)
    assert not anchor or anchor in sections, f"README.md: no heading {target}"
    return sections[anchor] if anchor else page


def test_the_pandoc_version_is_the_pinned_one() -> None:
    for pattern in (rf"[Pp]andoc[ -]({VERSION})", rf"jgm/pandoc/releases/tag/({VERSION})"):
        for name, versions in mentions(pattern).items():
            assert versions == {PANDOC_VERSION}, name


def test_the_nodejs_version_is_the_minimum_that_setup_checks() -> None:
    for name, versions in mentions(rf"Node\.js(?:\]\([^)]*\))? ({VERSION}) or newer").items():
        for version in versions:
            parts = tuple(int(part) for part in version.split("."))
            assert parts + (0,) * (len(NODE_MINIMUM) - len(parts)) == NODE_MINIMUM, name


def test_the_python_version_is_the_supported_one() -> None:
    project = tomllib.loads((PROJECT_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    supported = re.fullmatch(r">=3\.(\d+),<3\.(\d+)", project["project"]["requires-python"])
    assert supported is not None
    assert int(supported[2]) == int(supported[1]) + 1, "the docs name one supported Python"
    for name, versions in mentions(r"Python (3\.\d+)").items():
        assert versions == {f"3.{supported[1]}"}, name


@pytest.mark.parametrize(
    ("pattern", "value"),
    [
        pytest.param(
            r"([\d,]+) MiB", f"{packages.MAX_EXPANDED_SIZE // packages.MIB:,}", id="size-limit"
        ),
        pytest.param(r"up to (\d+) seconds by default", str(PDF_TIMEOUT_DEFAULT), id="pdf-guide"),
        pytest.param(r"in seconds \((\d+);", str(PDF_TIMEOUT_DEFAULT), id="pdf-setting"),
        pytest.param(r"over (\d+) MB", f"{_drawings._WIKI_SVG_SIZE / 1e6:g}", id="wiki-svg-size"),
        pytest.param(r"at most (\d+) characters", str(excel._GENERAL_WIDTH), id="general-width"),
    ],
)
def test_limits_are_the_codes(pattern: str, value: str) -> None:
    for name, values in mentions(pattern).items():
        assert values == {value}, name


def test_the_readme_points_every_command_to_its_guide() -> None:
    section = github_sections(docs()["README.md"])["commands"]
    pointed: set[str] = set()
    for item in re.split(r"^- ", section, flags=re.MULTILINE)[1:]:
        guides = [linked_text(target) for target in re.findall(r"\]\(([^)\s]+)\)", item)]
        for command in re.findall(r"`([a-z]+(?:-to-[a-z]+)?)`", item):
            assert command in COMMANDS, f"README.md: no command {command}"
            named = re.compile(rf"`{command}\b|md-doc-converter {command}\b")
            guided = any(named.search(guide) for guide in guides)
            assert guided, f"README.md: {command} has no link to a guide that names it"
            pointed.add(command)
    assert pointed == set(COMMANDS)


def test_the_readme_links_to_files_by_their_address_on_github() -> None:
    # rumdl does not follow links to GitHub, so check them as it checks relative ones: the file is
    # tracked and has the named heading.
    files = repository_files()
    # A link to a file or folder of the repository, on any branch.
    into_repository = re.compile(re.escape(files.removesuffix("blob/main/")) + "(?:blob|tree|raw)/")
    tracked = set(
        subprocess.run(
            ["git", "ls-files"], cwd=PROJECT_ROOT, capture_output=True, text=True, check=True
        ).stdout.splitlines()
    )
    linked = []
    for target in re.findall(r"\]\(([^)\s]+)", docs()["README.md"]):
        if target.startswith("#"):
            continue  # a heading of the README itself, which rumdl checks
        assert re.match(r"[a-z][a-z0-9+.-]*:", target), f"README.md: relative link {target}"
        if into_repository.match(target):
            assert target.startswith(files), f"README.md: {target} is not a file on main"
            path, _, anchor = target.removeprefix(files).partition("#")
            assert path in tracked, f"README.md: {target} names no tracked file"
            text = (PROJECT_ROOT / path).read_text(encoding="utf-8")
            assert not anchor or anchor in github_sections(text), f"README.md: no heading {target}"
            linked.append(path)
    assert linked, "README.md links to no file of the repository: update the docs or this test"


def test_each_example_gives_its_command_only_that_commands_options(
    options: dict[str, set[str]],
) -> None:
    for name, text in user_docs().items():
        for command, arguments in COMMAND_LINE.findall(text):
            if command.startswith("-"):
                command, arguments = "", f"{command}{arguments}"
            elif command not in COMMANDS:
                continue  # a placeholder, such as COMMAND, or prose
            for option in OPTION.findall(arguments):
                assert option in options[command], f"{name}: md-doc-converter {command} {option}"


def test_the_docs_name_only_options_that_exist(options: dict[str, set[str]]) -> None:
    known = set().union(*options.values(), OTHER_OPTIONS)
    for name, text in user_docs().items():
        # The table classes' widths are CSS custom properties, --col1 to --col6.
        named = {option for option in OPTION.findall(text) if not re.fullmatch(r"--col\d+", option)}
        assert named <= known, f"{name} names options that no command has: {sorted(named - known)}"
