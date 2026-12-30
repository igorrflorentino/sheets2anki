"""From the TSV export of a spreadsheet to rows, metrics and tags."""

import unicodedata
from pathlib import Path

import pytest

from src import templates_and_definitions as cols
from src.remote_deck import RemoteDeck
from src.remote_deck import build_remote_deck_from_tsv
from src.remote_deck import clean_tag_text
from src.remote_deck import create_tags_from_fields
from src.remote_deck import getRemoteDeck
from src.remote_deck import has_reverse
from src.remote_deck import is_marked_for_sync
from src.remote_deck import parse_tsv_data
from src.remote_deck import row_students
from src.sheet_url import RemoteDeckError

pytestmark = pytest.mark.unit

HEAD = "ID\tQUESTION\tANSWER"


def rows_of(*lines, head=HEAD, separator="\n"):
    return parse_tsv_data(separator.join([head, *lines]))["rows"]


class TestQuotationMarks:
    """Google Sheets does not quote TSV cells, so a quotation mark is ordinary text."""

    def test_an_unfinished_quotation_keeps_the_following_rows(self):
        """It used to swallow them, and the sync then deleted their notes."""
        rows = rows_of('1\t"unfinished\ta', "2\tq\ta", "3\tq\ta")

        assert rows == [["1", '"unfinished', "a"], ["2", "q", "a"], ["3", "q", "a"]]

    def test_quotations_are_kept(self):
        rows = rows_of('1\t"Carpe diem"\tHorace said "seize"', '2\t""\t"')

        assert rows == [
            ["1", '"Carpe diem"', 'Horace said "seize"'],
            ["2", '""', '"'],
        ]

    def test_a_quoted_file_is_recognized(self):
        """The format other programs write when a cell contains tabs or line breaks."""
        rows = rows_of('1\t"two\nlines"\t"a\tb"', '2\tsay ""hi""\tx')

        assert rows[0] == ["1", "two\nlines", "a\tb"]

    def test_text_that_fits_neither_format_is_read_line_by_line(self):
        rows = rows_of('1\t"open\ta', "2\tq", "3\tq\ta")

        assert rows == [["1", '"open', "a"], ["2", "q"], ["3", "q", "a"]]


class TestParsing:
    def test_line_ends_of_windows(self):
        assert rows_of("1\tq\ta", "2\tq\tb", separator="\r\n") == [
            ["1", "q", "a"],
            ["2", "q", "b"],
        ]

    def test_characters_anki_changes(self):
        """They would make a note look changed in every sync."""
        rows = rows_of("1\tcafe\u0301\x0b\x1f\ta\x00b")

        assert rows == [["1", "caf\u00e9", "ab"]]

    def test_an_empty_first_header_keeps_the_columns_aligned(self):
        parsed = parse_tsv_data(f"\ufeff\t{HEAD}\nnote\t1\tq\ta\n")

        assert parsed["headers"] == ["", "ID", "QUESTION", "ANSWER"]
        deck = build_remote_deck_from_tsv(parsed, "url")
        assert deck.notes == [{"ID": "1", "QUESTION": "q", "ANSWER": "a"}]

    def test_headers_are_trimmed(self):
        assert parse_tsv_data(" ID \tQUESTION\t ANSWER")["headers"] == HEAD.split("\t")

    @pytest.mark.parametrize("text", ["", "  \n ", "\ufeff"])
    def test_no_data(self, text):
        with pytest.raises(RemoteDeckError, match="empty"):
            parse_tsv_data(text)

    def test_missing_columns_are_named(self):
        with pytest.raises(RemoteDeckError, match=r"\['ID', 'ANSWER'\]"):
            parse_tsv_data("QUESTION\tid\nq\t1")


