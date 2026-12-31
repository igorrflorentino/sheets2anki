"""List of the connected decks, for dialogs in which the user selects some of them."""

import html
from collections.abc import Iterable
from typing import Any

from .. import anki_ops
from ..compat import AlignCenter
from ..compat import CheckBoxContents
from ..compat import ElideMiddle
from ..compat import QCheckBox
from ..compat import QFrame
from ..compat import QGroupBox
from ..compat import QHBoxLayout
from ..compat import QLabel
from ..compat import QPushButton
from ..compat import QScrollArea
from ..compat import QSizePolicy
from ..compat import QStyleOptionButton
from ..compat import QVBoxLayout
from ..compat import QWidget
from ..compat import copy_text
from ..compat import mw
from ..compat import not_none
from ..compat import pyqtSignal
from ..config_manager import get_remote_decks
from ..decks import current_name
from ..decks import own_area


class _NameCheckBox(QCheckBox):
    """
    A checkbox with the name of a deck. If there is no room for all of it, the middle is
    left out: long names often differ only at their end.
    """

    def __init__(self, name: str) -> None:
        super().__init__()
        self._name = name
        self._show(name)
        # Takes the room that is left, whatever the length of the name: what follows
        # must stay visible.
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)

    def _show(self, text: str) -> None:
        # Qt would underline the letter after an "&".
        self.setText(text.replace("&", "&&"))

    def resizeEvent(self, event: Any) -> None:
        super().resizeEvent(event)
        option = QStyleOptionButton()
        self.initStyleOption(option)
        style = not_none(self.style())
        room = style.subElementRect(CheckBoxContents, option, self).width()
        self._show(self.fontMetrics().elidedText(self._name, ElideMiddle, room))


