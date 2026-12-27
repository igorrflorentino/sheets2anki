"""Local decks of connected spreadsheets: finding, creating and renaming them."""

import re
from typing import Any

from . import anki_ops
from . import naming
from . import templates_and_definitions as cols
from .config_manager import add_remote_deck
from .config_manager import create_deck_info
from .config_manager import ensure_deck_configurations_consistency
from .config_manager import get_deck_id
from .config_manager import get_disconnected_decks
from .config_manager import get_remote_decks
from .config_manager import update_deck_info
from .debug import add_debug_message
from .note_types import note_types_of_other_decks
from .note_types import rename_deck_in_note_types
from .sheet_url import get_spreadsheet_id_from_url


def add_debug_msg(message: str) -> None:
    """Local helper for debug messages."""
    add_debug_message(message, "DECKS")


# =============================================================================
# NAMES
# =============================================================================


def resolve_remote_name_conflict(url: str, remote_name: str) -> str:
    """
    Makes a remote name unique among the connected decks.

    Names that differ only in case would share one deck in Anki, so they conflict too.

    Returns:
        The name, with " #conflictN" appended if another deck already uses it.
    """
    name = (remote_name or "").strip() or "RemoteDeck"
    own_key = get_spreadsheet_id_from_url(url)
    taken = {
        (info.get("remote_deck_name") or "").casefold()
        for key, info in get_remote_decks().items()
        if key != own_key
    }
    candidate, number = name, 0
    while candidate.casefold() in taken:
        number += 1
        candidate = f"{name} #conflict{number}"
    return candidate


def _clean_deck_level(text: str) -> str:
    """Makes a cell usable as one level of a deck name."""
    cleaned = text.strip().replace("::", "_").replace(":", "_")
    cleaned = re.sub(r"[^\w\s\-_\[\]()]", "", cleaned)
    return re.sub(r"\s+", " ", cleaned).strip()


def get_subdeck_name(
    main_deck_name: str, fields: dict[str, Any], student: str | None = None
) -> str:
    """Returns ``{main}::[{student}::]{importance}::{topic}::{subtopic}::{concept}``."""
    levels = [main_deck_name]
    if student:
        levels.append(student.replace("::", "_"))
    for column, default in (
        (cols.hierarchy_1, cols.DEFAULT_IMPORTANCE),
        (cols.hierarchy_2, cols.DEFAULT_TOPIC),
        (cols.hierarchy_3, cols.DEFAULT_SUBTOPIC),
        (cols.hierarchy_4, cols.DEFAULT_CONCEPT),
    ):
        levels.append(_clean_deck_level(fields.get(column, "")) or default)
    return "::".join(levels)


# =============================================================================
# LOCAL DECKS
# =============================================================================


def own_area(col: Any, deck_key: str) -> list[int]:
    """
    Returns the local deck of a spreadsheet and its subdecks.

    Leaves out the decks of other spreadsheets that the user placed below it.
    """
    remote_decks = get_remote_decks()
    own_id = int(remote_decks[deck_key].get("local_deck_id") or 0)
    area = anki_ops.deck_tree_ids(col, own_id)
    for key, info in remote_decks.items():
        other = anki_ops.deck_tree_ids(col, info.get("local_deck_id"))
        if key != deck_key and own_id not in other:
            area = [did for did in area if did not in other]
    return area


def _claimed_deck_ids(deck_key: str) -> set[int]:
    """Returns the local decks of all other spreadsheets, connected or not."""
    return {
        int(info.get("local_deck_id") or 0)
        for decks in (get_remote_decks(), get_disconnected_decks())
        for key, info in decks.items()
        if key != deck_key
    }


