"""Recognizes the rows of a spreadsheet by what is in them.

The ID tells which row a note belongs to. But the user may have numbered the rows again, or
given their IDs to other rows. Then the reviews of a note would go on with another question.

Usually, the question is enough to recognize a row. But many rows may have the same one, for
example "Definition?" for each concept. Then these tell them apart:

- An answer that no other card has. Then nothing else matters. The topic may be a number, such
  as "Lesson 3", which changes together with the IDs. A question with clozes contains its
  answer.
- If several cards share the answer ("True or false?"), the other texts on the back, if each
  of these rows has different ones.
- Or else what a card is about, then all other texts, and at last the clozes: each row may hide
  another part of one sentence.

But any of these may be another one now: the user has corrected the answer, or has filled in a
column on the back. So all rows are compared that have one of them in common with a note
(``_Places``). The one with its ID is its own, unless another one certainly is.

If there is a fixed set of questions for each concept, a student may have only one of these rows
at a time. Then the question seems to be enough. But rows with another concept are other cards,
unless their answers tell that it only has another name now.

Each student only has the rows with their name. The others may have rows of their own with the
same questions, and even with the same IDs. So these only tell something if this student has
none like them any more.
"""

from collections import Counter
from collections import defaultdict
from collections.abc import Callable
from collections.abc import Collection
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

# REVERSE is no text. It tells how many notes a row has. SANITY CHECK tells what the user thinks
# of a row, not which one it is. Versions up to 3.1.0 ignored this column of the template, so
# many notes do not have its text yet.
_NO_OTHER_TEXTS = (
    cols.identifier,
    cols.question,
    cols.answer,
    cols.reverse,
    cols.sanity_check,
)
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

