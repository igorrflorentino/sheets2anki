"""Synchronizing with AnkiWeb after the spreadsheets."""

import pytest
from anki.httpclient import HttpClient

from src import ankiweb_sync
from src import config_manager as cm

pytestmark = pytest.mark.unit


class TestStart:
    def test_only_if_the_user_asked_for_it(self, col, mw):
        assert ankiweb_sync.execute_ankiweb_sync_if_configured() is False
        mw.on_sync_button_clicked.assert_not_called()

        cm.set_ankiweb_sync_config("sync")

        assert ankiweb_sync.execute_ankiweb_sync_if_configured() is True
        mw.on_sync_button_clicked.assert_called_once_with()

    def test_without_an_account(self, col, mw, dialogs):
        cm.set_ankiweb_sync_config("sync")
        mw.pm.sync_auth.return_value = None

        assert ankiweb_sync.execute_ankiweb_sync_if_configured() is False

        # Pressing the button would open Anki's login window without an explanation.
        mw.on_sync_button_clicked.assert_not_called()
        assert "not logged in to AnkiWeb" in dialogs.text

    def test_without_a_collection(self, mw):
        assert not ankiweb_sync.can_sync_ankiweb()


class TestOneWayNotice:
    @pytest.fixture(autouse=True)
    def synchronized(self, col):
        col.db.execute("update col set scm = 0, ls = 1")

    def change_schema(self, col):
        col.models.remove(col.models.by_name("Cloze")["id"])
        assert col.schema_changed()

    def test_warning_beforehand(self, col, mw):
        assert "synchronize with AnkiWeb first" in ankiweb_sync.one_way_sync_warning()

        mw.pm.sync_auth.return_value = None
        assert ankiweb_sync.one_way_sync_warning() == ""

    def test_no_warning_if_it_is_due_anyway(self, col):
        self.change_schema(col)

        assert ankiweb_sync.one_way_sync_warning() == ""

    def test_the_add_on_changed_the_note_types(self, col):
        assert ankiweb_sync.one_way_sync_notice(False) == ""

        self.change_schema(col)

        assert "Upload to AnkiWeb" in ankiweb_sync.one_way_sync_notice(False)

    def test_it_was_due_before(self, col):
        self.change_schema(col)

        assert ankiweb_sync.one_way_sync_notice(True) == ""

    def test_ankiweb_is_not_used(self, col, mw):
        self.change_schema(col)
        mw.pm.sync_auth.return_value = None

        assert ankiweb_sync.one_way_sync_notice(False) == ""


class TestConnection:
    @pytest.fixture
    def requests(self, monkeypatch):
        """Requests that Anki's HTTP client would send, and the reply to them."""

        class Reply:
            status_code = 200

            def raise_for_status(self):
                if self.status_code >= 400:
                    raise OSError(f"HTTP {self.status_code}")

        seen = []

        def get(client, url, headers=None):
            seen.append((url, client.timeout))
            return Reply()

        monkeypatch.setattr(HttpClient, "get", get)
        return seen, Reply

    def test_reachable(self, requests):
        ankiweb_sync.check_ankiweb_connection()

        assert requests[0] == [("https://ankiweb.net/account/login", 10)]

    def test_not_reachable(self, requests):
        requests[1].status_code = 503

        with pytest.raises(OSError, match="503"):
            ankiweb_sync.check_ankiweb_connection()
