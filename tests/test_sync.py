"""The whole synchronization, from the selected decks to the summary."""

import os
import shutil
import threading

import pytest
from anki.collection import Collection
from aqt.qt import QApplication
from aqt.qt import QTimer

from src import config_manager as cm
from src import sync
from src.anki_ops import own_deck
from src.image_processor import ImageProcessorError
from src.note_sync import NoteSync
from src.sheet_url import RemoteDeckError
from src.sync import syncDecks
from src.ui.sync_progress_dialog import SyncProgressDialog
from tests.conftest import counts

pytestmark = pytest.mark.integration

HEADERS = ("ID", "QUESTION", "ANSWER", "SYNC", "STUDENTS")


@pytest.fixture
def publish(web):
    """Publishes a spreadsheet: ``publish("SHEET1", ("1", "q", "a"))``."""

    def sheet(sheet_id, *rows, title=None):
        defaults = ("", "", "", "true", "")
        full = [[*row, *defaults[len(row) :]] for row in rows]
        return web.sheet(sheet_id, [HEADERS, *full], title)

    return sheet


@pytest.fixture
def log(monkeypatch):
    """The messages of the progress window."""
    messages = []
    original = SyncProgressDialog.log

    def record(dialog, message):
        messages.append(message)
        original(dialog, message)

    monkeypatch.setattr(SyncProgressDialog, "log", record)
    return messages


@pytest.fixture
def backups():
    """The names of the automatic backups."""

    def names():
        folder = cm.get_auto_backup_directory()
        return sorted(name for name in os.listdir(folder) if "_auto_" in name)

    return names


@pytest.fixture
def asked(monkeypatch):
    """Answers yes/no questions with a queued reply, and records them."""

    class Questions(list):
        replies = []

        def reply(self, *answers):
            self.replies = [*answers]

    questions = Questions()

    def question(_parent, title, text, *, detailed_text, yes_text, destructive, **_):
        # Enter must never say yes to any of them.
        assert destructive
        questions.append(f"{title}\n{text}\n{detailed_text}\n[{yes_text}]")
        answer = questions.replies.pop(0)
        return answer() if callable(answer) else answer

    monkeypatch.setattr("src.styled_messages.StyledMessageBox.question", question)
    return questions


def progress_dialog() -> SyncProgressDialog:
    """The progress window that is open right now."""
    return next(
        widget
        for widget in QApplication.topLevelWidgets()
        if isinstance(widget, SyncProgressDialog) and widget.isVisible()
    )


# =============================================================================
# WHICH DECKS
# =============================================================================


class TestSelection:
    def test_all_decks_by_default(self, connect, publish, mw, dialogs):
        first, second = connect("SHEET1", "Biology"), connect("SHEET2", "Physics")
        publish("SHEET1", ("1", "q1", "a"))
        publish("SHEET2", ("1", "q1", "a"), ("2", "q2", "a"))

        report = syncDecks()

        assert report.is_complete
        assert (report.successful_decks, report.total_decks) == (2, 2)
        assert report.total_stats.created == 3
        assert [r.was_new_deck for r in report.deck_results] == [True, True]
        assert (len(first.notes()), len(second.notes())) == (1, 2)
        assert first.info["last_sync"] and first.info["sync_count"] == 1
        mw.reset.assert_called_once()
        assert "✅ Synchronization Complete!" in dialogs.texts[0]
        assert "2/2 decks synchronized without errors" in dialogs.texts[0]
        assert "Completed Successfully" in dialogs.texts[1]
        assert not any(dialog.isVisible() for dialog in dialogs.shown)

    def test_the_selected_links(self, connect, publish):
        first, second = connect("SHEET1", "Biology"), connect("SHEET2", "Physics")
        publish("SHEET1", ("1", "q", "a"))
        publish("SHEET2", ("1", "q", "a"))

        # Links win over names, and the same deck is synchronized only once.
        report = syncDecks(
            ["Sheets2Anki::Biology"], [second.url, second.url.replace("/edit", "/view")]
        )

        assert [result.deck_key for result in report.deck_results] == ["SHEET2"]
        assert first.notes() == {}

    @pytest.mark.parametrize("name", ["Sheets2Anki::Biology", "My biology"])
    def test_the_selected_names(self, col, connect, publish, name):
        deck = connect("SHEET1", "Biology")
        connect("SHEET2", "Physics")
        publish("SHEET1", ("1", "q", "a"))
        # The stored name is the old one until the next sync.
        col.decks.rename(col.decks.get(deck.deck_id), "My biology")

        report = syncDecks([name])

        assert [result.deck_key for result in report.deck_results] == ["SHEET1"]
        assert deck.info["local_deck_name"] == "My biology"

    def test_unknown_decks(self, connect, web, dialogs):
        connect()

        assert syncDecks(["Nope", "Nada"]) is None
        assert "None of the selected decks were found" in dialogs.text
        assert "Selected decks: Nope, Nada" in dialogs.text
        assert syncDecks(selected_deck_urls=[web.url("OTHER")]) is None
        assert syncDecks(selected_deck_urls=[]) is None
        assert len(dialogs.shown) == 3
        assert web.requests == []

    def test_no_connected_decks(self, col, dialogs):
        assert syncDecks() is None
        assert "No remote decks configured" in dialogs.text

    def test_no_open_collection(self, dialogs):
        assert syncDecks() is None
        assert "Anki is not ready" in dialogs.text

    def test_a_second_sync_during_the_first(self, connect, publish, dialogs):
        connect()
        publish("SHEET1", ("1", "q", "a"))
        inner = []
        dialogs.answer(lambda _dialog: inner.append(syncDecks()))

        assert syncDecks() is not None
        assert inner == [None]
        assert syncDecks() is not None


