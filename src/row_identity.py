"""Recognizes the rows of a spreadsheet by what is in them.

The ID tells which row a note belongs to. But the user may have numbered the rows again, or
given their IDs to other rows. Then the reviews of a note would go on with another question.

Usually, the question is enough to recognize a row. But many rows may have the same one, for
example "Definition?" for each concept. Then the answer tells them apart, too. If some rows even
share both ("True or false?"), all other texts have to be the same. And if these are, too, only
the clozes are left: each row may hide another part of the same sentence.

Each student only has the rows with their name. The others may have rows of their own with the
same questions. So these only tell something if this student has none like them any more.
"""

from collections import Counter
from collections import defaultdict
from collections.abc import Callable
from collections.abc import Hashable
from collections.abc import Iterable
from collections.abc import Mapping
from functools import cached_property
from typing import NamedTuple

from . import templates_and_definitions as cols
from .cloze import normalize_cloze_markup
from .naming import nfc
from .remote_deck import FEW_NOTES
from .remote_deck import Row
from .remote_deck import comparable
from .remote_deck import row_id
from .remote_deck import row_students

# REVERSE is no text. It tells how many notes a row has.
_NO_OTHER_TEXTS = (cols.identifier, cols.question, cols.answer, cols.reverse)
_OTHER_TEXTS = [name for name in cols.NOTE_FIELDS if name not in _NO_OTHER_TEXTS]

# As many of the ``_PARTS`` of a content as are needed
Identity = tuple[str, ...]


# =============================================================================
# CONTENT
# =============================================================================


class Content:
    """What is in a row or in a note, without what a sync may have changed in it."""

    def __init__(self, text_of: Callable[[str], str]) -> None:
        """
        Args:
            text_of: Returns the text in the field or column with this name.
        """
        self._text_of = text_of

    @cached_property
    def question(self) -> str:
        return comparable(self._text_of(cols.question))

    @cached_property
    def answer(self) -> str:
        return comparable(self._text_of(cols.answer))

    @cached_property
    def with_clozes(self) -> str:
        """The question with its clozes."""
        text = normalize_cloze_markup(self._text_of(cols.question))
        return "".join(nfc(text).split())

    @cached_property
    def others(self) -> Identity:
        return tuple(comparable(self._text_of(name)) for name in _OTHER_TEXTS)


class SheetRow:
    """A row with an ID, whether it is marked for synchronization or not."""

    def __init__(self, row: Row) -> None:
        self.row = row
        self.row_id = row_id(row)
        self.students = row_students(row)
        self.content = Content(lambda name: str(row.get(name, "")))


class Entry(NamedTuple):
    """The content of a note, or of one that a row asks for, and what its ID is made of."""

    student: str
    row_id: str
    content: Content
    is_reverse: bool = False


# =============================================================================
# IDENTITY
# =============================================================================


# What tells rows apart, the most important first. The clozes come last, because a note may
# still be from before the user has added them.
_PARTS: tuple[Callable[[Content], Identity], ...] = (
    lambda content: (content.question,),
    lambda content: (content.answer,),
    lambda content: content.others,
    lambda content: (content.with_clozes,),
)
_LENGTH_OF_ALL_PARTS = 3 + len(_OTHER_TEXTS)


class Identities:
    """Knows what is needed to recognize a row (see the description of this module)."""

    def __init__(self, groups: Iterable[Iterable[tuple[Hashable, Content]]]) -> None:
        """
        Args:
            groups: The rows or notes of one student each: something that tells them apart,
                and the content. What several of them share is not enough.
        """
        self._repeated: set[Identity] = set().union(*map(_repeated, groups))

    def of(self, content: Content) -> Identity:
        """Returns what tells the row of a note from all others."""
        identity: Identity = ()
        for part in _PARTS:
            identity += part(content)
            if identity not in self._repeated:
                break
        return identity

    def of_notes_for(self, row: Content) -> set[Identity]:
        """
        Returns what the notes of a row may have. The question of a basic or a reverse note has
        no clozes.
        """
        identity = self.of(row)
        return {identity, _without_clozes(identity)}


