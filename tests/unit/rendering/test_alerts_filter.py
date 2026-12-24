"""alerts.lua, which writes alerts as GitHub does."""

from __future__ import annotations

import subprocess

import pytest

from md_doc_converter.markdown.document import READER
from md_doc_converter.resources import asset_path


@pytest.mark.parametrize("kind", ["Note", "Tip", "Important", "Warning", "Caution"])
def test_an_alert_is_written_as_github_writes_it(kind: str, pandoc: str) -> None:
    result = subprocess.run(
        [pandoc, f"--from={READER}", "--to=html5", f"--lua-filter={asset_path('alerts.lua')}"],
        input=f"> [!{kind.upper()}]\n> Text.\n",
        capture_output=True,
        text=True,
        check=True,
    )

    assert result.stdout == (
        f'<div class="markdown-alert markdown-alert-{kind.lower()}">\n'
        f'<p class="markdown-alert-title">{kind}</p>\n<p>Text.</p>\n</div>\n'
    )


def test_other_quotes_stay_quotes(pandoc: str) -> None:
    result = subprocess.run(
        [pandoc, f"--from={READER}", "--to=html5", f"--lua-filter={asset_path('alerts.lua')}"],
        input="> [!NOTE] Text.\n\n<!-- -->\n\n> [!OTHER]\n> Text.\n",
        capture_output=True,
        text=True,
        check=True,
    )

    assert result.stdout.count("<blockquote>") == 2
    assert "markdown-alert" not in result.stdout
