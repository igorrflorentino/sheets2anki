"""Summary shown after a synchronization."""

from ..compat import AlignCenter
from ..compat import QButtonGroup
from ..compat import QDialog
from ..compat import QFrame
from ..compat import QGroupBox
from ..compat import QHBoxLayout
from ..compat import QLabel
from ..compat import QPushButton
from ..compat import QTextBrowser
from ..compat import QVBoxLayout
from ..compat import TextFormat_PlainText
from ..compat import not_none
from ..screen_fit import fill_dialog
from ..screen_fit import resize_within_screen
from ..sync_report import generate_detailed_html_view
from ..sync_report import generate_errors_view
from ..sync_report import generate_simplified_view
from ..sync_report import report_css
from ..sync_stats import SyncReport
from ..theme import RADIUS_CONTROL
from ..theme import SPACE_ELEMENT
from ..theme import base_dialog_qss
from ..theme import get_colors
from ..theme import primary_button_qss

_VIEWS = (
    ("📊 Summary", generate_simplified_view),
    ("📑 Full Details", generate_detailed_html_view),
    ("⚠️ Errors Only", generate_errors_view),
)


class SyncSummaryDialog(QDialog):
    """Totals of a synchronization, and three views of its details."""

    def __init__(self, report: SyncReport, parent=None) -> None:
        super().__init__(parent)
        self.report = report
        self.colors = get_colors()
        self.setWindowTitle("Synchronization Summary")
        resize_within_screen(self, 950, 750)
        self.setStyleSheet(
            f"QDialog {{ background-color: {self.colors['bg']}; }}"
            f"QLabel {{ color: {self.colors['text']}; }}" + base_dialog_qss(self.colors)
        )

        layout = QVBoxLayout()
        layout.setSpacing(SPACE_ELEMENT)
        layout.addWidget(self._make_banner())
        layout.addLayout(self._make_cards())
        if report.notices:
            layout.addWidget(self._make_notices())
        layout.addLayout(self._make_view_buttons())
        layout.addWidget(self._make_details(), 1)
        fill_dialog(self, layout, self._make_close_button())
        self._show_view(0)

    # -- parts ----------------------------------------------------------------

    def _status(self) -> tuple[str, str]:
        """Returns the title and the kind of color that go with the result."""
        if self.report.was_cancelled:
            return "🛑 Synchronization Cancelled", "warning"
        if self.report.has_failed:
            return "❌ Synchronization Failed", "error"
        if not self.report.is_complete:
            return "⚠️ Synchronization Completed with Issues", "warning"
        return "✅ Synchronization Completed Successfully", "success"

    def _make_banner(self) -> QFrame:
        text, kind = self._status()
        banner = QFrame()
        banner.setObjectName("syncReportHeader")
        banner.setStyleSheet(f"""
            QFrame#syncReportHeader {{
                background-color: {self.colors[f'{kind}_light']};
                border: 2px solid {self.colors[kind]};
                border-radius: 12px;
            }}
        """)
        label = QLabel(text)
        label.setStyleSheet("font-size: 16pt; font-weight: bold;")
        layout = QHBoxLayout(banner)
        layout.setContentsMargins(20, 15, 20, 15)
        layout.addWidget(label)
        return banner

    def _make_cards(self) -> QHBoxLayout:
        stats = self.report.total_stats
        decks = f"{self.report.successful_decks}/{self.report.total_decks}"
        layout = QHBoxLayout()
        layout.setSpacing(10)
        for name, icon, value, color in (
            ("Created", "➕", stats.created, "accent_success"),
            ("Updated", "✏️", stats.updated, "accent_info"),
            ("Deleted", "🗑️", stats.deleted, "accent_purple"),
            ("Skipped", "⏸️", stats.skipped, "text_secondary"),
            ("Errors", "⚠️", self.report.error_count, "accent_danger"),
            ("Decks", "📚", decks, "accent_info"),
        ):
            layout.addWidget(self._make_card(name, f"{icon}  {value}", color))
        return layout

    def _make_card(self, name: str, value: str, color: str) -> QFrame:
        card = QFrame()
        card.setObjectName(f"card{name}")
        card.setStyleSheet(f"""
            QFrame#card{name} {{
                background-color: {self.colors['card_bg']};
                border: 1px solid {self.colors['border']};
                border-left: 4px solid {self.colors[color]};
                border-radius: 8px;
            }}
        """)
        layout = QVBoxLayout(card)
        layout.setContentsMargins(12, 8, 12, 8)
        layout.setSpacing(2)
        for text, style in (
            (
                value,
                f"font-size: 18pt; font-weight: bold; color: {self.colors[color]};",
            ),
            (name, f"font-size: 12pt; color: {self.colors['text_secondary']};"),
        ):
            label = QLabel(text)
            label.setStyleSheet(style)
            label.setAlignment(AlignCenter)
            layout.addWidget(label)
        return card

    def _make_notices(self) -> QLabel:
        label = QLabel("\n".join(f"ℹ️ {notice}" for notice in self.report.notices))
        label.setObjectName("notices")
        label.setTextFormat(TextFormat_PlainText)
        label.setWordWrap(True)
        label.setStyleSheet(f"""
            QLabel#notices {{
                background-color: {self.colors['primary_light']};
                border-radius: {RADIUS_CONTROL};
                padding: 10px;
                font-size: 12pt;
            }}
        """)
        return label

    def _make_view_buttons(self) -> QHBoxLayout:
        self.view_group = QButtonGroup(self)
        layout = QHBoxLayout()
        for number, (name, _) in enumerate(_VIEWS):
            button = QPushButton(name)
            button.setCheckable(True)
            button.setStyleSheet(f"""
                QPushButton {{
                    background-color: {self.colors['button_bg']};
                    border: 1px solid {self.colors['border']};
                    border-radius: 6px;
                    padding: 10px 18px;
                    font-size: 12pt;
                    color: {self.colors['text']};
                }}
                QPushButton:hover {{ background-color: {self.colors['button_hover']}; }}
                QPushButton:checked {{
                    background-color: {self.colors['accent_success']};
                    border-color: {self.colors['accent_success']};
                    color: white;
                    font-weight: bold;
                }}
            """)
            self.view_group.addButton(button, number)
            layout.addWidget(button)
        layout.addStretch()
        self.view_group.buttons()[0].setChecked(True)
        self.view_group.idClicked.connect(self._show_view)
        return layout

    def _make_details(self) -> QGroupBox:
        self.details = QTextBrowser()
        self.details.setStyleSheet(f"""
            QTextBrowser {{
                background-color: {self.colors['card_bg']};
                color: {self.colors['text']};
                border: none;
                font-size: 12pt;
            }}
        """)
        document = not_none(self.details.document())
        document.setDefaultStyleSheet(report_css(self.colors))
        group = QGroupBox("Details")
        QVBoxLayout(group).addWidget(self.details)
        return group

    def _make_close_button(self) -> QHBoxLayout:
        button = QPushButton("✓ Close")
        button.setStyleSheet(primary_button_qss(self.colors, "success"))
        button.setDefault(True)
        button.clicked.connect(self.accept)
        layout = QHBoxLayout()
        layout.addStretch()
        layout.addWidget(button)
        return layout

    # -- behaviour ------------------------------------------------------------

    def _show_view(self, number: int) -> None:
        self.details.setHtml(_VIEWS[number][1](self.report))
