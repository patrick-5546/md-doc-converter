"""Prepare Markdown for the renderer, as one Pandoc JSON document.

Each file's text passes through TEXT_TRANSFORMS, is parsed once with the renderer's reader, and
its parsed document passes through TARGET_TRANSFORMS and an ImageEmbedder. collect_directory
joins a folder's files as document trees, each keeping its references, footnotes and lists.
docs/rendering.md says what users see.
"""

import base64
import os
import posixpath
import re
import secrets
import subprocess
from collections import Counter, defaultdict
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import quote, unquote, urldefrag, urlsplit, urlunsplit

from md_doc_converter import executables
from md_doc_converter import pandoc as _pandoc
from md_doc_converter.console import active, shown
from md_doc_converter.download import DownloadError, download
from md_doc_converter.gitignore import git_ignored
from md_doc_converter.markdown import file_paths
from md_doc_converter.markdown.document import READER as _RENDERER_READER
from md_doc_converter.markdown.document import MarkdownDocument, MarkdownError
from md_doc_converter.markdown.headings import combined_identifiers, header_blocks
from md_doc_converter.markdown.syntax import (
    container_line,
    inline_code_spans,
    markdown_prose_lines,
    transform_outside_code,
)
from md_doc_converter.media_types import IMAGE_TYPES, MEDIA_TYPE

# Text transforms return the text; target transforms edit a parsed MarkdownDocument. Each takes
# the file's *source_path*, None when unknown, and a Counter of its own, *stats*, of its changes.
# A target transform also takes the *repository* that holds the file, the root of its Git work
# tree, or None outside Git.


def remove_html_comments(
    document: MarkdownDocument,
    source_path: str | None,
    stats: Counter[str],
    *,
    repository: Path | None,
) -> None:
    """Remove HTML comments, which GitHub and Azure DevOps leave out of their pages too.

    A comment in the text of an element such as ``<pre>`` stays, as raw HTML is not edited.
    """
    removed = document.remove_comments()
    if removed:
        stats["comments removed"] += removed


def _from_repository(path: str, repository: Path | None) -> str | None:
    """The URL path in *repository* of a target whose URL path, *path*, starts with one slash, as
    GitHub reads it; None for any other path, or outside Git."""
    if repository is None or not file_paths.root_relative(path):
        return None
    return posixpath.normpath(posixpath.join(file_paths.url_path(str(repository)), path[1:]))


def _local_file(path: str, source_dir: Path, repository: Path | None) -> Path:
    """The file that a local target's URL path, *path*, names: in *repository*, as
    _from_repository reads it, or else from *source_dir*, the folder of the file it is in."""
    rooted = _from_repository(path, repository)
    if rooted is None:
        return source_dir / file_paths.file_path(path)
    return Path(file_paths.file_path(rooted))


def _warn_local_link(target: str, source_path: str | None) -> None:
    active().warning(
        f"link to local file '{target}' (not in the output); kept as plain text",
        kind="link to a local file; kept as plain text",
        where=_where(source_path),
    )


def drop_local_links(
    document: MarkdownDocument,
    source_path: str | None,
    stats: Counter[str],
    *,
    repository: Path | None,
) -> None:
    """Keep only the text of each link to a local file, by path or file: URL, which the output's
    readers do not have, and name each target once. Links to .md files are left to
    drop_crossfile_md_links and _file_link_resolver, which know the pages in the output.
    """
    warned: set[str] = set()

    def _drop(target: str, image: bool) -> str:
        url = urlsplit(target)
        # The drive of a Windows path, such as C:/data/map.xlsx, reads as a scheme.
        named_locally = url.scheme == "file" or len(url.scheme) < 2
        local = named_locally and not url.netloc and (url.path or url.query)
        if image or not local or (not url.scheme and url.path.lower().endswith(".md")):
            return target
        if target not in warned:
            warned.add(target)
            _warn_local_link(target, source_path)
        return ""

    document.transform_targets(_drop)


def resolve_relative_paths(
    document: MarkdownDocument,
    source_path: str | None,
    stats: Counter[str],
    *,
    repository: Path | None,
) -> None:
    """Resolve local link/image URL paths without changing titles, queries or fragments: a
    relative path from *source_path*'s folder, and one that starts with / from *repository*."""
    if source_path is None:
        return

    source_dir = os.path.dirname(source_path)  # noqa: PTH120
    # Link targets are URL paths. Encode filesystem characters without decoding
    # reserved URL delimiters.
    directory = file_paths.url_path(source_dir)

    def _resolve(target: str, _image: bool) -> str:
        url = urlsplit(target)
        if url.scheme or url.netloc or not url.path:
            return target
        resolved = _from_repository(url.path, repository)
        if resolved is None:
            if not source_dir or url.path.startswith("/"):
                return target
            # A path on another share, such as \\server\share\chart.png on Windows, is not relative.
            if file_paths.elsewhere(file_paths.file_path(url.path), source_path):
                return target
            resolved = posixpath.normpath(posixpath.join(directory, url.path))
        result = urlunsplit(("", "", resolved, url.query, url.fragment))
        if result != target:
            stats["paths resolved"] += 1
        return result

    document.transform_targets(_resolve)