# =============================================================================
# DECKS
# =============================================================================


class TestDecks:
    def test_one_failure_does_not_stop_the_others(self, connect, publish, log, dialogs):
        gone, fine = connect("GONE", "Biology"), connect("SHEET2", "Physics")
        publish("SHEET2", ("1", "q", "a"))

        report = syncDecks()

        failed, synchronized = report.deck_results
        assert not failed.success and synchronized.success
        assert failed.error_message == "Synchronization failed"
        assert "does not exist" in failed.stats.error_details[0]
        assert (report.successful_decks, report.error_count) == (1, 1)
        assert gone.info["last_sync"] is None
        assert len(fine.notes()) == 1
        assert any(m.startswith("❌ Sheets2Anki::Biology: Sync failed") for m in log)
        assert "Synchronization Completed with Issues" in dialogs.texts[0]
        assert "1/2 decks" in dialogs.texts[0]

    def test_everything_failed(self, connect, dialogs):
        connect()

        assert not syncDecks().is_complete

        # Regression: the summary said "Completed with Issues".
        progress, summary = dialogs.texts
        assert "❌ Synchronization Failed" in progress
        assert "❌ Synchronization Failed" in summary

    def test_an_unexpected_error(self, connect, publish, log, monkeypatch):
        connect()
        publish("SHEET1", ("1", "q", "a"))
        monkeypatch.setattr(NoteSync, "run", lambda self: 1 / 0)

        [result] = syncDecks().deck_results

        assert not result.success
        assert "ZeroDivisionError" in result.stats.error_details[0]
        assert any("🔥 Sheets2Anki::Biology: Unexpected error" in m for m in log)

    def test_a_row_with_an_error(self, connect, publish, log):
        deck = connect()
        publish("SHEET1", ("1", "q1", "a"), ("1", "q2", "a"), ("2", "q3", "a"))

        report = syncDecks()

        [result] = report.deck_results
        assert result.error_message == "Finished with errors"
        assert report.successful_decks == 0
        assert len(deck.notes()) == 2
        assert deck.info["last_sync"], "The rest of the deck was synchronized."
        assert "⚠️ Sheets2Anki::Biology: Finished with 1 error(s)" in log

    def test_a_renamed_spreadsheet(self, col, connect, publish, log):
        deck = connect("SHEET1", "Biology")
        publish("SHEET1", ("1", "q", "a"), title="Zoology")

        [result] = syncDecks().deck_results

        assert result.deck_name == "Sheets2Anki::Zoology"
        assert col.decks.name(deck.deck_id) == "Sheets2Anki::Zoology"
        assert "🏷️ Biology → Zoology: Name updated automatically" in log

    def test_an_unreadable_title_changes_nothing(self, col, connect, publish):
        deck = connect("SHEET1", "Biology")
        publish("SHEET1", ("1", "q", "a"))

        syncDecks()

        assert col.decks.name(deck.deck_id) == "Sheets2Anki::Biology"
        assert deck.info["remote_deck_name"] == "Biology"

    @pytest.mark.parametrize("name", ["Sheets2Anki::Biology", "Renamed"])
    def test_a_deck_deleted_in_anki(self, col, connect, publish, add_basic, log, name):
        deck = connect()
        publish("SHEET1", ("1", "q", "a"))
        add_basic("Default")
        cm.link_local_deck(deck.key, deck.deck_id, name)
        col.decks.remove([deck.deck_id])

        report = syncDecks()

        assert report.is_complete and not report.total_stats.warnings
        assert own_deck(col, deck.deck_id)["name"] == "Sheets2Anki::Biology"
        assert len(deck.notes()) == 1
        assert col.decks.card_count(1, include_subdecks=False) == 1
        assert "♻️ Deck created again: 'Sheets2Anki::Biology'" in log

    def test_the_user_has_a_deck_with_its_former_name(self, col, connect, publish, log):
        deck = connect()
        publish("SHEET1", ("1", "q", "a"))
        syncDecks()
        deck_id = deck.deck_id
        col.decks.rename(deck_id, "Renamed")
        col.decks.id("Sheets2Anki::Biology")

        report = syncDecks()

        assert (deck.deck_id, deck.info["local_deck_name"]) == (deck_id, "Renamed")
        assert not report.total_stats.warnings
        assert not any("Deck created again" in line for line in log)

    def test_a_deleted_deck_whose_download_fails(self, col, connect, web):
        deck = connect()
        col.decks.remove([deck.deck_id])
        web.respond(web.response("<html>Sign in</html>", "text/html"))

        [result] = syncDecks().deck_results

        # Nobody knows yet what belongs in it.
        assert col.decks.id_for_name("Sheets2Anki::Biology") is None
        assert (result.deck_name, result.success) == ("Sheets2Anki::Biology", False)

    def test_a_deleted_deck_does_not_continue_with_the_notes_of_another(
        self, col, connect, publish
    ):
        other, deck = connect("SHEET1", "Biology"), connect("SHEET2", "Physics")
        other.sync(("1", "other", "a"))
        other.forget()
        col.decks.remove([deck.deck_id])
        publish("SHEET2", ("1", "q", "a"), title="Biology")

        assert syncDecks().total_stats.created == 1

        assert deck.info["local_deck_name"] == "Sheets2Anki::Biology_2"
        assert deck.notes().keys() == {"[MISSING_STUDENT]_1"}
        assert col.note_count() == 2

    def test_the_name_a_deck_has_now(self, col, connect, web, dialogs, log):
        # Regression: a deck renamed in Anki had its old name until it was synchronized.
        deck = connect()
        col.decks.rename(deck.deck_id, "Renamed")
        web.respond(web.response("<html>Sign in</html>", "text/html"))

        [result] = syncDecks().deck_results

        assert result.deck_name == "Renamed"
        assert "📥 Renamed: Downloading data..." in log
        assert "Biology" not in dialogs.text

    @pytest.mark.parametrize("download_fails", [False, True])
    def test_the_default_deck_below_a_deck(
        self, col, connect, publish, web, add_basic, download_fails
    ):
        # Regression: Anki shows an error for the deck "Default" itself, but removes its
        # cards and everything below it. The sync took it for an empty subdeck.
        deck = connect()
        publish("SHEET1", ("1", "q", "a"))
        mine = [add_basic("Default"), add_basic("Default::Mine")]
        col.decks.reparent([1], deck.deck_id)
        col.decks.id("Sheets2Anki::Biology::Default::Empty")
        if download_fails:
            web.respond(web.response("<html>Sign in</html>", "text/html"))

        syncDecks()

        assert {note.id for note in mine} <= set(col.find_notes(""))
        names = [entry.name for entry in col.decks.all_names_and_ids()]
        assert "Sheets2Anki::Biology::Default::Empty" in names

    def test_empty_subdecks_of_a_deck_below_the_default_deck(
        self, col, connect, publish
    ):
        deck = connect()
        publish("SHEET1", ("1", "q", "a"))
        col.decks.reparent([deck.deck_id], 1)
        col.decks.id("Default::Biology::Old")

        syncDecks()

        assert col.decks.id_for_name("Default::Biology::Old") is None
        assert len(deck.notes()) == 1

    def test_two_spreadsheets_with_one_title(self, col, connect, publish, study):
        # Regression: even if both use one deck, only their own notes count.
        first = connect("SHEET1", "Biology")
        publish("SHEET1", *[(str(n), f"q{n}", "a") for n in range(5)])
        syncDecks()
        cards = [study(note).id for note in first.notes().values()]
        first.forget()

        second = connect("SHEET2", "Biology")
        assert second.info["local_deck_name"] == "Sheets2Anki::Biology"
        publish("SHEET2", *[(str(n), "other", "b") for n in range(3)], title="Biology")
        report = syncDecks()

        assert report.is_complete and report.total_stats.created == 3
        assert [col.get_card(card_id).ivl for card_id in cards] == [30] * 5
        assert col.note_count() == 8
        assert syncDecks().total_stats.unchanged == 3

    def test_syncing_again_changes_nothing(self, connect, publish, study):
        deck = connect()
        publish("SHEET1", ("1", "q", "a"))
        syncDecks()
        card = study(deck.notes()["[MISSING_STUDENT]_1"])

        report = syncDecks()

        assert not report.total_stats.has_changes()
        assert report.total_stats.unchanged == 1
        assert not report.deck_results[0].was_new_deck
        assert deck.notes()["[MISSING_STUDENT]_1"].cards()[0].ivl == card.ivl

    def test_empty_subdecks_go_and_options_are_applied(self, col, connect, publish):
        deck = connect()
        publish("SHEET1", ("1", "q", "a"))
        col.decks.id("Sheets2Anki::Biology::Old::Empty")

        syncDecks()

        names = [entry.name for entry in col.decks.all_names_and_ids()]
        assert not any("Old" in name for name in names)
        options = col.decks.config_dict_for_deck_id(deck.deck_id)["name"]
        assert options == "Sheets2Anki - Default Options"

    def test_the_bar_only_moves_forward(self, connect, publish, monkeypatch):
        connect("SHEET1", "Biology")
        connect("SHEET2", "Physics")
        rows = [(str(n), "q", "a") for n in range(150)]
        publish("SHEET1", *rows)
        publish("SHEET2", *rows)
        values = []
        original = SyncProgressDialog.set_value

        def record(dialog, value):
            values.append((value, dialog.bar.maximum()))
            original(dialog, value)

        monkeypatch.setattr(SyncProgressDialog, "set_value", record)

        syncDecks()

        assert values == sorted(values)
        assert values[-1] == (300, 300)
        # At most one step per percent, not one per note: repainting takes time too.
        assert len(values) < 210


