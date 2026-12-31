"""Dialogs that list the connected decks: synchronize and disconnect."""

import pytest
from aqt.qt import QApplication
from aqt.qt import QDialog
from aqt.qt import QLabel
from aqt.qt import QPushButton
from aqt.qt import Qt
from aqt.qt import QTextDocument

from src import config_manager as cm
from src.compat import DialogAccepted
from src.ui.disconnect_dialog import DisconnectDialog
from src.ui.disconnect_dialog import show_disconnect_dialog
from src.ui.sync_dialog import SyncDialog
from src.ui.sync_dialog import show_sync_dialog

pytestmark = pytest.mark.integration


def click(dialog, text):
    button = next(b for b in dialog.findChildren(QPushButton) if text in b.text())
    assert button.isEnabled()
    button.click()


def tooltip(widget):
    """Returns the lines of a tooltip, as the user reads them."""
    text = widget.toolTip()
    if not Qt.mightBeRichText(text):
        return text.splitlines()
    document = QTextDocument()
    document.setHtml(text)
    return document.toPlainText().splitlines()


def labels(dialog):
    return [label.text() for label in dialog.findChildren(QLabel)]


@pytest.fixture
def decks(connect):
    return [
        connect(key, name)
        for key, name in (("S1", "Biology"), ("S2", "R&D"), ("S3", "Physics"))
    ]


class TestDeckList:
    def test_shows_every_deck(self, col, decks, add_basic):
        add_basic("Sheets2Anki::Biology::Topic")
        # A search for "R_D" or "Bio*" would count cards of other decks as well.
        add_basic("Sheets2Anki::RxD")

        dialog = SyncDialog()

        boxes = dialog.deck_list.checkboxes
        assert [box.text() for box in boxes.values()] == ["Biology", "R&&D", "Physics"]
        assert tooltip(boxes["S2"]) == [
            "Remote deck: R&D",
            "Local deck: Sheets2Anki::R&D",
            f"URL: {decks[1].url}",
        ]
        assert [text for text in labels(dialog) if "card(s)" in text] == [
            "1 card(s)",
            "0 card(s)",
            "0 card(s)",
        ]

    def test_a_name_with_a_tag_in_it(self, connect):
        # Regression: Qt took all of the tooltip for HTML.
        name = "HTML: <table> &  <b>basics"
        connect("S1", name)

        dialog = SyncDialog()

        assert tooltip(dialog.deck_list.checkboxes["S1"])[:2] == [
            f"Remote deck: {name}",
            f"Local deck: Sheets2Anki::{name}",
        ]

    def test_a_deck_deleted_in_anki(self, col, decks, add_basic):
        # Anki answers with the Default deck when a deck is missing. Its cards have
        # nothing to do with this one.
        add_basic("Default")
        col.decks.remove([decks[0].deck_id])

        sync, disconnect = SyncDialog(), DisconnectDialog()

        assert "⚠️ Will be recreated" in labels(sync)
        assert "🗑️ Local deck deleted" in labels(disconnect)
        [_, local, _] = tooltip(sync.deck_list.checkboxes["S1"])
        assert local == "Local deck: Sheets2Anki::Biology (deleted in Anki)"
        assert "1 card(s)" not in labels(sync)

    @pytest.mark.parametrize("dialog_class", [SyncDialog, DisconnectDialog])
    def test_long_names_can_be_told_apart(self, connect, dialog_class):
        # Regression: they were cut after 40 characters, and looked the same.
        title = "Mathematics & Physics for the entrance exam of the university, "
        for key in ("S1", "S2"):
            connect(key, f"{title * 2}part {key}")
        dialog = dialog_class()
        dialog.show()

        boxes = dialog.deck_list.checkboxes
        for key, box in boxes.items():
            # How much of the name fits in depends on the fonts of the computer.
            start, end = box.text().split("…")
            assert start and title.replace("&", "&&").startswith(start)
            assert end.endswith(f"part {key}")
            assert tooltip(box)[0] == f"Remote deck: {title * 2}part {key}"
        short = boxes["S1"].text()
        copy_button = next(
            b for b in dialog.findChildren(QPushButton) if b.text() == "Copy URL"
        )
        assert copy_button.visibleRegion().boundingRect() == copy_button.rect()

        dialog.resize(dialog.width() + 300, dialog.height())
        assert len(boxes["S1"].text()) > len(short)
        dialog.close()

    def test_the_selection_buttons(self, decks):
        dialog = DisconnectDialog()
        info = dialog.deck_list.info

        assert info.text() == "No deck selected"
        click(dialog, "Select All")
        assert info.text() == "✓ All 3 deck(s) selected"
        dialog.deck_list.checkboxes["S1"].click()
        assert info.text() == "📋 2 of 3 deck(s) selected"
        click(dialog, "Invert")
        assert dialog.deck_list.selected_keys == ["S1"]
        assert dialog.get_selected_urls() == [decks[0].url]
        click(dialog, "Deselect All")
        assert dialog.deck_list.selected_keys == []

    def test_copying_a_link(self, decks):
        dialog = SyncDialog()

        click(dialog, "Copy URL")

        assert QApplication.clipboard().text() == decks[0].url

    @pytest.mark.parametrize("dialog_class", [SyncDialog, DisconnectDialog])
    def test_no_decks(self, col, dialog_class):
        dialog = dialog_class()

        assert "No remote deck configured." in labels(dialog)
        assert dialog.deck_list.info.text() == "No deck selected"


