"""Fixtures of the tests that convert whole Word documents."""

from __future__ import annotations

from pathlib import Path

import pytest

from md_doc_converter.converters.docx import pipeline as _pipeline
from tests.support.converter import Converter, linted


@pytest.fixture(autouse=True)
def lint_converted_markdown(monkeypatch: pytest.MonkeyPatch) -> None:
    """Check the Markdown that each in-process conversion in these tests publishes, including
    combinations that no expected output covers."""
    monkeypatch.setattr(_pipeline, "convert_docx", linted(_pipeline.convert_docx))


@pytest.fixture
def source(tmp_path: Path) -> Path:
    """Where a test writes its Word document; the Markdown goes next to it by default."""
    return tmp_path / "Synthetic Guide.docx"


@pytest.fixture
def convert(source: Path, capsys: pytest.CaptureFixture[str]) -> Converter:
    """Converts synthetic Word documents written to `source`; see `Converter`."""
    return Converter(source, capsys)
