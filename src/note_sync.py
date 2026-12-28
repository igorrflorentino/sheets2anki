"""Applies the rows of a ``RemoteDeck`` to the notes of the local deck.

Each row produces one note per enabled student, plus a reverse note if the REVERSE
column is filled. A note is identified by its ID field, ``{student}_{row id}`` with
``_REV`` for reverse notes, which never changes after creation.

What a sync may touch, for one deck:

- its *area*, the local deck and its subdecks without those of other spreadsheets;
- notes of its own note types that the user moved elsewhere: they are updated where they
  are, and never moved back or deleted. One in the area comes first, and those of another
  spreadsheet that shared the note types are left alone (``NoteSync._moved_notes``);
- nothing else. Notes of other note types belong to the user or to another spreadsheet,
  and so do those the user made by hand with a note type of the add-on.
"""

from collections.abc import Callable
from collections.abc import Iterable
from collections.abc import Iterator
from collections.abc import Mapping
from dataclasses import dataclass
from functools import partial
from typing import Any

from . import anki_ops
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
from .config_manager import update_deck_info
from .debug import add_debug_message
from .decks import get_subdeck_name
from .decks import local_deck
from .decks import own_area
from .naming import KeyParts
from .naming import split_key
from .note_types import DeckNoteTypes
from .note_types import add_fields_of
from .note_types import group_by_student
from .note_types import known_students
from .remote_deck import RemoteDeck
from .remote_deck import has_reverse
from .remote_deck import is_marked_for_sync
from .remote_deck import row_id
from .remote_deck import row_students
from .sync_stats import SyncStats
from .templates_and_definitions import DEFAULT_STUDENT

# A sync that would delete at least this many notes and this share of the deck, or the
# whole deck, is more likely a mistake in the spreadsheet than an intention.
MASS_DELETION_MIN = 10
MASS_DELETION_SHARE = 0.3

# If a student has fewer notes than this, and the spreadsheet does not have the question
# of any, that proves nothing: somebody may have corrected it.
FEW_NOTES = 3

# Why no row asks for a note that exists
OBSOLETE = "obsolete"  # The row was deleted.
DISABLED_STUDENT = "disabled_student"
NOT_LISTED = "not_listed"  # The row lost the name of the student, or its REVERSE.
SYNC_DISABLED = "sync_disabled"

_STUDENT_SETTINGS = "Tools → Sheets2Anki → Configure Students Globally"

# Gets the name of the deck, the number of notes to delete and of those in the deck, and
# the disabled students some of them belong to.
ConfirmDeletion = Callable[[str, int, int, list[str]], bool]
Progress = Callable[[int, int], None]
# By the student their note type is registered for: the ids of notes, and the key of each
NotesByStudent = dict[str | None, dict[int, str]]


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

    def field_values(self) -> dict[str, str]:
        """Returns the content of every note field."""
        values = {name: self.row.get(name, "").strip() for name in cols.NOTE_FIELDS}
        values[cols.identifier] = self.key
        # Clozes only work in the question of a cloze note. Everywhere else the markup
        # would be shown as it is.
        clean = clean_cloze_formatting
        if self.kind == naming.CLOZE:
            values[cols.question] = normalize_cloze_markup(values[cols.question])
        else:
            values[cols.question] = clean(values[cols.question])
        values[cols.answer] = clean(values[cols.answer])
        return values

    def summary(self) -> str:
        """Returns the front of the card, shortened."""
        front = cols.reverse if self.kind == naming.REVERSE else cols.question
        return shorten(self.row.get(front, ""), 100)


# =============================================================================
# SYNC
# =============================================================================


