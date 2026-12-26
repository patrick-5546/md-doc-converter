"""Word's fields: links, page numbers, references and check boxes."""

from __future__ import annotations

from collections import Counter
from itertools import starmap
from xml.etree import ElementTree as ET

import pytest

from md_doc_converter.converters.docx import fields as _fields
from md_doc_converter.converters.docx import ooxml as _ooxml
from tests.support.docx import (
    R,
    W,
    boundary_hyperlink_field,
    hyperlink,
    page_reference,
    paragraph,
    toc_entry,
)

# Word writes a field as runs of field characters (complex) or as one w:fldSimple (simple).
field_kinds = pytest.mark.parametrize(
    "simple", [pytest.param(False, id="complex-field"), pytest.param(True, id="simple-field")]
)


@field_kinds
def test_redundant_page_reference_is_dropped_with_its_leader(simple: bool) -> None:
    content = hyperlink("Entry ", anchor="_Entry")
    link = content.find(W + "hyperlink")
    assert link is not None
    leader = ET.SubElement(link, W + "r")
    ET.SubElement(ET.SubElement(leader, W + "rPr"), W + "webHidden")
    ET.SubElement(leader, W + "tab")
    link.extend(page_reference("_Entry", "7", simple=simple))
    link.append(_ooxml.word_run(" suffix"))

    problems, dropped = _fields.normalize_hyperlink_fields(
        content, ET.Element(_ooxml.PACKAGE_REL + "Relationships")
    )

    assert (problems, dropped) == ([], 1)
    assert _ooxml.word_text(content) == "Entry suffix"
    assert link.get(W + "anchor") == "_Entry"
    assert len(list(content.iter(W + "hyperlink"))) == 1
    assert not list(content.iter(W + "tab"))
    assert not list(content.iter(W + "fldChar"))
    assert not list(content.iter(W + "fldSimple"))
    assert not list(content.iter(W + "instrText"))


def test_page_leader_trimming_keeps_the_entry_number_tab() -> None:
    content = toc_entry("_Toc1", "1", "Introduction", "3", begin=True, end=True)
    link = content.find(W + "hyperlink")
    assert link is not None

    _problems, dropped = _fields.normalize_hyperlink_fields(
        content, ET.Element(_ooxml.PACKAGE_REL + "Relationships")
    )

    assert dropped == 1
    assert [node.tag for run in link for node in run if node.tag != W + "rPr"] == [
        W + "t",
        W + "tab",
        W + "t",
    ]
    assert _ooxml.word_text(link) == "1Introduction"
    assert [node.get(W + "fldCharType") for node in content.iter(W + "fldChar")] == [
        "begin",
        "separate",
        "end",
    ]


@field_kinds
@pytest.mark.parametrize(
    "external", [pytest.param(False, id="other-anchor"), pytest.param(True, id="external-link")]
)
def test_different_or_external_page_reference_is_not_flattened(
    simple: bool, external: bool
) -> None:
    content = hyperlink(
        "Entry ",
        anchor="_Entry" if external else "_Other",
        relation="outside" if external else None,
    )
    link = content.find(W + "hyperlink")
    assert link is not None
    link.extend(page_reference("_Entry", simple=simple))
    relationships = ET.Element(_ooxml.PACKAGE_REL + "Relationships")
    ET.SubElement(
        relationships,
        _ooxml.PACKAGE_REL + "Relationship",
        {"Id": "outside", "Target": "https://example.test/doc#_Entry"},
    )

    _fields.normalize_hyperlink_fields(content, relationships)

    assert list(content.iter(W + ("fldSimple" if simple else "instrText")))
    assert _ooxml.word_text(content) == "Entry 1"


def test_local_relationship_page_reference_keeps_the_outer_relationship() -> None:
    content = hyperlink("Entry ", relation="local")
    link = content.find(W + "hyperlink")
    assert link is not None
    link.extend(page_reference("_Entry"))
    relationships = ET.Element(_ooxml.PACKAGE_REL + "Relationships")
    ET.SubElement(
        relationships,
        _ooxml.PACKAGE_REL + "Relationship",
        {"Id": "local", "Target": "#_Entry"},
    )

    _fields.normalize_hyperlink_fields(content, relationships)

    assert link.get(R + "id") == "local"
    assert not list(content.iter(W + "fldChar"))
    assert _ooxml.word_text(content) == "Entry"


def test_standalone_page_reference_is_not_removed() -> None:
    content = ET.Element(W + "p")
    content.extend(page_reference("_Entry"))

    _fields.normalize_hyperlink_fields(content, ET.Element(_ooxml.PACKAGE_REL + "Relationships"))

    assert list(content.iter(W + "instrText"))
    assert _ooxml.word_text(content) == "1"


