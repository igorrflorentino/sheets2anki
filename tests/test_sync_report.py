"""Statistics of a synchronization, and the HTML its summary shows."""

import pytest

from src import sync_report
from src.sync_report import generate_detailed_html_view
from src.sync_report import generate_errors_view
from src.sync_report import generate_simplified_view
from src.sync_report import report_css
from src.sync_stats import DeckSyncResult
from src.sync_stats import SyncReport
from src.sync_stats import SyncStats
from src.theme import get_colors

pytestmark = pytest.mark.unit


def report_of(*results: DeckSyncResult, **options) -> SyncReport:
    report = SyncReport(total_decks=len(results), **options)
    for result in results:
        report.add_deck_result(result)
    return report


def result(name: str, stats: SyncStats | None = None, **options) -> DeckSyncResult:
    options = {"success": True, **options}
    return DeckSyncResult(name, name, "url", stats=stats or SyncStats(), **options)


def detail(number: int = 1, **more) -> dict:
    return {"student": "Ana", "note_id": str(number), **more}


class TestStats:
    def test_merge(self):
        first = SyncStats(created=1, unchanged=2, error_details=["a"])
        first.set_remote_metrics(
            {"notes_per_student": {"Ana": 2, "[MISSING_STUDENT]": 1}}
        )
        second = SyncStats(created=3, deleted=1, warnings=["w"])
        second.set_remote_metrics({"notes_per_student": {"Ana": 1, "Bia": 5}})

        first.merge(second)

        assert (first.created, first.unchanged, first.deleted) == (4, 2, 1)
        assert (first.error_details, first.warnings) == (["a"], ["w"])
        assert first.remote_notes_per_student == {
            "Ana": 3,
            "Bia": 5,
            "[MISSING_STUDENT]": 1,
        }
        assert first.remote_unique_students_count == 2, "Ana is one person."

    def test_report(self):
        failed = SyncStats()
        failed.add_error("boom")
        report = report_of(result("A"), result("B", failed, success=False))

        assert report.successful_decks == 1
        assert report.error_count == 1
        assert not report.is_complete
        assert report_of(result("A")).is_complete
        assert not report_of(result("A"), errors=["No backup"]).is_complete
        assert report_of(result("A"), errors=["No backup"]).error_count == 1

    @pytest.mark.parametrize(
        ("others", "successful", "is_complete", "has_failed"),
        [
            ([], 0, False, False),
            ([result("B")], 1, False, False),
            ([result("B", success=False)], 0, False, False),
        ],
    )
    def test_a_deck_that_the_user_did_not_want_to_change(
        self, others, successful, is_complete, has_failed
    ):
        """This is neither a success nor a failure."""
        report = report_of(result("A", SyncStats(refused=1)), *others)

        assert report.successful_decks == successful
        assert (report.is_complete, report.has_failed) == (is_complete, has_failed)


