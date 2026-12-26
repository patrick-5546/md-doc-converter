"""Say which image file each picture of the prepared copy shows, and keep the text of text boxes."""

from __future__ import annotations

import posixpath
from dataclasses import dataclass
from pathlib import PurePosixPath
from xml.etree import ElementTree as ET

from md_doc_converter.converters.docx import media as _media
from md_doc_converter.converters.docx import ooxml as _ooxml
from md_doc_converter.converters.docx import svg as _svg
from md_doc_converter.converters.docx.diagnostics import TransformReport, describe
from md_doc_converter.converters.docx.models import (
    DOCUMENT_PART,
    ConversionError,
    WordPackage,
)
from md_doc_converter.converters.docx.ooxml import (
    DRAWING,
    REL,
    SVG_DRAWING,
    TEXT_BOX_CONTENT,
    VML,
    WORD,
)
from md_doc_converter.converters.docx.prepare.paragraphs import Part, place_of, shows_text

# The media files of the prepared copy: one per picture, so that Pandoc's image says which.
IMAGE_PREFIX = "docx-to-md-image-"
_TEXT_BOX_CONSEQUENCE = "its text is kept after its paragraph"
# A drawing of shapes and text boxes: one that groups its shapes, VML's or DrawingML's, or
# draws them on a canvas. Its text boxes are labels, which only the picture of the whole
# places.
_SHAPE_GROUPS = frozenset(
    {
        VML + "group",
        "{http://schemas.microsoft.com/office/word/2010/wordprocessingGroup}wgp",
        "{http://schemas.microsoft.com/office/word/2010/wordprocessingCanvas}wpc",
    }
)
_DIAGRAM = "Word drawing of shapes and text boxes: no picture of the whole"


@dataclass(frozen=True)
class PreparedImage:
    """A picture of the prepared copy: the package part it shows, and its alt text."""

    part: str
    alt_text: str | None
    # The Word paragraph that holds it, counted from 0, for warnings.
    paragraph_index: int
    from_caption: bool = False


def text_boxes_after_paragraphs(
    root: ET.Element, numbers: dict[ET.Element, int], report: TransformReport
) -> set[ET.Element]:
    """Move the paragraphs of each text box after the paragraph it is anchored to; return them.

    Pandoc reads a VML text box where it is, splitting its paragraph, which a list item does
    not survive, and drops the text of a DrawingML one without a VML copy.
    """
    parents = {child: parent for parent in root.iter() for child in parent}
    moved: dict[ET.Element, int] = {}
    boxed: set[ET.Element] = set()
    for container in list(_ooxml.scoped_iter(root)):
        if container.tag not in {WORD + "pict", WORD + "drawing"}:
            continue
        paragraph = _ooxml.paragraph_of(container, parents)
        holder = None if paragraph is None else parents.get(paragraph)
        if paragraph is None or holder is None:
            continue
        content: list[ET.Element] = []
        boxes = 0
        for box in list(container.iter(TEXT_BOX_CONTENT)):
            owner = parents.get(box)
            nested = owner
            while nested is not None and nested is not container:
                if nested.tag == TEXT_BOX_CONTENT:
                    break
                nested = parents.get(nested)
            if owner is None or nested is not container:
                continue
            content.extend(list(box))
            owner.remove(box)
            boxes += 1
        if not content:
            continue
        where = place_of(paragraph, numbers)
        if boxes > 1 or any(node.tag in _SHAPE_GROUPS for node in container.iter()):
            # Its labels make sense only in the picture, which the author can save in Word.
            report.skipped(
                "images",
                f"{_DIAGRAM}; {_TEXT_BOX_CONSEQUENCE}",
                f"{_DIAGRAM} at {where}, with {boxes} text box(es); {_TEXT_BOX_CONSEQUENCE}",
            )
        else:
            kind = "VML text box" if container.tag == WORD + "pict" else "DrawingML text box"
            reason = f"{kind}: no embedded image; {_TEXT_BOX_CONSEQUENCE}"
            report.skipped(
                "images",
                reason,
                f"{kind} at {where}: no embedded image; {_TEXT_BOX_CONSEQUENCE}",
                section="markdown",
            )
        position = list(holder).index(paragraph) + 1 + moved.get(paragraph, 0)
        holder[position:position] = content
        boxed.update(content)
        moved[paragraph] = moved.get(paragraph, 0) + len(content)
        if not _ooxml.unit_image_nodes(container):
            parents[container].remove(container)
    return boxed


