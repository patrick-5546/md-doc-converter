"""Low-level Word XML fields, styles, relationships and accepted-view normalization."""

from __future__ import annotations

import copy
import io
import posixpath
import re
import unicodedata
import urllib.parse
import uuid
from collections import Counter
from collections.abc import Callable, Collection, Iterator, Mapping
from dataclasses import dataclass
from xml.etree import ElementTree as ET

from md_doc_converter.converters.docx import reference as _reference
from md_doc_converter.converters.docx.models import ConversionError

WORD_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"


WORD = f"{{{WORD_NS}}}"


REL = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"


PACKAGE_REL = "{http://schemas.openxmlformats.org/package/2006/relationships}"


DRAWING = "{http://schemas.openxmlformats.org/drawingml/2006/main}"


DRAWING_WORD = "{http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing}"


SVG_DRAWING = "{http://schemas.microsoft.com/office/drawing/2016/SVG/main}"


VML = "{urn:schemas-microsoft-com:vml}"


OFFICE = "{urn:schemas-microsoft-com:office:office}"


MC = "{http://schemas.openxmlformats.org/markup-compatibility/2006}"


IMAGE_CONTAINERS = frozenset({WORD + "drawing", WORD + "pict", WORD + "object"})


IMAGE_NODES = frozenset({DRAWING + "blip", VML + "imagedata"})


_TEXT_TAGS = frozenset(
    {WORD + "t", "{http://schemas.openxmlformats.org/officeDocument/2006/math}t"}
)


TEXT_BOX_CONTENT = WORD + "txbxContent"


WORD_SHAPE = "{http://schemas.microsoft.com/office/word/2010/wordprocessingShape}"


GRAPHIC_KINDS = {
    "http://schemas.openxmlformats.org/drawingml/2006/chart": "chart",
    "http://schemas.microsoft.com/office/drawing/2014/chartex": "chart",
    "http://schemas.openxmlformats.org/drawingml/2006/diagram": "SmartArt",
    "http://schemas.microsoft.com/office/word/2010/wordprocessingGroup": "group of shapes",
    "http://schemas.microsoft.com/office/word/2010/wordprocessingCanvas": "drawing canvas",
    "http://schemas.openxmlformats.org/drawingml/2006/lockedCanvas": "drawing canvas",
    "http://schemas.microsoft.com/office/word/2010/wordprocessingInk": "ink",
    "http://schemas.openxmlformats.org/drawingml/2006/picture": "picture without image data",
}


XML_SPACE = "{http://www.w3.org/XML/1998/namespace}space"


def word_text(element: ET.Element) -> str:
    return "".join(node.text or "" for node in element.iter(WORD + "t"))


def paragraph_text(paragraph: ET.Element) -> str:
    return word_text(paragraph).strip()


def word_flag(element: ET.Element | None) -> bool:
    return element is not None and element.get(WORD + "val", "1").casefold() not in {
        "0",
        "false",
        "off",
    }


def word_run(text: str) -> ET.Element:
    run = ET.Element(WORD + "r")
    ET.SubElement(run, WORD + "t", {XML_SPACE: "preserve"}).text = text
    return run


# Far deeper than Word nests a part's elements. The steps that walk them recursively, such as
# writing the XML, take one of the 1,000 frames of Python's recursion limit for each level.
MAX_DEPTH = 500


def read_xml(part: str, data: bytes) -> ET.Element:
    """The XML *data* of the Word part *part*; a ParseError, as for XML that is not well
    formed, for elements nested more than MAX_DEPTH deep."""
    events = ET.iterparse(io.BytesIO(data), events=("start", "end"))
    _start, root = next(events)
    depth = 1
    for event, _element in events:
        depth += 1 if event == "start" else -1
        if depth > MAX_DEPTH:
            raise ET.ParseError(f"{part} nests elements more than {MAX_DEPTH} deep")
    return root


# The prefixes that Pandoc's DOCX reader expects for Word's namespaces.
_CONVENTIONAL_PREFIXES = {
    "w": WORD_NS,
    "r": REL[1:-1],
    "a": DRAWING[1:-1],
    "wp": DRAWING_WORD[1:-1],
    "v": VML[1:-1],
    "o": OFFICE[1:-1],
    "asvg": SVG_DRAWING[1:-1],
    "mc": MC[1:-1],
    "pic": "http://schemas.openxmlformats.org/drawingml/2006/picture",
    "m": "http://schemas.openxmlformats.org/officeDocument/2006/math",
}


def word_xml_bytes(root: ET.Element, original: bytes | None = None) -> bytes:
    """*root* as XML, with Word's conventional prefixes and those that *original* declares.

    Pandoc's DOCX reader finds Word's elements and attributes by their conventional prefixes.
    """
    # Registering a prefix replaces any namespace that had it, so the document's own come last.
    for prefix, namespace in _CONVENTIONAL_PREFIXES.items():
        ET.register_namespace(prefix, namespace)
    if original is not None:
        for _event, declaration in ET.iterparse(io.BytesIO(original), events=("start-ns",)):
            prefix, namespace = declaration
            if prefix and not re.fullmatch(r"ns\d+", prefix):
                ET.register_namespace(prefix, namespace)
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


# Relationship types, such as .../officeDocument, in the Transitional and the Strict forms.
_RELATIONSHIP_TYPES = (
    "http://schemas.openxmlformats.org/officeDocument/2006/relationships/",
    "http://purl.oclc.org/ooxml/officeDocument/relationships/",
)


