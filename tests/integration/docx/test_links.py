"""Links, bookmarks and the targets they lead to."""

from __future__ import annotations

import copy
import ntpath
import os
import subprocess
import sys
from pathlib import Path
from unittest import mock
from xml.etree import ElementTree as ET

import pytest

from md_doc_converter.converters.docx import diagnostics as _diagnostics
from md_doc_converter.converters.docx import ooxml as _ooxml
from md_doc_converter.converters.docx import pipeline as _pipeline
from md_doc_converter.converters.docx import publication as _publication
from md_doc_converter.converters.docx import reference as _reference
from md_doc_converter.converters.docx import validation as _validation
from md_doc_converter.markdown.file_paths import url_path
from tests.support.converter import Converter
from tests.support.docx import (
    PNG,
    SVG,
    R,
    W,
    bookmark,
    cell,
    field,
    formatted,
    hyperlink,
    image,
    page_reference,
    paragraph,
    paragraph_of,
    row,
    table,
    write_docx,
)

COMMAND = [sys.executable, "-m", "md_doc_converter", "docx-to-md"]


def test_bare_web_and_e_mail_addresses_become_autolinks(convert: Converter) -> None:
    result, report, _warnings = convert.reported(
        [
            paragraph("Owner: Jane <jane@example.com>; see https://example.com/spec."),
            hyperlink("https://linked.example", relation="site"),
            table(
                row(cell("Page"), header=True),
                row(cell("https://cell.example/p")),
                # As Outlook writes a name and address, which the final check accepts.
                row(cell("Reviewer <reviewer@cell.example>")),
                columns=1,
            ),
        ],
        relations=(("site", "hyperlink", "https://linked.example", "External"),),
    )
    # The outer brackets are those typed in Word, which shows them.
    assert "Owner: Jane <<jane@example.com>>; see <https://example.com/spec>." in result
    assert "<https://linked.example>" in result
    assert "| <https://cell.example/p> |" in result
    assert "| Reviewer <<reviewer@cell.example>> |" in result
    assert "  links: applied (1, 4 bare web or e-mail address(es) linked)" in report.summary()
    assert report.status("checks") == "applied"


def test_emphasis_on_an_address_that_touches_a_letter_is_written_as_html(
    convert: Converter,
) -> None:
    address = formatted(_ooxml.word_run("me@example.com"), "b")
    result, _stats = convert(
        [
            paragraph_of(_ooxml.word_run("ask"), address, _ooxml.word_run("now")),
            paragraph_of(_ooxml.word_run("ask "), copy.deepcopy(address), _ooxml.word_run(" now")),
        ]
    )
    assert result == "ask<strong><me@example.com></strong>now\n\nask **<me@example.com>** now\n"


def test_bookmark_and_parenthesized_identity(convert: Converter) -> None:
    result, stats = convert(
        [
            bookmark("_Ref_(detail)", "Destination.", "Heading3"),
            hyperlink("See it", anchor="_Ref_(detail)"),
        ]
    )
    assert "<a " not in result
    assert "[See it](#destination)" in result
    assert "### Destination.\n" in result
    assert stats["bookmarks"] == 1


def test_bookmark_matching_its_heading_id_needs_no_html_workaround(
    convert: Converter, pandoc: str
) -> None:
    result, _stats = convert(
        [
            bookmark("title", "Title", "Heading1"),
            hyperlink("Go", anchor="title"),
        ]
    )
    parsed = _validation.collect_references(_reference.pandoc_html(result, pandoc))
    assert parsed.anchors.count("title") == 1
    assert "# Title" in result
    assert "[Go](#title)" in result
    assert "<h1" not in result
    assert "<a " not in result


def test_word_bookmark_wins_over_a_different_heading_id(convert: Converter, pandoc: str) -> None:
    result, _stats = convert(
        [
            paragraph("Title", "Heading1"),
            hyperlink("Real destination", anchor="title"),
            bookmark("title", "Actual target", "Heading1"),
        ]
    )
    assert "[Real destination](#actual-target)" in result
    assert "<a " not in result
    assert _validation.collect_references(_reference.pandoc_html(result, pandoc)).anchors == [
        "title",
        "actual-target",
    ]


