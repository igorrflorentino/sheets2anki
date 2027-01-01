# Sheets2Anki — Test Suite

The tests run the add-on with the **real Anki libraries**: `uv sync --extra dev` installs
`aqt`, which contains Anki's backend, its scripts for the cards, and Qt. Notes are created
in a real collection, dialogs are real Qt dialogs, and the JavaScript of the cards runs in
the web engine that Anki uses. No display is needed, and no Anki has to be running.

## Running the tests

These commands need the environment that `uv sync --extra dev` creates in `.venv`: activate it
(`source .venv/bin/activate`, on Windows `.venv\Scripts\activate`), or put `uv run` before
them.

```bash
python tests/run_tests.py                  # all tests
python tests/run_tests.py --unit           # only @pytest.mark.unit
python tests/run_tests.py --integration    # only @pytest.mark.integration
python tests/run_tests.py --fast           # without the tests in the web engine
python tests/run_tests.py --file sync      # only tests/test_sync.py
python tests/run_tests.py --function empty # only tests with "empty" in their name
python tests/run_tests.py --coverage       # coverage report → htmlcov/
python tests/run_tests.py --info           # what each test file is about
```

The options can be combined. `python -m pytest` with its own options works, too:

```bash
python -m pytest tests/test_core_logic.py::TestUrls
python -m pytest -x       # stop at the first failure
python -m pytest -l       # show local variables
python -m pytest --pdb    # start the debugger at a failure
```

On Linux, Qt needs a few system libraries. The job "Tests and coverage" in
[`.github/workflows/ci.yml`](../.github/workflows/ci.yml) lists them. The CI also runs the
tests on Windows, and on macOS if you start it by hand.

### With the newest Anki

The tests use the version of Anki that `uv.lock` names, so that they give the same results
everywhere. To run them with the newest one, and the version of Qt that belongs to it:

```bash
uv pip install --upgrade "aqt[qt]"           # or a certain version: "aqt[qt]==25.9.2"
uv run --no-sync python tests/run_tests.py
uv sync --extra dev                          # back to the version in uv.lock
```

[`newest-anki.yml`](../.github/workflows/newest-anki.yml) does that once a month, and opens an
issue if the tests fail. GitHub turns it off if nothing happens in the repository for 60 days.
Then turn it on again: `Actions → Newest Anki → Enable workflow`. With `Run workflow`, you can
start it at any time.

## Coverage

The tests have to cover at least **95 %** of `src/` and `scripts/`, including both ways out
of every condition (branch coverage). `--coverage` fails below that if all tests run, and so
does the CI. The limit is `fail_under` in `pyproject.toml`, `[tool.coverage.report]`.

## What is replaced

`conftest.py` only replaces what would leave the test process. These fixtures are active in
every test:

| Fixture | Replaces |
| :--- | :--- |
| `mw` | Anki's main window. Its methods have the signatures of the real ones. |
| `web` | The network. It serves the spreadsheets a test defines, and refuses the rest. |
| `dialogs` | The user. It answers modal dialogs, and remembers what they said. |
| `addon_dir` | The folder of the add-on: `meta.json` and the logs go to a temporary one. |
| `no_waiting` | The time windows need until they are painted. |

These have to be asked for:

| Fixture | Provides |
| :--- | :--- |
| `col` | A real, empty collection, open in the main window. |
| `connect` | A connected spreadsheet: `deck = connect()`, then `deck.sync([...])` and `deck.notes()`. |
| `students` | Enables students: `students("Ana", "Bia")`. |
| `folder` | An empty folder for backups. |
| `add_basic` | Adds a note that belongs to the user, not to the add-on. |
| `study` | Gives a card a review history. |
| `card_page` | Shows cards in the web engine, on a computer or a phone, with or without a connection. |
| `click` | Clicks a button of a dialog: `click(dialog, "Save")`. |
| `wait_until` | Lets Qt work until something is true. |
| `read_only` | Makes it impossible to write `meta.json`. |
| `damage_settings` | Damages `meta.json` beyond repair: `damage_settings()`. |
| `js_hook` | Anki's hook for messages from the cards. |
| `addon_manager` | Anki's own manager of add-ons, with an empty folder. |

## Markers

`@pytest.mark.unit`, `@pytest.mark.integration` and `@pytest.mark.slow` are declared in
`pyproject.toml`; unknown markers are errors. Tests that use `card_page` are marked as slow
automatically.

## Writing tests

Import from `src`, which `conftest.py` registers as a package:

```python
import pytest

pytestmark = pytest.mark.integration


def test_a_removed_row_removes_its_note(connect):
    deck = connect()
    deck.sync(["1", "question", "answer"], ["2", "question", "answer"])

    stats = deck.sync(["1", "question", "answer"])

    assert stats.deleted == 1
    assert set(deck.notes()) == {"[MISSING_STUDENT]_1"}
```

- Test what the user or the collection sees, not how the code gets there. A test that
  repeats the code it is about, or that only checks a replacement, finds nothing.
- When you correct an error, first write the test that fails because of it.
- Add a new dialog to `DIALOGS` in `test_ui_instantiate_smoke.py`, and its main button to
  `MAIN_BUTTONS` in `test_keyboard.py`. Then the tests that are the same for all windows
  check it, too.
- Do not compare the sizes of texts with fixed numbers: they depend on the fonts of the
  computer, and the CI has others than you.
- Do not depend on the system. On Windows, paths, line endings and the texts of errors are
  others, and a file that is open cannot be deleted.
- The vendored code in `libs/` is not tested.
