"""Locations of the add-on's own files.

Every module that touches a file in the add-on folder resolves it here, so tests can
redirect all of them to a temporary folder by replacing ``addon_dir``.
"""

import os

DEBUG_LOG_NAME = "debug_sheets2anki.log"


def addon_dir() -> str:
    """Returns the add-on's root folder (the one holding ``__init__.py``)."""
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def meta_path() -> str:
    """Returns the path of ``meta.json`` (user settings and connected decks)."""
    return os.path.join(addon_dir(), "meta.json")


def meta_copy_path() -> str:
    """Returns the path of the copy of ``meta.json``."""
    # Anki keeps this folder when it updates the add-on, and nothing else.
    return os.path.join(addon_dir(), "user_files", "meta.json.bak")


def debug_log_path() -> str:
    """Returns the path of the debug log."""
    return os.path.join(addon_dir(), DEBUG_LOG_NAME)
