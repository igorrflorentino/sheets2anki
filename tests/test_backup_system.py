"""Backups must contain everything they claim, and a restore must never lose data."""

import contextlib
import dataclasses
import json
import os
import sqlite3
import time
import types
import zipfile
from datetime import datetime
from pathlib import Path

import pytest
from anki.collection import Collection
from anki.exporting import AnkiPackageExporter

from src import anki_ops
from src import backup_decks
from src import backup_system as bs
from src import config_manager as cm
from src import decks
from src import meta_store
from src import naming
from src.backup_system import BackupError
from src.deck_options import apply_automatic_deck_options_system
from src.note_types import card_types_with_api_key
from src.note_types import update_existing_note_type_templates

pytestmark = pytest.mark.integration

ROW = ("1", "Q?", "A!", "true", "Ana")
ROW_2 = ("2", "Q2?", "A2!", "true", "Ana")
ROW_3 = ("3", "Q3?", "A3!", "true", "Ana")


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
        "addon_version": "2.0",  # Versions 3.0.0 to 3.0.3 stored this.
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


def made_card(
    tab,
    question="Q?",
    note_id=0,
    is_certain=True,
    is_at_home=True,
    is_foreign=False,
):
    """A card the add-on made from row 1, as a restore sees it."""
    return backup_decks._Card(
        origin=backup_decks._Origin(tab, "Ana_1", 0),
        question=question,
        note_id=note_id,
        guid=f"guid {note_id}",
        is_certain=is_certain,
        is_at_home=is_at_home,
        is_foreign=is_foreign,
        note_type_id=0,
        deck_id=0,
    )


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
        [info] = cm.get_known_decks().values()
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

    def test_a_card_of_the_user_in_a_deck_that_was_renamed_since(
        self, col, deck, add_basic, tmp_path
    ):
        """It stays next to the others."""
        bs.create_backup(tmp_path / "b.zip", with_deck=True)
        col.decks.rename(deck.deck_id, "Medicine::Bio")
        [card] = add_basic("Medicine::Bio::Mine").cards()

        bs.restore_backup(tmp_path / "b.zip")

        assert not col.decks.id_for_name("Medicine::Bio")
        card.load()
        assert col.decks.name(card.did) == "Sheets2Anki::Biology::Mine"

    def test_a_deck_that_was_created_since(self, col, deck, connect, study, tmp_path):
        """The user had deleted it before the backup, which has another one."""
        connect("SHEET2", "Physics").sync(ROW)
        col.decks.remove([deck.deck_id])
        bs.create_backup(tmp_path / "b.zip", with_deck=True)
        decks.ensure_local_deck(col, deck.key)
        deck.sync(ROW, ROW_2)
        study(deck.notes()["Ana_1"], interval=88)
        before = state(col)

        # Regression: they were deleted if the other spreadsheet had the same row.
        assert bs.restore_backup(tmp_path / "b.zip").kept_cards == 2
        assert state(col) == before
        assert deck.sync(ROW, ROW_2).unchanged == 2

    @pytest.mark.parametrize("is_moved", [False, True])
    def test_a_note_type_nobody_knows(self, col, deck, tmp_path, is_moved):
        """Version 3.0.3 lost track of some. The notes are still those of the backup."""
        cm.update_deck_info(deck.key, note_types={}, unclear_notes={})
        bs.create_backup(tmp_path / "b.zip", with_deck=True)
        if is_moved:
            [card] = deck.notes()["Ana_1"].cards()
            col.set_deck([card.id], col.decks.id("Mine"))
        before = state(col)

        assert bs.restore_backup(tmp_path / "b.zip").kept_cards == 0
        assert state(col) == before

    def test_only_the_deck_tells_where_a_card_is_from(self, col, deck, tmp_path):
        """And that is another one now. It is still the same card."""
        note = deck.notes()["Ana_1"]
        cm.update_deck_info(deck.key, note_types={}, unclear_notes={})
        bs.create_backup(tmp_path / "b.zip", with_deck=True)
        before = state(col)
        col.set_deck(note.card_ids(), col.decks.id("Sheets2Anki::Mine"))

        assert bs.restore_backup(tmp_path / "b.zip").kept_cards == 0
        assert state(col) == before

    @pytest.mark.parametrize("name", ["Science::Physics", "Sheets2Anki::Physics"])
    @pytest.mark.parametrize("since_then", ["synchronized", "renamed", "deleted"])
    def test_a_deck_without_cards(self, col, deck, connect, tmp_path, name, since_then):
        empty = connect("SHEET2", "Physics")
        col.decks.rename(empty.deck_id, name)
        deck_id = empty.deck_id
        bs.create_backup(tmp_path / "b.zip", with_deck=True)
        before = deck_names(col), state(col)
        if since_then == "deleted":
            col.decks.remove([deck_id])
        else:
            empty.sync(ROW)
        if since_then == "renamed":
            col.decks.rename(deck_id, "Mine")

        bs.restore_backup(tmp_path / "b.zip")

        # Regression: below the root deck, it was gone, with the name the user gave it.
        assert (deck_names(col), state(col)) == before
        assert deck_name(col, empty) == name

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

    def test_an_unknown_deck_with_another_id(
        self, col, deck, add_basic, study, damage_settings, tmp_path
    ):
        """It is found by its name, although the user has added a card to it."""
        name = "Medicine::Bio"
        col.decks.rename(deck.deck_id, name)
        bs.create_backup(tmp_path / "b.zip", with_deck=True)
        before = state(col)
        study(deck.notes()["Ana_1"], interval=99)
        col.decks.rename(deck.deck_id, "old")
        own = add_basic(name)
        col.decks.rename(col.decks.id_for_name("old::Ana"), f"{name}::Ana")
        col.decks.remove([deck.deck_id])
        damage_settings()

        assert bs.restore_backup(tmp_path / "b.zip").kept_cards == 0

        assert [row for row in state(col) if row[0] != own.id] == before
        assert col.decks.name(own.cards()[0].did) == name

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

    @pytest.mark.parametrize("is_known", [True, False])
    @pytest.mark.parametrize(("question", "kept"), [("Q?", 0), ("another", 1)])
    def test_a_copy_made_since(self, col, deck, tmp_path, is_known, question, kept):
        """
        Version 3.0.3 made notes again if it had lost track of them, sometimes in another
        deck. The backup has the older one.
        """
        if not is_known:
            cm.update_deck_info(deck.key, note_types={})
        bs.create_backup(tmp_path / "b.zip", with_deck=True)
        before = state(col)
        copy = col.new_note(deck.notes()["Ana_1"].note_type())
        copy["ID"], copy["QUESTION"] = "Ana_1", question
        col.add_note(copy, col.decks.id("Sheets2Anki::Other"))

        restored = bs.restore_backup(tmp_path / "b.zip")

        assert restored.kept_cards == kept
        assert [card for card in state(col) if card[0] != copy.id] == before
        assert col.card_count() == 2 + kept

    @pytest.mark.parametrize("is_made_again", [False, True])
    def test_one_of_two_copies_is_not_in_the_backup(
        self, col, deck, study, tmp_path, is_made_again
    ):
        """An older version left it out, because it was in a filtered deck."""

        def make_copy():
            copy = col.new_note(deck.notes()["Ana_1"].note_type())
            copy["ID"], copy["QUESTION"], copy["ANSWER"] = ROW[0:3]
            copy["ID"] = "Ana_1"
            col.add_note(copy, deck.deck_id)
            return study(copy, interval=77)

        copy = make_copy()
        cram = move_to_filtered_deck(col, f"cid:{copy.id}")
        old_backup(col, tmp_path / "old.zip", created_at=None)
        col.decks.remove([cram])
        before = state(col)
        if is_made_again:  # Then the cards have other ids than those in the backup.
            col.decks.remove([deck.deck_id])
            decks.ensure_local_deck(col, deck.key)
            deck.sync(ROW, ROW_2)
            copy = make_copy()

        restored = bs.restore_backup(tmp_path / "old.zip")

        # Regression: the other one was taken for it, so it was deleted without a word.
        assert restored.kept_cards == 1
        assert col.get_card(copy.id).ivl == 77
        others = [row for row in state(col) if row[5] != copy.id]
        assert others == [row for row in before if row[6] != 77]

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

    @pytest.mark.parametrize(
        "step", ["_import_decks", "restore_meta", "relink_local_decks", "set_tabs"]
    )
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

        monkeypatch.setattr(backup_decks, step, fail)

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
        write = meta_store._write_atomic
        left = 0

        def limited_disk(path, data):
            nonlocal left
            if left == 0:
                raise OSError("No space left on device")
            left -= 1
            write(path, data)

        monkeypatch.setattr(meta_store, "_write_atomic", limited_disk)
        # The settings, their copy, the same with the name of the deck, ...
        for possible in range(4):
            left = possible
            with pytest.raises(cm.MetaStoreError, match="No space left"):
                restore(path)
            assert (state(col), cm.get_meta()) == (before, meta)

        left = 100
        restore(path)
        assert cm.get_meta() != meta

    @pytest.mark.parametrize("restore", [bs.restore_backup, bs.restore_settings])
    def test_damaged_settings_stay_damaged_after_a_failure(
        self, deck, damage_settings, tmp_path, monkeypatch, restore
    ):
        # Regression: they became the defaults, as if no spreadsheet was connected.
        bs.create_backup(tmp_path / "b.zip", with_deck=True)
        damage_settings()

        def fail(*_, **__):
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

    def test_pictures(self, col, deck, add_basic, tmp_path):
        picture = Path(col.media.dir(), col.media.write_data("cell.png", b"a picture"))
        add_basic("Sheets2Anki::Biology", f'<img src="{picture.name}">')
        bs.create_backup(tmp_path / "b.zip", with_deck=True)
        picture.unlink()

        bs.restore_backup(tmp_path / "b.zip")

        assert picture.read_bytes() == b"a picture"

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
            monkeypatch.setattr(backup_decks, "relink_local_decks", fail)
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

    @pytest.mark.parametrize("is_known", [True, False])
    def test_a_deck_that_was_created_again(
        self, col, deck, study, students, tmp_path, is_known
    ):
        """
        Its cards have other ids than those in the backup, and may be older than it. This
        is also what a backup from another computer looks like.
        """
        rows = (ROW, ("5", "{{c1::a}} and {{c2::b}}", "", "true", "Ana"))
        deck.sync(*rows)
        if not is_known:  # The user removed the student from the list. The notes stay.
            cm.save_global_student_config([], available_students=[])
        bs.create_backup(tmp_path / "old.zip", with_deck=True)
        students("Ana")
        old = state(col)
        col.decks.remove([deck.deck_id])
        decks.ensure_local_deck(col, deck.key)
        assert deck.sync(*rows).created == 2
        study(deck.notes()["Ana_5"], interval=5)
        if not is_known:
            cm.save_global_student_config([], available_students=[])
        new = state(col)
        assert {row[5] for row in old}.isdisjoint(row[5] for row in new)

        restored = bs.restore_backup(tmp_path / "old.zip")
        assert (state(col), restored.kept_cards) == (old, 0)

        restored = bs.restore_backup(restored.safety_backup)
        assert (state(col), restored.kept_cards) == (new, 0)
        students("Ana")
        assert deck.sync(*rows).unchanged == 2

    @pytest.mark.parametrize("own_id", ["", "mine", "Ana's own", "Bia_1"])
    @pytest.mark.parametrize("name", ["Sheets2Anki::Biology", "Mine"])
    def test_notes_that_are_not_from_a_spreadsheet_stay(
        self, col, deck, study, tmp_path, own_id, name
    ):
        """The user added them by hand, with a note type of the add-on."""
        # Regression: those with an ID were deleted, and the add-on said nothing. No
        # synchronization creates them again, because there is no student with this name.
        bs.create_backup(tmp_path / "b.zip", with_deck=True)
        before = state(col)
        note = col.new_note(deck.notes()["Ana_1"].note_type())
        note["ID"], note["QUESTION"] = own_id, "mine"
        col.add_note(note, col.decks.id(name))
        study(note, interval=44)
        [own] = [row for row in state(col) if row[0] == note.id]

        restored = bs.restore_backup(tmp_path / "b.zip")

        assert restored.kept_cards == (name != "Mine")
        assert state(col) == [*before, own]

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

    def test_a_note_type_that_anki_has_to_add(self, col, deck, add_basic, tmp_path):
        """It has another field now, and cannot be merged because of the other note."""
        path = tmp_path / "b.zip"
        bs.create_backup(path, with_deck=True)
        note_type = deck.notes()["Ana_1"].note_type()
        col.models.add_field(note_type, col.models.new_field("Added later"))
        col.models.update_dict(note_type)
        col.set_deck(deck.notes()["Ana_2"].card_ids(), col.decks.id("Exam"))
        rows = [
            ("1", "Corrected?", "A!", "true", "Ana"),
            ("2", "{{c1::Q2}}?", "A2!", "true", "Ana"),
        ]
        deck.sync(*rows)
        add_basic(deck_name(col, deck))

        assert bs.restore_backup(path).kept_cards == 1  # Everything was done twice.

        # Regression: this was not registered. So the note seemed to be from another
        # spreadsheet, and the row got a new one.
        added = deck.notes()["Ana_1"].mid
        assert added != note_type["id"]
        assert deck.info["unclear_notes"][str(added)] == []
        assert all(col.models.get(int(i)) for i in deck.info["note_types"])
        assert deck.sync(*rows).updated == 1
        [card] = deck.notes()["Ana_1"].cards()
        assert (card.note()["QUESTION"], card.reps) == ("Corrected?", 7)

    @pytest.mark.parametrize("is_foreign", [False, True])
    def test_notes_that_may_be_from_another_spreadsheet(
        self, col, deck, tmp_path, is_foreign
    ):
        """The settings in the backup know them, and the present ones do not any more."""
        note = deck.notes()["Ana_2"]
        examined = {str(note.mid): []}
        unclear = {cm.ANY_NOTE_TYPE if is_foreign else str(note.mid): [note.id]}
        cm.update_deck_info(deck.key, unclear_notes={**examined, **unclear})
        bs.create_backup(tmp_path / "b.zip", with_deck=True)
        cm.update_deck_info(deck.key, unclear_notes=examined)

        bs.restore_backup(tmp_path / "b.zip")

        assert deck.info["unclear_notes"] == {**examined, **unclear}
        assert deck.sync(ROW).deleted == 0

    def test_a_later_note_that_may_be_from_another_spreadsheet(
        self, col, deck, tmp_path
    ):
        """It stays, and the settings in the backup know nothing of it."""
        bs.create_backup(tmp_path / "b.zip", with_deck=True)
        note = col.new_note(deck.notes()["Ana_1"].note_type())
        note["ID"], note["QUESTION"] = "Ana_3", "From another one?"
        col.add_note(note, col.decks.id("Mine"))
        unclear = {str(note.mid): [note.id]}
        cm.update_deck_info(deck.key, unclear_notes=unclear)

        bs.restore_backup(tmp_path / "b.zip")

        assert deck.info["unclear_notes"] == unclear
        assert deck.sync(ROW, ROW_2, ROW_3).created == 1
        assert col.get_note(note.id)["QUESTION"] == "From another one?"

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
        [old_note_types] = [i["note_types"] for i in cm.get_known_decks().values()]
        anki_ops.remove_decks(col, decks.own_area(col, deck.key))
        anki_ops.remove_unused_note_types(col, old_note_types)
        deck.forget()
        again = connect(deck.key, "Life")
        again.sync(ROW, ROW_3)
        [new_note_type] = again.info["note_types"]

        # The card of row 3 stays, because it is not connected in the backup. So the next
        # synchronization would not create it again.
        assert bs.restore_backup(path).kept_cards == 1
        [new] = [row for row in state(col) if str(row[2]) == new_note_type]
        assert new[3].startswith("Ana_3\x1f")
        assert [row for row in state(col) if row != new] == before
        assert again.info["note_types"].keys() == {new_note_type, *old_note_types}
        assert again.info["local_deck_name"] == "Sheets2Anki::Biology"

    @pytest.mark.parametrize("question", ["Q?", "another"])
    def test_a_card_in_the_deck_of_the_other_spreadsheet(
        self, col, deck, later, path, study, question
    ):
        """The user moved it there."""
        # Regression: it was deleted, because the restored spreadsheet has a row with the
        # same ID. But that is another one.
        later.sync(("1", question, "A!", "true", "Ana"))
        moved = study(later.notes()["Ana_1"], interval=88)
        col.set_deck([moved.id], deck.deck_id)
        new = deck.sync(ROW, ROW_2, ROW_3)
        assert (new.created, new.deleted) == (1, 0)
        other = study(deck.notes()["Ana_3"], interval=77)
        col.set_deck([other.id], later.deck_id)

        restored = bs.restore_backup(path)

        assert restored.kept_cards == 2
        assert [col.get_card(card.id).ivl for card in (moved, other)] == [88, 77]
        assert deck.sync(ROW, ROW_2, ROW_3).unchanged == 3
        assert later.sync(("1", question, "A!", "true", "Ana")).unchanged == 1
        assert col.card_count() == 4

    @pytest.mark.parametrize("name", ["Sheets2Anki::Mine", "Mine"])
    def test_a_deck_without_cards(self, col, connect, path, name):
        empty = connect("SHEET2", "Physics")
        deck_id = empty.deck_id
        col.decks.rename(deck_id, name)

        bs.restore_backup(path)

        # Regression: below the root deck, it was gone, with the name the user gave it.
        assert (empty.deck_id, deck_name(col, empty)) == (deck_id, name)

    def test_the_deck_was_empty_and_has_another_name_now(
        self, col, deck, connect, tmp_path
    ):
        """Two spreadsheets with one title. Without the first, the other one gets its name."""
        # Regression: both had the same deck after the restore.
        second = connect("SHEET2", "Biology")
        name = deck_name(col, second)
        assert name != "Sheets2Anki::Biology"
        bs.create_backup(tmp_path / "b.zip", with_deck=True)
        before = state(col)
        anki_ops.remove_decks(col, decks.own_area(col, deck.key))
        deck.forget()
        col.decks.rename(second.deck_id, "Sheets2Anki::Biology")
        second.sync(ROW_3)

        bs.restore_backup(tmp_path / "b.zip")

        assert state(col) == before
        assert deck_name(col, deck) == "Sheets2Anki::Biology"
        assert deck_name(col, second) == name
        assert rows_in(col, second) == []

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


