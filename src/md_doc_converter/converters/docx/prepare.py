"""Prepare a private copy of a Word document so that Pandoc reads it as docx-to-md converts it.

Pandoc reads Word well, but not everything as docx-to-md converts it. The copy shows the
document with every change accepted, keeps the text that fields and text boxes show, drops
hidden text, and says in terms Pandoc reads which paragraphs are headings, code and plain
text, and which image file each picture shows. The footnotes and endnotes get the same steps,
except those for headings, text boxes, the pictures' files and the content between
list items. The source document is never changed.
"""

from __future__ import annotations

import copy
import os
import posixpath
import re
import urllib.parse
import uuid
import zipfile
from collections.abc import Callable, Collection
from dataclasses import dataclass, field, replace
from pathlib import Path, PurePosixPath
from xml.etree import ElementTree as ET

from md_doc_converter.converters.docx import media as _media
from md_doc_converter.converters.docx import ooxml as _ooxml
from md_doc_converter.converters.docx import publication as _publication
from md_doc_converter.converters.docx import reference as _reference
from md_doc_converter.converters.docx import tables as _tables
from md_doc_converter.converters.docx.diagnostics import TransformReport, describe, transform
from md_doc_converter.converters.docx.models import (
    ConversionError,
    ConversionPaths,
    WordPackage,
    relationships_part_of,
)
from md_doc_converter.converters.docx.ooxml import (
    DRAWING,
    IMAGE_CONTAINERS,
    IMAGE_NODES,
    REL,
    SVG_DRAWING,
    TEXT_BOX_CONTENT,
    VML,
    WORD,
    XML_SPACE,
)
from md_doc_converter.markdown import file_paths

