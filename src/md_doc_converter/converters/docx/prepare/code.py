"""Say which text of the prepared copy is code: the text in a monospace font."""

from __future__ import annotations

import copy
from collections.abc import Collection
from xml.etree import ElementTree as ET

from md_doc_converter.converters.docx import ooxml as _ooxml
from md_doc_converter.converters.docx.diagnostics import TransformReport
from md_doc_converter.converters.docx.models import WordPackage
from md_doc_converter.converters.docx.ooxml import (
    IMAGE_CONTAINERS,
    WORD,
    XML_SPACE,
)
from md_doc_converter.converters.docx.prepare.lists import WordLists
from md_doc_converter.converters.docx.prepare.paragraphs import (
    NOTE_REFERENCES,
    RANGE_MARKUP,
    Styles,
    paragraph_indent,
    set_indent,
    table_indent,
)

_CODE_BLOCK_STYLE = "Source Code"
_CODE_STYLE = "Verbatim Char"
_CODE_SPAN_BREAKS = frozenset({WORD + "br", WORD + "cr", *NOTE_REFERENCES.values()})
# A paragraph holding any of these is not a code line: they are converted on their own.
_NOT_CODE = frozenset(
    {
        WORD + "hyperlink",
        WORD + "fldChar",
        WORD + "fldSimple",
        WORD + "instrText",
        *NOTE_REFERENCES.values(),
        *IMAGE_CONTAINERS,
        "{http://schemas.openxmlformats.org/officeDocument/2006/math}oMath",
    }
)
_RUN_WRAPPERS = frozenset(
    {WORD + "smartTag", WORD + "customXml", WORD + "sdt", WORD + "sdtContent"}
)


def _split_code_edges(run: ET.Element, parent: ET.Element) -> None:
    """Move the spaces and tabs that start or end *run* into plain runs beside it."""
    content = [child for child in run if child.tag != WORD + "rPr"]
    for edge in (0, -1):
        pieces: list[ET.Element] = []
        while content:
            child = content[edge]
            if child.tag in {WORD + "tab", WORD + "ptab"}:
                pieces.append(child)
                run.remove(child)
                content.remove(child)
                continue
            if child.tag == WORD + "t":
                value = child.text or ""
                kept = value.lstrip() if edge == 0 else value.rstrip()
                if kept:
                    if kept != value:
                        moved = ET.Element(WORD + "t", {XML_SPACE: "preserve"})
                        moved.text = (
                            value[: len(value) - len(kept)] if edge == 0 else value[len(kept) :]
                        )
                        child.text = kept
                        pieces.append(moved)
                    break
                pieces.append(child)
                run.remove(child)
                content.remove(child)
                continue
            break
        if not pieces:
            continue
        outer = ET.Element(WORD + "r")
        outer.extend(pieces if edge == 0 else reversed(pieces))
        position = list(parent).index(run)
        parent.insert(position if edge == 0 else position + 1, outer)


def _split_code_run(run: ET.Element, parent: ET.Element) -> None:
    """Give each line break or note reference its own run outside the inline code."""
    properties = run.find(WORD + "rPr")
    pieces: list[list[ET.Element]] = [[]]
    for child in run:
        if child.tag in _CODE_SPAN_BREAKS:
            pieces.extend([[child], []])
        elif child.tag != WORD + "rPr":
            pieces[-1].append(child)
    position = list(parent).index(run)
    parent.remove(run)
    for piece in filter(None, pieces):
        split = ET.Element(run.tag, run.attrib)
        if properties is not None:
            split.append(copy.deepcopy(properties))
        split.extend(piece)
        parent.insert(position, split)
        position += 1


