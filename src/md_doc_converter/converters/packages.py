"""Checks on the ZIP packages that Word and Excel files are, before and as they are read."""

from __future__ import annotations

import importlib
import zipfile
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import IO

MIB = 1024 * 1024
# A crafted package can expand to far more than its own size; its parts are read into memory.
MAX_EXPANDED_SIZE = 1024 * MIB
# Office saves a document encrypted with a password or by rights management, and the 97-2003
# formats (.doc, .xls), as an OLE compound file, which starts with this signature.
_COMPOUND_FILE = bytes.fromhex("d0cf11e0a1b11ae1")
# The flag of an encrypted ZIP member, as a ZIP tool can write one.
_ENCRYPTED = 0x1


def _error(module: str, name: str) -> tuple[type[Exception], ...]:
    """The exception *name* of *module*, or none where Python lacks the module, as zipfile
    allows."""
    try:
        return (getattr(importlib.import_module(module), name),)
    except ImportError:
        return ()


# What zipfile's LZMA and Zstandard decompressors raise for damaged data; bz2 raises an OSError.
_DAMAGED = (*_error("lzma", "LZMAError"), *_error("compression.zstd", "ZstdError"))


class TooLarge(Exception):
    """A package of which more than MAX_EXPANDED_SIZE bytes are read, as its message says."""


def _expands(expanded: str) -> str:
    return f"expands to {expanded} the {MAX_EXPANDED_SIZE // MIB:,} MiB that md-doc-converter reads"


def too_large(entries: Iterable[zipfile.ZipInfo]) -> str | None:
    """Why a package whose members are *entries* is too large to read, or None.

    Python's zipfile returns no more of a member than the size that it declares, so the sizes
    can be checked before any member is read. `Reader` bounds what is decompressed.
    """
    expanded = sum(entry.file_size for entry in entries)
    if expanded <= MAX_EXPANDED_SIZE:
        return None
    return _expands(f"{expanded / MIB:,.0f} MiB, more than")


class Reader:
    """Reads the members of a ZIP package in pieces, and no more than MAX_EXPANDED_SIZE bytes.

    zipfile decompresses as much of a member as a read asks for before it cuts the result to
    the member's declared size: read whole, a crafted member of a few kilobytes that declares
    one byte can take gigabytes of memory. The bytes read are counted against the limit, so
    that it holds whatever the members declare.
    """

    def __init__(self, archive: zipfile.ZipFile) -> None:
        self._archive = archive
        self._expanded = 0

    def pieces(self, entry: zipfile.ZipInfo, size: int = MIB) -> Iterator[bytes]:
        """The bytes of the member *entry*, in pieces of at most *size* bytes; TooLarge as soon
        as more than MAX_EXPANDED_SIZE bytes of the package are read, and a BadZipFile that
        names an encrypted member, as for other damage."""
        # zipfile raises RuntimeError for an encrypted member that it is given no password for.
        if entry.flag_bits & _ENCRYPTED:
            raise zipfile.BadZipFile(f"{entry.filename} is encrypted")
        with self._archive.open(entry) as stream:
            while piece := _read(stream, entry, size):
                self._expanded += len(piece)
                if self._expanded > MAX_EXPANDED_SIZE:
                    raise TooLarge(_expands("more than"))
                yield piece


def _read(stream: IO[bytes], entry: zipfile.ZipInfo, size: int) -> bytes:
    """Up to *size* bytes of *stream*, the member *entry*; a BadZipFile that names it, as for
    other damage, for data that bz2, lzma or Zstandard find damaged."""
    try:
        return stream.read(size)
    except (*_DAMAGED, OSError) as error:
        # bz2's error has no errno, which an error reading the file has.
        if isinstance(error, OSError) and error.errno is not None:
            raise
        raise zipfile.BadZipFile(f"{entry.filename}: {error}") from error


def is_compound_file(path: Path) -> bool:
    """Whether *path* is an OLE compound file: encrypted, or in an Office 97-2003 format."""
    with path.open("rb") as file:
        return file.read(len(_COMPOUND_FILE)) == _COMPOUND_FILE
