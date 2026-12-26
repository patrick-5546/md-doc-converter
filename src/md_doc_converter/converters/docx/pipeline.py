"""Convert a Word document: Pandoc reads a prepared copy, and the transforms rewrite its tree."""

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

from md_doc_converter import executables
from md_doc_converter.console import plural
from md_doc_converter.converters.docx import bookmarks as _bookmarks
from md_doc_converter.converters.docx import diagnostics as _diagnostics
from md_doc_converter.converters.docx import media as _media
from md_doc_converter.converters.docx import navigation as _navigation
from md_doc_converter.converters.docx import normalization as _normalization
from md_doc_converter.converters.docx import package as _package
from md_doc_converter.converters.docx import prepare as _prepare
from md_doc_converter.converters.docx import publication as _publication
from md_doc_converter.converters.docx import reference as _reference
from md_doc_converter.converters.docx import tables as _tables
from md_doc_converter.converters.docx import timings as _timings
from md_doc_converter.converters.docx import transforms as _transforms
from md_doc_converter.converters.docx import tree as _tree
from md_doc_converter.converters.docx import validation as _validation
from md_doc_converter.converters.docx.diagnostics import TransformReport
from md_doc_converter.converters.docx.models import (
    ConversionError,
    ConversionPaths,
    DocumentNavigation,
    HeadingChange,
    WordPackage,
)

NEEDS_PANDOC = "Word conversion needs Pandoc, which is not installed; run md-doc-converter setup"


def _phase(report: TransformReport, name: str, status: str = "") -> None:
    """Start the conversion's phase *name*, which the next one ends; *status*, or *name*, is
    the status line on a terminal."""
    report.console.status(status or name)
    report.timings.phase(name)


def _tree_markdown(
    paths: ConversionPaths,
    work: Path,
    package: WordPackage,
    pandoc: str,
    stager: _media.ImageStager,
    report: TransformReport,
    math: _tree.MathSyntax,
    target: _navigation.Target,
) -> tuple[str, DocumentNavigation, dict[str, int]]:
    """The Markdown of the prepared document as Pandoc reads it, with each transform applied."""
    prepared = _prepare.prepare_document(package, paths, work, report)
    tree = _tree.read_docx(prepared.path, work / "pandoc-media", pandoc)
    blocks, api = _tree.items(tree["blocks"]), tree["pandoc-api-version"]
    _transforms.drop_counters(blocks, prepared.counter_marker)
    # Azure DevOps Wiki shows the tags of HTML ruby as text.
    _transforms.write_ruby(blocks, prepared.ruby_marker, html=target == "github")
    with _diagnostics.transform(report, "lists"):
        _transforms.place_list_content(blocks, prepared.list_marker, report)
    with _diagnostics.transform(report, "symbols"):
        _transforms.plain_arrows(blocks, report)
    resolved: dict[str, str] = {}
    with _diagnostics.transform(report, "bookmarks"):
        resolved = _bookmarks.read_probe(blocks, prepared.probe, prepared.bookmarks)
    _transforms.unwrap_containers(blocks)
    _transforms.single_lines(blocks, report)
    _transforms.tidy_line_breaks(blocks)
    _transforms.short_rules(blocks)
    _transforms.merge_code(blocks)
    images = _transforms.ImageCounts()
    _phase(
        report,
        "placing images",
        f"converting {plural(stager.drawings, 'drawing')}" if stager.drawings else "",
    )
    with _diagnostics.transform(report, "images"):
        images = _transforms.publish_images(blocks, prepared, stager, paths, report)
    _phase(report, "converting the document")
    _transforms.tidy_links(blocks)
    navigation = DocumentNavigation()
    with _diagnostics.transform(report, "bookmarks"):
        navigation = _bookmarks.collect_navigation(blocks, resolved, report)
    report.applied("links", count=sum(found["t"] == "Link" for found in _tree.walk(blocks)))
    _transforms.drop_empty_paragraphs(blocks)
    with _diagnostics.transform(report, "lists"):
        _transforms.tidy_lists(blocks, report)
    with _diagnostics.transform(report, "code"):
        _transforms.fence_code_blocks(blocks, report)
    _transforms.unnest_emphasis(blocks)
    _transforms.html_emphasis(blocks)
    _transforms.escape_rules_and_underlines(blocks)
    _transforms.verify_emphasis(blocks, pandoc, api)
    _transforms.escape_note_colons(blocks)
    if target == "azure-devops":
        _transforms.report_azure_devops_equations(blocks, report)
    notes = _transforms.extract_notes(blocks, report)
    tables = _tables.TableCounts()
    _phase(report, "converting tables")
    with _diagnostics.transform(report, "tables"):
        # Filled in as the tables are rendered, so that what was made before a failure is kept.
        _tables.render_tables(
            [blocks, *notes.contents], pandoc, api, math, report, notes.pattern, tables
        )
    _transforms.notes_after_tables(blocks, notes, tables.notes_after)
    _transforms.define_notes(blocks, notes, pandoc, api, math)
    _phase(report, "writing Markdown")
    markdown = _tree.write(tree, pandoc, _tree.gfm_writer(math), "Writing Markdown")
    markdown = tables.restore(notes.references(markdown))
    stats = {
        "tables": tables.tables,
        "html_tables": tables.html_tables,
        "multiline_tables": tables.multiline_tables,
        "image_occurrences": images.occurrences,
        "unresolved_alt_text": images.unresolved_alt_text,
    }
    return markdown, navigation, stats


