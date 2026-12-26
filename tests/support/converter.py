"""Converts synthetic Word documents, and checks the Markdown against markdownlint's rules."""

from __future__ import annotations

import inspect
import subprocess
import sysconfig
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from xml.etree import ElementTree as ET

import pytest

from md_doc_converter.converters.docx import diagnostics as _diagnostics
from md_doc_converter.converters.docx import pipeline as _pipeline
from md_doc_converter.converters.docx import publication as _publication
from tests.support.docx import (
    write_docx,
)

# Word document relationships: (identifier, type, target, target mode).
Relations = tuple[tuple[str, str, str, str], ...]
# The markdownlint rules, as rumdl checks them, that converted Markdown must follow.
CONVERTED_MARKDOWN_RULES = Path(__file__).with_name("converted.rumdl.toml")


def linted[**Options](
    convert: Callable[Options, dict[str, int]],
) -> Callable[Options, dict[str, int]]:
    """*convert*, then a check of the Markdown it published against markdownlint's rules."""
    signature = inspect.signature(convert)
    rumdl = Path(sysconfig.get_path("scripts")) / "rumdl"

    def checked(*args: Options.args, **kwargs: Options.kwargs) -> dict[str, int]:
        stats = convert(*args, **kwargs)
        call = signature.bind(*args, **kwargs)
        call.apply_defaults()
        options = call.arguments
        if not options["dry_run"]:
            published = _publication.requested_output(options["input_path"], options["output_path"])
            result = subprocess.run(
                [
                    rumdl,
                    "check",
                    "--config",
                    CONVERTED_MARKDOWN_RULES,
                    "--no-cache",
                    "--output-format",
                    "concise",
                    published,
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            assert result.returncode == 0, result.stdout + result.stderr
        return stats

    return checked


@dataclass(frozen=True)
class Converter:
    """Writes a Word document of synthetic body elements to the source path and converts it.

    `result, stats = convert(body)` returns the Markdown and the conversion's statistics;
    `result, report, warnings = convert.reported(body)` also keeps a transform report.
    """

    source: Path
    capsys: pytest.CaptureFixture[str]

    def __call__(
        self,
        body: list[ET.Element],
        *,
        output: Path | None = None,
        qualify: bool = False,
        relations: Relations = (),
        media: dict[str, bytes] | None = None,
        report: _diagnostics.TransformReport | None = None,
        extras: dict[str, bytes] | None = None,
        styles: tuple[ET.Element, ...] = (),
    ) -> tuple[str, dict[str, int]]:
        """Convert a document of *body*; return the Markdown for *output* and the statistics."""
        write_docx(
            self.source, body, relations=relations, media=media, extras=extras, styles=styles
        )
        stats = _pipeline.convert_docx(
            self.source,
            output,
            qualify_duplicate_headings=qualify,
            report=report,
        )
        return _publication.requested_output(self.source, output).read_text(encoding="utf-8"), stats

    def reported(
        self,
        body: list[ET.Element],
        *,
        output: Path | None = None,
        relations: Relations = (),
        media: dict[str, bytes] | None = None,
        extras: dict[str, bytes] | None = None,
        styles: tuple[ET.Element, ...] = (),
    ) -> tuple[str, _diagnostics.TransformReport, str]:
        """Convert with a transform report; return the output, the report, and its warnings."""
        report = _diagnostics.TransformReport()
        self.capsys.readouterr()  # Earlier output is not this conversion's warnings.
        result, _stats = self(
            body,
            output=output,
            relations=relations,
            media=media,
            report=report,
            extras=extras,
            styles=styles,
        )
        return result, report, self.capsys.readouterr().err