def test_missing_word_bookmark_is_not_replaced_by_matching_heading_slug(convert: Converter) -> None:
    result, report, warnings = convert.reported(
        [
            paragraph("Title", "Heading1"),
            hyperlink("Missing real bookmark", anchor="title"),
        ]
    )
    assert "Missing real bookmark" in result
    assert "](#title)" not in result
    assert report.status("links") == "not applied"
    assert "link to missing Word bookmark 'title'; kept as plain text" in warnings


def test_unicode_bookmark_and_output_name(convert: Converter, tmp_path: Path, pandoc: str) -> None:
    output = tmp_path / "R\u00e9sum\u00e9.v2.md"
    result, _stats = convert(
        [
            bookmark("_R\u00e9sum\u00e9", "R\u00e9sum\u00e9. 1", "Heading3"),
            hyperlink("Go", anchor="_R\u00e9sum\u00e9"),
            image(),
        ],
        output=output,
        relations=(("image", "image", "media/image.png", "Internal"),),
        media={"image.png": PNG},
    )
    assert "<a " not in result
    assert "#r%C3%A9sum%C3%A9-1" in result
    assert (
        "résumé-1" in _validation.collect_references(_reference.pandoc_html(result, pandoc)).anchors
    )
    assert (tmp_path / ".images" / "Résumé.v2" / "image.png").is_file()


def test_bookmark_in_table_and_table_link(convert: Converter) -> None:
    result, _stats = convert(
        [
            bookmark("_Top", "Title.", "Heading1"),
            table(
                row(cell("Header"), header=True),
                row(cell(bookmark("_Cell", "Target"), hyperlink("Back", anchor="_Top"))),
                columns=1,
            ),
            hyperlink("Cell", anchor="_Cell"),
        ]
    )
    assert "<a " not in result
    assert "<table" not in result
    assert "| Header |" in result
    assert "[Cell](#title)" in result
    assert "[Back](#title)" in result


def test_complex_table_bookmarks_use_section_links_without_anchor_wrappers(
    convert: Converter,
) -> None:
    result, _stats = convert(
        [
            paragraph("1. Overview", "Heading1"),
            table(
                row(cell(bookmark("_Cell", "Merged target"), colspan=2)),
                row(cell(hyperlink("Return", anchor="_Cell")), cell("Data")),
            ),
            hyperlink("Go to table", anchor="_Cell"),
        ]
    )
    assert "<table" in result
    assert 'href="#1-overview"' in result
    assert "[Go to table](#1-overview)" in result
    assert 'id="_Cell"' not in result
    assert 'name="_Cell"' not in result
    assert "<span" not in result


def test_preamble_bookmark_targets_document_top(convert: Converter, tmp_path: Path) -> None:
    result, _stats = convert(
        [
            bookmark("_Before", "Opening text"),
            hyperlink("Opening", anchor="_Before"),
            paragraph("Body", "Heading1"),
            hyperlink("Top", anchor="_Before"),
        ],
        output=tmp_path / "guide.md",
    )
    assert "[Opening](#)" in result
    assert "<a " not in result
    assert "[Top](#)" in result
    assert result.startswith("Opening text")


