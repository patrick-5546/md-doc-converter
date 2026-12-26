"""Checks of the SVGs that Word documents hold, before one is published."""

from __future__ import annotations

import re
import urllib.parse
from pathlib import Path
from typing import override
from xml.etree import ElementTree as ET
from xml.parsers import expat

from md_doc_converter.converters.docx.models import (
    ConversionError,
)

XHTML = "{http://www.w3.org/1999/xhtml}"


class UnsafeSvgError(ConversionError):
    """An SVG that could run a script where it is opened as a page: one that holds one, or
    one that cannot be read to tell."""


def validate_svg(path: Path) -> ET.Element:
    """Check the SVG at *path*, and return its root."""
    return _checked_svg(path.read_bytes(), path)


def validate_svg_bytes(data: bytes, label: str) -> None:
    _checked_svg(data, label)


class _SvgTree(ET.TreeBuilder):
    """Builds an SVG's tree, and keeps the targets of its processing instructions, which the
    tree leaves out, and whether it has a DTD."""

    def __init__(self) -> None:
        super().__init__()
        self.instructions: list[str] = []
        self.dtd = False

    @override
    def pi(self, target: str, text: str | None = None) -> ET.Element:
        self.instructions.append(target)
        return super().pi(target, text)

    def doctype(self, name: str, pubid: str | None, system: str | None) -> None:
        self.dtd = True


_ENTITY_REFERENCE = re.compile(r"&([^#;&\s][^;&\s]*);")
_PARAMETER_REFERENCE = re.compile(r"%[^%;\s]+;")


def _skips_entities(data: bytes) -> bool:
    """Whether the parser skips an entity that the SVG *data*, which has a DTD, refers to.

    The parser reads no external DTD, nor the declarations after a reference to a parameter
    entity. It leaves an entity that it does not know out of an attribute's value, without a
    word. Chrome reads those declarations. It also knows XHTML's entities, such as &colon;,
    where the SVG names XHTML's DTD. It can then read a script that the check misses.
    """
    declared = {"amp", "apos", "gt", "lt", "quot"}
    declarations: list[str] = []
    markup: list[str] = []
    parser = expat.ParserCreate()

    def ignore(*_: str) -> None:
        pass

    def entity(name: str, parameter: bool, value: str | None, *_: object) -> None:
        if not parameter:
            declared.add(name)
            markup.append(value or "")

    def end() -> None:
        parser.DefaultHandler = markup.append

    # The DTD's declarations as written, then the tags and the entities' values, without the
    # text, comments and instructions, which hold no references.
    parser.DefaultHandler = declarations.append
    parser.CharacterDataHandler = parser.CommentHandler = parser.ProcessingInstructionHandler = (
        ignore
    )
    parser.EntityDeclHandler = entity
    parser.EndDoctypeDeclHandler = end
    try:
        parser.Parse(data, True)
    except expat.ExpatError:
        return True
    return bool(_PARAMETER_REFERENCE.search("".join(declarations))) or any(
        name not in declared
        for name in _ENTITY_REFERENCE.findall("".join([*declarations, *markup]))
    )


def parsed_svg(data: bytes, path: Path | str) -> ET.Element:
    """The root of the SVG *data*, which is unsafe if a browser may read more in it than the
    parser does."""
    tree = _SvgTree()
    parser = ET.XMLParser(target=tree)
    try:
        parser.feed(data)
        root = parser.close()
    except (ET.ParseError, LookupError, ValueError) as error:
        # A browser runs a script that comes before an SVG's first error. It also reads
        # encodings that ElementTree cannot, such as Shift_JIS.
        raise UnsafeSvgError(f"Invalid SVG {path}: {error}") from error
    # A browser applies a stylesheet instruction. An XSLT stylesheet can write a script.
    if "xml-stylesheet" in tree.instructions or (tree.dtd and _skips_entities(data)):
        raise UnsafeSvgError(f"SVG contains script: {path}")
    return root


def _checked_svg(data: bytes, path: Path | str) -> ET.Element:
    root = parsed_svg(data, path)
    # Script first, since an SVG that fails only the other checks is still published.
    if holds_script(root):
        raise UnsafeSvgError(f"SVG contains script: {path}")
    _validate_svg_root(root, path)
    return root


# A URL that runs script, or opens an HTML page, anywhere in an attribute's value, such as in
# an animation's list of values for a link.
_SCRIPT_URL = re.compile(
    r"(?:java|vb)script:|data:\s*(?:text/html|application/xhtml\+xml)", re.IGNORECASE
)


def holds_script(root: ET.Element) -> bool:
    """Whether the SVG *root* could run a script where it is opened as a page."""
    for node in root.iter():
        name = node.tag.rsplit("}", 1)[-1] if isinstance(node.tag, str) else ""
        handlers = [
            key for key in node.attrib if key.rsplit("}", 1)[-1].casefold().startswith("on")
        ]
        # A script would run where the SVG is opened as a page rather than shown as an image.
        # A browser reads a URL without its tabs and line breaks. It shows HTML only in a
        # foreignObject, but loads an HTML frame anywhere.
        if (
            name in {"script", "foreignObject"}
            or node.tag.startswith(XHTML)
            or handlers
            or any(
                ":" in value and _SCRIPT_URL.search(re.sub(r"[\t\n\r]", "", value))
                for value in node.attrib.values()
            )
        ):
            return True
    return False


def _validate_svg_root(root: ET.Element, path: Path | str) -> None:
    if root.tag.rsplit("}", 1)[-1] != "svg":
        raise ConversionError(f"SVG has no <svg> root: {path}")
    ids = [node.get("id", "") for node in root.iter() if node.get("id")]
    if len(ids) != len(set(ids)):
        raise ConversionError(f"Duplicate SVG fragment identities in {path}")
    targets: list[str] = []
    css_attributes = {
        "style",
        "clip-path",
        "fill",
        "stroke",
        "filter",
        "mask",
        "cursor",
        "marker",
        "marker-start",
        "marker-mid",
        "marker-end",
    }
    for node in root.iter():
        for attribute, value in node.attrib.items():
            name = attribute.rsplit("}", 1)[-1]
            if name == "href":
                targets.append(value)
            if name in css_attributes:
                targets.extend(
                    quoted or unquoted.strip()
                    for quoted, unquoted in re.findall(
                        r"""url\(\s*(?:["']([^"']*)["']|([^)]*))\s*\)""", value
                    )
                )
        if node.tag.rsplit("}", 1)[-1] == "style":
            targets.extend(
                quoted or unquoted.strip()
                for quoted, unquoted in re.findall(
                    r"""url\(\s*(?:["']([^"']*)["']|([^)]*))\s*\)""", node.text or ""
                )
            )
    for value in targets:
        if value.startswith("#") and urllib.parse.unquote(value[1:]) in ids:
            continue
        if value.startswith("data:") and not value.endswith("..."):
            continue
        raise ConversionError(f"Unresolved SVG resource in {path}: {value!r}")
