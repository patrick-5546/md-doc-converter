"""Keep each Word list whole in the prepared copy, with what Word shows between its items."""

from __future__ import annotations

from collections.abc import Collection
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


class WordLists:
    """Word's numbered and bulleted lists, as Pandoc reads them."""

    def __init__(self, package: WordPackage, styles: Styles, report: TransformReport) -> None:
        self._styles = styles
        # The lists by numId, and those of them that show no number or bullet.
        self.numbered: frozenset[str] = frozenset()
        self.unlabeled: frozenset[str] = frozenset()
        # The levels of each list, by numId and ilvl.
        self.levels: dict[tuple[str, str], _ooxml.ListLevel] = {}
        # The numbering part, if list-style links changed it.
        self.rewritten: bytes | None = None
        data = package.parts.get(NUMBERING_PART)
        if data is None:
            return
        try:
            numbering = _ooxml.read_xml(NUMBERING_PART, data)
        except ET.ParseError as error:
            report.failed("lists", ConversionError(f"Cannot read Word numbering: {error}"))
            return
        if _ooxml.link_numbering_styles(numbering, styles.definitions):
            self.rewritten = _ooxml.word_xml_bytes(numbering, data)
        self.numbered = _ooxml.numbered_lists(numbering)
        self.unlabeled = _ooxml.unlabeled_lists(numbering)
        self.levels = _ooxml.list_levels(numbering)

    def number_of(self, paragraph: ET.Element) -> str | None:
        """The numId of the list that numbers *paragraph*, including a heading."""
        try:
            number = _ooxml.numbering_reference(paragraph, self._styles.definitions)
        except ConversionError:
            return None
        return number if number is not None and int(number) and number in self.numbered else None

    def list_of(self, paragraph: ET.Element) -> str | None:
        """The numId of the list that *paragraph* is an item of."""
        if _ooxml.pandoc_heading(paragraph, self._styles.definitions):
            return None
        return self.number_of(paragraph)


def unnumber_unlabeled(root: ET.Element, styles: Styles, lists: WordLists) -> int:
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
        if number is None or number not in lists.unlabeled:
            continue
        level = lists.levels.get((number, ilvl))
        if (
            level is not None
            and level.indent is not None
            and _ooxml.left_indent(paragraph.find(WORD + "pPr")) is None
        ):
            set_indent(paragraph, level.indent)
        _ooxml.turn_off_numbering(paragraph)
        count += 1
    return count


def join_split_lists(root: ET.Element, lists: WordLists, listed: dict[ET.Element, str]) -> int:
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
            number = lists.list_of(child) if child.tag == WORD + "p" else None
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


class _ListContent:
    """What goes in the open items of the lists of a document's body: *marks* has the steps
    that go before each block, as mark_list_content describes them."""

    def __init__(
        self,
        styles: Styles,
        lists: WordLists,
        boxed: Collection[ET.Element],
        listed: dict[ET.Element, str],
        numbers: dict[ET.Element, int],
        report: TransformReport,
    ) -> None:
        self._styles = styles
        self._lists = lists
        self._boxed = boxed
        self._listed = listed
        self._numbers = numbers
        self._report = report
        self.marks: dict[ET.Element, list[str]] = {}

    def read(self, body: ET.Element) -> None:
        """Find the blocks between the items of the lists in *body*."""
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
            found = self._item(node)
            if found is None:
                if attach and self._attached(node):
                    continue
                # Pandoc ends its list here.
                attach, head, steps = False, None, None
                if stack:
                    region.append(node)
                continue
            if region:
                if (
                    found.number in {open_item.number for open_item in stack}
                    and all(self._holdable(block) for block in region)
                    and self._place(region, stack, found)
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
            self.marks[node] = ["E" + "".join(found_steps)]

    def _item(self, node: ET.Element) -> _OpenItem | None:
        """*node* as an item of a Word list that Pandoc reads as one, with its level."""
        number = self._lists.list_of(node) if node.tag == WORD + "p" else None
        if number is None:
            return None
        try:
            ilvl = _ooxml.numbering_level(node, self._styles.definitions)
        except ConversionError:
            return None
        level = self._lists.levels.get((number, ilvl))
        if level is None or not ilvl.isdigit():
            return None
        indent = _ooxml.left_indent(node.find(WORD + "pPr"))
        if indent is None:
            indent = (
                level.indent if level.indent is not None else paragraph_indent(node, self._styles)
            )
        return _OpenItem(int(ilvl), level.abstract, number, indent)

    def _attached(self, node: ET.Element) -> bool:
        """Whether Pandoc reads *node* as a list paragraph, which joins the item before it."""
        if node.tag != WORD + "p" or _ooxml.pandoc_heading(node, self._styles.definitions):
            return False
        try:
            return _ooxml.numbering_reference(node, self._styles.definitions) is not None
        except ConversionError:
            return False

    def _holdable(self, node: ET.Element) -> bool:
        """Whether a list item can hold *node*: a table, or a paragraph that is no heading."""
        return node not in self._boxed and (
            node.tag == WORD + "tbl"
            or (
                node.tag == WORD + "p" and not _ooxml.pandoc_heading(node, self._styles.definitions)
            )
        )

    def _place(
        self, region: list[ET.Element], stack: list[_OpenItem], following: _OpenItem
    ) -> bool:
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
            if self._listed.get(block) in {open_item.number for open_item in stack}:
                stack.clear()
                steps.append((block, "BX"))
                continue
            if block.tag == WORD + "p" and not _ooxml.shows_content(block):
                # It shows nothing, as a paragraph that holds only a bookmark: wherever it goes,
                # the list goes on past it.
                steps.append((block, f"B{len(stack) - 1}"))
                continue
            target = self._target(block, stack)
            if target is None:
                if following.level > stack[0].level:
                    kind = "table" if block.tag == WORD + "tbl" else "paragraph"
                    first = next(block.iter(WORD + "p"), None)
                    where = place_of(first, self._numbers)
                    self._report.skipped(
                        "lists",
                        UNINDENTED_IN_LIST,
                        f"{where}: Word {kind} between items of a "
                        "list is not indented into the list; the items after it start a new list",
                    )
                stack.clear()
                steps.append((block, "BX"))
                continue
            steps.append((block, f"B{target}"))
            del stack[target + 1 :]
        if all(step == "BX" for _block, step in steps):
            return False
        self.marks[region[0]] = [f"R{depth}"]
        for block, step in steps:
            self.marks.setdefault(block, []).append(step)
        return True

    def _target(self, block: ET.Element, stack: list[_OpenItem]) -> int | None:
        """The index of the open item of *stack* that Word shows *block* in, if any."""
        if block.tag == WORD + "tbl":
            indent = table_indent(block, self._styles)
        else:
            indent = paragraph_indent(block, self._styles) or 0
        if indent is None:
            return None
        return next(
            (
                index
                for index in reversed(range(len(stack)))
                if (start := stack[index].indent) is not None
                and start <= indent + _INDENT_TOLERANCE
            ),
            None,
        )


def mark_list_content(
    root: ET.Element,
    styles: Styles,
    lists: WordLists,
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
    if body is None or not lists.levels:
        return
    content = _ListContent(styles, lists, boxed, listed, numbers, report)
    content.read(body)
    if not content.marks:
        return
    children: list[ET.Element] = []
    for child in body:
        for step in content.marks.get(child, []):
            paragraph = ET.Element(WORD + "p")
            paragraph.append(_ooxml.word_run(marker + step))
            children.append(paragraph)
        children.append(child)
    body[:] = children
