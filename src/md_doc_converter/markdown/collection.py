"""A folder's Markdown files as one Pandoc JSON document.

Each file is prepared by itself, and the files are joined as document trees, each keeping its
references, footnotes and lists. docs/rendering.md's "Folder input" says which files, in which
order.
"""

import os
from collections import Counter, defaultdict
from collections.abc import Callable
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit

from md_doc_converter import pandoc as _pandoc
from md_doc_converter.console import active, shown
from md_doc_converter.gitignore import git_ignored
from md_doc_converter.markdown import file_paths
from md_doc_converter.markdown.document import READER, MarkdownDocument, MarkdownError
from md_doc_converter.markdown.headings import combined_identifiers, header_blocks
from md_doc_converter.markdown.transforms import prepare_page, where


@dataclass(frozen=True)
class _Page:
    path: str
    document: MarkdownDocument


_UNRESOLVED = "unresolved cross-file link"
_SKIPPED = "page or folder skipped"


class _FolderReader:
    """Reads the Markdown files of the folder *root*, each with *read*, in order."""

    def __init__(
        self, root: Path, read: Callable[[Path], MarkdownDocument], *, respect_gitignore: bool
    ) -> None:
        self.root = root
        self._read = read
        self._respect_gitignore = respect_gitignore
        # The Markdown files and folders that Git-ignore filtering left out.
        self.left_out: set[Path] = set()
        # Folders are compared as files, since macOS finds a folder whatever the case typed.
        self._identity = file_paths.identity(root)
        # Each folder read, by its real path, with the path that it was read by.
        self._read_folders: dict[Path, Path] = {root.resolve(): root}

    def pages(self) -> list[_Page]:
        """The folder's pages, with its title page first."""
        # The input folder's title page is beside it, so outside it.
        title = self.root.parent / f"{self.root.name}.md"
        if (
            self.root.name
            and title.is_file()
            and not self._is_ignored(title)
            and (not title.is_symlink() or self._inside(title))
        ):
            return self._pages_of(self.root, self._page(title))
        return self._pages_of(self.root)

    def _pages_of(self, directory: Path, title_page: _Page | None = None) -> list[_Page]:
        """The pages of *directory* and the folders in it, with *title_page* first, if given."""
        explicit_order = (directory / ".order").is_file()
        pages: list[_Page] = []
        entries = self._ordered_entries(directory)

        for entry in entries:
            if entry.startswith("."):
                continue
            path = directory / entry
            if path.is_dir():
                title = next(
                    (e for e in entries if e.lower().endswith(".md") and e[:-3] == entry), None
                )
                folder_title: _Page | None = None
                if title and (directory / title).is_file() and self._inside(directory / title):
                    folder_title = self._page(directory / title)
                if self._first_reading(path):
                    pages.extend(self._pages_of(path, folder_title))
                elif folder_title is not None:
                    # A skipped folder's title page is still a page.
                    pages.append(folder_title)
            elif path.is_file() and entry.lower().endswith(".md"):
                stem = entry[:-3]
                if (stem in entries and (directory / stem).is_dir()) or not self._inside(path):
                    continue
                if title_page is None and not (explicit_order and pages):
                    title_page = self._page(path)
                else:
                    pages.append(self._page(path))
        return pages if title_page is None else [title_page, *pages]

    def _page(self, path: Path) -> _Page:
        active().status(f"preparing {shown(path)}")
        active().detail(f"reading {shown(path)}")
        # A page is named as its folder lists it, as GitHub names it; _file_link_resolver also
        # finds one that a link spells in another case.
        return _Page(os.path.normpath(path), self._read(path))

    def _ordered_entries(self, directory: Path) -> list[str]:
        """The names in *directory*, ordered by its .order file if it has one."""
        entries = [entry.name for entry in directory.iterdir()]
        if self._respect_gitignore:
            ignored = git_ignored(entries, directory)
            entries = [e for e in entries if e not in ignored]
            for e in sorted(ignored):
                if not e.startswith(".") and (
                    e.lower().endswith(".md") or (directory / e).is_dir()
                ):
                    self._leave_out(directory / e)

        order_file = directory / ".order"
        if not order_file.is_file():
            return sorted(entries)
        lines = order_file.read_text(encoding="utf-8-sig").splitlines()
        # Build lookup: stem -> actual entry name. A directory owns its stem
        # so a same-stem title page (topic.md beside topic/) stays with it.
        stem_map: dict[str, str] = {}
        for e in entries:
            stem = e[:-3] if e.lower().endswith(".md") else e
            if stem not in stem_map or (directory / e).is_dir():
                stem_map[stem] = e
        listed = [stem_map[stem] for line in lines if (stem := line.strip()) in stem_map]
        # Each once, then the entries that .order leaves out.
        return list(dict.fromkeys([*listed, *sorted(entries)]))

    def _is_ignored(self, path: Path) -> bool:
        if self._respect_gitignore and path.name in git_ignored([path.name], path.parent):
            self._leave_out(path)
            return True
        return False

    def _leave_out(self, path: Path) -> None:
        if path not in self.left_out:
            self.left_out.add(path)
            active().detail(f"skipping {shown(path)}, which Git ignores")

    def _inside(self, path: Path) -> bool:
        """Whether *path*, wherever its links lead, is in the input folder; if not, say so.

        A folder from elsewhere could otherwise copy any file, such as an SSH key, into the HTML.
        """
        real = path.resolve()
        if any(file_paths.identity(folder) == self._identity for folder in (real, *real.parents)):
            return True
        active().warning(
            f"skipping {shown(path)}, which is outside {shown(self.root)}", kind=_SKIPPED
        )
        return False

    def _first_reading(self, folder: Path) -> bool:
        """Whether *folder* is in the input folder and not read yet; if not, say so."""
        if not self._inside(folder):
            return False
        real = folder.resolve()
        if real in self._read_folders:
            active().warning(
                f"skipping {shown(folder)}, the same folder as {shown(self._read_folders[real])}",
                kind=_SKIPPED,
            )
            return False
        self._read_folders[real] = folder
        return True


