"""The Pandoc bugs that conversion works around, each shown on a made-up case.

Each test checks what Pandoc should do, and fails as expected while the pinned Pandoc has the bug
that its reason links to. Once a Pandoc update fixes the bug, the test passes, which fails the
suite; the development guide's "Pandoc's bugs" says what to do then.
"""

from __future__ import annotations

import json
import re
import subprocess
import zipfile
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from md_doc_converter.pandoc import JSONValue
from tests.support.project import PROJECT_ROOT

ISSUES = "https://github.com/jgm/pandoc/issues/"


def bug(number: int, *, fixed: bool = False) -> pytest.MarkDecorator:
    """Mark a test of the Pandoc bug *number*, which fails as expected until Pandoc fixes it.

    Once the pinned Pandoc has fixed it, *fixed* runs the test as an ordinary one, until the
    workaround and the test go.
    """
    return pytest.mark.xfail(not fixed, raises=AssertionError, reason=f"{ISSUES}{number}")


def run(pandoc: str, *arguments: str, text: str | None = None) -> str:
    """What Pandoc writes, run with *arguments* and given *text*."""
    return subprocess.run(
        [pandoc, *arguments], input=text, capture_output=True, encoding="utf-8", check=True
    ).stdout


def gfm(pandoc: str, *blocks: JSONValue) -> str:
    """*blocks* as Pandoc's GFM writer writes them, without wrapping, as conversion does."""
    document: JSONValue = {"pandoc-api-version": [1, 23, 1], "meta": {}, "blocks": list(blocks)}
    return run(pandoc, "--from=json", "--to=gfm", "--wrap=none", text=json.dumps(document))


def blocks_of(output: str) -> list[JSONValue]:
    blocks = json.loads(output)["blocks"]
    assert isinstance(blocks, list)
    return blocks


def read(pandoc: str, markdown: str) -> list[JSONValue]:
    """The blocks that Pandoc's GFM reader reads in *markdown*."""
    return blocks_of(run(pandoc, "--from=gfm", "--to=json", text=markdown))


def read_docx(pandoc: str, path: Path) -> list[JSONValue]:
    """The blocks that Pandoc's DOCX reader reads in the Word document at *path*."""
    return blocks_of(run(pandoc, "--from=docx", "--to=json", str(path)))


def walk(value: JSONValue) -> Iterator[dict[str, JSONValue]]:
    """Every element in *value*, in document order."""
    if isinstance(value, dict):
        if "t" in value:
            yield value
        for item in value.values():
            yield from walk(item)
    elif isinstance(value, list):
        for item in value:
            yield from walk(item)


def found(value: JSONValue, kind: str) -> list[dict[str, JSONValue]]:
    """The elements of *kind*, such as "Code", in *value*."""
    return [element for element in walk(value) if element["t"] == kind]


def text(value: JSONValue) -> str:
    """The text that *value* shows, with a space for each break between words."""
    parts: list[str] = []
    for element in walk(value):
        content = element.get("c")
        if element["t"] == "Str" and isinstance(content, str):
            parts.append(content)
        elif element["t"] in {"Space", "SoftBreak", "LineBreak"}:
            parts.append(" ")
        elif element["t"] in {"Code", "Math"} and isinstance(content, list):
            parts.append(str(content[1]))
    return "".join(parts)


def string(value: str) -> JSONValue:
    return {"t": "Str", "c": value}


SPACE: JSONValue = {"t": "Space"}
LINE_BREAK: JSONValue = {"t": "LineBreak"}


def paragraph(*inlines: JSONValue) -> JSONValue:
    return {"t": "Para", "c": list(inlines)}


def code(value: str) -> JSONValue:
    return {"t": "Code", "c": [["", [], []], value]}


def link(destination: str, title: str = "", label: str = "x") -> JSONValue:
    return {"t": "Link", "c": [["", [], []], [string(label)], [destination, title]]}