class TestMovedByTheUser:
    """
    The user moved a card from the deck of one spreadsheet directly into that of another one.
    Then version 3.0.3 registered its note type for both.
    """

    ROWS = (("1", "p1", "", "true", "Ana"), ("2", "p2", "", "true", "Ana"))

    @pytest.fixture
    def physics(self, deck, connect):
        """The other spreadsheet."""
        physics = connect("SHEET2", "Physics")
        physics.sync(*self.ROWS)
        self.forget_progress(deck, physics)
        return physics

    @staticmethod
    def forget_progress(*connected):
        """Version 3.0.3 did not store what this one knows after a synchronization."""
        for one in connected:
            cm.update_deck_info(one.key, unclear_notes={}, newest_note_type=None)

    @staticmethod
    def move(col, card, deck):
        """The next synchronization with version 3.0.3 followed."""
        col.set_deck([card.id], deck.deck_id)
        name = "Sheets2Anki - Biology - Ana - Basic"
        cm.register_note_types(deck.url, {card.note().mid: name}, are_new=False)

    def test_since(self, col, deck, physics, study, tmp_path):
        before = state(col)
        old_backup(col, tmp_path / "old.zip")
        self.move(col, study(physics.notes()["Ana_1"], interval=88), deck)

        # Regression: it stayed where it was, as if the backup had the card of the other one.
        assert bs.restore_backup(tmp_path / "old.zip").kept_cards == 0
        assert state(col) == before

    def test_created_since(self, col, deck, physics, study, tmp_path):
        old_backup(col, tmp_path / "old.zip")
        rows = (*self.ROWS, ("3", "p3", "", "true", "Ana"))
        physics.sync(*rows)
        self.forget_progress(deck, physics)
        card = study(physics.notes()["Ana_3"], interval=77)
        self.move(col, card, deck)

        # Regression: it was deleted, like the cards that are where the add-on put them.
        assert bs.restore_backup(tmp_path / "old.zip").kept_cards == 1
        assert col.get_card(card.id).ivl == 77
        assert physics.sync(*rows).unchanged == 3

    def test_moved_back_since(self, col, deck, physics, study, tmp_path):
        card = physics.notes()["Ana_1"].cards()[0]
        self.move(col, card, deck)
        before = state(col)
        old_backup(col, tmp_path / "old.zip")
        col.set_deck([card.id], card.did)
        study(card.note(), interval=88)

        assert bs.restore_backup(tmp_path / "old.zip").kept_cards == 0
        assert state(col) == before

    @pytest.mark.parametrize("restore", [bs.restore_backup, bs.restore_settings])
    def test_the_backup_has_it(self, col, deck, physics, tmp_path, restore):
        """Whose it is does not depend on the version that made the backup."""
        [own], [other] = deck.info["note_types"], physics.info["note_types"]
        self.move(col, physics.notes()["Ana_1"].cards()[0], deck)
        old_backup(col, tmp_path / "old.zip")

        restore(tmp_path / "old.zip")

        assert deck.info["note_types"].keys() == {own}
        assert physics.info["note_types"].keys() == {other}
        assert (
            deck.sync(ROW, ROW_2).unchanged == physics.sync(*self.ROWS).unchanged == 2
        )


