"""Equations, and dollar signs that are not math."""

from __future__ import annotations

from pathlib import Path
from typing import Literal
from xml.etree import ElementTree as ET

import pytest

from md_doc_converter.converters.docx import ooxml as _ooxml
from md_doc_converter.converters.docx import pipeline as _pipeline
from md_doc_converter.converters.docx import reference as _reference
from md_doc_converter.converters.docx import tree as _tree
from tests.support.converter import Converter
from tests.support.docx import (
    M,
    W,
    cell,
    code_run,
    paragraph,
    row,
    table,
    write_docx,
)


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
