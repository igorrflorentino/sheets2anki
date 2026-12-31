"""Menu actions for connected decks: add, synchronize, disconnect.

Each one opens its dialog and carries out what the user chose there. Errors are left to
the caller (the menu), which reports them.
"""

import traceback
from functools import partial

from . import anki_ops
from .ankiweb_sync import one_way_sync_notice
from .background import run_off_thread
from .compat import QInputDialog
from .compat import mw
from .config_manager import disconnect_deck
from .config_manager import forget_deck
from .config_manager import get_deck_id
from .config_manager import get_deck_info
from .config_manager import get_remote_decks
from .debug import add_debug_message
from .deck_options import cleanup_orphaned_deck_option_groups
from .decks import check_note_types
from .decks import connect_deck
from .decks import current_name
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
    if deck_info := get_deck_info(url):
        local_name = current_name(mw.col, deck_info)
        StyledMessageBox.warning(
            mw,
            "Already Configured",
            f"This test deck is already configured as '{local_name}'.",
        )
        return
    title = run_off_thread(fetch_spreadsheet_title, url) or name
    connect_deck(mw.col, url, title, is_test_deck=True)
    syncDecks(selected_deck_urls=[url])


# =============================================================================
# DISCONNECTING
# =============================================================================


class _IncompleteDeletionError(Exception):
    """A deck was disconnected, but some of its local data is still there."""


def removeRemoteDeck() -> None:
    """Lets the user disconnect decks, and either keep or delete their local data."""
    # On another computer, one of the decks may have become that of another spreadsheet.
    check_note_types(mw.col)
    confirmed, urls, delete_local_data = show_disconnect_dialog(mw)
    if not confirmed or not urls:
        return

    had_schema_changes = mw.col.schema_changed()
    disconnected = []
    incomplete = []
    still_connected = []
    for name, url in _deepest_first(urls):
        try:
            _disconnect(url, delete_local_data)
            disconnected.append(name)
        except _IncompleteDeletionError as e:
            incomplete.append(f"{name}: {e}")
        except Exception as e:
            add_debug_message(traceback.format_exc(), "DECK_MANAGER")
            still_connected.append(f"{name}: {e}")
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
    if incomplete:
        StyledMessageBox.critical(
            mw,
            "Local Data Not Deleted",
            "These decks have been disconnected, but an error occurred while their "
            "local data was deleted. Delete what is left in Anki.",
            detailed_text="\n\n".join(incomplete),
        )
    if still_connected:
        StyledMessageBox.critical(
            mw,
            "Error Disconnecting Decks",
            "These decks are still connected, because an error occurred.",
            detailed_text="\n\n".join(still_connected),
        )


def _deepest_first(urls: list[str]) -> list[tuple[str, str]]:
    """
    Returns the names and links of decks.

    A deck inside of another one comes first. Otherwise that one would not be empty when
    it is its turn, and stay.
    """
    decks = get_remote_decks()
    named = [(current_name(mw.col, decks[get_deck_id(url)]), url) for url in urls]
    return sorted(named, key=lambda deck: deck[0].count("::"), reverse=True)


def _disconnect(url: str, delete_local_data: bool) -> None:
    """
    Disconnects a deck, and deletes the local data only it uses.

    Decks of other spreadsheets below it stay, and so do notes the user moved elsewhere.

    Raises:
        _IncompleteDeletionError: The deck is disconnected all the same.
        Exception: The deck is still connected, and nothing was deleted.
    """
    if not delete_local_data:
        disconnect_deck(url)
        return
    # Only a connected deck has an area and note types.
    area = own_area(mw.col, get_deck_id(url))
    note_types = DeckNoteTypes(mw.col, url, area)
    note_types.adopt_by_name(partial(anki_ops.hold_all_notes_of, mw.col, area))
    note_types.save()
    # Comes first: if the settings cannot be written, nothing must be deleted either.
    deck_key = disconnect_deck(url)
    try:
        _delete_local_data(deck_key, area, note_types.exclusive)
    except Exception as e:
        add_debug_message(traceback.format_exc(), "DECK_MANAGER")
        raise _IncompleteDeletionError(str(e)) from e


def _delete_local_data(deck_key: str, area: list[int], note_type_ids: set[int]) -> None:
    """Deletes the local data of a deck that was just disconnected, and forgets it."""
    notes = anki_ops.remove_decks(mw.col, area)
    gone = anki_ops.remove_unused_note_types(mw.col, note_type_ids)
    # What is remembered of the deck still tells which options group was its own.
    cleanup_orphaned_deck_option_groups()
    forget_deck(deck_key)
    add_debug_message(
        f"Deleted {notes} notes and {len(gone)} note types of {deck_key}",
        "DECK_MANAGER",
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
