"""Menu actions: adding, synchronizing and disconnecting decks."""

import pytest
from aqt.qt import QInputDialog

from src import config_manager as cm
from src import deck_manager
from src import meta_store
from src import templates_and_definitions as cols
from src.ui.add_deck_dialog import AddDeckDialog
from src.ui.disconnect_dialog import DisconnectDialog
from src.ui.sync_dialog import SyncDialog

pytestmark = pytest.mark.integration

HEADERS = ["ID", "QUESTION", "ANSWER", "SYNC", "STUDENTS"]
ROW = ["1", "q", "a", "true", ""]


def note_type_names(col):
    names = [entry.name for entry in col.models.all_names_and_ids()]
    return sorted(name for name in names if name.startswith("Sheets2Anki"))


def test_synchronizing_a_selection(connect, web, dialogs):
    first, second = connect("S1", "Biology"), connect("S2", "Physics")
    web.sheet("S1", [HEADERS, ROW])
    web.sheet("S2", [HEADERS, ROW])

    def choose(dialog):
        assert isinstance(dialog, SyncDialog)
        dialog.deck_list.select(["S2"])
        dialog.accept()
        return dialog.result()

    dialogs.answer(choose)
    deck_manager.syncDecksWithSelection()

    assert (len(first.notes()), len(second.notes())) == (0, 1)


def test_cancelling_the_selection(connect, web):
    connect()

    deck_manager.syncDecksWithSelection()

    assert web.requests == []


def test_adding_a_deck(col, web, dialogs):
    url = web.sheet("S1", [HEADERS, ROW], title="Biology")

    def add(dialog):
        assert isinstance(dialog, AddDeckDialog)
        dialog.show()
        dialog.url_edit.setText(url)
        dialog.validation_timer.timeout.emit()
        dialog.add_button.click()
        return dialog.result()

    dialogs.answer(add)
    deck_manager.addNewDeck()

    assert cm.get_deck_info(url)["last_sync"]
    assert col.decks.by_name("Sheets2Anki::Biology")
    assert col.find_notes("deck:Sheets2Anki::Biology")


def test_not_adding_a_deck(col, web):
    deck_manager.addNewDeck()

    assert cm.get_remote_decks() == {}
    assert web.requests == []


class TestTestDeck:
    @pytest.fixture(autouse=True)
    def choice(self, monkeypatch):
        """What the user picks in the list."""
        [(name, _)] = cols.TEST_SHEETS_URLS
        choice = [name, True]
        monkeypatch.setattr(QInputDialog, "getItem", lambda *_: tuple(choice))
        return choice

    @pytest.fixture
    def url(self, web):
        [(_, url)] = cols.TEST_SHEETS_URLS
        web.sheet(cm.get_deck_id(url), [HEADERS, ROW])
        return url

    def test_import(self, col, url, dialogs):
        deck_manager.import_test_deck()

        info = cm.get_deck_info(url)
        assert info["is_test_deck"] is True
        assert info["sync_count"] == 1
        assert info["remote_deck_name"] == "Sheets2Anki Template (Edit Link)"

        before = len(dialogs.shown)
        deck_manager.import_test_deck()
        assert "already configured as" in dialogs.texts[-1]
        assert len(dialogs.shown) == before + 1

    def test_the_title_wins_over_the_name_in_the_list(self, col, url, web):
        web.sheet(cm.get_deck_id(url), [HEADERS, ROW], title="Template")

        deck_manager.import_test_deck()

        assert cm.get_deck_info(url)["remote_deck_name"] == "Template"

    def test_cancelling(self, col, url, choice, web):
        choice[1] = False

        deck_manager.import_test_deck()

        assert cm.get_remote_decks() == {}
        assert web.requests == []


