"""Give the prepared copy links and bookmarks that Pandoc reads as Word means them."""

from __future__ import annotations

import copy
import os
import urllib.parse
from pathlib import Path
from xml.etree import ElementTree as ET

from md_doc_converter.converters.docx import fields as _fields
from md_doc_converter.converters.docx import ooxml as _ooxml
from md_doc_converter.converters.docx import publication as _publication
from md_doc_converter.converters.docx import reference as _reference
from md_doc_converter.converters.docx.diagnostics import TransformReport
from md_doc_converter.converters.docx.models import (
    ConversionError,
    ConversionPaths,
)
from md_doc_converter.converters.docx.ooxml import (
    IMAGE_CONTAINERS,
    IMAGE_NODES,
    REL,
    TEXT_TAGS,
    WORD,
)
from md_doc_converter.markdown import file_paths

MISSING_BOOKMARK = "link to a missing Word bookmark; kept as plain text"
# The names Word gives the bookmarks that its tables of contents and cross-references lead to.
_FIELD_BOOKMARKS = ("_Toc", "_Ref")
DRIFTED_BOOKMARK = (
    "Word table-of-contents or cross-reference bookmark starts before the paragraph it marks"
)


def rebase_link(target: str, paths: ConversionPaths) -> str:
    """A local link of the Word document, made relative to the Markdown output.

    A link to a file that does not exist stays as Word wrote it: rebased, it would name the
    folders of the machine that converted the document. So does one to a file on another
    computer's share, which is not looked at. One to a file that no relative path leads to, as
    on Windows from another drive or network share, names its absolute path.
    """
    parsed = _reference.split_uri(target)
    path: str | None = parsed.path
    if parsed.scheme.casefold() == "file":
        path = file_paths.local_url_path(parsed.path)
    elif parsed.scheme:
        return target
    if parsed.netloc or not path:
        return target
    target_path = paths.source_entry.parent / file_paths.file_path(path)
    if paths.elsewhere(target_path):
        return target
    if target_path.resolve() == paths.source or _publication.same_file(target_path, paths.source):
        return urllib.parse.urlunsplit(("", "", "", parsed.query, parsed.fragment))
    if not target_path.exists():
        return target
    try:
        relative = os.path.relpath(target_path.resolve(), paths.output.parent)
    except ValueError:
        absolute = file_paths.url_path(str(target_path.resolve()))
        return urllib.parse.urlunsplit(("", "", absolute, parsed.query, parsed.fragment))
    return urllib.parse.urlunsplit(
        (
            "",
            "",
            urllib.parse.quote(Path(relative).as_posix(), safe="/"),
            parsed.query,
            parsed.fragment,
        )
    )


def _unwrap(node: ET.Element, parents: dict[ET.Element, ET.Element]) -> None:
    """Replace *node* with its children."""
    parent = parents[node]
    position = list(parent).index(node)
    children = list(node)
    parent[position : position + 1] = children
    for child in children:
        parents[child] = parent


def unlink_targetless_links(
    root: ET.Element, relationships: ET.Element, report: TransformReport
) -> None:
    """Keep a hyperlink's contents without a link when it names neither a target nor a bookmark."""
    targets = {node.get("Id", ""): node.get("Target") for node in relationships}
    parents = {child: parent for parent in root.iter() for child in parent}
    for link in list(root.iter(WORD + "hyperlink")):
        identifier = link.get(REL + "id")
        if identifier is not None and not targets.get(identifier):
            link.attrib.pop(REL + "id")
            if identifier not in targets:
                report.skipped(
                    "links",
                    "Word hyperlink relationship is missing; its target is dropped",
                    f"Word hyperlink relationship {identifier!r} is missing; its target is dropped",
                )
        if link.get(REL + "id") is None and not link.get(WORD + "anchor"):
            _unwrap(link, parents)


def report_drifted_bookmarks(root: ET.Element, report: TransformReport) -> None:
    """Report each linked bookmark of a Word table of contents or cross-reference that starts
    before the paragraph it marks.

    Word puts such a bookmark around one paragraph, such as a heading. Text typed at the start
    of that paragraph goes into the bookmark, which then starts at the earlier place: Word's
    links lead there, and so do the Markdown's, until the table of contents is updated and the
    cross-references are inserted again.
    """
    linked = _fields.linked_bookmarks(root)
    starts = {
        node.get(WORD + "id"): node
        for node in root.iter(WORD + "bookmarkStart")
        if node.get(WORD + "name", "").startswith(_FIELD_BOOKMARKS)
        and node.get(WORD + "name") in linked
    }
    if not starts:
        return
    nodes = list(root.iter())
    order = {node: index for index, node in enumerate(nodes)}
    parents = {child: parent for parent in nodes for child in parent}

    def shows(first: int, last: int) -> bool:
        return any(
            node.tag == WORD + "sym"
            or node.tag in IMAGE_CONTAINERS
            or (node.tag in TEXT_TAGS and (node.text or "").strip())
            for node in nodes[first:last]
        )

    for end in root.iter(WORD + "bookmarkEnd"):
        start = starts.get(end.get(WORD + "id"))
        paragraph = _ooxml.paragraph_of(end, parents)
        if start is None or paragraph is None or paragraph is _ooxml.paragraph_of(start, parents):
            continue
        # The end follows text of its paragraph, and something shows before that paragraph.
        if shows(order[paragraph], order[end]) and shows(order[start] + 1, order[paragraph]):
            text = " ".join(_ooxml.paragraph_text(paragraph).split())
            report.warn(
                f"bookmarks: Word bookmark {start.get(WORD + 'name')!r} starts before the "
                f"paragraph it marks, {text!r}; links to it lead where it starts, as in Word",
                kind=DRIFTED_BOOKMARK,
            )


