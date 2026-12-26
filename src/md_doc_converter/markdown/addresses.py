"""Web and e-mail addresses in text, which GitHub shows as links."""

from __future__ import annotations

import re

from md_doc_converter.pandoc import JSONValue

_ADDRESS = (
    r"(?<![A-Za-z0-9])(?:https?|ftp)://[^\s<>\"'`]+"
    r"|(?<![\w./:@%+-])(?P<email>[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+)"
)
_BARE_ADDRESS = re.compile(_ADDRESS, re.IGNORECASE)
# GitHub takes www. for an address only at the start of a text or after one of these.
_BARE_OR_WWW = re.compile(_ADDRESS + r"|(?<![^\s*_~(])www\.[^\s<>\"'`]+", re.IGNORECASE)
# What holds no text that could be a link of its own.
_NO_LINKS = frozenset({"Link", "Image", "Code", "CodeBlock", "RawInline", "RawBlock", "Math"})
_HTML_LINK = re.compile(r"(</a\s*>)|<a\s[^>]*?\bhref\b", re.IGNORECASE)


def _address_without_trailing_punctuation(address: str) -> str:
    """*address* without the punctuation GFM leaves outside an extended autolink."""
    while address:
        last = address[-1]
        if (
            last in ".,:;!?*_~'\""
            or (last == ")" and address.count(")") > address.count("("))
            or (last == "]" and address.count("]") > address.count("["))
        ):
            address = address[:-1]
        else:
            break
    return address


def linked_addresses(text: str, *, www: bool = False) -> list[JSONValue] | None:
    """*text* as Str and autolink Link inlines, or None without a bare address in it; with *www*,
    one can start with www. too."""
    pieces: list[JSONValue] = []
    position = 0
    for match in (_BARE_OR_WWW if www else _BARE_ADDRESS).finditer(text):
        email = match["email"] is not None
        address = _address_without_trailing_punctuation(match.group(0))
        if not email and not re.fullmatch(r"(?:[A-Za-z]+://|www\.)\S+", address, re.IGNORECASE):
            continue
        start, end = match.start(), match.start() + len(address)
        scheme = "mailto:" if email else "" if "://" in address else "http://"
        if start > position:
            pieces.append({"t": "Str", "c": text[position:start]})
        pieces.append(
            {
                "t": "Link",
                "c": [
                    ["", ["email" if email else "uri"], []],
                    [{"t": "Str", "c": address}],
                    [scheme + address, ""],
                ],
            }
        )
        position = end
    if not pieces:
        return None
    if position < len(text):
        pieces.append({"t": "Str", "c": text[position:]})
    return pieces


def _html_link(item: JSONValue) -> bool | None:
    """Whether *item*, if it is a tag of an HTML link, opens it; None for anything else."""
    if isinstance(item, dict) and item.get("t") == "RawInline":
        content = item.get("c")
        if isinstance(content, list) and (tag := _HTML_LINK.match(str(content[1]))):
            return not tag[1]
    return None


def link_addresses(value: JSONValue, *, www: bool = False) -> int:
    """Make each bare web or e-mail address in the prose of Pandoc JSON *value* an autolink;
    return how many. With *www*, those that start with www. are too."""
    linked = 0
    if isinstance(value, list):
        index = 0
        in_link = False
        while index < len(value):
            item = value[index]
            if (opens := _html_link(item)) is not None:
                in_link = opens
            elif in_link:
                pass
            elif (
                isinstance(item, dict)
                and item.get("t") == "Str"
                and (pieces := linked_addresses(str(item.get("c")), www=www)) is not None
            ):
                value[index : index + 1] = pieces
                linked += sum(
                    isinstance(piece, dict) and piece.get("t") == "Link" for piece in pieces
                )
                index += len(pieces)
                continue
            else:
                linked += link_addresses(item, www=www)
            index += 1
    elif isinstance(value, dict) and value.get("t") not in _NO_LINKS:
        for item in value.values():
            linked += link_addresses(item, www=www)
    return linked
