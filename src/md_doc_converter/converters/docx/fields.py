"""Word's fields: the parts of a document that Word works out, such as links and page numbers."""

from __future__ import annotations

import copy
import re
import unicodedata
import urllib.parse
import uuid
from collections import Counter
from collections.abc import Callable, Collection
from dataclasses import dataclass
from xml.etree import ElementTree as ET

from md_doc_converter.converters.docx import reference as _reference
from md_doc_converter.converters.docx.models import ConversionError
from md_doc_converter.converters.docx.ooxml import (
    MC,
    PACKAGE_REL,
    REL,
    TEXT_TAGS,
    WORD,
    XML_SPACE,
    paragraph_of,
    shows,
    split_run_children,
)


def _field_argument(match: re.Match[str] | None) -> str:
    """The argument, quoted or bare, that *match* found in a field's code; "" if it found none."""
    return "" if match is None else next(group for group in match.groups() if group is not None)


def _field_link(
    instruction: str, children: list[ET.Element], relationships: ET.Element
) -> ET.Element | None:
    if not re.match(r"^\s*HYPERLINK\b", instruction, re.IGNORECASE):
        return None
    local = re.search(r'\\l\s+(?:"([^"]*)"|(\S+))', instruction)
    external = re.match(r'^\s*HYPERLINK\s+(?:"([^"]*)"|([^\\\s]\S*))', instruction, re.IGNORECASE)
    if local is None and external is None:
        raise ConversionError(f"Cannot decode Word hyperlink field: {instruction!r}")
    # An empty argument, as in HYPERLINK "", names nothing. A link that names neither an
    # address nor a bookmark keeps only its text.
    address, anchor = _field_argument(external), _field_argument(local)
    link = ET.Element(WORD + "hyperlink")
    if address:
        relation_id = "docxField" + uuid.uuid4().hex
        ET.SubElement(
            relationships,
            PACKAGE_REL + "Relationship",
            {
                "Id": relation_id,
                "Target": f"{address}#{anchor}" if anchor else address,
                "TargetMode": "External",
                "Type": REL[1:-1] + "/hyperlink",
            },
        )
        link.set(REL + "id", relation_id)
    elif anchor:
        link.set(WORD + "anchor", anchor)
    # The ScreenTip, like a hyperlink element's w:tooltip, which Pandoc reads as the title.
    tip = re.search(r'\\o\s+"((?:\\.|[^"\\])*)"', instruction)
    if tip is not None:
        link.set(WORD + "tooltip", re.sub(r"\\(.)", r"\1", tip.group(1)))
    link.extend(children)
    return link


def _complex_fields(parent: ET.Element) -> list[tuple[int, int, str, list[ET.Element]]]:
    split_run_children(parent, frozenset({WORD + "fldChar"}), group_content=True)
    children = list(parent)
    fields: list[tuple[int, int, str, list[ET.Element]]] = []
    start: int | None = None
    separate: int | None = None
    depth = 0
    instructions: list[str] = []
    for index, child in enumerate(children):
        if child.tag != WORD + "r":
            continue
        for marker in child.findall(WORD + "fldChar"):
            kind = marker.get(WORD + "fldCharType")
            if kind == "begin":
                if depth == 0:
                    start, separate = index, None
                    instructions = []
                depth += 1
            elif kind == "separate" and depth == 1:
                separate = index
            elif kind == "end" and depth:
                depth -= 1
                if depth == 0 and start is not None and separate is not None:
                    fields.append(
                        (start, index + 1, "".join(instructions), children[separate + 1 : index])
                    )
        if depth:
            instructions.extend(node.text or "" for node in child.findall(WORD + "instrText"))
    return fields


def _redundant_page_reference(
    parent: ET.Element, instruction: str, relationships: ET.Element
) -> bool:
    if parent.tag != WORD + "hyperlink":
        return False
    match = re.match(r'\s*PAGEREF\s+(?:"([^"]*)"|(\S+))', instruction, re.IGNORECASE)
    if match is None:
        return False
    anchor = parent.get(WORD + "anchor", "")
    relation_id = parent.get(REL + "id")
    if relation_id is not None:
        relation = next((node for node in relationships if node.get("Id") == relation_id), None)
        if relation is None:
            return False
        target = _reference.split_uri(relation.get("Target", ""))
        if target.path or target.scheme or target.netloc or target.query:
            return False
        anchor = anchor or urllib.parse.unquote(target.fragment)
    return bool(anchor) and anchor == (match.group(1) or match.group(2))


_ZERO_WIDTH = frozenset(
    WORD + name for name in ("bookmarkStart", "bookmarkEnd", "proofErr", "permStart", "permEnd")
)


