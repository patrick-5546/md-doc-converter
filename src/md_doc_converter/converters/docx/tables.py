"""Word tables: prepare them for Pandoc to read whole, and write each as a pipe table or
minimal HTML."""

from __future__ import annotations

import copy
import html
import re
import uuid
from dataclasses import dataclass, field
from xml.etree import ElementTree as ET

from md_doc_converter.converters.docx import media as _media
from md_doc_converter.converters.docx import ooxml as _ooxml
from md_doc_converter.converters.docx import reference as _reference
from md_doc_converter.converters.docx import tree as _tree
from md_doc_converter.converters.docx.diagnostics import TransformReport, transform
from md_doc_converter.converters.docx.models import (
    ConversionError,
    TableRendering,
)
from md_doc_converter.converters.docx.ooxml import WORD
from md_doc_converter.converters.docx.tree import JSONValue, MathSyntax
from md_doc_converter.markdown import syntax as _syntax


def canonicalize_horizontal_merges(root: ET.Element, *, strict: bool = True) -> list[str]:
    """Rewrite legacy hMerge cells as gridSpan; leniently, a row that cannot be is kept."""
    problems: list[str] = []
    # Inner rows first, so replacing an outer row's children keeps their canonical form.
    for row in reversed(list(root.iter(WORD + "tr"))):
        if row.find(f"./{WORD}tc/{WORD}tcPr/{WORD}hMerge") is None:
            continue
        if strict:
            _canonicalize_row(row)
            continue
        trial = copy.deepcopy(row)
        try:
            _canonicalize_row(trial)
        except ConversionError as error:
            problems.append(str(error))
            continue
        row[:] = list(trial)
    return problems


def complete_table_grids(root: ET.Element) -> int:
    """Give each table a grid column for each column of its widest row; return how many grids
    changed.

    Pandoc drops the cells of a row beyond the table's grid, which Word tolerates. A grid
    column added has no width, so Pandoc gives every column the default width; the Markdown
    does not keep widths.
    """
    changed = 0
    for table in root.iter(WORD + "tbl"):
        grid = table.find(WORD + "tblGrid")
        columns = 0 if grid is None else len(grid.findall(WORD + "gridCol"))
        rows = table.findall(WORD + "tr")
        width = max((_row_columns(row, after=True) for row in rows), default=0)
        if width <= columns:
            continue
        if grid is None:
            grid = ET.Element(WORD + "tblGrid")
            properties = table.find(WORD + "tblPr")
            table.insert(0 if properties is None else list(table).index(properties) + 1, grid)
        for _extra in range(width - columns):
            ET.SubElement(grid, WORD + "gridCol")
        changed += 1
    return changed


def _vertically_merged(row: ET.Element) -> bool:
    return any(
        cell.find(f"./{WORD}tcPr/{WORD}vMerge") is not None for cell in row.findall(WORD + "tc")
    )


_BOOKMARK_TAGS = frozenset({WORD + "bookmarkStart", WORD + "bookmarkEnd"})


def _bookmark_holder(row: ET.Element) -> ET.Element | None:
    """The first paragraph of *row* outside a vertical-merge continuation, which holds nothing."""
    for cell in row.findall(WORD + "tc"):
        merge = cell.find(f"./{WORD}tcPr/{WORD}vMerge")
        if merge is not None and merge.get(WORD + "val", "continue") == "continue":
            continue
        paragraph = cell.find(WORD + "p")
        return paragraph if paragraph is not None else ET.SubElement(cell, WORD + "p")
    return None


def omit_empty_tables(root: ET.Element) -> list[ET.Element]:
    """Remove the tables that show nothing; return them, in document order.

    A table shows nothing when no cell holds text, a symbol, a picture, or an equation. A
    nested table goes with its outer table, or alone when the outer table shows something.
    The bookmarks of a removed table stay in its place, in an empty paragraph, so links to
    them still lead to its section, and a cell left without a paragraph gets one. A table
    without cells is left to the checks of its rows.
    """
    parents = {child: parent for parent in root.iter() for child in parent}
    removed: list[ET.Element] = []
    gone: set[ET.Element] = set()
    for table in list(root.iter(WORD + "tbl")):
        if table in gone or table.find(f"{WORD}tr/{WORD}tc") is None or _ooxml.shows_content(table):
            continue
        gone.update(table.iter(WORD + "tbl"))
        holder = parents[table]
        position = list(holder).index(table)
        holder.remove(table)
        marks = [node for node in table.iter() if node.tag in _BOOKMARK_TAGS]
        if marks or (holder.tag == WORD + "tc" and holder.find(WORD + "p") is None):
            paragraph = ET.Element(WORD + "p")
            paragraph.extend(marks)
            holder.insert(position, paragraph)
        removed.append(table)
    return removed


