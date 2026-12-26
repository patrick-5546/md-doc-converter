"""Word lists, and what Word shows between their items."""

from __future__ import annotations

import re
from pathlib import Path
from xml.etree import ElementTree as ET

import pytest

from md_doc_converter.converters.docx import ooxml as _ooxml
from md_doc_converter.converters.docx import pipeline as _pipeline
from md_doc_converter.converters.docx import reference as _reference
from md_doc_converter.converters.docx.prepare import lists as _lists
from tests.support.converter import Converter
from tests.support.docx import (
    W,
    bookmark,
    cell,
    code_run,
    hyperlink,
    numbered,
    numbered_heading_styles,
    numbering_xml,
    page_reference,
    paragraph,
    paragraph_of,
    row,
    table,
    text_box,
    word_style,
    write_docx,
)


def list_shape(root: ET.Element) -> list[tuple[str, str, int, int]]:
    """Each list in *root*: its tag, numbering type, start number, and number of items."""
    return [
        (str(node.tag), node.get("type", "1"), int(node.get("start", "1")), len(node.findall("li")))
        for node in root.iter()
        if node.tag in {"ol", "ul"}
    ]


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
