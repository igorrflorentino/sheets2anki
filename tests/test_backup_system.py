"""Backups must contain everything they claim, and a restore must never lose data."""

import json
import os
import zipfile
from datetime import datetime
from pathlib import Path

import pytest
from anki.exporting import AnkiPackageExporter

from src import anki_ops
from src import backup_system as bs
from src import config_manager as cm
from src import decks
from src.backup_system import BackupError

pytestmark = pytest.mark.integration

ROW = ("1", "Q?", "A!", "true", "Ana")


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
        assert files(tmp_path / "addon") == ["meta.json", "meta.json.bak"]

    def test_a_complete_backup_has_the_decks(self, deck, tmp_path):
        assert bs.create_backup(tmp_path / "b.zip", with_deck=True) is True
        assert bs.read_backup(tmp_path / "b.zip").has_deck

    def test_there_may_be_no_decks_yet(self, col, tmp_path):
        assert bs.create_backup(tmp_path / "b.zip", with_deck=True) is False
        assert not bs.read_backup(tmp_path / "b.zip").has_deck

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

        with pytest.raises(Exception, match="(?i)zip"):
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

        safety = bs.restore_backup(path)

        assert state(col) == before
        assert deck.info["local_deck_name"] == "Sheets2Anki::Biology"
        assert deck.sync(ROW, ("2", "Q2?", "A2!", "true", "Ana")).unchanged == 2
        assert Path(safety).parent == folder
        assert bs.read_backup(safety).has_deck

    def test_the_safety_backup_brings_the_state_back(self, col, deck, study, tmp_path):
        path = tmp_path / "b.zip"
        bs.create_backup(path, with_deck=True)
        study(deck.notes()["Ana_1"], interval=200, reviews=50)
        latest = state(col)

        safety = bs.restore_backup(path)
        assert state(col) != latest
        bs.restore_backup(safety)

        assert state(col) == latest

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
        assert deck.sync(ROW, ("2", "Q2?", "A2!", "true", "Ana")).unchanged == 2

    def test_without_a_safety_backup_nothing_happens(self, col, deck, tmp_path):
        path = tmp_path / "b.zip"
        bs.create_backup(path, with_deck=True)
        (tmp_path / "file").touch()
        cm.set_auto_backup_config(directory=str(tmp_path / "file" / "x"))
        before = state(col)

        with pytest.raises(BackupError, match="Nothing was restored"):
            bs.restore_backup(path)

        assert state(col) == before

    def test_it_is_a_single_undo_step(self, col, deck, study, tmp_path):
        path = tmp_path / "b.zip"
        bs.create_backup(path, with_deck=True)
        study(deck.notes()["Ana_1"], interval=77)
        before = state(col)
        bs.restore_backup(path)
        assert col.undo_status().undo == "Restore Sheets2Anki backup"

        col.undo()

        assert state(col) == before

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

    def test_a_deck_connected_later_outside_of_the_root_stays(
        self, col, deck, connect, tmp_path
    ):
        path = tmp_path / "b.zip"
        bs.create_backup(path, with_deck=True)
        later = connect("SHEET2", "Physics")
        later.sync(ROW)
        col.decks.rename(col.decks.get(later.deck_id), "Mine::Physics")
        note = later.notes()["Ana_1"]

        bs.restore_backup(path)

        assert cm.get_remote_decks().keys() == {deck.key}
        assert col.decks.name(note.cards()[0].did).startswith("Mine::Physics")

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

    def test_a_card_the_user_moved_away_meanwhile(self, col, deck, study, tmp_path):
        """It is not in a deck that is replaced, so it stays, and is not duplicated."""
        path = tmp_path / "b.zip"
        bs.create_backup(path, with_deck=True)
        note = deck.notes()["Ana_1"]
        col.set_deck([note.cards()[0].id], col.decks.id("Mine"))
        study(note, interval=99)
        note["ANSWER"] = "changed"
        col.update_note(note)
        # Anki compares the modification times, which have a resolution of a second.
        col.db.execute("update notes set mod = mod + 60 where id = ?", note.id)

        bs.restore_backup(path)

        assert col.note_count() == 2
        note = col.get_note(note.id)
        assert note["ANSWER"] == "A!"
        assert [(col.decks.name(c.did), c.ivl) for c in note.cards()] == [("Mine", 99)]

    @pytest.mark.parametrize("deleted_since", [False, True])
    def test_cards_in_a_filtered_deck(self, col, deck, tmp_path, deleted_since):
        cram = col.decks.new_filtered("Cram")
        config = col.decks.get(cram)
        config["terms"] = [["deck:Sheets2Anki", 100, 0]]
        col.decks.save(config)
        col.sched.rebuild_filtered_deck(cram)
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
        """Those were written by Anki's old exporter, and contain API keys."""
        exporter = AnkiPackageExporter(col)
        exporter.did = col.decks.id("Sheets2Anki")
        exporter.includeSched = True
        exporter.includeMedia = True
        exporter.exportInto(str(tmp_path / "old.apkg"))
        meta = cm.get_meta()
        meta["config"]["ai_assistance_api_keys"] = {"gemini": "old key"}
        info = {"version": "2.0", "apkg_included": True, "config_only": False}
        with zipfile.ZipFile(tmp_path / "old.zip", "w") as archive:
            archive.write(tmp_path / "old.apkg", bs.DECK_FILE)
            archive.writestr(bs.INFO_FILE, json.dumps(info))
            archive.writestr(bs.SETTINGS_FILE, json.dumps(meta))
            archive.writestr("config/config.json", '{"config": {"debug": true}}')
        before = [row[:3] + row[5:8] for row in state(col)]
        study(deck.notes()["Ana_1"], interval=1)

        bs.restore_backup(tmp_path / "old.zip")

        assert [row[:3] + row[5:8] for row in state(col)] == before
        assert cm.get_ai_assistance_config()["api_key"] == "old key"
        assert not (tmp_path / "addon" / "config.json").exists()


