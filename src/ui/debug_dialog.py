"""Turns Debug Mode on and off, and shows its log."""

import os
from collections.abc import Callable
from typing import Any

from ..compat import QCheckBox
from ..compat import QDialog
from ..compat import QGroupBox
from ..compat import QHBoxLayout
from ..compat import QLabel
from ..compat import QPushButton
from ..compat import QTextEdit
from ..compat import QVBoxLayout
from ..compat import mw
from ..compat import not_none
from ..compat import openFolder
from ..compat import safe_exec_dialog
from ..config_manager import set_accumulate_logs
from ..config_manager import set_debug_enabled
from ..config_manager import should_accumulate_logs
from ..debug import add_debug_message
from ..debug import clear_debug_log
from ..debug import get_debug_log_path
from ..debug import is_debug_enabled
from ..meta_store import MetaStoreError
from ..screen_fit import breakable
from ..screen_fit import fill_dialog
from ..screen_fit import resize_within_screen
from ..styled_messages import StyledMessageBox
from ..theme import base_dialog_qss
from ..theme import get_colors
from ..theme import make_header
from ..theme import secondary_button_qss
from .after_saving import show_settings_not_saved


class DebugModeDialog(QDialog):
    """Settings of Debug Mode, and a view of the log file."""

    def __init__(self, parent: Any = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Debug Mode - Sheets2Anki")
        resize_within_screen(self, 900, 700)
        self.colors = get_colors()
        self.setStyleSheet(self._stylesheet() + base_dialog_qss(self.colors))

        close_button = self._make_button("Close", self.accept)
        close_button.setDefault(True)
        close_row = QHBoxLayout()
        close_row.addStretch()
        close_row.addWidget(close_button)

        layout = QVBoxLayout()
        layout.setSpacing(15)
        layout.addWidget(
            make_header(
                self.colors,
                "Debug Mode Configuration",
                "Toggle debug logging and view the Sheets2Anki log.",
            )
        )
        layout.addWidget(self._make_settings())
        layout.addWidget(self._make_log(), 1)
        fill_dialog(self, layout, close_row)
        self._show_status()
        self._show_log()

    # =========================================================================
    # INTERFACE
    # =========================================================================

    def _stylesheet(self) -> str:
        c = self.colors
        return f"""
            QDialog {{ background-color: {c['bg']}; }}
            QLabel, QCheckBox {{ color: {c['text']}; font-size: 12pt; }}
            QLabel#hint {{ color: {c['text_secondary']}; font-size: 11pt; }}
            QCheckBox {{ spacing: 8px; padding: 4px; }}
            QCheckBox::indicator {{ width: 18px; height: 18px; }}
            QTextEdit {{
                background-color: {c['bg']};
                color: {c['text']};
                border: 1px solid {c['border']};
                border-radius: 4px;
                font-family: 'Monaco', 'Consolas', 'Courier New', monospace;
                font-size: 11pt;
                padding: 8px;
            }}
        """

    def _make_button(self, text: str, function: Callable[[], Any]) -> QPushButton:
        button = QPushButton(text)
        button.setStyleSheet(secondary_button_qss(self.colors))
        button.clicked.connect(lambda _: function())
        return button

    @staticmethod
    def _make_hint(text: str = "") -> QLabel:
        label = QLabel(text)
        label.setObjectName("hint")
        label.setWordWrap(True)
        return label

    def _make_settings(self) -> QGroupBox:
        self.debug_checkbox = QCheckBox("Enable Debug Mode")
        self.debug_checkbox.setChecked(is_debug_enabled())
        self.debug_checkbox.clicked.connect(lambda _: self._save_debug_mode())
        self.status_label = QLabel()
        self.accumulate_checkbox = QCheckBox(
            "Accumulate logs over time (do not clear at each sync)"
        )
        self.accumulate_checkbox.setChecked(should_accumulate_logs())
        self.accumulate_checkbox.clicked.connect(lambda _: self._save_accumulation())

        group = QGroupBox("Debug Mode Status")
        layout = QVBoxLayout(group)
        row = QHBoxLayout()
        row.addWidget(self.debug_checkbox)
        row.addStretch()
        row.addWidget(self.status_label)
        layout.addLayout(row)
        layout.addWidget(self.accumulate_checkbox)
        layout.addWidget(
            self._make_hint(
                "ℹ️ When debug mode is enabled, detailed logs are written to a file. "
                "This can help diagnose issues but may impact performance slightly."
            )
        )
        return group

    def _make_log(self) -> QGroupBox:
        self.path_label = self._make_hint()
        self.log_viewer = QTextEdit()
        self.log_viewer.setReadOnly(True)
        self.log_viewer.setAcceptRichText(False)
        self.log_viewer.setLineWrapMode(QTextEdit.LineWrapMode.NoWrap)

        group = QGroupBox("Debug Log")
        layout = QVBoxLayout(group)
        layout.addWidget(self.path_label)
        layout.addWidget(self.log_viewer, 1)
        buttons = QHBoxLayout()
        buttons.addWidget(self._make_button("Refresh", self._show_log))
        buttons.addWidget(self._make_button("Scroll to End", self._scroll_to_end))
        buttons.addStretch()
        buttons.addWidget(self._make_button("Clear Log", self._clear_log))
        buttons.addWidget(self._make_button("Open Log Folder", self._open_folder))
        layout.addLayout(buttons)
        return group

    # =========================================================================
    # SETTINGS
    # =========================================================================

    def _show_status(self) -> None:
        text, color = (
            ("✅ Debug mode is ACTIVE", "accent_success")
            if self.debug_checkbox.isChecked()
            else ("⭕ Debug mode is INACTIVE", "text_secondary")
        )
        self.status_label.setText(text)
        self.status_label.setStyleSheet(f"color: {self.colors[color]};")

    def _save_debug_mode(self) -> None:
        if self._save(set_debug_enabled, self.debug_checkbox):
            self._show_status()
            add_debug_message("🔧 Debug mode ENABLED by user")  # if it is
            self._show_log()

    def _save_accumulation(self) -> None:
        self._save(set_accumulate_logs, self.accumulate_checkbox)

    def _save(self, function: Callable[[bool], None], checkbox: QCheckBox) -> bool:
        """Stores the state of a checkbox. If that fails, it goes back."""
        try:
            function(checkbox.isChecked())
            return True
        except MetaStoreError:
            checkbox.setChecked(not checkbox.isChecked())
            show_settings_not_saved(self)
            return False

    # =========================================================================
    # LOG
    # =========================================================================

    def _show_log(self) -> None:
        path = get_debug_log_path()
        path_line = f"📄 Log file: {breakable(path)}"
        self.path_label.setText(path_line)
        scroll_bar = not_none(self.log_viewer.verticalScrollBar())
        position = scroll_bar.value()
        try:
            with open(path, encoding="utf-8", errors="replace") as f:
                content = f.read()
        except FileNotFoundError:
            self.log_viewer.setPlainText(
                "(Log file does not exist yet. Enable debug mode and perform actions "
                "to generate logs.)"
            )
            return
        except OSError as e:
            self.log_viewer.setPlainText(f"Error loading log file:\n{e}")
            return
        self.log_viewer.setPlainText(content if content.strip() else "(Log is empty)")
        scroll_bar.setValue(position)
        size = _readable_size(os.path.getsize(path))
        self.path_label.setText(
            f"{path_line}\n📊 Size: {size} | Lines: {len(content.splitlines())}"
        )

    def _scroll_to_end(self) -> None:
        scroll_bar = not_none(self.log_viewer.verticalScrollBar())
        scroll_bar.setValue(scroll_bar.maximum())

    def _clear_log(self) -> None:
        if not StyledMessageBox.question(
            self,
            "Clear Debug Log",
            "Are you sure you want to clear the debug log?",
            detailed_text="This will delete all logged messages. "
            "This action cannot be undone.",
            yes_text="Clear Log",
            no_text="Cancel",
            destructive=True,
        ):
            return
        cleared = clear_debug_log()
        self._show_log()
        if cleared:
            StyledMessageBox.success(
                self, "Log Cleared", "The debug log has been cleared successfully."
            )
        else:
            StyledMessageBox.critical(
                self,
                "Log Not Cleared",
                "The log file could not be deleted. It may be open in another program.",
            )

    @staticmethod
    def _open_folder() -> None:
        openFolder(os.path.dirname(get_debug_log_path()))


def _readable_size(size: int) -> str:
    if size < 1024:
        return f"{size} bytes"
    if size < 1024 * 1024:
        return f"{size / 1024:.1f} KB"
    return f"{size / (1024 * 1024):.1f} MB"


def show_debug_mode_dialog() -> None:
    """Shows the dialog."""
    safe_exec_dialog(DebugModeDialog(mw))
