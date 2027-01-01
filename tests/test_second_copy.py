"""The warning if two copies of the add-on are turned on: from AnkiWeb, and from a file."""

import json
from pathlib import Path

import pytest
from aqt import gui_hooks
from aqt.qt import QTimer
from aqt.utils import tr

from src import config_manager
from src import menu
from src import paths
from src import second_copy
from src.backup_system import create_backup
from src.backup_system import restore_settings

pytestmark = pytest.mark.integration

FROM_ANKIWEB = "271833721"
FROM_FILE = "sheets2anki"
MANIFEST = Path(__file__).parent.parent / "manifest.json"


def test_the_copies_are_those_in_the_manifest():
    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))

    assert manifest["package"] == FROM_FILE
    assert manifest["conflicts"] == [FROM_ANKIWEB]
    assert {FROM_FILE, FROM_ANKIWEB} == second_copy._COPIES


@pytest.fixture
def install(mw, js_hook, addon_manager):
    """Puts an add-on into Anki's folder: ``install(folder, **what_meta_json_has)``."""

    def install_add_on(folder_name: str, **meta) -> None:
        folder = Path(addon_manager.addonsFolder(folder_name))
        folder.mkdir()
        (folder / "__init__.py").touch()
        (folder / "meta.json").write_text(json.dumps(meta))

    yield install_add_on
    mw.setProperty(second_copy._WARNED, None)


@pytest.fixture
def both(install):
    """Both copies, with other settings."""
    decks = {"spreadsheet 1": {}, "spreadsheet 2": {}}
    install(FROM_ANKIWEB, name="Sheets2Anki Sync", human_version="3.1.1", decks=decks)
    install(FROM_FILE, name="Sheets2Anki", human_version="3.1.0", decks={})


def start_anki(wait_until, *copies: str) -> None:
    """Loads copies of this version, and opens a profile."""
    for name in copies:
        menu.set_up(name)
    open_profile(wait_until)


def open_profile(wait_until) -> None:
    done = []
    gui_hooks.profile_did_open()
    second_copy.mw.progress.single_shot(1, lambda: done.append(True))
    wait_until(lambda: done)


@pytest.mark.parametrize("own", [FROM_ANKIWEB, FROM_FILE])
def test_both_copies_are_on(col, both, dialogs, wait_until, own):
    """Anki leaves both on if the user turns one on again, or installs it again."""
    start_anki(wait_until, own)

    [text] = dialogs.texts
    assert "Two Copies of Sheets2Anki" in text
    assert (
        "• Sheets2Anki Sync (from AnkiWeb, folder 271833721, version 3.1.1, "
        "connected decks: 2)\n"
        "• Sheets2Anki (from a file, folder sheets2anki, version 3.1.0, "
        "connected decks: 0)\n"
    ) in text
    assert "Tools → Add-ons" in text
    assert f"'{tr.addons_view_files()}'" in text


def test_the_user_is_told_only_once(col, both, dialogs, wait_until):
    start_anki(wait_until, FROM_ANKIWEB, FROM_FILE)
    open_profile(wait_until)

    assert len(dialogs.texts) == 1


@pytest.mark.parametrize("off", [FROM_ANKIWEB, FROM_FILE])
def test_one_of_them_is_off(col, both, addon_manager, dialogs, wait_until, off):
    addon_manager.toggleEnabled(off, enable=False)

    start_anki(wait_until, *{FROM_ANKIWEB, FROM_FILE} - {off})

    assert dialogs.texts == []


@pytest.mark.parametrize(
    "supported", [{"min_point_version": 990000}, {"max_point_version": -240600}]
)
def test_one_of_them_is_for_another_anki(col, install, dialogs, wait_until, supported):
    """It is turned on, but Anki does not load it."""
    install(FROM_ANKIWEB, **supported)
    install(FROM_FILE)

    start_anki(wait_until, FROM_FILE)

    assert dialogs.texts == []


def test_other_add_ons_do_not_count(col, install, dialogs, wait_until):
    install(FROM_FILE)
    install("1871608121", name="Sheets2Anki")

    start_anki(wait_until, FROM_FILE)

    assert dialogs.texts == []


def test_a_linked_repository(col, install, dialogs, wait_until):
    """As ``docs/README.md`` describes it. Nothing is known about it, or about damage."""
    install("sheets2anki_dev")
    install(FROM_ANKIWEB)
    path = Path(second_copy.mw.addonManager.addonsFolder(FROM_ANKIWEB), "meta.json")
    path.write_text("{damaged")

    start_anki(wait_until, "sheets2anki_dev")

    assert "(from a file, folder sheets2anki_dev, connected decks: 0)" in dialogs.text
    assert "(from AnkiWeb, folder 271833721, connected decks: 0)" in dialogs.text


def test_not_while_anki_synchronizes(mw, col, both, dialogs, wait_until):
    """Anki may do so as soon as the profile is open, and shows its progress."""
    menu.set_up(FROM_FILE)
    mw.progress.start()
    waited = []
    gui_hooks.profile_did_open()
    QTimer.singleShot(250, lambda: waited.append(True))
    wait_until(lambda: waited)
    assert dialogs.texts == []

    mw.progress.finish()

    wait_until(lambda: dialogs.texts)


def test_a_backup_takes_the_settings_along(connect, study, tmp_path, monkeypatch):
    """This is how ``README.md`` describes it for users who change to the other copy."""
    row = ("1", "What?", "That")
    deck = connect()
    deck.sync(row)
    [note] = deck.notes().values()
    study(note, reviews=7)
    config_manager.update_settings(timer_position="hidden")
    create_backup(tmp_path / "backup.zip", with_deck=False)
    other_folder = tmp_path / FROM_ANKIWEB
    other_folder.mkdir()
    monkeypatch.setattr(paths, "addon_dir", lambda: str(other_folder))
    assert config_manager.get_remote_decks() == {}

    restore_settings(tmp_path / "backup.zip")

    assert config_manager.get_meta()["config"]["timer_position"] == "hidden"
    assert list(config_manager.get_remote_decks()) == [deck.key]
    stats = deck.sync(row)
    assert (stats.created, stats.updated, stats.deleted) == (0, 0, 0)
    [same] = deck.notes().values()
    assert (same.id, same.cards()[0].reps) == (note.id, 7)
