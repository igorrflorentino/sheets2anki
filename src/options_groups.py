"""The options groups (presets) that Sheets2Anki creates in Anki.

The add-on gives each of them a name that says what it is for (see
``naming.options_group_name``). The user may rename it in Anki, so its id is remembered
under the name it had.
"""

from typing import Any

from . import naming
from .config_manager import get_options_groups
from .config_manager import save_options_groups


def _find(col: Any, name: str) -> dict[str, Any] | None:
    """Returns the options group with this purpose, whatever it is called in Anki."""
    groups = {int(group["id"]): group for group in col.decks.all_config()}
    remembered = groups.get(get_options_groups().get(name, 0))
    return remembered or next((g for g in groups.values() if g["name"] == name), None)


def _remember(name: str, group: dict[str, Any], instead_of: str | None = None) -> None:
    known = get_options_groups()
    changed = {key: value for key, value in known.items() if key != instead_of}
    changed[name] = int(group["id"])
    if changed != known:
        save_options_groups(changed)


def get_or_create_options_group(col: Any, name: str, limits: dict[str, int]) -> int:
    """Returns the id of an options group, creating it if necessary."""
    group = _find(col, name)
    if group is None:
        group = col.decks.add_config(name)
        group["new"]["perDay"] = limits["new"]
        group["new"]["delays"] = [1, 10]
        group["rev"]["perDay"] = limits["rev"]
        group["lapse"].update({"delays": [10], "minInt": 1, "mult": 0.0})
        col.decks.update_config(group)
    _remember(name, group)
    return int(group["id"])


def rename_options_group(col: Any, old: str, new: str, is_shared: bool) -> None:
    """
    Gives a deck its own options group under its new remote name, with all settings.

    Args:
        is_shared: Another deck with the old name uses the group as well, and keeps it.
    """
    old_name = f"{naming.PREFIX}{old}"
    new_name = f"{naming.PREFIX}{new}"
    group = _find(col, old_name)
    if group is None or _find(col, new_name):
        return
    if is_shared:
        _remember(new_name, col.decks.add_config(new_name, clone_from=group))
        return
    # A name the user gave it stays.
    if group["name"] == old_name:
        group["name"] = new_name
        col.decks.update_config(group)
    _remember(new_name, group, instead_of=old_name)
