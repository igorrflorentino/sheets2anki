# 📋 CHANGELOG - Sheets2Anki

## Complete History of Updates and Modifications

---

## 🔧 **v3.1.1** - January 2027 *(Maintenance)*

Corrections for spreadsheets made from the template, and for users who have installed the add-on
twice. If you use Anki on several computers, update the add-on on all of them: earlier versions
do not bring suspended cards back. If you update from version 3.0.3 or earlier, read what is new
in 3.1.0, too.

### 🐛 Fixes
- **Blank cards.** A row that is marked for `SYNC`, but has no `QUESTION` yet, got a card that
  asks nothing, and it came up in the reviews. The template has such a row, and you may have
  prepared others. Now these cards are suspended until there is a question. Then they come back
  on their own. That is also so for the blank cards that you already have, except for those that
  you have suspended yourself. The summary names the ones that you have studied. Cards that ask
  about a `TOPIC`, `SUBTOPIC` or `CONCEPT`, with something about it on the back, stay as they
  are.
- **A deleted question.** If nothing else is left to ask, its cards are suspended, too, and
  keep their review history. So nothing is lost if you did that by mistake: the summary names
  them, and once the question is back, so are they. Before, a question with several clozes lost
  all of its cards but one.
- **The column `✅ SANITY CHECK ✅`** of the template was ignored, because the add-on expected
  other signs in its name. They do not matter any more. The next sync shows its texts at the
  bottom of the back of your cards. These keep their review history, and stay in their decks.
- **Backups of version 3.0.3.** That version gave two spreadsheets with the same title the same
  deck. If both also had a row in common, such as an example, restoring an old complete backup
  could replace the present cards of the second one with those of the first one. Now both keep
  theirs.
