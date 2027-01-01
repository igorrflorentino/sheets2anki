"""What a sync does to the notes of a real collection."""

import copy
import random
import unicodedata

import pytest

from src import config_manager
from src import note_sync
from src import templates_and_definitions as cols
from src.naming import BASIC
from src.naming import CLOZE
from src.naming import REVERSE
from src.note_sync import KeyParts
from src.note_sync import is_mass_deletion
from src.note_sync import split_key
from tests.conftest import FULL
from tests.conftest import HEADERS
from tests.conftest import counts
from tests.conftest import without_marks

pytestmark = pytest.mark.integration


def kind_of_type(col, note_type_id):
    return col.models.get(note_type_id)["name"].rsplit(" - ", 1)[1]


def kind_of(note):
    return kind_of_type(note.col, note.mid)


def deck_names(col, note):
    return {col.decks.name(card.did) for card in note.cards()}


@pytest.fixture
def deck(connect, students):
    """A connected spreadsheet with the students Ana and Bia enabled."""
    students("Ana", "Bia")
    return connect()


class TestCreation:
    def test_one_note_per_enabled_student(self, deck):
        stats = deck.sync(["1", "q", "a", "true", "Ana, Bia, Caio"])

        assert counts(stats) == {"created": 2}
        assert set(deck.notes()) == {"Ana_1", "Bia_1"}
        assert stats.creation_details[0] == {
            "student_note_id": "Ana_1",
            "student": "Ana",
            "note_id": "1",
            "question": "q",
        }

    def test_fields_tags_and_subdeck(self, col, deck):
        deck.sync(["1", "q", "a", "true", "Ana", "", "Cells"], headers=FULL)

        note = deck.notes()["Ana_1"]
        assert (note["QUESTION"], note["ANSWER"], note["TOPIC"]) == ("q", "a", "Cells")
        assert "sheets2anki::concepts::[missing_concept]" in note.tags
        assert deck_names(col, note) == {
            "Sheets2Anki::Biology::Ana::[MISSING_IMPORTANCE]::Cells"
            "::[MISSING_SUBTOPIC]::[MISSING_CONCEPT]"
        }

    def test_row_without_students(self, deck):
        deck.sync(["1", "q", "a"])

        assert set(deck.notes()) == {f"{cols.DEFAULT_STUDENT}_1"}

    def test_rows_without_students_can_be_disabled(self, deck, students):
        students("Ana", sync_missing_students_notes=False)

        assert counts(deck.sync(["1", "q", "a"])) == {}

    def test_repeated_student_counts_once(self, deck):
        assert counts(deck.sync(["1", "q", "a", "true", "Ana, Ana"])) == {"created": 1}

    def test_reverse_row_gives_two_notes(self, deck):
        deck.sync(["1", "DNA", "x", "true", "Ana", "Which acid?"], headers=FULL)

        notes = deck.notes()
        assert kind_of(notes["Ana_1"]) == BASIC
        assert kind_of(notes["Ana_1_REV"]) == REVERSE
        card = notes["Ana_1_REV"].cards()[0]
        assert "Which acid?" in card.question()
        assert "DNA" not in card.question()
        assert "DNA" in card.answer()

    def test_reverse_without_a_question_is_reported(self, deck):
        stats = deck.sync(["1", "", "x", "true", "Ana", "Which?"], headers=FULL)

        assert counts(stats) == {"created": 2}
        assert "has no answer" in stats.warnings[0]

    def test_unmarked_rows_are_skipped(self, deck):
        stats = deck.sync(["1", "q", "a", "false", "Ana"], ["2", "q", "a", "", "Ana"])

        assert counts(stats) == {}
        assert stats.skipped == 2

    def test_nothing_happens_without_any_student(self, deck, students):
        deck.sync(["1", "q", "a", "true", "Ana"])
        students(sync_missing_students_notes=False)

        stats = deck.sync(["2", "q", "a", "true", "Ana"])

        assert counts(stats) == {}
        assert "No student is enabled" in stats.warnings[0]
        assert "Configure Students Globally" in stats.warnings[0]
        assert set(deck.notes()) == {"Ana_1"}

    def test_rows_only_of_students_who_are_not_enabled(self, connect):
        """New users have not chosen any students yet."""
        deck = connect()

        stats = deck.sync(
            ["1", "q", "a", "true", "Bia, Ana"], ["2", "q", "a", "", "Eva"]
        )

        assert counts(stats) == {}
        assert stats.warnings == [
            "None of the students in the spreadsheet is enabled, so nothing was "
            "synchronized: Ana, Bia. Choose whose notes you want in Tools → Sheets2Anki "
            "→ Configure Students Globally."
        ]

    def test_other_students_are_not_mentioned(self, deck):
        stats = deck.sync(
            ["1", "q", "a", "true", "Ana"], ["2", "q", "a", "true", "Eva"]
        )

        assert counts(stats) == {"created": 1}
        assert stats.warnings == []

    def test_no_marked_rows_are_no_problem_of_the_students(self, deck):
        assert deck.sync(["1", "q", "a", "false", "Eva"]).warnings == []

    def test_a_sheet_without_sync_column_is_reported(self, deck):
        stats = deck.sync(["1", "q", "a"], headers=("ID", "QUESTION", "ANSWER"))

        assert counts(stats) == {}
        assert "no 'SYNC' column" in stats.warnings[0]

    def test_columns_that_only_differ_in_signs(self, deck):
        """The template has signs in the name of this one, and the field others."""
        headers = ("ID", "QUESTION", "ANSWER", "SYNC", "SANITY CHECK")
        name = "✅ SANITY CHECK ✅"

        stats = deck.sync(["1", "q", "a", "true", "x", "y"], headers=(*headers, name))

        # Regression: the warning had the name of the field, which the spreadsheet lacks.
        (warning,) = stats.warnings
        assert "more than one column named SANITY CHECK." in warning

    def test_a_repeated_column_is_reported(self, deck):
        headers = ("ID", "QUESTION", "ANSWER", "SYNC", "ANSWER", "MINE", "MINE")

        stats = deck.sync(["1", "q", "old", "true", "new", "x", "y"], headers=headers)

        # Columns the add-on does not know may have any name.
        (warning,) = stats.warnings
        assert "more than one column named ANSWER." in warning
        assert "Only the last one is used" in warning
        assert [note["ANSWER"] for note in deck.notes().values()] == ["new"]

    def test_a_failing_note_does_not_stop_the_others(self, deck, monkeypatch):
        create = note_sync.NoteSync._create

        def fail_for_one(self, wanted):
            if wanted.key == "Ana_1":
                raise RuntimeError("boom")
            create(self, wanted)

        monkeypatch.setattr(note_sync.NoteSync, "_create", fail_for_one)
        stats = deck.sync(
            ["1", "q", "a", "true", "Ana"], ["2", "q", "a", "true", "Ana"]
        )

        assert counts(stats) == {"created": 1, "errors": 1}
        assert stats.error_details == ["Error processing Ana_1: boom"]

    @pytest.mark.parametrize("count", [1, 2, 40])
    def test_a_damaged_note(self, col, deck, study, count):
        """It has too few or too many texts. Only Anki can repair it."""
        rows = [[str(n), f"q{n}", "a", "true", "Ana"] for n in range(3)]
        deck.sync(*rows)
        note = deck.notes()["Ana_1"]
        study(note)
        texts = "\x1f".join([*note.fields, *"x" * 40][:count])
        col.db.execute("update notes set flds = ? where id = ?", texts, note.id)

        stats = deck.sync(*rows, ["3", "q3", "a", "true", "Ana"])

        assert counts(stats) == {"created": 1, "unchanged": 2, "errors": 1}
        assert "Ana_1: The note is damaged." in stats.error_details[0]
        col.fix_integrity()
        assert deck.sync(*rows).errors == 0
        note = col.get_note(note.id)
        assert (note["QUESTION"], note.cards()[0].ivl) == ("q1", 30)

    def test_a_damaged_note_and_its_copy(self, col, deck):
        rows = [[str(n), f"q{n}", "a", "true", "Ana"] for n in range(3)]
        deck.sync(*rows)
        note = deck.notes()["Ana_1"]
        copy_of_it = col.new_note(note.note_type())
        copy_of_it.fields, copy_of_it.tags = [*note.fields], note.tags
        col.add_note(copy_of_it, note.cards()[0].did)
        col.db.execute("update notes set flds = 'Ana_1' where id = ?", note.id)

        stats = deck.sync(*rows)

        # Regression: nothing in the deck was synchronized.
        assert counts(stats) == {"unchanged": 3}
        assert "exist more than once" in stats.warnings[0]

    def test_the_local_deck_must_exist(self, col, deck):
        col.decks.remove([deck.deck_id])

        with pytest.raises(ValueError, match="does not exist"):
            deck.sync(["1", "q", "a", "true", "Ana"])

    def test_progress_is_reported_for_every_note(self, deck):
        seen = []
        deck.sync(
            ["1", "q", "a", "true", "Ana, Bia"],
            progress=lambda done, total: seen.append((done, total)),
        )

        assert seen == [(1, 2), (2, 2)]


