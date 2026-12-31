"""Progress window, summary and question of a synchronization, with real event loops."""

import pytest
from aqt.qt import QApplication
from aqt.qt import QDialog
from aqt.qt import QLabel
from aqt.qt import QPushButton
from aqt.qt import Qt
from aqt.qt import QTimer
from PyQt6.QtTest import QTest

from src.styled_messages import StyledMessageBox
from src.sync_stats import DeckSyncResult
from src.sync_stats import SyncReport
from src.sync_stats import SyncStats
from src.ui.data_removal_confirmation import confirm_data_removal
from src.ui.data_removal_confirmation import generate_data_removal_message
from src.ui.sync_progress_dialog import SyncProgressDialog
from src.ui.sync_summary_dialog import SyncSummaryDialog

pytestmark = pytest.mark.unit

# Before the fixture that answers dialogs replaces it.
REAL_EXEC = QDialog.exec


@pytest.fixture
def progress(monkeypatch):
    """A visible progress window whose event loop is Qt's own."""
    monkeypatch.setattr(
        SyncProgressDialog, "exec", lambda self: REAL_EXEC(self), raising=False
    )
    dialog = SyncProgressDialog(200)
    dialog.show()
    yield dialog
    dialog.dismiss()


class TestProgress:
    def test_shows_what_happens(self, progress):
        progress.log("📥 <b>R&D</b>\nDownloading...")
        progress.set_value(50)

        assert progress.log_area.toPlainText() == "📥 <b>R&D</b>\nDownloading..."
        assert progress.bar.value() == 50
        assert progress.bar.maximum() == 200
        assert progress.windowModality() == Qt.WindowModality.ApplicationModal

    @pytest.mark.parametrize(
        "key", [Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space]
    )
    def test_typing_does_not_cancel(self, progress, key, wait_until):
        # Regression: Enter starts the sync, and held a moment too long it cancelled it.
        QApplication.setActiveWindow(progress)
        wait_until(lambda: QApplication.focusWidget() is not None)

        QTest.keyClick(QApplication.focusWidget(), key)

        assert not progress.was_cancelled

    @pytest.mark.parametrize(
        "action",
        [
            lambda dialog: dialog.button.click(),
            lambda dialog: QTest.keyClick(dialog, Qt.Key.Key_Escape),
            lambda dialog: dialog.close(),
        ],
        ids=["button", "escape", "window close button"],
    )
    def test_every_way_to_close_it_cancels_first(self, progress, action):
        assert not progress.was_cancelled

        action(progress)

        assert progress.was_cancelled
        assert progress.isVisible(), "The sync is still finishing what it is doing."
        assert not progress.button.isEnabled()
        action(progress)
        assert progress.isVisible()
        assert progress.log_area.toPlainText().count("Cancelling") == 1

    @pytest.mark.parametrize(
        "action",
        [
            lambda dialog: dialog.button.click(),
            lambda dialog: QTest.keyClick(dialog, Qt.Key.Key_Return),
            lambda dialog: QTest.keyClick(dialog, Qt.Key.Key_Escape),
            lambda dialog: dialog.close(),
        ],
        ids=["button", "enter", "escape", "window close button"],
    )
    @pytest.mark.parametrize("cancelled", [False, True])
    def test_waits_for_the_user_at_the_end(self, progress, action, cancelled):
        if cancelled:
            progress.reject()
        seen = []

        def close():
            seen.append((progress.title_label.text(), progress.button.text()))
            action(progress)

        QTimer.singleShot(20, close)
        progress.finish("✅ Done")

        assert seen == [("✅ Done", "Close")]
        assert not progress.isVisible()
        assert progress.was_cancelled == cancelled

    def test_dismiss_closes_at_once(self, progress):
        progress.dismiss()

        assert not progress.isVisible()
        assert not progress.was_cancelled


def report_of(*results, **options) -> SyncReport:
    report = SyncReport(total_decks=len(results), **options)
    for result in results:
        report.add_deck_result(result)
    return report


def deck_result(name="Biology", success=True, **options) -> DeckSyncResult:
    return DeckSyncResult(name, name.upper(), "https://x", success, **options)


