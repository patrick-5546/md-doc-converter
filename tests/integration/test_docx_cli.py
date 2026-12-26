"""The docx-to-md command: its options, and conversions run as `python -m md_doc_converter`."""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

import pytest

from md_doc_converter import executables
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


def write_folder(folder: Path, *names: str) -> None:
    """Write a document with one image for each of *names*, a path in *folder* without .docx."""
    for name in names:
        write_docx(
            folder / f"{name}.docx",
            [paragraph(f"Text of {name}"), image()],
            relations=(("image", "image", "media/image.png", "Internal"),),
            media={"image.png": PNG},
        )


def files(folder: Path) -> list[str]:
    return sorted(path.relative_to(folder).as_posix() for path in folder.rglob("*.*g"))


def pages(folder: Path) -> list[str]:
    return sorted(path.relative_to(folder).as_posix() for path in folder.rglob("*.md"))


def test_the_documents_of_a_folder_are_converted_beside_themselves_or_in_the_output_folder(
    tmp_path: Path,
) -> None:
    write_folder(tmp_path / "docs", "a", "sub/a", "sub/b.v2", ".cache/old")
    (tmp_path / "docs" / "~$a.docx").write_bytes(b"\x05owner")

    result = docx_to_md("docs", "-o", "wiki", cwd=tmp_path)
    assert result.returncode == 0, result.stderr
    results = result.stdout.replace("\\", "/").splitlines()
    assert [line.partition(":")[0] for line in results] == [
        "converted docs/a.docx -> wiki/a.md",
        "converted docs/sub/a.docx -> wiki/sub/a.md",
        "converted docs/sub/b.v2.docx -> wiki/sub/b.v2.md",
    ]
    assert docx_to_md("docs", cwd=tmp_path).returncode == 0
    for folder in (tmp_path / "wiki", tmp_path / "docs"):
        assert pages(folder) == ["a.md", "sub/a.md", "sub/b.v2.md"]
        assert files(folder) == [
            ".images/a/image.png",
            "sub/.images/a/image.png",
            "sub/.images/b.v2/image.png",
        ]
    assert "Text of sub/a" in (tmp_path / "wiki" / "sub" / "a.md").read_text(encoding="utf-8")


def test_no_document_of_a_folder_is_converted_while_an_output_exists(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_folder(tmp_path / "docs", "a", "b", "c")
    output = tmp_path / "wiki"
    images = output / ".images" / "c"
    images.mkdir(parents=True)
    (output / "b.md").write_text("by hand", encoding="utf-8")
    arguments = [str(tmp_path / "docs"), "-o", str(output)]

    # -o names the folder, not the page, so it is no permission to replace the page.
    assert _cli.main(arguments) == 1
    printed = capsys.readouterr()
    assert printed.out == ""
    assert printed.err == (
        f"docx-to-md: error: output already exists: {output / 'b.md'}; "
        "use --replace-generated to replace it\n"
    )
    (images / "old.png").write_bytes(PNG)
    assert _cli.main(arguments) == 1
    assert capsys.readouterr().err.endswith(f":\n  {output / 'b.md'}\n  {images}\n")
    assert pages(output) == ["b.md"]

    assert _cli.main([*arguments, "--replace-generated"]) == 0
    assert pages(output) == ["a.md", "b.md", "c.md"]
    assert files(images) == ["image.png"]


def test_the_other_documents_of_a_folder_are_converted_after_one_fails(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_folder(tmp_path, "a", "c")
    damaged = tmp_path / "b.docx"
    damaged.write_bytes(b"PK not a zip")

    assert _cli.main([str(tmp_path), "--quiet"]) == 1

    assert pages(tmp_path) == ["a.md", "c.md"]
    printed = capsys.readouterr()
    # The error names the document even when nothing else does.
    assert printed.out == ""
    assert printed.err.startswith("docx-to-md: error: ")
    assert str(damaged) in printed.err
    assert len(printed.err.splitlines()) == 1


def test_a_folder_dry_run_writes_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_folder(tmp_path, "a", "sub/b")
    assert _cli.main([str(tmp_path), "--dry-run"]) == 0
    assert capsys.readouterr().out.count("validated ") == 2
    assert pages(tmp_path) == files(tmp_path) == []


def test_a_folder_without_word_documents_is_reported(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _cli.main([str(tmp_path)]) == 0
    assert capsys.readouterr().out == "No Word documents found.\n"


def test_the_intermediates_of_a_folder_are_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as stopped:
        _cli.main([str(tmp_path), "--keep-intermediates", str(tmp_path / "debug")])
    assert stopped.value.code == 2
    assert capsys.readouterr().err.endswith(
        "error: argument --keep-intermediates: takes one document, not a folder\n"
    )


def test_a_folder_needs_pandoc_once(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    write_folder(tmp_path, "a", "b")

    def which(_name: str) -> None:
        return None

    monkeypatch.setattr(executables, "which", which)
    assert _cli.main([str(tmp_path)]) == 1
    assert capsys.readouterr().err == (
        "docx-to-md: error: Word conversion needs Pandoc, which is not installed; "
        "run md-doc-converter setup\n"
    )


if sys.platform == "linux":
    # Linux tells the two spellings of a name apart, but both have the same images folder.

    def test_two_documents_with_one_images_folder_are_refused(
        tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        write_folder(tmp_path, "\u00e9", "e\u0301")
        assert _cli.main([str(tmp_path)]) == 1
        assert f" would both write {tmp_path / '.images' / '\u00e9'}; " in (capsys.readouterr().err)
        assert pages(tmp_path) == []


def test_a_pandoc_that_is_not_the_pinned_version_is_warned_about_once(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    # As after an upgrade, until setup installs the new version: the conversion still runs.
    monkeypatch.setattr(checks, "PANDOC_VERSION", "1.0")
    for name in ("a", "b"):
        write_docx(tmp_path / f"{name}.docx", [paragraph("Text")])
    assert _cli.main([str(tmp_path)]) == 0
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
