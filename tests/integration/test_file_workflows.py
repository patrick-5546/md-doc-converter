"""Markdown preparation and CSV conversion on real files and folders."""

from __future__ import annotations

import base64
import io
import subprocess
import sys
from pathlib import Path

import pytest

from md_doc_converter.console import Console, activated, shown
from md_doc_converter.markdown.document import MarkdownError
from md_doc_converter.markdown.file_paths import url_path
from md_doc_converter.markdown.preprocess import prepare_markdown
from tests.support import documents
from tests.support.links import FOLDER_LINKS, link_folder


def test_bit_range_definitions_in_fenced_code_are_unchanged(tmp_path: Path, pandoc: str) -> None:
    source = tmp_path / "input.md"
    source.write_text(
        "* [1:0]: prose definition\n\n```text\n[3:0]: fenced code\n```\n",
        encoding="utf-8",
    )

    result = documents.markdown(pandoc, prepare_markdown(source).document)
    assert r"- \[1:0\]: prose definition" in result
    assert "[3:0]: fenced code" in result


PNG = b"\x89PNG\r\n\x1a\n"
EMBEDDED = "data:image/png;base64," + base64.b64encode(PNG).decode("ascii")


def test_words_quotes_reach_the_html_as_the_author_typed_them(tmp_path: Path, pandoc: str) -> None:
    # Written back to Markdown and read again with smart punctuation, the left quote of
    # "Set to \u20181\u20191:" would become a right one.
    text = "Set to \u20181\u20191: on."
    source = tmp_path / "input.md"
    source.write_text(f"# Bits\n\n{text} See [bits](#bits).\n", encoding="utf-8")

    html = documents.convert(pandoc, prepare_markdown(source).document, "html5")

    assert text in html


def test_a_page_shows_an_image_from_a_shared_folder_of_its_repository(
    tmp_path: Path, pandoc: str
) -> None:
    (tmp_path / "assets").mkdir()
    (tmp_path / "assets" / "logo.png").write_bytes(PNG)
    (tmp_path / "docs").mkdir()
    page = tmp_path / "docs" / "page.md"
    page.write_text("# Page\n\n![Logo](../assets/logo.png)\n", encoding="utf-8")
    subprocess.run(["git", "init", "--quiet", str(tmp_path)], check=True)

    prepared = prepare_markdown(page)
    written = documents.markdown(pandoc, prepared.document)

    assert EMBEDDED not in written
    assert f"![Logo]({EMBEDDED})" in prepared.embed_images(written)
    assert prepared.unembedded == frozenset()


def test_a_folder_outside_git_shows_images_from_its_parent(tmp_path: Path, pandoc: str) -> None:
    # A title page beside its folder of pages, with the title page's Word images beside it, in
    # the folder's parent.
    (tmp_path / ".images" / "guide").mkdir(parents=True)
    (tmp_path / ".images" / "guide" / "chart.png").write_bytes(PNG)
    (tmp_path / "guide").mkdir()
    (tmp_path / "guide.md").write_text(
        "# Guide\n\n![Chart](.images/guide/chart.png)\n", encoding="utf-8"
    )
    (tmp_path / "guide" / "01-first.md").write_text(
        "# First\n\n![Again](../.images/guide/chart.png)\n", encoding="utf-8"
    )

    prepared = prepare_markdown(tmp_path / "guide")

    written = documents.markdown(pandoc, prepared.document)
    assert prepared.embed_images(written).count(EMBEDDED) == 2
    # Both pages show one image, whose data the HTML holds for each.
    assert len(prepared.images) == 1
    assert prepared.unembedded == frozenset()


@pytest.mark.parametrize("kind", FOLDER_LINKS)
def test_a_linked_folder_outside_git_shows_its_own_images_too(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], kind: str
) -> None:
    # The folder's title page and its Word images are beside the link; its pages are elsewhere.
    wiki, elsewhere = tmp_path / "wiki", tmp_path / "elsewhere"
    (wiki / ".images" / "guide").mkdir(parents=True)
    (wiki / ".images" / "guide" / "chart.png").write_bytes(b"chart")
    (wiki / "guide.md").write_text(
        "# Guide\n\n![Chart](.images/guide/chart.png)\n", encoding="utf-8"
    )
    (elsewhere / "guide" / "images").mkdir(parents=True)
    (elsewhere / "guide" / "images" / "diagram.png").write_bytes(b"diagram")
    (elsewhere / "secret.png").write_bytes(b"secret")
    secret = url_path(str(elsewhere / "secret.png"))
    (elsewhere / "guide" / "page.md").write_text(
        f"# Page\n\n![Diagram](images/diagram.png) ![Secret]({secret})\n", encoding="utf-8"
    )
    link_folder(kind, wiki / "guide", elsewhere / "guide")

    prepared = prepare_markdown(wiki / "guide")

    assert sorted(prepared.images.values()) == ["Y2hhcnQ=", "ZGlhZ3JhbQ=="]
    # The folder that the link leads to is a root, but not the folder that holds it.
    assert prepared.unembedded == {secret}
    assert capsys.readouterr().err.splitlines() == [
        f"md-doc-converter: warning: image {secret} is not embedded: it is outside {wiki.resolve()}"
    ]


