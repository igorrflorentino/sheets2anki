"""Whose notes are these? A sync only touches those that it has made for the spreadsheet.

Notes of the user stay as they are, and so do those of another spreadsheet, whatever the two
have in common: the title, the IDs of their rows, or note types that an older version used
for both.
"""

import pytest

from src import anki_ops
from src import config_manager
from src import note_types
from src.naming import CLOZE
from src.note_type_marks import flag_restored
from src.note_type_marks import put_mark
from src.student_manager import remove_student_data
from tests.conftest import FULL
from tests.conftest import counts
from tests.conftest import without_marks
from tests.test_backup_import import NoteType

pytestmark = pytest.mark.integration


@pytest.fixture
def deck(connect, students):
    """A connected spreadsheet with the students Ana and Bia enabled."""
    students("Ana", "Bia")
    return connect()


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
            ["9", "q", "a", "true", "Ana"],
            confirm_deletion=lambda *a: asked.append(a),
            confirm_replacement=lambda *_: True,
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
        deck.as_in_303(note_types={})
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
        # Not even if there is a row for it now.
        row = ["77", "mine", "a", "true", "Ana"]
        assert counts(deck.sync(*self.ROWS, row)) == {"unchanged": 5, "created": 1}
        assert col.get_note(mine.id).mid == note_type["id"]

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
        deck.as_in_303(note_types={str(note.mid): name})

        stats = deck.sync(
            ["3", "q", "a", "true", "Silva"], confirm_deletion=lambda *_: True
        )

        # The note is the add-on's under both names, so it goes with its row.
        assert counts(stats) == {"created": 1, "deleted": 1}
        assert set(deck.notes()) == {"Silva_3"}

    def test_a_misunderstood_name_of_a_note_moved_elsewhere(self, col, deck, students):
        students("Ana - Silva", "Silva")
        row = ["1", "q", "a", "true", "Ana - Silva"]
        deck.sync(row)
        (note,) = deck.notes().values()
        name = "Sheets2Anki - Biology - Silva - Basic"
        deck.as_in_303(note_types={str(note.mid): name})
        col.set_deck([note.cards()[0].id], col.decks.id("Favorites"))

        # It gets the note type of the student.
        assert counts(deck.sync(row)) == {"updated": 1}
        assert counts(deck.sync(row)) == {"unchanged": 1}
        assert {col.decks.name(card.did) for card in note.cards()} == {"Favorites"}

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

    @pytest.mark.parametrize("is_forgotten", [False, True])
    def test_new_notes_in_the_deck_of_the_other_one(
        self, col, connect, students, is_forgotten
    ):
        """
        Version 3.0.3 put them there once the other one was disconnected, and made them
        again in each synchronization.
        """
        students("Ana")
        first, second = connect("S1"), connect("S2")
        first.sync(*self.OLD)
        second.sync(*self.NEW)
        copy = col.new_note(first.notes()["Ana_0"].note_type())
        copy["ID"], copy["QUESTION"], copy["ANSWER"] = "Ana_5", "new 5", "b"
        col.add_note(copy, first.notes()["Ana_0"].cards()[0].did)
        if is_forgotten:
            first.forget()
        rows = [*self.NEW, *([str(n), f"new {n}", "b", "true", "Ana"] for n in (5, 6))]

        stats = second.sync(*rows)

        assert counts(stats) == {"created": 2, "unchanged": 3}
        assert len(stats.warnings) == is_forgotten
        for warning in stats.warnings:
            # It may also belong to a copy of this spreadsheet.
            assert "1 note(s) were created, although another deck has one" in warning
            assert "question: Ana_5." in warning
        stats = second.sync(*rows)
        assert counts(stats) == {"unchanged": 5}
        assert not stats.warnings

    def test_a_note_in_another_deck_has_the_question_of_another_row(
        self, connect, students
    ):
        """The row that it may come from is switched off, and a new one has its ID."""
        students("Ana")
        first = connect("S1")
        first.sync(*self.OLD)
        first.forget()
        rows = [*([*row[:3], "false", "Ana"] for row in self.OLD), *self.NEW]

        stats = connect("S2", "Chemistry").sync(*rows)

        assert counts(stats) == {"created": 3, "errors": 1}
        assert not stats.warnings

    def test_moved_notes_with_the_same_note_type(
        self, col, connect, students, use_note_type
    ):
        """Both are connected, and nothing tells whose the note is that the user moved."""
        students("Ana")
        first, second = connect("S1"), connect("S2")
        first.sync(*self.OLD)
        second.sync(*self.OLD[:2])
        note_type = first.notes()["Ana_0"].mid
        use_note_type(note_type, *second.notes().values())
        name = "Sheets2Anki - Biology - Ana - Basic"
        for deck in (first, second):
            deck.as_in_303(note_types={str(note_type): name})
        moved = second.notes()["Ana_0"]
        col.set_deck(moved.card_ids(), col.decks.id("Mine"))

        stats = second.sync(*self.OLD)

        assert counts(stats) == {"created": 3, "unchanged": 1}
        # Regression: nobody said so. The first one has the others, so there is no doubt.
        [warning] = stats.warnings
        assert "1 note(s) were created, although another deck has one" in warning
        assert "question: Ana_0." in warning
        assert not second.sync(*self.OLD).warnings

    @pytest.mark.parametrize("known_from", ["settings", "marks"])
    def test_a_moved_note_of_the_original(self, col, connect, students, known_from):
        """The second spreadsheet is a copy. There is no doubt whose the note is."""
        students("Ana")
        first = connect("S1")
        first.sync(*self.OLD)
        col.set_deck(first.notes()["Ana_0"].card_ids(), col.decks.id("Mine"))
        if known_from == "settings":
            without_marks(col)
        else:
            config_manager.forget_deck(config_manager.disconnect_deck(first.url))

        stats = connect("S2").sync(*self.OLD)

        assert counts(stats) == {"created": 4}
        assert not stats.warnings

    def test_a_moved_note_of_another_tab(self, col, connect, students, remote_deck):
        """The other one is a copy. Both links name their tab, so there is no doubt."""
        students("Ana")
        first = connect("S1", gid="1")
        first.sync(*self.OLD)
        col.set_deck(first.notes()["Ana_0"].card_ids(), col.decks.id("Mine"))
        config_manager.disconnect_deck(first.url)
        rows, others = self.OLD[:3], {"S1#1": remote_deck(*self.OLD)}
        second = connect("S1", gid="2", content=remote_deck(*rows), other_tabs=others)

        stats = second.sync(*rows)

        assert counts(stats) == {"created": 3}
        assert not stats.warnings

    @pytest.mark.parametrize("are_settings_lost", [False, True])
    def test_a_copy_of_the_spreadsheet(self, col, connect, students, are_settings_lost):
        """Both have a deck, and the first one has a student more until now."""
        # Regression: the second one took the notes of this student from the first one.
        students("Ana", "Bia")
        rows = [[str(n), f"q{n}", "a", "true", "Ana, Bia"] for n in range(4)]
        first, second = connect("S1"), connect("S2")
        first.sync(*rows)
        second.sync(*([*row[:4], "Ana"] for row in rows))
        before = {note.id for note in first.notes().values()}
        first.forget()
        if are_settings_lost:
            second.as_in_303(note_types={})

        assert counts(second.sync(*rows)) == {"created": 4, "unchanged": 4}

        assert before.isdisjoint(note.id for note in second.notes().values())

    def test_a_copy_of_the_tab(self, connect, students, remote_deck):
        """
        Meanwhile, another computer has the original, with a student who is new here. The
        link here does not name the tab, so it may be the same one or not.
        """
        students("Ana", "Bia")
        rows = [[str(n), f"q{n}", "a", "true", "Ana, Bia"] for n in range(4)]
        settings_there = config_manager.get_meta()
        here = connect("S1")
        here.sync(*([*row[:4], "Ana"] for row in rows))
        settings_here = config_manager.get_meta()
        config_manager.save_meta(settings_there)
        rows_there = [[*row[:4], "Bia"] for row in rows]
        content = remote_deck(*rows_there)
        first_tab = remote_deck(*([*row[:4], "Ana"] for row in rows))
        there = connect("S1", gid="7", content=content, other_tabs={"S1#": first_tab})
        there.sync(*rows_there)
        before = {note.id for note in there.notes().values()}
        config_manager.save_meta(settings_here)

        assert counts(here.sync(*rows)) == {"created": 4, "unchanged": 4}

        assert before.isdisjoint(note.id for note in here.notes().values())

    @pytest.mark.parametrize(("in_both", "are_moved"), [(2, True), (3, False)])
    def test_notes_that_exist_twice(self, col, deck, add_by_hand, in_both, are_moved):
        """
        If most notes elsewhere also exist in this deck, they are those of a copy that has a
        deck of its own. If not, the user moved them, and version 3.0.3 made some again.
        """
        rows = [[str(n), f"q{n}", "a", "true", "Bia"] for n in range(4)]
        rows += [[f"Q{n}", "{{c1::x}}", "", "true", "Ana"] for n in range(4)]
        deck.sync(*rows)
        [moved] = {n.mid for key, n in deck.notes().items() if key.startswith("Bia")}
        cards = col.find_cards(f"mid:{moved}")
        col.set_deck(cards, col.decks.id("Elsewhere"))
        others = dict(deck.info["note_types"])
        del others[str(moved)]
        deck.as_in_303(note_types=others)
        for number in range(in_both):
            add_by_hand(f"Bia_{number}", f"q{number}")

        stats = deck.sync(*rows)

        assert stats.created == (0 if are_moved else 1)
        assert (str(moved) in deck.info["note_types"]) is are_moved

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
            second.as_in_303(note_types={})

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
            second.as_in_303(note_types={})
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

    def test_note_types_without_a_note_do_not_tell(self, col, connect, students):
        """
        If the spreadsheet was connected again next to another one with its title, version
        3.0.3 registered new note types with a number in their names, and gave it a new deck.
        """
        students("Ana")
        deck = connect("S1")
        deck.sync(*self.OLD)
        before = {note.id for note in deck.notes().values()}
        name = "Sheets2Anki - Biology #conflict1 - Ana - Basic"
        empty = note_types.create_model(col, name, "Basic")
        deck_name = "Sheets2Anki::Biology #conflict1"
        config_manager.link_local_deck(deck.key, col.decks.id(deck_name), deck_name)
        deck.as_in_303(note_types={str(empty["id"]): name})

        assert counts(deck.sync(*self.OLD)) == {"unchanged": 4}
        assert {*col.find_notes("")} == before

    @pytest.mark.parametrize("has_another_deck", [False, True])
    def test_note_types_with_notes_of_both(
        self, col, connect, students, study, has_another_deck
    ):
        """
        Version 3.0.3 had both in one deck, and lost track of the note types. One has mostly
        notes of this spreadsheet, the other one mostly those of the other spreadsheet.
        """
        students("Ana")
        deck = connect("S1")
        rows = [
            *([str(n), f"{{{{c1::x}}}} {n}", "", "true", "Ana"] for n in (1, 2)),
            ["3", "ours", "", "true", "Ana"],
        ]
        deck.sync(*rows)
        ours = deck.notes()
        theirs = []
        for key, same_type in (
            ("Ana_3", "Ana_1"),
            ("Ana_1", "Ana_3"),
            ("Ana_2", "Ana_3"),
        ):
            note = col.new_note(ours[same_type].note_type())
            note["ID"], note["QUESTION"] = key, "{{c1::theirs}}"
            col.add_note(note, ours[same_type].cards()[0].did)
            theirs.append(study(note).note())
        if has_another_deck:
            name = "Sheets2Anki::Biology+"
            config_manager.link_local_deck(deck.key, col.decks.id(name), name)
        deck.as_in_303(note_types={})

        stats = deck.sync(*rows)

        # Regression: row 3 got the note of the other one, instead of its own.
        result = {"created": 1} if has_another_deck else {"updated": 1}
        assert counts(stats) == {"unchanged": 2, **result}
        for note in theirs:
            before = note.fields, note.mid
            note.load()
            assert (note.fields, note.mid) == before
        assert col.note_count() == 6 + has_another_deck
        assert counts(deck.sync(*rows)) == {"unchanged": 3}

    def test_a_corrected_question_is_that_of_the_other_one(
        self, col, connect, students, study
    ):
        """The user has moved the note of the other one into this deck."""
        students("Ana")
        first, second = connect("S1"), connect("S2")
        first.sync(*self.OLD)
        second.sync(*self.NEW)
        own, others = first.notes()["Ana_1"], study(second.notes()["Ana_1"])
        col.set_deck([others.id], own.cards()[0].did)
        without_marks(col)
        rows = [self.OLD[0], self.NEW[1], *self.OLD[2:]]

        stats = first.sync(*rows)

        # The row goes on with its own note, although the other one has its question.
        assert counts(stats) == {"updated": 1, "unchanged": 3}
        assert not stats.warnings
        assert col.get_note(own.id)["QUESTION"] == "new 1"
        assert counts(first.sync(*rows)) == {"unchanged": 4}

    def test_all_notes_of_a_copy_are_in_this_deck(self, col, connect, students):
        """The user has moved them there. They are not other ones for the same rows."""
        students("Ana")
        first, second = connect("S1"), connect("S2", "Copy")
        first.sync(*self.OLD)
        second.sync(*self.OLD)
        [home] = {card.did for note in first.notes().values() for card in note.cards()}
        moved = [card.id for note in second.notes().values() for card in note.cards()]
        col.set_deck(moved, home)

        for deck in (first, second):
            stats = deck.sync(*self.OLD)

            assert counts(stats) == {"unchanged": 4}
            assert not stats.warnings

    def test_a_note_of_the_other_one_has_the_same_question(
        self, col, connect, students, study
    ):
        """
        Version 3.0.3 had both in one deck, and lost track of their note types. The question
        is in both spreadsheets, and the user has studied the note of the other one.
        """
        students("Ana")
        deck = connect("S1")
        deck.sync(*self.OLD)
        before = {key: note.id for key, note in deck.notes().items()}
        name = "Sheets2Anki - Biology #conflict1 - Ana - Basic"
        other_type = note_types.create_model(col, name, "Basic")
        for row_id, question, answer, *_ in (self.OLD[0], *self.NEW[1:]):
            note = col.new_note(other_type)
            note["ID"], note["QUESTION"] = f"Ana_{row_id}", question
            note["ANSWER"] = answer
            col.add_note(note, deck.deck_id)
            study(note)
        deck.as_in_303(note_types={})

        stats = deck.sync(["0", "old 0", "new", "true", "Ana"], *self.OLD[1:])

        assert counts(stats) == {"updated": 1, "unchanged": 3}
        assert not stats.warnings
        assert col.get_note(before["Ana_0"])["ANSWER"] == "new"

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
        use_note_type(old_type, *second.notes().values())

        stats = second.sync(*self.NEW)

        assert counts(stats) == {"updated": 1, "created": 2}
        assert col.get_note(note.id).mid != old_type
        (warning,) = stats.warnings
        assert "another question, answer or concept: Ana_0, Ana_2." in warning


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
        use_note_type(last_year["Ana_1"].mid, *second.notes().values())
        shared = {
            str(last_year["Ana_1"].mid): f"{self.PREFIX} - Ana - Basic",
            str(last_year["Bia_9"].mid): f"{self.PREFIX} - Bia - Basic",
        }
        second.as_in_303(note_types=shared)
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
            this_year.as_in_303(note_types=info)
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

    def test_a_card_type_of_the_user(
        self, col, last_year, this_year, connect, remote_deck
    ):
        """
        The user has added one, and then adds last year's spreadsheet again. Its notes get
        note types of their own.
        """
        this_year.sync(*self.NEW)
        for key in ("Ana_1", "Bia_9"):
            NoteType(col, last_year[key].mid).add_card_type("Mine")
        for number, card_id in enumerate(col.find_cards("card:Mine"), 40):
            card = col.get_card(card_id)
            card.type, card.queue, card.ivl, card.reps = 2, 2, number, 3
            col.update_card(card)

        def cards():
            found = map(col.get_card, col.find_cards(""))
            return {c.id: (c.nid, c.ord, c.ivl, c.reps, c.did) for c in found}

        before = cards()
        assert len(before) == 20
        rows = (*self.OLD, *self.BIAS)
        first = connect("S1", content=remote_deck(*rows))

        stats = first.sync(*rows)

        # Regression: Anki deleted their cards of this card type.
        assert cards() == before
        assert counts(stats) == {"updated": 7}
        used = {note.mid for note in first.notes().values()}
        assert used.isdisjoint(note.mid for note in last_year.values())
        assert counts(first.sync(*rows)) == {"unchanged": 7}
        assert counts(this_year.sync(*self.NEW)) == {"unchanged": 3}

    def test_a_row_with_the_same_question(self, this_year, unchanged):
        """The new spreadsheet may be a copy of the old one."""
        rows = (*self.NEW, self.OLD[3])

        stats = this_year.sync(*rows)

        assert counts(stats) == {"unchanged": 3, "created": 1}
        assert "Ana_4" in this_year.notes()
        # Regression: nobody said so.
        [warning] = stats.warnings
        assert "1 note(s) were created, although another deck has one" in warning
        assert "question: Ana_4. These may belong to another" in warning
        assert not this_year.sync(*rows).warnings

    def test_a_deleted_note(self, col, last_year, this_year):
        """The settings know it as one that may be of another spreadsheet."""
        this_year.sync(*self.NEW)
        deleted = last_year["Ana_4"].id
        assert deleted in config_manager.unclear_notes(this_year.info)
        col.remove_notes([deleted])

        stats = this_year.sync(*self.NEW, self.OLD[3])

        assert counts(stats) == {"unchanged": 3, "created": 1}
        assert not stats.warnings

    def test_a_changed_row(self, this_year, unchanged):
        # Regression: the note with more reviews was the one that got the text.
        stats = this_year.sync(["1", "?", "!", "true", "Ana"], *self.NEW[1:])

        assert counts(stats) == {"unchanged": 2, "updated": 1}
        assert this_year.notes()["Ana_1"]["QUESTION"] == "?"
        assert not stats.warnings

    @pytest.mark.parametrize("question", ["new 9", "old 9"])
    def test_a_new_student(self, this_year, unchanged, question):
        """The notes of the others tell where those of the student come from."""
        stats = this_year.sync(*self.NEW, ["9", question, "b", "true", "Bia"])

        assert counts(stats) == {"unchanged": 3, "created": 1}
        assert this_year.notes()["Bia_9"]["QUESTION"] == question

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
        assert "another question, answer or concept: Ana_4." in warning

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

        yes = dict.fromkeys(
            ("confirm_deletion", "confirm_replacement"), lambda *_: True
        )
        stats = this_year.sync(self.OLD[3], **yes)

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
        assert "another question, answer or concept: Ana_5." in stats.warnings[0]
        students("Bia", auto_remove_disabled_students=True)
        assert remove_student_data(col, {"Ana"}) == {"Ana": 4}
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

    @pytest.mark.parametrize("is_moved_in_part", [False, True])
    def test_a_note_that_a_restore_brought_back(
        self, col, last_year, this_year, unchanged, is_moved_in_part
    ):
        """The settings of another computer do not know yet that it may be last year's."""
        this_year.sync(*self.NEW)
        old, moved = last_year["Ana_4"], this_year.notes()["Ana_1"]
        if is_moved_in_part:
            note_type = old.note_type()
            template = col.models.new_template("Mine")
            template["qfmt"], template["afmt"] = "{{ANSWER}}", "{{QUESTION}}"
            col.models.add_template(note_type, template)
            col.models.update_dict(note_type)
            col.set_deck([old.cards()[1].id], col.decks.id("Mine"))
        unclear = this_year.info["unclear_notes"]
        unclear[str(old.mid)].remove(old.id)
        config_manager.update_deck_info(this_year.key, unclear_notes=unclear)
        flag_restored(col, [old.mid])
        col.set_deck(moved.card_ids(), col.decks.id("Mine"))

        rows = (["1", "corrected", "b", "true", "Ana"], *self.NEW[1:])
        stats = this_year.sync(*rows, ["4", "new 4", "b", "true", "Ana"])

        assert counts(stats) == {"unchanged": 2, "updated": 1, "created": 1}
        assert col.get_note(moved.id)["QUESTION"] == "corrected"
        assert "another question, answer or concept: Ana_4." in stats.warnings[0]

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
    def deck(self, connect, students):
        """Its link names the tab. So it is the right one, also if all questions change."""
        students("Ana", "Bia")
        return connect(gid="0")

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
        deck.as_in_303(note_types={})

        # Regression: the note without a row was a reason to make the other one again.
        stats = deck.sync(self.ROWS[0], *self.BIAS)

        assert counts(stats) == {"unchanged": 5}
        assert set(deck.notes()) == {"Bia_5", "Bia_6", "Bia_7", "Bia_8"}

    @pytest.fixture
    def after_an_update(self, deck):
        """Version 3.0.3 did not remember which notes the user moved."""

        def forget():
            assert not any(deck.info["unclear_notes"].values())
            deck.as_in_303()

        return forget

    def test_the_first_time_after_an_update(self, deck, move, after_an_update):
        """Rows that were deleted say nothing about the others."""
        rows = [[str(n), f"q{n}", "a", "true", "Ana"] for n in range(6)]
        deck.sync(*rows)
        move(*deck.notes())
        after_an_update()

        stats = deck.sync(*self.edited(rows[:1]), *rows[1:3])

        assert counts(stats) == {"updated": 1, "unchanged": 2}

    @pytest.mark.parametrize("is_restored", [False, True])
    def test_a_deck_moved_out_of_the_other_one(
        self, col, deck, after_an_update, is_restored
    ):
        """It looks like the one of another spreadsheet, but the note type is known."""
        deck.sync(*self.ROWS)
        note_type_ids = map(int, deck.info["note_types"])
        col.decks.rename(col.decks.id("Sheets2Anki::Biology::Ana"), "Languages::Ana")
        assert not deck.notes()
        if is_restored:  # on another computer
            without_marks(col)
            flag_restored(col, note_type_ids)
        else:
            after_an_update()

        stats = deck.sync(*self.edited(self.ROWS[:1]), *self.ROWS[1:])

        assert counts(stats) == {"updated": 1, "unchanged": 3}

    @pytest.mark.parametrize("name", ["Nothing", "Sheets2Anki - Biology - Basic"])
    def test_the_settings_do_not_tell_the_student(self, col, deck, move, name):
        """They are damaged or very old, and a restore has brought back notes."""
        deck.sync(*self.ROWS)
        move(*deck.notes())
        [note_type_id] = deck.info["note_types"]
        config_manager.update_deck_info(deck.key, note_types={note_type_id: name})
        without_marks(col)
        flag_restored(col, [int(note_type_id)])
        before = {*col.find_notes("")}
        rows = (*self.edited(self.ROWS[:1]), *self.ROWS[1:])

        # All of them get another note type, and keep their review history.
        assert counts(deck.sync(*rows)) == {"updated": 4}

        assert {*col.find_notes("")} == before
        assert counts(deck.sync(*rows)) == {"unchanged": 4}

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
            config_manager.add_foreign_notes(info := deck.info, added)
            unclear = info["unclear_notes"]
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
        assert "another question, answer or concept: Ana_6" in stats.warnings[0]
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

    def test_the_own_ones_do_not_vouch_for_them(self, col, deck, add_foreign):
        """If they did, those without a row would be deleted."""
        deck.sync(*self.ROWS)
        [card] = deck.notes()["Ana_1"].cards()
        foreign = add_foreign(card.did, Ana_7="other 7", Ana_8="other 8")

        assert counts(deck.sync(*self.ROWS)) == {"unchanged": 5}

        assert config_manager.foreign_notes(deck.info) == {*foreign}
        assert len(col.find_notes("QUESTION:other*")) == 2

    def test_they_come_from_this_spreadsheet(self, deck, add_foreign):
        """
        One has a copy with another question. That does not mean that there are those of two
        units. So the one whose question was corrected goes on, too.
        """
        deck.sync(self.ROWS[0])
        add_foreign(deck.deck_id, Ana_2="q2", Ana_3="q3", Ana_4="q4", Ana_5="old 5")
        add_foreign(deck.deck_id, Ana_2="my own question")

        stats = deck.sync(*self.ROWS)

        assert counts(stats) == {"unchanged": 1, "updated": 4}
        [warning] = stats.warnings
        assert warning.startswith("1 note(s) exist more than once")
        assert config_manager.foreign_notes(deck.info) == set()

    def test_the_note_type_is_not_registered(self, deck, add_foreign):
        """Only the other notes tell whether it belongs to this spreadsheet."""
        deck.sync(*self.ROWS)
        add_foreign(deck.deck_id, **{f"Ana_{n}": f"other {n}" for n in range(1, 11)})
        deck.as_in_303(note_types={}, unclear_notes=deck.info["unclear_notes"])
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
            deck.as_in_303(note_types=lost)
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
        without_marks(col)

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
        second = connect("S2", "Biology - Ana")
        row = ["1", "q", "a", "true", "Ana - Silva"]
        first.sync(row)
        notes = {"elsewhere": first.notes()["Ana - Silva_1"]}
        name = notes["elsewhere"].note_type()["name"]
        shared = note_types.create_model(col, name, "Basic")
        second.as_in_303(note_types={str(shared["id"]): name})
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
        second = connect("S2", "Biology - Ana")
        rows = [[*row[:4], "Ana - Silva"] for row in self.ROWS]
        first.sync(*rows)
        before = study(first.notes()["Ana - Silva_1"])
        second.as_in_303(note_types=first.info["note_types"])
        first.as_in_303(note_types={})

        # Regression: the first spreadsheet did not find its notes any more.
        rows[2][1] = "corrected"
        stats = first.sync(*rows)

        assert counts(stats) == {"updated": 3, "created": 1}
        assert first.notes()["Ana - Silva_1"].cards()[0].id == before.id
        assert col.get_card(before.id).ivl == 30
        assert (
            "another question, answer or concept: Ana - Silva_2." in stats.warnings[0]
        )
        stats = first.sync(*rows)
        assert counts(stats) == {"unchanged": 4}
        assert not stats.warnings

    def test_a_note_type_of_two_students_and_moved_notes(self, col, connect, students):
        """Those tell nothing about the note of the other spreadsheet."""
        students("Ana - Silva", "Silva")
        first, second = connect("S1", "Biology"), connect("S2", "Biology - Ana")
        rows = [[*row[:4], "Ana - Silva"] for row in self.ROWS]
        first.sync(*rows)
        second.as_in_303(note_types=first.info["note_types"])
        second.sync(["1", "other", "b", "true", "Silva"])
        note = second.notes()["Silva_1"]
        moved = [card for n in first.notes().values() for card in n.card_ids()]
        col.set_deck(moved, col.decks.id("Favorites"))
        second.forget()
        first.as_in_303()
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
        second.as_in_303(note_types=shared)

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
        second.as_in_303(note_types=dict(shared))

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
        second.as_in_303(note_types=shared)
        if not was_examined:
            first.as_in_303()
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
        assert "another question, answer or concept: Ana_6" in stats.warnings[0]
        assert [col.get_note(note.id)["QUESTION"] for note in moved] == [
            f"second {n}" for n in range(6, 6 + count)
        ]
        assert counts(first.sync(*rows)) == {"unchanged": 7}

    @pytest.mark.parametrize("knows_both", [True, False])
    @pytest.mark.parametrize("is_own_moved", [True, False])
    def test_a_note_moved_to_the_deck_of_a_copy_of_the_spreadsheet(
        self, col, connect, students, study, is_own_moved, knows_both
    ):
        students("Ana")
        first, second = connect("FIRST", "First"), connect("SECOND", "Second")
        first.sync(*self.ROWS)
        second.sync(*self.ROWS)
        if is_own_moved:
            own = second.notes()["Ana_1"]
            col.set_deck(own.card_ids(), col.decks.id("Mine"))
        note = first.notes()["Ana_1"]
        col.set_deck([study(note).id], second.deck_id)
        if not knows_both:
            # This is another computer, where only the second one is connected.
            config_manager.forget_deck(config_manager.disconnect_deck(first.url))

        for deck in (second, first) if knows_both else (second,):
            # Regression: the row took over the note if its own one was in another deck.
            stats = deck.sync(*self.ROWS)
            assert counts(stats) == {"unchanged": 2}
            assert not stats.warnings
        assert col.get_note(note.id).mid == note.mid

    def test_a_row_moved_to_another_spreadsheet(self, col, connect, students, study):
        """The user moved its note along, so that it keeps its reviews."""
        students("Ana")
        first, second = connect("FIRST", "First"), connect("SECOND", "Second")
        first.sync(*self.ROWS)
        second.sync(self.ROWS[1])
        note = first.notes()["Ana_1"]
        col.set_deck([study(note).id], second.deck_id)

        assert counts(second.sync(*self.ROWS)) == {"unchanged": 1, "updated": 1}

        assert second.notes()["Ana_1"].id == note.id
        assert counts(first.sync(self.ROWS[1])) == {"unchanged": 1}

    def test_students_that_differ_in_case(self, deck, students):
        students("Ana", "ana")
        rows = (["1", "q", "a", "true", "Ana"], ["2", "q", "a", "true", "ana"])

        assert counts(deck.sync(*rows)) == {"created": 2}
        registered = deck.info["note_types"]
        assert len(registered) == 2
        assert counts(deck.sync(*rows)) == {"unchanged": 2}
        assert deck.info["note_types"] == registered

        # Regression: without the settings, both note types went to one of them.
        deck.as_in_303(note_types={})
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

    @pytest.mark.parametrize("by_303", [False, True])
    def test_most_rows_are_gone(self, col, deck, sync_there, by_303):
        rows = [[str(n), "{{c1::x}}", "", "true", "Ana"] for n in range(3, 9)]
        deck.sync(*self.ROWS)
        before = sync_there(*self.ROWS, *rows)
        for row in rows[:2]:
            row[1] = "{{c1::corrected}}"
        if by_303:
            without_marks(col)

        stats = deck.sync(*self.ROWS, *rows[:2])

        result = {"created": 2} if by_303 else {"updated": 2, "deleted": 4}
        assert counts(stats) == {"unchanged": 2, **result}
        assert bool(stats.warnings) == by_303
        left = {*before.values()} & {*col.find_notes("")}
        questions = [col.get_note(note_id)["QUESTION"] for note_id in left]
        assert questions.count("{{c1::x}}") == (6 if by_303 else 0)

    @pytest.mark.parametrize("marked_for", ["S1#", "S2#", None])
    @pytest.mark.parametrize("has_others", [True, False])
    @pytest.mark.parametrize("name", ["Biology", "Biology #conflict1", "Physics"])
    def test_what_may_be_of_another_spreadsheet(
        self, col, students, connect, name, has_others, marked_for
    ):
        """It may have the same title, and the user may have moved its notes here."""
        students("Ana")
        deck = connect("S1")
        deck.sync(*self.ROWS)
        cloze = note_types.create_model(
            col, f"Sheets2Anki - {name} - Ana - Cloze", CLOZE
        )
        if marked_for:
            put_mark(col, cloze["id"], marked_for, "Ana", CLOZE)
        if not has_others:
            col.remove_notes([note.id for note in deck.notes().values()])
        note = col.new_note(cloze)
        note["ID"], note["QUESTION"] = "Ana_3", "{{c1::x}}"
        col.add_note(note, deck.deck_id)

        stats = deck.sync(*self.ROWS, ["3", "{{c1::other}}", "", "true", "Ana"])

        is_ours = marked_for == "S1#"
        assert (stats.updated, stats.deleted) == (is_ours, 0)
        assert stats.unchanged == (2 if has_others else 0)
        question = "{{c1::other}}" if is_ours else "{{c1::x}}"
        assert col.get_note(note.id)["QUESTION"] == question

    @pytest.mark.parametrize("by_303", [False, True])
    def test_notes_in_another_deck(self, col, deck, sync_there, by_303):
        """
        If they have no mark, they may be those of another spreadsheet with this title.
        """
        rows = [[str(n), "{{c1::x}}", "", "true", "Ana"] for n in (3, 4, 5, 6)]
        deck.sync(*self.ROWS)
        sync_there(*self.ROWS, *rows)
        notes = [deck.notes()[f"Ana_{n}"] for n in (3, 4, 5, 6)]
        cards = [note.cards()[0].id for note in notes[:2]]
        col.set_deck(cards, col.decks.id("Mine"))
        for row in rows:
            row[1] = "{{c1::corrected}}"
        if by_303:
            without_marks(col)

        stats = deck.sync(*self.ROWS, *rows)

        result = {"created" if by_303 else "updated": 4}
        assert counts(stats) == {"unchanged": 2, **result}
        assert bool(stats.warnings) == by_303
        question = "{{c1::x}}" if by_303 else "{{c1::corrected}}"
        assert {col.get_note(note.id)["QUESTION"] for note in notes} == {question}