def deck_name(col, connected):
    return col.decks.name(connected.deck_id)


def rows_in(col, connected):
    """The IDs of all notes in the area of a spreadsheet, and "mine" for the user's own."""
    area = decks.own_area(col, connected.key)
    notes = map(col.get_note, anki_ops.note_ids_in_decks(col, area))
    return sorted(note["ID"] if "ID" in note else note["Front"] for note in notes)


class TestLostCards:
    """
    Which of the replaced cards the backup does not have. Here, all were made from row 1,
    and their ids are 1, 2, ... After the import, there is one card from this row, which
    has another id.
    """

    @staticmethod
    def card(tab="SHEET1#", question="Q?", **options):
        return made_card(tab, question, **options)

    @pytest.fixture
    def note(self, deck):
        """That of the card after the import."""
        return deck.notes()["Ana_1"]

    @pytest.fixture
    def lost(self, col, note):
        def find(*replaced, later=(), new=(), restored=(note,)):
            from_backup = {card_id for each in restored for card_id in each.card_ids()}
            others = {*col.db.list("select id from cards")} - from_backup
            known = dict(enumerate(replaced, start=1))
            plan = dataclasses.replace(
                backup_decks._plan(col, cm.get_meta(), None, backup_decks._Kept()),
                cards=known.keys(),
                known=known,
                later_cards={*later, *new},
                new_cards={*new},
            )
            in_package = {each.id for each in restored}
            now = backup_decks._cards_by_id(col, plan.prefixes)
            return backup_decks._lost_cards(col, plan, others, now, in_package, set())

        return find

    @pytest.fixture
    def nobody_knows(self, col, deck, note):
        """Nothing tells which spreadsheet the restored card is from."""
        cm.update_deck_info(deck.key, note_types={}, unclear_notes={})
        col.set_deck(note.card_ids(), col.decks.id("Mine"))

    def test_there_is_one_in_the_backup(self, lost):
        assert lost(self.card(), self.card(question="other")) == {2}

    def test_there_was_one_before(self, lost):
        """It is not from the backup."""
        assert lost(self.card(), restored=()) == {1}
        assert lost(self.card(), later=[1], restored=()) == {1}

    def test_those_that_are_created_again_come_first(self, lost):
        assert lost(self.card(), self.card(), new=[2]) == {1}

    def test_those_in_the_deck_come_first(self, lost):
        assert lost(self.card(is_at_home=False), self.card()) == {1}

    def test_there_was_a_copy(self, note, lost):
        """The backup has only one of the notes. Its guid tells which one that is."""
        original = self.card()._replace(guid=note.guid)
        assert lost(original, self.card()) == {2}
        assert lost(self.card(), original) == {1}
        # Regression: if two computers restored the same note, both have the same guid.
        assert lost(original, original) == {2}

    def test_the_question_was_corrected_since(self, lost):
        """If it is not certain where a card is from, it may be another one."""
        assert lost(self.card(question="other")) == set()
        assert lost(self.card(question="other", is_certain=False)) == {1}
        assert lost(self.card(is_certain=False)) == set()

    def test_the_one_with_the_same_question_is_the_same(self, col, note, lost):
        """The backup has two cards that were made from this row."""
        copy = col.new_note(note.note_type())
        copy.fields = [*note.fields]
        copy["QUESTION"] = "another"
        col.add_note(copy, note.cards()[0].did)
        both = (note, copy)

        for question, rest in (("Q?", "another"), ("another", "Q?")):
            certain = self.card(question=question)
            uncertain = self.card(question=rest, is_certain=False)
            assert lost(certain, uncertain, restored=both) == set()
            assert lost(certain, certain, uncertain, restored=both) == {3}

    def test_unknown_ones_are_compared_by_question(self, lost, nobody_knows):
        same, other = self.card(None), self.card(None, "other")
        # Both may be the user's if they are not newer than the backup.
        assert lost(same, other) == {1, 2}
        assert lost(same, other, later=[1, 2]) == {2}

    @pytest.mark.parametrize("question", ["Q?", "other"])
    def test_only_the_present_one_is_known(self, lost, nobody_knows, question):
        expected = set() if question == "Q?" else {1}
        assert lost(self.card(question=question), later=[1]) == expected


