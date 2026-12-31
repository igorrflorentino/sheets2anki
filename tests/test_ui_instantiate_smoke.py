"""Construction-smoke for every Qt dialog.

Instantiating each dialog runs its full ``__init__`` with the real widgets of Qt and the
default settings, catching construction-time errors that the import-only smoke in
``test_ui_import_smoke.py`` cannot.
"""

import importlib

import pytest

DIALOGS = [
    ("add_deck_dialog", "AddDeckDialog"),
    ("ai_assistance_config_dialog", "AIAssistanceConfigDialog"),
    ("ankiweb_sync_config_dialog", "AnkiWebSyncConfigDialog"),
    ("backup_dialog", "BackupDialog"),
    ("debug_dialog", "DebugModeDialog"),
    ("deck_options_config_dialog", "DeckOptionsConfigDialog"),
    ("disconnect_dialog", "DisconnectDialog"),
    ("global_student_config_dialog", "GlobalStudentConfigDialog"),
    ("image_processor_config_dialog", "ImageProcessorConfigDialog"),
    ("sync_dialog", "SyncDialog"),
    ("timer_config_dialog", "TimerConfigDialog"),
]


@pytest.mark.unit
@pytest.mark.parametrize("module_name,class_name", DIALOGS)
def test_dialog_constructs(module_name, class_name):
    """Each dialog builds without raising (exercises __init__ + _setup_ui)."""
    module = importlib.import_module(f"src.ui.{module_name}")
    getattr(module, class_name)()
