"""Command-line options and error reporting for DOCX conversion."""

from __future__ import annotations

import argparse
from pathlib import Path

from md_doc_converter import executables, gitignore
from md_doc_converter.console import Console, activated, add_verbosity_options, plural, shown
from md_doc_converter.converters import folders, outputs
from md_doc_converter.converters.docx import publication as _publication
from md_doc_converter.converters.docx.models import ConversionError


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="md-doc-converter docx-to-md",
        description=(
            "Convert a Word document to Markdown, with its images, and report what could not "
            "be converted as Word shows it"
        ),
    )
    parser.add_argument(
        "input",
        type=Path,
        metavar="PATH",
        help="Word document (.docx), or a folder to search with its subfolders",
    )
    parser.add_argument(
        "-o",
        "--output",
        type=Path,
        metavar="PATH",
        help=(
            "Markdown file to write, with the images in .images/<name>/ beside it; for a folder "
            "input, the folder to write in, keeping its subfolders (default: each document's "
            "name with .md, beside it)"
        ),
    )
    parser.add_argument(
        "--qualify-duplicate-headings",
        action="store_true",
        help=(
            "Distinguish repeated headings by the headings of the sections that hold them, "
            "keeping their levels"
        ),
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Convert and check without writing the Markdown or images",
    )
    parser.add_argument(
        "--replace-generated",
        action="store_true",
        help=(
            "Allow replacing an existing Markdown file at the default output or in a folder "
            "input's -o folder, and a nonempty images folder"
        ),
    )
    parser.add_argument(
        "--target",
        choices=("github", "azure-devops"),
        default="github",
        help=(
            "Where the Markdown is read, which decides how links to headings, equations and "
            "footnotes are written: on GitHub or on Azure DevOps Wiki (default: github)"
        ),
    )
    parser.add_argument(
        "--math",
        choices=("github", "dollars"),
        help=(
            "How to write equations: github, as $`x`$ and ```math blocks, which GitHub, GitLab "
            "and VS Code show; or dollars, as $x$ and $$x$$, for renderers that read only "
            "those (default: as --target reads them)"
        ),
    )
    parser.add_argument(
        "--keep-intermediates",
        type=Path,
        metavar="DIR",
        help=(
            "Keep the intermediate files, such as the copy that Pandoc reads, in a new or "
            "empty directory apart from the input and outputs, also with --dry-run; for one "
            "document"
        ),
    )
    gitignore.add_option(parser)
    add_verbosity_options(parser)
    args = parser.parse_args(argv)
    if args.keep_intermediates is not None and args.input.is_dir():
        parser.error("argument --keep-intermediates: takes one document, not a folder")
    return args


def _convert(
    args: argparse.Namespace, source: Path, output: Path | None, *, mismatch: str | None
) -> bool:
    """Convert the document *source* and report on it; whether it could be converted. *mismatch*
    is a warning about Pandoc."""
    from md_doc_converter.converters.docx import pipeline as _pipeline
    from md_doc_converter.converters.docx.diagnostics import TransformReport

    console = Console("docx-to-md", args.verbosity)
    report = TransformReport(console=console)
    console.note(f"converting {shown(source)}")
    with activated(console):
        if mismatch is not None:
            # Without a kind, as for a missing program: the document is not at fault.
            report.warn(mismatch)
        try:
            stats = _pipeline.convert_docx(
                source,
                output,
                qualify_duplicate_headings=args.qualify_duplicate_headings,
                dry_run=args.dry_run,
                replace_generated=args.replace_generated,
                keep_intermediates=args.keep_intermediates,
                report=report,
                math=args.math,
                target=args.target,
            )
        except (ConversionError, OSError) as error:
            console.finish()
            console.error(folders.naming(source, error) if args.input.is_dir() else str(error))
            return False
    if console.verbosity == "verbose":
        console.block(report.summary())
    console.block(report.issues())
    console.finish(counted=True)
    for line in report.timings.lines():
        console.detail(line)
    counts = (
        plural(stats["tables"], "table"),
        plural(stats["image_occurrences"], "image reference"),
        plural(stats["bookmarks"], "Word bookmark"),
    )
    console.result(
        f"{'validated' if args.dry_run else 'converted'} {shown(source)} -> "
        f"{shown(_publication.requested_output(source, output))}: {', '.join(counts)}"
    )
    return True


def _written(source: Path, page: Path) -> list[tuple[Path, Path]]:
    """The document *source* with each path that converting it to *page* would write: the page
    and its images folder."""
    return [(source, page), (source, _publication.image_directory(page))]


def _convert_folder(args: argparse.Namespace, mismatch: str | None) -> bool:
    """Convert each document of the folder input, once no file is in the way; whether each could
    be converted. *mismatch* is a warning about Pandoc."""
    from md_doc_converter.converters.docx.pipeline import NEEDS_PANDOC

    console = Console("docx-to-md", args.verbosity)
    with activated(console):
        skip_ignored = gitignore.skips_ignored(args.respect_gitignore, args.input)
        documents, left_out = folders.find(args.input, (".docx",), skip_ignored)
        if not documents:
            console.result(folders.none_found("Word documents", left_out))
            return True
        pages = [
            folders.output_folder(document, args.input, args.output) / f"{document.stem}.md"
            for document in documents
        ]
        written = [
            path
            for document, page in zip(documents, pages, strict=True)
            for path in _written(document, page)
        ]
        try:
            if executables.which("pandoc") is None:
                raise ConversionError(NEEDS_PANDOC)
            outputs.refuse_shared(written)
            if not args.replace_generated:
                # An empty images folder is not in the way.
                outputs.refuse_existing(
                    path for _document, path in written if not path.is_dir() or any(path.iterdir())
                )
        except (ConversionError, OSError, ValueError) as error:
            console.error(str(error))
            return False
    converted = True
    for document, page in zip(documents, pages, strict=True):
        output = None if args.output is None else page
        converted = _convert(args, document, output, mismatch=mismatch) and converted
        # It is about every document, so once is enough.
        mismatch = None
    return converted


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    from md_doc_converter.toolchain.checks import pandoc_version_warning

    mismatch = pandoc_version_warning("Markdown")
    if args.input.is_dir():
        converted = _convert_folder(args, mismatch)
    else:
        converted = _convert(args, args.input, args.output, mismatch=mismatch)
    return 0 if converted else 1
