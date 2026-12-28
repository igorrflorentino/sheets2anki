"""Backups must contain everything they claim, and a restore must never lose data."""

import contextlib
import json
import os
import sqlite3
import time
import zipfile
from datetime import datetime
from pathlib import Path

import pytest
from anki.collection import Collection
from anki.exporting import AnkiPackageExporter

from src import anki_ops
from src import backup_system as bs
from src import config_manager as cm
from src import decks
from src import meta_store
from src.backup_system import BackupError
from src.deck_options import apply_automatic_deck_options_system
from src.note_types import card_types_with_api_key
from src.note_types import update_existing_note_type_templates

pytestmark = pytest.mark.integration

ROW = ("1", "Q?", "A!", "true", "Ana")


def edit_decks(path, change):
    """Calls ``change`` with the database in a backup of ``old_backup``."""
    package, collection = path.with_suffix(".edit"), path.with_suffix(".sqlite")
    with zipfile.ZipFile(path) as archive:
        package.write_bytes(archive.read(bs.DECK_FILE))
    with zipfile.ZipFile(package) as archive:
        collection.write_bytes(archive.read("collection.anki21"))
    with contextlib.closing(sqlite3.connect(collection)) as db, db:
        change(db)
    edit_zip(package, **{"collection.anki21": collection.read_bytes()})
    edit_zip(path, **{bs.DECK_FILE: package.read_bytes()})


@pytest.fixture
def folder(tmp_path):
    """The backup folder."""
    path = tmp_path / "backups"
    cm.set_auto_backup_config(directory=str(path))
    return path


@pytest.fixture
def deck(connect, students, study, folder):
    """A synchronized deck with a studied card."""
    students("Ana")
    connected = connect()
    connected.sync(ROW, ("2", "Q2?", "A2!", "true", "Ana"))
    study(connected.notes()["Ana_1"], interval=30, reviews=7)
    return connected


def files(folder):
    return sorted(path.name for path in folder.iterdir())


def state(col):
    """Everything a restore must bring back, except the ids of decks."""
    cards = col.db.all(
        "select n.id, n.guid, n.mid, n.flds, n.tags, c.id, c.ivl, c.reps, c.due, c.did "
        "from notes n join cards c on c.nid = n.id order by c.id"
    )
    return [[*card[:-1], col.decks.name(card[-1])] for card in cards]


def deck_names(col):
    """Returns the names of all decks but the root deck, which may be empty."""
    return {deck["name"] for deck in col.decks.all()} - {"Sheets2Anki"}


def parts_of_note_types(col):
    """Returns the names of all fields and card types, by the id of the note type."""
    return {
        note_type["id"]: [
            part["name"] for part in note_type["flds"] + note_type["tmpls"]
        ]
        for note_type in col.models.all()
    }


def old_backup(col, path, meta=None, **info):
    """
    Creates a complete backup the way version 3.0.3 did: with Anki's old exporter, only
    with the decks below the root deck, and with API keys.
    """
    exporter = AnkiPackageExporter(col)
    exporter.did = col.decks.id("Sheets2Anki")
    exporter.includeSched = True
    exporter.includeMedia = True
    package = path.with_suffix(".apkg")
    exporter.exportInto(str(package))
    info = {
        "version": "2.0",
        "created_at": datetime.now().isoformat(),
        "apkg_included": True,
        "config_only": False,
        **info,
    }
    with zipfile.ZipFile(path, "w") as archive:
        archive.write(package, bs.DECK_FILE)
        archive.writestr(bs.INFO_FILE, json.dumps(info))
        archive.writestr(bs.SETTINGS_FILE, json.dumps(meta or cm.get_meta()))
        archive.writestr("config/config.json", '{"config": {"debug": true}}')


def move_to_filtered_deck(col, search):
    """Studies some cards in a filtered deck, and returns its id."""
    deck_id = col.decks.new_filtered("Cram")
    config = col.decks.get(deck_id)
    config["terms"] = [[search, 100, 0]]
    col.decks.save(config)
    col.sched.rebuild_filtered_deck(deck_id)
    return deck_id


def edit_zip(path, **changes):
    """Rewrites members of a ZIP file. None removes one."""
    with zipfile.ZipFile(path) as archive:
        members = {name: archive.read(name) for name in archive.namelist()}
    for name, content in changes.items():
        members[name] = content
    with zipfile.ZipFile(path, "w") as archive:
        for name, content in members.items():
            if content is not None:
                archive.writestr(name, content)


class TestCreating:
    def test_a_simple_backup_has_only_settings(self, deck, tmp_path):
        path = tmp_path / "b.zip"

        assert bs.create_backup(path, with_deck=False) is False

        contents = bs.read_backup(path)
        assert not contents.has_deck
        assert contents.settings["decks"].keys() == {deck.key}
        assert contents.settings["students"]["enabled_students"] == ["Ana"]
        assert files(tmp_path / "addon") == ["meta.json", "user_files"]

    def test_a_complete_backup_has_the_decks(self, deck, tmp_path):
        assert bs.create_backup(tmp_path / "b.zip", with_deck=True) is True
        assert bs.read_backup(tmp_path / "b.zip").has_deck

    def test_there_may_be_no_decks_yet(self, col, tmp_path):
        assert bs.create_backup(tmp_path / "b.zip", with_deck=True) is False
        assert not bs.read_backup(tmp_path / "b.zip").has_deck

    @pytest.mark.parametrize("disconnected", [False, True])
    def test_a_deck_in_one_of_two_profiles(
        self, col, mw, deck, study, tmp_path, disconnected
    ):
        # Regression: only the deck of the last synchronization was known. In the other
        # profile, a complete backup had no decks, and said nothing.
        col.decks.rename(deck.deck_id, "Medicine::Bio")
        mw.col = Collection(str(tmp_path / "other.anki2"))
        other_id, _, _ = decks.ensure_local_deck(mw.col, deck.key)
        mw.col.close()
        mw.col = col
        if disconnected:
            cm.disconnect_deck(deck.url)
        before = state(col)

        assert bs.create_backup(tmp_path / "b.zip", with_deck=True)

        study(col.get_card(before[0][5]).note(), interval=1)
        bs.restore_backup(tmp_path / "b.zip")
        assert state(col) == before
        info = cm.get_known_decks()[deck.key]
        assert col.decks.name(info["local_deck_id"]) == "Medicine::Bio"
        assert other_id in info["other_deck_ids"]

    def test_api_keys_stay_out(self, deck, tmp_path):
        cm.set_ai_assistance_config(service="openai", api_key="sk-secret-1")
        cm.set_image_processor_config(imgbb_api_key="secret-2")

        bs.create_backup(tmp_path / "b.zip", with_deck=False)

        with zipfile.ZipFile(tmp_path / "b.zip") as archive:
            text = archive.read(bs.SETTINGS_FILE).decode()
        assert "secret-" not in text
        assert cm.get_ai_assistance_config()["api_key"] == "sk-secret-1"

    def test_data_of_anki_itself_stays_out(self, deck, tmp_path):
        cm.save_meta({**cm.get_meta(), "mod": 123, "disabled": False})

        bs.create_backup(tmp_path / "b.zip", with_deck=False)

        with zipfile.ZipFile(tmp_path / "b.zip") as archive:
            settings = json.loads(archive.read(bs.SETTINGS_FILE))
        assert settings.keys() == cm.DEFAULT_CONFIG.keys()

    def test_a_failed_export_is_not_a_backup(self, col, deck, tmp_path, monkeypatch):
        """It used to report success, and to write a file without the decks."""

        def fail(**_):
            raise OSError("No space left on device")

        monkeypatch.setattr(col, "export_anki_package", fail)

        with pytest.raises(OSError, match="No space left"):
            bs.create_backup(tmp_path / "b.zip", with_deck=True)
        assert not list(tmp_path.glob("b.*"))

    def test_a_failed_write_leaves_no_file(self, deck, tmp_path, monkeypatch):
        def fail(*_):
            raise OSError("disk full")

        monkeypatch.setattr(bs.os, "replace", fail)

        with pytest.raises(OSError, match="disk full"):
            bs.create_backup(tmp_path / "b.zip", with_deck=False)
        assert not list(tmp_path.glob("b.*"))

    def test_anki_must_be_ready(self, tmp_path):
        with pytest.raises(BackupError, match="not ready"):
            bs.create_backup(tmp_path / "b.zip", with_deck=False)


