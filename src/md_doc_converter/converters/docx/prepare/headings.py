"""Say which paragraphs of the prepared copy are headings, and at which level."""

from __future__ import annotations

from collections.abc import Callable, Collection
from xml.etree import ElementTree as ET

from md_doc_converter.converters.docx import ooxml as _ooxml
from md_doc_converter.converters.docx.diagnostics import TransformReport
from md_doc_converter.converters.docx.models import ConversionError
from md_doc_converter.converters.docx.ooxml import WORD
from md_doc_converter.converters.docx.prepare.paragraphs import (
    RANGE_MARKUP,
    Styles,
    has_picture,
    make_plain_paragraph,
    place_of,
    set_style,
    shows_text,
)

_EMPTY_HEADING = "Word heading has no text; omitted"
_PICTURE_HEADING = "Word heading has only a picture; kept as a paragraph"
_LISTED_HEADING = "Word numbers this outline-level heading as a list item; kept as a list item"
SKIPPED_LEVEL = "Word heading skips a level; kept at its level"
HEADING_NUMBERS = (
    "Word heading numbers are not kept; text such as 'See section 1.1' may match no heading"
)
_TITLE_NOT_FIRST = "the Word title is not a paragraph before the first heading; kept as written"
_NO_LEVEL_LEFT = "a level 6 heading has no Markdown level left below the title; kept as a paragraph"
_MOVED_DOWN = "heading(s) moved down one level"
# Paragraph styles that Pandoc reads as metadata when they lead the document.
_METADATA_STYLES = frozenset({"title", "subtitle", "author", "date", "abstract"})


def keep_metadata_in_body(
    root: ET.Element, styles: Styles, numbered: Collection[str], title: ET.Element | None
) -> None:
    """Keep the leading Title, Subtitle, Author, Date and Abstract paragraphs in the body.

    Pandoc reads them as metadata, which it does not write; without the style, they are
    paragraphs. The *title*, already a heading, is passed over, and so is range markup, such
    as a bookmark's start, which Pandoc skips too.
    """
    body = root.find(WORD + "body")
    for paragraph in [] if body is None else list(body):
        if paragraph is title or paragraph.tag in RANGE_MARKUP:
            continue
        if paragraph.tag != WORD + "p" or _ooxml.pandoc_heading(paragraph, styles.definitions):
            return
        try:
            if _ooxml.is_list_item(paragraph, styles.definitions, numbered):
                return
        except ConversionError:
            return
        if _METADATA_STYLES & set(styles.names(paragraph)):
            make_plain_paragraph(paragraph)
            continue
        if _ooxml.paragraph_text(paragraph) or has_picture(paragraph):
            return


def _is_title(paragraph: ET.Element, styles: Styles) -> bool:
    """Whether *paragraph* is in Word's Title style, or in a style based on it."""
    style = _ooxml.style_of(paragraph) or ""
    return style.casefold() == "title" or "title" in styles.names(paragraph)


def _numbered_by_its_style(paragraph: ET.Element) -> bool:
    """Whether *paragraph* sets neither its outline level nor its list numbering itself, so that
    a numbered heading's style gives it both."""
    properties = paragraph.find(WORD + "pPr")
    if properties is None:
        return True
    numbering = properties.find(WORD + "numPr")
    return properties.find(WORD + "outlineLvl") is None and (
        numbering is None or numbering.find(WORD + "numId") is None
    )


