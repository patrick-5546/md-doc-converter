"""Recover image descriptions and publish validated document media."""

from __future__ import annotations

import hashlib
import html
import ntpath
import re
import unicodedata
import urllib.parse
from collections import Counter, defaultdict
from concurrent.futures import Future, ThreadPoolExecutor, wait
from pathlib import Path, PurePosixPath
from xml.etree import ElementTree as ET

from md_doc_converter.converters.docx import ooxml as _ooxml
from md_doc_converter.converters.docx.diagnostics import TransformReport
from md_doc_converter.converters.docx.drawings import (
    DRAWN_AS_PNG,
    KEPT_USES,
    PNG_SIGNATURE,
    SVG_AS_PNG,
    WHOLE_PAGE,
    NotInstalled,
    VectorResult,
    background_conversion,
    svg_to_draw,
    vector_results,
)
from md_doc_converter.converters.docx.models import (
    DOCUMENT_PART,
    MEDIA_FOLDER,
    ConversionError,
    ConversionPaths,
    ImageDescription,
    PackageError,
    WordPackage,
)
from md_doc_converter.converters.docx.ooxml import DRAWING_WORD, OFFICE, VML, WORD
from md_doc_converter.converters.docx.svg import UnsafeSvgError, validate_svg_bytes

WEB_IMAGE_SUFFIXES = frozenset({".png", ".svg", ".jpg", ".jpeg", ".gif", ".webp", ".bmp"})


VECTOR_SUFFIXES = frozenset({".emf", ".wmf"})


# The kinds of image that Word keeps pictures in, as Office's list of image parts and Apache
# POI name them. None of them holds a script. A file of another kind, such as a web page, could
# run one where it is opened.
IMAGE_SUFFIXES = (
    WEB_IMAGE_SUFFIXES
    | VECTOR_SUFFIXES
    | {".tif", ".tiff", ".pict", ".pct", ".wdp", ".jxr", ".emz", ".wmz", ".pcz"}
    | {".jp2", ".ico", ".pcx", ".xbm", ".dib", ".wpg"}
)


# How the files of those kinds that browsers do not show start, where they all start alike. A
# server that knows no type for such a name, as Apache knows none for .pcz, sends the file
# without one. A browser then reads it by its first bytes.
_TIFF = re.compile(rb"II[*+]\x00|MM\x00[*+]")
_JPEG_XR = re.compile(rb"II\xbc")
_GZIP = re.compile(rb"\x1f\x8b")
_SIGNATURES = {
    ".tif": _TIFF,
    ".tiff": _TIFF,
    ".wdp": _JPEG_XR,
    ".jxr": _JPEG_XR,
    ".emz": _GZIP,
    ".wmz": _GZIP,
    ".pcz": _GZIP,
    ".jp2": re.compile(rb"\x00\x00\x00\x0cjP  \r\n\x87\n|\xffO\xffQ"),
    ".ico": re.compile(rb"\x00\x00\x01\x00"),
    ".pcx": re.compile(rb"\x0a[\x00\x02-\x05][\x00\x01]"),
    ".wpg": re.compile(rb"\xffWPC"),
}
# What a browser reads as a page or a document there.
_SCRIPTABLE = re.compile(rb"(?:\xef\xbb\xbf|\xfe\xff|\xff\xfe)?[\t\n\x0c\r ]*<|%PDF-")


def _is_image(suffix: str, data: bytes) -> bool:
    """Whether *data*, named with *suffix*, is an image of a kind that Word keeps pictures in."""
    if suffix in WEB_IMAGE_SUFFIXES or suffix in VECTOR_SUFFIXES:
        return True
    if suffix not in IMAGE_SUFFIXES:
        return False
    signature = _SIGNATURES.get(suffix)
    return bool(signature.match(data)) if signature else not _SCRIPTABLE.match(data)


MIME_SUFFIXES = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/gif": ".gif",
    "image/bmp": ".bmp",
    "image/webp": ".webp",
    "image/svg+xml": ".svg",
    "image/tiff": ".tif",
    "image/x-emf": ".emf",
    "image/emf": ".emf",
    "image/x-wmf": ".wmf",
    "image/wmf": ".wmf",
}


