"""Random text that Markdown could read as markup keeps every character through docx-to-md."""

from __future__ import annotations

import re
import tempfile
import unicodedata
from pathlib import Path

from hypothesis import given, settings
from hypothesis import strategies as st

from md_doc_converter import pandoc as _pandoc
from md_doc_converter.converters.docx import pipeline as _pipeline
from md_doc_converter.converters.docx import reference as _reference
from md_doc_converter.converters.docx import tree as _tree
from tests.support.docx import cell, numbered, numbering_xml, paragraph, row, table, write_docx

# GitHub shows an emoji for a code such as :smile: even if it is escaped.
READER = f"{_reference.DOCX_READER}-emoji"
# Markup, pieces of it, and characters beside which it can start or end.
PIECES = st.sampled_from(
    [
        *"*_`~$|\\[]()<>#+-=!:&^{}\"'.,;/@%",
        *("**", "__", "~~", "``", "```", "$$", "---", "===", "![", "](", "]:", "[^1]", "[x]"),
        *("1.", "2)", "- ", "+ ", "# ", "> ", "| ", " |", "&amp;", "&#35;", "<b>", "</b>", "<br>"),
        *("<!--", "-->", "https://a.example/b_c", "www.a.example", "me@a.example", ":smile:"),
        *("word", "a", "B", "7", "snake_case", "é", "漢", "“", "—", " ", " ", " "),
    ]
)
# Each text repeats a few of them, since much markup takes two of a kind.
TEXT = (
    st.lists(PIECES, min_size=1, max_size=2)
    .flatmap(lambda few: st.lists(st.sampled_from([*few, *few, "a", " "]), min_size=3, max_size=9))
    .map(lambda pieces: re.sub(r" +", " ", "".join(pieces)).strip())
    # Typed angle brackets around an address are lost (#128).
    .filter(lambda text: text and not re.search(r"<\S+(?:@|://)\S+>", text))
)


def texts_of(blocks: list[_tree.JSONValue]) -> list[str]:
    """The text of each paragraph, list item and table cell in *blocks*, in order."""
    return [
        unicodedata.normalize("NFC", _tree.stringify(element["c"]).strip())
        for element in _tree.walk(blocks)
        if element["t"] in {"Para", "Plain"}
    ]


# Each example runs Pandoc several times.
@settings(max_examples=settings().max_examples // 10)
@given(
    paragraphs=st.lists(TEXT, min_size=8, max_size=8),
    items=st.lists(TEXT, min_size=4, max_size=4),
    cells=st.lists(TEXT, min_size=8, max_size=8),
)
def test_random_text_reads_back_as_typed(
    pandoc: str, paragraphs: list[str], items: list[str], cells: list[str]
) -> None:
    body = [
        *(paragraph(text) for text in paragraphs),
        *(numbered(text) for text in items),
        paragraph("Between."),
        table(*(row(cell(text), header=index == 0) for index, text in enumerate(cells)), columns=1),
    ]
    with tempfile.TemporaryDirectory() as folder:
        source = Path(folder) / "random.docx"
        write_docx(source, body, extras={"word/numbering.xml": numbering_xml()})
        _pipeline.convert_docx(source)
        markdown = source.with_suffix(".md").read_text(encoding="utf-8")
    blocks = _pandoc.parse_markdown(markdown, reader=READER, pandoc=pandoc).blocks
    assert texts_of(blocks) == [*paragraphs, *items, "Between.", *cells], markdown
