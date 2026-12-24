"""The docx-to-md command: its options, and conversions run as `python -m md_doc_converter`."""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

import pytest

from md_doc_converter.converters.docx import cli as _cli
from md_doc_converter.toolchain import checks
from tests.support.docx import (
    PNG,
    hyperlink,
    image,
    paragraph,
    write_docx,
)

COMMAND = [sys.executable, "-m", "md_doc_converter", "docx-to-md"]
# A time in the report: milliseconds under a second, else seconds to a tenth.
TIME = r"\d+ ms|\d+\.\d s"


def docx_to_md(*arguments: str, cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
    """Run `md-doc-converter docx-to-md` with the arguments, from *cwd*."""
    return subprocess.run(
        [*COMMAND, *arguments], cwd=cwd, check=False, capture_output=True, text=True
    )


def untimed(report: str) -> str:
    """*report* without its time lines, whose times vary from run to run."""
    return "".join(
        line for line in report.splitlines(keepends=True) if not line.startswith("docx-to-md: time")
    )


def test_options_default_to_one_unqualified_page_beside_the_input() -> None:
    args = _cli.parse_args(["input.docx"])
    assert args.output is None
    assert not args.qualify_duplicate_headings
    assert args.target == "github"
    assert args.math is None
    assert _cli.parse_args(["input.docx", "--math", "dollars"]).math == "dollars"


def test_unknown_options_are_refused(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as stopped:
        _cli.parse_args(["input.docx", "--image-dir", "images"])
    assert stopped.value.code == 2
    assert "error: unrecognized arguments: --image-dir images" in capsys.readouterr().err


def test_actual_cli_preserves_caller_relative_paths(tmp_path: Path) -> None:
    write_docx(
        tmp_path / "in" / "Renamed.v2.docx",
        [paragraph("CLI text"), image()],
        relations=(("image", "image", "media/image.png", "Internal"),),
        media={"image.png": PNG},
    )
    result = docx_to_md(
        "in/Renamed.v2.docx",
        "-o",
        "out/Explicit Name.md",
        "--keep-intermediates",
        "debug",
        cwd=tmp_path,
    )
    assert result.returncode == 0, result.stderr
    markdown = (tmp_path / "out" / "Explicit Name.md").read_bytes()
    assert b"CLI text" in markdown
    assert (tmp_path / "out" / ".images" / "Explicit Name" / "image.png").is_file()
    assert (tmp_path / "debug" / "prepared.docx").is_file()
    # The Markdown has LF line endings on every system.
    assert b"\r" not in markdown
    assert not (tmp_path / "in" / "Renamed.v2.md").exists()


def test_cli_error_has_no_traceback() -> None:
    result = docx_to_md("/nonexistent-input.docx")
    assert result.returncode == 1
    assert "docx-to-md: error:" in result.stderr
    assert "Traceback" not in result.stderr


def test_cli_converts_and_summarizes_what_was_not_applied(tmp_path: Path) -> None:
    write_docx(tmp_path / "in.docx", [hyperlink("Missing", anchor="_Missing")])
    result = docx_to_md("in.docx", cwd=tmp_path)
    assert result.returncode == 0, result.stderr
    assert (tmp_path / "in.md").read_text(encoding="utf-8") == "Missing\n"
    assert result.stderr == (
        "docx-to-md: converting in.docx\n"
        "docx-to-md: warning: links: link to missing Word bookmark '_Missing'; "
        "kept as plain text\n"
        "docx-to-md: to check in Word:\n"
        "  1  link to a missing Word bookmark; kept as plain text\n"
    )
    assert result.stdout.startswith("converted in.docx -> in.md: 0 tables, ")
    # --verbose adds each transform's status; --quiet shows only errors.
    verbose = docx_to_md("in.docx", "--replace-generated", "--verbose", cwd=tmp_path)
    assert "docx-to-md: transforms\n" in verbose.stderr
    assert "  links: not applied (1)" in verbose.stderr
    assert "  checks: passed" in verbose.stderr
    assert untimed(verbose.stderr).endswith(
        "  1  link to a missing Word bookmark; kept as plain text\n"
    )
    quiet = docx_to_md("in.docx", "--replace-generated", "--quiet", cwd=tmp_path)
    assert (quiet.returncode, quiet.stdout, quiet.stderr) == (0, "", "")


def test_a_pandoc_that_is_not_the_pinned_version_is_warned_about_once(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    # As after an upgrade, until setup installs the new version: the conversion still runs.
    monkeypatch.setattr(checks, "PANDOC_VERSION", "1.0")
    write_docx(tmp_path / "in.docx", [paragraph("Text")])
    assert _cli.main([str(tmp_path / "in.docx")]) == 0
    warnings = re.findall(r"^docx-to-md: warning: (.*)$", capsys.readouterr().err, re.MULTILINE)
    assert len(warnings) == 1
    assert re.fullmatch(
        r"Pandoc \S+ \(.+\) is not 1\.0, the version that md-doc-converter is tested with, so "
        r"the Markdown may differ; md-doc-converter setup installs it",
        warnings[0],
    )


def test_with_verbose_the_report_ends_with_the_time_of_each_phase_and_program(
    tmp_path: Path,
) -> None:
    write_docx(tmp_path / "in.docx", [paragraph("Text")])
    result = docx_to_md("in.docx", "--verbose", cwd=tmp_path)
    assert result.returncode == 0, result.stderr
    *_report, phases, programs = result.stderr.splitlines()
    assert re.fullmatch(
        rf"docx-to-md: time: (?:{TIME}): reading the Word document (?:{TIME}), "
        rf".+, writing the files (?:{TIME})",
        phases,
    ), phases
    # A program is named alike on every system: pandoc, not pandoc.exe.
    assert re.fullmatch(rf"docx-to-md: time in programs: pandoc (?:{TIME}) in \d+ runs", programs)
