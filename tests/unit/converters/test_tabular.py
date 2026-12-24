"""Excel and CSV tables as Markdown: literal cell values, worksheets, and checked CSV rows."""

from __future__ import annotations

import csv
import datetime
import ntpath
import re
import subprocess
import sys
import tempfile
import time
import unicodedata
import warnings
import zipfile
from collections.abc import Sequence
from html.parser import HTMLParser
from pathlib import Path
from typing import override
from unittest import mock

import openpyxl
import pytest
from hypothesis import given
from hypothesis import strategies as st
from openpyxl.chart import BarChart, Reference
from openpyxl.styles import Font
from openpyxl.styles.numbers import BUILTIN_FORMATS
from openpyxl.worksheet._reader import WorkSheetParser

from md_doc_converter.__main__ import main
from md_doc_converter.converters import csv as csv_to_md
from md_doc_converter.converters import excel as excel_to_csv
from md_doc_converter.converters import packages
from md_doc_converter.markdown.document import READER
from md_doc_converter.markdown.tables import literal_cell, table_row
from tests.support.packages import damage, encrypt

# The tables must read the same with a GFM reader and with the renderer's.
READERS = [pytest.param("gfm+raw_html", id="gfm"), pytest.param(READER, id="renderer")]


class TableContents(HTMLParser):
    """The text of each cell, and the markup in cells other than line breaks and autolinks.

    GFM links a web or e-mail address written as text, as GitHub does in prose; the cell still
    shows the text as written.
    """

    def __init__(self) -> None:
        super().__init__()
        self.headers: list[str] = []
        self.cells: list[str] = []
        self.current: list[str] | None = None
        self.markup: list[str] = []
        self.link: tuple[str, int] | None = None

    @override
    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in {"td", "th"}:
            self.current = []
        elif self.current is not None:
            if tag == "br":
                self.current.append("\n")
            elif tag == "a" and self.link is None:
                self.link = (dict(attrs).get("href") or "", len(self.current))
            else:
                self.markup.append(tag)

    @override
    def handle_data(self, data: str) -> None:
        if self.current is not None:
            self.current.append(data)

    @override
    def handle_endtag(self, tag: str) -> None:
        if tag == "a" and self.link is not None and self.current is not None:
            target, start = self.link
            shown = "".join(self.current[start:])
            if target not in {shown, "mailto:" + shown, "http://" + shown}:
                self.markup.append("a")
            self.link = None
        elif tag in {"td", "th"} and self.current is not None:
            (self.cells if tag == "td" else self.headers).append("".join(self.current))
            self.current = None


def rendered_table(markdown: str, pandoc: str, reader: str) -> TableContents:
    """The cells, and any markup in them, of *markdown* as Pandoc's *reader* reads it."""
    result = subprocess.run(
        [pandoc, f"--from={reader}", "--to=html5", "--wrap=none"],
        input=markdown,
        capture_output=True,
        text=True,
        check=True,
    )
    table = TableContents()
    table.feed(result.stdout)
    return table


@pytest.mark.parametrize("reader", READERS)
def test_literal_cells_do_not_create_markup_or_extra_columns(reader: str, pandoc: str) -> None:
    values = [
        "<mask> &copy; `literal`",
        r"left\|right",
        r"two\\|pipes | literal",
        "_ctl_s_ready",
        "_emphasis_ and __strong__",
        "*emphasis* ~~strike~~ ~subscript~ ^superscript^ $math$",
        """'single' "double" -- --- ...""",
        "[link](target) [ref] [0] [3:0]",
        "first\nsecond",
        r"\_literal\_ and \*literal\*",
        "\U00013460@0 and _x_\U000323b0",
        "0@0@0< a@b_c@d a@b-c@d x@y@z.com",
    ]
    markdown = table_row(["Value"]) + "\n" + table_row(["---"]) + "\n"
    markdown += "\n".join(table_row([literal_cell(value)]) for value in values)
    markdown += "\n\n[ref]: https://example.test\n[0]: target\n"
    assert "| _ctl_s_ready |" in markdown
    table = rendered_table(markdown, pandoc, reader)
    assert table.cells == values
    assert table.markup == []


@pytest.mark.parametrize(
    ("text", "written"),
    [
        pytest.param('it\'s "quoted"', 'it\\\'s \\"quoted\\"', id="quotes"),
        pytest.param("user@example.com and @mention", "user@example.com and \\@mention", id="at"),
        # Pandoc reads @word as an example reference, so an @ right after it starts a citation.
        pytest.param(
            "0@0@0 a@b_c@d a@b-c@d a@b@c@d a@b.c@d, e@f.com",
            "0@0\\@0 a@b_c\\@d a@b-c\\@d a@b\\@c@d a@b.c@d, e@f.com",
            id="at-after-example-reference",
        ),
        pytest.param("12:30, :smile: and a:b:c", "12:30, \\:smile: and a\\:b:c", id="colons"),
        pytest.param("snake_case_name and _x_", "snake_case_name and _x\\_", id="underscores"),
        pytest.param("<b> & \u00a9", "&lt;b&gt; &amp; \u00a9", id="html"),
        # Letters of Unicode 16 and 17, which Pandoc reads as symbols, and a letter of Unicode
        # 3.2 that is a mark now.
        pytest.param(
            "\U00013460@0 \U000323b0@0 _x_\U00013460 \u1885@0",
            "\U00013460\\@0 \U000323b0\\@0 _x\\_\U00013460 \u1885\\@0",
            id="letters-unknown-to-pandoc",
        ),
    ],
)
def test_literal_cells_escape_only_what_would_be_read_as_markup(text: str, written: str) -> None:
    assert literal_cell(text) == written


# Text a cell may hold: letters, digits, punctuation, symbols, spaces and line breaks.
CELL_TEXT = st.text(
    st.characters(categories=("L", "N", "P", "S")) | st.sampled_from(" \n"), max_size=30
)


def shown(text: str) -> str:
    """Cell text as a reader shows it: trimmed, a line break for each line ending, a space for
    each tab, runs of spaces as one, and in NFC, the form Pandoc's GFM reader gives text. The
    variation selector that Pandoc's HTML writer puts after ↔ and ↩, so that they show as text
    rather than emoji, is left out."""
    text = text.replace("\N{VARIATION SELECTOR-15}", "")
    text = text.strip().replace("\r\n", "\n").replace("\r", "\n").replace("\t", " ")
    return unicodedata.normalize("NFC", re.sub(r" {2,}", " ", text))


@pytest.mark.parametrize("reader", READERS)
@given(values=st.lists(CELL_TEXT, min_size=1, max_size=8))
def test_any_cell_text_reads_back_literally(reader: str, pandoc: str, values: list[str]) -> None:
    markdown = table_row(["Value"]) + "\n" + table_row(["---"]) + "\n"
    markdown += "\n".join(table_row([literal_cell(value)]) for value in values) + "\n"
    table = rendered_table(markdown, pandoc, reader)
    assert [shown(cell) for cell in table.cells] == [shown(value) for value in values]
    assert table.markup == []


# CSV cells may also hold tabs and carriage returns, which a CSV file quotes.
CSV_CELL = st.text(
    st.characters(categories=("L", "N", "P", "S")) | st.sampled_from(" \t\r\n"), max_size=20
)
# The column names a reader shows a header row for: some text besides spaces.
COLUMN_NAME = CSV_CELL.filter(lambda text: shown(text) != "")


