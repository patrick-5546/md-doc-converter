"""Literal text serialization for converter-generated Markdown tables."""

import html
import re
import unicodedata


def _letter_or_digit(character: str) -> bool:
    """Whether Pandoc, too, reads *character*, if any, as a letter or digit.

    Pandoc's Unicode is older than Python's, and Pandoc reads a letter that it does not know
    as a symbol. A letter or digit of Unicode 3.2 that still is one is a letter or digit to
    both; a later one may be written with an escape that it does not need.
    """
    return (
        character != ""
        and unicodedata.category(character)[0] in "LN"
        and unicodedata.ucd_3_2_0.category(character)[0] in "LN"
    )


def literal_cell(text: str) -> str:
    """Keep cell contents literal while retaining compact, readable Markdown."""

    def _escape_closing_underscore(match: re.Match[str]) -> str:
        following = match.string[match.end() : match.end() + 1]
        return "_" if _letter_or_digit(following) else "\\_"

    text = text.strip().replace("\r\n", "\n").replace("\r", "\n").replace("\t", " ")
    text = html.escape(text, quote=False)
    text = re.sub(r"([\\`*|\[\]~$])", r"\\\1", text)
    # Escape possible closing delimiters, not leading/intra-word signal underscores.
    text = re.sub(r"_", _escape_closing_underscore, text)
    # An emoji code, such as :smile:. GitHub shows an emoji even so.
    text = re.sub(r":(?=[\w+-]+:)", lambda match: "\\" + match[0], text)
    return text.replace("\n", "<br>")


def table_row(cells: list[str]) -> str:
    """Render escaped cells with one space on either side of nonempty values."""
    return "|" + "|".join(f" {cell} " if cell else " " for cell in cells) + "|"


def trim_empty_edges(rows: list[list[str]]) -> list[list[str]]:
    """*rows* without the empty rows above and below the cells that hold text, and without the
    empty columns left and right of them. A cell is empty when it is ""; rows may differ in
    length."""
    filled = [row for row in rows if any(row)]
    if not filled:
        return []
    top = next(index for index, row in enumerate(rows) if any(row))
    bottom = len(rows) - next(index for index, row in enumerate(reversed(rows)) if any(row))
    left = min(next(index for index, cell in enumerate(row) if cell) for row in filled)
    right = max(max(index for index, cell in enumerate(row) if cell) for row in filled) + 1
    return [row[left:right] for row in rows[top:bottom]]


def table_page(rows: list[list[str]], *, title: str, source: str, command: str) -> str:
    """The page that *command* writes from *source*, with *rows* as its table.

    The page has *title*, as text, as its heading, a note that it is generated, and the table,
    whose first row is its header. Short rows are padded. A row wider than the header raises
    ValueError, naming the row by its number, rather than losing cells.
    """
    header, *data = rows
    lines = [
        f"# {literal_cell(title)}",
        "",
        (
            f"> Generated from {literal_cell(source)} using md-doc-converter ({command}) "
            "— do not manually modify"
        ),
        "",
        table_row([literal_cell(cell) for cell in header]),
        table_row(["---"] * len(header)),
    ]
    for number, row in enumerate(data, 2):
        if len(row) > len(header):
            raise ValueError(
                f"row {number} has {len(row)} cells but the header has {len(header)}; "
                "refusing to discard data"
            )
        cells = row + [""] * (len(header) - len(row))
        lines.append(table_row([literal_cell(cell) for cell in cells]))
    return "\n".join(lines) + "\n"
