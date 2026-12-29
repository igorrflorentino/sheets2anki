"""Marks in the note types of the add-on that tell for which spreadsheet each was made.

The settings belong to one computer, and they may be lost, or come from an old backup. The
note types are in the collection, which is the same on all computers that use AnkiWeb. Anki
keeps what an add-on stores in a note type, in packages as well, and to change it does not
force a one-way synchronization.

A mark is only there if it is certain. So it comes before everything that the settings, the
name of the note type, or the questions of its notes tell:

- a note type that this version makes is marked at once;
- one that version 3.0.3 made is marked by the first synchronization that finds nothing but
  notes of the spreadsheet with it, in any deck (see ``note_sync``). That version used the
  same ones for two spreadsheets with the same title. These stay without a mark.
"""

import copy
import hashlib
from collections import defaultdict
from collections.abc import Container
from collections.abc import Iterable
from functools import cache
from typing import Any
from typing import NamedTuple

from . import naming

# Where the mark is in a note type
_KEY = "sheets2anki"


@cache
def _hidden(spreadsheet: str) -> str:
    """
    Returns what stands for a spreadsheet in a mark. Its id leads to its content, which is
    nobody's business if the user shares a deck.
    """
    return hashlib.sha256(spreadsheet.encode()).hexdigest()[:16]


class Mark(NamedTuple):
    """What the add-on made a note type for."""

    spreadsheet: str  # as ``_hidden`` returns it
    gid: str  # of the tab, or "" if the link did not name it
    student: str
    kind: str

    @property
    def owner(self) -> tuple[str, str]:
        """The student and the kind of cards."""
        return self.student, self.kind


def _read(stored: Any) -> Mark | None:
    """Returns a mark that was stored as a dictionary, or None if it is not a usable one."""
    if not isinstance(stored, dict):
        return None
    mark = Mark(*(str(stored.get(name) or "") for name in Mark._fields))
    is_usable = mark.spreadsheet and mark.student and mark.kind in naming.KINDS
    return mark if is_usable else None


def _ids_of(note_type: dict[str, Any]) -> set[int]:
    """
    Returns the id of a note type, and the one it had in the package it comes from: Anki may
    have had to give it another one.
    """
    return {note_type["id"], note_type.get("originalId")} - {None}


def _mark_of(note_type: dict[str, Any]) -> Mark | None:
    stored = note_type.get(_KEY) or {}
    mark = _read(stored)
    # A copy that the user made of a note type has its mark, too, but it is not ours.
    return mark if mark and stored.get("id") in _ids_of(note_type) else None


class Marks:
    """
    The marks of all note types in a collection, whatever the user called these.

    The methods get the key of a tab (see ``config_manager.tab_key``).
    """

    def __init__(self, col: Any) -> None:
        self._by_spreadsheet: dict[str, dict[int, Mark]] = defaultdict(dict)
        for note_type in col.models.all():
            if mark := _mark_of(note_type):
                self._by_spreadsheet[mark.spreadsheet][int(note_type["id"])] = mark
        self._marked = {i for marks in self._by_spreadsheet.values() for i in marks}

    def to_save(self) -> dict[str, dict[str, str]]:
        """Returns all marks for a backup, by the id of the note type (see ``read_marks``)."""
        return {
            str(note_type_id): mark._asdict()
            for marks in self._by_spreadsheet.values()
            for note_type_id, mark in marks.items()
        }

    def tabs_of(self, spreadsheet: str) -> dict[str, dict[int, Mark]]:
        """Returns the note types that were made for a spreadsheet, by the key of the tab."""
        found: dict[str, dict[int, Mark]] = defaultdict(dict)
        for note_type_id, mark in self._of_spreadsheet(spreadsheet)[0].items():
            found[f"{spreadsheet}#{mark.gid}"][note_type_id] = mark
        return found

    def of(self, tab: str) -> dict[int, Mark]:
        """Returns the note types that were made for a tab."""
        same, gid = self._of_spreadsheet(tab)
        return {i: mark for i, mark in same.items() if mark.gid == gid}

    def in_doubt(self, tab: str) -> dict[int, Mark]:
        """
        Returns those that may have been made for a tab. A link that names no tab leads to
        the first one, which may be the one that another link names.
        """
        same, gid = self._of_spreadsheet(tab)
        return {i: mark for i, mark in same.items() if bool(mark.gid) != bool(gid)}

    def of_others(self, tab: str) -> set[int]:
        """Returns those that were made for another tab, or another spreadsheet."""
        return self._marked - self.of(tab).keys() - self.in_doubt(tab).keys()

    def of_unknown(self, tabs: Iterable[str]) -> dict[int, str]:
        """
        Returns the note types that certainly were made for none of these tabs, each with
        something that stands for its own tab. It only tells these tabs apart: the key of a
        tab is not in the marks.
        """
        known = {i for tab in tabs for i in (*self.of(tab), *self.in_doubt(tab))}
        return {
            note_type_id: f"{spreadsheet}#{mark.gid}"
            for spreadsheet, marks in self._by_spreadsheet.items()
            for note_type_id, mark in marks.items()
            if note_type_id not in known
        }

    def named(self, tab: str, note_type_ids: Container[int]) -> str:
        """
        Returns the key of a tab with its gid, if only the marks of its note types tell that:
        the link on another computer named it. If they do not, the key stays as it is.
        """
        same, gid = self._of_spreadsheet(tab)
        gids = {mark.gid for i, mark in same.items() if i in note_type_ids} - {""}
        return f"{tab}{gids.pop()}" if not gid and len(gids) == 1 else tab

    def _of_spreadsheet(self, tab: str) -> tuple[dict[int, Mark], str]:
        spreadsheet, _, gid = tab.partition("#")
        return self._by_spreadsheet.get(_hidden(spreadsheet), {}), gid


