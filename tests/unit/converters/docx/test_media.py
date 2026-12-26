"""The pictures of a Word document: their alt text and the files published for them."""

from __future__ import annotations

import unicodedata
from collections.abc import Collection
from pathlib import Path, PurePosixPath, PureWindowsPath
from xml.etree import ElementTree as ET

import pytest

from md_doc_converter.converters.docx import drawings as _drawings
from md_doc_converter.converters.docx import media as _media
from md_doc_converter.converters.docx import models as _models
from md_doc_converter.converters.docx import ooxml as _ooxml
from md_doc_converter.converters.docx.diagnostics import TransformReport
from tests.support.docx import (
    W,
    image,
    paragraph,
    synthetic_emf,
)

PNG = _drawings.PNG_SIGNATURE + b"synthetic drawing"


@pytest.mark.parametrize("wiki", [False, True], ids=["github", "wiki"])
def test_a_drawing_s_notes_are_reported_by_kind(
    wiki: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    notes = [
        f"{_drawings.WHOLE_PAGE}: synthetic reason",
        f"{_drawings._UNSEARCHABLE}: synthetic reason",
        f"{_drawings.KEPT_USES}: synthetic reason",
    ]

    def convert_vectors(
        drawings: dict[str, tuple[bytes, str]], _work: Path
    ) -> dict[str, _drawings.VectorResult]:
        return dict.fromkeys(drawings, (b"<svg/>", notes))

    monkeypatch.setattr(_drawings, "_convert_vectors", convert_vectors)
    drawing = synthetic_emf()
    report = TransformReport()
    stager = _media.ImageStager(tmp_path, _package({"word/media/drawing.emf": drawing}), wiki=wiki)
    try:
        stager.publish("part:word/media/drawing.emf", drawing, PurePosixPath("d.emf"), report)
    finally:
        stager.close()
    # Only an Azure DevOps wiki leaves out what <use> elements show.
    shown = notes if wiki else notes[:-1]
    assert report.findings == [f"d.emf: {note}" for note in shown]
    # The whole page and the kept <use> elements show in the Markdown; the unsearchable text is
    # a detail.
    kinds = [_drawings.WHOLE_PAGE, *([_drawings.KEPT_USES] if wiki else [])]
    assert report.kinds == dict.fromkeys(kinds, 1)
    assert report.sections == dict.fromkeys(kinds, "markdown")


def test_a_drawing_drawn_as_a_png_is_published_as_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    note = f"{_drawings.DRAWN_AS_PNG} (an SVG of 12 MiB, 300 times its drawing)"

    def convert_vectors(
        drawings: dict[str, tuple[bytes, str]], _work: Path
    ) -> dict[str, _drawings.VectorResult]:
        return dict.fromkeys(drawings, (PNG, [note]))

    monkeypatch.setattr(_drawings, "_convert_vectors", convert_vectors)
    drawing = synthetic_emf()
    report = TransformReport()
    stager = _media.ImageStager(tmp_path, _package({"word/media/drawing.emf": drawing}))
    try:
        published = stager.publish(
            "part:word/media/drawing.emf", drawing, PurePosixPath("d.emf"), report
        )
    finally:
        stager.close()
    assert published == PurePosixPath("d.png")
    assert (stager.root / "d.png").read_bytes() == PNG
    assert report.findings == [f"d.emf: {note}"]
    assert report.kinds == {_drawings.DRAWN_AS_PNG: 1}
    assert report.sections == {_drawings.DRAWN_AS_PNG: "markdown"}


def _package(parts: dict[str, bytes], shown: Collection[str] = ()) -> _models.WordPackage:
    """A Word package of *parts*, whose body shows the images *shown*, by part name."""
    relationships = ET.Element(_ooxml.PACKAGE_REL + "Relationships")
    for number, name in enumerate(shown, 1):
        ET.SubElement(
            relationships,
            _ooxml.PACKAGE_REL + "Relationship",
            {
                "Id": f"rId{number}",
                "Type": "http://schemas.openxmlformats.org/officeDocument/2006/relationships/image",
                "Target": name.removeprefix("word/"),
            },
        )
    return _models.WordPackage(
        entries=[],
        parts=parts,
        root=ET.Element(W + "document"),
        relationships=relationships,
        styles=ET.Element(W + "styles"),
    )


def test_a_drawing_that_the_body_does_not_show_converts_when_published(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[int] = []

    def convert_vectors(
        drawings: dict[str, tuple[bytes, str]], _work: Path
    ) -> dict[str, _drawings.VectorResult]:
        calls.append(len(drawings))
        return {name: (b"<svg/>", []) for name in drawings}

    monkeypatch.setattr(_drawings, "_convert_vectors", convert_vectors)
    note = synthetic_emf()
    stager = _media.ImageStager(tmp_path, _package({"word/media/note.emf": note}))
    try:
        assert calls == []
        published = stager.publish(
            "part:word/media/note.emf", note, PurePosixPath("note.emf"), TransformReport()
        )
    finally:
        stager.close()
    assert published == PurePosixPath("note.svg")
    assert calls == [1]


def test_a_failed_background_conversion_fails_the_drawings_publication(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def convert_vectors(
        _drawings: dict[str, tuple[bytes, str]], _work: Path
    ) -> dict[str, _drawings.VectorResult]:
        raise OSError("synthetic disk failure")

    monkeypatch.setattr(_drawings, "_convert_vectors", convert_vectors)
    shown = synthetic_emf()
    package = _package({"word/media/shown.emf": shown}, shown=["word/media/shown.emf"])
    stager = _media.ImageStager(tmp_path, package)
    try:
        with pytest.raises(OSError, match="synthetic disk failure"):
            stager.publish(
                "part:word/media/shown.emf", shown, PurePosixPath("shown.emf"), TransformReport()
            )
    finally:
        stager.close()


@pytest.mark.parametrize("shown", [True, False], ids=["in-the-background", "when-published"])
def test_an_unexpected_failure_converting_drawings_fails_only_them(
    shown: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def convert_vectors(
        _drawings: dict[str, tuple[bytes, str]], _work: Path
    ) -> dict[str, _drawings.VectorResult]:
        raise ValueError("synthetic failure")

    monkeypatch.setattr(_drawings, "_convert_vectors", convert_vectors)
    drawing = synthetic_emf()
    part = "word/media/drawing.emf"
    report = TransformReport()
    stager = _media.ImageStager(tmp_path, _package({part: drawing}, shown=[part] if shown else []))
    try:
        published = stager.publish("part:" + part, drawing, PurePosixPath("d.emf"), report)
    finally:
        stager.close()
    assert published == PurePosixPath("d.emf")
    assert (stager.root / "d.emf").read_bytes() == drawing
    assert dict(report.records["image-conversion"].skipped) == {
        "EMF to SVG conversion failed; published as EMF": 1
    }
    assert report.findings == ["image-conversion: d.emf: ValueError: synthetic failure"]


# On Windows, joining D: to a folder's path leaves the folder for drive D:, NUL and, on
# Windows 10, con.png name devices, and media. names the folder media. Each name ends in an
# image type, as a published picture's does.
@pytest.mark.parametrize(
    "name",
    [
        pytest.param("D:/x.png", id="drive"),
        pytest.param("../x.png", id="parent"),
        pytest.param("NUL/x.png", id="device"),
        pytest.param("con.png", id="device-with-extension"),
        pytest.param("media./x.png", id="trailing-dot"),
    ],
)
def test_an_image_is_written_only_as_a_file_of_its_own_in_the_images_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    written: list[PureWindowsPath] = []

    class WindowsFolder(PureWindowsPath):
        """A folder's path as Windows reads it, which records what is written in it."""

        def mkdir(self, parents: bool = False, exist_ok: bool = False) -> None:
            pass

        def write_bytes(self, data: bytes) -> int:
            written.append(self)
            return len(data)

    stager = _media.ImageStager(tmp_path, _package({}))
    monkeypatch.setattr(stager, "root", WindowsFolder("C:/work/final-images"))
    try:
        with pytest.raises(_models.PackageError, match=r"^Unsafe image name: "):
            stager.publish("part:" + name, PNG, PurePosixPath(name), TransformReport())
    finally:
        stager.close()
    assert written == []


@pytest.mark.parametrize(
    ("name", "published"),
    [
        pytest.param("café.png", "café-2.png", id="decomposed"),
        pytest.param("CAFÉ.PNG", "CAFÉ-2.PNG", id="decomposed-upper-case"),
    ],
)
def test_image_names_that_differ_only_in_unicode_normalization_do_not_collide(
    name: str, published: str, tmp_path: Path
) -> None:
    composed = PurePosixPath(unicodedata.normalize("NFC", "café.png"))
    decomposed = PurePosixPath(unicodedata.normalize("NFD", name))
    stager = _media.ImageStager(tmp_path, _package({}))
    report = TransformReport()
    try:
        first = stager.publish("part:a", b"first", composed, report)
        second = stager.publish("part:b", b"second", decomposed, report)
    finally:
        stager.close()
    expected = PurePosixPath(unicodedata.normalize("NFC", published))
    assert (first, second) == (composed, expected)
    assert (stager.root / composed).read_bytes() == b"first"
    assert (stager.root / expected).read_bytes() == b"second"


def _caption(*parts: str | tuple[str, str], style: str | None = "Caption") -> ET.Element:
    """A paragraph of text; an (instruction, result) pair is a Word field."""
    result = ET.Element(W + "p")
    if style is not None:
        ET.SubElement(ET.SubElement(result, W + "pPr"), W + "pStyle", {W + "val": style})
    for part in parts:
        if isinstance(part, tuple):
            for kind, text in (("begin", None), (None, part[0]), ("separate", None)):
                run = ET.SubElement(result, W + "r")
                if kind is None:
                    ET.SubElement(run, W + "instrText").text = text
                else:
                    ET.SubElement(run, W + "fldChar", {W + "fldCharType": kind})
            result.append(_ooxml.word_run(part[1]))
            ET.SubElement(ET.SubElement(result, W + "r"), W + "fldChar", {W + "fldCharType": "end"})
        elif part in {"\u2011", "\t"}:
            tag = "noBreakHyphen" if part == "\u2011" else "tab"
            ET.SubElement(ET.SubElement(result, W + "r"), W + tag)
        else:
            result.append(_ooxml.word_run(part))
    return result


def _figure(title: str) -> ET.Element:
    return _caption("Figure ", (" SEQ Figure \\* ARABIC ", "1"), title)


def _described(*content: ET.Element) -> list[tuple[str | None, bool]]:
    root = ET.Element(W + "document")
    ET.SubElement(root, W + "body").extend(content)
    return [
        (description.alt_text, description.from_caption)
        for description in _media.image_descriptions(root)
    ]


@pytest.mark.parametrize(
    "generated",
    [
        "A diagram of a computer. AI-generated content may be incorrect.",
        "A picture containing text\n\nDescription automatically generated",
        "C:\\Pictures\\bus interface.png",
    ],
)
def test_caption_title_wins_over_alt_text_that_the_author_did_not_write(generated: str) -> None:
    caption = _caption(
        "Figure ",
        (" STYLEREF 1 \\s ", "14"),
        "\u2011",
        (" SEQ Figure \\* ARABIC \\s 1 ", "13"),
        ": Bus Interface",
    )
    assert _described(image(alt=generated), caption) == [("Bus Interface", True)]


def test_the_alt_text_that_the_author_wrote_wins_over_the_caption() -> None:
    assert _described(image(alt="A pump with two hoses"), _figure(": Overview")) == [
        ("A pump with two hoses", False)
    ]


@pytest.mark.parametrize(
    ("title", "caption"),
    [
        pytest.param("Data flow", _caption("Figure 3", "\t", "Data flow"), id="tab"),
        pytest.param(
            "Pipeline",
            _caption("Figure ", (" SEQ Figure ", "6"), " : Pipeline", style=None),
            id="spaced-colon-without-the-caption-style",
        ),
        pytest.param(
            "USB-to-LAN bridge",
            _caption("Figure 9", "\u2011", "13 \u2013 USB", "\u2011", "to", "\u2011", "LAN bridge"),
            id="en-dash-after-a-chapter-number",
        ),
        pytest.param("Request flow", _caption("Figure 2-1: Request flow"), id="typed-number"),
        pytest.param("Figure 5", _caption("Figure ", (" SEQ Figure ", "5")), id="no-title"),
    ],
)
def test_title_follows_the_number_with_any_separator(title: str, caption: ET.Element) -> None:
    assert _described(image(alt=None), caption) == [(title, True)]


def test_an_image_between_two_captions_takes_the_side_most_captions_are_on() -> None:
    below = [image(alt=None), _figure(": One"), image(alt=None), _figure(": Two")]
    above = [_figure(": One"), image(alt=None), _figure(": Two"), image(alt=None)]
    expected = [("One", True), ("Two", True)]
    assert _described(*below) == expected
    assert _described(*above) == expected


def test_a_caption_on_the_less_common_side_is_still_used() -> None:
    content = [
        image(alt=None),
        _figure(": One"),
        image(alt=None),
        _figure(": Two"),
        paragraph("Text"),
        _figure(": Three"),
        image(alt=None),
    ]
    assert _described(*content) == [("One", True), ("Two", True), ("Three", True)]


def test_a_caption_describes_one_image() -> None:
    assert _described(image(alt=None), _figure(": Shared"), image(alt="Word")) == [
        ("Shared", True),
        ("Word", False),
    ]


@pytest.mark.parametrize(
    "caption",
    [
        pytest.param(
            _caption("Table ", (" SEQ Table \\* ARABIC ", "2"), ": Registers"), id="table"
        ),
        pytest.param(_caption("Equation ", (" SEQ Equation ", "1"), style=None), id="equation"),
        pytest.param(_caption("Table 3: Registers"), id="typed-table-number"),
    ],
)
def test_table_and_equation_captions_do_not_describe_images(caption: ET.Element) -> None:
    assert _described(image(), caption) == [("Diagram", False)]


def test_without_a_caption_any_word_alt_text_is_kept() -> None:
    assert _described(image(), paragraph("Body text"), image(alt="pump.png"), image(alt=None)) == [
        ("Diagram", False),
        ("pump.png", False),
        (None, False),
    ]


def test_a_heading_above_an_image_does_not_describe_it() -> None:
    # A heading is not alt text: the image's own description is missing, and reported.
    assert _described(paragraph("Data flow", "Heading1"), paragraph(""), image(alt=None)) == [
        (None, False)
    ]


def test_images_below_headings_take_their_caption_or_word_alt_text() -> None:
    assert _described(
        paragraph("Heading", "Heading1"),
        image(alt=None),
        _figure(": Caption"),
        paragraph("Other", "Heading1"),
        image(alt="Word"),
    ) == [("Caption", True), ("Word", False)]
