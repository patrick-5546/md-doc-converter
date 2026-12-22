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


def transform_outside_code(text: str, transform: Callable[[str], str]) -> str:
    """Apply *transform* to the Markdown of *text* outside code, as Pandoc's Markdown reader
    reads it: to each run of prose lines, outside its inline code spans. A run also ends before
    each further item of a list, since Pandoc ends a code span there."""
    prose, items = _scan_as_pandoc(text)
    parts: list[str] = []
    run: list[str] = []
    for index, line in enumerate(text.splitlines(keepends=True)):
        if run and (index not in prose or index in items):
            parts.append(transform_outside_inline_code("".join(run), transform))
            run.clear()
        if index in prose:
            run.append(line)
        else:
            parts.append(line)
    if run:
        parts.append(transform_outside_inline_code("".join(run), transform))
    return "".join(parts)


RAW_BLOCK_TAGS = (
    "address|article|aside|blockquote|body|caption|center|dd|details|dialog|dir|div|dl|dt|"
    "fieldset|figcaption|figure|footer|form|h[1-6]|head|header|hgroup|hr|html|iframe|"
    "legend|li|main|menu|nav|ol|p|pre|script|section|style|summary|table|tbody|td|"
    "textarea|tfoot|th|thead|title|tr|ul"
)
# A tag name ends at whitespace, ">", "/>" or the line end, so an autolink such as
# <https://example.com> or <name@example.com> is not a tag.
TAG_NAME_END = r"(?=[ \t]|/?>|$)"
# The elements whose text Pandoc's Markdown reader keeps as written, as it does a code block's.
LITERAL_TAGS = frozenset({"pre", "script", "style", "textarea"})


def container_line(line: str) -> tuple[str, str]:
    match = re.match(r"^((?: {0,3}>[ \t]?)+)(.*)$", line, re.DOTALL)
    return (match.group(1), match.group(2)) if match else ("", line)


def _fence(text: str) -> tuple[str, int] | None:
    """The character and length of the fence that opens a code block at the start of *text*."""
    marker = re.match(r"(`{3,}|~{3,})(.*)$", text)
    if marker is None or (marker.group(1)[0] == "`" and "`" in marker.group(2)):
        return None
    return marker.group(1)[0], len(marker.group(1))


# A thematic break, such as "- - -", which is not a list item though it starts like one.
_THEMATIC_BREAK = re.compile(r"([-*_])[ \t]*(?:\1[ \t]*){2,}")
_HEADING = re.compile(r"#{1,6}(?:[ \t]|$)")
_SETEXT_UNDERLINE = re.compile(r"(?:=+|-+)[ \t]*")
# A pipe table's delimiter row, such as |---|:--:|, which follows its header row.
_TABLE_DELIMITER = re.compile(r"\|?[ \t]*:?-+:?[ \t]*(?:\|[ \t]*:?-+:?[ \t]*)*\|?[ \t]*")
# Pandoc's Markdown reader starts a block after a lone block-level start tag, such as <div>, and
# after a block-level end tag, such as </p>.
_BLOCK_START_TAG = re.compile(rf"<({RAW_BLOCK_TAGS}){TAG_NAME_END}[^<>]*>\s*", re.IGNORECASE)
_BLOCK_END_TAG = re.compile(rf"</(?:{RAW_BLOCK_TAGS})\s*>\s*$", re.IGNORECASE)
_DIV_TAG = re.compile(rf"<div{TAG_NAME_END}", re.IGNORECASE)


def _list_marker(text: str) -> re.Match[str] | None:
    """The marker of the list item that *text* starts, with the spaces after it."""
    return None if _THEMATIC_BREAK.fullmatch(text) else re.match(r"(?:[-+*]|\d+[.)])([ \t]+)", text)


def _ends_block(text: str, *, paragraph: bool, html: bool) -> bool:
    """Whether the line *text*, after paragraph text if *paragraph*, ends its block, as a heading
    or a thematic break does, rather than being paragraph text. With *html*, so do a lone
    block-level start tag and a block-level end tag."""
    return bool(
        _HEADING.match(text)
        or _THEMATIC_BREAK.fullmatch(text)
        or (paragraph and _SETEXT_UNDERLINE.fullmatch(text))
        or (html and (_BLOCK_START_TAG.fullmatch(text) or _BLOCK_END_TAG.search(text)))
    )


# An open list item: how many block quotes hold it, and the column where its content starts,
# after their markers.
_Item = tuple[int, int]


def _held(open_items: list[_Item], quotes: list[int]) -> list[_Item]:
    """The list items of *open_items*, outermost first, that a line whose block quote markers
    are indented by *quotes* keeps open. An item ends with a block quote that holds it, and
    where a marker starts left of its content."""
    for position, (held, content) in enumerate(open_items):
        if held > len(quotes) or (held < len(quotes) and quotes[held] < content):
            return open_items[:position]
    return open_items


