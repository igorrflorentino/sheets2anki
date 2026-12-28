"""The dialogs in which the user chooses one of a few options."""

import json
import threading

import pytest
from anki.httpclient import HttpClient
from aqt.qt import QLabel
from aqt.qt import Qt
from aqt.qt import QTimer
from PyQt6.QtTest import QTest

from src import config_manager as cm
from src.compat import DialogAccepted
from src.ui import ankiweb_sync_config_dialog
from src.ui import deck_options_config_dialog
from src.ui.ankiweb_sync_config_dialog import AnkiWebSyncConfigDialog
from src.ui.ankiweb_sync_config_dialog import show_ankiweb_sync_config
from src.ui.deck_options_config_dialog import DeckOptionsConfigDialog
from src.ui.deck_options_config_dialog import show_deck_options_config_dialog
from src.ui.timer_config_dialog import TimerConfigDialog
from src.ui.timer_config_dialog import show_timer_config_dialog

pytestmark = pytest.mark.integration


@pytest.fixture
def show():
    """Opens a dialog, and closes it after the test."""
    opened = []

    def show_dialog(dialog_class):
        dialog = dialog_class()
        dialog.show()
        opened.append(dialog)
        return dialog

    yield show_dialog
    for dialog in opened:
        dialog.close()


def choose(dialog, key):
    """Clicks on the description of an option, that is, somewhere on its card."""
    description = next(o.description for o in dialog.OPTIONS if o.key == key)
    [label] = [x for x in dialog.findChildren(QLabel) if x.text() == description]
    QTest.mouseClick(label, Qt.MouseButton.LeftButton)


def chosen(dialog):
    return dialog.OPTIONS[dialog.button_group.checkedId()].key


@pytest.mark.parametrize(
    "dialog_class",
    [TimerConfigDialog, DeckOptionsConfigDialog, AnkiWebSyncConfigDialog],
)
class TestAll:
    def test_no_text_is_cut_off(self, col, show, dialog_class):
        # Regression: the second line of the descriptions was missing.
        for label in show(dialog_class).findChildren(QLabel):
            assert label.height() >= label.heightForWidth(label.width()), label.text()

    def test_every_option_can_be_chosen(self, col, show, dialog_class, click):
        for option in dialog_class.OPTIONS:
            dialog = show(dialog_class)
            choose(dialog, option.key)
            assert chosen(dialog) == option.key

            click(dialog, "✓")

            assert dialog.result() == DialogAccepted
            # The next time, the dialog starts with this option.
            assert chosen(show(dialog_class)) == option.key

    def test_cancel_changes_nothing(self, col, show, dialog_class, click):
        dialog = show(dialog_class)
        before = chosen(dialog)
        choose(dialog, next(o.key for o in dialog.OPTIONS if o.key != before))

        click(dialog, "Cancel")

        assert not dialog.isVisible()
        assert chosen(show(dialog_class)) == before

    def test_a_failure_keeps_the_dialog_open(
        self, col, show, dialog_class, click, dialogs, read_only
    ):
        dialog = show(dialog_class)

        click(dialog, "✓")

        assert dialog.isVisible()
        assert len(dialogs.shown) == 1
        assert "Settings Not Saved" in dialogs.text

    def test_an_unknown_setting(self, col, show, dialog_class):
        default = chosen(show(dialog_class))
        cm.update_settings(
            timer_position="?", deck_options_mode="?", ankiweb_sync_mode="?"
        )

        assert chosen(show(dialog_class)) == default


@pytest.mark.parametrize(
    "show_dialog",
    [
        show_timer_config_dialog,
        show_deck_options_config_dialog,
        show_ankiweb_sync_config,
    ],
)
def test_the_result_tells_whether_something_was_saved(col, dialogs, show_dialog):
    assert show_dialog() is False
    dialogs.answer(DialogAccepted)
    assert show_dialog() is True


# =============================================================================
# TIMER
# =============================================================================


def test_the_timer_moves_on_the_cards_at_once(col, connect, mw, show, click, dialogs):
    # Regression: the user was told to synchronize first.
    deck = connect()
    deck.sync(("1", "q", "a"))

    def templates():
        return json.dumps([t["tmpls"] for t in col.models.all()])

    assert "sheets2anki-timer" in templates()
    dialog = show(TimerConfigDialog)
    choose(dialog, "hidden")

    click(dialog, "Apply")

    assert "Timer position changed to: Hidden" in dialogs.text
    assert "ynchroniz" not in dialogs.text
    assert "sheets2anki-timer" not in templates()
    mw.reset.assert_called_once()


