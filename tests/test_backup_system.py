"""Backups must contain everything they claim, and nothing happens with a damaged one."""

import contextlib
import json
import os
import shutil
import tempfile
import time
import zipfile
from datetime import datetime
from pathlib import Path

import pytest
from anki.collection import Collection

from src import anki_ops
from src import backup_system as bs
from src import config_manager as cm
from src import decks
from src.backup_system import BackupError
from src.note_types import card_types_with_api_key
from src.note_types import update_existing_note_type_templates
from tests.backups import ROW
from tests.backups import edit_zip
from tests.backups import old_backup
from tests.backups import state

pytestmark = pytest.mark.integration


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

    @pytest.mark.parametrize("texts", [["Ana_1"], ["Ana_1"] * 40])
    def test_a_damaged_note(self, col, deck, tmp_path, texts):
        """It has too few or too many texts until Anki checks the database."""
        note_id = deck.notes()["Ana_1"].id
        col.db.execute(
            "update notes set flds = ? where id = ?", "\x1f".join(texts), note_id
        )

        # Regression: there was no backup at all.
        assert bs.create_backup(tmp_path / "b.zip", with_deck=True)
        bs.restore_backup(tmp_path / "b.zip")

        col.fix_integrity()
        assert deck.notes()["Ana_1"].id == note_id

    @pytest.fixture
    def locked(self, tmp_path, monkeypatch):
        """
        The folder for temporary files. Another program reads the decks there, such as a
        virus scanner. On Windows, nobody can delete them then.
        """
        folder = tmp_path / "temporary"
        folder.mkdir()
        monkeypatch.setattr(tempfile, "tempdir", str(folder))
        delete = os.unlink

        def delete_others(path, **options):
            if Path(path).name == bs.DECK_FILE:
                raise PermissionError(32, "used by another process", path)
            delete(path, **options)

        monkeypatch.setattr(os, "unlink", delete_others)
        return folder

    def test_another_program_reads_the_decks(self, col, deck, study, tmp_path, locked):
        path = tmp_path / "b.zip"

        assert bs.create_backup(path, with_deck=True)
        before = state(col)
        study(deck.notes()["Ana_1"], interval=77)
        # Regression: this seemed to fail, although everything was restored.
        bs.restore_backup(path)

        assert state(col) == before
        # The backup, the safety backup, and what was restored
        assert len([*locked.rglob(bs.DECK_FILE)]) == 3

    def test_another_program_reads_the_decks_of_an_old_backup(
        self, col, deck, tmp_path, locked
    ):
        col.decks.rename(deck.deck_id, "Sheets2Anki::Renamed")
        old_backup(col, tmp_path / "old.zip")

        [info] = bs.read_backup(tmp_path / "old.zip").settings["decks"].values()

        assert info["local_deck_name"] == "Sheets2Anki::Renamed"
        assert len([*locked.rglob(bs.DECK_FILE)]) == 1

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

    @pytest.mark.parametrize("left", [["collection.anki2"], [], None])
    def test_decks_that_could_not_be_exported(self, col, deck, folder, tmp_path, left):
        """Version 3.0.3 saved what there was, and reported success."""
        path, package = tmp_path / "b.zip", tmp_path / "b.apkg"
        old_backup(col, path, apkg_included=False)
        if left is None:
            package.write_bytes(b"")
        else:
            lost = {"collection.anki2", "collection.anki21", "media"}.difference(left)
            edit_zip(package, **dict.fromkeys(lost))
        edit_zip(path, **{bs.DECK_FILE: package.read_bytes()})
        before, meta = state(col), cm.get_meta()

        # Regression: this "restored" nothing but a note that Anki puts into packages.
        with pytest.raises(BackupError, match="only settings, no decks"):
            bs.restore_backup(path)

        assert (state(col), cm.get_meta()) == (before, meta)
        folder.mkdir()
        shutil.copy(path, folder / "sheets2anki_1.zip")
        # Regression: it counted as a full backup.
        assert not bs.summarize_backup_folder().count(bs.MANUAL, has_deck=True)
        assert bs.summarize_backup_folder().count(bs.MANUAL, has_deck=False) == 1
        cm.save_global_student_config(["Bia"])
        bs.restore_settings(path)
        assert cm.get_enabled_students() == ["Ana"]

    def test_pictures_that_could_not_be_exported(self, col, deck, study, tmp_path):
        path, package = tmp_path / "b.zip", tmp_path / "b.apkg"
        old_backup(col, path, apkg_included=False)
        edit_zip(package, media=None)
        edit_zip(path, **{bs.DECK_FILE: package.read_bytes()})
        before = state(col)
        study(deck.notes()["Ana_1"], interval=77)

        bs.restore_backup(path)

        assert state(col) == before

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
        assert restored == bs.Restored(restored.safety_backup)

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

    def test_the_settings_are_damaged_at_once(
        self, deck, tmp_path, monkeypatch, damage_settings, restore
    ):
        # Regression: a restore that was complete was reported as failed.
        @contextlib.contextmanager
        def damaged_afterwards():
            with cm.undone_on_failure():
                yield
            damage_settings()

        bs.create_backup(tmp_path / "b.zip", with_deck=True)
        monkeypatch.setattr(bs, "undone_on_failure", damaged_afterwards)

        [problem] = restore(tmp_path / "b.zip").problems

        assert "meta.json is damaged" in problem

    @pytest.mark.parametrize("gid", [None, "8"])
    @pytest.mark.parametrize("has_other_rows", [False, True])
    def test_another_tab_was_connected(
        self, deck, connect, remote_deck, tmp_path, restore, has_other_rows, gid
    ):
        # Regression: nobody told that the next sync uses the tab of the backup again.
        bs.create_backup(tmp_path / "b.zip", with_deck=True)
        cm.disconnect_deck(deck.url)
        rows = (
            [("1", "Something else", "x", "true", "Ana")] if has_other_rows else [ROW]
        )
        connect(gid=gid, content=remote_deck(*rows))
        connect("SHEET2", "Physics", gid="1")

        restored = restore(tmp_path / "b.zip")

        # A tab with a deck of its own does not go on with the one in the backup.
        is_back = gid is not None and has_other_rows
        assert restored.other_links == (("Biology",) if is_back else ())
        is_kept = gid is not None and not has_other_rows
        assert restored.kept_links == (("Biology",) if is_kept else ())
        assert deck.info["sheet_gid"] == (gid if is_kept else None)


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
        assert deck.info["note_types_checked"] is False
        # In a full restore, Anki may give the deck another id.
        may_differ = ("local_deck_id", "local_deck_name", "other_deck_ids")
        for settings in (now := cm.get_meta(), meta):
            for key in (*may_differ, "note_types_checked"):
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
    @pytest.mark.parametrize("has_marks", [False, True])
    def test_a_deck_with_another_id(
        self, col, deck, add_basic, tmp_path, has_marks, has_foreign_card
    ):
        """The settings come from another collection, so the ids do not match."""
        if not has_marks:
            deck.as_in_303()
        cm.update_deck_info(deck.key, local_deck_id=999)
        bs.create_backup(tmp_path / "b.zip", with_deck=False)
        if has_foreign_card:
            add_basic("Sheets2Anki::Biology")

        bs.restore_settings(tmp_path / "b.zip")

        # In the other collection, it is still that one.
        assert 999 in cm.local_deck_candidates(deck.info)
        found = decks.local_deck_ids(col).get(deck.key)
        is_certain = has_marks or not has_foreign_card
        name = "Sheets2Anki::Biology"
        assert found == (col.decks.id_for_name(name) if is_certain else None)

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

        assert first.info == {**entry, "note_types_checked": False}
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
