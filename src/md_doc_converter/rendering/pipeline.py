"""Render Markdown to one named HTML or PDF file without public intermediates."""

from __future__ import annotations

import argparse
import base64
import json
import mimetypes
import os
import re
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import TYPE_CHECKING, Literal
from urllib.parse import unquote, urlsplit

from md_doc_converter import executables, gitignore
from md_doc_converter import pandoc as _pandoc
from md_doc_converter.console import Console, activated, active, add_verbosity_options, shown
from md_doc_converter.download import DownloadError, download
from md_doc_converter.markdown import file_paths
from md_doc_converter.media_types import FONT_TYPES, IMAGE_TYPES, MEDIA_TYPE
from md_doc_converter.rendering.header import page_css
from md_doc_converter.resources import asset_path
from md_doc_converter.toolchain.checks import pandoc_version_warning, render_problems
from md_doc_converter.toolchain.environment import Toolchain, render_environment, toolchain

if TYPE_CHECKING:
    from md_doc_converter.markdown.preprocess import PreparedDocument

PDF_PRINTER = Path(__file__).with_name("print-pdf.mjs")
# Stylesheets in the installed npm packages.
GITHUB_STYLESHEET = Path("github-markdown-css", "github-markdown-light.css")
KATEX_DIST = Path("katex", "dist")
# The file of the stylesheet that katex.lua adds to a document with math.
KATEX_STYLESHEET_VARIABLE = "MD_DOC_CONVERTER_KATEX_CSS"
# Each KaTeX font lists its WOFF2 file first, then WOFF and TrueType ones.
KATEX_FONT_SOURCES = re.compile(
    r'src:url\(fonts/([^()]+\.woff2)\) format\("woff2"\)(?:,url\([^()]*\) format\("[^"]*"\))*'
)
# Rendered pages run no script and load nothing but the images and media they show; the
# rest is embedded. The PDF printer also runs without JavaScript and blocks other requests.
CONTENT_SECURITY_POLICY = (
    '<meta http-equiv="Content-Security-Policy" content="'
    "default-src 'none'; img-src * data:; media-src * data:; style-src 'unsafe-inline' data:; "
    "font-src data:; base-uri 'none'; form-action 'none'\">"
)
# A url() in a stylesheet, its address quoted or not.
_CSS_URL = re.compile(r"""url\(\s*(?:"([^"]*)"|'([^']*)'|([^)\s"']*))\s*\)""")
PDF_TIMEOUT_DEFAULT = 600
# Node timers overflow above 2**31 - 1 milliseconds.
PDF_TIMEOUT_MAX = 2_147_483
HEADER_VARIABLE = "MD_DOC_CONVERTER_HEADER"
FOOTER_VARIABLE = "MD_DOC_CONVERTER_FOOTER"
PDF_TIMEOUT_VARIABLE = "MD_DOC_CONVERTER_PDF_TIMEOUT"
LANG_VARIABLE = "MD_DOC_CONVERTER_LANG"
LANG_DEFAULT = "en"
# A BCP 47 language tag's form: a language and, optionally, script, region and other subtags.
# Pandoc reads metadata values as YAML, which takes no such tag for a boolean or a number.
LANGUAGE_TAG = re.compile(r"[A-Za-z]{2,3}(?:-[A-Za-z0-9]{1,8})*")
WINDOWS = sys.platform == "win32"


class RenderError(Exception):
    """A rendering request could not be completed safely."""


class OutputFormat(StrEnum):
    HTML = "html"
    PDF = "pdf"

    @property
    def suffixes(self) -> frozenset[str]:
        return frozenset({".html", ".htm"}) if self is OutputFormat.HTML else frozenset({".pdf"})


@dataclass(frozen=True)
class RenderOptions:
    header: str = ""
    footer: str = ""
    extra_css: Path | None = None
    # None skips Git-ignored files when a folder input is in a Git work tree, unless Git
    # ignores the folder (gitignore.skips_ignored).
    respect_gitignore: bool | None = None
    pdf_timeout: str | None = None
    keep_intermediates: Path | None = None
    download_images: bool = False
    # A language tag; None or blank selects the default.
    lang: str | None = None
    toc: bool = False
    # A title above the document, on one line; blank gives none.
    title: str = ""


