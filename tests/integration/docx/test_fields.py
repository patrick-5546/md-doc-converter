"""Word's fields, such as a table of contents and cross-references."""

from __future__ import annotations

from xml.etree import ElementTree as ET

import pytest

from md_doc_converter.converters.docx import ooxml as _ooxml
from md_doc_converter.converters.docx import reference as _reference
from md_doc_converter.converters.docx import validation as _validation
from md_doc_converter.converters.docx.prepare import document as _document
from tests.support.converter import Converter
from tests.support.docx import (
    PNG,
    W,
    bookmark,
    boundary_hyperlink_field,
    cell,
    field,
    hyperlink,
    image,
    page_reference,
    paragraph,
    paragraph_of,
    row,
    table,
    toc_entry,
    word_style,
)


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


def test_stray_field_marks_are_removed(convert: Converter) -> None:
    stray = paragraph("Before")
    ET.SubElement(ET.SubElement(stray, W + "r"), W + "fldChar", {W + "fldCharType": "end"})
    result, report, _warnings = convert.reported([stray, paragraph("After")])
    assert "Before\n\nAfter" in result
    assert "  fields: applied (1 stray field mark(s) removed)" in report.summary()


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
