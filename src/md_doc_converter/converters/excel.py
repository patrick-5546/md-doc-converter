"""Convert each worksheet of an Excel workbook to a Markdown page or a CSV file, as
docs/excel-and-csv.md describes.

openpyxl reads the workbook read-only with data_only=True, so a formula's cell holds the value
that Excel saved with it, and only the cells that the workbook stores are read, less those that
hold nothing. A worksheet's cells become the rows that csv.writer writes, so that excel-to-md's
table is, but for its links, the one that csv-to-md writes from excel-to-csv's file;
markdown/tables.py writes the page.
"""

import argparse
import csv
import datetime
import io
import ntpath
import operator
import re
import sys
import unicodedata
import warnings
import zipfile
import zlib
from collections.abc import Callable, Iterable, Iterator, Sequence
from decimal import ROUND_HALF_UP, Decimal, localcontext
from pathlib import Path
from typing import TYPE_CHECKING, NamedTuple, Protocol, cast
from xml.etree import ElementTree as ET

from md_doc_converter import gitignore
from md_doc_converter.console import Console, activated, active, plural
from md_doc_converter.converters import folders, outputs
from md_doc_converter.converters.packages import Reader, TooLarge, is_compound_file, too_large
from md_doc_converter.markdown.tables import LinkedText, table_page

if TYPE_CHECKING:
    from openpyxl.cell.cell import Cell, MergedCell
    from openpyxl.styles.cell_style import StyleArray
    from openpyxl.workbook.workbook import Workbook
    from openpyxl.worksheet._read_only import ReadOnlyWorksheet
    from openpyxl.worksheet.cell_range import CellRange

# The workbooks that a folder input holds. A template, which openpyxl reads too, has no data.
_WORKBOOKS = (".xlsx", ".xlsm")
# The most empty cells that a worksheet's table may have. Each takes memory and room on the page,
# but none in the workbook, so a small file could otherwise use up the memory.
_MAX_EMPTY_CELLS = 5_000_000
# Excel's General format shows a number in at most 11 characters, besides a minus sign.
_GENERAL_WIDTH = 11
# A piece of the text around a number in its format: quoted text, the character after a
# backslash, a bracket, such as a currency's, a space as wide as the character after _, the
# character after *, which fills the cell, or a character that needs no quotes.
_AROUND = r"""(?s:"[^"]*"|\\.|\[[^\]]*\]|[_*].|[-$+/():!^&'`~{}<>=%\s]|[^\x00-\x7f])"""
# The number formats written as Excel shows them: General, digits with an exponent, or digits
# with or without a thousands separator, leading zeros and decimals, with that text around them.
# Others are written as General, and reported.
_NUMBER = re.compile(
    rf"(?P<before>{_AROUND}*)"
    r"(?:(?P<general>(?i:General))|0(?:\.(?P<places>0+))?(?P<exponent>E\+00)"
    r"|(?P<group>[#,]*)(?P<zeros>0+(?:\.(?P<decimals>0+))?))"
    rf"(?P<after>{_AROUND}*)"
)
# The condition of a format section, such as [<1], which chooses the numbers that it shows.
_CONDITION = re.compile(
    r"\[(?P<comparison><>|<=|>=|<|>|=)(?P<limit>-?(?:\d+\.?\d*|\.\d+)(?:E[+-]?\d+)?)\]",
    re.IGNORECASE,
)
_COMPARISONS = {
    "<": operator.lt,
    "<=": operator.le,
    ">": operator.gt,
    ">=": operator.ge,
    "=": operator.eq,
    "<>": operator.ne,
}
# The color or condition of a format section, such as [Red], and a locale, such as [$-409],
# but not an elapsed time, such as [h].
_BRACKETS = re.compile(r"\[(?![hms]+\])[^\]]*\]", re.IGNORECASE)
# An elapsed-time format, such as [h]:mm:ss.
_DURATION = re.compile(r"\[(h+|m+|s+)\]((?::mm?)?(?::ss?)?)(?:\.(0{1,3}))?", re.IGNORECASE)
# A bracket that makes a format's first section one of elapsed time, such as [h] or [hhh];
# openpyxl finds only those of one or two letters.
_ELAPSED = re.compile(r"\[(?:h+|m+|s+)\]", re.IGNORECASE)
_UNIT_SECONDS = {"h": 3600, "m": 60, "s": 1}
# The decimals of a second in a time format, such as the .000 of hh:mm:ss.000, outside the
# quoted text, escaped characters and brackets of a format.
_SUBSECONDS = re.compile(r"\.(0{1,3})")
_LITERALS = re.compile(r'"[^"]*"|\\.|\[[^\]]*\]')
# The semicolon that ends a section of a number format, or what can hold another: quoted text,
# the character after a backslash, _ or *, and a bracket.
_SEPARATOR = re.compile(r';|"[^"]*"|[\\_*].|\[[^\]]*\]', re.DOTALL)
# What Windows and Azure DevOps wikis do not allow in a file name.
_UNSAFE = re.compile(r'[<>:"/\\|?*#\x00-\x1f\x7f-\x9f]')
# openpyxl warns, as it reads a worksheet, that it would leave out an extension that it cannot
# write, such as Excel's data validation lists, were the workbook saved; conversion only reads it.
_UNSAVED_EXTENSION = r".* extension is not supported and will be removed"
# A worksheet cell that holds nothing: its reference first, then attributes such as its style,
# and no value or formula, as Excel writes each of the 16,384 cells of a formatted row.
_EMPTY_CELL = re.compile(rb'<c r="[A-Z]{1,3}[0-9]{1,7}"(?:\s+[a-z]+="[^"<>]*")*\s*/>')
# A worksheet cell that does not give its reference first: one without attributes, or one such
# as <c s="1" r="B2">.
_UNREFERENCED_CELL = re.compile(rb'<c(?![\w:.-])(?! r=")')
_WORKSHEET_PART = re.compile(r"xl/worksheets/[^/]+\.xml")
# The addresses that a cell's link keeps in Markdown, unlike a file's or a javascript: one.
_WEB_OR_MAIL = re.compile(r"(?:https?|mailto):", re.IGNORECASE)
# The size of the pieces that a worksheet is read in to drop its empty cells.
_PIECE = 1 << 20
# The line that follows a worksheet's when Excel hides it; only the VBA editor shows a very
# hidden one again.
_HIDDEN = {"hidden": "Hidden in Excel", "veryHidden": "Very hidden in Excel"}


