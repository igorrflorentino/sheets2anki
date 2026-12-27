"""Creates, finds, renames and updates the note types of connected decks.

Each deck has up to three note types per student (Basic, Cloze, Reverse). Their ids are
registered in ``meta.json``; the id, not the name, says which note type belongs to what.
Losing track of one means recreating its notes and with them the review history.
"""

import copy
from typing import Any

from . import naming
from .config_manager import get_deck_id
from .config_manager import get_disconnected_decks
from .config_manager import get_global_student_config
from .config_manager import get_remote_decks
from .config_manager import register_note_types
from .config_manager import unique_names
from .config_manager import update_deck_info
from .debug import add_debug_message
from .templates_and_definitions import DEFAULT_STUDENT
from .templates_and_definitions import NOTE_FIELDS
from .templates_and_definitions import create_card_template

# (student, kind); the student is None for a note type that does not name one.
Owner = tuple[str | None, str]


def known_students() -> list[str]:
    """Returns every student the add-on has heard of, each once."""
    students = get_global_student_config()
    return unique_names(
        (
            *students["enabled_students"],
            *students["available_students"],
            *students["sync_history"],
            DEFAULT_STUDENT,
        )
    )


def note_type_owners(deck_info: dict[str, Any]) -> dict[int, Owner]:
    """Returns the student and kind of each note type registered for a deck."""
    students = known_students()
    deck = naming.nfc(deck_info.get("remote_deck_name") or "")
    owners = {}
    for note_type_id, name in deck_info["note_types"].items():
        owner = naming.parse_note_type_name(naming.nfc(name), deck, students)
        if owner:
            owners[int(note_type_id)] = owner
    return owners


def note_types_of_other_decks(deck_key: str) -> set[int]:
    """Returns the note types registered for other spreadsheets, connected or not."""
    return {
        int(note_type_id)
        for decks in (get_remote_decks(), get_disconnected_decks())
        for key, info in decks.items()
        if key != deck_key
        for note_type_id in info["note_types"]
    }


class DeckNoteTypes:
    """Finds the note types of one deck, creating those that do not exist yet."""

    def __init__(self, col: Any, url: str) -> None:
        self._col = col
        self._url = url
        deck_key = get_deck_id(url)
        deck_info = get_remote_decks()[deck_key]
        self._deck = deck_info["remote_deck_name"]
        self._foreign = note_types_of_other_decks(deck_key)
        self.registered = {int(i) for i in deck_info["note_types"]}
        self.owners = note_type_owners(deck_info)
        self._cache: dict[Owner, dict[str, Any]] = {}
        for note_type_id, owner in self.owners.items():
            note_type = col.models.get(note_type_id)
            if note_type and owner[0]:
                self._cache.setdefault(owner, note_type)

    @property
    def exclusive(self) -> set[int]:
        """Note types registered for this deck and no other."""
        return self.registered - self._foreign

    @property
    def foreign(self) -> set[int]:
        """Note types registered only for other decks."""
        return self._foreign - self.registered

    def adopt_by_name(self) -> None:
        """
        Registers note types that exist in Anki but are missing from ``meta.json``.

        This is what saves the review history after the file was lost or restored from
        an old backup.
        """
        for student in known_students():
            for kind in naming.KINDS:
                if (student, kind) not in self._cache:
                    self._find_by_name(student, kind)

    def _find_by_name(self, student: str, kind: str) -> dict[str, Any] | None:
        name = naming.note_type_name(self._deck, student, kind)
        note_type: dict[str, Any] | None = self._col.models.by_name(name)
        # Anki ignores case here, so this may be the note type of another student, or
        # that of another spreadsheet with the same title.
        if note_type is None or note_type["id"] in self.registered | self._foreign:
            return None
        self._remember(student, kind, note_type)
        return note_type

    def _remember(self, student: str, kind: str, note_type: dict[str, Any]) -> None:
        note_type_id = int(note_type["id"])
        self._cache[(student, kind)] = note_type
        self.owners[note_type_id] = (student, kind)
        self.registered.add(note_type_id)
        # Registered under the canonical name: that is what tells whose it is, even if
        # Anki had to alter the visible name to keep it unique.
        name = naming.note_type_name(self._deck, student, kind)
        register_note_types(self._url, {note_type_id: name})

    def get(self, student: str, kind: str) -> dict[str, Any]:
        """Returns the note type for a student and kind."""
        found = self._cache.get((student, kind)) or self._find_by_name(student, kind)
        if found:
            return found
        name = naming.note_type_name(self._deck, student, kind)
        note_type = create_model(self._col, name, kind)
        self._remember(student, kind, note_type)
        return note_type


