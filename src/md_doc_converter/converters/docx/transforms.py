"""Rewrite Pandoc's tree of a prepared Word document into the Markdown that docx-to-md writes."""

from __future__ import annotations

import json
import re
import unicodedata
import uuid
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path

from md_doc_converter.converters.docx import media as _media
from md_doc_converter.converters.docx import ooxml as _ooxml
from md_doc_converter.converters.docx import reference as _reference
from md_doc_converter.converters.docx import tree as _tree
from md_doc_converter.converters.docx.diagnostics import TransformReport
from md_doc_converter.converters.docx.models import ConversionError, ConversionPaths
from md_doc_converter.converters.docx.prepare.document import PreparedDocument
from md_doc_converter.converters.docx.tables import EMPTY_ITEMS
from md_doc_converter.converters.docx.tree import Element, JSONValue, MathSyntax
from md_doc_converter.markdown import addresses as _addresses
from md_doc_converter.markdown import syntax as _syntax
from md_doc_converter.pandoc import decode_document

_CAPTIONED = "image(s) described by their caption"
_LISTS = frozenset({"BulletList", "OrderedList"})
_IN_LIST_ITEMS = "table(s) and paragraph(s) indented into a Word list item kept in it"
NOT_JOINED = (
    "Word list after a table or paragraph indented into it could not be joined to it; "
    "kept as Pandoc reads it"
)


def _children(element: Element, position: int) -> list[Element]:
    return [_tree.node(child) for child in _tree.items(_tree.items(element["c"])[position])]


def _paragraph(block: Element) -> Element:
    """A plain block, which Markdown would run into the next one, as a paragraph."""
    return _tree.element("Para", block["c"]) if block["t"] == "Plain" else block


# Pandoc reads the arrows of symbol fonts, such as Wingdings, as characters of Unicode's
# Supplemental Arrows-C block, which few fonts have, so PDFs and browsers show boxes for them.
# Each that points one way becomes the arrow that every font has. Unicode never renames a
# character, so the block as Unicode 7.0 defined it maps the same with every Python.
_ARROW_DIRECTIONS = (
    ("NORTH WEST", "\u2196"),
    ("NORTH EAST", "\u2197"),
    ("SOUTH EAST", "\u2198"),
    ("SOUTH WEST", "\u2199"),
    ("LEFT RIGHT", "\u2194"),
    ("UP DOWN", "\u2195"),
    ("LEFTWARDS", "\u2190"),
    ("UPWARDS", "\u2191"),
    ("RIGHTWARDS", "\u2192"),
    ("DOWNWARDS", "\u2193"),
)


def _arrow_table() -> dict[int, str]:
    table: dict[int, str] = {}
    for code in range(0x1F800, 0x1F8AE):
        name = unicodedata.name(chr(code), "")
        arrows = {arrow for words, arrow in _ARROW_DIRECTIONS if words in name}
        if len(arrows) == 1:
            table[code] = arrows.pop()
    return table


PLAIN_ARROWS = _arrow_table()


def plain_arrows(blocks: list[JSONValue], report: TransformReport) -> None:
    """Write each symbol font's arrow, in text and image alt text, as the arrow every font has."""
    changed = 0
    for element in _tree.walk(blocks):
        if element["t"] == "Str" and isinstance(text := element["c"], str):
            plain = text.translate(PLAIN_ARROWS)
            if plain != text:
                changed += sum(ord(character) in PLAIN_ARROWS for character in text)
                element["c"] = plain
    report.applied("symbols", count=changed)


# What each ruby marker becomes, in HTML and in text. A browser that shows no ruby shows the guide
# in parentheses, as the text does.
_RUBY_HTML = {"B": "<ruby>", "G": "<rp>(</rp><rt>", "E": "</rt><rp>)</rp></ruby>"}
_RUBY_TEXT = {"B": "", "G": "(", "E": ")"}


def drop_counters(blocks: list[JSONValue], marker: str) -> None:
    """Remove the headings of *marker*, which the preparation adds so that Pandoc counts each
    numbered Word heading made a paragraph in its list."""
    if not marker:
        return

    def block(element: Element) -> list[Element]:
        if element["t"] == "Header" and _tree.stringify(_tree.items(element["c"])[2]) == marker:
            return []
        return [element]

    _tree.rewrite(blocks, block=block)


def write_ruby(blocks: list[JSONValue], marker: str, *, html: bool = True) -> None:
    """Write each Word phonetic guide marked with *marker* as HTML ruby. Without *html*, and in a
    code block, which holds none, write the guide in parentheses after its text."""
    if not marker:
        return
    pattern = re.compile(re.escape(marker) + "([BGE])")

    def in_text(text: str) -> str:
        return pattern.sub(lambda match: _RUBY_TEXT[match[1]], text)

    def inline(element: Element) -> list[Element]:
        if element["t"] != "Str" or marker not in _tree.text(element["c"]):
            return [element]
        if not html:
            return [_tree.string(in_text(_tree.text(element["c"])))]
        pieces = pattern.split(_tree.text(element["c"]))
        return [
            _tree.raw_inline("html", _RUBY_HTML[piece]) if index % 2 else _tree.string(piece)
            for index, piece in enumerate(pieces)
            if index % 2 or piece
        ]

    _tree.rewrite(blocks, inline=inline)
    for element in _tree.walk(blocks):
        if element["t"] == "CodeBlock":
            content = _tree.items(element["c"])
            content[1] = in_text(_tree.text(content[1]))


