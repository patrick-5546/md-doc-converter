"""Markdown clean-up: escapes, lists, tables, whitespace, and duplicate headings."""

from __future__ import annotations

from unittest import mock

import pytest

from md_doc_converter import pandoc as _pandoc
from md_doc_converter.converters.docx import navigation as _navigation
from md_doc_converter.converters.docx import normalization as _normalization
from md_doc_converter.converters.docx import reference as _reference
from md_doc_converter.markdown.document import READER as _RENDER_READER


def test_signal_identifier_escapes_are_removed_only_from_prose(pandoc: str) -> None:
    text = (
        r"Signal \_ctl_s_ready and \_x." + "\n\n"
        r"Inline `\_ctl_s_ready` stays literal." + "\n\n"
        "```text\n" + r"\_ctl_s_ready" + "\n```\n\n"
        "<pre>" + r"\_ctl_s_ready" + "</pre>\n\n"
        "    " + r"\_ctl_s_ready" + "\n\n"
        r"\_literal\_ and **bold** stay unchanged." + "\n"
    )
    assert _normalization.simplify_identifier_escapes(text, pandoc) == text.replace(
        r"Signal \_ctl_s_ready and \_x.", "Signal _ctl_s_ready and _x."
    )


def test_identifier_escape_stays_when_needed_to_prevent_emphasis(pandoc: str) -> None:
    text = r"\_ctl_s_ready and a closing_" + "\n"
    assert _normalization.simplify_identifier_escapes(text, pandoc) == text


def test_literal_backslash_before_identifier_is_unchanged(monkeypatch: pytest.MonkeyPatch) -> None:
    text = r"Literal \\\_ctl_s_ready" + "\n"
    command = mock.Mock()
    monkeypatch.setattr(_reference, "run_command", command)
    assert _normalization.simplify_identifier_escapes(text, "pandoc") == text
    command.assert_not_called()


def test_compact_table_formatting_preserves_literal_regions() -> None:
    table_text = (
        "| Name   | Details  |\n|:------:|---------:|\n"
        "| A \\| B | first    |\n| :---:  | ---:     |\n"
    )
    literal = (
        "```\n" + table_text + "```\n\n"
        "<table><tr><td>\n| keep   | spaces   |\n</td></tr></table>\n\n"
        "    | indented  | code   |\n"
    )
    assert (
        _normalization.compact_markdown_tables(table_text + "\n" + literal)
        == "| Name | Details |\n| --- | --- |\n| A \\| B | first |\n| :---: | ---: |\n\n" + literal
    )


def test_final_newline_only() -> None:
    assert _normalization.normalize_final_newline("content  \n\n") == "content  \n"


def test_each_tilde_of_an_escaped_run_is_escaped_outside_code() -> None:
    # Pandoc's escape of ~~, which GitHub reads as ~ and the strikethrough of "old~".
    text = (
        r"A \~~old\~~ word and \~~~ three." + "\n\n"
        r"| \~~cell\~~ | `a\~~b` |" + "\n\n"
        "```text\n" + r"\~~code" + "\n```\n"
    )
    assert _normalization.escape_tilde_runs(text) == (
        r"A \~\~old\~\~ word and \~\~\~ three." + "\n\n"
        r"| \~\~cell\~\~ | `a\~~b` |" + "\n\n"
        "```text\n" + r"\~~code" + "\n```\n",
        5,
    )


def test_ordered_list_markers_get_one_space() -> None:
    text = "1.  Alpha\n\n    continued\n\n2)   Beta\n\n10. Ten\n    1.  Nested\n> 3.  Quoted\n"
    assert _normalization.normalize_ordered_list_spacing(text) == (
        "1. Alpha\n\n   continued\n\n2) Beta\n\n10. Ten\n    1. Nested\n> 3. Quoted\n",
        4,
    )