class TestClozes:
    @pytest.mark.parametrize(
        ("question", "cards"),
        [
            ("{{c1::Sun}} is a {{c2::star}}", 2),
            ("{{C1::upper case}}", 1),
            (r"{{c1::\frac{a}{b}}}", 1),
            ("{{c1::a {{c2::b}} c}}", 2),
            ("{{c3::third only}}", 1),
        ],
    )
    def test_cards_show_the_blank_and_the_answer(self, deck, question, cards):
        assert counts(deck.sync(["1", question, "why", "true", "Ana"])) == {
            "created": 1
        }

        note = deck.notes()["Ana_1"]
        assert kind_of(note) == CLOZE
        assert len(note.cards()) == cards
        for card in note.cards():
            assert "[...]" in card.question()
            assert "why" not in card.question()
            assert "why" in card.answer()

    def test_no_empty_answer_section_without_an_answer(self, deck):
        deck.sync(["1", "{{c1::x}}", "", "true", "Ana"])

        assert "<b>❗️ Answer</b>" not in deck.notes()["Ana_1"].cards()[0].answer()

    @pytest.mark.parametrize("question", ["{{c1::open", "{{c1:x}}", "{{x}}"])
    def test_what_is_not_a_cloze_stays_as_it_is(self, deck, question):
        stats = deck.sync(["1", question, "a", "true", "Ana"])

        note = deck.notes()["Ana_1"]
        assert kind_of(note) == BASIC
        assert note["QUESTION"] == question
        assert stats.warnings == []

    def test_a_cloze_anki_does_not_accept_is_reported(self, deck):
        """A cloze note without a valid cloze shows an error instead of the card."""
        stats = deck.sync(["1", "The {{c0::sun}}", "a", "true", "Ana"])

        note = deck.notes()["Ana_1"]
        assert kind_of(note) == BASIC
        assert note["QUESTION"] == "The sun"
        assert "Row 1: this version of Anki does not accept" in stats.warnings[0]
        assert "{{c1::text}}" in stats.warnings[0]

    def test_a_cloze_only_in_the_answer_is_shown_as_text(self, deck):
        deck.sync(["1", "Capital of France?", "{{c1::Paris::city}}", "true", "Ana"])

        note = deck.notes()["Ana_1"]
        assert kind_of(note) == BASIC
        assert note["ANSWER"] == "Paris"
        assert "Capital of France?" in note.cards()[0].question()

    def test_a_cloze_in_the_question_and_in_the_answer(self, deck):
        """It only works in the question. Below it, the user would see the markup."""
        row = ["1", "The {{c1::cell}}", "a {{c1::unit::of}} of life", "true", "Ana"]
        deck.sync(row)

        note = deck.notes()["Ana_1"]
        assert kind_of(note) == CLOZE
        assert note["ANSWER"] == "a unit of life"

    def test_the_reverse_card_has_no_markup(self, deck):
        deck.sync(["1", "{{c1::DNA::acid}}", "", "true", "Ana", "Rev"], headers=FULL)

        assert deck.notes()["Ana_1_REV"]["QUESTION"] == "DNA"


class TestUpdate:
    def test_a_second_sync_changes_nothing(self, col, deck):
        rows = [
            ["1", "{{c1::a}}", "b", "true", "Ana, Bia", "rev", "Topic: x (y)"],
            ["2", "decomposed cafe\u0301", "\u00e9", "true", "Ana", "r", "Cafe\u0301"],
            ["3", "control \x0b char\x7f", "nbsp\u00a0", "true", "", "", 'say "hi"'],
            ["4", "<b>&amp;</b> & <", "a::b", "true", "Bia", "", "::"],
        ]
        assert "errors" not in counts(deck.sync(*rows, headers=FULL))
        modified = col.db.scalar("select mod from col")

        again = deck.sync(*rows, headers=FULL)

        assert set(counts(again)) == {"unchanged"}, again.update_details
        # There is nothing for AnkiWeb, and nothing to undo.
        assert col.db.scalar("select mod from col") == modified
        # Anki shows tags in the Browser even if no note has them.
        assert cols.KEPT_TAG not in col.tags.all()

    def test_a_note_type_without_a_field(self, col, deck):
        """The user removed it. A sync adds it again before, but that may fail."""
        rows = [
            ["1", "q1", "a", "true", "Ana"],
            ["2", "q2", "a", "true", "Ana"],
            ["3", "{{c1::q3}}", "a", "true", "Ana"],
        ]
        deck.sync(*rows)
        note_type = deck.notes()["Ana_1"].note_type()
        [field] = [f for f in note_type["flds"] if f["name"] == cols.question]
        col.models.remove_field(note_type, field)
        col.models.update_dict(note_type)

        stats = deck.sync(*rows[1:])

        assert counts(stats) == {"unchanged": 1, "deleted": 1, "errors": 1}
        assert "Error processing Ana_2" in stats.error_details[0]

    def test_random_content_settles_after_one_sync(self, deck):
        randomizer = random.Random(20)
        alphabet = (
            [chr(c) for c in range(1, 0x250)]
            + ["{{c1::", "}}", "::", "\u0301", "\u2028", "\ufeff", "😀", " ", "<br>"]
        )  # fmt: skip

        def cell():
            text = "".join(randomizer.choices(alphabet, k=randomizer.randrange(12)))
            return text.replace("\t", "").replace("\n", "")

        rows = [
            [f"id{i}", cell(), cell(), "true", "Ana", cell(), cell()]
            for i in range(150)
        ]
        first = deck.sync(*rows, headers=FULL)
        assert first.errors == 0, first.error_details

        again = deck.sync(*rows, headers=FULL)
        assert set(counts(again)) == {"unchanged"}, again.update_details[:3]

    def test_content_changes_keep_the_history(self, deck, study):
        deck.sync(["1", "old", "a", "true", "Ana"])
        card = study(deck.notes()["Ana_1"])

        stats = deck.sync(["1", "new", "a", "true", "Ana"])

        assert counts(stats) == {"updated": 1}
        assert stats.update_details[0]["changes"] == ["QUESTION: 'old' → 'new'"]
        note = deck.notes()["Ana_1"]
        assert note["QUESTION"] == "new"
        assert [(c.id, c.ivl) for c in note.cards()] == [(card.id, 30)]

    def test_tags_of_the_user_survive(self, col, deck):
        deck.sync(["1", "q", "a", "true", "Ana", "", "Old"], headers=FULL)
        note = deck.notes()["Ana_1"]
        note.tags += ["leech", "marked", "sheets2anki-mine"]
        col.update_note(note)

        stats = deck.sync(["1", "q", "a", "true", "Ana", "", "New"], headers=FULL)

        tags = deck.notes()["Ana_1"].tags
        assert {"leech", "marked", "sheets2anki-mine"} <= set(tags)
        assert not [tag for tag in tags if "::old::" in tag]
        assert [tag for tag in tags if "::new::" in tag]
        added, removed = stats.update_details[0]["changes"][1:3]
        assert added.startswith("Tags added: ")
        assert removed.startswith("Tags removed: ")

    def test_a_tag_disappears_from_the_spreadsheet(self, deck):
        headers = ("ID", "QUESTION", "ANSWER", "SYNC", "STUDENTS", "OTHER TAGS")
        deck.sync(["1", "q", "a", "true", "Ana", "hard"], headers=headers)

        stats = deck.sync(["1", "q", "a", "true", "Ana", ""], headers=headers)

        (tags,) = (c for c in stats.update_details[0]["changes"] if "Tags" in c)
        assert tags.startswith("Tags removed: ") and tags.endswith("::hard")

    def test_only_a_tag_was_removed_by_hand(self, col, deck):
        deck.sync(["1", "q", "a", "true", "Ana"])
        note = deck.notes()["Ana_1"]
        note.tags = ["sheets2anki"]
        col.update_note(note)

        stats = deck.sync(["1", "q", "a", "true", "Ana"])

        assert stats.update_details[0]["changes"][0].startswith("Tags added")

    def test_basic_becomes_cloze_with_its_history(self, col, deck, study):
        deck.sync(["1", "q", "a", "true", "Ana"])
        card = study(deck.notes()["Ana_1"])

        stats = deck.sync(["1", "x {{c2::y}} {{c3::z}}", "a", "true", "Ana"])

        assert counts(stats) == {"updated": 1}
        note = deck.notes()["Ana_1"]
        assert kind_of(note) == CLOZE
        assert [(c.id == card.id, c.ord, c.ivl) for c in note.cards()] == [
            (True, 1, 30),
            (False, 2, 0),
        ]
        assert "[...]" in note.cards()[0].question()
        assert len(deck_names(col, note)) == 1

    def test_cloze_becomes_basic_with_its_history(self, deck, study):
        deck.sync(["1", "x {{c2::y}}", "a", "true", "Ana"])
        card = study(deck.notes()["Ana_1"])

        deck.sync(["1", "plain", "a", "true", "Ana"])

        note = deck.notes()["Ana_1"]
        assert kind_of(note) == BASIC
        assert [(c.id, c.ord, c.ivl) for c in note.cards()] == [(card.id, 0, 30)]
        assert "plain" in note.cards()[0].question()

    def test_first_cloze_removed_from_a_question(self, deck):
        deck.sync(["1", "{{c1::a}} {{c2::b}}", "", "true", "Ana"])
        deck.sync(["1", "plain", "", "true", "Ana"])

        assert len(deck.notes()["Ana_1"].cards()) == 1

    @pytest.mark.parametrize(
        "reviews, survivor", [((7, 0), 0), ((0, 9), 1), ((7, 9), 1), ((0, 0), 0)]
    )
    def test_the_card_with_most_reviews_goes_on(self, col, deck, reviews, survivor):
        # Regression: Anki keeps the card of the first cloze, empty or not, and the
        # reviews of the others were lost.
        deck.sync(["1", "{{c1::a}} {{c2::b}}", "", "true", "Ana"])
        cards = deck.notes()["Ana_1"].cards()
        for card, count in zip(cards, reviews, strict=True):
            card.reps, card.ivl = count, 10 * count
            col.update_card(card)

        deck.sync(["1", "plain", "", "true", "Ana"])

        [left] = deck.notes()["Ana_1"].cards()
        best = cards[survivor]
        assert (left.id, left.ord) == (best.id, 0)
        assert (left.reps, left.ivl) == (best.reps, best.ivl)
        assert "plain" in left.question()