def pdf_timeout_seconds(value: str | None) -> int:
    """Parse a PDF time limit: blank selects the default and 0 disables the limit."""
    text = (value or "").strip()
    if not text:
        return PDF_TIMEOUT_DEFAULT
    if not (text.isascii() and text.isdigit()) or int(text) > PDF_TIMEOUT_MAX:
        raise RenderError(
            f"--pdf-timeout ({PDF_TIMEOUT_VARIABLE}) must be whole seconds from 0 (no limit) "
            f"to {PDF_TIMEOUT_MAX}: {value!r}"
        )
    return int(text)


def language_tag(value: str | None) -> str:
    """Check a document language tag, such as en-GB: blank selects the default."""
    text = (value or "").strip()
    if not text:
        return LANG_DEFAULT
    if not LANGUAGE_TAG.fullmatch(text):
        raise RenderError(
            f"--lang ({LANG_VARIABLE}) must be a language tag such as en, en-GB or fr-CA: {value!r}"
        )
    return text


def absolute_path(path: Path) -> Path:
    """Normalize spelling without changing a supplied symlink's document name."""
    # Unlike Path.resolve, abspath collapses ".." without following symlinks.
    return Path(os.path.abspath(path.expanduser()))  # noqa: PTH100


def output_path(source: Path, output_format: OutputFormat, output: Path | None = None) -> Path:
    """Use an explicit output, or the input's name next to a file or inside a folder."""
    if output is not None:
        selected = absolute_path(output)
        if selected.suffix.lower() not in output_format.suffixes:
            allowed = ", ".join(sorted(output_format.suffixes))
            raise RenderError(f"Output must end in {allowed}: {selected}")
        return selected
    selected = absolute_path(source)
    if not selected.exists():
        raise RenderError(f"Input does not exist: {selected}")
    name, directory = (
        (selected.name, selected) if selected.is_dir() else (selected.stem, selected.parent)
    )
    if name in {"", ".", ".."} or any(character in name for character in ("/", "\\", "\n", "\r")):
        raise RenderError(f"Cannot derive a safe output filename from {selected}")
    return directory / f"{name}.{output_format.value}"


def validate_destinations(destinations: tuple[Path, ...], protected: tuple[Path, ...]) -> None:
    for destination in destinations:
        if destination.is_symlink():
            raise RenderError(f"Output must not be a symlink: {destination}")
        if destination.exists() and not destination.is_file():
            raise RenderError(f"Output is not a regular file: {destination}")
        for source in protected:
            if destination.resolve() == source.resolve() or (
                destination.exists() and source.exists() and destination.samefile(source)
            ):
                raise RenderError(f"Output would replace an input file: {destination}")


def _overlaps(first: Path, second: Path) -> bool:
    first, second = first.resolve(), second.resolve()
    return first == second or first in second.parents or second in first.parents


def prepare_intermediates(directory: Path, source: Path, destination: Path) -> Path:
    selected = absolute_path(directory)
    # A Windows junction links a folder, as a symlink does.
    if selected.is_symlink() or selected.is_junction():
        raise RenderError(f"--keep-intermediates must not be a symlink: {selected}")
    if selected.exists() and (not selected.is_dir() or any(selected.iterdir())):
        raise RenderError(f"--keep-intermediates must be a new or empty directory: {selected}")
    for protected in (source, destination):
        if _overlaps(selected, protected):
            raise RenderError(f"--keep-intermediates overlaps {protected}: {selected}")
    return selected


def _read_extra_css(path: Path) -> str:
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as error:
        raise RenderError(f"Cannot read extra stylesheet {path}: {error}") from error
    if "</style" in text.lower():
        raise RenderError(f"Extra stylesheet must not contain '</style': {path}")
    return embed_stylesheet_files(text, path.parent)


def embed_stylesheet_files(css: str, folder: Path) -> str:
    """Embed the files that the url()s of the user's stylesheet name, as data URIs.

    Pandoc reads none of them in its sandbox. Local paths are relative to *folder*, and
    http(s) URLs are downloaded; one that cannot be read stays as it is, with a warning.
    """

    def embed(match: re.Match[str]) -> str:
        target = next((group for group in match.groups() if group is not None), "")
        url = urlsplit(target)
        scheme = url.scheme.casefold()
        local = scheme in {"", "file"} and bool(url.path) and not url.netloc
        if not local and scheme not in {"http", "https"}:
            return match[0]
        try:
            if local:
                path = folder / file_paths.file_path(url.path)
                data = path.read_bytes()
                kind = _file_type(path.name)
            else:
                data, kind = download(target)
                if not MEDIA_TYPE.fullmatch(kind):
                    kind = _file_type(Path(file_paths.file_path(url.path)).name)
        except DownloadError as error:
            problem = str(error)
        except (OSError, ValueError) as error:
            problem = f"it could not be read ({error})"
        else:
            fragment = f"#{url.fragment}" if url.fragment else ""
            return f'url("data:{kind};base64,{base64.b64encode(data).decode("ascii")}{fragment}")'
        active().warning(
            f"extra stylesheet: {target} is not embedded: {problem}",
            kind="extra stylesheet resource not embedded",
        )
        return match[0]

    return _CSS_URL.sub(embed, css)


