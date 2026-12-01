"""ZIP packages, such as Word and Excel files, whose compressed data is damaged."""

from __future__ import annotations

import struct
import zipfile
from pathlib import Path


def damage(path: Path, part: str, compression: int) -> None:
    """Write the package at *path* again with *compression*, then replace the start of the
    compressed data of its *part* with zeros, which start no stream of the methods that zipfile
    decompresses."""
    with zipfile.ZipFile(path) as archive:
        parts = {entry.filename: archive.read(entry) for entry in archive.infolist()}
    with zipfile.ZipFile(path, "w", compression) as archive:
        for name, data in parts.items():
            archive.writestr(name, data)
        offset = archive.getinfo(part).header_offset
    data = bytearray(path.read_bytes())
    name_length, extra_length = struct.unpack_from("<HH", data, offset + 26)
    start = offset + 30 + name_length + extra_length
    data[start : start + 16] = bytes(16)
    path.write_bytes(bytes(data))
