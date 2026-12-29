"""Deck options groups (presets) that Sheets2Anki applies to its decks.

In "shared" mode all decks use one group, in "individual" mode each deck has its own, and
in "manual" mode the add-on never touches the options of any deck. Settings are only
written when a group is created: afterwards they belong to the user.
"""

from typing import Any

from . import anki_ops
from . import naming
from .config_manager import get_deck_options_mode
from .config_manager import get_known_decks
from .config_manager import get_options_groups
from .config_manager import get_remote_decks
from .debug import add_debug_message
from .decks import local_deck
from .decks import own_area
from .options_groups import get_or_create_options_group

try:
    from . import compat
except ImportError:  # pragma: no cover - direct import
    import compat

_DEFAULT_LIMITS = {"new": 20, "rev": 200}
_ROOT_LIMITS = {"new": 30, "rev": 150}


def _col() -> Any | None:
    return compat.mw.col if compat.mw else None


def _use_options_group(col: Any, deck_id: int, group_id: int) -> None:
    deck = anki_ops.get_deck(col, deck_id)
    if deck and not deck.get("dyn") and deck.get("conf") != group_id:
        deck["conf"] = group_id
        col.decks.update_dict(deck)


def apply_options_to_deck(deck_key: str) -> bool:
    """
    Applies the options group of the current mode to a connected deck and its subdecks.

    Args:
        deck_key: Spreadsheet id of the deck.

    Returns:
        False in manual mode, or if the local deck does not exist.
    """
    col = _col()
    deck_info = get_remote_decks().get(deck_key)
    if not col or not deck_info:
        return False
    mode = get_deck_options_mode()
    name = naming.options_group_name(mode, deck_info.get("remote_deck_name"))
    area = own_area(col, deck_key)
    if not name or not area:
        return False
    purpose = deck_key if mode == "individual" else name
    current = col.decks.config_dict_for_deck_id(area[0])
    group_id = get_or_create_options_group(col, purpose, name, _DEFAULT_LIMITS, current)
    for deck_id in area:
        _use_options_group(col, deck_id, group_id)
    return True


def _apply_root_options(col: Any) -> bool:
    """
    Gives the root deck its own limits, which cap all decks below it.

    Returns:
        False if there is no such deck, for example because the user renamed it.
    """
    root_id = col.decks.id_for_name(naming.ROOT_DECK)
    if root_id is None:
        return False
    name = naming.ROOT_OPTIONS
    current = col.decks.config_dict_for_deck_id(root_id)
    group_id = get_or_create_options_group(col, name, name, _ROOT_LIMITS, current)
    _use_options_group(col, root_id, group_id)
    return True


def _created_groups(col: Any) -> list[dict[str, Any]]:
    """
    Returns the options groups the add-on created, without those the user gave a name of
    their own.
    """
    ids = {group_id for ids in get_options_groups().values() for group_id in ids}
    # Older versions did not store the ids.
    names = {naming.SHARED_OPTIONS, naming.ROOT_OPTIONS}
    names.update(
        f"{naming.PREFIX}{deck_info['remote_deck_name']}"
        for deck_info in get_known_decks().values()
    )
    return [
        group
        for group in col.decks.all_config()
        if group["name"] in names
        or (int(group["id"]) in ids and group["name"].startswith(naming.PREFIX))
    ]


def cleanup_orphaned_deck_option_groups() -> int:
    """
    Removes options groups created by the add-on that no deck uses any more.

    Removing one makes the next AnkiWeb sync a one-way sync, which is too high a price
    for tidiness. So this only happens when such a sync is due anyway. It does not happen
    either while the local deck of a spreadsheet is missing: the next synchronization
    creates it again, and it then gets its options group back.

    Returns:
        Number of groups removed.
    """
    col = _col()
    if not col or not col.schema_changed():
        return 0
    if not all(local_deck(col, info) for info in get_remote_decks().values()):
        return 0
    in_use = {int(deck["conf"]) for deck in col.decks.all() if deck.get("conf")}
    orphans = [g for g in _created_groups(col) if int(g["id"]) not in in_use]
    for group in orphans:
        col.decks.remove_config(group["id"])
        add_debug_message(f"Options group removed: {group['name']}", "DECK_OPTIONS")
    return len(orphans)


def apply_automatic_deck_options_system() -> dict[str, Any]:
    """
    Applies the options groups to all connected decks and removes the unused ones.

    Returns:
        ``success``, ``mode``, ``root_deck_updated``, ``remote_decks_updated``,
        ``cleaned_groups``, ``errors`` and a readable ``message``.
    """
    col = _col()
    mode = get_deck_options_mode()
    result: dict[str, Any] = {
        "success": True,
        "mode": mode,
        "root_deck_updated": False,
        "remote_decks_updated": 0,
        "cleaned_groups": 0,
        "errors": [],
    }
    if not col:
        return {**result, "success": False, "message": "Anki not available"}
    if mode == "manual":
        return {**result, "message": "Manual mode: deck options were not changed"}

    remote_decks = get_remote_decks()
    if remote_decks:
        result["root_deck_updated"] = _apply_root_options(col)
    for deck_key, deck_info in remote_decks.items():
        name = deck_info.get("remote_deck_name")
        try:
            if apply_options_to_deck(deck_key):
                result["remote_decks_updated"] += 1
        except Exception as e:
            add_debug_message(
                f"Error applying options to '{name}': {e}", "DECK_OPTIONS"
            )
            result["errors"].append(f"{name}: {e}")
    result["cleaned_groups"] = cleanup_orphaned_deck_option_groups()

    result["success"] = not result["errors"]
    result["message"] = (
        f"Options applied to {result['remote_decks_updated']} deck(s), "
        f"{result['cleaned_groups']} unused group(s) removed"
    )
    if result["errors"]:
        result["message"] += f", {len(result['errors'])} error(s)"
    return result
