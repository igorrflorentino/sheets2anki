"""Local decks of connected spreadsheets: finding, creating and renaming them."""

import re
from collections import Counter
from collections import defaultdict
from collections.abc import Callable
from collections.abc import Iterable
from collections.abc import Iterator
from collections.abc import Mapping
from types import MappingProxyType
from typing import Any
from typing import NamedTuple

from . import anki_ops
from . import naming
from . import templates_and_definitions as cols
from .config_manager import add_foreign_notes
from .config_manager import add_knowledge
from .config_manager import add_remote_deck
from .config_manager import create_deck_info
from .config_manager import decks_by_tab
from .config_manager import ensure_deck_configurations_consistency
from .config_manager import foreign_notes
from .config_manager import get_deck_id
from .config_manager import get_disconnected_decks
from .config_manager import get_known_decks
from .config_manager import get_meta
from .config_manager import get_remote_decks
from .config_manager import keys_by_tab
from .config_manager import link_local_deck
from .config_manager import local_deck_candidates
from .config_manager import remove_local_decks
from .config_manager import save_meta
from .config_manager import spreadsheet_of
from .config_manager import tab_in_use
from .config_manager import tab_key
from .config_manager import tab_of
from .config_manager import unclear_notes
from .config_manager import unregister_note_types
from .config_manager import update_deck_info
from .config_manager import what_is_remembered
from .debug import add_debug_message
from .note_type_marks import Mark
from .note_type_marks import Marks
from .note_type_marks import move_marks
from .note_type_marks import remove_mark
from .note_types import known_students
from .note_types import note_type_owners
from .note_types import note_types_by_title
from .note_types import note_types_of_deck
from .note_types import note_types_of_other_decks
from .note_types import register_marked
from .note_types import rename_deck_in_note_types
from .options_groups import rename_options_group
from .remote_deck import FEW_NOTES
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
    before = [info["remote_deck_name"] for info in _remembered_tabs(url).values()]
    if title or not before:
        return title or fallback_deck_name(url)
    return naming.title_of(before[-1])


def _clean_deck_level(text: str) -> str:
    """Makes a cell usable as one level of a deck name."""
    cleaned = text.strip().replace("::", "_").replace(":", "_")
    cleaned = re.sub(r"[^\w\s\-_\[\]()]", "", cleaned)
    return re.sub(r"\s+", " ", cleaned).strip()


def _student_level(student: str) -> str:
    return student.replace("::", "_")


def get_subdeck_name(
    main_deck: str, fields: dict[str, Any], student: str | None = None
) -> str:
    """Returns ``{main}::[{student}::]{importance}::{topic}::{subtopic}::{concept}``."""
    levels = [main_deck]
    if student:
        levels.append(_student_level(student))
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


def main_deck_name(deck_name: str, students: Iterable[str]) -> str:
    """
    Returns the name of the local deck above a deck, if that is one where the add-on puts
    notes of these students. If not, returns "".
    """
    names = deck_name.split("::")
    main = names[:-_SUBDECK_LEVELS]
    levels = {_student_level(student).casefold() for student in students}
    return "::".join(main) if names[len(main)].casefold() in levels else ""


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


def decks_for_notes(col: Any, deck: dict[str, Any]) -> list[int]:
    """Returns those subdecks of a local deck that are where the add-on puts notes."""
    tree = anki_ops.deck_tree_ids(col, deck["id"])
    level = deck["name"].count("::") + _SUBDECK_LEVELS
    return [i for i in tree if col.decks.name(i).count("::") == level]


def _claimed_deck_ids(col: Any, deck_key: str) -> set[int]:
    """Returns the local decks of all other spreadsheets, connected or not."""
    return {did for key, did in local_deck_ids(col).items() if key != deck_key}


def _tab_of(deck_key: str) -> str:
    """
    Returns the key of the tab that a spreadsheet is synchronized with.

    Args:
        deck_key: The key of the spreadsheet, or of a tab that is not connected yet.
    """
    info = get_known_decks().get(deck_key)
    return tab_in_use(deck_key, info) if info else deck_key


