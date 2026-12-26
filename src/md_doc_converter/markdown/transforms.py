"""The changes and checks that each Markdown file gets on its way to the renderer.

A file's text passes through TEXT_TRANSFORMS, is parsed once with the renderer's reader, and
its parsed document passes through TARGET_TRANSFORMS. docs/rendering.md says what users see.
"""

import os
import posixpath
import re
from collections import Counter, defaultdict
from collections.abc import Callable
from pathlib import Path
from urllib.parse import unquote, urlsplit, urlunsplit

from md_doc_converter.console import active, shown
from md_doc_converter.markdown import file_paths
from md_doc_converter.markdown.document import MarkdownDocument
from md_doc_converter.markdown.syntax import separate_tables, transform_outside_code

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
    """Remove HTML comments, which GitHub and Azure DevOps leave out of their pages too."""
    removed = document.remove_comments()
    if removed:
        stats["comments removed"] += removed


def read_html_math(
    document: MarkdownDocument,
    source_path: str | None,
    stats: Counter[str],
    *,
    repository: Path | None,
) -> None:
    """Read the math in HTML, such as a table's, which GitHub draws but Pandoc leaves as text."""
    formulas = document.read_html_math()
    if formulas:
        stats["formulas read in HTML"] += formulas


def link_addresses(
    document: MarkdownDocument,
    source_path: str | None,
    stats: Counter[str],
    *,
    repository: Path | None,
) -> None:
    """Link the bare web and e-mail addresses, as GitHub does."""
    document.link_addresses()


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
        where=where(source_path),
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
    drop_crossfile_md_links and collection.py, which know the pages in the output.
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

    def _resolve(target: str, image: bool) -> str:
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
        if image:
            document.image_paths.setdefault(result, target)
        return result

    document.transform_targets(_resolve)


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

    Such a line, list item or block quote defines the label 1:0, which links every [1:0] in the
    document. \[1:0\] shows the same text and defines nothing. Code and HTML, which would show
    the backslashes, are left as they are.
    """

    def _sub(m: re.Match[str]) -> str:
        stats["bit-range definitions defused"] += 1
        return f"{m.group(1)}\\[{m.group(2)}\\]"

    def _escape_prose(prose: str) -> str:
        # ``[N]:`` at a block start: optional indent, then any blockquote/list
        # markers, then the token immediately before a colon.
        return re.sub(
            r"(?m)^([ \t]*(?:(?:>|[-*+]|\d+[.)])[ \t]*)*)\[(\d+(?::\d+)?)\](?=:)",
            _sub,
            prose,
        )

    return transform_outside_code(text, _escape_prose)


def separate_tables_from_text(text: str, source_path: str | None, stats: Counter[str]) -> str:
    """Have Pandoc read each table that follows a line of text directly, as GitHub does."""
    text, separated = separate_tables(text)
    if separated:
        stats["tables separated from the text before them"] += separated
    return text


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
                f"missing image '{path}'", kind="missing image", where=where(source_path)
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
            where=where(source_path),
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
            # Browsers go to the top of the page for #top, in any case.
            known = decoded.lower() in {"", "top"} or decoded in anchors
            if not known and decoded not in warned:
                warned.add(decoded)
                active().warning(
                    f"broken anchor '{target}' (no matching heading or anchor)",
                    kind="broken anchor (no matching heading or anchor)",
                    where=where(source_path),
                )
        return target

    document.transform_targets(_check)


# A line that can define a link reference, [label]: target, or a footnote, [^label]: text.
_DEFINITION = re.compile(r"^ {0,3}\[((?:\\.|[^\]\\])+)\]:\s+(\S.*)", re.MULTILINE)
# What follows the label of a link reference: its target, and it can have a title.
_REFERENCE_TARGET = re.compile(
    r"""(?:<[^<>]*>|[^\s<]\S*)(?:\s+(?:"[^"]*"|'[^']*'|\([^()]*\)))?\s*"""
)


def _norm_label(label: str) -> str:
    """*label* as references are matched to it: without regard to case or to its whitespace."""
    return re.sub(r"\s+", " ", label.strip()).casefold()


def warn_definitions(text: str, source_path: str | None, stats: Counter[str]) -> str:
    """Warn about each label with several definitions, of which GitHub uses the first, and about
    each footnote that nothing refers to, which it leaves out."""
    definitions: dict[str, list[re.Match[str]]] = defaultdict(list)
    noted: Counter[str] = Counter()

    def _collect(prose: str) -> str:
        for match in _DEFINITION.finditer(prose):
            if match[1].startswith("^") or _REFERENCE_TARGET.fullmatch(match[2]):
                definitions[_norm_label(match[1])].append(match)
        noted.update(_norm_label(label) for label in re.findall(r"(?<!\\)\[(\^[^\]\s]+)\]", prose))
        return prose

    transform_outside_code(text, _collect)
    for label, found in definitions.items():
        footnote = label.startswith("^")
        # A footnote's definitions are noted too.
        if footnote and noted[label] == len(found):
            active().warning(
                f"footnote '[{found[0][1]}]' is left out: nothing refers to it",
                kind="footnote that nothing refers to",
                where=where(source_path),
            )
        elif len(found) > 1 and (footnote or len({match[2] for match in found}) > 1):
            active().warning(
                f"'[{found[0][1]}]' is defined {len(found)} times; the first definition is used",
                kind="label defined more than once",
                where=where(source_path),
            )
    return text


def warn_undefined_references(text: str, source_path: str | None, stats: Counter[str]) -> str:
    """Warn about full and collapsed reference links and images, [text][label], [label][] and
    ![text][label], whose label has no definition, so that they render as literal text; each
    label once.

    Code is not read, for references or definitions. Bit notation, such as [1][15:0], and
    shortcut references, [label], which other bracketed text resembles, are not checked.
    """
    defined_labels: set[str] = set()

    def _collect_definitions(prose: str) -> str:
        defined_labels.update(_norm_label(match[1]) for match in _DEFINITION.finditer(prose))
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
            norm = _norm_label(label)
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
                where=where(source_path),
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
                where=where(source_path),
            )
        else:
            active().warning(
                f"broken cross-file link to '{target}' (target file not found); kept as plain text",
                kind="broken cross-file link (target file not found)",
                where=where(source_path),
            )
        return ""

    document.transform_targets(_drop)


def where(source_path: str | None, line: int | None = None) -> str:
    """Where a message points: the file *source_path*, at *line* when it is known."""
    if source_path is None:
        return ""
    return f"{shown(source_path)}:{line}" if line else shown(source_path)


# The transforms, in the order they run: on each file's text, then on its parsed document.
TEXT_TRANSFORMS = [
    strip_ado_macros,
    escape_bit_ranges,
    warn_definitions,
    warn_undefined_references,
    separate_tables_from_text,
]
TARGET_TRANSFORMS = [
    remove_html_comments,
    read_html_math,
    link_addresses,
    warn_broken_images,
    drop_local_links,
    resolve_relative_paths,
    warn_missing_anchors,
]


def prepare_page(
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
    document = MarkdownDocument(text)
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