def unwrap_containers(blocks: list[JSONValue]) -> None:
    """Keep the content of the figures, divs, spans and small caps that Markdown cannot hold.

    A figure becomes its picture and then its caption, each a paragraph. A highlight is written
    <mark>, as in a table cell. A chart or diagram, which has no picture, goes; the
    preparation reported it. The spans of Word bookmarks stay, for the bookmarks module.
    """

    def block(element: Element) -> list[Element]:
        if element["t"] == "Figure":
            _attributes, caption, content = _tree.items(element["c"])
            figure = [*_tree.items(content), *_tree.items(_tree.items(caption)[1])]
            return [_paragraph(_tree.node(child)) for child in figure]
        if element["t"] == "Div":
            return _children(element, 1)
        return [element]

    def inline(element: Element) -> list[Element]:
        if element["t"] == "SmallCaps":
            return [_tree.node(child) for child in _tree.items(element["c"])]
        if element["t"] != "Span":
            return [element]
        identity, classes, _attributes = _tree.items(_tree.items(element["c"])[0])
        names = {_tree.text(name) for name in _tree.items(classes)}
        if "anchor" in names and identity:
            return [element]
        content = _children(element, 1)
        if names & {"chart", "diagram"}:
            return []
        if "mark" in names:
            return [
                _tree.raw_inline("html", "<mark>"),
                *content,
                _tree.raw_inline("html", "</mark>"),
            ]
        return content

    _tree.rewrite(blocks, block=block, inline=inline)


def _one_line(inlines: list[JSONValue]) -> None:
    """Make *inlines*, and the inlines that they hold, one line: a break becomes a space."""
    for value in _tree.lists(inlines, skip=frozenset({"Note"})):
        if _tree.kind(value) != "inline":
            continue
        result: list[JSONValue] = []
        for child in value:
            item = _tree.node(child)
            if item["t"] in _tree.BREAKS:
                if result and _tree.tag(result[-1]) == "Space":
                    continue
                item = _tree.element("Space")
            result.append(item)
        value[:] = result
    while inlines and _tree.tag(inlines[0]) == "Space":
        del inlines[0]
    while inlines and _tree.tag(inlines[-1]) == "Space":
        del inlines[-1]


def single_lines(blocks: list[JSONValue], report: TransformReport) -> None:
    """Write each heading and link text on one line, which Markdown needs: a Word line break
    in one becomes a space. The breaks that start or end a heading, which show nothing, as
    those of a paragraph, go. Those that start or end a link's text move outside it, where
    they show. A note that one refers to keeps its line breaks."""

    def outside(element: Element) -> list[Element]:
        if element["t"] != "Link":
            return [element]
        text = _tree.items(_tree.items(element["c"])[1])
        before = _trim_breaks(text, end=False)
        after = _trim_breaks(text, end=True)
        return [*_shown(before), element, *_shown(after)]

    _tree.rewrite(blocks, inline=outside)
    notes = frozenset({"Note"})
    for element in _tree.walk(blocks):
        if element["t"] not in {"Header", "Link"}:
            continue
        inlines = _tree.items(_tree.items(element["c"])[2 if element["t"] == "Header" else 1])
        if element["t"] == "Header":
            _trim_breaks(inlines, end=False)
            _trim_breaks(inlines, end=True)
            if any(found["t"] == "LineBreak" for found in _tree.walk(inlines, skip=notes)):
                report.skipped(
                    "headings",
                    "Word line break in a heading; a Markdown heading is one line",
                    section="markdown",
                )
        _one_line(inlines)


def _invisible_markup(value: JSONValue) -> bool:
    """Whether *value* is the span of a Word bookmark or a tag of a highlight, as
    unwrap_containers keeps them, which show nothing."""
    element = _tree.node(value)
    if element["t"] == "RawInline":
        return _tree.items(element["c"]) in (["html", "<mark>"], ["html", "</mark>"])
    if element["t"] != "Span":
        return False
    attributes, content = _tree.items(element["c"])
    identity, classes, _attributes = _tree.items(attributes)
    return bool(identity) and "anchor" in _tree.items(classes) and not _tree.items(content)


def _shown(breaks: list[JSONValue]) -> list[Element]:
    """What *breaks* show between the words around them."""
    if any(_tree.tag(value) == "LineBreak" for value in breaks):
        return [_tree.element("LineBreak")]
    return [_tree.element("Space")] if breaks else []


def _trim_breaks(inlines: list[JSONValue], *, end: bool) -> list[JSONValue]:
    """Remove the breaks and spaces at one end of *inlines*, inside formatting there too, and
    the formatting that they leave empty. The breaks beyond a bookmark or a highlight's tag go
    too. Return the breaks and spaces removed."""
    removed: list[JSONValue] = []
    step = -1 if end else 1
    path: list[tuple[list[JSONValue], int]] = []
    current = inlines
    index = len(current) - 1 if end else 0
    while True:
        while 0 <= index < len(current):
            value = current[index]
            if _tree.tag(value) in _tree.BREAKS:
                removed.append(current.pop(index))
                if end:
                    index -= 1
            elif _invisible_markup(value):
                index += step
            elif _tree.tag(value) in _tree.WRAPPERS:
                path.append((current, index))
                current = _tree.items(_tree.node(value)["c"])
                index = len(current) - 1 if end else 0
            else:
                return removed
        if not path:
            return removed
        # The formatting shows nothing at this end, so the breaks beyond it go too.
        holder, position = path.pop()
        if current:
            index = position + step
        else:
            del holder[position]
            index = position - 1 if end else position
        current = holder


def _split_at_blank_lines(inlines: list[JSONValue]) -> list[list[JSONValue]]:
    """*inlines* split where two or more line breaks in a row leave a blank line."""
    parts: list[list[JSONValue]] = [[]]
    index = 0
    while index < len(inlines):
        after = index
        breaks = 0
        while after < len(inlines) and _tree.tag(inlines[after]) in _tree.BREAKS:
            breaks += _tree.tag(inlines[after]) == "LineBreak"
            after += 1
        if breaks >= 2 and parts[-1] and after < len(inlines):
            parts.append([])
            index = after
            continue
        parts[-1].extend(inlines[index : max(after, index + 1)])
        index = max(after, index + 1)
    return parts


