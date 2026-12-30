"""The backup window must tell the truth about what happened."""

import json
import os
import threading
import zipfile
from datetime import datetime
from pathlib import Path

import pytest
from aqt.qt import Qt
from aqt.qt import QTextDocumentFragment
from PyQt6.QtTest import QTest

from src import backup_system
from src import config_manager as cm
from src.compat import QFileDialog
from src.compat import QProgressDialog
from src.compat import QPushButton
from src.note_types import update_existing_note_type_templates
from src.ui import backup_dialog
from src.ui.backup_dialog import BackupDialog

pytestmark = pytest.mark.integration

ROW = ("1", "Q?", "A!", "true", "Ana")


@pytest.fixture
def deck(connect, students, folder):
    """A synchronized deck."""
    students("Ana")
    connected = connect()
    connected.sync(ROW)
    return connected


@pytest.fixture
def choose(monkeypatch):
    """Answers the file dialogs, and returns where they started."""
    started = []

    def answer(path):
        def pick(_parent, _title, start, *_filter):
            started.append(start)
            return str(path)

        monkeypatch.setattr(
            QFileDialog, "getOpenFileName", lambda *args: (pick(*args), "")
        )
        monkeypatch.setattr(QFileDialog, "getExistingDirectory", pick)
        return started

    return answer


def click(dialog, text, number=0):
    """Clicks a button of the dialog."""
    [b for b in dialog.findChildren(QPushButton) if b.text() == text][number].click()


def execute(dialog, card):
    """Clicks the button of one of the four cards."""
    names = ["Simple Backup", "Complete Backup", "Restore Settings", "Full Restore"]
    click(dialog, "Execute", names.index(card))


def was_closed(dialog):
    """Checks that the dialog was accepted."""
    return bool(dialog.result())


class TestCreating:
    @pytest.mark.parametrize("content", ["Simple", "Complete"])
    def test_success(self, deck, dialogs, folder, content):
        dialog = BackupDialog()

        execute(dialog, f"{content} Backup")

        (backup,) = backup_system.summarize_backup_folder().backups
        assert backup.kind == backup_system.MANUAL
        assert backup.has_deck == (content == "Complete")
        assert f"{content} backup created successfully!" in dialogs.text
        assert str(backup.path) in dialogs.text
        assert backup.path.name in dialog.backup_status_label.text()

    @pytest.mark.parametrize("content", ["Simple", "Complete"])
    @pytest.mark.parametrize("has_mobile_support", [False, True])
    def test_the_api_key(self, col, deck, dialogs, content, has_mobile_support):
        # Regression: "backups do not contain your API keys", although it was in the cards.
        cm.set_ai_assistance_config(
            enabled=True, mobile_enabled=has_mobile_support, api_key="secret-key"
        )
        deck.sync(ROW)
        update_existing_note_type_templates(col)

        execute(BackupDialog(), f"{content} Backup")

        is_in_backup = content == "Complete" and has_mobile_support
        assert ("Do not share this file" in dialogs.text) == is_in_backup
        assert ("do not contain your API keys" in dialogs.text) != is_in_backup

    def test_there_are_no_cards_yet(self, col, dialogs, folder):
        execute(BackupDialog(), "Complete Backup")

        assert "Simple backup created" in dialogs.text
        assert "There are no cards yet" in dialogs.text

    def test_a_failure_is_shown(self, col, deck, dialogs, folder, monkeypatch):
        """A failed export used to be reported as a successful backup."""

        def fail(**_):
            raise OSError("No space left on device")

        monkeypatch.setattr(col, "export_anki_package", fail)
        execute(BackupDialog(), "Complete Backup")

        assert "Backup Failed" in dialogs.text
        assert "No space left on device" in dialogs.text
        assert "successfully" not in dialogs.text
        assert backup_system.summarize_backup_folder().backups == []

    def test_an_error_without_a_text(self, dialogs, monkeypatch, col):
        def fail(*_):
            raise KeyError

        monkeypatch.setattr(backup_system, "create_backup_in_folder", fail)
        execute(BackupDialog(), "Simple Backup")

        assert "KeyError()" in dialogs.text

    def test_the_work_is_done_on_this_thread_behind_a_message(self, col, monkeypatch):
        """Anki's collection must not be used from a thread of our own."""
        dialog = BackupDialog()
        seen = []

        def look(*_):
            (busy,) = dialog.findChildren(QProgressDialog)
            seen.append((threading.current_thread(), busy.isVisible()))
            return "path", True

        monkeypatch.setattr(backup_system, "create_backup_in_folder", look)
        execute(dialog, "Simple Backup")

        assert seen == [(threading.main_thread(), True)]
        assert not any(d.isVisible() for d in dialog.findChildren(QProgressDialog))


