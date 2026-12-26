"""Convert CSV files to Markdown pages, as docs/excel-and-csv.md describes.

gitignore.py decides which Git-ignored entries a folder input skips, and markdown/tables.py
writes each page.
"""

import argparse
import csv
import io
import re
import sys
from pathlib import Path

from md_doc_converter import gitignore
from md_doc_converter.console import Console, activated, active
from md_doc_converter.converters import outputs
from md_doc_converter.markdown.tables import table_page, trim_empty_edges

# The delimiters that detection chooses from, by name; on a tie the first wins.
DELIMITERS = {"comma": ",", "semicolon": ";", "tab": "\t"}


# The line that tells Excel the delimiter, such as sep=;, before the header line.
_SEPARATOR_LINE = re.compile(r"sep=([^\"\r\n])(?:\r\n?|\n|\Z)", re.IGNORECASE)


def detect_delimiter(text: str) -> str:
    """The delimiter of CSV *text*: the most frequent of comma, semicolon and tab outside
    quotes in its header line. A comma wins a tie, and is the default."""
    counts = dict.fromkeys(DELIMITERS.values(), 0)
    quoted = False
    for character in text:
        if character == '"':
            quoted = not quoted
        elif not quoted:
            if character in "\r\n":
                break
            if character in counts:
                counts[character] += 1
    return max(counts, key=counts.__getitem__)


def csv_to_md(csv_path: Path, delimiter: str | None = None) -> str:
    """The page for the CSV file *csv_path*, or "" when it holds no text. *delimiter* is
    detected from its header line, or read from a line for Excel above it, unless given.

    A file that it cannot convert raises ValueError, which names the file.
    """
    try:
        # Excel's "CSV UTF-8" starts the file with a byte-order mark, which is not data.
        text = csv_path.read_text(encoding="utf-8-sig")
    except UnicodeDecodeError as error:
        raise ValueError(f"{csv_path}: not UTF-8 ({error}); save it as CSV UTF-8") from error
    if separator := _SEPARATOR_LINE.match(text):
        text = text[separator.end() :]
        delimiter = delimiter or separator[1]
    reader = csv.reader(
        io.StringIO(text, newline=""), delimiter=delimiter or detect_delimiter(text)
    )
    try:
        rows = trim_empty_edges(list(reader))
        if not rows:
            return ""
        return table_page(
            rows,
            title=csv_path.stem.replace("-", " "),
            source=csv_path.name,
            command="csv-to-md",
        )
    except (csv.Error, ValueError) as error:
        raise ValueError(f"{csv_path}: {error}") from error


def find_csv_files(folder: Path, skip_ignored: bool) -> tuple[list[Path], bool]:
    """The CSV files in *folder* and its subfolders, sorted, and whether skipping what Git
    ignores, with *skip_ignored*, left out a CSV file or a folder. Links to folders are not
    followed."""
    found: list[Path] = []
    left_out = False
    for directory, folders, files in folder.walk():
        folders[:] = [name for name in folders if not name.startswith(".")]
        names = [
            name for name in files if not name.startswith(".") and name.lower().endswith(".csv")
        ]
        ignored = gitignore.git_ignored([*folders, *names], directory) if skip_ignored else set()
        left_out = left_out or bool(ignored)
        folders[:] = [name for name in folders if name not in ignored]
        found.extend(directory / name for name in names if name not in ignored)
    return sorted(found), left_out


def convert(
    input_path: str,
    output_dir: str | None = None,
    dry_run: bool = False,
    delimiter: str | None = None,
    respect_gitignore: bool | None = None,
    replace_generated: bool = False,
) -> None:
    src = Path(input_path)
    if not src.exists():
        raise FileNotFoundError(f"not found: {input_path}")

    left_out = False
    if src.is_dir():
        skip_ignored = gitignore.skips_ignored(respect_gitignore, src)
        csv_files, left_out = find_csv_files(src, skip_ignored)
    else:
        csv_files = [src]

    if not csv_files:
        hint = " once Git-ignored files are skipped; --no-respect-gitignore includes them"
        print(f"No CSV files found{hint if left_out else ''}.")
        return

    pages: list[tuple[Path, Path]] = []
    sources: dict[Path, Path] = {}
    for csv_path in csv_files:
        out = Path(output_dir) if output_dir else csv_path.parent
        if output_dir and src.is_dir():
            out /= csv_path.parent.relative_to(src)
        md_path = out / f"{csv_path.stem}.md"
        # Such as a Markdown file given by mistake. Resolved, the paths match through folders
        # that writing would make; samefile matches another name for the input, such as one in
        # another case where the file system ignores case.
        if md_path.resolve() == csv_path.resolve() or (
            md_path.exists() and md_path.samefile(csv_path)
        ):
            raise ValueError(f"{csv_path}: its page would replace it")
        # Such as a.csv and a.CSV, where the file system tells case apart.
        other = sources.setdefault(md_path.resolve(), csv_path)
        if other != csv_path:
            raise ValueError(f"{other} and {csv_path} would both become {md_path}")
        pages.append((csv_path, md_path))
    if not replace_generated:
        outputs.refuse_existing(md_path for _csv_path, md_path in pages)

    failed = False
    for csv_path, md_path in pages:
        try:
            md_text = csv_to_md(csv_path, delimiter)
        except (OSError, ValueError) as error:
            if not src.is_dir():
                raise
            active().error(str(error))
            failed = True
            continue
        if not md_text:
            print(f"Skipped (empty): {csv_path}")
            continue

        if dry_run:
            print(f"Would write: {md_path}")
        else:
            md_path.parent.mkdir(parents=True, exist_ok=True)
            md_path.write_text(md_text, encoding="utf-8", newline="\n")
            print(f"Written: {md_path}")
    if failed:
        sys.exit(1)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        prog="md-doc-converter csv-to-md",
        description="Convert CSV files to Markdown tables",
    )
    parser.add_argument(
        "input",
        metavar="PATH",
        help="CSV file, or a folder to search with its subfolders",
    )
    parser.add_argument(
        "-o",
        "--output-dir",
        metavar="DIR",
        help="Folder to write in, keeping a folder input's subfolders (default: each CSV's folder)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Show what would be written without creating files",
    )
    outputs.add_option(parser)
    parser.add_argument(
        "--delimiter",
        choices=DELIMITERS,
        help="Field delimiter (default: detected from each file's header line)",
    )
    gitignore.add_option(parser)
    args = parser.parse_args(argv)
    delimiter = DELIMITERS[args.delimiter] if args.delimiter else None

    with activated(Console("csv-to-md")):
        try:
            convert(
                args.input,
                args.output_dir,
                args.dry_run,
                delimiter,
                args.respect_gitignore,
                args.replace_generated,
            )
        except (OSError, UnicodeError, csv.Error, ValueError) as error:
            sys.exit(f"csv-to-md: error: {error}")
