"""Dialog in which the user selects decks to disconnect from their spreadsheets."""

from ..ankiweb_sync import one_way_sync_warning
from ..compat import DialogAccepted
from ..compat import QCheckBox
from ..compat import QDialog
from ..compat import QFrame
from ..compat import QHBoxLayout
from ..compat import QLabel
from ..compat import QPushButton
from ..compat import QVBoxLayout
from ..compat import mw
from ..compat import safe_exec
from ..decks import current_name
from ..screen_fit import fill_dialog
from ..screen_fit import resize_within_screen
from ..styled_messages import StyledMessageBox
from ..theme import base_dialog_qss
from ..theme import get_colors
from ..theme import list_dialog_qss
from ..theme import make_header
from ..theme import primary_button_qss
from ..theme import secondary_button_qss
from .deck_list import DeckList


class DisconnectDialog(QDialog):
    """Lists the connected decks. Their local data is only deleted on request."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Disconnect Remote Decks")
        self.setModal(True)
        resize_within_screen(self, 750, 700)
        self.colors = get_colors()
        self.setStyleSheet(list_dialog_qss(self.colors) + base_dialog_qss(self.colors))
        self._setup_ui()

    def _setup_ui(self) -> None:
        layout = QVBoxLayout()
        layout.setSpacing(15)
        layout.addWidget(
            make_header(
                self.colors,
                "Disconnect Remote Decks",
                "Select which remote decks should no longer be synchronized.",
            )
        )
        layout.addWidget(self._create_warning())

        self.deck_list = DeckList(
            self.colors,
            "Configured Remote Decks",
            deleted_note="🗑️ Local deck deleted",
            accents=("accent_info", "accent_danger"),
        )
        self.deck_list.selection_changed.connect(self._update_disconnect_button)
        layout.addWidget(self.deck_list, 1)

        self.cancel_button = QPushButton("Cancel")
        self.cancel_button.setStyleSheet(secondary_button_qss(self.colors))
        self.cancel_button.setDefault(True)
        self.cancel_button.clicked.connect(self.reject)
        self.disconnect_button = QPushButton("Disconnect Selected")
        self.disconnect_button.setStyleSheet(primary_button_qss(self.colors, "danger"))
        self.disconnect_button.clicked.connect(self.accept)
        buttons = QHBoxLayout()
        buttons.addStretch()
        buttons.addWidget(self.cancel_button)
        buttons.addWidget(self.disconnect_button)

        self.delete_local_data_checkbox = self._create_delete_checkbox()
        bottom = QVBoxLayout()
        bottom.addWidget(self.delete_local_data_checkbox)
        bottom.addLayout(buttons)
        fill_dialog(self, layout, bottom)
        self._update_disconnect_button()

    def _create_warning(self) -> QFrame:
        frame = QFrame()
        frame.setObjectName("warningFrame")
        frame.setStyleSheet(f"""
            QFrame#warningFrame {{
                background-color: {self.colors['warning_bg']};
                border: 2px solid {self.colors['accent_warning']};
                border-radius: 8px;
                padding: 8px;
            }}
            QFrame#warningFrame QLabel {{
                background: transparent;
                border: none;
                color: {self.colors['text']};
                font-size: 12pt;
            }}
        """)
        layout = QHBoxLayout(frame)
        layout.setContentsMargins(15, 12, 10, 12)
        layout.setSpacing(15)
        icon = QLabel("⚠️")
        icon.setStyleSheet("font-size: 20pt;")
        layout.addWidget(icon)
        layout.addWidget(
            QLabel(
                "Local decks remain in Anki, unless you choose below to delete them.\n"
                "To reconnect, you will need to add them again."
            )
        )
        layout.addStretch()
        return frame

    def _create_delete_checkbox(self) -> QCheckBox:
        checkbox = QCheckBox(
            "🗑️ Also delete local data (decks, cards, notes and note types)"
        )
        checkbox.setToolTip(
            "ATTENTION: This action is irreversible!\n\n"
            "If checked, all local data for selected decks will be deleted:\n"
            "• Local decks and subdecks\n"
            "• All cards and notes in them, with the review history\n"
            "• Their note types, if nothing else uses them"
        )
        checkbox.setStyleSheet(f"""
            QCheckBox {{
                padding: 14px 16px;
                background-color: {self.colors['warning_bg']};
                border: 2px solid {self.colors['accent_danger']};
                border-radius: 8px;
                color: {self.colors['text']};
                font-weight: bold;
                font-size: 12pt;
            }}
        """)
        return checkbox

    def _update_disconnect_button(self) -> None:
        self.disconnect_button.setEnabled(bool(self.deck_list.selected_keys))

    def accept(self) -> None:
        """Closes the dialog once the user confirmed."""
        if self._confirm():
            super().accept()

    def _confirm(self) -> bool:
        decks = self.deck_list.decks
        names = [
            current_name(mw.col, decks[key]) for key in self.deck_list.selected_keys
        ]
        what = f"deck '{names[0]}'" if len(names) == 1 else f"{len(names)} decks"
        delete = self.should_delete_local_data()
        if delete:
            text = f"Disconnect {what} and DELETE all local data?"
            details = (
                "⚠️ ATTENTION: ALL LOCAL DATA WILL BE PERMANENTLY DELETED!\n"
                "• Local decks and subdecks\n"
                "• All cards and notes in them, with the review history\n"
                "• Their note types, if nothing else uses them\n\n"
                "This action CANNOT be undone!"
            )
            if warning := one_way_sync_warning():
                details += f"\n\n{warning}"
        else:
            text = f"Disconnect {what} from the spreadsheet?"
            details = (
                "The local data remains in Anki. If you add the spreadsheet again, it "
                "continues with the same deck and its review history."
            )
        if len(names) > 1:
            details += "\n\nSelected decks:\n" + "\n".join(f"• {n}" for n in names)
        return StyledMessageBox.question(
            self,
            "Confirm Disconnection",
            text,
            detailed_text=details,
            yes_text="Disconnect",
            no_text="Cancel",
            destructive=delete,
        )

    def get_selected_urls(self) -> list[str]:
        """Returns the links of the selected decks."""
        return self.deck_list.selected_urls

    def should_delete_local_data(self) -> bool:
        """Checks whether the local data is to be deleted too."""
        return self.delete_local_data_checkbox.isChecked()


def show_disconnect_dialog(parent=None) -> tuple[bool, list[str], bool]:
    """
    Shows the dialog for disconnecting decks.

    Returns:
        ``(confirmed, selected_urls, delete_local_data)``
    """
    dialog = DisconnectDialog(parent)
    if safe_exec(dialog) == DialogAccepted:
        return True, dialog.get_selected_urls(), dialog.should_delete_local_data()
    return False, [], False
