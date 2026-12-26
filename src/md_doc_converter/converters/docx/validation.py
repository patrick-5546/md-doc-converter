"""Check the Markdown before it is published: anchors, Word bookmarks, images and links."""

from __future__ import annotations

import re
import urllib.parse
from collections import Counter
from collections.abc import Iterable, Iterator
from pathlib import Path
from xml.etree import ElementTree as ET

from md_doc_converter.converters.docx import reference as _reference
from md_doc_converter.converters.docx.models import (
    ConversionError,
    ConversionPaths,
    DocumentNavigation,
    DocumentReferences,
)
from md_doc_converter.markdown import file_paths

Issue = tuple[str, str]
"""A generic reason for the transform summary, and the finding that names the item."""


def collect_references(root: ET.Element) -> DocumentReferences:
    references = DocumentReferences()

    def visit(node: ET.Element, *, in_table: bool = False) -> None:
        if node.tag in {"pre", "code", "script", "style", "textarea"}:
            return
        anchor = node.get("id") or (node.get("name") if node.tag == "a" else None)
        if anchor:
            references.anchors.append(anchor)
        if node.tag == "a" and node.get("href") is not None:
            references.links.append(node.get("href", ""))
        if node.tag in {"img", "audio", "video", "source", "embed"}:
            if node.get("src") is None:
                references.sourceless.append(str(node.tag))
            else:
                references.images.append(node.get("src", ""))
        if node.tag == "object":
            references.images.append(node.get("data", ""))
        if node.get("poster"):
            references.images.append(node.get("poster", ""))
        if not in_table and isinstance(node.tag, str) and re.fullmatch(r"h[1-6]", node.tag):
            references.headings.append(int(node.tag[1]))
        if node.tag == "table":
            references.tables.append(node)
        for child in node:
            visit(child, in_table=in_table or node.tag == "table")

    visit(root)
    return references


class _AnotherShareError(ConversionError):
    """A target on another computer's share, which the checks do not look at."""


_ANOTHER_SHARE = "a link to another computer's share is not checked"


def _local_target(target: str, paths: ConversionPaths) -> tuple[Path, str] | None:
    parsed = _reference.split_uri(target)
    if parsed.scheme and parsed.scheme.casefold() != "file":
        return None
    if parsed.netloc:
        if parsed.scheme.casefold() == "file":
            raise ConversionError(f"Cannot validate remote file link: {target}")
        return None
    decoded = file_paths.file_path(parsed.path)
    if parsed.scheme.casefold() == "file" and not Path(decoded).is_absolute():
        raise ConversionError(f"File URL is not absolute: {target}")
    destination = paths.output.parent / decoded if decoded else paths.output
    if paths.elsewhere(destination):
        raise _AnotherShareError(f"Target on another computer's share: {target}")
    return destination.resolve(), urllib.parse.unquote(parsed.fragment)


def _svg_ids(path: Path) -> set[str]:
    return {node.get("id", "") for node in ET.parse(path).getroot().iter()}


def _file_anchors(destination: Path, target: str, pandoc: str) -> set[str]:
    suffix = destination.suffix.casefold()
    if suffix == ".md":
        parsed = _reference.pandoc_html(destination.read_text(encoding="utf-8"), pandoc)
    elif suffix in {".html", ".htm"}:
        parsed = _reference.parse_html(destination.read_text(encoding="utf-8"))
    else:
        raise ConversionError(f"Cannot validate retained file fragment: {target}")
    return set(collect_references(parsed).anchors)