def prepare_headings(
    root: ET.Element,
    styles: Styles,
    number_of: Callable[[ET.Element], str | None],
    list_levels: dict[tuple[str, str], _ooxml.ListLevel],
    in_table: Callable[[ET.Element], bool],
    numbers: dict[ET.Element, int],
    counted: dict[ET.Element, tuple[str, ET.Element]],
    report: TransformReport,
) -> tuple[list[ET.Element], ET.Element | None]:
    """Give each heading a "heading N" style at its final level, and make the rest paragraphs.

    A heading by Word's outline level or style keeps its level, up to 6; one that shows no
    text, or only a picture, is a paragraph. A numbered heading by outline level, not by a
    heading style, stays the list item that Word numbers, unless its paragraph style gives it
    both the outline level and the numbering, as a numbered heading style does: that is a
    heading, as Word's navigation pane and tables of contents show it. A heading more than one
    level below the heading before it keeps its level too, and is reported, as markdownlint's
    MD001 would report it; headings in tables are left out of that.

    A paragraph in Word's Title style before the first heading is the only level 1 heading,
    and every other heading, in a table too, moves down one level; a level 6 one, which has no
    level left, is a paragraph. Return the headings, and the title.

    A heading keeps the numbering of the Word list that numbers it, so that Pandoc counts it
    there, as Word does. One made a paragraph goes into *counted*, with the list's numId and
    that numbering. Pandoc writes no heading's number, which is reported once, if Word shows any.
    """
    levels: dict[ET.Element, int] = {}
    title: ET.Element | None = None
    titled = False

    def numbering(paragraph: ET.Element) -> tuple[str, ET.Element] | None:
        """The numId of the Word list that numbers *paragraph*, and the numbering that keeps
        its place there."""
        if (number := number_of(paragraph)) is None:
            return None
        try:
            return number, _ooxml.heading_numbering(paragraph, styles.definitions, number)
        except ConversionError as error:
            report.skipped_error(
                "lists", error, place_of(paragraph, numbers), "; heading numbering omitted"
            )
            return None

    def make_paragraph(paragraph: ET.Element) -> None:
        if (kept := numbering(paragraph)) is not None:
            counted[paragraph] = kept
        make_plain_paragraph(paragraph)

    for paragraph in _ooxml.scoped_iter(root, WORD + "p"):
        where = place_of(paragraph, numbers)
        if not titled and _is_title(paragraph, styles) and shows_text(paragraph):
            titled = True
            if not in_table(paragraph) and all(in_table(heading) for heading in levels):
                title = paragraph
                levels[paragraph] = 1
                continue
            text = " ".join(_ooxml.paragraph_text(paragraph).split())
            report.skipped(
                "title",
                _TITLE_NOT_FIRST,
                f"Word title {text!r}: {_TITLE_NOT_FIRST}",
                section="markdown",
            )
        try:
            level = _ooxml.heading_level(paragraph, styles.definitions)
        except ConversionError as error:
            reason = (
                "Word heading levels 7-9 have no Markdown equivalent"
                if "heading level" in str(error)
                else "Word heading style could not be resolved"
            )
            report.skipped(
                "headings",
                reason + "; kept as a paragraph",
                f"{where}: {error}; kept as a paragraph",
                section="markdown" if "no Markdown equivalent" in reason else "word",
            )
            make_paragraph(paragraph)
            continue
        if level is None:
            continue
        if (
            not _ooxml.pandoc_heading(paragraph, styles.definitions)
            and not in_table(paragraph)
            and not _numbered_by_its_style(paragraph)
            and number_of(paragraph) is not None
        ):
            report.skipped("headings", _LISTED_HEADING, f"{where}: {_LISTED_HEADING}")
            continue
        if not shows_text(paragraph):
            reason = _PICTURE_HEADING if has_picture(paragraph) else _EMPTY_HEADING
            report.skipped("headings", reason, f"{where}: {reason}")
            make_paragraph(paragraph)
            continue
        levels[paragraph] = level
    body = [paragraph for paragraph in levels if paragraph is not title and not in_table(paragraph)]
    previous: int | None = None
    for paragraph in body:
        level = levels[paragraph]
        if previous is not None and level > previous + 1:
            text = " ".join(_ooxml.paragraph_text(paragraph).split())
            report.warn(
                f"headings: Word heading {text!r}, at level {level}, follows a level "
                f"{previous} heading; kept at its level",
                kind=SKIPPED_LEVEL,
            )
        previous = level
    if title is not None:
        moved = 0
        for paragraph in [paragraph for paragraph in levels if paragraph is not title]:
            if levels[paragraph] < 6:
                levels[paragraph] += 1
                moved += 1
                continue
            del levels[paragraph]
            make_paragraph(paragraph)
            text = " ".join(_ooxml.paragraph_text(paragraph).split())
            report.skipped(
                "title",
                _NO_LEVEL_LEFT,
                f"Word heading {text!r}: {_NO_LEVEL_LEFT}",
                section="markdown",
            )
        if moved:
            report.applied("title", _MOVED_DOWN, moved)
        else:
            report.applied("title")
    numbered = False
    for paragraph, level in levels.items():
        kept = numbering(paragraph)
        set_style(paragraph, styles.style("paragraph", f"heading {level}"))
        properties = paragraph.find(WORD + "pPr")
        assert properties is not None
        for name in ("outlineLvl", "numPr"):
            for node in properties.findall(WORD + name):
                properties.remove(node)
        if kept is not None:
            properties.insert(1, kept[1])
            ilvl = _ooxml.numbering_level(paragraph, styles.definitions)
            list_level = list_levels.get((kept[0], ilvl))
            numbered = numbered or (list_level is not None and list_level.numbered)
        report.applied("headings")
    if numbered:
        report.warn(f"headings: {HEADING_NUMBERS}", kind=HEADING_NUMBERS, section="markdown")
    return list(levels), title


def add_counters(
    root: ET.Element,
    counted: dict[ET.Element, tuple[str, ET.Element]],
    styles: Styles,
    marker: str,
) -> None:
    """Put a heading of *marker* before each numbered heading made a paragraph, with its
    numbering, for Pandoc to count in its Word list; the tree removes them."""
    if not counted:
        return
    parents = {child: parent for parent in root.iter() for child in parent}
    style = styles.style("paragraph", "heading 1")
    for paragraph, (_number, numbering) in counted.items():
        parent = parents.get(paragraph)
        if parent is None:
            continue
        counter = ET.Element(WORD + "p")
        properties = ET.SubElement(counter, WORD + "pPr")
        ET.SubElement(properties, WORD + "pStyle", {WORD + "val": style})
        properties.append(numbering)
        counter.append(_ooxml.word_run(marker))
        parent.insert(list(parent).index(paragraph), counter)