class TestSyncDialog:
    def test_the_selection_is_remembered(self, decks, dialogs):
        def choose(dialog):
            assert dialog.deck_list.selected_keys == ["S1", "S2", "S3"]
            dialog.deck_list.checkboxes["S2"].click()
            click(dialog, "Synchronize Selected")
            return dialog.result()

        dialogs.answer(choose)

        assert show_sync_dialog() == (True, [decks[0].url, decks[2].url])
        assert SyncDialog().deck_list.selected_keys == ["S1", "S3"]

    def test_cancelling_changes_nothing(self, decks, dialogs):
        def cancel(dialog):
            click(dialog, "Deselect All")
            click(dialog, "Cancel")
            return dialog.result()

        dialogs.answer(cancel)

        assert show_sync_dialog() == (False, [])
        assert len(SyncDialog().deck_list.selected_keys) == 3

    def test_nothing_selected(self, decks):
        dialog = SyncDialog()

        click(dialog, "Deselect All")
        assert not dialog.sync_button.isEnabled()
        click(dialog, "Select All")
        assert dialog.sync_button.isEnabled()

    def test_settings_that_cannot_be_saved(self, decks, dialogs, monkeypatch):
        dialog = SyncDialog()

        def fail(_):
            raise cm.MetaStoreError("disk full")

        monkeypatch.setattr(cm, "save_meta", fail)
        dialog.accept()

        assert dialog.result() != DialogAccepted
        assert "Settings Not Saved" in dialogs.text and "disk full" in dialogs.text


class TestDisconnectDialog:
    def test_local_data_is_kept_by_default(self, decks, dialogs):
        def choose(dialog):
            assert not dialog.disconnect_button.isEnabled()
            dialog.deck_list.checkboxes["S2"].click()
            click(dialog, "Disconnect Selected")
            return dialog.result()

        dialogs.answer(choose, True)

        assert show_disconnect_dialog() == (True, [decks[1].url], False)
        assert (
            "Disconnect deck 'Sheets2Anki::R&D' from the spreadsheet?" in dialogs.text
        )
        assert "The local data remains in Anki" in dialogs.text

    def test_deleting_local_data(self, decks, dialogs):
        def choose(dialog):
            click(dialog, "Select All")
            dialog.delete_local_data_checkbox.click()
            click(dialog, "Disconnect Selected")
            return dialog.result()

        dialogs.answer(choose, True)

        assert show_disconnect_dialog() == (True, [d.url for d in decks], True)
        assert "Disconnect 3 decks and DELETE all local data?" in dialogs.text
        for deck in decks:
            assert f"• {deck.info['local_deck_name']}" in dialogs.text
        assert "CANNOT be undone" in dialogs.text
        assert "AnkiWeb" not in dialogs.text

    @pytest.mark.parametrize("delete", [True, False])
    def test_it_can_affect_ankiweb(self, col, decks, dialogs, delete):
        col.db.execute("update col set scm = 0, ls = 1")
        dialog = DisconnectDialog()
        dialog.deck_list.select(["S1"])
        dialog.delete_local_data_checkbox.setChecked(delete)

        click(dialog, "Disconnect Selected")

        assert ("with AnkiWeb first, then this computer" in dialogs.text) == delete

    def test_declining_the_question_goes_back(self, decks, dialogs):
        dialog = DisconnectDialog()
        dialog.show()
        dialog.deck_list.select(["S1"])

        click(dialog, "Disconnect Selected")

        assert "Confirm Disconnection" in dialogs.text
        assert dialog.isVisible()
        dialog.close()

    def test_cancelling(self, decks, dialogs):
        dialogs.answer(lambda dialog: click(dialog, "Cancel") or dialog.result())

        assert show_disconnect_dialog() == (False, [], False)

    def test_enter_does_not_disconnect(self, decks):
        dialog = DisconnectDialog()

        assert dialog.cancel_button.isDefault()
        assert isinstance(dialog, QDialog)
