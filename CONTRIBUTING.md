# Contributing to Sheets2Anki

Thanks for your interest in improving Sheets2Anki. This guide covers the development
setup, the checks a pull request has to pass, and where to find deeper documentation.

## Project layout

This repository *is* the Anki add-on directory — Anki loads `__init__.py` from the
root. There is no server and no `main()`; all code runs inside Anki's Python/Qt6 process.

- `__init__.py` — entry point for Anki. It only starts `src/menu.py`.
- `src/` — all add-on logic (sync, data processing, dialogs, config, AI, …).
- `libs/` — **vendored** third-party code, which nothing uses any more. Never edit or lint it.
- `tests/` — the pytest suite, which runs with the real Anki libraries.
- `scripts/` — build/packaging tooling for `.ankiaddon` files, and the check of file lengths.
- `docs/` — changelog and the long-form developer guide.

## Documentation map

| Document | Audience |
| :--- | :--- |
| [`README.md`](README.md) | End users — install and usage. |
| [`CLAUDE.md`](CLAUDE.md) | Architecture & conventions reference (concise; also used by AI tooling). |
| [`docs/README.md`](docs/README.md) | Long-form developer guide. |
| [`docs/CHANGELOG.md`](docs/CHANGELOG.md) | Release history. |
| [`tests/README.md`](tests/README.md) | Running and writing tests. |
| [`scripts/README.md`](scripts/README.md) | Building packages & releasing versions. |

## Development setup

Tooling is managed with [uv](https://docs.astral.sh/uv/) (Python 3.13 is pinned in
`.python-version`):

```bash
uv sync --extra dev          # or: pip install -e ".[dev]"
source .venv/bin/activate    # Windows: .venv\Scripts\activate
```

This also installs Anki's libraries and Qt, which the tests and the type checker need. They
do not interfere with an Anki that is already installed. All commands below need this
environment. Instead of activating it, you can also put `uv run` before them.

[`docs/README.md`](docs/README.md#development-setup) explains how to run the add-on from the
repository inside Anki.

## Checks

The CI ([`.github/workflows/ci.yml`](.github/workflows/ci.yml)) runs these checks for every
pull request, every merge into `main`, and every release. **All of them have to pass.**

| Check | Command | Limit |
| :--- | :--- | :--- |
| Tests | `python tests/run_tests.py` | none may fail |
| Test coverage | `python tests/run_tests.py --coverage` | at least 95 % of `src/` and `scripts/` |
| Errors and style | `ruff check .` | — |
| Cyclomatic complexity | `ruff check .` (rule `C901`) | at most 10 per function |
| Format | `black --check .` (`black .` corrects it) | 88 characters per line |
| File length | `python scripts/check_loc.py` | at most 3000 lines per file |
| Types | `mypy` | — |
| Packages | `python scripts/build_packages.py both` | — |

The limits are set in `pyproject.toml`. If the code exceeds one of them, simplify the
function, split the file or write the missing tests, instead of raising the limit or
switching the check off for that place.

Optionally let git run the quick ones before each commit:

```bash
pre-commit install
```

## Pull requests

- Keep changes focused; describe the user-facing impact.
- A correction needs a test that fails without it. Tests must not depend on the fonts of
  your computer, since the CI has others: do not compare the sizes of texts with fixed
  numbers.
- Add what users notice to "Unreleased" in [`docs/CHANGELOG.md`](docs/CHANGELOG.md).
- Changes to the JavaScript of the cards have to work on computers and on phones — see the
  card-JS note in [`CLAUDE.md`](CLAUDE.md).
- `IS_DEVELOPMENT_MODE` stays `True` in the repository; the build script turns it off in the
  packages.
