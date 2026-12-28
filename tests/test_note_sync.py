"""What a sync does to the notes of a real collection."""

import copy
import random
import unicodedata

import pytest

from src import anki_ops
from src import config_manager
from src import note_sync
from src import note_types
from src import templates_and_definitions as cols
from src.naming import BASIC
from src.naming import CLOZE
from src.naming import REVERSE
from src.note_sync import KeyParts
from src.note_sync import is_mass_deletion
from src.note_sync import split_key
from src.student_manager import remove_student_data

pytestmark = pytest.mark.integration

FULL = ("ID", "QUESTION", "ANSWER", "SYNC", "STUDENTS", "REVERSE", "TOPIC")


def counts(stats):
    """Returns what a sync did, for compact comparisons."""
    return {
        name: getattr(stats, name)
        for name in ("created", "updated", "deleted", "unchanged", "errors")
        if getattr(stats, name)
    }


def kind_of(note):
    return note.note_type()["name"].rsplit(" - ", 1)[1]


def deck_names(col, note):
    return {col.decks.name(card.did) for card in note.cards()}


@pytest.fixture
def deck(connect, students):
    """A connected spreadsheet with the students Ana and Bia enabled."""
    students("Ana", "Bia")
    return connect()


@pytest.fixture
def use_note_type(col):
    """Gives all notes of a deck another note type of the same kind."""

    def change(note_type_id, deck):
        for note in deck.notes().values():
            info = col.models.change_notetype_info(
                old_notetype_id=note.mid, new_notetype_id=note_type_id
            )
            info.input.note_ids.append(note.id)
            col.models.change_notetype_of_notes(info.input)

    return change


@pytest.fixture
def add_by_hand(col, deck):
    """Adds a note to the local deck, with the note type of a synchronized one."""

    def add(note_id, question="mine"):
        note = col.new_note(deck.notes()["Ana_1"].note_type())
        note["ID"], note["QUESTION"] = note_id, question
        col.add_note(note, deck.deck_id)
        return note

    return add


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
    def test_a_second_sync_changes_nothing(self, deck):
        rows = [
            ["1", "{{c1::a}}", "b", "true", "Ana, Bia", "rev", "Topic: x (y)"],
            ["2", "decomposed cafe\u0301", "\u00e9", "true", "Ana", "r", "Cafe\u0301"],
            ["3", "control \x0b char\x7f", "nbsp\u00a0", "true", "", "", 'say "hi"'],
            ["4", "<b>&amp;</b> & <", "a::b", "true", "Bia", "", "::"],
        ]
        assert "errors" not in counts(deck.sync(*rows, headers=FULL))

        again = deck.sync(*rows, headers=FULL)

        assert set(counts(again)) == {"unchanged"}, again.update_details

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
    def test_removed_rows(self, deck):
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
        assert stats.deletion_details[0] == {
            "student_note_id": "Ana_2",
            "student": "Ana",
            "note_id": "2",
            "reason": "obsolete",
            "question": "q2",
        }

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

    def test_a_refusal_is_remembered(self, connect, students):
        # Regression: after a refusal, the notes of the new rows counted too. The old ones
        # were a small part then, and the next sync deleted them without a question.
        students("Ana")
        deck = connect()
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
        deck = connect()
        stats = deck.sync(*new, confirm_deletion=confirm)
        assert asked == [(5, 5), (5, 35), (5, 35)]
        assert "no longer contains 5 of 35 notes" in stats.warnings[0]
        assert len(deck.notes()) == 35

        reply = True
        assert deck.sync(*new, confirm_deletion=confirm).deleted == 5
        # The answer was given, so a few rows less need no question.
        assert deck.sync(*new[1:], confirm_deletion=confirm).deleted == 1
        assert len(asked) == 4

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
        config_manager.update_deck_info(
            deck.key, note_types={str(note.mid): "Sheets2Anki - Biology - Basic"}
        )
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
        config_manager.update_deck_info(deck.key, note_types={})

        stats = deck.sync(*rows[:-1])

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
        config_manager.update_deck_info(deck.key, note_types={})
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
        config_manager.update_deck_info(deck.key, note_types={})
        cloze[1] = "{{c1::corrected}}"

        assert counts(deck.sync(same, cloze)) == {"unchanged": 1, "updated": 1}

    def test_a_corrected_cloze_with_a_reverse_note(self, deck, study):
        # Regression: that counted as two corrected questions, because the reverse note has
        # it without the markup. So the rest of the deck was too small to tell.
        same = ["1", "q", "a", "true", "Ana"]
        deck.sync(same, ["2", "{{c1::x}}", "a", "true", "Ana", "1"], headers=FULL)
        for note in deck.notes().values():
            study(note)
        config_manager.update_deck_info(deck.key, note_types={}, unclear_notes={})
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
        config_manager.update_deck_info(deck.key, note_types={}, unclear_notes={})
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
            config_manager.update_deck_info(deck.key, note_types={})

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

    def test_copies_go_together_with_their_row(self, col, deck, add_by_hand):
        # Regression: every sync deleted one of them.
        rows = [[str(number), "q", "a", "true", "Ana"] for number in range(1, 6)]
        deck.sync(*rows)
        for _ in range(2):
            add_by_hand("Ana_1", "copy")
        # One the user moved elsewhere stays, as always.
        moved = add_by_hand("Ana_1", "moved")
        col.set_deck([moved.cards()[0].id], col.decks.id("Mine"))

        assert counts(deck.sync(*rows[1:])) == {"unchanged": 4, "deleted": 3}
        assert counts(deck.sync(*rows[1:])) == {"unchanged": 4}

        assert set(deck.notes()) == {"Ana_2", "Ana_3", "Ana_4", "Ana_5"}
        assert col.get_note(moved.id)["QUESTION"] == "moved"

    def test_copies_count_for_the_question_before_a_deletion(self, deck, add_by_hand):
        deck.sync(["1", "q", "a", "true", "Ana"])
        for _ in range(2):
            add_by_hand("Ana_1", "copy")
        asked = []

        deck.sync(
            ["2", "q", "a", "true", "Ana"], confirm_deletion=lambda *a: asked.append(a)
        )

        assert asked == [("Sheets2Anki::Biology", 3, 3, [])]

    @pytest.mark.parametrize("studied", ["first", "second"])
    def test_two_notes_of_rows_with_the_same_id(self, col, deck, study, studied):
        # Regression: version 3.0.3 made two notes of two new rows with the same ID. The
        # first sync after an update wrote the text of one row into the note of the other.
        rows = (["1", "first", "a", "true", "Ana"], ["1", "second", "b", "true", "Ana"])
        deck.sync(rows[0])
        first = deck.notes()["Ana_1"]
        second = col.new_note(first.note_type())
        second.fields = list(first.fields)
        second["QUESTION"], second["ANSWER"] = "second", "b"
        second.tags = list(first.tags)
        col.add_note(second, first.cards()[0].did)
        notes = {"first": first, "second": second}
        study(notes[studied])

        assert counts(deck.sync(*rows)) == {"unchanged": 1, "errors": 1}
        # The user corrects the ID of the second row.
        assert counts(deck.sync(rows[0], ["3", *rows[1][1:]])) == {
            "created": 1,
            "unchanged": 1,
        }
        for text, note in notes.items():
            assert col.get_note(note.id)["QUESTION"] == text