class TestDisconnecting:
    @pytest.fixture
    def disconnect(self, dialogs):
        """Disconnects decks the way a user does."""

        def run(*keys, delete):
            def choose(dialog):
                assert isinstance(dialog, DisconnectDialog)
                dialog.deck_list.select(keys)
                dialog.delete_local_data_checkbox.setChecked(delete)
                dialog.accept()
                return dialog.result()

            dialogs.answer(choose, True)
            deck_manager.removeRemoteDeck()

        return run

    def test_cancelling(self, connect, mw):
        connect()

        deck_manager.removeRemoteDeck()

        assert len(cm.get_remote_decks()) == 1
        mw.reset.assert_not_called()

    def test_keeping_the_local_data(
        self, col, connect, web, study, disconnect, dialogs
    ):
        deck = connect("S1", "Biology")
        deck.sync(("1", "q", "a"))
        note = deck.notes()["[MISSING_STUDENT]_1"]
        study(note)

        disconnect("S1", delete=False)

        assert cm.get_remote_decks() == {}
        assert col.get_note(note.id).cards()[0].ivl == 30
        assert "• Sheets2Anki::Biology" in dialogs.texts[-1]
        assert "continues with the same deck" in dialogs.texts[-1]

        # Connecting it again finds the notes, whatever their deck is called now.
        col.decks.rename(col.decks.by_name("Sheets2Anki::Biology"), "Renamed")
        deck = connect("S1", "Biology")
        assert deck.sync(("1", "q", "a")).unchanged == 1
        assert deck.info["local_deck_name"] == "Renamed"

    def test_deleting_the_local_data(self, col, connect, disconnect, mw, dialogs):
        deck, other = connect("S1", "Biology"), connect("S2", "Physics")
        deck.sync(("1", "q", "a"), ("2", "{{c1::q}}", "a"))
        other.sync(("1", "q", "a"))

        disconnect("S1", delete=True)

        assert list(cm.get_remote_decks()) == ["S2"]
        assert cm.get_disconnected_decks() == {}
        assert col.decks.by_name("Sheets2Anki::Biology") is None
        assert note_type_names(col) == [
            "Sheets2Anki - Physics - [MISSING_STUDENT] - Basic"
        ]
        assert len(other.notes()) == 1
        assert "all local data deleted" in dialogs.texts[-1]
        mw.reset.assert_called_once()

    def test_a_deck_deleted_in_anki(self, col, connect, disconnect, add_basic):
        deck = connect("S1", "Biology")
        deck.sync(("1", "q", "a"))
        mine = add_basic("Default")
        col.decks.remove([deck.deck_id])

        disconnect("S1", delete=True)

        # Anki returns Default for a missing deck, so this used to delete all of it.
        assert col.get_note(mine.id)["Front"] == "mine"
        assert cm.get_remote_decks() == {}
        assert note_type_names(col) == []

    def test_decks_of_other_spreadsheets_below_it(
        self, col, connect, disconnect, add_basic
    ):
        outer, inner = connect("S1", "Biology"), connect("S2", "Cells")
        outer.sync(("1", "q", "a"))
        inner.sync(("1", "q", "a"))
        col.decks.rename(col.decks.get(inner.deck_id), "Sheets2Anki::Biology::Cells")
        mine = add_basic("Sheets2Anki::Biology::My notes")

        disconnect("S1", delete=True)

        assert set(inner.notes()) == {"[MISSING_STUDENT]_1"}
        assert col.decks.name(inner.deck_id) == "Sheets2Anki::Biology::Cells"
        # The dialog announces that everything in the deck goes.
        assert col.find_notes(f"nid:{mine.id}") == []

    def test_a_deck_together_with_the_ones_below_it(self, col, connect, disconnect):
        # Regression: the outer deck stayed, because it was not empty yet.
        outer, inner = connect("S1", "Biology"), connect("S2", "Cells")
        outer.sync(("1", "q", "a"))
        inner.sync(("1", "q", "a"))
        col.decks.rename(col.decks.get(inner.deck_id), "Sheets2Anki::Biology::Cells")

        disconnect("S1", "S2", delete=True)

        names = [deck.name for deck in col.decks.all_names_and_ids()]
        assert names == ["Default", "Sheets2Anki"]
        assert note_type_names(col) == []

    def test_the_default_deck_below_it(self, col, connect, disconnect, add_basic):
        # Regression: Anki deletes the cards of this deck, too, if it is asked to.
        deck = connect("S1", "Biology")
        deck.sync(("1", "q", "a"))
        mine = [add_basic("Default"), add_basic("Default::Mine")]
        col.decks.reparent([1], deck.deck_id)

        disconnect("S1", delete=True)

        assert col.find_notes("") == [note.id for note in mine]
        assert "Sheets2Anki::Biology::Default" in {
            deck.name for deck in col.decks.all_names_and_ids()
        }

    def test_note_types_missing_from_the_settings(self, col, connect, disconnect):
        deck, other = connect("S1", "Biology"), connect("S2", "Physics")
        deck.sync(("1", "q", "a"))
        other.sync(("1", "q", "a"))
        for connected in (deck, other):
            cm.update_deck_info(connected.key, note_types={})

        disconnect("S1", delete=True)

        assert note_type_names(col) == [
            "Sheets2Anki - Physics - [MISSING_STUDENT] - Basic"
        ]

    def test_a_deck_with_a_similar_name(self, col, connect, disconnect):
        connect("S1", "Bio").sync(("1", "q", "a"))
        longer = connect("S2", "Bio - Cells")
        longer.sync(("1", "q", "a"))

        disconnect("S1", delete=True)

        assert len(longer.notes()) == 1
        assert note_type_names(col) == [
            "Sheets2Anki - Bio - Cells - [MISSING_STUDENT] - Basic"
        ]

    def test_notes_moved_to_another_deck(self, col, connect, disconnect):
        deck = connect("S1", "Biology")
        deck.sync(("1", "q", "a"), ("2", "q", "a"))
        moved = deck.notes()["[MISSING_STUDENT]_1"]
        col.set_deck([card.id for card in moved.cards()], col.decks.id("Favorites"))

        disconnect("S1", delete=True)

        assert col.get_note(moved.id)["ID"] == "[MISSING_STUDENT]_1"
        assert len(note_type_names(col)) == 1

    def test_its_own_options_group_goes_too(self, col, connect, disconnect):
        cm.set_deck_options_mode("individual")
        connect("S1", "Biology").sync(("1", "q", "a"))
        deck_manager.syncDecks()
        names = [group["name"] for group in col.decks.all_config()]
        assert "Sheets2Anki - Biology" in names

        disconnect("S1", delete=True)

        names = [group["name"] for group in col.decks.all_config()]
        assert "Sheets2Anki - Biology" not in names

    def test_an_error_with_one_deck(self, connect, disconnect, dialogs, monkeypatch):
        connect("S1", "Biology")
        connect("S2", "Physics")
        original = cm.disconnect_deck

        def fail_once(url):
            if "S1" in url:
                raise cm.MetaStoreError("disk full")
            original(url)

        monkeypatch.setattr(deck_manager, "disconnect_deck", fail_once)

        disconnect("S1", "S2", delete=False)

        assert list(cm.get_remote_decks()) == ["S1"]
        success, failure = dialogs.texts[-2:]
        assert "Sheets2Anki::Physics" in success and "Biology" not in success
        assert "still connected" in failure
        assert "Sheets2Anki::Biology: disk full" in failure

    def test_nothing_is_deleted_on_a_full_disk(
        self, connect, disconnect, dialogs, monkeypatch
    ):
        # Regression: the notes were deleted first. The deck stayed connected.
        deck = connect("S1", "Biology")
        deck.sync(("1", "q", "a"))

        def fail(*_, **__):
            raise OSError("No space left on device")

        monkeypatch.setattr(meta_store, "_write_atomic", fail)
        disconnect("S1", delete=True)

        assert len(deck.notes()) == 1
        assert "still connected" in dialogs.texts[-1]
        assert "No space left on device" in dialogs.texts[-1]

    @pytest.mark.parametrize(
        "step, left", [("remove_decks", 1), ("remove_unused_note_types", 0)]
    )
    def test_an_error_while_the_data_is_deleted(
        self, col, connect, disconnect, dialogs, monkeypatch, step, left
    ):
        deck = connect("S1", "Biology")
        deck.sync(("1", "q", "a"))
        deck.as_in_303(note_types={})
        monkeypatch.setattr(deck_manager.anki_ops, step, lambda *_: 1 / 0)

        disconnect("S1", delete=True)

        assert cm.get_remote_decks() == {}
        assert col.note_count() == left
        assert "Decks Disconnected" not in dialogs.text
        assert "still connected" not in dialogs.text
        assert "Local Data Not Deleted" in dialogs.texts[-1]
        assert "Sheets2Anki::Biology: division by zero" in dialogs.texts[-1]
        # Whatever is left goes on if the spreadsheet is connected again.
        assert len(cm.get_disconnected_decks()["S1#"]["note_types"]) == 1

    def test_the_names_the_decks_have_now(self, col, connect, disconnect, dialogs):
        # Regression: a deck renamed in Anki had its old name until the next sync.
        deck = connect("S1", "Biology")
        col.decks.rename(deck.deck_id, "Renamed")

        disconnect("S1", delete=False)

        _, question, result = dialogs.texts
        assert "Renamed" in question and "Biology" not in question
        assert "• Renamed" in result and "Biology" not in result

    def test_nothing_but_errors(self, connect, disconnect, dialogs, monkeypatch):
        connect("S1", "Biology")
        monkeypatch.setattr(deck_manager, "own_area", lambda *_: 1 / 0)

        disconnect("S1", delete=True)

        assert "Decks Disconnected" not in dialogs.text
        assert "Error Disconnecting Decks" in dialogs.texts[-1]
        assert len(cm.get_remote_decks()) == 1

    @pytest.mark.parametrize("delete", [True, False])
    def test_notice_about_ankiweb(self, col, connect, disconnect, dialogs, delete):
        connect("S1", "Biology").sync(("1", "q", "a"))
        col.db.execute("update col set scm = 0, ls = 1")

        disconnect("S1", delete=delete)

        # Only deleting note types gets in the way of the next AnkiWeb sync.
        assert ("Anki will ask which one to keep" in dialogs.texts[-1]) == delete
