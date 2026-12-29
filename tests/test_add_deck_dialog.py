"""Dialog that checks the link of a spreadsheet and connects it."""

import threading
import time

import pytest
from aqt.qt import QApplication
from aqt.qt import QLabel
from aqt.qt import QPoint
from aqt.qt import Qt
from aqt.qt import QTimer
from PyQt6.QtTest import QTest

from src import config_manager as cm
from src.compat import DialogAccepted
from src.sheet_url import RemoteDeckError
from src.sync import syncDecks
from src.templates_and_definitions import KEPT_TAG
from src.ui import add_deck_dialog
from src.ui.add_deck_dialog import AddDeckDialog
from src.ui.add_deck_dialog import show_add_deck_dialog

pytestmark = pytest.mark.integration

HEADERS = ["ID", "QUESTION", "ANSWER", "SYNC", "STUDENTS"]
ROWS = [
    ["1", "q1", "a", "true", "Ana, Bia"],
    ["2", "q2", "a", "true", ""],
    ["", "no id", "a", "true", ""],
]


@pytest.fixture
def dialog(col):
    dialog = AddDeckDialog()
    dialog.show()
    yield dialog
    dialog.close()


def enter(dialog, url):
    """Types a link and skips the pause before it is checked."""
    dialog.url_edit.setText(url)
    if dialog.validation_timer.isActive():
        dialog.validation_timer.stop()
        dialog.validation_timer.timeout.emit()


def cards(dialog):
    """Returns the statistics as ``{label: value}``."""
    QApplication.sendPostedEvents(None, 0)
    shown = {}
    for number in range(dialog.stats_layout.count()):
        widget = dialog.stats_layout.itemAt(number).widget()
        if widget:
            value, label = [part.text() for part in widget.findChildren(QLabel)]
            shown[label] = value.split()[-1]
    return shown


class TestLink:
    @pytest.mark.parametrize(
        "url, message",
        [
            ("", "Waiting for URL..."),
            ("docs.google.com/spreadsheets/d/x", "must start with http"),
            ("https://example.com/spreadsheets/d/x/edit", "valid Google Sheets URL"),
            ("https://docs.google.com/document/d/x/edit", "valid Google Sheets URL"),
            ("https://docs.google.com/spreadsheets/d/e/2PACX/pub", "published copy"),
        ],
    )
    def test_a_link_that_cannot_work(self, dialog, web, url, message):
        dialog.url_edit.setText("x")
        enter(dialog, f"  {url} ")

        assert message in dialog.status_label.text()
        assert not dialog.validation_timer.isActive()
        assert not dialog.add_button.isEnabled()
        assert web.requests == []

    def test_a_connected_spreadsheet(self, dialog, connect, web):
        deck = connect("S1", "Biology")

        enter(dialog, deck.url.replace("?usp=sharing", "#gid=5"))

        text = dialog.status_label.text()
        assert text.startswith(
            "Already registered as: Sheets2Anki::Biology. Only one tab"
        )
        assert web.requests == []

    def test_a_connected_spreadsheet_whose_deck_was_renamed(self, dialog, connect, col):
        deck = connect("S1", "Biology")
        col.decks.rename(deck.deck_id, "Renamed")

        enter(dialog, deck.url)

        assert "Already registered as: Renamed." in dialog.status_label.text()

    def test_the_link_can_be_pasted_at_once(self, dialog, wait_until):
        assert wait_until(dialog.focusWidget) is dialog.url_edit

    def test_waits_until_the_user_stops_typing(self, dialog, web):
        dialog.url_edit.setText(web.url("S1"))

        assert dialog.validation_timer.isActive()
        assert "Validating" in dialog.status_label.text()
        assert web.requests == []
        dialog.reject()
        assert not dialog.validation_timer.isActive()