class TestNotesOfAnotherSpreadsheet:
    """
    The user moved a card from the deck of one spreadsheet into that of another one, which
    has a row with this ID. After that, version 3.0.3 registered its note type for both.
    """

    @pytest.fixture
    def moved(self, col, connect, publish, study):
        """The note, which was reviewed. It has the ID of row 3 of both spreadsheets."""
        biology, physics = connect("SHEET1", "Biology"), connect("SHEET2", "Physics")
        publish("SHEET1", *((str(n), f"biology {n}", "a") for n in (1, 2, 3)))
        publish("SHEET2", *((str(n), f"physics {n}", "a") for n in (2, 3, 4)))
        syncDecks()
        note = physics.notes()["[MISSING_STUDENT]_3"]
        study(note)
        col.set_deck([card.id for card in note.cards()], biology.deck_id)
        name = "Sheets2Anki - Biology - [MISSING_STUDENT] - Basic"
        cm.register_note_types(biology.url, {note.mid: name})
        for deck in (biology, physics):
            deck.as_in_303()
        return note

    def test_the_row_of_the_other_one_was_deleted(self, col, publish, moved, asked):
        # Regression: the note was deleted.
        publish("SHEET1", ("1", "biology 1", "a"), ("2", "biology 2", "a"))
        asked.reply(True)

        stats = syncDecks().total_stats

        assert "no longer contains 1 of the 3 notes" in asked[0]
        assert (stats.deleted, stats.unchanged) == (1, 5)
        assert col.get_note(moved.id).cards()[0].reps == 7

    def test_the_note_of_the_other_one_was_deleted(self, col, moved):
        # Regression: this one got the content of the other row.
        col.remove_notes(col.find_notes('"QUESTION:biology 3"'))

        stats = syncDecks().total_stats

        assert (stats.created, stats.unchanged) == (1, 5)
        assert col.get_note(moved.id)["QUESTION"] == "physics 3"
        assert len(col.find_notes('"QUESTION:biology 3"')) == 1

    def test_this_one_has_no_notes_of_this_kind(self, col, connect, publish, study):
        """Then the note type got the name that one of its own would have."""
        # Regression: the note was deleted.
        biology, physics = connect("SHEET1", "Biology"), connect("SHEET2", "Physics")
        publish("SHEET1", ("1", "biology {{c1::1}}", "a"))
        publish("SHEET2", ("2", "physics 2", "a"))
        syncDecks()
        [note] = physics.notes().values()
        study(note)
        col.set_deck(note.card_ids(), biology.deck_id)
        note_type = note.note_type()
        note_type["name"] = "Sheets2Anki - Biology - [MISSING_STUDENT] - Basic"
        col.models.update_dict(note_type)
        cm.register_note_types(biology.url, {note.mid: note_type["name"]})
        biology.as_in_303()
        physics.as_in_303(note_types={})

        stats = syncDecks().total_stats

        assert (stats.created, stats.deleted, stats.unchanged) == (1, 0, 1)
        assert col.get_note(note.id).cards()[0].reps == 7

    def test_a_note_in_a_deck_of_the_user(self, col, moved):
        # Regression: it was not found, so the row got a second note.
        cards = col.find_cards('"QUESTION:physics 4"')
        col.set_deck(cards, col.decks.id("Mine"))

        stats = syncDecks().total_stats

        assert (stats.created, stats.unchanged) == (0, 6)
        assert col.find_cards('"QUESTION:physics 4"') == cards