def tidy_line_breaks(blocks: list[JSONValue]) -> None:
    """Keep Word line breaks as Markdown can show them.

    A break that starts or ends a paragraph shows nothing in Word, and Markdown would show a
    backslash for one at the end. Two or more in a row leave a blank line, which Markdown
    writes as a new paragraph; in a table cell they stay line breaks.
    """

    def block(element: Element) -> list[Element]:
        if element["t"] not in {"Para", "Plain"}:
            return [element]
        inlines = _tree.items(element["c"])
        _trim_breaks(inlines, end=False)
        _trim_breaks(inlines, end=True)
        parts = _split_at_blank_lines(inlines)
        if len(parts) == 1:
            return [element]
        for part in parts:
            _trim_breaks(part, end=True)
        return [_tree.element("Para", part) for part in parts]

    _tree.rewrite(blocks, block=block, skip=frozenset({"Table"}))

    def cell(element: Element) -> list[Element]:
        if element["t"] in {"Para", "Plain"}:
            inlines = _tree.items(element["c"])
            _trim_breaks(inlines, end=False)
            _trim_breaks(inlines, end=True)
        return [element]

    for table in [found for found in _tree.walk(blocks) if found["t"] == "Table"]:
        _tree.rewrite(table, block=cell)


def short_rules(blocks: list[JSONValue]) -> None:
    """Write horizontal lines as ---, rather than Pandoc's line of 72 dashes; a table writes
    its own, but not those of the notes that it refers to."""
    for element in _outside_tables(blocks):
        if element["t"] == "HorizontalRule":
            element.update(_tree.raw_block("gfm", "---"))


def merge_code(blocks: list[JSONValue]) -> None:
    """Join adjacent code spans, which Markdown would read as one with backticks inside.

    Pandoc's Markdown writers write them back to back
    (https://github.com/jgm/pandoc/issues/11993).
    """
    for value in _tree.lists(blocks):
        if _tree.kind(value) != "inline":
            continue
        merged: list[JSONValue] = []
        for child in value:
            item = _tree.node(child)
            previous = _tree.node(merged[-1]) if merged else None
            if item["t"] == "Code" and previous is not None and previous["t"] == "Code":
                content = _tree.items(previous["c"])
                content[1] = _tree.text(content[1]) + _tree.text(_tree.items(item["c"])[1])
                continue
            merged.append(item)
        value[:] = merged


def _shows(value: JSONValue) -> bool:
    """Whether *value* shows text, an image, or a note's number, or holds a block of raw GFM,
    such as fenced code."""
    return _tree.shows_something(value) or any(
        found["t"] == "Note" or (found["t"] == "RawBlock" and _tree.items(found["c"])[0] == "gfm")
        for found in _tree.walk(value)
    )


def tidy_links(blocks: list[JSONValue]) -> None:
    """Keep as links the Word hyperlinks that Markdown can hold, with their targets encoded.

    Markdown cannot nest links, so a link inside another is its text, which the preparation
    reported; a note's reference in a link follows it; and a link that shows nothing is its
    content. A target outside the document is percent-encoded, so that every renderer reads it
    whole.
    """
    within = frozenset({"Note"})

    def unlink(element: Element) -> list[Element]:
        return _children(element, 1) if element["t"] == "Link" else [element]

    def inline(element: Element) -> list[Element]:
        if element["t"] != "Link":
            return [element]
        content = _tree.items(element["c"])
        notes: list[Element] = []

        def lift(found: Element) -> list[Element]:
            if found["t"] != "Note":
                return [found]
            notes.append(found)
            return []

        _tree.rewrite(_tree.items(content[1]), inline=unlink, skip=within)
        _tree.rewrite(_tree.items(content[1]), inline=lift, skip=within)
        if not _shows(content[1]):
            return [*_children(element, 1), *notes]
        target = _tree.items(content[2])
        address = _tree.text(target[0])
        if not address.startswith("#"):
            target[0] = _reference.encoded_uri(address)
        return [element, *notes]

    _tree.rewrite(blocks, inline=inline)


def drop_empty_paragraphs(blocks: list[JSONValue]) -> None:
    """Omit the paragraphs that show nothing, except in tables, where they are blank lines."""

    def block(element: Element) -> list[Element]:
        if element["t"] in {"Para", "Plain"} and not _shows(element):
            return []
        return [element]

    _tree.rewrite(blocks, block=block, skip=frozenset({"Table"}))


# Inlines that Markdown writes between delimiters that must open and close as such.
_DELIMITED = {"Strong": "strong", "Emph": "em", "Strikeout": "del"}
# A character that stands for how other inlines are written at their start and end.
_WRITTEN = {
    "Strong": ("*", "*"),
    "Emph": ("*", "*"),
    "Strikeout": ("~", "~"),
    "Underline": ("<", ">"),
    "Superscript": ("<", ">"),
    "Subscript": ("<", ">"),
    "Code": ("`", "`"),
    "Math": ("$", "$"),
    "Link": ("[", ")"),
    "Image": ("!", ")"),
    "Note": ("[", "]"),
}


def _written(inlines: list[JSONValue]) -> str:
    """The typed text of *inlines*, with the characters in _WRITTEN around what has them: two of
    each, so that a single tilde is always a typed one."""
    parts: list[str] = []
    stack = list(reversed(inlines))
    while stack:
        value = stack.pop()
        if isinstance(value, str):
            parts.append(value)
            continue
        element = _tree.node(value)
        name = _tree.text(element["t"])
        if name in {"Str", "RawInline"}:
            stack.append(element["c"] if name == "Str" else _tree.items(element["c"])[1])
        elif name in _tree.BREAKS:
            parts.append(" ")
        else:
            start, end = _WRITTEN.get(name, ("", ""))
            stack += [end * 2, *reversed(_tree.inline_children(element) or []), start * 2]
    return "".join(parts)