def test_boundary_runs_preserve_text_formatting_and_nontext_children() -> None:
    content = boundary_hyperlink_field()
    first, last = content[0], content[-1]
    for run, tag, identifier in ((first, "b", "00000001"), (last, "i", "00000002")):
        run.set(W + "rsidR", identifier)
        properties = ET.Element(W + "rPr")
        ET.SubElement(properties, W + tag)
        run.insert(0, properties)
    first.insert(2, ET.Element(W + "tab"))
    last.insert(2, ET.Element(W + "br", {W + "type": "textWrapping"}))
    relationships = ET.Element(_ooxml.PACKAGE_REL + "Relationships")

    _fields.normalize_hyperlink_fields(content, relationships)

    assert _ooxml.word_text(content) == "Before Cached label After"
    assert len(content.findall(W + "hyperlink")) == 1
    assert not list(content.iter(W + "fldChar"))
    assert not list(content.iter(W + "instrText"))
    assert [
        child.tag for run in content.findall(W + "r") for child in run if child.tag != W + "rPr"
    ] == [W + "t", W + "tab", W + "br", W + "t"]
    for run in content.findall(W + "r"):
        identifier = run.get(W + "rsidR")
        expected = "b" if identifier == "00000001" else "i"
        assert identifier in {"00000001", "00000002"}
        assert run.find(f"./{W}rPr/{W}{expected}") is not None
    assert relationships[0].get("Target") == "https://example.test/plain"


def test_single_run_field_preserves_prefix_suffix_and_cached_content() -> None:
    content = boundary_hyperlink_field()
    combined = ET.Element(W + "r", {W + "rsidR": "12345678"})
    ET.SubElement(ET.SubElement(combined, W + "rPr"), W + "b")
    for run in list(content):
        combined.extend(list(run))
        content.remove(run)
    content.append(combined)

    _fields.normalize_hyperlink_fields(content, ET.Element(_ooxml.PACKAGE_REL + "Relationships"))

    assert _ooxml.word_text(content) == "Before Cached label After"
    link = content.find(W + "hyperlink")
    assert link is not None
    assert _ooxml.word_text(link) == "Cached label"
    for run in content.iter(W + "r"):
        assert run.get(W + "rsidR") == "12345678"
        assert run.find(f"./{W}rPr/{W}b") is not None


def test_adjacent_fields_share_a_run_without_losing_intervening_text() -> None:
    content = ET.Element(W + "p")
    combined = ET.SubElement(content, W + "r")
    for index in range(2):
        field = boundary_hyperlink_field()
        for run in field:
            for node in run:
                if node.tag == W + "instrText":
                    node.text = f' HYPERLINK "https://example.test/{index}" '
                combined.append(node)
    relationships = ET.Element(_ooxml.PACKAGE_REL + "Relationships")

    _fields.normalize_hyperlink_fields(content, relationships)

    assert _ooxml.word_text(content) == "Before Cached label After" * 2
    assert [_ooxml.word_text(link) for link in content.findall(W + "hyperlink")] == [
        "Cached label",
        "Cached label",
    ]
    assert [relation.get("Target") for relation in relationships] == [
        "https://example.test/0",
        "https://example.test/1",
    ]


def test_unrelated_field_retains_its_run_children() -> None:
    content = boundary_hyperlink_field()
    instruction = content.find(f".//{W}instrText")
    assert instruction is not None
    instruction.text = " DATE "
    before = [ET.tostring(node) for run in content for node in run]
    relationships = ET.Element(_ooxml.PACKAGE_REL + "Relationships")

    _fields.normalize_hyperlink_fields(content, relationships)

    assert [ET.tostring(node) for run in content for node in run] == before
    assert not list(relationships)


@field_kinds
def test_hyperlinked_references_to_missing_bookmarks_keep_their_cached_text(simple: bool) -> None:
    content = ET.Element(W + "p")
    content.extend(page_reference("_Missing", "3", simple=simple))
    content.extend(page_reference("_Known", "4", simple=simple))
    unlinked = ET.SubElement(content, W + "fldSimple", {W + "instr": " REF _Gone "})
    unlinked.append(_ooxml.word_run("5"))

    missing = _fields.unlink_missing_references(content, {"_Known"})

    assert missing == ["_Missing"]
    assert _ooxml.word_text(content) == "345"
    instructions = [
        *(node.text or "" for node in content.iter(W + "instrText")),
        *(node.get(W + "instr", "") for node in content.iter(W + "fldSimple")),
    ]
    assert len(instructions) == 2
    assert not [text for text in instructions if "_Missing" in text]


