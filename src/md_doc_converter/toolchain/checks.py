"""Prerequisite checks shared by rendering, setup and doctor."""

from __future__ import annotations

import argparse
import platform
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

from md_doc_converter import executables
from md_doc_converter.resources import package_version
from md_doc_converter.toolchain.environment import (
    BROWSER,
    NODE_MINIMUM,
    PANDOC_VERSION,
    PLATFORMS,
    Toolchain,
    current_platform,
    packages_current,
    toolchain,
)

PANDOC_FIX = "Run `md-doc-converter setup`, or `setup --no-render` for conversion only"
NODE_REQUIRED = ".".join(str(part) for part in NODE_MINIMUM[:2])
_PLATFORM_NAMES = [system.name for system in PLATFORMS.values()]
# The platforms that setup supports, for messages: "setup requires ...".
SUPPORTED_PLATFORMS = ", ".join(_PLATFORM_NAMES[:-1]) + " or " + _PLATFORM_NAMES[-1]
# How to install the other prerequisites: on Windows with winget, on macOS with Homebrew, or
# Apple's command line tools for Git, and elsewhere as distributions do.
WINDOWS = sys.platform == "win32"
MACOS = sys.platform == "darwin"


def _fix(*, windows: str, macos: str, linux: str) -> str:
    """The fix for this system, from those for each system."""
    return windows if WINDOWS else macos if MACOS else linux


NODE_FIX = _fix(
    windows=f"Install Node.js {NODE_REQUIRED} or newer with npm: "
    "`winget install OpenJS.NodeJS.LTS`, or from https://nodejs.org/",
    macos=f"Install Node.js {NODE_REQUIRED} or newer with npm: `brew install node`, or from "
    "https://nodejs.org/",
    linux=f"Install Node.js {NODE_REQUIRED} or newer with npm, from your distribution, nvm or "
    "https://nodejs.org/",
)
GIT_FIX = _fix(
    windows="Install Git: `winget install Git.Git`",
    macos="Install Git: `xcode-select --install`",
    linux="Install Git",
)
LIBREOFFICE_FIX = _fix(
    windows="Install LibreOffice: `winget install TheDocumentFoundation.LibreOffice`",
    macos="Install LibreOffice: `brew install --cask libreoffice`",
    linux="Install LibreOffice",
)
POPPLER_FIX = _fix(
    windows="Install Poppler: `winget install oschwartz10612.Poppler`",
    macos="Install Poppler: `brew install poppler`",
    linux="Install Poppler (`poppler-utils` in most distributions)",
)
# Fonts are checked on Linux alone, where fontconfig puts another font of the same metrics in the
# place of one that is not installed. Windows has Calibri and Arial. macOS has Arial, and no
# fontconfig: LibreOffice brings its own Carlito for Calibri, and the browser draws Calibri in
# another font unless it is installed.
LINUX = sys.platform.startswith("linux")
CARLITO_FIX = "Install Carlito (`fonts-crosextra-carlito` in Debian and Ubuntu)"
LIBERATION_FIX = "Install the Liberation fonts (`fonts-liberation` in Debian and Ubuntu)"
FONTCONFIG_FIX = "Install fontconfig"
SETUP_FIX = "Run `md-doc-converter setup`"
REINSTALL_FIX = "Run `md-doc-converter setup --force`"
# Rendering's main packages: Mermaid for diagrams, KaTeX for math, and the GitHub Markdown
# stylesheet.
RENDER_PACKAGES = ("@mermaid-js/mermaid-max", "katex", "github-markdown-css")
# The PDF printer's package.
PDF_PACKAGE = "puppeteer"


@dataclass(frozen=True)
class Check:
    name: str
    status: str  # "ok", "warn" or "error"
    detail: str
    fix: str = ""


def _reported_version(command: list[str]) -> str | None:
    """The first dotted version that a command reports, as it writes it."""
    try:
        result = subprocess.run(command, capture_output=True, text=True, check=False, timeout=60)
    except OSError, subprocess.SubprocessError:
        return None
    match = re.search(r"(\d+(?:\.\d+)+)", result.stdout or result.stderr or "")
    if result.returncode or match is None:
        return None
    return match.group(1)


def _version(command: list[str]) -> tuple[int, ...] | None:
    """Return the first dotted version a command reports, padded to three parts."""
    reported = _reported_version(command)
    if reported is None:
        return None
    version = tuple(int(part) for part in reported.split("."))
    return version + (0,) * (3 - len(version))


def _text(version: tuple[int, ...]) -> str:
    return ".".join(str(part) for part in version)