class TestPreview:
    def test_what_is_in_the_spreadsheet(self, dialog, web):
        enter(dialog, web.sheet("S1", [HEADERS, *ROWS], title="Biology"))

        assert "validated" in dialog.status_label.text()
        assert dialog.add_button.isEnabled()
        assert dialog.step2_group.isVisible()
        assert not dialog.progress_bar.isVisible()
        assert cards(dialog) == {
            "Questions": "2",
            "Students": "2",
            "Anki Notes": "3",
            "Invalid Rows": "1",
            "Ghost Rows": "0",
        }
        assert dialog.name_label.text() == "Deck will be created as:"
        assert dialog.name_preview.text() == "Sheets2Anki::Biology"
        assert not dialog.conflict_warning.isVisible()

    def test_another_link_starts_over(self, dialog, web):
        enter(dialog, web.sheet("S1", [HEADERS, *ROWS], title="Biology"))

        dialog.url_edit.setText(web.sheet("S2", [HEADERS, ROWS[0]], title="Physics"))

        assert not dialog.add_button.isEnabled()
        assert not dialog.step2_group.isVisible()
        enter(dialog, web.url("S1"))
        enter(dialog, web.url("S2"))
        assert dialog.name_preview.text() == "Sheets2Anki::Physics"
        assert cards(dialog)["Questions"] == "1"

    def test_a_title_another_deck_has(self, dialog, connect, web):
        connect("S1", "Biology")

        enter(dialog, web.sheet("S2", [HEADERS, *ROWS], title="biology"))

        assert dialog.name_preview.text() == "Sheets2Anki::biology #conflict1"
        assert dialog.conflict_warning.isVisible()
        assert "'biology #conflict1'" in dialog.conflict_warning.text()

    def test_a_name_the_users_own_deck_has(self, dialog, web, add_basic):
        add_basic("Sheets2Anki::Biology")

        enter(dialog, web.sheet("S1", [HEADERS, *ROWS], title="Biology"))

        assert dialog.name_preview.text() == "Sheets2Anki::Biology_2"

    def test_a_spreadsheet_without_a_title(self, dialog, web):
        enter(dialog, web.sheet("ABCDEFGHIJK", [HEADERS, *ROWS]))

        assert dialog.name_preview.text() == "Sheets2Anki::Spreadsheet ABCDEFGH"

    def test_a_spreadsheet_that_was_disconnected(self, col, dialog, connect):
        deck = connect("S1", "Biology")
        col.decks.rename(col.decks.get(deck.deck_id), "My biology")
        cm.disconnect_deck(deck.url)
        deck._web.sheet("S1", [HEADERS, *ROWS], title="Biology")

        enter(dialog, deck.url)

        assert dialog.name_label.text() == "Continues with your existing deck:"
        assert dialog.name_preview.text() == "My biology"

    @pytest.fixture
    def disconnected(self, col, connect):
        """Connects a tab, disconnects it, and returns the id of its deck."""

        def connect_for_a_while(gid):
            deck = connect("S1", "Biology", gid)
            deck.sync(*ROWS[:2])
            deck_id = deck.deck_id
            cm.disconnect_deck(deck.url)
            return deck_id

        return connect_for_a_while

    CORRECTED = (["1", "x", "a", "true", ""], ["2", "y", "a", "true", ""])

    @pytest.mark.parametrize(
        ("gid", "link"), [(None, "/edit?gid=0#gid=0"), ("0", "/edit?usp=sharing")]
    )
    def test_the_other_link_of_the_first_tab(
        self, dialog, web, disconnected, gid, link
    ):
        # Regression: the button "Share" gives a link without the tab, the address line one
        # with it. After most questions were corrected, the deck started from zero.
        deck_id = disconnected(gid)
        url = web.sheet("S1", [HEADERS, *self.CORRECTED], title="Biology")

        enter(dialog, url.replace("/edit?usp=sharing", link))

        assert dialog.name_label.text() == "Continues with your existing deck:"
        dialog.add_button.click()
        assert cm.get_remote_decks()["S1"]["local_deck_id"] == deck_id
        assert cm.get_disconnected_decks() == {}

    @pytest.mark.parametrize(
        "gids", [("0", None, None), ("0", None, "0"), (None, "0", None, "0")]
    )
    def test_both_links_of_the_first_tab_in_turns(self, col, web, gids):
        # Regression: the marks of the note types go on naming the tab, so the deck was
        # taken for the one of another tab. The spreadsheet got a second, empty one.
        web.sheet("S1", [HEADERS, *ROWS[:2]], title="Biology", gid="0")
        url = web.sheet("S1", [HEADERS, *ROWS[:2]], title="Biology")
        deck_ids, note_ids = set(), set()
        for gid in gids:
            dialog = AddDeckDialog()
            dialog.show()
            enter(dialog, url.replace("?usp=sharing", f"#gid={gid}") if gid else url)
            dialog.add_button.click()
            syncDecks()
            deck_ids.add(cm.get_remote_decks()["S1"]["local_deck_id"])
            note_ids.update(col.find_notes(""))
            assert cm.get_disconnected_decks() == {}
            cm.disconnect_deck(url)

        assert (len(deck_ids), len(note_ids)) == (1, 1)

    @pytest.mark.parametrize(
        "in_front",
        [CORRECTED, (ROWS[1], *([n, "new", "a", "true", ""] for n in "345"))],
        ids=["another one", "a changed copy"],
    )
    def test_another_tab_is_the_first_one_now(
        self, dialog, web, disconnected, in_front
    ):
        # Regression: the user puts the tab of the next year in front, and connects the one
        # from before again, with the link that names it. It started from zero.
        deck_id = disconnected(None)
        url = web.sheet("S1", [HEADERS, *in_front], title="Biology")
        web.sheet("S1", [HEADERS, *ROWS[:2]], gid="0")

        enter(dialog, url.replace("?usp=sharing", "#gid=0"))

        assert dialog.name_label.text() == "Continues with your existing deck:"
        dialog.add_button.click()
        info = cm.get_remote_decks()["S1"]
        assert (info["local_deck_id"], info["sheet_gid"]) == (deck_id, "0")
        assert cm.get_disconnected_decks() == {}

    @staticmethod
    def many(text):
        return [[str(i), f"{text} {i}", "a", "true", ""] for i in range(12)]

    @pytest.mark.parametrize("still_there", [0, 2])
    def test_a_tab_in_front_of_the_first_one(
        self, col, dialog, web, connect, still_there
    ):
        # Regression: the link of the button "Share" leads to the tab of the next year now.
        # So this one got the deck of the first one, and all of its notes.
        first, second = self.many("last year"), self.many("this year")
        second[:still_there] = first[:still_there]
        deck = connect("S1", "Biology")
        deck.sync(*first)
        before = {i: col.get_note(i).fields for i in col.find_notes("")}
        cm.disconnect_deck(deck.url)
        url = web.sheet("S1", [HEADERS, *second], title="Biology")
        web.sheet("S1", [HEADERS, *second], gid="7")

        enter(dialog, url.replace("?usp=sharing", "#gid=7"))
        name = dialog.name_preview.text()
        assert dialog.conflict_warning.isVisible() == (not still_there)
        dialog.add_button.click()
        [result] = syncDecks().deck_results

        if still_there:
            # It may be the same one, with other questions since then.
            assert name == "Sheets2Anki::Biology"
            assert (result.stats.created, result.stats.updated) == (0, 10)
        else:
            assert name == "Sheets2Anki::Biology_2"
            assert (result.stats.created, result.stats.updated) == (12, 0)
            now = {i: col.get_note(i).fields for i in col.find_notes("")}
            assert before.items() <= now.items()

    @pytest.mark.parametrize(
        ("count", "in_both", "is_title_taken"),
        [(12, 0, False), (12, 0, True), (3, 0, False), (4, 1, False), (10, 1, False)],
    )
    def test_almost_all_questions_are_others(
        self, dialog, web, connect, count, in_both, is_title_taken
    ):
        """
        Only the user knows whether the tab is the same as before: they may have put another
        one in front. So the window tells them what to do if it is wrong.
        """
        last_year = self.many("last year")[:count]
        # Regression: one example in both was enough to go on with the deck.
        this_year = last_year[:in_both] + self.many("this year")[in_both:count]
        deck = connect("S1", "Biology")
        deck.sync(*last_year)
        cm.disconnect_deck(deck.url)
        if is_title_taken:
            connect("S2", "Biology")
        url = web.sheet("S1", [HEADERS, *this_year], title="Biology")
        web.sheet("S1", [HEADERS, *this_year], gid="0")

        enter(dialog, url.replace("?usp=sharing", "#gid=0"))

        assert dialog.name_label.text() == "Deck will be created as:"
        *others, warning = dialog.conflict_warning.text().split("\n\n")
        assert dialog.conflict_warning.isVisible()
        assert warning.startswith("⚠️ The notes in 'Sheets2Anki::Biology' have other q")
        assert "paste the link of the button 'Share' instead" in warning
        assert len(others) == is_title_taken

        enter(dialog, url)
        assert dialog.name_label.text() == "Continues with your existing deck:"
        assert dialog.name_preview.text() == "Sheets2Anki::Biology"
        assert not dialog.conflict_warning.isVisible()

    @pytest.mark.parametrize(
        ("in_both", "are_kept"), [(0, False), (1, False), (1, True), (12, False)]
    )
    def test_a_tab_with_questions_of_another_one(
        self, col, dialog, web, connect, remote_deck, in_both, are_kept
    ):
        """
        The other one was connected with its own link, too, so it keeps its deck. The user
        may not expect that the questions of this one start from zero.
        """
        first, second = self.many("q"), self.many("others")
        second[:in_both] = first[:in_both]
        for gid, questions in ("0", first), ("5", self.many("unit 5")):
            deck = connect("S1", "Biology", gid, remote_deck(*questions))
            deck.sync(*questions)
            cm.disconnect_deck(deck.url)
            web.sheet("S1", [HEADERS, *questions], gid=gid)
        if are_kept:
            # Their rows are gone from the other tab.
            col.tags.bulk_add(col.find_notes('"QUESTION:q 0"'), KEPT_TAG)
        rows = [HEADERS, *second, ["13", "one more", "a", "true", ""]]
        url = web.sheet("S1", rows, title="Biology", gid="7")

        enter(dialog, url.replace("?usp=sharing", "#gid=7"))

        assert dialog.name_preview.text() == "Sheets2Anki::Biology_3"
        warning = dialog.conflict_warning.text()
        assert dialog.conflict_warning.isVisible() == (in_both > 0)
        if in_both:
            assert warning.startswith("⚠️ 'Sheets2Anki::Biology' has questions of this")
            assert "its questions start from zero" in warning

    def test_the_link_led_to_another_tab_before(self, web, connect):
        # Regression: it continued with the deck of the tab that was the first one then.
        first, second = self.many("last year"), self.many("this year")
        deck = connect("S1", "Biology")
        deck.sync(*first)
        cm.disconnect_deck(deck.url)
        links = {}
        for gid, rows in ((None, second), ("7", second), ("0", first)):
            url = web.sheet("S1", [HEADERS, *rows], title="Biology", gid=gid)
            links[gid] = url.replace("?usp=sharing", f"#gid={gid}") if gid else url

        def add(gid):
            dialog = AddDeckDialog()
            dialog.show()
            enter(dialog, links[gid])
            name = dialog.name_preview.text().partition("::")[2]
            dialog.add_button.click()
            stats = syncDecks().deck_results[0].stats
            info = cm.get_remote_decks()["S1"]
            cm.disconnect_deck(url)
            return name, info["sheet_gid"], stats.created, stats.unchanged

        assert add("7") == ("Biology_2", "7", 12, 0)
        assert add(None) == ("Biology_2", "7", 0, 12)
        assert {*cm.get_disconnected_decks()} == {"S1#", "S1#7"}
        assert add("0") == ("Biology", "0", 0, 12)
        assert add(None) == ("Biology_2", None, 0, 12)

    @pytest.mark.parametrize("is_deleted", [False, True])
    def test_a_link_of_another_tab(self, dialog, web, disconnected, is_deleted):
        disconnected("0")
        if not is_deleted:
            web.sheet("S1", [HEADERS, *ROWS], gid="0")
        url = web.sheet("S1", [HEADERS, *self.CORRECTED], title="Biology", gid="7")

        enter(dialog, url.replace("?usp=sharing", "#gid=7"))
        assert dialog.name_preview.text() == "Sheets2Anki::Biology_2"
        assert len(web.requests) == 2  # Both links name a tab.

        content = web.sheet("S1", [HEADERS, *self.CORRECTED])
        if is_deleted:
            web.respond(self.tsv(web, HEADERS, *self.CORRECTED))
            web.respond(web.response("<title>Biology - Google</title>", "text/html"))
            web.respond(web.response("<html>Error</html>", "text/html"))
        enter(dialog, content)
        assert "validated" in dialog.status_label.text()
        assert dialog.name_preview.text() == "Sheets2Anki::Biology_2"

    @pytest.mark.parametrize("is_known", [True, False])
    @pytest.mark.parametrize(
        "original, goes_on",
        [
            ("corrected", False),
            ("the same", True),
            ("replaced", True),
            ("deleted", True),
        ],
    )
    def test_a_copy_of_a_tab(
        self, col, students, dialog, web, disconnected, original, goes_on, is_known
    ):
        """
        If the user replaces a spreadsheet with a file, its tabs get other numbers. That
        does not look different from a copy of a tab, unless the original still exists. The
        user may also move the rows to another tab, and use the first one for others.
        """
        # Regression: the copy got the deck of the original, and deleted notes there.
        students()
        deck_id = disconnected("7")
        [first, second] = ROWS[:2]
        corrected = [*first[:2], "corrected", *first[3:]]
        rows = [corrected if original == "corrected" else first, second]
        if original != "deleted":
            rows = self.CORRECTED if original == "replaced" else rows
            web.sheet("S1", [HEADERS, *rows], gid="7")
        url = web.sheet("S1", [HEADERS, *ROWS[:2]], title="Biology", gid="8")
        if not is_known:
            # On another computer, only the note types tell that there is another tab.
            cm.save_meta(cm.complete_meta({}))
            students()

        enter(dialog, url.replace("?usp=sharing", "#gid=8"))
        dialog.add_button.click()

        info = cm.get_remote_decks()["S1"]
        assert (info["local_deck_id"] == deck_id) == goes_on
        assert {*cm.get_disconnected_decks()} == (set() if goes_on else {"S1#7"})
        notes = {*col.find_notes("")}
        [result] = syncDecks().deck_results
        assert (result.stats.created, result.stats.deleted) == (0 if goes_on else 1, 0)
        assert notes <= {*col.find_notes("")}
        assert syncDecks().deck_results[0].stats.unchanged == 1

    def test_the_settings_were_lost(self, col, dialog, web, connect, remote_deck):
        """The note types tell which tabs there are, and the title they had."""
        deck_ids = {}
        for gid in ("7", "8"):
            row = ["1", f"tab {gid}", "a", "true", ""]
            deck = connect("S1", "Biology", gid, remote_deck(row))
            deck.sync(row)
            deck_ids[gid] = deck.deck_id
            col.decks.rename(deck.deck_id, f"Mine::{gid}")
            cm.save_meta(cm.complete_meta({}))
        web.sheet("S1", [HEADERS, ["1", "corrected", "a", "true", ""]], gid="7")

        enter(dialog, web.url("S1").replace("?usp=sharing", "#gid=7"))

        assert dialog.name_preview.text() == "Mine::7"
        assert dialog.name_label.text() == "Continues with your existing deck:"
        known = cm.get_disconnected_decks()
        assert {key: info["local_deck_id"] for key, info in known.items()} == {
            f"S1#{gid}": deck_id for gid, deck_id in deck_ids.items()
        }
        assert {info["remote_deck_name"] for info in known.values()} == {"Biology"}

    @staticmethod
    def tsv(web, *rows):
        text = "\n".join("\t".join(row) for row in rows)
        return web.response(text, "text/tab-separated-values")

    @pytest.mark.parametrize(
        ("name", "goes_on"), [("UPDATED AT", True), ("ANSWER", False)]
    )
    def test_a_cell_that_changes_with_each_download(
        self, dialog, web, disconnected, name, goes_on
    ):
        # Regression: a column with the time, which the add-on does not use, made the tab
        # look like another one than itself, and it started from zero.
        disconnected(None)
        url = web.sheet("S1", [HEADERS], title="Biology")

        def download(time):
            rows = [[*row[:2], "a", *row[3:], "x"] for row in self.CORRECTED]
            headers = [*HEADERS, "UPDATED AT"]
            rows[0][headers.index(name)] = time
            return self.tsv(web, headers, *rows)

        web.respond(download("10:00:00"))
        web.respond(web.response("<title>Biology - Google</title>", "text/html"))
        web.respond(download("10:00:01"))

        enter(dialog, url.replace("?usp=sharing", "#gid=0"))

        label = "Continues with your existing" if goes_on else "Deck will be created as"
        assert label in dialog.name_label.text()

    @pytest.mark.parametrize("problem", [None, TimeoutError(), "not a deck"])
    def test_no_reply_about_the_other_link(self, dialog, web, connect, problem):
        """Whether both links lead to the same tab is not certain then."""
        # Regression: nobody told the user. The tab is a copy, and overwrote a note.
        rows = self.many("q")
        web.sheet("S1", [HEADERS, *rows], title="Biology")
        deck = connect("S1", "Biology")
        deck.sync(*rows)
        cm.disconnect_deck(deck.url)
        rows[0][1] = "corrected"
        url = web.sheet("S1", [HEADERS, *rows], title="Biology", gid="7")
        cm.update_settings(max_sync_retries=1)
        if problem:
            web.respond(self.tsv(web, HEADERS, *rows))
            web.respond(web.response("<title>Biology - Google</title>", "text/html"))
            web.respond(problem if problem != "not a deck" else self.tsv(web, "xy"))

        enter(dialog, url.replace("?usp=sharing", "#gid=7"))

        is_unknown = isinstance(problem, TimeoutError)
        text = dialog.status_label.text()
        assert ("cannot compare the two (Timeout of " in text) == is_unknown
        assert ("validated successfully" in text) != is_unknown
        assert dialog.status_indicator.text() == ("⚠️" if is_unknown else "✅")
        assert ("Continues" in dialog.name_label.text()) == bool(problem)
        assert dialog.add_button.isEnabled()

    def test_the_other_link_without_any_row(self, dialog, web, disconnected):
        """Two empty tabs do not have the same content."""
        disconnected("7")

        enter(dialog, web.sheet("S1", [HEADERS], title="Biology"))

        assert dialog.name_preview.text() == "Sheets2Anki::Biology_2"
        assert len(web.requests) == 2

    def test_the_title_cannot_be_read_any_more(self, col, dialog, web, connect):
        # Regression: it got a made-up name, and so did its deck and note types.
        for title in ("Physics", "Biology"):
            deck = connect("S1", title)
            deck.sync(*ROWS[:2])
            cm.disconnect_deck(deck.url)

        enter(dialog, web.sheet("S1", [HEADERS, *ROWS]))
        assert dialog.name_preview.text() == "Sheets2Anki::Biology"
        dialog.add_button.click()

        info = cm.get_remote_decks()["S1"]
        assert info["remote_deck_name"] == "Biology"
        assert [*info["note_types"].values()] == [
            "Sheets2Anki - Biology - [MISSING_STUDENT] - Basic"
        ]

    @pytest.mark.parametrize("same", [True, False])
    def test_a_deck_of_an_older_version(self, dialog, connect, web, same):
        # Regression: version 3.0.3 did not remember a disconnected deck. Another
        # spreadsheet with the same title got it, and deleted the notes in it.
        first = connect("S1", "Biology")
        first.sync(["1", "q1", "a", "true", ""])
        old_id = first.deck_id
        first.forget()
        question = "q1" if same else "something else"
        rows = [["1", question, "a", "true", ""], ["2", "new", "a", "true", ""]]

        enter(dialog, web.sheet("S2", [HEADERS, *rows], title="Biology"))
        label, name = dialog.name_label.text(), dialog.name_preview.text()
        dialog.add_button.click()

        info = cm.get_remote_decks()["S2"]
        assert info["local_deck_name"] == name
        if same:
            assert label == "Continues with your existing deck:"
            assert info["local_deck_id"] == old_id
        else:
            assert label == "Deck will be created as:"
            assert name == "Sheets2Anki::Biology_2"

    def test_the_window_grows_with_the_preview(self, dialog, connect, web, wait_until):
        connect("S1", "Biology")
        screen = dialog.screen().availableGeometry()
        width, height = dialog.width(), dialog.height()
        # The window is at the lower right corner of the screen.
        dialog.move(screen.right() - width, screen.bottom() - height)

        enter(dialog, web.sheet("S2", [HEADERS, *ROWS], title="Biology"))
        wait_until(lambda: dialog.width() > width and dialog.height() > height)

        assert dialog.conflict_warning.isVisible()
        # Regression: the button was below the edge of the screen.
        assert screen.contains(dialog.frameGeometry())
        button = dialog.add_button
        corner = button.mapToGlobal(QPoint(button.width(), button.height()))
        assert screen.contains(corner)