@pytest.mark.parametrize(
    "instruction",
    [
        pytest.param(" REF _Gone \\h ", id="ref"),
        pytest.param(" NOTEREF _Gone \\f \\h ", id="noteref"),
        pytest.param(' ref "_Gone" \\h ', id="quoted-lowercase-ref"),
    ],
)
def test_reference_kinds_and_nested_simple_fields(instruction: str) -> None:
    content = ET.Element(W + "p")
    outer = ET.SubElement(content, W + "fldSimple", {W + "instr": " REF _Gone \\h "})
    inner = ET.SubElement(outer, W + "fldSimple", {W + "instr": instruction})
    inner.append(_ooxml.word_run("Table 1"))

    assert _fields.unlink_missing_references(content, set()) == ["_Gone", "_Gone"]
    assert not list(content.iter(W + "fldSimple"))
    assert _ooxml.word_text(content) == "Table 1"


def test_simple_fields_become_the_equivalent_complex_fields() -> None:
    content = paragraph("Table ")
    outer = ET.SubElement(content, W + "fldSimple", {W + "instr": " SEQ Table \\s 1 "})
    ET.SubElement(outer, W + "fldData").text = "AAAA"
    inner = ET.SubElement(outer, W + "fldSimple", {W + "instr": " STYLEREF 1 \\s "})
    inner.append(_ooxml.word_run("2"))
    outer.append(_ooxml.word_run("-1"))
    content.append(_ooxml.word_run(": Registers"))

    assert _fields.expand_simple_fields(content) == 2

    assert not list(content.iter(W + "fldSimple"))
    assert _ooxml.word_text(content) == "Table 2-1: Registers"
    labels: list[str] = []
    for run in content:
        marker = run.find(W + "fldChar")
        code = run.find(W + "instrText")
        if marker is not None:
            labels.append(marker.get(W + "fldCharType", ""))
        elif code is not None:
            assert code.get(_ooxml.XML_SPACE) == "preserve"
            labels.append(f"code:{code.text}")
        else:
            labels.append(_ooxml.word_text(run))
    assert labels == [
        "Table ",
        "begin",
        "code: SEQ Table \\s 1 ",
        "separate",
        "begin",
        "code: STYLEREF 1 \\s ",
        "separate",
        "2",
        "end",
        "-1",
        "end",
        ": Registers",
    ]
    data = content.find(f"{W}r/{W}fldChar/{W}fldData")
    assert data is not None
    assert data.text == "AAAA"


def test_content_without_simple_fields_is_unchanged() -> None:
    content = paragraph("Plain")
    content.extend(page_reference("_Known", "4"))
    before = ET.tostring(content)

    assert _fields.expand_simple_fields(content) == 0
    assert ET.tostring(content) == before


_FIELD_MARKS = {"{": "begin", "|": "separate", "}": "end"}


def _line(*parts: str) -> ET.Element:
    """A paragraph of one-child runs: "{", "|", "}" are field characters; "@..." instructions."""
    result = ET.Element(W + "p")
    for part in parts:
        run = ET.SubElement(result, W + "r")
        if part in _FIELD_MARKS:
            ET.SubElement(run, W + "fldChar", {W + "fldCharType": _FIELD_MARKS[part]})
        elif part.startswith("@"):
            ET.SubElement(run, W + "instrText").text = part[1:]
        else:
            ET.SubElement(run, W + "t").text = part
    return result


def _parts(paragraph: ET.Element) -> list[str]:
    """The paragraph in _line notation."""
    kinds = {kind: mark for mark, kind in _FIELD_MARKS.items()}
    result: list[str] = []
    for run in paragraph:
        for child in run:
            if child.tag == W + "fldChar":
                result.append(kinds[child.get(W + "fldCharType", "")])
            elif child.tag == W + "instrText":
                result.append("@" + (child.text or ""))
            elif child.tag == W + "t":
                result.append(child.text or "")
    return result


def test_fields_pandoc_cannot_close_are_reduced_to_their_text() -> None:
    lines = [
        ("A ", "{", "|", "x", "}"),
        ("{", "@ IF ", "{", "@ REF _a ", "|", "1", "}", '@ = 1 "y" ', "|", "y", "}"),
        ("B", "}", "|"),
        ("{", '@ TOC \\o "1-3" ', "|", "Entry"),
        ("Entry 2",),
        ("}",),
        ("{", '@ HYPERLINK "https://example.test" ', "|", "Site"),
        ("Site 2", "}"),
        ("C ", "{", "@ PAGEREF _a ", "|", "3"),
    ]
    body = ET.Element(W + "body")
    body.extend(starmap(_line, lines))

    counts, kept = _fields.repair_fields(body)

    assert counts == Counter(
        {
            "field(s) unwrapped": 2,
            "field result(s) that Word does not show removed": 1,
            "stray field mark(s) removed": 2,
            "field(s) in an instruction removed": 1,
        }
    )
    assert kept == []
    assert [_parts(line) for line in body] == [
        ["A "],
        ["{", "@ IF ", '@ = 1 "y" ', "|", "y", "}"],
        ["B"],
        ["Entry"],
        ["Entry 2"],
        [],
        ["{", '@ HYPERLINK "https://example.test" ', "|", "Site"],
        ["Site 2", "}"],
        ["C ", "3"],
    ]
    assert not [run for line in body for run in line if not len(run)]