class TestNotesOfTheUser:
    """What the user added by hand stays, even with the note types of the add-on."""

    ROWS = tuple([str(n), f"q{n}", "a", "true", "Ana"] for n in range(5))

    @pytest.mark.parametrize("note_id", ["mine", "77", "my_77", "Anabel_77", ""])
    def test_an_id_of_their_own(self, col, deck, add_by_hand, note_id):
        # Regression: the next sync deleted the note, because no row has its ID.
        deck.sync(*self.ROWS)
        mine = add_by_hand(note_id)

        assert counts(deck.sync(*self.ROWS)) == {"unchanged": 5}
        assert col.get_note(mine.id)["QUESTION"] == "mine"

    def test_they_do_not_count_as_notes_of_the_spreadsheet(self, deck, add_by_hand):
        deck.sync(*self.ROWS)
        for number in range(10):
            add_by_hand(f"mine {number}")
        asked = []

        deck.sync(
            ["9", "q", "a", "true", "Ana"], confirm_deletion=lambda *a: asked.append(a)
        )

        assert asked == [("Sheets2Anki::Biology", 5, 5, [])]

    @pytest.mark.parametrize("are_moved", [False, True])
    def test_they_tell_nothing_after_the_settings_were_lost(
        self, col, deck, add_by_hand, are_moved
    ):
        # Regression: because of them, the others with their note type were not recognized.
        # The corrected row got a new note, without the review history.
        rows = [list(row) for row in self.ROWS[:4]]
        rows += [[str(n), f"q{n}", "a", "true", "Bia"] for n in range(5, 10)]
        deck.sync(*rows)
        mine = [add_by_hand(note_id) for note_id in ("mine", "77", "78", "x", "")]
        if are_moved:
            notes = [deck.notes()[f"Ana_{n}"] for n in range(4)]
            cards = [note.card_ids()[0] for note in notes]
            col.set_deck(cards, col.decks.id("Favorites"))
        config_manager.update_deck_info(deck.key, note_types={}, unclear_notes={})
        rows[1][1] = "corrected"

        stats = deck.sync(*rows)

        assert counts(stats) == {"updated": 1, "unchanged": 8}
        assert not stats.warnings
        assert all(col.get_note(note.id)["QUESTION"] == "mine" for note in mine)

    def test_a_note_type_of_their_own(self, col, deck):
        # Regression: version 3.0.3 registered every note type with a card in the local
        # deck. All notes of it with a field "ID" were deleted.
        deck.sync(*self.ROWS)
        note_type = col.models.copy(deck.notes()["Ana_1"].note_type())
        note_type["name"] = "Vocabulary"
        col.models.update_dict(note_type)
        mine = col.new_note(note_type)
        mine["ID"], mine["QUESTION"] = "Ana_77", "mine"
        col.add_note(mine, deck.deck_id)
        config_manager.register_note_types(deck.url, {note_type["id"]: "Vocabulary"})

        assert counts(deck.sync(*self.ROWS)) == {"unchanged": 5}
        assert col.get_note(mine.id)["QUESTION"] == "mine"

    @pytest.mark.parametrize("registered_for", ["Ana - Silva", "Silva"])
    def test_a_name_an_older_version_misunderstood(
        self, col, deck, students, registered_for
    ):
        # Version 3.0.3 took everything after the last " - " for the student.
        students("Ana - Silva", "Silva")
        deck.sync(
            ["1", "q", "a", "true", "Ana - Silva"], ["2", "q", "a", "true", "Bia"]
        )
        note = deck.notes()["Ana - Silva_1"]
        name = f"Sheets2Anki - Biology - {registered_for} - Basic"
        config_manager.update_deck_info(deck.key, note_types={str(note.mid): name})

        stats = deck.sync(["3", "q", "a", "true", "Silva"])

        # The note is the add-on's under both names, so it goes with its row.
        assert counts(stats) == {"created": 1, "deleted": 1}
        assert set(deck.notes()) == {"Silva_3"}

    def test_a_misunderstood_name_of_a_note_moved_elsewhere(self, col, deck, students):
        students("Ana - Silva", "Silva")
        row = ["1", "q", "a", "true", "Ana - Silva"]
        deck.sync(row)
        (note,) = deck.notes().values()
        name = "Sheets2Anki - Biology - Silva - Basic"
        config_manager.update_deck_info(deck.key, note_types={str(note.mid): name})
        col.set_deck([note.cards()[0].id], col.decks.id("Favorites"))

        # It gets the note type of the student.
        assert counts(deck.sync(row)) == {"updated": 1}
        assert counts(deck.sync(row)) == {"unchanged": 1}
        assert deck_names(col, note) == {"Favorites"}

    def test_a_card_in_another_deck(self, col, deck):
        # Regression: a note that lost its row was deleted with all of its cards.
        cloze = ["9", "{{c1::a}} {{c2::b}}", "", "true", "Ana"]
        deck.sync(cloze, *self.ROWS)
        note = deck.notes()["Ana_9"]
        moved = note.cards()[1].id
        col.set_deck([moved], col.decks.id("Favorites"))

        assert counts(deck.sync(*self.ROWS)) == {"unchanged": 5, "deleted": 1}

        assert [card.id for card in col.get_note(note.id).cards()] == [moved]
        assert "Ana_9" not in deck.notes()


class TestSpreadsheetsWithTheSameTitle:
    """Version 3.0.3 did not remember a disconnected deck. Its notes are still there."""

    OLD = tuple([str(n), f"old {n}", "a", "true", "Ana"] for n in range(4))
    NEW = tuple([str(n), f"new {n}", "b", "true", "Ana"] for n in range(3))

    def test_do_not_take_over_each_others_notes(self, col, connect, students, study):
        # Regression: the notes of the first one were overwritten or deleted.
        students("Ana")
        first = connect("S1")
        first.sync(*self.OLD)
        before = {key: study(note).id for key, note in first.notes().items()}
        first.forget()

        second = connect("S2")
        stats = second.sync(*self.NEW)

        assert counts(stats) == {"created": 3}
        (warning,) = stats.warnings
        assert "3 note(s) in Anki have the 'ID' of a row" in warning
        assert "Ana_0, Ana_1, Ana_2" in warning
        assert len(before) == 4
        for card_id in before.values():
            card = col.get_card(card_id)
            assert card.ivl == 30
            assert card.note()["QUESTION"].startswith("old")
        stats = second.sync(*self.NEW)
        assert counts(stats) == {"unchanged": 3}
        assert not stats.warnings

    def test_even_if_there_are_only_a_few(self, connect, students):
        students("Ana")
        first = connect("S1")
        first.sync(*self.OLD[:2])
        before = list(first.notes().values())
        first.forget()

        assert counts(connect("S2").sync(*self.NEW)) == {"created": 3}
        for note in before:
            note.load()
            assert note["QUESTION"].startswith("old")

    @pytest.mark.parametrize(("in_both", "are_moved"), [(2, True), (3, False)])
    def test_a_copy_of_the_spreadsheet(self, connect, students, in_both, are_moved):
        """
        If most notes elsewhere also exist in this deck, they are those of a copy that has a
        deck of its own. If not, the user moved them, and version 3.0.3 made some again.
        """
        students("Ana")
        rows = [[str(n), f"q{n}", "a", "true", "Ana"] for n in range(8)]
        first, second = connect("S1"), connect("S2")
        first.sync(*rows[:4])
        second.sync(*rows[4:], *rows[:in_both])
        (note_type,) = first.info["note_types"]
        first.forget()

        stats = second.sync(*rows)

        assert stats.created == (0 if are_moved else 1)
        assert (note_type in second.info["note_types"]) is are_moved

    @pytest.fixture
    def in_one_deck(self, connect, students, study):
        """
        Version 3.0.3 gave the new one the deck of the old one. There, the old one has the
        only note of a student.
        """
        students("Ana", "Bia", auto_remove_disabled_students=True)
        first = connect("S1")
        first.sync(["1", "old", "a", "true", "Bia"])
        note = study(first.notes()["Bia_1"]).note()
        deck_id = first.deck_id
        first.forget()
        second = connect("S2")
        config_manager.link_local_deck(second.key, deck_id, "Sheets2Anki::Biology")
        assert counts(second.sync(*self.NEW)) == {"created": 3}
        return second, note

    @pytest.mark.parametrize("are_settings_lost", [False, True])
    def test_a_note_of_the_old_one_stays(self, in_one_deck, are_settings_lost):
        second, note = in_one_deck
        if are_settings_lost:
            config_manager.update_deck_info(second.key, note_types={}, unclear_notes={})

        # Regression: those of the new one seemed to prove that it was one of theirs. It
        # was deleted, because the row is not for this student.
        assert counts(second.sync(*self.NEW)) == {"unchanged": 3}

        note.load()
        assert note["QUESTION"] == "old"

    @pytest.mark.parametrize("are_settings_lost", [False, True])
    def test_the_new_one_gets_a_row_for_the_same_student(
        self, in_one_deck, are_settings_lost
    ):
        second, note = in_one_deck
        rows = [list(row) for row in self.NEW]
        rows[1][4] = "Ana, Bia"
        if are_settings_lost:
            assert second.sync(*rows).created == 1
            config_manager.update_deck_info(second.key, note_types={}, unclear_notes={})
            stats = second.sync(*rows)
            assert counts(stats) == {"unchanged": 4}
            assert not stats.warnings
        else:
            # Regression: it got the text of this row.
            assert second.sync(*rows).created == 1

        # Only the note of the row goes with the row.
        assert counts(second.sync(*self.NEW)) == {"deleted": 1, "unchanged": 3}
        note.load()
        assert note["QUESTION"] == "old"

    def test_a_note_of_the_new_one_among_those_of_the_old_one(
        self, col, connect, students, use_note_type
    ):
        """It is the only one that goes on."""
        students("Ana")
        first = connect("S1")
        first.sync(*self.OLD)
        (old_type,) = {note.mid for note in first.notes().values()}
        first.forget()
        second = connect("S2")
        second.sync(self.NEW[1])
        note = second.notes()["Ana_1"]
        assert note["QUESTION"] == "new 1"
        use_note_type(old_type, second)

        stats = second.sync(*self.NEW)

        assert counts(stats) == {"updated": 1, "created": 2}
        assert col.get_note(note.id).mid != old_type
        (warning,) = stats.warnings
        assert "another question: Ana_0, Ana_2." in warning


