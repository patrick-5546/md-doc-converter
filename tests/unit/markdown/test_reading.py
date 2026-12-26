"""Markdown read as GitHub reads it: its blocks, its math, and its code, which preparing leaves
as written."""

from __future__ import annotations

import json
import re
import textwrap
import time

import pytest

from md_doc_converter.markdown import preprocess
from tests.support import documents


def rendered(pandoc: str, markdown: str) -> str:
    """The HTML of a page, with each run of whitespace as a space."""
    html = documents.convert(pandoc, preprocess.preprocess(markdown), "html5")
    return re.sub(r"\s+", " ", html)


@pytest.mark.parametrize(
    ("markdown", "html"),
    [
        pytest.param("Text:\n- a\n- b\n", "<p>Text:</p> <ul> <li>a</li>", id="list-after-text"),
        pytest.param("Text\n> quote\n", "<blockquote> <p>quote</p>", id="quote-after-text"),
        pytest.param("Text\n## Title\n", '<h2 id="title">Title</h2>', id="heading-after-text"),
        pytest.param(
            "Text:\n| A |\n| --- |\n| b |\n",
            "<p>Text:</p> <table> <thead> <tr> <th>A</th>",
            id="table-after-text",
        ),
        pytest.param(
            "- a\n  | A |\n  | --- |\n",
            "<ul> <li>a <table>",
            id="table-after-text-in-a-list",
        ),
        pytest.param(
            "> a\n> | A |\n> | --- |\n",
            "<blockquote> <p>a</p> <table>",
            id="table-after-text-in-a-quote",
        ),
        pytest.param("a\n| A |\n| --- | --- |\n", "<p>a | A | | --- | --- |</p>", id="not-a-table"),
        pytest.param("Since\n2019. Then\n", "<p>Since 2019. Then</p>", id="number-in-text"),
        pytest.param("(1) first\n", "<p>(1) first</p>", id="number-in-parentheses"),
        pytest.param("The delay is \\alpha\n", "<p>The delay is \\alpha</p>", id="tex-command"),
        pytest.param("[text]{.cls} x^2^\n", "<p>[text]{.cls} x^2^</p>", id="pandoc-syntax"),
        pytest.param("# A {#id}\n", '<h1 id="a-id">A {#id}</h1>', id="pandoc-heading-id"),
        pytest.param("See [A].\n\n# A\n", "<p>See [A].</p>", id="heading-in-brackets"),
        pytest.param(
            "https://example.test/a.<br>b\n",
            '<p><a href="https://example.test/a" class="uri">https://example.test/a</a>.<br>b</p>',
            id="address-before-a-tag",
        ),
        pytest.param(
            '```python title="x.py"\nx\n```\n',
            '<pre class="python"><code>x</code></pre>',
            id="info-string",
        ),
        pytest.param(
            "| A |\n| --- |\n| x <ul><li>y</li></ul> z |\n",
            "<td>x <ul><li>y</li></ul> z</td>",
            id="block-tag-in-a-cell",
        ),
        pytest.param(
            "| A |\n| --- |\n| `a\\|b` |\n\n`c\\|d`\n",
            "<td><code>a|b</code></td>",
            id="pipe-in-code",
        ),
        pytest.param("<table><tr><td>**a**</td></tr></table>\n", "<td>**a**</td>", id="html-text"),
        pytest.param("<details>\n\n**a**\n\n</details>\n", "<strong>a</strong>", id="in-details"),
    ],
)
def test_a_page_reads_as_github_shows_it(markdown: str, html: str, pandoc: str) -> None:
    assert html in rendered(pandoc, markdown)


def test_the_first_definition_of_a_label_counts(pandoc: str) -> None:
    html = rendered(
        pandoc, "[a][x] b[^1]\n\n[x]: #one\n[x]: #two\n\n[^1]: First.\n\n[^1]: Second.\n"
    )

    assert '<a href="#one">a</a>' in html
    assert "First." in html
    assert "Second." not in html


def formulas(pandoc: str, markdown: str) -> list[tuple[str, str]]:
    """The kind and the TeX of each formula in a page."""
    found: list[tuple[str, str]] = []

    def visit(node: object) -> None:
        if isinstance(node, list):
            for item in node:
                visit(item)
        elif isinstance(node, dict):
            if node.get("t") == "Math":
                (kind, tex) = node["c"]
                found.append((kind["t"].removesuffix("Math"), tex))
            for value in node.values():
                visit(value)

    visit(preprocess.preprocess(markdown)["blocks"])
    return found


