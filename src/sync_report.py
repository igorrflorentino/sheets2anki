"""HTML of the synchronization summary.

Pure functions that turn a ``SyncReport`` into the views of the summary dialog. Names,
questions and error messages come from spreadsheets, so all of them are escaped.
"""

import html
from collections.abc import Iterable
from typing import Any

from .sync_stats import DeckSyncResult
from .sync_stats import SyncReport
from .sync_stats import SyncStats

try:
    from .templates_and_definitions import DEFAULT_STUDENT
except ImportError:  # pragma: no cover - direct import
    from templates_and_definitions import DEFAULT_STUDENT

# A first sync can create thousands of notes, and Qt takes long to lay out big tables.
MAX_LISTED = 500


def _escape(text: Any) -> str:
    return html.escape(str(text)).replace("\n", "<br>")


def _header(title: str) -> str:
    return f'<div class="section-header"><h2>{title}</h2></div>'


def _more(count: int) -> str:
    """Says how many entries a list leaves out."""
    left_out = count - MAX_LISTED
    return f"… and {left_out} more" if left_out > 0 else ""


# =============================================================================
# BLOCKS
# =============================================================================


def _metric_rows(stats: SyncStats) -> Iterable[tuple[str, str, int, str]]:
    """Returns icon, label, value and style of each metric of a deck."""

    def highlight(value: int, style: str) -> str:
        return style if value else "muted"

    warnings = len(stats.warnings)
    return (
        ("📋", "Total spreadsheet rows", stats.remote_total_table_lines, ""),
        (
            "✅",
            "Rows with content (Valid ID)",
            stats.remote_valid_note_lines,
            "success",
        ),
        (
            "❌",
            "Rows skipped (Missing ID)",
            stats.remote_invalid_note_lines,
            highlight(stats.remote_invalid_note_lines, "error"),
        ),
        ("👻", "Empty rows (Ignored)", stats.remote_ignored_ghost_rows, "muted"),
        (
            "🔄",
            "Rows enabled for sync (SYNC=TRUE)",
            stats.remote_sync_marked_lines,
            "info",
        ),
        ("⏸️", "Rows disabled for sync (SYNC=FALSE)", stats.skipped, "muted"),
        ("⏭️", "Notes matched (Unchanged)", stats.unchanged, "muted"),
        (
            "➕",
            "Created notes",
            stats.created,
            highlight(stats.created, "success-bold"),
        ),
        (
            "✏️",
            "Updated notes",
            stats.updated,
            highlight(stats.updated, "warning-bold"),
        ),
        ("🗑️", "Deleted notes", stats.deleted, highlight(stats.deleted, "error-bold")),
        (
            "⬜",
            "Blank notes (Suspended, no question yet)",
            stats.blank_notes,
            highlight(stats.blank_notes, "warning-bold"),
        ),
        ("⚠️", "Warnings", warnings, highlight(warnings, "warning-bold")),
        ("❌", "Errors", stats.errors, highlight(stats.errors, "error-bold")),
    )


def _metrics_table(stats: SyncStats) -> str:
    rows = []
    for icon, label, value, style in _metric_rows(stats):
        row_class = "metric-row zero-value" if not value and style else "metric-row"
        rows.append(
            f'<tr class="{row_class}"><td class="icon-col">{icon}</td>'
            f'<td class="label-col">{label}</td><td class="value-col">'
            f'<span class="{style}">{value}</span></td></tr>'
        )
    rows.append('<tr><td colspan="3"><hr></td></tr>')
    for icon, label, value in (
        ("🚀", "Total notes to process", stats.remote_total_potential_anki_notes),
        ("🎓", "Notes assigned to students", stats.remote_potential_student_notes),
        (
            "❓",
            f"Notes unassigned (Default to {DEFAULT_STUDENT})",
            stats.remote_potential_missing_students_notes,
        ),
        ("👥", "Total unique students found", stats.remote_unique_students_count),
    ):
        rows.append(
            f'<tr class="metric-row"><td class="icon-col">{icon}</td>'
            f'<td class="label-col">{label}</td><td class="value-col">{value}</td></tr>'
        )
    return f'<table class="metrics-table">{"".join(rows)}</table>'


def _students(stats: SyncStats) -> str:
    if not stats.remote_notes_per_student:
        return ""
    tags = "&nbsp;&nbsp; ".join(
        f'<span class="student-tag">{_escape(student)}: <b>{count}</b></span>'
        for student, count in sorted(stats.remote_notes_per_student.items())
    )
    return f"<h4>👥 Notes per student:</h4><p>{tags}</p>"


def _metrics(stats: SyncStats) -> str:
    """Returns the metrics, or nothing if the spreadsheet was never read."""
    if not stats.remote_total_table_lines:
        return ""
    return _metrics_table(stats) + _students(stats)


def _messages(title: str, messages: list[str]) -> str:
    """Returns a list of errors or warnings."""
    if not messages:
        return ""
    shown = [_escape(message) for message in messages[:MAX_LISTED]]
    more = _more(len(messages))
    items = "".join(f"<li>{item}</li>" for item in [*shown, *([more] if more else [])])
    return f"<h3>{title} ({len(messages)})</h3><ul>{items}</ul>"


