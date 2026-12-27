"""Dialog that checks the link of a spreadsheet and connects it."""

import threading

import pytest
from aqt.qt import QApplication
from aqt.qt import QLabel
from aqt.qt import QTimer

from src import config_manager as cm
from src.compat import DialogAccepted
from src.ui import add_deck_dialog
from src.ui.add_deck_dialog import AddDeckDialog
from src.ui.add_deck_dialog import show_add_deck_dialog

pytestmark = pytest.mark.integration

HEADERS = ["ID", "QUESTION", "ANSWER", "SYNC", "STUDENTS"]
ROWS = [
    ["1", "q1", "a", "true", "Ana, Bia"],
    ["2", "q2", "a", "true", ""],
    ["", "no id", "a", "true", ""],
]


@pytest.fixture
def dialog(col):
    dialog = AddDeckDialog()
    dialog.show()
    yield dialog
    dialog.close()


def enter(dialog, url):
    """Types a link and skips the pause before it is checked."""
    dialog.url_edit.setText(url)
    if dialog.validation_timer.isActive():
        dialog.validation_timer.stop()
        dialog.validation_timer.timeout.emit()


def cards(dialog):
    """Returns the statistics as ``{label: value}``."""
    QApplication.sendPostedEvents(None, 0)
    shown = {}
    for number in range(dialog.stats_layout.count()):
        widget = dialog.stats_layout.itemAt(number).widget()
        if widget:
            value, label = [part.text() for part in widget.findChildren(QLabel)]
            shown[label] = value.split()[-1]
    return shown


class TestLink:
    @pytest.mark.parametrize(
        "url, message",
        [
            ("", "Waiting for URL..."),
            ("docs.google.com/spreadsheets/d/x", "must start with http"),
            ("https://example.com/spreadsheets/d/x/edit", "valid Google Sheets URL"),
            ("https://docs.google.com/document/d/x/edit", "valid Google Sheets URL"),
            ("https://docs.google.com/spreadsheets/d/e/2PACX/pub", "published copy"),
        ],
    )
    def test_a_link_that_cannot_work(self, dialog, web, url, message):
        dialog.url_edit.setText("x")
        enter(dialog, f"  {url} ")

        assert message in dialog.status_label.text()
        assert not dialog.validation_timer.isActive()
        assert not dialog.add_button.isEnabled()
        assert web.requests == []

    def test_a_connected_spreadsheet(self, dialog, connect, web):
        deck = connect("S1", "Biology")

        enter(dialog, deck.url.replace("?usp=sharing", "#gid=5"))

        text = dialog.status_label.text()
        assert text == "Already registered as: Sheets2Anki::Biology"
        assert web.requests == []

    def test_waits_until_the_user_stops_typing(self, dialog, web):
        dialog.url_edit.setText(web.url("S1"))

        assert dialog.validation_timer.isActive()
        assert "Validating" in dialog.status_label.text()
        assert web.requests == []
        dialog.reject()
        assert not dialog.validation_timer.isActive()


class TestPreview:
    def test_what_is_in_the_spreadsheet(self, dialog, web):
        enter(dialog, web.sheet("S1", [HEADERS, *ROWS], title="Biology"))

        assert "validated" in dialog.status_label.text()
        assert dialog.add_button.isEnabled()
        assert dialog.step2_group.isVisible()
        assert not dialog.progress_bar.isVisible()
        assert cards(dialog) == {
            "Questions": "2",
            "Students": "2",
            "Anki Notes": "3",
            "Invalid Rows": "1",
            "Ghost Rows": "0",
        }
        assert dialog.name_label.text() == "Deck will be created as:"
        assert dialog.name_preview.text() == "Sheets2Anki::Biology"
        assert not dialog.conflict_warning.isVisible()

    def test_another_link_starts_over(self, dialog, web):
        enter(dialog, web.sheet("S1", [HEADERS, *ROWS], title="Biology"))

        dialog.url_edit.setText(web.sheet("S2", [HEADERS, ROWS[0]], title="Physics"))

        assert not dialog.add_button.isEnabled()
        assert not dialog.step2_group.isVisible()
        enter(dialog, web.url("S1"))
        enter(dialog, web.url("S2"))
        assert dialog.name_preview.text() == "Sheets2Anki::Physics"
        assert cards(dialog)["Questions"] == "1"

    def test_a_title_another_deck_has(self, dialog, connect, web):
        connect("S1", "Biology")

        enter(dialog, web.sheet("S2", [HEADERS, *ROWS], title="biology"))

        assert dialog.name_preview.text() == "Sheets2Anki::biology #conflict1"
        assert dialog.conflict_warning.isVisible()
        assert "'biology #conflict1'" in dialog.conflict_warning.text()

    def test_a_name_the_users_own_deck_has(self, dialog, web, add_basic):
        add_basic("Sheets2Anki::Biology")

        enter(dialog, web.sheet("S1", [HEADERS, *ROWS], title="Biology"))

        assert dialog.name_preview.text() == "Sheets2Anki::Biology_2"

    def test_a_spreadsheet_without_a_title(self, dialog, web):
        enter(dialog, web.sheet("ABCDEFGHIJK", [HEADERS, *ROWS]))

        assert dialog.name_preview.text() == "Sheets2Anki::Spreadsheet ABCDEFGH"

    def test_a_spreadsheet_that_was_disconnected(self, col, dialog, connect):
        deck = connect("S1", "Biology")
        col.decks.rename(col.decks.get(deck.deck_id), "My biology")
        cm.disconnect_deck(deck.url)
        deck._web.sheet("S1", [HEADERS, *ROWS], title="Biology")

        enter(dialog, deck.url)

        assert dialog.name_label.text() == "Continues with your existing deck:"
        assert dialog.name_preview.text() == "My biology"


