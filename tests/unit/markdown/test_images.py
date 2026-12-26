"""Images that rendering embeds: files in the input's repository or folder, and downloads."""

from __future__ import annotations

import json
import ntpath
import subprocess
import sys
from pathlib import Path, PureWindowsPath
from types import SimpleNamespace
from typing import Self

import pytest

from md_doc_converter.markdown import file_paths, preprocess, transforms
from md_doc_converter.markdown.document import MarkdownDocument
from md_doc_converter.markdown.file_paths import url_path
from tests.support import documents
from tests.support.web_server import WebServer


def target(path: Path) -> str:
    """The absolute path of a file as an image target, as an author writes it on this system."""
    return url_path(str(path))


def test_only_image_files_inside_the_root_are_embedded(
    tmp_path: Path, pandoc: str, capsys: pytest.CaptureFixture[str]
) -> None:
    folder = tmp_path / "docs"
    (folder / "pictures").mkdir(parents=True)
    (folder / "pictures" / "chart.png").write_bytes(b"chart")
    (folder / "notes.txt").write_text("notes", encoding="utf-8")
    (tmp_path / "secret.png").write_bytes(b"secret")
    (folder / "pictures" / "escape.png").symlink_to(tmp_path / "secret.png")
    chart, secret = folder / "pictures" / "chart.png", tmp_path / "secret.png"
    kept = [
        target(secret),
        secret.as_uri(),
        target(folder / "pictures" / "escape.png"),
        target(folder / "pictures"),
        target(folder / "notes.txt"),
        "https://example.test/remote.png",
        "ftp://example.test/remote.png",
        target(folder / "missing.png"),
    ]
    document = MarkdownDocument(
        f'![chart]({target(chart)}#part) <img src="{target(chart)}">\n\n'
        + " ".join(f"![kept]({image})" for image in kept)
        + "\n\n![data](data:image/png;base64,ZGF0YQ==) [link](https://example.test/page)\n"
    )
    embed = preprocess.ImageEmbedder(folder)

    embed(document)
    embed(MarkdownDocument(f"![again]({target(secret)})\n"))
    prepared = documents.markdown(pandoc, document.ast)
    result = preprocess.embed_images(prepared, embed.images)

    # Pandoc reads a short placeholder for the chart's data, which the HTML gets after it.
    assert "Y2hhcnQ=" not in prepared
    assert list(embed.images.values()) == ["Y2hhcnQ="]
    assert "data:image/png;base64,Y2hhcnQ=#part" in result
    assert '<img src="data:image/png;base64,Y2hhcnQ=">' in result
    for image in kept:
        assert f"]({image})" in result
    assert "](data:image/png;base64,ZGF0YQ==)" in result
    assert "[link](https://example.test/page)" in result
    assert embed.unembedded == set(kept)
    # Each is reported once, except a missing image, which warn_broken_images reports.
    image = "md-doc-converter: warning: image"
    assert capsys.readouterr().err.splitlines() == [
        f"{image} {target(secret)} is not embedded: it is outside {folder}",
        f"{image} {secret.as_uri()} is not embedded: it is outside {folder}",
        (
            f"{image} {target(folder / 'pictures' / 'escape.png')} is not embedded: "
            f"it is outside {folder}"
        ),
        f"{image} {target(folder / 'pictures')} is not embedded: it is not a file",
        f"{image} {target(folder / 'notes.txt')} is not embedded: it is not an image",
        (
            f"{image} https://example.test/remote.png is not embedded: "
            "rendering downloads images only with --download-images"
        ),
        (
            f"{image} ftp://example.test/remote.png is not embedded: "
            "it is neither a local file nor an http(s) URL"
        ),
    ]