# Pandoc's Markdown reader ends a pipe-table cell at one of these HTML tags and drops the
# rest of the cell (checked with Pandoc 3.14); GFM renderers show the whole cell.
_CELL_BLOCK_TAG_RE = re.compile(
    r"</?(address|article|aside|blockquote|body|canvas|caption|center|dd|details|dir|div|dl|"
    r"dt|fieldset|figcaption|figure|footer|form|h[1-6]|head|header|hgroup|hr|html|li|main|"
    r"menu|nav|ol|p|pre|script|section|summary|table|tbody|td|textarea|tfoot|th|thead|title|"
    r"tr|ul)(?=[ \t/>]|$)",
    re.IGNORECASE,
)


def _table_delimiter_row(line: str) -> bool:
    stripped = line.strip()
    return (
        "|" in stripped
        and "-" in stripped
        and all(
            re.fullmatch(r"[ \t]*:?-+:?[ \t]*", cell) for cell in stripped.strip("|").split("|")
        )
    )


def warn_block_html_in_table_cells(text: str, source_path: str | None, stats: Counter[str]) -> str:
    """Warn about a pipe table with a block-level HTML tag, such as <ul> or <p>, in a cell.

    A read-only check. It runs before the other transforms, so its line numbers are the
    source file's. Tags in code are ignored.
    """
    lines = [container_line(line)[1] for line in text.splitlines()]
    prose = markdown_prose_lines(text)
    index = 0
    while index + 1 < len(lines):
        if not (
            index in prose
            and index + 1 in prose
            and "|" in lines[index]
            and _table_delimiter_row(lines[index + 1])
        ):
            index += 1
            continue
        end = index + 2
        while end < len(lines) and end in prose and lines[end].strip():
            end += 1
        tags: list[str] = []
        first: int | None = None
        for row in range(index, end):
            line = lines[row]
            for start, stop in reversed(inline_code_spans(line)):
                line = line[:start] + line[stop:]
            for match in _CELL_BLOCK_TAG_RE.finditer(line):
                first = row if first is None else first
                if match.group(1).casefold() not in tags:
                    tags.append(match.group(1).casefold())
        if first is not None:
            active().warning(
                f"HTML {', '.join(f'<{tag}>' for tag in tags)} in a Markdown table cell; "
                "rendering drops the rest of such a cell -- write the cell's lines with <br>, "
                "or make the table HTML",
                kind="HTML block tag in a Markdown table cell",
                where=_where(source_path, first + 1),
            )
        index = end
    return text


# A fence whose info string has more words after its first, such as ```python title="x.py".
# The first word is its language, unless it begins with "{", Pandoc's attribute syntax.
_LONG_INFO_STRING_RE = re.compile(r"(?:`{3,}|~{3,})[ \t]*[^\s{]\S*[ \t]+\S")
_LONG_INFO_FENCE_RE = re.compile(
    r"(?P<container>(?:[ \t]*(?:>|[-+*]|\d{1,9}[.)]))*[ \t]*)(?P<fence>`{3,}|~{3,})[ \t]*"
    r"(?P<info>(?P<language>[^\s{]\S*)[ \t]+\S.*)"
)
# Lines as CommonMark counts them, each with its line ending.
_LINES_RE = re.compile(r"[^\r\n]*(?:\r\n?|\n)|[^\r\n]+$")


def _parsed_blocks(markdown: str, reader: str) -> list[_pandoc.JSONValue]:
    try:
        parsed = _pandoc.parse_markdown(markdown, reader=reader, description="preparing Markdown")
        return parsed.blocks
    except _pandoc.PandocError as error:
        raise MarkdownError(str(error)) from error


def _info_string_lines(node: object) -> set[int]:
    """The lines on which the fences with an info string in Pandoc JSON *node*, read with
    sourcepos, start: those of the code blocks with a class."""
    lines: set[int] = set()
    if isinstance(node, list):
        for child in node:
            lines |= _info_string_lines(child)
    elif isinstance(node, dict) and node.get("t") != "CodeBlock":
        for child in node.values():
            lines |= _info_string_lines(child)
    elif isinstance(node, dict):
        match node.get("c"):
            case [[_, [_, *_], [*attributes]], _]:
                for attribute in attributes:
                    match attribute:
                        case ["data-pos", str(position)] if line := re.match(r"(\d+):", position):
                            lines.add(int(line.group(1)) - 1)
    return lines


