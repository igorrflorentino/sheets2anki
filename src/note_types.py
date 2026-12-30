"""Creates, finds, renames and updates the note types of connected decks.

Each deck has up to three note types per student (Basic, Cloze, Reverse). Their ids are
registered in ``meta.json``; the id, not the name, says which note type belongs to what.
Losing track of one means recreating its notes and with them the review history. So most
note types also have a mark that says it (see ``note_type_marks``).
"""

import copy
import re
from collections.abc import Callable
from collections.abc import Container
from collections.abc import Iterable
from collections.abc import Mapping
from typing import Any

from . import naming
from .anki_ops import add_on_note_type_ids
from .anki_ops import forget_undo_history
from .anki_ops import note_counts
from .anki_ops import note_ids_of_types
from .config_manager import ANY_NOTE_TYPE
from .config_manager import foreign_notes
from .config_manager import get_ai_assistance_config
from .config_manager import get_deck_id
from .config_manager import get_global_student_config
from .config_manager import get_known_decks
from .config_manager import get_meta
from .config_manager import get_remote_decks
from .config_manager import register_note_types
from .config_manager import save_meta
from .config_manager import spreadsheet_of
from .config_manager import tab_in_use
from .config_manager import unique_names
from .config_manager import update_deck_info
from .debug import add_debug_message
from .note_type_marks import Marks
from .note_type_marks import put_mark
from .templates_and_definitions import DEFAULT_STUDENT
from .templates_and_definitions import NOTE_FIELDS
from .templates_and_definitions import create_card_template

# (student, kind); the student is None for a note type that does not name one.
Owner = tuple[str | None, str]

# What the front of the add-on's cards has in every version, and the names Anki shows for
# them in a note type
_FRONT_SIGN = ">CONTEXT</h2>"
_CARD_NAMES = {naming.BASIC: "Card 1", naming.REVERSE: "Card 1", naming.CLOZE: "Cloze"}
# Where every version has the API key, in cards that work without the add-on
_API_KEY = re.compile(
    r"(var (?:AI_)?CONFIG = \{\s*service: .*\n\s*model: .*\n\s*apiKey: )"
    r"""("(?:[^"\\\n]|\\.)+"|'(?:[^'\\\n]|\\.)+')"""
)


def known_students(students: dict[str, Any] | None = None) -> list[str]:
    """
    Returns every student the add-on has heard of, each once.

    Args:
        students: The section ``students`` of the settings. By default, the present one.
    """
    if students is None:
        students = get_global_student_config()
    return unique_names(
        (
            *students["enabled_students"],
            *students["available_students"],
            *students["sync_history"],
            DEFAULT_STUDENT,
        )
    )


def note_type_owners(
    deck_info: dict[str, Any], students: list[str] | None = None
) -> dict[int, Owner]:
    """
    Returns the student and kind of each note type registered for a deck.

    Args:
        students: See ``known_students``. By default, they are read from the settings, which
            takes too long in a loop over all decks.
    """
    if students is None:
        students = known_students()
    deck = naming.nfc(deck_info.get("remote_deck_name") or "")
    owners = {}
    for note_type_id, name in deck_info["note_types"].items():
        owner = naming.parse_note_type_name(naming.nfc(name), deck, students)
        if owner:
            owners[int(note_type_id)] = owner
    return owners


def note_types_of_deck(
    col: Any, deck_info: dict[str, Any], students: list[str] | None = None
) -> set[int]:
    """
    Returns the note types registered for a deck.

    Leaves out those of the user's own. Older versions also registered them, if they had
    cards in the local deck.

    Args:
        students: See ``note_type_owners``.
    """
    registered = {int(note_type_id) for note_type_id in deck_info["note_types"]}
    owners = note_type_owners(deck_info, students)
    return registered & add_on_note_type_ids(col) | owners.keys()


def note_types_of_other_decks(deck_key: str) -> set[int]:
    """Returns the note types registered for other spreadsheets, connected or not."""
    return {
        int(note_type_id)
        for key, info in get_known_decks().items()
        if key != deck_key
        for note_type_id in info["note_types"]
    }


