"""Markdown preprocessing: reference links and images, bit ranges, table cells, wiki macros and
comments, and Pandoc's messages and errors.

Most tests render the preprocessed Markdown with the pinned Pandoc and check its links.
"""

from __future__ import annotations

import io
import re
import subprocess
import sys
import time
from collections import Counter, defaultdict
from collections.abc import Callable
from html.parser import HTMLParser
from pathlib import Path
from typing import override
from unittest import mock
from urllib.parse import quote, urlsplit

import pytest

from md_doc_converter.console import Console, activated
from md_doc_converter.markdown import collection, preprocess, transforms
from md_doc_converter.markdown.document import MarkdownDocument, MarkdownError
from md_doc_converter.markdown.file_paths import file_path, url_path
from tests.support import documents


class RenderedTargets(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.links: list[tuple[str, str, str]] = []
        self.images: list[tuple[str, str]] = []
        self.current: tuple[str, str, list[str]] | None = None
        self.text: list[str] = []

    @override
    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = dict(attrs)
        if tag == "a" and "href" in attributes:
            self.current = (attributes["href"] or "", attributes.get("title") or "", [])
        if tag == "img":
            self.images.append((attributes.get("src") or "", attributes.get("title") or ""))

    @override
    def handle_data(self, data: str) -> None:
        self.text.append(data)
        if self.current is not None:
            self.current[2].append(data)

    @override
    def handle_endtag(self, tag: str) -> None:
        if tag == "a" and self.current is not None:
            href, title, label = self.current
            self.links.append((href, title, "".join(label)))
            self.current = None


Convert = Callable[[documents.Source, str], str]
Render = Callable[[documents.Source], RenderedTargets]


@pytest.fixture
def convert(pandoc: str) -> Convert:
    """Convert Markdown, read as the renderer reads it, or a prepared document, to a Pandoc
    output format."""

    def run(source: documents.Source, target: str) -> str:
        return documents.convert(pandoc, source, target)

    return run


@pytest.fixture
def rendered(convert: Convert) -> Render:
    """The links, images and text of Markdown rendered to HTML."""

    def parse(source: documents.Source) -> RenderedTargets:
        result = RenderedTargets()
        result.feed(convert(source, "html5"))
        return result

    return parse


def test_collection_resolves_reference_forms_before_combining_files(
    tmp_path: Path, rendered: Render, capsys: pytest.CaptureFixture[str]
) -> None:
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "pic.png").write_bytes(b"fixture")
    first = """# Same
[inline b](b%20page.md#same "Inline")
[full b][shared]
[shared][]
[shared]
[formatted `label`][shared]
![full image][pic]
![pic][]
![pic]
[unbound]
[undefined][absent]

[shared]: <b page.md#same> "Reference title"
[pic]: pic.png "Picture"
"""
    second = """# Same
[local][shared]
[shared][]
[shared]

[shared]: #same "Local title"
[unbound]: #same
"""
    sources = {docs / "a.md": first, docs / "b page.md": second}
    for path, text in sources.items():
        path.write_text(text, encoding="utf-8")
    stats: dict[str, Counter[str]] = defaultdict(Counter)
    result = collection.collect_directory(docs, stats)
    stderr = capsys.readouterr().err
    output = rendered(result)
    assert len(output.links) == 8
    assert all(link[0] == "#same-1" for link in output.links)
    assert [link[1] for link in output.links] == ["Inline"] + ["Reference title"] * 4 + [
        "Local title"
    ] * 3
    assert output.links[4][2] == "formatted label"
    assert len(output.images) == 3
    assert all(file_path(image[0]) == str(docs / "pic.png") for image in output.images)
    assert all(image[1] == "Picture" for image in output.images)
    assert "[unbound]" in "".join(output.text)
    assert "undefined reference link '[absent]'" in stderr
    assert "broken anchor" not in stderr
    for path, text in sources.items():
        assert path.read_text(encoding="utf-8") == text


