"""Recognizing the rows of notes by what is in them."""

import unicodedata

import pytest

from src import templates_and_definitions as cols
from src.row_identity import Content
from src.row_identity import Entry
from src.row_identity import Identities
from src.row_identity import SheetRow
from src.row_identity import are_in_unused_rows
from src.row_identity import beside_their_rows
from src.row_identity import renumbered

pytestmark = pytest.mark.unit

ID, QUESTION, ANSWER = cols.identifier, cols.question, cols.answer
CONCEPT = cols.hierarchy_4


def sheet(*rows, students="Ana") -> list[SheetRow]:
    """Makes rows with ID, QUESTION, ANSWER and CONCEPT, as far as they are given."""
    names = (ID, QUESTION, ANSWER, CONCEPT)
    return [
        SheetRow(dict(zip(names, map(str, row), strict=False)) | {"STUDENTS": students})
        for row in rows
    ]


def notes_for(rows, *students) -> list[Entry]:
    """Returns the notes of rows, for some of their students, or for all of them."""
    return [
        Entry(student, row.row_id, row.content)
        for row in rows
        for student in row.students
        if student in students or not students
    ]


def questions(numbers, first=1, text="q", answer="a"):
    """Makes rows for ``sheet``, whose questions have these numbers."""
    return [(i, f"{text} {n}", f"{answer} {n}") for i, n in enumerate(numbers, first)]


def about(concept, first=1, students="Ana", **changes) -> list[SheetRow]:
    """Makes four rows with the questions that there are for each concept."""
    names = ("Cause", "Symptoms", "Treatment", "Prognosis")
    rows = [
        (i, f"{name}?", changes.get("answer", f"{name} of {concept}"), concept)
        for i, name in enumerate(names, first)
    ]
    return sheet(*rows, students=students)


class TestContent:
    """Whether two contents may be those of one row."""

    @staticmethod
    def content(answer="a", **texts) -> Content:
        """The other texts have the names of the constants for their columns."""
        row = {QUESTION: "q", ANSWER: answer}
        row |= {getattr(cols, name): text for name, text in texts.items()}
        return SheetRow(row).content

    @pytest.mark.parametrize(
        ("before", "now", "is_another"),
        [
            ({"hierarchy_4": "The Cell"}, {"hierarchy_4": "the  cell"}, False),
            ({"hierarchy_4": "Cell"}, {"hierarchy_4": "Virus"}, True),
            ({"hierarchy_3": "Cell"}, {"hierarchy_3": "Virus"}, True),
            ({"hierarchy_2": "Cell"}, {"hierarchy_2": "Virus"}, True),
            # That is no topic.
            ({"hierarchy_1": "High"}, {"hierarchy_1": "Low"}, False),
            # The most specific one of those that both have decides.
            (
                {"hierarchy_4": "Cell", "hierarchy_2": "Biology"},
                {"hierarchy_4": "Cell", "hierarchy_2": "Life"},
                False,
            ),
            (
                {"hierarchy_2": "Biology"},
                {"hierarchy_4": "Cell", "hierarchy_2": "Life"},
                True,
            ),
            # The user has added it.
            ({}, {"hierarchy_4": "Cell"}, False),
            ({"hierarchy_2": "Life"}, {"hierarchy_4": "Cell"}, False),
        ],
        ids=lambda value: ",".join(value.values()) if isinstance(value, dict) else None,
    )
    def test_what_they_are_about(self, before, now, is_another):
        for first, second in ((before, now), (now, before)):
            content = self.content(**first)
            same, corrected = self.content(**second), self.content("b", **second)
            assert content.is_about_something_else(same) == is_another
            assert content.is_same_card(same) == (not is_another)
            assert not content.is_same_card(corrected)
            # The user may give a topic another name, or correct an answer, but hardly both.
            assert not content.is_another_card(same)
            assert content.is_another_card(corrected) == is_another


