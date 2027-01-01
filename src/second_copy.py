"""A warning if two copies of the add-on are turned on.

Anki stores an add-on from AnkiWeb in another folder than one from a file, and takes them
for two different ones. If both are turned on, shortcuts that they have in common do
nothing, because Qt runs neither of two actions with the same one. And each copy has
settings of its own.

``manifest.json`` names the copy from AnkiWeb as a conflict, so Anki turns one of them off
when it installs the other. But not if the user turns it on again, or installs it again
while it is off: then Anki leaves both on, and says nothing.
"""

from .compat import AddonMeta
from .compat import gui_hooks
from .compat import mw
from .styled_messages import StyledMessageBox

# The folders of the copies: the code of the add-on on AnkiWeb, and the name of the package
_COPIES = {"271833721", "sheets2anki"}

# A property of the main window, so that only one of the copies tells the user
_WARNED = "sheets2anki_warned"


def watch_for_second_copy(addon: str) -> None:
    """
    Warns the user after a profile was opened, if there is a second copy.

    Args:
        addon: Name of this copy's folder.
    """
    # Anki may synchronize with AnkiWeb next. Its timer waits while it shows the progress.
    gui_hooks.profile_did_open.append(
        lambda: mw.progress.single_shot(0, lambda: _warn(addon))
    )


def _warn(addon: str) -> None:
    # Anki does not load a copy that only supports other versions of Anki either.
    copies = [
        copy
        for copy in mw.addonManager.all_addon_meta()
        if copy.dir_name in {addon, *_COPIES} and copy.enabled and copy.compatible()
    ]
    if len(copies) < 2 or mw.property(_WARNED):
        return
    mw.setProperty(_WARNED, True)
    StyledMessageBox.warning(
        mw,
        "Two Copies of Sheets2Anki",
        "Sheets2Anki is installed and turned on more than once. Shortcuts that the copies "
        "have in common do not work that way, and each copy has settings of its own:\n\n"
        + "\n".join(f"• {_describe(copy)}" for copy in copies)
        + "\n\nTurn off the one you do not need in Tools → Add-ons, and restart Anki. If "
        "both have the same name there, the button 'View Files' opens the folder of the "
        "selected one. Your cards stay as they are, and so do the settings of both copies.",
    )


def _describe(copy: AddonMeta) -> str:
    """Returns the name that Anki shows for a copy, and what helps to choose one."""
    origin = "from AnkiWeb" if copy.ankiweb_id() else "from a file"
    details = [origin, f"folder {copy.dir_name}"]
    if copy.human_version:
        details.append(f"version {copy.human_version}")
    decks = mw.addonManager.addonMeta(copy.dir_name).get("decks", {})
    details.append(f"connected decks: {len(decks)}")
    return f"{copy.human_name()} ({', '.join(details)})"