def test_multiline_casefolded_definitions_titles_and_encoded_image_paths(
    tmp_path: Path, rendered: Render, capsys: pytest.CaptureFixture[str]
) -> None:
    root = tmp_path / "source's space \u03bc"
    images = root / ".images" / "cache.v2 \u03bc"
    images.mkdir(parents=True)
    # Characters that a URL path must encode; Windows allows no ? in a file name.
    picture = images / ("picture#1%.png" if sys.platform == "win32" else "picture#1?.png")
    picture.write_bytes(b"fixture")
    path = quote(picture.relative_to(root).as_posix(), safe="/")
    source = f"""# R\u00e9sum\u00e9
[full][MULTI line]
[multi line][]
[multi line]
[inline](<other page(1).md#r\u00e9sum\u00e9> 'Title "quoted"')
![image][picture]
![inline](<{path}?version=1&mode=2#part> "Image title")

[multi
 line]:
  <#r%C3%A9sum%C3%A9>
  "Anchor title"
[picture]:
  <{path}?version=1&mode=2#part>
  'Image title'
"""
    result = preprocess.preprocess(source, source_path=str(root / "input.md"))
    stderr = capsys.readouterr().err
    output = rendered(result)
    assert output.links[:3] == [
        ("#r%C3%A9sum%C3%A9", "Anchor title", "full"),
        ("#r%C3%A9sum%C3%A9", "Anchor title", "multi line"),
        ("#r%C3%A9sum%C3%A9", "Anchor title", "multi line"),
    ]
    assert output.links[3][1] == 'Title "quoted"'
    assert file_path(urlsplit(output.links[3][0]).path) == str(root / "other page(1).md")
    assert len(output.images) == 2
    for image, title in output.images:
        url = urlsplit(image)
        assert file_path(url.path) == str(picture)
        assert url.query == "version=1&mode=2"
        assert url.fragment == "part"
        assert title == "Image title"
    assert stderr == ""


def test_repeated_reference_image_labels_are_scoped_to_their_source(
    tmp_path: Path, rendered: Render
) -> None:
    expected: list[str] = []
    for name in ("a", "b"):
        directory = tmp_path / name
        directory.mkdir()
        picture = directory / "pic.png"
        picture.write_bytes(b"fixture")
        expected.append(str(picture))
        (directory / "page.md").write_text(
            f"# {name}\n\n![pic][]\n\n[pic]: pic.png\n", encoding="utf-8"
        )
    result = collection.collect_directory(tmp_path, defaultdict(Counter))
    assert [file_path(path) for path, _title in rendered(result).images] == expected


def test_escaped_reference_labels_and_literal_brackets(
    rendered: Render, capsys: pytest.CaptureFixture[str]
) -> None:
    source = (
        "# Page\n\n"
        r"[escaped label][a\]b] and \[literal]\[a\]b]"
        "\n\n"
        r'[a\]b]: #page "Escaped label"'
        "\n"
    )
    result = preprocess.preprocess(source, source_path="/docs/input.md")
    stderr = capsys.readouterr().err
    assert rendered(result).links == [("#page", "Escaped label", "escaped label")]
    assert stderr == ""


def test_reference_labels_ending_in_an_escaped_backslash_remain_file_scoped(
    tmp_path: Path, rendered: Render
) -> None:
    for name in ("a", "b"):
        (tmp_path / f"{name}.md").write_text(
            f"# {name.upper()}\n\n" + r"[local][ref\\]" + "\n\n" + r"[ref\\]: " + f"#{name}\n",
            encoding="utf-8",
        )
    result = collection.collect_directory(tmp_path, defaultdict(Counter))
    assert rendered(result).links == [("#a", "", "local"), ("#b", "", "local")]