def _marks_allow(
    col: Any, deck: dict[str, Any], tab: str, has_known_name: bool
) -> bool | None:
    """
    Checks whether a deck may become the local deck of a tab, as far as the marks of the note
    types tell.

    Only notes that are where the add-on puts them count. The user may have moved others
    there from the deck of another spreadsheet.

    Args:
        has_known_name: The deck has the name that the add-on gave it, or the one it had when
            it was the local deck of the tab.

    Returns:
        None if there are no such notes with a mark.
    """
    in_place = anki_ops.note_counts(col, decks_for_notes(col, deck))
    marks = Marks(col)
    ours = marks.of(tab).keys()
    certain = sum(in_place[i] for i in ours)
    of_others = sum(in_place[i] for i in marks.of_others(tab))
    if not certain and not of_others:
        return None
    # Below a deck of the user's own, there may be nothing but some subdecks that were moved
    # there. Then it is not for the add-on to give it options, or to delete it.
    tree = anki_ops.deck_tree_ids(col, deck["id"])
    types = {*anki_ops.note_type_ids_in_decks(col, tree)}
    is_mixed = bool(types - ours - anki_ops.add_on_note_type_ids(col))
    return certain > of_others and (has_known_name or not is_mixed)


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
    ignored: Iterable[int] = (),
    has_known_name: bool = False,
) -> bool:
    """
    Checks whether an existing deck may become the local deck of a spreadsheet.

    That is the case if it is empty, or holds nothing but notes the add-on created for
    this spreadsheet. A deck with the user's own cards, or those of another spreadsheet,
    must never be taken over just because it has the same name. If the user added cards to
    the right one, its notes have to show that it is.

    Args:
        deck_key: The key of the spreadsheet, or of the tab that is connected.
        remote_deck: The content of the spreadsheet. Without it, notes created for any
            spreadsheet of this name will do.
        may_be_mixed: Even without the content, there may be other cards next to them.
        ignored: Notes whose questions tell nothing about the deck.
        has_known_name: The name shows that it is a deck of the add-on, whatever the title is.
    """
    tree = anki_ops.deck_tree_ids(col, deck["id"])
    if not tree or deck["dyn"] or _claimed_deck_ids(col, deck_key) & set(tree):
        return False
    info = get_known_decks().get(deck_key)
    tab = _tab_of(deck_key)
    is_original = has_known_name or _is_original_name(deck["name"], remote_name)
    had_name = info is not None and info["local_deck_name"] == deck["name"]
    is_certain = _marks_allow(col, deck, tab, is_original or had_name)
    if is_certain is not None:
        return is_certain
    in_deck = set(anki_ops.note_type_ids_in_decks(col, tree))
    notes = set(anki_ops.note_ids_in_decks(col, tree))
    # Another one may have the note types, and know that these notes are not its own.
    if in_deck & note_types_of_other_decks(deck_key) and any(
        notes & _notes_of(col, info)
        for key, info in get_known_decks().items()
        if key != deck_key
    ):
        return False
    maybe_ours = in_deck - Marks(col).of_others(tab)
    ours = _made_for(col, deck_key, remote_name, maybe_ours)
    if remote_deck and not ours:
        # Version 3.0.3 gave a note type the title of another spreadsheet if the user had
        # moved a card into its deck.
        ours = maybe_ours & anki_ops.add_on_note_type_ids(col)
    if remote_deck is None or not ours:
        return ours == in_deck or (may_be_mixed and bool(ours))
    if ours != in_deck and not is_original:
        return False
    notes.intersection_update(anki_ops.note_ids_of_types(col, ours))
    return _is_source_of(col, remote_deck, notes.difference(ignored))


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


def _questions_of(col: Any, note_ids: Iterable[int]) -> list[tuple[str, ...]]:
    """Returns the ID and the question of notes."""
    return [*anki_ops.field_values(col, note_ids, cols.identifier, cols.question)]


def _without_kept(col: Any, note_ids: set[int]) -> set[int]:
    """
    Leaves out the notes that the user kept when their rows were gone. They do not tell what
    is in a spreadsheet now.
    """
    return note_ids.difference(col.find_notes(f'"tag:{cols.KEPT_TAG}"'))


def _is_source_of(col: Any, remote_deck: RemoteDeck, note_ids: set[int]) -> bool:
    """
    Checks whether the notes in a deck come from a spreadsheet: first those that tell what
    was in it last, then all.
    """
    return any(
        remote_deck.is_source_of(_questions_of(col, notes))
        for notes in (_without_kept(col, note_ids), note_ids)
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
    col: Any, remote_name: str, deck_key: str, remote_deck: RemoteDeck | None = None
) -> dict[str, Any] | None:
    """
    Finds the local deck of a spreadsheet by the notes in it, whatever the user called it.

    On a new computer the settings do not know it, because AnkiWeb only has the collection.
    On others it may have another id than they know, because it was deleted, and came back
    when the user restored a backup.

    Args:
        deck_key, remote_deck: See ``_can_adopt``. Without the content, only marked note
            types tell.
    """
    rows = remote_deck.notes if remote_deck else ()
    students = {student for row in rows for student in row_students(row)}
    marks, tab = Marks(col), _tab_of(deck_key)

    def find(
        marked: dict[int, Mark], others: Iterable[int] = ()
    ) -> dict[str, Any] | None:
        note_types = {*marked, *others}
        marked_students = {mark.student for mark in marked.values()}
        found = _main_decks_with(col, note_types, students | marked_students)

        def fitness(name: str) -> tuple[bool, int]:
            return _is_original_name(name, remote_name), found[name]

        decks = [
            deck
            for deck in map(col.decks.by_name, sorted(found, key=fitness, reverse=True))
            if deck and _can_adopt(col, deck, deck_key, remote_name, remote_deck)
        ]
        if remote_deck and len(decks) > 1:
            return _best_fitting(col, decks, note_types, remote_deck)
        return decks[0] if decks else None

    # A restore may have brought back notes, and nothing tells whose they are. Then
    # ``_can_adopt`` compares the questions.
    if marked := marks.of(tab):
        return find(marked) or find({}, marks.restored)
    # Perhaps they come from a computer that has the other kind of link, and the title has
    # changed since.
    titled = {*note_types_by_title(col, remote_name, students)}
    return find(marks.in_doubt(tab), titled | marks.restored)


def _main_decks_with(
    col: Any, note_types: Iterable[int], students: Iterable[str]
) -> Counter[str]:
    """
    Returns the names of the decks that are the local deck of a spreadsheet, as far as the
    notes of these students tell, and how many cards of some note types they have.
    """
    found: Counter[str] = Counter()
    for deck_id, cards in anki_ops.card_counts(col, note_types).items():
        if main := main_deck_name(col.decks.name(deck_id), students):
            found[main] += cards
    return found