def create_model(col: Any, name: str, kind: str) -> dict[str, Any]:
    """Creates a note type in Anki and returns it as stored."""
    note_type = col.models.new(name)
    is_cloze = kind == naming.CLOZE
    if is_cloze:
        note_type["type"] = 1
    for field_name in NOTE_FIELDS:
        col.models.add_field(note_type, col.models.new_field(field_name))
    template = col.models.new_template("Cloze" if is_cloze else "Card 1")
    template.update(
        create_card_template(is_cloze=is_cloze, is_reverse=kind == naming.REVERSE)
    )
    col.models.add_template(note_type, template)
    stored: dict[str, Any] = col.models.get(col.models.add_dict(note_type).id)
    return stored


def rename_deck_in_note_types(col: Any, url: str, old: str, new: str) -> int:
    """
    Renames the note types of a deck after its remote name changed.

    Returns:
        Number of note types renamed in Anki.
    """
    deck_key = get_deck_id(url)
    registered = get_remote_decks()[deck_key]["note_types"]
    owners = note_type_owners({"note_types": registered, "remote_deck_name": old})
    renamed = {
        str(note_type_id): naming.note_type_name(new, *owner)
        for note_type_id, owner in owners.items()
    }
    in_anki = 0
    for note_type_id, name in renamed.items():
        note_type = copy.deepcopy(col.models.get(int(note_type_id)))
        if note_type and note_type["name"] != name:
            note_type["name"] = name
            col.models.update_dict(note_type)
            in_anki += 1
    update_deck_info(deck_key, note_types={**registered, **renamed})
    return in_anki


# =============================================================================
# TEMPLATES
# =============================================================================


def _registered_kinds() -> dict[int, str]:
    """Returns the kind of every note type registered for any deck."""
    return {
        note_type_id: kind
        for decks in (get_remote_decks(), get_disconnected_decks())
        for info in decks.values()
        for note_type_id, (_, kind) in note_type_owners(info).items()
    }


def _kind_by_name(name: str) -> str | None:
    """
    Returns the kind of a note type that is not registered, for example of a deck
    disconnected long ago. A copy the user made has another ending and is left alone.
    """
    if not name.startswith(naming.PREFIX):
        return None
    return next((kind for kind in naming.KINDS if name.endswith(f" - {kind}")), None)


def _missing_fields(note_type: dict[str, Any]) -> list[str]:
    existing = {field["name"] for field in note_type["flds"]}
    return [name for name in NOTE_FIELDS if name not in existing]


def _refresh_template(note_type: dict[str, Any], wanted: dict[str, str]) -> bool:
    # Only the add-on's own card. Further cards were added by the user, and Anki rejects
    # two cards with the same front.
    current = note_type["tmpls"][0]
    if all(current[side].strip() == wanted[side].strip() for side in wanted):
        return False
    current.update(wanted)
    return True


def update_existing_note_type_templates(
    col: Any, may_add_fields: bool = True
) -> tuple[int, list[str]]:
    """
    Brings the fields and card templates of all add-on note types up to date.

    Args:
        may_add_fields: False to leave note types alone that lack a field. Adding one
            makes the next synchronization with AnkiWeb a one-way synchronization.

    Returns:
        ``(number_updated, problems)``. One broken note type does not stop the others.
    """
    kinds = _registered_kinds()
    templates = {
        kind: create_card_template(
            is_cloze=kind == naming.CLOZE, is_reverse=kind == naming.REVERSE
        )
        for kind in naming.KINDS
    }
    updated = 0
    problems = []
    for entry in col.models.all_names_and_ids():
        kind = kinds.get(int(entry.id)) or _kind_by_name(entry.name)
        if kind is None:
            continue
        # A copy, because Anki caches the original: a failed save must not leave it
        # looking as if it were up to date.
        note_type = copy.deepcopy(col.models.get(entry.id))
        missing = _missing_fields(note_type)
        if missing and not may_add_fields:
            problems.append(f"{entry.name}: lacks {', '.join(missing)}")
            continue
        try:
            for name in missing:
                col.models.add_field(note_type, col.models.new_field(name))
            if _refresh_template(note_type, templates[kind]) or missing:
                col.models.update_dict(note_type)
                updated += 1
        except Exception as e:
            add_debug_message(f"Error updating '{entry.name}': {e}", "TEMPLATES")
            problems.append(f"{entry.name}: {e}")
    return updated, problems