def drop_empty_rows(root: ET.Element) -> int:
    """Remove the table rows that show nothing; return how many.

    A row shows nothing when no cell holds text, a symbol, a picture, or an equation. A row
    in a vertical merge stays, as does a table's only row and, when a first row is followed
    only by empty rows, as in a template's fill-in table, the first of them. The bookmarks
    of a removed row move to the nearest row kept in the same table, so links to them still
    resolve; a row whose bookmarks have nowhere to go stays.
    """
    removed = 0
    for table in list(root.iter(WORD + "tbl")):
        rows = table.findall(WORD + "tr")
        empty = [
            index
            for index, row in enumerate(rows)
            if not _ooxml.shows_content(row) and not _vertically_merged(row)
        ]
        if all(index in empty for index in range(1, len(rows))):
            empty = empty[1:]
        kept = [index for index in range(len(rows)) if index not in empty]
        for index in empty:
            row = rows[index]
            marks = [node for node in row.iter() if node.tag in _BOOKMARK_TAGS]
            if marks:
                holder = None
                # The nearest kept row before this one, or else after it.
                before = [other for other in reversed(kept) if other < index]
                for other in before + [other for other in kept if other > index]:
                    holder = _bookmark_holder(rows[other])
                    if holder is not None:
                        break
                if holder is None:
                    continue
                holder.extend(marks)
            table.remove(row)
            removed += 1
    return removed


def _row_columns(row: ET.Element, *, after: bool) -> int:
    """The grid columns through a row's cells, from gridBefore, and its gridAfter if *after*."""
    total = 0
    for name in ("gridBefore", "gridAfter") if after else ("gridBefore",):
        value = row.find(f"./{WORD}trPr/{WORD}{name}")
        text = "" if value is None else value.get(WORD + "val", "")
        total += int(text) if text.isdigit() else 0
    for cell in row.findall(WORD + "tc"):
        span = cell.find(f"./{WORD}tcPr/{WORD}gridSpan")
        text = "1" if span is None else span.get(WORD + "val", "1")
        total += int(text) if text.isdigit() and int(text) > 0 else 1
    return total


def _first_body_row(table: ET.Element) -> ET.Element | None:
    """The first row Pandoc does not read as a header row."""
    rows = table.findall(WORD + "tr")
    look = table.find(f"./{WORD}tblPr/{WORD}tblLook")
    first = False
    if look is not None:
        flag, mask = look.get(WORD + "firstRow"), look.get(WORD + "val", "")
        if flag is not None:
            first = flag == "1"
        elif re.fullmatch(r"[0-9A-Fa-f]+", mask):
            first = bool(int(mask, 16) & 0x20)
    previous_header = first
    for row in rows[1:] if first else rows:
        header = row.find(f"./{WORD}trPr/{WORD}tblHeader")
        continued = any(
            merge.get(WORD + "val", "continue") == "continue"
            for merge in row.findall(f"./{WORD}tc/{WORD}tcPr/{WORD}vMerge")
        )
        if (header is not None and header.get(WORD + "val") != "0") or (
            previous_header and continued
        ):
            previous_header = True
            continue
        return row
    return None


def pad_first_body_rows(root: ET.Element) -> int:
    """Pad each table's first body row with empty cells to the table width; return how many.

    Pandoc takes a table's columns from its first body row, or from its first row when every
    row is a header row, and drops the cells beyond them in every row, header rows included
    (https://github.com/jgm/pandoc/issues/12166).
    """
    padded = 0
    for table in root.iter(WORD + "tbl"):
        rows = table.findall(WORD + "tr")
        body = _first_body_row(table)
        if body is None and rows:
            body = rows[0]
        if body is None:
            continue
        width = max(_row_columns(row, after=True) for row in rows)
        missing = width - _row_columns(body, after=False)
        for _cell in range(missing):
            ET.SubElement(ET.SubElement(body, WORD + "tc"), WORD + "p")
        if missing > 0:
            padded += 1
    return padded


