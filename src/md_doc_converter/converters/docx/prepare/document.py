"""Prepare a private copy of a Word document so that Pandoc reads it as docx-to-md converts it.

Pandoc reads Word well, but not everything as docx-to-md converts it. The copy shows the
document with every change accepted, keeps the text that fields and text boxes show, drops
hidden text, and says in terms Pandoc reads which paragraphs are headings, code and plain
text, and which image file each picture shows. The footnotes and endnotes get the same steps,
except those for headings, text boxes, the pictures' files and the content between
list items. The source document is never changed.
"""

from __future__ import annotations

import copy
import uuid
import zipfile
from collections.abc import Collection, Iterable
from dataclasses import dataclass, field
from itertools import chain
from pathlib import Path
from xml.etree import ElementTree as ET

from md_doc_converter.converters.docx import fields as _fields
from md_doc_converter.converters.docx import ooxml as _ooxml
from md_doc_converter.converters.docx import tables as _tables
from md_doc_converter.converters.docx.diagnostics import TransformReport, transform
from md_doc_converter.converters.docx.models import (
    DOCUMENT_PART,
    NOTES_PARTS,
    NUMBERING_PART,
    STYLES_PART,
    ConversionError,
    ConversionPaths,
    WordPackage,
    relationships_part_of,
)
from md_doc_converter.converters.docx.ooxml import WORD
from md_doc_converter.converters.docx.prepare.code import prepare_code
from md_doc_converter.converters.docx.prepare.headings import (
    add_counters,
    keep_metadata_in_body,
    prepare_headings,
)
from md_doc_converter.converters.docx.prepare.links import (
    MISSING_BOOKMARK,
    prepare_bookmarks,
    prepare_links,
    probe_bookmarks,
    report_drifted_bookmarks,
    unlink_targetless_links,
)
from md_doc_converter.converters.docx.prepare.lists import (
    join_split_lists,
    list_numbering,
    mark_list_content,
    unnumber_unlabeled,
)
from md_doc_converter.converters.docx.prepare.paragraphs import (
    NOTE_REFERENCES,
    Part,
    Styles,
    make_plain_paragraph,
    paragraph_numbers,
    place_of,
)
from md_doc_converter.converters.docx.prepare.pictures import (
    PreparedImage,
    choose_note_pictures,
    keep_horizontal_lines,
    prepare_images,
    text_boxes_after_paragraphs,
)

_EMPTY_TABLE = "Word table is empty; omitted"
_HIDDEN_RESULT = "Word field without a field name holds what Word does not show; kept"
EMPTY_SEQUENCE = "Word caption number shows nothing until the fields are updated"
ZERO_REFERENCE = (
    "Word cross-reference to a paragraph number shows 0; insert the cross-reference again in Word"
)
_UNLABELED_ITEMS = "Word list paragraph(s) without a number or bullet kept as paragraphs"
_LIST_GAPS = "empty paragraph(s) inside a Word list omitted"
# The text that starts each paragraph that tells the tree where a table or paragraph between
# the items of a Word list goes.
LIST_MARKER = "DOCXTOMDLIST"
# The text of the runs that mark each Word phonetic guide, a ruby, for the tree.
RUBY_MARKER = "DOCXTOMDRUBY"
# The text of each heading that has Pandoc count, in its Word list, a numbered heading made a
# paragraph; the tree removes them.
COUNTER_MARKER = "DOCXTOMDCOUNTER"
IMPORTED_DOCUMENT = (
    "Word imported document (altChunk): not converted; omitted; save the document in Word"
)
# Paragraph styles that make Pandoc take the paragraph as the caption of a table or picture
# beside it, away from its place.
_CAPTION_STYLES = frozenset({"caption", "table caption", "image caption"})


