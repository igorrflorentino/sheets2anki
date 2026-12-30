# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

Sheets2Anki is an **Anki add-on** (not a standalone app) that syncs flashcard decks from Google Sheets into Anki. The repository root *is* the add-on directory: Anki loads `__init__.py` from the root, which lets `src/menu.py` register a `Tools → Sheets2Anki` menu with keyboard shortcuts. There is no server and no main(); all code runs inside Anki's Python/Qt6 process.

## Commands

Tooling is managed with **uv** (`uv.lock`, Python 3.13 pinned in `.python-version`).

```bash
# Install dev/test deps. Activate .venv for the commands below, or put "uv run" before them.
uv sync --extra dev          # or: pip install -e ".[dev]"

# Run tests (with the real Anki libraries, which the dev deps contain — see Note below)
python tests/run_tests.py                  # all tests
python tests/run_tests.py --unit           # only @pytest.mark.unit
python tests/run_tests.py --fast           # skip @pytest.mark.slow (web engine)
python tests/run_tests.py --coverage       # coverage report → htmlcov/, fails below 95 %
python tests/run_tests.py --file core_logic --function test_duplicate_ids_detected
python -m pytest tests/test_core_logic.py::TestUrls

# Quality gates — the CI runs all of them
ruff check .                      # errors, style, cyclomatic complexity (at most 10)
black .                           # line-length 88 (the CI runs: black --check .)
python scripts/check_loc.py       # at most 3000 lines per file
mypy

# Build distributable .ankiaddon packages (interactive menu)
python scripts/build_packages.py
```

**Quality gates:** `.github/workflows/ci.yml` runs the tests with coverage, the checks above and the packaging for every pull request, merge into `main` and release. The limits live in `pyproject.toml`: `max-file-lines` (`[tool.sheets2anki]`), `max-complexity` (`[tool.ruff.lint.mccabe]`), `fail_under` (`[tool.coverage.report]`, for `src/` and `scripts/` with branches). When code exceeds one of them, split the file, simplify the function or write the tests — do not raise the limit or add an exception.

**Note (test config):** pytest config lives only in `pyproject.toml` `[tool.pytest.ini_options]` (the old `pytest.ini` was removed); no flags are needed. `tests/conftest.py` keeps pytest from importing the repo-root `__init__.py` (the Anki entry point, which does `from .src...`), registers `src` as a package, and provides the fixtures. Anki is **not** mocked: tests use a real collection, real Qt dialogs (offscreen) and the real web engine. Only the main window, the network and the user's replies to dialogs are replaced. See `tests/README.md`. A bug fix needs a test that fails without it.

## Architecture

### Layers
- **`__init__.py`** (root) — Anki integration entry point; only calls `src/menu.py`, which builds the menu, binds shortcuts (Ctrl+Shift+R/S/K/G/O/W/E/H/M/B/L), and registers the `webview_did_receive_js_message` hook. `src/ai_requests.py` handles AI button clicks (`pycmd` messages `sheets2anki_ai_help/ask/checker:`). Ctrl+Shift+A/D/I/N/P/Z belong to Anki and C/T/V/X to its editor: if two actions share a shortcut, neither works.
- **`src/`** — all add-on logic. UI dialogs/screens live under **`src/ui/`**; foundational shared modules (`compat`, `styled_messages`, `config_manager`, `templates_and_definitions`, …) and the sync/data engine stay at the `src/` root. Modules in `src/ui/` import siblings one level up (`from ..compat import ...`).
- **Facade-split modules**: several large modules were decomposed but keep a back-compat **facade** (re-export) so `from .<module> import X` still resolves: `utils.py` → `debug.py` / `deck_options.py` / `decks.py` / `naming.py` / `sheet_url.py`; `data_processor.py` → `sheet_url.py` / `remote_deck.py` / `cloze.py` / `note_sync.py`; `sync.py` → `sync_report.py` (summary HTML); `config_manager.py` → `ai_prompts.py`; `templates_and_definitions.py` → `card_assets.py`. New code imports from the module that has the definition. `docs/README.md` has a map of all modules.
- **`libs/`** — **vendored** third-party deps (`beautifulsoup4` + `soupsieve`, `chardet`, `org_to_anki` — which itself bundles `pygments` under `org_to_anki/libs/`). Nothing uses them any more: they are neither added to `sys.path` nor packaged. **Never edit or lint these**; they're excluded from ruff/black/coverage.

