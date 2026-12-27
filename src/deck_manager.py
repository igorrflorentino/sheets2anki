"""Menu actions for connected decks: add, synchronize, disconnect.

Each one opens its dialog and carries out what the user chose there. Errors are left to
the caller (the menu), which reports them.
"""

import traceback

from . import anki_ops
from .ankiweb_sync import one_way_sync_notice
from .background import run_off_thread
from .compat import QInputDialog
from .compat import mw
from .config_manager import disconnect_deck
from .config_manager import get_deck_id
from .config_manager import get_deck_info
from .config_manager import get_deck_local_name
from .config_manager import unregister_note_types
from .debug import add_debug_message
from .deck_options import cleanup_orphaned_deck_option_groups
from .decks import connect_deck
from .decks import own_area
from .note_types import DeckNoteTypes
from .sheet_url import fetch_spreadsheet_title
from .styled_messages import StyledMessageBox
from .sync import syncDecks
from .templates_and_definitions import TEST_SHEETS_URLS
from .ui.add_deck_dialog import show_add_deck_dialog
from .ui.disconnect_dialog import show_disconnect_dialog
from .ui.sync_dialog import show_sync_dialog


def syncDecksWithSelection() -> None:
    """Lets the user choose decks, and synchronizes them."""
    confirmed, urls = show_sync_dialog(mw)
    if confirmed and urls:
        syncDecks(selected_deck_urls=urls)


def addNewDeck() -> None:
    """Lets the user connect a spreadsheet, and synchronizes it for the first time."""
    added, deck_info = show_add_deck_dialog(mw)
    if added and deck_info:
        syncDecks(selected_deck_urls=[deck_info["url"]])


def import_test_deck() -> None:
    """Connects one of the public test spreadsheets, and synchronizes it."""
    urls = dict(TEST_SHEETS_URLS)
    name, confirmed = QInputDialog.getItem(
        mw,
        "Import Test Deck",
        "Choose a test deck to import:",
        list(urls),
        0,
        False,
    )
    if not confirmed or name not in urls:
        return
    url = urls[name]
    if get_deck_info(url) is not None:
        StyledMessageBox.warning(
            mw,
            "Already Configured",
            f"This test deck is already configured as '{get_deck_local_name(url)}'.",
        )
        return
    title = run_off_thread(fetch_spreadsheet_title, url) or name
    connect_deck(mw.col, url, title, is_test_deck=True)
    syncDecks(selected_deck_urls=[url])


# =============================================================================
# DISCONNECTING
# =============================================================================


def removeRemoteDeck() -> None:
    """Lets the user disconnect decks, and either keep or delete their local data."""
    confirmed, urls, delete_local_data = show_disconnect_dialog(mw)
    if not confirmed or not urls:
        return

    had_schema_changes = mw.col.schema_changed()
    disconnected = []
    errors = []
    for url in urls:
        name = get_deck_local_name(url) or url
        try:
            if delete_local_data:
                _delete_local_data(url)
            disconnect_deck(url, remember=not delete_local_data)
            disconnected.append(name)
        except Exception as e:
            add_debug_message(traceback.format_exc(), "DECK_MANAGER")
            errors.append(f"{name}: {e}")
    if delete_local_data:
        mw.reset()

    if disconnected:
        message = _describe_disconnection(disconnected, delete_local_data)
        if notice := one_way_sync_notice(had_schema_changes):
            message += f"\n\n⚠️ {notice}"
        StyledMessageBox.success(
            mw,
            "Decks Disconnected",
            "Selected decks have been disconnected.",
            detailed_text=message,
        )
    if errors:
        StyledMessageBox.critical(
            mw,
            "Error Disconnecting Decks",
            "These decks are still connected, because an error occurred.",
            detailed_text="\n\n".join(errors),
        )


def _delete_local_data(url: str) -> None:
    """
    Deletes the local deck of a spreadsheet and the note types only it used.

    Decks of other spreadsheets below it stay, and so do notes the user moved elsewhere.
    """
    col = mw.col
    note_types = DeckNoteTypes(col, url)
    note_types.adopt_by_name()
    notes = anki_ops.remove_decks(col, own_area(col, get_deck_id(url)))
    gone = anki_ops.remove_unused_note_types(col, note_types.exclusive)
    unregister_note_types(gone)
    # Only while the deck is still connected is it known which options group was its own.
    cleanup_orphaned_deck_option_groups()
    add_debug_message(
        f"Deleted {notes} notes and {len(gone)} note types of {url}", "DECK_MANAGER"
    )


def _describe_disconnection(names: list[str], deleted: bool) -> str:
    listed = "\n".join(f"• {name}" for name in names)
    if deleted:
        return (
            f"Disconnected, and all local data deleted:\n{listed}\n\n"
            f"Deleted data:\n"
            f"• Local decks and subdecks\n"
            f"• All cards and notes in them\n"
            f"• Their note types, if nothing else uses them\n\n"
            f"To reconnect, you will need to add the spreadsheet again."
        )
    return (
        f"Disconnected from the spreadsheet:\n{listed}\n\n"
        f"The local decks remain in Anki and can be managed normally.\n"
        f"If you add the spreadsheet again, it continues with the same deck and its "
        f"review history."
    )