def _trim_page_leader(parent: ET.Element, end: int) -> None:
    """Remove the tabs and spaces that lead up to ``parent[end]``, such as a TOC tab leader."""
    for child in reversed(list(parent)[:end]):
        if child.tag in _ZERO_WIDTH:
            continue
        if child.tag != WORD + "r":
            return
        for node in reversed([node for node in child if node.tag != WORD + "rPr"]):
            if node.tag == WORD + "lastRenderedPageBreak":
                continue
            if node.tag == WORD + "tab" or (
                node.tag == WORD + "t" and not (node.text or "").strip()
            ):
                child.remove(node)
                continue
            if node.tag == WORD + "t":
                node.text = (node.text or "").rstrip()
            return


def normalize_hyperlink_fields(
    root: ET.Element, relationships: ET.Element
) -> tuple[list[str], int]:
    """Decode hyperlink fields and drop the page numbers of table-of-contents links.

    A table-of-contents entry is a hyperlink to a bookmark that also holds a PAGEREF to the
    same bookmark. Its Word page number means nothing in Markdown, so the field is removed
    with the tab leader before it. A field that cannot be decoded is left as it is and
    reported. Return the problems and the number of page numbers dropped.
    """
    problems: list[str] = []
    dropped = 0
    for parent in root.iter():
        for simple in list(parent.findall(WORD + "fldSimple")):
            instruction = simple.get(WORD + "instr", "")
            position = list(parent).index(simple)
            try:
                if _redundant_page_reference(parent, instruction, relationships):
                    del parent[position]
                    _trim_page_leader(parent, position)
                    dropped += 1
                    continue
                replacement = _field_link(instruction, list(simple), relationships)
            except ConversionError as error:
                problems.append(str(error))
                continue
            if replacement is not None:
                parent[position : position + 1] = [replacement]
    for parent in root.iter():
        if parent.tag not in {WORD + "p", WORD + "hyperlink"}:
            continue
        replacements: list[tuple[int, int, list[ET.Element]]] = []
        for start, end, instruction, cached in _complex_fields(parent):
            try:
                if _redundant_page_reference(parent, instruction, relationships):
                    replacements.append((start, end, []))
                elif parent.tag == WORD + "p":
                    replacement = _field_link(instruction, cached, relationships)
                    if replacement is not None:
                        replacements.append((start, end, [replacement]))
            except ConversionError as error:
                problems.append(str(error))
        for start, end, replacement_nodes in reversed(replacements):
            parent[start:end] = replacement_nodes
            if not replacement_nodes:
                _trim_page_leader(parent, start)
                dropped += 1
    return problems, dropped


_REFERENCE_FIELD = re.compile(
    r'\s*(?:NOTE|PAGE)?REF\s+(?:"([^"]*)"|(\S+))(.*)', re.IGNORECASE | re.DOTALL
)


def _missing_reference(instruction: str, bookmarks: Collection[str]) -> str | None:
    match = _REFERENCE_FIELD.fullmatch(instruction)
    if match is None or not re.search(r"\\h\b", match.group(3)):
        return None
    name = match.group(1) or match.group(2) or ""
    return None if name in bookmarks else name


def unlink_missing_references(root: ET.Element, bookmarks: Collection[str]) -> list[str]:
    """Flatten hyperlinked cross-references to missing bookmarks to their cached text."""
    missing: list[str] = []
    simple = [
        (parent, field) for parent in root.iter() for field in parent.findall(WORD + "fldSimple")
    ]
    # Inner fields first, so an outer field moves already-flattened content.
    for parent, field in reversed(simple):
        name = _missing_reference(field.get(WORD + "instr", ""), bookmarks)
        if name is not None:
            position = list(parent).index(field)
            parent[position : position + 1] = list(field)
            missing.append(name)
    missing.reverse()
    for parent in list(root.iter()):
        if parent.tag not in {WORD + "p", WORD + "hyperlink"}:
            continue
        names: list[str] = []
        for start, end, instruction, cached in reversed(_complex_fields(parent)):
            name = _missing_reference(instruction, bookmarks)
            if name is not None:
                parent[start:end] = cached
                names.append(name)
        missing.extend(reversed(names))
    return missing


