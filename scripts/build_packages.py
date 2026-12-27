#!/usr/bin/env python3
"""
Builds the .ankiaddon packages of Sheets2Anki.

  python scripts/build_packages.py             asks which package to build
  python scripts/build_packages.py ankiweb     to upload to AnkiWeb
  python scripts/build_packages.py standalone  to install from a file
  python scripts/build_packages.py both

A package contains the files that are named here and nothing else. So caches, logs, and
the settings of the developer with their API keys (meta.json) can never end up in it.
"""

import argparse
import json
import sys
import time
import tomllib
import zipfile
from pathlib import Path
from typing import Any

from validate_packages import ROOT_FILES
from validate_packages import validate_package

ROOT = Path(__file__).resolve().parent.parent
PACKAGES = {
    "ankiweb": "sheets2anki.ankiaddon",
    "standalone": "sheets2anki-standalone.ankiaddon",
}
_MODE_FILE = "src/templates_and_definitions.py"
_MODE = "\nIS_DEVELOPMENT_MODE = {}\n"


class BuildError(Exception):
    """A package cannot be built, for a reason the developer can correct."""


def read_version(root: Path = ROOT) -> str:
    """Returns the version of the add-on, which two files have to agree on."""
    manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
    project = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    version, other = manifest["version"], project["project"]["version"]
    if version != other:
        raise BuildError(
            f"The versions differ: manifest.json has {version}, pyproject.toml {other}."
        )
    return str(version)


def _manifest(kind: str, root: Path) -> str:
    """
    Returns the manifest for a kind of package.

    AnkiWeb itself supplies the rest of what Anki needs. Without it, the manifest has to
    be complete, and tell when the package was built.
    """
    source: dict[str, Any] = json.loads(
        (root / "manifest.json").read_text(encoding="utf-8")
    )
    # Anki shows this version in its debug information, but does not know "version".
    manifest = {
        "package": source["package"],
        "name": source["name"],
        "human_version": read_version(root),
    }
    if kind == "standalone":
        manifest = {**source, **manifest, "mod": int(time.time())}
    return json.dumps(manifest, indent=4, ensure_ascii=False) + "\n"


def _turn_off_development_mode(source: str) -> str:
    if source.count(_MODE.format(True)) != 1:
        raise BuildError(f"{_MODE_FILE} does not set IS_DEVELOPMENT_MODE = True.")
    return source.replace(_MODE.format(True), _MODE.format(False))


def _contents(kind: str, root: Path) -> dict[str, str]:
    """Returns the files of a package by the name they have in it."""
    files = {
        path.relative_to(root).as_posix(): path
        for path in [
            *(root / name for name in ROOT_FILES),
            *sorted((root / "src").rglob("*.py")),
        ]
    }
    try:
        contents = {
            name: path.read_text(encoding="utf-8") for name, path in files.items()
        }
    except (OSError, UnicodeDecodeError) as e:
        raise BuildError(f"A file cannot be read: {e}") from e
    contents["manifest.json"] = _manifest(kind, root)
    contents[_MODE_FILE] = _turn_off_development_mode(contents[_MODE_FILE])
    return contents


def build(kind: str, output: Path, root: Path = ROOT) -> Path:
    """
    Builds a package and checks it.

    Args:
        kind: One of ``PACKAGES``.
        output: Folder for the package.
        root: Folder of the add-on.

    Raises:
        BuildError: The package was not built.
    """
    contents = _contents(kind, root)
    output.mkdir(parents=True, exist_ok=True)
    path = output / PACKAGES[kind]
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as package:
        for name, text in contents.items():
            package.writestr(name, text)
    if problems := validate_package(path):
        path.unlink()
        raise BuildError("\n".join(["The package has problems:", *problems]))
    return path


def _ask() -> str:
    """Lets the developer choose a package."""
    choices = [*PACKAGES, "both"]
    print("Which package?")
    print("  1. AnkiWeb (to upload to AnkiWeb)")
    print("  2. Standalone (to install from a file)")
    print("  3. Both")
    answer = input("Enter your choice (1/2/3): ").strip()
    if answer not in ("1", "2", "3"):
        raise BuildError(f"There is no choice '{answer}'.")
    return choices[int(answer) - 1]


def main(arguments: list[str] | None = None) -> int:
    """Builds the packages the arguments ask for, and returns the exit code."""
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("package", nargs="?", choices=[*PACKAGES, "both"])
    parser.add_argument("--output", type=Path, default=ROOT / "build")
    parser.add_argument("--tag", help="release tag that has to match the version")
    options = parser.parse_args(arguments)
    try:
        version = read_version()
        if options.tag and options.tag.removeprefix("v") != version:
            raise BuildError(f"Tag {options.tag} does not match version {version}.")
        choice = options.package or _ask()
        for kind in PACKAGES if choice == "both" else [choice]:
            path = build(kind, options.output)
            size = path.stat().st_size / 1024
            print(f"Built {path} (version {version}, {size:.0f} KB)")
    except BuildError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 1
    if choice != "standalone":
        print("Upload the AnkiWeb package at https://ankiweb.net/shared/addons/")
    return 0


if __name__ == "__main__":
    sys.exit(main())