# So many answers are hardly the same by chance, even if there are only a few of them.
_NO_COINCIDENCE = 8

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
    def has_named_subject(self) -> bool:
        """Something like "Lesson 3" is another one if the user inserts a lesson."""
        return not any(map(str.isdigit, self.subject)) and self.subject != ""

    @property
    def topic(self) -> str:
        """The most general one that is there."""
        return next(filter(None, reversed(self.subjects)), "")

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

    def is_extended_by(self, row: "Content") -> bool:
        """
        Checks whether a row still has all texts of a note. The user may have filled in others,
        for example a column that was empty before, or have added clozes.
        """
        texts = (
            (content.question, content.clozes, content.answer, *content.others)
            for content in (self, row)
        )
        return all(old in ("", new) for old, new in zip(*texts, strict=True))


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
        self._have_telling_backs = True  # see ``compare_backs``
        # Those that several cards have. No answer at all does not tell anything, either.
        self._common_answers = {""}
        of_rows, of_notes = ([[*group] for group in groups] for groups in (rows, notes))
        for group in of_rows:
            answers = ((content.answer, row) for row, content in group)
            clozes = ((content.clozes, row) for row, content in group)
            self._common_answers |= _of_several(chain(answers, clozes))
        self._common_questions: set[str] = set()
        for group in of_rows:
            self._common_questions |= _of_several((c.question, row) for row, c in group)
        for group in of_notes:
            # Two with the same question and answer may be of one row that has got another ID
            # since, and perhaps another topic. More are of several rows.
            contents = [content for _, content in group]
            self._common_answers |= _of_several(
                (c.answer, c.question) for c in contents
            )
            self._common_answers |= _of_several(
                ((c.answer, c.front) for c in contents), at_least=FEW_NOTES
            )
            self._common_questions |= _of_several(
                (c.question, c.answer) for c in contents
            )
            self._common_questions |= _of_several(
                ((c.question, c.subjects) for c in contents), at_least=FEW_NOTES
            )
        for group in of_rows + of_notes:
            self._repeated |= _repeated(group)
            fronts = ((content.front, row) for row, content in group)
            self._repeated_fronts |= _of_several(fronts)

    def of(self, content: Content) -> Identity:
        """Returns what tells the row of a note from all others in its group."""
        return self.all_of(content)[0]

    def all_of(self, content: Content) -> list[Identity]:
        """
        Returns all that tells the row of a note from the others, the best first. If no answer
        does, two rows are the same one if they have any of these in common: the user may have
        changed the texts on the back, or the concept is only a number.
        """
        question = (content.question,)
        if question not in self._repeated:
            return [question]
        for answer in (content.answer, content.clozes):
            if self._is_telling(answer):
                return [(*question, answer)]
        identity: Identity = ()
        for part in _PARTS:
            identity += part(content)
            if identity not in self._repeated:
                break
        if self.has_own_back(content):
            return [question + content.back, identity]
        return [identity]

    def of_notes_for(self, row: Content) -> set[Identity]:
        """
        Returns what the notes of a row may have. The question of a basic or a reverse note has
        no clozes.
        """
        found = {*self.all_of(row)}
        return found | {*self.all_of(row.without_clozes)} if row.clozes else found

    def _is_telling(self, answer: str) -> bool:
        """Checks whether an answer, or a question with clozes, only belongs to one card."""
        return not is_yes_or_no(answer) and answer not in self._common_answers

    def has_own_back(self, content: Content) -> bool:
        """
        Checks whether the texts next to the answer tell a card from those with the same
        question. If no other one has it, nothing tells whether these are the same everywhere.
        """
        question = (content.question,)
        return (
            self._have_telling_backs
            and question in self._repeated
            and any(content.back)
            and question + content.back not in self._repeated
        )

    def compare_backs(self, pairs: Iterable[tuple[Content, Content]]) -> None:
        """
        Finds out whether the texts next to the answers only tell the positions of the rows,
        for example "Card 3". Then other cards have the ones of some notes now.

        Args:
            pairs: What the notes have, and what the rows with their IDs have now.
        """
        same = [
            note.is_another_card(row)
            for note, row in pairs
            if note.back == row.back and self.has_own_back(note)
        ]
        self._have_telling_backs = 10 * sum(same) <= len(same)

    def is_common_question(self, content: Content) -> bool:
        return content.question in self._common_questions

    def is_about_another(self, note: Content, row: Content) -> bool:
        """
        Checks whether a row asks the question of a note about something else. If no other row
        has this question, the topic only has another name.
        """
        return self.is_common_question(note) and note.is_about_something_else(row)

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
            self.has_own_back(note)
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
        question. If only one of them asks it about this concept, or has this text on the back,
        the user may have corrected the answer. But if both answers tell which card it is, it
        is another one: the concept, or the text, may only be a number.
        """
        certainty = self.certainty(note, row)
        is_only_one = certainty > 0 or self.is_only_one_about(note, row)
        have_other_answers = certainty < 2 and all(
            map(self._is_telling, (note.answer, row.answer))
        )
        return self.has_question_of(note, row) and (
            (is_only_one and not have_other_answers)
            or not self.of_notes_for(row).isdisjoint(self.all_of(note))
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
        if (
            _are_almost_all(same, others)
            and len({*same}) > 1
            and (at_least == 1 or _are_no_coincidence(same))
        ):
            return {key for key, _, _ in others}
    return set()


def _are_no_coincidence(texts: list[Identity]) -> bool:
    """
    Checks whether several answers, perhaps with the texts next to them, tell that these are
    the same rows as before. A few that are only "yes" or "no" may be the same by chance.
    """
    answers = {answer for answer, *_ in texts if not is_yes_or_no(answer)}
    backs = {tuple(back) for _, *back in texts}
    return len(answers) > 1 or len(backs) > 1 or len(texts) >= _NO_COINCIDENCE


def is_yes_or_no(answer: str) -> bool:
    return answer.casefold().strip(".!") in _YES_OR_NO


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


def _of_several[T: Hashable](
    texts: Iterable[tuple[T, Hashable]], at_least: int = 2
) -> set[T]:
    """Returns the texts that several rows or cards have, given which one has each of them."""
    counts = Counter(text for text, _ in {*texts})
    return {text for text, count in counts.items() if count >= at_least}


# =============================================================================
# NOTES WHOSE CONTENT IS IN OTHER ROWS NOW
# =============================================================================


class _Found(NamedTuple):
    """Rows of a student with the question of a note. All are about the same, with one back."""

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
                    key = (student, content.answer, content.subjects, content.back)
                    new = _Found(student, content, set())
                    found.setdefault(key, new).ids.add(row_id_)

    def with_content_of(self, note: Entry) -> list[_Found]:
        """Returns the rows that may be the one of a note, whatever their IDs are."""
        found: dict[Hashable, _Found] = {}
        for identity in self._identities.all_of(note.content):
            found |= self._found.get(identity, {})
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

    def rows_without(self, notes: Iterable[Entry]) -> list[Content]:
        """Returns what the rows have that lead to none of these notes, but to new ones."""
        keys = {(note.row_id, note.is_reverse) for note in notes}
        return [row for key, row in self._contents.items() if key not in keys]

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
    is_in_own: bool  # Another row for the student has the content.
    is_in_others: bool  # Another row that is only for other students has it.
    is_in_place: bool = False  # The note still belongs to its row.
    is_adapted: bool = False  # Its row may be a later version of the former one.
    is_asked_for: bool = True  # The row with its ID leads to the note.
    is_repeated: bool = False  # Another row leads to one with the content.
    copy: Content | None = None  # Another row that leads to one has its answer.


def _in_other_rows(
    identities: Identities, notes: list[_Located], new_rows: Iterable[Content] = ()
) -> list[_Located]:
    """
    Returns those notes of a student whose content is in other rows now.

    If a few rows were adapted, the others are former versions of them. But if most were, they
    may be other cards, for example the same words in another language.

    A row that is only for other students may have been the one of this student before. But if
    each has rows of their own with the same questions, it never was. Then most notes have
    their content in both, and the user has corrected the rows of the others.

    Args:
        new_rows: Those of the student that have no note yet.
    """
    notes = _with_corrected_texts(_with_other_topics(identities, notes))
    notes = _with_renamed_copies(identities, notes, [*new_rows])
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
    """
    Marks the notes as those of their rows if only the topics of these are others now. But if
    the former rows still exist, a few answers like "yes" may only be the same by chance.
    """
    rows = [(i, note.content, note.row) for i, note in enumerate(notes) if note.row]
    renamed = with_other_topics(identities, rows)
    doubtful = {i for i in renamed if notes[i].is_in_own or notes[i].is_in_others}
    if doubtful:
        doubtful -= with_other_topics(identities, rows, FEW_NOTES)
    return [
        (
            note._replace(is_in_place=i not in doubtful, is_adapted=i in doubtful)
            if i in renamed
            else note
        )
        for i, note in enumerate(notes)
    ]


def _with_corrected_texts(notes: list[_Located]) -> list[_Located]:
    """
    Marks the notes as those of their rows if the user has only corrected the texts next to the
    answers for this student, or the question that several rows have. Then almost all of these
    rows still have the answers of their notes. That proves nothing if all rows with the same
    question had the same one ("see below"), or if most had a question of their own: the words
    may be those of another language now.
    """
    adapted = [note for note in notes if note.is_adapted and not note.is_in_place]
    same = [
        note.content
        for note in adapted
        if note.row and note.content.is_same_card(note.row)
    ]
    cards = {(content.question, content.answer) for content in same}
    count = Counter(question for question, _ in cards)
    several: list[Identity] = [
        (content.answer,) for content in same if count[content.question] > 1
    ]
    if (
        _are_almost_all(same, adapted)
        and 2 * len(several) > len(same)
        and _are_no_coincidence(several)
    ):
        return [
            note._replace(is_in_place=True) if note.is_adapted else note
            for note in notes
        ]
    return notes


def _with_renamed_copies(
    identities: Identities, notes: list[_Located], new_rows: list[Content]
) -> list[_Located]:
    """
    The user may have made copies of some rows for a student, with a topic of their own. These
    are copies if almost all rows of a topic have one (see ``_are_copied``).
    """
    unused: dict[str, list[_Located]] = defaultdict(list)
    for note in notes:
        if not note.row:
            unused[note.content.topic].append(note)
    copied = {
        topic
        for topic, group in unused.items()
        if _are_copied(identities, group, new_rows)
    }
    return [
        (
            note._replace(is_in_place=False, is_in_own=True, is_repeated=True)
            if not note.row and note.content.topic in copied
            else note
        )
        for note in notes
    ]


def _are_copied(
    identities: Identities, notes: list[_Located], new_rows: list[Content]
) -> bool:
    """
    Checks whether the rows of a topic have copies with another one. If the questions are the
    same everywhere, a few rows of the next unit of a course may also have the same answers.
    Then almost all new rows with the other topic must be copies.
    """
    copies = [(note.content, note.copy) for note in notes if note.copy]
    topics = {copy.topic for _, copy in copies}
    new = [row for row in new_rows if row.topic in topics]
    # An answer like "yes" does not tell which row is the copy. But there must be as many.
    unclear = Counter(
        (note.content.question, note.content.answer) for note in notes if not note.copy
    )
    unclear &= Counter((row.question, row.answer) for row in new) - Counter(
        (copy.question, copy.answer) for _, copy in copies
    )
    found = [*copies, *unclear.elements()]
    if len(found) < FEW_NOTES or not _are_almost_all(found, notes):
        return False
    own = [note for note, _ in copies if not identities.is_common_question(note)]
    return (
        len(own) >= FEW_NOTES
        or len(copies) >= _NO_COINCIDENCE
        or _are_almost_all(found, new)
    )


def _are_almost_all(some: Collection[object], all_: Collection[object]) -> bool:
    return 10 * (len(all_) - len(some)) < len(all_)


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
        their students get no new ones for them, or only one or two for many. Then the user may
        only have deleted rows whose questions another student has, too, or a draft.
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
        others = [note.content for note in theirs if not rows_now.row_of(note)]
        groups += [_group(present), ((c.front + c.back, c) for c in others)]
    identities = Identities(groups, map(_group, notes_by_student.values()))
    with_rows = (
        (note.content, new[student].row_of(note))
        for student, theirs in notes_by_student.items()
        for note in theirs
    )
    identities.compare_backs((note, row) for note, row in with_rows if row)
    all_rows = _all_rows(identities, rows)
    in_use = _rows_in_use(identities, chain(*wanted_by_student.values()))
    moved: list[_Located] = []
    for student, theirs in notes_by_student.items():
        places = _Places(identities, all_rows, in_use, new[student], theirs)
        located = [*map(places.locate, theirs)]
        new_rows = new[student].rows_without(theirs)
        moved += _in_other_rows(identities, located, new_rows)

    def are_several(notes: Iterable[_Located]) -> bool:
        return _are_several(identities.of(note.content) for note in notes)

    # A note only gets another content if a row asks for it. The others stay, and the next unit
    # of a course may repeat one or two of them.
    repeated = [note for note in moved if note.is_repeated]
    is_affected = (
        any(note.is_asked_for for note in moved)
        or are_several(repeated)
        or 2 * len(repeated) >= len(moved)
    )
    return len(moved) if is_affected and are_several(moved) else 0


class _Places:
    """Finds out where the content of the notes of a student is now."""

    def __init__(
        self,
        identities: Identities,
        rows: _Rows,
        in_use: _Rows,
        wanted: _Wanted,
        notes: Iterable[Entry],
    ) -> None:
        """
        Args:
            rows: All rows of the spreadsheet.
            in_use: Those that are synchronized.
            wanted: What the student gets notes of now.
            notes: All notes of the student.
        """
        self._identities = identities
        self._rows = rows
        self._in_use = in_use
        self._wanted = wanted
        with_rows = ((note, wanted.row_of(note)) for note in notes)
        # The IDs of rows that certainly still are those of their notes
        self._taken = {
            note.row_id
            for note, row in with_rows
            if row and identities.certainty(note.content, row)
        }

    def locate(self, note: Entry) -> _Located:
        identities, content = self._identities, note.content
        row = self._wanted.row_of(note)
        all_found = self._rows.with_content_of(note)
        all_new = self._in_use.own_with_content_of(note)
        counts = _what_counts(identities, note, row, all_found)
        found, new = ([*filter(counts, rows)] for rows in (all_found, all_new))
        elsewhere = [rows for rows in found if self._have_other_ids(note, rows)]
        own = [rows for rows in elsewhere if rows.student == note.student]
        located = _Located(
            content,
            row,
            is_in_own=bool(own),
            is_in_others=len(elsewhere) > len(own),
            is_asked_for=self._wanted.asks_for(note),
            is_repeated=bool(new),
        )
        if row and identities.is_reworded(content, row):
            is_in_place = not _have_copy(identities, content, elsewhere)
            return located._replace(is_in_place=is_in_place, is_adapted=True)
        if row:
            new = [rows for rows in new if note.row_id not in rows.ids]
            of_others = [
                rows
                for rows in elsewhere
                if rows.student != note.student
                and _is_proof(identities, content, rows.content)
            ]
            belongs = partial(_is_in_place, identities, note, row, in_use=new)
            is_in_place = belongs(own + of_others)
            # The user may have adapted the row for this student, and have kept the former
            # one for the others.
            is_adapted = belongs(own) and any(
                content.is_same_card(rows.content) for rows in of_others
            )
            return located._replace(is_in_place=is_in_place, is_adapted=is_adapted)
        # The row is not synchronized any more, or is gone. Its topic may have another name now.
        with_its_id = [rows for rows in found if note.row_id in rows.ids]
        is_there = any(rows.student == note.student for rows in with_its_id)
        now = (content, *(rows.content for rows in with_its_id))
        copies = (rows.content for rows in all_new)
        return located._replace(
            is_in_place=is_there
            and not any(_have_copy(identities, c, new) for c in now),
            copy=next((c for c in copies if identities.certainty(content, c)), None),
        )

    def _have_other_ids(self, note: Entry, rows: _Found) -> bool:
        """
        Checks whether the content of a note is in rows with other IDs. If these certainly
        belong to other notes of the student, this one must have been in them, too.
        """
        if rows.student != note.student:
            # If one has its ID, the user has only given it to the other student.
            return note.row_id not in rows.ids
        return rows.ids != {note.row_id} and (
            not rows.ids <= self._taken
            or self._identities.certainty(note.content, rows.content) > 0
        )


def _what_counts(
    identities: Identities, note: Entry, row: Content | None, found: list[_Found]
) -> Callable[[_Found], bool]:
    """
    Tells which rows with the question and the answer of a note may be its own.

    If its row still exists, the ones about something else are other cards, which only have
    the same answer. But if there is none like it any more, the topic may have another name,
    or is only a number. If a row that is not synchronized any more still has its answer, only
    the topic of this one has.

    Args:
        row: What the row with its ID has now, if it leads to a note. Then one for another
            student with the same ID is another row: each may number their own from 1.
        found: Rows with the question of the note, perhaps for other students.
    """
    content = note.content
    own = [rows for rows in found if rows.student == note.student]
    its_rows = [rows for rows in (own if row else found) if note.row_id in rows.ids]
    names = [content, *(rows.content for rows in its_rows)]

    def is_about_the_same(rows: _Found) -> bool:
        return not all(now.is_about_something_else(rows.content) for now in names)

    if (its_rows and not row) or any(
        content.is_same_card(rows.content) and content.back == rows.content.back
        for rows in own
    ):
        return is_about_the_same
    if its_rows:
        return lambda rows: identities.has_question_of(content, rows.content)
    return lambda _: True


def _is_in_place(
    identities: Identities,
    note: Entry,
    row: Content,
    elsewhere: list[_Found],
    in_use: list[_Found],
) -> bool:
    """
    Checks whether a note belongs to the row that has its ID now.

    Args:
        elsewhere: Rows with other IDs that may be its own.
        in_use: Those that are synchronized for the same student.
    """
    content = note.content
    if content.is_extended_by(row) and not any(
        content.is_extended_by(rows.content) for rows in in_use
    ):
        return True
    certainty = identities.certainty(content, row)
    # If a former version of its own row is still there, only those in use tell more. But if
    # another student has it, the concept may only be a number, and the user may have inserted
    # a lesson for one of both.
    is_there = any(
        content.is_same_card(rows.content)
        and (rows.student == note.student or content.has_named_subject)
        for rows in elsewhere
    )
    better = in_use if is_there else in_use + elsewhere
    if any(identities.certainty(content, rows.content) > certainty for rows in better):
        # Another one has its answer. The concept, or what is on the back, may only be a
        # number, or tell the position of the row.
        return False
    return (
        certainty > 0
        or identities.is_of(content, row)
        or identities.is_only_one_about(content, row)
        or (
            identities.has_question_of(content, row)
            and not _have_copy(identities, content, elsewhere)
        )
    )


def _is_proof(identities: Identities, note: Content, row: Content) -> bool:
    """
    Checks whether the row of another student tells where the content of a note is now. If
    many rows have the question, it does not matter whose they are. But if each student only
    has one, the user may have corrected the one of this student.
    """
    return identities.is_common_question(note) or note.is_about_something_else(row)


def _have_copy(identities: Identities, note: Content, found: list[_Found]) -> bool:
    """Checks whether one of several rows also has the answer of a note."""
    return any(
        note.is_same_card(rows.content) or identities.certainty(note, rows.content)
        for rows in found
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
    ways = identities.all_of(content)
    [row] = (row.content for row in rows if row.row is present)
    found = [
        (student, other.content)
        for other in rows
        if other.row is not present
        and not identities.of_notes_for(other.content).isdisjoint(ways)
        for student in other.students
        if _may_be_of(identities, student, other.content, note)
    ]
    if row.question == content.question and row.answer == content.answer:
        # The other ones have to tell more than that (see ``_what_counts``).
        found = [
            (student, other)
            for student, other in found
            if identities.has_question_of(content, other)
        ]
    own = [other for student, other in found if student == note.student]
    has_former_answer = row.answer == content.answer or all(
        other.answer != content.answer for other in own
    )
    is_same_card = (
        identities.certainty(content, row) > 0
        or identities.is_of(content, row)
        or identities.is_only_one_about(content, row)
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
            {
                found.student
                for found in found_rows.with_content_of(note)
                if found.student == note.student
                or not note.content.is_about_something_else(found.content)
            }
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

    If a row is back, the user may have corrected its answer, or have given its topic another
    name. If several rows have the same question, or if the concept may only be a number, most
    of the notes with the same question, or about the same, must be as their rows are.

    Args:
        notes: The notes of one student whose rows were gone: something to tell them apart, what
            they have, and what the rows with their IDs have now.
    """
    others: set[T] = set()
    corrected: dict[Identity, set[T]] = defaultdict(set)
    are_back: Counter[Identity] = Counter()
    entries = [*notes]
    renamed = with_other_topics(identities, entries, at_least=FEW_NOTES)
    renamed |= _with_other_concepts(identities, entries)
    for key, note, row in entries:
        question = (note.question,)
        if identities.is_of(note, row) and not _is_doubtful(identities, note, row):
            are_back[question] += 1
            are_back[note.subjects] += identities.certainty(note, row) > 1
            continue
        if key not in renamed:
            others.add(key)
        if identities.has_question_of(note, row):
            corrected[question].add(key)
            if identities.is_only_one_about(note, row):
                corrected[note.subjects].add(key)
    for group, keys in corrected.items():
        if are_back[group] >= len(keys):
            others -= keys
    # An answer like "yes" does not tell anything. But if the other notes about the same are
    # other cards now, this one is, too.
    changed = {
        note.subjects
        for key, note, row in entries
        if key in others and identities.is_only_one_about(note, row)
    }
    return others | {
        key
        for key, note, row in entries
        if note.subjects in changed
        and note.answer != row.answer
        and is_yes_or_no(note.answer)
    }