def table_row(*cells: JSONValue) -> JSONValue:
    plain: list[JSONValue] = [
        [["", [], []], {"t": "AlignDefault"}, 1, 1, [{"t": "Plain", "c": [cell]}]] for cell in cells
    ]
    return [["", [], []], plain]


def table(*cells: JSONValue) -> JSONValue:
    """A table with a header row and one row of *cells*, which Pandoc writes as a pipe table."""
    columns: list[JSONValue] = [
        [{"t": "AlignDefault"}, {"t": "ColWidthDefault"}] for _cell in cells
    ]
    head: JSONValue = [
        ["", [], []],
        [table_row(*(string(f"Column{index}") for index in range(len(cells))))],
    ]
    body: JSONValue = [["", [], []], 0, [], [table_row(*cells)]]
    return {
        "t": "Table",
        "c": [["", [], []], [None, []], columns, head, [body], [["", [], []], []]],
    }


WORD = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
RELATIONSHIPS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
MATH = "http://schemas.openxmlformats.org/officeDocument/2006/math"
PACKAGE = "http://schemas.openxmlformats.org/package/2006/relationships"


def relationships(*relations: tuple[str, str, str]) -> str:
    """A relationships part, of (identifier, type, target) for each relationship."""
    listed = "".join(
        f'<Relationship Id="{identity}" Type="{RELATIONSHIPS}/{kind}" Target="{target}"'
        + (' TargetMode="External"/>' if "://" in target else "/>")
        for identity, kind, target in relations
    )
    return f'<Relationships xmlns="{PACKAGE}">{listed}</Relationships>'


def word(path: Path, body: str, parts: dict[str, str] | None = None) -> Path:
    """A Word document at *path* whose body is *body*, written as Word's XML, with the other
    *parts* by name. Its document part declares only the w prefix."""
    types = "http://schemas.openxmlformats.org/package/2006/content-types"
    main = "application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(
            "[Content_Types].xml",
            f'<Types xmlns="{types}">'
            '<Default Extension="rels" '
            'ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            f'<Override PartName="/word/document.xml" ContentType="{main}"/></Types>',
        )
        archive.writestr(
            "_rels/.rels", relationships(("rId1", "officeDocument", "word/document.xml"))
        )
        archive.writestr(
            "word/document.xml",
            f'<w:document xmlns:w="{WORD}"><w:body>{body}</w:body></w:document>',
        )
        for name, xml in (parts or {}).items():
            archive.writestr(name, xml)
    return path


def run_of(value: str) -> str:
    return f'<w:r><w:t xml:space="preserve">{value}</w:t></w:r>'


@bug(11944, fixed=True)
def test_docx_reader_keeps_the_result_of_a_simple_field(pandoc: str, tmp_path: Path) -> None:
    """ooxml.expand_simple_fields works around this."""
    field = '<w:fldSimple w:instr=" SEQ Step \\* ARABIC "><w:r><w:t>4</w:t></w:r></w:fldSimple>'
    document = word(tmp_path / "field.docx", f"<w:p>{run_of('Step ')}{field}{run_of('.')}</w:p>")
    assert text(read_docx(pandoc, document)) == "Step 4."


@bug(11987, fixed=True)
def test_gfm_writer_keeps_the_label_of_a_code_block(pandoc: str) -> None:
    """reference.fence_code_blocks works around this."""
    block: JSONValue = {"t": "CodeBlock", "c": [["", ["text"], []], "x = 1"]}
    assert read(pandoc, gfm(pandoc, block)) == [block]


UNDERLINES = ("double", "thick", "dotted", "dash", "wave", "words")


@bug(11988, fixed=True)
def test_docx_reader_reads_every_kind_of_underline(pandoc: str, tmp_path: Path) -> None:
    """ooxml.single_underlines works around this."""
    runs = run_of(" ").join(
        f'<w:r><w:rPr><w:u w:val="{kind}"/></w:rPr><w:t>{kind}</w:t></w:r>' for kind in UNDERLINES
    )
    document = word(tmp_path / "underline.docx", f"<w:p>{runs}</w:p>")
    underlined = [text(element) for element in found(read_docx(pandoc, document), "Underline")]
    assert underlined == list(UNDERLINES)


