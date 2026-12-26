"""Markdown parsed as GitHub reads it, whose links, HTML and heading IDs rendering edits."""

from __future__ import annotations

import html
import re
from collections.abc import Callable
from functools import partial
from html.parser import HTMLParser
from typing import override
from urllib.parse import urlsplit

from md_doc_converter import pandoc as _pandoc
from md_doc_converter.markdown.addresses import link_addresses
from md_doc_converter.markdown.headings import (
    Heading,
    collect_headings,
    tell_identifiers_apart,
)
from md_doc_converter.markdown.syntax import EMPTY_COMMENT
from md_doc_converter.pandoc import JSONValue

# GitHub Flavored Markdown, without the metadata that Pandoc reads in a page that opens with ---, or
# its links of bare web addresses, which take in a tag such as <br> after an address and a period;
# link_addresses makes them.
READER = "gfm-autolink_bare_uris-yaml_metadata_block"
TargetTransform = Callable[[str, bool], str]


class MarkdownError(RuntimeError):
    pass


def _transformed(target: str, image: bool, transform: TargetTransform) -> str:
    """What *transform* makes of *target*, but *target* itself if it is not a valid URL, such as
    https://[x, which no transform could split."""
    try:
        urlsplit(target)
    except ValueError:
        return target
    return transform(target, image)


class _HTMLTargets(HTMLParser):
    """Edit only URL attribute values, retaining structural HTML verbatim.

    A srcset, which gives an image other files for some screens or for dark mode, goes, so that
    the image shows its src, the one file that is embedded.
    """

    def __init__(self, text: str, transform: TargetTransform) -> None:
        super().__init__(convert_charrefs=False)
        self.text = text
        self.transform = transform
        self.edits: list[tuple[int, int, str]] = []
        self.literal_tags: list[str] = []
        # HTMLParser counts only these line endings.
        self.line_offsets = [0, *(ending.end() for ending in re.finditer(r"\n", text))]

    @override
    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in {"pre", "code", "script", "style", "textarea", "xmp"}:
            self.literal_tags.append(tag)
        if self.literal_tags or tag not in {"a", "img", "source"}:
            return
        raw = self.get_starttag_text()
        if raw is None:
            return
        line, column = self.getpos()
        start = self.line_offsets[line - 1] + column
        attribute = "src" if tag == "img" else "href"
        for match in re.finditer(r"""([^\s=<>/]+)\s*=\s*("[^"]*"|'[^']*'|[^\s>]+)""", raw):
            name = match.group(1).lower()
            if name == "srcset" and tag != "a":
                self.edits.append((start + match.start(), start + match.end(), ""))
            if name != attribute or tag == "source":
                continue
            value = match.group(2)
            target = html.unescape(value[1:-1] if value.startswith(("'", '"')) else value)
            replacement = self.transform(target, tag == "img")
            if tag == "a" and not replacement:
                self.edits.append((start + match.start(), start + match.end(), ""))
            elif replacement != target:
                self.edits.append(
                    (
                        start + match.start(2),
                        start + match.end(2),
                        f'"{html.escape(replacement, quote=True)}"',
                    )
                )

    @override
    def handle_endtag(self, tag: str) -> None:
        if self.literal_tags and self.literal_tags[-1] == tag:
            self.literal_tags.pop()

    def rewritten(self) -> str:
        self.feed(self.text)
        self.close()
        result = self.text
        for start, end, replacement in reversed(self.edits):
            result = result[:start] + replacement + result[end:]
        return result