class TestErrors:
    def test_a_private_spreadsheet(self, dialog, web):
        web.respond(web.response("<html>Sign in</html>", "text/html"))

        # The address bar always has the tab.
        enter(dialog, web.url("S1").replace("?usp=sharing", "?gid=0#gid=0"))

        text = dialog.status_label.text()
        assert text.startswith("Error: ") and "Anyone with the link" in text
        assert "one tab" not in text
        assert not dialog.add_button.isEnabled()
        assert not dialog.progress_bar.isVisible()

    def test_a_link_to_the_wrong_tab(self, dialog, web):
        url = web.sheet("S1", [["Name", "Grade"], ["Ana", "10"]])

        enter(dialog, url.replace("?usp=sharing", "?gid=77#gid=77"))

        assert "gid=77" in web.requests[0].full_url
        assert "The link points to one tab" in dialog.status_label.text()

    def test_the_link_changes_during_the_download(self, dialog, web, monkeypatch):
        released = threading.Event()
        monkeypatch.setattr(add_deck_dialog, "_download", lambda *_: released.wait(10))
        QTimer.singleShot(0, lambda: dialog.url_edit.setText("https://other"))

        enter(dialog, web.url("S1"))
        released.set()

        assert "valid Google Sheets URL" in dialog.status_label.text()
        assert not dialog.step2_group.isVisible()
        assert not dialog.progress_bar.isVisible()

    def test_the_dialog_is_closed_during_the_download(self, dialog, web, monkeypatch):
        released = threading.Event()
        monkeypatch.setattr(add_deck_dialog, "_download", lambda *_: released.wait(10))
        QTimer.singleShot(0, dialog.reject)

        enter(dialog, web.url("S1"))
        released.set()

        assert not dialog.isVisible()
        assert not dialog.add_button.isEnabled()


class TestAdding:
    def test_add(self, col, web, dialogs):
        url = web.sheet("S1", [HEADERS, *ROWS], title="Biology")

        def add(dialog):
            dialog.show()
            enter(dialog, url)
            dialog.add_button.click()
            return dialog.result()

        dialogs.answer(add)

        assert show_add_deck_dialog() == (
            True,
            {"url": url, "name": "Sheets2Anki::Biology"},
        )
        info = cm.get_deck_info(url)
        assert info["remote_deck_name"] == "Biology"
        assert info["sheet_gid"] is None
        assert info["last_sync"] is None
        assert col.decks.name(info["local_deck_id"]) == "Sheets2Anki::Biology"

    def test_the_tab_in_the_link_is_remembered(self, dialog, web):
        url = web.sheet("S1", [HEADERS, *ROWS]).replace("?usp=sharing", "#gid=77")

        enter(dialog, url)
        dialog.add_button.click()

        assert dialog.result() == DialogAccepted
        assert cm.get_deck_info(url)["sheet_gid"] == "77"

    def test_the_users_own_deck_is_not_taken_over(self, col, dialog, web, add_basic):
        mine = add_basic("Sheets2Anki::Biology")

        enter(dialog, web.sheet("S1", [HEADERS, *ROWS], title="Biology"))
        dialog.add_button.click()

        info = cm.get_deck_info(web.url("S1"))
        assert info["local_deck_name"] == "Sheets2Anki::Biology_2"
        assert info["local_deck_id"] != mine.cards()[0].did

    def test_cancelling(self, col, dialogs):
        assert show_add_deck_dialog() == (False, None)
        assert cm.get_remote_decks() == {}

    def test_an_error(self, dialog, web, dialogs, monkeypatch):
        enter(dialog, web.sheet("S1", [HEADERS, *ROWS]))

        def fail(_):
            raise cm.MetaStoreError("disk full")

        monkeypatch.setattr(cm, "save_meta", fail)
        dialog.add_button.click()

        assert "Error Adding Deck" in dialogs.text and "disk full" in dialogs.text
        assert dialog.isVisible()
        monkeypatch.undo()