def test_an_items_other_lines_move_left_with_its_content() -> None:
    text = (
        "1.  Alpha\n\n    More about alpha.\n\n    1.  Nested\n\n        Nested more.\n\n"
        "    ```\n    code\n\n      indented code\n    ```\n\nAfter the list.\n\n"
        "> 2.   Quoted\n>\n>      Quoted more.\n>\n> Quoted paragraph.\n"
    )
    expected = (
        "1. Alpha\n\n   More about alpha.\n\n   1. Nested\n\n      Nested more.\n\n"
        "   ```\n   code\n\n     indented code\n   ```\n\nAfter the list.\n\n"
        "> 2. Quoted\n>\n>    Quoted more.\n>\n> Quoted paragraph.\n"
    )
    assert _normalization.normalize_ordered_list_spacing(text) == (expected, 3)


@pytest.mark.parametrize(
    "reader",
    [
        pytest.param(_reference.DOCX_READER, id="docx-to-md"),
        pytest.param(_RENDER_READER, id="md-to-html"),
    ],
)
def test_an_items_other_paragraphs_stay_paragraphs_for_both_readers(
    pandoc: str, reader: str
) -> None:
    # Pandoc's writer indents a nested item's later paragraph to the item's text, four columns
    # past its marker. md-to-html's reader reads a paragraph indented past the text of an item
    # whose marker has one space after it as code, and GitHub's reader as a paragraph.
    written = "7.  Alpha\n\n    More about alpha.\n\n    7.  Nested\n\n        Nested more.\n"
    normalized, _count = _normalization.normalize_ordered_list_spacing(written)

    html = _pandoc.run(normalized, f"--from={reader}", "--to=html", pandoc=pandoc, description="")

    assert "<pre>" not in html
    assert "<p>Nested more.</p>" in html


def test_ordered_list_spacing_leaves_literal_regions_and_code_items() -> None:
    text = "```\n1.  literal\n```\n\n<div>\n\n2.  literal\n</div>\n\n    3.  code\n\n4.     code\n"
    assert _normalization.normalize_ordered_list_spacing(text) == (text, 0)


# Neither an autolink, which is no HTML tag, nor an inline tag that text follows on its line
# starts a raw HTML block.
@pytest.mark.parametrize(
    "link",
    [
        pytest.param("<https://example.test/spec>", id="url-autolink"),
        pytest.param("<a@example.test>", id="e-mail-autolink"),
        pytest.param("<b>Bold</b> text", id="inline-html"),
    ],
)
def test_lines_after_an_autolink_paragraph_are_still_normalized(link: str) -> None:
    text = f"{link}\n\n| A   | B |\n|-----|---|\n| one | 2 |\n\n1.  Step\n"
    assert (
        _normalization.compact_markdown_tables(text)
        == f"{link}\n\n| A | B |\n| --- | --- |\n| one | 2 |\n\n1.  Step\n"
    )
    assert _normalization.normalize_ordered_list_spacing(text) == (
        text.replace("1.  Step", "1. Step"),
        1,
    )


def test_trailing_whitespace_is_trimmed_outside_code_and_html() -> None:
    literal = "```\nliteral  \n```\n\n<div>\ncell \u00a0\n</div>\n\n    code  \n"
    assert _normalization.trim_trailing_whitespace(
        "Text \xa0\n\n- Item\xa0\n-  \n- Last\n\n### \n\n" + literal
    ) == ("Text\n\n- Item\n-\n- Last\n\n###\n\n" + literal, 4)


def test_trailing_whitespace_keeps_line_breaks_and_backslashes() -> None:
    text = "First line  \nsecond line\n\nEscaped \\ \n\n\u00a0\n\nLast  \n"
    assert _normalization.trim_trailing_whitespace(text) == (
        "First line  \nsecond line\n\nEscaped \\ \n\n\xa0\n\nLast\n",
        1,
    )


def test_qualification_keeps_levels_periods_and_anchors() -> None:
    text = (
        '# Chapter.\n\n### Gap.\n\n## One.\n\n<a id="_A"></a>\n\n'
        '#### Flow.\n\n## Two.\n\n<a id="_B"></a>\n\n#### Flow.\n'
    )
    result, changes = _navigation.qualify_duplicate_headings(text)
    assert "### Gap." in result
    assert "#### One. - Flow." in result
    assert "#### Two. - Flow." in result
    assert '<a id="_A"></a>' in result
    assert '<a id="_B"></a>' in result
    assert len(changes) == 2