def collect_directory(
    root: Path,
    stats: dict[str, Counter[str]],
    respect_gitignore: bool = False,
    *,
    embed: Callable[[MarkdownDocument], None] | None = None,
    repository: Path | None = None,
) -> dict[str, _pandoc.JSONValue]:
    """Collect the Markdown files of the folder *root* into one Pandoc JSON document, with the
    combined document's heading identifiers and cross-file links to them. *repository* is the
    root of the Git work tree that holds *root*, if any.

    Raises MarkdownError when no file has any content, naming
    --no-respect-gitignore if Git-ignore filtering left out Markdown files or
    folders.
    """

    def read(path: Path) -> MarkdownDocument:
        content = path.read_text(encoding="utf-8-sig")
        return prepare_page(content, str(path), stats, embed=embed, repository=repository)

    reader = _FolderReader(root, read, respect_gitignore=respect_gitignore)
    pages = [page for page in reader.pages() if page.document.ast["blocks"]]
    if not pages:
        reason = "no Markdown to render"
        if reader.left_out:
            reason += " once Git-ignored files are skipped; --no-respect-gitignore includes them"
        raise MarkdownError(reason)
    _link_pages(pages)
    # The first page's metadata, such as a title block, is the document's.
    first = pages[0].document.ast
    return {
        "pandoc-api-version": first["pandoc-api-version"],
        "meta": first["meta"],
        "blocks": [block for page in pages for block in _blocks(page.document)],
    }


def _link_pages(pages: list[_Page]) -> None:
    """Give the headings of *pages* their identifiers in the combined document, and lead the
    links between the pages, and within each, to them."""
    headers = [header_blocks(_blocks(page.document)) for page in pages]
    combined = iter(
        combined_identifiers(
            headers, reader=READER, api=pages[0].document.ast["pandoc-api-version"]
        )
    )
    # Each file's first heading identifier, and its anchors' identifiers in the combined document.
    file_slug_map: dict[str, str] = {}
    file_anchor_map: dict[str, dict[str, str]] = {}
    for page, page_headers in zip(pages, headers, strict=True):
        anchors: dict[str, str] = {}
        for header in page_headers:
            identifier = next(combined)
            anchors[header.identifier] = identifier
            file_slug_map.setdefault(page.path, identifier)
            # Pandoc reads the combined document as JSON, so it keeps these identifiers.
            header.set_identifier(identifier)
        # Other elements, such as HTML anchors, keep their ids in the combined document.
        for element_id in page.document.element_ids:
            anchors.setdefault(element_id, element_id)
        file_anchor_map[page.path] = anchors

    resolve_file = _file_link_resolver(file_slug_map, file_anchor_map)

    def remap(page: _Page, target: str, image: bool) -> str:
        if image:
            return target
        if not target.startswith("#"):
            return resolve_file(target, page.path)
        anchor = file_anchor_map[page.path].get(unquote(target[1:]))
        return f"#{quote(anchor, safe='')}" if anchor is not None else target

    for page in pages:
        page.document.transform_targets(partial(remap, page))