def _can_adopt(col: Any, deck: dict[str, Any], deck_key: str, remote_name: str) -> bool:
    """
    Checks whether an existing deck may become the local deck of a spreadsheet.

    That is the case if it is empty, or holds nothing but notes the add-on created for a
    spreadsheet of this name. A deck with the user's own cards must never be taken over
    just because it has the same name.
    """
    tree = anki_ops.deck_tree_ids(col, deck["id"])
    if not tree or deck["dyn"] or _claimed_deck_ids(deck_key) & set(tree):
        return False
    foreign = note_types_of_other_decks(deck_key)
    for note_type_id in anki_ops.note_type_ids_in_decks(col, tree):
        name = col.models.get(note_type_id)["name"]
        ours = naming.parse_note_type_name(name, remote_name)
        if ours is None or note_type_id in foreign:
            return False
    return True


def _choose_local_deck(
    col: Any, remote_name: str, deck_key: str
) -> tuple[str, dict[str, Any] | None]:
    """
    Finds a name for the local deck of a spreadsheet.

    Returns:
        ``(name, deck)``, with the deck that is to be adopted, if there is one. If the
        name is taken by a deck that is not the add-on's, a number is appended.
    """
    base = naming.local_deck_name(remote_name)
    name, number = base, 1
    while (existing := col.decks.by_name(name)) is not None:
        if _can_adopt(col, existing, deck_key, remote_name):
            return existing["name"], existing
        number += 1
        name = f"{base}_{number}"
    return name, None


def create_local_deck(col: Any, remote_name: str, deck_key: str) -> tuple[int, str]:
    """
    Creates the local deck for a spreadsheet, or adopts the one it had before.

    Returns:
        ``(deck_id, deck_name)``
    """
    name, existing = _choose_local_deck(col, remote_name, deck_key)
    if existing:
        return int(existing["id"]), name
    deck_id = int(col.decks.id(name))
    return deck_id, col.decks.name(deck_id)


def _remembered_deck(col: Any, deck_key: str) -> dict[str, Any] | None:
    """Returns the local deck a spreadsheet had when it was disconnected."""
    before = get_disconnected_decks().get(deck_key, {})
    deck = anki_ops.own_deck(col, before.get("local_deck_id"))
    if deck is None or int(deck["id"]) in _claimed_deck_ids(deck_key):
        return None
    return deck


def preview_local_deck(col: Any, url: str, title: str) -> tuple[str, bool]:
    """
    Tells which local deck ``connect_deck`` would use, without changing anything.

    Returns:
        ``(deck_name, already_exists)``
    """
    key = get_deck_id(url)
    if deck := _remembered_deck(col, key):
        return deck["name"], True
    remote_name = resolve_remote_name_conflict(url, title)
    name, existing = _choose_local_deck(col, remote_name, key)
    return name, existing is not None


def connect_deck(col: Any, url: str, title: str, **extra: Any) -> dict[str, Any]:
    """
    Connects a spreadsheet and prepares its local deck.

    A spreadsheet that was connected before continues with the deck and note types it
    had, so its notes keep their review history.

    Args:
        title: Name for the remote deck, made unique if another deck has it.
        extra: Further fields for ``create_deck_info``.

    Returns:
        The stored deck information.
    """
    key = get_deck_id(url)
    deck = _remembered_deck(col, key)
    remote_name = resolve_remote_name_conflict(url, title)
    if deck is None:
        deck_id, deck_name = create_local_deck(col, remote_name, key)
        info = create_deck_info(url, deck_id, deck_name, remote_name, **extra)
        add_remote_deck(url, info)
        return info

    before = get_disconnected_decks()[key]
    old_name = before.get("remote_deck_name") or remote_name
    extra = {"note_types": before["note_types"], **extra}
    info = create_deck_info(url, int(deck["id"]), deck["name"], old_name, **extra)
    add_remote_deck(url, info)
    if old_name != remote_name:
        _rename_remote_deck(col, url, remote_name)
    return get_remote_decks()[key]