def test_identical_ancestry_uses_occurrences() -> None:
    result, changes = _navigation.qualify_duplicate_headings("# Same.\n\n# Same.\n")
    assert len(changes) == 2
    assert "# Same. - occurrence 1" in result
    assert "# Same. - occurrence 2" in result


def test_qualification_compares_visible_titles_and_keeps_inline_format() -> None:
    content = "# One\n\n## **Flow.**\n\n# Two\n\n## Flow.\n"
    result, changes = _navigation.qualify_duplicate_headings(content)
    assert len(changes) == 2
    assert "## One - **Flow.**" in result
    assert "## Two - Flow." in result


def test_qualification_compares_the_text_of_escaped_angle_brackets_and_code() -> None:
    # An HTML tag shows no text of its own; escaped angle brackets and code do.
    text = (
        "# A\n\n## Set \\<speeds>\n\n## Use `<a>`\n\n## H<sub>2</sub>O\n\n"
        "# B\n\n## Set \\<modes>\n\n## Use `<b>`\n\n## H2O\n"
    )
    result, changes = _navigation.qualify_duplicate_headings(text)
    assert result == text.replace("## H<sub>", "## A - H<sub>").replace("## H2O", "## B - H2O")
    assert len(changes) == 2


def test_qualification_cannot_create_title_collisions() -> None:
    text = (
        "# Parent\n\n## Flow\n\n# Other\n\n## Flow\n\n"
        "# Parent - Flow\n\n# Parent - Flow - occurrence 1\n"
    )
    result, _changes = _navigation.qualify_duplicate_headings(text)
    titles = [
        _normalization.heading_reference_key(title)
        for _level, title in _normalization.markdown_heading_lines(result).values()
    ]
    assert len(titles) == len(set(titles))


def test_qualification_does_not_change_other_editorial_content() -> None:
    text = (
        "# Title.\n\n### Gap.\n\n**1)**\n\nNext paragraph.\n\n"
        "**Closed.**\n\n# Contents\n\nOriginal index\n"
    )
    assert _navigation.qualify_duplicate_headings(text) == (text, [])


def test_heading_parser_ignores_fences_html_and_indented_examples() -> None:
    text = "    # Code\n\n# Real\n\n```\n# Code\n```\n<table>\n# Cell\n</table>\n"
    assert _normalization.markdown_heading_lines(text) == {2: (1, "Real")}


def test_heading_parser_reads_marker_only_headings() -> None:
    text = "# A\n\n##\n\n### \n\n#5 not a heading\n\n#\tTab\n"
    assert _normalization.markdown_heading_lines(text) == {
        0: (1, "A"),
        2: (2, ""),
        4: (3, ""),
        8: (1, "Tab"),
    }


def test_qualification_skips_empty_headings_and_their_titles() -> None:
    empty = "# One\n\n##\n\n# Two\n\n##\n\n"
    text = empty + "# A\n\n## X\n\n##\n\n### Flow\n\n# B\n\n## Flow\n"
    result, changes = _navigation.qualify_duplicate_headings(text)
    assert result == empty + "# A\n\n## X\n\n##\n\n### A - Flow\n\n# B\n\n## B - Flow\n"
    assert len(changes) == 2


def test_brackets_and_cell_numbers_lose_their_escapes(pandoc: str) -> None:
    text = (
        r"Bits \[3:0\] of reg\[7\], an \[ alone, and \[e\]: mid-line." + "\n\n"
        "| Field | Steps |\n| --- | --- |\n"
        r"| ctrl\[1:0\] | 1\. first<br>2. second |" + "\n"
    )
    expected = (
        "Bits [3:0] of reg[7], an [ alone, and [e]: mid-line.\n\n"
        "| Field | Steps |\n| --- | --- |\n"
        "| ctrl[1:0] | 1. first<br>2. second |\n"
    )
    assert _normalization.drop_unneeded_escapes(text, pandoc) == (expected, 10)