def _canonicalize_row(row: ET.Element) -> None:
    leader: ET.Element | None = None
    width = 0
    for cell in list(row.findall(WORD + "tc")):
        merge = cell.find(f"./{WORD}tcPr/{WORD}hMerge")
        if merge is None:
            leader = None
            continue
        kind = merge.get(WORD + "val", "continue")
        span = _positive_word_int(cell.find(f"./{WORD}tcPr/{WORD}gridSpan"), 1, "gridSpan")
        properties = cell.find(WORD + "tcPr")
        if properties is None:
            raise ConversionError("Horizontal merge has no cell properties")
        properties.remove(merge)
        if kind == "restart":
            leader, width = cell, span
        elif kind == "continue" and leader is not None:
            if (
                _reference.plain_text(_ooxml.word_text(cell))
                or cell.find(f".//{WORD}drawing") is not None
                or cell.find(f".//{WORD}pict") is not None
                or cell.find(f".//{WORD}tbl") is not None
                or cell.find(f".//{WORD}bookmarkStart") is not None
            ):
                raise ConversionError("Horizontal merge continuation contains retained content")
            previous_merge = leader.find(f"./{WORD}tcPr/{WORD}vMerge")
            current_merge = cell.find(f"./{WORD}tcPr/{WORD}vMerge")
            previous_kind = (
                previous_merge.get(WORD + "val", "continue") if previous_merge is not None else None
            )
            current_kind = (
                current_merge.get(WORD + "val", "continue") if current_merge is not None else None
            )
            if previous_kind != current_kind:
                raise ConversionError("Horizontal merge has incompatible vertical spans")
            width += span
            leader_properties = leader.find(WORD + "tcPr")
            if leader_properties is None:
                raise ConversionError("Horizontal merge start has no cell properties")
            grid_span = leader_properties.find(WORD + "gridSpan")
            if grid_span is None:
                grid_span = ET.SubElement(leader_properties, WORD + "gridSpan")
            grid_span.set(WORD + "val", str(width))
            row.remove(cell)
        else:
            raise ConversionError("Horizontal merge continuation has no matching start")


def _positive_word_int(
    node: ET.Element | None,
    default: int,
    label: str,
    *,
    minimum: int = 1,
) -> int:
    if node is None:
        return default
    value = node.get(WORD + "val", "")
    if not value.isdigit() or int(value) < minimum:
        raise ConversionError(f"Invalid Word {label}: {value!r}")
    return int(value)


def html_rows(table: ET.Element) -> list[ET.Element]:
    rows: list[ET.Element] = []
    for child in table:
        if child.tag == "tr":
            rows.append(child)
        elif child.tag in {"thead", "tbody", "tfoot"}:
            rows.extend(child.findall("tr"))
    return rows


def split_table_row(line: str) -> list[str] | None:
    stripped = line.strip()
    if not stripped.startswith("|") or not stripped.endswith("|"):
        return None
    cells: list[str] = []
    current: list[str] = []
    escaped = False
    for character in stripped[1:-1]:
        if character == "|" and not escaped:
            cells.append("".join(current))
            current = []
        else:
            current.append(character)
        # GFM keeps a pipe after a backslash in the cell, even after another backslash: a
        # cell writes TeX's \| as \\|.
        escaped = character == "\\"
    cells.append("".join(current))
    return cells


def compact_table_row(line: str) -> str:
    cells = split_table_row(line)
    if cells is None:
        return line
    # Only spaces go: the no-break spaces that indent a cell's first line stay.
    trimmed = [cell.strip(" ") for cell in cells]
    return "|" + "|".join(f" {cell} " if cell else " " for cell in trimmed) + "|"


def _table_text(value: str | None) -> str:
    # Whitespace becomes single spaces, except the no-break spaces that indent a line.
    text = re.sub(r"[^\S\u00a0]+", " ", value or "")
    escaped = re.sub(r"([\\`*_\[\]|])", r"\\\1", html.escape(text, quote=False))
    # Pandoc reads two tildes or more in a row as strikethrough, and writes one unescaped.
    return re.sub(r"~(?=~)|(?<=~)~", r"\\~", escaped)


# Emphasis tags, and the Markdown delimiters and HTML tag that write them.
_EMPHASIS = {
    "strong": ("**", "strong"),
    "b": ("**", "strong"),
    "em": ("*", "em"),
    "i": ("*", "em"),
    "del": ("~~", "del"),
}
_HTML_ONLY = frozenset({"sub", "sup", "mark", "u", "ruby", "rp", "rt"})


