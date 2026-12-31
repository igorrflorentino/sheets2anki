"""The debug log: only on request, limited in size, and safe to share."""

import json

import pytest

from src import config_manager
from src import debug
from src import paths

pytestmark = pytest.mark.unit


@pytest.fixture
def log(addon_dir):
    return addon_dir / paths.DEBUG_LOG_NAME


@pytest.fixture
def enabled():
    config_manager.update_settings(debug=True)


def test_nothing_is_recorded_by_default(log):
    debug.add_debug_message("hello")

    assert debug.debug_manager.messages == []
    assert not log.exists()
    assert not debug.is_debug_enabled()


def test_messages_go_to_memory_console_and_file(log, enabled, capsys):
    debug.add_debug_message("hello", "SYNC")

    assert debug.is_debug_enabled()
    (line,) = debug.debug_manager.messages
    assert line.endswith("[SYNC] hello")
    assert line in capsys.readouterr().out
    assert log.read_text("utf-8").splitlines()[-1] == line


def test_the_setting_is_followed_at_once(log, enabled):
    debug.add_debug_message("one")
    config_manager.update_settings(debug=False)
    debug.add_debug_message("two")

    assert "one" in log.read_text("utf-8")
    assert "two" not in log.read_text("utf-8")


def test_secrets_are_hidden(log, enabled):
    debug.add_debug_message(
        "https://docs.google.com/spreadsheets/d/1AbCdEfGhIjKl/edit?key=SECRET&x=1"
    )

    text = log.read_text("utf-8")
    assert "/d/1AbC…/edit" in text
    assert "EfGhIjKl" not in text
    assert "SECRET" not in text


@pytest.mark.parametrize(
    "link",
    [
        "https://docs.google.com/spreadsheets/d/ABCDsecret_id-1/edit#gid=0",
        "https://docs.google.com/spreadsheets/u/0/d/ABCDsecret_id-1/edit",
        "https://docs.google.com/a/school.com/spreadsheets/u/12/d/ABCDsecret_id-1",
        # Regression: these were written in full.
        "https://docs.google.com/spreadsheets/d/e/ABCDsecret_id-1/pubhtml",
        "https://script.google.com/macros/s/ABCDsecret_id-1/exec",
        "https://script.google.com/a/macros/school.com/s/ABCDsecret_id-1/exec",
    ],
)
def test_links_are_shortened(link):
    assert debug.redact(f"Error: '{link}'.") == "Error: '{}'.".format(
        link.replace("ABCDsecret_id-1", "ABCD…")
    )


def test_a_damaged_configuration_only_turns_logging_off(addon_dir):
    (addon_dir / "meta.json").write_text("{damaged", encoding="utf-8")

    debug.add_debug_message("hello")

    assert debug.debug_manager.messages == []


def test_a_console_without_unicode_is_no_problem(log, enabled, monkeypatch):
    def fail(*_, **__):
        raise UnicodeEncodeError("charmap", "é", 0, 1, "unsupported")

    monkeypatch.setattr("builtins.print", fail)
    debug.add_debug_message("é")

    assert "é" in log.read_text("utf-8")


def test_a_log_that_cannot_be_written_is_no_problem(log, enabled, capsys):
    log.mkdir()

    debug.add_debug_message("hello")

    assert "Error writing log" in capsys.readouterr().out


def test_a_long_log_is_rotated(log, enabled, monkeypatch):
    monkeypatch.setattr(debug, "MAX_LOG_BYTES", 10)
    debug.add_debug_message("first")
    debug.add_debug_message("second")

    assert "first" not in log.read_text("utf-8")
    assert "first" in log.with_name(log.name + ".old").read_text("utf-8")


class TestSessions:
    def test_logs_accumulate(self, log, enabled):
        debug.initialize_debug_log()
        debug.add_debug_message("before")
        debug.initialize_debug_log()

        text = log.read_text("utf-8")
        assert "before" in text
        assert "NEW DEBUG SESSION" in text

    def test_logs_start_over(self, log, enabled):
        config_manager.set_accumulate_logs(False)
        debug.add_debug_message("before")
        debug.initialize_debug_log()

        assert "before" not in log.read_text("utf-8")

    def test_nothing_is_created_while_disabled(self, log):
        debug.initialize_debug_log()

        assert not log.exists()

    def test_the_log_can_be_emptied(self, log, enabled):
        old = log.with_name(log.name + ".old")
        old.write_text("long ago", encoding="utf-8")
        debug.add_debug_message("before")

        assert debug.clear_debug_log() is True

        assert debug.get_debug_log_path() == str(log)
        assert "before" not in log.read_text("utf-8")
        assert not old.exists()

    def test_the_log_cannot_be_emptied(self, log, enabled, capsys):
        log.mkdir()

        assert debug.clear_debug_log() is False
        assert "Error deleting log" in capsys.readouterr().out


def test_the_setting_survives_an_external_change(addon_dir, enabled):
    """Anki writes to the same file, for example when the add-on is disabled."""
    assert debug.is_debug_enabled()
    path = addon_dir / "meta.json"
    meta = json.loads(path.read_text("utf-8"))
    meta["config"]["debug"] = False
    meta["disabled"] = True
    path.write_text(json.dumps(meta), encoding="utf-8")

    assert not debug.is_debug_enabled()
