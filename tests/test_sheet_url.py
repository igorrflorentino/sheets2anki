"""Google Sheets links, and what can go wrong when downloading them."""

import http.client
import urllib.error
from email.message import Message

import pytest

from src import config_manager
from src import sheet_url
from src.sheet_url import NoReplyError
from src.sheet_url import RemoteDeckError
from src.sheet_url import convert_edit_url_to_tsv
from src.sheet_url import download_tsv_data
from src.sheet_url import extract_gid
from src.sheet_url import extract_spreadsheet_id_from_url
from src.sheet_url import fetch_spreadsheet_title
from src.sheet_url import parse_title

pytestmark = pytest.mark.unit

BASE = "https://docs.google.com/spreadsheets"
URL = f"{BASE}/d/1aB-c_9/edit?usp=sharing"
TSV = "ID\tQUESTION\tANSWER\n1\tq\ta"


def http_error(code, reason="Reason"):
    return urllib.error.HTTPError(URL, code, reason, Message(), None)


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch):
    waits = []
    monkeypatch.setattr(sheet_url.time, "sleep", waits.append)
    return waits


class TestLinks:
    @pytest.mark.parametrize(
        "url",
        [
            f"{BASE}/d/1aB-c_9",
            f"{BASE}/d/1aB-c_9/",
            f"{BASE}/d/1aB-c_9/edit",
            f"{BASE}/d/1aB-c_9/edit#gid=0",
            f"{BASE}/d/1aB-c_9/edit?gid=77#gid=77",
            f"{BASE}/d/1aB-c_9/view?usp=drivesdk",
            f"{BASE}/d/1aB-c_9/htmlview",
            f"{BASE}/d/1aB-c_9/export?format=tsv",
            f"{BASE}/u/2/d/1aB-c_9/edit",
            "https://docs.google.com/a/school.edu/spreadsheets/d/1aB-c_9/edit",
            f"  {BASE}/d/1aB-c_9/edit \n",
        ],
    )
    def test_every_link_to_a_spreadsheet_works(self, url):
        assert extract_spreadsheet_id_from_url(url) == "1aB-c_9"

    @pytest.mark.parametrize(
        "url",
        [
            "",
            None,
            "text",
            f"{BASE}/d/e/2PACX-1v/pub?output=tsv",  # published copy: no spreadsheet id
            f"{BASE}/d//edit",
            f"{BASE}/unknown-format",
            "https://docs.google.com/document/d/1aB-c_9/edit",
            "https://docs.google.com.evil.com/spreadsheets/d/1aB-c_9/edit",
            f"https://evil.com/?u={BASE}/d/1aB-c_9/edit",
        ],
    )
    def test_other_links_are_refused(self, url):
        assert extract_spreadsheet_id_from_url(url) is None
        with pytest.raises(ValueError):
            sheet_url.get_spreadsheet_id_from_url(url)
        with pytest.raises(ValueError):
            sheet_url.validate_url(url)

    @pytest.mark.parametrize(
        ("url", "gid"),
        [
            (URL, None),
            # Regression: this is not the first tab if the user moved it.
            (f"{BASE}/d/1/edit#gid=0", "0"),
            (f"{BASE}/d/1/edit#gid=77", "77"),
            (f"{BASE}/d/1/edit?gid=77#gid=77", "77"),
            (f"{BASE}/d/1/edit?usp=sharing&gid=5", "5"),
        ],
    )
    def test_the_tab_of_a_link(self, url, gid):
        assert extract_gid(url) == gid

    def test_download_link(self):
        plain = f"{BASE}/d/1aB-c_9/export?format=tsv"

        assert sheet_url.validate_url(URL) == plain
        # Decks connected by older versions always use the first tab.
        assert convert_edit_url_to_tsv(f"{BASE}/d/1aB-c_9/edit#gid=77") == plain
        assert convert_edit_url_to_tsv(URL, gid="77") == f"{plain}&gid=77"

    @pytest.mark.parametrize("gid", [None, "0", "77"])
    def test_the_link_of_a_tab(self, gid):
        link = sheet_url.link_to("1aB-c_9", gid)

        assert extract_spreadsheet_id_from_url(link) == "1aB-c_9"
        assert extract_gid(link) == gid