class TestPlanning:
    """What a restore finds out before it changes anything."""

    def test_names_of_the_decks_in_the_backup(self):
        """None is for two spreadsheets, and the connected one is right."""

        def entry(deck_id, name):
            return {"local_deck_id": deck_id, "local_deck_name": name}

        connected = {"S1": entry(1, "A"), "S2": entry(None, "B")}
        others = {"S3": entry(3, ""), "S4": entry(4, "a"), "S5": entry(5, "C")}
        stored = cm.complete_meta({"decks": connected, "disconnected_decks": others})
        tabs = cm.decks_by_tab(stored).keys()

        names = backup_decks._names_in_backup(stored, tabs)
        assert names == {"S1#": "A", "S5#": "C"}
        names = backup_decks._names_in_backup(stored, tabs - {"S1#"})
        assert names == {"S4#": "a", "S5#": "C"}

    @pytest.mark.parametrize(
        ("old", "new", "others", "is_alike"),
        [
            ("S1#", "S1#0", [], True),
            ("S1#0", "S1#", [], True),
            ("S1#7", "S1#0", [], False),
            ("S1#", "S2#0", [], False),
            ("S1#", "S1#0", ["S1#0"], False),  # The backup knows this one, too.
        ],
    )
    @pytest.mark.parametrize("has_deck", [False, True])
    def test_tabs_that_may_be_the_same(
        self, col, deck, old, new, others, is_alike, has_deck
    ):
        def settings(*tabs):
            gids = {tab: tab.partition("#")[2] or None for tab in tabs}
            entries = {tab: {"sheet_gid": gid} for tab, gid in gids.items()}
            return cm.complete_meta({"decks": {}, "disconnected_decks": entries})

        note = deck.notes()["Ana_1"]
        cm.save_meta(settings(new))
        cards = {1: made_card(new, note_id=note.id)}

        found = backup_decks._look_alikes(
            col, {old: [5] if has_deck else []}, cards, settings(old, *others)
        )

        content = {(old, new): {("Ana_1", "Q?")}}
        assert found == (content if is_alike and not has_deck else {})

    @pytest.mark.parametrize(
        ("present", "restored", "is_same"),
        [
            ("12", "12", True),
            ("1", "1234", True),
            ("1234", "1", True),
            ("1256", "1234", True),
            ("1567", "1234", False),
            ("12678", "12345", False),
            ("5", "1234", False),
            ("", "12", False),
            ("12", "", False),
        ],
    )
    def test_whether_they_are_the_same(
        self, col, connect, students, present, restored, is_same
    ):
        """That is the case if they have half of the questions of the smaller one."""
        students("Ana")
        deck = connect()
        deck.sync(*((n, f"Q{n} {{{{c1::x}}}}", "", "true", "Ana") for n in restored))
        # Versions differ in how they write clozes and spaces.
        content = {(f"Ana_{n}", f"Q{n}x") for n in present}
        plan = types.SimpleNamespace(look_alikes={("SHEET1#", "SHEET1#0"): content})
        found = {"SHEET1#": deck.deck_id}

        expected = pytest.raises(backup_decks._SameTab)
        with expected if is_same else contextlib.nullcontext():
            backup_decks._look_for_same_tab(col, plan, found)

    def test_students_only_one_of_both_knows(self):
        """Their notes are also those of the add-on."""
        note_types = {"7": "Sheets2Anki - Biology - Caio - Basic"}
        remembered = {"S1#": {"remote_deck_name": "Biology", "note_types": note_types}}
        present = cm.complete_meta({"students": {"available_students": ["Ana"]}})
        stored = cm.complete_meta(
            {
                "disconnected_decks": remembered,
                "students": {"sync_history": {"Bia": {}}},
            }
        )

        for settings in ((present, stored), (stored, present)):
            assert {"ana_", "bia_", "caio_"} <= {*backup_decks._prefixes(*settings)}

    def test_notes_of_spreadsheets_the_backup_does_not_know(self):
        # Note 1 has a card in the deck of another one, and nobody knows whose note 3 is. Of
        # note 4, only one spreadsheet is known that it is not from. Note 5 may be from
        # another one than it seems.
        cards = [made_card(tab, note_id=i) for tab, i in (("S1#", 1), ("S2#", 1))]
        cards += [made_card("S2#", note_id=2), made_card(None, note_id=3)]
        cards += [made_card(None, note_id=4, is_foreign=True)]
        cards += [made_card("S2#", note_id=5, is_certain=False)]
        # Nobody knows for certain that note 6 is not from the first one.
        cards += [made_card("S1#", note_id=6, is_certain=False)]
        cards += [made_card("S2#", note_id=6)]

        found = backup_decks._notes_of_other_tabs(dict(enumerate(cards)), {"S1#"})

        assert found == {"guid 2": 2, "guid 4": 4}