def installed_version(executable: Path) -> str | None:
    """The version an installed executable reports, or None when it is missing or silent.

    It is as the executable writes it, since Pandoc's versions, such as 3.14, have two parts
    or more, and are compared as setup's pinned version is written.
    """
    if not _executable(executable):
        return None
    return _reported_version([str(executable), "--version"])


def _executable(path: Path) -> bool:
    return path.is_file() and executables.runnable(path)


def check_platform() -> Check:
    system = current_platform()
    if system is not None:
        return Check("platform", "ok", system.name)
    return Check(
        "platform",
        "warn",
        f"{sys.platform} {platform.machine()} is not supported; setup requires "
        f"{SUPPORTED_PLATFORMS}",
    )


def _pandoc() -> tuple[str | None, str | None]:
    """The Pandoc that conversion and rendering use, first on PATH, and the version it reports."""
    pandoc = executables.which("pandoc")
    return pandoc, None if pandoc is None else installed_version(Path(pandoc))


def check_pandoc() -> Check:
    """The Pandoc that conversion and rendering use: setup's pinned copy, first on PATH."""
    pandoc, version = _pandoc()
    if pandoc is None:
        return Check("pandoc", "error", "not installed", PANDOC_FIX)
    if version is None:
        return Check("pandoc", "error", f"{pandoc} did not report a version", PANDOC_FIX)
    if version != PANDOC_VERSION:
        return Check(
            "pandoc",
            "warn",
            f"{version} ({pandoc}); md-doc-converter is tested with {PANDOC_VERSION}, "
            "so converted Markdown may differ",
            PANDOC_FIX,
        )
    return Check("pandoc", "ok", f"{version} ({pandoc})")


def pandoc_version_warning(output: str) -> str | None:
    """Why the *output*, such as "Markdown", of a command that runs Pandoc may differ: the Pandoc
    is not the version that md-doc-converter is tested with. None when it is, or when Pandoc
    does not run, which the command reports itself."""
    pandoc, version = _pandoc()
    if version is None or version == PANDOC_VERSION:
        return None
    return (
        f"Pandoc {version} ({pandoc}) is not {PANDOC_VERSION}, the version that "
        f"md-doc-converter is tested with, so the {output} may differ; "
        "md-doc-converter setup installs it"
    )


def check_node() -> Check:
    node = executables.which("node")
    if node is None:
        return Check("node", "error", "not found on PATH", NODE_FIX)
    version = _version([node, "--version"])
    if version is None:
        return Check("node", "error", f"{node} did not report a version", NODE_FIX)
    if version < NODE_MINIMUM:
        detail = f"{_text(version)} is older than {NODE_REQUIRED} ({node})"
        return Check("node", "error", detail, NODE_FIX)
    return Check("node", "ok", f"{_text(version)} ({node})")


def check_npm(tools: Toolchain) -> Check:
    npm = executables.which("npm")
    if npm is not None:
        return Check("npm", "ok", npm)
    # npm is only needed to install or update the renderer packages.
    status = "warn" if packages_current(tools) else "error"
    return Check("npm", status, "not found on PATH; setup needs it", NODE_FIX)


def check_packages(tools: Toolchain, *, pdf: bool = True) -> Check:
    if not packages_current(tools):
        return Check(
            "npm packages", "error", f"not installed or out of date in {tools.node_dir}", SETUP_FIX
        )
    packages = [*RENDER_PACKAGES, *([PDF_PACKAGE] if pdf else [])]
    missing = [
        name for name in packages if not (tools.node_modules / name / "package.json").is_file()
    ]
    if missing:
        return Check("npm packages", "error", "missing " + ", ".join(missing), REINSTALL_FIX)
    return Check("npm packages", "ok", str(tools.node_modules))


def check_browser(tools: Toolchain) -> Check:
    cache = tools.puppeteer_cache
    builds = [path.parents[1].name for path in tools.browser_builds() if _executable(path)]
    if not builds:
        return Check("browser", "error", f"no {BROWSER} in {cache}", REINSTALL_FIX)
    prefix = f"{tools.system.browser_platform}-"
    versions = ", ".join(build.removeprefix(prefix) for build in builds)
    return Check("browser", "ok", f"{BROWSER} {versions} ({cache})")


def _optional(name: str, path: str | None, purpose: str, fix: str) -> Check:
    if path is not None:
        return Check(name, "ok", path)
    return Check(name, "warn", f"not found; {purpose}", fix)


def check_git() -> Check:
    return _optional(
        "git",
        executables.which("git"),
        "Git-ignored files are included when a folder is converted or rendered",
        GIT_FIX,
    )


def check_libreoffice() -> Check:
    return _optional(
        "libreoffice",
        executables.libreoffice(),
        "EMF/WMF drawings in Word documents are kept in their original format",
        LIBREOFFICE_FIX,
    )