class TestRows:
    @pytest.mark.parametrize("value", ["TRUE", " true ", "1", "Sim", "VERDADEIRO"])
    def test_marked_for_sync(self, value):
        assert is_marked_for_sync({"SYNC": value})

    @pytest.mark.parametrize("row", [{}, {"SYNC": ""}, {"SYNC": "FALSO"}])
    def test_not_marked_for_sync(self, row):
        assert not is_marked_for_sync(row)

    @pytest.mark.parametrize(
        ("cell", "expected"),
        [
            ("Ana, Bia ,Ana,,", ["Ana", "Bia"]),
            ("Ana - Silva", ["Ana - Silva"]),
            (" , ", [cols.DEFAULT_STUDENT]),
        ],
    )
    def test_students(self, cell, expected):
        assert row_students({"STUDENTS": cell}) == expected

    def test_reverse(self):
        assert has_reverse({"REVERSE": "x"})
        assert not has_reverse({"REVERSE": "  "})
        assert not has_reverse({})


class TestMetrics:
    HEADERS = ("ID", "QUESTION", "ANSWER", "SYNC", "STUDENTS", "REVERSE")

    def build(self, *rows):
        parsed = {"headers": list(self.HEADERS), "rows": [list(row) for row in rows]}
        return build_remote_deck_from_tsv(parsed, "url")

    def test_every_metric(self):
        deck = self.build(
            ("1", "q", "a", "true", "Ana, Bia", "rev"),
            ("1", "q", "a", "false", "Ana"),
            ("2", "q", "a", "true"),
            ("", "lost row", "a", "true", "Ana"),
            ("", "", "", "false"),
            ("  ", "", "", ""),
        )

        assert deck.get_statistics() == {
            "total_table_lines": 6,
            "valid_note_lines": 3,
            "invalid_note_lines": 1,
            "ignored_ghost_rows": 2,
            "sync_marked_lines": 2,
            # Regression: the row that is not marked for sync was counted, too.
            "total_potential_anki_notes": 5,
            "potential_student_notes": 4,
            "potential_missing_students_notes": 1,
            "unique_students_count": 2,
            "notes_per_student": {"Ana": 2, "Bia": 2, cols.DEFAULT_STUDENT: 1},
        }
        assert deck.duplicate_ids == ["1"]
        assert len(deck.notes) == 4

    def test_students_only_in_rows_that_are_not_synchronized(self):
        deck = self.build(("1", "q", "a", "false", "Ana"), ("2", "q", "a", "", "Bia"))

        metrics = deck.get_statistics()

        assert metrics["valid_note_lines"] == 2
        assert metrics["total_potential_anki_notes"] == 0
        assert metrics["unique_students_count"] == 0
        assert metrics["notes_per_student"] == {}

    def test_only_rows_to_synchronize_get_tags(self):
        deck = self.build(("1", "q", "a", "true"), ("2", "q", "a", "false"))

        assert "sheets2anki" in deck.notes[0]["tags"]
        assert "tags" not in deck.notes[1]

    def test_an_empty_row_is_nothing(self):
        deck = RemoteDeck()
        deck.add_note({})

        assert deck.get_statistics()["total_table_lines"] == 0