def _best_fitting(
    col: Any,
    decks: list[dict[str, Any]],
    note_type_ids: Iterable[int],
    remote_deck: RemoteDeck,
) -> dict[str, Any]:
    """
    Returns the first of these decks, or one that has notes with the same IDs, if they fit
    the spreadsheet better. Then one is that of a copy of it. If the IDs are others, the
    user has only moved some of the notes to another deck.
    """
    of_types = _without_kept(col, {*anki_ops.note_ids_of_types(col, note_type_ids)})
    contents = []
    for deck in decks:
        tree = anki_ops.deck_tree_ids(col, deck["id"])
        notes = of_types.intersection(anki_ops.note_ids_in_decks(col, tree))
        contents.append(_questions_of(col, notes))
    ids = [{key for key, _ in content} for content in contents]

    def fitness(number: int) -> float:
        in_both = len(ids[0] & ids[number])
        if 2 * in_both < min(len(ids[0]), len(ids[number])):
            return 0
        return remote_deck.similarity(contents[number])

    return decks[max(range(len(decks)), key=fitness)]


def _remembered_tabs(url: str) -> dict[str, dict[str, Any]]:
    """
    Returns the disconnected tabs of a spreadsheet, without those that have neither a deck
    nor a note type. A restored backup may contain them, if another tab has these now.
    """
    return {
        key: info
        for key, info in get_disconnected_decks().items()
        if spreadsheet_of(key) == get_deck_id(url)
        and (local_deck_candidates(info) or info["note_types"])
    }


def tabs_in_doubt(col: Any, url: str, remote_deck: RemoteDeck) -> dict[str, str | None]:
    """
    Returns the disconnected tabs that may be the one a link leads to, with their gids. Only
    what is in them now tells whether both are the same:

    - A link that names no tab leads to the first one, which another link may name.
    - A tab gets another gid if the user replaces the whole spreadsheet with a file. But if
      its rows are the same, it may also be a copy, next to the original.

    Args:
        remote_deck: The content of the tab the link leads to.
    """
    _learn_from_marks(col, url)
    tabs, gid = _remembered_tabs(url), extract_gid(url)
    link = tab_key(get_deck_id(url), gid)
    is_known = (
        link in tabs
        and _is_here(col, tabs[link])
        and not _led_elsewhere(col, remote_deck, link, tabs[link])
    )
    if is_known or not remote_deck.notes:
        return {}
    return {
        key: info["sheet_gid"]
        for key, info in tabs.items()
        if (info["sheet_gid"] is None) != (gid is None)
        or _may_be_from(col, remote_deck, key, info)
    }


def _learn_from_marks(col: Any, url: str) -> None:
    """
    Completes what the settings remember of the tabs of a spreadsheet. The marks of the note
    types also know what was connected on another computer, or before the settings were lost.
    """
    check_note_types(col)
    _name_remembered_tabs(col, url)
    found = Marks(col).tabs_of(get_deck_id(url))
    # The one that no link named may be one of the others, so it comes last.
    for tab in sorted(found, key=lambda tab: tab.endswith("#")):
        _remember_tab(col, url, tab, found[tab])
    apply_marks(col)


def _name_remembered_tabs(col: Any, url: str) -> None:
    """
    Gives the disconnected tabs of a spreadsheet the keys that the marks tell: the user may
    have connected them with a link that named no tab, and on another computer with one that
    does.
    """
    sources, meta = _Sources(col), get_meta()
    disconnected = meta["disconnected_decks"]
    for old in _remembered_tabs(url):
        # They stay in this order: ``known_title`` needs the one that was connected last.
        info = disconnected.pop(old)
        new = sources.of_remembered(old, info)
        info["sheet_gid"] = new.partition("#")[2] or None
        if new in disconnected:
            other = disconnected.pop(new)
            add_knowledge(info, other)
            info["deletion_declined"] |= other["deletion_declined"]
        disconnected[new] = info
    save_meta(meta)


def _remember_tab(col: Any, url: str, tab: str, marks: Mapping[int, Mark]) -> None:
    """Remembers a tab, and the deck with its notes, if only the marks know it."""
    remembered = _remembered_tabs(url)
    known = {int(i) for info in remembered.values() for i in info["note_types"]}
    if tab in remembered or marks.keys() & known:
        # If one that is remembered has the same note types, it is the same tab, for which
        # the user had the other kind of link (see ``Marks.in_doubt``).
        return
    titles = (
        naming.title_in(col.models.get(note_type_id)["name"], *mark.owner)
        for note_type_id, mark in marks.items()
    )
    title = next(filter(None, titles), fallback_deck_name(url))
    gid = tab.partition("#")[2] or None
    deck = _deck_with_notes_of(col, title, tab)
    if deck is None and any(
        (info["sheet_gid"] is None) != (gid is None) for info in remembered.values()
    ):
        # This may be so here, too: the deck of that one has the notes. As a tab of its own,
        # it would get another deck.
        return
    name = naming.local_deck_name(title)
    # The user had no link here that leads to it (see ``_was_named_here``).
    info = create_deck_info("", None, name, title, sheet_gid=gid)
    meta = get_meta()
    meta["disconnected_decks"][tab] = what_is_remembered(info)
    save_meta(meta)
    if deck:
        link_local_deck(tab, int(deck["id"]), deck["name"])


def _notes_of(col: Any, deck_info: dict[str, Any]) -> set[int]:
    """Returns the notes that were made for a tab, wherever they are."""
    notes = anki_ops.note_ids_of_types(col, note_types_of_deck(col, deck_info))
    return {*notes} - unclear_notes(deck_info)


def _is_here(col: Any, deck_info: dict[str, Any]) -> bool:
    """
    Checks whether there is a note or a deck of a disconnected tab. If not, the user may have
    deleted them on another computer, or they are in another profile. So another tab may
    have the notes that this one would get.
    """
    return bool(local_deck(col, deck_info) or _notes_of(col, deck_info))


