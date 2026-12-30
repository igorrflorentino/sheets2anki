"""Helpers for tests that synchronize the tabs of a spreadsheet as a whole."""

from src.sync import syncDecks

_HEADERS = ("ID", "QUESTION", "ANSWER", "SYNC", "STUDENTS")


def rows(text, count=12):
    """Returns questions by ID, each with this text and its number."""
    return {number: f"{text} {number}" for number in range(1, count + 1)}


def publish(
    web, sheet_id, questions, students="Ana", title="Biology", gid=None, switched_off=()
):
    """
    Publishes the questions of some rows as a tab of a spreadsheet, and returns its link.
    Without ``gid``, it is the first tab, and the link that of the button "Share".

    Args:
        students: Those of all rows, or a dictionary with those of each one.
        switched_off: The IDs and questions of rows that are not marked for synchronization.
    """
    if isinstance(students, str):
        students = dict.fromkeys(questions, students)
    table = [[str(i), q, "a", "false", "Ana"] for i, q in dict(switched_off).items()]
    table += [[str(i), q, "a", "true", students[i]] for i, q in questions.items()]
    web.sheet(sheet_id, [_HEADERS, *table], title, gid)
    link = f"https://docs.google.com/spreadsheets/d/{sheet_id}/edit"
    return web.url(sheet_id) if gid is None else f"{link}?gid={gid}#gid={gid}"


def sync():
    """Synchronizes all connected spreadsheets, and returns what happened to the notes."""
    report = syncDecks()
    assert not report.errors
    names = ("created", "updated", "deleted", "unchanged")
    counts = {name: getattr(report.total_stats, name) for name in names}
    return {name: count for name, count in counts.items() if count}