class TestIdentity:
    """What tells a row from the others."""

    @staticmethod
    def of(group, *texts):
        """Returns the identity of a row with these texts, as short as possible."""
        identities = Identities([enumerate_contents(sheet(*group))])
        [row] = sheet((0, *texts))
        identity = identities.of(row.content)
        found = identities.of_notes_for(row.content)
        assert identity in found
        # Only if the clozes are needed, the notes may have it with or without them.
        assert len(found) == 1 + ("{{c1::" in "".join(identity))
        return tuple(dict.fromkeys(filter(None, identity)))

    @pytest.mark.parametrize(
        ("texts", "expected"),
        [
            (["Definition ?", " a  b"], ("Definition?", "ab")),
            (["{{c1::Definition?}}", ""], ("Definition?",)),
            (["True?", "yes"], ("True?", "yes")),
            (["True?", "yes", "x"], ("True?", "yes", "x")),
            (["True?", "no", "x"], ("True?", "no")),
            (["{{c1::True}}?", "yes", "x"], ("True?", "yes", "x")),
            (["{{c1::a}} b", "", "x"], ("ab", "x", "{{c1::a}}b")),
            (["{{c1::a}} b", "", "y"], ("ab", "y")),
            (["unique", "yes", "x"], ("unique",)),
            (["unknown", "yes", "x"], ("unknown",)),
        ],
    )
    def test_what_tells_rows_apart(self, texts, expected):
        group = [
            (1, "Definition?", "a"),
            (2, "Definition?", "b"),
            (3, "True?", "yes", "first"),
            (4, "True?", "yes", "second"),
            (5, "True?", "no", "third"),
            (6, "unique", "yes"),
            (7, "{{c1::a}} b", "", "x"),
            (8, "a {{c1::b}}", "", "x"),
        ]
        assert self.of(group, *texts) == expected

    def test_sentences_with_other_clozes(self):
        """Each row hides another part of the same sentence."""
        first, second = "{{c1::Paris}} is in France", "Paris is in {{c1::France}}"
        rows = sheet((1, first), (2, second))
        identities = Identities([enumerate_contents(rows)])
        notes = [identities.of(row.content) for row in rows]
        [plain] = sheet((1, "Paris is in France"))

        assert notes[0] != notes[1]
        # A basic or a reverse note has the sentence without them.
        for note, row in zip(notes, rows, strict=True):
            found = identities.of_notes_for(row.content)
            assert found == {note, identities.of(plain.content)}

    def test_what_anki_changes_in_a_text(self):
        """It has one form for each letter, and only knows clozes with a small letter."""
        texts = "{{C1::São}} Tomé", "São {{C1::Tomé}}"
        rows = sheet(*enumerate(unicodedata.normalize("NFD", text) for text in texts))
        notes = sheet(*enumerate(text.replace("C1", "c1") for text in texts))
        identities = Identities([enumerate_contents(rows)])

        for note, other, row in zip(notes, notes[::-1], rows, strict=True):
            found = identities.of_notes_for(row.content)
            assert identities.of(note.content) in found
            assert identities.of(other.content) not in found

    @pytest.mark.parametrize("name", ["hierarchy_4", "hierarchy_3", "hierarchy_2"])
    def test_what_a_row_is_about(self, name):
        """If that tells the rows apart, the user may change all other texts."""

        def contents(info):
            row = {QUESTION: "True?", ANSWER: "yes", cols.info_1: info}
            subjects = ("first", "second")
            return [
                SheetRow({**row, getattr(cols, name): text}).content
                for text in subjects
            ]

        rows, notes = contents("new"), contents("old")
        identities = Identities([[*enumerate(rows)]])

        for note, row, other in zip(notes, rows, rows[::-1], strict=True):
            assert identities.is_of(note, row) and not identities.is_of(note, other)

    @pytest.mark.parametrize(
        ("texts", "expected"),
        [
            (("Definition?", "a", "Cell"), True),
            # It has another name, or none.
            (("Definition?", "a", "The cell"), True),
            (("Definition?", "a"), True),
            # Only one row has this question about the cell. So the answer was corrected.
            (("Definition?", "better", "Cell"), True),
            (("Definition?", "better", "The cell"), False),
            (("Definition?", "better"), False),
            (("Definition?", "b", "Virus"), False),
            (("Function?", "a", "Cell"), False),
        ],
    )
    def test_whether_a_note_belongs_to_a_row(self, texts, expected):
        rows = sheet(
            (1, "Definition?", "a", "Cell"),
            (2, "Definition?", "b", "Virus"),
            (3, "Function?", "c", "Cell"),
        )
        identities = Identities([enumerate_contents(rows)])
        [note] = sheet((1, *texts))

        assert identities.is_of(note.content, rows[0].content) == expected

    @pytest.mark.parametrize(
        ("texts", "expected"),
        [
            (("a", "Cell"), True),
            (("a",), True),
            (("better", "Cell"), False),
            (("better",), False),
        ],
    )
    def test_a_row_without_a_concept(self, texts, expected):
        """Nothing tells that it asks this about the same. So the answer has to."""
        rows = sheet((1, "Definition?", "a"), (2, "Definition?", "b", "Virus"))
        identities = Identities([enumerate_contents(rows)])
        [note] = sheet((1, "Definition?", *texts))

        assert identities.is_of(note.content, rows[0].content) == expected

    @pytest.mark.parametrize(
        ("texts", "expected"),
        [
            (("other", "a", "Cell"), True),
            (("other", "a"), True),
            (("other", "a", "Virus"), False),
            (("other", "b", "Cell"), False),
            (("q", "a", "Cell"), False),
        ],
    )
    def test_a_question_in_other_words(self, texts, expected):
        """The answer tells that it is the same one, unless it is about something else."""
        rows = sheet((1, "q", "a", "Cell"), (2, "no answer", "", "Cell"))
        identities = Identities([enumerate_contents(rows)])
        [note, empty] = sheet((1, *texts), (2, "other", "", "Cell"))

        assert identities.is_reworded(note.content, rows[0].content) == expected
        # If only one row has no answer, that does not tell anything, either.
        assert not identities.is_reworded(empty.content, rows[1].content)

    def test_an_answer_that_several_rows_have(self):
        """Then another concept is another card, even if only one row has the question."""
        rows = sheet((1, "Living?", "yes", "Cell"), (2, "Small?", "yes", "Cell"))
        contents = [row.content for row in rows]
        [same, renamed, reworded] = [
            row.content
            for row in sheet(
                (1, "Living?", "yes", "cell"),
                (1, "Living?", "yes", "Tree"),
                (1, "Alive?", "yes", "Cell"),
            )
        ]

        of_first = [(1, contents[0])]
        cases = [
            (Identities([of_first, [(1, contents[1])]]), True),
            # Two notes with the same question may be of one row that has had two IDs.
            (Identities([of_first], [enumerate([contents[0], renamed])]), True),
            (Identities([enumerate(contents)]), False),
            # It does not matter whether the other row is still there, or only its note.
            (Identities([of_first], [enumerate(contents)]), False),
        ]
        for identities, is_enough in cases:
            assert identities.is_of(same, contents[0])
            assert identities.has_question_of(renamed, contents[0]) == is_enough
            assert identities.is_reworded(reworded, contents[0]) == is_enough

    @pytest.mark.parametrize(
        ("concept", "expected"), [("Cell", True), ("", True), ("Virus", False)]
    )
    def test_a_question_that_only_one_row_has(self, concept, expected):
        """The student may have only one row of a set of questions for each concept."""
        [row, note] = sheet((1, "q", "a", "Cell"), (1, "q", "b", concept))
        assert Identities([[(1, row.content)]]).is_of(note.content, row.content) == (
            expected
        )

    def test_several_rows_with_a_question_about_the_same(self):
        """Then only the answer tells which one a note belongs to."""
        first, second, note = sheet(
            (1, "q", "a", "Cell"), (2, "q", "b", "Cell"), (1, "q", "better", "Cell")
        )
        identities = Identities([[(1, first.content), (2, second.content)]])

        assert not identities.is_of(note.content, first.content)
        assert identities.is_of(first.content, first.content)

    def test_a_reverse_card_makes_no_other_row(self):
        rows = [
            SheetRow({ID: str(i), QUESTION: "q", ANSWER: "a", cols.reverse: reverse})
            for i, reverse in enumerate(["", "true"])
        ]
        identities = Identities([enumerate_contents(rows)])

        assert len({identities.of(row.content) for row in rows}) == 1

    def test_only_what_one_student_has_twice_counts(self):
        first, second = sheet((1, "q", "a"), (2, "q", "a"))

        apart = Identities([[(1, first.content)], [(1, second.content)]])
        assert apart.of(first.content) == ("q",)
        # Nor does the same row, for example with its reverse note.
        same = Identities([[(1, first.content), (1, second.content)]])
        assert same.of(first.content) == ("q",)
        together = Identities([[(1, first.content), (2, second.content)]])
        assert together.of(first.content)[:2] == ("q", "a")


