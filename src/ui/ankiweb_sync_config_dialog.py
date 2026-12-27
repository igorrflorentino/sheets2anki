"""Settings of the synchronization with AnkiWeb after that of the spreadsheets."""

from typing import Any

from ..ankiweb_sync import can_sync_ankiweb
from ..ankiweb_sync import check_ankiweb_connection
from ..background import OperationCancelled
from ..background import run_off_thread
from ..compat import DialogAccepted
from ..compat import QHBoxLayout
from ..compat import QPushButton
from ..compat import mw
from ..compat import safe_exec_dialog
from ..config_manager import get_ankiweb_sync_mode
from ..config_manager import set_ankiweb_sync_config
from ..styled_messages import StyledMessageBox
from ..theme import primary_button_qss
from .option_dialog import Option
from .option_dialog import OptionDialog


class AnkiWebSyncConfigDialog(OptionDialog):
    """Lets the user choose whether AnkiWeb is synchronized, too."""

    WINDOW_TITLE = "Configure AnkiWeb Synchronization"
    HEADING = "AnkiWeb Synchronization"
    SUBTITLE = (
        "Configure automatic synchronization with AnkiWeb after syncing remote decks."
    )
    SAVE_TEXT = "✓ Save"
    OPTIONS = (
        Option(
            "none",
            "Disabled",
            "No automatic synchronization. Use the Sync button in Anki's main window.",
            accent="text_secondary",
        ),
        Option(
            "sync",
            "Sync with AnkiWeb",
            "Automatically sync with AnkiWeb after each deck synchronization. Recommended "
            "for multi-device users.",
            accent="accent_success",
        ),
    )

    def __init__(self, parent: Any = None) -> None:
        super().__init__(get_ankiweb_sync_mode(), parent)

    def save(self, key: str) -> None:
        """Stores the mode."""
        set_ankiweb_sync_config(key)

    def _make_buttons(self) -> QHBoxLayout:
        self.test_button = QPushButton("Test Connection")
        self.test_button.setStyleSheet(primary_button_qss(self.colors))
        self.test_button.setAutoDefault(False)
        self.test_button.clicked.connect(self._test_connection)
        row = super()._make_buttons()
        row.insertWidget(0, self.test_button)
        return row

    def _test_connection(self) -> None:
        self.test_button.setText("Testing...")
        self.test_button.setEnabled(False)
        try:
            run_off_thread(
                check_ankiweb_connection, is_cancelled=lambda: not self.isVisible()
            )
        except OperationCancelled:
            pass  # The user closed the dialog.
        except Exception as e:
            StyledMessageBox.warning(
                self, "Connection Failed", "AnkiWeb could not be reached.", str(e)
            )
        else:
            self._show_login_state()
        finally:
            self.test_button.setText("Test Connection")
            self.test_button.setEnabled(True)

    def _show_login_state(self) -> None:
        if can_sync_ankiweb():
            StyledMessageBox.success(
                self,
                "Connection Successful",
                "AnkiWeb can be reached, and Anki is logged in.",
            )
        else:
            StyledMessageBox.warning(
                self,
                "Not Logged In",
                "AnkiWeb can be reached, but Anki is not logged in. Click 'Sync' in "
                "Anki's main window to log in.",
            )


def show_ankiweb_sync_config() -> bool:
    """Shows the dialog. Returns whether the user saved the settings."""
    return safe_exec_dialog(AnkiWebSyncConfigDialog(mw)) == DialogAccepted
