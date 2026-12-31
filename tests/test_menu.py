"""The menu Tools → Sheets2Anki, and what happens when Anki loads the add-on."""

import importlib.util
import re
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from aqt.forms.main import Ui_MainWindow
from aqt.qt import QAction
from aqt.qt import QKeySequence
from aqt.qt import QMainWindow
from aqt.qt import QMenu
from aqt.qt import QTextEdit
from aqt.reviewer import Reviewer
from aqt.utils import aqt_data_path

from src import config_manager
from src import menu
from src.background import OperationCancelled
from src.meta_store import MetaStoreError
from src.sheet_url import RemoteDeckError

pytestmark = pytest.mark.integration

ADDON = Path(__file__).parent.parent


def shortcuts(widget) -> list[str]:
    keys = [action.shortcut().toString() for action in widget.findChildren(QAction)]
    return [key for key in keys if key]


def own_shortcuts() -> list[str]:
    return [a.shortcut().toString() for a in menu.create_menu().actions() if a.text()]


def test_actions():
    names = [action.text() for action in menu.create_menu().actions()]

    assert names == [
        "Add New Remote Deck",
        "Synchronize Remote Decks",
        "Disconnect a Remote Deck",
        "",
        "Configure Students Globally",
        "Configure Deck Options",
        "Configure AnkiWeb Sync",
        "Configure Timer",
        "Configure AI Assistance",
        "Configure Image Processor",
        "",
        "Remote Decks Backup",
        "Debug Mode",
        "Import Test Deck",
    ]


def test_released_versions_have_no_test_decks(monkeypatch):
    monkeypatch.setattr(menu, "IS_DEVELOPMENT_MODE", False)

    assert menu.create_menu().actions()[-1].text() == "Debug Mode"


def test_every_action_has_its_own_shortcut():
    keys = own_shortcuts()

    assert len(keys) == len(set(keys)) == 12
    assert all(re.fullmatch(r"Ctrl\+Shift\+[A-Z]", key) for key in keys)


def test_shortcuts_of_anki_still_work(mw, monkeypatch):
    # Regression: if two actions of a window have the same shortcut, Qt runs neither of
    # them. The add-on took away those of "Add-ons", "Import" and "Switch Profile".
    window = QMainWindow()
    Ui_MainWindow().setupUi(window)
    of_anki = shortcuts(window)
    assert "Ctrl+Shift+A" in of_anki
    # "Set Due Date" and others, while cards are studied
    monkeypatch.setattr(mw.pm, "default_answer_keys", (), raising=False)
    reviewer = MagicMock()
    while_studying = [
        QKeySequence(key).toString() for key, _ in Reviewer._shortcutKeys(reviewer)
    ]
    assert "Ctrl+Shift+D" in while_studying

    assert not set(own_shortcuts()) & {*of_anki, *while_studying}


def test_shortcuts_of_the_editor_still_work():
    # On a Mac, the menu of the main window can also be used while the window "Add" is
    # active, and its shortcuts come first.
    editor = Path(aqt_data_path(), "web", "js", "editor.js").read_text(encoding="utf-8")
    keys = set(re.findall(r"Control\+Shift\+([A-Z])\b", editor))
    assert {"C", "X"} <= keys

    # Newer versions of Anki show the history with "H", as this add-on always did.
    assert not {key[-1] for key in own_shortcuts()} & (keys - {"H"})


@pytest.mark.parametrize(
    "name, title",
    [
        ("Add New Remote Deck", "Add Remote Deck"),
        ("Synchronize Remote Decks", "Synchroniz"),
        ("Disconnect a Remote Deck", "Disconnect"),
        ("Configure Students Globally", "Students"),
        ("Configure Deck Options", "Deck Options"),
        ("Configure AnkiWeb Sync", "AnkiWeb"),
        ("Configure Timer", "Timer"),
        ("Configure AI Assistance", "AI Assistance"),
        ("Configure Image Processor", "Image Processor"),
        ("Remote Decks Backup", "Backup"),
        ("Debug Mode", "Debug"),
        ("Import Test Deck", "Import Test Deck"),
    ],
)
def test_action_opens_its_window(name, title, connect, dialogs, monkeypatch):
    asked = []
    monkeypatch.setattr(
        "src.deck_manager.QInputDialog.getItem",
        lambda _parent, title, *_: (asked.append(title), ("", False))[1],
    )
    connect()
    [action] = [a for a in menu.create_menu().actions() if a.text() == name]

    action.trigger()

    assert title in dialogs.texts[0] if dialogs.texts else title in asked[0]
    assert "unexpected error" not in dialogs.text


