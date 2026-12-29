"""The notes the add-on has created since a backup was made, and what they tell.

What only a backup knows of decks and note types may not be true any more. Version 3.0.3
forgot a spreadsheet when it was disconnected, and gave its deck and its note types to the
next one with the same title. If that one was disconnected, too, nothing else tells it. So a
restore must not give the older one a deck that only has later notes: its synchronization
would replace them.
"""

import copy
from collections import defaultdict
from collections.abc import Iterable
from collections.abc import Iterator
from functools import cached_property
from itertools import chain
from typing import Any
from typing import NamedTuple

from . import anki_ops
from .config_manager import add_foreign_notes
from .config_manager import decks_by_tab
from .config_manager import local_deck_candidates
from .config_manager import remove_local_decks
from .config_manager import unclear_notes
from .decks import deck_owners
from .decks import decks_for_notes
from .note_type_marks import Marks
from .templates_and_definitions import identifier

# The entry of a tab that the settings do not know
_UNKNOWN: dict[str, Any] = {
    "local_deck_id": None,
    "other_deck_ids": [],
    "note_types": {},
    "unclear_notes": {},
}


class _Notes(NamedTuple):
    """Notes with the same note type in the same deck."""

    note_type_id: int
    deck_id: int
    are_later: bool
    ids: set[int]


class LaterNotes:
    """
    Compares what a backup tells about decks and note types with the notes in Anki.

    A note proves that its deck and its note type are still those of a tab (see
    ``tab_key``) if one of these is true:

    - It was there when the backup was made.
    - Its note type was marked or examined by this version, which never gives it to others,
      or the present settings know that its deck is one of the tab. But this does not count
      for notes that are known to be unclear.

    Whose the others are is for the next synchronization to find out: it knows the questions.

    Args:
        present, stored: The settings, which must be saved, and those in the backup.
        created: When the backup was made, in seconds, or None if it does not tell. Then
            nothing is in doubt.
    """

    def __init__(
        self,
        col: Any,
        present: dict[str, Any],
        stored: dict[str, Any],
        created: float | None,
    ) -> None:
        self._col = col
        self._stored = stored
        self._created = created
        self._now, self._then = decks_by_tab(present), decks_by_tab(stored)
        self._owners = deck_owners(col)
        self._marks = Marks(col)

    @cached_property
    def _notes(self) -> dict[int, list[_Notes]]:
        """The notes by note type, without those that the user made by hand."""
        entries = (*self._now.values(), *self._then.values())
        ids = {
            int(note_type_id) for info in entries for note_type_id in info["note_types"]
        }
        ids |= anki_ops.add_on_note_type_ids(self._col)
        return {note_type_id: [*self._of_type(note_type_id)] for note_type_id in ids}

    def _notes_in(self, deck_ids: set[int]) -> list[_Notes]:
        all_notes = chain.from_iterable(self._notes.values())
        return [notes for notes in all_notes if notes.deck_id in deck_ids]

    def _of_type(self, note_type_id: int) -> Iterator[_Notes]:
        note_type = self._col.models.get(note_type_id)
        names = [field["name"] for field in note_type["flds"]] if note_type else []
        if self._created is None or identifier not in names:
            return
        query = (
            "select n.id, case c.odid when 0 then c.did else c.odid end, n.flds"
            " from notes n join cards c on c.nid = n.id where n.mid = ?"
        )
        found: dict[tuple[int, bool], set[int]] = defaultdict(set)
        for note_id, deck_id, values in self._col.db.execute(query, note_type_id):
            # The keys of the add-on start with a student (see ``naming.note_key``).
            if "_" in anki_ops.texts_by_field(names, values)[identifier]:
                # The id of a note is the time when it was created, in milliseconds.
                found[deck_id, note_id > self._created * 1000].add(note_id)
        for (deck_id, are_later), ids in found.items():
            yield _Notes(note_type_id, deck_id, are_later, ids)

    def _look_at(self, tab: str, notes: Iterable[_Notes]) -> tuple[bool, set[int]]:
        """Returns whether some notes prove something for a tab, and those that do not."""
        others = self._marks.of_others(tab)
        now, then = (e.get(tab, _UNKNOWN) for e in (self._now, self._then))
        examined = {*map(int, (*now["unclear_notes"], *then["unclear_notes"]))}
        examined |= self._marks.of(tab).keys()
        unclear = unclear_notes(now)
        is_proven = False
        doubtful: set[int] = set()
        for some in notes:
            if some.note_type_id in others:
                continue  # It is certain that they are not from this tab.
            certain = some.ids
            if some.are_later:
                in_own_deck = self._owners.get(some.deck_id) == tab
                is_known = in_own_deck or some.note_type_id in examined
                certain = some.ids - unclear if is_known else set()
            is_proven |= bool(certain)
            doubtful |= some.ids - certain
        return is_proven, doubtful

    def _are_replaced(self, tab: str, notes: list[_Notes]) -> bool:
        """Checks whether there are notes, and all of them are, or may be, from others."""
        return bool(notes) and not self._look_at(tab, notes)[0]

    def have_replaced(self, tab: str, deck: dict[str, Any]) -> bool:
        """
        Checks whether a deck only has notes that are, or may be, from another tab. Those
        that are not where the add-on puts them tell nothing: the user has moved them there.
        """
        deck_ids = {*decks_for_notes(self._col, deck)}
        return self._are_replaced(tab, self._notes_in(deck_ids))

    def without_replaced(self) -> dict[str, Any]:
        """
        Returns the settings of the backup for ``learn_decks``, without the decks and note
        types that only have notes that are, or may be, from another tab. If those of a tab
        also have others, the ones that may be from another tab are ``foreign_notes``.
        """
        stored = copy.deepcopy(self._stored)
        for tab, info in decks_by_tab(stored).items():
            known = self._now.get(tab, _UNKNOWN)
            decks = {*local_deck_candidates(info)} - {*local_deck_candidates(known)}
            note_types = info["note_types"].keys() - known["note_types"].keys()
            if decks or note_types:
                self._correct(tab, info, decks, {*map(int, note_types)})
        return stored

    def _correct(
        self, tab: str, info: dict[str, Any], decks: set[int], note_types: set[int]
    ) -> None:
        """
        Args:
            info: The entry of the tab in the backup.
            decks, note_types: Those in it that the present settings do not know.
        """
        existing = [deck for i in decks if (deck := anki_ops.own_deck(self._col, i))]
        replaced = {int(d["id"]) for d in existing if self.have_replaced(tab, d)}
        remove_local_decks(info, replaced)
        lost = {i for i in note_types if self._are_replaced(tab, self._notes[i])}
        names = info["note_types"].items()
        info["note_types"] = {i: name for i, name in names if int(i) not in lost}

        trees = [anki_ops.deck_tree_ids(self._col, i) for i in decks - replaced]
        learned = [
            *self._notes_in({deck_id for tree in trees for deck_id in tree}),
            *(notes for i in note_types - lost for notes in self._notes[i]),
        ]
        _, doubtful = self._look_at(
            tab, (notes for notes in learned if notes.deck_id not in self._owners)
        )
        add_foreign_notes(info, doubtful - unclear_notes(self._now.get(tab, _UNKNOWN)))
