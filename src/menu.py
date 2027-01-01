"""What the add-on puts into Anki: the menu Tools → Sheets2Anki and its shortcuts, the
Config button in Anki's list of add-ons, and the answers to the AI buttons of the cards.
"""

import traceback
from collections.abc import Callable
from typing import Any

from .ai_requests import on_js_message
from .background import OperationCancelled
from .compat import QAction
from .compat import QCursor
from .compat import QKeySequence
from .compat import QMenu
from .compat import gui_hooks
from .compat import mw
from .compat import qconnect
from .config_manager import check_meta
from .debug import add_debug_message
from .debug import redact
from .deck_manager import addNewDeck
from .deck_manager import import_test_deck
from .deck_manager import removeRemoteDeck
from .deck_manager import syncDecksWithSelection
from .meta_store import MetaStoreError
from .second_copy import watch_for_second_copy
from .sheet_url import RemoteDeckError
from .styled_messages import StyledMessageBox
from .templates_and_definitions import DEFAULT_PARENT_DECK_NAME
from .templates_and_definitions import IS_DEVELOPMENT_MODE
from .ui.ai_assistance_config_dialog import show_ai_assistance_config_dialog
from .ui.ankiweb_sync_config_dialog import show_ankiweb_sync_config
from .ui.backup_dialog import show_backup_dialog
from .ui.debug_dialog import show_debug_mode_dialog
from .ui.deck_options_config_dialog import show_deck_options_config_dialog
from .ui.global_student_config_dialog import show_global_student_config_dialog
from .ui.image_processor_config_dialog import show_image_processor_config
from .ui.timer_config_dialog import show_timer_config_dialog

REPORT_URL = "https://github.com/igorrflorentino/sheets2anki/issues"


def _menu_groups() -> list[list[tuple[str, str, Callable[[], Any]]]]:
    """
    Returns the actions of the menu, in groups: name, key and function.

    The shortcut is Ctrl+Shift and the key. A, D, I, N, P and Z are taken by Anki, and if
    two actions have the same shortcut, neither of them works. C, T, V and X belong to
    its editor: on a Mac, this menu can also be used while the window "Add" is active.
    """
    groups: list[list[tuple[str, str, Callable[[], Any]]]] = [
        [
            ("Add New Remote Deck", "R", addNewDeck),
            ("Synchronize Remote Decks", "S", syncDecksWithSelection),
            ("Disconnect a Remote Deck", "K", removeRemoteDeck),
        ],
        [
            (
                "Configure Students Globally",
                "G",
                lambda: show_global_student_config_dialog(mw),
            ),
            (
                "Configure Deck Options",
                "O",
                lambda: show_deck_options_config_dialog(mw),
            ),
            ("Configure AnkiWeb Sync", "W", show_ankiweb_sync_config),
            ("Configure Timer", "E", lambda: show_timer_config_dialog(mw)),
            (
                "Configure AI Assistance",
                "H",
                lambda: show_ai_assistance_config_dialog(mw),
            ),
            ("Configure Image Processor", "M", show_image_processor_config),
        ],
        [
            ("Remote Decks Backup", "B", show_backup_dialog),
            ("Debug Mode", "L", show_debug_mode_dialog),
        ],
    ]
    if IS_DEVELOPMENT_MODE:
        groups[-1].append(("Import Test Deck", "Y", import_test_deck))
    return groups


def run_action(name: str, function: Callable[[], Any]) -> None:
    """Runs an action of the menu, and explains what went wrong if it fails."""
    try:
        function()
    except OperationCancelled:
        pass  # Anki is closing.
    except (MetaStoreError, RemoteDeckError) as e:
        StyledMessageBox.critical(mw, name, str(e))
    except Exception as e:
        details = redact(traceback.format_exc())
        add_debug_message(details, "ERROR")
        StyledMessageBox.critical(
            mw,
            name,
            f"This did not work, because of an unexpected error:\n{e}\n\n"
            f"Please report it at {REPORT_URL}, with the details below.",
            details,
        )


def create_menu() -> QMenu:
    """Creates the menu of the add-on."""
    menu = QMenu(DEFAULT_PARENT_DECK_NAME, mw)
    for group in _menu_groups():
        if menu.actions():
            menu.addSeparator()
        for name, key, function in group:
            action = QAction(name, mw)
            action.setShortcut(QKeySequence(f"Ctrl+Shift+{key}"))
            qconnect(
                action.triggered,
                lambda *_, name=name, function=function: run_action(name, function),
            )
            menu.addAction(action)
    return menu


def set_up(addon: str) -> None:
    """
    Connects the add-on to Anki.

    Args:
        addon: Name of the add-on's package, which is the name of its folder.
    """
    check_meta()
    menu = create_menu()
    mw.form.menuTools.addMenu(menu)
    # The settings are more than the raw JSON Anki would show: some belong together, and
    # changing them has consequences for the cards.
    mw.addonManager.setConfigAction(addon, lambda: menu.popup(QCursor.pos()))
    gui_hooks.webview_did_receive_js_message.append(on_js_message)
    watch_for_second_copy(addon)