def trim_fence_info_strings(text: str, source_path: str | None, stats: Counter[str]) -> str:
    """Read a fence's info string as GitHub does: by its first word, the language.

    Pandoc's Markdown reader reads a fence with more words, such as ```python title="x.py" or
    ```js {1,3}, as the start of inline code, which runs the block's lines together. Such a
    fence keeps only its language. A fence that Pandoc reads, such as
    ```python {.numberLines}, is left as it is, and so is one shown inside a code block.
    """
    if not _LONG_INFO_STRING_RE.search(text):
        return text
    lines = _LINES_RE.findall(text)
    # GitHub's reading of the document says which lines open code blocks.
    openers = _info_string_lines(_parsed_blocks(text, "gfm-yaml_metadata_block+sourcepos"))
    fences = [
        (index, fence)
        for index in sorted(openers)
        if (fence := _LONG_INFO_FENCE_RE.fullmatch(lines[index].rstrip("\r\n")))
    ]
    # One parse says which of them Pandoc reads; each is in a div of its own.
    probe = "".join(
        f"::: probe\n{fence['fence']}{fence['info']}\nx\n{fence['fence']}\n\n:::\n\n"
        for _, fence in fences
    )
    divs = _parsed_blocks(probe, _RENDERER_READER)
    for (index, fence), div in zip(fences, divs, strict=True):
        match div.get("c") if isinstance(div, dict) else None:
            case [_, [dict() as first, *_]] if first.get("t") == "CodeBlock":
                continue
        ending = lines[index][len(lines[index].rstrip("\r\n")) :]
        lines[index] = f"{fence['container']}{fence['fence']}{fence['language']}{ending}"
        stats["fence info strings trimmed"] += 1
    return "".join(lines)


def strip_ado_macros(text: str, source_path: str | None, stats: Counter[str]) -> str:
    """Remove Azure DevOps wiki macro lines such as [[_TOC_]] and [[_TOSP_]], outside code.

    Each leaves an empty line, so the lines after it keep their numbers.
    """

    def _strip(prose: str) -> str:
        prose, removed = re.subn(r"^\[\[_(?:TOC|TOSP)_\]\][ \t]*$", "", prose, flags=re.MULTILINE)
        if removed:
            stats["macros removed"] += removed
        return prose

    return transform_outside_code(text, _strip)


def escape_bit_ranges(text: str, source_path: str | None, stats: Counter[str]) -> str:
    r"""Escape the brackets of bit notation that would define a link reference, such as
    [1:0]: Mode.

    Such a line, list item or block quote defines the label 1:0, and Pandoc then links every
    [1:0] in the document. So does the text that starts a block-level HTML element, such as
    <td>[1:0]: Mode</td>, which Pandoc reads as Markdown. \[1:0\] shows the same text and
    defines nothing. Code, which would show the backslashes, is left as it is.
    """

    def _sub(m: re.Match[str]) -> str:
        stats["bit-range definitions defused"] += 1
        return f"{m.group(1)}\\[{m.group(2)}\\]"

    def _escape_prose(prose: str) -> str:
        # ``[N]:`` at a block start: optional indent, then any blockquote/list
        # markers, then the token immediately before a colon.
        prose = re.sub(
            r"(?m)^([ \t]*(?:(?:>|[-*+]|\d+[.)])[ \t]*)*)\[(\d+(?::\d+)?)\](?=:)",
            _sub,
            prose,
        )
        # ...or right after a block-level HTML start tag whose content Pandoc
        # parses as Markdown; raw-text elements such as <pre> are left alone.
        return re.sub(
            r"(<(?:td|th|li|p|div|dd|dt|caption|blockquote|summary|details|figcaption|figure"
            r"|section|aside|article|header|footer|center)\b[^<>]*>[ \t]*)"
            r"\[(\d+(?::\d+)?)\](?=:)",
            _sub,
            prose,
            flags=re.IGNORECASE,
        )

    return transform_outside_code(text, _escape_prose)


def warn_broken_images(
    document: MarkdownDocument,
    source_path: str | None,
    stats: Counter[str],
    *,
    repository: Path | None,
) -> None:
    """Warn, once each, about the images whose local file is missing, and those whose data URI
    holds no data, which render blank, such as the data:image/x-emf;base64... that MarkItDown
    writes for an image. Data that is not base64, such as an SVG image's URL-encoded text, is
    reported only when it is empty.

    It runs before resolve_relative_paths, so local paths are still as the file writes them.
    """
    source_dir = Path(source_path).parent if source_path else Path()
    warned_files: set[str] = set()
    warned_placeholders: set[str] = set()

    def _check_missing(raw: str) -> None:
        if source_path is None:
            return
        url = urlsplit(raw)
        if url.scheme or url.netloc or not url.path:
            return
        path = unquote(url.path)
        resolved = os.path.normpath(_local_file(url.path, source_dir, repository))
        # The embedder reports an image on another share, which is not looked at.
        if file_paths.elsewhere(resolved, source_path):
            return
        if resolved not in warned_files and not Path(resolved).is_file():
            warned_files.add(resolved)
            active().warning(
                f"missing image '{path}'", kind="missing image", where=_where(source_path)
            )

    def _check_placeholder(uri: str) -> None:
        header, sep, data = uri.partition(",")
        if header.casefold().endswith(";base64"):
            has_data = re.fullmatch(r"[A-Za-z0-9+/=\s]{8,}", data.strip()) is not None
        else:
            has_data = bool(data.strip())
        if sep and has_data:
            return
        fmt_match = re.match(r"data:image/([a-z0-9.+-]+)", uri, re.IGNORECASE)
        fmt = fmt_match.group(1).lower() if fmt_match else "?"
        if uri in warned_placeholders:
            return
        warned_placeholders.add(uri)
        active().warning(
            f"placeholder image with no data: empty or truncated 'image/{fmt}' data URI",
            kind="placeholder image with no data",
            where=_where(source_path),
        )

    def _check(target: str, image: bool) -> str:
        if image:
            if target.startswith("data:image/"):
                _check_placeholder(target)
            else:
                _check_missing(target)
        return target

    document.transform_targets(_check)