class TestSource:
    """Whether notes in Anki come from a spreadsheet, or from one of the same title."""

    @pytest.fixture
    def sheet(self, remote_deck):
        return remote_deck(
            ["1", "What is  a cell?"],
            ["2", "The {{c1::nucleus::center}} has <b>DNA</b>"],
            ["a_b", "x"],
            ["", "no id"],
        )

    @pytest.mark.parametrize(
        "notes",
        [
            [("Ana_1", "What is a cell?")],
            # Very old versions used the row id alone.
            [("1", "What is a cell?"), ("a_b", "x")],
            # The reverse note of a row with a cloze has it without the markup.
            [("Ana_2_REV", "The nucleus has <b>DNA</b>")],
            [("Ana_a_b", "x"), ("[MISSING_STUDENT]_a_b", "x")],
            # Rows change, and some are deleted.
            [("Ana_1", "What is a cell?"), ("Ana_2", "changed")],
            [("Ana_1", "What is a cell?"), ("Ana_9", "deleted")],
            # Only one question changed, although two notes have it.
            [("Ana_1", "What is a cell?"), ("Ana_2", "old"), ("Ana_2_REV", "old")],
            [
                ("Ana_1", "What is a cell?"),
                ("Ana_2", "The {{c1::old}} one"),
                ("Ana_2_REV", "The old one"),
            ],
            # The user made the others by hand.
            [("Ana_1", "What is a cell?"), ("mine", "x"), ("77", "y"), ("", "z")],
        ],
    )
    def test_notes_from_it(self, sheet, notes):
        assert sheet.is_source_of(notes)
        assert sheet.is_source_of(iter(notes))

    @pytest.mark.parametrize(
        "notes",
        [
            [],
            [("mine", "What is a cell?")],
            [("Ana_1", "What is an atom?")],
            [("Ana_2", "What is a cell?")],
            [("Ana_9", "What is a cell?")],
            [("", "no id")],
            [("Ana_1", "What is a cell?"), ("Ana_2", "x"), ("Ana_3", "y")],
        ],
    )
    def test_notes_from_elsewhere(self, sheet, notes):
        assert not sheet.is_source_of(notes)

    @pytest.mark.parametrize(
        ("count", "still_there", "is_right_tab", "expected"),
        [
            # If there are only a few, the user may have rewritten all of them.
            (9, 0, True, False),
            (10, 0, True, True),
            # Each tab may begin with the same example.
            (10, 1, True, True),
            (10, 2, True, False),
            (20, 2, True, False),
            (21, 2, True, True),
            # But if the link names no tab, another one may be the first one now.
            (2, 0, False, False),
            (3, 0, False, True),
            (3, 1, False, False),
            (4, 1, False, True),
            (9, 1, False, True),
            (9, 2, False, False),
        ],
    )
    def test_most_questions_are_others(
        self, remote_deck, count, still_there, is_right_tab, expected
    ):
        sheet = remote_deck(*([str(i), f"q{i}"] for i in range(count)))
        notes = [
            (f"Ana_{i}{suffix}", f"q{i}" if i < still_there else f"x{i}")
            for i in range(count)
            for suffix in ("", "_REV")
        ]

        notes.append(("by hand", "x"))
        assert sheet.is_unrelated_to(notes, is_right_tab) == expected

    @pytest.mark.parametrize(("count", "is_right_tab"), [(5, True), (2, False)])
    def test_few_questions_of_many_students(self, remote_deck, count, is_right_tab):
        """Each one counts once."""
        sheet = remote_deck(*([str(i), f"q{i}"] for i in range(count)))
        notes = [
            (f"{who}_{i}", f"x{i}") for who in ("Ana", "Bia") for i in range(count)
        ]

        assert not sheet.is_unrelated_to(notes, is_right_tab)

    @pytest.mark.parametrize(
        ("left", "new", "expected"),
        [(0, 0, False), (0, 1, True), (2, 0, False), (2, 1, True), (3, 1, False)],
    )
    def test_whether_the_rows_were_replaced(self, remote_deck, left, new, expected):
        """A few of 30 questions may be left. But if no row is new, the user deleted them."""
        rows = [[str(i), f"q{i}"] for i in range(left)]
        sheet = remote_deck(*rows, *([str(100 + i), "new"] for i in range(new)))
        notes = [(f"{who}_{i}", f"q{i}") for who in ("Ana", "Bia") for i in range(30)]

        assert sheet.has_other_rows_than([*notes, ("by hand", "x")]) == expected

    @pytest.mark.parametrize(
        ("still_there", "with_other_ids", "expected"),
        [(0, 0, True), (1, 8, True), (2, 0, False), (0, 9, True), (0, 10, False)],
    )
    def test_whether_it_is_another_tab(
        self, remote_deck, still_there, with_other_ids, expected
    ):
        """The user may have numbered the rows again. But other tabs may repeat questions."""
        numbers = {i: i for i in range(still_there)}
        numbers |= {100 + i: 10 + i for i in range(with_other_ids)}
        sheet = remote_deck(
            *([str(i), f"q{n}"] for i, n in numbers.items()), ["99", "x"]
        )
        notes = [(f"Ana_{i}{end}", f"q{i}") for i in range(20) for end in ("", "_REV")]

        assert sheet.has_other_questions([*notes, ("by hand", "q")]) == expected

    @pytest.mark.parametrize(
        ("left", "with_other_ids", "others", "expected"),
        [
            (0, 0, 1, True),
            (0, 0, 0, False),
            # As many rows come from both.
            (4, 0, 4, False),
            (4, 0, 5, True),
            # At least half of them are left, whatever ID they have now.
            (5, 0, 20, False),
            (0, 5, 20, False),
            (0, 4, 20, True),
            (2, 3, 20, False),
        ],
    )
    def test_which_of_two_decks_fits(
        self, remote_deck, left, with_other_ids, others, expected
    ):
        """The present one has 10 questions."""
        questions = {i: f"q{i}" for i in range(left)}
        questions |= {100 + i: f"q{left + i}" for i in range(with_other_ids)}
        questions |= {200 + i: f"other {i}" for i in range(others)}
        sheet = remote_deck(*([str(i), q] for i, q in questions.items()), ["99", "x"])
        notes = [(f"Ana_{i}{end}", f"q{i}") for i in range(10) for end in ("", "_REV")]
        of_the_other = [(f"Ana_{200 + i}", f"other {i}") for i in range(20)]

        assert sheet.is_rather_source_of(of_the_other, iter(notes)) == expected
        # If nothing in the present one comes from a row, any row of the other one counts.
        assert sheet.is_rather_source_of(of_the_other, [("by hand", "x")]) == (
            others > 0
        )

    @pytest.mark.parametrize(("count", "expected"), [(3, False), (4, True)])
    def test_whether_a_small_deck_is_another_tab(self, remote_deck, count, expected):
        """One question may be in all tabs, but one of three may also be left."""
        sheet = remote_deck(["0", "q0"], *([str(i), "x"] for i in range(1, count)))

        notes = [(f"Ana_{i}", f"q{i}") for i in range(count)]
        assert sheet.has_other_questions(notes) == expected

    @pytest.mark.parametrize("notes", [[], [("by hand", "q")]])
    def test_nothing_tells_whether_it_is_another_tab(self, sheet, notes):
        assert not sheet.has_other_questions(notes)

    @pytest.mark.parametrize(
        ("questions", "rows", "expected"),
        [
            # There is a new row at the top, or in the middle, and all have new numbers.
            (range(12), ["new", *range(12)], range(12)),
            (range(12), [0, 1, "new", *range(2, 12)], range(2, 12)),
            # A few are enough, but not one or two.
            (range(12), [*range(9), "new", 9, 10, 11], range(9, 12)),
            (range(12), [*range(10), "new", 10, 11], []),
            (range(3), ["new", *range(3)], range(3)),
            (range(2), ["new", *range(2)], []),
            # That there is a row without a question tells nothing.
            ([0, 1, ""], ["new", 0, 1, ""], []),
            # The first of two rows with the same question was corrected.
            ([*range(12)] * 2, [*range(20, 32), *range(12)], []),
            (["same"] * 12, [*range(12), *["same"] * 12], []),
            ([""] * 12, [*range(12), *[""] * 12], []),
            (range(12), range(20, 32), []),
            ([], range(12), []),
        ],
        ids=lambda value: None if isinstance(value, range) else str(value)[:12],
    )
    def test_rows_that_were_numbered_again(
        self, remote_deck, questions, rows, expected
    ):
        sheet = remote_deck(*([str(i), str(q)] for i, q in enumerate(rows)))
        notes = [
            (f"{name}_{i}{suffix}", f" {question}", "")
            for i, question in enumerate(questions)
            for name, suffix in (("Ana", ""), ("Ana", "_REV"), ("Bia", ""))
        ]

        assert sheet.renumbered(iter(notes), [], []) == 3 * len(expected)
        # No matter whether there are rows with their IDs now
        wanted = [(name, str(q), "") for q in rows for name in ("Ana", "Bia")]
        assert sheet.renumbered([], iter(notes), wanted) == 3 * len(expected)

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
    def test_rows_with_the_same_question(
        self, remote_deck, question, answers, expected
    ):
        """The front of the card also shows the concept, and only the answer tells which it is."""
        rows = [[str(i), question, str(a)] for i, a in enumerate(answers)]
        sheet = remote_deck(*rows, ["99", "other", "1"])
        before = [0, 1, 2, 3, *range(4)] if answers[4] == 0 else range(12)
        notes = [(f"Ana_{i}", f"{question} ", f" {a}") for i, a in enumerate(before)]

        # Regression: nobody noticed that all have other IDs.
        assert sheet.renumbered(iter(notes), [], []) == expected
        wanted = [("Ana", question, str(answer)) for answer in answers]
        assert sheet.renumbered([], iter(notes), wanted) == expected
        assert sheet.renumbered([], iter(notes), [("Bia", question, "1")]) == 0

    @pytest.mark.parametrize(
        ("wanted", "expected"),
        [
            ([("Ana", 0), ("Ana", 1)], 6),
            ([("ANA", 5)], 6),
            # The rows with these questions are for another student, or not synchronized.
            ([("Ana", 6), ("Bia", 0)], 0),
            ([], 0),
        ],
    )
    def test_the_same_questions_for_another_student(
        self, remote_deck, wanted, expected
    ):
        """The rows of one may have the questions of those that were deleted."""
        sheet = remote_deck(*([str(20 + i), f"q{i}"] for i in range(12)))
        notes = [(f"Ana_{i}", f"q{i}", "") for i in range(6)]
        notes += [(f"Bia_{20 + i}", f"q{i}", "") for i in range(12)]
        wanted = [(who, f"q {i}", "") for who, i in wanted]

        assert sheet.renumbered(notes[6:], notes[:6], wanted) == expected

    def test_notes_that_stay_tell_that_the_rows_have_other_ids(self, remote_deck):
        """If one row is new, only one of them gets another text now."""
        sheet = remote_deck(*([str(i), f"q{i - 1}"] for i in range(12)))
        notes = [(f"Ana_{i}", f"q{i}", "a") for i in range(11)]

        assert sheet.renumbered(notes[:1], notes[1:], []) == 11
        assert sheet.renumbered(notes[:1], notes[1:3], []) == 3
        assert sheet.renumbered(notes[:1], notes[1:2], []) == 0

    @pytest.mark.parametrize(
        ("questions", "expected"),
        [
            (["old 1", "old 2", "old 3"], 6),
            (["old 1", "old 2", "gone"], 0),
            # The same one several times tells no more than once.
            (["old 1", "old 2", "same", "same", "same"], 10),
            (["old 1", "same", "same", "same"], 0),
        ],
    )
    def test_other_rows_with_the_same_ids(self, remote_deck, questions, expected):
        rows = [[str(i), q, "a"] for i, q in enumerate(questions) if q != "gone"]
        new = [[str(i), f"new {i}", "a"] for i in range(len(questions))]
        notes = [
            (f"Ana_{i}{suffix}", f" {question}", "a")
            for i, question in enumerate(questions)
            for suffix in ("", "_REV")
        ]

        assert remote_deck(*rows, *new).beside_their_rows(iter(notes)) == expected
        # The order of the rows does not matter, but there must be some with the same ID.
        assert remote_deck(*new, *rows).beside_their_rows(iter(notes)) == expected
        assert remote_deck(*rows).beside_their_rows(iter(notes)) == 0

    def test_what_tells_questions_apart(self, remote_deck):
        sheet = remote_deck(
            ["1", "Definition ?", " a  b"],
            ["2", "{{c1::Definition?}}", ""],
            ["3", "q", "a"],
            ["3", "q", "b"],
            ["4", "", "a"],
            ["", "q", "without an ID"],
        )

        assert sheet.identities() == {
            "1": {"Definition?\nab"},
            "2": {"Definition?"},
            "3": {"q"},
            "4": {""},
        }
        assert sheet.identity("Definition?", "other") == "Definition?\nother"
        assert sheet.identity("unknown", "a") == "unknown"
        sheet = remote_deck(["1", "", "a"], ["2", "", ""], ["3", "", "c"])
        assert sheet.identities() == {"1": {"\na"}, "2": {""}, "3": {"\nc"}}

    @pytest.mark.parametrize(
        ("notes", "similarity"),
        [
            ([("Ana_1", "q"), ("Bia_1", "q"), ("Ana_2", "r"), ("Ana_2_REV", "r")], 1),
            ([("Ana_1", "{{c1::q}}"), ("Bia_1", "q"), ("Ana_2", "r")], 3 / 4),
            ([("Ana_1", "q"), ("Ana_1", "other"), ("Ana_3", "q"), ("mine", "")], 1 / 7),
            ([("Bia_2", "r"), ("Ana_1_REV", "q")], 0),
            ([], 0),
        ],
    )
    def test_similarity(self, remote_deck, notes, similarity):
        rows = (
            ["1", "q", "a", "true", "Ana, Bia"],
            ["2", "r", "a", "true", "Ana", "x"],
        )
        headers = ("ID", "QUESTION", "ANSWER", "SYNC", "STUDENTS", "REVERSE")
        sheet = remote_deck(*rows, ["", "no id", "", "true", "Ana"], headers=headers)

        assert sheet.similarity(iter(notes)) == similarity

    def test_similarity_of_nothing(self, remote_deck):
        assert remote_deck().similarity([]) == 0


