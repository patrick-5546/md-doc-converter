# Excel and CSV conversion

```sh
md-doc-converter excel-to-md data/pins.xlsx    # a page in data/ for each worksheet
md-doc-converter excel-to-csv data/pins.xlsx   # a CSV file in data/ for each worksheet
md-doc-converter csv-to-md data/pins.csv       # data/pins.md
md-doc-converter excel-to-md data              # the same for every workbook in data/
```

Each worksheet or CSV file becomes a Markdown page that holds its table, written
beside the input unless `-o` names a folder. Each command lists the files it
writes; with `--dry-run`, `excel-to-md` and `csv-to-md` list them without
writing.

If any of those files exists, the command names it and writes nothing. To
convert again, or to replace another file of that name, pass
`--replace-generated`.

## Folders

Given a folder, each command converts every file of its kind in the folder and
its subfolders: those whose names end in `.csv`, or in `.xlsx` or `.xlsm`, in
any case. It writes beside each one or, with `-o`, in the same subfolder of the
`-o` folder. A file that fails is reported, and the others are still converted.

As in a [folder that is rendered](rendering.md#folder-input), entries whose
names begin with `.` are skipped, and so are Git-ignored files, unless Git
ignores the folder itself. The lock files that Office keeps beside open
documents, such as `~$pins.xlsx`, are skipped too.

A worksheet's file is named after the worksheet alone. If workbooks in one
folder have worksheets of the same name, the command names them and writes
nothing; convert each workbook on its own, with its own `-o`.

## Workbooks

`excel-to-md` writes a page for each worksheet, and `excel-to-csv` a CSV file,
from which `csv-to-md` writes the same table. Empty worksheets and chart sheets
are skipped.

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
contents expand to more than 1,024 MiB is refused. So is one with a worksheet
whose text is so far apart that its table would have more than 5,000,000 empty
cells; the message names the farthest cells.

For clean output, each worksheet should:

- contain one table, whose first row is its header;
- contain no populated cells outside the table;
- be named as its page should be titled.

## CSV files

Each page has a heading from the file name, with hyphens as spaces, a note that
it is generated, and the table, without the empty rows and columns around its
text. Short rows are padded; rows wider than the header fail instead of silently
dropping cells.

CSV files are read as UTF-8, with or without the byte-order mark that Excel's
"CSV UTF-8" format writes. Each file's delimiter is detected from its header
line: a comma, or a semicolon or tab, as Excel writes in some languages and
regions. A first line such as `sep=;`, which Excel reads as the delimiter and
doesn't show, gives it instead. `--delimiter` selects one for every file.

## Cell contents

A workbook's cells are written as Excel shows them in a column wide enough for
them, as Excel's own CSV export writes them:

- a number in the General format in at most 11 characters besides a minus
  sign, so `0.1+0.2` shows as `0.3`, `31/3` as `10.33333333`, and
  `123456789012` as `1.23457E+11`;
- a number in a format of digits, with decimals, leading zeros, a thousands
  separator, a percent sign or an exponent, such as `#,##0.00`, `0000`, `0%` and
  `0.00E+00`, as Excel shows it;
- the text around a number in either format, such as the unit of `0.0" V"` or
  the currency symbol of `[$€-2] #,##0.00`;
- a number in a format whose sections have conditions, such as `[<1]0.00;0`,
  in the section that Excel chooses;
- text, `TRUE` and `FALSE` with what their format adds, as `"Rev "@` adds `Rev`,
  unless it would hide them;
- a number or text in any other format, such as the fraction format `# ?/?`, as
  General shows it, with a warning that names the format and the first cell it
  affects;
- a negative number in a section for negative numbers without a minus sign of
  its own, such as `0.00;(0.00)`, and zero in a section for zero without digits,
  such as `0.00;-0.00;"-"`, as General shows them, without a warning;
- a negative number in a section for negative numbers with a minus sign of its
  own, as Excel shows it, such as `-€ 1,234.50` in
  `[$€-2] #,##0.00;[Red]-[$€-2] #,##0.00`;
- dates and times in ISO 8601, such as `2026-11-10 09:30`, whatever their
  format, but with the fractions of a second that it shows;
- durations in an elapsed-time format, such as `[h]:mm:ss`, as Excel shows
  them: 36 hours and 15 minutes as `36:15:00`.

Cell contents and page titles stay literal: backslashes, pipes, HTML-like text,
entity names, code delimiters, and Markdown punctuation remain text, not
formatting. Only GitHub still shows an emoji code such as `:smile:` as an emoji.
A dollar sign that GitHub would read as math is written as
`<span>&#36;</span>`. Identifiers such as `_ctl_s_ready` stay readable. Cell newlines become `<br>`,
surrounding whitespace is trimmed, and tabs become spaces.

A web address in a cell's text shows as typed. `excel-to-md` writes a cell's
link to a web or e-mail address as a Markdown link. Other links, such as those to
a cell or a file, and those of `HYPERLINK` formulas keep only the cell's text.

## After converting

Check empty rows and columns and the file names. It is usually easiest to
correct problems in the workbook and convert again, with `--replace-generated`.
Regenerate the Markdown whenever the workbook or a CSV changes, since readers
see the Markdown, not the workbook.