class TestNoteTypeChangedByTheUser:
    """The user gives a note another one of the add-on's note types, in Anki's browser."""

    ROWS = (
        ["1", "{{c1::cloze}} text", "", "true", "Ana", ""],
        ["2", "question", "a", "true", "Ana", "reverse"],
    )

    @pytest.fixture
    def change(self, deck, study, use_note_type):
        """Studies the note with this key, gives it a note type, and returns its card."""

        def change_kind(key, kind):
            deck.sync(*self.ROWS, headers=FULL)
            notes = deck.notes()
            [note_type] = {n.mid for n in notes.values() if kind_of(n) == kind}
            card = study(notes[key])
            use_note_type(note_type, notes[key])
            return card

        return change_kind

    @pytest.mark.parametrize("kind", [BASIC, CLOZE, REVERSE])
    @pytest.mark.parametrize("key", ["Ana_1", "Ana_2", "Ana_2_REV"])
    def test_the_spreadsheet_decides(self, col, deck, change, key, kind):
        # Regression: a note with the one for reverse notes, and a reverse note with the one
        # for clozes, were deleted and created again, without their history.
        card = change(key, kind)
        expected = {"Ana_1": CLOZE, "Ana_2": BASIC, "Ana_2_REV": REVERSE}

        deck.sync(*self.ROWS, headers=FULL)

        assert {key: kind_of(note) for key, note in deck.notes().items()} == expected
        assert deck.notes()[key].cards()[0].id == card.id
        assert (col.get_card(card.id).reps, col.get_card(card.id).ivl) == (7, 30)
        assert counts(deck.sync(*self.ROWS, headers=FULL)) == {"unchanged": 3}

    def test_a_row_that_was_corrected_too(self, col, deck, change):
        card = change("Ana_2", REVERSE)

        deck.sync(["2", "corrected", "a", "true", "Ana"])

        note = deck.notes()["Ana_2"]
        assert (kind_of(note), note["QUESTION"]) == (BASIC, "corrected")
        assert (note.cards()[0].id, note.cards()[0].reps) == (card.id, 7)

    def test_the_row_was_deleted(self, deck, change):
        change("Ana_2", REVERSE)

        assert deck.sync(self.ROWS[0], headers=FULL).deleted == 2

        assert set(deck.notes()) == {"Ana_1"}


class TestFieldsOfTheUser:
    """The user can add fields to the note types of the add-on."""

    PLAIN, CLOZE = "The cell", "The {{c1::cell}}"

    @pytest.fixture
    def add_field(self, col):
        """Adds a field to the note type of a note, and writes into it."""

        def add(note, name, text, **look):
            note_type = copy.deepcopy(note.note_type())
            field = {**col.models.new_field(name), **look}
            col.models.add_field(note_type, field)
            col.models.update_dict(note_type)
            note.load()
            note[name] = text
            col.update_note(note)

        return add

    @pytest.mark.parametrize("before, after", [(PLAIN, CLOZE), (CLOZE, PLAIN)])
    def test_go_along_to_another_note_type(self, deck, add_field, before, after):
        # Regression: Anki dropped the text, or put it into any other field that was left.
        def rows(question, answer):
            return (
                ["1", question, "a", "true", "Ana"],
                ["2", after, answer, "true", "Ana"],
            )

        deck.sync(*rows(before, "a"))
        add_field(deck.notes()["Ana_1"], "Mnemonic of mine", "an elephant", rtl=True)
        add_field(deck.notes()["Ana_2"], "Source", "a book")

        stats = deck.sync(*rows(after, "new"))

        # The second note has the note type that got a field for the first one.
        assert counts(stats) == {"updated": 2}
        first, second = deck.notes()["Ana_1"], deck.notes()["Ana_2"]
        assert first.mid == second.mid
        fields = ("QUESTION", "ANSWER", "Mnemonic of mine", "Source")
        assert [first[name] for name in fields] == [after, "a", "an elephant", ""]
        assert [second[name] for name in fields] == [after, "new", "", "a book"]
        definition = first.note_type()["flds"][-1]
        assert (definition["name"], definition["rtl"]) == ("Mnemonic of mine", True)
        assert counts(deck.sync(*rows(after, "new"))) == {"unchanged": 2}

    def test_empty_ones_do_not(self, deck, add_field):
        deck.sync(["1", self.PLAIN, "a", "true", "Ana"])
        add_field(deck.notes()["Ana_1"], "Mnemonic of mine", "")

        deck.sync(["1", self.CLOZE, "a", "true", "Ana"])

        assert deck.notes()["Ana_1"].keys() == cols.NOTE_FIELDS

    def test_names_that_differ_in_case(self, deck, add_field):
        deck.sync(
            ["1", self.PLAIN, "a", "true", "Ana"], ["2", self.CLOZE, "a", "true", "Ana"]
        )
        add_field(deck.notes()["Ana_1"], "Source", "a book")
        add_field(deck.notes()["Ana_2"], "Notes", "")
        add_field(deck.notes()["Ana_2"], "source", "")

        deck.sync(["1", self.CLOZE, "a", "true", "Ana"])

        note = deck.notes()["Ana_1"]
        assert (note["Notes"], note["source"]) == ("", "a book")
        assert "Source" not in note


class TestPlacement:
    ROW = ("1", "q", "a", "true", "Ana", "", "Old")
    MOVED = ("1", "q", "a", "true", "Ana", "", "New")

    def test_cards_follow_the_topic(self, col, deck):
        deck.sync(self.ROW, headers=FULL)
        stats = deck.sync(self.MOVED, headers=FULL)

        assert "::New::" in deck_names(col, deck.notes()["Ana_1"]).pop()
        assert stats.update_details[0]["changes"][-1].startswith("Moved to")

    def test_subdecks_the_user_arranged_stay_until_the_row_changes(self, col, deck):
        # Regression: every sync moved the cards back.
        deck.sync(self.ROW, headers=FULL)
        note = deck.notes()["Ana_1"]
        difficult = "Sheets2Anki::Biology::Ana::Difficult"
        col.set_deck([note.cards()[0].id], col.decks.id(difficult))

        assert counts(deck.sync(self.ROW, headers=FULL)) == {"unchanged": 1}
        assert deck_names(col, deck.notes()["Ana_1"]) == {difficult}

        assert counts(deck.sync(self.MOVED, headers=FULL)) == {"updated": 1}
        assert "::New::" in deck_names(col, deck.notes()["Ana_1"]).pop()

    def test_an_opinion_about_a_row_does_not_move_its_cards(self, col, deck):
        """
        Versions up to 3.1.0 ignored this column of the template, so the next sync adds its
        texts to many notes whose rows have not changed.
        """
        headers = (*FULL, "✅ SANITY CHECK ✅")
        deck.sync((*self.ROW, ""), headers=headers)
        note = deck.notes()["Ana_1"]
        difficult = "Sheets2Anki::Biology::Ana::Difficult"
        col.set_deck(note.card_ids(), col.decks.id(difficult))

        stats = deck.sync((*self.ROW, "✅"), headers=headers)

        assert counts(stats) == {"updated": 1}
        text = f"{cols.sanity_check}: '' → '✅'"
        assert stats.update_details[0]["changes"] == [text]
        note.load()
        assert note[cols.sanity_check] == "✅"
        assert deck_names(col, note) == {difficult}
        assert counts(deck.sync((*self.ROW, "✅"), headers=headers)) == {"unchanged": 1}

        stats = deck.sync((*self.MOVED, "❌"), headers=headers)

        changes = stats.update_details[0]["changes"]
        assert any(change.startswith("Moved to") for change in changes)
        assert f"{cols.sanity_check}: '✅' → '❌'" in changes
        assert "::New::" in deck_names(col, note).pop()

    def test_cards_the_user_moved_away_stay_there(self, col, deck):
        deck.sync(self.ROW, headers=FULL)
        note = deck.notes()["Ana_1"]
        col.set_deck([note.cards()[0].id], col.decks.id("Favorites"))

        corrected = [self.MOVED[0], "corrected", *self.MOVED[2:]]
        stats = deck.sync(corrected, headers=FULL)

        assert counts(stats) == {"updated": 1}
        assert deck.notes() == {}
        note.load()
        assert (note["QUESTION"], note["TOPIC"]) == ("corrected", "New")
        assert deck_names(col, note) == {"Favorites"}

        # Not even a removed row deletes a note outside of the deck.
        assert counts(deck.sync(["2", "q", "a", "true", "Ana"])) == {"created": 1}
        assert col.db.scalar("select count() from notes") == 2

    def test_cards_in_a_filtered_deck(self, col, deck):
        deck.sync(self.ROW, headers=FULL)
        filtered = col.decks.new_filtered("Cram")
        config = col.decks.get(filtered)
        config["terms"] = [["", 100, 0]]
        col.decks.save(config)
        col.sched.rebuild_filtered_deck(filtered)

        assert counts(deck.sync(self.ROW, headers=FULL)) == {"unchanged": 1}
        assert counts(deck.sync(self.MOVED, headers=FULL)) == {"updated": 1}

        card = deck.notes()["Ana_1"].cards()[0]
        assert card.did == filtered
        assert "::New::" in col.decks.name(card.odid)
        assert counts(deck.sync(self.MOVED, headers=FULL)) == {"unchanged": 1}

    def test_a_renamed_local_deck_keeps_its_notes(self, col, deck, study):
        deck.sync(self.ROW, headers=FULL)
        card = study(deck.notes()["Ana_1"])
        col.decks.rename(deck.deck_id, "My studies::Bio_1")

        assert counts(deck.sync(self.ROW, headers=FULL)) == {"unchanged": 1}
        assert col.get_card(card.id).ivl == 30
        assert col.decks.name(card.did).startswith("My studies::Bio_1::Ana::")

    def test_wildcards_in_the_deck_name(self, col, connect, students, add_basic):
        students("Ana")
        deck = connect(name="Bio_1")
        neighbor = connect("SHEET2", "Bio-1")
        deck.sync(["1", "q", "a", "true", "Ana"])
        neighbor.sync(["7", "q", "a", "true", "Ana"])
        mine = add_basic("Sheets2Anki::Bio 1")

        deck.sync(["2", "q", "a", "true", "Ana"])

        assert set(deck.notes()) == {"Ana_2"}
        assert set(neighbor.notes()) == {"Ana_7"}
        assert col.get_note(mine.id)["Front"] == "mine"