class TestAutomaticBackup:
    def test_turned_off(self, deck, folder):
        cm.set_auto_backup_config(enabled=False)

        assert bs.create_auto_backup() is None
        assert not folder.exists()

    @pytest.mark.parametrize("kind", ["simple", "complete"])
    def test_types(self, deck, folder, kind):
        cm.set_auto_backup_config(backup_type=kind)

        path = Path(bs.create_auto_backup())

        assert path.parent == folder
        name = "full" if kind == "complete" else "simple"
        assert path.name.startswith(f"sheets2anki_backup_auto_{name}_")
        assert bs.read_backup(path).has_deck == (kind == "complete")

    def test_the_oldest_ones_are_deleted(self, deck, folder):
        cm.set_auto_backup_config(max_files=2)
        folder.mkdir()
        others = ["sheets2anki_backup_manual_simple_1.zip", "photo.zip"]
        others.append("sheets2anki_backup_safety_full_1.zip")
        for age, name in enumerate(["old", "older", "oldest"], 1):
            path = folder / f"sheets2anki_backup_auto_simple_{name}.zip"
            path.touch()
            os.utime(path, (1000 - age, 1000 - age))
        for name in others:
            (folder / name).touch()

        new = Path(bs.create_auto_backup()).name

        assert files(folder) == sorted(
            [*others, "sheets2anki_backup_auto_simple_old.zip", new]
        )

    def test_the_new_one_is_never_deleted(self, deck, folder):
        """The clock may have been wrong when the others were made."""
        cm.set_auto_backup_config(max_files=2)
        folder.mkdir()
        for name in ("a", "b", "c"):
            path = folder / f"sheets2anki_backup_auto_simple_{name}.zip"
            path.touch()
            os.utime(path, (time.time() + 9999,) * 2)

        new = Path(bs.create_auto_backup())

        assert new.exists()
        assert len(files(folder)) == 2

    def test_a_locked_old_backup_does_not_matter(self, deck, folder, monkeypatch):
        cm.set_auto_backup_config(max_files=1)
        first = bs.create_auto_backup()
        os.utime(first, (1000, 1000))

        def locked(*_, **__):
            raise PermissionError("in use")

        monkeypatch.setattr(bs.Path, "unlink", locked)
        monkeypatch.setattr(bs, "create_backup", lambda path, _: path.touch())

        assert bs.create_auto_backup() != first
        assert len(files(folder)) == 2

    def test_an_old_backup_that_is_gone_does_not_matter(
        self, deck, folder, monkeypatch
    ):
        # Regression: a link to a deleted file made every automatic backup fail.
        gone = folder / "sheets2anki_backup_auto_simple_gone.zip"
        monkeypatch.setattr(bs.Path, "glob", lambda *_: [gone])

        assert Path(bs.create_auto_backup()).is_file()

    def test_a_folder_that_cannot_be_used_is_an_error(self, deck, tmp_path):
        """There used to be a silent fallback to another folder."""
        (tmp_path / "file").touch()
        cm.set_auto_backup_config(directory=str(tmp_path / "file" / "backups"))

        with pytest.raises(OSError):
            bs.create_auto_backup()

    def test_two_backups_in_the_same_second(self, deck, folder):
        paths = {bs.create_auto_backup() for _ in range(3)}

        assert len(paths) == 3


class TestFolderSummary:
    def test_an_empty_folder(self, folder, addon_dir):
        summary = bs.summarize_backup_folder()

        assert summary.backups == []
        assert summary.other_files == 0

    def test_backups_and_other_files(self, deck, folder):
        full, _ = bs.create_backup_in_folder(bs.MANUAL, with_deck=True)
        simple, _ = bs.create_backup_in_folder(bs.SAFETY, with_deck=False)
        os.utime(full, (2000, 2000))
        os.utime(simple, (1000, 1000))
        (folder / "notes.txt").write_text("mine")
        (folder / "sheets2anki_backup_auto_1.zip").write_text("damaged")
        with zipfile.ZipFile(folder / "sheets2anki_other.zip", "w") as archive:
            archive.writestr("x", "not a backup")
        (folder / "subfolder").mkdir()

        summary = bs.summarize_backup_folder()

        assert [str(b.path) for b in summary.backups] == [full, simple]
        assert summary.backups[0].created == datetime.fromtimestamp(2000)
        assert summary.other_files == 3
        assert summary.count(bs.MANUAL, True) == 1
        assert summary.count(bs.MANUAL, False) == 0
        assert summary.count(bs.SAFETY, False) == 1
        assert summary.size(bs.MANUAL) == os.path.getsize(full)
        assert summary.size(*bs.KINDS) == os.path.getsize(full) + os.path.getsize(
            simple
        )

    @pytest.mark.parametrize(
        ("size", "text"),
        [(0, "0.0 B"), (1536, "1.5 KB"), (5 * 1024**2, "5.0 MB"), (2**50, "1024.0 TB")],
    )
    def test_sizes(self, size, text):
        assert bs.format_size(size) == text


class TestDamagedFiles:
    @pytest.mark.parametrize(
        ("changes", "message"),
        [
            ({bs.INFO_FILE: None}, "not a Sheets2Anki backup"),
            ({bs.INFO_FILE: b"{damaged"}, "not a Sheets2Anki backup"),
            ({bs.INFO_FILE: b"[]"}, "not a Sheets2Anki backup"),
            ({bs.SETTINGS_FILE: None}, "not a Sheets2Anki backup"),
            ({bs.SETTINGS_FILE: b"[]"}, "not a Sheets2Anki backup"),
            ({bs.INFO_FILE: b'{"version": "1.0"}'}, "incompatible version"),
            ({bs.DECK_FILE: None}, "they are missing"),
        ],
    )
    def test_nothing_is_changed(self, col, deck, folder, tmp_path, changes, message):
        path = tmp_path / "b.zip"
        bs.create_backup(path, with_deck=True)
        edit_zip(path, **changes)
        before, meta = state(col), cm.get_meta()

        for restore in (bs.restore_backup, bs.restore_settings):
            with pytest.raises(BackupError, match=message):
                restore(path)

        assert state(col) == before
        assert cm.get_meta() == meta
        assert not folder.exists()

    def test_any_byte_may_be_damaged(self, col, tmp_path):
        # Regression: some of them kept the backup window from opening.
        path = tmp_path / "sheets2anki_backup.zip"
        bs.create_backup(path, with_deck=False)
        good = path.read_bytes()
        directory = good.rfind(b"PK\x01\x02")
        for position in [*range(40), *range(directory, len(good))]:
            damaged = bytearray(good)
            damaged[position] ^= 0xFF
            path.write_bytes(damaged)

            assert bs._describe(path) is None or bs._describe(path).size == len(good)
            with contextlib.suppress(BackupError):
                bs.read_backup(path)

    def test_no_zip_file(self, col, tmp_path):
        (tmp_path / "b.zip").write_text("something else")

        with pytest.raises(BackupError, match="not a Sheets2Anki backup"):
            bs.restore_backup(tmp_path / "b.zip")
        with pytest.raises(BackupError, match="cannot be read"):
            bs.restore_backup(tmp_path / "missing.zip")

    def test_a_deck_file_that_is_damaged(self, col, deck, tmp_path):
        path = tmp_path / "b.zip"
        bs.create_backup(path, with_deck=True)
        edit_zip(path, **{bs.DECK_FILE: b"PK damaged"})
        before, meta, deck_id = state(col), cm.get_meta(), deck.deck_id

        with pytest.raises(BackupError, match="cannot be imported"):
            bs.restore_backup(path)

        assert state(col) == before
        assert cm.get_meta() == meta
        assert anki_ops.own_deck(col, deck_id)
        assert deck.sync(ROW, ("2", "Q2?", "A2!", "true", "Ana")).unchanged == 2