FIRST, SECOND = made_card("S1#"), made_card("S2#")
PERHAPS_FIRST = made_card("S1#", is_certain=False)
PERHAPS_SECOND = made_card("S2#", is_certain=False)
UNKNOWN, FOREIGN = made_card(None), made_card(None, is_foreign=True)


@pytest.mark.parametrize(
    ("before", "after", "is_same"),
    [
        (FIRST, FIRST, True),
        (FIRST, SECOND, False),
        # Only what was certain may be lost.
        (FIRST, PERHAPS_SECOND, False),
        (PERHAPS_FIRST, SECOND, True),
        (FIRST, UNKNOWN, True),
        (UNKNOWN, SECOND, True),
        # The backup does not know the spreadsheet that the present one is from.
        (FIRST, FOREIGN, False),
        (FOREIGN, SECOND, True),
        (FOREIGN, UNKNOWN, True),
        (FOREIGN, SECOND._replace(question="other"), False),
        (FOREIGN, FOREIGN._replace(question="other"), True),
    ],
)
def test_a_card_and_the_one_with_its_id(before, after, is_same):
    assert backup_decks._is_same(before, after, {before.guid}) == is_same


def test_a_note_that_is_also_in_the_backup():
    """Only the notes of spreadsheets that it does not know can be others."""
    assert backup_decks._is_same(FIRST, FOREIGN, {"another"})
    assert backup_decks._is_same(FOREIGN, SECOND._replace(question="other"), set())


def test_cards_that_have_the_id_of_another_one():
    """What was left alone cannot be another one, but Anki may have changed its content."""
    known = dict.fromkeys(range(1, 5), FIRST)
    others = {1: FIRST, 2: SECOND, 3: SECOND, 4: SECOND._replace(question="other")}
    plan = types.SimpleNamespace(known={**known, 5: FIRST}, later_notes={})
    kept = backup_decks._Kept(cards={3, 4})

    assert backup_decks._changed_cards(plan, others, kept) == {2, 4}


@pytest.mark.parametrize(
    ("rows", "known", "are_from_it"),
    [
        ("1", "", False),
        ("1", "12", True),
        # If there are only a few, all have to be known, ...
        ("12", "1", False),
        ("12", "123", True),
        # ... and else half of them.
        ("123", "1", False),
        ("123", "12", True),
        ("1234", "12", True),
        ("12345", "12", False),
    ],
)
def test_whether_restored_cards_are_from_a_spreadsheet(rows, known, are_from_it):
    present = {made_card("S1#", question=number).row for number in known}
    plan = types.SimpleNamespace(rows={"S1#": present, "S2#": {FIRST.row}})
    cards = [made_card(None, question=number) for number in rows]

    assert backup_decks._are_from(plan, "S1#", cards) == are_from_it
    assert not backup_decks._are_from(plan, "S3#", cards)


def test_what_has_to_be_kept():
    kept = backup_decks._Kept(cards={1}, notes={2}, tabs={"S1#"})
    assert not kept.learn(backup_decks._Kept({1}, {2}, {"S1#"}))

    for more in ({"cards": {3}}, {"notes": {4}}, {"tabs": {"S2#"}}):
        assert kept.learn(backup_decks._Kept(**more))
        assert not kept.learn(backup_decks._Kept(**more))

    assert kept == backup_decks._Kept({1, 3}, {2, 4}, {"S1#", "S2#"})


def test_the_spreadsheet_of_a_card(col, deck, connect):
    """
    The user may have moved it into the deck of another one. And version 3.0.3 used the same
    note types for all spreadsheets with one title, and forgot some of both.
    """
    note_types = deck.info["note_types"]
    second, third = connect("S2", "Physics"), connect("S3", "Chemistry")
    before = col.decks.id("Before")
    cm.update_deck_info(deck.key, other_deck_ids=[before])
    [card] = deck.notes()["Ana_1"].cards()
    nobody = (None, False, False)

    def tabs():
        """The tab, whether that is certain, and whether the card is at home."""
        found = []
        for deck_id in (deck.deck_id, before, second.deck_id, third.deck_id, 1):
            col.set_deck([card.id], deck_id)
            made = backup_decks._cards_by_id(col, ("ana_",))[card.id]
            assert made.content == ("Ana_1", "Q?", 0)
            assert made.certain_tab == (made.origin.tab if made.is_certain else None)
            found.append((made.origin.tab, made.is_certain, made.is_at_home))
        return found

    first = f"{deck.key}#"
    here = (first, True, True)
    assert tabs() == [here, here, *3 * [(first, True, False)]]
    # No synchronization has examined the notes yet, or only those with another note type.
    other = {"99": naming.note_type_name("Biology", "Ana", "Cloze")}
    for more, unclear in (({}, {}), (other, {"99": []})):
        cm.update_deck_info(
            deck.key, note_types={**note_types, **more}, unclear_notes=unclear
        )
        assert tabs() == [here, (first, False, True), *3 * [(first, False, False)]]
    cm.register_note_types(second.url, note_types)
    assert tabs() == [here, nobody, ("S2#", True, True), nobody, nobody]
    for url in (deck.url, second.url):
        cm.update_deck_info(cm.get_deck_id(url), note_types={}, unclear_notes={})
    rest = [("S2#", True, False), ("S3#", True, False), nobody]
    assert tabs() == [(first, True, False), nobody, *rest]
    # A synchronization has registered the note types of the notes it knows.
    cm.update_deck_info(deck.key, note_types=other, unclear_notes={"99": []})
    assert tabs() == [(first, False, False), nobody, *rest]
    # That it knows notes that a restored backup brought back proves nothing.
    foreign = {cm.ANY_NOTE_TYPE: [1]}
    cm.update_deck_info(deck.key, note_types={}, unclear_notes=foreign)
    assert tabs() == [(first, True, False), nobody, *rest]
    assert backup_decks._cards_by_id(col, ("bia_",)) == {}


def test_a_note_that_is_not_from_a_spreadsheet(col, deck, connect):
    """Nothing else is known of it, unless it is in the deck of the one it is from."""
    second = connect("S2", "Physics")
    note = deck.notes()["Ana_1"]
    cm.update_deck_info(second.key, unclear_notes={cm.ANY_NOTE_TYPE: [note.id]})
    cm.register_note_types(second.url, deck.info["note_types"])

    def found():
        [card_id] = note.card_ids()
        card = backup_decks._cards_by_id(col, ("ana_",))[card_id]
        return card.origin.tab, card.is_foreign

    assert found() == (f"{deck.key}#", False)
    col.set_deck(note.card_ids(), second.deck_id)
    assert found() == (None, True)