### `src/compat.py` is the Qt/Anki gateway
Qt6-only (all Qt5 compat was removed in v3.0.0). **All Qt and Anki UI imports must go through `compat.py`**, not directly from `aqt`/`aqt.qt`. It re-exports widgets and defines Qt6 enum constants (e.g. `AlignCenter`, `DialogAccepted`, `MessageBox_Yes`) plus helpers (`StyledMessageBox` lives in `styled_messages.py`). When you need a new Qt symbol, add it to `compat.py`.

### Dual-context import pattern (important when editing `src/`)
Source modules are imported two ways: as a package inside Anki (relative imports) and by the test suite (which registers `src` as a package via `tests/conftest.py` and imports `from src.x import ...`). Some modules (`ankiweb_sync`, `backup_system`, `config_manager`, `deck_options`, `styled_messages`, `sync_report`) also have a fallback for direct imports:
```python
try:
    from .debug import add_debug_message
except ImportError:  # pragma: no cover - direct import
    from debug import add_debug_message
```
Preserve this pattern.

### Configuration: `config.json` vs `meta.json`
- `config.json` (committed) — default settings only.
- `meta.json` (gitignored, auto-created by Anki in the add-on dir) — **the source of truth** for user settings + all connected remote decks. Managed entirely through `config_manager.py` (`get_meta()` / `save_meta()`). Never read/write these files directly elsewhere. `meta_store.py`, which only `config_manager.py` uses, writes atomically, keeps a copy in `user_files/meta.json.bak`, and refuses to replace a damaged file (`MetaStoreError`).
- Change only your own settings, on a freshly read `meta` (`update_settings()`, `update_deck_info()`): writing back an older copy undoes what other steps of a sync stored.
- `config.json` and `config_manager.DEFAULT_CONFIG` must be the same. Keys and passwords also belong in `SECRET_SETTINGS`, so that backups leave them out.

### Sync data flow
`deck_manager.syncDecksWithSelection()` → `sync.syncDecks()` orchestrates everything. Per deck:
1. A Google Sheets **edit URL** is converted to a TSV export URL (`.../export?format=tsv`) — see `convert_edit_url_to_tsv` / `get_spreadsheet_id_from_url` in `sheet_url.py`.
2. `remote_deck.getRemoteDeck()` downloads + `parse_tsv_data()` + `build_remote_deck_from_tsv()` → a `RemoteDeck`.
3. `note_sync.NoteSync` creates/updates/deletes Anki notes.