class TestRenumbered:
    """Notes whose content only is in rows with other IDs now."""

    @staticmethod
    def count(rows, notes, *students, off=()):
        """
        Args:
            students: Those that get notes now, if not all.
            off: The IDs of rows that are not marked for synchronization.
        """
        active = [row for row in rows if row.row_id not in map(str, off)]
        return renumbered(rows, notes_for(active, *students), iter(notes))

    @pytest.mark.parametrize(
        ("before", "now", "expected"),
        [
            # There is a new row at the top, or in the middle, and all have new numbers.
            (range(12), ["new", *range(12)], 12),
            (range(12), [0, 1, "new", *range(2, 12)], 10),
            # A few are enough, but not one or two.
            (range(12), [*range(9), "new", 9, 10, 11], 3),
            (range(12), [*range(10), "new", 10, 11], 0),
            (range(3), ["new", *range(3)], 3),
            (range(2), ["new", *range(2)], 0),
            # The first of two rows with the same question was corrected.
            ([*range(12)] * 2, [*range(20, 32), *range(12)], 0),
            (range(12), range(20, 32), 0),
            ([], range(12), 0),
        ],
        ids=lambda value: None if isinstance(value, range) else str(value)[:12],
    )
    def test_rows_that_were_numbered_again(self, before, now, expected):
        rows = sheet(*questions(now), students="Ana, Bia")
        notes = notes_for(sheet(*questions(before), students="Ana, Bia"))
        reverse = [note for note in notes if note.student == "Ana"]

        assert self.count(rows, notes + reverse) == 3 * expected

    @pytest.mark.parametrize("text", ["same", ""])
    def test_rows_with_the_same_content(self, text):
        """It does not tell which row a note comes from."""
        before = [(i, text) for i in range(1, 13)]
        now = [*questions(range(12)), *((i, text) for i in range(20, 32))]

        assert self.count(sheet(*now), notes_for(sheet(*before))) == 0

    def test_a_note_without_a_text(self):
        """It may be the one of any row that the user has not filled in yet."""
        texts = [*questions(range(2)), (3, "")]
        rows = sheet(*questions(range(20, 23)), *((i + 10, *t) for i, *t in texts))

        assert self.count(rows, notes_for(sheet(*texts))) == 0
        texts[2] = (3, "", "a")
        assert self.count(rows, notes_for(sheet(*texts))) == 0

    @pytest.mark.parametrize(("answer", "expected"), [("a", 3), ("other", 0)])
    @pytest.mark.parametrize("is_now", [True, False])
    def test_questions_that_are_there_twice(self, is_now, answer, expected):
        """Now, or only before. Then the answer has to be the same, too."""
        ids = range(3)
        former = questions(ids)
        others = questions(ids, 11, answer="b")
        rows = sheet(*questions(ids, text="new"), *questions(ids, 21, answer=answer))
        if is_now:
            rows += sheet(*others)
        else:
            rows += sheet(*questions(ids, 11, text="new"))
            former += others

        assert self.count(rows, notes_for(sheet(*former))) == expected

    @pytest.mark.parametrize("question", ["Definition?", ""])
    @pytest.mark.parametrize(
        ("answers", "expected"),
        [
            (["new", *range(12)], 12),
            ([*range(9), "new", 9, 10, 11], 3),
            ([*range(10), "new", 10, 11], 0),
            # They were corrected, or are in turns: a question has several right answers.
            ([f"{i}." for i in range(12)], 0),
            ([1, 2, 3, 0, 0, 1, 2, 3, *range(8, 12)], 0),
            ([""] * 12, 0),
        ],
    )
    def test_rows_with_the_same_question(self, question, answers, expected):
        """The front of the card also shows the concept, and only the answer tells which it is."""
        rows = sheet(*enumerate_rows(question, answers), (99, "other", 1))
        before = [0, 1, 2, 3, *range(4)] if answers[4] == 0 else range(12)
        notes = notes_for(sheet(*enumerate_rows(question, before)))

        # Regression: nobody noticed that all have other IDs.
        assert self.count(rows, notes) == expected
        assert self.count(rows, notes, "Bia") == 0

    @pytest.mark.parametrize(
        ("texts", "expected"),
        [
            # A statement is right or wrong. Or the rows have no answer.
            ([("True?", ("yes", "no")[i % 3 == 0], f"x{i}") for i in range(12)], 12),
            ([("Definition?", "", f"x{i}") for i in range(12)], 12),
            ([(f"{'ab' * i}{{{{c1::ab}}}}{'ab' * (12 - i)}",) for i in range(12)], 12),
            ([("True?", "yes", "x")] * 12, 0),
        ],
        ids=["statements", "no answers", "clozes", "identical"],
    )
    def test_rows_with_the_same_question_and_answer(self, texts, expected):
        before = sheet(*((i, *row) for i, row in enumerate(texts, 1)))
        now = sheet(
            (1, *texts[0][:2], "new"), *((i, *t) for i, t in enumerate(texts, 2))
        )

        # Regression: nobody noticed that all have other IDs.
        assert self.count(now, notes_for(before)) == expected

    @pytest.mark.parametrize(
        ("theirs", "enabled", "expected"),
        [("Ana, Bia", (), 6), ("Ana, Bia", ["Bia"], 0), ("Bia", (), 0)],
    )
    def test_the_rows_of_another_student(self, theirs, enabled, expected):
        """They may have the questions of those that were deleted."""
        rows = sheet(*questions(range(12), 20), students=theirs)
        notes = notes_for(sheet(*questions(range(6))))
        notes += notes_for(sheet(*questions(range(12), 20), students="Bia"))

        assert self.count(rows, notes, *enabled) == expected

    def test_notes_that_stay_tell_that_the_rows_have_other_ids(self):
        """If one row is new, only one of them gets another text now."""
        rows = sheet(*questions(range(12)))
        notes = notes_for(sheet(*questions(range(1, 12))))
        others = range(2, 13)

        assert self.count(rows, notes, off=others) == 11
        assert self.count(rows, notes[:3], off=others) == 3
        assert self.count(rows, notes[:2], off=others) == 0
        # They all stay.
        assert self.count(rows, notes, off=range(1, 13)) == 0

    @pytest.mark.parametrize("better", ["answer", "question"])
    @pytest.mark.parametrize(
        ("count", "of_others", "expected"),
        [
            (3, range(1, 13), 0),
            (6, range(1, 13), 0),
            # Most of what they had in common is not there any more, or never was.
            (7, range(1, 13), 7),
            (3, range(1, 6), 3),
            (3, range(1, 4), 3),
        ],
    )
    def test_each_student_has_rows_of_their_own(
        self, better, count, of_others, expected
    ):
        """Some of one were corrected. Those of the others still have the former texts."""
        before = sheet(*questions(range(1, 13)))
        others = sheet(*questions(of_others, 101), students="Bia")
        corrected = [
            (i, f"q {i}", "better") if better == "answer" else (i, f"better {i}", "a")
            for i in range(1, count + 1)
        ]
        rows = [*sheet(*corrected), *before[count:], *others]

        # Regression: the user was told in each sync that the questions of these notes have
        # other IDs, and nothing was synchronized until they agreed.
        found = self.count(rows, notes_for(before), "Ana")
        assert found == (0 if better == "answer" else expected)

    @pytest.mark.parametrize("text", ["q", "better"])
    @pytest.mark.parametrize(
        ("count", "answer", "expected"),
        [(3, "a", 0), (6, "a", 0), (7, "a", 7), (12, "a", 12), (3, "better", 3)],
    )
    def test_the_former_rows_are_still_there(self, text, count, answer, expected):
        """
        They are switched off, and have other IDs. If a few of the others have the same answers
        in other words, these were reworded. If almost all have, they may be other cards: the
        same words in another language.
        """
        former = questions(range(1, 13), 101)
        rows = questions(range(1, count + 1), text=text, answer=answer)
        rows += questions(range(count + 1, 13), count + 1)
        notes = notes_for(sheet(*questions(range(1, 13))))

        found = self.count(sheet(*rows, *former), notes, off=range(101, 113))

        # With the same questions, only the answers were corrected.
        assert found == (expected if text == "better" else 0)

    @pytest.mark.parametrize("answer", ["yes", ""])
    def test_an_answer_that_several_rows_have(self, answer):
        """It does not tell that a question only has other words now."""
        former = [(i, f"q {i}", answer) for i in range(1, 13)]
        new = [(i, f"new {i}", answer) for i in range(1, 4)]
        archive = [(i + 100, *texts) for i, *texts in former]
        notes = notes_for(sheet(*former))

        rows = sheet(*new, *former[3:], *archive)
        assert self.count(rows, notes, off=range(101, 113)) == 3
        # Nor does it if only the notes had it: here, two questions became one.
        one = [(1, "both", "yes"), *questions(range(2, 13), 2)]
        notes = notes_for(sheet((1, "q 1", "yes"), *questions(range(2, 13), 2)))
        assert self.count(sheet(*one, (101, "q 1", "yes")), notes, off=[101]) == 0

    @pytest.mark.parametrize("changes", [{}, {"answer": "yes"}])
    @pytest.mark.parametrize("others", ["off", "Bia", "gone"])
    def test_the_same_questions_for_each_concept(self, others, changes):
        """So a student has notes with them, but those of the next concept are other ones."""
        former = about(
            "Asthma", students="Bia" if others == "Bia" else "Ana", **changes
        )
        rows = about("Gout", 11, **changes) + (former if others != "gone" else [])
        notes = notes_for(about("Asthma", **changes))
        off = range(1, 5) if others == "off" else ()
        # If the rows are gone, and the answers are the same, only the topic may be another.
        expected = 4 if changes and others == "gone" else 0

        # Regression: the user was told that these questions have other IDs now.
        assert self.count(rows, notes, off=off) == expected
        # If nothing tells what they are about, they seem to be the same ones.
        rows[:4] = about("", 11, answer="other")
        assert self.count(rows, notes, off=off) == (0 if others == "off" else 4)

    @pytest.mark.parametrize(("students", "expected"), [("Bia", 0), ("Ana", 4)])
    def test_the_same_answers_for_each_concept(self, students, expected):
        """The rows of another student about something else never belonged to this one."""
        rows = sheet(*questions(range(1, 5), text="new", answer="new"))
        rows += about("Gout", 11, students=students, answer="see the book")
        notes = notes_for(about("Asthma", answer="see the book"))

        # If they are for the same student, perhaps the concept only has another name now.
        assert self.count(rows, notes) == expected

    def test_other_rows_about_the_same(self):
        """The rows of one concept got the IDs of another one."""
        notes = notes_for(about("Asthma") + about("Gout", 5))

        assert self.count(about("Gout") + about("Asthma", 5), notes) == 8
        # Nor does another name of the topic hide it, if the answers are still the same.
        rows = [(i, *row[1:]) for i, row in enumerate(questions(range(12)), 2)]
        renamed = sheet((1, "new", "new", "Heart"), *((*row, "Heart") for row in rows))
        notes = notes_for(sheet(*((*row, "Cor") for row in questions(range(12)))))
        assert self.count(renamed, notes) == 12

    @pytest.mark.parametrize("count", [3, 7, 12])
    @pytest.mark.parametrize("change", ["question", "answer", "concept"])
    def test_copies_that_were_adapted(self, change, count):
        """
        Both students had the same rows. The user has given Bia copies with other IDs, and has
        agreed that they get new notes. The former ones stay.
        """
        # If all questions are others, the copies may be other cards now.
        expected = 12 if (change, count) == ("question", 12) else 0
        former = [(*row, "Heart") for row in questions(range(1, 13))]
        copies = [[row[0] + 100, *row[1:]] for row in former]
        notes = notes_for(sheet(*former, students="Ana, Bia"))
        notes += notes_for(sheet(*copies, students="Bia"))
        for row in copies[:count]:
            row[("question", "answer", "concept").index(change) + 1] = f"for {row[0]}"
        rows = sheet(*former) + sheet(*copies, students="Bia")

        # Regression: each sync asked again whether to go on with other IDs.
        assert self.count(rows, notes) == expected

    @pytest.mark.parametrize(("answer", "expected"), [("a", 4), ("other", 0)])
    def test_new_rows_with_the_former_questions(self, answer, expected):
        """All questions are others now, but the rows still have the answers."""
        rows = questions(range(1, 5), text="new")
        others = questions(range(1, 5), 5, answer=answer)
        notes = notes_for(sheet(*questions(range(1, 5))))

        # If other rows have both, these may be the former ones, and the first ones new cards.
        assert self.count(sheet(*rows, *others), notes) == expected

    @pytest.mark.parametrize("others", ["Bia", "Ana"])
    def test_other_ids_and_other_answers(self, others):
        """Another student has rows with the same questions, or there are drafts of them."""
        drafts = sheet(*questions(range(1, 13), 101), students=others)
        rows = sheet((1, "new"), *questions(range(1, 13), 2, answer="better")) + drafts
        notes = notes_for(sheet(*questions(range(1, 13))))

        # Regression: the question counted as one of several rows, and the answer was not
        # found any more. So the notes got other questions, and nobody asked.
        found = self.count(rows, notes, off=[row.row_id for row in drafts])
        assert found == 12

    @pytest.mark.parametrize("answer", ["a", "other"])
    @pytest.mark.parametrize(("students", "expected"), [("Ana", 6), ("Ana, Bia", 0)])
    def test_a_student_has_copies_of_the_rows(self, students, answer, expected):
        """Before, Ana and Bia had the same ones. Now Bia has others, with new IDs."""
        former = questions(range(1, 7))
        rows = sheet(*former, students=students)
        rows += sheet(*questions(range(1, 7), 101, answer=answer), students="Bia")
        notes = notes_for(sheet(*former, students="Ana, Bia"))

        # Regression: nobody told that Bia starts again with these questions.
        assert self.count(rows, notes) == expected

    @pytest.mark.parametrize(("answer", "expected"), [("a", 6), ("other", 0)])
    def test_copies_of_rows_that_are_switched_off(self, answer, expected):
        """With other answers, they may be other rows with the same questions."""
        former = questions(range(1, 7))
        rows = sheet(*former, *questions(range(1, 7), 101, answer=answer))
        notes = notes_for(sheet(*former))

        assert self.count(rows, notes, off=range(1, 7)) == expected
        # Once these have notes, too, there is nothing to tell.
        assert self.count(rows, notes + notes_for(rows[6:]), off=range(1, 7)) == 0

    @pytest.mark.parametrize("text", ["q", "{{c1::q}}"])
    def test_clozes_since_the_rows_were_numbered_again(self, text):
        """
        The former notes are still there, too, because other rows have their IDs, but for
        another student. So they have no clozes, and must not make every sync ask again.
        """
        former = notes_for(sheet(*questions(range(1, 5))))
        rows = sheet(*questions(range(1, 5), text="new"), students="Bia")
        rows += sheet(*questions(range(1, 5), 5, text="{{c1::q}}"))
        present = notes_for(sheet(*questions(range(1, 5), 5, text)))

        assert self.count(rows, former + present) == 0
        assert self.count(rows, former) == 4

    @pytest.mark.parametrize(("is_wanted", "expected"), [(False, 0), (True, 4)])
    def test_reverse_notes_that_no_row_asks_for(self, is_wanted, expected):
        """
        The notes with the same IDs belong to rows without REVERSE. So these ones stay as they
        are, and must not make every sync ask again.
        """
        new = sheet(*questions(range(1, 5), text="new", answer="new"))
        off = sheet(*questions(range(1, 5), 5))
        wanted, present = notes_for(new), notes_for(new)
        reverse = [
            Entry(student, row_id, off[i].content, is_reverse=True)
            for i, (student, row_id, *_) in enumerate(present)
        ]
        if is_wanted:
            wanted += [entry._replace(is_reverse=True) for entry in wanted]

        assert renumbered(new + off, wanted, present + reverse) == expected

    def test_reverse_notes_of_rows_that_were_adapted(self):
        """No row asks for them any more. But the basic notes of their rows go on."""
        former = questions(range(1, 13))
        moved = questions(range(1, 3), 101)
        others = questions(range(1, 3), text="new", answer="new")
        adapted = questions(range(3, 6), 3, text="new")
        rows = sheet(*others, *adapted, *former[5:], *moved)
        drafts = sheet(*questions(range(3, 6), 103))
        notes = notes_for(sheet(*former))
        reverse = [entry._replace(is_reverse=True) for entry in notes[2:5]]
        off = [row.row_id for row in drafts]

        # Two moved ones are too few to ask.
        assert self.count(rows + drafts, notes, off=off) == 0
        assert self.count(rows + drafts, notes + reverse, off=off) == 0

    def test_two_rows_with_the_same_id(self):
        """The last one leads to the basic note. But only the first one asks for a reverse one."""
        first = questions(range(1, 4))
        last = questions(range(1, 4), text="new", answer="new")
        rows = sheet(*first, *last)
        # Drafts of both, which are not marked for synchronization
        rows += sheet(*((i + 100, *texts) for i, *texts in first))
        rows += sheet(*((i + 200, *texts) for i, *texts in last))
        reverse = [entry._replace(is_reverse=True) for entry in notes_for(rows[:3])]
        notes = notes_for(rows[3:6]) + reverse

        assert renumbered(rows, notes, notes) == 0

    def test_the_rows_of_a_student_belong_to_another_one_now(self):
        rows = sheet(*questions(range(1, 13), text="new"))
        notes = notes_for(sheet(*questions(range(1, 13))))

        others = sheet(*questions(range(1, 13), 13), students="Bia")
        assert self.count(rows + others, notes) == 12
        # With the same IDs, ``beside_their_rows`` finds them.
        others = sheet(*questions(range(1, 13)), students="Bia")
        assert self.count(rows + others, notes) == 0