@st.composite
def csv_tables(draw: st.DrawFn, names: st.SearchStrategy[str] = COLUMN_NAME) -> list[list[str]]:
    """A header row and up to four rows as wide."""
    width = draw(st.integers(1, 4))
    header = draw(st.lists(names, min_size=width, max_size=width))
    rows = draw(st.lists(st.lists(CSV_CELL, min_size=width, max_size=width), max_size=4))
    return [header, *rows]


def write_csv(path: Path, rows: list[list[str]], delimiter: str) -> None:
    with path.open("w", encoding="utf-8", newline="") as file:
        csv.writer(file, delimiter=delimiter).writerows(rows)


@pytest.mark.parametrize("reader", READERS)
@given(table=csv_tables(), delimiter=st.sampled_from(list(csv_to_md.DELIMITERS.values())))
def test_any_csv_rows_read_back_through_both_readers(
    reader: str, pandoc: str, table: list[list[str]], delimiter: str
) -> None:
    with tempfile.TemporaryDirectory() as folder:
        source = Path(folder) / "table.csv"
        write_csv(source, table, delimiter)
        markdown = csv_to_md.csv_to_md(source, delimiter)
    contents = rendered_table(markdown, pandoc, reader)
    # Every column has a name, so only the empty rows after the last that holds text go.
    header, *rows = table
    while rows and not any(rows[-1]):
        rows.pop()
    assert [shown(cell) for cell in contents.headers] == [shown(cell) for cell in header]
    assert [shown(cell) for cell in contents.cells] == [shown(cell) for row in rows for cell in row]
    assert contents.markup == []


@given(
    table=csv_tables(CSV_CELL.filter(lambda text: not set(text) & set(",;\t"))).filter(
        lambda table: len(table[0]) > 1
    ),
    delimiter=st.sampled_from(list(csv_to_md.DELIMITERS.values())),
)
def test_the_delimiter_is_detected_from_a_header_of_several_columns(
    table: list[list[str]], delimiter: str
) -> None:
    with tempfile.TemporaryDirectory() as folder:
        source = Path(folder) / "table.csv"
        write_csv(source, table, delimiter)
        assert csv_to_md.detect_delimiter(source.read_text(encoding="utf-8")) == delimiter


@pytest.mark.parametrize("reader", READERS)
def test_excel_csv_markdown_retains_literal_values(
    reader: str, pandoc: str, tmp_path: Path
) -> None:
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    assert sheet is not None
    sheet.title = "Pins"
    values = ["<mask> &copy; `literal`", r"left\|right", "_ctl_s_ready"]
    sheet.append(["Signal"])
    for value in values:
        sheet.append([value])
    source = tmp_path / "signal's values.xlsx"
    workbook.save(source)
    workbook.close()
    excel_to_csv.excel_to_csv(str(source))
    table = rendered_table(csv_to_md.csv_to_md(tmp_path / "Pins.csv"), pandoc, reader)
    assert table.cells == values
    assert table.markup == []