def _edge(inlines: list[JSONValue], *, start: bool) -> str | None:
    """The character that *inlines* are written to start, or end, with; None for none. For an
    address in plain text, it is a bracket of the autolink that rewrite_references makes of it."""
    for value in inlines if start else reversed(inlines):
        element = _tree.node(value)
        if element["t"] == "Str" and (
            pieces := _addresses.linked_addresses(_tree.text(element["c"]))
        ):
            value = pieces[0 if start else -1]
        if written := _written([value]):
            return written[0 if start else -1]
    return None


def _edge_past_tildes(inlines: list[JSONValue], *, start: bool) -> str | None:
    """_edge, past any tildes, which GitHub skips when it reads the delimiter beside them."""
    for value in inlines if start else reversed(inlines):
        element = _tree.node(value)
        if element["t"] == "Strikeout":
            edge = _edge_past_tildes(_tree.items(element["c"]), start=start)
        elif element["t"] == "Str":
            text = _tree.text(element["c"]).strip("~")
            edge = text[0 if start else -1] if text else None
        else:
            edge = _edge([value], start=start)
        if edge is not None:
            return edge
    return None


# A line that Markdown can read as a horizontal rule or as the underline of a heading.
_RULE_OR_UNDERLINE = re.compile(r"(?:([-*_])(?:[ \t]*\1){2,}|-+|=+)[ \t]*$")


def _outside_tables(blocks: list[JSONValue]) -> Iterator[Element]:
    """Every element of *blocks* outside tables, and in the notes that tables refer to."""
    for element in _tree.walk(blocks, skip=frozenset({"Table"})):
        yield element
        if element["t"] == "Table":
            for note in _tree.walk(element):
                if note["t"] == "Note":
                    yield from _outside_tables(_tree.items(note["c"]))


def escape_note_colons(blocks: list[JSONValue]) -> None:
    """Keep a line that starts with a note and a colon, at the start of a paragraph or after a
    line break, from becoming a note definition.

    Pandoc's GFM writer writes such a line as a definition, and so would the placeholders that
    stand for the notes until the Markdown is written.
    """
    for element in _outside_tables(blocks):
        if element["t"] not in {"Para", "Plain"}:
            continue
        inlines = _tree.items(element["c"])
        breaks = [
            index + 1 for index, value in enumerate(inlines) if _tree.tag(value) == "LineBreak"
        ]
        # From the last line, so that an escape leaves the earlier lines' positions as they are.
        for start in reversed([0, *breaks]):
            while start < len(inlines) and _tree.tag(inlines[start]) == "Space":
                start += 1
            if start + 1 >= len(inlines) or _tree.tag(inlines[start]) != "Note":
                continue
            following = _tree.node(inlines[start + 1])
            if following["t"] == "Str" and (text := _tree.text(following["c"])).startswith(":"):
                rest = [_tree.string(text[1:])] if text[1:] else []
                inlines[start + 1 : start + 2] = [_tree.raw_inline("gfm", r"\:"), *rest]


def escape_rules_and_underlines(blocks: list[JSONValue]) -> None:
    """Keep as text a paragraph's last line that Markdown would read as a horizontal rule, or,
    after a line break, as the underline of a heading.

    Pandoc's GFM writer writes dashes and equals signs as they are
    (https://github.com/jgm/pandoc/issues/11992), so "---" alone would be a horizontal rule,
    and after a Word line break it, or "===", would make the paragraph a heading. Tables
    write their own lines, but not those of the notes that they refer to.
    """
    for element in _outside_tables(blocks):
        if element["t"] not in {"Para", "Plain"}:
            continue
        inlines = _tree.items(element["c"])
        breaks = [index for index, value in enumerate(inlines) if _tree.tag(value) == "LineBreak"]
        start = breaks[-1] + 1 if breaks else 0
        while start < len(inlines) and _tree.tag(inlines[start]) == "Space":
            start += 1
        if start == len(inlines) or _tree.tag(inlines[start]) != "Str":
            continue
        line = _tree.stringify(inlines[start:])
        if not _RULE_OR_UNDERLINE.match(line) or (line.startswith("=") and not breaks):
            continue
        first = _tree.text(_tree.node(inlines[start])["c"])
        rest: list[JSONValue] = [_tree.string(first[1:])] if first[1:] else []
        inlines[start : start + 1] = [_tree.raw_inline("gfm", "\\" + first[0]), *rest]


# What Pandoc's GFM writer escapes after a line break, where it could start a list item.
_LIST_MARKER = re.compile(r"[-+]|\d{1,9}[.)]")


def keep_heading_note_breaks(blocks: list[JSONValue]) -> None:
    r"""Write each line break of a note that a heading refers to as GFM's backslash at the end
    of a line, and escape a list item's marker that starts the next line, as Pandoc does.

    Pandoc's GFM writer writes a heading on one line, with every line break in it as a space,
    even those of the notes that it refers to, which it defines apart
    (https://github.com/jgm/pandoc/issues/12158). Tables are left as they are: a line break
    written so would end a row.
    """
    notes = [
        note
        for heading in _tree.walk(blocks)
        if heading["t"] == "Header"
        for note in _tree.walk(heading)
        if note["t"] == "Note"
    ]
    for note in notes:
        for value in _tree.lists(note["c"], skip=frozenset({"Table"})):
            if _tree.kind(value) != "inline":
                continue
            result: list[JSONValue] = []
            after_break = False
            for child in value:
                if _tree.tag(child) == "LineBreak":
                    result.append(_tree.raw_inline("gfm", "\\\n"))
                    after_break = True
                    continue
                if after_break and _tree.tag(child) == "Str":
                    text = _tree.text(_tree.node(child)["c"])
                    if _LIST_MARKER.fullmatch(text):
                        child = _tree.raw_inline("gfm", text[:-1] + "\\" + text[-1])
                result.append(child)
                after_break = False
            value[:] = result


