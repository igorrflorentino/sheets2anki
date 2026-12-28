"""What the dialogs with settings do after saving them."""

from collections.abc import Callable
from collections.abc import Iterable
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


def describe_old_design(problems: Iterable[str]) -> str:
    """
    Tells the user which cards do not have the present settings.

    Args:
        problems: See ``update_existing_note_type_templates``.
    """
    return (
        "The cards of these note types still have the old settings. The next "
        "synchronization of your decks updates them:\n" + "\n".join(problems)
    )


def apply_to_cards(
    parent: Any, title: str, text: str, get_hint: Callable[[], str] | None = None
) -> None:
    """
    Brings the cards up to date with the settings, and shows a message.

    Args:
        title: Title of the message.
        text: What was saved.
        get_hint: Is called when the cards are up to date. Returns what else the user
            should know, or nothing.
    """
    updated, problems = update_existing_note_type_templates(
        mw.col, may_add_fields=False
    )
    if updated:
        mw.reset()  # the card on the screen may be one of them
    hint = get_hint() if get_hint else ""
    details = [hint] if hint else []
    if problems:
        details.append(describe_old_design(problems))
    StyledMessageBox.success(parent, title, text, "\n\n".join(details))