_CAPTION_SEPARATORS = ":.-\u2011\u2013\u2014 "
_FIGURE_NUMBER = re.compile(
    r"\s*(?i:figure|fig\.)\s*(?:\d+|[A-Z]|[IVXLC]+)(?:[.\-\u2011\u2013]\d+)*(?![\w\u2011-])"
)
# What ends the alt text that Word generates in English, and a file name, which some programs
# write as the alt text of a picture.
_NOT_BY_THE_AUTHOR = re.compile(
    r".*(?:description automatically generated|AI-generated content may be incorrect)\.?"
    r"|[^\s].*\.(?:bmp|emf|gif|jpe?g|png|svg|tiff?|webp|wmf)",
    re.IGNORECASE,
)
_OTHER_CAPTION = re.compile(r"\s*(?i:table|equation)\s*(?:\d|[A-Z]\b)")


def _caption_title(paragraph: ET.Element) -> str | None:
    """The title of a figure caption, or None when *paragraph* is not one.

    A figure caption is in Word's Caption style or numbered by a SEQ Figure field; table and
    equation captions are not. Its title is the text after the number, or all of its text
    when nothing follows the number.
    """
    pieces: list[str] = []
    fields: list[list[str]] = []
    sequence: str | None = None
    after = 0
    for run in paragraph.iter(WORD + "r"):
        for node in run:
            if node.tag == WORD + "fldChar":
                kind = node.get(WORD + "fldCharType")
                if kind == "begin":
                    fields.append([])
                elif kind == "end" and fields:
                    match = re.match(r"\s*SEQ\s+(\S+)", "".join(fields.pop()), re.IGNORECASE)
                    if match and sequence is None:
                        sequence, after = match.group(1).casefold(), len("".join(pieces))
            elif node.tag == WORD + "instrText" and fields:
                fields[-1].append(node.text or "")
            elif node.tag == WORD + "t":
                pieces.append(node.text or "")
            elif node.tag == WORD + "noBreakHyphen":
                pieces.append("-")
            elif node.tag in {WORD + "tab", WORD + "br", WORD + "cr"}:
                pieces.append(" ")
    text = "".join(pieces)
    style = paragraph.find(f"./{WORD}pPr/{WORD}pStyle")
    styled = style is not None and style.get(WORD + "val", "").casefold() == "caption"
    if sequence in {"table", "equation"} or (sequence not in {None, "figure"} and not styled):
        return None
    if sequence is not None:
        title = text[after:]
    elif styled and not _OTHER_CAPTION.match(text):
        number = _FIGURE_NUMBER.match(text)
        title = text[number.end() :] if number else text
    else:
        return None
    title = " ".join(title.split()).lstrip(_CAPTION_SEPARATORS)
    text = " ".join(text.split())
    return title if re.search(r"\w", title) else text or None