def plain_tildes(blocks: list[JSONValue]) -> int:
    """Leave the single tildes that GitHub shows as they are, as in ~5 ms, unescaped; return how
    many.

    Pandoc's GFM writer escapes every tilde. A single one needs it only where GitHub would strike
    through text between two of them, and in struck text: GitHub does not strike through
    ~~old ~5 ms~~.
    """
    escaped = {
        id(found)
        for element in _tree.walk(blocks)
        if element["t"] == "Strikeout"
        or _syntax.strikes_through(_written(_tree.block_inlines(element) or []))
        for found in _tree.walk(element, skip=frozenset({"Note"}))
        if found["t"] == "Str"
    }
    count = 0

    def inline(element: Element) -> list[Element]:
        nonlocal count
        if element["t"] != "Str" or id(element) in escaped:
            return [element]
        pieces = re.split(r"(?<!~)(~)(?!~)", _tree.text(element["c"]))
        count += len(pieces) // 2
        return [
            _tree.raw_inline("gfm", piece) if index % 2 else _tree.string(piece)
            for index, piece in enumerate(pieces)
            if piece
        ]

    _tree.rewrite(blocks, inline=inline)
    return count


def unnest_emphasis(blocks: list[JSONValue]) -> None:
    """Keep only the outermost of emphasis inside emphasis of the same kind, as bold in bold.

    It shows the same, and Markdown cannot write it: Pandoc writes italic in italic as plain
    text and strikethrough in strikethrough as a run of tildes, which reads as text.
    """
    unwrap: set[int] = set()
    stack: list[tuple[list[JSONValue], frozenset[str]]] = [
        (inlines, frozenset())
        for element in _tree.walk(blocks)
        if (inlines := _tree.block_inlines(element)) is not None
    ]
    while stack:
        inlines, kinds = stack.pop()
        for value in inlines:
            element = _tree.node(value)
            name = _tree.text(element["t"])
            if name in _DELIMITED and name in kinds:
                unwrap.add(id(element))
            children = _tree.inline_children(element)
            if children is not None:
                stack.append((children, kinds | ({name} & _DELIMITED.keys())))

    def inline(element: Element) -> list[Element]:
        if id(element) not in unwrap:
            return [element]
        return [_tree.node(child) for child in _tree.items(element["c"])]

    if unwrap:
        _tree.rewrite(blocks, inline=inline)


def _write_as_html(blocks: list[JSONValue], convert: set[int]) -> None:
    """Write the emphasis elements in *convert*, by identity, as HTML tags around their content."""

    def inline(element: Element) -> list[Element]:
        if id(element) not in convert:
            return [element]
        tag = _DELIMITED[_tree.text(element["t"])]
        return [
            _tree.raw_inline("html", f"<{tag}>"),
            *(_tree.node(child) for child in _tree.items(element["c"])),
            _tree.raw_inline("html", f"</{tag}>"),
        ]

    if convert:
        _tree.rewrite(blocks, inline=inline, skip=frozenset({"Table"}))


def html_emphasis(blocks: list[JSONValue]) -> None:
    """Write as HTML, <strong>, <em> or <del>, the emphasis whose delimiters would not read as
    such, as in "**Note:**next"; Pandoc writes them regardless
    (https://github.com/jgm/pandoc/issues/11985).

    syntax.emphasis_delimits checks the characters around them by GitHub's rules and newer
    CommonMark's, which must both hold, and must past tildes too, which GitHub skips there, as in
    "**Note:**~5"; verify_emphasis checks delimiters that meet. Tables write their own.
    """
    convert: set[int] = set()
    # Each list of inlines, the characters around it, and the delimiters open around it.
    stack: list[tuple[list[JSONValue], str | None, str | None, frozenset[str]]] = [
        (inlines, None, None, frozenset())
        for element in _tree.walk(blocks, skip=frozenset({"Table"}))
        if (inlines := _tree.block_inlines(element)) is not None
    ]
    while stack:
        inlines, before, after, open_delimiters = stack.pop()
        for index, value in enumerate(inlines):
            element = _tree.node(value)
            name = _tree.text(element["t"])
            if name in _DELIMITED:
                content = _tree.items(element["c"])
                first, last = _edge(content, start=True), _edge(content, start=False)
                previous = _edge(inlines[:index], start=False)
                following = _edge(inlines[index + 1 :], start=True)
                left = before if previous is None else previous
                right = after if following is None else following
                delimiter = _WRITTEN[name][0]
                # Delimiters beside the same delimiter join it in one run. Tildes are stricter
                # than asterisks: a run of them is not split again, and at a line's start opens
                # a code fence; renderers match strikethrough within strikethrough differently.
                tilde = delimiter == "~"
                beside = {previous, following} | ({left, right} if tilde else set())
                nested = delimiter in open_delimiters
                if (
                    first is not None
                    and last is not None
                    and (
                        delimiter in beside
                        or (tilde and nested)
                        or not _syntax.emphasis_delimits(left, first, last, right)
                        or not _syntax.emphasis_delimits(
                            _edge_past_tildes(inlines[:index], start=False) or before,
                            _edge_past_tildes(content, start=True) or delimiter,
                            _edge_past_tildes(content, start=False) or delimiter,
                            _edge_past_tildes(inlines[index + 1 :], start=True) or after,
                        )
                    )
                ):
                    convert.add(id(element))
                    stack.append((content, ">", "<", open_delimiters))
                else:
                    stack.append((content, delimiter, delimiter, open_delimiters | {delimiter}))
            elif name in {"Link", "Image"}:
                # Markdown reads the emphasis in link text on its own.
                stack.append((_tree.items(_tree.items(element["c"])[1]), "[", "]", frozenset()))
            elif (children := _tree.inline_children(element)) is not None:
                stack.append((children, "<", ">", open_delimiters))

    _write_as_html(blocks, convert)


