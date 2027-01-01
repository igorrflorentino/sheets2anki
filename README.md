# Sheets2Anki

Author and maintain Anki decks in Google Sheets, then synchronize them into Anki with a single command.

![License](https://img.shields.io/badge/license-MIT-blue.svg)
![Anki](https://img.shields.io/badge/Anki-25.07%2B-blue)
![Python](https://img.shields.io/badge/python-3.13-blue)
![Platform](https://img.shields.io/badge/platform-Windows%20%7C%20macOS%20%7C%20Linux-lightgrey)

## Overview

Sheets2Anki is an Anki add-on that treats a Google Sheets spreadsheet as the source of truth for your flashcards. You write and organize cards in a familiar spreadsheet — alone or collaboratively — and the add-on keeps the corresponding Anki notes in sync: creating, updating, and removing them as the sheet changes.

It is designed for users who maintain large or shared decks, such as study groups, tutors managing per-student material, and exam-preparation collections that benefit from spreadsheet-style organization, bulk editing, and version control.

## Features

- **Spreadsheet-driven sync** — one-way synchronization from Google Sheets to Anki, with reliable create/update/delete tracking by stable row IDs.
- **Collaboration** — multiple authors can edit the same sheet; everyone syncs the latest content.
- **Multi-student decks** — a single sheet can drive separate sub-decks per student or study group via a `STUDENTS` column.
- **Cloze support** — questions with `{{c1::...}}` automatically become cloze cards.
- **Reverse cards** — optionally generate an Answer → Question card from the same row.
- **Hierarchical organization** — automatic deck hierarchy and namespaced tags derived from topic, subtopic, concept, importance, exam board, and more.
- **AI assistant** — optional in-card AI help, follow-up questions, and answer checking via Google Gemini, Anthropic Claude, or OpenAI.
- **Rich media** — embed images and videos (YouTube/Vimeo) directly in cards.
- **Automatic image hosting** — images placed in the sheet are uploaded and embedded as `<img>` tags automatically.
- **Study timer** — an optional, unobtrusive per-card timer.
- **AnkiWeb integration** — optionally sync with AnkiWeb after each deck sync, to reach AnkiMobile and AnkiWeb.
- **Backups** — the settings, or everything including cards and review history, before each sync and on demand.

## Requirements

Anki 25.07 or newer. It brings everything else the add-on needs, such as Qt 6 and Python 3.13.

Sheets2Anki 3.x targets the modern Anki runtime only. Users on older Anki releases should remain on the 2.x line.

## Installation

### From AnkiWeb (recommended)

1. In Anki, open `Tools → Add-ons → Get Add-ons…`.
2. Enter the code `271833721`, which is the one of [Sheets2Anki on AnkiWeb](https://ankiweb.net/shared/info/271833721).
3. Restart Anki. A new `Sheets2Anki` entry appears under the `Tools` menu.

### Manual installation

1. Download `sheets2anki-standalone.ankiaddon` from the [latest release](https://github.com/igorrflorentino/sheets2anki/releases/latest).
2. In Anki, open `Tools → Add-ons → Install from file…` and select the downloaded file.
3. Restart Anki.

### Use only one of both

For Anki, the add-on from AnkiWeb and the one from the file are two different add-ons, each with settings of its own. If both are turned on, the shortcuts that they have in common do not work. So when you install one of them, Anki turns the other one off. If both are on anyway, the add-on tells you when Anki starts.

To take your spreadsheets and settings along, press `Ctrl+Shift+B` in the new one, choose **Restore Settings**, and select the last backup of the former one: before each sync, one is created in `Documents/Sheets2Anki/AutoBackups`. Only API keys have to be entered again, because backups leave them out. Your cards and their review history stay as they are.

## Getting started

### 1. Copy the template

Start from the official template, which has every supported column pre-configured:

[**Open the Sheets2Anki template**](https://docs.google.com/spreadsheets/d/1N-Va4ZzLUJBsD6wBaOkoeFTE6EnbZdaPBB88FYl2hrs/edit?usp=sharing) → `File → Make a copy`.

### 2. Connect the sheet to Anki

1. In Google Sheets, choose `Share → Anyone with the link → Viewer`. Open the tab with your cards, and copy the link from the address bar.
2. In Anki, press `Ctrl+Shift+R` (or `Tools → Sheets2Anki → Add New Remote Deck`).
3. Paste the link, check the preview, and add the deck. It gets the name of the spreadsheet, and is synchronized for the first time.

### 3. Choose the students

Only needed if there are names in the `STUDENTS` column: press `Ctrl+Shift+G` (or `Tools → Sheets2Anki → Configure Students Globally`), click **Auto-Discover Students**, move the students whose cards you want to **Selected for Sync**, and save. Rows without a name go to a deck of their own, `[MISSING_STUDENT]`.

### 4. Sync

Add questions and answers to the sheet, then press `Ctrl+Shift+S` (or `Tools → Sheets2Anki → Synchronize Remote Decks`). Your cards appear in Anki, organized and ready to study.

## What a sync does

| In the spreadsheet | In Anki |
| :--- | :--- |
| A new row | A new note. |
| A changed row | The note changes and keeps its review history. |
| A row without a `QUESTION` | Its card would be blank, so it is suspended until there is a question. Then it comes back on its own, with the review history that it may already have. But if there is a `TOPIC`, `SUBTOPIC` or `CONCEPT`, and something about it on the back, such as an `ANSWER`, `COMPLEMENTARY INFO` or an image, the card asks about that, and is not suspended. Cloze cards always need their question. |
| Several questions have other IDs now, other rows have their IDs, or almost all questions or rows are others | The add-on asks before it changes anything, because the review history belongs to the question. This may also mean that you put another tab in front: the link of the button `Share` always leads to the first one. |
| `SYNC` is no longer marked | The note stays as it is, as long as the row keeps its `ID`. |
| A row is deleted | The note is deleted. The add-on asks first if that would affect many notes at once, or if they may be those of another spreadsheet. Notes that you keep get the tag `sheets2anki::kept`, and stay as they are, even if a new row gets their ID. The next sync asks again, unless you move them to a deck of your own. Those that already are in one stay without a question. If the rows are in another tab now, keep the notes, disconnect the deck without its local data, and add that tab: they go on there with their review history, if the rows have the same IDs, and you have not studied them there yet. |
| A name is removed from `STUDENTS`, or `REVERSE` is emptied | The note stays as it is, unless you turned on the automatic removal in `Configure Students Globally`. |
| The spreadsheet is renamed | The deck is renamed, unless you gave it a name of your own in Anki. |

The text of the notes always comes from the spreadsheet: what you change in Anki is overwritten, and so are changes to the design of the cards. Your own notes and tags stay. Cards that you moved out of the deck of their spreadsheet stay where they are, and still get the changes of their rows. If you moved a card to another subdeck of it, it goes back as soon as its row changes, unless that is only its `SANITY CHECK`.

Only a sync brings back the cards of rows without a question. In Anki's browser, the search `prop:cds:s2a=blank` finds them. If you disconnect their deck, bring them back yourself, with `Cards → Toggle Suspend`. While the question of a card that you have studied is missing, do not use Anki's `Tools → Empty Cards`, because that may delete the card.

To stop synchronizing a spreadsheet, use `Disconnect a Remote Deck` (`Ctrl+Shift+K`). Its cards stay in Anki unless you ask to delete them, too. If you add the spreadsheet again, it continues with the same deck. Only one tab of a spreadsheet can be connected at a time. Another one with other rows gets a deck of its own. So does a copy of a spreadsheet, for example for the next year, even if both have the same title.

If you use Anki on several computers, install the same version of the add-on on each of them, and add your spreadsheets there, too, with the same links: AnkiWeb synchronizes your cards, but not the settings of add-ons. All computers go on with the same decks and notes.

## Spreadsheet schema

The template ships with a full set of columns, but only three are required in the header. Their names in the first row have to be spelled exactly as here, in capital letters. Each row becomes one note (or several, when reverse cards or multiple students are involved).

### Required columns

| Column | Description | Example |
| :--- | :--- | :--- |
| `ID` | Stable unique identifier used to track each card across syncs. Do not edit or reuse it: a note with another ID is a new note, without review history. If rows share an ID, each student only gets the last one that is marked for synchronization. | `Q101` |
| `QUESTION` | Front of the card. With `{{c1::...}}` in it, the card becomes a cloze card. | `Capital of France?` |
| `ANSWER` | Back of the card. | `Paris` |

### Control columns

| Column | Description | Example |
| :--- | :--- | :--- |
| `SYNC` | Only rows with `TRUE` (a marked checkbox), `YES` or `1` are synchronized. Without this column, nothing is. | `TRUE` |
| `STUDENTS` | Comma-separated list of students the card belongs to. Each of them gets a sub-deck with cards of their own. | `John, Mary` |

### Optional columns

| Column | Description |
| :--- | :--- |
| `IMPORTANCE` | Priority level (used in the deck hierarchy and tags). |
| `TOPIC` / `SUBTOPIC` / `CONCEPT` | Hierarchical categorization, from broad to atomic. |
| `REVERSE` | If it is filled, there is a second card with this text on the front and `QUESTION` on the back. |
| `COMPLEMENTARY INFO` / `DETAILED INFO` | Additional context and extended explanation. |
| `EXAMPLE 1` / `EXAMPLE 2` | Worked examples. |
| `MNEMONIC` | Memory aid. |
| `IMAGE` / `HTML IMAGE` | Source image cell and the generated `<img>` markup (see [Automatic image handling](#automatic-image-handling)). |
| `HTML VIDEO` | Embedded video markup (YouTube/Vimeo). |
| `BOARDS` / `LAST YEAR IN EXAM` / `CAREERS` | Exam metadata used for tagging. |
| `OTHER TAGS` | Additional free-form tags, separated by commas or semicolons. |
| `EXTRA FIELD 1/2/3` | Free-use fields. |
| `✅ SANITY CHECK ✅` | What you think of the row, for example whether you have checked it. It is shown at the bottom of the back, and never sent to the AI. The signs around the name do not matter. |

> Columns you do not use can be hidden in Google Sheets without affecting synchronization.

## AI assistant

Sheets2Anki can add AI-powered controls to your cards for explanations, follow-up questions, and answer verification.

1. Open `Tools → Sheets2Anki → Configure AI Assistance` (`Ctrl+Shift+H`) and enable the AI buttons.
2. Select a provider — Google Gemini, Anthropic Claude, or OpenAI — and enter your API key. Click **Fetch Models** and choose a model. The add-on remembers one key for each provider.
3. After answering a card, use its **AI Help**, **AI Ask**, and **AI Checker** buttons.

The text of the card is sent to the provider, which charges your account for the answer. You can change the prompts and their language in the same window. In **AI Ask**, `Ctrl+Enter` sends your question.

> **Security note:** The keys are stored unencrypted in the folder of the add-on, and backups leave them out. Optional "mobile support" also writes your API key into the card templates, so that AnkiMobile and AnkiWeb can call the provider directly. The templates are part of your collection: the key goes to AnkiWeb, to every device of your account, into complete backups, and into every deck you export or share. Scripts in the spreadsheet or in decks of others can read it, too. Enable it only if you accept that, and prefer a key with a low limit that you can replace. If you disable it, the key is removed from your cards at once; sync with AnkiWeb to remove it there, too.

## Automatic image handling

Sheets2Anki can upload images from your spreadsheet and embed them in cards, so they display on every device including AnkiMobile.

1. Insert an image into a cell in the `IMAGE` column (`Insert → Image → Image in cell`). The row needs an `ID`.
2. Configure the processor once via `Tools → Sheets2Anki → Configure Image Processor` (`Ctrl+Shift+M`): provide a free [ImgBB](https://api.imgbb.com/) API key and the URL of a deployed Google Apps Script web app.
3. Before each sync, new images are uploaded to ImgBB and the resulting `<img>` markup is written to the `HTML IMAGE` column, then synced like any other field.

Everybody who knows the link of an image on ImgBB can open it.

Full setup instructions, including deploying the Apps Script, are in [`scripts/IMAGE_PROCESSOR_README.md`](scripts/IMAGE_PROCESSOR_README.md).

## Organization

Sheets2Anki builds a namespaced tag hierarchy in the Anki browser:

```text
sheets2anki
├── topics::topic::subtopic::concept    hierarchical content tree
├── concepts::concept                   flat concept search
├── importance::level                   priority level
├── boards::board                       exam boards
├── years::year                         exam years
├── careers::career                     professional areas
└── other_tags::tag                     additional tags
```

Decks are nested to mirror your spreadsheet's structure:

```text
Sheets2Anki
└── <Remote Deck>
    └── <Student>
        └── <Importance>
            └── <Topic>
                └── <Subtopic>
                    └── <Concept>
```

An empty column leads to a level such as `[MISSING_TOPIC]`.

## Keyboard shortcuts

All actions are available under `Tools → Sheets2Anki`. On macOS, press `⌘` instead of `Ctrl`.

| Shortcut | Action |
| :--- | :--- |
| `Ctrl+Shift+R` | Add a new remote deck |
| `Ctrl+Shift+S` | Synchronize remote decks |
| `Ctrl+Shift+K` | Disconnect a remote deck |
| `Ctrl+Shift+G` | Configure students globally |
| `Ctrl+Shift+O` | Configure deck options |
| `Ctrl+Shift+W` | Configure AnkiWeb sync |
| `Ctrl+Shift+E` | Configure study timer |
| `Ctrl+Shift+H` | Configure AI assistance |
| `Ctrl+Shift+M` | Configure image processor |
| `Ctrl+Shift+B` | Create and restore backups |
| `Ctrl+Shift+L` | Turn on debug mode / view the log |

## Troubleshooting

- **No cards appear.** Check that `SYNC` is marked in the rows, and that their students are selected in `Configure Students Globally` (`Ctrl+Shift+G`). The summary after a sync shows warnings, too.
- **Shortcuts do nothing, and the menu is there twice.** Two copies of the add-on are turned on: see [Use only one of both](#use-only-one-of-both).
- **The add-on does not know your spreadsheets any more.** If you have installed a second copy of it, the other one still has them: see [Use only one of both](#use-only-one-of-both).
- **Verify sheet access.** A failed download usually means the sheet is not shared as "Anyone with the link – Viewer".
- **The wrong tab is synchronized.** A deck uses the tab that was open when you copied its link from the address bar. The link of the button `Share` names no tab, so it uses the first one, also after you put another tab in front. Decks added with version 3.0.3 or earlier do the same. To change it, disconnect the deck and add the link of the right tab. If its rows are different ones, it gets a deck of its own. Notes from its rows that you kept in the old deck go on there, with their review history. If the old deck has none of these, you can select "Delete local data" when you disconnect it.
- **Anki asks whether to upload or download.** AnkiWeb cannot merge changes to note types, nor the cards of a restored backup. The add-on says when that happens, and what to choose. Before you restore a complete backup, synchronize your other devices with AnkiWeb, and then this computer, so that no reviews are lost.
- **Go back to an earlier state.** `Tools → Sheets2Anki → Remote Decks Backup` (`Ctrl+Shift+B`) creates and restores backups. Before each sync, one is created automatically in `Documents/Sheets2Anki/AutoBackups`. By default it only contains the settings: choose the type `Complete` to include the cards of your spreadsheets, also those you moved to other decks, and their review history. A full restore replaces the deck `Sheets2Anki`, and the decks of these spreadsheets, with those of the backup. Cards of your own that are not in the backup stay, and so do your other decks. Cards the add-on created since the backup are deleted: the next sync creates them again as new cards, if their rows are still marked for it. The safety backup, which is made before a restore, has everything as it was.
- **Inspect the log.** Turn on debug mode in `Tools → Sheets2Anki → Debug Mode` (`Ctrl+Shift+L`) and repeat what fails. The log is shown in the same window.

If a problem persists, please open an issue at [github.com/igorrflorentino/sheets2anki/issues](https://github.com/igorrflorentino/sheets2anki/issues) and attach the relevant portion of the debug log.

## Contributing

Issues and pull requests are welcome. [`CONTRIBUTING.md`](CONTRIBUTING.md) explains the development setup, the tests and the checks a pull request has to pass.

## License

Released under the [MIT License](LICENSE).