def _note_types_of_all_tabs(deck_key: str) -> set[int]:
    """Returns the note types registered for any tab of a spreadsheet, connected or not."""
    return {
        int(note_type_id)
        for key, info in get_known_decks().items()
        if spreadsheet_of(key) == spreadsheet_of(deck_key)
        for note_type_id in info["note_types"]
    }


def restored_notes() -> set[int]:
    """
    Returns the notes that a restored backup brought back, and that did not come from the
    spreadsheets which seemed to have them.
    """
    return {i for info in get_known_decks().values() for i in foreign_notes(info)}


def register_marked(
    deck_info: dict[str, Any], tab: str, marks: Marks, of_others: Container[int]
) -> None:
    """
    Corrects which note types belong to a spreadsheet, connected or not, as far as their
    marks tell.

    Args:
        deck_info: What the settings know about it. This is changed.
        tab: The one that its notes come from (see ``decks.gid_in_use``).
        of_others: The note types of the others. A mark that names no tab proves nothing
            about these: another tab may have been the first one at that time.
    """
    registered, is_named = deck_info["note_types"], not tab.endswith("#")
    wrong = marks.of_others(tab)
    for note_type_id in [i for i in registered if int(i) in wrong]:
        del registered[note_type_id]
    for note_type_id, mark in marks.of(tab).items():
        if is_named or note_type_id not in of_others:
            name = naming.note_type_name(deck_info["remote_deck_name"], *mark.owner)
            registered[str(note_type_id)] = name
            # Whoever marked it has examined its notes.
            deck_info["unclear_notes"].setdefault(str(note_type_id), [])


def note_types_by_title(
    col: Any, remote_name: str, students: Iterable[str]
) -> dict[int, tuple[str, str]]:
    """
    Returns the note types whose name says that they were made for one of these students and
    a spreadsheet with this title, with the student and the kind.

    That is no proof. There may have been another spreadsheet with the same title.
    """
    # Anki ignores case in names, so that of a note type may differ from the student's. But if
    # there are two students whose names differ in nothing else, each has note types.
    students = [*students]
    names = {student.casefold(): student for student in reversed(students)}
    names |= {student: student for student in students}
    title = naming.nfc(naming.title_of(remote_name))
    found = {}
    for entry in col.models.all_names_and_ids():
        student, kind = naming.split_note_type_name(entry.name, title) or (None, "")
        owner = student and (names.get(student) or names.get(student.casefold()))
        if owner:
            found[int(entry.id)] = (owner, kind)
    return found