def part_name(source: str, target: str) -> str:
    """The package part that a relationship of the *source* part targets.

    *source* is "" for the package's own relationships. A target is relative to the folder of
    *source*, or absolute from the package root (ECMA-376 Part 2, 9.3); one outside the package
    is refused.
    """
    decoded = urllib.parse.unquote(target)
    if "\\" in decoded:
        raise ConversionError(f"Unsafe package target: {target!r}")
    if decoded.startswith("/"):
        joined = decoded[1:]
    else:
        joined = posixpath.join(posixpath.dirname(source), decoded)
    name = posixpath.normpath(joined)
    if name.startswith(("../", "/")) or name in {"", ".", ".."}:
        raise ConversionError(f"Package target escapes the DOCX: {target!r}")
    return name


def related_parts(relationships: ET.Element, source: str, kind: str) -> list[str]:
    """The parts that the relationships of *source* of a type, such as "styles", target."""
    names: list[str] = []
    for relation in relationships.iter(PACKAGE_REL + "Relationship"):
        if relation.get("Type") not in {prefix + kind for prefix in _RELATIONSHIP_TYPES}:
            continue
        if relation.get("TargetMode", "").casefold() == "external":
            continue
        try:
            names.append(part_name(source, relation.get("Target", "")))
        except ConversionError:
            continue
    return names


def accept_view(parent: ET.Element) -> None:
    """Accept every tracked change, keep one alternative of each mc:AlternateContent, and
    unwrap content controls, custom XML, bidirectional embeddings and overrides, and
    table-of-contents simple fields.

    As in Word with every change accepted, a paragraph whose mark was deleted joins the
    paragraph after it, and a table whose rows were all deleted is gone.
    """
    joined = [
        paragraph
        for paragraph in parent.iter(WORD + "p")
        if any(
            paragraph.find(f"./{WORD}pPr/{WORD}rPr/{WORD}{name}") is not None
            for name in ("del", "moveFrom")
        )
    ]
    tables = [table for table in parent.iter(WORD + "tbl") if _has_rows(table)]
    _accept_changes(parent)
    _join_paragraphs(parent, joined)
    emptied = [table for table in tables if not _has_rows(table)]
    if not emptied:
        return
    parents = {child: owner for owner in parent.iter() for child in owner}
    for table in emptied:
        owner = parents.get(table)
        if owner is None:
            continue
        owner.remove(table)
        if owner.tag == WORD + "tc" and owner.find(WORD + "p") is None:
            owner.append(ET.Element(WORD + "p"))


def _has_rows(table: ET.Element) -> bool:
    """Whether *table* has a row of its own, perhaps inside a content control."""
    stack = list(table)
    while stack:
        node = stack.pop()
        if node.tag == WORD + "tr":
            return True
        if node.tag != WORD + "tbl":
            stack.extend(node)
    return False


_SHOWN_RUN_CONTENT = frozenset(
    WORD + name for name in ("t", "tab", "ptab", "br", "cr", "sym", "noBreakHyphen", "softHyphen")
)


def paragraph_of(node: ET.Element, parents: Mapping[ET.Element, ET.Element]) -> ET.Element | None:
    """The paragraph that holds *node*; *parents* has the parent of each element."""
    holder = parents.get(node)
    while holder is not None and holder.tag != WORD + "p":
        holder = parents.get(holder)
    return holder


def style_of(paragraph: ET.Element) -> str | None:
    """The id of the style that *paragraph* names."""
    style = paragraph.find(f"./{WORD}pPr/{WORD}pStyle")
    return None if style is None else style.get(WORD + "val")


def style_chain(
    identity: str | None, styles: Mapping[str, ET.Element]
) -> Iterator[tuple[str, ET.Element]]:
    """The style *identity* and each that it is based on, nearest first, with its id. A style that
    *styles* does not have, which ends the chain, is empty."""
    seen: set[str] = set()
    while identity is not None and identity not in seen:
        seen.add(identity)
        style = styles.get(identity, ET.Element(WORD + "style"))
        yield identity, style
        parent = style.find(WORD + "basedOn")
        identity = None if parent is None else parent.get(WORD + "val")


def style_names(paragraph: ET.Element, styles: Mapping[str, ET.Element]) -> list[str]:
    """The names, in lowercase, of the style of *paragraph* and of those that it is based on, but
    not of one that *styles* does not have; a style without a name goes by its id."""
    names: list[str] = []
    for identity, style in style_chain(style_of(paragraph), styles):
        if identity in styles:
            label = style.find(WORD + "name")
            name = None if label is None else label.get(WORD + "val")
            names.append((identity if name is None else name).casefold())
    return names


