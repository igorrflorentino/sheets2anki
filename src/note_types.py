"""Creates, finds, renames and updates the note types of connected decks.

Each deck has up to three note types per student (Basic, Cloze, Reverse). Their ids are
registered in ``meta.json``; the id, not the name, says which note type belongs to what.
Losing track of one means recreating its notes and with them the review history.
"""

import copy
import itertools
import re
from collections.abc import Callable
from collections.abc import Iterable
from typing import Any

from . import naming
from .anki_ops import add_on_note_type_ids
from .anki_ops import forget_undo_history
from .anki_ops import note_counts
from .config_manager import get_ai_assistance_config
from .config_manager import get_deck_id
from .config_manager import get_global_student_config
from .config_manager import get_known_decks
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

# The end of a note type's name. Anki adds one of the signs to a name it has already.
_KIND = re.compile(rf" - ({'|'.join(naming.KINDS)})(?:\++|(?:-[0-9a-f]{{5}})+)?$")
# What the front of the add-on's cards has in every version, and the names Anki shows for
# them in a note type
_FRONT_SIGN = ">CONTEXT</h2>"
_CARD_NAMES = {naming.BASIC: "Card 1", naming.REVERSE: "Card 1", naming.CLOZE: "Cloze"}
# Where every version has the API key, in cards that work without the add-on
_API_KEY = re.compile(
    r"(var (?:AI_)?CONFIG = \{\s*service: .*\n\s*model: .*\n\s*apiKey: )"
    r"""("(?:[^"\\\n]|\\.)+"|'(?:[^'\\\n]|\\.)+')"""
)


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


def note_types_of_deck(deck_key: str) -> set[int]:
    """Returns the note types registered for a spreadsheet, connected or not."""
    info = get_known_decks().get(deck_key, {})
    return {int(note_type_id) for note_type_id in info.get("note_types", {})}


def note_types_of_other_decks(deck_key: str) -> set[int]:
    """Returns the note types registered for other spreadsheets, connected or not."""
    return {
        int(note_type_id)
        for key, info in get_known_decks().items()
        if key != deck_key
        for note_type_id in info["note_types"]
    }


def group_by_student(col: Any, note_type_ids: Iterable[int]) -> list[list[int]]:
    """
    Groups note types whose names differ in nothing but the kind. The notes of such a group
    are those of one student in one deck.
    """
    groups: dict[str, list[int]] = {}
    for note_type_id in sorted(note_type_ids):
        name = _KIND.sub("", col.models.get(note_type_id)["name"])
        groups.setdefault(name, []).append(note_type_id)
    return list(groups.values())


