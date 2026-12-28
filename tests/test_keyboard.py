"""The keyboard in the dialogs."""

import importlib

import pytest
from aqt.qt import QApplication
from aqt.qt import QPushButton
from aqt.qt import QScrollArea
from aqt.qt import Qt
from PyQt6.QtTest import QTest

from src.sync_stats import SyncReport
from src.ui.sync_dialog import SyncDialog
from src.ui.sync_summary_dialog import SyncSummaryDialog
from tests.test_ui_instantiate_smoke import DIALOGS

pytestmark = pytest.mark.integration

# What Enter presses while no button has the focus. Nothing may be lost by it.
MAIN_BUTTONS = {
    "AddDeckDialog": "✓ Add Deck",
    "AIAssistanceConfigDialog": "✓ Save",
    "AnkiWebSyncConfigDialog": "✓ Save",
    "BackupDialog": "✓ Save",
    "DebugModeDialog": "Close",
    "DeckOptionsConfigDialog": "✓ Apply",
    "DisconnectDialog": "Cancel",
    "GlobalStudentConfigDialog": "✓ Save",
    "ImageProcessorConfigDialog": "✓ Save",
    "SyncDialog": "Synchronize Selected",
    "TimerConfigDialog": "✓ Apply",
}


@pytest.fixture
def show():
    """Shows a window until the end of the test: ``show(window)``."""
    windows = []

    def show_window(window):
        window.show()
        QApplication.setActiveWindow(window)
        QApplication.processEvents()
        windows.append(window)
        return window

    yield show_window
    for window in windows:
        window.hide()


def move_focus(widget):
    """Moves the focus as the Tab key does."""
    widget.setFocus(Qt.FocusReason.TabFocusReason)
    assert widget.window().focusWidget() is widget


def press_enter(window):
    QTest.keyClick(window.focusWidget(), Qt.Key.Key_Return)


@pytest.mark.parametrize("module, name", DIALOGS)
def test_what_enter_presses(module, name, show, connect):
    connect()
    dialog = show(getattr(importlib.import_module(f"src.ui.{module}"), name)())
    first = dialog.focusWidget()
    buttons = dialog.findChildren(QPushButton)

    def pressed():
        return [button.text() for button in buttons if button.isDefault()]

    # Regression: in some dialogs it was the first button, whatever that does.
    assert not isinstance(first, QPushButton)
    assert pressed() == [MAIN_BUTTONS[name]]
    others = [b for b in buttons if b.isEnabled() and b.text() != MAIN_BUTTONS[name]]
    for button in others:
        move_focus(button)
        # Regression: it was the main one.
        assert button.isDefault(), button.text()
        move_focus(first)
        assert pressed() == [MAIN_BUTTONS[name]]


def test_enter_on_a_button_of_the_deck_list(show, connect):
    # Regression: this started the synchronization.
    connect("S1", "Biology")
    connect("S2", "Physics")
    dialog = show(SyncDialog())
    dialog.deck_list.select({"S1"})
    invert = next(b for b in dialog.findChildren(QPushButton) if "Invert" in b.text())

    move_focus(invert)
    press_enter(dialog)

    assert dialog.isVisible()
    assert dialog.deck_list.selected_keys == ["S2"]

    move_focus(dialog.deck_list.findChild(QScrollArea))
    press_enter(dialog)

    assert not dialog.isVisible() and dialog.result()


def test_enter_closes_the_summary(show):
    dialog = show(SyncSummaryDialog(SyncReport()))
    details = dialog.view_group.buttons()[1]

    move_focus(details)
    press_enter(dialog)

    assert dialog.isVisible() and details.isChecked()

    other = show(SyncSummaryDialog(SyncReport()))
    press_enter(other)

    assert not other.isVisible()