def test_extra_cells_fail_before_existing_output_is_changed(tmp_path: Path) -> None:
    source = tmp_path / "signals.csv"
    source.write_text("Name\nsignal,do not discard\n", encoding="utf-8")
    output = source.with_suffix(".md")
    output.write_text("existing markdown", encoding="utf-8")
    result = subprocess.run(
        [sys.executable, "-m", "md_doc_converter", "csv-to-md", str(source)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode != 0
    assert "row 2 has 2 cells but the header has 1" in result.stderr
    assert "Traceback" not in result.stderr
    assert output.read_text(encoding="utf-8") == "existing markdown"


def test_short_rows_are_padded_and_dry_run_creates_no_output_directory(tmp_path: Path) -> None:
    source = tmp_path / "signals.csv"
    with source.open("w", newline="", encoding="utf-8") as stream:
        csv.writer(stream).writerows([["Name", "Value"], ["signal"]])
    output = tmp_path / "not-created"
    csv_to_md.convert(str(source), str(output), dry_run=True)
    assert not output.exists()
    assert "| signal | |" in csv_to_md.csv_to_md(source)


def save_workbook(path: Path) -> Path:
    """Save a workbook of two tables, an empty worksheet and a chart sheet. A formatted cell
    past the first table makes that worksheet's extent larger than the table."""
    workbook = openpyxl.Workbook()
    pins = workbook.active
    assert pins is not None
    pins.title = "Pin-Assignments"
    pins.append(["Signal", "Width", "Note"])
    pins.append(["ready", 1, None])
    pins.append(["<mask> | `x`", 2.5, "two\nlines"])
    pins["E9"].font = Font(bold=True)
    workbook.create_sheet("Empty")
    clocks = workbook.create_sheet("Clocks & Resets")
    clocks.append(["Name", "=1+1", "Edge"])
    chart = BarChart()
    chart.add_data(Reference(pins, min_col=2, min_row=1, max_row=3), titles_from_data=True)
    workbook.create_chartsheet("Chart").add_chart(chart)
    workbook.save(path)
    workbook.close()
    return path


def test_excel_to_csv_writes_a_csv_file_for_each_table(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    source = save_workbook(tmp_path / "pins.xlsx")
    out = tmp_path / "csv"

    assert main(["excel-to-csv", str(source), "-o", str(out)]) == 0

    assert sorted(path.name for path in out.iterdir()) == [
        "Clocks-&-Resets.csv",
        "Pin-Assignments.csv",
    ]
    assert (out / "Pin-Assignments.csv").read_bytes() == (
        b'"Signal","Width","Note"\r\nready,1,\r\n<mask> | `x`,2.5,"two\nlines"\r\n'
    )
    # openpyxl wrote no cached value for the formula, so its cell is empty.
    assert (out / "Clocks-&-Resets.csv").read_bytes() == b'"Name","","Edge"\r\n'
    assert capsys.readouterr().out == (
        f"Written: {out / 'Pin-Assignments.csv'}\nSkipped (empty): Empty\n"
        f"Written: {out / 'Clocks-&-Resets.csv'}\n"
        "Skipped (chart sheet): Chart\n"
    )


def test_excel_to_md_writes_the_pages_csv_to_md_writes_from_excel_to_csv(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    source = save_workbook(tmp_path / "pins.xlsx")
    pages = tmp_path / "md"

    assert main(["excel-to-md", str(source), "-o", str(pages)]) == 0

    assert capsys.readouterr().out == (
        f"Written: {pages / 'Pin-Assignments.md'}\nSkipped (empty): Empty\n"
        f"Written: {pages / 'Clocks-&-Resets.md'}\n"
        "Skipped (chart sheet): Chart\n"
    )
    assert (pages / "Pin-Assignments.md").read_text(encoding="utf-8") == (
        "# Pin-Assignments\n\n"
        "> Generated from the Pin-Assignments worksheet of pins.xlsx using md-doc-converter "
        "(excel-to-md) — do not manually modify\n\n"
        "| Signal | Width | Note |\n| --- | --- | --- |\n| ready | 1 | |\n"
        "| &lt;mask&gt; \\| \\`x\\` | 2.5 | two<br>lines |\n"
    )
    # The name stays text, here an ampersand, which could start an entity such as &copy;.
    assert (pages / "Clocks-&-Resets.md").read_text(encoding="utf-8").splitlines()[:3] == [
        "# Clocks &amp; Resets",
        "",
        (
            "> Generated from the Clocks &amp; Resets worksheet of pins.xlsx using "
            "md-doc-converter (excel-to-md) — do not manually modify"
        ),
    ]
    assert main(["excel-to-csv", str(source), "-o", str(tmp_path / "csv")]) == 0
    assert main(["csv-to-md", str(tmp_path / "csv")]) == 0
    names = sorted(path.name for path in pages.iterdir())
    assert names == ["Clocks-&-Resets.md", "Pin-Assignments.md"]
    for name in names:
        direct = (pages / name).read_text(encoding="utf-8").splitlines()
        two_steps = (tmp_path / "csv" / name).read_text(encoding="utf-8").splitlines()
        # Only the headings, from the worksheet's name and from the file's name with hyphens as
        # spaces, and the notes, which name the sources, differ.
        assert direct[1:2] + direct[3:] == two_steps[1:2] + two_steps[3:]
        assert direct[0].replace("-", " ") == two_steps[0]
        # Pages have LF line endings on every system.
        assert b"\r" not in (pages / name).read_bytes() + (tmp_path / "csv" / name).read_bytes()


def test_a_header_with_semicolons_and_tabs_keeps_its_columns_through_csv(tmp_path: Path) -> None:
    workbook = openpyxl.Workbook()
    steps = workbook.active
    assert steps is not None
    steps.title = "Steps"
    steps.append(["Step; owner"])
    steps.append(["Check it; then close it"])
    signals = workbook.create_sheet("Signals")
    signals.append(["Signal; alias; old name", "Width\tin bits"])
    signals.append(["ready", 1])
    source = tmp_path / "steps.xlsx"
    workbook.save(source)
    workbook.close()

    assert main(["excel-to-md", str(source), "-o", str(tmp_path / "md")]) == 0
    assert main(["excel-to-csv", str(source), "-o", str(tmp_path / "csv")]) == 0
    assert main(["csv-to-md", str(tmp_path / "csv")]) == 0

    for name in ("Steps.md", "Signals.md"):
        direct = (tmp_path / "md" / name).read_text(encoding="utf-8").splitlines()
        two_steps = (tmp_path / "csv" / name).read_text(encoding="utf-8").splitlines()
        assert two_steps[4:] == direct[4:]
    assert (tmp_path / "csv" / "Signals.csv").read_bytes() == (
        b'"Signal; alias; old name","Width\tin bits"\r\nready,1\r\n'
    )


def test_cells_are_written_as_excel_shows_them(tmp_path: Path) -> None:
    shown_values = [
        (True, "General", "TRUE"),
        (False, "General", "FALSE"),
        (0.1 + 0.2, "General", "0.3"),
        (31 / 3, "General", "10.33333333"),
        (-1 / 3, "General", "-0.333333333"),
        (0.000123456789, "General", "0.000123457"),
        (0.0000123, "General", "1.23E-05"),
        (123456789012, "General", "1.23457E+11"),
        (12345678901, "General", "12345678901"),
        (0.2928, "0%", "29%"),
        (0.12345, "0.00%", "12.35%"),
        (2.675, "0.00", "2.68"),
        (-2.5, "0.00", "-2.50"),
        (1234567.891, "#,##0.00", "1,234,567.89"),
        (1234567, "[Red]#,##0", "1,234,567"),
        (31415.9, "0.00E+00", "3.14E+04"),
        (0, "0.00E+00", "0.00E+00"),
        (datetime.datetime(2026, 11, 10), "m/d/yyyy", "2026-11-10"),
        (datetime.datetime(2026, 11, 10, 9, 30), "m/d/yyyy h:mm", "2026-11-10 09:30"),
    ]
    assert values_csv(tmp_path, shown_values) == [text for *_, text in shown_values]


def test_other_number_formats_are_written_as_general(tmp_path: Path) -> None:
    general = [
        # Excel shows these without their minus sign, as "(0)" and "0-bit".
        (-1 / 3, "#,##0;(#,##0)", "-0.333333333"),
        (-1 / 3, '0;0"-bit"', "-0.333333333"),
        # Excel shows "2/3", and "67E-02", since two leading digits take an even exponent.
        (2 / 3, "# ?/?", "0.666666667"),
        (2 / 3, "00E+00", "0.666666667"),
        # The format for text.
        (2 / 3, "@", "0.666666667"),
    ]
    assert values_csv(tmp_path, general) == [text for *_, text in general]


@pytest.mark.parametrize(
    "options",
    [
        pytest.param(["excel-to-md"], id="excel-to-md"),
        pytest.param(["excel-to-md", "--dry-run"], id="dry-run"),
        pytest.param(["excel-to-csv"], id="excel-to-csv"),
    ],
)
def test_each_number_format_that_cannot_be_read_is_reported_once(
    options: list[str], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    workbook = openpyxl.Workbook()
    rails = workbook.active
    assert rails is not None
    rails.title = "Power Rails"
    rails.append(["Ratio", "Load"])
    rails.append([0.5, 1_500_000])
    rails.append([0.25, 2.5])
    loads = workbook.create_sheet("Loads")
    loads.append([0.75])
    for cell in (rails["A2"], rails["A3"], loads["A1"]):
        cell.number_format = "# ?/?"
    rails["B2"].number_format = '0.0,," M"'
    source = tmp_path / "power.xlsx"
    workbook.save(source)
    workbook.close()

    assert main([*options, str(source)]) == 0

    assert capsys.readouterr().err == (
        f"{options[0]}: warning: 'Power Rails'!A2: unsupported number format '# ?/?' "
        "(3 cells written in the General format)\n"
        f"{options[0]}: warning: 'Power Rails'!B2: unsupported number format '0.0,,\" M\"' "
        "(1 cell written in the General format)\n"
    )


def test_a_number_written_as_general_on_purpose_is_not_reported(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    pounds = '_-[$£-809]* #,##0.00_-;\\-[$£-809]* #,##0.00_-;_-[$£-809]* "-"??_-;_-@_-'
    values = [
        (2.5, "General", "2.5"),
        # As a program can write it.
        (2.5, "GENERAL", "2.5"),
        (2.5, "@", "2.5"),
        # Excel shows "(2.50)", and "£ -".
        (-2.5, "0.00;(0.00)", "-2.5"),
        (0, pounds, "0"),
        (datetime.datetime(2026, 11, 10), "d mmmm yyyy", "2026-11-10"),
        (datetime.timedelta(hours=36), '[h]" hours"', "36:00"),
    ]
    assert values_csv(tmp_path, values) == [text for *_, text in values]
    assert capsys.readouterr().err == ""


def test_the_text_of_a_format_is_written_with_its_number(tmp_path: Path) -> None:
    texts = [
        (3.3, '0.0" V"', "3.3 V"),
        (-3.3, r"0.0\ \V", "-3.3 V"),
        (3, '"Rev "0', "Rev 3"),
        (-3, '"Rev "0', "-Rev 3"),
        (2.5, 'General" samples"', "2.5 samples"),
        (1234.5, "$#,##0.00", "$1,234.50"),
        (25, "0°", "25°"),
        (0.05, "+0.0%;-0.0%", "+5.0%"),
        (0.256, r"0\ %", "26 %"),
        # A line break, as typed with Ctrl+J.
        (0.256, "0.0\n%", "25.6\n%"),
        (0.256, "0.0\\\n%", "25.6\n%"),
        # In quotes, a percent sign does not multiply the number, and [<200] is no condition.
        (5, '"±"0.0"%"', "±5.0%"),
        (250, '0" MHz [<200]"', "250 MHz [<200]"),
        # The last section, @, is for text, but a quoted @ is text itself.
        (-3.3, '0.0" V";@', "-3.3 V"),
        (250, '0" MHz @ 1.8 V"', "250 MHz @ 1.8 V"),
    ]
    assert values_csv(tmp_path, texts) == [text for *_, text in texts]


def test_a_formats_leading_zeros_are_written(tmp_path: Path) -> None:
    zeros = [
        (7, "0000", "0007"),
        (-7, "0000", "-0007"),
        (12345, "0000", "12345"),
        (7.25, "000.0", "007.3"),
        (7, "#,#00", "07"),
        (7, "#,##00000", "00,007"),
        (1234.5, "##0.00", "1234.50"),
        (10, '"0x"00', "0x10"),
    ]
    assert values_csv(tmp_path, zeros) == [text for *_, text in zeros]


def test_the_padding_of_a_format_is_at_most_a_space(tmp_path: Path) -> None:
    dollars = '_("$"* #,##0.00_);_("$"* \\(#,##0.00\\);_("$"* "-"??_);_(@_)'
    pounds = '_-"£"* #,##0.00_-;\\-"£"* #,##0.00_-;_-"£"* "-"??_-;_-@_-'
    padded = [
        (1234.5, "#,##0_);(#,##0)", "1,235"),
        (3, '0_-"V"', "3 V"),
        (1234.5, dollars, "$1,234.50"),
        # The same format, stored only by its number, 44, as some programs do.
        (1234.5, BUILTIN_FORMATS[44], "$1,234.50"),
        (-1234.5, pounds, "-£1,234.50"),
    ]
    assert values_csv(tmp_path, padded) == [text for *_, text in padded]


def test_zero_is_written_with_the_digits_of_its_own_section(tmp_path: Path) -> None:
    zeros = [
        (0, "+0.0%;-0.0%;0.0%", "0.0%"),
        (0, '0.0" V";-0.0" V";0" V"', "0 V"),
        # Excel shows "-", and nothing.
        (0, '0.00;-0.00;"-"', "0"),
        (0, "0.00;-0.00;", "0"),
    ]
    assert values_csv(tmp_path, zeros) == [text for *_, text in zeros]


def test_a_currency_symbol_in_brackets_is_written_with_its_number(tmp_path: Path) -> None:
    currencies = [
        (1234.5, "[$€-2] #,##0.00", "€ 1,234.50"),
        (1234.5, "[$€-2]\\ #,##0.00", "€ 1,234.50"),
        (1234.5, "#,##0.00\\ [$€-1]", "1,234.50 €"),
        (1234.5, "[$CHF-100C] #,##0.00", "CHF 1,234.50"),
        (-1234.5, "[$$-409]#,##0.00", "-$1,234.50"),
        # A locale without a currency shows nothing.
        (1234.5, "[$-409]#,##0.00", "1,234.50"),
    ]
    assert values_csv(tmp_path, currencies) == [text for *_, text in currencies]


def test_a_minus_sign_in_a_format_is_written_with_its_number(tmp_path: Path) -> None:
    signs = [
        # Excel's own formats for euros that show negative numbers in red.
        (-1234.5, "[$€-2]\\ #,##0.00;[Red]\\-[$€-2]\\ #,##0.00", "-€ 1,234.50"),
        (-1234.5, "#,##0.00 [$€-1];[Red]-#,##0.00 [$€-1]", "-1,234.50 €"),
        (-1.5, "0.00;0.00-", "1.50-"),
        (-1.5, '0.00;"-$"0.00', "-$1.50"),
        (-1.5, '0.00;"CHF"-0.00', "CHF-1.50"),
        (-1.5, "[<0]-0.00;0.00", "-1.50"),
        # A section that shows a number's own minus sign shows its own as well.
        (1.5, "-0.00", "-1.50"),
        (-1.5, "-0.00", "--1.50"),
    ]
    assert values_csv(tmp_path, signs) == [text for *_, text in signs]


def test_conditions_choose_the_section_as_excel_does(tmp_path: Path) -> None:
    conditional = [
        (0.5, "[<1]0.00;0", "0.50"),
        (5, "[<1]0.00;0", "5"),
        (-5, "[<1]0.00;0", "-5.00"),
        (150, "[Red][<=100]0.0;[Blue][>100]0", "150"),
        (5.25, "[>=100]0;[<=-100]0.0;0.000", "5.250"),
        (-5.25, "[>=100]0;[<=-100]0.0;0.000", "-5.250"),
        (5.25, "[>=100]0;[<=-100]0.0", "5.25"),
        # Without a condition, the first section is for numbers above zero.
        (0, "0.0;[=-1]0.0;0.000", "0.000"),
        # A section whose condition only negative numbers meet drops the minus sign.
        (-1, "0.0;[=-1]0.0;0.000", "-1"),
        (-150, "[>=100]0;[<=-100]0.0;0.000", "-150"),
        # So does a second section of two without a condition, after most conditions.
        (-5, "[<-6]0;0.00", "-5"),
        (-5, "[=1]0;0.00", "-5.00"),
    ]
    assert values_csv(tmp_path, conditional) == [text for *_, text in conditional]


def test_durations_are_written_as_excel_shows_them(tmp_path: Path) -> None:
    hours = datetime.timedelta(hours=36, minutes=15)
    durations = [
        (hours, "[h]:mm:ss", "36:15:00"),
        (hours, "[h]:mm", "36:15"),
        (datetime.timedelta(minutes=90, seconds=5), "[mm]:ss", "90:05"),
        (datetime.timedelta(minutes=5), "[hh]:mm", "00:05"),
        (datetime.timedelta(hours=1, minutes=59, seconds=59, milliseconds=500), "[h]:mm", "2:00"),
        (datetime.timedelta(seconds=75, milliseconds=125), "[m]:ss.00", "1:15.13"),
        (datetime.timedelta(seconds=75, milliseconds=125), "[ss].0", "75.1"),
        (hours, '[h]" hours"', "36:15"),
        (hours + datetime.timedelta(seconds=5), '[h]" hours"', "36:15:05"),
        (-datetime.timedelta(hours=1, minutes=30), "[h]:mm", "-1:30"),
        # openpyxl takes a format with more than two letters in its brackets for a date's, or a
        # number's.
        (hours, "[hhh]:mm", "036:15"),
        (datetime.timedelta(hours=12), "[hhh]:mm", "012:00"),
        (datetime.timedelta(days=60, hours=12), "[hhh]:mm", "1452:00"),
        (datetime.timedelta(minutes=90, seconds=5), "[mmm]:ss", "090:05"),
        (datetime.timedelta(seconds=75), "[sss]", "075"),
    ]
    assert values_csv(tmp_path, durations) == [text for *_, text in durations]


def test_times_keep_the_decimals_of_a_second_that_their_format_shows(tmp_path: Path) -> None:
    # The last moment that openpyxl gives of Excel's last day.
    last = datetime.datetime(9999, 12, 31, 23, 59, 59, 999_000)
    times = [
        (datetime.time(9, 30, 15, 250_000), "hh:mm:ss.000", "09:30:15.250"),
        (datetime.time(0, 1, 2, 340_000), "mm:ss.0", "00:01:02.3"),
        (datetime.time(9, 30), "hh:mm:ss.00", "09:30:00.00"),
        (
            datetime.datetime(2026, 11, 10, 9, 30, 0, 500_000),
            "yyyy-mm-dd hh:mm:ss.000",
            "2026-11-10 09:30:00.500",
        ),
        (datetime.time(9, 30, 59, 960_000), "h:mm:ss.0", "09:31:00.0"),
        (datetime.time(9, 30, 15, 600_000), "h:mm:ss", "09:30:16"),
        (datetime.datetime(2026, 11, 10, 23, 59, 59, 700_000), "m/d/yyyy h:mm:ss", "2026-11-11"),
        (last, "m/d/yyyy h:mm:ss", "9999-12-31 23:59:59"),
        (last, "m/d/yyyy h:mm:ss.0", "9999-12-31 23:59:59.9"),
    ]
    assert values_csv(tmp_path, times) == [text for *_, text in times]


def values_csv(
    folder: Path,
    values: Sequence[
        tuple[bool | float | datetime.datetime | datetime.time | datetime.timedelta, str, str]
    ],
) -> list[str]:
    """The cells that excel-to-csv writes of a column of *values*, each in its number format."""
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    assert sheet is not None
    sheet.title = "Values"
    sheet.append(["Shown"])
    for row, (value, number_format, _text) in enumerate(values, 2):
        sheet.cell(row, 1, value).number_format = number_format
    source = folder / "values.xlsx"
    workbook.save(source)
    workbook.close()
    excel_to_csv.excel_to_csv(str(source))
    with (folder / "Values.csv").open(newline="", encoding="utf-8") as stream:
        header, *rows = csv.reader(stream)
    assert header == ["Shown"]
    return [cell for row in rows for cell in row]


def test_the_empty_rows_and_columns_around_a_table_are_left_out(tmp_path: Path) -> None:
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    assert sheet is not None
    sheet.title = "Margin"
    sheet["C3"], sheet["D3"], sheet["C4"], sheet["D5"] = "Signal", "Width", "ready", 1
    sheet["F8"].font = Font(bold=True)
    source = tmp_path / "margin.xlsx"
    workbook.save(source)
    workbook.close()

    assert main(["excel-to-csv", str(source)]) == 0
    assert main(["excel-to-md", str(source)]) == 0

    assert (tmp_path / "Margin.csv").read_bytes() == b'"Signal","Width"\r\nready,\r\n,1\r\n'
    assert (
        (tmp_path / "Margin.md")
        .read_text(encoding="utf-8")
        .endswith("| Signal | Width |\n| --- | --- |\n| ready | |\n| | 1 |\n")
    )
    # A CSV file with empty rows and columns around its text, as Excel can save one, makes the
    # same table.
    (tmp_path / "Saved.csv").write_text(
        ",,,\n,,,\n,,Signal,Width\n,,ready,\n,,,1\n,,,\n", encoding="utf-8"
    )
    assert csv_to_md.csv_to_md(tmp_path / "Saved.csv").endswith(
        "| Signal | Width |\n| --- | --- |\n| ready | |\n| | 1 |\n"
    )


def test_only_the_cells_that_a_worksheet_stores_are_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    assert sheet is not None
    sheet.title = "Far"
    sheet.append(["Signal", "Width"])
    sheet.append(["ready", 1])
    # A formatted cell far below the table extends the worksheet to 200,000 cells.
    sheet.cell(100_000, 2).font = Font(bold=True)
    source = tmp_path / "far.xlsx"
    workbook.save(source)
    workbook.close()
    shown = mock.Mock(wraps=excel_to_csv._shown)
    monkeypatch.setattr(excel_to_csv, "_shown", shown)

    assert main(["excel-to-md", str(source)]) == 0

    assert (
        (tmp_path / "Far.md")
        .read_text(encoding="utf-8")
        .endswith("| Signal | Width |\n| --- | --- |\n| ready | 1 |\n")
    )
    assert shown.call_count < 10


def test_a_worksheet_of_many_rows_is_read_in_seconds(tmp_path: Path) -> None:
    # Finding the table's columns again for each row once took time in the square of the rows.
    workbook = openpyxl.Workbook(write_only=True)
    sheet = workbook.create_sheet("Long")
    for row in range(50_000):
        sheet.append([row])
    source = tmp_path / "long.xlsx"
    workbook.save(source)
    workbook.close()

    started = time.monotonic()
    found = excel_to_csv.worksheets(str(source))
    assert time.monotonic() - started < 5

    rows = [[str(row)] for row in range(50_000)]
    assert found == [excel_to_csv.Worksheet("Long", rows, "visible")]


# Read in one piece, and in pieces of a few cells each, which no empty cell may span.
@pytest.mark.parametrize(
    "piece", [pytest.param(excel_to_csv._PIECE, id="whole"), pytest.param(50, id="pieces")]
)
def test_the_empty_cells_of_formatted_rows_are_not_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, piece: int
) -> None:
    monkeypatch.setattr(excel_to_csv, "_PIECE", piece)
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    assert sheet is not None
    sheet.title = "Rows"
    sheet.append(["Signal", "Width"])
    sheet.append(["ready", 1])
    # Formatting whole rows makes Excel store each of their cells, empty as they are.
    for row in (1, 2):
        for column in range(3, 3_000):
            sheet.cell(row, column).font = Font(bold=True)
    source = tmp_path / "rows.xlsx"
    workbook.save(source)
    workbook.close()

    with mock.patch.object(
        WorkSheetParser, "parse_cell", autospec=True, side_effect=WorkSheetParser.parse_cell
    ) as parse_cell:
        assert main(["excel-to-md", str(source)]) == 0

    assert (
        (tmp_path / "Rows.md")
        .read_text(encoding="utf-8")
        .endswith("| Signal | Width |\n| --- | --- |\n| ready | 1 |\n")
    )
    assert parse_cell.call_count == 4


# A cell without a reference, with a space or a line break after its name.
@pytest.mark.parametrize(
    "start", [pytest.param(b"<c ", id="space"), pytest.param(b"<c\n", id="line-break")]
)
def test_a_cell_without_its_reference_keeps_its_column(tmp_path: Path, start: bytes) -> None:
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    assert sheet is not None
    sheet.title = "Gaps"
    source = tmp_path / "gaps.xlsx"
    workbook.save(source)
    workbook.close()
    # A cell without a reference takes the column after the cell before it, so 'b' is in
    # column C, after the empty B1.
    with zipfile.ZipFile(source) as archive:
        parts = {name: archive.read(name) for name in archive.namelist()}
    parts["xl/worksheets/sheet1.xml"] = (
        b'<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        b'<sheetData><row r="1"><c r="A1" t="inlineStr"><is><t>a</t></is></c><c r="B1" s="0"/>'
        + start
        + b't="inlineStr"><is><t>b</t></is></c></row></sheetData></worksheet>'
    )
    with zipfile.ZipFile(source, "w") as archive:
        for name, data in parts.items():
            archive.writestr(name, data)

    assert main(["excel-to-csv", str(source)]) == 0

    assert (tmp_path / "Gaps.csv").read_bytes() == b'"a","","b"\r\n'


@pytest.mark.parametrize(
    ("options", "listed"),
    [
        pytest.param(["excel-to-md"], "Written: {}.md", id="excel-to-md"),
        pytest.param(["excel-to-md", "--dry-run"], "Would write: {}.md", id="dry-run"),
        pytest.param(["excel-to-csv"], "Written: {}.csv", id="excel-to-csv"),
    ],
)
def test_worksheets_that_excel_hides_are_converted_and_named(
    options: list[str], listed: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    workbook = openpyxl.Workbook()
    shown = workbook.active
    assert shown is not None
    shown.title = "Coverage"
    shown.append(["Item"])
    backup = workbook.create_sheet("Backup")
    backup.append(["Item"])
    backup.sheet_state = "hidden"
    old = workbook.create_sheet("Old")
    old.append(["Item"])
    old.sheet_state = "veryHidden"
    source = tmp_path / "plan.xlsx"
    workbook.save(source)
    workbook.close()

    assert main([*options, str(source)]) == 0

    # The hidden notes are lines of their own, so that a consumer can list a workbook's pages
    # from the lines that name them.
    assert capsys.readouterr().out == (
        f"{listed.format(tmp_path / 'Coverage')}\n"
        f"{listed.format(tmp_path / 'Backup')}\nHidden in Excel: Backup\n"
        f"{listed.format(tmp_path / 'Old')}\nVery hidden in Excel: Old\n"
    )


def test_openpyxl_does_not_warn_of_what_it_would_leave_out_of_a_saved_workbook(
    tmp_path: Path,
) -> None:
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    assert sheet is not None
    sheet.title = "Rules"
    sheet.append(["Signal"])
    source = tmp_path / "rules.xlsx"
    workbook.save(source)
    workbook.close()
    # Excel keeps data validation that lists another worksheet's cells in an extension, which
    # openpyxl can read but not write.
    with zipfile.ZipFile(source) as archive:
        parts = {name: archive.read(name) for name in archive.namelist()}
    parts["xl/worksheets/sheet1.xml"] = parts["xl/worksheets/sheet1.xml"].replace(
        b"</worksheet>",
        b'<extLst><ext uri="{CCE6A557-97BC-4B89-ADB6-D9C93CAAB3DF}"/></extLst></worksheet>',
    )
    with zipfile.ZipFile(source, "w") as archive:
        for name, data in parts.items():
            archive.writestr(name, data)

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        assert main(["excel-to-csv", str(source)]) == 0

    assert [str(warning.message) for warning in caught] == []
    assert (tmp_path / "Rules.csv").read_bytes() == b'"Signal"\r\n'


def test_worksheet_names_become_file_names_that_windows_and_wikis_accept(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    workbook = openpyxl.Workbook()
    titles = ["Notes ", "Inputs->", "notes", "Q#1 <draft>.", 'a|b "c"', "CON", "nul.old"]
    for index, title in enumerate(titles):
        sheet = workbook.active if index == 0 else workbook.create_sheet()
        assert sheet is not None
        sheet.title = title
        sheet.append(["Value"])
    source = tmp_path / "names.xlsx"
    workbook.save(source)
    workbook.close()

    assert main(["excel-to-md", str(source), "-o", str(tmp_path / "md")]) == 0
    assert main(["excel-to-csv", str(source), "-o", str(tmp_path / "csv")]) == 0

    names = ["Notes", "Inputs-_", "notes-2", "Q_1-_draft_", "a_b-_c_", "CON_", "nul_.old"]
    assert capsys.readouterr().out.splitlines()[: len(names)] == [
        f"Written: {tmp_path / 'md' / name}.md" for name in names
    ]
    assert sorted(path.name for path in (tmp_path / "csv").iterdir()) == sorted(
        f"{name}.csv" for name in names
    )
    # A name that Windows keeps for a device, such as NUL, would swallow the file there.
    assert not any(ntpath.isreserved(f"{name}.md") for name in names)
    # A page keeps its worksheet's name as its title.
    assert (tmp_path / "md" / "Notes.md").read_text(encoding="utf-8").startswith("# Notes\n")
    assert (
        (tmp_path / "md" / "Inputs-_.md").read_text(encoding="utf-8").startswith("# Inputs-&gt;\n")
    )
    assert (
        (tmp_path / "md" / "Q_1-_draft_.md")
        .read_text(encoding="utf-8")
        .startswith("# Q#1 &lt;draft&gt;.\n")
    )


def test_worksheet_names_that_differ_only_in_normalization_become_two_files(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    composed = "R\u00e9sum\u00e9"
    workbook = openpyxl.Workbook()
    for index, title in enumerate([composed, unicodedata.normalize("NFD", composed)]):
        sheet = workbook.active if index == 0 else workbook.create_sheet()
        assert sheet is not None
        sheet.title = title
        sheet.append(["Value"])
    source = tmp_path / "names.xlsx"
    workbook.save(source)
    workbook.close()

    assert main(["excel-to-md", str(source)]) == 0

    # In NFC, as Git on macOS commits them; macOS would take the two names for one.
    names = [f"{composed}.md", f"{composed}-2.md"]
    assert capsys.readouterr().out.splitlines() == [f"Written: {tmp_path / name}" for name in names]
    assert sorted(path.name for path in tmp_path.glob("*.md")) == sorted(names)


def test_excel_to_md_dry_run_names_the_pages_beside_the_workbook(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    source = save_workbook(tmp_path / "pins.xlsx")

    assert main(["excel-to-md", str(source), "--dry-run"]) == 0

    assert capsys.readouterr().out == (
        f"Would write: {tmp_path / 'Pin-Assignments.md'}\nSkipped (empty): Empty\n"
        f"Would write: {tmp_path / 'Clocks-&-Resets.md'}\n"
        "Skipped (chart sheet): Chart\n"
    )
    assert sorted(path.name for path in tmp_path.iterdir()) == ["pins.xlsx"]


@pytest.mark.parametrize(
    ("name", "content", "message"),
    [
        pytest.param("missing.xlsx", None, "file not found: ", id="missing"),
        pytest.param("notes.txt", b"text", "not an Excel workbook: ", id="other-format"),
        pytest.param("damaged.xlsx", b"PK not a zip", "not an Excel workbook: ", id="damaged"),
        pytest.param(
            "protected.xlsx",
            bytes.fromhex("d0cf11e0a1b11ae1") + b"EncryptedPackage",
            r".*protected\.xlsx is encrypted, or in the Excel 97-2003 format; convert an "
            r"unencrypted \.xlsx copy$",
            id="encrypted",
        ),
    ],
)
@pytest.mark.parametrize("command", ["excel-to-md", "excel-to-csv"])
def test_an_unreadable_workbook_is_reported(
    tmp_path: Path, command: str, name: str, content: bytes | None, message: str
) -> None:
    source = tmp_path / name
    if content is not None:
        source.write_bytes(content)
    with pytest.raises(SystemExit, match=f"^{command}: error: {message}"):
        main([command, str(source), "-o", str(tmp_path / "out")])
    assert not (tmp_path / "out").exists()


# zlib's error is reported as it is; the others name the part.
@pytest.mark.parametrize(
    ("compression", "reason"),
    [
        pytest.param(zipfile.ZIP_DEFLATED, r"Error -3 while decompressing data: .+", id="deflate"),
        pytest.param(zipfile.ZIP_BZIP2, r"xl/worksheets/sheet1\.xml: .+", id="bzip2"),
        pytest.param(zipfile.ZIP_LZMA, r"xl/worksheets/sheet1\.xml: .+", id="lzma"),
        pytest.param(zipfile.ZIP_ZSTANDARD, r"xl/worksheets/sheet1\.xml: .+", id="zstandard"),
    ],
)
@pytest.mark.parametrize("command", ["excel-to-md", "excel-to-csv"])
def test_a_workbook_whose_compressed_data_is_damaged_is_reported(
    tmp_path: Path, command: str, compression: int, reason: str
) -> None:
    source = save_workbook(tmp_path / "damaged.xlsx")
    damage(source, "xl/worksheets/sheet1.xml", compression)
    with pytest.raises(
        SystemExit,
        match=rf"^{command}: error: not an Excel workbook: .*damaged\.xlsx \({reason}\)$",
    ):
        main([command, str(source), "-o", str(tmp_path / "out")])
    assert not (tmp_path / "out").exists()


@pytest.mark.parametrize("command", ["excel-to-md", "excel-to-csv"])
def test_a_workbook_with_an_encrypted_part_is_reported(tmp_path: Path, command: str) -> None:
    source = save_workbook(tmp_path / "locked.xlsx")
    encrypt(source, "xl/worksheets/sheet1.xml")
    with pytest.raises(
        SystemExit,
        match=rf"^{command}: error: not an Excel workbook: .*locked\.xlsx "
        r"\(xl/worksheets/sheet1\.xml is encrypted\)$",
    ):
        main([command, str(source), "-o", str(tmp_path / "out")])
    assert not (tmp_path / "out").exists()


def test_csv_to_md_converts_the_csv_files_that_git_does_not_ignore(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    subprocess.run(["git", "init", "--quiet", str(tmp_path)], check=True)
    # Git quotes an ignored name that is not ASCII, unless it separates the names with NULs;
    # core.quotePath turns that quoting on here, whatever the user's Git configuration says.
    subprocess.run(["git", "-C", str(tmp_path), "config", "core.quotePath", "true"], check=True)
    (tmp_path / ".gitignore").write_text("ignored.csv\n\u00e9bauche.csv\n", encoding="utf-8")
    for name in (
        "kept.csv",
        "ignored.csv",
        "\u00e9bauche.csv",
        "nested/also kept.csv",
        "r\u00e9sum\u00e9.csv",
    ):
        (tmp_path / name).parent.mkdir(exist_ok=True)
        (tmp_path / name).write_text("Name\nvalue\n", encoding="utf-8")
    (tmp_path / "empty.csv").write_text("", encoding="utf-8")

    assert main(["csv-to-md", str(tmp_path)]) == 0

    assert sorted(path.relative_to(tmp_path).as_posix() for path in tmp_path.rglob("*.md")) == [
        "kept.md",
        "nested/also kept.md",
        "r\u00e9sum\u00e9.md",
    ]
    assert f"Skipped (empty): {tmp_path / 'empty.csv'}" in capsys.readouterr().out


def test_csv_to_md_reports_a_folder_without_csv_files(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["csv-to-md", str(tmp_path)]) == 0
    assert capsys.readouterr().out == "No CSV files found.\n"


def test_csv_to_md_converts_a_folder_that_git_ignores_unless_asked_to_skip_it(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    (scratch / "table.csv").write_text("Name\nvalue\n", encoding="utf-8")
    (tmp_path / ".gitignore").write_text("/scratch/\n", encoding="utf-8")
    subprocess.run(["git", "init", "--quiet", str(tmp_path)], check=True)

    assert main(["csv-to-md", str(scratch), "--respect-gitignore"]) == 0
    assert capsys.readouterr().out == (
        "No CSV files found once Git-ignored files are skipped; "
        "--no-respect-gitignore includes them.\n"
    )
    assert main(["csv-to-md", str(scratch)]) == 0
    assert (scratch / "table.md").is_file()


def test_csv_to_md_converts_git_ignored_files_on_request(tmp_path: Path) -> None:
    subprocess.run(["git", "init", "--quiet", str(tmp_path)], check=True)
    (tmp_path / ".gitignore").write_text("ignored.csv\n", encoding="utf-8")
    (tmp_path / "ignored.csv").write_text("Name\nvalue\n", encoding="utf-8")

    assert main(["csv-to-md", str(tmp_path), "--no-respect-gitignore"]) == 0

    assert (tmp_path / "ignored.md").is_file()


def test_csv_to_md_finds_csv_files_in_any_case_outside_dot_entries(tmp_path: Path) -> None:
    for name in ("UPPER.CSV", ".hidden.csv", ".venv/package/data.csv", "sub/.cache/data.csv"):
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text("Name\nvalue\n", encoding="utf-8")

    assert main(["csv-to-md", str(tmp_path)]) == 0

    assert [path.relative_to(tmp_path).as_posix() for path in tmp_path.rglob("*.md")] == [
        "UPPER.md"
    ]


def test_csv_to_md_converts_the_csv_files_in_the_folder_not_those_git_lists(
    tmp_path: Path,
) -> None:
    # Git's index lists a deleted file until the deletion is staged.
    for name in ("kept.csv", "deleted.csv"):
        (tmp_path / name).write_text("Name\nvalue\n", encoding="utf-8")
    subprocess.run(["git", "init", "--quiet", str(tmp_path)], check=True)
    subprocess.run(["git", "-C", str(tmp_path), "add", "deleted.csv"], check=True)
    (tmp_path / "deleted.csv").unlink()

    assert main(["csv-to-md", str(tmp_path)]) == 0

    assert [path.name for path in tmp_path.glob("*.md")] == ["kept.md"]


def test_csv_to_md_reports_a_missing_input(tmp_path: Path) -> None:
    missing = tmp_path / "missing.csv"
    message = f"^csv-to-md: error: not found: {re.escape(str(missing))}$"
    with pytest.raises(SystemExit, match=message):
        main(["csv-to-md", str(missing)])


@pytest.mark.parametrize(
    ("name", "output"),
    [
        pytest.param("notes.md", None, id="markdown"),
        # notes.MD's page is notes.md, which is notes.MD itself where the file system ignores case.
        pytest.param("notes.MD", None, id="other-case"),
        pytest.param("notes.md", "new/..", id="output-folder"),
    ],
)
def test_csv_to_md_never_writes_a_page_over_its_input(
    tmp_path: Path, name: str, output: str | None
) -> None:
    source = tmp_path / name
    source.write_text("# Notes\n\nSome text\n", encoding="utf-8")
    options = ["-o", str(tmp_path / output)] if output else []

    if output or (tmp_path / "notes.md").exists():
        message = f"^csv-to-md: error: {re.escape(str(source))}: its page would replace it$"
        with pytest.raises(SystemExit, match=message):
            main(["csv-to-md", str(source), *options])
        assert list(tmp_path.iterdir()) == [source]
    else:
        assert main(["csv-to-md", str(source), *options]) == 0
    assert source.read_text(encoding="utf-8") == "# Notes\n\nSome text\n"


def test_csv_to_md_checks_every_page_before_writing_any(tmp_path: Path) -> None:
    for name in ("a.csv", "b.csv"):
        (tmp_path / name).write_text("Name\nvalue\n", encoding="utf-8")
    # Where b.csv's page would go, a hard link to b.csv.
    (tmp_path / "b.md").hardlink_to(tmp_path / "b.csv")

    with pytest.raises(SystemExit, match=r"b\.csv: its page would replace it$"):
        main(["csv-to-md", str(tmp_path)])

    assert not (tmp_path / "a.md").exists()
    assert (tmp_path / "b.csv").read_text(encoding="utf-8") == "Name\nvalue\n"


if sys.platform == "linux":
    # Linux tells a.csv from a.CSV.

    def test_csv_to_md_refuses_two_files_that_would_become_one_page(tmp_path: Path) -> None:
        for name in ("a.csv", "a.CSV"):
            (tmp_path / name).write_text("Name\nvalue\n", encoding="utf-8")
        first, second, page = (
            re.escape(str(tmp_path / name)) for name in ("a.CSV", "a.csv", "a.md")
        )

        with pytest.raises(
            SystemExit, match=f"^csv-to-md: error: {first} and {second} would both become {page}$"
        ):
            main(["csv-to-md", str(tmp_path)])

        assert sorted(path.name for path in tmp_path.iterdir()) == ["a.CSV", "a.csv"]


@pytest.mark.parametrize(
    ("content", "header"),
    [
        pytest.param(
            b"\xef\xbb\xbfName,Value\nalpha,1\n", "| Name | Value |", id="byte-order-mark"
        ),
        pytest.param(b"Name;Value\nalpha;1\n", "| Name | Value |", id="semicolon"),
        pytest.param(b"Name\tValue\nalpha\t1\n", "| Name | Value |", id="tab"),
        pytest.param(
            b'"Name, full";Value\n"alpha, a";1\n', "| Name, full | Value |", id="quoted-comma"
        ),
        pytest.param(b"Name;alias,Value\nx;y,1\n", "| Name;alias | Value |", id="tie-is-comma"),
        pytest.param(
            b"Name;Price, EUR;Count\nx;1,5;2\n",
            "| Name | Price, EUR | Count |",
            id="semicolon-outnumbers-a-comma",
        ),
        pytest.param(b"Name\nalpha\n", "| Name |", id="one-column"),
    ],
)
def test_csv_encoding_and_delimiter_are_detected(
    tmp_path: Path, content: bytes, header: str
) -> None:
    source = tmp_path / "signals.csv"
    source.write_bytes(content)
    table = [line for line in csv_to_md.csv_to_md(source).splitlines() if line.startswith("|")]
    assert table[0] == header
    assert len(table) == 3


def test_csv_to_md_titles_the_table_by_its_file_name(tmp_path: Path) -> None:
    source = tmp_path / "pin-assignments.csv"
    source.write_text("Pin\nA1\n", encoding="utf-8")
    assert csv_to_md.csv_to_md(source).splitlines()[0] == "# pin assignments"


def test_csv_to_md_names_the_row_wider_than_the_header(tmp_path: Path) -> None:
    source = tmp_path / "pins.csv"
    source.write_text("Pin,Ball\nA1,B2\nA2,B3,extra\n", encoding="utf-8")
    with pytest.raises(
        ValueError, match=r"row 3 has 3 cells but the header has 2; refusing to discard data$"
    ):
        csv_to_md.csv_to_md(source)


@pytest.mark.parametrize(
    ("content", "message"),
    [
        # As Excel's "CSV (Comma delimited)" saves it in Western Europe, in Windows-1252.
        pytest.param(
            "Name,Reading\nprobe,25°C\n".encode("cp1252"),
            r"not UTF-8 \(.* byte 0xb0 in position 21: .*\); save it as CSV UTF-8",
            id="not-utf-8",
        ),
        pytest.param(b"Name\n" + b"x" * 200_000 + b"\n", "field larger than field limit", id="csv"),
    ],
)
def test_csv_to_md_names_a_file_that_it_cannot_read(
    tmp_path: Path, content: bytes, message: str
) -> None:
    source = tmp_path / "probes.csv"
    source.write_bytes(content)
    with pytest.raises(SystemExit, match=f"^csv-to-md: error: {re.escape(str(source))}: {message}"):
        main(["csv-to-md", str(source)])


def test_csv_to_md_converts_every_csv_file_of_a_folder_outside_git(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    source = tmp_path / "tables"
    for name in ("kept.csv", "nested/deeper/also kept.csv"):
        (source / name).parent.mkdir(parents=True, exist_ok=True)
        (source / name).write_text("Name\nvalue\n", encoding="utf-8")
    output = tmp_path / "converted"
    nested = output / "nested" / "deeper" / "also kept.md"

    assert main(["csv-to-md", str(source), "--dry-run", "-o", str(output)]) == 0
    assert not output.exists()
    assert capsys.readouterr().out == (
        f"Would write: {output / 'kept.md'}\nWould write: {nested}\n"
    )
    assert main(["csv-to-md", str(source), "-o", str(output)]) == 0
    assert sorted(path.relative_to(output).as_posix() for path in output.rglob("*.md")) == [
        "kept.md",
        "nested/deeper/also kept.md",
    ]


def test_an_unknown_delimiter_name_is_refused(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as stopped:
        main(["csv-to-md", "table.csv", "--delimiter", "pipe"])
    assert stopped.value.code == 2
    assert "argument --delimiter: invalid choice: 'pipe'" in capsys.readouterr().err


def test_the_delimiter_option_overrides_detection(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    source = tmp_path / "signals.csv"
    source.write_text("Name,alias;Value\nx,y;1\n", encoding="utf-8")
    assert main(["csv-to-md", str(source), "--delimiter", "semicolon"]) == 0
    assert capsys.readouterr().out == f"Written: {source.with_suffix('.md')}\n"
    table = source.with_suffix(".md").read_text(encoding="utf-8").splitlines()[4:]
    assert table == ["| Name,alias | Value |", "| --- | --- |", "| x,y | 1 |"]


@pytest.mark.parametrize("command", ["excel-to-md", "excel-to-csv"])
def test_a_workbook_that_expands_too_far_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, command: str
) -> None:
    source = tmp_path / "workbook.xlsx"
    workbook = openpyxl.Workbook()
    workbook.save(source)
    workbook.close()
    monkeypatch.setattr(packages, "MAX_EXPANDED_SIZE", 0)
    load = mock.Mock(side_effect=AssertionError("the workbook was opened"))
    monkeypatch.setattr(openpyxl, "load_workbook", load)
    with pytest.raises(SystemExit, match=rf"^{command}: error: .*workbook\.xlsx expands to"):
        main([command, str(source)])
    load.assert_not_called()