class RunProperties:
    """Run properties as Word resolves them.

    A run's own properties decide first, then its character style, its paragraph's style,
    and the document defaults, each style with the styles it is based on.
    """

    def __init__(self, styles: ET.Element) -> None:
        self.styles = {
            node.get(WORD + "styleId", ""): node for node in styles.findall(WORD + "style")
        }
        self.default_style = next(
            (
                identity
                for identity, node in self.styles.items()
                if node.get(WORD + "type") == "paragraph"
                and node.get(WORD + "default") in {"1", "true", "on"}
            ),
            None,
        )
        self.defaults = styles.find(f"./{WORD}docDefaults/{WORD}rPrDefault/{WORD}rPr")

    def _chain(self, identity: str | None) -> Iterator[ET.Element]:
        for _identity, style in style_chain(identity, self.styles):
            properties = style.find(WORD + "rPr")
            if properties is not None:
                yield properties

    def settings(
        self, own: ET.Element | None, paragraph: ET.Element | None
    ) -> Iterator[ET.Element]:
        """The run properties that apply, nearest first; *own* is a run's or a paragraph
        mark's w:rPr."""
        if own is not None:
            yield own
            character = own.find(WORD + "rStyle")
            if character is not None:
                yield from self._chain(character.get(WORD + "val"))
        style = None if paragraph is None else style_of(paragraph)
        yield from self._chain(self.default_style if style is None else style)
        if self.defaults is not None:
            yield self.defaults

    def hidden(self, run: ET.Element, paragraph: ET.Element | None) -> bool:
        for properties in self.settings(run.find(WORD + "rPr"), paragraph):
            flag = properties.find(WORD + "vanish")
            if flag is not None:
                return word_flag(flag)
        return False

    def monospace(self, own: ET.Element | None, paragraph: ET.Element | None) -> bool:
        """Whether the Latin font is a monospace one; a theme font is not."""
        for properties in self.settings(own, paragraph):
            fonts = properties.find(WORD + "rFonts")
            if fonts is None:
                continue
            if fonts.get(WORD + "asciiTheme") or fonts.get(WORD + "hAnsiTheme"):
                return False
            name = fonts.get(WORD + "ascii") or fonts.get(WORD + "hAnsi")
            if name:
                return name.strip().casefold() in MONOSPACE_FONTS
        return False

    def underlined(self, own: ET.Element | None, paragraph: ET.Element | None) -> bool:
        """Whether the text is underlined, in any style; as for Pandoc, w:u needs a w:val."""
        for properties in self.settings(own, paragraph):
            underline = properties.find(WORD + "u")
            if underline is not None:
                return underline.get(WORD + "val", "none") not in {"none", "false", "0"}
        return False


def drop_redundant_underline(root: ET.Element, styles: ET.Element) -> int:
    """Remove underline where Markdown would show it twice or as text; return how many runs.

    Links are underlined anyway; heading text becomes anchors; monospace text becomes code,
    which shows a tag as text. Elsewhere underline stays, written as <u>, since Markdown has no
    syntax for it.
    """
    properties = RunProperties(styles)
    changed = 0
    for paragraph in root.iter(WORD + "p"):
        try:
            heading = heading_level(paragraph, properties.styles) is not None
        except ConversionError:
            heading = False
        linked = {
            run
            for link in scoped_iter(paragraph, WORD + "hyperlink")
            for run in scoped_iter(link, WORD + "r")
        }
        for run in scoped_iter(paragraph, WORD + "r"):
            own = run.find(WORD + "rPr")
            if not (heading or run in linked or properties.monospace(own, paragraph)):
                continue
            if not properties.underlined(own, paragraph):
                continue
            if own is None:
                own = ET.Element(WORD + "rPr")
                run.insert(0, own)
            underline = own.find(WORD + "u")
            if underline is None:
                underline = ET.SubElement(own, WORD + "u")
            underline.attrib.clear()
            underline.set(WORD + "val", "none")
            changed += 1
    return changed


# Unicode spaces other than the space, which Markdown editors do not show and text search does
# not match, and the zero-width space, which shows nothing.
UNICODE_SPACES = frozenset(
    "\u00a0\u1680\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200a\u202f\u205f\u3000"
)
ZERO_WIDTH_SPACE = "\u200b"
_LINE_ENDS = frozenset({WORD + "br", WORD + "cr"})
_LINE_SPACES = frozenset({WORD + "tab", WORD + "ptab"})
_LINE_CONTENT = frozenset({WORD + "sym", WORD + "noBreakHyphen", *IMAGE_CONTAINERS})


def _line_parts(paragraph: ET.Element) -> Iterator[ET.Element]:
    """The text, tabs, line ends, and other content of *paragraph*, in order, without the
    paragraphs of its text boxes, which are lines of their own."""
    stack = list(reversed(paragraph))
    while stack:
        node = stack.pop()
        if node.tag in {TEXT_BOX_CONTENT, WORD + "p"}:
            continue
        if node.tag == WORD + "t" or node.tag in _LINE_ENDS | _LINE_SPACES | _LINE_CONTENT:
            yield node
        else:
            stack.extend(reversed(node))


