"""Recognizes the rows of a spreadsheet by what is in them.

The ID tells which row a note belongs to. But the user may have numbered the rows again, or
given their IDs to other rows. Then the reviews of a note would go on with another question.

Usually, the question is enough to recognize a row. But many rows may have the same one, for
example "Definition?" for each concept. Then these tell them apart, the most important first:

- An answer that no other card has. Then nothing else matters. The topic may be a number, such
  as "Lesson 3", which changes together with the IDs. A question with clozes contains its
  answer.
- The other texts on the back, if each of these rows has different ones.
- What a card is about, if some rows even share the answer ("True or false?").
- All other texts, and at last the clozes: each row may hide another part of one sentence.

If there is a fixed set of questions for each concept, a student may have only one of these rows
at a time. Then the question seems to be enough. But rows with another concept are other cards,
unless their answers tell that it only has another name now.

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
# What is on the back next to the answer, without what only sorts the cards
_BACK = (
    cols.info_1,
    cols.info_2,
    cols.example_1,
    cols.example_2,
    cols.mnemonic,
    cols.multimedia_1,
    cols.multimedia_2,
    cols.extra_field_1,
    cols.extra_field_2,
    cols.extra_field_3,
)

# Such answers never tell which card they belong to, even if a small spreadsheet only has one
# of each. These are the ones of the languages whose words the column SYNC may contain.
_YES_OR_NO = frozenset(
    "true false right wrong correct incorrect yes no "
    "verdadeiro verdadeira falso falsa certo certa errado errada correto correta incorreto "
    "incorreta sim não nao verdadero verdadera correcto correcta incorrecto incorrecta sí si "
    "vrai faux oui non vero vera sì wahr falsch richtig ja nein".split()
)

# What tells a content from all others: the question, and more if several have that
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
    def clozes(self) -> str:
        """The question with its clozes, or nothing if there are none."""
        text = normalize_cloze_markup(self._text_of(cols.question))
        with_clozes = "".join(nfc(text).split())
        return with_clozes if with_clozes != self.question else ""

    @property
    def without_clozes(self) -> "Content":
        """What a reverse note has, or one from before the user has added the clozes."""
        return Content(
            lambda name: self.question if name == cols.question else self._text_of(name)
        )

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
    def back(self) -> Identity:
        """The texts next to the answer. Each of them may be empty."""
        return tuple(comparable(self._text_of(name)) for name in _BACK)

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


# What tells rows apart if they even share the answer, or have none. The clozes come last,
# because a note may still be from before the user has added them.
_PARTS: tuple[Callable[[Content], Identity], ...] = (
    lambda content: (content.question,),
    lambda content: (content.answer,),
    lambda content: (content.subject,),
    lambda content: content.others,
    lambda content: (content.clozes,),
)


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
        # Those that several cards have. No answer at all does not tell anything, either.
        self._common_answers = {""}
        of_rows, of_notes = ([[*group] for group in groups] for groups in (rows, notes))
        for group in of_rows:
            answers = ((content.answer, row) for row, content in group)
            clozes = ((content.clozes, row) for row, content in group)
            self._common_answers |= _of_several(chain(answers, clozes))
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
        question = (content.question,)
        if question not in self._repeated:
            return question
        for answer in (content.answer, content.clozes):
            if self._is_telling(answer):
                return (*question, answer)
        if self._has_own_back(content):
            return question + content.back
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
        return {identity, self.of(row.without_clozes)} if row.clozes else {identity}

    def _is_telling(self, answer: str) -> bool:
        """Checks whether an answer, or a question with clozes, only belongs to one card."""
        is_yes_or_no = answer.casefold().strip(".!") in _YES_OR_NO
        return not is_yes_or_no and answer not in self._common_answers

    def _has_own_back(self, content: Content) -> bool:
        """
        Checks whether the texts next to the answer tell a card from those with the same
        question. If no other one has it, nothing tells whether these are the same everywhere.
        """
        question = (content.question,)
        return (
            question in self._repeated
            and any(content.back)
            and question + content.back not in self._repeated
        )

    def certainty(self, note: Content, row: Content) -> int:
        """
        Tells how certainly a row is the one of a note, whatever its ID and its topic are now.

        Returns:
            2 if it has the same question and an answer that no other card has, 1 if the other
            texts on the back tell that, or else 0.
        """
        if note.question != row.question:
            return 0
        answers = ((note.answer, row.answer), (note.clozes, row.clozes))
        if any(before == now and self._is_telling(now) for before, now in answers):
            return 2
        return int(
            self._has_own_back(note)
            and note.back == row.back
            and not note.is_another_card(row)
        )

    def has_question_of(self, note: Content, row: Content) -> bool:
        """
        Checks whether a row with the ID of a note still has its question. The user may have
        corrected the answer, or given the topic another name. But if both are others, it is
        another card.
        """
        return note.question == row.question and (
            self.certainty(note, row) > 0 or not note.is_about_something_else(row)
        )

    def is_of(self, note: Content, row: Content) -> bool:
        """
        Checks whether a note belongs to a row with its ID, also if many rows have the same
        question. If only one of them asks it about this concept, the user may have corrected
        the answer. But if both answers tell which card it is, it is another one: the concept
        may only be a number.
        """
        if self.certainty(note, row):
            return True
        is_only_one = self.is_only_one_about(note, row) and not all(
            map(self._is_telling, (note.answer, row.answer))
        )
        return self.has_question_of(note, row) and (
            is_only_one or self.of(note) in self.of_notes_for(row)
        )

    def is_only_one_about(self, note: Content, row: Content) -> bool:
        """Checks whether a row, and no other one, asks the question of a note about the same."""
        return (
            any(note.subjects)
            and note.front == row.front
            and note.front not in self._repeated_fronts
        )

    def is_reworded(self, note: Content, row: Content) -> bool:
        """Checks whether only the question of the row with the ID of a note is another one."""
        return (
            note.question != row.question
            and note.answer == row.answer
            and self._is_telling(row.answer)
            and not note.is_about_something_else(row)
        )

    def has_other_topic(self, note: Content, row: Content) -> bool:
        """
        Checks whether a row has the question of a note, which no other one has, but is about
        something else (see ``with_other_topics``).
        """
        return (
            note.question == row.question
            and (note.question,) not in self._repeated
            and note.is_about_something_else(row)
        )


def with_other_topics[T: Hashable](
    identities: Identities,
    notes: Iterable[tuple[T, Content, Content]],
    at_least: int = 1,
) -> set[T]:
    """
    Returns those notes whose rows only have another name of the topic (or concept) now.

    The answer of a single one may be the same as before by chance ("yes"), or because it is
    everywhere ("see the book"). But if the answers are different ones, or the other texts on
    the back, and almost all are still the same, these are the same rows.

    Args:
        notes: Something to tell each note apart, what it has, and what a row has now.
        at_least: So many must have another topic. Fewer prove nothing.
    """
    others = [entry for entry in notes if identities.has_other_topic(*entry[1:])]
    if len(others) < at_least:
        return set()
    for texts_of in (
        lambda content: (content.answer,),
        lambda content: (content.answer, *content.back),
    ):
        same = [
            texts_of(row) for _, note, row in others if texts_of(note) == texts_of(row)
        ]
        if 10 * (len(others) - len(same)) < len(others) and len({*same}) > 1:
            return {key for key, _, _ in others}
    return set()


def _repeated(group: Iterable[tuple[Hashable, Content]]) -> set[Identity]:
    """
    Returns the questions, the questions with their answers, and so on, of several rows. Also
    returns the questions with all texts next to the answers.
    """
    repeated: set[Identity] = set()
    nothing: Identity = ()
    same = [(nothing, row, content) for row, content in group]
    for number, part in enumerate(_PARTS):
        longer = [(texts + part(content), row, content) for texts, row, content in same]
        of_several = _of_several((texts, row) for texts, row, _ in longer)
        same = [entry for entry in longer if entry[0] in of_several]
        repeated |= of_several
        if number == 0:
            backs = ((texts + content.back, row) for texts, row, content in same)
            repeated |= _of_several(backs)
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
        return [
            rows
            for rows in found.values()
            if _may_be_of(self._identities, rows.student, rows.content, note)
        ]

    def own_with_content_of(self, note: Entry) -> list[_Found]:
        """Returns only those for the student of the note."""
        found = self.with_content_of(note)
        return [rows for rows in found if rows.student == note.student]


def _may_be_of(identities: Identities, student: str, row: Content, note: Entry) -> bool:
    """
    Checks whether a row with the question of a note may be the one of this note. If it is for
    the same student, perhaps only the topic has another name now.
    """
    if student == note.student:
        return not row.is_another_card(note.content) or bool(
            identities.certainty(note.content, row)
        )
    return identities.has_question_of(note.content, row)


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

    content: Content
    row: Content | None  # What the row with its ID has now, if that leads to a note
    is_in_place: bool  # The note still belongs to its row.
    is_in_own: bool  # Another row for the student has the content.
    is_in_others: bool  # Another row that is only for other students has it.
    is_adapted: bool = False  # Its row may be a later version of the former one.
    # A row asks for the note, or for a new one with the content.
    is_affected: bool = True


def _in_other_rows(identities: Identities, notes: list[_Located]) -> list[_Located]:
    """
    Returns those notes of a student whose content is in other rows now.

    If a few rows were adapted, the others are former versions of them. But if most were, they
    may be other cards, for example the same words in another language.

    A row that is only for other students may have been the one of this student before. But if
    each has rows of their own with the same questions, it never was. Then most notes have
    their content in both, and the user has corrected the rows of the others.
    """
    notes = _with_other_topics(identities, notes)
    # If another note with the same content still belongs to its row, there were several rows
    # with it, and the user has removed one, or changed it. They may also have added clozes.
    in_place = {
        *chain(*(identities.of_notes_for(n.content) for n in notes if n.is_in_place))
    }
    staying, gone = [], []
    for note in notes:
        identity = identities.of(note.content)
        if identity in in_place:
            staying.append(note)
        elif any(identity) and (note.is_in_own or note.is_in_others):
            gone.append(note)
    if sum(note.is_adapted for note in gone) <= len(staying):
        gone = [note for note in gone if not note.is_adapted]
    own = [note for note in gone if note.is_in_own]
    of_others = [note for note in gone if not note.is_in_own]
    in_both = sum(note.is_in_others for note in staying)
    return own + of_others if in_both < len(of_others) else own


def _with_other_topics(identities: Identities, notes: list[_Located]) -> list[_Located]:
    """Marks the notes as those of their rows if only the topics of these are others now."""
    rows = ((i, note.content, note.row) for i, note in enumerate(notes) if note.row)
    renamed = with_other_topics(identities, rows)
    return [
        note._replace(is_in_place=True) if i in renamed else note
        for i, note in enumerate(notes)
    ]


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
    new = {student: _Wanted(theirs) for student, theirs in wanted_by_student.items()}
    # Rows that are not synchronized do not count here. The user may have kept the old ones
    # there, and corrected the answers in the others.
    groups = [*map(_group, wanted_by_student.values())]
    for student, theirs in notes_by_student.items():
        rows_now = new.setdefault(student, _Wanted([]))
        present = [note for note in theirs if rows_now.row_of(note)]
        # One row may have had several IDs since the user has numbered them again.
        others = (note.content for note in theirs if not rows_now.row_of(note))
        groups += [_group(present), ((c.front + c.back, c) for c in others)]
    identities = Identities(groups, map(_group, notes_by_student.values()))
    locate = partial(
        _located,
        identities,
        _all_rows(identities, rows),
        _rows_in_use(identities, chain(*wanted_by_student.values())),
    )
    moved: list[_Located] = []
    for student, theirs in notes_by_student.items():
        found = [locate(new[student], note) for note in theirs]
        moved += _in_other_rows(identities, found)
    is_affected = any(note.is_affected for note in moved)
    are_several = _are_several(identities.of(note.content) for note in moved)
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
    content, row = note.content, wanted.row_of(note)
    found = rows.with_content_of(note)
    if any(note.row_id in r.ids for r in found):
        # Its row is still there. So another one with another name of the topic is none of its
        # copies, unless its answer tells that it is.
        found = [r for r in found if identities.has_question_of(content, r.content)]
    elsewhere = [r for r in found if r.ids != {note.row_id}]
    own = [r for r in elsewhere if r.student == note.student]
    new = in_use.own_with_content_of(note)

    def is_copied_to(found: list[_Found]) -> bool:
        return any(
            content.is_same_card(r.content) or identities.certainty(content, r.content)
            for r in found
        )

    # The answer of the note may be in another row for the student. Then its own row is not a
    # later version, even if it is about the same.
    certainty = identities.certainty(content, row) if row else 0
    has_moved = any(identities.certainty(content, r.content) > certainty for r in new)
    is_reworded = row is not None and identities.is_reworded(content, row)
    if row is None:
        # It is not synchronized any more, or is gone.
        ids = chain(*(r.ids for r in rows.own_with_content_of(note)))
        is_in_place = note.row_id in ids and not is_copied_to(new)
    elif has_moved:
        is_in_place = False
    elif is_reworded:
        is_in_place = not is_copied_to(elsewhere)
    else:
        is_in_place = (
            identities.is_of(content, row)
            or identities.is_only_one_about(content, row)
            or (identities.has_question_of(content, row) and not is_copied_to(own))
        )
    return _Located(
        content,
        row,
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
    pairs = [*notes]
    before = _by_student(note for note, _ in pairs)
    identities = Identities([*groups.values(), *map(_group, before.values())])
    located: dict[str, list[_Located]] = defaultdict(list)
    for note, present in pairs:
        found = _beside_its_row(identities, rows[note.row_id], note, present)
        located[note.student].append(found)
    beside = [
        note
        for theirs in located.values()
        for note in _in_other_rows(identities, theirs)
    ]
    are_several = _are_several(identities.of(note.content) for note in beside)
    return len(beside) if are_several else 0


def _beside_its_row(
    identities: Identities, rows: Iterable[SheetRow], note: Entry, present: Row
) -> _Located:
    """
    Finds the content of a note in the rows with its ID.

    Args:
        rows: All rows with this ID.
        present: The one of them that is synchronized.
    """
    content = note.content
    identity = identities.of(content)
    [row] = (row.content for row in rows if row.row is present)
    found = [
        (student, other.content)
        for other in rows
        if other.row is not present
        and identity in identities.of_notes_for(other.content)
        for student in other.students
        if _may_be_of(identities, student, other.content, note)
    ]
    if row.question == content.question and row.answer == content.answer:
        # The other ones have to tell more than that (see ``_located``).
        found = [
            (student, other)
            for student, other in found
            if identities.has_question_of(content, other)
        ]
    own = [other for student, other in found if student == note.student]
    has_former_answer = row.answer == content.answer or all(
        other.answer != content.answer for other in own
    )
    is_same_card = identities.is_of(content, row) or identities.is_only_one_about(
        content, row
    )
    return _Located(
        content,
        row,
        is_in_place=is_same_card and has_former_answer,
        is_in_own=bool(own),
        is_in_others=len(found) > len(own),
        is_adapted=is_same_card or identities.is_reworded(content, row),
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


def of_other_rows[T: Hashable](
    identities: Identities, notes: Iterable[tuple[T, Content, Content]]
) -> set[T]:
    """
    Returns those notes whose rows were gone, and that have the IDs of other rows now. A new
    row often gets the number of a deleted one.

    If a row is back, the user may have corrected its answer. If several rows have the same
    question, or if the concept may only be a number, most of the notes with the same question,
    or about the same, must have the answers of their rows.

    Args:
        notes: The notes of one student whose rows were gone: something to tell them apart, what
            they have, and what the rows with their IDs have now.
    """
    others: set[T] = set()
    corrected: dict[Identity, set[T]] = defaultdict(set)
    are_back: Counter[Identity] = Counter()
    entries = [*notes]
    renamed = with_other_topics(identities, entries, at_least=FEW_NOTES)
    for key, note, row in entries:
        question = (note.question,)
        if identities.is_of(note, row):
            are_back[question] += 1
            are_back[note.subjects] += bool(identities.certainty(note, row))
        elif identities.has_question_of(note, row):
            corrected[question].add(key)
            if identities.is_only_one_about(note, row):
                corrected[note.subjects].add(key)
            others.add(key)
        elif key not in renamed:
            others.add(key)
    for group, keys in corrected.items():
        if are_back[group] >= len(keys):
            others -= keys
    return others


def _are_several(identities: Iterable[Identity]) -> bool:
    """Checks whether notes come from more than a few rows. One may lead to several notes."""
    return len({*identities}) >= FEW_NOTES


def _group(entries: Iterable[Entry]) -> Group:
    return ((entry.row_id, entry.content) for entry in entries)


def _by_student(entries: Iterable[Entry]) -> dict[str, list[Entry]]:
    found: dict[str, list[Entry]] = defaultdict(list)
    for entry in entries:
        found[entry.student].append(entry)
    return found