def test_directory_normalization_keeps_distinct_footnote_bodies(
    tmp_path: Path, rendered: Render, capsys: pytest.CaptureFixture[str]
) -> None:
    for name in ("First", "Second"):
        (tmp_path / f"{name}.md").write_text(
            f"# {name}\n\n[local][ref] and a note[^{name}].\n\n"
            f"[ref]: #{name.lower()}\n"
            f"[^{name}]: {name} unique footnote.\n\n"
            f"    {name} second paragraph.\n",
            encoding="utf-8",
        )
    result = collection.collect_directory(tmp_path, defaultdict(Counter))
    stderr = capsys.readouterr().err
    text = "".join(rendered(result).text)
    for name in ("First", "Second"):
        assert text.count(f"{name} unique footnote.") == 1
        assert text.count(f"{name} second paragraph.") == 1
    assert "Duplicate" not in stderr


def test_an_html_image_shows_its_src_whatever_the_screen(rendered: Render, pandoc: str) -> None:
    source = """<picture>
<source media="(prefers-color-scheme: light)" srcset="light.png">
<img srcset='wide.png 2x, wider.png 3x' src="pic.png">
</picture>
"""
    result = preprocess.preprocess(source, source_path="/docs/input.md")
    assert rendered(result).images == [("/docs/pic.png", "")]
    written = documents.markdown(pandoc, result)
    assert "srcset" not in written
    assert ".png 2x" not in written


@pytest.mark.parametrize("separator", ["\f", "\v", "\x85", "\u2028"])
def test_html_targets_are_rewritten_after_a_character_that_only_python_ends_a_line_at(
    rendered: Render, separator: str
) -> None:
    source = f'<div>\nOne{separator}two\n<img src="a.png"> <a href="b.md">link</a>\n</div>\n'
    output = rendered(preprocess.preprocess(source, source_path="/docs/input.md"))
    assert output.links == [("/docs/b.md", "", "link")]
    assert output.images == [("/docs/a.png", "")]


def test_structural_html_targets_are_rewritten_but_literal_code_is_not(
    rendered: Render, pandoc: str, capsys: pytest.CaptureFixture[str]
) -> None:
    source = """# Page

<table><tr><td>
<a data-example="href='leave.md'" href=real.md>HTML link</a>
<img src='pic.png' title="Title">
</td></tr></table>

`[inline](literal.md)` and `<a href="literal.md">literal</a>`

```html
<a href="literal.md">literal</a>
```

    [reference][missing]
"""
    result = preprocess.preprocess(source, source_path="/docs/input.md")
    output = rendered(result)
    assert "undefined reference" not in capsys.readouterr().err
    assert output.links == [("/docs/real.md", "", "HTML link")]
    assert output.images == [("/docs/pic.png", "Title")]
    written = documents.markdown(pandoc, result)
    assert "href='leave.md'" in written
    assert '`<a href="literal.md">literal</a>`' in written
    assert '<a href="literal.md">literal</a>' in "".join(output.text)


def test_page_links_that_lead_to_no_heading_keep_only_their_text(
    tmp_path: Path, rendered: Render, capsys: pytest.CaptureFixture[str]
) -> None:
    links = (
        "[missing][ref] [query][query] [absent](c.md) [empty](d.md) [remote][remote]\n\n"
        '[ref]: b.md#absent "Missing"\n'
        '[query]: b.md?version=1#b "Query"\n'
        '[remote]: https://example.test/b.md#b "Remote"\n'
    )
    (tmp_path / "a.md").write_text(f"# A\n\n{links}\nAgain: [absent](c.md)\n", encoding="utf-8")
    (tmp_path / "b.md").write_text(f"# B\n\n{links}", encoding="utf-8")
    (tmp_path / "d.md").write_text("No heading.\n", encoding="utf-8")
    result = collection.collect_directory(tmp_path, defaultdict(Counter))
    output = rendered(result)
    assert output.links == [("https://example.test/b.md#b", "Remote", "remote")] * 2
    assert "missing query absent empty remote" in "".join(output.text)
    # Each page's are named once.
    folder = url_path(str(tmp_path))
    assert capsys.readouterr().err.splitlines() == [
        (
            f"md-doc-converter: warning: {tmp_path / page}: unresolved cross-file link to "
            f"'{folder}/{target}' ({reason}); kept as plain text"
        )
        for page in ("a.md", "b.md")
        for target, reason in (
            ("b.md#absent", "heading or anchor not found in target file"),
            (
                "b.md?version=1#b",
                "query parameters cannot be represented by an internal heading link",
            ),
            ("c.md", "target not found among collected files"),
            ("d.md", "target file has no headings"),
        )
    ]


