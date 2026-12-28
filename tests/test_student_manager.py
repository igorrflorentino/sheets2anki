"""Finding students in the spreadsheets, and removing the data of disabled ones."""

import threading
import unicodedata

import pytest

from src import config_manager as cm
from src import student_manager as sm
from src.background import OperationCancelled
from src.sheet_url import RemoteDeckError

pytestmark = pytest.mark.integration

ROW = ("1", "q", "a", "true", "Ana, Bia")


def note_type_names(col):
    names = [entry.name for entry in col.models.all_names_and_ids()]
    return sorted(name for name in names if name.startswith("Sheets2Anki"))


class TestDiscovery:
    def test_students_of_a_spreadsheet(self, web):
        rows = [
            ["ID", "QUESTION", "ANSWER", "STUDENTS"],
            ["1", "q", "a", "Ana, Bia"],
            ["2", "q", "a", "Bia,  Caio,"],
            ["3", "q", "a", ""],
        ]
        info = {"remote_deck_url": web.sheet("SHEET1", rows)}

        assert sm.discover_students(info) == {"Ana", "Bia", "Caio"}

    def test_a_line_break_or_quote_hides_nobody(self, web):
        # An opening quote used to swallow all rows up to the next one.
        tsv = (
            "ID\tQUESTION\tANSWER\tSTUDENTS\r\n"
            '1\t"Hello\ta\tAna\r\n'
            "2\tq\ta\tBia\r\n"
            '3\tq"\ta\tCaio'
        )
        info = {"remote_deck_url": web.sheet("SHEET1", tsv)}

        assert sm.discover_students(info) == {"Ana", "Bia", "Caio"}

    def test_a_spreadsheet_that_cannot_be_read(self, web):
        with pytest.raises(RemoteDeckError, match="does not exist"):
            sm.discover_students({"remote_deck_url": web.url("GONE")})

    def test_students_of_all_spreadsheets(self, web, connect):
        header = ["ID", "QUESTION", "ANSWER", "STUDENTS"]
        connect("S1", "One")
        connect("S2", "Two")
        connect("GONE", "Three")
        web.sheet("S1", [header, ["1", "q", "a", "Ana, Bia"]])
        web.sheet("S2", [header, ["1", "q", "a", "Bia, Caio"]])

        found, errors = sm.discover_all_students()

        assert found == {"Ana", "Bia", "Caio"}
        [error] = errors
        assert error.startswith("Three: ")

    def test_giving_up(self, web, connect, monkeypatch):
        released = threading.Event()
        connect()
        monkeypatch.setattr(sm, "getRemoteDeck", lambda **_: released.wait(10))

        with pytest.raises(OperationCancelled):
            sm.discover_all_students(lambda: True)
        released.set()


class TestStudentsToRemove:
    @pytest.fixture(autouse=True)
    def history(self):
        cm.update_student_sync_history({"Ana", "Bia", "[MISSING_STUDENT]"})

    def test_a_student_the_history_does_not_know(self, connect, students):
        # Regression: their notes were deleted by the next sync, without a question. That
        # was the case after a deck was connected again, or a backup was restored.
        students("Ana", "Caio")
        connect().sync(("1", "q", "a", "true", "Ana, Caio"), ("2", "q", "a"))
        cm.remove_students_from_sync_history(
            {"Ana", "Bia", "Caio", "[MISSING_STUDENT]"}
        )
        students("Ana", auto_remove_disabled_students=True)

        assert sm.get_students_to_remove() == {"Caio"}

        students("Ana", sync_missing_students_notes=False)
        assert sm.get_students_to_remove() == {"Caio", "[MISSING_STUDENT]"}

    def test_nobody_unless_turned_on(self, students):
        students("Ana")

        assert sm.get_students_to_remove() == set()

    def test_synchronized_before_and_disabled_since(self, students):
        students("Ana", "Caio", auto_remove_disabled_students=True)

        assert sm.get_students_to_remove() == {"Bia"}

    def test_rows_without_a_student(self, students):
        students(
            "Ana",
            "Bia",
            auto_remove_disabled_students=True,
            sync_missing_students_notes=False,
        )

        assert sm.get_students_to_remove() == {"[MISSING_STUDENT]"}

    def test_the_same_name_in_another_unicode_form(self, students):
        # Older versions stored names the way the spreadsheet spelled them.
        cm.update_student_sync_history({unicodedata.normalize("NFD", "José")})
        students("Ana", "Bia", "José", auto_remove_disabled_students=True)

        assert sm.get_students_to_remove() == set()