class Worksheet(NamedTuple):
    """A sheet's name, the text of its cells row by row, as LinkedText in a cell that links to a
    web or mail address, its state in Excel: visible, hidden, or veryHidden; and whether it is a
    chart sheet, which has no cells."""

    title: str
    rows: list[list[str]]
    state: str
    chart: bool = False


def _general(value: Decimal) -> str:
    """*value* as Excel's General format shows it: rounded to fit in 11 characters, or as a
    number like 1.23457E+11 when it does not fit, or is nearer zero than 0.0001 and would have to
    be rounded to fit."""
    if not value:
        return "0"
    sign, number = ("-" if value < 0 else ""), abs(value)
    exponent = number.adjusted()
    with localcontext() as context:
        context.rounding = ROUND_HALF_UP
        if -5 < exponent < _GENERAL_WIDTH:
            # The point and the digits before it, at least the 0 of 0.5, leave the decimals.
            decimals = max(_GENERAL_WIDTH - max(exponent + 1, 1) - 1, 0)
            text = format(number, f".{decimals}f")
            if "." in text:
                text = text.rstrip("0").rstrip(".")
            if text != "0" and len(text) <= _GENERAL_WIDTH:
                return sign + text
        elif exponent < 0:
            # Excel keeps 15 digits of a number, which leaves 0.00001 of 0.1 * 0.0001.
            text = format(Decimal(f"{number:.14E}").normalize(), "f")
            if len(text) <= _GENERAL_WIDTH:
                return sign + text
        mantissa, power = format(number, ".5E").split("E")
    if "." in mantissa:
        mantissa = mantissa.rstrip("0").rstrip(".")
    return f"{sign}{mantissa}E{int(power):+03d}"


def _sections(number_format: str) -> list[str]:
    """The sections of *number_format*, which semicolons separate."""
    # openpyxl gives the built-in accounting format, 44, without its semicolons.
    number_format = number_format.replace(")_(", ");_(")
    ends = [match.start() for match in _SEPARATOR.finditer(number_format) if match[0] == ";"]
    starts = [0, *(end + 1 for end in ends)]
    return [number_format[start:end] for start, end in zip(starts, [*ends, None], strict=True)]


def _condition(section: str) -> tuple[str, Decimal] | None:
    """The comparison and limit of *section*'s condition, such as [<1], if it has one outside
    quotes."""
    match = _CONDITION.search(re.sub(r'"[^"]*"', "", section))
    return (match["comparison"], Decimal(match["limit"])) if match else None


def _meets(value: Decimal, condition: tuple[str, Decimal] | None) -> bool:
    """Whether *value* meets *condition*, as every number meets none."""
    return condition is None or _COMPARISONS[condition[0]](value, condition[1])


