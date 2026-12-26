"""Install the pinned toolchain: Pandoc, and the npm packages with their browser."""

from __future__ import annotations

import argparse
import hashlib
import http.client
import os
import platform
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
import zipfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import IO

from md_doc_converter import executables
from md_doc_converter.toolchain.checks import (
    NODE_FIX,
    NODE_REQUIRED,
    SUPPORTED_PLATFORMS,
    check_browser,
    check_node,
    check_packages,
    installed_version,
)
from md_doc_converter.toolchain.environment import (
    BROWSER,
    LINUX,
    MACOS,
    MANIFEST_DIR,
    MANIFESTS,
    PANDOC_VERSION,
    WINDOWS,
    Platform,
    Toolchain,
    current_platform,
    host_platform,
    toolchain,
    write_stamp,
)

DOWNLOAD_TIMEOUT = 120


@dataclass(frozen=True)
class Archive:
    """A pinned release archive holding one executable that `setup` installs into bin/."""

    name: str
    version: str
    file: str
    url: str
    sha256: str
    member: PurePosixPath

    @property
    def executable(self) -> str:
        return self.member.name


def _pandoc(file: str, sha256: str, member: str) -> Archive:
    url = f"https://github.com/jgm/pandoc/releases/download/{PANDOC_VERSION}/{file}"
    return Archive("Pandoc", PANDOC_VERSION, file, url, sha256, PurePosixPath(member))


# Each platform's archive from the Pandoc release, with its SHA-256 checksum.
PANDOC_ARCHIVES: dict[Platform, Archive] = {
    LINUX: _pandoc(
        f"pandoc-{PANDOC_VERSION}-linux-amd64.tar.gz",
        "b1b952cf00581713d9141f571b1855bc40fc766061ea97e51bba6f48efa0ddac",
        f"pandoc-{PANDOC_VERSION}/bin/pandoc",
    ),
    MACOS: _pandoc(
        f"pandoc-{PANDOC_VERSION}-arm64-macOS.zip",
        "71b87dae3a842e217588afcc2a263562eed7e97c262b15793721d7a687f17903",
        f"pandoc-{PANDOC_VERSION}-arm64/bin/pandoc",
    ),
    WINDOWS: _pandoc(
        f"pandoc-{PANDOC_VERSION}-windows-x86_64.zip",
        "e2a4ef90759932b574f4e4afcf624b7f8b9b14cbba8744e86266a9096d351247",
        f"pandoc-{PANDOC_VERSION}/pandoc.exe",
    ),
}
PANDOC = PANDOC_ARCHIVES[host_platform()]
NO_RENDER_HINT = (
    "or run `md-doc-converter setup --no-render` to install only Pandoc, for conversion"
)


class SetupError(Exception):
    """The toolchain could not be installed."""


def supported_platform() -> bool:
    return current_platform() is not None


def install_packages(tools: Toolchain, npm: str, *, force: bool) -> bool:
    """Install the bundled npm lockfile and the browser that it pins; return whether anything
    was installed.

    Unless *force* is set, what passes doctor's checks stays: a browser that is missing, as
    when its folder was deleted, is installed alone, and a missing package reinstalls the
    lockfile.
    """
    environment = {**os.environ, "PUPPETEER_CACHE_DIR": str(tools.puppeteer_cache)}
    if not force and check_packages(tools).status == "ok":
        print(f"npm packages: up to date in {tools.node_modules}")
        if check_browser(tools).status == "ok":
            return False
        install_browser(tools, environment, force=force)
        return True
    try:
        tools.node_dir.mkdir(parents=True, exist_ok=True)
        tools.stamp.unlink(missing_ok=True)
        for name in MANIFESTS:
            shutil.copyfile(MANIFEST_DIR / name, tools.node_dir / name)
    except OSError as error:
        raise SetupError(f"cannot write to {tools.node_dir}: {error}") from error
    print(f"npm packages: installing into {tools.node_modules}", flush=True)
    # No package needs its install scripts; Puppeteer's would download browsers that
    # rendering does not use. Nor are the optional packages used: ZenUML's canvas, for one,
    # draws in Node.js, while Mermaid draws in the browser. The tidy-tree layout, optional for
    # mermaid-cli, is a direct dependency, so it is installed.
    command = [npm, "ci", "--ignore-scripts", "--omit=optional", "--no-audit", "--no-fund"]
    try:
        subprocess.run(command, cwd=tools.node_dir, env=environment, check=True)
    except (OSError, subprocess.CalledProcessError) as error:
        raise SetupError(f"npm ci failed: {error}") from error
    install_browser(tools, environment, force=force)
    try:
        write_stamp(tools)
    except OSError as error:
        raise SetupError(f"cannot write to {tools.node_dir}: {error}") from error
    return True


