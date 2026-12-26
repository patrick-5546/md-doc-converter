"""Which of a document's SVGs could run a script, or cannot be read."""

from __future__ import annotations

from pathlib import Path

import pytest

from md_doc_converter.converters.docx import models as _models
from md_doc_converter.converters.docx import svg as _svg
from tests.support.docx import (
    svg_document,
)


def test_svg_css_resource_fragments_must_exist(tmp_path: Path) -> None:
    path = tmp_path / "source.svg"
    path.write_text(
        '<svg xmlns="http://www.w3.org/2000/svg"><path clip-path="url(#missing)"/></svg>',
        encoding="utf-8",
    )
    with pytest.raises(_models.ConversionError, match=r"Unresolved SVG resource"):
        _svg.validate_svg(path)
    path.write_text(
        '<svg xmlns="http://www.w3.org/2000/svg"><defs><clipPath id="clip"/></defs>'
        '<path clip-path="url(#clip)"/></svg>',
        encoding="utf-8",
    )
    _svg.validate_svg(path)


XHTML_DTD = (
    '<!DOCTYPE svg PUBLIC "-//W3C//DTD XHTML 1.0 Strict//EN" '
    '"http://www.w3.org/TR/xhtml1/DTD/xhtml1-strict.dtd">'
)


@pytest.mark.parametrize(
    "svg",
    [
        pytest.param(svg_document("<script>alert(1)</script>"), id="script"),
        pytest.param(svg_document('<rect onload="alert(1)"/>'), id="event-handler"),
        pytest.param(
            svg_document(
                '<foreignObject><body xmlns="http://www.w3.org/1999/xhtml">'
                "<script>alert(1)</script></body></foreignObject>"
            ),
            id="html-script",
        ),
        pytest.param(
            svg_document(
                '<foreignObject><iframe xmlns="http://www.w3.org/1999/xhtml" '
                'srcdoc="&lt;script&gt;alert(1)&lt;/script&gt;"/></foreignObject>'
            ),
            id="html-frame-document",
        ),
        pytest.param(
            svg_document(
                '<foreignObject><iframe xmlns="http://www.w3.org/1999/xhtml" '
                'src="javascript:alert(1)"/></foreignObject>'
            ),
            id="html-frame-javascript",
        ),
        pytest.param(
            svg_document(
                '<iframe xmlns="http://www.w3.org/1999/xhtml" '
                'srcdoc="&lt;script&gt;alert(1)&lt;/script&gt;"/>'
            ),
            id="html-outside-foreign-object",
        ),
        pytest.param(svg_document('<embed src="javascript:alert(1)"/>'), id="javascript-src"),
        pytest.param(
            svg_document(
                '<a><animate attributeName="href" values="javascript:alert(1)"/><text>x</text></a>'
            ),
            id="animated-link-values",
        ),
        pytest.param(
            svg_document(
                '<a><animate attributeName="href" values="#x; javascript:alert(1)"/>'
                "<text>x</text></a>"
            ),
            id="animated-link-later-value",
        ),
        pytest.param(
            svg_document(
                '<a><set attributeName="xlink:href" to="javascript:alert(1)"/><text>x</text></a>'
            ),
            id="animated-link-to",
        ),
        pytest.param(
            svg_document(
                '<a><animate attributeName="href" from="JavaScript:alert(1)" to="#x"/>'
                "<text>x</text></a>"
            ),
            id="animated-link-from",
        ),
        pytest.param(
            svg_document(
                '<a><set attributeName="href" to="java&#9;script:alert(1)"/><text>x</text></a>'
            ),
            id="tab-in-the-scheme",
        ),
        pytest.param(
            svg_document(
                '<a><set attributeName="href" to="vbscript:MsgBox(1)"/><text>x</text></a>'
            ),
            id="vbscript",
        ),
        pytest.param(
            svg_document(
                '<a href="data:text/html,&lt;script&gt;alert(1)&lt;/script&gt;"><text>x</text></a>'
            ),
            id="html-page-link",
        ),
        pytest.param(
            svg_document(
                '<iframe xmlns="http&colon;//www.w3.org/1999/xhtml" '
                'srcdoc="&lt;script&gt;alert(1)&lt;/script&gt;"/>',
                XHTML_DTD,
            ),
            id="entity-in-the-html-namespace",
        ),
        pytest.param(
            svg_document(
                '<a href="#r"><set attributeName="href" to="javascript&colon;alert(1)"/>'
                '<rect id="r" width="9" height="9"/></a>',
                XHTML_DTD,
            ),
            id="entity-in-a-script-url",
        ),
        pytest.param(
            svg_document(
                "<text>x</text>",
                '<!DOCTYPE svg [<!ENTITY % parts SYSTEM "parts.dtd"> %parts; '
                '<!ATTLIST svg onload CDATA "alert(1)">]>',
            ),
            id="declaration-after-a-parameter-entity",
        ),
    ],
)
def test_svgs_with_script_are_refused(svg: str) -> None:
    with pytest.raises(_svg.UnsafeSvgError, match=r"SVG contains script"):
        _svg.validate_svg_bytes(svg.encode(), "drawing.svg")