def linked_bookmarks(root: ET.Element) -> set[str]:
    r"""The bookmarks that Word links to: those of hyperlinks to a place in the document, such
    as table-of-contents entries, and of cross-reference fields with the \h switch."""
    names = {
        link.get(WORD + "anchor", "")
        for link in root.iter(WORD + "hyperlink")
        if link.get(REL + "id") is None
    }
    for parent in list(root.iter()):
        if parent.tag not in {WORD + "p", WORD + "hyperlink"}:
            continue
        for _start, _end, instruction, _cached in _complex_fields(parent):
            match = _REFERENCE_FIELD.fullmatch(instruction)
            if match is not None and re.search(r"\\h\b", match.group(3)):
                names.add(match.group(1) or match.group(2) or "")
    return names - {""}


# What Word shows for an unchecked and a checked check box form field.
CHECK_BOXES = ("\u2610", "\u2612")


def _checked(box: ET.Element) -> bool:
    """Whether the w:checkBox of a check box form field is checked, else its default."""
    for name in ("checked", "default"):
        setting = box.find(WORD + name)
        if setting is not None:
            return setting.get(WORD + "val", "1").casefold() not in {"0", "false", "off"}
    return False


def form_check_boxes(root: ET.Element) -> int:
    """Write each check box form field as the box that Word shows, checked or not.

    Such a field, FORMCHECKBOX, has no result for Pandoc to keep: Word draws the box
    (https://github.com/jgm/pandoc/issues/11990). Return how many there were.
    """
    count = 0
    for parent in list(root.iter()):
        if parent.find(f"./{WORD}r/{WORD}fldChar") is None:
            continue
        split_run_children(parent, frozenset({WORD + "fldChar"}), group_content=True)
        children = list(parent)
        boxes: list[tuple[int, int, bool, ET.Element]] = []
        depth = 0
        start: tuple[int, ET.Element] | None = None
        for index, child in enumerate(children):
            if child.tag != WORD + "r":
                continue
            for marker in child.findall(WORD + "fldChar"):
                kind = marker.get(WORD + "fldCharType")
                if kind == "begin":
                    box = marker.find(f"./{WORD}ffData/{WORD}checkBox")
                    if depth == 0 and box is not None:
                        start = (index, box)
                    depth += 1
                elif kind == "end" and depth:
                    depth -= 1
                    if depth == 0 and start is not None:
                        boxes.append((start[0], index + 1, _checked(start[1]), children[start[0]]))
                        start = None
        for first, end, checked, begin in reversed(boxes):
            shown = ET.Element(WORD + "r")
            properties = begin.find(WORD + "rPr")
            if properties is not None:
                shown.append(copy.deepcopy(properties))
            ET.SubElement(shown, WORD + "t").text = CHECK_BOXES[checked]
            parent[first:end] = [shown]
            count += 1
    return count


def unlink_page_references(root: ET.Element) -> int:
    r"""Keep the page number that each PAGEREF field shows as text; return how many.

    A page number means nothing in Markdown, so it does not become a link, as Pandoc would
    make one with the \h switch. The table of contents loses its page numbers before this.
    """
    count = 0
    for parent in list(root.iter()):
        if parent.tag not in {WORD + "p", WORD + "hyperlink"}:
            continue
        for start, end, instruction, cached in reversed(_complex_fields(parent)):
            if re.match(r"\s*PAGEREF\b", instruction, re.IGNORECASE):
                parent[start:end] = cached
                count += 1
    return count


def _field_character(kind: str) -> ET.Element:
    run = ET.Element(WORD + "r")
    ET.SubElement(run, WORD + "fldChar", {WORD + "fldCharType": kind})
    return run


def expand_simple_fields(root: ET.Element) -> int:
    """Rewrite each simple field as the equivalent complex field; return how many.

    The steps after it read only complex fields: they keep a page reference's number as text,
    repair the fields that Pandoc cannot close, and report the SEQ and REF fields whose results
    show nothing or 0.
    """
    simple = [
        (parent, field) for parent in root.iter() for field in parent.findall(WORD + "fldSimple")
    ]
    # Inner fields first, so an outer field moves already-expanded content.
    for parent, field in reversed(simple):
        begin = _field_character("begin")
        data = field.find(WORD + "fldData")
        if data is not None:
            field.remove(data)
            begin[0].append(data)
        instruction = ET.Element(WORD + "r")
        ET.SubElement(instruction, WORD + "instrText", {XML_SPACE: "preserve"}).text = field.get(
            WORD + "instr", ""
        )
        position = list(parent).index(field)
        parent[position : position + 1] = [
            begin,
            instruction,
            _field_character("separate"),
            *field,
            _field_character("end"),
        ]
    return len(simple)


