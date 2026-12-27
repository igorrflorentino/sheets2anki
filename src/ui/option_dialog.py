"""Base of the dialogs in which the user chooses one of a few options."""

from typing import Any
from typing import NamedTuple

from ..compat import QButtonGroup
from ..compat import QDialog
from ..compat import QFrame
from ..compat import QHBoxLayout
from ..compat import QLabel
from ..compat import QPushButton
from ..compat import QRadioButton
from ..compat import QVBoxLayout
from ..debug import add_debug_message
from ..meta_store import MetaStoreError
from ..theme import get_colors
from ..theme import make_header
from ..theme import primary_button_qss
from ..theme import secondary_button_qss
from .after_saving import show_settings_not_saved


class Option(NamedTuple):
    """One of the options of an ``OptionDialog``."""

    key: str
    title: str
    description: str
    badge: str = ""
    accent: str = "accent_primary"  # color of the badge, from the theme


class _Card(QFrame):
    """The frame around an option. All of it can be clicked."""

    def __init__(self, radio: QRadioButton) -> None:
        super().__init__()
        self.setObjectName("optionCard")
        self._radio = radio

    def mousePressEvent(self, event: Any) -> None:
        """Chooses the option."""
        self._radio.setChecked(True)


class OptionDialog(QDialog):
    """
    A dialog with one card for each option, and the buttons Cancel and Apply.

    Subclasses set the texts and the options, and implement ``save`` and ``after_saving``.
    """

    WINDOW_TITLE = ""
    HEADING = ""
    SUBTITLE = ""
    SAVE_TEXT = "✓ Apply"
    OPTIONS: tuple[Option, ...] = ()

    def __init__(self, selected: str, parent: Any = None) -> None:
        super().__init__(parent)
        self.setWindowTitle(self.WINDOW_TITLE)
        self.setMinimumWidth(550)
        self.colors = get_colors()
        self.setStyleSheet(f"QDialog {{ background-color: {self.colors['bg']}; }}")

        layout = QVBoxLayout(self)
        layout.setSpacing(15)
        layout.setContentsMargins(20, 20, 20, 20)
        layout.addWidget(make_header(self.colors, self.HEADING, self.SUBTITLE))
        self.button_group = QButtonGroup(self)
        for number, option in enumerate(self.OPTIONS):
            layout.addWidget(self._make_card(number, option))
        keys = [option.key for option in self.OPTIONS]
        radio = self.button_group.buttons()[
            keys.index(selected) if selected in keys else 0
        ]
        radio.setChecked(True)
        layout.addStretch()
        layout.addLayout(self._make_buttons())
        radio.setFocus()

    # =========================================================================
    # FOR SUBCLASSES
    # =========================================================================

    def save(self, key: str) -> None:
        """
        Stores the key of the chosen option.

        Raises:
            MetaStoreError: It could not be stored.
        """
        raise NotImplementedError

    def after_saving(self, option: Option) -> None:
        """Applies the chosen option and tells the user about it."""

    # =========================================================================
    # INTERFACE
    # =========================================================================

    def showEvent(self, event: Any) -> None:
        """Makes the dialog high enough for descriptions with several lines."""
        super().showEvent(event)
        self.setMinimumHeight(self.heightForWidth(self.minimumWidth()))

    def _make_card(self, number: int, option: Option) -> QFrame:
        radio = self._make_radio(option)
        self.button_group.addButton(radio, number)
        card = _Card(radio)
        card.setStyleSheet(f"""
            QFrame#optionCard {{
                background-color: {self.colors['card_bg']};
                border: 2px solid {self.colors['border']};
                border-radius: 10px;
                padding: 5px;
            }}
            QFrame#optionCard:hover {{
                border-color: {self.colors[option.accent]};
            }}
        """)

        title_row = QHBoxLayout()
        title_row.addWidget(
            self._make_label(
                option.title, "text", "font-size: 13pt; font-weight: bold;"
            )
        )
        if option.badge:
            title_row.addWidget(self._make_badge(option))
        title_row.addStretch()
        description = self._make_label(
            option.description, "text_secondary", "font-size: 12pt;"
        )
        description.setWordWrap(True)
        texts = QVBoxLayout()
        texts.setSpacing(4)
        texts.addLayout(title_row)
        texts.addWidget(description)

        layout = QHBoxLayout(card)
        layout.setContentsMargins(15, 12, 15, 12)
        layout.setSpacing(15)
        layout.addWidget(radio)
        layout.addLayout(texts, 1)
        return card

    def _make_radio(self, option: Option) -> QRadioButton:
        radio = QRadioButton()
        radio.setAccessibleName(option.title)
        radio.setStyleSheet(f"""
            QRadioButton::indicator {{
                width: 22px;
                height: 22px;
                background-color: {self.colors['card_bg']};
                border: 2px solid {self.colors['border']};
                border-radius: 13px;
            }}
            QRadioButton::indicator:checked {{
                background-color: {self.colors['accent_primary']};
                border-color: {self.colors['accent_primary']};
            }}
            QRadioButton::indicator:focus {{
                border-color: {self.colors['accent_primary']};
            }}
        """)
        return radio

    def _make_label(self, text: str, color: str, style: str) -> QLabel:
        label = QLabel(text)
        label.setStyleSheet(f"color: {self.colors[color]}; {style}")
        return label

    def _make_badge(self, option: Option) -> QLabel:
        badge = QLabel(option.badge)
        # White text cannot be read on yellow.
        text = "#2C3E50" if option.accent == "accent_warning" else "white"
        badge.setStyleSheet(f"""
            background-color: {self.colors[option.accent]};
            color: {text};
            font-size: 12pt;
            font-weight: bold;
            padding: 3px 10px;
            border-radius: 10px;
        """)
        return badge

    def _make_buttons(self) -> QHBoxLayout:
        cancel_button = QPushButton("Cancel")
        cancel_button.setStyleSheet(secondary_button_qss(self.colors))
        cancel_button.clicked.connect(self.reject)
        save_button = QPushButton(self.SAVE_TEXT)
        save_button.setStyleSheet(primary_button_qss(self.colors, "success"))
        save_button.setDefault(True)
        save_button.clicked.connect(self._on_save)
        row = QHBoxLayout()
        row.setContentsMargins(0, 10, 0, 0)
        row.addStretch()
        row.addWidget(cancel_button)
        row.addWidget(save_button)
        return row

    def _on_save(self) -> None:
        option = self.OPTIONS[self.button_group.checkedId()]
        try:
            self.save(option.key)
        except MetaStoreError as e:
            add_debug_message(f"'{option.key}' was not saved: {e}", "CONFIG")
            show_settings_not_saved(self)
            return
        self.after_saving(option)
        self.accept()
