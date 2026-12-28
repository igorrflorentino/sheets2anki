"""Local decks of connected spreadsheets: finding, creating and renaming them."""

import re
from collections import Counter
from collections import defaultdict
from collections.abc import Iterable
from collections.abc import Iterator
from collections.abc import Mapping
from types import MappingProxyType
from typing import Any
from typing import NamedTuple

from . import anki_ops
from . import naming
from . import templates_and_definitions as cols
from .config_manager import add_knowledge
from .config_manager import add_remote_deck
from .config_manager import create_deck_info
from .config_manager import decks_by_tab
from .config_manager import ensure_deck_configurations_consistency
from .config_manager import get_deck_id
from .config_manager import get_disconnected_decks
from .config_manager import get_known_decks
from .config_manager import get_meta
from .config_manager import get_remote_decks
from .config_manager import keys_by_tab
from .config_manager import link_local_deck
from .config_manager import local_deck_candidates
from .config_manager import spreadsheet_of
from .config_manager import tab_key
from .config_manager import tab_of
from .config_manager import unclear_notes
from .config_manager import unregister_note_types
from .config_manager import update_deck_info
from .debug import add_debug_message
from .note_types import note_type_owners
from .note_types import note_types_by_title
from .note_types import note_types_of_deck
from .note_types import note_types_of_other_decks
from .note_types import rename_deck_in_note_types
from .options_groups import rename_options_group
from .remote_deck import RemoteDeck
from .remote_deck import row_students
from .sheet_url import extract_gid
from .sheet_url import fallback_deck_name
from .sheet_url import get_spreadsheet_id_from_url

# How many levels ``get_subdeck_name`` adds to the name of the local deck
_SUBDECK_LEVELS = 5
# What stays the same when a spreadsheet is connected again
_KEPT = (
    "local_deck_id",
    "other_deck_ids",
    "note_types",
    "unclear_notes",
    "deletion_declined",
)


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
        candidate = naming.numbered_name(name, number)
    return candidate


def known_title(url: str, title: str | None) -> str:
    """
    Returns a title for a spreadsheet that is about to be connected.

    Args:
        title: Its title, or None if it could not be read. Then it gets the one it had when
            it was connected the last time.
    """
    before = [
        info["remote_deck_name"]
        for key, info in get_disconnected_decks().items()
        if spreadsheet_of(key) == get_deck_id(url)
    ]
    if title or not before:
        return title or fallback_deck_name(url)
    return naming.title_of(before[-1])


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


def existing_local_decks(col: Any, deck_info: dict[str, Any]) -> list[dict[str, Any]]:
    """
    Returns the decks in this collection that are or were the local deck of a spreadsheet.
    The first one is in use.
    """
    ids = local_deck_candidates(deck_info)
    return [deck for deck_id in ids if (deck := anki_ops.own_deck(col, deck_id))]


def local_deck(col: Any, deck_info: dict[str, Any]) -> dict[str, Any] | None:
    """
    Returns the local deck of a spreadsheet, or None if there is none in this collection.

    The last synchronization may have been in another profile of Anki, where it is another
    deck (see ``set_local_deck``).
    """
    return next(iter(existing_local_decks(col, deck_info)), None)