def _without_clozes(identity: Identity) -> Identity:
    """Returns what a note of the same row has whose question has no clozes."""
    if len(identity) < _LENGTH_OF_ALL_PARTS:
        return identity
    question, *more = identity[:-1]
    return (question, *more, question)


def _repeated(group: Iterable[tuple[Hashable, Content]]) -> set[Identity]:
    """Returns the questions, the questions with their answers, and so on, of several rows."""
    repeated: set[Identity] = set()
    nothing: Identity = ()
    same = [(nothing, row, content) for row, content in group]
    for part in _PARTS:
        longer = [(texts + part(content), row, content) for texts, row, content in same]
        rows = {(texts, row) for texts, row, _ in longer}
        counts = Counter(texts for texts, _ in rows)
        same = [entry for entry in longer if counts[entry[0]] > 1]
        repeated.update(texts for texts, _, _ in same)
    return repeated


# =============================================================================
# NOTES WHOSE CONTENT IS IN OTHER ROWS NOW
# =============================================================================


class _Located(NamedTuple):
    """Tells where the content of a note is now."""

    identity: Identity
    is_in_place: bool  # The note still belongs to its row.
    is_in_own: bool  # Another row for the student has the content.
    is_in_others: bool  # Another row that is only for other students has it.
    # A row asks for the note, or for a new one with the content.
    is_affected: bool = True


def _in_other_rows(notes: list[_Located]) -> list[_Located]:
    """
    Returns those notes of a student whose content is in other rows now.

    A row that is only for other students may have been the one of this student before. But if
    each has rows of their own with the same questions, it never was. Then most notes have
    their content in both, and the user has corrected the rows of the others.
    """
    gone = [note for note in notes if not note.is_in_place and any(note.identity)]
    own = [note for note in gone if note.is_in_own]
    of_others = [note for note in gone if note.is_in_others and not note.is_in_own]
    in_both = sum(note.is_in_place and note.is_in_others for note in notes)
    return own + of_others if in_both < len(of_others) else own


def renumbered(
    rows: Iterable[SheetRow], wanted: Iterable[Entry], notes: Iterable[Entry]
) -> int:
    """
    Counts the notes whose content only is in rows with other IDs now. That is what is left if
    the user has numbered the rows again, or uses copies of them with new IDs.

    Args:
        rows: All rows of the spreadsheet.
        wanted: What the students get notes of now.
        notes: All notes, also those that no row asks for. These may stay as they are, for
            example because their rows are not marked for synchronization any more.

    Returns:
        0 if there are only one or two such rows, or if these notes stay, or are deleted, and
        their students do not get new ones for them. Then the user may only have deleted rows
        whose questions another student has, too, or a draft.
    """
    wanted_by_student, notes_by_student = _by_student(wanted), _by_student(notes)
    # Rows that are not synchronized do not count here. The user may have kept the old ones
    # there, and corrected the answers in the others.
    identities = Identities(
        ((entry.row_id, entry.content) for entry in entries)
        for entries in (*wanted_by_student.values(), *notes_by_student.values())
    )
    places: dict[Identity, dict[str, set[str]]] = defaultdict(lambda: defaultdict(set))
    for row in rows:
        for identity in identities.of_notes_for(row.content):
            for student in row.students:
                places[identity][student].add(row.row_id)
    moved: list[_Located] = []
    for student, theirs in notes_by_student.items():
        new = wanted_by_student.get(student, [])
        moved += _in_other_rows(_located(identities, places, student, new, theirs))
    is_affected = any(note.is_affected for note in moved)
    are_several = _are_several(note.identity for note in moved)
    return len(moved) if is_affected and are_several else 0


