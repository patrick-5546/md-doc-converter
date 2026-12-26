"""EMF and WMF drawings and SVGs, converted for browsers."""

from __future__ import annotations

import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path
from xml.etree import ElementTree as ET

import pytest

from md_doc_converter import executables
from md_doc_converter.converters.docx import drawings as _drawings
from md_doc_converter.converters.docx import models as _models
from md_doc_converter.converters.docx import ooxml as _ooxml
from md_doc_converter.converters.docx import reference as _reference
from md_doc_converter.converters.docx import tree as _tree
from tests.support.converter import Converter
from tests.support.docx import (
    PNG,
    SVG,
    R,
    W,
    image,
    paragraph,
    synthetic_emf,
    with_note,
)
from tests.support.fake_tools import write_executable

SCRIPTED_SVG = SVG.replace(b"<path", b"<script>alert(1)</script><path")


@pytest.fixture
def drawn_svgs(monkeypatch: pytest.MonkeyPatch) -> list[list[bytes]]:
    """The SVGs that each run of LibreOffice, which is mocked, draws, each as a PNG."""
    runs: list[list[bytes]] = []

    def convert_vectors(
        drawings: dict[str, tuple[bytes, str]], _work: Path
    ) -> dict[str, _drawings.VectorResult]:
        assert {suffix for _data, suffix in drawings.values()} == {".svg"}
        runs.append([data for data, _suffix in drawings.values()])
        return {name: (PNG, [_drawings.SVG_AS_PNG]) for name in drawings}

    monkeypatch.setattr(_drawings, "_convert_vectors", convert_vectors)
    return runs


def test_a_word_svg_with_script_takes_its_raster_fallback(
    convert: Converter, drawn_svgs: list[list[bytes]]
) -> None:
    content = image("png")
    blip = content.find(f".//{_ooxml.DRAWING}blip")
    assert blip is not None
    extension = ET.SubElement(
        ET.SubElement(blip, _ooxml.DRAWING + "extLst"), _ooxml.DRAWING + "ext"
    )
    ET.SubElement(extension, _ooxml.SVG_DRAWING + "svgBlip", {R + "embed": "svg"})
    result, report, warnings = convert.reported(
        [content],
        relations=(
            ("png", "image", "media/fallback.png", "Internal"),
            ("svg", "image", "media/vector.svg", "Internal"),
        ),
        media={"fallback.png": PNG, "vector.svg": SCRIPTED_SVG},
    )
    assert "fallback.png" in result
    assert "vector" not in result
    assert drawn_svgs == []
    # The fallback worked out: a detail, which only --verbose shows.
    assert any("SVG contains script" in finding for finding in report.findings)
    assert "SVG contains script" not in warnings


def svg_version_without_a_png_copy() -> ET.Element:
    """A picture as Pandoc writes one when it cannot draw its SVG's PNG copy."""
    content = image("svg")
    blip = content.find(f".//{_ooxml.DRAWING}blip")
    assert blip is not None
    del blip.attrib[R + "embed"]
    extension = ET.SubElement(
        ET.SubElement(blip, _ooxml.DRAWING + "extLst"), _ooxml.DRAWING + "ext"
    )
    ET.SubElement(extension, _ooxml.SVG_DRAWING + "svgBlip", {R + "embed": "svg"})
    return content


svg_without_a_png_copy = pytest.mark.parametrize(
    "picture",
    [
        pytest.param(lambda: image("svg"), id="picture"),
        pytest.param(svg_version_without_a_png_copy, id="svg-version"),
    ],
)


