"""Settings of the students: whose notes are synchronized, and what happens to the rest."""

from collections.abc import Callable
from collections.abc import Iterable
from functools import partial
from typing import Any

from ..background import OperationCancelled
from ..compat import CustomContextMenu
from ..compat import DialogAccepted
from ..compat import ExtendedSelection
from ..compat import QCheckBox
from ..compat import QDialog
from ..compat import QFrame
from ..compat import QGroupBox
from ..compat import QHBoxLayout
from ..compat import QInputDialog
from ..compat import QLabel
from ..compat import QListWidget
from ..compat import QMenu
from ..compat import QPushButton
from ..compat import QVBoxLayout
from ..compat import mw
from ..compat import not_none
from ..compat import safe_exec_dialog
from ..compat import safe_exec_menu
from ..config_manager import get_global_student_config
from ..config_manager import save_global_student_config
from ..config_manager import unique_names
from ..debug import add_debug_message
from ..meta_store import MetaStoreError
from ..screen_fit import fill_dialog
from ..screen_fit import resize_within_screen
from ..student_manager import MISSING_STUDENTS
from ..student_manager import discover_all_students
from ..styled_messages import StyledMessageBox
from ..templates_and_definitions import DEFAULT_STUDENT
from ..theme import base_dialog_qss
from ..theme import get_colors
from ..theme import make_header
from ..theme import primary_button_qss
from ..theme import secondary_button_qss
from .after_saving import show_settings_not_saved