def _negative_only(condition: tuple[str, Decimal]) -> bool:
    """Whether only negative numbers meet *condition*, such as [<0] or [=-1]."""
    comparison, limit = condition
    return (comparison == "<" and limit <= 0) or (comparison in {"<=", "="} and limit < 0)


def _section(value: Decimal, sections: list[str]) -> tuple[str, bool] | None:
    """The section of a number format, split into *sections*, that *value* is shown with, and
    whether Excel shows the value's minus sign with it; or None to write it as General.

    Without conditions, a format's first section is for every number when it is alone, else for
    positive numbers, and for zero unless a third section is. Excel shows a negative number with
    the second section, without its minus sign, and zero with the third. One without digits, such
    as the "-" of an accounting format, would hide the zero, which is written as General.

    When the first or second section has a condition, such as [<1], Excel shows a number with
    the first of the first three sections whose condition it meets. Without a condition, a first
    section has [>0], and a second one has [<0] if a third takes the other numbers. A number that
    none takes, which Excel shows as #####, is written as General. A section for negative
    numbers, such as one with [<0], shows them without their minus sign too.
    """
    conditions = [_condition(section) for section in sections[:2]]
    if not any(conditions):
        if value == 0 and len(sections) > 2:
            return (sections[2], True) if "0" in _LITERALS.sub("", sections[2]) else None
        if value < 0 and len(sections) > 1:
            return sections[1], False
        return sections[0], True
    first = conditions[0] or (">", Decimal(0))
    second = conditions[1] if len(conditions) > 1 else None
    if second is None and len(sections) > 2:
        second = ("<", Decimal(0))
    if _meets(value, first):
        index, signed = 0, not _negative_only(first)
    elif len(sections) > 1 and _meets(value, second):
        index = 1
        if second is not None:
            signed = not _negative_only(second)
        else:
            comparison, limit = first
            signed = comparison == "=" or (comparison in {">", ">="} and limit >= 0)
    elif len(sections) > 2:
        index, signed = 2, True
    else:
        return None
    return sections[index], signed


def _formatted(value: Decimal, number_format: str) -> str | None:
    """*value* as Excel shows it in the number format *number_format*, or None when the format's
    section for it cannot be read.

    A negative number that its section shows without its minus sign is written as General,
    unless the section has a minus sign of its own, as the second section of 0.00;-0.00 does.
    """
    # A last section with an @ is for text; a format of it alone shows a number as General does.
    *numeric, last = _sections(number_format)
    if "@" not in _LITERALS.sub("", last):
        numeric.append(last)
    chosen = _section(value, numeric or ["General"])
    if chosen is None:
        return _general(value)
    section, signed = chosen
    match = _NUMBER.fullmatch(section)
    if match is None:
        return None
    before, after = _text_around(match["before"]), _text_around(match["after"])
    # A hyphen that joins words, as in "-bit" after a number, is not a minus sign.
    if value < 0 and not signed and "-" not in re.sub(r"\b-\b", "", f"{before} 0{after}"):
        return _general(value)
    size = abs(value)
    if not match["general"]:
        # Each percent sign outside quotes multiplies the number by 100.
        size *= 100 ** re.findall(_AROUND, match["before"] + match["after"]).count("%")
    decimals = len(match["decimals"] or match["places"] or "")
    with localcontext() as context:
        context.rounding = ROUND_HALF_UP
        if match["general"]:
            number = _general(size)
        elif match["exponent"]:
            # Decimal writes zero with the exponent that it keeps, as 0.00E+2 for 0.
            if not value:
                number = format(0, f".{decimals}f") + "E+00"
            else:
                mantissa, power = format(size, f".{decimals}E").split("E")
                number = f"{mantissa}E{int(power):+03d}"
        else:
            # The shortest number has a digit for each of the format's zeros, as 10,000 has for
            # #,##00000. Python's width counts the separator too.
            group = "," if "," in match["group"] else ""
            shortest = format(Decimal(f"1{match['zeros'][1:]}"), f"{group}f")
            number = format(size, f"0{len(shortest)}{group}.{decimals}f")
    # Excel shows the minus sign before the text around the number, as in -€ 1.50, but none when
    # the number rounds to zero.
    shown = f"{before}{number}{after}".strip()
    return f"-{shown}" if value < 0 and signed and re.search(r"[1-9]", number) else shown