class TestTheDeckOfLastYear:
    """
    The user keeps it elsewhere, and does not synchronize it any more. Version 3.0.3 gave
    its notes the same note types as those of this year's spreadsheet of the same title.
    """

    OLD = tuple([str(n), f"old {n}", "a", "true", "Ana"] for n in range(1, 6))
    NEW = tuple([str(n), f"new {n}", "b", "true", "Ana"] for n in range(1, 4))
    BIAS = tuple([str(n), f"old {n}", "a", "true", "Bia"] for n in (8, 9))
    NEW_BIA = ("9", "new 9", "b", "true", "Bia")
    # Rows without a counterpart in the spreadsheet of last year
    MORE = tuple([f"x{n}", f"new x{n}", "b", "true", "Ana"] for n in range(9))
    PREFIX = "Sheets2Anki - Biology"

    @pytest.fixture
    def last_year(self, col, connect, students, study):
        """The notes of last year. They have been studied more often than the new ones."""
        students("Ana", "Bia")
        first = connect("S1")
        first.sync(*self.OLD, *self.BIAS)
        notes = first.notes()
        for note in notes.values():
            study(note, reviews=20)
        col.decks.rename(first.deck_id, "Last year")
        first.forget()
        return notes

    @pytest.fixture
    def this_year(self, last_year, connect, use_note_type):
        """The connected spreadsheet, with the note types of last year."""
        second = connect("S2")
        second.sync(*self.NEW)
        use_note_type(last_year["Ana_1"].mid, second)
        shared = {
            str(last_year["Ana_1"].mid): f"{self.PREFIX} - Ana - Basic",
            str(last_year["Bia_9"].mid): f"{self.PREFIX} - Bia - Basic",
        }
        config_manager.update_deck_info(second.key, note_types=shared)
        return second

    @pytest.fixture
    def unchanged(self, col, last_year):
        """Fails the test if anything happened to the notes of last year."""
        yield
        for key, note in last_year.items():
            now = col.get_note(note.id)
            assert (now["QUESTION"], now.mid) == (f"old {key[-1]}", note.mid)

    @pytest.mark.parametrize("registered", ["shared", "unused", "none"])
    def test_a_new_row(self, col, this_year, unchanged, registered):
        """It does not get the note of last year that has its ID."""
        if registered != "shared":
            name = f"{self.PREFIX} - Ana - Basic"
            unused = note_types.create_model(col, name, "Basic")["id"]
            info = {str(unused): name} if registered == "unused" else {}
            config_manager.update_deck_info(this_year.key, note_types=info)
        rows = (*self.NEW, ["4", "new 4", "b", "true", "Ana"])

        # Regression: the question of last year was overwritten, and no card appeared in
        # the deck of this year.
        stats = this_year.sync(*rows)

        assert stats.created == 1
        assert set(this_year.notes()) == {"Ana_1", "Ana_2", "Ana_3", "Ana_4"}
        assert not stats.warnings
        assert counts(this_year.sync(*rows)) == {"unchanged": 4}

    def test_a_new_spreadsheet(self, last_year, connect, unchanged):
        """It does not get the note types either, although they have the right names."""
        second = connect("S2")

        assert counts(second.sync(*self.NEW)) == {"created": 3}

        assert str(last_year["Ana_1"].mid) not in second.info["note_types"]

    def test_a_row_with_the_same_question(self, this_year, unchanged):
        """The new spreadsheet may be a copy of the old one."""
        stats = this_year.sync(*self.NEW, self.OLD[3])

        assert counts(stats) == {"unchanged": 3, "created": 1}
        assert "Ana_4" in this_year.notes()

    def test_a_changed_row(self, this_year, unchanged):
        # Regression: the note with more reviews was the one that got the text.
        stats = this_year.sync(["1", "?", "!", "true", "Ana"], *self.NEW[1:])

        assert counts(stats) == {"unchanged": 2, "updated": 1}
        assert this_year.notes()["Ana_1"]["QUESTION"] == "?"
        assert not stats.warnings

    def test_a_new_student(self, this_year, unchanged):
        """The notes of the others tell where those of the student come from."""
        stats = this_year.sync(*self.NEW, self.NEW_BIA)

        assert counts(stats) == {"unchanged": 3, "created": 1}
        assert this_year.notes()["Bia_9"]["QUESTION"] == "new 9"

    def test_each_student_counts_alone(self, this_year, unchanged):
        """All together, few notes have a counterpart in the deck of last year."""
        rows = (*self.NEW, *self.MORE, self.NEW_BIA)
        this_year.sync(*rows)

        stats = this_year.sync(*rows, self.BIAS[0])

        assert counts(stats) == {"unchanged": len(rows), "created": 1}
        assert "Bia_8" in this_year.notes()

    def test_a_larger_spreadsheet(self, this_year, unchanged):
        rows = (*self.NEW, *self.MORE)
        this_year.sync(*rows)

        # Regression: only few notes have a counterpart, so the one of last year was taken
        # for a note the user had moved, and got the text of the new row.
        stats = this_year.sync(*rows, ["4", "new 4", "b", "true", "Ana"])

        assert counts(stats) == {"unchanged": len(rows), "created": 1}
        assert this_year.notes()["Ana_4"]["QUESTION"] == "new 4"
        (warning,) = stats.warnings
        assert "another question: Ana_4." in warning

    def test_a_deck_with_few_notes(self, col, this_year, unchanged):
        """That none of them has a counterpart proves nothing."""
        col.remove_notes([note.id for note in this_year.notes().values()])
        rows = self.MORE[:2]
        this_year.sync(*rows)

        stats = this_year.sync(*rows, ["4", "new 4", "b", "true", "Ana"])

        assert counts(stats) == {"unchanged": 2, "created": 1}
        assert this_year.notes()["Ana_4"]["QUESTION"] == "new 4"

    @pytest.mark.parametrize("left", [1, 2])
    def test_a_few_notes_of_last_year(self, col, last_year, this_year, unchanged, left):
        """The user deleted most of them, long before this year's row with their ID."""
        gone = [last_year.pop(f"Ana_{n}").id for n in range(1, 6 - left)]
        col.remove_notes(gone)
        this_year.sync(*self.NEW)

        # Regression: they were taken for notes the user had moved, and got the text of
        # the new rows.
        stats = this_year.sync(
            *self.NEW, *[[f"{n}", f"new {n}", "b", "true", "Ana"] for n in (4, 5)]
        )

        assert counts(stats) == {"unchanged": 3, "created": 2}
        assert this_year.notes()["Ana_5"]["QUESTION"] == "new 5"
        assert "another question" in stats.warnings[0]

    def test_a_note_that_goes_on(self, col, this_year):
        """Once its question told that it is this year's, the text may change."""
        col.remove_notes([note.id for note in this_year.notes().values()])
        rows = (*self.NEW, self.OLD[4])
        this_year.sync(*rows)
        assert "Ana_5" not in this_year.notes()

        stats = this_year.sync(*self.NEW, ["5", "corrected", "a", "true", "Ana"])

        assert counts(stats) == {"unchanged": 3, "updated": 1}
        assert not stats.warnings

    @pytest.mark.parametrize("is_moved_here", [False, True])
    def test_a_question_that_comes_back(self, col, last_year, this_year, is_moved_here):
        """From then on the note is this year's, too, so its text may change."""
        rows = (*self.NEW, *self.MORE)
        this_year.sync(*rows)
        if is_moved_here:
            col.set_deck(last_year["Ana_4"].card_ids(), this_year.deck_id)
        assert this_year.sync(*rows, self.OLD[3]).unchanged == len(rows) + 1

        stats = this_year.sync(*rows, ["4", "corrected", "a", "true", "Ana"])

        assert counts(stats) == {"unchanged": len(rows), "updated": 1}
        assert col.get_note(last_year["Ana_4"].id)["QUESTION"] == "corrected"

    def test_all_rows_were_replaced(self, this_year, unchanged):
        """The notes that are deleted now tell that last year's are not this year's."""
        this_year.sync(*self.NEW)

        stats = this_year.sync(self.OLD[3], confirm_deletion=lambda *_: True)

        assert counts(stats) == {"created": 1, "deleted": 3}

    def test_a_note_of_last_year_in_the_deck_of_this_year(
        self, col, last_year, this_year, unchanged, students
    ):
        """The user moved it there. Neither a new row nor a removal is meant for it."""
        this_year.sync(*self.NEW)
        cards = last_year["Ana_5"].cards()
        col.set_deck([card.id for card in cards], this_year.deck_id)

        assert counts(this_year.sync(*self.NEW)) == {"unchanged": 3}
        new = ["5", "new 5", "b", "true", "Ana"]
        stats = this_year.sync(*self.NEW, new)

        assert counts(stats) == {"unchanged": 3, "created": 1}
        assert "another question: Ana_5." in stats.warnings[0]
        students("Bia", auto_remove_disabled_students=True)
        assert remove_student_data(col, {"Ana"}) == 4
        assert this_year.notes().keys() == {"Ana_5"}

    def test_what_may_be_of_last_year_is_remembered(self, col, last_year, this_year):
        """So it does not matter what happens to the questions, or where a note is."""
        this_year.sync(*self.NEW)
        unclear = {}
        for note in last_year.values():
            unclear.setdefault(str(note.mid), []).append(note.id)
        assert this_year.info["unclear_notes"] == unclear

        card = this_year.notes()["Ana_1"].cards()[0]
        col.set_deck([card.id], col.decks.id("Mine"))
        rows = (["1", "corrected", "b", "true", "Ana"], *self.NEW[1:])

        assert counts(this_year.sync(*rows)) == {"unchanged": 2, "updated": 1}
        assert this_year.info["unclear_notes"] == unclear

    def test_the_deck_of_this_year_was_emptied(self, col, this_year, unchanged):
        col.remove_notes([note.id for note in this_year.notes().values()])

        stats = this_year.sync(*self.NEW, self.OLD[3])

        # Nothing but its question tells that the last one may go on.
        assert counts(stats) == {"created": 3, "unchanged": 1}
        (warning,) = stats.warnings
        assert "3 note(s) in Anki have the 'ID' of a row, but another qu" in warning