class TestRemoval:
    def test_removed_rows(self, col, deck):
        deck.sync(
            ["1", "q1", "a", "true", "Ana"],
            ["2", "q2", "a", "true", "Ana, Bia"],
            ["3", "q3", "a", "true", "Ana"],
        )

        stats = deck.sync(
            ["1", "q1", "a", "true", "Ana"], ["3", "q3", "a", "true", "Ana"]
        )

        assert counts(stats) == {"deleted": 2, "unchanged": 2}
        assert set(deck.notes()) == {"Ana_1", "Ana_3"}
        assert cols.KEPT_TAG not in col.tags.all()
        assert stats.deletion_details[0] == {
            "student_note_id": "Ana_2",
            "student": "Ana",
            "note_id": "2",
            "reason": "obsolete",
            "question": "q2",
        }

    def test_the_first_one_after_an_update(self, deck):
        """
        Version 3.0.3 may have given it the deck of a spreadsheet of last year, if this one
        is a copy. Nothing but the rows that are left out of the copy tells that.
        """
        # Regression: a few notes were deleted without a question.
        rows = [[str(n), f"q{n}", "a", "true", "Ana"] for n in range(10)]
        deck.sync(*rows)
        deck.as_in_303()
        asked, reply = [], False

        def confirm(*deletion):
            asked.append(deletion)
            return reply

        for _ in range(2):
            stats = deck.sync(*rows[1:], confirm_deletion=confirm)
            assert counts(stats) == {"unchanged": 9}
        assert asked == 2 * [("Sheets2Anki::Biology", 1, 10, [])]

        reply = True
        stats = deck.sync(*rows[1:], confirm_deletion=confirm)
        assert counts(stats) == {"unchanged": 9, "deleted": 1}
        stats = deck.sync(*rows[2:], confirm_deletion=confirm)
        assert counts(stats) == {"unchanged": 8, "deleted": 1}
        assert len(asked) == 3

    def test_after_a_first_sync_without_any(self, deck):
        rows = [[str(n), f"q{n}", "a", "true", "Ana"] for n in range(10)]
        deck.sync(*rows)
        deck.as_in_303()
        deck.sync(*rows)

        assert counts(deck.sync(*rows[1:])) == {"unchanged": 9, "deleted": 1}

    # What a row no longer asks for, although it is still there and switched on
    BEFORE = (["1", "q", "a", "true", "Ana, Bia", "rev"], ["2", "q", "a", "true", ""])
    AFTER = (["1", "q", "a", "true", "Ana", ""], ["2", "q", "a", "true", "Ana", ""])

    def test_notes_a_row_no_longer_asks_for_stay_by_default(self, deck):
        # Regression: version 3.0.3 kept them, but the first sync after an update deleted
        # them, together with their review history.
        deck.sync(*self.BEFORE, headers=FULL)
        before = set(deck.notes())

        stats = deck.sync(*self.AFTER, headers=FULL)

        assert counts(stats) == {"created": 1, "updated": 1}
        assert before == {
            "Ana_1",
            "Ana_1_REV",
            "Bia_1",
            "Bia_1_REV",
            "[MISSING_STUDENT]_2",
        }
        assert set(deck.notes()) == before | {"Ana_2"}

    def test_notes_a_row_no_longer_asks_for_are_removed_on_request(
        self, deck, students
    ):
        deck.sync(*self.BEFORE, headers=FULL)
        students("Ana", "Bia", auto_remove_disabled_students=True)

        stats = deck.sync(*self.AFTER, headers=FULL, confirm_deletion=lambda *_: True)

        assert counts(stats) == {"created": 1, "updated": 1, "deleted": 4}
        assert {detail["reason"] for detail in stats.deletion_details} == {"not_listed"}
        assert set(deck.notes()) == {"Ana_1", "Ana_2"}

    def test_switched_off_rows_keep_their_notes(self, deck):
        deck.sync(["1", "q", "a", "true", "Ana", "rev"], headers=FULL)

        assert (
            counts(deck.sync(["1", "new", "a", "false", "Ana", "rev"], headers=FULL))
            == {}
        )
        assert {n["QUESTION"] for n in deck.notes().values()} == {"q"}

    def test_disabled_students_keep_their_notes_by_default(self, deck, students):
        deck.sync(["1", "q", "a", "true", "Ana, Bia"])
        students("Ana")

        assert counts(deck.sync(["1", "q", "a", "true", "Ana, Bia"])) == {
            "unchanged": 1
        }
        assert set(deck.notes()) == {"Ana_1", "Bia_1"}

    @pytest.mark.parametrize("listed", ["Ana, Bia", "Ana"])
    def test_disabled_students_are_removed_on_request(self, deck, students, listed):
        # Regression: a sync asks about them before it begins. Those it did not know then
        # were deleted without a question.
        deck.sync(["1", "q", "a", "true", "Ana, Bia"])
        row = ["1", "q", "a", "true", listed]
        students("Ana", auto_remove_disabled_students=True)
        asked, reply = [], False

        def confirm(*deletion):
            asked.append(deletion)
            return reply

        stats = deck.sync(row, confirm_deletion=confirm)

        assert asked == [("Sheets2Anki::Biology", 1, 2, ["Bia"])]
        assert counts(stats) == {"unchanged": 1}
        assert "or their students are disabled (Bia)" in stats.warnings[0]
        assert set(deck.notes()) == {"Ana_1", "Bia_1"}

        reply = True
        stats = deck.sync(row, confirm_deletion=confirm)

        assert counts(stats) == {"unchanged": 1, "deleted": 1}
        assert stats.deletion_details[0]["reason"] == "disabled_student"
        assert set(deck.notes()) == {"Ana_1"}

    def test_the_order_of_several_disabled_students(self, deck, students):
        names = ["Ana", "Bia", "Caio", "Duda", "Enzo", "Flora"]
        students(*names)
        row = ["1", "q", "a", "true", ", ".join(names)]
        deck.sync(row)
        students("Ana", auto_remove_disabled_students=True)
        asked = []

        deck.sync(row, confirm_deletion=lambda *a: asked.append(a))

        assert asked == [("Sheets2Anki::Biology", 5, 6, names[1:])]

    @pytest.mark.parametrize("removal", [True, False])
    def test_a_disabled_student_of_a_row_that_is_switched_off(
        self, deck, students, removal
    ):
        # Regression: the first sync after an update kept the note, and the second one
        # asked about the student again.
        deck.sync(["1", "q", "a", "true", "Ana, Bia"])
        students("Ana", auto_remove_disabled_students=removal)

        stats = deck.sync(
            ["1", "q", "a", "false", "Ana, Bia"], confirm_deletion=lambda *_: True
        )

        assert counts(stats) == ({"deleted": 1} if removal else {})
        assert set(deck.notes()) == {"Ana_1"} | (set() if removal else {"Bia_1"})

    def test_a_sheet_without_valid_rows_deletes_nothing(self, deck):
        deck.sync(["1", "q", "a", "true", "Ana"])

        stats = deck.sync(["", "q", "a", "true", "Ana"])

        assert counts(stats) == {"errors": 1}
        assert "Sync safety" in stats.error_details[0]
        assert set(deck.notes()) == {"Ana_1"}

    def test_notes_of_the_user_are_never_touched(self, col, deck, add_basic):
        deck.sync(["1", "q", "a", "true", "Ana"])
        mine = add_basic("Sheets2Anki::Biology::Ana", "Ana_1")
        copy = col.models.copy(deck.notes()["Ana_1"].note_type())
        copied = col.new_note(copy)
        copied["ID"] = "Ana_99"
        col.add_note(copied, deck.deck_id)

        deck.sync(["2", "q", "a", "true", "Ana"])

        assert col.get_note(mine.id)["Front"] == "Ana_1"
        assert col.get_note(copied.id)["ID"] == "Ana_99"