class TestDeckOfAForgottenSpreadsheet:
    """
    Version 3.0.3 remembered nothing of a disconnected spreadsheet. It connected the next one
    with this title to the same deck, but did not synchronize it any more.
    """

    @pytest.fixture
    def first(self, connect, publish, study):
        """Its rows. They have the same IDs as those of the second one."""
        first = connect("SHEET1")
        rows = [(str(n), f"first {n}", "a") for n in (1, 2, 3)]
        publish("SHEET1", *rows)
        syncDecks()
        for note in first.notes().values():
            study(note)
        first.forget()
        return rows

    @pytest.fixture
    def second(self, first, connect, publish):
        second = connect("SHEET2")
        publish("SHEET2", *((str(n), f"second {n}", "a") for n in (1, 2, 3)))
        meta = cm.get_meta()
        info = meta["decks"]["SHEET2"]
        del info["other_deck_ids"]  # Only this version stores them.
        cm.save_meta(meta)
        return second

    def test_it_gets_a_deck_of_its_own(self, col, second):
        # Regression: its notes came into the deck of the first one.
        query = """select c.id, c.did, c.reps, n.flds
            from cards c join notes n on c.nid = n.id order by c.id"""
        before = col.db.all(query)

        [first_sync] = syncDecks().deck_results
        [second_sync] = syncDecks().deck_results

        assert counts(first_sync.stats) == {"created": 3}
        [warning] = first_sync.stats.warnings
        assert "'Sheets2Anki::Biology' is not the deck of this spreadsheet" in warning
        assert counts(second_sync.stats) == {"unchanged": 3}
        assert not second_sync.stats.warnings
        assert second.info["local_deck_name"] == "Sheets2Anki::Biology_2"
        assert col.db.all(query)[:3] == before

    def test_the_first_one_is_connected_again(
        self, col, connect, first, second, remote_deck
    ):
        rows = [(*row, "true", "") for row in first]
        syncDecks()

        again = connect("SHEET1", content=remote_deck(*rows))

        assert again.info["local_deck_name"] == "Sheets2Anki::Biology"
        assert syncDecks().total_stats.unchanged == 6
        assert [note.cards()[0].reps for note in again.notes().values()] == [7] * 3


class TestMassDeletion:
    @pytest.fixture
    def deck(self, connect, publish):
        deck = connect()
        publish("SHEET1", *[(str(n), "q", "a") for n in range(12)])
        syncDecks()
        publish("SHEET1", ("1", "q", "a"))
        return deck

    def test_keeping_the_notes(self, deck, asked):
        asked.reply(False)

        report = syncDecks()

        assert "11 of the 12 notes in 'Sheets2Anki::Biology'" in asked[0]
        assert "[DELETE 11 NOTES]" in asked[0]
        assert len(deck.notes()) == 12
        assert "They were kept" in report.deck_results[0].stats.warnings[0]
        assert report.is_complete

    def test_deleting_them(self, deck, asked):
        asked.reply(True)

        assert syncDecks().total_stats.deleted == 11
        assert len(deck.notes()) == 1