def _file_type(name: str) -> str:
    """The media type that the suffix of the file name *name* gives."""
    suffix = Path(name).suffix.casefold()
    return (
        FONT_TYPES.get(suffix)
        or IMAGE_TYPES.get(suffix)
        or mimetypes.guess_type(name)[0]
        or "application/octet-stream"
    )


def page_styles(header: str = "", footer: str = "", extra_css: str = "") -> str:
    """The shared overrides, the page header and footer, and the extra CSS, as one style
    element."""
    try:
        text_css = page_css(header, footer)
    except ValueError as error:
        raise RenderError(f"Invalid header or footer text: {error}") from error
    parts = [asset_path("style-overrides.css").read_text(encoding="utf-8"), text_css, extra_css]
    body = "\n".join(part.strip("\n") for part in parts if part.strip())
    return f"<style>\n{body}\n</style>\n"


def github_stylesheet(tools: Toolchain) -> str:
    try:
        return (tools.node_modules / GITHUB_STYLESHEET).read_text(encoding="utf-8")
    except OSError as error:
        raise RenderError(
            f"cannot read the GitHub Markdown stylesheet ({error}); "
            "run `md-doc-converter setup --force`"
        ) from error


def katex_stylesheet(tools: Toolchain) -> str:
    """KaTeX's stylesheet with only its WOFF2 fonts, which every current browser reads."""
    dist = tools.node_modules / KATEX_DIST
    missing: list[str] = []

    def woff2_only(match: re.Match[str]) -> str:
        font = dist / "fonts" / match[1]
        if not font.is_file():
            missing.append(match[1])
            return match[0]
        data = base64.b64encode(font.read_bytes()).decode("ascii")
        return f'src:url(data:font/woff2;base64,{data}) format("woff2")'

    try:
        css, fonts = KATEX_FONT_SOURCES.subn(
            woff2_only, (dist / "katex.min.css").read_text(encoding="utf-8")
        )
    except OSError as error:
        raise RenderError(
            f"cannot read KaTeX's stylesheet ({error}); run `md-doc-converter setup --force`"
        ) from error
    if not fonts or missing:
        detail = f"missing {', '.join(missing)}" if missing else "no fonts in its stylesheet"
        raise RenderError(
            f"cannot use KaTeX's fonts ({detail}); run `md-doc-converter setup --force`"
        )
    return css


def publish(staged: Path, destination: Path) -> None:
    """Replace the destination atomically; a failure leaves any previous file unchanged."""
    destination.parent.mkdir(parents=True, exist_ok=True)
    descriptor, name = tempfile.mkstemp(
        prefix=f".{destination.name}.", suffix=".partial", dir=destination.parent
    )
    os.close(descriptor)
    partial = Path(name)
    try:
        shutil.copyfile(staged, partial)
        shutil.copymode(staged, partial)
        partial.replace(destination)
    except OSError as error:
        partial.unlink(missing_ok=True)
        # Windows cannot replace a file that a program holds open, as PDF viewers do.
        hint = (
            "; close any program that has it open"
            if WINDOWS and isinstance(error, PermissionError)
            else ""
        )
        raise RenderError(
            f"Cannot publish {destination}; any previous file is unchanged: {error}{hint}"
        ) from error


def _prepare_markdown(
    source: Path, *, respect_gitignore: bool, download_images: bool = False
) -> PreparedDocument:
    # Imported here so command-line help does not load the Markdown toolchain.
    from md_doc_converter.markdown.document import MarkdownError
    from md_doc_converter.markdown.headings import HeadingError
    from md_doc_converter.markdown.preprocess import prepare_markdown

    try:
        return prepare_markdown(
            source, respect_gitignore=respect_gitignore, download_images=download_images
        )
    except (MarkdownError, HeadingError, ValueError) as error:
        raise RenderError(f"cannot prepare {source}: {error}") from error