class TestFullRestore:
    def test_everything_is_as_it_was(self, col, deck, study, folder, tmp_path):
        path = tmp_path / "b.zip"
        bs.create_backup(path, with_deck=True)
        before = state(col)
        notes = deck.notes()
        study(notes["Ana_1"], interval=1, reviews=99)
        deck.sync(("1", "changed", "A!", "true", "Ana"), ("3", "new", "n"))
        assert state(col) != before

        restored = bs.restore_backup(path)

        assert state(col) == before
        assert restored.kept_cards == 0
        assert deck.info["local_deck_name"] == "Sheets2Anki::Biology"
        assert deck.sync(ROW, ("2", "Q2?", "A2!", "true", "Ana")).unchanged == 2
        assert Path(restored.safety_backup).parent == folder
        assert bs.read_backup(restored.safety_backup).has_deck

    def test_the_safety_backup_brings_the_state_back(self, col, deck, study, tmp_path):
        path = tmp_path / "b.zip"
        bs.create_backup(path, with_deck=True)
        study(deck.notes()["Ana_1"], interval=200, reviews=50)
        latest = state(col)

        safety_backup = bs.restore_backup(path).safety_backup
        assert state(col) != latest
        bs.restore_backup(safety_backup)

        assert state(col) == latest

    @pytest.mark.parametrize("name", ["Sheets2Anki::Bio", "Medicine::Bio"])
    def test_a_deck_that_was_disconnected_since(self, col, deck, study, tmp_path, name):
        # Regression: outside of the root deck, it was connected again, but did not get its
        # review history back.
        path = tmp_path / "b.zip"
        col.decks.rename(deck.deck_id, name)
        bs.create_backup(path, with_deck=True)
        before = state(col)
        study(deck.notes()["Ana_1"], interval=200, reviews=50)
        cm.disconnect_deck(deck.url)
        latest = state(col)

        restored = bs.restore_backup(path)
        assert state(col) == before
        assert col.decks.name(deck.deck_id) == name

        bs.restore_backup(restored.safety_backup)
        assert state(col) == latest

    @pytest.mark.parametrize("old, new", [("Bio", "Biology"), ("Medicine::Bio", "Bio")])
    def test_a_deck_that_was_renamed_since(self, col, deck, study, tmp_path, old, new):
        # Regression: outside of the root deck, the one with the new name stayed, empty.
        path = tmp_path / "b.zip"
        col.decks.rename(deck.deck_id, old)
        bs.create_backup(path, with_deck=True)
        before = deck_names(col), state(col)
        study(deck.notes()["Ana_1"], interval=200, reviews=50)
        col.decks.rename(deck.deck_id, new)
        latest = deck_names(col) - {"Medicine"}, state(col)

        restored = bs.restore_backup(path)
        assert (deck_names(col), state(col)) == before

        bs.restore_backup(restored.safety_backup)
        assert (deck_names(col) - {"Medicine"}, state(col)) == latest

    def test_a_deck_without_cards_stays(self, col, deck, connect, tmp_path):
        empty = connect("SHEET2", "Physics")
        col.decks.rename(empty.deck_id, "Science::Physics")
        deck_id = empty.deck_id
        bs.create_backup(tmp_path / "b.zip", with_deck=True)
        before = deck_names(col), state(col)
        empty.sync(ROW)

        bs.restore_backup(tmp_path / "b.zip")

        assert (deck_names(col), state(col)) == before
        assert empty.deck_id == deck_id

    def test_a_deck_only_the_backup_knows(
        self, col, deck, study, damage_settings, tmp_path
    ):
        """The settings are damaged, or the add-on was installed again."""
        # Regression: outside of the root deck, the cards stayed as they were. And if the
        # deck had another name now, the spreadsheet got an empty one.
        path = tmp_path / "b.zip"
        col.decks.rename(deck.deck_id, "Medicine::Bio")
        bs.create_backup(path, with_deck=True)
        before = state(col)
        study(deck.notes()["Ana_1"], interval=200, reviews=50)
        col.decks.rename(deck.deck_id, "Medicine::Biology")
        latest = state(col)
        damage_settings()

        restored = bs.restore_backup(path)
        assert state(col) == before
        assert col.decks.name(deck.deck_id) == "Medicine::Bio"

        bs.restore_backup(restored.safety_backup)
        assert state(col) == latest
        assert col.decks.name(deck.deck_id) == "Medicine::Biology"

    @pytest.mark.parametrize("since_then", ["studied elsewhere", "disconnected"])
    def test_cards_the_addon_created_since(self, col, deck, tmp_path, since_then):
        """They do not stay next to those of the backup. The next sync creates them again."""
        bs.create_backup(tmp_path / "b.zip", with_deck=True)
        before = state(col)
        new = ("3", "new", "n", "true", "Ana")
        assert deck.sync(ROW, ("2", "Q2?", "A2!", "true", "Ana"), new).created == 1
        if since_then == "disconnected":
            cm.disconnect_deck(deck.url)
        else:
            move_to_filtered_deck(col, "deck:Sheets2Anki")

        restored = bs.restore_backup(tmp_path / "b.zip")

        assert (state(col), restored.kept_cards) == (before, 0)

    def test_a_deck_that_was_deleted_since(self, col, deck, add_basic, tmp_path):
        """The safety backup knows nothing of its cards, so it does not delete them."""
        path = tmp_path / "b.zip"
        add_basic("Sheets2Anki::Mine")
        col.decks.rename(deck.deck_id, "Medicine::Bio")
        bs.create_backup(path, with_deck=True)
        before = state(col)
        col.decks.remove([deck.deck_id])

        restored = bs.restore_backup(path)
        assert (state(col), restored.kept_cards) == (before, 0)

        # Regression: it did not count them.
        assert bs.restore_backup(restored.safety_backup).kept_cards == 2
        assert state(col) == before
        assert deck.sync(ROW, ("2", "Q2?", "A2!", "true", "Ana")).unchanged == 2

    def test_a_disconnected_deck(self, col, deck, connect, tmp_path):
        """Connected again, the spreadsheet goes on with the deck from the backup."""
        col.decks.rename(deck.deck_id, "My biology")
        cm.disconnect_deck(deck.url)
        bs.create_backup(tmp_path / "b.zip", with_deck=True)
        old_id = col.decks.id_for_name("My biology")
        anki_ops.remove_decks(col, anki_ops.deck_tree_ids(col, old_id))

        bs.restore_backup(tmp_path / "b.zip")

        assert connect().info["local_deck_name"] == "My biology"
        assert deck.deck_id != old_id
        assert deck.sync(ROW, ("2", "Q2?", "A2!", "true", "Ana")).unchanged == 2

    def test_the_options_group_was_replaced_since(self, col, deck, tmp_path):
        def options():
            return col.decks.config_dict_for_deck_id(deck.deck_id)

        apply_automatic_deck_options_system()
        group = options()
        group["new"]["perDay"] = 77
        col.decks.update_config(group)
        bs.create_backup(tmp_path / "b.zip", with_deck=True)
        col.decks.remove_config(group["id"])
        apply_automatic_deck_options_system()
        assert options()["new"]["perDay"] == 20

        # Regression: the next sync applied the new one again.
        bs.restore_backup(tmp_path / "b.zip")
        apply_automatic_deck_options_system()

        assert (options()["id"], options()["new"]["perDay"]) == (group["id"], 77)

    def test_a_backup_without_decks_deletes_nothing(self, col, deck, tmp_path, folder):
        """It used to delete the deck, and then report success."""
        path = tmp_path / "b.zip"
        bs.create_backup(path, with_deck=False)
        before = state(col)

        with pytest.raises(BackupError, match="only settings"):
            bs.restore_backup(path)

        assert state(col) == before
        assert not folder.exists()

    @pytest.mark.parametrize("step", ["_import_decks", "relink_local_decks"])
    def test_a_failure_half_way_changes_nothing(
        self, col, deck, study, tmp_path, monkeypatch, step
    ):
        path = tmp_path / "b.zip"
        bs.create_backup(path, with_deck=True)
        study(deck.notes()["Ana_1"], interval=77)
        cm.set_timer_position("hidden")
        before, meta = state(col), cm.get_meta()

        def fail(*_, **__):
            raise RuntimeError("something went wrong")

        monkeypatch.setattr(bs, step, fail)

        with pytest.raises(RuntimeError, match="something went wrong"):
            bs.restore_backup(path)

        assert state(col) == before
        assert cm.get_meta() == meta
        # Regression: these steps were undone already, and redoing them deleted all.
        assert not col.undo_status().undo
        assert not col.undo_status().redo
        assert deck.sync(ROW, ("2", "Q2?", "A2!", "true", "Ana")).unchanged == 2

    @pytest.mark.parametrize("restore", [bs.restore_backup, bs.restore_settings])
    def test_the_disk_becomes_full(self, col, deck, tmp_path, monkeypatch, restore):
        # Regression: putting the settings back needed space, too. So those of the backup
        # stayed, with the decks from before.
        path = tmp_path / "b.zip"
        bs.create_backup(path, with_deck=True)
        deck.sync(("1", "changed", "A!", "true", "Ana"))
        col.decks.rename(deck.deck_id, "Sheets2Anki::Renamed")
        cm.set_timer_position("hidden")
        before, meta = state(col), cm.get_meta()
        writes = []
        write = meta_store._write_atomic

        def full_disk(path, data):
            writes.append(path)
            if len(writes) > 2:  # the settings of the backup, and their copy
                raise OSError("No space left on device")
            write(path, data)

        monkeypatch.setattr(meta_store, "_write_atomic", full_disk)
        with pytest.raises(cm.MetaStoreError, match="No space left"):
            restore(path)

        assert len(writes) == 3
        assert (state(col), cm.get_meta()) == (before, meta)

    @pytest.mark.parametrize("restore", [bs.restore_backup, bs.restore_settings])
    def test_damaged_settings_stay_damaged_after_a_failure(
        self, deck, damage_settings, tmp_path, monkeypatch, restore
    ):
        # Regression: they became the defaults, as if no spreadsheet was connected.
        bs.create_backup(tmp_path / "b.zip", with_deck=True)
        damage_settings()

        def fail(*_):
            raise RuntimeError("something went wrong")

        monkeypatch.setattr(bs, "relink_local_decks", fail)
        with pytest.raises(RuntimeError, match="something went wrong"):
            restore(tmp_path / "b.zip")

        with pytest.raises(cm.MetaStoreError):
            cm.get_meta()

    def test_without_a_safety_backup_nothing_happens(self, col, deck, tmp_path):
        path = tmp_path / "b.zip"
        bs.create_backup(path, with_deck=True)
        (tmp_path / "file").touch()
        cm.set_auto_backup_config(directory=str(tmp_path / "file" / "x"))
        before = state(col)

        with pytest.raises(BackupError, match="Nothing was restored"):
            bs.restore_backup(path)

        assert state(col) == before

    def test_it_cannot_be_undone(self, col, deck, connect, tmp_path):
        """That would leave the settings of the backup with the decks from before."""
        path = tmp_path / "b.zip"
        bs.create_backup(path, with_deck=True)
        connect("SHEET2", "Physics").sync(ROW)
        cm.set_timer_position("hidden")  # so that the cards are changed at the end
        update_existing_note_type_templates(col)

        bs.restore_backup(path)

        assert not col.undo_status().undo

    @pytest.mark.parametrize("info", [{}, {"created_at": None}, {"created_at": "?"}])
    def test_cards_an_old_backup_left_out_stay(
        self, col, deck, connect, study, tmp_path, info
    ):
        # Regression: they were deleted, because the backup claims to have everything.
        moved = connect("SHEET2", "Physics")
        moved.sync(ROW)
        study(moved.notes()["Ana_1"], interval=365, reviews=50)
        col.decks.rename(col.decks.get(moved.deck_id), "Medicine::Physics")
        in_filtered_deck = deck.notes()["Ana_1"].cards()[0].id
        cram = move_to_filtered_deck(col, f"cid:{in_filtered_deck}")
        old_backup(col, tmp_path / "old.zip", **info)
        study(deck.notes()["Ana_2"], interval=3)
        col.decks.remove([cram])
        before = {row[5]: row for row in state(col)}

        restored = bs.restore_backup(tmp_path / "old.zip")

        after = {row[5]: row for row in state(col)}
        assert restored.kept_cards == 2
        assert after.keys() == before.keys()
        assert after[in_filtered_deck] == before[in_filtered_deck]
        (card,) = moved.notes()["Ana_1"].cards()
        assert after[card.id] == before[card.id]
        # The one that is in the backup is what it was then.
        assert deck.notes()["Ana_2"].cards()[0].ivl == 0
        for connected in (deck, moved):
            rows = [ROW, ("2", "Q2?", "A2!", "true", "Ana")][: len(connected.notes())]
            assert connected.sync(*rows).unchanged == len(rows)

    @pytest.mark.parametrize("own_deck", ["Sheets2Anki::Mine", "Sheets2Anki::Biology"])
    def test_cards_of_the_user_since_then_stay(
        self, col, deck, add_basic, study, tmp_path, own_deck
    ):
        bs.create_backup(tmp_path / "b.zip", with_deck=True)
        before = state(col)
        card = study(add_basic(own_deck), interval=44)
        deck.sync(("1", "changed", "A!", "true", "Ana"), ("3", "new", "n"))

        restored = bs.restore_backup(tmp_path / "b.zip")

        assert restored.kept_cards == 1
        assert col.get_card(card.id).ivl == 44
        assert col.decks.name(col.get_card(card.id).did) == own_deck
        assert [row for row in state(col) if row[5] != card.id] == before

    @pytest.mark.parametrize("fails", [False, True])
    def test_note_types_are_read_again(self, col, deck, tmp_path, monkeypatch, fails):
        # Regression: Anki kept using those it had read before the import.
        (note_type_id,) = [int(i) for i in deck.info["note_types"]]

        def font_size():
            return col.models.get(note_type_id)["flds"][0]["size"]

        def make_newer(db):
            """Anki only replaces note types that are older."""
            note_types = json.loads(db.execute("select models from col").fetchone()[0])
            note_types[str(note_type_id)]["mod"] += 1000
            note_types[str(note_type_id)]["flds"][0]["size"] = 77
            db.execute("update col set models = ?", (json.dumps(note_types),))

        def fail(*_):
            assert font_size() == 77
            raise RuntimeError("something went wrong")

        old_backup(col, tmp_path / "old.zip")
        edit_decks(tmp_path / "old.zip", make_newer)
        if fails:
            monkeypatch.setattr(bs, "relink_local_decks", fail)
        size = font_size()

        with contextlib.suppress(RuntimeError):
            bs.restore_backup(tmp_path / "old.zip")

        assert font_size() == (size if fails else 77)

    def test_a_note_type_without_an_id(self, col, deck, tmp_path):
        """The user renamed the field."""
        bs.create_backup(tmp_path / "b.zip", with_deck=True)
        note_type = deck.notes()["Ana_1"].note_type()
        [field] = [f for f in note_type["flds"] if f["name"] == "ID"]
        col.models.rename_field(note_type, field, "Key")
        col.models.update_dict(note_type)
        before = state(col)

        restored = bs.restore_backup(tmp_path / "b.zip")

        assert (state(col), restored.kept_cards) == (before, 0)

    def test_a_deck_that_was_created_again(self, col, deck, study, tmp_path):
        """
        Its cards have other ids than those in the backup, and may be older than it. This
        is also what a backup from another computer looks like.
        """
        rows = (ROW, ("5", "{{c1::a}} and {{c2::b}}", "", "true", "Ana"))
        deck.sync(*rows)
        bs.create_backup(tmp_path / "old.zip", with_deck=True)
        old = state(col)
        col.decks.remove([deck.deck_id])
        decks.ensure_local_deck(col, deck.key)
        assert deck.sync(*rows).created == 2
        study(deck.notes()["Ana_5"], interval=5)
        new = state(col)
        assert {row[5] for row in old}.isdisjoint(row[5] for row in new)

        restored = bs.restore_backup(tmp_path / "old.zip")
        assert (state(col), restored.kept_cards) == (old, 0)

        restored = bs.restore_backup(restored.safety_backup)
        assert (state(col), restored.kept_cards) == (new, 0)
        assert deck.sync(*rows).unchanged == 2

    def test_notes_that_are_not_from_a_spreadsheet_stay(self, col, deck, tmp_path):
        """The user added them by hand, with a note type of the add-on."""
        bs.create_backup(tmp_path / "b.zip", with_deck=True)
        note = col.new_note(deck.notes()["Ana_1"].note_type())
        note["QUESTION"] = "mine"
        col.add_note(note, col.decks.id("Sheets2Anki::Biology"))

        assert bs.restore_backup(tmp_path / "b.zip").kept_cards == 1

        assert col.get_note(note.id)["QUESTION"] == "mine"

    def test_cards_of_the_user_next_to_a_moved_deck_are_not_touched(
        self, col, deck, add_basic, study, tmp_path
    ):
        # Regression: a restore deleted everything the user had added below it.
        col.decks.rename(col.decks.get(deck.deck_id), "Medicine::Biology")
        old = study(add_basic("Medicine::Biology::Mine"), interval=44)
        bs.create_backup(tmp_path / "b.zip", with_deck=True)
        study(old.note(), interval=55)
        new = add_basic("Medicine::Biology::Mine", "newer").cards()[0]
        study(deck.notes()["Ana_1"], interval=1)

        restored = bs.restore_backup(tmp_path / "b.zip")

        assert restored.kept_cards == 0
        assert col.get_card(old.id).ivl == 55
        assert col.decks.name(col.get_card(new.id).did) == "Medicine::Biology::Mine"
        assert deck.notes()["Ana_1"].cards()[0].ivl == 30

    def test_if_those_cards_cannot_stay_nothing_is_restored(
        self, col, deck, add_basic, tmp_path, monkeypatch
    ):
        bs.create_backup(tmp_path / "b.zip", with_deck=True)
        add_basic("Sheets2Anki::Mine")
        before = state(col)
        remove_decks = anki_ops.remove_decks
        monkeypatch.setattr(
            anki_ops, "remove_decks", lambda col, ids, _: remove_decks(col, ids)
        )

        with pytest.raises(BackupError, match=r"1 card\(s\) .* would be lost"):
            bs.restore_backup(tmp_path / "b.zip")

        assert state(col) == before

    @pytest.mark.parametrize("has_other_type", [False, True])
    def test_part_of_a_note_may_be_missing(
        self, col, deck, study, tmp_path, has_other_type
    ):
        deck.sync(("5", "{{c1::a}} and {{c2::b}}", "", "true", "Ana"))
        first, second = deck.notes()["Ana_5"].cards()
        study(first.note(), interval=20)
        col.db.execute("update notes set mod = 1000")
        old_backup(col, tmp_path / "old.zip")
        # As some versions of Anki did when the card was in a filtered deck.
        delete = f"delete from cards where id = {first.id}"
        edit_decks(tmp_path / "old.zip", lambda db: db.execute(delete))
        deck.sync(("5", "{{c1::a}} and {{c2::changed}}", "", "true", "Ana"))
        if has_other_type:  # Then Anki does not import the other card, either.
            own_type = col.models.copy(first.note_type())
            col.db.execute(
                "update notes set mid = ? where id = ?", own_type["id"], first.nid
            )
        else:
            own_type = first.note_type()
        note_types = parts_of_note_types(col)
        col.db.execute("update notes set mod = 2000")

        restored = bs.restore_backup(tmp_path / "old.zip")

        assert restored.kept_cards == (2 if has_other_type else 1)
        note = deck.notes()["Ana_5"]
        assert [card.id for card in note.cards()] == [first.id, second.id]
        assert note.cards()[0].ivl == 20
        content, changed_at = ("changed", 2000) if has_other_type else ("b", 1000)
        assert note["QUESTION"] == f"{{{{c1::a}}}} and {{{{c2::{content}}}}}"
        assert note.mod == changed_at
        assert note.mid == own_type["id"]
        assert parts_of_note_types(col) == note_types

    @pytest.mark.parametrize("parent", ["Sheets2Anki", "Sheets2Anki::Biology"])
    def test_the_default_deck_below_the_root_deck(
        self, col, deck, study, add_basic, tmp_path, parent
    ):
        in_it, below_it = add_basic("Default"), add_basic("Default::Mine")
        study(in_it, interval=200)
        col.decks.id("Default::Empty")
        col.decks.reparent([1], col.decks.id(parent))
        path = tmp_path / "b.zip"
        bs.create_backup(path, with_deck=True)
        before = state(col)
        since = add_basic(f"{parent}::Default", "since then")
        study(in_it, interval=1)

        bs.restore_backup(path)

        assert [row for row in state(col) if row[5] != since.cards()[0].id] == before
        assert col.decks.name(1) == f"{parent}::Default"
        assert {in_it.cards()[0].did, since.cards()[0].did} == {1}
        assert col.decks.name(below_it.cards()[0].did) == f"{parent}::Default::Mine"
        assert deck.sync(ROW, ("2", "Q2?", "A2!", "true", "Ana")).unchanged == 2

    def test_other_decks_of_the_user_are_not_touched(
        self, col, deck, add_basic, study, tmp_path
    ):
        path = tmp_path / "b.zip"
        kept = add_basic("Medicine", "mine")
        study(kept, interval=44)
        bs.create_backup(path, with_deck=True)
        study(kept, interval=55)

        bs.restore_backup(path)

        assert kept.cards()[0].ivl == 55

    def test_decks_the_user_moved_are_included(self, col, deck, study, tmp_path):
        """Only the decks below "Sheets2Anki" used to be in the backup."""
        col.decks.rename(col.decks.get(deck.deck_id), "Medicine::Bio")
        path = tmp_path / "b.zip"
        bs.create_backup(path, with_deck=True)
        before = state(col)
        study(deck.notes()["Ana_1"], interval=1)

        bs.restore_backup(path)

        assert state(col) == before
        assert deck.info["local_deck_name"] == "Medicine::Bio"
        assert col.decks.name(deck.deck_id) == "Medicine::Bio"

    def test_on_another_computer(self, col, deck, connect, tmp_path):
        """There, nothing exists yet, and Anki assigns new ids to the decks."""
        path = tmp_path / "b.zip"
        bs.create_backup(path, with_deck=True)
        before = state(col)
        anki_ops.remove_decks(col, decks.own_area(col, deck.key))
        anki_ops.remove_unused_note_types(col, cm.get_deck_note_type_ids(deck.url))
        cm.save_meta({"decks": {}})

        bs.restore_backup(path)

        assert state(col) == before
        assert deck.sync(ROW, ("2", "Q2?", "A2!", "true", "Ana")).unchanged == 2

    def test_cards_the_user_moved_away_meanwhile(
        self, col, deck, add_basic, study, tmp_path
    ):
        """They are in no deck that is replaced, so the notes stay exactly as they are."""
        path = tmp_path / "b.zip"
        own = add_basic("Sheets2Anki::Mine")
        bs.create_backup(path, with_deck=True)
        notes = [deck.notes()["Ana_1"], own]
        for note in notes:
            col.set_deck([note.cards()[0].id], col.decks.id("Mine"))
            study(note, interval=99)
            note.fields[1] = "changed"
            note.tags = ["mine"]
            col.update_note(note)
        before = {row[5]: row for row in state(col)}
        times = "select id, mod from notes where tags = ' mine '"
        changed_at = col.db.all(times)

        bs.restore_backup(path)

        # Regression: they got their old content back. The safety backup did not have the
        # new one, because it did not have these cards.
        assert col.note_count() == 3
        after = {row[5]: row for row in state(col)}
        for card in (notes[0].cards()[0].id, notes[1].cards()[0].id):
            assert after[card] == before[card]
        assert col.db.all(times) == changed_at

    def test_one_card_of_a_note_moved_away(self, col, deck, study, tmp_path):
        """The other one is replaced, and it has to fit the content of the note."""
        path = tmp_path / "b.zip"
        deck.sync(ROW, ("5", "{{c1::a}} and {{c2::b}}", "", "true", "Ana"))
        first, second = deck.notes()["Ana_5"].cards()
        study(first.note(), interval=20)
        bs.create_backup(path, with_deck=True)
        col.set_deck([first.id], col.decks.id("Mine"))
        deck.sync(ROW, ("5", "{{c1::changed}}", "", "true", "Ana"))
        study(first.note(), interval=99)
        col.remove_cards_and_orphaned_notes([second.id])
        latest = state(col)

        restored = bs.restore_backup(path)

        note = deck.notes()["Ana_5"]
        assert [(c.id, c.ivl) for c in note.cards()] == [(first.id, 99), (second.id, 0)]
        assert col.decks.name(note.cards()[0].did) == "Mine"

        bs.restore_backup(restored.safety_backup)
        assert [row for row in state(col) if row[5] != second.id] == latest

    def test_a_question_became_a_cloze(self, col, deck, tmp_path):
        # Regression: if its card was in another deck, Anki could not merge the two note
        # types, and the backup was refused.
        path = tmp_path / "b.zip"
        bs.create_backup(path, with_deck=True)
        before = state(col)
        [card] = deck.notes()["Ana_2"].cards()
        col.set_deck([card.id], col.decks.id("Exam"))
        cloze_row = ("2", "{{c1::Q2}}?", "A2!", "true", "Ana")
        deck.sync(("1", "changed", "A!", "true", "Ana"), cloze_row)
        [cloze] = [row for row in state(col) if row[5] == card.id]
        assert cloze[2] != before[1][2]

        assert bs.restore_backup(path).kept_cards == 0

        assert state(col) == [before[0], cloze]
        assert deck.sync(ROW, cloze_row).unchanged == 2

    @pytest.mark.parametrize("deleted_since", [False, True])
    def test_cards_in_a_filtered_deck(self, col, deck, tmp_path, deleted_since):
        cram = move_to_filtered_deck(col, "deck:Sheets2Anki")
        path = tmp_path / "b.zip"
        bs.create_backup(path, with_deck=True)
        before = state(col)
        if deleted_since:
            col.decks.remove([cram])

        bs.restore_backup(path)

        assert state(col) == before
        cards = [card for note in deck.notes().values() for card in note.cards()]
        homes = {col.decks.name(card.odid) for card in cards}
        assert len(cards) == 2
        assert all(name.startswith("Sheets2Anki::Biology::Ana") for name in homes)

    def test_note_types_that_changed_since_are_not_duplicated(
        self, col, deck, tmp_path
    ):
        path = tmp_path / "b.zip"
        bs.create_backup(path, with_deck=True)
        note_type = col.models.get(deck.notes()["Ana_1"].mid)
        col.models.add_field(note_type, col.models.new_field("Added later"))
        note_type["tmpls"][0]["qfmt"] += "<!-- newer -->"
        col.models.update_dict(note_type)
        count = len(col.models.all_names_and_ids())

        bs.restore_backup(path)

        assert len(col.models.all_names_and_ids()) == count
        assert deck.sync(ROW, ("2", "Q2?", "A2!", "true", "Ana")).unchanged == 2

    def test_a_backup_of_an_older_version(self, col, deck, study, tmp_path):
        meta = cm.get_meta()
        del meta["config"]["ai_assistance_api_keys"]
        meta["config"]["ai_assistance_api_key"] = "old key"
        old_backup(col, tmp_path / "old.zip", meta)
        before = [row[:3] + row[5:8] for row in state(col)]
        study(deck.notes()["Ana_1"], interval=1)

        bs.restore_backup(tmp_path / "old.zip")

        assert [row[:3] + row[5:8] for row in state(col)] == before
        assert cm.get_ai_assistance_config()["api_key"] == "old key"
        assert not (tmp_path / "addon" / "config.json").exists()


