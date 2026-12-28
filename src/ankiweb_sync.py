"""Synchronizes with AnkiWeb after the spreadsheets were synchronized.

The add-on only presses Anki's own Sync button. Which side wins, conflicts and media are
all up to Anki.
"""

from .compat import mw
from .config_manager import get_ankiweb_sync_mode
from .styled_messages import StyledMessageBox

try:
    from .debug import add_debug_message
except ImportError:  # pragma: no cover - direct import
    from debug import add_debug_message

_LOGIN_PAGE = "https://ankiweb.net/account/login"
_TEST_TIMEOUT = 10


def can_sync_ankiweb() -> bool:
    """Checks that a profile is open and logged in to AnkiWeb."""
    return bool(mw and mw.col and mw.pm.sync_auth())


def execute_ankiweb_sync_if_configured() -> bool:
    """
    Starts an AnkiWeb sync if the user asked for one after each deck sync.

    Returns:
        True if it was started. It goes on in the background.
    """
    if get_ankiweb_sync_mode() != "sync":
        return False
    if not can_sync_ankiweb():
        # Pressing the button now would only open Anki's login window.
        StyledMessageBox.warning(
            mw,
            "AnkiWeb Not Configured",
            "Your decks were synchronized with Google Sheets, but not with AnkiWeb, "
            "because Anki is not logged in to AnkiWeb.\n\n"
            "Click 'Sync' in Anki's main window to log in, or turn this off in "
            "'Configure AnkiWeb Sync'.",
        )
        return False
    add_debug_message("Starting AnkiWeb sync", "ANKIWEB_SYNC")
    mw.on_sync_button_clicked()
    return True


def one_way_sync_warning(change: str = "Deleting note types") -> str:
    """
    Explains what a change does to the next AnkiWeb sync. For questions that are asked
    before it happens.

    Args:
        change: What the text begins with.

    Returns:
        The text, or "" if AnkiWeb is not used or that sync cannot merge anyway.
    """
    if not can_sync_ankiweb() or mw.col.schema_changed():
        return ""
    return (
        f"{change} keeps the next AnkiWeb sync from merging both sides: Anki will ask "
        f"which one to keep. If you also study on other devices, cancel, and synchronize "
        f"them with AnkiWeb first, then this computer, so that no reviews are lost."
    )


def one_way_sync_notice(
    schema_changed_before: bool, change: str = "The note types were changed"
) -> str:
    """
    Explains the question Anki is going to ask, if it can no longer merge the collection
    with the one on AnkiWeb.

    Args:
        schema_changed_before: ``col.schema_changed()`` before the add-on's changes.
        change: What the text begins with.

    Returns:
        The text, or "" if those changes made no difference, or AnkiWeb is not used.
    """
    if schema_changed_before or not can_sync_ankiweb() or not mw.col.schema_changed():
        return ""
    return (
        f"{change}, so the next AnkiWeb sync cannot merge both sides: Anki will ask which "
        f"one to keep. 'Upload to AnkiWeb' keeps what is on this computer. Reviews made on "
        f"other devices since the last AnkiWeb sync are lost with it."
    )


def check_ankiweb_connection() -> None:
    """
    Checks that AnkiWeb can be reached. Runs on a worker thread.

    Raises:
        Exception: It cannot.
    """
    from anki.httpclient import HttpClient

    with HttpClient() as client:
        client.timeout = _TEST_TIMEOUT
        client.get(_LOGIN_PAGE).raise_for_status()
