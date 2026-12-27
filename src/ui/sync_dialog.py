"""Dialog in which the user selects the decks to synchronize."""

from ..compat import DialogAccepted
from ..compat import QDialog
from ..compat import QHBoxLayout
from ..compat import QPushButton
from ..compat import QVBoxLayout
from ..compat import safe_exec
from ..config_manager import MetaStoreError
from ..config_manager import save_sync_selection
from ..styled_messages import StyledMessageBox
from ..theme import base_dialog_qss
from ..theme import get_colors
from ..theme import list_dialog_qss
from ..theme import make_header
from ..theme import primary_button_qss
from ..theme import secondary_button_qss
from .deck_list import DeckList


class SyncDialog(QDialog):
    """Lists the connected decks. The selection is remembered for the next time."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Synchronize Decks")
        self.setModal(True)
        self.setMinimumSize(750, 650)
        self.colors = get_colors()
        self.setStyleSheet(list_dialog_qss(self.colors) + base_dialog_qss(self.colors))
        self._setup_ui()

    def _setup_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setSpacing(15)
        layout.setContentsMargins(20, 20, 20, 20)
        layout.addWidget(
            make_header(
                self.colors,
                "Synchronize Decks",
                "Select which remote decks you want to synchronize. Your selection will "
                "be remembered for future synchronizations.",
            )
        )

        self.deck_list = DeckList(
            self.colors,
            "Available Remote Decks",
            deleted_note="⚠️ Will be recreated",
            accents=("accent_info", "accent_success"),
        )
        layout.addWidget(self.deck_list, 1)

        self.cancel_button = QPushButton("Cancel")
        self.cancel_button.setStyleSheet(secondary_button_qss(self.colors))
        self.cancel_button.clicked.connect(self.reject)
        self.sync_button = QPushButton("Synchronize Selected")
        self.sync_button.setStyleSheet(primary_button_qss(self.colors, "success"))
        self.sync_button.setDefault(True)
        self.sync_button.clicked.connect(self.accept)
        buttons = QHBoxLayout()
        buttons.setContentsMargins(0, 10, 0, 0)
        buttons.addStretch()
        buttons.addWidget(self.cancel_button)
        buttons.addWidget(self.sync_button)
        layout.addLayout(buttons)

        self.deck_list.selection_changed.connect(self._update_sync_button)
        decks = self.deck_list.decks
        self.deck_list.select(key for key, info in decks.items() if info["is_sync"])
        self._update_sync_button()

    def _update_sync_button(self) -> None:
        self.sync_button.setEnabled(bool(self.deck_list.selected_keys))

    def accept(self) -> None:
        """Remembers the selection and closes the dialog."""
        try:
            save_sync_selection(self.deck_list.selected_keys)
        except MetaStoreError as e:
            # A sync could not store its results either.
            StyledMessageBox.critical(
                self, "Settings Not Saved", "The decks cannot be synchronized.", str(e)
            )
            return
        super().accept()

    def get_selected_urls(self) -> list[str]:
        """Returns the links of the selected decks."""
        return self.deck_list.selected_urls


def show_sync_dialog(parent=None) -> tuple[bool, list[str]]:
    """
    Shows the synchronization dialog.

    Returns:
        ``(confirmed, selected_urls)``
    """
    dialog = SyncDialog(parent)
    if safe_exec(dialog) == DialogAccepted:
        return True, dialog.get_selected_urls()
    return False, []
