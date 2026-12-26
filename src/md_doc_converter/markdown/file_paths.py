r"""File system paths as the URL paths that link and image targets hold, and back.

A URL path separates folders with slashes and percent-encodes the characters that would end the
path or start a query or fragment. On Windows, it names the folder C:\docs as /C:/docs, as a
file URL does, and a network share's \\server\share as //server/share.
"""

from __future__ import annotations

import ntpath
import os
import re
from pathlib import Path
from urllib.parse import quote, unquote

WINDOWS = os.name == "nt"
# A drive, such as C:, at the start of a Windows path or, after a slash, of its URL path.
_DRIVE = re.compile(r"[A-Za-z]:(?=/|$)")
_URL_DRIVE = re.compile(r"/[A-Za-z]:(?=/|$)")
# The prefixes with which Windows takes a path as it is written: \\?\, and \??\ in CreateFile.
_VERBATIM = ("\\\\?\\", "\\??\\")


def url_path(path: str, *, windows: bool | None = None) -> str:
    """The URL path of the file system *path*, absolute or relative, percent-encoded."""
    if not (WINDOWS if windows is None else windows):
        return quote(path, safe="/")
    path = path.replace("\\", "/")
    if _DRIVE.match(path):
        path = "/" + path
    # Windows allows a colon only after a drive letter.
    return quote(path, safe="/:")


def file_path(path: str, *, windows: bool | None = None) -> str:
    """The file system path that the URL path *path* names, percent-decoded."""
    decoded = unquote(path)
    if not (WINDOWS if windows is None else windows):
        return decoded
    if _URL_DRIVE.match(decoded):
        decoded = decoded[1:]
    return decoded.replace("/", "\\")


def local_url_path(path: str, *, windows: bool | None = None) -> str | None:
    r"""The URL path of the file on this computer that a file URL's *path* names, or None if there
    is none, or if it may be on another computer's share.

    Word writes file:///C:\docs\a.txt on Windows, and file:///docs/a.txt or file:////docs/a.txt
    on macOS.
    """
    if not (WINDOWS if windows is None else windows):
        return "/" + path.lstrip("/") if path.startswith("/") else None
    path = path.replace("\\", "/")
    return path if _URL_DRIVE.match(path) else None


def root_relative(path: str, *, windows: bool | None = None) -> bool:
    r"""Whether the URL path *path* starts at a root that it does not name, as /docs/chart.png
    does: two slashes start a host, and on Windows, /C:/docs names a drive and /\server\share a
    share."""
    if not path.startswith("/") or path.startswith("//"):
        return False
    if not (WINDOWS if windows is None else windows):
        return True
    return not ntpath.splitroot(file_path(path, windows=True))[0]


def elsewhere(path: str, here: str, *, windows: bool | None = None) -> bool:
    r"""Whether, on Windows, the file system *path* is on a share other than the one that holds
    *here*, such as \\server\share\chart.png, which Windows would connect to the share's computer
    just to look at.

    *path* is judged as written, which Windows opens, and as ntpath.normpath normalizes it, which
    Path.resolve opens.
    """
    if not (WINDOWS if windows is None else windows):
        return False
    shares = {"", _share(here)} - {None}
    return any(_share(form) not in shares for form in (path, ntpath.normpath(path)))


def _share(path: str) -> str | None:
    r"""The share that the Windows *path* is on, as \\server\share in lower case, or "" for one on
    a drive, or relative; None for one that may be on any computer."""
    if path.startswith(_VERBATIM):
        rest = ntpath.normcase(path[4:])
        if rest.startswith("unc\\"):
            path = "\\\\" + rest[4:]
        elif _DRIVE.match(rest.replace("\\", "/")):
            return ""
        else:
            return None
    drive = ntpath.normcase(ntpath.splitroot(path)[0])
    if not drive.startswith("\\\\"):
        return ""
    # A device path, such as \\.\ or //?/ though not \\?\, may be on any computer: Windows
    # applies its .. over the drive or share in it. \\. alone is the devices' root.
    return None if drive[2:3] in {".", "?"} and drive[3:4] in {"", "\\"} else drive


def identity(path: Path) -> tuple[int, int]:
    """The device and inode of the file that *path* leads to."""
    info = path.stat()
    return info.st_dev, info.st_ino