class _HTMLAnchors(HTMLParser):
    """The ids of HTML's elements and the names of its links, but not those in comments."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.found: set[str] = set()

    @override
    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        for name, value in attrs:
            if value and (name == "id" or (name == "name" and tag == "a")):
                self.found.add(value)


def _raw_html(value: object) -> list[JSONValue] | None:
    """The format and the text of *value*, if it is an element of raw HTML."""
    if isinstance(value, dict) and value.get("t") in {"RawInline", "RawBlock"}:
        content = value.get("c")
        if isinstance(content, list) and content[:1] == ["html"]:
            return content
    return None


def _element_ids(value: object, found: set[str]) -> None:
    if (raw := _raw_html(value)) is not None:
        parser = _HTMLAnchors()
        parser.feed(str(raw[1]))
        parser.close()
        found.update(parser.found)
    elif isinstance(value, list):
        for item in value:
            _element_ids(item, found)
    elif isinstance(value, dict):
        for child in value.values():
            _element_ids(child, found)


# In raw HTML, what a comment or math can't be in: a tag, or an element whose text is not HTML. A
# tag, an element or a comment without its end goes on to the end of the text, as in a browser.
_TAG = r"""</?[a-z](?:"[^"]*"|'[^']*'|[^"'>])*+(?:>|\Z)"""
_COMMENT = re.compile(
    rf"(<(script|style|textarea)\b.*?(?:</\2\s*>|\Z)|{_TAG})|<!--.*?(?:-->|\Z)",
    re.DOTALL | re.IGNORECASE,
)
# Math is between dollar signs that hold no tag and touch no word on their outside.
_TEX = r"(?:\\.|[^\\$<]|<(?![a-z/!?]))++"
_MATH = re.compile(
    rf"<(code|pre|script|style|textarea)\b.*?(?:</\1\s*>|\Z)|{_TAG}"
    rf"|(?<![\w\\$`])(?:\$\$(?P<display>{_TEX})\$\$|\$(?!\s)(?P<inline>{_TEX})(?<!\s)\$)(?![\w$`])",
    re.DOTALL | re.IGNORECASE,
)


def _remove_comments(value: object) -> int:
    removed = 0

    def kept(match: re.Match[str]) -> str:
        nonlocal removed
        removed += match[1] is None and match[0] != EMPTY_COMMENT
        return match[1] or ""

    if isinstance(value, list):
        for item in value:
            if (raw := _raw_html(item)) is None:
                removed += _remove_comments(item)
            else:
                raw[1] = _COMMENT.sub(kept, str(raw[1]))
        # Raw HTML that was only comments goes, so that a heading after it can open the page.
        value[:] = [
            item for item in value if (raw := _raw_html(item)) is None or str(raw[1]).strip()
        ]
    elif isinstance(value, dict):
        for child in value.values():
            removed += _remove_comments(child)
    return removed


def _html_math(text: str) -> list[JSONValue]:
    """The raw HTML *text* as raw HTML and Math elements, or none if it has no math."""
    inlines: list[JSONValue] = []
    start = 0
    for match in _MATH.finditer(text):
        tex = match["display"] or match["inline"]
        if tex is None:
            continue
        kind = "DisplayMath" if match["display"] else "InlineMath"
        if kind == "InlineMath" and (
            code := re.fullmatch(r"(`+)(?!`)(.+)(?<!`)\1", tex, re.DOTALL)
        ):
            tex = code[2]
        inlines += [
            {"t": "RawInline", "c": ["html", text[start : match.start()]]},
            {"t": "Math", "c": [{"t": kind}, html.unescape(tex)]},
        ]
        start = match.end()
    return [*inlines, {"t": "RawInline", "c": ["html", text[start:]]}] if inlines else []


def _read_html_math(value: object) -> int:
    formulas = 0
    if isinstance(value, list):
        for index, item in enumerate(value):
            # In a paragraph, Pandoc reads what is between the tags, so only blocks hold math.
            if (raw := _raw_html(item)) is None:
                formulas += _read_html_math(item)
            elif item["t"] == "RawBlock" and (inlines := _html_math(str(raw[1]))):
                value[index] = {"t": "Plain", "c": inlines}
                formulas += len(inlines) // 2
    elif isinstance(value, dict):
        for child in value.values():
            formulas += _read_html_math(child)
    return formulas


