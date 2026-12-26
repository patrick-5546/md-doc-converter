"""What a command prints, as README.md's "Messages" describes.

Warnings are counted by kind; without --verbose only the first `EXAMPLES` of each are shown. The
status line and colors are escape codes, written only to a terminal whose TERM is not dumb, and
on Windows only to a console that acts on them once asked to; NO_COLOR turns the colors off. The
command's console is active while it runs, so that shared code reports through `active`.
"""

from __future__ import annotations

import argparse
import os
import shutil
import sys
import threading
from collections import Counter
from collections.abc import Generator
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import Literal, TextIO

if sys.platform == "win32":
    import ctypes
    import msvcrt
    from ctypes import wintypes

Verbosity = Literal["quiet", "normal", "verbose"]

# How many warnings of each kind a command shows without --verbose.
EXAMPLES = 3

_COLORS = {"warning": "\033[1;33m", "error": "\033[1;31m"}
_RESET = "\033[0m"
_CLEAR_LINE = "\r\033[K"
# ENABLE_VIRTUAL_TERMINAL_PROCESSING, the console mode in which Windows acts on escape codes.
_WINDOWS_ESCAPE_CODES = 0x0004

_active: ContextVar[Console | None] = ContextVar("console", default=None)


def add_verbosity_options(parser: argparse.ArgumentParser) -> None:
    group = parser.add_mutually_exclusive_group()
    group.add_argument(
        "-v",
        "--verbose",
        dest="verbosity",
        action="store_const",
        const="verbose",
        default="normal",
        help="Show every warning, and the details of each step",
    )
    group.add_argument(
        "-q",
        "--quiet",
        dest="verbosity",
        action="store_const",
        const="quiet",
        help="Show only errors",
    )


def shown(path: str | os.PathLike[str]) -> str:
    """*path* as messages show it: relative to the working directory when it is inside it."""
    value = Path(path)
    if value.is_absolute():
        try:
            return str(value.relative_to(Path.cwd()))
        except ValueError:
            pass
    return str(value)


def plural(count: int, noun: str, nouns: str = "") -> str:
    """*count* and *noun*, or *nouns* (by default *noun* with an s) unless *count* is 1."""
    return f"{count} {noun if count == 1 else nouns or noun + 's'}"


def _acts_on_escape_codes(stream: TextIO) -> bool:
    """Whether the terminal that *stream* writes to acts on escape codes, such as colors.

    A Windows console shows them as text until it is asked to act on them, which this asks;
    terminals elsewhere act on them.
    """
    if sys.platform == "win32":
        try:
            handle = msvcrt.get_osfhandle(stream.fileno())
        except OSError, ValueError:
            return False
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        mode = wintypes.DWORD()
        if not kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
            return False
        return bool(
            mode.value & _WINDOWS_ESCAPE_CODES
            or kernel32.SetConsoleMode(handle, mode.value | _WINDOWS_ESCAPE_CODES)
        )
    return True


class Console:
    """The messages of one run of *command*."""

    def __init__(
        self, command: str, verbosity: Verbosity = "normal", *, stream: TextIO | None = None
    ) -> None:
        self.command = command
        self.verbosity: Verbosity = verbosity
        self._stream = stream
        # Warnings by kind, shown or not.
        self.counts: Counter[str] = Counter()
        self._status = ""
        # Background threads may report too; each message is written whole.
        self._lock = threading.RLock()

    @property
    def stream(self) -> TextIO:
        return sys.stderr if self._stream is None else self._stream

    @property
    def terminal(self) -> bool:
        """Whether the stream is a terminal that shows colors and the status line."""
        try:
            if not self.stream.isatty() or os.environ.get("TERM") == "dumb":
                return False
        except AttributeError, ValueError:
            return False
        return _acts_on_escape_codes(self.stream)

    def warning(self, message: str, *, kind: str = "", where: str = "") -> None:
        """Report a problem. Without --verbose, only the first few of each *kind* are shown."""
        with self._lock:
            self.counts[kind] += 1
            if self.verbosity == "quiet":
                return
            if self.verbosity == "normal" and kind and self.counts[kind] > EXAMPLES:
                return
            self._write(self._message("warning", message, where))

    def error(self, message: str, *, where: str = "") -> None:
        self._write(self._message("error", message, where))

    def note(self, message: str) -> None:
        """Say something that every run shows, unless --quiet."""
        if self.verbosity != "quiet":
            self._write(f"{self.command}: {message}")

    def block(self, lines: list[str]) -> None:
        """Print *lines*, such as a summary, as they are, unless --quiet."""
        if self.verbosity != "quiet":
            with self._lock:
                for line in lines:
                    self._write(line)

    def detail(self, message: str) -> None:
        """Say something that only --verbose shows: a step's details, or what worked out."""
        if self.verbosity == "verbose":
            self._write(f"{self.command}: {message}")

    def status(self, text: str) -> None:
        """Name the running step on a terminal, until the next step or the end of the run."""
        with self._lock:
            if self.verbosity == "quiet" or not self.terminal:
                return
            line = f"{self.command}: {text}"
            width = self._columns() - 1
            self._status = line if len(line) <= width else line[: max(width - 3, 0)] + "..."
            self.stream.write(_CLEAR_LINE + self._status)
            self.stream.flush()

    def suppressed(self) -> list[tuple[str, int]]:
        """The kinds of warnings not all shown, with how many were not, most first."""
        if self.verbosity != "normal":
            return []
        more = [
            (kind, count - EXAMPLES)
            for kind, count in self.counts.items()
            if kind and count > EXAMPLES
        ]
        return sorted(more, key=lambda item: (-item[1], item[0]))

    def finish(self, *, counted: bool = False) -> None:
        """Clear the status line; count the warnings not shown, unless a summary *counted* them."""
        with self._lock:
            self.clear_status()
            more = self.suppressed()
            if not counted:
                for kind, count in more:
                    self._write(self._message("warning", f"and {count} more: {kind}", ""))
            if more:
                self.note("--verbose shows every warning")

    def result(self, message: str) -> None:
        """Print the command's result on standard output, unless --quiet."""
        if self.verbosity != "quiet":
            with self._lock:
                self.clear_status()
                print(message, flush=True)

    def _message(self, label: str, message: str, where: str) -> str:
        if self.terminal and not os.environ.get("NO_COLOR"):
            label = f"{_COLORS[label]}{label}{_RESET}"
        prefix = f"{self.command}: {label}: {where}: " if where else f"{self.command}: {label}: "
        return prefix + message

    def clear_status(self) -> None:
        """Clear the status line."""
        if self._status:
            self.stream.write(_CLEAR_LINE)
            self.stream.flush()
            self._status = ""

    def _columns(self) -> int:
        """How wide the stream's terminal is, or else standard output's, as shutil finds it."""
        try:
            columns = os.get_terminal_size(self.stream.fileno()).columns
        except AttributeError, OSError, ValueError:
            columns = 0
        return columns or shutil.get_terminal_size().columns

    def _write(self, line: str) -> None:
        with self._lock:
            stream = self.stream
            if self._status:
                stream.write(_CLEAR_LINE)
            stream.write(line + "\n")
            if self._status:
                stream.write(self._status)
            stream.flush()


def active() -> Console:
    """The running command's console; outside a command, a new one, which shows every warning."""
    console = _active.get()
    return Console("md-doc-converter") if console is None else console


@contextmanager
def activated(console: Console) -> Generator[Console]:
    """Make *console* the active one while the command runs."""
    token = _active.set(console)
    try:
        yield console
    except KeyboardInterrupt:
        console.clear_status()
        raise
    finally:
        _active.reset(token)