class TestNamesInOldBackups:
    """
    Version 3.0.3 saved the name it had asked Anki for. If that one was taken, or the user
    changed it before the next synchronization, the deck had another one.
    """

    @staticmethod
    def with_name(connected, name):
        meta = cm.get_meta()
        meta["decks"][connected.key]["local_deck_name"] = name
        return meta

    @staticmethod
    def lose_everything(col):
        """As on another computer."""
        col.decks.remove([deck["id"] for deck in col.decks.all()])
        anki_ops.remove_unused_note_types(col, anki_ops.add_on_note_type_ids(col))
        cm.save_meta({"decks": {}})

    @pytest.mark.parametrize("on_another_computer", [False, True])
    def test_a_deck_the_user_renamed(self, col, deck, tmp_path, on_another_computer):
        # Regression: the spreadsheet got an empty deck with the old name.
        old_name = deck_name(col, deck)
        col.decks.rename(deck.deck_id, "Sheets2Anki::Bio 2025")
        old_backup(col, tmp_path / "old.zip", self.with_name(deck, old_name))
        before = state(col)
        if on_another_computer:
            self.lose_everything(col)

        bs.restore_backup(tmp_path / "old.zip")

        assert deck.info["local_deck_name"] == "Sheets2Anki::Bio 2025"
        assert deck_name(col, deck) == "Sheets2Anki::Bio 2025"
        assert state(col) == before
        assert deck.sync(ROW, ROW_2).unchanged == 2

    @pytest.mark.parametrize("on_another_computer", [False, True])
    def test_a_name_that_was_taken(
        self, col, deck, connect, remote_deck, tmp_path, on_another_computer
    ):
        """Another spreadsheet with the same title had the deck before."""
        # Regression: the new one got that deck. The next synchronization deleted its notes.
        deck.forget()
        row = ("7", "new", "n", "true", "Ana")
        new = connect("NEW", "Biology", content=remote_deck(row))
        new.sync(row)
        col.decks.rename(new.deck_id, "Sheets2Anki::Biology+")
        meta = self.with_name(new, "Sheets2Anki::Biology")
        old_backup(col, tmp_path / "old.zip", meta)
        before = state(col)
        if on_another_computer:
            self.lose_everything(col)

        bs.restore_backup(tmp_path / "old.zip")

        assert deck_name(col, new) == "Sheets2Anki::Biology+"
        assert rows_in(col, new) == ["Ana_7"]
        assert state(col) == before

    def test_a_deck_that_was_left_out(self, col, deck, add_basic, tmp_path):
        """They only had decks below the root deck. The others are found by their names."""
        add_basic("Sheets2Anki::Mine")
        deck_id = deck.deck_id
        col.decks.rename(deck_id, "Medicine::Bio")
        meta = self.with_name(deck, "Medicine::Bio")
        meta["decks"][deck.key]["local_deck_id"] = 999  # in another collection
        old_backup(col, tmp_path / "old.zip", meta)
        cm.save_meta({"decks": {}})

        bs.restore_settings(tmp_path / "old.zip")

        assert decks.local_deck_ids(col) == {deck.key: deck_id}

    @pytest.mark.parametrize("damage", ["no archive", "no collection", "no decks"])
    def test_names_that_cannot_be_read(self, col, deck, tmp_path, damage):
        """That is no reason to refuse the settings."""
        path = tmp_path / "old.zip"
        old_backup(col, path)
        if damage == "no archive":
            edit_zip(path, **{bs.DECK_FILE: b"PK damaged"})
        elif damage == "no collection":
            package = path.with_suffix(".apkg")
            edit_zip(package, **{"collection.anki21": None})
            edit_zip(path, **{bs.DECK_FILE: package.read_bytes()})
        else:
            edit_decks(path, lambda db: db.execute("update col set decks = '{'"))
        cm.set_timer_position("hidden")

        bs.restore_settings(path)

        assert cm.get_timer_position() == "between_sections"
        assert deck.info["local_deck_name"] == "Sheets2Anki::Biology"
        assert deck.sync(ROW, ROW_2).unchanged == 2


