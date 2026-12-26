"""The order in which a folder's pages are combined: `.order` files and title pages."""

from __future__ import annotations

import os
import subprocess
import sys
from collections import Counter, defaultdict
from collections.abc import Iterator
from pathlib import Path

import pytest

from md_doc_converter.markdown import collection, preprocess
from md_doc_converter.markdown.document import MarkdownError
from md_doc_converter.markdown.file_paths import url_path
from md_doc_converter.markdown.headings import collect_headings
from tests.support import documents


def write_tree(root: Path, files: dict[str, str]) -> None:
    for relative, text in files.items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


def collected_titles(docs: Path) -> list[str]:
    result = collection.collect_directory(docs, defaultdict(Counter))
    blocks = result["blocks"]
    assert isinstance(blocks, list)
    return [heading.text for heading in collect_headings(blocks) if heading.level == 1]


@pytest.mark.parametrize(
    "last",
    [
        pytest.param("topic.md", id="title-page-listed-last"),
        pytest.param("topic", id="directory-listed-last"),
    ],
)
def test_order_keeps_a_title_page_with_its_directory(
    last: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    iterdir = Path.iterdir

    def listed_last(directory: Path) -> Iterator[Path]:
        """List a folder with the entry named `last` at the end."""
        paths = sorted(iterdir(directory), key=lambda path: path.name == last)
        return iter(paths)

    docs = tmp_path / "docs"
    write_tree(
        docs,
        {
            ".order": "topic\na\nz\n",
            "a.md": "# A\n",
            "topic.md": "# Topic\n",
            "topic/child.md": "# Child\n",
            "z.md": "# Z\n",
        },
    )
    monkeypatch.setattr(Path, "iterdir", listed_last)

    titles = collected_titles(docs)

    assert titles == ["Topic", "Child", "A", "Z"]


def test_a_page_named_in_capitals_keeps_its_order_and_its_folder(tmp_path: Path) -> None:
    docs = tmp_path / "docs"
    write_tree(
        docs,
        {
            ".order": "zulu\ntopic\n",
            "alpha.md": "# Alpha\n",
            "topic.MD": "# Topic\n",
            "topic/child.md": "# Child\n",
            "zulu.MD": "# Zulu\n",
        },
    )

    assert collected_titles(docs) == ["Zulu", "Topic", "Child", "Alpha"]


def test_order_keeps_a_directory_listed_before_the_first_file(tmp_path: Path) -> None:
    docs = tmp_path / "docs"
    write_tree(
        docs,
        {
            ".order": "sub\na\n",
            "a.md": "# A\n",
            "sub/page.md": "# Sub page\n",
        },
    )

    assert collected_titles(docs) == ["Sub page", "A"]


def test_a_page_that_order_lists_twice_is_read_once(tmp_path: Path) -> None:
    docs = tmp_path / "docs"
    write_tree(
        docs, {".order": "setup\nusage\nsetup\n", "setup.md": "# Setup\n", "usage.md": "# Usage\n"}
    )

    assert collected_titles(docs) == ["Setup", "Usage"]


def test_an_order_file_with_a_byte_order_mark_keeps_its_order(tmp_path: Path) -> None:
    docs = tmp_path / "docs"
    write_tree(docs, {"alpha.md": "# Alpha\n", "zulu.md": "# Zulu\n"})
    (docs / ".order").write_text("zulu\nalpha\n", encoding="utf-8-sig")

    assert collected_titles(docs) == ["Zulu", "Alpha"]


@pytest.fixture
def ignoring_case(monkeypatch: pytest.MonkeyPatch) -> None:
    """Find a file by its name in any case, as the file systems of macOS and Windows do."""
    is_file, is_dir, read_text = Path.is_file, Path.is_dir, Path.read_text

    def found(path: Path) -> Path:
        if os.path.lexists(path) or not is_dir(path.parent):
            return path
        name = path.name.casefold()
        return next(
            (entry for entry in path.parent.iterdir() if entry.name.casefold() == name), path
        )

    def any_case_is_file(path: Path) -> bool:
        return is_file(found(path))

    def any_case_is_dir(path: Path) -> bool:
        return is_dir(found(path))

    def any_case_read_text(path: Path, encoding: str | None = None) -> str:
        return read_text(found(path), encoding=encoding)

    monkeypatch.setattr(Path, "is_file", any_case_is_file)
    monkeypatch.setattr(Path, "is_dir", any_case_is_dir)
    monkeypatch.setattr(Path, "read_text", any_case_read_text)


@pytest.mark.usefixtures("ignoring_case")
def test_a_page_named_as_a_folder_in_another_case_is_read_once(tmp_path: Path) -> None:
    # A title page is the page named after its folder, so Notes.MD is an ordinary page.
    docs = tmp_path / "docs"
    write_tree(docs, {"Notes.MD": "# Notes\n", "Notes/child.md": "# Child\n"})

    assert collected_titles(docs) == ["Notes", "Child"]


def test_unordered_directory_leads_with_its_first_file(tmp_path: Path) -> None:
    docs = tmp_path / "docs"
    write_tree(
        docs,
        {
            "aaa/page.md": "# Nested\n",
            "readme.md": "# Readme\n",
            "zzz.md": "# Last\n",
        },
    )

    assert collected_titles(docs) == ["Readme", "Nested", "Last"]


@pytest.mark.parametrize(
    "files",
    [
        pytest.param({}, id="no-files"),
        pytest.param({"notes.txt": "# Not Markdown\n", "sub/blank.md": "\n"}, id="blank-pages"),
    ],
)
def test_a_folder_with_no_markdown_to_render_is_an_error(
    files: dict[str, str], tmp_path: Path
) -> None:
    # Pandoc would fail on the empty document, saying only that its API version is missing.
    docs = tmp_path / "docs"
    docs.mkdir()
    write_tree(docs, files)

    with pytest.raises(MarkdownError, match=r"^no Markdown to render$"):
        collection.collect_directory(docs, defaultdict(Counter))


def test_links_to_pages_and_folders_outside_the_root_are_skipped(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    project, elsewhere = tmp_path / "project", tmp_path / "elsewhere"
    docs = project / "docs"
    write_tree(
        docs, {"intro.md": "# Intro\n", "linked.md": "# Linked\n", "pages/page.md": "# Page\n"}
    )
    write_tree(elsewhere, {"notes.md": "# Secret notes\n", "folder/more.md": "# Secret more\n"})
    (project / "docs.md").symlink_to(elsewhere / "notes.md")
    (docs / "key.md").symlink_to(elsewhere / "notes.md")
    (docs / "linked").symlink_to(elsewhere / "folder", target_is_directory=True)
    (docs / "pages.md").symlink_to(elsewhere / "notes.md")
    (docs / "same.md").symlink_to(Path("pages", "page.md"))

    assert collected_titles(docs) == ["Intro", "Linked", "Page", "Page"]
    assert capsys.readouterr().err.splitlines() == [
        f"md-doc-converter: warning: skipping {path}, which is outside {docs}"
        for path in (project / "docs.md", docs / "key.md", docs / "linked", docs / "pages.md")
    ]


@pytest.mark.parametrize("git", [False, True], ids=["outside-git", "in-git"])
def test_links_lead_only_into_the_input_folder_in_a_repository_or_not(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], git: bool
) -> None:
    project = tmp_path / "project"
    docs = project / "docs"
    write_tree(
        project,
        {
            "docs.md": "# Title\n",
            "docs/intro.md": "# Intro\n",
            "notes/shared.md": "# Shared\n",
            "notes/more/page.md": "# More\n",
        },
    )
    if git:
        subprocess.run(["git", "init", "--quiet", str(project)], check=True)
    (docs / "more").symlink_to(Path("..", "notes", "more"), target_is_directory=True)
    (docs / "shared.md").symlink_to(Path("..", "notes", "shared.md"))

    assert collected_titles(docs) == ["Title", "Intro"]
    assert capsys.readouterr().err.splitlines() == [
        f"md-doc-converter: warning: skipping {docs / name}, which is outside {docs}"
        for name in ("more", "shared.md")
    ]


@pytest.mark.parametrize(
    ("git", "images", "design"),
    [
        pytest.param(True, ["Y2hhcnQ="], "[Design](#design)", id="in-a-repository"),
        pytest.param(False, [], "Design", id="outside-git"),
    ],
)
def test_paths_that_start_with_a_slash_are_read_from_the_repository_root(
    tmp_path: Path,
    pandoc: str,
    capsys: pytest.CaptureFixture[str],
    git: bool,
    images: list[str],
    design: str,
) -> None:
    project = tmp_path / "project"
    write_tree(
        project,
        {
            "docs/Team/Design.md": "# Design\n",
            "docs/Team/nested/page.md": (
                "# Page\n\n![Chart](/.attachments/chart.png)\n\n[Design](/docs/Team/Design.md)\n"
            ),
        },
    )
    (project / ".attachments").mkdir()
    (project / ".attachments" / "chart.png").write_bytes(b"chart")
    if git:
        subprocess.run(["git", "init", "--quiet", str(project)], check=True)

    prepared = preprocess.prepare_markdown(project / "docs")

    assert list(prepared.images.values()) == images
    assert documents.markdown(pandoc, prepared.document).endswith(f"\n\n{design}\n")
    # Outside Git, the path is read from the computer's root, which has no such image.
    assert ("missing image '/.attachments/chart.png'" in capsys.readouterr().err) is not git


def test_a_folder_that_links_lead_to_is_read_once(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    docs = tmp_path / "docs"
    write_tree(
        docs, {"other/leaf.md": "# Leaf\n", "page.md": "# Page\n", "sub/child.md": "# Child\n"}
    )
    (docs / "sub" / "up").symlink_to("..", target_is_directory=True)
    (docs / "zz").symlink_to("other", target_is_directory=True)

    assert collected_titles(docs) == ["Page", "Leaf", "Child"]
    assert capsys.readouterr().err.splitlines() == [
        f"md-doc-converter: warning: skipping {docs / 'sub' / 'up'}, the same folder as {docs}",
        f"md-doc-converter: warning: skipping {docs / 'zz'}, the same folder as {docs / 'other'}",
    ]


def test_a_link_in_another_case_leads_to_its_page_with_a_warning(
    tmp_path: Path, pandoc: str, capsys: pytest.CaptureFixture[str]
) -> None:
    docs = tmp_path / "docs"
    write_tree(docs, {"a.md": "# A\n\n[B](B.MD) [Top](b.MD#b)\n", "b.md": "# B\n"})

    result = collection.collect_directory(docs, defaultdict(Counter))

    assert "[B](#b) [Top](#b)" in documents.markdown(pandoc, result)
    # Azure DevOps finds such a page; GitHub tells B.MD from b.md.
    assert capsys.readouterr().err.splitlines() == [
        (
            f"md-doc-converter: warning: cross-file link to '{url_path(str(docs / name))}' leads "
            f"to '{url_path(str(docs / 'b.md'))}', which it spells in another case; GitHub "
            "does not find it"
        )
        for name in ("B.MD", "b.MD")
    ]


if sys.platform == "linux":
    # Linux tells B.md from b.md.

    def test_a_link_in_another_case_to_one_of_two_pages_is_reported(
        tmp_path: Path, pandoc: str, capsys: pytest.CaptureFixture[str]
    ) -> None:
        docs = tmp_path / "docs"
        write_tree(docs, {"a.md": "# A\n\n[B](B.MD)\n", "b.md": "# B\n", "B.md": "# B\n"})

        result = collection.collect_directory(docs, defaultdict(Counter))

        assert "# A\n\nB\n" in documents.markdown(pandoc, result)
        assert capsys.readouterr().err.splitlines() == [
            (
                f"md-doc-converter: warning: {docs / 'a.md'}: unresolved cross-file link to "
                f"'{url_path(str(docs / 'B.MD'))}' (target not found among collected files); "
                "kept as plain text"
            )
        ]


if sys.platform == "darwin":
    # macOS finds a folder whatever the case of the path typed.

    def test_pages_are_inside_their_repository_whatever_the_case_of_its_path(
        tmp_path: Path,
    ) -> None:
        write_tree(tmp_path / "Project", {"docs.md": "# Title\n", "docs/page.md": "# Page\n"})
        subprocess.run(["git", "init", "--quiet", str(tmp_path / "Project")], check=True)

        assert collected_titles(tmp_path / "project" / "docs") == ["Title", "Page"]


if sys.platform in {"darwin", "win32"}:
    # macOS and Windows find a name in any case.

    def test_links_lead_to_the_pages_of_a_folder_typed_in_another_case(
        tmp_path: Path, pandoc: str, capsys: pytest.CaptureFixture[str]
    ) -> None:
        write_tree(tmp_path / "docs", {"a.md": "# A\n\n[B](../docs/b.md)\n", "b.md": "# B\n"})

        prepared = preprocess.prepare_markdown(tmp_path / "DOCS")

        assert "[B](#b)" in documents.markdown(pandoc, prepared.document)
        assert capsys.readouterr().err == ""


def test_a_list_that_ends_a_page_does_not_run_on_into_the_next(tmp_path: Path) -> None:
    # Joined as Markdown, the two pages' lists read as one list of three items.
    docs = tmp_path / "docs"
    write_tree(docs, {"a.md": "# A\n\n- one\n- two\n", "b.md": "- three\n"})

    result = collection.collect_directory(docs, defaultdict(Counter))

    blocks = result["blocks"]
    assert isinstance(blocks, list)
    lists = [
        block["c"] for block in blocks if isinstance(block, dict) and block["t"] == "BulletList"
    ]
    assert [len(items) if isinstance(items, list) else None for items in lists] == [2, 1]
