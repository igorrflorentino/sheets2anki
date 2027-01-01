"""Notes that the user kept when their rows were gone."""

import pytest

from src import config_manager
from src import templates_and_definitions as cols
from src.note_type_marks import Marks
from tests.conftest import FULL
from tests.conftest import HEADERS
from tests.conftest import counts
from tests.conftest import without_marks
from tests.test_backup_import import NoteType
from tests.test_note_sync import deck_names

pytestmark = pytest.mark.integration

YES_NO = ("yes", "no")


class TestKeptNotes:
    """The rows of three notes are gone, but the user refused to delete them."""

    ROWS = tuple([str(i), f"q {i}", "a", "true", "Ana"] for i in range(11, 21))

    @pytest.fixture
    def deck(self, connect, students):
        """Its link names the tab. So it is the right one, also if all rows are others."""
        students("Ana", "Bia")
        return connect(gid="0")

    @pytest.fixture
    def kept(self, deck):
        deck.sync(*[[str(i), f"old {i}", "a", "true", "Ana"] for i in (1, 2, 3)])
        notes = deck.notes()
        stats = deck.sync(*self.ROWS)
        assert counts(stats) == {"created": 10}
        assert cols.KEPT_TAG in stats.warnings[0]
        return notes

    @staticmethod
    def tagged(col):
        ids = sorted(col.find_notes(f"tag:{cols.KEPT_TAG}"))
        return [col.get_note(note_id)["ID"] for note_id in ids]

    def test_they_have_a_tag(self, col, deck, kept):
        assert self.tagged(col) == ["Ana_1", "Ana_2", "Ana_3"]
        col.db.execute("update notes set mod = 1")

        assert "They were kept" in deck.sync(*self.ROWS).warnings[0]

        # To refuse it once more changes nothing, so there is nothing to synchronize.
        assert col.db.list("select distinct mod from notes") == [1]

    @pytest.mark.parametrize("is_moved", [False, True])
    def test_a_new_row_gets_the_number_of_one(self, col, deck, kept, is_moved):
        if is_moved:
            cards = [card_id for note in kept.values() for card_id in note.card_ids()]
            col.set_deck(cards, col.decks.id("Last year"))
        rows = (*self.ROWS, ["2", "new", "b", "true", "Ana"])

        # Regression: the note got the text of the new row, although the question before
        # the deletion had promised that it stays.
        stats = deck.sync(*rows)

        assert counts(stats) == {"created": 1, "unchanged": 10}
        note = col.get_note(kept["Ana_2"].id)
        assert (note["QUESTION"], note["ANSWER"]) == ("old 2", "a")
        # Regression: nobody said that the one in the deck of the user stays behind.
        warnings = ["another question, answer or concept: Ana_2."]
        warnings += [] if is_moved else ["no longer contain"]
        assert len(stats.warnings) == len(warnings)
        assert all(map(str.__contains__, stats.warnings, warnings))
        # From then on, there is nothing to say about it.
        stats = deck.sync(*rows[:-1], ["2", "corrected", "b", "true", "Ana"])
        assert counts(stats) == {"unchanged": 10, "updated": 1}
        assert len(stats.warnings) == len(warnings[1:])
        assert self.tagged(col) == ["Ana_1", "Ana_2", "Ana_3"]

    def test_the_note_type_of_one_is_gone(self, col, deck, kept):
        """In a damaged collection. Anki itself cannot read this note."""
        note_id = kept["Ana_1"].id
        col.db.execute("update notes set mid = 1 where id = ?", note_id)
        rows = (*self.ROWS, ["1", "old 1", "a", "true", "Ana"])

        # Regression: no spreadsheet could be synchronized any more.
        stats = deck.sync(*rows)

        assert counts(stats) == {"created": 1, "unchanged": 10}
        assert "no longer contains 2 of 12" in stats.warnings[0]
        assert col.db.scalar("select mid from notes where id = ?", note_id) == 1

    @pytest.mark.parametrize("is_moved", [False, True])
    def test_a_new_row_next_to_theirs(self, col, deck, kept, is_moved):
        """Their rows are back, but not marked for synchronization, and new ones have the IDs."""
        if is_moved:
            cards = [card_id for note in kept.values() for card_id in note.card_ids()]
            col.set_deck(cards, col.decks.id("Last year"))
        old = [[str(i), f"old {i}", "a", "false", "Ana"] for i in (1, 2, 3)]
        new = [[str(i), f"new {i}", "a", "true", "Ana"] for i in (1, 2, 3)]

        # Regression: they got the new questions, and lost their tag.
        stats = deck.sync(*self.ROWS, *old, *new)

        assert counts(stats) == {"created": 3, "unchanged": 10, "errors": 1}
        questions = {col.get_note(note.id)["QUESTION"] for note in kept.values()}
        assert questions == {"old 1", "old 2", "old 3"}
        assert self.tagged(col) == ["Ana_1", "Ana_2", "Ana_3"]
        # Once theirs are marked again, they go on.
        for row in old:
            row[3] = "true"
        stats = deck.sync(*self.ROWS, *old)
        if is_moved:
            assert "questions of 3 notes in other decks" in stats.warnings[0]
        else:
            assert counts(stats) == {"unchanged": 13} and not self.tagged(col)

    def test_a_new_row_with_the_same_question(self, col, deck):
        """Many rows have it, so the answer tells which one a note belongs to."""
        rows = [[str(i), "Definition?", f"a{i}", "true", "Ana"] for i in range(1, 9)]
        deck.sync(*rows, *self.ROWS)
        kept = deck.notes()["Ana_2"].id
        col.tags.bulk_add([kept], cols.KEPT_TAG)
        rows[1][2] = "another concept"

        # Regression: the note that the user wanted to keep got the other answer.
        stats = deck.sync(*rows, *self.ROWS)

        assert counts(stats) == {"created": 1, "unchanged": 17}
        assert "another question, answer or concept: Ana_2." in stats.warnings[0]
        assert col.get_note(kept)["ANSWER"] == "a2"
        rows[1][2] = "a2"
        assert deck.sync(*rows, *self.ROWS).unchanged == 18

    def test_only_theirs_had_the_same_question(self, col, deck):
        """The new row is the only one that has it now."""
        rows = [[str(i), "Definition?", f"a{i}", "true", "Ana"] for i in (1, 2, 3)]
        deck.sync(*rows)
        kept = deck.notes()
        deck.sync(*self.ROWS)

        # Regression: one of them got the other answer.
        stats = deck.sync(
            *self.ROWS, ["2", "Definition?", "another concept", "true", "Ana"]
        )

        assert counts(stats) == {"created": 1, "unchanged": 10}
        assert "another question, answer or concept: Ana_2." in stats.warnings[0]
        assert col.get_note(kept["Ana_2"].id)["ANSWER"] == "a2"

    def test_some_rows_have_other_questions(self, col, deck):
        """The others are back as they were, but tell nothing about these."""
        rows = [[str(i), "Definition?", f"a{i}", "true", "Ana"] for i in range(1, 10)]
        deck.sync(*rows)
        deck.sync(*self.ROWS)
        assert len(self.tagged(col)) == 9
        for row in rows[:2]:
            row[1:3] = ["new", "b"]

        stats = deck.sync(*self.ROWS, *rows)

        assert counts(stats) == {"created": 2, "unchanged": 17}
        assert "another question, answer or concept: Ana_1, Ana_2." in stats.warnings[0]
        assert self.tagged(col) == ["Ana_1", "Ana_2"]

    @pytest.mark.parametrize("is_moved", [False, True])
    @pytest.mark.parametrize(("corrected", "new"), [(1, 0), (6, 0), (7, 7)])
    def test_rows_with_the_same_question_are_back(
        self, col, deck, is_moved, corrected, new
    ):
        """They were gone by mistake. Since then, the user has corrected some answers."""
        rows = [[str(i), "Definition?", f"a{i}", "true", "Ana"] for i in range(1, 13)]
        rest = [[str(i), f"q {i}", "a", "true", "Ana"] for i in range(20, 30)]
        deck.sync(*rows, *rest)
        notes = deck.notes()
        if is_moved:
            cards = [notes[f"Ana_{row[0]}"].cards()[0].id for row in rows]
            col.set_deck(cards, col.decks.id("Mine"))
        deck.sync(*rest)
        assert len(self.tagged(col)) == 12
        for row in rows[:corrected]:
            row[2] = "better"

        # Regression: each row with another answer got a new note, without the reviews.
        stats = deck.sync(*rows, *rest)

        # If most are others, they may be the rows of another unit.
        updates = {"created": new} if new else {"updated": corrected}
        assert counts(stats) == updates | {"unchanged": 22 - corrected}
        assert len(self.tagged(col)) == new
        assert (
            "another question, answer or concept" in "".join(stats.warnings)
        ) == bool(new)

    @staticmethod
    def statements(numbers, question="Definition?", answer="It is {}", topic=""):
        """Makes rows with TOPIC and CONCEPT. They all have the same question."""
        return [
            [str(i), question, answer.format(i), "true", "Ana", topic, f"concept {i}"]
            for i in numbers
        ]

    @staticmethod
    def keep(col, notes, is_moved):
        """The user has moved them to a deck of their own, or has refused to delete them."""
        if is_moved:
            cards = [card_id for note in notes for card_id in note.card_ids()]
            col.set_deck(cards, col.decks.id("Mine"))
        else:
            col.tags.bulk_add([note.id for note in notes], cols.KEPT_TAG)

    @pytest.mark.parametrize("is_moved", [False, True])
    @pytest.mark.parametrize("back", [1, 4])
    def test_a_new_row_about_another_concept(self, col, deck, is_moved, back):
        """It has the ID of a deleted one, and the same question as those that are back."""
        headers = (*HEADERS, "TOPIC", "CONCEPT")
        rest = self.statements(range(20, 30), "Example {}?")
        rows = self.statements(range(1, back + 2))
        deck.sync(*rows, *rest, headers=headers)
        notes = deck.notes()
        key = f"Ana_{back + 1}"
        self.keep(col, [notes[f"Ana_{row[0]}"] for row in rows], is_moved)
        deck.sync(*rest, headers=headers)
        rows[-1][2], rows[-1][-1] = "It is new", "another concept"

        # Regression: because the others had their answers, it was taken for a corrected one.
        # So the reviews of the kept note went on with another concept.
        stats = deck.sync(*rows, *rest, headers=headers)

        assert counts(stats) == {"created": 1, "unchanged": 10 + back}
        assert f"another question, answer or concept: {key}." in stats.warnings[0]
        note = col.get_note(notes[key].id)
        assert (note["ANSWER"], note["CONCEPT"]) == (
            f"It is {back + 1}",
            f"concept {back + 1}",
        )
        assert self.tagged(col) == [key]

    @pytest.mark.parametrize("is_moved", [False, True])
    @pytest.mark.parametrize(("back", "goes_on"), [(0, False), (3, True)])
    def test_the_same_answer_for_another_concept(
        self, col, deck, is_moved, back, goes_on
    ):
        """The treatment of two diseases may be the same."""
        headers = (*HEADERS, "TOPIC", "CONCEPT")
        rest = self.statements(range(20, 30), "Example {}?")
        rows = self.statements(range(1, 5), "Treatment?")
        deck.sync(*rows, *rest, headers=headers)
        notes = deck.notes()
        self.keep(col, [notes[f"Ana_{row[0]}"] for row in rows], is_moved)
        deck.sync(*rest, headers=headers)
        rows[0][-1] = "another concept"

        # Regression: the reviews of the kept note went on with the other concept, although
        # none of the others was there to tell that it only has another name.
        stats = deck.sync(*rows[: back + 1], *rest, headers=headers)

        assert (stats.created, stats.updated) == ((0, 1) if goes_on else (1, 0))
        concept = col.get_note(notes["Ana_1"].id)["CONCEPT"]
        assert concept == ("another concept" if goes_on else "concept 1")

    @pytest.mark.parametrize("info", ["", "Slides of lesson {}"])
    @pytest.mark.parametrize("is_moved", [False, True])
    @pytest.mark.parametrize(("others", "new"), [(4, 4), (3, 3), (2, 0)])
    def test_a_new_lesson_with_the_number_of_a_deleted_one(
        self, col, deck, others, new, is_moved, info
    ):
        """All have the same questions, and their concept is only a number."""
        headers = (*HEADERS, "CONCEPT", "COMPLEMENTARY INFO")

        def lesson(number, name):
            return [
                [str(4 * number + i), f"{part}?", f"{part} of {name}", "true", "Ana"]
                + [f"Lesson {number}", info.format(number)]
                for i, part in enumerate(("Idea", "Formula", "Mistake", "Example"))
            ]

        first, third = lesson(1, "optics"), lesson(3, "heat")
        rows = first + lesson(2, "waves") + third
        deck.sync(*rows, headers=headers)
        theirs = [deck.notes()[f"Ana_{i}"] for i in range(8, 12)]
        self.keep(col, theirs, is_moved)
        deck.sync(*first, *third, headers=headers)
        assert len(self.tagged(col)) == 4

        rows[4 : 4 + others] = lesson(2, "sound")[:others]

        # Regression: the reviews of the kept notes went on with the answers of the new one.
        stats = deck.sync(*rows, headers=headers)

        # If the others are back, the user may have corrected some answers.
        assert (stats.created, stats.updated) == (new, others - new)
        assert len(self.tagged(col)) == new
        answers = [col.get_note(note.id)["ANSWER"] for note in theirs[:others]]
        now = theirs[:others] if new else rows[4 : 4 + others]
        assert answers == [row["ANSWER"] if new else row[2] for row in now]

    @pytest.mark.parametrize("count", [1, 2])
    def test_another_statement(self, col, deck, count):
        """Only one of these few rows is true. That does not tell which one it is."""
        headers = (*HEADERS, "CONCEPT")
        rows = [
            [
                str(i),
                "True or false?",
                "true" if i == 1 else "false",
                "true",
                "Ana",
                text,
            ]
            for i, text in enumerate(("Statement A", "Statement B")[:count], 1)
        ]
        rest = [[*row, ""] for row in self.ROWS]
        deck.sync(*rows, *rest, headers=headers)
        kept = deck.notes()["Ana_1"].id
        col.tags.bulk_add([kept], cols.KEPT_TAG)
        deck.sync(*rows[1:], *rest, headers=headers)
        rows[0][-1] = "Statement C"

        # Regression: the reviews of the kept note went on with the other statement.
        stats = deck.sync(*rows, *rest, headers=headers)

        assert stats.created == 1 and stats.updated == 0
        assert "another question, answer or concept: Ana_1." in stats.warnings[0]
        assert col.get_note(kept)["CONCEPT"] == "Statement A"

    @pytest.mark.parametrize("has_other_ids", [False, True])
    @pytest.mark.parametrize("kind", ["answers", "yes or no", "clozes"])
    def test_another_name_of_the_topic(self, col, deck, study, kind, has_other_ids):
        """The rows were gone by mistake, and the user has renamed their topic, too."""
        headers = (*HEADERS, "TOPIC")
        question, *answers = {
            "answers": ("question {}", *(f"answer {i}" for i in range(12))),
            "yes or no": ("Is {} true?", "yes", "no"),
            "clozes": ("Part {} {{{{c1::hides}}}} this", ""),
        }[kind]

        def rows(topic, first=0):
            return [
                [str(i + first), question.format(i), answers[i % len(answers)]]
                + ["true", "Ana", topic]
                for i in range(12)
            ]

        rest = [[str(i), f"q {i}", "a", "true", "Ana", ""] for i in range(20, 32)]
        deck.sync(*rows("Heart"), *rest, headers=headers)
        for note in deck.notes().values():
            study(note)
        deck.sync(*rest, headers=headers)
        assert len(self.tagged(col)) == 12

        stats = deck.sync(*rows("Cor", 100 * has_other_ids), *rest, headers=headers)

        # Regression: the rows got new notes without the reviews, or, with other IDs, nobody
        # told that there already are notes with these questions.
        if has_other_ids:
            assert counts(stats) == {"created": 12, "unchanged": 12}
            assert "12 note(s) that you kept" in stats.warnings[0]
            asked = []
            stats = deck.sync(
                *rows("Cor"),
                *rest,
                headers=headers,
                confirm_replacement=lambda *args: asked.append(args) or True,
                confirm_deletion=lambda *_: True,
            )
            # The new notes have the content of these rows, too.
            assert len(asked) == (kind == "yes or no")
        assert stats.updated == stats.unchanged == 12 and stats.created == 0
        assert not stats.warnings and not self.tagged(col)
        assert all(note.cards()[0].reps for note in deck.notes().values())

    @pytest.mark.parametrize("has_other_ids", [False, True])
    @pytest.mark.parametrize(
        ("answers", "count", "is_enough"),
        [("xy", 2, True), (YES_NO, 2, False), (YES_NO, 7, False), (YES_NO, 8, True)],
        ids=lambda value: value[0] if isinstance(value, tuple) else None,
    )
    def test_few_rows_of_another_topic(
        self, col, deck, study, answers, count, is_enough, has_other_ids
    ):
        """
        Two different answers tell that only its name is another one. But a few like "yes" do
        not, also if they are shared.
        """
        headers = (*HEADERS, "TOPIC")
        rest = [[*row, ""] for row in self.ROWS]
        rows = [
            [
                str(i),
                f"Is {i} true?",
                answers[i % len(answers)],
                "true",
                "Ana, Bia",
                "Heart",
            ]
            for i in range(1, count + 1)
        ]
        deck.sync(*rows, *rest, headers=headers)
        for note in deck.notes().values():
            study(note)
        col.tags.bulk_add([note.id for note in deck.notes().values()], cols.KEPT_TAG)
        deck.sync(*rest, headers=headers)
        assert len(self.tagged(col)) == 2 * count
        for row in rows:
            row[0], row[5] = f"new {row[0]}" if has_other_ids else row[0], "Cor"

        stats = deck.sync(*rows, *rest, headers=headers)

        # Regression: with three answers like "yes", the reviews went on with the next topic.
        go_on = is_enough and not has_other_ids
        assert (stats.created, stats.updated)[go_on] == 2 * count
        assert (stats.created, stats.updated)[not go_on] == 0
        is_told = f"{2 * count} note(s) that you kept" in "".join(stats.warnings)
        assert is_told == (is_enough and has_other_ids)

    @pytest.mark.parametrize("change", ["topic", "answers"])
    def test_what_the_user_has_added_since(self, col, deck, change):
        """Only the concept tells these rows apart, because few have other answers."""
        headers = (*HEADERS, "TOPIC", "CONCEPT")
        rest = self.statements(range(20, 30), "Example {}?")
        rows = self.statements(range(1, 11), "True or false?", "true")
        deck.sync(*rows, *rest, headers=headers)
        deck.sync(*rest, headers=headers)
        assert len(self.tagged(col)) == 10
        for row in rows:
            row[2] = "false" if change == "answers" else row[2]
            row[5] = "Exam" if change == "topic" else row[5]

        # Regression: with another topic, or if most answers were corrected, all rows got
        # new notes, and the user was told that these questions are others.
        stats = deck.sync(*rows, *rest, headers=headers)

        assert counts(stats) == {"updated": 10, "unchanged": 10}
        assert not stats.warnings and not self.tagged(col)

    def test_their_note_type_has_another_title(self, col, deck, kept):
        """
        The settings and the marks do not know it. So only the questions tell whose it is, but
        those of the kept notes are in no row any more. One of the others was corrected.
        """
        deck.sync(*self.ROWS[:3])
        assert len(self.tagged(col)) == 10
        before = {key: note.id for key, note in deck.notes().items()}
        [note_type] = map(col.models.get, {note.mid for note in deck.notes().values()})
        note_type["name"] = note_type["name"].replace("Biology", "Last year")
        col.models.update_dict(note_type)
        without_marks(col)
        deck.as_in_303(note_types={})

        rows = [*self.ROWS[:2], ["13", "corrected", "a", "true", "Ana"]]

        assert counts(deck.sync(*rows)) == {"updated": 3}

        assert {key: note.id for key, note in deck.notes().items()} == before
        assert counts(deck.sync(*rows)) == {"unchanged": 3}

    def test_two_spreadsheets_have_their_note_type(self, deck, kept, connect):
        """Version 3.0.3 may have registered it for both. But they are in this deck."""
        connect("SHEET2", "Chemistry")
        note_types = deck.info["note_types"]
        config_manager.update_deck_info("SHEET2", note_types=note_types)

        stats = deck.sync(*self.ROWS, ["2", "new", "b", "true", "Ana"])

        assert counts(stats) == {"created": 1, "unchanged": 10}
        assert "another question, answer or concept: Ana_2." in stats.warnings[0]

    @pytest.mark.parametrize("other", ["Bia", "ANA"])
    @pytest.mark.parametrize("is_first", [True, False])
    def test_their_rows_are_back_with_other_ids(
        self, deck, students, kept, study, is_first, other
    ):
        """
        The ID tells which note belongs to a row. But if its question and answer are the same
        as those of a kept one, the user should know that it could go on.
        """
        students("Ana", other)
        if not is_first:
            config_manager.update_deck_sync_status(deck.url)
        study(kept["Ana_1"])
        rows = [
            ["101", "old 1", "a", "true", "Ana"],
            ["102", "old 2", "a", "true", "Ana"],  # The old one has no reviews.
            ["103", "old 3", "a", "true", "Ana"],
            ["104", "old 1", "another answer", "true", "Ana"],
        ]
        study(kept["Ana_3"])
        rows[2][4] = other  # The old one is of Ana.

        stats = deck.sync(*self.ROWS, *rows)

        assert counts(stats) == {"created": 4, "unchanged": 10}
        assert len(stats.warnings) == 2
        assert "1 note(s) that you kept (Ana_1) are in the" in stats.warnings[0]
        # Saying it once is enough.
        config_manager.update_deck_sync_status(deck.url)
        [warning] = deck.sync(*self.ROWS, *rows).warnings
        assert "They were kept" in warning

    @pytest.mark.parametrize(
        ("concept", "is_told"), [("heart", True), ("", True), ("Virus", False)]
    )
    def test_a_row_with_another_id(self, col, deck, kept, study, concept, is_told):
        """It may ask the same as a kept one, and have the same answer, but be another card."""
        study(kept["Ana_1"])
        note = col.get_note(kept["Ana_1"].id)
        note["CONCEPT"] = "Heart"
        col.update_note(note)

        stats = deck.sync(
            *([*row, ""] for row in self.ROWS),
            ["101", "old 1", "a", "true", "Ana", concept],
            headers=(*HEADERS, "CONCEPT"),
        )

        assert counts(stats) == {"created": 1, "unchanged": 10}
        assert ("that you kept (Ana_1) are in the" in stats.warnings[0]) == is_told

    @pytest.mark.parametrize(
        ("answer", "example", "concept", "is_told"),
        [
            ("der", "example 3", "concept 3", True),
            ("der", "better", "concept 3", True),
            ("der", "better", "another one", False),
            ("It is {}", "better", "concept 3", True),
            ("It is {}", "better", "another one", False),
        ],
    )
    def test_the_same_question_with_another_id(
        self, col, deck, study, answer, example, concept, is_told
    ):
        """Many rows have it. So the other texts have to tell whether it is the same row."""
        headers = (*HEADERS, "TOPIC", "CONCEPT", "EXAMPLE 1")
        rest = [[*row, "", "", ""] for row in self.ROWS]
        rows = self.statements(range(1, 10), "Gender?", answer)
        rows = [[*row, f"example {row[0]}"] for row in rows]
        deck.sync(*rows, *rest, headers=headers)
        notes = deck.notes()
        study(notes["Ana_3"])
        col.tags.bulk_add([notes[f"Ana_{row[0]}"].id for row in rows], cols.KEPT_TAG)
        deck.sync(*rest, headers=headers)
        assert len(self.tagged(col)) == 9
        row = ["101", *rows[2][1:-2], concept, example]

        # Regression: the user was told to give the row the ID of this one, although it is
        # about something else.
        stats = deck.sync(row, *rest, headers=headers)

        assert counts(stats) == {"created": 1, "unchanged": 10}
        assert ("that you kept (Ana_3) are in the" in stats.warnings[0]) == is_told

    @pytest.mark.parametrize(
        ("question", "is_told"),
        [("The {{c1::heart}} beats", True), ("The heart {{c1::beats}}", False)],
    )
    def test_clozes_with_another_id(self, col, deck, study, question, is_told):
        """They tell whether the row is back, although the text below them was corrected."""
        rest = self.ROWS
        deck.sync(["1", "The {{c1::heart}} beats", "a", "true", "Ana"], *rest)
        study(deck.notes()["Ana_1"])
        col.tags.bulk_add([deck.notes()["Ana_1"].id], cols.KEPT_TAG)
        deck.sync(*rest)
        assert self.tagged(col) == ["Ana_1"]

        stats = deck.sync(["101", question, "better", "true", "Ana"], *rest)

        assert counts(stats) == {"created": 1, "unchanged": 10}
        assert ("that you kept (Ana_1) are in the" in stats.warnings[0]) == is_told

    @pytest.mark.parametrize(
        ("info", "is_told"), [("Fish have two", True), ("", False)]
    )
    def test_a_corrected_answer_with_another_id(self, col, deck, study, info, is_told):
        """Only the other texts on the back tell whether it is the same row."""
        headers = (*HEADERS, "COMPLEMENTARY INFO")
        rest = [[*row, ""] for row in self.ROWS]
        rest[0][1] = question = "Are there four chambers?"
        deck.sync(["1", question, "yes", "true", "Ana", info], *rest, headers=headers)
        study(deck.notes()["Ana_1"])
        col.tags.bulk_add([deck.notes()["Ana_1"].id], cols.KEPT_TAG)
        deck.sync(*rest, headers=headers)
        assert self.tagged(col) == ["Ana_1"]

        row = ["101", question, "no", "true", "Ana", info]
        stats = deck.sync(row, *rest, headers=headers)

        assert counts(stats) == {"created": 1, "unchanged": 10}
        assert ("that you kept (Ana_1) are in the" in stats.warnings[0]) == is_told

    def test_their_rows_are_back_twice(self, deck, kept, study):
        """The note goes on with the row that has its ID, so it is not left behind."""
        study(kept["Ana_1"])
        rows = [[row_id, "old 1", "a", "true", "Ana"] for row_id in ("1", "101")]

        stats = deck.sync(*self.ROWS, *rows)

        assert counts(stats) == {"created": 1, "unchanged": 11}
        [warning] = stats.warnings
        assert "They were kept" in warning  # The other two

    def test_one_in_the_deck_of_last_year(self, col, deck, study):
        """
        Version 3.0.3 used the same note types for this year's spreadsheet. So it is not
        certain that the note is from this one, and no row goes on with it.
        """
        rows = [[str(i), f"q {i}", "a", "true", "Ana"] for i in range(1, 6)]
        deck.sync(*rows[:4])
        note_type = deck.notes()["Ana_1"].note_type()
        for row_id, question, answer, *_ in rows:
            note = col.new_note(note_type)
            note["ID"], note["QUESTION"] = f"Ana_{row_id}", question
            note["ANSWER"] = answer
            col.add_note(note, col.decks.id("Last year"))
        study(note)
        col.tags.bulk_add([note.id], cols.KEPT_TAG)
        deck.as_in_303()

        stats = deck.sync(*rows)

        assert counts(stats) == {"created": 1, "unchanged": 4}
        [warning] = stats.warnings
        assert "1 note(s) were created, although another deck has one" in warning

    @pytest.mark.parametrize("name", ["Sheets2Anki::Biology::Difficult", "Last year"])
    def test_their_rows_are_back(self, col, deck, kept, name):
        arranged = col.decks.id(name)
        cards = [card_id for note in kept.values() for card_id in note.card_ids()]
        col.set_deck(cards, arranged)
        rows = (["1", "old 1", "a", "true", "Ana"], ["2", "old 2", "b", "true", "Ana"])

        stats = deck.sync(*self.ROWS, *rows)

        assert counts(stats) == {"unchanged": 11, "updated": 1}
        [detail] = stats.update_details
        assert detail["changes"][0] == "ANSWER: 'a' → 'b'"
        assert self.tagged(col) == ["Ana_3"]
        assert [card.did for card in kept["Ana_1"].cards()] == [arranged]

    def test_the_row_of_another_one_is_deleted(self, deck, kept):
        """On another computer, only the tag tells that the user has kept the others."""
        config_manager.update_deck_info(deck.key, deletion_declined=False)
        asked = []

        deck.sync(*self.ROWS[1:], confirm_deletion=lambda *a: asked.append(a))

        assert asked == [("Sheets2Anki::Biology", 4, 13, [])]
        assert {"Ana_1", "Ana_2", "Ana_3", "Ana_11"} < set(deck.notes())

    @pytest.fixture
    def moved(self, col, deck, study):
        """A note in a deck of the user, whose row is gone."""
        row = ["1", "old", "a", "true", "Ana"]
        deck.sync(*self.ROWS, row)
        note = deck.notes()["Ana_1"]
        study(note)
        col.set_deck(note.card_ids(), col.decks.id("Mine"))
        assert counts(deck.sync(*self.ROWS)) == {"unchanged": 10}
        return note

    def test_a_note_in_a_deck_of_the_user(self, col, deck, moved):
        """It stays without a question, but then it is like one that they kept."""
        assert self.tagged(col) == ["Ana_1"]

        # Regression: it got the text of the new row, and that row the reviews of the old
        # question.
        stats = deck.sync(*self.ROWS, ["1", "new", "b", "true", "Ana"])

        assert counts(stats) == {"created": 1, "unchanged": 10}
        assert (
            "another question, answer or concept: Ana_1. They may" in stats.warnings[0]
        )
        moved.load()
        assert (moved["QUESTION"], moved["ANSWER"]) == ("old", "a")
        assert [card.reps for card in moved.cards()] == [7]
        assert deck.notes()["Ana_1"]["QUESTION"] == "new"

    def test_its_row_is_back(self, col, deck, moved):
        stats = deck.sync(*self.ROWS, ["1", "old", "b", "true", "Ana"])

        assert counts(stats) == {"updated": 1, "unchanged": 10}
        assert not self.tagged(col)
        moved.load()
        assert moved["ANSWER"] == "b"

    def test_there_is_nothing_new_about_it(self, col, deck, moved):
        """Then there is nothing for AnkiWeb, and nothing to undo."""
        col.db.execute("update col set mod = 1")

        deck.sync(*self.ROWS)

        assert col.db.scalar("select mod from col") == 1
        assert not col.undo_status().undo

    @pytest.mark.parametrize("change", ["not marked", "not for this student"])
    def test_a_moved_note_whose_row_is_still_there(self, col, deck, change):
        rows = [[str(i), f"q {i}", "a", "true", "Ana"] for i in range(1, 6)]
        deck.sync(*rows)
        note = deck.notes()["Ana_1"]
        col.set_deck(note.card_ids(), col.decks.id("Mine"))
        other = ["false", "Ana"] if change == "not marked" else ["true", "Bia"]

        deck.sync(["1", "q 1", "a", *other], *rows[1:])

        assert not self.tagged(col)
        stats = deck.sync(["1", "corrected", "a", "true", "Ana"], *rows[1:])
        assert counts(stats)["updated"] == 1
        note.load()
        assert note["QUESTION"] == "corrected"

    @pytest.mark.parametrize("is_listed", [False, True])
    def test_one_card_in_a_deck_of_the_user(self, col, deck, students, is_listed):
        """The other one is deleted."""
        students("Ana", "Bia", auto_remove_disabled_students=True)
        clozes = ["1", "{{c1::a}} {{c2::b}}", "", "true", "Ana"]
        deck.sync(*self.ROWS, clozes)
        note = deck.notes()["Ana_1"]
        mine = note.card_ids()[1]
        col.set_deck([mine], col.decks.id("Mine"))

        rows = [[*clozes[:4], "Bia"]] if is_listed else []
        stats = deck.sync(*self.ROWS, *rows)

        assert counts(stats)["deleted"] == 1
        assert note.card_ids() == [mine]
        assert self.tagged(col) == ([] if is_listed else ["Ana_1"])

    def test_the_user_agrees_after_all(self, col, deck, kept):
        stats = deck.sync(*self.ROWS, confirm_deletion=lambda *_: True)

        assert counts(stats) == {"unchanged": 10, "deleted": 3}
        assert not self.tagged(col)


