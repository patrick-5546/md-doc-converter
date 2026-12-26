"""Mermaid diagrams drawn by the installed Mermaid."""

from __future__ import annotations

import base64
import html
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import unquote

import pytest

from tests.support.docx import PNG
from tests.support.suites import poppler
from tests.support.web_server import WebServer

CLI = (sys.executable, "-m", "md_doc_converter")
# One diagram of each common type.
DIAGRAMS = """# Diagrams

```mermaid
flowchart LR
  accTitle: Request path & queue
  accDescr: A client's request reaches a worker.
  A[Client label] --> B{Pipe 0} -->|all| C[Worker 1]
```

```mermaid
sequenceDiagram
  accDescr {
    The client logs in,
    and the server answers.
  }
  Client->>Server: login all
  Server-->>Client: token 0
```

```mermaid
---
title: Pools
---
classDiagram
  class Pool
  Pool <|-- SmallPool
```

```mermaid
stateDiagram-v2
  [*] --> Idle
  Idle --> Loading: load 0
```
"""
LABELS = [
    "Client label",
    "Pipe 0",
    "Worker 1",
    "login all",
    "token 0",
    "SmallPool",
    "Idle",
    "load 0",
]
ALT_TEXTS = [
    "Request path & queue. A client's request reaches a worker.",
    "The client logs in, and the server answers.",
    "Pools",
    "State diagram",
]


@dataclass(frozen=True)
class Printed:
    html: str
    pdf: Path


def svgs(html: str) -> list[str]:
    """The SVG of each Mermaid diagram in *html*."""
    images: list[str] = []
    for tag in re.findall(r"<img\s[^>]*>", html):
        if 'class="mermaid-diagram"' not in tag:
            continue
        header, data = re.findall(r'src="([^"]+)"', tag)[0].split(",", 1)
        images.append(
            base64.b64decode(data).decode("utf-8") if header.endswith(";base64") else unquote(data)
        )
    return images


def alt_texts(page: str) -> list[str]:
    """The alt text of each Mermaid diagram in the HTML *page*."""
    return [
        html.unescape(re.findall(r'\salt="([^"]*)"', tag)[0])
        for tag in re.findall(r"<img\s[^>]*>", page)
        if 'class="mermaid-diagram"' in tag
    ]


def figure_alt_texts(pdf: Path) -> list[str]:
    """The alt text in *pdf*, which Chrome writes as a literal string, or in hex as UTF-16."""
    found: list[str] = []
    pattern = rb"/Alt\s*(?:\(((?:\\.|[^\\)])*)\)|<([0-9A-Fa-f]*)>)"
    for literal, hexadecimal in re.findall(pattern, pdf.read_bytes()):
        if hexadecimal:
            found.append(bytes.fromhex(hexadecimal.decode("ascii")).decode("utf-16"))
        else:
            found.append(re.sub(rb"\\(.)", rb"\1", literal).decode("latin-1"))
    return found


