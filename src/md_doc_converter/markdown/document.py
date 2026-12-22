"""Parsed link handling for private renderer inputs, using the renderer's reader."""

from __future__ import annotations

import html
import re
from collections.abc import Callable
from html.parser import HTMLParser
from typing import override

from md_doc_converter import pandoc as _pandoc
from md_doc_converter.console import active, shown
from md_doc_converter.markdown.headings import Heading, collect_headings

READER = "markdown-implicit_figures-yaml_metadata_block-smart+gfm_auto_identifiers"
TargetTransform = Callable[[str, bool], str]


class MarkdownError(RuntimeError):
    pass


class _HTMLTargets(HTMLParser):
    """Edit only URL attribute values, retaining structural HTML verbatim."""

    def __init__(self, text: str, transform: TargetTransform) -> None:
        super().__init__(convert_charrefs=False)
        self.text = text
        self.transform = transform
        self.edits: list[tuple[int, int, str]] = []
        self.literal_tags: list[str] = []
        self.line_offsets = [0]
        for line in text.splitlines(keepends=True):
            self.line_offsets.append(self.line_offsets[-1] + len(line))

    @override
    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in {"pre", "code", "script", "style", "textarea", "xmp"}:
            self.literal_tags.append(tag)
        if self.literal_tags or tag not in {"a", "img"}:
            return
        raw = self.get_starttag_text()
        if raw is None:
            return
        line, column = self.getpos()
        start = self.line_offsets[line - 1] + column
        attribute = "src" if tag == "img" else "href"
        for match in re.finditer(r"""([^\s=<>/]+)\s*=\s*("[^"]*"|'[^']*'|[^\s>]+)""", raw):
            if match.group(1).lower() != attribute:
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


# The elements other than headings that have an id, which their content starts with.
_IDENTIFIED = frozenset({"Code", "CodeBlock", "Div", "Figure", "Image", "Link", "Span", "Table"})


def _element_ids(value: object, found: set[str]) -> None:
    if isinstance(value, list):
        for item in value:
            _element_ids(item, found)
    elif isinstance(value, dict):
        tag, content = value.get("t"), value.get("c")
        if tag in _IDENTIFIED and isinstance(content, list) and content:
            attributes = content[0]
            if isinstance(attributes, list) and attributes and isinstance(attributes[0], str):
                found.add(attributes[0])
        elif tag in {"RawInline", "RawBlock"} and (
            isinstance(content, list)
            and len(content) == 2
            and content[0] == "html"
            and isinstance(content[1], str)
        ):
            parser = _HTMLAnchors()
            parser.feed(content[1])
            parser.close()
            found.update(parser.found)
        for child in value.values():
            _element_ids(child, found)


# Raw HTML that is only comments. Pandoc reads each comment as raw HTML of its own, except in the
# text of an element such as <pre> or <style>, where `<!--` may not start one.
_COMMENTS = re.compile(r"\s*(?:<!--.*?-->\s*)+", re.DOTALL)


def _is_comment(value: object) -> bool:
    if not isinstance(value, dict) or value.get("t") not in {"RawInline", "RawBlock"}:
        return False
    content = value.get("c")
    return (
        isinstance(content, list)
        and len(content) == 2
        and content[0] == "html"
        and isinstance(content[1], str)
        and _COMMENTS.fullmatch(content[1]) is not None
    )


def _remove_comments(value: object) -> int:
    removed = 0
    if isinstance(value, list):
        kept = [item for item in value if not _is_comment(item)]
        removed = len(value) - len(kept)
        value[:] = kept
        for item in value:
            removed += _remove_comments(item)
    elif isinstance(value, dict):
        for child in value.values():
            removed += _remove_comments(child)
    return removed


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
            target[0] = transform(target[0], tag == "Image")
        elif tag in {"RawInline", "RawBlock"} and (
            isinstance(content, list)
            and len(content) == 2
            and content[0] == "html"
            and isinstance(content[1], str)
        ):
            content[1] = _HTMLTargets(content[1], transform).rewritten()
        for child in value.values():
            _transform_targets(child, transform)
        if tag == "Link" and isinstance(content, list) and not content[2][0]:
            # A span keeps the link's text and attributes, such as its id.
            value.update(t="Span", c=content[:2])


def _report(stderr: str, source: str | None) -> None:
    """Report Pandoc's messages about the Markdown of *source*, at the lines that they name."""
    console = active()
    for message in _pandoc.messages(stderr):
        where = "" if source is None else shown(source)
        location = _pandoc.LOCATION.search(message)
        if where and location:
            where += f":{location[1]}"
            message = message[: location.start()] + message[location.end() :]
        console.warning(message, kind=_pandoc.message_kind(message), where=where)


class MarkdownDocument:
    """Markdown parsed once by the renderer's reader; transforms edit its typed targets.

    Pandoc's warnings about the Markdown name *source*, the file it is from, when given.
    """

    def __init__(self, markdown: str, *, pandoc: str = "pandoc", source: str | None = None) -> None:
        try:
            parsed = _pandoc.parse_markdown(
                markdown,
                reader=READER,
                pandoc=pandoc,
                description="preparing Markdown",
                warnings=lambda stderr: _report(stderr, source),
            )
        except _pandoc.PandocError as error:
            raise MarkdownError(str(error)) from error
        self.ast = parsed.ast

    @property
    def headings(self) -> list[Heading]:
        blocks = self.ast["blocks"]
        if not isinstance(blocks, list):
            raise MarkdownError("pandoc JSON did not include a blocks list")
        return collect_headings(blocks)

    @property
    def element_ids(self) -> set[str]:
        """The ids of elements other than headings, which links can lead to too: those that
        Pandoc attributes give, such as `[text]{#id}`, and those of HTML, such as
        `<a id="id"></a>`, but not of HTML in a comment."""
        found: set[str] = set()
        _element_ids(self.ast["blocks"], found)
        found.discard("")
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
        """Remove the raw HTML that is only comments; return how many elements were removed."""
        return _remove_comments(self.ast["blocks"])
