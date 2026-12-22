"""Which Markdown lines are prose, which the cleanup steps may edit: not code or raw HTML."""

from __future__ import annotations

import pytest

from md_doc_converter.markdown import syntax as _syntax


def prose(text: str, *, html: bool = False) -> list[str]:
    lines = text.splitlines()
    return [lines[index] for index in sorted(_syntax.markdown_prose_lines(text, html=html))]


def test_fenced_code_is_not_prose() -> None:
    lines = prose("* top\n  + nested\n```\n* literal\n```\n")
    assert "* top" in lines
    assert "  + nested" in lines
    assert "* literal" not in lines


@pytest.mark.parametrize("tag", ["pre", "script", "style", "textarea"])
def test_elements_with_literal_text_are_not_prose_to_their_end(tag: str) -> None:
    assert prose(f"<{tag}>\n\n* literal\n</{tag}>\n* item\n") == ["* item"]


@pytest.mark.parametrize("tag", ["div", "table", "details", "widget"])
def test_other_html_is_not_prose_to_the_next_blank_line(tag: str) -> None:
    lines = prose(f"<{tag}>\n* literal\n\n* item\n\n</{tag}>\n* literal\n\n+ item\n")
    assert lines == ["* item", "+ item"]


def test_only_a_block_tag_starts_html_after_paragraph_text() -> None:
    assert prose("Text\n<widget>\n* item\n") == ["Text", "<widget>", "* item"]
    assert prose("Text\n<div>\n* literal\n") == ["Text"]


def test_html_in_a_tilde_fence_opens_no_raw_html() -> None:
    assert "+ item" in prose("~~~html\n<pre>\n~~~\n\n+ item\n")


def test_indented_code_is_not_prose_but_a_nested_list_is() -> None:
    lines = prose("    * literal\n    + literal\n\n* real\n\n      + nested code\n\n  + child\n")
    assert lines == ["* real", "  + child"]


@pytest.mark.parametrize("html", [False, True], ids=["github", "pandoc"])
@pytest.mark.parametrize(
    "code",
    [
        pytest.param("- ```text\n  * literal\n  ```\n", id="fence-opening-a-list-item"),
        pytest.param("-     * literal\n", id="indented-code-opening-a-list-item"),
        pytest.param("> Quote\n>\n>     * literal\n", id="indented-code-in-a-block-quote"),
        pytest.param("- - ```text\n    * literal\n    ```\n", id="fence-opening-nested-items"),
        pytest.param("1. -     * literal\n", id="indented-code-opening-nested-items"),
        pytest.param("- > ```text\n  > * literal\n  > ```\n", id="fence-opening-a-quoted-item"),
        pytest.param("- >     * literal\n", id="indented-code-opening-a-quoted-item"),
        pytest.param("- Item\n\n  >     * literal\n", id="indented-code-quoted-in-an-item"),
        pytest.param("- Item\n\n>     * literal\n", id="indented-code-quoted-after-a-list"),
    ],
)
def test_code_in_a_list_item_or_a_block_quote_is_not_prose(code: str, html: bool) -> None:
    lines = prose(f"{code}\n* item\n", html=html)
    assert [line for line in lines if "literal" in line] == []
    assert "* item" in lines


@pytest.mark.parametrize("html", [False, True], ids=["github", "pandoc"])
@pytest.mark.parametrize(
    "block",
    [
        pytest.param("# Heading", id="heading"),
        pytest.param("Heading\n=======", id="setext-heading"),
        pytest.param("- - -", id="thematic-break"),
        pytest.param("Text\n```\ncode\n```", id="fence"),
        pytest.param("Text\n<pre>code</pre>", id="html-block"),
        pytest.param("| A | B |\n|---|---|\n| 1 | 2 |", id="pipe-table"),
    ],
)
def test_indented_code_can_follow_a_block_without_a_blank_line(block: str, html: bool) -> None:
    assert "    * literal" not in prose(f"{block}\n    * literal\n", html=html)