def _located(
    identities: Identities,
    places: Mapping[Identity, Mapping[str, set[str]]],
    student: str,
    wanted: Iterable[Entry],
    notes: Iterable[Entry],
) -> list[_Located]:
    """
    Finds the rows with the content of the notes of a student.

    Args:
        places: The IDs of the rows with a content, by the student.
        wanted: What the student gets notes of now.
    """
    wanted_ids: dict[Identity, set[str]] = defaultdict(set)
    copies = set()
    asked_for = set()
    for entry in wanted:
        asked_for.add((entry.row_id, entry.is_reverse))
        for identity in identities.of_notes_for(entry.content):
            wanted_ids[identity].add(entry.row_id)
            copies.add((identity, entry.content.answer))

    def is_in_row(note: Entry, identity: Identity) -> bool:
        if note.row_id in wanted_ids.get(identity, ()):
            return True
        # Its row is not synchronized any more. The user may have copied it.
        ids = places.get(identity, {}).get(student, ())
        return note.row_id in ids and (identity, note.content.answer) not in copies

    keyed = [(note, identities.of(note.content)) for note in notes]
    # If another note with the same content still belongs to its row, there were several rows
    # with it, and the user has removed one, or changed it. They may also have added clozes.
    in_place = {identity for note, identity in keyed if is_in_row(note, identity)}
    in_place |= {*map(_without_clozes, in_place)}
    return [
        _Located(
            identity,
            is_in_place=identity in in_place,
            is_in_own=student in places.get(identity, ()),
            is_in_others=any(
                name != student and ids != {note.row_id}
                for name, ids in places.get(identity, {}).items()
            ),
            is_affected=(note.row_id, note.is_reverse) in asked_for
            or identity in wanted_ids,
        )
        for note, identity in keyed
    ]


def beside_their_rows(
    identities: Identities,
    rows: Mapping[str, Iterable[SheetRow]],
    notes: Iterable[tuple[Entry, Row]],
) -> int:
    """
    Counts the notes that would get the question of another row, although their own one is still
    in the spreadsheet, with the same ID. Perhaps it is not marked for synchronization any more,
    or is for another student now, and the user has numbered the rows of the next unit of a
    course from 1 again.

    Args:
        rows: All rows of the spreadsheet, by ID.
        notes: The notes that a row asks for, with this row.

    Returns:
        0 if there are only one or two such questions.
    """
    located: dict[str, list[_Located]] = defaultdict(list)
    for note, wanted in notes:
        identity = identities.of(note.content)
        is_in_place = False
        students: set[str] = set()
        for row in rows[note.row_id]:
            if identity in identities.of_notes_for(row.content):
                if row.row is wanted:
                    is_in_place = True
                else:
                    students.update(row.students)
        located[note.student].append(
            _Located(
                identity,
                is_in_place,
                is_in_own=note.student in students,
                is_in_others=bool(students - {note.student}),
            )
        )
    beside = [note for theirs in located.values() for note in _in_other_rows(theirs)]
    return len(beside) if _are_several(note.identity for note in beside) else 0


def are_in_unused_rows(
    identities: Identities,
    rows: Iterable[SheetRow],
    wanted: Iterable[Entry],
    notes: Iterable[Entry],
) -> bool:
    """
    Checks whether the content of several notes is still in the spreadsheet, but only in rows
    that lead to no note, because they are not marked for synchronization, or for a student who
    is not enabled.

    Args:
        rows: All rows of the spreadsheet.
        wanted: What the students get notes of now.
        notes: Notes whose rows are gone.
    """
    gone = [(note.student, identities.of(note.content)) for note in notes]
    if not _are_several(identity for _, identity in gone):
        return False
    present: dict[Identity, set[str]] = defaultdict(set)
    for row in rows:
        for identity in identities.of_notes_for(row.content):
            present[identity].update(row.students)
    in_use: dict[Identity, set[str]] = defaultdict(set)
    for entry in wanted:
        for identity in identities.of_notes_for(entry.content):
            in_use[identity].add(entry.student)
    return _are_several(
        identity
        for student, identity in gone
        # If others have a note of it, the user may only have deleted the row of this one.
        if student in present[identity] - in_use[identity]
        or (present[identity] and not in_use[identity])
    )


def _are_several(identities: Iterable[Identity]) -> bool:
    """Checks whether notes come from more than a few rows. One may lead to several notes."""
    return len({*identities}) >= FEW_NOTES


def _by_student(entries: Iterable[Entry]) -> dict[str, list[Entry]]:
    found: dict[str, list[Entry]] = defaultdict(list)
    for entry in entries:
        found[entry.student].append(entry)
    return found