class TestMassDeletion:
    @pytest.mark.parametrize(
        ("count", "total", "suspicious"),
        [
            (1, 1, False),
            (2, 2, False),
            (3, 3, True),
            # Each tab may begin with the same example.
            (2, 3, False),
            (3, 4, True),
            (9, 10, True),
            (8, 10, False),
            (9, 20, False),
            (10, 34, False),
            (10, 33, True),
            (500, 1000, True),
            (100, 1000, False),
        ],
    )
    def test_threshold(self, count, total, suspicious):
        assert is_mass_deletion(count, total) is suspicious

    @pytest.fixture
    def deck(self, connect, students):
        """Its link names the tab. So it is the right one, also if all rows are others."""
        students("Ana")
        return connect(gid="0")

    @staticmethod
    def rows(start, stop):
        return [[str(i), "q", "a", "true", "Ana"] for i in range(start, stop)]

    def test_is_refused_without_confirmation(self, deck):
        deck.sync(*self.rows(0, 20))

        stats = deck.sync(*self.rows(15, 25))

        assert counts(stats) == {"created": 5, "unchanged": 5}
        assert "no longer contains 15 of 20 notes" in stats.warnings[0]
        assert len(deck.notes()) == 25

    def test_happens_once_confirmed(self, deck):
        deck.sync(*self.rows(0, 20))
        asked = []

        stats = deck.sync(
            *self.rows(15, 25), confirm_deletion=lambda *a: asked.append(a) or True
        )

        assert asked == [("Sheets2Anki::Biology", 15, 20, [])]
        assert counts(stats) == {"created": 5, "deleted": 15, "unchanged": 5}

    @pytest.mark.parametrize(
        ("others", "change", "total"), [(29, "moved", 12), (28, "copied", 40)]
    )
    def test_other_notes_do_not_hide_it(self, col, deck, others, change, total):
        """Those of the rows that are still there are not in danger."""
        rows = self.rows(0, others + 12)
        deck.sync(*rows)
        notes = [deck.notes()[f"Ana_{number}"] for number in range(others)]
        if change == "moved":
            cards = [card_id for note in notes for card_id in note.card_ids()]
            col.set_deck(cards, col.decks.id("Mine"))
        else:
            for note in notes:
                copy_of_note = col.new_note(note.note_type())
                copy_of_note.fields = note.fields
                col.add_note(copy_of_note, note.cards()[0].did)
        asked = []

        # Regression: with all of these, twelve notes were less than 30 %. So they were
        # deleted without a question, although the deck has fewer rows, or no other notes.
        stats = deck.sync(*rows[:others], confirm_deletion=lambda *a: asked.append(a))

        assert asked == [("Sheets2Anki::Biology", 12, total, [])]
        assert counts(stats) == {"unchanged": others}

    def test_a_refusal_is_remembered(self, connect, deck):
        # Regression: after a refusal, the notes of the new rows counted too. The old ones
        # were a small part then, and the next sync deleted them without a question.
        old, new = self.rows(0, 5), self.rows(100, 130)
        asked, reply = [], False

        def confirm(_deck, count, total, _disabled):
            asked.append((count, total))
            return reply

        deck.sync(*old)
        deck.sync(*new, confirm_deletion=confirm)
        assert asked == [(5, 5)] and not is_mass_deletion(5, 35)

        deck.sync(*new, confirm_deletion=confirm)
        config_manager.disconnect_deck(deck.url)
        deck = connect(gid="0")
        stats = deck.sync(*new, confirm_deletion=confirm)
        assert asked == [(5, 5), (5, 35), (5, 35)]
        assert "no longer contains 5 of 35 notes" in stats.warnings[0]
        assert len(deck.notes()) == 35

        reply = True
        assert deck.sync(*new, confirm_deletion=confirm).deleted == 5
        # The answer was given, so a few rows less need no question.
        assert deck.sync(*new[1:], confirm_deletion=confirm).deleted == 1
        assert len(asked) == 4

    def test_an_empty_spreadsheet_does_not_forget_it(self, deck):
        deck.sync(*self.rows(0, 5))
        deck.sync(*self.rows(5, 40))

        assert "no valid rows" in deck.sync().error_details[0]

        assert deck.info["deletion_declined"] is True

    def test_a_refusal_is_forgotten_when_the_rows_are_back(self, deck):
        rows = self.rows(0, 5)
        deck.sync(*rows)
        deck.sync(*self.rows(5, 40))
        assert deck.info["deletion_declined"] is True

        assert deck.sync(*self.rows(0, 40)).unchanged == 40

        assert deck.info["deletion_declined"] is False
        assert deck.sync(*self.rows(1, 40)).deleted == 1


class TestSheetProblems:
    def test_duplicate_ids_use_the_last_row(self, deck):
        # As in version 3.0.3: an update must not change the text of existing notes.
        stats = deck.sync(
            ["1", "first", "a", "true", "Ana"],
            ["1", "second", "a", "true", "Ana"],
            ["1", "for Bia", "a", "true", "Bia"],
        )

        assert counts(stats) == {"created": 2, "errors": 1}
        assert "Duplicate IDs in the spreadsheet (1): 1." in stats.error_details[0]
        assert "only the last that is marked for" in stats.error_details[0]
        assert deck.notes()["Ana_1"]["QUESTION"] == "second"
        assert deck.notes()["Bia_1"]["QUESTION"] == "for Bia"

    def test_many_duplicates_are_shortened(self, deck):
        rows = [[f"{i:02}", "q", "a", "true", "Ana"] for i in range(12)]

        message = deck.sync(*rows, *rows).error_details[0]

        assert "(12): 00, 01, 02, 03, 04, 05, 06, 07, 08, 09 ..." in message

    def test_ids_that_lead_to_the_same_note(self, deck):
        stats = deck.sync(
            ["1", "q", "a", "true", "Ana", "rev"],
            ["1_REV", "other", "a", "true", "Ana", ""],
            headers=FULL,
        )

        assert counts(stats) == {"created": 2, "errors": 1}
        assert "lead to the same note 'Ana_1_REV'" in stats.error_details[0]
        assert deck.notes()["Ana_1_REV"]["QUESTION"] == "other"