def _evidence(
    col: Any, deck_key: str, deck_info: dict[str, Any]
) -> list[list[tuple[str, ...]]]:
    """
    Returns the ID and the question of the notes that tell what was in the rows of a
    disconnected tab: first of those that tell what was there last, then of all.

    The others may be from rows that were gone long before: the user refused to delete them,
    or has moved them out of the deck.
    """
    notes = _notes_of(col, deck_info)
    latest = notes.intersection(
        anki_ops.note_ids_in_decks(col, own_area(col, deck_key))
    )
    found = (_without_kept(col, latest), notes)
    return [_questions_of(col, note_ids) for note_ids in found if note_ids]


def _may_be_from(
    col: Any, remote_deck: RemoteDeck, deck_key: str, deck_info: dict[str, Any]
) -> bool:
    """Checks whether notes of a disconnected tab come from this one."""
    return any(map(remote_deck.is_source_of, _evidence(col, deck_key, deck_info)))


def _connected_before(
    col: Any,
    url: str,
    remote_deck: RemoteDeck | None,
    other_tabs: Mapping[str, RemoteDeck],
) -> tuple[str, bool]:
    """
    Returns the key of the disconnected tab that a spreadsheet goes on with, or "" if it
    starts from zero, and whether that is certain.

    A tab that was not connected before only gets the notes of another one if they come
    from it. The tabs may have rows with the same ids and different questions.

    Args:
        other_tabs: What is in the ``tabs_in_doubt`` now. Those that could not be downloaded
            are missing. They may have been deleted.
    """
    remembered = _remembered_tabs(url)
    link = tab_key(get_deck_id(url), extract_gid(url))
    same = remote_deck and _same_tab(col, remote_deck, remembered, other_tabs)
    here = {key: info for key, info in remembered.items() if _is_here(col, info)}
    is_known = link in (here if remote_deck else remembered)
    if same or is_known:
        return same or link, True

    fitting: dict[str, int] = {}
    for key, info in here.items():
        evidence = _evidence(col, key, info)
        if remote_deck is None:
            fitting[key] = 0
        elif _fits(remote_deck, evidence, info, other_tabs.get(key)):
            fitting[key] = remote_deck.known(evidence[-1])
    if not fitting and link in remembered:
        return link, True
    return max(fitting, key=lambda key: fitting[key], default=""), False


def _same_tab(
    col: Any,
    remote_deck: RemoteDeck,
    remembered: Mapping[str, dict[str, Any]],
    other_tabs: Mapping[str, RemoteDeck],
) -> str | None:
    """Returns the disconnected tab that is the same as the connected one."""
    for key in _tabs_with_same_rows(remembered, remote_deck, other_tabs):
        if not _led_elsewhere(col, remote_deck, key, remembered[key]):
            return key
    return None


def _tabs_with_same_rows(
    remembered: Iterable[str],
    remote_deck: RemoteDeck,
    other_tabs: Mapping[str, RemoteDeck],
) -> list[str]:
    """Returns the disconnected tabs that have the same content as the connected one now."""
    content = remote_deck.content()
    tabs = {key: other_tabs[key] for key in remembered if key in other_tabs}
    return [key for key, tab in tabs.items() if tab.content() == content]


def deck_with_other_questions(
    col: Any,
    url: str,
    remote_deck: RemoteDeck,
    other_tabs: Mapping[str, RemoteDeck],
) -> str:
    """
    Returns the name of a deck that may belong to the connected tab, although its notes have
    other questions: its link named no tab, and leads to this one now. Only the user knows
    whether it led to another one before, or whether they have changed the questions.

    Returns:
        "" if there is no such deck, or if the spreadsheet goes on with one that it had.
    """
    before_key, _ = _connected_before(col, url, remote_deck, other_tabs)
    remembered = _remembered_tabs(url)
    found = _tabs_with_same_rows(remembered, remote_deck, other_tabs)
    deck = None if before_key or not found else local_deck(col, remembered[found[0]])
    return deck["name"] if deck else ""


def deck_with_same_questions(col: Any, url: str, remote_deck: RemoteDeck) -> str:
    """
    Returns the name of the deck of another tab that has most questions of the connected one,
    or "" if none has any.
    """
    found = [
        (remote_deck.known(evidence[-1]), deck["name"])
        for key, info in _remembered_tabs(url).items()
        if (deck := local_deck(col, info)) and (evidence := _evidence(col, key, info))
    ]
    count, name = max(found, default=(0, ""))
    return name if count else ""


def _led_elsewhere(
    col: Any, remote_deck: RemoteDeck, deck_key: str, deck_info: dict[str, Any]
) -> bool:
    """
    Checks whether the link of a disconnected tab leads to another one than before. That
    happens if it names none, and the user has put another tab in front.

    Args:
        remote_deck: What is in the tab the link leads to now.
    """
    if deck_info["sheet_gid"]:
        return False
    evidence = _evidence(col, deck_key, deck_info)
    questions = {question for notes in evidence for _, question in notes}
    if len(questions) < FEW_NOTES:
        return False
    return all(map(remote_deck.has_other_questions, evidence))


def _fits(
    remote_deck: RemoteDeck,
    evidence: list[list[tuple[str, ...]]],
    info: dict[str, Any],
    other: RemoteDeck | None,
) -> bool:
    """
    Checks whether the notes of a disconnected tab come from the one that is connected now.

    Args:
        evidence: See ``_evidence``. The first notes that come from one of both tabs tell.
        other: What the link of the disconnected one leads to now, if that is known.
    """
    for notes in evidence:
        is_source = remote_deck.is_source_of(notes)
        if other is not None and other.is_source_of(notes):
            # One may be a copy of the other. But if its link leads to the first tab, that
            # was another one if the user has moved the tabs. That one also has the rows of
            # the notes that the user kept, so all of them count here.
            ours, theirs = (
                tab.similarity(evidence[-1]) for tab in (remote_deck, other)
            )
            return is_source and ours > theirs and not info["sheet_gid"]
        if is_source:
            return True
    return False


