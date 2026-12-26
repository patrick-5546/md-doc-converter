"""Keep each Word list whole in the prepared copy, with what Word shows between its items."""

from __future__ import annotations

from collections.abc import Callable, Collection
from dataclasses import dataclass
from xml.etree import ElementTree as ET

from md_doc_converter.converters.docx import ooxml as _ooxml
from md_doc_converter.converters.docx.diagnostics import TransformReport
from md_doc_converter.converters.docx.models import (
    NUMBERING_PART,
    ConversionError,
    WordPackage,
)
from md_doc_converter.converters.docx.ooxml import WORD
from md_doc_converter.converters.docx.prepare.paragraphs import (
    RANGE_MARKUP,
    Styles,
    paragraph_indent,
    place_of,
    set_indent,
    table_indent,
)

UNINDENTED_IN_LIST = (
    "Word table or paragraph between items of a list is not indented into the list; "
    "the items after it start a new list"
)
# How far left of a list item's text a table or paragraph may start and still be inside the
# item, in twips: one point, more than Word's rounding leaves of an indent typed in other
# units, such as 1.25 cm against a list level's half inch.
_INDENT_TOLERANCE = 20


@dataclass
class _OpenItem:
    """A Word list item that the items after it can nest in, as Pandoc nests them: its level,
    abstract list and numId, and where its text starts, in twips, if that is known."""

    level: int
    abstract: str
    number: str
    indent: int | None


def _list_step(stack: list[_OpenItem], item: _OpenItem) -> str:
    """Where Pandoc puts a list that starts with *item*, after the open items *stack*: "S" and
    the index of the open item at its level of its abstract list, which it goes on after;
    else "N" and the index of the deepest open item at a lower level, which it is nested in;
    else "T", at the top level."""
    for index in reversed(range(len(stack))):
        if stack[index].level == item.level and stack[index].abstract == item.abstract:
            return f"S{index}"
    for index in reversed(range(len(stack))):
        if stack[index].level < item.level:
            return f"N{index}"
    return "T"


def _open(stack: list[_OpenItem], item: _OpenItem) -> None:
    """Make *item* the deepest open item: it closes those at its level and below."""
    stack[:] = [*(found for found in stack if found.level < item.level), item]


def list_numbering(
    package: WordPackage, styles: Styles, report: TransformReport
) -> tuple[frozenset[str], frozenset[str], dict[tuple[str, str], _ooxml.ListLevel], bytes | None]:
    """Word's numbered lists, those of them that show no number or bullet, the levels of each,
    and the numbering part rewritten if list-style links changed it."""
    data = package.parts.get(NUMBERING_PART)
    if data is None:
        return frozenset(), frozenset(), {}, None
    try:
        numbering = _ooxml.read_xml(NUMBERING_PART, data)
    except ET.ParseError as error:
        report.failed("lists", ConversionError(f"Cannot read Word numbering: {error}"))
        return frozenset(), frozenset(), {}, None
    linked = _ooxml.link_numbering_styles(numbering, styles.definitions)
    return (
        _ooxml.numbered_lists(numbering),
        _ooxml.unlabeled_lists(numbering),
        _ooxml.list_levels(numbering),
        _ooxml.word_xml_bytes(numbering, data) if linked else None,
    )


def unnumber_unlabeled(
    root: ET.Element,
    styles: Styles,
    unlabeled: Collection[str],
    levels: dict[tuple[str, str], _ooxml.ListLevel],
) -> int:
    """Turn off the numbering of the paragraphs of lists that show no number or bullet, which
    Pandoc would number; return how many.

    Word uses such a list to indent its paragraphs, which it shows as plain paragraphs. Pandoc
    keeps one after a list item in that item, and makes the others paragraphs. A paragraph
    keeps the indent that its list level gave it, which says where Word shows it.
    """
    count = 0
    for paragraph in root.iter(WORD + "p"):
        try:
            number = _ooxml.numbering_reference(paragraph, styles.definitions)
            ilvl = _ooxml.numbering_level(paragraph, styles.definitions)
        except ConversionError:
            continue
        if number is None or number not in unlabeled:
            continue
        level = levels.get((number, ilvl))
        if (
            level is not None
            and level.indent is not None
            and _ooxml.left_indent(paragraph.find(WORD + "pPr")) is None
        ):
            set_indent(paragraph, level.indent)
        _ooxml.turn_off_numbering(paragraph)
        count += 1
    return count