class TestRestoring:
    @pytest.mark.parametrize("card", ["Restore Settings", "Full Restore"])
    def test_success(self, mw, deck, dialogs, choose, tmp_path, card):
        backup_system.create_backup(tmp_path / "b.zip", with_deck=True)
        cm.set_auto_backup_config(max_files=7, enabled=False)
        started = choose(tmp_path / "b.zip")
        dialog = BackupDialog()
        dialogs.answer(True)

        execute(dialog, card)

        (safety,) = backup_system.summarize_backup_folder().backups
        assert safety.kind == backup_system.SAFETY
        assert "Restore Complete" in dialogs.text
        assert str(safety.path) in dialogs.text
        assert "card(s)" not in dialogs.text
        assert started == [cm.get_auto_backup_directory()]
        assert mw.reset.called  # The card on the screen may have another design now.
        assert "still have the old settings" not in dialogs.text
        assert "other devices" not in dialogs.text
        assert "another tab" not in dialogs.text

        # The window shows what was restored, so saving it does not undo the restore.
        assert dialog.max_files_spin.value() == 50
        assert dialog.auto_backup_check.isChecked()
        click(dialog, "✓ Save")
        assert cm.get_auto_backup_config()["max_files"] == 50

    @pytest.mark.parametrize("card", ["Restore Settings", "Full Restore"])
    def test_the_user_changes_their_mind(self, deck, dialogs, choose, tmp_path, card):
        before = cm.get_meta()
        choose("")
        execute(BackupDialog(), card)
        assert dialogs.shown == []

        backup_system.create_backup(tmp_path / "b.zip", with_deck=True)
        choose(tmp_path / "b.zip")
        dialogs.answer(False)
        execute(BackupDialog(), card)

        assert len(dialogs.shown) == 1
        assert cm.get_meta() == before
        assert not (tmp_path / "backups").exists() or not list(
            (tmp_path / "backups").iterdir()
        )

    def test_cards_of_the_user_are_mentioned(
        self, mw, deck, dialogs, choose, add_basic, tmp_path
    ):
        backup_system.create_backup(tmp_path / "b.zip", with_deck=True)
        add_basic("Sheets2Anki::Mine")
        choose(tmp_path / "b.zip")
        dialogs.answer(True)

        execute(BackupDialog(), "Full Restore")

        assert "Cards of your own that are not in the backup" in dialogs.text
        assert "1 card(s) that are not in the backup were kept." in dialogs.text

    def test_deleted_cards_are_mentioned(self, deck, dialogs, choose, tmp_path):
        """No synchronization creates them again if their rows are not marked any more."""
        backup_system.create_backup(tmp_path / "b.zip", with_deck=True)
        deck.sync(ROW, ("2", "Q2?", "A2!", "true", "Ana"))
        choose(tmp_path / "b.zip")
        dialogs.answer(True)

        execute(BackupDialog(), "Full Restore")

        question, result = dialogs.texts
        assert "only for rows that are still marked for it" in question
        assert (
            "1 card(s) the add-on had created since the backup were deleted." in result
        )

    @pytest.mark.parametrize("card", ["Restore Settings", "Full Restore"])
    def test_mobile_support_is_not_turned_on_again(
        self, deck, dialogs, choose, tmp_path, card
    ):
        cm.set_ai_assistance_config(
            enabled=True, mobile_enabled=True, service="gemini", api_key="SECRET"
        )
        backup_system.create_backup(tmp_path / "b.zip", with_deck=True)
        cm.set_ai_assistance_config(mobile_enabled=False)
        choose(tmp_path / "b.zip")
        dialogs.answer(True)

        execute(BackupDialog(), card)

        assert "the AI buttons also worked on your other devices" in dialogs.text

    @pytest.mark.parametrize("card", ["Restore Settings", "Full Restore"])
    @pytest.mark.parametrize(
        ("row", "told"),
        [
            (("1", "Something else", "x"), "may lead to another tab:\n• Biology"),
            (ROW, "add it again with the link of that tab:\n• Biology"),
        ],
    )
    def test_another_tab_was_connected(
        self, deck, connect, remote_deck, dialogs, choose, tmp_path, card, row, told
    ):
        """It has a deck of its own, or has gone on with this one."""
        backup_system.create_backup(tmp_path / "b.zip", with_deck=True)
        cm.disconnect_deck(deck.url)
        connect(gid="8", content=remote_deck(row))
        choose(tmp_path / "b.zip")
        dialogs.answer(True)

        execute(BackupDialog(), card)

        assert told in dialogs.text
        assert dialogs.text.count("• Biology") == 1

    @pytest.mark.parametrize(
        ("names", "told"),
        [
            ("other_links", "As in the backup"),
            ("kept_links", "their notes have gone on with it"),
            ("new_links", "another link than before, and than in the backup"),
            ("separate_decks", "both decks are here now, next to each other"),
        ],
    )
    def test_what_became_of_the_spreadsheets(self, folder, dialogs, names, told):
        restored = backup_system.Restored("b.zip", **{names: ("Biology", "<i>")})

        BackupDialog()._show_restored("Restored.", restored)

        assert told in dialogs.text
        assert dialogs.text.count("📑") == 1
        assert "\n• Biology\n• <i>" in dialogs.text

    @pytest.mark.parametrize("card", ["Restore Settings", "Full Restore"])
    def test_cards_that_do_not_have_the_settings_yet(
        self, col, deck, dialogs, choose, tmp_path, card
    ):
        note_type = deck.notes()["Ana_1"].note_type()
        field = next(f for f in note_type["flds"] if f["name"] == "HTML IMAGE")
        col.models.remove_field(note_type, field)
        col.models.update_dict(note_type)
        backup_system.create_backup(tmp_path / "b.zip", with_deck=True)
        choose(tmp_path / "b.zip")
        dialogs.answer(True)

        execute(BackupDialog(), card)

        assert "still have the old settings" in dialogs.text
        assert f"{note_type['name']}: lacks HTML IMAGE" in dialogs.text

    def test_a_file_that_is_not_a_backup(self, deck, dialogs, choose, tmp_path):
        (tmp_path / "b.zip").write_text("something else")
        choose(tmp_path / "b.zip")
        dialogs.answer(True)
        before = cm.get_meta()

        execute(BackupDialog(), "Restore Settings")

        assert "Restore Failed" in dialogs.text
        assert "Restore Complete" not in dialogs.text
        assert cm.get_meta() == before

    def test_a_full_restore_needs_a_complete_backup(
        self, mw, deck, dialogs, choose, tmp_path
    ):
        """It used to delete the decks and then report success."""
        backup_system.create_backup(tmp_path / "b.zip", with_deck=False)
        choose(tmp_path / "b.zip")
        dialogs.answer(True)

        execute(BackupDialog(), "Full Restore")

        assert "Restore Failed" in dialogs.text
        assert "contains only settings" in dialogs.text
        assert "Restore Complete" not in dialogs.text
        assert deck.notes().keys() == {"Ana_1"}

    @pytest.mark.parametrize("is_logged_in", [False, True])
    def test_ankiweb_has_to_choose_a_side(
        self, mw, col, deck, dialogs, choose, tmp_path, is_logged_in
    ):
        backup_system.create_backup(tmp_path / "b.zip", with_deck=True)
        choose(tmp_path / "b.zip")
        mw.pm.sync_auth.return_value = object() if is_logged_in else None
        col.db.execute("update col set scm = 0, ls = 1")  # It was synchronized before.
        dialogs.answer(True)

        execute(BackupDialog(), "Full Restore")

        question, result = dialogs.texts
        warning = "Restoring decks keeps the next AnkiWeb sync from merging"
        assert (warning in question) == is_logged_in
        assert question.endswith("in the safety backup afterwards.") != is_logged_in
        assert "Restore Complete" in result
        notice = "The decks were replaced, so the next AnkiWeb sync cannot merge"
        assert (notice in result) == is_logged_in

    def test_damaged_settings_can_be_repaired(
        self, deck, dialogs, choose, damage_settings, tmp_path
    ):
        backup_system.create_backup(tmp_path / "b.zip", with_deck=False)
        damage_settings()
        choose(tmp_path / "b.zip")
        dialogs.answer(True)

        execute(BackupDialog(), "Restore Settings")

        assert "Restore Complete" in dialogs.text
        assert cm.get_remote_decks().keys() == {deck.key}


