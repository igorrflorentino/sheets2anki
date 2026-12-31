"""Window shown while decks are synchronized: a bar, a log and a Cancel button."""

import html

from ..compat import APPLICATION_MODAL
from ..compat import AlignRight
from ..compat import QApplication
from ..compat import QDialog
from ..compat import QLabel
from ..compat import QProgressBar
from ..compat import QPushButton
from ..compat import QTextCursor
from ..compat import QTextEdit
from ..compat import QVBoxLayout
from ..theme import RADIUS_SMALL
from ..theme import get_colors
from ..theme import scrollbar_qss
from ..theme import secondary_button_qss


class SyncProgressDialog(QDialog):
    """
    Progress of a synchronization.

    It blocks the rest of Anki: a second sync, or notes edited while they are being
    updated, would get in the way of this one.
    """

    def __init__(self, maximum: int, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("📚 Deck Synchronization")
        self.setWindowModality(APPLICATION_MODAL)
        self.resize(600, 450)
        self.was_cancelled = False
        self._is_running = True
        self._setup_ui(maximum)
        self._setup_styles()

    def _setup_ui(self, maximum: int) -> None:
        layout = QVBoxLayout(self)
        layout.setSpacing(10)

        self.title_label = QLabel("🔄 Synchronizing...")
        self.title_label.setWordWrap(True)
        layout.addWidget(self.title_label)

        self.bar = QProgressBar()
        self.bar.setRange(0, maximum)
        layout.addWidget(self.bar)

        self.log_area = QTextEdit()
        self.log_area.setReadOnly(True)
        layout.addWidget(self.log_area)

        self.button = QPushButton("Cancel")
        self.button.setAutoDefault(False)  # Enter must not cancel anything.
        self.button.clicked.connect(self.reject)
        layout.addWidget(self.button, 0, AlignRight)

    def _setup_styles(self) -> None:
        colors = get_colors()
        self.title_label.setStyleSheet("font-weight: bold; font-size: 14pt;")
        self.setStyleSheet(f"""
            QDialog {{ background-color: {colors['bg']}; }}
            QLabel {{ color: {colors['text']}; }}
            QTextEdit {{
                background-color: {colors['input_bg']};
                color: {colors['text']};
                border: 1px solid {colors['border']};
                border-radius: {RADIUS_SMALL};
                font-family: monospace;
                font-size: 11pt;
            }}
            QProgressBar {{
                border: none;
                border-radius: 4px;
                background-color: {colors['button_bg']};
                color: {colors['text']};
                height: 24px;
                text-align: center;
                font-weight: bold;
            }}
            QProgressBar::chunk {{
                background-color: {colors['accent_success']};
                border-radius: 4px;
            }}
            {secondary_button_qss(colors)}
            {scrollbar_qss(colors)}
        """)

    def log(self, message: str) -> None:
        """Adds a message to the log."""
        self._append(message)
        QApplication.processEvents()

    def _append(self, message: str) -> None:
        text = html.escape(message).replace("\n", "<br>")
        self.log_area.append(f"<div style='line-height: 1.45;'>{text}</div>")
        self.log_area.moveCursor(QTextCursor.MoveOperation.End)

    def set_value(self, value: int) -> None:
        """Moves the bar."""
        self.bar.setValue(value)
        QApplication.processEvents()

    def reject(self) -> None:
        """
        Handles the button, Esc and the window's own close button.

        While the sync runs they only ask it to stop: it still has to finish what it is
        doing, and closing the window would hide that.
        """
        if not self._is_running:
            super().reject()
        elif not self.was_cancelled:
            self.was_cancelled = True
            self.button.setEnabled(False)
            self.button.setText("Cancelling...")
            self._append("🛑 Cancelling...")

    def dismiss(self) -> None:
        """Closes the window at once, for good."""
        self._is_running = False
        self.close()
        self.deleteLater()

    def finish(self, title: str) -> None:
        """Shows the result, and waits until the user closes the window."""
        self._is_running = False
        self.title_label.setText(title)
        self.button.setText("Close")
        self.button.setEnabled(True)
        self.button.setDefault(True)
        self.exec()