def rendered(markdown: str, directory: Path) -> tuple[list[str], str]:
    """Render *markdown* to HTML; return the SVG of each Mermaid diagram in it, and the messages."""
    source = directory / "page.md"
    source.write_text(markdown, encoding="utf-8")
    result = subprocess.run(
        [*CLI, "md-to-html", str(source)], capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stdout + result.stderr
    return svgs(source.with_suffix(".html").read_text(encoding="utf-8")), result.stderr


@pytest.fixture(scope="module")
def printed(tmp_path_factory: pytest.TempPathFactory) -> Printed:
    """DIAGRAMS printed to PDF, with the HTML that was printed."""
    directory = tmp_path_factory.mktemp("diagrams")
    source = directory / "diagrams.md"
    source.write_text(DIAGRAMS, encoding="utf-8")
    kept = directory / "intermediates"
    result = subprocess.run(
        [*CLI, "md-to-pdf", str(source), "--keep-intermediates", str(kept)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    html = (kept / "render" / "diagrams.html").read_text(encoding="utf-8")
    return Printed(html, source.with_suffix(".pdf"))


def pdf_text(pdf: Path) -> str:
    """The PDF's text, its words separated by single spaces."""
    result = subprocess.run(
        [poppler("pdftotext"), "-raw", str(pdf), "-"], capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stderr
    return " ".join(result.stdout.split())


def test_diagram_labels_are_text_in_the_pdf(printed: Printed) -> None:
    assert len(svgs(printed.html)) == 4
    text = pdf_text(printed.pdf)
    assert [label for label in LABELS if label not in text] == []


def test_diagrams_have_alt_text_in_the_html_and_the_pdf(printed: Printed) -> None:
    assert alt_texts(printed.html) == ALT_TEXTS
    # Chrome gives each image's figure its alt text.
    assert sorted(figure_alt_texts(printed.pdf)) == sorted(ALT_TEXTS)


def test_what_mermaid_leaves_to_other_packages_is_drawn(tmp_path: Path) -> None:
    # Mermaid warns of what it cannot draw without a package, and draws the diagram without it.
    flowchart = "flowchart LR\n  A --> B"
    sources = [
        *(f"---\nconfig:\n  layout: {name}\n---\n{flowchart}" for name in ("elk", "grid")),
        "---\nconfig:\n  layout: tidy-tree\n---\nmindmap\n  Root\n    Leaf",
        f"---\nconfig:\n  look: handDrawn\n---\n{flowchart}",
        "zenuml\n  Client->Server: request()",
        'flowchart LR\n  A["$$x^2 + y_i$$"] --> B[fa:fa-car Größe] --> C[fab:fa-github Code]',
        "flowchart LR\n  D[far:fa-bell Bell] --> E[fas:fa-home Home]",
    ]
    drawn, messages = rendered("\n\n".join(f"```mermaid\n{s}\n```" for s in sources), tmp_path)
    assert len(drawn) == len(sources)
    assert "warning" not in messages
    assert not [svg for svg in drawn if "$$" in svg or "fa-" in svg]
    # Only the last two have icons, and so their credit.
    assert [svg.count("<!-- Font Awesome Free") for svg in drawn] == [0, 0, 0, 0, 0, 1, 1]
    assert "Größe" in drawn[-2]


def test_every_type_of_diagram_has_its_natural_size(tmp_path: Path) -> None:
    # Mermaid makes some types as wide as the page by default.
    drawn, _messages = rendered(
        '```mermaid\npie\n  "A" : 1\n```\n\n'
        "```mermaid\nblock-beta\n  columns 2\n  a b\n```\n\n"
        '```mermaid\nC4Context\n  Person(a, "User")\n```\n',
        tmp_path,
    )
    sizes = [re.findall(r'\s(?:width|height)="([^"]*)"', svg.split(">")[0]) for svg in drawn]
    assert [len(size) for size in sizes] == [2, 2, 2]
    assert all(float(length) > 0 for size in sizes for length in size)


def test_diagrams_load_nothing(web: WebServer, tmp_path: Path) -> None:
    [svg], messages = rendered(
        "```mermaid\n---\nconfig:\n"
        f'  themeCSS: ".node rect {{ fill: url({web.url}/theme.png); }}"\n'
        "  themeVariables:\n"
        f'    primaryColor: "url({web.url}/color.png)"\n'
        "---\nflowchart LR\n"
        f"  A[\"<img src='{web.url}/label.png'> Start\"] --> B[End]\n"
        '  C@{ img: "file:///shape.png", label: "Shape", w: 40, h: 40 }\n```\n',
        tmp_path,
    )
    assert "Start" in svg
    assert not re.search(r"url\((?!#)|<image|<img", svg)
    assert web.requests == []
    warning = "page.md: Mermaid diagram 1 of 1 (flowchart LR): "
    assert f'{warning}Config key "themeCSS"' in messages
    assert f'{warning}The image "file:///shape.png" was removed' in messages


def test_an_image_shape_cannot_show_an_image_by_url(web: WebServer, tmp_path: Path) -> None:
    web.files["/shape.png"] = (PNG, "image/png")
    source = tmp_path / "page.md"
    source.write_text(
        "```mermaid\nflowchart LR\n"
        f'  A@{{ img: "{web.url}/shape.png", label: "Shape", pos: "t", w: 40, h: 40 }}\n```\n',
        encoding="utf-8",
    )
    result = subprocess.run(
        [*CLI, "md-to-html", str(source)], capture_output=True, text=True, check=False
    )
    assert result.returncode == 1
    assert "Mermaid diagram 1 of 1 (flowchart LR) could not be rendered:" in result.stderr
    assert f"must be a data: URL, not {web.url}/shape.png" in result.stderr
    assert web.requests == []