def join_split_lists(
    root: ET.Element,
    list_of: Callable[[ET.Element], str | None],
    listed: dict[ET.Element, str],
) -> int:
    """Remove the empty paragraphs between two items of the same Word list; return how many.

    Word numbers a list on past them, but Pandoc ends a list at any paragraph that is not an
    item: the list begins again after one, and its next item loses its level. A paragraph that
    holds a bookmark stays, and so does a heading made a paragraph that *listed* says the list
    numbers, which Word counts in it.
    """
    removed = 0
    for parent in list(root.iter()):
        current: str | None = None
        gap: list[ET.Element] = []
        for child in list(parent):
            number = list_of(child) if child.tag == WORD + "p" else None
            if number is not None:
                if gap and number == current:
                    for paragraph in gap:
                        parent.remove(paragraph)
                    removed += len(gap)
                current = number
            elif child.tag in RANGE_MARKUP:
                continue
            elif (
                current is not None
                and child.tag == WORD + "p"
                and listed.get(child) != current
                and not _ooxml.shows_content(child)
                and not any(node.tag == WORD + "bookmarkStart" for node in child.iter())
            ):
                gap.append(child)
                continue
            else:
                current = None
            gap.clear()
    return removed


def mark_list_content(
    root: ET.Element,
    styles: Styles,
    levels: dict[tuple[str, str], _ooxml.ListLevel],
    list_of: Callable[[ET.Element], str | None],
    boxed: Collection[ET.Element],
    listed: dict[ET.Element, str],
    marker: str,
    numbers: dict[ET.Element, int],
    report: TransformReport,
) -> None:
    """Mark each table and paragraph between two items of a Word list in the body for the tree
    to move into the item that Word shows it in, and report each that is in none.

    Word numbers a list on past a table or a paragraph without a number, such as a note, and
    an author shows one inside an item by indenting it to the item's text. Pandoc ends a list
    at either: the items after it begin a new list, each at the top level. Between two items
    of a list, that is before an item of the list of an open item, with only tables and
    paragraphs since the item before, each table and paragraph belongs to the deepest open
    item whose text starts no further right than it does, give or take _INDENT_TOLERANCE, and
    closes the items below that one; one that shows nothing, such as a paragraph that holds
    only a bookmark, goes in the deepest. One that starts left of every open item's text is
    outside the list, which ends there in the Markdown. It is reported, to indent in Word, if
    the item after it is nested, deeper than the outermost open item, which the new list has
    at its top level; after an item at the outermost level, as after a note between steps,
    the Markdown shows what Word does. A heading made a paragraph that *listed* says the open
    items' list numbers ends the list too, unreported: Word counts it in the list, which
    Markdown cannot show, so the items after it start a new list that keeps Word's numbers.
    The paragraphs of text boxes, which follow their paragraph, are not between the items of
    a list.

    Pandoc nests an item in the open item before it at a lower level, and goes on with the
    list of an open item at its own level of the same abstract list; a list paragraph, such
    as one whose numbering is off, joins the item before it. The open items, outermost first,
    are those that the items after them can nest in. Paragraphs of *marker* and a step tell
    the tree what goes where. Before the blocks between two items: "R" and how many items are
    open. Before each block: "B" and the index of the open item it goes in, or "BX" where the
    list has ended. Before the next item: "E" and a step for each list that Pandoc makes of
    the items up to the next block, as _list_step gives it.
    """
    body = root.find(WORD + "body")
    if body is None or not levels:
        return

    def item(node: ET.Element) -> _OpenItem | None:
        """*node* as an item of a Word list that Pandoc reads as one, with its level."""
        number = list_of(node) if node.tag == WORD + "p" else None
        if number is None:
            return None
        try:
            ilvl = _ooxml.numbering_level(node, styles.definitions)
        except ConversionError:
            return None
        level = levels.get((number, ilvl))
        if level is None or not ilvl.isdigit():
            return None
        indent = _ooxml.left_indent(node.find(WORD + "pPr"))
        if indent is None:
            indent = level.indent if level.indent is not None else paragraph_indent(node, styles)
        return _OpenItem(int(ilvl), level.abstract, number, indent)

    def attached(node: ET.Element) -> bool:
        """Whether Pandoc reads *node* as a list paragraph, which joins the item before it."""
        if node.tag != WORD + "p" or _ooxml.pandoc_heading(node, styles.definitions):
            return False
        try:
            return _ooxml.numbering_reference(node, styles.definitions) is not None
        except ConversionError:
            return False

    def holdable(node: ET.Element) -> bool:
        """Whether a list item can hold *node*: a table, or a paragraph that is no heading."""
        return node not in boxed and (
            node.tag == WORD + "tbl"
            or (node.tag == WORD + "p" and not _ooxml.pandoc_heading(node, styles.definitions))
        )

    marks: dict[ET.Element, list[str]] = {}

    def place(region: list[ET.Element], stack: list[_OpenItem], following: _OpenItem) -> bool:
        """Mark each block of *region* with the open item of *stack* that it goes in, and
        close the items below it; False, marking none, if none goes in one. A block in none
        is reported if the item *following* the region is deeper than the outermost open
        item, which it would nest in, as the new list that Pandoc begins with that item has
        it at its top level."""
        steps: list[tuple[ET.Element, str]] = []
        depth = len(stack)
        for block in region:
            if not stack:
                steps.append((block, "BX"))
                continue
            if listed.get(block) in {open_item.number for open_item in stack}:
                stack.clear()
                steps.append((block, "BX"))
                continue
            if block.tag == WORD + "p" and not _ooxml.shows_content(block):
                # It shows nothing, as a paragraph that holds only a bookmark: wherever it goes,
                # the list goes on past it.
                steps.append((block, f"B{len(stack) - 1}"))
                continue
            table = block.tag == WORD + "tbl"
            indent = table_indent(block, styles) if table else paragraph_indent(block, styles)
            if not table and indent is None:
                indent = 0
            target = next(
                (
                    index
                    for index in reversed(range(len(stack)))
                    if indent is not None
                    and (start := stack[index].indent) is not None
                    and start <= indent + _INDENT_TOLERANCE
                ),
                None,
            )
            if target is None:
                if following.level > stack[0].level:
                    first = next(block.iter(WORD + "p"), None)
                    where = place_of(first, numbers)
                    report.skipped(
                        "lists",
                        UNINDENTED_IN_LIST,
                        f"{where}: Word {'table' if table else 'paragraph'} between items of a "
                        "list is not indented into the list; the items after it start a new list",
                    )
                stack.clear()
                steps.append((block, "BX"))
                continue
            steps.append((block, f"B{target}"))
            del stack[target + 1 :]
        if all(step == "BX" for _block, step in steps):
            return False
        marks[region[0]] = [f"R{depth}"]
        for block, step in steps:
            marks.setdefault(block, []).append(step)
        return True

    stack: list[_OpenItem] = []
    # The first item of the list that Pandoc is making, and the steps of the lists after
    # marked blocks, with the item that they start at.
    head: _OpenItem | None = None
    steps: list[str] | None = None
    ends: list[tuple[ET.Element, list[str]]] = []
    attach = False
    region: list[ET.Element] = []
    for node in list(body):
        if node.tag in RANGE_MARKUP:
            continue
        found = item(node)
        if found is None:
            if attach and attached(node):
                continue
            # Pandoc ends its list here.
            attach, head, steps = False, None, None
            if stack:
                region.append(node)
            continue
        if region:
            if (
                found.number in {open_item.number for open_item in stack}
                and all(holdable(block) for block in region)
                and place(region, stack, found)
            ):
                steps = []
                ends.append((node, steps))
            else:
                stack.clear()
            region = []
        if head is None or not (
            found.level > head.level
            or (found.level == head.level and found.abstract == head.abstract)
        ):
            head = found
            if steps is not None:
                steps.append(_list_step(stack, found))
        _open(stack, found)
        attach = True
    for node, found_steps in ends:
        marks[node] = ["E" + "".join(found_steps)]
    if not marks:
        return
    children: list[ET.Element] = []
    for child in body:
        for step in marks.get(child, []):
            paragraph = ET.Element(WORD + "p")
            paragraph.append(_ooxml.word_run(marker + step))
            children.append(paragraph)
        children.append(child)
    body[:] = children