class TestStatus:
    def test_an_empty_folder(self, folder):
        dialog = BackupDialog()

        assert "No files found" in dialog.backup_status_label.text()

    def test_what_is_in_the_folder(self, folder):
        dialog = BackupDialog()
        (folder / "photo.png").touch()
        for name, with_deck, size, day in (
            ("sheets2anki_backup_auto_1.zip", False, 10_000, 1),
            ("sheets2anki_backup_safety_1.zip", False, 20_000, 3),
            ("sheets2anki_backup_safety_2.zip", True, 40_000, 2),
            ("sheets2anki_1.zip", True, 3_000_000, 1),
        ):
            path = folder / name
            with zipfile.ZipFile(path, "w") as archive:
                info = json.dumps({"apkg_included": with_deck}).ljust(size)
                archive.writestr(backup_system.INFO_FILE, info)
                if with_deck:
                    archive.writestr(backup_system.DECK_FILE, "")
            created = datetime(2026, 5, day, 13, 2, 1).timestamp()
            os.utime(path, (created, created))

        click(dialog, "Refresh Status")

        assert dialog.backup_status_label.text().split("<br>") == [
            "🧮 <b>Countings:</b>",
            "• Auto Full Backups: 0",
            "• Auto Simple Backups: 1",
            "• Manual Full Backups: 1",
            "• Manual Simple Backups: 0",
            "• Safety Full Backups: 1",
            "• Safety Simple Backups: 1",
            "• Other files: 1",
            "",
            "💾 <b>Sizes:</b>",
            "• Auto Backups: 9.9 KB",
            "• Manual Backups: 2.9 MB",
            "• Safety Backups: 59.0 KB",
            "• All Backups: 2.9 MB",
            "",
            "🕐 <b>Latest backup:</b>",
            "   sheets2anki_backup_safety_1.zip",
            "   Created: 2026-05-03 13:02:01",
        ]

    def test_only_other_files(self, folder):
        folder.mkdir()
        (folder / "photo.png").touch()

        dialog = BackupDialog()

        text = dialog.backup_status_label.text()
        assert "Other files: 1" in text
        assert "Latest backup" not in text

    def test_a_folder_that_cannot_be_used(self, tmp_path, choose):
        """The window must open, or there would be no way to pick another folder."""
        folder = tmp_path / "&lt;b&gt;file" / "x"  # Windows allows no "<" in a name.
        folder.parent.touch()
        with pytest.raises(OSError) as error:
            folder.mkdir(parents=True, exist_ok=True)
        cm.set_auto_backup_config(directory=str(folder))

        dialog = BackupDialog()

        status = dialog.backup_status_label
        text = QTextDocumentFragment.fromHtml(status.text()).toPlainText()
        assert text.replace("\u200b", "").endswith(f"cannot be used: {error.value}")
        # Regression: without a tag in it, Qt showed the text as "&#x27;/home/...".
        assert status.textFormat() == Qt.TextFormat.RichText
        dialog.dir_input.clear()
        started = choose(tmp_path / "other")
        click(dialog, "Browse...")
        assert dialog.dir_input.text() == str(tmp_path / "other")
        assert started == [str(Path.home())]
        # Closing the file dialog without a choice changes nothing.
        choose("")
        click(dialog, "Browse...")
        assert dialog.dir_input.text() == str(tmp_path / "other")