def titled(document: dict[str, _pandoc.JSONValue], given: str = "") -> dict[str, _pandoc.JSONValue]:
    """*document* with the title *given*, which its page shows too, or else titled after the
    level-1 heading that it opens with, unless it has a title."""
    # Imported here so command-line help does not load the Markdown toolchain.
    from md_doc_converter.markdown.headings import collect_headings

    meta, blocks = document.get("meta"), document.get("blocks")
    if not isinstance(meta, dict):
        return document
    if given := " ".join(given.split()):
        return {**document, "meta": {**meta, "title": {"t": "MetaString", "c": given}}}
    if "title" in meta or "pagetitle" in meta:
        return document
    if not isinstance(blocks, list) or not blocks:
        return document
    first = blocks[0]
    if not isinstance(first, dict) or first.get("t") != "Header":
        return document
    [heading] = collect_headings([first])
    title = " ".join(heading.text.split())
    if heading.level != 1 or not title:
        return document
    # Metadata, which Pandoc escapes, rather than a variable or a value that it reads as YAML.
    return {**document, "meta": {**meta, "pagetitle": {"t": "MetaString", "c": title}}}


# How Pandoc reports a resource that it cannot embed, such as an image outside its sandbox.
_NOT_FETCHED = "Could not fetch resource "


def pandoc_messages(stderr: str, reported: frozenset[str]) -> list[str]:
    """Pandoc's messages, without its warnings for the images that preparation reported."""
    known = {unquote(target) for target in reported}
    return [
        message
        for message in _pandoc.messages(stderr)
        if not (
            message.startswith(_NOT_FETCHED)
            and unquote(message[len(_NOT_FETCHED) :].strip()) in known
        )
    ]


def _keep(work: Path, directory: Path) -> None:
    try:
        shutil.copytree(work, directory, dirs_exist_ok=True)
    except OSError as error:
        active().warning(f"cannot keep intermediates in {shown(directory)}: {error}")
    else:
        active().note(f"intermediates kept in {shown(directory)}")


def _write_html(
    prepared: PreparedDocument,
    html: Path,
    *,
    source: Path,
    title: str,
    lang: str,
    toc: bool,
    head: str,
    math_css: str,
    environment: dict[str, str],
    work: Path,
) -> None:
    """Have Pandoc write the *prepared* document to *html*, with *head* at the end of its
    head, and put the embedded images' data in it. Warnings name *source*."""
    # Pandoc reads the document as prepared, already parsed, as Pandoc JSON. Its HTML
    # title is the title given, the level-1 heading that the document opens with, or else
    # the name of this file.
    document = work / "document" / f"{html.stem}.json"
    document.parent.mkdir()
    document.write_text(
        json.dumps(titled(prepared.document, title)), encoding="utf-8", newline="\n"
    )

    styles_file = work / "page-styles.html"
    styles_file.write_text(head, encoding="utf-8", newline="\n")
    katex_file = work / "katex.css"
    katex_file.write_text(math_css, encoding="utf-8", newline="\n")
    pandoc_data = work / "pandoc-data"
    pandoc_data.mkdir()
    command = [
        executables.resolve("pandoc", environment.get("PATH")),
        # Read no file and fetch no URL that the document names; the images that it
        # may show are embedded during preparation.
        "--sandbox",
        # Pandoc's own template and data files: the sandbox does not stop Pandoc from
        # using a template in the user's data folder. Such a template could leave out
        # the styles and the Content-Security-Policy in the HTML's head.
        f"--data-dir={pandoc_data}",
        "--defaults",
        str(asset_path("pandoc-defaults.yaml")),
        "--standalone",
        # The HTML's language, which Chrome gives the PDF too.
        f"--metadata=lang={lang}",
        # After the filters in the defaults file, which draw a heading's math.
        *([f"--lua-filter={asset_path('toc.lua')}"] if toc else []),
        "--include-in-header",
        str(styles_file),
        "-o",
        str(html),
        str(document),
    ]
    active().status("rendering")
    converted = subprocess.run(
        command,
        cwd=work,
        env={**environment, KATEX_STYLESHEET_VARIABLE: str(katex_file)},
        stderr=subprocess.PIPE,
        text=True,
        check=False,
    )
    stderr = converted.stderr or ""
    # The error that stops Pandoc is the render's, not a warning.
    logged, error = _pandoc.failure(stderr) if converted.returncode else (stderr, "")
    # Pandoc read the prepared document, not the Markdown, so its messages name no line.
    for message in pandoc_messages(logged, prepared.unembedded):
        active().warning(message, kind=_pandoc.message_kind(message), where=shown(source))
    if converted.returncode:
        raise RenderError(_failed_step(command, converted.returncode, _pandoc.messages(error)))
    if prepared.images:
        active().status("embedding images")
        # Pandoc read a short placeholder for each embedded image's data.
        written = html.read_bytes().decode("utf-8")
        html.write_bytes(prepared.embed_images(written).encode("utf-8"))


