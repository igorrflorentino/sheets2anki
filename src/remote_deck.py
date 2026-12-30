"""Turns the TSV export of a spreadsheet into a ``RemoteDeck``.

Nothing here touches Anki's collection, so all of it can run on a worker thread.
"""

import csv
import io
import re
from collections import defaultdict
from collections.abc import Iterable
from collections.abc import Mapping
from typing import Any

from . import templates_and_definitions as cols
from .cloze import clean_cloze_formatting
from .naming import BASIC
from .naming import REVERSE
from .naming import REVERSE_SUFFIX
from .naming import folded
from .naming import key_prefix
from .naming import nfc
from .naming import note_key
from .naming import split_key
from .sheet_url import RemoteDeckError
from .sheet_url import download_tsv_data
from .templates_and_definitions import DEFAULT_STUDENT

# Google Sheets writes TRUE in the language of the spreadsheet.
_SYNC_TRUE_VALUES = frozenset(
    {"true", "1", "yes", "sim", "verdadeiro", "verdadero", "vrai", "vero", "wahr"}
)
# Whether notes come from a spreadsheet is decided by the questions of most of them. That
# takes at least this many.
FEW_NOTES = 3
# Characters Anki removes from fields. They have to go here too, or the field would look
# changed in every sync.
_CONTROL_CHARACTERS = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")

Row = dict[str, Any]


class NotADeckError(RemoteDeckError):
    """The tab was downloaded, but it does not contain a deck."""


# =============================================================================
# ROW HELPERS
# =============================================================================


def row_id(row: Row) -> str:
    """Returns the ID column of a row."""
    return str(row.get(cols.identifier, "")).strip()


def is_marked_for_sync(row: Row) -> bool:
    """Checks the SYNC column of a row."""
    return str(row.get(cols.is_sync, "")).strip().lower() in _SYNC_TRUE_VALUES


def has_reverse(row: Row) -> bool:
    """Checks whether a row also asks for a reverse note."""
    return bool(row.get(cols.reverse, "").strip())


def comparable(question: str) -> str:
    """Returns a question without what a sync may have changed in it."""
    return "".join(nfc(clean_cloze_formatting(question)).split())


def is_almost_none(count: int, total: int) -> bool:
    """
    Checks whether almost none of some questions is left: fewer than a tenth, or a single one.
    Each tab of a spreadsheet may begin with the same example.
    """
    return 10 * count < total or (count == 1 and total > FEW_NOTES)


def _is_in_row(rows: Mapping[str, set[str]], key: str, question: str) -> bool:
    """
    Checks whether a row has the question of the note with this key.

    Args:
        rows: The questions of the rows, by row id.
    """
    row_ids = (key, *(parts.row_id for parts in split_key(key, rows)))
    return any(question in rows.get(candidate, ()) for candidate in row_ids)


class _Students:
    """Tells which students have a question."""

    def __init__(self, questions: Iterable[tuple[str, str]]) -> None:
        """
        Args:
            questions: Each student with one of their questions (see ``RemoteDeck.identity``).
        """
        self._prefixes: dict[str, set[str]] = {}
        for student, question in questions:
            self._prefixes.setdefault(question, set()).add(key_prefix(student))

    def include(self, key: str, question: str) -> bool:
        """Checks whether the student has the question whose note has this ID."""
        return folded(key).startswith((*self._prefixes.get(question, ()),))


def row_students(row: Row) -> list[str]:
    """
    Returns the students of a row, each once, in order.

    A row with an empty STUDENTS column belongs to ``DEFAULT_STUDENT``.
    """
    names = (s.strip() for s in row.get(cols.students, "").split(","))
    return list(dict.fromkeys(s for s in names if s)) or [DEFAULT_STUDENT]


# =============================================================================
# REMOTE DECK
# =============================================================================