@dataclass
class _Field:
    """A field: its begin, whether that is in another field's code, the nodes of its own code and
    of its result, other fields' marks aside, and its separator and end, if it has them."""

    begin: ET.Element
    nested: bool
    instructions: list[ET.Element]
    result: list[ET.Element]
    separate: ET.Element | None = None
    end: ET.Element | None = None

    @property
    def code(self) -> str:
        return "".join(node.text or "" for node in self.instructions)


def _remove_field_mark(mark: ET.Element, parents: dict[ET.Element, ET.Element]) -> None:
    """Remove a field character or instruction, and its run if nothing else is left in it."""
    run = parents.get(mark)
    if run is None or not any(child is mark for child in run):
        return
    run.remove(mark)
    container = parents.get(run)
    if (
        run.tag == WORD + "r"
        and container is not None
        and all(child.tag == WORD + "rPr" for child in run)
        and any(child is run for child in container)
    ):
        container.remove(run)


def _shown(root: ET.Element) -> list[ET.Element]:
    """Document order, without deleted content or mc:Choice alternatives."""
    skipped = {WORD + "del", WORD + "moveFrom", MC + "Choice"}
    result: list[ET.Element] = []
    pending = [root]
    while pending:
        node = pending.pop()
        result.append(node)
        pending.extend(child for child in reversed(list(node)) if child.tag not in skipped)
    return result


def _fields(root: ET.Element) -> tuple[list[_Field], list[ET.Element]]:
    """The fields that Word shows, in the order they end, so that a field in another one comes
    first, and then those that never end; and the separators and ends outside any field."""
    ended: list[_Field] = []
    open_fields: list[_Field] = []
    stray: list[ET.Element] = []
    for node in _shown(root):
        kind = node.get(WORD + "fldCharType") if node.tag == WORD + "fldChar" else None
        current = open_fields[-1] if open_fields else None
        in_code = current is not None and current.separate is None
        if kind == "begin":
            open_fields.append(_Field(node, in_code, [], []))
        elif node.tag == WORD + "instrText":
            if current is not None and in_code:
                current.instructions.append(node)
        elif kind == "separate" and current is not None and in_code:
            current.separate = node
        elif kind == "end" and current is not None:
            current.end = node
            ended.append(open_fields.pop())
        elif kind in {"separate", "end"}:
            stray.append(node)
        else:
            for holder in open_fields:
                if holder.separate is not None:
                    holder.result.append(node)
    return ended + open_fields, stray


def _keywordless(instruction: str) -> bool:
    """Whether a field's own code names no field, as when it is empty or only switches.

    Word calls such a field empty and shows nothing of it, not even its result.
    """
    return not instruction.strip() or instruction.lstrip().startswith("\\")


def _drop_field_result(
    separate: ET.Element, end: ET.Element, parents: dict[ET.Element, ET.Element]
) -> bool:
    """Remove what a field shows, between its separator and its end, keeping bookmarks and the
    other marks that show nothing; return False, removing nothing, unless both are in runs of
    one container, such as a paragraph."""
    first, last = parents.get(separate), parents.get(end)
    container = None if first is None else parents.get(first)
    if container is None or last is None or parents.get(last) is not container:
        return False
    split_run_children(container, frozenset({WORD + "fldChar"}), group_content=True)
    children = list(container)
    for child in children:
        parents[child] = container
        for node in child:
            parents[node] = child
    start = next((index for index, child in enumerate(children) if parents[separate] is child), -1)
    stop = next((index for index, child in enumerate(children) if parents[end] is child), -1)
    if start < 0 or stop < start:
        return False
    for child in children[start + 1 : stop]:
        if child.tag not in _ZERO_WIDTH:
            position = list(container).index(child)
            container[position : position + 1] = [
                node for node in child.iter() if node.tag in _ZERO_WIDTH
            ]
    return True


