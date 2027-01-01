"""Applies the rows of a ``RemoteDeck`` to the notes of the local deck.

Each row produces one note per enabled student, plus a reverse note if the REVERSE
column is filled. A note is identified by its ID field, ``{student}_{row id}`` with
``_REV`` for reverse notes, which never changes after creation.

What a sync may touch, for one deck:

- its *area*, the local deck and its subdecks without those of other spreadsheets;
- notes of its own note types that the user moved elsewhere: they are updated where they
  are, and never moved back or deleted. One in the area comes first;
- notes of another tab of the spreadsheet that the user kept when their rows were gone from
  it, if these rows are in this one now;
- nothing else. Notes of other note types belong to the user or to another spreadsheet,
  and so do those the user made by hand with a note type of the add-on.

Whose a note type is, its mark tells (see ``note_type_marks``). Those of version 3.0.3 have
none, and it used the same ones for two spreadsheets with the same title, for example those
of two years. So each of them is examined once: which of its notes in other decks may be
those of another spreadsheet (``NoteSync._elsewhere``) is remembered. They are only touched
if they have the question of a row. If there are none, the note type gets its mark.

A restored backup may also bring back notes of another spreadsheet into the area (see
``backup_decks``). The same holds for them, and in other decks they are never touched.

A row without a question gets its notes, too, but their cards are suspended until there is
something to ask (see ``blank_cards``).
"""

from collections import defaultdict
from collections.abc import Callable
from collections.abc import Iterable
from collections.abc import Iterator
from collections.abc import Mapping
from dataclasses import dataclass
from dataclasses import replace
from functools import cached_property
from functools import partial
from itertools import chain
from typing import Any

from . import anki_ops
from . import blank_cards
from . import naming
from . import templates_and_definitions as cols
from .cloze import clean_cloze_formatting
from .cloze import has_cloze_deletion
from .cloze import normalize_cloze_markup
from .config_manager import get_deck_id
from .config_manager import get_enabled_students
from .config_manager import get_remote_decks
from .config_manager import is_auto_remove_disabled_students
from .config_manager import is_sync_missing_students_notes
from .config_manager import spreadsheet_of
from .config_manager import update_deck_info
from .debug import add_debug_message
from .decks import deck_owners
from .decks import get_subdeck_name
from .decks import local_deck
from .decks import main_deck_name
from .decks import own_area
from .naming import KeyParts
from .naming import split_key
from .note_types import DeckNoteTypes
from .note_types import add_fields_of
from .note_types import known_students
from .note_types import matching_card_types
from .note_types import restored_notes
from .remote_deck import FEW_NOTES
from .remote_deck import RemoteDeck
from .remote_deck import column_words
from .remote_deck import comparable
from .remote_deck import has_reverse
from .remote_deck import is_almost_none
from .remote_deck import is_marked_for_sync
from .remote_deck import row_id
from .row_identity import Content
from .row_identity import Entry
from .row_identity import Identities
from .row_identity import Identity
from .row_identity import SheetRow
from .row_identity import are_in_unused_rows
from .row_identity import beside_their_rows
from .row_identity import of_other_rows
from .row_identity import renumbered
from .row_identity import with_other_topics
from .sync_stats import SyncStats
from .templates_and_definitions import DEFAULT_STUDENT

# A sync that would delete at least this many notes and this share of the deck, or almost the
# whole deck, is more likely a mistake in the spreadsheet than an intention.
MASS_DELETION_MIN = 10
MASS_DELETION_SHARE = 0.3

# Why no row asks for a note that exists
OBSOLETE = "obsolete"  # The row was deleted.
DISABLED_STUDENT = "disabled_student"
NOT_LISTED = "not_listed"  # The row lost the name of the student, or its REVERSE.
SYNC_DISABLED = "sync_disabled"
ID_TAKEN = "id_taken"  # Another row leads to the same ID.

# Why many reviews may end up with other questions, or get lost (see
# ``NoteSync._may_replace``). ``{}`` is the number of notes.
OTHER_IDS = "the questions of {} notes have other IDs in the spreadsheet now"
OTHER_QUESTIONS = "almost all questions in the spreadsheet are others now"
OTHER_NOTES = "the spreadsheet has the questions of {} notes in other decks now"
SAME_IDS = "other rows have the IDs of {} notes in the spreadsheet now"
OTHER_ROWS = "the spreadsheet has almost none of the {} notes any more"

_STUDENT_SETTINGS = "Tools → Sheets2Anki → Configure Students Globally"

# Gets the name of the deck, the number of notes to delete and of those in the deck, and
# the disabled students some of them belong to.
ConfirmDeletion = Callable[[str, int, int, list[str]], bool]
# Gets the name of the deck, the number of notes, and one of the reasons above.
ConfirmReplacement = Callable[[str, int, str], bool]
Progress = Callable[[int, int], None]
# By the student their note type is registered for: the ids of notes, and the key of each
NotesByStudent = dict[str | None, dict[int, str]]
# The key of a note, and the note
KeyedNote = tuple[str, Any]
# The key of a note to delete, the note, the reason, and what its key is made of
DoomedNote = tuple[str, Any, str, KeyParts | None]


# =============================================================================
# KEYS
# =============================================================================


def extract_student_from_student_note_id(key: str) -> tuple[str, str]:
    """
    Splits a note key at the first underscore.

    Only meant for display when the row is unknown, because student names and row ids
    may contain underscores themselves (see ``naming.split_key``).
    """
    if key.startswith(DEFAULT_STUDENT + "_"):
        return DEFAULT_STUDENT, key[len(DEFAULT_STUDENT) + 1 :]
    student, separator, note_id = key.partition("_")
    return (student, note_id) if separator else ("Unknown", key)


# =============================================================================
# WANTED NOTES
# =============================================================================


@dataclass(frozen=True)
class WantedNote:
    """A note that should exist after the sync."""

    row: dict[str, Any]
    student: str
    kind: str

    @property
    def key(self) -> str:
        """Value of the note's ID field."""
        return naming.note_key(self.student, row_id(self.row), self.kind)

    @property
    def parts(self) -> KeyParts:
        """What the ID field is made of. The key alone may be ambiguous."""
        return KeyParts(self.student, row_id(self.row), self.kind == naming.REVERSE)

    def field_values(self) -> dict[str, str]:
        """Returns the content of every note field."""
        return {name: self._text_of(name) for name in cols.NOTE_FIELDS}

    def _text_of(self, name: str) -> str:
        if name == cols.identifier:
            return self.key
        text = str(self.row.get(name, "")).strip()
        # Clozes only work in the question of a cloze note. Everywhere else the markup
        # would be shown as it is.
        if name == cols.question and self.kind == naming.CLOZE:
            return normalize_cloze_markup(text)
        is_shown_with_clozes = name in (cols.question, cols.answer)
        return clean_cloze_formatting(text) if is_shown_with_clozes else text

    @cached_property
    def content(self) -> Content:
        """Tells whether a note belongs to this row."""
        return Content(self._text_of)

    @property
    def entry(self) -> Entry:
        is_reverse = self.kind == naming.REVERSE
        return Entry(self.student, row_id(self.row), self.content, is_reverse)

    @property
    def is_blank(self) -> bool:
        """Checks whether its card has nothing to ask yet (see ``blank_cards``)."""
        return blank_cards.is_blank(self.kind, self._text_of)

    def is_like(self, parts: KeyParts) -> bool:
        """
        Checks whether a note with this ID was made for the same student, and for the same
        side of the card, whatever its row was. A name in capital letters is another one.
        """
        return parts._replace(row_id=self.parts.row_id) == self.parts

    def summary(self) -> str:
        """Returns the front of the card, shortened."""
        front = cols.reverse if self.kind == naming.REVERSE else cols.question
        return shorten(self.row.get(front, ""), 100)


# =============================================================================
# SYNC
# =============================================================================


def is_mass_deletion(count: int, total: int) -> bool:
    """Checks whether a deletion is large enough to ask the user first."""
    almost_everything = count > 2 and is_almost_none(total - count, total)
    large = count >= MASS_DELETION_MIN and count >= total * MASS_DELETION_SHARE
    return almost_everything or large


def _never_confirm(*_: Any) -> bool:
    return False


def disabled_students_hint(students: Iterable[str]) -> str:
    """
    Continues the sentence "The spreadsheet no longer contains these notes", for a deletion
    that includes notes of disabled students.
    """
    return f", or their students are disabled ({_listed(students)})" if students else ""