### Never lose the user's notes or review history
- Find decks, notes and note types **by id**, with the helpers in `anki_ops.py`. In Anki's search, `_` and `*` in names are wildcards (`Bio_1` also finds `Bio 1`), and `col.decks.get(id)` returns the *Default* deck for an unknown id.
- A sync only touches notes whose note type is registered for the deck in `meta.json` (`note_types.DeckNoteTypes`) and whose `ID` starts with the name of a student. It never touches other notes, whatever their deck or note type is called.
- `meta.json` belongs to one computer, and may get lost. The collection is the same on all that use AnkiWeb. So the note types of the add-on have **marks** that tell for which spreadsheet (a hash), tab, student and kind each was made (`note_type_marks.py`). A mark comes before everything that the settings, the names and the questions tell, and corrects the settings (`decks.apply_marks`). So never set one that is not certain: only when this version creates a note type, or once a sync found nothing but notes of the spreadsheet with it (`DeckNoteTypes.mark`). A mark that is not in a backup says nothing about the notes in it, so a restore removes it (`remove_later_marks`), and leaves a sign for the other computers (`flag_restored`).
- The link of the button "Share" has no `gid`, and leads to the first tab. That may be the one another link names. Only what is in both tells, so the window "Add Remote Deck" downloads them (`decks.tabs_in_doubt`): the same rows are the same tab, other rows get a deck of their own. But if the user has moved the tabs or the rows since then, the notes tell which of both they come from (`decks._led_elsewhere`, `decks._fits`): first those of the last synchronization, then all, because the user may have kept or moved many whose rows were gone long before (`decks._evidence`). If these come from both tabs, compare them with all notes: the right tab also has the rows of those that were kept. In a sync, the marks of the note types that the deck uses may name the tab that the link does not (`decks.choose_tab`): then that one is downloaded, as on the computer whose link names it, and a deletion needs the user's consent whenever it has changed. It is stored as `followed_gid`; the `sheet_gid` of a connected deck is what the user chose here, so a sync never writes there what the marks tell. This tab, not the link, also tells which note types belong to the deck (`note_types.register_marked`). A restore keeps the present link if the deck in the backup has gone on with another tab since then (`backup_settings.with_present_tabs`). If the link there names no tab, it may have led to another one than now, and the marks tell that, too (`tell_tabs_apart`). If its deck in the backup does not exist here, only the notes do: with almost no guid or question in common, the present deck stays, and the restored one next to it (`backup_decks._compare_with_backup`). Then the few questions that both have prove nothing, nor do the marks in the backup (`_Kept.separate`). Which of both decks is right, only the rows tell: a sync goes on with the one that has more of their questions (`decks._go_on_with_fitting_deck`), and sets the other one aside like a restored one (its notes are `foreign_notes`, and its note types lose their marks). Only notes that a restore has brought back count for that: the user may have moved some subdecks of the present deck, or copied rows from another tab. A backup from another computer always has decks with other ids. Any other note type that is marked with the other kind of link proves nothing (`Marks.in_doubt`): only the questions tell, and only if its notes are in the deck.
- Decks and note types that are neither registered nor marked are only taken over if their notes come from the spreadsheet (`RemoteDeck.is_source_of`): the right name is no proof. Notes made by hand tell nothing (`may_be_key`). Versions up to 3.0.3 lost track of note types, and used the same ones for two spreadsheets with one title. If several decks have the notes, one may be that of a copy of the spreadsheet (`decks._best_fitting`).
- What 3.0.3 registered is no proof either: it took all cards directly in a local deck for those of the spreadsheet, also if the user had moved them there from the deck of another one. Only notes where the add-on puts them, five levels below the local deck, tell whose a note type is. `decks.check_note_types` corrects that before a sync, before connecting or disconnecting, and in a restore. If 3.0.3 only connected a spreadsheet, but never synchronized it, its deck may be that of another one, so it is chosen again (`config_manager._deck_entries`). It has no note types then: a missing `last_sync` alone proves nothing.
- Notes that the user moved out of the deck are updated there, and never moved back or deleted. A note in the deck comes first; if most have one there, those elsewhere are another spreadsheet's. That is examined once per note type and stored as `unclear_notes` (`NoteSync._elsewhere`): judging it again in every sync gives up notes that were moved later. Only if a note type without unclear notes has lost its mark, it is examined again: a restore on some computer has brought back notes that may be another spreadsheet's (`DeckNoteTypes._is_still_examined`).
- In `meta.json`, `decks` has the connected tab of each spreadsheet, by spreadsheet id, and `disconnected_decks` all other tabs that were ever connected, by `config_manager.tab_key`. A deck belongs to one of them only (`link_local_deck`), or a sync deletes the notes of the other.
- The settings of all computers know a local deck by its id. So a restore must not replace the deck, but goes on with it (`backup_decks._decks_that_go_on`). If the id does not exist, the notes in the other decks tell which one it is (`decks._deck_with_notes_of`).
- A restore either succeeds or changes nothing. It keeps every card that is not in the backup, except those the add-on created since for the same spreadsheets, which the next sync creates again (`backup_decks._new_cards`). Copies in which the user changed any text or added a tag, cards of a card type that they added, those of students that the backup turns off, and those that the marks assign to a spreadsheet that the settings do not know (`Marks.of_unknown`) stay, too. If one card of a new note or of a copy stays, all of them do, because a sync only creates whole notes. A complete backup also has the cards that the user moved to other decks, but a restore only brings back those that are gone.
- Notes that stay may be in the backup, too. Anki's importer creates new cards for them while it merges note types, and then leaves out those in the package, with their history. So it must never see them: `backup_import.import_next_to` lets it take all notes in the package for new ones, and unites them with those that stayed. The missing cards of new card types are only created at the end (`generate_missing_cards`).
- A restore may bring back notes of a spreadsheet that 3.0.3 forgot, with the deck and the note types of another one, or bring back the deck of another one that has such notes now. Only their questions tell (`_find_foreign_notes`). They are stored as `foreign_notes`, a part of `unclear_notes`, and prove nothing about their deck or note type. If the other one has notes now, but none in the backup, it keeps its deck, and they get another (`_Kept.tabs`).
- What a restore learns from the settings may be wrong for the same reason. A deck that a spreadsheet only had before, or a note type that no sync examined, proves nothing (`_KnownTabs.of_card`). Cards that were created since the backup are only given up if it is certain whose they are, or if the backup has the same ones. Anki takes a note with the same guid for the same one, whatever it contains now: one that the backup has as another note gets a new guid first (`_Kept.notes`). If the settings in the backup do not know the spreadsheet of a note, a mark in the backup, most questions, or the same question and guid have to prove that it is the same note there (`_is_same`, `_same_in_backup`). Otherwise, both stay.
- What only a backup tells about a deck or a note type may be outdated, too: it may be another spreadsheet's since 3.0.3 forgot the first one. If all its notes are marked for others, or were created since the backup, it is not given back (`later_notes.LaterNotes`), unless a mark, an earlier examination or the present settings prove whose it is. The next sync decides by the questions.
- A note is deleted if its row is gone. If the row is just not marked for sync any more, it stays. If the row lost the student's name or its `REVERSE`, or the student was disabled, it is only deleted with `auto_remove_disabled_students`, and for disabled students only after a question that names them.
- Large deletions need the user's consent (`note_sync.is_mass_deletion`). So does every one after a refusal, or after a tab got the deck of another one without a proof that both are the same (`deletion_declined`), and the first one of notes whose note type this version has not examined before (`NoteSync._is_doubtful`): these may be another spreadsheet's. And so does one of notes whose questions are still in rows that are not synchronized (`NoteSync._have_other_ids`): these may only have other IDs. A sheet without valid rows deletes nothing.
- The reviews of a note belong to its question. So a sync asks before it changes anything in a deck if at least three questions have other IDs now (the user numbered the rows again), if at least three notes would get the question of another one that is in a deck of the user's own (the rows of an earlier unit are back), if almost all are others, or if a tab that the link does not name has almost nothing of the notes any more, but other rows (another one is the first now): `NoteSync._may_replace`. Notes that stay, because their rows are not synchronized any more, tell about other IDs, too: the next row with a former one would change them (`RemoteDeck.renumbered`). Notes in the place of another deck of the add-on do not vouch for those in this one: another computer may have made them for another tab. Neither do those that are only known by their questions (`NoteSync._witnesses`). If the user refuses, nothing that the sync found out may stay in the settings, because it comes from what is in the spreadsheet now (`DeckNoteTypes.save`).
- Notes that the user refused to delete, or had moved to another deck before their row was deleted, get the tag `sheets2anki::kept` (`KEPT_TAG`). The refusal in `meta.json` is only known on one computer, the tag on all. A sync never deletes such a note without a question, and never gives it the text of a row with the same ID and another question. A restore does not delete it. If its row is in another tab of the spreadsheet that the user adds, it goes on there (`NoteSync._kept_in_other_tabs`), with the note type of that tab, also in the place of a new note that the user has not used yet (`NoteSync._go_on_with_kept`). Such notes only tell what was in the spreadsheet before. So first the others are judged to find out whose a deck or a note type is, and then all together (`decks._is_source_of`, `NoteSync._have_our_questions`).
- Changing the type of a note, deleting a note type or options group, and adding fields force a one-way AnkiWeb sync, which loses one side: avoid it, or tell the user (`ankiweb_sync.one_way_sync_warning`, `one_way_sync_notice`). If a note gets another type, Anki also deletes the cards of all card types that the new one lacks. So if the user has added some, the note gets a copy of its present one (`DeckNoteTypes._id_for`).
- Anki remembers what was deleted (table `graves`), and does not tell AnkiWeb a second time. So cards that come back with their old ids need a one-way sync (`anki_ops.force_one_way_sync_if_restored`): otherwise, synchronizing fails once they are deleted again. Do not remove these records instead: then the versions of the cards on other devices win, and bring back the ids of decks that are gone.

