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
    reads it: to each run of consecutive lines that markdown_prose_lines(text, html=True)
    returns, outside the run's inline code spans. A run also ends before each further item of a
    list, since Pandoc ends a code span there."""
    prose, items = _scan(text, html=True)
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


def markdown_prose_lines(markdown: str, *, html: bool = False) -> set[int]:
    """The indices of the lines of *markdown* that are prose: those that are not blank, code or
    raw HTML. Code is fenced or indented, also in a list item or a block quote.

    With *html*, raw HTML is prose too, as Pandoc's Markdown reader reads the Markdown in it,
    except for comments and the elements whose text it keeps as written, such as <pre>.
    """
    return _scan(markdown, html=html)[0]


def _scan(markdown: str, *, html: bool) -> tuple[set[int], set[int]]:
    """markdown_prose_lines(markdown, html=html), and those of its lines that start a further
    item of a list."""
    eligible: set[int] = set()
    items: set[int] = set()
    fence: tuple[str, int, int] | None = None
    raw_tag: str | None = None
    raw_depth = 0
    raw_end: str | None = None
    incomplete_tag = False
    list_indents: list[int] = []
    blank = True
    indented_code = False
    for index, original in enumerate(markdown.splitlines()):
        _quote, line = container_line(original)
        expanded = line.expandtabs(4)
        indentation = len(expanded) - len(expanded.lstrip(" "))
        text = expanded.lstrip(" ")
        if fence is not None:
            character, length, _indent = fence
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
            continue
        if not text:
            blank = True
            continue
        opener = _fence(text)
        if opener and indentation <= (list_indents[-1] if list_indents else 0) + 3:
            fence = (*opener, indentation)
            continue
        in_list = bool(list_indents)
        while list_indents and indentation < list_indents[-1] - 2:
            list_indents.pop()
        # An HTML block is indented by at most three spaces, so indented code may hold what
        # would open one, such as <?php or <!--.
        code_indent = (list_indents[-1] if list_indents else 0) + 4
        if indentation >= code_indent and (blank or indented_code):
            indented_code = True
            continue
        indented_code = False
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
                continue
            if not html and (
                re.match(r"<![A-Z]", text)
                or re.fullmatch(rf"</?[A-Za-z][\w:-]*{TAG_NAME_END}[^>]*>\s*", text)
            ):
                continue
            list_match = re.match(r"(?:[-+*]|\d+[.)])([ \t]+)", text)
            if list_match:
                if in_list:
                    items.add(index)
                rest = text[list_match.end() :]
                spaces = len(list_match.group(1))
                # Text more than four columns after the marker is indented code, and the item's
                # content starts one column after the marker.
                opens_code = spaces > 4 and bool(rest)
                content_indent = indentation + list_match.end() - (spaces - 1 if opens_code else 0)
                while list_indents and content_indent <= list_indents[-1]:
                    list_indents.pop()
                list_indents.append(content_indent)
                if opens_code:
                    indented_code = True
                    continue
                if opener := _fence(rest):
                    fence = (*opener, content_indent)
                    continue
            elif indentation == 0:
                list_indents.clear()
            eligible.add(index)
            blank = False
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