class TestConnectedSince:
    """The backup knows nothing of a spreadsheet that was connected later."""

    @pytest.fixture
    def path(self, deck, tmp_path):
        bs.create_backup(tmp_path / "b.zip", with_deck=True)
        return tmp_path / "b.zip"

    @pytest.fixture
    def later(self, path, connect, study):
        later = connect("SHEET2", "Physics")
        later.sync(ROW)
        study(later.notes()["Ana_1"], interval=99, reviews=9)
        return later

    @pytest.mark.parametrize("restore", [bs.restore_backup, bs.restore_settings])
    @pytest.mark.parametrize("name", ["Sheets2Anki::Physics", "Mine::Physics"])
    def test_it_stays(self, col, deck, later, path, name, restore):
        # Regression: a full restore disconnected it, and deleted its cards if they were
        # below the root deck. The question before promised something else.
        col.decks.rename(later.deck_id, name)
        before = state(col)

        restore(path)

        assert state(col) == before
        assert cm.get_remote_decks().keys() == {deck.key, later.key}
        assert col.decks.name(later.deck_id) == name
        assert later.sync(ROW).unchanged == 1

    @pytest.mark.parametrize("restore", [bs.restore_backup, bs.restore_settings])
    def test_it_stays_disconnected(self, col, deck, connect, later, path, restore):
        cm.disconnect_deck(later.url)
        before = state(col)

        restore(path)

        assert state(col) == before
        assert cm.get_remote_decks().keys() == {deck.key}
        assert connect("SHEET2", "Physics").sync(ROW).unchanged == 1

    def test_it_has_the_name_of_a_deck_in_the_backup(
        self, col, deck, add_basic, later, path
    ):
        """Anki would put the cards of both into the same deck."""
        add_basic("Sheets2Anki::Biology_2")
        before = state(col)
        for connected, name in ((deck, "Biology old"), (later, "Biology")):
            col.decks.rename(connected.deck_id, f"Sheets2Anki::{name}")
            decks.ensure_local_deck(col, connected.key)

        bs.restore_backup(path)

        assert deck.info["local_deck_name"] == "Sheets2Anki::Biology"
        assert later.info["local_deck_name"] == "Sheets2Anki::Biology_3"
        for connected in (deck, later):
            area = decks.own_area(col, connected.key)
            assert set(anki_ops.note_ids_in_decks(col, area)) == {
                note.id for note in connected.notes().values()
            }
        assert [row[:9] for row in state(col)] == [row[:9] for row in before]

    def test_connected_again_since(self, col, connect, deck, tmp_path):
        """In the backup it is disconnected, and had another name and note type."""
        cm.disconnect_deck(deck.url)
        path = tmp_path / "disconnected.zip"
        bs.create_backup(path, with_deck=True)
        before = state(col)
        old_note_types = cm.get_known_decks()[deck.key]["note_types"]
        anki_ops.remove_decks(col, decks.own_area(col, deck.key))
        anki_ops.remove_unused_note_types(col, old_note_types)
        cm.disconnect_deck(deck.url, remember=False)
        again = connect(deck.key, "Life")
        again.sync(ROW)
        [new_note_type] = again.info["note_types"]

        bs.restore_backup(path)

        # Its new card stays, as those of every spreadsheet that was connected since.
        assert [row for row in state(col) if str(row[2]) != new_note_type] == before
        assert again.info["note_types"].keys() == {new_note_type, *old_note_types}
        assert again.info["local_deck_name"] == "Sheets2Anki::Biology"

    def test_a_deck_that_did_not_exist(self, col, deck, connect, later, tmp_path):
        """It must not get the deck of another spreadsheet that has its old name."""
        path = tmp_path / "new.zip"
        col.decks.remove([deck.deck_id])
        cm.disconnect_deck(deck.url)
        col.decks.rename(later.deck_id, "Sheets2Anki::Biology")
        bs.create_backup(path, with_deck=True)

        bs.restore_backup(path)

        assert decks.local_deck_ids(col) == {later.key: later.deck_id}
        assert deck_name(col, later) == "Sheets2Anki::Biology"