@dataclass
class PreparedDocument:
    path: Path
    # By the name of the media file that the picture shows in the prepared copy.
    images: dict[str, PreparedImage] = field(default_factory=dict[str, PreparedImage])
    # The text that starts the paragraph of links to each Word bookmark, in this order, which
    # the copy ends with when it has bookmarks.
    probe: str = ""
    bookmarks: list[str] = field(default_factory=list[str])
    # The text that starts each paragraph that marks a table or paragraph between the items of
    # a list for the tree, which removes them all.
    list_marker: str = ""
    ruby_marker: str = ""
    counter_marker: str = ""


def _read_notes(package: WordPackage, report: TransformReport) -> list[Part]:
    """The parts of Word's footnotes and endnotes. One that cannot be read, such as one nested
    too deeply, stays as it is, for Pandoc to read if it can."""
    notes: list[Part] = []
    for name in NOTES_PARTS:
        if name not in package.parts:
            continue
        relationships_part = relationships_part_of(name)
        relationships = package.parts.get(relationships_part)
        reading = name
        try:
            root = _ooxml.read_xml(name, package.parts[name])
            reading = relationships_part
            links = (
                ET.Element(_ooxml.PACKAGE_REL + "Relationships")
                if relationships is None
                else _ooxml.read_xml(relationships_part, relationships)
            )
        except ET.ParseError as error:
            report.warn(
                f"Could not prepare {reading}: {error}; left for Pandoc to read",
                kind="Word notes could not be prepared; left for Pandoc to read",
            )
            continue
        notes.append(Part(name, root, links))
    return notes


def _report_fields(
    texts: Collection[ET.Element],
    kept: Iterable[ET.Element],
    numbers: dict[ET.Element, int],
    report: TransformReport,
) -> None:
    """Report what only the author can put right in Word, since the Markdown shows a field's
    cached result as Word does: the results in *kept*, which Word does not show; the caption
    numbers, and other SEQ fields, that show nothing until the fields are updated; and the
    cross-references that show 0, as the number of a paragraph that has none."""

    def places(paragraphs: Iterable[ET.Element]) -> list[str]:
        ordered = sorted(paragraphs, key=lambda paragraph: numbers.get(paragraph, -1))
        return [place_of(paragraph, numbers) for paragraph in ordered]

    for where in places(kept):
        report.skipped("fields", _HIDDEN_RESULT, f"{where}: {_HIDDEN_RESULT}")
    for where in places(chain.from_iterable(map(_fields.empty_sequences, texts))):
        report.warn(
            f"fields: {where}: Word caption number (SEQ field) shows nothing until the fields "
            "are updated; see Updating the fields in Word, in md-doc-converter's Word "
            "conversion guide",
            kind=EMPTY_SEQUENCE,
        )
    for where in places(chain.from_iterable(map(_fields.zero_paragraph_references, texts))):
        report.warn(
            f"fields: {where}: Word cross-reference to a paragraph number shows 0, as for a "
            "paragraph without a number; insert the cross-reference again in Word",
            kind=ZERO_REFERENCE,
        )


def _report_imported_documents(
    texts: Collection[ET.Element], numbers: dict[ET.Element, int], report: TransformReport
) -> None:
    """Report each document imported into *texts*, a w:altChunk, which Pandoc drops, and name
    it by the paragraph before it."""
    for text in texts:
        before: ET.Element | None = None
        for node in text.iter():
            if node.tag in NOTE_REFERENCES:
                # A note is where its reference is.
                before = next(node.iter(WORD + "p"), None)
            elif node.tag == WORD + "p":
                before = node
            elif node.tag == WORD + "altChunk":
                where = (
                    f"after paragraph {numbers[before] + 1}"
                    if before in numbers
                    else "at the start of the document"
                )
                report.warn(
                    f"Word imported document (altChunk) {where}: not converted; omitted; save "
                    "the document in Word",
                    kind=IMPORTED_DOCUMENT,
                )


