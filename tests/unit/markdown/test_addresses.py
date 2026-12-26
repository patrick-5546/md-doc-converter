"""The bare web and e-mail addresses that rendering links, as GitHub does."""

from __future__ import annotations

import json

import pytest

from md_doc_converter.markdown.document import MarkdownDocument


def links(markdown: str) -> list[tuple[str, str]]:
    """The text and the target of each link in the page *markdown*."""
    document = MarkdownDocument(markdown)
    document.link_addresses()
    found: list[tuple[str, str]] = []

    def visit(value: object) -> None:
        if isinstance(value, list):
            for item in value:
                visit(item)
        elif isinstance(value, dict):
            if value.get("t") == "Link":
                _attributes, text, (target, _title) = value["c"]
                found.append(("".join(item.get("c", " ") for item in text), target))
            for item in value.values():
                visit(item)

    visit(json.loads(json.dumps(document.ast["blocks"])))
    return found


@pytest.mark.parametrize(
    ("markdown", "address", "target"),
    [
        pytest.param("See https://a.test/x_y.", "https://a.test/x_y", None, id="web"),
        pytest.param("Link:https://a.test", "https://a.test", None, id="after-a-colon"),
        pytest.param("(https://a.test/x_(y))", "https://a.test/x_(y)", None, id="parentheses"),
        pytest.param("**www.a.test**, or", "www.a.test", "http://www.a.test", id="www"),
        pytest.param("ask me@a.test.", "me@a.test", "mailto:me@a.test", id="e-mail"),
        pytest.param(r"\<me@a.test\>", "me@a.test", "mailto:me@a.test", id="typed-brackets"),
        pytest.param("https://a.test/x.<br>Next", "https://a.test/x", None, id="before-a-tag"),
        pytest.param("# At https://a.test", "https://a.test", None, id="heading"),
        pytest.param("| A |\n| --- |\n| https://a.test |", "https://a.test", None, id="table"),
        pytest.param("x[^1]\n\n[^1]: https://a.test", "https://a.test", None, id="footnote"),
        pytest.param(
            '<a id="b"></a>https://a.test', "https://a.test", None, id="after-an-html-anchor"
        ),
    ],
)
def test_a_bare_address_becomes_a_link(markdown: str, address: str, target: str | None) -> None:
    assert links(markdown) == [(address, target or address)]


@pytest.mark.parametrize(
    "markdown",
    [
        pytest.param("`https://a.test`", id="code"),
        pytest.param("    https://a.test", id="code-block"),
        pytest.param("![https://a.test](pic.png)", id="alt-text"),
        pytest.param('<a href="#b">https://a.test and *me@a.test*</a>', id="html-link"),
        pytest.param("path/www.a.test and x@y", id="no-address"),
    ],
)
def test_no_other_text_becomes_a_link(markdown: str) -> None:
    assert links(markdown) == []


def test_a_links_own_text_is_not_linked_again() -> None:
    assert links("[www.a.test](https://b.test)") == [("www.a.test", "https://b.test")]
