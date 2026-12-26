"""Repairs of the Markdown that Pandoc writes for docx-to-md, none of which changes how the
page reads."""

from __future__ import annotations

import html
import re
import unicodedata
from collections.abc import Iterable, Mapping, Sequence
from functools import partial

from md_doc_converter import pandoc as _pandoc
from md_doc_converter.converters.docx import reference as _reference
from md_doc_converter.converters.docx import tables as _tables
from md_doc_converter.markdown import syntax as _syntax
from md_doc_converter.markdown.document import strip_column_widths as _strip_column_widths
from md_doc_converter.pandoc import JSONValue


def normalize_ordered_list_spacing(markdown: str) -> tuple[str, int]:
    """Write one space after each ordered list marker, as Markdown linters expect.

    Pandoc pads a marker to four columns, as in "1.  Item", and indents the item's other lines
    to its content, such as later paragraphs, nested lists and code; they move left with the
    content, keeping their own indentation.
    """
    lines = _syntax.split_lines(markdown, keepends=True)
    fixes = 0
    for index in sorted(_syntax.markdown_prose_lines(markdown)):
        quote, line = _split_quote(lines[index])
        match = re.match(r"([ \t]*\d{1,9}[.)])( {2,4})(?=\S)", line)
        if match is None:
            continue
        lines[index] = quote + match.group(1) + " " + line[match.end() :]
        fixes += 1
        # The item's other lines are indented to its content, in the same block quote.
        removed, depth = len(match.group(2)) - 1, quote.count(">")
        for following in range(index + 1, len(lines)):
            prefix, rest = _split_quote(lines[following])
            if not rest.strip():
                continue
            if prefix.count(">") != depth or len(rest) - len(rest.lstrip(" ")) < match.end():
                break
            lines[following] = prefix + rest[removed:]
    return "".join(lines), fixes


_QUOTE_MARKERS = re.compile(r"(?: {0,3}>[ \t]?)*")


def _split_quote(line: str) -> tuple[str, str]:
    """The block quote markers that open *line*, each with one space after it, and the rest,
    whose indentation is the line's own."""
    prefix = _QUOTE_MARKERS.match(line)
    end = prefix.end() if prefix else 0
    return line[:end], line[end:]


def trim_trailing_whitespace(markdown: str) -> tuple[str, int]:
    """Remove the spaces and no-break spaces that end Markdown lines.

    Word text can end in either. They show nothing, and Markdown linters report them. Code,
    raw HTML, whitespace-only lines, and a line break before a continuing line are unchanged,
    as is whitespace that protects a backslash from becoming a line break.
    """
    lines = _syntax.split_lines(markdown, keepends=True)
    prose = _syntax.markdown_prose_lines(markdown)
    fixes = 0
    for index in sorted(prose):
        body = lines[index].rstrip("\r\n")
        trimmed = body.rstrip(" \t\u00a0")
        if trimmed == body or not trimmed.strip():
            continue
        if (
            body.endswith("  ")
            and index + 1 in prose
            and not re.fullmatch(r"[ \t>]*(?:[-+*]|\d{1,9}[.)]|#{1,6})", trimmed)
        ):
            continue
        if (len(trimmed) - len(trimmed.rstrip("\\"))) % 2:
            continue
        lines[index] = trimmed + lines[index][len(body) :]
        fixes += 1
    return "".join(lines), fixes


def compact_markdown_tables(markdown: str) -> str:
    """Restore compact, unaligned pipe tables after Pandoc serialization."""
    lines = _syntax.split_lines(markdown, keepends=True)
    previous_row = table_start = -2
    for index in sorted(_syntax.markdown_prose_lines(markdown)):
        quote, line = _split_quote(lines[index])
        cells = _tables.split_table_row(line)
        if cells is None:
            continue
        if index != previous_row + 1:
            table_start = index
        previous_row = index
        indentation = line[: len(line) - len(line.lstrip(" \t"))]
        if index == table_start + 1 and all(
            re.fullmatch(r":?-+:?", cell.strip()) for cell in cells
        ):
            compact = _tables.compact_table_row("|" + "|".join(["---"] * len(cells)) + "|")
        else:
            compact = _tables.compact_table_row(line)
        lines[index] = quote + indentation + compact + ("\n" if line.endswith("\n") else "")
    return "".join(lines)


