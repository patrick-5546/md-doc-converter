"""The --replace-generated option of the commands that write a file for each table, and the
check that refuses to replace files without it."""

import argparse
from collections.abc import Iterable
from pathlib import Path


def add_option(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--replace-generated",
        action="store_true",
        help="Allow replacing existing files",
    )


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