def test_githubs_math_syntax_reads_as_math(pandoc: str) -> None:
    markdown = (
        "Inline $a$, $`b^2`$ and $\\\\{c\\\\}$, not \\$d\\$ or `$e$`.\n\n"
        "```math\nf\n```\n\n$$g$$\n\n| A |\n| --- |\n| $\\|h\\|$ |\n"
    )

    assert formulas(pandoc, markdown) == [
        ("Inline", "a"),
        ("Inline", "b^2"),
        ("Inline", "\\{c\\}"),
        ("Display", "f"),
        ("Display", "g"),
        ("Inline", "|h|"),
    ]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        pytest.param("($a$), $`b < c`$", [("Inline", "a"), ("Inline", "b < c")], id="inline"),
        pytest.param("$$d$$", [("Display", "d")], id="display"),
        pytest.param("$e &lt; f$", [("Inline", "e < f")], id="character-reference"),
        pytest.param("<strong>$\\text{g}$</strong>", [("Inline", "\\text{g}")], id="in-bold"),
        pytest.param("$5 to $6, a$h$, $i$j, $ k$", [], id="other-dollar-signs"),
        pytest.param("\\$l$ and $m\\$", [], id="escaped"),
        pytest.param("$5</td><td>$ 6", [], id="across-a-tag"),
        pytest.param('<code>$n$</code> <a title="$o$">x</a>', [], id="code-and-attributes"),
        pytest.param("<!-- $p$ -->", [], id="comment"),
    ],
)
def test_math_in_html_reads_as_math(
    text: str, expected: list[tuple[str, str]], pandoc: str
) -> None:
    assert formulas(pandoc, f"<table>\n<tr>\n<td>{text}</td>\n</tr>\n</table>\n") == expected


def test_html_around_math_stays_as_written(pandoc: str) -> None:
    html = '<table class="t"> <tr> <td>From $a$ to&nbsp;<b>$b$</b>.</td> </tr> </table>'

    # Pandoc writes math as MathML that ends with its TeX.
    written = re.sub(
        r"<math.*?>([^<>]*)</annotation></semantics></math>", r"$\1$", rendered(pandoc, html)
    )

    assert written.strip() == html


@pytest.mark.parametrize("piece", ["<a ", '<a "', "<style>", "<code>", "<!-", "$a", "$`"])
def test_unfinished_html_is_prepared_in_linear_time(piece: str) -> None:
    started = time.monotonic()
    preprocess.preprocess(f"<div>{piece * 20_000}\n")
    assert time.monotonic() - started < 5


def code_blocks(pandoc: str, source: documents.Source) -> list[tuple[str, str]]:
    """The language, or "", and the code of each code block in Markdown *source*, or in a prepared
    document."""
    found: list[tuple[str, str]] = []

    def walk(node: object) -> None:
        if isinstance(node, list):
            for child in node:
                walk(child)
        elif isinstance(node, dict):
            if node.get("t") == "CodeBlock":
                (_identifier, classes, _attributes), code = node["c"]
                found.append((classes[0] if classes else "", code))
            for child in node.values():
                walk(child)

    walk(json.loads(documents.convert(pandoc, source, "json")))
    return found


# Code that preparing edits in prose: bit notation that would define a link, a wiki macro line,
# and brackets that read as a reference link.
CODE = "[1:0]: Mode\n[[_TOC_]]\nx = a[i][j]"


@pytest.mark.parametrize(
    "source",
    [
        pytest.param(f"Map:\n\n{textwrap.indent(CODE, '    ')}\n", id="indented"),
        pytest.param(f"```text\n{CODE}\n```\n", id="fenced"),
        pytest.param(f"1. Step\n\n{textwrap.indent(CODE, '       ')}\n", id="in-a-list-item"),
        pytest.param(
            f"- ```text\n{textwrap.indent(CODE, '  ')}\n  ```\n", id="opening-a-list-item"
        ),
        pytest.param(
            f"- - ```text\n{textwrap.indent(CODE, '    ')}\n    ```\n", id="opening-nested-items"
        ),
        pytest.param(f"# Map\n{textwrap.indent(CODE, '    ')}\n", id="after-a-heading"),
        pytest.param(f"- Item\n\n{textwrap.indent(CODE, '>     ')}\n", id="quoted-after-a-list"),
        pytest.param(
            f"- Item\n\n<!-- -->\n\n{textwrap.indent(CODE, '    ')}\n",
            id="after-a-list-and-a-comment",
        ),
        pytest.param(f"> ~~~text\n{textwrap.indent(CODE, '> ')}\n> ~~~\n", id="in-a-block-quote"),
        pytest.param(
            f"<details>\n<summary>Map</summary>\n\n```text\n{CODE}\n```\n\n</details>\n",
            id="in-html",
        ),
    ],
)
def test_preparing_leaves_code_as_github_shows_it(
    source: str, pandoc: str, capsys: pytest.CaptureFixture[str]
) -> None:
    prepared = preprocess.preprocess(source, "page.md")

    assert code_blocks(pandoc, prepared) == code_blocks(pandoc, source)
    assert capsys.readouterr().err == ""