def _emphasis(value: JSONValue) -> tuple[Counter[tuple[str, str]], str]:
    """The emphasis in *value*, as kinds and texts, and its text; notes are left out."""
    found = Counter(
        (_tree.text(element["t"]), _tree.stringify(element))
        for element in _tree.walk(value, skip=frozenset({"Note"}))
        if element["t"] in _DELIMITED
    )
    return found, _tree.stringify(value)


def verify_emphasis(blocks: list[JSONValue], pandoc: str, api: JSONValue) -> None:
    """Write as HTML the emphasis of each paragraph that Pandoc does not read back as written.

    Delimiters that meet, as in ***x*** or **a*b***, form one run, which Markdown matches by
    rules beyond the characters around it; Pandoc reads it as GitHub does. Tables write their
    own.
    """
    lists = [
        inlines
        for element in _tree.walk(blocks, skip=frozenset({"Table"}))
        if (inlines := _tree.block_inlines(element)) is not None
        and any(found["t"] in _DELIMITED for found in _tree.walk(inlines))
    ]
    if not lists:
        return
    marker = "DOCXTOMDEMPHASIS" + uuid.uuid4().hex.upper()
    batch: list[JSONValue] = []
    for inlines in lists:
        batch += [_tree.element("Para", [_tree.string(marker)]), _tree.element("Para", inlines)]
    try:
        # Writing escapes link destinations in place; the paragraphs must stay as they are.
        written = _tree.write(
            json.loads(json.dumps(_tree.document(batch, api))), pandoc, "gfm", "Checking emphasis"
        )
    except RecursionError:
        return
    read = decode_document(
        _reference.run_command(
            [pandoc, f"--from={_reference.DOCX_READER}", "--to=json"],
            "Checking emphasis",
            input_text=written,
        ),
        pandoc=pandoc,
    )
    groups: list[list[JSONValue]] = []
    for block in _tree.items(read["blocks"]):
        if _tree.block_inlines(_tree.node(block)) == [_tree.string(marker)]:
            groups.append([])
        elif groups:
            groups[-1].append(block)
    if len(groups) != len(lists):
        return
    convert = {
        id(element)
        for inlines, group in zip(lists, groups, strict=True)
        if _emphasis(inlines) != _emphasis(group)
        for element in _tree.walk(inlines, skip=frozenset({"Note"}))
        if element["t"] in _DELIMITED
    }
    _write_as_html(blocks, convert)


def fence_code_blocks(blocks: list[JSONValue], report: TransformReport) -> None:
    """Write each code block outside tables as a fenced text block, with tabs as four spaces
    and Word's typographic quotes, dashes and ellipses undone; a table writes its own."""

    def block(element: Element) -> list[Element]:
        if element["t"] != "CodeBlock":
            return [element]
        code = _tree.text(_tree.items(element["c"])[1]).replace("\t", "    ")
        code, straightened = _ooxml.straighten_code(code)
        report.applied("code", "curly quote(s) and dash(es) straightened", straightened)
        report.applied("code", "code block(s)")
        return [_tree.raw_block("gfm", _reference.code_fence(code, "text"))]

    _tree.rewrite(blocks, block=block, skip=frozenset({"Table"}))


@dataclass
class ImageCounts:
    occurrences: int = 0
    unresolved_alt_text: int = 0


def publish_images(
    blocks: list[JSONValue],
    prepared: PreparedDocument,
    stager: _media.ImageStager,
    paths: ConversionPaths,
    report: TransformReport,
) -> ImageCounts:
    """Publish each picture once, under its Word name, and show it by its published path,
    with its alt text and without Word's display size. Leave out one that is not published."""
    counts = ImageCounts()
    unpublished: set[int] = set()
    for element in _tree.walk(blocks):
        if element["t"] != "Image":
            continue
        content = _tree.items(element["c"])
        source = Path(_tree.text(_tree.items(content[2])[0]))
        try:
            data = source.read_bytes()
        except OSError as error:
            raise ConversionError(
                f"Cannot read the image that Pandoc extracted: {error}"
            ) from error
        image = prepared.images.get(source.name)
        if image is None:
            published = stager.publish_data("", data, report, source.suffix)
        else:
            published = stager.publish(
                "part:" + image.part, data, _media.media_name(image.part), report
            )
        if published is None:
            unpublished.add(id(element))
            continue
        if image is None:
            alt_text: str | None = _tree.stringify(content[1]).strip()
        else:
            alt_text = image.alt_text
            if image.from_caption:
                report.applied("images", _CAPTIONED)
            if alt_text is None:
                counts.unresolved_alt_text += 1
                report.warn(
                    f"Unresolved alt text: {image.part} at source paragraph "
                    f"{image.paragraph_index + 1}; leaving alt text empty",
                    kind="image without alt text; alt text left empty",
                )
        report.applied("images")
        counts.occurrences += 1
        alt: list[JSONValue] = [_tree.string(alt_text)] if alt_text else []
        target: list[JSONValue] = [_media.image_url(published, paths), ""]
        content[0], content[1], content[2] = _tree.attributes(), alt, target
    if unpublished:
        _tree.rewrite(blocks, inline=lambda inline: [] if id(inline) in unpublished else [inline])
    return counts


def _start(block: JSONValue) -> int:
    start = _tree.items(_tree.items(_tree.node(block)["c"])[0])[0]
    return start if isinstance(start, int) else 1


def _entries(block: Element) -> list[JSONValue]:
    """The items of a list, each a list of blocks."""
    content = _tree.items(block["c"])
    return _tree.items(content[1]) if block["t"] == "OrderedList" else content


def _open_items(block: Element) -> list[tuple[Element, list[JSONValue]]]:
    """The items that later items can nest in, after *block*, as Pandoc nests them: the last
    item of *block* if it is a list, then the last item of that item's last block if that is
    a list, and so on; each with the list that holds it."""
    found: list[tuple[Element, list[JSONValue]]] = []
    while block["t"] in _LISTS and (entries := _entries(block)):
        content = _tree.items(entries[-1])
        found.append((block, content))
        if not content:
            break
        block = _tree.node(content[-1])
    return found