class TestMovedNotes:
    """Notes the user moved out of the deck. They are changed where they are."""

    ROWS = tuple([str(n), f"q{n}", "a", "true", "Ana"] for n in range(1, 5))
    BIAS = tuple([str(n), f"q{n}", "a", "true", "Bia"] for n in range(5, 9))

    @pytest.fixture
    def move(self, col, deck):
        def move_away(*keys):
            cards = [deck.notes()[key].cards()[0].id for key in keys]
            col.set_deck(cards, col.decks.id("Favorites"))

        return move_away

    def edited(self, rows):
        return [
            [row_id, f"{question}, corrected", "b", *rest]
            for row_id, question, _, *rest in rows
        ]

    def test_all_of_a_student(self, deck, move):
        deck.sync(*self.ROWS, *self.BIAS)
        move("Ana_1", "Ana_2", "Ana_3", "Ana_4")

        assert counts(deck.sync(*self.edited(self.ROWS), *self.BIAS)) == {
            "updated": 4,
            "unchanged": 4,
        }
        assert set(deck.notes()) == {"Bia_5", "Bia_6", "Bia_7", "Bia_8"}

    @pytest.mark.parametrize("moved", [2, 3])
    def test_some_of_a_student(self, deck, move, moved):
        rows = [[str(n), f"q{n}", "a", "true", "Ana"] for n in range(2 * moved)]
        deck.sync(*rows)
        move(*(f"Ana_{n}" for n in range(moved)))

        assert counts(deck.sync(*self.edited(rows))) == {"updated": len(rows)}
        assert len(deck.notes()) == moved

    def test_all_notes(self, deck, move):
        deck.sync(*self.ROWS)
        move("Ana_1", "Ana_2", "Ana_3", "Ana_4")
        new = ("9", "new", "a", "true", "Ana")

        stats = deck.sync(*self.edited(self.ROWS[:2]), *self.ROWS[2:], new)

        assert counts(stats) == {"updated": 2, "unchanged": 2, "created": 1}
        assert set(deck.notes()) == {"Ana_9"}

    @pytest.mark.parametrize("corrected", [3, 4])
    def test_most_questions_were_corrected(self, deck, move, corrected):
        # Regression: whether they came from this spreadsheet was judged by their questions
        # every time. So the student got new notes, without the review history.
        deck.sync(*self.ROWS)
        move("Ana_1", "Ana_2", "Ana_3", "Ana_4")
        assert counts(deck.sync(*self.ROWS)) == {"unchanged": 4}
        rows = (*self.edited(self.ROWS[:corrected]), *self.ROWS[corrected:])

        stats = deck.sync(*rows)

        assert stats.updated == corrected
        assert counts(deck.sync(*rows)) == {"unchanged": 4}
        assert not deck.notes()

    def test_most_rows_were_deleted(self, deck, move):
        rows = [[str(n), f"q{n}", "a", "true", "Ana"] for n in range(10)]
        deck.sync(*rows)
        move(*(f"Ana_{n}" for n in range(10)))
        assert counts(deck.sync(*rows[:4])) == {"unchanged": 4}

        # Regression: most of the notes had no row, so the others were given up as well.
        stats = deck.sync(*self.edited(rows[:1]), *rows[1:4])

        assert counts(stats) == {"updated": 1, "unchanged": 3}

    def test_a_row_was_deleted_after_the_settings_were_lost(self, deck, move):
        deck.sync(*self.ROWS[:2], *self.BIAS)
        move("Ana_1", "Ana_2")
        config_manager.update_deck_info(deck.key, note_types={}, unclear_notes={})

        # Regression: the note without a row was a reason to make the other one again.
        stats = deck.sync(self.ROWS[0], *self.BIAS)

        assert counts(stats) == {"unchanged": 5}
        assert set(deck.notes()) == {"Bia_5", "Bia_6", "Bia_7", "Bia_8"}

    @pytest.fixture
    def after_an_update(self, deck):
        """Version 3.0.3 did not remember which notes the user moved."""

        def forget():
            assert not any(deck.info["unclear_notes"].values())
            config_manager.update_deck_info(deck.key, unclear_notes={})

        return forget

    def test_the_first_time_after_an_update(self, deck, move, after_an_update):
        """Rows that were deleted say nothing about the others."""
        rows = [[str(n), f"q{n}", "a", "true", "Ana"] for n in range(6)]
        deck.sync(*rows)
        move(*deck.notes())
        after_an_update()

        stats = deck.sync(*self.edited(rows[:1]), *rows[1:3])

        assert counts(stats) == {"updated": 1, "unchanged": 2}

    def test_the_sheet_was_empty_then(self, deck, move, after_an_update):
        """That says nothing at all."""
        deck.sync(*self.ROWS)
        move(*deck.notes())
        after_an_update()
        assert counts(deck.sync()) == {}

        stats = deck.sync(*self.edited(self.ROWS[:1]), *self.ROWS[1:])

        assert counts(stats) == {"updated": 1, "unchanged": 3}

    def test_a_row_was_switched_off_then(self, deck, move, after_an_update):
        """Its note is still known, although most of the others are not."""
        deck.sync(*self.ROWS)
        move(*deck.notes())
        after_an_update()
        rows = [[*self.ROWS[0][:3], "false", "Ana"], *self.edited(self.ROWS[1:])]
        assert deck.sync(*rows).created == 3

        rows = self.edited(self.ROWS)

        assert counts(deck.sync(*rows)) == {"updated": 1, "unchanged": 3}

    def test_outdated_copies_do_not_matter(self, col, deck, move, after_an_update):
        """Version 3.0.3 made notes again that the user had moved. These got no updates."""
        rows = [[str(n), f"q{n}", "a", "true", "Ana"] for n in range(9)]
        deck.sync(*rows)
        for key in ("Ana_0", "Ana_1", "Ana_2"):
            copy = col.new_note(deck.notes()[key].note_type())
            copy["ID"], copy["QUESTION"] = key, "outdated"
            col.add_note(copy, col.decks.id("Favorites"))
        move("Ana_6", "Ana_7", "Ana_8")
        after_an_update()

        stats = deck.sync(*rows[:8], *self.edited(rows[8:]))

        assert counts(stats) == {"unchanged": 8, "updated": 1}

    def test_the_questions_of_another_student_were_corrected(self, deck, move):
        deck.sync(*self.ROWS, *self.BIAS)
        move(*deck.notes())
        assert counts(deck.sync(*self.ROWS, *self.BIAS)) == {"unchanged": 8}

        # Regression: without a note in the deck, all students were judged together.
        stats = deck.sync(*self.ROWS, *self.edited(self.BIAS))

        assert counts(stats) == {"updated": 4, "unchanged": 4}

    @pytest.mark.parametrize("own_id", ["", "x{}", "Ana_x{}"])
    def test_next_to_notes_made_by_hand(self, col, deck, add_by_hand, move, own_id):
        """The user likes the cards of the add-on, and made more of them."""
        deck.sync(*self.ROWS)
        own = [add_by_hand(own_id.format(n), f"my own {n}") for n in range(5)]
        col.set_deck([note.cards()[0].id for note in own], col.decks.id("Favorites"))
        move("Ana_1", "Ana_2", "Ana_3", "Ana_4")

        # Regression: their questions counted, too.
        stats = deck.sync(*self.edited(self.ROWS[:1]), *self.ROWS[1:])

        assert counts(stats) == {"updated": 1, "unchanged": 3}
        assert [col.get_note(note.id)["QUESTION"] for note in own] == [
            f"my own {n}" for n in range(5)
        ]

    def test_a_few_copies_do_not_matter(self, col, deck, move):
        """Version 3.0.3 created a note again if the user had moved it."""
        rows = (*self.ROWS, ["5", "q5", "a", "true", "Ana"])
        deck.sync(*rows)
        for key in ("Ana_1", "Ana_2"):
            note = deck.notes()[key]
            copy = col.new_note(note.note_type())
            copy.fields = list(note.fields)
            col.add_note(copy, col.decks.id("Favorites"))
        move("Ana_5")

        stats = deck.sync(*self.ROWS, *self.edited(rows[4:]))

        assert counts(stats) == {"unchanged": 4, "updated": 1}
        assert not stats.warnings
        assert set(deck.notes()) == {"Ana_1", "Ana_2", "Ana_3", "Ana_4"}