def warn_missing_anchors(
    document: MarkdownDocument,
    source_path: str | None,
    stats: Counter[str],
    *,
    repository: Path | None,
) -> None:
    """Warn about same-file ``[text](#anchor)`` links that match no heading or other anchor."""
    anchors = document.anchors
    warned: set[str] = set()

    def _check(target: str, image: bool) -> str:
        if not image and target.startswith("#"):
            decoded = unquote(target[1:])
            if decoded and decoded not in anchors and decoded not in warned:
                warned.add(decoded)
                active().warning(
                    f"broken anchor '{target}' (no matching heading or anchor)",
                    kind="broken anchor (no matching heading or anchor)",
                    where=_where(source_path),
                )
        return target

    document.transform_targets(_check)


def warn_undefined_references(text: str, source_path: str | None, stats: Counter[str]) -> str:
    """Warn about full and collapsed reference links and images, [text][label], [label][] and
    ![text][label], whose label has no definition, so that they render as literal text; each
    label once.

    Code is not read, for references or definitions. Bit notation, such as [1][15:0], and
    shortcut references, [label], which other bracketed text resembles, are not checked.
    """

    def _norm(label: str) -> str:
        # Reference labels are case-insensitive and whitespace-normalized.
        return re.sub(r"\s+", " ", label.strip()).casefold()

    # Collect defined link reference labels: ``[label]: url``.
    defined_labels: set[str] = set()

    def _collect_definitions(prose: str) -> str:
        defined_labels.update(
            _norm(match.group(1))
            for match in re.finditer(r"(?m)^ {0,3}\[((?:\\.|[^\]\\])+)\]:\s+\S", prose)
        )
        return prose

    transform_outside_code(text, _collect_definitions)

    warned: set[str] = set()

    def _check_prose(prose: str) -> str:
        # Full/collapsed reference links and reference images; the ``][`` is what
        # distinguishes these from inline links ``[text](url)``.
        # A backslash only starts an escape: when it could also match as plain text, every
        # escape after a "[" doubled the work of a failed match.
        pattern = r"(?<!\\)(!?)\[((?:\\[\s\S]|[^\[\]\\]|\[[^\]]*\])*)\]\[((?:\\.|[^\]\\])*)\]"
        for match in re.finditer(pattern, prose):
            first, second = match.group(2), match.group(3)
            # Collapsed form ``[label][]`` uses the first bracket as the label.
            label = second if second.strip() else first
            norm = _norm(label)
            # Skip empty, bit-index/range, and defined labels.
            if not norm or re.fullmatch(r"\d+(?::\d+)?", norm):
                continue
            if norm in defined_labels or norm in warned:
                continue
            warned.add(norm)
            noun = "image" if match.group(1) else "link"
            active().warning(
                f"undefined reference {noun} '[{label}]' (no matching '[{label}]:' "
                "definition; renders as literal text -- use an inline link [text](url))",
                kind="undefined reference link (renders as literal text)",
                where=_where(source_path),
            )
        return prose

    transform_outside_code(text, _check_prose)
    return text


def drop_crossfile_md_links(
    document: MarkdownDocument,
    source_path: str | None,
    stats: Counter[str],
    *,
    repository: Path | None,
) -> None:
    """Keep only the text of the links to .md files, which only rendering a folder turns into
    heading links, and name each target once; one to a missing file is broken. On Windows, a file
    on a share other than the input's is not looked at, as a URL is not."""
    if source_path is None:
        return

    source_dir = Path(source_path).parent
    warned: set[str] = set()

    def _drop(target: str, image: bool) -> str:
        url = urlsplit(target)
        if image or url.scheme or url.netloc or not url.path.lower().endswith(".md"):
            return target
        if target in warned:
            return ""
        warned.add(target)
        linked = _local_file(url.path, source_dir, repository)
        if file_paths.elsewhere(str(linked), source_path):
            _warn_local_link(target, source_path)
        elif linked.is_file():
            active().warning(
                f"cross-file link to '{target}' is plain text in single-file output; "
                "render the containing folder instead",
                kind="cross-file link in single-file output",
                where=_where(source_path),
            )
        else:
            active().warning(
                f"broken cross-file link to '{target}' (target file not found); kept as plain text",
                kind="broken cross-file link (target file not found)",
                where=_where(source_path),
            )
        return ""

    document.transform_targets(_drop)


@dataclass(frozen=True)
class _CollectedMarkdown:
    path: str
    document: MarkdownDocument


def _where(source_path: str | None, line: int | None = None) -> str:
    """Where a message points: the file *source_path*, at *line* when it is known."""
    if source_path is None:
        return ""
    return f"{shown(source_path)}:{line}" if line else shown(source_path)


_UNRESOLVED = "unresolved cross-file link"
_SKIPPED = "page or folder skipped"