class TestRestoringSettings:
    def test_notes_are_not_touched(self, col, deck, study, folder, tmp_path):
        path = tmp_path / "b.zip"
        bs.create_backup(path, with_deck=True)
        cm.set_timer_position("hidden")
        cm.set_ai_assistance_config(service="gemini", api_key="current key")
        cm.disconnect_deck(deck.url, remember=False)
        before = state(col)

        safety = bs.restore_settings(path)

        assert state(col) == before
        assert cm.get_timer_position() == "between_sections"
        assert cm.get_ai_assistance_config()["api_key"] == "current key"
        assert deck.sync(ROW, ("2", "Q2?", "A2!", "true", "Ana")).unchanged == 2
        assert not bs.read_backup(safety).has_deck
        assert bs.read_backup(safety).settings["config"]["timer_position"] == "hidden"

    def test_data_of_anki_itself_stays(self, deck, tmp_path):
        bs.create_backup(tmp_path / "b.zip", with_deck=False)
        cm.save_meta({**cm.get_meta(), "mod": 999})

        bs.restore_settings(tmp_path / "b.zip")

        assert cm.get_meta()["mod"] == 999

    def test_damaged_settings_can_be_restored(self, deck, addon_dir, tmp_path):
        """This is when a backup is needed most."""
        bs.create_backup(tmp_path / "b.zip", with_deck=False)
        meta = cm.get_meta()
        (addon_dir / "meta.json.bak").unlink()
        (addon_dir / "meta.json").write_text("{damaged")
        with pytest.raises(cm.MetaStoreError):
            cm.get_meta()

        bs.restore_settings(tmp_path / "b.zip")

        assert cm.get_meta() == meta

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
        assert deck.deck_id == (999 if has_foreign_card else found)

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
    col, addon_dir, folder
):
    (addon_dir / "meta.json.bak").unlink(missing_ok=True)
    (addon_dir / "meta.json").write_text("{damaged")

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