def test_angle_brackets_lose_the_escapes_that_nothing_needs(pandoc: str) -> None:
    text = (
        r"A \<name\> field, a \</b\> tag, x \<= 4, a -\> b, \<-\> and \<\>." + "\n\n"
        "| Op | Note |\n| --- | --- |\n"
        r"| a \<\< 2 | \> b |" + "\n"
    )
    expected = (
        r"A \<name> field, a \</b> tag, x <= 4, a -> b, <-> and <>." + "\n\n"
        "| Op | Note |\n| --- | --- |\n"
        "| a << 2 | > b |\n"
    )
    assert _normalization.drop_unneeded_escapes(text, pandoc) == (expected, 11)


def test_angle_brackets_that_could_start_markup_stay_escaped(pandoc: str) -> None:
    # A tag, a comment, a processing instruction, a block quote, and an e-mail autolink, which
    # a < and a > make only together.
    text = (
        r"Kept: \<open, \<!-- and \<?x." + "\n\n"
        r"\> not a quote" + "\n\n"
        r"- \> an item" + "\n\n"
        r"Mail \<1a@b.co\> about \[3:0\]." + "\n"
    )
    assert _normalization.drop_unneeded_escapes(text, pandoc) == (
        text.replace(r"\[3:0\]", "[3:0]"),
        2,
    )


def test_stars_underscores_pipes_and_hashes_lose_the_escapes_that_nothing_needs(
    pandoc: str,
) -> None:
    text = (
        r"a \* b, a\|b, see \#tag and a_b\_ here." + "\n\n"
        r"Total: 5 \* 3 → 15." + "\n\n"
        "| Op | Note |\n| --- | --- |\n"
        r"| a\|b | 2 \* 3 |" + "\n"
    )
    expected = (
        "a * b, a|b, see #tag and a_b_ here.\n\n"
        "Total: 5 * 3 → 15.\n\n"
        "| Op | Note |\n| --- | --- |\n"
        r"| a\|b | 2 * 3 |" + "\n"
    )
    assert _normalization.drop_unneeded_escapes(text, pandoc) == (expected, 6)


def test_stars_underscores_pipes_and_hashes_that_could_be_markup_stay_escaped(
    pandoc: str,
) -> None:
    # A list item, a heading, an Azure DevOps Wiki work item, two *s or _s, which emphasis or
    # markdownlint's reading of it could pair, and what GitHub reads differently from Pandoc:
    # a table that interrupts a paragraph, and a web address that it links with the escape in
    # it.
    text = (
        r"\* not an item and \#1" + "\n\n"
        r"\# not a heading" + "\n\n"
        r"5 \* 3 = 15 and 4 \* 2 = 8, x\_ and y\_" + "\n\n"
        "Lead\\\na\\|b\\\n-\\|-\n\n"
        r"see www.example.com/a_b\_ now" + "\n"
    )
    assert _normalization.drop_unneeded_escapes(text, pandoc) == (text, 0)


@pytest.mark.parametrize(
    "note",
    [
        pytest.param(r"\# of samples per run.", id="heading"),
        pytest.param(r"\* Estimated values.", id="list-item"),
    ],
)
def test_a_note_that_starts_like_a_heading_or_list_item_stays_escaped(
    note: str, pandoc: str
) -> None:
    # The text after "[^1]: " starts a line of the note, as the page shows it.
    text = r"Set bits \[3:0\] to idle and see \<speeds>.[^1]" + f"\n\n[^1]: {note}\n"
    assert _normalization.drop_unneeded_escapes(text, pandoc) == (
        text.replace(r"\[3:0\]", "[3:0]"),
        2,
    )


def test_brackets_markdownlint_could_read_as_links_stay_escaped(pandoc: str) -> None:
    text = (
        r"See \[a\](b), (x)\[y\], !\[i\] and \[c\]\[d\]." + "\n\n"
        r"- \[1:0\]: low bits" + "\n\n"
        r"Field x\[1:0\]." + "\n"
    )
    assert _normalization.drop_unneeded_escapes(text, pandoc) == (
        r"See \[a\](b), (x)\[y\], !\[i\] and [c]\[d\]." + "\n\n"
        r"- \[1:0\]: low bits" + "\n\n"
        "Field x[1:0].\n",
        4,
    )


