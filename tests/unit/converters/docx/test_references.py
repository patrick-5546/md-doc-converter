"""Pandoc round trips and link targets: encoding, entities, titles, table code spans, and links
to another computer's share."""

from __future__ import annotations

import io
import json
import ntpath
import re
import sys
import unicodedata
from pathlib import Path, PureWindowsPath
from types import SimpleNamespace
from typing import Self
from urllib.parse import unquote
from xml.etree import ElementTree as ET

import pytest
from hypothesis import example, given
from hypothesis import strategies as st

from md_doc_converter.console import Console, activated
from md_doc_converter.converters.docx import models as _models
from md_doc_converter.converters.docx import navigation as _navigation
from md_doc_converter.converters.docx import prepare as _prepare
from md_doc_converter.converters.docx import reference as _reference
from md_doc_converter.converters.docx import tables as _tables
from md_doc_converter.converters.docx import timings as _timings
from md_doc_converter.converters.docx import validation as _validation
from md_doc_converter.markdown import file_paths
from md_doc_converter.markdown.document import READER
from md_doc_converter.pandoc import JSONValue


@pytest.mark.parametrize(
    ("target", "encoded"),
    [
        pytest.param(
            "https://example.test/topic_(detail)",
            "https://example.test/topic_%28detail%29",
            id="parentheses",
        ),
        pytest.param(
            "https://example.test/R\u00e9sum\u00e9",
            "https://example.test/R%C3%A9sum%C3%A9",
            id="unicode-path",
        ),
        pytest.param(
            "https://example.test/?q=caf\u00e9#r\u00e9sum\u00e9",
            "https://example.test/?q=caf%C3%A9#r%C3%A9sum%C3%A9",
            id="unicode-query-and-fragment",
        ),
    ],
)
def test_parentheses_and_unicode_are_percent_encoded(target: str, encoded: str) -> None:
    assert _reference.encoded_uri(target) == encoded


@pytest.mark.parametrize(
    "target",
    [
        pytest.param("https://example.test/a/b?x=y=z&c=d#e", id="delimiters"),
        pytest.param("https://example.test/?q=a+b", id="plus"),
        pytest.param("https://example.test/100%25/%2F", id="percent-escapes"),
        pytest.param("https://example.test/?a=b&copy;", id="entity-text"),
        pytest.param("mailto:someone@example.test", id="e-mail"),
    ],
)
def test_encoding_keeps_delimiters_and_escapes_so_the_target_means_the_same(target: str) -> None:
    assert _reference.encoded_uri(target) == target


def test_markdown_emission_preserves_entity_shaped_query_text(pandoc: str) -> None:
    target = "https://example.test/?q=one&copy;=two&notit=three"
    link = ET.Element("a", {"href": target})
    link.text = "Query"

    rendered = _tables.table_inline(link)

    assert rendered is not None
    assert _validation.collect_references(_reference.pandoc_html(rendered, pandoc)).links == [
        target
    ]


def test_pipes_in_table_code_spans_stay_escaped_through_the_gfm_writer(pandoc: str) -> None:
    markdown = "| A | B |\n| --- | --- |\n| `a\\|b` | ``x`\\|`y`` |\n\nOutside `c|d`.\n"
    tree = _reference.markdown_ast(markdown, pandoc, "Table code test").ast
    written = _reference.run_command(
        [pandoc, "--from=json", "--to=gfm+raw_html", "--wrap=none"],
        "Table code test",
        input_text=json.dumps(_reference.protect_backslashes(tree)),
    )
    assert "`a\\|b`" in written
    assert "``x`\\|`y``" in written
    assert "Outside `c|d`." in written
    assert _reference.markdown_ast(written, pandoc, "Table code test").ast == tree