class DeckNoteTypes:
    """
    Finds the note types of one spreadsheet, creating those that do not exist yet. Corrects
    what the settings know about them before (see ``register_marked``).

    Args:
        deck_ids: The local decks of the spreadsheet.
    """

    def __init__(self, col: Any, url: str, deck_ids: Iterable[int]) -> None:
        self._col = col
        self._url = url
        self._deck_key = get_deck_id(url)
        self._foreign = note_types_of_other_decks(self._deck_key)
        marks, meta = Marks(col), get_meta()
        deck_info = meta["decks"][self._deck_key]
        self._tab = tab_in_use(self._deck_key, deck_info)
        register_marked(deck_info, self._tab, marks, self._foreign)
        save_meta(meta)
        self._deck = deck_info["remote_deck_name"]
        self.owners = note_type_owners(deck_info)
        self.registered = note_types_of_deck(col, deck_info)
        self._in_deck = note_counts(col, deck_ids)
        self._anywhere = note_counts(col)
        self._marked = marks.of(self._tab)
        self._in_doubt = marks.in_doubt(self._tab)
        self._of_all_tabs = {
            note_type_id: mark.owner
            for marks_of_tab in marks.tabs_of(self._deck_key).values()
            for note_type_id, mark in marks_of_tab.items()
        }
        # Those with notes that a restore has brought back, on any computer. They may be from
        # another spreadsheet.
        self.restored = marks.restored
        # Certainly those of another spreadsheet, or of another tab
        self.marked_for_others = marks.of_others(self._tab)
        self._foreign |= self.marked_for_others
        # Whether the settings know the note types of any notes in the deck
        self.knows_deck = any(self._in_deck[i] for i in self.registered)
        self._ids: dict[Owner, int] = {}
        for note_type_id, owner in self.owners.items():
            if owner[0] and col.models.get(note_type_id):
                self._use(note_type_id, owner)
        self._unclear = {
            int(note_type_id): set(note_ids)
            for note_type_id, note_ids in deck_info["unclear_notes"].items()
            if self._is_still_examined(int(note_type_id), note_ids)
        }
        self._examined_now: set[int] = set()
        self._names: dict[int, str] = {}  # of those found or created since then

    def _is_still_examined(self, note_type_id: int, unclear: Iterable[int]) -> bool:
        """
        Checks whether what an earlier synchronization found out about the notes in other
        decks still counts.

        If another spreadsheet has the note type, too, they are not looked at. If it does
        not any more, that has to be done again.

        A note type gets a mark if there is nothing unclear. If one has none, a restore on
        some computer has removed it, because it brought back notes that may be from another
        spreadsheet.

        Args:
            unclear: The notes that were unclear then.
        """
        if note_type_id in self._foreign:
            return False
        student, _ = self.owners.get(note_type_id, (None, ""))
        if not student or note_type_id in {*self._marked, *self._in_doubt}:
            return True  # Without a student, it never gets a mark.
        notes = note_ids_of_types(self._col, [note_type_id])
        return not {*unclear}.isdisjoint(notes)

    @property
    def exclusive(self) -> set[int]:
        """Note types registered for this deck and no other."""
        return self.registered - self._foreign

    @property
    def foreign(self) -> set[int]:
        """Note types that only belong to other spreadsheets."""
        return self._foreign - self.registered

    @property
    def certainly_foreign(self) -> set[int]:
        """
        Those of them that are not for this tab. Another link may lead to the same one, as
        far as the settings know, if one of both links does not name the tab.
        """
        own = _note_types_of_all_tabs(self._deck_key)
        return self.marked_for_others | (self.foreign - own)

    @property
    def of_other_tabs(self) -> set[int]:
        """Note types that are marked for other tabs of this spreadsheet."""
        return self._of_all_tabs.keys() - self.registered

    def owner_of(self, note_type_id: int) -> Owner:
        """
        Returns the student and the kind of a note type of this spreadsheet, also if it was
        made for another tab.
        """
        unknown = self._of_all_tabs.get(note_type_id, (None, ""))
        return self.owners.get(note_type_id, unknown)

    @property
    def unexamined(self) -> set[int]:
        """Exclusive note types whose notes in other decks were never looked at."""
        unknown = self.exclusive - self._unclear.keys()
        return {i for i in unknown if self._col.models.get(i)}

    @property
    def unclear_notes(self) -> set[int]:
        """Notes that may come from another spreadsheet, although they have our types."""
        return {note_id for note_ids in self._unclear.values() for note_id in note_ids}

    @property
    def foreign_notes(self) -> set[int]:
        """
        Those of them that a restored backup brought back. They are from another
        spreadsheet, so they tell nothing about their note types.
        """
        return self._unclear.get(int(ANY_NOTE_TYPE), set())

    def examined(self, unclear: Mapping[int, set[int]]) -> None:
        """
        Remembers those notes of some note types that may come from another spreadsheet. All
        others are ours from now on, wherever the user moves them.
        """
        self._unclear.update(unclear)
        self._examined_now.update(unclear)

    def settle(self, *note_ids: int) -> None:
        """Remembers that notes come from this spreadsheet after all."""
        for unclear in self._unclear.values():
            unclear.difference_update(note_ids)

    def save(self) -> None:
        """
        Stores which note types were found or created, and what ``examined`` and ``settle``
        found out about their notes.

        The spreadsheet decided that. So this has to wait until it is clear that the user
        wants what is in it now.
        """
        unclear = {str(i): sorted(ids) for i, ids in self._unclear.items()}
        register_note_types(self._url, self._names, unclear)

    def mark(self) -> None:
        """
        Marks the note types that have nothing but notes of this spreadsheet. This
        synchronization must have examined them, unless they already have a mark: it may
        name the tab now.
        """
        unclear = self.unclear_notes
        certain = {*self._examined_now, *self._marked, *self._in_doubt}
        for note_type_id in self.exclusive & self._unclear.keys() & certain:
            student, kind = self.owners.get(note_type_id, (None, ""))
            notes = note_ids_of_types(self._col, [note_type_id])
            if student and unclear.isdisjoint(notes):
                put_mark(self._col, note_type_id, self._tab, student, kind)

    def _use(self, note_type_id: int, owner: Owner) -> None:
        """
        Lets new notes get a note type.

        If there are several for the same student and kind, that is the one with most notes
        in the deck, or else one that is marked for this tab. The others keep their notes.
        """

        def count(i: int) -> tuple[int, bool, int]:
            return self._in_deck[i], i in self._marked, self._anywhere[i]

        current = self._ids.get(owner)
        if current is None or count(note_type_id) > count(current):
            self._ids[owner] = note_type_id

    def series_of(self, note_type_id: int) -> set[int]:
        """
        Returns the note types whose names differ from the one of this note type in nothing
        but the student and the kind: if there were several spreadsheets with this title,
        those made for the same one.
        """
        title = naming.nfc(naming.title_of(self._deck))
        series = {
            int(entry.id): naming.series_of(entry.name, title)
            for entry in self._col.models.all_names_and_ids()
        }
        return {i for i in series if series[i] == series[note_type_id]}

    def may_be_of_a_copy(self, note_type_id: int) -> bool:
        """
        Checks whether a note type that is not registered may have been made for a copy of
        this spreadsheet, or of the tab. Its notes have the same questions as ours.

        That is also not certain if only one of both links names the tab.
        """
        in_use = {i for i in self.registered if self._anywhere[i]}
        is_of_the_same_series = not self.series_of(note_type_id).isdisjoint(in_use)
        return note_type_id in self._in_doubt or bool(
            in_use and not is_of_the_same_series
        )

    def adopt_by_name(self, is_ours: Callable[[int], bool]) -> None:
        """
        Finds note types that exist in Anki but are missing from ``meta.json``.

        This is what saves the review history after the file was lost or restored from
        an old backup. Version 3.0.3 also lost track of them when a deck was connected
        again: it registered new ones, without a single note.

        Those that are marked for this tab are registered already (see ``register_marked``).

        Args:
            is_ours: Looks at the notes of a note type, because the name is no proof.
        """
        found = note_types_by_title(self._col, self._deck, known_students())
        found |= {i: mark.owner for i, mark in self._in_doubt.items()}
        candidates = found.keys() - self.registered - self._foreign
        # Those with notes in the deck come first, because they tell more about the others.
        for note_type_id in sorted(candidates, key=lambda i: (not self._in_deck[i], i)):
            if is_ours(note_type_id):
                self._remember(*found[note_type_id], note_type_id)

    def _remember(
        self, student: str, kind: str, note_type_id: int, is_examined: bool = False
    ) -> None:
        self._use(note_type_id, (student, kind))
        self.owners[note_type_id] = (student, kind)
        self.registered.add(note_type_id)
        if is_examined:
            self._unclear[note_type_id] = set()
        # Registered under the canonical name: that is what tells whose it is, even if
        # Anki had to alter the visible name to keep it unique.
        self._names[note_type_id] = naming.note_type_name(self._deck, student, kind)

    def _unused(self, name: str) -> int | None:
        """Returns a note type with this name that has no notes and belongs to no deck."""
        note_type_id = int(self._col.models.id_for_name(name) or 0)
        is_taken = note_type_id in {*self.registered, *self._foreign, *self._in_doubt}
        return None if is_taken or self._anywhere[note_type_id] else note_type_id

    def get(self, student: str, kind: str, used: int | None = None) -> dict[str, Any]:
        """
        Returns the note type for a student and kind.

        Args:
            used: The note type a note has now. If it is another one for the same student
                and kind, the note keeps it: a change would force a one-way
                synchronization with AnkiWeb. Otherwise, the user may have added card types
                to it. The note would lose their cards, so the new one has them, too.
        """
        if used is None or self.owners.get(used) != (student, kind):
            present = self._col.models.get(used) if used else None
            used = self._id_for(student, kind, present)
        note_type: dict[str, Any] = self._col.models.get(used)
        return note_type

    def _id_for(self, student: str, kind: str, present: dict[str, Any] | None) -> int:
        needed = _names_of_added_card_types(present, kind)
        note_type_id = self._find((student, kind), needed)
        if note_type_id is None:
            name = naming.note_type_name(self._deck, student, kind)
            if present and needed:
                note_type_id = int(copy_model(self._col, present, name, kind)["id"])
            else:
                unused = self._unused(name)
                note_type_id = unused or int(create_model(self._col, name, kind)["id"])
            self._remember(student, kind, note_type_id, is_examined=True)
            self.save()
            put_mark(self._col, note_type_id, self._tab, student, kind)
        return note_type_id

    def _find(self, owner: Owner, card_types: set[str]) -> int | None:
        """
        Returns a note type for a student and kind to which the user has added these card
        types, too, or None. That for new notes comes first.
        """
        best = self._ids.get(owner)
        if best is None or not card_types:
            return best
        ours = [i for i in self.owners if self.owners[i] == owner]
        for note_type_id in sorted(ours, key=lambda i: i != best):
            note_type = self._col.models.get(note_type_id)
            if card_types <= _names_of_added_card_types(note_type, owner[1]):
                return note_type_id
        return None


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


