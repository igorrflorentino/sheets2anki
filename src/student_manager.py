"""Students of the connected spreadsheets: finding them, and removing their data.

A note belongs to a student if its note type is registered for that student *and* its ID
starts with the student's name. Deck names are no evidence: the user may have a deck of
their own with the same structure.
"""

from collections.abc import Callable
from collections.abc import Iterator
from typing import Any
from typing import NamedTuple

from . import anki_ops
from .background import run_off_thread
from .config_manager import get_enabled_students
from .config_manager import get_remote_decks
from .config_manager import get_students_with_sync_history
from .config_manager import is_auto_remove_disabled_students
from .config_manager import is_sync_missing_students_notes
from .config_manager import remove_students_from_sync_history
from .config_manager import unclear_notes
from .config_manager import unregister_note_types
from .debug import add_debug_message
from .decks import gid_in_use
from .decks import own_area
from .note_types import note_type_owners
from .remote_deck import getRemoteDeck
from .remote_deck import row_students
from .sheet_url import RemoteDeckError
from .sheet_url import download_settings_for
from .templates_and_definitions import DEFAULT_STUDENT
from .templates_and_definitions import identifier

# What rows without a student were filed under, in this and in older versions.
MISSING_STUDENTS = frozenset({DEFAULT_STUDENT, "[MISSING STUDENTS]", "[MISSING S.]"})


def discover_students(
    col: Any, deck_key: str, is_cancelled: Callable[[], bool] = lambda: False
) -> set[str]:
    """
    Downloads a connected spreadsheet and returns the students it names.

    Args:
        is_cancelled: See ``run_off_thread``.

    Raises:
        RemoteDeckError: The spreadsheet could not be read.
        OperationCancelled: ``is_cancelled`` returned True.
    """
    url = get_remote_decks()[deck_key]["remote_deck_url"]
    settings = download_settings_for(url, gid_in_use(col, deck_key))
    remote_deck = run_off_thread(getRemoteDeck, is_cancelled=is_cancelled, **settings)
    found = {student for row in remote_deck.notes for student in row_students(row)}
    return found - {DEFAULT_STUDENT}


def discover_all_students(
    col: Any, is_cancelled: Callable[[], bool] = lambda: False
) -> tuple[set[str], list[str]]:
    """
    Downloads all connected spreadsheets and returns the students they name.

    Returns:
        The students, and one readable error for each spreadsheet that could not be read.

    Raises:
        OperationCancelled: ``is_cancelled`` returned True.
        MetaStoreError: The settings, which have the links, cannot be read.
    """
    found: set[str] = set()
    errors = []
    for deck_key, deck_info in get_remote_decks().items():
        name = deck_info.get("remote_deck_name") or deck_key
        try:
            found |= discover_students(col, deck_key, is_cancelled)
        except RemoteDeckError as e:
            add_debug_message(f"No students from '{name}': {e}", "STUDENT_MANAGER")
            errors.append(f"{name}: {e}")
    return found, errors


def get_students_to_remove() -> set[str]:
    """
    Returns the students whose data a sync removes: those with note types in a connected
    deck, or synchronized before, who are not enabled now.

    Always empty unless the user turned the automatic removal on.
    """
    if not is_auto_remove_disabled_students():
        return set()
    enabled = set(get_enabled_students())
    if is_sync_missing_students_notes():
        enabled |= MISSING_STUDENTS
    # The history alone does not know everyone, for example after a disconnected deck was
    # connected again.
    owners = {
        student
        for deck_info in get_remote_decks().values()
        for student, _ in note_type_owners(deck_info).values()
        if student
    }
    return (owners | get_students_with_sync_history()) - enabled


class StudentNoteType(NamedTuple):
    """
    A note type of one student in one local deck, with the notes the add-on created for
    it there.
    """

    student: str
    note_type_id: int
    note_ids: list[int]
    deck_ids: list[int]


def _belongs_to(note: Any, student: str) -> bool:
    return identifier in note and note[identifier].startswith(f"{student}_")


def _data_of(col: Any, students: set[str]) -> Iterator[StudentNoteType]:
    """
    Finds the data of students in the local decks of all connected spreadsheets.

    Only registered note types count. Whether another one with the right name belongs to a
    spreadsheet can only be told from its rows, and the sync asks again if it does.
    """
    for deck_key, deck_info in get_remote_decks().items():
        # Notes the user moved out of the deck stay, as they do in every sync.
        area = own_area(col, deck_key)
        in_area = set(anki_ops.note_ids_in_decks(col, area))
        # So do those that may come from another spreadsheet.
        in_area -= unclear_notes(deck_info)
        for note_type_id, (student, _) in note_type_owners(deck_info).items():
            if student is None or student not in students:
                continue
            candidates = in_area & set(anki_ops.note_ids_of_types(col, [note_type_id]))
            note_ids = [
                note_id
                for note_id in sorted(candidates)
                if _belongs_to(col.get_note(note_id), student)
            ]
            yield StudentNoteType(student, note_type_id, note_ids, area)


def count_student_notes(col: Any, students: set[str]) -> dict[str, int]:
    """Returns how many notes ``remove_student_data`` would remove, by student."""
    counts = dict.fromkeys(sorted(students), 0)
    for data in _data_of(col, students):
        counts[data.student] += len(data.note_ids)
    return counts


def remove_student_data(col: Any, students: set[str]) -> dict[str, int]:
    """
    Removes the notes of students from all connected decks, and their note types once
    nothing uses them. Empty subdecks are left to the end of the sync.

    Returns:
        How many notes were removed, by student, without those who had none.
    """
    found = list(_data_of(col, students))
    removed = dict.fromkeys(sorted(students), 0)
    for data in found:
        anki_ops.remove_notes_from_decks(col, data.note_ids, data.deck_ids)
        removed[data.student] += len(data.note_ids)
    gone = anki_ops.remove_unused_note_types(col, [data.note_type_id for data in found])
    # Those of other profiles stay registered, or a sync there would not know the notes.
    unregister_note_types(gone)
    remove_students_from_sync_history(students)
    add_debug_message(
        f"Removed {sum(removed.values())} notes and {len(gone)} note types of "
        f"{len(students)} student(s)",
        "STUDENT_MANAGER",
    )
    return {student: count for student, count in removed.items() if count}