def _print_pdf(
    html: Path,
    pdf: Path,
    *,
    tools: Toolchain,
    timeout: float,
    environment: dict[str, str],
    work: Path,
) -> None:
    """Print *html* to *pdf*."""
    active().status("printing the PDF")
    printer = [
        executables.resolve("node", environment.get("PATH")),
        str(PDF_PRINTER),
        "--node-modules",
        str(tools.node_modules),
        "--timeout-seconds",
        str(timeout),
        "-o",
        str(pdf),
        str(html),
    ]
    printed = subprocess.run(
        printer,
        cwd=work,
        env=environment,
        stderr=subprocess.PIPE,
        text=True,
        check=False,
    )
    # The printer's messages, such as a time limit's, go through the console, which
    # clears the status line for them.
    messages = [line.rstrip() for line in (printed.stderr or "").splitlines() if line.strip()]
    if printed.returncode:
        raise RenderError(_failed_step(printer, printed.returncode, messages))
    for message in messages:
        active().warning(message)


def render_markdown(
    source: Path,
    output_format: OutputFormat,
    output: Path | None = None,
    options: RenderOptions | None = None,
    *,
    tools: Toolchain | None = None,
) -> Path:
    options = options or RenderOptions()
    pdf = output_format is OutputFormat.PDF
    timeout = pdf_timeout_seconds(options.pdf_timeout) if pdf else 0
    lang = language_tag(options.lang)
    source = absolute_path(source)
    if not source.is_file() and not source.is_dir():
        raise RenderError(f"Input is not a file or directory: {source}")
    destination = output_path(source, output_format, output)
    protected: tuple[Path, ...] = (source,)
    extra_css = ""
    if options.extra_css is not None:
        stylesheet = absolute_path(options.extra_css)
        if not stylesheet.is_file():
            raise RenderError(f"Extra stylesheet does not exist: {stylesheet}")
        extra_css = _read_extra_css(stylesheet)
        protected += (stylesheet,)
    validate_destinations((destination,), protected)
    styles = page_styles(options.header, options.footer, extra_css)
    keep = (
        prepare_intermediates(options.keep_intermediates, source, destination)
        if options.keep_intermediates is not None
        else None
    )
    tools = tools or toolchain()
    problems = render_problems(tools, pdf=pdf)
    if problems:
        raise RenderError(
            "rendering prerequisites are missing:\n"
            + "\n".join(f"  - {problem}" for problem in problems)
            + "\nRun `md-doc-converter doctor` for details."
        )
    mismatch = pandoc_version_warning("PDF" if pdf else "HTML")
    if mismatch is not None:
        active().warning(mismatch)
    base_css = github_stylesheet(tools)
    math_css = katex_stylesheet(tools)
    environment = render_environment(tools)
    filter_gitignored = gitignore.skips_ignored(options.respect_gitignore, source)

    with tempfile.TemporaryDirectory(prefix="md-doc-converter-render-") as temporary:
        work = Path(temporary)
        if source.is_dir() and work.resolve().is_relative_to(source.resolve()):
            raise RenderError(
                "TMPDIR must be outside the input directory for private preprocessing"
            )
        try:
            active().status("preparing the Markdown")
            prepared = _prepare_markdown(
                source,
                respect_gitignore=filter_gitignored,
                download_images=options.download_images,
            )
            staged_dir = work / "render"
            staged_dir.mkdir()
            staged = staged_dir / f"{destination.stem}.html"
            _write_html(
                prepared,
                staged,
                source=source,
                title=options.title,
                lang=lang,
                toc=options.toc,
                head=f"{CONTENT_SECURITY_POLICY}\n<style>\n{base_css.strip()}\n</style>\n{styles}",
                math_css=math_css,
                environment=environment,
                work=work,
            )
            if pdf:
                html, staged = staged, staged_dir / f"{destination.stem}.pdf"
                _print_pdf(
                    html, staged, tools=tools, timeout=timeout, environment=environment, work=work
                )
            if not staged.is_file():
                raise RenderError(f"Renderer did not produce {staged.name}")
            validate_destinations((destination,), protected)
            publish(staged, destination)
        finally:
            if keep is not None:
                _keep(work, keep)
    return destination


