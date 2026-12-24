"""The links to headings that work on GitHub but not on Azure DevOps Wiki."""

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