class TestOtherQuestions:
    @pytest.fixture
    def deck(self, connect, publish):
        deck = connect()
        publish("SHEET1", *[(str(n), f"q{n}", "a") for n in range(12)])
        syncDecks()
        return deck

    @pytest.mark.parametrize("reply", [True, False])
    def test_another_tab_is_the_first_one_now(self, deck, publish, asked, reply):
        publish("SHEET1", *[(str(n), f"new {n}", "a") for n in range(12)])
        asked.reply(reply)

        report = syncDecks()

        [question] = asked
        assert "Almost all questions of 12 notes are others in the" in question
        assert "another tab is the first one now, keep the notes, too" in question
        assert "[REPLACE QUESTIONS]" in question
        assert report.total_stats.updated == (12 if reply else 0)
        assert len(report.deck_results[0].stats.warnings) == (not reply)
        assert (report.is_complete, report.has_failed) == (reply, False)
        [history] = cm.get_global_student_config()["sync_history"].values()
        assert history["total_syncs"] == (2 if reply else 1)

    @pytest.mark.parametrize("reply", [True, False])
    def test_another_tab_with_other_ids(self, deck, publish, asked, log, reply):
        publish("SHEET1", *[(str(n), f"new {n}", "a") for n in range(20, 32)])
        asked.reply(reply, reply)

        report = syncDecks()

        assert len(asked) == (2 if reply else 1)
        assert "Is This the Right Tab?" in asked[0]
        assert "has almost none of the 12 notes in 'Sheets2Anki::Biology'" in asked[0]
        assert "another tab is the first one now, change nothing" in asked[0]
        assert "[SYNCHRONIZE ANYWAY]" in asked[0]
        total = report.total_stats
        assert (total.created, total.deleted) == ((12, 12) if reply else (0, 0))
        refused = "⏸️ Sheets2Anki::Biology: Nothing was changed"
        assert (refused in log) == (not reply)

    @pytest.mark.parametrize("reply", [True, False])
    def test_new_rows_have_the_ids_of_old_ones(self, deck, publish, asked, reply):
        """The rows of the last unit are switched off, and the next one also begins with 1."""
        rows = [
            (str(n), f"{text}{n}", "a", sync)
            for text, sync in (("q", "false"), ("new ", "true"))
            for n in range(12)
        ]
        publish("SHEET1", *rows)
        asked.reply(reply)

        report = syncDecks()

        [question] = asked
        assert "Other rows have the IDs of 12 notes in the spreadsheet of" in question
        assert "Give these rows IDs that no row had before" in question
        assert "[REPLACE QUESTIONS]" in question
        assert report.total_stats.updated == (12 if reply else 0)
        first = {
            note["QUESTION"].rstrip("0123456789") for note in deck.notes().values()
        }
        assert first == {"new " if reply else "q"}
        assert "Duplicate IDs" in report.deck_results[0].stats.error_details[0]

    def test_the_rows_were_numbered_again(self, deck, publish, asked):
        publish("SHEET1", *[(str(n), f"q{n - 1}", "a") for n in range(13)])
        asked.reply(False)

        syncDecks()

        [question] = asked
        assert (
            "12 notes have other IDs in the spreadsheet of 'Sheets2Anki::B" in question
        )
        assert "another tab is the first one now, keep the notes, too" in question
        assert "[SYNCHRONIZE ANYWAY]" in question
        assert [note["QUESTION"] for note in deck.notes().values()] == [
            f"q{n}" for n in range(12)
        ]


# =============================================================================
# ANOTHER COLLECTION
# =============================================================================


class TestAnotherCollection:
    """The settings belong to the add-on, whatever collection is open in Anki."""

    @staticmethod
    def rows(count):
        return [(str(number), f"q{number}", "a") for number in range(count)]

    def test_two_profiles(self, col, mw, connect, publish, tmp_path):
        """Both of them keep their notes, although each sync only knows one."""
        connect("SHEET1", "Biology")
        other = Collection(str(tmp_path / "other.anki2"))
        notes = {col: set(), other: set()}

        for count, title in enumerate(["Biology", "Biology", *["Zoology"] * 3], 1):
            publish("SHEET1", *self.rows(count), title=title)
            for mw.col in (col, other):
                report = syncDecks()

                assert report.is_complete
                assert report.total_stats.unchanged == len(notes[mw.col])
                notes[mw.col] |= set(mw.col.find_notes(""))
                assert len(notes[mw.col]) == mw.col.note_count() == count

        # Regression: after the first profile had renamed the deck, the second one got
        # another deck in each sync, "Zoology_2" and so on.
        root = other.decks.id_for_name("Sheets2Anki")
        decks = [
            name for name, _ in other.decks.children(root) if name.count("::") == 1
        ]
        other.close()
        assert decks == ["Sheets2Anki::Biology"]

    def test_a_student_disabled_in_two_profiles(
        self, col, mw, connect, publish, students, asked, tmp_path
    ):
        # Regression: after the first one had removed Bia's notes, the second one did not
        # know them any more. If only a few were left, and their row was gone, they stayed.
        students("Ana", "Bia", auto_remove_disabled_students=True)
        deck = connect("SHEET1", "Biology")
        other = Collection(str(tmp_path / "other.anki2"))
        publish("SHEET1", ("1", "q", "a", "true", "Ana, Bia"), title="Biology")
        for mw.col in (col, other):
            syncDecks()
        students("Ana")
        publish("SHEET1", ("2", "q", "a", "true", "Ana, Bia"), title="Biology")

        for mw.col in (col, other):
            asked.reply(True)
            assert syncDecks().is_complete

            assert "• Bia (1 note)" in asked[-1]
            keys = [mw.col.get_note(i)["ID"] for i in mw.col.find_notes("")]
            assert keys == ["Ana_2"]
        assert len(asked) == 2
        assert set(deck.info["note_types"].values()) == {
            "Sheets2Anki - Biology - Ana - Basic"
        }
        other.close()

    def test_a_backup_of_anki_was_opened(self, col, mw, connect, publish, tmp_path):
        """The settings know note types and names that the collection does not have."""
        deck = connect("SHEET1", "Biology")
        publish("SHEET1", *self.rows(2), title="Biology")
        syncDecks()
        before = set(col.find_notes(""))
        col.close()
        backup = shutil.copy(col.path, tmp_path / "backup.anki2")
        col.reopen()
        publish("SHEET1", *self.rows(3), ("3", "{{c1::new}}", "a"), title="Zoology")
        syncDecks()
        assert col.note_count() == 4

        mw.col = Collection(str(backup))
        report = syncDecks()

        assert report.is_complete
        assert (report.total_stats.unchanged, report.total_stats.created) == (2, 2)
        assert before < set(mw.col.find_notes(""))
        assert mw.col.decks.name(deck.deck_id) == "Sheets2Anki::Biology"
        mw.col.close()


