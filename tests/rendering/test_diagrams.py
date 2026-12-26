"""Mermaid diagrams drawn by the installed Mermaid, with the packages that it loads."""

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
# One diagram of each common type. Their labels hold letters, such as "l" and "0", that Chrome
# prints without their text in Mermaid's own font, so labels are drawn in the text's fonts.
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


def diagrams(markdown: str, directory: Path) -> list[str]:
    """Render *markdown* to HTML; return the SVG of each Mermaid diagram in it."""
    source = directory / "page.md"
    source.write_text(markdown, encoding="utf-8")
    result = subprocess.run(
        [*CLI, "md-to-html", str(source)], capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stdout + result.stderr
    return svgs(source.with_suffix(".html").read_text(encoding="utf-8"))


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
    # Diagrams embed no font of their own: their labels use the text's fonts.
    images = svgs(printed.html)
    assert len(images) == 4
    assert not [svg for svg in images if "@font-face" in svg]
    text = pdf_text(printed.pdf)
    assert [label for label in LABELS if label not in text] == []


def test_diagrams_have_alt_text_in_the_html_and_the_pdf(printed: Printed) -> None:
    assert alt_texts(printed.html) == ALT_TEXTS
    # Chrome gives each image's figure its alt text.
    assert sorted(figure_alt_texts(printed.pdf)) == sorted(ALT_TEXTS)


def test_math_in_a_diagram_is_drawn_with_katex(tmp_path: Path) -> None:
    # Mermaid and the math filter share one KaTeX, whose stylesheet the diagram keeps.
    [svg] = diagrams('```mermaid\nflowchart LR\n  A["$$x^2 + y_i$$"] --> B[Plain]\n```\n', tmp_path)
    assert "<math" in svg
    assert "$$" not in svg
    assert ".katex {" in svg


def test_a_diagram_embeds_the_fonts_that_it_uses(tmp_path: Path) -> None:
    icons, journey, plain = diagrams(
        "```mermaid\nflowchart LR\n  A[fa:fa-car Größe] --> B[End]\n```\n\n"
        "```mermaid\njourney\n  title Day\n  section Work\n    Write: 5: Me\n```\n\n"
        "```mermaid\nflowchart LR\n  A --> B\n```\n",
        tmp_path,
    )
    fonts = re.compile(r'@font-face \{ font-family: "([^"]+)"[^}]*url\("data:font/woff2;base64,')
    assert set(fonts.findall(icons)) == {"Font Awesome 7 Free"}
    assert ".fa-car" in icons
    assert "Größe" in icons
    assert set(fonts.findall(journey)) == {"Open Sans"}
    assert "@font-face" not in plain


def test_zenuml_diagrams_are_drawn(tmp_path: Path) -> None:
    # ZenUML's optional canvas package, which setup does not install, draws only in Node.js.
    [svg] = diagrams(
        "```mermaid\nzenuml\n  title Order\n  Client->Server: request()\n```\n", tmp_path
    )
    assert 'aria-roledescription="zenuml"' in svg
    assert "request" in svg


def test_diagrams_request_no_url(web: WebServer, tmp_path: Path) -> None:
    [svg] = diagrams(
        "```mermaid\n---\nconfig:\n"
        f'  themeCSS: ".node rect {{ fill: url({web.url}/theme.png); }}"\n'
        "---\nflowchart LR\n"
        f"  A[\"<img src='{web.url}/label.png'> Start\"] --> B[End]\n```\n",
        tmp_path,
    )
    assert "Start" in svg
    assert web.requests == []


@pytest.mark.parametrize("scheme", ["http", "file"])
def test_an_image_shape_cannot_show_an_image_by_url(
    scheme: str, web: WebServer, tmp_path: Path
) -> None:
    # Mermaid sizes the shape from its image, which it cannot load.
    web.files["/shape.png"] = (PNG, "image/png")
    (tmp_path / "shape.png").write_bytes(PNG)
    folder = web.url if scheme == "http" else tmp_path.as_uri()
    source = tmp_path / "page.md"
    source.write_text(
        "```mermaid\nflowchart LR\n"
        f'  A@{{ img: "{folder}/shape.png", label: "Shape", pos: "t", w: 40, h: 40 }}\n```\n',
        encoding="utf-8",
    )
    result = subprocess.run(
        [*CLI, "md-to-html", str(source)], capture_output=True, text=True, check=False
    )
    assert result.returncode == 1
    assert "Mermaid diagram 1 of 1 (flowchart LR) could not be rendered:" in result.stderr
    assert web.requests == []


MINDMAP = "mindmap\n  root((Root))\n    Alpha\n      One\n      Two\n    Beta\n      Three\n"


def test_the_tidy_tree_layout_is_installed(tmp_path: Path) -> None:
    # Without its package, Mermaid draws its default layout instead, and reports nothing.
    tidy, default = diagrams(
        f"```mermaid\n---\nconfig:\n  layout: tidy-tree\n---\n{MINDMAP}```\n\n"
        f"```mermaid\n{MINDMAP}```\n",
        tmp_path,
    )
    view_box = re.compile(r'viewBox="([^"]*)"')
    assert view_box.findall(tidy)[0] != view_box.findall(default)[0]
