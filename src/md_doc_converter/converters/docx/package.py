"""Read a Word package safely, every part once; the source document is never changed."""

from __future__ import annotations

import copy
import ntpath
import posixpath
import re
import stat
import zipfile
import zlib
from pathlib import PurePosixPath
from xml.etree import ElementTree as ET

from md_doc_converter.converters.docx import ooxml as _ooxml
from md_doc_converter.converters.docx.models import (
    DOCUMENT_PART,
    NOTES_PARTS,
    NUMBERING_PART,
    STYLES_PART,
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
    """The parts of a Strict package in the Transitional form, which the conversion reads."""

    def transitional(tag: re.Match[bytes]) -> bytes:
        return _NAMESPACE_NAME.sub(rb"\1http://schemas.openxmlformats.org/\2/2006/", tag[0])

    return {
        name: _START_TAG.sub(transitional, data)
        if name.endswith((".xml", ".rels")) and b"http://purl.oclc.org/ooxml/" in data
        else data
        for name, data in parts.items()
    }


def _relationships_of(name: str, parts: dict[str, bytes]) -> ET.Element:
    """The relationships of the part *name*."""
    part = relationships_part_of(name)
    if part not in parts:
        return ET.Element(PACKAGE_REL + "Relationships")
    return _ooxml.read_xml(part, parts[part])


def _part_of(parts: dict[str, bytes], candidates: list[str], default: str) -> str:
    """The first candidate part in the package, else *default*."""
    return next((name for name in candidates if name in parts), default)


def _absolute_images(data: bytes, source: str) -> bytes:
    """The relationships *data* of the part *source* with its images' targets absolute, so that
    they stay the same when the part moves to another folder."""
    try:
        relationships = _ooxml.read_xml(relationships_part_of(source), data)
    except ET.ParseError:
        return data
    for relation in relationships.iter(PACKAGE_REL + "Relationship"):
        target = relation.get("Target", "")
        if (
            relation.get("Type", "").endswith("/image")
            and relation.get("TargetMode", "").casefold() != "external"
            and not target.startswith("/")
        ):
            path = posixpath.normpath(posixpath.join(posixpath.dirname(source), target))
            relation.set("Target", f"/{path}")
    return ET.tostring(relationships, encoding="utf-8", xml_declaration=True)


def _use_standard_names(
    entries: list[zipfile.ZipInfo], parts: dict[str, bytes], names: dict[str, str]
) -> tuple[list[zipfile.ZipInfo], dict[str, bytes]]:
    """Rename the parts that *names* maps to the names that Word usually gives them, with their
    relationships. Pandoc looks for most of them only by those names.

    A part that has such a name but is not the one in use goes, since Word does not show it.
    """
    moved = {old: new for old, new in names.items() if old != new}
    for old, new in list(moved.items()):
        relationships = relationships_part_of(old)
        moved[relationships] = relationships_part_of(new)
        if relationships in parts and posixpath.dirname(old) != posixpath.dirname(new):
            parts = {**parts, relationships: _absolute_images(parts[relationships], old)}
    used: list[zipfile.ZipInfo] = []
    renamed: dict[str, bytes] = {}
    for entry in entries:
        old = entry.filename
        if old in moved:
            entry = copy.copy(entry)
            entry.filename = moved[old]
        elif old in moved.values():
            continue
        used.append(entry)
        renamed[entry.filename] = parts[old]
    return used, renamed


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
        # The package relationships name the main document part, and its own relationships the
        # parts that it uses.
        package_relationships = (
            _ooxml.read_xml("_rels/.rels", parts["_rels/.rels"])
            if "_rels/.rels" in parts
            else ET.Element(PACKAGE_REL + "Relationships")
        )
        document = _part_of(
            parts,
            _ooxml.related_parts(package_relationships, "", "officeDocument"),
            DOCUMENT_PART,
        )
        root = _ooxml.read_xml(document, parts[document])
        relationships = _relationships_of(document, parts)
        names = {document: DOCUMENT_PART}
        for standard in (STYLES_PART, NUMBERING_PART, *NOTES_PARTS):
            kind = PurePosixPath(standard).stem
            related = _ooxml.related_parts(relationships, document, kind)
            names[_part_of(parts, related, standard)] = standard
        entries, parts = _use_standard_names(entries, parts, names)
        if document != DOCUMENT_PART:
            for relation in package_relationships.iter(PACKAGE_REL + "Relationship"):
                if relation.get("Type", "").endswith("/officeDocument"):
                    relation.set("Target", DOCUMENT_PART)
            parts["_rels/.rels"] = ET.tostring(
                package_relationships, encoding="utf-8", xml_declaration=True
            )
            relationships = _relationships_of(DOCUMENT_PART, parts)
        styles = (
            _ooxml.read_xml(STYLES_PART, parts[STYLES_PART])
            if STYLES_PART in parts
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
    return WordPackage(entries, parts, root, relationships, styles)
