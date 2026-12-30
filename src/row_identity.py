"""Recognizes the rows of a spreadsheet by what is in them.

The ID tells which row a note belongs to. But the user may have numbered the rows again, or
given their IDs to other rows. Then the reviews of a note would go on with another question.

Usually, the question is enough to recognize a row. But many rows may have the same one, for
example "Definition?" for each concept. Then the answer tells them apart, too. If some rows even
share both ("True or false?"), what they are about has to be the same, and then all other texts.
And if these are, too, only the clozes are left: each row may hide another part of the same
sentence.

If there is a fixed set of questions for each concept, a student may have only one of these rows
at a time. Then the question seems to be enough. But rows with another concept are other cards.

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
from functools import partial
from itertools import chain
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
# What a card is about, the most specific first. That is on its front, next to the question.
_SUBJECTS = (cols.hierarchy_4, cols.hierarchy_3, cols.hierarchy_2)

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
    def subjects(self) -> Identity:
        """The concept, the subtopic and the topic. Each of them may be empty."""
        return tuple(comparable(self._text_of(name)).casefold() for name in _SUBJECTS)

    @property
    def subject(self) -> str:
        """The most specific of them that is there. The user may add the others later."""
        return next(filter(None, self.subjects), "")

    @property
    def front(self) -> Identity:
        """What the card asks, and about what."""
        return (self.question, *self.subjects)

    @cached_property
    def others(self) -> Identity:
        return tuple(comparable(self._text_of(name)) for name in _OTHER_TEXTS)

    def is_about_something_else(self, other: "Content") -> bool:
        """Compares the most specific subject that both have."""
        for own, others in zip(self.subjects, other.subjects, strict=True):
            if own and others:
                return own != others
        return False

    def is_another_card(self, other: "Content") -> bool:
        """
        Checks whether two contents have nothing in common, except perhaps the question. The
        user may correct the answer of a row, or give its topic another name, but hardly both.
        """
        return self.answer != other.answer and self.is_about_something_else(other)

    def is_same_card(self, other: "Content") -> bool:
        """Checks whether two contents with the same question have all in common that counts."""
        return self.answer == other.answer and not self.is_about_something_else(other)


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
    lambda content: (content.subject,),
    lambda content: content.others,
    lambda content: (content.with_clozes,),
)
_LENGTH_OF_ALL_PARTS = 4 + len(_OTHER_TEXTS)


# Something that tells some rows apart, for example their IDs, and their contents
Group = Iterable[tuple[Hashable, Content]]


class Identities:
    """Knows what is needed to recognize a row (see the description of this module)."""

    def __init__(self, rows: Iterable[Group], notes: Iterable[Group] = ()) -> None:
        """
        Args:
            rows: Those of each student. What several of them share is not enough.
            notes: The same for notes. Their rows may be gone.
        """
        self._repeated: set[Identity] = set()
        self._repeated_fronts: set[Identity] = set()
        # An answer such as "yes" does not tell which card it belongs to, nor does none.
        self._common_answers = {""}
        of_rows, of_notes = ([[*group] for group in groups] for groups in (rows, notes))
        for group in of_rows:
            answers = ((content.answer, row) for row, content in group)
            self._common_answers |= _of_several(answers)
        for group in of_notes:
            # Those with the same question may be of one row that has got another ID since.
            answers = ((content.answer, content.question) for _, content in group)
            self._common_answers |= _of_several(answers)
        for group in of_rows + of_notes:
            self._repeated |= _repeated(group)
            fronts = ((content.front, row) for row, content in group)
            self._repeated_fronts |= _of_several(fronts)

    def of(self, content: Content) -> Identity:
        """Returns what tells the row of a note from all others in its group."""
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

    def _have_same_answer(self, note: Content, row: Content) -> bool:
        return note.answer == row.answer and row.answer not in self._common_answers

    def has_question_of(self, note: Content, row: Content) -> bool:
        """
        Checks whether a row with the ID of a note still has its question. The user may have
        corrected the answer, or given the topic another name. But if both are others, it is
        another card.
        """
        return note.question == row.question and (
            self._have_same_answer(note, row) or not note.is_about_something_else(row)
        )

    def is_of(self, note: Content, row: Content) -> bool:
        """
        Checks whether a note belongs to a row with its ID, also if many rows have the same
        question. If only one of them asks it about this concept, that is enough.
        """
        is_only_one = any(note.subjects) and note.front not in self._repeated_fronts
        return self.has_question_of(note, row) and (
            self.of(note) in self.of_notes_for(row)
            or (is_only_one and note.front == row.front)
        )

    def is_reworded(self, note: Content, row: Content) -> bool:
        """Checks whether only the question of the row with the ID of a note is another one."""
        return (
            note.question != row.question
            and self._have_same_answer(note, row)
            and not note.is_about_something_else(row)
        )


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
        of_several = _of_several((texts, row) for texts, row, _ in longer)
        same = [entry for entry in longer if entry[0] in of_several]
        repeated |= of_several
    return repeated


def _of_several[T: Hashable](texts: Iterable[tuple[T, Hashable]]) -> set[T]:
    """Returns the texts that several rows or cards have, given which one has each of them."""
    counts = Counter(text for text, _ in {*texts})
    return {text for text, count in counts.items() if count > 1}


# =============================================================================
# NOTES WHOSE CONTENT IS IN OTHER ROWS NOW
# =============================================================================


class _Found(NamedTuple):
    """Rows of a student with the question of a note. All have the same answer and subjects."""

    student: str
    content: Content
    ids: set[str]


class _Rows:
    """Finds the rows with the content of a note."""

    def __init__(
        self,
        identities: Identities,
        rows: Iterable[tuple[str, Iterable[str], Content]],
    ) -> None:
        """
        Args:
            rows: The ID of each row, its students, and the content.
        """
        self._identities = identities
        self._found: dict[Identity, dict[Hashable, _Found]] = defaultdict(dict)
        for row_id_, students, content in rows:
            for identity in identities.of_notes_for(content):
                found = self._found[identity]
                for student in students:
                    key = (student, content.answer, content.subjects)
                    new = _Found(student, content, set())
                    found.setdefault(key, new).ids.add(row_id_)

    def with_content_of(self, note: Entry) -> list[_Found]:
        """Returns the rows that may be the one of a note, whatever their IDs are."""
        found = self._found.get(self._identities.of(note.content), {})
        return [rows for rows in found.values() if _may_be_of(*rows[:2], note)]

    def own_with_content_of(self, note: Entry) -> list[_Found]:
        """Returns only those for the student of the note."""
        found = self.with_content_of(note)
        return [rows for rows in found if rows.student == note.student]


def _may_be_of(student: str, row: Content, note: Entry) -> bool:
    """
    Checks whether a row with the question of a note may be the one of this note. If it is for
    the same student, perhaps only the topic has another name now.
    """
    if student == note.student:
        return not row.is_another_card(note.content)
    return not row.is_about_something_else(note.content)


def _all_rows(identities: Identities, rows: Iterable[SheetRow]) -> _Rows:
    return _Rows(identities, ((row.row_id, row.students, row.content) for row in rows))


def _rows_in_use(identities: Identities, wanted: Iterable[Entry]) -> _Rows:
    return _Rows(
        identities, ((entry.row_id, [entry.student], entry.content) for entry in wanted)
    )


class _Wanted:
    """What a student gets notes of now."""

    def __init__(self, entries: Iterable[Entry]) -> None:
        self._contents = {(row.row_id, row.is_reverse): row.content for row in entries}

    def asks_for(self, note: Entry) -> bool:
        return (note.row_id, note.is_reverse) in self._contents

    def row_of(self, note: Entry) -> Content | None:
        """Returns what the row with the ID of a note has now, if it leads to any note."""
        # If two rows have the same ID, the reverse note may come from the other one.
        kinds = (note.is_reverse, not note.is_reverse)
        contents = (self._contents.get((note.row_id, kind)) for kind in kinds)
        return next(filter(None, contents), None)


class _Located(NamedTuple):
    """Tells where the content of a note is now."""

    identity: Identity
    is_in_place: bool  # The note still belongs to its row.
    is_in_own: bool  # Another row for the student has the content.
    is_in_others: bool  # Another row that is only for other students has it.
    is_adapted: bool = False  # Its row may be a later version of the former one.
    # A row asks for the note, or for a new one with the content.
    is_affected: bool = True


def _in_other_rows(notes: list[_Located]) -> list[_Located]:
    """
    Returns those notes of a student whose content is in other rows now.

    If a few rows were adapted, the others are former versions of them. But if most were, they
    may be other cards, for example the same words in another language.

    A row that is only for other students may have been the one of this student before. But if
    each has rows of their own with the same questions, it never was. Then most notes have
    their content in both, and the user has corrected the rows of the others.
    """
    # If another note with the same content still belongs to its row, there were several rows
    # with it, and the user has removed one, or changed it. They may also have added clozes.
    in_place = {note.identity for note in notes if note.is_in_place}
    in_place |= {*map(_without_clozes, in_place)}
    staying = [note for note in notes if note.identity in in_place]
    gone = [
        note
        for note in notes
        if note.identity not in in_place
        and any(note.identity)
        and (note.is_in_own or note.is_in_others)
    ]
    if sum(note.is_adapted for note in gone) <= len(staying):
        gone = [note for note in gone if not note.is_adapted]
    own = [note for note in gone if note.is_in_own]
    of_others = [note for note in gone if not note.is_in_own]
    in_both = sum(note.is_in_others for note in staying)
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
        *(
            (((entry.row_id, entry.content) for entry in entries) for entries in groups)
            for groups in (wanted_by_student.values(), notes_by_student.values())
        )
    )
    locate = partial(
        _located,
        identities,
        _all_rows(identities, rows),
        _rows_in_use(identities, chain(*wanted_by_student.values())),
    )
    moved: list[_Located] = []
    for student, theirs in notes_by_student.items():
        new = _Wanted(wanted_by_student.get(student, ()))
        moved += _in_other_rows([locate(new, note) for note in theirs])
    is_affected = any(note.is_affected for note in moved)
    are_several = _are_several(note.identity for note in moved)
    return len(moved) if is_affected and are_several else 0


def _located(
    identities: Identities, rows: _Rows, in_use: _Rows, wanted: _Wanted, note: Entry
) -> _Located:
    """
    Finds the content of a note.

    Args:
        rows: All rows of the spreadsheet.
        in_use: Those that are synchronized.
        wanted: What the student of the note gets notes of now.
    """
    content = note.content
    found = rows.with_content_of(note)
    if any(note.row_id in r.ids for r in found):
        # Its row is still there, so no other one has it with another name of the topic.
        found = [r for r in found if not content.is_about_something_else(r.content)]
    elsewhere = [r for r in found if r.ids != {note.row_id}]
    own = [r for r in elsewhere if r.student == note.student]
    new = in_use.own_with_content_of(note)

    def is_copied_to(found: list[_Found]) -> bool:
        return any(content.is_same_card(r.content) for r in found)

    row = wanted.row_of(note)
    is_reworded = row is not None and identities.is_reworded(content, row)
    if row is None:
        # It is not synchronized any more, or is gone.
        ids = chain(*(r.ids for r in rows.own_with_content_of(note)))
        is_in_place = note.row_id in ids and not is_copied_to(new)
    elif is_reworded:
        is_in_place = not is_copied_to(elsewhere)
    else:
        is_in_place = identities.is_of(content, row) or (
            identities.has_question_of(content, row) and not is_copied_to(own)
        )
    return _Located(
        identities.of(content),
        is_in_place,
        is_in_own=bool(own),
        is_in_others=len(elsewhere) > len(own),
        is_adapted=is_reworded,
        is_affected=wanted.asks_for(note) or bool(new),
    )


def beside_their_rows(
    rows: Mapping[str, Iterable[SheetRow]], notes: Iterable[tuple[Entry, Row]]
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
    groups: dict[str, list[tuple[str, Content]]] = defaultdict(list)
    for row in chain(*rows.values()):
        for student in row.students:
            # Two rows with the same ID may be the former and the present version of one.
            groups[student].append((row.row_id, row.content))
    identities = Identities(groups.values())
    located: dict[str, list[_Located]] = defaultdict(list)
    for note, present in notes:
        found = _beside_its_row(identities, rows[note.row_id], note, present)
        located[note.student].append(found)
    beside = [note for theirs in located.values() for note in _in_other_rows(theirs)]
    return len(beside) if _are_several(note.identity for note in beside) else 0


def _beside_its_row(
    identities: Identities, rows: Iterable[SheetRow], note: Entry, present: Row
) -> _Located:
    """
    Finds the content of a note in the rows with its ID.

    Args:
        rows: All rows with this ID.
        present: The one of them that is synchronized.
    """
    identity = identities.of(note.content)
    [row] = (row.content for row in rows if row.row is present)
    found = [
        (student, other.content)
        for other in rows
        if other.row is not present
        and identity in identities.of_notes_for(other.content)
        for student in other.students
        if _may_be_of(student, other.content, note)
    ]
    own = [content for student, content in found if student == note.student]
    has_former_answer = row.answer == note.content.answer or all(
        content.answer != note.content.answer for content in own
    )
    is_same_card = identities.is_of(note.content, row)
    return _Located(
        identity,
        is_in_place=is_same_card and has_former_answer,
        is_in_own=bool(own),
        is_in_others=len(found) > len(own),
        is_adapted=is_same_card or identities.is_reworded(note.content, row),
    )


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
    gone = [*notes]
    if not _are_several(identities.of(note.content) for note in gone):
        return False
    all_rows, in_use = _all_rows(identities, rows), _rows_in_use(identities, wanted)

    def is_unused(note: Entry) -> bool:
        present, used = (
            {found.student for found in found_rows.with_content_of(note)}
            for found_rows in (all_rows, in_use)
        )
        # If others have a note of it, the user may only have deleted the row of this one.
        return note.student in present - used or bool(present and not used)

    return _are_several(identities.of(note.content) for note in filter(is_unused, gone))


def _are_several(identities: Iterable[Identity]) -> bool:
    """Checks whether notes come from more than a few rows. One may lead to several notes."""
    return len({*identities}) >= FEW_NOTES


def _by_student(entries: Iterable[Entry]) -> dict[str, list[Entry]]:
    found: dict[str, list[Entry]] = defaultdict(list)
    for entry in entries:
        found[entry.student].append(entry)
    return found