# =============================================================================
# DECK OPTIONS
# =============================================================================


class TestDeckOptions:
    def apply(self, show, click, key):
        dialog = show(DeckOptionsConfigDialog)
        choose(dialog, key)
        click(dialog, "Apply")
        return dialog

    def options_of(self, col, name):
        return col.decks.config_dict_for_deck_id(col.decks.by_name(name)["id"])["name"]

    def test_the_decks_follow_at_once(self, col, connect, mw, show, click, dialogs):
        connect("S1", "One")
        connect("S2", "Two")

        self.apply(show, click, "individual")

        assert "Mode changed to: Individual Options" in dialogs.text
        assert "• 2 remote decks: an options group each" in dialogs.text
        assert self.options_of(col, "Sheets2Anki::One") == "Sheets2Anki - One"
        # The deck list shows what is due, which depends on the options.
        mw.reset.assert_called_once()

        self.apply(show, click, "shared")

        assert (
            "• Root deck: 'Sheets2Anki - Root Options'\n"
            "• 2 remote decks: 'Sheets2Anki - Default Options'\n"
            "• 2 unused options groups removed"
        ) in dialogs.texts[-1]

    def test_manual(self, col, connect, show, click, dialogs):
        connect()

        self.apply(show, click, "manual")

        assert "stay as they are now" in dialogs.text
        assert self.options_of(col, "Sheets2Anki::Biology") == "Default"

    @pytest.mark.parametrize(
        "key, text",
        [
            ("shared", "New decks will use the options group 'Sheets2Anki - Default"),
            ("individual", "Each new deck will have its own options group."),
        ],
    )
    def test_without_decks(self, col, show, click, dialogs, key, text):
        self.apply(show, click, key)

        assert text in dialogs.text

    def test_errors_are_shown(self, col, show, click, dialogs, monkeypatch):
        # Regression: they were not mentioned.
        monkeypatch.setattr(
            deck_options_config_dialog,
            "apply_automatic_deck_options_system",
            lambda: {
                "success": False,
                "mode": "shared",
                "root_deck_updated": True,
                "remote_decks_updated": 1,
                "cleaned_groups": 0,
                "errors": ["Biology: locked"],
                "message": "",
            },
        )

        self.apply(show, click, "shared")

        assert "Some decks still have their old options." in dialogs.text
        assert "• 1 remote deck: 'Sheets2Anki" in dialogs.text
        assert "Biology: locked" in dialogs.text

    def test_without_a_collection(self, mw, show, click, dialogs):
        self.apply(show, click, "shared")

        assert "Anki not available" in dialogs.text


# =============================================================================
# ANKIWEB
# =============================================================================


class TestAnkiWeb:
    """Regression: the button "Test Connection" called functions that do not exist."""

    @pytest.fixture
    def server(self, monkeypatch):
        """Replaces AnkiWeb with a function."""

        def replace(check):
            monkeypatch.setattr(
                ankiweb_sync_config_dialog, "check_ankiweb_connection", check
            )

        return replace

    def test_logged_in(self, col, show, click, server, dialogs):
        server(lambda: None)
        dialog = show(AnkiWebSyncConfigDialog)

        click(dialog, "Test Connection")

        assert "AnkiWeb can be reached, and Anki is logged in." in dialogs.text
        assert dialog.test_button.isEnabled()
        assert dialog.test_button.text() == "Test Connection"

    def test_not_logged_in(self, col, mw, show, click, server, dialogs):
        server(lambda: None)
        mw.pm.sync_auth.return_value = None

        click(show(AnkiWebSyncConfigDialog), "Test Connection")

        assert "Anki is not logged in" in dialogs.text

    def test_not_reachable(self, col, show, click, dialogs, monkeypatch):
        def fail(*_, **__):
            raise OSError("no route to host")

        monkeypatch.setattr(HttpClient, "get", fail)
        dialog = show(AnkiWebSyncConfigDialog)

        click(dialog, "Test Connection")

        assert "AnkiWeb could not be reached." in dialogs.text
        assert "no route to host" in dialogs.text
        assert dialog.test_button.isEnabled()

    def test_closing_the_dialog_meanwhile(self, col, show, click, server, dialogs):
        released = threading.Event()
        server(lambda: released.wait(10))
        dialog = show(AnkiWebSyncConfigDialog)
        QTimer.singleShot(50, dialog.reject)

        click(dialog, "Test Connection")

        released.set()
        assert dialogs.shown == []