class TestForeignNotes:
    """
    A restored backup brought them back, although they are not from this spreadsheet (see
    ``config_manager.ANY_NOTE_TYPE``). They have the same note type.
    """

    ROWS = tuple([str(n), f"q{n}", "a", "true", "Ana"] for n in range(1, 6))

    @pytest.fixture
    def add_foreign(self, col, deck):
        def add(deck_id, **questions):
            added = []
            for key, question in questions.items():
                note = col.new_note(deck.notes()["Ana_1"].note_type())
                note["ID"], note["QUESTION"] = key, question
                col.add_note(note, deck_id)
                added.append(note.id)
            unclear = {
                **deck.info["unclear_notes"],
                config_manager.ANY_NOTE_TYPE: added,
            }
            config_manager.update_deck_info(deck.key, unclear_notes=unclear)
            return added

        return add

    def test_one_with_the_question_of_a_row(self, deck, add_foreign):
        """Those of two spreadsheets may have come back into one deck."""
        deck.sync(*self.ROWS[:4])
        same, *others = add_foreign(
            deck.deck_id, Ana_5="q5", Ana_6="other", Ana_7="other"
        )
        rows = [*self.ROWS, ["6", "q6", "a", "true", "Ana"]]

        stats = deck.sync(*rows)

        assert counts(stats) == {"unchanged": 4, "updated": 1, "created": 1}
        assert "another question: Ana_6" in stats.warnings[0]
        assert config_manager.foreign_notes(deck.info) == {*others}
        assert counts(deck.sync(*rows)) == {"unchanged": 6}

    def test_in_another_deck(self, col, deck, add_foreign):
        """There, not even that proves anything."""
        deck.sync(*self.ROWS[:4])
        foreign = add_foreign(
            col.decks.id("Mine"), Ana_5="q5", Ana_6="other", Ana_7="other"
        )

        assert counts(deck.sync(*self.ROWS)) == {"unchanged": 4, "created": 1}

        assert config_manager.foreign_notes(deck.info) == {*foreign}
        assert col.get_note(foreign[0])["ANSWER"] == ""

    def test_the_note_type_is_not_registered(self, deck, add_foreign):
        """Only the other notes tell whether it belongs to this spreadsheet."""
        deck.sync(*self.ROWS)
        add_foreign(deck.deck_id, **{f"Ana_{n}": f"other {n}" for n in range(1, 11)})
        config_manager.update_deck_info(deck.key, note_types={})
        corrected = ["1", "corrected", "a", "true", "Ana"]

        # If they counted, too, most would have other questions than the rows.
        stats = deck.sync(corrected, *self.ROWS[1:])

        assert counts(stats) == {"unchanged": 4, "updated": 1}