class TestSummaryView:
    def test_metrics_of_the_spreadsheet(self):
        stats = SyncStats(created=2, skipped=1, unchanged=7)
        stats.set_remote_metrics(
            {
                "total_table_lines": 12,
                "valid_note_lines": 10,
                "invalid_note_lines": 2,
                "notes_per_student": {"Bia": 4, "Ana": 6},
            }
        )

        html = generate_simplified_view(report_of(result("Biology", stats)))

        assert "Total spreadsheet rows" in html and ">12<" in html
        assert '<span class="error">2</span>' in html
        assert '<span class="success-bold">2</span>' in html
        assert '<span class="muted">7</span>' in html
        # Nothing was updated, so that row stays in the background.
        assert '<tr class="metric-row zero-value"><td class="icon-col">✏️</td>' in html
        assert html.index("Ana: <b>6</b>") < html.index("Bia: <b>4</b>")

        stats.remote_notes_per_student = {}
        html = generate_simplified_view(report_of(result("Biology", stats)))
        assert "Notes per student" not in html

    def test_a_spreadsheet_that_was_never_read_has_no_metrics(self):
        stats = SyncStats()
        stats.add_error("offline")

        html = generate_simplified_view(report_of(result("Biology", stats)))

        assert "Metrics" not in html
        assert "<h3>⚠️ Errors (1)</h3><ul><li>offline</li></ul>" in html

    def test_errors_name_their_deck_if_there_are_several(self):
        stats = SyncStats(warnings=["old cloze"])
        stats.add_error("bad row")
        report = report_of(result("A"), result("B", stats), errors=["No backup"])

        html = generate_simplified_view(report)

        assert "<li>No backup</li><li>B: bad row</li>" in html
        assert "<li>B: old cloze</li>" in html

    def test_changed_notes(self):
        stats = SyncStats(
            created=1,
            updated=1,
            deleted=1,
            creation_details=[detail(1, question="What is <b>DNA</b>?")],
            update_details=[detail(2, changes=["ANSWER: 'a' → '<i>b</i>'"])],
            deletion_details=[detail(3)],
        )

        html = generate_simplified_view(report_of(result("Biology", stats)))

        assert "➕ Created Notes (1)" in html
        assert "What is &lt;b&gt;DNA&lt;/b&gt;?" in html
        assert (
            "<li>ANSWER: &#x27;a&#x27; → &#x27;&lt;i&gt;b&lt;/i&gt;&#x27;</li>" in html
        )
        assert "🗑️ Deleted Notes (1)" in html and "<b>Ana: 3</b>" in html

    @pytest.mark.parametrize(
        "stats, options, expected",
        [
            (SyncStats(unchanged=1), {}, "already up to date"),
            (SyncStats(), {}, "no notes to synchronize"),
            (SyncStats(), {"was_cancelled": True}, None),
            (SyncStats(created=1), {}, None),
            (SyncStats(refused=1), {}, None),
            (SyncStats(unchanged=1, refused=1), {}, None),
            (SyncStats(), {"errors": ["No backup"]}, None),
        ],
    )
    def test_when_nothing_changed(self, stats, options, expected):
        html = generate_simplified_view(report_of(result("Biology", stats), **options))

        assert ("No detailed note modifications" in html) == (expected is not None)
        assert not expected or expected in html

    def test_long_lists_are_cut(self, monkeypatch):
        monkeypatch.setattr(sync_report, "MAX_LISTED", 3)
        stats = SyncStats(created=5, creation_details=[detail(n) for n in range(5)])
        for number in range(4):
            stats.add_error(f"error {number}")

        html = generate_simplified_view(report_of(result("Biology", stats)))

        assert "Created Notes (5)" in html and "… and 2 more" in html
        assert "Ana: 2" in html and "Ana: 3" not in html
        assert "Errors (4)" in html and "<li>… and 1 more</li>" in html


class TestDetailedView:
    def test_one_block_for_each_deck(self):
        failed = SyncStats(warnings=["odd <row>"], refused=1)
        failed.add_error("line 1\nline 2")
        report = report_of(
            result("R&D", was_new_deck=True),
            result("B", failed, success=False, error_message="Finished with errors"),
            result("C", SyncStats(refused=1)),
        )

        first, second, third = generate_detailed_html_view(report).split("• • •")

        assert "✅ 1. R&amp;D" in first and "NEW" in first
        assert "❌ 2. B</h2>" in second and "NEW" not in second
        assert '<p class="error">❌ Finished with errors</p>' in second
        assert "<li>line 1<br>line 2</li>" in second
        assert "<li>odd &lt;row&gt;</li>" in second
        assert "⏸️ 3. C</h2>" in third


class TestErrorsView:
    def test_errors_and_warnings(self):
        stats = SyncStats(warnings=["w1"])
        stats.add_error("e1")
        report = report_of(result("A&B", stats), errors=["No backup"])

        html = generate_errors_view(report)

        assert "General Errors (1)" in html and "No backup" in html
        assert "Errors in A&amp;B (1)" in html and "e1" in html
        assert "Warnings in A&amp;B (1)" in html and "w1" in html

    def test_no_errors(self):
        assert "No errors found" in generate_errors_view(report_of(result("A")))


def test_every_class_has_a_style():
    css = report_css(get_colors())

    for name in ("deck-header", "success-bold", "error", "note-extract", "zero-value"):
        assert f".{name}" in css
    # The values come from an f-string, so a forgotten brace would show up here.
    assert "{colors" not in css and "{{" not in css