def _plain_paragraph_spaces(paragraph: ET.Element, *, indentable: bool) -> int:
    """Apply plain_spaces() to one paragraph."""
    changed = 0
    texts: dict[ET.Element, list[str]] = {}
    # The characters that start the current line, as (characters, index), and None for a tab.
    lead: list[tuple[list[str], int] | None] = []
    starting = True

    def settle(*, indent: bool) -> None:
        nonlocal changed
        characters = [entry for entry in lead if entry is not None]
        keep = (
            indent
            and len(lead) >= 2
            and any(chars[index] in UNICODE_SPACES for chars, index in characters)
        )
        for chars, index in characters:
            space = chars[index] in UNICODE_SPACES
            replacement = "\u00a0" if keep else " " if space else chars[index]
            changed += replacement != chars[index]
            chars[index] = replacement
        lead.clear()

    for part in _line_parts(paragraph):
        if part.tag in _LINE_ENDS:
            settle(indent=False)
            starting = True
        elif part.tag in _LINE_SPACES:
            if starting:
                lead.append(None)
        elif part.tag != WORD + "t":
            settle(indent=indentable and starting)
            starting = False
        else:
            chars = texts.setdefault(part, list(part.text or ""))
            for index, character in enumerate(chars):
                if character == ZERO_WIDTH_SPACE:
                    continue
                if starting and (character == " " or character in UNICODE_SPACES):
                    lead.append((chars, index))
                    continue
                if starting:
                    settle(indent=indentable)
                    starting = False
                if character in UNICODE_SPACES:
                    chars[index] = " "
                    changed += 1
    settle(indent=False)
    for node, chars in texts.items():
        changed += chars.count(ZERO_WIDTH_SPACE)
        text = "".join(chars).replace(ZERO_WIDTH_SPACE, "")
        if text != (node.text or ""):
            node.text = text
            node.set(XML_SPACE, "preserve")
    return changed


# Word's alt text and titles for images, which Markdown writes as image alt text.
_ALT_TEXT = {
    DRAWING_WORD + "docPr": ("descr", "title"),
    VML + "shape": ("alt", "title", OFFICE + "title"),
    VML + "imagedata": ("alt", "title", OFFICE + "title"),
}


def plain_spaces(root: ET.Element, styles: ET.Element) -> int:
    """Write Unicode spaces as spaces and drop zero-width spaces, in text and in image alt
    text; return how many changed.

    Markdown drops the spaces that start a paragraph, so the spaces that indent a line
    outside a heading, two or more before its text with at least one of them a Unicode
    space, become no-break spaces, which keep the indent that Word shows.
    """
    definitions = {node.get(WORD + "styleId", ""): node for node in styles.findall(WORD + "style")}
    changed = 0
    for paragraph in root.iter(WORD + "p"):
        try:
            indentable = heading_level(paragraph, definitions) is None
        except ConversionError:
            indentable = False
        changed += _plain_paragraph_spaces(paragraph, indentable=indentable)
    for node in root.iter():
        for key in _ALT_TEXT.get(node.tag, ()):
            value = node.get(key)
            if value is None:
                continue
            plain = "".join(
                " " if character in UNICODE_SPACES else character
                for character in value.replace(ZERO_WIDTH_SPACE, "")
            )
            if plain != value:
                changed += sum(
                    character in UNICODE_SPACES or character == ZERO_WIDTH_SPACE
                    for character in value
                )
                node.set(key, plain)
    return changed


NO_BREAK_HYPHEN = "\u2011"
LEFT_TO_RIGHT_MARK = "\u200e"
_RIGHT_TO_LEFT_SETTINGS = frozenset({WORD + "rtl", WORD + "bidi", WORD + "bidiVisual"})


def _right_to_left(*roots: ET.Element) -> bool:
    """Whether *roots* hold right-to-left text, or turn on a right-to-left setting."""
    for root in roots:
        for node in root.iter():
            if node.tag in _RIGHT_TO_LEFT_SETTINGS and word_flag(node):
                return True
            if node.tag in _TEXT_TAGS and any(
                ord(character) >= 0x590
                and unicodedata.bidirectional(character) in {"R", "AL", "AN"}
                for character in node.text or ""
            ):
                return True
    return False


def plain_hyphens_and_marks(root: ET.Element, styles: ET.Element, *notes: ET.Element) -> int:
    """Write Word's no-break hyphens as hyphens and, without right-to-left text, drop
    left-to-right marks, in the text and alt text of *root* and *notes*; return how many changed.

    Few fonts have the no-break hyphen, which text search does not match to a hyphen, and
    Word puts left-to-right marks, which show nothing, in cross-references and caption
    numbers; they change nothing in a document without right-to-left text or settings.
    """
    marks = "" if _right_to_left(root, styles, *notes) else LEFT_TO_RIGHT_MARK
    changed = 0

    def plain(text: str) -> str:
        nonlocal changed
        result = text.replace(NO_BREAK_HYPHEN, "-")
        if marks:
            result = result.replace(marks, "")
        changed += sum(text.count(character) for character in NO_BREAK_HYPHEN + marks)
        return result

    for part in (root, *notes):
        for run in part.iter(WORD + "r"):
            for index, child in enumerate(list(run)):
                if child.tag == WORD + "noBreakHyphen":
                    hyphen = ET.Element(WORD + "t")
                    hyphen.text = "-"
                    run[index] = hyphen
                    changed += 1
        for node in part.iter():
            if node.tag == WORD + "t" and node.text:
                node.text = plain(node.text)
            for key in _ALT_TEXT.get(node.tag, ()):
                value = node.get(key)
                if value:
                    node.set(key, plain(value))
    return changed


def drop_hidden_text(root: ET.Element, styles: ET.Element) -> int:
    """Remove the text that Word's Hidden font effect hides; return how many runs had some.

    Word neither shows nor prints hidden text; RunProperties decides which runs are hidden.
    A hidden run keeps its field characters and pictures, so fields stay whole.
    """
    properties = RunProperties(styles)
    parents = {child: owner for owner in root.iter() for child in owner}
    dropped = 0
    for run in list(root.iter(WORD + "r")):
        paragraph = paragraph_of(run, parents)
        shown = [child for child in run if child.tag in _SHOWN_RUN_CONTENT]
        if not shown or not properties.hidden(run, paragraph):
            continue
        for child in shown:
            run.remove(child)
        dropped += 1
        owner = parents.get(run)
        if owner is not None and all(child.tag == WORD + "rPr" for child in run):
            owner.remove(run)
    return dropped


