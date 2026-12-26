"""What a conversion writes and reports, with a failing step, a dry run or existing files."""

from __future__ import annotations

import os
import re
import tempfile
from pathlib import Path
from typing import Literal
from unittest import mock
from xml.etree import ElementTree as ET

import pytest

from md_doc_converter import executables
from md_doc_converter.converters.docx import diagnostics as _diagnostics
from md_doc_converter.converters.docx import models as _models
from md_doc_converter.converters.docx import normalization as _normalization
from md_doc_converter.converters.docx import ooxml as _ooxml
from md_doc_converter.converters.docx import pipeline as _pipeline
from md_doc_converter.converters.docx import reference as _reference
from md_doc_converter.converters.docx import tables as _tables
from md_doc_converter.converters.docx.prepare import document as _document
from tests.support import documents
from tests.support.converter import Converter
from tests.support.docx import (
    PNG,
    M,
    cell,
    code_run,
    field,
    footnotes,
    image,
    numbered,
    numbering_xml,
    paragraph,
    paragraph_of,
    row,
    table,
    text_box,
    with_note,
    write_docx,
)


def hide_pandoc(monkeypatch: pytest.MonkeyPatch) -> None:
    """Let md-doc-converter find every program but Pandoc, as where Pandoc is not installed."""
    original = executables.which

    def which(name: str, path: str | None = None) -> str | None:
        return None if name == "pandoc" else original(name, path)

    monkeypatch.setattr(executables, "which", which)


def test_default_keeps_step_and_status_labels_and_index_content(convert: Converter) -> None:
    result, stats = convert(
        [
            paragraph("Title.", "Heading1"),
            paragraph("Gap.", "Heading4"),
            paragraph("1)", bold=True),
            paragraph("Do the thing."),
            paragraph("Closed.", bold=True),
            paragraph("Contents", "Heading1"),
            paragraph("Original index entry"),
            paragraph("Flow.", "Heading3"),
            paragraph("Flow.", "Heading3"),
        ]
    )
    # Headings keep their punctuation, as bold labels do, and their levels.
    assert "\n# Title.\n" in f"\n{result}"
    assert "\n#### Gap.\n" in result
    assert "**1)**\n\nDo the thing." in result
    assert "**Closed.**" in result
    assert "# Contents" in result
    assert "Original index entry" in result
    assert result.count("\n### Flow.\n") == 2
    assert stats["qualified_headings"] == 0
    assert result.endswith("\n")
    assert not result.endswith("\n\n")


def test_warnings_number_paragraphs_as_the_document_has_them(convert: Converter) -> None:
    # The preparation moves the text box's paragraphs and joins the code's.
    boxed = text_box("Label one", legacy=True)
    next(boxed.iter(_ooxml.TEXT_BOX_CONTENT)).append(paragraph("Label two"))
    _result, _report, warnings = convert.reported(
        [
            boxed,
            paragraph_of(_ooxml.word_run("Table "), *field(" SEQ Table \\* ARABIC ")),
            paragraph("", "Heading1"),
            image("art", alt=None),
            numbered("Build", 0),
            numbered("Compile", 1),
            paragraph_of(code_run("make all")),
            paragraph_of(code_run("make test")),
            numbered("Test", 1),
        ],
        relations=(("art", "image", "media/art.png", "Internal"),),
        media={"art.png": PNG},
        extras={"word/numbering.xml": numbering_xml("decimal", 1, indent=720)},
    )
    places = [
        re.sub(r"(paragraph \d+).*", r"\1", line.removeprefix("docx-to-md: warning: "))
        for line in warnings.splitlines()
        if re.search(r"paragraph \d+", line)
    ]
    assert places == [
        "fields: paragraph 2",
        "images: VML text box at paragraph 1",
        "headings: paragraph 3",
        "lists: paragraph 7",
        "Unresolved alt text: word/media/art.png at source paragraph 4",
    ]


def test_dry_run_has_no_final_writes_and_retains_only_requested_bundle(
    source: Path, tmp_path: Path
) -> None:
    write_docx(source, [paragraph("Title.", "Heading1")])
    output = tmp_path / "new" / "document.md"
    intermediates = tmp_path / "intermediates"
    _pipeline.convert_docx(source, output, dry_run=True, keep_intermediates=intermediates)
    assert not output.parent.exists()
    assert (intermediates / "prepared.docx").is_file()
    assert (intermediates / "final.md").is_file()