# =============================================================================
# STEPS AROUND THE DECKS
# =============================================================================


class TestDisabledStudents:
    @pytest.fixture
    def deck(self, connect, publish, students):
        students("Ana", "Bia", auto_remove_disabled_students=True)
        deck = connect()
        publish("SHEET1", ("1", "q", "a", "true", "Ana, Bia"))
        syncDecks()
        students("Ana")
        return deck

    def test_declining_changes_nothing(self, deck, asked, backups, web, mw, dialogs):
        asked.reply(False)
        before = len(backups()), len(web.requests), len(dialogs.shown)
        mw.reset.reset_mock()

        assert syncDecks() is None

        assert "• Bia (1 note)" in asked[0]
        assert set(deck.notes()) == {"Ana_1", "Bia_1"}
        assert (len(backups()), len(web.requests), len(dialogs.shown)) == before
        mw.reset.assert_not_called()
        assert "Bia" in cm.get_students_with_sync_history()

    def test_accepting(self, col, deck, asked, log):
        asked.reply(True)

        report = syncDecks()

        assert set(deck.notes()) == {"Ana_1"}
        assert report.notices == ["Removed 1 note(s) of disabled students: Bia"]
        assert "🧹 Removed data for 1 disabled student(s)" in log
        assert cm.get_students_with_sync_history() == {"Ana"}
        names = [entry.name for entry in col.decks.all_names_and_ids()]
        assert not any("Bia" in name for name in names)
        # Nothing is left to ask about.
        assert syncDecks().notices == []

    def test_only_those_with_notes_are_named(self, deck, asked, log):
        cm.update_student_sync_history({"Zoe"})
        asked.reply(True)

        report = syncDecks()

        assert "Zoe" not in asked[0]
        assert report.notices == ["Removed 1 note(s) of disabled students: Bia"]
        assert "🧹 Removed data for 1 disabled student(s)" in log
        assert cm.get_students_with_sync_history() == {"Ana"}

    @pytest.mark.parametrize("reply", [False, True])
    def test_notes_that_are_only_found_during_the_sync(self, deck, asked, reply):
        # Regression: they were deleted without a question that names the student.
        deck.as_in_303(note_types={})
        asked.reply(reply)

        report = syncDecks()

        [question] = asked
        assert "contains 1 of the 2 notes in 'Sheets2Anki::Biology', or" in question
        assert "or their students are disabled (Bia)." in question
        assert "[DELETE 1 NOTE]" in question
        assert set(deck.notes()) == ({"Ana_1"} if reply else {"Ana_1", "Bia_1"})
        assert report.is_complete
        if not reply:
            # Now the sync knows them, and asks before it begins.
            asked.reply(False)
            assert syncDecks() is None
            assert "• Bia (1 note)" in asked[1]

    def test_another_computer_made_their_notes(self, deck, asked):
        """Only the marks of the note types tell. That comes before the question."""
        types = {
            note_type_id: name
            for note_type_id, name in deck.info["note_types"].items()
            if "Ana" in name
        }
        assert len(types) == 1
        cm.update_deck_info(deck.key, note_types=types, unclear_notes={})
        asked.reply(False)

        assert syncDecks() is None

        [question] = asked
        assert "• Bia (1 note)" in question
        assert set(deck.notes()) == {"Ana_1", "Bia_1"}

    def test_a_deck_that_is_connected_again(
        self, col, connect, publish, students, asked
    ):
        # Regression: the user had agreed to delete Bia's notes in the other deck, so the
        # add-on did not know her any more. It deleted those in this one without a question.
        students("Ana", "Bia", auto_remove_disabled_students=True)
        first, second = connect("SHEET1", "Biology"), connect("SHEET2", "Physics")
        for name, sheet_id in (("Biology", "SHEET1"), ("Physics", "SHEET2")):
            publish(sheet_id, ("1", "q", "a", "true", "Ana, Bia"), title=name)
        syncDecks()
        cm.disconnect_deck(first.url)
        students("Ana")
        asked.reply(True)
        syncDecks()
        assert set(second.notes()) == {"Ana_1"}

        connect("SHEET1", "Biology")
        asked.reply(False)

        assert syncDecks() is None
        assert "• Bia (1 note)" in asked[1]
        assert set(first.notes()) == {"Ana_1", "Bia_1"}

    @pytest.mark.parametrize("reply", [False, True])
    def test_another_spreadsheet_with_the_same_title(
        self, col, connect, publish, students, asked, reply
    ):
        """Regression: looking for Bia's notes took over all note types of that name."""
        students("Ana", "Bia", auto_remove_disabled_students=True)
        first = connect("SHEET1", "Biology")
        rows = [(str(n), f"q{n}", "a", "true", "Ana") for n in range(5)]
        publish("SHEET1", *rows, title="Biology")
        syncDecks()
        notes = {note.id: note["QUESTION"] for note in first.notes().values()}
        first.forget()

        connect("SHEET2", "Biology")
        rows = [(str(n), f"other {n}", "a", "true", "Ana, Bia") for n in range(3)]
        publish("SHEET2", *rows, title="Biology")
        syncDecks()
        students("Ana")
        asked.reply(reply)
        syncDecks()
        students("Ana", "Bia", auto_remove_disabled_students=False)
        syncDecks()

        assert len(asked) == 1 and "• Bia (3 notes)" in asked[0]
        assert {i: col.get_note(i)["QUESTION"] for i in notes} == notes

    def test_a_student_without_notes_is_forgotten(self, col, deck, asked):
        col.remove_notes([deck.notes()["Bia_1"].id])

        assert syncDecks().notices == []
        assert asked == []
        assert cm.get_students_with_sync_history() == {"Ana"}