# A footnote's definition alone on its line, and a fence indented as the note's content.
_BARE_NOTE = re.compile(r"\[\^[^\]\s]+\]:\n?")
_NOTE_FENCE = re.compile(r" {4}(?:`{3}|~{3})")


def space_note_fences(markdown: str) -> str:
    """Put a blank line between a footnote's definition and the fence that Pandoc writes on the
    next line, as Markdown linters want before fenced code; GFM reads the note the same."""
    lines = _syntax.split_lines(markdown, keepends=True)
    for index in sorted(_syntax.markdown_prose_lines(markdown), reverse=True):
        if (
            _BARE_NOTE.fullmatch(lines[index])
            and index + 1 < len(lines)
            and _NOTE_FENCE.match(lines[index + 1])
        ):
            lines.insert(index + 1, "\n")
    return "".join(lines)


_ESCAPE_SEPARATOR = "<!-- md-doc-converter escape check -->"
_CODE_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")
_CELL_NUMBER = re.compile(r"(?:^\s*|(?<!\\))\|\s*\d{1,9}(\\)[.)]")
_DELIMITER_CELL = re.compile(r"\s*:?-+:?\s*")
# What starts a line before its text, such as the "[^1]: " that defines a note.
_LINE_START = re.compile(r"\s*(?:\[\^[^\]\s]+\]:\s*)?(?:(?:[-+*]|\d{1,9}[.)])\s+|>\s*)*")
# A line that, without its escapes, could be the delimiter row of a table, as in "-|-".
_DELIMITER_ROW = re.compile(r"[\s>|:\\-]*-[\s>|:\\-]*")
# What GitHub could link as a web or e-mail address in text, with any escapes in it.
_ADDRESS = re.compile(r"\S*(?:www\.|://|@)\S*")
# Two dollar signs that GitHub, Azure DevOps Wiki or Pandoc could read as math between them, which
# none does in $5 and $10, or that start a block of it.
_MATH = re.compile(r"\$\S.*(?:\$(?!\w)|\S\$(?!\d))|\$\$", re.DOTALL)
EscapeGroup = tuple[int, ...]


class _Unaligned(Exception):
    """A text in a batched check ran into the separator after it."""


def _unpaired(text: str) -> frozenset[str]:
    """The characters of *, _ and $ that nothing in *text*, a block's Markdown, could read in
    pairs, escaped or not."""
    masked = list(text)
    for start, end in _syntax.inline_code_spans(text):
        masked[start:end] = "`" * (end - start)
    shown = re.sub(r"\\([!-/:-@\[-`{-~])", r"\1", "".join(masked))
    found = set() if _MATH.search(shown) else {"$"}
    addresses = [match.span() for match in _ADDRESS.finditer(shown)]
    for character in "*_":
        opened = False
        for run in re.finditer(rf"{re.escape(character)}+", shown):
            before, after = shown[: run.start()][-1:], shown[run.end() :][:1]
            if character == "_" and before.isalnum() and after.isalnum():
                continue
            opens, closes = _syntax.could_delimit(before or None, after or None)
            # Between spaces it could do neither, but markdownlint pairs it too (MD037). In an
            # address, GitHub can take its escape into the link and leave it out.
            either = not (opens or closes) or any(
                start <= run.start() < end for start, end in addresses
            )
            if opened and (closes or either):
                break
            opened = opened or opens or either
        else:
            found.add(character)
    return frozenset(found)