class TestDownload:
    def test_returns_the_text(self, web):
        web.sheet("1aB-c_9", TSV)

        assert download_tsv_data(URL, timeout=7) == TSV
        (request,) = web.requests
        assert request.full_url == f"{BASE}/d/1aB-c_9/export?format=tsv"
        assert request.get_header("User-agent").startswith("Mozilla")

    def test_a_tsv_link_and_a_tab(self, web):
        web.sheet("1aB-c_9", TSV)

        download_tsv_data(f"{BASE}/d/1aB-c_9/export?format=tsv&gid=3")
        download_tsv_data(URL, gid="4")
        download_tsv_data(f"{BASE}/d/1aB-c_9/export?format=tsv&gid=3", gid="5")

        found = [r.full_url[-6:] for r in web.requests]
        assert found == ["&gid=3", "&gid=4", "&gid=5"]

    def test_the_byte_order_mark_is_dropped(self, web):
        web.respond(web.response(b"\xef\xbb\xbf" + TSV.encode()))

        assert download_tsv_data(URL) == TSV

    @pytest.mark.parametrize(
        ("reply", "message"),
        [
            (http_error(400), "HTTP Error 400: .* not publicly accessible"),
            (http_error(401), "not publicly accessible"),
            (http_error(403), "not publicly accessible"),
            (http_error(404), "does not exist"),
            (http_error(500, "Internal"), "HTTP Error 500: Internal"),
            (urllib.error.URLError(TimeoutError()), "Timeout of 30s"),
            (TimeoutError("timed out"), "Timeout of 30s"),
            (urllib.error.URLError("no route"), "Connection error: no route"),
            (http.client.IncompleteRead(b"x"), "Connection error: IncompleteRead"),
            (http.client.RemoteDisconnected(), "Connection error: RemoteDisconnected"),
        ],
    )
    def test_failures_are_explained(self, web, reply, message):
        web.respond(reply)

        with pytest.raises(RemoteDeckError, match=message):
            download_tsv_data(URL)

    @pytest.mark.parametrize(
        ("reply", "is_temporary"),
        [
            (http_error(400), False),
            (http_error(404), False),
            (http_error(429), True),
            (http_error(500), True),
            (TimeoutError(), True),
            (urllib.error.URLError("no route"), True),
        ],
    )
    def test_whether_it_may_work_later(self, web, reply, is_temporary):
        web.respond(reply)

        with pytest.raises(RemoteDeckError) as error:
            download_tsv_data(URL)

        assert isinstance(error.value, NoReplyError) == is_temporary

    @pytest.mark.parametrize("gid", [None, "7"])
    def test_a_tab_that_may_have_been_deleted(self, web, gid):
        web.respond(http_error(400))

        with pytest.raises(RemoteDeckError) as error:
            download_tsv_data(URL, gid=gid)

        # The first tab cannot be missing.
        assert ("tab of this deck may have been deleted" in str(error.value)) == (
            gid is not None
        )

    def test_a_sign_in_page_is_not_data(self, web):
        web.respond(web.response("<html>Sign in</html>", "text/html; charset=utf-8"))

        with pytest.raises(RemoteDeckError, match="(?s)'text/html.*not publicly"):
            download_tsv_data(URL)

    def test_data_that_is_not_utf8(self, web):
        web.respond(web.response(b"\xff\xfe\x00"))

        with pytest.raises(RemoteDeckError, match="not valid UTF-8"):
            download_tsv_data(URL)

    @pytest.mark.parametrize("url", ["nonsense", f"{BASE}/d/e/2PACX/pub"])
    def test_an_invalid_link(self, web, url):
        with pytest.raises(RemoteDeckError, match="Invalid URL"):
            download_tsv_data(url)
        assert web.requests == []

    @pytest.mark.parametrize(
        "url",
        [
            "http://169.254.169.254/x/export?format=tsv",
            "file://docs.google.com/etc/passwd?/export?format=tsv",
            "https://google.com.evil.com/export?format=tsv",
            "https://user@evil.com/export?format=tsv",
            "http://[::1/export?format=tsv",
        ],
    )
    def test_only_google_is_contacted(self, web, url):
        with pytest.raises(RemoteDeckError, match="non-Google host"):
            download_tsv_data(url)
        assert web.requests == []

    def test_temporary_failures_are_tried_again(self, web, no_waiting):
        web.sheet("1aB-c_9", TSV)
        web.respond(http_error(503))
        web.respond(http_error(429))

        assert download_tsv_data(URL, attempts=3) == TSV
        assert no_waiting == [1, 2]

    def test_the_number_of_attempts_is_limited(self, web):
        for _ in range(3):
            web.respond(TimeoutError())

        with pytest.raises(RemoteDeckError, match="Timeout"):
            download_tsv_data(URL, attempts=2)
        assert len(web.requests) == 2

    def test_permanent_failures_are_not_tried_again(self, web):
        web.respond(http_error(404))

        with pytest.raises(RemoteDeckError):
            download_tsv_data(URL, attempts=5)
        assert len(web.requests) == 1

    def test_settings_of_a_deck(self):
        config_manager.update_settings(sync_timeout_seconds=9, max_sync_retries=2)

        assert sheet_url.download_settings_for(URL, "5") == {
            "url": URL,
            "timeout": 9,
            "attempts": 2,
            "gid": "5",
        }


class TestTitle:
    @pytest.mark.parametrize(
        ("page", "title"),
        [
            ('<meta property="og:title" content="Bio &amp; Chem">', "Bio & Chem"),
            ("<title>Biology - Google Sheets</title>", "Biology"),
            ("<title>Bio - Part 1 - Google Planilhas</title>", "Bio - Part 1"),
            ("<title>Biology</title>", None),
            ("<title>Google Sheets: Sign-in</title>", None),
            ('<meta property="og:title" content="Untitled spreadsheet">', None),
            ('<meta property="og:title" content=" ">', None),
            ("", None),
        ],
    )
    def test_is_read_from_the_page(self, page, title):
        assert parse_title(page) == title

    @pytest.mark.parametrize(
        ("name", "cleaned"),
        [
            ("  Biology ", "Biology"),
            ("A::B / C", "A__B _ C"),
            ('<b> "x" | y? *', "_b_ _x_ _ y_ _"),
            ("x" * 150, "x" * 100),
            ("Jose\u0301", "José"),
        ],
    )
    def test_is_usable_as_deck_name(self, name, cleaned):
        assert sheet_url.clean_name(name) == cleaned

    def test_is_downloaded(self, web):
        web.sheet("1aB-c_9", TSV, title="Biology")

        assert fetch_spreadsheet_title(URL) == "Biology"

    def test_unknown_titles_are_not_made_up(self, web):
        """A made-up title used to rename the user's deck."""
        assert fetch_spreadsheet_title("nonsense") is None
        assert fetch_spreadsheet_title(URL) is None  # 404

        page = "<title>Sign in - Google Accounts</title>"
        web.respond(
            web.response(page, "text/html", "https://accounts.google.com/signin")
        )
        assert fetch_spreadsheet_title(URL) is None

    def test_a_new_deck_needs_some_name(self):
        assert sheet_url.fallback_deck_name(URL) == "Spreadsheet 1aB-c_9"