def read_marks(saved: Any) -> dict[str, Mark]:
    """Returns the marks in a backup (see ``Marks.to_save``). Older ones have none."""
    items = saved.items() if isinstance(saved, dict) else ()
    return {i: mark for i, stored in items if (mark := _read(stored))}


def put_mark(col: Any, note_type_id: int, tab: str, student: str, kind: str) -> None:
    """
    Marks a note type as one of a tab.

    If it has a mark that names the tab, that one stays: the present link may tell less.
    """
    note_type = col.models.get(note_type_id)
    spreadsheet, _, gid = tab.partition("#")
    mark = _mark_of(note_type)
    if mark is None or not mark.gid:
        mark = Mark(_hidden(spreadsheet), gid, student, kind)
    _store(col, note_type, {"id": note_type_id, **mark._asdict()})


def move_marks(col: Any, before: str, tab: str) -> None:
    """
    Marks the note types of a tab as those of another one, which goes on with its notes.

    Nothing changes if the link of the other one does not name it: the marks tell more.
    """
    _, _, gid = tab.partition("#")
    for note_type_id, mark in Marks(col).of(before).items() if gid else ():
        moved = mark._replace(gid=gid)
        note_type = col.models.get(note_type_id)
        _store(col, note_type, {"id": note_type_id, **moved._asdict()})


def remove_later_marks(
    col: Any, note_type_ids: Iterable[int], before: dict[str, Mark]
) -> None:
    """
    Removes the marks of note types that did not have the same one when a backup was made.
    They had other notes then, maybe those of a spreadsheet that version 3.0.3 forgot.

    Args:
        note_type_ids: The note types of the notes that were restored.
        before: The marks in the backup (see ``read_marks``).
    """
    for note_type_id in note_type_ids:
        note_type = col.models.get(note_type_id)
        mark = _mark_of(note_type)
        # A tab may go on as another one (see ``move_marks``), so it does not count.
        if mark and not any(
            then.spreadsheet == mark.spreadsheet and then.owner == mark.owner
            for i in _ids_of(note_type)
            if (then := before.get(str(i)))
        ):
            _store(col, note_type, None)


def _store(col: Any, note_type: dict[str, Any], mark: dict[str, Any] | None) -> None:
    if note_type.get(_KEY) == mark:
        return
    # A copy, because Anki caches the original: a failed save must not leave it looking as
    # if it had worked.
    changed = {k: copy.deepcopy(v) for k, v in note_type.items() if k != _KEY}
    if mark:
        changed[_KEY] = mark
    # The card templates stay as they are, even if there is something wrong with them.
    col.models.update_dict(changed, skip_checks=True)
