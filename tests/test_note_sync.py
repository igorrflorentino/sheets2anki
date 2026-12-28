"""What a sync does to the notes of a real collection."""

import random
import unicodedata

import pytest

from src import anki_ops
from src import config_manager
from src import note_sync
from src import templates_and_definitions as cols
from src.naming import BASIC
from src.naming import CLOZE
from src.naming import REVERSE
from src.note_sync import KeyParts
from src.note_sync import is_mass_deletion
from src.note_sync import split_key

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

        stats = deck.sync(self.MOVED, headers=FULL)

        assert counts(stats) == {"updated": 1}
        assert deck.notes() == {}
        note.load()
        assert note["TOPIC"] == "New"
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

    def test_disabled_students_are_removed_on_request(self, deck, students):
        deck.sync(["1", "q", "a", "true", "Ana, Bia"])
        students("Ana", auto_remove_disabled_students=True)

        stats = deck.sync(["1", "q", "a", "true", "Ana, Bia"])

        assert counts(stats) == {"unchanged": 1, "deleted": 1}
        assert stats.deletion_details[0]["reason"] == "disabled_student"
        assert set(deck.notes()) == {"Ana_1"}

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
        assert "15 of 20 notes are no longer in the spreadsheet" in stats.warnings[0]
        assert len(deck.notes()) == 25

    def test_happens_once_confirmed(self, deck):
        deck.sync(*self.rows(0, 20))
        asked = []

        stats = deck.sync(
            *self.rows(15, 25), confirm_deletion=lambda *a: asked.append(a) or True
        )

        assert asked == [("Sheets2Anki::Biology", 15, 20)]
        assert counts(stats) == {"created": 5, "deleted": 15, "unchanged": 5}

    def test_a_refusal_is_remembered(self, connect, students):
        # Regression: after a refusal, the notes of the new rows counted too. The old ones
        # were a small part then, and the next sync deleted them without a question.
        students("Ana")
        deck = connect()
        old, new = self.rows(0, 5), self.rows(100, 130)
        asked, reply = [], False

        def confirm(_deck, *numbers):
            asked.append(numbers)
            return reply

        deck.sync(*old)
        deck.sync(*new, confirm_deletion=confirm)
        assert asked == [(5, 5)] and not is_mass_deletion(5, 35)

        deck.sync(*new, confirm_deletion=confirm)
        config_manager.disconnect_deck(deck.url)
        deck = connect()
        stats = deck.sync(*new, confirm_deletion=confirm)
        assert asked == [(5, 5), (5, 35), (5, 35)]
        assert "5 of 35 notes are no longer in the spreadsheet" in stats.warnings[0]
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
        assert "only the last row" in stats.error_details[0]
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
        deck.sync(["1", "q", "a", "true", "Ana"], ["2", "{{c1::x}}", "", "true", "Bia"])
        study(deck.notes()["Ana_1"])
        config_manager.update_deck_info(deck.key, note_types={})

        stats = deck.sync(["1", "q", "a", "true", "Ana"])

        assert counts(stats) == {"unchanged": 1, "deleted": 1}
        assert deck.notes()["Ana_1"].cards()[0].ivl == 30
        assert len(deck.info["note_types"]) == 2

    def test_a_note_type_with_a_lost_name(self, col, deck, study):
        """An older version renamed the deck but not all of its note types."""
        deck.sync(["1", "q", "a", "true", "Ana"], ["2", "q", "a", "true", "Ana"])
        study(deck.notes()["Ana_1"])
        note_type = deck.notes()["Ana_1"].note_type()
        note_type["name"] = "Sheets2Anki - Old name - Ana - Basic"
        col.models.update_dict(note_type)
        config_manager.update_deck_info(deck.key, note_types={})

        stats = deck.sync(["1", "q", "a", "true", "Ana"])

        # The row that still exists goes on with its history; the other note cannot be
        # attributed for sure, so it stays.
        assert counts(stats) == {"updated": 1}
        assert deck.notes()["Ana_1"].cards()[0].ivl == 30
        assert set(deck.notes()) == {"Ana_1", "Ana_2"}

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

    @pytest.fixture
    def add_by_hand(self, col, deck):
        """Adds a note to the local deck, with the note type of a synchronized one."""

        def add(note_id, question="mine"):
            note = col.new_note(deck.notes()["Ana_1"].note_type())
            note["ID"], note["QUESTION"] = note_id, question
            col.add_note(note, deck.deck_id)
            return note

        return add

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

        assert asked == [("Sheets2Anki::Biology", 5, 5)]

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
        config_manager.disconnect_deck(first.url, remember=False)

        second = connect("S2")
        assert counts(second.sync(*self.NEW)) == {"created": 3}

        assert len(before) == 4
        for card_id in before.values():
            card = col.get_card(card_id)
            assert card.ivl == 30
            assert card.note()["QUESTION"].startswith("old")
        assert counts(second.sync(*self.NEW)) == {"unchanged": 3}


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

        assert counts(second.sync(["9", "q", "a", "true", "Ana"])) == {"created": 1}
        assert set(first.notes()) == {"Ana_1", "Ana_2"}
        assert counts(first.sync(*self.ROWS)) == {"unchanged": 2}
        assert set(second.notes()) == {"Ana_9"}

    def test_students_that_differ_in_case(self, deck, students):
        students("Ana", "ana")
        rows = (["1", "q", "a", "true", "Ana"], ["2", "q", "a", "true", "ana"])

        assert counts(deck.sync(*rows)) == {"created": 2}
        registered = deck.info["note_types"]
        assert len(registered) == 2
        assert counts(deck.sync(*rows)) == {"unchanged": 2}
        assert deck.info["note_types"] == registered

    def test_students_that_contain_the_separator(self, deck, students):
        students("Silva", "Ana - Silva")
        rows = (["1", "q", "a", "true", "Silva, Ana - Silva"],)

        deck.sync(*rows)

        types = {key: note.mid for key, note in deck.notes().items()}
        assert types["Silva_1"] != types["Ana - Silva_1"]
        assert counts(deck.sync(*rows)) == {"unchanged": 2}


def test_students_are_compared_in_one_unicode_form(deck, students):
    decomposed = unicodedata.normalize("NFD", "José")
    students(decomposed)

    assert counts(deck.sync(["1", "q", "a", "true", "José"])) == {"created": 1}
    assert counts(deck.sync(["1", "q", "a", "true", decomposed])) == {"unchanged": 1}