class TestAmbiguousKeys:
    def test_every_reading_is_considered(self):
        assert split_key("Ana_B_1", {"1", "B_1"}) == [
            KeyParts("Ana", "B_1", False),
            KeyParts("Ana_B", "1", False),
        ]
        assert split_key("Ana_1_REV", {"1", "1_REV"}) == [
            KeyParts("Ana", "1_REV", False),
            KeyParts("Ana", "1", True),
        ]
        assert split_key("Ana_1", {"2"}) == []

    @pytest.mark.parametrize(
        ("key", "expected"),
        [
            ("John_Q1", ("John", "Q1")),
            ("[MISSING_STUDENT]_Q_1", ("[MISSING_STUDENT]", "Q_1")),
            ("bare", ("Unknown", "bare")),
        ],
    )
    def test_display_split(self, key, expected):
        assert note_sync.extract_student_from_student_note_id(key) == expected

    def test_the_note_type_tells_the_student(self, deck, students):
        students("Ana", "Ana_B")
        deck.sync(["1", "q", "a", "true", "Ana_B"], ["B_1", "q", "a", "false", "Ana"])

        # Row "1" is gone. Row "B_1" of Ana would explain the key too, and is off.
        stats = deck.sync(["B_1", "q", "a", "false", "Ana"])

        assert counts(stats) == {"deleted": 1}
        assert stats.deletion_details[0]["student"] == "Ana_B"
        assert stats.deletion_details[0]["note_id"] == "1"

    @pytest.mark.parametrize("tells", ["note type", "settings"])
    def test_what_tells_the_student_if_the_row_is_gone(
        self, col, deck, students, tells
    ):
        """The name of one student is the beginning of that of another one."""
        students("Ana", "Ana_B")
        rest = ["2", "q 2", "a", "true", "Ana"]
        deck.sync(["1", "q 1", "a", "true", "Ana_B"], rest)
        if tells == "settings":
            # The user renamed the note type before version 3.0.3 registered it.
            without_marks(col)
            note_type = deck.notes()["Ana_B_1"].note_type()
            note_type["name"] = "Sheets2Anki - Mine"
            col.models.update_dict(note_type)
            names = {str(note_type["id"]): note_type["name"]}
            note_types = deck.info["note_types"] | names
            config_manager.update_deck_info("SHEET1", note_types=note_types)
        else:
            # The note was made on another computer.
            meta = config_manager.get_meta()
            meta["students"] |= {
                "enabled_students": ["Ana"],
                "available_students": ["Ana"],
                "sync_history": {},
            }
            config_manager.save_meta(meta)

        stats = deck.sync(rest, confirm_deletion=lambda *_: True)

        assert counts(stats) == {"deleted": 1, "unchanged": 1}
        [detail] = stats.deletion_details
        assert (detail["student"], detail["note_id"]) == ("Ana_B", "1")

    def test_only_the_id_tells_the_student(self, col, deck, students):
        """The settings know the name with other capital letters than the notes have."""
        students("Ana")
        deck.sync(["1", "q 1", "a", "true", "Ana"], ["2", "q 2", "a", "true", "Ana"])
        without_marks(col)
        note_type = deck.notes()["Ana_1"].note_type()
        note_type["name"] = "Sheets2Anki - Mine"
        col.models.update_dict(note_type)
        config_manager.update_deck_info(
            "SHEET1", note_types={str(note_type["id"]): note_type["name"]}
        )
        meta = config_manager.get_meta()
        meta["students"] |= {
            "enabled_students": ["ANA"],
            "available_students": ["ANA"],
            "sync_history": {},
        }
        config_manager.save_meta(meta)

        stats = deck.sync(
            ["3", "q 3", "a", "true", "ANA"], confirm_deletion=lambda *_: True
        )

        gone = {(d["student"], d["note_id"]) for d in stats.deletion_details}
        assert gone == {("Ana", "1"), ("Ana", "2")}

    def test_a_switched_off_row_wins_over_an_active_one(self, deck, students):
        students("Ana", "Ana_B")
        deck.sync(["1", "q", "a", "true", "Ana_B"])

        stats = deck.sync(
            ["1", "q", "a", "false", "Ana_B"], ["B_1", "q", "a", "true", "Bia"]
        )

        assert counts(stats) == {}
        assert set(deck.notes()) == {"Ana_B_1"}

    @pytest.mark.parametrize("reverse", ["", "reverse"])
    def test_another_row_with_the_id_of_a_switched_off_one(
        self, deck, students, reverse
    ):
        """Each student may have rows of their own, with the same numbers."""
        students("Ana", "Bia", auto_remove_disabled_students=True)
        rows = [
            ["1", "for Bia", "a", "true", "Bia", ""],
            ["1", "for Ana", "a", "true", "Ana", reverse],
        ]
        deck.sync(*rows, headers=FULL)
        before = deck.notes().keys()
        rows[1][3] = "false"

        # Regression: the notes of Ana were deleted, as if the row had lost their name.
        stats = deck.sync(*rows, headers=FULL)

        assert counts(stats) == {"unchanged": 1, "errors": 1}
        assert deck.notes().keys() == before
        # Whatever else the user changes in the row while it is switched off, they stay.
        rows[1][5] = ""
        assert counts(deck.sync(*rows, headers=FULL)) == counts(stats)
        # Now it has.
        rows[1][4] = "Bia"
        assert deck.sync(*rows, headers=FULL).deleted == len(before) - 1

    def test_a_switched_off_version_with_a_reverse_card(self, deck, students):
        """The present version of the row has none, but the same ID."""
        students("Ana", auto_remove_disabled_students=True)
        row = ["1", "q", "a", "true", "Ana"]
        former, present = [*row, "reverse"], [*row, ""]
        deck.sync(former, headers=FULL)
        former[3] = "false"

        stats = deck.sync(former, present, headers=FULL)

        # The note of the present version also has the text of its cell "REVERSE".
        assert counts(stats) == {"updated": 1, "errors": 1}
        assert deck.notes().keys() == {"Ana_1", "Ana_1_REV"}
        assert deck.sync(present, headers=FULL).deleted == 1

    def test_the_kind_tells_reverse_notes_apart(self, deck, students):
        students("Ana", auto_remove_disabled_students=True)
        deck.sync(
            ["1", "q", "a", "true", "Ana", "rev"],
            ["1_REV", "off", "a", "false", "Ana", ""],
            headers=FULL,
        )

        # The reverse of "1" was emptied; "1_REV" is another row, switched off.
        stats = deck.sync(
            ["1", "q", "a", "true", "Ana", ""],
            ["1_REV", "off", "a", "false", "Ana", ""],
            headers=FULL,
        )

        assert stats.deletion_details[0]["student_note_id"] == "Ana_1_REV"

    @pytest.mark.parametrize("reverse", ["", "reverse"])
    def test_a_cloze_note_is_no_reverse_note(self, col, deck, reverse):
        # Regression: the note of the deleted row "1_REV" stayed, or even became the reverse
        # note of row "1".
        deck.sync(["1_REV", "{{c1::cloze}}", "a", "true", "Ana", ""], headers=FULL)
        note = deck.notes()["Ana_1_REV"]

        stats = deck.sync(["1", "q", "a", "true", "Ana", reverse], headers=FULL)

        expected = {"created": 2 if reverse else 1, "deleted": 1}
        assert counts(stats) == expected
        assert not col.find_notes(f"nid:{note.id}")

    @pytest.mark.parametrize("is_moved", [False, True])
    def test_the_row_of_another_student(self, col, deck, students, study, is_moved):
        # Regression: the note of Ana_B got the content of the row of Ana.
        students("Ana", "Ana_B")
        first = ["1", "first", "a", "true", "Ana_B"]
        deck.sync(first)
        note = deck.notes()["Ana_B_1"]
        card = study(note)
        if is_moved:
            col.set_deck([card.id], col.decks.id("Mine"))
        students("Ana")  # Without Ana_B, the two rows do not conflict.
        rows = (first, ["B_1", "second", "b", "true", "Ana"])

        assert counts(deck.sync(*rows)) == {"created": 1}
        assert counts(deck.sync(*rows)) == {"unchanged": 1}

        assert col.get_note(note.id)["QUESTION"] == "first"
        assert col.get_card(card.id).reps == 7
        students("Ana", auto_remove_disabled_students=True)
        stats = deck.sync(*rows, confirm_deletion=lambda *_: True)
        assert counts(stats) == {"unchanged": 1} | ({} if is_moved else {"deleted": 1})
        assert deck.notes()["Ana_B_1"]["QUESTION"] == "second"

    def test_the_row_of_a_reverse_note(self, col, deck):
        # Regression: the reverse note of row "1" got the content of row "1_REV".
        deck.sync(["1", "q", "a", "true", "Ana", "reverse"], headers=FULL)
        note = deck.notes()["Ana_1_REV"]
        rows = (
            ["1", "q", "a", "true", "Ana", ""],
            ["1_REV", "other", "b", "true", "Ana", ""],
        )

        assert counts(deck.sync(*rows, headers=FULL)) == {"created": 1, "updated": 1}
        assert counts(deck.sync(*rows, headers=FULL)) == {"unchanged": 2}

        assert col.get_note(note.id).fields == note.fields

    @pytest.mark.parametrize(
        ("key", "first", "second", "after_renaming"),
        [
            (
                "Ana_B_1",
                ["1", "first", "a", "true", "Ana_B", ""],
                ["B_1", "second", "b", "true", "Ana", ""],
                {"created": 1, "deleted": 1, "unchanged": 1},
            ),
            (
                "Ana_1_REV",
                ["1_REV", "first", "a", "true", "Ana", ""],
                ["1", "second", "b", "true", "Ana", "reverse"],
                {"created": 2, "deleted": 2, "unchanged": 1},
            ),
            (
                "Ana_1_REV",
                ["1", "first", "a", "true", "Ana", "reverse"],
                ["1_REV", "second", "b", "true", "Ana", ""],
                # The one of "1_REV" may as well be a reverse note from version 3.0.3.
                {"created": 1, "unchanged": 2},
            ),
        ],
    )
    def test_the_id_of_a_row_is_taken(
        self, col, deck, students, study, key, first, second, after_renaming
    ):
        """An error tells the user to rename one of the rows. Until then, both notes stay."""
        students("Ana", "Ana_B", auto_remove_disabled_students=True)
        deck.sync(first, headers=FULL)
        note = deck.notes()[key]
        card = study(note)

        for _ in range(2):
            # Regression: the first note got the content of the second row.
            stats = deck.sync(first, second, headers=FULL)
            assert stats.deleted == stats.updated == 0
            assert "lead to the same note" in stats.error_details[0]
            assert deck.notes()[key]["QUESTION"] == "second"
            assert col.get_note(note.id).fields == note.fields

        stats = deck.sync(first, ["2", *second[1:]], headers=FULL)
        assert counts(stats) == after_renaming
        assert col.get_card(card.id).reps == 7
        assert col.get_note(note.id).fields == note.fields

    def test_without_the_student_the_careful_reading_wins(self, col, deck):
        deck.sync(["1", "q", "a", "true", "Ana"])
        note = deck.notes()["Ana_1"]
        # A note type registered under a name that does not tell the student.
        deck.as_in_303(note_types={str(note.mid): "Sheets2Anki - Biology - Basic"})
        note["ID"] = "X_B_1"
        col.update_note(note)
        off = ["1", "q", "a", "false", "X_B"]

        assert counts(deck.sync(off, ["B_1", "q", "a", "true", "Bia"])) == {
            "created": 1
        }
        assert "X_B_1" in deck.notes()


