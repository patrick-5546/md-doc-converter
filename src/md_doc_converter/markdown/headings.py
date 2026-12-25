"""Headings in Pandoc's document tree, and the identifiers that GitHub gives them.

`collect_headings` lists a document's headings. A folder render prepares each page on its own;
`header_blocks` finds each page's Header blocks, and `combined_identifiers` gives them the
identifiers that they have in one document of all the pages.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass

from md_doc_converter import pandoc as _pandoc
from md_doc_converter.pandoc import JSONValue
from md_doc_converter.resources import asset_path


@dataclass(frozen=True)
class Heading:
    level: int
    identifier: str
    text: str


class HeadingError(RuntimeError):
    pass


@dataclass(frozen=True)
class HeaderBlock:
    """A Header block of Pandoc JSON."""

    node: dict[str, JSONValue]

    @property
    def identifier(self) -> str:
        return _parse_header(self.node).identifier

    def set_identifier(self, identifier: str) -> None:
        content = self.node.get("c")
        if not isinstance(content, list) or len(content) != 3:
            raise HeadingError("pandoc JSON contained a malformed Header block")
        attributes = content[1]
        if not isinstance(attributes, list) or not attributes:
            raise HeadingError("pandoc JSON Header attribute did not include an identifier")
        attributes[0] = identifier


def header_blocks(blocks: Sequence[JSONValue]) -> list[HeaderBlock]:
    """Each Header block in *blocks*, in document order."""
    found: list[HeaderBlock] = []

    def visit(value: JSONValue) -> None:
        if isinstance(value, list):
            for item in value:
                visit(item)
        elif isinstance(value, dict):
            if value.get("t") == "Header":
                found.append(HeaderBlock(value))
            else:
                visit(value.get("c"))

    visit(list(blocks))
    return found


def combined_identifiers(
    pages: Sequence[Sequence[HeaderBlock]],
    *,
    reader: str,
    api: JSONValue,
    pandoc: str = "pandoc",
) -> list[str]:
    """The identifiers that GitHub would give the Header blocks of *pages*, each page's in
    document order, in one document of all the pages.

    Each is the one that Pandoc's *reader* gives the heading alone, numbered if an earlier
    heading has it. One Pandoc run reads the headings (assets/heading-ids.lua). *api* is the
    pages' pandoc-api-version.
    """
    headers = [header.node for page in pages for header in page]
    if not headers:
        return []
    document: dict[str, JSONValue] = {
        "pandoc-api-version": api,
        "meta": {"md-doc-converter-reader": {"t": "MetaString", "c": reader}},
        "blocks": [*headers],
    }
    try:
        payload = _pandoc.run(
            json.dumps(document),
            "--from=json",
            "--to=json",
            "--lua-filter",
            str(asset_path("heading-ids.lua")),
            pandoc=pandoc,
            description="identifying headings",
        )
        blocks = _pandoc.decode_document(payload, pandoc=pandoc)["blocks"]
    except _pandoc.PandocError as error:
        raise HeadingError(str(error)) from error
    if not isinstance(blocks, list) or len(blocks) != len(headers):
        raise HeadingError(f"Pandoc read {len(headers)} headings as something else")
    # How many times each identifier has been repeated.
    repeated: dict[str, int] = {}
    for block in blocks:
        if _tag(block) != "Header":
            raise HeadingError(f"Pandoc read a heading as {_tag(block)}")
        alone = identifier = _parse_header(block).identifier
        while identifier in repeated:
            repeated[alone] += 1
            identifier = f"{alone}-{repeated[alone]}"
        repeated[identifier] = 0
    return list(repeated)


def tell_identifiers_apart(
    blocks: Sequence[JSONValue], *, reader: str, api: JSONValue, pandoc: str = "pandoc"
) -> None:
    """Give the Header blocks in *blocks*, a page's that Pandoc's *reader* read, the identifiers
    that GitHub gives them, if Pandoc gave two of them one, as in A, A and A-1."""
    headers = header_blocks(blocks)
    if len({header.identifier for header in headers}) == len(headers):
        return
    identifiers = combined_identifiers([headers], reader=reader, api=api, pandoc=pandoc)
    for header, identifier in zip(headers, identifiers, strict=True):
        header.set_identifier(identifier)


def collect_headings(blocks: Sequence[JSONValue]) -> list[Heading]:
    """Collect heading identities from already-parsed Pandoc blocks."""
    return [_parse_header(header.node) for header in header_blocks(blocks)]


def _parse_header(block: object) -> Heading:
    content = _content(block)
    if not isinstance(content, list) or len(content) != 3:
        raise HeadingError("pandoc JSON contained a malformed Header block")

    level, attr, inlines = content
    if not isinstance(level, int):
        raise HeadingError("pandoc JSON Header level was not an integer")
    if not isinstance(attr, list) or not attr or not isinstance(attr[0], str):
        raise HeadingError("pandoc JSON Header attribute did not include an identifier")

    return Heading(level=level, identifier=attr[0], text=_inline_text(inlines))


def _tag(node: object) -> str | None:
    if not isinstance(node, dict):
        return None
    tag = node.get("t")
    return tag if isinstance(tag, str) else None


def _content(node: object) -> object | None:
    if not isinstance(node, dict):
        return None
    return node.get("c")


def _inline_text(value: object) -> str:
    if isinstance(value, list):
        return "".join(_inline_text(item) for item in value)
    if not isinstance(value, dict):
        return ""

    tag = _tag(value)
    content = _content(value)
    if tag == "Str" and isinstance(content, str):
        return content
    if tag in {"Space", "SoftBreak", "LineBreak"}:
        return " "
    if tag in {"Code", "Math"} and isinstance(content, list) and len(content) >= 2:
        text = content[1]
        return text if isinstance(text, str) else ""
    if tag in {"Emph", "Strong", "Strikeout"}:
        return _inline_text(content)
    # Pandoc reads an emoji code, such as :smile:, as a Span.
    if tag in {"Link", "Image", "Span"} and isinstance(content, list) and len(content) >= 2:
        return _inline_text(content[1])
    return ""
