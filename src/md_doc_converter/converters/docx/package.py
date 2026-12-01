"""Read a Word package safely, every part once; the source document is never changed."""

from __future__ import annotations

import ntpath
import re
import stat
import zipfile
import zlib
from pathlib import PurePosixPath
from xml.etree import ElementTree as ET

from md_doc_converter.converters.docx import ooxml as _ooxml
from md_doc_converter.converters.docx.models import (
    ConversionPaths,
    PackageError,
    WordPackage,
    relationships_part_of,
)
from md_doc_converter.converters.docx.ooxml import PACKAGE_REL, WORD
from md_doc_converter.converters.packages import Reader, TooLarge, is_compound_file, too_large

# Strict Office Open XML names the elements and relationships of the Transitional form, which
# Word writes by default, in its own namespaces; Transitional allows every Strict value.
_STRICT = (
    rb"http://purl\.oclc\.org/ooxml/(wordprocessingml|drawingml|officeDocument|schemaLibrary)/"
)
# A start tag, and in it an attribute whose value is such a namespace's name: a namespace
# declaration, a relationship's type or the kind of a DrawingML graphic. Text, and the values of
# other attributes, such as a link's target, can name one too, and stay as written.
_START_TAG = re.compile(rb"""<[^!?/<>](?:[^<>"']|"[^"]*"|'[^']*')*>""")
_NAMESPACE_NAME = re.compile(rb"""(\s(?:xmlns(?::[^\s=]+)?|Type|uri)\s*=\s*["'])""" + _STRICT)
# The type of the package's relationship to its main document part in a Strict package.
_STRICT_DOCUMENT = "http://purl.oclc.org/ooxml/officeDocument/relationships/officeDocument"


def _strict(parts: dict[str, bytes]) -> bool:
    """Whether the package is Strict: its relationships name its main document part so."""
    try:
        relationships = _ooxml.read_xml("_rels/.rels", parts["_rels/.rels"])
    except KeyError, ET.ParseError:
        return False
    return any(
        relation.get("Type") == _STRICT_DOCUMENT
        for relation in relationships.iter(PACKAGE_REL + "Relationship")
    )


def _transitional(parts: dict[str, bytes]) -> dict[str, bytes]:
    """The parts of a Strict package in the Transitional form, which the conversion reads: the
    namespaces that its XML parts declare, and its relationship types and DrawingML graphics,
    named as the Transitional form names them."""

    def transitional(tag: re.Match[bytes]) -> bytes:
        return _NAMESPACE_NAME.sub(rb"\1http://schemas.openxmlformats.org/\2/2006/", tag[0])

    return {
        name: _START_TAG.sub(transitional, data)
        if name.endswith((".xml", ".rels")) and b"http://purl.oclc.org/ooxml/" in data
        else data
        for name, data in parts.items()
    }


def _part_of(parts: dict[str, bytes], candidates: list[str], default: str) -> str:
    """The first candidate part in the package, else *default*."""
    return next((name for name in candidates if name in parts), default)


def read_package(paths: ConversionPaths) -> WordPackage:
    """Read every part once, in pieces; raise PackageError for a package that is unsafe or
    cannot be read."""
    if is_compound_file(paths.source):
        raise PackageError(
            f"Cannot read {paths.source}: it is encrypted, or in the Word 97-2003 format; "
            "convert an unencrypted .docx copy"
        )
    try:
        with zipfile.ZipFile(paths.source) as archive:
            entries = archive.infolist()
            problem = too_large(entries)
            if problem is not None:
                raise PackageError(f"DOCX package {problem}")
            names = [entry.filename for entry in entries]
            if len(names) != len(set(names)):
                raise PackageError("DOCX contains ambiguous duplicate package member names")
            for entry in entries:
                name = PurePosixPath(entry.filename)
                if entry.flag_bits & 1:
                    raise PackageError("Encrypted DOCX package members are not supported")
                # Windows reads a segment such as D: as a drive, x.png:y as a stream of x.png,
                # NUL as a device and x.png. as x.png; isreserved finds all but a leading drive.
                if (
                    name.is_absolute()
                    or ".." in name.parts
                    or "\\" in entry.filename
                    or ":" in entry.filename
                    or ntpath.isreserved(entry.filename)
                ):
                    raise PackageError(f"Unsafe DOCX package member: {entry.filename!r}")
                if stat.S_ISLNK(entry.external_attr >> 16):
                    raise PackageError(f"Symlink in DOCX package: {entry.filename!r}")
            reader = Reader(archive)
            raw = {entry.filename: b"".join(reader.pieces(entry)) for entry in entries}
            parts = _transitional(raw) if _strict(raw) else raw
        # The package relationships name the main document part, which Word calls
        # word/document.xml; the parts it uses are found through its own relationships.
        package_relationships = (
            _ooxml.read_xml("_rels/.rels", parts["_rels/.rels"])
            if "_rels/.rels" in parts
            else ET.Element(PACKAGE_REL + "Relationships")
        )
        document = _part_of(
            parts,
            _ooxml.related_parts(package_relationships, "", "officeDocument"),
            "word/document.xml",
        )
        root = _ooxml.read_xml(document, parts[document])
        relationships_part = relationships_part_of(document)
        relationships = (
            _ooxml.read_xml(relationships_part, parts[relationships_part])
            if relationships_part in parts
            else ET.Element(PACKAGE_REL + "Relationships")
        )
        styles_part, numbering_part = (
            _part_of(
                parts,
                _ooxml.related_parts(relationships, document, kind),
                f"word/{kind}.xml",
            )
            for kind in ("styles", "numbering")
        )
        styles = (
            _ooxml.read_xml(styles_part, parts[styles_part])
            if styles_part in parts
            else ET.Element(WORD + "styles")
        )
    except TooLarge as error:
        raise PackageError(f"DOCX package {error}") from error
    except (
        zipfile.BadZipFile,
        zipfile.LargeZipFile,
        ET.ParseError,
        KeyError,
        NotImplementedError,
        EOFError,
        zlib.error,
    ) as error:
        raise PackageError(f"Cannot read DOCX package {paths.source}: {error}") from error
    return WordPackage(
        entries, parts, root, relationships, styles, document, styles_part, numbering_part
    )
