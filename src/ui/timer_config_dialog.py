"""Settings of the study timer on the cards."""

from typing import Any

from ..compat import DialogAccepted
from ..compat import safe_exec_dialog
from ..config_manager import get_timer_position
from ..config_manager import set_timer_position
from .after_saving import apply_to_cards
from .option_dialog import Option
from .option_dialog import OptionDialog


class TimerConfigDialog(OptionDialog):
    """Lets the user choose where the timer is shown."""

    WINDOW_TITLE = "Configure Timer Position"
    HEADING = "Timer Position"
    SUBTITLE = "Choose where the review timer appears on your cards."
    OPTIONS = (
        Option(
            "top_middle",
            "Top Middle",
            "Timer appears fixed at the top center of the screen, always visible.",
            "Fixed",
        ),
        Option(
            "between_sections",
            "Between Sections",
            "Timer appears between CONTEXT and CARD sections, flows with content.",
            "Default",
            "accent_success",
        ),
        Option(
            "hidden",
            "Hidden",
            "Timer is completely disabled. No timer will be shown on cards.",
            "Disabled",
            "accent_warning",
        ),
    )

    def __init__(self, parent: Any = None) -> None:
        super().__init__(get_timer_position(), parent)

    def save(self, key: str) -> None:
        """Stores the position."""
        set_timer_position(key)

    def after_saving(self, option: Option) -> None:
        """Moves the timer on all cards."""
        apply_to_cards(
            self,
            "Timer Position Updated",
            f"Timer position changed to: {option.title}",
        )


def show_timer_config_dialog(parent: Any = None) -> bool:
    """Shows the dialog. Returns whether the user saved the settings."""
    return safe_exec_dialog(TimerConfigDialog(parent)) == DialogAccepted
