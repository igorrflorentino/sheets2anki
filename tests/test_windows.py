"""What holds for every window of the add-on.

It shows what it is for, and its buttons do what they say. Nothing changes a setting
unless the user wants it: neither opening the window and saving it, nor the mouse wheel.
"""

import ast
import copy
import importlib
import sys
from pathlib import Path

import pytest
from aqt.qt import QAbstractButton
from aqt.qt import QAbstractSlider
from aqt.qt import QAbstractSpinBox
from aqt.qt import QApplication
from aqt.qt import QColor
from aqt.qt import QComboBox
from aqt.qt import QLabel
from aqt.qt import QPoint
from aqt.qt import QPointF
from aqt.qt import QProgressBar
from aqt.qt import QPushButton
from aqt.qt import QScrollArea
from aqt.qt import QScrollBar
from aqt.qt import Qt
from aqt.qt import QTextDocumentFragment
from aqt.qt import QTextEdit
from aqt.qt import QWheelEvent
from aqt.qt import QWidget
from aqt.theme import theme_manager

from src import config_manager as cm
from src.background import OperationCancelled
from src.compat import DialogAccepted
from src.styled_messages import StyledMessageBox
from src.sync_stats import SyncReport
from src.theme import get_colors
from src.ui.sync_progress_dialog import SyncProgressDialog
from src.ui.sync_summary_dialog import SyncSummaryDialog
from tests.test_keyboard import MAIN_BUTTONS
from tests.test_ui_instantiate_smoke import DIALOGS

pytestmark = pytest.mark.integration

SRC = Path(__file__).parent.parent / "src"
ALL_DIALOGS = pytest.mark.parametrize(
    "module, name", DIALOGS, ids=[d[1] for d in DIALOGS]
)


def make(module, name):
    """Creates a window, by the names of its module and its class."""
    return getattr(importlib.import_module(f"src.ui.{module}"), name)()


@pytest.fixture
def show(connect):
    """Shows a window until the end of the test: ``show(window)``."""
    windows = []

    def show_window(window):
        window.show()
        QApplication.processEvents()
        windows.append(window)
        return window

    yield show_window
    for window in windows:
        window.hide()


@pytest.fixture
def decks(connect):
    """Two connected decks. The first one has a card."""
    connect("S1", "Biology").sync(["1", "q", "a"])
    connect("S2", "Physics")


# =============================================================================
# WHAT A WINDOW SHOWS
# =============================================================================

# Its headline, what is below, and the other texts nobody should miss
TEXTS = {
    "AddDeckDialog": ("Add Remote Deck", "Connect a Google Sheets", "Step 1"),
    "AIAssistanceConfigDialog": (
        "AI Assistance Configuration",
        "Configure settings for",
        "Security warning",
        "AI Service",
        "Language",
        "API Key",
        "Model",
        "Custom Prompts",
    ),
    "AnkiWebSyncConfigDialog": (
        "AnkiWeb Synchronization",
        "Configure automatic",
        "Disabled",
        "Sync with AnkiWeb",
    ),
    "BackupDialog": (
        "Backup & Restore",
        "Protect your data",
        "Keep maximum backup files",
        "No files found",
    ),
    "DebugModeDialog": (
        "Debug Mode Configuration",
        "Toggle debug",
        "Debug mode is INACTIVE",
        "Log file",
    ),
    "DeckOptionsConfigDialog": (
        "Deck Options Management",
        "Choose how",
        "Shared Options",
        "Recommended",
        "Individual Options",
        "Manual Configuration",
    ),
    "DisconnectDialog": (
        "Disconnect Remote Decks",
        "Select which",
        "Local decks remain",
        "Biology",
        "1 card(s)",
        "Physics",
        "No deck selected",
    ),
    "GlobalStudentConfigDialog": ("Global Student Configuration", "Select which"),
    "ImageProcessorConfigDialog": (
        "Automatic Image Processing",
        "Before each",
        "ImgBB API Key",
        "Web App URL",
    ),
    "SyncDialog": (
        "Synchronize Decks",
        "Select which",
        "Biology",
        "1 card(s)",
        "Physics",
        "deck(s) selected",
    ),
    "TimerConfigDialog": (
        "Timer Position",
        "Choose where",
        "Top Middle",
        "Between Sections",
        "Hidden",
    ),
}


def readable(window):
    """Returns the texts that can be seen in a window, without their markup."""
    texts = []
    for widget in window.findChildren(QWidget):
        if not widget.isVisibleTo(window):
            continue
        if isinstance(widget, QLabel | QAbstractButton):
            texts.append(widget.text())
        elif isinstance(widget, QTextEdit):
            texts.append(widget.toPlainText())
        elif title := getattr(widget, "title", None):  # of a group
            texts.append(title())
    return "\n".join(
        QTextDocumentFragment.fromHtml(t).toPlainText() if Qt.mightBeRichText(t) else t
        for t in texts
    )


