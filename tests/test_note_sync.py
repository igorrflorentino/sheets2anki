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
from src.note_sync import OTHER_IDS
from src.note_sync import OTHER_QUESTIONS
from src.note_sync import OTHER_ROWS
from src.note_sync import KeyParts
from src.note_sync import is_mass_deletion
from src.note_sync import split_key
from src.note_type_marks import Marks
from src.note_type_marks import move_marks
from src.note_type_marks import put_mark
from tests.conftest import FULL
from tests.conftest import counts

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
        warnings = ["another question: Ana_2.", "no longer contain"][: 2 - is_moved]
        assert len(stats.warnings) == len(warnings)
        assert all(map(str.__contains__, stats.warnings, warnings))
        # From then on, there is nothing to say about it.
        stats = deck.sync(*rows[:-1], ["2", "corrected", "b", "true", "Ana"])
        assert counts(stats) == {"unchanged": 10, "updated": 1}
        assert len(stats.warnings) == len(warnings[1:])
        assert self.tagged(col) == ["Ana_1", "Ana_2", "Ana_3"]

    def test_two_spreadsheets_have_their_note_type(self, deck, kept, connect):
        """Version 3.0.3 may have registered it for both. But they are in this deck."""
        connect("SHEET2", "Chemistry")
        note_types = deck.info["note_types"]
        config_manager.update_deck_info("SHEET2", note_types=note_types)

        stats = deck.sync(*self.ROWS, ["2", "new", "b", "true", "Ana"])

        assert counts(stats) == {"created": 1, "unchanged": 10}
        assert "another question: Ana_2." in stats.warnings[0]

    @pytest.mark.parametrize("is_first", [True, False])
    def test_their_rows_are_back_with_other_ids(self, deck, kept, study, is_first):
        """
        The ID tells which note belongs to a row. But if its question and answer are the same
        as those of a kept one, the user should know that it could go on.
        """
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
        rows[2][4] = "Bia"  # The old one is of Ana.

        stats = deck.sync(*self.ROWS, *rows)

        assert counts(stats) == {"created": 4, "unchanged": 10}
        assert len(stats.warnings) == 2
        assert "1 note(s) that you kept (Ana_1) are in the" in stats.warnings[0]
        # Saying it once is enough.
        config_manager.update_deck_sync_status(deck.url)
        [warning] = deck.sync(*self.ROWS, *rows).warnings
        assert "They were kept" in warning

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
        assert not stats.warnings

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
        assert "another question: Ana_1. They may" in stats.warnings[0]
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
        """The row has the number of one, but is not that one's."""
        rows = [["3", "not that", "a", "true", "Ana"], *self.ROWS[:2]]

        stats = deck.sync(*rows, headers=FULL)

        assert counts(stats) == {"created": 1, "updated": 3}
        assert not stats.warnings
        note = col.get_note(kept["Ana_3"].id)
        assert (note["QUESTION"], note.mid) == ("other", kept["Ana_3"].mid)
        assert note.has_tag(cols.KEPT_TAG)
        assert counts(deck.sync(*rows, headers=FULL)) == {"unchanged": 4}

    def test_a_card_type_of_the_user(self, col, deck, kept):
        """With another note type, the note would lose the card of this card type."""
        note_type = col.models.get(kept["Ana_3"].mid)
        template = col.models.new_template("Mine")
        template["qfmt"] = "{{ANSWER}}"
        col.models.add_template(note_type, template)
        col.models.update_dict(note_type)

        stats = deck.sync(*self.ROWS, headers=FULL)

        assert counts(stats) == {"created": 2, "updated": 2}  # Two basic notes
        for key in ("Ana_1", "Ana_3"):
            note = col.get_note(kept[key].id)
            assert (note.mid, len(note.cards())) == (kept[key].mid, 2)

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

    @pytest.mark.parametrize(
        "use", ["study", "suspend", "flag", "filter", "move", "tag", "field"]
    )
    def test_a_new_one_that_is_in_use(self, col, deck, old, study, use):
        """Something of the user would be gone without it."""
        note = deck.notes()["Ana_1"]
        [card_id] = note.card_ids()
        if use == "study":
            study(note, reviews=1)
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

    @pytest.mark.parametrize("studied", ["original", "copy", None])
    def test_a_copy_of_a_new_one(self, col, deck, old, study, studied):
        """If one of both is in use, the kept note does not take the place of the other."""
        new = deck.notes()["Ana_1"]
        copy_of_it = col.new_note(new.note_type())
        copy_of_it.fields, copy_of_it.tags = [*new.fields], new.tags
        col.add_note(copy_of_it, new.cards()[0].did)
        both = {new.id, copy_of_it.id}
        if studied:
            study(copy_of_it if studied == "copy" else new, reviews=1)

        stats = deck.sync(*self.ROWS)

        same = {"unchanged": 1} if studied else {}
        assert counts(stats) == {"updated": 12 - len(same), **same}
        in_deck = {*col.find_notes("deck:Sheets2Anki::Biology_2::*")}
        kept = {*self.ids(old).values()}
        assert in_deck == (kept - {old["Ana_1"].id} | both if studied else kept)

    def test_a_new_one_with_more_reviews(self, deck, study):
        study(deck.notes()["Ana_1"], reviews=9)

        stats = deck.sync(*self.ROWS)

        assert counts(stats) == {"updated": 11, "unchanged": 1}
        assert not stats.warnings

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