class TestBesideTheirRows:
    """Notes whose own row is still there, but another one has its ID, too."""

    @staticmethod
    def count(rows, notes):
        """The last of several rows with the same ID counts, as in a synchronization."""
        by_id: dict[str, list[SheetRow]] = {}
        for row in rows:
            by_id.setdefault(row.row_id, []).append(row)
        last = {(name, row.row_id): row.row for row in rows for name in row.students}
        in_rows = ((note, last[note.student, note.row_id]) for note in notes)
        return beside_their_rows(by_id, in_rows)

    @pytest.mark.parametrize(
        ("texts", "expected"),
        [
            (["old 1", "old 2", "old 3"], 6),
            (["old 1", "old 2", "gone"], 0),
            # The same one several times tells no more than once.
            (["old 1", "old 2", *[("same", "a", "x")] * 3], 10),
            (["old 1", *[("same", "a", "x")] * 3], 0),
            ([("same", i) for i in range(3)], 6),
            ([("same", "a", i) for i in range(3)], 6),
            ([""] * 3, 0),
        ],
        ids=lambda value: str(value).replace(" ", "")[:30],
    )
    def test_other_rows_with_the_same_ids(self, texts, expected):
        texts = [(text,) if isinstance(text, str) else text for text in texts]
        former = [(i, *text) for i, text in enumerate(texts)]
        old = sheet(*(row for row in former if "gone" not in row))
        new = sheet(*((i, f"new {i}") for i in range(len(texts))))
        # A note and its reverse note have the same content.
        notes = notes_for(sheet(*former)) * 2

        assert self.count(old + new, notes) == expected
        # They are still those of their rows if these come last.
        assert self.count(new + old, notes) == 0

    @pytest.mark.parametrize("answer", ["a", "better"])
    @pytest.mark.parametrize(
        ("theirs", "expected"),
        [(range(1, 13), 0), (range(1, 6), 3), (range(1, 4), 3)],
    )
    def test_each_student_has_rows_of_their_own(self, theirs, expected, answer):
        """They have the same IDs, and some of one were corrected."""
        before = questions(range(1, 13))
        others = sheet(*(before[i - 1] for i in theirs), students="Bia")
        better = questions(range(1, 4), text="better", answer=answer)
        rows = sheet(*better, *before[3:])

        # Regression: nothing was synchronized until the user agreed to give the notes the
        # questions of other rows, or deleted those of the other student.
        found = self.count(others + rows, notes_for(sheet(*before)))
        assert found == (0 if answer == "a" else expected)

    @pytest.mark.parametrize("others", ["Ana", "Bia"])
    @pytest.mark.parametrize(
        ("change", "count", "expected"),
        [
            *[(change, 6, 0) for change in ("question", "answer", "concept")],
            # The others are not marked for synchronization, or for another student. So these
            # may be other cards, for example the same words in another language.
            ("question", 7, 7),
            ("answer", 7, 7),
            ("concept", 12, 0),
        ],
    )
    def test_the_former_version_of_a_row(self, change, count, expected, others):
        """It is still there, above the present one."""
        former = [(*row, "Heart") for row in questions(range(1, 13))]
        rows = [[*row] for row in former]
        for row in rows[:count]:
            row[("question", "answer", "concept").index(change) + 1] = f"new {row[0]}"
        if (change, others) == ("answer", "Bia"):
            # Each student may have another answer to the same question.
            expected = 0

        # Regression: the user was told that other rows have the IDs of these notes.
        found = self.count(
            sheet(*former[:count], students=others) + sheet(*rows),
            notes_for(sheet(*former)),
        )
        assert found == expected

    @pytest.mark.parametrize("concept", ["", "Heart"])
    def test_a_question_that_many_rows_have(self, concept):
        """It does not tell that a row with another answer is a later version of the former."""
        former = [(i, "Definition?", f"a {i}", concept) for i in range(1, 13)]
        new = [(i, "Definition?", f"b {i}", concept) for i in range(1, 4)]

        assert self.count(sheet(*former, *new), notes_for(sheet(*former))) == 3
        # If only one row asks it about a concept, the user has corrected the answer.
        former, new = (
            [(i, question, answer, f"Part {i}") for i, question, answer, _ in rows]
            for rows in (former, new)
        )
        assert self.count(sheet(*former, *new), notes_for(sheet(*former))) == 0

    def test_the_same_questions_for_each_concept(self):
        """The rows of the next one have the same IDs, and the former ones are switched off."""
        asthma, gout = about("Asthma"), about("Gout")

        assert self.count(asthma + gout, notes_for(asthma)) == 4
        assert self.count(gout + asthma, notes_for(asthma)) == 0
        # If the former ones are gone, others about something else tell nothing.
        assert self.count(about("Flu") + gout, notes_for(asthma)) == 0

    def test_better_answers_for_one_student(self):
        """What the rows are about tells that they are still the same."""
        before = about("Asthma") + about("Gout", 5)
        rows = about("Asthma", answer="better") + about("Gout", 5, answer="better")
        others = about("Asthma", students="Bia") + about("Gout", 5, students="Bia")

        # Regression: the user was told that other rows have the IDs of these notes.
        assert self.count(others + rows, notes_for(before)) == 0

    def test_rows_that_are_there_twice(self):
        """That does not tell that another student has the same ones."""
        before = questions(range(1, 13))
        rows = sheet(*before[3:]) + sheet(*before[3:])
        rows += sheet(*before[:3], students="Bia")
        rows += sheet(*questions(range(1, 4), text="new", answer="new"))

        assert self.count(rows, notes_for(sheet(*before))) == 3

    def test_reverse_cards_for_one_student(self):
        texts = [(i, "True or false?", "yes", f"statement {i}") for i in range(4)]
        rows = sheet(*texts)
        reverse = [SheetRow({**row.row, cols.reverse: "true"}) for row in rows]

        # The notes do not seem to be those of the other student now.
        others = sheet(*texts, students="Bia")
        assert self.count(others + reverse, notes_for(rows)) == 0

    def test_rows_of_both_students(self):
        """Those that they share do not tell that each has rows of their own."""
        shared = questions(range(4, 13), 4)
        before = notes_for(sheet(*questions(range(1, 4)), *shared, students="Ana, Bia"))
        rows = sheet(*questions(range(1, 4)), students="Bia")
        rows += sheet(*questions(range(1, 4), text="new", answer="new"))
        rows += sheet(*shared, students="Ana, Bia")

        assert self.count(rows, before) == 3