class TestBackup:
    @pytest.fixture
    def deck(self, connect, publish):
        deck = connect()
        publish("SHEET1", ("1", "q", "a"))
        return deck

    def test_before_every_sync(self, deck, backups, log):
        syncDecks()

        assert len(backups()) == 1
        assert "✅ Automatic backup created" in log

    def test_turned_off(self, deck, backups, log):
        cm.set_auto_backup_config(enabled=False)

        syncDecks()

        assert backups() == []
        assert not any("backup" in message for message in log)

    @pytest.fixture
    def broken_folder(self, tmp_path):
        (tmp_path / "file").write_text("not a folder")
        cm.set_auto_backup_config(directory=str(tmp_path / "file" / "backups"))

    def test_a_failure_can_stop_the_sync(self, deck, broken_folder, asked, web, mw):
        asked.reply(False)

        assert syncDecks() is None

        assert "The automatic backup could not be created" in asked[0]
        assert web.requests == []
        assert deck.notes() == {}
        mw.reset.assert_not_called()

    def test_going_on_without_it(self, deck, broken_folder, asked, dialogs):
        asked.reply(True)

        report = syncDecks()

        assert len(deck.notes()) == 1
        assert report.successful_decks == 1 and not report.is_complete
        assert report.errors[0].startswith("Automatic backup: ")
        assert "Synchronization Completed with Issues" in dialogs.texts[0]


class TestFailingSteps:
    def test_the_sync_goes_on(self, connect, publish, monkeypatch, log):
        deck = connect()
        publish("SHEET1", ("1", "q", "a"))

        def fail(*_, **__):
            raise RuntimeError("boom")

        monkeypatch.setattr(sync, "update_existing_note_type_templates", fail)
        monkeypatch.setattr(sync.anki_ops, "remove_empty_decks", fail)

        report = syncDecks()

        assert report.errors == [
            "Updating the card templates: boom",
            "Removing empty subdecks: boom",
        ]
        assert "⚠️ Removing empty subdecks failed (continuing...)" in log
        assert len(deck.notes()) == 1

    def test_errors_of_single_items(self, connect, publish, monkeypatch):
        connect()
        publish("SHEET1", ("1", "q", "a"))
        monkeypatch.setattr(
            sync, "update_existing_note_type_templates", lambda _: (0, ["Type: bad"])
        )
        monkeypatch.setattr(
            sync, "apply_automatic_deck_options_system", lambda: {"errors": ["Deck: x"]}
        )

        assert syncDecks().errors == ["Type: bad", "Deck options: Deck: x"]


class TestImages:
    @pytest.fixture
    def deck(self, connect, publish):
        cm.set_image_processor_config(enabled=True)
        deck = connect()
        cm.update_deck_info(deck.key, sheet_gid="7")
        publish("SHEET1", ("1", "q", "a"))
        return deck

    def test_before_the_download(self, deck, web, monkeypatch, log):
        calls = []

        def process(url, gid, is_cancelled):
            calls.append((url, gid, is_cancelled(), len(web.requests)))
            return "3 images processed"

        monkeypatch.setattr(sync, "process_images", process)

        assert syncDecks().is_complete
        assert calls == [(deck.url, "7", False, 0)]
        assert "📸 Sheets2Anki::Biology: 3 images processed" in log

    def test_a_link_that_names_no_tab(self, deck, monkeypatch):
        """The images are those of the tab that the marks of the note types name."""
        gids = []

        def process(_url, gid, _is_cancelled):
            gids.append(gid)
            return "done"

        monkeypatch.setattr(sync, "process_images", process)
        assert syncDecks().is_complete
        cm.update_deck_info(deck.key, sheet_gid=None)

        assert syncDecks().is_complete
        assert gids == ["7", "7"]

    def test_a_failure_is_a_warning(self, deck, monkeypatch):
        def fail(*_):
            raise ImageProcessorError("No key.")

        monkeypatch.setattr(sync, "process_images", fail)

        report = syncDecks()

        assert report.is_complete
        assert len(deck.notes()) == 1
        assert report.deck_results[0].stats.warnings == [
            "Not all images were processed. No key."
        ]

    def test_turned_off(self, deck, monkeypatch):
        cm.set_image_processor_config(enabled=False)
        monkeypatch.setattr(sync, "process_images", lambda *_: pytest.fail("called"))

        assert syncDecks().is_complete


