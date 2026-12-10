"""ZIP packages, such as Word and Excel files, whose compressed data is damaged or encrypted."""

from __future__ import annotations

import struct
import zipfile
from pathlib import Path

# The flag of an encrypted ZIP member.
ENCRYPTED = 0x1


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


def encrypt(path: Path, part: str) -> None:
    """Mark the *part* of the package at *path* as encrypted, as a ZIP tool marks a member that
    it encrypts with a password; the data stays as it is."""
    with zipfile.ZipFile(path) as archive:
        parts = {entry.filename: archive.read(entry) for entry in archive.infolist()}
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, data in parts.items():
            archive.writestr(name, data)
        # zipfile writes the central directory, and so its flags, as the archive closes.
        entry = archive.getinfo(part)
        entry.flag_bits |= ENCRYPTED
    data = bytearray(path.read_bytes())
    # The flags of the part's own header, 6 bytes into it.
    data[entry.header_offset + 6] |= ENCRYPTED
    path.write_bytes(bytes(data))