def _keep_builds(tools: Toolchain, browsers: list[Path]) -> None:
    """Remove all that Puppeteer's cache holds but the builds of *browsers*."""
    kept = {browser.parents[1] for browser in browsers}
    kept |= {build.parent for build in kept}
    for path in [*tools.puppeteer_cache.glob("*"), *tools.puppeteer_cache.glob(f"{BROWSER}/*")]:
        if path in kept:
            continue
        if path.is_dir():
            shutil.rmtree(path, ignore_errors=True)
        else:
            path.unlink(missing_ok=True)


def install_browser(tools: Toolchain, environment: dict[str, str], *, force: bool) -> None:
    """Install the chrome-headless-shell build that the installed Puppeteer pins.

    Mermaid and the PDF printer share it. Unless *force* is set, Puppeteer downloads nothing
    when it finds that build, and an earlier one stays until the new one is installed.
    """
    earlier = [] if force else tools.browser_builds()
    _keep_builds(tools, earlier)
    print(f"browser: installing {BROWSER} into {tools.puppeteer_cache}", flush=True)
    script = tools.node_script("puppeteer", "puppeteer")
    if script is None:
        raise SetupError(
            f"browser install failed: npm installed no Puppeteer in {tools.node_modules}"
        )
    try:
        command = [executables.resolve("node"), str(script), "browsers", "install", BROWSER]
        # Without this setting, Node.js ignores HTTPS_PROXY, which npm uses.
        proxied = {"NODE_USE_ENV_PROXY": "1", **environment}
        subprocess.run(command, cwd=tools.node_dir, env=proxied, check=True)
    except (OSError, subprocess.CalledProcessError) as error:
        raise SetupError(f"browser install failed: {error}") from error
    if installed := [browser for browser in tools.browser_builds() if browser not in earlier]:
        _keep_builds(tools, installed)
    if check_browser(tools).status != "ok":
        raise SetupError(
            f"Puppeteer did not install {BROWSER} into {tools.puppeteer_cache}; check that "
            "PUPPETEER_SKIP_DOWNLOAD is not set"
        )


def _copy(source: IO[bytes], destination: Path, folder: Path) -> None:
    """Copy *source* into the new file *destination*, in the toolchain's *folder*.

    An error in reading *source* raises as it is, once *destination* is closed. One in writing
    *destination*, such as a full disk, raises SetupError, which names *folder*: both are
    OSErrors, and the callers report an OSError as one in reading.
    """
    unread: Exception | None = None
    try:
        # Closing writes what is buffered, so its errors are the writing's too.
        with destination.open("wb") as output:
            while True:
                try:
                    block = source.read(1 << 20)
                except Exception as error:  # noqa: BLE001 - raised once the file is closed
                    unread = error
                    break
                if not block:
                    break
                output.write(block)
    except OSError as error:
        raise SetupError(f"cannot write to {folder}: {error}") from error
    if unread is not None:
        raise unread


def _download(archive: Archive, destination: Path, folder: Path) -> None:
    request = urllib.request.Request(archive.url, headers={"User-Agent": "md-doc-converter-setup"})
    try:
        with urllib.request.urlopen(request, timeout=DOWNLOAD_TIMEOUT) as response:
            _copy(response, destination, folder)
    except (OSError, http.client.HTTPException) as error:
        # OSError includes URLError and timeouts; HTTPException, an answer that is not valid HTTP
        # or that stops before its last chunk.
        raise SetupError(
            f"cannot download {archive.url}: {error}. Download {archive.file} another way, put "
            "it in a folder and run `md-doc-converter setup --downloads FOLDER`"
        ) from error


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def _extract_executable(archive: Archive, bundle: Path, destination: Path, folder: Path) -> None:
    """Copy only the expected executable out of the archive, whatever else it contains."""
    try:
        if archive.file.endswith(".zip"):
            with zipfile.ZipFile(bundle) as files:
                for info in files.infolist():
                    # A zip file can keep a Unix mode, which tells a link from a file.
                    link = stat.S_ISLNK(info.external_attr >> 16)
                    if info.is_dir() or link or PurePosixPath(info.filename) != archive.member:
                        continue
                    with files.open(info) as stream:
                        _copy(stream, destination, folder)
                    return
        else:
            with tarfile.open(bundle, "r:gz") as files:
                for member in files.getmembers():
                    if member.isfile() and PurePosixPath(member.name) == archive.member:
                        stream = files.extractfile(member)
                        if stream is None:
                            break
                        with stream:
                            _copy(stream, destination, folder)
                        return
    except (OSError, tarfile.TarError, zipfile.BadZipFile) as error:
        raise SetupError(f"cannot read {bundle}: {error}") from error
    raise SetupError(f"{archive.file} does not contain {archive.member}")


