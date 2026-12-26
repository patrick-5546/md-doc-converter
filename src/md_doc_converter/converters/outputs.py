"""The --replace-generated option of the commands that write a file for each table, and the
checks of the files that a command would write."""

import argparse
from collections.abc import Iterable
from pathlib import Path


def add_option(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--replace-generated",
        action="store_true",
        help="Allow replacing existing files",
    )


def refuse_shared(written: Iterable[tuple[Path, Path]]) -> None:
    """Raise ValueError if two sources would write one file, given each source with its output.

    Such as a.csv and a.CSV, where the file system tells case apart.
    """
    sources: dict[Path, Path] = {}
    for source, output in written:
        other = sources.setdefault(output.resolve(), source)
        if other != source:
            raise ValueError(f"{other} and {source} would both become {output}")


def refuse_existing(outputs: Iterable[Path]) -> None:
    """Raise ValueError, naming each of *outputs* that exists, unless none does."""
    existing = [str(path) for path in outputs if path.exists()]
    if len(existing) == 1:
        raise ValueError(
            f"output already exists: {existing[0]}; use --replace-generated to replace it"
        )
    if existing:
        raise ValueError(
            f"{len(existing)} outputs already exist; use --replace-generated to replace them:\n  "
            + "\n  ".join(existing)
        )
