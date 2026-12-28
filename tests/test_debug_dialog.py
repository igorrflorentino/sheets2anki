"""The dialog with Debug Mode and its log."""

import pytest

from src import config_manager as cm
from src import debug
from src import paths
from src.ui import debug_dialog
from src.ui.debug_dialog import DebugModeDialog
from src.ui.debug_dialog import show_debug_mode_dialog

pytestmark = pytest.mark.integration


@pytest.fixture
def log(addon_dir):
    return addon_dir / paths.DEBUG_LOG_NAME


@pytest.fixture
def dialog():
    dialog = DebugModeDialog()
    dialog.show()
    yield dialog
    dialog.close()


def test_opening_changes_nothing(log, addon_dir, dialogs):
    # Regression: it saved the settings, and logged "enabled by user".
    cm.set_debug_enabled(True)
    before = (addon_dir / "meta.json").read_bytes()

    show_debug_mode_dialog()

    assert "Debug mode is ACTIVE" in dialogs.text
    assert (addon_dir / "meta.json").read_bytes() == before
    assert not log.exists()


def test_turning_it_on_and_off(dialog, log):
    assert "INACTIVE" in dialog.status_label.text()
    assert "does not exist yet" in dialog.log_viewer.toPlainText()

    dialog.debug_checkbox.click()

    assert cm.get_meta()["config"]["debug"] is True
    assert "is ACTIVE" in dialog.status_label.text()
    # The new entry is shown at once.
    assert "Debug mode ENABLED by user" in dialog.log_viewer.toPlainText()
    assert "Lines: 1" in dialog.path_label.text()

    dialog.debug_checkbox.click()

    assert cm.get_meta()["config"]["debug"] is False
    assert "INACTIVE" in dialog.status_label.text()
    assert log.read_text("utf-8").count("by user") == 1


def test_accumulating_logs(dialog):
    assert dialog.accumulate_checkbox.isChecked()

    dialog.accumulate_checkbox.click()

    assert cm.should_accumulate_logs() is False


@pytest.mark.parametrize("name", ["debug_checkbox", "accumulate_checkbox"])
def test_a_failure_to_save(dialog, dialogs, read_only, name):
    # Regression: this went round in circles until Python gave up.
    checkbox = getattr(dialog, name)
    before = checkbox.isChecked()

    checkbox.click()

    assert checkbox.isChecked() is before
    assert "INACTIVE" in dialog.status_label.text()
    assert len(dialogs.shown) == 1
    assert "Settings Not Saved" in dialogs.text


def test_a_failure_to_turn_it_off(log, dialogs, request):
    cm.set_debug_enabled(True)
    dialog = DebugModeDialog()
    request.getfixturevalue("read_only")

    dialog.debug_checkbox.click()

    assert "Settings Not Saved" in dialogs.text
    assert "is ACTIVE" in dialog.status_label.text()
    # Nothing in the log says that somebody has just turned it on.
    assert not log.exists()


class TestLog:
    def test_refresh_keeps_the_position(self, dialog, log, click):
        log.write_text("\n".join(f"line {i}" for i in range(500)), encoding="utf-8")
        click(dialog, "Refresh")
        assert "Size: 4.3 KB | Lines: 500" in dialog.path_label.text()
        scroll_bar = dialog.log_viewer.verticalScrollBar()
        assert scroll_bar.value() == 0

        click(dialog, "Scroll to End")
        end = scroll_bar.value()
        assert end == scroll_bar.maximum() > 0
        scroll_bar.setValue(end // 2)
        click(dialog, "Refresh")

        assert scroll_bar.value() == end // 2

    def test_damaged_text(self, dialog, log, click):
        # Regression: the dialog did not open.
        log.write_bytes(b"caf\xe9 [SYNC]")

        click(dialog, "Refresh")

        assert dialog.log_viewer.toPlainText() == "caf\ufffd [SYNC]"

    def test_an_empty_log(self, dialog, log, click):
        log.write_text("\n", encoding="utf-8")

        click(dialog, "Refresh")

        assert dialog.log_viewer.toPlainText() == "(Log is empty)"

    def test_a_log_that_cannot_be_read(self, dialog, log, click):
        log.mkdir()

        click(dialog, "Refresh")

        assert "Error loading log file" in dialog.log_viewer.toPlainText()

    def test_clearing(self, dialog, log, click, dialogs):
        cm.set_debug_enabled(True)
        debug.add_debug_message("private")
        click(dialog, "Refresh")

        click(dialog, "Clear Log")  # and then "Cancel"
        assert "private" in dialog.log_viewer.toPlainText()

        dialogs.answer(True)
        click(dialog, "Clear Log")
        assert "private" not in dialog.log_viewer.toPlainText()
        assert "private" not in log.read_text("utf-8")
        assert "cleared successfully" in dialogs.text

    def test_clearing_fails(self, dialog, click, dialogs, monkeypatch):
        monkeypatch.setattr(debug_dialog, "clear_debug_log", lambda: False)
        dialogs.answer(True)

        click(dialog, "Clear Log")

        assert "Log Not Cleared" in dialogs.text

    def test_the_folder(self, dialog, addon_dir, click, monkeypatch):
        opened = []
        monkeypatch.setattr(debug_dialog, "openFolder", opened.append)

        click(dialog, "Open Log Folder")

        assert opened == [str(addon_dir)]


@pytest.mark.parametrize(
    "size, text", [(0, "0 bytes"), (1536, "1.5 KB"), (5 * 1024 * 1024, "5.0 MB")]
)
def test_sizes(size, text):
    assert debug_dialog._readable_size(size) == text
