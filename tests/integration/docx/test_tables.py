"""Tables."""

from __future__ import annotations

from pathlib import Path
from xml.etree import ElementTree as ET

from md_doc_converter.converters.docx import pipeline as _pipeline
from md_doc_converter.converters.docx import reference as _reference
from md_doc_converter.converters.docx import tables as _tables
from tests.support.converter import Converter
from tests.support.docx import (
    W,
    bookmark,
    cell,
    hyperlink,
    numbered,
    numbering_xml,
    paragraph,
    row,
    table,
    write_docx,
)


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
