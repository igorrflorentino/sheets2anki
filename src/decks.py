"""Local decks of connected spreadsheets: finding, creating and renaming them."""

import re
from collections.abc import Mapping
from types import MappingProxyType
from typing import Any

from . import anki_ops
from . import naming
from . import templates_and_definitions as cols
from .config_manager import add_remote_deck
from .config_manager import create_deck_info
from .config_manager import ensure_deck_configurations_consistency
from .config_manager import get_deck_id
from .config_manager import get_disconnected_decks
from .config_manager import get_known_decks
from .config_manager import get_remote_decks
from .config_manager import link_local_deck
from .config_manager import update_deck_info
from .debug import add_debug_message
from .note_types import note_types_of_deck
from .note_types import note_types_of_other_decks
from .note_types import rename_deck_in_note_types
from .options_groups import rename_options_group
from .remote_deck import RemoteDeck
from .sheet_url import extract_gid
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


def local_deck(col: Any, deck_info: dict[str, Any]) -> dict[str, Any] | None:
    """
    Returns the local deck of a spreadsheet, or None if there is none in this collection.

    The last synchronization may have been in another profile of Anki, where it is another
    deck (see ``set_local_deck``).
    """
    ids = (deck_info["local_deck_id"], *reversed(deck_info["other_deck_ids"]))
    found = (anki_ops.own_deck(col, deck_id) for deck_id in ids)
    return next((deck for deck in found if deck), None)


def local_deck_ids(col: Any) -> dict[str, int]:
    """
    Returns the local decks that exist in this collection, by spreadsheet id. Those of
    spreadsheets that were disconnected are included.
    """
    found = {key: local_deck(col, info) for key, info in get_known_decks().items()}
    return {key: int(deck["id"]) for key, deck in found.items() if deck}


def current_name(col: Any, deck_info: dict[str, Any]) -> str:
    """Returns the name a local deck has in Anki, or the last one if it was deleted."""
    deck = local_deck(col, deck_info)
    return str(deck["name"] if deck else deck_info["local_deck_name"])


def own_area(col: Any, deck_key: str) -> list[int]:
    """
    Returns the local deck of a spreadsheet and its subdecks.

    Leaves out what the user placed below it: the decks of other spreadsheets, connected
    or not, and Anki's Default deck.
    """
    decks = local_deck_ids(col)
    own_id = decks.get(deck_key)
    area = anki_ops.deck_tree_ids(col, own_id)
    others = set(decks.values()).intersection(area) - {own_id}
    foreign = {did for other in others for did in anki_ops.deck_tree_ids(col, other)}
    if anki_ops.DEFAULT_DECK_ID in area:
        foreign.update(anki_ops.default_deck_tree_ids(col))
    return [did for did in area if did not in foreign]


def _claimed_deck_ids(col: Any, deck_key: str) -> set[int]:
    """Returns the local decks of all other spreadsheets, connected or not."""
    return {did for key, did in local_deck_ids(col).items() if key != deck_key}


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
    if not tree or deck["dyn"] or _claimed_deck_ids(col, deck_key) & set(tree):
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


