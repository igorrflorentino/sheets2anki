"""The dialog in which the user chooses the students to synchronize."""

import threading
import unicodedata

import pytest
from aqt.qt import QApplication
from aqt.qt import QContextMenuEvent
from aqt.qt import QInputDialog
from aqt.qt import Qt
from aqt.qt import QTimer
from PyQt6.QtTest import QTest

from src import config_manager as cm
from src.compat import DialogAccepted
from src.compat import mw as main_window
from src.ui import global_student_config_dialog as module
from src.ui.global_student_config_dialog import GlobalStudentConfigDialog
from src.ui.global_student_config_dialog import show_global_student_config_dialog

pytestmark = pytest.mark.integration


def names(student_list):
    return [student_list.item(row).text() for row in range(student_list.count())]


def pick(student_list, *wanted):
    """Marks students in a list."""
    student_list.clearSelection()
    for name in wanted:
        [item] = student_list.findItems(name, Qt.MatchFlag.MatchExactly)
        item.setSelected(True)


def ask_for_menu(student_list, where):
    """What Qt sends when the user presses the right button there."""
    viewport = student_list.viewport()
    reason = QContextMenuEvent.Reason.Mouse
    event = QContextMenuEvent(reason, where, viewport.mapToGlobal(where))
    QApplication.sendEvent(viewport, event)


@pytest.fixture
def dialog():
    cm.save_global_student_config(["Bia", "Ana"], ["Caio", "Ana", "Bia"])
    dialog = GlobalStudentConfigDialog(main_window)
    dialog.show()
    yield dialog
    dialog.close()


@pytest.fixture
def type_name(monkeypatch):
    """Answers the question for a name."""

    def answer(text, confirmed=True):
        monkeypatch.setattr(QInputDialog, "getText", lambda *_, **__: (text, confirmed))

    return answer


# =============================================================================
# CHOOSING
# =============================================================================


def test_what_is_shown(dialog):
    assert names(dialog.selected_list) == ["Ana", "Bia"]
    assert names(dialog.available_list) == ["Caio"]
    assert not dialog.auto_remove_checkbox.isChecked()
    assert dialog.sync_missing_checkbox.isChecked()


def test_moving_students(dialog, click):
    pick(dialog.selected_list, "Ana", "Bia")
    click(dialog, "Remove Selected")
    assert names(dialog.available_list) == ["Ana", "Bia", "Caio"]

    pick(dialog.available_list, "Caio")
    click(dialog, "Add Selected")
    assert names(dialog.selected_list) == ["Caio"]

    click(dialog, "Add Selected")  # nothing is marked
    assert names(dialog.selected_list) == ["Caio"]


def test_a_double_click_moves_a_student(dialog):
    student_list = dialog.selected_list
    where = student_list.visualItemRect(student_list.item(0)).center()

    # As in reality, a click comes first.
    QTest.mouseClick(student_list.viewport(), Qt.MouseButton.LeftButton, pos=where)
    QTest.mouseDClick(student_list.viewport(), Qt.MouseButton.LeftButton, pos=where)

    assert names(student_list) == ["Bia"]
    assert names(dialog.available_list) == ["Ana", "Caio"]


def test_saving(dialog, click):
    pick(dialog.available_list, "Caio")
    click(dialog, "Add Selected")
    dialog.auto_remove_checkbox.click()
    dialog.sync_missing_checkbox.click()

    click(dialog, "Save")

    assert dialog.result() == DialogAccepted
    assert cm.get_enabled_students() == ["Ana", "Bia", "Caio"]
    assert cm.is_auto_remove_disabled_students()
    assert not cm.is_sync_missing_students_notes()


def test_cancelling(dialog, click):
    pick(dialog.selected_list, "Ana")
    click(dialog, "Remove Selected")

    click(dialog, "Cancel")

    assert cm.get_enabled_students() == ["Bia", "Ana"]


def test_a_failure_keeps_the_dialog_open(dialog, click, dialogs, read_only):
    # Regression: the dialog closed as if everything had been saved.
    click(dialog, "Save")

    assert dialog.isVisible()
    assert "Settings Not Saved" in dialogs.text


def test_the_result_tells_whether_something_was_saved(dialogs):
    assert show_global_student_config_dialog(main_window) is False
    dialogs.answer(DialogAccepted)
    assert show_global_student_config_dialog(main_window) is True


# =============================================================================
# ADDING AND DELETING
# =============================================================================


def test_adding_students(dialog, click, type_name, dialogs):
    # A comma separates students in the spreadsheet, so it is no part of a name.
    type_name(" Duda , Eva,, Duda")

    click(dialog, "Add Student")

    assert names(dialog.available_list) == ["Caio", "Duda", "Eva"]
    assert dialogs.shown == []


def test_students_that_cannot_be_added(dialog, click, type_name, dialogs):
    type_name("Ana, Caio, [MISSING_STUDENT], Duda")

    click(dialog, "Add Student")

    assert names(dialog.available_list) == ["Caio", "Duda"]
    assert "reserved: Ana, Caio, [MISSING_STUDENT]" in dialogs.text


def test_the_same_name_in_another_unicode_form(dialog, click, type_name, dialogs):
    type_name("José")
    click(dialog, "Add Student")
    type_name(unicodedata.normalize("NFD", "José"))
    click(dialog, "Add Student")

    assert names(dialog.available_list) == ["Caio", "José"]
    assert "Already in the list" in dialogs.text