class NoteSync:
    """One synchronization of one deck."""

    def __init__(
        self,
        col: Any,
        remote_deck: RemoteDeck,
        deck_url: str,
        confirm_deletion: ConfirmDeletion = _never_confirm,
        confirm_replacement: ConfirmReplacement = _never_confirm,
        progress: Progress | None = None,
    ) -> None:
        self.col = col
        self.remote = remote_deck
        self.confirm_deletion = confirm_deletion
        self.confirm_replacement = confirm_replacement
        self.progress = progress or (lambda _done, _total: None)
        self.stats = SyncStats()
        self.stats.set_remote_metrics(remote_deck.get_statistics())
        # Students with notes in this deck, known once the spreadsheet was read
        self.synced_students: set[str] = set()

        self.students = set(get_enabled_students())
        if is_sync_missing_students_notes():
            self.students.add(DEFAULT_STUDENT)

        self._rows: dict[str, list[SheetRow]] = {}
        for row in filter(row_id, remote_deck.notes):
            self._rows.setdefault(row_id(row), []).append(SheetRow(row))
        # What is not synchronized because another row leads to the same key
        self._displaced: set[KeyParts] = set()

        self._deck_key = get_deck_id(deck_url)
        info = get_remote_decks()[self._deck_key]
        # If not, the spreadsheet is synchronized with whatever tab is the first one.
        self._names_tab = bool(info["sheet_gid"] or info["followed_gid"])
        # The first synchronization since the user has connected this tab
        self._is_first = not info.get("last_sync")
        deck = local_deck(col, info)
        if deck is None:
            raise ValueError("The local deck does not exist.")
        self.deck_name = deck["name"]
        self._area = set(own_area(col, self._deck_key))
        self._in_area = set(anki_ops.note_ids_in_decks(col, self._area))
        self.note_types = DeckNoteTypes(col, deck_url, self._area)
        # If the name of one is the beginning of that of another one, the longer one counts.
        self._known_students = sorted(known_students(), key=len, reverse=True)
        self._known_prefixes = tuple(map(naming.key_prefix, self._known_students))
        # What the settings knew before this synchronization: all note types of this deck,
        # and those of which one has looked at every note
        self._known_types = {*self.note_types.registered}
        self._examined_types = self._known_types - self.note_types.unexamined
        # Those that a restore brought back, and that no spreadsheet takes for its own
        self._restored = restored_notes()
        # The notes that the user kept when their rows were gone, wherever they are
        self._tagged = anki_ops.notes_with_tag(col, cols.KEPT_TAG)
        self._kept: set[int] = set()  # see ``_kept_beside_rows``
        self._of_other_tabs: set[int] = set()  # see ``_kept_in_other_tabs``
        # The new note that one of these takes the place of (see ``_go_on_with_kept``)
        self._instead_of: dict[int, int] = {}
        # Notes of which only the question tells that they come from this spreadsheet
        self._by_question: set[int] = set()
        # Warnings about notes that do not matter if the user refuses the synchronization
        self._remarks: list[str] = []
        # Notes with cards that are suspended because they had nothing to ask
        self._suspended = blank_cards.marked_notes(col)
        self._missed: list[str] = []  # see ``_report_missed``
        # The question about another tab has announced one about the old notes.
        self._must_ask = False
        self._subdeck_ids: dict[str, int] = {}
        self._scratch: Any = None

    def run(self) -> SyncStats:
        """
        Creates, updates and removes notes.

        Raises:
            Exception: Existing notes could not be read. Going on would create a
                duplicate of every one of them.
        """
        self._report_sheet_problems()
        if not self.students:
            self.stats.warnings.append(
                f"No student is enabled and notes without a student are disabled, so "
                f"nothing was synchronized. Choose the students in {_STUDENT_SETTINGS}."
            )
            return self.stats

        wanted = self._wanted_notes()
        if not wanted:
            self._report_unknown_students()
        self._recognize_restored_notes()
        self._kept = self._kept_beside_rows(wanted)
        self.note_types.adopt_by_name(partial(self._is_our_type, wanted))
        self._of_other_tabs = self._kept_in_other_tabs()
        existing, outdated, moved = self._existing_notes(wanted)
        doomed = self._doomed(outdated)
        if not self._may_replace(wanted, existing, doomed, outdated + moved):
            self.stats.refused = 1
            return self.stats
        # Those in other decks do not count, nor does a second one for the same row.
        in_use = sum(notes[0].id in self._in_area for notes in existing.values())
        self._go_on_with_kept(wanted, existing)
        self.stats.warnings.extend(self._remarks)
        self._report_left_behind(wanted, existing)
        self.note_types.save()
        self.synced_students = {note.student for note in wanted.values()}
        try:
            for done, note in enumerate(wanted.values(), 1):
                self._apply(note, next(iter(existing.get(note.key, ())), None))
                self.progress(done, len(wanted))
            self._report_copies({k: v for k, v in wanted.items() if k not in existing})
            if outdated and self.remote.valid_note_lines == 0:
                self._report_empty_sheet(len(outdated))
            else:
                self._remove(wanted, doomed, moved, len(outdated) + in_use)
            self._refresh_cards_without_rows(outdated)
        finally:
            # Also if the user cancels: the next synchronization finds nothing new there.
            self._report_missed()
        self.note_types.mark()
        update_deck_info(self._deck_key, note_types_checked=True)
        return self.stats

    # -- reading the spreadsheet ----------------------------------------------

    def _report_sheet_problems(self) -> None:
        duplicates = self.remote.duplicate_ids
        if duplicates:
            self.stats.add_error(
                f"Duplicate IDs in the spreadsheet ({len(duplicates)}): "
                f"{_listed(duplicates)}. "
                f"Each '{cols.identifier}' must be unique: if several rows for a student "
                f"have the same one, only the last that is marked for synchronization "
                f"counts."
            )
        headers = self.remote.headers
        # Columns whose names only differ in signs count as the same one.
        repeated = [
            column_words(name)
            for name in cols.ALL_AVAILABLE_COLUMNS
            if headers.count(name) > 1
        ]
        if repeated:
            self.stats.warnings.append(
                f"The spreadsheet has more than one column named {', '.join(repeated)}. "
                f"Only the last one is used."
            )
        if cols.is_sync not in headers:
            self.stats.warnings.append(
                f"The spreadsheet has no '{cols.is_sync}' column, so no row is marked "
                f"for synchronization."
            )

    def _report_empty_sheet(self, count: int) -> None:
        self.stats.add_error(
            f"Sync safety: the spreadsheet returned no valid rows (every row had an empty "
            f"'{cols.identifier}'). Skipped deletion of {count} existing note(s) to "
            f"prevent accidental data loss. Verify the sheet/tab is correct and not empty, "
            f"then sync again."
        )

    def _report_unknown_students(self) -> None:
        """Explains why no row leads to a note. A new user may not know about students."""
        students = {
            student
            for row in self._all_rows
            if is_marked_for_sync(row.row)
            for student in row.students
        }
        if students:
            self.stats.warnings.append(
                f"None of the students in the spreadsheet is enabled, so nothing was "
                f"synchronized: {_listed(students)}. Choose whose notes you want in "
                f"{_STUDENT_SETTINGS}."
            )

    def _wanted_notes(self) -> dict[str, WantedNote]:
        wanted: dict[str, WantedNote] = {}
        for row in self._all_rows:
            if not is_marked_for_sync(row.row):
                self.stats.skipped += 1
                continue
            for note in self._notes_of_row(row):
                before = wanted.get(note.key)
                wanted[note.key] = note
                if before and row_id(before.row) != row.row_id:
                    self._displaced.add(before.parts)
                    self.stats.add_error(
                        f"Rows '{row_id(before.row)}' ({before.student}) and "
                        f"'{row.row_id}' ({note.student}) lead to the same note "
                        f"'{note.key}'. Only the last is synchronized: rename one "
                        f"of the IDs."
                    )
        return wanted

    @property
    def _all_rows(self) -> Iterator[SheetRow]:
        """The rows with an ID. Those with the same one follow each other."""
        return chain.from_iterable(self._rows.values())

    def _notes_of_row(self, sheet_row: SheetRow) -> Iterator[WantedNote]:
        row = sheet_row.row
        question = row.get(cols.question, "")
        is_cloze = bool(self._cloze_numbers(question))
        if has_cloze_deletion(question) and not is_cloze:
            self.stats.warnings.append(
                f"Row {row_id(row)}: this version of Anki does not accept the cloze in "
                f"'{cols.question}', so its text is shown without a gap. Number clozes "
                f"from 1, as in {{{{c1::text}}}}."
            )
        for student in sheet_row.students:
            if student not in self.students:
                continue
            yield WantedNote(row, student, naming.CLOZE if is_cloze else naming.BASIC)
            if has_reverse(row):
                if not question.strip():
                    self.stats.warnings.append(
                        f"{student}, note {row_id(row)}: the reverse card has no "
                        f"answer because '{cols.question}' is empty."
                    )
                yield WantedNote(row, student, naming.REVERSE)

    def _cloze_numbers(self, text: str) -> list[int]:
        """
        Returns the clozes of a text for which Anki makes a card.

        Anki itself decides, because the accepted syntax depends on its version. A cloze
        note without a cloze Anki knows shows an error instead of the card.
        """
        if not has_cloze_deletion(text):
            return []
        if self._scratch is None:
            any_note_type = self.col.models.all_names_and_ids()[0]
            self._scratch = self.col.new_note(self.col.models.get(any_note_type.id))
        self._scratch.fields[0] = normalize_cloze_markup(text)
        return sorted(self._scratch.cloze_numbers_in_fields())

    # -- reading the collection -----------------------------------------------

    def _is_source_of(self, note_ids: Iterable[int]) -> bool:
        """See ``RemoteDeck.is_source_of``."""
        return self.remote.is_source_of(
            anki_ops.field_values(self.col, note_ids, cols.identifier, cols.question)
        )

    def _of_types(self, note_type_ids: Iterable[int]) -> set[int]:
        """Returns the notes in this deck with one of these note types."""
        return self._anywhere_of_types(note_type_ids) & self._in_area

    def _anywhere_of_types(self, note_type_ids: Iterable[int]) -> set[int]:
        """Like ``_of_types``, but also returns those in other decks."""
        notes = anki_ops.note_ids_of_types(self.col, note_type_ids)
        return {*notes} - self.note_types.foreign_notes - self._kept

    def _not_by_hand(self, note_ids: Iterable[int]) -> set[int]:
        """Leaves out the notes the user made, because they do not tell anything."""
        return {
            note_id
            for note_id in note_ids
            if self.remote.may_be_key(_id_of(self.col.get_note(note_id)))
        }

    def _have_our_questions(self, note_ids: set[int]) -> bool:
        """
        Checks whether notes that belong together come from this spreadsheet: all of them,
        if there are only a few, or else most. Some rows may have been corrected since.
        """
        if (latest := note_ids - self._tagged) and latest != note_ids:
            # The rows of the others were gone, so first these tell.
            if self._have_our_questions(latest):
                return True
        if len(note_ids) >= FEW_NOTES:
            return self._is_source_of(note_ids)
        return all(self._is_source_of([note_id]) for note_id in note_ids)

    def _recognize_restored_notes(self) -> None:
        """
        Settles the ``foreign_notes`` that come from this spreadsheet after all. The restore
        did not know what is in it. It could only compare them with those in the deck.
        """
        if not (foreign := self.note_types.foreign_notes):
            return
        types, students = anki_ops.add_on_note_type_ids(self.col), known_students()
        # Those of two decks may have the same note types, but come from different rows.
        groups: dict[tuple[int, str], set[int]] = defaultdict(set)
        for (note_type_id, deck_id), notes in anki_ops.notes_by_deck(
            self.col, types
        ).items():
            main = main_deck_name(self.col.decks.name(deck_id), students)
            groups[note_type_id, main] |= notes & foreign
        for notes in map(self._without_other_unit, groups.values()):
            if self._have_our_questions(notes):
                self.note_types.settle(*notes)
                self._by_question |= notes

    def _without_other_unit(self, note_ids: set[int]) -> set[int]:
        """
        Returns only the notes with the question of their row, if most rows also have another
        one. The user may have moved the notes of two units of a course to one deck, and both
        have the same IDs.
        """
        ours = {i for i in note_ids if self._is_source_of([i])}
        doubled = self._keys_of(ours) & self._keys_of(note_ids - ours)
        return ours if 2 * len(doubled) > len(ours) else note_ids

    def _kept_beside_rows(self, wanted: Mapping[str, WantedNote]) -> set[int]:
        """
        Returns the notes that the user refused to delete, or had in another deck when their
        row was deleted (see ``_remove``), and that now have the ID of a row with another
        question: a new row often gets the number of a deleted one.

        They stay as they are, wherever they are, and the row gets a note of its own. But if
        the row is back with the question of such a note, it goes on with it (see
        ``row_identity.of_other_rows``).
        """
        by_student: dict[str, list[tuple[int, Content, Content]]] = defaultdict(list)
        for note in map(self.col.get_note, self._tagged):
            if row := wanted.get(self._key_of(note)):
                entry = (note.id, _content_of(note), row.content)
                by_student[row.student].append(entry)
        beside = (of_other_rows(self._identities, i) for i in by_student.values())
        return {*chain.from_iterable(beside)}

    def _kept_in_other_tabs(self) -> set[int]:
        """
        Returns the notes that the user kept when their rows were gone from other tabs of this
        spreadsheet. If such a row is in this tab now, the note goes on with it.
        """
        if not self._tagged:
            return set()
        return self._anywhere_of_types(self.note_types.of_other_tabs) & self._tagged

    def _corrected_in_this_tab(self, wanted: Mapping[str, WantedNote]) -> set[int]:
        """
        Returns the notes that the user kept when their rows were gone from other tabs, if
        these rows are here now, but with other questions. If that is so for most of them, the
        rows are other ones that only have the same numbers.
        """
        types = self.note_types.of_other_tabs
        corrected = self._kept.intersection(anki_ops.note_ids_of_types(self.col, types))
        same = self._keys_of(self._of_other_tabs if corrected else ()) & wanted.keys()
        return corrected if len(corrected) <= len(same) else set()

    def _is_our_type(self, wanted: Mapping[str, WantedNote], note_type_id: int) -> bool:
        """
        Checks whether a note type that is not registered belongs to this spreadsheet. Its
        name only tells that it was made for one with this title.
        """
        notes = self._not_by_hand(self._anywhere_of_types([note_type_id]))
        here = notes & self._in_area
        if not here:
            # Those whose row was deleted prove nothing. The others may be those of a copy
            # of this spreadsheet, which has a deck of its own.
            notes = {note_id for note_id in notes if self._has_row(note_id)}
            return (
                bool(notes)
                and not self.note_types.may_be_of_a_copy(note_type_id)
                and self._have_our_questions(notes)
                and not self._have_counterparts(notes)
            )
        if self._is_source_of(here) or self._is_source_of(here - self._tagged):
            return True
        if 2 * len(here) < len(notes) or not self._may_be_corrected(note_type_id, here):
            return False
        others = self._of_types(self._types_in_area() - {note_type_id})
        missing = wanted.keys() - self._keys_of(others)
        ours = {i for i in here if self._key_of(self.col.get_note(i)) in missing}
        if 2 * len(ours) < len(here):
            return False
        # That says nothing about those that are in another deck.
        self.note_types.examined({note_type_id: notes - ours})
        return True

    def _may_be_corrected(self, note_type_id: int, note_ids: set[int]) -> bool:
        """
        Checks whether notes in this deck may come from this spreadsheet, although most have
        other questions than the rows with their IDs now.

        There must be only a few of them, and the others whose note types have names that go
        with it must come from this spreadsheet. That only counts before the first
        synchronization with these settings. From then on, the others also are those that
        were made for the rows. They would vouch for notes of another spreadsheet, which
        were in the deck before.
        """
        types = self.note_types
        if types.knows_deck or len(note_ids) >= FEW_NOTES:
            return False
        series = types.series_of(note_type_id) & self._types_in_area()
        return self._is_source_of(self._of_types(series))

    def _has_row(self, note_id: int) -> bool:
        return bool(split_key(self._key_of(self.col.get_note(note_id)), self._rows))

    def _have_counterparts(self, note_ids: set[int]) -> bool:
        """Checks whether most of these notes have one with the same key in this deck."""
        keys = self._keys_of(note_ids)
        in_deck = self._keys_of(self._of_types(self._types_in_area()))
        return 2 * len(keys & in_deck) > len(keys)

    def _keys_of(self, note_ids: Iterable[int]) -> set[str]:
        return {self._key_of(self.col.get_note(note_id)) for note_id in note_ids}

    def _types_in_area(self) -> set[int]:
        """Returns the note types of the add-on in this deck, without those of others."""
        in_deck = set(anki_ops.note_type_ids_in_decks(self.col, self._area))
        own = in_deck & anki_ops.add_on_note_type_ids(self.col)
        return own - self.note_types.foreign

    def _unregistered_notes(self) -> tuple[set[int], set[int]]:
        """
        Judges the notes in this deck whose note type is not registered for it. Version
        3.0.3 lost track of some note types, and used others for two spreadsheets.

        Returns:
            Those that come from this spreadsheet, and all others.
        """
        ours: set[int] = set()
        foreign = self.note_types.foreign
        others = self._of_types(foreign)
        groups = [
            self._of_types([note_type_id])
            for note_type_id in self._types_in_area() - self.note_types.registered
        ]
        groups += [self._of_types([i]) & self._restored for i in foreign]
        for notes in map(self._not_by_hand, groups):
            if self._have_our_questions(notes):
                ours |= notes
            else:
                others |= notes
        return ours, others

    def _existing_notes(
        self, wanted: Mapping[str, WantedNote]
    ) -> tuple[dict[str, list[Any]], list[KeyedNote], list[KeyedNote]]:
        """
        Returns the notes this sync may touch: those of the rows, by key, and those no row
        asks for. If a row has several notes, the one to synchronize comes first. The last
        ones are in other decks, and no row asks for them either, so they stay.
        """
        unclear = self.note_types.unclear_notes
        own = self._of_types(self.note_types.registered) - unclear
        ours, others = self._unregistered_notes()
        found: dict[str, list[Any]] = {}
        outdated: list[KeyedNote] = []
        bare: set[int] = set()
        corrected: list[KeyedNote] = []
        for note_id in sorted(own) + sorted(ours):
            note = self.col.get_note(note_id)
            key = self._key_of(note)
            if key in wanted and key != _id_of(note):
                bare.add(note_id)
            elif key in wanted and self._may_be_of(wanted[key], note):
                if note.mid in self._known_types or self._is_source_of([note_id]):
                    found.setdefault(key, []).append(note)
                else:
                    corrected.append((key, note))
            elif note_id in own and self._is_ours(note):
                # It may be deleted, so it has to look like one of ours.
                outdated.append((key, note))

        # The user may have moved a row from another spreadsheet to this one, along with its
        # note. But those of a copy of this one have the same questions. So they come last.
        of_others = self._of_types(self.note_types.marked_for_others)
        others |= unclear & self._in_area
        # They stay, wherever the user has put them, but that should not go unnoticed.
        exclusive = self.note_types.exclusive
        others |= {
            note_id
            for note_id in self._kept
            if note_id in self._in_area or self.col.get_note(note_id).mid in exclusive
        }
        others |= self._corrected_in_this_tab(wanted)
        left_alone = self._add_missing_notes(found, wanted, others - of_others)
        # The settings did not know their note types. Most notes with these are ours, but
        # version 3.0.3 may have used them for another spreadsheet, too. So one that has the
        # question of the row comes first.
        for key, note in corrected:
            found.setdefault(key, []).append(note)
        # The user may have made one of these by hand, with a note type of the add-on.
        are_ours = self._have_our_questions(bare)
        left_alone |= self._add_missing_notes(found, wanted, bare, are_ours)
        moved, doubtful = self._elsewhere(found, outdated, wanted)
        doubtful = self._without_better_ones(wanted, doubtful, moved)
        left_alone |= self._add_missing_notes(found, wanted, doubtful)
        left_alone |= self._add_missing_notes(found, wanted, moved, are_ours=True)
        of_others |= self._of_other_tabs
        left_alone |= self._add_missing_notes(found, wanted, of_others)
        if left_alone := left_alone - found.keys():
            self._remarks.append(
                f"{len(left_alone)} note(s) in Anki have the '{cols.identifier}' of a "
                f"row, but another question, answer or concept: {_listed(left_alone)}. "
                f"They may come from another spreadsheet, or you kept them, so they stay "
                f"as they are, and the rows get notes of their own. Delete the old ones in "
                f"the Browser if you do not need them."
            )

        copies = [key for key in wanted if len(found.get(key, ())) > 1]
        for key in copies:
            found[key].sort(key=partial(_fitness, wanted=wanted[key]), reverse=True)
        if copies:
            self._remarks.append(
                f"{len(copies)} note(s) exist more than once in Anki, with the same "
                f"'{cols.identifier}': {_listed(copies)}. Only the one that fits the "
                f"spreadsheet best is synchronized, or else the one with most reviews. "
                f"Delete the others in the Browser if you do not need them."
            )
        used = {note.id for notes in found.values() for note in notes}
        staying = filter(self._is_ours, map(self.col.get_note, sorted(moved - used)))
        return found, outdated, [(self._key_of(note), note) for note in staying]

    def _go_on_with_kept(
        self, wanted: Mapping[str, WantedNote], existing: dict[str, list[Any]]
    ) -> None:
        """
        Lets notes that the user kept when their rows were gone from another tab take the
        place of new ones. The user may have synchronized this tab before that, but has not
        used the new notes since.

        Those that the user has moved to a deck of their own would stay there, so they do
        not take the place of one in this deck.
        """
        kept: dict[str, list[Any]] = {}
        for note in map(self.col.get_note, sorted(self._of_other_tabs)):
            key = self._key_of(note)
            is_of_row = key in existing and self._may_be_of(wanted[key], note)
            if is_of_row and _homes_of(note) <= self._area_of_all_tabs:
                kept.setdefault(key, []).append(note)
        for key, notes in kept.items():
            best = max(notes, key=partial(_fitness, wanted=wanted[key]))
            if not _is_unused(best) and self._are_replaceable(existing[key]):
                self._instead_of[best.id] = existing[key][0].id
                existing[key] = [best]

    def _are_replaceable(self, notes: list[Any]) -> bool:
        """
        Checks whether nothing gets lost if another note takes the place of those of a row. If
        there are several, the user has made copies, maybe with another question.
        """
        return (
            len(notes) == 1
            and _homes_of(notes[0]) <= self._area
            and _is_unused(notes[0])
        )

    def _report_left_behind(
        self, wanted: Mapping[str, WantedNote], existing: Mapping[str, list[Any]]
    ) -> None:
        """
        Tells about notes that the user kept when their rows were gone, if such a row is back,
        but does not go on with them: it has another ID, or the user has already studied its
        new note. To say that once is enough: in the first synchronization of the tab, or when
        the new note is created.
        """
        rows: dict[Identity, list[WantedNote]] = defaultdict(list)
        for key, row in wanted.items() if self._tagged else ():
            if self._is_first or key not in existing:
                for identity in self._identities.of_notes_for(row.content):
                    rows[identity].append(row)
        left_behind: set[str] = set()
        by_student: dict[str, list[tuple[str, Content, Content]]] = defaultdict(list)
        for key, content, row in self._kept_with_rows(rows, existing) if rows else ():
            by_student[row.student].append((key, content, row.content))
            if self._is_back(content, row, has_id=row.key == key):
                left_behind.add(key)
        for notes in by_student.values():
            # Fewer would not go on with their rows if these had their former IDs.
            left_behind |= with_other_topics(self._identities, notes, FEW_NOTES)
        if left_behind:
            self.stats.warnings.append(
                f"The questions of {len(left_behind)} note(s) that you kept "
                f"({_listed(left_behind)}) are in the spreadsheet again, but have new notes "
                f"now. The old ones have more reviews, and stay as they are. To go on with "
                f"them, give the rows their former '{cols.identifier}', unless another row "
                f"has it now. If they have it already, delete the new notes in the Browser "
                f"instead. Then synchronize again."
            )

    def _kept_with_rows(
        self,
        rows: Mapping[Identity, Iterable[WantedNote]],
        existing: Mapping[str, list[Any]],
    ) -> Iterator[tuple[str, Content, WantedNote]]:
        """
        Finds notes that the user kept, and that no row has now, although one may be theirs.

        Args:
            rows: Those that count, by what their notes may have.

        Yields:
            The ID and the content of each one, and such a row, if its notes have less reviews.
        """
        types = self.note_types
        ours = anki_ops.note_ids_of_types(
            self.col, types.exclusive | types.of_other_tabs
        )
        in_use = {note.id for notes in existing.values() for note in notes}
        for note_id in self._tagged.intersection(ours) - types.unclear_notes - in_use:
            note = self.col.get_note(note_id)
            key, content = self._key_of(note), _content_of(note)
            parts = self._parts_of(key, note)
            identities = self._identities.all_of(content)
            fitting = chain(*(rows.get(identity, ()) for identity in identities))
            for row in {row.key: row for row in fitting}.values():
                present = sum(map(_reviews_of, existing.get(row.key, ())))
                if row.is_like(parts) and _reviews_of(note) > present:
                    yield key, content, row

    def _is_back(self, note: Content, wanted: WantedNote, has_id: bool) -> bool:
        """
        Checks whether a row is the one of a note that the user kept. Without the ID, the
        answer has to tell that, too, or the clozes.
        """
        row, identities = wanted.content, self._identities
        return (
            identities.has_question_of(note, row)
            and not identities.is_about_another(note, row)
            and (
                has_id
                or note.answer == row.answer
                or identities.certainty(note, row) > 0
            )
        )

    def _report_copies(self, created: Mapping[str, WantedNote]) -> None:
        """
        Tells about notes in other decks that have the ID and the question of a new one.

        If two spreadsheets had the same title, and one was disconnected, version 3.0.3 gave
        the other one's new notes its deck and its note types. But such notes may also be
        those of a copy of this spreadsheet that it forgot, so they do not go on here. Nor
        do those of a deck that this tab may have under another link.

        Args:
            created: The new notes, by key.
        """
        if not created:
            return
        types = self.note_types
        all_types = anki_ops.add_on_note_type_ids(self.col)
        certain = types.exclusive | types.certainly_foreign
        others = self._anywhere_of_types(all_types - certain)
        # Some of these may have been deleted since they were stored.
        unclear = self._restored | types.unclear_notes
        others |= unclear & {*anki_ops.note_ids_of_types(self.col, all_types)}
        copies = {
            key
            for note in map(self.col.get_note, others)
            if (key := self._key_of(note)) in created
            and self._is_its_row(created[key], note)
            and not _homes_of(note) <= self._area | self._area_of_others
        }
        if copies:
            self.stats.warnings.append(
                f"{len(copies)} note(s) were created, although another deck has one with "
                f"the same '{cols.identifier}' and question: {_listed(copies)}. These may "
                f"belong to another spreadsheet or tab, so they stay as they are. Delete "
                f"them in the Browser if you do not need them."
            )

    @cached_property
    def _identities(self) -> Identities:
        """
        Tells whether a single note comes from a row.

        If several rows have the same question, it does not matter here whether they are
        synchronized. The notes that the user kept count, too, although their rows are gone.
        If the note of another row is taken for the one of this row, it loses its reviews. The
        other way round, there only is a second one.
        """
        rows: dict[str, list[tuple[int, Content]]] = defaultdict(list)
        for number, row in enumerate(self._all_rows):
            for student in row.students:
                rows[student].append((number, row.content))
        kept: dict[str, list[tuple[str, Content]]] = defaultdict(list)
        for note in map(self.col.get_note, self._tagged):
            student, row_id_, _ = self._parts_of(self._key_of(note), note)
            kept[student].append((row_id_, _content_of(note)))
        return Identities(rows.values(), kept.values())

    def _is_its_row(self, wanted: WantedNote, note: Any) -> bool:
        """
        Checks whether the row that has the ID of a note also has its question. If another one
        with the same ID has it, that only tells where the note comes from.
        """
        return self._identities.is_of(_content_of(note), wanted.content)

    def _may_be_of(self, wanted: WantedNote, note: Any) -> bool:
        """
        Checks whether a note with the ID of a wanted one may be the one of this row. Row 1
        of Ana_B and row B_1 of Ana lead to the same ID.
        """
        return wanted.parts in self._readings(wanted.key, note)

    def _readings(self, key: str, note: Any) -> list[KeyParts]:
        """Returns the rows a note may belong to, given its key."""
        readings = split_key(key, self._rows)
        student, kind = self.note_types.owner_of(note.mid)
        if student and key.startswith(f"{student}_"):
            # The note type tells which of them is right.
            readings = [parts for parts in readings if parts.student == student]
            is_reverse = kind == naming.REVERSE
            same_kind = [parts for parts in readings if parts.is_reverse == is_reverse]
            # If none is, the user has changed the note type, or version 3.0.3 took the one
            # of a reverse note for a basic one. But if there were rows "1" and "1_REV", and
            # one was deleted, the note "1_REV" of the first is not that of the second, nor
            # the other way round.
            is_ambiguous = key.endswith(naming.REVERSE_SUFFIX) and kind != naming.BASIC
            if same_kind or (is_ambiguous and not self._is_source_of([note.id])):
                return same_kind
        return readings

    def _parts_of(self, key: str, note: Any) -> KeyParts:
        """Returns what the ID of a note is made of, also if its row is gone."""
        if readings := self._readings(key, note):
            return readings[0]
        student, note_id = self._display_parts(key, note)
        base = note_id.removesuffix(naming.REVERSE_SUFFIX)
        return KeyParts(student, base, base != note_id)

    def _add_missing_notes(
        self,
        found: dict[str, list[Any]],
        wanted: Mapping[str, WantedNote],
        note_ids: set[int],
        are_ours: bool = False,
    ) -> set[str]:
        """
        Looks for notes for the rows that have none yet.

        Args:
            are_ours: The notes come from this spreadsheet, whatever their questions are.

        Returns:
            The keys of notes that have another question than the row.
        """
        missing = wanted.keys() - found.keys()
        left_alone = set()
        for note_id in sorted(note_ids) if missing else ():
            note = self.col.get_note(note_id)
            key = self._key_of(note)
            if key not in missing or not self._may_be_of(wanted[key], note):
                continue
            # The names of the note types of "Bio - Ana" for Silva, and of those of "Bio"
            # for "Ana - Silva", are the same. Older versions confused them.
            student, _ = self.note_types.owners.get(note.mid, (None, ""))
            is_certain = are_ours and student in (None, wanted[key].student)
            if is_certain or (
                note_id not in self._kept and self._is_its_row(wanted[key], note)
            ):
                found.setdefault(key, []).append(note)
                self.note_types.settle(note_id)
                if not is_certain:
                    self._by_question.add(note_id)
            else:
                left_alone.add(key)
        return left_alone

    def _elsewhere(
        self,
        found: Mapping[str, list[Any]],
        outdated: Iterable[KeyedNote],
        wanted: Mapping[str, WantedNote],
    ) -> tuple[set[int], set[int]]:
        """
        Returns the notes the user moved to other decks, and those there that only belong to
        a row if they have its question.

        The latter are what was there when the note types were examined, and did not come
        from this spreadsheet for certain. If the user keeps the deck of last year, most
        notes in this deck have a counterpart there, which one that was moved has not. And
        if a restore has brought back notes since then, they may be among those that are
        where the add-on puts the notes of another spreadsheet.
        """
        types = self.note_types
        unexamined = types.unexamined
        notes = self._anywhere_of_types(types.exclusive) - self._in_area
        if not wanted or not (unexamined or notes):
            return set(), set()
        elsewhere = [self.col.get_note(note_id) for note_id in sorted(notes)]
        in_use = [note for notes in found.values() for note in notes]
        here = self._by_student([*in_use, *(note for _, note in outdated)])
        there = self._by_student(elsewhere)
        keys_here = {key for keys in here.values() for key in keys.values()}

        new = {note.id: note.mid for note in elsewhere if note.mid in unexamined}
        doubtful: set[int] = set()
        for student, keys in there.items():
            in_deck, counterparts = _count_counterparts(student, here, there)
            if 2 * counterparts <= in_deck:
                doubtful |= keys.keys()
                # Rows that were deleted, and notes the user made by hand, prove nothing.
                candidates = {
                    note_id: new[note_id]
                    for note_id, key in keys.items()
                    if note_id in new
                    and key not in keys_here
                    and split_key(key, self._rows)
                }
                for note_id in self._ours_among(candidates):
                    del new[note_id]
        types.examined(
            {i: {note for note, mid in new.items() if mid == i} for i in unexamined}
        )
        unclear = types.unclear_notes
        doubtful &= unclear
        restored = types.restored - unexamined
        doubtful |= {
            note.id
            for note in elsewhere
            if note.mid in restored and self._is_in_place(note)
        }
        return {note.id for note in elsewhere} - unclear - doubtful, doubtful

    def _without_better_ones(
        self, wanted: Mapping[str, WantedNote], doubtful: set[int], moved: set[int]
    ) -> set[int]:
        """
        Returns those of the ``doubtful`` notes for whose rows none of those that the user has
        ``moved`` has the question. A restore may have brought back the notes of another
        unit of a course. If its rows are here again, these go on, not the others.
        """
        if not doubtful:
            return doubtful
        better = {
            key
            for note in map(self.col.get_note, moved)
            if (key := self._key_of(note)) in wanted
            and self._is_its_row(wanted[key], note)
        }
        return {i for i in doubtful if self._key_of(self.col.get_note(i)) not in better}

    def _ours_among(self, notes: Mapping[int, int]) -> set[int]:
        """
        Returns those notes in other decks that come from this spreadsheet for certain,
        given their note types.

        If most have the question of their row, the others were corrected since. But if the
        settings did not know their note type, version 3.0.3 may have used it for another
        spreadsheet, too, and what is in the deck of that one may be its own.
        """
        are_ours = self._have_our_questions({*notes})
        return {
            note_id
            for note_id, note_type_id in notes.items()
            if self._is_source_of([note_id])
            or are_ours
            and (
                note_type_id in self._known_types
                or not self._is_in_place(self.col.get_note(note_id))
            )
        }

    def _is_in_place(self, note: Any) -> bool:
        """
        Checks whether a note is in the local deck of a spreadsheet, or in one the add-on
        does not know any more.
        """
        student, _ = self.note_types.owners.get(note.mid, ("", ""))
        return any(
            main_deck_name(self.col.decks.name(deck_id), [student or ""])
            for deck_id in _homes_of(note)
        )

    def _by_student(self, notes: Iterable[Any]) -> NotesByStudent:
        found: NotesByStudent = {}
        for note in notes:
            student, _ = self.note_types.owners.get(note.mid, (None, ""))
            found.setdefault(student, {})[note.id] = self._key_of(note)
        return found

    def _key_of(self, note: Any) -> str:
        key = _id_of(note)
        if not key or "_" in key:
            return key
        # Notes from very old versions have the bare row id; their subdeck tells the
        # student.
        cards = note.cards()
        deck = self.col.decks.name(anki_ops.home_deck_id(cards[0])) if cards else ""
        if not deck.startswith(f"{self.deck_name}::"):
            return ""
        return f"{deck[len(self.deck_name) + 2 :].split('::')[0]}_{key}"

    def _is_ours(self, note: Any) -> bool:
        """
        Checks whether the add-on made a note. The user may have added others by hand,
        with the same note type. Their ID does not start with the name of a student.
        """
        student = self.note_types.owners.get(note.mid, (None, ""))[0]
        # An older version registered some note types under a part of the name only, so
        # that of any other student will do, too.
        prefixes = self._known_prefixes
        if student:
            prefixes += (naming.key_prefix(student),)
        return naming.folded(_id_of(note)).startswith(prefixes)

    # -- creating and updating ------------------------------------------------

    def _renumbered(
        self,
        wanted: Mapping[str, WantedNote],
        in_rows: list[KeyedNote],
        outdated: list[KeyedNote],
    ) -> int:
        """
        Counts the notes whose questions have other IDs now, for example because the user has
        numbered the rows again. If that does not matter now, returns 0 (see
        ``row_identity.renumbered``).

        Args:
            in_rows: The notes that a row asks for.
            outdated: All notes that no row asks for.
        """
        notes = [_entry(wanted[key].parts, note) for key, note in in_rows]
        notes += [
            _entry(self._parts_of(key, note), note)
            for key, note in _without_kept(outdated)
        ]
        return renumbered(self._all_rows, [row.entry for row in wanted.values()], notes)

    def _witnesses(self, in_rows: list[KeyedNote]) -> list[KeyedNote]:
        """
        Returns those of the notes that a row asks for that tell whether the spreadsheet still
        has the rows of the notes in this deck.

        The others may come from other rows, for example those of an earlier unit of a course,
        which are back now: the user has kept them when these were gone, or nothing but the
        question tells that a note comes from this spreadsheet.
        """
        return [
            (key, note)
            for key, note in _without_kept(in_rows)
            if note.mid in self._known_types and note.id not in self._by_question
        ]

    def _with_other_questions(
        self, in_rows: list[KeyedNote], others: Iterable[Any]
    ) -> int:
        """
        Counts the notes whose reviews would end up with other questions, if these are almost
        all: almost no question in the deck is in the spreadsheet any more, and most rows that
        have a note have another one. The link of the button "Share" leads to the first tab,
        which may be another one now.

        If rows are only gone, ``_may_delete`` asks. Notes that the user wanted to keep then
        do not count here.

        Args:
            in_rows: The notes that a row asks for.
            others: Notes that no row asks for, with the key first.
        """
        rows = _keyed_questions(in_rows)
        questions = rows + _keyed_questions(_without_kept(others))
        is_other_tab = (
            bool(rows)
            and not self.remote.is_source_of(rows)
            and self.remote.is_unrelated_to(questions, self._names_tab)
        )
        return len(questions) if is_other_tab else 0

    def _of_other_notes(
        self, wanted: Mapping[str, WantedNote], in_rows: list[KeyedNote]
    ) -> int:
        """
        Counts the notes that would get the question of another note, which is in another deck.
        So the rows may be those of an earlier unit of a course: the user has moved its notes
        there, or a restore has put them next to the present ones.

        Another computer may have made notes for the same rows, in a deck of its own. If the
        user has corrected some questions, these may be up to date already. They do not count.

        Args:
            in_rows: The notes that a row asks for.
        """
        changing = {k for k, note in in_rows if not self._is_its_row(wanted[k], note)}
        if len(changing) < FEW_NOTES:
            return 0
        types = self.note_types
        in_deck = {note.mid for _, note in in_rows if note.id in self._in_area}
        restored = types.restored - types.foreign
        if in_deck & restored:
            # On another computer, the spreadsheet may go on with the other deck already.
            restored |= types.exclusive
        notes = {*anki_ops.note_ids_of_types(self.col, types.exclusive | restored)}
        found = {
            key
            for note in map(self.col.get_note, notes - self._in_area)
            if (key := self._key_of(note)) in changing
            and self._is_its_row(wanted[key], note)
            and (note.mid in in_deck | restored or not self._is_in_place(note))
        }
        return len(found) if len(found) >= FEW_NOTES else 0

    def _beside_their_rows(
        self, wanted: Mapping[str, WantedNote], in_rows: list[KeyedNote]
    ) -> int:
        """
        Counts the notes that would get the question of another row with the same ID (see
        ``row_identity.beside_their_rows``).

        Args:
            in_rows: The notes that a row asks for.
        """
        if not self.remote.duplicate_ids:
            return 0
        notes = (
            (_entry(wanted[key].parts, note), wanted[key].row) for key, note in in_rows
        )
        return beside_their_rows(self._rows, notes)

    def _has_other_rows(
        self,
        wanted: Mapping[str, WantedNote],
        in_rows: list[KeyedNote],
        doomed: list[DoomedNote],
        outdated: list[KeyedNote],
    ) -> bool:
        """
        Checks whether a spreadsheet has almost nothing of the notes any more, but other
        rows. Perhaps the user has replaced them. But if the link names no tab, another one
        may be the first one now. ``_may_delete`` would only ask about the old notes, and the
        new ones would already be in the same deck. If there are none, that is enough.

        Notes whose rows were gone before, and that the user has kept or moved to another
        deck, tell nothing about that.

        Args:
            in_rows: The notes that a row asks for.
            outdated: All notes that no row asks for.
        """
        new = len(_without_kept(doomed))
        notes = in_rows + _without_kept(outdated)
        return (
            not self._names_tab
            and len(wanted) > len(in_rows)
            and is_mass_deletion(new, new)
            and self.remote.has_other_rows_than(_keyed_questions(notes))
        )

    def _replaced(
        self,
        wanted: Mapping[str, WantedNote],
        in_rows: list[KeyedNote],
        doomed: list[DoomedNote],
        outdated: list[KeyedNote],
    ) -> tuple[int, str] | None:
        """
        Finds out whether many reviews would end up with other questions, or get lost (see
        ``_renumbered``, ``_of_other_notes``, ``_beside_their_rows``,
        ``_with_other_questions`` and ``_has_other_rows``).

        Args:
            in_rows: The notes that a row asks for.
            outdated: All notes that no row asks for, also those that stay.

        Returns:
            The number of notes and the reason, or None.
        """
        if count := self._renumbered(wanted, in_rows, outdated):
            return count, OTHER_IDS
        if count := self._of_other_notes(wanted, in_rows):
            return count, OTHER_NOTES
        if count := self._beside_their_rows(wanted, in_rows):
            return count, SAME_IDS
        witnesses = self._witnesses(in_rows)
        count = self._with_other_questions(witnesses, doomed)
        if not (count or self.remote.known(_keyed_questions(witnesses))):
            # These may be outdated for long. So they only count if no other note tells that
            # this is still the same tab.
            count = self._with_other_questions(witnesses, outdated)
        if count:
            return count, OTHER_QUESTIONS
        if self._has_other_rows(wanted, in_rows, doomed, outdated):
            return len(in_rows) + len(_without_kept(doomed)), OTHER_ROWS
        return None

    def _may_replace(
        self,
        wanted: Mapping[str, WantedNote],
        existing: Mapping[str, list[Any]],
        doomed: list[DoomedNote],
        outdated: list[KeyedNote],
    ) -> bool:
        """
        Asks the user if many reviews would end up with other questions, or get lost (see
        ``_replaced``). Until then, nothing is changed.

        Args:
            outdated: All notes that no row asks for, also those that stay.
        """
        in_rows = [(key, notes[0]) for key, notes in existing.items()]
        replaced = self._replaced(wanted, in_rows, doomed, outdated)
        notes = [note for _, note in in_rows + outdated]
        in_deck = {note.mid for note in notes if note.id in self._in_area}
        of_other_decks = {
            note.id
            for note in notes
            if note.id not in self._in_area
            and note.mid not in in_deck
            and self._is_in_place(note)
        }
        if not replaced and of_other_decks:
            # Another computer may have made these for another tab: it has note types of its
            # own. So they do not tell whether the notes in this deck come from this one.
            in_rows, outdated = (
                [(key, note) for key, note in notes if note.id not in of_other_decks]
                for notes in (in_rows, outdated)
            )
            replaced = self._replaced(wanted, in_rows, doomed, outdated)
        if not replaced:
            return True
        count, reason = replaced
        if self.confirm_replacement(self.deck_name, count, reason):
            self._must_ask = reason == OTHER_ROWS
            return True
        # They want to keep the notes, whatever they change in the spreadsheet now.
        update_deck_info(self._deck_key, deletion_declined=True)
        self.stats.warnings.append(
            f"Sync safety: {reason.format(count)}. Nothing in this deck was changed. "
            f"Check the spreadsheet, then sync again."
        )
        return False

    def _apply(self, wanted: WantedNote, note: Any | None) -> None:
        detail = {
            "student_note_id": wanted.key,
            "student": wanted.student,
            "note_id": row_id(wanted.row),
        }
        try:
            if note is None:
                self._create(wanted)
                self.stats.created += 1
                detail["question"] = wanted.summary()
                self.stats.creation_details.append(detail)
                return
            changes = self._update(wanted, note)
        except Exception as e:
            self._report_error(wanted.key, e)
            return
        if changes:
            self.stats.updated += 1
            self.stats.update_details.append({**detail, "changes": changes})
        else:
            self.stats.unchanged += 1

    def _report_error(self, key: str, error: Exception) -> None:
        add_debug_message(f"Error processing {key}: {error!r}", "NOTE_SYNC")
        self.stats.add_error(f"Error processing {key}: {error}")

    def _create(self, wanted: WantedNote) -> None:
        note = self.col.new_note(self.note_types.get(wanted.student, wanted.kind))
        for name, value in wanted.field_values().items():
            note[name] = value
        note.tags = list(wanted.row.get("tags", []))
        self.col.add_note(note, self._target_deck(wanted))
        self._refresh_cards(wanted.key, note, wanted.kind)

    def _update(self, wanted: WantedNote, note: Any) -> list[str]:
        """Brings a note up to date and returns a description of each change."""
        if len(note.fields) != len(note.keys()):
            raise ValueError(
                "The note is damaged. Let Anki repair it with 'Tools → Check Database', "
                "then sync again."
            )
        changes = []
        wanted = self._without_losing_cards(wanted, note)
        was_blank = _is_blank(note, wanted.kind)
        note_type = self.note_types.get(wanted.student, wanted.kind, note.mid)
        if note.mid != note_type["id"]:
            changes.append(
                f"Note type: '{note.note_type()['name']}' → '{note_type['name']}'"
            )
            note = self._change_note_type(note, note_type, wanted)
        elif len(note.fields) != len(note_type["flds"]):
            note.load()  # Another note got this type, and brought a field with it.
        if was_blank:
            self._go_on_with_other_clozes(note, wanted)

        # Its row is back, so it is like any other note again. That alone is no change.
        was_kept = note.has_tag(cols.KEPT_TAG)
        note.remove_tag(cols.KEPT_TAG)
        values = wanted.field_values()
        opinion = {cols.sanity_check: values.pop(cols.sanity_check)}
        content = _update_fields(note, values)
        content += _update_tags(note, wanted.row.get("tags", []))
        new_opinion = _update_fields(note, opinion)
        if content or new_opinion or was_kept:
            self.col.update_note(note)
        changes += content
        if changes:
            # The cards of an unchanged row stay where the user arranged them. What they think
            # of the row now is no reason to move its cards.
            changes += self._move_cards(note, self._target_deck(wanted))
        changes += new_opinion
        if replaced := self._instead_of.get(note.id):
            self.col.remove_notes([replaced])
            changes.append("Takes the place of a new note that you have not studied")
        return changes + self._refresh_cards(wanted.key, note, wanted.kind, was_blank)

    def _without_losing_cards(self, wanted: WantedNote, note: Any) -> WantedNote:
        """
        Lets a cloze note without a question stay one. With another note type, it would only
        keep one of its cards, and the question that is missing may have clozes again.
        """
        as_cloze = replace(wanted, kind=naming.CLOZE)
        # Also if the add-on does not know the note type, such as one that 3.0.3 forgot
        has_clozes = note.note_type()["type"] == 1 and wanted.kind != naming.REVERSE
        if has_clozes and as_cloze.is_blank and not _only_answer_has_clozes(note):
            return as_cloze
        return wanted

    def _go_on_with_other_clozes(self, note: Any, wanted: WantedNote) -> None:
        """
        Lets the card with most reviews go on with the first cloze of the new question, if none
        of the cards has a number that is in it. Otherwise, all of them would stay suspended,
        with all reviews.

        A card that the user has suspended only goes on if there is no other one, because the
        question would never come up. Not even then if version 3.0.3 made it because of a cloze
        in the answer: that was a blank card, so the question gets a new one.
        """
        numbers = self._cloze_numbers(wanted.row.get(cols.question, ""))
        cards = note.cards()
        if not numbers or any(card.ord + 1 in numbers for card in cards):
            return
        others = [card for card in cards if not blank_cards.is_suspended_by_user(card)]
        if others or not _only_answer_has_clozes(note):
            self._go_on_with_best_card(others or cards, numbers[0] - 1)

    def _refresh_cards(
        self, key: str, note: Any, kind: str, was_blank: bool = True
    ) -> list[str]:
        """
        Suspends the cards of a note as long as they have nothing to ask, and brings them back
        after that (see ``blank_cards``). Returns a description of what changed.
        """
        if _is_blank(note, kind):
            self.stats.blank_notes += 1
            suspended = blank_cards.suspend(self.col, note, kind)
            if suspended and (not was_blank or any(card.reps for card in suspended)):
                self._missed.append(key)
            return ["Cards suspended until there is a question"] if suspended else []
        if note.id in self._suspended and blank_cards.resume(self.col, note):
            return ["Cards are not suspended any more"]
        return []

    def _refresh_cards_without_rows(self, notes: Iterable[KeyedNote]) -> None:
        """
        Does the same for notes that no row asks for, unless they were deleted. Earlier
        versions have also made blank ones, and the user may not want these rows to be
        synchronized any more.
        """
        for key, note in notes:
            _, kind = self.note_types.owner_of(note.mid)
            if kind and note.card_ids():
                try:
                    self._refresh_cards(key, note, kind)
                except Exception as e:
                    self._report_error(key, e)

    def _report_missed(self) -> None:
        """
        Names the notes that the user may miss in the reviews now: their question is gone, or
        they have studied the blank cards of an earlier version.
        """
        if self._missed:
            self.stats.warnings.append(
                f"{len(self._missed)} note(s) have nothing to ask, because they have no "
                f"question: {_listed(self._missed)}. Their cards are suspended until there "
                f"is one, and keep their review history."
            )

    def _change_note_type(self, note: Any, new_type: Any, wanted: WantedNote) -> Any:
        """
        Changes the note type in place, so the card keeps its review history, and the note
        what is in the fields the user added.

        When a question gets its first cloze, or loses the last one, the card with most
        reviews goes on as the card of the first cloze, or as the only card.
        """
        was_cloze = note.note_type()["type"] == 1
        is_cloze = wanted.kind == naming.CLOZE
        if was_cloze and not is_cloze:
            self._go_on_with_best_card(note.cards(), 0)

        new_type = add_fields_of(self.col, note, new_type)
        info = self.col.models.change_notetype_info(
            old_notetype_id=note.mid, new_notetype_id=new_type["id"]
        )
        request = info.input
        request.note_ids.append(note.id)
        # Anki would put the text of a field without a counterpart into any other one.
        positions = {name.casefold(): i for i, name in enumerate(note.keys())}
        request.new_fields[:] = [
            positions.get(field["name"].casefold(), -1) for field in new_type["flds"]
        ]
        if not request.is_cloze:
            request.new_templates[:] = matching_card_types(
                note.note_type(), new_type, wanted.kind
            )
        self.col.models.change_notetype_of_notes(request)

        note = self.col.get_note(note.id)
        if is_cloze and not was_cloze:
            numbers = self._cloze_numbers(wanted.row[cols.question])
            self._go_on_with_best_card(note.cards(), numbers[0] - 1)
        return note

    def _go_on_with_best_card(self, cards: list[Any], ordinal: int) -> None:
        """Gives this ordinal to the card with most reviews, in exchange for its own."""
        best = max(cards, key=lambda card: (card.reps, card.ivl), default=None)
        if best is None or best.ord == ordinal:
            return
        for card in cards:
            if card.ord == ordinal:
                card.ord = best.ord
        best.ord = ordinal
        self.col.update_cards(cards)

    def _target_deck(self, wanted: WantedNote) -> int:
        name = get_subdeck_name(self.deck_name, wanted.row, student=wanted.student)
        if name not in self._subdeck_ids:
            deck_id = int(self.col.decks.id(name))
            self._subdeck_ids[name] = deck_id
            self._area.add(deck_id)
        return self._subdeck_ids[name]

    @cached_property
    def _spreadsheets(self) -> dict[int, str]:
        """Those that the decks in Anki belong to, by the id of the deck."""
        return {i: spreadsheet_of(tab) for i, tab in deck_owners(self.col).items()}

    @cached_property
    def _area_of_all_tabs(self) -> set[int]:
        """The decks of this spreadsheet, also those of tabs that are not connected."""
        return {i for i, key in self._spreadsheets.items() if key == self._deck_key}

    @cached_property
    def _area_of_others(self) -> set[int]:
        """The decks of all other spreadsheets."""
        return {i for i, key in self._spreadsheets.items() if key != self._deck_key}

    def _move_cards(self, note: Any, target: int) -> list[str]:
        """Moves cards to their subdeck, unless the user keeps them outside the area."""
        is_of_other_tab = note.id in self._of_other_tabs
        area = self._area_of_all_tabs if is_of_other_tab else self._area
        in_place: list[Any] = []
        in_filtered: list[Any] = []
        for card in note.cards():
            home = anki_ops.home_deck_id(card)
            if home != target and home in area:
                (in_filtered if card.odid else in_place).append(card)
        if in_place:
            self.col.set_deck([card.id for card in in_place], target)
        for card in in_filtered:
            # Only the deck it returns to changes; it stays in the filtered deck.
            card.odid = target
            self.col.update_card(card)
        if not in_place and not in_filtered:
            return []
        return [f"Moved to '{self.col.decks.name(target)}'"]

    # -- removing -------------------------------------------------------------

    def _doomed(self, outdated: list[KeyedNote]) -> list[DoomedNote]:
        """
        Returns which of the notes that no row asks for are to be deleted. That depends on
        the reason.
        """
        deletable = {OBSOLETE}
        if is_auto_remove_disabled_students():
            deletable |= {DISABLED_STUDENT, NOT_LISTED}
        doomed = []
        for key, note in outdated:
            reason, parts = self._why_outdated(key, note)
            if reason in deletable:
                doomed.append((key, note, reason, parts))
            else:
                add_debug_message(f"Note {key} is kept: {reason}", "NOTE_SYNC")
        return doomed

    def _remove(
        self,
        wanted: Mapping[str, WantedNote],
        doomed: list[DoomedNote],
        moved: list[KeyedNote],
        total: int,
    ) -> None:
        """
        Deletes notes, if the user agrees. Those that stay although their row is gone get a
        tag. So a new row that has the ID of one gets a note of its own (see
        ``_kept_beside_rows``).

        Args:
            moved: Notes in other decks that no row asks for. They always stay.
            total: The number of notes this sync may touch.
        """
        disabled = {
            parts.student
            for _, _, reason, parts in doomed
            if parts and reason == DISABLED_STUDENT
        }
        note_ids = [note.id for _, note, *_ in doomed]
        is_risky = (
            self._must_ask
            or is_mass_deletion(len(doomed), total)
            or self._is_doubtful([(key, note) for key, note, *_ in doomed])
            or self._have_other_ids(wanted, doomed)
        )
        if self._may_delete(len(doomed), total, sorted(disabled), is_risky):
            anki_ops.remove_notes_from_decks(self.col, note_ids, self._area)
            for key, note, reason, parts in doomed:
                self._record_deletion(key, note, reason, parts)
            # The user may have moved only one card of a note to another deck.
            note_ids = [
                note.id
                for _, note, reason, _ in doomed
                if reason == OBSOLETE and self.col.card_ids_of_note(note.id)
            ]
        note_ids += [
            note.id
            for key, note in moved
            if self._why_outdated(key, note)[0] == OBSOLETE
        ]
        if note_ids:
            self.col.tags.bulk_add(note_ids, cols.KEPT_TAG)

    def _why_outdated(self, key: str, note: Any) -> tuple[str, KeyParts | None]:
        """Finds out why no row asks for a note."""
        readings = self._readings(key, note)
        reasons = {self._why_unwanted(parts): parts for parts in readings}
        # Whenever it is not clear which row a note belongs to, the reading that keeps
        # the note wins.
        for reason in (ID_TAKEN, SYNC_DISABLED, DISABLED_STUDENT, NOT_LISTED):
            if reason in reasons:
                return reason, reasons[reason]
        return OBSOLETE, None

    def _why_unwanted(self, parts: KeyParts) -> str:
        if parts.student not in self.students:
            # Whatever the row says now: the removal before the sync (see
            # ``student_manager``) does not look at it either.
            return DISABLED_STUDENT
        if parts in self._displaced:
            # The row is still there. An error tells the user to rename one of the two.
            return ID_TAKEN
        rows = self._rows[parts.row_id]
        # Each student may have rows of their own, with the same IDs.
        rows = [row for row in rows if parts.student in row.students] or rows
        if parts.is_reverse:
            rows = [row for row in rows if has_reverse(row.row)] or rows
        if not any(is_marked_for_sync(row.row) for row in rows):
            # The user switched the row off; its notes stay as they are.
            return SYNC_DISABLED
        return NOT_LISTED

    def _is_doubtful(self, doomed: list[KeyedNote]) -> bool:
        """
        Checks whether the user may want to keep some of the notes that no row asks for. One
        of these is true:

        - The user has kept them before, maybe on another computer, or before the settings
          were lost.
        - They may not come from this spreadsheet. Only the questions of the others tell that
          they do, or what version 3.0.3 stored. The spreadsheet may be a copy, for example
          for a new year, and these are what is left of the original.
        - The user made a copy of a note in Anki, and gave it another question.
        """
        questions: dict[str, set[str]] = {}
        for key, note in doomed:
            questions.setdefault(key, set()).add(comparable(_question_of(note)))
        return any(len(different) > 1 for different in questions.values()) or any(
            note.mid not in self._examined_types or note.has_tag(cols.KEPT_TAG)
            for _, note in doomed
        )

    def _have_other_ids(
        self, wanted: Mapping[str, WantedNote], doomed: list[DoomedNote]
    ) -> bool:
        """
        Checks whether the questions of notes without a row are still in the spreadsheet, but
        only in rows that lead to no note, because they are not marked for synchronization, or
        for a student who is not enabled. The user may have given these other IDs. Without
        that, the notes would have stayed.
        """
        notes = [
            _entry(self._parts_of(key, note), note)
            for key, note, reason, _ in doomed
            if reason == OBSOLETE
        ]
        rows = [row.entry for row in wanted.values()]
        return are_in_unused_rows(self._identities, self._all_rows, rows, notes)

    def _may_delete(
        self, count: int, total: int, disabled: list[str], is_risky: bool
    ) -> bool:
        """
        Asks the user before a large deletion, or if there is another risk.

        After a refusal, also one to replace questions, every deletion in this deck needs
        their consent until there is nothing left to delete. By then it also has the notes of
        the new rows, so those they wanted to keep may look like a small part of it.

        So does every deletion of notes of disabled students. The sync asked about those it
        knew of before it began (see ``student_manager``), and these are not among them.
        """
        info = get_remote_decks()[self._deck_key]
        declined_before = info["deletion_declined"]
        declines = (
            count > 0
            and (is_risky or declined_before or bool(disabled))
            and not self.confirm_deletion(self.deck_name, count, total, disabled)
        )
        if declines != declined_before:
            update_deck_info(self._deck_key, deletion_declined=declines)
        if declines:
            self.stats.warnings.append(
                f"Sync safety: the spreadsheet no longer contains {count} of {total} "
                f"notes{disabled_students_hint(disabled)}. They were kept, and have the "
                f"tag '{cols.KEPT_TAG}' now. Check the spreadsheet, then sync again."
            )
        return count > 0 and not declines

    def _record_deletion(
        self, key: str, note: Any, reason: str, parts: KeyParts | None
    ) -> None:
        student, note_id = parts[:2] if parts else self._display_parts(key, note)
        self.stats.deleted += 1
        self.stats.deletion_details.append(
            {
                "student_note_id": key,
                "student": student,
                "note_id": note_id,
                "reason": reason,
                "question": shorten(_question_of(note), 100),
            }
        )

    def _display_parts(self, key: str, note: Any) -> tuple[str, str]:
        """
        Splits the ID of a note whose row is gone. The note type tells the student, or else
        the names of all that are known.
        """
        owner, _ = self.note_types.owner_of(note.mid)
        for student in (owner, *self._known_students):
            if student and key.startswith(f"{student}_"):
                return student, key[len(student) + 1 :]
        return extract_student_from_student_note_id(key)