def _image_part(node: ET.Element, relations: dict[str, ET.Element], package: WordPackage) -> str:
    """The embedded package part an image node shows; the error says why there is none."""
    relation_id = node.get(REL + "embed") or node.get(REL + "id")
    if not relation_id:
        if node.get(REL + "link"):
            raise ConversionError("External/missing Word media is not fetched: linked image")
        raise ConversionError("Word image has no relationship")
    relation = relations.get(relation_id)
    if relation is None:
        raise ConversionError(f"Missing Word image relationship {relation_id!r}")
    if relation.get("TargetMode", "").casefold() == "external":
        raise ConversionError(
            f"External/missing Word media is not fetched: {relation.get('Target')!r}"
        )
    name = _ooxml.part_name(DOCUMENT_PART, relation.get("Target", ""))
    if name not in package.parts:
        raise ConversionError(f"Missing Word media part {name!r}")
    if not package.parts[name]:
        raise ConversionError(f"Empty Word media part {name!r}")
    return name


def _select_image(
    node: ET.Element,
    relations: dict[str, ET.Element],
    parents: dict[ET.Element, ET.Element],
    package: WordPackage,
    report: TransformReport,
    where: str,
) -> str:
    """The part an image node shows: Word's SVG version if it has a usable one, or no other
    embedded picture, as when Pandoc could not draw a PNG copy. Publication checks that SVG."""
    svg = next(node.iter(SVG_DRAWING + "svgBlip"), None) if node.tag == DRAWING + "blip" else None
    if svg is not None:
        owner = parents.get(svg)
        fallback = bool(node.get(REL + "embed"))
        try:
            name = _image_part(svg, relations, package)
            if fallback:
                _svg.validate_svg_bytes(package.parts[name], name)
        except ConversionError as error:
            if not fallback:
                raise
            report.skipped(
                "checks",
                "Word SVG version is unusable; its fallback image is used",
                f"{where}: {describe(error)}; its fallback image is used",
                section="detail",
            )
        else:
            node.set(REL + "embed", svg.get(REL + "embed", ""))
            node.attrib.pop(REL + "link", None)
            return name
        finally:
            # Pandoc prefers the SVG version; the preparation has chosen.
            if owner is not None:
                owner.remove(svg)
    name = _image_part(node, relations, package)
    if node.get(REL + "embed"):
        node.attrib.pop(REL + "link", None)
    return name


def choose_note_pictures(
    part: Part, package: WordPackage, numbers: dict[ET.Element, int], report: TransformReport
) -> None:
    """Choose between Word's SVG version of each picture in the notes *part* and the copy that
    Word keeps with it, as for the body's pictures: Pandoc takes the SVG version, even one that
    the checks refuse."""
    parents = {child: parent for parent in part.root.iter() for child in parent}
    relations = {node.get("Id", ""): node for node in part.relationships}
    for node in list(part.root.iter(DRAWING + "blip")):
        if next(node.iter(SVG_DRAWING + "svgBlip"), None) is None:
            continue
        paragraph = _ooxml.paragraph_of(node, parents)
        where = (
            f"image at paragraph {numbers[paragraph] + 1}"
            if paragraph in numbers
            else "image in a note"
        )
        try:
            _select_image(node, relations, parents, package, report, where)
        except ConversionError as error:
            for attribute in (REL + "embed", REL + "link", REL + "id"):
                node.attrib.pop(attribute, None)
            report.skipped_error("images", error, where, "; image dropped")