def _retarget_links(
    root: ET.Element, relationships: ET.Element, paths: ConversionPaths, report: TransformReport
) -> None:
    """Give each hyperlink of *root* a target that Pandoc reads as Word means it."""
    relations = {node.get("Id", ""): node for node in relationships}
    for relation in relationships:
        if relation.get("Type", "").endswith("/hyperlink"):
            try:
                relation.set("Target", rebase_link(relation.get("Target", ""), paths))
            except ConversionError as error:
                report.skipped_error("links", error, "hyperlink target", "; target kept as written")
    for link in list(root.iter(WORD + "hyperlink")):
        anchor = link.get(WORD + "anchor")
        relation = relations.get(link.get(REL + "id") or "")
        if not anchor or relation is None:
            continue
        try:
            parsed = _reference.split_uri(relation.get("Target", ""))
        except ConversionError:
            continue
        if parsed.path or parsed.scheme or parsed.netloc:
            # A link to a place in another document: the fragment joins its target.
            joined = copy.deepcopy(relation)
            joined.set("Id", f"docxToMdLink{len(relationships)}")
            joined.set(
                "Target",
                urllib.parse.urlunsplit(
                    (
                        parsed.scheme,
                        parsed.netloc,
                        parsed.path,
                        parsed.query,
                        urllib.parse.quote(anchor, safe=""),
                    )
                ),
            )
            relationships.append(joined)
            link.set(REL + "id", joined.get("Id", ""))
            link.attrib.pop(WORD + "anchor")


def prepare_bookmarks(root: ET.Element, seen: set[str], report: TransformReport) -> list[str]:
    """Keep each bookmark once across parts; return the names kept in this part, in order."""
    parents = {child: parent for parent in root.iter() for child in parent}
    kept: list[str] = []
    scope = set(_ooxml.scoped_iter(root))
    for bookmark in list(root.iter(WORD + "bookmarkStart")):
        name = bookmark.get(WORD + "name", "")
        parent = parents[bookmark]
        drop = parent.tag in {WORD + "tbl", WORD + "tr"} or name == "_GoBack"
        if bookmark in scope and not drop and (not name or name in seen):
            reason = (
                "Word bookmark has no name; dropped"
                if not name
                else "duplicate Word bookmark name; the later one is dropped"
            )
            report.skipped("bookmarks", reason, f"{reason}: {name!r}" if name else reason)
            drop = True
        if drop:
            parent.remove(bookmark)
        elif name not in seen:
            seen.add(name)
            kept.append(name)
    for node in list(root.iter(WORD + "bookmarkEnd")):
        parents[node].remove(node)
    return kept


def prepare_links(
    root: ET.Element,
    relationships: ET.Element,
    paths: ConversionPaths,
    bookmarks: set[str],
    report: TransformReport,
) -> None:
    """Give each hyperlink a target Pandoc reads as Word means it."""
    parents = {child: parent for parent in root.iter() for child in parent}
    _retarget_links(root, relationships, paths, report)
    relations = {node.get("Id", ""): node for node in relationships}
    for link in list(root.iter(WORD + "hyperlink")):
        anchor = link.get(WORD + "anchor")
        relation = relations.get(link.get(REL + "id") or "")
        target = relation.get("Target", "") if relation is not None else ""
        try:
            parsed = _reference.split_uri(target)
        except ConversionError:
            continue
        local = anchor or (
            urllib.parse.unquote(parsed.fragment)
            if not parsed.path and not parsed.scheme and not parsed.netloc
            else ""
        )
        if local and local not in bookmarks:
            _unwrap(link, parents)
            report.skipped(
                "links",
                MISSING_BOOKMARK,
                f"link to missing Word bookmark {local!r}; kept as plain text",
            )

    def renders_link(link: ET.Element) -> bool:
        return bool(link.get(REL + "id") or link.get(WORD + "anchor")) and (
            bool(_ooxml.word_text(link).strip())
            or any(node.tag in IMAGE_NODES for node in link.iter())
        )

    for link in list(_ooxml.scoped_iter(root, WORD + "hyperlink")):
        if not renders_link(link):
            continue
        outer = parents.get(link)
        while outer is not None and not (outer.tag == WORD + "hyperlink" and renders_link(outer)):
            outer = parents.get(outer)
        if outer is not None:
            report.skipped(
                "links",
                "Word hyperlink nested in another hyperlink; its text stays in the outer link",
                "hyperlink nested in another hyperlink; its text stays in the outer link",
            )


def probe_bookmarks(root: ET.Element, names: list[str], probe: str) -> None:
    """End the copy with a paragraph of *probe* and then a link to each bookmark in *names*.

    Pandoc gives a bookmark in a heading the heading's ID, and adjacent bookmarks the first
    one's name, and writes links to them with those; these links say which bookmark has which.
    """
    body = root.find(WORD + "body")
    if body is None or not names:
        return
    paragraph = ET.Element(WORD + "p")
    paragraph.append(_ooxml.word_run(probe))
    for name in names:
        paragraph.append(_ooxml.word_run(" "))
        link = ET.SubElement(paragraph, WORD + "hyperlink", {WORD + "anchor": name})
        link.append(_ooxml.word_run("x"))
    last = len(body) - 1 if len(body) and body[-1].tag == WORD + "sectPr" else len(body)
    body.insert(last, paragraph)