@pytest.mark.parametrize("folder", [False, True], ids=["file", "folder"])
def test_links_to_local_files_keep_only_their_text(
    folder: bool,
    tmp_path: Path,
    convert: Convert,
    rendered: Render,
    capsys: pytest.CaptureFixture[str],
) -> None:
    page = tmp_path / "docs" / "page.md"
    page.parent.mkdir()
    page.with_name("notes.txt").write_text("Notes", encoding="utf-8")
    page.write_text(
        "# Page\n\n"
        'The [**map** of `CTRL`](../data/map.xlsx#A1 "Map"), [notes](notes.txt), '
        "[again](notes.txt), [URL](file:///data/list.csv), [drive](C:/data/b.csv), "
        "[query](?row=2), [nothing](), "
        '<a href="/data/">the <b>data</b></a>.\n\n'
        "[Heading](#page) [web](https://example.test/map.xlsx) [host](//example.test/a.txt) "
        "[mail](mailto:team@example.test) [share](file://server/share/a.txt)\n\n"
        "![Chart](chart.png)\n",
        encoding="utf-8",
    )
    document = preprocess.prepare_markdown(page.parent if folder else page).document

    html = convert(document, "html5")
    assert "<strong>map</strong> of <code>CTRL</code></span>, " in html
    assert "the <b>data</b></a>." in html
    output = rendered(document)
    assert "The map of CTRL, notes, again, URL, drive, query, nothing, the data." in "".join(
        output.text
    )
    # An image is not affected, and a file: URL with a host is not a local file, as for an image.
    assert [link for link, _title, _text in output.links] == [
        "#page",
        "https://example.test/map.xlsx",
        "//example.test/a.txt",
        "mailto:team@example.test",
        "file://server/share/a.txt",
    ]
    assert output.images == [("chart.png", "")]
    local = [line for line in capsys.readouterr().err.splitlines() if "image" not in line]
    assert local == [
        (
            f"md-doc-converter: warning: {page}: link to local file '{target}' "
            "(not in the output); kept as plain text"
        )
        for target in (
            "../data/map.xlsx#A1",
            "notes.txt",
            "file:///data/list.csv",
            "C:/data/b.csv",
            "?row=2",
            "/data/",
        )
    ]


def test_single_file_warnings_cover_reference_links_and_images(
    tmp_path: Path, rendered: Render, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "other page.md").write_text("# Other\n", encoding="utf-8")
    source = (
        "# Page\n[other][ref] [gone](gone.md) ![missing][pic] ![placeholder][placeholder]\n\n"
        '[ref]: <other page.md> "Title"\n[pic]: absent.png "Missing"\n'
        "[placeholder]: data:image/x-emf;base64...\n"
    )
    result = preprocess.preprocess(source, str(tmp_path / "input.md"), single_file=True)
    stderr = capsys.readouterr().err
    output = rendered(result)
    assert output.links == []
    assert "other gone" in "".join(output.text)
    assert "page.md' is plain text in single-file output" in stderr
    assert "link to 'gone.md' (target file not found); kept as plain text" in stderr
    assert "missing image 'absent.png'" in stderr
    assert "placeholder image with no data" in stderr


@pytest.mark.parametrize("url", ["https://[x", "https://\u2100.test/"])
def test_a_url_that_is_not_valid_stays_as_it_is(url: str, rendered: Render) -> None:
    markdown = f'[a]({url}) <a href="{url}">b</a>\n\n![c]({url})\n'
    result = rendered(preprocess.preprocess(markdown, source_path="/docs/input.md"))
    assert result.links == [(url, "", "a"), (url, "", "b")]
    assert result.images == [(url, "")]