class RemoteDeck:
    """Rows of a spreadsheet, with the metrics shown in dialogs and reports."""

    def __init__(self, name: str = "", url: str = "") -> None:
        self.name = name
        self.url = url
        self.notes: list[Row] = []
        self.headers: list[str] = []

        self.total_table_lines = 0
        self.valid_note_lines = 0  # rows with an ID
        self.invalid_note_lines = 0  # rows with content but no ID
        self.ignored_ghost_rows = 0  # rows without any content
        self.sync_marked_lines = 0
        self.potential_student_notes = 0
        self.potential_missing_students_notes = 0
        self.unique_students: set[str] = set()
        self.notes_per_student: dict[str, int] = {}
        self.duplicate_ids: list[str] = []
        self._questions: dict[str, set[str]] = {}  # by row id
        self._first_ids: dict[str, str] = {}  # by question
        self._repeated: set[str] = set()  # questions of rows with different ids

    @property
    def total_potential_anki_notes(self) -> int:
        """Notes of the rows marked for sync, if every student were enabled."""
        return self.potential_student_notes + self.potential_missing_students_notes

    def add_note(self, row: Row) -> None:
        """Adds a row and updates the metrics."""
        if not row:
            return
        self.total_table_lines += 1

        if not row_id(row):
            # Checkbox columns are often filled down past the last row, so a SYNC value
            # alone does not make a row.
            if any(v and v.strip() for k, v in row.items() if k != cols.is_sync):
                self.invalid_note_lines += 1
                self.notes.append(row)
            else:
                self.ignored_ghost_rows += 1
            return

        self.notes.append(row)
        self.valid_note_lines += 1
        self._register(row_id(row), row.get(cols.question, ""))
        if is_marked_for_sync(row):
            self.sync_marked_lines += 1
            self._count_students(row)

    def _register(self, note_id: str, question: str) -> None:
        if note_id in self._questions and note_id not in self.duplicate_ids:
            self.duplicate_ids = sorted([*self.duplicate_ids, note_id])
        question = comparable(question)
        self._questions.setdefault(note_id, set()).add(question)
        if self._first_ids.setdefault(question, note_id) != note_id:
            self._repeated.add(question)

    def _count_students(self, row: Row) -> None:
        per_student = 2 if has_reverse(row) else 1
        for student in row_students(row):
            self.notes_per_student[student] = (
                self.notes_per_student.get(student, 0) + per_student
            )
            if student == DEFAULT_STUDENT:
                self.potential_missing_students_notes += per_student
            else:
                self.potential_student_notes += per_student
                self.unique_students.add(student)

    def content(self) -> list[list[str]]:
        """
        Returns what the notes are made of, row by row. Two links with the same content lead to
        the same tab.

        Columns that the add-on does not use do not count. They may have the time or random
        numbers in them, which are others in each download.
        """
        columns = cols.ALL_AVAILABLE_COLUMNS
        return [[row.get(name, "") for name in columns] for row in self.notes]

    def identity(self, question: str, answer: str) -> str:
        """
        Returns what tells a question from the others in this spreadsheet. If several rows
        have the same one, for example "Definition?" for each concept, the answer does.
        """
        question = comparable(question)
        if question not in self._repeated:
            return question
        return f"{question}\n{comparable(answer)}".rstrip("\n")

    def identities(self) -> dict[str, set[str]]:
        """Returns the ``identity`` of the questions in all rows with an ID, by row id."""
        if not self._repeated:
            return self._questions
        found = defaultdict(set)
        for row in filter(row_id, self.notes):
            texts = row.get(cols.question, ""), row.get(cols.answer, "")
            found[row_id(row)].add(self.identity(*texts))
        return dict(found)

    def is_source_of(self, notes: Iterable[tuple[str, ...]]) -> bool:
        """
        Checks whether notes come from this spreadsheet, given their ID and QUESTION.

        Another spreadsheet with the same title may have the same row ids, so the
        questions have to match too. Half of them are enough, because rows may have been
        edited or deleted since. A note and its reverse note have the same question, which
        counts once. Those the user made by hand do not count.
        """
        matches = self._matches(notes).values()
        return 0 < len(matches) <= 2 * sum(matches)

    def is_unrelated_to(
        self, notes: Iterable[tuple[str, ...]], is_right_tab: bool
    ) -> bool:
        """
        Checks whether notes come from something else, given their ID and QUESTION. This is
        not the opposite of ``is_source_of``: the user may have corrected most questions
        since then, but not almost all of them, unless there are only a few.

        Args:
            is_right_tab: The link names the tab. If it does not, another one may be the
                first one now. Then a few questions are enough.
        """
        left, questions = self._left(notes)
        enough = 10 if is_right_tab else FEW_NOTES
        return len(questions) >= enough and is_almost_none(len(left), len(questions))

    def has_other_rows_than(self, notes: Iterable[tuple[str, ...]]) -> bool:
        """
        Checks whether the rows of some notes were replaced, given their ID and QUESTION:
        almost no question is left, and there are other rows.
        """
        left, questions = self._left(notes)
        return is_almost_none(len(left), len(questions)) and (
            len(left) < len(self._questions)
        )

    def has_other_questions(self, notes: Iterable[tuple[str, ...]]) -> bool:
        """
        Checks whether notes come from another tab, given their ID and QUESTION: almost no
        question is in this one, and fewer than half have another ID now. That is what the user
        would have done by numbering the rows again.
        """
        left, questions = self._left(notes)
        return is_almost_none(len(left), len(questions)) and (
            2 * len(questions & self.questions) < len(questions)
        )

    def is_rather_source_of(
        self, others: Iterable[tuple[str, ...]], notes: Iterable[tuple[str, ...]]
    ) -> bool:
        """
        Checks whether other notes come from this spreadsheet rather than these ones, given
        the ID and QUESTION of both: fewer than half of the questions of these are left,
        whatever ID they have now, or there are none, and the others are those of more rows.
        """
        notes = [*notes]
        _, questions = self._left(notes)
        is_left = questions and 2 * len(questions & self.questions) >= len(questions)
        return not is_left and self.known(others) > self.known(notes)

    def known(self, notes: Iterable[tuple[str, ...]]) -> int:
        """Counts the questions of these notes that are still in a row with the same ID."""
        return sum(self._matches(notes).values())

    def renumbered(
        self,
        in_rows: Iterable[tuple[str, str, str]],
        others: Iterable[tuple[str, str, str]],
        wanted: Iterable[tuple[str, str, str]],
    ) -> int:
        """
        Counts the notes, given their ID, QUESTION and ANSWER, whose question only has another
        ID now. That is what is left if the user has numbered the rows again.

        Args:
            in_rows: The notes that a row asks for. They get the question it has now.
            others: Those that no row asks for. They may stay as they are, for example because
                their rows are not marked for synchronization any more.
            wanted: Each student with a question that they get a note of now, and its answer.

        Returns:
            0 if there are only one or two such questions, or if these notes stay, or are
            deleted, and their students do not get new ones for them. Then the user may only
            have deleted rows whose questions another student has, too, or a draft.
        """
        replaced = [(key, self.identity(*texts)) for key, *texts in in_rows]
        notes = replaced + [(key, self.identity(*texts)) for key, *texts in others]
        moved = self._with_other_ids({*notes})
        if len({question for _, question in moved}) < FEW_NOTES:
            return 0
        students = _Students((who, self.identity(*texts)) for who, *texts in wanted)
        is_affected = not moved.isdisjoint(replaced) or any(
            students.include(*note) for note in moved
        )
        return sum(note in moved for note in notes) if is_affected else 0

    def beside_their_rows(self, notes: Iterable[tuple[str, str, str]]) -> int:
        """
        Counts the notes that a row with another question asks for, given their ID, QUESTION
        and ANSWER, although their own one is still in the spreadsheet, with the same ID.
        Perhaps its row is not marked for synchronization any more, or is for another student
        now, and the user has numbered those of the next unit of a course from 1 again.

        Returns:
            0 if there are only one or two such questions.
        """
        if not self.duplicate_ids:
            return 0
        rows = self.identities()
        questions = [
            question
            for key, *texts in notes
            if _is_in_row(rows, key, question := self.identity(*texts))
        ]
        return len(questions) if len({*questions}) >= FEW_NOTES else 0

    def _with_other_ids(self, notes: set[tuple[str, str]]) -> set[tuple[str, str]]:
        """
        Returns those of the notes whose question only has another ID now.

        If another note of the student still has the ID of the question, there were several
        rows with this one, and the user has removed one, or changed it.
        """
        rows = self.identities()
        gone = {note for note in notes if not _is_in_row(rows, *note)}
        present = {question for questions in rows.values() for question in questions}
        questions = {question for _, question in gone} & (present - {""})
        still_there = _Students(
            (parts.student, question)
            for key, question in notes - gone
            if question in questions
            for parts in split_key(key, rows)
        )
        return {
            note
            for note in gone
            if note[1] in questions and not still_there.include(*note)
        }

    @property
    def questions(self) -> set[str]:
        """All questions in rows with an ID, as ``comparable`` returns them."""
        return {question for texts in self._questions.values() for question in texts}

    def _left(self, notes: Iterable[tuple[str, ...]]) -> tuple[set[str], set[str]]:
        """
        Returns which questions of these notes are still in a row with the same ID, and all.
        """
        matches = self._matches(notes)
        left = {question for (_, question), is_left in matches.items() if is_left}
        return left, {question for _, question in matches}

    def _matches(self, notes: Iterable[tuple[str, ...]]) -> dict[tuple[str, str], bool]:
        """Checks for each distinct question of these notes whether a row has it."""
        distinct = {
            (key.removesuffix(REVERSE_SUFFIX), comparable(question)): key
            for key, question in notes
            if self.may_be_key(key)
        }
        return {
            (row_key, question): _is_in_row(self._questions, key, question)
            for (row_key, question), key in distinct.items()
        }

    def similarity(self, notes: Iterable[tuple[str, ...]]) -> float:
        """
        Tells how well notes fit this spreadsheet, given their ID and QUESTION. That tells
        its own notes from those of a copy of it, which come from both.

        Returns:
            From 0, if none fits, to 1, if each row has one per student, and no other is
            left.
        """
        expected = {
            (note_key(student, row_id(row), kind), comparable(row[cols.question]))
            for row in self.notes
            if row_id(row)
            for student in row_students(row)
            for kind in ((BASIC, REVERSE) if has_reverse(row) else (BASIC,))
        }
        present = {(key, comparable(question)) for key, question in notes}
        return len(expected & present) / max(1, len(expected | present))

    def may_be_key(self, note_id: str) -> bool:
        """
        Checks whether the add-on may have given a note this ID. The user may have made
        others by hand, with a note type of the add-on.
        """
        # Very old versions used the row id alone.
        return "_" in note_id or note_id in self._questions

    def get_statistics(self) -> dict[str, Any]:
        """Returns the metrics as a dictionary."""
        return {
            "total_table_lines": self.total_table_lines,
            "valid_note_lines": self.valid_note_lines,
            "invalid_note_lines": self.invalid_note_lines,
            "ignored_ghost_rows": self.ignored_ghost_rows,
            "sync_marked_lines": self.sync_marked_lines,
            "total_potential_anki_notes": self.total_potential_anki_notes,
            "potential_student_notes": self.potential_student_notes,
            "potential_missing_students_notes": self.potential_missing_students_notes,
            "unique_students_count": len(self.unique_students),
            "notes_per_student": self.notes_per_student.copy(),
        }