class TestNamesThatAreTaken:
    """Other decks have the names of those in the backup now."""

    @staticmethod
    def use_own_options(col, name, new_limit=7):
        """Gives a deck an options group, a description and a limit of its own."""
        group = col.decks.add_config(f"Options of {name}")
        deck = col.decks.by_name(name)
        text = f"{name}: {new_limit}"
        own = {"conf": group["id"], "desc": text, "newLimit": new_limit}
        col.decks.update_dict({**deck, **own})
        return deck["id"]

    @staticmethod
    def options(col, deck_id):
        """Everything of a deck that a restore must not change."""
        deck = col.decks.get(deck_id)
        return {k: v for k, v in deck.items() if k not in ("mod", "usn")}

    @pytest.mark.parametrize("is_renamed", [False, True])
    def test_a_deck_of_the_user(
        self, col, deck, add_basic, study, tmp_path, is_renamed
    ):
        # Regression: the cards of both were in one deck, with the options of the backup.
        # "Delete local data" would have deleted those of the user.
        col.decks.rename(deck.deck_id, "Medicine")
        bs.create_backup(tmp_path / "b.zip", with_deck=True)
        before = state(col)
        if is_renamed:
            col.decks.rename(deck.deck_id, "Medicine 2025")
        else:
            anki_ops.remove_decks(col, decks.own_area(col, deck.key))
        card = study(add_basic("Medicine"), interval=44)
        own_id = self.use_own_options(col, "Medicine")
        options = self.options(col, own_id)

        restored = bs.restore_backup(tmp_path / "b.zip")

        assert restored.kept_cards == 0
        assert self.options(col, own_id) == options
        assert (col.get_card(card.id).did, col.get_card(card.id).ivl) == (own_id, 44)
        assert deck_name(col, deck) == "Medicine_2"
        assert rows_in(col, deck) == ["Ana_1", "Ana_2"]
        now = [row for row in state(col) if row[5] != card.id]
        assert [row[:-1] for row in now] == [row[:-1] for row in before]

    @pytest.fixture
    def inner(self, col, deck, connect, tmp_path):
        """In the backup, there is one deck below the other."""
        inner = connect("SHEET2", "Physics")
        inner.sync(ROW)
        col.decks.rename(deck.deck_id, "Uni::Medicine")
        col.decks.rename(inner.deck_id, "Uni::Medicine::Physics")
        bs.create_backup(tmp_path / "b.zip", with_deck=True)
        col.decks.rename(inner.deck_id, "Physics now")
        col.decks.rename(deck.deck_id, "Medicine now")
        return inner

    def test_decks_below_each_other(self, col, deck, inner, add_basic, tmp_path):
        """Cards of the user stay in the decks they are in, whoever these belong to."""
        in_ours = {name: add_basic(name) for name in ("Medicine now", "Physics now")}
        in_own = {n: add_basic(n) for n in ("Uni::Medicine", "Uni::Medicine::Physics")}
        ids = {name: note.cards()[0].did for name, note in in_own.items()}
        col.decks.id("Uni::Medicine_2")

        bs.restore_backup(tmp_path / "b.zip")

        assert {name: col.decks.name(deck_id) for name, deck_id in ids.items()} == {
            name: name for name in ids
        }
        assert [note.cards()[0].did for note in in_own.values()] == [*ids.values()]
        assert deck_name(col, deck) == "Uni::Medicine_3"
        assert deck_name(col, inner) == "Uni::Medicine_3::Physics"
        assert rows_in(col, deck) == ["Ana_1", "Ana_2", "mine"]
        assert rows_in(col, inner) == ["Ana_1", "mine"]
        # Regression: the renamed decks stayed, with nothing but these cards.
        homes = [note.cards()[0].did for note in in_ours.values()]
        assert homes == [deck.deck_id, inner.deck_id]
        assert not col.decks.id_for_name("Medicine now")

    def test_a_spreadsheet_that_was_connected_since(
        self, col, deck, inner, connect, study, tmp_path
    ):
        """Its subdeck has the name of another one in the backup."""
        since = connect("SHEET3", "Chemistry")
        since.sync(ROW, ROW_2)
        col.decks.rename(since.deck_id, "Uni::Medicine")
        card = study(since.notes()["Ana_1"], interval=88)
        col.set_deck([card.id], col.decks.id("Uni::Medicine::Physics"))

        bs.restore_backup(tmp_path / "b.zip")

        # Regression: this card was in the deck of the other spreadsheet.
        assert deck_name(col, since) == "Uni::Medicine_2"
        assert col.decks.name(col.get_card(card.id).did) == "Uni::Medicine_2::Physics"
        assert rows_in(col, since) == rows_in(col, deck) == ["Ana_1", "Ana_2"]
        assert deck_name(col, inner) == "Uni::Medicine::Physics"
        assert rows_in(col, inner) == ["Ana_1"]
        assert inner.sync(ROW).unchanged == 1

    def test_a_deck_the_spreadsheet_had_before(
        self, col, deck, connect, remote_deck, add_basic, tmp_path
    ):
        """It has another one now. The user has cards in both."""
        bs.create_backup(tmp_path / "b.zip", with_deck=True)
        before = deck.deck_id
        other_row = ("1", "something else", "x", "true", "Ana")
        cm.disconnect_deck(deck.url)
        connect("OTHER", content=remote_deck(other_row)).sync(other_row)
        now = col.decks.id("Medicine")
        meta = cm.get_meta()
        [info] = meta["disconnected_decks"].values()
        cm.set_local_deck(info, now, "Medicine")
        cm.save_meta(meta)
        cards = [add_basic(col.decks.name(i)).cards()[0] for i in (before, now)]

        bs.restore_backup(tmp_path / "b.zip")

        assert deck.deck_id == before
        assert deck_name(col, deck) == "Sheets2Anki::Biology"
        assert [col.get_card(card.id).did for card in cards] == [before, now]
        assert col.decks.name(now) == "Medicine"
        assert rows_in(col, deck) == ["Ana_1", "Ana_2", "mine"]

    @pytest.mark.parametrize("is_outer_first", [False, True])
    def test_the_outer_deck_gets_its_name_first(
        self, col, deck, connect, tmp_path, is_outer_first
    ):
        """Else Anki would create another one with its name."""
        others = [connect("SHEET2", "Physics"), deck]
        outer, inner = others[::-1] if is_outer_first else others
        names = {"Uni": outer, "Uni::Medicine": inner}
        for name, each in names.items():
            col.decks.rename(each.deck_id, name)
        bs.create_backup(tmp_path / "b.zip", with_deck=True)
        for each in names.values():
            col.decks.rename(each.deck_id, f"Now {each.key}")
        ids = {name: each.deck_id for name, each in names.items()}

        bs.restore_backup(tmp_path / "b.zip")

        assert {deck_name(col, each): each.deck_id for each in names.values()} == ids
        assert not [d["name"] for d in col.decks.all() if "Now" in d["name"]]

    @pytest.mark.parametrize(
        ("name", "in_backup"),
        [
            ("Uni", "Uni::Bio"),
            ("Uni::BIO", "Uni::Bio"),
            ("Uni", "Uni::Medicine::Bio"),
        ],
    )
    def test_a_filtered_deck(self, col, deck, tmp_path, name, in_backup):
        """It cannot have subdecks, and nothing can be imported into it."""
        col.decks.rename(deck.deck_id, in_backup)
        bs.create_backup(tmp_path / "b.zip", with_deck=True)
        before = state(col)
        col.decks.rename(deck.deck_id, "Bio")
        col.decks.remove([col.decks.id_for_name("Uni")])
        filtered = col.decks.new_filtered(name)

        bs.restore_backup(tmp_path / "b.zip")

        assert deck_name(col, deck) == in_backup
        assert state(col) == before
        assert col.decks.is_filtered(filtered)
        assert col.decks.name(filtered) == f"{name}_2"

    def test_decks_below_the_root_deck(self, col, deck, connect, tmp_path):
        """
        The root deck is a part of the backup. The other one belongs to a spreadsheet that
        was connected since, although it is in the backup, too.
        """
        names = ("Sheets2Anki", "Sheets2Anki::Uni")
        col.decks.rename(deck.deck_id, "Sheets2Anki::Uni::Bio")
        ids = [self.use_own_options(col, name, 5) for name in names]
        then = [self.options(col, deck_id) for deck_id in ids]
        bs.create_backup(tmp_path / "b.zip", with_deck=True)
        since = connect("SHEET2", "Physics")
        cm.link_local_deck(since.key, ids[1], names[1])
        since.sync(ROW)
        for name in names:
            self.use_own_options(col, name)
        now = [self.options(col, deck_id) for deck_id in ids]
        assert then != now

        bs.restore_backup(tmp_path / "b.zip")

        assert [self.options(col, deck_id) for deck_id in ids] == [then[0], now[1]]

    @pytest.mark.parametrize("on_another_computer", [False, True])
    def test_decks_above_that_of_a_spreadsheet(
        self, col, deck, tmp_path, on_another_computer
    ):
        """They are the user's own, and the restored deck goes below them again."""
        # Regression: Anki took over their options and texts from the backup.
        names = ("Uni", "Uni::Medicine")
        col.decks.rename(deck.deck_id, "Uni::Medicine::Bio")
        for name in names:
            self.use_own_options(col, name, 5)
        bs.create_backup(tmp_path / "b.zip", with_deck=True)
        if on_another_computer:
            TestNamesInOldBackups.lose_everything(col)
            col.decks.id("Uni::Medicine")
        ids = [self.use_own_options(col, name) for name in names]
        before = [self.options(col, deck_id) for deck_id in ids]

        bs.restore_backup(tmp_path / "b.zip")

        assert [self.options(col, deck_id) for deck_id in ids] == before
        assert deck_name(col, deck) == "Uni::Medicine::Bio"


class TestCopyOfASpreadsheet:
    """
    Version 3.0.3 remembered nothing of a disconnected spreadsheet. When a copy of it was
    connected, it got the deck, with all notes.
    """

    @pytest.fixture(params=["Sheets2Anki::Biology", "Mine::Biology"])
    def copy(self, request, col, deck, connect, remote_deck, study, tmp_path):
        """It has one row more."""
        bs.create_backup(tmp_path / "b.zip", with_deck=True)
        deck.forget()
        copy = connect("COPY", content=remote_deck(ROW, ROW_2, ROW_3))
        assert copy.sync(ROW, ROW_2, ROW_3).unchanged == 2
        for note in copy.notes().values():
            study(note, interval=99)
        col.decks.rename(copy.deck_id, request.param)
        return copy

    def test_restoring_the_settings(self, col, deck, copy, remote_deck, tmp_path):
        # Regression: both had this deck. The next synchronization of the older one deleted
        # the note of row 3.
        before, deck_id = state(col), copy.deck_id

        bs.restore_settings(tmp_path / "b.zip")

        assert decks.local_deck_ids(col) == {copy.key: deck_id}
        assert deck.info["note_types"] == {}  # Those in the backup belong to the copy.
        assert state(col) == before
        decks.ensure_local_deck(col, deck.key, remote_deck(ROW, ROW_2))
        assert deck.deck_id != deck_id
        assert deck.sync(ROW, ROW_2).created == 2
        assert copy.sync(ROW, ROW_2, ROW_3).unchanged == 3
        assert state(col)[:3] == before

    @pytest.mark.parametrize("since_then", ["", "older", "another note type"])
    def test_a_full_restore(self, col, deck, copy, tmp_path, since_then):
        """The copy is not in the backup, so it keeps its notes. The other one gets its own."""
        rows = [ROW, ROW_2, ROW_3]
        if since_then == "older":  # than those in the backup, which Anki prefers then
            col.db.execute("update notes set mod = 1000")
        elif since_then:
            rows[1] = ("2", "{{c1::Q2}}?", "A2!", "true", "Ana")
            assert copy.sync(*rows).updated == 1
        before, name = state(col), deck_name(col, copy)
        has_its_name = name == "Sheets2Anki::Biology"

        restored = bs.restore_backup(tmp_path / "b.zip")

        assert restored.kept_cards == (3 if has_its_name else 0)
        assert deck_name(col, deck) == "Sheets2Anki::Biology"
        assert deck_name(col, copy) == (f"{name}_2" if has_its_name else name)
        assert deck.sync(ROW, ROW_2).unchanged == 2
        assert copy.sync(*rows).unchanged == 3
        assert rows_in(col, deck) == ["Ana_1", "Ana_2"]
        assert rows_in(col, copy) == ["Ana_1", "Ana_2", "Ana_3"]
        assert [note["QUESTION"] for note in deck.notes().values()] == ["Q?", "Q2?"]
        assert deck.notes()["Ana_1"].cards()[0].ivl == 30
        # They are the same cards, but the notes have another guid.
        now = {row[5]: row for row in state(col)}
        assert [now[row[5]][2:-1] for row in before] == [row[2:-1] for row in before]