@ALL_DIALOGS
def test_no_text_is_missing(module, name, decks, show):
    shown = readable(show(make(module, name)))

    assert [text for text in TEXTS[name] if text not in shown] == []


def test_no_text_of_a_message_is_missing(show):
    shown = readable(show(StyledMessageBox(None, "Title", "Text", "info", "Details")))

    assert [text for text in ("Title", "Text", "Details") if text not in shown] == []


def test_no_text_of_the_summary_is_missing(show):
    shown = readable(show(SyncSummaryDialog(SyncReport())))

    texts = ("Synchronization Completed", "Created", "Updated", "Deleted", "Errors")
    assert [text for text in texts if text not in shown] == []


def test_a_running_synchronization_has_a_progress_bar(show):
    window = show(SyncProgressDialog(3))

    assert [bar.isVisible() for bar in window.findChildren(QProgressBar)] == [True]


@ALL_DIALOGS
def test_every_widget_is_in_the_window(module, name, decks, show):
    window = show(make(module, name))

    widgets = {k: v for k, v in vars(window).items() if isinstance(v, QWidget)}
    assert [k for k, v in widgets.items() if v.window() is not window] == []


@pytest.mark.parametrize("is_dark", [False, True])
def test_the_colors_follow_anki(monkeypatch, is_dark):
    monkeypatch.setattr(theme_manager, "night_mode", is_dark)
    colors = get_colors()

    assert (QColor(colors["bg"]).lightness() < 128) is is_dark
    assert (QColor(colors["text"]).lightness() > 128) is is_dark


# =============================================================================
# SETTINGS
# =============================================================================

SETTINGS_DIALOGS = [
    (module, name)
    for module, name in DIALOGS
    if name
    not in ("AddDeckDialog", "DebugModeDialog", "DisconnectDialog", "SyncDialog")
]
# Every setting with another value than the default
UNUSUAL = {
    "debug": True,
    "accumulate_logs": False,
    "max_sync_retries": 5,
    "sync_timeout_seconds": 20,
    "deck_options_mode": "individual",
    "ankiweb_sync_mode": "sync",
    "timer_position": "hidden",
    "auto_backup_enabled": False,
    "auto_backup_directory": "(set by the test)",
    "auto_backup_max_files": 7,
    "auto_backup_type": "complete",
    "ai_assistance_enabled": True,
    "ai_assistance_service": "claude",
    "ai_assistance_model": "claude-of-the-future",
    "ai_assistance_api_keys": {"claude": "CLAUDE-KEY", "openai": "OPENAI-KEY"},
    "ai_help_prompt": "my help",
    "ai_ask_prompt": "my question",
    "ai_checker_prompt": "  my checker\n\n",
    "ai_assistance_mobile_enabled": True,
    "ai_assistance_language": "pt_br",
    "image_processor_enabled": True,
    "image_processor_imgbb_key": "IMGBB-KEY",
    "image_processor_webapp_url": "https://script.google.com/macros/s/abc/exec",
}


def test_every_setting_has_an_unusual_value():
    defaults = cm.DEFAULT_CONFIG["config"]

    assert UNUSUAL.keys() == defaults.keys()
    assert [k for k, default in defaults.items() if UNUSUAL[k] == default] == []


@pytest.mark.parametrize("values", [cm.DEFAULT_CONFIG["config"], UNUSUAL])
@pytest.mark.parametrize("module, name", SETTINGS_DIALOGS)
def test_saving_without_a_change(
    module, name, values, col, tmp_path, decks, show, click, dialogs
):
    """Every setting is shown as it is stored, and stored as it is shown."""
    is_unusual = values is UNUSUAL
    cm.update_settings(**copy.deepcopy(values))
    if is_unusual:
        cm.update_settings(auto_backup_directory=str(tmp_path))
    cm.save_global_student_config(
        ["Ana"], ["Ana", "ana", "Bia"], is_unusual, not is_unusual
    )
    before = cm.get_meta()

    window = show(make(module, name))
    click(window, MAIN_BUTTONS[name])

    after = cm.get_meta()
    assert window.result() == DialogAccepted
    assert after["config"] == before["config"]
    for meta in (before, after):
        meta["students"]["available_students"].sort()  # Their order has no meaning.
    assert after["students"] == before["students"]
    assert after["decks"].keys() == before["decks"].keys()


@ALL_DIALOGS
def test_leaving_a_window_changes_nothing(module, name, decks, show):
    window = show(make(module, name))
    before = cm.get_meta()
    [button] = [
        button
        for button in window.findChildren(QPushButton)
        if button.text() in ("Cancel", "Close")
    ]

    button.click()

    assert not window.isVisible()
    assert cm.get_meta() == before