def ensure_local_deck(col: Any, deck_key: str) -> tuple[int, str, bool]:
    """
    Returns the local deck of a connected spreadsheet, recreating it if it was deleted.

    A deck the user renamed or moved is still the same deck: it is found by id.

    Returns:
        ``(deck_id, deck_name, was_recreated)``
    """
    info = get_remote_decks()[deck_key]
    deck = anki_ops.own_deck(col, info.get("local_deck_id"))
    if deck is not None:
        if deck["name"] != info.get("local_deck_name"):
            update_deck_info(deck_key, local_deck_name=deck["name"])
        return int(deck["id"]), deck["name"], False

    deck_id, name = create_local_deck(col, info["remote_deck_name"], deck_key)
    update_deck_info(deck_key, local_deck_id=deck_id, local_deck_name=name)
    add_debug_msg(f"Local deck recreated: '{name}' ({deck_id})")
    return deck_id, name, True


def relink_local_decks(col: Any, were_imported: bool = False) -> None:
    """
    Finds the local decks again after the settings were restored from a backup.

    A deck that is not found is recreated by the next sync.

    Args:
        were_imported: The decks come from the backup as well. They have the names they
            had then, but new ids.
    """
    for deck_key, info in get_remote_decks().items():
        by_id = anki_ops.own_deck(col, info.get("local_deck_id"))
        by_name = col.decks.by_name(info.get("local_deck_name") or "")
        if were_imported:
            deck = by_name or by_id
        elif by_id or not by_name:
            deck = by_id
        else:
            # Another collection may have a deck of the user's own under this name.
            remote_name = info.get("remote_deck_name") or ""
            is_ours = _can_adopt(col, by_name, deck_key, remote_name)
            deck = by_name if is_ours else None
        if deck:
            update_deck_info(
                deck_key, local_deck_id=int(deck["id"]), local_deck_name=deck["name"]
            )


def apply_remote_title(col: Any, url: str, title: str | None) -> tuple[str, str] | None:
    """
    Follows a renamed spreadsheet: renames note types, options group and local deck.

    Args:
        title: Current title, or None if it could not be read (nothing changes then).

    Returns:
        ``(old_name, new_name)`` if the deck was renamed.
    """
    if not title:
        return None
    old = get_remote_decks()[get_deck_id(url)]["remote_deck_name"]
    # A stored "Title #conflict1" already stands for this title.
    if re.fullmatch(re.escape(title) + r"( #conflict\d+)?", old):
        return None
    new = resolve_remote_name_conflict(url, title)
    _rename_remote_deck(col, url, new)
    return old, new


def _rename_remote_deck(col: Any, url: str, new: str) -> None:
    key = get_deck_id(url)
    info = get_remote_decks()[key]
    old = info["remote_deck_name"]
    rename_deck_in_note_types(col, url, old, new)
    _rename_options_group(col, old, new)
    update_deck_info(key, remote_deck_name=new)
    ensure_deck_configurations_consistency()
    _rename_local_deck(col, key, info, old, new)


def _rename_local_deck(
    col: Any, key: str, info: dict[str, Any], old: str, new: str
) -> None:
    """Renames the local deck, unless the user gave it a name of their own."""
    deck = anki_ops.own_deck(col, info.get("local_deck_id"))
    target = naming.local_deck_name(new)
    if deck is None or deck["name"] != naming.local_deck_name(old):
        return
    taken = col.decks.by_name(target)
    if taken is not None and int(taken["id"]) != int(deck["id"]):
        add_debug_msg(f"Keeping '{deck['name']}': '{target}' already exists")
        return
    col.decks.rename(deck, target)
    update_deck_info(key, local_deck_name=col.decks.name(deck["id"]))


def _rename_options_group(col: Any, old: str, new: str) -> None:
    """Renames the deck's own options group, keeping the user's changes to it."""
    old_name = naming.options_group_name("individual", old)
    new_name = naming.options_group_name("individual", new)
    groups = {group["name"]: group for group in col.decks.all_config()}
    # Only the group this add-on created for the deck. Whatever preset the user chose
    # for it keeps its name.
    if old_name in groups and new_name not in groups:
        group = groups[old_name]
        group["name"] = new_name
        col.decks.update_config(group)