def create_or_update_notes(
    col: Any,
    remote_deck: RemoteDeck,
    deck_url: str,
    confirm_deletion: ConfirmDeletion = _never_confirm,
    confirm_replacement: ConfirmReplacement = _never_confirm,
    progress: Progress | None = None,
) -> SyncStats:
    """Synchronizes the notes of one connected deck (see ``NoteSync``)."""
    return NoteSync(
        col, remote_deck, deck_url, confirm_deletion, confirm_replacement, progress
    ).run()


# =============================================================================
# COMPARISON
# =============================================================================


def _without_kept(notes: Iterable[Any]) -> list[KeyedNote]:
    """
    Leaves out the notes that the user has kept when their rows were gone.

    Args:
        notes: The notes, with the key first.
    """
    return [(key, note) for key, note, *_ in notes if not note.has_tag(cols.KEPT_TAG)]


def _keyed_questions(notes: Iterable[KeyedNote]) -> list[tuple[str, str]]:
    return [(key, _question_of(note)) for key, note in notes]


def _question_of(note: Any) -> str:
    return anki_ops.text_of(note, cols.question)


def _content_of(note: Any) -> Content:
    return Content(partial(anki_ops.text_of, note))


def _entry(parts: KeyParts, note: Any) -> Entry:
    return Entry(parts.student, parts.row_id, _content_of(note), parts.is_reverse)