def local_deck_ids(col: Any) -> dict[str, int]:
    """
    Returns the local decks that exist in this collection, by the key of the spreadsheet
    (see ``known_decks``). Those of spreadsheets that were disconnected are included.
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


def deck_owners(col: Any, in_use: bool = False) -> dict[int, str]:
    """
    Returns to which tab (see ``tab_key``) the decks in Anki belong that belong to one.

    Like ``own_area``, but for all tabs at once.

    Args:
        in_use: Do not look for the decks that were the local deck of a tab before.
    """
    found = {
        tab: [int(deck["id"]) for deck in existing_local_decks(col, info)]
        for tab, info in decks_by_tab(get_meta()).items()
    }
    before = {} if in_use else found
    owners = {deck_id: tab for tab, ids in before.items() for deck_id in ids}
    owners |= {ids[0]: tab for tab, ids in found.items() if ids}

    # A subdeck belongs to the tab that has the deck above it, unless it is one of these.
    by_name: dict[str, str | None] = {}
    names = {int(d.id): d.name.casefold() for d in col.decks.all_names_and_ids()}
    for deck_id in sorted(names, key=lambda deck_id: names[deck_id].count("::")):
        above = by_name.get(names[deck_id].rpartition("::")[0])
        is_default = deck_id == anki_ops.DEFAULT_DECK_ID
        by_name[names[deck_id]] = None if is_default else owners.get(deck_id) or above
    return {deck_id: tab for deck_id, name in names.items() if (tab := by_name[name])}


def _claimed_deck_ids(col: Any, deck_key: str) -> set[int]:
    """Returns the local decks of all other spreadsheets, connected or not."""
    return {did for key, did in local_deck_ids(col).items() if key != deck_key}


def _is_original_name(deck_name: str, remote_name: str) -> bool:
    """Checks whether the add-on may have given a deck its name."""
    title = re.escape(naming.title_of(remote_name))
    name = rf"{naming.ROOT_DECK}::{title}(?: #conflict\d+)?(?:_\d+|\++)?"
    return re.fullmatch(name, deck_name, re.IGNORECASE) is not None


def _can_adopt(
    col: Any,
    deck: dict[str, Any],
    deck_key: str,
    remote_name: str,
    remote_deck: RemoteDeck | None = None,
    may_be_mixed: bool = False,
) -> bool:
    """
    Checks whether an existing deck may become the local deck of a spreadsheet.

    That is the case if it is empty, or holds nothing but notes the add-on created for
    this spreadsheet. A deck with the user's own cards, or those of another spreadsheet,
    must never be taken over just because it has the same name. If the user added cards to
    the right one, its notes have to show that it is.

    Args:
        deck_key: The key of the spreadsheet, or of the tab it continues.
        remote_deck: The content of the spreadsheet. Without it, notes created for any
            spreadsheet of this name will do.
        may_be_mixed: Even without the content, there may be other cards next to them.
    """
    tree = anki_ops.deck_tree_ids(col, deck["id"])
    if not tree or deck["dyn"] or _claimed_deck_ids(col, deck_key) & set(tree):
        return False
    in_deck = set(anki_ops.note_type_ids_in_decks(col, tree))
    notes = set(anki_ops.note_ids_in_decks(col, tree))
    # Another one may have the note types, and know that these notes are not its own.
    if in_deck & note_types_of_other_decks(deck_key) and any(
        notes & _notes_of(col, info)
        for key, info in get_known_decks().items()
        if key != deck_key
    ):
        return False
    ours = _made_for(col, deck_key, remote_name, in_deck)
    if remote_deck and not ours:
        # Version 3.0.3 gave a note type the title of another spreadsheet if the user had
        # moved a card into its deck.
        ours = in_deck & anki_ops.add_on_note_type_ids(col)
    if remote_deck is None or not ours:
        return ours == in_deck or (may_be_mixed and bool(ours))
    if ours != in_deck and not _is_original_name(deck["name"], remote_name):
        return False
    notes.intersection_update(anki_ops.note_ids_of_types(col, ours))
    return _comes_from(col, remote_deck, notes)


def _made_for(
    col: Any, deck_key: str, remote_name: str, note_type_ids: Iterable[int]
) -> set[int]:
    """Returns those note types that were made for a spreadsheet, or one of this name."""
    # Their names say nothing if the user renamed them, or if the spreadsheet was renamed
    # while another profile was open: all profiles share the settings of the add-on.
    info = get_known_decks().get(deck_key)
    registered = note_types_of_deck(col, info) if info else set()
    title = naming.title_of(remote_name)
    return {
        i
        for i in note_type_ids
        if i in registered
        or naming.split_note_type_name(col.models.get(i)["name"], title)
    }


def _comes_from(col: Any, remote_deck: RemoteDeck, note_ids: Iterable[int]) -> bool:
    """See ``RemoteDeck.is_source_of``."""
    return remote_deck.is_source_of(
        anki_ops.field_values(col, note_ids, cols.identifier, cols.question)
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


def _deck_with_notes_of(
    col: Any, remote_name: str, deck_key: str, remote_deck: RemoteDeck
) -> dict[str, Any] | None:
    """
    Finds the local deck of a spreadsheet by the notes in it, whatever the user called it.

    On a new computer the settings do not know it, because AnkiWeb only has the collection.
    """
    students = {student for row in remote_deck.notes for student in row_students(row)}
    note_types = note_types_by_title(col, remote_name, students).keys()
    levels = {student.replace("::", "_").casefold() for student in students}
    found: Counter[str] = Counter()
    for deck_id, cards in anki_ops.card_counts(col, note_types).items():
        names = col.decks.name(deck_id).split("::")
        main = names[:-_SUBDECK_LEVELS]
        if main and names[len(main)].casefold() in levels:
            found["::".join(main)] += cards

    def fitness(name: str) -> tuple[bool, int]:
        return _is_original_name(name, remote_name), found[name]

    decks = map(col.decks.by_name, sorted(found, key=fitness, reverse=True))
    return next(
        (
            deck
            for deck in decks
            if deck and _can_adopt(col, deck, deck_key, remote_name, remote_deck)
        ),
        None,
    )


def tabs_in_doubt(url: str) -> dict[str, str | None]:
    """
    Returns the disconnected tabs that may be the one a link leads to, with their gids.

    A link that names no tab leads to the first one. If the other link did, only their
    content tells whether both mean the same.
    """
    return _tabs_in_doubt(get_deck_id(url), extract_gid(url))


def _tabs_in_doubt(spreadsheet: str, gid: str | None) -> dict[str, str | None]:
    tabs = {
        key: info["sheet_gid"]
        for key, info in get_disconnected_decks().items()
        if spreadsheet_of(key) == spreadsheet
    }
    if tab_key(spreadsheet, gid) in tabs:
        return {}
    return {key: tab for key, tab in tabs.items() if (tab is None) != (gid is None)}


def _notes_of(col: Any, deck_info: dict[str, Any]) -> set[int]:
    """Returns the notes that were made for a tab, wherever they are."""
    notes = anki_ops.note_ids_of_types(col, note_types_of_deck(col, deck_info))
    return {*notes} - unclear_notes(deck_info)


def _connected_before(
    col: Any, url: str, remote_deck: RemoteDeck | None, same_tab: str
) -> str:
    """
    Returns the key of the disconnected tab that a spreadsheet goes on with, or "" if it
    starts from zero.

    A tab that was not connected before only gets the notes of another one if they come
    from it. The tabs may have rows with the same ids and different questions.

    Args:
        same_tab: The one of ``tabs_in_doubt`` that has the same content.
    """
    spreadsheet = get_deck_id(url)
    remembered = get_disconnected_decks()
    for key in (tab_key(spreadsheet, extract_gid(url)), same_tab):
        if key in remembered:
            return key

    fitting: Counter[str] = Counter()
    for key, info in remembered.items():
        if spreadsheet_of(key) != spreadsheet:
            continue
        notes = _notes_of(col, info)
        # If there is neither a note nor a deck, they may be in another profile.
        if notes or local_deck(col, info):
            if remote_deck is None or _comes_from(col, remote_deck, notes):
                fitting[key] = len(notes)
    return max(fitting, key=lambda key: fitting[key], default="")


class _Connection(NamedTuple):
    """How a spreadsheet goes on when it is connected."""

    remote_name: str
    before_key: str  # see ``_connected_before``
    deck_name: str
    deck: dict[str, Any] | None  # None if it has to be created


def _plan_connection(
    col: Any, url: str, title: str, remote_deck: RemoteDeck | None, same_tab: str
) -> _Connection:
    unregister_note_types_of_others(col)
    remote_name = resolve_remote_name_conflict(url, title)
    before_key = _connected_before(col, url, remote_deck, same_tab)
    # Other tabs count as other spreadsheets.
    key = before_key or get_deck_id(url)
    deck = None
    if before_key:
        deck = local_deck(col, get_disconnected_decks()[before_key])
        if deck and int(deck["id"]) in _claimed_deck_ids(col, key):
            deck = None
    if deck is None and remote_deck is not None:
        deck = _deck_with_notes_of(col, remote_name, key, remote_deck)
    name = deck["name"] if deck else ""
    if deck is None:
        name, deck = _choose_local_deck(col, remote_name, key, remote_deck)
    return _Connection(remote_name, before_key, name, deck)


def preview_local_deck(
    col: Any,
    url: str,
    title: str,
    remote_deck: RemoteDeck | None = None,
    same_tab: str = "",
) -> tuple[str, bool]:
    """
    Tells which local deck ``connect_deck`` would use, without connecting the spreadsheet.

    Returns:
        ``(deck_name, already_exists)``
    """
    plan = _plan_connection(col, url, title, remote_deck, same_tab)
    return plan.deck_name, plan.deck is not None


def connect_deck(
    col: Any,
    url: str,
    title: str,
    remote_deck: RemoteDeck | None = None,
    same_tab: str = "",
    **extra: Any,
) -> dict[str, Any]:
    """
    Connects a spreadsheet, with the tab the link names, and prepares its local deck.

    A tab that was connected before continues with the deck and note types it had, so its
    notes keep their review history.

    Args:
        title: Name for the remote deck, made unique if another deck has it.
        remote_deck: See ``_can_adopt``.
        same_tab: See ``_connected_before``.
        extra: Further fields for ``create_deck_info``.

    Returns:
        The stored deck information.
    """
    key = get_deck_id(url)
    plan = _plan_connection(col, url, title, remote_deck, same_tab)
    # Even if the deck is gone, its note types may have notes in another one.
    before = get_disconnected_decks().get(plan.before_key, {})
    deck_id = int(plan.deck["id"] if plan.deck else col.decks.id(plan.deck_name))
    deck_name = col.decks.name(deck_id)

    old_name = before.get("remote_deck_name") or plan.remote_name
    kept = {name: before[name] for name in _KEPT if name in before}
    info = create_deck_info(url, deck_id, deck_name, old_name)
    info = {**info, "sheet_gid": extract_gid(url), **kept, **extra}
    add_remote_deck(url, info, plan.before_key)
    link_local_deck(key, deck_id, deck_name)
    if old_name != plan.remote_name:
        _rename_remote_deck(col, url, plan.remote_name)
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
    if remote_deck and not local_deck(col, get_remote_decks()[deck_key]):
        _go_on_with_same_tab(col, deck_key, remote_deck)
    info = get_remote_decks()[deck_key]
    if deck := local_deck(col, info):
        deck_id, name = int(deck["id"]), deck["name"]
    else:
        name, existing = _choose_local_deck(
            col, info["remote_deck_name"], deck_key, remote_deck
        )
        deck_id = int(existing["id"] if existing else col.decks.id(name))
        name = col.decks.name(deck_id)
        add_debug_msg(f"Local deck recreated: '{name}' ({deck_id})")
    link_local_deck(deck_key, deck_id, name)
    return deck_id, name, deck is None


def _go_on_with_same_tab(col: Any, deck_key: str, remote_deck: RemoteDeck) -> None:
    """
    Lets a connected spreadsheet have what a disconnected tab has, if that is the same one
    under another link: one of them does not name the tab, and the notes come from it.

    That happens if a backup was restored, and the user had connected the spreadsheet again
    in the meantime.
    """
    info = get_remote_decks()[deck_key]
    remembered = get_disconnected_decks()
    for key in _tabs_in_doubt(deck_key, info["sheet_gid"]):
        before = remembered[key]
        notes = _notes_of(col, before)
        if not notes or not _comes_from(col, remote_deck, notes):
            continue
        add_knowledge(before, info)
        was_declined = before["deletion_declined"] or info.get("deletion_declined")
        url, title = info["remote_deck_url"], info["remote_deck_name"]
        old_title = before["remote_deck_name"] or title
        kept = {name: before[name] for name in _KEPT}
        kept |= {"remote_deck_name": old_title, "deletion_declined": bool(was_declined)}
        add_remote_deck(url, {**info, **kept}, key)
        if old_title != title:
            _rename_remote_deck(col, url, title)
        return


def relink_local_decks(
    col: Any,
    certain: Mapping[str, int] = MappingProxyType({}),
    may_be_mixed: bool = False,
) -> None:
    """
    Makes settings from a backup fit the collection: finds the local decks again, and
    corrects what version 3.0.3 stored (see ``unregister_note_types_of_others``).

    A deck that is not found is recreated by the next sync.

    Args:
        certain: The ids of those that are known already, by tab (see ``tab_key``).
        may_be_mixed: See ``_can_adopt``. A sync knows the content of the spreadsheet, so
            this is only for what cannot wait for it.
    """
    keys = keys_by_tab(get_meta())
    for tab, deck_id in certain.items():
        link_local_deck(keys.pop(tab), deck_id, col.decks.name(deck_id))
    # A deck that both a connected spreadsheet and another one could have is the first's.
    for key in reversed(keys.values()):
        # Read again, because each link may take a deck away from another one.
        info = get_known_decks()[key]
        deck = local_deck(col, info)
        if deck is None:
            # Another collection may have a deck of the user's own under this name.
            deck = col.decks.by_name(info["local_deck_name"])
            title = info["remote_deck_name"]
            if not deck or not _can_adopt(
                col, deck, key, title, may_be_mixed=may_be_mixed
            ):
                continue
        link_local_deck(key, int(deck["id"]), deck["name"])
    unregister_note_types_of_others(col)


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
    if naming.title_of(old) == title and _is_taken(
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
        if spreadsheet_of(key) != deck_key
    )


# =============================================================================
# NOTE TYPES
# =============================================================================


class _NotesOfTab(NamedTuple):
    """
    How many notes of each note type are in the decks of a tab: those that the user moved
    there, and those that are where the add-on puts notes.
    """

    moved: Counter[int]
    in_place: Counter[int]


def unregister_note_types_of_others(col: Any) -> None:
    """
    Corrects what version 3.0.3 stored. It registered the note types of all cards that were
    directly in a local deck. But the add-on only puts cards into subdecks, so the user had
    moved these there, maybe from the deck of another spreadsheet. A synchronization would
    take them for its own.

    If a note type belongs to the spreadsheet after all, the synchronization finds that out:
    its notes have the questions of the rows.
    """
    by_tab = _notes_by_tab(col)
    in_place = sum((notes.in_place for notes in by_tab.values()), Counter())
    ids = {naming.nfc(n.name): int(n.id) for n in col.models.all_names_and_ids()}
    for deck_key, info in get_known_decks().items():
        if _is_synchronized_here(col, info):
            continue  # This version only registers note types of the spreadsheet.
        notes = by_tab[tab_of(deck_key, info)]
        if wrong := {*_note_types_of_others(col, info, ids, notes, in_place)}:
            add_debug_msg(f"Note types that do not belong to {deck_key}: {wrong}")
            unregister_note_types(wrong, deck_key)


def _is_synchronized_here(col: Any, deck_info: dict[str, Any]) -> bool:
    """
    Checks that this version has synchronized a spreadsheet, and not only in another profile
    of Anki (see ``set_local_deck``).
    """
    deck = local_deck(col, deck_info)
    is_same_profile = deck is not None and deck["id"] == deck_info["local_deck_id"]
    return is_same_profile and deck_info["newest_note_type"] is not None


def _notes_by_tab(col: Any) -> dict[str, _NotesOfTab]:
    """Counts the notes in the decks of all spreadsheets, by tab (see ``tab_key``)."""
    found: dict[str, _NotesOfTab] = defaultdict(
        lambda: _NotesOfTab(Counter(), Counter())
    )
    levels = {int(d.id): d.name.count("::") for d in col.decks.all_names_and_ids()}
    main = {
        tab_of(key, info): levels[int(deck["id"])]
        for key, info in get_known_decks().items()
        if (deck := local_deck(col, info))
    }
    owners = deck_owners(col, in_use=True)
    for deck_id, counts in anki_ops.note_counts_by_deck(col).items():
        if tab := owners.get(deck_id):
            is_in_place = levels[deck_id] - main[tab] == _SUBDECK_LEVELS
            found[tab][is_in_place].update(counts)
    return found


def _note_types_of_others(
    col: Any,
    info: dict[str, Any],
    ids: Mapping[str, int],
    notes: _NotesOfTab,
    in_place: Counter[int],
) -> Iterator[int]:
    """
    Finds note types that are registered for a spreadsheet, but belong to another one.

    Args:
        ids: All note types, by name.
        notes: Those in the decks of this spreadsheet.
        in_place: Those that are where the add-on puts notes, in the decks of any one.
    """
    owners = note_type_owners(info)
    examined = {int(i) for i in info["unclear_notes"]}
    for note_type_id in note_types_of_deck(col, info) - examined:
        if count := notes.in_place[note_type_id]:
            # The user may have moved some to such a deck later. But most have the note type
            # with the right name, unless the user renamed it.
            owner = owners.get(note_type_id)
            title = info["remote_deck_name"]
            name = naming.note_type_name(title, *owner) if owner else ""
            is_wrong = count < notes.in_place[ids.get(naming.nfc(name), 0)]
        else:
            # The notes that the user moved are the reason why it is registered.
            is_wrong = bool(notes.moved[note_type_id] or in_place[note_type_id])
        if is_wrong:
            yield note_type_id