def _convert_in_work(
    paths: ConversionPaths,
    work: Path,
    *,
    qualify_duplicates: bool,
    dry_run: bool,
    report: TransformReport,
    math: _tree.MathSyntax = "github",
    target: _navigation.Target = "github",
) -> dict[str, int]:
    changes: list[HeadingChange] = []
    stager: _media.ImageStager | None = None
    try:
        _phase(report, "reading the Word document")
        package = _package.read_package(paths)
        pandoc = executables.which("pandoc")
        if pandoc is None:
            raise ConversionError(NEEDS_PANDOC)
        stager = _media.ImageStager(work, package)
        markdown, navigation, stats = _tree_markdown(
            paths, work, package, pandoc, stager, report, math, target
        )
        with _diagnostics.transform(report, "cleanup"):
            # Pandoc pads ordered list markers to four columns; Markdown linters expect one space.
            markdown, _spacing = _normalization.normalize_ordered_list_spacing(markdown)
            markdown, stats["trimmed_lines"] = _normalization.trim_trailing_whitespace(markdown)
            report.applied(
                "cleanup", "line(s) with trailing whitespace trimmed", stats["trimmed_lines"]
            )
        if qualify_duplicates:
            with _diagnostics.transform(report, "duplicate-headings"):
                markdown, changes = _navigation.qualify_duplicate_headings(markdown)
                report.applied("duplicate-headings", count=len(changes))
        else:
            report.not_requested("duplicate-headings", "--qualify-duplicate-headings")
        markdown = _normalization.normalize_final_newline(markdown)
        _phase(report, "checking links")
        with _diagnostics.transform(report, "links"):
            markdown = _navigation.resolve_links(
                markdown,
                paths.output,
                pandoc,
                source=navigation,
                report=report,
                math=math,
            )
        with _diagnostics.transform(report, "cleanup"):
            markdown, removed = _normalization.drop_unneeded_escapes(markdown, pandoc)
            report.applied("cleanup", "unneeded escape(s) removed", removed)
            markdown = _normalization.span_dollars(markdown)
        _phase(report, "checking the Markdown")
        with _diagnostics.transform(report, "checks"):
            page = _reference.pandoc_html(markdown, pandoc)
            issues = _validation.validate_outputs(
                markdown,
                page,
                paths,
                stager.root,
                pandoc,
                navigation,
            )
            for reason, detail in issues:
                report.skipped("checks", reason, detail)
            _navigation.report_azure_devops_links(markdown, page, report, target=target)
            if target == "azure-devops":
                # Last, since the checks, md-to-html and md-to-pdf follow GitHub. The notes come
                # first, since the wiki's IDs keep the markup in a heading.
                markdown = _navigation.notes_for_azure_devops(markdown)
                markdown = _navigation.link_for_azure_devops(markdown, page)
            report.complete("checks")
        stats.update(
            {
                "qualified_headings": len(changes),
                "bookmarks": len(navigation.bookmarks),
                "unique_images": stager.count,
            }
        )
        staged_markdown = work / "final.md"
        staged_markdown.write_text(markdown, encoding="utf-8", newline="\n")
        if not dry_run:
            _phase(report, "writing the files")
            _publication.publish_outputs(staged_markdown, stager.root, paths)
        return stats
    except ConversionError:
        raise
    except (OSError, UnicodeError) as error:
        raise ConversionError(str(error)) from error
    finally:
        # LibreOffice may still be converting drawings in the work folder, which goes next.
        if stager is not None:
            stager.close()


def _scratch_candidates() -> tuple[Path, ...]:
    """The temporary folder, then the others that the system keeps temporary files in."""
    if sys.platform == "win32":
        others = [Path(os.environ[name]) for name in ("TEMP", "TMP") if os.environ.get(name)]
    else:
        others = [Path("/tmp"), Path("/var/tmp")]
    return (Path(tempfile.gettempdir()), *others)


def _scratch_parent(paths: ConversionPaths) -> Path:
    for candidate in dict.fromkeys(_scratch_candidates()):
        parent = candidate.resolve()
        if not parent.is_dir() or not os.access(parent, os.W_OK | os.X_OK):
            continue
        if parent == paths.images or paths.images in parent.parents:
            continue
        return parent
    raise ConversionError("No writable scratch location outside the generated destinations")


def convert_docx(
    input_path: Path,
    output_path: Path | None = None,
    *,
    qualify_duplicate_headings: bool = False,
    dry_run: bool = False,
    replace_generated: bool = False,
    keep_intermediates: Path | None = None,
    report: TransformReport | None = None,
    math: _tree.MathSyntax | None = None,
    target: _navigation.Target = "github",
) -> dict[str, int]:
    """Convert *input_path*; *report* records which layers were applied and why others were not,
    and how long the conversion took."""
    report = TransformReport() if report is None else report
    math = math or ("dollars" if target == "azure-devops" else "github")
    with _timings.timing(report.timings):
        paths = _publication.validate_paths(
            input_path,
            output_path,
            replace_generated=replace_generated,
            keep_intermediates=keep_intermediates,
        )
        if paths.intermediates is not None:
            paths.intermediates.mkdir(mode=0o700, parents=True, exist_ok=True)
            return _convert_in_work(
                paths,
                paths.intermediates,
                qualify_duplicates=qualify_duplicate_headings,
                dry_run=dry_run,
                report=report,
                math=math,
                target=target,
            )
        with tempfile.TemporaryDirectory(
            prefix="docx-to-md-", dir=_scratch_parent(paths)
        ) as temporary:
            work = Path(temporary)
            if any(
                _publication.overlaps(work, destination)
                for destination in (
                    paths.source,
                    paths.source_entry,
                    paths.output,
                    paths.images,
                )
            ):
                raise ConversionError("Private scratch overlaps a protected conversion path")
            return _convert_in_work(
                paths,
                work,
                qualify_duplicates=qualify_duplicate_headings,
                dry_run=dry_run,
                report=report,
                math=math,
                target=target,
            )
