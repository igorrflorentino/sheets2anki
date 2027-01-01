"""Recognizing the rows of notes by what is in them."""

import unicodedata
from itertools import chain

import pytest

from src import templates_and_definitions as cols
from src.row_identity import Content
from src.row_identity import Entry
from src.row_identity import Identities
from src.row_identity import SheetRow
from src.row_identity import are_in_unused_rows
from src.row_identity import beside_their_rows
from src.row_identity import of_other_rows
from src.row_identity import renumbered
from src.row_identity import with_other_topics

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


def lessons(*names, answer="{0} of {1}", info="", students="Ana") -> list[SheetRow]:
    """
    Makes four rows for each lesson. Their concept is only its number, so what they are about
    is just in the answer, or in the text next to it.

    Args:
        answer, info: They get the question, the name of the lesson, and its number.
    """
    rows: list[SheetRow] = []
    for number, name in enumerate(names, 1):
        for row in about(name, len(rows) + 1, students=students):
            question = row.row[QUESTION]
            texts = {
                ANSWER: answer.format(question, name, number),
                CONCEPT: f"Lesson {number}",
                cols.info_1: info.format(question, name, number),
            }
            rows.append(SheetRow({**row.row, **texts}))
    return rows


def nouns(names, example="", first=1) -> list[SheetRow]:
    """Asks for the gender of each noun. So only the concept tells the rows apart."""
    rows = []
    for number, name in enumerate(names, first):
        [row] = sheet((number, "Gender?", *name.split()))
        texts = {cols.example_1: example.format(name, number)}
        rows.append(SheetRow({**row.row, **texts}))
    return rows


def content(question="q", answer="a", **texts) -> Content:
    """The other texts have the names of the constants for their columns."""
    row = {QUESTION: question, ANSWER: answer}
    row |= {getattr(cols, name): text for name, text in texts.items()}
    return SheetRow(row).content


