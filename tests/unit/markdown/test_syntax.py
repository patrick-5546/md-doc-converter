"""Which Markdown lines are prose, which the cleanup steps may edit: not code or raw HTML."""

from __future__ import annotations

import pytest

from md_doc_converter.markdown import syntax as _syntax


def prose(text: str) -> list[str]:
    lines = text.splitlines()
    return [lines[index] for index in sorted(_syntax.markdown_prose_lines(text))]


def test_only_markdowns_line_endings_split_lines() -> None:
    text = "a\u2028# b\fc\r\nd\re\n\nf"
    assert _syntax.split_lines(text) == ["a\u2028# b\fc", "d", "e", "", "f"]
    assert "".join(_syntax.split_lines(text, keepends=True)) == text
    assert _syntax.split_lines("") == []


SPAN = "<span>&#36;</span>"


@pytest.mark.parametrize(
    ("text", "written"),
    [
        (r"\$x\$", rf"{SPAN}x\$"),
        (r"from \$x\$ to \$y\$", rf"from {SPAN}x\$ to {SPAN}y\$"),
        (r"between \$5 and 10\$.", rf"between {SPAN}5 and 10\$."),
        (r"(\$a\$)", rf"({SPAN}a\$)"),
        (r"**b**\$a\$", rf"**b**{SPAN}a\$"),
        (r"\$a \$b\$", rf"\$a {SPAN}b\$"),
        (r"a \$\$x\$\$ b", rf"a {SPAN}{SPAN}x\$\$ b"),
        (r"| a | \$a\$ |", rf"| a | {SPAN}a\$ |"),
    ],
)
def test_a_dollar_sign_that_github_reads_as_math_gets_a_span(text: str, written: str) -> None:
    """GitHub's Markdown API reads math in each text, and none in what is written."""
    assert _syntax.literal_dollars(text) == written


@pytest.mark.parametrize(
    "text",
    [
        r"\$5 and \$10",
        r"sum \$A\$1 to \$B\$2",
        r'set "\$a" to "\$b"',
        r"US\$5 or 6\$",
        r"a \$ b\$",
        "\\$a\nb\\$",
        r"`\$x\$`",
        r"\$5 for $`x`$",
        # The span would end the address, which GitHub links.
        r"https://a.example/(\$x\$)",
    ],
)
def test_a_dollar_sign_that_github_shows_as_typed_gets_no_span(text: str) -> None:
    assert _syntax.literal_dollars(text) == text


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
        pytest.param("[^1]:\n    ```text\n    * literal\n    ```\n", id="fence-in-a-footnote"),
    ],
)
def test_code_in_a_list_item_a_block_quote_or_a_footnote_is_not_prose(code: str) -> None:
    lines = prose(f"{code}\n* item\n")
    assert [line for line in lines if "literal" in line] == []
    assert "* item" in lines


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
def test_indented_code_can_follow_a_block_without_a_blank_line(block: str) -> None:
    assert "    * literal" not in prose(f"{block}\n    * literal\n")


@pytest.mark.parametrize(
    "code",
    [
        pytest.param("> ```\n> code", id="block-quote"),
        pytest.param("- ```\n  code", id="list-item"),
    ],
)
def test_a_code_block_ends_with_what_holds_it(code: str) -> None:
    assert "* item" in prose(f"{code}\n\n* item\n")


@pytest.mark.parametrize(
    "line",
    [
        # How CommonMark, and Pandoc's writers, put indented code after a list.
        pytest.param("<!-- -->", id="comment"),
        pytest.param("```\ncode\n```", id="fence"),
    ],
)
def test_a_fence_or_a_comment_at_the_margin_ends_a_list(line: str) -> None:
    assert "    * literal" not in prose(f"- Item\n\n{line}\n\n    * literal\n")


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


@pytest.mark.parametrize(
    "text",
    [
        pytest.param("A ` here\n- B ` there\n", id="list-item"),
        pytest.param("A ` here\n# B ` there\n", id="heading"),
        pytest.param("A ` here\n> B ` there\n", id="block-quote"),
        pytest.param("| A ` here |\n| --- |\n| B |\n| C ` there |\n", id="table-row"),
    ],
)
def test_a_code_span_ends_with_its_block(text: str) -> None:
    assert _syntax.transform_outside_code(text, str.upper) == text.upper()