def is_mass_deletion(count: int, total: int) -> bool:
    """Checks whether a deletion is large enough to ask the user first."""
    everything = count == total and count > 2
    large = count >= MASS_DELETION_MIN and count >= total * MASS_DELETION_SHARE
    return everything or large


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
        progress: Progress | None = None,
    ) -> None:
        self.col = col
        self.remote = remote_deck
        self.confirm_deletion = confirm_deletion
        self.progress = progress or (lambda _done, _total: None)
        self.stats = SyncStats()
        self.stats.set_remote_metrics(remote_deck.get_statistics())
        # Students with notes in this deck, known once the spreadsheet was read
        self.synced_students: set[str] = set()

        self.students = set(get_enabled_students())
        if is_sync_missing_students_notes():
            self.students.add(DEFAULT_STUDENT)

        self._rows: dict[str, list[dict[str, Any]]] = {}
        for row in remote_deck.notes:
            if row_id(row):
                self._rows.setdefault(row_id(row), []).append(row)

        self._deck_key = get_deck_id(deck_url)
        deck = local_deck(col, get_remote_decks()[self._deck_key])
        if deck is None:
            raise ValueError("The local deck does not exist.")
        self.deck_name = deck["name"]
        self._area = set(own_area(col, self._deck_key))
        self._in_area = set(anki_ops.note_ids_in_decks(col, self._area))
        self.note_types = DeckNoteTypes(col, deck_url, self._area)
        self._known_prefixes = tuple(map(_key_prefix, known_students()))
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
        self.synced_students = {note.student for note in wanted.values()}
        self.note_types.adopt_by_name(self._are_ours)
        existing = self._existing_notes(wanted)
        for done, note in enumerate(wanted.values(), 1):
            self._apply(note, next(iter(existing.get(note.key, ())), None))
            self.progress(done, len(wanted))
        self._remove_outdated(existing, set(wanted))
        return self.stats

    # -- reading the spreadsheet ----------------------------------------------

    def _report_sheet_problems(self) -> None:
        duplicates = self.remote.duplicate_ids
        if duplicates:
            self.stats.add_error(
                f"Duplicate IDs in the spreadsheet ({len(duplicates)}): "
                f"{_listed(duplicates)}. "
                f"Each '{cols.identifier}' must be unique: a note gets the content of "
                f"the last row that has its ID."
            )
        headers = self.remote.headers
        repeated = [
            name for name in cols.ALL_AVAILABLE_COLUMNS if headers.count(name) > 1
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

    def _report_unknown_students(self) -> None:
        """Explains why no row leads to a note. A new user may not know about students."""
        students = {
            student
            for rows in self._rows.values()
            for row in rows
            if is_marked_for_sync(row)
            for student in row_students(row)
        }
        if students:
            self.stats.warnings.append(
                f"None of the students in the spreadsheet is enabled, so nothing was "
                f"synchronized: {_listed(students)}. Choose whose notes you want in "
                f"{_STUDENT_SETTINGS}."
            )

    def _wanted_notes(self) -> dict[str, WantedNote]:
        wanted: dict[str, WantedNote] = {}
        for rows in self._rows.values():
            for row in rows:
                if not is_marked_for_sync(row):
                    self.stats.skipped += 1
                    continue
                for note in self._notes_of_row(row):
                    before = wanted.get(note.key)
                    wanted[note.key] = note
                    if before and row_id(before.row) != row_id(row):
                        self.stats.add_error(
                            f"Rows '{row_id(before.row)}' ({before.student}) and "
                            f"'{row_id(row)}' ({note.student}) lead to the same note "
                            f"'{note.key}'. Only the last is synchronized: rename one "
                            f"of the IDs."
                        )
        return wanted

    def _notes_of_row(self, row: dict[str, Any]) -> Iterator[WantedNote]:
        question = row.get(cols.question, "")
        is_cloze = bool(self._cloze_numbers(question))
        if has_cloze_deletion(question) and not is_cloze:
            self.stats.warnings.append(
                f"Row {row_id(row)}: this version of Anki does not accept the cloze in "
                f"'{cols.question}', so its text is shown without a gap. Number clozes "
                f"from 1, as in {{{{c1::text}}}}."
            )
        for student in row_students(row):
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
        notes = anki_ops.note_ids_of_types(self.col, note_type_ids)
        return self._in_area.intersection(notes)

    def _are_ours(self, note_type_ids: list[int]) -> bool:
        """
        Checks whether note types of one student belong to this spreadsheet, although they
        are not registered.
        """
        notes = set(anki_ops.note_ids_of_types(self.col, note_type_ids))
        # The user may have kept the deck of last year's spreadsheet. If both have the same
        # title, version 3.0.3 used the same note types for them.
        parts = (notes & self._in_area, notes - self._in_area)
        return self._is_source_of(notes) and all(
            len(part) < FEW_NOTES or self._is_source_of(part) for part in parts
        )

    def _unregistered_notes(self, own: set[int]) -> tuple[set[int], set[int], set[int]]:
        """
        Judges the notes in this deck whose note type is not registered for it. Version
        3.0.3 lost track of some note types, and used others for two spreadsheets.

        Args:
            own: The notes in this deck whose note type is registered.

        Returns:
            Those that come from this spreadsheet, those that most likely do, because the
            rest of the deck does, and those that seem to come from another one.
        """
        types = self.note_types
        in_deck = set(anki_ops.note_type_ids_in_decks(self.col, self._area))
        unregistered = in_deck & anki_ops.add_on_note_type_ids(self.col)
        unregistered -= types.registered
        ours: set[int] = set()
        likely: set[int] = set()
        others: set[int] = set()
        for group in group_by_student(self.col, unregistered - types.foreign):
            notes = self._of_types(group)
            if self._is_source_of(notes):
                ours |= notes
            elif len(notes) < FEW_NOTES:
                likely |= notes
            else:
                others |= notes
        if likely and not self._is_source_of(own | ours | likely | others):
            others |= likely
            likely = set()
        return ours, likely, others | self._of_types(unregistered & types.foreign)

    def _existing_notes(self, wanted: Mapping[str, WantedNote]) -> dict[str, list[Any]]:
        """
        Returns the notes this sync may touch, by key. If several notes have the same key,
        the one to synchronize comes first.
        """
        own = self._of_types(self.note_types.registered)
        ours, likely, others = self._unregistered_notes(own)
        found: dict[str, list[Any]] = {}
        for note_id in sorted(own) + sorted(ours):
            note = self.col.get_note(note_id)
            key = self._key_of(note)
            # A note no row asks for may be deleted, so it has to look like one of ours.
            if key in wanted or (note_id in own and self._is_ours(note)):
                found.setdefault(key, []).append(note)
        self._add_missing_notes(found, wanted, likely, others)
        self._add_missing_notes(found, wanted, *self._moved_notes(found))

        copies = [key for key in wanted if len(found.get(key, ())) > 1]
        for key in copies:
            found[key].sort(key=partial(_fitness, wanted=wanted[key]), reverse=True)
        if copies:
            self.stats.warnings.append(
                f"{len(copies)} note(s) exist more than once in Anki, with the same "
                f"'{cols.identifier}': {_listed(copies)}. Only the one that fits the "
                f"spreadsheet best is synchronized, or else the one with most reviews. "
                f"Delete the others in the Browser if you do not need them."
            )
        return found

    def _add_missing_notes(
        self,
        found: dict[str, list[Any]],
        wanted: Mapping[str, WantedNote],
        likely: set[int],
        others: set[int],
    ) -> None:
        """
        Adds notes for the rows that have none yet.

        Args:
            likely: Notes that most likely come from this spreadsheet.
            others: Notes that need the question of the row.
        """
        missing = wanted.keys() - found.keys()
        left_alone = set()
        for note_id in sorted(likely | others):
            note = self.col.get_note(note_id)
            key = self._key_of(note)
            if key not in missing:
                continue
            # The names of the note types of "Bio - Ana" for Silva, and of those of "Bio"
            # for "Ana - Silva", are the same. Older versions confused them.
            owner = self.note_types.owners.get(note.mid)
            is_likely = note_id in likely and (
                owner is None or owner[0] == wanted[key].student
            )
            if is_likely or self._is_source_of([note_id]):
                found.setdefault(key, []).append(note)
            else:
                left_alone.add(key)
        if left_alone := left_alone - found.keys():
            self.stats.warnings.append(
                f"{len(left_alone)} note(s) in Anki have the '{cols.identifier}' of a "
                f"row, but another question: {_listed(left_alone)}. They may come from "
                f"another spreadsheet, so they stay as they are, and the rows get notes "
                f"of their own. Delete the old ones in the Browser if you do not need "
                f"them."
            )

    def _moved_notes(self, found: Mapping[str, list[Any]]) -> tuple[set[int], set[int]]:
        """
        Returns the notes the user moved to other decks, as ``_add_missing_notes`` needs
        them.

        Version 3.0.3 used the same note types for another spreadsheet with the same title,
        for example the one of last year. If the user keeps its deck, its notes must not
        get the content of this one. They have counterparts in this deck, which a note
        that was moved has not. If most have one, the others are left out as well. If only
        some have, or there are too few to tell, the questions decide.
        """
        note_ids = anki_ops.note_ids_of_types(self.col, self.note_types.exclusive)
        elsewhere = map(self.col.get_note, sorted({*note_ids} - self._in_area))
        here = self._by_student(note for notes in found.values() for note in notes)
        there = self._by_student(elsewhere)

        likely: set[int] = set()
        others: set[int] = set()
        for student, notes in there.items():
            in_deck, counterparts = _count_counterparts(student, here, there)
            if 2 * counterparts > in_deck:
                continue
            is_clear = in_deck >= FEW_NOTES or len(notes) < FEW_NOTES
            if (is_clear and not counterparts) or self._is_source_of(notes):
                likely.update(notes)
            else:
                others.update(notes)
        return likely, others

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
            prefixes += (_key_prefix(student),)
        return _normalized(_id_of(note)).casefold().startswith(prefixes)

    # -- creating and updating ------------------------------------------------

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
            add_debug_message(f"Error processing {wanted.key}: {e!r}", "NOTE_SYNC")
            self.stats.add_error(f"Error processing {wanted.key}: {e}")
            return
        if changes:
            self.stats.updated += 1
            self.stats.update_details.append({**detail, "changes": changes})
        else:
            self.stats.unchanged += 1

    def _create(self, wanted: WantedNote) -> None:
        note = self.col.new_note(self.note_types.get(wanted.student, wanted.kind))
        for name, value in wanted.field_values().items():
            note[name] = value
        note.tags = list(wanted.row.get("tags", []))
        self.col.add_note(note, self._target_deck(wanted))

    def _update(self, wanted: WantedNote, note: Any) -> list[str]:
        """Brings a note up to date and returns a description of each change."""
        changes = []
        note_type = self.note_types.get(wanted.student, wanted.kind)
        if note.mid != note_type["id"]:
            changes.append(
                f"Note type: '{note.note_type()['name']}' → '{note_type['name']}'"
            )
            note = self._change_note_type(note, note_type, wanted)
        elif len(note.fields) != len(note_type["flds"]):
            note.load()  # Another note got this type, and brought a field with it.

        content = _update_fields(note, wanted.field_values())
        content += _update_tags(note, wanted.row.get("tags", []))
        if content:
            self.col.update_note(note)
        changes += content
        if changes:
            # The cards of an unchanged row stay where the user arranged them.
            changes += self._move_cards(note, self._target_deck(wanted))
        return changes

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
            self._go_on_with_best_card(note, 0)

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
        self.col.models.change_notetype_of_notes(request)

        note = self.col.get_note(note.id)
        if is_cloze and not was_cloze:
            numbers = self._cloze_numbers(wanted.row[cols.question])
            self._go_on_with_best_card(note, numbers[0] - 1)
        return note

    def _go_on_with_best_card(self, note: Any, ordinal: int) -> None:
        """Gives this ordinal to the card with most reviews, in exchange for its own."""
        cards = note.cards()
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

    def _move_cards(self, note: Any, target: int) -> list[str]:
        """Moves cards to their subdeck, unless the user keeps them outside the area."""
        in_place: list[Any] = []
        in_filtered: list[Any] = []
        for card in note.cards():
            home = anki_ops.home_deck_id(card)
            if home != target and home in self._area:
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

    def _remove_outdated(
        self, existing: dict[str, list[Any]], wanted: set[str]
    ) -> None:
        leftover = [
            (key, note)
            for key, notes in existing.items()
            if key not in wanted
            for note in notes
        ]
        if leftover and self.remote.valid_note_lines == 0:
            self.stats.add_error(
                f"Sync safety: the spreadsheet returned no valid rows (every row had "
                f"an empty '{cols.identifier}'). Skipped deletion of {len(leftover)} "
                f"existing note(s) to prevent accidental data loss. Verify the "
                f"sheet/tab is correct and not empty, then sync again."
            )
            return

        deletable = {OBSOLETE}
        if is_auto_remove_disabled_students():
            deletable |= {DISABLED_STUDENT, NOT_LISTED}
        doomed = []
        disabled = set()
        for key, note in leftover:
            reason, parts = self._why_outdated(key, note)
            if reason not in deletable:
                add_debug_message(f"Note {key} is kept: {reason}", "NOTE_SYNC")
                continue
            doomed.append((key, note, reason, parts))
            if parts and reason == DISABLED_STUDENT:
                disabled.add(parts.student)
        total = sum(map(len, existing.values()))
        if self._may_delete(len(doomed), total, sorted(disabled)):
            anki_ops.remove_notes_from_decks(
                self.col, [note.id for _, note, _, _ in doomed], self._area
            )
            for key, note, reason, parts in doomed:
                self._record_deletion(key, note, reason, parts)

    def _why_outdated(self, key: str, note: Any) -> tuple[str, KeyParts | None]:
        """Finds out why no row asks for a note."""
        candidates = split_key(key, self._rows)
        student, kind = self.note_types.owners.get(note.mid, (None, ""))
        if student and key.startswith(f"{student}_"):
            # The note type tells which of the possible readings is right.
            candidates = [parts for parts in candidates if parts.student == student]
            same_kind = [
                parts
                for parts in candidates
                if parts.is_reverse == (kind == naming.REVERSE)
            ]
            candidates = same_kind or candidates
        reasons = {self._why_unwanted(parts): parts for parts in candidates}
        # Whenever it is not clear which row a note belongs to, the reading that keeps
        # the note wins.
        for reason in (SYNC_DISABLED, DISABLED_STUDENT, NOT_LISTED):
            if reason in reasons:
                return reason, reasons[reason]
        return OBSOLETE, None

    def _why_unwanted(self, parts: KeyParts) -> str:
        if parts.student not in self.students:
            # Whatever the row says now: the removal before the sync (see
            # ``student_manager``) does not look at it either.
            return DISABLED_STUDENT
        if not any(map(is_marked_for_sync, self._rows[parts.row_id])):
            # The user switched the row off; its notes stay as they are.
            return SYNC_DISABLED
        return NOT_LISTED

    def _may_delete(self, count: int, total: int, disabled: list[str]) -> bool:
        """
        Asks the user before a large deletion.

        After a refusal, every deletion in this deck needs their consent until there is
        nothing left to delete. By then it also has the notes of the new rows, so those
        they wanted to keep may look like a small part of it.

        So does every deletion of notes of disabled students. The sync asked about those it
        knew of before it began (see ``student_manager``), and these are not among them.
        """
        info = get_remote_decks()[self._deck_key]
        declined_before = bool(info.get("deletion_declined"))
        is_risky = declined_before or bool(disabled) or is_mass_deletion(count, total)
        declines = (
            count > 0
            and is_risky
            and not self.confirm_deletion(self.deck_name, count, total, disabled)
        )
        if declines != declined_before:
            update_deck_info(self._deck_key, deletion_declined=declines)
        if declines:
            self.stats.warnings.append(
                f"Sync safety: the spreadsheet no longer contains {count} of {total} "
                f"notes{disabled_students_hint(disabled)}. They were kept. Check the "
                f"spreadsheet, then sync again."
            )
        return count > 0 and not declines

    def _record_deletion(
        self, key: str, note: Any, reason: str, parts: KeyParts | None
    ) -> None:
        student, note_id = parts[:2] if parts else self._display_parts(key, note)
        question = note[cols.question] if cols.question in note else ""
        self.stats.deleted += 1
        self.stats.deletion_details.append(
            {
                "student_note_id": key,
                "student": student,
                "note_id": note_id,
                "reason": reason,
                "question": shorten(question, 100),
            }
        )

    def _display_parts(self, key: str, note: Any) -> tuple[str, str]:
        student = self.note_types.owners.get(note.mid, (None, ""))[0]
        if student and key.startswith(f"{student}_"):
            return student, key[len(student) + 1 :]
        return extract_student_from_student_note_id(key)


def create_or_update_notes(
    col: Any,
    remote_deck: RemoteDeck,
    deck_url: str,
    confirm_deletion: ConfirmDeletion = _never_confirm,
    progress: Progress | None = None,
) -> SyncStats:
    """Synchronizes the notes of one connected deck (see ``NoteSync``)."""
    return NoteSync(col, remote_deck, deck_url, confirm_deletion, progress).run()


# =============================================================================
# COMPARISON
# =============================================================================


def _fitness(note: Any, wanted: WantedNote) -> tuple[int, int]:
    """
    Orders several notes with the same ID. The highest one is synchronized.

    An older version made two notes of two new rows with the same ID. Writing the text of
    one row into the note of the other would lose a question, with its reviews.
    """
    fitting = sum(
        name in note and note[name] == _normalized(value)
        for name, value in wanted.field_values().items()
    )
    return fitting, sum(card.reps for card in note.cards())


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


def _key_prefix(student: str) -> str:
    """Returns how the IDs of a student's notes start, without regard to case."""
    return f"{_normalized(student).casefold()}_"


def _id_of(note: Any) -> str:
    return note[cols.identifier].strip() if cols.identifier in note else ""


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
    managed = {_normalized(t).casefold(): t for t in note.tags if is_managed_tag(t)}
    wanted = {_normalized(t).casefold(): t for t in new_tags}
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