def _content(open_items: list[_Item], depth: int) -> int:
    """The column where the innermost of *open_items* that *depth* block quotes hold starts its
    content, or 0."""
    return next((content for held, content in reversed(open_items) if held == depth), 0)


def _add_list_items(
    text: str, column: int, depth: int, open_items: list[_Item]
) -> tuple[str, int, bool]:
    """Add to *open_items* the list items that open *text*, a line's text from *column* in
    *depth* block quotes: one for each marker, as an item can open with another, as in
    "- - item", or with a block quote, as in "- > quote". Return the rest of the line, how many
    block quotes hold it, and whether it is indented code."""
    while marker := _list_marker(text):
        text = text[marker.end() :]
        spaces = len(marker.group(1))
        # Text more than four columns after the marker is indented code, and the item's content
        # starts one column after the marker.
        opens_code = spaces > 4 and bool(text)
        column += marker.end() - (spaces - 1 if opens_code else 0)
        while open_items and open_items[-1][0] == depth and column <= open_items[-1][1]:
            open_items.pop()
        open_items.append((depth, column))
        if opens_code:
            return text, depth, True
        if text.startswith(">"):
            quote, text = container_line(text)
            depth += quote.count(">")
            column = len(text) - len(text.lstrip(" "))
            text = text.lstrip(" ")
            if column >= 4 and text:
                return text, depth, True
    return text, depth, False


_FENCE = re.compile(r"(`{3,})[^`]*|(~{3,}).*")
_LIST_MARKER = re.compile(r"(?:[-+*]|(\d{1,9})[.)])(?=[ \t]|$)")
_NOTE_MARKER = re.compile(r"\[\^[^\]\s]+\]:[ \t]*")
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


def markdown_prose_lines(markdown: str, *, html: bool = False) -> set[int]:
    """The indices of the lines of *markdown* that are prose: those that are not blank, code or
    raw HTML, as GitHub reads them.

    With *html*, the lines are read as Pandoc's Markdown reader reads them. It reads the
    Markdown in raw HTML, so raw HTML is prose too, except for comments and the elements whose
    text it keeps as written, such as <pre>. It also reads a block quote, or a list outside
    another list, as more of the paragraph text that it follows.
    """
    return _scan_as_pandoc(markdown)[0] if html else _scan(markdown)[0]


def _scan(markdown: str) -> tuple[set[int], set[int]]:
    """markdown_prose_lines(markdown), and those of its lines that start a block, rather than go
    on with a paragraph.

    Each line is read as in CommonMark's parsing strategy
    (https://spec.commonmark.org/0.31.2/#phase-1-block-structure): it goes on with the containers
    that are open, or ends them, then opens others, and what is left of it is text, code or HTML.
    """
    prose: set[int] = set()
    starts: set[int] = set()
    containers: list[int] = []  # The open ones, outermost first, as _container gives them.
    literal: re.Pattern[str] | None = None  # What ends the open code block or raw HTML.
    paragraph = ""  # The last line's text, if it is a paragraph's, which the next can go on with.
    table = False  # Whether the last line is a row of a pipe table.
    for index, line in enumerate(markdown.splitlines()):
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
        table = in_table or bool(
            before
            and inside
            and "|" in text
            and _TABLE_DELIMITER.fullmatch(text)
            and _cells(before) == _cells(text)
        )
        if not (alone or underline or table):
            paragraph = text
    return prose, starts