def validate_outputs(
    markdown: str,
    root: ET.Element,
    paths: ConversionPaths,
    staged_images: Path,
    pandoc: str,
    source: DocumentNavigation | None = None,
) -> list[Issue]:
    """Return every problem found in *markdown*, whose HTML is *root*; *source* gives the Word
    bookmarks to check."""
    issues: list[Issue] = []

    def issue(reason: str, detail: str) -> None:
        issues.append((reason, detail))

    page = paths.output.name
    information = collect_references(root)
    duplicates = [anchor for anchor, count in Counter(information.anchors).items() if count > 1]
    if duplicates:
        issue(
            "duplicate anchors on a page",
            f"Duplicate anchors in {page}: {', '.join(duplicates)}",
        )
    for tag in information.sourceless:
        issue("retained media has no source", f"Retained <{tag}> has no source in {page}")
    if source is not None:
        if source.bookmarks & _reference.declared_html_ids(markdown, pandoc):
            issue(
                "Word bookmark markup remains",
                f"Explicit Word bookmark markup remains in {page}",
            )
        for name, target in source.bookmark_targets.items():
            if target and target not in information.anchors:
                issue(
                    "a Word bookmark has no valid section destination",
                    f"Word bookmark {name!r} has no valid section destination",
                )
    issues.extend(_image_issues(information.images, paths, staged_images))
    issues.extend(_link_issues(information, paths, staged_images, pandoc))
    return issues


def _image_issues(
    targets: Iterable[str], paths: ConversionPaths, staged_images: Path
) -> Iterator[Issue]:
    """The problems of the images that the Markdown shows."""
    page = paths.output.name
    for target in targets:
        try:
            local = _local_target(target, paths)
        except _AnotherShareError:
            yield _ANOTHER_SHARE, f"Image on another computer's share in {page}: {target}"
            continue
        except ConversionError as error:
            yield "an image source cannot be checked", f"Image in {page}: {error}"
            continue
        if local is None:
            yield (
                "an image is remote or was not recovered",
                f"Unrecovered/remote image in {page}: {target}",
            )
            continue
        destination, fragment = local
        if not destination.is_relative_to(paths.images):
            yield (
                "an image is outside the image directory",
                f"Image outside the images folder in {page}: {target}",
            )
            continue
        staged = staged_images / destination.relative_to(paths.images)
        if not staged.is_file() or staged.is_symlink() or not staged.stat().st_size:
            yield "an image file is missing", f"Missing retained image in {page}: {target}"
            continue
        if not fragment:
            continue
        try:
            found = staged.suffix.casefold() == ".svg" and fragment in _svg_ids(staged)
        except ET.ParseError:
            found = False
        if not found:
            yield (
                "an image fragment does not resolve",
                f"Missing SVG fragment in {page}: {target}",
            )


def _link_issues(
    information: DocumentReferences, paths: ConversionPaths, staged_images: Path, pandoc: str
) -> Iterator[Issue]:
    """The problems of the links in the Markdown to its own headings and to local files."""
    page = paths.output.name
    output = paths.output.resolve()
    external_cache: dict[Path, set[str]] = {}
    for target in information.links:
        try:
            local = _local_target(target, paths)
        except _AnotherShareError:
            yield _ANOTHER_SHARE, f"Link to another computer's share in {page}: {target}"
            continue
        except ConversionError as error:
            yield "a link target cannot be checked", f"Link in {page}: {error}"
            continue
        if local is None:
            continue
        destination, fragment = local
        anchors: set[str]
        if destination == output:
            anchors = set(information.anchors)
        elif destination.is_relative_to(paths.images):
            staged = staged_images / destination.relative_to(paths.images)
            if not staged.is_file():
                yield (
                    "a linked image file is missing",
                    f"Missing linked asset in {page}: {target}",
                )
                continue
            if not fragment:
                continue
            try:
                anchors = _svg_ids(staged) if staged.suffix.casefold() == ".svg" else set()
            except ET.ParseError:
                anchors = set()
        else:
            if not destination.exists():
                yield (
                    "a local link target does not exist",
                    f"Broken retained local link in {page}: {target}",
                )
                continue
            parsed = _reference.split_uri(target)
            if parsed.scheme or parsed.path.startswith("/"):
                yield (
                    "a local link works only on this computer",
                    f"Link to an absolute path in {page}: {target}",
                )
            if not fragment:
                continue
            if destination not in external_cache:
                try:
                    external_cache[destination] = _file_anchors(destination, target, pandoc)
                except (ConversionError, OSError, UnicodeError, ET.ParseError) as error:
                    yield (
                        "a link fragment into a local file cannot be checked",
                        f"Link in {page}: {error}",
                    )
                    continue
            anchors = external_cache[destination]
        if fragment and fragment not in anchors:
            yield (
                "a link fragment does not resolve",
                f"Unresolved retained fragment in {page}: {target}",
            )
