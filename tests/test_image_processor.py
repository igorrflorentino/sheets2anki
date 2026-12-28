"""Client of the script that turns images in a spreadsheet into links."""

import io
import json
import urllib.error
import urllib.parse
import urllib.request
from email.message import Message

import pytest

from src import config_manager as cm
from src.background import OperationCancelled
from src.image_processor import ImageProcessorError
from src.image_processor import check_imgbb_key
from src.image_processor import check_web_app
from src.image_processor import process_images
from src.image_processor import trigger_web_app
from src.image_processor_script import SCRIPT_VERSION

pytestmark = pytest.mark.unit

APP = "https://script.google.com/macros/s/abc/exec"
SHEET = "https://docs.google.com/spreadsheets/d/SHEET1/edit"
# Before the fixtures replace it
REAL_URLOPEN = urllib.request.urlopen


def http_error(code, body, reason="Bad Request"):
    return urllib.error.HTTPError(
        "https://x", code, reason, Message(), io.BytesIO(body.encode())
    )


@pytest.fixture
def reply(web):
    """Queues the next reply: a dictionary, plain text or an exception."""

    def queue(data):
        if isinstance(data, Exception):
            web.respond(data)
        else:
            text = data if isinstance(data, str) else json.dumps(data)
            web.respond(web.response(text, "application/json"))

    return queue


class TestWebApp:
    def test_request(self, web, reply):
        reply({"success": True, "message": "ok"})

        assert trigger_web_app(APP, {"a": 1}) == {"success": True, "message": "ok"}

        [request] = web.requests
        assert (request.full_url, request.get_method()) == (APP, "POST")
        assert request.headers["Content-type"] == "application/json"
        assert json.loads(request.data) == {"a": 1}

    @pytest.mark.parametrize(
        "error, message",
        [
            (http_error(404, "", "Not Found"), "HTTP Error 404: Not Found"),
            (http_error(400, '{"error": {"message": "Bad key"}}'), "400: Bad key"),
            (http_error(400, '["odd"]'), "400: Bad Request"),
            (urllib.error.URLError("no route"), "Connection error: no route"),
            (TimeoutError(), "Connection error: TimeoutError"),
        ],
    )
    def test_network_errors(self, reply, error, message):
        reply(error)

        with pytest.raises(ImageProcessorError, match=message):
            trigger_web_app(APP, {})

    def test_a_sign_in_page(self, reply):
        reply("<html>Sign in</html>")

        with pytest.raises(ImageProcessorError, match="access for 'Anyone'"):
            trigger_web_app(APP, {})

    def test_an_odd_reply(self, reply):
        reply("[1, 2]")

        with pytest.raises(ImageProcessorError, match="expected format"):
            trigger_web_app(APP, {})

    @pytest.mark.parametrize(
        "url",
        [
            # Copied from a page that shortens long links
            "https://script.google.com/macros/s/AKfycb…x/exec",
            "https://[script.google.com/macros/s/abc/exec",
        ],
    )
    def test_an_address_that_cannot_exist(self, monkeypatch, url):
        # Regression: the error of Python's own library stopped the whole sync.
        monkeypatch.setattr(urllib.request, "urlopen", REAL_URLOPEN)

        with pytest.raises(ImageProcessorError, match="Web App URL is not valid"):
            trigger_web_app(url, {})

    @pytest.mark.parametrize("url", ["http://script.google.com/x", "", "file:///etc"])
    def test_the_key_never_travels_unencrypted(self, web, url):
        with pytest.raises(ImageProcessorError, match="https://"):
            trigger_web_app(url, {"imgbb_api_key": "KEY"})
        with pytest.raises(ImageProcessorError, match="https://"):
            check_web_app(url, "KEY")
        assert web.requests == []

    @pytest.mark.parametrize(
        "answer, is_current",
        [
            ({"success": True, "version": SCRIPT_VERSION}, True),
            ({"success": True, "version": "1.2"}, False),
            # What the script answered before version 4.0
            (
                {
                    "success": False,
                    "message": "Missing spreadsheet_id in request payload",
                },
                False,
            ),
        ],
    )
    def test_check(self, web, reply, answer, is_current):
        reply(answer)

        assert check_web_app(APP, "KEY") is is_current
        assert json.loads(web.requests[0].data) == {"imgbb_api_key": "KEY"}

    @pytest.mark.parametrize(
        "answer, message",
        [
            ({"success": False, "version": "4.0", "message": "Wrong key"}, "Wrong key"),
            ({"success": False}, "unexpected data"),
        ],
    )
    def test_check_fails(self, reply, answer, message):
        reply(answer)

        with pytest.raises(ImageProcessorError, match=message):
            check_web_app(APP, "KEY")


class TestImgbbKey:
    def test_a_good_key(self, web, reply):
        reply({"success": True})

        check_imgbb_key("KEY&1")

        [request] = web.requests
        assert request.full_url == "https://api.imgbb.com/1/upload"
        assert request.headers["Content-type"] == "application/x-www-form-urlencoded"
        data = urllib.parse.parse_qs(request.data.decode())
        assert data["key"] == ["KEY&1"] and data["image"][0].startswith("iVBOR")
        assert data["expiration"] == ["60"]

    def test_a_bad_key(self, reply):
        reply(http_error(400, '{"error": {"message": "Invalid API v1 key."}}'))
        with pytest.raises(ImageProcessorError, match="Invalid API v1 key"):
            check_imgbb_key("KEY")

        reply({"success": False, "error": {"message": "Rate limit"}})
        with pytest.raises(ImageProcessorError, match="Rate limit"):
            check_imgbb_key("KEY")

        reply({"success": False})
        with pytest.raises(ImageProcessorError, match="Unknown error"):
            check_imgbb_key("KEY")


class TestProcessing:
    @pytest.fixture(autouse=True)
    def configured(self):
        cm.set_image_processor_config(imgbb_api_key="KEY", webapp_url=APP)

    def test_what_the_script_receives(self, web, reply):
        reply({"success": True, "message": "3 images processed"})

        assert process_images(SHEET, "7") == "3 images processed"

        assert json.loads(web.requests[0].data) == {
            "imgbb_api_key": "KEY",
            "spreadsheet_id": "SHEET1",
            "sheet_gid": "7",
        }

    def test_the_script_reports_a_failure(self, reply):
        cm.update_settings(debug=True)
        reply({"success": False, "message": "No tab", "errors": ["row 3: too big"]})

        with pytest.raises(ImageProcessorError, match="No tab"):
            process_images(SHEET)

        from src.debug import debug_manager

        assert any("row 3: too big" in line for line in debug_manager.messages)

    def test_a_reply_without_a_message(self, reply):
        reply({"success": True})

        assert process_images(SHEET) == "No message from the script"

    @pytest.mark.parametrize(
        "missing, message",
        [
            ({"imgbb_api_key": ""}, "ImgBB API key is not configured"),
            ({"webapp_url": ""}, "Web App URL is not configured"),
        ],
    )
    def test_not_configured(self, web, missing, message):
        cm.set_image_processor_config(**missing)

        with pytest.raises(ImageProcessorError, match=message):
            process_images(SHEET)
        assert web.requests == []

    def test_cancelling(self, monkeypatch):
        import threading

        from src import image_processor

        released = threading.Event()
        monkeypatch.setattr(
            image_processor, "trigger_web_app", lambda *_: released.wait(10)
        )

        with pytest.raises(OperationCancelled):
            process_images(SHEET, is_cancelled=lambda: True)
        released.set()