def test_undefined_reference_check_takes_escapes_as_escapes(
    capsys: pytest.CaptureFixture[str],
) -> None:
    # Unescaped brackets with many escapes after them once took exponential time.
    source = "[x " + "\\_" * 28 + " y]\n\n" + r"[a\][b] and [c][d]" + "\n"
    started = time.monotonic()
    result = transforms.warn_undefined_references(source, "page.md", Counter())
    assert time.monotonic() - started < 5
    assert result == source
    stderr = capsys.readouterr().err
    assert stderr.count("warning: page.md: undefined reference") == 1
    assert "'[d]'" in stderr


@pytest.mark.parametrize(
    "blocks",
    [
        pytest.param("Type a ` to start.\n\n- [1:0]: Mode\n\nA closing ` here.\n", id="paragraphs"),
        pytest.param("- Type a ` to start.\n- [1:0]: Mode\n- A closing ` here.\n", id="tight-list"),
        pytest.param("1. Type a ` to start.\n2. [1:0]: Mode\n3. A closing ` here.\n", id="ordered"),
    ],
)
def test_a_lone_backtick_leaves_bit_notation_in_a_later_block_escaped(
    blocks: str, rendered: Render
) -> None:
    source = f"{blocks}\nThe field [1:0] is set.\n"
    assert rendered(preprocess.preprocess(source)).links == []


@pytest.mark.parametrize(
    "code",
    [
        pytest.param("A PHP page starts with:\n\n    <?php\n    echo $mode;\n", id="php"),
        pytest.param("A comment starts with:\n\n    <!--\n", id="comment"),
        pytest.param("1. Write:\n\n       <pre>\n", id="pre-in-a-list-item"),
    ],
)
def test_indented_code_that_opens_html_leaves_the_rest_of_the_page_prepared(
    code: str, rendered: Render, capsys: pytest.CaptureFixture[str]
) -> None:
    source = f"{code}\n[[_TOC_]]\n\n- [1:0]: Mode\n\nThe field [1:0] is set, and see [old][ref].\n"

    output = rendered(preprocess.preprocess(source, "page.md"))

    assert output.links == []
    assert "TOC" not in "".join(output.text)
    assert "undefined reference link '[ref]'" in capsys.readouterr().err


def test_html_table_cells_with_bit_ranges_keep_their_text(convert: Convert) -> None:
    source = (
        "<table>\n<tr>\n<td>[1:0]: Mode selector</td>\n<td>[1:0]: QOS_SEL</td>\n</tr>\n</table>\n"
    )
    html = convert(preprocess.preprocess(source), "html5")
    assert re.search(r"<td>\s*\[1:0\]: Mode selector\s*</td>", html)
    assert re.search(r"<td>\s*\[1:0\]: QOS_SEL\s*</td>", html)


def test_repeated_definitions_and_unused_footnotes_are_reported(
    capsys: pytest.CaptureFixture[str],
) -> None:
    source = (
        "See [a][Ref], [b][] and the note[^1].\n\n"
        '[Ref]: #one\n[ref]: <#two> "Title"\n\n'
        "[^1]: First.\n\n[^1]: Second.\n\n[^Left]: Out.\n\n"
        # The same definition twice, text that defines nothing, and code.
        "[b]: #one\n[b]: #one\n\n[Note]: One thing.\n\n[Note]: Another thing.\n\n"
        "```\n[b]: #three\n[^1]: Code.\n```\n\n# One\n"
    )

    preprocess.preprocess(source, "page.md")

    prefix = "md-doc-converter: warning: page.md: "
    assert capsys.readouterr().err.splitlines() == [
        f"{prefix}'[Ref]' is defined 2 times; the first definition is used",
        f"{prefix}'[^1]' is defined 2 times; the first definition is used",
        f"{prefix}footnote '[^Left]' is left out: nothing refers to it",
    ]


def test_wiki_macros_go_without_moving_lines_or_blank_lines_in_code(convert: Convert) -> None:
    code = "def a():\n    pass\n\n\ndef b():\n    pass"
    source = f"[[_TOC_]]\n\n\n[[_TOSP_]]  \n\n```python\n{code}\n```\n"

    stats: Counter[str] = Counter()
    assert transforms.strip_ado_macros(source, "page.md", stats).splitlines() == [
        "",
        "",
        "",
        "",
        "",
        "```python",
        *code.splitlines(),
        "```",
    ]
    assert stats["macros removed"] == 2
    html = convert(preprocess.preprocess(source, "page.md"), "html5")
    assert "pass\n\n\n" in re.sub(r"<[^>]+>", "", html)