def test_well_formed_and_deleted_fields_are_unchanged() -> None:
    content = _line("Table ", "{", "@ SEQ Table ", "|", "{", "@ STYLEREF 1 ", "|", "2", "}")
    content.extend(_line("-1", "}", ": Registers", "{", "@ PAGE ", "}"))
    content.extend(page_reference("_Known", "4"))
    ET.SubElement(content, W + "del").extend(_line("}", "|"))
    alternative = ET.SubElement(content, _ooxml.MC + "AlternateContent")
    ET.SubElement(alternative, _ooxml.MC + "Choice").extend(_line("{"))
    ET.SubElement(alternative, _ooxml.MC + "Fallback").extend(_line("Fallback"))
    before = ET.tostring(content)

    assert _fields.repair_fields(content) == (Counter(), [])
    assert ET.tostring(content) == before


def test_word_shows_nothing_of_a_field_whose_code_names_no_field() -> None:
    # An empty code, spaces, only a switch, or only a field; a QUOTE field in the result goes
    # with it. A field whose result spans paragraphs is unwrapped, and listed.
    lines = [
        ("A ", "{", "|", "x", "}", " A"),
        ("B ", "{", "@   ", "|", "x", "}", " B"),
        ("C ", "{", "@ \\* MERGEFORMAT ", "|", "x", "}", " C"),
        ("D ", "{", "{", '@ QUOTE "w" ', "|", "w", "}", "|", "x", "}", " D"),
        ("E ", "{", "|", "{", '@ QUOTE "x" ', "|", "x", "}", "}", " E"),
        ("F ", "{", "|", "x"),
        ("y", "}", " F"),
    ]
    body = ET.Element(W + "body")
    body.extend(starmap(_line, lines))

    counts, kept = _fields.repair_fields(body)

    assert counts == Counter(
        {
            "field result(s) that Word does not show removed": 5,
            "field(s) in an instruction removed": 1,
            "field(s) unwrapped": 1,
        }
    )
    assert kept == [body[5]]
    assert [_parts(line) for line in body] == [
        ["A ", " A"],
        ["B ", " B"],
        ["C ", " C"],
        ["D ", " D"],
        ["E ", " E"],
        ["F ", "x"],
        ["y", " F"],
    ]
    assert not [run for line in body for run in line if not len(run)]


def test_a_hidden_field_result_goes_but_its_bookmarks_stay() -> None:
    line = _line("A ", "{")
    # The separator shares a run with the result, which holds a picture and a link.
    shared = ET.SubElement(line, W + "r")
    ET.SubElement(shared, W + "fldChar", {W + "fldCharType": "separate"})
    ET.SubElement(shared, W + "t").text = "x"
    ET.SubElement(line, W + "bookmarkStart", {W + "id": "1", W + "name": "_Kept"})
    ET.SubElement(ET.SubElement(line, W + "r"), W + "pict")
    link = ET.SubElement(line, W + "hyperlink", {W + "anchor": "_Elsewhere"})
    link.append(_ooxml.word_run("y"))
    link.append(ET.Element(W + "bookmarkEnd", {W + "id": "1"}))
    line.extend(list(_line("}", " B")))
    body = ET.Element(W + "body")
    body.append(line)

    assert _fields.repair_fields(body) == (
        Counter({"field result(s) that Word does not show removed": 1}),
        [],
    )
    assert [child.tag for child in line] == [
        W + "r",
        W + "bookmarkStart",
        W + "bookmarkEnd",
        W + "r",
    ]
    assert _parts(line) == ["A ", " B"]


def test_hidden_results_that_stay_are_listed_when_they_show_something() -> None:
    # Taking out a result across paragraphs would join them, and one that a hyperlink splits
    # stays too; an empty result across paragraphs is not listed.
    empty = [_line("A ", "{", "|"), _line("}", " A")]
    linked = _line("B ", "{")
    link = ET.SubElement(linked, W + "hyperlink", {W + "anchor": "_Elsewhere"})
    link.extend(list(_line("|", "x")))
    linked.extend(list(_line("}", " B")))
    body = ET.Element(W + "body")
    body.extend([*empty, linked])

    counts, kept = _fields.repair_fields(body)

    assert counts == Counter({"field(s) unwrapped": 2})
    assert kept == [linked]
    assert [_parts(line) for line in empty] == [["A "], [" A"]]
    assert [node.text for node in linked.iter(W + "t")] == ["B ", "x", " B"]
    assert not list(body.iter(W + "fldChar"))
