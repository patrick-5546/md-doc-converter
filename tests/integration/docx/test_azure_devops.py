"""Documents converted for Azure DevOps wikis."""

from __future__ import annotations

from pathlib import Path
from typing import Literal
from xml.etree import ElementTree as ET

import pytest

from md_doc_converter.converters.docx import diagnostics as _diagnostics
from md_doc_converter.converters.docx import pipeline as _pipeline
from tests.support.docx import (
    M,
    bookmark,
    cell,
    footnotes,
    hyperlink,
    paragraph,
    paragraph_of,
    row,
    ruby,
    table,
    with_note,
    write_docx,
)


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
            with_note(bookmark("_New", "News", "Heading1"), 1),
            with_note(hyperlink("See", anchor="_New"), 2),
        ],
        extras=footnotes("First note", "Second note"),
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


def test_a_document_for_azure_devops_wiki_has_its_phonetic_guides_in_parentheses(
    source: Path,
) -> None:
    heading = paragraph_of(ruby("漢字", "かんじ"), style="Heading1")
    write_docx(source, [heading, table(row(cell(paragraph_of(ruby("字", "じ"))), cell("ji")))])
    _pipeline.convert_docx(source, target="azure-devops")
    assert source.with_suffix(".md").read_text(encoding="utf-8") == (
        "# 漢字(かんじ)\n\n| 字(じ) | ji |\n| --- | --- |\n"
    )
