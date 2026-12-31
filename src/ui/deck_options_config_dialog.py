"""Settings of the options groups (presets) that the add-on gives to its decks."""

from typing import Any

from .. import naming
from ..compat import DialogAccepted
from ..compat import mw
from ..compat import safe_exec_dialog
from ..config_manager import get_deck_options_mode
from ..config_manager import set_deck_options_mode
from ..deck_options import apply_automatic_deck_options_system
from ..styled_messages import StyledMessageBox
from .option_dialog import Option
from .option_dialog import OptionDialog


class DeckOptionsConfigDialog(OptionDialog):
    """Lets the user choose which decks share their options."""

    WINDOW_TITLE = "Configure Deck Options Management"
    HEADING = "Deck Options Management"
    SUBTITLE = "Choose how Sheets2Anki should manage study settings for your decks."
    OPTIONS = (
        Option(
            "shared",
            "Shared Options",
            "All remote decks use the same options group. Change it once, and the change "
            "applies to all of them.",
            "Recommended",
            "accent_success",
        ),
        Option(
            "individual",
            "Individual Options",
            "Each remote deck has its own options group. Useful when decks have specific "
            "study needs.",
            "Per Deck",
        ),
        Option(
            "manual",
            "Manual Configuration",
            "The add-on does not touch the options of any deck. You have full control.",
            "Advanced",
            "accent_warning",
        ),
    )

    def __init__(self, parent: Any = None) -> None:
        super().__init__(get_deck_options_mode(), parent)

    def save(self, key: str) -> None:
        """Stores the mode."""
        set_deck_options_mode(key)

    def after_saving(self, option: Option) -> None:
        """Gives all connected decks the options group of the mode."""
        result = apply_automatic_deck_options_system()
        mw.reset()  # the deck list shows what is due today, within the new limits
        title = "Configuration Applied"
        text = f"Mode changed to: {option.title}"
        if result["success"]:
            StyledMessageBox.success(self, title, text, _describe(result))
            return
        problems = "\n".join(result["errors"] or [result["message"]])
        StyledMessageBox.warning(
            self,
            title,
            f"{text}\n\nSome decks still have their old options.",
            f"{_describe(result)}\n\n{problems}",
        )


def _describe(result: dict[str, Any]) -> str:
    """Explains what ``apply_automatic_deck_options_system`` did."""
    if result["mode"] == "manual":
        return "The options of your decks stay as they are now, until you change them."
    individual = result["mode"] == "individual"
    lines = []
    if result["root_deck_updated"]:
        lines.append(f"Root deck: '{naming.ROOT_OPTIONS}'")
    if count := result["remote_decks_updated"]:
        group = "an options group each" if individual else f"'{naming.SHARED_OPTIONS}'"
        lines.append(f"{count} remote deck{'s' * (count > 1)}: {group}")
    if count := result["cleaned_groups"]:
        lines.append(f"{count} unused options group{'s' * (count > 1)} removed")
    if lines:
        return "\n".join(f"• {line}" for line in lines)
    if individual:
        return "Each new deck will have its own options group."
    return f"New decks will use the options group '{naming.SHARED_OPTIONS}'."


def show_deck_options_config_dialog(parent: Any = None) -> bool:
    """Shows the dialog. Returns whether the user saved the settings."""
    return safe_exec_dialog(DeckOptionsConfigDialog(parent)) == DialogAccepted
