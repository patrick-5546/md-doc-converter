"""Find the programs that md-doc-converter runs: on PATH, never in the current folder.

Windows looks for a program in the current folder before PATH, both when it starts a program by
name and in shutil.which. An empty or relative folder on PATH, such as the empty one in
/usr/bin::/bin or ".", is the current folder or one in it. md-doc-converter converts and renders
documents from anywhere, so it looks only in the absolute folders on PATH, and runs each program
by its absolute path: a program named pandoc or git in a folder of documents never runs. The
programs that it runs get only those folders on PATH too, since some look for others by name:
on Linux, LibreOffice's launcher is a shell script that runs dirname, sed and uname.
"""

from __future__ import annotations

import errno
import os
import shutil
import sys
from pathlib import Path

# The extensions that Windows tries when PATHEXT is not set.
_DEFAULT_PATHEXT = ".COM;.EXE;.BAT;.CMD"
# The folders that macOS keeps applications in, such as LibreOffice.app.
_MACOS_APPLICATIONS = ("/Applications", "~/Applications")


def absolute_folders(path: str) -> list[str]:
    """The absolute folders on *path*, a list of folders such as PATH, in its order."""
    return [folder for folder in path.split(os.pathsep) if Path(folder).is_absolute()]


def which(name: str, path: str | None = None) -> str | None:
    """The absolute path of the program *name*, or None if there is none.

    A name without a folder is looked for in the absolute folders on *path*, by default PATH,
    and on Windows with each extension that PATHEXT lists; a name with a folder is looked for
    there.
    """
    search = os.environ.get("PATH") if path is None else path
    if search is not None:
        search = os.pathsep.join(absolute_folders(search))
    if sys.platform == "win32":
        found = _windows_which(name, search or "")
    else:
        # Without PATH, shutil.which looks in the system's default folders, which are absolute.
        found = shutil.which(name, path=search)
    return None if found is None else os.path.abspath(found)  # noqa: PTH100


def _windows_which(name: str, path: str) -> str | None:
    folder, file = os.path.split(name)
    folders = [folder] if folder else path.split(os.pathsep)
    pathext = os.environ.get("PATHEXT") or _DEFAULT_PATHEXT
    extensions = [extension.lower() for extension in pathext.split(os.pathsep) if extension]
    # As cmd.exe does: a name that ends with one of the extensions as it is, then with each.
    candidates = [file] if file.lower().endswith(tuple(extensions)) else []
    candidates += [file + extension for extension in extensions]
    for directory in filter(None, folders):
        for candidate in candidates:
            full = os.path.join(directory, candidate)  # noqa: PTH118
            if os.path.isfile(full):  # noqa: PTH113
                return full
    return None


def poppler(command: str) -> str | None:
    """Poppler's *command*: the one in the folder of pdftocairo, which only Poppler has.

    The first *command* on PATH may be another program's: on Windows, Git Bash puts Git's own
    pdftotext, from xpdf, which lacks Poppler's options, before every other.
    """
    cairo = which("pdftocairo")
    return None if cairo is None else which(command, str(Path(cairo).parent))


def resolve(name: str, path: str | None = None) -> str:
    """The absolute path of the program *name*, as which() finds it.

    FileNotFoundError, as starting a program that is not installed raises, when there is none.
    """
    found = which(name, path)
    if found is None:
        raise FileNotFoundError(errno.ENOENT, os.strerror(errno.ENOENT), name)
    return found


def runnable(path: Path) -> bool:
    """Whether the file *path* is a program: on Windows, one with an extension that PATHEXT
    lists, and elsewhere, one with permission to run."""
    found = which(str(path))
    absolute = os.path.abspath(path)  # noqa: PTH100
    return found is not None and os.path.normcase(found) == os.path.normcase(absolute)


def libreoffice() -> str | None:
    """LibreOffice's command, on PATH or where LibreOffice is installed on macOS and Windows."""
    found = [which("libreoffice"), which("soffice")]
    if sys.platform == "win32":
        for variable in ("ProgramFiles", "ProgramW6432", "ProgramFiles(x86)"):
            base = os.environ.get(variable, "")
            # soffice.com, unlike soffice.exe, waits for the conversion and shows its output.
            command = Path(base, "LibreOffice", "program", "soffice.com")
            found.append(str(command) if base and command.is_file() else None)
    elif sys.platform == "darwin":
        for folder in _MACOS_APPLICATIONS:
            app = Path(folder).expanduser() / "LibreOffice.app"
            found.append(which(str(app / "Contents" / "MacOS" / "soffice")))
    return next((command for command in found if command is not None), None)