class TestKeptNotesOfAnotherTab:
    """
    The user refused to delete notes whose rows were gone from one tab. Then they connect
    another one that has these rows.
    """

    ROWS = (
        ["1", "basic", "a", "true", "Ana", "true"],
        ["2", "a {{c1::cloze}} {{c2::!}}", "a", "true", "Ana"],
        ["3", "other", "a", "true", "Ana"],
    )
    NEW_ROWS = tuple([str(i), f"new {i}", "a", "true", "Ana"] for i in range(11, 21))

    @pytest.fixture
    def kept(self, connect, students):
        """The notes, which are in the deck of the first tab, with the new ones."""
        students("Ana")
        deck = connect(gid="0")
        deck.sync(*self.ROWS, headers=FULL)
        notes = deck.notes()
        deck.sync(*self.NEW_ROWS)
        assert all(deck.notes()[key].has_tag(cols.KEPT_TAG) for key in notes)
        return notes

    @pytest.fixture
    def deck(self, kept, connect, web, remote_deck):
        """The other tab, which gets a deck of its own."""
        config_manager.disconnect_deck(web.url("SHEET1"))
        deck = connect(gid="7", content=remote_deck(*self.ROWS))
        assert deck.info["local_deck_name"] == "Sheets2Anki::Biology_2"
        return deck

    def test_they_go_on(self, col, deck, kept, study):
        """That is so for all kinds of notes, and all cards."""
        before = {key: study(note, reviews=9).id for key, note in kept.items()}
        cards = {card_id for note in kept.values() for card_id in note.card_ids()}
        assert (len(kept), len(cards)) == (4, 5)

        stats = deck.sync(*self.ROWS, headers=FULL)

        assert counts(stats) == {"updated": 4}
        assert not stats.warnings
        notes = deck.notes()
        assert {card for note in notes.values() for card in note.card_ids()} == cards
        assert {key: note.cards()[0].id for key, note in notes.items()} == before
        assert {card.reps for card in map(col.get_card, before.values())} == {9}
        assert {note.mid for note in notes.values()} == {*Marks(col).of("SHEET1#7")}
        assert not col.find_notes(f"tag:{cols.KEPT_TAG}")
        assert deck_names(col, notes["Ana_2"]) == {
            "Sheets2Anki::Biology_2::Ana::[MISSING_IMPORTANCE]::[MISSING_TOPIC]"
            "::[MISSING_SUBTOPIC]::[MISSING_CONCEPT]"
        }
        assert counts(deck.sync(*self.ROWS, headers=FULL)) == {"unchanged": 4}

    def test_in_a_filtered_deck(self, col, deck, kept):
        filtered = col.sched.get_or_create_filtered_deck(0)
        filtered.config.search_terms[0].search = "other"
        col.sched.add_or_update_filtered_deck(filtered)
        [card] = kept["Ana_3"].cards()
        assert card.odid

        deck.sync(*self.ROWS, headers=FULL)

        card.load()
        assert col.decks.name(card.did) == filtered.name
        assert col.decks.name(card.odid).startswith("Sheets2Anki::Biology_2::Ana::")

    @pytest.mark.parametrize("place", ["Sheets2Anki::Biology::Mine", "Mine"])
    def test_in_another_deck(self, col, deck, kept, place):
        """What is in a deck of the user stays there. A subdeck does not count as one."""
        cards = kept["Ana_1"].card_ids()
        col.set_deck(cards, col.decks.id(place))

        assert counts(deck.sync(*self.ROWS, headers=FULL)) == {"updated": 4}

        names = {col.decks.name(col.get_card(card_id).did) for card_id in cards}
        assert (names == {"Mine"}) == (place == "Mine")
        assert counts(deck.sync(*self.ROWS, headers=FULL)) == {"unchanged": 4}

    def test_another_question(self, col, deck, kept):
        """The row was corrected since then, or is not that of the kept note."""
        rows = [["3", "not that", "a", "true", "Ana"], *self.ROWS[:2]]

        stats = deck.sync(*rows, headers=FULL)

        assert counts(stats) == {"created": 1, "updated": 3}
        # Regression: nobody said that its reviews stay behind.
        [warning] = stats.warnings
        assert "1 note(s) in Anki have the 'ID' of a row, but another" in warning
        assert "question, answer or concept: Ana_3. They may" in warning
        note = col.get_note(kept["Ana_3"].id)
        assert (note["QUESTION"], note.mid) == ("other", kept["Ana_3"].mid)
        assert note.has_tag(cols.KEPT_TAG)
        stats = deck.sync(*rows, headers=FULL)
        assert counts(stats) == {"unchanged": 4} and not stats.warnings

    @pytest.mark.parametrize(
        ("others", "count", "is_same"),
        [((3, 4), 4, True), ((2, 3, 4), 4, False), ((1,), 1, False)],
    )
    def test_other_rows_with_the_same_numbers(
        self, connect, students, remote_deck, others, count, is_same
    ):
        """
        Most units begin with number 1. So most questions have to be the same. The notes that
        have no row in this tab do not count.
        """
        students("Ana")
        rows = [[str(i), f"q {i}", "a", "true", "Ana"] for i in range(1, 5)]
        deck = connect(gid="0")
        deck.sync(*rows)
        deck.sync(*self.NEW_ROWS)
        config_manager.disconnect_deck(deck.url)
        for i in others:
            rows[i - 1][1] = f"another {i}"
        del rows[count:]
        deck = connect(gid="7", content=remote_deck(*rows))
        assert deck.info["local_deck_name"] == "Sheets2Anki::Biology_2"

        stats = deck.sync(*rows)

        assert (stats.created, stats.updated) == (len(others), count - len(others))
        assert len(stats.warnings) == is_same

    @pytest.mark.parametrize("names", [("Card 1", "Mine"), ("Study", "Card 1")])
    @pytest.mark.parametrize("has_it", [False, True])
    def test_a_card_type_of_the_user(self, col, deck, kept, names, has_it):
        """
        They keep their cards, whether or not the note type of the other tab has one with this
        name, too. The user may also have renamed the card type of the add-on.
        """
        new = ["9", "new", "a", "true", "Ana"]
        assert deck.sync(new).created == 1
        changed = NoteType(col, kept["Ana_3"].mid)
        changed.rename_card_type("Card 1", names[0])
        changed.add_card_type(names[1])
        if has_it:
            there = NoteType(col, deck.notes()["Ana_9"].mid)
            there.rename_card_type("Card 1", "Front")
            for name in (names[1], "Another"):
                there.add_card_type(name)
                there.move_card_type_to_the_front(name)
        before = {
            key: {card.id: card.question() for card in note.cards()}
            for key, note in kept.items()
        }
        assert sorted(map(len, before.values())) == [1, 2, 2, 2]

        stats = deck.sync(*self.ROWS, new, headers=FULL)

        # Regression: they stayed behind, and the rows got new notes.
        assert counts(stats) == {"updated": 4, "unchanged": 1}
        for key, cards in before.items():
            note = col.get_note(kept[key].id)
            assert note.mid != kept[key].mid
            # Regression: Anki went by the names only.
            assert {i: col.get_card(i).question() for i in cards} == cards
            has_another = has_it and kept[key].mid == changed.id
            assert len(note.cards()) == len(cards) + has_another
        assert counts(deck.sync(*self.ROWS, new, headers=FULL)) == {"unchanged": 5}

    def test_notes_that_still_have_a_row(self, connect, web, remote_deck, students):
        """They are the ones of the other tab, which has a copy of the row."""
        students("Ana")
        rows = (*self.ROWS, *self.NEW_ROWS)
        deck = connect(gid="0")
        deck.sync(*rows, headers=FULL)
        assert cols.KEPT_TAG in deck.sync(*self.ROWS, headers=FULL).warnings[0]
        config_manager.disconnect_deck(web.url("SHEET1"))
        before = {"SHEET1#0": remote_deck(*self.ROWS)}
        deck = connect(gid="7", content=remote_deck(*rows), other_tabs=before)

        stats = deck.sync(*rows, headers=FULL)

        assert counts(stats) == {"created": 4, "updated": 10}

    @pytest.mark.parametrize("is_kept", [False, True])
    def test_a_note_that_the_user_moved_there(self, col, deck, is_kept):
        """It stays in the deck of the other tab, as in any deck."""
        deck.sync(*self.ROWS, headers=FULL)
        note = deck.notes()["Ana_3"]
        place = col.decks.id("Sheets2Anki::Biology::Mine")
        col.set_deck(note.card_ids(), place)
        if is_kept:
            col.tags.bulk_add([note.id], cols.KEPT_TAG)
        rows = (*self.ROWS[:2], ["3", "other", "corrected", "true", "Ana"])

        stats = deck.sync(*rows, headers=FULL)

        assert counts(stats) == {"updated": 1, "unchanged": 3}
        assert [card.did for card in note.cards()] == [place]

    def test_the_note_type_cannot_be_changed(self, col, deck, kept, monkeypatch):
        """Then nothing about them changes, and the next synchronization goes on."""

        def fail(_request):
            raise OSError("disk full")

        with monkeypatch.context() as patch:
            patch.setattr(col.models, "change_notetype_of_notes", fail)
            assert counts(deck.sync(*self.ROWS, headers=FULL)) == {"errors": 4}

        # Regression: they had lost their tag, so their rows got new notes.
        assert counts(deck.sync(*self.ROWS, headers=FULL)) == {"updated": 4}
        notes = deck.notes().values()
        assert {note.id for note in notes} == {note.id for note in kept.values()}

    @pytest.mark.parametrize("has_reverse", [False, True])
    def test_the_rows_have_other_ids(self, deck, kept, study, has_reverse):
        """Then they get new notes. The summary says so, and what to do."""
        for note in kept.values():
            study(note)
        rows = [[f"10{row[0]}", *row[1:]] for row in self.ROWS]
        if not has_reverse:
            rows[0].pop()

        stats = deck.sync(*rows, headers=FULL)

        assert counts(stats) == {"created": 3 + has_reverse}
        listed = (
            "Ana_1, Ana_1_REV, Ana_2, Ana_3" if has_reverse else "Ana_1, Ana_2, Ana_3"
        )
        [warning] = stats.warnings
        assert f"{3 + has_reverse} note(s) that you kept ({listed}) are in" in warning
        stats = deck.sync(*self.ROWS, headers=FULL, confirm_deletion=lambda *_: True)
        assert counts(stats) == {"updated": 4, "deleted": 3 + has_reverse}
        assert not stats.warnings
        assert {note.id for note in deck.notes().values()} == {
            note.id for note in kept.values()
        }

    def test_a_copy_of_the_spreadsheet(self, col, kept, connect, remote_deck, study):
        """
        It is not known which one the user means. So this is as with any other copy, and there
        is nothing to tell: the notes would not go on here, whatever the user does.
        """
        for note in kept.values():
            study(note)
        deck = connect("SHEET2", gid="0", content=remote_deck(*self.ROWS))

        stats = deck.sync(*self.ROWS, headers=FULL)

        assert counts(stats) == {"created": 4}
        assert not stats.warnings
        assert all(col.get_note(note.id).mid == note.mid for note in kept.values())

    def test_after_an_update_from_version_3_0_3(
        self, connect, students, web, remote_deck
    ):
        """The sync in which the user kept the notes has marked their note types."""
        students("Ana")
        deck = connect()
        deck.sync(*self.ROWS, headers=FULL)
        deck.as_in_303()
        deck.sync(*self.NEW_ROWS, confirm_replacement=lambda *_: True)
        config_manager.disconnect_deck(web.url("SHEET1"))
        deck = connect(gid="7", content=remote_deck(*self.ROWS))

        assert counts(deck.sync(*self.ROWS, headers=FULL)) == {"updated": 4}