def _is_doubtful(identities: Identities, note: Content, row: Content) -> bool:
    """
    Checks whether a row that seems to be the one of a note that the user kept is about
    something else, or has another answer. Then only the other notes tell whether it is.
    """
    have_other_answers = (
        note.answer != row.answer
        and identities.certainty(note, row) < 2
        and not all(map(is_yes_or_no, (note.answer, row.answer)))
    )
    return identities.is_common_question(note) and (
        have_other_answers or note.is_about_something_else(row)
    )


def _with_other_concepts[T: Hashable](
    identities: Identities, notes: Iterable[tuple[T, Content, Content]]
) -> set[T]:
    """
    Returns those notes with a question about each concept whose rows only have other names
    of these now. The next concepts may have a few of the same answers. But several different
    ones are hardly all in the same places.
    """
    others = [
        (key, note, row)
        for key, note, row in notes
        if note.question == row.question and identities.is_about_another(note, row)
    ]
    same = [note for _, note, row in others if note.answer == row.answer]
    subjects = {note.subjects for note in same}
    answers = {note.answer for note in same if not is_yes_or_no(note.answer)}
    are_different = (
        min(len(subjects), len(answers)) >= FEW_NOTES or len(answers) >= _NO_COINCIDENCE
    )
    if are_different and _are_almost_all(same, others):
        return {key for key, _, _ in others}
    return set()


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
