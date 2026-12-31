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

If a restore brings back notes that may be from another spreadsheet, their note type loses its
mark. That tells all computers to look at its notes again (see ``DeckNoteTypes``).
"""

import copy
import hashlib
from collections import Counter
from collections import defaultdict
from collections.abc import Container
from collections.abc import Iterable
from collections.abc import Mapping
from functools import cache
from typing import Any
from typing import NamedTuple

from . import naming
from .anki_ops import in_transaction

# Where the mark is in a note type
_KEY = "sheets2anki"
# What is there after a restore, until it is certain again whose the notes are
_RESTORED = {"restored": True}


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

    def is_of(self, tab: str) -> bool:
        """Checks whether the note type was made for this tab (see ``Marks``)."""
        spreadsheet, _, gid = tab.partition("#")
        return (self.spreadsheet, self.gid) == (_hidden(spreadsheet), gid)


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
        # Those without a mark whose notes a restore has brought back (see ``flag_restored``)
        self.restored: set[int] = set()
        for note_type in col.models.all():
            if mark := _mark_of(note_type):
                self._by_spreadsheet[mark.spreadsheet][int(note_type["id"])] = mark
            elif note_type.get(_KEY) == _RESTORED:
                self.restored.add(int(note_type["id"]))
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

    def gid_of(self, tab: str, counts: Mapping[int, int]) -> str | None:
        """
        Returns the gid of the tab that most of these notes were made for, "" if the link did
        not name it, or None if the marks do not tell.

        Args:
            tab: Any tab of the spreadsheet.
            counts: The number of notes of each note type. The user may have moved some from
                the deck of another tab, whose note types then belong to this one, too.
        """
        same, _ = self._of_spreadsheet(tab)
        notes: Counter[str] = Counter()
        for note_type_id in same.keys() & counts.keys():
            notes[same[note_type_id].gid] += counts[note_type_id]
        for gid, count in notes.most_common(1):
            if 2 * count > notes.total():
                return gid
        return None

    def went_on_as(self, tab: str, note_type_ids: Iterable[int]) -> str:
        """
        Returns the key of the tab that has the notes of another one now, which had these note
        types before. If none has, or if that is not certain, returns the key of this one.
        """
        if self.of(tab):
            return tab
        gid = self.gid_of(tab, dict.fromkeys(note_type_ids, 1))
        return tab if gid is None else f"{tab.partition('#')[0]}#{gid}"

    def _of_spreadsheet(self, tab: str) -> tuple[dict[int, Mark], str]:
        spreadsheet, _, gid = tab.partition("#")
        return self._by_spreadsheet.get(_hidden(spreadsheet), {}), gid


def read_marks(saved: Any) -> dict[str, Mark]:
    """Returns the marks in a backup (see ``Marks.to_save``). Older ones have none."""
    items = saved.items() if isinstance(saved, dict) else ()
    return {i: mark for i, stored in items if (mark := _read(stored))}


def with_other_tabs(marks: dict[str, Mark], tabs: Mapping[str, str]) -> dict[str, Mark]:
    """
    Returns the marks in a backup with other tabs.

    Args:
        tabs: ``{old: new}``. Both are tabs of the same spreadsheet.
    """

    def changed(mark: Mark) -> Mark:
        for old, new in tabs.items():
            if mark.is_of(old):
                return mark._replace(gid=new.partition("#")[2])
        return mark

    return {note_type_id: changed(mark) for note_type_id, mark in marks.items()}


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


def move_marks(col: Any, note_type_ids: Iterable[int], tab: str) -> None:
    """
    Marks note types as those of another tab of the same spreadsheet, which goes on with
    their notes. Those without a mark do not get one.

    If that fails for one, none is changed: the notes of some students would belong to
    another tab then than those of the others.
    """
    spreadsheet, _, gid = tab.partition("#")

    def move() -> None:
        for note_type_id in note_type_ids:
            note_type = col.models.get(note_type_id)
            mark = note_type and _mark_of(note_type)
            if mark and mark.spreadsheet == _hidden(spreadsheet):
                moved = mark._replace(gid=gid)
                _store(col, note_type, {"id": note_type_id, **moved._asdict()})

    in_transaction(col, move)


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


def remove_wrong_marks(
    col: Any, tabs: Mapping[str, Iterable[str]], known_tabs: Container[str]
) -> None:
    """
    Removes the marks of restored note types that name another tab than the settings which
    come back with them.

    Either the notes of that tab went on as those of another one since then, and the note
    type was deleted, so its former mark is back. Or its notes stayed next to those in the
    backup, because their tab has the same note type now. In both cases, only the settings
    tell whose the notes are. The next synchronization marks what is certain again.

    Args:
        tabs: The tabs that have each note type in these settings, by its id.
        known_tabs: Those that had a deck of their own here before, and those in the backup,
            with the links of then, that no computer uses any more. If the link in the
            settings names no tab, the mark of any other one is right (see
            ``decks.choose_tab``).
    """

    def is_wrong(mark: Mark, tab: str) -> bool:
        spreadsheet, _, gid = tab.partition("#")
        if mark.spreadsheet != _hidden(spreadsheet) or mark.gid in ("", gid):
            return False
        return bool(gid) or f"{spreadsheet}#{mark.gid}" in known_tabs

    for note_type_id, keys in tabs.items():
        note_type = col.models.get(int(note_type_id))
        mark = _mark_of(note_type)
        if mark and any(is_wrong(mark, tab) for tab in keys):
            _store(col, note_type, None)


def flag_restored(col: Any, note_type_ids: Iterable[int]) -> None:
    """
    Stores in note types without a mark that a restore has brought back notes with them.

    If some of its notes were unclear, a note type had none before. So nothing else tells
    other computers that there are more of them now.
    """
    for note_type_id in note_type_ids:
        note_type = col.models.get(note_type_id)
        if not _mark_of(note_type):
            _store(col, note_type, _RESTORED)


def remove_mark(col: Any, note_type_id: int) -> None:
    """
    Removes the mark of a note type whose notes are not those of the tab any more, although
    it was made for it (see ``decks._set_aside``). It looks like a restored one then.
    """
    _store(col, col.models.get(note_type_id), _RESTORED)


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