def check_poppler() -> Check:
    """Poppler turns LibreOffice's PDFs of EMF/WMF drawings into SVG; its pdftotext keeps the
    drawings' text searchable."""
    cairo = executables.poppler("pdftocairo")
    if cairo is None:
        return _optional(
            "poppler",
            None,
            "EMF/WMF drawings in Word documents are kept in their original format",
            POPPLER_FIX,
        )
    if executables.poppler("pdfinfo") is None:
        return Check(
            "poppler",
            "warn",
            f"no pdfinfo beside {cairo}; "
            "EMF/WMF drawings in Word documents are kept in their original format",
            POPPLER_FIX,
        )
    if executables.poppler("pdftotext") is None:
        return Check(
            "poppler",
            "warn",
            f"no pdftotext beside {cairo}; the text of converted EMF/WMF drawings is not "
            "searchable",
            POPPLER_FIX,
        )
    return Check("poppler", "ok", cairo)


def _check_font(font: str, others: tuple[str, ...], effect: str, fix: str) -> Check:
    """Whether text in *font* is drawn in it, or in one of the *others*, which have its metrics."""
    name = font.lower()
    fc_match = executables.which("fc-match")
    if fc_match is None:
        return Check(
            name, "warn", f"no fc-match; the {font} font cannot be checked", FONTCONFIG_FIX
        )
    try:
        result = subprocess.run(
            [fc_match, "--format=%{family}", font],
            capture_output=True,
            text=True,
            check=False,
            timeout=60,
        )
    except OSError, subprocess.SubprocessError:
        families: set[str] = set()
    else:
        families = {family.strip() for family in result.stdout.split(",")}
    if font in families:
        return Check(name, "ok", font)
    for other in others:
        if other in families:
            return Check(name, "ok", f"{other}, for {font}")
    missing = " or ".join([", ".join([font, *others[:-1]]), others[-1]])
    return Check(name, "warn", f"no {missing}; {effect}", fix)


def check_calibri() -> Check:
    return _check_font(
        "Calibri",
        ("Carlito",),
        "text in Calibri, which Office documents and drawings use, is drawn in another font",
        CARLITO_FIX,
    )


def check_arial() -> Check:
    """Mermaid sizes a diagram's boxes for labels in Arial."""
    return _check_font(
        "Arial",
        ("Liberation Sans", "Arimo"),
        "a long label in a Mermaid diagram may not fit its box",
        LIBERATION_FIX,
    )


def render_checks(tools: Toolchain, *, pdf: bool) -> list[Check]:
    """Checks that must pass before rendering; fast enough to run for every render."""
    return [
        check_pandoc(),
        check_node(),
        check_packages(tools, pdf=pdf),
        *([check_browser(tools)] if pdf else []),
    ]


def render_problems(tools: Toolchain, *, pdf: bool) -> list[str]:
    return [
        f"{check.name}: {check.detail}. {check.fix}".rstrip()
        for check in render_checks(tools, pdf=pdf)
        if check.status == "error"
    ]


def doctor_checks(tools: Toolchain, *, render: bool = True) -> list[Check]:
    """The checks of every prerequisite, or without *render*, of those for conversion."""
    rendering = [check_node(), check_npm(tools), check_packages(tools), check_browser(tools)]
    return [
        check_platform(),
        check_pandoc(),
        *(rendering if render else []),
        check_git(),
        check_libreoffice(),
        check_poppler(),
        *([check_calibri()] if LINUX else []),
        *([check_arial()] if LINUX and render else []),
    ]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="md-doc-converter doctor",
        description="Check the prerequisites for conversion and rendering.",
    )
    parser.add_argument(
        "--no-render",
        action="store_true",
        help="Check only what conversion needs, as `setup --no-render` installs it",
    )
    render = not parser.parse_args(argv).no_render
    tools = toolchain()
    report = doctor_checks(tools, render=render)
    print(f"md-doc-converter {package_version()} (Python {platform.python_version()})")
    print(f"Toolchain: {tools.root}")
    print()
    width = max(len(check.name) for check in report)
    for check in report:
        print(f"  {check.status:<6} {check.name:<{width}}  {check.detail}")
        if check.fix and check.status != "ok":
            print(f"  {'':<6} {'':<{width}}  -> {check.fix}")
    print()
    errors = sum(check.status == "error" for check in report)
    if errors:
        print(
            f"Not ready to {'render' if render else 'convert'}: {errors} problem(s) listed above."
        )
        return 1
    print(f"Ready: conversion {'and rendering ' if render else ''}prerequisites are installed.")
    return 0
