"""The Markdown for Azure DevOps Wiki: its links to headings and its footnotes."""

from __future__ import annotations

import pytest

from md_doc_converter.converters.docx import navigation as _navigation
from md_doc_converter.converters.docx import reference as _reference
from md_doc_converter.converters.docx.diagnostics import TransformReport


@pytest.mark.parametrize(
    ("title", "identifier"),
    [
        pytest.param("What's new?", "what's-new%3F", id="question-mark"),
        pytest.param("Wait...", "wait...", id="periods"),
        pytest.param("A & B", "a-%26-b", id="ampersand"),
        pytest.param("**Bold** text", "**bold**-text", id="bold"),
        pytest.param("Résumé_2 a-b", "r%C3%A9sum%C3%A9_2-a-b", id="letters"),
        pytest.param("4. Setup", "%34.-setup", id="number-and-period"),
        pytest.param("2026 plans", "%32026-plans", id="number-and-space"),
        pytest.param("7", "%37", id="number"),
        pytest.param("4) Setup", "%34)-setup", id="number-and-parenthesis"),
        pytest.param("3V3 rail", "3v3-rail", id="digit-in-a-word"),
        pytest.param("12345678901", "12345678901", id="more-digits-than-a-work-item"),
    ],
)
def test_azure_devops_wiki_makes_an_id_of_a_headings_text_as_written(
    title: str, identifier: str
) -> None:
    assert _navigation.azure_devops_id(title) == identifier


def linked(markdown: str, pandoc: str) -> tuple[str, list[str]]:
    """*markdown* with its links to headings written for Azure DevOps Wiki, and the findings."""
    report = TransformReport()
    page = _reference.pandoc_html(markdown, pandoc)
    return _navigation.link_for_azure_devops(markdown, page, report), report.findings


def test_a_link_that_azure_devops_wiki_takes_for_a_work_item_is_rewritten(pandoc: str) -> None:
    headings = "# 4. Setup\n\n# 2026 plans\n\n# 3V3 rail\n\n"
    markdown = (
        f"{headings}[Setup](#4-setup) [Plans](#2026-plans) [Rail](#3v3-rail)\n\n"
        '<table><tr><td><a href="#2026-plans">Plans</a></td></tr></table>\n'
    )
    assert linked(markdown, pandoc) == (
        (
            f"{headings}[Setup](#%34.-setup) [Plans](#%32026-plans) [Rail](#3v3-rail)\n\n"
            '<table><tr><td><a href="#%32026-plans">Plans</a></td></tr></table>\n'
        ),
        [],
    )


def test_repeated_headings_are_told_apart_only_as_azure_devops_wiki_tells_them(
    pandoc: str,
) -> None:
    headings = "# Overview\n\n# Overview\n\n# To do?\n\n# To do?\n\n# Reset!\n\n# Reset\n\n"
    markdown = (
        f"{headings}[First](#overview) [Second](#overview-1) [Third](#to-do) [Fourth](#to-do-1) "
        "[With a mark](#reset) [Without](#reset-1)\n"
    )
    shared = "cannot work on Azure DevOps Wiki, where the heading shares its ID with an earlier one"
    # Azure DevOps Wiki leads #reset to the last heading, which is #reset-1 on GitHub.
    assert linked(markdown, pandoc) == (
        (
            f"{headings}[First](#overview) [Second](#overview-1) [Third](#to-do%3F) "
            "[Fourth](#to-do-1) [With a mark](#reset!) [Without](#reset)\n"
        ),
        [f"Link 'Second' to #overview-1 {shared}", f"Link 'Fourth' to #to-do-1 {shared}"],
    )


def test_other_links_stay_for_azure_devops_wiki(pandoc: str) -> None:
    markdown = (
        '# Overview\n\n# Résumé\n\n# ctrl_en_q\n\n<a id="here!"></a>Text[^1]\n\n'
        "[Anchor](#here!) [Page](other.md#whats-new) [Web](https://example.test/#a--b) "
        "[Résumé](#r%C3%A9sum%C3%A9) [Enable](#ctrl_en_q) [Top](#)\n\n"
        "[^1]: A note.\n"
    )
    assert linked(markdown, pandoc) == (markdown, [])


def test_links_to_headings_are_written_with_the_ids_of_azure_devops_wiki(pandoc: str) -> None:
    code = '`[News](#whats-new)`\n\n```text\n[News](#whats-new)\n<a href="#wait">\n```\n'
    markdown = (
        "# What's new?\n\n# Wait...\n\n# Reset (cold)\n\n# a) First\n\n# A & **B**\n\n# Plain\n\n"
        '[News](#whats-new) and [`Wait`](#wait "Now") \\[News\\](#whats-new)\n\n'
        "| [Cold](#reset-cold) | [First](#a-first) |\n| --- | --- |\n"
        "| [Both](#a--b) | [Page](other.md#wait) |\n\n"
        '<table>\n<tr>\n<td><a href="#a-first">First</a> [News](#whats-new)</td>'
        "\n</tr>\n</table>\n\n" + code
    )
    assert linked(markdown, pandoc) == (
        "# What's new?\n\n# Wait...\n\n# Reset (cold)\n\n# a) First\n\n# A & **B**\n\n# Plain\n\n"
        '[News](#what\'s-new%3F) and [`Wait`](#wait... "Now") \\[News\\](#whats-new)\n\n'
        "| [Cold](#reset-(cold)) | [First](#a\\)-first) |\n| --- | --- |\n"
        "| [Both](#a-%26-**b**) | [Page](other.md#wait) |\n\n"
        '<table>\n<tr>\n<td><a href="#a)-first">First</a> [News](#whats-new)</td>'
        "\n</tr>\n</table>\n\n" + code,
        [],
    )


def test_footnotes_are_superscripts_and_text_on_azure_devops_wiki() -> None:
    markdown = (
        "# Title[^1]\n\n"
        "Text[^2] and[^1] `[^1]` \\[^1\\] $x[^2]$.\n\n"
        "<table><tr><td>Cell[^12]</td></tr></table>\n\n"
        "[^1]: First.\n\n"
        "    More, see[^2].\n\n"
        "[^2]: - Item\n    - Item\n\n"
        "[^12]: ```text\n    [^1]: code\n    ```\n"
    )
    assert _navigation.notes_for_azure_devops(markdown) == (
        "# Title<sup>1</sup>\n\n"
        "Text<sup>2</sup> and<sup>1</sup> `[^1]` \\[^1\\] $x[^2]$.\n\n"
        "<table><tr><td>Cell<sup>12</sup></td></tr></table>\n\n"
        "---\n\n"
        "<sup>1</sup> First.\n\n"
        "More, see<sup>2</sup>.\n\n"
        "<sup>2</sup>\n\n- Item\n- Item\n\n"
        "<sup>12</sup>\n\n```text\n[^1]: code\n```\n"
    )


def test_a_page_without_footnotes_stays_as_it_is_for_azure_devops_wiki() -> None:
    markdown = "Typed \\[^1\\]\n\n```text\n[^1]: code\n```\n"
    assert _navigation.notes_for_azure_devops(markdown) == markdown