### Threads
Anki's collection belongs to the main thread. Downloads and other network calls run on a worker thread with `background.run_off_thread()` / `run_in_background()`, which only take functions that touch neither the collection nor the settings.

### Column model & note keying
- Column names are centralized in `src/templates_and_definitions.py` (imported elsewhere as `cols`). Required headers: `ID`, `QUESTION`, `ANSWER`. `ID` is the stable per-row key — never regenerate it.
- **Multi-student**: the `STUDENTS` column duplicates a row into per-student subdecks. Notes are matched/tracked by a composite **`{student}_{note_id}`** key, with `_REV` for reverse notes (`naming.note_key`, `naming.split_key`). The last of several rows with the same key counts. `[MISSING_STUDENT]` and other `[MISSING_*]` sentinels (defined in `templates_and_definitions.py`) are real values, handled specially.
- **Note types (models)** are created dynamically per `Sheets2Anki - {deck} - {student} - Basic|Cloze|Reverse` (`note_types.create_model`). Only `naming.py` builds and parses these names, because deck and student names may contain ` - ` themselves. `note_types.rename_deck_in_note_types` renames them with the deck.
- **Cloze** cards are auto-detected from `{{c1::...}}` patterns in `QUESTION` (`cloze.has_cloze_deletion`).
- Deck hierarchy: `Sheets2Anki::{deck}::{student}::{importance}::{topic}::{subtopic}::{concept}`. Tags: hierarchical `sheets2anki::...` (`remote_deck.create_tags_from_fields`), and `sheets2anki::kept`; other tags belong to the user.

