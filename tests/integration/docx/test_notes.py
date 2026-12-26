"""Footnotes and endnotes."""

from __future__ import annotations

import re
from pathlib import Path
from xml.etree import ElementTree as ET

import pytest

from md_doc_converter.converters.docx import ooxml as _ooxml
from md_doc_converter.converters.docx import reference as _reference
from md_doc_converter.converters.docx import tables as _tables
from tests.support import documents
from tests.support.converter import Converter
from tests.support.docx import (
    PNG,
    SVG,
    M,
    R,
    W,
    bookmark,
    cell,
    code_run,
    field,
    footnotes,
    formatted,
    hyperlink,
    image,
    numbered,
    numbering_xml,
    paragraph,
    paragraph_of,
    row,
    table,
    with_note,
)


def test_a_horizontal_line_in_a_note_of_a_table_cell_is_a_rule(convert: Converter) -> None:
    line = ET.Element(W + "p")
    picture = ET.SubElement(ET.SubElement(line, W + "r"), W + "pict")
    ET.SubElement(picture, _ooxml.VML + "rect").set(_ooxml.OFFICE + "hr", "t")
    notes = ET.Element(W + "footnotes")
    note = ET.SubElement(notes, W + "footnote", {W + "id": "1"})
    note.extend([paragraph("Above"), line, paragraph("Below")])
    noted = with_note(paragraph("Cell"), 1)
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
        [with_note(paragraph("Text"), 1)],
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
                row(cell(with_note(paragraph("Cell"), 1))),
                columns=1,
            )
        ],
        relations=(("notes", "footnotes", "footnotes.xml", "Internal"),),
        extras={"word/footnotes.xml": _ooxml.word_xml_bytes(notes)},
    )
    assert result == ("| Header |\n| --- |\n| Cell[^1] |\n\n[^1]: Use `a|b` for $`x|y`$\n")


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

    def with_note(text: str, kind: str) -> ET.Element:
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
            with_note("Text", "footnote"),
            paragraph_of(
                _ooxml.word_run("Figure "),
                *field(" SEQ Figure \\* ARABIC "),
                _ooxml.word_run(": Clock tree"),
            ),
            with_note("More", "endnote"),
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


def test_footnotes_are_numbered_in_order_and_defined_at_the_end(convert: Converter) -> None:
    def with_note(text: str, number: int) -> ET.Element:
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
            with_note("Text", 1),
            table(row(cell(with_note("Cell", 2)), cell("x")), row(cell("a"), cell("b"))),
            paragraph("Two", "Heading1"),
            with_note("More", 3),
        ],
        relations=(("notes", "footnotes", "footnotes.xml", "Internal"),),
        extras={"word/footnotes.xml": _ooxml.word_xml_bytes(notes)},
    )
    assert result == (
        "# One\n\nText[^1]\n\n| Cell[^2] | x |\n| --- | --- |\n| a | b |\n\n"
        "# Two\n\nMore[^3]\n\n[^1]: First note\n\n[^2]: Cell note\n\n[^3]: Second note\n"
    )


def test_a_note_and_colon_that_start_a_line_remain_in_the_paragraph(
    convert: Converter, pandoc: str
) -> None:
    leading = with_note(ET.Element(W + "p"), 1)
    leading.append(_ooxml.word_run(": keep this paragraph"))
    middle = with_note(paragraph("Middle"), 2)
    middle.append(_ooxml.word_run(": keep this colon"))
    broken = paragraph("Term")
    ET.SubElement(ET.SubElement(broken, W + "r"), W + "br")
    with_note(broken, 3).append(_ooxml.word_run(": keep this line"))
    result, _stats = convert(
        [leading, middle, broken],
        relations=(("notes", "footnotes", "footnotes.xml", "Internal"),),
        extras=footnotes("First note", "Second note", "Third note"),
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
        [with_note(paragraph("Body"), 1)],
        relations=(("notes", "footnotes", "footnotes.xml", "Internal"),),
        extras={**footnotes("Recovered"), part: b"<broken>"},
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
                    cell(with_note(paragraph("Cell"), 1)),
                    cell(with_note(numbered("Item"), 2), numbered("Other")),
                ),
            ),
            with_note(paragraph("Body"), 3),
        ],
        relations=(("notes", "footnotes", "footnotes.xml", "Internal"),),
        extras={
            **footnotes("Cell note", "Item note", "Body note"),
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
                    cell(with_note(paragraph("Scope", "Heading2"), 1)),
                    cell(with_note(paragraph("Range", "Heading2"), 2)),
                ),
                row(cell("x"), cell("y")),
            ),
            with_note(paragraph("Body"), 3),
        ],
        relations=(("notes", "footnotes", "footnotes.xml", "Internal"),),
        extras=footnotes("Scope note", "Range note", "Body note"),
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