@bug(11989, fixed=True)
def test_docx_reader_keeps_a_grid_column_without_a_width(pandoc: str, tmp_path: Path) -> None:
    """tables.complete_table_grids works around this, giving each grid column a width."""

    def row(*values: str) -> str:
        cells = "".join(f"<w:tc><w:p>{run_of(value)}</w:p></w:tc>" for value in values)
        return f"<w:tr>{cells}</w:tr>"

    grid = '<w:tblGrid><w:gridCol/><w:gridCol w:w="4000"/></w:tblGrid>'
    body = f"<w:tbl>{grid}{row('a', 'b')}{row('c', 'd')}</w:tbl><w:p/>"
    document = word(tmp_path / "grid.docx", body)
    assert text(read_docx(pandoc, document)) == "abcd"


@bug(11990)
def test_docx_reader_shows_a_check_box_form_field(pandoc: str, tmp_path: Path) -> None:
    """ooxml.form_check_boxes works around this."""

    def box(state: str, label: str) -> str:
        data = f"<w:ffData><w:name w:val=''/><w:checkBox>{state}</w:checkBox></w:ffData>"
        marks = (
            f'<w:r><w:fldChar w:fldCharType="begin">{data}</w:fldChar></w:r>'
            '<w:r><w:instrText xml:space="preserve"> FORMCHECKBOX </w:instrText></w:r>'
            '<w:r><w:fldChar w:fldCharType="separate"/></w:r>'
            '<w:r><w:fldChar w:fldCharType="end"/></w:r>'
        )
        return f"<w:p>{marks}{run_of(' ' + label)}</w:p>"

    body = box('<w:default w:val="0"/>', "Open") + box("<w:checked/>", "Done")
    blocks = read_docx(pandoc, word(tmp_path / "boxes.docx", body))
    assert [text(block) for block in blocks] == ["\u2610 Open", "\u2612 Done"]


@bug(11991, fixed=True)
@pytest.mark.parametrize(
    ("content", "kind"),
    [
        pytest.param(
            '<w:hyperlink r:id="rId1">' + run_of("site") + "</w:hyperlink>", "Link", id="link"
        ),
        pytest.param("<m:oMath><m:r><m:t>x</m:t></m:r></m:oMath>", "Math", id="math"),
    ],
)
def test_docx_reader_reads_a_note_with_its_own_namespaces(
    pandoc: str, tmp_path: Path, content: str, kind: str
) -> None:
    """ooxml.word_xml_bytes works around this, declaring Word's prefixes on the document too."""
    notes = (
        f'<w:footnotes xmlns:w="{WORD}" xmlns:r="{RELATIONSHIPS}" xmlns:m="{MATH}">'
        f'<w:footnote w:id="1"><w:p>{run_of("See ")}{content}</w:p></w:footnote></w:footnotes>'
    )
    reference = '<w:r><w:footnoteReference w:id="1"/></w:r>'
    document = word(
        tmp_path / "note.docx",
        f"<w:p>{run_of('Text')}{reference}</w:p>",
        parts={
            "word/_rels/document.xml.rels": relationships(("rId1", "footnotes", "footnotes.xml")),
            "word/footnotes.xml": notes,
            "word/_rels/footnotes.xml.rels": relationships(
                ("rId1", "hyperlink", "https://example.test/")
            ),
        },
    )
    notes = found(read_docx(pandoc, document), "Note")
    assert [kind for note in notes if found(note, kind)] == [kind]