def _code_spans(
    paragraph: ET.Element, properties: _ooxml.RunProperties
) -> list[tuple[ET.Element, list[ET.Element]]]:
    """Each run of consecutive monospace runs with visible text outside fields, with the
    element that holds them."""
    spans: list[tuple[ET.Element, list[ET.Element]]] = []
    depth = 0

    def collect(container: ET.Element) -> None:
        nonlocal depth
        current: list[ET.Element] = []

        def close() -> None:
            nonlocal current
            if any(
                (node.text or "").strip() for run in current for node in run.findall(WORD + "t")
            ):
                spans.append((container, current))
            current = []

        for child in list(container):
            if (
                child.tag == WORD + "r"
                and any(node.tag in _CODE_SPAN_BREAKS for node in child)
                and properties.monospace(child.find(WORD + "rPr"), paragraph)
            ):
                _split_code_run(child, container)
        for child in list(container):
            if child.tag in RANGE_MARKUP:
                continue
            if child.tag in _RUN_WRAPPERS:
                close()
                collect(child)
                continue
            if child.tag != WORD + "r":
                close()
                continue
            marks = [node.get(WORD + "fldCharType") for node in child.iter(WORD + "fldChar")]
            code = (
                not depth
                and not marks
                and any(node.tag == WORD + "t" for node in child)
                and properties.monospace(child.find(WORD + "rPr"), paragraph)
            )
            depth += marks.count("begin") - marks.count("end")
            if code:
                current.append(child)
            else:
                close()
        close()

    collect(paragraph)
    return spans


def _code_paragraph(lines: list[str], style: str, indent: int | None) -> ET.Element:
    """One paragraph in a code style, holding *lines* separated by line breaks, with the left
    indent *indent* of the paragraphs it replaces."""
    paragraph = ET.Element(WORD + "p")
    ET.SubElement(ET.SubElement(paragraph, WORD + "pPr"), WORD + "pStyle", {WORD + "val": style})
    if indent is not None:
        set_indent(paragraph, indent)
    run = ET.SubElement(paragraph, WORD + "r")
    for index, line in enumerate(lines):
        if index:
            ET.SubElement(run, WORD + "br")
        if line:
            ET.SubElement(run, WORD + "t", {XML_SPACE: "preserve"}).text = line
    return paragraph


class _CodeReader:
    """Tells which paragraphs are code, or are empty lines that code could hold."""

    def __init__(
        self, package: WordPackage, headings: Collection[ET.Element], lists: WordLists
    ) -> None:
        self.properties = _ooxml.RunProperties(package.styles)
        self._headings = headings
        self._lists = lists

    def _plain(self, paragraph: ET.Element) -> bool:
        return (
            paragraph not in self._headings
            and self._lists.list_of(paragraph) is None
            and not any(node.tag in _NOT_CODE for node in _ooxml.scoped_iter(paragraph))
        )

    def is_code(self, paragraph: ET.Element) -> bool:
        runs = [
            run
            for run in _ooxml.scoped_iter(paragraph, WORD + "r")
            if any((node.text or "").strip() for node in run.findall(WORD + "t"))
        ]
        return (
            bool(runs)
            and self._plain(paragraph)
            and all(self.properties.monospace(run.find(WORD + "rPr"), paragraph) for run in runs)
        )

    def is_empty(self, paragraph: ET.Element) -> bool:
        return not _ooxml.paragraph_text(paragraph) and self._plain(paragraph)


def _open_code_tables(
    body: ET.Element, code: _CodeReader, styles: Styles, report: TransformReport
) -> set[ET.Element]:
    """Replace each one-cell table of *body* that holds only code and empty lines with its
    paragraphs; return the empty ones."""
    blank_lines: set[ET.Element] = set()
    for table in [child for child in body if child.tag == WORD + "tbl"]:
        rows = table.findall(WORD + "tr")
        cells: list[ET.Element] = rows[0].findall(WORD + "tc") if len(rows) == 1 else []
        content: list[ET.Element] = (
            [node for node in cells[0] if node.tag != WORD + "tcPr"] if len(cells) == 1 else []
        )
        if (
            not content
            or any(node.tag != WORD + "p" for node in content)
            or not any(code.is_code(node) for node in content)
            or not all(code.is_code(node) or code.is_empty(node) for node in content)
        ):
            continue
        position = list(body).index(table)
        body.remove(table)
        indent = table_indent(table, styles)
        for offset, node in enumerate(content):
            if indent is not None:
                # Where Word shows the code, which says whether it is inside a list item.
                set_indent(node, indent + (paragraph_indent(node, styles) or 0))
            body.insert(position + offset, node)
        blank_lines.update(node for node in content if code.is_empty(node))
        report.applied("code", "one-cell table(s) made code blocks")
    return blank_lines