class TestUnusedRows:
    """Notes without a row, whose content only is in rows that lead to no note."""

    @staticmethod
    def check(rows, wanted, notes):
        identities = Identities([enumerate_contents(rows)])
        return are_in_unused_rows(identities, rows, wanted, iter(notes))

    @pytest.mark.parametrize(("count", "expected"), [(2, False), (3, True)])
    @pytest.mark.parametrize("students", ["Ana", "Bia"])
    def test_how_many_there_are(self, students, count, expected):
        former = questions(range(1, 7))
        rows = sheet(*questions(range(1, count + 1), 101), students=students)
        rows += sheet(*former[count:])
        notes = notes_for(sheet(*former[:count])) * 2

        assert self.check(rows, notes_for(rows[count:]), notes) == expected
        assert not self.check(rows, notes_for(rows, "Ana", "Bia"), notes)

    @pytest.mark.parametrize(
        ("theirs", "others", "expected"),
        [
            # Each has rows of their own, and those of Ana are not synchronized any more.
            ("Ana", "Bia", True),
            ("Ana", "Ana", False),
            ("Bia", "Bia", False),
        ],
    )
    def test_another_student_has_notes_with_the_same_content(
        self, theirs, others, expected
    ):
        """The user may have deleted some rows of one student, or numbered them again."""
        former = questions(range(1, 7))
        off = sheet(*questions(range(1, 7), 101), students=theirs)
        active = sheet(*questions(range(1, 7), 201), students=others)

        # Regression: nobody asked before the notes of Ana were deleted.
        notes = notes_for(sheet(*former))
        assert self.check(off + active, notes_for(active), notes) == expected

    def test_rows_without_these_texts(self):
        rows = sheet(*questions(range(1, 7), text="other"))
        assert not self.check(rows, [], notes_for(sheet(*questions(range(1, 7)))))

    @pytest.mark.parametrize("students", ["Ana", "Bia"])
    def test_the_same_questions_for_each_concept(self, students):
        """Those of another one are not synchronized. That tells nothing about these notes."""
        rows = about("Gout", 5, students=students)

        # Regression: the user was told that the questions of the deleted rows are still there.
        assert not self.check(rows, [], notes_for(about("Asthma")))
        assert self.check(rows, [], notes_for(about("Gout")))


def enumerate_rows(question, answers):
    return [(i, question, answer) for i, answer in enumerate(answers)]


def enumerate_contents(rows):
    """Tells the rows of a group for ``Identities`` apart."""
    return [*enumerate(row.content for row in rows)]