class TestTags:
    def test_every_branch(self):
        tags = create_tags_from_fields(
            {
                "IMPORTANCE": "High",
                "TOPIC": "Cell: Biology",
                "SUBTOPIC": "A;B",
                "CONCEPT": "",
                "BOARDS": "ENEM, Fuvest,",
                "LAST YEAR IN EXAM": "2024",
                "CAREERS": "Medicine",
                "OTHER TAGS": "one; two; ONE",
            }
        )

        assert tags == [
            "sheets2anki",
            "sheets2anki::topics::cell__biology::a_b::[missing_concept]",
            "sheets2anki::concepts::[missing_concept]",
            "sheets2anki::importance::high",
            "sheets2anki::boards::enem",
            "sheets2anki::boards::fuvest",
            "sheets2anki::years::2024",
            "sheets2anki::careers::medicine",
            "sheets2anki::other_tags::one",
            "sheets2anki::other_tags::two",
        ]

    def test_other_tags_with_commas_may_contain_semicolons(self):
        tags = create_tags_from_fields({"OTHER TAGS": "a;b, c"})

        assert tags[-2:] == [
            "sheets2anki::other_tags::a_b",
            "sheets2anki::other_tags::c",
        ]

    @pytest.mark.parametrize(
        ("text", "tag"),
        [
            (" São Paulo ", "são_paulo"),
            ("C++ (advanced)", "c_advanced"),
            ("!?", ""),
            ("[x] a-b", "[x]_a-b"),
        ],
    )
    def test_tag_text(self, text, tag):
        assert clean_tag_text(text) == tag