def image_descriptions(
    root: ET.Element,
    units: list[ET.Element] | None = None,
    numbers: dict[ET.Element, int] | None = None,
) -> list[ImageDescription]:
    """Describe each image by the alt text that its author wrote, or else by its figure caption,
    or else by any other alt text, and by the number of its paragraph: the one in *numbers* if
    given, else its index outside text boxes.

    A caption is the nearest paragraph with text above or below a paragraph with one image,
    in the same table cell or body. An image with a caption on both sides takes the one on
    the side where most of the document's captions are, and each caption describes one image.
    """
    parents = {child: parent for parent in root.iter() for child in parent}
    paragraphs = list(_ooxml.scoped_iter(root, WORD + "p"))
    paragraph_indices = (
        {paragraph: index for index, paragraph in enumerate(paragraphs)}
        if numbers is None
        else numbers
    )
    drawings = _ooxml.image_units(root) if units is None else units

    def ancestor(node: ET.Element, tags: set[str]) -> ET.Element | None:
        current: ET.Element | None = node
        while current is not None and current.tag not in tags:
            current = parents.get(current)
        return current

    image_paragraphs = [ancestor(drawing, {WORD + "p"}) for drawing in drawings]
    counts = Counter(image_paragraphs)
    containers: dict[ET.Element | None, list[ET.Element]] = defaultdict(list)
    for paragraph in paragraphs:
        containers[ancestor(paragraph, {WORD + "tc", WORD + "body"})].append(paragraph)

    titles: dict[ET.Element, str | None] = {}
    metadata: list[str | None] = []
    captions: list[dict[int, ET.Element]] = []
    for drawing, paragraph in zip(drawings, image_paragraphs, strict=True):
        properties = next(drawing.iter(DRAWING_WORD + "docPr"), None)
        values = (
            [properties.get(key, "") for key in ("descr", "title")]
            if properties is not None
            else []
        )
        values.extend(
            node.get(key, "")
            for node in drawing.iter()
            if node.tag in {VML + "shape", VML + "imagedata"}
            for key in ("alt", "title", OFFICE + "title")
        )
        metadata.append(
            next((re.sub(r"\s+", " ", value).strip() for value in values if value.strip()), None)
        )
        found: dict[int, ET.Element] = {}
        if paragraph is not None and counts[paragraph] == 1:
            siblings = containers[ancestor(paragraph, {WORD + "tc", WORD + "body"})]
            position = siblings.index(paragraph)
            for direction in (-1, 1):
                index = position + direction
                while 0 <= index < len(siblings):
                    sibling = siblings[index]
                    if _ooxml.paragraph_text(sibling) or counts[sibling]:
                        if sibling not in titles:
                            titles[sibling] = _caption_title(sibling)
                        if titles[sibling] is not None:
                            found[direction] = sibling
                        break
                    index += direction
        captions.append(found)
    sides = Counter(side for found in captions if len(found) == 1 for side in found)
    preferred = 1 if sides[1] >= sides[-1] else -1
    chosen: dict[int, ET.Element] = {}
    for side in (preferred, -preferred):
        claims = Counter(
            found[side]
            for index, found in enumerate(captions)
            if index not in chosen and side in found
        )
        taken = set(chosen.values())
        for index, found in enumerate(captions):
            caption = found.get(side)
            if index in chosen or caption is None or caption in taken or claims[caption] > 1:
                continue
            chosen[index] = caption
            taken.add(caption)
    result: list[ImageDescription] = []
    for index, (paragraph, description) in enumerate(zip(image_paragraphs, metadata, strict=True)):
        title = titles[chosen[index]] if index in chosen else None
        if description and not _NOT_BY_THE_AUTHOR.fullmatch(description):
            title = None
        result.append(
            ImageDescription(
                title or description,
                paragraph_indices.get(paragraph, -1) if paragraph is not None else -1,
                from_caption=title is not None,
            )
        )
    return result


def image_url(name: PurePosixPath, paths: ConversionPaths) -> str:
    directory = paths.images.relative_to(paths.output.parent)
    return urllib.parse.quote((directory / name).as_posix(), safe="/")


def escape_image_alt_text(value: str) -> str:
    text = html.escape(value, quote=False).replace("\n", " ")
    return re.sub(r"([\\`*_\[\]|])", r"\\\1", text)


def media_name(part: str) -> PurePosixPath:
    """The name an image part is published under: relative to the media folder if in it."""
    name = PurePosixPath(part)
    return name.relative_to(MEDIA_FOLDER) if name.is_relative_to(MEDIA_FOLDER) else name