def _connected_before(
    col: Any, url: str, remote_deck: RemoteDeck | None
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """
    Finds out how a spreadsheet that was disconnected goes on.

    If the link is one of another tab now, that tab only gets the notes of the last one if
    they come from it. The tabs may have rows with the same ids and different questions.

    Returns:
        What is remembered of it, or nothing if it starts from zero, and its local deck.
    """
    key = get_deck_id(url)
    before = get_disconnected_decks().get(key, {})
    is_same_tab = before.get("sheet_gid") == extract_gid(url)
    if not (before and (is_same_tab or _has_notes_of(col, key, remote_deck))):
        return {}, None
    deck = local_deck(col, before)
    if deck and int(deck["id"]) in _claimed_deck_ids(col, key):
        deck = None
    return before, deck


def _has_notes_of(col: Any, deck_key: str, remote_deck: RemoteDeck | None) -> bool:
    """Checks whether the notes made for a spreadsheet come from this content."""
    note_types = note_types_of_deck(deck_key) & anki_ops.add_on_note_type_ids(col)
    notes = anki_ops.note_ids_of_types(col, note_types)
    return remote_deck is None or remote_deck.is_source_of(
        anki_ops.field_values(col, notes, cols.identifier, cols.question)
    )


def preview_local_deck(
    col: Any, url: str, title: str, remote_deck: RemoteDeck | None = None
) -> tuple[str, bool]:
    """
    Tells which local deck ``connect_deck`` would use, without changing anything.

    Returns:
        ``(deck_name, already_exists)``
    """
    _, deck = _connected_before(col, url, remote_deck)
    if deck:
        return deck["name"], True
    remote_name = resolve_remote_name_conflict(url, title)
    name, existing = _choose_local_deck(col, remote_name, get_deck_id(url), remote_deck)
    return name, existing is not None


def connect_deck(
    col: Any, url: str, title: str, remote_deck: RemoteDeck | None = None, **extra: Any
) -> dict[str, Any]:
    """
    Connects a spreadsheet, with the tab the link names, and prepares its local deck.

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
    # Even if the deck is gone, its note types may have notes in another one.
    before, deck = _connected_before(col, url, remote_deck)
    if deck:
        deck_id, deck_name = int(deck["id"]), deck["name"]
    else:
        deck_id, deck_name = create_local_deck(col, remote_name, key, remote_deck)

    old_name = before.get("remote_deck_name") or remote_name
    names = ("local_deck_id", "other_deck_ids", "note_types", "deletion_declined")
    kept = {name: before[name] for name in names if name in before}
    info = create_deck_info(url, deck_id, deck_name, old_name)
    add_remote_deck(url, {**info, "sheet_gid": extract_gid(url), **kept, **extra})
    link_local_deck(key, deck_id, deck_name)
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
    if deck := local_deck(col, info):
        deck_id, name = int(deck["id"]), deck["name"]
    else:
        remote_name = info["remote_deck_name"]
        deck_id, name = create_local_deck(col, remote_name, deck_key, remote_deck)
        add_debug_msg(f"Local deck recreated: '{name}' ({deck_id})")
    link_local_deck(deck_key, deck_id, name)
    return deck_id, name, deck is None


def relink_local_decks(
    col: Any, imported: Mapping[str, str] = MappingProxyType({})
) -> None:
    """
    Finds the local decks again after the settings were restored from a backup.

    A deck that is not found is recreated by the next sync.

    Args:
        imported: The names of the decks that come from the backup as well, by spreadsheet
            id. They may have new ids.
    """
    # A deck that both a connected spreadsheet and another one could have is the first's.
    known = (*get_remote_decks().items(), *get_disconnected_decks().items())
    for deck_key, info in known:
        by_id = local_deck(col, info)
        by_name = col.decks.by_name(imported.get(deck_key) or info["local_deck_name"])
        if deck_key in imported:
            deck = by_name or by_id
        elif by_id or not by_name:
            deck = by_id
        else:
            # Another collection may have a deck of the user's own under this name.
            is_ours = _can_adopt(col, by_name, deck_key, info["remote_deck_name"])
            deck = by_name if is_ours else None
        if deck:
            link_local_deck(deck_key, int(deck["id"]), deck["name"])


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
    deck, own = col.decks.by_name(deck_name), local_deck(col, info)
    return deck is not None and (own is None or deck["id"] != own["id"])


def _rename_remote_deck(col: Any, url: str, new: str) -> None:
    key = get_deck_id(url)
    info = get_remote_decks()[key]
    old = info["remote_deck_name"]
    rename_deck_in_note_types(col, url, old, new)
    if deck := local_deck(col, info):
        options = col.decks.config_dict_for_deck_id(deck["id"])
        is_shared = _is_name_of_another(key, old)
        rename_options_group(col, key, options, old, new, is_shared)
        _rename_local_deck(col, key, info, deck, new)
    update_deck_info(key, remote_deck_name=new)
    ensure_deck_configurations_consistency()


def _rename_local_deck(
    col: Any, key: str, info: dict[str, Any], deck: dict[str, Any], new: str
) -> None:
    """Renames the local deck, unless the user gave it a name of their own."""
    target = naming.local_deck_name(new)
    if deck["name"] != naming.local_deck_name(info["remote_deck_name"]):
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
        for key, info in get_known_decks().items()
        if key != deck_key
    )
