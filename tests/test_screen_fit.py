"""Windows fit on the screen, with all of their texts and buttons.

A laptop with an enlarged display often has less than 550 pixels for the height of a
window. Regression: the buttons of large windows were below the edge of such a screen, and
the ends of long messages were cut off.
"""

import importlib
from itertools import pairwise
from unittest.mock import Mock

import pytest
from aqt.qt import QAbstractScrollArea
from aqt.qt import QApplication
from aqt.qt import QDialog
from aqt.qt import QHBoxLayout
from aqt.qt import QLabel
from aqt.qt import QPushButton
from aqt.qt import QRect
from aqt.qt import QScreen
from aqt.qt import QScrollArea
from aqt.qt import Qt
from aqt.qt import QTextEdit
from aqt.qt import QTimer
from aqt.qt import QVBoxLayout
from aqt.qt import QWidget

from src.screen_fit import ShrinkableArea
from src.screen_fit import breakable
from src.screen_fit import fill_dialog
from src.screen_fit import move_into_screen
from src.screen_fit import resize_to_contents
from src.screen_fit import resize_within_screen
from src.styled_messages import StyledMessageBox
from src.sync_stats import SyncReport
from src.ui.sync_progress_dialog import SyncProgressDialog
from src.ui.sync_summary_dialog import SyncSummaryDialog
from tests.conftest import wait_until
from tests.test_add_deck_dialog import HEADERS
from tests.test_add_deck_dialog import ROWS
from tests.test_add_deck_dialog import enter
from tests.test_ui_instantiate_smoke import DIALOGS

pytestmark = pytest.mark.integration

TITLE_BAR = 30
SENTENCE = (
    "The spreadsheet could not be read, for a reason that takes long to explain. "
)
PATH = (
    r"C:\Users\Somebody\AppData\Roaming\Anki2\addons21\sheets2anki\user_files\backups"
)


def _dialog(module, name):
    return lambda: getattr(importlib.import_module(f"src.ui.{module}"), name)()


def _message(text, details="", **options):
    return lambda: StyledMessageBox(None, "Title", text, "info", details, **options)


WINDOWS = {
    **{name: _dialog(module, name) for module, name in DIALOGS},
    "SyncProgressDialog": lambda: SyncProgressDialog(10),
    "SyncSummaryDialog": lambda: SyncSummaryDialog(
        SyncReport(notices=[SENTENCE, SENTENCE * 3])
    ),
    "one line": _message("Text"),
    "long text": _message(SENTENCE * 8),
    "several paragraphs": _message("\n\n".join([SENTENCE] * 5), SENTENCE * 3),
    "question": _message(SENTENCE * 3, SENTENCE, yes_text="DELETE", no_text="CANCEL"),
    "path": _message(f"The directory does not exist:\n{PATH}"),
}
ALL_WINDOWS = pytest.mark.parametrize("make", WINDOWS.values(), ids=WINDOWS)
# Their contents are longer than any screen.
ALWAYS_SCROLL = {
    "AIAssistanceConfigDialog",
    "BackupDialog",
    "ImageProcessorConfigDialog",
}


@pytest.fixture
def screen(monkeypatch):
    """Changes the space there is for windows: ``screen(1280, 535)``."""

    def change(width, height):
        area = QRect(0, 0, width, height)
        monkeypatch.setattr(QScreen, "availableGeometry", lambda _: area)

    change(1920, 1040)
    return change


def settle(window):
    """Waits until a window has the right size. "Add Remote Deck" takes a moment."""
    QApplication.processEvents()
    timers = [timer for timer in window.findChildren(QTimer) if timer.isSingleShot()]
    wait_until(lambda: not any(timer.isActive() for timer in timers))


@pytest.fixture
def show(connect):
    """Creates a window and shows it: ``show(make)``."""
    connect("S1", "Biology").sync(["1", "q", "a"])
    connect("S2", "Physics")
    windows = []

    def show_window(make):
        window = make()
        window.show()
        windows.append(window)
        settle(window)
        return window

    yield show_window
    for window in windows:
        window.hide()


def is_whole(widget):
    """Checks that no edge of a widget is outside the window or behind another one."""
    return widget.visibleRegion().boundingRect() == widget.rect()


def main_buttons(window):
    """Returns the buttons that must always be visible."""
    areas = window.findChildren(QScrollArea)
    return [
        button
        for button in window.findChildren(QPushButton)
        if button.isVisible() and not any(area.isAncestorOf(button) for area in areas)
    ]


def scroll_range(window):
    """Returns how far everything in a window can be moved, sideways and down."""
    [area] = window.findChildren(ShrinkableArea)
    bars = area.horizontalScrollBar(), area.verticalScrollBar()
    return tuple(bar.maximum() for bar in bars)


@ALL_WINDOWS
def test_everything_is_visible(make, show, screen):
    window = show(make)

    buttons = sorted((b.geometry() for b in main_buttons(window)), key=QRect.x)
    for left, right in pairwise(buttons):
        assert right.x() - left.right() > 5
    if type(window).__name__ in ALWAYS_SCROLL:
        return
    if window.findChildren(ShrinkableArea):
        assert scroll_range(window) == (0, 0)
    for label in window.findChildren(QLabel):
        if not label.isVisible():
            continue
        assert is_whole(label), label.text()
        needed = label.heightForWidth(label.width()) if label.wordWrap() else 0
        assert label.height() >= max(needed, label.minimumSizeHint().height())
        assert label.width() >= label.minimumSizeHint().width()