class ImageStager:
    """Publish each distinct image once under a unique name, converting EMF/WMF to SVG, or to
    PNG where its SVG would be too large, and an SVG that could run a script to PNG.

    LibreOffice starts converting the drawings that the document's body shows when the stager
    is created, in the background, while the document is read; `close` waits for it. It draws
    the SVGs only once one of them is published, as most have a PNG copy that is shown instead.

    What only an Azure DevOps wiki does not show is reported if the images are for a *wiki*.
    """

    def __init__(self, work: Path, package: WordPackage, *, wiki: bool = False) -> None:
        self._wiki = wiki
        self.root = work / "final-images"
        self._cache = work / "emf-cache"
        self._runs = 0
        self._parts: dict[str, str] = {}
        # The document's EMF/WMF drawings by digest. Those that the body shows convert in the
        # background; any other, such as one in a footnote, when it is published.
        self._vectors: dict[str, tuple[bytes, str]] = {}
        # Its SVGs, until the first that could run a script is published.
        self._svgs: list[bytes] = []
        shown = set(_ooxml.related_parts(package.relationships, DOCUMENT_PART, "image"))
        background: dict[str, tuple[bytes, str]] = {}
        for name, data in package.parts.items():
            suffix = PurePosixPath(name).suffix.casefold()
            if not data or suffix not in IMAGE_SUFFIXES:
                continue
            digest = hashlib.sha256(data).hexdigest()
            current = self._parts.get(digest)
            if current is None or (
                PurePosixPath(name).is_relative_to(MEDIA_FOLDER)
                and not PurePosixPath(current).is_relative_to(MEDIA_FOLDER)
            ):
                self._parts[digest] = name
            if suffix in VECTOR_SUFFIXES:
                self._vectors.setdefault(digest, (data, suffix))
                if name in shown:
                    background.setdefault(digest, (data, suffix))
            elif suffix == ".svg":
                self._svgs.append(data)
        self._converted: dict[str, bytes | str | NotInstalled] = {}
        self._findings: dict[str, list[str]] = {}
        self._missing_reported: set[str] = set()
        # Each image's published name, or None for one that is not published.
        self._published: dict[str, PurePosixPath | None] = {}
        self._names: set[str] = set()
        self._data = 0
        self.root.mkdir()
        # How many drawings LibreOffice converts in the background.
        self.drawings = len(background)
        self._background: Future[dict[str, VectorResult]] | None = None
        if background:
            self._runs += 1
            executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="libreoffice")
            self._background = executor.submit(
                background_conversion(background, self._cache / f"run-{self._runs}")
            )
            executor.shutdown(wait=False)

    def close(self) -> None:
        """Wait for the background conversion, which writes in the work folder, to end."""
        if self._background is not None:
            wait([self._background])

    @property
    def count(self) -> int:
        return sum(name is not None for name in self._published.values())

    def publish(
        self, key: str, data: bytes, preferred: PurePosixPath, report: TransformReport
    ) -> PurePosixPath | None:
        """Publish *data* once per *key*, under a name like *preferred*, and return its name, or
        None for a file that is not an image, or an SVG that could run a script and is not
        drawn as a PNG."""
        if key in self._published:
            return self._published[key]
        # In NFC, as Git on macOS commits a file name, so that the link matches the file
        # everywhere. Two names that macOS takes for one are then the same here.
        preferred = PurePosixPath(unicodedata.normalize("NFC", preferred.as_posix()))
        suffix = preferred.suffix.casefold()
        if not _is_image(suffix, data):
            report.skipped(
                "images",
                "Word picture's file is not an image; image dropped",
                f"{preferred.as_posix()} is not an image; image dropped",
            )
            self._published[key] = None
            return None
        content = data
        if suffix in VECTOR_SUFFIXES:
            converted = self._convert(data, suffix, preferred, report)
            if converted is not None:
                kind = ".png" if converted.startswith(PNG_SIGNATURE) else ".svg"
                content, preferred = converted, preferred.with_suffix(kind)
        elif suffix == ".svg":
            try:
                validate_svg_bytes(data, preferred.as_posix())
            except UnsafeSvgError as error:
                drawn = self._draw_svg(data, preferred, report)
                if not isinstance(drawn, bytes):
                    reason = f", and could not be drawn as a PNG: {drawn}" if drawn else ""
                    report.skipped(
                        "images",
                        "Word SVG could run a script; image dropped",
                        f"{error}{reason}; image dropped",
                    )
                    self._published[key] = None
                    return None
                content, preferred = drawn, preferred.with_suffix(".png")
            except ConversionError as error:
                report.skipped(
                    "checks",
                    "Word SVG has unresolved resources or is malformed; published as-is",
                    str(error),
                )
        elif suffix not in WEB_IMAGE_SUFFIXES:
            report.skipped(
                "image-conversion",
                f"{suffix} images are not converted; published as-is",
                f"{preferred.as_posix()}: browsers may not display {suffix} images",
            )
        name = self._unique(preferred, report)
        destination = self.root.joinpath(*name.parts)
        # On Windows, a segment such as D: leads to another drive, a name such as NUL to a
        # device and x.png. to x.png's file.
        if (
            ".." in name.parts
            or ntpath.isreserved(name.as_posix())
            or not destination.is_relative_to(self.root)
        ):
            raise PackageError(f"Unsafe image name: {name.as_posix()!r}")
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(content)
        self._published[key] = name
        return name

    def publish_data(
        self, mime: str, data: bytes, report: TransformReport, suffix: str = ""
    ) -> PurePosixPath | None:
        part = self._parts.get(hashlib.sha256(data).hexdigest())
        if part is not None:
            return self.publish("part:" + part, data, media_name(part), report)
        key = "data:" + hashlib.sha256(data).hexdigest()
        if key not in self._published:
            self._data += 1
        extension = MIME_SUFFIXES.get(mime.casefold(), suffix.casefold() or ".bin")
        return self.publish(
            key, data, PurePosixPath(f"converted-image{self._data}{extension}"), report
        )

    def _unique(self, preferred: PurePosixPath, report: TransformReport) -> PurePosixPath:
        name, ordinal = preferred, 1
        while name.as_posix().casefold() in self._names:
            ordinal += 1
            name = preferred.with_name(f"{preferred.stem}-{ordinal}{preferred.suffix}")
        if name != preferred:
            report.warn(
                f"Image name {preferred.as_posix()} is already used; published as {name}",
                section="detail",
            )
        self._names.add(name.as_posix().casefold())
        return name

    def _drawn(
        self, data: bytes, suffix: str, preferred: PurePosixPath, report: TransformReport
    ) -> bytes | str | NotInstalled:
        """The SVG or PNG of the drawing *data*, or why it has none. Reports the notes on it,
        and what a missing program means for drawings of its kind."""
        digest = hashlib.sha256(data).hexdigest()
        if self._background is not None:
            self._store(self._background.result())
            self._background = None
        if digest not in self._converted:
            # Every drawing not yet converted converts in the same LibreOffice run.
            pending = {
                key: value for key, value in self._vectors.items() if key not in self._converted
            }
            pending[digest] = (data, suffix)
            self._runs += 1
            self._store(vector_results(pending, self._cache / f"run-{self._runs}"))
        cached = self._converted[digest]
        for message in self._findings.pop(digest, []):
            if message.startswith(KEPT_USES) and not self._wiki:
                continue
            kind = next(
                (
                    kind
                    for kind in (WHOLE_PAGE, DRAWN_AS_PNG, KEPT_USES, SVG_AS_PNG)
                    if message.startswith(kind)
                ),
                None,
            )
            if kind is not None:
                report.warn(f"{preferred.as_posix()}: {message}", kind=kind, section="markdown")
            else:
                report.warn(f"{preferred.as_posix()}: {message}", section="detail")
        if isinstance(cached, NotInstalled):
            effect = (
                "SVG images that could run a script are left out"
                if suffix == ".svg"
                else "EMF and WMF drawings are published as they are, which browsers do not show"
            )
            if effect not in self._missing_reported:
                self._missing_reported.add(effect)
                # Without a kind, since the missing programs are no problem in the document.
                report.warn(
                    f"{cached}, so {effect}; md-doc-converter doctor says how to install "
                    + ("it" if cached.count == 1 else "them")
                )
        elif isinstance(cached, bytes):
            drawn = "PNG" if cached.startswith(PNG_SIGNATURE) else "SVG"
            report.applied("image-conversion", f"{suffix[1:].upper()} to {drawn}")
        return cached

    def _draw_svg(
        self, data: bytes, preferred: PurePosixPath, report: TransformReport
    ) -> bytes | str | None:
        """A PNG of the SVG *data*, which could run a script; or why it has none, unless the
        check of the SVG or the warning about a missing program says so."""
        # The document's other SVGs that could run a script are drawn in the same run.
        for svg in self._svgs:
            copied = svg_to_draw(svg)
            if isinstance(copied, bytes):
                self._vectors[hashlib.sha256(copied).hexdigest()] = (copied, ".svg")
        self._svgs.clear()
        copied = svg_to_draw(data)
        if not isinstance(copied, bytes):
            return copied
        drawn = self._drawn(copied, ".svg", preferred, report)
        return None if isinstance(drawn, NotInstalled) else drawn

    def _convert(
        self, data: bytes, suffix: str, preferred: PurePosixPath, report: TransformReport
    ) -> bytes | None:
        cached = self._drawn(data, suffix, preferred, report)
        label = suffix[1:].upper()
        if isinstance(cached, NotInstalled):
            report.skipped(
                "image-conversion",
                f"published as {label}: {cached}",
                f"{preferred.as_posix()}: published as {label}: {cached}",
                section="detail",
            )
            return None
        if isinstance(cached, str):
            report.skipped(
                "image-conversion",
                f"{label} to SVG conversion failed; published as {label}",
                f"{preferred.as_posix()}: {cached}",
            )
            return None
        return cached

    def _store(self, results: dict[str, VectorResult]) -> None:
        for key, (result, findings) in results.items():
            self._converted[key] = result
            self._findings[key] = findings