class TestErrors:
    @pytest.fixture
    def no_uncaught_errors(self, monkeypatch):
        """Anki shows a window with the text of the program for each of them."""
        errors = []
        monkeypatch.setattr("sys.excepthook", lambda *error: errors.append(error))
        yield
        assert not errors

    def test_damaged_settings(self, dialog, web, damage_settings, no_uncaught_errors):
        damage_settings()

        dialog.url_edit.setText(web.url("S1"))

        assert dialog.status_label.text().startswith("Error: ")
        assert "meta.json" in dialog.status_label.text()
        assert not dialog.validation_timer.isActive()

    def test_settings_damaged_before_the_download(
        self, dialog, web, damage_settings, no_uncaught_errors
    ):
        dialog.url_edit.setText(web.sheet("S1", [HEADERS, *ROWS]))
        damage_settings()

        dialog.validation_timer.timeout.emit()

        assert "meta.json" in dialog.status_label.text()
        assert not dialog.progress_bar.isVisible()
        assert not dialog.add_button.isEnabled()

    def test_a_private_spreadsheet(self, dialog, web):
        web.respond(web.response("<html>Sign in</html>", "text/html"))

        # The address bar always has the tab.
        enter(dialog, web.url("S1").replace("?usp=sharing", "?gid=0#gid=0"))

        text = dialog.status_label.text()
        assert text.startswith("Error: ") and "Anyone with the link" in text
        assert "one tab" not in text
        assert not dialog.add_button.isEnabled()
        assert not dialog.progress_bar.isVisible()

    def test_a_link_to_the_wrong_tab(self, dialog, web):
        url = web.sheet("S1", [["Name", "Grade"], ["Ana", "10"]])

        enter(dialog, url.replace("?usp=sharing", "?gid=77#gid=77"))

        assert "gid=77" in web.requests[0].full_url
        assert "The link points to one tab" in dialog.status_label.text()

    def test_the_link_changes_during_the_download(self, dialog, web, monkeypatch):
        released = threading.Event()
        monkeypatch.setattr(add_deck_dialog, "_download", lambda *_: released.wait(10))
        QTimer.singleShot(0, lambda: dialog.url_edit.setText("https://other"))

        enter(dialog, web.url("S1"))
        released.set()

        assert "valid Google Sheets URL" in dialog.status_label.text()
        assert not dialog.step2_group.isVisible()
        assert not dialog.progress_bar.isVisible()

    def test_the_link_changes_when_the_download_ends(self, dialog, web, monkeypatch):
        # Regression: the first spreadsheet was shown, and connected to the second link.
        first = web.sheet("S1", [HEADERS, *ROWS], title="Biology")
        second = web.sheet("S2", [HEADERS, ROWS[0]], title="Physics")
        released = threading.Event()
        download = add_deck_dialog._download

        def wait_and_download(*args):
            released.wait(10)
            return download(*args)

        def paste():
            dialog.url_edit.setText(second)
            released.set()
            time.sleep(0.1)  # Meanwhile, the download ends.

        monkeypatch.setattr(add_deck_dialog, "_download", wait_and_download)
        QTimer.singleShot(50, paste)

        enter(dialog, first)

        assert "Validating" in dialog.status_label.text()
        assert not dialog.add_button.isEnabled()
        assert not dialog.step2_group.isVisible()

    @pytest.mark.parametrize("fails", ["first", "second", "none"])
    def test_the_same_link_again_during_the_download(
        self, dialog, web, monkeypatch, fails
    ):
        # Regression: the reply to the first request ended the second one, and nobody
        # noticed what that one said.
        url = web.sheet("S1", [HEADERS, *ROWS], title="Biology")
        started, released = threading.Event(), threading.Event()
        download = add_deck_dialog._download
        progress = []

        def wait_and_download(*args):
            number = "second" if started.is_set() else "first"
            started.set()
            if number == "first":
                released.wait(10)
            if number == fails:
                raise RemoteDeckError("No reply.")
            return download(*args)

        def paste():
            dialog.url_edit.clear()
            enter(dialog, url)
            released.set()

        monkeypatch.setattr(add_deck_dialog, "_download", wait_and_download)
        QTimer.singleShot(20, lambda: progress.append(dialog.progress_bar.isVisible()))
        QTimer.singleShot(50, paste)

        enter(dialog, url)

        assert progress == [True]
        assert not dialog.progress_bar.isVisible()
        if fails == "second":
            assert dialog.status_label.text() == "Error: No reply."
            assert not dialog.add_button.isEnabled()
        else:
            assert "validated successfully" in dialog.status_label.text()
            assert dialog.add_button.isEnabled()

    def test_the_dialog_is_closed_during_the_download(self, dialog, web, monkeypatch):
        released, replies = threading.Event(), []

        def wait(*_):
            replies.append(released.wait(10))

        monkeypatch.setattr(add_deck_dialog, "_download", wait)
        QTimer.singleShot(0, dialog.reject)

        enter(dialog, web.url("S1"))

        assert not replies  # Nobody waits for it any more.
        released.set()
        assert not dialog.isVisible()
        assert not dialog.add_button.isEnabled()