def _formatted_text(value: str, number_format: str) -> str | None:
    """*value* as Excel shows text in the number format *number_format*: with what is around each
    @ of its last section, less the spaces at the ends; or None when that cannot be read. A last
    section without an @ is for numbers, or would hide the text, which stays as it is."""
    section = _sections(number_format)[-1]
    pieces = re.findall(rf"@|{_AROUND}", section)
    if "@" not in pieces:
        return value
    if "".join(pieces) != section:
        return None
    shown = [value if piece == "@" else _text_around(piece) for piece in pieces]
    first, last = pieces.index("@"), len(pieces) - pieces[::-1].index("@")
    before, after = "".join(shown[:first]).lstrip(), "".join(shown[last:]).rstrip()
    return f"{before}{''.join(shown[first:last])}{after}"


def _text_around(text: str) -> str:
    """What *text*, around a number in its format, shows."""
    shown = ""
    for piece in re.findall(_AROUND, text):
        match piece[0]:
            case '"':
                shown += piece[1:-1]
            case "\\":
                shown += piece[1]
            case "[" if piece[1] == "$":
                # A currency's symbol, such as the € of [$€-2]; a locale, as in [$-409], has none.
                shown += piece[2:-1].partition("-")[0]
            case "_":
                shown += " "
            case "[" | "*":
                pass
            case _:
                shown += piece
    return shown


def _rounded(value: datetime.timedelta, decimals: int) -> datetime.timedelta:
    """*value*, which is not negative, rounded half up to *decimals* decimals of a second, as
    Excel rounds a time before it shows it: to the second when it shows no decimals."""
    step = datetime.timedelta(seconds=10**-decimals)
    return (value + step / 2) // step * step