@pytest.mark.parametrize("folder", [False, True], ids=["file", "folder"])
def test_a_local_image_that_is_not_embedded_keeps_the_path_that_its_page_gives(
    folder: bool, tmp_path: Path, pandoc: str
) -> None:
    repository = tmp_path / "repository"
    (repository / ".git").mkdir(parents=True)
    (tmp_path / "outside.png").write_bytes(b"outside")
    page = repository / "docs" / "guide" / "Page.md"
    page.parent.mkdir(parents=True)
    (page.parent / "notes.txt").write_text("notes", encoding="utf-8")
    outside = "../../../outside.png"
    page.write_text(
        '![a](../art/no%20plan.png "Plan") ![b](/docs/b.png?raw=true) <img src="c.png">\n\n'
        f"![d]({outside}) ![e](notes.txt)\n",
        encoding="utf-8",
    )

    prepared = preprocess.prepare_markdown(repository / "docs" if folder else page)
    result = documents.markdown(pandoc, prepared.document)

    assert '![a](../art/no%20plan.png "Plan")' in result
    assert "![b](/docs/b.png?raw=true)" in result
    assert '<img src="c.png">' in result
    assert f"![d]({outside}) ![e](notes.txt)" in result
    assert tmp_path.name not in result
    # Pandoc's messages about these are left out, by the path in the HTML.
    missing = {"../art/no%20plan.png", "/docs/b.png?raw=true", "c.png"}
    assert prepared.unembedded == {*missing, outside, "notes.txt"}


def test_placeholders_are_unique_to_each_render_and_only_its_own_are_replaced(
    tmp_path: Path,
) -> None:
    (tmp_path / "a.png").write_bytes(b"a")
    first, second = preprocess.ImageEmbedder(tmp_path), preprocess.ImageEmbedder(tmp_path)

    first(MarkdownDocument(f"![a]({target(tmp_path / 'a.png')})\n"))
    second(MarkdownDocument(f"![a]({target(tmp_path / 'a.png')})\n"))
    [mine], [other] = first.images, second.images

    assert mine != other
    assert preprocess.IMAGE_PLACEHOLDER.fullmatch(mine)
    # A document cannot know a render's placeholders, and another render's stay text.
    assert preprocess.embed_images(f"{mine} {other} {mine}x", first.images) == (
        f"YQ== {other} YQ==x"
    )


def test_pandoc_keeps_the_placeholders_that_the_image_data_replaces(
    pandoc: str, tmp_path: Path
) -> None:
    # Pandoc drops an image whose data URI it cannot decode, so a placeholder must be base64.
    chart = tmp_path / "chart.png"
    chart.write_bytes(b"chart")
    document = MarkdownDocument(f'![chart]({target(chart)})\n\n<img src="{target(chart)}">\n')
    embed = preprocess.ImageEmbedder(tmp_path)
    embed(document)
    # The renderer hands Pandoc the prepared document as JSON.
    prepared = tmp_path / "prepared.json"
    prepared.write_text(json.dumps(document.ast), encoding="utf-8")

    html = subprocess.run(
        [
            pandoc,
            "--sandbox",
            "--embed-resources",
            "--standalone",
            "--metadata",
            "title=t",
            "--from",
            "json",
            "--to",
            "html",
            str(prepared),
        ],
        capture_output=True,
        text=True,
        check=True,
    ).stdout

    assert (
        preprocess.embed_images(html, embed.images).count('src="data:image/png;base64,Y2hhcnQ="')
        == 2
    )


@pytest.mark.parametrize("git", [True, False], ids=["in-a-repository", "outside-git"])
@pytest.mark.parametrize("kind", ["file", "folder"])
def test_images_are_embedded_from_the_repository_or_the_folder_holding_the_input(
    tmp_path: Path, git: bool, kind: str
) -> None:
    project = tmp_path / "project"
    pages = project / "docs" / "guide"
    pages.mkdir(parents=True)
    if git:
        subprocess.run(["git", "init", "--quiet", str(project)], check=True)
    source = pages if kind == "folder" else pages / "page.md"
    holder = project if git else source.parent.resolve()
    assert preprocess.image_roots(source, preprocess.repository_root(source)) == (holder.resolve(),)


