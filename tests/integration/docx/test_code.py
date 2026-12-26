"""Text in a monospace font."""

from __future__ import annotations

import copy
from xml.etree import ElementTree as ET

from md_doc_converter.converters.docx import ooxml as _ooxml
from tests.support.converter import Converter
from tests.support.docx import (
    W,
    cell,
    code_run,
    hyperlink,
    paragraph,
    paragraph_of,
    row,
    table,
    word_style,
)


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


def test_a_document_typed_in_a_monospace_font_is_not_code(convert: Converter) -> None:
    normal = word_style("Normal")
    normal.set(W + "default", "1")
    normal.append(ET.Element(W + "rPr"))
    ET.SubElement(normal[-1], W + "rFonts", {W + "ascii": "Courier New"})
    result, _stats = convert(
        [
            paragraph("The \u201cspring\u201d plan \u2013 it moved."),
            paragraph_of(_ooxml.word_run("Run "), code_run("make all", font="Consolas")),
        ],
        styles=(normal,),
    )
    assert result == "The \u201cspring\u201d plan \u2013 it moved.\n\nRun `make all`\n"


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