class DeckNoteTypes:
    """
    Finds the note types of one spreadsheet, creating those that do not exist yet.

    Args:
        deck_ids: The local decks of the spreadsheet.
    """

    def __init__(self, col: Any, url: str, deck_ids: Iterable[int]) -> None:
        self._col = col
        self._url = url
        deck_key = get_deck_id(url)
        deck_info = get_remote_decks()[deck_key]
        self._deck = deck_info["remote_deck_name"]
        self._foreign = note_types_of_other_decks(deck_key)
        self.owners = note_type_owners(deck_info)
        # Older versions also registered note types of the user's own, if they had cards
        # in the local deck.
        registered = {int(i) for i in deck_info["note_types"]}
        self.registered = registered & add_on_note_type_ids(col) | set(self.owners)
        self._in_deck = note_counts(col, deck_ids)
        self._anywhere = note_counts(col)
        self._ids: dict[Owner, int] = {}
        for note_type_id, owner in self.owners.items():
            if owner[0] and col.models.get(note_type_id):
                self._use(note_type_id, owner)

    @property
    def exclusive(self) -> set[int]:
        """Note types registered for this deck and no other."""
        return self.registered - self._foreign

    @property
    def foreign(self) -> set[int]:
        """Note types registered only for other decks."""
        return self._foreign - self.registered

    def _is_better(self, note_type_id: int, owner: Owner) -> bool:
        """
        Checks whether a note type should be the one of its owner from now on.

        If there are several, that is the one with most notes in the deck. All others get
        it as well, which forces a one-way synchronization with AnkiWeb.
        """
        current = self._ids.get(owner)
        return current is None or self._use_count(note_type_id) > self._use_count(
            current
        )

    def _use_count(self, note_type_id: int) -> tuple[int, int]:
        """Returns the number of notes in the deck, and in the whole collection."""
        return self._in_deck[note_type_id], self._anywhere[note_type_id]

    def _use(self, note_type_id: int, owner: Owner) -> None:
        if self._is_better(note_type_id, owner):
            self._ids[owner] = note_type_id

    def adopt_by_name(self, is_ours: Callable[[list[int]], bool]) -> None:
        """
        Registers note types that exist in Anki but are missing from ``meta.json``.

        This is what saves the review history after the file was lost or restored from
        an old backup. Version 3.0.3 also lost track of them when a deck was connected
        again: it registered new ones, without a single note.

        Args:
            is_ours: Looks at the notes of these note types, which are those of one
                student. The name is no proof: another spreadsheet with the same title may
                have been connected before.
        """
        found: dict[int, tuple[str, str]] = {}
        registered = self.registered | self._foreign
        for owner in itertools.product(known_students(), naming.KINDS):
            name = naming.note_type_name(self._deck, *owner)
            note_type_id = int(self._col.models.id_for_name(name) or 0)
            if not note_type_id or note_type_id in registered:
                continue
            if self._is_better(note_type_id, owner):
                # Anki ignores case here, so two students may lead to the same one.
                found.setdefault(note_type_id, owner)
        for note_type_ids in group_by_student(self._col, found):
            if is_ours(note_type_ids):
                for note_type_id in note_type_ids:
                    self._remember(*found[note_type_id], note_type_id)

    def _remember(self, student: str, kind: str, note_type_id: int) -> None:
        self._use(note_type_id, (student, kind))
        self.owners[note_type_id] = (student, kind)
        self.registered.add(note_type_id)
        # Registered under the canonical name: that is what tells whose it is, even if
        # Anki had to alter the visible name to keep it unique.
        name = naming.note_type_name(self._deck, student, kind)
        register_note_types(self._url, {note_type_id: name})

    def get(self, student: str, kind: str) -> dict[str, Any]:
        """Returns the note type for a student and kind."""
        if (student, kind) not in self._ids:
            name = naming.note_type_name(self._deck, student, kind)
            note_type_id = int(create_model(self._col, name, kind)["id"])
            self._remember(student, kind, note_type_id)
        note_type: dict[str, Any] = self._col.models.get(self._ids[student, kind])
        return note_type


def create_model(col: Any, name: str, kind: str) -> dict[str, Any]:
    """Creates a note type in Anki and returns it as stored."""
    note_type = col.models.new(name)
    is_cloze = kind == naming.CLOZE
    if is_cloze:
        note_type["type"] = 1
    for field_name in NOTE_FIELDS:
        col.models.add_field(note_type, col.models.new_field(field_name))
    template = col.models.new_template(_CARD_NAMES[kind])
    template.update(
        create_card_template(is_cloze=is_cloze, is_reverse=kind == naming.REVERSE)
    )
    col.models.add_template(note_type, template)
    stored: dict[str, Any] = col.models.get(col.models.add_dict(note_type).id)
    return stored


def add_fields_of(col: Any, note: Any, note_type: dict[str, Any]) -> dict[str, Any]:
    """
    Adds the fields of a note to another note type, which the note is about to get. Without
    them, the note would lose what the user keeps in fields they added.

    Returns:
        The note type as it is now. Fields the note has no text in are not added.
    """
    existing = {field["name"].casefold() for field in note_type["flds"]}
    missing = [
        field
        for field in note.note_type()["flds"]
        if field["name"].casefold() not in existing and note[field["name"]]
    ]
    if not missing:
        return note_type
    changed = copy.deepcopy(note_type)
    for field in missing:
        look = {key: value for key, value in field.items() if key not in ("id", "ord")}
        col.models.add_field(changed, {**col.models.new_field(field["name"]), **look})
    col.models.update_dict(changed)
    stored: dict[str, Any] = col.models.get(note_type["id"])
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
        for info in get_known_decks().values()
        for note_type_id, (_, kind) in note_type_owners(info).items()
    }


def _kind_by_name(name: str) -> str | None:
    """
    Returns the kind of a note type that is not registered, for example of a deck
    disconnected long ago. A copy the user made has another ending and is left alone.
    """
    found = _KIND.search(name) if name.startswith(naming.PREFIX) else None
    return found[1] if found else None


def note_type_kinds(col: Any) -> dict[int, str]:
    """Returns the kind of every note type in Anki that belongs to the add-on."""
    registered = _registered_kinds()
    kinds = {
        int(entry.id): registered.get(int(entry.id)) or _kind_by_name(entry.name)
        for entry in col.models.all_names_and_ids()
    }
    return {note_type_id: kind for note_type_id, kind in kinds.items() if kind}