_LIST_STEP = re.compile(r"R[0-9]+|B(?:[0-9]+|X)|E(?:[SN][0-9]+|T)*")


def _list_step(block: JSONValue, marker: str) -> str | None:
    """The step that *block* gives, if it is a paragraph of the preparation's list *marker*."""
    if not marker or not isinstance(block, dict) or block.get("t") != "Para":
        return None
    content = block.get("c")
    if not isinstance(content, list) or len(content) != 1 or not isinstance(content[0], dict):
        return None
    value = content[0].get("c") if content[0].get("t") == "Str" else None
    return value[len(marker) :] if isinstance(value, str) and value.startswith(marker) else None


def place_list_content(blocks: list[JSONValue], marker: str, report: TransformReport) -> None:
    """Move each table and paragraph that the preparation marked into the list item that Word
    shows it in, and go on with the list after it, as Pandoc does with an unbroken list.

    The steps of the paragraphs of *marker*, which go, are those of
    prepare.lists.mark_list_content. A list that Pandoc did not make as the preparation expected
    stays as Pandoc made it, as does every list after it, and the report says so.
    """
    kept: list[JSONValue] = []
    steps: list[tuple[int, str]] = []
    for block in blocks:
        step = _list_step(block, marker)
        if step is None:
            kept.append(block)
        elif _LIST_STEP.fullmatch(step):
            steps.append((len(kept), step))
    blocks[:] = kept
    if not steps:
        return
    # Rewrite a copy, so that a failure leaves Pandoc's lists whole.
    work: list[JSONValue] = json.loads(json.dumps(kept))
    result: list[JSONValue] = work[: steps[0][0]]
    path: list[tuple[Element, list[JSONValue]]] = []
    joined = True
    placed = 0

    def fail() -> None:
        nonlocal joined
        if joined:
            report.skipped("lists", NOT_JOINED, section="markdown")
        joined = False

    for number, (start, step) in enumerate(steps):
        end = steps[number + 1][0] if number + 1 < len(steps) else len(work)
        segment = [_tree.node(block) for block in work[start:end]]
        if step[0] == "R":
            path = _open_items(_tree.node(result[-1])) if result else []
            if len(path) != int(step[1:]):
                fail()
        elif step[0] == "B":
            if joined and step != "BX" and int(step[1:]) < len(path):
                index = int(step[1:])
                path[index][1].extend(segment)
                del path[index + 1 :]
                placed += any(_shows(block) for block in segment)
                continue
            if step != "BX":
                fail()
            path = []
        else:
            for kind in re.findall(r"[SN][0-9]+|T", step[1:]):
                if not joined or not segment or segment[0]["t"] not in _LISTS:
                    fail()
                    break
                block = segment.pop(0)
                index = int(kind[1:] or 0)
                if kind == "T":
                    result.append(block)
                    path = _open_items(block)
                elif index >= len(path) or (kind[0] == "S" and path[index][0]["t"] != block["t"]):
                    fail()
                    result.append(block)
                elif kind[0] == "S":
                    holder = path[index][0]
                    _entries(holder).extend(_entries(block))
                    path = path[:index] + _open_items(holder)
                else:
                    path[index][1].append(block)
                    path = path[: index + 1] + _open_items(block)
        result.extend(segment)
    report.applied("lists", _IN_LIST_ITEMS, placed)
    blocks[:] = result


def _tight(entries: list[JSONValue]) -> bool:
    """Whether a list of *entries* says the same written tight: each item one paragraph, or
    none, and perhaps lists, but none numbered from other than 1 right after the paragraph,
    which Markdown would read as more of the paragraph."""
    for entry in entries:
        content = _tree.items(entry)
        if not content:
            continue
        if _tree.tag(content[0]) not in {"Para", "Plain"}:
            return False
        if any(_tree.tag(block) not in _LISTS for block in content[1:]):
            return False
        if len(content) > 1 and _tree.tag(content[1]) == "OrderedList" and _start(content[1]) != 1:
            return False
    return True


def tidy_lists(blocks: list[JSONValue], report: TransformReport) -> None:
    """Omit the list items that show nothing, and write a list tight when it can be.

    Bullets go wherever they are; numbered items go only at the start or end of their list,
    with the start number raised, so the other items keep Word's numbers. Word list items are
    paragraphs, which Markdown writes loose, with a blank line between items; a list of
    one-paragraph items is written tight. Tables write their own lists.
    """

    def block(element: Element) -> list[Element]:
        if element["t"] not in _LISTS:
            return [element]
        ordered = element["t"] == "OrderedList"
        content = _tree.items(element["c"])
        entries = _tree.items(content[1] if ordered else element["c"])
        shown = [_tree.shows_something(entry) for entry in entries]
        if ordered:
            leading = next((index for index, value in enumerate(shown) if value), len(entries))
            trailing = next(
                (index for index, value in enumerate(reversed(shown)) if value), len(entries)
            )
            kept = entries[leading : len(entries) - trailing] if leading < len(entries) else []
            if leading and kept:
                attributes = _tree.items(content[0])
                attributes[0] = _start(element) + leading
        else:
            kept = [entry for entry, value in zip(entries, shown, strict=True) if value]
        report.applied("lists", EMPTY_ITEMS, len(entries) - len(kept))
        if not kept:
            return []
        tight = _tight(kept)
        for entry in kept:
            for position, child in enumerate(_tree.items(entry)):
                item = _tree.node(child)
                if position == 0 and item["t"] in {"Para", "Plain"}:
                    item["t"] = "Plain" if tight else "Para"
                elif item["t"] == "Plain":
                    item["t"] = "Para"
        entries[:] = kept
        report.applied("lists")
        return [element]

    _tree.rewrite(blocks, block=block, skip=frozenset({"Table"}))