# =============================================================================
# ERRORS
# =============================================================================


def _raise(error):
    def action():
        raise error

    return action


@pytest.mark.parametrize("error", [MetaStoreError, RemoteDeckError])
def test_expected_error(error, dialogs):
    menu.run_action("Add", _raise(error("The file is damaged.")))

    assert "Add" in dialogs.text
    assert "The file is damaged." in dialogs.text
    assert "report" not in dialogs.text


def test_unexpected_error(dialogs):
    details = []

    def look(dialog):
        details.extend(edit.toPlainText() for edit in dialog.findChildren(QTextEdit))

    dialogs.answer(look)

    menu.run_action(
        "Synchronize",
        _raise(KeyError("https://docs.google.com/spreadsheets/d/abcdefgh123/edit")),
    )

    assert "unexpected error" in dialogs.text
    assert "https://github.com/igorrflorentino/sheets2anki/issues" in dialogs.text
    [traceback] = details
    assert "Traceback" in traceback
    assert "KeyError" in traceback
    # The details are meant for a public report.
    assert "abcdefgh123" not in traceback


def test_anki_was_closed(dialogs):
    menu.run_action("Synchronize", _raise(OperationCancelled()))

    assert dialogs.shown == []


# =============================================================================
# LOADING
# =============================================================================


def test_config_button(mw, js_hook, monkeypatch):
    menu.set_up("sheets2anki")
    [(addon, show)] = [c.args for c in mw.addonManager.setConfigAction.call_args_list]
    shown = []
    monkeypatch.setattr(QMenu, "popup", lambda menu, _pos: shown.append(menu.title()))

    result = show()

    assert addon == "sheets2anki"
    assert shown == ["Sheets2Anki"]
    # Anything else would make Anki show the settings as text, too.
    assert result is not False


def test_the_settings_are_repaired_first(mw, js_hook, addon_dir, damage_settings):
    """The version before this one had no copy of them."""
    copy = addon_dir / "user_files" / "meta.json.bak"
    config_manager.update_settings(timer_position="hidden")
    copy.unlink()

    menu.set_up("sheets2anki")
    assert copy.read_text() == (addon_dir / "meta.json").read_text()

    # This is what Anki leaves when it cannot read the file and turns the add-on on.
    (addon_dir / "meta.json").write_text('{"disabled": false}')
    menu.set_up("sheets2anki")
    assert config_manager.get_meta()["config"]["timer_position"] == "hidden"

    damage_settings()
    menu.set_up("sheets2anki")  # The menu must be there, to restore a backup.


def test_anki_loads_the_add_on(mw, js_hook, monkeypatch):
    # In Anki, the package has the name of its folder.
    name = "some_folder"
    spec = importlib.util.spec_from_file_location(
        name, ADDON / "__init__.py", submodule_search_locations=[str(ADDON)]
    )
    module = importlib.util.module_from_spec(spec)
    path = list(sys.path)
    monkeypatch.setitem(sys.modules, name, module)
    try:
        spec.loader.exec_module(module)

        assert [a.text() for a in mw.form.menuTools.actions()] == ["Sheets2Anki"]
        assert mw.addonManager.setConfigAction.call_args.args[0] == name
        [answer] = [f for f in js_hook._hooks if f.__module__.startswith(name)]
        web = MagicMock()
        answer((False, None), "sheets2anki_ai_help:x", SimpleNamespace(web=web))
        assert "turned off" in web.eval.call_args.args[0]
        # Regression: other add-ons got our old copies of libraries such as "bs4".
        assert sys.path == path
    finally:
        for loaded in [n for n in sys.modules if n.startswith(f"{name}.")]:
            del sys.modules[loaded]