def _missing_fields(note_type: dict[str, Any]) -> list[str]:
    existing = {field["name"] for field in note_type["flds"]}
    return [name for name in NOTE_FIELDS if name not in existing]


def _own_card_type(note_type: dict[str, Any], kind: str) -> dict[str, Any] | None:
    """
    Returns the card type of the add-on, or None if the user replaced it.

    The user can add others and put them in any order. In Anki, a new one starts as a
    copy of the one on the screen, so several may look like ours. Its name is another.
    """
    card_types: list[dict[str, Any]] = note_type["tmpls"]
    if len(card_types) == 1:
        return card_types[0]
    own = [c for c in card_types if _FRONT_SIGN in c["qfmt"]]
    return next(
        (c for c in own if c["name"] == _CARD_NAMES[kind]), own[0] if own else None
    )


def _refresh_template(
    note_type: dict[str, Any], kind: str, wanted: dict[str, str]
) -> bool:
    current = _own_card_type(note_type, kind)
    if current is None or all(
        current[side].strip() == wanted[side].strip() for side in wanted
    ):
        return False
    current.update(wanted)
    return True


def card_types_with_api_key(col: Any, other_than: str = "") -> list[str]:
    """
    Returns the names of all card types in Anki that contain an API key.

    Args:
        other_than: Leaves out those that only contain this key.
    """

    def keys(card_type: dict[str, Any]) -> set[str]:
        templates = card_type["qfmt"] + card_type["afmt"]
        return {found[2][1:-1] for found in _API_KEY.finditer(templates)}

    return [
        f"{note_type['name']}: {card_type['name']}"
        for note_type in col.models.all()
        for card_type in note_type["tmpls"]
        if keys(card_type) - {other_than}
    ]


def _remove_api_keys(col: Any) -> list[str]:
    """
    Removes the API key from the card types that were not brought up to date.

    They are copies the user made of a note type or a card type of the add-on, and those
    the add-on could not change. Nothing else in them is touched.

    Returns:
        What went wrong.
    """
    problems = []
    for entry in col.models.all_names_and_ids():
        note_type = copy.deepcopy(col.models.get(entry.id))
        found = 0
        for card_type in note_type["tmpls"]:
            for side in ("qfmt", "afmt"):
                card_type[side], count = _API_KEY.subn(r'\1""', card_type[side])
                found += count
        if not found:
            continue
        try:
            col.models.update_dict(note_type)
        except Exception as e:
            problems.append(f"{entry.name}: still contains your API key. {e}")
    return problems


def update_existing_note_type_templates(
    col: Any, may_add_fields: bool = True
) -> tuple[int, list[str]]:
    """
    Brings the fields and card templates of all add-on note types up to date.

    When the cards do not need the API key (any more), it is removed from all of them.

    Args:
        may_add_fields: False to leave note types alone that lack a field. Adding one
            makes the next synchronization with AnkiWeb a one-way synchronization.

    Returns:
        ``(number_updated, problems)``. One broken note type does not stop the others.
    """
    templates = {
        kind: create_card_template(
            is_cloze=kind == naming.CLOZE, is_reverse=kind == naming.REVERSE
        )
        for kind in naming.KINDS
    }
    ai = get_ai_assistance_config()
    must_remove_key = not (ai["enabled"] and ai["mobile_enabled"])
    had_key = must_remove_key and bool(card_types_with_api_key(col))
    updated = 0
    problems = []
    for note_type_id, kind in note_type_kinds(col).items():
        # A copy, because Anki caches the original: a failed save must not leave it
        # looking as if it were up to date.
        note_type = copy.deepcopy(col.models.get(note_type_id))
        name = note_type["name"]
        missing = _missing_fields(note_type)
        if missing and not may_add_fields:
            problems.append(f"{name}: lacks {', '.join(missing)}")
            continue
        try:
            for field in missing:
                col.models.add_field(note_type, col.models.new_field(field))
            if _refresh_template(note_type, kind, templates[kind]) or missing:
                col.models.update_dict(note_type)
                updated += 1
        except Exception as e:
            add_debug_message(f"Error updating '{name}': {e}", "TEMPLATES")
            problems.append(f"{name}: {e}")
    if had_key:
        problems += _remove_api_keys(col)
        forget_undo_history(col)  # "Undo" would bring it back.
    return updated, problems