def _blocks(document: MarkdownDocument) -> list[_pandoc.JSONValue]:
    blocks = document.ast["blocks"]
    if not isinstance(blocks, list):
        raise MarkdownError("pandoc JSON did not include a blocks list")
    return blocks


def _file_link_resolver(
    file_slug_map: dict[str, str],
    file_anchor_map: dict[str, dict[str, str]],
) -> Callable[[str, str], str]:
    """Build a target mapper from collected ``.md`` paths to internal heading links, which also
    takes the page that holds the link.

    When multiple files are combined into a single document, cross-file
    links (e.g. ``[text](./Other-File.md)`` or ``[text](./Other.md#section)``)
    should point to the corresponding heading anchor inside the combined
    document instead of an external file.

    *file_slug_map* maps normalised file paths to the slug of each file's first
    heading (for bare links).  *file_anchor_map* maps each normalised file path
    to ``{file-local slug: combined-document slug}`` for every heading, so a
    ``#fragment`` link is remapped to the anchor the target heading actually
    receives once duplicate slugs across the merged document are suffixed
    (``-1``, ``-2``, ...); and each other element's id, such as an HTML
    anchor's, to itself.

    A ``.md`` link whose target file is not among the collected files, whose
    target has no headings, or whose ``#fragment`` does not match any heading or
    other anchor in the collected target file keeps only its text and is reported
    once for each page, so broken cross-file links surface without silently
    guessing a destination. A link that spells the path of exactly one collected
    file in another case leads to that file, as Azure DevOps finds it, and is
    reported, since GitHub does not.

    """
    warned: set[tuple[str, str]] = set()
    warned_case: set[str] = set()
    pages_without_case: dict[str, list[str]] = defaultdict(list)
    for page in file_anchor_map:
        pages_without_case[page.casefold()].append(page)

    def _page(normalized: str, file_path: str) -> str:
        """The collected page that *normalized*, a link's path, names, if it names one only in
        another case; else *normalized*."""
        if normalized in file_anchor_map:
            return normalized
        match pages_without_case.get(normalized.casefold()):
            case [page]:
                if normalized not in warned_case:
                    warned_case.add(normalized)
                    active().warning(
                        f"cross-file link to '{file_path}' leads to '{file_paths.url_path(page)}',"
                        " which it spells in another case; GitHub does not find it",
                        kind="cross-file link in another case",
                    )
                return page
            case _:
                return normalized

    def _unresolved(link: str, reason: str, page: str) -> str:
        """No target for *link*, which is reported once for the *page* that holds it."""
        if (page, link) not in warned:
            warned.add((page, link))
            active().warning(
                f"unresolved cross-file link to '{link}' ({reason}); kept as plain text",
                kind=_UNRESOLVED,
                where=where(page),
            )
        return ""

    def _replace(path: str, page: str) -> str:
        url = urlsplit(path)
        file_path, fragment = url.path, url.fragment

        # Only handle local .md files (skip external URLs such as https://.../x.md)
        if url.scheme or url.netloc or not file_path.lower().endswith(".md"):
            return path
        if url.query:
            reason = "query parameters cannot be represented by an internal heading link"
            return _unresolved(path, reason, page)

        normalized = _page(os.path.normpath(file_paths.file_path(file_path)), file_path)
        if normalized not in file_anchor_map:
            return _unresolved(file_path, "target not found among collected files", page)

        if fragment:
            # Remap the author's file-local anchor to the combined-document slug.
            combined = file_anchor_map[normalized].get(unquote(fragment))
            if combined is None:
                reason = "heading or anchor not found in target file"
                return _unresolved(f"{file_path}#{fragment}", reason, page)
            return f"#{quote(combined, safe='')}"
        # Link to the file's first heading
        slug = file_slug_map.get(normalized)
        if slug is None:
            return _unresolved(file_path, "target file has no headings", page)
        return f"#{quote(slug, safe='')}"

    return _replace