@ALL_DIALOGS
def test_settings_that_became_unreadable(
    module, name, decks, show, dialogs, damage_settings, monkeypatch
):
    # Regression: Anki showed its window for errors in the program.
    errors = []
    monkeypatch.setattr(sys, "excepthook", lambda *error: errors.append(error[1]))
    count = len(show(make(module, name)).findChildren(QPushButton))
    windows = [show(make(module, name)) for _ in range(count)]
    damage_settings()

    for number, window in enumerate(windows):
        window.findChildren(QPushButton)[number].click()

    assert errors == []


# =============================================================================
# THE MOUSE WHEEL
# =============================================================================


def turn_wheel(window, position):
    """
    Turns the mouse wheel by one step.

    Qt sends the event of a real wheel to what is below the pointer, and as long as it is
    not accepted, to what is around it.
    """
    target = window.childAt(position)
    while target is not None:
        event = QWheelEvent(
            QPointF(target.mapFrom(window, position)),
            QPointF(window.mapToGlobal(position)),
            QPoint(),
            QPoint(0, -120),
            Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.NoModifier,
            Qt.ScrollPhase.NoScrollPhase,
            False,
        )
        QApplication.sendEvent(target, event)
        if event.isAccepted() or target.isWindow():
            return
        target = target.parentWidget()


@ALL_DIALOGS
def test_scrolling_changes_no_value(module, name, decks, show):
    # Regression: this turned 50 backups into 47, for example.
    window = show(make(module, name))
    for button in window.findChildren(QAbstractButton):
        if button.isCheckable() and "nable" in button.text():
            button.setChecked(True)  # Then, all the fields can be used.
    fields = [
        field
        for kind in (QComboBox, QAbstractSpinBox, QAbstractSlider)
        for field in window.findChildren(kind)
        if not isinstance(field, QScrollBar)
    ]
    for field in fields:
        if isinstance(field, QComboBox):
            field.addItems(["one", "two", "three"])
            field.setCurrentIndex(0)

    for field in fields:
        [area] = [a for a in window.findChildren(QScrollArea) if a.isAncestorOf(field)]
        area.ensureWidgetVisible(field)
        QApplication.processEvents()
        position = field.mapTo(window, field.rect().center())
        assert field.isAncestorOf(window.childAt(position)) or (
            window.childAt(position) is field
        )
        before = field.currentIndex() if isinstance(field, QComboBox) else field.text()
        field.setFocus()
        turn_wheel(window, position)
        after = field.currentIndex() if isinstance(field, QComboBox) else field.text()
        assert after == before


# =============================================================================
# BUTTONS
# =============================================================================


def test_enter_never_deletes_anything():
    """
    Every question whose "Yes" deletes or replaces something has to say so.

    Then, Enter means "No" (see ``test_styled_messages``).
    """
    risky, careless = 0, []
    words = ("delete", "clear", "restore", "remove", "anyway", "disconnect")
    for path in sorted(SRC.rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Call) and ast.unparse(node.func).endswith(
                "StyledMessageBox.question"
            ):
                options = {k.arg: ast.unparse(k.value) for k in node.keywords}
                if any(word in options.get("yes_text", "").lower() for word in words):
                    risky += 1
                    if options.get("destructive", "False") == "False":
                        careless.append(f"{path.name}:{node.lineno}")

    assert risky >= 8
    assert careless == []


# Buttons that wait for a reply: class of the window, text, and the module that waits
REQUESTS = [
    ("AIAssistanceConfigDialog", "Fetch Models", "ui.ai_assistance_config_dialog"),
    ("AnkiWebSyncConfigDialog", "Test Connection", "ui.ankiweb_sync_config_dialog"),
    ("GlobalStudentConfigDialog", "Auto-Discover Students", "student_manager"),
    (
        "ImageProcessorConfigDialog",
        "Test Configuration",
        "ui.image_processor_config_dialog",
    ),
]


@pytest.mark.parametrize("name, text, place", REQUESTS)
def test_a_second_click_while_waiting(name, text, place, monkeypatch, decks, show):
    cm.update_settings(**UNUSUAL)
    [module] = [module for module, other in DIALOGS if other == name]
    window = show(make(module, name))
    [button] = [b for b in window.findChildren(QPushButton) if b.text() == text]
    was_enabled = []

    def wait(*_, **__):
        was_enabled.append(button.isEnabled())
        button.click()
        raise OperationCancelled

    monkeypatch.setattr(importlib.import_module(f"src.{place}"), "run_off_thread", wait)
    button.click()

    assert was_enabled == [False]
    assert button.isEnabled()
    assert button.text() == text
