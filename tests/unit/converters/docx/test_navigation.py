"""The links to headings that work on GitHub but not on Azure DevOps Wiki, reported or rewritten."""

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


def reported(markdown: str, pandoc: str) -> list[str]:
    """What the report says of the links of *markdown* on Azure DevOps Wiki."""
    report = TransformReport()
    page = _reference.pandoc_html(markdown, pandoc)
    _navigation.report_azure_devops_links(markdown, page, report)
    return report.findings


def test_a_link_to_a_heading_with_another_id_on_azure_devops_wiki_is_reported(pandoc: str) -> None:
    markdown = (
        "# What's new?\n\n# Wait...\n\n# A & B\n\n# **Bold** text\n\n"
        "# Résumé\n\n# ctrl_en_q\n\n"
        "[News](#whats-new) [Wait](#wait) [Both](#a--b) [Bold](#bold-text) "
        "[Résumé](#r%C3%A9sum%C3%A9) [Enable](#ctrl_en_q) [Top](#)\n\n"
        '<table><tr><td><a href="#wait">In a<br>\ntable</a></td></tr></table>\n'
    )
    assert reported(markdown, pandoc) == [
        "Link 'News' to #whats-new works on Azure DevOps Wiki only as #what's-new%3F",
        "Link 'Wait' to #wait works on Azure DevOps Wiki only as #wait...",
        "Link 'Both' to #a--b works on Azure DevOps Wiki only as #a-%26-b",
        "Link 'Bold' to #bold-text works on Azure DevOps Wiki only as #**bold**-text",
        "Link 'In a table' to #wait works on Azure DevOps Wiki only as #wait...",
    ]


def test_a_link_that_azure_devops_wiki_takes_for_a_work_item_is_reported_and_rewritten(
    pandoc: str,
) -> None:
    headings = "# 4. Setup\n\n# 2026 plans\n\n# 3V3 rail\n\n"
    markdown = (
        f"{headings}[Setup](#4-setup) [Plans](#2026-plans) [Rail](#3v3-rail)\n\n"
        '<table><tr><td><a href="#2026-plans">Plans</a></td></tr></table>\n'
    )
    plans = "Link 'Plans' to #2026-plans works on Azure DevOps Wiki only as #%32026-plans"
    assert reported(markdown, pandoc) == [
        "Link 'Setup' to #4-setup works on Azure DevOps Wiki only as #%34.-setup",
        plans,
        plans,
    ]
    page = _reference.pandoc_html(markdown, pandoc)
    assert _navigation.link_for_azure_devops(markdown, page) == (
        f"{headings}[Setup](#%34.-setup) [Plans](#%32026-plans) [Rail](#3v3-rail)\n\n"
        '<table><tr><td><a href="#%32026-plans">Plans</a></td></tr></table>\n'
    )


def test_repeated_headings_are_told_apart_only_as_azure_devops_wiki_tells_them(
    pandoc: str,
) -> None:
    markdown = (
        "# Overview\n\n# Overview\n\n# Reset!\n\n# Reset\n\n"
        "[First](#overview) [Second](#overview-1) [With a mark](#reset) [Without](#reset-1)\n"
    )
    shared = "cannot work on Azure DevOps Wiki, where the heading shares its ID with an earlier one"
    # Azure DevOps Wiki leads #reset to the last heading, which is #reset-1 on GitHub.
    assert reported(markdown, pandoc) == [
        f"Link 'Second' to #overview-1 {shared}",
        "Link 'With a mark' to #reset works on Azure DevOps Wiki only as #reset!",
        "Link 'Without' to #reset-1 works on Azure DevOps Wiki only as #reset",
    ]


def test_links_to_html_anchors_and_other_pages_are_not_reported_for_azure_devops_wiki(
    pandoc: str,
) -> None:
    markdown = (
        '# Overview\n\n<a id="here!"></a>Text[^1]\n\n'
        "[Anchor](#here!) [Page](other.md#whats-new) [Web](https://example.test/#a--b)\n\n"
        "[^1]: A note.\n"
    )
    assert reported(markdown, pandoc) == []


def test_links_to_headings_are_written_with_the_ids_of_azure_devops_wiki(pandoc: str) -> None:
    code = '`[News](#whats-new)`\n\n```text\n[News](#whats-new)\n<a href="#wait">\n```\n'
    markdown = (
        "# What's new?\n\n# Wait...\n\n# Reset (cold)\n\n# a) First\n\n# Plain\n\n"
        '[News](#whats-new) and [`Wait`](#wait "Now") \\[News\\](#whats-new)\n\n'
        "| [Cold](#reset-cold) | [First](#a-first) |\n| --- | --- |\n"
        "| [Plain](#plain) | [Page](other.md#wait) |\n\n"
        '<table>\n<tr>\n<td><a href="#a-first">First</a> [News](#whats-new)</td>'
        "\n</tr>\n</table>\n\n" + code
    )
    page = _reference.pandoc_html(markdown, pandoc)
    assert _navigation.link_for_azure_devops(markdown, page) == (
        "# What's new?\n\n# Wait...\n\n# Reset (cold)\n\n# a) First\n\n# Plain\n\n"
        '[News](#what\'s-new%3F) and [`Wait`](#wait... "Now") \\[News\\](#whats-new)\n\n'
        "| [Cold](#reset-(cold)) | [First](#a\\)-first) |\n| --- | --- |\n"
        "| [Plain](#plain) | [Page](other.md#wait) |\n\n"
        '<table>\n<tr>\n<td><a href="#a)-first">First</a> [News](#whats-new)</td>'
        "\n</tr>\n</table>\n\n" + code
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


def test_a_link_that_cannot_work_on_azure_devops_wiki_stays_and_is_reported(pandoc: str) -> None:
    markdown = "# To do?\n\n# To do?\n\n[First](#to-do) [Second](#to-do-1)\n"
    page = _reference.pandoc_html(markdown, pandoc)
    report = TransformReport()
    _navigation.report_azure_devops_links(markdown, page, report, target="azure-devops")
    shared = "cannot work on Azure DevOps Wiki, where the heading shares its ID with an earlier one"
    assert report.findings == [f"Link 'Second' to #to-do-1 {shared}"]
    assert _navigation.link_for_azure_devops(markdown, page) == (
        "# To do?\n\n# To do?\n\n[First](#to-do%3F) [Second](#to-do-1)\n"
    )
