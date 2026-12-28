"""Client of the Google Apps Script that turns images in a spreadsheet into links.

The script (see ``image_processor_script``) runs in the user's Google account. It uploads
the images of the IMAGE column to ImgBB and writes ``<img>`` tags into the HTML IMAGE
column, which a sync then reads like any other column.

Functions that access the network read no settings, so they can run on a worker thread.
"""

import http.client
import json
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from typing import Any

from .background import run_off_thread
from .config_manager import get_image_processor_config
from .debug import add_debug_message
from .image_processor_script import SCRIPT_VERSION
from .sheet_url import get_spreadsheet_id_from_url

_PROCESS_TIMEOUT = 120  # uploading many images takes long
_TEST_TIMEOUT = 15
_IMGBB_UPLOAD = "https://api.imgbb.com/1/upload"
# A transparent image of one pixel, to try out an ImgBB key
_PIXEL = (
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAA"
    "AABJRU5ErkJggg=="
)


class ImageProcessorError(Exception):
    """Images could not be processed. The message is meant for the user."""


# =============================================================================
# REQUESTS
# =============================================================================


def _error_message(reply: Any) -> str:
    """Returns the reason in an error reply of ImgBB."""
    error = reply.get("error") if isinstance(reply, dict) else None
    return str(error.get("message", "")) if isinstance(error, dict) else ""


def _describe_http_error(error: urllib.error.HTTPError) -> str:
    try:
        reason = _error_message(json.loads(error.read()))
    except (OSError, ValueError, http.client.HTTPException):
        reason = ""
    return f"HTTP Error {error.code}: {reason or error.reason}"


def _post(url: str, data: bytes, content_type: str, timeout: int) -> dict[str, Any]:
    """Sends data and returns the JSON object in the reply."""
    try:
        request = urllib.request.Request(url, data, {"Content-Type": content_type})
        with urllib.request.urlopen(request, timeout=timeout) as response:
            body = response.read()
    except urllib.error.HTTPError as e:
        raise ImageProcessorError(_describe_http_error(e)) from e
    except (OSError, http.client.HTTPException) as e:
        reason = getattr(e, "reason", e)
        raise ImageProcessorError(
            f"Connection error: {str(reason) or type(reason).__name__}"
        ) from e
    except ValueError as e:
        # For example a letter that cannot be part of an address. That of ImgBB is right.
        raise ImageProcessorError("The Web App URL is not valid.") from e
    try:
        reply = json.loads(body)
    except ValueError as e:
        raise ImageProcessorError(
            "The reply is not in the expected format. For the Web App, check that it is "
            "deployed with access for 'Anyone'."
        ) from e
    if not isinstance(reply, dict):
        raise ImageProcessorError("The reply is not in the expected format.")
    return reply


def _check_web_app_url(url: str) -> None:
    # The ImgBB key is part of the request, so it must not travel unencrypted.
    if not url.lower().startswith("https://"):
        raise ImageProcessorError("The Web App URL must start with https://")


def trigger_web_app(
    url: str, payload: dict[str, Any], timeout: int = _PROCESS_TIMEOUT
) -> dict[str, Any]:
    """
    Sends a request to the script and returns its reply.

    Raises:
        ImageProcessorError: The script could not be reached.
    """
    _check_web_app_url(url)
    return _post(url, json.dumps(payload).encode(), "application/json", timeout)


def check_imgbb_key(key: str) -> None:
    """
    Uploads a tiny image, which ImgBB soon deletes, to find out whether a key works.

    Raises:
        ImageProcessorError: It does not.
    """
    form = urllib.parse.urlencode({"key": key, "image": _PIXEL, "expiration": 60})
    content_type = "application/x-www-form-urlencoded"
    reply = _post(_IMGBB_UPLOAD, form.encode(), content_type, _TEST_TIMEOUT)
    if not reply.get("success"):
        raise ImageProcessorError(_error_message(reply) or "Unknown error")


def check_web_app(url: str, key: str) -> bool:
    """
    Checks that the script answers at an address and accepts the ImgBB key.

    Returns:
        False if it is not the version of the script that belongs to this add-on.

    Raises:
        ImageProcessorError: It does not answer, or refuses the key.
    """
    reply = trigger_web_app(url, {"imgbb_api_key": key}, _TEST_TIMEOUT)
    message = str(reply.get("message", ""))
    if "version" not in reply and "spreadsheet_id" in message:
        # Before version 4.0, the script did not know requests without a spreadsheet.
        return False
    if not reply.get("success"):
        raise ImageProcessorError(message or "The Web App returned unexpected data.")
    return reply.get("version") == SCRIPT_VERSION


# =============================================================================
# PROCESSING
# =============================================================================


def process_images(
    spreadsheet_url: str,
    gid: str | None = None,
    is_cancelled: Callable[[], bool] = lambda: False,
) -> str:
    """
    Processes the images of a spreadsheet. Anki's window keeps answering meanwhile.

    Args:
        gid: Tab the images are in, None for the first one.
        is_cancelled: See ``run_off_thread``.

    Returns:
        What the script did, in its own words.

    Raises:
        ImageProcessorError: The images could not be processed.
        OperationCancelled: ``is_cancelled`` returned True.
    """
    config = get_image_processor_config()
    if not config["imgbb_api_key"]:
        raise ImageProcessorError("The ImgBB API key is not configured.")
    if not config["webapp_url"]:
        raise ImageProcessorError("The Web App URL is not configured.")
    payload = {
        "imgbb_api_key": config["imgbb_api_key"],
        "spreadsheet_id": get_spreadsheet_id_from_url(spreadsheet_url),
        "sheet_gid": gid,
    }
    reply = run_off_thread(
        trigger_web_app, config["webapp_url"], payload, is_cancelled=is_cancelled
    )
    for error in reply.get("errors") or []:
        add_debug_message(f"Script error: {error}", "IMAGE_PROCESSOR")
    message = str(reply.get("message") or "No message from the script")
    add_debug_message(message, "IMAGE_PROCESSOR")
    if not reply.get("success"):
        raise ImageProcessorError(message)
    return message