def _note(number: int, detail: dict[str, Any]) -> str:
    """Returns the table row of one created, updated or deleted note."""
    parts = [f"<b>{_escape(detail['student'])}: {_escape(detail['note_id'])}</b>"]
    if detail.get("question"):
        parts.append(
            f'<br><span class="note-extract">{_escape(detail["question"])}</span>'
        )
    if detail.get("changes"):
        changes = "".join(f"<li>{_escape(change)}</li>" for change in detail["changes"])
        parts.append(f'<ul class="changes-list">{changes}</ul>')
    return (
        f'<tr><td class="index-col">{number}.</td>'
        f'<td class="note-col">{"".join(parts)}</td></tr>'
    )


def _notes(title: str, details: list[dict[str, Any]]) -> str:
    if not details:
        return ""
    rows = [_note(number, d) for number, d in enumerate(details[:MAX_LISTED], 1)]
    more = _more(len(details))
    return (
        f"<h3>{title} ({len(details)})</h3>"
        f'<table class="changes-table">{"".join(rows)}</table>'
        + (f"<p>{more}</p>" if more else "")
    )


def _changed_notes(stats: SyncStats) -> str:
    return (
        _notes("➕ Created Notes", stats.creation_details)
        + _notes("✏️ Updated Notes", stats.update_details)
        + _notes("🗑️ Deleted Notes", stats.deletion_details)
    )


def _of_all_decks(report: SyncReport, name: str) -> list[str]:
    """Collects the messages of all decks, saying which deck each belongs to."""
    several = report.total_decks > 1
    return [
        f"{result.deck_name}: {message}" if several else message
        for result in report.deck_results
        for message in getattr(result.stats, name)
    ]


# =============================================================================
# VIEWS
# =============================================================================


def generate_simplified_view(report: SyncReport) -> str:
    """Returns the "Summary" view: the totals of all decks together."""
    stats = report.total_stats
    metrics = _metrics(stats)
    parts = [
        _header("📊 Detailed Remote Deck Metrics") + metrics if metrics else "",
        _messages(
            "⚠️ Errors", [*report.errors, *_of_all_decks(report, "error_details")]
        ),
        _messages("⚠️ Warnings", _of_all_decks(report, "warnings")),
        _changed_notes(stats),
    ]
    is_explained = report.error_count or report.was_cancelled or stats.refused
    if not (stats.has_changes() or is_explained):
        reason = (
            "All notes were already up to date."
            if stats.unchanged
            else "There were no notes to synchronize."
        )
        parts.append(
            '<div class="info"><h3>ℹ️ No detailed note modifications</h3>'
            f"<p>{reason}</p></div>"
        )
    return "".join(parts)


def _deck_block(number: int, result: DeckSyncResult) -> str:
    new = ' <span class="success-bold">NEW</span>' if result.was_new_deck else ""
    icon = "⏸️" if result.stats.refused else "✅"
    if not result.success:
        icon = "❌"
    problem = ""
    if result.error_message:
        problem = f'<p class="error">❌ {_escape(result.error_message)}</p>'
    return (
        f'<h2 class="deck-header">{icon} {number}. {_escape(result.deck_name)}{new}</h2>'
        + problem
        + _metrics(result.stats)
        + _messages("⚠️ Errors", result.stats.error_details)
        + _messages("⚠️ Warnings", result.stats.warnings)
        + _changed_notes(result.stats)
    )


def generate_detailed_html_view(report: SyncReport) -> str:
    """Returns the "Full Details" view: everything about each deck."""
    blocks = [_deck_block(n, result) for n, result in enumerate(report.deck_results, 1)]
    separator = '<p class="deck-separator">• • •</p>'
    return _header("📊 Individual Deck Summary") + separator.join(blocks)


def generate_errors_view(report: SyncReport) -> str:
    """Returns the "Errors Only" view, which includes warnings."""
    parts = [_messages("⚠️ General Errors", report.errors)]
    for result in report.deck_results:
        name = _escape(result.deck_name)
        parts.append(_messages(f"⚠️ Errors in {name}", result.stats.error_details))
        parts.append(_messages(f"⚠️ Warnings in {name}", result.stats.warnings))
    return "".join(parts) or '<div class="info"><h3>✅ No errors found!</h3></div>'


def report_css(colors: dict[str, str]) -> str:
    """Returns the style sheet of the views, limited to what Qt's rich text supports."""
    muted = f"color: {colors['text_secondary']};"

    def badge(background: str, color: str) -> str:
        return f"background-color: {background}; color: {color}; font-weight: bold;"

    return f"""
        h2 {{ color: {colors['text']}; font-size: large; margin-top: 16px; }}
        h3 {{ {muted} font-size: medium; margin-top: 15px; margin-bottom: 8px; }}
        h4 {{ color: {colors['text']}; margin-top: 10px; margin-bottom: 5px; }}
        td {{ padding: 5px 8px; }}
        .deck-header {{ background-color: {colors['background_secondary']}; }}
        .deck-separator {{ {muted} text-align: center; }}
        .value-col {{ text-align: right; font-weight: bold; }}
        .zero-value, .muted, .index-col, .info {{ {muted} }}
        .success {{ color: {colors['accent_success']}; }}
        .error {{ color: {colors['accent_danger']}; }}
        .success-bold {{ {badge(colors['accent_success'], 'white')} }}
        .warning-bold {{ {badge(colors['accent_warning'], 'black')} }}
        .error-bold {{ {badge(colors['accent_danger'], 'white')} }}
        .note-extract {{ {muted} font-style: italic; }}
        .changes-list {{ {muted} }}
    """