def _code_blocks(
    body: ET.Element, code: _CodeReader, blank_lines: Collection[ET.Element]
) -> list[list[ET.Element]]:
    """The paragraphs of each code block of *body*, with the empty lines inside it."""
    groups: list[list[ET.Element]] = []
    current: list[ET.Element] = []
    pending: list[ET.Element] = []
    for node in list(body):
        if node.tag in RANGE_MARKUP:
            continue
        if node.tag == WORD + "p" and code.is_code(node):
            current.extend([*pending, node])
            pending = []
            continue
        if (
            current
            and node.tag == WORD + "p"
            and code.is_empty(node)
            and (
                node in blank_lines
                or code.properties.monospace(node.find(f"./{WORD}pPr/{WORD}rPr"), node)
            )
        ):
            pending.append(node)
            continue
        if current:
            groups.append(current)
        current = []
        pending = []
    if current:
        groups.append(current)
    return groups


def _write_code_block(
    body: ET.Element,
    group: list[ET.Element],
    styles: Styles,
    numbers: dict[ET.Element, int],
    report: TransformReport,
) -> None:
    """Make the paragraphs of *group* one paragraph in the Source Code style."""
    lines: list[str] = []
    for paragraph in group:
        value, straightened = _ooxml.straighten_code(_ooxml.code_text(paragraph))
        report.applied("code", "curly quote(s) and dash(es) straightened", straightened)
        lines.extend(line.rstrip() for line in value.split("\n"))
    # A line break that starts or ends the code leaves an empty line, which Word shows as
    # space around the code.
    while lines and not lines[0]:
        lines.pop(0)
    while lines and not lines[-1]:
        lines.pop()
    position = list(body).index(group[0])
    indent = paragraph_indent(group[0], styles)
    for paragraph in group:
        body.remove(paragraph)
    code = _code_paragraph(lines, styles.style("paragraph", _CODE_BLOCK_STYLE), indent)
    body.insert(position, code)
    if group[0] in numbers:
        # Warnings name the code by the paragraph where it starts.
        numbers[code] = numbers[group[0]]


def _write_code_span(
    container: ET.Element, runs: list[ET.Element], styles: Styles, report: TransformReport
) -> None:
    """Make *runs*, which *container* holds, one run in the Verbatim Char style."""
    first = runs[0]
    for run in runs[1:]:
        first.extend([child for child in run if child.tag != WORD + "rPr"])
        container.remove(run)
    _split_code_edges(first, container)
    for node in first.findall(WORD + "t"):
        node.text, straightened = _ooxml.straighten_code(node.text or "")
        report.applied("code", "curly quote(s) and dash(es) straightened", straightened)
    run_properties = first.find(WORD + "rPr")
    if run_properties is None:
        run_properties = ET.Element(WORD + "rPr")
        first.insert(0, run_properties)
    for old in run_properties.findall(WORD + "rStyle"):
        run_properties.remove(old)
    identity = styles.style("character", _CODE_STYLE)
    run_properties.insert(0, ET.Element(WORD + "rStyle", {WORD + "val": identity}))
    report.applied("code", "inline code span(s)")


def prepare_code(
    body: ET.Element,
    styles: Styles,
    package: WordPackage,
    headings: Collection[ET.Element],
    lists: WordLists,
    numbers: dict[ET.Element, int],
    report: TransformReport,
) -> None:
    """Mark text in a monospace font in *body*, the document's body or a note, as code, in the
    styles Pandoc reads as code.

    Consecutive paragraphs of *body* whose text is all monospace, with the empty paragraphs in
    a monospace font between them, become one paragraph in the Source Code style, which Pandoc
    reads as a code block; so does a one-cell table of *body* that holds only such paragraphs
    and empty ones. Other monospace runs, outside headings, hyperlinks and fields, take the
    Verbatim Char style, which Pandoc reads as inline code. Word's typographic quotes, dashes
    and ellipses in code become ASCII.
    """
    code = _CodeReader(package, headings, lists)
    blank_lines = _open_code_tables(body, code, styles, report)
    groups = _code_blocks(body, code, blank_lines)
    for group in groups:
        _write_code_block(body, group, styles, numbers, report)
    in_blocks = {paragraph for group in groups for paragraph in group}
    for paragraph in list(_ooxml.scoped_iter(body, WORD + "p")):
        if paragraph in in_blocks or paragraph in headings:
            continue
        for container, runs in _code_spans(paragraph, code.properties):
            _write_code_span(container, runs, styles, report)