@pytest.mark.parametrize(
    "reader",
    [_reference.DOCX_READER, "markdown-implicit_figures-yaml_metadata_block+gfm_auto_identifiers"],
    ids=["docx-to-md", "md-to-html"],
)
@pytest.mark.parametrize(
    "place",
    [pytest.param("{}\n", id="paragraph"), pytest.param("| A |\n| --- |\n| {} |\n", id="cell")],
)
@pytest.mark.parametrize(
    "address", ["https://example.test/q?fields=a|b", "https://example.test/{id}"]
)
def test_an_address_that_is_no_valid_uri_is_one_link_for_each_reader(
    address: str, place: str, reader: str, pandoc: str, tmp_path: Path
) -> None:
    source = place.format(address.replace("|", "\\|"))
    markdown = _navigation.rewrite_references(source, tmp_path / "page.md", {}, pandoc)
    # GitHub links an address again inside an HTML link, which leaves the outer link empty.
    assert "<a " not in markdown
    html = _reference.run_command(
        [pandoc, f"--from={reader}", "--to=html5"], "Address test", input_text=markdown
    )
    links = list(_reference.parse_html(html).iter("a"))
    assert [(unquote(link.get("href", "")), link.text) for link in links] == [(address, address)]


def test_run_command_reports_warnings_on_the_console_after_success_unless_quiet() -> None:
    stream = io.StringIO()
    stderr = "[WARNING] Could not convert\\n  the detail\\nAnother"
    command = [
        sys.executable,
        "-c",
        f"import sys; print('out'); print('{stderr}', file=sys.stderr)",
    ]
    with activated(Console("docx-to-md", stream=stream)):
        assert _reference.run_command(command, "Probe") == "out\n"
        assert _reference.run_command(command, "Probe", quiet=True) == "out\n"
    assert stream.getvalue() == (
        "docx-to-md: warning: Probe: Could not convert the detail\n"
        "docx-to-md: warning: Probe: Another\n"
    )


@pytest.mark.parametrize(
    ("script", "reason"),
    [
        ("import sys; print('ignored'); sys.exit('broken input')", "broken input"),
        ("import sys; print('stdout reason'); sys.exit(3)", "stdout reason"),
        ("import sys; sys.exit(3)", "returned non-zero exit status 3"),
    ],
    ids=["stderr", "stdout", "status"],
)
def test_run_command_failures_name_the_step_and_the_reason(script: str, reason: str) -> None:
    with pytest.raises(_models.ConversionError, match=rf"^Probe failed: .*{re.escape(reason)}"):
        _reference.run_command([sys.executable, "-c", script], "Probe", quiet=True)


def test_run_command_names_a_missing_tool_and_does_not_count_it_as_a_run(tmp_path: Path) -> None:
    missing = tmp_path / "missing-tool"
    timings = _timings.Timings()
    with (
        _timings.timing(timings),
        pytest.raises(
            _models.ConversionError,
            match=f"^Probe requires unavailable command {re.escape(repr(str(missing)))}$",
        ),
    ):
        _reference.run_command([str(missing)], "Probe")
    assert timings.runs == {}


# Raw HTML that a Word document's Markdown keeps, with every kind of markup the parser meets.
RAW_HTML = (
    "<!DOCTYPE html><?xml-stylesheet href='style.css'?>"
    '<!-- <a href="commented.md"> -->'
    '<p>Caf&eacute; &#233;&#xE9; <a id="top" href="guide.md#intro">Go</a>'
    '<img src=pic.png alt="Figure" /><br/><span/>'
    '<code><a href="literal.md">kept</a></code>'
    '<video poster="poster.png" src="clip.mp4"></video><object data="drawing.svg"></object></p>'
)


def test_rewriting_raw_html_changes_only_its_url_attributes() -> None:
    def parent(target: str) -> str:
        return f"../{target}"

    assert _reference.rewrite_html_targets(RAW_HTML, parent) == (
        "<!DOCTYPE html><?xml-stylesheet href='style.css'?>"
        '<!-- <a href="commented.md"> -->'
        '<p>Caf&eacute; &#233;&#xE9; <a id="top" href="../guide.md#intro">Go</a>'
        '<img src="../pic.png" alt="Figure" /><br/><span/>'
        '<code><a href="literal.md">kept</a></code>'
        '<video poster="../poster.png" src="../clip.mp4"></video>'
        '<object data="../drawing.svg"></object></p>'
    )


def test_parsed_raw_html_keeps_comments_and_closes_empty_elements() -> None:
    root = _reference.parse_html('<p>A<!-- note --><span/><br/>B</p><img src="pic.png">')
    paragraph, image = root
    assert [child.tag for child in paragraph] == [ET.Comment, "span", "br"]
    assert paragraph[0].text == " note "
    assert (paragraph.text, paragraph[-1].tail) == ("A", "B")
    assert image.get("src") == "pic.png"