# =============================================================================
# CANCELLING
# =============================================================================


class TestCancelling:
    @pytest.fixture
    def decks(self, connect, publish):
        publish("SHEET1", ("1", "q", "a"))
        publish("SHEET2", *[(str(n), "q", "a") for n in range(50)])
        publish("SHEET3", ("1", "q", "a"))
        names = (("SHEET1", "One"), ("SHEET2", "Two"), ("SHEET3", "Three"))
        return [connect(sheet_id, name) for sheet_id, name in names]

    def test_during_a_download(self, decks, mw, monkeypatch, dialogs, log):
        cm.set_ankiweb_sync_config("sync")
        released = threading.Event()
        original_download = sync._download
        original_log = SyncProgressDialog.log

        def download(settings):
            if "SHEET2" in settings["url"]:
                released.wait(10)
            return original_download(settings)

        def click_cancel(dialog, message):
            original_log(dialog, message)
            if message == "📥 Sheets2Anki::Two: Downloading data...":
                QTimer.singleShot(0, dialog.button.click)

        monkeypatch.setattr(sync, "_download", download)
        monkeypatch.setattr(SyncProgressDialog, "log", click_cancel)

        report = syncDecks()
        released.set()

        assert report.was_cancelled
        first, second = report.deck_results
        assert first.success and not second.success
        assert second.error_message.startswith("Cancelled")
        assert [len(deck.notes()) for deck in decks] == [1, 0, 0]
        assert decks[1].info["last_sync"] is None
        assert "🛑 Synchronization Cancelled" in dialogs.texts[0]
        assert "🔄 Refreshing interface..." in log
        mw.reset.assert_called_once()
        mw.on_sync_button_clicked.assert_not_called()

    def test_a_download_that_ends_at_the_same_time(self, decks, monkeypatch):
        def cancel_and_return(func, *args, **_):
            progress_dialog().reject()
            return func(*args)

        monkeypatch.setattr(sync, "run_off_thread", cancel_and_return)

        report = syncDecks()

        assert report.deck_results[0].error_message.startswith("Cancelled")
        assert decks[0].notes() == {}

    def test_while_notes_are_created(self, decks, monkeypatch):
        original = SyncProgressDialog.set_value

        def cancel_halfway(dialog, value):
            original(dialog, value)
            if value == 150:
                dialog.reject()

        monkeypatch.setattr(SyncProgressDialog, "set_value", cancel_halfway)

        report = syncDecks()

        assert report.was_cancelled
        assert report.deck_results[1].stats.created == 25
        assert report.total_stats.created == 26
        assert len(decks[1].notes()) == 25
        monkeypatch.setattr(SyncProgressDialog, "set_value", original)
        assert syncDecks().total_stats.created == 26
        assert len(decks[1].notes()) == 50

    def test_while_questions_disappear(self, decks, publish, monkeypatch):
        """Only this summary can name them: the next sync finds nothing new there."""
        rows = [(str(n), f"q{n}", f"a{n}") for n in range(50)]
        publish("SHEET2", *rows)
        assert syncDecks().total_stats.created == 52
        publish("SHEET2", ("0", "", "a0"), *rows[1:49], ("49", "", "a49"))
        original = SyncProgressDialog.set_value

        def cancel_halfway(dialog, value):
            original(dialog, value)
            if value == 150:
                dialog.reject()

        monkeypatch.setattr(SyncProgressDialog, "set_value", cancel_halfway)

        report = syncDecks()

        assert report.was_cancelled
        [warning] = report.deck_results[1].stats.warnings
        assert "1 note(s) have nothing to ask" in warning
        assert "no question: [MISSING_STUDENT]_0. Their cards are suspended" in warning

    def test_before_the_first_deck(self, decks, monkeypatch):
        monkeypatch.setattr(
            sync,
            "update_existing_note_type_templates",
            lambda _: (progress_dialog().reject(), (0, []))[1],
        )

        report = syncDecks()

        assert report.was_cancelled
        assert report.deck_results == []
        assert [deck.notes() for deck in decks] == [{}, {}, {}]

    def test_anki_closes_meanwhile(self, col, mw, decks, monkeypatch, dialogs):
        def close(*_, **__):
            mw.col = None
            raise RemoteDeckError("The window is gone.")

        monkeypatch.setattr(sync, "run_off_thread", close)

        assert syncDecks() is None

        assert dialogs.shown == []
        mw.reset.assert_not_called()
        mw.col = col
        assert syncDecks() is None


# =============================================================================
# ANKIWEB
# =============================================================================


class TestAnkiWeb:
    @pytest.fixture
    def deck(self, col, connect, publish):
        deck = connect()
        publish("SHEET1", ("1", "q", "a"))
        syncDecks()
        # As if the collection had been synchronized with AnkiWeb just now.
        col.db.execute("update col set scm = 0, ls = 1")
        return deck

    def test_started_if_configured(self, deck, mw):
        syncDecks()
        mw.on_sync_button_clicked.assert_not_called()

        cm.set_ankiweb_sync_config("sync")
        syncDecks()
        mw.on_sync_button_clicked.assert_called_once()

    def test_no_notice_without_a_reason(self, deck):
        assert syncDecks().notices == []

    def test_notice_after_a_change_of_type(self, deck, publish):
        publish("SHEET1", ("1", "{{c1::q}}", "a"))

        [notice] = syncDecks().notices

        assert "Anki will ask which one to keep" in notice
        # Only once: the user has not synchronized with AnkiWeb yet.
        assert syncDecks().notices == []