### Card-side features (rendered into card HTML/CSS/JS)
`src/card_assets.py` holds the large CSS/HTML/JS template strings for the study **timer** and the **AI Help / AI Ask / AI Checker** buttons (re-exported from `templates_and_definitions.py` via a back-compat facade; `create_card_template` there composes them). The AI layer has two execution paths:
- **Desktop**: card JS calls `pycmd(...)` → `ai_requests.on_js_message()` → `ai_service.call_ai_api()` on a worker thread (Gemini/Claude/OpenAI).
- **Mobile/Web (AnkiMobile, AnkiDroid, AnkiWeb)**: `pycmd` is unavailable, so the JS calls the provider API directly using config embedded into the template (`AI_HELP_JS_MOBILE_TEMPLATE`, with base64-encoded prompts). This writes the API key into the cards, so it only happens with mobile support turned on. Keep both paths in sync when changing AI behavior: `tests/test_ai_service.py` runs the same tests with both.

### `IS_DEVELOPMENT_MODE` (build-time flip)
Defined `True` in `templates_and_definitions.py`. The build script **rewrites it to `False`** in the packaged copy. It gates the "Import Test Deck" menu item and `TEST_SHEETS_URLS`. Leave it `True` in the repo.

## Building & packaging

`scripts/build_packages.py [ankiweb|standalone|both]` produces `build/*.ankiaddon` ZIPs. AnkiWeb requires: files at the **ZIP root** (no parent folder), a valid `manifest.json`, and **no `__pycache__`/`.pyc`**. Packages contain only `ROOT_FILES` (`validate_packages.py`) and `src/**/*.py`, so a new kind of file has to be added there. The AnkiWeb variant strips the manifest to the mandatory fields and the version; the standalone keeps the full manifest. `validate_packages.py` checks an existing `.ankiaddon`, and runs after each build. Publishing a GitHub release `vX.Y.Z` makes the CI attach both packages to it (steps in `scripts/README.md`).

## Gotchas
- Version is `3.0.3` in both `manifest.json` and `pyproject.toml` (keep them in sync on release, and run `uv lock`).
- Card-template JS lives in `src/card_assets.py` as parts (`_AI_JS_*`) that make up two scripts. `AI_HELP_JS_DESKTOP` is `_AI_JS_CORE` + `_AI_JS_ADD_ON` + `_AI_JS_SEND_DESKTOP` + `_AI_JS_START`; `AI_HELP_JS_MOBILE_TEMPLATE` has `_AI_JS_PROVIDERS` + `_AI_JS_SEND_MOBILE` instead of `_AI_JS_SEND_DESKTOP`. In a template, `{{` starts a field and `</script>` ends the script, so settings only go into it through `_js_string` / `_js_base64`. **Verify any template edit with the rendered cards**: `tests/test_card_javascript.py` runs them in Anki's web engine, on a computer and on a phone.
- AI answers are untrusted: `copySafely()` in the card JS only lets harmless elements and attributes through, and no images. MathJax only gets the formulas in its `.ai-formula` elements, without the commands in `UNSAFE_TEX`. Names, questions and error messages from spreadsheets are escaped before they become part of HTML.
- Templates are only updated in the add-on's own card type (`note_types._own_card_type`): the user may have added others. The API key is removed from all of them.
- Dialogs: put them together with `screen_fit.fill_dialog()`, so that the buttons stay visible on small screens. Call `setDefault(True)` for the main button; if it is inside another widget, only once that is in the window, or Enter presses another button. Do not use `setAutoDefault(False)`, except for the Cancel button of a running sync. New dialogs belong in `DIALOGS` (`tests/test_ui_instantiate_smoke.py`) and `MAIN_BUTTONS` (`tests/test_keyboard.py`).
- Tests must not depend on the fonts of the computer: the CI has others.
- The message format `sheets2anki_ai_help/ask/checker:` must not change: cards that were not updated yet still send it.
- Requires Anki **25.07+** / Qt6 / Python 3.13 — do not reintroduce version-detection or Qt5 fallbacks.