def test_a_page_in_a_repository_reads_paths_that_start_with_a_slash_from_its_root(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    project = tmp_path / "project"
    (project / ".attachments").mkdir(parents=True)
    (project / ".attachments" / "chart.png").write_bytes(b"chart")
    (project / "docs").mkdir()
    (project / "docs" / "design.md").write_text("# Design\n", encoding="utf-8")
    page = project / "docs" / "page.md"
    page.write_text(
        "![chart](/.attachments/chart.png) [design](/docs/design.md)\n", encoding="utf-8"
    )
    subprocess.run(["git", "init", "--quiet", str(project)], check=True)

    prepared = preprocess.prepare_markdown(page)

    assert list(prepared.images.values()) == ["Y2hhcnQ="]
    # The linked page is found, though only a folder's render leads the link to its heading.
    assert capsys.readouterr().err.splitlines() == [
        (
            f"md-doc-converter: warning: {page}: cross-file link to '/docs/design.md' is plain "
            "text in single-file output; render the containing folder instead"
        )
    ]


if sys.platform == "darwin":
    # macOS's file system ignores case.

    def test_images_are_embedded_from_a_repository_whose_name_is_typed_in_another_case(
        tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        project = tmp_path / "Project"
        (project / "docs").mkdir(parents=True)
        subprocess.run(["git", "init", "--quiet", str(project)], check=True)
        (project / "docs" / "page.md").write_text("![chart](chart.png)\n", encoding="utf-8")
        (project / "docs" / "chart.png").write_bytes(b"chart")

        prepared = preprocess.prepare_markdown(tmp_path / "project" / "docs" / "page.md")

        assert capsys.readouterr().err == ""
        assert list(prepared.images.values()) == ["Y2hhcnQ="]


def test_images_shown_by_url_are_downloaded_once_each(
    web: WebServer, tmp_path: Path, pandoc: str, capsys: pytest.CaptureFixture[str]
) -> None:
    web.files["/logo.svg"] = (b"<svg/>", "image/svg+xml")
    web.files["/page.html"] = (b"<p>page</p>", "text/html")
    logo, page, missing = (f"{web.url}/{name}" for name in ("logo.svg", "page.html", "missing.png"))
    document = MarkdownDocument(
        f"![a]({logo}#top) ![b]({logo}) [link]({page})\n\n"
        f"![c]({page}) ![d]({missing}) ![e]({missing})\n"
    )
    embed = preprocess.ImageEmbedder(tmp_path, download=True)

    embed(document)
    prepared = documents.markdown(pandoc, document.ast)

    assert "PHN2Zy8+" not in prepared
    assert list(embed.images.values()) == ["PHN2Zy8+"]
    assert preprocess.embed_images(prepared, embed.images) == (
        "![a](data:image/svg+xml;base64,PHN2Zy8+#top) ![b](data:image/svg+xml;base64,PHN2Zy8+) "
        f"[link]({page})\n\n![c]({page}) ![d]({missing}) ![e]({missing})\n"
    )
    assert [path for path, _ in web.requests] == ["/logo.svg", "/page.html", "/missing.png"]
    assert embed.unembedded == {page, missing}
    assert capsys.readouterr().err.splitlines() == [
        (
            f"md-doc-converter: warning: image {page} is not embedded: "
            "the server sent text/html, not an image"
        ),
        (
            f"md-doc-converter: warning: image {missing} is not embedded: "
            "the server answered 404 Not Found"
        ),
    ]


def test_an_image_whose_server_sends_no_valid_media_type_stays_a_reference(
    web: WebServer, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    web.files["/escaped.png"] = (b"png", "text/html\x1b[31m")
    web.files["/quoted.png"] = (b"png", 'image/png"><b')
    escaped, quoted = f"{web.url}/escaped.png", f"{web.url}/quoted.png"
    embed = preprocess.ImageEmbedder(tmp_path, download=True)

    embed(MarkdownDocument(f"![a]({escaped}) ![b]({quoted})\n"))

    assert embed.images == {}
    assert capsys.readouterr().err.splitlines() == [
        f"md-doc-converter: warning: image {url} is not embedded: "
        "the server sent no valid media type"
        for url in (escaped, quoted)
    ]


@pytest.mark.parametrize(
    ("image", "reported"),
    [
        pytest.param(
            "data:image/svg+xml,%3Csvg%20xmlns%3D%22http%3A%2F%2Fwww.w3.org%2F2000%2Fsvg%22%2F%3E",
            False,
            id="url-encoded",
        ),
        pytest.param("data:image/png;base64,iVBORw0KGgo=", False, id="base64"),
        pytest.param("data:image/x-emf;base64...", True, id="no-data"),
        pytest.param("data:image/svg+xml,", True, id="empty"),
        pytest.param("data:image/png;base64,iVBO", True, id="truncated"),
        pytest.param("data:image/png;base64,%3Csvg%2F%3E", True, id="not-base64"),
    ],
)
def test_an_image_data_uri_is_reported_only_without_its_data(
    image: str, reported: bool, capsys: pytest.CaptureFixture[str]
) -> None:
    preprocess.preprocess(f"![Box]({image})\n", "page.md")

    assert ("placeholder image with no data" in capsys.readouterr().err) is reported


# A network share of a simulated Windows computer, which holds the document and its images.
SHARE = r"\\fs\team"
SHARED = {rf"{SHARE}\docs\images\chart.png": b"chart"}


class OnWindows(PureWindowsPath):
    """A path on a simulated Windows computer, whose only files are SHARED. Looking at any
    other path fails the test."""

    def _looked_at(self) -> str:
        path = ntpath.normpath(self)
        if not path.lower().startswith(SHARE + "\\"):
            pytest.fail(f"looked at {path}, which is not on {SHARE}")
        return path

    def resolve(self, strict: bool = False) -> Self:
        path = self._looked_at()
        if strict and path not in SHARED:
            raise FileNotFoundError(path)
        return type(self)(path)

    def is_file(self) -> bool:
        return self._looked_at() in SHARED

    def read_bytes(self) -> bytes:
        return SHARED[self._looked_at()]


@pytest.fixture
def on_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    """Markdown prepared as on Windows, whose paths are OnWindows paths."""
    monkeypatch.setattr(file_paths, "WINDOWS", True)
    monkeypatch.setattr(transforms, "os", SimpleNamespace(path=ntpath))
    for module in (preprocess, transforms):
        monkeypatch.setattr(module, "Path", OnWindows)


@pytest.mark.usefixtures("on_windows")
def test_on_windows_a_document_cannot_make_rendering_look_at_another_computers_share(
    capsys: pytest.CaptureFixture[str],
) -> None:
    # Each names a file on \\host\share: a device path's .. goes up over its drive or share, and
    # the last goes up out of the document's share as URL paths do, while Windows stops at the
    # share, where the file is missing.
    elsewhere = [
        "////host/share/a.png",
        "/\\host\\share\\b.png",
        "%2F%2Fhost/share/c.png",
        "file:////host/share/d.png",
        "////./UNC/fs/team/../../host/share/h.png",
        "../../../host/share/e.png",
    ]
    markdown = (
        "![chart](images/chart.png) "
        + " ".join(f"![x]({image})" for image in elsewhere)
        + ' <img src="\\\\host\\share\\f.png">\n\n'
        + "[link](/\\host\\share\\g.md) [notes](////./C:/../UNC/host/share/notes.md)\n"
    )
    # The fixture makes preprocess's Path OnWindows.
    embed = preprocess.ImageEmbedder(preprocess.Path(SHARE, "docs"))

    preprocess.preprocess(markdown, rf"{SHARE}\docs\spec.md", single_file=True, embed=embed)

    assert list(embed.images.values()) == ["Y2hhcnQ="]
    refused = [*elsewhere[:5], "////host/share/e.png", "\\\\host\\share\\f.png"]
    # The HTML keeps the paths as written; the messages name the files.
    assert embed.unembedded == {*elsewhere, refused[-1]}
    assert capsys.readouterr().err.splitlines() == [
        *(
            rf"md-doc-converter: warning: {SHARE}\docs\spec.md: link to local file '{link}' "
            "(not in the output); kept as plain text"
            for link in ("/\\host\\share\\g.md", "////./C:/../UNC/host/share/notes.md")
        ),
        rf"md-doc-converter: warning: {SHARE}\docs\spec.md: missing image '{elsewhere[-1]}'",
        *(
            rf"md-doc-converter: warning: image {image} is not embedded: it is outside {SHARE}\docs"
            for image in refused
        ),
    ]