def _homes_of(note: Any) -> set[int]:
    """Returns the decks of the cards of a note."""
    return {anki_ops.home_deck_id(card) for card in note.cards()}


def _is_blank(note: Any, kind: str) -> bool:
    return blank_cards.is_blank(kind, partial(anki_ops.text_of, note))


def _only_answer_has_clozes(note: Any) -> bool:
    """
    Checks whether version 3.0.3 made a cloze note of a row that only has clozes in its answer.
    Its cards may ask about the concept, for example, so it need not wait for a question.
    """
    answer = anki_ops.text_of(note, cols.answer)
    return has_cloze_deletion(answer) and not has_cloze_deletion(_question_of(note))


def _reviews_of(note: Any) -> int:
    return sum(card.reps for card in note.cards())


def _is_unused(note: Any) -> bool:
    """
    Checks whether the user has neither studied a note, nor added anything of their own to
    it, such as a flag, a tag or a text in a field that the add-on does not know. The add-on
    may have suspended its cards, because they are blank.
    """
    own_fields = (name for name in note.keys() if name not in cols.NOTE_FIELDS)
    return (
        not any(anki_ops.text_of(note, name) for name in own_fields)
        and all(map(is_managed_tag, note.tags))
        and not any(
            card.reps
            or card.flags
            or card.odid
            or (card.queue and not blank_cards.is_suspended(card))
            for card in note.cards()
        )
    )