def copy_model(
    col: Any, note_type: dict[str, Any], name: str, kind: str
) -> dict[str, Any]:
    """
    Creates a note type that has everything the user has added to another one, or changed in
    it, and returns it as stored.
    """
    copied = col.models.copy(note_type, add=False)
    copied["name"] = name
    for field_name in _missing_fields(copied):
        col.models.add_field(copied, col.models.new_field(field_name))
    template = create_card_template(
        is_cloze=kind == naming.CLOZE, is_reverse=kind == naming.REVERSE
    )
    _refresh_template(copied, kind, template)
    stored: dict[str, Any] = col.models.get(col.models.add_dict(copied).id)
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


def matching_card_types(
    old: dict[str, Any], new: dict[str, Any], kind: str
) -> list[int]:
    """
    Returns for each card type of a note type the number of the one in another note type whose
    cards it gets, or -1.

    Anki only compares the names. But the user may have renamed the card type of the add-on,
    and given its name to one of their own.
    """

    def names(note_type: dict[str, Any]) -> list[str]:
        added = added_card_types(note_type, kind)
        return [added.get(number, "") for number in range(len(note_type["tmpls"]))]

    before = names(old)
    found = [before.index(name) if name in before else -1 for name in names(new)]
    # Like in Anki, the others go together in their order: their cards would be deleted.
    others = [number for number in range(len(before)) if number not in found]
    return [others.pop(0) if number < 0 and others else number for number in found]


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
    students = known_students()
    return {
        note_type_id: kind
        for info in get_known_decks().values()
        for note_type_id, (_, kind) in note_type_owners(info, students).items()
    }


def _kind_by_name(name: str) -> str | None:
    """
    Returns the kind of a note type that is not registered, for example of a deck
    disconnected long ago. A copy the user made has another ending and is left alone.
    """
    is_ours = name.startswith(naming.PREFIX)
    found = naming.KIND_ENDING.search(name) if is_ours else None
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


def added_card_types(note_type: dict[str, Any], kind: str) -> dict[int, str]:
    """Returns the names of the card types that the user added, by their number."""
    own = _own_card_type(note_type, kind)
    return {
        number: card_type["name"]
        for number, card_type in enumerate(note_type["tmpls"])
        if card_type is not own
    }


def _names_of_added_card_types(note_type: dict[str, Any] | None, kind: str) -> set[str]:
    """
    Returns the names of the card types that the user added to a note type, if one for this
    kind can have them, too: one for clozes has no others.
    """
    if note_type is None or (note_type["type"] == 1) != (kind == naming.CLOZE):
        return set()
    return {*added_card_types(note_type, kind).values()}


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