class TestSettings:
    def test_they_are_saved(self, folder):
        folder.mkdir()
        dialog = BackupDialog()
        assert dialog.auto_type_frame.isEnabled()
        dialog.radio_complete.setChecked(True)
        dialog.max_files_spin.setValue(3)
        dialog.auto_backup_check.setChecked(False)
        assert not dialog.auto_type_frame.isEnabled()
        assert not dialog.max_frame.isEnabled()

        click(dialog, "✓ Save")

        assert was_closed(dialog)
        assert cm.get_auto_backup_config() == {
            "enabled": False,
            "directory": str(folder),
            "max_files": 3,
            "type": "complete",
        }
        reopened = BackupDialog()
        assert reopened.radio_complete.isChecked()

    @pytest.mark.parametrize("field", ["dir_input", "max_files_spin"])
    def test_enter_saves_them(self, folder, field, dialogs):
        # Regression: Enter pressed the first button, which creates a backup.
        folder.mkdir()
        dialog = BackupDialog()
        dialog.show()

        QTest.keyClick(getattr(dialog, field), Qt.Key.Key_Return)

        assert was_closed(dialog) and not dialog.isVisible()
        assert dialogs.texts == []
        assert list(folder.iterdir()) == []

    @pytest.mark.parametrize("stored, shown", [(2**40, 99), (0, 1), (-5, 1), (7, 7)])
    def test_any_number_may_be_in_the_file(self, folder, stored, shown):
        # Regression: the window did not open.
        cm.set_auto_backup_config(max_files=stored)

        assert BackupDialog().max_files_spin.value() == shown

    def test_the_folder_can_be_reset(self, folder):
        """An empty field used to keep the old folder."""
        dialog = BackupDialog()
        dialog.dir_input.setText("  ")

        click(dialog, "✓ Save")

        assert cm.get_auto_backup_config()["directory"] == ""
        assert cm.get_auto_backup_directory().endswith("AutoBackups")

    @pytest.mark.parametrize("agrees", [False, True])
    def test_a_new_folder(self, tmp_path, dialogs, agrees):
        dialog = BackupDialog()
        dialog.dir_input.setText("~/new/folder")
        dialogs.answer(agrees)

        click(dialog, "✓ Save")

        assert "Directory Not Found" in dialogs.text
        assert (tmp_path / "home/new/folder").is_dir() == agrees
        assert was_closed(dialog) == agrees

    def test_a_folder_that_cannot_be_created(self, tmp_path, dialogs):
        (tmp_path / "file").touch()
        dialog = BackupDialog()
        dialog.dir_input.setText(str(tmp_path / "file" / "x"))
        dialogs.answer(True)

        click(dialog, "✓ Save")

        assert "Cannot Create Directory" in dialogs.text
        assert not was_closed(dialog)

    @pytest.mark.parametrize("folder", ["backups", "~nobody_here/backups"])
    def test_a_folder_without_its_full_path(self, dialogs, folder):
        """It would depend on how Anki was started."""
        dialog = BackupDialog()
        dialog.dir_input.setText(folder)

        click(dialog, "✓ Save")

        assert "full path" in dialogs.text
        assert not was_closed(dialog)

    def test_settings_that_cannot_be_written(self, folder, dialogs, monkeypatch):
        folder.mkdir()
        dialog = BackupDialog()
        dialog.max_files_spin.setValue(3)

        def fail(*_):
            raise OSError("disk full")

        monkeypatch.setattr(cm.meta_store, "_write_atomic", fail)
        click(dialog, "✓ Save")

        assert "Settings Not Saved" in dialogs.text
        assert not was_closed(dialog)


def test_it_opens_from_the_menu(mw, dialogs):
    backup_dialog.show_backup_dialog()

    (dialog,) = dialogs.shown
    assert isinstance(dialog, BackupDialog)
    assert dialog.parent() is mw