def _fitness(note: Any, wanted: WantedNote) -> tuple[bool, int, int]:
    """
    Orders several notes with the same ID. The highest one is synchronized.

    An older version made two notes of two new rows with the same ID. Writing the text of
    one row into the note of the other would lose a question, with its reviews.
    """
    values = wanted.field_values()
    # Versions up to 3.1.0 ignored this column of the template. So its text may only be in the
    # note that was synchronized since then, which the user may study less than the others.
    del values[cols.sanity_check]
    fitting = sum(
        anki_ops.text_of(note, name) == _normalized(value)
        for name, value in values.items()
    )
    return (
        comparable(_question_of(note)) == comparable(values[cols.question]),
        fitting,
        _reviews_of(note),
    )


def _count_counterparts(
    student: str | None, here: NotesByStudent, there: NotesByStudent
) -> tuple[int, int]:
    """
    Returns how many notes a student has in this deck, and for how many of them there is
    one with the same ID in other decks.
    """
    # A student without notes in this deck proves nothing, but all of them together may.
    students = [student] if student in here else [*here, *there]
    in_deck, elsewhere = (
        {key for name in students for key in notes.get(name, {}).values()}
        for notes in (here, there)
    )
    return len(in_deck), len(in_deck & elsewhere)


def _listed(names: Iterable[str]) -> str:
    """Joins names for display, but not all of them if there are many."""
    names = sorted(names)
    return ", ".join(names[:10]) + (" ..." if len(names) > 10 else "")