def _escape_groups(
    line: str, around: tuple[str, str] = ("", ""), *, unpaired: frozenset[str] = frozenset()
) -> list[EscapeGroup]:
    """Offsets of the escapes in *line* that could go, in groups that go or stay together.
    *around* holds the lines before and after it, and *unpaired* the characters of *, _ and $
    that nothing around them could pair, by _unpaired.

    Pandoc's writer escapes every [, ], < and >, and a number that starts a table cell. An
    escaped bracket pair is one group, left out after ")" (a reversed link, MD011), "!" or "]",
    and before "(" or "[" (a link or a reference, MD052), where markdownlint could misread it.
    It is also left out at the start of a line before ":", where it could define a link for
    the whole page. An escaped < is left out before a letter, "/", "!" or "?", where it could
    start an HTML tag, a comment or an autolink, and an escaped > at the start of a line, where
    it could start a block quote. The other escaped <s are a group with the next escaped >,
    since together they could enclose an autolink.

    The writer also escapes *, _, $, | and #. These escapes stay in a web or e-mail address,
    which GitHub links with the escapes in it. An escaped *, _ or $ goes only if it is
    *unpaired*, since emphasis and math take two. An escaped * or # stays at the start of a
    line, where it could start a list item or a heading. So does a # before a digit, which Azure
    DevOps Wiki links as a work item. An escaped | stays in a table row and beside a line with a
    |, which markdownlint reads as a table's rows (MD075). It also stays on or before a line that
    could be a delimiter row, where GitHub, unlike Pandoc, could read a table in a paragraph.
    """
    escaped: list[int] = []
    plain: list[int] = []
    start = 0
    for code_start, code_end in [*_syntax.inline_code_spans(line), (len(line), len(line))]:
        for match in re.finditer(r"\\(.)", line[start:code_start]):
            if match.group(1) in "[]<>":
                escaped.append(start + match.start())
            elif match.group(1) in "*_$|#":
                plain.append(start + match.start())
        start = code_end
    groups: list[EscapeGroup] = []
    opened: list[int] = []
    angled: list[int] = []
    for position in escaped:
        character = line[position + 1]
        if character == "<":
            following = line[position + 2 : position + 3]
            if not following.isalpha() and following not in {"/", "!", "?"}:
                angled.append(position)
        elif character == ">":
            if _LINE_START.fullmatch(line[:position]) is None:
                groups.append((*angled, position))
                angled = []
        elif character == "[":
            opened.append(position)
        elif not opened:
            groups.append((position,))
        else:
            first = opened.pop()
            before = line[first - 1 : first]
            after = line[position + 2 : position + 3]
            definition = after == ":" and _LINE_START.fullmatch(line[:first]) is not None
            if before not in {")", "!", "]"} and after not in {"(", "["} and not definition:
                groups.append((first, position))
    groups += [(position,) for position in opened + angled]
    row = _tables.split_table_row(line) is not None
    if row:
        groups += [(match.start(1),) for match in _CELL_NUMBER.finditer(line)]
    addresses = [match.span() for match in _ADDRESS.finditer(line)]
    for position in plain:
        if any(start <= position < end for start, end in addresses):
            continue
        character = line[position + 1]
        after = line[position + 2 : position + 3]
        line_start = _LINE_START.fullmatch(line[:position]) is not None
        if character in "*_$":
            kept = character not in unpaired or (character == "*" and line_start)
        elif character == "#":
            kept = line_start or after.isdigit()
        else:
            kept = (
                row
                or any(_DELIMITER_ROW.fullmatch(text) for text in (line, around[1]))
                or any("|" in text for text in around)
            )
        if not kept:
            groups.append((position,))
    return groups


def _without(line: str, groups: Iterable[EscapeGroup]) -> str:
    drop = {position for group in groups for position in group}
    return "".join(character for offset, character in enumerate(line) if offset not in drop)


