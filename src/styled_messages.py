"""Message boxes in the add-on's own style, instead of the plain ``QMessageBox``.

Texts are shown exactly as they are, never as HTML: they quote names and error messages,
and ``<urlopen error ...>`` would otherwise disappear.
"""

from typing import Any

from .compat import AlignCenter
from .compat import DialogAccepted
from .compat import QDialog
from .compat import QHBoxLayout
from .compat import QLabel
from .compat import QPushButton
from .compat import QTextEdit
from .compat import QVBoxLayout
from .compat import QWidget
from .compat import TextFormat_PlainText
from .compat import not_none

try:
    from .screen_fit import ShrinkableArea
    from .screen_fit import breakable
    from .screen_fit import resize_to_contents
    from .theme import get_colors
except ImportError:  # pragma: no cover - direct import
    from screen_fit import ShrinkableArea
    from screen_fit import breakable
    from screen_fit import resize_to_contents
    from theme import get_colors

# In pixels
_MIN_WIDTH = 420
_MAX_WIDTH = 550
_MARGIN = 24
_PADDING = 8
_MAX_DETAILS_HEIGHT = 260


class StyledMessageBox(QDialog):
    """
    A message, with buttons to answer it.

    Use the static methods: ``information``, ``success``, ``warning`` and ``critical``
    show a message with an OK button, ``question`` returns the answer.
    """

    INFO = "info"
    WARNING = "warning"
    ERROR = "error"
    QUESTION = "question"
    SUCCESS = "success"

    # Icon and background of the header
    _KINDS = {
        INFO: ("ℹ️", "primary_light"),
        WARNING: ("⚠️", "warning_light"),
        ERROR: ("❌", "error_light"),
        QUESTION: ("❓", "primary_light"),
        SUCCESS: ("✅", "success_light"),
    }

    def __init__(
        self,
        parent: Any = None,
        title: str = "",
        text: str = "",
        message_type: str = INFO,
        detailed_text: str = "",
        yes_text: str = "OK",
        no_text: str = "",
        destructive: bool = False,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setModal(True)
        self.setMinimumWidth(_MIN_WIDTH)
        self.setMaximumWidth(_MAX_WIDTH)
        self.colors = get_colors()
        self.setStyleSheet(f"""
            QDialog {{ background-color: {self.colors['background']}; }}
            QLabel {{ color: {self.colors['text_primary']}; }}
        """)

        layout = QVBoxLayout(self)
        layout.setSpacing(0)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self._make_header(title, message_type))
        layout.addWidget(self._make_content(text, detailed_text), 1)
        layout.addWidget(self._make_buttons(yes_text, no_text, destructive))
        # Not earlier: Qt only keeps to a default button that is in the window already.
        self._default.setDefault(True)
        self._default.setFocus()
        resize_to_contents(self, _MIN_WIDTH)

    def _make_label(self, text: str, style: str) -> QLabel:
        label = QLabel(breakable(text))
        label.setTextFormat(TextFormat_PlainText)
        label.setStyleSheet(style)
        label.setWordWrap(True)
        return label

    def _make_header(self, title: str, message_type: str) -> QWidget:
        icon, background = self._KINDS[message_type]
        header = QWidget()
        header.setObjectName("msgHeader")
        header.setStyleSheet(f"""
            QWidget#msgHeader {{
                background-color: {self.colors[background]};
                border-bottom: 1px solid {self.colors['border_light']};
            }}
        """)
        layout = QHBoxLayout(header)
        layout.setContentsMargins(24, 20, 24, 20)
        layout.setSpacing(16)

        icon_label = QLabel(icon)
        icon_label.setStyleSheet("font-size: 32px; background: transparent;")
        icon_label.setAlignment(AlignCenter)
        layout.addWidget(icon_label)

        style = f"""
            font-size: 18px;
            font-weight: bold;
            color: {self.colors['text_primary']};
            background: transparent;
        """
        layout.addWidget(self._make_label(title, style), 1)
        return header

    def _make_content(self, text: str, detailed_text: str) -> QWidget:
        layout = QVBoxLayout()
        layout.setContentsMargins(_MARGIN, _MARGIN, _MARGIN, _MARGIN)
        layout.setSpacing(16)
        style = f"font-size: 14px; color: {self.colors['text_primary']};"
        layout.addWidget(self._make_label(text, style))

        if detailed_text:
            layout.addWidget(self._make_details(detailed_text))
        layout.addStretch()
        return ShrinkableArea(layout)

    def _make_details(self, text: str) -> QTextEdit:
        # Not a label: the text can be long, and users copy it for bug reports.
        details = QTextEdit()
        details.setReadOnly(True)
        details.setTabChangesFocus(True)
        details.setStyleSheet(f"""
            QTextEdit {{
                font-size: 12px;
                color: {self.colors['text_secondary']};
                background-color: {self.colors['background_secondary']};
                border: none;
                border-radius: 6px;
                padding: {_PADDING}px;
            }}
        """)
        details.setPlainText(text)
        # As high as the text at the smallest width, up to a limit
        details.ensurePolished()
        document = not_none(not_none(details.document()).clone())
        document.setTextWidth(_MIN_WIDTH - 2 * _MARGIN - 2 * _PADDING)
        height = int(document.size().height()) + 2 * _PADDING
        details.setFixedHeight(min(height, _MAX_DETAILS_HEIGHT))
        return details

    def _make_buttons(self, yes_text: str, no_text: str, destructive: bool) -> QWidget:
        bar = QWidget()
        bar.setObjectName("msgButtonBar")
        bar.setStyleSheet(f"""
            QWidget#msgButtonBar {{
                background-color: {self.colors['background_secondary']};
                border-top: 1px solid {self.colors['border']};
            }}
        """)
        layout = QHBoxLayout(bar)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(12)
        layout.addStretch()

        yes = QPushButton(yes_text)
        yes.setStyleSheet(self._yes_qss(destructive))
        yes.clicked.connect(self.accept)
        default = yes
        if no_text:
            no = QPushButton(no_text)
            no.setStyleSheet(self._no_qss())
            no.clicked.connect(self.reject)
            layout.addWidget(no)
            if destructive:
                default = no  # Enter must not delete anything
        layout.addWidget(yes)
        self._default = default
        return bar

    def _yes_qss(self, destructive: bool) -> str:
        color, hover = (
            ("error", "danger_dark") if destructive else ("primary", "primary_dark")
        )
        return f"""
            QPushButton {{
                background-color: {self.colors[color]};
                color: white;
                border: none;
                border-radius: 6px;
                font-size: 13px;
                font-weight: bold;
                padding: 8px 20px;
                min-width: 80px;
            }}
            QPushButton:hover {{ background-color: {self.colors[hover]}; }}
        """

    def _no_qss(self) -> str:
        return f"""
            QPushButton {{
                background-color: {self.colors['background']};
                color: {self.colors['text_primary']};
                border: 1px solid {self.colors['border']};
                border-radius: 6px;
                font-size: 13px;
                font-weight: 500;
                padding: 8px 16px;
                min-width: 70px;
            }}
            QPushButton:hover {{
                background-color: {self.colors['background_secondary']};
                border-color: {self.colors['text_secondary']};
            }}
        """

    @staticmethod
    def information(parent, title: str, text: str, detailed_text: str = "") -> None:
        """Tells the user something."""
        StyledMessageBox(
            parent, title, text, StyledMessageBox.INFO, detailed_text
        ).exec()

    @staticmethod
    def success(parent, title: str, text: str, detailed_text: str = "") -> None:
        """Reports that something worked."""
        StyledMessageBox(
            parent, title, text, StyledMessageBox.SUCCESS, detailed_text
        ).exec()

    @staticmethod
    def warning(parent, title: str, text: str, detailed_text: str = "") -> None:
        """Warns about something the user can fix."""
        StyledMessageBox(
            parent, title, text, StyledMessageBox.WARNING, detailed_text
        ).exec()

    @staticmethod
    def critical(parent, title: str, text: str, detailed_text: str = "") -> None:
        """Reports a failure."""
        StyledMessageBox(
            parent, title, text, StyledMessageBox.ERROR, detailed_text
        ).exec()

    @staticmethod
    def question(
        parent,
        title: str,
        text: str,
        detailed_text: str = "",
        yes_text: str = "Yes",
        no_text: str = "No",
        destructive: bool = False,
    ) -> bool:
        """
        Asks a yes/no question.

        Args:
            destructive: "Yes" deletes something. It is shown in red, and Enter means
                "no".

        Returns:
            True if the user answered yes.
        """
        kind = StyledMessageBox.WARNING if destructive else StyledMessageBox.QUESTION
        dialog = StyledMessageBox(
            parent, title, text, kind, detailed_text, yes_text, no_text, destructive
        )
        return dialog.exec() == DialogAccepted
