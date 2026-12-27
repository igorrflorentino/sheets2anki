"""What the dialogs with settings do after saving them."""

from typing import Any

from ..compat import mw
from ..note_types import update_existing_note_type_templates
from ..styled_messages import StyledMessageBox


def show_settings_not_saved(parent: Any) -> None:
    """Tells the user that ``meta.json`` could not be written."""
    StyledMessageBox.critical(
        parent,
        "Settings Not Saved",
        "The settings could not be written to the add-on's folder. Check that the disk "
        "is not full and that the folder is writable.",
    )


def apply_to_cards(parent: Any, title: str, text: str, hint: str = "") -> None:
    """
    Brings the cards up to date with the settings, and shows a message.

    Args:
        title: Title of the message.
        text: What was saved.
        hint: What else the user should know.
    """
    updated, problems = update_existing_note_type_templates(
        mw.col, may_add_fields=False
    )
    if updated:
        mw.reset()  # the card on the screen may be one of them
    details = [hint] if hint else []
    if problems:
        details.append(
            "The cards of these note types still have the old settings. The next "
            "synchronization of your decks updates them:\n" + "\n".join(problems)
        )
    StyledMessageBox.success(parent, title, text, "\n\n".join(details))
