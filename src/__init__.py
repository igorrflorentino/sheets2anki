"""
Sheets2Anki - Add-on for synchronizing Anki decks with Google Sheets spreadsheets

This package holds all of the add-on's logic. The functions below are its entry points,
used by the menu that the add-on's own ``__init__.py`` creates.
"""

from .debug import add_debug_message
from .debug import initialize_debug_log
from .deck_manager import addNewDeck
from .deck_manager import import_test_deck
from .deck_manager import removeRemoteDeck
from .deck_manager import syncDecksWithSelection
from .sync import syncDecks
from .ui.backup_dialog import show_backup_dialog
from .ui.debug_dialog import show_debug_mode_dialog

__all__ = [
    "addNewDeck",
    "import_test_deck",
    "removeRemoteDeck",
    "show_backup_dialog",
    "show_debug_mode_dialog",
    "syncDecks",
    "syncDecksWithSelection",
]

initialize_debug_log()
add_debug_message("🚀 Sheets2Anki addon loaded", "SYSTEM")