class TestNoteTypesOfVersion303:
    """
    Version 3.0.3 registered new note types when a deck was connected again. The notes
    kept the old ones, which it did not find any more.
    """

    ROWS = tuple([str(n), f"q{n}", "a", "true", "Ana"] for n in range(4))
    CLOZE = ("8", "{{c1::x}}", "", "true", "Ana")

    @pytest.fixture
    def connected_again(self, col, deck, study):
        """The state it leaves behind, with a review history for one of the notes."""

        def connect_again():
            study(deck.notes()["Ana_1"])
            lost = {}
            for name in deck.info["note_types"].values():
                created = note_types.create_model(col, name, name.rsplit(" - ", 1)[1])
                lost[str(created["id"])] = name
            config_manager.update_deck_info(deck.key, note_types=lost)
            col.db.execute("update col set scm = 0, ls = 1")
            return {key: (note.id, note.mid) for key, note in deck.notes().items()}

        return connect_again

    def test_the_notes_keep_them(self, col, deck, connected_again):
        # Regression: every note got a new one, which forces a one-way synchronization
        # with AnkiWeb.
        deck.sync(*self.ROWS, self.CLOZE)
        before = connected_again()

        for _ in range(2):
            stats = deck.sync(*self.ROWS, self.CLOZE)
            assert counts(stats) == {"unchanged": 5}
            assert not stats.warnings

        notes = deck.notes()
        assert before == {key: (note.id, note.mid) for key, note in notes.items()}
        assert notes["Ana_1"].cards()[0].ivl == 30
        assert not col.schema_changed()

    def test_new_rows_get_them_too(self, deck, connected_again):
        deck.sync(*self.ROWS)
        before = connected_again()

        assert counts(deck.sync(*self.ROWS, ["9", "q", "a", "true", "Ana"])) == {
            "created": 1,
            "unchanged": 4,
        }
        assert deck.notes()["Ana_9"].mid == before["Ana_1"][1]

    def test_a_reverse_one_registered_as_basic(self, col, deck, study):
        """It did so if Anki had added an ending to the name."""
        row = ["1", "q", "a", "true", "Ana", "reverse"]
        deck.sync(row, headers=FULL)
        note = deck.notes()["Ana_1_REV"]
        card = study(note)
        name = "Sheets2Anki - Biology - Ana - Basic"
        config_manager.register_note_types(deck.url, {note.mid: name})

        assert counts(deck.sync(row, headers=FULL)) == {"updated": 1, "unchanged": 1}
        assert counts(deck.sync(row, headers=FULL)) == {"unchanged": 2}

        assert deck.notes()["Ana_1_REV"].id == note.id
        assert col.get_card(card.id).reps == 7

    @pytest.mark.parametrize("count", [1, 2])
    def test_a_student_whose_few_questions_were_all_corrected(
        self, deck, connected_again, count
    ):
        # Regression: the student got new notes, without the review history.
        bias = [[str(n), "Wich?", "a", "true", "Bia"] for n in range(5, 5 + count)]
        deck.sync(*self.ROWS, *bias)
        before = connected_again()

        for row in bias:
            row[1] = "Which?"
        stats = deck.sync(*self.ROWS, *bias)

        assert counts(stats) == {"unchanged": 4, "updated": count}
        assert not stats.warnings
        assert before.keys() == deck.notes().keys()
        for key, note in deck.notes().items():
            assert note.id == before[key][0]

    @pytest.mark.parametrize("elsewhere", [0, 3])
    def test_a_student_with_other_questions(
        self, col, deck, connected_again, elsewhere
    ):
        """
        Three are enough to judge, and so are most of them in another deck. These may be of
        another spreadsheet.
        """
        bias = [[str(n), f"old {n}", "a", "true", "Bia"] for n in range(5, 8)]
        moved = [[str(n), "old", "a", "true", "Bia"] for n in range(8, 8 + elsewhere)]
        deck.sync(*self.ROWS, *bias[bool(moved) :], *moved)
        cards = [deck.notes()[f"Bia_{row[0]}"].card_ids()[0] for row in moved]
        connected_again()
        col.set_deck(cards, col.decks.id("Mine"))

        for row in bias:
            row[1] = "new"
        stats = deck.sync(*self.ROWS, *bias)

        assert counts(stats) == {"unchanged": 4, "created": 3}
        (warning,) = stats.warnings
        assert "Bia_6, Bia_7" in warning

    def test_two_for_one_student(self, col, deck, connected_again):
        """Each note keeps its own, with the card types the user added to it."""
        deck.sync(*self.ROWS)
        lost = deck.notes()["Ana_1"].note_type()
        connected_again()
        (new,) = map(int, deck.info["note_types"])
        mine = col.models.new_template("Mine")
        mine["qfmt"] = "{{ANSWER}}"
        col.models.add_template(lost, mine)
        col.models.update_dict(lost)
        rows = [
            *self.ROWS,
            *([str(n), f"q{n}", "a", "true", "Ana"] for n in range(4, 9)),
        ]
        for row in rows[4:]:
            note = col.new_note(col.models.get(new))
            note["ID"], note["QUESTION"], note["ANSWER"] = f"Ana_{row[0]}", row[1], "a"
            col.add_note(note, deck.deck_id)
        col.db.execute("update col set scm = 0, ls = 1")
        cards = col.db.list("select id from cards")

        # Regression: all of them got the one with most notes. That deleted cards, and
        # forced a one-way synchronization each time another one had most.
        rows[4:7] = [[*row[:3], "false", "Ana"] for row in rows[4:7]]
        for wanted in (rows, rows[:-1], rows[:-2]):
            assert not deck.sync(*wanted).created
        assert col.db.list("select id from cards") == cards[:-2]
        assert not col.schema_changed()

    def test_copies_elsewhere_do_not_change_them_back_and_forth(
        self, col, deck, connected_again
    ):
        # Regression: the first synchronization gave the notes the new note types, and
        # the second one gave them the old ones again. Both forced a one-way
        # synchronization with AnkiWeb.
        rows = (["1", "q", "a", "true", "Ana"], ["2", "{{c1::x}}", "", "true", "Ana"])
        deck.sync(*rows)
        basic, cloze = (deck.notes()[f"Ana_{number}"] for number in (1, 2))
        elsewhere = col.decks.id("Elsewhere")
        for original, note_id, question in (
            (basic, "Ana_1", "q"),
            (basic, "Ana_2", "outdated"),
            (cloze, "Ana_2", "{{c1::outdated}}"),
        ):
            note = col.new_note(original.note_type())
            note["ID"], note["QUESTION"] = note_id, question
            col.add_note(note, elsewhere)
        connected_again()

        for _ in range(2):
            assert counts(deck.sync(*rows)) == {"unchanged": 2}
        assert not col.schema_changed()

    def test_a_note_type_of_two_students_and_a_copy_elsewhere(
        self, col, connect, students, study
    ):
        """The user moved the note, and version 3.0.3 made another one."""
        students("Ana - Silva", "Silva")
        first = connect("S1", "Biology")
        connect("S2", "Biology - Ana")
        row = ["1", "q", "a", "true", "Ana - Silva"]
        first.sync(row)
        notes = {"elsewhere": first.notes()["Ana - Silva_1"]}
        name = notes["elsewhere"].note_type()["name"]
        shared = note_types.create_model(col, name, "Basic")
        config_manager.update_deck_info("S2", note_types={str(shared["id"]): name})
        notes["here"] = col.new_note(shared)
        notes["here"].fields = list(notes["elsewhere"].fields)
        col.add_note(notes["here"], first.deck_id)
        col.set_deck([notes["elsewhere"].cards()[0].id], col.decks.id("Elsewhere"))
        study(notes["elsewhere"])

        # Regression: the one in the deck was ignored.
        row[2] = "new"
        assert counts(first.sync(row)) == {"updated": 1}

        answers = {
            place: col.get_note(note.id)["ANSWER"] for place, note in notes.items()
        }
        assert answers == {"here": "new", "elsewhere": "a"}
        assert counts(first.sync(row)) == {"unchanged": 1}

    def test_a_note_type_of_two_students(self, col, connect, students, study):
        """The same name stands for "Ana - Silva" here and for "Silva" there."""
        students("Ana - Silva", "Silva")
        first = connect("S1", "Biology")
        connect("S2", "Biology - Ana")
        rows = [[*row[:4], "Ana - Silva"] for row in self.ROWS]
        first.sync(*rows)
        before = study(first.notes()["Ana - Silva_1"])
        config_manager.update_deck_info("S2", note_types=first.info["note_types"])
        config_manager.update_deck_info("S1", note_types={})

        # Regression: the first spreadsheet did not find its notes any more.
        rows[2][1] = "corrected"
        stats = first.sync(*rows)

        assert counts(stats) == {"updated": 3, "created": 1}
        assert first.notes()["Ana - Silva_1"].cards()[0].id == before.id
        assert col.get_card(before.id).ivl == 30
        assert "another question: Ana - Silva_2." in stats.warnings[0]
        stats = first.sync(*rows)
        assert counts(stats) == {"unchanged": 4}
        assert not stats.warnings

    def test_a_note_type_of_two_students_and_moved_notes(self, col, connect, students):
        """Those tell nothing about the note of the other spreadsheet."""
        students("Ana - Silva", "Silva")
        first, second = connect("S1", "Biology"), connect("S2", "Biology - Ana")
        rows = [[*row[:4], "Ana - Silva"] for row in self.ROWS]
        first.sync(*rows)
        config_manager.update_deck_info("S2", note_types=first.info["note_types"])
        second.sync(["1", "other", "b", "true", "Silva"])
        note = second.notes()["Silva_1"]
        moved = [card for n in first.notes().values() for card in n.card_ids()]
        col.set_deck(moved, col.decks.id("Favorites"))
        second.forget()
        config_manager.update_deck_info("S1", unclear_notes={})
        assert counts(first.sync(*rows)) == {"unchanged": 4}

        rows[1][4] = "Ana - Silva, Silva"
        stats = first.sync(*rows)

        assert counts(stats) == {"unchanged": 4, "created": 1}
        assert col.get_note(note.id)["QUESTION"] == "other"

    def test_a_note_type_of_two_students_in_a_deck_moved_elsewhere(
        self, col, connect, students
    ):
        # Regression: the note of the spreadsheet that is not connected any more was
        # overwritten, because its ID and its note type are those of the new row.
        students("Ana - Silva", "Silva")
        first = connect("S1", "Biology")
        first.sync(["1", "old", "a", "true", "Ana - Silva"])
        (note,) = first.notes().values()
        shared = first.info["note_types"]
        col.decks.rename(first.deck_id, "Mine")
        first.forget()
        second = connect("S2", "Biology - Ana")
        config_manager.update_deck_info("S2", note_types=shared)

        stats = second.sync(["1", "new", "b", "true", "Ana - Silva, Silva"])

        assert counts(stats) == {"created": 2}
        assert col.get_note(note.id)["QUESTION"] == "old"