class TestAdding:
    def test_add(self, col, web, dialogs):
        url = web.sheet("S1", [HEADERS, *ROWS], title="Biology")

        def add(dialog):
            dialog.show()
            enter(dialog, url)
            dialog.add_button.click()
            return dialog.result()

        dialogs.answer(add)

        assert show_add_deck_dialog() == (
            True,
            {"url": url, "name": "Sheets2Anki::Biology"},
        )
        info = cm.get_deck_info(url)
        assert info["remote_deck_name"] == "Biology"
        assert info["sheet_gid"] is None
        assert info["last_sync"] is None
        assert col.decks.name(info["local_deck_id"]) == "Sheets2Anki::Biology"

    @pytest.mark.parametrize("key", [Qt.Key.Key_Return, Qt.Key.Key_Enter])
    def test_enter_adds_the_deck(self, dialog, web, key):
        # Regression: Enter pressed "Cancel".
        url = web.sheet("S1", [HEADERS, *ROWS], title="Biology")
        dialog.url_edit.setText(url)

        QTest.keyClick(dialog.url_edit, key)
        assert dialog.isVisible(), "The link is not checked yet."
        enter(dialog, f"{url}#gid=0")
        QTest.keyClick(dialog.url_edit, key)

        assert dialog.result() == DialogAccepted
        assert cm.get_deck_info(url) is not None

    def test_the_tab_in_the_link_is_remembered(self, dialog, web):
        url = web.sheet("S1", [HEADERS, *ROWS]).replace("?usp=sharing", "#gid=77")

        enter(dialog, url)
        dialog.add_button.click()

        assert dialog.result() == DialogAccepted
        assert cm.get_deck_info(url)["sheet_gid"] == "77"

    def test_the_users_own_deck_is_not_taken_over(self, col, dialog, web, add_basic):
        mine = add_basic("Sheets2Anki::Biology")

        enter(dialog, web.sheet("S1", [HEADERS, *ROWS], title="Biology"))
        dialog.add_button.click()

        info = cm.get_deck_info(web.url("S1"))
        assert info["local_deck_name"] == "Sheets2Anki::Biology_2"
        assert info["local_deck_id"] != mine.cards()[0].did

    def test_cancelling(self, col, dialogs):
        assert show_add_deck_dialog() == (False, None)
        assert cm.get_remote_decks() == {}

    def test_an_error(self, dialog, web, dialogs, monkeypatch):
        enter(dialog, web.sheet("S1", [HEADERS, *ROWS]))

        def fail(_):
            raise cm.MetaStoreError("disk full")

        monkeypatch.setattr(cm, "save_meta", fail)
        dialog.add_button.click()

        assert "Error Adding Deck" in dialogs.text and "disk full" in dialogs.text
        assert dialog.isVisible()
        monkeypatch.undo()