def test_only_referenced_nonheading_bookmarks_report_retargeting(
    source: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_docx(
        source,
        [
            bookmark("_Before", "Preamble"),
            bookmark("_Exact", "1. Overview", "Heading1"),
            bookmark("_Body", "Body target"),
            bookmark("_Unused", "No incoming links"),
            hyperlink("Preamble", anchor="_Before"),
            hyperlink("Section", anchor="_Exact"),
            hyperlink("Body", anchor="_Body"),
        ],
    )
    _pipeline.convert_docx(source)
    warnings = capsys.readouterr().err
    assert "'_Before' now links to the document top" in warnings
    assert "'_Body' now links to its containing section #1-overview" in warnings
    assert "_Unused" not in warnings
    assert "_Exact" not in warnings
    # A heading's bookmark leads to the heading, others to their section or the document top.
    result = source.with_suffix(".md").read_text(encoding="utf-8")
    assert "[Section](#1-overview)" in result
    assert "[Body](#1-overview)" in result
    assert "[Preamble](#)" in result


def test_links_to_repeated_headings_use_their_final_ids(convert: Converter, tmp_path: Path) -> None:
    result, _stats = convert(
        [
            paragraph("First", "Heading1"),
            bookmark("_One", "2. Same & Detail", "Heading2"),
            hyperlink("Second target", anchor="_Two"),
            paragraph("Second", "Heading1"),
            bookmark("_Two", "2. Same & Detail", "Heading2"),
            hyperlink("First target", anchor="_One"),
        ],
        output=tmp_path / "guide.md",
    )
    assert "[Second target](#2-same--detail-1)" in result
    assert "[First target](#2-same--detail)" in result


def test_links_tell_a_numbered_heading_from_a_repeated_one_as_github_does(
    convert: Converter,
) -> None:
    # GitHub's ID for the second heading is the one that the third would have alone.
    titles = ["Step", "Step", "Step 1", "Step"]
    result, _report, warnings = convert.reported(
        [
            *(bookmark(f"_{index}", title, "Heading1") for index, title in enumerate(titles)),
            *(hyperlink(f"To {index}", anchor=f"_{index}") for index in range(len(titles))),
        ]
    )
    assert "[To 0](#step)\n\n[To 1](#step-1)\n\n[To 2](#step-1-1)\n\n[To 3](#step-2)" in result
    assert "Duplicate anchors" not in warnings


def test_links_that_only_work_on_github_are_not_reported_without_a_target(
    convert: Converter,
) -> None:
    # Pandoc escapes the last character of rst_n_, which the finished Markdown has as typed.
    titles = ["1. Overview", "2. Clocks & resets", "3. Limits", "4. To do: tests", "rst_n_", "End"]
    result, report, warnings = convert.reported(
        [
            *(hyperlink(title, anchor=f"_Toc{index}") for index, title in enumerate(titles)),
            *(bookmark(f"_Toc{index}", title, "Heading1") for index, title in enumerate(titles)),
        ]
    )
    assert "[2. Clocks & resets](#2-clocks--resets)\n" in result
    assert report.issues() == []
    assert "Azure DevOps" not in warnings


def test_markdown_caption_does_not_change_word_section_mapping(
    convert: Converter, pandoc: str
) -> None:
    result, _stats = convert(
        [
            bookmark("_Heading", "Heading", "Heading1"),
            table(row(cell("Header")), columns=1, caption="# Not a heading"),
            hyperlink("Actual section", anchor="_Heading"),
        ]
    )
    assert "<table" not in result
    parsed = _reference.pandoc_html(result, pandoc)
    assert _validation.collect_references(parsed).headings == [1]
    assert "# Not a heading" in "".join(parsed.itertext())
    assert "[Actual section](#heading)" in result


def test_link_to_missing_bookmark_is_kept_as_text_and_summarized(
    convert: Converter, tmp_path: Path
) -> None:
    output = tmp_path / "output.md"
    output.write_text("old", encoding="utf-8")
    result, report, _warnings = convert.reported(
        [hyperlink("Missing", anchor="_Missing")], output=output
    )
    assert result == "Missing\n"
    summary = report.summary()
    assert summary[0] == "docx-to-md: transforms"
    assert "  links: not applied (1)" in summary
    assert "    not applied (1): link to a missing Word bookmark; kept as plain text" in summary
    assert "  checks: passed" in summary
    assert "_Missing" not in "\n".join(summary)


def test_cross_references_to_missing_bookmarks_are_kept_as_text(convert: Converter) -> None:
    def reference(anchor: str, value: str, *, simple: bool = False) -> ET.Element:
        result = paragraph("See ")
        result.extend(page_reference(anchor, value, simple=simple))
        return result

    result, report, warnings = convert.reported(
        [
            bookmark("_Target", "Target", "Heading1"),
            table(
                row(cell(reference("_Missing", "3")), cell(reference("_Target", "4"))),
                row(cell(reference("_Gone", "5", simple=True)), cell("Plain")),
            ),
            reference("_Missing", "6"),
        ]
    )
    # A page number stays text, whether its bookmark exists or not.
    assert "| See 3 | See 4 |" in result
    assert "| See 5 | Plain |" in result
    assert "See 6" in result
    assert dict(report.records["links"].skipped) == {
        "link to a missing Word bookmark; kept as plain text": 3
    }
    assert "links: cross-reference to missing Word bookmark '_Gone'; kept as plain text" in warnings
    assert report.status("checks") == "applied"


def test_nested_empty_and_targetless_hyperlinks(convert: Converter) -> None:
    nested = hyperlink("Outer ", relation="outer")
    outer = nested.find(W + "hyperlink")
    assert outer is not None
    ET.SubElement(outer, W + "hyperlink", {R + "id": "inner"}).append(_ooxml.word_run("Inner"))
    result, report, warnings = convert.reported(
        [nested, hyperlink(" ", relation="outer"), hyperlink("Plain")],
        relations=(
            ("outer", "hyperlink", "https://example.test/outer", "External"),
            ("inner", "hyperlink", "https://example.test/inner", "External"),
        ),
    )
    assert result == "[Outer Inner](https://example.test/outer)\n\nPlain\n"
    summary = report.summary()
    assert "  links: partial (1 applied, 1 not applied)" in summary
    assert (
        "    not applied (1): Word hyperlink nested in another hyperlink; "
        "its text stays in the outer link" in summary
    )
    assert warnings.count("links:") == 1


def test_screen_tips_become_link_titles_and_double_strikethrough_is_struck(
    convert: Converter,
) -> None:
    tipped = hyperlink("Spec site", relation="site")
    link = tipped.find(W + "hyperlink")
    assert link is not None
    link.set(W + "tooltip", 'Opens the "specification" &amp; &#0;')
    struck = paragraph_of(
        formatted(_ooxml.word_run("double"), "dstrike"),
        _ooxml.word_run(" and "),
        formatted(_ooxml.word_run("single"), "strike"),
    )
    result, _report, _warnings = convert.reported(
        [tipped, struck],
        relations=(("site", "hyperlink", "https://example.test/spec", "External"),),
    )
    assert (
        result == "[Spec site](https://example.test/spec "
        '"Opens the \\"specification\\" &amp;amp; &amp;#0;")\n\n'
        "~~double~~ and ~~single~~\n"
    )


def test_pipes_in_the_link_title_or_address_in_a_table_cell_are_escaped(
    convert: Converter,
) -> None:
    tipped = hyperlink("Spec", relation="site")
    link = tipped.find(W + "hyperlink")
    assert link is not None
    link.set(W + "tooltip", "Read | write")
    result, _stats = convert(
        [
            table(
                row(cell("Name"), cell("Link"), cell("Note")),
                row(cell("a"), cell(tipped), cell("x")),
                row(cell("b"), cell("See https://example.test/q?fields=a|b now"), cell("y")),
                columns=3,
            )
        ],
        relations=(("site", "hyperlink", "https://example.test/spec", "External"),),
    )
    assert result == (
        "| Name | Link | Note |\n| --- | --- | --- |\n"
        '| a | [Spec](https://example.test/spec "Read \\| write") | x |\n'
        "| b | See [https://example.test/q?fields=a\\|b](https://example.test/q?fields=a%7Cb) "
        "now | y |\n"
    )


def test_backslashes_in_a_screen_tip_in_a_table_cell_stay(convert: Converter, pandoc: str) -> None:
    tip = "C:\\_new\\a\\|b\\"
    tipped = hyperlink("Folder", relation="site")
    link = tipped.find(W + "hyperlink")
    assert link is not None
    link.set(W + "tooltip", tip)
    result, _stats = convert(
        [table(row(cell("Header"), header=True), row(cell(tipped)), columns=1)],
        relations=(("site", "hyperlink", "https://example.test/spec", "External"),),
    )
    assert result == (
        "| Header |\n| --- |\n"
        '| [Folder](https://example.test/spec "C:\\\\_new\\\\a\\\\\\|b\\\\") |\n'
    )
    shown = _reference.pandoc_html(result, pandoc).find(".//td/a")
    assert shown is not None
    assert (shown.text, shown.get("title")) == ("Folder", tip)


def test_an_empty_hyperlink_relationship_does_not_link_to_document_top(convert: Converter) -> None:
    empty = hyperlink("Read ", relation="empty")
    empty[0].append(formatted(_ooxml.word_run("this"), "b"))
    result, report, _warnings = convert.reported(
        [
            bookmark("_Start", "Start", "Heading1"),
            empty,
            hyperlink("Bookmark", anchor="_Start", relation="empty"),
            hyperlink("Document", relation="self"),
        ],
        relations=(
            ("empty", "hyperlink", "", "External"),
            ("self", "hyperlink", convert.source.name, "External"),
        ),
    )
    assert result == "# Start\n\nRead **this**\n\n[Bookmark](#start)\n\n[Document](#)\n"
    assert not report.records["links"].skipped


def test_hyperlink_with_a_missing_relationship_still_converts(convert: Converter) -> None:
    result, report, warnings = convert.reported(
        [paragraph("Before"), hyperlink("Dangling", relation="gone")]
    )
    assert result == "Before\n\nDangling\n"
    assert dict(report.records["links"].skipped) == {
        "Word hyperlink relationship is missing; its target is dropped": 1
    }
    assert "links: Word hyperlink relationship 'gone' is missing; its target is dropped" in warnings


def test_a_note_reference_in_a_hyperlink_follows_the_link(convert: Converter) -> None:
    content = hyperlink("Label", relation="site")
    link = content.find(W + "hyperlink")
    assert link is not None
    ET.SubElement(ET.SubElement(link, W + "r"), W + "footnoteReference", {W + "id": "1"})
    notes = (
        f'<w:footnotes xmlns:w="{W[1:-1]}"><w:footnote w:id="1"><w:p><w:r>'
        "<w:t>Note</w:t></w:r></w:p></w:footnote></w:footnotes>"
    )
    result, report, _warnings = convert.reported(
        [content],
        relations=(
            ("site", "hyperlink", "https://example.test/a", "External"),
            ("notes", "footnotes", "footnotes.xml", "Internal"),
        ),
        extras={"word/footnotes.xml": notes.encode()},
    )
    # Markdown cannot hold a footnote reference in link text.
    assert result == "[Label](https://example.test/a)[^1]\n\n[^1]: Note\n"
    assert report.status("links") == "applied"
    assert report.status("checks") == "applied"


def test_bookmark_on_an_empty_heading_goes_to_the_heading_after_it(convert: Converter) -> None:
    # Enter at the start of a heading leaves its table-of-contents bookmark in the
    # empty heading above it.
    result, report, _warnings = convert.reported(
        [
            hyperlink("2.1 Interfaces", anchor="_Toc1"),
            hyperlink("Notes", anchor="_Ref2"),
            paragraph("Design", "Heading1"),
            paragraph("Text"),
            bookmark("_Toc1", "", "Heading2"),
            paragraph("", "Heading3"),
            paragraph("Interfaces", "Heading2"),
            paragraph("Ports"),
            bookmark("_Ref2", "", "Heading2"),
            paragraph("A note under Interfaces"),
        ]
    )
    assert (
        result == "[2.1 Interfaces](#interfaces)\n\n[Notes](#interfaces)\n\n# Design\n\nText\n\n"
        "## Interfaces\n\nPorts\n\nA note under Interfaces\n"
    )
    assert "    not applied (3): Word heading has no text; omitted" in report.summary()
    assert report.status("checks") == "applied"
    assert not report.records["checks"].skipped


def test_bookmark_in_an_empty_paragraph_goes_to_the_heading_after_it(convert: Converter) -> None:
    result, report, warnings = convert.reported(
        [
            hyperlink("Figure 1: Pipe", anchor="_Toc5"),
            paragraph("Previous", "Heading1"),
            paragraph("Text"),
            bookmark("_Toc5", ""),
            paragraph("Buffers", "Heading1"),
            paragraph("Figure 1: Pipe"),
        ]
    )
    assert "[Figure 1: Pipe](#buffers)" in result
    assert report.status("checks") == "applied"
    assert "_Toc5" not in warnings


def test_unnamed_and_duplicate_bookmarks_are_reported(convert: Converter) -> None:
    result, report, _warnings = convert.reported(
        [
            bookmark("", "Unnamed target"),
            bookmark("_Twice", "First", "Heading1"),
            bookmark("_Twice", "Second", "Heading1"),
            hyperlink("Go", anchor="_Twice"),
        ]
    )
    assert "[Go](#first)" in result
    assert dict(report.records["bookmarks"].skipped) == {
        "Word bookmark has no name; dropped": 1,
        "duplicate Word bookmark name; the later one is dropped": 1,
    }


def test_urls_as_link_text_stay_one_link(convert: Converter, pandoc: str) -> None:
    # GFM's bare-URL autolinks would nest a link in the link text and break the outer one.
    url = "https://example.test/a_b_c?x=1&y=2"
    result, report, _warnings = convert.reported(
        [
            hyperlink(url, relation="site"),
            hyperlink("www.example.test/a_b", relation="www"),
            paragraph("See https://example.test/plain_path for details."),
        ],
        relations=(
            ("site", "hyperlink", url, "External"),
            ("www", "hyperlink", "https://www.example.test/a_b", "External"),
        ),
    )
    assert "[[" not in result
    # Link text and autolinks keep underscores without protected backslashes.
    assert _reference.BACKSLASH_REFERENCE not in result
    links = [
        (node.get("href"), "".join(node.itertext()))
        for node in _reference.pandoc_html(result, pandoc).iter("a")
    ]
    assert links == [
        (url, url),
        ("https://www.example.test/a_b", "www.example.test/a_b"),
        # A bare URL in prose becomes an autolink of its own.
        ("https://example.test/plain_path", "https://example.test/plain_path"),
    ]
    assert "See <https://example.test/plain_path> for details." in result
    assert report.status("checks") == "applied"
    assert not report.records["checks"].skipped


def test_source_local_hyperlink_is_rebased_and_validated(
    convert: Converter, tmp_path: Path
) -> None:
    asset = tmp_path / "Other File.txt"
    asset.write_text("retained local target", encoding="utf-8")
    output = tmp_path / "different" / "guide.md"
    result, report, warnings = convert.reported(
        [hyperlink("Local target", relation="local")],
        output=output,
        relations=(("local", "hyperlink", "Other%20File.txt", "External"),),
    )
    assert "../Other%20File.txt" in result
    assert report.status("checks") == "applied"
    assert not report.records["checks"].skipped
    assert "checks:" not in warnings


def test_absolute_local_links_on_the_same_drive_become_portable(
    convert: Converter, tmp_path: Path
) -> None:
    asset = tmp_path / "Other File.txt"
    asset.touch()
    # A field doubles each backslash of a Windows path.
    in_field = str(asset).replace("\\", r"\\")
    output = tmp_path / "different" / "guide.md"
    result, report, _warnings = convert.reported(
        [
            bookmark("_Part", "Part", "Heading1"),
            hyperlink("Input", relation="source"),
            hyperlink("Output", relation="output"),
            hyperlink("File", relation="asset"),
            hyperlink("File URL", relation="url"),
            hyperlink("Word's file URL", relation="word"),
            paragraph_of(*field(f' HYPERLINK "file:///{in_field}" ', "Field")),
        ],
        output=output,
        relations=(
            ("source", "hyperlink", url_path(str(convert.source)) + "#_Part", "External"),
            ("output", "hyperlink", url_path(str(output)) + "#_Part", "External"),
            ("asset", "hyperlink", url_path(str(asset)), "External"),
            ("url", "hyperlink", asset.as_uri(), "External"),
            # With backslashes on Windows, and four slashes on macOS.
            ("word", "hyperlink", f"file:///{asset}", "External"),
        ),
    )
    assert result == (
        "# Part\n\n[Input](#part)\n\n[Output](#part)\n\n[File](../Other%20File.txt)\n\n"
        "[File URL](../Other%20File.txt)\n\n[Word's file URL](../Other%20File.txt)\n\n"
        "[Field](../Other%20File.txt)\n"
    )
    assert not report.records["checks"].skipped


def test_a_local_hyperlink_to_another_drive_keeps_its_absolute_path(
    convert: Converter, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    asset = tmp_path / "Other File.txt"
    asset.write_text("retained local target", encoding="utf-8")
    # On Windows, os.path is ntpath, so take ntpath's relpath before replacing os.path's.
    relpath, ntpath_relpath = os.path.relpath, ntpath.relpath

    def windows_relpath(path: str, start: str = os.curdir) -> str:
        # What Windows gives for a file on another drive than the Markdown's folder.
        if Path(path).name == asset.name:
            return ntpath_relpath("D:\\docs\\Other File.txt", "C:\\wiki")
        return relpath(path, start)

    monkeypatch.setattr(os.path, "relpath", windows_relpath)
    result, report, warnings = convert.reported(
        [hyperlink("Local target", relation="local")],
        output=tmp_path / "different" / "guide.md",
        relations=(("local", "hyperlink", "Other%20File.txt", "External"),),
    )
    assert result == f"[Local target]({url_path(str(asset.resolve()))})\n"
    reason = "a local link works only on this computer"
    assert dict(report.records["checks"].skipped) == {reason: 1}
    assert report.sections[reason] == "word"
    assert warnings == (
        "docx-to-md: warning: checks: Link to an absolute path in guide.md: "
        f"{url_path(str(asset.resolve()))}\n"
    )


def test_prepared_markdown_replaces_stale_content_for_fragment_validation(
    source: Path, tmp_path: Path
) -> None:
    output = tmp_path / "guide.md"
    output.write_text("# Old content\n", encoding="utf-8")
    outside = tmp_path / "outside.md"
    outside.write_text("# Outside\n", encoding="utf-8")
    write_docx(
        source,
        [
            bookmark("_Fresh", "New", "Heading1"),
            hyperlink("Fresh", relation="fresh"),
            hyperlink("Outside", relation="outside"),
        ],
        relations=(
            ("fresh", "hyperlink", "guide.md#new", "External"),
            ("outside", "hyperlink", "outside.md#outside", "External"),
        ),
    )

    report = _diagnostics.TransformReport()
    _pipeline.convert_docx(source, output, replace_generated=True, report=report)

    result = output.read_text(encoding="utf-8")
    assert "# New" in result
    assert "[Fresh](#new)" in result
    assert "_Fresh" not in result
    assert report.status("checks") == "applied"
    assert not report.records["checks"].skipped
    assert outside.read_text(encoding="utf-8") == "# Outside\n"


def test_links_to_other_markdown_files_are_kept(source: Path, tmp_path: Path) -> None:
    folder = tmp_path / "guide"
    folder.mkdir()
    other = folder / "other.md"
    other.write_text("# Other\n", encoding="utf-8")
    write_docx(
        source,
        [hyperlink("Other", relation="other")],
        relations=(("other", "hyperlink", "guide/other.md#other", "External"),),
    )

    _pipeline.convert_docx(source, tmp_path / "guide.md")

    assert other.read_text(encoding="utf-8") == "# Other\n"
    assert "guide/other.md#other" in (tmp_path / "guide.md").read_text(encoding="utf-8")


def test_replaced_image_tree_cannot_supply_stale_link_targets(
    source: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    output = tmp_path / "guide.md"
    output.write_text("# Old root\n", encoding="utf-8")
    images = tmp_path / ".images" / "guide"
    images.mkdir(parents=True)
    old_image = images / "old.svg"
    old_image.write_bytes(SVG)
    write_docx(
        source,
        [hyperlink("Stale asset", relation="old")],
        relations=(("old", "hyperlink", ".images/guide/old.svg", "External"),),
    )
    publish = mock.Mock(wraps=_publication.publish_outputs)
    monkeypatch.setattr(_publication, "publish_outputs", publish)

    report = _diagnostics.TransformReport()
    _pipeline.convert_docx(source, output, replace_generated=True, report=report)

    publish.assert_called_once()
    assert "a linked image file is missing" in report.records["checks"].skipped
    assert "Missing linked asset in guide.md: .images/guide/old.svg" in capsys.readouterr().err
    assert not old_image.exists()


@pytest.mark.parametrize(
    ("target", "expected"),
    [
        pytest.param(
            "https://example.test/topic_(detail)",
            "https://example.test/topic_%28detail%29",
            id="parentheses",
        ),
        pytest.param(
            "https://example.test/R\u00e9sum\u00e9",
            "https://example.test/R%C3%A9sum%C3%A9",
            id="non-ascii",
        ),
        pytest.param(
            "https://example.test/a%2Fb?q=x%26y&percent=%2525",
            "https://example.test/a%2Fb?q=x%26y&percent=%2525",
            id="percent-escapes",
        ),
        pytest.param(
            "https://example.test/?q=one&copy;=two&notit=three",
            "https://example.test/?q=one&copy;=two&notit=three",
            id="entity-like-query",
        ),
        pytest.param(
            "https://example.test/?literal=&amp;value",
            "https://example.test/?literal=&amp;value",
            id="literal-entity",
        ),
        pytest.param(
            "https://[2001:db8::1]/topic_(detail)",
            "https://[2001:db8::1]/topic_%28detail%29",
            id="ipv6-host",
        ),
    ],
)
def test_external_url_escaping_survives_real_conversion_and_tables(
    target: str, expected: str, convert: Converter, pandoc: str
) -> None:
    result, _stats = convert(
        [
            hyperlink("Outside", relation="url"),
            table(
                row(cell("Link"), header=True),
                row(cell(hyperlink("Pipe", relation="url"))),
                columns=1,
            ),
            table(row(cell(hyperlink("HTML", relation="url"), colspan=2))),
        ],
        relations=(("url", "hyperlink", target, "External"),),
    )
    rendered = _validation.collect_references(_reference.pandoc_html(result, pandoc)).links
    # The same in a paragraph, a pipe table, and an HTML table.
    assert rendered == [expected] * 3


def test_pandoc_generated_docx_preserves_unicode_parenthesized_external_url(
    source: Path, tmp_path: Path, pandoc: str
) -> None:
    target = "https://example.test/R\u00e9sum\u00e9_(detail)"
    _reference.run_command(
        [pandoc, "--from=gfm+raw_html", "--to=docx", f"--output={source}"],
        "Synthetic Markdown-to-Word",
        input_text=f"# Unicode guide\n\n[External reference]({target})\n",
    )
    output = tmp_path / "generated.md"

    result = subprocess.run(
        [*COMMAND, str(source), "-o", str(output)],
        check=False,
        capture_output=True,
        text=True,
    )

    assert result.returncode == 0, result.stderr
    links = _validation.collect_references(
        _reference.pandoc_html(output.read_text(encoding="utf-8"), pandoc)
    ).links
    assert links == ["https://example.test/R%C3%A9sum%C3%A9_%28detail%29"]


def test_broken_local_hyperlink_is_kept_and_reported(convert: Converter) -> None:
    result, report, warnings = convert.reported(
        [hyperlink("Missing", relation="local")],
        relations=(("local", "hyperlink", "missing.txt", "External"),),
    )
    assert "[Missing](missing.txt)" in result
    assert "checks: Broken retained local link in Synthetic Guide.md: missing.txt" in warnings
    summary = report.summary()
    assert "  checks: 1 issue(s)" in summary
    assert "    issue (1): a local link target does not exist" in summary


def test_a_missing_local_target_keeps_its_path_wherever_the_markdown_goes(
    convert: Converter, tmp_path: Path
) -> None:
    targets = {
        # A link saved relative to a document library, which leads nowhere from a downloaded
        # copy; it climbs above every folder here.
        "Library": "../" * 40 + "Team%20Library/plans/roadmap.docx",
        # An escaped slash and dot segments are part of what Word wrote, not to be decoded or
        # resolved.
        "Escaped": "missing/a%2Fb.docx#Part%202",
        "Dotted": "./missing/../other/./notes.docx",
        "URL": "file:///C:/missing/notes.docx",
    }
    output = tmp_path / "wiki" / "pages" / "guide.md"
    result, report, _warnings = convert.reported(
        [hyperlink(label, relation=label) for label in targets],
        output=output,
        relations=tuple(
            (label, "hyperlink", target, "External") for label, target in targets.items()
        ),
    )
    for label, target in targets.items():
        assert f"[{label}]({target})" in result
    assert "    issue (4): a local link target does not exist" in report.summary()


def test_malformed_uri_is_kept_and_reported(convert: Converter) -> None:
    result, _report, warnings = convert.reported(
        [hyperlink("Broken", relation="broken")],
        relations=(("broken", "hyperlink", "https://[bad", "External"),),
    )
    assert result == "[Broken](https://[bad)\n"
    assert "Invalid retained URI" in warnings