- **Two copies of the add-on.** For Anki, the one from AnkiWeb and the one from the file are two
  different add-ons. If both are turned on, the shortcuts that they have in common do nothing.
  Now Anki turns one of them off when you install the other. If both are on anyway, the add-on
  tells you when Anki starts. The [README](../README.md#use-only-one-of-both) says how to take
  your spreadsheets and settings along.

### 📖 Documentation
- The README names the code of the add-on on AnkiWeb, `271833721`.

### 🗂️ For developers
- All tests also run with the newest version of Anki once a month. If they fail, an issue is
  opened. All other checks still use the version in `uv.lock`.
- `libs/` and `tools/` were removed: libraries that versions up to 3.0.3 used, and old copies of
  the JavaScript of the cards. Nothing needed them any more.

---

## 🚀 **v3.1.0** - December 2026

A complete audit of the add-on. It corrects errors that could delete notes or reset their
review history, and introduces automatic checks for every change to the code.

### ⚠️ Before you update
- **Anki 25.07 or newer is required.**
- **Some shortcuts changed**, because they were also shortcuts of Anki. If two actions share a
  shortcut, neither of them works:

  | Action | Before | Now |
  | :--- | :--- | :--- |
  | Add New Remote Deck | `Ctrl+Shift+A` | `Ctrl+Shift+R` |
  | Disconnect a Remote Deck | `Ctrl+Shift+D` | `Ctrl+Shift+K` |
  | Configure Timer | `Ctrl+Shift+I` | `Ctrl+Shift+E` |
  | Configure Image Processor | `Ctrl+Shift+P` | `Ctrl+Shift+M` |

- **If you use several computers, update the add-on on all of them.** They share your notes
  through AnkiWeb, and earlier versions treat them as described below.
- **Backups of earlier versions contain your API keys** as plain text. By default, they are in
  `Documents/Sheets2Anki/AutoBackups`. Delete those you do not need, and do not give them to
  others.
- **Image Processor:** copy the script to your Google account again to get its corrections (see
  [`scripts/IMAGE_PROCESSOR_README.md`](../scripts/IMAGE_PROCESSOR_README.md)). The old one
  goes on working, but only for a tab called "Notes".
- Notes that an earlier version deleted or created again do not come back by themselves. Use a
  backup of Anki (`File → Switch Profile → Open Backup`) if you miss some.

### 🛡️ Notes that were deleted
- Disconnecting a deck that no longer existed in Anki deleted all cards of the *Default* deck,
  if "Delete local data" was selected, as it was by default.
- `_` in the name of a deck matched any character: synchronizing "Bio_1" deleted the notes of
  "Bio 1".
- A cell that starts with `"` swallowed the rows below it, and their notes were deleted.
- "Full Restore" with a backup that only contains settings deleted the decks, and reported
  success. With any backup, it deleted notes of your own that you had added to these decks
  since. A failed export of the decks was still reported as a successful backup. If you try to
  restore the decks from one of these, the add-on tells you now that it has none.
- "Full Restore" also deleted the notes of the present first tab if another one was the first
  when the backup was made. Now each of them has a deck of its own, and the next sync goes on
  with the one whose questions are in the spreadsheet. Only if the present notes are in the same
  deck as those in the backup, they are still replaced.
- A spreadsheet with the name of a deck that already existed took it over, and deleted its
  notes.
- Removing the data of a disabled student also deleted notes outside of the add-on's decks, if
  a deck there had the same name.
- With automatic removal of such data, the notes of a row that you had switched off were deleted
  if a later row, for another student, had the same ID.
- Disconnecting "Bio" could delete the notes of "Bio - Advanced".
- If you moved a card from the deck of one spreadsheet directly into that of another one, the
  next sync deleted it, unless the other one had a row with the same ID.
- Notes that you had made by hand with a note type of the add-on were deleted by the next sync,
  or overwritten if their ID was that of a row.
- A damaged `meta.json` was treated like an empty one, and overwritten: all connected decks and
  settings were lost. Writing it is atomic now, there is a copy of the last good version, and a
  damaged file is never overwritten.
- **New:** the add-on asks before a sync deletes a large part of a deck, or notes that may be
  those of another spreadsheet. The latter is the case when it deletes notes of an earlier
  version for the first time. It also asks if several of their questions are still in rows
  that are not synchronized, because these may only have other IDs now. Notes that you keep
  get the tag `sheets2anki::kept`. They stay as they are, even if a new row gets their ID, and
  your other computers ask before they delete them, too. If you add another tab of the
  spreadsheet that has their rows now, with the same IDs, they go on there. A sheet without
  any valid row deletes nothing.

### 🧠 Review history that was reset
In these cases, notes were deleted and created again, and all their cards were new:

- Students with ` - ` in their name, in every sync.
- Several decks in the same sync, if one of them was renamed or created again.
- Renaming a deck whose name is part of the name of a student.
- Adding a cloze to a question, or removing the last one.
- Moving the deck to another place in Anki.
- Disconnecting a deck and adding it again: from then on, in every sync. The add-on finds the
  note types of these decks again, so your notes go on with the history they have now.
- Two rows whose notes get the same ID in Anki, in every sync: such as row `1` of "Ana_B" and
  row `B_1` of "Ana", or the reverse card of row `1` and a row `1_REV`. Only one of them can be
  synchronized. The add-on tells you so now, and the note of the other one stays as it is.

**New:** the add-on asks before the review history of several notes ends up with other
questions, or gets lost. That happens if you number the rows again, for example after you
inserted one in the middle, if new rows get the IDs of old ones that are still there, but not
marked for `SYNC`, if you put back the rows of another unit, whose notes you keep in a deck of
your own, or if you put another tab in front: the link of the button "Share" always leads to the
first one. If you say no, nothing in the deck changes, and you can correct the spreadsheet.

### 🐛 Other corrections
**Cards and AI buttons**
- The AI answered questions about the first card of the session, whatever card was shown.
- Cloze cards never showed the column `ANSWER`, and clozes that contain LaTeX such as
  `{{c1::\(x^{2}\)}}` were not recognized. Clozes only count in `QUESTION` now: in `ANSWER`
  alone, they led to cards without a question.
- The Claude models in the list no longer existed, and the current models of OpenAI were
  hidden. Models are now loaded from the provider. The prices shown with an answer were wrong.
- Long answers of the AI were cut off after 4096 tokens, or lost after 30 seconds. The add-on
  waits up to 5 minutes now, and only answers of Claude have a limit, of 16,000 tokens.
- The window of "AI Ask" closed if you selected text in it and released the mouse button
  outside.
- Lists, code and wide tables in the answers of the AI were hard to read, above all on phones.
- The time on the back of a card grew if Anki showed the answer again, such as after an edit.
- Cards were not updated any more if you had added a card type of your own to their note type.
- The add-on discarded the replies of other add-ons to the buttons on their cards.

**Synchronization**
- "Cancel" only closed the window. Now it stops the sync. What was already synchronized stays,
  and the rest follows next time.
- The window of the sync no longer freezes while a spreadsheet is being downloaded.
- Your own tags, and `leech`, were removed from notes. They stay now.
- An error while searching for notes created all of them a second time.
- Two new rows with the same ID led to two notes. Now there is one, with the content of the
  last row.
- If two spreadsheets had the same title, and you disconnected one of them, each sync created
  the new notes of the other one again, in the deck of the first one. They come into their own
  deck now, and the summary of the sync tells you if there are such copies.
- If the title of a spreadsheet could not be read, its deck was renamed to a part of its id.
- A sheet without the column `QUESTION` emptied all questions. It is reported now.
- Links with `/u/0/` were refused, and the tab in a link was ignored. New decks use the tab whose
  link you paste. Decks that are already connected still use the first tab.
- `SYNC` also understands TRUE in Portuguese, Spanish, French, Italian and German.
- Notes with some accented letters were updated in every sync, and cards in a filtered deck
  became inconsistent.
- The numbers of notes and students in the summary included rows that are not synchronized.
- A sync is faster now. In a test with 6000 notes, it took about 1.5 instead of 3 seconds if
  nothing had changed, and about 3 instead of 7 seconds if all notes were new. The time of
  the download is the same as before, and not included.

**Settings**
- Several defaults had no effect until the matching window was opened and saved. For example,
  there was no automatic backup on new installations.
- In the mode "individual", your own options group could be renamed. An options group of the
  add-on that you renamed was replaced by a new one. If you renamed the deck "Sheets2Anki", an
  empty one with that name came back.
- `max_sync_retries` and `sync_timeout_seconds` had no effect. `auto_sync_on_startup` had none
  either, and was removed.

**Image Processor**
- It reported success if it did not find the tab "Notes". It uses the tab that is synchronized
  now, and reports what it could not process.
- If somebody edited the spreadsheet during an upload, the links could end up in other rows or
  columns.
- Its window still showed that the test had succeeded after you had changed the key or the URL.

**Windows**
- Enter closed the window "Add Remote Deck", instead of adding the deck whose link you had just
  typed. In the window for backups, it created a backup instead of saving the settings.
- Long messages were cut off. On small screens, the buttons of some windows were out of reach.
  The windows fit on the screen now, and can be made smaller.
- Scrolling with the mouse wheel changed settings in the windows for the AI and for backups.

### 🔒 Security and privacy
- Answers of the AI could run scripts in the card (`<svg onload=…>`). Only harmless formatting
  is kept now, and no images, since loading them would tell other servers about the card.
  Formulas with links, styles or definitions in them are shown as text.
- Turning off the AI buttons or their mobile support removes the API key from all cards at once,
  not only in the next sync, and also from copies you made of their note types.
- Backups no longer contain API keys, and debug logs no longer contain complete links of
  spreadsheets. There is one exception: while mobile support is on, your AI key is a part of
  your cards, and so of complete backups. The add-on tells you so when you create one.
- The script of the Image Processor only accepts requests with your own ImgBB key.
- The text sent to the AI no longer contains the timer and the labels of the buttons.

### 🔧 Changed behavior
- Only for users who never saved the matching window: rows without a student are synchronized,
  and there is an automatic backup before each sync.
- "Delete local data" is not selected any more when you disconnect a deck. If you connect the
  spreadsheet again, it continues with the same deck and its history. If you connect another
  tab with other rows, it gets a deck of its own, and you can go back to the first one.
- Two spreadsheets with the same title, such as those of two years, no longer share anything:
  each has its own deck and note types, and in the mode "individual" its own options.
- The add-on also remembers in its note types for which spreadsheet, tab and student it made
  them. So it finds the right deck and notes on your other computers and after a new
  installation, even if the title or most of the questions changed. The link of the
  spreadsheet is not stored there, in case you share your deck.
- If you add a link that may lead to a tab you had connected before, the add-on compares the
  two. If they have the same rows, it continues with the same deck. If you have put another
  tab in front since then, the questions in the deck tell to which tab it belongs. If you have
  changed them all, the window says how to continue with the same deck. Your other computers
  go on with the new tab, too, if they have the link of the button "Share".
- A note whose type you changed in Anki to another one of the add-on gets its type back, and
  keeps its review history.
- If the automatic backup fails, the add-on asks whether to go on. If you decline to delete the
  data of a disabled student, the sync ends without changes.
- If you say no to a large deletion, all notes stay, and the add-on asks before every deletion
  in this deck, until the deck and the spreadsheet agree again.
- A complete backup also has the decks that you moved out of "Sheets2Anki" or disconnected, and
  the cards that you moved from there to other decks.
- A "Full Restore" leaves all your other decks and your own note types alone, and cards of your
  own that are not in the backup. It deletes the cards the add-on created since the backup, and
  tells how many they were. The next sync creates them again as new cards, if their rows are
  still marked for it. "Undo" cannot take a restore back, but the safety backup that is created
  before it can.
- After a full restore, Anki asks which side to keep in the next AnkiWeb sync, like after
  restoring a backup of Anki itself. Before, synchronizing failed on all devices once you
  deleted a restored card. The window tells you what to do first, so that no reviews are lost.
  After that, your other computers go on with the restored decks, even if you renamed them.
- Spreadsheets that you connected after a backup stay connected when you restore it. The
  restored settings take effect in your cards at once. If one of your own decks has the name of
  a restored one by now, the restored one gets a number.
- A backup may have notes of a spreadsheet that you had disconnected before: version 3.0.3 did
  not remember it, and gave its deck to the next one with the same title. After a restore,
  neither of them deletes or overwrites the notes of the other one any more. If both have notes,
  each has a deck of its own.
- A new deck is synchronized right after it was added. Its name is the title of the spreadsheet,
  and links that end with `/view` are accepted, too.
- "Synchronize Decks" remembers your selection when you start the sync, not with every click.
  "Auto-Discover Students" only stores what it finds when you save.
- The summary lists up to 500 notes of each kind for each deck. It tells when the next AnkiWeb
  sync cannot merge both sides, and what to do.
- Options groups that are not used any more, for example after changing the mode from
  "individual" to "shared", stay until AnkiWeb needs a one-way sync anyway. Deleting them would
  cause one.
- Each AI provider has its own API key. A question typed for "AI Ask" is kept if it fails, and
  `Ctrl+Enter` sends it. Your AI settings, the position of the timer and the deck options take
  effect at once.
- The button "Config" in Anki's list of add-ons opens the menu of the add-on.
- Unexpected errors are shown with details that can be copied for a report.

### ✅ Quality checks
The CI runs for every pull request, every merge into `main`, and every release:

- **Tests** with the real Anki libraries instead of replacements, on Linux and Windows, and a
  **coverage** of at least 95 % of `src/` and `scripts/`. If you start the CI by hand, the
  tests also run on macOS.
- **Cyclomatic complexity** of at most 10 per function.
- **File length** of at most 3000 lines.
- `ruff`, `black` and `mypy` for the whole repository.
- Both packages are built and checked, and attached to a release only if everything passes.

### 🗂️ For developers
- `sync.py` (3096 lines), `data_processor.py`, `deck_manager.py`, `utils.py` and the entry point
  `__init__.py` were split into modules with one purpose each. `docs/README.md` has a map.
- Four ways to rename note types became one, which uses their ids.
- The facades still export the functions that exist. Unused functions were removed, as well as
  those that found decks or notes by name: `errors.py`, `name_consistency_manager.py`,
  `ui/url_helpers.py`.
- The packages contain a fixed list of files, and no longer `libs/`, which nothing uses any
  more. It also replaced Anki's own version of `bs4` for all add-ons.
- Tests that only checked functions defined in the tests themselves were replaced.

---

## 🔧 **v3.0.3** - June 2026 *(Maintenance)*

The last two audit follow-ups, done in parallel. No new features.

### 🐛 Fixes
- **Backup/restore thread-safety**: backup and restore now run synchronously on the main
  thread (behind Anki's progress indicator) instead of in a daemon thread. These operations
  call into `mw.col` (export/import `.apkg`, deck removal, `col.save`), and Anki's collection
  is not thread-safe, so the old threaded path risked database corruption.

### 🎨 UI deduplication (visual consistency)
- Action buttons (Save / Apply / Cancel, and Disconnect's destructive button) across 10
  dialogs now come from shared `theme.primary_button_qss` / `theme.secondary_button_qss`
  helpers instead of per-dialog hand-rolled QSS.
- Group-box styling reconciled: dialogs that overrode the shared `groupbox_qss` with their
  own near-identical block now inherit the canonical one via `base_dialog_qss`.

### 🧪 Tests
- `tests/test_backup_threading.py` asserts backup operations run on the caller (main) thread,
  not a worker — a regression guard against reintroducing the daemon-thread path.

---

## 🔧 **v3.0.2** - June 2026 *(Maintenance)*

Post-v3.0.1 audit follow-ups. No new features and no behavior changes for end users
(the UI work is visual-consistency only).

### 🐛 Fixes
- **Config defaults isolation**: `get_config()` / `get_meta()` now deep-copy the module
  defaults in their fallback/merge paths, so a caller mutating a nested dict can no longer
  corrupt `DEFAULT_CONFIG` / `DEFAULT_META` for the rest of the process.

### 🎨 UI deduplication
- The gradient **header banner** (all 11 dialogs) and the **radio option-card**
  (deck-options + timer) now come from shared `theme.make_header` /
  `theme.make_radio_option_card` factories — ~560 lines of duplicated dialog code removed,
  and the headers are now byte-consistent.
- Removed write-only per-dialog state (`is_dark_mode`, `current_step`, the dead `*_radio`
  attributes) and the orphaned comments left behind.

### 🧪 Tests
- New construction-smoke (`tests/test_ui_instantiate_smoke.py`) instantiates every dialog,
  catching `__init__`/setup errors the import-only smoke can't; plus regression tests for
  the config-defaults isolation.

---

## 🔧 **v3.0.1** - June 2026 *(Maintenance)*

Internal quality work, a full code audit, and a UI-consistency pass since v3.0.0. No new
features and no breaking changes; the UI updates are purely visual (colors and labels) and
the audit changes are bug fixes and cleanup.

### 🔍 Full code audit (bugs, dead code, deduplication)
A repository-wide audit fixed correctness bugs and removed accumulated cruft:

**Bug fixes**
- **Cloze content with colons**: `clean_cloze_formatting` now preserves colons inside the
  answer (e.g. `{{c1::10:30}}` → `10:30`) and strips hints case-insensitively; previously
  such reverse-card fronts could render raw `{{c1::…}}` markup.
- **Backup restore data-loss guard**: a "full" backup whose `.apkg` is missing/corrupt no
  longer deletes the live deck before discovering the deck file is absent.
- **Backup zip-slip**: backup archives are validated against path traversal before extraction.
- **Config persistence**: a deck whose only changed field was its local deck id is now
  written to `meta.json` (previously updated in memory but never saved).
- **Note-type naming**: a whitespace-only student no longer produces a `None` note-type name.
- **Sync robustness**: fixed an `UnboundLocalError` in the cleanup step, stopped
  double-counting a single failed deck as two errors, and corrected the deck name shown in
  "unexpected error" messages.
- Smaller fixes: the import-test-deck duplicate guard, add-deck reconnection prompt for
  disconnected URLs, HTTP error-body decoding, deterministic `student_selection` ordering,
  and the error-traceback dialog now honoring the real debug flag.

**Cleanup**
- Removed ~40 grep-verified unused functions/classes (~1500 lines) across the engine,
  config, deck, student, backup and UI layers, plus stale/misleading comments and leftover
  section banners from the earlier facade split.
- De-duplicated the SYNC-true value set, the two sync error handlers, and the dialogs' URL
  helpers (new `src/ui/url_helpers.py`).
- Pinned `black`/`ruff` in the dev environment to the exact CI versions so local formatting
  matches the gates; added regression tests for the cloze and note-type-name fixes.

### 🎨 UI design system (visual consistency)
A single design system now drives every screen, replacing per-dialog hardcoded styling:
- **New `src/theme.py`** — one source of truth for theme detection (`is_dark_mode()`, via
  Anki's `theme_manager.night_mode`) and a semantic light/dark color palette, plus
  reusable button/header style helpers.
- **All 12 config dialogs** migrated to the shared palette: hardcoded color sprawl dropped
  from ~75 hex values (mixing Material Design and Bootstrap) to **zero**; the three
  competing "primary" blues collapsed into one brand blue (`#4A90D9` / `#5BA3E0`); the
  four duplicate `is_dark_mode()` copies into one; every gradient header unified (they
  previously ranged across green / purple / red). ~330 lines of duplicated palette and
  detection code removed.
- **Card UI** (study timer, AI Help/Ask/Checker buttons, reverse-card badge) re-skinned
  from off-brand purple / neon-green to the same brand blue. CSS-only — the card JS is
  byte-identical (sha256-verified).
- **Button labels** unified ("Save Settings" / "Save Configuration" → "Save").
- **Emoji standardized** — removed decorative emoji from buttons and section headers
  (keeping semantic status icons ⚠️✅❌ℹ️, language flags, and ✓/✗/←/→ affordances) for a
  more professional tone; card icons (timer, reverse badge, AI buttons) were left as-is.
- Regression guards added (`tests/test_theme.py`, `tests/test_ui_import_smoke.py`): they
  lock the palette values, assert every dialog color key resolves, and import every dialog.

### 🗂️ Project reorganization
- **`src/ui/` subpackage**: the Qt dialog modules were grouped under `src/ui/`.
- **God-file splits with back-compat facades**: `utils.py` → `errors.py` / `debug.py` /
  `deck_options.py`; `sync.py` → `sync_report.py`; `config_manager.py` → `ai_prompts.py`;
  `templates_and_definitions.py` → `card_assets.py`. The original modules re-export the
  moved names, so existing imports keep working.

### ⚙️ Tooling & CI
- **GitHub Actions CI**: a test job plus a lint job with **blocking** `ruff` and `black`
  gates (pinned versions) and an advisory `mypy` pass. Undefined-name errors (`F821`) are
  caught as part of the standard `ruff check` (the `F` rule family is enabled).
- **Pre-commit hooks** (`.pre-commit-config.yaml`): ruff + black + hygiene hooks
  (`libs/` excluded).
- **`CONTRIBUTING.md`** added; non-test JS/HTML harnesses moved to `tools/js-harnesses/`.

### 🐛 Fixes
- **Sync-summary crash**: `sync_report.py` referenced `DEFAULT_STUDENT` without importing
  it, raising `NameError` when the post-sync summary dialog rendered. Fixed, and now
  caught by the `ruff check` gate (`F` rules).

### 🎨 Code style & docs
- Repository-wide formatting pass (ruff auto-fixes + black), now enforced in CI.
- README rewritten in a professional tone; the developer guide (`docs/README.md`), test
  guide (`tests/README.md`), and script docs refreshed to match the current structure;
  the obsolete image-CLI docs were removed.

---

## 🚀 **v3.0.0** - January 2026 *(BREAKING CHANGES)*

### ⚠️ **Breaking Changes**
- **Python 3.13 Required**: Minimum Python version upgraded from 3.9 to 3.13
- **Anki 25.x Required**: Add-on now requires Anki version 25.x or newer
- **Qt6 Only**: Removed all Qt5 compatibility code
- **No Backward Compatibility**: Users on older Anki versions must update or use v2.x

### 🔒 **Security & Correctness Hardening (Audit)**

A full security/correctness audit was completed and all findings fixed:

**Critical**
- **Empty-sheet guard**: a sync that parses zero valid rows (e.g. a transient failed
  download) no longer runs the deletion pass, so it cannot wipe a deck.
- **Underscore-safe keys**: note/student/deck matching now uses suffix-aware logic, so an
  underscore in a student name can't corrupt the composite `{student}_{note_id}` key.

**High**
- **Non-destructive note-type changes**: switching a note's type creates the replacement
  before deleting the original, so a failure cannot lose the note.
- **Duplicate spreadsheet IDs** are detected and reported instead of silently colliding.
- **AI output sanitized**: HTML returned by AI providers is escaped/sanitized before it is
  injected into the card webview.
- **Test suite rebuilt** against the real `src` modules (with Anki mocked), replacing the
  previous self-mocking tests.

**Medium / Low**
- **TSV parsing hardened**: BOM handling (`utf-8-sig`), quoted-field parsing, whitespace
  trimming.
- **`marked.js` served locally** (with Subresource Integrity) instead of from a CDN.
- **Bare `except:` clauses** replaced with scoped handlers.
- **SSRF host check**: downloads are restricted to Google hosts; ImgBB uploads forced to
  HTTPS.
- **Card-template JS de-duplicated** into shared single-source constants.
- Version and pytest configuration unified; dead files and a tracked `.pyc` removed.

### 🎯 **Major Simplification**

#### 🔧 **Compatibility Module Rewrite** (`src/compat.py`)
- **Before**: 513 lines with complex version detection
- **After**: 265 lines with clean Qt6-only code
- **Removed**: ~250 lines of backward compatibility code
- **Result**: Simpler, more maintainable codebase

#### 🗑️ **Removed Code**
- ❌ All Qt5/Qt6 version detection logic
- ❌ All Anki version detection (23.x, 24.x checks)
- ❌ `get_anki_version()` function
- ❌ `ANKI_VERSION`, `IS_ANKI_25_PLUS`, `IS_ANKI_24_PLUS` constants
- ❌ `QT_VERSION` detection
- ❌ Conditional imports with `hasattr()` checks
- ❌ `exec_()` fallback methods for Qt5

#### ✨ **Modernization**
- ✅ Direct Qt6 imports only
- ✅ All constants use Qt6 enum syntax (e.g., `Qt.AlignmentFlag.AlignCenter`)
- ✅ Clean `exec()` method calls
- ✅ Simplified utility functions
- ✅ Python 3.13 features available

### 📝 **Configuration Updates**

#### **Development Tools**
- **Black**: Target version updated to `py313` only
- **Ruff**: Target version updated to `py313`
- **Mypy**: Python version set to `3.13`
- **Pyright**: Python version set to `3.13`

#### **Project Files**
- **pyproject.toml**: `requires-python = ">=3.13"`
- **Classifiers**: Removed Python 3.9-3.12, kept only 3.13
- **.python-version**: Updated to `3.13`

### 📚 **Documentation Updates**
- **README.md**: Added system requirements section
- **docs/README.md**: Removed all Anki 2.1.x references
- **Development Guide**: Updated prerequisites to Python 3.13+
- **Code Examples**: Updated to reflect Qt6-only usage

### 🎁 **Benefits**
- **Performance**: Python 3.13 performance improvements
- **Simplicity**: 250+ lines of complexity removed
- **Modern**: Using latest Python and Qt6 features
- **Maintainability**: Single code path, no version conditionals
- **Future-proof**: Ready for upcoming Anki versions
- **Easier Debugging**: No more version-specific bugs

### 📦 **Dependencies**
- **Anki**: 25.7.5+
- **PyQt6**: 6.9.1+
- **Python**: 3.13.5+

### 🔄 **Migration Guide**
Users upgrading from v2.x should:
1. Update to Anki 25.x or newer
2. Install the new add-on version
3. Existing decks and configurations will work without changes
4. No manual migration needed

---

## 🚀 **v2.3.0** - January 2026



### ✨ **New Features**
- **Debug Mode UI**: Dedicated interface (`Ctrl+Shift+L`) to manage debug mode, view logs, and reset configurations.
- **Sync Cancellation**: Added "CANCEL SYNC" button in data removal warning dialogs to prevent accidental data loss.

### 🎨 **UI/UX Improvements**
- **Modernized Configuration Dialogs**: Global Student, Deck Options, and AnkiWeb Sync dialogs updated with gradient headers, improved styling, and full dark mode support.
- **Localization**: Standardized column names to Portuguese (`PERGUNTA`, `ALUNOS`, `LEVAR PARA PROVA`) in documentation and sample data.
- **Sample Data**: Translated `sample_sheet.tsv` content to English while maintaining Portuguese column headers.

### 🔧 **Fixes & Optimization**
- **AnkiWeb Timeout**: Fixed persistence issue where timeout settings were not being saved.
- **Documentation**: Updated README to reflect support for 23 columns.
- **Code Cleanup**: Removed dead code directories (`config_pkg`, `sync_pkg`, `utils_pkg`) and consolidated imports.

---

## 🚀 **v2.2.0** - August 2025

### ✨ **Revolutionary URL System Simplification**

#### 🎯 **Unified URLs**
- **ONLY Edit URLs**: Simplified system works exclusively with edit URLs (`/edit?usp=sharing`)
- **Elimination of Published Format**: Completely removed support for published URLs (`/pub?output=tsv`)
- **Automatic Conversion**: Edit URLs are automatically converted to TSV download format
- **Simplified Process**: A single URL type for all use cases

#### 🆔 **Real ID Identification System**
- **Spreadsheet ID**: Uses the actual Google Sheets spreadsheet ID as identifier
- **End of Hashes**: Completely eliminates the MD5 hash system for identification
- **Clearer Configuration**: `meta.json` now uses real spreadsheet IDs as keys
- **Total Transparency**: Users can see exactly which spreadsheet is configured

#### 🔧 **Complete API Refactoring**
- **New Functions**:
  - `extract_spreadsheet_id_from_url()`: Extracts spreadsheet ID from edit URLs
  - `get_spreadsheet_id_from_url()`: Gets ID with validation
  - `convert_edit_url_to_tsv()`: Converts edit URL to TSV
- **Removed Functions**:
  - `extract_publication_key_from_url()`: ❌ Removed
  - `get_publication_key_hash()`: ❌ Removed
  - `convert_google_sheets_url_to_tsv()`: ❌ Removed

### 🗂️ **Automatic Configuration Migration**
- **Compatibility**: Existing configurations continue working
- **Transparent Migration**: System automatically detects and migrates old configurations
- **Data Preservation**: All decks and preferences are maintained
- **No Intervention**: Completely automatic process for the user

### 🧪 **New Test Suite**
- **Specific Tests**: 18 new tests for simplified functionalities
- **Complete Coverage**: Validation of all new functions
- **Error Tests**: Robust validation of error cases
- **Dedicated File**: `test_url_simplification.py` for new functionality tests

---

## 🚀 **v2.1.0** - August 2025

### ✨ **New Features**

#### 💾 **Advanced Backup System**
- **Automatic Configuration Backup**: Automatic backup on each synchronization with file rotation (keeps only the 50 most recent)
- **Configuration-Only Backup**: New backup mode that preserves only addon settings, ideal for reinstallation
- **3-Column Interface**: Side-by-side layout for full backup, recovery and automatic settings
- **Flexible Configuration**: Customizable directory for automatic backups
- **Sync Integration**: Automatic trigger after each successful synchronization

#### 🔧 **Automatic Name Consistency System**
- **Automatic Correction**: Automatically detects and corrects inconsistencies in note type names
- **Intelligent Synchronization**: Checks name alignment during each synchronization
- **Transparent Update**: Corrects differences between remote and local names without manual intervention
- **Data Preservation**: Maintains study history and settings during corrections
- **Standardized Names**: Implements consistent standards for decks, note types and configurations

#### 📊 **Enhanced Sync Summary**
- **Dual Visualization**: "Simplified" and "Complete" modes for different needs
- **Optimized Order**: In "Complete" mode, aggregated general summary appears first
- **Detailed Metrics**: Complete spreadsheet statistics and results per deck
- **Responsive Interface**: Automatic support for dark mode and adaptive layout

#### 🖼️ **Multimedia Field Support**
- **Media Fields**: "IMAGE HTML" for images/illustrations and "VIDEO HTML" for embedded videos
- **Automatic Template Update**: Automatically adds fields to existing note types
- **Intelligent Positioning**: Media appears on the back of the card for better pedagogy
- **Safe Templates**: Doesn't duplicate fields and preserves existing data

### 🔄 **Improvements and Optimizations**

#### 🌐 **Complete Google Sheets URL Support**
- **Edit URLs**: Native support for `/edit?usp=sharing` URLs
- **Automatic Conversion**: Automatically converts edit URLs to TSV format
- **GID Auto-discovery**: Automatically detects the correct spreadsheet gid
- **Backward Compatibility**: Maintains compatibility with published TSV URLs
- **Bug Fix**: Eliminates HTTP 400 "Bad Request" error with edit URLs

#### 👥 **Advanced Student Management**
- **Global Configuration**: Define once which students to sync across all decks
- **Personalized Subdecks**: Each student has their own organized hierarchy
- **Unique Note Types**: Personalized card templates for each student
- **Intelligent Filtering**: Syncs only the chosen students

#### 🏷️ **Complete Hierarchical Tag System**
- **8 Categories**: Students, Topics, Exam Boards, Years, Careers, Importance, Extra Tags
- **Hierarchical Structure**: Automatic organization in levels (`Sheets2Anki::Category::Item`)
- **Custom Tags**: Support for additional custom tags

### 🐛 **Bug Fixes**
- **HTTP 400 with Edit URLs**: Resolved through GID auto-discovery
- **Name Inconsistency**: Automatically corrected by consistency system
- **Count Calculation**: Fixed to use notes instead of questions
- **Empty Subdecks**: Automatic removal after synchronization
- **Error Reports**: Updated link to correct GitHub repository

### 🧪 **Testing and Quality**
- **Comprehensive Test Suite**: Tests for backup, dialog, name consistency
- **Complete Coverage**: 100% of new features tested
- **Integration Tests**: End-to-end functionality validation
- **Compatibility Tests**: Verification with PyQt5/PyQt6

---

## 🏗️ **v2.0.0** - July 2025

### ✨ **Main Features**
- **Selective Synchronization**: `SYNC` column for individual card control
- **Basic Backup System**: Manual backup and deck restoration
- **AnkiWeb Synchronization**: Automatic after updates
- **Cloze Card Support**: Automatic detection of `{{c1::text}}` patterns
- **Personalized Note Types**: One for each student automatically

### 🔧 **Base Architecture**
- **19 Required Columns**: Standardized structure for spreadsheets
- **TSV Processing**: Robust engine for Google Sheets data
- **Configuration Management**: `meta.json` system for persistence
- **Qt Interface**: Modern dialogs for configuration and status

---

## 📋 **v1.1.0** - June 2025

### ✨ **Basic Features**
- **Google Sheets Synchronization**: Direct connection with TSV spreadsheets
- **Automatic Deck Creation**: Based on spreadsheet data
- **Basic Note Types**: Support for basic and cloze cards
- **Simple Tags**: Basic categorization system

### 🔧 **Infrastructure**
- **Anki Add-on**: Native integration with Anki 2.1+
- **Data Processing**: Basic TSV engine
- **Simple Interface**: Basic configuration dialogs

---

## 📊 **Project Snapshot**

- **Compatibility**: Anki 25.07+ only (Qt6 / PyQt6)
- **Python**: 3.13
- **Platforms**: Windows, macOS, Linux
- **Quality gates**, enforced in CI: tests with the real Anki libraries, a coverage of at
  least 95 %, a cyclomatic complexity of at most 10, at most 3000 lines per file, `ruff`,
  `black` and `mypy`. See [`CONTRIBUTING.md`](../CONTRIBUTING.md#checks).

---

## 📚 **Related Documentation**

- [`README.md`](../README.md) — end-user install & usage guide
- [`docs/README.md`](README.md) — long-form developer guide
- [`CLAUDE.md`](../CLAUDE.md) — concise architecture & conventions reference
- [`CONTRIBUTING.md`](../CONTRIBUTING.md) — setup & contribution workflow
- [`tests/README.md`](../tests/README.md) — test-suite guide
- [`scripts/README.md`](../scripts/README.md) — build & packaging

---

## 🤝 **Contributions**

### 👥 **Core Team**
- **Igor Florentino** - Lead Developer and Maintainer
- **Email**: igorlopesc@gmail.com
- **GitHub**: [@igorrflorentino](https://github.com/igorrflorentino)

### 🐛 **Report Bugs**
- **Issues**: [GitHub Issues](https://github.com/igorrflorentino/sheets2anki/issues)
- **Discussions**: [GitHub Discussions](https://github.com/igorrflorentino/sheets2anki/discussions)

### 🌟 **Acknowledgments**
- Anki community for the robust platform
- Users who provided valuable feedback
- Code and documentation contributors

---

## 📄 **License**

This project is licensed under the **MIT License** - see the [`LICENSE`](../LICENSE) file for details.

---

## 🔗 **Useful Links**

- **🏠 Repository**: [github.com/igorrflorentino/sheets2anki](https://github.com/igorrflorentino/sheets2anki)
- **🐛 Issues**: [GitHub Issues](https://github.com/igorrflorentino/sheets2anki/issues)
- **📖 Documentation**: [`README.md`](../README.md) · [`docs/README.md`](README.md) · [`CONTRIBUTING.md`](../CONTRIBUTING.md)

---

*Last updated: December 2026*