# The transforms, in the order they run: on each file's text, then on its parsed document.
TEXT_TRANSFORMS = [
    warn_block_html_in_table_cells,
    trim_fence_info_strings,
    strip_ado_macros,
    escape_bit_ranges,
    warn_undefined_references,
]
TARGET_TRANSFORMS = [
    remove_html_comments,
    warn_broken_images,
    drop_local_links,
    resolve_relative_paths,
    warn_missing_anchors,
]


def _prepare_document(
    text: str,
    source_path: str | None = None,
    stats: dict[str, Counter[str]] | None = None,
    *,
    single_file: bool = False,
    embed: Callable[[MarkdownDocument], None] | None = None,
    repository: Path | None = None,
) -> MarkdownDocument:
    """Run text cleanup and target transforms with one parse per source file.

    *stats*, when provided, is a mapping (created by the caller so it can be
    shared across many files) from transform name to a Counter of the changes
    that transform made; :func:`print_stats` summarizes it at end of run.
    """
    if stats is None:
        stats = defaultdict(Counter)
    for transform in TEXT_TRANSFORMS:
        text = transform(text, source_path, stats[transform.__name__])
    document = MarkdownDocument(text, source=source_path)
    if single_file:
        drop_crossfile_md_links(
            document, source_path, stats["drop_crossfile_md_links"], repository=repository
        )
    for target_transform in TARGET_TRANSFORMS:
        target_transform(
            document, source_path, stats[target_transform.__name__], repository=repository
        )
    if embed is not None:
        embed(document)
    return document


def preprocess(
    text: str,
    source_path: str | None = None,
    stats: dict[str, Counter[str]] | None = None,
    *,
    single_file: bool = False,
    embed: Callable[[MarkdownDocument], None] | None = None,
    repository: Path | None = None,
) -> dict[str, _pandoc.JSONValue]:
    """The prepared document, as Pandoc JSON; its source is not changed."""
    return _prepare_document(
        text, source_path, stats, single_file=single_file, embed=embed, repository=repository
    ).ast


def print_stats(stats: dict[str, Counter[str]]) -> None:
    """Report, with --verbose, what the transforms changed, in pipeline order.

    Each change is named in the plural, such as "macros removed", so its count follows it.
    """
    changes = [
        f"{change}: {count}"
        for transform in (*TEXT_TRANSFORMS, *TARGET_TRANSFORMS)
        for change, count in (stats.get(transform.__name__) or Counter[str]()).items()
    ]
    if changes:
        active().detail(f"prepared the Markdown ({', '.join(changes)})")


def _identity(path: Path) -> tuple[int, int]:
    """The device and inode of the file that *path* leads to."""
    info = path.stat()
    return info.st_dev, info.st_ino