class GlobalStudentConfigDialog(QDialog):
    """Lets the user choose the students to synchronize, for all remote decks."""

    def __init__(self, parent: Any = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Global Student Configuration - Sheets2Anki")
        resize_within_screen(self, 750, 680)
        self.colors = get_colors()
        self.setStyleSheet(self._stylesheet() + base_dialog_qss(self.colors))
        config = get_global_student_config()

        layout = QVBoxLayout()
        layout.setSpacing(15)
        layout.addWidget(
            make_header(
                self.colors,
                "Global Student Configuration",
                "Select which students should be synchronized across all remote decks. "
                "Notes will be created for each selected student.",
            )
        )
        layout.addWidget(self._make_options(config))
        layout.addWidget(self._make_students(config), 1)
        fill_dialog(self, layout, self._make_buttons())

    # =========================================================================
    # INTERFACE
    # =========================================================================

    def _stylesheet(self) -> str:
        c = self.colors
        return f"""
            QDialog {{ background-color: {c['bg']}; }}
            QFrame#studentsFrame {{
                background-color: {c['card_bg']};
                border: 1px solid {c['border']};
                border-radius: 8px;
            }}
            QCheckBox {{
                color: {c['text']};
                background-color: {c['background_secondary']};
                border-radius: 6px;
                padding: 10px;
                font-size: 12pt;
            }}
            QCheckBox::indicator {{ width: 18px; height: 18px; }}
            QCheckBox#danger {{
                color: {c['accent_danger']};
                background-color: {c['error_light']};
                font-weight: bold;
            }}
            QListWidget {{
                background-color: {c['list_bg']};
                color: {c['text']};
                border: 1px solid {c['border']};
                border-radius: 6px;
                padding: 5px;
                font-size: 12pt;
            }}
            QListWidget::item {{ padding: 6px; border-radius: 4px; }}
            QListWidget::item:hover {{ background-color: {c['button_hover']}; }}
            QListWidget::item:selected {{
                background-color: {c['accent_primary']};
                color: white;
            }}
        """

    def _make_options(self, config: dict[str, Any]) -> QGroupBox:
        self.auto_remove_checkbox = QCheckBox(
            "⚠️ Automatically remove data from students removed from synchronization"
        )
        self.auto_remove_checkbox.setObjectName("danger")
        self.auto_remove_checkbox.setToolTip(
            "CAUTION: If enabled, all data of a student that you remove from the list\n"
            "of selected students (notes, cards, note types and decks) is deleted at the\n"
            "next synchronization, once you confirm it. This cannot be undone!\n\n"
            "Notes are also deleted when their row in the spreadsheet loses the name of\n"
            "the student, or the text of the reverse card."
        )
        self.auto_remove_checkbox.setChecked(config["auto_remove_disabled_students"])
        self.sync_missing_checkbox = QCheckBox(
            f"Synchronize notes without specific students to {DEFAULT_STUDENT} deck"
        )
        self.sync_missing_checkbox.setToolTip(
            "If enabled, notes that don't have defined students (empty STUDENTS column)\n"
            f"are synchronized to a subdeck called {DEFAULT_STUDENT} inside the remote\n"
            "deck. If disabled, they are not synchronized. Those that are already in Anki\n"
            "stay, unless the automatic removal above is enabled."
        )
        self.sync_missing_checkbox.setChecked(config["sync_missing_students_notes"])

        group = QGroupBox("Sync Options")
        layout = QVBoxLayout(group)
        layout.setSpacing(10)
        layout.addWidget(self.auto_remove_checkbox)
        layout.addWidget(self.sync_missing_checkbox)
        return group

    def _make_students(self, config: dict[str, Any]) -> QFrame:
        enabled = unique_names(config["enabled_students"])
        available = unique_names(config["available_students"])
        self.available_list = self._make_list(n for n in available if n not in enabled)
        self.selected_list = self._make_list(enabled)

        frame = QFrame()
        frame.setObjectName("studentsFrame")
        layout = QHBoxLayout(frame)
        layout.setContentsMargins(20, 15, 20, 20)
        layout.setSpacing(20)
        layout.addLayout(
            self._make_panel(
                ("Available Students", "text"),
                ("Add Selected →", "success"),
                self.available_list,
                self.selected_list,
            )
        )
        layout.addLayout(
            self._make_panel(
                ("✅ Selected for Sync", "accent_success"),
                ("← Remove Selected", "danger"),
                self.selected_list,
                self.available_list,
            )
        )
        return frame

    @staticmethod
    def _make_list(names: Iterable[str]) -> QListWidget:
        students = QListWidget()
        students.setSortingEnabled(True)
        students.setSelectionMode(ExtendedSelection)
        students.setContextMenuPolicy(CustomContextMenu)
        students.setToolTip(
            "Double-click to move a student to the other list\n"
            "Right-click to delete a student"
        )
        students.addItems(names)
        return students

    def _make_panel(
        self,
        title: tuple[str, str],
        button: tuple[str, str],
        source: QListWidget,
        target: QListWidget,
    ) -> QVBoxLayout:
        """
        Creates one of the two lists with its title and its button.

        Args:
            title: Text and color of the title.
            button: Text and kind of the button.
            source: The list.
            target: The list the button moves students to.
        """
        text, color = title
        label = QLabel(text)
        label.setStyleSheet(
            f"font-weight: bold; font-size: 12pt; color: {self.colors[color]};"
        )
        text, kind = button
        move = partial(self._move, source, target)
        source.itemDoubleClicked.connect(lambda _: move())
        source.customContextMenuRequested.connect(
            partial(self._show_menu, source, text.strip("→← "), move)
        )
        layout = QVBoxLayout()
        layout.setSpacing(8)
        layout.addWidget(label)
        layout.addWidget(source, 1)
        layout.addWidget(
            self._make_button(text, move, primary_button_qss(self.colors, kind))
        )
        return layout

    @staticmethod
    def _make_button(
        text: str, function: Callable[[], Any], stylesheet: str
    ) -> QPushButton:
        button = QPushButton(text)
        button.setStyleSheet(stylesheet)
        button.clicked.connect(lambda _: function())
        return button

    def _make_buttons(self) -> QHBoxLayout:
        secondary = secondary_button_qss(self.colors)
        self.discover_button = self._make_button(
            "Auto-Discover Students", self._discover_students, secondary
        )
        self.discover_button.setToolTip(
            "Discover students from all configured remote decks"
        )
        add_button = self._make_button("Add Student...", self._add_students, secondary)
        add_button.setToolTip("Add a student not listed automatically")
        save_button = self._make_button(
            "✓ Save", self.accept, primary_button_qss(self.colors, "success")
        )
        save_button.setDefault(True)
        row = QHBoxLayout()
        row.addWidget(self.discover_button)
        row.addWidget(add_button)
        row.addStretch()
        row.addWidget(self._make_button("Cancel", self.reject, secondary))
        row.addWidget(save_button)
        return row

    # =========================================================================
    # STUDENTS
    # =========================================================================

    @staticmethod
    def _names(students: QListWidget) -> list[str]:
        return [not_none(students.item(i)).text() for i in range(students.count())]

    def _add_new(self, names: Iterable[str]) -> list[str]:
        """Adds the students that are not in one of the lists yet, and returns them."""
        known = {*self._names(self.available_list), *self._names(self.selected_list)}
        new = [n for n in unique_names(names) if n not in known | MISSING_STUDENTS]
        self.available_list.addItems(new)
        return new

    @staticmethod
    def _move(source: QListWidget, target: QListWidget) -> None:
        """Moves the students that are marked to the other list."""
        for item in source.selectedItems():
            target.addItem(source.takeItem(source.row(item)))

    def _show_menu(
        self,
        source: QListWidget,
        move_text: str,
        move: Callable[[], None],
        position: Any,
    ) -> None:
        if source.itemAt(position) is None:
            return
        menu = QMenu(self)
        not_none(menu.addAction(move_text)).triggered.connect(lambda _: move())
        menu.addSeparator()
        not_none(menu.addAction("Delete Student")).triggered.connect(
            lambda _: self._delete_students(source)
        )
        safe_exec_menu(menu, not_none(source.viewport()).mapToGlobal(position))

    def _delete_students(self, source: QListWidget) -> None:
        items = source.selectedItems()
        names = ", ".join(f"'{item.text()}'" for item in items)
        if StyledMessageBox.question(
            self,
            "Confirm Deletion",
            f"Are you sure you want to delete {names} from the list?",
            (
                "The next synchronization also asks to delete their notes, because the "
                "automatic removal is enabled."
                if self.auto_remove_checkbox.isChecked()
                else "Their notes stay in Anki, but they are no longer synchronized."
            ),
            yes_text="Delete",
            no_text="Cancel",
            destructive=True,
        ):
            for item in items:
                source.takeItem(source.row(item))

    def _add_students(self) -> None:
        # A comma separates students in the spreadsheet, so no name contains one.
        text, confirmed = QInputDialog.getText(
            self, "Add Student", "Student name (separate several names with commas):"
        )
        names = [name.strip() for name in text.split(",") if name.strip()]
        if not confirmed or not names:
            return
        added = self._add_new(names)
        if refused := [n for n in unique_names(names) if n not in added]:
            StyledMessageBox.warning(
                self,
                "Student Exists",
                f"Already in the list, or reserved: {', '.join(refused)}",
            )

    def _discover_students(self) -> None:
        """Adds the students of all connected spreadsheets to the list."""
        self.discover_button.setEnabled(False)
        self.discover_button.setText("Searching...")
        try:
            found, errors = discover_all_students(mw.col, lambda: not self.isVisible())
        except OperationCancelled:
            return  # The user closed the dialog.
        except MetaStoreError as e:
            StyledMessageBox.critical(self, "Automatic Search", str(e))
            return
        finally:
            self.discover_button.setEnabled(True)
            self.discover_button.setText("Auto-Discover Students")
        new = self._add_new(sorted(found))
        text = f"New students: {', '.join(new)}" if new else "No new students found."
        if errors:
            StyledMessageBox.warning(
                self,
                "Automatic Search",
                f"{text}\n\nSome spreadsheets could not be read.",
                "\n".join(errors),
            )
        else:
            StyledMessageBox.information(self, "Automatic Search", text)

    # =========================================================================
    # SAVING
    # =========================================================================

    def accept(self) -> None:
        """Saves the settings and closes the dialog."""
        enabled = self._names(self.selected_list)
        try:
            save_global_student_config(
                enabled,
                self._names(self.available_list) + enabled,
                self.auto_remove_checkbox.isChecked(),
                self.sync_missing_checkbox.isChecked(),
            )
        except MetaStoreError as e:
            add_debug_message(f"Students were not saved: {e}", "CONFIG")
            show_settings_not_saved(self)
            return
        super().accept()


def show_global_student_config_dialog(parent: Any = None) -> bool:
    """Shows the dialog. Returns whether the user saved the settings."""
    return safe_exec_dialog(GlobalStudentConfigDialog(parent)) == DialogAccepted
