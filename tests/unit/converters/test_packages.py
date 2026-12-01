"""Limits on the ZIP packages that Word and Excel files are."""

from __future__ import annotations

import tracemalloc
import zipfile
import zlib
from collections.abc import Callable
from pathlib import Path

import openpyxl
import pytest

from md_doc_converter.converters import excel, packages
from md_doc_converter.converters.docx import package as _package
from md_doc_converter.converters.docx import publication as _publication
from tests.support.docx import paragraph, write_docx

MIB = packages.MIB
COMPRESSIONS = [
    pytest.param(zipfile.ZIP_DEFLATED, id="deflate"),
    pytest.param(zipfile.ZIP_BZIP2, id="bzip2"),
]


def members(*sizes: int) -> list[zipfile.ZipInfo]:
    entries = []
    for index, size in enumerate(sizes):
        entry = zipfile.ZipInfo(f"part{index}.xml")
        entry.file_size = size
        entries.append(entry)
    return entries


def holding_more_than_it_declares(path: Path, name: str, compression: int) -> None:
    """Make the member *name* of the package at *path* 32 MiB of zeros, compressed with
    *compression*, which the package's directory declares to be one zero byte, as a crafted
    package can."""
    with zipfile.ZipFile(path) as archive:
        parts = {entry.filename: archive.read(entry) for entry in archive.infolist()}
    parts.pop(name, None)
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        for part, data in parts.items():
            archive.writestr(part, data)
        member = zipfile.ZipInfo(name)
        member.compress_type = compression
        with archive.open(member, "w") as stream:
            for _ in range(32):
                stream.write(bytes(MIB))
        member.file_size, member.CRC = 1, zlib.crc32(b"\0")


def peak_memory[T](read: Callable[[], T]) -> tuple[T, int]:
    """What *read* returns, and the most memory that Python allocates as it runs."""
    tracemalloc.start()
    try:
        return read(), tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()


@pytest.mark.parametrize(
    "sizes",
    [
        pytest.param((), id="empty"),
        pytest.param((packages.MAX_EXPANDED_SIZE,), id="at-the-limit"),
        pytest.param((packages.MAX_EXPANDED_SIZE // 2,) * 2, id="parts-at-the-limit"),
    ],
)
def test_packages_up_to_the_limit_are_read(sizes: tuple[int, ...]) -> None:
    assert packages.too_large(members(*sizes)) is None


def test_the_expanded_size_of_all_parts_counts() -> None:
    sizes = (packages.MAX_EXPANDED_SIZE // 2, packages.MAX_EXPANDED_SIZE // 2 + 3 * packages.MIB)
    assert packages.too_large(members(*sizes)) == (
        "expands to 1,027 MiB, more than the 1,024 MiB that md-doc-converter reads"
    )


def test_reading_stops_as_soon_as_the_parts_expand_past_the_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(packages, "MAX_EXPANDED_SIZE", 3 * MIB)
    path = tmp_path / "package.zip"
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        for name in ("first.bin", "second.bin"):
            archive.writestr(name, bytes(2 * MIB))
    read: list[bytes] = []
    with zipfile.ZipFile(path) as archive:
        reader = packages.Reader(archive)
        pieces = (piece for entry in archive.infolist() for piece in reader.pieces(entry))
        with pytest.raises(
            packages.TooLarge, match=r"^expands to more than the 3 MiB that md-doc-converter reads$"
        ):
            read.extend(pieces)
    assert sum(map(len, read)) == 3 * MIB


# zipfile cuts what it reads of a member to the size that the member declares, but decompresses
# all that a read asks for first.
@pytest.mark.parametrize("compression", COMPRESSIONS)
def test_a_word_part_is_read_in_little_memory_however_much_it_holds(
    tmp_path: Path, compression: int
) -> None:
    source = tmp_path / "crafted.docx"
    write_docx(source, [paragraph("Text")])
    holding_more_than_it_declares(source, "word/media/zeros.bin", compression)
    paths = _publication.validate_paths(source, None)
    package, peak = peak_memory(lambda: _package.read_package(paths))
    assert package.parts["word/media/zeros.bin"] == b"\0"
    assert peak < 8 * MIB


@pytest.mark.parametrize("compression", COMPRESSIONS)
def test_an_excel_part_is_read_in_little_memory_however_much_it_holds(
    tmp_path: Path, compression: int
) -> None:
    source = tmp_path / "crafted.xlsx"
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    assert sheet is not None
    sheet.append(["Signal"])
    workbook.save(source)
    workbook.close()
    # openpyxl reads the theme whole, and keeps it as it is.
    holding_more_than_it_declares(source, "xl/theme/theme1.xml", compression)
    sheets, peak = peak_memory(lambda: excel.worksheets(str(source)))
    assert [found.rows for found in sheets] == [[["Signal"]]]
    assert peak < 8 * MIB