def getRemoteDeck(
    url: str, timeout: int = 30, attempts: int = 1, gid: str | None = None
) -> RemoteDeck:
    """
    Downloads and parses a spreadsheet.

    Raises:
        RemoteDeckError: With a message meant for the user.
    """
    data = download_tsv_data(url, timeout=timeout, attempts=attempts, gid=gid)
    return build_remote_deck_from_tsv(parse_tsv_data(data), url)


# =============================================================================
# PARSING
# =============================================================================


def _parse_quoted(text: str, width: int) -> list[list[str]] | None:
    """
    Reads TSV whose cells are quoted when they contain a tab or a line break.

    Returns:
        None unless every row turns out as wide as the header, that is, unless the text
        really is written that way.
    """
    try:
        rows = list(csv.reader(io.StringIO(text), delimiter="\t", strict=True))
    except csv.Error:
        return None
    return rows if all(len(row) == width for row in rows) else None


def parse_tsv_data(tsv_data: str) -> dict[str, Any]:
    """
    Splits a TSV export into headers and rows.

    Google Sheets does not quote TSV cells, so a quotation mark is ordinary text. Always
    reading it as quoting made a cell like ``"unfinished`` swallow all rows after it,
    whose notes were then deleted. Quoting is only considered when the plain rows do not
    fit the header.

    Returns:
        ``{"headers": [...], "rows": [[...], ...]}``

    Raises:
        NotADeckError: No data, or a required column is missing.
    """
    # The same Unicode form Anki stores, so accented text compares equal after a sync.
    text = nfc(tsv_data).removeprefix("\ufeff")
    # Only line breaks are trimmed around the text: a leading tab is an empty header.
    text = _CONTROL_CHARACTERS.sub("", text).strip("\n")
    if not text.strip():
        raise NotADeckError("The spreadsheet is empty.")

    rows = [line.split("\t") for line in text.split("\n")]
    width = len(rows[0])
    if any(len(row) != width for row in rows):
        rows = _parse_quoted(text, width) or rows
    headers = [header.strip() for header in rows[0]]

    missing = [h for h in cols.REQUIRED_HEADERS if h not in headers]
    if missing:
        raise NotADeckError(
            f"Mandatory headers missing: {missing}. The first row of the sheet must "
            f"contain the column names."
        )
    return {"headers": headers, "rows": rows[1:]}


