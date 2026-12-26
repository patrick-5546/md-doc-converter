"""Pictures: their files, alt text and text boxes."""

from __future__ import annotations

import copy
import unicodedata
from pathlib import Path
from xml.etree import ElementTree as ET

import pytest

from md_doc_converter import executables
from md_doc_converter.converters.docx import ooxml as _ooxml
from md_doc_converter.converters.docx import pipeline as _pipeline
from md_doc_converter.converters.docx import reference as _reference
from md_doc_converter.converters.docx import validation as _validation
from tests.support.converter import Converter
from tests.support.docx import (
    PNG,
    SVG,
    R,
    W,
    cell,
    grouped_image,
    hyperlink,
    image,
    legacy_image,
    numbered,
    numbering_xml,
    paragraph,
    row,
    table,
    text_box,
    write_docx,
)


def test_png_and_svg_do_not_require_office_or_poppler(
    convert: Converter, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    original = executables.which

    def forbid_optional(name: str, path: str | None = None) -> str | None:
        if name in {"libreoffice", "soffice", "pdftocairo", "pdfinfo", "pdftotext"}:
            pytest.fail(f"Unnecessary optional dependency probe: {name}")
        return original(name, path)

    def forbid_office() -> str | None:
        pytest.fail("Unnecessary optional dependency probe: LibreOffice")

    monkeypatch.setattr(executables, "which", forbid_optional)
    monkeypatch.setattr(executables, "libreoffice", forbid_office)
    result, stats = convert(
        [image("png"), image("svg")],
        relations=(
            ("png", "image", "media/image.png", "Internal"),
            ("svg", "image", "media/image.svg", "Internal"),
        ),
        media={"image.png": PNG, "image.svg": SVG},
    )
    assert ".images/Synthetic%20Guide/image.png" in result
    assert ".images/Synthetic%20Guide/image.svg" in result
    assert stats["image_occurrences"] == 2
    assert (tmp_path / ".images" / "Synthetic Guide" / "image.png").read_bytes() == PNG


def test_images_in_table_cells_keep_a_markdown_table(convert: Converter) -> None:
    result, report, _warnings = convert.reported(
        [table(row(cell("Diagram"), header=True), row(cell(image())), columns=1)],
        relations=(("image", "image", "media/image.png", "Internal"),),
        media={"image.png": PNG},
    )
    assert result == "| Diagram |\n| --- |\n| ![Diagram](.images/Synthetic%20Guide/image.png) |\n"
    assert "  tables: applied (1 Markdown)" in report.summary()


def test_missing_alt_text_is_empty_and_reported(
    convert: Converter, capsys: pytest.CaptureFixture[str]
) -> None:
    result, stats = convert(
        [image(alt=None)],
        relations=(("image", "image", "media/image.png", "Internal"),),
        media={"image.png": PNG},
    )
    assert stats["unresolved_alt_text"] == 1
    assert "Unresolved alt text" in capsys.readouterr().err
    assert "![](.images/Synthetic%20Guide/image.png)" in result


def test_a_document_without_images_gets_no_image_directory(
    convert: Converter, source: Path, tmp_path: Path
) -> None:
    output = tmp_path / "out" / "Guide.md"
    convert(
        [image(alt="Diagram")],
        output=output,
        relations=(("image", "image", "media/image.png", "Internal"),),
        media={"image.png": PNG},
    )
    assert (output.parent / ".images" / "Guide" / "image.png").is_file()
    write_docx(source, [paragraph("Text only")])
    _pipeline.convert_docx(source, output, replace_generated=True)
    assert sorted(path.name for path in output.parent.iterdir()) == ["Guide.md"]


def test_caption_alt_text_is_recovered_without_invention(convert: Converter, pandoc: str) -> None:
    result, _stats = convert(
        [image(alt=None), paragraph("Figure 2-1: Request flow", "Caption")],
        relations=(("image", "image", "media/image.png", "Internal"),),
        media={"image.png": PNG},
    )
    assert next(_reference.pandoc_html(result, pandoc).iter("img")).get("alt") == "Request flow"


def test_a_picture_word_hides_in_a_field_is_left_out(convert: Converter) -> None:
    # A copy of the figure is the result of a field without a code, which Word does not show,
    # so the caption describes the one picture that Word shows.
    figure = image(alt=None)
    hidden = image("copy", alt=None).find(W + "r")
    assert hidden is not None
    for kind in ("begin", "separate"):
        ET.SubElement(ET.SubElement(figure, W + "r"), W + "fldChar", {W + "fldCharType": kind})
    figure.append(hidden)
    ET.SubElement(ET.SubElement(figure, W + "r"), W + "fldChar", {W + "fldCharType": "end"})
    result, report, _warnings = convert.reported(
        [figure, paragraph("Figure 4: Request flow", "Caption")],
        relations=(
            ("image", "image", "media/image.png", "Internal"),
            ("copy", "image", "media/copy.png", "Internal"),
        ),
        media={"image.png": PNG, "copy.png": PNG},
    )
    assert result.count("![") == 1
    assert "![Request flow](" in result
    assert "copy" not in result
    assert "  fields: applied (1 field result(s) that Word does not show removed)" in (
        report.summary()
    )


def test_caption_replaces_generated_alt_text_and_is_reported(convert: Converter) -> None:
    boxed = paragraph("Note")
    boxed.extend(list(text_box("Box label", legacy=True)))
    result, report, _warnings = convert.reported(
        [
            image(alt="Boxes. Description automatically generated"),
            paragraph("Figure 3: Request flow", "Caption"),
            boxed,
        ],
        relations=(("image", "image", "media/image.png", "Internal"),),
        media={"image.png": PNG},
    )
    assert "![Request flow](.images/" in result
    assert (
        "  images: partial (1 applied, 1 image(s) described by their caption, 1 not applied)"
        in report.summary()
    )


def test_an_image_below_a_heading_has_no_alt_text_of_its_own(convert: Converter) -> None:
    # The heading above is not alt text, also when Word numbers it and it stays a list item.
    outlined = numbered("Trackers")
    properties = outlined.find(W + "pPr")
    assert properties is not None
    ET.SubElement(properties, W + "outlineLvl", {W + "val": "1"})
    result, report, warnings = convert.reported(
        [
            paragraph("Block diagram", "Heading1"),
            paragraph(""),
            image(alt=None),
            outlined,
            image(alt=None),
        ],
        relations=(("image", "image", "media/image.png", "Internal"),),
        media={"image.png": PNG},
        extras={"word/numbering.xml": numbering_xml()},
    )
    assert result.count("![](.images/") == 2
    assert "  images: applied (2)" in report.summary()
    assert warnings.count("Unresolved alt text") == 2


def test_repeated_and_nested_media_keep_exact_occurrences(convert: Converter, pandoc: str) -> None:
    result, stats = convert(
        [image(), table(row(cell(image(), "Table picture")), columns=1), image()],
        relations=(("image", "image", "media/image.png", "Internal"),),
        media={"image.png": PNG},
    )
    assert len(list(_reference.pandoc_html(result, pandoc).iter("img"))) == 3
    assert stats["unique_images"] == 1


def test_linked_image_with_literal_alt_characters_survives(convert: Converter, pandoc: str) -> None:
    link = hyperlink("", relation="external")
    hyperlink_node = link.find(W + "hyperlink")
    assert hyperlink_node is not None
    hyperlink_node.clear()
    hyperlink_node.set(R + "id", "external")
    for run in image(alt=r"A [B] | C \ D").findall(W + "r"):
        hyperlink_node.append(run)
    result, _stats = convert(
        [link],
        relations=(
            ("image", "image", "media/image.png", "Internal"),
            ("external", "hyperlink", "https://example.test/target", "External"),
        ),
        media={"image.png": PNG},
    )
    parsed = _validation.collect_references(_reference.pandoc_html(result, pandoc))
    assert parsed.links == ["https://example.test/target"]
    assert next(_reference.pandoc_html(result, pandoc).iter("img")).get("alt") == r"A [B] | C \ D"


def test_multiple_images_and_text_in_one_word_run_are_not_dropped(convert: Converter) -> None:
    content = ET.Element(W + "p")
    run = ET.SubElement(content, W + "r")
    ET.SubElement(run, W + "t").text = "Before "
    for _ in range(2):
        drawing = image().find(f"./{W}r/{W}drawing")
        assert drawing is not None
        run.append(drawing)
    ET.SubElement(run, W + "t").text = " After"
    result, stats = convert(
        [content],
        relations=(("image", "image", "media/image.png", "Internal"),),
        media={"image.png": PNG},
    )
    assert "Before" in result
    assert "After" in result
    assert stats["image_occurrences"] == 2


def test_native_svg_extension_is_preferred_over_raster_fallback(convert: Converter) -> None:
    content = image("png")
    blip = content.find(f".//{_ooxml.DRAWING}blip")
    assert blip is not None
    extension = ET.SubElement(
        ET.SubElement(blip, _ooxml.DRAWING + "extLst"), _ooxml.DRAWING + "ext"
    )
    ET.SubElement(extension, _ooxml.SVG_DRAWING + "svgBlip", {R + "embed": "svg"})
    result, stats = convert(
        [content],
        relations=(
            ("png", "image", "media/fallback.png", "Internal"),
            ("svg", "image", "media/vector.svg", "Internal"),
        ),
        media={"fallback.png": PNG, "vector.svg": SVG},
    )
    assert "vector.svg" in result
    assert "fallback.png" not in result
    assert stats["unique_images"] == 1


@pytest.mark.parametrize(
    ("name", "data"),
    [
        pytest.param("page.html", b"<html><script>alert(1)</script></html>", id="web-page"),
        pytest.param(
            "drawing.xml", SVG.replace(b"<path", b"<script>alert(1)</script><path"), id="xml"
        ),
        pytest.param("picture", b"<html><script>alert(1)</script></html>", id="no-suffix"),
        pytest.param(
            "drawing.pcz", b"<html><script>alert(1)</script></html>", id="web-page-as-an-image"
        ),
        pytest.param(
            "drawing.dib",
            b"\n<html><script>alert(1)</script></html>",
            id="web-page-as-an-image-without-a-signature",
        ),
        pytest.param("scan.tif", b"synthetic", id="other-data-as-an-image"),
    ],
)
def test_a_word_picture_whose_file_is_not_an_image_is_left_out(
    name: str, data: bytes, convert: Converter, source: Path
) -> None:
    result, report, warnings = convert.reported(
        [paragraph("Before"), image("file"), paragraph("After")],
        relations=(("file", "image", f"media/{name}", "Internal"),),
        media={name: data},
    )
    assert result == "Before\n\nAfter\n"
    assert not (source.parent / ".images").exists()
    assert f"warning: images: {name} is not an image; image dropped" in warnings
    reason = "Word picture's file is not an image; image dropped"
    assert dict(report.records["images"].skipped) == {reason: 1}
    assert report.sections[reason] == "word"


def test_a_word_picture_of_an_image_type_that_browsers_do_not_show_is_published_as_is(
    convert: Converter,
) -> None:
    result, report, warnings = convert.reported(
        [image("tif")],
        relations=(("tif", "image", "media/scan.tif", "Internal"),),
        media={"scan.tif": b"II*\x00synthetic TIFF"},
    )
    assert result == "![Diagram](.images/Synthetic%20Guide/scan.tif)\n"
    assert "warning: image-conversion: scan.tif: browsers may not display .tif images" in warnings
    assert dict(report.records["image-conversion"].skipped) == {
        ".tif images are not converted; published as-is": 1
    }


@pytest.mark.parametrize("kind", ["pict", "object"])
def test_legacy_picture_and_object_previews_keep_metadata(
    kind: str, convert: Converter, pandoc: str
) -> None:
    result, stats = convert(
        [legacy_image(kind)],
        relations=(("image", "image", "media/image.png", "Internal"),),
        media={"image.png": PNG},
    )
    assert stats["image_occurrences"] == 1
    assert result.count("image.png") == 1
    parsed = _reference.pandoc_html(result, pandoc)
    assert next(parsed.iter("img")).get("alt") == "Legacy preview"


def test_each_image_of_a_vml_picture_is_shown(convert: Converter) -> None:
    # Pandoc reads only the first image of a VML picture, here one of two shapes.
    content = legacy_image()
    picture = content.find(f"./{W}r/{W}pict")
    assert picture is not None
    picture.append(copy.deepcopy(picture[0]))
    result, report, warnings = convert.reported(
        [content],
        relations=(("image", "image", "media/image.png", "Internal"),),
        media={"image.png": PNG},
    )
    url = ".images/Synthetic%20Guide/image.png"
    assert result == f"![Legacy preview]({url})![Legacy preview]({url})\n"
    assert report.status("images") == "applied"
    assert "images:" not in warnings


def test_packaged_picture_fallback_is_used_for_unsupported_native_drawing(
    convert: Converter,
) -> None:
    content = ET.Element(W + "p")
    alternate = ET.SubElement(ET.SubElement(content, W + "r"), _ooxml.MC + "AlternateContent")
    choice = ET.SubElement(alternate, _ooxml.MC + "Choice", {"Requires": "wpg"})
    ET.SubElement(choice, W + "drawing")
    fallback = ET.SubElement(alternate, _ooxml.MC + "Fallback")
    picture = legacy_image().find(f"./{W}r/{W}pict")
    assert picture is not None
    fallback.append(picture)
    result, stats = convert(
        [content],
        relations=(("image", "image", "media/image.png", "Internal"),),
        media={"image.png": PNG},
    )
    assert stats["image_occurrences"] == 1
    assert "Legacy preview" in result


def test_legacy_picture_with_a_text_box_keeps_each_once(convert: Converter) -> None:
    content = legacy_image()
    picture = content.find(f"./{W}r/{W}pict")
    assert picture is not None
    caption = ET.SubElement(
        picture, _ooxml.VML + "shape", {"id": "caption", "type": "#_x0000_t202"}
    )
    box = ET.SubElement(ET.SubElement(caption, _ooxml.VML + "textbox"), _ooxml.TEXT_BOX_CONTENT)
    box.append(paragraph("Caption text"))
    result, stats = convert(
        [content],
        relations=(("image", "image", "media/image.png", "Internal"),),
        media={"image.png": PNG},
    )
    assert stats["image_occurrences"] == 1
    assert result.count("image.png") == 1
    assert result.count("Caption text") == 1


def test_media_with_same_basename_in_distinct_package_paths_are_not_flattened(
    convert: Converter,
) -> None:
    result, _stats = convert(
        [image("one"), image("two")],
        relations=(
            ("one", "image", "media/one/image.png", "Internal"),
            ("two", "image", "media/two/image.png", "Internal"),
        ),
        media={"one/image.png": PNG, "two/image.png": PNG},
    )
    assert "/one/image.png" in result
    assert "/two/image.png" in result


def test_image_paths_are_published_in_one_unicode_form(convert: Converter, tmp_path: Path) -> None:
    decomposed = unicodedata.normalize("NFD", "café.png")
    result, _stats = convert(
        [image()],
        output=tmp_path / unicodedata.normalize("NFD", "Résumé.md"),
        relations=(("image", "image", f"media/{decomposed}", "Internal"),),
        media={decomposed: PNG},
    )
    assert "](.images/R%C3%A9sum%C3%A9/caf%C3%A9.png)" in result
    published = tmp_path / ".images" / "Résumé"
    assert list(published.parent.iterdir()) == [published]
    assert [path.name for path in published.iterdir()] == [unicodedata.normalize("NFC", "café.png")]


def test_missing_media_is_dropped_and_reported(convert: Converter) -> None:
    result, report, warnings = convert.reported(
        [paragraph("Before"), image(), paragraph("After")],
        relations=(("image", "image", "media/missing.png", "Internal"),),
    )
    assert "Before" in result
    assert "After" in result
    assert "![" not in result
    assert "Missing Word media part 'word/media/missing.png'; image dropped" in warnings
    assert report.status("images") == "not applied"
    assert dict(report.records["images"].skipped) == {
        "Missing Word media part '...'; image dropped": 1
    }


def test_external_images_are_not_fetched_and_are_reported(convert: Converter) -> None:
    result, report, warnings = convert.reported(
        [paragraph("Before"), image(), paragraph("After")],
        relations=(("image", "image", "https://example.test/image.png", "External"),),
    )
    assert "After" in result
    assert "![" not in result
    assert "example.test" not in result
    assert "not fetched: 'https://example.test/image.png'; image dropped" in warnings
    assert report.status("images") == "not applied"


def test_linked_image_with_an_embedded_copy_uses_the_copy(convert: Converter) -> None:
    content = image()
    blip = next(content.iter(_ooxml.DRAWING + "blip"))
    blip.set(R + "link", "linked")
    result, report, _warnings = convert.reported(
        [content],
        relations=(
            ("image", "image", "media/image.png", "Internal"),
            ("linked", "image", "cid:image001.png@01DA1234.5678ABCD", "External"),
        ),
        media={"image.png": PNG},
    )
    assert "](.images/Synthetic%20Guide/image.png)" in result
    assert "cid:" not in result
    assert report.status("images") == "applied"
    assert report.status("checks") == "applied"


def test_text_boxes_are_reported_without_stopping_conversion(convert: Converter) -> None:
    result, report, warnings = convert.reported(
        [
            paragraph("Before"),
            text_box("Boxed drawing text"),
            text_box("Boxed legacy text", legacy=True),
            paragraph("After"),
        ]
    )
    assert result == "Before\n\nBoxed drawing text\n\nBoxed legacy text\n\nAfter\n"
    assert dict(report.records["images"].skipped) == {
        "DrawingML text box: no embedded image; its text is kept after its paragraph": 1,
        "VML text box: no embedded image; its text is kept after its paragraph": 1,
    }
    assert "DrawingML text box at paragraph 2: no embedded image" in warnings


def _labels(*texts: str) -> list[ET.Element]:
    """VML text boxes holding *texts*, as a Word drawing's labels."""
    boxes = []
    for text in texts:
        shape = ET.Element(_ooxml.VML + "rect")
        ET.SubElement(ET.SubElement(shape, _ooxml.VML + "textbox"), _ooxml.TEXT_BOX_CONTENT).append(
            paragraph(text)
        )
        boxes.append(shape)
    return boxes


def test_a_drawing_of_shapes_and_text_boxes_is_reported_to_check_in_word(
    convert: Converter,
) -> None:
    # A VML group of labels and a line, and a DrawingML group of labels: only the picture of
    # the whole places the labels, which are kept after their paragraph.
    group = ET.Element(_ooxml.VML + "group")
    group.extend([*_labels("Fetch unit", "Decode unit"), ET.Element(_ooxml.VML + "line")])
    legacy = paragraph("Pipeline")
    ET.SubElement(ET.SubElement(legacy, W + "r"), W + "pict").append(group)
    modern = text_box("Issue queue")
    group_ns = "http://schemas.microsoft.com/office/word/2010/wordprocessingGroup"
    data = next(modern.iter(_ooxml.DRAWING + "graphicData"))
    shape = data[0]
    data.remove(shape)
    data.set("uri", group_ns)
    second = copy.deepcopy(shape)
    next(second.iter(W + "t")).text = "Writeback queue"
    ET.SubElement(data, f"{{{group_ns}}}wgp").extend([shape, second])
    result, report, warnings = convert.reported(
        [paragraph("Before"), legacy, modern, text_box("A lone note"), paragraph("After")]
    )
    assert result == (
        "Before\n\nPipeline\n\nFetch unit\n\nDecode unit\n\nIssue queue\n\nWriteback queue\n\n"
        "A lone note\n\nAfter\n"
    )
    diagram = "Word drawing of shapes and text boxes: no picture of the whole"
    assert dict(report.records["images"].skipped) == {
        f"{diagram}; its text is kept after its paragraph": 2,
        "DrawingML text box: no embedded image; its text is kept after its paragraph": 1,
    }
    assert f"images: {diagram} at paragraph 2, with 2 text box(es)" in warnings
    assert f"images: {diagram} at paragraph 3, with 2 text box(es)" in warnings
    issues = report.issues()
    split = issues.index("docx-to-md: expected in Markdown:")
    assert issues.index("docx-to-md: to check in Word:") < split
    assert f"  2  {diagram}; its text is kept after its paragraph" in issues[:split]
    assert (
        "  1  DrawingML text box: no embedded image; its text is kept after its paragraph"
        in issues[split:]
    )


def test_picture_in_a_drawing_group_is_published(convert: Converter) -> None:
    result, report, _warnings = convert.reported(
        [paragraph("Before"), grouped_image(), paragraph("After")],
        relations=(("image", "image", "media/grouped.png", "Internal"),),
        media={"grouped.png": PNG},
    )
    assert ".images/Synthetic%20Guide/grouped.png" in result
    assert "Grouped diagram" in result
    assert "After" in result
    assert report.status("images") == "applied"
    assert report.status("checks") == "applied"