def repair_fields(root: ET.Element) -> tuple[Counter[str], list[ET.Element]]:
    """Reduce the Word fields that Pandoc cannot close to their cached text; count by kind, and
    list the paragraphs where results that Word does not show, but that stay, start.

    Pandoc ignores a field separator or end that does not match its open field. The field then
    stays open, and each later numbered paragraph's text moves into the next paragraph
    (https://github.com/jgm/pandoc/issues/11938). Fields that never end, and fields spanning
    paragraphs, such as a table of contents, are unwrapped to their cached text; hyperlink
    fields keep their link. A field inside another field's instruction, which Word does not
    show, is removed, as are separators and ends outside any field. A field whose own code
    names no field, as when it is empty or only switches, shows nothing in Word, so its cached
    result goes too when it is in one paragraph. One that spans paragraphs, whose removal would
    join them, or that a hyperlink splits, stays, and is listed when it shows something.
    """
    parents = {child: parent for parent in root.iter() for child in parent}
    fields, stray = _fields(root)
    # Word and Pandoc ignore these.
    marks = list(stray)
    counts = Counter({"stray field mark(s) removed": len(stray)} if stray else {})
    nested: list[tuple[_Field, ET.Element]] = []
    hidden: list[tuple[_Field, ET.Element]] = []
    kept: list[ET.Element] = []

    def unwrap(current: _Field) -> None:
        marks.extend([current.begin, *current.instructions])
        marks.extend(node for node in (current.separate, current.end) if node is not None)
        counts["field(s) unwrapped"] += 1

    def keep(current: _Field) -> None:
        """List where the result of a field that Word does not show starts, if it shows
        something, and unwrap the field."""
        if current.separate is not None:
            start = paragraph_of(current.separate, parents)
            if start is not None and any(map(shows, current.result)):
                kept.append(start)
        unwrap(current)

    for current in fields:
        end = current.end
        if end is None:
            continue
        if current.nested:
            nested.append((current, end))
        elif (
            _keywordless(current.code)
            and current.separate is not None
            and paragraph_of(current.separate, parents) is paragraph_of(end, parents)
        ):
            hidden.append((current, end))
        elif not current.code.strip() or (
            paragraph_of(current.begin, parents) is not paragraph_of(end, parents)
            and not re.match(r"\s*HYPERLINK\b", current.code, re.IGNORECASE)
        ):
            if _keywordless(current.code):
                keep(current)
            else:
                unwrap(current)
    for current in fields:
        if current.end is None:
            unwrap(current)
    # Inner fields end first; removing them keeps an outer field's first and last runs.
    for current, end in nested:
        first, last = parents[current.begin], parents[end]
        container = parents.get(first)
        if container is None or container is not parents.get(last):
            unwrap(current)
            continue
        children = list(container)
        if first not in children or last not in children:
            unwrap(current)
            continue
        del container[children.index(first) : children.index(last) + 1]
        counts["field(s) in an instruction removed"] += 1
    for current, end in hidden:
        if current.separate is None or not _drop_field_result(current.separate, end, parents):
            keep(current)
            continue
        marks.extend([current.begin, *current.instructions, current.separate, end])
        counts["field result(s) that Word does not show removed"] += 1
    for mark in marks:
        _remove_field_mark(mark, parents)
    return counts, kept


_SEQUENCE = re.compile(r"\s*SEQ\b", re.IGNORECASE)
# A cross-reference to a paragraph's number: a REF field with the \n, \r or \w switch.
_PARAGRAPH_NUMBER = re.compile(
    r'\s*REF\s+(?:"[^"]*"|\S+)(?=.*\\[nrw]\b)', re.IGNORECASE | re.DOTALL
)


def _paragraphs_with(root: ET.Element, chosen: Callable[[_Field], bool]) -> list[ET.Element]:
    """The paragraph where each field that is *chosen* begins."""
    parents = {child: parent for parent in root.iter() for child in parent}
    fields, _stray = _fields(root)
    begins = (paragraph_of(current.begin, parents) for current in fields if chosen(current))
    return [paragraph for paragraph in begins if paragraph is not None]


def empty_sequences(root: ET.Element) -> list[ET.Element]:
    r"""The paragraph of each SEQ field, such as the number of a caption, whose cached result
    shows nothing.

    Word shows a field's cached result, which Word fills in when it updates the field. Until
    then, a caption's number can show nothing, as in "Figure 3-: Clock tree". A field with the
    \h switch, which hides its result, as to restart a numbering, shows nothing by design.
    """

    def shows_nothing(current: _Field) -> bool:
        return (
            _SEQUENCE.match(current.code) is not None
            and re.search(r"\\h\b", current.code) is None
            and not any(map(shows, current.result))
        )

    return _paragraphs_with(root, shows_nothing)


def zero_paragraph_references(root: ET.Element) -> list[ET.Element]:
    r"""The paragraph of each cross-reference to a paragraph's number, a REF field with the \n,
    \r or \w switch, whose cached result is 0.

    Word gives 0 as the number of a paragraph that has none, as when the heading that a
    cross-reference refers to has lost its number.
    """

    def shows_zero(current: _Field) -> bool:
        text = "".join(node.text or "" for node in current.result if node.tag in TEXT_TAGS)
        # Word can put a left-to-right mark, which shows nothing, before the number.
        text = "".join(letter for letter in text if unicodedata.category(letter) != "Cf")
        return text.strip() == "0" and _PARAGRAPH_NUMBER.match(current.code) is not None

    return _paragraphs_with(root, shows_zero)