def install_executable(
    tools: Toolchain, archive: Archive, *, force: bool, downloads: Path | None = None
) -> bool:
    """Install the checksum-pinned executable of *archive*; return whether it was installed."""
    target = tools.bin_dir / archive.executable
    label = archive.name.lower()
    if installed_version(target) == archive.version and not force:
        print(f"{label}: up to date at {target}")
        return False
    local = downloads / archive.file if downloads is not None else None
    try:
        tools.bin_dir.mkdir(parents=True, exist_ok=True)
        temporary = tempfile.TemporaryDirectory(prefix=f".{archive.executable}-", dir=tools.bin_dir)
    except OSError as error:
        raise SetupError(f"cannot write to {tools.bin_dir}: {error}") from error
    with temporary as work:
        bundle = Path(work) / archive.file
        if local is not None and local.is_file():
            print(f"{label}: using {local}")
            try:
                with local.open("rb") as source:
                    _copy(source, bundle, tools.bin_dir)
            except OSError as error:
                raise SetupError(f"cannot read {local}: {error}") from error
        else:
            print(f"{label}: downloading {archive.url}")
            _download(archive, bundle, tools.bin_dir)
        digest = _sha256(bundle)
        if digest != archive.sha256:
            raise SetupError(f"{archive.file} has SHA-256 {digest}, expected {archive.sha256}")
        staged = Path(work) / archive.executable
        _extract_executable(archive, bundle, staged, tools.bin_dir)
        staged.chmod(0o755)
        try:
            staged.replace(target)
        except OSError as error:
            # Windows cannot replace a program that is running.
            raise SetupError(
                f"cannot replace {target}: {error}. Close the programs that run it and try again"
            ) from error
    if installed_version(target) != archive.version:
        raise SetupError(f"the installed {target} does not report version {archive.version}")
    print(f"{label}: installed {archive.version} at {target}")
    return True


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="md-doc-converter setup",
        description=(
            "Install the pinned toolchain: Pandoc, and for rendering, Mermaid, KaTeX and "
            "Puppeteer from npm with the headless browser they share. Rendering needs Node.js "
            f"{NODE_REQUIRED} or newer, with npm. The toolchain goes into MD_DOC_CONVERTER_HOME, "
            "by default $XDG_DATA_HOME/md-doc-converter or ~/.local/share/md-doc-converter, and "
            "on Windows %LOCALAPPDATA%\\md-doc-converter."
        ),
    )
    parser.add_argument(
        "--force", action="store_true", help="Reinstall even when the toolchain is up to date"
    )
    parser.add_argument(
        "--no-render",
        action="store_true",
        help="Install only Pandoc, for Word conversion without Node.js",
    )
    parser.add_argument(
        "--downloads",
        type=Path,
        metavar="DIR",
        help=(
            f"Use the pinned Pandoc archive, {PANDOC.file}, from DIR when present instead "
            "of downloading it; its checksum is still verified"
        ),
    )
    arguments = parser.parse_args(argv)
    tools = toolchain()
    render = not arguments.no_render
    try:
        if not supported_platform():
            raise SetupError(
                f"setup requires {SUPPORTED_PLATFORMS}, not {sys.platform} {platform.machine()}"
            )
        downloads = arguments.downloads
        if downloads is not None and not downloads.is_dir():
            raise SetupError(f"--downloads must be a folder: {downloads}")
        npm = None
        if render:
            node = check_node()
            if node.status != "ok":
                raise SetupError(f"node: {node.detail}. {node.fix}, {NO_RENDER_HINT}.")
            npm = executables.which("npm")
            if npm is None:
                raise SetupError(f"npm was not found on PATH. {NODE_FIX}, {NO_RENDER_HINT}.")
        print(f"Toolchain: {tools.root}")
        install_executable(tools, PANDOC, force=arguments.force, downloads=downloads)
        if npm is not None:
            install_packages(tools, npm, force=arguments.force)
    except SetupError as error:
        print(f"md-doc-converter setup: {error}", file=sys.stderr)
        return 1
    if render:
        print("Done. Run `md-doc-converter doctor` to check every prerequisite.")
    else:
        print(
            "Done: Pandoc is installed for conversion; run `md-doc-converter doctor --no-render` "
            "to check it. Rendering needs a full `setup`."
        )
    return 0
