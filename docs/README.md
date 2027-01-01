# Sheets2Anki — Developer Guide

Long-form technical guide for contributors. It explains how the add-on is laid out,
how a sync flows end to end, and how to set up, test, build, and debug it.

- For the **concise architecture reference and conventions**, see [`CLAUDE.md`](../CLAUDE.md).
- For **setup and the contribution workflow**, see [`CONTRIBUTING.md`](../CONTRIBUTING.md).
- For the **end-user manual**, see the root [`README.md`](../README.md).

> **Requirements:** Anki **25.07 or newer** (Qt6, PyQt6), Python **3.13**. There is no
> Qt5 fallback and no support for older Anki versions — this is v3.0.0+.

## Table of contents

- [What this is](#what-this-is)
- [System architecture](#system-architecture)
- [Project structure](#project-structure)
- [Module map](#module-map)
- [Sync data flow](#sync-data-flow)
- [Column model & note keying](#column-model--note-keying)
- [Card-side features & the AI layer](#card-side-features--the-ai-layer)
- [Configuration: config.json vs meta.json](#configuration-configjson-vs-metajson)
- [Backups](#backups)
- [Development setup](#development-setup)
- [Testing](#testing)
- [Quality checks](#quality-checks)
- [Building & packaging](#building--packaging)
- [Debugging](#debugging)
- [Conventions](#conventions)

## What this is

Sheets2Anki is an **Anki add-on**, not a standalone application. The repository root
*is* the add-on directory: Anki loads `__init__.py` from the root, which registers a
`Tools → Sheets2Anki` menu, binds keyboard shortcuts, and wires the card webview hooks.
There is no server and no `main()` — all code runs inside Anki's Python/Qt6 process.

The architecture is **function-oriented**: modules with one purpose each, whose functions
call each other directly, and a few classes for things that have a state (`RemoteDeck`,
`NoteSync`, `DeckNoteTypes`, `DebugManager`, the dialogs). It is *not* a class-based MVC
framework.

## System architecture

Four layers, from the outside in:

```
┌──────────────────────────────────────────────────────────────────────┐
│  Anki integration  (__init__.py → src/menu.py)                       │
│  • Tools → Sheets2Anki menu and its shortcuts (Ctrl+Shift+…)         │
│  • webview_did_receive_js_message hook (AI buttons of the cards)     │
└───────────────────────────────┬──────────────────────────────────────┘
                                │
┌───────────────────────────────▼──────────────────────────────────────┐
│  Windows  (src/ui/)  and menu actions  (deck_manager.py)             │
│  • ask the user, show progress and results, save settings            │
└───────────────────────────────┬──────────────────────────────────────┘
                                │
┌───────────────────────────────▼──────────────────────────────────────┐
│  Logic  (src/)                                                       │
│  • synchronization   • note types, decks   • backups   • AI, images  │
└───────────────────────────────┬──────────────────────────────────────┘
                                │
┌───────────────────────────────▼──────────────────────────────────────┐
│  Access to what is outside of the add-on                             │
│  • compat.py: Qt and Anki's window     • anki_ops.py: collection     │
│  • config_manager.py: settings         • background.py: threads      │
└──────────────────────────────────────────────────────────────────────┘
```

**The add-on needs no other packages** than what Anki brings. `libs/` contains the libraries
that earlier versions added to `sys.path`. Nothing uses them any more, and they are not in
the packages.

**`src/compat.py` is the Qt/Anki gateway.** All Qt and Anki UI imports must go through
`compat.py` (which re-exports widgets and defines Qt6 enum constants), never directly
from `aqt`/`aqt.qt`. When you need a new Qt symbol, add it to `compat.py`.

**Dual-context imports.** Anki and the tests import `src/` as a package, so modules use
relative imports. Some older modules also have a fallback for importing them directly:

```python
try:
    from .debug import add_debug_message
except ImportError:  # pragma: no cover - direct import
    from debug import add_debug_message
```

It exists in `ankiweb_sync`, `backup_system`, `config_manager`, `deck_options`,
`styled_messages` and `sync_report`. Preserve this pattern when editing them.

## Project structure

```
sheets2anki/
├── __init__.py                 # Anki entry point, starts src/menu.py
├── config.json                 # Default settings (committed)
├── manifest.json               # Add-on metadata (version lives here + pyproject.toml)
├── meta.json                   # User settings + connected decks (gitignored; runtime)
├── user_files/                 # Copy of meta.json; survives updates (gitignored; runtime)
├── pyproject.toml              # Dependencies, and the limits of all quality checks
├── src/                        # All add-on logic (see module map below)
│   └── ui/                     # Windows and dialogs
├── libs/                       # Vendored libraries, no longer used — never edit or lint
├── tests/                      # pytest suite, which runs with the real Anki libraries
├── scripts/                    # Packaging, and the check of file lengths
├── tools/js-harnesses/         # Old card pages, replaced by tests/test_card_javascript.py
├── docs/                       # This guide, the changelog, and the AnkiWeb listing
└── .github/workflows/          # Checks for pull requests and releases, and once a month
```

### Facade modules

Several large modules were decomposed but keep a **back-compat facade** (the original
module re-exports the moved names), so `from .<module> import X` keeps working. When
grepping for a definition, the real code may live in another module:

| Facade | Code lives in |
| :--- | :--- |
| `utils.py` | `debug.py`, `deck_options.py`, `decks.py`, `naming.py`, `sheet_url.py` |
| `data_processor.py` | `sheet_url.py`, `remote_deck.py`, `cloze.py`, `note_sync.py` |
| `sync.py` | `sync_report.py` (the summary's HTML; `sync.py` itself has the steps of a sync) |
| `config_manager.py` | `ai_prompts.py` (the prompts; `config_manager.py` has the settings) |
| `templates_and_definitions.py` | `card_assets.py` (CSS/HTML/JS of the cards) |

New code imports from the module that has the definition.

## Module map

Each module starts with a docstring that says what it does and which rules it follows.

### Synchronization
- **`deck_manager.py`** — the menu actions: add, synchronize, disconnect
  (`syncDecksWithSelection()`, `addNewDeck()`, `removeRemoteDeck()`).
- **`sync.py`** — `syncDecks()`: the order of the steps, progress, and what happens if one
  of them fails.
- **`sheet_url.py`** — Google Sheets links, and downloads (`convert_edit_url_to_tsv()`,
  `download_tsv_data()`, `fetch_spreadsheet_title()`).
- **`remote_deck.py`** — from the TSV export to rows and tags (`RemoteDeck`,
  `getRemoteDeck()`).
- **`note_sync.py`** — `NoteSync`: creates, updates and removes the notes of one deck.
- **`row_identity.py`** — which notes belong to which rows, by what is in them: whether the
  user has numbered the rows again (`Identities`, `renumbered()`).
- **`blank_cards.py`** — suspends cards that have nothing to ask yet, and brings them back.
- **`cloze.py`** — recognizes cloze markup the way Anki does.
- **`sync_stats.py`**, **`sync_report.py`** — what happened, and the HTML of the summary.

### Anki's collection
- **`anki_ops.py`** — finds and removes decks, notes and cards **by id**. Never use Anki's
  search with deck or note type names, nor `col.decks.get(id)`: the first one treats `_`
  and `*` as wildcards, the second one returns the *Default* deck for an unknown id.
- **`decks.py`** — the local deck of a spreadsheet: connecting, finding, renaming.
- **`note_types.py`** — the note types of a deck: creating, finding, renaming, and updating
  their templates.
- **`note_type_marks.py`** — the marks in the note types that tell for which spreadsheet each
  was made.
- **`naming.py`** — builds and parses the names of note types, options groups and decks, and
  the keys of the notes.
- **`deck_options.py`**, **`options_groups.py`** — which options group (preset) each deck
  gets, and the groups themselves.
- **`student_manager.py`** — finds students in the spreadsheets, and removes their data.

### Settings and files
- **`config_manager.py`** — all settings and connected decks (`get_meta()` / `save_meta()`).
- **`meta_store.py`** — reads and writes `meta.json` safely; only for `config_manager.py`.
- **`paths.py`** — where the files of the add-on are.
- **`backup_system.py`** — creates, lists and restores backups.
- **`backup_settings.py`** — which settings a restore leads to; only calculations with
  dictionaries.
- **`backup_decks.py`** — exports the decks for a backup, and replaces the present ones with
  them.
- **`backup_import.py`** — imports them, and unites the restored notes with those that stayed.
- **`later_notes.py`** — finds out which decks and note types may be those of another
  spreadsheet by now, although a backup says otherwise.
- **`debug.py`** — the debug log.

### Cards and AI
- **`templates_and_definitions.py`** — the columns (`ALL_AVAILABLE_COLUMNS`,
  `REQUIRED_HEADERS`), and the templates of the cards.
- **`card_assets.py`** — CSS, HTML and JavaScript of the timer and the AI buttons.
- **`ai_requests.py`** — receives the messages of the AI buttons, and returns the answers.
- **`ai_service.py`** — calls Gemini, Claude and OpenAI.
- **`ai_prompts.py`** — the default prompts, by language.

### Other
- **`menu.py`** — the menu with its shortcuts, the hook for the cards, and the message for
  unexpected errors.
- **`second_copy.py`** — warns if the add-on is turned on twice, once from AnkiWeb and once
  from a file.
- **`background.py`** — runs downloads and other slow calls on a worker thread.
- **`ankiweb_sync.py`** — optional AnkiWeb sync at the end.
- **`image_processor.py`**, **`image_processor_script.py`** — the client of the Image
  Processor, and its Google Apps Script (see
  [`scripts/IMAGE_PROCESSOR_README.md`](../scripts/IMAGE_PROCESSOR_README.md)).
- **`compat.py`**, **`theme.py`**, **`styled_messages.py`** — the Qt/Anki gateway, colors
  and styles, and message boxes.
- **`screen_fit.py`** — keeps windows on the screen, and their buttons visible.

### Windows (`src/ui/`)
One module per dialog, and the parts they share: `option_dialog.py` (dialogs with one choice
out of a few), `deck_list.py` (lists of connected decks), `scroll_safe.py` (input fields that
the mouse wheel does not change), `after_saving.py`, `secret_input.py`. Modules in `src/ui/`
import siblings one level up (`from ..compat import …`).

For a new dialog:

- Put it together with `screen_fit.fill_dialog()`, and set its size with
  `resize_within_screen()`. On a small screen, its contents scroll then, and the buttons stay
  visible.
- Call `setDefault(True)` for the main button. If it is inside another widget, and not put
  into the window directly as `fill_dialog()` does, wait until that widget is in the window:
  otherwise Qt forgets it, and Enter presses the first button.
- Use `ScrollSafeComboBox` and `ScrollSafeSpinBox` instead of `QComboBox` and `QSpinBox`: the
  mouse wheel would change their value while the user scrolls the window.
- Do not call `setAutoDefault(False)`: Enter would then press the main button even if another
  one has the focus. (The only exception is the button that cancels a running sync, which
  Enter must not press.)
- Add it to `DIALOGS` in `tests/test_ui_instantiate_smoke.py`, and to `MAIN_BUTTONS` in
  `tests/test_keyboard.py`. The tests then check its size, its buttons, and what Enter does.

## Sync data flow

`deck_manager.syncDecksWithSelection()` → `sync.syncDecks()` orchestrates everything:

1. **Ask** before the data of students who were disabled is deleted, if the user turned
   that on. Declining ends the sync, and changes nothing.
2. **Back up**, if automatic backups are on. If that fails, the user decides whether to go
   on.
3. **Prepare:** correct which decks and note types belong to which spreadsheet, update the
   card templates, and remove the data from step 1.
4. **For each deck:**
   1. The Image Processor turns new images into links, if it is on.
   2. The **edit URL** becomes a TSV export URL (`.../export?format=tsv`), and is downloaded
      on a worker thread. `sheet_url.py` only talks to Google.
   3. `remote_deck.getRemoteDeck()` turns the TSV into a `RemoteDeck`.
   4. If the title of the spreadsheet changed, the deck and its note types follow
      (`decks.apply_remote_title()`).
   5. `note_sync.NoteSync` creates, updates and deletes notes.
5. **Finish:** remove subdecks that became empty, and apply the deck options.
6. **Show the summary**, then sync with AnkiWeb, if the user turned that on.

A deck that fails is reported, and the others go on.

### What a sync may touch

This is the most important rule of the code, because breaking it costs users their review
history:

- **Notes are found by their note type and their `ID` field**, never by the names of decks
  or note types. The ids of the note types are stored for each connected deck. The local deck
  is found by its id, too. If there is none with that id, the notes in the others tell which
  one it is (`decks.ensure_local_deck()`), before a new one is created.
- **Notes of other note types are never changed or deleted.** They belong to the user, or to
  another spreadsheet. The same is true for notes the user made with a note type of the
  add-on: their ID does not start with the name of a student.
- **A card that has nothing to ask is suspended.** The user may prepare rows that are already
  marked, but have no question yet. They get notes like all others, because all notes together
  tell which spreadsheet or tab a deck belongs to. But their cards would be blank, so
  `blank_cards.py` suspends them until there is a question. Without one, a card can still ask
  about a concept, a subtopic or a topic, because its front shows these, too, but only if the
  back has an answer or another text about it. What only sorts the cards does not count, nor
  does the column `SANITY CHECK`.
  - Anki keeps a mark in these cards, in their `custom_data`. So every computer knows that it
    was the add-on that has suspended them. Cards without the mark were suspended by the user,
    and never come back on their own. If the user brings a blank card back, the next sync
    suspends it again. Nothing tells if they suspend one that already has the mark, for
    example together with its whole deck. Once it has a question, it comes up like the card of
    a new row.
  - A card that already has reviews keeps them. The summary names such notes, and those that
    had a question before: the user may have deleted it by mistake, or miss the card. For the
    same reason, a cloze note without a question stays one, whatever else is in its row
    (`NoteSync._without_losing_cards()`). With another note type, it would only keep one of
    its cards. Until then, all are suspended: a concept is no question for them, because
    without clozes, Anki only shows an error. So if the new question has fewer clozes, the
    cards of the others stay suspended. If it only has others, the card with most reviews goes
    on with the first one, or the best of those that the user has not suspended.
  - Version 3.0.3 also made cloze notes of rows that only have clozes in their `ANSWER`. These
    do not wait for a question: they become basic notes, and may ask about a concept.
  - Cards of card types that the user has added are left alone, and so are reverse cards: they
    have a question of their own.
- **A note is deleted if its row is gone.** If the row is just not marked for
  synchronization any more, the note stays, also if a row of another student has the same ID.
  If the row lost the name of the student or its `REVERSE`, or if the user disabled the
  student, the note is only deleted if automatic removal is turned on
  (`NoteSync._why_outdated()`). For disabled students, there is always a question first,
  which names them.
- **Cards that the user moved** out of the add-on's decks are updated where they are, and
  stay even if their row is deleted. Then the note gets the tag `sheets2anki::kept` (see
  below). Those that were moved to another subdeck of the same deck go back once their row
  changes, but not if that is only what the user thinks of it (`SANITY CHECK`).
- **A note in the deck comes before one elsewhere** with the same ID. If most notes of a
  student are in both places, the user did not move them. They are most likely from another
  spreadsheet with the same title, such as the one of last year: older versions used the same
  note types for both. So they are left alone, unless one has the question of its row
  (`NoteSync._elsewhere()`). This is only examined once for each note type, and stored as
  `unclear_notes`: all other notes stay ours, wherever the user moves them. But after a restore
  on any computer, there may be more notes of another spreadsheet. The note type tells that (see
  the marks below). If nothing was unclear before, it is examined again. Else its notes in the
  decks of other spreadsheets only go on with a row that has their question.
- **A row may move to another spreadsheet**, and the user may move its note along. So a row
  goes on with any note in its deck that has its ID and its question. But if the note type is
  marked for another spreadsheet, this only counts if the row has no note of its own: the
  other one may be a copy, whose deck the user has put below this one.
- **If a question gets its first cloze**, or loses its last one, the existing note changes
  its type. It is not created again.
- **A new note type must not cost any cards.** A note also gets another one if its present one
  belongs to another spreadsheet or tab, for example because version 3.0.3 used it for both.
  Then Anki deletes the cards of all card types that the new one lacks. So if the user has added
  some to the present one, the note gets a copy of that (`DeckNoteTypes._id_for()` and
  `copy_model()`). Only between clozes and other questions this is not possible: Anki allows no
  other card types in a note type for clozes.
- **The note types have marks.** Each computer has settings of its own, and they may get
  lost, but AnkiWeb gives all of them the same collection. So the add-on also stores in its
  note types for which spreadsheet, tab, student and kind each was made
  (`note_type_marks.py`). That comes before everything that the settings, the names and the
  questions tell, and corrects the settings before each sync (`decks.apply_marks()`). A
  note type that version 3.0.3 made gets its mark after the first sync, if all of its notes
  are from the spreadsheet. Backups contain the marks, too: a mark that a note type only got
  later says nothing about the notes that a restore brings back. So the restore removes it, and
  leaves a sign for the other computers instead (`note_type_marks.flag_restored()`).
- **A link may not name its tab.** Then it leads to the first one, maybe the same that another
  link names. When the user connects such a spreadsheet, both are downloaded
  (`decks.tabs_in_doubt()`). If they have the same rows, they are the same tab, and it goes on
  with its deck. If not, it gets a deck of its own. But the user may have put another tab in
  front since then, or moved the rows to another one. So the questions of the notes count, too
  (`decks._led_elsewhere()` and `decks._fits()`). Notes that the user refused to delete, or has
  moved out of the deck, may be from rows that were gone long before. So the others tell first
  (`decks._evidence()`). If these come from both tabs, all notes tell which one fits better:
  the right one also has the rows of those that the user kept. What the settings remember of a
  tab proves nothing if neither its deck nor a note is left (`decks._is_here()`): the user may
  have deleted them on another computer, and added the tab again with the other kind of link.
  If the tab has the same rows as the one in front, but the notes have other questions, only
  the user knows whether it is the same tab, and the window tells them what to do
  (`decks.deck_with_other_questions()`). If there is no reply for one of the two tabs, only the
  questions tell, and the window says so. If the rows of the former deck are back before the
  first sync of the new one, the sync cannot tell either that it is the same tab. Then it
  creates new notes, and says that another deck has the same ones
  (`NoteSync._report_copies()`).
- **All computers use the same tab.** One of them may go on with a copy of the tab, while the
  link on another one names none. If that one still used the first tab, it would delete the
  notes for new rows of the copy. So if the link here names no tab, a sync uses the one that the
  marks of most notes in the deck name (`decks.choose_tab()`). In the settings, `sheet_gid` is
  the tab in the link, and `followed_gid` the one that the marks name instead. If that changes,
  the user is asked before the next deletion in the deck: the notes for some rows may only be
  gone because it is another tab. They are asked, too, if the link here names a tab, but the
  one on the computer that marked the notes does not. That tab, and not the link, also tells
  which note types belong to the deck (`note_types.register_marked()`). If the settings
  remember two tabs of the spreadsheet, a mark that names none proves nothing: the note type
  stays with the tab that has it.
- **A name is no proof.** A deck or note type with the right name that is neither registered
  nor marked is only taken over if its notes come from the spreadsheet: at least half of them
  must have an ID and a question that are in it (`RemoteDeck.is_source_of()`). This is judged
  for each student. The notes that the user kept when their rows were gone (see below) only
  tell what was in it before. So first the others are judged, and then all together. Notes that
  seem to come from another spreadsheet stay as they are, the rows get notes of their own, and
  the user is told.
- **What version 3.0.3 registered is no proof, either.** After every sync, it registered the
  note types of all cards directly in the local deck. But the add-on only puts cards into
  subdecks, five levels below, so these are cards that the user moved there, maybe from the
  deck of another spreadsheet. Before anything relies on them (a sync, a restore, connecting
  or disconnecting a spreadsheet), `decks.check_note_types()` forgets these note types. Then,
  the questions tell whose the notes are. A spreadsheet that it connected, but never
  synchronized, only has its deck because of the title. So the next sync looks for the right
  one.

### Protection against mistakes in the spreadsheet

- A sheet without any valid row deletes nothing, since it is more likely to be a mistake or
  a failed download.
- **The review history belongs to the question.** So the add-on asks before that of many notes
  ends up with other ones, and if the answer is "no", nothing in the deck changes
  (`NoteSync._may_replace()`). There are five cases:
  - At least 3 questions only have other IDs now (`row_identity.renumbered()`): the user has
    numbered the rows again, for example after they inserted one in the middle, or uses copies
    of the rows with new IDs, for example because a student gets rows of their own. This
    includes rows that are not synchronized any more, or are for another student now. Their
    notes stay in Anki, but a new row that has their former ID would change them. If no row
    does that, and the student gets new notes for none of the questions, or only for one or two
    of many, nobody is asked: then the user may only have deleted rows whose questions are also
    in a draft, or the next unit of a course repeats some words of the last one.
  - At least 3 notes would get the question of another note that is in another deck
    (`NoteSync._of_other_notes()`). The rows may be those of an earlier unit of a course: the
    user has moved its notes to a deck of their own, or a restored backup has put them next to
    the present ones.
  - At least 3 notes would get the question of another row with their ID, although their own
    one is still in the spreadsheet (`row_identity.beside_their_rows()`). Perhaps the user has
    numbered the rows of the next unit from 1 again, and those of the last one are not marked
    for synchronization any more, or are for another student now.
  - Of at least 10 questions, almost none is still there: fewer than a tenth, or only one,
    because all tabs may begin with the same example. And most rows that have a note have
    another question (`RemoteDeck.is_unrelated_to()`). Perhaps another tab is the first one
    now, and the link does not name any. If it does not, 3 questions are enough, or 4 if one of
    them is left.
  - More than 2 notes are about to be deleted, almost none of all questions is still there,
    but there are new rows, and the link names no tab (`NoteSync._has_other_rows()`). If it
    does, the user has replaced the rows, and is only asked before the old notes are deleted.

  Several rows may have the same question, such as "Definition?" for each concept. In the
  first three cases, and when the sync looks for the note of a row, these tell them apart, in
  this order (`row_identity.Identities`):
  1. An answer that no other card has, or the text with its clozes. Then nothing else matters.
     The concept or the topic may only be a number, such as "Lesson 3", which changes together
     with the IDs if the user inserts a lesson. But an answer that several rows have, or one
     like "yes" or "true", proves nothing.
  2. The other texts on the back, if each of these rows has different ones. But if other cards
     have them now, they are only something like the number of the row or of the lesson.
  3. What a row is about: the concept, or else the subtopic or the topic.
  4. Everything else in it, except `SANITY CHECK`: that only tells what the user thinks of the
     row. Versions up to 3.1.0 ignored this column of the template, so many notes do not have
     its text yet. For the same reason, it does not count when the sync chooses which of several
     notes with the same ID goes on (`note_sync._fitness()`), nor when a restore looks for
     unchanged copies of a note, if only one of both has a text there
     (`backup_decks._Card.is_unchanged_copy()`).

  Any of these may be another one now, for example because the user has filled in a column. So
  the add-on compares all rows that still have the answer, the texts on the back or the concept
  of a note (`row_identity._Places`). The one with its ID is its own, unless another one
  certainly is. If the rows of a finished unit still exist, those of the next one that have the
  same answers are other cards. But the user may also have copied the unit, with a topic of its
  own. Then almost all of its rows are there again. If it only has a few, and other cards have
  their questions, too, almost all rows that are new have to be such copies
  (`row_identity._are_copied()`).

  The student may only have one row with such a question at a time. So one that asks the same
  about something else, with another answer, is another card, too. But if the topics of some
  rows are others now, and almost all of these rows still have their answers, the user has
  only given the topics other names (`row_identity.with_other_topics()`). A few answers like
  "yes" only tell that if the former rows are gone. Whose a whole deck is, and whether another
  tab is the first one now, only the questions tell: the user may have changed all answers.

  The user may also have corrected some rows, and kept their former versions as drafts, or for
  another student. So if a row has another question now, but still the answer, or the other
  way round, and this tells it from the other rows of the student, it still counts as the one
  of its note. But if there are more such notes than those that still fit their rows, these
  may be other cards, such as the same words in another language. If most of them shared the
  question with others, their answers tell whether they still are the same cards
  (`row_identity._with_corrected_texts()`). And if only the answers are others, and the concept
  has a name, the user has corrected them. If it only is a number, there may be a new lesson.

  Each student only has the rows with their name. The others may have rows of their own with
  the same questions, and even with the same IDs, and some rows may be drafts. So these only
  tell something if the student has none with the same content any more. And if the student
  still has at least half of the questions that are in the rows of others, too, the user has
  only corrected the rest.

  Some notes stay as they are although no row asks for them: the user has moved them to
  another deck, or their row lost the name of the student. They may be outdated for long, so
  they only count here if no other note has the question of its row. Those that have the tag
  `sheets2anki::kept` (see below) never do. And if notes are where the add-on puts them, but in
  another deck, another computer may have made them for another tab, with note types of its
  own. So they do not vouch for the notes in this deck, unless it has some with these, too:
  then the user has only moved a subdeck. Notes that are only known by their questions do not
  vouch for the others either (`NoteSync._witnesses()`): they may be those of an earlier unit.

  All of this cannot tell everything. The add-on asks in vain if other rows get the answers of
  many notes, for example because all atomic numbers in the spreadsheet were one too high. Or
  if the user corrects most questions of one student, or most answers in numbered lessons,
  while the others still have the former ones. Then "SYNCHRONIZE ANYWAY" is right, and the
  question says so. And it does not ask if nothing tells the rows apart, for example if all
  answers are like "yes", and only the number of the lesson changes. Or if there was only one
  lesson, and the next one gets its questions and IDs: then the user may just have corrected
  the answers.
- If at least 10 notes and 30 % of a deck are about to be deleted, or more than 2 and almost
  none is left, the add-on asks first (`note_sync.is_mass_deletion()`). Those that the user
  moved to other decks do not count for this. After a "no" to this or to one of the questions
  above, it asks before every deletion in this deck until there is nothing left to delete. This
  is stored as `deletion_declined`.
- **The notes that the user kept get the tag `sheets2anki::kept`** (`KEPT_TAG`). It is in the
  collection, so other computers ask before they delete them, too, and so does this one if its
  settings are lost. New rows often get the number of a deleted one. So a row that has the ID
  of such a note, but another question, gets a note of its own. If the row is back with the
  same question, the note goes on, and loses the tag (`row_identity.of_other_rows()`). But if
  other rows ask the same, the row must also be about the same concept, and have the answer of
  the note. Otherwise, these must be true for at least half of the notes with this question,
  or about this concept: then the user has only corrected the others. The concepts may also
  have other names now. But two of them may have the same answer, such as the same treatment.
  So this must be so for at least 3, with different answers, or for at least 8 different
  answers. One like "yes" tells nothing: such a note goes on if the others about its concept
  do. If in doubt, the row gets a note of its own: that does no harm, while the reviews of a
  note must not go on with another card. Notes that the user had moved to another deck before
  their row was deleted get the tag, too, although nobody asked about them.
- **The rows of kept notes may be in another tab now.** If the user connects that one instead
  (only one of a spreadsheet can be connected at a time), and it gets a deck of its own, the
  notes go on there with their review history (`NoteSync._kept_in_other_tabs()`). They get the
  note types of that tab, which AnkiWeb cannot merge. If the user had synchronized that tab
  before, its rows have new notes already. A kept one takes the place of such a note
  (`NoteSync._go_on_with_kept()`), unless the user has studied or changed it since, or has made
  a copy of it. Then all stay. A row that has the same question and answer, but another ID,
  gets a new note, too, and so does one whose question was corrected. The summary tells about
  all of these (`NoteSync._report_left_behind()` and `_corrected_in_this_tab()`). All other
  notes stay with the tab they came from. If the new tab has rows of these, too, the window
  says that their questions start from zero (`decks.deck_with_same_questions()`).
- It also asks if the notes may be those of another spreadsheet, or a copy that the user made
  of a note: if a sync wants to delete notes whose note type this version has not examined
  before, if a tab only got its deck because of the questions, or if several notes with one ID
  have different questions. And it asks if the questions of at least 3 of them are still in
  rows that are not synchronized (`NoteSync._have_other_ids()`): these may only have other IDs.
- A page that is not a TSV export with the required columns is an error, not an empty deck.

## Column model & note keying

- **Columns** are centralized in `templates_and_definitions.py`:
  **25 available columns** (`ALL_AVAILABLE_COLUMNS`), of which **3 are required
  headers** (`REQUIRED_HEADERS = ID, QUESTION, ANSWER`). `ID` is the stable per-row key
  — never regenerate it. The template spells `SANITY CHECK` with other signs than the field in
  Anki. So `parse_tsv_data()` ignores the signs in this name.
- **Multi-student.** The `STUDENTS` column duplicates a row into per-student subdecks.
  Notes are matched/tracked by a composite **`{student}_{note_id}`** key, with `_REV` at
  the end for reverse notes. The `[MISSING_STUDENT]` and other `[MISSING_*]` sentinels are
  real values. An underscore in a name or ID can make a key ambiguous:
  `naming.split_key()` lists all ways to read it. If several rows lead to the same key, the
  last one counts.
- **Note types (models)** are created dynamically, one set per
  `Sheets2Anki - {deck} - {student} - Basic|Cloze|Reverse` (`note_types.DeckNoteTypes`).
  Names may contain ` - ` themselves, so only `naming.py` builds and parses them.
- **Cloze** cards are detected from `{{c1::…}}` in `QUESTION` (`cloze.has_cloze_deletion()`).
- **Deck hierarchy:**
  `Sheets2Anki::{deck}::{student}::{importance}::{topic}::{subtopic}::{concept}`.
- **Tags:** hierarchical `sheets2anki::…` derived from the categorization columns, and
  `sheets2anki::kept` (see above). All other tags of a note belong to the user, and stay.

> **AnkiWeb:** changing the type of a note, deleting a note type or an options group, and
> adding fields to a note type force Anki into a one-way sync, in which one side is lost.
> Creating and renaming note types, and changing templates, do not. If a change of yours can
> cause this, tell the user (`ankiweb_sync.one_way_sync_warning()` before it, or
> `one_way_sync_notice()` after it). A full restore causes it on purpose, like Anki itself
> when it opens a backup: Anki does not tell AnkiWeb twice that a card was deleted, so merging
> would fail once a restored card is deleted again.

## Card-side features & the AI layer

`templates_and_definitions.py` / `card_assets.py` hold the CSS/JS rendered into card
HTML: the study **timer** and the **AI Help / AI Ask / AI Checker** buttons. The AI
layer has two execution paths:

- **Desktop:** card JS calls `pycmd(...)` → `ai_requests.on_js_message()`
  (`sheets2anki_ai_help/ask/checker:` messages) → `ai_service.call_ai_api()` on a worker
  thread → the card shows the answer.
- **Phones / Web (AnkiMobile, AnkiDroid, AnkiWeb):** the add-on does not run there, so the
  JS calls the provider directly, with the settings embedded into the template
  (`AI_HELP_JS_MOBILE_TEMPLATE`). This includes the API key, and only happens if the user
  enabled mobile support.

Both scripts are made of the same parts. `AI_HELP_JS_DESKTOP` is `_AI_JS_CORE` (buttons,
window, display of the answer), `_AI_JS_ADD_ON`, `_AI_JS_SEND_DESKTOP` and `_AI_JS_START`.
`AI_HELP_JS_MOBILE_TEMPLATE` has `_AI_JS_PROVIDERS` and `_AI_JS_SEND_MOBILE` instead of
`_AI_JS_SEND_DESKTOP`. So only the calls to the providers exist twice, in JavaScript and in
`ai_service.py`: **change both**. The tests check that both send the same requests.

The answer of an AI is not trusted: `copySafely()` only keeps harmless elements and
attributes, and no images, which would tell other servers what is on the card. MathJax only
gets the formulas that `copySafely()` puts into elements of the class `ai-formula`, and only
if they contain none of the commands in `UNSAFE_TEX`, which could set links or styles.

> **Card-JS changes are render-sensitive.** The scripts are part of card templates, where
> `{{` starts a field and `</script>` ends the script. `test_card_javascript.py` runs the
> rendered cards in Anki's web engine, on a computer and on a phone.

## Configuration: config.json vs meta.json

- **`config.json`** (committed) — default settings only. They are the same as
  `config_manager.DEFAULT_CONFIG`; a test compares them.
- **`meta.json`** (gitignored, auto-created by Anki in the add-on dir) — **the source of
  truth** for user settings and all connected remote decks. Anki keeps data of its own in
  this file, too. The sections of the add-on are `config` and `students` (settings), `decks`
  and `disconnected_decks` (with their local decks and note types), and `options_groups`.

A spreadsheet is connected with one of its tabs. So the keys of `decks` are the ids of the
spreadsheets, while `disconnected_decks` remembers every other tab that was ever connected
(`config_manager.tab_key()`), and what belongs to it in Anki. If the user connects it again,
it goes on with that.

Both are managed *exclusively* through `config_manager.py` (`get_meta()` /
`save_meta()`). Never read or write these files directly from other modules.

- Change only the settings you own, on a freshly read `meta`: `update_settings()` and
  `update_deck_info()` do that. Writing back a copy that was read earlier undoes what other
  steps stored in the meantime.
- Losing `meta.json` means losing the connection between notes and rows. So
  `meta_store.py` replaces it atomically, and never overwrites a damaged file with defaults
  (`MetaStoreError`). It also keeps a copy of the last good version,
  `user_files/meta.json.bak`, and goes back to it if the file is damaged or no longer has the
  data of the add-on. To start from scratch, delete both.
- A new setting needs a default in both places. If it is a key or a password, also add it to
  `SECRET_SETTINGS`, so that backups leave it out.

Two settings are in no window. To change them, close Anki and edit `meta.json`, section
`config`. Both are whole numbers: `sync_timeout_seconds` is how long the add-on waits for a
spreadsheet, and `max_sync_retries` how often it tries to download it.

## Backups

A backup is a ZIP file (`backup_system.py`). A simple one has the settings and the list of
connected decks. A complete one also has all cards below the deck "Sheets2Anki", and those in
the decks of all known spreadsheets, wherever these decks are, and even if they were
disconnected. It also has the cards of these spreadsheets that the user moved to other decks.
No backup contains the `SECRET_SETTINGS`. But while mobile support is turned on, the key of
the AI is a part of the card templates, and so of complete backups.

A restore either succeeds, or changes nothing: a full one is a single transaction, and the
settings are put back if it fails (`config_manager.undone_on_failure()`).

- A full restore replaces the deck "Sheets2Anki" and the decks of the spreadsheets. Cards that
  the add-on created since then for the same spreadsheets are deleted, because the next sync
  creates them again (`backup_decks._new_cards()`). The user is told how many there are, since
  a restore cannot know whether their rows are still marked for sync.
- All other cards that are not in the backup stay: those of the user, with the copies in which
  they changed any text or added a tag, and the card types they added, those of students that
  the backup turns off, and those that a backup of an older version left out. So do those of a
  spreadsheet that the settings do not know, for example because it was connected on another
  computer: it may be a copy with the same rows, but the marks of its note types tell that it
  is another one (`Marks.of_unknown()`). If one card of a new note or of a copy stays, for
  example because the user moved it to another deck, all of them do: a sync only creates whole
  notes. The user is told how many there are, too.
- Notes that are only in other decks of the user keep their content, tags and history, even if
  the backup has them. If they do not exist any more, they come back.
- So the backup may have notes that still exist, because some of their cards stay. Anki's
  importer is not made for that: it leaves out cards whose number is taken, and creates new
  ones where the backup has some with a history. So `backup_import.py` lets it take all notes in
  the backup for new ones, and then unites each with the one that stayed. This one gets back the
  cards that it lacks, and the content, unless it is only in other decks of the user. If the
  user wrote something into a field of their own that was empty in the backup, it stays. If the
  note has another note type now, because its question got or lost its clozes, it stays as it is.
  In the end, all of them get a card of each card type that the user added since, or that is
  back. Anki does so, too, but in the middle of the import, where they would be taken for those
  in the backup.
- The note types of the user do not change. If they removed a field or a card type since the
  backup, Anki would put it back, for their notes in all decks. In this case, the restored notes
  get a second note type instead, whose name ends with "+". If the backup comes from another
  computer, Anki may also take over the design from there, and the names of the note type, its
  fields and its card types. This is undone.
- Anki can only tell what is in a package by importing it. So a full restore imports it, looks
  for cards that would be lost, and starts again without touching those
  (`backup_decks.replace_decks()`).
- Anki imports into the decks that have the names in the package. So the local decks get these
  names first, and others with such a name get another one for the time being. After that, a
  name that two decks want stays with the deck of the user. If both belong to spreadsheets, the
  restored deck gets it.
- The local decks keep their ids (`backup_decks._decks_that_go_on()`): that is how the settings
  of other computers with the same collection know them. Their names, options and texts are those
  in the backup, also if a sync has gone on with a deck of the user's own since then, because it
  had the only notes that were left. The cards of the user stay in it.
- Spreadsheets that were connected since then stay connected, also if only the settings are
  restored. No two of them ever share a deck.
- What only the backup tells about a deck or a note type may not be true any more: version 3.0.3
  gave those of a disconnected spreadsheet to the next one with the same title. If all notes
  they have are marked for another spreadsheet, or were created since the backup, the restore
  leaves it to the next sync to find out whose they are, by their questions (`later_notes.py`).
- The backup may have notes of a spreadsheet that its settings do not know: it was only
  connected on another computer then, or version 3.0.3 had forgotten it. If it is connected now,
  there has to be a proof that these notes are the present ones: a mark in the backup, or the
  questions, if at least half of them are the same. Otherwise, all notes whose questions are
  others now exist twice, and the next sync goes on with the present ones
  (`backup_decks._same_in_backup()`). If the user has renamed its deck since, the notes come
  back into one with the old name, and the next sync goes on with that one
  (`backup_decks._remove_empty_decks()`).
- A spreadsheet is connected with the link it had then. If that names another tab than the
  one before, the user is told. But if its deck went on with another tab since the backup, such
  as a copy, the spreadsheet keeps the present link (`backup_settings.with_present_tabs()`): the
  notes are those of that tab now, and the one in the backup may be outdated or deleted. The
  user is told so.
- If the link names no tab, it may have led to another one when the backup was made. So the
  decks, the note types and their marks tell which one it was
  (`backup_settings.tell_tabs_apart()`). If it is not the present one, both keep their decks.
- If the deck in the backup does not exist here, only the notes can tell whether a spreadsheet
  has other rows now, such as those of the next unit. If fewer than a tenth of them are the
  same, or have the same questions, or if only one does, both decks are next to each other
  afterwards, with all cards (`backup_decks._compare_with_backup()`). The user is told so. Then
  neither a mark in the backup nor a question that both have tells that the restored notes are
  the present ones. A question is still the same if only its format, the case of its first
  letter or the punctuation at its end has changed (`backup_decks._plain()`). But if the present
  notes are in the deck that the backup has, they are replaced: the user may want to go back
  because it was a mistake to replace the rows. Only those stay there that no sync creates
  again, such as the ones that a former restore has brought back.
- The present deck may also have notes that the backup has: the user refused to delete them
  when their rows were gone, or moved them there. These go back into the restored deck. If they
  were created again in the meantime, the restored ones replace them, unless the user has
  changed them (`backup_decks._keep_apart()`).
- A deck in the backup may have the name of a present one with the notes of another unit: a
  former restore has set this one aside, this restore is about to do so, or another computer
  had made the deck, and the settings in the backup do not know it. Anki would put both units
  into one deck. So after the import, the restore compares the notes of decks with the same
  name, and starts again with these decks kept apart (`backup_decks._mixed_decks()`). But a deck
  in which the user has put cards of their own keeps its name.
- A sync may have gone on with a deck that the same tab had under the other kind of link. If the
  link that is connected now had no deck when the backup was made, this deck gets its former
  link back first (`backup_settings.with_former_links()`). Otherwise, its notes would count as
  those of another tab than the ones in the backup, and all of them would exist twice.
- A sync may have gone on with another deck since the backup was made (see the next point). If
  the former one is still here, or the backup has both, the restore goes back to the former
  one, and sets the present one aside, as that sync did (`backup_decks._go_back()`). What the
  backup does not have of the present one stays in it. Otherwise, the notes of two units would
  end up in one deck. If the backup only has notes of the present one because the user had
  moved them out of the former one, both are for the same rows, so the present one is replaced.
- The restore cannot know which of two such decks is right. The backup may be from a computer
  that was ahead, or the user may put the former rows back. So the present one stays connected
  at first, but a sync goes on with the other one if more of the rows are from there, and fewer
  than half of the present one's questions are left (`decks._go_on_with_fitting_deck()`), not
  counting the notes that the user kept when their rows were gone.
  Nothing has to be asked, because the notes keep their questions, also if the user has moved
  one of these decks into the other one, or all cards to one of them. If the present one was
  deleted, or if the rows are in another tab or a copy of the spreadsheet, they lead to the
  restored one, too, whatever its name is (`decks._deck_with_notes_of()`): its note types have
  no mark, but a sign that they are restored. If only a few of its rows are there, they get new
  notes, and the summary says that there is another deck with these questions.
- In two cases, more stays than should, but nothing is lost. If a spreadsheet was connected, but
  not synchronized since, no note types are registered for it yet. So its cards count as the
  user's own, and may end up in the restored deck. And if the computers use both kinds of links
  for a tab, there may be a deck for each of them. Then the next sync may go on with the new
  cards in one of these instead of the restored ones. Once the user deletes that deck, it goes on
  with the restored one.
- Options groups that still exist keep their values, as whenever Anki imports a package: other
  decks of the user may have the same ones.
- The settings take effect in the cards at once. There is one exception: mobile support stays
  off if it would write a key into the cards that is not in them now.
- Anki's "Undo" would only bring back the decks, but not the settings that belong to them. So
  a restore clears it. Instead, the add-on creates a safety backup first. It has everything
  that is about to be replaced.

## Development setup

Tooling is managed with [uv](https://docs.astral.sh/uv/) (`uv.lock`; Python 3.13 pinned
in `.python-version`):

```bash
uv sync --extra dev          # or: pip install -e ".[dev]"
source .venv/bin/activate    # Windows: .venv\Scripts\activate
```

All commands in this guide need this environment. Instead of activating it, you can also
put `uv run` before them.

To run the add-on inside Anki, link the repository into Anki's folder for add-ons:

```bash
# Linux
ln -s "$PWD" ~/.local/share/Anki2/addons21/sheets2anki_dev
# macOS
ln -s "$PWD" ~/Library/"Application Support"/Anki2/addons21/sheets2anki_dev
# Windows (Command Prompt)
mklink /J "%APPDATA%\Anki2\addons21\sheets2anki_dev" "%CD%"
```

- All profiles share the add-ons. If Sheets2Anki is installed, disable it in
  `Tools → Add-ons`: with two copies, no shortcut works. The add-on warns you if you forget it.
- Use a profile of its own, with cards you can afford to lose.
- In the repository, `IS_DEVELOPMENT_MODE` adds **Import Test Deck** (`Ctrl+Shift+Y`) to the
  menu, which connects the public template.

## Testing

The tests use the **real Anki libraries**, a real collection and real Qt dialogs. Only the
network, the main window and the user are replaced. `tests/conftest.py` registers `src` as a
package and provides the fixtures.

```bash
python tests/run_tests.py                  # all tests
python tests/run_tests.py --unit           # only @pytest.mark.unit
python tests/run_tests.py --fast           # without the tests in the web engine
python tests/run_tests.py --coverage       # coverage report → htmlcov/
python tests/run_tests.py --file core_logic --function test_duplicate_ids_detected
python tests/run_tests.py --info           # what each test file is about
```

`python -m pytest` works, too. The configuration is in `pyproject.toml`,
`[tool.pytest.ini_options]`. See [`tests/README.md`](../tests/README.md) for the fixtures
and how to write tests.

## Quality checks

The CI ([`.github/workflows/ci.yml`](../.github/workflows/ci.yml)) runs for every pull
request, every merge into `main`, and every release:

| Job | Checks |
| :--- | :--- |
| Tests and coverage | All tests, on Linux; at least 95 % of `src/` and `scripts/` are covered. |
| Tests on Windows | All tests again. A release does not wait for them. |
| Tests on macOS | The same, but only if you start the CI by hand: `Actions → CI → Run workflow`. GitHub often has no free Mac, and cancels the job after 15 minutes. `Re-run failed jobs` starts it again. |
| Lint, complexity, file length and types | `ruff` (with a cyclomatic complexity of at most 10), `black`, `check_loc.py` (at most 3000 lines per file), `mypy`. |
| Packages | Both packages can be built and are valid. |
| Attach the packages to the release | Only for releases, after the others: the tag is the version, and the packages are attached. |

All limits are in `pyproject.toml`. [`CONTRIBUTING.md`](../CONTRIBUTING.md#checks) lists the
commands to run the checks yourself.

The CI always uses the version of Anki in `uv.lock`. So
[`newest-anki.yml`](../.github/workflows/newest-anki.yml) runs all tests with the newest one
once a month, and opens an issue if they fail.
[`tests/README.md`](../tests/README.md#with-the-newest-anki) explains how to do the same on
your computer, and what to do if GitHub turns the monthly run off.

## Building & packaging

```bash
python scripts/build_packages.py        # interactive menu
python scripts/build_packages.py both   # or: ankiweb, standalone
python scripts/validate_packages.py build/sheets2anki.ankiaddon
```

This produces `build/*.ankiaddon` ZIPs. AnkiWeb requires files at the **ZIP root** (no parent
folder), a valid `manifest.json`, and **no `__pycache__`/`.pyc`**. The packages contain a
fixed list of files, and are checked after they are built. The AnkiWeb variant has a manifest
with the mandatory fields and the version; the standalone has the full manifest. See
[`scripts/README.md`](../scripts/README.md) for details, and for how to release a version.

**Two copies.** Anki installs the package from AnkiWeb into the folder `271833721`, and the
standalone into `sheets2anki`. For Anki, these are two add-ons. So the manifest of the
standalone names the other one in `conflicts`: when you install one of them, Anki turns the
other one off, whichever was there first. If both are on, the next update of one of them does
that, too. The package for AnkiWeb has no `conflicts`: with an automatic update, it would turn
off standalone copies of earlier versions, which may have the settings of the user. So both
stay on if it is installed next to such a copy, and also if the user turns the second one on
again. Anki says nothing then. That is why the add-on itself looks for a second copy when a
profile is opened (`second_copy.py`).

> **`IS_DEVELOPMENT_MODE`** is defined `True` in `templates_and_definitions.py` and is
> left `True` in the repo. The build script rewrites it to `False` in the packaged copy.

## Debugging

While **Debug Mode** is on (`Ctrl+Shift+L`), the add-on writes a log to
**`debug_sheets2anki.log`** in the add-on directory. The same window shows it. Emit messages
through `src/debug.py`:

```python
from .debug import add_debug_message
add_debug_message("Deck renamed", "DECKS")
```

`debug.redact()` hides the ids of spreadsheets, and API keys in web addresses, so that users
can share the log. Do not log anything else that is secret. When the log reaches 5 MB, it is
renamed to `debug_sheets2anki.log.old`, and a new one starts.

## Conventions

- **Qt6 only.** Import Qt/Anki symbols through `compat.py`; do not reintroduce Qt5
  fallbacks or version-detection.
- **Dual-import pattern**: preserve it where it exists (see above).
- **The main thread owns Anki's collection.** Only pure functions run on worker threads, and
  the network is only accessed there (`background.py`).
- **Report failures.** An error must not be swallowed, nor be reported as a success. The
  menu shows what a module raises.
- **Text from outside is not HTML.** Names, questions and error messages are escaped before
  they are shown.
- **Vendored `libs/`** is never edited, linted, or reformatted.
- **Formatting, lint and types:** `black` (line length 88), `ruff` and `mypy` are
  **blocking** CI gates. The ruff config intentionally tolerates camelCase Anki-API names
  (`syncDecks`, `getRemoteDeck`) — see `[tool.ruff.lint]` in `pyproject.toml`. Run them (or
  the pre-commit hooks) before pushing.
- **Version** is `3.1.0` in both `manifest.json` and `pyproject.toml`; keep them in sync
  on release.

---

For the contribution workflow and PR expectations, see
[`CONTRIBUTING.md`](../CONTRIBUTING.md). For the canonical, concise architecture rules,
see [`CLAUDE.md`](../CLAUDE.md).
