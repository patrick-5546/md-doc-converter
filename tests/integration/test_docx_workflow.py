"""docx-to-md end to end: synthetic Word documents, converted with Pandoc."""

from __future__ import annotations

import copy
import inspect
import ntpath
import os
import re
import subprocess
import sys
import sysconfig
import tempfile
import threading
import time
import unicodedata
import zipfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Literal
from unittest import mock
from xml.etree import ElementTree as ET

import pytest

from md_doc_converter import executables
from md_doc_converter.converters import packages
from md_doc_converter.converters.docx import diagnostics as _diagnostics
from md_doc_converter.converters.docx import drawings as _drawings
from md_doc_converter.converters.docx import models as _models
from md_doc_converter.converters.docx import normalization as _normalization
from md_doc_converter.converters.docx import ooxml as _ooxml
from md_doc_converter.converters.docx import pipeline as _pipeline
from md_doc_converter.converters.docx import publication as _publication
from md_doc_converter.converters.docx import reference as _reference
from md_doc_converter.converters.docx import tables as _tables
from md_doc_converter.converters.docx import tree as _tree
from md_doc_converter.converters.docx import validation as _validation
from md_doc_converter.converters.docx.prepare import document as _document
from md_doc_converter.converters.docx.prepare import headings as _headings
from md_doc_converter.converters.docx.prepare import lists as _lists
from md_doc_converter.markdown.file_paths import url_path
from tests.support import documents
from tests.support.docx import (
    PNG,
    SVG,
    R,
    W,
    bookmark,
    boundary_hyperlink_field,
    cell,
    code_run,
    field,
    font_run,
    formatted,
    grouped_image,
    hyperlink,
    image,
    legacy_image,
    numbered,
    numbering_xml,
    page_reference,
    paragraph,
    paragraph_of,
    row,
    synthetic_emf,
    table,
    text_box,
    toc_entry,
    word_style,
    write_docx,
)
from tests.support.fake_tools import write_executable
from tests.support.packages import damage

COMMAND = [sys.executable, "-m", "md_doc_converter", "docx-to-md"]
# Word document relationships: (identifier, type, target, target mode).
Relations = tuple[tuple[str, str, str, str], ...]
M = "{http://schemas.openxmlformats.org/officeDocument/2006/math}"


# The markdownlint rules, as rumdl checks them, that converted Markdown must follow.
CONVERTED_MARKDOWN_RULES = Path(__file__).parents[1] / "support" / "converted.rumdl.toml"