@bug(11992)
@pytest.mark.parametrize(
    "inlines",
    [
        pytest.param([string("---")], id="rule"),
        pytest.param([string("Lead"), LINE_BREAK, string("===")], id="heading-underline"),
    ],
)
def test_gfm_writer_escapes_a_line_that_reads_as_a_rule_or_an_underline(
    pandoc: str, inlines: list[JSONValue]
) -> None:
    """transforms.escape_rules_and_underlines works around this."""
    block = paragraph(*inlines)
    assert read(pandoc, gfm(pandoc, block)) == [block]


@bug(11993)
def test_gfm_writer_keeps_adjacent_code_spans_apart(pandoc: str) -> None:
    """transforms.merge_code works around this."""
    spans = found(read(pandoc, gfm(pandoc, paragraph(code("a("), code("b)")))), "Code")
    assert "".join(text(span) for span in spans) == "a(b)"


@bug(11994)
@pytest.mark.parametrize(
    "target",
    [
        pytest.param(link("https://example.test", 'Opens the "spec"'), id="title"),
        pytest.param(link("https://example.test/?q=one&para;=two"), id="destination"),
    ],
)
def test_gfm_writer_escapes_a_links_title_and_destination(pandoc: str, target: JSONValue) -> None:
    """tree._escape_destinations and reference.escape_link_titles work around this."""
    block = paragraph(target)
    assert read(pandoc, gfm(pandoc, block)) == [block]


def without_attributes(element: dict[str, JSONValue]) -> JSONValue:
    """*element* without its attributes, such as the class that Pandoc gives an autolink."""
    content = element["c"]
    assert isinstance(content, list)
    return {**element, "c": content[1:]} if element["t"] in {"Code", "Link"} else element


ADDRESS = "https://example.test/?q=a|b"


@bug(12156)
@pytest.mark.parametrize(
    "inline",
    [
        pytest.param(code("p|q"), id="code"),
        pytest.param({"t": "Math", "c": [{"t": "InlineMath"}, "|x|"]}, id="math"),
        pytest.param(link("https://example.test/spec", "Read | write"), id="link-title"),
        pytest.param(link(ADDRESS, label=ADDRESS), id="address"),
    ],
)
def test_gfm_writer_escapes_pipes_in_a_table_cell(pandoc: str, inline: JSONValue) -> None:
    """reference.protect_backslashes works around this."""
    assert isinstance(inline, dict)
    blocks = read(pandoc, gfm(pandoc, table(inline, string("end"))))
    kind = str(inline["t"])
    assert [without_attributes(element) for element in found(blocks, kind)] == [
        without_attributes(inline)
    ]
    assert text(blocks).endswith("end")


RUBY = (
    "<w:r><w:ruby><w:rubyPr><w:hps w:val='10'/><w:hpsBaseText w:val='21'/></w:rubyPr>"
    f"<w:rt>{run_of('ji')}</w:rt><w:rubyBase>{run_of('Base')}</w:rubyBase></w:ruby></w:r>"
)


@bug(12157)
@pytest.mark.parametrize(
    ("content", "shown"),
    [
        pytest.param(f'<w:dir w:val="rtl">{run_of("inside")}</w:dir>', ["inside"], id="dir"),
        pytest.param(f'<w:bdo w:val="ltr">{run_of("inside")}</w:bdo>', ["inside"], id="bdo"),
        pytest.param(RUBY, ["Base", "ji"], id="ruby"),
    ],
)
def test_docx_reader_keeps_the_text_of_direction_and_ruby_elements(
    pandoc: str, tmp_path: Path, content: str, shown: list[str]
) -> None:
    """ooxml.accept_view's unwrapping of w:dir and w:bdo, and prepare._mark_ruby with
    transforms.write_ruby, work around this. If Pandoc keeps a guide only as text, keep writing
    it as ruby HTML."""
    document = word(
        tmp_path / "text.docx", f"<w:p>{run_of('Start ')}{content}{run_of(' end')}</w:p>"
    )
    kept = text(read_docx(pandoc, document))
    assert [part for part in shown if part in kept] == shown