def _omit_empty_tables(
    root: ET.Element, numbers: dict[ET.Element, int], report: TransformReport
) -> None:
    """Omit the tables that show nothing, and name each by the paragraph where it starts."""
    for table in _tables.omit_empty_tables(root):
        first = next(table.iter(WORD + "p"), None)
        where = place_of(first, numbers)
        report.skipped("tables", _EMPTY_TABLE, f"{where}: {_EMPTY_TABLE}")


def _prepare_tables(
    root: ET.Element, numbers: dict[ET.Element, int], report: TransformReport
) -> None:
    """Give Pandoc tables that it reads whole, without the rows and tables that show nothing.

    A table that shows nothing goes first, so that nothing else reports on it.
    """
    with transform(report, "tables"):
        _omit_empty_tables(root, numbers, report)
    for problem in _tables.canonicalize_horizontal_merges(root):
        report.warn(
            f"Legacy horizontal table merge kept as written: {problem}",
            kind="legacy horizontal table merge kept as written",
            section="markdown",
        )
    _tables.complete_table_grids(root)
    with transform(report, "tables"):
        report.applied("tables", "empty row(s) omitted", _tables.drop_empty_rows(root))
        parents = {child: parent for parent in root.iter() for child in parent}
        omitted = 0
        for table in reversed(list(root.iter(WORD + "tbl"))):
            for row in table.findall(WORD + "tr"):
                if row.find(WORD + "tc") is None:
                    table.remove(row)
            if table.find(WORD + "tr") is None:
                parents[table].remove(table)
                omitted += 1
        report.applied("tables", "table(s) without cells omitted", omitted)


def _plain_layout(root: ET.Element, styles: Styles) -> None:
    """Keep paragraphs where they are, as paragraphs: Pandoc takes a caption into the table or
    picture beside it, and reads a paragraph indented more than its style as a block quote."""
    for paragraph in root.iter(WORD + "p"):
        if _CAPTION_STYLES & set(styles.names(paragraph)):
            make_plain_paragraph(paragraph)
        properties = paragraph.find(WORD + "pPr")
        if properties is not None:
            for indent in properties.findall(WORD + "ind"):
                properties.remove(indent)


def _mark_ruby(root: ET.Element, marker: str) -> None:
    """Replace each Word phonetic guide, a w:ruby, which Pandoc reads as plain text, with the
    runs of its base text and its guide, between runs of *marker* for the tree."""
    parents = {child: parent for parent in root.iter() for child in parent}
    for run in [node for node in root.iter(WORD + "r") if node.find(WORD + "ruby") is not None]:
        properties = run.find(WORD + "rPr")
        pieces: list[ET.Element] = []
        rest: ET.Element | None = None
        for child in list(run):
            if child.tag == WORD + "rPr":
                continue
            if child.tag == WORD + "ruby":
                rest = None
                base, guide = child.find(WORD + "rubyBase"), child.find(WORD + "rt")
                shown = [] if base is None else list(base)
                if guide is not None and _ooxml.word_text(guide).strip():
                    shown = [
                        _ooxml.word_run(marker + "B"),
                        *shown,
                        _ooxml.word_run(marker + "G"),
                        *guide,
                        _ooxml.word_run(marker + "E"),
                    ]
                pieces.extend(shown)
                continue
            # The run's other content keeps its place and its properties.
            if rest is None:
                rest = ET.Element(WORD + "r", run.attrib)
                if properties is not None:
                    rest.append(copy.deepcopy(properties))
                pieces.append(rest)
            rest.append(child)
        holder = parents[run]
        position = list(holder).index(run)
        holder[position : position + 1] = pieces


def _write_package(package: WordPackage, destination: Path, modified: dict[str, bytes]) -> None:
    pending = dict(modified)
    with zipfile.ZipFile(destination, "w", zipfile.ZIP_DEFLATED) as archive:
        for entry in package.entries:
            data = pending.pop(entry.filename, package.parts[entry.filename])
            # DOCX allows only stored and Deflate parts, even if zipfile read another method.
            if entry.compress_type in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
                archive.writestr(entry, data)
            else:
                archive.writestr(entry.filename, data)
        for name, data in pending.items():
            archive.writestr(name, data)