def test_gitignored_sibling_title_files_are_not_collected(tmp_path: Path, pandoc: str) -> None:
    docs = tmp_path / "docs"
    topic = docs / "topic"
    topic.mkdir(parents=True)
    (tmp_path / ".gitignore").write_text(
        "docs.md\ndocs/topic.md\n",
        encoding="utf-8",
    )
    (tmp_path / "docs.md").write_text("# Ignored root title\n", encoding="utf-8")
    (docs / "topic.md").write_text("# Ignored topic title\n", encoding="utf-8")
    (topic / "page.md").write_text("# Included page\n", encoding="utf-8")
    subprocess.run(
        ["git", "init", "--quiet"],
        cwd=tmp_path,
        check=True,
        capture_output=True,
        text=True,
    )

    prepared = prepare_markdown(docs, respect_gitignore=True)
    assert documents.markdown(pandoc, prepared.document) == "# Included page\n"


def test_the_title_page_of_a_git_ignored_folder_is_an_ordinary_page(
    tmp_path: Path, pandoc: str
) -> None:
    # An Azure DevOps Wiki's topic.md beside topic/, of which Git ignores only the folder.
    docs = tmp_path / "docs"
    (docs / "topic").mkdir(parents=True)
    (tmp_path / ".gitignore").write_text("docs/topic/\n", encoding="utf-8")
    for page, title in ((docs / "overview.md", "Overview"), (docs / "topic.md", "Topic")):
        page.write_text(f"# {title}\n", encoding="utf-8")
    (docs / "topic" / "scratch.md").write_text("# Scratch\n", encoding="utf-8")
    subprocess.run(["git", "init", "--quiet"], cwd=tmp_path, check=True, capture_output=True)

    console = Console("md-to-html", "verbose", stream=(stream := io.StringIO()))
    with activated(console):
        prepared = prepare_markdown(docs, respect_gitignore=True)

    assert documents.markdown(pandoc, prepared.document) == "# Overview\n\n# Topic\n"
    assert [line for line in stream.getvalue().splitlines() if "skipping" in line] == [
        f"md-to-html: skipping {shown(docs / 'topic')}, which Git ignores"
    ]


def test_verbose_names_each_file_that_git_ignore_rules_skip_once(tmp_path: Path) -> None:
    # docs/topic.md is both an entry of docs and the title page of docs/topic.
    docs = tmp_path / "docs"
    (docs / "topic").mkdir(parents=True)
    (tmp_path / ".gitignore").write_text("docs.md\ndocs/topic.md\n*.png\n", encoding="utf-8")
    for page in (tmp_path / "docs.md", docs / "topic.md", docs / "topic" / "page.md"):
        page.write_text("# Page\n", encoding="utf-8")
    (docs / "logo.png").write_bytes(PNG)
    subprocess.run(["git", "init", "--quiet"], cwd=tmp_path, check=True, capture_output=True)

    console = Console("md-to-html", "verbose", stream=(stream := io.StringIO()))
    with activated(console):
        prepare_markdown(docs, respect_gitignore=True)

    assert [line for line in stream.getvalue().splitlines() if "skipping" in line] == [
        f"md-to-html: skipping {shown(tmp_path / 'docs.md')}, which Git ignores",
        f"md-to-html: skipping {shown(docs / 'topic.md')}, which Git ignores",
    ]


@pytest.mark.parametrize(
    ("rules", "files", "message"),
    [
        pytest.param(
            "page.md\n",
            {"page.md": "# Page\n"},
            "no Markdown to render once Git-ignored files are skipped; "
            "--no-respect-gitignore includes them",
            id="markdown-file",
        ),
        pytest.param(
            "drafts/\n",
            {"drafts/page.md": "# Draft\n"},
            "no Markdown to render once Git-ignored files are skipped; "
            "--no-respect-gitignore includes them",
            id="folder",
        ),
        pytest.param(
            "logo.png\n",
            {"logo.png": "", "blank.md": "\n"},
            "no Markdown to render",
            id="other-file",
        ),
    ],
)
def test_a_folder_left_empty_by_git_ignore_rules_names_the_option_that_includes_them(
    rules: str, files: dict[str, str], message: str, tmp_path: Path
) -> None:
    docs = tmp_path / "docs"
    for name, text in files.items():
        (docs / name).parent.mkdir(parents=True, exist_ok=True)
        (docs / name).write_text(text, encoding="utf-8")
    (docs / ".gitignore").write_text(rules, encoding="utf-8")
    subprocess.run(["git", "init", "--quiet"], cwd=tmp_path, check=True, capture_output=True)

    with pytest.raises(MarkdownError) as raised:
        prepare_markdown(docs, respect_gitignore=True)
    assert str(raised.value) == message


def test_recursive_csv_output_preserves_relative_directories(tmp_path: Path) -> None:
    source = tmp_path / "source"
    output = tmp_path / "output"
    for subdirectory, value in (("first", "one"), ("second", "two")):
        csv_directory = source / subdirectory
        csv_directory.mkdir(parents=True)
        (csv_directory / "signals.csv").write_text(
            f"Name,Value\nsignal,{value}\n",
            encoding="utf-8",
        )

    subprocess.run(
        [
            sys.executable,
            "-m",
            "md_doc_converter",
            "csv-to-md",
            str(source),
            "-o",
            str(output),
        ],
        check=True,
        capture_output=True,
        text=True,
    )

    assert "one" in (output / "first/signals.md").read_text(encoding="utf-8")
    assert "two" in (output / "second/signals.md").read_text(encoding="utf-8")
    assert not (output / "signals.md").exists()