MONOSPACE_FONTS = frozenset(
    {
        "andale mono",
        "cascadia code",
        "cascadia mono",
        "consolas",
        "courier",
        "courier new",
        "dejavu sans mono",
        "fira code",
        "fira mono",
        "liberation mono",
        "lucida console",
        "lucida sans typewriter",
        "menlo",
        "monaco",
        "roboto mono",
        "source code pro",
        "ubuntu mono",
    }
)


# Word's AutoCorrect typography, which breaks code: curly quotes, dashes for "-" and "--",
# an ellipsis for "...", and no-break hyphens. No-break spaces are already spaces.
_CODE_TYPOGRAPHY = {
    "\u2018": "'",
    "\u2019": "'",
    "\u201a": "'",
    "\u201b": "'",
    "\u201c": '"',
    "\u201d": '"',
    "\u201e": '"',
    "\u201f": '"',
    "\u2013": "-",
    "\u2014": "--",
    "\u2026": "...",
    "\u2011": "-",
}
_STRAIGHTEN = str.maketrans(_CODE_TYPOGRAPHY)


def straighten_code(text: str) -> tuple[str, int]:
    """*text* with Word's typography undone, and how many characters changed."""
    return text.translate(_STRAIGHTEN), sum(text.count(character) for character in _CODE_TYPOGRAPHY)


def code_text(paragraph: ET.Element) -> str:
    """The text of a code paragraph: tabs as four spaces, line breaks as new lines, the
    no-break spaces that indent it as spaces, and a phonetic guide in parentheses after its
    base text."""
    return "".join(" " if piece in UNICODE_SPACES else piece for piece in _code_text(paragraph))


def _code_text(element: ET.Element) -> str:
    # A phonetic guide's runs are written with its w:ruby: its base text, then the guide, which
    # Word stores first.
    in_ruby = {run for ruby in element.iter(WORD + "ruby") for run in ruby.iter(WORD + "r")}
    pieces: list[str] = []
    for run in scoped_iter(element, WORD + "r"):
        if run in in_ruby:
            continue
        for child in run:
            if child.tag == WORD + "t":
                pieces.append(child.text or "")
            elif child.tag in {WORD + "tab", WORD + "ptab"}:
                pieces.append("    ")
            elif child.tag in {WORD + "br", WORD + "cr"}:
                pieces.append("\n")
            elif child.tag == WORD + "noBreakHyphen":
                pieces.append("-")
            elif child.tag == WORD + "ruby":
                base, guide = child.find(WORD + "rubyBase"), child.find(WORD + "rt")
                pieces.append("" if base is None else _code_text(base))
                if guide is not None and word_text(guide).strip():
                    pieces.append(f"({_code_text(guide)})")
    return "".join(pieces)


def _shows(node: ET.Element) -> bool:
    """Whether *node* itself shows something: text, a symbol, or a picture or text box."""
    return (
        (node.tag in _TEXT_TAGS and bool((node.text or "").strip()))
        or node.tag == WORD + "sym"
        or node.tag in IMAGE_CONTAINERS
    )


def shows_content(element: ET.Element) -> bool:
    """Whether *element* shows text, a symbol, or a picture; text boxes are pictures here."""
    return any(_shows(node) for node in scoped_iter(element))


def _join_paragraphs(root: ET.Element, joined: list[ET.Element]) -> None:
    """Join each paragraph whose mark was deleted to the next one, which keeps its properties.

    With no paragraph to join, an empty one stays without its list numbering, so it does
    not become an empty list item.
    """
    if not joined:
        return
    parents = {child: owner for owner in root.iter() for child in owner}
    for paragraph in reversed(joined):
        container = parents.get(paragraph)
        if container is None:
            continue
        siblings = list(container)
        position = siblings.index(paragraph)
        following = siblings[position + 1] if position + 1 < len(siblings) else None
        if following is not None and following.tag == WORD + "p":
            start = 1 if following.find(WORD + "pPr") is not None else 0
            content = [child for child in paragraph if child.tag != WORD + "pPr"]
            for offset, node in enumerate(content):
                following.insert(start + offset, node)
            container.remove(paragraph)
        elif not shows_content(paragraph):
            turn_off_numbering(paragraph)


def turn_off_numbering(paragraph: ET.Element) -> None:
    """Give *paragraph* numId 0, which also turns off numbering that a list style gives it."""
    properties = paragraph.find(WORD + "pPr")
    if properties is None:
        properties = ET.Element(WORD + "pPr")
        paragraph.insert(0, properties)
    for numbering in properties.findall(WORD + "numPr"):
        properties.remove(numbering)
    numbering = ET.Element(WORD + "numPr")
    ET.SubElement(numbering, WORD + "numId", {WORD + "val": "0"})
    properties.insert(1 if properties.find(WORD + "pStyle") is not None else 0, numbering)


# The containers whose content takes their place, for the steps that look at a paragraph's own
# runs. Markdown cannot show the direction of a w:dir or w:bdo.
_UNWRAPPED = frozenset(WORD + name for name in ("ins", "moveTo", "sdt", "customXml", "dir", "bdo"))