def collect_directory(
    root: Path,
    stats: dict[str, Counter[str]],
    respect_gitignore: bool = False,
    *,
    embed: Callable[[MarkdownDocument], None] | None = None,
    repository: Path | None = None,
) -> dict[str, _pandoc.JSONValue]:
    """Collect the Markdown files of the folder *root*, as docs/rendering.md's "Folder input"
    chooses and orders them, into one Pandoc JSON document, with the combined document's heading
    identifiers and cross-file links to them. *repository* is the root of the Git work tree that
    holds *root*, if any.

    Raises MarkdownError when no file has any content, naming
    --no-respect-gitignore if Git-ignore filtering left out Markdown files or
    folders.
    """
    # Each file's first heading identifier, and its anchors' identifiers in the combined document.
    file_slug_map: dict[str, str] = {}
    file_anchor_map: dict[str, dict[str, str]] = {}
    # The Markdown files and folders that Git-ignore filtering left out.
    left_out: set[Path] = set()

    def _leave_out(path: Path) -> None:
        if path not in left_out:
            left_out.add(path)
            active().detail(f"skipping {shown(path)}, which Git ignores")

    def _is_ignored(file_path: Path) -> bool:
        if not respect_gitignore:
            return False
        if file_path.name in git_ignored([file_path.name], file_path.parent):
            _leave_out(file_path)
            return True
        return False

    # A folder from elsewhere could otherwise copy any file, such as an SSH key, into the HTML.
    # Folders are compared as files, since macOS finds a folder whatever the case typed.
    input_folder = _identity(root)
    # Each folder read, by its real path, with the path that it was read by.
    read_folders: dict[Path, Path] = {root.resolve(): root}

    def _inside(path: Path) -> bool:
        """Whether *path*, wherever its links lead, is in the input folder; if not, say so."""
        real = path.resolve()
        if any(_identity(folder) == input_folder for folder in (real, *real.parents)):
            return True
        active().warning(f"skipping {shown(path)}, which is outside {shown(root)}", kind=_SKIPPED)
        return False

    def _first_reading(folder: Path) -> bool:
        """Whether *folder* is in the input folder and not read yet; if not, say so."""
        if not _inside(folder):
            return False
        real = folder.resolve()
        if real in read_folders:
            active().warning(
                f"skipping {shown(folder)}, the same folder as {shown(read_folders[real])}",
                kind=_SKIPPED,
            )
            return False
        read_folders[real] = folder
        return True

    def _ordered_entries(directory: Path) -> list[str]:
        """Return directory entries ordered by .order file if present."""
        order_file = directory / ".order"
        entries = [entry.name for entry in directory.iterdir()]

        if respect_gitignore:
            ignored = git_ignored(entries, directory)
            entries = [e for e in entries if e not in ignored]
            for e in sorted(ignored):
                if not e.startswith(".") and (
                    e.lower().endswith(".md") or (directory / e).is_dir()
                ):
                    _leave_out(directory / e)

        if order_file.is_file():
            lines = order_file.read_text(encoding="utf-8-sig").splitlines()
            order = [line.strip() for line in lines if line.strip()]
            # Build lookup: stem -> actual entry name. A directory owns its stem
            # so a same-stem title page (topic.md beside topic/) stays with it.
            stem_map: dict[str, str] = {}
            for e in entries:
                stem = e.removesuffix(".md") if e.lower().endswith(".md") else e
                if stem not in stem_map or (directory / e).is_dir():
                    stem_map[stem] = e
            ordered = []
            seen = set()
            for stem in order:
                if stem in stem_map and stem_map[stem] not in seen:
                    ordered.append(stem_map[stem])
                    seen.add(stem_map[stem])
            # Append remaining entries not in .order
            ordered.extend(e for e in sorted(entries) if e not in seen)
            return ordered

        return sorted(entries)

    def _read_md(file_path: Path) -> _CollectedMarkdown:
        """Read a Markdown file and run all transforms."""
        active().status(f"preparing {shown(file_path)}")
        active().detail(f"reading {shown(file_path)}")
        content = file_path.read_text(encoding="utf-8-sig")
        document = _prepare_document(
            content, source_path=str(file_path), stats=stats, embed=embed, repository=repository
        )
        # A page is named as its folder lists it, as GitHub names it; _file_link_resolver also
        # finds one that a link spells in another case.
        return _CollectedMarkdown(os.path.normpath(file_path), document)

    def _collect(
        directory: Path, title_content: _CollectedMarkdown | None = None
    ) -> list[_CollectedMarkdown]:
        """Recursively collect Markdown content from *directory*.

        If *title_content* is provided, it is used as the title page.
        """
        explicit_order = (directory / ".order").is_file()
        parts: list[_CollectedMarkdown] = []
        entries = _ordered_entries(directory)

        for entry in entries:
            if entry.startswith("."):
                continue
            full_path = directory / entry
            if full_path.is_dir():
                sibling_md = directory / f"{entry}.md"
                sub_title: _CollectedMarkdown | None = None
                if sibling_md.name in entries and sibling_md.is_file() and _inside(sibling_md):
                    sub_title = _read_md(sibling_md)
                if _first_reading(full_path):
                    parts.extend(_collect(full_path, sub_title))
                elif sub_title is not None:
                    # A skipped folder's title page is still a page.
                    parts.append(sub_title)
            elif full_path.is_file() and entry.lower().endswith(".md"):
                stem = entry.removesuffix(".md") if entry.lower().endswith(".md") else entry
                if (stem in entries and (directory / stem).is_dir()) or not _inside(full_path):
                    continue
                if title_content is None and not (explicit_order and parts):
                    title_content = _read_md(full_path)
                else:
                    parts.append(_read_md(full_path))

        all_parts: list[_CollectedMarkdown] = []
        if title_content:
            all_parts.append(title_content)
        all_parts.extend(parts)
        return all_parts

    # The input folder's title page is beside it, so outside it.
    sibling_md = root.parent / f"{root.name}.md"
    title_content: _CollectedMarkdown | None = None
    if (
        root.name
        and sibling_md.is_file()
        and not _is_ignored(sibling_md)
        and (not sibling_md.is_symlink() or _inside(sibling_md))
    ):
        title_content = _read_md(sibling_md)

    collected = _collect(root, title_content)
    pages = [item for item in collected if item.document.ast["blocks"]]
    if not pages:
        reason = "no Markdown to render"
        if left_out:
            reason += " once Git-ignored files are skipped; --no-respect-gitignore includes them"
        raise MarkdownError(reason)
    headers = [header_blocks(_blocks(item.document)) for item in pages]
    combined = combined_identifiers(
        headers,
        reader=_RENDERER_READER,
        api=pages[0].document.ast["pandoc-api-version"],
    )

    index = 0
    for item, page in zip(pages, headers, strict=True):
        identifiers = combined[index : index + len(page)]
        index += len(page)
        anchors: dict[str, str] = {}
        for header, identifier in zip(page, identifiers, strict=True):
            if not header.in_table:
                anchors[header.identifier] = identifier
                file_slug_map.setdefault(item.path, identifier)
            # Pandoc reads the combined document as JSON, so it keeps these identifiers.
            header.set_identifier(identifier)
        # Other elements, such as HTML anchors, keep their ids in the combined document.
        for element_id in item.document.element_ids:
            anchors.setdefault(element_id, element_id)
        file_anchor_map[item.path] = anchors

    resolve_file = _file_link_resolver(file_slug_map, file_anchor_map)

    def _remap_links(item: _CollectedMarkdown) -> None:
        anchors = file_anchor_map[item.path]

        def _remap(target: str, image: bool) -> str:
            if image:
                return target
            if not target.startswith("#"):
                return resolve_file(target, item.path)
            combined_anchor = anchors.get(unquote(target[1:]))
            return f"#{quote(combined_anchor, safe='')}" if combined_anchor is not None else target

        item.document.transform_targets(_remap)

    blocks: list[_pandoc.JSONValue] = []
    for item in pages:
        _remap_links(item)
        blocks.extend(_blocks(item.document))
    # The first page's metadata, such as a title block, is the document's.
    first = pages[0].document.ast
    return {
        "pandoc-api-version": first["pandoc-api-version"],
        "meta": first["meta"],
        "blocks": blocks,
    }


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
                where=_where(page),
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


