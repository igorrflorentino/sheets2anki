"""Asks before the data of disabled students is deleted."""

from ..ankiweb_sync import one_way_sync_warning
from ..styled_messages import StyledMessageBox

_MAX_LISTED = 15


def generate_data_removal_message(notes_per_student: dict[str, int]) -> str:
    """Describes what will be deleted, given the number of notes of each student."""
    lines = [
        f"• {student} ({count} note{'' if count == 1 else 's'})"
        for student, count in sorted(notes_per_student.items())
    ]
    if len(lines) > _MAX_LISTED:
        more = len(lines) - _MAX_LISTED
        lines = [*lines[:_MAX_LISTED], f"… and {more} more"]
    listed = "\n".join(lines)
    return (
        f"These students were removed from the sync list:\n\n"
        f"{listed}\n\n"
        f"🗑️ DATA THAT WILL BE PERMANENTLY DELETED:\n"
        f"• All their notes and cards, with the review history\n"
        f"• Their decks and note types\n\n"
        f"❌ THIS ACTION IS IRREVERSIBLE!\n\n"
        f"To keep the data, cancel, then enable the students again or turn off the "
        f"automatic removal in 'Configure Students Globally'."
    )


def confirm_data_removal(notes_per_student: dict[str, int], parent=None) -> bool:
    """
    Asks whether to delete the data of disabled students.

    Returns:
        True to delete it and go on, False to cancel the sync.
    """
    return StyledMessageBox.question(
        parent,
        "Confirm Permanent Data Removal",
        generate_data_removal_message(notes_per_student),
        detailed_text=one_way_sync_warning(),
        yes_text="DELETE DATA",
        no_text="CANCEL SYNC",
        destructive=True,
    )