@pytest.mark.parametrize("html", [False, True], ids=["github", "pandoc"])
def test_a_code_block_ends_with_its_block_quote(html: bool) -> None:
    assert "* item" in prose("> ```\n> code\n\n* item\n", html=html)


@pytest.mark.parametrize("html", [False, True], ids=["github", "pandoc"])
@pytest.mark.parametrize(
    "line",
    [
        # How CommonMark, and Pandoc's writers, put indented code after a list.
        pytest.param("<!-- -->", id="comment"),
        pytest.param("```\ncode\n```", id="fence"),
    ],
)
def test_a_fence_or_a_comment_at_the_margin_ends_a_list(line: str, html: bool) -> None:
    assert "    * literal" not in prose(f"- Item\n\n{line}\n\n    * literal\n", html=html)


@pytest.mark.parametrize(
    ("markdown", "expected"),
    [
        pytest.param("Text\n>     code\n", ["Text"], id="block-quote"),
        pytest.param("Text\n- Item\n\n    more\n", ["Text", "- Item", "    more"], id="list-item"),
        # Of numbered items, only one with the number 1 can follow text.
        pytest.param("Text in\n2019. Then\n\n    code\n", ["Text in", "2019. Then"], id="number"),
        pytest.param("[^1]: Note\n\n    more\n", ["[^1]: Note", "    more"], id="footnote"),
    ],
)
def test_text_is_read_in_what_holds_it(markdown: str, expected: list[str]) -> None:
    assert prose(markdown) == expected


@pytest.mark.parametrize(
    ("markdown", "github", "pandoc"),
    [
        pytest.param("Text\n>     code\n", ["Text"], ["Text", ">     code"], id="block-quote"),
        pytest.param(
            "Text\n- Item\n\n    code\n",
            ["Text", "- Item", "    code"],
            ["Text", "- Item"],
            id="list",
        ),
    ],
)
def test_pandoc_reads_a_block_quote_or_a_list_after_paragraph_text_as_text(
    markdown: str, github: list[str], pandoc: list[str]
) -> None:
    assert prose(markdown) == github
    assert prose(markdown, html=True) == pandoc


@pytest.mark.parametrize(
    "tag",
    [
        pytest.param('<div class="note">', id="div-start-tag"),
        pytest.param('<div\n  class="note">', id="div-start-tag-over-lines"),
        pytest.param("<div>Text</div>", id="div"),
        pytest.param("Text</p>", id="block-end-tag"),
    ],
)
def test_pandoc_ends_a_block_at_a_div_start_tag_or_an_end_tag(tag: str) -> None:
    assert "    * literal" not in prose(f"{tag}\n    * literal\n", html=True)


def test_pandoc_starts_a_block_after_another_lone_start_tag_without_its_indentation() -> None:
    assert "    Text" in prose("<details>\n    Text\n</details>\n", html=True)
    assert "-     * literal" not in prose("<details>\n-     * literal\n</details>\n", html=True)


def test_comments_and_quoted_code_are_not_prose() -> None:
    lines = prose("<!--\n* literal\n-->\n\n> ```\n> + literal\n> ```\n\n> + item\n")
    assert "* literal" not in lines
    assert "> + literal" not in lines
    assert "> + item" in lines


@pytest.mark.parametrize(
    "html",
    [
        pytest.param('<div\n class="literal">\n* literal\n</div>', id="multiline-tag"),
        pytest.param('<script>\nconst example = "<script>";\n</script>', id="script-text"),
        pytest.param('<widget value="x" />', id="self-closing"),
        pytest.param("A literal `", id="unclosed-backtick"),
        pytest.param("Code:\n\n    <?php\n    * literal", id="indented-code-opening-html"),
    ],
)
def test_prose_resumes_after_raw_html_and_unclosed_code(html: str) -> None:
    lines = prose(html + "\n\n+ item\n")
    assert "* literal" not in lines
    assert "+ item" in lines