# What the old KaTeX of Azure DevOps Wiki does not know of what Pandoc can write for Word's
# equations: these commands, and every character outside ASCII.
_NOT_ON_AZURE_DEVOPS = re.compile(
    r"\\(?:(?:over|under)(?:set|brace|bracket|paren|group|(?:left|right|leftright)arrow)|stackrel|substack"
    r"|wide(?:hat|tilde|check)|mathring|d?dddot|x(?:left|right)arrow|boxed|[bx]?cancel|not|tag|[bp]?mod"
    r"|text(?:rm|it|bf|tt|sf|normal)|boldsymbol|mathbfit|operatorname|math(?:op|bin|rel|ord|open|close|inner)|middle"
    r"|[hv]phantom|[hm]space|pounds|slash|iiiint|Alpha)(?![A-Za-z])"
    r"|[^\x00-\x7f]"
)


def report_azure_devops_equations(blocks: list[JSONValue], report: TransformReport) -> None:
    """Report each equation of *blocks* that Azure DevOps Wiki shows as its TeX."""
    for element in _tree.walk(blocks):
        if element["t"] != "Math":
            continue
        tex = " ".join(_tree.text(_tree.items(element["c"])[1]).split())
        if unknown := dict.fromkeys(_NOT_ON_AZURE_DEVOPS.findall(tex)):
            report.warn(
                f"Equation {tex!r} shows as its source on Azure DevOps Wiki, which cannot draw "
                + ", ".join(unknown),
                kind="equation that Azure DevOps Wiki cannot draw",
                section="markdown",
            )


@dataclass
class Notes:
    """Word's footnotes and endnotes, by number, each referred to by a placeholder until the
    Markdown is written."""

    token: str = field(default_factory=lambda: "DOCXTOMDNOTE" + uuid.uuid4().hex.upper())
    contents: list[list[JSONValue]] = field(default_factory=list[list[JSONValue]])
    # The notes whose text follows the table that refers to them, which are not defined.
    placed: set[int] = field(default_factory=set[int])

    @property
    def pattern(self) -> re.Pattern[str]:
        """The placeholders, with each one's note number as the group."""
        return re.compile(re.escape(self.token) + r"N(\d+)X")

    def placeholder(self, number: int) -> str:
        return f"{self.token}N{number}X"

    def references(self, markdown: str) -> str:
        """*markdown* with each placeholder as its footnote reference."""
        return self.pattern.sub(r"[^\1]", markdown)


def extract_notes(blocks: list[JSONValue], report: TransformReport) -> Notes:
    """Number the notes in document order and replace each with its placeholder; a note that
    shows nothing, which Markdown cannot define, is omitted with a warning."""
    notes = Notes()
    numbers: dict[int, int | None] = {}
    empty = 0
    for block in blocks:
        for element in _tree.walk(block):
            if element["t"] != "Note":
                continue
            if not _shows(element["c"]):
                numbers[id(element)] = None
                empty += 1
                continue
            notes.contents.append(_tree.items(element["c"]))
            numbers[id(element)] = len(notes.contents)
    if numbers:

        def inline(element: Element) -> list[Element]:
            if element["t"] != "Note":
                return [element]
            number = numbers[id(element)]
            return [] if number is None else [_tree.string(notes.placeholder(number))]

        _tree.rewrite(blocks, inline=inline)
    if empty:
        report.warn(
            f"{empty} Word footnote(s) or endnote(s) without text omitted",
            kind="Word footnotes or endnotes without text omitted",
        )
    return notes


def notes_after_tables(
    blocks: list[JSONValue],
    notes: Notes,
    tables: list[tuple[Element, tuple[tuple[int, str], ...]]],
) -> None:
    """Write the text of each note that a table refers to by a letter right after the table,
    starting with that letter."""
    following = {id(table): labels for table, labels in tables}

    def block(element: Element) -> list[Element]:
        result = [element]
        for number, label in following.get(id(element), ()):
            content = [_tree.node(child) for child in notes.contents[number - 1]]
            first: list[JSONValue] = [_tree.raw_inline("html", f"<sup>{label}</sup>")]
            if content and content[0]["t"] in {"Para", "Plain"}:
                first += [_tree.element("Space"), *_tree.items(content.pop(0)["c"])]
            result += [_tree.element("Para", first), *content]
            notes.placed.add(number)
        return result

    if following:
        _tree.rewrite(blocks, block=block)


def define_notes(
    blocks: list[JSONValue], notes: Notes, pandoc: str, api: JSONValue, math: MathSyntax
) -> None:
    """Define the notes in GFM, in order, at the end of the document, but those placed after
    a table."""
    numbers = [n for n in range(1, len(notes.contents) + 1) if n not in notes.placed]
    if not numbers:
        return
    batch: list[JSONValue] = []
    markers = {number: f"{notes.token}D{number}X" for number in numbers}
    for number, marker in markers.items():
        batch.append(_tree.element("Para", [_tree.string(marker)]))
        batch.extend(notes.contents[number - 1])
    written = _tree.write(
        _tree.document(batch, api), pandoc, _tree.gfm_writer(math), "Writing Word's notes"
    )
    bodies: dict[str, list[str]] = {}
    current: list[str] | None = None
    for line in written.split("\n"):
        if line.strip() in markers.values():
            current = bodies.setdefault(line.strip(), [])
        elif current is not None:
            current.append(line)
    definitions: list[str] = []
    for number, marker in markers.items():
        lines = "\n".join(bodies.get(marker, [])).strip("\n").split("\n")
        first = f"[^{number}]: {lines[0]}".rstrip()
        rest = "".join("\n" + (f"    {line}" if line.strip() else "") for line in lines[1:])
        definitions.append(first + rest)
    blocks.append(_tree.raw_block("gfm", "\n\n".join(definitions)))