def _accept_changes(parent: ET.Element) -> None:
    for child in list(parent):
        if child.tag == WORD + "tr" and child.find(f"./{WORD}trPr/{WORD}del") is not None:
            parent.remove(child)
            continue
        if child.tag in {WORD + "del", WORD + "moveFrom"} or (
            isinstance(child.tag, str)
            and child.tag.startswith(WORD)
            and child.tag.endswith("PrChange")
        ):
            parent.remove(child)
            continue
        if child.tag == MC + "AlternateContent":
            choices = list(child.findall(MC + "Choice"))
            fallback = child.find(MC + "Fallback")
            for choice in choices:
                _accept_changes(choice)
            # One image outside text boxes marks a picture that Pandoc reads; otherwise the
            # fallback is usually VML, whose text-box text Pandoc keeps.
            selected = next(
                (
                    choice
                    for choice in choices
                    if sum(node.tag in IMAGE_NODES for node in scoped_iter(choice)) == 1
                ),
                fallback if fallback is not None else next(iter(choices), None),
            )
            position = list(parent).index(child)
            parent.remove(child)
            if selected is None:
                continue
            _accept_changes(selected)
            for offset, item in enumerate(list(selected)):
                parent.insert(position + offset, item)
            continue
        _accept_changes(child)
        if child.tag in _UNWRAPPED:
            container = child.find(WORD + "sdtContent") if child.tag == WORD + "sdt" else child
            position = list(parent).index(child)
            parent.remove(child)
            if container is None:
                continue
            for offset, item in enumerate(list(container)):
                parent.insert(position + offset, item)
    for child in list(parent):
        if child.tag == WORD + "fldSimple" and re.match(
            r"\s*TOC\b", child.get(WORD + "instr", ""), re.IGNORECASE
        ):
            position = list(parent).index(child)
            parent.remove(child)
            for offset, item in enumerate(list(child)):
                parent.insert(position + offset, item)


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


def _split_run_children(
    parent: ET.Element, boundaries: frozenset[str], *, group_content: bool = False
) -> None:
    """Isolate structural run children without losing content or run formatting."""
    for run in list(parent.findall(WORD + "r")):
        content = [child for child in run if child.tag != WORD + "rPr"]
        if len(content) < 2 or not any(child.tag in boundaries for child in content):
            continue
        position = list(parent).index(run)
        properties = run.find(WORD + "rPr")
        parent.remove(run)
        segments: list[list[ET.Element]] = []
        for child in content:
            if (
                not group_content
                or child.tag in boundaries
                or not segments
                or segments[-1][-1].tag in boundaries
            ):
                segments.append([child])
            else:
                segments[-1].append(child)
        for offset, segment in enumerate(segments):
            replacement = ET.Element(WORD + "r", run.attrib)
            if properties is not None:
                replacement.append(copy.deepcopy(properties))
            replacement.extend(segment)
            parent.insert(position + offset, replacement)


def _complex_fields(parent: ET.Element) -> list[tuple[int, int, str, list[ET.Element]]]:
    _split_run_children(parent, frozenset({WORD + "fldChar"}), group_content=True)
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
        _split_run_children(parent, frozenset({WORD + "fldChar"}), group_content=True)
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
    _split_run_children(container, frozenset({WORD + "fldChar"}), group_content=True)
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
            if start is not None and any(map(_shows, current.result)):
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


def split_drawing_runs(root: ET.Element) -> None:
    for parent in root.iter():
        _split_run_children(parent, IMAGE_CONTAINERS)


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
            and not any(map(_shows, current.result))
        )

    return _paragraphs_with(root, shows_nothing)


def zero_paragraph_references(root: ET.Element) -> list[ET.Element]:
    r"""The paragraph of each cross-reference to a paragraph's number, a REF field with the \n,
    \r or \w switch, whose cached result is 0.

    Word gives 0 as the number of a paragraph that has none, as when the heading that a
    cross-reference refers to has lost its number.
    """

    def shows_zero(current: _Field) -> bool:
        text = "".join(node.text or "" for node in current.result if node.tag in _TEXT_TAGS)
        # Word can put a left-to-right mark, which shows nothing, before the number.
        text = "".join(letter for letter in text if unicodedata.category(letter) != "Cf")
        return text.strip() == "0" and _PARAGRAPH_NUMBER.match(current.code) is not None

    return _paragraphs_with(root, shows_zero)


def scoped_iter(node: ET.Element, tag: str | None = None) -> Iterator[ET.Element]:
    """Pre-order elements outside text boxes, whose paragraphs the preparation moves after the
    paragraph that each is anchored to."""
    stack = [node]
    while stack:
        current = stack.pop()
        if tag is None or current.tag == tag:
            yield current
        stack.extend(child for child in reversed(current) if child.tag != TEXT_BOX_CONTENT)


def unit_image_nodes(unit: ET.Element) -> list[ET.Element]:
    return [node for node in scoped_iter(unit) if node.tag in IMAGE_NODES]


def _outer_containers(root: ET.Element) -> Iterator[ET.Element]:
    stack = [root]
    while stack:
        node = stack.pop()
        if node.tag in IMAGE_CONTAINERS:
            yield node
            continue
        stack.extend(child for child in reversed(node) if child.tag != TEXT_BOX_CONTENT)