def _escape_blocks(lines: list[str]) -> list[tuple[int, int]]:
    """Line ranges split at blank lines before an unindented line, outside fenced code."""
    spans: list[tuple[int, int]] = []
    start = 0
    fence = ""
    for index, line in enumerate(lines):
        match = _CODE_FENCE.match(line)
        if fence:
            if match and match.group(1)[0] == fence[0] and len(match.group(1)) >= len(fence):
                fence = "" if not match.group(2).strip() else fence
            continue
        if match:
            fence = match.group(1)
            continue
        following = lines[index + 1] if index + 1 < len(lines) else ""
        if not line.strip() and following.strip() and not following[0].isspace():
            spans.append((start, index + 1))
            start = index + 1
    spans.append((start, len(lines)))
    return [span for span in spans if span[0] < span[1]]


def _table_rows(lines: list[str], span: tuple[int, int]) -> dict[int, tuple[int, ...]]:
    """For each pipe table row in *span*, the lines of a table with just that row."""
    rows: dict[int, tuple[int, ...]] = {}
    header = span[0]
    while header + 1 < span[1]:
        delimiter = _tables.split_table_row(lines[header + 1])
        if (
            _tables.split_table_row(lines[header]) is None
            or delimiter is None
            or not all(_DELIMITER_CELL.fullmatch(cell) for cell in delimiter)
        ):
            header += 1
            continue
        rows[header] = (header, header + 1)
        row = header + 2
        while row < span[1] and _tables.split_table_row(lines[row]) is not None:
            rows[row] = (header, header + 1, row)
            row += 1
        header = row
    return rows


# A line that defines a link reference or a footnote, such as "[x]: https://example.com".
_DEFINITION = re.compile(r" {0,3}\[[^\]\n]+\]:")


def drop_unneeded_escapes(markdown: str, pandoc: str) -> tuple[str, int]:
    """Remove escapes that Pandoc's writer adds where nothing could be read differently.

    A block loses its escapes when it reads the same without them. In a block that would read
    differently, each group is tried alone (a table row in a table of its own) and the groups
    that pass must then pass together. The page must still read the same, or it is returned as
    it was. Return the page and how many escapes went.
    """
    lines = markdown.split("\n")
    prose = _syntax.markdown_prose_lines(markdown)
    regions = _escape_blocks(lines)
    groups: dict[int, list[EscapeGroup]] = {}
    for first, end in regions:
        indices = sorted(prose.intersection(range(first, end)))
        unpaired = _unpaired("\n".join(lines[index] for index in indices))
        for index in indices:
            around = (
                lines[index - 1] if index else "",
                lines[index + 1] if index + 1 < len(lines) else "",
            )
            if found := _escape_groups(lines[index], around, unpaired=unpaired):
                groups[index] = found
    if not groups:
        return markdown, 0

    def parse(text: str) -> list[JSONValue]:
        blocks = _pandoc.parse_markdown(
            text, reader=_reference.DOCX_READER, pandoc=pandoc, description="Escape validation"
        ).blocks
        # Pandoc gives a pipe table widths from its separator line when a line of it is longer
        # than 72 characters, but neither GitHub, Azure DevOps Wiki nor md-to-html uses them.
        _strip_column_widths(blocks)
        return blocks

    def text(indices: Iterable[int], chosen: Mapping[int, Iterable[EscapeGroup]]) -> str:
        return "\n".join(_without(lines[index], chosen.get(index, ())) for index in indices)

    # "[x]" and "[^x]" are read by their definitions, anywhere on the page.
    definitions = [lines[index] for index in sorted(prose) if _DEFINITION.match(lines[index])]

    def parse_each(texts: Sequence[str]) -> list[list[JSONValue]]:
        """The blocks of each of *texts*, read with the page's definitions."""
        pieces: list[list[JSONValue]] = [[]]
        for block in parse(f"\n\n{_ESCAPE_SEPARATOR}\n\n".join([*texts, *definitions])):
            if block == {"t": "RawBlock", "c": ["html", f"{_ESCAPE_SEPARATOR}\n"]}:
                pieces.append([])
            else:
                pieces[-1].append(block)
        if len(pieces) != len(texts) + len(definitions):
            raise _Unaligned
        return pieces[: len(texts)]

    def same(pairs: list[tuple[str, str]]) -> list[bool]:
        """For each (escaped, unescaped) text, whether the two read the same."""
        if not pairs:
            return []
        sides = _pandoc.run_all([partial(parse_each, side) for side in zip(*pairs, strict=True)])
        return [escaped == unescaped for escaped, unescaped in zip(*sides, strict=True)]

    try:
        spans = [span for span in regions if any(index in groups for index in range(*span))]
        accepted: dict[int, list[EscapeGroup]] = {}
        failing: list[tuple[int, int]] = []
        verdicts = same([(text(range(*span), {}), text(range(*span), groups)) for span in spans])
        for span, ok in zip(spans, verdicts, strict=True):
            if ok:
                accepted.update((index, groups[index]) for index in range(*span) if index in groups)
            else:
                failing.append(span)
        keys: list[tuple[int, EscapeGroup]] = []
        pairs: list[tuple[str, str]] = []
        for span in failing:
            rows = _table_rows(lines, span)
            for index in range(*span):
                scope = rows.get(index, range(*span))
                for group in groups.get(index, ()):
                    keys.append((index, group))
                    pairs.append((text(scope, {}), text(scope, {index: [group]})))
        passed: dict[int, list[EscapeGroup]] = {}
        for (index, group), ok in zip(keys, same(pairs), strict=True):
            if ok:
                passed.setdefault(index, []).append(group)
        retry = [span for span in failing if any(index in passed for index in range(*span))]
        together = same([(text(range(*span), {}), text(range(*span), passed)) for span in retry])
        for span, ok in zip(retry, together, strict=True):
            if ok:
                accepted.update((index, passed[index]) for index in range(*span) if index in passed)
        result = text(range(len(lines)), accepted)
        unescaped, escaped = _pandoc.run_all([partial(parse, result), partial(parse, markdown)])
        if unescaped != escaped:
            return markdown, 0
    except _pandoc.PandocError, _Unaligned:
        return markdown, 0
    return result, sum(len(group) for found in accepted.values() for group in found)


