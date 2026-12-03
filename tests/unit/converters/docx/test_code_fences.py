"""What the converter writes around Pandoc's GFM writer: code fences that no line of their code
closes, and escaped link titles."""

from __future__ import annotations

import json

import pytest

from md_doc_converter.converters.docx import reference as _reference
from md_doc_converter.pandoc import JSONValue


def link(title: str, *, image: bool = False) -> dict[str, JSONValue]:
    target: list[JSONValue] = ["https://example.test/a", title]
    return {
        "t": "Image" if image else "Link",
        "c": [["", [], []], [{"t": "Str", "c": "x"}], target],
    }


@pytest.mark.parametrize(
    ("text", "info", "expected"),
    [
        pytest.param("x = 1", "text", "```text\nx = 1\n```", id="plain"),
        pytest.param("", "text", "```text\n```", id="empty"),
        pytest.param("a\n```\nb", "", "````\na\n```\nb\n````", id="fence-line"),
        pytest.param(
            "   ````js\nb", "text", "`````text\n   ````js\nb\n`````", id="fence-line-indented-three"
        ),
        pytest.param(
            "    ```\nindented four",
            "text",
            "```text\n    ```\nindented four\n```",
            id="line-indented-four",
        ),
        pytest.param("inline ``` run", "text", "```text\ninline ``` run\n```", id="inline-run"),
    ],
)
def test_fence_outlasts_any_backtick_run_that_starts_a_line(
    text: str, info: str, expected: str
) -> None:
    assert _reference.code_fence(text, info) == expected


def test_titles_escape_backslashes_double_quotes_and_ampersands() -> None:
    nested: JSONValue = {
        "t": "Link",
        "c": [["", [], []], [link('in "x"', image=True)], ["u", "a&b\\"]],
    }
    assert _reference.escape_link_titles([link('say "hi"'), link(""), nested]) == [
        link('say \\"hi\\"'),
        link(""),
        {
            "t": "Link",
            "c": [["", [], []], [link('in \\"x\\"', image=True)], ["u", "a&amp;b\\\\"]],
        },
    ]


def test_pandoc_writes_titles_that_read_back_unchanged(pandoc: str) -> None:
    titles = ['say "hi"', "ends\\", "back\\slash", "paren (x)", "it's", "<tag> & more"]
    document: JSONValue = {
        "pandoc-api-version": [1, 23, 1],
        "meta": {},
        "blocks": [{"t": "Para", "c": [link(title), link(title, image=True)]} for title in titles],
    }
    written = _reference.run_command(
        [pandoc, "--from=json", "--to=gfm+raw_html", "--wrap=none"],
        "Link title writing",
        input_text=_reference.gfm_input(document),
    )
    reread = json.loads(json.dumps(_reference.markdown_ast(written, pandoc, "read").blocks))
    assert [[inline["c"][2][1] for inline in block["c"]] for block in reread] == [
        [title, title] for title in titles
    ]
