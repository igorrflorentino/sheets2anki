"""Applies the rows of a ``RemoteDeck`` to the notes of the local deck.

Each row produces one note per enabled student, plus a reverse note if the REVERSE
column is filled. A note is identified by its ID field, ``{student}_{row id}`` with
``_REV`` for reverse notes, which never changes after creation.

What a sync may touch, for one deck:

- its *area*, the local deck and its subdecks without those of other spreadsheets;
- notes of its own note types that the user moved elsewhere: they are updated where they
  are, and never moved back or deleted;
- nothing else. Notes of other note types belong to the user or to another spreadsheet,
  and so do those the user made by hand with a note type of the add-on.
"""

from collections.abc import Callable
from collections.abc import Iterable
from collections.abc import Iterator
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from . import anki_ops
from . import naming
from . import templates_and_definitions as cols
from .cloze import clean_cloze_formatting
from .cloze import has_cloze_deletion
from .cloze import normalize_cloze_markup
from .config_manager import get_deck_id
from .config_manager import get_deck_local_id
from .config_manager import get_enabled_students
from .config_manager import get_remote_decks
from .config_manager import is_auto_remove_disabled_students
from .config_manager import is_sync_missing_students_notes
from .config_manager import update_deck_info
from .debug import add_debug_message
from .decks import get_subdeck_name
from .decks import own_area
from .naming import KeyParts
from .naming import split_key
from .note_types import DeckNoteTypes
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

# Why no row asks for a note that exists
OBSOLETE = "obsolete"  # The row was deleted.
DISABLED_STUDENT = "disabled_student"
NOT_LISTED = "not_listed"  # The row lost the name of the student, or its REVERSE.
SYNC_DISABLED = "sync_disabled"

_STUDENT_SETTINGS = "Tools → Sheets2Anki → Configure Students Globally"

ConfirmDeletion = Callable[[str, int, int], bool]
Progress = Callable[[int, int], None]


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


def _never_confirm(_deck: str, _count: int, _total: int) -> bool:
    return False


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

        deck = anki_ops.own_deck(col, get_deck_local_id(deck_url))
        if deck is None:
            raise ValueError("The local deck does not exist.")
        self.deck_name = deck["name"]
        self._deck_key = get_deck_id(deck_url)
        self._area = set(own_area(col, self._deck_key))
        self.note_types = DeckNoteTypes(col, deck_url)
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
        self.note_types.adopt_by_name(
            lambda ids: self._is_source_of(anki_ops.note_ids_of_types(self.col, ids))
        )
        existing = self._existing_notes(wanted)
        for done, note in enumerate(wanted.values(), 1):
            self._apply(note, existing.get(note.key))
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
                f"Each '{cols.identifier}' must be unique: only the last row with an "
                f"ID is synchronized for each student."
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

    def _lost_notes(self, in_area: set[int]) -> set[int]:
        """
        Returns the notes from this spreadsheet whose note type is not registered.

        An older version lost track of some note types when it renamed a deck.
        """
        types = self.note_types
        unknown = anki_ops.add_on_note_type_ids(self.col).intersection(
            anki_ops.note_type_ids_in_decks(self.col, self._area)
        )
        lost: set[int] = set()
        for note_type_id in unknown - types.registered - types.foreign:
            notes = in_area.intersection(
                anki_ops.note_ids_of_types(self.col, [note_type_id])
            )
            if self._is_source_of(notes):
                lost |= notes
        return lost

    def _existing_notes(self, wanted: Mapping[str, WantedNote]) -> dict[str, Any]:
        """Returns the notes this sync may touch, by key."""
        in_area = set(anki_ops.note_ids_in_decks(self.col, self._area))
        types = self.note_types
        own = in_area & set(anki_ops.note_ids_of_types(self.col, types.registered))
        # Some notes are only recognized by a key that is in the spreadsheet: those the
        # user moved to another deck, those whose note type is not registered, and those
        # that do not look like notes of the add-on.
        moved = anki_ops.note_ids_of_types(self.col, types.exclusive)
        lost = self._lost_notes(in_area)

        found: dict[str, Any] = {}
        copies: set[str] = set()
        for note_id in sorted(own) + sorted({*moved, *lost} - own):
            note = self.col.get_note(note_id)
            key = self._key_of(note)
            if key not in wanted and not (note_id in own and self._is_ours(note)):
                continue
            if key in found:
                copies.add(key)
                row = wanted.get(key)
                if _fitness(note, row) <= _fitness(found[key], row):
                    continue
            found[key] = note
        if copies:
            self.stats.warnings.append(
                f"{len(copies)} note(s) exist more than once in Anki, with the same "
                f"'{cols.identifier}': {_listed(copies)}. Only the one that fits the "
                f"spreadsheet best is synchronized, or else the one with most reviews. "
                f"Delete the others in the Browser if you do not need them."
            )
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
        Changes the note type in place, so the card keeps its review history.

        When a question gets its first cloze, or loses the last one, the card with most
        reviews goes on as the card of the first cloze, or as the only card.
        """
        was_cloze = note.note_type()["type"] == 1
        is_cloze = wanted.kind == naming.CLOZE
        if was_cloze and not is_cloze:
            self._go_on_with_best_card(note, 0)

        info = self.col.models.change_notetype_info(
            old_notetype_id=note.mid, new_notetype_id=new_type["id"]
        )
        request = info.input
        request.note_ids.append(note.id)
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

    def _remove_outdated(self, existing: dict[str, Any], wanted: set[str]) -> None:
        leftover = {key: note for key, note in existing.items() if key not in wanted}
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
        for key, note in leftover.items():
            reason, parts = self._why_outdated(key, note)
            if reason in deletable:
                doomed.append((key, note, reason, parts))
            else:
                add_debug_message(f"Note {key} is kept: {reason}", "NOTE_SYNC")
        if self._may_delete(len(doomed), len(existing)):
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
        active = [row for row in self._rows[parts.row_id] if is_marked_for_sync(row)]
        if not active:
            # The user switched the row off; its notes stay as they are.
            return SYNC_DISABLED
        listed = any(parts.student in row_students(row) for row in active)
        if listed and parts.student not in self.students:
            return DISABLED_STUDENT
        return NOT_LISTED

    def _may_delete(self, count: int, total: int) -> bool:
        """
        Asks the user before a large deletion.

        After a refusal, every deletion in this deck needs their consent until there is
        nothing left to delete. By then it also has the notes of the new rows, so those
        they wanted to keep may look like a small part of it.
        """
        info = get_remote_decks()[self._deck_key]
        declined_before = bool(info.get("deletion_declined"))
        must_ask = count > 0 and (declined_before or is_mass_deletion(count, total))
        declines = must_ask and not self.confirm_deletion(self.deck_name, count, total)
        if declines != declined_before:
            update_deck_info(self._deck_key, deletion_declined=declines)
        if declines:
            self.stats.warnings.append(
                f"Sync safety: the spreadsheet no longer has a row for {count} of "
                f"{total} notes. They were kept. Check the spreadsheet, then sync again."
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


def _fitness(note: Any, wanted: WantedNote | None) -> tuple[int, int]:
    """
    Orders several notes with the same ID. The highest one is synchronized.

    An older version made two notes of two new rows with the same ID. Writing the text of
    one row into the note of the other would lose a question, with its reviews.
    """
    values = wanted.field_values() if wanted else {}
    fitting = sum(
        name in note and note[name] == _normalized(value)
        for name, value in values.items()
    )
    return fitting, sum(card.reps for card in note.cards())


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