@dataclass(frozen=True)
class PreparedDocument:
    """The document ready for Pandoc, as Pandoc JSON; the image targets in it that were not
    embedded; and the data of those that were."""

    document: dict[str, _pandoc.JSONValue]
    # Each was reported with its reason, so Pandoc, which cannot read them, need not repeat it.
    unembedded: frozenset[str] = frozenset()
    # The base64 data of each embedded image, by the placeholder that stands for it in
    # *document*.
    images: Mapping[str, str] = field(default_factory=dict)

    def embed_images(self, text: str) -> str:
        """*text*, such as the HTML that Pandoc writes, with each image's data in its place."""
        return embed_images(text, self.images)


# Stands for an embedded image's data in the document that Pandoc reads; see ImageEmbedder.
# Pandoc's Markdown reader, which reads a folder's headings again (heading-ids.lua), reads no
# image whose base64 data URI holds other characters, so a placeholder is 32 base64 letters
# and digits.
IMAGE_PLACEHOLDER = re.compile(r"MdcImage[0-9a-f]{16}[0-9]{8}")


def embed_images(text: str, images: Mapping[str, str]) -> str:
    """*text* with each placeholder in *images* replaced by the image data it stands for."""
    if not images:
        return text
    return IMAGE_PLACEHOLDER.sub(lambda match: images.get(match.group(), match.group()), text)