@pytest.mark.parametrize("text, confirmed", [("Duda", False), (" , ", True)])
def test_adding_nobody(dialog, click, type_name, dialogs, text, confirmed):
    type_name(text, confirmed)

    click(dialog, "Add Student")

    assert names(dialog.available_list) == ["Caio"]
    assert dialogs.shown == []


class TestMenu:
    @pytest.fixture
    def choose(self, monkeypatch):
        """Opens the menu of a list at a student, and chooses an entry."""

        def choose_entry(student_list, row, text):
            def show(menu, _position):
                [action] = [a for a in menu.actions() if a.text() == text]
                action.trigger()

            monkeypatch.setattr(module, "safe_exec_menu", show)
            where = student_list.visualItemRect(student_list.item(row)).center()
            QTest.mouseClick(
                student_list.viewport(), Qt.MouseButton.RightButton, pos=where
            )
            ask_for_menu(student_list, where)

        return choose_entry

    def test_moving(self, dialog, choose):
        choose(dialog.selected_list, 1, "Remove Selected")

        assert names(dialog.selected_list) == ["Ana"]

        choose(dialog.available_list, 0, "Add Selected")

        assert names(dialog.available_list) == ["Caio"]
        assert names(dialog.selected_list) == ["Ana", "Bia"]

    def test_deleting(self, dialog, choose, dialogs):
        dialogs.answer(False, True)

        choose(dialog.selected_list, 0, "Delete Student")
        assert names(dialog.selected_list) == ["Ana", "Bia"]

        choose(dialog.selected_list, 0, "Delete Student")
        assert names(dialog.selected_list) == ["Bia"]
        assert names(dialog.available_list) == ["Caio"]
        assert "delete 'Ana' from the list?" in dialogs.text
        assert "Their notes stay in Anki" in dialogs.text

    def test_deleting_with_automatic_removal(self, dialog, choose, dialogs):
        dialog.auto_remove_checkbox.click()

        choose(dialog.selected_list, 0, "Delete Student")

        assert "also asks to delete their notes" in dialogs.text

    def test_no_menu_next_to_the_students(self, dialog, monkeypatch):
        monkeypatch.setattr(module, "safe_exec_menu", lambda *_: pytest.fail("shown"))
        below = dialog.available_list.viewport().rect().bottomLeft()

        ask_for_menu(dialog.available_list, below)


# =============================================================================
# DISCOVERY
# =============================================================================


class TestDiscovery:
    """Regression: the button crashed, after it had discarded the changes."""

    HEADER = ("ID", "QUESTION", "ANSWER", "STUDENTS")

    def publish(self, web, sheet_id, students):
        web.sheet(sheet_id, [self.HEADER, ("1", "q", "a", students)])

    def test_new_students(self, dialog, click, connect, web, dialogs):
        connect("S1", "One")
        connect("S2", "Two")
        self.publish(web, "S1", "Ana, Eva")
        self.publish(web, "S2", "Duda, Eva")
        pick(dialog.selected_list, "Ana")
        click(dialog, "Remove Selected")

        click(dialog, "Auto-Discover")

        assert "New students: Duda, Eva" in dialogs.text
        assert names(dialog.available_list) == ["Ana", "Caio", "Duda", "Eva"]
        assert names(dialog.selected_list) == ["Bia"]
        # Nothing is saved before "Save".
        assert cm.get_global_student_config()["available_students"] == [
            "Caio",
            "Ana",
            "Bia",
        ]
        assert dialog.discover_button.isEnabled()
        assert dialog.discover_button.text() == "Auto-Discover Students"

    def test_nobody_new(self, dialog, click, connect, web, dialogs):
        connect("S1", "One")
        self.publish(web, "S1", "")

        click(dialog, "Auto-Discover")

        assert "No new students found." in dialogs.text

    def test_a_spreadsheet_that_cannot_be_read(
        self, dialog, click, connect, web, dialogs
    ):
        connect("S1", "One")
        connect("GONE", "Two")
        self.publish(web, "S1", "Eva")

        click(dialog, "Auto-Discover")

        assert "New students: Eva" in dialogs.text
        assert "Some spreadsheets could not be read." in dialogs.text
        assert "Two: " in dialogs.text
        assert names(dialog.available_list) == ["Caio", "Eva"]

    def test_settings_that_cannot_be_read(
        self, dialog, click, dialogs, damage_settings, connect
    ):
        # Regression: Anki showed the error as one of the program.
        connect("S1", "One")
        damage_settings()

        click(dialog, "Auto-Discover")

        assert "meta.json" in dialogs.text
        assert dialog.discover_button.isEnabled()
        assert dialog.discover_button.text() == "Auto-Discover Students"

    def test_closing_the_dialog_meanwhile(self, dialog, click, monkeypatch, dialogs):
        released = threading.Event()

        def discover(is_cancelled):
            from src.background import run_off_thread

            run_off_thread(released.wait, 10, is_cancelled=is_cancelled)

        monkeypatch.setattr(module, "discover_all_students", discover)
        QTimer.singleShot(50, dialog.reject)

        click(dialog, "Auto-Discover")

        released.set()
        assert dialogs.shown == []
        assert dialog.discover_button.isEnabled()