@pytest.mark.parametrize(
    ("markup", "message"),
    [
        pytest.param(
            "<p>text</b></p>", "Unbalanced reference HTML closing tag </b>", id="unbalanced"
        ),
        pytest.param("<p><b>text</b>", "Unclosed reference HTML element <p>", id="unclosed"),
    ],
)
def test_malformed_raw_html_is_an_error(markup: str, message: str) -> None:
    with pytest.raises(_models.ConversionError, match=re.escape(message)):
        _reference.parse_html(markup)


def words(text: str) -> str:
    """*text* in NFC, the form Pandoc's GFM reader gives text, with its spaces as single spaces."""
    return " ".join(unicodedata.normalize("NFC", text).split())


def link_titles(value: JSONValue) -> list[str]:
    """The titles of the links in Pandoc JSON *value*."""
    if isinstance(value, dict):
        content = value.get("c")
        if value.get("t") == "Link" and isinstance(content, list):
            target = content[2]
            assert isinstance(target, list)
            title = target[1]
            assert isinstance(title, str)
            return [title, *link_titles(content[1])]
        return [title for item in value.values() for title in link_titles(item)]
    if isinstance(value, list):
        return [title for item in value for title in link_titles(item)]
    return []


@pytest.mark.parametrize("reader", ["gfm", READER], ids=["gfm", "renderer"])
@given(title=st.text(st.characters(categories=("L", "M", "N", "P", "S", "Zs")), min_size=1))
# A character reference, which readers decode in a title even after a backslash.
@example(title="&#0;")
def test_any_word_screen_tip_reads_back_as_the_link_title(
    reader: str, title: str, pandoc: str
) -> None:
    link: JSONValue = {
        "t": "Link",
        "c": [["", [], []], [{"t": "Str", "c": "Spec"}], ["https://e.test", title]],
    }
    document: JSONValue = {
        "pandoc-api-version": [1, 23, 1],
        "meta": {},
        "blocks": [{"t": "Para", "c": [link]}],
    }
    markdown = _reference.run_command(
        [pandoc, "--from=json", "--to=gfm+raw_html", "--wrap=none"],
        "Link title test",
        input_text=_reference.gfm_input(document),
    )
    read = _reference.run_command(
        [pandoc, f"--from={reader}", "--to=json"], "Link title test", input_text=markdown
    )
    # The link survives with the title's words: the renderer's reader reads each run of spaces
    # in a title as one plain space.
    assert [words(text) for text in link_titles(json.loads(read))] == [words(title)]


# A simulated Windows computer, which reaches two network shares: SHARE, which holds a Word
# document and a file that it links to, and WIKI, where the Markdown may go instead.
SHARE = r"\\fs\team"
WIKI = r"\\nas\wiki"
SHARED = {rf"{SHARE}\docs\spec.docx": "", rf"{SHARE}\docs\notes.md": "# Part\n"}
# The document's links to files on another computer's share, \\host\share. A device path's ..
# goes up over the share in it. The last link's .. stops at the share it is read from, which has
# no such file.
ELSEWHERE = [
    "\\\\host\\share\\x.docx",
    "/\\host\\share\\x.docx",
    "////host/share/x.docx",
    "file:////host/share/x.md",
    "////./UNC/fs/team/../../host/share/x.md",
    "../../../host/share/x.docx",
]
# The links as the Markdown holds them, with their backslashes percent-encoded.
IN_MARKDOWN = [_reference.encoded_uri(target) for target in ELSEWHERE]
# Where the Markdown goes, and how it leads to notes.md from there.
MARKDOWN_FOLDERS = [
    pytest.param(rf"{SHARE}\wiki", "../docs/notes.md", id="markdown-on-the-documents-share"),
    pytest.param(WIKI, "////fs/team/docs/notes.md", id="markdown-on-another-share"),
]


