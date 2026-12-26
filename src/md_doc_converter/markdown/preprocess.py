"""Prepare Markdown for the renderer, as one Pandoc JSON document.

transforms.py changes and checks each file, an ImageEmbedder embeds its images, and
collection.py joins a folder's files. docs/rendering.md says what users see.
"""

import base64
import re
import secrets
import subprocess
from collections import Counter, defaultdict
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
from urllib.parse import urldefrag, urlsplit

from md_doc_converter import executables
from md_doc_converter import pandoc as _pandoc
from md_doc_converter.console import active
from md_doc_converter.download import DownloadError, download
from md_doc_converter.gitignore import git_environment
from md_doc_converter.markdown import file_paths
from md_doc_converter.markdown.collection import collect_directory
from md_doc_converter.markdown.document import MarkdownDocument
from md_doc_converter.markdown.transforms import prepare_page, print_stats
from md_doc_converter.media_types import IMAGE_TYPES, MEDIA_TYPE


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


# Stands for an embedded image's data in the document that Pandoc reads; see ImageEmbedder. It is
# 32 base64 letters and digits, so that the image's URI is still a data URI.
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
            env=git_environment(),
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
    identity = file_paths.identity(top)
    resolved = folder.resolve()
    return next(
        (
            parent
            for parent in (folder, *folder.parents, resolved, *resolved.parents)
            if file_paths.identity(parent) == identity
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
    reference, as the page gives it, reported once: the HTML loads it when it is opened, and
    the PDF is printed without it.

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
        self._reported: set[str] = set()
        self.images: dict[str, str] = {}
        self._downloads: dict[str, str] = {}  # Data URIs, by URL without its fragment.
        self._placeholders: dict[str, str] = {}  # By the data they stand for.
        self._prefix = f"MdcImage{secrets.token_hex(8)}"

    def __call__(self, document: MarkdownDocument) -> None:
        document.transform_targets(partial(self._embed, document.image_paths))

    def _data_uri(self, kind: str, data: bytes) -> str:
        """A data URI of type *kind* whose placeholder stands for *data*."""
        encoded = base64.b64encode(data).decode("ascii")
        placeholder = self._placeholders.get(encoded)
        if placeholder is None:
            placeholder = f"{self._prefix}{len(self._placeholders):08d}"
            self._placeholders[encoded] = placeholder
            self.images[placeholder] = encoded
        return f"data:{kind};base64,{placeholder}"

    def _left(self, target: str, reason: str | None, written: str | None = None) -> str:
        """Leave *target* as it is, or as the page has it, *written*, reporting why, once, unless
        another check already did."""
        if target not in self._reported and reason is not None:
            active().warning(f"image {target} is not embedded: {reason}", kind="image not embedded")
            self._reported.add(target)
        kept = target if written is None else written
        self.unembedded.add(kept)
        return kept

    def _embed(self, written: Mapping[str, str], target: str, image: bool) -> str:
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
        # An absolute path would only show readers the folders of this computer.
        left = partial(self._left, target, written=written.get(target))
        local = file_paths.file_path(url.path)
        # Windows would connect to the computer of another share just to look at a path on it.
        if all(file_paths.elsewhere(local, str(root)) for root in self.roots):
            return left(f"it is outside {self.root}")
        try:
            path = Path(local).resolve(strict=True)
        except OSError, RuntimeError:
            # warn_broken_images names a missing image.
            return left(None)
        if not any(path.is_relative_to(root) for root in self.roots):
            return left(f"it is outside {self.root}")
        if not path.is_file():
            return left("it is not a file")
        kind = IMAGE_TYPES.get(path.suffix.casefold())
        if kind is None:
            return left("it is not an image")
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
    return prepare_page(
        text, source_path, stats, single_file=single_file, embed=embed, repository=repository
    ).ast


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
