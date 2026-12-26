"""Headings and the title."""

from __future__ import annotations

import re
from pathlib import Path
from xml.etree import ElementTree as ET

import pytest

from md_doc_converter.converters.docx import diagnostics as _diagnostics
from md_doc_converter.converters.docx import ooxml as _ooxml
from md_doc_converter.converters.docx import pipeline as _pipeline
from md_doc_converter.converters.docx.prepare import headings as _headings
from tests.support.converter import Converter
from tests.support.docx import (
    PNG,
    W,
    bookmark,
    cell,
    hyperlink,
    image,
    numbered,
    numbered_heading_styles,
    numbering_xml,
    paragraph,
    row,
    table,
    word_style,
    write_docx,
)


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


def test_custom_style_outline_level_is_preserved(convert: Converter) -> None:
    source = paragraph("Custom heading.")
    properties = ET.Element(W + "pPr")
    ET.SubElement(properties, W + "outlineLvl", {W + "val": "4"})
    source.insert(0, properties)
    result, _stats = convert([source])
    assert "##### Custom heading.\n" in result
