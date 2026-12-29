"""Google Sheets links: parsing them, and downloading what they point to."""

import html
import http.client
import re
import time
import urllib.error
import urllib.request
from typing import Any
from urllib.parse import urlparse

from .naming import nfc

_ID = r"[a-zA-Z0-9-_]+"
# Accepts .../d/{ID}, .../d/{ID}/edit, .../d/{ID}/view and multi-account links such as
# .../u/0/d/{ID}/edit. "/d/e/..." is a published copy, which has no spreadsheet id.
_SHEET = re.compile(
    rf"^https?://docs\.google\.com/(?:a/[^/]+/)?spreadsheets/(?:u/\d+/)?d/"
    rf"(?!e/)({_ID})(?=[/?#]|$)"
)
_GID = re.compile(r"[?#&]gid=(\d+)")
_USER_AGENT = "Mozilla/5.0 (Sheets2Anki) AnkiAddon"
# The page a title is read from is made for browsers.
_BROWSER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
_TITLE_TIMEOUT = 15
_RETRY_WAIT_SECONDS = 1.0
_TSV_TYPES = ("text/tab-separated-values", "text/plain", "text/csv")
_UNTITLED = {
    "untitled",
    "untitled spreadsheet",
    "sem título",
    "planilha sem título",
}

# A connection cut in the middle of the data raises an HTTPException.
_NETWORK_ERRORS = (OSError, http.client.HTTPException)

_NOT_PUBLIC = (
    "The spreadsheet is not publicly accessible.\n\n"
    "To fix:\n"
    "1. Open the spreadsheet in Google Sheets\n"
    "2. Click 'Share'\n"
    "3. Change access to 'Anyone with the link'\n"
    "4. Set permission to 'Viewer'"
)
_NO_TAB = (
    "\n\nIf it is public already, the tab of this deck may have been deleted. Then "
    "disconnect the spreadsheet, and add it again with the link of the tab that has your "
    "questions now."
)


class RemoteDeckError(Exception):
    """A remote deck could not be downloaded or understood."""


class NoReplyError(RemoteDeckError):
    """The download may work later. The error tells nothing about the spreadsheet."""


# =============================================================================
# LINKS
# =============================================================================


def extract_spreadsheet_id_from_url(url: str | None) -> str | None:
    """Returns the spreadsheet id of a Google Sheets link, or None."""
    match = _SHEET.match(url.strip()) if url else None
    return match.group(1) if match else None


def get_spreadsheet_id_from_url(url: str | None) -> str:
    """
    Returns the spreadsheet id, which identifies a connected deck.

    Raises:
        ValueError: Not a Google Sheets link.
    """
    spreadsheet_id = extract_spreadsheet_id_from_url(url)
    if not spreadsheet_id:
        raise ValueError(
            "URL must be a valid Google Sheets edit URL in the format:\n"
            "https://docs.google.com/spreadsheets/d/{ID}/edit?usp=sharing"
        )
    return spreadsheet_id


def link_to(spreadsheet_id: str, gid: str | None = None) -> str:
    """Returns the link of a spreadsheet, or of one of its tabs."""
    tab = f"?gid={gid}#gid={gid}" if gid else ""
    return f"https://docs.google.com/spreadsheets/d/{spreadsheet_id}/edit{tab}"


def extract_gid(url: str) -> str | None:
    """
    Returns the id of the tab that a link names, or None.

    Tab "0" is the one a spreadsheet was created with. It need not be the first tab.
    """
    match = _GID.search(url)
    return match.group(1) if match else None


def convert_edit_url_to_tsv(url: str, gid: str | None = None) -> str:
    """
    Converts a Google Sheets link to its TSV download link.

    Args:
        url: Google Sheets link.
        gid: Tab to download. None downloads the first tab, whatever tab the link
            points to: decks connected by older versions rely on that.

    Raises:
        ValueError: Not a Google Sheets link.
    """
    if not url or not isinstance(url, str):
        raise ValueError("URL must be a non-empty string")
    if "docs.google.com/" not in url:
        raise ValueError("URL must be from Google Sheets")
    spreadsheet_id = extract_spreadsheet_id_from_url(url)
    if not spreadsheet_id:
        raise ValueError(
            "URL must be a Google Sheets edit URL in the format:\n"
            "https://docs.google.com/spreadsheets/d/{ID}/edit?usp=sharing"
        )
    tab = f"&gid={gid}" if gid else ""
    return (
        f"https://docs.google.com/spreadsheets/d/{spreadsheet_id}/export"
        f"?format=tsv{tab}"
    )


def validate_url(url: str) -> str:
    """
    Checks the form of a Google Sheets link, without accessing the network.

    Returns:
        The TSV download link.

    Raises:
        ValueError: The link is not usable.
    """
    if not url or not isinstance(url, str):
        raise ValueError("URL must be a non-empty string")
    if not url.startswith(("http://", "https://")):
        raise ValueError("Invalid URL: Must start with http:// or https://")
    try:
        return convert_edit_url_to_tsv(url)
    except ValueError as e:
        raise ValueError(f"Invalid URL: {e}") from e


# =============================================================================
# DOWNLOADS (pure functions: safe to run on a worker thread)
# =============================================================================


def _is_google_link(url: str) -> bool:
    try:
        parts = urlparse(url)
    except ValueError:  # for example an unfinished IPv6 address
        return False
    host = (parts.hostname or "").lower()
    return parts.scheme in ("http", "https") and (
        host == "google.com" or host.endswith((".google.com", ".googleusercontent.com"))
    )