class TestOldInstallations:
    def test_bare_ids_get_their_student_from_the_subdeck(self, col, deck, study):
        deck.sync(["1", "q", "a", "true", "Ana"])
        note = deck.notes()["Ana_1"]
        study(note)
        note["ID"] = "1"
        col.update_note(note)

        assert counts(deck.sync(["1", "q", "a", "true", "Ana"])) == {"updated": 1}
        assert deck.notes()["Ana_1"].cards()[0].ivl == 30

    @pytest.mark.parametrize("is_type_known", [True, False])
    def test_bare_ids_and_a_corrected_question(
        self, col, deck, lose_name, is_type_known
    ):
        rows = [[str(n), f"q{n}", "a", "true", "Ana"] for n in range(3)]
        deck.sync(*rows)
        if not is_type_known:
            lose_name()
        for note in deck.notes().values():
            note["ID"] = note["ID"].removeprefix("Ana_")
            col.update_note(note)
        rows[0][1] = "corrected"

        assert counts(deck.sync(*rows)) == {"updated": 3}

    def test_a_note_made_by_hand_has_the_id_of_a_new_row(self, col, deck):
        # Regression: it got the content of the row. Anki does not accept a note whose first
        # field is empty, and that is the ID.
        first, new = ["1", "q", "a", "true", "Ana"], ["2", "new", "b", "true", "Ana"]
        deck.sync(first)
        note = deck.notes()["Ana_1"]
        mine = col.new_note(note.note_type())
        mine["ID"], mine["QUESTION"] = "2", "mine"
        col.add_note(mine, note.cards()[0].did)

        stats = deck.sync(first, new)

        assert counts(stats) == {"created": 1, "unchanged": 1}
        assert "Ana_2" in stats.warnings[0]
        assert col.get_note(mine.id).fields == mine.fields
        assert counts(deck.sync(first, new)) == {"unchanged": 2}

    def test_a_bare_id_outside_of_a_student_deck(self, col, deck):
        deck.sync(["1", "q", "a", "true", "Ana"], ["2", "q", "a", "true", "Ana"])
        note = deck.notes()["Ana_1"]
        note["ID"] = "1"
        col.update_note(note)
        col.set_deck([note.cards()[0].id], deck.deck_id)

        rows = (["1", "q", "a", "true", "Ana"], ["2", "q", "a", "true", "Ana"])

        # Nothing tells whose it is, so it may as well be the user's.
        assert counts(deck.sync(*rows)) == {"created": 1, "unchanged": 1}
        assert set(deck.notes()) == {"1", "Ana_1", "Ana_2"}

    def test_a_bare_id_in_another_deck(self, col, deck):
        # The name of this deck is as long as "Sheets2Anki::Biology".
        deck.sync(["1", "q", "a", "true", "Ana"])
        note = deck.notes()["Ana_1"]
        note["ID"] = "1"
        col.update_note(note)
        col.set_deck([note.cards()[0].id], col.decks.id("Sheets2Anki::Zoology::Ana"))

        assert counts(deck.sync(["1", "q", "a", "true", "Ana"])) == {"created": 1}
        assert col.get_note(note.id)["ID"] == "1"

    def test_notes_of_a_student_who_is_not_in_the_settings_any_more(
        self, deck, students
    ):
        students("Ana", "Zoe")
        deck.sync(["1", "q", "a", "true", "Ana, Zoe"], ["2", "q", "a", "true", "Ana"])
        meta = config_manager.get_meta()
        meta["students"] = {"enabled_students": ["Ana"]}
        config_manager.save_meta(meta)

        stats = deck.sync(["2", "q", "a", "true", "Ana"])

        # The note type tells that both notes are the add-on's.
        assert counts(stats) == {"unchanged": 1, "deleted": 2}

    def test_notes_without_an_id_are_left_alone(self, col, deck):
        deck.sync(["1", "q", "a", "true", "Ana"])
        note = deck.notes()["Ana_1"]
        note["ID"] = " "
        col.update_note(note)

        assert counts(deck.sync(["1", "q", "a", "true", "Ana"])) == {"created": 1}
        assert col.db.scalar("select count() from notes") == 2

    def test_lost_registrations_are_found_by_name(self, deck, study):
        rows = [["1", "q", "a", "true", "Ana"]]
        rows += [[str(n), f"{{{{c1::{n}}}}}", "", "true", "Ana"] for n in range(2, 5)]
        deck.sync(*rows)
        study(deck.notes()["Ana_1"])
        deck.as_in_303(note_types={})

        stats = deck.sync(*rows[:-1], confirm_deletion=lambda *_: True)

        assert counts(stats) == {"unchanged": 3, "deleted": 1}
        assert deck.notes()["Ana_1"].cards()[0].ivl == 30
        assert len(deck.info["note_types"]) == 2

    @pytest.mark.parametrize(
        ("others", "own", "is_same"),
        [
            ("Biology - Ana - Basic", "Biology - Ana - Cloze", True),
            (
                "Biology #conflict1 - Ana - Basic",
                "Biology #conflict1 - Ana - Cloze",
                True,
            ),
            ("Biology - Ana - Basic+", "Biology - Ana - Cloze-0a1b2", True),
            ("Biology - Ana - Basic", "Biology #conflict1 - Ana - Cloze", False),
            ("Biology #conflict1 - Ana - Basic", "Biology - Ana - Cloze", False),
            ("Biology - Ana - Basic", "Biology - Ana - Cloze-0a1b2", False),
        ],
    )
    def test_a_few_notes_with_other_questions(self, col, deck, others, own, is_same):
        """
        The rest of the deck tells that they were corrected, if their note types have names
        that go together. If not, they may be of another spreadsheet with this title.
        """
        rows = [[str(n), f"q{n}", "a", "true", "Ana"] for n in range(5)]
        deck.sync(*rows, ["9", "{{c1::x}}", "", "true", "Ana"])
        note = deck.notes()["Ana_9"]
        for key, name in (("Ana_1", others), ("Ana_9", own)):
            note_type = deck.notes()[key].note_type()
            note_type["name"] = f"Sheets2Anki - {name}"
            col.models.update_dict(note_type)
        deck.as_in_303(note_types={})
        corrected = ["9", "{{c1::corrected}}", "", "true", "Ana"]

        stats = deck.sync(*rows, corrected)

        assert counts(stats) == {"unchanged": 5, "updated" if is_same else "created": 1}
        question = "{{c1::corrected}}" if is_same else "{{c1::x}}"
        assert col.get_note(note.id)["QUESTION"] == question
        assert len(deck.info["note_types"]) == 2

    def test_notes_of_another_deck_do_not_tell(self, col, deck, connect):
        """The user moved them here. Version 3.0.3 may have given them such a name."""
        same, cloze = (
            ["1", "q", "a", "true", "Ana"],
            ["9", "{{c1::x}}", "", "true", "Ana"],
        )
        deck.sync(same, cloze)
        other = connect("SHEET2", "Chemistry")
        other.sync(*([str(n), f"o{n}", "a", "true", "Bia"] for n in range(3)))
        notes = other.notes().values()
        col.set_deck([note.cards()[0].id for note in notes], deck.deck_id)
        note_type = [*notes][0].note_type()
        note_type["name"] = "Sheets2Anki - Biology - Bia - Basic"
        col.models.update_dict(note_type)
        deck.as_in_303(note_types={})
        cloze[1] = "{{c1::corrected}}"

        assert counts(deck.sync(same, cloze)) == {"unchanged": 1, "updated": 1}

    def test_a_corrected_cloze_with_a_reverse_note(self, deck, study):
        # Regression: that counted as two corrected questions, because the reverse note has
        # it without the markup. So the rest of the deck was too small to tell.
        same = ["1", "q", "a", "true", "Ana"]
        deck.sync(same, ["2", "{{c1::x}}", "a", "true", "Ana", "1"], headers=FULL)
        for note in deck.notes().values():
            study(note)
        deck.as_in_303(note_types={})
        corrected = ["2", "{{c1::corrected}}", "a", "true", "Ana", "1"]

        stats = deck.sync(same, corrected, headers=FULL)

        assert counts(stats) == {"updated": 2, "unchanged": 1}
        assert not stats.warnings
        questions = {key: note["QUESTION"] for key, note in deck.notes().items()}
        assert questions["Ana_2"] == "{{c1::corrected}}"
        assert questions["Ana_2_REV"] == "corrected"

    @pytest.mark.parametrize("later", ["the same", "another"])
    def test_a_few_notes_without_a_row(self, col, deck, later):
        """
        Their rows may have been deleted. But they may as well be of another spreadsheet
        with this title, for example if the user moved its deck into this one.
        """
        rows = [[str(n), f"q{n}", "a", "true", "Ana"] for n in range(5)]
        rows.append(["8", "{{c1::x}}", "", "true", "Ana"])
        gone = ["9", "{{c1::the same}}", "", "true", "Ana"]
        deck.sync(*rows, gone)
        note = deck.notes()["Ana_9"]
        deck.as_in_303(note_types={})
        rows[-1][1] = "{{c1::corrected}}"

        # Regression: the note without a row was deleted.
        assert counts(deck.sync(*rows)) == {"unchanged": 5, "updated": 1}
        assert counts(deck.sync(*rows)) == {"unchanged": 6}

        # Nor does it get the text of any other row that has its ID.
        gone[1] = f"{{{{c1::{later}}}}}"
        stats = deck.sync(*rows, gone)
        assert stats.created == (later == "another")
        assert not stats.updated
        assert col.get_note(note.id)["QUESTION"] == "{{c1::the same}}"

    @pytest.fixture
    def lose_name(self, col, deck):
        """An older version renamed the deck but not all of its note types."""

        def rename():
            note_type = deck.notes()["Ana_1"].note_type()
            note_type["name"] = "Sheets2Anki - Old name - Ana - Basic"
            col.models.update_dict(note_type)
            deck.as_in_303(note_types={})

        return rename

    def test_a_note_type_with_a_lost_name(self, deck, study, lose_name):
        deck.sync(["1", "q", "a", "true", "Ana"], ["2", "q", "a", "true", "Ana"])
        study(deck.notes()["Ana_1"])
        lose_name()

        stats = deck.sync(["1", "q", "a", "true", "Ana"])

        # The row that still exists goes on with its history; the other note cannot be
        # attributed for sure, so it stays.
        assert counts(stats) == {"updated": 1}
        assert deck.notes()["Ana_1"].cards()[0].ivl == 30
        assert set(deck.notes()) == {"Ana_1", "Ana_2"}

    def test_a_corrected_question_in_a_note_type_with_a_lost_name(
        self, deck, study, lose_name
    ):
        """
        The other notes tell that it is of this spreadsheet. But the row of one is gone, and
        it might be a note the user made.
        """
        rows = [[str(n), f"q{n}", "a", "true", "Ana"] for n in range(6)]
        deck.sync(*rows)
        study(deck.notes()["Ana_1"])
        before = {key: note.id for key, note in deck.notes().items()}
        lose_name()
        rows[1][1] = "corrected"

        assert counts(deck.sync(*rows[:5])) == {"updated": 5}

        assert {key: note.id for key, note in deck.notes().items()} == before
        assert deck.notes()["Ana_1"]["QUESTION"] == "corrected"
        assert deck.notes()["Ana_1"].cards()[0].ivl == 30

    @pytest.mark.parametrize("own_ids", [(), ("mine", "77", "")])
    def test_two_notes_in_a_note_type_with_a_lost_name(
        self, deck, lose_name, add_by_hand, own_ids
    ):
        """
        Two are too few to tell whether the other question was corrected, even if the user
        made more by hand.
        """
        rows = [[str(n), f"q{n}", "a", "true", "Ana"] for n in (1, 2)]
        deck.sync(*rows)
        for own_id in own_ids:
            add_by_hand(own_id)
        lose_name()
        rows[1][1] = "new"

        stats = deck.sync(*rows)

        assert counts(stats) == {"updated": 1, "created": 1}
        assert "another question, answer or concept: Ana_2." in stats.warnings[0]

    @pytest.mark.parametrize("studied", ["original", "copy"])
    def test_copies_of_a_note(self, col, deck, study, studied):
        deck.sync(["1", "q", "a", "true", "Ana"])
        original = deck.notes()["Ana_1"]
        copy = col.new_note(original.note_type())
        copy.fields = list(original.fields)
        col.add_note(copy, deck.deck_id)
        study(copy if studied == "copy" else original)

        stats = deck.sync(["1", "new", "a", "true", "Ana"])

        assert counts(stats) == {"updated": 1}
        assert "exist more than once in Anki" in stats.warnings[0]
        assert "Ana_1" in stats.warnings[0]
        questions = [col.get_note(note.id)["QUESTION"] for note in (original, copy)]
        assert questions == (["q", "new"] if studied == "copy" else ["new", "q"])

    def test_copies_without_the_opinion_about_their_row(self, deck, add_by_hand, study):
        """
        Versions up to 3.1.0 ignored this column of the template, so only the note that was
        synchronized since then has its text. That is no reason to prefer it.
        """
        headers = (*HEADERS, "✅ SANITY CHECK ✅")
        row = ["1", "q", "a", "true", "Ana"]
        deck.sync([*row, ""], headers=headers)
        original = deck.notes()["Ana_1"]
        copy = add_by_hand("Ana_1", "q")
        copy.fields = list(original.fields)
        copy.col.update_note(copy)
        assert counts(deck.sync([*row, "✅"], headers=headers)) == {"updated": 1}
        original.load()
        assert original[cols.sanity_check] == "✅"
        study(copy)

        stats = deck.sync(["1", "new", *row[2:], "✅"], headers=headers)

        assert counts(stats) == {"updated": 1}
        original.load()
        copy.load()
        assert (original["QUESTION"], copy["QUESTION"]) == ("q", "new")

    def test_a_copy_with_another_question(self, deck, add_by_hand, study):
        """The question counts first: true or false are the answers of many rows."""
        deck.sync(["1", "is it?", "true", "true", "Ana"])
        original = deck.notes()["Ana_1"]
        copy = add_by_hand("Ana_1", "is it not?")
        copy["ANSWER"] = "false"
        copy.col.update_note(copy)
        study(copy)

        assert counts(deck.sync(["1", "is it?", "false", "true", "Ana"])) == {
            "updated": 1
        }

        copy.load()
        assert copy["QUESTION"] == "is it not?"
        original.load()
        assert original["ANSWER"] == "false"

    @pytest.mark.parametrize("question", ["q", "a question of the user's own"])
    def test_copies_go_together_with_their_row(self, col, deck, add_by_hand, question):
        # Regression: every sync deleted one of them. Later, one that the user had changed
        # was deleted without a question.
        rows = [[str(number), "q", "a", "true", "Ana"] for number in range(1, 6)]
        deck.sync(*rows)
        for _ in range(2):
            add_by_hand("Ana_1", question)
        # One the user moved elsewhere stays, as always.
        moved = add_by_hand("Ana_1", "moved")
        col.set_deck([moved.cards()[0].id], col.decks.id("Mine"))
        asked = []

        stats = deck.sync(
            *rows[2:], confirm_deletion=lambda *a: asked.append(a) or True
        )

        assert counts(stats) == {"unchanged": 3, "deleted": 4}
        is_risky = question != "q"
        assert asked == is_risky * [("Sheets2Anki::Biology", 4, 7, [])]
        assert counts(deck.sync(*rows[2:])) == {"unchanged": 3}
        assert set(deck.notes()) == {"Ana_3", "Ana_4", "Ana_5"}
        assert col.get_note(moved.id)["QUESTION"] == "moved"

    def test_copies_count_for_the_question_before_a_deletion(self, deck, add_by_hand):
        deck.sync(["1", "q", "a", "true", "Ana"])
        for _ in range(2):
            add_by_hand("Ana_1", "copy")
        asked = []

        deck.sync(
            ["2", "q", "a", "true", "Ana"],
            confirm_deletion=lambda *a: asked.append(a),
            confirm_replacement=lambda *_: True,
        )

        assert asked == [("Sheets2Anki::Biology", 3, 3, [])]

    @pytest.mark.parametrize("studied", ["a", "b"])
    @pytest.mark.parametrize("question", ["second", "first"])
    def test_two_notes_of_rows_with_the_same_id(
        self, col, deck, study, studied, question
    ):
        # Regression: version 3.0.3 made two notes of two new rows with the same ID. The
        # first sync after an update wrote the text of one row into the note of the other.
        rows = (["1", "first", "a", "true", "Ana"], ["1", question, "b", "true", "Ana"])
        deck.sync(rows[0])
        first = deck.notes()["Ana_1"]
        second = col.new_note(first.note_type())
        second.fields = list(first.fields)
        second["QUESTION"], second["ANSWER"] = question, "b"
        second.tags = list(first.tags)
        col.add_note(second, first.cards()[0].did)
        notes = {"a": first, "b": second}
        study(notes[studied])

        assert counts(deck.sync(*rows)) == {"unchanged": 1, "errors": 1}
        # The user corrects the ID of the second row.
        assert counts(deck.sync(rows[0], ["3", *rows[1][1:]])) == {
            "created": 1,
            "unchanged": 1,
        }
        for text, note in notes.items():
            assert col.get_note(note.id)["ANSWER"] == text


def test_students_are_compared_in_one_unicode_form(deck, students):
    decomposed = unicodedata.normalize("NFD", "José")
    students(decomposed)

    assert counts(deck.sync(["1", "q", "a", "true", "José"])) == {"created": 1}
    assert counts(deck.sync(["1", "q", "a", "true", decomposed])) == {"unchanged": 1}
