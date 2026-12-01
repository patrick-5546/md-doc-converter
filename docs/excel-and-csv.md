# Excel and CSV conversion

```sh
md-doc-converter excel-to-md data/pins.xlsx    # a page in data/ for each worksheet
md-doc-converter excel-to-csv data/pins.xlsx   # a CSV file in data/ for each worksheet
md-doc-converter csv-to-md data                # a page beside each CSV in data/ and its subfolders
```

Each worksheet or CSV file becomes a Markdown page that holds its table, written
beside the input unless `-o` names a folder. Each command lists the files it
writes; with `--dry-run`, `excel-to-md` and `csv-to-md` list them without
writing.

## Workbooks

`excel-to-md` writes a page for each worksheet, and `excel-to-csv` a CSV file,
from which `csv-to-md` writes the same table: `excel-to-csv` quotes every field
of the header row, so that `csv-to-md` takes none of its semicolons or tabs for
the delimiter. Empty worksheets and chart sheets are skipped.

- A page's title is its worksheet's name, and its file's name comes from it: a
  worksheet `Pin Assignments` becomes `Pin-Assignments.md`, titled "Pin
  Assignments".
- In a file name, each space becomes `-`, as Azure DevOps Wiki names pages, and
  each character that Windows or Azure DevOps Wiki does not allow, such as `>`
  or `#`, becomes `_`. A repeated name is numbered, as `Notes-2`.
- The empty rows and columns around the cells that hold text are left out, so
  the first row with text is the table's header.
- Formulas are written as the values Excel saved with them. A workbook saved by
  a program that does not calculate formulas, such as a script, has none, and
  those cells come out empty.
- A worksheet that Excel hides is converted too, and a
  `Hidden in Excel: <sheet name>` line follows the line that names its file, or
  `Very hidden in Excel:` for one that only the VBA editor can show again.

A workbook that is encrypted, in the Excel 97-2003 format (`.xls`), or whose
contents expand to more than 1,024 MiB is refused.

For clean output, each worksheet should:

- contain one table, whose first row is its header;
- contain no populated cells outside the table;
- be named as its page should be titled.

## CSV files

`csv-to-md` converts one CSV file, or every file in a folder and its subfolders
whose name ends in `.csv`, in any case; for a folder, `-o` keeps the relative
subfolders. As in a [folder that is rendered](rendering.md#folder-input),
entries whose names begin with `.` are skipped, and so are Git-ignored files,
unless Git ignores the folder itself. Each page has a heading from the file
name, with hyphens as spaces, a note that it is generated, and the table,
without the empty rows and columns around its text. Short rows are padded; rows
wider than the header fail instead of silently dropping cells. A file whose page
would be the file itself, such as a Markdown file given by mistake, is refused
before any page is written.

CSV files are read as UTF-8, with or without the byte-order mark that Excel's
"CSV UTF-8" format writes. Each file's delimiter is detected from its header
line: a comma, or a semicolon or tab, as Excel writes in some languages and
regions. `--delimiter` selects one for every file.

## Cell contents

A workbook's cells are written as Excel shows them in a column wide enough for
them, as Excel's own CSV export writes them:

- `TRUE` and `FALSE`;
- a number in the General format in at most 11 characters besides a minus
  sign, so `0.1+0.2` shows as `0.3`, `31/3` as `10.33333333`, and
  `123456789012` as `1.23457E+11`;
- a number in a format of digits, with decimals, a thousands separator, and a
  percent sign or an exponent, such as `#,##0.00`, `0%` and `0.00E+00`, as
  Excel shows it, also with a currency symbol in brackets, as
  `[$€-2] #,##0.00` shows `€ 1,234.50`;
- a number in a format whose sections have conditions, such as `[<1]0.00;0`,
  with the section that Excel chooses, so 0.5 shows as `0.50` and 5 as `5`, but
  as General where Excel shows `#####` or leaves out a minus sign;
- a number in any other format, such as one with text, as General shows it;
- a negative number in a format with a section for negative numbers, such as
  `0.00;(0.00)`, and zero in a format with a section for zero, as General shows
  them too;
- dates and times in ISO 8601, such as `2026-11-10 09:30`, whatever their
  format, but with the decimals of a second that it shows, as `09:30:15.250` in
  `hh:mm:ss.000`, and rounded as Excel rounds them;
- durations as Excel shows them in an elapsed-time format, so 36 hours and 15
  minutes shows as `36:15:00` in `[h]:mm:ss` and as `2175:00` in `[mm]:ss`, and
  in one with text, such as `[h]" hours"`, as hours and minutes, with the
  seconds unless they are zero.

Cell contents and page titles stay literal: backslashes, pipes, HTML-like text,
entity names, code delimiters, and Markdown punctuation remain text, not
formatting, and so do a citation-like `@name`, which Pandoc's Markdown reads as
a citation, and an emoji code such as `:smile:`, which GitHub shows as an emoji.
Identifiers such as `_ctl_s_ready` and e-mail addresses stay readable. Cell
newlines become `<br>`, surrounding whitespace is trimmed, and tabs become
spaces.

## After converting

Check empty rows and columns and the file names. It is usually easiest to
correct problems in the workbook and convert again. Regenerate the Markdown
whenever the workbook or a CSV changes, since readers see the Markdown, not the
workbook.