class TestContent:
    """Whether two contents may be those of one row."""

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
            note, same = content(**first), content(**second)
            corrected = content(answer="b", **second)
            assert note.is_about_something_else(same) == is_another
            assert note.is_same_card(same) == (not is_another)
            assert not note.is_same_card(corrected)
            # The user may give a topic another name, or correct an answer, but hardly both.
            assert not note.is_another_card(same)
            assert note.is_another_card(corrected) == is_another

    def test_a_question_with_clozes(self):
        """A basic or a reverse note has none. They tell what the answer is."""
        plain, first, second = (
            content(text)
            for text in (
                "Paris: France",
                "{{C1::Paris}}: France",
                "Paris: {{c1::France}}",
            )
        )

        assert plain.question == first.question == second.question == "Paris:France"
        assert plain.clozes == ""
        assert first.clozes == "{{c1::Paris}}:France"
        assert second.clozes == "Paris:{{c1::France}}"
        assert first.without_clozes.clozes == ""
        assert first.without_clozes.answer == "a"

    @pytest.mark.parametrize(
        ("before", "now", "expected"),
        [
            ({}, {}, True),
            ({}, {"info_1": "x"}, True),
            ({"info_1": "x"}, {"info_1": "x", "hierarchy_4": "Cell"}, True),
            ({"info_1": "x"}, {"info_1": "y"}, False),
            ({"info_1": "x"}, {}, False),
            ({"answer": ""}, {}, True),
            ({}, {"answer": ""}, False),
            ({}, {"question": "q2"}, False),
            ({}, {"question": "{{c1::q}}"}, True),
            ({"question": "{{c1::q}}"}, {}, False),
            ({"question": "{{c1::a}} b"}, {"question": "a {{c1::b}}"}, False),
        ],
    )
    def test_texts_that_were_added(self, before, now, expected):
        """If all others are still the same, this may be the row of the note."""
        assert content(**before).is_extended_by(content(**now)) == expected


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
            # The clozes are an answer, too.
            (["{{c1::Definition?}}", ""], ("Definition?", "{{c1::Definition?}}")),
            (["a {{c1::b}}", "", "x"], ("ab", "a{{c1::b}}")),
            (["True?", "yes"], ("True?", "yes")),
            (["True?", "yes", "x"], ("True?", "yes", "x")),
            (["True?", "no", "x"], ("True?", "no")),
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
            (9, "{{c1::a}} b", "", "y"),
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
            # Only one row has this question about the cell. But a concept may only be a
            # number, and both answers tell which card they belong to.
            (("Definition?", "better", "Cell"), False),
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
        ("before", "now", "expected"),
        [
            ("none", "aspirin", True),
            ("aspirin", "none", True),
            ("yes", "no", True),
            ("aspirin", "ibuprofen", False),
        ],
    )
    @pytest.mark.parametrize("concept", ["Case 1", "Case 2", ""])
    def test_the_only_row_about_a_concept(self, before, now, expected, concept):
        """
        The user may have corrected its answer. But if both only belong to one card, it is
        another one now, and just has the same number.
        """
        others = [(i, "Treatment?", "none", f"Case {i}") for i in range(3, 6)]
        rows = sheet((1, "Treatment?", now, concept), *others)
        [note] = sheet((1, "Treatment?", before, "Case 1"))
        identities = Identities([enumerate_contents(rows)])

        is_only_one = concept == "Case 1"
        assert identities.is_only_one_about(note.content, rows[0].content) == (
            is_only_one
        )
        assert identities.is_of(note.content, rows[0].content) == (
            expected and is_only_one
        )

    @pytest.mark.parametrize(
        ("before", "now", "expected"),
        [
            # Only one row has the answer. So its concept may have any name.
            (("aspirin", "Case 1"), ("aspirin", "Case 2"), 2),
            (("aspirin", "Case 1", "x"), ("aspirin", "Case 2", "y"), 2),
            # Several have it, but only one has the text next to it.
            (("none", "Case 1", "a cold"), ("none", "Case 2", "a cold"), 1),
            (("none", "Case 1", "a cold"), ("aspirin", "Case 1", "a cold"), 1),
            (("none", "Case 1", "a cold"), ("aspirin", "Case 2", "a cold"), 0),
            (("none", "Case 1", "a cold"), ("none", "Case 1", "a cough"), 0),
            (("none", "Case 1", "see above"), ("none", "Case 2", "see above"), 0),
            (("none", "Case 1"), ("none", "Case 1"), 0),
        ],
    )
    def test_how_certain_it_is(self, before, now, expected):
        """The higher number wins if the row with the ID of a note is not the only one."""

        def treatment(answer, concept, info=""):
            return content("Treatment?", answer, hierarchy_4=concept, info_1=info)

        others = [treatment("none", f"Case {i}", "see above") for i in (8, 9)]
        rows, notes = [treatment(*now), *others], [treatment(*before), *others]
        identities = Identities([[*enumerate(rows)], [*enumerate(notes)]])

        assert identities.certainty(notes[0], rows[0]) == expected
        assert identities.certainty(content("Risk?", before[0]), rows[0]) == 0

    def test_several_ways_to_recognize_a_row(self):
        """If the answer does not tell that, the user may have changed one of the others."""

        def noun(concept, example):
            return content("Gender?", "der", hierarchy_4=concept, example_1=example)

        rows = [noun("Tisch", "first"), noun("Baum", "second"), noun("Hund", "")]
        identities = Identities([[*enumerate(rows)]])

        for note, expected in (
            (rows[0], [0]),
            (noun("Tisch", "better"), [0]),
            (noun("table", "first"), [0]),
            (noun("table", "better"), []),
            (noun("Baum", "first"), [0, 1]),
            (rows[2], [2]),
            (noun("dog", ""), []),
        ):
            ways = identities.all_of(note)
            found = [not identities.of_notes_for(row).isdisjoint(ways) for row in rows]
            assert [i for i, is_found in enumerate(found) if is_found] == expected
        # The text on the back comes first: the concept may only be a number.
        assert identities.of(noun("Baum", "first")) == identities.of(rows[0])

    @pytest.mark.parametrize(("others", "expected"), [(1, True), (2, False)])
    def test_numbers_on_the_back(self, others, expected):
        """A formula may write the one of each row there. So other cards have it later."""

        def nouns_of(name, numbers, answer="der"):
            return [
                content("?", answer, hierarchy_4=f"{name} {i}", info_1=f"Card {i}")
                for i in numbers
            ]

        rows = nouns_of("noun", range(10))
        notes = nouns_of("other", range(others), "die") + rows[others:]
        identities = Identities([[*enumerate(rows)]], [[*enumerate(notes)]])
        assert identities.has_own_back(rows[-1])

        identities.compare_backs(zip(notes, rows, strict=True))

        assert identities.has_own_back(rows[-1]) == expected

    def test_a_text_next_to_the_only_answer(self):
        """It may be the same everywhere, such as the name of a book."""
        before, now = (
            content("Contagious?", "yes", hierarchy_4=concept, info_1="see the book")
            for concept in ("Flu", "Measles")
        )
        identities = Identities([[(1, now)]], [[(1, before)]])

        assert identities.certainty(before, now) == 0
        assert not identities.is_of(before, now)

    def test_no_concept(self):
        """Then nothing tells that two cards are about the same."""
        rows = [content("Cure?", "none"), content("Cure?", "yes", hierarchy_4="Flu")]
        identities = Identities([[*enumerate(rows)]])
        note = content("Cure?", "yes")

        assert not identities.is_only_one_about(note, rows[0])
        assert not identities.is_of(note, rows[0])

    # The user may have corrected the text below the sentence.
    @pytest.mark.parametrize("answers", [("", ""), ("before", "now")])
    @pytest.mark.parametrize("other", ["ab {{c1::c}}", "{{c1::a}} bc", "abc"])
    def test_clozes_are_an_answer(self, other, answers):
        """The topic may have any name if a row still hides the same."""
        texts = ["{{c1::a}} bc", "a {{c1::b}} c"]
        rows = [
            content(texts[0], answers[1], hierarchy_4="new"),
            content(texts[1], "", hierarchy_4="new"),
        ]
        identities = Identities([[*enumerate(rows)]])
        note = content(other, answers[0], hierarchy_4="old")

        is_same = other == texts[0]
        assert identities.certainty(note, rows[0]) == (2 if is_same else 0)
        assert identities.is_of(note, rows[0]) == is_same

    @pytest.mark.parametrize("answer", ["yes", "TRUE", "false.", "Não", "Verdadeiro!"])
    def test_yes_or_no(self, answer):
        """That never tells a card from others, even if just one row has such an answer."""
        row, other = (
            content("True or false?", answer, hierarchy_4=statement)
            for statement in ("The heart has four chambers", "The liver is an organ")
        )
        # Regression: a note that the user had kept got the statement of a new row.
        identities = Identities([[(1, row)]], [[(1, other)]])
        assert not identities.is_of(other, row)
        assert identities.is_of(row, row)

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
        rows = sheet((1, "Where?", "water", "Cell"), (2, "What?", "water", "Cell"))
        contents = [row.content for row in rows]
        [same, renamed, reworded] = [
            row.content
            for row in sheet(
                (1, "Where?", "water", "cell"),
                (1, "Where?", "water", "Tree"),
                (1, "In which?", "water", "Cell"),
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


class TestWithOtherTopics:
    """Whether the rows with the questions of some notes just have another topic now."""

    @staticmethod
    def find(notes, rows):
        """Returns the numbers of the notes whose rows are the same ones."""
        identities = Identities([[*enumerate(rows)]], [[*enumerate(notes)]])
        numbered = zip(range(len(notes)), notes, rows, strict=True)
        return with_other_topics(identities, numbered)

    @staticmethod
    def contents(answers, topic, name="info_1", first=0):
        """Each has a question of its own, and a text on its back that has a number, too."""
        return [
            content(f"q {i}", answer, hierarchy_4=topic, **{name: f"x {i + first}"})
            for i, answer in enumerate(answers)
        ]

    @pytest.mark.parametrize(
        ("answers", "expected"),
        [
            (["yes", "no", "yes"], True),
            (["yes", "yes"], False),
            # That tells nothing, for example "see the book" everywhere.
            (["yes"] * 12, False),
            ([""] * 12, False),
            ([], False),
        ],
    )
    def test_the_answers_are_the_same(self, answers, expected):
        notes, rows = self.contents(answers, "old"), self.contents(
            answers, "new", first=1
        )
        assert self.find(notes, rows) == ({*range(len(answers))} if expected else set())

    @pytest.mark.parametrize(
        ("others", "count", "expected"),
        [(1, 11, True), (1, 10, False), (2, 21, True), (2, 20, False)],
    )
    def test_some_have_other_answers(self, others, count, expected):
        """A few of them may have been corrected at the same time."""
        answers = [f"a {i}" for i in range(count)]
        notes = self.contents(answers, "old")
        rows = self.contents(["b"] * others + answers[others:], "new")

        assert self.find(notes, rows) == ({*range(count)} if expected else set())

    @pytest.mark.parametrize("name", ["info_1", "example_2", "extra_field_3"])
    def test_all_answers_are_equal(self, name):
        """Then the texts next to them may tell that these are the same rows."""
        notes = self.contents(["yes"] * 3, "old", name)

        assert len(self.find(notes, self.contents(["yes"] * 3, "new", name))) == 3
        assert not self.find(notes, self.contents(["yes"] * 3, "new", name, first=1))

    @pytest.mark.parametrize(
        ("answers", "infos", "expected"),
        [
            (["yes", "no"] * 4, "", True),
            (["yes", "no"] * 3 + ["yes"], "", False),
            (["yes"] * 3, "xyy", True),
            (["yes"] * 3, "xxx", False),
            (["a", "b", "yes"], "", True),
            (["a", "no", "yes"], "", False),
            (["a", "b"], "xy", False),
        ],
    )
    def test_notes_that_were_kept(self, answers, infos, expected):
        """A few answers that are only "yes" or "no" may be the same ones by chance."""
        notes, rows = (
            [
                content(f"q {i}", text, hierarchy_4=topic, info_1=infos[i : i + 1])
                for i, text in enumerate(answers)
            ]
            for topic in ("Influenza", "Measles")
        )
        identities = Identities([[*enumerate(rows)]], [[*enumerate(notes)]])
        numbered = zip(range(len(notes)), notes, rows, strict=True)

        # Regression: their reviews went on with the next disease.
        found = with_other_topics(identities, numbered, at_least=3)
        assert found == ({*range(len(notes))} if expected else set())

    def test_other_notes(self):
        """
        They tell nothing if the topic is the same, or the question is another one, or if
        several rows have it.
        """
        answers = ["yes", "no", "yes", "no"]
        notes, rows = self.contents(answers, "old"), self.contents(answers, "new")
        rows[0] = notes[0]
        same = content("q 1", "yes", hierarchy_4="other")

        assert self.find(notes, rows) == {1, 2, 3}
        assert self.find([*notes, same], [*rows, same]) == {2, 3}
        rows[3] = content("q in other words", "no", hierarchy_4="new")
        assert self.find(notes, rows) == {1, 2}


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

    @pytest.mark.parametrize("answers", ["a", "b a", "a b", "b", "b c"])
    @pytest.mark.parametrize("topic", ["Heart", "Cor"])
    def test_several_former_versions(self, answers, topic):
        """Any of them may have the answer of the note, whatever their topic is now."""

        def rows(first, topic, text="q", answer="a"):
            texts = questions(range(1, 13), first, text, answer)
            return sheet(*((*row, topic) for row in texts))

        versions = enumerate(answers.split(), 1)
        former = [*chain(*(rows(100 * n, topic, answer=a) for n, a in versions))]
        now, off = rows(1, "Heart", text="better"), [row.row_id for row in former]

        found = self.count(now + former, notes_for(rows(1, "Heart")), off=off)
        assert found == (12 if "a" in answers else 0)

    def test_former_versions_about_a_concept(self):
        """
        They are switched off, and all others have better answers now. Only one of these asks
        such a question about the concept, so it is the row of the note.
        """
        both = about("Asthma") + about("Gout", 5)
        former = about("Asthma", 101) + about("Gout", 105)
        better = [{**row.row, ANSWER: f"better {row.row_id}"} for row in both]

        rows = [*map(SheetRow, better), *former]
        assert self.count(rows, notes_for(both), off=range(101, 109)) == 0

    @pytest.mark.parametrize("topic", ["Heart", "Cor"])
    @pytest.mark.parametrize("text", ["a", "corrected"])
    def test_clozes_with_other_ids(self, text, topic):
        """What a sentence hides tells which card it is, even if all else has changed."""

        def rows(first, answer, concept):
            texts = questions(range(1, 13), first, "{{c1::It}} is", answer)
            return sheet(*((*row, concept) for row in texts))

        notes = notes_for(rows(1, "a", "Heart"))
        assert self.count(rows(2, text, topic), notes) == 12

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

    @pytest.mark.parametrize("name", ["hierarchy_4", "info_1"])
    @pytest.mark.parametrize("first", [1, 101])
    def test_letters_as_answers(self, name, first):
        """The next unit only has one row with each of them. But the notes tell more."""

        def rows(letters, unit, first_id):
            """The questions are the same for all."""
            numbered = [(i, "Which one?", x) for i, x in enumerate(letters, first_id)]
            return [
                SheetRow({**row.row, getattr(cols, name): unit})
                for row in sheet(*numbered)
            ]

        notes = notes_for([*rows("ABCD", "one", 1), *rows("ABCD", "two", 5)])
        now = rows("BCDA", "three", first)
        if first == 1:
            # The other IDs lead to rows with other questions.
            now += sheet(*questions(range(4), 5))

        assert self.count(now, notes) == 0

    def test_rows_that_got_other_ids_twice(self):
        """
        So there are two notes with each answer, and both are of one row. Now its topic has
        another name, too.
        """
        texts = [("Definition?", f"a {i}", "Heart") for i in range(4)]
        notes = notes_for(sheet(*((i, *row) for i, row in enumerate(texts * 2))))
        rows = sheet(*((i + 100, *row[:2], "Cor") for i, row in enumerate(texts)))

        assert self.count(rows, notes) == 8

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

    @pytest.mark.parametrize(
        "texts",
        [
            {},
            {"answer": "yes", "info": "{0} of {1}"},
            {"answer": "", "info": "{0} of {1}"},
            {"info": "Slides of lesson {2}"},
        ],
        ids=["answers", "yes", "no answer", "numbers on the back"],
    )
    @pytest.mark.parametrize(
        ("names", "expected"),
        [
            (["new", "a", "b", "c"], 12),
            (["a", "new", "b", "c"], 8),
            (["a", "c", "b"], 8),
            # The notes of the second one get what is in the third one now.
            (["a", "c"], 4),
            (["a", "b", "c", "new"], 0),
        ],
        ids=lambda value: " ".join(value) if isinstance(value, list) else None,
    )
    def test_lessons_that_only_have_numbers(self, names, expected, texts):
        """The IDs and the lessons were numbered again. So the front of each row still fits."""
        notes = notes_for(lessons("a", "b", "c", **texts))

        # Regression: nobody asked, and the notes got the answers of another lesson.
        assert self.count(lessons(*names, **texts), notes) == expected

    COUNTRIES = ("Chad", "Mali", "Niger", "Kenya", "Ghana", "Togo")

    @pytest.mark.parametrize(
        ("now", "expected"),
        [
            (["Gabon", *COUNTRIES], 6),
            (COUNTRIES[::-1], 6),
            (COUNTRIES[1:], 5),
            (COUNTRIES, 0),
        ],
        ids=["a new one above", "sorted", "the first one deleted", "the same"],
    )
    def test_the_number_of_the_row_on_the_back(self, now, expected):
        """All rows ask the same about one topic. So the front of each one still fits."""

        def rows(names):
            texts = [("Name a country", name, "Africa") for name in names]
            return [
                SheetRow({**row.row, cols.info_1: f"Card {row.row_id}"})
                for row in sheet(*((i, *text) for i, text in enumerate(texts, 1)))
            ]

        # Regression: nobody asked, and the reviews went on with other countries.
        assert self.count(rows(now), notes_for(rows(self.COUNTRIES))) == expected

    @pytest.mark.parametrize("others", [(), ("Heart", "Lungs", "Skin")])
    def test_other_names_and_other_ids(self, others):
        """Only the examples are still the same ones. The other rows have none."""
        words = ["der Tisch", "die Tasse", "das Glas", "der Baum", "die Kuh"]

        def rows(first, suffix=""):
            found = [
                SheetRow({**row.row, CONCEPT: row.row[CONCEPT] + suffix})
                for row in nouns(words, "Example of {0}", first)
            ]
            for number, name in enumerate(others):
                found += about(name, first + len(words) + 4 * number)
            return found

        now = about("Brain") + rows(5, " (noun)")
        assert self.count(now, notes_for(rows(1))) == 5 + 4 * len(others)

    # ---------------------------------------------------------------- two students

    @pytest.mark.parametrize(
        ("are_over", "first", "expected"),
        # If the former lessons are switched off, Bia still has them with the same IDs.
        [(False, 1, 12), (False, 101, 12), (True, 1, 4), (True, 101, 12)],
    )
    def test_a_new_lesson_for_one_of_two_students(self, are_over, first, expected):
        """Each has rows of their own for the same course. Only Ana gets a new one above."""
        former, now = lessons("a", "b", "c"), lessons("new", "a", "b", "c")
        others = lessons("a", "b", "c", students="Bia")
        for row in others:
            row.row_id = str(int(row.row_id) + first - 1)
        wanted = notes_for((now[:4] if are_over else now) + others)

        # Regression: nobody asked if a row of Bia still had the ID and the text of a note.
        found = renumbered(now + others, wanted, notes_for(former + others))
        assert found == expected
        # That most other rows are still the same does not tell anything about these.
        rest = sheet(*questions(range(20), 501))
        notes = notes_for(former + others + rest)
        found = renumbered(now + others + rest, wanted + notes_for(rest), notes)
        assert found == expected

    def test_only_the_new_lesson_for_one_of_two_students(self):
        """It is above the others, which are only for Bia now, and have other numbers, too."""
        rest = sheet(*questions(range(20), 501))
        now = lessons("new", students="Ana, Bia")
        now += lessons("new", "a", "b", "c", students="Bia")[4:]
        notes = notes_for(lessons("a", "b", "c") + rest)

        assert self.count(now + rest, notes, "Ana") == 12

    @pytest.mark.parametrize("count", [3, 4, 6])
    def test_better_answers_for_one_of_two_students(self, count):
        """Both had the same rows. Now Bia has copies of those that were adapted for Ana."""

        def rows(answer, numbers, first=1, **more):
            texts = ((i + first, f"{answer} {i}", f"Unit {i // 4}") for i in numbers)
            return sheet(*((i, "Example?", *text) for i, *text in texts), **more)

        former = rows("example", range(12))
        copies = rows("example", range(count), 101, students="Bia")
        now = rows("a better example", range(count)) + former[count:]

        # Regression: the user was told that these questions have other IDs now.
        assert self.count(now + copies, notes_for(former), "Ana") == 0
        # Nor do the rows of a third student tell that, whose units have other names.
        others = [
            SheetRow({**row.row, CONCEPT: f"My {row.row[CONCEPT]}"})
            for row in rows("example", range(count), 201, students="Caio")
        ]
        assert self.count(now + copies + others, notes_for(former), "Ana") == 0

    @pytest.mark.parametrize("count", [5, 6, 8])
    @pytest.mark.parametrize("names", [("Heart", "Lungs"), ("Lesson 1", "Lesson 2")])
    def test_corrected_answers_for_one_of_two_students(self, names, count):
        """Bia still has the former ones of most rows, or of all."""

        def rows(first, **more):
            return about(names[0], first, **more) + about(names[1], first + 4, **more)

        now = [
            SheetRow({**row.row, ANSWER: f"better {row.row[ANSWER]}"})
            for row in rows(1)[:count]
        ]
        now += rows(1)[count:] + rows(101, students="Bia")
        found = self.count(now, notes_for(rows(1)), "Ana")

        # Regression: the user was told that these questions have other IDs now. But if the
        # lessons only have numbers, there may be new ones.
        expected = 0 if "Heart" in names else count
        assert found == expected
        # If they have other names for a third student, that does not tell anything.
        others = [
            SheetRow({**row.row, CONCEPT: f"Unit {row.row[CONCEPT]}"})
            for row in rows(201, students="Caio")
        ]
        assert self.count(now + others, notes_for(rows(1)), "Ana") == expected

    def test_other_words_for_the_same_answers_for_one_of_two_students(self):
        """The examples still tell which card each one is."""
        names = ["der 1", "die 2", "das 3", "der 4", "die 5"]
        genders = {"der": "masculine", "die": "feminine", "das": "neuter"}
        former, others = nouns(names, "About {0}"), nouns(names, "About {0}", 101)
        for row in others:
            row.students = ["Bia"]
        now = [
            SheetRow({**row.row, ANSWER: genders[row.row[ANSWER]]}) for row in former
        ]

        assert self.count(now + others, notes_for(former), "Ana") == 0

    @pytest.mark.parametrize(
        ("count", "with_two", "expected"), [(8, 0, 8), (8, 1, 9), (6, 2, 8), (5, 2, 0)]
    )
    def test_another_language_for_one_of_two_students(self, count, with_two, expected):
        """
        Some words have two meanings. But if most of the questions had several answers, the
        user has rather found better words for them.
        """

        def rows(language, first=1, **more):
            texts = [(f"{language} {i}", f"meaning {i}") for i in range(count)]
            texts += [(q, f"other {a}") for q, a in texts[:with_two]]
            return sheet(*((i, *text) for i, text in enumerate(texts, first)), **more)

        now = rows("French") + rows("English", 101, students="Bia")

        # Regression: nobody asked if a single word had two meanings.
        assert self.count(now, notes_for(rows("English")), "Ana") == expected

    @pytest.mark.parametrize(
        ("names", "question", "answer", "info", "expected"),
        [
            # These are the same lessons, with better texts on the back.
            ("abc", "{}", "{1}", "more about {0} of {1}", 0),
            ("abca", "{}", "{1}", "more about {0} of {1}", 0),
            ("abc", "What is the {}", "{0} of {1}", "{0} of {1}", 0),
            # There is a new one above.
            ("nabc", "{}", "{1}", "{0} of {1}", 12),
            ("nab", "{}", "{1}", "{0} of {1}", 12),
            # Each question has the same answer in all lessons.
            ("abc", "{}", "see {0}", "more about {0} of {1}", 12),
            ("nabc", "{}", "see {0}", "{0} of {1}", 12),
            ("nab", "{}", "see {0}", "{0} of {1}", 12),
        ],
    )
    def test_other_texts_for_one_of_two_students(
        self, names, question, answer, info, expected
    ):
        """Bia still has the former rows, so these tell nothing about those of Ana."""
        former = lessons(*"abc", answer=answer, info="{0} of {1}")
        others = lessons(*"abc", answer=answer, info="{0} of {1}", students="Bia")
        for row in others:
            row.row_id += " Bia"
        now = [
            SheetRow({**row.row, QUESTION: question.format(row.row[QUESTION])})
            for row in lessons(*names, answer=answer, info=info)
        ]

        assert self.count(now + others, notes_for(former), "Ana") == expected
        # Rows that were deleted at the same time do not tell anything about these.
        deleted = notes_for(sheet(*questions(range(20), 501)))
        notes = notes_for(former)
        assert self.count(now + others, notes + deleted, "Ana") == expected
        # But if others have other IDs now, the user must know that.
        now += sheet(*questions(range(20), 502))
        assert self.count(now + others, notes + deleted, "Ana") == expected + 20

    @pytest.mark.parametrize(
        ("before", "now", "text", "expected"),
        [
            # The user has written better texts, and corrected an answer.
            ("abcabcabcabc", "abcabcabcabb", "new", 0),
            # These are other cards, but some have the same answer by chance.
            ("abcabcabcabc", "abccabcabcab", "new", 12),
            (["yes", "no"] * 2, ["yes", "no"] * 2, "new", 4),
            (["yes", "no"] * 4, ["yes", "no"] * 4, "new", 0),
            # The texts may only tell the positions of the rows.
            ("abcdefgh", "ijklmnop", "text", 8),
        ],
    )
    def test_rows_without_a_topic_for_one_of_two_students(
        self, before, now, text, expected
    ):
        """Only the answers and the texts next to them tell the rows apart."""

        def rows(answers, text, first=1, **more):
            texts = ((i, "Example?", a) for i, a in enumerate(answers, first))
            return [
                SheetRow({**row.row, cols.info_1: f"{text} {i}"})
                for i, row in enumerate(sheet(*texts, **more))
            ]

        others = rows(before, "text", 101, students="Bia")
        notes = notes_for(rows(before, "text"))
        assert self.count(rows(now, text) + others, notes, "Ana") == expected

    def test_answers_and_other_texts_for_one_of_two_students(self):
        """The user has corrected the ones in some rows, and the others in the rest."""

        def rows(answer, info, first=1, **more):
            texts = [("Cause?", f"{answer} {c}", c, "") for c in ("Flu", "Cold")]
            texts += [("Example?", "ab"[i % 2], "", f"{info} {i}") for i in range(4)]
            names = (cols.question, cols.answer, cols.hierarchy_4, cols.info_1)
            numbered = [SheetRow(dict(zip(names, text, strict=True))) for text in texts]
            for i, row in enumerate(numbered, first):
                row.row_id, row.students = str(i), [more.get("students", "Ana")]
            return numbered

        now = rows("better", "better") + rows("cause", "info", 101, students="Bia")
        assert self.count(now, notes_for(rows("cause", "info")), "Ana") == 0

    def test_another_topic_and_a_new_row_for_one_of_two_students(self):
        """The IDs of the rows of Bia are the same, and tell nothing about those of Ana."""

        def rows(topic, *texts, **more):
            texts += tuple(("Symptom?", answer, topic) for answer in "abcd")
            texts += tuple(("Side effect?", answer, topic) for answer in "abcd")
            return sheet(*((i, *text) for i, text in enumerate(texts)), **more)

        now = rows("A cold", ("New?", "new"))
        others = rows("Cold", students="Bia")
        assert self.count(now + others, notes_for(rows("Cold")), "Ana") == 8

    @pytest.mark.parametrize("students", [("Ana", "Bia"), ("Bia", "Ana")])
    def test_the_order_of_the_students(self, students):
        """It does not matter whose notes come first."""
        texts = [("q", "a", "Heart"), ("q", "b"), ("q", "a")]
        former, now = (
            sheet(*((i, *text) for i, text in enumerate(texts, first)))
            for first in (1, 3)
        )
        others = sheet(*questions(range(1, 4), text="other"), students="Bia")
        notes = notes_for(former + others)
        in_order = [note for name in students for note in notes if note.student == name]

        # Regression: if Bia was the last one, these three were not found.
        assert renumbered(now + others, notes_for(now[1:] + others[1:]), in_order) == 3

    @pytest.mark.parametrize("answer", ["{0} of {1}", "yes", ""])
    def test_only_the_numbers_of_the_lessons_change(self, answer):
        """A new one has new IDs, and all others keep theirs."""
        before = lessons("a", "b", "c", answer=answer, info="{0} of {1}")
        now = lessons("new", "a", "b", "c", answer=answer, info="{0} of {1}")
        for i, row in enumerate(now[4:]):
            row.row_id = before[i].row_id
        for row in now[:4]:
            row.row_id += " new"

        # Regression: without telling answers, the user was told that they have other IDs.
        assert self.count(now, notes_for(before)) == 0

    def test_lessons_whose_rows_are_all_alike(self):
        """Nothing tells which one a note comes from. So this may not be noticed."""
        notes = notes_for(lessons("a", "b", "c", answer="yes"))
        assert self.count(lessons("new", "a", "b", "c", answer="yes"), notes) == 0

    @pytest.mark.parametrize("labels", ["numbers", "none", "one"])
    @pytest.mark.parametrize("others", ["off", "Bia"])
    def test_a_new_lesson_above_those_that_are_over(self, others, labels):
        """They are not synchronized any more, but the new one gets their numbers and IDs."""
        former, now = lessons("a", "b", "c"), lessons("new", "a", "b", "c")
        for row in [] if labels == "numbers" else former + now:
            row.content = SheetRow(
                {**row.row, CONCEPT: "" if labels == "none" else "Physics"}
            ).content
        if others == "Bia":
            for row in now[4:]:
                row.students = ["Bia"]
        off = range(5, 17) if others == "off" else ()

        # Regression: nobody asked, and the reviews went on with the answers of the new one.
        assert self.count(now, notes_for(former), "Ana", off=off) == 12

    def test_a_new_lesson_above_the_only_one(self):
        """Bia gets the former one. Now Ana has one row with each question, and so has Bia."""
        now = lessons("new", "a")
        for row in now[4:]:
            row.students = ["Bia"]

        assert self.count(now, notes_for(lessons("a")), "Ana") == 4
        # If they have the same concept, each has rows of their own, and Ana has corrected hers.
        for row in now[4:]:
            row.content = SheetRow({**row.row, CONCEPT: "Lesson 1"}).content
        assert self.count(now, notes_for(lessons("a")), "Ana") == 0

    NOUNS = ("der Tisch", "die Lampe", "das Haus", "der Baum", "die Katze", "das Kind")

    @pytest.mark.parametrize(
        ("before", "now"),
        [("", "{0} here"), ("{0} here", "{0} there"), ("Card {1}", "Card {1}")],
    )
    @pytest.mark.parametrize(
        ("names", "expected"),
        [(["die Milch", *NOUNS], 6), (NOUNS[::-1], 6), (NOUNS[1:], 5), (NOUNS, 0)],
        ids=["a new one above", "sorted", "the first one deleted", "the same"],
    )
    def test_other_ids_and_other_texts_on_the_back(self, names, expected, before, now):
        """The user fills in a column, and the IDs of the rows are only their numbers."""
        notes = notes_for(nouns(self.NOUNS, before))

        # Regression: nobody asked, and the reviews went on with other nouns.
        assert self.count(nouns(names, now), notes) == expected

    @pytest.mark.parametrize("others", ["off", "Bia"])
    @pytest.mark.parametrize(("count", "expected"), [(3, 0), (5, 5)])
    @pytest.mark.parametrize("question", ["Treatment?", "Treatment of {}?"])
    def test_some_answers_of_the_next_unit(self, question, count, expected, others):
        """The first unit is over. Some rows of the next one have the same answers."""
        texts = [(question.format(i), f"answer {i}") for i in range(5)]
        former = sheet(*((i, *t, f"a {i}") for i, t in enumerate(texts, 1)))
        new = [(q, a if i < count else f"b {i}") for i, (q, a) in enumerate(texts)]
        now = sheet(*((i, *t, f"b {i}") for i, t in enumerate(new, 11)))
        for topic, rows in (("Unit 1", former), ("Unit 2", now)):
            for row in rows:
                row.content = SheetRow({**row.row, cols.hierarchy_2: topic}).content
        notes = notes_for(former)
        if others == "Bia":
            for row in former:
                row.students = ["Bia"]
        off = range(1, 6) if others == "off" else ()

        # Regression: three were enough to tell the user that they have other IDs. But if all
        # have the same answers, these are copies of the rows, with a topic of their own.
        assert self.count(former + now, notes, "Ana", off=off) == expected

    @pytest.mark.parametrize(
        ("question", "count", "more", "expected"),
        [
            # The next unit has the three answers of a small one, too.
            ("Treatment?", 3, 2, 0),
            # These are copies, with a topic of their own.
            ("Treatment?", 3, 0, 3),
            ("Treatment?", 8, 3, 8),
            ("Treatment of {}?", 3, 2, 3),
            ("Treatment of {}?", 2, 0, 0),
        ],
    )
    def test_all_answers_of_a_unit_that_is_over(self, question, count, more, expected):
        """Its rows are switched off. Whether the others are copies depends on the rest."""

        def rows(unit, numbers, first):
            names = {CONCEPT: f"Unit {unit}, {{}}", cols.hierarchy_2: f"Unit {unit}"}
            texts = [(i + first, question.format(i), f"answer {i}") for i in numbers]
            return [
                SheetRow({**row.row, **{n: t.format(i) for n, t in names.items()}})
                for i, row in enumerate(sheet(*texts))
            ]

        former, now = rows(1, range(count), 1), rows(2, range(count + more), 101)
        off = range(1, count + 1)

        # Regression: the user was told that the questions of the small unit have other IDs.
        assert self.count(former + now, notes_for(former), off=off) == expected

    def test_a_unit_that_is_over_has_another_name(self):
        """The next one has some of its answers. So its concepts are others in any case."""

        def rows(name, answers, first=1):
            texts = enumerate(answers, first)
            return sheet(*((i, "Treatment?", a, f"{name} {i}") for i, a in texts))

        former = rows("Unit 1:", "abcde")
        renamed, now = rows("Basics:", "abcde"), rows("Unit 2:", "abcxy", 11)

        # Regression: the user was told that three questions have other IDs now.
        assert self.count(renamed + now, notes_for(former), off=range(1, 6)) == 0

    @pytest.mark.parametrize("before", ["", "About {0}"])
    def test_better_texts_on_the_back_and_an_old_copy(self, before):
        """Several rows have the same question about one concept."""

        def rows(example, first=1):
            answers = ("fever", "cough", "headache")
            names = [f"{a} {c}" for c in ("Flu", "Cold", "Malaria") for a in answers]
            return nouns(names, example, first)

        now = rows("More about {0}")[:3] + rows(before)[3:] + rows(before, 101)
        found = self.count(now, notes_for(rows(before)), off=range(101, 110))

        # Regression: the user was told that these three questions have other IDs now.
        assert found == 0

    @pytest.mark.parametrize("name", ["hierarchy_4", "info_1"])
    def test_a_column_that_was_empty(self, name):
        """Each student has rows of their own. The user has filled in one for Bia first."""

        def rows(first, students, text=""):
            names = {cols.hierarchy_2: "Topic {}", getattr(cols, name): text}
            texts = [(i + first, "Name one", "ab"[i % 2]) for i in range(6)]
            return [
                SheetRow({**row.row, **{n: t.format(i // 2) for n, t in names.items()}})
                for i, row in enumerate(sheet(*texts, students=students))
            ]

        ana = rows(1, "Ana")
        notes = notes_for(ana + rows(11, "Bia"))

        # That Ana still has the former version does not tell that these are other cards.
        assert self.count(ana + rows(11, "Bia", "x {}"), notes) == 0

    @pytest.mark.parametrize(("before", "now"), [("", "✅"), ("❌", "✅"), ("✅", "")])
    def test_what_the_user_thinks_of_the_rows(self, before, now):
        """They have the same question and answer about one concept, but other topics."""

        def rows(check, *topics):
            texts = ((i, "Function?", "growth", "Hormone") for i in range(1, 9))
            return [
                SheetRow({**row.row, cols.hierarchy_2: topic, cols.sanity_check: check})
                for topic, row in zip(topics, sheet(*texts), strict=False)
            ]

        notes = notes_for(rows(before, "Skin", "Bones", "Nerves"))

        # Versions up to 3.1.0 ignored this column of the template, so its texts are new.
        assert self.count(rows(now, "Hair", "Skin", "Bones", "Nerves"), notes) == 3

    @pytest.mark.parametrize("names", [("Flu", "Gout", "Cold", "Asthma"), "1234"])
    def test_another_column_that_was_empty(self, names):
        """Only the rows of Bia still have the same texts on the back as the notes of Ana."""
        # Such answers do not tell that these are the same cards.
        names = [f"{'yes' if i % 2 else 'no'} {name}" for i, name in enumerate(names)]
        former = nouns(names, "About {0}")
        others = nouns(names, "About {0}", 101)
        for row in others:
            row.students = ["Bia"]
        now = [SheetRow({**r.row, cols.info_1: f"info {r.row_id}"}) for r in former]

        # Regression: the user was told that these questions have other IDs now.
        assert self.count(now + others, notes_for(former), "Ana") == 0

    @pytest.mark.parametrize(
        ("others", "count", "repeated", "expected"),
        [
            ("Bia", 12, 2, 0),
            ("Bia", 12, 3, 12),
            ("Bia", 5, 2, 0),
            ("Bia", 4, 2, 4),
            ("off", 12, 3, 0),
        ],
    )
    def test_the_rows_of_the_last_unit_got_other_ids(
        self, others, count, repeated, expected
    ):
        """Its notes only stay. But the next unit has some of the same words."""
        words = questions(range(count), 2)
        former = sheet(*((*word, "Unit 1") for word in words))
        now = sheet(*((*word, "Unit 1") for word in words), students=others)
        new = questions([*range(repeated), *range(50, 60)], 101)
        off = range(2, count + 2) if others == "off" else ()
        for row in former:
            row.row_id = str(int(row.row_id) - 1)
        for row in now if others == "off" else []:
            row.students = ["Ana"]

        rows = now + sheet(*((*word, "Unit 2") for word in new))
        # Regression: the user was told so because of a single word.
        assert self.count(rows, notes_for(former), "Ana", off=off) == expected

    def test_rows_that_are_there_twice_for_another_student_now(self):
        """The IDs are still the same. That there are two of each does not tell anything."""
        texts = questions(range(1, 5))
        rows = sheet(*texts, *((i + 4, *text) for i, *text in texts))
        notes = notes_for(rows)
        for row in rows:
            row.students = ["Bia"]
        now = sheet(*questions(range(20, 25), 20)) + sheet((30, "q 1", "a 1"))

        # Regression: the user was told that these questions have other IDs now.
        assert self.count(rows + now, notes, "Ana") == 0
        # If the ones for Ana are numbered from 1, too, that is another question.
        assert self.count(rows + sheet(*questions(range(20, 28))), notes, "Ana") == 0

    def test_better_answers_and_the_former_ones_as_drafts(self):
        """The texts on the back still tell which card each one is."""

        def rows(answer, first=1):
            texts = [
                (i, "Name one", f"{answer} {i - first}")
                for i in range(first, first + 12)
            ]
            return [
                SheetRow({**row.row, cols.info_1: f"info {i}"})
                for i, row in enumerate(sheet(*texts))
            ]

        now, notes = rows("better") + rows("a", 101), notes_for(rows("a"))
        assert self.count(now, notes, off=range(101, 113)) == 0

    @pytest.mark.parametrize("others", ["Bia", "off"])
    @pytest.mark.parametrize("text", ["q", "{{c1::q}}"])
    @pytest.mark.parametrize("answers", [("yes", "no"), ("yes",)])
    def test_another_name_of_a_topic(self, others, text, answers):
        """Another student, or an earlier version of the rows, still has the former one."""

        def rows(topic, first=1, **more):
            texts = ((i, answers[i % len(answers)]) for i in range(12))
            numbered = [(i + first, f"{text} {i}", a, topic) for i, a in texts]
            return sheet(*numbered, **more)

        former = rows("Heart", 101, students="Bia" if others == "Bia" else "Ana")
        off = [row.row_id for row in former] if others == "off" else []
        notes = notes_for(rows("Heart"))

        # If all have the same answer, it does not tell anything. But clozes do.
        expected = 12 if (text, answers) == ("q", ("yes",)) else 0
        # Regression: the user was told in each sync that the questions have other IDs.
        found = self.count(rows("Cor") + former, notes, "Ana", off=off)
        assert found == expected

    def test_another_name_of_a_topic_and_copies(self):
        """All of them have the new name, whether they are switched off or the former rows."""

        def rows(name, first=1):
            texts = [("Symptom?", answer, "Flu") for answer in "abcd"]
            texts += [("Side effect?", answer, name) for answer in "abcd"]
            return sheet(*((i, *text) for i, text in enumerate(texts, first)))

        now, notes = rows("Aspirin") + rows("Aspirin", 101), notes_for(rows("ASS"))
        assert self.count(now, notes, off=range(101, 109)) == 0
        assert self.count(now, notes, off=range(1, 9)) == 8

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

    @pytest.mark.parametrize("topic", ["", "Physics"])
    @pytest.mark.parametrize("others", ["off", "Bia"])
    @pytest.mark.parametrize("count", [3, 12])
    def test_a_copy_from_before_a_correction(self, count, others, topic):
        """The user has kept the former version of all rows, and changes many answers."""
        before = [(*row, topic) for row in questions(range(1, 13))]
        now = [(i, q, f"b {i}" if i <= count else a, t) for i, q, a, t in before]
        former = [(i + 100, *texts) for i, *texts in before]
        former = sheet(*former, students="Bia" if others == "Bia" else "Ana")
        off = [row.row_id for row in former] if others == "off" else ()
        notes = notes_for(sheet(*before))

        # The next lesson may have the same questions, too. But if there is no topic that
        # tells which one a card is about, nobody could answer it.
        assert self.count(sheet(*now) + former, notes, "Ana", off=off) == 0

    @pytest.mark.parametrize(
        ("count", "total", "others", "expected"),
        [
            (4, 4, "off", 4),
            (4, 4, "Bia", 4),
            (4, 4, "gone", 0),
            (8, 8, "off", 0),
            (3, 12, "off", 0),
        ],
    )
    def test_the_same_answers_by_chance(self, count, total, others, expected):
        """The rows are about another disease now, but each has the same "yes" or "no"."""
        texts = [(f"q {i}", "yes" if i % 4 < 2 else "no") for i in range(total)]
        before = sheet(*((i, *t, "Flu") for i, t in enumerate(texts, 1)))
        names = ("Measles" if i < count else "Flu" for i in range(total))
        now = sheet(*((i, *t, next(names)) for i, t in enumerate(texts, 1)))
        former = sheet(*((i, *t, "Flu") for i, t in enumerate(texts, 101)))
        off = [row.row_id for row in former] if others == "off" else ()
        if others == "Bia":
            for row in former:
                row.students = ["Bia"]
        rows = now if others == "gone" else now + former

        # If the former ones are still there, the user has hardly given the disease another
        # name. Regression: nobody asked.
        assert self.count(rows, notes_for(before), "Ana", off=off) == expected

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
    @pytest.mark.parametrize("concept", ["Heart", "Bia"])
    @pytest.mark.parametrize(("students", "expected"), [("Ana", 6), ("Ana, Bia", 0)])
    def test_a_student_has_copies_of_the_rows(
        self, students, concept, answer, expected
    ):
        """Before, Ana and Bia had the same ones. Now Bia has others, with new IDs."""
        former = [(*row, "Heart") for row in questions(range(1, 7))]
        rows = sheet(*former, students=students)
        copies = questions(range(1, 7), 101, answer=answer)
        rows += sheet(*((*row, concept) for row in copies), students="Bia")
        notes = notes_for(sheet(*former, students="Ana, Bia"))
        if (concept, answer) == ("Bia", "other"):
            # Neither the answer nor the concept is the same. So these are new cards.
            expected = 0

        # Regression: nobody told that Bia starts again with these questions.
        assert self.count(rows, notes) == expected

    @pytest.mark.parametrize(("answer", "expected"), [("a", 6), ("other", 0)])
    def test_copies_of_rows_that_are_switched_off(self, answer, expected):
        """With other answers, they may be other rows with the same questions."""
        former = sheet(*questions(range(1, 13)))
        copies = sheet(*questions(range(1, 7), 101, answer=answer))
        notes, off = notes_for(former), range(1, 13)

        assert self.count(former + copies, notes, off=off) == expected
        # Once these have notes, too, there is nothing to tell.
        assert self.count(former + copies, notes + notes_for(copies), off=off) == 0
        # The copies may also have the texts from before a correction.
        corrected = sheet(*questions(range(1, 13), answer="better"))
        assert self.count(corrected + copies, notes, off=off) == expected

    @pytest.mark.parametrize(
        ("before", "now", "expected"),
        [
            (["none"], ["none"], 4),
            (["rest", "diet", "rest"], ["rest", "diet", "rest"], 12),
            (["rest", "diet", "rest"], ["rest", "diet", "drugs"], 12),
            (["rest", "diet", "rest"], ["drugs", "drugs", "drugs"], 0),
        ],
    )
    def test_copies_for_the_exam(self, before, now, expected):
        """
        The rows of a unit that is over are switched off, and there again with another topic.
        Half of their answers do not tell which card they belong to. So these must be there as
        often as before. Only a single one may be another one now.
        """

        def unit(topic, treatments, first=1):
            texts = [
                (question, answer, topic)
                for i, treatment in enumerate(treatments)
                for question, answer in {
                    "Definition?": f"definition {i}",
                    "Cause?": f"cause {i}",
                    "Treatment?": treatment,
                    "Contagious?": ("yes", "no")[i % 2],
                }.items()
            ]
            return sheet(*((i, *text) for i, text in enumerate(texts, first)))

        former, others = unit("Unit 1", before), about("none", 50, answer="none")
        rows = former + others + unit("Exam", now, 101)
        notes = notes_for(former + others)

        # Regression: nobody told that these cards start again.
        assert self.count(rows, notes, off=range(1, 13)) == expected

    @pytest.mark.parametrize("count", [6, 12])
    def test_copies_of_half_of_the_rows(self, count):
        """The others only have the same answers. So most cards do not start again."""

        def rows(topic, count, first=1):
            texts = [("yes" if i % 2 else "no", topic) for i in range(count)]
            numbered = sheet(*((i, "True?", *t) for i, t in enumerate(texts, first)))
            for i, row in enumerate(numbered[:6]):
                row.row[cols.info_1] = f"info {i}"
            return [SheetRow(row.row) for row in numbered]

        now = rows("Unit 1", 12) + rows("Exam", count, 101)
        found = self.count(now, notes_for(rows("Unit 1", 12)), off=range(1, 13))
        assert found == (12 if count == 12 else 0)

    def test_the_next_unit_repeats_some_rows(self):
        """Its other rows have the same questions, and also partly the same answers."""

        def rows(topic, answers, first=1):
            texts = [("Definition?", answer, topic) for answer in answers]
            texts += [("True?", ("yes", "no")[i % 2], topic) for i in range(len(texts))]
            return sheet(*((i, *text) for i, text in enumerate(texts, first)))

        former = rows("Unit 1", "abcd")
        now = former + rows("Unit 2", "abcdefghijkl", 101)
        assert self.count(now, notes_for(former), off=range(1, 9)) == 0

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
        # Two rows with other questions do not tell where theirs are.
        others = sheet(*((i, f"other {i}") for i in range(len(texts))))
        assert self.count(others + new, notes) == 0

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

    def test_the_same_answers_for_each_concept(self):
        """The two in the next unit have those of the only one in the former unit."""

        def causes(name, first=1):
            rows = about("Asthma", first)
            return [SheetRow({**row.row, CONCEPT: name}) for row in rows]

        rows = causes("Asthma") + causes("Flu") + causes("Cold", 5)
        assert self.count(rows, notes_for(causes("Asthma"))) == 4

    @pytest.mark.parametrize("change", ["answers", "questions"])
    def test_another_name_of_the_former_rows(self, change):
        """The user has given it to them before the rows of the next unit came."""

        def rows(
            topic, *answers, questions=("Contagious?", "Chronic?", "Fatal?", "Rare?")
        ):
            texts = zip(questions, answers, strict=True)
            return sheet(*((i, *text, topic) for i, text in enumerate(texts)))

        answers = ("yes", "no", "no", "yes")
        new = (
            rows("Measles", "no", "yes", "yes", "no")
            if change == "answers"
            else rows(
                "Measles", *answers, questions=("Fever?", "Rash?", "Pain?", "Itch?")
            )
        )
        now, notes = rows("Influenza", *answers) + new, notes_for(rows("Flu", *answers))
        assert self.count(now, notes) == 4

    @pytest.mark.parametrize("concept", ["Heart", "Bia"])
    def test_another_student_has_the_rows_now(self, concept):
        """Ana gets others, which have the same IDs. The user may also change the concept."""
        former = [(*row, "Heart") for row in questions(range(1, 13))]
        theirs = [(*row[:3], concept) for row in former[:4]]
        rows = sheet(*theirs, students="Bia") + sheet(*former[4:])
        rows += sheet(*questions(range(1, 5), text="new", answer="new"))

        # Regression: nobody asked if the concept is another one, too.
        assert self.count(rows, notes_for(sheet(*former))) == 4

    @pytest.mark.parametrize("answers", ["true false", "arteries veins"])
    def test_one_of_few_answers(self, answers):
        """In a small spreadsheet, only one row may have it. That proves nothing."""

        def rows(texts, info, students="Ana"):
            return [
                SheetRow(
                    {
                        **sheet((i, "Which?", answers.split()[number]))[0].row,
                        cols.info_1: f"{info} {i}",
                        "STUDENTS": students,
                    }
                )
                for i, number in texts
            ]

        former = [(1, 0), (2, 1), (3, 1), (4, 0)]
        others = rows(former[1:], "former", "Caio")
        now = rows(former[:1], "former") + rows([(2, 1), (3, 1), (4, 1)], "new")

        # Regression: nobody asked before three of four notes got other cards.
        assert self.count(others + now, notes_for(rows(former, "former"))) == 3

    @pytest.mark.parametrize("students", ["Ana", "Bia"])
    @pytest.mark.parametrize("answers", [("yes", "no"), ("yes",)])
    def test_another_name_of_a_topic(self, students, answers):
        """The former version of each row is above it, or belongs to another student."""

        def rows(topic, **more):
            texts = ((i, answers[i % len(answers)]) for i in range(12))
            return sheet(*((i, f"q {i}", a, topic) for i, a in texts), **more)

        # If all have the same answer, it does not tell anything.
        expected = 12 if answers == ("yes",) else 0
        former, present = rows("Heart", students=students), rows("Cor")
        notes = notes_for(rows("Heart"))
        # Regression: the user was told that other rows have the IDs of these notes.
        assert self.count(former + present, notes) == expected
        # But if its topic is a third one, it tells no more than the present version.
        former = rows("Herz", students=students)
        assert self.count(former + present, notes) == 0

    def test_new_rows_and_another_name_of_the_topic(self):
        """The former rows are switched off. They still have the content of these notes."""
        former = [(i, f"q {i}", "yes", "Heart") for i in range(4)]
        rows = sheet(*((*row[:3], "Cor") for row in former))
        rows += sheet(*questions(range(4), 0, text="new"))

        assert self.count(rows, notes_for(sheet(*former))) == 4

    def test_the_same_answers_by_chance(self):
        """The other texts on the back tell that these notes are not of the present rows."""

        def rows(*names, number):
            """The concept is only a number, also of rows that got others."""
            made = lessons(*names, answer="true", info="{0} of {1}")
            return [SheetRow({**row.row, CONCEPT: f"Unit {number}"}) for row in made]

        former, new = rows("a", "b", number=2), rows("c", "d", number=3)

        # Regression: nobody asked before all notes got other cards.
        assert self.count(former + new, notes_for(rows("a", "b", number=1))) == 8

    def test_better_answers_for_one_student(self):
        """What the rows are about tells that they are still the same."""
        before = about("Asthma") + about("Gout", 5)
        rows = about("Asthma", answer="better") + about("Gout", 5, answer="better")
        others = about("Asthma", students="Bia") + about("Gout", 5, students="Bia")

        # Regression: the user was told that other rows have the IDs of these notes.
        assert self.count(others + rows, notes_for(before)) == 0

    def test_a_few_better_answers(self):
        """The texts on the back tell that the present rows are not other ones."""

        def rows(answer, numbers):
            texts = [(i, "Name one", f"{answer} {i}") for i in numbers]
            return [
                SheetRow({**row.row, cols.info_1: f"info {row.row_id}"})
                for row in sheet(*texts)
            ]

        former = rows("a", range(12))
        assert self.count(former + rows("better", range(4)), notes_for(former)) == 0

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

    @pytest.mark.parametrize(
        ("students", "unit", "expected"),
        [("Bia", "Unit 2", False), ("Bia", "Unit 1", True), ("Ana", "Unit 2", True)],
    )
    def test_the_same_answers_about_something_else(self, students, unit, expected):
        """If they are for the same student, perhaps the unit only has another name now."""
        words = questions(range(1, 7))
        rows = sheet(*((*word, unit) for word in words), students=students)
        notes = notes_for(sheet(*((*word, "Unit 1") for word in words)))

        # Regression: the user was asked before three rows of another unit were deleted.
        assert self.check(rows, [], notes) == expected


class TestOfOtherRows:
    """Notes that the user kept when their rows were gone. Now other rows may have the IDs."""

    @staticmethod
    def count(notes, rows, others=()):
        """
        Args:
            notes: What the notes have.
            rows: What the rows with their IDs have now.
            others: More rows of the spreadsheet.
        """
        identities = Identities(
            [enumerate_contents([*rows, *others])], [enumerate_contents(notes)]
        )
        pairs = enumerate(zip(notes, rows, strict=True))
        found = of_other_rows(
            identities, ((i, note.content, row.content) for i, (note, row) in pairs)
        )
        assert found <= {*range(len(notes))}
        return len(found)

    def test_the_rows_are_back(self):
        notes = sheet(*questions(range(5))) + about("Heart") + lessons("a", "b")
        assert self.count(notes, notes) == 0

    def test_other_questions(self):
        former, new = (sheet(*questions(range(5), text=text)) for text in ("q", "new"))

        assert self.count(former, new) == 5
        assert self.count(former, former[:2] + new[2:]) == 3

    def test_a_better_answer_next_to_another_question(self):
        """Without a concept, the one does not tell anything about the other."""
        notes = sheet((1, "Is the earth flat?", "yes"), (2, "q", "a"))
        rows = sheet((1, "Is the earth flat?", "no"), (2, "new", "b"))

        assert self.count(notes, rows) == 1

    @pytest.mark.parametrize(
        ("question", "concept"), [("Definition?", ""), ("Definition?", "Heart")]
    )
    @pytest.mark.parametrize(("count", "expected"), [(3, 0), (4, 4), (6, 6)])
    def test_other_answers(self, question, concept, count, expected):
        """If most are the same, the others were corrected. Or else these are other cards."""
        notes = sheet(*((i, question, f"a {i}", concept) for i in range(6)))
        rows = sheet(*((i, question, f"b {i}", concept) for i in range(count)))

        assert self.count(notes, rows + notes[count:]) == expected

    def test_an_explanation_instead_of_yes_or_no(self):
        """For most notes, this is another card."""
        notes = sheet(*((i, "Contagious?", "yes", f"thing {i}") for i in range(6)))
        rows = sheet(*((i, "Contagious?", f"a {i}", f"thing {i}") for i in range(6)))

        assert self.count(notes, rows[:3] + notes[3:]) == 0
        assert self.count(notes, rows[:4] + notes[4:]) == 4

    def test_better_answers_about_the_same_concept(self):
        """Each note goes on if most with its question do, or most about its concept."""

        def answers(definitions, causes):
            texts = [("Definition?", text) for text in definitions]
            texts += [("Cause?", text) for text in causes]
            concepts = [f"thing {i}" for i in range(4)] * 2
            pairs = enumerate(zip(texts, concepts, strict=True))
            return sheet(*((i, *text, concept) for i, (text, concept) in pairs))

        # Nothing tells that about the first definition. But most causes are the same.
        notes, rows = answers("abcd", "efgh"), answers("wxyd", "zfgh")
        assert self.count(notes, rows) == 1

    def test_better_answers_next_to_clozes(self):
        """If the clozes are the same, this is the same card."""
        texts = ("{{c1::The heart}} pumps blood", "The heart pumps {{c1::blood}}")
        notes, rows = (
            sheet(*((i, text, f"{answer} {i}") for i, text in enumerate(texts)))
            for answer in ("old", "new")
        )

        assert self.count(notes, rows) == 0

    @pytest.mark.parametrize(("count", "expected"), [(2, 0), (3, 3)])
    def test_better_answers_about_a_concept(self, count, expected):
        """The other notes about the same tell whether it only is a number."""
        both = lessons("a", "b")
        notes, others = both[:4], both[4:]
        rows = lessons("new")[:count] + notes[count:]

        # Regression: these notes got the answers of a new lesson with the same number.
        assert self.count(notes, rows, others) == expected
        # If no other row has the question, it is enough.
        assert self.count(notes, rows) == 0

    def test_yes_or_no_about_a_concept(self):
        """That these answers are the same does not tell that it is the former concept."""

        def lesson(number, *answers):
            texts = zip(("Contagious?", "Chronic?", "Cure?"), answers, strict=True)
            numbered = enumerate(texts, 10 * number)
            return sheet(*((i, *text, f"Lesson {number}") for i, text in numbered))

        notes, others = lesson(1, "yes", "no", "a"), lesson(2, "no", "yes", "b")
        assert self.count(notes, lesson(1, "yes", "no", "c"), others) == 1
        assert self.count(notes, lesson(1, "yes", "yes", "a"), others) == 0

    def test_several_rows_with_a_question_about_a_concept(self):
        """The other notes about it do not tell which one of them a note comes from."""
        examples = sheet(*((i, "Example?", f"a {i}", "Heart") for i in range(3)))
        notes, rows = about("Heart") + examples[:1], about("Heart") + examples[1:2]

        assert self.count(notes, rows, examples[2:]) == 1
        # If there is just one, the user has corrected its answer.
        assert self.count(notes, rows) == 0

    @pytest.mark.parametrize(("count", "expected"), [(2, 1), (3, 3)])
    def test_only_the_notes_have_the_same_question(self, count, expected):
        """Two may come from one row that has had two IDs, and another concept. More do not."""
        notes = nouns(["der Tisch", "der Baum", "der Hund"][:count])
        rows = nouns(["der Vogel"]) + sheet(*questions(range(1, count), 2))

        # Regression: the reviews of a kept note went on with another noun.
        assert self.count(notes, rows) == expected

    def test_only_one_row_has_the_same_question(self):
        """It has the number of a former lesson."""
        notes = sheet(*((i, "Cause?", "virus", f"Lesson {i}") for i in range(3)))
        rows = sheet((0, "Cause?", "bacteria", "Lesson 0"), *questions(range(2)))

        assert self.count(notes, rows) == 3

    def test_only_one_row_has_the_same_answer(self):
        """Several notes had it, so it does not tell which one of them this is."""
        causes = {"Flu": "virus", "Measles": "virus", "Mumps": "virus", "Gout": "acid"}
        texts = enumerate(causes.items(), 1)
        notes = sheet(*((i, "Cause?", cause, name) for i, (name, cause) in texts))
        rows = sheet((1, "Cause?", "virus", "Rubella"), *questions(range(2), 2))

        assert self.count(notes, rows + notes[3:]) == 3

    @pytest.mark.parametrize("others", [["Cold"], []])
    def test_the_next_concept_has_the_same_answers(self, others):
        """If other rows ask this, too, it is another one, or else it may be the same one."""
        notes = about("Influenza")
        rows = [SheetRow({**row.row, CONCEPT: "Influenza B"}) for row in notes]
        rest = [row for name in others for row in about(name, 5)]

        # Regression: the reviews of the kept notes went on with it.
        assert self.count(notes, rows, rest) == 4 * len(others)

    @pytest.mark.parametrize("info", ["", "Slides of lesson {2}"])
    @pytest.mark.parametrize(
        ("former", "names"), [("abcdef", "ghijkl"), ("abcabc", "defefd")]
    )
    def test_the_next_course(self, former, names, info):
        """Its lessons have the same numbers, perhaps also on the back."""
        notes, rows = lessons(*former, info=info), lessons(*names, info=info)

        # Regression: with the number on the back, or if several lessons had the same answers,
        # the kept notes got those of the next course.
        assert self.count(notes, rows) == 24
        # If just a few answers are others, the user has corrected them.
        assert self.count(notes, rows[:8] + notes[8:]) == 0

    @pytest.mark.parametrize("info", ["", "Card {}"])
    def test_yes_or_no_in_the_next_course(self, info):
        """This does not tell whether it is the former lesson, but the other rows do."""

        def course(name, contagious):
            texts = {"Definition?": "{0} {1}", "Contagious?": "{2}"}
            numbered = enumerate(
                (question, text.format(name, lesson, answer), f"Lesson {lesson}")
                for lesson, answer in enumerate(contagious, 1)
                for question, text in texts.items()
            )
            rows = [(sheet((i, *row))[0], info.format(i)) for i, row in numbered]
            return [SheetRow({**row.row, cols.info_1: text}) for row, text in rows]

        notes = course("a", ["yes", "no", "yes", "no", "yes", "no"])
        answers = ["yes", "no", "yes", "no", "no", "yes"]

        # Regression: the two notes with the other answer went on with it, because most have
        # the same one. If they have it, they may go on: nothing in them changes.
        assert self.count(notes, course("b", answers)) == 6 + 2
        # But if the lessons are the former ones, the user has corrected it.
        assert self.count(notes, course("a", answers)) == 0

    @pytest.mark.parametrize(
        ("answers", "count", "expected"),
        [(("yes", "no"), 8, 0), (("yes", "no"), 7, 7), (("a", "b", "c"), 2, 0)],
    )
    def test_another_name_of_the_topic(self, answers, count, expected):
        """An answer that several rows have only tells that together with many others."""
        texts = [(i, f"q {i}", answers[i % len(answers)]) for i in range(count)]
        notes, rows = (sheet(*((*t, topic) for t in texts)) for topic in ("old", "new"))

        # Regression: they stayed next to the new notes of their rows.
        assert self.count(notes, rows) == expected
        # With other answers, they are other cards.
        others = sheet(*((*text[:2], "other", "new") for text in texts))
        assert self.count(notes, others) == count

    @pytest.mark.parametrize(("count", "expected"), [(7, 7), (8, 0)])
    def test_another_name_of_a_unit(self, count, expected):
        """All rows ask the same about the same topic."""
        notes, rows = (
            sheet(*((i, "Example?", f"a {i}", topic) for i in range(count)))
            for topic in ("old", "new")
        )

        # Regression: they stayed next to the new notes of their rows.
        assert self.count(notes, rows) == expected

    @pytest.mark.parametrize(
        ("answers", "same", "expected"),
        [
            ("abcd", 4, 0),
            # A few of them may be the same by chance, or because there are only a few.
            ("abcd", 3, 4),
            ("ab", 2, 2),
            ("aabb", 4, 4),
            (["yes", "no", "a", "b"], 4, 4),
            ("abcabcabcabc", 12, 0),
            ("abcabcabcabc", 11, 0),
            ("abcabcabcabc", 10, 12),
        ],
    )
    def test_other_names_of_the_concepts(self, answers, same, expected):
        """All rows have the same question."""
        notes, rows = (
            sheet(*((i, "Treatment?", a, f"{name} {i}") for i, a in enumerate(answers)))
            for name in ("old", "new")
        )
        others = sheet(*((i, "Treatment?", f"x {i}", f"new {i}") for i in range(12)))

        now = rows[:same] + others[same : len(rows)]
        assert self.count(notes, now) == expected
        # If they have another question, too, they are other cards.
        causes = [SheetRow({**row.row, QUESTION: "Cause?"}) for row in now]
        assert self.count(notes, causes, others) == len(notes)

    @pytest.mark.parametrize(
        ("question", "names"),
        [("Treatment?", ("thing", "thing")), ("What cures {}?", ("old", "new"))],
    )
    def test_one_row_about_another_concept(self, question, names):
        """All others are back, or only the topic of their own questions has another name."""
        notes, rows = (
            sheet(
                *((i, question.format(i), f"a {i}", f"{name} {i}") for i in range(20)),
                (20, "Treatment?", answer, answer),
            )
            for name, answer in zip(names, ("rest", "surgery"), strict=True)
        )
        others = sheet((21, "Treatment?", "diet", "Obesity"))

        assert self.count(notes, rows, others) == 1


def enumerate_rows(question, answers):
    return [(i, question, answer) for i, answer in enumerate(answers)]


def enumerate_contents(rows):
    """Tells the rows of a group for ``Identities`` apart."""
    return [*enumerate(row.content for row in rows)]