class _Connection(NamedTuple):
    """How a spreadsheet goes on when it is connected."""

    remote_name: str
    before_key: str  # see ``_connected_before``
    is_certain: bool
    deck_name: str
    deck: dict[str, Any] | None  # None if it has to be created


def _plan_connection(
    col: Any,
    url: str,
    title: str,
    remote_deck: RemoteDeck | None,
    other_tabs: Mapping[str, RemoteDeck],
) -> _Connection:
    _learn_from_marks(col, url)
    remote_name = resolve_remote_name_conflict(url, title)
    before_key, is_certain = _connected_before(col, url, remote_deck, other_tabs)
    # Other tabs count as other spreadsheets.
    key = before_key or tab_key(get_deck_id(url), extract_gid(url))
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
    return _Connection(remote_name, before_key, is_certain, name, deck)


def preview_local_deck(
    col: Any,
    url: str,
    title: str,
    remote_deck: RemoteDeck | None = None,
    other_tabs: Mapping[str, RemoteDeck] = MappingProxyType({}),
) -> tuple[str, bool]:
    """
    Tells which local deck ``connect_deck`` would use, without connecting the spreadsheet.

    Returns:
        ``(deck_name, already_exists)``
    """
    plan = _plan_connection(col, url, title, remote_deck, other_tabs)
    return plan.deck_name, plan.deck is not None


def connect_deck(
    col: Any,
    url: str,
    title: str,
    remote_deck: RemoteDeck | None = None,
    other_tabs: Mapping[str, RemoteDeck] = MappingProxyType({}),
    **extra: Any,
) -> dict[str, Any]:
    """
    Connects a spreadsheet, with the tab the link names, and prepares its local deck.

    A tab that was connected before continues with the deck and note types it had, so its
    notes keep their review history.

    Args:
        title: Name for the remote deck, made unique if another deck has it.
        remote_deck: See ``_can_adopt``.
        other_tabs: See ``_connected_before``.
        extra: Further fields for ``create_deck_info``.

    Returns:
        The stored deck information.
    """
    key, gid = get_deck_id(url), extract_gid(url)
    plan = _plan_connection(col, url, title, remote_deck, other_tabs)
    remembered = _remembered_tabs(url)
    # Even if the deck is gone, its note types may have notes in another one.
    before = remembered.pop(plan.before_key, {})
    same = remembered.get(tab_key(key, gid))
    if same and _is_here(col, same):
        # This link led to another tab before, which keeps its deck. So this one has to go
        # by its own number.
        gid, same = before["sheet_gid"], None
    deck_id = int(plan.deck["id"] if plan.deck else col.decks.id(plan.deck_name))
    deck_name = col.decks.name(deck_id)

    old_name = before.get("remote_deck_name") or plan.remote_name
    kept = {name: before[name] for name in _KEPT if name in before}
    followed_gid = None
    if plan.before_key:
        # It may be another tab after all, so the user decides about its notes.
        kept["deletion_declined"] |= not plan.is_certain
        if plan.is_certain and not gid and not _was_named_here(before):
            # The link on another computer may name the tab, which tells more than this one.
            followed_gid = before["sheet_gid"]
        else:
            _move_marks(col, plan.before_key, tab_key(key, gid))
    info = create_deck_info(url, deck_id, deck_name, old_name)
    info |= {"sheet_gid": gid, "followed_gid": followed_gid, **kept, **extra}
    if same:
        add_knowledge(info, same)
    add_remote_deck(url, info, plan.before_key)
    link_local_deck(key, deck_id, deck_name)
    if old_name != plan.remote_name:
        _rename_remote_deck(col, url, plan.remote_name)
    return get_remote_decks()[key]


def _was_named_here(deck_info: dict[str, Any]) -> bool:
    """
    Checks whether the link of a disconnected tab named it. If not, only the marks tell its
    gid. If the user has a link that names no tab now, they have decided for the first one.
    """
    gid = extract_gid(deck_info["remote_deck_url"])
    return gid is not None and gid == deck_info["sheet_gid"]


def _move_marks(col: Any, before_key: str, tab: str) -> None:
    """Marks the note types of a disconnected tab as those of the one that goes on with it."""
    before = get_disconnected_decks()[before_key]
    ours = note_types_of_deck(col, before) - note_types_of_other_decks(before_key)
    move_marks(col, ours, tab)


def _marked_gid(
    marks: Marks,
    tab: str,
    note_type_ids: set[int],
    in_decks: Counter[int],
    anywhere: Counter[int],
) -> str | None:
    """
    Returns what the marks of these note types tell about the tab that the notes of a
    spreadsheet come from (see ``Marks.gid_of``).

    The notes in its decks count. If there are none, the user may have moved them.

    Args:
        tab: Any tab of the spreadsheet.
        in_decks, anywhere: The number of notes of each note type.
    """
    counts = anywhere if note_type_ids.isdisjoint(in_decks) else in_decks
    notes = {i: counts[i] for i in note_type_ids if counts[i]}
    return marks.gid_of(tab, notes or dict.fromkeys(note_type_ids, 1))


