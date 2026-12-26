"""Text: characters that Markdown reads, line breaks, underline, spaces and hidden text."""

from __future__ import annotations

import copy
import re
from xml.etree import ElementTree as ET

from md_doc_converter.converters.docx import ooxml as _ooxml
from md_doc_converter.converters.docx import reference as _reference
from md_doc_converter.converters.docx import validation as _validation
from tests.support.converter import Converter
from tests.support.docx import (
    PNG,
    R,
    W,
    bookmark,
    cell,
    code_run,
    font_run,
    formatted,
    hyperlink,
    image,
    numbered,
    numbering_xml,
    paragraph,
    paragraph_of,
    row,
    ruby,
    table,
    word_style,
)


def test_a_line_separator_in_word_text_starts_no_heading(convert: Converter) -> None:
    # Word shows U+2028 in the middle of a line.
    text = "First\u2028# second"
    result, report, warnings = convert.reported([paragraph(text)])
    assert result == f"{text}\n"
    assert report.status("checks") == "applied"
    assert "warning" not in warnings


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