def build_remote_deck_from_tsv(parsed_data: dict[str, Any], url: str) -> RemoteDeck:
    """Builds a ``RemoteDeck`` from the output of ``parse_tsv_data``."""
    headers = parsed_data["headers"]
    deck = RemoteDeck(url=url)
    deck.headers = headers
    for cells in parsed_data["rows"]:
        padded = [*cells, *[""] * (len(headers) - len(cells))]
        row: Row = {h: c.strip() for h, c in zip(headers, padded, strict=False) if h}
        if row_id(row) and is_marked_for_sync(row):
            row["tags"] = create_tags_from_fields(row)
        deck.add_note(row)
    return deck


# =============================================================================
# TAGS
# =============================================================================


def clean_tag_text(text: str) -> str:
    """Makes text usable as one tag level (Anki tags ignore case, so lowercase)."""
    cleaned = re.sub(r"[ :;]", "_", text.strip())
    return re.sub(r"[^\w\-\[\]]", "", cleaned).lower()


def _split_tags(text: str) -> list[str]:
    """Splits by commas, or by semicolons if there are no commas."""
    return text.split("," if "," in text else ";")


def create_tags_from_fields(row: Row) -> list[str]:
    """
    Creates the hierarchical tags of a row, all below ``sheets2anki``.

    Topic, subtopic, concept and importance always produce a tag, with a
    ``[missing_...]`` placeholder when the column is empty.
    """

    def level(column: str, default: str) -> str:
        return clean_tag_text(row.get(column, "")) or clean_tag_text(default)

    topic = level(cols.hierarchy_2, cols.DEFAULT_TOPIC)
    subtopic = level(cols.hierarchy_3, cols.DEFAULT_SUBTOPIC)
    concept = level(cols.hierarchy_4, cols.DEFAULT_CONCEPT)
    importance = level(cols.hierarchy_1, cols.DEFAULT_IMPORTANCE)

    branches = [
        f"{cols.TAG_TOPICS}::{topic}::{subtopic}::{concept}",
        f"{cols.TAG_CONCEPTS}::{concept}",
        f"{cols.TAG_IMPORTANCE}::{importance}",
    ]
    lists = (
        (cols.TAG_EXAM_BOARDS, row.get(cols.tags_1, "").split(",")),
        (cols.TAG_YEARS, [row.get(cols.tags_2, "")]),
        (cols.TAG_CAREERS, row.get(cols.tags_3, "").split(",")),
        (cols.TAG_ADDITIONAL, _split_tags(row.get(cols.tags_4, ""))),
    )
    for branch, values in lists:
        cleaned = (clean_tag_text(value) for value in values)
        branches.extend(f"{branch}::{value}" for value in cleaned if value)

    tags = [cols.TAG_ROOT, *(f"{cols.TAG_ROOT}::{branch}" for branch in branches)]
    return list(dict.fromkeys(tags))
