"""The Word file: parts that are damaged, nested too deeply or stored in another form."""

from __future__ import annotations

import re
import zipfile
from pathlib import Path
from unittest import mock
from xml.etree import ElementTree as ET

import pytest

from md_doc_converter.converters import packages
from md_doc_converter.converters.docx import models as _models
from md_doc_converter.converters.docx import ooxml as _ooxml
from md_doc_converter.converters.docx import pipeline as _pipeline
from md_doc_converter.converters.docx import reference as _reference
from md_doc_converter.converters.docx.prepare import document as _document
from tests.support.converter import Converter, Relations
from tests.support.docx import (
    PNG,
    R,
    W,
    cell,
    footnotes,
    hyperlink,
    image,
    numbered,
    numbering_xml,
    paragraph,
    row,
    table,
    with_note,
    word_style,
    write_docx,
)
from tests.support.packages import damage


def test_an_encrypted_or_word_97_document_is_refused_before_conversion(
    source: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Both are OLE compound files rather than ZIP packages.
    source.write_bytes(bytes.fromhex("d0cf11e0a1b11ae1") + b"EncryptedPackage")
    run = mock.Mock()
    monkeypatch.setattr(_reference, "run_command", run)
    with pytest.raises(
        _models.PackageError,
        match=r"it is encrypted, or in the Word 97-2003 format; "
        r"convert an unencrypted \.docx copy$",
    ):
        _pipeline.convert_docx(source)
    run.assert_not_called()


def test_a_damaged_package_is_refused_with_the_reason(source: Path) -> None:
    source.write_bytes(b"PK not a zip")
    with pytest.raises(
        _models.PackageError, match=r"^Cannot read DOCX package .+: File is not a zip file$"
    ):
        _pipeline.convert_docx(source)


def test_a_part_whose_lzma_data_is_damaged_is_refused_with_its_name(source: Path) -> None:
    write_docx(source, [paragraph("Text")])
    damage(source, "word/document.xml", zipfile.ZIP_LZMA)
    with pytest.raises(
        _models.PackageError, match=r"^Cannot read DOCX package .+: word/document\.xml: .+$"
    ):
        _pipeline.convert_docx(source)


@pytest.mark.parametrize(
    "name",
    [
        pytest.param("D:/image.png", id="drive"),
        pytest.param("image.png:hidden", id="stream"),
        pytest.param("NUL", id="device"),
        pytest.param("con.png", id="device-with-extension"),
        pytest.param("image.png.", id="trailing-dot"),
    ],
)
def test_a_part_name_that_windows_would_write_elsewhere_is_refused(source: Path, name: str) -> None:
    write_docx(
        source,
        [image()],
        relations=(("image", "image", f"media/{name}", "Internal"),),
        media={name: PNG},
    )
    with pytest.raises(
        _models.PackageError, match=rf"^Unsafe DOCX package member: 'word/media/{name}'$"
    ):
        _pipeline.convert_docx(source)
    assert not source.with_suffix(".md").exists()


def _rename_parts(source: Path, names: dict[str, str]) -> None:
    """Rename parts of the Word document *source*, by name, with their relationships. The
    document's and the package's own relationships follow, as absolute targets."""
    with zipfile.ZipFile(source) as archive:
        parts = {name: archive.read(name) for name in archive.namelist()}
    for part in ("_rels/.rels", "word/_rels/document.xml.rels"):
        for old, new in names.items():
            for target in (old, old.removeprefix("word/")):
                parts[part] = parts[part].replace(
                    f'Target="{target}"'.encode(), f'Target="/{new}"'.encode()
                )
    names = names | {
        _models.relationships_part_of(old): _models.relationships_part_of(new)
        for old, new in names.items()
    }
    with zipfile.ZipFile(source, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, data in parts.items():
            archive.writestr(names.get(name, name), data)


@pytest.mark.parametrize(
    ("names", "picture", "note"),
    [
        pytest.param({}, "image.png", "note.png", id="standard"),
        pytest.param(
            {
                f"word/{name}.xml": f"word/{name}2.xml"
                for name in ("document", "styles", "numbering", "footnotes", "endnotes")
            },
            "image.png",
            "note.png",
            id="other-names",
        ),
        pytest.param(
            {
                "word/styles.xml": "styles.xml",
                "word/numbering.xml": "word/lists/numbering.xml",
                "word/footnotes.xml": "notes/footnotes.xml",
                "word/endnotes.xml": "notes/endnotes.xml",
                "word/media/note.png": "notes/media/note.png",
            },
            "image.png",
            "notes/media/note.png",
            id="other-folders",
        ),
        pytest.param(
            {
                "word/document.xml": "doc/document.xml",
                "word/media/image.png": "doc/media/image.png",
            },
            "doc/media/image.png",
            "note.png",
            id="document-in-another-folder",
        ),
    ],
)
def test_the_parts_of_a_document_are_found_by_its_relationships(
    names: dict[str, str], picture: str, note: str, source: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    ended = paragraph("Ended")
    ET.SubElement(ET.SubElement(ended, W + "r"), W + "endnoteReference", {W + "id": "1"})
    footnotes = ET.Element(W + "footnotes")
    ET.SubElement(footnotes, W + "footnote", {W + "id": "1"}).append(image("picture", alt="Note"))
    endnotes = ET.Element(W + "endnotes")
    ET.SubElement(endnotes, W + "endnote", {W + "id": "1"}).append(paragraph("Last"))
    pictures = ET.Element(_ooxml.PACKAGE_REL + "Relationships")
    ET.SubElement(
        pictures,
        _ooxml.PACKAGE_REL + "Relationship",
        {"Id": "picture", "Type": R[1:-1] + "/image", "Target": "media/note.png"},
    )
    write_docx(
        source,
        [
            paragraph("Overview", "Heading1"),
            numbered("Item"),
            with_note(paragraph("Noted"), 1),
            ended,
            image(),
            hyperlink("Site", relation="site"),
        ],
        relations=(
            *(
                (kind, kind, f"{kind}.xml", "Internal")
                for kind in ("styles", "numbering", "footnotes", "endnotes")
            ),
            ("image", "image", "media/image.png", "Internal"),
            ("site", "hyperlink", "https://example.test/", "External"),
        ),
        media={"image.png": PNG, "note.png": PNG + b"note"},
        extras={
            "word/numbering.xml": numbering_xml(),
            "word/footnotes.xml": _ooxml.word_xml_bytes(footnotes),
            "word/_rels/footnotes.xml.rels": _ooxml.word_xml_bytes(pictures),
            "word/endnotes.xml": _ooxml.word_xml_bytes(endnotes),
        },
    )
    _rename_parts(source, names)
    _pipeline.convert_docx(source)
    folder = ".images/Synthetic%20Guide"
    assert source.with_suffix(".md").read_text(encoding="utf-8") == (
        "# Overview\n\n7. Item\n\nNoted[^1]\n\nEnded[^2]\n\n"
        f"![Diagram]({folder}/{picture})\n\n[Site](https://example.test/)\n\n"
        f"[^1]: ![Note]({folder}/{note})\n\n[^2]: Last\n"
    )
    assert "warning" not in capsys.readouterr().err


def test_a_part_that_the_relationships_do_not_name_is_not_read(source: Path) -> None:
    unused = footnotes("Unused")
    write_docx(
        source,
        [with_note(paragraph("Text"), 1)],
        relations=(("notes", "footnotes", "footnotes2.xml", "Internal"),),
        extras={"word/footnotes2.xml": footnotes("Shown")["word/footnotes.xml"], **unused},
    )
    _pipeline.convert_docx(source)
    assert source.with_suffix(".md").read_text(encoding="utf-8") == "Text[^1]\n\n[^1]: Shown\n"


def test_a_package_that_expands_too_far_is_rejected_before_it_is_read(
    source: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_docx(source, [paragraph("Text")])
    expanded = sum(entry.file_size for entry in zipfile.ZipFile(source).infolist())
    monkeypatch.setattr(packages, "MAX_EXPANDED_SIZE", expanded - 1)
    read = mock.Mock(side_effect=AssertionError("a package member was read"))
    monkeypatch.setattr(zipfile.ZipFile, "open", read)
    with pytest.raises(_models.PackageError, match=r"^DOCX package expands to .* MiB, more than"):
        _pipeline.convert_docx(source)
    read.assert_not_called()
    assert not source.with_suffix(".md").exists()


def write_nested(source: Path, depth: int) -> None:
    """Write a Word document whose text is *depth* elements deep, in a run that smart tags
    wrap. The XML is written as text, since ElementTree writes elements recursively."""
    write_docx(source, [paragraph("Deep")])
    with zipfile.ZipFile(source) as archive:
        parts = {entry.filename: archive.read(entry) for entry in archive.infolist()}
    # The document, its body and the paragraph hold the tags, and the run holds the text.
    tags = depth - 5
    parts["word/document.xml"] = (
        parts["word/document.xml"]
        .replace(b"<w:r>", b'<w:smartTag w:element="place">' * tags + b"<w:r>")
        .replace(b"</w:r>", b"</w:r>" + b"</w:smartTag>" * tags)
    )
    with zipfile.ZipFile(source, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, data in parts.items():
            archive.writestr(name, data)


@pytest.mark.parametrize(
    "depth",
    [pytest.param(_ooxml.MAX_DEPTH + 1, id="over-the-limit"), pytest.param(5_000, id="far-over")],
)
def test_a_document_nested_too_deeply_to_convert_is_refused(source: Path, depth: int) -> None:
    write_nested(source, depth)
    with pytest.raises(
        _models.PackageError,
        match=rf"^Cannot read DOCX package .+: word/document\.xml nests elements more than "
        rf"{_ooxml.MAX_DEPTH} deep$",
    ):
        _pipeline.convert_docx(source)


def test_a_document_nested_as_deeply_as_the_limit_allows_converts(source: Path) -> None:
    write_nested(source, _ooxml.MAX_DEPTH)
    _pipeline.convert_docx(source)
    assert source.with_suffix(".md").read_text(encoding="utf-8") == "Deep\n"


def test_numbering_nested_too_deeply_to_read_is_reported(convert: Converter) -> None:
    # A list that takes its levels from a list style makes the conversion write the part again.
    numbering = numbering_xml("bullet", 1, style_link="Bullets").replace(
        b"</w:numbering>", b"<w:x>" * 5_000 + b"</w:x>" * 5_000 + b"</w:numbering>"
    )
    _result, report, _warnings = convert.reported(
        [numbered("Alpha", number="2")],
        styles=(word_style("Bullets", "numbering", number="1"),),
        extras={"word/numbering.xml": numbering},
    )
    assert report.records["lists"].failure == (
        "Cannot read Word numbering: word/numbering.xml nests elements more than "
        f"{_ooxml.MAX_DEPTH} deep"
    )


def test_word_editing_protection_and_classification_metadata_remain_in_bundle(
    source: Path, tmp_path: Path
) -> None:
    protection = (
        b'<w:settings xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        b'<w:documentProtection w:edit="readOnly" w:enforcement="1"/></w:settings>'
    )
    # A made-up sensitivity label, which Office keeps among the custom properties.
    label = (
        b"<Properties"
        b' xmlns="http://schemas.openxmlformats.org/officeDocument/2006/custom-properties"'
        b' xmlns:vt="http://schemas.openxmlformats.org/officeDocument/2006/docPropsVTypes">'
        b'<property fmtid="{D5CDD505-2E9C-101B-9397-08002B2CF9AE}" pid="2"'
        b' name="MSIP_Label_00000000-0000-0000-0000-000000000000_Enabled">'
        b"<vt:lpwstr>true</vt:lpwstr></property></Properties>"
    )
    write_docx(
        source,
        [paragraph("Protected source")],
        extras={"word/settings.xml": protection, "docProps/custom.xml": label},
    )
    diagnostics = tmp_path / "diagnostics"
    _pipeline.convert_docx(source, keep_intermediates=diagnostics)
    with zipfile.ZipFile(diagnostics / "prepared.docx") as archive:
        assert archive.read("word/settings.xml") == protection
        assert archive.read("docProps/custom.xml") == label


def test_a_document_imported_into_the_document_is_reported(convert: Converter) -> None:
    result, report, warnings = convert.reported(
        [paragraph("Before"), ET.Element(W + "altChunk", {R + "id": "chunk"}), paragraph("After")],
        relations=(("chunk", "aFChunk", "chunk.htm", "Internal"),),
        extras={"word/chunk.htm": b"<html><body><p>Imported</p></body></html>"},
    )
    assert result == "Before\n\nAfter\n"
    assert (
        "docx-to-md: warning: Word imported document (altChunk) after paragraph 1: not "
        "converted; omitted; save the document in Word"
    ) in warnings
    assert report.kinds[_document.IMPORTED_DOCUMENT] == 1
    assert report.sections[_document.IMPORTED_DOCUMENT] == "word"


def test_strict_open_xml_converts_as_the_transitional_form_does(
    convert: Converter, source: Path
) -> None:
    # Word can save in Strict Office Open XML, which names the same parts in other namespaces.
    body = [
        paragraph("Title", "Heading1"),
        numbered("Step"),
        hyperlink("Site", relation="site"),
        image(),
        table(row(cell("a"), cell("b")), row(cell("1"), cell("2"))),
    ]
    relations: Relations = (
        ("site", "hyperlink", "https://example.test/", "External"),
        ("image", "image", "media/image.png", "Internal"),
    )
    media = {"image.png": PNG}
    extras = {"word/numbering.xml": numbering_xml()}
    transitional, _stats = convert(body, relations=relations, media=media, extras=extras)
    write_docx(source, body, relations=relations, media=media, extras=extras)
    with zipfile.ZipFile(source) as archive:
        parts = {entry.filename: archive.read(entry) for entry in archive.infolist()}
    with zipfile.ZipFile(source, "w") as archive:
        for name, data in parts.items():
            archive.writestr(
                name,
                re.sub(
                    rb"http://schemas\.openxmlformats\.org/"
                    rb"(wordprocessingml|drawingml|officeDocument)/2006/",
                    rb"http://purl.oclc.org/ooxml/\1/",
                    data,
                ),
            )
    with zipfile.ZipFile(source) as archive:
        assert b"http://purl.oclc.org/ooxml/wordprocessingml/main" in archive.read(
            "word/document.xml"
        )
    _pipeline.convert_docx(source, replace_generated=True)
    assert source.with_suffix(".md").read_text(encoding="utf-8") == transitional


def test_a_transitional_document_keeps_the_strict_namespaces_that_it_names(
    convert: Converter,
) -> None:
    result, _stats = convert(
        [
            paragraph("Elements are in http://purl.oclc.org/ooxml/wordprocessingml/main."),
            hyperlink("Drawings", relation="site"),
        ],
        relations=(("site", "hyperlink", "http://purl.oclc.org/ooxml/drawingml/main", "External"),),
    )
    assert result == (
        "Elements are in <http://purl.oclc.org/ooxml/wordprocessingml/main>.\n\n"
        "[Drawings](http://purl.oclc.org/ooxml/drawingml/main)\n"
    )


def test_a_readable_bzip2_part_is_prepared_for_pandoc(source: Path, tmp_path: Path) -> None:
    original = tmp_path / "original.docx"
    write_docx(original, [paragraph("Package contents")])
    with zipfile.ZipFile(original) as before, zipfile.ZipFile(source, "w") as after:
        for entry in before.infolist():
            method = (
                zipfile.ZIP_BZIP2 if entry.filename == "word/document.xml" else entry.compress_type
            )
            after.writestr(entry.filename, before.read(entry), method)

    work = tmp_path / "prepared"
    _pipeline.convert_docx(source, keep_intermediates=work)
    assert source.with_suffix(".md").read_text(encoding="utf-8") == "Package contents\n"
    with zipfile.ZipFile(work / "prepared.docx") as archive:
        assert archive.getinfo("word/document.xml").compress_type == zipfile.ZIP_DEFLATED
    with zipfile.ZipFile(source) as archive:
        assert archive.getinfo("word/document.xml").compress_type == zipfile.ZIP_BZIP2


def test_accepted_view_and_package_metadata_are_consistent(source: Path, tmp_path: Path) -> None:
    content = ET.Element(W + "p")
    insertion = ET.SubElement(content, W + "ins")
    insertion.append(_ooxml.word_run("Accepted text"))
    deletion = ET.SubElement(content, W + "del")
    deletion.append(_ooxml.word_run("Deleted text"))
    custom = b"<Properties><Category>Example</Category></Properties>"
    write_docx(source, [content], extras={"docProps/custom.xml": custom})
    original = source.read_bytes()
    diagnostics = tmp_path / "debug"
    _pipeline.convert_docx(source, keep_intermediates=diagnostics)
    result = source.with_suffix(".md").read_text(encoding="utf-8")
    assert "Accepted text" in result
    assert "Deleted text" not in result
    assert source.read_bytes() == original
    with zipfile.ZipFile(diagnostics / "prepared.docx") as archive:
        assert archive.read("docProps/custom.xml") == custom