class TestSeveralDecks:
    ROWS = (["1", "q", "a", "true", "Ana"], ["2", "q", "a", "true", "Ana"])

    def test_nested_decks_do_not_mix(self, col, connect, students):
        students("Ana")
        outer = connect("OUTER", "Outer")
        inner = connect("INNER", "Inner")
        outer.sync(*self.ROWS)
        inner.sync(*self.ROWS)
        col.decks.rename(inner.deck_id, "Sheets2Anki::Outer::Inner")
        before = set(
            anki_ops.note_ids_in_decks(col, col.decks.deck_and_child_ids(inner.deck_id))
        )

        assert counts(outer.sync(self.ROWS[0])) == {"unchanged": 1, "deleted": 1}
        assert counts(inner.sync(*self.ROWS)) == {"unchanged": 2}
        assert (
            set(
                anki_ops.note_ids_in_decks(
                    col, col.decks.deck_and_child_ids(inner.deck_id)
                )
            )
            == before
        )

    def test_a_note_type_registered_for_two_decks(self, connect, students):
        """Older versions could register one note type for two decks."""
        students("Ana")
        first = connect("FIRST", "First")
        second = connect("SECOND", "Second")
        first.sync(*self.ROWS)
        shared = first.info["note_types"]
        config_manager.update_deck_info("SECOND", note_types=dict(shared))

        rows = (["9", "q", "a", "true", "Ana"], ["1", "other", "a", "true", "Ana"])
        for row in rows:
            assert second.sync(*rows[: rows.index(row) + 1]).created == 1
        assert set(first.notes()) == {"Ana_1", "Ana_2"}
        assert counts(first.sync(*self.ROWS)) == {"unchanged": 2}
        assert set(second.notes()) == {"Ana_9", "Ana_1"}

    @pytest.mark.parametrize("was_examined", [False, True])
    def test_a_note_type_that_another_deck_had_until_now(
        self, col, connect, students, was_examined
    ):
        """Only then do its notes in other decks matter."""
        students("Ana")
        first, second = connect("FIRST", "First"), connect("SECOND", "Second")
        first.sync(*self.ROWS)
        shared = first.info["note_types"]
        config_manager.update_deck_info(second.key, note_types=shared)
        if not was_examined:
            config_manager.update_deck_info(first.key, unclear_notes={})
        second.sync(["9", "other", "a", "true", "Ana"])
        note = second.notes()["Ana_9"]
        first.sync(*self.ROWS)
        assert not first.info["unclear_notes"]
        second.forget()

        # Regression: the note was taken for one the user had moved.
        stats = first.sync(*self.ROWS, ["9", "new", "b", "true", "Ana"])

        assert counts(stats) == {"unchanged": 2, "created": 1}
        assert col.get_note(note.id)["QUESTION"] == "other"

    def test_a_note_type_of_another_profile(self, deck):
        """What it is used for can only be examined there."""
        name = "Sheets2Anki - Biology - Ana - Basic"
        config_manager.register_note_types(deck.url, {77: name})

        assert deck.sync(*self.ROWS).created == 2

        assert deck.info["note_types"]["77"] == name
        assert "77" not in deck.info["unclear_notes"]

    @pytest.mark.parametrize("count", [1, 2])
    def test_a_few_notes_of_a_spreadsheet_that_is_not_known_any_more(
        self, col, connect, students, count
    ):
        students("Ana")
        first, second = connect("FIRST", "First"), connect("SECOND", "Second")
        rows = [[str(n), f"first {n}", "a", "true", "Ana"] for n in range(1, 8)]
        first.sync(*rows[:5])
        others = [[str(n), f"second {n}", "b", "true", "Ana"] for n in range(1, 8)]
        second.sync(*others)
        moved = [second.notes()[f"Ana_{n}"] for n in range(6, 6 + count)]
        cards = [card.id for note in moved for card in note.cards()]
        col.set_deck(cards, col.decks.id("Sheets2Anki::First::Ana"))
        second.forget()

        # Regression: too few to judge, they were taken for the notes of the new rows.
        stats = first.sync(*rows)

        assert counts(stats) == {"unchanged": 5, "created": 2}
        assert "another question: Ana_6" in stats.warnings[0]
        assert [col.get_note(note.id)["QUESTION"] for note in moved] == [
            f"second {n}" for n in range(6, 6 + count)
        ]
        assert counts(first.sync(*rows)) == {"unchanged": 7}

    def test_a_note_moved_to_the_deck_of_a_copy_of_the_spreadsheet(
        self, col, connect, students, study
    ):
        students("Ana")
        first, second = connect("FIRST", "First"), connect("SECOND", "Second")
        first.sync(*self.ROWS)
        second.sync(*self.ROWS)
        note = first.notes()["Ana_1"]
        col.set_deck([study(note).id], second.deck_id)

        for deck in (second, first):
            stats = deck.sync(*self.ROWS)
            assert counts(stats) == {"unchanged": 2}
            assert not stats.warnings
        assert col.get_note(note.id).mid == note.mid

    def test_students_that_differ_in_case(self, deck, students):
        students("Ana", "ana")
        rows = (["1", "q", "a", "true", "Ana"], ["2", "q", "a", "true", "ana"])

        assert counts(deck.sync(*rows)) == {"created": 2}
        registered = deck.info["note_types"]
        assert len(registered) == 2
        assert counts(deck.sync(*rows)) == {"unchanged": 2}
        assert deck.info["note_types"] == registered

        # Regression: without the settings, both note types went to one of them.
        config_manager.update_deck_info(deck.key, note_types={})
        students("ana", "Ana")
        assert counts(deck.sync(*rows)) == {"unchanged": 2}
        assert deck.info["note_types"] == registered

    def test_students_that_contain_the_separator(self, deck, students):
        students("Silva", "Ana - Silva")
        rows = (["1", "q", "a", "true", "Silva, Ana - Silva"],)

        deck.sync(*rows)

        types = {key: note.mid for key, note in deck.notes().items()}
        assert types["Silva_1"] != types["Ana - Silva_1"]
        assert counts(deck.sync(*rows)) == {"unchanged": 2}