@ALL_WINDOWS
@pytest.mark.parametrize("size", [(1280, 640), (1093, 535), (1366, 697)])
def test_on_a_small_screen(make, show, screen, size):
    width, height = size
    screen(width, height)

    window = show(make)

    assert window.width() <= width
    assert window.height() + TITLE_BAR <= height
    assert all(is_whole(button) for button in main_buttons(window))


@ALL_WINDOWS
def test_as_small_as_the_user_can_make_it(make, show, screen):
    window = show(make)
    buttons = main_buttons(window)
    if not isinstance(window, SyncProgressDialog):
        assert buttons

    window.resize(1, 1)
    QApplication.processEvents()

    assert window.height() < 450
    if window.findChildren(ShrinkableArea):
        assert scroll_range(window)[0] == 0
    for button in buttons:
        assert is_whole(button), button.text()
        assert button.width() >= button.minimumSizeHint().width(), button.text()


@pytest.mark.parametrize(
    "name",
    ["DebugModeDialog", "DisconnectDialog", "GlobalStudentConfigDialog", "SyncDialog"],
)
def test_lists_get_smaller_before_everything_scrolls(name, show, screen):
    window = show(WINDOWS[name])
    [area] = window.findChildren(ShrinkableArea)
    lists = [a for a in area.findChildren(QAbstractScrollArea) if a.isVisible()]
    height = lists[0].height()

    # Not much: with high letters, a list has little more than its smallest height.
    window.resize(window.width(), window.height() - 10)
    QApplication.processEvents()

    assert lists[0].height() == height - 10
    assert scroll_range(window) == (0, 0)

    window.resize(window.width(), 1)
    QApplication.processEvents()

    assert scroll_range(window)[1] > 0


def test_lists_get_as_much_room_as_they_want(show, screen):
    def make():
        window = QDialog()
        label = QLabel(SENTENCE)
        label.setWordWrap(True)
        layout = QVBoxLayout()
        layout.addWidget(label)
        layout.addWidget(QTextEdit())
        fill_dialog(window, layout, QHBoxLayout())
        resize_to_contents(window, 300)
        return window

    [text] = show(make).findChildren(QTextEdit)

    assert text.height() >= text.sizeHint().height()


def test_a_window_grows_with_its_contents(show, screen, web):
    # Regression: the preview of the spreadsheet had to be scrolled sideways.
    screen(1280, 640)
    window = show(WINDOWS["AddDeckDialog"])
    before = window.height()

    enter(window, web.sheet("S3", [HEADERS, *ROWS], title="Biology"))
    settle(window)

    assert window.width() > 700
    assert before < window.height() <= 640 - TITLE_BAR
    assert scroll_range(window)[0] == 0


def test_long_messages_get_a_wider_box(show, screen):
    assert show(WINDOWS["one line"]).width() == 420
    assert 420 < show(WINDOWS["long text"]).width() <= 550


def test_a_word_longer_than_a_line_can_still_be_read(show, screen):
    window = show(_message("x" * 200))

    assert window.width() == 550
    assert scroll_range(window)[0] > 0


def test_a_path_of_windows_gets_several_lines():
    assert breakable("a/b c") == "a/b c"
    assert breakable(PATH).replace("\u200b", "") == PATH
    label = QLabel(breakable(PATH))
    label.setWordWrap(True)
    line = QLabel(PATH).sizeHint()

    assert label.heightForWidth(line.width() // 2) >= 2 * line.height()


class _OtherScreen(QWidget):
    """A window on a screen that is left of the main one."""

    def screen(self):
        return Mock(availableGeometry=lambda: QRect(-1280, 100, 1280, 600))


class TestOtherScreen:
    def test_the_size(self):
        opener = _OtherScreen()
        window = QWidget(opener)

        resize_within_screen(window, 2000, 1000)
        assert (window.width(), window.height()) == (1280, 560)
        resize_within_screen(window, 300, 200)
        assert (window.width(), window.height()) == (300, 200)

    def test_a_window_that_was_moved_to_the_main_screen(self, screen):
        opener = _OtherScreen()
        window = QWidget(opener, Qt.WindowType.Window)
        window.show()

        resize_within_screen(window, 1500, 1000)

        assert (window.width(), window.height()) == (1500, 1000)
        window.hide()

    @pytest.mark.parametrize(
        "before, after",
        [
            ((-1200, 150), (-1200, 150)),
            ((-1300, 90), (-1280, 100)),
            ((-100, 650), (-300, 500)),
        ],
    )
    def test_the_position(self, before, after):
        window = _OtherScreen()
        window.resize(300, 200)
        window.move(*before)

        move_into_screen(window)

        assert (window.x(), window.y()) == after

    def test_a_window_larger_than_the_screen(self):
        window = _OtherScreen()
        window.resize(1500, 900)

        move_into_screen(window)

        assert (window.x(), window.y()) == (-1280, 100), "Its title bar is visible."