def test_an_svg_with_a_stylesheet_instruction_is_refused() -> None:
    svg = (
        b'<?xml-stylesheet type="text/xsl" href="drawing.xsl"?>'
        b'<svg xmlns="http://www.w3.org/2000/svg"><text>x</text></svg>'
    )
    with pytest.raises(_svg.UnsafeSvgError, match=r"SVG contains script"):
        _svg.validate_svg_bytes(svg, "drawing.svg")


@pytest.mark.parametrize(
    "svg",
    [
        pytest.param(
            b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script><rect></svg>',
            id="error-after-a-script",
        ),
        pytest.param(
            '<?xml version="1.0" encoding="Shift_JIS"?>'
            '<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>'.encode(
                "shift_jis"
            ),
            id="multi-byte-encoding",
        ),
        pytest.param(
            b'<?xml version="1.0" encoding="x-made-up"?><svg xmlns="http://www.w3.org/2000/svg"/>',
            id="unknown-encoding",
        ),
    ],
)
def test_an_svg_that_cannot_be_read_could_run_a_script(svg: bytes) -> None:
    with pytest.raises(_svg.UnsafeSvgError, match=r"Invalid SVG"):
        _svg.validate_svg_bytes(svg, "drawing.svg")


@pytest.mark.parametrize(
    "svg",
    [
        pytest.param(
            b'<html xmlns="http://www.w3.org/1999/xhtml"><script>alert(1)</script></html>',
            id="html-root",
        ),
        pytest.param(
            b'<svg xmlns="http://www.w3.org/2000/svg"><rect id="a"/><rect id="a"/>'
            b"<script>alert(1)</script></svg>",
            id="duplicate-identities",
        ),
    ],
)
def test_another_fault_does_not_hide_a_script(svg: bytes) -> None:
    with pytest.raises(_svg.UnsafeSvgError, match=r"SVG contains script"):
        _svg.validate_svg_bytes(svg, "drawing.svg")


@pytest.mark.parametrize(
    "svg",
    [
        pytest.param(
            svg_document(
                '<a href="#on"><animate attributeName="href" values="#on;#off" dur="1s"/>'
                '<rect id="on"/><rect id="off"/></a>'
            ),
            id="link-animated-within-the-svg",
        ),
        pytest.param(
            svg_document('<image href="data:image/png;base64,iVBORw0KGgo="/>'), id="embedded-image"
        ),
        # As Adobe Illustrator writes one.
        pytest.param(
            svg_document(
                '<g xmlns:i="&ns_ai;"><rect/></g>',
                '<!DOCTYPE svg PUBLIC "-//W3C//DTD SVG 1.1//EN" '
                '"http://www.w3.org/Graphics/SVG/1.1/DTD/svg11.dtd" '
                '[<!ENTITY ns_ai "http://ns.adobe.com/AdobeIllustrator/10.0/">]>',
            ),
            id="dtd-that-declares-its-entities",
        ),
    ],
)
def test_svgs_without_script_are_kept(svg: str) -> None:
    _svg.validate_svg_bytes(svg.encode(), "drawing.svg")