class TestAnotherComputer:
    """
    The add-on may have made notes there, with settings of its own, and AnkiWeb brought them
    here. A new note type is not registered here.
    """

    ROWS = tuple([str(n), f"q{n}", "a", "true", "Ana"] for n in (1, 2))

    @pytest.fixture
    def sync_there(self, deck):
        """The settings of this computer stay as they are."""

        def sync(*rows):
            here = config_manager.get_meta()
            deck.sync(*rows, headers=FULL)
            config_manager.save_meta(here)
            return {key: note.id for key, note in deck.notes().items()}

        return sync

    @pytest.mark.parametrize(
        ("questions", "corrected", "student", "reverse"),
        [
            (["{{c1::x}}"], "{{c1::corrected}}", "Ana", ""),
            (["{{c1::x}}"], "without a cloze", "Ana", ""),
            (["{{c1::x}}", "{{c1::y}}", "{{c1::z}}"], "{{c1::corrected}}", "Ana", ""),
            (["q"], "corrected", "Bia", ""),
            (["q", "{{c1::x}}"], "corrected", "Bia", "1"),
        ],
        ids=["first cloze", "no cloze any more", "several", "new student", "reverse"],
    )
    def test_corrected_questions(
        self, deck, study, sync_there, questions, corrected, student, reverse
    ):
        rows = [
            [str(n), question, "a", "true", student, reverse]
            for n, question in enumerate(questions, 3)
        ]
        deck.sync(*self.ROWS)
        before = sync_there(*self.ROWS, *rows)
        for note in deck.notes().values():
            study(note)
        for number, row in enumerate(rows):
            row[1] = f"{corrected} {number}"

        # Regression: these rows got new notes, because all questions were others.
        stats = deck.sync(*self.ROWS, *rows, headers=FULL)

        assert counts(stats) == {"unchanged": 2, "updated": len(before) - 2}
        assert not stats.warnings
        assert {key: note.id for key, note in deck.notes().items()} == before
        assert {note.cards()[0].ivl for note in deck.notes().values()} == {30}
        stats = deck.sync(*self.ROWS, *rows, headers=FULL)
        assert counts(stats) == {"unchanged": len(before)}

    def test_the_first_notes_were_made_there(self, deck, sync_there):
        deck.sync(["1", "q", "a", "false", "Ana"])
        before = sync_there(["1", "q", "a", "true", "Ana"])

        stats = deck.sync(["1", "corrected", "a", "true", "Ana"])

        assert counts(stats) == {"updated": 1} and not stats.warnings
        assert {key: note.id for key, note in deck.notes().items()} == before

    @pytest.mark.parametrize(("count", "are_ours"), [(4, True), (5, False)])
    def test_most_rows_are_gone(self, col, deck, sync_there, count, are_ours):
        rows = [[str(n), "{{c1::x}}", "", "true", "Ana"] for n in range(3, 3 + count)]
        deck.sync(*self.ROWS)
        before = sync_there(*self.ROWS, *rows)
        for row in rows[:2]:
            row[1] = "{{c1::corrected}}"

        stats = deck.sync(*self.ROWS, *rows[:2])

        # Without rows, they prove nothing. The other computer knows whether to delete them.
        result = "updated" if are_ours else "created"
        assert counts(stats) == {"unchanged": 2, result: 2}
        assert bool(stats.warnings) != are_ours
        questions = [col.get_note(i)["QUESTION"] for i in before.values()]
        assert questions.count("{{c1::x}}") == (count - 2 if are_ours else count)

    @pytest.mark.parametrize(
        ("name", "is_new", "has_others", "is_ours"),
        [
            ("Biology - Ana", True, True, True),
            ("Biology - Ana", False, True, False),
            ("Biology #conflict1 - Ana", True, True, False),
            ("Biology #conflict1 - Ana", True, False, True),
        ],
    )
    def test_what_may_be_of_another_spreadsheet(
        self, col, deck, name, is_new, has_others, is_ours
    ):
        """It may have the same title, and the user may have moved its notes here."""
        deck.sync(*self.ROWS)
        cloze = note_types.create_model(col, f"Sheets2Anki - {name} - Cloze", CLOZE)
        if not is_new:
            deck.sync(*self.ROWS)
        if not has_others:
            col.remove_notes([note.id for note in deck.notes().values()])
        note = col.new_note(cloze)
        note["ID"], note["QUESTION"] = "Ana_3", "{{c1::x}}"
        col.add_note(note, deck.deck_id)

        stats = deck.sync(*self.ROWS, ["3", "{{c1::other}}", "", "true", "Ana"])

        assert stats.updated == is_ours
        assert stats.unchanged == (2 if has_others else 0)
        question = "{{c1::other}}" if is_ours else "{{c1::x}}"
        assert col.get_note(note.id)["QUESTION"] == question

    @pytest.mark.parametrize(("moved", "are_ours"), [(2, True), (3, False)])
    def test_notes_in_another_deck(self, col, deck, sync_there, moved, are_ours):
        """They may be those of another spreadsheet with this title."""
        rows = [[str(n), "{{c1::x}}", "", "true", "Ana"] for n in (3, 4, 5, 6)]
        deck.sync(*self.ROWS)
        sync_there(*self.ROWS, *rows)
        notes = [deck.notes()[f"Ana_{n}"] for n in (3, 4, 5, 6)]
        cards = [note.cards()[0].id for note in notes[:moved]]
        col.set_deck(cards, col.decks.id("Mine"))
        for row in rows:
            row[1] = "{{c1::corrected}}"

        stats = deck.sync(*self.ROWS, *rows)

        updated = {"updated": 4 - moved} if are_ours else {}
        created = moved if are_ours else 4
        assert counts(stats) == {"unchanged": 2, "created": created, **updated}
        assert "another question" in stats.warnings[0]
        assert {col.get_note(note.id)["QUESTION"] for note in notes[:moved]} == {
            "{{c1::x}}"
        }


def test_students_are_compared_in_one_unicode_form(deck, students):
    decomposed = unicodedata.normalize("NFD", "José")
    students(decomposed)

    assert counts(deck.sync(["1", "q", "a", "true", "José"])) == {"created": 1}
    assert counts(deck.sync(["1", "q", "a", "true", decomposed])) == {"unchanged": 1}
