"""A folder as the input of a command that converts each of its files, as
docs/excel-and-csv.md#folders describes."""

from pathlib import Path

from md_doc_converter import gitignore


def find(folder: Path, suffixes: tuple[str, ...], skip_ignored: bool) -> tuple[list[Path], bool]:
    """The files in *folder* and its subfolders whose names end in one of *suffixes*, in any case,
    sorted, and whether skipping what Git ignores, with *skip_ignored*, left out such a file or a
    folder. Links to folders are not followed, and the lock file that Office keeps beside an open
    document, such as ~$pins.xlsx, is no document."""
    found: list[Path] = []
    left_out = False
    for directory, folders, files in folder.walk():
        folders[:] = [name for name in folders if not name.startswith(".")]
        names = [
            name
            for name in files
            if not name.startswith((".", "~$")) and name.lower().endswith(suffixes)
        ]
        ignored = gitignore.git_ignored([*folders, *names], directory) if skip_ignored else set()
        left_out = left_out or bool(ignored)
        folders[:] = [name for name in folders if name not in ignored]
        found.extend(directory / name for name in names if name not in ignored)
    return sorted(found), left_out


def none_found(files: str, left_out: bool) -> str:
    """What to say when `find` finds no *files*, such as "CSV files"."""
    hint = " once Git-ignored files are skipped; --no-respect-gitignore includes them"
    return f"No {files} found{hint if left_out else ''}."


def naming(path: Path, error: Exception) -> str:
    """The message of *error*, which stopped the file *path* of a folder, with the path before it
    unless it names it."""
    message = str(error)
    return message if str(path) in message else f"{path}: {message}"


def output_folder(path: Path, source: Path, output: Path | None) -> Path:
    """The folder to write in for the file *path* of the input *source*: its own, or *output*,
    in which a folder input keeps its subfolders."""
    if output is None:
        return path.parent
    return output / path.parent.relative_to(source) if source.is_dir() else output