class DeckList(QWidget):
    """A row with a checkbox for each connected deck, and buttons to select several."""

    selection_changed = pyqtSignal()

    def __init__(
        self,
        colors: dict[str, str],
        title: str,
        deleted_note: str,
        accents: tuple[str, str],
    ) -> None:
        """
        Args:
            title: Heading of the list.
            deleted_note: Shown next to a deck the user deleted in Anki.
            accents: Colors, by name, of the line that tells how many decks are
                selected: if it is some of them, and if it is all.
        """
        super().__init__()
        self._colors = colors
        self._deleted_note = deleted_note
        self._accents = accents
        self.decks = get_remote_decks()
        self.checkboxes: dict[str, QCheckBox] = {}

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(15)
        layout.addWidget(self._create_list(title), 1)
        layout.addLayout(self._create_buttons())
        self.info = QLabel()
        layout.addWidget(self.info)
        self._update_info()

    # -- selection ------------------------------------------------------------

    @property
    def selected_keys(self) -> list[str]:
        """Spreadsheet ids of the selected decks."""
        return [key for key, box in self.checkboxes.items() if box.isChecked()]

    @property
    def selected_urls(self) -> list[str]:
        """Links of the selected decks."""
        return [self.decks[key]["remote_deck_url"] for key in self.selected_keys]

    def select(self, keys: Iterable[str]) -> None:
        """Selects exactly these decks."""
        wanted = set(keys)
        for key, box in self.checkboxes.items():
            box.setChecked(key in wanted)

    def _invert(self) -> None:
        self.select(set(self.checkboxes) - set(self.selected_keys))

    def _on_toggled(self) -> None:
        self._update_info()
        self.selection_changed.emit()

    def _update_info(self) -> None:
        selected, total = len(self.selected_keys), len(self.checkboxes)
        some, everything = self._accents
        if not selected:
            text, accent = "No deck selected", "button_bg"
        elif selected == total:
            text, accent = f"✓ All {total} deck(s) selected", everything
        else:
            text, accent = f"📋 {selected} of {total} deck(s) selected", some
        self.info.setText(text)
        self.info.setStyleSheet(f"""
            padding: 12px 16px;
            background-color: {self._colors[accent]};
            color: {self._colors['text'] if not selected else 'white'};
            border-radius: 8px;
            font-weight: bold;
            font-size: 12pt;
        """)

    # -- widgets --------------------------------------------------------------

    def _create_list(self, title: str) -> QGroupBox:
        rows = QWidget()
        layout = QVBoxLayout(rows)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(5)
        for key, info in self.decks.items():
            layout.addWidget(self._create_row(key, info))
        if not self.decks:
            layout.addWidget(self._create_placeholder())
        layout.addStretch()

        scroll_area = QScrollArea()
        scroll_area.setWidgetResizable(True)
        scroll_area.setMinimumHeight(100)
        scroll_area.setWidget(rows)

        group = QGroupBox(title)
        QVBoxLayout(group).addWidget(scroll_area)
        return group

    def _create_placeholder(self) -> QLabel:
        label = QLabel("No remote deck configured.")
        label.setAlignment(AlignCenter)
        label.setStyleSheet(f"""
            color: {self._colors['text_secondary']};
            font-style: italic;
            padding: 30px;
            font-size: 12pt;
        """)
        return label

    def _create_row(self, key: str, info: dict[str, Any]) -> QFrame:
        colors = self._colors
        row = QFrame()
        row.setObjectName("deckRow")
        row.setStyleSheet(f"""
            QFrame#deckRow {{
                background-color: {colors['card_bg']};
                border-radius: 6px;
                padding: 4px;
            }}
            QFrame#deckRow:hover {{ background-color: {colors['row_hover']}; }}
        """)
        layout = QHBoxLayout(row)
        layout.setContentsMargins(8, 2, 8, 2)
        layout.setSpacing(10)

        remote_name = info.get("remote_deck_name") or key
        url = info["remote_deck_url"]
        local_name = current_name(mw.col, info)
        if deck_ids := own_area(mw.col, key):
            text = f"{len(anki_ops.card_ids_in_decks(mw.col, deck_ids))} card(s)"
        else:
            text = self._deleted_note
            local_name += " (deleted in Anki)"

        checkbox = _NameCheckBox(remote_name)
        details = f"Remote deck: {remote_name}\nLocal deck: {local_name}\nURL: {url}"
        # Qt would take a name with something like a tag in it for HTML.
        checkbox.setToolTip(f"<p style='white-space: pre'>{html.escape(details)}</p>")
        checkbox.toggled.connect(self._on_toggled)
        self.checkboxes[key] = checkbox
        layout.addWidget(checkbox, 1)

        note = QLabel(text)
        note.setStyleSheet(f"""
            color: {colors['text']};
            font-size: 12pt;
            padding: 2px 8px;
            background-color: {colors['bg']};
            border-radius: 4px;
        """)
        layout.addWidget(note)
        layout.addWidget(self._create_copy_button(url))
        return row

    def _create_copy_button(self, url: str) -> QPushButton:
        button = self._create_button("Copy URL", "Copies the link of the spreadsheet")
        button.clicked.connect(lambda: copy_text(url))
        return button

    def _create_buttons(self) -> QHBoxLayout:
        layout = QHBoxLayout()
        layout.setSpacing(10)
        layout.setContentsMargins(0, 5, 0, 5)
        for text, tooltip, action in (
            ("✓ Select All", "Selects all decks", lambda: self.select(self.checkboxes)),
            ("✗ Deselect All", "Deselects all decks", lambda: self.select(())),
            ("⇄ Invert", "Inverts current selection", self._invert),
        ):
            button = self._create_button(text, tooltip)
            button.clicked.connect(action)
            layout.addWidget(button)
        layout.addStretch()
        return layout

    def _create_button(self, text: str, tooltip: str) -> QPushButton:
        colors = self._colors
        button = QPushButton(text)
        button.setToolTip(tooltip)
        button.setStyleSheet(f"""
            QPushButton {{
                background-color: {colors['button_bg']};
                color: {colors['text']};
                border: 1px solid {colors['border']};
                border-radius: 6px;
                padding: 8px 16px;
                font-size: 12pt;
            }}
            QPushButton:hover {{
                background-color: {colors['button_hover']};
                border-color: {colors['accent_info']};
            }}
        """)
        return button