class TestRemoval:
    def test_all_data_of_a_student(self, col, connect, students):
        students("Ana", "Bia")
        biology, physics = connect("SHEET1", "Biology"), connect("SHEET2", "Physics")
        biology.sync(ROW, ("2", "{{c1::q}}", "a", "true", "Bia"))
        physics.sync(ROW)
        cm.update_student_sync_history({"Ana", "Bia"})

        assert sm.count_student_notes(col, {"Bia"}) == {"Bia": 3}
        assert sm.remove_student_data(col, {"Bia"}) == {"Bia": 3}

        assert set(biology.notes()) == {"Ana_1"}
        assert set(physics.notes()) == {"Ana_1"}
        assert note_type_names(col) == [
            "Sheets2Anki - Biology - Ana - Basic",
            "Sheets2Anki - Physics - Ana - Basic",
        ]
        assert list(biology.info["note_types"].values()) == note_type_names(col)[:1]
        assert cm.get_students_with_sync_history() == {"Ana"}
        assert sm.count_student_notes(col, {"Bia"}) == {"Bia": 0}

    def test_the_users_own_decks_stay(self, col, connect, students, add_basic):
        students("Ana", "Bia")
        connect().sync(ROW)
        # Cleaning up by deck name used to delete all of these.
        mine = [
            add_basic("Sheets2Anki::Biology::Bia"),
            add_basic("Sheets2Anki::Mine::Bia::Topic"),
            add_basic("Languages::English::Bia"),
        ]

        assert sm.count_student_notes(col, {"Bia"}) == {"Bia": 1}
        assert sm.remove_student_data(col, {"Bia"}) == {"Bia": 1}
        assert [col.get_note(note.id)["Front"] for note in mine] == ["mine"] * 3

    @pytest.mark.parametrize("removed, kept", [("Ana", "Ana B"), ("Ana B", "Ana")])
    def test_names_that_contain_each_other(self, col, connect, students, removed, kept):
        students("Ana", "Ana B", "Ana_C", "Mariana")
        deck = connect()
        deck.sync(("1", "q", "a", "true", "Ana, Ana B, Ana_C, Mariana"))

        assert sm.remove_student_data(col, {removed}) == {removed: 1}

        assert set(deck.notes()) == {f"{kept}_1", "Ana_C_1", "Mariana_1"}

    def test_notes_the_user_added_by_hand_stay(self, col, connect, students):
        students("Ana", "Bia")
        deck = connect()
        deck.sync(ROW)
        note = col.new_note(deck.notes()["Bia_1"].note_type())
        note["ID"] = "mine"
        col.add_note(note, deck.deck_id)

        assert sm.count_student_notes(col, {"Bia"}) == {"Bia": 1}
        assert sm.remove_student_data(col, {"Bia"}) == {"Bia": 1}

        assert set(deck.notes()) == {"Ana_1", "mine"}

    def test_notes_moved_elsewhere_stay(self, col, connect, students):
        students("Ana", "Bia")
        deck = connect()
        deck.sync(ROW)
        note = deck.notes()["Bia_1"]
        col.set_deck([card.id for card in note.cards()], col.decks.id("Favorites"))

        assert sm.count_student_notes(col, {"Bia"}) == {"Bia": 0}
        assert sm.remove_student_data(col, {"Bia"}) == {}
        assert col.get_note(note.id)["ID"] == "Bia_1"
        assert "Sheets2Anki - Biology - Bia - Basic" in note_type_names(col)

    def test_a_card_in_another_deck(self, col, connect, students):
        # Regression: the note was deleted with all of its cards.
        students("Ana", "Bia")
        deck = connect()
        deck.sync(("1", "{{c1::a}} {{c2::b}}", "", "true", "Ana, Bia"))
        note = deck.notes()["Bia_1"]
        moved = note.cards()[1].id
        col.set_deck([moved], col.decks.id("Favorites"))

        assert sm.count_student_notes(col, {"Bia"}) == {"Bia": 1}
        assert sm.remove_student_data(col, {"Bia"}) == {"Bia": 1}

        assert [card.id for card in col.get_note(note.id).cards()] == [moved]
        assert set(deck.notes()) == {"Ana_1"}

    def test_note_types_missing_from_the_settings(self, col, connect, students):
        # Regression: those with the right name were registered, only because all of their
        # notes are in the local deck. They may be from another spreadsheet of that name.
        students("Ana", "Bia")
        deck = connect()
        deck.sync(ROW)
        cm.update_deck_info(deck.key, note_types={})

        assert sm.count_student_notes(col, {"Bia"}) == {"Bia": 0}
        assert sm.remove_student_data(col, {"Bia"}) == {}
        assert set(deck.notes()) == {"Ana_1", "Bia_1"}
        assert deck.info["note_types"] == {}

    def test_an_unknown_student(self, col, connect, students):
        students("Ana", "Bia")
        deck = connect()
        deck.sync(ROW)

        assert sm.count_student_notes(col, {"Zoe"}) == {"Zoe": 0}
        assert sm.remove_student_data(col, {"Zoe"}) == {}
        assert len(deck.notes()) == 2
