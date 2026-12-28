"""The dialog in which the user sets up the Image Processor."""

import json
import threading
import urllib.error

import pytest
from aqt.qt import QApplication
from aqt.qt import QTimer

from src import config_manager as cm
from src.compat import DialogAccepted
from src.image_processor_script import SCRIPT_VERSION
from src.image_processor_script import script_for
from src.ui import image_processor_config_dialog as module
from src.ui.image_processor_config_dialog import ImageProcessorConfigDialog
from src.ui.image_processor_config_dialog import show_image_processor_config

pytestmark = pytest.mark.integration

URL = "https://script.google.com/macros/s/abc/exec"
READY = {"success": True, "version": SCRIPT_VERSION}


@pytest.fixture
def dialog():
    cm.set_image_processor_config(True, "KEY", URL)
    dialog = ImageProcessorConfigDialog()
    dialog.show()
    yield dialog
    dialog.close()


@pytest.fixture
def reply(web):
    """Queues the replies of ImgBB and of the script."""

    def queue(*replies):
        for data in replies:
            is_error = isinstance(data, Exception)
            web.respond(data if is_error else web.response(json.dumps(data)))

    return queue


def test_stored_settings_are_shown(dialog):
    assert dialog.enable_checkbox.isChecked()
    assert dialog.key_input.text() == "KEY"
    assert dialog.url_input.text() == URL


# =============================================================================
# SCRIPT
# =============================================================================


def test_copying_the_script(dialog, click, dialogs):
    dialog.key_input.setText(" NEW-KEY\n")

    click(dialog, "Copy Script")

    assert QApplication.clipboard().text() == script_for("NEW-KEY")
    assert "Script Copied!" in dialogs.text


def test_the_script_needs_the_key(dialog, click, dialogs):
    QApplication.clipboard().setText("before")
    dialog.key_input.clear()

    click(dialog, "Copy Script")

    assert QApplication.clipboard().text() == "before"
    assert "enter your ImgBB API key first" in dialogs.text


# =============================================================================
# TEST
# =============================================================================


class TestTheTest:
    def run(self, dialog, click):
        click(dialog, "Test Configuration")
        assert dialog.test_button.isEnabled()
        return dialog.test_result.text().splitlines()

    def test_everything_works(self, dialog, click, web, reply):
        # What is typed counts, not what is stored.
        dialog.key_input.setText("NEW-KEY")
        reply({"success": True}, READY)

        assert self.run(dialog, click) == [
            "✓ The ImgBB API key is valid.",
            "✓ The Web App answers.",
            "✅ Everything works. You can save the settings.",
        ]
        imgbb, script = web.requests
        assert b"key=NEW-KEY" in imgbb.data
        assert (script.full_url, script.data) == (URL, b'{"imgbb_api_key": "NEW-KEY"}')
        assert cm.get_image_processor_config()["imgbb_api_key"] == "KEY"

    def test_an_old_script(self, dialog, click, reply):
        reply({"success": True}, {"success": True, "version": "3.0"})

        assert "Another version of the script" in self.run(dialog, click)[-1]

    def test_a_wrong_key(self, dialog, click, web, reply):
        reply({"success": False, "error": {"message": "<b>Invalid</b> key"}})

        assert self.run(dialog, click) == ["❌ <b>Invalid</b> key"]
        assert len(web.requests) == 1

    def test_the_script_does_not_answer(self, dialog, click, reply):
        reply({"success": True}, urllib.error.URLError("no route"))

        assert self.run(dialog, click) == [
            "✓ The ImgBB API key is valid.",
            "❌ Connection error: no route",
        ]

    @pytest.mark.parametrize("missing", ["key_input", "url_input"])
    def test_incomplete(self, dialog, click, web, missing):
        getattr(dialog, missing).setText(" ")

        assert "first" in self.run(dialog, click)[-1]
        assert web.requests == []

    @pytest.mark.parametrize("field", ["key_input", "url_input"])
    def test_a_change_after_it(self, dialog, click, reply, field):
        # Regression: "Everything works" stayed there, next to another key.
        before = dialog.test_result.text()
        reply({"success": True}, READY)
        self.run(dialog, click)

        getattr(dialog, field).insert("x")

        assert (
            dialog.test_result.text() == before == "Checks the API key and the Web App."
        )

    def test_a_change_meanwhile(self, dialog, click, monkeypatch, web):
        released = threading.Event()
        monkeypatch.setattr(module, "check_imgbb_key", lambda _: released.wait(10))
        QTimer.singleShot(50, lambda: dialog.key_input.setText("OTHER"))

        assert self.run(dialog, click) == ["Checks the API key and the Web App."]

        released.set()
        assert web.requests == []

    def test_closing_the_dialog_meanwhile(self, dialog, click, monkeypatch):
        released = threading.Event()
        monkeypatch.setattr(module, "check_imgbb_key", lambda _: released.wait(10))
        QTimer.singleShot(50, dialog.reject)

        self.run(dialog, click)

        released.set()


# =============================================================================
# SAVING
# =============================================================================


class TestSaving:
    def test_settings(self, dialog, click, dialogs):
        dialog.key_input.setText(" NEW-KEY\n")
        dialog.url_input.setText(f"{URL} ")

        click(dialog, "Save")

        assert dialog.result() == DialogAccepted
        assert cm.get_image_processor_config() == {
            "enabled": True,
            "imgbb_api_key": "NEW-KEY",
            "webapp_url": URL,
        }
        assert "now processed before each synchronization" in dialogs.text

    def test_turning_it_off(self, dialog, click, dialogs):
        dialog.enable_checkbox.click()
        dialog.url_input.clear()

        click(dialog, "Save")

        assert cm.get_image_processor_config() == {
            "enabled": False,
            "imgbb_api_key": "KEY",
            "webapp_url": "",
        }
        assert "no longer processed" in dialogs.text

    @pytest.mark.parametrize(
        "field, text, message",
        [
            ("key_input", " ", "API key is missing"),
            ("url_input", "", "URL is missing or incomplete"),
            # Addresses that are easily mistaken for the right one
            ("url_input", URL.replace("exec", "dev"), "URL is missing or incomplete"),
            ("url_input", "https://script.google.com/home", "missing or incomplete"),
            ("url_input", URL.replace("https", "http"), "missing or incomplete"),
            ("url_input", URL.replace("abc", "a…c"), "missing or incomplete"),
            ("url_input", URL.replace("abc", "abç"), "missing or incomplete"),
            ("url_input", URL.replace("abc", "a b"), "missing or incomplete"),
        ],
    )
    def test_incomplete(self, dialog, click, dialogs, field, text, message):
        getattr(dialog, field).setText(text)

        click(dialog, "Save")

        assert dialog.isVisible()
        assert message in dialogs.text
        assert cm.get_image_processor_config()["webapp_url"] == URL

    def test_the_address_of_a_workspace_account(self, dialog, click):
        url = "https://script.google.com/a/macros/school.org/s/abc/exec"
        dialog.url_input.setText(url)

        click(dialog, "Save")

        assert cm.get_image_processor_config()["webapp_url"] == url

    def test_a_failure_keeps_the_dialog_open(self, dialog, click, dialogs, read_only):
        click(dialog, "Save")

        assert dialog.isVisible()
        assert "Settings Not Saved" in dialogs.text


def test_the_result_tells_whether_something_was_saved(dialogs):
    assert show_image_processor_config() is False
    dialogs.answer(DialogAccepted)
    assert show_image_processor_config() is True