# The media files of the prepared copy: one per picture, so that Pandoc's image says which.
IMAGE_PREFIX = "docx-to-md-image-"
MISSING_BOOKMARK = "link to a missing Word bookmark; kept as plain text"
_EMPTY_HEADING = "Word heading has no text; omitted"
_EMPTY_TABLE = "Word table is empty; omitted"
_HIDDEN_RESULT = "Word field without a field name holds what Word does not show; kept"
EMPTY_SEQUENCE = "Word caption number shows nothing until the fields are updated"
UNLISTED_CAPTION = (
    "Word caption missing from its table of figures; update the table of figures in Word"
)
RENUMBERED_CAPTION = (
    "Word table of figures numbers a caption differently; update the table of figures in Word"
)
ZERO_REFERENCE = (
    "Word cross-reference to a paragraph number shows 0; insert the cross-reference again in Word"
)
_PICTURE_HEADING = "Word heading has only a picture; kept as a paragraph"
_LISTED_HEADING = "Word numbers this outline-level heading as a list item; kept as a list item"
SKIPPED_LEVEL = "Word heading skips a level; kept at its level"
HEADING_NUMBERS = (
    "Word heading numbers are not kept; text such as 'See section 1.1' may match no heading"
)
_TITLE_NOT_FIRST = "the Word title is not a paragraph before the first heading; kept as written"
_NO_LEVEL_LEFT = "a level 6 heading has no Markdown level left below the title; kept as a paragraph"
_MOVED_DOWN = "heading(s) moved down one level"
_UNLABELED_ITEMS = "Word list paragraph(s) without a number or bullet kept as paragraphs"
_LIST_GAPS = "empty paragraph(s) inside a Word list omitted"
# The text that starts each paragraph that tells the tree where a table or paragraph between
# the items of a Word list goes.
LIST_MARKER = "DOCXTOMDLIST"
# The text of the runs that mark each Word phonetic guide, a ruby, for the tree.
RUBY_MARKER = "DOCXTOMDRUBY"
# The text of each heading that has Pandoc count, in its Word list, a numbered heading made a
# paragraph; the tree removes them.
COUNTER_MARKER = "DOCXTOMDCOUNTER"
IMPORTED_DOCUMENT = (
    "Word imported document (altChunk): not converted; omitted; save the document in Word"
)
UNINDENTED_IN_LIST = (
    "Word table or paragraph between items of a list is not indented into the list; "
    "the items after it start a new list"
)
# How far left of a list item's text a table or paragraph may start and still be inside the
# item, in twips: one point, more than Word's rounding leaves of an indent typed in other
# units, such as 1.25 cm against a list level's half inch.
_INDENT_TOLERANCE = 20
# The names Word gives the bookmarks that its tables of contents and cross-references lead to.
_FIELD_BOOKMARKS = ("_Toc", "_Ref")
DRIFTED_BOOKMARK = (
    "Word table-of-contents or cross-reference bookmark starts before the paragraph it marks"
)
_TEXT_TAGS = frozenset(
    {WORD + "t", "{http://schemas.openxmlformats.org/officeDocument/2006/math}t"}
)
# Paragraph styles that Pandoc reads as metadata when they lead the document.
_METADATA_STYLES = frozenset({"title", "subtitle", "author", "date", "abstract"})
# The parts that Pandoc reads Word's footnotes and endnotes from, whatever the relationships say.
_NOTES_PARTS = ("word/footnotes.xml", "word/endnotes.xml")
_NOTE_REFERENCES = {
    WORD + "footnote": WORD + "footnoteReference",
    WORD + "endnote": WORD + "endnoteReference",
}
# Paragraph styles that make Pandoc take the paragraph as the caption of a table or picture
# beside it, away from its place.
_CAPTION_STYLES = frozenset({"caption", "table caption", "image caption"})
_CODE_BLOCK_STYLE = "Source Code"
_CODE_STYLE = "Verbatim Char"
_CODE_SPAN_BREAKS = frozenset({WORD + "br", WORD + "cr", *_NOTE_REFERENCES.values()})
# A paragraph holding any of these is not a code line: they are converted on their own.
_NOT_CODE = frozenset(
    {
        WORD + "hyperlink",
        WORD + "fldChar",
        WORD + "fldSimple",
        WORD + "instrText",
        *_NOTE_REFERENCES.values(),
        *IMAGE_CONTAINERS,
        "{http://schemas.openxmlformats.org/officeDocument/2006/math}oMath",
    }
)
# Range markup, which shows nothing.
_RANGE_MARKUP = frozenset(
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
_RUN_WRAPPERS = frozenset(
    {WORD + "smartTag", WORD + "customXml", WORD + "sdt", WORD + "sdtContent"}
)
_TEXT_BOX_CONSEQUENCE = "its text is kept after its paragraph"
# A drawing of shapes and text boxes: one that groups its shapes, VML's or DrawingML's, or
# draws them on a canvas. Its text boxes are labels, which only the picture of the whole
# places.
_SHAPE_GROUPS = frozenset(
    {
        VML + "group",
        "{http://schemas.microsoft.com/office/word/2010/wordprocessingGroup}wgp",
        "{http://schemas.microsoft.com/office/word/2010/wordprocessingCanvas}wpc",
    }
)
_DIAGRAM = "Word drawing of shapes and text boxes: no picture of the whole"


@dataclass(frozen=True)
class PreparedImage:
    """A picture of the prepared copy: the package part it shows, and its alt text."""

    part: str
    alt_text: str | None
    # The Word paragraph that holds it, counted from 0, for warnings.
    paragraph_index: int
    from_caption: bool = False


@dataclass
class PreparedDocument:
    path: Path
    # By the name of the media file that the picture shows in the prepared copy.
    images: dict[str, PreparedImage] = field(default_factory=dict[str, PreparedImage])
    # The text that starts the paragraph of links to each Word bookmark, in this order, which
    # the copy ends with when it has bookmarks.
    probe: str = ""
    bookmarks: list[str] = field(default_factory=list[str])
    # The text that starts each paragraph that marks a table or paragraph between the items of
    # a list for the tree, which removes them all.
    list_marker: str = ""
    ruby_marker: str = ""
    counter_marker: str = ""


@dataclass
class _Part:
    """A part of the prepared copy that Pandoc reads text from: the document or its notes."""

    name: str
    root: ET.Element
    relationships: ET.Element


def _read_notes(package: WordPackage, report: TransformReport) -> list[_Part]:
    """The parts of Word's footnotes and endnotes. One that cannot be read, such as one nested
    too deeply, stays as it is, for Pandoc to read if it can."""
    notes: list[_Part] = []
    for name in _NOTES_PARTS:
        if name not in package.parts:
            continue
        relationships_part = relationships_part_of(name)
        relationships = package.parts.get(relationships_part)
        reading = name
        try:
            root = _ooxml.read_xml(name, package.parts[name])
            reading = relationships_part
            links = (
                ET.Element(_ooxml.PACKAGE_REL + "Relationships")
                if relationships is None
                else _ooxml.read_xml(relationships_part, relationships)
            )
        except ET.ParseError as error:
            report.warn(
                f"Could not prepare {reading}: {error}; left for Pandoc to read",
                kind="Word notes could not be prepared; left for Pandoc to read",
            )
            continue
        notes.append(_Part(name, root, links))
    return notes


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


class _Styles:
    """The prepared copy's styles, with those that the preparation adds."""

    def __init__(self, styles: ET.Element) -> None:
        self.root = copy.deepcopy(styles)
        self.definitions = {
            node.get(WORD + "styleId", ""): node for node in self.root.findall(WORD + "style")
        }
        self._added: dict[tuple[str, str], str] = {}

    def name(self, identity: str) -> str | None:
        definition = self.definitions.get(identity)
        label = None if definition is None else definition.find(WORD + "name")
        return None if label is None else label.get(WORD + "val")

    def chain(self, identity: str | None) -> list[str]:
        """The names of the style *identity* and of those it is based on, in lowercase."""
        names: list[str] = []
        seen: set[str] = set()
        while identity is not None and identity not in seen:
            seen.add(identity)
            definition = self.definitions.get(identity)
            if definition is None:
                break
            names.append((self.name(identity) or identity).casefold())
            parent = definition.find(WORD + "basedOn")
            identity = None if parent is None else parent.get(WORD + "val")
        return names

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


def rebase_link(target: str, paths: ConversionPaths) -> str:
    """A local link of the Word document, made relative to the Markdown output.

    A link to a file that does not exist stays as Word wrote it: rebased, it would name the
    folders of the machine that converted the document. So does one to a file on another
    computer's share, which is not looked at. One to a file that no relative path leads to, as
    on Windows from another drive or network share, names its absolute path.
    """
    parsed = _reference.split_uri(target)
    if parsed.scheme or parsed.netloc or not parsed.path:
        return target
    target_path = paths.source_entry.parent / file_paths.file_path(parsed.path)
    if paths.elsewhere(target_path):
        return target
    if target_path.resolve() == paths.source or _publication.same_file(target_path, paths.source):
        return urllib.parse.urlunsplit(("", "", "", parsed.query, parsed.fragment))
    if not target_path.exists():
        return target
    try:
        relative = os.path.relpath(target_path.resolve(), paths.output.parent)
    except ValueError:
        absolute = file_paths.url_path(str(target_path.resolve()))
        return urllib.parse.urlunsplit(("", "", absolute, parsed.query, parsed.fragment))
    return urllib.parse.urlunsplit(
        (
            "",
            "",
            urllib.parse.quote(Path(relative).as_posix(), safe="/"),
            parsed.query,
            parsed.fragment,
        )
    )


def _shows_text(paragraph: ET.Element) -> bool:
    """Whether the paragraph shows text, other than that of the text boxes anchored to it."""
    return any(
        node.tag == WORD + "sym" or (node.tag in _TEXT_TAGS and (node.text or "").strip())
        for node in _ooxml.scoped_iter(paragraph)
    )


def _has_picture(paragraph: ET.Element) -> bool:
    return any(node.tag in IMAGE_CONTAINERS for node in _ooxml.scoped_iter(paragraph))


def _make_plain_paragraph(paragraph: ET.Element) -> None:
    """Drop the paragraph's style, outline level, and numbering, so it is a plain paragraph."""
    properties = paragraph.find(WORD + "pPr")
    if properties is None:
        return
    for name in ("pStyle", "outlineLvl", "numPr"):
        for node in properties.findall(WORD + name):
            properties.remove(node)


def _set_style(paragraph: ET.Element, identity: str) -> None:
    properties = paragraph.find(WORD + "pPr")
    if properties is None:
        properties = ET.Element(WORD + "pPr")
        paragraph.insert(0, properties)
    for node in properties.findall(WORD + "pStyle"):
        properties.remove(node)
    properties.insert(0, ET.Element(WORD + "pStyle", {WORD + "val": identity}))


def _style_of(paragraph: ET.Element) -> str | None:
    style = paragraph.find(f"./{WORD}pPr/{WORD}pStyle")
    return None if style is None else style.get(WORD + "val")


def _set_indent(paragraph: ET.Element, twips: int) -> None:
    """Give *paragraph* the left indent *twips*, which says only where Word shows it: the
    preparation takes every indent out of the copy that Pandoc reads."""
    properties = paragraph.find(WORD + "pPr")
    if properties is None:
        properties = ET.Element(WORD + "pPr")
        paragraph.insert(0, properties)
    for indent in properties.findall(WORD + "ind"):
        properties.remove(indent)
    ET.SubElement(properties, WORD + "ind", {WORD + "left": str(twips)})


def _paragraph_indent(paragraph: ET.Element, styles: _Styles) -> int | None:
    """The left indent of *paragraph*, in twips: its own, else its style chain's."""
    value = _ooxml.left_indent(paragraph.find(WORD + "pPr"))
    identity = _style_of(paragraph)
    seen: set[str] = set()
    while value is None and identity is not None and identity not in seen:
        seen.add(identity)
        definition = styles.definitions.get(identity)
        if definition is None:
            break
        value = _ooxml.left_indent(definition.find(WORD + "pPr"))
        parent = definition.find(WORD + "basedOn")
        identity = None if parent is None else parent.get(WORD + "val")
    return value


def _table_property(table: ET.Element, styles: _Styles, name: str) -> ET.Element | None:
    """The table property w:*name* of *table*: its own, else its table style chain's."""
    properties = table.find(WORD + "tblPr")
    found = None if properties is None else properties.find(WORD + name)
    style = None if properties is None else properties.find(WORD + "tblStyle")
    identity = None if style is None else style.get(WORD + "val")
    seen: set[str] = set()
    while found is None and identity is not None and identity not in seen:
        seen.add(identity)
        definition = styles.definitions.get(identity)
        if definition is None:
            break
        found = definition.find(f"./{WORD}tblPr/{WORD}{name}")
        parent = definition.find(WORD + "basedOn")
        identity = None if parent is None else parent.get(WORD + "val")
    return found


def _table_indent(table: ET.Element, styles: _Styles) -> int | None:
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


def _unwrap(node: ET.Element, parents: dict[ET.Element, ET.Element]) -> None:
    """Replace *node* with its children."""
    parent = parents[node]
    position = list(parent).index(node)
    children = list(node)
    parent[position : position + 1] = children
    for child in children:
        parents[child] = parent


def _unlink_targetless_links(
    root: ET.Element, relationships: ET.Element, report: TransformReport
) -> None:
    """Keep a hyperlink's contents without a link when it names neither a target nor a bookmark."""
    targets = {node.get("Id", ""): node.get("Target") for node in relationships}
    parents = {child: parent for parent in root.iter() for child in parent}
    for link in list(root.iter(WORD + "hyperlink")):
        identifier = link.get(REL + "id")
        if identifier is not None and not targets.get(identifier):
            link.attrib.pop(REL + "id")
            if identifier not in targets:
                report.skipped(
                    "links",
                    "Word hyperlink relationship is missing; its target is dropped",
                    f"Word hyperlink relationship {identifier!r} is missing; its target is dropped",
                )
        if link.get(REL + "id") is None and not link.get(WORD + "anchor"):
            _unwrap(link, parents)


def _text_boxes_after_paragraphs(
    root: ET.Element, numbers: dict[ET.Element, int], report: TransformReport
) -> set[ET.Element]:
    """Move the paragraphs of each text box after the paragraph it is anchored to; return them.

    Pandoc reads a VML text box where it is, splitting its paragraph, which a list item does
    not survive, and drops the text of a DrawingML one without a VML copy.
    """
    parents = {child: parent for parent in root.iter() for child in parent}
    moved: dict[ET.Element, int] = {}
    boxed: set[ET.Element] = set()
    for container in list(_ooxml.scoped_iter(root)):
        if container.tag not in {WORD + "pict", WORD + "drawing"}:
            continue
        paragraph = parents.get(container)
        while paragraph is not None and paragraph.tag != WORD + "p":
            paragraph = parents.get(paragraph)
        holder = None if paragraph is None else parents.get(paragraph)
        if paragraph is None or holder is None:
            continue
        content: list[ET.Element] = []
        boxes = 0
        for box in list(container.iter(TEXT_BOX_CONTENT)):
            owner = parents.get(box)
            nested = owner
            while nested is not None and nested is not container:
                if nested.tag == TEXT_BOX_CONTENT:
                    break
                nested = parents.get(nested)
            if owner is None or nested is not container:
                continue
            content.extend(list(box))
            owner.remove(box)
            boxes += 1
        if not content:
            continue
        where = f"paragraph {numbers[paragraph] + 1}" if paragraph in numbers else "the document"
        if boxes > 1 or any(node.tag in _SHAPE_GROUPS for node in container.iter()):
            # Its labels make sense only in the picture, which the author can save in Word.
            report.skipped(
                "images",
                f"{_DIAGRAM}; {_TEXT_BOX_CONSEQUENCE}",
                f"{_DIAGRAM} at {where}, with {boxes} text box(es); {_TEXT_BOX_CONSEQUENCE}",
            )
        else:
            kind = "VML text box" if container.tag == WORD + "pict" else "DrawingML text box"
            reason = f"{kind}: no embedded image; {_TEXT_BOX_CONSEQUENCE}"
            report.skipped(
                "images",
                reason,
                f"{kind} at {where}: no embedded image; {_TEXT_BOX_CONSEQUENCE}",
                section="markdown",
            )
        position = list(holder).index(paragraph) + 1 + moved.get(paragraph, 0)
        holder[position:position] = content
        boxed.update(content)
        moved[paragraph] = moved.get(paragraph, 0) + len(content)
        if not _ooxml.unit_image_nodes(container):
            parents[container].remove(container)
    return boxed


def _keep_metadata_in_body(
    root: ET.Element, styles: _Styles, numbered: Collection[str], title: ET.Element | None
) -> None:
    """Keep the leading Title, Subtitle, Author, Date and Abstract paragraphs in the body.

    Pandoc reads them as metadata, which it does not write; without the style, they are
    paragraphs. The *title*, already a heading, is passed over, and so is range markup, such
    as a bookmark's start, which Pandoc skips too.
    """
    body = root.find(WORD + "body")
    for paragraph in [] if body is None else list(body):
        if paragraph is title or paragraph.tag in _RANGE_MARKUP:
            continue
        if paragraph.tag != WORD + "p" or _ooxml.pandoc_heading(paragraph, styles.definitions):
            return
        try:
            if _ooxml.is_list_item(paragraph, styles.definitions, numbered):
                return
        except ConversionError:
            return
        if _METADATA_STYLES & set(styles.chain(_style_of(paragraph))):
            _make_plain_paragraph(paragraph)
            continue
        if _ooxml.paragraph_text(paragraph) or _has_picture(paragraph):
            return


def _list_numbering(
    package: WordPackage, styles: _Styles, report: TransformReport
) -> tuple[frozenset[str], frozenset[str], dict[tuple[str, str], _ooxml.ListLevel], bytes | None]:
    """Word's numbered lists, those of them that show no number or bullet, the levels of each,
    and the numbering part rewritten if list-style links changed it."""
    data = package.parts.get(package.numbering_part)
    if data is None:
        return frozenset(), frozenset(), {}, None
    try:
        numbering = _ooxml.read_xml(package.numbering_part, data)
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


def _unnumber_unlabeled(
    root: ET.Element,
    styles: _Styles,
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
            _set_indent(paragraph, level.indent)
        _ooxml.turn_off_numbering(paragraph)
        count += 1
    return count


def _style_heading_level(paragraph: ET.Element, styles: _Styles) -> int | None:
    """The level of a heading by its style's name, as Pandoc reads it: "heading N"."""
    for name in styles.chain(_style_of(paragraph)):
        match = re.fullmatch(r"heading ([0-9]+)", name)
        if match is not None and int(match.group(1)) > 0:
            level = int(match.group(1))
            if level > 6:
                raise ConversionError(
                    f"Cannot faithfully express Word heading level {level} in Markdown"
                )
            return level
    return None


def _is_title(paragraph: ET.Element, styles: _Styles) -> bool:
    """Whether *paragraph* is in Word's Title style, or in a style based on it."""
    style = _style_of(paragraph)
    return style is not None and (style.casefold() == "title" or "title" in styles.chain(style))


def _numbered_by_its_style(paragraph: ET.Element) -> bool:
    """Whether *paragraph* sets neither its outline level nor its list numbering itself, so that
    a numbered heading's style gives it both."""
    properties = paragraph.find(WORD + "pPr")
    if properties is None:
        return True
    numbering = properties.find(WORD + "numPr")
    return properties.find(WORD + "outlineLvl") is None and (
        numbering is None or numbering.find(WORD + "numId") is None
    )


def _prepare_headings(
    root: ET.Element,
    styles: _Styles,
    number_of: Callable[[ET.Element], str | None],
    list_levels: dict[tuple[str, str], _ooxml.ListLevel],
    in_table: Callable[[ET.Element], bool],
    numbers: dict[ET.Element, int],
    counted: dict[ET.Element, tuple[str, ET.Element]],
    report: TransformReport,
) -> tuple[list[ET.Element], ET.Element | None]:
    """Give each heading a "heading N" style at its final level, and make the rest paragraphs.

    A heading by Word's outline level or style keeps its level, up to 6; one that shows no
    text, or only a picture, is a paragraph. A numbered heading by outline level, not by a
    heading style, stays the list item that Word numbers, unless its paragraph style gives it
    both the outline level and the numbering, as a numbered heading style does: that is a
    heading, as Word's navigation pane and tables of contents show it. A heading more than one
    level below the heading before it keeps its level too, and is reported, as markdownlint's
    MD001 would report it; headings in tables are left out of that.

    A paragraph in Word's Title style before the first heading is the only level 1 heading,
    and every other heading, in a table too, moves down one level; a level 6 one, which has no
    level left, is a paragraph. Return the headings, and the title.

    A heading keeps the numbering of the Word list that numbers it, so that Pandoc counts it
    there, as Word does. One made a paragraph goes into *counted*, with the list's numId and
    that numbering. Pandoc writes no heading's number, which is reported once, if Word shows any.
    """
    levels: dict[ET.Element, int] = {}
    title: ET.Element | None = None
    titled = False

    def numbering(paragraph: ET.Element) -> tuple[str, ET.Element] | None:
        """The numId of the Word list that numbers *paragraph*, and the numbering that keeps
        its place there."""
        if (number := number_of(paragraph)) is None:
            return None
        try:
            return number, _ooxml.heading_numbering(paragraph, styles.definitions, number)
        except ConversionError as error:
            where = (
                f"paragraph {numbers[paragraph] + 1}" if paragraph in numbers else "the document"
            )
            report.skipped_error("lists", error, where, "; heading numbering omitted")
            return None

    def make_paragraph(paragraph: ET.Element) -> None:
        if (kept := numbering(paragraph)) is not None:
            counted[paragraph] = kept
        _make_plain_paragraph(paragraph)

    for paragraph in _ooxml.scoped_iter(root, WORD + "p"):
        where = f"paragraph {numbers[paragraph] + 1}" if paragraph in numbers else "the document"
        if not titled and _is_title(paragraph, styles) and _shows_text(paragraph):
            titled = True
            if not in_table(paragraph) and all(in_table(heading) for heading in levels):
                title = paragraph
                levels[paragraph] = 1
                continue
            text = " ".join(_ooxml.paragraph_text(paragraph).split())
            report.skipped(
                "title",
                _TITLE_NOT_FIRST,
                f"Word title {text!r}: {_TITLE_NOT_FIRST}",
                section="markdown",
            )
        try:
            level = _ooxml.heading_level(paragraph, styles.definitions)
            if level is None:
                level = _style_heading_level(paragraph, styles)
        except ConversionError as error:
            reason = (
                "Word heading levels 7-9 have no Markdown equivalent"
                if "heading level" in str(error)
                else "Word heading style could not be resolved"
            )
            report.skipped(
                "headings",
                reason + "; kept as a paragraph",
                f"{where}: {error}; kept as a paragraph",
                section="markdown" if "no Markdown equivalent" in reason else "word",
            )
            make_paragraph(paragraph)
            continue
        if level is None:
            continue
        if (
            not _ooxml.pandoc_heading(paragraph, styles.definitions)
            and not in_table(paragraph)
            and not _numbered_by_its_style(paragraph)
            and number_of(paragraph) is not None
        ):
            report.skipped("headings", _LISTED_HEADING, f"{where}: {_LISTED_HEADING}")
            continue
        if not _shows_text(paragraph):
            reason = _PICTURE_HEADING if _has_picture(paragraph) else _EMPTY_HEADING
            report.skipped("headings", reason, f"{where}: {reason}")
            make_paragraph(paragraph)
            continue
        levels[paragraph] = level
    body = [paragraph for paragraph in levels if paragraph is not title and not in_table(paragraph)]
    previous: int | None = None
    for paragraph in body:
        level = levels[paragraph]
        if previous is not None and level > previous + 1:
            text = " ".join(_ooxml.paragraph_text(paragraph).split())
            report.warn(
                f"headings: Word heading {text!r}, at level {level}, follows a level "
                f"{previous} heading; kept at its level",
                kind=SKIPPED_LEVEL,
            )
        previous = level
    if title is not None:
        moved = 0
        for paragraph in [paragraph for paragraph in levels if paragraph is not title]:
            if levels[paragraph] < 6:
                levels[paragraph] += 1
                moved += 1
                continue
            del levels[paragraph]
            make_paragraph(paragraph)
            text = " ".join(_ooxml.paragraph_text(paragraph).split())
            report.skipped(
                "title",
                _NO_LEVEL_LEFT,
                f"Word heading {text!r}: {_NO_LEVEL_LEFT}",
                section="markdown",
            )
        if moved:
            report.applied("title", _MOVED_DOWN, moved)
        else:
            report.applied("title")
    numbered = False
    for paragraph, level in levels.items():
        kept = numbering(paragraph)
        _set_style(paragraph, styles.style("paragraph", f"heading {level}"))
        properties = paragraph.find(WORD + "pPr")
        assert properties is not None
        for name in ("outlineLvl", "numPr"):
            for node in properties.findall(WORD + name):
                properties.remove(node)
        if kept is not None:
            properties.insert(1, kept[1])
            ilvl = _ooxml.numbering_level(paragraph, styles.definitions)
            list_level = list_levels.get((kept[0], ilvl))
            numbered = numbered or (list_level is not None and list_level.numbered)
        report.applied("headings")
    if numbered:
        report.warn(f"headings: {HEADING_NUMBERS}", kind=HEADING_NUMBERS, section="markdown")
    return list(levels), title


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
            if child.tag in _RANGE_MARKUP:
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
        _set_indent(paragraph, indent)
    run = ET.SubElement(paragraph, WORD + "r")
    for index, line in enumerate(lines):
        if index:
            ET.SubElement(run, WORD + "br")
        if line:
            ET.SubElement(run, WORD + "t", {XML_SPACE: "preserve"}).text = line
    return paragraph


def _prepare_code(
    body: ET.Element,
    styles: _Styles,
    package: WordPackage,
    headings: Collection[ET.Element],
    list_item: Callable[[ET.Element], bool],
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
    properties = _ooxml.RunProperties(package.styles)

    def plain(paragraph: ET.Element) -> bool:
        return (
            paragraph not in headings
            and not list_item(paragraph)
            and not any(node.tag in _NOT_CODE for node in _ooxml.scoped_iter(paragraph))
        )

    def code_paragraph(paragraph: ET.Element) -> bool:
        runs = [
            run
            for run in _ooxml.scoped_iter(paragraph, WORD + "r")
            if any((node.text or "").strip() for node in run.findall(WORD + "t"))
        ]
        return (
            bool(runs)
            and plain(paragraph)
            and all(properties.monospace(run.find(WORD + "rPr"), paragraph) for run in runs)
        )

    def empty(paragraph: ET.Element) -> bool:
        return not _ooxml.paragraph_text(paragraph) and plain(paragraph)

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
            or not any(code_paragraph(node) for node in content)
            or not all(code_paragraph(node) or empty(node) for node in content)
        ):
            continue
        position = list(body).index(table)
        body.remove(table)
        indent = _table_indent(table, styles)
        for offset, node in enumerate(content):
            if indent is not None:
                # Where Word shows the code, which says whether it is inside a list item.
                _set_indent(node, indent + (_paragraph_indent(node, styles) or 0))
            body.insert(position + offset, node)
        blank_lines.update(node for node in content if empty(node))
        report.applied("code", "one-cell table(s) made code blocks")

    groups: list[list[ET.Element]] = []
    current: list[ET.Element] = []
    pending: list[ET.Element] = []
    for node in list(body):
        if node.tag in _RANGE_MARKUP:
            continue
        if node.tag == WORD + "p" and code_paragraph(node):
            current.extend([*pending, node])
            pending = []
            continue
        if (
            current
            and node.tag == WORD + "p"
            and empty(node)
            and (
                node in blank_lines
                or properties.monospace(node.find(f"./{WORD}pPr/{WORD}rPr"), node)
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
    for group in groups:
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
        indent = _paragraph_indent(group[0], styles)
        for paragraph in group:
            body.remove(paragraph)
        code = _code_paragraph(lines, styles.style("paragraph", _CODE_BLOCK_STYLE), indent)
        body.insert(position, code)
        if group[0] in numbers:
            # Warnings name the code by the paragraph where it starts.
            numbers[code] = numbers[group[0]]

    in_blocks = {paragraph for group in groups for paragraph in group}
    for paragraph in list(_ooxml.scoped_iter(body, WORD + "p")):
        if paragraph in in_blocks or paragraph in headings:
            continue
        for container, runs in _code_spans(paragraph, properties):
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


def _image_part(node: ET.Element, relations: dict[str, ET.Element], package: WordPackage) -> str:
    """The embedded package part an image node shows; the error says why there is none."""
    relation_id = node.get(REL + "embed") or node.get(REL + "id")
    if not relation_id:
        if node.get(REL + "link"):
            raise ConversionError("External/missing Word media is not fetched: linked image")
        raise ConversionError("Word image has no relationship")
    relation = relations.get(relation_id)
    if relation is None:
        raise ConversionError(f"Missing Word image relationship {relation_id!r}")
    if relation.get("TargetMode", "").casefold() == "external":
        raise ConversionError(
            f"External/missing Word media is not fetched: {relation.get('Target')!r}"
        )
    name = _ooxml.part_name(package.document_part, relation.get("Target", ""))
    if name not in package.parts:
        raise ConversionError(f"Missing Word media part {name!r}")
    if not package.parts[name]:
        raise ConversionError(f"Empty Word media part {name!r}")
    return name


def _select_image(
    node: ET.Element,
    relations: dict[str, ET.Element],
    parents: dict[ET.Element, ET.Element],
    package: WordPackage,
    report: TransformReport,
    where: str,
) -> str:
    """The part an image node shows: Word's SVG version if it has a usable one, or no other
    embedded picture, as when Pandoc could not draw a PNG copy. Publication checks that SVG."""
    svg = next(node.iter(SVG_DRAWING + "svgBlip"), None) if node.tag == DRAWING + "blip" else None
    if svg is not None:
        owner = parents.get(svg)
        fallback = bool(node.get(REL + "embed"))
        try:
            name = _image_part(svg, relations, package)
            if fallback:
                _media.validate_svg_bytes(package.parts[name], name)
        except ConversionError as error:
            if not fallback:
                raise
            report.skipped(
                "checks",
                "Word SVG version is unusable; its fallback image is used",
                f"{where}: {describe(error)}; its fallback image is used",
                section="detail",
            )
        else:
            node.set(REL + "embed", svg.get(REL + "embed", ""))
            node.attrib.pop(REL + "link", None)
            return name
        finally:
            # Pandoc prefers the SVG version; the preparation has chosen.
            if owner is not None:
                owner.remove(svg)
    name = _image_part(node, relations, package)
    if node.get(REL + "embed"):
        node.attrib.pop(REL + "link", None)
    return name


def _choose_note_pictures(
    part: _Part, package: WordPackage, numbers: dict[ET.Element, int], report: TransformReport
) -> None:
    """Choose between Word's SVG version of each picture in the notes *part* and the copy that
    Word keeps with it, as for the body's pictures: Pandoc takes the SVG version, even one that
    the checks refuse."""
    parents = {child: parent for parent in part.root.iter() for child in parent}
    relations = {node.get("Id", ""): node for node in part.relationships}
    # The targets of the notes' relationships are relative to the notes' part.
    source = replace(package, document_part=part.name)
    for node in list(part.root.iter(DRAWING + "blip")):
        if next(node.iter(SVG_DRAWING + "svgBlip"), None) is None:
            continue
        paragraph = parents.get(node)
        while paragraph is not None and paragraph.tag != WORD + "p":
            paragraph = parents.get(paragraph)
        where = (
            f"image at paragraph {numbers[paragraph] + 1}"
            if paragraph in numbers
            else "image in a note"
        )
        try:
            _select_image(node, relations, parents, source, report, where)
        except ConversionError as error:
            for attribute in (REL + "embed", REL + "link", REL + "id"):
                node.attrib.pop(attribute, None)
            report.skipped_error("images", error, where, "; image dropped")


def _separate_vml_images(
    unit: ET.Element, rest: list[tuple[ET.Element, str]], parents: dict[ET.Element, ET.Element]
) -> None:
    """Give each image after the first of a VML picture a picture of its own, after it.

    Pandoc reads only the first image of a VML picture, such as one of several shapes.
    """
    run = parents.get(unit)
    holder = parents.get(run) if run is not None else None
    if run is None or holder is None or run.tag != WORD + "r":
        return
    position = list(holder).index(run)
    for node, identity in rest:
        parent = parents.get(node)
        if parent is None:
            continue
        parent.remove(node)
        picture = ET.Element(WORD + "r")
        shape = ET.SubElement(ET.SubElement(picture, WORD + "pict"), VML + "shape")
        ET.SubElement(shape, VML + "imagedata", {REL + "id": identity})
        position += 1
        holder.insert(position, picture)


def _prepare_images(
    root: ET.Element,
    relationships: ET.Element,
    package: WordPackage,
    modified: dict[str, bytes],
    numbers: dict[ET.Element, int],
    report: TransformReport,
) -> dict[str, PreparedImage]:
    """Point each picture at a media part of its own, holding the image it shows.

    Pandoc names an image by its media file, so the file says which picture it is, with the
    package part shown and the alt text: the picture's figure caption, else Word's alt text.
    """
    parents = {child: parent for parent in root.iter() for child in parent}
    relations = {node.get("Id", ""): node for node in relationships}
    units = _ooxml.image_units(root)
    descriptions = _media.image_descriptions(root, units, numbers)
    images: dict[str, PreparedImage] = {}
    folder = posixpath.dirname(package.document_part)
    for unit, description in zip(units, descriptions, strict=True):
        where = f"image at paragraph {description.paragraph_index + 1}"
        shown: list[tuple[ET.Element, str]] = []
        for node in _ooxml.unit_image_nodes(unit):
            try:
                part = _select_image(node, relations, parents, package, report, where)
            except ConversionError as error:
                for attribute in (REL + "embed", REL + "link", REL + "id"):
                    node.attrib.pop(attribute, None)
                report.skipped_error("images", error, where, "; image dropped")
                continue
            number = len(images) + 1
            name = f"{IMAGE_PREFIX}{number}{PurePosixPath(part).suffix.casefold()}"
            target = posixpath.join("media", name)
            modified[posixpath.join(folder, target)] = package.parts[part]
            identity = f"docxToMdImage{number}"
            ET.SubElement(
                relationships,
                _ooxml.PACKAGE_REL + "Relationship",
                {"Id": identity, "Type": REL[1:-1] + "/image", "Target": target},
            )
            node.set(REL + "embed" if node.tag == DRAWING + "blip" else REL + "id", identity)
            shown.append((node, identity))
            images[name] = PreparedImage(
                part,
                description.alt_text,
                description.paragraph_index,
                from_caption=description.from_caption,
            )
        if unit.tag != WORD + "drawing":
            _separate_vml_images(unit, shown[1:], parents)
    return images


def _keep_horizontal_lines(
    root: ET.Element, numbers: dict[ET.Element, int], report: TransformReport
) -> None:
    """Give each horizontal line of *root* the form that Pandoc reads, and report the other
    drawings without an image, which are omitted."""
    parents = {child: parent for parent in root.iter() for child in parent}
    for container in _ooxml.image_containers_without_images(root):
        owner = parents.get(container)
        while owner is not None and owner.tag != WORD + "p":
            owner = parents.get(owner)
        where = f"paragraph {numbers[owner] + 1}" if owner in numbers else "the document"
        kind = _ooxml.container_kind(container)
        if kind == "horizontal line" and owner is not None and not _shows_text(owner):
            # Pandoc reads a horizontal line only as a paragraph of one run of one shape.
            owner[:] = [ET.Element(WORD + "r")]
            ET.SubElement(ET.SubElement(owner[0], WORD + "pict"), VML + "rect")
            report.applied("images", "horizontal line(s) kept")
            continue
        report.skipped(
            "images",
            f"{kind}: no embedded image; omitted",
            f"{kind} at {where}: no embedded image; omitted",
        )


def _join_split_lists(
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
            elif child.tag in _RANGE_MARKUP:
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


def _mark_list_content(
    root: ET.Element,
    styles: _Styles,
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
            indent = level.indent if level.indent is not None else _paragraph_indent(node, styles)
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
            indent = _table_indent(block, styles) if table else _paragraph_indent(block, styles)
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
                    where = (
                        f"paragraph {numbers[first] + 1}" if first in numbers else "the document"
                    )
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
        if node.tag in _RANGE_MARKUP:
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


def _report_drifted_bookmarks(root: ET.Element, report: TransformReport) -> None:
    """Report each linked bookmark of a Word table of contents or cross-reference that starts
    before the paragraph it marks.

    Word puts such a bookmark around one paragraph, such as a heading. Text typed at the start
    of that paragraph goes into the bookmark, which then starts at the earlier place: Word's
    links lead there, and so do the Markdown's, until the table of contents is updated and the
    cross-references are inserted again.
    """
    linked = _ooxml.linked_bookmarks(root)
    starts = {
        node.get(WORD + "id"): node
        for node in root.iter(WORD + "bookmarkStart")
        if node.get(WORD + "name", "").startswith(_FIELD_BOOKMARKS)
        and node.get(WORD + "name") in linked
    }
    if not starts:
        return
    nodes = list(root.iter())
    order = {node: index for index, node in enumerate(nodes)}
    parents = {child: parent for parent in nodes for child in parent}

    def paragraph_of(node: ET.Element) -> ET.Element | None:
        current = parents.get(node)
        while current is not None and current.tag != WORD + "p":
            current = parents.get(current)
        return current

    def shows(first: int, last: int) -> bool:
        return any(
            node.tag == WORD + "sym"
            or node.tag in IMAGE_CONTAINERS
            or (node.tag in _TEXT_TAGS and (node.text or "").strip())
            for node in nodes[first:last]
        )

    for end in root.iter(WORD + "bookmarkEnd"):
        start = starts.get(end.get(WORD + "id"))
        paragraph = paragraph_of(end)
        if start is None or paragraph is None or paragraph is paragraph_of(start):
            continue
        # The end follows text of its paragraph, and something shows before that paragraph.
        if shows(order[paragraph], order[end]) and shows(order[start] + 1, order[paragraph]):
            text = " ".join(_ooxml.paragraph_text(paragraph).split())
            report.warn(
                f"bookmarks: Word bookmark {start.get(WORD + 'name')!r} starts before the "
                f"paragraph it marks, {text!r}; links to it lead where it starts, as in Word",
                kind=DRIFTED_BOOKMARK,
            )


def _retarget_links(
    root: ET.Element, relationships: ET.Element, paths: ConversionPaths, report: TransformReport
) -> None:
    """Give each hyperlink of *root* a target that Pandoc reads as Word means it."""
    relations = {node.get("Id", ""): node for node in relationships}
    for relation in relationships:
        if relation.get("Type", "").endswith("/hyperlink"):
            try:
                relation.set("Target", rebase_link(relation.get("Target", ""), paths))
            except ConversionError as error:
                report.skipped_error("links", error, "hyperlink target", "; target kept as written")
    for link in list(root.iter(WORD + "hyperlink")):
        anchor = link.get(WORD + "anchor")
        relation = relations.get(link.get(REL + "id") or "")
        if not anchor or relation is None:
            continue
        try:
            parsed = _reference.split_uri(relation.get("Target", ""))
        except ConversionError:
            continue
        if parsed.path or parsed.scheme or parsed.netloc:
            # A link to a place in another document: the fragment joins its target.
            joined = copy.deepcopy(relation)
            joined.set("Id", f"docxToMdLink{len(relationships)}")
            joined.set(
                "Target",
                urllib.parse.urlunsplit(
                    (
                        parsed.scheme,
                        parsed.netloc,
                        parsed.path,
                        parsed.query,
                        urllib.parse.quote(anchor, safe=""),
                    )
                ),
            )
            relationships.append(joined)
            link.set(REL + "id", joined.get("Id", ""))
            link.attrib.pop(WORD + "anchor")


def _prepare_bookmarks(root: ET.Element, seen: set[str], report: TransformReport) -> list[str]:
    """Keep each bookmark once across parts; return the names kept in this part, in order."""
    parents = {child: parent for parent in root.iter() for child in parent}
    kept: list[str] = []
    scope = set(_ooxml.scoped_iter(root))
    for bookmark in list(root.iter(WORD + "bookmarkStart")):
        name = bookmark.get(WORD + "name", "")
        parent = parents[bookmark]
        drop = parent.tag in {WORD + "tbl", WORD + "tr"} or name == "_GoBack"
        if bookmark in scope and not drop and (not name or name in seen):
            reason = (
                "Word bookmark has no name; dropped"
                if not name
                else "duplicate Word bookmark name; the later one is dropped"
            )
            report.skipped("bookmarks", reason, f"{reason}: {name!r}" if name else reason)
            drop = True
        if drop:
            parent.remove(bookmark)
        elif name not in seen:
            seen.add(name)
            kept.append(name)
    for node in list(root.iter(WORD + "bookmarkEnd")):
        parents[node].remove(node)
    return kept


def _prepare_links(
    root: ET.Element,
    relationships: ET.Element,
    paths: ConversionPaths,
    bookmarks: set[str],
    report: TransformReport,
) -> None:
    """Give each hyperlink a target Pandoc reads as Word means it."""
    parents = {child: parent for parent in root.iter() for child in parent}
    _retarget_links(root, relationships, paths, report)
    relations = {node.get("Id", ""): node for node in relationships}
    for link in list(root.iter(WORD + "hyperlink")):
        anchor = link.get(WORD + "anchor")
        relation = relations.get(link.get(REL + "id") or "")
        target = relation.get("Target", "") if relation is not None else ""
        try:
            parsed = _reference.split_uri(target)
        except ConversionError:
            continue
        local = anchor or (
            urllib.parse.unquote(parsed.fragment)
            if not parsed.path and not parsed.scheme and not parsed.netloc
            else ""
        )
        if local and local not in bookmarks:
            _unwrap(link, parents)
            report.skipped(
                "links",
                MISSING_BOOKMARK,
                f"link to missing Word bookmark {local!r}; kept as plain text",
            )

    def renders_link(link: ET.Element) -> bool:
        return bool(link.get(REL + "id") or link.get(WORD + "anchor")) and (
            bool(_ooxml.word_text(link).strip())
            or any(node.tag in IMAGE_NODES for node in link.iter())
        )

    for link in list(_ooxml.scoped_iter(root, WORD + "hyperlink")):
        if not renders_link(link):
            continue
        outer = parents.get(link)
        while outer is not None and not (outer.tag == WORD + "hyperlink" and renders_link(outer)):
            outer = parents.get(outer)
        if outer is not None:
            report.skipped(
                "links",
                "Word hyperlink nested in another hyperlink; its text stays in the outer link",
                "hyperlink nested in another hyperlink; its text stays in the outer link",
            )


def _paragraph_numbers(
    root: ET.Element, notes: Collection[ET.Element] = ()
) -> dict[ET.Element, int]:
    """Each paragraph's index in document order outside text boxes, which warnings name it by;
    one in a text box or a note of *notes* has the index of the paragraph that holds the text
    box or the note's reference, where Word numbers the note's fields."""
    numbers = {
        paragraph: index for index, paragraph in enumerate(_ooxml.scoped_iter(root, WORD + "p"))
    }
    referred = {
        (_NOTE_REFERENCES[note.tag], note.get(WORD + "id")): note
        for part in notes
        for note in part
        if note.tag in _NOTE_REFERENCES
    }
    for paragraph, index in list(numbers.items()):
        held = list(paragraph.iter(TEXT_BOX_CONTENT))
        for tag in _NOTE_REFERENCES.values():
            held.extend(
                note
                for reference in paragraph.iter(tag)
                if (note := referred.get((tag, reference.get(WORD + "id")))) is not None
            )
        for container in held:
            for inner in container.iter(WORD + "p"):
                numbers.setdefault(inner, index)
    return numbers


def _report_empty_sequences(
    texts: Collection[ET.Element], numbers: dict[ET.Element, int], report: TransformReport
) -> None:
    """Report each caption number, or other SEQ field, in *texts* whose cached result shows
    nothing, which it shows in Word until its author updates the fields, as the Markdown does."""
    empty = sorted(
        (paragraph for text in texts for paragraph in _ooxml.empty_sequences(text)),
        key=lambda paragraph: numbers.get(paragraph, -1),
    )
    for paragraph in empty:
        where = f"paragraph {numbers[paragraph] + 1}" if paragraph in numbers else "the document"
        report.warn(
            f"fields: {where}: Word caption number (SEQ field) shows nothing until the fields "
            "are updated; see Updating the fields in Word, in md-doc-converter's Word "
            "conversion guide",
            kind=EMPTY_SEQUENCE,
        )


def _report_zero_references(
    texts: Collection[ET.Element], numbers: dict[ET.Element, int], report: TransformReport
) -> None:
    """Report each cross-reference in *texts* to a paragraph number that shows 0, as Word gives
    the number of a paragraph that has none; the Markdown keeps the 0, as Word shows it."""
    found = sorted(
        (paragraph for text in texts for paragraph in _ooxml.zero_paragraph_references(text)),
        key=lambda paragraph: numbers.get(paragraph, -1),
    )
    for paragraph in found:
        where = f"paragraph {numbers[paragraph] + 1}" if paragraph in numbers else "the document"
        report.warn(
            f"fields: {where}: Word cross-reference to a paragraph number shows 0, as for a "
            "paragraph without a number; insert the cross-reference again in Word",
            kind=ZERO_REFERENCE,
        )


def _report_unlisted_captions(
    root: ET.Element, numbers: dict[ET.Element, int], report: TransformReport
) -> None:
    """Report each caption that a table of figures leaves out, or numbers otherwise than the
    caption does, as Word shows it until its author updates the table of figures."""
    found = _ooxml.unlisted_captions(root)

    def where(paragraph: ET.Element) -> str:
        return f"paragraph {numbers[paragraph] + 1}" if paragraph in numbers else "the document"

    for table, caption, entry in found:
        if entry is None:
            report.warn(
                f"fields: {where(caption.paragraph)}: Word caption {caption.number!r} is missing "
                f"from the table of figures at {where(table.paragraph)}; update the table of "
                "figures in Word",
                kind=UNLISTED_CAPTION,
            )
        else:
            report.warn(
                f"fields: {where(entry.paragraph)}: Word table of figures numbers caption "
                f"{caption.number!r}, at {where(caption.paragraph)}, as {entry.text!r}; update "
                "the table of figures in Word",
                kind=RENUMBERED_CAPTION,
            )


def _report_imported_documents(
    texts: Collection[ET.Element], numbers: dict[ET.Element, int], report: TransformReport
) -> None:
    """Report each document imported into *texts*, a w:altChunk, which Pandoc drops, and name
    it by the paragraph before it."""
    for text in texts:
        before: ET.Element | None = None
        for node in text.iter():
            if node.tag in _NOTE_REFERENCES:
                # A note is where its reference is.
                before = next(node.iter(WORD + "p"), None)
            elif node.tag == WORD + "p":
                before = node
            elif node.tag == WORD + "altChunk":
                where = (
                    f"after paragraph {numbers[before] + 1}"
                    if before in numbers
                    else "at the start of the document"
                )
                report.warn(
                    f"Word imported document (altChunk) {where}: not converted; omitted; save "
                    "the document in Word",
                    kind=IMPORTED_DOCUMENT,
                )


def _omit_empty_tables(
    root: ET.Element, numbers: dict[ET.Element, int], report: TransformReport
) -> None:
    """Omit the tables that show nothing, and name each by the paragraph where it starts."""
    for table in _tables.omit_empty_tables(root):
        first = next(table.iter(WORD + "p"), None)
        where = f"paragraph {numbers[first] + 1}" if first in numbers else "the document"
        report.skipped("tables", _EMPTY_TABLE, f"{where}: {_EMPTY_TABLE}")


def _prepare_tables(
    root: ET.Element, numbers: dict[ET.Element, int], report: TransformReport
) -> None:
    """Give Pandoc tables it reads whole: a row without cells, which shows nothing, breaks
    the whole table, and a table without rows goes; a narrow first body row would narrow it.
    A table that shows nothing goes first, so that nothing else reports on it."""
    with transform(report, "tables"):
        _omit_empty_tables(root, numbers, report)
    for problem in _tables.canonicalize_horizontal_merges(root, strict=False):
        report.warn(
            f"Legacy horizontal table merge kept as written: {problem}",
            kind="legacy horizontal table merge kept as written",
            section="markdown",
        )
    _tables.complete_table_grids(root)
    with transform(report, "tables"):
        report.applied("tables", "empty row(s) omitted", _tables.drop_empty_rows(root))
        parents = {child: parent for parent in root.iter() for child in parent}
        omitted = 0
        for table in reversed(list(root.iter(WORD + "tbl"))):
            for row in table.findall(WORD + "tr"):
                if row.find(WORD + "tc") is None:
                    table.remove(row)
            if table.find(WORD + "tr") is None:
                parents[table].remove(table)
                omitted += 1
        report.applied("tables", "table(s) without cells omitted", omitted)
    _tables.pad_first_body_rows(root)


def _probe_bookmarks(root: ET.Element, names: list[str], probe: str) -> None:
    """End the copy with a paragraph of *probe* and then a link to each bookmark in *names*.

    Pandoc gives a bookmark in a heading the heading's ID, and adjacent bookmarks the first
    one's name, and writes links to them with those; these links say which bookmark has which.
    """
    body = root.find(WORD + "body")
    if body is None or not names:
        return
    paragraph = ET.Element(WORD + "p")
    paragraph.append(_ooxml.word_run(probe))
    for name in names:
        paragraph.append(_ooxml.word_run(" "))
        link = ET.SubElement(paragraph, WORD + "hyperlink", {WORD + "anchor": name})
        link.append(_ooxml.word_run("x"))
    last = len(body) - 1 if len(body) and body[-1].tag == WORD + "sectPr" else len(body)
    body.insert(last, paragraph)


def _add_counters(
    root: ET.Element,
    counted: dict[ET.Element, tuple[str, ET.Element]],
    styles: _Styles,
    marker: str,
) -> None:
    """Put a heading of *marker* before each numbered heading made a paragraph, with its
    numbering, for Pandoc to count in its Word list; the tree removes them."""
    if not counted:
        return
    parents = {child: parent for parent in root.iter() for child in parent}
    style = styles.style("paragraph", "heading 1")
    for paragraph, (_number, numbering) in counted.items():
        parent = parents.get(paragraph)
        if parent is None:
            continue
        counter = ET.Element(WORD + "p")
        properties = ET.SubElement(counter, WORD + "pPr")
        ET.SubElement(properties, WORD + "pStyle", {WORD + "val": style})
        properties.append(numbering)
        counter.append(_ooxml.word_run(marker))
        parent.insert(list(parent).index(paragraph), counter)


def _plain_layout(root: ET.Element, styles: _Styles) -> None:
    """Keep paragraphs where they are, as paragraphs: Pandoc takes a caption into the table or
    picture beside it, and reads a paragraph indented more than its style as a block quote."""
    for paragraph in root.iter(WORD + "p"):
        if _CAPTION_STYLES & set(styles.chain(_style_of(paragraph))):
            _make_plain_paragraph(paragraph)
        properties = paragraph.find(WORD + "pPr")
        if properties is not None:
            for indent in properties.findall(WORD + "ind"):
                properties.remove(indent)


def _mark_ruby(root: ET.Element, marker: str) -> None:
    """Replace each Word phonetic guide, a w:ruby, which Pandoc drops with its text
    (https://github.com/jgm/pandoc/issues/12157), with the runs of its base text and its guide,
    between runs of *marker* for the tree."""
    parents = {child: parent for parent in root.iter() for child in parent}
    for run in [node for node in root.iter(WORD + "r") if node.find(WORD + "ruby") is not None]:
        properties = run.find(WORD + "rPr")
        pieces: list[ET.Element] = []
        rest: ET.Element | None = None
        for child in list(run):
            if child.tag == WORD + "rPr":
                continue
            if child.tag == WORD + "ruby":
                rest = None
                base, guide = child.find(WORD + "rubyBase"), child.find(WORD + "rt")
                shown = [] if base is None else list(base)
                if guide is not None and _ooxml.word_text(guide).strip():
                    shown = [
                        _ooxml.word_run(marker + "B"),
                        *shown,
                        _ooxml.word_run(marker + "G"),
                        *guide,
                        _ooxml.word_run(marker + "E"),
                    ]
                pieces.extend(shown)
                continue
            # The run's other content keeps its place and its properties.
            if rest is None:
                rest = ET.Element(WORD + "r", run.attrib)
                if properties is not None:
                    rest.append(copy.deepcopy(properties))
                pieces.append(rest)
            rest.append(child)
        holder = parents[run]
        position = list(holder).index(run)
        holder[position : position + 1] = pieces


def _write_package(package: WordPackage, destination: Path, modified: dict[str, bytes]) -> None:
    pending = dict(modified)
    with zipfile.ZipFile(destination, "w", zipfile.ZIP_DEFLATED) as archive:
        for entry in package.entries:
            data = pending.pop(entry.filename, package.parts[entry.filename])
            # DOCX allows only stored and Deflate parts, even if zipfile read another method.
            if entry.compress_type in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
                archive.writestr(entry, data)
            else:
                archive.writestr(entry.filename, data)
        for name, data in pending.items():
            archive.writestr(name, data)


def prepare_document(
    package: WordPackage, paths: ConversionPaths, work: Path, report: TransformReport
) -> PreparedDocument:
    """Write the prepared copy of *package* to *work*; the report says what changed."""
    root = copy.deepcopy(package.root)
    relationships = copy.deepcopy(package.relationships)
    notes = _read_notes(package, report)
    parts = [_Part(package.document_part, root, relationships), *notes]
    texts = [part.root for part in parts]
    styles = _Styles(package.styles)
    modified: dict[str, bytes] = {}
    for text in texts:
        _ooxml.accept_view(text)
    # Warnings name paragraphs by these numbers, taken before any are moved, joined or omitted.
    numbers = _paragraph_numbers(root, texts[1:])
    _report_imported_documents(texts, numbers, report)
    with transform(report, "fields"):
        for part in parts:
            problems, pages = _ooxml.normalize_hyperlink_fields(part.root, part.relationships)
            for problem in problems:
                report.skipped(
                    "links", "Word hyperlink field could not be decoded; kept as text", problem
                )
            report.applied("fields", "table-of-contents page number(s) dropped", pages)
    for part in parts:
        _unlink_targetless_links(part.root, part.relationships, report)
    known = {
        name
        for text in texts
        for node in text.iter(WORD + "bookmarkStart")
        if (name := node.get(WORD + "name", ""))
    }
    for text in texts:
        for name in _ooxml.unlink_missing_references(text, known):
            report.skipped(
                "links",
                MISSING_BOOKMARK,
                f"cross-reference to missing Word bookmark {name!r}; kept as plain text",
            )
    with transform(report, "fields"):
        for text in texts:
            report.applied("fields", "simple field(s) kept", _ooxml.expand_simple_fields(text))
        # Before the repairs unwrap the tables of figures, which span paragraphs.
        _report_unlisted_captions(root, numbers, report)
        kept: list[ET.Element] = []
        for text in texts:
            repairs, found = _ooxml.repair_fields(text)
            for detail, count in repairs.items():
                report.applied("fields", detail, count)
            kept.extend(found)
        for number in sorted(numbers.get(paragraph, -1) + 1 for paragraph in kept):
            where = f"paragraph {number}" if number else "the document"
            report.skipped("fields", _HIDDEN_RESULT, f"{where}: {_HIDDEN_RESULT}")
        _report_empty_sequences(texts, numbers, report)
        _report_zero_references(texts, numbers, report)
        for text in texts:
            report.applied("fields", "check box(es) shown", _ooxml.form_check_boxes(text))
            report.applied(
                "fields", "page number(s) kept as text", _ooxml.unlink_page_references(text)
            )
    with transform(report, "hidden-text"):
        report.applied(
            "hidden-text",
            count=sum(_ooxml.drop_hidden_text(text, package.styles) for text in texts),
        )
    with transform(report, "spaces"):
        report.applied(
            "spaces", count=sum(_ooxml.plain_spaces(text, package.styles) for text in texts)
        )
        report.applied(
            "spaces",
            "no-break hyphen(s) and left-to-right mark(s) made plain",
            _ooxml.plain_hyphens_and_marks(root, package.styles, *texts[1:]),
        )
    with transform(report, "underline"):
        report.applied(
            "underline",
            count=sum(_ooxml.drop_redundant_underline(text, package.styles) for text in texts),
        )
    for text in texts:
        # Pandoc reads only the first picture of a run, and none of its text.
        _ooxml.split_drawing_runs(text)
        _prepare_tables(text, numbers, report)
    boxed = _text_boxes_after_paragraphs(root, numbers, report)
    numbered, unlabeled, levels, numbering = _list_numbering(package, styles, report)
    if numbering is not None:
        modified[package.numbering_part] = numbering
    with transform(report, "lists"):
        report.applied(
            "lists",
            _UNLABELED_ITEMS,
            sum(_unnumber_unlabeled(text, styles, unlabeled, levels) for text in texts),
        )
    parents = {child: parent for parent in root.iter() for child in parent}

    def in_table(node: ET.Element) -> bool:
        current = parents.get(node)
        while current is not None:
            if current.tag == WORD + "tbl":
                return True
            current = parents.get(current)
        return False

    def number_of(paragraph: ET.Element) -> str | None:
        """The numId of the Word list that numbers *paragraph*, including a heading."""
        try:
            number = _ooxml.numbering_reference(paragraph, styles.definitions)
        except ConversionError:
            return None
        return number if number is not None and int(number) and number in numbered else None

    def list_of(paragraph: ET.Element) -> str | None:
        """The numId of the Word list that *paragraph* is an item of, as Pandoc reads it."""
        return (
            None if _ooxml.pandoc_heading(paragraph, styles.definitions) else number_of(paragraph)
        )

    def list_item(paragraph: ET.Element) -> bool:
        """Whether *paragraph* is an item of a Word list, as Pandoc reads it."""
        return list_of(paragraph) is not None

    counted: dict[ET.Element, tuple[str, ET.Element]] = {}
    headings: list[ET.Element] = []
    title: ET.Element | None = None
    with transform(report, "headings"):
        headings, title = _prepare_headings(
            root, styles, number_of, levels, in_table, numbers, counted, report
        )
    # The list that numbers each heading made a paragraph.
    listed = {paragraph: number for paragraph, (number, _numbering) in counted.items()}
    with transform(report, "code"):
        bodies = [*root.findall(WORD + "body"), *(note for text in texts[1:] for note in text)]
        for body in bodies:
            _prepare_code(body, styles, package, set(headings), list_item, numbers, report)
    images: dict[str, PreparedImage] = {}
    with transform(report, "images"):
        images = _prepare_images(root, relationships, package, modified, numbers, report)
        for part in notes:
            _choose_note_pictures(part, package, numbers, report)
        for text in texts:
            _keep_horizontal_lines(text, numbers, report)
    with transform(report, "lists"):
        report.applied(
            "lists", _LIST_GAPS, sum(_join_split_lists(text, list_of, listed) for text in texts)
        )
    # Set before marking, so that the tree removes every marker even if marking fails.
    list_marker = LIST_MARKER + uuid.uuid4().hex.upper()
    with transform(report, "lists"):
        _mark_list_content(
            root, styles, levels, list_of, boxed, listed, list_marker, numbers, report
        )
    _report_drifted_bookmarks(root, report)
    kept_bookmarks: set[str] = set()
    bookmarks = [
        name for text in texts for name in _prepare_bookmarks(text, kept_bookmarks, report)
    ]
    for part in parts:
        _prepare_links(part.root, part.relationships, paths, kept_bookmarks, report)
    _keep_metadata_in_body(root, styles, numbered, title)
    for text in texts:
        _plain_layout(text, styles)
    # Last, so that no step reads the markers as the document's text.
    counter_marker = COUNTER_MARKER + uuid.uuid4().hex.upper()
    _add_counters(root, counted, styles, counter_marker)
    ruby_marker = RUBY_MARKER + uuid.uuid4().hex.upper()
    for text in texts:
        _mark_ruby(text, ruby_marker)
    probe = "DOCXTOMDBOOKMARKS" + uuid.uuid4().hex.upper()
    _probe_bookmarks(root, bookmarks, probe)
    modified[package.document_part] = _ooxml.word_xml_bytes(
        root, package.parts[package.document_part]
    )
    modified[package.relationships_part] = ET.tostring(
        relationships, encoding="utf-8", xml_declaration=True
    )
    for part in notes:
        modified[part.name] = _ooxml.word_xml_bytes(part.root, package.parts[part.name])
        modified[relationships_part_of(part.name)] = ET.tostring(
            part.relationships, encoding="utf-8", xml_declaration=True
        )
    if styles.changed and package.styles_part in package.parts:
        modified[package.styles_part] = _ooxml.word_xml_bytes(
            styles.root, package.parts[package.styles_part]
        )
    elif styles.changed:
        modified[package.styles_part] = ET.tostring(
            styles.root, encoding="utf-8", xml_declaration=True
        )
    prepared = work / "prepared.docx"
    _write_package(package, prepared, modified)
    return PreparedDocument(
        prepared, images, probe, bookmarks, list_marker, ruby_marker, counter_marker
    )