def _gids_to_use(
    col: Any, deck_key: str, deck_info: dict[str, Any]
) -> tuple[str | None, str | None]:
    """Returns the gid for ``gid_in_use``, and what ``_marked_gid`` tells."""
    ours = note_types_of_deck(col, deck_info) - note_types_of_other_decks(deck_key)
    in_decks = anki_ops.note_counts(col, own_area(col, deck_key))
    anywhere = anki_ops.note_counts(col)
    marked = _marked_gid(Marks(col), deck_key, ours, in_decks, anywhere)
    return deck_info["sheet_gid"] or marked or None, marked


def gid_in_use(col: Any, deck_key: str) -> str | None:
    """
    Returns the gid of the tab that a connected spreadsheet is synchronized with, or None if
    that is the first one.

    If the link here does not name the tab, the one on another computer may, which the marks
    of the note types tell. Both have the same notes, so they must use the same tab: each
    would delete the notes of rows that only the other tab has.
    """
    return _gids_to_use(col, deck_key, get_remote_decks()[deck_key])[0]


def choose_tab(col: Any, deck_key: str) -> str | None:
    """
    Returns ``gid_in_use``, and stores it for the synchronization that begins.

    If the last one used another tab, here or on another computer, the user decides before
    notes are deleted: they may be those of rows that only the former tab has.
    """
    info = get_remote_decks()[deck_key]
    gid, marked = _gids_to_use(col, deck_key, info)
    followed = None if info["sheet_gid"] else gid
    # Each synchronization with a link that names the tab marks the note types with it.
    if followed != info["followed_gid"] or (info["sheet_gid"] and marked == ""):
        add_debug_msg(f"{deck_key} goes on with another tab: {gid or 'the first one'}")
        update_deck_info(deck_key, followed_gid=followed, deletion_declined=True)
    return gid


def ensure_local_deck(
    col: Any, deck_key: str, remote_deck: RemoteDeck | None = None
) -> tuple[int, str, bool]:
    """
    Returns the local deck of a connected spreadsheet, recreating it if it was deleted.

    A deck the user renamed or moved is still the same deck: it is found by id, or else by
    the notes in it. After a restore, it may be another one than before.

    Args:
        remote_deck: See ``_can_adopt``.

    Returns:
        ``(deck_id, deck_name, was_created)``
    """
    if remote_deck and not local_deck(col, get_remote_decks()[deck_key]):
        _go_on_with_same_tab(col, deck_key, remote_deck)
    info = get_remote_decks()[deck_key]
    title = info["remote_deck_name"]
    deck = local_deck(col, info)
    if not deck:
        deck = _deck_with_notes_of(col, title, deck_key, remote_deck)
    if deck:
        name = deck["name"]
    else:
        name, deck = _choose_local_deck(col, title, deck_key, remote_deck)
    deck_id = int(deck["id"] if deck else col.decks.id(name))
    name = col.decks.name(deck_id)
    if not deck:
        add_debug_msg(f"Local deck created again: '{name}' ({deck_id})")
    link_local_deck(deck_key, deck_id, name)
    if remote_deck and _go_on_with_fitting_deck(col, deck_key, remote_deck):
        deck_id = local_deck_ids(col)[deck_key]
    return deck_id, col.decks.name(deck_id), deck is None


def _go_on_with_fitting_deck(col: Any, deck_key: str, remote_deck: RemoteDeck) -> bool:
    """
    Lets a connected spreadsheet go on with another deck than the present one, if the rows
    are rather those of that one now.

    If a spreadsheet has other questions than in a backup, a restore puts both decks next to
    each other, and cannot know which one is right: the backup may be from a computer that
    was ahead, or the user may have put the former rows back.

    Returns:
        Whether there is such a deck.
    """
    info = get_remote_decks()[deck_key]
    same_tab = _same_tab_with_other_link(col, info, remote_deck)
    fitting, others = None, set[int]()
    if same_tab:
        before = get_disconnected_decks()[same_tab]
        # A restore may have brought back a deck that the settings do not know.
        title, others = before["remote_deck_name"], _notes_of(col, before)
        fitting = local_deck(col, before)
        fitting = fitting or _deck_with_notes_of(col, title, same_tab, remote_deck)
    if not fitting:
        same_tab = None
        fitting, others = _deck_next_to(col, deck_key, info, remote_deck)
    if not fitting:
        return False
    evidence = _evidence(col, deck_key, info)
    # Without any notes, ``connect_deck`` has just decided whether it is the same tab.
    if same_tab and not evidence:
        return False
    present = evidence[0] if evidence else []
    if not remote_deck.is_rather_source_of(_questions_of(col, others), present):
        return False
    add_debug_msg(f"{deck_key} goes on with another deck: '{fitting['name']}'")
    _set_aside(col, deck_key)
    if same_tab:
        _go_on_with_same_tab(col, deck_key, remote_deck)
    link_local_deck(deck_key, int(fitting["id"]), col.decks.name(fitting["id"]))
    return True


