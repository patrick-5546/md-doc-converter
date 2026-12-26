"""What the steps of the preparation share: the parts and styles of the copy, and where its
paragraphs and tables are.
"""

from __future__ import annotations

import copy
import re
from collections.abc import Collection
from dataclasses import dataclass
from xml.etree import ElementTree as ET

from md_doc_converter.converters.docx import ooxml as _ooxml
from md_doc_converter.converters.docx.ooxml import (
    IMAGE_CONTAINERS,
    TEXT_BOX_CONTENT,
    TEXT_TAGS,
    WORD,
)

NOTE_REFERENCES = {
    WORD + "footnote": WORD + "footnoteReference",
    WORD + "endnote": WORD + "endnoteReference",
}
# Range markup, which shows nothing.
RANGE_MARKUP = frozenset(
    WORD + name
    for name in (
        "bookmarkStart",
        "bookmarkEnd",
        "commentRangeStart",
        "commentRangeEnd",
        "permStart",
        "permEnd",
        "proofErr",
        "moveFromRangeStart",
        "moveFromRangeEnd",
        "moveToRangeStart",
        "moveToRangeEnd",
    )
)


@dataclass
class Part:
    """A part of the prepared copy that Pandoc reads text from: the document or its notes."""

    name: str
    root: ET.Element
    relationships: ET.Element


class Styles:
    """The prepared copy's styles, with those that the preparation adds."""

    def __init__(self, styles: ET.Element) -> None:
        self.root = copy.deepcopy(styles)
        self.definitions = {
            node.get(WORD + "styleId", ""): node for node in self.root.findall(WORD + "style")
        }
        self._added: dict[tuple[str, str], str] = {}

    def names(self, paragraph: ET.Element) -> list[str]:
        """The names, in lowercase, of *paragraph*'s style and of those that it is based on."""
        return _ooxml.style_names(paragraph, self.definitions)

    def style(self, kind: str, name: str) -> str:
        """The id of a style of *kind* named *name* that the preparation adds."""
        if (kind, name) not in self._added:
            base = "DocxToMd" + re.sub(r"\W", "", name.title())
            identity = next(
                candidate
                for candidate in (base, *(f"{base}{number}" for number in range(1, 99)))
                if candidate not in self.definitions
            )
            definition = ET.SubElement(
                self.root, WORD + "style", {WORD + "type": kind, WORD + "styleId": identity}
            )
            ET.SubElement(definition, WORD + "name", {WORD + "val": name})
            self.definitions[identity] = definition
            self._added[kind, name] = identity
        return self._added[kind, name]

    @property
    def changed(self) -> bool:
        return bool(self._added)


def place_of(paragraph: ET.Element | None, numbers: dict[ET.Element, int]) -> str:
    """Where a warning says that *paragraph* is."""
    return f"paragraph {numbers[paragraph] + 1}" if paragraph in numbers else "the document"


def shows_text(paragraph: ET.Element) -> bool:
    """Whether the paragraph shows text, other than that of the text boxes anchored to it."""
    return any(
        node.tag == WORD + "sym" or (node.tag in TEXT_TAGS and (node.text or "").strip())
        for node in _ooxml.scoped_iter(paragraph)
    )


def has_picture(paragraph: ET.Element) -> bool:
    return any(node.tag in IMAGE_CONTAINERS for node in _ooxml.scoped_iter(paragraph))


def make_plain_paragraph(paragraph: ET.Element) -> None:
    """Drop the paragraph's style, outline level, and numbering, so it is a plain paragraph."""
    properties = paragraph.find(WORD + "pPr")
    if properties is None:
        return
    for name in ("pStyle", "outlineLvl", "numPr"):
        for node in properties.findall(WORD + name):
            properties.remove(node)


def set_style(paragraph: ET.Element, identity: str) -> None:
    properties = paragraph.find(WORD + "pPr")
    if properties is None:
        properties = ET.Element(WORD + "pPr")
        paragraph.insert(0, properties)
    for node in properties.findall(WORD + "pStyle"):
        properties.remove(node)
    properties.insert(0, ET.Element(WORD + "pStyle", {WORD + "val": identity}))


def set_indent(paragraph: ET.Element, twips: int) -> None:
    """Give *paragraph* the left indent *twips*, which says only where Word shows it: the
    preparation takes every indent out of the copy that Pandoc reads."""
    properties = paragraph.find(WORD + "pPr")
    if properties is None:
        properties = ET.Element(WORD + "pPr")
        paragraph.insert(0, properties)
    for indent in properties.findall(WORD + "ind"):
        properties.remove(indent)
    ET.SubElement(properties, WORD + "ind", {WORD + "left": str(twips)})


def paragraph_indent(paragraph: ET.Element, styles: Styles) -> int | None:
    """The left indent of *paragraph*, in twips: its own, else its style chain's."""
    styled = _ooxml.style_chain(_ooxml.style_of(paragraph), styles.definitions)
    for holder in (paragraph, *(style for _identity, style in styled)):
        if (indent := _ooxml.left_indent(holder.find(WORD + "pPr"))) is not None:
            return indent
    return None


def _table_property(table: ET.Element, styles: Styles, name: str) -> ET.Element | None:
    """The table property w:*name* of *table*: its own, else its table style chain's."""
    style = table.find(f"./{WORD}tblPr/{WORD}tblStyle")
    identity = None if style is None else style.get(WORD + "val")
    styled = _ooxml.style_chain(identity, styles.definitions)
    for holder in (table, *(style for _identity, style in styled)):
        if (found := holder.find(f"./{WORD}tblPr/{WORD}{name}")) is not None:
            return found
    return None


def table_indent(table: ET.Element, styles: Styles) -> int | None:
    """Where *table* starts, in twips from the margin; None if it floats, or Word centers it or
    aligns it right."""
    if table.find(f"./{WORD}tblPr/{WORD}tblpPr") is not None:
        return None
    alignment = _table_property(table, styles, "jc")
    if alignment is not None and alignment.get(WORD + "val") in {"center", "right", "end"}:
        return None
    indent = _table_property(table, styles, "tblInd")
    if indent is None or indent.get(WORD + "type") == "nil":
        return 0
    value = indent.get(WORD + "w", "")
    if indent.get(WORD + "type", "dxa") != "dxa" or not re.fullmatch(r"-?[0-9]+", value):
        return None
    return int(value)


def paragraph_numbers(
    root: ET.Element, notes: Collection[ET.Element] = ()
) -> dict[ET.Element, int]:
    """Each paragraph's index in document order outside text boxes, which warnings name it by;
    one in a text box or a note of *notes* has the index of the paragraph that holds the text
    box or the note's reference, where Word numbers the note's fields."""
    numbers = {
        paragraph: index for index, paragraph in enumerate(_ooxml.scoped_iter(root, WORD + "p"))
    }
    referred = {
        (NOTE_REFERENCES[note.tag], note.get(WORD + "id")): note
        for part in notes
        for note in part
        if note.tag in NOTE_REFERENCES
    }
    for paragraph, index in list(numbers.items()):
        held = list(paragraph.iter(TEXT_BOX_CONTENT))
        for tag in NOTE_REFERENCES.values():
            held.extend(
                note
                for reference in paragraph.iter(tag)
                if (note := referred.get((tag, reference.get(WORD + "id")))) is not None
            )
        for container in held:
            for inner in container.iter(WORD + "p"):
                numbers.setdefault(inner, index)
    return numbers