class TestKeptNotesInsteadOfNewOnes:
    """
    Rows were moved to another tab, and the user synchronized that one before they kept the
    old notes. So its rows have new notes already.
    """

    ROWS = tuple([str(i), f"q {i}", f"a {i}", "true", "Ana"] for i in range(1, 13))
    OTHERS = tuple([str(i), f"q {i}", "a", "true", "Ana"] for i in range(21, 31))

    @pytest.fixture
    def switch_to(self, connect, web, remote_deck):
        """Connects a tab with these rows, instead of the present one."""
        tabs = {}

        def switch(gid, *rows):
            if config_manager.get_remote_decks():
                config_manager.disconnect_deck(web.url("SHEET1"))
            content = tabs[f"SHEET1#{gid}"] = remote_deck(*rows)
            return connect(gid=gid, content=content, other_tabs=tabs)

        return switch

    @pytest.fixture
    def keep(self, students, switch_to, study):
        """
        Returns the notes that the user has kept in the first tab, with reviews. The other one
        has these rows, too, and some more.
        """
        students("Ana")

        def do(*more):
            deck = switch_to("0", *self.ROWS, *self.OTHERS)
            deck.sync(*self.ROWS, *self.OTHERS)
            notes = {
                f"Ana_{row[0]}": deck.notes()[f"Ana_{row[0]}"] for row in self.ROWS
            }
            for note in notes.values():
                study(note, reviews=9)
            deck = switch_to("7", *self.ROWS, *more)
            assert deck.sync(*self.ROWS, *more).created == 12 + len(more)
            deck = switch_to("0", *self.OTHERS)
            assert cols.KEPT_TAG in deck.sync(*self.OTHERS).warnings[0]
            return notes

        return do

    @pytest.fixture
    def old(self, keep):
        return keep()

    @pytest.fixture
    def deck(self, old, switch_to):
        """The other tab again"""
        deck = switch_to("7", *self.ROWS)
        assert deck.info["local_deck_name"] == "Sheets2Anki::Biology_2"
        assert not self.ids(deck.notes()).items() & self.ids(old).items()
        return deck

    @staticmethod
    def ids(notes):
        return {key: note.id for key, note in notes.items()}

    def test_they_take_their_place(self, col, deck, old):
        # Regression: the user was told that they go on once the other tab is added, but they
        # stayed behind. If the user agreed to delete them later, their reviews were gone.
        stats = deck.sync(*self.ROWS)

        assert counts(stats) == {"updated": 12}
        assert not stats.warnings
        [changes] = {tuple(d["changes"][-2:]) for d in stats.update_details}
        assert changes[0].startswith("Moved to 'Sheets2Anki::Biology_2::Ana::")
        assert "a new note that you have not studied" in changes[1]
        assert self.ids(deck.notes()) == self.ids(old)
        assert [note.cards()[0].reps for note in deck.notes().values()] == [9] * 12
        assert not col.find_notes(f"tag:{cols.KEPT_TAG}")
        assert col.note_count() == 22
        assert counts(deck.sync(*self.ROWS)) == {"unchanged": 12}

    def test_one_without_a_question(self, monkeypatch, keep, switch_to):
        """It is not the user who has suspended the new one."""
        rows = (*self.ROWS[:-1], ["12", "", "", "true", "Ana"])
        monkeypatch.setattr(type(self), "ROWS", rows)
        old = keep()
        deck = switch_to("7", *rows)
        new = deck.notes()["Ana_12"]
        assert new.id != old["Ana_12"].id

        assert counts(deck.sync(*rows)) == {"updated": 12}

        assert self.ids(deck.notes()) == self.ids(old)
        assert [note.cards()[0].reps for note in deck.notes().values()] == [9] * 12

    @pytest.mark.parametrize(
        "use",
        ["study", "forget", "suspend", "flag", "filter", "move", "tag", "field"],
    )
    def test_a_new_one_that_is_in_use(self, col, deck, old, study, use):
        """Something of the user would be gone without it."""
        note = deck.notes()["Ana_1"]
        [card_id] = note.card_ids()
        if use == "study":
            study(note, reviews=1)
        elif use == "forget":
            study(note, reviews=1)
            col.sched.schedule_cards_as_new([card_id])
        elif use == "suspend":
            col.sched.suspend_cards([card_id])
        elif use == "flag":
            col.set_user_flag_for_cards(3, [card_id])
        elif use == "filter":
            filtered = col.sched.get_or_create_filtered_deck(0)
            filtered.config.search_terms[0].search = f"cid:{card_id}"
            col.sched.add_or_update_filtered_deck(filtered)
        elif use == "move":
            col.set_deck([card_id], col.decks.id("Mine"))
        elif use == "tag":
            col.tags.bulk_add([note.id], "mine")
        else:
            note_type = note.note_type()
            col.models.add_field(note_type, col.models.new_field("My notes"))
            col.models.update_dict(note_type)
            note.load()
            note["My notes"] = "mine"
            col.update_note(note)

        stats = deck.sync(*self.ROWS)

        assert counts(stats) == {"updated": 11, "unchanged": 1}
        assert col.find_notes(f"nid:{note.id}") == [note.id]
        in_deck = self.ids(deck.notes())
        assert in_deck | {"Ana_1": note.id} == self.ids(old) | {"Ana_1": note.id}
        [warning] = stats.warnings
        assert "1 note(s) that you kept (Ana_1) are in the spreadsheet again" in warning
        kept = col.get_note(old["Ana_1"].id)
        assert (kept.mid, kept.has_tag(cols.KEPT_TAG)) == (old["Ana_1"].mid, True)
        # Saying it once is enough.
        config_manager.update_deck_sync_status(deck.url)
        assert not deck.sync(*self.ROWS).warnings

    def test_a_new_one_with_a_card_in_use(self, col, switch_to, students, study):
        """The user has not studied the other one yet."""
        students("Ana")
        row = ("1", "{{c1::one}} {{c2::two}}", "a", "true", "Ana")
        deck = switch_to("0", row, *self.OTHERS)
        deck.sync(row, *self.OTHERS)
        old = deck.notes()["Ana_1"]
        col.set_user_flag_for_cards(3, old.card_ids())
        deck = switch_to("7", row)
        assert deck.sync(row).created == 1
        study(new := deck.notes()["Ana_1"])
        switch_to("0", *self.OTHERS)
        col.tags.bulk_add([old.id], cols.KEPT_TAG)

        stats = switch_to("7", row).sync(row)

        assert counts(stats) == {"unchanged": 1}
        assert deck.notes()["Ana_1"].id == new.id
        assert col.find_notes(f"nid:{old.id}") == [old.id]

    def test_an_old_one_that_is_not_in_use(self, col, deck, old):
        """It has nothing that the new one does not have."""
        new = deck.notes()["Ana_1"]
        cards = old["Ana_1"].card_ids()
        col.sched.schedule_cards_as_new(cards, reset_counts=True)

        stats = deck.sync(*self.ROWS)

        assert counts(stats) == {"updated": 11, "unchanged": 1}
        assert deck.notes()["Ana_1"].id == new.id
        assert not stats.warnings

    def test_an_old_one_in_a_deck_of_the_user(self, col, deck, old):
        """It would stay there, and the deck would lose a card."""
        col.set_deck(old["Ana_1"].card_ids(), col.decks.id("Archive"))
        new = deck.notes()["Ana_1"]

        stats = deck.sync(*self.ROWS)

        assert counts(stats) == {"updated": 11, "unchanged": 1}
        assert deck.notes()["Ana_1"].id == new.id
        assert "1 note(s) that you kept (Ana_1) are in the" in stats.warnings[0]

    def test_an_old_one_with_another_question(self, col, deck, old):
        """The row was not moved to this tab. It only has the same ID."""
        new = deck.notes()["Ana_1"]
        rows = [["1", "another question", "a 1", "true", "Ana"], *self.ROWS[1:]]

        stats = deck.sync(*rows)

        assert counts(stats) == {"updated": 12}
        assert not stats.warnings
        assert deck.notes()["Ana_1"].id == new.id
        kept = col.get_note(old["Ana_1"].id)
        assert (kept["QUESTION"], kept.has_tag(cols.KEPT_TAG)) == ("q 1", True)

    def test_an_old_one_of_another_student(self, col, switch_to, students, study):
        """Row 1 of Ana_B and row B_1 of Ana lead to the same ID."""
        students("Ana", "Ana_B")
        row = ["1", "q 1", "a 1", "true", "Ana_B"]
        deck = switch_to("0", row)
        deck.sync(row)
        kept = deck.notes()["Ana_B_1"]
        study(kept)
        col.tags.bulk_add([kept.id], cols.KEPT_TAG)
        row = ["B_1", "q 1", "a 1", "true", "Ana"]
        deck = switch_to("7", row)

        assert counts(deck.sync(row)) == {"created": 1}
        assert deck.notes()["Ana_B_1"].id != kept.id
        assert counts(deck.sync(row)) == {"unchanged": 1}

    def test_a_copy_of_a_new_one(self, col, deck, old):
        """The user has made it. So the kept note does not take the place of both."""
        new = deck.notes()["Ana_1"]
        copy_of_it = col.new_note(new.note_type())
        copy_of_it.fields, copy_of_it.tags = [*new.fields], new.tags
        copy_of_it["QUESTION"], copy_of_it["ANSWER"] = "Is it not?", "No"
        col.add_note(copy_of_it, new.cards()[0].did)

        # Regression: it was deleted, because the user has not studied it yet.
        stats = deck.sync(*self.ROWS)

        assert counts(stats) == {"updated": 11, "unchanged": 1}
        in_deck = {*col.find_notes("deck:Sheets2Anki::Biology_2::*")}
        kept = {*self.ids(old).values()} - {old["Ana_1"].id}
        assert in_deck == kept | {new.id, copy_of_it.id}
        assert "more than once" in stats.warnings[0]
        assert "1 note(s) that you kept (Ana_1) are in the" in stats.warnings[1]

    def test_the_answers_were_corrected(self, deck, old, study):
        """With the same IDs, that does not make another question of it."""
        for note in deck.notes().values():
            study(note, reviews=1)

        # Regression: only those with the same answer were mentioned.
        stats = deck.sync(
            *([row[0], row[1], "corrected", *row[3:]] for row in self.ROWS)
        )

        assert counts(stats) == {"updated": 12}
        [warning] = stats.warnings
        assert f"The questions of {len(old)} note(s) that you kept (" in warning

    def test_other_rows_with_the_same_questions(self, keep, switch_to):
        """Neither their IDs nor their answers tell that they are the same."""
        keep()
        rows = [[f"new {row[0]}", row[1], "other", *row[3:]] for row in self.ROWS]
        deck = switch_to("9", *rows)

        stats = deck.sync(*rows)

        assert counts(stats) == {"created": 12}
        assert not stats.warnings

    def test_a_new_one_with_more_reviews(self, deck, study):
        study(deck.notes()["Ana_1"], reviews=9)

        stats = deck.sync(*self.ROWS)

        assert counts(stats) == {"updated": 11, "unchanged": 1}
        assert not stats.warnings

    def test_two_rows_with_the_same_question(self, keep, switch_to, study):
        """The note of the other one has more reviews. That says nothing about this one."""
        twin = ["13", *self.ROWS[0][1:]]
        keep(twin)
        deck = switch_to("7", *self.ROWS, twin)
        study(deck.notes()["Ana_1"], reviews=1)
        study(deck.notes()["Ana_13"], reviews=12)

        stats = deck.sync(*self.ROWS, twin)

        assert counts(stats) == {"updated": 11, "unchanged": 2}
        [warning] = stats.warnings
        assert "1 note(s) that you kept (Ana_1) are in the spreadsheet again" in warning

    def test_old_ones_in_two_tabs(self, col, keep, switch_to, study):
        """The one with more reviews goes on, because all else is the same."""
        third = switch_to("9", *self.ROWS[:1])
        third.sync(*self.ROWS[:1])
        other = third.notes()["Ana_1"]
        study(other, reviews=11)
        old = keep()
        col.tags.bulk_add([other.id], cols.KEPT_TAG)
        deck = switch_to("7", *self.ROWS)

        stats = deck.sync(*self.ROWS)

        assert counts(stats) == {"updated": 12}
        assert not stats.warnings
        assert self.ids(deck.notes()) == self.ids(old) | {"Ana_1": other.id}

    def test_other_rows_are_deleted(self, keep, switch_to):
        """The user is only asked if these are many of the notes in the deck."""
        more = [[str(i), f"q {i}", "a", "true", "Ana"] for i in range(31, 35)]
        keep(*more)
        deck = switch_to("7", *self.ROWS)

        stats = deck.sync(*self.ROWS, confirm_deletion=lambda *_: pytest.fail())

        assert counts(stats) == {"updated": 12, "deleted": 4}
