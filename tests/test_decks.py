"""Local decks of spreadsheets: connecting, finding, renaming."""

import pytest

from src import anki_ops
from src import config_manager as cm
from src import decks
from src.decks import connect_deck
from src.decks import ensure_local_deck
from src.decks import get_subdeck_name

pytestmark = pytest.mark.integration

ROW = ("1", "q", "a", "true", "Ana")


@pytest.fixture(autouse=True)
def ana(students):
    students("Ana")


def deck_name(col, deck):
    return col.decks.name(deck.deck_id)


class TestSubdeckNames:
    def test_every_level(self):
        row = {"IMPORTANCE": "High", "TOPIC": "A::B: c", "SUBTOPIC": " x/y  z! "}

        assert get_subdeck_name("Main::Deck", row, "Ana::B") == (
            "Main::Deck::Ana_B::High::A_B_ c::xy z::[MISSING_CONCEPT]"
        )

    def test_without_student(self):
        assert get_subdeck_name("Main", {}).startswith("Main::[MISSING_IMPORTANCE]::")

    def test_cells_without_usable_characters(self):
        assert get_subdeck_name("M", {"TOPIC": "???"}).split("::")[2] == (
            "[MISSING_TOPIC]"
        )


class TestConnecting:
    def test_a_new_spreadsheet_gets_a_new_deck(self, col, web):
        info = connect_deck(col, web.url("S1"), "Biology", is_test_deck=True)

        assert info["local_deck_name"] == "Sheets2Anki::Biology"
        assert info["remote_deck_name"] == "Biology"
        assert info["is_test_deck"] is True
        assert cm.get_remote_decks() == {"S1": info}
        assert col.decks.name(info["local_deck_id"]) == "Sheets2Anki::Biology"

    def test_a_deck_of_the_user_is_never_taken_over(self, col, web, add_basic):
        """Connecting used to reuse a deck of the same name, and later empty it."""
        mine = add_basic("Sheets2Anki::Biology")
        add_basic("Sheets2Anki::Biology_2::Child")

        info = connect_deck(col, web.url("S1"), "Biology")

        assert info["local_deck_name"] == "Sheets2Anki::Biology_3"
        assert mine.cards()[0].did != info["local_deck_id"]

    def test_an_empty_deck_is_used(self, col, web):
        existing = col.decks.id("sheets2anki::BIOLOGY")

        assert connect_deck(col, web.url("S1"), "Biology")["local_deck_id"] == existing

    def test_a_filtered_deck_is_not_used(self, col, web):
        col.decks.new_filtered("Sheets2Anki::Biology")

        info = connect_deck(col, web.url("S1"), "Biology")

        assert info["local_deck_name"] == "Sheets2Anki::Biology_2"

    def test_equal_titles_do_not_share_a_deck(self, connect, col):
        first = connect("S1", "Biology")
        second = connect("S2", "BIOLOGY")
        third = connect("S3", "Biology")

        assert first.info["remote_deck_name"] == "Biology"
        assert second.info["remote_deck_name"] == "BIOLOGY #conflict1"
        assert third.info["remote_deck_name"] == "Biology #conflict2"
        assert len({d.deck_id for d in (first, second, third)}) == 3

    def test_a_missing_title(self):
        assert (
            decks.resolve_remote_name_conflict(
                "https://docs.google.com/spreadsheets/d/S1/edit", " "
            )
            == "RemoteDeck"
        )


class TestReconnecting:
    def test_the_history_continues(self, col, connect, study):
        deck = connect()
        deck.sync(ROW)
        card = study(deck.notes()["Ana_1"])
        col.decks.rename(deck.deck_id, "My name")
        cm.disconnect_deck(deck.url)

        again = connect()

        assert again.info["local_deck_name"] == "My name"
        assert again.sync(ROW).unchanged == 1
        assert col.get_card(card.id).ivl == 30

    def test_the_spreadsheet_was_renamed_meanwhile(self, col, connect, study):
        deck = connect()
        deck.sync(ROW)
        study(deck.notes()["Ana_1"])
        cm.disconnect_deck(deck.url)

        again = connect(name="Biology 2")

        assert deck_name(col, again) == "Sheets2Anki::Biology 2"
        assert set(again.info["note_types"].values()) == {
            "Sheets2Anki - Biology 2 - Ana - Basic"
        }
        assert again.sync(ROW).unchanged == 1

    def test_the_deck_was_deleted_meanwhile(self, col, connect):
        deck = connect()
        deck.sync(ROW)
        old_id = deck.deck_id
        cm.disconnect_deck(deck.url)
        anki_ops.remove_decks(col, anki_ops.deck_tree_ids(col, old_id))

        again = connect()

        assert again.deck_id != old_id
        assert again.sync(ROW).created == 1

    def test_the_deck_is_not_shared_with_another_spreadsheet(self, col, connect):
        deck = connect("S1")
        deck.sync(ROW)
        cm.disconnect_deck(deck.url)

        other = connect("S2")

        assert other.deck_id != deck_id_of(cm.get_disconnected_decks()["S1"])
        assert deck_name(col, other) == "Sheets2Anki::Biology_2"
        assert connect("S1").deck_id != other.deck_id

    def test_notes_of_a_forgotten_deck_are_adopted(self, col, connect, study):
        """For example after ``meta.json`` was deleted."""
        deck = connect()
        deck.sync(ROW)
        deck_id = deck.deck_id
        study(deck.notes()["Ana_1"])
        cm.disconnect_deck(deck.url, remember=False)

        again = connect()

        assert again.deck_id == deck_id
        assert again.sync(ROW).unchanged == 1


def deck_id_of(info):
    return info["local_deck_id"]