def deck_name(col, connected):
    return col.decks.name(connected.deck_id)


class TestAppliedToTheCards:
    """The cards have the settings of the backup at once, not after the next sync."""

    KEY = "SECRET-old"

    @staticmethod
    def turn_on(col, key=KEY):
        cm.set_ai_assistance_config(
            enabled=True, mobile_enabled=True, service="gemini", api_key=key, model="m"
        )
        update_existing_note_type_templates(col)

    @staticmethod
    def turn_off(col):
        cm.set_ai_assistance_config(mobile_enabled=False)
        update_existing_note_type_templates(col)

    @pytest.fixture(params=[bs.restore_backup, bs.restore_settings])
    def restore(self, request):
        return request.param

    def test_the_timer(self, col, deck, tmp_path, restore):
        def has_timer():
            (note_type_id,) = deck.info["note_types"]
            [template] = col.models.get(int(note_type_id))["tmpls"]
            return "sheets2anki-timer" in template["qfmt"]

        bs.create_backup(tmp_path / "b.zip", with_deck=True)
        cm.set_timer_position("hidden")
        update_existing_note_type_templates(col)
        assert not has_timer()

        restored = restore(tmp_path / "b.zip")

        assert has_timer()
        assert (restored.problems, restored.lacks_mobile_support) == ((), False)

    @pytest.mark.parametrize("has_key", [False, True])
    def test_a_backup_does_not_put_the_key_into_the_cards_again(
        self, col, deck, tmp_path, restore, has_key
    ):
        # Regression: it turned mobile support on again, without a word.
        self.turn_on(col)
        bs.create_backup(tmp_path / "b.zip", with_deck=True)
        self.turn_off(col)
        cm.set_ai_assistance_config(api_key="SECRET-new" if has_key else "")

        restored = restore(tmp_path / "b.zip")

        assert restored.lacks_mobile_support == has_key
        # Without a key there is nothing to protect. This may be a new computer.
        assert cm.get_ai_assistance_config()["mobile_enabled"] != has_key
        assert card_types_with_api_key(col) == []

    def test_mobile_support_that_is_on_stays_on(self, col, deck, tmp_path, restore):
        self.turn_on(col)
        bs.create_backup(tmp_path / "b.zip", with_deck=True)
        self.turn_on(col, "SECRET-new")

        assert not restore(tmp_path / "b.zip").lacks_mobile_support

        assert cm.get_ai_assistance_config()["mobile_enabled"]
        assert len(card_types_with_api_key(col)) == 1
        assert card_types_with_api_key(col, other_than="SECRET-new") == []

    @pytest.mark.parametrize("on_another_computer", [False, True])
    def test_a_key_that_is_only_in_the_cards_of_the_backup(
        self, col, mw, deck, tmp_path, on_another_computer
    ):
        # Regression: version 3.0.3 removed it with the next sync only. Restoring such a
        # backup brought the key back into the cards although mobile support was off.
        self.turn_on(col)
        cm.set_ai_assistance_config(mobile_enabled=False)
        old_backup(col, tmp_path / "old.zip")
        update_existing_note_type_templates(col)
        if on_another_computer:
            mw.col = Collection(str(tmp_path / "other.anki2"))

        restored = bs.restore_backup(tmp_path / "old.zip")

        assert len(state(mw.col)) == 2
        assert card_types_with_api_key(mw.col) == []
        assert not restored.lacks_mobile_support
        assert not mw.col.undo_status().undo
        if on_another_computer:
            mw.col.close()

    def test_a_note_type_that_lacks_a_field(self, col, deck, tmp_path, restore):
        """Adding one forces a one-way sync with AnkiWeb. The next sync asks before."""
        note_type = deck.notes()["Ana_1"].note_type()
        field = next(f for f in note_type["flds"] if f["name"] == "HTML IMAGE")
        col.models.remove_field(note_type, field)
        col.models.update_dict(note_type)
        bs.create_backup(tmp_path / "b.zip", with_deck=True)

        [problem] = restore(tmp_path / "b.zip").problems

        assert note_type["name"] in problem

    @pytest.mark.parametrize("error", [RuntimeError("no luck"), KeyError()])
    def test_a_failure(self, col, deck, tmp_path, monkeypatch, restore, error):
        """The restore itself is complete then, and must not be reported as failed."""

        def fail(*_, **__):
            raise error

        bs.create_backup(tmp_path / "b.zip", with_deck=True)
        monkeypatch.setattr(bs, "update_existing_note_type_templates", fail)

        assert restore(tmp_path / "b.zip").problems == (str(error) or "KeyError()",)