def test_accents_have_one_form_everywhere():
    decomposed = unicodedata.normalize("NFD", "ação")
    deck = build_remote_deck_from_tsv(
        parse_tsv_data(f"ID\tQUESTION\tANSWER\tSYNC\tTOPIC\n1\tq\ta\t1\t{decomposed}"),
        "url",
    )

    assert deck.notes[0]["TOPIC"] == "ação"
    assert "sheets2anki::topics::ação" in deck.notes[0]["tags"][1]


def test_download_and_parse(web):
    url = web.sheet("S1", [("ID", "QUESTION", "ANSWER"), ("1", "q", "a")])

    deck = getRemoteDeck(url)

    assert (deck.url, deck.valid_note_lines) == (url, 1)


def test_the_sample_spreadsheet():
    """People start from this file, so the add-on should understand all of it."""
    sample = Path(__file__).parent.parent / "sample data" / "sample_sheet.tsv"
    data = parse_tsv_data(sample.read_text(encoding="utf-8"))
    deck = build_remote_deck_from_tsv(data, "url")

    assert set(data["headers"]) <= set(cols.ALL_AVAILABLE_COLUMNS)
    assert deck.valid_note_lines == len(data["rows"]) == 10
    assert deck.sync_marked_lines == 6
    # The only row of "Mary" is not marked for sync.
    assert deck.unique_students == {"John", "Peter", "Belle"}
    # Regression: the last columns of a row were in the wrong place.
    assert {len(row) for row in data["rows"]} == {len(data["headers"])}
    assert all(row[cols.tags_2].isdigit() for row in deck.notes)
    tags = create_tags_from_fields(deck.notes[-1])
    assert tags[-2:] == [
        "sheets2anki::other_tags::france",
        "sheets2anki::other_tags::geography",
    ]