def image_units(root: ET.Element) -> list[ET.Element]:
    """Outermost image containers outside text boxes that hold at least one image."""
    return [node for node in _outer_containers(root) if unit_image_nodes(node)]


def image_containers_without_images(root: ET.Element) -> list[ET.Element]:
    """Outermost drawings outside text boxes that hold no image."""
    return [node for node in _outer_containers(root) if not unit_image_nodes(node)]


def container_kind(node: ET.Element) -> str:
    """Name a drawing without an image, for reports; never its document text."""
    if node.tag == WORD + "object":
        ole = next(node.iter(OFFICE + "OLEObject"), None)
        program = ole.get("ProgID", "") if ole is not None else ""
        return f"embedded object without preview ({program})" if program else "embedded object"
    if node.tag == WORD + "drawing":
        data = next(node.iter(DRAWING + "graphicData"), None)
        uri = data.get("uri", "") if data is not None else ""
        if uri.endswith("/wordprocessingShape"):
            return (
                "DrawingML text box"
                if next(node.iter(WORD_SHAPE + "txbx"), None) is not None
                else "shape"
            )
        if uri in GRAPHIC_KINDS:
            return GRAPHIC_KINDS[uri]
        return f"drawing ({uri.rstrip('/').rsplit('/', 1)[-1]})" if uri else "empty drawing"
    if any(item.get(OFFICE + "hr", "").casefold() in {"t", "true"} for item in node.iter()):
        return "horizontal line"
    if next(node.iter(VML + "textbox"), None) is not None:
        return "VML text box"
    if next(node.iter(WORD + "control"), None) is not None:
        return "form control"
    if next(node.iter(VML + "group"), None) is not None:
        return "group of shapes"
    return "shape" if any(item.tag.startswith(VML) for item in node) else "empty picture"


def heading_level(paragraph: ET.Element, styles: Mapping[str, ET.Element]) -> int | None:
    """The heading level of *paragraph*, None for body text: its own outline level; or that of the
    nearest style in its chain with one, or with an id such as Heading2; or Pandoc's."""
    level: int | None = None
    for identity, holder in [("", paragraph), *style_chain(style_of(paragraph), styles)]:
        named = re.fullmatch(r"heading\s*([1-9])", identity, re.IGNORECASE)
        outline = holder.find(f"./{WORD}pPr/{WORD}outlineLvl")
        if named is not None:
            level = int(named[1])
            break
        if outline is not None:
            value = outline.get(WORD + "val", "")
            if not value.isdigit() or int(value) > 9:
                raise ConversionError(f"Invalid Word outline level: {value!r}")
            # Word's outline level 9 is body text.
            level = None if value == "9" else int(value) + 1
            break
    if level is None:
        level = pandoc_heading(paragraph, styles)
    if level is not None and level > 6:
        raise ConversionError(f"Cannot faithfully express Word heading level {level} in Markdown")
    return level


def _abstract_lists(numbering: ET.Element) -> dict[str, ET.Element]:
    return {
        node.get(WORD + "abstractNumId", ""): node
        for node in numbering.findall(WORD + "abstractNum")
    }


def link_numbering_styles(numbering: ET.Element, styles: dict[str, ET.Element]) -> bool:
    """Point each list at the definition its Word list style links to; True if any changed.

    A list style can take its definition from another list style. Pandoc follows such a
    w:numStyleLink, but not one that leads to another, so a list defined through a chain of
    list styles would lose its levels.
    """
    abstracts = _abstract_lists(numbering)
    instances = {node.get(WORD + "numId", ""): node for node in numbering.findall(WORD + "num")}

    def definition(identity: str) -> str | None:
        seen: set[str] = set()
        while identity not in seen:
            seen.add(identity)
            abstract = abstracts.get(identity)
            if abstract is None:
                return None
            link = abstract.find(WORD + "numStyleLink")
            if link is None:
                return identity
            style = styles.get(link.get(WORD + "val", ""))
            number = None if style is None else style.find(f"./{WORD}pPr/{WORD}numPr/{WORD}numId")
            instance = None if number is None else instances.get(number.get(WORD + "val", ""))
            target = None if instance is None else instance.find(WORD + "abstractNumId")
            if target is None:
                return None
            identity = target.get(WORD + "val", "")
        return None

    changed = False
    for instance in numbering.findall(WORD + "num"):
        reference = instance.find(WORD + "abstractNumId")
        if reference is None:
            continue
        identity = reference.get(WORD + "val", "")
        resolved = definition(identity)
        if resolved is not None and resolved != identity:
            reference.set(WORD + "val", resolved)
            changed = True
    return changed


def _lists(numbering: ET.Element) -> Iterator[tuple[str, str | None, dict[str, ET.Element]]]:
    """Each Word list: its numId, its abstract list, if that is defined, and its levels by ilvl,
    as Pandoc looks them up: those that the list overrides, else its abstract list's."""
    abstracts = _abstract_lists(numbering)
    for instance in numbering.findall(WORD + "num"):
        reference = instance.find(WORD + "abstractNumId")
        identity = "" if reference is None else reference.get(WORD + "val", "")
        abstract = abstracts.get(identity)
        levels = {
            level.get(WORD + "ilvl", ""): level
            for level in ([] if abstract is None else abstract.findall(WORD + "lvl"))
        }
        for override in instance.findall(WORD + "lvlOverride"):
            level = override.find(WORD + "lvl")
            if level is not None:
                levels[override.get(WORD + "ilvl", "")] = level
        yield instance.get(WORD + "numId", ""), None if abstract is None else identity, levels