class TestRestoringSettings:
    def test_notes_are_not_touched(self, col, deck, study, folder, tmp_path):
        path = tmp_path / "b.zip"
        bs.create_backup(path, with_deck=True)
        cm.set_timer_position("hidden")
        cm.set_ai_assistance_config(service="gemini", api_key="current key")
        cm.disconnect_deck(deck.url, remember=False)
        before = state(col)

        safety_backup = bs.restore_settings(path).safety_backup

        assert state(col) == before
        assert cm.get_timer_position() == "between_sections"
        assert cm.get_ai_assistance_config()["api_key"] == "current key"
        assert deck.sync(ROW, ("2", "Q2?", "A2!", "true", "Ana")).unchanged == 2
        safety = bs.read_backup(safety_backup)
        assert not safety.has_deck
        assert safety.settings["config"]["timer_position"] == "hidden"

    @pytest.mark.parametrize("service", ["gemini", "claude"])
    def test_every_service_gets_its_own_key(self, col, tmp_path, addon_dir, service):
        # Regression: the present key was used for the service of the backup.
        cm.set_ai_assistance_config(service="gemini", model="m")
        bs.create_backup(tmp_path / "b.zip", with_deck=False)
        old = {"ai_assistance_service": service, "ai_assistance_api_key": "a key"}
        (addon_dir / "meta.json").write_text(json.dumps({"config": old}))

        bs.restore_settings(tmp_path / "b.zip")

        config = cm.get_ai_assistance_config()
        assert (config["service"], config["api_keys"]) == ("gemini", {service: "a key"})
        assert config["api_key"] == ("a key" if service == "gemini" else "")

    def test_present_keys_win(self, col, tmp_path):
        """Backups of older versions have keys, too. They may have been replaced."""
        meta = cm.get_meta()
        meta["config"]["ai_assistance_api_key"] = "old key"
        meta["config"]["image_processor_imgbb_key"] = "old ImgBB key"
        old_backup(col, tmp_path / "old.zip", meta)
        cm.set_ai_assistance_config(service="claude", api_key="claude key")

        bs.restore_settings(tmp_path / "old.zip")

        keys = {"gemini": "old key", "claude": "claude key"}
        assert cm.get_ai_assistance_config()["api_keys"] == keys
        assert cm.get_image_processor_config()["imgbb_api_key"] == "old ImgBB key"

        cm.set_ai_assistance_config(service="gemini", api_key="new key")
        cm.set_image_processor_config(imgbb_api_key="new ImgBB key")
        bs.restore_settings(tmp_path / "old.zip")

        keys["gemini"] = "new key"
        assert cm.get_ai_assistance_config()["api_keys"] == keys
        assert cm.get_image_processor_config()["imgbb_api_key"] == "new ImgBB key"

    def test_data_of_anki_itself_stays(self, deck, tmp_path):
        bs.create_backup(tmp_path / "b.zip", with_deck=False)
        cm.save_meta({**cm.get_meta(), "mod": 999})

        bs.restore_settings(tmp_path / "b.zip")

        assert cm.get_meta()["mod"] == 999

    @pytest.mark.parametrize("restore", [bs.restore_backup, bs.restore_settings])
    @pytest.mark.parametrize("name", ["Sheets2Anki::Bio", "Medicine::Bio"])
    def test_damaged_settings_can_be_restored(
        self, col, deck, damage_settings, tmp_path, restore, name
    ):
        """This is when a backup is needed most."""
        # Regression: a full restore was refused, because the safety backup before needed
        # the settings.
        col.decks.rename(deck.deck_id, name)
        bs.create_backup(tmp_path / "b.zip", with_deck=True)
        before, meta = state(col), cm.get_meta()
        damage_settings()
        with pytest.raises(cm.MetaStoreError):
            cm.get_meta()

        restore(tmp_path / "b.zip")

        assert state(col) == before
        assert deck.info["local_deck_name"] == name
        # In a full restore, Anki may give the deck another id.
        for settings in (now := cm.get_meta(), meta):
            for key in ("local_deck_id", "local_deck_name", "other_deck_ids"):
                settings["decks"][deck.key].pop(key)
        assert now == meta

    def test_a_renamed_deck_is_kept(self, col, deck, tmp_path):
        bs.create_backup(tmp_path / "b.zip", with_deck=False)
        deck_id = deck.deck_id
        col.decks.rename(col.decks.get(deck_id), "My name")
        col.decks.id("Sheets2Anki::Biology")

        bs.restore_settings(tmp_path / "b.zip")

        assert deck.deck_id == deck_id
        assert deck.info["local_deck_name"] == "My name"

    @pytest.mark.parametrize("has_foreign_card", [False, True])
    def test_a_deck_with_another_id(
        self, col, deck, add_basic, tmp_path, has_foreign_card
    ):
        """The settings come from another collection, so the ids do not match."""
        cm.update_deck_info(deck.key, local_deck_id=999)
        bs.create_backup(tmp_path / "b.zip", with_deck=False)
        if has_foreign_card:
            add_basic("Sheets2Anki::Biology")

        bs.restore_settings(tmp_path / "b.zip")

        found = col.decks.id("Sheets2Anki::Biology")
        assert deck.deck_id == (None if has_foreign_card else found)
        assert deck.info["other_deck_ids"] == [999]

    def test_what_the_deck_got_since_is_not_forgotten(
        self, col, deck, connect, tmp_path
    ):
        # Regression: the next sync did not know the notes with the new note type any more,
        # and created all of them again.
        bs.create_backup(tmp_path / "b.zip", with_deck=False)
        row = ("1", "{{c1::Q}}?", "A!", "true", "Ana")
        deck.sync(row)
        for deck_id in (998, 999):  # in two other profiles
            cm.link_local_deck(deck.key, deck_id, "Sheets2Anki::Biology")

        bs.restore_settings(tmp_path / "b.zip")

        assert deck.info["other_deck_ids"] == [998, 999]
        assert len(deck.info["note_types"]) == 2
        assert deck.sync(row).unchanged == 1

    def test_a_spreadsheet_that_was_renamed_since(self, col, deck, tmp_path):
        """All names are those of then, so that they fit together."""
        bs.create_backup(tmp_path / "b.zip", with_deck=False)
        before = deck.info
        decks.apply_remote_title(col, deck.url, "Bio 2")

        bs.restore_settings(tmp_path / "b.zip")

        assert deck.info["remote_deck_name"] == "Biology"
        assert deck.info["note_types"] == before["note_types"]

    def test_another_tab_that_is_connected_now(
        self, connect, students, remote_deck, folder, tmp_path
    ):
        """Its notes are not those of the tab in the backup."""
        students("Ana")
        first = connect("S1", gid="7", content=remote_deck(ROW))
        first.sync(ROW)
        path = tmp_path / "b.zip"
        bs.create_backup(path, with_deck=False)
        entry = first.info
        cm.disconnect_deck(first.url)
        other_row = ("1", "Something else?", "Yes", "true", "Ana")
        second = connect("S1", gid="8", content=remote_deck(other_row))
        second.sync(other_row)
        assert second.info["note_types"] != entry["note_types"]

        bs.restore_settings(path)

        assert first.info == entry
        assert first.sync(ROW).unchanged == 1

    def test_options_groups(self, col, deck, tmp_path):
        """The last one that exists is in use. There may be others in another profile."""
        cm.save_options_groups({"a": [5, 6], "b": [7]})
        bs.create_backup(tmp_path / "b.zip", with_deck=False)
        cm.save_options_groups({"a": [6, 8], "c": [9]})

        bs.restore_settings(tmp_path / "b.zip")

        assert cm.get_options_groups() == {"a": [8, 5, 6], "b": [7], "c": [9]}

    def test_a_failure_half_way_changes_nothing(self, deck, tmp_path, monkeypatch):
        bs.create_backup(tmp_path / "b.zip", with_deck=False)
        cm.set_timer_position("hidden")
        before = cm.get_meta()

        def fail(_):
            raise RuntimeError("something went wrong")

        monkeypatch.setattr(bs, "relink_local_decks", fail)

        with pytest.raises(RuntimeError, match="something went wrong"):
            bs.restore_settings(tmp_path / "b.zip")
        assert cm.get_meta() == before


def test_damaged_settings_are_not_backed_up_as_if_they_were_fine(
    col, damage_settings, folder
):
    damage_settings()

    for with_deck in (False, True):
        with pytest.raises(cm.MetaStoreError, match="damaged"):
            bs.create_backup_in_folder(bs.MANUAL, with_deck)
    with pytest.raises(cm.MetaStoreError, match="damaged"):
        bs.create_auto_backup()
    assert bs.summarize_backup_folder().backups == []


def test_names_that_are_part_of_the_file_format():
    """Changing them would make the backups users already have unreadable."""
    assert (bs.FORMAT_VERSION, bs.INFO_FILE, bs.SETTINGS_FILE, bs.DECK_FILE) == (
        "2.0",
        "backup_info.json",
        "config/meta.json",
        "sheets2anki_deck.apkg",
    )