class TestLocalDeck:
    def test_a_renamed_deck_is_the_same_deck(self, col, connect):
        deck = connect()
        deck_id = deck.deck_id
        col.decks.rename(deck_id, "Elsewhere::Bio")

        assert ensure_local_deck(col, deck.key) == (deck_id, "Elsewhere::Bio", False)
        assert deck.info["local_deck_name"] == "Elsewhere::Bio"

    def test_a_deleted_deck_is_created_again(self, col, connect):
        deck = connect()
        old_id = deck.deck_id
        col.decks.remove([old_id])

        new_id, name, recreated = ensure_local_deck(col, deck.key)

        assert (name, recreated) == ("Sheets2Anki::Biology", True)
        assert new_id == deck.deck_id != old_id

    def test_the_default_deck_is_replaced(self, col, connect):
        """Older versions could store it for a deck that had been deleted."""
        deck = connect()
        col.decks.remove([deck.deck_id])
        cm.update_deck_info(deck.key, local_deck_id=1, local_deck_name="Default")

        assert ensure_local_deck(col, deck.key)[2] is True
        assert deck.deck_id != 1


class TestArea:
    def test_decks_of_other_spreadsheets_are_left_out(self, col, connect):
        outer = connect("S1", "Outer")
        inner = connect("S2", "Inner")
        col.decks.rename(inner.deck_id, "Sheets2Anki::Outer::Sub::Inner")
        sub = col.decks.id("Sheets2Anki::Outer::Sub")
        deep = col.decks.id("Sheets2Anki::Outer::Sub::Inner::Deep")

        assert decks.own_area(col, "S1") == [outer.deck_id, sub]
        assert decks.own_area(col, "S2") == [inner.deck_id, deep]


class TestRenamedSpreadsheet:
    def rename(self, col, deck, title):
        return decks.apply_remote_title(col, deck.url, title)

    def test_everything_follows(self, col, connect, study):
        cm.set_deck_options_mode("individual")
        deck = connect()
        deck.sync(ROW, ("2", "{{c1::x}}", "", "true", "Ana"))
        study(deck.notes()["Ana_1"])
        group = col.decks.add_config("Sheets2Anki - Biology")
        group["new"]["perDay"] = 7
        col.decks.update_config(group)

        assert self.rename(col, deck, "Bio 2") == ("Biology", "Bio 2")

        assert deck.info["remote_deck_name"] == "Bio 2"
        assert deck.info["local_deck_name"] == "Sheets2Anki::Bio 2"
        assert deck.info["local_deck_configurations_package_name"] == (
            "Sheets2Anki - Bio 2"
        )
        assert deck_name(col, deck) == "Sheets2Anki::Bio 2"
        for note_type_id, name in deck.info["note_types"].items():
            assert col.models.get(int(note_type_id))["name"] == name
            assert name.startswith("Sheets2Anki - Bio 2 - Ana - ")
        groups = {g["name"]: g["new"]["perDay"] for g in col.decks.all_config()}
        assert groups["Sheets2Anki - Bio 2"] == 7
        assert "Sheets2Anki - Biology" not in groups
        assert deck.sync(ROW, ("2", "{{c1::x}}", "", "true", "Ana")).unchanged == 2

    @pytest.mark.parametrize("title", [None, "", "Biology"])
    def test_nothing_changes(self, col, connect, title):
        """An unreadable title used to rename the deck to a made-up name."""
        deck = connect()
        before = cm.get_meta()

        assert self.rename(col, deck, title) is None
        assert cm.get_meta() == before

    def test_a_conflict_suffix_is_not_a_new_title(self, col, connect):
        connect("S1", "Biology")
        second = connect("S2", "Biology")

        assert self.rename(col, second, "Biology") is None
        assert second.info["remote_deck_name"] == "Biology #conflict1"

    def test_a_name_of_the_user_is_kept(self, col, connect):
        deck = connect()
        col.decks.rename(deck.deck_id, "Mine")

        self.rename(col, deck, "Bio 2")

        assert deck_name(col, deck) == "Mine"
        assert deck.info["remote_deck_name"] == "Bio 2"

    def test_an_occupied_name_is_not_merged(self, col, connect, add_basic):
        deck = connect()
        add_basic("Sheets2Anki::Bio 2")

        self.rename(col, deck, "Bio 2")

        assert deck_name(col, deck) == "Sheets2Anki::Biology"

    def test_only_the_case_changed(self, col, connect):
        deck = connect()

        self.rename(col, deck, "BIOLOGY")

        assert deck_name(col, deck) == "Sheets2Anki::BIOLOGY"

    def test_only_the_deck_part_of_a_name_changes(self, col, connect, students):
        """Every occurrence of the old name used to be replaced."""
        students("Bio Ana")
        deck = connect("S1", "Bio")
        deck.sync(("1", "q", "a", "true", "Bio Ana"))

        self.rename(col, deck, "Chem")

        (name,) = deck.info["note_types"].values()
        assert name == "Sheets2Anki - Chem - Bio Ana - Basic"
        assert deck.notes()["Bio Ana_1"].note_type()["name"] == name

    def test_a_preset_of_the_user_keeps_its_name(self, col, connect):
        cm.set_deck_options_mode("individual")
        deck = connect()
        col.decks.add_config("Sheets2Anki - Bio 2")
        col.decks.add_config("Sheets2Anki - Biology")

        self.rename(col, deck, "Bio 2")

        names = {group["name"] for group in col.decks.all_config()}
        assert {"Sheets2Anki - Bio 2", "Sheets2Anki - Biology"} <= names

    def test_the_local_deck_is_gone(self, col, connect):
        deck = connect()
        col.decks.remove([deck.deck_id])

        assert self.rename(col, deck, "Bio 2") == ("Biology", "Bio 2")
        assert ensure_local_deck(col, deck.key)[1] == "Sheets2Anki::Bio 2"