def linted[**Options](
    convert: Callable[Options, dict[str, int]],
) -> Callable[Options, dict[str, int]]:
    """*convert*, then a check of the Markdown it published against markdownlint's rules."""
    signature = inspect.signature(convert)
    rumdl = Path(sysconfig.get_path("scripts")) / "rumdl"

    def checked(*args: Options.args, **kwargs: Options.kwargs) -> dict[str, int]:
        stats = convert(*args, **kwargs)
        call = signature.bind(*args, **kwargs)
        call.apply_defaults()
        options = call.arguments
        if not options["dry_run"]:
            published = _publication.requested_output(options["input_path"], options["output_path"])
            result = subprocess.run(
                [
                    rumdl,
                    "check",
                    "--config",
                    CONVERTED_MARKDOWN_RULES,
                    "--no-cache",
                    "--output-format",
                    "concise",
                    published,
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            assert result.returncode == 0, result.stdout + result.stderr
        return stats

    return checked


@pytest.fixture(autouse=True)
def lint_converted_markdown(monkeypatch: pytest.MonkeyPatch) -> None:
    """Check the Markdown that each in-process conversion in these tests publishes, including
    combinations that no expected output covers."""
    monkeypatch.setattr(_pipeline, "convert_docx", linted(_pipeline.convert_docx))


@dataclass(frozen=True)
class Converter:
    """Writes a Word document of synthetic body elements to the source path and converts it.

    `result, stats = convert(body)` returns the Markdown and the conversion's statistics;
    `result, report, warnings = convert.reported(body)` also keeps a transform report.
    """

    source: Path
    capsys: pytest.CaptureFixture[str]

    def __call__(
        self,
        body: list[ET.Element],
        *,
        output: Path | None = None,
        qualify: bool = False,
        relations: Relations = (),
        media: dict[str, bytes] | None = None,
        report: _diagnostics.TransformReport | None = None,
        extras: dict[str, bytes] | None = None,
        styles: tuple[ET.Element, ...] = (),
    ) -> tuple[str, dict[str, int]]:
        """Convert a document of *body*; return the Markdown for *output* and the statistics."""
        write_docx(
            self.source, body, relations=relations, media=media, extras=extras, styles=styles
        )
        stats = _pipeline.convert_docx(
            self.source,
            output,
            qualify_duplicate_headings=qualify,
            report=report,
        )
        return _publication.requested_output(self.source, output).read_text(encoding="utf-8"), stats

    def reported(
        self,
        body: list[ET.Element],
        *,
        output: Path | None = None,
        relations: Relations = (),
        media: dict[str, bytes] | None = None,
        extras: dict[str, bytes] | None = None,
        styles: tuple[ET.Element, ...] = (),
    ) -> tuple[str, _diagnostics.TransformReport, str]:
        """Convert with a transform report; return the output, the report, and its warnings."""
        report = _diagnostics.TransformReport()
        self.capsys.readouterr()  # Earlier output is not this conversion's warnings.
        result, _stats = self(
            body,
            output=output,
            relations=relations,
            media=media,
            report=report,
            extras=extras,
            styles=styles,
        )
        return result, report, self.capsys.readouterr().err


@pytest.fixture
def source(tmp_path: Path) -> Path:
    """Where a test writes its Word document; the Markdown goes next to it by default."""
    return tmp_path / "Synthetic Guide.docx"


@pytest.fixture
def convert(source: Path, capsys: pytest.CaptureFixture[str]) -> Converter:
    """Converts synthetic Word documents written to `source`; see `Converter`."""
    return Converter(source, capsys)


def list_shape(root: ET.Element) -> list[tuple[str, str, int, int]]:
    """Each list in *root*: its tag, numbering type, start number, and number of items."""
    return [
        (str(node.tag), node.get("type", "1"), int(node.get("start", "1")), len(node.findall("li")))
        for node in root.iter()
        if node.tag in {"ol", "ul"}
    ]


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


def test_ordered_list_start_and_nesting_survive_conversion(source: Path, pandoc: str) -> None:
    write_docx(
        source,
        [
            paragraph("Numbers.", "Heading1"),
            numbered("Seven"),
            numbered("Nested seven", 1),
            numbered("Nested eight", 1),
            numbered("Eight"),
        ],
        extras={"word/numbering.xml": numbering_xml()},
    )
    _pipeline.convert_docx(source)
    content = source.with_suffix(".md").read_text(encoding="utf-8")
    shape = list_shape(_reference.pandoc_html(content, pandoc))
    assert shape == [("ol", "1", 7, 2), ("ol", "1", 7, 2)]


def test_unordered_word_lists_are_dash_markdown(source: Path, pandoc: str) -> None:
    write_docx(
        source,
        [numbered("First"), numbered("Nested", 1), numbered("Last")],
        extras={"word/numbering.xml": numbering_xml("bullet", 1)},
    )
    _pipeline.convert_docx(source)
    content = source.with_suffix(".md").read_text(encoding="utf-8")
    assert "- " in content
    assert "* " not in content
    assert "+ " not in content
    assert list_shape(_reference.pandoc_html(content, pandoc)) == [
        ("ul", "1", 1, 2),
        ("ul", "1", 1, 1),
    ]


def test_nondecimal_ordered_list_becomes_a_numbered_markdown_list(
    source: Path, pandoc: str
) -> None:
    # Markdown numbers lists only with decimals; Word's letters become numbers, not HTML.
    write_docx(
        source,
        [numbered("First"), numbered("Second")],
        extras={"word/numbering.xml": numbering_xml("lowerLetter", 3)},
    )
    _pipeline.convert_docx(source)
    content = source.with_suffix(".md").read_text(encoding="utf-8")
    assert "<" not in content
    assert re.search(r"^3\.\s+First\n+4\.\s+Second\n", content)
    assert list_shape(_reference.pandoc_html(content, pandoc)) == [("ol", "1", 3, 2)]


@pytest.mark.parametrize(
    "number", [pytest.param("2", id="linked"), pytest.param("3", id="chained")]
)
def test_list_defined_by_a_word_list_style_is_a_list(
    number: str, convert: Converter, pandoc: str
) -> None:
    # List 3's style takes its definition from list 2's style, which takes it from list 1's:
    # Pandoc follows one such link, and the converter follows the chain.
    chained = (
        b'<w:abstractNum w:abstractNumId="3"><w:numStyleLink w:val="Nested" /></w:abstractNum>'
    )
    numbering = (
        numbering_xml("bullet", 1, style_link="Bullets")
        .replace(b'<w:num w:numId="1">', chained + b'<w:num w:numId="1">', 1)
        .replace(
            b"</w:numbering>",
            b'<w:num w:numId="3"><w:abstractNumId w:val="3" /></w:num></w:numbering>',
        )
    )
    result, report, warnings = convert.reported(
        [
            paragraph("Intro"),
            numbered("Alpha", number=number),
            numbered("Beta", number=number),
            paragraph("Outro"),
        ],
        styles=(
            word_style("Bullets", "numbering", number="1"),
            word_style("Nested", "numbering", number="2"),
        ),
        extras={"word/numbering.xml": numbering},
    )
    assert report.status("lists") == "applied"
    assert re.search(r"Intro\n\n- Alpha\n+- Beta\n\nOutro", result)
    assert list_shape(_reference.pandoc_html(result, pandoc)) == [("ul", "1", 1, 2)]
    assert "lists:" not in warnings


def test_paragraphs_numbered_through_their_style_are_list_items(
    convert: Converter, pandoc: str
) -> None:
    # The numbering comes from the style that the paragraphs' style is based on.
    result, report, warnings = convert.reported(
        [
            paragraph("Intro"),
            paragraph("Alpha", "Point"),
            paragraph("Beta", "Point"),
            paragraph("Outro"),
        ],
        styles=(
            word_style("ListBullet", number="1"),
            word_style("Point", based_on="ListBullet"),
        ),
        extras={"word/numbering.xml": numbering_xml("bullet", 1)},
    )
    assert report.status("lists") == "applied"
    assert re.search(r"Intro\n\n- Alpha\n+- Beta\n\nOutro", result)
    assert list_shape(_reference.pandoc_html(result, pandoc)) == [("ul", "1", 1, 2)]
    assert "lists:" not in warnings


@pytest.mark.parametrize(
    "extras",
    [
        pytest.param({"word/numbering.xml": numbering_xml("bullet", 1)}, id="undefined-list"),
        pytest.param(None, id="no-numbering-part"),
    ],
)
def test_paragraphs_without_a_defined_word_list_are_not_list_items(
    extras: dict[str, bytes] | None, convert: Converter
) -> None:
    body = [paragraph("Intro"), numbered("Alpha", number="9"), numbered("Beta", number="9")]
    result, report, warnings = convert.reported(body, extras=extras)
    assert report.status("lists") == "not needed"
    assert "Intro\n\nAlpha\n\nBeta" in result
    assert "lists:" not in warnings


def test_lists_after_fields_pandoc_cannot_close_keep_word_numbering(convert: Converter) -> None:
    # Pandoc leaves such a field open and moves later list items' text out of the list.
    def marks(*kinds: str) -> list[ET.Element]:
        runs: list[ET.Element] = []
        for kind in kinds:
            run = ET.Element(W + "r")
            if kind in {"begin", "separate", "end"}:
                ET.SubElement(run, W + "fldChar", {W + "fldCharType": kind})
            else:
                ET.SubElement(run, W + "instrText").text = kind
            runs.append(run)
        return runs

    contents = hyperlink("Scope ", anchor="_Toc1")
    entry = contents.find(W + "hyperlink")
    assert entry is not None
    entry.extend(page_reference("_Toc1", "3"))
    for position, run in enumerate(marks("begin", ' TOC \\o "1-3" \\h ', "separate")):
        contents.insert(position, run)
    closing = paragraph()
    closing.extend(marks("end"))
    # Word shows nothing of a field without an instruction, not even its cached result.
    revision = paragraph("Revision ")
    revision.extend([*marks("begin", "separate"), _ooxml.word_run("2"), *marks("end")])
    caption = paragraph("Figure ")
    caption.extend(
        [*marks("begin", " SEQ Figure ", "separate"), _ooxml.word_run("1"), *marks("end")]
    )
    result, report, _warnings = convert.reported(
        [
            contents,
            closing,
            bookmark("_Toc1", "Scope", "Heading1"),
            revision,
            caption,
            paragraph("Intro"),
            numbered("Alpha"),
            numbered("Beta"),
            paragraph("Outro"),
        ],
        extras={"word/numbering.xml": numbering_xml()},
    )
    assert report.status("lists") == "applied"
    assert re.search(r"Intro\n\n7\.\s+Alpha\n+8\.\s+Beta\n\nOutro", result)
    for text in ("[Scope](#scope)", "Revision", "Figure 1"):
        assert f"\n{text}\n" in f"\n{result}"
    assert (
        "  fields: applied (1 field result(s) that Word does not show removed, 1 field(s) "
        "unwrapped, 1 table-of-contents page number(s) dropped)"
    ) in report.summary()


def test_lists_that_start_at_a_nested_level_keep_word_numbering(convert: Converter) -> None:
    # A list that starts at a nested level is a list of its own, as Word numbers it.
    result, report, warnings = convert.reported(
        [paragraph("Intro"), numbered("Alpha", 1), numbered("Beta", 1), paragraph("Outro")],
        extras={"word/numbering.xml": numbering_xml()},
    )
    assert report.status("lists") == "applied"
    assert re.search(r"Intro\n\n7\.\s+Alpha\n+8\.\s+Beta\n\nOutro", result)
    assert "lists:" not in warnings


def test_consecutive_lists_at_a_nested_level_stay_separate_lists(
    convert: Converter, pandoc: str
) -> None:
    result, report, warnings = convert.reported(
        [
            paragraph("Intro"),
            numbered("A one", 2, number="2"),
            numbered("A two", 2, number="2"),
            numbered("B one", 2),
            numbered("B two", 2),
            paragraph("Outro"),
        ],
        extras={"word/numbering.xml": numbering_xml(second="bullet")},
    )
    assert report.status("lists") == "applied"
    assert re.search(r"Intro\n\n- A one\n+- A two\n\n7\.\s+B one\n+8\.\s+B two\n\nOutro", result)
    parsed = _reference.pandoc_html(result, pandoc)
    assert [node.tag for node in parsed] == ["p", "ul", "ol", "p"]
    assert "lists:" not in warnings


def test_numbered_outline_level_heading_stays_a_list_item(convert: Converter) -> None:
    # Pandoc reads it as a list item; only a "heading N" style is a heading.
    outlined = numbered("Gamma")
    properties = outlined.find(W + "pPr")
    assert properties is not None
    ET.SubElement(properties, W + "outlineLvl", {W + "val": "1"})
    result, report, warnings = convert.reported(
        [paragraph("Intro"), numbered("Alpha"), numbered("Beta"), outlined, paragraph("Outro")],
        extras={"word/numbering.xml": numbering_xml()},
    )
    assert report.status("lists") == "applied"
    assert re.search(r"Intro\n\n7\.\s+Alpha\n+8\.\s+Beta\n+9\.\s+Gamma\n\nOutro", result)
    assert (
        "    not applied (1): Word numbers this outline-level heading as a list item; "
        "kept as a list item" in report.summary()
    )
    assert "lists:" not in warnings


def numbered_heading_styles() -> tuple[ET.Element, ET.Element]:
    """Styles that give their paragraphs outline levels 1 and 2 and list 1's numbering; the
    second, based on the first, takes the numbering over at its own list level."""
    first = word_style("OutlineNumbered1", number="1")
    second = word_style("OutlineNumbered2", based_on="OutlineNumbered1")
    for style, level in ((first, "0"), (second, "1")):
        properties = style.find(W + "pPr")
        if properties is None:
            properties = ET.SubElement(style, W + "pPr")
            ET.SubElement(ET.SubElement(properties, W + "numPr"), W + "ilvl", {W + "val": level})
        ET.SubElement(properties, W + "outlineLvl", {W + "val": level})
    return first, second


def test_a_numbered_heading_style_makes_headings(convert: Converter) -> None:
    result, report, warnings = convert.reported(
        [
            paragraph("Purpose", "OutlineNumbered1"),
            paragraph("Text one"),
            paragraph("Signals", "OutlineNumbered2"),
            paragraph("Text two"),
        ],
        styles=numbered_heading_styles(),
        extras={"word/numbering.xml": numbering_xml()},
    )
    assert result.startswith("# Purpose\n\nText one\n\n## Signals\n\nText two\n")
    assert not any("outline-level heading" in line for line in report.summary())
    # Word numbers both headings, which is reported once.
    assert warnings == f"docx-to-md: warning: headings: {_headings.HEADING_NUMBERS}\n"
    assert report.issues()[0] == "docx-to-md: expected in Markdown:"


@pytest.mark.parametrize(
    ("kind", "text", "shown"),
    [
        pytest.param("lowerRoman", "Part %1", True, id="number"),
        pytest.param("decimal", "", False, id="empty-level-text"),
        pytest.param("none", "%1", False, id="number-format-none"),
        pytest.param("bullet", "\u2022", False, id="bullet"),
    ],
)
def test_heading_numbers_are_reported_only_when_word_shows_them(
    kind: str, text: str, shown: bool, convert: Converter
) -> None:
    numbering = ET.fromstring(numbering_xml())
    for name, value in (("numFmt", kind), ("lvlText", text)):
        node = numbering.find(f"./{W}abstractNum/{W}lvl/{W}{name}")
        assert node is not None
        node.set(W + "val", value)
    result, report, _warnings = convert.reported(
        [paragraph("Purpose", "OutlineNumbered1")],
        styles=numbered_heading_styles(),
        extras={"word/numbering.xml": _ooxml.word_xml_bytes(numbering)},
    )
    assert result == "# Purpose\n"
    assert report.kinds[_headings.HEADING_NUMBERS] == shown


def test_a_paragraph_numbered_in_a_numbered_heading_style_stays_a_list_item(
    convert: Converter,
) -> None:
    directly = paragraph("Signals", "OutlineNumbered1")
    properties = directly.find(W + "pPr")
    assert properties is not None
    numbering = ET.SubElement(properties, W + "numPr")
    ET.SubElement(numbering, W + "ilvl", {W + "val": "0"})
    ET.SubElement(numbering, W + "numId", {W + "val": "1"})
    result, report, _warnings = convert.reported(
        [directly, paragraph("Text")],
        styles=numbered_heading_styles(),
        extras={"word/numbering.xml": numbering_xml()},
    )
    assert re.search(r"^\d+\.\s+Signals$", result, re.MULTILINE)
    assert (
        "    not applied (1): Word numbers this outline-level heading as a list item; "
        "kept as a list item" in report.summary()
    )


def test_headings_keep_their_trailing_punctuation(convert: Converter) -> None:
    outlined = numbered("Gamma.")
    properties = outlined.find(W + "pPr")
    assert properties is not None
    ET.SubElement(properties, W + "outlineLvl", {W + "val": "1"})
    result, report, _warnings = convert.reported(
        [
            paragraph("Overview:", "Heading1"),
            paragraph("Why?", "Heading2"),
            bookmark("_Steps", "Steps.", "Heading2"),
            numbered("Alpha."),
            outlined,
            hyperlink("Back to the steps", anchor="_Steps"),
        ],
        extras={"word/numbering.xml": numbering_xml()},
    )
    assert "# Overview:\n" in result
    assert "## Why?\n" in result
    assert "## Steps.\n" in result
    assert re.search(r"7\.\s+Alpha\.\n+8\.\s+Gamma\.", result)
    # A heading's ID has no punctuation.
    assert "[Back to the steps](#steps)" in result
    assert "  headings: partial (3 applied, 1 not applied)" in report.summary()
    assert report.status("checks") == "applied"


def test_skipped_heading_levels_are_kept_and_reported(convert: Converter) -> None:
    result, report, _warnings = convert.reported(
        [
            paragraph("Start", "Heading2"),
            paragraph("One", "Heading1"),
            paragraph("Three", "Heading3"),
            paragraph("Four", "Heading4"),
            paragraph("Three again", "Heading3"),
            paragraph("Two", "Heading2"),
            paragraph("Five", "Heading5"),
            table(row(cell(paragraph("In a cell", "Heading4"))), columns=1),
        ]
    )
    levels = re.findall(r"^(#+) (.+)$", result, re.MULTILINE)
    assert levels == [
        ("##", "Start"),
        ("#", "One"),
        ("###", "Three"),
        ("####", "Four"),
        ("###", "Three again"),
        ("##", "Two"),
        ("#####", "Five"),
    ]
    assert "<h4>In a cell</h4>" in result
    # The first heading, and headings in tables, skip nothing.
    assert [finding for finding in report.findings if finding.startswith("headings:")] == [
        "headings: Word heading 'Three', at level 3, follows a level 1 heading; kept at its level",
        "headings: Word heading 'Five', at level 5, follows a level 2 heading; kept at its level",
    ]
    assert report.kinds[_headings.SKIPPED_LEVEL] == 2
    assert report.sections[_headings.SKIPPED_LEVEL] == "word"
    assert report.status("checks") == "applied"


def test_a_line_separator_in_word_text_starts_no_heading(convert: Converter) -> None:
    # Word shows U+2028 in the middle of a line.
    text = "First\u2028# second"
    result, report, warnings = convert.reported([paragraph(text)])
    assert result == f"{text}\n"
    assert report.status("checks") == "applied"
    assert "warning" not in warnings


def test_bare_web_and_e_mail_addresses_become_autolinks(convert: Converter) -> None:
    result, report, _warnings = convert.reported(
        [
            paragraph("Owner: Jane <jane@example.com>; see https://example.com/spec."),
            hyperlink("https://linked.example", relation="site"),
            table(
                row(cell("Page"), header=True),
                row(cell("https://cell.example/p")),
                # As Outlook writes a name and address, which the final check accepts.
                row(cell("Reviewer <reviewer@cell.example>")),
                columns=1,
            ),
        ],
        relations=(("site", "hyperlink", "https://linked.example", "External"),),
    )
    # The outer brackets are those typed in Word, which shows them.
    assert "Owner: Jane <<jane@example.com>>; see <https://example.com/spec>." in result
    assert "<https://linked.example>" in result
    assert "| <https://cell.example/p> |" in result
    assert "| Reviewer <<reviewer@cell.example>> |" in result
    assert "  links: applied (1, 4 bare web or e-mail address(es) linked)" in report.summary()
    assert report.status("checks") == "applied"


def test_emphasis_on_an_address_that_touches_a_letter_is_written_as_html(
    convert: Converter,
) -> None:
    address = formatted(_ooxml.word_run("me@example.com"), "b")
    result, _stats = convert(
        [
            paragraph_of(_ooxml.word_run("ask"), address, _ooxml.word_run("now")),
            paragraph_of(_ooxml.word_run("ask "), copy.deepcopy(address), _ooxml.word_run(" now")),
        ]
    )
    assert result == "ask<strong><me@example.com></strong>now\n\nask **<me@example.com>** now\n"


def test_numbering_off_paragraphs_stay_with_the_list_item_before_them(convert: Converter) -> None:
    result, report, warnings = convert.reported(
        [
            paragraph("Intro"),
            numbered("Alpha"),
            numbered("More alpha", number="0"),
            numbered("Beta"),
            numbered("More beta", number="0"),
            paragraph("Outro"),
            numbered("Loose", number="0"),
        ],
        extras={"word/numbering.xml": numbering_xml()},
    )
    assert report.status("lists") == "applied"
    assert re.search(
        r"7\.\s+Alpha\n+ {3}More alpha\n+8\.\s+Beta\n+ {3}More beta\n\nOutro\n\nLoose", result
    )
    assert "lists:" not in warnings


def test_paragraphs_of_lists_that_show_no_number_are_paragraphs(convert: Converter) -> None:
    # Word uses a list whose levels show no number or bullet to indent paragraphs.
    numbering = ET.fromstring(numbering_xml())
    abstract = ET.Element(W + "abstractNum", {W + "abstractNumId": "2"})
    for index in range(3):
        level = ET.SubElement(abstract, W + "lvl", {W + "ilvl": str(index)})
        ET.SubElement(level, W + "numFmt", {W + "val": "decimal"})
        ET.SubElement(level, W + "lvlText", {W + "val": ""})
    numbering.insert(1, abstract)
    instance = ET.SubElement(numbering, W + "num", {W + "numId": "2"})
    ET.SubElement(instance, W + "abstractNumId", {W + "val": "2"})
    result, report, warnings = convert.reported(
        [
            paragraph("Intro"),
            numbered("Alpha"),
            numbered("Indented under alpha", number="2"),
            paragraph("Middle"),
            numbered("Indented alone", number="2"),
            paragraph("Noted", "Note"),
            table(row(cell(numbered("In a cell", number="2"))), columns=1),
        ],
        extras={"word/numbering.xml": _ooxml.word_xml_bytes(numbering)},
        styles=(word_style("Note", number="2"),),
    )
    assert re.search(
        r"Intro\n\n7\.\s+Alpha\n+ {3}Indented under alpha\n\nMiddle\n\n"
        r"Indented alone\n\nNoted\n",
        result,
    )
    assert "| In a cell |" in result
    assert "4 Word list paragraph(s) without a number or bullet kept as paragraphs" in "\n".join(
        report.summary()
    )
    assert "lists:" not in warnings


def test_empty_paragraphs_inside_a_word_list_do_not_split_it(
    convert: Converter, pandoc: str
) -> None:
    # Word numbers a list on past an empty paragraph; Pandoc would end the list there.
    result, report, warnings = convert.reported(
        [
            paragraph("Intro"),
            numbered("Alpha"),
            numbered("Alpha one", 1),
            paragraph(""),
            paragraph(" "),
            numbered("Alpha one a", 2),
            numbered("Beta"),
            # Another list, and a paragraph after the list, are not joined to it.
            paragraph(""),
            numbered("Bullet", number="2"),
            paragraph(""),
            paragraph("Outro"),
        ],
        extras={"word/numbering.xml": numbering_xml(second="bullet")},
    )
    assert list_shape(_reference.pandoc_html(result, pandoc)) == [
        ("ol", "1", 7, 2),
        ("ol", "1", 7, 1),
        ("ol", "1", 7, 1),
        ("ul", "1", 1, 1),
    ]
    assert re.search(r"7\.\s+Alpha one a\n+8\.\s+Beta\n", result)
    assert "2 empty paragraph(s) inside a Word list omitted" in "\n".join(report.summary())
    assert "lists:" not in warnings


def _register_table(indent: int | None = None) -> ET.Element:
    return table(
        row(cell("Field"), cell("Value")), row(cell("ctrl_mode"), cell("2")), indent=indent
    )


def test_tables_and_paragraphs_indented_into_a_word_list_stay_in_its_items(
    convert: Converter,
) -> None:
    # Word shows each inside the item that it is indented into, and numbers the list on past
    # it. Pandoc ends the list at the table, and begins a new one for each item after it.
    result, report, warnings = convert.reported(
        [
            paragraph("Intro"),
            numbered("Power up", 0),
            numbered("Clock tree", 1),
            numbered("Set the mode", 2),
            numbered("Wait for the lock", 3),
            ET.Element(W + "commentRangeStart", {W + "id": "5"}),
            # Right of the level's text, as a table whose border lines up with it.
            _register_table(indent=4 * 720 + 108),
            # Just left of it, as an indent typed in centimeters.
            paragraph("Hold the reset meanwhile.", indent=4 * 720 - 11),
            ET.Element(W + "commentRangeEnd", {W + "id": "5"}),
            numbered("Check the lock", 4),
            numbered("Reset steps", 1),
            numbered("Assert the reset", 2),
            numbered("Release the reset", 2),
            numbered("Run", 0),
            paragraph("Outro"),
        ],
        extras={"word/numbering.xml": numbering_xml("decimal", 1, levels=5, indent=720)},
    )
    assert result == (
        "Intro\n\n"
        "1. Power up\n"
        "   1. Clock tree\n"
        "      1. Set the mode\n"
        "         1. Wait for the lock\n\n"
        "            | Field | Value |\n"
        "            | --- | --- |\n"
        "            | ctrl_mode | 2 |\n\n"
        "            Hold the reset meanwhile.\n\n"
        "            1. Check the lock\n"
        "   2. Reset steps\n"
        "      1. Assert the reset\n"
        "      2. Release the reset\n"
        "2. Run\n\n"
        "Outro\n"
    )
    assert "lists:" not in warnings
    assert "2 table(s) and paragraph(s) indented into a Word list item kept in it" in "\n".join(
        report.summary()
    )


def _unlabeled_second_list() -> bytes:
    """numbering_xml's list 1, numbered from 1, and list 2, whose levels show no number and
    only indent their paragraphs; the levels of both are indented by half an inch."""
    numbering = ET.fromstring(numbering_xml("decimal", 1, second="decimal", indent=720))
    for abstract in numbering.findall(W + "abstractNum"):
        if abstract.get(W + "abstractNumId") == "2":
            for text in abstract.iter(W + "lvlText"):
                text.set(W + "val", "")
    return _ooxml.word_xml_bytes(numbering)


@pytest.mark.parametrize(
    ("blocks", "markdown"),
    [
        pytest.param(
            [table(row(cell("Mode", colspan=2)), row(cell("ctrl_mode"), cell("2")), indent=1440)],
            '<table>\n<tbody>\n<tr>\n<td colspan="2">Mode</td>\n</tr>\n<tr>\n'
            "<td>ctrl_mode</td>\n<td>2</td>\n</tr>\n</tbody>\n</table>",
            id="html-table",
        ),
        pytest.param(
            [
                paragraph_of(code_run("make all"), indent=1440),
                paragraph_of(code_run("make test"), indent=1440),
            ],
            "```text\nmake all\nmake test\n```",
            id="code",
        ),
        pytest.param(
            [table(row(cell(paragraph_of(code_run("make all")))), columns=1, indent=1440)],
            "```text\nmake all\n```",
            id="one-cell-code-table",
        ),
        pytest.param(
            # The paragraph of a list that shows no number is where its level indents it.
            [paragraph("Wait a moment.", indent=1440), numbered("Then check it.", 1, number="2")],
            "Wait a moment.\n\nThen check it.",
            id="paragraph-of-a-list-without-numbers",
        ),
    ],
)
def test_blocks_indented_into_a_word_list_item_are_written_in_it(
    blocks: list[ET.Element], markdown: str, convert: Converter
) -> None:
    result, _report, warnings = convert.reported(
        [numbered("Build", 0), numbered("Compile", 1), *blocks, numbered("Test", 1)],
        extras={"word/numbering.xml": _unlabeled_second_list()},
    )
    content = "\n".join(f"      {line}" if line else "" for line in markdown.split("\n"))
    assert result == f"1. Build\n   1. Compile\n\n{content}\n\n   2. Test\n"
    assert "lists:" not in warnings


@pytest.mark.parametrize(
    ("block", "kind", "markdown"),
    [
        pytest.param(
            _register_table(),
            "table",
            "| Field | Value |\n| --- | --- |\n| ctrl_mode | 2 |",
            id="table",
        ),
        pytest.param(
            paragraph("Hold the reset meanwhile."),
            "paragraph",
            "Hold the reset meanwhile.",
            id="paragraph",
        ),
    ],
)
def test_a_word_list_going_on_after_a_block_not_indented_into_it_is_reported(
    block: ET.Element, kind: str, markdown: str, convert: Converter
) -> None:
    # Word shows the block outside the list, and numbers the list on past it; the Markdown
    # list ends there, and the items after it start a new one, numbered as in Word.
    result, report, warnings = convert.reported(
        [
            numbered("Power up", 0),
            numbered("Clock tree", 1),
            block,
            numbered("Reset steps", 1),
            numbered("Run", 0),
        ],
        extras={"word/numbering.xml": numbering_xml("decimal", 1, indent=720)},
    )
    assert result == (
        f"1. Power up\n   1. Clock tree\n\n{markdown}\n\n2. Reset steps\n\n<!-- -->\n\n2. Run\n"
    )
    assert (
        f"lists: paragraph 3: Word {kind} between items of a list is not indented into the "
        "list; the items after it start a new list"
    ) in warnings
    assert report.kinds[_lists.UNINDENTED_IN_LIST] == 1
    assert report.sections[_lists.UNINDENTED_IN_LIST] == "word"


@pytest.mark.parametrize(
    "levels",
    [
        pytest.param((0, 1, 0), id="top-level"),
        # Word shows a list whose items are all a level down at its own outermost level.
        pytest.param((1, 2, 1), id="outermost-level"),
    ],
)
def test_a_block_not_indented_into_a_word_list_before_an_outermost_item_is_not_reported(
    levels: tuple[int, int, int], convert: Converter
) -> None:
    # Word shows the note outside the list, and the list going on at its outermost level
    # after it, as the Markdown does.
    first, second, third = levels
    result, report, warnings = convert.reported(
        [
            numbered("Power up", first),
            numbered("Clock tree", second),
            paragraph("Hold the reset meanwhile."),
            numbered("Run", third),
        ],
        extras={"word/numbering.xml": numbering_xml("decimal", 1, indent=720)},
    )
    assert result == "1. Power up\n   1. Clock tree\n\nHold the reset meanwhile.\n\n2. Run\n"
    assert report.kinds[_lists.UNINDENTED_IN_LIST] == 0
    assert "lists:" not in warnings


def test_a_table_between_two_word_lists_ends_the_first(convert: Converter) -> None:
    # The items after the table are of another list, which Word numbers from its start.
    result, report, warnings = convert.reported(
        [
            numbered("Power up"),
            numbered("Run"),
            _register_table(),
            numbered("Check the lock", number="2"),
            numbered("Check the clock", number="2"),
        ],
        extras={"word/numbering.xml": numbering_xml("decimal", 1, second="decimal")},
    )
    assert result == (
        "1. Power up\n2. Run\n\n| Field | Value |\n| --- | --- |\n| ctrl_mode | 2 |\n\n"
        "1. Check the lock\n2. Check the clock\n"
    )
    assert report.status("lists") == "applied"
    assert "lists:" not in warnings


def test_a_numbered_heading_advances_the_list_it_shares(convert: Converter) -> None:
    contents = word_style("TOCHeading", based_on="Heading1", number="1")
    properties = contents.find(W + "pPr")
    assert properties is not None
    ET.SubElement(properties, W + "outlineLvl", {W + "val": "9"})
    result, report, warnings = convert.reported(
        [
            paragraph("Contents", "TOCHeading"),
            paragraph("Intro"),
            numbered("Alpha"),
            paragraph("Outro"),
        ],
        styles=(contents,),
        extras={"word/numbering.xml": numbering_xml()},
    )
    assert result == "# Contents\n\nIntro\n\n8. Alpha\n\nOutro\n"
    assert report.status("lists") == "applied"
    assert "lists:" not in warnings


def test_a_numbered_heading_advances_only_its_own_list_level(convert: Converter) -> None:
    result, _ = convert(
        [
            numbered("First"),
            paragraph("Checks", "OutlineNumbered2"),
            paragraph("Intro"),
            numbered("Alpha", 1),
            paragraph("Other list"),
            numbered("Beta", number="2"),
        ],
        styles=numbered_heading_styles(),
        extras={"word/numbering.xml": numbering_xml(second="decimal")},
    )
    assert result == "7. First\n\n## Checks\n\nIntro\n\n8. Alpha\n\nOther list\n\n1. Beta\n"


@pytest.mark.parametrize(
    ("based_on", "titled", "text", "shown", "reason"),
    [
        pytest.param("Heading1", False, "", "", "has no text; omitted", id="empty"),
        pytest.param("Heading7", False, "Deep", "Deep\n\n", "heading level 7", id="level-7"),
        pytest.param(
            "Heading6",
            True,
            "Deep",
            "# Guide\n\nDeep\n\n",
            "no Markdown level left",
            id="level-6-under-a-title",
        ),
    ],
)
def test_a_numbered_heading_made_a_paragraph_still_advances_its_list(
    based_on: str, titled: bool, text: str, shown: str, reason: str, convert: Converter
) -> None:
    result, _report, warnings = convert.reported(
        [
            *([paragraph("Guide", "Title")] if titled else []),
            paragraph(text, "NumberedHeading"),
            paragraph("Intro"),
            numbered("Alpha"),
            paragraph("Outro"),
        ],
        styles=(word_style("NumberedHeading", based_on=based_on, number="1"),),
        extras={"word/numbering.xml": numbering_xml()},
    )
    # Word numbers the heading 7, and Alpha 8.
    assert result == f"{shown}Intro\n\n8. Alpha\n\nOutro\n"
    assert reason in warnings


def test_an_empty_numbered_heading_between_two_items_splits_their_list(
    convert: Converter,
) -> None:
    result, _stats = convert(
        [numbered("Alpha"), paragraph("", "NumberedHeading"), numbered("Beta")],
        styles=(word_style("NumberedHeading", based_on="Heading1", number="1"),),
        extras={"word/numbering.xml": numbering_xml()},
    )
    # Word numbers the heading 8 between them.
    assert result == "7. Alpha\n\n<!-- -->\n\n9. Beta\n"


def test_backticks_backslashes_and_hashes_keep_their_text(convert: Converter, pandoc: str) -> None:
    texts = (
        "Use `uvm_info and `uvm_error.",
        "# of entries",
        "Path C:\\tools\\a\\*b and \\\\server.",
    )
    items = ("Run `run_test and `uvm_fatal.", "Done")
    result, report, _warnings = convert.reported(
        [*(paragraph(text) for text in texts), *(numbered(item) for item in items)],
        extras={"word/numbering.xml": numbering_xml()},
    )
    parsed = _reference.pandoc_html(result, pandoc)

    def shown(tag: str) -> list[str]:
        return [" ".join("".join(node.itertext()).split()) for node in parsed.iter(tag)]

    assert shown("p")[: len(texts)] == list(texts)
    assert shown("li") == list(items)
    assert not list(parsed.iter("code"))
    assert not list(parsed.iter("h1"))
    assert report.status("lists") == "applied"
    assert report.status("checks") == "applied"


def test_brackets_stay_text_rather_than_links(convert: Converter, pandoc: str) -> None:
    result, report, _warnings = convert.reported(
        [
            paragraph("Set bit[3](W1C) and see [note]."),
            numbered("Clear field[7:0](RW) first."),
            numbered("Done"),
        ],
        extras={"word/numbering.xml": numbering_xml()},
    )
    parsed = _reference.pandoc_html(result, pandoc)
    assert _validation.collect_references(parsed).links == []
    visible = "".join(parsed.itertext())
    for literal in ("Set bit[3](W1C) and see [note].", "Clear field[7:0](RW) first."):
        assert literal in visible
    assert report.status("lists") == "applied"
    assert report.status("checks") == "applied"


def test_symbol_fonts_and_unclosable_emphasis_keep_lists(convert: Converter) -> None:
    def styled(text: str, *, font: str | None = None, bold: bool = False) -> ET.Element:
        run = _ooxml.word_run(text)
        properties = ET.Element(W + "rPr")
        if bold:
            ET.SubElement(properties, W + "b")
        if font is not None:
            ET.SubElement(properties, W + "rFonts", {W + "ascii": font, W + "hAnsi": font})
        run.insert(0, properties)
        return run

    def line(*runs: ET.Element, item: bool = False) -> ET.Element:
        result = numbered("") if item else paragraph()
        for run in result.findall(W + "r"):
            result.remove(run)
        result.extend(runs)
        return result

    check = styled("\u00fc", font="Wingdings")
    result, report, warnings = convert.reported(
        [
            line(_ooxml.word_run("Passed "), check),
            line(_ooxml.word_run("Reviewed "), copy.deepcopy(check), item=True),
            line(styled("Note:", bold=True), _ooxml.word_run("next"), item=True),
            line(_ooxml.word_run("A "), styled("\u00ae", font="Symbol"), _ooxml.word_run(" B")),
        ],
        extras={"word/numbering.xml": numbering_xml()},
    )
    # Pandoc maps symbol fonts to Unicode; Markdown cannot close bold that ends in punctuation
    # right before a letter, so that bold is HTML.
    assert "Passed ✔\n" in result
    assert "Reviewed ✔" in result
    assert "A → B" in result
    assert "ü" not in result
    assert "<strong>Note:</strong>next" in result
    assert report.status("lists") == "applied"
    assert "lists:" not in warnings


def test_vml_text_boxes_in_list_items_keep_the_list(convert: Converter) -> None:
    # A text box's text follows its paragraph, here a list item, which stays in its list.
    item = numbered("Lead ")
    item.extend(list(text_box("Box label", legacy=True)))
    item.append(_ooxml.word_run(" tail"))
    result, report, _warnings = convert.reported(
        [paragraph("Intro"), item, numbered("Beta"), paragraph("Outro")],
        extras={"word/numbering.xml": numbering_xml()},
    )
    assert report.status("lists") == "applied"
    assert re.search(r"7\.\s+Lead tail\n\nBox label\n\n8\.\s+Beta\n", result)


def test_lists_inside_tables_keep_word_numbers(source: Path) -> None:
    write_docx(
        source,
        [
            table(
                row(cell("Header"), header=True),
                row(cell(numbered("Seven"), numbered("Eight"))),
                columns=1,
            ),
        ],
        extras={"word/numbering.xml": numbering_xml()},
    )
    _pipeline.convert_docx(source)
    content = source.with_suffix(".md").read_text(encoding="utf-8")
    assert "| 7. Seven<br>8. Eight |" in content


def test_multiple_empty_headerless_and_nested_tables(convert: Converter, pandoc: str) -> None:
    nested = table(row(cell("nested")), columns=1)
    result, stats = convert(
        [
            paragraph("Before"),
            table(row(cell(""), cell("")), row(cell("data"), cell("")), row(cell(""), cell(""))),
            table(),
            table(row(cell(""), cell(""))),
            table(row(cell("Outer", nested), cell("Tail"))),
            paragraph("After"),
        ]
    )
    parsed = _reference.pandoc_html(result, pandoc)
    tables = list(parsed.iter("table"))
    # The first table's empty rows go, so its data row leads a Markdown table. Tables without
    # rows, or that show nothing, go; the nested table is part of its outer table's HTML.
    assert [len(_tables.html_rows(item)) for item in tables] == [1, 1, 1]
    assert stats["tables"] == 2
    assert len(list(parsed.iter("thead"))) == 1
    assert "nested" in result
    assert "Before" in result
    assert "After" in result


def test_rows_with_grid_gaps_keep_their_word_cells(convert: Converter) -> None:
    # Pandoc fills a row's grid gaps, and a short row, with an empty cell per grid column, so
    # each cell keeps its column and the table can be a pipe table.
    def gapped(before: int, after: int, *texts: str) -> ET.Element:
        result = row(*(cell(text) for text in texts))
        properties = ET.Element(W + "trPr")
        for name, value in (("gridBefore", before), ("gridAfter", after)):
            if value:
                ET.SubElement(properties, W + name, {W + "val": str(value)})
        result.insert(0, properties)
        return result

    result, report, warnings = convert.reported(
        [
            table(
                row(cell("a"), cell("b"), cell("c")),
                gapped(2, 0, "z"),
                gapped(0, 2, "x"),
                gapped(0, 0, "p", "q"),
                columns=3,
            )
        ]
    )
    assert report.status("tables") == "applied"
    assert "tables:" not in warnings
    assert result == "| a | b | c |\n| --- | --- | --- |\n| | | z |\n| x | | |\n| p | q | |\n"


def test_grid_columns_without_a_width_keep_their_cells(convert: Converter) -> None:
    # Pandoc gives such a column the default width.
    word = table(row(cell("a"), cell("b")), row(cell("1"), cell("2")))
    grid = word.find(W + "tblGrid")
    assert grid is not None
    grid[0].attrib.clear()
    result, _stats = convert([word])
    assert result == "| a | b |\n| --- | --- |\n| 1 | 2 |\n"


def test_rows_wider_than_the_table_grid_keep_every_cell(convert: Converter, pandoc: str) -> None:
    # Pandoc drops the cells beyond w:tblGrid, which Word tolerates.
    result, report, warnings = convert.reported(
        [
            table(
                row(cell("a"), cell("b"), cell("c")),
                row(cell("x"), cell("y"), cell("z")),
                columns=2,
            )
        ]
    )
    assert report.status("tables") == "applied"
    assert "tables:" not in warnings
    parsed = next(_reference.pandoc_html(result, pandoc).iter("table"))
    assert [["".join(node.itertext()) for node in tr] for tr in _tables.html_rows(parsed)] == [
        ["a", "b", "c"],
        ["x", "y", "z"],
    ]


def test_a_narrow_first_body_row_keeps_every_table_cell(convert: Converter, pandoc: str) -> None:
    title = row(cell("Title", colspan=2))
    result, report, warnings = convert.reported(
        [
            table(
                row(cell("h1"), cell("h2"), cell("h3"), header=True),
                row(cell("a"), cell("b")),
                row(cell("x"), cell("y"), cell("z")),
                columns=3,
            ),
            table(title, row(cell("p"), cell("q"), cell("r")), columns=3),
            table(
                row(cell("H"), header=True),
                row(cell("u"), cell("v"), cell("w"), header=True),
                columns=3,
            ),
        ]
    )
    assert report.status("tables") == "applied"
    assert "tables:" not in warnings
    shapes = [
        [
            [(node.get("colspan", "1"), "".join(node.itertext())) for node in tr]
            for tr in _tables.html_rows(rendered)
        ]
        for rendered in _reference.pandoc_html(result, pandoc).iter("table")
    ]
    assert shapes == [
        [
            [("1", "h1"), ("1", "h2"), ("1", "h3")],
            [("1", "a"), ("1", "b"), ("1", "")],
            [("1", "x"), ("1", "y"), ("1", "z")],
        ],
        [[("2", "Title"), ("1", "")], [("1", "p"), ("1", "q"), ("1", "r")]],
        [[("1", "H"), ("1", ""), ("1", "")], [("1", "u"), ("1", "v"), ("1", "w")]],
    ]


def test_a_blank_header_row_goes_and_the_next_row_leads(convert: Converter, pandoc: str) -> None:
    result, _stats = convert(
        [
            table(
                row(cell(""), cell(""), header=True),
                row(cell("A | B"), cell("first", "", "second")),
                row(cell(""), cell("")),
            ),
        ]
    )
    assert "<table" not in result
    # The row that leads is the table's only row, which keeps its lines.
    assert r"| A \| B | first<br><br>second |" in result
    parsed = _reference.pandoc_html(result, pandoc)
    actual = next(parsed.iter("table"))
    assert len(_tables.html_rows(actual)) == 1


def test_nonempty_header_uses_editable_multiline_pipe_table(
    convert: Converter, pandoc: str
) -> None:
    result, stats = convert(
        [
            table(
                row(cell("Name"), cell("Details"), header=True),
                row(cell("A | B"), cell("first", "", "second")),
                row(cell(""), cell("")),
            ),
        ]
    )
    assert "| Name | Details |" in result
    assert "| --- | --- |" in result
    assert r"A \| B" in result
    assert "first<br><br>second" in result
    assert stats["multiline_tables"] == 1
    assert len(list(_reference.pandoc_html(result, pandoc).iter("tr"))) == 2


def test_aligned_word_cells_have_plain_separators_without_changing_literal_values(
    convert: Converter, pandoc: str
) -> None:
    headers: list[ET.Element] = []
    for alignment in ("left", "center", "right"):
        heading = paragraph(alignment.title())
        props = ET.Element(W + "pPr")
        ET.SubElement(props, W + "jc", {W + "val": alignment})
        heading.insert(0, props)
        headers.append(cell(heading))
    result, _stats = convert(
        [
            table(
                row(*headers, header=True),
                row(cell(":---:"), cell("---:"), cell(":---")),
                columns=3,
            )
        ]
    )
    assert "| Left | Center | Right |\n| --- | --- | --- |\n" in result
    assert "| :---: | ---: | :--- |\n" in result
    assert "text-align" not in _reference.html_element(_reference.pandoc_html(result, pandoc))


def test_signal_identifiers_are_readable_in_prose_and_table_cells(convert: Converter) -> None:
    result, _stats = convert(
        [
            paragraph("Signal _ctl_s_ready is low."),
            table(row(cell("Signal")), row(cell("_ctl_s_ready")), columns=1),
        ]
    )
    assert "Signal _ctl_s_ready is low." in result
    assert "| _ctl_s_ready |" in result
    assert r"\_ctl_s_ready" not in result


def test_an_empty_table_is_omitted_and_reported(convert: Converter) -> None:
    nested = table(row(cell(""), cell("")))
    result, report, warnings = convert.reported(
        [
            paragraph("Tables", "Heading1"),
            paragraph("Before"),
            table(row(cell(bookmark("_Empty", "")), cell("")), row(cell(""), cell("\u00a0"))),
            paragraph("After"),
            table(row(cell(nested), cell("Tail")), row(cell("a"), cell("b"))),
            hyperlink("Back to the table", anchor="_Empty"),
        ]
    )
    # Its bookmark stays where it was, in its section. A nested empty table leaves its cell
    # empty.
    assert result == (
        "# Tables\n\nBefore\n\nAfter\n\n| | Tail |\n| --- | --- |\n| a | b |\n\n"
        "[Back to the table](#tables)\n"
    )
    assert "    not applied (2): Word table is empty; omitted" in report.summary()
    assert "tables: paragraph 3: Word table is empty; omitted" in warnings
    assert "tables: paragraph 8: Word table is empty; omitted" in warnings
    assert report.status("checks") == "applied"


def test_rows_and_tables_without_cells_are_omitted(convert: Converter) -> None:
    result, _stats = convert(
        [
            table(row(), row(cell("A"), cell("B")), row()),
            paragraph("Between"),
            table(row(), row()),
        ]
    )
    # Rows without cells show nothing, so they go, and so does a table left without rows.
    assert result == "| A | B |\n| --- | --- |\n\nBetween\n"


def test_empty_rows_are_omitted_and_reported(convert: Converter) -> None:
    marked = row(cell(bookmark("_RowMark", "")), cell(""))
    result, report, _warnings = convert.reported(
        [
            paragraph("Tables", "Heading1"),
            table(
                row(cell(""), cell("")),
                row(cell("Name"), cell("Value")),
                row(cell(""), cell("")),
                row(cell("a"), cell("1")),
                marked,
            ),
            table(
                row(cell("Field"), cell("Notes")),
                row(cell(""), cell("")),
                row(cell(""), cell("")),
            ),
            hyperlink("Back to the row", anchor="_RowMark"),
        ]
    )
    assert "| Name | Value |\n| --- | --- |\n| a | 1 |\n" in result
    # A template's fill-in row stays.
    assert "| Field | Notes |\n| --- | --- |\n| | |\n" in result
    assert "<table" not in result
    assert "[Back to the row](#tables)" in result
    assert "  tables: applied (2 Markdown, 4 empty row(s) omitted)" in report.summary()
    assert report.status("checks") == "applied"


def test_legacy_horizontal_merge_is_source_aware(convert: Converter, pandoc: str) -> None:
    first, continuation = cell("Merged"), cell("")
    first_props = first.find(W + "tcPr")
    continuation_props = continuation.find(W + "tcPr")
    assert first_props is not None
    assert continuation_props is not None
    ET.SubElement(first_props, W + "hMerge", {W + "val": "restart"})
    ET.SubElement(continuation_props, W + "hMerge")
    result, _stats = convert(
        [
            table(row(first, continuation, header=True), row(cell("left"), cell("right"))),
        ]
    )
    assert 'colspan="2"' in result
    assert len(list(_reference.pandoc_html(result, pandoc).iter("tr"))) == 2


def test_merged_rows_and_source_caption_survive(convert: Converter, pandoc: str) -> None:
    result, _stats = convert(
        [
            table(
                row(cell("Header", colspan=2), header=True),
                row(cell("Shared", merge="restart"), cell("one")),
                row(cell("", merge="continue"), cell("two")),
                caption="A source caption",
            ),
        ]
    )
    assert 'colspan="2"' in result
    assert 'rowspan="2"' in result
    assert "<caption>A source caption</caption>" in result
    assert len(list(_reference.pandoc_html(result, pandoc).iter("tr"))) == 3


def test_bookmark_and_parenthesized_identity(convert: Converter) -> None:
    result, stats = convert(
        [
            bookmark("_Ref_(detail)", "Destination.", "Heading3"),
            hyperlink("See it", anchor="_Ref_(detail)"),
        ]
    )
    assert "<a " not in result
    assert "[See it](#destination)" in result
    assert "### Destination.\n" in result
    assert stats["bookmarks"] == 1


def test_bookmark_matching_its_heading_id_needs_no_html_workaround(
    convert: Converter, pandoc: str
) -> None:
    result, _stats = convert(
        [
            bookmark("title", "Title", "Heading1"),
            hyperlink("Go", anchor="title"),
        ]
    )
    parsed = _validation.collect_references(_reference.pandoc_html(result, pandoc))
    assert parsed.anchors.count("title") == 1
    assert "# Title" in result
    assert "[Go](#title)" in result
    assert "<h1" not in result
    assert "<a " not in result


def test_word_bookmark_wins_over_a_different_heading_id(convert: Converter, pandoc: str) -> None:
    result, _stats = convert(
        [
            paragraph("Title", "Heading1"),
            hyperlink("Real destination", anchor="title"),
            bookmark("title", "Actual target", "Heading1"),
        ]
    )
    assert "[Real destination](#actual-target)" in result
    assert "<a " not in result
    assert _validation.collect_references(_reference.pandoc_html(result, pandoc)).anchors == [
        "title",
        "actual-target",
    ]


def test_missing_word_bookmark_is_not_replaced_by_matching_heading_slug(convert: Converter) -> None:
    result, report, warnings = convert.reported(
        [
            paragraph("Title", "Heading1"),
            hyperlink("Missing real bookmark", anchor="title"),
        ]
    )
    assert "Missing real bookmark" in result
    assert "](#title)" not in result
    assert report.status("links") == "not applied"
    assert "link to missing Word bookmark 'title'; kept as plain text" in warnings


def test_unicode_bookmark_and_output_name(convert: Converter, tmp_path: Path, pandoc: str) -> None:
    output = tmp_path / "R\u00e9sum\u00e9.v2.md"
    result, _stats = convert(
        [
            bookmark("_R\u00e9sum\u00e9", "R\u00e9sum\u00e9. 1", "Heading3"),
            hyperlink("Go", anchor="_R\u00e9sum\u00e9"),
            image(),
        ],
        output=output,
        relations=(("image", "image", "media/image.png", "Internal"),),
        media={"image.png": PNG},
    )
    assert "<a " not in result
    assert "#r%C3%A9sum%C3%A9-1" in result
    assert (
        "résumé-1" in _validation.collect_references(_reference.pandoc_html(result, pandoc)).anchors
    )
    assert (tmp_path / ".images" / "Résumé.v2" / "image.png").is_file()


def test_bookmark_in_table_and_table_link(convert: Converter) -> None:
    result, _stats = convert(
        [
            bookmark("_Top", "Title.", "Heading1"),
            table(
                row(cell("Header"), header=True),
                row(cell(bookmark("_Cell", "Target"), hyperlink("Back", anchor="_Top"))),
                columns=1,
            ),
            hyperlink("Cell", anchor="_Cell"),
        ]
    )
    assert "<a " not in result
    assert "<table" not in result
    assert "| Header |" in result
    assert "[Cell](#title)" in result
    assert "[Back](#title)" in result


def test_complex_table_bookmarks_use_section_links_without_anchor_wrappers(
    convert: Converter,
) -> None:
    result, _stats = convert(
        [
            paragraph("1. Overview", "Heading1"),
            table(
                row(cell(bookmark("_Cell", "Merged target"), colspan=2)),
                row(cell(hyperlink("Return", anchor="_Cell")), cell("Data")),
            ),
            hyperlink("Go to table", anchor="_Cell"),
        ]
    )
    assert "<table" in result
    assert 'href="#1-overview"' in result
    assert "[Go to table](#1-overview)" in result
    assert 'id="_Cell"' not in result
    assert 'name="_Cell"' not in result
    assert "<span" not in result


def test_preamble_bookmark_targets_document_top(convert: Converter, tmp_path: Path) -> None:
    result, _stats = convert(
        [
            bookmark("_Before", "Opening text"),
            hyperlink("Opening", anchor="_Before"),
            paragraph("Body", "Heading1"),
            hyperlink("Top", anchor="_Before"),
        ],
        output=tmp_path / "guide.md",
    )
    assert "[Opening](#)" in result
    assert "<a " not in result
    assert "[Top](#)" in result
    assert result.startswith("Opening text")


def test_only_referenced_nonheading_bookmarks_report_retargeting(
    source: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_docx(
        source,
        [
            bookmark("_Before", "Preamble"),
            bookmark("_Exact", "1. Overview", "Heading1"),
            bookmark("_Body", "Body target"),
            bookmark("_Unused", "No incoming links"),
            hyperlink("Preamble", anchor="_Before"),
            hyperlink("Section", anchor="_Exact"),
            hyperlink("Body", anchor="_Body"),
        ],
    )
    _pipeline.convert_docx(source)
    warnings = capsys.readouterr().err
    assert "'_Before' now links to the document top" in warnings
    assert "'_Body' now links to its containing section #1-overview" in warnings
    assert "_Unused" not in warnings
    assert "_Exact" not in warnings
    # A heading's bookmark leads to the heading, others to their section or the document top.
    result = source.with_suffix(".md").read_text(encoding="utf-8")
    assert "[Section](#1-overview)" in result
    assert "[Body](#1-overview)" in result
    assert "[Preamble](#)" in result


def test_links_to_repeated_headings_use_their_final_ids(convert: Converter, tmp_path: Path) -> None:
    result, _stats = convert(
        [
            paragraph("First", "Heading1"),
            bookmark("_One", "2. Same & Detail", "Heading2"),
            hyperlink("Second target", anchor="_Two"),
            paragraph("Second", "Heading1"),
            bookmark("_Two", "2. Same & Detail", "Heading2"),
            hyperlink("First target", anchor="_One"),
        ],
        output=tmp_path / "guide.md",
    )
    assert "[Second target](#2-same--detail-1)" in result
    assert "[First target](#2-same--detail)" in result


def test_links_tell_a_numbered_heading_from_a_repeated_one_as_github_does(
    convert: Converter,
) -> None:
    # GitHub's ID for the second heading is the one that the third would have alone.
    titles = ["Step", "Step", "Step 1", "Step"]
    result, _report, warnings = convert.reported(
        [
            *(bookmark(f"_{index}", title, "Heading1") for index, title in enumerate(titles)),
            *(hyperlink(f"To {index}", anchor=f"_{index}") for index in range(len(titles))),
        ]
    )
    assert "[To 0](#step)\n\n[To 1](#step-1)\n\n[To 2](#step-1-1)\n\n[To 3](#step-2)" in result
    assert "Duplicate anchors" not in warnings


def test_links_that_only_work_on_github_are_not_reported_without_a_target(
    convert: Converter,
) -> None:
    # Pandoc escapes the last character of rst_n_, which the finished Markdown has as typed.
    titles = ["1. Overview", "2. Clocks & resets", "3. Limits", "4. To do: tests", "rst_n_", "End"]
    result, report, warnings = convert.reported(
        [
            *(hyperlink(title, anchor=f"_Toc{index}") for index, title in enumerate(titles)),
            *(bookmark(f"_Toc{index}", title, "Heading1") for index, title in enumerate(titles)),
        ]
    )
    assert "[2. Clocks & resets](#2-clocks--resets)\n" in result
    assert report.issues() == []
    assert "Azure DevOps" not in warnings


@pytest.mark.parametrize(
    ("math", "written"),
    [pytest.param(None, "$x$", id="default"), pytest.param("github", "$`x`$", id="chosen")],
)
def test_a_document_for_azure_devops_wiki_has_its_links_and_equations(
    math: Literal["github", "dollars"] | None, written: str, source: Path
) -> None:
    equation = paragraph("Set ")
    formula = ET.SubElement(equation, M + "oMath")
    ET.SubElement(ET.SubElement(formula, M + "r"), M + "t").text = "x"
    write_docx(
        source,
        [
            bookmark("_New", "What\u2019s new?", "Heading1"),
            hyperlink("News", anchor="_New"),
            table(
                row(cell("Links", colspan=2), header=True),
                row(cell(hyperlink("In a table", anchor="_New")), cell("a")),
            ),
            equation,
        ],
    )
    report = _diagnostics.TransformReport()
    _pipeline.convert_docx(source, math=math, target="azure-devops", report=report)
    page = source.with_suffix(".md").read_text(encoding="utf-8")
    assert "[News](#what%E2%80%99s-new%3F)\n" in page
    assert '<a href="#what%E2%80%99s-new%3F">In a table</a>' in page
    assert f"Set {written}\n" in page
    assert not any("Azure DevOps" in finding for finding in report.findings)


def test_a_document_for_azure_devops_wiki_has_its_footnotes_as_text(source: Path) -> None:
    write_docx(
        source,
        [
            _noted(bookmark("_New", "News", "Heading1"), 1),
            _noted(hyperlink("See", anchor="_New"), 2),
        ],
        extras=_footnotes("First note", "Second note"),
    )
    report = _diagnostics.TransformReport()
    _pipeline.convert_docx(source, target="azure-devops", report=report)
    assert source.with_suffix(".md").read_text(encoding="utf-8") == (
        "# News<sup>1</sup>\n\n"
        "[See](#news%3Csup%3E1%3C%2Fsup%3E)<sup>2</sup>\n\n"
        "---\n\n"
        "<sup>1</sup> First note\n\n"
        "<sup>2</sup> Second note\n"
    )


@pytest.mark.parametrize("target", ["github", "azure-devops"])
def test_an_equation_that_azure_devops_wiki_cannot_draw_is_reported_only_for_it(
    target: Literal["github", "azure-devops"], source: Path
) -> None:
    equation = paragraph("Set ")
    formula = ET.SubElement(equation, M + "oMath")
    ET.SubElement(ET.SubElement(formula, M + "r"), M + "t").text = "é"
    write_docx(source, [equation])
    report = _diagnostics.TransformReport()
    _pipeline.convert_docx(source, target=target, report=report)
    assert report.kinds["equation that Azure DevOps Wiki cannot draw"] == (target != "github")


def test_markdown_caption_does_not_change_word_section_mapping(
    convert: Converter, pandoc: str
) -> None:
    result, _stats = convert(
        [
            bookmark("_Heading", "Heading", "Heading1"),
            table(row(cell("Header")), columns=1, caption="# Not a heading"),
            hyperlink("Actual section", anchor="_Heading"),
        ]
    )
    assert "<table" not in result
    parsed = _reference.pandoc_html(result, pandoc)
    assert _validation.collect_references(parsed).headings == [1]
    assert "# Not a heading" in "".join(parsed.itertext())
    assert "[Actual section](#heading)" in result


def test_link_to_missing_bookmark_is_kept_as_text_and_summarized(
    convert: Converter, tmp_path: Path
) -> None:
    output = tmp_path / "output.md"
    output.write_text("old", encoding="utf-8")
    result, report, _warnings = convert.reported(
        [hyperlink("Missing", anchor="_Missing")], output=output
    )
    assert result == "Missing\n"
    summary = report.summary()
    assert summary[0] == "docx-to-md: transforms"
    assert "  links: not applied (1)" in summary
    assert "    not applied (1): link to a missing Word bookmark; kept as plain text" in summary
    assert "  checks: passed" in summary
    assert "_Missing" not in "\n".join(summary)


def test_cross_references_to_missing_bookmarks_are_kept_as_text(convert: Converter) -> None:
    def reference(anchor: str, value: str, *, simple: bool = False) -> ET.Element:
        result = paragraph("See ")
        result.extend(page_reference(anchor, value, simple=simple))
        return result

    result, report, warnings = convert.reported(
        [
            bookmark("_Target", "Target", "Heading1"),
            table(
                row(cell(reference("_Missing", "3")), cell(reference("_Target", "4"))),
                row(cell(reference("_Gone", "5", simple=True)), cell("Plain")),
            ),
            reference("_Missing", "6"),
        ]
    )
    # A page number stays text, whether its bookmark exists or not.
    assert "| See 3 | See 4 |" in result
    assert "| See 5 | Plain |" in result
    assert "See 6" in result
    assert dict(report.records["links"].skipped) == {
        "link to a missing Word bookmark; kept as plain text": 3
    }
    assert "links: cross-reference to missing Word bookmark '_Gone'; kept as plain text" in warnings
    assert report.status("checks") == "applied"


def test_simple_fields_keep_their_cached_results(convert: Converter) -> None:
    def field(instruction: str, *children: ET.Element) -> ET.Element:
        result = ET.Element(W + "fldSimple", {W + "instr": instruction})
        result.extend(children)
        return result

    def line(*parts: str | ET.Element) -> ET.Element:
        result = ET.Element(W + "p")
        result.extend(_ooxml.word_run(part) if isinstance(part, str) else part for part in parts)
        return result

    figure = field(
        " SEQ Figure \\* ARABIC ",
        ET.Element(W + "bookmarkStart", {W + "id": "5", W + "name": "_RefFigure"}),
        _ooxml.word_run("3"),
        ET.Element(W + "bookmarkEnd", {W + "id": "5"}),
    )
    body = [
        paragraph("Results", "Heading1"),
        line(
            "Table ",
            field(" STYLEREF 1 \\s ", _ooxml.word_run("2")),
            "\u2011",
            field(" SEQ Table \\* ARABIC \\s 1 ", _ooxml.word_run("1")),
            ": Registers",
        ),
        line("Figure ", figure, ": Pipeline"),
        line("See ", field(" REF _RefFigure \\h ", _ooxml.word_run("Figure 3")), "."),
        hyperlink("Back to the figure", anchor="_RefFigure"),
    ]
    result, report, _warnings = convert.reported(body)
    # A cross-reference with \h is a hyperlink in Word, to the section that holds its bookmark.
    for text in ("Table 2-1: Registers", "Figure 3: Pipeline", "See [Figure 3](#results)."):
        assert f"\n{text}\n" in result
    assert report.status("fields") == "applied"
    assert "  fields: applied (4 simple field(s) kept)" in report.summary()
    assert "[Back to the figure](#results)" in result
    assert not report.records["bookmarks"].skipped
    assert report.status("checks") == "applied"
    assert not report.records["checks"].skipped


def test_caption_numbers_that_show_nothing_are_kept_and_reported(convert: Converter) -> None:
    # Word shows a field's cached result, which it fills in when it updates the field.
    def caption(label: str, number: list[ET.Element], title: str) -> ET.Element:
        return paragraph_of(
            _ooxml.word_run(f"{label} "),
            *field(" STYLEREF 1 \\s ", "2"),
            _ooxml.word_run("-"),
            *number,
            _ooxml.word_run(f": {title}"),
            style="Caption",
        )

    result, report, warnings = convert.reported(
        [
            paragraph("Clocks", "Heading1"),
            caption("Figure", field(" SEQ Figure \\* ARABIC \\s 1 ", "1"), "Power up"),
            caption("Figure", field(" SEQ Figure \\* ARABIC \\s 1 "), "Clock tree"),
            caption("Table", field(" SEQ Table \\* ARABIC \\s 1 ", simple=True), "Reset steps"),
            # The \h switch hides the result, as to restart the numbering.
            paragraph_of(*field(" SEQ Figure \\r 0 \\h "), _ooxml.word_run("Restart")),
        ],
        styles=(word_style("Caption"),),
    )
    for text in ("Figure 2-1: Power up", "Figure 2-: Clock tree", "Table 2-: Reset steps"):
        assert f"\n{text}\n" in result
    for number in (3, 4):
        assert (
            f"fields: paragraph {number}: Word caption number (SEQ field) shows nothing until "
            "the fields are updated; see Updating the fields in Word, in md-doc-converter's "
            "Word conversion guide"
        ) in warnings
    assert report.kinds[_document.EMPTY_SEQUENCE] == 2
    assert report.sections[_document.EMPTY_SEQUENCE] == "word"
    assert f"  2  {_document.EMPTY_SEQUENCE}" in report.issues()


def test_cross_references_to_a_paragraph_number_that_show_0_are_kept_and_reported(
    convert: Converter,
) -> None:
    # Word gives 0 as the number of a paragraph that has none, as a heading that lost its number.
    def see(code: str, shown: str, *, simple: bool = False) -> ET.Element:
        return paragraph_of(
            _ooxml.word_run("See "), *field(code, shown, simple=simple), _ooxml.word_run(".")
        )

    result, report, warnings = convert.reported(
        [
            bookmark("_Ref1", "Errors", "Heading1"),
            see(" REF _Ref1 \\r \\h ", "0"),
            see(" REF _Ref1 \\w \\h ", "9.2"),
            # Without \n, \r or \w, a cross-reference shows the text of its bookmark.
            see(" REF _Ref1 \\h ", "0"),
            see(" REF _Ref1 \\n ", "0", simple=True),
            # Word can put a left-to-right mark, which shows nothing, before the number.
            see(" REF _Ref1 \\r \\h ", "\u200e0"),
        ]
    )
    assert "See [0](#errors)." in result
    reported = [line for line in warnings.splitlines() if "shows 0" in line]
    assert reported == [
        f"docx-to-md: warning: fields: paragraph {number}: Word cross-reference to a paragraph "
        "number shows 0, as for a paragraph without a number; insert the cross-reference again "
        "in Word"
        for number in (2, 5, 6)
    ]
    assert report.kinds[_document.ZERO_REFERENCE] == 3
    assert report.sections[_document.ZERO_REFERENCE] == "word"


def test_bookmarks_in_leading_title_paragraphs_keep_their_position(convert: Converter) -> None:
    # Pandoc reads leading Title and Subtitle paragraphs as metadata, outside its body.
    result, report, warnings = convert.reported(
        [
            paragraph(""),
            bookmark("_Hlk1", "Document title", "Title"),
            paragraph("Document subtitle", "Subtitle"),
            paragraph("Body"),
            hyperlink("Back to the title", anchor="_Hlk1"),
        ],
        styles=(word_style("Title"), word_style("Subtitle")),
    )
    assert report.status("checks") == "applied"
    assert not report.records["checks"].skipped
    assert report.status("bookmarks") == "applied"
    assert re.search(
        r"Document title\n\nDocument subtitle\n\nBody\n\n\[Back to the title\]\(#", result
    )
    assert "checks:" not in warnings


@pytest.mark.parametrize(
    ("mark", "attributes"),
    [
        pytest.param("bookmarkStart", {"id": "5", "name": "Start"}, id="bookmark"),
        pytest.param("commentRangeStart", {"id": "5"}, id="comment"),
        pytest.param("permStart", {"id": "5", "edGrp": "everyone"}, id="permission"),
        pytest.param("proofErr", {"type": "spellStart"}, id="proofing-mark"),
        pytest.param("moveToRangeStart", {"id": "5", "name": "move5"}, id="move"),
    ],
)
def test_leading_metadata_paragraphs_after_range_markup_are_kept(
    convert: Converter, mark: str, attributes: dict[str, str]
) -> None:
    result, _stats = convert(
        [
            ET.Element(W + mark, {W + name: value for name, value in attributes.items()}),
            paragraph("12 March", "Date"),
            paragraph("Overview", "Heading1"),
            paragraph("Text."),
        ],
        styles=(word_style("Date"),),
    )
    assert result == "12 March\n\n# Overview\n\nText.\n"


def test_word_line_breaks_are_hard_line_breaks(convert: Converter) -> None:
    # A Markdown heading is one line, so a line break in one is a space.
    def broken(*parts: ET.Element | str, style: str | None = None) -> ET.Element:
        result = paragraph("", style)
        for run in result.findall(W + "r"):
            result.remove(run)
        for index, part in enumerate(parts):
            if index:
                ET.SubElement(ET.SubElement(result, W + "r"), W + "br")
            if isinstance(part, str):
                result.append(_ooxml.word_run(part))
            else:
                result.extend(list(part))
        return result

    result, report, _warnings = convert.reported(
        [
            broken("first line", "second line"),
            broken("Heading top", "Heading bottom", style="Heading1"),
            # Breaks that start or end a heading, as above a cover page's title, show nothing.
            broken("", "", "Edges", "", style="Heading1"),
            broken(image("art"), hyperlink("Source", relation="site")),
        ],
        relations=(
            ("art", "image", "media/art.png", "Internal"),
            ("site", "hyperlink", "https://example.test/a?b=1&c=2", "External"),
        ),
        media={"art.png": PNG},
    )
    assert "first line\\\nsecond line\n" in result
    assert "# Heading top Heading bottom\n" in result
    assert "\n# Edges\n" in result
    assert re.search(
        r"!\[Diagram\]\(\.images/[^)\n]+\)\\\n\[Source\]\(https://example\.test/a\?b=1&amp;c=2\)",
        result,
    )
    assert (
        "    not applied (1): Word line break in a heading; a Markdown heading is one line"
        in report.summary()
    )
    assert report.status("checks") == "applied"
    assert not report.records["checks"].skipped


def test_lines_of_dashes_or_equals_signs_stay_text(convert: Converter) -> None:
    # Pandoc writes them as they are, which Markdown reads as a rule or a heading underline.
    def broken(*texts: str) -> ET.Element:
        result = ET.Element(W + "p")
        for index, text in enumerate(texts):
            if index:
                ET.SubElement(ET.SubElement(result, W + "r"), W + "br")
            result.append(_ooxml.word_run(text))
        return result

    # An empty paragraph with a bottom border, as Word draws a line typed as ---.
    rule = ET.Element(W + "p")
    borders = ET.SubElement(ET.SubElement(rule, W + "pPr"), W + "pBdr")
    ET.SubElement(borders, W + "bottom", {W + "val": "single"})
    result, _stats = convert(
        [
            paragraph("Cache", "Title"),
            paragraph("Section", "Heading1"),
            paragraph("---"),
            broken("Lead", "==="),
            broken("Lead", "---"),
            rule,
            paragraph("End"),
        ]
    )
    assert result.endswith("\\---\n\nLead\\\n\\===\n\nLead\\\n\\---\n\n---\n\nEnd\n")


def test_line_breaks_at_block_ends_leave_no_backslash(convert: Converter) -> None:
    def trailing(content: ET.Element) -> ET.Element:
        ET.SubElement(ET.SubElement(content, W + "r"), W + "br")
        return content

    result, report, warnings = convert.reported(
        [
            paragraph("Intro"),
            trailing(numbered("Alpha")),
            numbered("Beta"),
            trailing(paragraph("Plain")),
            trailing(bookmark("_Ref1", "Marked")),
            hyperlink("Back", anchor="_Ref1"),
        ],
        extras={"word/numbering.xml": numbering_xml()},
    )
    assert "\\" not in result
    assert re.search(r"7\.\s+Alpha\n+8\.\s+Beta\n\nPlain\n\nMarked\n", result)
    assert report.status("lists") == "applied"
    assert "<ol" not in result
    assert "lists:" not in warnings


def test_breaks_at_paragraph_edges_go_and_a_blank_line_starts_a_paragraph(
    convert: Converter,
) -> None:
    def line(*parts: str | None, bold: bool = False) -> ET.Element:
        """A paragraph of *parts*, None being a line break."""
        result = ET.Element(W + "p")
        for part in parts:
            run = ET.SubElement(result, W + "r")
            if bold:
                ET.SubElement(ET.SubElement(run, W + "rPr"), W + "b")
            if part is None:
                ET.SubElement(run, W + "br")
            else:
                ET.SubElement(run, W + "t", {_ooxml.XML_SPACE: "preserve"}).text = part
        return result

    result, _stats = convert(
        [
            line("Two after", None, None),
            line(None, "One before"),
            line("Bold", None, bold=True),
            line("Above", None, None, "below", None, "next"),
            table(
                row(cell("h1"), cell("h2")), row(cell(line("in", None, None, "cell")), cell("x"))
            ),
        ]
    )
    # A break at a paragraph's end would show as a backslash.
    assert result == (
        "Two after\n\nOne before\n\n**Bold**\n\nAbove\n\nbelow\\\nnext\n\n"
        "| h1 | h2 |\n| --- | --- |\n| in<br><br>cell | x |\n"
    )


def test_breaks_at_paragraph_edges_go_beside_bookmarks_and_highlights(convert: Converter) -> None:
    def line(*parts: str | ET.Element | None) -> ET.Element:
        """A paragraph of *parts*, None being a line break."""
        result = ET.Element(W + "p")
        for part in parts:
            if part is None:
                ET.SubElement(ET.SubElement(result, W + "r"), W + "br")
            else:
                result.append(_ooxml.word_run(part) if isinstance(part, str) else part)
        return result

    def start(name: str) -> ET.Element:
        return ET.Element(W + "bookmarkStart", {W + "id": name, W + "name": name})

    def highlighted(*parts: str | None) -> ET.Element:
        run = formatted(ET.Element(W + "r"), "highlight", "yellow")
        for part in parts:
            if part is None:
                ET.SubElement(run, W + "br")
            else:
                ET.SubElement(run, W + "t", {_ooxml.XML_SPACE: "preserve"}).text = part
        return run

    result, _stats = convert(
        [
            line(start("_Start"), None, "Starts"),
            line("Ends", None, start("_End")),
            line(highlighted(None, "Highlight")),
            line(highlighted("Highlight", None)),
            table(
                row(cell("Head"), header=True),
                row(cell(line(highlighted("Cell", None)))),
                columns=1,
            ),
        ]
    )
    assert result == (
        "Starts\n\nEnds\n\n<mark>Highlight</mark>\n\n<mark>Highlight</mark>\n\n"
        "| Head |\n| --- |\n| <mark>Cell</mark> |\n"
    )


@pytest.mark.parametrize(
    "simple", [pytest.param(False, id="complex"), pytest.param(True, id="simple")]
)
def test_page_references_keep_their_number_as_text(simple: bool, convert: Converter) -> None:
    # A page number means nothing in Markdown; Pandoc would make it a link.
    line = paragraph("See page ")
    line.extend(page_reference("_Ref1", "5", simple=simple))
    line.append(_ooxml.word_run("."))
    result, report, _warnings = convert.reported([bookmark("_Ref1", "Target", "Heading1"), line])
    assert result == "# Target\n\nSee page 5.\n"
    assert "  fields: applied (1 page number(s) kept as text" in "\n".join(report.summary())


def test_horizontal_lines_are_rules(convert: Converter) -> None:
    def line(*text: str) -> ET.Element:
        result = paragraph(*text)
        properties = ET.SubElement(result, W + "pPr")
        ET.SubElement(properties, W + "jc", {W + "val": "center"})
        result.remove(properties)
        result.insert(0, properties)
        run = ET.SubElement(result, W + "r")
        ET.SubElement(run, W + "rPr")
        shape = ET.SubElement(ET.SubElement(run, W + "pict"), _ooxml.VML + "rect")
        shape.set(_ooxml.OFFICE + "hr", "t")
        return result

    result, report, warnings = convert.reported(
        [paragraph("Above"), line(), paragraph("Between"), line("Beside"), paragraph("Below")]
    )
    assert result == "Above\n\n---\n\nBetween\n\nBeside\n\nBelow\n"
    assert "1 horizontal line(s) kept" in "\n".join(report.summary())
    assert "horizontal line at paragraph 4: no embedded image; omitted" in warnings


def test_a_horizontal_line_in_a_note_of_a_table_cell_is_a_rule(convert: Converter) -> None:
    line = ET.Element(W + "p")
    picture = ET.SubElement(ET.SubElement(line, W + "r"), W + "pict")
    ET.SubElement(picture, _ooxml.VML + "rect").set(_ooxml.OFFICE + "hr", "t")
    notes = ET.Element(W + "footnotes")
    note = ET.SubElement(notes, W + "footnote", {W + "id": "1"})
    note.extend([paragraph("Above"), line, paragraph("Below")])
    noted = _noted(paragraph("Cell"), 1)
    result, _stats = convert(
        [table(row(cell("Header"), header=True), row(cell(noted)), columns=1)],
        extras={"word/footnotes.xml": _ooxml.word_xml_bytes(notes)},
    )
    assert result == "| Header |\n| --- |\n| Cell[^1] |\n\n[^1]: Above\n\n    ---\n\n    Below\n"


def test_a_footnote_keeps_its_link_and_equation(convert: Converter) -> None:
    # Only the note part declares the prefixes of the link's r:id and of the equation.
    noted = paragraph("Text")
    ET.SubElement(ET.SubElement(noted, W + "r"), W + "footnoteReference", {W + "id": "1"})
    notes = ET.Element(W + "footnotes")
    note = ET.SubElement(notes, W + "footnote", {W + "id": "1"})
    content = hyperlink("Spec", relation="spec")
    content.append(_ooxml.word_run(" and "))
    formula = ET.SubElement(content, M + "oMath")
    ET.SubElement(ET.SubElement(formula, M + "r"), M + "t").text = "x+1"
    note.append(content)
    note_relations = (
        f'<Relationships xmlns="{_ooxml.PACKAGE_REL[1:-1]}"><Relationship Id="spec" '
        f'Type="{R[1:-1]}/hyperlink" Target="https://example.test/spec" '
        'TargetMode="External"/></Relationships>'
    )
    result, _stats = convert(
        [noted],
        relations=(("notes", "footnotes", "footnotes.xml", "Internal"),),
        extras={
            "word/footnotes.xml": _ooxml.word_xml_bytes(notes),
            "word/_rels/footnotes.xml.rels": note_relations.encode(),
        },
    )
    assert result == "Text[^1]\n\n[^1]: [Spec](https://example.test/spec) and $`x + 1`$\n"


def test_the_drawings_of_a_footnote_are_kept_or_reported_as_the_bodys_are(
    convert: Converter,
) -> None:
    def drawing(**attributes: str) -> ET.Element:
        result = paragraph()
        properties = ET.Element(W + "pPr")
        ET.SubElement(properties, W + "jc", {W + "val": "center"})
        result.insert(0, properties)
        shape = ET.SubElement(ET.SubElement(result[-1], W + "pict"), _ooxml.VML + "rect")
        for name, value in attributes.items():
            shape.set(_ooxml.OFFICE + name, value)
        return result

    notes = ET.Element(W + "footnotes")
    note = ET.SubElement(notes, W + "footnote", {W + "id": "1"})
    note.extend([paragraph("Above"), drawing(hr="t"), paragraph("Below"), drawing()])
    result, _report, warnings = convert.reported(
        [_noted(paragraph("Text"), 1)],
        relations=(("notes", "footnotes", "footnotes.xml", "Internal"),),
        extras={"word/footnotes.xml": _ooxml.word_xml_bytes(notes)},
    )
    assert result == "Text[^1]\n\n[^1]: Above\n\n    ---\n\n    Below\n"
    # A note's drawing is named by the paragraph that refers to the note.
    assert "shape at paragraph 1: no embedded image; omitted" in warnings


def test_pipes_in_the_note_of_a_table_cell_are_not_escaped(convert: Converter) -> None:
    notes = ET.Element(W + "footnotes")
    note = ET.SubElement(notes, W + "footnote", {W + "id": "1"})
    content = paragraph("Use ")
    content.append(code_run("a|b"))
    content.append(_ooxml.word_run(" for "))
    formula = ET.SubElement(content, M + "oMath")
    ET.SubElement(ET.SubElement(formula, M + "r"), M + "t").text = "x|y"
    note.append(content)
    result, _stats = convert(
        [
            table(
                row(cell("Header"), header=True),
                row(cell(_noted(paragraph("Cell"), 1))),
                columns=1,
            )
        ],
        relations=(("notes", "footnotes", "footnotes.xml", "Internal"),),
        extras={"word/footnotes.xml": _ooxml.word_xml_bytes(notes)},
    )
    assert result == ("| Header |\n| --- |\n| Cell[^1] |\n\n[^1]: Use `a|b` for $`x|y`$\n")


def test_typed_dollar_signs_in_a_markdown_table_are_not_math(
    convert: Converter, pandoc: str
) -> None:
    texts = ["from $x$ to $y$", "${HOME}/${USER}", "$A$1:$B$2", "a$$b$$c", "$5 to $10", "cost $5"]
    result, report, warnings = convert.reported(
        [table(row(cell("Text"), header=True), *(row(cell(text)) for text in texts), columns=1)]
    )
    assert result.count("\n| ") == len(texts) + 1
    blocks = _reference.markdown_ast(result, pandoc, "test").ast["blocks"]
    shown = _tree.stringify(blocks)
    assert all(text in shown for text in texts)
    assert not [element for element in _tree.walk(blocks) if element["t"] == "Math"]
    assert report.status("checks") == "applied"
    assert "warning" not in warnings


def test_typed_dollar_signs_that_github_reads_as_math_get_a_span(
    convert: Converter, pandoc: str
) -> None:
    texts = ["from $x$ to $y$", "between $5 and 10$.", "$5 to $10", "in $HOME/bin"]
    code = ET.Element(W + "p")
    code.append(code_run("$x$"))
    result, report, warnings = convert.reported(
        [
            paragraph("Cost in $US$", style="Heading1"),
            *(paragraph(text) for text in texts),
            code,
            table(row(cell("Text"), header=True), row(cell("$x$")), columns=1),
        ]
    )
    span = "<span>&#36;</span>"
    assert f"\n\nfrom {span}x\\$ to {span}y\\$\n\nbetween {span}5 and 10\\$.\n\n" in result
    assert f"# Cost in {span}US\\$\n" in result
    assert f"| {span}x\\$ |" in result
    assert result.count(span) == 5
    blocks = _reference.markdown_ast(result, pandoc, "test").ast["blocks"]
    assert all(text in _tree.stringify(blocks) for text in texts)
    assert not [element for element in _tree.walk(blocks) if element["t"] == "Math"]
    assert report.status("checks") == "applied"
    assert "warning" not in warnings


def test_typed_dollar_signs_in_an_html_table_are_not_math(convert: Converter) -> None:
    priced = paragraph("$5 for ")
    formula = ET.SubElement(priced, M + "oMath")
    ET.SubElement(ET.SubElement(formula, M + "r"), M + "t").text = "x"
    code = ET.Element(W + "p")
    code.append(code_run("$x$"))
    result, _stats = convert(
        [
            table(
                row(cell("Merged", colspan=2), header=True),
                row(cell("$x$ costs"), cell("$5 and $10")),
                row(cell(priced), cell(code)),
            )
        ]
    )
    assert "<td><span>&#36;</span>x<span>&#36;</span> costs</td>" in result
    # GitHub reads no math in prices, or in code.
    assert "<td>$5 and $10</td>" in result
    assert "<td><span>&#36;</span>5 for $`x`$</td>" in result
    assert "<code>$x$</code>" in result


@pytest.mark.parametrize(
    ("math", "inline", "display"),
    [
        pytest.param("github", "$`x + 1`$", "``` math\nx + 1\n```", id="github"),
        pytest.param("dollars", "$x + 1$", "$$x + 1$$", id="dollars"),
    ],
)
def test_equations_are_written_in_the_chosen_syntax(
    math: Literal["github", "dollars"], inline: str, display: str, source: Path
) -> None:
    def equation(*, alone: bool = False) -> ET.Element:
        formula = ET.Element(M + "oMath")
        ET.SubElement(ET.SubElement(formula, M + "r"), M + "t").text = "x+1"
        if not alone:
            return formula
        block = ET.Element(M + "oMathPara")
        block.append(formula)
        return block

    def line(*parts: str | ET.Element) -> ET.Element:
        result = ET.Element(W + "p")
        result.extend(_ooxml.word_run(part) if isinstance(part, str) else part for part in parts)
        return result

    noted = line("Noted")
    ET.SubElement(ET.SubElement(noted, W + "r"), W + "footnoteReference", {W + "id": "1"})
    notes = ET.Element(W + "footnotes")
    ET.SubElement(notes, W + "footnote", {W + "id": "1"}).append(line("See ", equation()))
    write_docx(
        source,
        [
            paragraph("Section", "Heading1"),
            line("Inline ", equation(), "."),
            line(equation(alone=True)),
            table(row(cell("Name"), cell("Value")), row(cell("a"), cell(line(equation())))),
            noted,
        ],
        relations=(("notes", "footnotes", "footnotes.xml", "Internal"),),
        extras={"word/footnotes.xml": _ooxml.word_xml_bytes(notes)},
    )
    _pipeline.convert_docx(source, math=math)
    page = source.with_suffix(".md").read_text(encoding="utf-8")
    assert f"Inline {inline}.\n\n{display}\n" in page
    assert f"| a | {inline} |" in page
    assert f"[^1]: See {inline}\n" in page


@pytest.mark.parametrize(
    ("math", "absolute", "norm"),
    [
        pytest.param("github", r"$`\|x\|`$", r"$`\\| x\\|`$", id="github"),
        pytest.param("dollars", r"$\|x\|$", r"$\\| x\\|$", id="dollars"),
    ],
)
def test_pipes_in_an_equation_in_a_table_cell_are_escaped(
    math: Literal["github", "dollars"], absolute: str, norm: str, source: Path
) -> None:
    # The TeX of ‖x‖ is \| x\|. GFM takes the backslash off each pipe in a cell before it reads
    # the equation.
    def equation(text: str) -> ET.Element:
        formula = ET.Element(M + "oMath")
        ET.SubElement(ET.SubElement(formula, M + "r"), M + "t").text = text
        result = ET.Element(W + "p")
        result.append(formula)
        return result

    write_docx(
        source,
        [
            paragraph("Section", "Heading1"),
            table(
                row(cell("Name"), cell("Value"), cell("Unit")),
                row(cell("a"), cell(equation("|x|")), cell("mm")),
                row(cell("b"), cell(equation("\u2016x\u2016")), cell("m")),
                columns=3,
            ),
        ],
    )
    _pipeline.convert_docx(source, math=math)
    page = source.with_suffix(".md").read_text(encoding="utf-8")
    assert f"| a | {absolute} | mm |\n| b | {norm} | m |\n" in page


def test_equation_text_that_pandoc_cannot_read_back_is_kept_without_a_warning(
    convert: Converter,
) -> None:
    # A \_ typed in an equation is a literal run; in bold italic, Pandoc writes it as
    # \textit{\textbf{\_}}, which its own TeX reader cannot read.
    formula = ET.Element(M + "oMath")
    for text, literal in (("a", False), ("_", True), ("b", False)):
        run = ET.SubElement(formula, M + "r")
        properties = ET.SubElement(run, M + "rPr")
        if literal:
            ET.SubElement(properties, M + "lit")
        ET.SubElement(properties, M + "sty", {M + "val": "bi"})
        ET.SubElement(run, M + "t").text = text
    block = ET.Element(M + "oMathPara")
    block.append(formula)
    equation = ET.Element(W + "p")
    equation.append(block)

    result, _report, warnings = convert.reported([paragraph("Section", "Heading1"), equation])

    assert "\\textit{\\textbf{\\_}}" in result
    assert warnings == ""


def test_an_image_in_a_footnote_is_published(convert: Converter, tmp_path: Path) -> None:
    noted = paragraph("Text")
    ET.SubElement(ET.SubElement(noted, W + "r"), W + "footnoteReference", {W + "id": "1"})
    notes = ET.Element(W + "footnotes")
    ET.SubElement(notes, W + "footnote", {W + "id": "1"}).append(image("art", alt="Logo"))
    note_relations = (
        f'<Relationships xmlns="{_ooxml.PACKAGE_REL[1:-1]}"><Relationship Id="art" '
        f'Type="{R[1:-1]}/image" Target="media/art.png"/></Relationships>'
    )
    result, stats = convert(
        [noted],
        relations=(("notes", "footnotes", "footnotes.xml", "Internal"),),
        media={"art.png": PNG},
        extras={
            "word/footnotes.xml": _ooxml.word_xml_bytes(notes),
            "word/_rels/footnotes.xml.rels": note_relations.encode(),
        },
    )
    assert re.fullmatch(
        r"Text\[\^1\]\n\n\[\^1\]: !\[Logo\]\(\.images/Synthetic%20Guide/[^)]+\.png\)\n", result
    )
    assert stats["image_occurrences"] == 1
    assert [path.read_bytes() for path in (tmp_path / ".images" / "Synthetic Guide").iterdir()] == [
        PNG
    ]


def test_footnotes_and_endnotes_are_prepared_as_the_body_is(
    convert: Converter, tmp_path: Path
) -> None:
    (tmp_path / "spec.txt").write_text("Spec\n", encoding="utf-8")

    def noted(text: str, kind: str) -> ET.Element:
        result = paragraph(text)
        ET.SubElement(ET.SubElement(result, W + "r"), W + f"{kind}Reference", {W + "id": "1"})
        return result

    footnotes = ET.Element(W + "footnotes")
    ET.SubElement(footnotes, W + "footnote", {W + "id": "1"}).extend(
        [
            paragraph_of(
                _ooxml.word_run("Shown"),
                formatted(_ooxml.word_run(" hidden"), "vanish"),
                _ooxml.word_run(", as Figure "),
                *field(" SEQ Figure \\* ARABIC ", "2", simple=True),
                _ooxml.word_run(" shows."),
            ),
            hyperlink("The spec", relation="spec"),
            paragraph_of(_ooxml.word_run("Figure "), *field(" SEQ Figure \\* ARABIC ")),
        ]
    )
    endnotes = ET.Element(W + "endnotes")
    ET.SubElement(endnotes, W + "endnote", {W + "id": "1"}).append(
        paragraph_of(
            _ooxml.word_run("Set "),
            code_run("ctrl_reg"),
            formatted(_ooxml.word_run(" hidden"), "vanish"),
        )
    )
    note_relations = ET.Element(_ooxml.PACKAGE_REL + "Relationships")
    ET.SubElement(
        note_relations,
        _ooxml.PACKAGE_REL + "Relationship",
        {
            "Id": "spec",
            "Type": R[1:-1] + "/hyperlink",
            "Target": "spec.txt",
            "TargetMode": "External",
        },
    )
    result, _report, warnings = convert.reported(
        [
            noted("Text", "footnote"),
            paragraph_of(
                _ooxml.word_run("Figure "),
                *field(" SEQ Figure \\* ARABIC "),
                _ooxml.word_run(": Clock tree"),
            ),
            noted("More", "endnote"),
        ],
        output=tmp_path / "wiki" / "Guide.md",
        relations=(
            ("notes", "footnotes", "footnotes.xml", "Internal"),
            ("ends", "endnotes", "endnotes.xml", "Internal"),
        ),
        extras={
            "word/footnotes.xml": _ooxml.word_xml_bytes(footnotes),
            "word/_rels/footnotes.xml.rels": _ooxml.word_xml_bytes(note_relations),
            "word/endnotes.xml": _ooxml.word_xml_bytes(endnotes),
        },
    )
    assert result == (
        "Text[^1]\n\nFigure : Clock tree\n\nMore[^2]\n\n"
        "[^1]: Shown, as Figure 2 shows.\n\n    [The spec](../spec.txt)\n\n    Figure\n\n"
        "[^2]: Set `ctrl_reg`\n"
    )
    assert [line for line in warnings.splitlines() if "(SEQ field)" in line] == [
        f"docx-to-md: warning: fields: paragraph {number}: Word caption number (SEQ field) "
        "shows nothing until the fields are updated; see Updating the fields in Word, in "
        "md-doc-converter's Word conversion guide"
        for number in (1, 2)
    ]


@pytest.mark.parametrize(
    ("kind", "text", "definition"),
    [
        pytest.param("footnote", "", ":\n\n    ```text\n    make all\n    ```", id="footnote"),
        pytest.param("endnote", "", ":\n\n    ```text\n    make all\n    ```", id="endnote"),
        pytest.param(
            "footnote", "Run:", ": Run:\n\n    ```text\n    make all\n    ```", id="text-and-code"
        ),
    ],
)
def test_monospace_text_in_a_note_is_a_code_block_in_it(
    kind: str, text: str, definition: str, convert: Converter
) -> None:
    # Word starts a note with its mark and a space.
    mark = ET.Element(W + "r")
    ET.SubElement(ET.SubElement(mark, W + "rPr"), W + "rStyle", {W + "val": "NoteReference"})
    ET.SubElement(mark, W + f"{kind}Ref")
    code = code_run("make all")
    content = (
        [paragraph_of(mark, _ooxml.word_run(" "), _ooxml.word_run(text)), paragraph_of(code)]
        if text
        else [paragraph_of(mark, _ooxml.word_run(" "), code)]
    )
    noted = paragraph("Build")
    ET.SubElement(ET.SubElement(noted, W + "r"), W + f"{kind}Reference", {W + "id": "1"})
    notes = ET.Element(W + f"{kind}s")
    ET.SubElement(notes, W + kind, {W + "id": "1"}).extend(content)
    result, _report, warnings = convert.reported(
        [paragraph("Text"), noted],
        relations=(("notes", f"{kind}s", f"{kind}s.xml", "Internal"),),
        extras={f"word/{kind}s.xml": _ooxml.word_xml_bytes(notes)},
    )
    assert result == f"Text\n\nBuild[^1]\n\n[^1]{definition}\n"
    assert "without text" not in warnings


def test_a_note_s_picture_takes_its_copy_when_its_svg_version_has_a_script(
    convert: Converter,
) -> None:
    content = image("png")
    blip = content.find(f".//{_ooxml.DRAWING}blip")
    assert blip is not None
    extension = ET.SubElement(
        ET.SubElement(blip, _ooxml.DRAWING + "extLst"), _ooxml.DRAWING + "ext"
    )
    ET.SubElement(extension, _ooxml.SVG_DRAWING + "svgBlip", {R + "embed": "svg"})
    noted = paragraph("Text")
    ET.SubElement(ET.SubElement(noted, W + "r"), W + "footnoteReference", {W + "id": "1"})
    notes = ET.Element(W + "footnotes")
    ET.SubElement(notes, W + "footnote", {W + "id": "1"}).append(content)
    note_relations = ET.Element(_ooxml.PACKAGE_REL + "Relationships")
    for identity, target in (("png", "media/fallback.png"), ("svg", "media/vector.svg")):
        ET.SubElement(
            note_relations,
            _ooxml.PACKAGE_REL + "Relationship",
            {"Id": identity, "Type": R[1:-1] + "/image", "Target": target},
        )
    result, report, _warnings = convert.reported(
        [noted],
        relations=(("notes", "footnotes", "footnotes.xml", "Internal"),),
        media={
            "fallback.png": PNG,
            "vector.svg": SVG.replace(b"<path", b"<script>alert(1)</script><path"),
        },
        extras={
            "word/footnotes.xml": _ooxml.word_xml_bytes(notes),
            "word/_rels/footnotes.xml.rels": _ooxml.word_xml_bytes(note_relations),
        },
    )
    assert result == "Text[^1]\n\n[^1]: ![Diagram](.images/Synthetic%20Guide/fallback.png)\n"
    # The copy worked out: a detail, which only --verbose shows.
    assert any("SVG contains script" in finding for finding in report.findings)


@pytest.mark.parametrize(
    ("depth", "definition"),
    [
        pytest.param(_ooxml.MAX_DEPTH, "Shown", id="at-the-limit"),
        # Pandoc shows hidden text.
        pytest.param(5_000, "Shown hidden", id="far-over"),
    ],
)
def test_notes_nested_too_deeply_to_prepare_are_left_as_pandoc_reads_them(
    depth: int, definition: str, convert: Converter
) -> None:
    # The recursive steps have room for as many levels as the body may have, and not many more.
    noted = paragraph("Text")
    ET.SubElement(ET.SubElement(noted, W + "r"), W + "footnoteReference", {W + "id": "1"})
    notes = ET.Element(W + "footnotes")
    ET.SubElement(notes, W + "footnote", {W + "id": "1"}).append(
        paragraph_of(_ooxml.word_run("Shown"), formatted(_ooxml.word_run(" hidden"), "vanish"))
    )
    # The notes, the note and the paragraph hold the tags; the deepest element is the w:vanish
    # in the properties of the hidden run.
    tags = depth - 6
    deep = (
        _ooxml.word_xml_bytes(notes)
        .replace(b"<w:r>", b'<w:smartTag w:element="place">' * tags + b"<w:r>")
        .replace(b"</w:r>", b"</w:r>" + b"</w:smartTag>" * tags)
    )
    result, report, _warnings = convert.reported(
        [noted],
        relations=(("notes", "footnotes", "footnotes.xml", "Internal"),),
        extras={"word/footnotes.xml": deep},
    )
    assert result == f"Text[^1]\n\n[^1]: {definition}\n"
    assert any(
        "Could not prepare word/footnotes.xml" in warning for warning in report.findings
    ) == (depth > _ooxml.MAX_DEPTH)


def test_check_box_form_fields_show_their_state(convert: Converter) -> None:
    def check_box(*settings: tuple[str, str | None]) -> list[ET.Element]:
        begin = ET.Element(W + "r")
        mark = ET.SubElement(begin, W + "fldChar", {W + "fldCharType": "begin"})
        box = ET.SubElement(ET.SubElement(mark, W + "ffData"), W + "checkBox")
        for name, value in settings:
            ET.SubElement(box, W + name, {} if value is None else {W + "val": value})
        instruction = ET.Element(W + "r")
        ET.SubElement(instruction, W + "instrText").text = " FORMCHECKBOX "
        end = ET.Element(W + "r")
        ET.SubElement(end, W + "fldChar", {W + "fldCharType": "end"})
        return [begin, instruction, end]

    line = paragraph("Done ")
    line.extend(check_box(("default", "0"), ("checked", None)))
    line.append(_ooxml.word_run(" Open "))
    line.extend(check_box(("default", "1"), ("checked", "0")))
    line.append(_ooxml.word_run(" Default "))
    line.extend(check_box(("default", "1")))
    result, report, _warnings = convert.reported([line])
    # Word draws a form field's box; it has no text for Pandoc to keep.
    assert result == "Done \u2612 Open \u2610 Default \u2612\n"
    assert "  fields: applied (3 check box(es) shown)" in report.summary()


def test_every_kind_of_underline_is_underline(convert: Converter) -> None:
    def underlined(text: str, kind: str) -> ET.Element:
        return formatted(_ooxml.word_run(text), "u", kind)

    # A character style's underline is read as a run's own is.
    twice = word_style("Twice", "character")
    ET.SubElement(ET.SubElement(twice, W + "rPr"), W + "u", {W + "val": "double"})
    result, _stats = convert(
        [
            paragraph_of(
                underlined("single", "single"),
                _ooxml.word_run(" "),
                underlined("double", "double"),
                _ooxml.word_run(" "),
                underlined("wavy", "wave"),
                _ooxml.word_run(" "),
                underlined("none", "none"),
                _ooxml.word_run(" "),
                formatted(_ooxml.word_run("styled"), "rStyle", "Twice"),
            )
        ],
        styles=(twice,),
    )
    assert result == "<u>single</u> <u>double</u> <u>wavy</u> none <u>styled</u>\n"


def test_stray_field_marks_are_removed(convert: Converter) -> None:
    stray = paragraph("Before")
    ET.SubElement(ET.SubElement(stray, W + "r"), W + "fldChar", {W + "fldCharType": "end"})
    result, report, _warnings = convert.reported([stray, paragraph("After")])
    assert "Before\n\nAfter" in result
    assert "  fields: applied (1 stray field mark(s) removed)" in report.summary()


def test_nested_empty_and_targetless_hyperlinks(convert: Converter) -> None:
    nested = hyperlink("Outer ", relation="outer")
    outer = nested.find(W + "hyperlink")
    assert outer is not None
    ET.SubElement(outer, W + "hyperlink", {R + "id": "inner"}).append(_ooxml.word_run("Inner"))
    result, report, warnings = convert.reported(
        [nested, hyperlink(" ", relation="outer"), hyperlink("Plain")],
        relations=(
            ("outer", "hyperlink", "https://example.test/outer", "External"),
            ("inner", "hyperlink", "https://example.test/inner", "External"),
        ),
    )
    assert result == "[Outer Inner](https://example.test/outer)\n\nPlain\n"
    summary = report.summary()
    assert "  links: partial (1 applied, 1 not applied)" in summary
    assert (
        "    not applied (1): Word hyperlink nested in another hyperlink; "
        "its text stays in the outer link" in summary
    )
    assert warnings.count("links:") == 1


def test_underline_stays_but_not_in_links_headings_or_code(convert: Converter) -> None:
    def underlined(node: ET.Element) -> ET.Element:
        for run in node.iter(W + "r"):
            formatted(run, "u", "single")
        return node

    body = paragraph_of(
        _ooxml.word_run("Do "),
        formatted(_ooxml.word_run("not"), "u", "single"),
        _ooxml.word_run(" connect."),
    )
    code = paragraph_of(
        _ooxml.word_run("Call "),
        formatted(code_run("init()"), "u", "single"),
        _ooxml.word_run(" first."),
    )
    must = paragraph_of(_ooxml.word_run("Must "), formatted(_ooxml.word_run("not"), "u", "single"))
    grid = table(
        row(cell("Rule"), cell("Link"), header=True),
        row(cell(must), cell(underlined(hyperlink("Site", relation="site")))),
    )
    result, report, _warnings = convert.reported(
        [
            underlined(paragraph("Overview", "Heading1")),
            body,
            underlined(hyperlink("Spec site", relation="site")),
            code,
            grid,
        ],
        relations=(("site", "hyperlink", "https://example.test/spec", "External"),),
    )
    assert (
        result
        == "# Overview\n\nDo <u>not</u> connect.\n\n[Spec site](https://example.test/spec)\n\n"
        "Call `init()` first.\n\n| Rule | Link |\n| --- | --- |\n"
        "| Must <u>not</u> | [Site](https://example.test/spec) |\n"
    )
    assert "  underline: applied (4)" in report.summary()


def test_screen_tips_become_link_titles_and_double_strikethrough_is_struck(
    convert: Converter,
) -> None:
    tipped = hyperlink("Spec site", relation="site")
    link = tipped.find(W + "hyperlink")
    assert link is not None
    link.set(W + "tooltip", 'Opens the "specification" &amp; &#0;')
    struck = paragraph_of(
        formatted(_ooxml.word_run("double"), "dstrike"),
        _ooxml.word_run(" and "),
        formatted(_ooxml.word_run("single"), "strike"),
    )
    result, _report, _warnings = convert.reported(
        [tipped, struck],
        relations=(("site", "hyperlink", "https://example.test/spec", "External"),),
    )
    assert (
        result == "[Spec site](https://example.test/spec "
        '"Opens the \\"specification\\" &amp;amp; &amp;#0;")\n\n'
        "~~double~~ and ~~single~~\n"
    )


def test_pipes_in_the_link_title_or_address_in_a_table_cell_are_escaped(
    convert: Converter,
) -> None:
    tipped = hyperlink("Spec", relation="site")
    link = tipped.find(W + "hyperlink")
    assert link is not None
    link.set(W + "tooltip", "Read | write")
    result, _stats = convert(
        [
            table(
                row(cell("Name"), cell("Link"), cell("Note")),
                row(cell("a"), cell(tipped), cell("x")),
                row(cell("b"), cell("See https://example.test/q?fields=a|b now"), cell("y")),
                columns=3,
            )
        ],
        relations=(("site", "hyperlink", "https://example.test/spec", "External"),),
    )
    assert result == (
        "| Name | Link | Note |\n| --- | --- | --- |\n"
        '| a | [Spec](https://example.test/spec "Read \\| write") | x |\n'
        "| b | See [https://example.test/q?fields=a\\|b](https://example.test/q?fields=a%7Cb) "
        "now | y |\n"
    )


def test_backslashes_in_a_screen_tip_in_a_table_cell_stay(convert: Converter, pandoc: str) -> None:
    tip = "C:\\_new\\a\\|b\\"
    tipped = hyperlink("Folder", relation="site")
    link = tipped.find(W + "hyperlink")
    assert link is not None
    link.set(W + "tooltip", tip)
    result, _stats = convert(
        [table(row(cell("Header"), header=True), row(cell(tipped)), columns=1)],
        relations=(("site", "hyperlink", "https://example.test/spec", "External"),),
    )
    assert result == (
        "| Header |\n| --- |\n"
        '| [Folder](https://example.test/spec "C:\\\\_new\\\\a\\\\\\|b\\\\") |\n'
    )
    shown = _reference.pandoc_html(result, pandoc).find(".//td/a")
    assert shown is not None
    assert (shown.text, shown.get("title")) == ("Folder", tip)


def test_an_empty_hyperlink_relationship_does_not_link_to_document_top(convert: Converter) -> None:
    empty = hyperlink("Read ", relation="empty")
    empty[0].append(formatted(_ooxml.word_run("this"), "b"))
    result, report, _warnings = convert.reported(
        [
            bookmark("_Start", "Start", "Heading1"),
            empty,
            hyperlink("Bookmark", anchor="_Start", relation="empty"),
            hyperlink("Document", relation="self"),
        ],
        relations=(
            ("empty", "hyperlink", "", "External"),
            ("self", "hyperlink", convert.source.name, "External"),
        ),
    )
    assert result == "# Start\n\nRead **this**\n\n[Bookmark](#start)\n\n[Document](#)\n"
    assert not report.records["links"].skipped


def test_hyperlink_with_a_missing_relationship_still_converts(convert: Converter) -> None:
    result, report, warnings = convert.reported(
        [paragraph("Before"), hyperlink("Dangling", relation="gone")]
    )
    assert result == "Before\n\nDangling\n"
    assert dict(report.records["links"].skipped) == {
        "Word hyperlink relationship is missing; its target is dropped": 1
    }
    assert "links: Word hyperlink relationship 'gone' is missing; its target is dropped" in warnings


def test_a_note_reference_in_a_hyperlink_follows_the_link(convert: Converter) -> None:
    content = hyperlink("Label", relation="site")
    link = content.find(W + "hyperlink")
    assert link is not None
    ET.SubElement(ET.SubElement(link, W + "r"), W + "footnoteReference", {W + "id": "1"})
    notes = (
        f'<w:footnotes xmlns:w="{W[1:-1]}"><w:footnote w:id="1"><w:p><w:r>'
        "<w:t>Note</w:t></w:r></w:p></w:footnote></w:footnotes>"
    )
    result, report, _warnings = convert.reported(
        [content],
        relations=(
            ("site", "hyperlink", "https://example.test/a", "External"),
            ("notes", "footnotes", "footnotes.xml", "Internal"),
        ),
        extras={"word/footnotes.xml": notes.encode()},
    )
    # Markdown cannot hold a footnote reference in link text.
    assert result == "[Label](https://example.test/a)[^1]\n\n[^1]: Note\n"
    assert report.status("links") == "applied"
    assert report.status("checks") == "applied"


def test_png_and_svg_do_not_require_office_or_poppler(
    convert: Converter, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    original = executables.which

    def forbid_optional(name: str, path: str | None = None) -> str | None:
        if name in {"libreoffice", "soffice", "pdftocairo", "pdfinfo", "pdftotext"}:
            pytest.fail(f"Unnecessary optional dependency probe: {name}")
        return original(name, path)

    def forbid_office() -> str | None:
        pytest.fail("Unnecessary optional dependency probe: LibreOffice")

    monkeypatch.setattr(executables, "which", forbid_optional)
    monkeypatch.setattr(executables, "libreoffice", forbid_office)
    result, stats = convert(
        [image("png"), image("svg")],
        relations=(
            ("png", "image", "media/image.png", "Internal"),
            ("svg", "image", "media/image.svg", "Internal"),
        ),
        media={"image.png": PNG, "image.svg": SVG},
    )
    assert ".images/Synthetic%20Guide/image.png" in result
    assert ".images/Synthetic%20Guide/image.svg" in result
    assert stats["image_occurrences"] == 2
    assert (tmp_path / ".images" / "Synthetic Guide" / "image.png").read_bytes() == PNG


def test_line_breaks_in_list_items_formatting_and_links(convert: Converter) -> None:
    item = numbered("Alpha")
    ET.SubElement(ET.SubElement(item, W + "r"), W + "br")
    item.append(_ooxml.word_run("continued"))
    bold = paragraph("Bold", bold=True)
    for child in ("br", "t"):
        run = ET.SubElement(bold, W + "r")
        ET.SubElement(ET.SubElement(run, W + "rPr"), W + "b")
        ET.SubElement(run, W + child).text = "text" if child == "t" else None
    link = hyperlink("Line one", relation="site")
    anchor = link.find(W + "hyperlink")
    assert anchor is not None
    ET.SubElement(ET.SubElement(anchor, W + "r"), W + "br")
    anchor.append(_ooxml.word_run("Line two"))
    result, report, _warnings = convert.reported(
        [item, numbered("Beta"), bold, link],
        relations=(("site", "hyperlink", "https://example.test/", "External"),),
        extras={"word/numbering.xml": numbering_xml()},
    )
    # Link text is one line; the list stays tight.
    assert (
        result == "7. Alpha\\\n   continued\n8. Beta\n\n**Bold\\\ntext**\n\n"
        "[Line one Line two](https://example.test/)\n"
    )
    assert report.status("lists") == "applied"
    assert report.status("checks") == "applied"


@pytest.mark.parametrize(
    ("kind", "start", "expected"),
    [
        pytest.param("bullet", 1, "- First\n- Second\n  - Nested\n- Third\n", id="bullets"),
        pytest.param("decimal", 1, "1. First\n2. Second\n   1. Nested\n3. Third\n", id="numbers"),
        # A nested list numbered from other than 1 cannot follow a paragraph in a tight list.
        pytest.param(
            "decimal",
            7,
            "7. First\n\n8. Second\n\n   7. Nested\n\n9. Third\n",
            id="nested-from-7",
        ),
    ],
)
def test_lists_of_one_paragraph_items_are_tight_where_markdown_allows(
    convert: Converter, kind: str, start: int, expected: str
) -> None:
    result, _stats = convert(
        [
            numbered("First"),
            numbered("Second"),
            numbered("Nested", 1),
            numbered("Third"),
            paragraph("After"),
        ],
        extras={"word/numbering.xml": numbering_xml(kind, start)},
    )
    assert result == expected + "\nAfter\n"


def test_list_markers_take_one_space_and_lines_have_no_trailing_whitespace(
    convert: Converter,
) -> None:
    result, report, _warnings = convert.reported(
        [
            hyperlink("Go", anchor="_Toc1"),
            bookmark("_Toc1", "Scope\u00a0", "Heading1"),
            paragraph("Text ends with spaces\u00a0 "),
            numbered("Alpha\u00a0"),
            numbered(""),
            numbered("Beta"),
            paragraph("Outro"),
        ],
        extras={"word/numbering.xml": numbering_xml()},
    )
    assert (
        result == "[Go](#scope)\n\n# Scope\n\nText ends with spaces\n\n"
        "7. Alpha\n8.\n9. Beta\n\nOutro\n"
    )
    assert "  spaces: applied (3)" in report.summary()
    assert "  cleanup: applied (1 line(s) with trailing whitespace trimmed)" in report.summary()
    assert report.status("checks") == "applied"


def test_empty_headings_are_omitted(convert: Converter) -> None:
    report = _diagnostics.TransformReport()
    result, _stats = convert(
        [
            paragraph("One", "Heading1"),
            paragraph("", "Heading2"),
            paragraph("Text"),
            paragraph("Two", "Heading1"),
            paragraph("\u00a0", "Heading2"),
            paragraph("End"),
        ],
        qualify=True,
        report=report,
    )
    assert report.status("duplicate-headings") == "not needed"
    assert "    not applied (2): Word heading has no text; omitted" in report.summary()
    assert result == "# One\n\nText\n\n# Two\n\nEnd\n"


def test_footnotes_are_numbered_in_order_and_defined_at_the_end(convert: Converter) -> None:
    def noted(text: str, number: int) -> ET.Element:
        result = paragraph(text)
        ET.SubElement(
            ET.SubElement(result, W + "r"), W + "footnoteReference", {W + "id": str(number)}
        )
        return result

    notes = ET.Element(W + "footnotes")
    for number, text in ((1, "First note"), (2, "Cell note"), (3, "Second note")):
        note = ET.SubElement(notes, W + "footnote", {W + "id": str(number)})
        note.append(paragraph(text))
    result, _stats = convert(
        [
            paragraph("One", "Heading1"),
            noted("Text", 1),
            table(row(cell(noted("Cell", 2)), cell("x")), row(cell("a"), cell("b"))),
            paragraph("Two", "Heading1"),
            noted("More", 3),
        ],
        relations=(("notes", "footnotes", "footnotes.xml", "Internal"),),
        extras={"word/footnotes.xml": _ooxml.word_xml_bytes(notes)},
    )
    assert result == (
        "# One\n\nText[^1]\n\n| Cell[^2] | x |\n| --- | --- |\n| a | b |\n\n"
        "# Two\n\nMore[^3]\n\n[^1]: First note\n\n[^2]: Cell note\n\n[^3]: Second note\n"
    )


def _noted(content: ET.Element, number: int) -> ET.Element:
    """The paragraph *content*, ending in a reference to footnote *number*."""
    ET.SubElement(ET.SubElement(content, W + "r"), W + "footnoteReference", {W + "id": str(number)})
    return content


def _footnotes(*texts: str) -> dict[str, bytes]:
    """A footnotes part with a note of each of *texts*, numbered from 1."""
    notes = ET.Element(W + "footnotes")
    for number, text in enumerate(texts, 1):
        ET.SubElement(notes, W + "footnote", {W + "id": str(number)}).append(paragraph(text))
    return {"word/footnotes.xml": _ooxml.word_xml_bytes(notes)}


def test_a_note_and_colon_that_start_a_line_remain_in_the_paragraph(
    convert: Converter, pandoc: str
) -> None:
    leading = _noted(ET.Element(W + "p"), 1)
    leading.append(_ooxml.word_run(": keep this paragraph"))
    middle = _noted(paragraph("Middle"), 2)
    middle.append(_ooxml.word_run(": keep this colon"))
    broken = paragraph("Term")
    ET.SubElement(ET.SubElement(broken, W + "r"), W + "br")
    _noted(broken, 3).append(_ooxml.word_run(": keep this line"))
    result, _stats = convert(
        [leading, middle, broken],
        relations=(("notes", "footnotes", "footnotes.xml", "Internal"),),
        extras=_footnotes("First note", "Second note", "Third note"),
    )
    assert result.startswith(
        "[^1]\\: keep this paragraph\n\nMiddle[^2]: keep this colon\n\n"
        "Term\\\n[^3]\\: keep this line\n"
    )
    page = _reference.parse_html(documents.convert(pandoc, result, "html5"))
    assert [link.tail for link in page.iter("a") if link.get("role") == "doc-noteref"] == [
        ": keep this paragraph",
        ": keep this colon",
        ": keep this line",
    ]
    assert [p.text for p in page.findall(".//li/p")] == ["First note", "Second note", "Third note"]


@pytest.mark.parametrize(("kind", "in_table"), [("footnote", False), ("endnote", True)])
def test_a_note_in_monospace_text_stays_between_code_spans(
    kind: str, in_table: bool, convert: Converter, pandoc: str
) -> None:
    run = code_run("before")
    ET.SubElement(run, W + f"{kind}Reference", {W + "id": "1"})
    ET.SubElement(run, W + "t").text = "after"
    line = paragraph_of(run)
    notes = ET.Element(W + f"{kind}s")
    ET.SubElement(notes, W + kind, {W + "id": "1"}).append(paragraph("Code note"))
    result, _stats = convert(
        [table(row(cell(line)), columns=1) if in_table else line],
        relations=(("notes", f"{kind}s", f"{kind}s.xml", "Internal"),),
        extras={f"word/{kind}s.xml": _ooxml.word_xml_bytes(notes)},
    )
    assert "`before`[^1]`after`" in result
    page = _reference.parse_html(documents.convert(pandoc, result, "html5"))
    assert [code.text for code in page.iter("code")] == ["before", "after"]
    assert [p.text for p in page.findall(".//li/p")] == ["Code note"]


@pytest.mark.parametrize(("kind", "section"), [("footnote", "Section"), ("endnote", "")])
def test_body_links_to_a_bookmark_in_a_note_lead_to_its_references_section(
    kind: str, section: str, convert: Converter
) -> None:
    noted = paragraph("Body")
    ET.SubElement(ET.SubElement(noted, W + "r"), W + f"{kind}Reference", {W + "id": "1"})
    notes = ET.Element(W + f"{kind}s")
    ET.SubElement(notes, W + kind, {W + "id": "1"}).append(bookmark("NoteSpot", "Target"))
    result, report, warnings = convert.reported(
        [
            *([paragraph(section, "Heading1")] if section else []),
            noted,
            paragraph("Links", "Heading1"),
            hyperlink("Go to note", anchor="NoteSpot"),
            paragraph_of(*field(r" REF NoteSpot \h ", "Cached label")),
            hyperlink("Broken", anchor="Absent"),
        ],
        relations=(("notes", f"{kind}s", f"{kind}s.xml", "Internal"),),
        extras={f"word/{kind}s.xml": _ooxml.word_xml_bytes(notes)},
    )
    assert f"[Go to note](#{section.lower()})" in result
    assert f"[Cached label](#{section.lower()})" in result
    assert "missing Word bookmark 'NoteSpot'" not in warnings
    assert "missing Word bookmark 'Absent'" in warnings
    assert "not its exact position" in warnings
    assert report.status("checks") == "applied"


@pytest.mark.parametrize("part", ["word/footnotes.xml", "word/_rels/footnotes.xml.rels"])
def test_an_unreadable_note_part_is_named_and_left_for_pandoc(
    part: str, convert: Converter
) -> None:
    result, report, warnings = convert.reported(
        [_noted(paragraph("Body"), 1)],
        relations=(("notes", "footnotes", "footnotes.xml", "Internal"),),
        extras={**_footnotes("Recovered"), part: b"<broken>"},
    )
    assert f"Could not prepare {part}:" in warnings
    assert report.sections["Word notes could not be prepared; left for Pandoc to read"] == "word"
    assert result == ("Body[^1]\n\n[^1]: Recovered\n" if part.endswith(".rels") else "Body\n")


def test_a_footnote_in_a_table_that_stays_html_is_a_footnote(
    convert: Converter, pandoc: str
) -> None:
    # The merged cell keeps the table HTML.
    result, _stats = convert(
        [
            table(
                row(cell("Merged", colspan=2)),
                row(
                    cell(_noted(paragraph("Cell"), 1)),
                    cell(_noted(numbered("Item"), 2), numbered("Other")),
                ),
            ),
            _noted(paragraph("Body"), 3),
        ],
        relations=(("notes", "footnotes", "footnotes.xml", "Internal"),),
        extras={
            **_footnotes("Cell note", "Item note", "Body note"),
            "word/numbering.xml": numbering_xml("bullet", 1),
        },
    )
    assert result == (
        '<table>\n<tbody>\n<tr>\n<td colspan="2">Merged</td>\n</tr>\n<tr>\n<td>\n\nCell[^1]\n\n'
        "</td>\n<td><ul>\n<li>\n\nItem[^2]\n\n</li>\n<li><p>Other</p></li>\n</ul></td>\n</tr>\n"
        "</tbody>\n</table>\n\nBody[^3]\n\n[^1]: Cell note\n\n[^2]: Item note\n\n[^3]: Body note\n"
    )
    page = _reference.parse_html(documents.convert(pandoc, result, "html5"))
    references = [link.get("href") for link in page.iter("a") if link.get("role") == "doc-noteref"]
    notes = [next(item.iter("p")).text for item in page.iter("li") if item.get("id")]
    assert references == ["#fn1", "#fn2", "#fn3"]
    assert notes == ["Cell note", "Item note", "Body note"]


def test_a_footnote_in_a_heading_in_a_table_follows_the_table(convert: Converter) -> None:
    result, report, warnings = convert.reported(
        [
            table(
                row(
                    cell(_noted(paragraph("Scope", "Heading2"), 1)),
                    cell(_noted(paragraph("Range", "Heading2"), 2)),
                ),
                row(cell("x"), cell("y")),
            ),
            _noted(paragraph("Body"), 3),
        ],
        relations=(("notes", "footnotes", "footnotes.xml", "Internal"),),
        extras=_footnotes("Scope note", "Range note", "Body note"),
    )
    assert result == (
        "<table>\n<tbody>\n<tr>\n<td><h2>Scope<sup>a</sup></h2></td>\n"
        "<td><h2>Range<sup>b</sup></h2></td>\n</tr>\n<tr>\n<td>x</td>\n<td>y</td>\n</tr>\n"
        "</tbody>\n</table>\n\n<sup>a</sup> Scope note\n\n<sup>b</sup> Range note\n\n"
        "Body[^1]\n\n[^1]: Body note\n"
    )
    assert "Table 1 remains HTML: footnote 1 written after it, as a" in warnings
    assert report.sections[_tables.NOTE_AFTER_TABLE] == "markdown"


def test_a_note_keeps_its_line_breaks_when_a_heading_or_link_refers_to_it(
    convert: Converter,
) -> None:
    # The notes' lines start like list items, which must stay text.
    def refer(holder: ET.Element, number: str) -> ET.Element:
        ET.SubElement(ET.SubElement(holder, W + "r"), W + "footnoteReference", {W + "id": number})
        return holder

    heading = refer(paragraph("Scope", "Heading1"), "1")
    link = hyperlink("Spec", relation="site")
    anchor = link.find(W + "hyperlink")
    assert anchor is not None
    refer(anchor, "2")
    notes = ET.Element(W + "footnotes")
    for number in ("1", "2"):
        note = paragraph("Applies to:")
        for line in ("- Block A", "1. Block B"):
            ET.SubElement(ET.SubElement(note, W + "r"), W + "br")
            note.append(_ooxml.word_run(line))
        ET.SubElement(notes, W + "footnote", {W + "id": number}).append(note)
    result, report, warnings = convert.reported(
        [heading, link],
        relations=(
            ("notes", "footnotes", "footnotes.xml", "Internal"),
            ("site", "hyperlink", "https://example.test/", "External"),
        ),
        extras={"word/footnotes.xml": _ooxml.word_xml_bytes(notes)},
    )
    definition = "Applies to:\\\n    \\- Block A\\\n    1\\. Block B"
    assert result == (
        "# Scope[^1]\n\n[Spec](https://example.test/)[^2]\n\n"
        f"[^1]: {definition}\n\n[^2]: {definition}\n"
    )
    assert not report.records["headings"].skipped
    assert "headings:" not in warnings


def test_bookmark_on_an_empty_heading_goes_to_the_heading_after_it(convert: Converter) -> None:
    # Enter at the start of a heading leaves its table-of-contents bookmark in the
    # empty heading above it.
    result, report, _warnings = convert.reported(
        [
            hyperlink("2.1 Interfaces", anchor="_Toc1"),
            hyperlink("Notes", anchor="_Ref2"),
            paragraph("Design", "Heading1"),
            paragraph("Text"),
            bookmark("_Toc1", "", "Heading2"),
            paragraph("", "Heading3"),
            paragraph("Interfaces", "Heading2"),
            paragraph("Ports"),
            bookmark("_Ref2", "", "Heading2"),
            paragraph("A note under Interfaces"),
        ]
    )
    assert (
        result == "[2.1 Interfaces](#interfaces)\n\n[Notes](#interfaces)\n\n# Design\n\nText\n\n"
        "## Interfaces\n\nPorts\n\nA note under Interfaces\n"
    )
    assert "    not applied (3): Word heading has no text; omitted" in report.summary()
    assert report.status("checks") == "applied"
    assert not report.records["checks"].skipped


def test_bookmark_in_an_empty_paragraph_goes_to_the_heading_after_it(convert: Converter) -> None:
    result, report, warnings = convert.reported(
        [
            hyperlink("Figure 1: Pipe", anchor="_Toc5"),
            paragraph("Previous", "Heading1"),
            paragraph("Text"),
            bookmark("_Toc5", ""),
            paragraph("Buffers", "Heading1"),
            paragraph("Figure 1: Pipe"),
        ]
    )
    assert "[Figure 1: Pipe](#buffers)" in result
    assert report.status("checks") == "applied"
    assert "_Toc5" not in warnings


def test_heading_with_only_a_picture_is_a_paragraph(convert: Converter) -> None:
    picture = image()
    properties = ET.Element(W + "pPr")
    ET.SubElement(properties, W + "pStyle", {W + "val": "Heading3"})
    picture.insert(0, properties)
    picture.insert(1, ET.Element(W + "bookmarkStart", {W + "id": "9", W + "name": "_Toc9"}))
    picture.append(ET.Element(W + "bookmarkEnd", {W + "id": "9"}))
    result, report, _warnings = convert.reported(
        [
            hyperlink("Figure 1: Diagram", anchor="_Toc9"),
            paragraph("Block diagram", "Heading2"),
            picture,
            paragraph("Figure 1: Diagram"),
            paragraph("Next", "Heading2"),
        ],
        relations=(("image", "image", "media/image.png", "Internal"),),
        media={"image.png": PNG},
    )
    assert (
        result == "[Figure 1: Diagram](#block-diagram)\n\n## Block diagram\n\n"
        "![Diagram](.images/Synthetic%20Guide/image.png)\n\nFigure 1: Diagram\n\n## Next\n"
    )
    assert (
        "    not applied (1): Word heading has only a picture; kept as a paragraph"
        in report.summary()
    )
    assert report.status("images") == "applied"
    assert report.status("checks") == "applied"


def test_word_title_becomes_the_only_h1(convert: Converter) -> None:
    result, report, _warnings = convert.reported(
        [
            paragraph("XYZ_TOP Guide #2", "Title"),
            paragraph("Date: today"),
            hyperlink("Go to setup", anchor="_Toc1"),
            paragraph("Intro", "Heading1"),
            paragraph("Text"),
            bookmark("_Toc1", "Setup", "Heading2"),
            paragraph("More"),
        ],
        styles=(word_style("Title"),),
    )
    assert (
        result == "# XYZ_TOP Guide \\#2\n\nDate: today\n\n[Go to setup](#setup)\n\n## Intro\n\n"
        "Text\n\n### Setup\n\nMore\n"
    )
    assert "  title: applied (2 heading(s) moved down one level)" in report.summary()
    assert report.status("checks") == "applied"


def test_a_level_6_heading_under_the_word_title_becomes_a_paragraph(convert: Converter) -> None:
    result, report, warnings = convert.reported(
        [
            paragraph("Guide Title", "Title"),
            *(paragraph(f"Level {level}", f"Heading{level}") for level in range(1, 6)),
            bookmark("_Deep", "Level 6", "Heading6"),
            paragraph("Text"),
            hyperlink("Go deep", anchor="_Deep"),
        ],
        styles=(word_style("Title"),),
    )
    assert result.startswith(
        "# Guide Title\n\n## Level 1\n\n### Level 2\n\n#### Level 3\n\n##### Level 4\n\n"
        "###### Level 5\n\nLevel 6\n\nText\n"
    )
    # The paragraph's bookmark leads to its section.
    assert "[Go deep](#level-5)" in result
    assert (
        "  title: partial (5 heading(s) moved down one level applied, 1 not applied)"
        in report.summary()
    )
    assert (
        "title: Word heading 'Level 6': a level 6 heading has no Markdown level left below "
        "the title; kept as a paragraph" in warnings
    )
    assert report.status("checks") == "applied"


def test_headings_in_tables_move_down_below_the_word_title(convert: Converter) -> None:
    result, report, _warnings = convert.reported(
        [
            paragraph("Cache Controller", "Title"),
            paragraph("Overview", "Heading1"),
            table(
                row(cell(paragraph("Register map", "Heading1"), "Fields"), cell("Bits")),
                row(cell("a"), cell("b")),
            ),
        ],
        styles=(word_style("Title"),),
    )
    assert result == (
        "# Cache Controller\n\n## Overview\n\n<table>\n<tbody>\n<tr>\n"
        "<td><h2>Register map</h2>\n<p>Fields</p></td>\n<td>Bits</td>\n</tr>\n<tr>\n"
        "<td>a</td>\n<td>b</td>\n</tr>\n</tbody>\n</table>\n"
    )
    assert "  title: applied (2 heading(s) moved down one level)" in report.summary()


def test_a_word_title_and_a_heading_of_the_same_text_keep_their_ids(convert: Converter) -> None:
    result, report, _warnings = convert.reported(
        [
            paragraph("Guide Title", "Title"),
            bookmark("_Same", "Guide Title", "Heading1"),
            paragraph("Text"),
            hyperlink("Back", anchor="_Same"),
        ],
        styles=(word_style("Title"),),
    )
    assert result == "# Guide Title\n\n## Guide Title\n\nText\n\n[Back](#guide-title-1)\n"
    assert "  title: applied (1 heading(s) moved down one level)" in report.summary()
    assert report.status("checks") == "applied"


def test_a_word_title_after_the_first_heading_stays_a_paragraph(convert: Converter) -> None:
    result, report, _warnings = convert.reported(
        [paragraph("Intro", "Heading1"), paragraph("Late Title", "Title"), paragraph("Text")],
        styles=(word_style("Title"),),
    )
    assert result == "# Intro\n\nLate Title\n\nText\n"
    assert (
        "    not applied (1): the Word title is not a paragraph before the first heading; "
        "kept as written" in report.summary()
    )


def test_duplicate_qualification_leaves_out_the_word_title(convert: Converter) -> None:
    result, _stats = convert(
        [
            paragraph("Guide", "Title"),
            paragraph("Block", "Heading1"),
            paragraph("Same", "Heading2"),
            paragraph("Same", "Heading2"),
        ],
        styles=(word_style("Title"),),
        qualify=True,
    )
    assert result == (
        "# Guide\n\n## Block\n\n### Block - Same - occurrence 1\n\n"
        "### Block - Same - occurrence 2\n"
    )


def test_images_in_table_cells_keep_a_markdown_table(convert: Converter) -> None:
    result, report, _warnings = convert.reported(
        [table(row(cell("Diagram"), header=True), row(cell(image())), columns=1)],
        relations=(("image", "image", "media/image.png", "Internal"),),
        media={"image.png": PNG},
    )
    assert result == "| Diagram |\n| --- |\n| ![Diagram](.images/Synthetic%20Guide/image.png) |\n"
    assert "  tables: applied (1 Markdown)" in report.summary()


def test_missing_alt_text_is_empty_and_reported(
    convert: Converter, capsys: pytest.CaptureFixture[str]
) -> None:
    result, stats = convert(
        [image(alt=None)],
        relations=(("image", "image", "media/image.png", "Internal"),),
        media={"image.png": PNG},
    )
    assert stats["unresolved_alt_text"] == 1
    assert "Unresolved alt text" in capsys.readouterr().err
    assert "![](.images/Synthetic%20Guide/image.png)" in result


def test_a_document_without_images_gets_no_image_directory(
    convert: Converter, source: Path, tmp_path: Path
) -> None:
    output = tmp_path / "out" / "Guide.md"
    convert(
        [image(alt="Diagram")],
        output=output,
        relations=(("image", "image", "media/image.png", "Internal"),),
        media={"image.png": PNG},
    )
    assert (output.parent / ".images" / "Guide" / "image.png").is_file()
    write_docx(source, [paragraph("Text only")])
    _pipeline.convert_docx(source, output, replace_generated=True)
    assert sorted(path.name for path in output.parent.iterdir()) == ["Guide.md"]


def test_caption_alt_text_is_recovered_without_invention(convert: Converter, pandoc: str) -> None:
    result, _stats = convert(
        [image(alt=None), paragraph("Figure 2-1: Request flow", "Caption")],
        relations=(("image", "image", "media/image.png", "Internal"),),
        media={"image.png": PNG},
    )
    assert next(_reference.pandoc_html(result, pandoc).iter("img")).get("alt") == "Request flow"


def test_a_picture_word_hides_in_a_field_is_left_out(convert: Converter) -> None:
    # A copy of the figure is the result of a field without a code, which Word does not show,
    # so the caption describes the one picture that Word shows.
    figure = image(alt=None)
    hidden = image("copy", alt=None).find(W + "r")
    assert hidden is not None
    for kind in ("begin", "separate"):
        ET.SubElement(ET.SubElement(figure, W + "r"), W + "fldChar", {W + "fldCharType": kind})
    figure.append(hidden)
    ET.SubElement(ET.SubElement(figure, W + "r"), W + "fldChar", {W + "fldCharType": "end"})
    result, report, _warnings = convert.reported(
        [figure, paragraph("Figure 4: Request flow", "Caption")],
        relations=(
            ("image", "image", "media/image.png", "Internal"),
            ("copy", "image", "media/copy.png", "Internal"),
        ),
        media={"image.png": PNG, "copy.png": PNG},
    )
    assert result.count("![") == 1
    assert "![Request flow](" in result
    assert "copy" not in result
    assert "  fields: applied (1 field result(s) that Word does not show removed)" in (
        report.summary()
    )


def test_a_hidden_field_result_across_paragraphs_stays_and_is_reported(
    convert: Converter,
) -> None:
    # Word shows nothing of a field without a field name, but taking out a result that spans
    # paragraphs would join them, so it stays, and the report says where it starts.
    def mark(kind: str) -> ET.Element:
        run = ET.Element(W + "r")
        ET.SubElement(run, W + "fldChar", {W + "fldCharType": kind})
        return run

    first = paragraph("Before ")
    first.extend([mark("begin"), mark("separate"), _ooxml.word_run("old draft")])
    last = paragraph_of(_ooxml.word_run("more of it"), mark("end"), _ooxml.word_run(" after"))
    result, report, warnings = convert.reported([paragraph("Notes", "Heading1"), first, last])
    reason = "Word field without a field name holds what Word does not show; kept"
    assert result == "# Notes\n\nBefore old draft\n\nmore of it after\n"
    assert f"docx-to-md: warning: fields: paragraph 2: {reason}" in warnings
    assert f"    not applied (1): {reason}" in report.summary()


def test_caption_replaces_word_alt_text_and_is_reported(convert: Converter) -> None:
    boxed = paragraph("Note")
    boxed.extend(list(text_box("Box label", legacy=True)))
    result, report, _warnings = convert.reported(
        [
            image(alt="Generated description"),
            paragraph("Figure 3: Request flow", "Caption"),
            boxed,
        ],
        relations=(("image", "image", "media/image.png", "Internal"),),
        media={"image.png": PNG},
    )
    assert "![Request flow](.images/" in result
    assert (
        "  images: partial (1 applied, 1 image(s) described by their caption, 1 not applied)"
        in report.summary()
    )


def test_an_image_below_a_heading_has_no_alt_text_of_its_own(convert: Converter) -> None:
    # The heading above is not alt text, also when Word numbers it and it stays a list item.
    outlined = numbered("Trackers")
    properties = outlined.find(W + "pPr")
    assert properties is not None
    ET.SubElement(properties, W + "outlineLvl", {W + "val": "1"})
    result, report, warnings = convert.reported(
        [
            paragraph("Block diagram", "Heading1"),
            paragraph(""),
            image(alt=None),
            outlined,
            image(alt=None),
        ],
        relations=(("image", "image", "media/image.png", "Internal"),),
        media={"image.png": PNG},
        extras={"word/numbering.xml": numbering_xml()},
    )
    assert result.count("![](.images/") == 2
    assert "  images: applied (2)" in report.summary()
    assert warnings.count("Unresolved alt text") == 2


def test_repeated_and_nested_media_keep_exact_occurrences(convert: Converter, pandoc: str) -> None:
    result, stats = convert(
        [image(), table(row(cell(image(), "Table picture")), columns=1), image()],
        relations=(("image", "image", "media/image.png", "Internal"),),
        media={"image.png": PNG},
    )
    assert len(list(_reference.pandoc_html(result, pandoc).iter("img"))) == 3
    assert stats["unique_images"] == 1


def test_linked_image_with_literal_alt_characters_survives(convert: Converter, pandoc: str) -> None:
    link = hyperlink("", relation="external")
    hyperlink_node = link.find(W + "hyperlink")
    assert hyperlink_node is not None
    hyperlink_node.clear()
    hyperlink_node.set(R + "id", "external")
    for run in image(alt=r"A [B] | C \ D").findall(W + "r"):
        hyperlink_node.append(run)
    result, _stats = convert(
        [link],
        relations=(
            ("image", "image", "media/image.png", "Internal"),
            ("external", "hyperlink", "https://example.test/target", "External"),
        ),
        media={"image.png": PNG},
    )
    parsed = _validation.collect_references(_reference.pandoc_html(result, pandoc))
    assert parsed.links == ["https://example.test/target"]
    assert next(_reference.pandoc_html(result, pandoc).iter("img")).get("alt") == r"A [B] | C \ D"


def test_multiple_images_and_text_in_one_word_run_are_not_dropped(convert: Converter) -> None:
    content = ET.Element(W + "p")
    run = ET.SubElement(content, W + "r")
    ET.SubElement(run, W + "t").text = "Before "
    for _ in range(2):
        drawing = image().find(f"./{W}r/{W}drawing")
        assert drawing is not None
        run.append(drawing)
    ET.SubElement(run, W + "t").text = " After"
    result, stats = convert(
        [content],
        relations=(("image", "image", "media/image.png", "Internal"),),
        media={"image.png": PNG},
    )
    assert "Before" in result
    assert "After" in result
    assert stats["image_occurrences"] == 2


def test_native_svg_extension_is_preferred_over_raster_fallback(convert: Converter) -> None:
    content = image("png")
    blip = content.find(f".//{_ooxml.DRAWING}blip")
    assert blip is not None
    extension = ET.SubElement(
        ET.SubElement(blip, _ooxml.DRAWING + "extLst"), _ooxml.DRAWING + "ext"
    )
    ET.SubElement(extension, _ooxml.SVG_DRAWING + "svgBlip", {R + "embed": "svg"})
    result, stats = convert(
        [content],
        relations=(
            ("png", "image", "media/fallback.png", "Internal"),
            ("svg", "image", "media/vector.svg", "Internal"),
        ),
        media={"fallback.png": PNG, "vector.svg": SVG},
    )
    assert "vector.svg" in result
    assert "fallback.png" not in result
    assert stats["unique_images"] == 1


SCRIPTED_SVG = SVG.replace(b"<path", b"<script>alert(1)</script><path")


@pytest.fixture
def drawn_svgs(monkeypatch: pytest.MonkeyPatch) -> list[list[bytes]]:
    """The SVGs that each run of LibreOffice, which is mocked, draws, each as a PNG."""
    runs: list[list[bytes]] = []

    def convert_vectors(
        drawings: dict[str, tuple[bytes, str]], _work: Path
    ) -> dict[str, _drawings.VectorResult]:
        assert {suffix for _data, suffix in drawings.values()} == {".svg"}
        runs.append([data for data, _suffix in drawings.values()])
        return {name: (PNG, [_drawings.SVG_AS_PNG]) for name in drawings}

    monkeypatch.setattr(_drawings, "_convert_vectors", convert_vectors)
    return runs


def test_a_word_svg_with_script_takes_its_raster_fallback(
    convert: Converter, drawn_svgs: list[list[bytes]]
) -> None:
    content = image("png")
    blip = content.find(f".//{_ooxml.DRAWING}blip")
    assert blip is not None
    extension = ET.SubElement(
        ET.SubElement(blip, _ooxml.DRAWING + "extLst"), _ooxml.DRAWING + "ext"
    )
    ET.SubElement(extension, _ooxml.SVG_DRAWING + "svgBlip", {R + "embed": "svg"})
    result, report, warnings = convert.reported(
        [content],
        relations=(
            ("png", "image", "media/fallback.png", "Internal"),
            ("svg", "image", "media/vector.svg", "Internal"),
        ),
        media={"fallback.png": PNG, "vector.svg": SCRIPTED_SVG},
    )
    assert "fallback.png" in result
    assert "vector" not in result
    assert drawn_svgs == []
    # The fallback worked out: a detail, which only --verbose shows.
    assert any("SVG contains script" in finding for finding in report.findings)
    assert "SVG contains script" not in warnings


def svg_version_without_a_png_copy() -> ET.Element:
    """A picture as Pandoc writes one when it cannot draw its SVG's PNG copy."""
    content = image("svg")
    blip = content.find(f".//{_ooxml.DRAWING}blip")
    assert blip is not None
    del blip.attrib[R + "embed"]
    extension = ET.SubElement(
        ET.SubElement(blip, _ooxml.DRAWING + "extLst"), _ooxml.DRAWING + "ext"
    )
    ET.SubElement(extension, _ooxml.SVG_DRAWING + "svgBlip", {R + "embed": "svg"})
    return content


svg_without_a_png_copy = pytest.mark.parametrize(
    "picture",
    [
        pytest.param(lambda: image("svg"), id="picture"),
        pytest.param(svg_version_without_a_png_copy, id="svg-version"),
    ],
)


@svg_without_a_png_copy
def test_a_word_svg_that_could_run_a_script_without_a_png_copy_is_drawn_as_a_png(
    convert: Converter,
    source: Path,
    drawn_svgs: list[list[bytes]],
    picture: Callable[[], ET.Element],
) -> None:
    result, report, warnings = convert.reported(
        [picture()],
        relations=(("svg", "image", "media/vector.svg", "Internal"),),
        media={"vector.svg": SCRIPTED_SVG},
    )
    assert result == "![Diagram](.images/Synthetic%20Guide/vector.png)\n"
    images = source.parent / ".images" / source.stem
    assert [(path.name, path.read_bytes()) for path in images.iterdir()] == [("vector.png", PNG)]
    [[drawing]] = drawn_svgs
    assert b"M0 0L10 10" in drawing
    assert b"script" not in drawing
    message = "SVG published as a PNG, as it could run a script; its text may be cut short"
    assert warnings == f"docx-to-md: warning: vector.svg: {message}\n"
    assert report.kinds == {message: 1}
    assert report.sections == {message: "markdown"}
    assert dict(report.records["image-conversion"].applied) == {"SVG to PNG": 1}


def test_the_word_svgs_that_could_run_a_script_are_drawn_in_one_run(
    convert: Converter, drawn_svgs: list[list[bytes]]
) -> None:
    media = {
        "first.svg": SCRIPTED_SVG,
        "second.svg": SCRIPTED_SVG.replace(b"L10 10", b"L5 5"),
        "safe.svg": SVG,
    }
    result, _stats = convert(
        [image(name) for name in media],
        relations=tuple((name, "image", f"media/{name}", "Internal") for name in media),
        media=media,
    )
    for name in ("first.png", "second.png", "safe.svg"):
        assert f"](.images/Synthetic%20Guide/{name})" in result
    [run] = drawn_svgs
    assert len(run) == 2


@svg_without_a_png_copy
def test_a_word_svg_that_could_run_a_script_is_left_out_without_libreoffice(
    convert: Converter,
    source: Path,
    monkeypatch: pytest.MonkeyPatch,
    picture: Callable[[], ET.Element],
) -> None:
    def poppler(command: str) -> str:
        return f"/test/{command}"

    monkeypatch.setattr(executables, "libreoffice", lambda: None)
    monkeypatch.setattr(executables, "poppler", poppler)
    result, report, warnings = convert.reported(
        [paragraph("Before"), picture(), paragraph("After")],
        relations=(("svg", "image", "media/vector.svg", "Internal"),),
        media={"vector.svg": SCRIPTED_SVG},
    )
    assert result == "Before\n\nAfter\n"
    assert not (source.parent / ".images").exists()
    assert warnings == (
        "docx-to-md: warning: LibreOffice is not installed, so SVG images that could run a script "
        "are left out; md-doc-converter doctor says how to install it\n"
        "docx-to-md: warning: images: SVG contains script: vector.svg; image dropped\n"
    )
    reason = "Word SVG could run a script; image dropped"
    assert dict(report.records["images"].skipped) == {reason: 1}
    assert report.sections == {reason: "word"}
    assert not any("fallback image is used" in finding for finding in report.findings)


def test_a_word_svg_that_could_run_a_script_and_refers_to_a_file_is_left_out(
    convert: Converter, source: Path, drawn_svgs: list[list[bytes]]
) -> None:
    linked = SCRIPTED_SVG.replace(b"<path", b'<image href="file:///synthetic.png"/><path')
    result, report, warnings = convert.reported(
        [paragraph("Before"), image("svg"), paragraph("After")],
        relations=(("svg", "image", "media/vector.svg", "Internal"),),
        media={"vector.svg": linked},
    )
    assert result == "Before\n\nAfter\n"
    assert not (source.parent / ".images").exists()
    assert drawn_svgs == []
    assert warnings == (
        "docx-to-md: warning: images: SVG contains script: vector.svg, and could not be drawn as "
        "a PNG: it refers to 'file:///synthetic.png'; image dropped\n"
    )
    assert report.sections == {"Word SVG could run a script; image dropped": "word"}


def test_a_word_svg_that_libreoffice_cannot_draw_is_left_out(
    convert: Converter, source: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(
        drawings: dict[str, tuple[bytes, str]], _work: Path
    ) -> dict[str, _drawings.VectorResult]:
        return dict.fromkeys(drawings, ("synthetic failure", []))

    monkeypatch.setattr(_drawings, "_convert_vectors", fail)
    result, report, warnings = convert.reported(
        [paragraph("Before"), image("svg"), paragraph("After")],
        relations=(("svg", "image", "media/vector.svg", "Internal"),),
        media={"vector.svg": SCRIPTED_SVG},
    )
    assert result == "Before\n\nAfter\n"
    assert not (source.parent / ".images").exists()
    assert warnings == (
        "docx-to-md: warning: images: SVG contains script: vector.svg, and could not be drawn as "
        "a PNG: synthetic failure; image dropped\n"
    )
    assert report.sections == {"Word SVG could run a script; image dropped": "word"}


@svg_without_a_png_copy
def test_a_word_svg_with_unresolved_resources_without_a_png_copy_is_published_as_is(
    convert: Converter, picture: Callable[[], ET.Element]
) -> None:
    linked = SVG.replace(b"<path", b'<image href="https://example.test/logo.png"/><path')
    result, report, warnings = convert.reported(
        [picture()],
        relations=(("svg", "image", "media/vector.svg", "Internal"),),
        media={"vector.svg": linked},
    )
    assert result == "![Diagram](.images/Synthetic%20Guide/vector.svg)\n"
    assert (
        "warning: checks: Unresolved SVG resource in vector.svg: 'https://example.test/logo.png'"
        in warnings
    )
    reason = "Word SVG has unresolved resources or is malformed; published as-is"
    assert dict(report.records["checks"].skipped) == {reason: 1}
    assert report.sections[reason] == "word"


@pytest.mark.parametrize(
    ("name", "data"),
    [
        pytest.param("page.html", b"<html><script>alert(1)</script></html>", id="web-page"),
        pytest.param(
            "drawing.xml", SVG.replace(b"<path", b"<script>alert(1)</script><path"), id="xml"
        ),
        pytest.param("picture", b"<html><script>alert(1)</script></html>", id="no-suffix"),
        pytest.param(
            "drawing.pcz", b"<html><script>alert(1)</script></html>", id="web-page-as-an-image"
        ),
        pytest.param(
            "drawing.dib",
            b"\n<html><script>alert(1)</script></html>",
            id="web-page-as-an-image-without-a-signature",
        ),
        pytest.param("scan.tif", b"synthetic", id="other-data-as-an-image"),
    ],
)
def test_a_word_picture_whose_file_is_not_an_image_is_left_out(
    name: str, data: bytes, convert: Converter, source: Path
) -> None:
    result, report, warnings = convert.reported(
        [paragraph("Before"), image("file"), paragraph("After")],
        relations=(("file", "image", f"media/{name}", "Internal"),),
        media={name: data},
    )
    assert result == "Before\n\nAfter\n"
    assert not (source.parent / ".images").exists()
    assert f"warning: images: {name} is not an image; image dropped" in warnings
    reason = "Word picture's file is not an image; image dropped"
    assert dict(report.records["images"].skipped) == {reason: 1}
    assert report.sections[reason] == "word"


def test_a_word_picture_of_an_image_type_that_browsers_do_not_show_is_published_as_is(
    convert: Converter,
) -> None:
    result, report, warnings = convert.reported(
        [image("tif")],
        relations=(("tif", "image", "media/scan.tif", "Internal"),),
        media={"scan.tif": b"II*\x00synthetic TIFF"},
    )
    assert result == "![Diagram](.images/Synthetic%20Guide/scan.tif)\n"
    assert "warning: image-conversion: scan.tif: browsers may not display .tif images" in warnings
    assert dict(report.records["image-conversion"].skipped) == {
        ".tif images are not converted; published as-is": 1
    }


@pytest.mark.parametrize("kind", ["pict", "object"])
def test_legacy_picture_and_object_previews_keep_metadata(
    kind: str, convert: Converter, pandoc: str
) -> None:
    result, stats = convert(
        [legacy_image(kind)],
        relations=(("image", "image", "media/image.png", "Internal"),),
        media={"image.png": PNG},
    )
    assert stats["image_occurrences"] == 1
    assert result.count("image.png") == 1
    parsed = _reference.pandoc_html(result, pandoc)
    assert next(parsed.iter("img")).get("alt") == "Legacy preview"


def test_each_image_of_a_vml_picture_is_shown(convert: Converter) -> None:
    # Pandoc reads only the first image of a VML picture, here one of two shapes.
    content = legacy_image()
    picture = content.find(f"./{W}r/{W}pict")
    assert picture is not None
    picture.append(copy.deepcopy(picture[0]))
    result, report, warnings = convert.reported(
        [content],
        relations=(("image", "image", "media/image.png", "Internal"),),
        media={"image.png": PNG},
    )
    url = ".images/Synthetic%20Guide/image.png"
    assert result == f"![Legacy preview]({url})![Legacy preview]({url})\n"
    assert report.status("images") == "applied"
    assert "images:" not in warnings


def test_packaged_picture_fallback_is_used_for_unsupported_native_drawing(
    convert: Converter,
) -> None:
    content = ET.Element(W + "p")
    alternate = ET.SubElement(ET.SubElement(content, W + "r"), _ooxml.MC + "AlternateContent")
    choice = ET.SubElement(alternate, _ooxml.MC + "Choice", {"Requires": "wpg"})
    ET.SubElement(choice, W + "drawing")
    fallback = ET.SubElement(alternate, _ooxml.MC + "Fallback")
    picture = legacy_image().find(f"./{W}r/{W}pict")
    assert picture is not None
    fallback.append(picture)
    result, stats = convert(
        [content],
        relations=(("image", "image", "media/image.png", "Internal"),),
        media={"image.png": PNG},
    )
    assert stats["image_occurrences"] == 1
    assert "Legacy preview" in result


def test_legacy_picture_with_a_text_box_keeps_each_once(convert: Converter) -> None:
    content = legacy_image()
    picture = content.find(f"./{W}r/{W}pict")
    assert picture is not None
    caption = ET.SubElement(
        picture, _ooxml.VML + "shape", {"id": "caption", "type": "#_x0000_t202"}
    )
    box = ET.SubElement(ET.SubElement(caption, _ooxml.VML + "textbox"), _ooxml.TEXT_BOX_CONTENT)
    box.append(paragraph("Caption text"))
    result, stats = convert(
        [content],
        relations=(("image", "image", "media/image.png", "Internal"),),
        media={"image.png": PNG},
    )
    assert stats["image_occurrences"] == 1
    assert result.count("image.png") == 1
    assert result.count("Caption text") == 1


def test_emf_svg_publication_collision_gets_a_distinct_name(
    convert: Converter, monkeypatch: pytest.MonkeyPatch
) -> None:
    def convert_vectors(
        drawings: dict[str, tuple[bytes, str]], _work: Path
    ) -> dict[str, _drawings.VectorResult]:
        assert [suffix for _data, suffix in drawings.values()] == [".emf"]
        return {name: (SVG, []) for name in drawings}

    monkeypatch.setattr(_drawings, "_convert_vectors", convert_vectors)
    result, report, warnings = convert.reported(
        [image("emf"), image("svg")],
        relations=(
            ("emf", "image", "media/image.emf", "Internal"),
            ("svg", "image", "media/image.svg", "Internal"),
        ),
        media={"image.emf": synthetic_emf(), "image.svg": SVG},
    )
    assert "](.images/Synthetic%20Guide/image.svg)" in result
    assert "](.images/Synthetic%20Guide/image-2.svg)" in result
    # A detail, which only --verbose shows.
    assert "Image name image.svg is already used; published as image-2.svg" in report.findings
    assert "Image name image.svg" not in warnings
    assert report.status("images") == "applied"
    assert report.status("checks") == "applied"


def test_media_with_same_basename_in_distinct_package_paths_are_not_flattened(
    convert: Converter,
) -> None:
    result, _stats = convert(
        [image("one"), image("two")],
        relations=(
            ("one", "image", "media/one/image.png", "Internal"),
            ("two", "image", "media/two/image.png", "Internal"),
        ),
        media={"one/image.png": PNG, "two/image.png": PNG},
    )
    assert "/one/image.png" in result
    assert "/two/image.png" in result


def test_image_paths_are_published_in_one_unicode_form(convert: Converter, tmp_path: Path) -> None:
    decomposed = unicodedata.normalize("NFD", "café.png")
    result, _stats = convert(
        [image()],
        output=tmp_path / unicodedata.normalize("NFD", "Résumé.md"),
        relations=(("image", "image", f"media/{decomposed}", "Internal"),),
        media={decomposed: PNG},
    )
    assert "](.images/R%C3%A9sum%C3%A9/caf%C3%A9.png)" in result
    published = tmp_path / ".images" / "Résumé"
    assert list(published.parent.iterdir()) == [published]
    assert [path.name for path in published.iterdir()] == [unicodedata.normalize("NFC", "café.png")]


def test_missing_media_is_dropped_and_reported(convert: Converter) -> None:
    result, report, warnings = convert.reported(
        [paragraph("Before"), image(), paragraph("After")],
        relations=(("image", "image", "media/missing.png", "Internal"),),
    )
    assert "Before" in result
    assert "After" in result
    assert "![" not in result
    assert "Missing Word media part 'word/media/missing.png'; image dropped" in warnings
    assert report.status("images") == "not applied"
    assert dict(report.records["images"].skipped) == {
        "Missing Word media part '...'; image dropped": 1
    }


def test_external_images_are_not_fetched_and_are_reported(convert: Converter) -> None:
    result, report, warnings = convert.reported(
        [paragraph("Before"), image(), paragraph("After")],
        relations=(("image", "image", "https://example.test/image.png", "External"),),
    )
    assert "After" in result
    assert "![" not in result
    assert "example.test" not in result
    assert "not fetched: 'https://example.test/image.png'; image dropped" in warnings
    assert report.status("images") == "not applied"


def test_linked_image_with_an_embedded_copy_uses_the_copy(convert: Converter) -> None:
    content = image()
    blip = next(content.iter(_ooxml.DRAWING + "blip"))
    blip.set(R + "link", "linked")
    result, report, _warnings = convert.reported(
        [content],
        relations=(
            ("image", "image", "media/image.png", "Internal"),
            ("linked", "image", "cid:image001.png@01DA1234.5678ABCD", "External"),
        ),
        media={"image.png": PNG},
    )
    assert "](.images/Synthetic%20Guide/image.png)" in result
    assert "cid:" not in result
    assert report.status("images") == "applied"
    assert report.status("checks") == "applied"


def test_text_boxes_are_reported_without_stopping_conversion(convert: Converter) -> None:
    result, report, warnings = convert.reported(
        [
            paragraph("Before"),
            text_box("Boxed drawing text"),
            text_box("Boxed legacy text", legacy=True),
            paragraph("After"),
        ]
    )
    assert result == "Before\n\nBoxed drawing text\n\nBoxed legacy text\n\nAfter\n"
    assert dict(report.records["images"].skipped) == {
        "DrawingML text box: no embedded image; its text is kept after its paragraph": 1,
        "VML text box: no embedded image; its text is kept after its paragraph": 1,
    }
    assert "DrawingML text box at paragraph 2: no embedded image" in warnings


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


def _labels(*texts: str) -> list[ET.Element]:
    """VML text boxes holding *texts*, as a Word drawing's labels."""
    boxes = []
    for text in texts:
        shape = ET.Element(_ooxml.VML + "rect")
        ET.SubElement(ET.SubElement(shape, _ooxml.VML + "textbox"), _ooxml.TEXT_BOX_CONTENT).append(
            paragraph(text)
        )
        boxes.append(shape)
    return boxes


def test_a_drawing_of_shapes_and_text_boxes_is_reported_to_check_in_word(
    convert: Converter,
) -> None:
    # A VML group of labels and a line, and a DrawingML group of labels: only the picture of
    # the whole places the labels, which are kept after their paragraph.
    group = ET.Element(_ooxml.VML + "group")
    group.extend([*_labels("Fetch unit", "Decode unit"), ET.Element(_ooxml.VML + "line")])
    legacy = paragraph("Pipeline")
    ET.SubElement(ET.SubElement(legacy, W + "r"), W + "pict").append(group)
    modern = text_box("Issue queue")
    group_ns = "http://schemas.microsoft.com/office/word/2010/wordprocessingGroup"
    data = next(modern.iter(_ooxml.DRAWING + "graphicData"))
    shape = data[0]
    data.remove(shape)
    data.set("uri", group_ns)
    second = copy.deepcopy(shape)
    next(second.iter(W + "t")).text = "Writeback queue"
    ET.SubElement(data, f"{{{group_ns}}}wgp").extend([shape, second])
    result, report, warnings = convert.reported(
        [paragraph("Before"), legacy, modern, text_box("A lone note"), paragraph("After")]
    )
    assert result == (
        "Before\n\nPipeline\n\nFetch unit\n\nDecode unit\n\nIssue queue\n\nWriteback queue\n\n"
        "A lone note\n\nAfter\n"
    )
    diagram = "Word drawing of shapes and text boxes: no picture of the whole"
    assert dict(report.records["images"].skipped) == {
        f"{diagram}; its text is kept after its paragraph": 2,
        "DrawingML text box: no embedded image; its text is kept after its paragraph": 1,
    }
    assert f"images: {diagram} at paragraph 2, with 2 text box(es)" in warnings
    assert f"images: {diagram} at paragraph 3, with 2 text box(es)" in warnings
    issues = report.issues()
    split = issues.index("docx-to-md: expected in Markdown:")
    assert issues.index("docx-to-md: to check in Word:") < split
    assert f"  2  {diagram}; its text is kept after its paragraph" in issues[:split]
    assert (
        "  1  DrawingML text box: no embedded image; its text is kept after its paragraph"
        in issues[split:]
    )


def test_unconverted_vector_image_is_published_as_is(
    convert: Converter, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(
        drawings: dict[str, tuple[bytes, str]], _work: Path
    ) -> dict[str, _drawings.VectorResult]:
        return {
            name: (f"synthetic {suffix} converter failure", [])
            for name, (_data, suffix) in drawings.items()
        }

    monkeypatch.setattr(_drawings, "_convert_vectors", fail)
    result, report, warnings = convert.reported(
        [image("emf")],
        relations=(("emf", "image", "media/diagram.emf", "Internal"),),
        media={"diagram.emf": synthetic_emf()},
    )
    assert "](.images/Synthetic%20Guide/diagram.emf)" in result
    assert report.status("images") == "applied"
    assert dict(report.records["image-conversion"].skipped) == {
        "EMF to SVG conversion failed; published as EMF": 1
    }
    assert "diagram.emf: synthetic .emf converter failure" in warnings


def test_libreoffice_output_that_is_not_utf_8_fails_only_the_drawings(
    convert: Converter, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # LibreOffice on Windows writes paths in the system's code page, such as cp1252, in which
    # the é of a user's folder is not UTF-8.
    python = "python" if sys.platform == "win32" else sys.executable
    (tmp_path / "bin").mkdir()
    office = write_executable(
        tmp_path / "bin",
        "soffice",
        f"#!{python}\n"
        "import sys\n"
        "message = 'Error: C:/Users/Jos\\u00e9/a.emf could not be loaded\\n'.encode('cp1252')\n"
        "sys.stdout.buffer.write(message)\n"
        "sys.stderr.buffer.write(message)\n"
        "sys.exit(1)\n",
    )

    def poppler(command: str) -> str:
        # Never run, since LibreOffice exports no PDF for it to read.
        return str(tmp_path / "bin" / command)

    monkeypatch.setattr(executables, "libreoffice", lambda: str(office))
    monkeypatch.setattr(executables, "poppler", poppler)
    result, report, warnings = convert.reported(
        [image("emf"), image("png")],
        relations=(
            ("emf", "image", "media/diagram.emf", "Internal"),
            ("png", "image", "media/image.png", "Internal"),
        ),
        media={"diagram.emf": synthetic_emf(), "image.png": PNG},
    )
    assert "](.images/Synthetic%20Guide/diagram.emf)" in result
    assert "](.images/Synthetic%20Guide/image.png)" in result
    assert report.status("images") == "applied"
    assert dict(report.records["image-conversion"].skipped) == {
        "EMF to SVG conversion failed; published as EMF": 1
    }
    assert (
        "diagram.emf: Drawing-to-PDF conversion failed: Error: C:/Users/Jos\ufffd/a.emf" in warnings
    )
    assert report.status("checks") == "applied"


@pytest.mark.parametrize(
    ("missing", "programs", "pronoun"),
    [
        pytest.param({"libreoffice"}, "LibreOffice is not installed", "it", id="libreoffice"),
        pytest.param(
            {"libreoffice", "pdftocairo", "pdfinfo", "pdftotext"},
            "LibreOffice and Poppler's pdftocairo and pdfinfo are not installed",
            "them",
            id="libreoffice-and-poppler",
        ),
    ],
)
def test_a_missing_program_is_one_warning_that_the_summary_does_not_count(
    missing: set[str],
    programs: str,
    pronoun: str,
    convert: Converter,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def poppler(command: str) -> str | None:
        return None if command in missing else f"/test/{command}"

    monkeypatch.setattr(
        executables, "libreoffice", lambda: None if "libreoffice" in missing else "/test/soffice"
    )
    monkeypatch.setattr(executables, "poppler", poppler)
    # The body's drawings convert in the background, and the note's when it is published.
    notes = ET.Element(W + "footnotes")
    ET.SubElement(notes, W + "footnote", {W + "id": "1"}).append(image("noted"))
    note_relations = (
        f'<Relationships xmlns="{_ooxml.PACKAGE_REL[1:-1]}"><Relationship Id="noted" '
        f'Type="{R[1:-1]}/image" Target="media/fourth.emf"/></Relationships>'
    )
    result, report, warnings = convert.reported(
        [image("first"), image("second"), image("wmf"), _noted(paragraph("Text"), 1)],
        relations=(
            ("first", "image", "media/first.emf", "Internal"),
            ("second", "image", "media/second.emf", "Internal"),
            ("wmf", "image", "media/third.wmf", "Internal"),
            ("notes", "footnotes", "footnotes.xml", "Internal"),
        ),
        media={
            "first.emf": synthetic_emf(1),
            "second.emf": synthetic_emf(2),
            "third.wmf": b"synthetic WMF",
            "fourth.emf": synthetic_emf(4),
        },
        extras={
            "word/footnotes.xml": _ooxml.word_xml_bytes(notes),
            "word/_rels/footnotes.xml.rels": note_relations.encode(),
        },
    )
    assert warnings == (
        f"docx-to-md: warning: {programs}, so EMF and WMF drawings are published as they are, "
        f"which browsers do not show; md-doc-converter doctor says how to install {pronoun}\n"
    )
    assert f"image-conversion: third.wmf: published as WMF: {programs}" in report.findings
    assert f"image-conversion: fourth.emf: published as EMF: {programs}" in report.findings
    assert report.issues() == []
    assert "](.images/Synthetic%20Guide/first.emf)" in result
    assert "](.images/Synthetic%20Guide/third.wmf)" in result
    assert "[^1]: ![Diagram](.images/Synthetic%20Guide/fourth.emf)" in result


def test_a_missing_program_is_one_warning_for_each_kind_of_drawing(
    convert: Converter, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(executables, "libreoffice", lambda: None)
    media = {
        "first.emf": synthetic_emf(1),
        "first.svg": SCRIPTED_SVG,
        "second.emf": synthetic_emf(2),
        "second.svg": SCRIPTED_SVG.replace(b"L10 10", b"L5 5"),
    }
    _result, _report, warnings = convert.reported(
        [image(name) for name in media],
        relations=tuple((name, "image", f"media/{name}", "Internal") for name in media),
        media=media,
    )
    assert warnings.count("so EMF and WMF drawings are published as they are") == 1
    assert warnings.count("so SVG images that could run a script are left out") == 1


def test_wmf_drawings_are_converted_like_emf(
    convert: Converter, monkeypatch: pytest.MonkeyPatch
) -> None:
    def convert_wmf(
        drawings: dict[str, tuple[bytes, str]], _work: Path
    ) -> dict[str, _drawings.VectorResult]:
        assert [suffix for _data, suffix in drawings.values()] == [".wmf"]
        return {name: (SVG, []) for name in drawings}

    monkeypatch.setattr(_drawings, "_convert_vectors", convert_wmf)
    result, report, _warnings = convert.reported(
        [image("wmf")],
        relations=(("wmf", "image", "media/diagram.wmf", "Internal"),),
        media={"diagram.wmf": b"synthetic WMF"},
    )
    assert "](.images/Synthetic%20Guide/diagram.svg)" in result
    assert dict(report.records["image-conversion"].applied) == {"WMF to SVG": 1}
    assert report.status("images") == "applied"


def test_a_documents_drawings_convert_together_and_report_separately(
    convert: Converter, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[list[str]] = []

    def convert_vectors(
        drawings: dict[str, tuple[bytes, str]], _work: Path
    ) -> dict[str, _drawings.VectorResult]:
        calls.append(sorted(suffix for _data, suffix in drawings.values()))
        return {
            name: (SVG, [f"{_drawings.WHOLE_PAGE}: synthetic reason"] if suffix == ".wmf" else [])
            for name, (_data, suffix) in drawings.items()
        }

    names = ("first", "second", "third")
    monkeypatch.setattr(_drawings, "_convert_vectors", convert_vectors)
    result, report, warnings = convert.reported(
        [image(name) for name in names],
        relations=(
            ("first", "image", "media/first.emf", "Internal"),
            ("second", "image", "media/second.emf", "Internal"),
            ("third", "image", "media/third.wmf", "Internal"),
        ),
        media={
            "first.emf": synthetic_emf(),
            "second.emf": synthetic_emf(1),
            "third.wmf": b"synthetic WMF",
        },
    )
    assert calls == [[".emf", ".emf", ".wmf"]]
    for name in names:
        assert f"](.images/Synthetic%20Guide/{name}.svg)" in result
    assert dict(report.records["image-conversion"].applied) == {
        "EMF to SVG": 2,
        "WMF to SVG": 1,
    }
    assert f"third.wmf: {_drawings.WHOLE_PAGE}: synthetic reason" in warnings
    assert warnings.count("synthetic reason") == 1


def test_libreoffice_converts_the_drawings_of_the_body_while_pandoc_reads_it(
    convert: Converter, monkeypatch: pytest.MonkeyPatch
) -> None:
    started = threading.Event()
    calls: list[list[str]] = []

    def convert_vectors(
        drawings: dict[str, tuple[bytes, str]], _work: Path
    ) -> dict[str, _drawings.VectorResult]:
        calls.append(sorted(suffix for _data, suffix in drawings.values()))
        started.set()
        return {name: (SVG, []) for name in drawings}

    read_docx = _tree.read_docx

    def read_once_libreoffice_started(path: Path, media: Path, pandoc: str) -> _tree.Element:
        assert started.wait(timeout=10), "LibreOffice had not started when Pandoc read the docx"
        return read_docx(path, media, pandoc)

    monkeypatch.setattr(_drawings, "_convert_vectors", convert_vectors)
    monkeypatch.setattr(_tree, "read_docx", read_once_libreoffice_started)
    result, report, _warnings = convert.reported(
        [image("shown")],
        relations=(("shown", "image", "media/shown.emf", "Internal"),),
        media={"shown.emf": synthetic_emf()},
        # A drawing that the body does not show, such as a header's, is never converted.
        extras={"word/media/logo.emf": synthetic_emf(1)},
    )
    assert calls == [[".emf"]]
    assert "](.images/Synthetic%20Guide/shown.svg)" in result
    assert dict(report.records["image-conversion"].applied) == {"EMF to SVG": 1}


def test_the_programs_that_convert_drawings_in_the_background_count_toward_its_time(
    convert: Converter, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # On Windows, ScriptMaker makes synthetic-tool.exe only from a script whose first line runs
    # "python", and the time in programs names it alike.
    python = "python" if sys.platform == "win32" else sys.executable
    (tmp_path / "bin").mkdir()
    tool = write_executable(tmp_path / "bin", "synthetic-tool", f"#!{python}\n")

    def convert_vectors(
        drawings: dict[str, tuple[bytes, str]], _work: Path
    ) -> dict[str, _drawings.VectorResult]:
        _reference.run_command([str(tool)], "Synthetic tool", quiet=True)
        return {name: (SVG, []) for name in drawings}

    monkeypatch.setattr(_drawings, "_convert_vectors", convert_vectors)
    _result, report, _warnings = convert.reported(
        [image("shown")],
        relations=(("shown", "image", "media/shown.emf", "Internal"),),
        media={"shown.emf": synthetic_emf()},
    )
    assert report.timings.background is not None
    assert report.timings.runs["synthetic-tool"] == 1


def test_a_failed_conversion_waits_for_libreoffice_before_removing_its_work(
    convert: Converter, monkeypatch: pytest.MonkeyPatch
) -> None:
    failing, finished = threading.Event(), threading.Event()

    def convert_vectors(
        drawings: dict[str, tuple[bytes, str]], _work: Path
    ) -> dict[str, _drawings.VectorResult]:
        # Still converting when the conversion fails.
        assert failing.wait(timeout=10)
        time.sleep(0.3)
        finished.set()
        return {name: (SVG, []) for name in drawings}

    def fail(_path: Path, _media: Path, _pandoc: str) -> _tree.Element:
        failing.set()
        raise _models.ConversionError("synthetic Pandoc failure")

    monkeypatch.setattr(_drawings, "_convert_vectors", convert_vectors)
    monkeypatch.setattr(_tree, "read_docx", fail)
    with pytest.raises(_models.ConversionError, match="synthetic Pandoc failure"):
        convert(
            [image("shown")],
            relations=(("shown", "image", "media/shown.emf", "Internal"),),
            media={"shown.emf": synthetic_emf()},
        )
    assert finished.is_set()


def test_picture_in_a_drawing_group_is_published(convert: Converter) -> None:
    result, report, _warnings = convert.reported(
        [paragraph("Before"), grouped_image(), paragraph("After")],
        relations=(("image", "image", "media/grouped.png", "Internal"),),
        media={"grouped.png": PNG},
    )
    assert ".images/Synthetic%20Guide/grouped.png" in result
    assert "Grouped diagram" in result
    assert "After" in result
    assert report.status("images") == "applied"
    assert report.status("checks") == "applied"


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


def test_hidden_text_is_dropped(convert: Converter) -> None:
    def hidden(text: str) -> ET.Element:
        run = _ooxml.word_run(text)
        properties = ET.Element(W + "rPr")
        ET.SubElement(properties, W + "vanish")
        run.insert(0, properties)
        return run

    mixed = paragraph("Shown ")
    mixed.extend([hidden("SECRET "), _ooxml.word_run("text.")])
    whole = ET.Element(W + "p")
    whole.append(hidden("HIDDEN PARAGRAPH"))
    body = [paragraph("Title", "Heading1"), mixed, whole, paragraph("After")]
    result, report, _warnings = convert.reported(body)
    assert "Shown text." in result
    assert "SECRET" not in result
    assert "HIDDEN" not in result
    assert "  hidden-text: applied (2)" in report.summary()
    assert report.status("checks") == "applied"


def test_unicode_spaces_become_spaces_except_an_indent(convert: Converter) -> None:
    body = [
        paragraph("Title", "Heading1"),
        paragraph("Clock 100\u00a0MHz and\u2002bit-bash\u200b."),
        paragraph("if (a) {"),
        paragraph("\u00a0 \u00a0 \u00a0 b = 1;\u00a0 // set"),
        paragraph("}"),
        table(row(cell("Name"), cell("Value"), header=True), row(cell("a\u202fb"), cell("\u00a0"))),
        # Word alt text, as Office writes it, can hold a zero-width space.
        image(alt="\u200bDiagram\u00a0one"),
    ]
    relations = (("image", "image", "media/image.png", "Internal"),)
    media = {"image.png": PNG}
    result, report, warnings = convert.reported(body, relations=relations, media=media)
    assert "Clock 100 MHz and bit-bash." in result
    # Markdown keeps only no-break spaces at the start of a paragraph.
    assert "if (a) {\n\n\xa0\xa0\xa0\xa0\xa0\xa0b = 1; // set\n\n}" in result
    assert "| a b | |" in result
    assert "![Diagram one](" in result
    assert result.count("\xa0") == 6
    assert "  spaces: applied (11)" in report.summary()
    assert report.status("checks") == "applied", warnings


def test_no_break_spaces_that_indent_a_line_in_a_table_cell_stay(convert: Converter) -> None:
    indent = "\u00a0" * 4
    broken = paragraph_of(_ooxml.word_run("Line"))
    ET.SubElement(ET.SubElement(broken, W + "r"), W + "br")
    broken.append(_ooxml.word_run(indent + "indented"))
    result, _stats = convert(
        [
            table(
                row(cell("Name"), cell("Value", indent + "unit")),
                row(cell(indent + "first"), cell(broken)),
                row(cell("Top", indent + "second"), cell("x")),
            )
        ]
    )
    assert result == (
        "| Name | Value unit |\n| --- | --- |\n"
        f"| {indent}first | Line<br>{indent}indented |\n"
        f"| Top<br>{indent}second | x |\n"
    )


def test_symbol_font_arrows_become_arrows_that_every_font_has(convert: Converter) -> None:
    # Pandoc reads Wingdings' arrows as Supplemental Arrows-C characters, which few fonts have.
    def arrow(before: str, symbol: str, after: str) -> ET.Element:
        word = _ooxml.word_run
        return paragraph_of(word(before), font_run(symbol, "Wingdings"), word(after))

    result, report, _warnings = convert.reported(
        [
            arrow("Request ", "\u00e0", " response"),
            arrow("Address ", "\u00df", " counter"),
            table(
                row(cell("Path"), header=True), row(cell(arrow("a ", "\u00e0", " b"))), columns=1
            ),
        ]
    )
    assert "Request → response" in result
    assert "Address ← counter" in result
    assert "| a → b |" in result
    assert "  symbols: applied (3)" in report.summary()


def test_header_breaks_become_spaces_and_cells_lose_empty_edge_lines(convert: Converter) -> None:
    def broken(first: str, second: str) -> ET.Element:
        run = _ooxml.word_run(first)
        ET.SubElement(run, W + "br")
        ET.SubElement(run, W + "t").text = second
        return run

    result, report, warnings = convert.reported(
        [
            paragraph("Title", "Heading1"),
            table(
                row(
                    cell(paragraph_of(broken("Addr", "[31:24]"))),
                    cell("Two", "", "paras"),
                    header=True,
                ),
                row(cell(paragraph_of(broken("line1", "line2"))), cell("in", "", "side")),
                row(cell("trailing", ""), cell("", "leading")),
                row(cell(paragraph_of(broken("end", ""))), cell("x")),
            ),
        ]
    )
    assert (
        "| Addr [31:24] | Two paras |\n| --- | --- |\n| line1<br>line2 | in<br><br>side |\n"
        "| trailing | leading |\n| end | x |\n" in result
    )
    assert report.status("checks") == "applied", warnings


def test_monospace_paragraphs_become_a_fenced_code_block(convert: Converter) -> None:
    indented = code_run("wait();")
    indented.insert(1, ET.Element(W + "tab"))
    blank = ET.Element(W + "p")
    mark = ET.SubElement(ET.SubElement(blank, W + "pPr"), W + "rPr")
    ET.SubElement(mark, W + "rFonts", {W + "ascii": "Consolas"})
    # A line break that starts the code leaves no empty first line.
    first = code_run("if (state == \u201cbusy\u201d) {")
    first.insert(1, ET.Element(W + "br"))
    body = [
        paragraph("Title", "Heading1"),
        paragraph("Before."),
        paragraph_of(first),
        paragraph_of(indented),
        ET.Element(W + "permStart", {W + "id": "2", W + "edGrp": "everyone"}),
        blank,
        ET.Element(W + "permEnd", {W + "id": "2"}),
        paragraph_of(code_run("} # end \u2013 done")),
        paragraph_of(code_run("```")),
        paragraph(),
        paragraph("After."),
    ]
    result, report, warnings = convert.reported(body)
    assert (
        'Before.\n\n````text\nif (state == "busy") {\n    wait();\n\n'
        "} # end - done\n```\n````\n\nAfter." in result
    )
    assert (
        "  code: applied (1 code block(s), 3 curly quote(s) and dash(es) straightened)"
        in report.summary()
    )
    assert report.status("checks") == "applied", warnings


def test_a_one_cell_monospace_table_becomes_a_code_block(convert: Converter) -> None:
    listing = cell(
        paragraph_of(code_run("x = <a> & `b`")), paragraph(), paragraph_of(code_run("  y = 2"))
    )
    body = [
        paragraph("Title", "Heading1"),
        paragraph("Before."),
        table(row(listing), columns=1),
        paragraph("After."),
        table(row(cell(paragraph_of(code_run("not code"))), cell("Next")), columns=2),
    ]
    result, report, warnings = convert.reported(body)
    assert "Before.\n\n```text\nx = <a> & `b`\n\n  y = 2\n```\n\nAfter." in result
    assert "| `not code` | Next |" in result
    assert (
        "  code: applied (1 code block(s), 1 inline code span(s), "
        "1 one-cell table(s) made code blocks)" in report.summary()
    )
    assert report.status("checks") == "applied", warnings


def test_monospace_text_becomes_inline_code_outside_headings_links_and_fields(
    convert: Converter,
) -> None:
    bold = code_run("reg[3:0] ")
    properties = bold.find(W + "rPr")
    assert properties is not None
    properties.insert(0, ET.Element(W + "b"))
    broken = code_run("one")
    ET.SubElement(broken, W + "br")
    ET.SubElement(broken, W + "t").text = "two"
    linked = hyperlink("linked label", relation="web")
    monospace = code_run("").find(W + "rPr")
    assert monospace is not None
    for run in linked.iter(W + "r"):
        run.insert(0, copy.deepcopy(monospace))
    field: list[ET.Element] = []
    for kind in ("begin", "instruction", "separate", "result", "end"):
        run = code_run("Field Author" if kind == "result" else "")
        if kind == "instruction":
            run.remove(run[1])
            ET.SubElement(run, W + "instrText").text = " AUTHOR "
        elif kind != "result":
            run.remove(run[1])
            ET.SubElement(run, W + "fldChar", {W + "fldCharType": kind})
        field.append(run)
    body = [
        paragraph("Title", "Heading1"),
        paragraph_of(
            _ooxml.word_run("Set "),
            code_run("ctrl_"),
            bold,
            _ooxml.word_run("to \u201cidle\u201d."),
        ),
        paragraph_of(_ooxml.word_run("Run "), code_run("`cmd`"), _ooxml.word_run(" now.")),
        paragraph_of(_ooxml.word_run("Broken "), broken, _ooxml.word_run(" end.")),
        linked,
        paragraph_of(_ooxml.word_run("By "), *field),
        paragraph_of(code_run("Monospace heading"), style="Heading2"),
        table(
            row(cell("Field"), cell("Value"), header=True),
            row(cell("mode"), cell(paragraph_of(code_run("a|b")))),
        ),
    ]
    result, report, warnings = convert.reported(
        body, relations=(("web", "hyperlink", "https://example.test/doc", "External"),)
    )
    assert "Set `ctrl_reg[3:0]` to “idle”." in result
    assert "Run `` `cmd` `` now." in result
    assert "Broken `one`\\\n`two` end." in result
    assert "[linked label](https://example.test/doc)" in result
    assert "By Field Author" in result
    assert "## Monospace heading" in result
    assert "| mode | `a\\|b` |" in result
    assert "  code: applied (5 inline code span(s))" in report.summary()
    assert report.status("checks") == "applied", warnings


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
                row(cell(_noted(paragraph("Simple"), 1)), cell("a")),
            ),
            table(row(cell(_noted(paragraph("Merged"), 2), colspan=2)), row(cell("b"), cell("c"))),
            _noted(paragraph("Body"), 3),
        ],
        report=report,
        relations=(("notes", "footnotes", "footnotes.xml", "Internal"),),
        extras=_footnotes("Simple note", "Merged note", "Body note"),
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
                row(cell(_noted(paragraph("Scope", "Heading2"), 1)), cell("x")),
                row(cell(_noted(paragraph_of(formula), 2)), cell("y")),
            ),
            table(row(cell("Name"), cell("Value")), row(cell("a"), cell("b"))),
        ],
        relations=(("notes", "footnotes", "footnotes.xml", "Internal"),),
        extras=_footnotes("Scope note", "Equation note"),
    )
    assert "<td>\n\n$`x + 1`$[^1]\n\n</td>" in result
    assert "</table>\n\n<sup>a</sup> Scope note\n" in result
    assert result.endswith("\n[^1]: Equation note\n")
    assert report.status("tables") == "partial"


def test_heading_level_seven_is_kept_as_a_paragraph(convert: Converter) -> None:
    deep = paragraph("Level seven")
    properties = ET.Element(W + "pPr")
    ET.SubElement(properties, W + "outlineLvl", {W + "val": "6"})
    deep.insert(0, properties)
    result, report, _warnings = convert.reported([paragraph("Title", "Heading1"), deep])
    assert "Level seven" in result
    assert "# Level seven" not in result
    assert dict(report.records["headings"].skipped) == {
        "Word heading levels 7-9 have no Markdown equivalent; kept as a paragraph": 1
    }


def test_unnamed_and_duplicate_bookmarks_are_reported(convert: Converter) -> None:
    result, report, _warnings = convert.reported(
        [
            bookmark("", "Unnamed target"),
            bookmark("_Twice", "First", "Heading1"),
            bookmark("_Twice", "Second", "Heading1"),
            hyperlink("Go", anchor="_Twice"),
        ]
    )
    assert "[Go](#first)" in result
    assert dict(report.records["bookmarks"].skipped) == {
        "Word bookmark has no name; dropped": 1,
        "duplicate Word bookmark name; the later one is dropped": 1,
    }


def test_skipped_heading_levels_stay_and_bookmark_links_follow(
    source: Path, tmp_path: Path
) -> None:
    body = [
        paragraph("Preamble"),
        bookmark("_A", "First.", "Heading1"),
        hyperlink("Deeper", anchor="_B"),
        bookmark("_B", "Third.", "Heading3"),
        paragraph("Detail.", "Heading6"),
        hyperlink("Up", anchor="_A"),
    ]
    write_docx(source, body)
    _pipeline.convert_docx(source, tmp_path / "guide.md")
    assert (tmp_path / "guide.md").read_text(encoding="utf-8") == (
        "Preamble\n\n# First.\n\n[Deeper](#third)\n\n### Third.\n\n###### Detail.\n\n[Up](#first)\n"
    )


def test_duplicate_qualification_is_opt_in(convert: Converter) -> None:
    result, stats = convert(
        [
            bookmark("_A", "Same.", "Heading3"),
            bookmark("_B", "Same.", "Heading3"),
            hyperlink("First", anchor="_A"),
            hyperlink("Second", anchor="_B"),
        ],
        qualify=True,
    )
    assert "### Same. - occurrence 1" in result
    assert "### Same. - occurrence 2" in result
    assert "<a " not in result
    assert "[First](#same---occurrence-1)" in result
    assert "[Second](#same---occurrence-2)" in result
    assert stats["qualified_headings"] == 2


def test_generated_toc_results_are_retained(convert: Converter) -> None:
    index = ET.Element(W + "p")
    field = ET.SubElement(index, W + "fldSimple", {W + "instr": 'TOC \\o "1-3" \\h'})
    field.append(_ooxml.word_run("Cached contents entry"))
    result, _stats = convert(
        [
            paragraph("Contents", "Heading1"),
            index,
            paragraph("Body", "Heading1"),
        ]
    )
    assert "# Contents\n\nCached contents entry\n" in result


def test_complex_toc_field_results_and_blank_rows_survive(convert: Converter, pandoc: str) -> None:
    start = ET.Element(W + "p")
    run = ET.SubElement(start, W + "r")
    ET.SubElement(run, W + "fldChar", {W + "fldCharType": "begin"})
    code_run = ET.SubElement(start, W + "r")
    ET.SubElement(code_run, W + "instrText").text = ' TOC \\o "1-3" \\h '
    end_run = ET.SubElement(start, W + "r")
    ET.SubElement(end_run, W + "fldChar", {W + "fldCharType": "separate"})
    end = ET.Element(W + "p")
    ET.SubElement(ET.SubElement(end, W + "r"), W + "fldChar", {W + "fldCharType": "end"})
    result, _stats = convert(
        [
            paragraph("Contents", "Heading1"),
            start,
            paragraph("Cached field entry"),
            end,
            table(row(cell("Name"), cell("Value")), row(cell(""), cell(""))),
        ]
    )
    assert "Cached field entry" in result
    # A template's blank row to fill in stays.
    assert len(list(_reference.pandoc_html(result, pandoc).iter("tr"))) == 2


@pytest.mark.parametrize(
    "simple", [pytest.param(False, id="complex-fields"), pytest.param(True, id="simple-fields")]
)
def test_toc_page_reference_fields_are_dropped_from_their_links(
    simple: bool, convert: Converter, pandoc: str
) -> None:
    entries: list[ET.Element] = []
    for name, title, page in (("_One", "First ", "1"), ("_Two", "Second ", "2")):
        entry = hyperlink(title, anchor=name)
        link = entry.find(W + "hyperlink")
        assert link is not None
        link.extend(page_reference(name, page, simple=simple))
        entries.append(entry)
    result, report, _warnings = convert.reported(
        [
            paragraph("Contents.", "Heading1"),
            *entries,
            bookmark("_One", "First.", "Heading1"),
            bookmark("_Two", "Second.", "Heading3"),
        ]
    )

    parsed = _reference.pandoc_html(result, pandoc)
    assert [(node.get("href"), "".join(node.itertext())) for node in parsed.iter("a")] == [
        ("#first", "First"),
        ("#second", "Second"),
    ]
    assert report.records["fields"].applied["table-of-contents page number(s) dropped"] == 2
    assert "## Second.\n" in result


def test_word_table_of_contents_keeps_entry_numbers_and_links_without_pages(
    convert: Converter,
) -> None:
    result, report, _warnings = convert.reported(
        [
            paragraph("Contents"),
            toc_entry("_Toc1", "1", "Introduction", "3", begin=True),
            toc_entry("_Toc2", "2", "Setup", "5", end=True),
            bookmark("_Toc1", "Introduction", "Heading1"),
            paragraph("Text."),
            bookmark("_Toc2", "Setup", "Heading1"),
            paragraph("Steps."),
        ]
    )

    assert "[1 Introduction](#introduction)\n\n[2 Setup](#setup)\n" in result
    assert report.status("links") == "applied"
    assert report.status("checks") == "applied"
    assert not report.records["checks"].skipped


def test_literal_word_placeholders_entities_and_tables_keep_their_text(
    convert: Converter, pandoc: str
) -> None:
    split = paragraph("<sp", bold=True)
    split.append(_ooxml.word_run("eeds>"))
    result, _stats = convert(
        [
            paragraph("<Mode> &copy;.", "Heading3"),
            paragraph("Choose <speeds> &copy;."),
            paragraph("> Literal boundary"),
            split,
            hyperlink("<destination> &copy;", anchor="_Target"),
            bookmark("_Target", "Target"),
            table(
                row(cell("Header"), header=True),
                row(cell("<width> &copy;")),
                columns=1,
            ),
            table(row(cell("<height> &copy;", colspan=2))),
        ]
    )

    parsed = _reference.pandoc_html(result, pandoc)
    visible = "".join(parsed.itertext())
    for literal in (
        "<Mode> &copy;",
        "Choose <speeds> &copy;.",
        "> Literal boundary",
        "<speeds>",
        "<destination> &copy;",
        "<width> &copy;",
        "<height> &copy;",
    ):
        assert literal in visible
    assert not list(parsed.iter("speeds"))
    assert not list(parsed.iter("blockquote"))
    assert _validation.collect_references(parsed).links == ["#mode-copy"]
    assert "".join(next(parsed.iter("h3")).itertext()) == "<Mode> &copy;."


def test_typed_tildes_are_escaped_where_github_would_strike_text_between_them(
    convert: Converter,
) -> None:
    run = _ooxml.word_run
    result, _stats = convert(
        [
            paragraph("Set ~mode~", "Heading1"),
            paragraph("Use ~~old~~ here."),
            paragraph_of(formatted(run("Range:"), "u", "single"), run(" 1~5 or 6~10")),
            paragraph_of(formatted(run("old ~5 ms"), "strike"), run(" new")),
            paragraph_of(formatted(run("~5 ms"), "strike"), run(" new")),
            paragraph("Takes ~5 ms (~10 ms on battery)."),
            paragraph_of(
                formatted(run("Note:"), "b"), run(" see https://example.test/~user for more.")
            ),
            table(
                row(cell("From"), cell("To"), header=True),
                row(cell("~5"), cell("6~")),
                row(cell("a~b~c"), cell("~~old~~")),
                columns=2,
            ),
        ]
    )
    assert result == (
        "# Set \\~mode\\~\n\n"
        "Use \\~\\~old\\~\\~ here.\n\n"
        "<u>Range:</u> 1\\~5 or 6\\~10\n\n"
        "~~old \\~5 ms~~ new\n\n"
        "~~\\~5 ms~~ new\n\n"
        "Takes ~5 ms (~10 ms on battery).\n\n"
        "**Note:** see <https://example.test/~user> for more.\n\n"
        "| From | To |\n| --- | --- |\n| ~5 | 6~ |\n| a\\~b\\~c | \\~\\~old\\~\\~ |\n"
    )


def test_urls_as_link_text_stay_one_link(convert: Converter, pandoc: str) -> None:
    # GFM's bare-URL autolinks would nest a link in the link text and break the outer one.
    url = "https://example.test/a_b_c?x=1&y=2"
    result, report, _warnings = convert.reported(
        [
            hyperlink(url, relation="site"),
            hyperlink("www.example.test/a_b", relation="www"),
            paragraph("See https://example.test/plain_path for details."),
        ],
        relations=(
            ("site", "hyperlink", url, "External"),
            ("www", "hyperlink", "https://www.example.test/a_b", "External"),
        ),
    )
    assert "[[" not in result
    # Link text and autolinks keep underscores without protected backslashes.
    assert _reference.BACKSLASH_REFERENCE not in result
    links = [
        (node.get("href"), "".join(node.itertext()))
        for node in _reference.pandoc_html(result, pandoc).iter("a")
    ]
    assert links == [
        (url, url),
        ("https://www.example.test/a_b", "www.example.test/a_b"),
        # A bare URL in prose becomes an autolink of its own.
        ("https://example.test/plain_path", "https://example.test/plain_path"),
    ]
    assert "See <https://example.test/plain_path> for details." in result
    assert report.status("checks") == "applied"
    assert not report.records["checks"].skipped


def test_hyperlink_field_preserves_destination_label_and_screen_tip(convert: Converter) -> None:
    content = ET.Element(W + "p")
    field = ET.SubElement(
        content,
        W + "fldSimple",
        {
            W + "instr": ' HYPERLINK "https://example.test/item" \\o "Say \\"hi\\"" ',
        },
    )
    field.append(_ooxml.word_run("Source label"))
    result, _stats = convert([content])
    assert result == '[Source label](https://example.test/item "Say \\"hi\\"")\n'


def test_complex_hyperlink_field_and_tooltip_preserve_link(convert: Converter) -> None:
    content = ET.Element(W + "p")
    for kind in ("begin", "instruction", "separate", "text", "end"):
        run = ET.SubElement(content, W + "r")
        if kind == "instruction":
            ET.SubElement(
                run, W + "instrText"
            ).text = ' HYPERLINK "https://example.test/a" \\o "Tip" '
        elif kind == "text":
            ET.SubElement(run, W + "t").text = "Cached label"
        else:
            ET.SubElement(run, W + "fldChar", {W + "fldCharType": kind})
    result, _stats = convert([content])
    assert result == '[Cached label](https://example.test/a "Tip")\n'


@pytest.mark.parametrize(
    ("instruction", "shown"),
    [
        pytest.param(' HYPERLINK "" ', "Label", id="empty-address"),
        pytest.param(
            ' HYPERLINK "" \\l "_Part" ', "[Label](#part)", id="empty-address-and-a-bookmark"
        ),
        pytest.param(
            ' HYPERLINK "https://example.test/a" \\l "" ',
            "[Label](https://example.test/a)",
            id="an-address-and-an-empty-bookmark",
        ),
    ],
)
def test_an_empty_argument_of_a_hyperlink_field_names_no_target(
    instruction: str, shown: str, convert: Converter
) -> None:
    content = paragraph_of(_ooxml.word_run("See "), *field(instruction, "Label"))
    result, _report, warnings = convert.reported([bookmark("_Part", "Part", "Heading1"), content])
    assert result == f"# Part\n\nSee {shown}\n"
    assert warnings == ""


def test_an_empty_hyperlink_field_in_a_note_keeps_its_text(convert: Converter) -> None:
    noted = paragraph("Text")
    ET.SubElement(ET.SubElement(noted, W + "r"), W + "footnoteReference", {W + "id": "1"})
    notes = ET.Element(W + "footnotes")
    ET.SubElement(notes, W + "footnote", {W + "id": "1"}).append(
        paragraph_of(_ooxml.word_run("See "), *field(' HYPERLINK "" ', "Label"))
    )
    result, _report, warnings = convert.reported(
        [noted],
        relations=(("notes", "footnotes", "footnotes.xml", "Internal"),),
        extras={"word/footnotes.xml": _ooxml.word_xml_bytes(notes)},
    )
    assert result == "Text[^1]\n\n[^1]: See Label\n"
    assert warnings == ""


@pytest.mark.parametrize(
    "bold", [pytest.param(False, id="plain"), pytest.param(True, id="bold-tab-and-images")]
)
def test_field_boundary_run_content_survives_real_conversion(
    bold: bool, convert: Converter, pandoc: str
) -> None:
    content = boundary_hyperlink_field()
    if bold:
        for run in (content[0], content[-1]):
            properties = ET.Element(W + "rPr")
            ET.SubElement(properties, W + "b")
            run.insert(0, properties)
        content[0].insert(2, ET.Element(W + "tab"))
        for run in (content[0], content[-1]):
            drawing = image().find(f"./{W}r/{W}drawing")
            assert drawing is not None
            run.insert(2, drawing)
    result, _stats = convert(
        [content],
        relations=(("image", "image", "media/image.png", "Internal"),),
        media={"image.png": PNG},
    )
    parsed = _reference.pandoc_html(result, pandoc)
    visible = "".join(parsed.itertext())
    assert "Before" in visible
    assert "Cached label" in visible
    assert "After" in visible
    assert _validation.collect_references(parsed).links == ["https://example.test/plain"]
    if bold:
        strong = ["".join(node.itertext()) for node in parsed.iter("strong")]
        assert any("Before" in text for text in strong)
        assert any("After" in text for text in strong)
        assert len(_validation.collect_references(parsed).images) == 2


@pytest.mark.parametrize("kind", ["complex", "simple"])
def test_hyperlink_url_containing_toc_is_not_a_toc_field(
    kind: str, convert: Converter, pandoc: str
) -> None:
    target = "https://example.test/TOC"
    instruction = f' HYPERLINK "{target}" '
    if kind == "complex":
        content = boundary_hyperlink_field()
        code = content.find(f".//{W}instrText")
        assert code is not None
        code.text = instruction
    else:
        content = ET.Element(W + "p")
        field = ET.SubElement(content, W + "fldSimple", {W + "instr": instruction})
        field.append(_ooxml.word_run("Cached label"))
    result, _stats = convert([content])
    assert _validation.collect_references(_reference.pandoc_html(result, pandoc)).links == [target]


def test_custom_style_outline_level_is_preserved(convert: Converter) -> None:
    source = paragraph("Custom heading.")
    properties = ET.Element(W + "pPr")
    ET.SubElement(properties, W + "outlineLvl", {W + "val": "4"})
    source.insert(0, properties)
    result, _stats = convert([source])
    assert "##### Custom heading.\n" in result


def test_an_encrypted_or_word_97_document_is_refused_before_conversion(
    source: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Both are OLE compound files rather than ZIP packages.
    source.write_bytes(bytes.fromhex("d0cf11e0a1b11ae1") + b"EncryptedPackage")
    run = mock.Mock()
    monkeypatch.setattr(_reference, "run_command", run)
    with pytest.raises(
        _models.PackageError,
        match=r"it is encrypted, or in the Word 97-2003 format; "
        r"convert an unencrypted \.docx copy$",
    ):
        _pipeline.convert_docx(source)
    run.assert_not_called()


def test_a_damaged_package_is_refused_with_the_reason(source: Path) -> None:
    source.write_bytes(b"PK not a zip")
    with pytest.raises(
        _models.PackageError, match=r"^Cannot read DOCX package .+: File is not a zip file$"
    ):
        _pipeline.convert_docx(source)


def test_a_part_whose_lzma_data_is_damaged_is_refused_with_its_name(source: Path) -> None:
    write_docx(source, [paragraph("Text")])
    damage(source, "word/document.xml", zipfile.ZIP_LZMA)
    with pytest.raises(
        _models.PackageError, match=r"^Cannot read DOCX package .+: word/document\.xml: .+$"
    ):
        _pipeline.convert_docx(source)


@pytest.mark.parametrize(
    "name",
    [
        pytest.param("D:/image.png", id="drive"),
        pytest.param("image.png:hidden", id="stream"),
        pytest.param("NUL", id="device"),
        pytest.param("con.png", id="device-with-extension"),
        pytest.param("image.png.", id="trailing-dot"),
    ],
)
def test_a_part_name_that_windows_would_write_elsewhere_is_refused(source: Path, name: str) -> None:
    write_docx(
        source,
        [image()],
        relations=(("image", "image", f"media/{name}", "Internal"),),
        media={name: PNG},
    )
    with pytest.raises(
        _models.PackageError, match=rf"^Unsafe DOCX package member: 'word/media/{name}'$"
    ):
        _pipeline.convert_docx(source)
    assert not source.with_suffix(".md").exists()


def _rename_parts(source: Path, names: dict[str, str]) -> None:
    """Rename parts of the Word document *source*, by name, with their relationships. The
    document's and the package's own relationships follow, as absolute targets."""
    with zipfile.ZipFile(source) as archive:
        parts = {name: archive.read(name) for name in archive.namelist()}
    for part in ("_rels/.rels", "word/_rels/document.xml.rels"):
        for old, new in names.items():
            for target in (old, old.removeprefix("word/")):
                parts[part] = parts[part].replace(
                    f'Target="{target}"'.encode(), f'Target="/{new}"'.encode()
                )
    names = names | {
        _models.relationships_part_of(old): _models.relationships_part_of(new)
        for old, new in names.items()
    }
    with zipfile.ZipFile(source, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, data in parts.items():
            archive.writestr(names.get(name, name), data)


@pytest.mark.parametrize(
    ("names", "picture", "note"),
    [
        pytest.param({}, "image.png", "note.png", id="standard"),
        pytest.param(
            {
                f"word/{name}.xml": f"word/{name}2.xml"
                for name in ("document", "styles", "numbering", "footnotes", "endnotes")
            },
            "image.png",
            "note.png",
            id="other-names",
        ),
        pytest.param(
            {
                "word/styles.xml": "styles.xml",
                "word/numbering.xml": "word/lists/numbering.xml",
                "word/footnotes.xml": "notes/footnotes.xml",
                "word/endnotes.xml": "notes/endnotes.xml",
                "word/media/note.png": "notes/media/note.png",
            },
            "image.png",
            "notes/media/note.png",
            id="other-folders",
        ),
        pytest.param(
            {
                "word/document.xml": "doc/document.xml",
                "word/media/image.png": "doc/media/image.png",
            },
            "doc/media/image.png",
            "note.png",
            id="document-in-another-folder",
        ),
    ],
)
def test_the_parts_of_a_document_are_found_by_its_relationships(
    names: dict[str, str], picture: str, note: str, source: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    ended = paragraph("Ended")
    ET.SubElement(ET.SubElement(ended, W + "r"), W + "endnoteReference", {W + "id": "1"})
    footnotes = ET.Element(W + "footnotes")
    ET.SubElement(footnotes, W + "footnote", {W + "id": "1"}).append(image("picture", alt="Note"))
    endnotes = ET.Element(W + "endnotes")
    ET.SubElement(endnotes, W + "endnote", {W + "id": "1"}).append(paragraph("Last"))
    pictures = ET.Element(_ooxml.PACKAGE_REL + "Relationships")
    ET.SubElement(
        pictures,
        _ooxml.PACKAGE_REL + "Relationship",
        {"Id": "picture", "Type": R[1:-1] + "/image", "Target": "media/note.png"},
    )
    write_docx(
        source,
        [
            paragraph("Overview", "Heading1"),
            numbered("Item"),
            _noted(paragraph("Noted"), 1),
            ended,
            image(),
            hyperlink("Site", relation="site"),
        ],
        relations=(
            *(
                (kind, kind, f"{kind}.xml", "Internal")
                for kind in ("styles", "numbering", "footnotes", "endnotes")
            ),
            ("image", "image", "media/image.png", "Internal"),
            ("site", "hyperlink", "https://example.test/", "External"),
        ),
        media={"image.png": PNG, "note.png": PNG + b"note"},
        extras={
            "word/numbering.xml": numbering_xml(),
            "word/footnotes.xml": _ooxml.word_xml_bytes(footnotes),
            "word/_rels/footnotes.xml.rels": _ooxml.word_xml_bytes(pictures),
            "word/endnotes.xml": _ooxml.word_xml_bytes(endnotes),
        },
    )
    _rename_parts(source, names)
    _pipeline.convert_docx(source)
    folder = ".images/Synthetic%20Guide"
    assert source.with_suffix(".md").read_text(encoding="utf-8") == (
        "# Overview\n\n7. Item\n\nNoted[^1]\n\nEnded[^2]\n\n"
        f"![Diagram]({folder}/{picture})\n\n[Site](https://example.test/)\n\n"
        f"[^1]: ![Note]({folder}/{note})\n\n[^2]: Last\n"
    )
    assert "warning" not in capsys.readouterr().err


def test_a_part_that_the_relationships_do_not_name_is_not_read(source: Path) -> None:
    unused = _footnotes("Unused")
    write_docx(
        source,
        [_noted(paragraph("Text"), 1)],
        relations=(("notes", "footnotes", "footnotes2.xml", "Internal"),),
        extras={"word/footnotes2.xml": _footnotes("Shown")["word/footnotes.xml"], **unused},
    )
    _pipeline.convert_docx(source)
    assert source.with_suffix(".md").read_text(encoding="utf-8") == "Text[^1]\n\n[^1]: Shown\n"


def test_a_package_that_expands_too_far_is_rejected_before_it_is_read(
    source: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_docx(source, [paragraph("Text")])
    expanded = sum(entry.file_size for entry in zipfile.ZipFile(source).infolist())
    monkeypatch.setattr(packages, "MAX_EXPANDED_SIZE", expanded - 1)
    read = mock.Mock(side_effect=AssertionError("a package member was read"))
    monkeypatch.setattr(zipfile.ZipFile, "open", read)
    with pytest.raises(_models.PackageError, match=r"^DOCX package expands to .* MiB, more than"):
        _pipeline.convert_docx(source)
    read.assert_not_called()
    assert not source.with_suffix(".md").exists()


def write_nested(source: Path, depth: int) -> None:
    """Write a Word document whose text is *depth* elements deep, in a run that smart tags
    wrap. The XML is written as text, since ElementTree writes elements recursively."""
    write_docx(source, [paragraph("Deep")])
    with zipfile.ZipFile(source) as archive:
        parts = {entry.filename: archive.read(entry) for entry in archive.infolist()}
    # The document, its body and the paragraph hold the tags, and the run holds the text.
    tags = depth - 5
    parts["word/document.xml"] = (
        parts["word/document.xml"]
        .replace(b"<w:r>", b'<w:smartTag w:element="place">' * tags + b"<w:r>")
        .replace(b"</w:r>", b"</w:r>" + b"</w:smartTag>" * tags)
    )
    with zipfile.ZipFile(source, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, data in parts.items():
            archive.writestr(name, data)


@pytest.mark.parametrize(
    "depth",
    [pytest.param(_ooxml.MAX_DEPTH + 1, id="over-the-limit"), pytest.param(5_000, id="far-over")],
)
def test_a_document_nested_too_deeply_to_convert_is_refused(source: Path, depth: int) -> None:
    write_nested(source, depth)
    with pytest.raises(
        _models.PackageError,
        match=rf"^Cannot read DOCX package .+: word/document\.xml nests elements more than "
        rf"{_ooxml.MAX_DEPTH} deep$",
    ):
        _pipeline.convert_docx(source)


def test_a_document_nested_as_deeply_as_the_limit_allows_converts(source: Path) -> None:
    write_nested(source, _ooxml.MAX_DEPTH)
    _pipeline.convert_docx(source)
    assert source.with_suffix(".md").read_text(encoding="utf-8") == "Deep\n"


def test_numbering_nested_too_deeply_to_read_is_reported(convert: Converter) -> None:
    # A list that takes its levels from a list style makes the conversion write the part again.
    numbering = numbering_xml("bullet", 1, style_link="Bullets").replace(
        b"</w:numbering>", b"<w:x>" * 5_000 + b"</w:x>" * 5_000 + b"</w:numbering>"
    )
    _result, report, _warnings = convert.reported(
        [numbered("Alpha", number="2")],
        styles=(word_style("Bullets", "numbering", number="1"),),
        extras={"word/numbering.xml": numbering},
    )
    assert report.records["lists"].failure == (
        "Cannot read Word numbering: word/numbering.xml nests elements more than "
        f"{_ooxml.MAX_DEPTH} deep"
    )


def test_word_editing_protection_and_classification_metadata_remain_in_bundle(
    source: Path, tmp_path: Path
) -> None:
    protection = (
        b'<w:settings xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        b'<w:documentProtection w:edit="readOnly" w:enforcement="1"/></w:settings>'
    )
    # A made-up sensitivity label, which Office keeps among the custom properties.
    label = (
        b"<Properties"
        b' xmlns="http://schemas.openxmlformats.org/officeDocument/2006/custom-properties"'
        b' xmlns:vt="http://schemas.openxmlformats.org/officeDocument/2006/docPropsVTypes">'
        b'<property fmtid="{D5CDD505-2E9C-101B-9397-08002B2CF9AE}" pid="2"'
        b' name="MSIP_Label_00000000-0000-0000-0000-000000000000_Enabled">'
        b"<vt:lpwstr>true</vt:lpwstr></property></Properties>"
    )
    write_docx(
        source,
        [paragraph("Protected source")],
        extras={"word/settings.xml": protection, "docProps/custom.xml": label},
    )
    diagnostics = tmp_path / "diagnostics"
    _pipeline.convert_docx(source, keep_intermediates=diagnostics)
    with zipfile.ZipFile(diagnostics / "prepared.docx") as archive:
        assert archive.read("word/settings.xml") == protection
        assert archive.read("docProps/custom.xml") == label


def test_one_level_lists_in_table_cells_become_lines(convert: Converter) -> None:
    result, report, warnings = convert.reported(
        [
            table(
                row(cell("Name"), cell("Steps"), header=True),
                row(cell("A"), cell(numbered("first"), numbered("second"))),
                row(cell("B"), cell(numbered("bullet", number="2"))),
                row(cell("C"), cell("1. typed", numbered("listed"))),
                columns=2,
            )
        ],
        extras={"word/numbering.xml": numbering_xml("decimal", 1, second="bullet")},
    )
    assert "| A | 1. first<br>2. second |" in result
    assert "| B | • bullet |" in result
    assert "| C | 1. typed<br>3. listed |" in result
    assert "<table" not in result
    assert "remains HTML" not in warnings
    # The final-table check expects the markers before Word's list items only.
    assert report.status("checks") == "applied"


def test_indented_and_unnumbered_cell_paragraphs_become_lines(convert: Converter) -> None:
    indented = paragraph("Indented note")
    properties = ET.Element(W + "pPr")
    ET.SubElement(properties, W + "ind", {W + "left": "720"})
    indented.insert(0, properties)
    # Word turns off one paragraph's number with numId 0; Pandoc makes it a further
    # paragraph of the item above.
    unnumbered = numbered("more about first")
    numbering = unnumbered.find(f"./{W}pPr/{W}numPr/{W}numId")
    assert numbering is not None
    numbering.set(W + "val", "0")
    result, report, warnings = convert.reported(
        [
            table(
                row(cell("Name"), cell("Notes"), header=True),
                row(cell("A"), cell(paragraph("Lead"), indented)),
                row(cell("B"), cell(numbered("first"), unnumbered, numbered("second"))),
                columns=2,
            )
        ],
        extras={"word/numbering.xml": numbering_xml("decimal", 1)},
    )
    assert "| A | Lead<br>Indented note |" in result
    assert "| B | 1. first<br>more about first<br>2. second |" in result
    assert "<table" not in result
    assert "remains HTML" not in warnings
    assert report.status("checks") == "applied"


def test_sub_sup_mark_and_u_keep_tables_and_links_markdown(convert: Converter) -> None:
    def run(text: str, name: str = "", value: str = "") -> ET.Element:
        node = _ooxml.word_run(text)
        if name:
            properties = ET.Element(W + "rPr")
            ET.SubElement(properties, W + name, {W + "val": value})
            node.insert(0, properties)
        return node

    def runs(*nodes: ET.Element) -> ET.Element:
        node = ET.Element(W + "p")
        node.extend(nodes)
        return node

    link = ET.Element(W + "p")
    ET.SubElement(link, W + "hyperlink", {R + "id": "site"}).append(run("Spec.pptx", "u", "single"))
    result, report, warnings = convert.reported(
        [
            table(
                row(cell("Value"), cell("Notes"), header=True),
                row(
                    cell(runs(run("x"), run("2", "vertAlign", "superscript"))),
                    cell(
                        runs(
                            run("H"),
                            run("2", "vertAlign", "subscript"),
                            run("O, "),
                            run("new", "highlight", "yellow"),
                            run(" and "),
                            run("a|b *c*", "u", "single"),
                        )
                    ),
                ),
                columns=2,
            ),
            link,
        ],
        relations=(("site", "hyperlink", "https://example.test/Spec.pptx", "External"),),
    )
    assert r"| x<sup>2</sup> | H<sub>2</sub>O, <mark>new</mark> and <u>a\|b \*c\*</u> |" in result
    # Links show as underlined, so their text drops Word's underline.
    assert "[Spec.pptx](https://example.test/Spec.pptx)" in result
    assert "<table" not in result
    assert "<a href" not in result
    assert "remains HTML" not in warnings
    assert report.status("checks") == "applied"


def ruby(base: str, guide: str, text: Callable[[str], ET.Element] = _ooxml.word_run) -> ET.Element:
    """A run with a phonetic guide above *base*."""
    result = ET.Element(W + "r")
    container = ET.SubElement(result, W + "ruby")
    ET.SubElement(container, W + "rubyPr")
    ET.SubElement(container, W + "rt").append(text(guide))
    ET.SubElement(container, W + "rubyBase").append(text(base))
    return result


def test_a_document_for_azure_devops_wiki_has_its_phonetic_guides_in_parentheses(
    source: Path,
) -> None:
    heading = paragraph_of(ruby("漢字", "かんじ"), style="Heading1")
    write_docx(source, [heading, table(row(cell(paragraph_of(ruby("字", "じ"))), cell("ji")))])
    _pipeline.convert_docx(source, target="azure-devops")
    assert source.with_suffix(".md").read_text(encoding="utf-8") == (
        "# 漢字(かんじ)\n\n| 字(じ) | ji |\n| --- | --- |\n"
    )


def test_bidirectional_text_and_phonetic_guides_keep_their_text(convert: Converter) -> None:
    directions = paragraph("Start ")
    for tag in ("dir", "bdo"):
        ET.SubElement(directions, W + tag, {W + "val": "ltr"}).append(_ooxml.word_run(f"in {tag} "))
    directions.append(_ooxml.word_run("end."))
    code = paragraph_of(code_run("a"), _ooxml.word_run(" "))
    ET.SubElement(code, W + "dir", {W + "val": "ltr"}).append(code_run("b"))
    code.append(_ooxml.word_run(" c"))
    result, _report, warnings = convert.reported(
        [
            directions,
            code,
            paragraph_of(
                _ooxml.word_run("Read "), ruby("漢字", "かんじ"), _ooxml.word_run(" aloud.")
            ),
            paragraph_of(code_run("x = "), ruby("字", "じ", code_run), code_run(";")),
            table(
                row(cell("Term"), cell("Reading"), header=True),
                row(cell(paragraph_of(ruby("字", "じ"))), cell("ji")),
            ),
        ]
    )
    assert result == (
        "Start in dir in bdo end.\n\n"
        "`a` `b` c\n\n"
        "Read <ruby>漢字<rp>(</rp><rt>かんじ</rt><rp>)</rp></ruby> aloud.\n\n"
        "```text\nx = 字(じ);\n```\n\n"
        "| Term | Reading |\n| --- | --- |\n"
        "| <ruby>字<rp>(</rp><rt>じ</rt><rp>)</rp></ruby> | ji |\n"
    )
    assert warnings == ""


def test_a_document_imported_into_the_document_is_reported(convert: Converter) -> None:
    result, report, warnings = convert.reported(
        [paragraph("Before"), ET.Element(W + "altChunk", {R + "id": "chunk"}), paragraph("After")],
        relations=(("chunk", "aFChunk", "chunk.htm", "Internal"),),
        extras={"word/chunk.htm": b"<html><body><p>Imported</p></body></html>"},
    )
    assert result == "Before\n\nAfter\n"
    assert (
        "docx-to-md: warning: Word imported document (altChunk) after paragraph 1: not "
        "converted; omitted; save the document in Word"
    ) in warnings
    assert report.kinds[_document.IMPORTED_DOCUMENT] == 1
    assert report.sections[_document.IMPORTED_DOCUMENT] == "word"


def test_brackets_stay_escaped_only_where_they_could_be_read_differently(
    convert: Converter,
) -> None:
    result, report, _warnings = convert.reported(
        [
            paragraph("Bits [3:0] of ctrl[7]; the text [a](b) is not a link."),
            numbered("[1:0]: low bits"),
            table(
                row(cell("Field"), cell("Bits"), header=True),
                row(cell("mode[1:0]"), cell("7) seven")),
                columns=2,
            ),
        ],
        extras={"word/numbering.xml": numbering_xml("decimal", 1)},
    )
    assert r"Bits [3:0] of ctrl[7]; the text \[a\](b) is not a link." in result
    assert r"1. \[1:0\]: low bits" in result
    assert "| mode[1:0] | 7) seven |" in result
    assert report.records["cleanup"].applied["unneeded escape(s) removed"] == 7


def test_pipes_on_lines_side_by_side_stay_escaped(convert: Converter) -> None:
    modes = paragraph("Mode: on | off")
    ET.SubElement(ET.SubElement(modes, W + "r"), W + "br")
    modes.append(_ooxml.word_run("Speed: low | high"))
    result, _stats = convert([modes, paragraph("Choose on | off.")])
    assert result == "Mode: on \\| off\\\nSpeed: low \\| high\n\nChoose on | off.\n"


def test_list_items_without_text_are_omitted_keeping_word_numbers(convert: Converter) -> None:
    result, report, _warnings = convert.reported(
        [
            numbered(""),
            numbered("a"),
            numbered(""),
            numbered("b"),
            numbered(""),
            paragraph("Gap"),
            numbered("x", number="2"),
            numbered("", number="2"),
            numbered("y", number="2"),
        ],
        extras={"word/numbering.xml": numbering_xml("decimal", 1, second="bullet")},
    )
    # Word numbers the empty first item 1, so the list starts at 2; the empty item
    # between two others keeps its place so that "b" stays 4.
    assert re.search(r"(?m)^2\. a$", result)
    assert re.search(r"(?m)^3\.$", result)
    assert re.search(r"(?m)^4\. b$", result)
    assert not re.search(r"(?m)^(1|5)\.", result)
    assert re.search(r"(?m)^- x$", result)
    assert re.search(r"(?m)^- y$", result)
    assert not re.search(r"(?m)^-$", result)
    assert report.records["lists"].applied["empty Word list item(s) omitted"] == 3


def test_deleted_list_items_and_tables_are_not_written(convert: Converter) -> None:
    # Track Changes deletions: a list item's text and paragraph mark, and a table's rows.
    item = numbered("")
    run, properties = item.find(W + "r"), item.find(W + "pPr")
    assert run is not None
    assert properties is not None
    item.remove(run)
    ET.SubElement(ET.SubElement(properties, W + "rPr"), W + "del", {W + "id": "1"})
    deleted = ET.SubElement(ET.SubElement(item, W + "del", {W + "id": "2"}), W + "r")
    ET.SubElement(deleted, W + "delText").text = "Removed item"
    rows = []
    for text in ("Removed cell", "Removed too"):
        deleted = row(cell(text))
        properties = ET.Element(W + "trPr")
        ET.SubElement(properties, W + "del", {W + "id": "3"})
        deleted.insert(0, properties)
        rows.append(deleted)
    result, _stats = convert(
        [
            paragraph("Intro"),
            table(*rows, columns=1),
            numbered("one"),
            item,
            numbered("two"),
        ],
        extras={"word/numbering.xml": numbering_xml("decimal", 1)},
    )
    assert "<table" not in result
    assert "Removed" not in result
    assert "1. one\n2. two" in result


def test_strict_open_xml_converts_as_the_transitional_form_does(
    convert: Converter, source: Path
) -> None:
    # Word can save in Strict Office Open XML, which names the same parts in other namespaces.
    body = [
        paragraph("Title", "Heading1"),
        numbered("Step"),
        hyperlink("Site", relation="site"),
        image(),
        table(row(cell("a"), cell("b")), row(cell("1"), cell("2"))),
    ]
    relations: Relations = (
        ("site", "hyperlink", "https://example.test/", "External"),
        ("image", "image", "media/image.png", "Internal"),
    )
    media = {"image.png": PNG}
    extras = {"word/numbering.xml": numbering_xml()}
    transitional, _stats = convert(body, relations=relations, media=media, extras=extras)
    write_docx(source, body, relations=relations, media=media, extras=extras)
    with zipfile.ZipFile(source) as archive:
        parts = {entry.filename: archive.read(entry) for entry in archive.infolist()}
    with zipfile.ZipFile(source, "w") as archive:
        for name, data in parts.items():
            archive.writestr(
                name,
                re.sub(
                    rb"http://schemas\.openxmlformats\.org/"
                    rb"(wordprocessingml|drawingml|officeDocument)/2006/",
                    rb"http://purl.oclc.org/ooxml/\1/",
                    data,
                ),
            )
    with zipfile.ZipFile(source) as archive:
        assert b"http://purl.oclc.org/ooxml/wordprocessingml/main" in archive.read(
            "word/document.xml"
        )
    _pipeline.convert_docx(source, replace_generated=True)
    assert source.with_suffix(".md").read_text(encoding="utf-8") == transitional


def test_a_transitional_document_keeps_the_strict_namespaces_that_it_names(
    convert: Converter,
) -> None:
    result, _stats = convert(
        [
            paragraph("Elements are in http://purl.oclc.org/ooxml/wordprocessingml/main."),
            hyperlink("Drawings", relation="site"),
        ],
        relations=(("site", "hyperlink", "http://purl.oclc.org/ooxml/drawingml/main", "External"),),
    )
    assert result == (
        "Elements are in <http://purl.oclc.org/ooxml/wordprocessingml/main>.\n\n"
        "[Drawings](http://purl.oclc.org/ooxml/drawingml/main)\n"
    )


def test_a_readable_bzip2_part_is_prepared_for_pandoc(source: Path, tmp_path: Path) -> None:
    original = tmp_path / "original.docx"
    write_docx(original, [paragraph("Package contents")])
    with zipfile.ZipFile(original) as before, zipfile.ZipFile(source, "w") as after:
        for entry in before.infolist():
            method = (
                zipfile.ZIP_BZIP2 if entry.filename == "word/document.xml" else entry.compress_type
            )
            after.writestr(entry.filename, before.read(entry), method)

    work = tmp_path / "prepared"
    _pipeline.convert_docx(source, keep_intermediates=work)
    assert source.with_suffix(".md").read_text(encoding="utf-8") == "Package contents\n"
    with zipfile.ZipFile(work / "prepared.docx") as archive:
        assert archive.getinfo("word/document.xml").compress_type == zipfile.ZIP_DEFLATED
    with zipfile.ZipFile(source) as archive:
        assert archive.getinfo("word/document.xml").compress_type == zipfile.ZIP_BZIP2


def test_accepted_view_and_package_metadata_are_consistent(source: Path, tmp_path: Path) -> None:
    content = ET.Element(W + "p")
    insertion = ET.SubElement(content, W + "ins")
    insertion.append(_ooxml.word_run("Accepted text"))
    deletion = ET.SubElement(content, W + "del")
    deletion.append(_ooxml.word_run("Deleted text"))
    custom = b"<Properties><Category>Example</Category></Properties>"
    write_docx(source, [content], extras={"docProps/custom.xml": custom})
    original = source.read_bytes()
    diagnostics = tmp_path / "debug"
    _pipeline.convert_docx(source, keep_intermediates=diagnostics)
    result = source.with_suffix(".md").read_text(encoding="utf-8")
    assert "Accepted text" in result
    assert "Deleted text" not in result
    assert source.read_bytes() == original
    with zipfile.ZipFile(diagnostics / "prepared.docx") as archive:
        assert archive.read("docProps/custom.xml") == custom


def test_source_local_hyperlink_is_rebased_and_validated(
    convert: Converter, tmp_path: Path
) -> None:
    asset = tmp_path / "Other File.txt"
    asset.write_text("retained local target", encoding="utf-8")
    output = tmp_path / "different" / "guide.md"
    result, report, warnings = convert.reported(
        [hyperlink("Local target", relation="local")],
        output=output,
        relations=(("local", "hyperlink", "Other%20File.txt", "External"),),
    )
    assert "../Other%20File.txt" in result
    assert report.status("checks") == "applied"
    assert not report.records["checks"].skipped
    assert "checks:" not in warnings


def test_absolute_local_links_on_the_same_drive_become_portable(
    convert: Converter, tmp_path: Path
) -> None:
    asset = tmp_path / "Other File.txt"
    asset.touch()
    output = tmp_path / "different" / "guide.md"
    result, report, _warnings = convert.reported(
        [
            bookmark("_Part", "Part", "Heading1"),
            hyperlink("Input", relation="source"),
            hyperlink("Output", relation="output"),
            hyperlink("File", relation="asset"),
        ],
        output=output,
        relations=(
            ("source", "hyperlink", url_path(str(convert.source)) + "#_Part", "External"),
            ("output", "hyperlink", url_path(str(output)) + "#_Part", "External"),
            ("asset", "hyperlink", url_path(str(asset)), "External"),
        ),
    )
    assert result == "# Part\n\n[Input](#part)\n\n[Output](#part)\n\n[File](../Other%20File.txt)\n"
    assert not report.records["checks"].skipped


def test_a_local_hyperlink_to_another_drive_keeps_its_absolute_path(
    convert: Converter, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    asset = tmp_path / "Other File.txt"
    asset.write_text("retained local target", encoding="utf-8")
    # On Windows, os.path is ntpath, so take ntpath's relpath before replacing os.path's.
    relpath, ntpath_relpath = os.path.relpath, ntpath.relpath

    def windows_relpath(path: str, start: str = os.curdir) -> str:
        # What Windows gives for a file on another drive than the Markdown's folder.
        if Path(path).name == asset.name:
            return ntpath_relpath("D:\\docs\\Other File.txt", "C:\\wiki")
        return relpath(path, start)

    monkeypatch.setattr(os.path, "relpath", windows_relpath)
    result, report, warnings = convert.reported(
        [hyperlink("Local target", relation="local")],
        output=tmp_path / "different" / "guide.md",
        relations=(("local", "hyperlink", "Other%20File.txt", "External"),),
    )
    assert result == f"[Local target]({url_path(str(asset.resolve()))})\n"
    reason = "a local link works only on this computer"
    assert dict(report.records["checks"].skipped) == {reason: 1}
    assert report.sections[reason] == "word"
    assert warnings == (
        "docx-to-md: warning: checks: Link to an absolute path in guide.md: "
        f"{url_path(str(asset.resolve()))}\n"
    )


def test_prepared_markdown_replaces_stale_content_for_fragment_validation(
    source: Path, tmp_path: Path
) -> None:
    output = tmp_path / "guide.md"
    output.write_text("# Old content\n", encoding="utf-8")
    outside = tmp_path / "outside.md"
    outside.write_text("# Outside\n", encoding="utf-8")
    write_docx(
        source,
        [
            bookmark("_Fresh", "New", "Heading1"),
            hyperlink("Fresh", relation="fresh"),
            hyperlink("Outside", relation="outside"),
        ],
        relations=(
            ("fresh", "hyperlink", "guide.md#new", "External"),
            ("outside", "hyperlink", "outside.md#outside", "External"),
        ),
    )

    report = _diagnostics.TransformReport()
    _pipeline.convert_docx(source, output, replace_generated=True, report=report)

    result = output.read_text(encoding="utf-8")
    assert "# New" in result
    assert "[Fresh](#new)" in result
    assert "_Fresh" not in result
    assert report.status("checks") == "applied"
    assert not report.records["checks"].skipped
    assert outside.read_text(encoding="utf-8") == "# Outside\n"


def test_links_to_other_markdown_files_are_kept(source: Path, tmp_path: Path) -> None:
    folder = tmp_path / "guide"
    folder.mkdir()
    other = folder / "other.md"
    other.write_text("# Other\n", encoding="utf-8")
    write_docx(
        source,
        [hyperlink("Other", relation="other")],
        relations=(("other", "hyperlink", "guide/other.md#other", "External"),),
    )

    _pipeline.convert_docx(source, tmp_path / "guide.md")

    assert other.read_text(encoding="utf-8") == "# Other\n"
    assert "guide/other.md#other" in (tmp_path / "guide.md").read_text(encoding="utf-8")


def test_replaced_image_tree_cannot_supply_stale_link_targets(
    source: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    output = tmp_path / "guide.md"
    output.write_text("# Old root\n", encoding="utf-8")
    images = tmp_path / ".images" / "guide"
    images.mkdir(parents=True)
    old_image = images / "old.svg"
    old_image.write_bytes(SVG)
    write_docx(
        source,
        [hyperlink("Stale asset", relation="old")],
        relations=(("old", "hyperlink", ".images/guide/old.svg", "External"),),
    )
    publish = mock.Mock(wraps=_publication.publish_outputs)
    monkeypatch.setattr(_publication, "publish_outputs", publish)

    report = _diagnostics.TransformReport()
    _pipeline.convert_docx(source, output, replace_generated=True, report=report)

    publish.assert_called_once()
    assert "a linked image file is missing" in report.records["checks"].skipped
    assert "Missing linked asset in guide.md: .images/guide/old.svg" in capsys.readouterr().err
    assert not old_image.exists()


@pytest.mark.parametrize(
    ("target", "expected"),
    [
        pytest.param(
            "https://example.test/topic_(detail)",
            "https://example.test/topic_%28detail%29",
            id="parentheses",
        ),
        pytest.param(
            "https://example.test/R\u00e9sum\u00e9",
            "https://example.test/R%C3%A9sum%C3%A9",
            id="non-ascii",
        ),
        pytest.param(
            "https://example.test/a%2Fb?q=x%26y&percent=%2525",
            "https://example.test/a%2Fb?q=x%26y&percent=%2525",
            id="percent-escapes",
        ),
        pytest.param(
            "https://example.test/?q=one&copy;=two&notit=three",
            "https://example.test/?q=one&copy;=two&notit=three",
            id="entity-like-query",
        ),
        pytest.param(
            "https://example.test/?literal=&amp;value",
            "https://example.test/?literal=&amp;value",
            id="literal-entity",
        ),
        pytest.param(
            "https://[2001:db8::1]/topic_(detail)",
            "https://[2001:db8::1]/topic_%28detail%29",
            id="ipv6-host",
        ),
    ],
)
def test_external_url_escaping_survives_real_conversion_and_tables(
    target: str, expected: str, convert: Converter, pandoc: str
) -> None:
    result, _stats = convert(
        [
            hyperlink("Outside", relation="url"),
            table(
                row(cell("Link"), header=True),
                row(cell(hyperlink("Pipe", relation="url"))),
                columns=1,
            ),
            table(row(cell(hyperlink("HTML", relation="url"), colspan=2))),
        ],
        relations=(("url", "hyperlink", target, "External"),),
    )
    rendered = _validation.collect_references(_reference.pandoc_html(result, pandoc)).links
    # The same in a paragraph, a pipe table, and an HTML table.
    assert rendered == [expected] * 3


def test_pandoc_generated_docx_preserves_unicode_parenthesized_external_url(
    source: Path, tmp_path: Path, pandoc: str
) -> None:
    target = "https://example.test/R\u00e9sum\u00e9_(detail)"
    _reference.run_command(
        [pandoc, "--from=gfm+raw_html", "--to=docx", f"--output={source}"],
        "Synthetic Markdown-to-Word",
        input_text=f"# Unicode guide\n\n[External reference]({target})\n",
    )
    output = tmp_path / "generated.md"

    result = subprocess.run(
        [*COMMAND, str(source), "-o", str(output)],
        check=False,
        capture_output=True,
        text=True,
    )

    assert result.returncode == 0, result.stderr
    links = _validation.collect_references(
        _reference.pandoc_html(output.read_text(encoding="utf-8"), pandoc)
    ).links
    assert links == ["https://example.test/R%C3%A9sum%C3%A9_%28detail%29"]


def test_broken_local_hyperlink_is_kept_and_reported(convert: Converter) -> None:
    result, report, warnings = convert.reported(
        [hyperlink("Missing", relation="local")],
        relations=(("local", "hyperlink", "missing.txt", "External"),),
    )
    assert "[Missing](missing.txt)" in result
    assert "checks: Broken retained local link in Synthetic Guide.md: missing.txt" in warnings
    summary = report.summary()
    assert "  checks: 1 issue(s)" in summary
    assert "    issue (1): a local link target does not exist" in summary


def test_a_missing_local_target_keeps_its_path_wherever_the_markdown_goes(
    convert: Converter, tmp_path: Path
) -> None:
    targets = {
        # A link saved relative to a document library, which leads nowhere from a downloaded
        # copy; it climbs above every folder here.
        "Library": "../" * 40 + "Team%20Library/plans/roadmap.docx",
        # An escaped slash and dot segments are part of what Word wrote, not to be decoded or
        # resolved.
        "Escaped": "missing/a%2Fb.docx#Part%202",
        "Dotted": "./missing/../other/./notes.docx",
    }
    output = tmp_path / "wiki" / "pages" / "guide.md"
    result, report, _warnings = convert.reported(
        [hyperlink(label, relation=label) for label in targets],
        output=output,
        relations=tuple(
            (label, "hyperlink", target, "External") for label, target in targets.items()
        ),
    )
    for label, target in targets.items():
        assert f"[{label}]({target})" in result
    assert "    issue (3): a local link target does not exist" in report.summary()


def test_malformed_uri_is_kept_and_reported(convert: Converter) -> None:
    result, _report, warnings = convert.reported(
        [hyperlink("Broken", relation="broken")],
        relations=(("broken", "hyperlink", "https://[bad", "External"),),
    )
    assert result == "[Broken](https://[bad)\n"
    assert "Invalid retained URI" in warnings