def span_dollars(markdown: str) -> str:
    """Put a <span> around the typed dollar signs that GitHub would read as math."""
    lines = markdown.split("\n")
    for index in _syntax.markdown_prose_lines(markdown):
        lines[index] = _syntax.literal_dollars(lines[index])
    return "\n".join(lines)


def normalize_final_newline(markdown: str) -> str:
    return markdown.rstrip("\n") + "\n"


def markdown_heading_lines(markdown: str) -> dict[int, tuple[int, str]]:
    lines = _syntax.split_lines(markdown)
    result: dict[int, tuple[int, str]] = {}
    for index in sorted(_syntax.markdown_prose_lines(markdown)):
        # As in CommonMark, "##" alone is an empty heading.
        match = re.match(r"^ {0,3}(#{1,6})(?:[ \t]+(.*))?$", lines[index])
        if match:
            result[index] = len(match.group(1)), match.group(2) or ""
    return result


def heading_reference_key(value: str) -> str:
    """The text that the heading *value* shows, casefolded, which repeated headings share."""

    def prose(text: str) -> str:
        # A tag after an even number of backslashes, which escape each other, is HTML.
        return html.unescape(re.sub(r"(?<!\\)((?:\\\\)*)<[^>]+>", r"\1", text))

    visible = _syntax.transform_outside_inline_code(value, prose)
    visible = re.sub(r"!?\[((?:\\.|[^\]\\])*)\]\([^)]*\)", r"\1", visible)
    for pattern in (
        r"(?<!\\)(\*\*|__|~~|`+)(.+?)(?<!\\)\1",
        r"(?<!\\)([*_])(.+?)(?<!\\)\1",
    ):
        visible = re.sub(pattern, r"\2", visible)
    visible = re.sub(r"\\([\\`*_\[\]{}()#+.!|<>~-])", r"\1", visible)
    return re.sub(r"\s+", " ", unicodedata.normalize("NFC", visible)).strip().casefold()