def strip_column_widths(value: object) -> None:
    """Give every table column in Pandoc JSON *value* the default width.

    Pandoc's reader gives a pipe table column widths when one of its lines is longer than 72
    characters. Rendering never uses them (see assets/strip-colwidths.lua), so two parses of a
    table whose lines differ only in length are the same without them.
    """
    if isinstance(value, list):
        for item in value:
            strip_column_widths(item)
    elif isinstance(value, dict):
        content = value.get("c")
        if value.get("t") == "Table" and isinstance(content, list) and len(content) == 6:
            for spec in content[2] if isinstance(content[2], list) else []:
                if isinstance(spec, list) and len(spec) == 2:
                    spec[1] = {"t": "ColWidthDefault"}
        for child in value.values():
            strip_column_widths(child)


def _transform_targets(value: object, transform: TargetTransform) -> None:
    if isinstance(value, list):
        for item in value:
            _transform_targets(item, transform)
    elif isinstance(value, dict):
        tag, content = value.get("t"), value.get("c")
        if tag in {"Code", "CodeBlock"}:
            return
        if tag in {"Link", "Image"}:
            if not isinstance(content, list) or len(content) != 3:
                raise MarkdownError(f"pandoc JSON contained a malformed {tag}")
            target = content[2]
            if not isinstance(target, list) or len(target) != 2 or not isinstance(target[0], str):
                raise MarkdownError(f"pandoc JSON contained a malformed {tag} target")
            target[0] = _transformed(target[0], tag == "Image", transform)
        elif (raw := _raw_html(value)) is not None:
            each = partial(_transformed, transform=transform)
            raw[1] = _HTMLTargets(str(raw[1]), each).rewritten()
        for child in value.values():
            _transform_targets(child, transform)
        if tag == "Link" and isinstance(content, list) and not content[2][0]:
            # A span keeps the link's text and attributes, such as its id.
            value.update(t="Span", c=content[:2])


class MarkdownDocument:
    """Markdown parsed once, as GitHub reads it, whose typed targets the transforms edit."""

    def __init__(self, markdown: str, *, pandoc: str = "pandoc") -> None:
        try:
            parsed = _pandoc.parse_markdown(
                markdown, reader=READER, pandoc=pandoc, description="preparing Markdown"
            )
            tell_identifiers_apart(
                parsed.blocks, reader=READER, api=parsed.ast["pandoc-api-version"], pandoc=pandoc
            )
        except _pandoc.PandocError as error:
            raise MarkdownError(str(error)) from error
        # The path that the page writes for each local image, by the absolute one that rendering
        # gives it.
        self.image_paths: dict[str, str] = {}
        self.ast = parsed.ast

    @property
    def headings(self) -> list[Heading]:
        blocks = self.ast["blocks"]
        if not isinstance(blocks, list):
            raise MarkdownError("pandoc JSON did not include a blocks list")
        return collect_headings(blocks)

    @property
    def element_ids(self) -> set[str]:
        """The ids of the page's HTML, such as `<a id="id"></a>`, which links can lead to too, but
        not of HTML in a comment."""
        found: set[str] = set()
        _element_ids(self.ast["blocks"], found)
        return found

    @property
    def anchors(self) -> set[str]:
        """Every id that a link to this document can lead to: its headings' and other elements'."""
        return {heading.identifier for heading in self.headings} | self.element_ids

    def transform_targets(self, transform: TargetTransform) -> None:
        """Give each link and image the target that *transform* returns for the one it has, and
        whether it is an image's. A link given no target, "", keeps only its text."""
        _transform_targets(self.ast, transform)

    def remove_comments(self) -> int:
        """Remove the comments of the page's HTML; return how many said something."""
        return _remove_comments(self.ast["blocks"])

    def link_addresses(self) -> None:
        """Link the web and e-mail addresses in the page's text, as GitHub does."""
        link_addresses(self.ast["blocks"], www=True)

    def read_html_math(self) -> int:
        """Read the math in the page's HTML; return how many formulas there were."""
        return _read_html_math(self.ast["blocks"])