def _scan_as_pandoc(markdown: str, *, html: bool = True) -> tuple[set[int], set[int]]:
    """markdown_prose_lines(markdown, html=True), and those of its lines that start a further
    item of a list."""
    eligible: set[int] = set()
    items: set[int] = set()
    # An open fence's character and length, and how many block quotes hold it.
    fence: tuple[str, int, int] | None = None
    raw_tag: str | None = None
    raw_depth = 0
    raw_end: str | None = None
    incomplete_tag = False
    open_items: list[_Item] = []
    # Whether the last line is paragraph text, which an indented line continues. After any other
    # line, such as a blank line, code, a heading or the end of an HTML block, an indented line
    # opens code.
    paragraph = False
    depth = 0  # How many block quotes hold the last line.
    # Whether the last line can be a pipe table's header row, and whether it is in a table.
    header = table = False
    # With *html*: whether a <div> start tag goes on over the line, and whether Pandoc's
    # Markdown reader drops the line's indentation, as it does after a lone block-level start
    # tag other than <div>.
    div_tag = gobbled = False
    for index, original in enumerate(markdown.splitlines()):
        quote, line = container_line(original)
        quotes = [len(spaces) for spaces in re.findall(r"( {0,3})>[ \t]?", quote)]
        in_list = bool(open_items)
        # Pandoc's Markdown reader reads a block quote marker after paragraph text as more of
        # the text, where GitHub starts a block quote.
        if not (html and paragraph and len(quotes) > depth):
            open_items = _held(open_items, quotes)
            if len(quotes) > depth:
                paragraph = False
        depth = len(quotes)
        # A code block ends with the block quote that holds it.
        if fence is not None and depth < fence[2]:
            fence = None
        expanded = line.expandtabs(4)
        indentation = len(expanded) - len(expanded.lstrip(" "))
        text = expanded.lstrip(" ")
        if fence is not None:
            character, length, _depth = fence
            if re.fullmatch(rf"{re.escape(character)}{{{length},}}\s*", text):
                fence = None
            continue
        if raw_end is not None:
            if raw_end in line:
                raw_end = None
            continue
        if raw_tag is not None:
            if raw_tag in {"script", "style", "textarea"}:
                if re.search(rf"</{raw_tag}\s*>", line, re.IGNORECASE):
                    raw_tag = None
                    paragraph = False
                continue
            if incomplete_tag and ">" in line:
                incomplete_tag = False
                if "/>" in line:
                    raw_depth -= 1
            for closing, self_closing in re.findall(
                rf"<(/?){re.escape(raw_tag)}\b[^>]*?(/?)>", line, re.IGNORECASE
            ):
                raw_depth += -1 if closing else (0 if self_closing else 1)
            if raw_depth <= 0:
                raw_tag = None
                paragraph = False
            continue
        if not text:
            paragraph = header = table = div_tag = gobbled = False
            continue
        # A line at the margin, such as a fence or an HTML comment, ends the list items around
        # it, unless it opens another.
        if indentation == 0 and not _list_marker(text):
            open_items = [(held, content) for held, content in open_items if held < depth]
        if gobbled and not quote:
            indentation = 0
        starts = not paragraph
        follows_header, in_table = header, table
        header = table = gobbled = False
        opener = _fence(text)
        if opener and indentation <= _content(open_items, depth) + 3:
            fence = (*opener, depth)
            paragraph = False
            continue
        while open_items and open_items[-1][0] == depth and indentation < open_items[-1][1] - 2:
            open_items.pop()
        # An HTML block is indented by at most three spaces, so indented code may hold what
        # would open one, such as <?php.
        if indentation >= _content(open_items, depth) + 4 and not paragraph:
            continue
        for start, end in (("<!--", "-->"), ("<?", "?>"), ("<![CDATA[", "]]>")):
            if text.startswith(start):
                if end not in text[len(start) :]:
                    raw_end = end
                break
        else:
            start_html = re.match(
                rf"<({RAW_BLOCK_TAGS}|[A-Za-z][\w:-]*){TAG_NAME_END}", text, re.IGNORECASE
            )
            if start_html and (not html or start_html.group(1).casefold() in LITERAL_TAGS):
                tag = start_html.group(1).casefold()
                raw_depth = sum(
                    -1 if closing else (0 if self_closing else 1)
                    for closing, self_closing in re.findall(
                        rf"<(/?){re.escape(tag)}\b[^>]*?(/?)>", line, re.IGNORECASE
                    )
                )
                incomplete_tag = ">" not in line
                if incomplete_tag:
                    raw_depth = 1
                if raw_depth > 0 and tag not in VOID_TAGS:
                    raw_tag = tag
                elif _BLOCK_END_TAG.search(text):
                    paragraph = False
                continue
            if not html and (
                re.match(r"<![A-Z]", text)
                or re.fullmatch(rf"</?[A-Za-z][\w:-]*{TAG_NAME_END}[^>]*>\s*", text)
            ):
                continue
            marker = _list_marker(text)
            # Pandoc's Markdown reader opens a list after paragraph text only in another list.
            if marker and html and paragraph and not in_list:
                marker = None
            if marker:
                if in_list:
                    items.add(index)
                text, depth, opens_code = _add_list_items(text, indentation, depth, open_items)
                if opens_code:
                    paragraph = False
                    continue
                if opener := _fence(text):
                    fence = (*opener, depth)
                    paragraph = False
                    continue
                # An item's first line starts its first block, so it is no setext underline.
                starts = True
            eligible.add(index)
            ends = _ends_block(text, paragraph=not starts, html=html)
            if div_tag:
                # A <div> start tag that goes on over lines ends at its ">", and the div's
                # content then starts a block unless the line goes on.
                if ">" in text:
                    div_tag = False
                    ends = ends or not text.split(">", 1)[1].strip()
            else:
                div_tag = html and bool(_DIV_TAG.match(text)) and ">" not in text
            if in_table or (follows_header and "|" in text and _TABLE_DELIMITER.fullmatch(text)):
                # A pipe table's delimiter row and its other rows end a block if they hold a pipe.
                table = True
                ends = ends or "|" in text
            else:
                header = starts and "|" in text
            paragraph = not ends
            tag = _BLOCK_START_TAG.fullmatch(text) if html else None
            gobbled = tag is not None and tag.group(1).casefold() != "div"
            continue
        continue
    return eligible, items & eligible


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