def _deck_next_to(
    col: Any, deck_key: str, deck_info: dict[str, Any], remote_deck: RemoteDeck
) -> tuple[dict[str, Any] | None, set[int]]:
    """
    Returns a deck that a restore has put next to the present one of a spreadsheet, and its
    notes, if they come from there.

    If that was on another computer, only the note types tell. They have no mark, unless the
    other one goes on with this deck already. Then those of the present deck have lost
    theirs (see ``_set_aside``).
    """
    marks, foreign = Marks(col), foreign_notes(deck_info)
    if not (marks.restored or foreign):
        return None, set()  # Without a restore, there is nothing to look for.
    title, own_notes = deck_info["remote_deck_name"], _notes_of(col, deck_info)
    tab, area = _tab_of(deck_key), own_area(col, deck_key)
    marked = {*marks.of(tab), *marks.in_doubt(tab)}
    note_types = {*marks.restored}
    if not note_types.isdisjoint(anki_ops.note_type_ids_in_decks(col, area)):
        note_types |= marked
    restored = {*anki_ops.note_ids_of_types(col, note_types), *foreign}
    # The user may have moved one of both decks into the other one, or only the cards.
    present = own_notes.intersection(anki_ops.note_ids_in_decks(col, area))
    restored -= present

    def notes_in(deck: dict[str, Any]) -> set[int]:
        tree = anki_ops.deck_tree_ids(col, deck["id"])
        return restored.intersection(anki_ops.note_ids_in_decks(col, tree))

    def is_fitting(deck: dict[str, Any]) -> bool:
        notes, name = notes_in(deck), deck["name"]
        # The user may only have moved some subdecks of the present one there.
        is_another = notes.isdisjoint(own_notes)
        # Even if it has a card of the user's own, and the title was another one then, or the
        # user has renamed the deck.
        is_below_root = name.casefold().startswith(f"{naming.ROOT_DECK.casefold()}::")
        return (
            (is_another or _is_original_name(name, title))
            and _is_source_of(col, remote_deck, notes)
            and _can_adopt(
                col,
                deck,
                deck_key,
                title,
                remote_deck,
                ignored=present,
                has_known_name=is_below_root,
            )
        )

    # The link in the backup may be of the other kind, so the restored ones may have a mark.
    note_types |= marked

    students = {student for row in remote_deck.notes for student in row_students(row)}
    names = sorted(_main_decks_with(col, note_types, students))
    decks = [*filter(is_fitting, filter(None, map(col.decks.by_name, names)))]
    if not decks:
        return None, set()
    deck = _best_fitting(col, decks, note_types, remote_deck)
    return deck, notes_in(deck)


def _set_aside(col: Any, deck_key: str) -> None:
    """
    Lets a connected spreadsheet forget its local deck, before it goes on with a fitting one.
    The notes stay as they are, like those that a restore has put next to the present ones:
    the spreadsheet only goes on with them once their rows are back.
    """
    info = get_remote_decks()[deck_key]
    set_notes_aside(col, info, _notes_of(col, info))
    # Other profiles have decks of their own.
    remove_local_decks(info, {int(d["id"]) for d in existing_local_decks(col, info)})
    changed = ("local_deck_id", "other_deck_ids", "unclear_notes")
    update_deck_info(deck_key, **{name: info[name] for name in changed})


def _is_set_aside(col: Any, deck: dict[str, Any], deck_key: str) -> bool:
    """
    Checks whether all notes of the add-on in a deck are ``foreign_notes`` of a tab of this
    spreadsheet. Then its name is no proof that another tab has it.
    """
    foreign = {
        note_id
        for key, info in get_known_decks().items()
        if spreadsheet_of(key) == spreadsheet_of(deck_key)
        for note_id in foreign_notes(info)
    }
    tree = anki_ops.deck_tree_ids(col, deck["id"])
    notes = {*anki_ops.note_ids_of_types(col, anki_ops.add_on_note_type_ids(col))}
    notes.intersection_update(anki_ops.note_ids_in_decks(col, tree))
    return bool(notes) and notes <= foreign


def set_notes_aside(col: Any, deck_info: dict[str, Any], notes: set[int]) -> None:
    """
    Makes notes foreign for a tab that has another local deck now than the one they are in.
    The marks of their note types tell other computers.
    """
    for note_type_id in note_types_of_deck(col, deck_info):
        of_type = anki_ops.note_ids_of_types(col, [note_type_id])
        if of_type and notes.issuperset(of_type):
            remove_mark(col, note_type_id)
    add_foreign_notes(deck_info, notes)


def _same_tab_with_other_link(
    col: Any, deck_info: dict[str, Any], remote_deck: RemoteDeck
) -> str | None:
    """
    Returns the disconnected tab that is the same as the connected one under another link:
    one of them does not name the tab, and the notes come from it.
    """
    names_tab = deck_info["sheet_gid"] is not None
    for key, before in _remembered_tabs(deck_info["remote_deck_url"]).items():
        if names_tab != (before["sheet_gid"] is not None) and _may_be_from(
            col, remote_deck, key, before
        ):
            return key
    return None


def _go_on_with_same_tab(col: Any, deck_key: str, remote_deck: RemoteDeck) -> None:
    """
    Lets a connected spreadsheet have what a disconnected tab has, if that is the same one
    (see ``_same_tab_with_other_link``).

    That happens if a backup was restored, and the user had connected the spreadsheet again
    in the meantime.
    """
    info = get_remote_decks()[deck_key]
    key = _same_tab_with_other_link(col, info, remote_deck)
    if not key:
        return
    before = get_disconnected_decks()[key]
    url, title = info["remote_deck_url"], info["remote_deck_name"]
    add_knowledge(before, info)
    old_title = before["remote_deck_name"] or title
    kept = {name: before[name] for name in _KEPT}
    # It may be another tab after all, so the user decides about its notes.
    kept |= {"remote_deck_name": old_title, "deletion_declined": True}
    _move_marks(col, key, tab_in_use(deck_key, info))
    add_remote_deck(url, {**info, **kept}, key)
    if old_title != title:
        _rename_remote_deck(col, url, title)


def _never(*_: Any) -> bool:
    return False


