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
from .note_types import note_types_of_deck
from .note_types import note_types_of_other_decks
from .note_types import rename_deck_in_note_types
from .options_groups import rename_options_group
from .remote_deck import RemoteDeck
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


def current_name(col: Any, deck_info: dict[str, Any]) -> str:
    """Returns the name a local deck has in Anki, or the last one if it was deleted."""
    deck = anki_ops.own_deck(col, deck_info.get("local_deck_id"))
    return str(deck["name"] if deck else deck_info["local_deck_name"])


def own_area(col: Any, deck_key: str) -> list[int]:
    """
    Returns the local deck of a spreadsheet and its subdecks.

    Leaves out what the user placed below it: the decks of other spreadsheets, and Anki's
    Default deck.
    """
    remote_decks = get_remote_decks()
    own_id = int(remote_decks[deck_key].get("local_deck_id") or 0)
    area = anki_ops.deck_tree_ids(col, own_id)
    others = [
        anki_ops.deck_tree_ids(col, info.get("local_deck_id"))
        for key, info in remote_decks.items()
        if key != deck_key
    ]
    for other in (*others, anki_ops.default_deck_tree_ids(col)):
        if own_id not in other:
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


def _can_adopt(
    col: Any,
    deck: dict[str, Any],
    deck_key: str,
    remote_name: str,
    remote_deck: RemoteDeck | None = None,
) -> bool:
    """
    Checks whether an existing deck may become the local deck of a spreadsheet.

    That is the case if it is empty, or holds nothing but notes the add-on created for
    this spreadsheet. A deck with the user's own cards, or those of another spreadsheet,
    must never be taken over just because it has the same name.

    Args:
        remote_deck: The content of the spreadsheet. Without it, notes created for any
            spreadsheet of this name will do.
    """
    tree = anki_ops.deck_tree_ids(col, deck["id"])
    if not tree or deck["dyn"] or _claimed_deck_ids(deck_key) & set(tree):
        return False
    foreign = note_types_of_other_decks(deck_key)
    # They still have the old name if the spreadsheet was renamed while another profile was
    # open: all profiles share the settings of the add-on.
    registered = note_types_of_deck(deck_key) & anki_ops.add_on_note_type_ids(col)
    for note_type_id in anki_ops.note_type_ids_in_decks(col, tree):
        name = col.models.get(note_type_id)["name"]
        has_our_name = naming.parse_note_type_name(name, remote_name) is not None
        if note_type_id in foreign or not (note_type_id in registered or has_our_name):
            return False
    if remote_deck is None:
        return True
    notes = anki_ops.note_ids_in_decks(col, tree)
    return remote_deck.is_source_of(
        anki_ops.field_values(col, notes, cols.identifier, cols.question)
    )


