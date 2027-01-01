#!/usr/bin/env python3
"""
Checks .ankiaddon packages: python scripts/validate_packages.py <file>...

Finds everything that makes Anki or AnkiWeb refuse a package, and files that must not be
given to others. The exit code is 1 if there is a problem.
"""

import json
import sys
import zipfile
from pathlib import Path
from typing import Any

# The only files outside of src/
ROOT_FILES = ("__init__.py", "manifest.json", "config.json", "README.md", "LICENSE")

# Anki refuses a manifest in which one of these has another type.
_MANIFEST_TYPES: dict[str, type | tuple[type, ...]] = {
    "package": str,
    "name": str,
    "human_version": str,
    "homepage": str,
    "conflicts": list,
    "mod": (int, float),
    "min_point_version": (int, float),
    "max_point_version": (int, float),
}
_REQUIRED_FIELDS = ("package", "name", "human_version")


def _check_names(names: list[str]) -> list[str]:
    """Checks which files there are."""
    problems = [f"Missing: {name}" for name in ROOT_FILES if name not in names]
    problems += [f"More than once: {n}" for n in sorted({*names}) if names.count(n) > 1]
    for name in names:
        is_source = name.startswith("src/") and name.endswith(".py")
        if name not in ROOT_FILES and (not is_source or ".." in name.split("/")):
            problems.append(f"Does not belong in a package: {name}")
    return problems


def _check_manifest(data: bytes) -> list[str]:
    """Checks the manifest the way Anki does when it installs a package."""
    try:
        manifest: Any = json.loads(data)
    except ValueError as e:
        return [f"manifest.json: {e}"]
    if not isinstance(manifest, dict):
        return ["manifest.json: not a JSON object"]
    problems = [
        f"manifest.json: '{field}' is missing or empty"
        for field in _REQUIRED_FIELDS
        if not manifest.get(field)
    ]
    problems += [
        f"manifest.json: '{field}' has the wrong type"
        for field, kind in _MANIFEST_TYPES.items()
        if field in manifest and not isinstance(manifest[field], kind)
    ]
    conflicts = manifest.get("conflicts")
    if isinstance(conflicts, list) and {type(name) for name in conflicts} - {str}:
        problems.append("manifest.json: 'conflicts' has something else than texts")
    return problems


def _check_source(name: str, data: bytes) -> list[str]:
    """Checks a Python file."""
    try:
        compile(data, name, "exec")
    except (SyntaxError, ValueError) as e:
        return [f"{name}: {e}"]
    if b"\nIS_DEVELOPMENT_MODE = True" in data:
        return [f"{name}: development mode is on"]
    return []


def validate_package(path: Path) -> list[str]:
    """Returns the problems of a package. There are none if it is ready to be used."""
    try:
        with zipfile.ZipFile(path) as package:
            if damaged := package.testzip():
                return [f"Damaged: {damaged}"]
            names = package.namelist()
            problems = _check_names(names)
            if "manifest.json" in names:
                problems += _check_manifest(package.read("manifest.json"))
            for name in names:
                if name.endswith(".py"):
                    problems += _check_source(name, package.read(name))
            return problems
    except (OSError, zipfile.BadZipFile) as e:
        return [f"Cannot be opened: {e}"]


def main(paths: list[str]) -> int:
    """Checks the given packages and returns the exit code."""
    if not paths:
        print(__doc__)
        return 2
    exit_code = 0
    for path in paths:
        problems = validate_package(Path(path))
        print(f"{path}: {'has problems' if problems else 'OK'}")
        for problem in problems:
            print(f"  - {problem}")
            exit_code = 1
    return exit_code


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
