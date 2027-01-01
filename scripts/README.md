# Scripts

Tools for developers. They only need Python 3.13, no other packages.

| Script | Purpose |
| :--- | :--- |
| `build_packages.py` | Builds the `.ankiaddon` packages. |
| `create_ankiweb_package.py` | Shortcut for `build_packages.py ankiweb`. |
| `create_standalone_package.py` | Shortcut for `build_packages.py standalone`. |
| `validate_packages.py` | Checks existing packages. |
| `check_loc.py` | Fails if a source file has more lines than allowed. |

> **📸 Image processing is a feature inside Anki, not a script here.** It uses a Google Apps
> Script that the add-on copies to the clipboard. See
> [`IMAGE_PROCESSOR_README.md`](IMAGE_PROCESSOR_README.md).

## Building packages

```bash
python scripts/build_packages.py             # asks which package to build
python scripts/build_packages.py ankiweb     # build/sheets2anki.ankiaddon
python scripts/build_packages.py standalone  # build/sheets2anki-standalone.ankiaddon
python scripts/build_packages.py both
```

- `--output FOLDER` writes the packages somewhere else than to `build/`.
- `--tag vX.Y.Z` fails if the version of the add-on is another one. The CI uses it for
  releases.

The **AnkiWeb** package is for the upload at
[ankiweb.net](https://ankiweb.net/shared/addons/), and the **standalone** package for
`Tools → Add-ons → Install from file…`. They only differ in their manifest: AnkiWeb itself
supplies what Anki needs to know, so its package contains only the name and the version. The
manifest of the standalone package also names the code of the other one, `271833721`, in
`conflicts`. So Anki turns one of them off when the other one is installed.

Both contain `__init__.py`, `manifest.json`, `config.json`, `README.md`, `LICENSE`, and the
`.py` files in `src/`, and nothing else. So caches, logs and the settings of the developer
with their API keys (`meta.json`) can never end up in a package. If the add-on needs another
file, add it to `ROOT_FILES` in `validate_packages.py`.

In the packaged copy, `IS_DEVELOPMENT_MODE` is `False`. In the repository it stays `True`.

Every package is checked right after it was built. The exit code is 1 if something is wrong.

## Checking packages

```bash
python scripts/validate_packages.py build/sheets2anki.ankiaddon
```

This finds everything that makes Anki or AnkiWeb refuse a package (such as a parent folder,
`__pycache__`, or an incomplete manifest), and files that must not be given to others.

## Checking the length of files

```bash
python scripts/check_loc.py
```

The limit is `max-file-lines` in the section `[tool.sheets2anki]` of `pyproject.toml`.

## Releasing a version

1. Enter the new version in `manifest.json` and `pyproject.toml`, and run `uv lock`.
2. In `docs/CHANGELOG.md`, turn "Unreleased" into the new version.
3. Merge this into `main`.
4. Start "CI" and "Newest Anki" by hand (`Actions → … → Run workflow`). Only then do the
   tests run on macOS and with the newest Anki, too.
5. Publish a release on GitHub with the tag `vX.Y.Z`. The CI runs all checks again, compares
   the tag with the version, and attaches both packages to the release.
6. Upload `sheets2anki.ankiaddon` from the release to AnkiWeb. The range of Anki versions is
   entered there, too: the package itself does not contain it.
