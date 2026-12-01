r"""File system paths as the URL paths that link and image targets hold, and back.

A URL path separates folders with slashes and percent-encodes the characters that would end the
path or start a query or fragment. On Windows, it names the folder C:\docs as /C:/docs, as a
file URL does, and a network share's \\server\share as //server/share. `elsewhere` tells
whether Windows would connect to another computer just to look at a path.
"""

from __future__ import annotations

import ntpath
import os
import re
from urllib.parse import SplitResult, quote, unquote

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


def target_path(url: SplitResult, *, windows: bool | None = None) -> str | None:
    """The URL path of the file that a target, split as *url*, names: its path, and after a host,
    on Windows, the path on that host's share, such as //server/share/doc.md, as a file URL's
    host and path name it; elsewhere, none."""
    if not url.netloc:
        return url.path
    return f"//{url.netloc}{url.path}" if (WINDOWS if windows is None else windows) else None


def elsewhere(path: str, here: str, *, windows: bool | None = None) -> bool:
    r"""Whether, on Windows, the file system *path* is on a share other than the one that holds
    *here*, such as \\server\share\chart.png, which Windows would connect to the share's computer
    just to look at.

    *path* is judged as written, which Windows opens, and as ntpath.normpath normalizes it, which
    Path.resolve opens. A device path, \\.\..., is elsewhere, since Windows applies its .. over the
    drive or share in it, as in \\.\C:\..\UNC\server\share\.... So is a path that Windows takes
    as written, such as \\?\GLOBALROOT\..., unless it names a drive or a share in another way:
    \\?\C:\... or \\?\UNC\server\share\....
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
    # Two separators, then . or ? and a separator, start a device path, which Windows normalizes:
    # \\.\ or //?/, say, though not \\?\ itself; \\. alone is the devices' root.
    return None if drive[2:3] in {".", "?"} and drive[3:4] in {"", "\\"} else drive