def _duration(value: datetime.timedelta, number_format: str) -> str:
    """*value* as Excel shows it in an elapsed-time format, such as [h]:mm:ss, or in hours and
    minutes, with the seconds unless they are zero, in another, such as one with text.

    A negative duration has a minus sign, as in Excel's 1904 date system; the 1900 one, which
    Excel uses by default, shows ##### instead.
    """
    match = _DURATION.fullmatch(_BRACKETS.sub("", _sections(number_format)[0]).strip())
    fields = [match[1], *match[2].split(":")[1:]] if match else []
    units = "".join(field[0].lower() for field in fields)
    decimals = len(match[3] or "") if match else 0
    # The units that this reads come each before the next smaller one, with decimals after the
    # seconds.
    if not units or units not in "hms" or (decimals and not units.endswith("s")):
        seconds = _rounded(abs(value), 0) // datetime.timedelta(seconds=1)
        fields, decimals = (["h", "mm", "ss"] if seconds % 60 else ["h", "mm"]), 0
    seconds, fraction = divmod(_rounded(abs(value), decimals), datetime.timedelta(seconds=1))
    # The first unit counts the whole duration, and the others what is left of it.
    parts = [seconds // _UNIT_SECONDS[fields[0][0].lower()]]
    parts += [seconds // _UNIT_SECONDS[field[0].lower()] % 60 for field in fields[1:]]
    text = ":".join(f"{part:0{len(field)}d}" for part, field in zip(parts, fields, strict=True))
    if decimals:
        text += "." + f"{fraction.microseconds:06d}"[:decimals]
    return f"-{text}" if value < datetime.timedelta(0) else text


def _time(value: datetime.datetime | datetime.time, number_format: str) -> str:
    """*value*, a date and time or a time of day, as ISO 8601 writes it, rounded as Excel rounds
    it to the decimals of a second that *number_format* shows, and written with them."""
    section = _LITERALS.sub("", _sections(number_format)[0])
    decimals = max(map(len, _SUBSECONDS.findall(section)), default=0)
    moment = (
        value
        if isinstance(value, datetime.datetime)
        else datetime.datetime.combine(datetime.date.min, value)
    )
    midnight = datetime.datetime.combine(moment.date(), datetime.time())
    of_day = moment - midnight
    rounded = _rounded(of_day, decimals)
    # Excel's calendar ends on 9999-12-31, as datetime's does: a time that would round past it is
    # cut to the decimals instead.
    if rounded > datetime.datetime.max - midnight:
        step = datetime.timedelta(seconds=10**-decimals)
        rounded = of_day // step * step
    moment = midnight + rounded
    timespec = "milliseconds" if decimals else "seconds" if moment.second else "minutes"
    if not isinstance(value, datetime.datetime):
        text = moment.time().isoformat(timespec)
    elif decimals or moment.time() != datetime.time():
        text = moment.isoformat(" ", timespec)
    else:
        return moment.date().isoformat()
    # isoformat writes three decimals, and the rounding leaves zeros in those that the format
    # does not show.
    return text[: len(text) - 3 + decimals] if decimals else text


def _unread(cell: Cell | MergedCell, text: str, unread: dict[str, list[str]]) -> str:
    """*text*, which *cell* shows in the General format, noting in *unread* that its own cannot be
    read."""
    name = f"'{cell.parent.title}'!{cell.coordinate}"
    unread.setdefault(cell.number_format, []).append(name)
    return text


def _shown(cell: Cell | MergedCell, unread: dict[str, list[str]]) -> str:
    """The text of *cell*, as docs/excel-and-csv.md's "Cell contents" describes. When its number
    format cannot be read, its name, such as 'Pins'!B2, is added to *unread*, by format."""
    value = cell.value
    if value is None:
        return ""
    if isinstance(value, int | float) and not isinstance(value, bool):
        # The shortest decimal that is the float, which is what Excel rounds.
        number = Decimal(repr(value))
        text = _formatted(number, cell.number_format)
        return _unread(cell, _general(number), unread) if text is None else text
    if isinstance(value, datetime.timedelta):
        return _duration(value, cell.number_format)
    if isinstance(value, datetime.datetime | datetime.time):
        return _time(value, cell.number_format)
    if isinstance(value, datetime.date):
        return value.isoformat()
    # Excel takes TRUE and FALSE for text here.
    text = str(value).upper() if isinstance(value, bool) else str(value)
    # An error, such as #N/A, is shown as it is in any format.
    if "@" not in cell.number_format or cell.data_type == "e":
        return text
    formatted = _formatted_text(text, cell.number_format)
    return _unread(cell, text, unread) if formatted is None else formatted


def _cells(sheet: ReadOnlyWorksheet, unread: dict[str, list[str]]) -> list[list[str]]:
    """The text of *sheet*'s cells, row by row, as csv.writer writes them: an empty cell is "".
    The empty rows and columns around the cells that hold text are left out. `_shown` adds to
    *unread*.

    Only the cells that the workbook stores are read, not every cell of the worksheet's extent,
    which a formatted cell far from the others extends, and which Excel can save larger still.
    """
    from openpyxl.utils import get_column_letter

    sheet.reset_dimensions()
    shown: dict[tuple[int, int], str] = {}
    # openpyxl's type stubs give a read-only worksheet's rows the cells of a full one.
    for row in sheet.rows:
        for cell in row:
            if cell.value is not None and (text := _shown(cell, unread)):
                shown[cell.row, cell.column] = text
    if not shown:
        return []
    rows = [row for row, _column in shown]
    columns = [column for _row, column in shown]
    # Found once: in the comprehension, they would be found again from every cell for each row.
    first, last = min(columns), max(columns)
    top, bottom = min(rows), max(rows)
    if (bottom - top + 1) * (last - first + 1) - len(shown) > _MAX_EMPTY_CELLS:
        lowest = max(shown)
        rightmost = max(shown, key=operator.itemgetter(1))
        far = " and ".join(
            f"{get_column_letter(column)}{row}"
            for row, column in dict.fromkeys((lowest, rightmost))
        )
        raise ValueError(
            f"the text of worksheet {sheet.title!r} is too far apart, with more than "
            f"{_MAX_EMPTY_CELLS:,} empty cells between; clear its farthest cells, {far}, "
            "if they are strays"
        )
    for linked, address in _links(sheet):
        # A link can cover far more cells than hold text, even the whole worksheet.
        for row in range(max(linked.min_row, top), min(linked.max_row, bottom) + 1):
            for column in range(max(linked.min_col, first), min(linked.max_col, last) + 1):
                if text := shown.get((row, column)):
                    shown[row, column] = LinkedText(text, address)
    return [
        [shown.get((row, column), "") for column in range(first, last + 1)]
        for row in range(top, bottom + 1)
    ]


def _attributes(package: zipfile.ZipFile, part: str, name: str) -> Iterator[dict[str, str]]:
    """The attributes of each element *name* in the XML *part* of *package*, both named without
    their namespaces."""
    with package.open(part) as stream:
        for _event, element in ET.iterparse(stream):
            if element.tag.rpartition("}")[2] == name:
                yield {key.rpartition("}")[2]: value for key, value in element.items()}
            element.clear()


def _links(sheet: ReadOnlyWorksheet) -> Iterator[tuple[CellRange, str]]:
    """The cells and the address of each of *sheet*'s links to a web or mail address, which
    openpyxl does not read in a read-only worksheet."""
    from openpyxl.packaging.relationship import get_rels_path
    from openpyxl.worksheet.cell_range import CellRange

    # openpyxl keeps these two outside its API.
    package: zipfile.ZipFile | None = getattr(sheet.parent, "_archive", None)
    part: str = getattr(sheet, "_worksheet_path", "")
    relationships = get_rels_path(part)
    if package is None or relationships not in package.namelist():
        return
    addresses = {
        relationship["Id"]: relationship["Target"]
        for relationship in _attributes(package, relationships, "Relationship")
        if _WEB_OR_MAIL.match(relationship["Target"])
    }
    if not addresses:
        return
    for link in _attributes(package, part, "hyperlink"):
        if address := addresses.get(link.get("id", "")):
            fragment = link.get("location")
            yield CellRange(link["ref"]), f"{address}#{fragment}" if fragment else address


def _pieces(blocks: Iterable[bytes]) -> list[bytes]:
    """The bytes of *blocks* in pieces of about a block each, each but the last ending with ">",
    so that each piece can be searched alone, in memory in proportion to it: an empty cell holds
    no ">" before its end, and the reference that follows a cell's name holds none either.
    """
    pieces: list[bytes] = []
    rest = b""
    for block in blocks:
        block = rest + block
        end = block.rfind(b">") + 1
        if end:
            pieces.append(block[:end])
        rest = block[end:]
    if rest:
        pieces.append(rest)
    return pieces


def _without_empty_cells(path: Path) -> Path | io.BytesIO:
    """A copy of the workbook at *path* for openpyxl to read, without the worksheet cells that
    hold nothing, which openpyxl takes microseconds each to read: formatting whole rows makes
    Excel store every one of their 16,384 cells.

    A cell without a reference takes the column after the cell before it, so a worksheet keeps
    its cells unless each one gives its reference first. openpyxl reads most parts whole, which
    decompresses all that a crafted part holds. The copy's parts are read in pieces and stored,
    so openpyxl decompresses none. A file that openpyxl refuses by name is left for it to report.
    """
    from openpyxl.reader.excel import SUPPORTED_FORMATS

    if path.suffix.casefold() not in SUPPORTED_FORMATS:
        return path
    copy = io.BytesIO()
    with zipfile.ZipFile(path) as source, zipfile.ZipFile(copy, "w") as target:
        reader = Reader(source)
        for info in source.infolist():
            with target.open(info.filename, "w") as part:
                if not _WORKSHEET_PART.fullmatch(info.filename):
                    part.writelines(reader.pieces(info))
                    continue
                pieces = _pieces(reader.pieces(info, _PIECE))
                if not any(_UNREFERENCED_CELL.search(piece) for piece in pieces):
                    pieces = [_EMPTY_CELL.sub(b"", piece) for piece in pieces]
                part.writelines(pieces)
    copy.seek(0)
    return copy


class _StyleTables(Protocol):
    """What openpyxl keeps, outside its API, of a workbook's styles as it reads them: each cell
    style, the custom number formats, and the cell styles whose cells its worksheet reader reads
    as dates, and of those, as durations."""

    _cell_styles: Sequence[StyleArray]
    _number_formats: Sequence[str]
    _date_formats: set[int]
    _timedelta_formats: set[int]


def _read_times(workbook: Workbook) -> None:
    """Have openpyxl read the cells of *workbook* in each elapsed-time format as durations,
    including those in a format such as [hhh]:mm, which it would read as dates or numbers, and
    not take for a date a number whose format has a semicolon in its text, such as 0" ms;avg"."""
    tables = cast("_StyleTables", workbook)
    try:
        styles, custom = tables._cell_styles, tables._number_formats
        dates, durations = tables._date_formats, tables._timedelta_formats
    except AttributeError:
        # An openpyxl that keeps them otherwise is left to read such formats itself.
        return
    from openpyxl.styles.numbers import (
        BUILTIN_FORMATS,
        BUILTIN_FORMATS_MAX_SIZE,
        is_date_format,
    )

    # As openpyxl gives a cell's number_format.
    formats = BUILTIN_FORMATS | dict(enumerate(custom, BUILTIN_FORMATS_MAX_SIZE))
    for style, cell_style in enumerate(styles):
        section = _sections(formats.get(cell_style.numFmtId, "General"))[0]
        if _ELAPSED.search(section):
            dates.add(style)
            durations.add(style)
        elif is_date_format(_LITERALS.sub("", section)):
            dates.add(style)
        else:
            dates.discard(style)


def worksheets(excel_path: str, *, named: bool = False) -> list[Worksheet]:
    """Each worksheet and chart sheet of *excel_path*, in order, hidden or not, refusing a
    workbook that conversion cannot read, and reporting each number format that it cannot, with
    the workbook's path if *named*."""
    from xml.etree.ElementTree import ParseError

    import openpyxl
    from openpyxl.chartsheet import Chartsheet
    from openpyxl.utils.exceptions import InvalidFileException

    path = Path(excel_path)
    if not path.exists():
        raise FileNotFoundError(f"file not found: {excel_path}")
    if is_compound_file(path):
        raise ValueError(
            f"{excel_path} is encrypted, or in the Excel 97-2003 format; "
            "convert an unencrypted .xlsx copy"
        )
    try:
        with zipfile.ZipFile(path) as archive:
            problem = too_large(archive.infolist())
    except zipfile.BadZipFile:
        problem = None  # Reading it names what the file is instead.
    if problem is not None:
        raise ValueError(f"{excel_path} {problem}")

    unread: dict[str, list[str]] = {}
    try:
        with warnings.catch_warnings():
            warnings.filterwarnings("ignore", _UNSAVED_EXTENSION, UserWarning)
            workbook = openpyxl.load_workbook(
                _without_empty_cells(path), read_only=True, data_only=True
            )
            try:
                _read_times(workbook)
                sheets = [
                    Worksheet(sheet.title, [], sheet.sheet_state, chart=True)
                    if isinstance(sheet, Chartsheet)
                    else Worksheet(sheet.title, _cells(sheet, unread), sheet.sheet_state)
                    for sheet in (workbook[name] for name in workbook.sheetnames)
                ]
            finally:
                workbook.close()
    except TooLarge as error:
        raise ValueError(f"{excel_path} {error}") from error
    # openpyxl rejects other file types by name, and zipfile a damaged workbook as it is copied.
    except (
        InvalidFileException,
        ParseError,
        zipfile.BadZipFile,
        KeyError,
        zlib.error,
        EOFError,
        NotImplementedError,
    ) as error:
        raise ValueError(f"not an Excel workbook: {excel_path} ({error})") from error
    for number_format, cells in unread.items():
        active().warning(
            f"unsupported number format '{number_format}' "
            f"({plural(len(cells), 'cell')} written in the General format)",
            where=f"{excel_path}: {cells[0]}" if named else cells[0],
        )
    return sheets


def _file_name(title: str, used: set[str]) -> str:
    """A file name in NFC for the worksheet *title*, as docs/excel-and-csv.md describes, without
    the whitespace and dots around it and not in *used*, ignoring case; it is added to *used*. A
    device name that Windows reserves, such as CON, gets _ after it, before any dot."""
    # In NFC, as Git on macOS commits a file name. Two names that macOS takes for one are then
    # the same here, and the second is numbered.
    name = unicodedata.normalize("NFC", title)
    name = re.sub(r"^[\s.]+|[\s.]+$", "", _UNSAFE.sub("_", name))
    name = re.sub(r"\s", "-", name) or "Sheet"
    stem, dot, rest = name.partition(".")
    # Such a name, such as NUL, would swallow the file on Windows.
    if ntpath.isreserved(stem):
        name = f"{stem}_{dot}{rest}"
    candidate, number = name, 1
    while candidate.casefold() in used:
        number += 1
        candidate = f"{name}-{number}"
    used.add(candidate.casefold())
    return candidate


class _Output(NamedTuple):
    """What a worksheet or chart sheet becomes: the *path* and *text* of its file, or None and ""
    when it has no table. *source* names it in messages."""

    source: str
    sheet: Worksheet
    path: Path | None
    text: str


def _outputs(
    workbook: Path,
    folder: Path,
    suffix: str,
    write: Callable[[Path, Worksheet], str],
    *,
    named: bool,
) -> list[_Output]:
    """What each worksheet and chart sheet of *workbook* becomes in *folder*, as *write* writes
    it. Messages name the workbook if *named*."""
    used: set[str] = set()
    converted: list[_Output] = []
    for sheet in worksheets(str(workbook), named=named):
        path = folder / f"{_file_name(sheet.title, used)}{suffix}"
        converted.append(
            _Output(
                f"{workbook}: {sheet.title}" if named else sheet.title,
                # Without its rows, which take far more memory than the text.
                sheet._replace(rows=[]),
                path if sheet.rows else None,
                write(workbook, sheet) if sheet.rows else "",
            )
        )
    return converted


def _write(output: _Output, *, dry_run: bool) -> None:
    """Write the file of *output*, unless *dry_run*, and say so."""
    if output.path is None:
        print(f"Skipped ({'chart sheet' if output.sheet.chart else 'empty'}): {output.source}")
        return
    if dry_run:
        print(f"Would write: {output.path}")
    else:
        output.path.parent.mkdir(parents=True, exist_ok=True)
        output.path.write_text(output.text, encoding="utf-8", newline="")
        print(f"Written: {output.path}")
    if output.sheet.state in _HIDDEN:
        print(f"{_HIDDEN[output.sheet.state]}: {output.sheet.title}")


def _convert(
    excel_path: str,
    output_dir: str | None,
    suffix: str,
    write: Callable[[Path, Worksheet], str],
    *,
    dry_run: bool = False,
    replace_generated: bool,
    respect_gitignore: bool | None,
) -> None:
    """Write a file for each worksheet of the workbook or folder of workbooks *excel_path*, once
    each is converted and no file is in the way."""
    source = Path(excel_path)
    in_folder = source.is_dir()
    workbooks = [source]
    if in_folder:
        skip_ignored = gitignore.skips_ignored(respect_gitignore, source)
        workbooks, left_out = folders.find(source, _WORKBOOKS, skip_ignored)
        if not workbooks:
            print(folders.none_found("Excel workbooks", left_out))
            return

    failed = False

    def fail(workbook: Path, error: Exception) -> None:
        nonlocal failed
        if not in_folder:
            raise error
        active().error(folders.naming(workbook, error))
        failed = True

    planned: list[tuple[Path, _Output]] = []
    for workbook in workbooks:
        out = folders.output_folder(workbook, source, Path(output_dir) if output_dir else None)
        try:
            converted = _outputs(workbook, out, suffix, write, named=in_folder)
        except (OSError, ValueError) as error:
            fail(workbook, error)
            continue
        planned.extend((workbook, output) for output in converted)

    files = [(workbook, output.path) for workbook, output in planned if output.path]
    outputs.refuse_shared(files, ignore_case=True)
    if not replace_generated:
        outputs.refuse_existing(path for _workbook, path in files)
    for workbook, output in planned:
        try:
            _write(output, dry_run=dry_run)
        except OSError as error:
            fail(workbook, error)
    if failed:
        sys.exit(1)


def _csv_text(_workbook: Path, sheet: Worksheet) -> str:
    stream = io.StringIO(newline="")
    # csv-to-md detects the delimiter from the header line, outside quotes: quoted, the header's
    # semicolons and tabs are not taken for it.
    header, *body = sheet.rows
    csv.writer(stream, quoting=csv.QUOTE_ALL).writerow(header)
    csv.writer(stream).writerows(body)
    return stream.getvalue()


def _page(workbook: Path, sheet: Worksheet) -> str:
    title = sheet.title.strip()
    return table_page(
        sheet.rows,
        title=title,
        source=f"the {title} worksheet of {workbook.name}",
        command="excel-to-md",
    )


def excel_to_csv(
    excel_path: str,
    output_dir: str | None = None,
    replace_generated: bool = False,
    respect_gitignore: bool | None = None,
) -> None:
    _convert(
        excel_path,
        output_dir,
        ".csv",
        _csv_text,
        replace_generated=replace_generated,
        respect_gitignore=respect_gitignore,
    )


def excel_to_md(
    excel_path: str,
    output_dir: str | None = None,
    dry_run: bool = False,
    replace_generated: bool = False,
    respect_gitignore: bool | None = None,
) -> None:
    _convert(
        excel_path,
        output_dir,
        ".md",
        _page,
        dry_run=dry_run,
        replace_generated=replace_generated,
        respect_gitignore=respect_gitignore,
    )


def _parser(command: str, description: str) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog=f"md-doc-converter {command}", description=description)
    parser.add_argument(
        "input",
        metavar="PATH",
        help="Excel workbook (.xlsx), or a folder to search with its subfolders",
    )
    parser.add_argument(
        "-o",
        "--output-dir",
        metavar="DIR",
        help=(
            "Folder to write in, keeping a folder input's subfolders (default: each workbook's "
            "folder)"
        ),
    )
    outputs.add_option(parser)
    gitignore.add_option(parser)
    return parser


def markdown_main(argv: list[str] | None = None) -> None:
    parser = _parser(
        "excel-to-md", "Convert each worksheet of an Excel workbook to a Markdown page"
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Show what would be written without creating files",
    )
    args = parser.parse_args(argv)
    with activated(Console("excel-to-md")):
        try:
            excel_to_md(
                args.input,
                args.output_dir,
                args.dry_run,
                args.replace_generated,
                args.respect_gitignore,
            )
        except (OSError, ValueError) as error:
            sys.exit(f"excel-to-md: error: {error}")


def csv_main(argv: list[str] | None = None) -> None:
    parser = _parser("excel-to-csv", "Write each worksheet of an Excel workbook as a CSV file")
    args = parser.parse_args(argv)
    with activated(Console("excel-to-csv")):
        try:
            excel_to_csv(
                args.input, args.output_dir, args.replace_generated, args.respect_gitignore
            )
        except (OSError, ValueError) as error:
            sys.exit(f"excel-to-csv: error: {error}")