def shorten(text: str, limit: int) -> str:
    """Cuts text for display."""
    return text[:limit] + "..." if len(text) > limit else text


def _normalized(text: str) -> str:
    return naming.nfc(text).strip()


def _id_of(note: Any) -> str:
    return anki_ops.text_of(note, cols.identifier).strip()


def _update_fields(note: Any, values: dict[str, str]) -> list[str]:
    """Writes new values into a note's fields and describes the ones that changed."""
    changes = []
    for name, value in values.items():
        old = _normalized(note[name])
        new = _normalized(value)
        if old != new:
            note[name] = new
            changes.append(f"{name}: '{shorten(old, 50)}' → '{shorten(new, 50)}'")
    return changes


def is_managed_tag(tag: str) -> bool:
    """Checks whether the add-on owns a tag. All others are the user's or Anki's."""
    tag = tag.casefold()
    return tag == cols.TAG_ROOT or tag.startswith(f"{cols.TAG_ROOT}::")


def _update_tags(note: Any, new_tags: list[str]) -> list[str]:
    """Replaces the add-on's own tags and describes what changed."""
    managed = {naming.folded(t): t for t in note.tags if is_managed_tag(t)}
    wanted = {naming.folded(t): t for t in new_tags}
    added = sorted(wanted[tag] for tag in wanted.keys() - managed.keys())
    removed = sorted(managed[tag] for tag in managed.keys() - wanted.keys())
    if not added and not removed:
        return []
    note.tags = [t for t in note.tags if not is_managed_tag(t)] + list(wanted.values())
    changes = []
    if added:
        changes.append(f"Tags added: {', '.join(added)}")
    if removed:
        changes.append(f"Tags removed: {', '.join(removed)}")
    return changes