def _failed_step(command: list[str], status: int, messages: list[str]) -> str:
    """That *command* failed with exit status *status*, then its *messages*, each on a line
    of its own."""
    failed = f"{Path(command[0]).name.removesuffix('.exe')} failed with exit status {status}"
    return "\n  ".join([f"{failed}:", *messages]) if messages else failed


def main(argv: list[str] | None = None, *, action: Literal["html", "pdf"]) -> int:
    output_format = OutputFormat(action)
    parser = argparse.ArgumentParser(
        prog=f"md-doc-converter md-to-{action}",
        description=(
            f"Render a Markdown file, or a folder of Markdown files combined in order, to "
            f"{action.upper()}. The prepared document and other intermediates stay private."
        ),
    )
    parser.add_argument("input", type=Path, metavar="INPUT", help="Markdown file or folder")
    parser.add_argument(
        "-o",
        "--output",
        type=Path,
        metavar=f"FILE.{action}",
        help=(
            f"Output file (default: <input name>.{action} next to a file input, "
            "or inside a folder input)"
        ),
    )
    parser.add_argument(
        "--header",
        metavar="TEXT",
        help=f"Page header text, top right (default: ${HEADER_VARIABLE}, or none)",
    )
    parser.add_argument(
        "--footer",
        metavar="TEXT",
        help=f"Page footer text, bottom left (default: ${FOOTER_VARIABLE}, or none)",
    )
    parser.add_argument(
        "--lang",
        metavar="TAG",
        help=f"Document language tag (default: ${LANG_VARIABLE}, or {LANG_DEFAULT})",
    )
    parser.add_argument(
        "--title",
        metavar="TEXT",
        default="",
        help="Title above the document, such as for a folder (default: none)",
    )
    parser.add_argument(
        "--toc",
        action="store_true",
        help="Add a table of contents below the title: a list of links to the headings",
    )
    parser.add_argument(
        "--extra-css",
        type=Path,
        metavar="FILE",
        help="Stylesheet applied after the built-in styles",
    )
    gitignore.add_option(parser)
    parser.add_argument(
        "--keep-intermediates",
        type=Path,
        metavar="DIR",
        help="Keep the private intermediates in a new or empty directory, even on failure",
    )
    parser.add_argument(
        "--download-images",
        action="store_true",
        help=(
            "Download and embed the images that the Markdown shows by http(s) URL; use it only "
            "for documents you trust, since they can make rendering request any URL"
        ),
    )
    if output_format is OutputFormat.PDF:
        parser.add_argument(
            "--pdf-timeout",
            metavar="SECONDS",
            help=(
                f"Limit for each browser step (default: ${PDF_TIMEOUT_VARIABLE}, or "
                f"{PDF_TIMEOUT_DEFAULT}; 0 = no limit)"
            ),
        )
    add_verbosity_options(parser)
    arguments = parser.parse_args(argv)
    pdf_timeout = getattr(arguments, "pdf_timeout", None)
    options = RenderOptions(
        header=os.environ.get(HEADER_VARIABLE, "")
        if arguments.header is None
        else arguments.header,
        footer=os.environ.get(FOOTER_VARIABLE, "")
        if arguments.footer is None
        else arguments.footer,
        extra_css=arguments.extra_css,
        respect_gitignore=arguments.respect_gitignore,
        pdf_timeout=os.environ.get(PDF_TIMEOUT_VARIABLE) if pdf_timeout is None else pdf_timeout,
        keep_intermediates=arguments.keep_intermediates,
        download_images=arguments.download_images,
        lang=os.environ.get(LANG_VARIABLE) if arguments.lang is None else arguments.lang,
        toc=arguments.toc,
        title=arguments.title,
    )
    console = Console(f"md-to-{action}", arguments.verbosity)
    console.note(f"rendering {shown(arguments.input)}")
    with activated(console):
        try:
            destination = render_markdown(arguments.input, output_format, arguments.output, options)
        except (RenderError, OSError) as error:
            console.finish()
            console.error(str(error))
            return 1
        except RecursionError:
            console.finish()
            console.error("the Markdown nests quotes or lists too deeply to render")
            return 1
    console.finish()
    console.result(f"rendered {shown(arguments.input)} -> {shown(destination)}")
    return 0