@pytest.mark.parametrize("folder", [False, True], ids=["file", "folder"])
def test_a_byte_order_mark_does_not_keep_the_macro_on_the_first_line(
    tmp_path: Path, folder: bool
) -> None:
    # Some Windows editors save UTF-8 with a byte-order mark, which GitHub ignores.
    source = tmp_path / "page.md"
    source.write_text("[[_TOC_]]\n\n# Page\n", encoding="utf-8-sig")

    blocks = preprocess.prepare_markdown(tmp_path if folder else source).document["blocks"]

    assert isinstance(blocks, list)
    assert [block["t"] for block in blocks if isinstance(block, dict)] == ["Header"]


def test_html_comments_are_left_out_but_code_keeps_its_own(convert: Convert) -> None:
    source = (
        "<!-- A note\nover lines -->\n\n"
        "Text <!-- inline --> more.\n\n"
        "<table><tr><td><!-- in a cell -->Cell<!-- again --></td></tr></table>\n\n"
        "| Head |\n| --- |\n| <!-- in a pipe table --> Row |\n\n"
        "- Item <!-- in a list -->\n\n"
        "<pre>Kept <!-- in pre --></pre>\n\n"
        '<p title="<!-- in a title -->">Titled</p>\n\n'
        "`<!-- in code -->`\n\n"
        "```html\n<!-- in a code block -->\n```\n\n"
        "<style>\n<!-- .in-a-style { color: red } -->\n</style>\n\n"
        "<!-- never closed\n\nLast.\n"
    )

    html = convert(preprocess.preprocess(source, "page.md"), "html5")

    assert re.findall(r"<!--.*?-->", html, re.DOTALL) == [
        "<!-- in a title -->",
        "<!-- .in-a-style { color: red } -->",
    ]
    assert "never closed" not in html
    assert "&lt;!-- in code --&gt;" in html
    assert "&lt;!-- in a code block --&gt;" in html
    for text in ("Text", "more.", "Cell", "Row", "Item", "Kept", "Titled"):
        assert text in html


def test_verbose_counts_what_preparing_the_markdown_changed(tmp_path: Path) -> None:
    source = tmp_path / "page.md"
    source.write_text("[[_TOC_]]\n\n<!-- A note -->\n\n# Page\n\n- [1:0]: Mode\n", encoding="utf-8")
    stream = io.StringIO()

    with activated(Console("md-to-html", "verbose", stream=stream)):
        preprocess.prepare_markdown(source)

    assert stream.getvalue() == (
        "md-to-html: prepared the Markdown (macros removed: 1, bit-range definitions defused: 1, "
        "comments removed: 1)\n"
    )


def test_missing_pandoc_is_an_explicit_error(monkeypatch: pytest.MonkeyPatch) -> None:
    missing = mock.Mock(side_effect=FileNotFoundError("missing executable"))
    monkeypatch.setattr(subprocess, "run", missing)
    with pytest.raises(MarkdownError, match=r"failed to run.*missing executable"):
        MarkdownDocument("[text][ref]")


@pytest.mark.parametrize(
    ("code", "stdout", "stderr"),
    [
        pytest.param(1, "", "bad reader", id="failed"),
        pytest.param(0, "not JSON", "", id="not-json"),
        pytest.param(0, "{}", "", id="no-blocks"),
    ],
)
def test_failed_and_malformed_parser_output_are_rejected(
    code: int, stdout: str, stderr: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    completed = subprocess.CompletedProcess(["pandoc"], code, stdout, stderr)
    monkeypatch.setattr(subprocess, "run", mock.Mock(return_value=completed))
    with pytest.raises(MarkdownError):
        MarkdownDocument("[text][ref]")