class TestOtherQuestions:
    """
    The reviews of a note belong to its question. So a sync must not give many notes the
    questions of others without asking.
    """

    DECK = "Sheets2Anki::Biology"
    IDS = range(1, 13)

    @staticmethod
    def rows(text, ids=IDS, student="Ana"):
        return [[str(i), f"{text} {i}", "a", "true", student] for i in ids]

    @pytest.fixture
    def confirm(self):
        """Says no by default, and remembers what it was asked."""

        class Question(list):
            reply = False

            def __call__(self, *args):
                self.append(args)
                return self.reply

        return Question()

    @staticmethod
    def everything(col):
        tables = ("notes", "cards", "notetypes")
        return [col.db.all(f"select * from {table} order by id") for table in tables]

    def test_the_first_tab_is_another_one_now(self, col, deck, confirm):
        deck.sync(*self.rows("old"))
        before = self.everything(col)
        rows = self.rows("new", range(5, 30))

        # Regression: eight notes got other questions, and the other four were deleted.
        stats = deck.sync(*rows, confirm_replacement=confirm)

        assert confirm == [(self.DECK, 12, OTHER_QUESTIONS)]
        assert counts(stats) == {}
        assert "almost all questions in the spreadsheet are others" in stats.warnings[0]
        assert self.everything(col) == before
        confirm.reply = True
        stats = deck.sync(*rows, confirm_replacement=confirm)
        assert counts(stats) == {"created": 17, "updated": 8, "deleted": 4}
        assert len(confirm) == 2
        stats = deck.sync(*rows, confirm_replacement=confirm)
        assert counts(stats) == {"unchanged": 25} and len(confirm) == 2

    @pytest.mark.parametrize(
        ("ids", "new"),
        [
            (range(2, 14), "1"),
            ([f"0{i}" for i in range(12)], "1"),
            (range(20, 32), "7a"),
        ],
    )
    def test_the_rows_have_other_ids(self, col, deck, confirm, ids, new):
        """
        There is a new row at the top, or the column got another number format. It does not
        matter if no row has the ID of any note.
        """
        rows = self.rows("q")
        deck.sync(*rows)
        before = self.everything(col)
        moved = [[str(i), *row[1:]] for i, row in zip(ids, rows, strict=True)]
        moved.append([new, "new", "a", "true", "Ana"])

        stats = deck.sync(*moved, confirm_replacement=confirm)

        assert confirm == [(self.DECK, 12, OTHER_IDS)]
        assert counts(stats) == {}
        assert "questions of 12 notes have other IDs in the" in stats.warnings[0]
        assert self.everything(col) == before
        # The user gives them their former IDs back.
        stats = deck.sync(*rows, confirm_replacement=confirm)
        assert counts(stats) == {"unchanged": 12} and not stats.warnings
        assert len(confirm) == 1

    @pytest.mark.parametrize(("place", "is_asked"), [(9, True), (10, False)])
    def test_a_few_rows_have_other_ids(self, deck, confirm, place, is_asked):
        """There is a new row near the end."""
        rows = self.rows("q")
        deck.sync(*rows)
        rows.insert(place, ["", "new", "a", "true", "Ana"])
        moved = [[str(number), *row[1:]] for number, row in enumerate(rows, 1)]

        # Regression: the user was only asked if there were at least ten.
        stats = deck.sync(*moved, confirm_replacement=confirm)

        assert confirm == [(self.DECK, 3, OTHER_IDS)] * is_asked
        changes = {} if is_asked else {"created": 1, "updated": 2, "unchanged": 10}
        assert counts(stats) == changes

    @pytest.mark.parametrize(("gid", "count"), [(None, 2), (None, 3), ("0", 9)])
    def test_all_of_a_few_questions_are_others(
        self, connect, students, confirm, gid, count
    ):
        """The user may have rewritten them. But a link without a tab may lead elsewhere."""
        students("Ana")
        deck = connect(gid=gid)
        deck.sync(*self.rows("old", range(count)))

        # Regression: the user was only asked if there were at least ten.
        stats = deck.sync(*self.rows("new", range(12)), confirm_replacement=confirm)

        is_asked = count == 3
        assert confirm == [(self.DECK, 3, OTHER_QUESTIONS)] * is_asked
        changes = {} if is_asked else {"created": 12 - count, "updated": count}
        assert counts(stats) == changes

    @pytest.mark.parametrize(("unchanged", "is_asked"), [(1, True), (2, False)])
    def test_most_questions_were_corrected(self, deck, confirm, unchanged, is_asked):
        rows = self.rows("old")
        deck.sync(*rows)

        stats = deck.sync(
            *rows[:unchanged],
            *self.rows("new", range(unchanged + 1, 13)),
            confirm_replacement=confirm,
        )

        assert len(confirm) == is_asked
        assert stats.updated == (0 if is_asked else 10)

    @pytest.mark.parametrize(
        ("unchanged", "corrected", "is_asked"),
        [(2, 0, False), (1, 1, False), (1, 2, True), (0, 1, True)],
    )
    def test_most_rows_were_deleted(
        self, connect, students, confirm, unchanged, corrected, is_asked
    ):
        """There is another question about these."""
        students("Ana")
        deck = connect(gid="0")
        rows = self.rows("q", range(40))
        deck.sync(*rows)
        new = self.rows("new", range(unchanged, unchanged + corrected))

        stats = deck.sync(*rows[:unchanged], *new, confirm_replacement=confirm)

        assert confirm == [(self.DECK, 40, OTHER_QUESTIONS)] * is_asked
        gone = 40 - unchanged - corrected
        text = (
            "Nothing in this" if is_asked else f"no longer contains {gone} of 40 notes"
        )
        assert text in stats.warnings[0]

    def test_some_rows_are_not_synchronized_any_more(self, deck, confirm):
        """They have the same questions, but those of all the others were replaced."""
        rows = self.rows("q", range(1, 31))
        deck.sync(*rows)
        switched_off = [[*row[:3], "false", *row[4:]] for row in rows[12:]]

        deck.sync(*self.rows("new"), *switched_off, confirm_replacement=confirm)

        assert confirm == [(self.DECK, 12, OTHER_QUESTIONS)]

    @pytest.mark.parametrize(
        ("gid", "left", "new", "is_asked"),
        [
            (None, 1, 1, True),
            (None, 3, 12, True),
            (None, 4, 12, False),
            (None, 3, 0, False),
            ("0", 1, 12, False),
        ],
    )
    def test_a_few_rows_are_in_both_tabs(
        self, col, connect, students, confirm, gid, left, new, is_asked
    ):
        """Each tab begins with an example, and the link may lead to another one now."""
        students("Ana")
        deck = connect(gid=gid)
        rows = self.rows("q", range(31))
        deck.sync(*rows)
        before = self.everything(col)
        others = self.rows("new", range(40, 40 + new))

        # Regression: the user was only asked if there were none.
        stats = deck.sync(*rows[:left], *others, confirm_replacement=confirm)

        assert confirm == [(self.DECK, 31, OTHER_ROWS)] * is_asked
        assert (self.everything(col) == before) == is_asked
        assert counts(stats).get("created", 0) == (0 if is_asked else new)

    @pytest.fixture
    def sync_new_rows(self, confirm):
        """Synchronizes rows with other IDs. The user does not want to delete any note."""

        def sync(deck, *rows, first=20):
            refused = []
            rows += (*self.rows("new", range(first, first + 12)),)
            stats = deck.sync(
                *rows,
                confirm_deletion=lambda *args: refused.append(args),
                confirm_replacement=confirm,
            )
            return counts(stats), [count for _, count, *_ in refused], stats.warnings

        return sync

    def test_all_rows_are_others(self, col, deck, confirm, sync_new_rows):
        """
        None of them has the ID of a note, so no review ends up with another question. But
        the link names no tab, so another one may be the first one now.
        """
        deck.sync(*self.rows("old"))
        before = self.everything(col)

        # Regression: the user was only asked whether to delete the old notes. If not, the
        # deck also got the notes of the other tab.
        changes, refused, [warning] = sync_new_rows(deck)

        assert (changes, refused) == ({}, [])
        assert confirm == [(self.DECK, 12, OTHER_ROWS)]
        assert "almost none of the 12 notes any more. Nothing in this deck" in warning
        assert self.everything(col) == before
        confirm.reply = True
        assert sync_new_rows(deck)[:2] == ({"created": 12}, [12])
        assert sync_new_rows(deck)[:2] == ({"unchanged": 12}, [12])
        assert len(confirm) == 2
        # Those that the user has kept do not count any more.
        col.remove_notes(col.find_notes("new"))
        assert sync_new_rows(deck)[:2] == ({"created": 12}, [12])
        assert len(confirm) == 2
        confirm.reply = False
        assert sync_new_rows(deck, first=40)[0] == {}
        assert confirm[2:] == [(self.DECK, 12, OTHER_ROWS)]

    @pytest.mark.parametrize("is_moved", [False, True])
    def test_rows_that_were_gone_before(self, col, deck, confirm, is_moved):
        """
        The user keeps the notes of the last unit, or has moved them to another deck. In the
        present one, some rows are deleted, and others are new.
        """
        confirm.reply = True
        deck.sync(*self.rows("last", range(40)))
        if is_moved:
            col.set_deck(col.find_cards(""), col.decks.id("Mine"))
        rows = self.rows("q", range(101, 108))
        deck.sync(*rows, confirm_replacement=confirm)
        assert len(confirm) == (not is_moved)
        confirm.clear()

        # Regression: the user was asked whether this is the right tab, because it has
        # "almost none of the 7 notes any more".
        new = self.rows("q", [108])
        stats = deck.sync(*rows[:4], *new, confirm_replacement=confirm)

        assert not confirm
        changes = {"created": 1, "unchanged": 4} | ({"deleted": 3} if is_moved else {})
        assert counts(stats) == changes

    @pytest.mark.parametrize("gid", ["0", None])
    def test_all_rows_are_others_in_the_tab_of_the_link(
        self, col, connect, students, confirm, sync_new_rows, gid
    ):
        """If the link here names none, the one on another computer may."""
        students("Ana")
        deck = connect(gid=gid)
        deck.sync(*self.rows("old"))
        if gid is None:
            move_marks(col, map(int, deck.info["note_types"]), "SHEET1#0")

        assert sync_new_rows(deck)[:2] == ({"created": 12}, [12])
        assert not confirm

    @pytest.mark.parametrize("count", [2, 12])
    def test_all_rows_are_others_but_some_notes_were_moved(
        self, col, deck, confirm, sync_new_rows, count
    ):
        """These stay in the deck of the user, whatever the rows say."""
        deck.sync(*self.rows("old"))
        cards = [note.cards()[0].id for note in deck.notes().values()]
        col.set_deck(cards[:count], col.decks.id("Mine"))

        changes, refused, _ = sync_new_rows(deck)

        assert confirm == [(self.DECK, 10, OTHER_ROWS)] * (count == 2)
        assert (changes, refused) == ({} if confirm else {"created": 12}, [])

    @pytest.mark.parametrize("count", [2, 3])
    def test_a_few_rows_are_others(self, deck, confirm, sync_new_rows, count):
        deck.sync(*self.rows("old", range(count)))

        changes, _, _ = sync_new_rows(deck)

        assert bool(confirm) == (count > 2)
        assert changes == ({} if confirm else {"created": 12, "deleted": 2})

    def test_all_rows_are_for_another_student(
        self, deck, students, confirm, sync_new_rows
    ):
        """No row asks for a note any more, but two still have the questions of some."""
        students("Ana", "Bia", auto_remove_disabled_students=True)
        deck.sync(*self.rows("old"))

        changes, refused, _ = sync_new_rows(deck, *self.rows("old", [1, 2], "Bia"))

        assert (changes, refused) == ({"created": 14}, [12])
        assert not confirm

    @pytest.fixture
    def made_elsewhere(self, col, connect):
        """
        Makes notes as if another computer had added the spreadsheet: they are in a deck of
        their own, and their note types have the same marks.
        """

        def make(*rows):
            other = connect("OTHER", "Another title")
            other.sync(*rows)
            note_types = map(int, other.info["note_types"])
            config_manager.forget_deck(config_manager.disconnect_deck(other.url))
            for note_type_id in note_types:
                kind = kind_of_type(col, note_type_id)
                put_mark(col, note_type_id, "SHEET1#", "Ana", kind)
            return col.find_cards('"deck:Sheets2Anki::Another title"')

        return make

    @pytest.mark.parametrize("is_moved", [False, True])
    @pytest.mark.parametrize(
        ("start", "synchronized", "reason"),
        [
            (1, "true", OTHER_QUESTIONS),
            (31, "true", OTHER_ROWS),
            (31, "false", OTHER_ROWS),
        ],
    )
    def test_notes_that_another_computer_made(
        self, col, deck, confirm, made_elsewhere, is_moved, start, synchronized, reason
    ):
        """
        The user has added another tab there, with the link of the button "Share", too. It
        is the first one now.
        """
        deck.sync(*self.rows("old"))
        new = self.rows("new", range(start, start + 32))
        there = new[12:] if start == 1 else new[:16]
        cards = made_elsewhere(*there)
        for row in there:
            row[3] = synchronized
        if is_moved:
            col.set_deck(cards, col.decks.id("Mine"))
        before = self.everything(col)

        # Regression: they have the questions of most rows. So nothing was asked, and the
        # notes in this deck got other questions, or were deleted.
        stats = deck.sync(*new, confirm_replacement=confirm)

        assert confirm == [(self.DECK, 12, reason)] * (not is_moved)
        assert (self.everything(col) == before) == (not is_moved)
        # But those that the user moved there tell that it is the right tab.
        assert bool(counts(stats)) == is_moved

    def test_rows_of_notes_that_another_computer_made_have_other_ids(
        self, col, deck, confirm, made_elsewhere
    ):
        """Their reviews must not end up with other questions, either. No row has 31 now."""
        rows, new = self.rows("old"), self.rows("new", range(31, 47))
        deck.sync(*rows)
        made_elsewhere(*new)
        before = self.everything(col)
        moved = [[str(n), *row[1:]] for n, row in enumerate(new, 32)]

        deck.sync(*rows, *moved, confirm_replacement=confirm)

        assert confirm == [(self.DECK, 15, OTHER_IDS)]
        assert self.everything(col) == before

    def test_the_warnings_after_a_refusal(self, deck, confirm):
        """What would happen to the notes does not matter then."""
        rows = self.rows("q", range(30))
        deck.sync(*rows)
        assert "no longer contains 12 of 30" in deck.sync(*rows[12:]).warnings[0]
        moved = [[str(n), *row[1:]] for n, row in enumerate(rows[12:])]

        # Regression: another one said that the rows get notes of their own, and that the
        # user should delete the old ones.
        stats = deck.sync(*moved, confirm_replacement=confirm)

        [warning] = stats.warnings
        assert "the questions of 18 notes have other IDs" in warning
        assert (counts(stats), stats.refused) == ({}, 1)
        confirm.reply = True
        stats = deck.sync(*moved, confirm_replacement=confirm)
        assert "the rows get notes of their own" in stats.warnings[0]
        assert stats.created and not stats.refused

    def test_all_rows_are_gone(self, col, deck, confirm):
        """That there is no row at all is no reason to delete anything."""
        deck.sync(*self.rows("old"))

        stats = deck.sync(confirm_replacement=confirm)

        assert "no valid rows" in stats.error_details[0]
        assert not confirm

    def test_the_other_tab_has_other_students(self, col, connect, students, confirm):
        """The notes of a row without their student stay, but they tell what tab it is."""
        students("Ana", "Bia")
        deck = connect(gid="0")
        deck.sync(*self.rows("old", range(6)), *self.rows("old", range(6, 12), "Bia"))
        before = self.everything(col)
        rows = [*self.rows("new", range(8)), *self.rows("new", range(8, 12), "Bia")]
        rows[11][3] = "false"

        # Regression: nine notes got other questions, because only their questions counted.
        stats = deck.sync(*rows, confirm_replacement=confirm)

        assert confirm == [(self.DECK, 12, OTHER_QUESTIONS)]
        assert counts(stats) == {} and self.everything(col) == before
        confirm.reply = True
        stats = deck.sync(*rows, confirm_replacement=confirm)
        assert counts(stats) == {"created": 2, "updated": 9}
        assert deck.sync(*rows, confirm_replacement=confirm).unchanged == 11
        assert len(confirm) == 2

    def test_the_rows_have_the_ids_of_other_students(self, col, deck, confirm):
        """Each one belongs to another student than the one above."""
        names = ["Ana", "Bia"] * 6
        rows = [[str(n), f"q{n}", "a", "true", who] for n, who in enumerate(names)]
        deck.sync(*rows)
        before = self.everything(col)
        moved = [[str(number + 1), *row[1:]] for number, row in enumerate(rows)]

        # Regression: all rows got new notes, and those with the reviews stayed behind.
        stats = deck.sync(*moved, confirm_replacement=confirm)

        assert confirm == [(self.DECK, 12, OTHER_IDS)]
        assert counts(stats) == {} and self.everything(col) == before
        confirm.reply = True
        stats = deck.sync(*moved, confirm_replacement=confirm)
        assert counts(stats) == {"created": 12, "deleted": 1}
        assert deck.sync(*moved, confirm_replacement=confirm).unchanged == 12
        assert len(confirm) == 2

    def test_a_note_that_stays_does_not_hide_the_others(self, deck, confirm):
        """All that have a row were numbered again, but these are only a few."""
        rows = self.rows("q", range(1, 5))
        deck.sync(*rows, ["9", "old", "a", "true", "Ana"])
        moved = [[str(n % 4 + 1), *row[1:]] for n, row in enumerate(rows, 1)]
        moved.append(["9", "new", "a", "false", "Ana"])

        deck.sync(*moved, confirm_replacement=confirm)

        assert confirm == [(self.DECK, 4, OTHER_IDS)]

    def test_notes_in_a_deck_of_the_user_do_not_hide_them(self, col, deck, confirm):
        # Regression: only the two that have the ID of a row counted. So they got other
        # questions, although the user had just refused that.
        rows = self.rows("q")
        deck.sync(*rows)
        moved = [[str(n + 10), *row[1:]] for n, row in enumerate(rows, 1)]
        deck.sync(*moved, confirm_replacement=confirm)
        cards = [note.cards()[0].id for note in deck.notes().values()]
        col.set_deck(cards, col.decks.id("Mine"))
        before = self.everything(col)

        stats = deck.sync(*moved, confirm_replacement=confirm)

        assert confirm == [(self.DECK, 12, OTHER_IDS)] * 2
        assert counts(stats) == {} and self.everything(col) == before

    @pytest.mark.parametrize("others", ["of another student", "not synchronized"])
    def test_other_rows_have_the_same_questions(self, deck, students, confirm, others):
        """Each student has rows of their own, or some rows are drafts."""
        students("Ana")
        rows = self.rows("q", range(1, 31))
        end = ["true", "Bia"] if "student" in others else ["false", "Ana"]
        same = [[f"draft {row[0]}", *row[1:3], *end] for row in rows]
        deck.sync(*rows, *same)

        # Regression: the user was told that the questions of 3 notes have other IDs.
        stats = deck.sync(*rows[3:], *same, confirm_replacement=confirm)

        assert not confirm
        assert counts(stats) == {"deleted": 3, "unchanged": 27}

    def test_another_student_since_the_rows_were_numbered_again(
        self, deck, students, confirm
    ):
        """The notes of the first one stay. They only matter if this one is back."""
        students("Ana")
        rows = self.rows("q", student="Ana, Bia")
        deck.sync(*rows)
        moved = [[str(n % 12 + 1), *row[1:]] for n, row in enumerate(rows, 1)]

        students("Bia")
        stats = deck.sync(*moved, confirm_replacement=confirm)

        assert not confirm
        assert counts(stats) == {"created": 12}
        students("Ana", "Bia")
        assert not counts(deck.sync(*moved, confirm_replacement=confirm))
        assert confirm == [(self.DECK, 12, OTHER_IDS)]

    def test_a_subdeck_that_the_user_moved(self, col, deck, confirm):
        """Its notes are where the add-on puts those of a spreadsheet, but in another deck."""
        rows = self.rows("q", range(30))
        deck.sync(*rows)
        col.decks.rename(col.decks.id("Sheets2Anki::Biology::Ana"), "Exam::Ana")
        new = range(30, 33)
        deck.sync(*rows, *self.rows("new", new))

        # Regression: only the new ones counted, so the user was told that almost all
        # questions are others now.
        stats = deck.sync(
            *rows, *self.rows("corrected", new), confirm_replacement=confirm
        )

        assert not confirm
        assert counts(stats) == {"unchanged": 30, "updated": 3}

    def test_copies_that_the_user_made(self, col, deck, confirm):
        """They have no IDs, so they do not tell whether the rows have other ones now."""
        rows = self.rows("q")
        deck.sync(*rows)
        for note in deck.notes().values():
            copy = col.new_note(note.note_type())
            copy["QUESTION"] = note["QUESTION"]
            col.add_note(copy, col.decks.id("Mine"))
            col.remove_notes([note.id])

        stats = deck.sync(*rows, confirm_replacement=confirm)

        assert counts(stats) == {"created": 12}
        assert not confirm

    def test_old_notes_in_a_deck_of_the_user(self, col, deck, confirm):
        """They do not count if another note tells that this is still the same tab."""
        confirm.reply = True
        rows = self.rows("q")
        deck.sync(*rows)
        cards = [note.cards()[0].id for note in deck.notes().values()]
        col.set_deck(cards, col.decks.id("Mine"))
        new = [[str(n + 100), *row[1:]] for n, row in enumerate(rows, 1)]
        assert deck.sync(*new, confirm_replacement=confirm).created == 12
        assert len(confirm) == 1

        new[0][1] = "corrected"
        stats = deck.sync(*new, confirm_replacement=confirm)

        assert counts(stats) == {"updated": 1, "unchanged": 11}
        assert len(confirm) == 1

    @pytest.mark.parametrize("change", ["students", "rows"])
    def test_nothing_is_synchronized(self, deck, students, confirm, change):
        """Then no question ends up with other reviews."""
        rows = self.rows("q")
        deck.sync(*rows)
        moved = [[str(n % 12 + 1), *row[1:]] for n, row in enumerate(rows, 1)]
        if change == "students":
            students("Bia")
        else:
            moved = [[*row[:3], "false", *row[4:]] for row in moved]

        stats = deck.sync(*moved, confirm_replacement=confirm)

        assert not confirm
        assert not stats.has_changes()

    def test_notes_the_user_kept_before_do_not_count(self, deck, confirm):
        """The add-on asks about these again anyway."""
        rows = self.rows("q", range(40))
        deck.sync(*rows)
        assert cols.KEPT_TAG in deck.sync(rows[0]).warnings[0]

        rows[0][1] = "corrected"
        stats = deck.sync(rows[0], confirm_replacement=confirm)

        assert not confirm
        assert counts(stats) == {"updated": 1}

    def test_notes_that_stay_do_not_count(self, deck, students, confirm):
        """Those of a disabled student stay as they are, whatever the rows say."""
        deck.sync(*self.rows("q", student="Ana, Bia"))
        students("Ana")
        deck.sync(*self.rows("new", student="Bia"), *self.rows("mine", range(20, 23)))

        rows = [*self.rows("mine", [20]), *self.rows("corrected", [21, 22])]
        stats = deck.sync(
            *self.rows("new", student="Bia"), *rows, confirm_replacement=confirm
        )

        assert not confirm
        assert counts(stats) == {"updated": 2, "unchanged": 1}

    def test_what_is_only_judged_once(self, col, deck, confirm):
        """
        Which notes in other decks are ours is decided in the first sync after an update,
        and then remembered. The questions of another tab must not decide.
        """
        rows = self.rows("old", range(1, 31))
        deck.sync(*rows)
        notes = deck.notes()
        cards = [notes[f"Ana_{i}"].cards()[0].id for i in range(1, 6)]
        col.set_deck(cards, col.decks.id("Difficult"))
        deck.as_in_303()

        deck.sync(*self.rows("new", range(1, 31)), confirm_replacement=confirm)

        assert len(confirm) == 1
        assert deck.info["unclear_notes"] == {}
        rows[0][1] = "corrected"
        stats = deck.sync(*rows, confirm_replacement=confirm)
        assert counts(stats) == {"unchanged": 29, "updated": 1}

    def test_what_a_refused_sync_found_out(self, deck, confirm):
        """The settings were lost, and half of the rows are numbered again."""
        rows = self.rows("q", range(1, 27))
        deck.sync(*rows, *self.rows("q", (30, 31), "Bia"))
        deck.as_in_303(note_types={})
        before = deck.info
        corrected = self.rows("corrected", (30, 31), "Bia")
        moved = [["1", "new", "a", "true", "Ana"], *rows[13:]]
        moved += [[str(i), *row[1:]] for i, row in enumerate(rows[:12], 2)]

        stats = deck.sync(*moved, *corrected, confirm_replacement=confirm)

        assert confirm == [(self.DECK, 12, OTHER_IDS)] and counts(stats) == {}
        assert deck.info == before
        # Regression: the settings knew the note type of Ana from then on. So the other one
        # counted as that of another spreadsheet, and Bia got new notes.
        stats = deck.sync(*rows, *corrected, confirm_replacement=confirm)
        assert counts(stats) == {"unchanged": 26, "updated": 2}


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
        assert "the content of the last row that has its ID" in stats.error_details[0]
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

    def test_a_switched_off_row_wins_over_an_active_one(self, deck, students):
        students("Ana", "Ana_B")
        deck.sync(["1", "q", "a", "true", "Ana_B"])

        stats = deck.sync(
            ["1", "q", "a", "false", "Ana_B"], ["B_1", "q", "a", "true", "Bia"]
        )

        assert counts(stats) == {}
        assert set(deck.notes()) == {"Ana_B_1"}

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
        assert "another question: Ana_2." in stats.warnings[0]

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