@svg_without_a_png_copy
def test_a_word_svg_that_could_run_a_script_without_a_png_copy_is_drawn_as_a_png(
    convert: Converter,
    source: Path,
    drawn_svgs: list[list[bytes]],
    picture: Callable[[], ET.Element],
) -> None:
    result, report, warnings = convert.reported(
        [picture()],
        relations=(("svg", "image", "media/vector.svg", "Internal"),),
        media={"vector.svg": SCRIPTED_SVG},
    )
    assert result == "![Diagram](.images/Synthetic%20Guide/vector.png)\n"
    images = source.parent / ".images" / source.stem
    assert [(path.name, path.read_bytes()) for path in images.iterdir()] == [("vector.png", PNG)]
    [[drawing]] = drawn_svgs
    assert b"M0 0L10 10" in drawing
    assert b"script" not in drawing
    message = "SVG published as a PNG, as it could run a script; its text may be cut short"
    assert warnings == f"docx-to-md: warning: vector.svg: {message}\n"
    assert report.kinds == {message: 1}
    assert report.sections == {message: "markdown"}
    assert dict(report.records["image-conversion"].applied) == {"SVG to PNG": 1}


def test_the_word_svgs_that_could_run_a_script_are_drawn_in_one_run(
    convert: Converter, drawn_svgs: list[list[bytes]]
) -> None:
    media = {
        "first.svg": SCRIPTED_SVG,
        "second.svg": SCRIPTED_SVG.replace(b"L10 10", b"L5 5"),
        "safe.svg": SVG,
    }
    result, _stats = convert(
        [image(name) for name in media],
        relations=tuple((name, "image", f"media/{name}", "Internal") for name in media),
        media=media,
    )
    for name in ("first.png", "second.png", "safe.svg"):
        assert f"](.images/Synthetic%20Guide/{name})" in result
    [run] = drawn_svgs
    assert len(run) == 2


@svg_without_a_png_copy
def test_a_word_svg_that_could_run_a_script_is_left_out_without_libreoffice(
    convert: Converter,
    source: Path,
    monkeypatch: pytest.MonkeyPatch,
    picture: Callable[[], ET.Element],
) -> None:
    def poppler(command: str) -> str:
        return f"/test/{command}"

    monkeypatch.setattr(executables, "libreoffice", lambda: None)
    monkeypatch.setattr(executables, "poppler", poppler)
    result, report, warnings = convert.reported(
        [paragraph("Before"), picture(), paragraph("After")],
        relations=(("svg", "image", "media/vector.svg", "Internal"),),
        media={"vector.svg": SCRIPTED_SVG},
    )
    assert result == "Before\n\nAfter\n"
    assert not (source.parent / ".images").exists()
    assert warnings == (
        "docx-to-md: warning: LibreOffice is not installed, so SVG images that could run a script "
        "are left out; md-doc-converter doctor says how to install it\n"
        "docx-to-md: warning: images: SVG contains script: vector.svg; image dropped\n"
    )
    reason = "Word SVG could run a script; image dropped"
    assert dict(report.records["images"].skipped) == {reason: 1}
    assert report.sections == {reason: "word"}
    assert not any("fallback image is used" in finding for finding in report.findings)


def test_a_word_svg_that_could_run_a_script_and_refers_to_a_file_is_left_out(
    convert: Converter, source: Path, drawn_svgs: list[list[bytes]]
) -> None:
    linked = SCRIPTED_SVG.replace(b"<path", b'<image href="file:///synthetic.png"/><path')
    result, report, warnings = convert.reported(
        [paragraph("Before"), image("svg"), paragraph("After")],
        relations=(("svg", "image", "media/vector.svg", "Internal"),),
        media={"vector.svg": linked},
    )
    assert result == "Before\n\nAfter\n"
    assert not (source.parent / ".images").exists()
    assert drawn_svgs == []
    assert warnings == (
        "docx-to-md: warning: images: SVG contains script: vector.svg, and could not be drawn as "
        "a PNG: it refers to 'file:///synthetic.png'; image dropped\n"
    )
    assert report.sections == {"Word SVG could run a script; image dropped": "word"}


