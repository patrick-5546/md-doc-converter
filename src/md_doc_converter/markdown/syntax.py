"""Code-aware Markdown transformations shared by preprocessing and conversion."""

from __future__ import annotations

import re
import string
import unicodedata
from collections.abc import Callable

VOID_TAGS = frozenset(
    {
        "area",
        "base",
        "br",
        "col",
        "embed",
        "hr",
        "img",
        "input",
        "link",
        "meta",
        "param",
        "source",
        "track",
        "wbr",
    }
)


# Escaped dollar signs that GitHub still reads as the start of math. It drops the escapes, then
# looks for math in each piece of text between two pieces of markup. Math starts at the start of
# the piece, after a space or after a parenthesis, and ends on the same line at a dollar sign that
# no letter, digit or underscore follows. The other characters below can end a piece of markup.
_MATH_START = re.compile(
    r"(?:^|(?<=[ \t(*_~`>|)\]]))((?:\\\$){1,2})"
    r"(?=(?:\\[^$\n]|[^\\$\s])[^$\n]*\\\$(?![A-Za-z0-9_]))",
    re.MULTILINE,
)


def literal_dollars(text: str) -> str:
    """*text*, Markdown whose typed dollar signs are escaped, with a <span> around each that
    GitHub would read as the start of math, as its documentation advises. The span holds a
    character reference, since md-to-html's reader looks for math past the tags.

    One in a web or e-mail address stays, since the span would end the address. Nothing keeps
    GitHub from reading a paragraph that both starts and ends with $$ as math."""
    code = inline_code_spans(text)

    def spanned(match: re.Match[str]) -> str:
        start = match.start()
        word = re.split(r"\s", text[:start])[-1]
        if re.search(r"www\.|://|@", word) or any(first <= start < end for first, end in code):
            return match[0]
        return "<span>&#36;</span>" * (len(match[1]) // 2)

    return _MATH_START.sub(spanned, text)


def inline_code_spans(text: str) -> list[tuple[int, int]]:
    """Start and end offsets of the inline backtick code spans in *text*."""
    spans: list[tuple[int, int]] = []
    search_start = 0

    while opener := re.search(r"`+", text[search_start:]):
        opener_start = search_start + opener.start()
        opener_end = search_start + opener.end()
        delimiter = opener.group(0)
        closer = re.search(
            rf"(?<!`){re.escape(delimiter)}(?!`)",
            text[opener_end:],
        )
        if closer is None:
            search_start = opener_end
            continue

        closer_end = opener_end + closer.end()
        spans.append((opener_start, closer_end))
        search_start = closer_end

    return spans


def transform_outside_inline_code(text: str, transform: Callable[[str], str]) -> str:
    """Apply *transform* outside inline backtick code spans."""
    parts: list[str] = []
    prose_start = 0
    for start, end in inline_code_spans(text):
        parts.extend((transform(text[prose_start:start]), text[start:end]))
        prose_start = end
    parts.append(transform(text[prose_start:]))
    return "".join(parts)


def split_lines(markdown: str, *, keepends: bool = False) -> list[str]:
    """markdown.splitlines(keepends), but only at Markdown's line endings, not at others that
    Python knows, such as a form feed or U+2028."""
    lines = re.findall(r"[^\r\n]*(?:\r\n?|\n)|[^\r\n]+", markdown)
    return lines if keepends else [line.rstrip("\r\n") for line in lines]


def transform_outside_code(
    text: str,
    transform: Callable[[str], str],
    *,
    transform_html: Callable[[str], str] | None = None,
) -> str:
    """Apply *transform* to the Markdown of *text* outside code and raw HTML: to the prose of each
    block, outside its inline code spans, which end with the block. Apply
    *transform_html*, if given, to each line of HTML such as a <table>'s."""
    prose, starts, _tables, html = _scan(text)
    parts: list[str] = []
    block: list[str] = []
    for index, line in enumerate(split_lines(text, keepends=True)):
        if block and (index not in prose or index in starts):
            parts.append(transform_outside_inline_code("".join(block), transform))
            block.clear()
        if index in prose:
            block.append(line)
        elif transform_html is not None and index in html:
            parts.append(transform_html(line))
        else:
            parts.append(line)
    if block:
        parts.append(transform_outside_inline_code("".join(block), transform))
    return "".join(parts)


def separate_tables(text: str) -> tuple[str, int]:
    """Put a comment before each pipe table that follows a line of text directly, and count them.

    GitHub reads such a table, but Pandoc reads it as more of the text. A blank line would do too,
    but would make a list around the table loose.
    """
    lines = split_lines(text, keepends=True)
    tables = _scan(text)[2]
    for index, margin in tables.items():
        lines[index] = f"{margin}{EMPTY_COMMENT}\n{lines[index]}"
    return "".join(lines), len(tables)


EMPTY_COMMENT = "<!-- -->"
_FENCE = re.compile(r"(`{3,})[^`]*|(~{3,}).*")
_HEADING = re.compile(r"#{1,6}(?:[ \t]|$)")
_THEMATIC_BREAK = re.compile(r"([-*_])[ \t]*(?:\1[ \t]*){2,}")
_SETEXT_UNDERLINE = re.compile(r"(?:=+|-+)[ \t]*")
_LIST_MARKER = re.compile(r"(?:[-+*]|(\d{1,9})[.)])(?=[ \t]|$)")
_NOTE_MARKER = re.compile(r"\[\^[^\]\s]+\]:[ \t]*")
# A pipe table's delimiter row, such as |---|:--:|, which follows its header row.
_TABLE_DELIMITER = re.compile(r"\|?[ \t]*:?-+:?[ \t]*(?:\|[ \t]*:?-+:?[ \t]*)*\|?[ \t]*")
# The pipes that end a cell, but not a row.
_CELL_END = re.compile(r"(?<!\\)\|(?=.*\S)")

# What starts raw HTML that goes on to an end of its own, and that end.
_ENDED_HTML = tuple(
    (re.compile(start, re.IGNORECASE), re.compile(end, re.IGNORECASE))
    for start, end in (
        (r"<(?:pre|script|style|textarea)(?=[ \t>]|$)", r"</(?:pre|script|style|textarea)>"),
        (r"<!--", r"-->"),
        (r"<\?", r"\?>"),
        (r"<![a-z]", r">"),
        (r"<!\[CDATA\[", r"\]\]>"),
    )
)
# What starts raw HTML that goes on to a blank line: one of these tags, or any tag that is alone
# on its line and does not follow paragraph text.
_BLOCK_TAG = re.compile(
    r"</?(?:address|article|aside|base|basefont|blockquote|body|caption|center|col|colgroup|dd|"
    r"details|dialog|dir|div|dl|dt|fieldset|figcaption|figure|footer|form|frame|frameset|h[1-6]|"
    r"head|header|hr|html|iframe|legend|li|link|main|menu|menuitem|nav|noframes|ol|optgroup|"
    r"option|p|param|section|source|summary|table|tbody|td|tfoot|th|thead|title|tr|track|ul)"
    r"(?=[ \t]|/?>|$)",
    re.IGNORECASE,
)
_LONE_TAG = re.compile(
    r"""</?[a-z][a-z0-9-]*(?:\s+[a-z_:][\w.:-]*(?:\s*=\s*(?:"[^"]*"|'[^']*'|[^\s"'=<>`]+))?)*"""
    r"""\s*/?>\s*""",
    re.IGNORECASE,
)
_BLANK_LINE = re.compile(r"^\s*$")


def _container(rest: str, *, follows_text: bool) -> tuple[int, str] | None:
    """The container that *rest*, what a line has left, opens, after paragraph text if
    *follows_text*, and what is then left: how far a list item or a footnote indents its content,
    or 0 for a block quote."""
    text = rest.lstrip(" ")
    indentation = len(rest) - len(text)
    if indentation > 3 or _THEMATIC_BREAK.fullmatch(text):
        return None
    if text.startswith(">"):
        return 0, text[1:].removeprefix(" ")
    if note := _NOTE_MARKER.match(text):
        return 4, text[note.end() :]
    marker = _LIST_MARKER.match(text)
    if marker is None:
        return None
    content = text[marker.end() :]
    # Only an item with text, whose number is 1 if it has one, can follow paragraph text.
    if follows_text and (marker[1] not in {None, "1"} or not content.strip()):
        return None
    spaces = len(content) - len(content.lstrip(" "))
    # Text after five or more spaces is indented code, which its item indents by one.
    spaces = spaces if spaces < 5 and content.strip() else 1
    return indentation + marker.end() + spaces, content[spaces:]


def _literal_end(text: str, *, follows_text: bool) -> re.Pattern[str] | None:
    """What ends the code block or the raw HTML that *text*, a line's, opens, if it opens one."""
    if fence := _FENCE.fullmatch(text):
        run = fence[1] or fence[2]
        return re.compile(rf"^ {{0,3}}{run[0]}{{{len(run)},}}\s*$")
    for start, end in _ENDED_HTML:
        if start.match(text):
            return end
    if _BLOCK_TAG.match(text) or (not follows_text and _LONE_TAG.fullmatch(text)):
        return _BLANK_LINE
    return None


def _cells(row: str) -> int:
    """How many cells a row of a pipe table has."""
    return len(_CELL_END.findall(row.strip().removeprefix("|"))) + 1


def markdown_prose_lines(markdown: str) -> set[int]:
    """The indices of the lines of *markdown* that are prose: those that are not blank, code or
    raw HTML, as GitHub reads them."""
    return _scan(markdown)[0]


def _scan(markdown: str) -> tuple[set[int], set[int], dict[int, str], set[int]]:
    """markdown_prose_lines(markdown); those of its lines that start a block, rather than go on
    with a paragraph; those of them that are the first row of a pipe table right after a
    paragraph's text, each with what starts a line in the containers that hold the table; and the
    lines of raw HTML that goes on to a blank line.

    Each line is read as in CommonMark's parsing strategy
    (https://spec.commonmark.org/0.31.2/#phase-1-block-structure): it goes on with the containers
    that are open, or ends them, then opens others, and what is left of it is text, code or HTML.
    """
    prose: set[int] = set()
    starts: set[int] = set()
    tables: dict[int, str] = {}
    html: set[int] = set()
    containers: list[int] = []  # The open ones, outermost first, as _container gives them.
    literal: re.Pattern[str] | None = None  # What ends the open code block or raw HTML.
    paragraph = ""  # The last line's text, if it is a paragraph's, which the next can go on with.
    table = False  # Whether the last line is a row of a pipe table.
    for index, line in enumerate(split_lines(markdown)):
        rest = line.expandtabs(4)
        held = 0
        for width in containers:
            text = rest.lstrip(" ")
            indentation = len(rest) - len(text)
            if width and (indentation >= width or not text):
                rest = rest[width:]
            elif not width and indentation < 4 and text.startswith(">"):
                rest = text[1:].removeprefix(" ")
            else:
                break
            held += 1
        if literal is not None and held == len(containers):
            if literal.search(rest):
                literal = None
            elif literal is _BLANK_LINE:
                html.add(index)
            continue
        literal = None
        before, paragraph = paragraph, ""
        in_table, table = table and held == len(containers), False
        while opened := _container(rest, follows_text=bool(before) and held == len(containers)):
            containers[held:] = [opened[0]]
            held += 1
            rest = opened[1]
            before, in_table = "", False
        text = rest.lstrip(" ")
        indented = len(rest) - len(text) > 3
        if not text or (indented and not before):
            del containers[held:]
            if not text and line.strip(" \t>"):  # An empty list item.
                prose.add(index)
            continue
        inside = held == len(containers)
        end = None if indented else _literal_end(text, follows_text=bool(before) and inside)
        if end is not None:
            if end is _BLANK_LINE:
                html.add(index)
            del containers[held:]
            # Raw HTML can end on the line that opens it.
            literal = None if text.startswith("<") and end.search(text) else end
            continue
        prose.add(index)
        underline = bool(before) and inside and not indented and _SETEXT_UNDERLINE.fullmatch(text)
        alone = not indented and (_HEADING.match(text) or _THEMATIC_BREAK.fullmatch(text))
        if not before or (alone and not underline):
            del containers[held:]
            starts.add(index)
        table = in_table
        if (
            before
            and inside
            and "|" in text
            and _TABLE_DELIMITER.fullmatch(text)
            and _cells(before) == _cells(text)
        ):
            table = True
            if index - 1 not in starts:
                starts.add(index - 1)
                tables[index - 1] = "".join(" " * width or "> " for width in containers)
        if not (alone or underline or table):
            paragraph = text
    return prose, starts, tables, html


def _whitespace(character: str | None) -> bool:
    """Whether CommonMark reads *character* as whitespace; None is a line's start or end."""
    return character is None or character in "\t\n\f\r" or unicodedata.category(character) == "Zs"


def _punctuation(character: str | None, *, symbols: bool) -> bool:
    """Whether CommonMark reads *character* as punctuation: ASCII punctuation, Unicode
    punctuation and, since CommonMark 0.31, which GitHub does not yet follow, symbols."""
    if character is None:
        return False
    category = unicodedata.category(character)
    return (
        character in string.punctuation
        or category.startswith("P")
        or (symbols and category.startswith("S"))
    )


def _flanking(before: str | None, after: str | None, *, symbols: bool) -> tuple[bool, bool]:
    """Whether a delimiter run between *before* and *after* can open, and can close, emphasis."""
    left = not _whitespace(after) and (
        not _punctuation(after, symbols=symbols)
        or _whitespace(before)
        or _punctuation(before, symbols=symbols)
    )
    right = not _whitespace(before) and (
        not _punctuation(before, symbols=symbols)
        or _whitespace(after)
        or _punctuation(after, symbols=symbols)
    )
    return left, right


def could_delimit(before: str | None, after: str | None) -> tuple[bool, bool]:
    """Whether an emphasis delimiter between the characters *before* and *after* (None at a line's
    start or end) could open, and could close, emphasis, by CommonMark's rules before or since
    0.31."""
    old, new = (_flanking(before, after, symbols=symbols) for symbols in (False, True))
    return old[0] or new[0], old[1] or new[1]


def emphasis_delimits(
    before: str | None, first: str, last: str, after: str | None, *, nested: bool = False
) -> bool:
    """Whether emphasis delimiters such as ** around text from *first* to *last*, between the
    characters *before* and *after* (None at a line's start or end), open and close it, by the
    CommonMark rules both before and since 0.31.

    "**Note:**next" does not: a closing delimiter after punctuation must be followed by a space
    or more punctuation. Inside emphasis with the same delimiter, *nested*, an opening
    delimiter that could also close would close that emphasis instead.
    """
    for symbols in (False, True):
        opens, could_close = _flanking(before, first, symbols=symbols)
        _could_open, closes = _flanking(last, after, symbols=symbols)
        if not (opens and closes) or (nested and could_close):
            return False
    return True


def strikes_through(text: str) -> bool:
    """Whether GitHub strikes through text between two single tildes in *text*: one where
    emphasis could open, and a later one where it could close."""
    opened = False
    for before, after in re.findall(r"([^~])~(?=([^~]))", f" {text} "):
        opens, closes = _flanking(before, after, symbols=False)
        if opened and closes:
            return True
        opened = opened or opens
    return False