def table_inline(
    node: ET.Element,
    *,
    table_cell: bool = True,
    header: bool = False,
    edges: tuple[str | None, str | None] = (None, None),
    open_delimiters: frozenset[str] = frozenset(),
) -> str | None:
    """Markdown for *node*, or None when it needs HTML; in a *header* cell, a line break,
    which Word authors use to narrow a column, is a space, so that the renderer wraps it. In
    a pipe-table cell, *table_cell*, pipes are escaped, even in code spans and link titles.

    *edges* are the characters written around the node's content, None at a line's start or
    end, and *open_delimiters* the emphasis delimiters open around it: emphasis that Markdown
    would not read as such there is written in HTML, as in prose (see transforms).
    """
    if node.tag == "br":
        # Markdown's line break would end a pipe-table row, and the paragraphs of a caption
        # or an HTML cell are written on one line too.
        return " " if header else "<br>"
    if node.tag == "img":
        if set(node.attrib) - {"src", "alt"}:
            return None
        return f"![{_media.escape_image_alt_text(node.get('alt', ''))}]({node.get('src', '')})"
    if node.tag == "a" and set(node.attrib) - {"href", "title"}:
        return None
    if node.tag == "code":
        if node.attrib or len(node):
            return None
        text = node.text or ""
        if "\n" in text or "\r" in text:
            return None
        return _reference.code_span(text, table_cell=table_cell) if text else ""
    if node.tag in _EMPHASIS and node.attrib:
        return None
    parts = [_table_text(node.text)]
    emphasis: list[int] = []
    for child in node:
        delimiter = _EMPHASIS[child.tag][0][0] if child.tag in _EMPHASIS else None
        if delimiter is not None:
            emphasis.append(len(parts))
            context, around = (delimiter, delimiter), open_delimiters | {delimiter}
        elif child.tag == "a":
            # Markdown reads the emphasis in link text on its own.
            context, around = ("[", "]"), frozenset[str]()
        elif child.tag in _HTML_ONLY:
            context, around = (">", "<"), open_delimiters
        else:
            context, around = (None, None), open_delimiters
        rendered = table_inline(
            child, table_cell=table_cell, header=header, edges=context, open_delimiters=around
        )
        if rendered is None:
            return None
        tail = _table_text(child.tail)
        # Pandoc writes a new line after a line break, which is not a space in Word.
        parts.extend((rendered, tail.lstrip(" ") if child.tag == "br" else tail))
    for index in emphasis:
        child = node[(index - 1) // 2]
        marker, tag = _EMPHASIS[child.tag]
        inner = parts[index][len(marker) : -len(marker)]
        if not inner:
            continue
        ahead, behind = "".join(parts[:index]), "".join(parts[index + 1 :])
        previous, following = ahead[-1:] or None, behind[:1] or None
        left = edges[0] if previous is None else previous
        right = edges[1] if following is None else following
        delimiter = marker[0]
        tilde, nested = delimiter == "~", delimiter in open_delimiters
        beside = {previous, following} | ({left, right, inner[0], inner[-1]} if tilde else set())
        if (
            delimiter in beside
            or (tilde and nested)
            or not _syntax.emphasis_delimits(left, inner[0], inner[-1], right, nested=nested)
            # GitHub looks past the tildes beside a delimiter.
            or not _syntax.emphasis_delimits(
                ahead.rstrip("~")[-1:] or edges[0],
                inner.lstrip("~")[:1] or delimiter,
                inner.rstrip("~")[-1:] or delimiter,
                behind.lstrip("~")[:1] or edges[1],
                nested=nested,
            )
        ):
            parts[index] = f"<{tag}>{inner}</{tag}>"
    content = "".join(parts)
    if node.tag in _EMPHASIS:
        marker = _EMPHASIS[node.tag][0]
        return f"{marker}{content}{marker}"
    if node.tag == "a":
        target = html.escape(_reference.encoded_uri(node.get("href", "")), quote=False)
        # In a title, a backslash escapes the character after it, even the closing quote.
        title = html.escape(node.get("title") or "", quote=True).replace("\\", r"\\")
        if table_cell:
            # A pipe-table cell ends at any pipe without a backslash before it, even in a title.
            title = title.replace("|", r"\|")
        suffix = f' "{title}"' if title else ""
        return f"[{content}]({target}{suffix})"
    if node.tag in _HTML_ONLY:
        # Markdown has no syntax for these, so they stay HTML tags around Markdown text, as
        # Pandoc writes them in prose; every Markdown renderer reads them in a table cell.
        return None if node.attrib else f"<{node.tag}>{content}</{node.tag}>"
    # Callers wrap inline content, such as a list item's, in a span.
    if node.tag in {"p", "td", "th", "caption", "span"} and not node.attrib:
        return content
    return None


def _unwrap_html_child(parent: ET.Element, child: ET.Element) -> None:
    position = list(parent).index(child)
    text = child.text or ""
    if position:
        previous = parent[position - 1]
        previous.tail = (previous.tail or "") + text
    else:
        parent.text = (parent.text or "") + text
    replacements = list(child)
    parent[position : position + 1] = replacements
    if replacements:
        replacements[-1].tail = (replacements[-1].tail or "") + (child.tail or "")
    elif position:
        previous = parent[position - 1]
        previous.tail = (previous.tail or "") + (child.tail or "")
    else:
        parent.text = (parent.text or "") + (child.tail or "")


def _table_presentation(table: ET.Element) -> ET.Element:
    root = copy.deepcopy(table)
    for node in root.iter():
        for attribute in (
            "style",
            "class",
            "width",
            "height",
            "border",
            "cellpadding",
            "cellspacing",
            "valign",
            "bgcolor",
            "align",
            "id",
        ):
            node.attrib.pop(attribute, None)
        if node.tag == "a":
            node.attrib.pop("name", None)
    for parent in reversed(list(root.iter())):
        for child in list(parent):
            if child.tag == "colgroup":
                parent.remove(child)
            elif (child.tag == "a" and "href" not in child.attrib) or (
                child.tag == "span" and not child.attrib
            ):
                _unwrap_html_child(parent, child)
    return root


_CELL_BULLET = "\u2022"


def _cell_lines(cell: ET.Element, *, header: bool = False) -> tuple[str | None, str | None]:
    """Render a cell of paragraphs and lists as lines joined with <br>, or with spaces in a
    *header* cell, or give the reason not.

    A pipe-table cell cannot hold a list, so each list item becomes a line that starts with
    a bullet or its number (Word's letters and Roman numerals become numbers, as elsewhere),
    and each further paragraph of the item a line without one. Only one-level lists
    qualify; nested lists keep the table HTML.
    """
    if (cell.text or "").strip() or any((child.tail or "").strip() for child in cell):
        return None, "mixed block and inline cell content"
    lines: list[str] = []
    for child in cell:
        if child.tag == "p":
            rendered = table_inline(child, header=header)
            if rendered is None:
                return None, "unsupported cell content"
            lines.append(rendered.strip(" "))
            continue
        if child.tag not in {"ul", "ol"} or set(child.attrib) - {"start", "type"}:
            return None, "unsupported block or inline cell content"
        try:
            number = int(child.get("start", "1"))
        except ValueError:
            return None, "unsupported block or inline cell content"
        for item in child:
            if item.tag != "li" or item.attrib or (item.tail or "").strip():
                return None, "unsupported block or inline cell content"
            if any(node.tag in {"ul", "ol"} for node in item.iter() if node is not item):
                return None, "nested list in a cell"
            paragraphs = [node for node in item if node.tag == "p"]
            if paragraphs and (
                len(paragraphs) != len(item)
                or (item.text or "").strip()
                or any((node.tail or "").strip() for node in paragraphs)
            ):
                return None, "unsupported block or inline cell content"
            marker = _CELL_BULLET if child.tag == "ul" else f"{number}."
            number += 1
            for position, content in enumerate(paragraphs or [item]):
                inline = copy.deepcopy(content)
                inline.tag = "span"
                inline.attrib.clear()
                rendered = table_inline(inline, header=header)
                if rendered is None:
                    return None, "unsupported cell content"
                prefix = "" if position else f"{marker} "
                lines.append(f"{prefix}{rendered.strip(' ')}".rstrip(" "))
    return (" ".join(filter(None, lines)) if header else "<br>".join(lines)), None


def _without_quotes(cell: ET.Element) -> ET.Element:
    """A copy of *cell* in which each block quote of paragraphs is replaced by them.

    Pandoc reads an indented Word paragraph as a block quote, which a pipe-table cell cannot
    hold; in a cell, the indent is all that it adds.
    """
    result = copy.deepcopy(cell)
    while True:
        quote = next(
            (
                (parent, child)
                for parent in result.iter()
                for child in parent
                if child.tag == "blockquote"
                and not child.attrib
                and len(child)
                and not (child.text or "").strip()
                and all(
                    node.tag in {"p", "blockquote"} and not (node.tail or "").strip()
                    for node in child
                )
            ),
            None,
        )
        if quote is None:
            return result
        _unwrap_html_child(*quote)


def _cell_markdown(rendered: str, *, header: bool) -> str:
    """A cell without the empty lines that empty Word paragraphs or a trailing line break
    leave at its start or end; a header cell's spaces are single, outside code, and its
    lines, which become one, keep no indent."""
    rendered = re.sub(r"^(?:\s*<br>)+|(?:<br>\s*)+$", "", rendered.strip(" ")).strip(" ")
    if header:
        rendered = _syntax.transform_outside_inline_code(
            rendered, lambda text: re.sub(r"[ \u00a0]{2,}", " ", text)
        ).strip(" ")
    return rendered


def _pipe_table(root: ET.Element) -> tuple[str | None, str | None]:
    if len(list(root.iter("table"))) != 1:
        return None, "nested table"
    source_rows = html_rows(root)
    if not source_rows:
        return None, "empty table"
    expected = len(source_rows[0])
    if not expected:
        return None, "zero-cell row"
    rendered_rows: list[list[str]] = []
    for row in source_rows:
        # The first row is the pipe table's header; a table's only row is content.
        header = not rendered_rows and len(source_rows) > 1
        if row.attrib or len(row) != expected:
            return None, "unequal or structurally annotated rows"
        rendered_cells: list[str] = []
        for source_cell in row:
            if source_cell.tag not in {"th", "td"} or any(
                source_cell.get(attribute, "1") != "1" for attribute in ("rowspan", "colspan")
            ):
                return None, "merged cells"
            if set(source_cell.attrib) - {"rowspan", "colspan"}:
                return None, "semantic cell attributes"
            cell = _without_quotes(source_cell)
            if len(cell) and all(child.tag == "p" for child in cell):
                if (cell.text or "").strip() or any((child.tail or "").strip() for child in cell):
                    return None, "mixed block and inline cell content"
                paragraphs = [table_inline(child, header=header) for child in cell]
                if any(value is None for value in paragraphs):
                    return None, "unsupported cell content"
                lines = [value.strip(" ") for value in paragraphs if value is not None]
                rendered = " ".join(filter(None, lines)) if header else "<br>".join(lines)
            elif any(child.tag in {"ul", "ol"} for child in cell):
                rendered, reason = _cell_lines(cell, header=header)
                if rendered is None:
                    return None, reason
            else:
                temporary = copy.deepcopy(cell)
                temporary.attrib.clear()
                rendered = table_inline(temporary, header=header)
            if rendered is None or "\n" in rendered:
                return None, "unsupported block or inline cell content"
            rendered_cells.append(_cell_markdown(rendered, header=header))
        rendered_rows.append(rendered_cells)
    if not any(rendered_rows[0]):
        # GFM readers discard an entirely blank pipe-table header.
        return None, "blank first row cannot be retained as a GFM header"
    captions: list[str] = []
    for caption in root.findall("caption"):
        text = table_inline(caption, table_cell=False)
        if text is None:
            return None, "unsupported caption content"
        captions.append(_paragraph_start(text))
    rows = [rendered_rows[0], ["---"] * expected, *rendered_rows[1:]]
    # GFM keeps a pipe right after a backslash in the cell, so a space comes before each pipe.
    rendered = "\n".join(compact_table_row("| " + " | ".join(row) + " |") for row in rows) + "\n"
    if captions:
        rendered = "\n\n".join(captions) + "\n\n" + rendered
    return rendered, None


def _paragraph_start(text: str) -> str:
    """*text*, written as a paragraph of its own, with what would make it a heading, a list
    item or a horizontal rule escaped."""
    text = re.sub(r"^( {0,3})(#{1,6}|[-+])(?=\s|$)", r"\1\\\2", text)
    text = re.sub(r"^( {0,3}\d{1,9})([.)])(?=\s)", r"\1\\\2", text)
    if re.fullmatch(r" {0,3}(?:-\s*){3,}", text):
        text = text.replace("-", r"\-", 1)
    return text


_BLOCKS = frozenset(
    {
        *("blockquote", "caption", "dd", "div", "dl", "dt", "figcaption", "figure", "hr"),
        *("h1", "h2", "h3", "h4", "h5", "h6", "li", "ol", "p", "pre", "ul"),
        *("table", "tbody", "td", "tfoot", "th", "thead", "tr"),
    }
)


def _note_paragraphs(
    table: ET.Element, notes: re.Pattern[str]
) -> tuple[dict[str, str], dict[str, int]]:
    """Replace each paragraph of *table* that refers to a note, by a placeholder of *notes*
    with the note's number as its group, with a marker; return the Markdown of each paragraph
    by its marker, and the placeholders that Markdown cannot write, with their numbers.

    A paragraph is a <p>, or the text and inline elements that start a cell or a list item.
    A heading is not one: Markdown would make it a heading of the page.
    """
    parents = {child: parent for parent in table.iter() for child in parent}
    references: dict[ET.Element, list[re.Match[str]]] = {}
    for element in table.iter():
        block = element
        while block.tag not in _BLOCKS:
            block = parents[block]
        texts = [element.text, *(child.tail for child in element)]
        if found := [match for text in texts for match in notes.finditer(text or "")]:
            references.setdefault(block, []).extend(found)
    token = "DOCXTOMDPARAGRAPH" + uuid.uuid4().hex.upper()
    paragraphs: dict[str, str] = {}
    kept: dict[str, int] = {}
    for block, matches in references.items():
        run: ET.Element | None = None
        count = 0
        if block.tag == "p" and not (block.tail or "").strip():
            run, count = block, len(block)
        elif block.tag in {"td", "th", "li"}:
            count = min(
                (index for index, child in enumerate(block) if child.tag in _BLOCKS),
                default=len(block),
            )
            run = ET.Element("span")
            run.text = block.text
            run.extend(copy.deepcopy(child) for child in block[:count])
        markdown = None if run is None else table_inline(run, table_cell=False)
        if markdown is not None:
            markdown = _paragraph_start(markdown.strip(" "))
            # Pandoc's writer would make a reference and a colon that start it a definition.
            if (start := notes.match(markdown)) and markdown[start.end() :].startswith(":"):
                markdown = None
        # A reference after a block in a cell or list item is not in the paragraph that starts it.
        held = 0 if run is None else len(notes.findall("".join(run.itertext())))
        if markdown is None or held != len(matches):
            kept.update((match.group(0), int(match.group(1))) for match in matches)
            continue
        marker = f"{token}P{len(paragraphs)}X"
        paragraphs[marker] = markdown
        block.text = marker
        del block[:count]
        if block.tag == "p":
            _unwrap_html_child(parents[block], block)
    return paragraphs, kept


def render_source_table(table: ET.Element, notes: re.Pattern[str] | None = None) -> TableRendering:
    """*table*, Pandoc's HTML of a Word table, as a pipe table, or else as minimal HTML.

    Markdown reads no footnote reference in HTML, so each paragraph that refers to a note, by
    a placeholder of *notes*, is written as Markdown, between blank lines. A reference that no
    such paragraph can hold keeps its placeholder, and the rendering lists it.
    """
    cleaned = _table_presentation(table)
    omitted = _reference.omit_empty_list_items(cleaned)
    markdown, reason = _pipe_table(cleaned)
    if markdown is not None:
        return TableRendering(markdown, True, omitted=omitted)
    _unwrap_single_paragraphs(cleaned)
    paragraphs: dict[str, str] = {}
    kept: dict[str, int] = {}
    if notes is not None:
        paragraphs, kept = _note_paragraphs(cleaned, notes)
    _literal_dollars(cleaned)
    # A blank line, even one of spaces or tabs, ends HTML in Markdown. The HTML's own, as in
    # code, are written as Pandoc writes those of raw HTML.
    text = re.sub(r"\n([ \t]*)\n", r"\n\1&#10;", _reference.html_element(cleaned) + "\n")
    # md-to-html's reader looks for math past the tags.
    text = text.replace("<span>$</span>", "<span>&#36;</span>")
    for marker, paragraph in paragraphs.items():
        text = re.sub(rf"\n*{marker}\n*", marker, text).replace(marker, f"\n\n{paragraph}\n\n")
    return TableRendering(text, False, reason, omitted, tuple(kept.items()))


# Two dollar signs that GitHub could read as math between them. It never does in $5 and $10,
# where a digit follows the second.
_DOLLARS = re.compile(r"\$\S.*\$(?!\w)", re.DOTALL)


def _literal_dollars(table: ET.Element) -> None:
    """Put the typed dollar signs of *table*, written as HTML, each in a <span>, as GitHub's
    documentation advises, where GitHub would read them as math or as part of an equation.
    render_source_table writes each as a character reference."""

    def spans(text: str | None) -> tuple[str | None, list[ET.Element]]:
        if not text or "$" not in text or not (_PLACEHOLDER in text or _DOLLARS.search(text)):
            return text, []
        first, *rest = text.split("$")
        found: list[ET.Element] = []
        for tail in rest:
            span = ET.Element("span")
            span.text, span.tail = "$", tail
            found.append(span)
        return first, found

    stack = [table]
    while stack:
        node = stack.pop()
        if node.tag in {"code", "pre"}:
            continue
        children = list(node)
        stack.extend(children)
        node.text, inserted = spans(node.text)
        for child in children:
            child.tail, following = spans(child.tail)
            inserted += [child, *following]
        node[:] = inserted


def _unwrap_single_paragraphs(table: ET.Element) -> None:
    """Write each cell that holds one paragraph without its <p>, as a Markdown table's cells
    are; the paragraphs of a cell with more blocks stay."""
    cells = [node for node in table.iter() if node.tag in {"td", "th"} and len(node) == 1]
    for cell in cells:
        paragraph = cell[0]
        if (
            paragraph.tag == "p"
            and not paragraph.attrib
            and not (cell.text or "").strip()
            and not (paragraph.tail or "").strip()
        ):
            cell.text, paragraph.tail = None, None
            _unwrap_html_child(cell, paragraph)


_TABLE_ID = "docx-to-md-table-"
# Content of table cells that Pandoc's HTML cannot carry into a pipe table, held as a
# placeholder until the Markdown is written.
_PLACEHOLDER = "DOCXTOMDCELL"
NOTE_AFTER_TABLE = "footnote in a table kept as HTML; written after the table"


@dataclass
class TableCounts:
    tables: int = 0
    html_tables: int = 0
    multiline_tables: int = 0
    # The text of each placeholder in the Markdown, such as a cell's math.
    placeholders: dict[str, str] = field(default_factory=dict[str, str])
    # Each table that refers to notes by letters, which follow it, with their numbers and
    # letters.
    notes_after: list[tuple[_tree.Element, tuple[tuple[int, str], ...]]] = field(
        default_factory=list[tuple[_tree.Element, tuple[tuple[int, str], ...]]]
    )

    def restore(self, markdown: str) -> str:
        for placeholder, value in self.placeholders.items():
            markdown = markdown.replace(placeholder, value)
        return markdown


def _letter(index: int) -> str:
    """The label of the *index*th note, from 0, that follows a table on the page: a to z,
    then aa, ab and on."""
    letters = ""
    index += 1
    while index:
        index, remainder = divmod(index - 1, 26)
        letters = chr(ord("a") + remainder) + letters
    return letters


def _math(tex: str, display: bool, math: MathSyntax) -> str:
    if math == "github":
        return f"$`{tex}`$"
    return f"$${tex}$$" if display else f"${tex}$"


def render_tables(
    blocks: list[JSONValue],
    pandoc: str,
    api: JSONValue,
    math: MathSyntax,
    report: TransformReport,
    notes: re.Pattern[str] | None = None,
    counts: TableCounts | None = None,
) -> TableCounts:
    """Write each table that is not in another table as a pipe table or minimal HTML, and
    return the counts, in *counts* if given.

    Pandoc writes the tables as HTML in one run, and render_source_table makes each one
    Markdown when Markdown can hold it, with its references to *notes*, which are
    placeholders, as footnotes. A reference that HTML keeps is a letter instead, a, b and on
    down the page, which no footnote's number can be. A table it cannot render is left to
    Pandoc's GFM writer, without Word's column widths.
    """
    counts = TableCounts() if counts is None else counts
    found = [
        element
        for element in _tree.walk(blocks, skip=frozenset({"Table"}))
        if element["t"] == "Table"
    ]
    if not found:
        return counts
    token = _PLACEHOLDER + uuid.uuid4().hex.upper()

    def inline(element: _tree.Element) -> list[_tree.Element]:
        if element["t"] != "Math":
            return [element]
        kind, tex = _tree.items(element["c"])
        placeholder = f"{token}M{len(counts.placeholders)}X"
        display = _tree.tag(kind) == "DisplayMath"
        counts.placeholders[placeholder] = _math(_tree.text(tex), display, math)
        return [_tree.string(placeholder)]

    for table in found:
        _tree.rewrite(table, inline=inline)
    wrapped: list[JSONValue] = [
        _tree.element("Div", [_tree.attributes(f"{_TABLE_ID}{index}"), [table]])
        for index, table in enumerate(found)
    ]
    renderings: dict[int, TableRendering] = {}
    # Every table reaches the Markdown, even when Pandoc's HTML of them cannot be read.
    counts.tables += len(found)
    with transform(report, "tables"):
        written = _tree.write(
            _tree.document(wrapped, api), pandoc, "html5+empty_paragraphs", "Rendering Word tables"
        )
        holders = {node.get("id", ""): node for node in _reference.parse_html(written).iter("div")}
        for number in range(1, len(found) + 1):
            holder = holders.get(f"{_TABLE_ID}{number - 1}")
            try:
                if holder is None or (source := holder.find("table")) is None:
                    raise ConversionError("Pandoc wrote no HTML for the table")
                renderings[number] = render_source_table(source, notes)
            except (ConversionError, ValueError, RecursionError) as error:
                report.skipped_error(
                    "tables", error, f"table {number}", "; written as Pandoc writes it"
                )

    lettered = 0
    for number, table in enumerate(found, 1):
        rendered = renderings.get(number)
        if rendered is None:
            for spec in _tree.items(_tree.items(table["c"])[2]):
                _tree.items(spec)[1] = _tree.element("ColWidthDefault")
            if notes is None or not any(
                node["t"] == "Str" and notes.search(_tree.text(node["c"]))
                for node in _tree.walk(table)
            ):
                continue
            # Ask the writer rather than guessing which tables it will write as raw HTML.
            value = _tree.write(
                _tree.document([table], api), pandoc, _tree.gfm_writer(math), "Writing a Word table"
            ).rstrip("\n")
            kept = (
                tuple((match[0], int(match[1])) for match in notes.finditer(value))
                if value.startswith("<table")
                else ()
            )
        else:
            value, kept = rendered.text.rstrip("\n"), rendered.notes
            report.applied("lists", "empty Word list item(s) omitted", rendered.omitted)
        if rendered is not None and rendered.markdown:
            # GFM ends a cell at any pipe without a backslash before it, even in an
            # equation; the rows follow the caption, if any.
            rows = value.rsplit("\n\n", 1)[-1]
            for placeholder in set(re.findall(re.escape(token) + r"M\d+X", rows)):
                written = counts.placeholders[placeholder]
                counts.placeholders[placeholder] = written.replace("|", r"\|")
            counts.multiline_tables += "<br>" in value
            report.applied("tables", "Markdown")
        elif rendered is not None:
            counts.html_tables += 1
            report.warn(
                f"Table {number} remains HTML: {rendered.reason}",
                kind=f"table kept as HTML: {rendered.reason}",
                section="markdown",
            )
            report.applied("tables", "HTML")
        labels: list[tuple[int, str]] = []
        for placeholder, note in kept:
            label = _letter(lettered)
            lettered += 1
            labels.append((note, label))
            value = value.replace(placeholder, f"<sup>{label}</sup>")
            report.warn(
                f"Table {number} remains HTML: footnote {note} written after it, as {label}",
                kind=NOTE_AFTER_TABLE,
                section="markdown",
            )
        table.clear()
        # Either is GFM: a pipe table, or HTML with paragraphs of Markdown in it.
        table.update(_tree.raw_block("gfm", value))
        if labels:
            counts.notes_after.append((table, tuple(labels)))
    return counts