def numbered_lists(numbering: ET.Element) -> frozenset[str]:
    """The numIds whose list definition has levels; Word numbers only their paragraphs."""
    return frozenset(number for number, _abstract, levels in _lists(numbering) if levels)


def _unlabeled(level: ET.Element) -> bool:
    text = level.find(WORD + "lvlText")
    return (
        text is not None
        and not text.get(WORD + "val")
        and level.find(WORD + "lvlPicBulletId") is None
    )


def unlabeled_lists(numbering: ET.Element) -> frozenset[str]:
    """The numIds whose every level shows no number or bullet: an empty level text and no
    picture bullet, as a list that Word uses only to indent its paragraphs has."""
    return frozenset(
        number
        for number, _abstract, levels in _lists(numbering)
        if levels and all(map(_unlabeled, levels.values()))
    )


def left_indent(properties: ET.Element | None) -> int | None:
    """The left indent, in twips, that the paragraph or list level properties *properties* give."""
    indent = None if properties is None else properties.find(WORD + "ind")
    value = "" if indent is None else indent.get(WORD + "left", indent.get(WORD + "start", ""))
    return int(value) if re.fullmatch(r"-?[0-9]+", value) else None


@dataclass(frozen=True)
class ListLevel:
    """A level of a Word list: the abstract list that Pandoc numbers and nests it by, where its
    text starts, in twips, if the level says, and whether it shows a number, rather than a
    bullet, only text or nothing."""

    abstract: str
    indent: int | None
    numbered: bool


def _level_shows_number(level: ET.Element) -> bool:
    """Whether the text of the list level *level* holds a number, such as %1, that Word shows."""
    text = level.find(WORD + "lvlText")
    style = level.find(WORD + "numFmt")
    return (
        text is not None
        and re.search(r"%[1-9]", text.get(WORD + "val", "")) is not None
        and (style is None or style.get(WORD + "val") != "none")
    )


def list_levels(numbering: ET.Element) -> dict[tuple[str, str], ListLevel]:
    """Each level of each Word list whose abstract list is defined, by numId and ilvl."""
    return {
        (number, ilvl): ListLevel(
            abstract, left_indent(level.find(WORD + "pPr")), _level_shows_number(level)
        )
        for number, abstract, levels in _lists(numbering)
        if abstract is not None
        for ilvl, level in levels.items()
    }


def _numbering_properties(
    paragraph: ET.Element, styles: Mapping[str, ET.Element], child: str = "numId"
) -> ET.Element | None:
    """The w:numPr that gives *paragraph* its w:*child*: its own, or that of its style chain."""
    for _identity, holder in [("", paragraph), *style_chain(style_of(paragraph), styles)]:
        numbering = holder.find(f"./{WORD}pPr/{WORD}numPr")
        if numbering is not None and numbering.find(WORD + child) is not None:
            return numbering
    return None


def numbering_reference(paragraph: ET.Element, styles: dict[str, ET.Element]) -> str | None:
    """The numId that applies to *paragraph*, directly or through its style chain; 0 is none."""
    numbering = _numbering_properties(paragraph, styles)
    number = None if numbering is None else numbering.find(WORD + "numId")
    if number is None:
        return None
    value = number.get(WORD + "val", "")
    if not value.isdigit():
        raise ConversionError(f"Invalid Word numbering identity: {value!r}")
    return value


def numbering_level(paragraph: ET.Element, styles: dict[str, ET.Element]) -> str:
    """The ilvl of *paragraph*'s list level, as Pandoc reads it: that of the w:numPr that gives
    its numId, 0 if that gives none."""
    numbering = _numbering_properties(paragraph, styles)
    level = None if numbering is None else numbering.find(WORD + "ilvl")
    return "0" if level is None else level.get(WORD + "val", "0")


def heading_numbering(
    paragraph: ET.Element, styles: dict[str, ET.Element], number: str
) -> ET.Element:
    """Direct numbering to keep when replacing a heading's style. Its level can come from
    a different style than its list number."""
    numbering = ET.Element(WORD + "numPr")
    properties = _numbering_properties(paragraph, styles, "ilvl")
    if properties is not None:
        level = properties.find(WORD + "ilvl")
        assert level is not None
        numbering.append(copy.deepcopy(level))
    ET.SubElement(numbering, WORD + "numId", {WORD + "val": number})
    return numbering


def is_list_item(
    paragraph: ET.Element, styles: dict[str, ET.Element], numbered: Collection[str]
) -> bool:
    """Whether Word numbers *paragraph*; *numbered* holds the numIds that define a list."""
    value = numbering_reference(paragraph, styles)
    return value is not None and int(value) != 0 and value in numbered


def pandoc_heading(paragraph: ET.Element, styles: Mapping[str, ET.Element]) -> int | None:
    """The level at which Pandoc reads *paragraph* as a heading, the N of a style in its chain
    that is named "heading N"; None if there is none.

    Pandoc never makes such a paragraph a list item, whatever its numbering.
    """
    for name in style_names(paragraph, styles):
        match = re.fullmatch(r"heading ([0-9]+)", name)
        if match is not None and int(match[1]) > 0:
            return int(match[1])
    return None