def test_only_the_brackets_that_change_a_block_stay_escaped(pandoc: str) -> None:
    # md-to-html's reader links "[Overview]" to the heading.
    text = (
        "# Overview\n\n"
        r"See \[Overview\] for \[3:0\]." + "\n\n"
        "| Name | Bits |\n| --- | --- |\n"
        r"| \[Overview\] | \[3:0\] |" + "\n"
        r"| x\[1\] | 7\) |" + "\n"
    )
    assert _normalization.drop_unneeded_escapes(text, pandoc) == (
        "# Overview\n\n"
        r"See \[Overview\] for [3:0]." + "\n\n"
        "| Name | Bits |\n| --- | --- |\n"
        r"| \[Overview\] | [3:0] |" + "\n"
        "| x[1] | 7) |\n",
        7,
    )


def test_long_table_lines_do_not_keep_escapes(pandoc: str) -> None:
    # Pandoc gives a pipe table column widths when one of its lines is longer than 72
    # characters; neither the Wiki nor md-to-html uses them.
    long_row = r"| trace_src_sel_in\[7:0\] | I | \[15:0\] | Selects the trace source bus |"
    assert len(long_row) == 73
    text = "| Signal | I/O | Bits | Description |\n| --- | --- | --- | --- |\n" + long_row + "\n"
    assert _normalization.drop_unneeded_escapes(text, pandoc) == (
        text.replace("\\[", "[").replace("\\]", "]"),
        4,
    )


def test_brackets_that_only_pass_one_at_a_time_stay_escaped(pandoc: str) -> None:
    text = "a \\[b\nc\\](d)\n\n" + r"Bits \[3:0\]." + "\n"
    assert _normalization.drop_unneeded_escapes(text, pandoc) == (
        text.replace(r"\[3:0\]", "[3:0]"),
        2,
    )


def test_code_and_raw_html_keep_their_escapes(pandoc: str) -> None:
    text = (
        r"Inline `a\[0\]` stays; b\[0\] does not." + "\n\n"
        "```text\n" + r"c\[0\]" + "\n```\n\n"
        "<p>" + r"d\[0\]" + "</p>\n"
    )
    assert _normalization.drop_unneeded_escapes(text, pandoc) == (
        text.replace(r"b\[0\]", "b[0]"),
        2,
    )


def test_bit_notation_in_an_html_cell_does_not_define_a_link(pandoc: str) -> None:
    # md-to-html escapes "[1:0]:" at the start of an HTML cell before reading the page.
    text = (
        "<table>\n<tr>\n<td>[1:0]: mode</td>\n</tr>\n</table>\n\n"
        r"Field \[1:0\] selects the mode." + "\n"
    )
    assert _normalization.drop_unneeded_escapes(text, pandoc) == (
        text.replace(r"\[1:0\]", "[1:0]"),
        2,
    )


@pytest.mark.parametrize(
    "definition",
    [
        pytest.param("[x]: https://example.com", id="link-reference"),
        pytest.param("Noted[^x]\n\n[^x]: A note", id="footnote"),
    ],
)
def test_brackets_a_definition_elsewhere_would_read_stay_escaped(
    definition: str, pandoc: str
) -> None:
    caret = "^" if "^" in definition else ""
    text = f"See \\[{caret}x\\].\n\n{definition}\n"
    assert _normalization.drop_unneeded_escapes(text, pandoc) == (text, 0)


def test_page_is_unchanged_when_pandoc_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    text = r"Bits \[3:0\]." + "\n"
    error = _pandoc.PandocError("pandoc failed")
    monkeypatch.setattr(_pandoc, "parse_markdown", mock.Mock(side_effect=error))
    assert _normalization.drop_unneeded_escapes(text, "pandoc") == (text, 0)


def test_text_without_escapes_is_not_parsed(monkeypatch: pytest.MonkeyPatch) -> None:
    text = "Plain [x] text.\n"
    parse = mock.Mock()
    monkeypatch.setattr(_pandoc, "parse_markdown", parse)
    assert _normalization.drop_unneeded_escapes(text, "pandoc") == (text, 0)
    parse.assert_not_called()