@pytest.mark.parametrize("before, now", [(None, "0"), ("0", None)])
class TestTheSameTabUnderAnotherLink:
    """
    One of the links of a spreadsheet does not name the tab. The user disconnected it since
    the backup, and added it again with the other link.
    """

    @pytest.fixture
    def path(self, col, connect, students, study, folder, tmp_path, before):
        students("Ana")
        deck = connect("S1", gid=before)
        deck.sync(ROW, ROW_2)
        study(deck.notes()["Ana_1"], interval=30)
        bs.create_backup(tmp_path / "b.zip", with_deck=True)
        return tmp_path / "b.zip"

    @pytest.fixture
    def add_again(self, col, connect, study, now):
        """Connects it with other notes than before, whose decks may be left."""

        def connect_again(is_deleted, *rows):
            for info in cm.get_remote_decks().values():
                cm.disconnect_deck(info["remote_deck_url"])
            if is_deleted:
                [tab] = cm.get_disconnected_decks()
                area = decks.own_area(col, tab)
                cm.forget_deck(tab)
                anki_ops.remove_decks(col, area)
            again = connect("S1", gid=now)
            again.sync(*rows)
            study(again.notes()["Ana_1"], interval=99)
            return again

        return connect_again

    @pytest.mark.parametrize("is_deleted", [False, True])
    def test_a_full_restore(self, col, path, add_again, before, is_deleted):
        # Regression: the spreadsheet had two decks, and two notes for each row.
        again = add_again(is_deleted, ROW, ROW_2, ROW_3)

        restored = bs.restore_backup(path)

        assert restored.kept_cards == 0
        assert [row[3].split("\x1f")[0] for row in state(col)] == ["Ana_1", "Ana_2"]
        assert again.notes()["Ana_1"].cards()[0].ivl == 30
        assert again.info["sheet_gid"] == before
        assert again.sync(ROW, ROW_2).unchanged == 2
        others = (deck_names(col) - {"Default"}) - {deck_name(col, again)}
        assert all(name.startswith("Sheets2Anki::Biology::Ana") for name in others)
        assert cm.get_disconnected_decks() == {}

    @pytest.mark.parametrize("is_deleted", [False, True])
    def test_it_was_not_connected_then(
        self, col, path, add_again, tmp_path, now, is_deleted
    ):
        """It stays connected, with the link it has now."""
        [info] = cm.get_remote_decks().values()
        cm.disconnect_deck(info["remote_deck_url"])
        bs.create_backup(path, with_deck=True)
        before = state(col)
        again = add_again(is_deleted, ROW, ROW_2)

        assert bs.restore_backup(path).kept_cards == 0

        assert state(col) == before
        assert (again.info["sheet_gid"], cm.get_disconnected_decks()) == (now, {})
        assert again.sync(ROW, ROW_2).unchanged == 2

    def test_all_questions_were_changed_since(self, col, path, add_again, before):
        """Its deck and note types are still the same."""
        then = state(col)
        again = add_again(False, ROW, ROW_2)
        rows = [(*row[0:1], f"new {row[1]}", *row[2:]) for row in (ROW, ROW_2)]
        assert again.sync(*rows).updated == 2

        assert bs.restore_backup(path).kept_cards == 0

        assert state(col) == then
        assert (again.info["sheet_gid"], cm.get_disconnected_decks()) == (before, {})
        assert again.sync(ROW, ROW_2).unchanged == 2

    @pytest.mark.parametrize("is_deleted", [False, True])
    def test_restoring_the_settings(
        self, col, path, add_again, remote_deck, before, is_deleted
    ):
        """The next synchronization finds out that it is the same tab."""
        again = add_again(is_deleted, ROW, ROW_2)
        latest, deck_id = state(col), again.deck_id

        bs.restore_settings(path)

        decks.ensure_local_deck(col, again.key, remote_deck(ROW, ROW_2))
        assert (again.deck_id, again.info["sheet_gid"]) == (deck_id, before)
        assert again.sync(ROW, ROW_2).unchanged == 2
        assert state(col) == latest

    def test_it_is_another_tab(self, col, path, connect, study, before, now):
        """It has other questions, so it keeps its deck and its notes."""
        row = ("1", "something else", "x", "true", "Ana")
        [info] = cm.get_remote_decks().values()
        area = decks.own_area(col, "S1")
        cm.forget_deck(cm.disconnect_deck(info["remote_deck_url"]))
        anki_ops.remove_decks(col, area)
        other = connect("S1", "Other tab", gid=now)
        other.sync(row)
        study(other.notes()["Ana_1"], interval=99)
        [latest] = state(col)

        restored = bs.restore_backup(path)

        assert restored.kept_cards == 1
        assert len(state(col)) == 3
        assert latest in state(col)
        [deck_key] = cm.get_disconnected_decks()
        assert (deck_key, cm.get_remote_decks()["S1"]["sheet_gid"]) == (
            f"S1#{now or ''}",
            before,
        )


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

    def test_a_key_that_was_never_in_the_cards(self, col, deck, tmp_path, restore):
        """The cards use another service now, whose key has a limit."""
        # Regression: that of the service in the backup got into the cards.
        cm.set_ai_assistance_config(service="claude", model="m")
        self.turn_on(col)
        cm.set_ai_assistance_config(service="claude", api_key="SECRET-old")
        bs.create_backup(tmp_path / "b.zip", with_deck=True)
        self.turn_on(col, "SECRET-with-limit")
        cm.set_ai_assistance_config(service="claude", api_key="SECRET-new")
        cm.set_ai_assistance_config(service="gemini")
        assert card_types_with_api_key(col, other_than="SECRET-with-limit") == []

        restored = restore(tmp_path / "b.zip")

        assert restored.lacks_mobile_support
        config = cm.get_ai_assistance_config()
        assert (config["service"], config["api_key"]) == ("claude", "SECRET-new")
        assert not config["mobile_enabled"]
        assert card_types_with_api_key(col) == []
        update_existing_note_type_templates(col)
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
        deck.forget()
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
        assert deck.info["newest_note_type"] is None, "Nobody knows what came since."
        # In a full restore, Anki may give the deck another id.
        may_differ = ("local_deck_id", "local_deck_name", "other_deck_ids")
        for settings in (now := cm.get_meta(), meta):
            for key in (*may_differ, "newest_note_type"):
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

        # In the other collection, it is still that one.
        assert 999 in cm.local_deck_candidates(deck.info)
        found = decks.local_deck_ids(col).get(deck.key)
        name = "Sheets2Anki::Biology"
        assert found == (None if has_foreign_card else col.decks.id_for_name(name))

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

    def test_a_refused_deletion(self, col, deck, tmp_path):
        # Regression: the next synchronization deleted the notes without another question.
        rows = [(str(n), f"Q{n}", "A", "true", "Ana") for n in range(1, 21)]
        deck.sync(*rows)
        bs.create_backup(tmp_path / "b.zip", with_deck=False)
        questions = []

        def refuse(*args):
            questions.append(args)
            return False

        deck.sync(*rows[:2], confirm_deletion=refuse)
        bs.restore_settings(tmp_path / "b.zip")
        deck.sync(*rows[:19], confirm_deletion=refuse)

        assert len(questions) == 2
        assert col.note_count() == 20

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

        assert first.info == {**entry, "newest_note_type": None}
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

        def fail(*_, **__):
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