def test_dry_run_without_diagnostics_leaves_directory_listing_unchanged(
    source: Path, tmp_path: Path
) -> None:
    write_docx(source, [paragraph("Title.", "Heading1")])
    before = set(tmp_path.iterdir())
    _pipeline.convert_docx(source, dry_run=True)
    assert set(tmp_path.iterdir()) == before


def test_tmpdir_inside_images_is_not_used_as_scratch(
    source: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_docx(source, [paragraph("Text")])
    images = tmp_path / ".images" / source.stem
    images.mkdir(parents=True)
    original = _pipeline._convert_in_work

    def inspect_work(
        paths: _models.ConversionPaths,
        work: Path,
        *,
        qualify_duplicates: bool,
        dry_run: bool,
        report: _diagnostics.TransformReport,
        math: Literal["github", "dollars"],
        target: Literal["github", "azure-devops"],
    ) -> dict[str, int]:
        assert not work.is_relative_to(images)
        return original(
            paths,
            work,
            qualify_duplicates=qualify_duplicates,
            dry_run=dry_run,
            report=report,
            math=math,
            target=target,
        )

    monkeypatch.setattr(tempfile, "tempdir", str(images))
    monkeypatch.setattr(_pipeline, "_convert_in_work", inspect_work)
    _pipeline.convert_docx(source, dry_run=True)
    assert not any(images.iterdir())
    assert not source.with_suffix(".md").exists()


def test_dry_run_with_replacement_permission_preserves_existing_batch(
    source: Path, tmp_path: Path
) -> None:
    write_docx(source, [paragraph("New", "Heading1")])
    output = source.with_suffix(".md")
    output.write_text("old markdown", encoding="utf-8")
    images = tmp_path / ".images" / "Synthetic Guide"
    images.mkdir(parents=True)
    (images / "old.png").write_bytes(PNG)
    _pipeline.convert_docx(source, dry_run=True, replace_generated=True)
    assert output.read_text(encoding="utf-8") == "old markdown"
    assert (images / "old.png").read_bytes() == PNG


def test_explicit_markdown_replacement_is_normal_without_directory_content(
    convert: Converter, tmp_path: Path
) -> None:
    output = tmp_path / "selected.md"
    output.write_text("old", encoding="utf-8")
    result, _stats = convert([paragraph("new")], output=output)
    assert result == "new\n"


def test_unsafe_destination_is_rejected_before_conversion_or_intermediates_creation(
    source: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_docx(source, [paragraph("Text")])
    output = tmp_path / "alias.md"
    os.link(source, output)
    intermediates = tmp_path / "intermediates"
    prepare = mock.Mock()
    monkeypatch.setattr(_document, "prepare_document", prepare)
    with pytest.raises(_models.ConversionError, match=r"aliases the source DOCX"):
        _pipeline.convert_docx(source, output, keep_intermediates=intermediates)
    prepare.assert_not_called()
    assert not intermediates.exists()


def test_word_conversion_needs_pandoc(source: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    write_docx(source, [paragraph("Title", "Heading1"), paragraph("Text")])
    hide_pandoc(monkeypatch)
    with pytest.raises(_models.ConversionError, match=r"needs Pandoc, which is not installed"):
        _pipeline.convert_docx(source)
    assert not source.with_suffix(".md").exists()


def test_a_failing_layer_is_reported_and_the_rest_is_published(
    convert: Converter, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(_markdown: str) -> tuple[str, int]:
        raise RuntimeError("synthetic layer failure")

    monkeypatch.setattr(_normalization, "trim_trailing_whitespace", fail)
    result, report, _warnings = convert.reported([paragraph("Text")])
    assert result == "Text\n"
    assert report.status("cleanup") == "not applied"
    assert report.records["cleanup"].failure == "RuntimeError: synthetic layer failure"
    assert report.status("checks") == "applied"


def _fail_at_table(number: int, monkeypatch: pytest.MonkeyPatch) -> None:
    """Make the tables transform fail at its *number*th table, with an error that it does not
    catch for that table alone."""
    rendered: list[ET.Element] = []
    render = _tables.render_source_table

    def fail(source: ET.Element, notes: re.Pattern[str] | None = None) -> _models.TableRendering:
        rendered.append(source)
        if len(rendered) == number:
            raise RuntimeError("synthetic table failure")
        return render(source, notes)

    monkeypatch.setattr(_tables, "render_source_table", fail)


@pytest.mark.parametrize("failure", ["one table", "HTML batch"])
def test_a_table_whose_html_cannot_be_read_is_counted_and_keeps_its_notes(
    failure: str, convert: Converter, pandoc: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    if failure == "one table":

        def fail(_source: ET.Element, _notes: re.Pattern[str] | None) -> _models.TableRendering:
            raise _models.ConversionError("unreadable table")

        monkeypatch.setattr(_tables, "render_source_table", fail)
    else:
        parse = _reference.parse_html

        def fail_batch(value: str) -> ET.Element:
            if 'id="docx-to-md-table-0"' in value:
                raise _models.ConversionError("unreadable table batch")
            return parse(value)

        monkeypatch.setattr(_reference, "parse_html", fail_batch)
    report = _diagnostics.TransformReport()
    result, stats = convert(
        [
            table(
                row(cell("Name"), cell("Value"), header=True),
                row(cell(with_note(paragraph("Simple"), 1)), cell("a")),
            ),
            table(
                row(cell(with_note(paragraph("Merged"), 2), colspan=2)), row(cell("b"), cell("c"))
            ),
            with_note(paragraph("Body"), 3),
        ],
        report=report,
        relations=(("notes", "footnotes", "footnotes.xml", "Internal"),),
        extras=footnotes("Simple note", "Merged note", "Body note"),
    )
    assert stats["tables"] == 2
    assert "Merged<sup>a</sup></td>" in result
    assert "</table>\n\n<sup>a</sup> Merged note\n\nBody[^2]" in result
    assert any("unreadable table" in finding for finding in report.findings)
    page = _reference.parse_html(documents.convert(pandoc, result, "html5"))
    assert [p.text for p in page.findall(".//li/p")] == ["Simple note", "Body note"]


@pytest.mark.parametrize(
    ("failing", "status"),
    [
        pytest.param(1, "not applied", id="first-table"),
        pytest.param(2, "partial", id="second-table"),
    ],
)
def test_a_failing_tables_transform_keeps_the_equations_in_tables(
    failing: int, status: str, convert: Converter, monkeypatch: pytest.MonkeyPatch
) -> None:
    def equation_table() -> ET.Element:
        formula = ET.Element(M + "oMath")
        ET.SubElement(ET.SubElement(formula, M + "r"), M + "t").text = "x+1"
        return table(row(cell("Name"), cell("Value")), row(cell("a"), cell(paragraph_of(formula))))

    _fail_at_table(failing, monkeypatch)
    result, report, _warnings = convert.reported(
        [equation_table(), paragraph("Between"), equation_table()]
    )
    assert result.count("$`x + 1`$") == 2, result
    assert "DOCXTOMDCELL" not in result
    assert report.status("tables") == status
    assert report.records["tables"].failure == "RuntimeError: synthetic table failure"
    assert report.status("checks") == "applied"


def test_a_table_written_before_the_tables_transform_fails_keeps_its_notes_and_equations(
    convert: Converter, monkeypatch: pytest.MonkeyPatch
) -> None:
    formula = ET.Element(M + "oMath")
    ET.SubElement(ET.SubElement(formula, M + "r"), M + "t").text = "x+1"
    _fail_at_table(2, monkeypatch)
    result, report, _warnings = convert.reported(
        [
            # The heading keeps the first table HTML.
            table(
                row(cell(with_note(paragraph("Scope", "Heading2"), 1)), cell("x")),
                row(cell(with_note(paragraph_of(formula), 2)), cell("y")),
            ),
            table(row(cell("Name"), cell("Value")), row(cell("a"), cell("b"))),
        ],
        relations=(("notes", "footnotes", "footnotes.xml", "Internal"),),
        extras=footnotes("Scope note", "Equation note"),
    )
    assert "<td>\n\n$`x + 1`$[^1]\n\n</td>" in result
    assert "</table>\n\n<sup>a</sup> Scope note\n" in result
    assert result.endswith("\n[^1]: Equation note\n")
    assert report.status("tables") == "partial"