class TestSummary:
    def labels(self, dialog):
        return [label.text() for label in dialog.findChildren(QLabel)]

    @pytest.mark.parametrize(
        "report, title",
        [
            (report_of(deck_result()), "✅ Synchronization Completed Successfully"),
            (report_of(), "✅ Synchronization Completed Successfully"),
            (report_of(deck_result(success=False)), "❌ Synchronization Failed"),
            (
                report_of(deck_result(success=False), deck_result("Physics")),
                "⚠️ Synchronization Completed with Issues",
            ),
            (
                report_of(deck_result(success=False, stats=SyncStats(created=1))),
                "⚠️ Synchronization Completed with Issues",
            ),
            (
                report_of(deck_result(success=False, stats=SyncStats(unchanged=1))),
                "⚠️ Synchronization Completed with Issues",
            ),
            (
                report_of(deck_result(stats=SyncStats(refused=1))),
                "⚠️ Synchronization Completed with Issues",
            ),
            (
                report_of(deck_result(), errors=["No backup"]),
                "⚠️ Synchronization Completed with Issues",
            ),
            (
                report_of(deck_result(), was_cancelled=True),
                "🛑 Synchronization Cancelled",
            ),
        ],
    )
    def test_banner(self, report, title):
        assert title in self.labels(SyncSummaryDialog(report))

    def test_totals(self):
        stats = SyncStats(created=3, updated=2, deleted=1, skipped=4)
        stats.add_error("bad row")
        report = report_of(
            deck_result(stats=stats),
            deck_result("Physics", success=False),
            errors=["No backup"],
        )

        labels = self.labels(SyncSummaryDialog(report))

        for value in ("➕  3", "✏️  2", "🗑️  1", "⏸️  4", "⚠️  2", "📚  1/2"):
            assert value in labels

    def test_notices(self):
        report = report_of(deck_result(), notices=["Removed <i>Bia</i>", "One way"])
        dialog = SyncSummaryDialog(report)

        assert "ℹ️ Removed <i>Bia</i>\nℹ️ One way" in self.labels(dialog)
        without = SyncSummaryDialog(report_of(deck_result()))
        assert not without.findChildren(QLabel, "notices")

    def test_the_three_views(self):
        stats = SyncStats(created=1)
        stats.creation_details.append(
            {"student": "Ana", "note_id": "1", "question": "What?"}
        )
        dialog = SyncSummaryDialog(report_of(deck_result(stats=stats)))

        shown = []
        for button in dialog.view_group.buttons():
            button.click()
            shown.append(dialog.details.toPlainText())

        assert "Created Notes (1)" in shown[0] and "Ana: 1" in shown[0]
        assert "Individual Deck Summary" in shown[1] and "1. Biology" in shown[1]
        assert "No errors found" in shown[2]

    def test_close_button(self):
        dialog = SyncSummaryDialog(report_of(deck_result()))
        dialog.show()

        close = next(b for b in dialog.findChildren(QPushButton) if "Close" in b.text())
        close.click()

        assert not dialog.isVisible()


class TestDataRemovalQuestion:
    def test_lists_the_students(self):
        message = generate_data_removal_message({"Bia": 1, "Ana": 12})

        assert message.index("• Ana (12 notes)") < message.index("• Bia (1 note)")

    def test_a_long_list_is_cut(self):
        counts = {f"Student {n:02}": 1 for n in range(20)}

        message = generate_data_removal_message(counts)

        assert "Student 14" in message and "Student 15" not in message
        assert "… and 5 more" in message

    @pytest.mark.parametrize("answer", [True, False])
    def test_the_answer(self, dialogs, answer):
        dialogs.answer(answer)

        assert confirm_data_removal({"Bia": 1}) is answer
        [box] = dialogs.shown
        assert isinstance(box, StyledMessageBox)
        assert "Confirm Permanent Data Removal" in dialogs.text
        assert "AnkiWeb" not in dialogs.text

    def test_it_can_affect_ankiweb(self, col, dialogs):
        col.db.execute("update col set scm = 0, ls = 1")

        confirm_data_removal({"Bia": 1})

        assert "with AnkiWeb first, then this computer" in dialogs.text