def _git_toplevel(directory: Path) -> Path | None:
    """The root of the Git work tree that holds *directory*, if Git is available."""
    git = executables.which("git")
    if git is None:
        return None
    try:
        proc = subprocess.run(
            [git, "-C", str(directory), "rev-parse", "--show-toplevel"],
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError:
        return None
    top = proc.stdout.strip()
    return Path(top).resolve() if proc.returncode == 0 and top else None


def repository_root(source: Path) -> Path | None:
    """The root of the Git work tree that holds *source*, a file or folder; None outside Git.

    It is spelled as *source* is, where *source* leads through it, so that a path read from it
    names a page as a folder render does, or else as *source* resolves.
    """
    folder = source if source.is_dir() else source.parent
    top = _git_toplevel(folder)
    if top is None:
        return None
    # Git spells the work tree with its symbolic links resolved, and in the disk's case, which on a
    # file system that ignores case, such as macOS's, may not be *source*'s.
    identity = _identity(top)
    resolved = folder.resolve()
    return next(
        (
            parent
            for parent in (folder, *folder.parents, resolved, *resolved.parents)
            if _identity(parent) == identity
        ),
        top,
    )


def image_roots(source: Path, repository: Path | None) -> tuple[Path, ...]:
    """The folders whose image files rendering *source* may embed.

    That is *repository*, the Git work tree that holds *source*, or else the folder that holds
    it: a file's folder, or a folder's parent, which holds the folder's title page and the images
    that docx-to-md writes beside it. A folder's own images are inside it, wherever a symbolic
    link to it leads, so the folder is a second root where it leads out of the first.
    """
    if repository is not None:
        return (repository.resolve(),)
    holder = source.parent.resolve()
    folder = source.resolve()
    if source.is_dir() and not folder.is_relative_to(holder):
        return holder, folder
    return (holder,)


class ImageEmbedder:
    """Embeds the image files that documents show as data URIs, if they are inside *root* or
    one of the other *roots*.

    Rendering runs Pandoc in its sandbox, which reads no file and fetches no URL that a document
    names, so a document from elsewhere cannot copy files from outside the roots, such as
    ~/.ssh, into the HTML or PDF, nor tell its author where it was rendered. With *download*,
    images shown by http(s) URL are downloaded and embedded too. Any other image stays a
    reference, reported once: the HTML loads it when it is opened, and the PDF is printed
    without it.

    Pandoc reads large data URIs slowly and in a lot of memory (over 5 GB for 30 MB of images),
    so each data URI holds a short placeholder instead of the image's data, one per distinct
    image, unique to this embedder. *images* maps each placeholder to its data, which
    embed_images() puts in the HTML that Pandoc writes.
    """

    def __init__(self, root: Path, *roots: Path, download: bool = False) -> None:
        # Messages name *root*. The other roots of image_roots are inside it, as the input
        # names them.
        self.root = root.resolve()
        self.roots = (self.root, *(other.resolve() for other in roots))
        self.download = download
        self.unembedded: set[str] = set()
        self.images: dict[str, str] = {}
        self._downloads: dict[str, str] = {}  # Data URIs, by URL without its fragment.
        self._placeholders: dict[str, str] = {}  # By the data they stand for.
        self._prefix = f"MdcImage{secrets.token_hex(8)}"

    def __call__(self, document: MarkdownDocument) -> None:
        document.transform_targets(self._embed)

    def _data_uri(self, kind: str, data: bytes) -> str:
        """A data URI of type *kind* whose placeholder stands for *data*."""
        encoded = base64.b64encode(data).decode("ascii")
        placeholder = self._placeholders.get(encoded)
        if placeholder is None:
            placeholder = f"{self._prefix}{len(self._placeholders):08d}"
            self._placeholders[encoded] = placeholder
            self.images[placeholder] = encoded
        return f"data:{kind};base64,{placeholder}"

    def _left(self, target: str, reason: str | None) -> str:
        """Leave *target* as it is, reporting why, once, unless another check already did."""
        if target not in self.unembedded and reason is not None:
            active().warning(f"image {target} is not embedded: {reason}", kind="image not embedded")
        self.unembedded.add(target)
        return target

    def _embed(self, target: str, image: bool) -> str:
        url = urlsplit(target)
        scheme = url.scheme.casefold()
        if not image or scheme == "data" or not (url.path or url.netloc):
            return target
        if url.netloc or scheme not in {"", "file"}:
            if scheme not in {"http", "https"}:
                return self._left(target, "it is neither a local file nor an http(s) URL")
            if not self.download:
                return self._left(target, "rendering downloads images only with --download-images")
            return self._download(target)
        local = file_paths.file_path(url.path)
        # Windows would connect to the computer of another share just to look at a path on it.
        if all(file_paths.elsewhere(local, str(root)) for root in self.roots):
            return self._left(target, f"it is outside {self.root}")
        try:
            path = Path(local).resolve(strict=True)
        except OSError, RuntimeError:
            return self._left(target, None)  # warn_broken_images names a missing image.
        if not any(path.is_relative_to(root) for root in self.roots):
            return self._left(target, f"it is outside {self.root}")
        if not path.is_file():
            return self._left(target, "it is not a file")
        kind = IMAGE_TYPES.get(path.suffix.casefold())
        if kind is None:
            return self._left(target, "it is not an image")
        fragment = f"#{url.fragment}" if url.fragment else ""
        return f"{self._data_uri(kind, path.read_bytes())}{fragment}"

    def _download(self, target: str) -> str:
        """Download the image at http(s) URL *target* as a data URI, once per URL."""
        if target in self.unembedded:
            return target
        address, fragment = urldefrag(target)
        if address not in self._downloads:
            try:
                data, kind = download(address)
            except DownloadError as error:
                return self._left(target, str(error))
            if not MEDIA_TYPE.fullmatch(kind):
                return self._left(target, "the server sent no valid media type")
            if not kind.startswith("image/"):
                return self._left(target, f"the server sent {kind}, not an image")
            self._downloads[address] = self._data_uri(kind, data)
        uri = self._downloads[address]
        return f"{uri}#{fragment}" if fragment else uri


def _as_listed(path: Path) -> Path:
    """*path*, with each name in it spelled as the folder that holds it lists it, where that is
    in another case, which a file system that ignores case, such as macOS's, finds too."""
    spelled = Path(path.anchor)
    for name in path.relative_to(path.anchor).parts:
        try:
            listed = {entry.name for entry in spelled.iterdir()}
        except OSError:
            listed = set()
        if name not in listed:
            folded = name.casefold()
            name = next((entry for entry in listed if entry.casefold() == folded), name)
        spelled /= name
    return spelled


def prepare_markdown(
    source: Path, *, respect_gitignore: bool = False, download_images: bool = False
) -> PreparedDocument:
    """Prepare a Markdown file, or every Markdown file in a folder, for Pandoc.

    Report, with --verbose, what changed. *respect_gitignore* skips what Git ignores in a folder.
    A path that starts with / is read from repository_root(source), in a Git repository. The
    images in image_roots are embedded, and with *download_images*, those shown by http(s) URL;
    see ImageEmbedder.
    """
    # Links name pages as their folders list them, as GitHub reads them, whatever case the input
    # was typed in.
    source = _as_listed(source)
    # Per-transform change counts, shared across every file processed.
    stats: dict[str, Counter[str]] = defaultdict(Counter)
    repository = repository_root(source)
    embed = ImageEmbedder(*image_roots(source, repository), download=download_images)
    if source.is_dir():
        # Each file is preprocessed during collection.
        document = collect_directory(
            source, stats, respect_gitignore=respect_gitignore, embed=embed, repository=repository
        )
        print_stats(stats)
    else:
        text = source.read_text(encoding="utf-8-sig")
        document = preprocess(
            text,
            source_path=str(source),
            stats=stats,
            single_file=True,
            embed=embed,
            repository=repository,
        )
        print_stats(stats)
    return PreparedDocument(document, frozenset(embed.unembedded), dict(embed.images))