def _separate_vml_images(
    unit: ET.Element, rest: list[tuple[ET.Element, str]], parents: dict[ET.Element, ET.Element]
) -> None:
    """Give each image after the first of a VML picture a picture of its own, after it.

    Pandoc reads only the first image of a VML picture, such as one of several shapes.
    """
    run = parents.get(unit)
    holder = parents.get(run) if run is not None else None
    if run is None or holder is None or run.tag != WORD + "r":
        return
    position = list(holder).index(run)
    for node, identity in rest:
        parent = parents.get(node)
        if parent is None:
            continue
        parent.remove(node)
        picture = ET.Element(WORD + "r")
        shape = ET.SubElement(ET.SubElement(picture, WORD + "pict"), VML + "shape")
        ET.SubElement(shape, VML + "imagedata", {REL + "id": identity})
        position += 1
        holder.insert(position, picture)


def prepare_images(
    root: ET.Element,
    relationships: ET.Element,
    package: WordPackage,
    modified: dict[str, bytes],
    numbers: dict[ET.Element, int],
    report: TransformReport,
) -> dict[str, PreparedImage]:
    """Point each picture at a media part of its own, holding the image it shows.

    Pandoc names an image by its media file, so the file says which picture it is, with the
    package part shown and the alt text: the picture's figure caption, else Word's alt text.
    """
    parents = {child: parent for parent in root.iter() for child in parent}
    relations = {node.get("Id", ""): node for node in relationships}
    units = _ooxml.image_units(root)
    descriptions = _media.image_descriptions(root, units, numbers)
    images: dict[str, PreparedImage] = {}
    for unit, description in zip(units, descriptions, strict=True):
        where = f"image at paragraph {description.paragraph_index + 1}"
        shown: list[tuple[ET.Element, str]] = []
        for node in _ooxml.unit_image_nodes(unit):
            try:
                part = _select_image(node, relations, parents, package, report, where)
            except ConversionError as error:
                for attribute in (REL + "embed", REL + "link", REL + "id"):
                    node.attrib.pop(attribute, None)
                report.skipped_error("images", error, where, "; image dropped")
                continue
            number = len(images) + 1
            name = f"{IMAGE_PREFIX}{number}{PurePosixPath(part).suffix.casefold()}"
            target = posixpath.join("media", name)
            modified[f"word/{target}"] = package.parts[part]
            identity = f"docxToMdImage{number}"
            ET.SubElement(
                relationships,
                _ooxml.PACKAGE_REL + "Relationship",
                {"Id": identity, "Type": REL[1:-1] + "/image", "Target": target},
            )
            node.set(REL + "embed" if node.tag == DRAWING + "blip" else REL + "id", identity)
            shown.append((node, identity))
            images[name] = PreparedImage(
                part,
                description.alt_text,
                description.paragraph_index,
                from_caption=description.from_caption,
            )
        if unit.tag != WORD + "drawing":
            _separate_vml_images(unit, shown[1:], parents)
    return images


def keep_horizontal_lines(
    root: ET.Element, numbers: dict[ET.Element, int], report: TransformReport
) -> None:
    """Give each horizontal line of *root* the form that Pandoc reads, and report the other
    drawings without an image, which are omitted."""
    parents = {child: parent for parent in root.iter() for child in parent}
    for container in _ooxml.image_containers_without_images(root):
        owner = _ooxml.paragraph_of(container, parents)
        where = place_of(owner, numbers)
        kind = _ooxml.container_kind(container)
        if kind == "horizontal line" and owner is not None and not shows_text(owner):
            # Pandoc reads a horizontal line only as a paragraph of one run of one shape.
            owner[:] = [ET.Element(WORD + "r")]
            ET.SubElement(ET.SubElement(owner[0], WORD + "pict"), VML + "rect")
            report.applied("images", "horizontal line(s) kept")
            continue
        report.skipped(
            "images",
            f"{kind}: no embedded image; omitted",
            f"{kind} at {where}: no embedded image; omitted",
        )