def prepare_document(
    package: WordPackage, paths: ConversionPaths, work: Path, report: TransformReport
) -> PreparedDocument:
    """Write the prepared copy of *package* to *work*; the report says what changed."""
    root = copy.deepcopy(package.root)
    relationships = copy.deepcopy(package.relationships)
    notes = _read_notes(package, report)
    parts = [Part(DOCUMENT_PART, root, relationships), *notes]
    texts = [part.root for part in parts]
    styles = Styles(package.styles)
    modified: dict[str, bytes] = {}
    for text in texts:
        _ooxml.accept_view(text)
    # Warnings name paragraphs by these numbers, taken before any are moved, joined or omitted.
    numbers = paragraph_numbers(root, texts[1:])
    _report_imported_documents(texts, numbers, report)
    with transform(report, "fields"):
        for part in parts:
            problems, pages = _fields.normalize_hyperlink_fields(part.root, part.relationships)
            for problem in problems:
                report.skipped(
                    "links", "Word hyperlink field could not be decoded; kept as text", problem
                )
            report.applied("fields", "table-of-contents page number(s) dropped", pages)
    for part in parts:
        unlink_targetless_links(part.root, part.relationships, report)
    known = {
        name
        for text in texts
        for node in text.iter(WORD + "bookmarkStart")
        if (name := node.get(WORD + "name", ""))
    }
    for text in texts:
        for name in _fields.unlink_missing_references(text, known):
            report.skipped(
                "links",
                MISSING_BOOKMARK,
                f"cross-reference to missing Word bookmark {name!r}; kept as plain text",
            )
    with transform(report, "fields"):
        for text in texts:
            report.applied("fields", "simple field(s) kept", _fields.expand_simple_fields(text))
        kept: list[ET.Element] = []
        for text in texts:
            repairs, found = _fields.repair_fields(text)
            for detail, count in repairs.items():
                report.applied("fields", detail, count)
            kept.extend(found)
        _report_fields(texts, kept, numbers, report)
        for text in texts:
            report.applied("fields", "check box(es) shown", _fields.form_check_boxes(text))
            report.applied(
                "fields", "page number(s) kept as text", _fields.unlink_page_references(text)
            )
    with transform(report, "hidden-text"):
        report.applied(
            "hidden-text",
            count=sum(_ooxml.drop_hidden_text(text, package.styles) for text in texts),
        )
    with transform(report, "spaces"):
        report.applied(
            "spaces", count=sum(_ooxml.plain_spaces(text, package.styles) for text in texts)
        )
        report.applied(
            "spaces",
            "no-break hyphen(s) and left-to-right mark(s) made plain",
            _ooxml.plain_hyphens_and_marks(root, package.styles, *texts[1:]),
        )
    with transform(report, "underline"):
        report.applied(
            "underline",
            count=sum(_ooxml.drop_redundant_underline(text, package.styles) for text in texts),
        )
    for text in texts:
        # Pandoc reads only the first picture of a run, and none of its text.
        _ooxml.split_drawing_runs(text)
        _prepare_tables(text, numbers, report)
    boxed = text_boxes_after_paragraphs(root, numbers, report)
    numbered, unlabeled, levels, numbering = list_numbering(package, styles, report)
    if numbering is not None:
        modified[NUMBERING_PART] = numbering
    with transform(report, "lists"):
        report.applied(
            "lists",
            _UNLABELED_ITEMS,
            sum(unnumber_unlabeled(text, styles, unlabeled, levels) for text in texts),
        )
    parents = {child: parent for parent in root.iter() for child in parent}

    def in_table(node: ET.Element) -> bool:
        current = parents.get(node)
        while current is not None:
            if current.tag == WORD + "tbl":
                return True
            current = parents.get(current)
        return False

    def number_of(paragraph: ET.Element) -> str | None:
        """The numId of the Word list that numbers *paragraph*, including a heading."""
        try:
            number = _ooxml.numbering_reference(paragraph, styles.definitions)
        except ConversionError:
            return None
        return number if number is not None and int(number) and number in numbered else None

    def list_of(paragraph: ET.Element) -> str | None:
        """The numId of the Word list that *paragraph* is an item of, as Pandoc reads it."""
        return (
            None if _ooxml.pandoc_heading(paragraph, styles.definitions) else number_of(paragraph)
        )

    def list_item(paragraph: ET.Element) -> bool:
        """Whether *paragraph* is an item of a Word list, as Pandoc reads it."""
        return list_of(paragraph) is not None

    counted: dict[ET.Element, tuple[str, ET.Element]] = {}
    headings: list[ET.Element] = []
    title: ET.Element | None = None
    with transform(report, "headings"):
        headings, title = prepare_headings(
            root, styles, number_of, levels, in_table, numbers, counted, report
        )
    # The list that numbers each heading made a paragraph.
    listed = {paragraph: number for paragraph, (number, _numbering) in counted.items()}
    with transform(report, "code"):
        bodies = [*root.findall(WORD + "body"), *(note for text in texts[1:] for note in text)]
        for body in bodies:
            prepare_code(body, styles, package, set(headings), list_item, numbers, report)
    images: dict[str, PreparedImage] = {}
    with transform(report, "images"):
        images = prepare_images(root, relationships, package, modified, numbers, report)
        for part in notes:
            choose_note_pictures(part, package, numbers, report)
        for text in texts:
            keep_horizontal_lines(text, numbers, report)
    with transform(report, "lists"):
        report.applied(
            "lists", _LIST_GAPS, sum(join_split_lists(text, list_of, listed) for text in texts)
        )
    # Set before marking, so that the tree removes every marker even if marking fails.
    list_marker = LIST_MARKER + uuid.uuid4().hex.upper()
    with transform(report, "lists"):
        mark_list_content(
            root, styles, levels, list_of, boxed, listed, list_marker, numbers, report
        )
    report_drifted_bookmarks(root, report)
    kept_bookmarks: set[str] = set()
    bookmarks = [name for text in texts for name in prepare_bookmarks(text, kept_bookmarks, report)]
    for part in parts:
        prepare_links(part.root, part.relationships, paths, kept_bookmarks, report)
    keep_metadata_in_body(root, styles, numbered, title)
    for text in texts:
        _plain_layout(text, styles)
    # Last, so that no step reads the markers as the document's text.
    counter_marker = COUNTER_MARKER + uuid.uuid4().hex.upper()
    add_counters(root, counted, styles, counter_marker)
    ruby_marker = RUBY_MARKER + uuid.uuid4().hex.upper()
    for text in texts:
        _mark_ruby(text, ruby_marker)
    probe = "DOCXTOMDBOOKMARKS" + uuid.uuid4().hex.upper()
    probe_bookmarks(root, bookmarks, probe)
    modified[DOCUMENT_PART] = _ooxml.word_xml_bytes(root, package.parts[DOCUMENT_PART])
    modified[relationships_part_of(DOCUMENT_PART)] = ET.tostring(
        relationships, encoding="utf-8", xml_declaration=True
    )
    for part in notes:
        modified[part.name] = _ooxml.word_xml_bytes(part.root, package.parts[part.name])
        modified[relationships_part_of(part.name)] = ET.tostring(
            part.relationships, encoding="utf-8", xml_declaration=True
        )
    if styles.changed and STYLES_PART in package.parts:
        modified[STYLES_PART] = _ooxml.word_xml_bytes(styles.root, package.parts[STYLES_PART])
    elif styles.changed:
        modified[STYLES_PART] = ET.tostring(styles.root, encoding="utf-8", xml_declaration=True)
    prepared = work / "prepared.docx"
    _write_package(package, prepared, modified)
    return PreparedDocument(
        prepared, images, probe, bookmarks, list_marker, ruby_marker, counter_marker
    )
