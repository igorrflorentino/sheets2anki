#!/usr/bin/env python3
"""
Fails if a source file has too many lines: python scripts/check_loc.py

The limit is "max-file-lines" in the section [tool.sheets2anki] of pyproject.toml. A file
that reaches it does too many things, and should be split into several modules.
"""

import os
import sys
import tomllib
from collections.abc import Iterator
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
_SUFFIXES = (".py", ".js", ".css", ".html")
# Folders with third-party or generated files. Hidden folders are left out, too.
_OTHER_FOLDERS = {"libs", "build", "dist", "htmlcov", "venv"}  # in the root folder
_OTHER_FOLDERS_ANYWHERE = {"node_modules"}


def _source_files(root: Path) -> Iterator[Path]:
    left_out = _OTHER_FOLDERS | _OTHER_FOLDERS_ANYWHERE
    for folder, subfolders, files in os.walk(root):
        subfolders[:] = [
            name
            for name in subfolders
            if name not in left_out and not name.startswith(".")
        ]
        left_out = _OTHER_FOLDERS_ANYWHERE
        yield from (Path(folder, name) for name in files if name.endswith(_SUFFIXES))


def _count_lines(path: Path) -> int:
    with path.open("rb") as file:
        return sum(1 for _ in file)


def main(root: Path = ROOT) -> int:
    """Checks the source files of the add-on and returns the exit code."""
    project = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    limit = project["tool"]["sheets2anki"]["max-file-lines"]
    lengths = {path: _count_lines(path) for path in _source_files(root)}
    too_long = [path for path, length in lengths.items() if length > limit]
    for path in sorted(too_long):
        print(f"{path.relative_to(root)}: {lengths[path]} lines, {limit} are allowed")
    if too_long:
        return 1
    print(
        f"{len(lengths)} files checked, the longest has {max(lengths.values())} lines"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