@bug(12158)
def test_gfm_writer_keeps_the_line_breaks_of_a_headings_note(pandoc: str) -> None:
    """transforms.keep_heading_note_breaks works around this."""
    lines = paragraph(string("Line"), SPACE, string("one"), LINE_BREAK, string("two"))
    note: JSONValue = {"t": "Note", "c": [lines]}
    heading: JSONValue = {"t": "Header", "c": [1, ["", [], []], [string("Title"), note]]}
    assert found(read(pandoc, gfm(pandoc, heading)), "Note") == [note]


@bug(12159)
def test_gfm_writer_escapes_every_tilde_of_a_run(pandoc: str) -> None:
    """normalization.escape_tilde_runs works around this."""
    written = gfm(pandoc, paragraph(string("a"), SPACE, string("~~old~~"), SPACE, string("b")))
    assert re.findall(r"\\?~", written) == ["\\~"] * 4


@bug(9222, fixed=True)
def test_docx_reader_follows_a_list_styles_link(pandoc: str, tmp_path: Path) -> None:
    """ooxml.link_numbering_styles works around this."""

    def level(index: int, kind: str) -> str:
        settings = (("start", "1"), ("numFmt", kind), ("lvlText", f"%{index + 1}."))
        values = "".join(f'<w:{name} w:val="{value}"/>' for name, value in settings)
        return f'<w:lvl w:ilvl="{index}">{values}</w:lvl>'

    def item(value: str, index: int) -> str:
        numbering = f'<w:numPr><w:ilvl w:val="{index}"/><w:numId w:val="2"/></w:numPr>'
        return f"<w:p><w:pPr>{numbering}</w:pPr>{run_of(value)}</w:p>"

    numbering = (
        f'<w:numbering xmlns:w="{WORD}">'
        f'<w:abstractNum w:abstractNumId="1"><w:styleLink w:val="Steps"/>'
        f"{level(0, 'decimal')}{level(1, 'lowerLetter')}</w:abstractNum>"
        '<w:abstractNum w:abstractNumId="2"><w:numStyleLink w:val="Steps"/></w:abstractNum>'
        '<w:num w:numId="1"><w:abstractNumId w:val="1"/></w:num>'
        '<w:num w:numId="2"><w:abstractNumId w:val="2"/></w:num></w:numbering>'
    )
    styles = (
        f'<w:styles xmlns:w="{WORD}"><w:style w:type="numbering" w:styleId="Steps">'
        '<w:name w:val="Steps"/><w:pPr><w:numPr><w:numId w:val="1"/></w:numPr></w:pPr>'
        "</w:style></w:styles>"
    )
    document = word(
        tmp_path / "steps.docx",
        item("First", 0) + item("Inner", 1) + item("Second", 0),
        parts={"word/numbering.xml": numbering, "word/styles.xml": styles},
    )
    blocks = read_docx(pandoc, document)
    lists = found(blocks, "OrderedList")
    assert len(lists) == 2
    assert blocks == [lists[0]]
    assert text(blocks) == "FirstInnerSecond"


def test_each_pandoc_bug_that_the_code_links_to_has_a_test_here() -> None:
    tracked = subprocess.run(
        ["git", "ls-files", "src"], cwd=PROJECT_ROOT, capture_output=True, text=True, check=True
    ).stdout.splitlines()
    linked = {
        number.decode()
        for name in tracked
        for number in re.findall(
            rb"github\.com/jgm/pandoc/issues/(\d+)", (PROJECT_ROOT / name).read_bytes()
        )
    }
    tests: list[Callable[..., None]] = [
        value for name, value in globals().items() if name.startswith("test_")
    ]
    tested = {
        str(mark.kwargs["reason"]).removeprefix(ISSUES)
        for test in tests
        for mark in getattr(test, "pytestmark", [])
        if mark.name == "xfail"
    }
    assert linked == tested