def relink_local_decks(
    col: Any,
    certain: Mapping[str, int] = MappingProxyType({}),
    may_be_mixed: bool = False,
    is_replaced: Callable[[str, dict[str, Any]], bool] = _never,
) -> None:
    """
    Makes settings from a backup fit the collection: finds the local decks again, and
    corrects the note types (see ``check_note_types``).

    A deck that is not found is recreated by the next sync.

    Args:
        certain: The ids of those that are known already, by tab (see ``tab_key``).
        may_be_mixed: See ``_can_adopt``. A sync knows the content of the spreadsheet, so
            this is only for what cannot wait for it.
        is_replaced: Tells whether the name of a deck is no proof for a tab, because it has
            other notes than when the backup was made (see ``LaterNotes.have_replaced``).
    """
    apply_marks(col)
    keys = keys_by_tab(get_meta())
    for tab, deck_id in certain.items():
        link_local_deck(keys.pop(tab), deck_id, col.decks.name(deck_id))
    # A deck that both a connected spreadsheet and another one could have is the first's.
    for tab, key in reversed(keys.items()):
        # Read again, because each link may take a deck away from another one.
        info = get_known_decks()[key]
        deck = local_deck(col, info)
        if deck is None:
            # Another collection may have a deck of the user's own under this name.
            deck = col.decks.by_name(info["local_deck_name"])
            title = info["remote_deck_name"]
            if (
                not deck
                or is_replaced(tab, deck)
                or _is_set_aside(col, deck, key)
                or not _can_adopt(col, deck, key, title, may_be_mixed=may_be_mixed)
            ):
                continue
        link_local_deck(key, int(deck["id"]), deck["name"])
    check_note_types(col)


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


def check_note_types(col: Any) -> None:
    """
    Corrects which note types and decks belong to which spreadsheets, before anything takes
    those of another one for its own.

    First, the marks of the note types tell (see ``apply_marks``). The rest is what version
    3.0.3 stored. It registered the note types of all cards that were directly in a local
    deck. But the add-on only puts cards into subdecks, so the user had moved these there,
    maybe from the deck of another spreadsheet. If a note type belongs to the spreadsheet
    after all, the synchronization finds that out: its notes have the questions of the rows.
    """
    apply_marks(col)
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


def apply_marks(col: Any) -> None:
    """
    Corrects in the settings which note types and local decks belong to each spreadsheet,
    connected or not, as far as the marks of the note types tell.

    All that the add-on has put into a deck may be from another spreadsheet: the deck had
    become empty, and then that one was connected on another computer, whose settings do not
    know whose deck it is.
    """
    sources, meta = _Sources(col), get_meta()
    tabs = _register_marked(col, meta, sources)
    add_on = anki_ops.add_on_note_type_ids(col)
    for tab, info in decks_by_tab(meta).items():
        others = sources.marks.of_others(tabs[tab])
        ours = (add_on | {int(i) for i in info["note_types"]}) - others
        in_place = sources.notes[tab].in_place.keys()
        deck = local_deck(col, info)
        if deck and in_place & others and not in_place & ours:
            add_debug_msg(f"'{deck['name']}' belongs to another spreadsheet than {tab}")
            remove_local_decks(info, {int(deck["id"])})
    save_meta(meta)


class _Sources:
    """
    Tells for all spreadsheets which tab their notes come from. If the link of one does not
    name the tab, the one on another computer may (see ``gid_in_use``).
    """

    def __init__(self, col: Any) -> None:
        self.marks = Marks(col)
        self.notes = _notes_by_tab(col)
        self._anywhere = anki_ops.note_counts(col)

    def of(self, tab: str, note_type_ids: set[int]) -> str:
        """
        Args:
            tab: The one that the link leads to.
            note_type_ids: The note types that only this spreadsheet has.
        """
        if not tab.endswith("#"):
            return tab
        in_decks = self.notes[tab].moved + self.notes[tab].in_place
        gid = _marked_gid(self.marks, tab, note_type_ids, in_decks, self._anywhere)
        return tab_key(tab, gid)

    def of_remembered(self, tab: str, deck_info: dict[str, Any]) -> str:
        """Like ``of``, for a disconnected tab."""
        ids = {int(note_type_id) for note_type_id in deck_info["note_types"]}
        # If it was never synchronized here, only another computer put notes into its deck.
        return self.of(tab, ids or {*self.notes[tab].in_place})


def _register_marked(
    col: Any, meta: dict[str, Any], sources: _Sources
) -> dict[str, str]:
    """
    Corrects in the settings which note types belong to each spreadsheet.

    Returns:
        The tab that the notes of each one come from, by the tab that its link leads to.
    """
    decks, students = decks_by_tab(meta), known_students(meta["students"])
    connected = {tab_of(key, info) for key, info in meta["decks"].items()}
    tabs: dict[str, str] = {}
    # What the marks tell about one whose link names no tab depends on the note types of
    # the others. So it comes last.
    for tab in sorted(decks, key=lambda tab: tab.endswith("#")):
        info = decks[tab]
        of_others = {
            int(note_type_id)
            for other in decks.keys() - {tab}
            if spreadsheet_of(other) == spreadsheet_of(tab)
            for note_type_id in decks[other]["note_types"]
        }
        if tab in connected:
            ours = note_types_of_deck(col, info, students) - of_others
            tabs[tab] = sources.of(tab, ours)
        else:
            tabs[tab] = sources.of_remembered(tab, info)
        register_marked(info, tabs[tab], sources.marks, of_others)
    return tabs


def _is_synchronized_here(col: Any, deck_info: dict[str, Any]) -> bool:
    """
    Checks that this version has synchronized a spreadsheet, and not only in another profile
    of Anki (see ``set_local_deck``).
    """
    deck = local_deck(col, deck_info)
    is_same_profile = deck is not None and deck["id"] == deck_info["local_deck_id"]
    return is_same_profile and bool(deck_info["note_types_checked"])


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