class OnWindows(PureWindowsPath):
    """A path on the simulated Windows computer, whose only files are SHARED. Looking at a path
    on neither share fails the test."""

    def _looked_at(self) -> str:
        path = ntpath.normpath(self)
        if not path.lower().startswith((SHARE + "\\", WIKI + "\\")):
            pytest.fail(f"looked at {path}, which is on another computer")
        return path

    def resolve(self) -> Self:
        return type(self)(self._looked_at())

    def exists(self) -> bool:
        return self._looked_at() in SHARED

    def samefile(self, other: Self) -> bool:
        return self._looked_at() == other._looked_at()

    def read_text(self, encoding: str) -> str:
        del encoding
        return SHARED[self._looked_at()]


@pytest.fixture
def on_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    """Links prepared, led and checked as on Windows, whose paths are OnWindows paths."""
    monkeypatch.setattr(file_paths, "WINDOWS", True)
    for module in (_prepare, _navigation):
        monkeypatch.setattr(module, "os", SimpleNamespace(path=ntpath))
    for module in (_prepare, _navigation, _validation):
        monkeypatch.setattr(module, "Path", OnWindows)


def conversion(folder: str) -> _models.ConversionPaths:
    r"""The paths of a conversion of SHARE's docs\spec.docx to spec.md in *folder*."""
    # The fixture makes validation's Path OnWindows.
    document = _validation.Path(SHARE, "docs", "spec.docx")
    output = _validation.Path(folder, "spec.md")
    return _models.ConversionPaths(
        source=document,
        source_entry=document,
        output=output,
        images=output.parent / ".images" / "spec",
        intermediates=None,
        explicit_output=True,
        replace_generated=False,
    )


@pytest.mark.usefixtures("on_windows")
@pytest.mark.parametrize(("folder", "notes"), MARKDOWN_FOLDERS)
def test_on_windows_preparation_keeps_a_link_to_another_computers_share_without_looking(
    folder: str, notes: str
) -> None:
    paths = conversion(folder)
    assert [_prepare.rebase_link(target, paths) for target in ELSEWHERE] == ELSEWHERE
    assert _prepare.rebase_link("notes.md#part", paths) == f"{notes}#part"


@pytest.mark.usefixtures("on_windows")
@pytest.mark.parametrize(("folder", "notes"), MARKDOWN_FOLDERS)
def test_on_windows_leading_links_keeps_a_link_to_another_computers_share_without_looking(
    folder: str, notes: str, pandoc: str
) -> None:
    links = " ".join(f"[x]({target})" for target in IN_MARKDOWN)
    source = _models.DocumentNavigation(link_targets=[*IN_MARKDOWN, "spec.md#part"])
    result = _navigation.resolve_links(
        f"# Part\n\n{links} [Notes]({notes}) [Top](spec.md#part)\n",
        conversion(folder).output,
        pandoc,
        source=source,
    )
    assert result == f"# Part\n\n{links} [Notes]({notes}) [Top](#part)\n"


@pytest.mark.usefixtures("on_windows")
@pytest.mark.parametrize(("folder", "notes"), MARKDOWN_FOLDERS)
def test_on_windows_the_check_reports_a_link_to_another_computers_share_without_looking(
    folder: str, notes: str, pandoc: str, tmp_path: Path
) -> None:
    image = _reference.encoded_uri("\\\\host\\share\\chart.png")
    links = " ".join(f"[x]({target})" for target in IN_MARKDOWN)
    markdown = f"![Chart]({image}) {links} [Notes]({notes}#nowhere)\n"
    page = _reference.pandoc_html(markdown, pandoc)
    issues = _validation.validate_outputs(markdown, page, conversion(folder), tmp_path, pandoc)
    reason = "a link to another computer's share is not checked"
    assert [issue for issue in issues if issue[0] == reason] == [
        (reason, f"Image on another computer's share in spec.md: {image}"),
        *(
            (reason, f"Link to another computer's share in spec.md: {target}")
            for target in IN_MARKDOWN[:-1]
        ),
    ]
    # The last link and the notes lead to shares that the conversion reaches.
    assert (
        "a local link target does not exist",
        f"Broken retained local link in spec.md: {IN_MARKDOWN[-1]}",
    ) in issues
    assert (
        "a link fragment does not resolve",
        f"Unresolved retained fragment in spec.md: {notes}#nowhere",
    ) in issues