def _describe(error: Exception, url: str, timeout: int) -> str:
    """Turns a network error into something the user can act on."""
    if isinstance(error, urllib.error.HTTPError):
        if error.code in (400, 401, 403):
            hint = _NO_TAB if error.code == 400 and _GID.search(url) else ""
            return f"HTTP Error {error.code}: {_NOT_PUBLIC}{hint}"
        if error.code == 404:
            return "HTTP Error 404: The spreadsheet does not exist (deleted or moved?)."
        return f"HTTP Error {error.code}: {error.reason}"
    reason = getattr(error, "reason", error)
    if isinstance(reason, TimeoutError):
        return f"Timeout of {timeout}s while accessing the spreadsheet"
    return f"Connection error: {str(reason) or type(reason).__name__}"


def _is_temporary(error: Exception) -> bool:
    if isinstance(error, urllib.error.HTTPError):
        return error.code == 429 or error.code >= 500
    return True


def _fetch(
    url: str, timeout: int, user_agent: str = _USER_AGENT
) -> tuple[bytes, str, str]:
    """Returns body, content type and final address after redirects."""
    request = urllib.request.Request(url, headers={"User-Agent": user_agent})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        content_type = str(response.headers.get("Content-Type", "")).lower()
        return response.read(), content_type, response.geturl()


def download_tsv_data(
    url: str, timeout: int = 30, attempts: int = 1, gid: str | None = None
) -> str:
    """
    Downloads a spreadsheet tab as TSV.

    Args:
        url: Google Sheets link, or a TSV download link.
        timeout: Seconds to wait for each attempt.
        attempts: How often to try when the failure looks temporary.
        gid: Tab to download (see ``convert_edit_url_to_tsv``).

    Raises:
        RemoteDeckError: With a message meant for the user.
    """
    if "/export?format=tsv" in url and not gid:
        tsv_url = url
    else:
        try:
            tsv_url = convert_edit_url_to_tsv(url, gid)
        except ValueError as e:
            raise RemoteDeckError(f"Invalid URL: {e}") from e

    # The link is typed by the user, and a TSV link skips the check above.
    if not _is_google_link(tsv_url):
        raise RemoteDeckError(
            f"Refusing to download from a non-Google host: {tsv_url}\n"
            f"The deck URL must be a Google Sheets link."
        )

    for attempt in range(1, attempts + 1):
        try:
            body, content_type, _ = _fetch(tsv_url, timeout)
            break
        except _NETWORK_ERRORS as e:
            if not _is_temporary(e):
                raise RemoteDeckError(_describe(e, tsv_url, timeout)) from e
            if attempt == attempts:
                raise NoReplyError(_describe(e, tsv_url, timeout)) from e
            time.sleep(_RETRY_WAIT_SECONDS * attempt)

    if not any(kind in content_type for kind in _TSV_TYPES):
        # A private sheet redirects to a sign-in page, which arrives as HTML.
        raise RemoteDeckError(
            f"The URL did not return spreadsheet data (received "
            f"'{content_type or 'unknown'}').\n\n{_NOT_PUBLIC}"
        )
    try:
        # utf-8-sig drops the byte order mark some exports start with; it would
        # otherwise become part of the first header.
        return body.decode("utf-8-sig")
    except UnicodeDecodeError as e:
        raise RemoteDeckError(f"The spreadsheet data is not valid UTF-8: {e}") from e


def fetch_spreadsheet_title(url: str) -> str | None:
    """
    Reads a spreadsheet's title from its web page.

    Returns:
        The title, or None when it cannot be determined. Callers must keep the name
        they have in that case: a made-up name would rename the user's deck.
    """
    spreadsheet_id = extract_spreadsheet_id_from_url(url)
    if not spreadsheet_id:
        return None
    page_url = f"https://docs.google.com/spreadsheets/d/{spreadsheet_id}/edit"
    try:
        body, _, final_url = _fetch(page_url, _TITLE_TIMEOUT, _BROWSER_AGENT)
    except _NETWORK_ERRORS:
        return None
    # A sign-in page has a title too, but lives on another host.
    if (urlparse(final_url).hostname or "").lower() != "docs.google.com":
        return None
    return parse_title(body.decode("utf-8", errors="ignore"))


def parse_title(page: str) -> str | None:
    """Extracts the document title from a Google Sheets page."""
    patterns = (
        r'<meta property="og:title" content="([^"]+)"',
        r"<title>([^<]+?)\s+-\s+[^<-]*Google[^<-]*</title>",
    )
    for pattern in patterns:
        match = re.search(pattern, page, re.IGNORECASE)
        if match:
            title = clean_name(html.unescape(match.group(1)))
            return title if title and title.lower() not in _UNTITLED else None
    return None


def clean_name(name: str) -> str:
    """Makes a title usable as a single deck name level."""
    return re.sub(r'[<>:"/\\|?*]', "_", nfc(name).strip())[:100].strip()


def fallback_deck_name(url: str) -> str:
    """Returns a name for a new deck whose title could not be read."""
    return f"Spreadsheet {get_spreadsheet_id_from_url(url)[:8]}"


def download_settings_for(url: str, gid: str | None) -> dict[str, Any]:
    """
    Returns the ``download_tsv_data`` arguments for a connected deck.

    Args:
        gid: See ``decks.gid_in_use``.
    """
    from .config_manager import get_download_settings

    timeout, attempts = get_download_settings()
    return {"url": url, "timeout": timeout, "attempts": attempts, "gid": gid}
