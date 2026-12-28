"""The options groups (presets) that Sheets2Anki creates in Anki.

Each has a purpose: a single spreadsheet, or what its name in ``naming`` says. The user may
rename it in Anki, so its id is remembered under the purpose.
"""

import re
from typing import Any

from . import naming
from .config_manager import get_deck_options_mode
from .config_manager import get_options_groups
from .config_manager import save_options_groups


def _remembered(col: Any, purpose: str) -> dict[str, Any] | None:
    """Returns the options group for a purpose, whatever it is called in Anki."""
    groups = {int(group["id"]): group for group in col.decks.all_config()}
    ids = get_options_groups().get(purpose, [])
    return next((groups[i] for i in reversed(ids) if i in groups), None)


def _with_name(col: Any, name: str) -> dict[str, Any] | None:
    """
    Returns the options group with a name, unless it is remembered for another purpose.

    Older versions did not store the ids.
    """
    known = {group_id for ids in get_options_groups().values() for group_id in ids}
    for group in col.decks.all_config():
        if group["name"] == name and int(group["id"]) not in known:
            return dict(group)
    return None


def _free_name(col: Any, name: str) -> str:
    """Returns a name for a new options group, with a number if another one has it."""
    taken = {group["name"] for group in col.decks.all_config()}
    candidate, number = name, 1
    while candidate in taken:
        number += 1
        candidate = f"{name}_{number}"
    return candidate


def _remember(purpose: str, group: dict[str, Any]) -> None:
    known = get_options_groups()
    group_id = int(group["id"])
    others = [i for i in known.get(purpose, []) if i != group_id]
    changed = {**known, purpose: [*others, group_id]}
    if changed != known:
        save_options_groups(changed)


def get_or_create_options_group(
    col: Any, purpose: str, name: str, limits: dict[str, int], current: dict[str, Any]
) -> int:
    """
    Returns the id of an options group, creating it if necessary.

    Args:
        purpose: The id of a spreadsheet, or the name if it is not for a single one.
        limits: How many new cards and reviews a new group allows on a day.
        current: The options group the deck has now.
    """
    group = _remembered(col, purpose) or _with_name(col, name)
    if group is None:
        # Older versions gave one group to all spreadsheets with the same title. Now each
        # gets its own, and nothing changes for the user.
        is_shared = current["name"] == name
        group = col.decks.add_config(
            _free_name(col, name), clone_from=current if is_shared else None
        )
        if not is_shared:
            group["new"]["perDay"] = limits["new"]
            group["new"]["delays"] = [1, 10]
            group["rev"]["perDay"] = limits["rev"]
            group["lapse"].update({"delays": [10], "minInt": 1, "mult": 0.0})
            col.decks.update_config(group)
    _remember(purpose, group)
    return int(group["id"])


def rename_options_group(
    col: Any,
    deck_key: str,
    current: dict[str, Any],
    old: str,
    new: str,
    is_shared: bool,
) -> None:
    """
    Renames the options group of a spreadsheet after its title changed. In manual mode, it
    belongs to the user.

    Args:
        current: The options group the local deck has now.
        is_shared: Another spreadsheet has the old title, too. If they have one group
            between them, that one keeps it, and this one gets a copy.
    """
    if get_deck_options_mode() == "manual":
        return
    old_name = f"{naming.PREFIX}{old}"
    new_name = _free_name(col, f"{naming.PREFIX}{new}")
    group = _remembered(col, deck_key)
    if group is None:
        if current["name"] != old_name:
            return
        group = current
        if is_shared:
            group = col.decks.add_config(new_name, clone_from=current)
    # A name the user gave it stays.
    if re.fullmatch(re.escape(old_name) + r"(_\d+)?", group["name"]):
        group["name"] = new_name
        col.decks.update_config(group)
    _remember(deck_key, group)