def test_a_word_svg_that_libreoffice_cannot_draw_is_left_out(
    convert: Converter, source: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(
        drawings: dict[str, tuple[bytes, str]], _work: Path
    ) -> dict[str, _drawings.VectorResult]:
        return dict.fromkeys(drawings, ("synthetic failure", []))

    monkeypatch.setattr(_drawings, "_convert_vectors", fail)
    result, report, warnings = convert.reported(
        [paragraph("Before"), image("svg"), paragraph("After")],
        relations=(("svg", "image", "media/vector.svg", "Internal"),),
        media={"vector.svg": SCRIPTED_SVG},
    )
    assert result == "Before\n\nAfter\n"
    assert not (source.parent / ".images").exists()
    assert warnings == (
        "docx-to-md: warning: images: SVG contains script: vector.svg, and could not be drawn as "
        "a PNG: synthetic failure; image dropped\n"
    )
    assert report.sections == {"Word SVG could run a script; image dropped": "word"}


@svg_without_a_png_copy
def test_a_word_svg_with_unresolved_resources_without_a_png_copy_is_published_as_is(
    convert: Converter, picture: Callable[[], ET.Element]
) -> None:
    linked = SVG.replace(b"<path", b'<image href="https://example.test/logo.png"/><path')
    result, report, warnings = convert.reported(
        [picture()],
        relations=(("svg", "image", "media/vector.svg", "Internal"),),
        media={"vector.svg": linked},
    )
    assert result == "![Diagram](.images/Synthetic%20Guide/vector.svg)\n"
    assert (
        "warning: checks: Unresolved SVG resource in vector.svg: 'https://example.test/logo.png'"
        in warnings
    )
    reason = "Word SVG has unresolved resources or is malformed; published as-is"
    assert dict(report.records["checks"].skipped) == {reason: 1}
    assert report.sections[reason] == "word"


def test_emf_svg_publication_collision_gets_a_distinct_name(
    convert: Converter, monkeypatch: pytest.MonkeyPatch
) -> None:
    def convert_vectors(
        drawings: dict[str, tuple[bytes, str]], _work: Path
    ) -> dict[str, _drawings.VectorResult]:
        assert [suffix for _data, suffix in drawings.values()] == [".emf"]
        return {name: (SVG, []) for name in drawings}

    monkeypatch.setattr(_drawings, "_convert_vectors", convert_vectors)
    result, report, warnings = convert.reported(
        [image("emf"), image("svg")],
        relations=(
            ("emf", "image", "media/image.emf", "Internal"),
            ("svg", "image", "media/image.svg", "Internal"),
        ),
        media={"image.emf": synthetic_emf(), "image.svg": SVG},
    )
    assert "](.images/Synthetic%20Guide/image.svg)" in result
    assert "](.images/Synthetic%20Guide/image-2.svg)" in result
    # A detail, which only --verbose shows.
    assert "Image name image.svg is already used; published as image-2.svg" in report.findings
    assert "Image name image.svg" not in warnings
    assert report.status("images") == "applied"
    assert report.status("checks") == "applied"


def test_unconverted_vector_image_is_published_as_is(
    convert: Converter, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(
        drawings: dict[str, tuple[bytes, str]], _work: Path
    ) -> dict[str, _drawings.VectorResult]:
        return {
            name: (f"synthetic {suffix} converter failure", [])
            for name, (_data, suffix) in drawings.items()
        }

    monkeypatch.setattr(_drawings, "_convert_vectors", fail)
    result, report, warnings = convert.reported(
        [image("emf")],
        relations=(("emf", "image", "media/diagram.emf", "Internal"),),
        media={"diagram.emf": synthetic_emf()},
    )
    assert "](.images/Synthetic%20Guide/diagram.emf)" in result
    assert report.status("images") == "applied"
    assert dict(report.records["image-conversion"].skipped) == {
        "EMF to SVG conversion failed; published as EMF": 1
    }
    assert "diagram.emf: synthetic .emf converter failure" in warnings


def test_libreoffice_output_that_is_not_utf_8_fails_only_the_drawings(
    convert: Converter, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # LibreOffice on Windows writes paths in the system's code page, such as cp1252, in which
    # the é of a user's folder is not UTF-8.
    python = "python" if sys.platform == "win32" else sys.executable
    (tmp_path / "bin").mkdir()
    office = write_executable(
        tmp_path / "bin",
        "soffice",
        f"#!{python}\n"
        "import sys\n"
        "message = 'Error: C:/Users/Jos\\u00e9/a.emf could not be loaded\\n'.encode('cp1252')\n"
        "sys.stdout.buffer.write(message)\n"
        "sys.stderr.buffer.write(message)\n"
        "sys.exit(1)\n",
    )

    def poppler(command: str) -> str:
        # Never run, since LibreOffice exports no PDF for it to read.
        return str(tmp_path / "bin" / command)

    monkeypatch.setattr(executables, "libreoffice", lambda: str(office))
    monkeypatch.setattr(executables, "poppler", poppler)
    result, report, warnings = convert.reported(
        [image("emf"), image("png")],
        relations=(
            ("emf", "image", "media/diagram.emf", "Internal"),
            ("png", "image", "media/image.png", "Internal"),
        ),
        media={"diagram.emf": synthetic_emf(), "image.png": PNG},
    )
    assert "](.images/Synthetic%20Guide/diagram.emf)" in result
    assert "](.images/Synthetic%20Guide/image.png)" in result
    assert report.status("images") == "applied"
    assert dict(report.records["image-conversion"].skipped) == {
        "EMF to SVG conversion failed; published as EMF": 1
    }
    assert (
        "diagram.emf: Drawing-to-PDF conversion failed: Error: C:/Users/Jos\ufffd/a.emf" in warnings
    )
    assert report.status("checks") == "applied"


@pytest.mark.parametrize(
    ("missing", "programs", "pronoun"),
    [
        pytest.param({"libreoffice"}, "LibreOffice is not installed", "it", id="libreoffice"),
        pytest.param(
            {"libreoffice", "pdftocairo", "pdfinfo", "pdftotext"},
            "LibreOffice and Poppler's pdftocairo and pdfinfo are not installed",
            "them",
            id="libreoffice-and-poppler",
        ),
    ],
)
def test_a_missing_program_is_one_warning_that_the_summary_does_not_count(
    missing: set[str],
    programs: str,
    pronoun: str,
    convert: Converter,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def poppler(command: str) -> str | None:
        return None if command in missing else f"/test/{command}"

    monkeypatch.setattr(
        executables, "libreoffice", lambda: None if "libreoffice" in missing else "/test/soffice"
    )
    monkeypatch.setattr(executables, "poppler", poppler)
    # The body's drawings convert in the background, and the note's when it is published.
    notes = ET.Element(W + "footnotes")
    ET.SubElement(notes, W + "footnote", {W + "id": "1"}).append(image("noted"))
    note_relations = (
        f'<Relationships xmlns="{_ooxml.PACKAGE_REL[1:-1]}"><Relationship Id="noted" '
        f'Type="{R[1:-1]}/image" Target="media/fourth.emf"/></Relationships>'
    )
    result, report, warnings = convert.reported(
        [image("first"), image("second"), image("wmf"), with_note(paragraph("Text"), 1)],
        relations=(
            ("first", "image", "media/first.emf", "Internal"),
            ("second", "image", "media/second.emf", "Internal"),
            ("wmf", "image", "media/third.wmf", "Internal"),
            ("notes", "footnotes", "footnotes.xml", "Internal"),
        ),
        media={
            "first.emf": synthetic_emf(1),
            "second.emf": synthetic_emf(2),
            "third.wmf": b"synthetic WMF",
            "fourth.emf": synthetic_emf(4),
        },
        extras={
            "word/footnotes.xml": _ooxml.word_xml_bytes(notes),
            "word/_rels/footnotes.xml.rels": note_relations.encode(),
        },
    )
    assert warnings == (
        f"docx-to-md: warning: {programs}, so EMF and WMF drawings are published as they are, "
        f"which browsers do not show; md-doc-converter doctor says how to install {pronoun}\n"
    )
    assert f"image-conversion: third.wmf: published as WMF: {programs}" in report.findings
    assert f"image-conversion: fourth.emf: published as EMF: {programs}" in report.findings
    assert report.issues() == []
    assert "](.images/Synthetic%20Guide/first.emf)" in result
    assert "](.images/Synthetic%20Guide/third.wmf)" in result
    assert "[^1]: ![Diagram](.images/Synthetic%20Guide/fourth.emf)" in result


def test_a_missing_program_is_one_warning_for_each_kind_of_drawing(
    convert: Converter, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(executables, "libreoffice", lambda: None)
    media = {
        "first.emf": synthetic_emf(1),
        "first.svg": SCRIPTED_SVG,
        "second.emf": synthetic_emf(2),
        "second.svg": SCRIPTED_SVG.replace(b"L10 10", b"L5 5"),
    }
    _result, _report, warnings = convert.reported(
        [image(name) for name in media],
        relations=tuple((name, "image", f"media/{name}", "Internal") for name in media),
        media=media,
    )
    assert warnings.count("so EMF and WMF drawings are published as they are") == 1
    assert warnings.count("so SVG images that could run a script are left out") == 1


def test_wmf_drawings_are_converted_like_emf(
    convert: Converter, monkeypatch: pytest.MonkeyPatch
) -> None:
    def convert_wmf(
        drawings: dict[str, tuple[bytes, str]], _work: Path
    ) -> dict[str, _drawings.VectorResult]:
        assert [suffix for _data, suffix in drawings.values()] == [".wmf"]
        return {name: (SVG, []) for name in drawings}

    monkeypatch.setattr(_drawings, "_convert_vectors", convert_wmf)
    result, report, _warnings = convert.reported(
        [image("wmf")],
        relations=(("wmf", "image", "media/diagram.wmf", "Internal"),),
        media={"diagram.wmf": b"synthetic WMF"},
    )
    assert "](.images/Synthetic%20Guide/diagram.svg)" in result
    assert dict(report.records["image-conversion"].applied) == {"WMF to SVG": 1}
    assert report.status("images") == "applied"


def test_a_documents_drawings_convert_together_and_report_separately(
    convert: Converter, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[list[str]] = []

    def convert_vectors(
        drawings: dict[str, tuple[bytes, str]], _work: Path
    ) -> dict[str, _drawings.VectorResult]:
        calls.append(sorted(suffix for _data, suffix in drawings.values()))
        return {
            name: (SVG, [f"{_drawings.WHOLE_PAGE}: synthetic reason"] if suffix == ".wmf" else [])
            for name, (_data, suffix) in drawings.items()
        }

    names = ("first", "second", "third")
    monkeypatch.setattr(_drawings, "_convert_vectors", convert_vectors)
    result, report, warnings = convert.reported(
        [image(name) for name in names],
        relations=(
            ("first", "image", "media/first.emf", "Internal"),
            ("second", "image", "media/second.emf", "Internal"),
            ("third", "image", "media/third.wmf", "Internal"),
        ),
        media={
            "first.emf": synthetic_emf(),
            "second.emf": synthetic_emf(1),
            "third.wmf": b"synthetic WMF",
        },
    )
    assert calls == [[".emf", ".emf", ".wmf"]]
    for name in names:
        assert f"](.images/Synthetic%20Guide/{name}.svg)" in result
    assert dict(report.records["image-conversion"].applied) == {
        "EMF to SVG": 2,
        "WMF to SVG": 1,
    }
    assert f"third.wmf: {_drawings.WHOLE_PAGE}: synthetic reason" in warnings
    assert warnings.count("synthetic reason") == 1


def test_libreoffice_converts_the_drawings_of_the_body_while_pandoc_reads_it(
    convert: Converter, monkeypatch: pytest.MonkeyPatch
) -> None:
    started = threading.Event()
    calls: list[list[str]] = []

    def convert_vectors(
        drawings: dict[str, tuple[bytes, str]], _work: Path
    ) -> dict[str, _drawings.VectorResult]:
        calls.append(sorted(suffix for _data, suffix in drawings.values()))
        started.set()
        return {name: (SVG, []) for name in drawings}

    read_docx = _tree.read_docx

    def read_once_libreoffice_started(path: Path, media: Path, pandoc: str) -> _tree.Element:
        assert started.wait(timeout=10), "LibreOffice had not started when Pandoc read the docx"
        return read_docx(path, media, pandoc)

    monkeypatch.setattr(_drawings, "_convert_vectors", convert_vectors)
    monkeypatch.setattr(_tree, "read_docx", read_once_libreoffice_started)
    result, report, _warnings = convert.reported(
        [image("shown")],
        relations=(("shown", "image", "media/shown.emf", "Internal"),),
        media={"shown.emf": synthetic_emf()},
        # A drawing that the body does not show, such as a header's, is never converted.
        extras={"word/media/logo.emf": synthetic_emf(1)},
    )
    assert calls == [[".emf"]]
    assert "](.images/Synthetic%20Guide/shown.svg)" in result
    assert dict(report.records["image-conversion"].applied) == {"EMF to SVG": 1}


def test_the_programs_that_convert_drawings_in_the_background_count_toward_its_time(
    convert: Converter, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # On Windows, ScriptMaker makes synthetic-tool.exe only from a script whose first line runs
    # "python", and the time in programs names it alike.
    python = "python" if sys.platform == "win32" else sys.executable
    (tmp_path / "bin").mkdir()
    tool = write_executable(tmp_path / "bin", "synthetic-tool", f"#!{python}\n")

    def convert_vectors(
        drawings: dict[str, tuple[bytes, str]], _work: Path
    ) -> dict[str, _drawings.VectorResult]:
        _reference.run_command([str(tool)], "Synthetic tool", quiet=True)
        return {name: (SVG, []) for name in drawings}

    monkeypatch.setattr(_drawings, "_convert_vectors", convert_vectors)
    _result, report, _warnings = convert.reported(
        [image("shown")],
        relations=(("shown", "image", "media/shown.emf", "Internal"),),
        media={"shown.emf": synthetic_emf()},
    )
    assert report.timings.background is not None
    assert report.timings.runs["synthetic-tool"] == 1


def test_a_failed_conversion_waits_for_libreoffice_before_removing_its_work(
    convert: Converter, monkeypatch: pytest.MonkeyPatch
) -> None:
    failing, finished = threading.Event(), threading.Event()

    def convert_vectors(
        drawings: dict[str, tuple[bytes, str]], _work: Path
    ) -> dict[str, _drawings.VectorResult]:
        # Still converting when the conversion fails.
        assert failing.wait(timeout=10)
        time.sleep(0.3)
        finished.set()
        return {name: (SVG, []) for name in drawings}

    def fail(_path: Path, _media: Path, _pandoc: str) -> _tree.Element:
        failing.set()
        raise _models.ConversionError("synthetic Pandoc failure")

    monkeypatch.setattr(_drawings, "_convert_vectors", convert_vectors)
    monkeypatch.setattr(_tree, "read_docx", fail)
    with pytest.raises(_models.ConversionError, match="synthetic Pandoc failure"):
        convert(
            [image("shown")],
            relations=(("shown", "image", "media/shown.emf", "Internal"),),
            media={"shown.emf": synthetic_emf()},
        )
    assert finished.is_set()