def _choose_local_deck(
    col: Any, remote_name: str, deck_key: str, remote_deck: RemoteDeck | None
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
        if _can_adopt(col, existing, deck_key, remote_name, remote_deck):
            return existing["name"], existing
        number += 1
        name = f"{base}_{number}"
    return name, None


def create_local_deck(
    col: Any, remote_name: str, deck_key: str, remote_deck: RemoteDeck | None = None
) -> tuple[int, str]:
    """
    Creates the local deck for a spreadsheet, or adopts the one it had before.

    Args:
        remote_deck: See ``_can_adopt``.

    Returns:
        ``(deck_id, deck_name)``
    """
    name, existing = _choose_local_deck(col, remote_name, deck_key, remote_deck)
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


def preview_local_deck(
    col: Any, url: str, title: str, remote_deck: RemoteDeck | None = None
) -> tuple[str, bool]:
    """
    Tells which local deck ``connect_deck`` would use, without changing anything.

    Returns:
        ``(deck_name, already_exists)``
    """
    key = get_deck_id(url)
    if deck := _remembered_deck(col, key):
        return deck["name"], True
    remote_name = resolve_remote_name_conflict(url, title)
    name, existing = _choose_local_deck(col, remote_name, key, remote_deck)
    return name, existing is not None


def connect_deck(
    col: Any, url: str, title: str, remote_deck: RemoteDeck | None = None, **extra: Any
) -> dict[str, Any]:
    """
    Connects a spreadsheet and prepares its local deck.

    A spreadsheet that was connected before continues with the deck and note types it
    had, so its notes keep their review history.

    Args:
        title: Name for the remote deck, made unique if another deck has it.
        remote_deck: See ``_can_adopt``.
        extra: Further fields for ``create_deck_info``.

    Returns:
        The stored deck information.
    """
    key = get_deck_id(url)
    remote_name = resolve_remote_name_conflict(url, title)
    if deck := _remembered_deck(col, key):
        deck_id, deck_name = int(deck["id"]), deck["name"]
    else:
        deck_id, deck_name = create_local_deck(col, remote_name, key, remote_deck)

    # Even if the deck is gone, its note types may have notes in another one.
    before = get_disconnected_decks().get(key, {})
    old_name = before.get("remote_deck_name") or remote_name
    kept = {k: before[k] for k in ("note_types", "deletion_declined") if k in before}
    info = create_deck_info(url, deck_id, deck_name, old_name, **kept, **extra)
    add_remote_deck(url, info)
    if old_name != remote_name:
        _rename_remote_deck(col, url, remote_name)
    return get_remote_decks()[key]


def ensure_local_deck(
    col: Any, deck_key: str, remote_deck: RemoteDeck | None = None
) -> tuple[int, str, bool]:
    """
    Returns the local deck of a connected spreadsheet, recreating it if it was deleted.

    A deck the user renamed or moved is still the same deck: it is found by id.

    Args:
        remote_deck: See ``_can_adopt``.

    Returns:
        ``(deck_id, deck_name, was_recreated)``
    """
    info = get_remote_decks()[deck_key]
    deck = anki_ops.own_deck(col, info.get("local_deck_id"))
    if deck is not None:
        if deck["name"] != info.get("local_deck_name"):
            update_deck_info(deck_key, local_deck_name=deck["name"])
        return int(deck["id"]), deck["name"], False

    remote_name = info["remote_deck_name"]
    deck_id, name = create_local_deck(col, remote_name, deck_key, remote_deck)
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
    info = get_remote_decks()[get_deck_id(url)]
    old = info["remote_deck_name"]
    # "Title #conflict1" becomes "Title" once no other spreadsheet has that name.
    new = resolve_remote_name_conflict(url, title)
    if old in (title, new):
        return None
    if re.fullmatch(re.escape(title) + r" #conflict\d+", old) and _is_taken(
        col, info, naming.local_deck_name(new)
    ):
        # The deck of a spreadsheet that was disconnected still has the name.
        return None
    _rename_remote_deck(col, url, new)
    return old, new


def _is_taken(col: Any, info: dict[str, Any], deck_name: str) -> bool:
    """Checks whether a deck other than the local deck has this name."""
    deck = col.decks.by_name(deck_name)
    return deck is not None and int(deck["id"]) != int(info.get("local_deck_id") or 0)


def _rename_remote_deck(col: Any, url: str, new: str) -> None:
    key = get_deck_id(url)
    info = get_remote_decks()[key]
    old = info["remote_deck_name"]
    rename_deck_in_note_types(col, url, old, new)
    rename_options_group(col, old, new, is_shared=_is_name_of_another(key, old))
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
    if _is_taken(col, info, target):
        add_debug_msg(f"Keeping '{deck['name']}': '{target}' already exists")
        return
    col.decks.rename(deck, target)
    update_deck_info(key, local_deck_name=col.decks.name(deck["id"]))


def _is_name_of_another(deck_key: str, remote_name: str) -> bool:
    """Checks whether another spreadsheet, connected or not, has this remote name."""
    return any(
        info.get("remote_deck_name") == remote_name
        for decks in (get_remote_decks(), get_disconnected_decks())
        for key, info in decks.items()
        if key != deck_key
    )
