"""The decks in a backup: exporting them, and replacing the present ones with them.

Anki can only tell what is in a package by importing it. So a restore removes what the
backup is about, imports the package, and looks at the result. Whatever would be lost was
not in the package: then all is undone and done again, without touching those cards.
"""

from collections import Counter
from collections import defaultdict
from collections.abc import Container
from collections.abc import Iterable
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import Any
from typing import NamedTuple

from . import anki_ops
from . import naming
from .backup_settings import settings_to_restore
from .backup_settings import unite_tabs
from .backup_settings import with_other_tab
from .config_manager import decks_by_tab
from .config_manager import get_meta
from .config_manager import restore_meta
from .config_manager import set_tabs
from .config_manager import spreadsheet_of
from .config_manager import tab_of
from .decks import deck_owners
from .decks import existing_local_decks
from .decks import local_deck_ids
from .decks import relink_local_decks
from .note_types import known_students
from .note_types import note_type_kinds
from .note_types import note_type_owners
from .templates_and_definitions import identifier
from .templates_and_definitions import question

# What Anki stores of a deck that does not belong to its options and texts
_IDENTITY = ("id", "name", "mod", "usn")


class BackupError(Exception):
    """A backup could not be created or restored. The message is meant for the user."""


# =============================================================================
# WHAT A BACKUP IS ABOUT
# =============================================================================


def _root_tree(col: Any) -> list[int]:
    root = col.decks.by_name(naming.ROOT_DECK)
    return anki_ops.deck_tree_ids(col, root["id"]) if root else []


def covered_cards(col: Any, tabs: Container[str]) -> set[int]:
    """
    Returns the cards a backup is about.

    They are all cards below the root deck and, where the user moved the deck of one of
    these tabs somewhere else, the cards the add-on created in it. The others are the
    user's own.
    """
    area = [deck_id for deck_id, tab in deck_owners(col).items() if tab in tabs]
    ours = anki_ops.card_ids_in_decks(col, area, note_type_kinds(col))
    return {*anki_ops.card_ids_in_decks(col, _root_tree(col)), *ours}


def export_decks(col: Any, tabs: Container[str], path: Path) -> bool:
    """
    Exports the decks as an Anki package.

    Returns:
        False if there are no cards to export.
    """
    from anki.cards import CardId
    from anki.collection import CardIdsLimit
    from anki.collection import ExportAnkiPackageOptions

    card_ids = covered_cards(col, tabs)
    if not card_ids:
        return False
    col.export_anki_package(
        out_path=str(path),
        options=ExportAnkiPackageOptions(
            with_scheduling=True, with_deck_configs=True, with_media=True, legacy=False
        ),
        limit=CardIdsLimit([CardId(card_id) for card_id in card_ids]),
    )
    return True


# =============================================================================
# CARDS
# =============================================================================


class _Origin(NamedTuple):
    """What the add-on made a card from."""

    tab: str | None  # None if it is not known
    key: str  # of the note
    number: int  # of the card in the note


class _Card(NamedTuple):
    """A card the add-on made."""

    origin: _Origin
    question: str
    note_id: int
    guid: str
    is_at_home: bool  # in a deck of this tab, with a note type of this tab

    @property
    def content(self) -> tuple[str, str, int]:
        """What tells whether two cards are the same if the tab is not known."""
        return self.origin.key, self.question, self.origin.number


def _cards_by_id(col: Any, prefixes: tuple[str, ...]) -> dict[int, _Card]:
    """
    Returns the cards the add-on made.

    Args:
        prefixes: How the keys of their notes start (see ``naming.key_prefix``). The user
            may have made notes with the same note types by hand.
    """
    tabs_of_type = defaultdict(set)
    for known_tab, info in decks_by_tab(get_meta()).items():
        for note_type_id in info["note_types"]:
            tabs_of_type[int(note_type_id)].add(known_tab)
    owners = deck_owners(col)

    def tab_of_card(tabs: set[str], owner: str | None) -> str | None:
        # The user may have moved a card into the deck of another spreadsheet.
        if len(tabs) == 1:
            return next(iter(tabs))
        return owner if not tabs or owner in tabs else None

    query = (
        "select c.id, case c.odid when 0 then c.did else c.odid end, c.ord,"
        " n.id, n.guid, n.flds from cards c join notes n on n.id = c.nid where n.mid = ?"
    )
    found = {}
    for note_type_id in note_type_kinds(col):
        fields = [field["name"] for field in col.models.get(note_type_id)["flds"]]
        tabs = tabs_of_type[note_type_id]
        rows = col.db.execute(query, note_type_id)
        for card_id, deck_id, number, note_id, guid, values in rows:
            texts = dict(zip(fields, values.split("\x1f"), strict=True))
            key = texts.get(identifier, "").strip()
            if not naming.folded(key).startswith(prefixes):
                continue
            owner = owners.get(deck_id)
            tab = tab_of_card(tabs, owner)
            is_at_home = owner == tab and tab in tabs
            origin = _Origin(tab, key, number)
            text = texts.get(question, "")
            found[card_id] = _Card(origin, text, note_id, guid, is_at_home)
    return found


def _contents(col: Any, note_ids: Iterable[int]) -> set[tuple[str, ...]]:
    """Returns the keys of notes with their questions."""
    return set(anki_ops.field_values(col, note_ids, identifier, question))


# =============================================================================
# IMPORTING
# =============================================================================


class _ImportFailed(BackupError):
    """Anki could not import the decks, or not without damage."""

    def __init__(self, reason: object) -> None:
        super().__init__(
            f"The decks in the backup cannot be imported. It may be damaged.\n\n{reason}"
        )


def _import_decks(col: Any, path: str, merge_note_types: bool) -> set[int]:
    """
    Imports an Anki package.

    Args:
        merge_note_types: Adapt the note types that changed since the backup, for example
            because the user added a field. Otherwise Anki adds those of the backup under
            another name, and leaves notes alone that have another note type now.

    Returns:
        The ids of all notes in the package, also of those that Anki left alone.

    Raises:
        _ImportFailed: What was changed has to be undone.
    """
    from anki.collection import ImportAnkiPackageOptions
    from anki.collection import ImportAnkiPackageRequest
    from anki.import_export_pb2 import IMPORT_ANKI_PACKAGE_UPDATE_CONDITION_IF_NEWER

    options = ImportAnkiPackageOptions(
        merge_notetypes=merge_note_types,
        update_notes=IMPORT_ANKI_PACKAGE_UPDATE_CONDITION_IF_NEWER,
        with_scheduling=True,
        with_deck_configs=True,
    )
    request = ImportAnkiPackageRequest(package_path=path, options=options)
    before = dict(col.db.all("select id, mid from notes"))
    try:
        log = col.import_anki_package(request).log
    except Exception as e:
        raise _ImportFailed(e) from e
    after = dict(col.db.all("select id, mid from notes"))
    if any(after.get(note) != note_type for note, note_type in before.items()):
        # Anki makes one note type of both, with the fields and cards of each of them.
        raise _ImportFailed("Some notes would get another note type.")
    anki_ops.reread_note_types(col)
    entries = (*log.new, *log.updated, *log.duplicate, *log.conflicting)
    return {entry.id.nid for entry in entries}


def _expect_content_for(col: Any, card_ids: set[int]) -> None:
    """
    Lets a package replace the content of the notes these cards belong to, if they stay
    because of another card.

    Anki only does so if the note in the package was changed later. So these get a time
    before all others, and the rest of the user's notes is not touched.
    """
    notes = {
        (note_id,)
        for card_id, note_id in col.db.all("select id, nid from cards")
        if card_id in card_ids
    }
    col.db.executemany("update notes set mod = -mod where id = ?", list(notes))


def _keep_other_content(col: Any) -> None:
    """Puts back the time of those notes that were not in the package."""
    col.db.execute("update notes set mod = -mod where mod < 0")


def _give_new_guids(col: Any, note_ids: Iterable[int]) -> None:
    """
    Lets a package add other notes next to these. Anki takes a note with the same guid for
    the same one, whatever it contains now.
    """
    from anki.utils import guid64

    notes = [col.get_note(note_id) for note_id in note_ids]
    for note in notes:
        note.guid = guid64()
    col.update_notes(notes)


# =============================================================================
# DECKS
# =============================================================================


@dataclass(frozen=True)
class _Displaced:
    """A deck that has another name as long as a package is imported."""

    deck_id: int
    parent_id: int | None  # the closest deck above that gets another name, too
    name: str  # what follows the name of that one, or the whole name
    is_users: bool


def _parents(name: str) -> list[str]:
    """Returns the names of all decks above a deck, the closest one first."""
    levels = name.split("::")
    return ["::".join(levels[:count]) for count in range(len(levels) - 1, 0, -1)]


def _in_the_way(
    col: Any, names: Iterable[str], own: Container[int]
) -> list[dict[str, Any]]:
    """
    Returns the decks into which Anki would import the decks with these names, although they
    are others: those with the same name, and filtered ones, which cannot have subdecks.
    """
    taken = {name.casefold() for name in names}
    above = {parent for name in taken for parent in _parents(name)}
    return [
        deck
        for deck in col.decks.all()
        if int(deck["id"]) not in own
        and deck["name"].casefold() in (taken | above if deck["dyn"] else taken)
    ]


def _give_names_of_backup(
    col: Any,
    names: dict[str, str],
    local_decks: dict[str, list[int]],
    owned: Container[int],
) -> list[_Displaced]:
    """
    Gives the local decks the names they have in the backup. Anki goes by the name, and puts
    the cards into the deck that has it.

    Args:
        names: These names, by tab.
        local_decks: The decks of each tab.
        owned: All decks that belong to a spreadsheet.

    Returns:
        Other decks with such a name. For the time being, they have another one.
    """
    own: dict[int, str] = {}
    for tab, name in names.items():
        ids = [i for i in local_decks[tab] if anki_ops.own_deck(col, i)]
        # If there are several, the one that is called so already
        ids.sort(key=lambda i: col.decks.name(i).casefold() != name.casefold())
        own.update(dict.fromkeys(ids[:1], name))
    others = _in_the_way(col, names.values(), own)
    now = {deck_id: col.decks.name(deck_id) for deck_id in own}
    now |= {int(deck["id"]): deck["name"] for deck in others}
    displaced = [_displaced(deck, now, owned) for deck in others]
    # All of them first get names that nothing in the package has, ...
    for number, deck_id in enumerate(now):
        col.decks.rename(deck_id, f"{naming.ROOT_DECK} restore {number}")
    # ... so that no name is taken. Anki creates missing parents, so they come first.
    for deck_id in sorted(own, key=lambda deck_id: own[deck_id].count("::")):
        col.decks.rename(deck_id, own[deck_id])
    return displaced


def _displaced(
    deck: dict[str, Any], names: dict[int, str], owned: Container[int]
) -> _Displaced:
    """
    Args:
        names: The present names of all decks that get another one.
        owned: See ``_give_names_of_backup``.
    """
    by_name = {name.casefold(): deck_id for deck_id, name in names.items()}
    name, parent_id = deck["name"], None
    for parent in _parents(name):
        if parent_id := by_name.get(parent.casefold()):
            name = name[len(parent) + 2 :]
            break
    is_users = not deck["dyn"] and int(deck["id"]) not in owned
    return _Displaced(int(deck["id"]), parent_id, name, is_users)


def _give_names_back(col: Any, displaced: list[_Displaced]) -> None:
    """
    Ends what ``_give_names_of_backup`` began.

    If a name is taken, one of both decks gets a number: the restored one if the other is the
    user's own, and else the other one.
    """

    def free_name(name: str) -> str:
        number = 2
        while col.decks.by_name(f"{name}_{number}"):
            number += 1
        return f"{name}_{number}"

    for deck in displaced:
        name = deck.name
        if deck.parent_id:
            name = f"{col.decks.name(deck.parent_id)}::{name}"
        restored = col.decks.by_name(name)
        if restored and deck.is_users:
            col.decks.rename(restored["id"], free_name(name))
        col.decks.rename(
            deck.deck_id, free_name(name) if restored and not deck.is_users else name
        )


def _put_options_back(col: Any, decks: Iterable[dict[str, Any]]) -> None:
    """
    Gives decks the options and texts they had before a package was imported.

    A package also contains the decks above those with cards, and Anki takes over everything
    from there. But they are the user's own.
    """
    present = {deck["id"]: deck for deck in col.decks.all()}
    for before in decks:
        deck = present.get(before["id"])
        wanted = {key: before[key] for key in before if key not in _IDENTITY}
        if deck and any(deck.get(key) != value for key, value in wanted.items()):
            col.decks.update_dict({**deck, **wanted})


# =============================================================================
# REPLACING
# =============================================================================


@dataclass(frozen=True)
class _Plan:
    """What a restore has to replace. Found out before anything changes."""

    settings: dict[str, Any]
    names: dict[str, str]  # of the local decks in the backup, by tab
    local_decks: dict[str, list[int]]  # those of these tabs now
    decks: set[int]  # the same, with their subdecks
    owned: set[int]  # all decks that belong to any spreadsheet
    other_decks: list[dict[str, Any]]  # that the backup is not about
    cards: set[int]  # that are replaced
    known: dict[int, _Card]  # see ``_cards_by_id``
    # Those the add-on has created since the backup, unless they are from other tabs
    later_cards: set[int]
    new_cards: set[int]  # Those of them the next synchronization creates again
    prefixes: tuple[str, ...]  # of the keys of all known students
    # The notes of tabs that the backup does not know, by guid
    later_notes: dict[str, int]
    # The content of tabs that may be the same as one in the backup: ``{(old, new): …}``
    look_alikes: dict[tuple[str, str], set[tuple[str, ...]]]


class _NotInBackup(BackupError):
    """Cards would be lost that are not in the backup, or not as what they are now."""

    def __init__(self, card_ids: set[int], notes_of_others: set[int]) -> None:
        super().__init__(
            f"Nothing was restored, because {len(card_ids)} card(s) that are not in the "
            "backup would be lost."
        )
        self.card_ids = card_ids
        self.notes_of_others = notes_of_others


class _SameTab(Exception):
    """A tab in the backup turned out to be one that the present settings know, too."""

    def __init__(self, old: str, new: str) -> None:
        super().__init__(old, new)
        self.old = old
        self.new = new


def _prefixes(*settings: dict[str, Any]) -> tuple[str, ...]:
    """Returns how the keys of all students start that occur in these settings."""
    students: set[str] = set()
    for meta in settings:
        students.update(known_students(meta["students"]))
        for info in decks_by_tab(meta).values():
            owners = note_type_owners(info).values()
            students.update(student for student, _ in owners if student)
    return tuple(map(naming.key_prefix, students))


def _names_in_backup(stored: dict[str, Any]) -> dict[str, str]:
    """Returns the names of the local decks that existed, by tab. None occurs twice."""
    existing = {
        tab: info["local_deck_name"]
        for tab, info in decks_by_tab(stored).items()
        if info["local_deck_id"] and info["local_deck_name"]
    }
    # The connected ones are last, so they win.
    tabs = {name.casefold(): tab for tab, name in existing.items()}
    return {tab: existing[tab] for tab in tabs.values()}


def _look_alikes(
    col: Any,
    local_decks: dict[str, list[int]],
    cards: dict[int, _Card],
    stored: dict[str, Any],
) -> dict[tuple[str, str], set[tuple[str, ...]]]:
    """
    Returns the tabs that may be the same as one in the backup, with their content: one of
    both links did not name the tab, and the one in the backup has no deck any more.
    """
    now, then = decks_by_tab(get_meta()), decks_by_tab(stored)
    notes = defaultdict(set)
    for card in cards.values():
        notes[card.origin.tab].add(card.note_id)
    return {
        (old, new): _contents(col, notes[new])
        for old, deck_ids in local_decks.items()
        for new in now.keys() - then.keys()
        if spreadsheet_of(old) == spreadsheet_of(new)
        and (then[old]["sheet_gid"] is None) != (now[new]["sheet_gid"] is None)
        and not deck_ids
    }


def _later_cards(
    cards: dict[int, _Card], tabs: Container[str], created: float | None
) -> set[int]:
    """
    Returns the cards the add-on has created after a certain time, for one of these tabs or
    one that is not known.
    """
    if created is None:
        return set()
    # The id of a card is the time when it was created, in milliseconds.
    return {
        card_id
        for card_id, card in cards.items()
        if card_id > created * 1000
        and (card.origin.tab is None or card.origin.tab in tabs)
    }


def _notes_of_other_tabs(
    cards: dict[int, _Card], tabs: Container[str]
) -> dict[str, int]:
    """Returns the notes of tabs that are none of these, by guid."""
    known = [card for card in cards.values() if card.origin.tab]
    of_these = {card.note_id for card in known if card.origin.tab in tabs}
    others = (card for card in known if card.note_id not in of_these)
    return {card.guid: card.note_id for card in others}


def _plan(col: Any, stored: dict[str, Any], created: float | None) -> _Plan:
    present = get_meta()
    now, then = decks_by_tab(present), decks_by_tab(stored)
    names = _names_in_backup(stored)
    local_decks = {
        tab: [int(deck["id"]) for deck in existing_local_decks(col, now[tab])]
        for tab in names
    }
    owners = deck_owners(col)
    decks = {deck_id for deck_id, tab in owners.items() if tab in then}
    replaced = decks.union(set(_root_tree(col)) - owners.keys())
    prefixes = _prefixes(present, stored)
    cards = _cards_by_id(col, prefixes)
    later_cards = _later_cards(cards, then, created)
    connected = {tab_of(key, info) for key, info in stored["decks"].items()}
    new_cards = {
        card_id
        for card_id in later_cards
        if cards[card_id].is_at_home
        and cards[card_id].origin.tab in connected.intersection(names)
    }
    return _Plan(
        settings=settings_to_restore(present, stored, with_decks=True),
        names=names,
        local_decks=local_decks,
        decks=decks,
        owned={*owners},
        other_decks=[d for d in col.decks.all() if int(d["id"]) not in replaced],
        cards=covered_cards(col, then),
        known=cards,
        later_cards=later_cards,
        new_cards=new_cards,
        prefixes=prefixes,
        later_notes=_notes_of_other_tabs(cards, then),
        look_alikes=_look_alikes(col, local_decks, cards, stored),
    )


def _replace_everything(
    col: Any,
    plan: _Plan,
    tabs: dict[str, str | None],
    package: str,
    keep: set[int],
    notes_of_others: set[int],
    merge_note_types: bool,
) -> None:
    """
    Replaces decks and settings. Only complete if nothing is raised.

    Args:
        tabs: See ``replace_decks``.
        package: Path of the Anki package in the backup.
        keep: Cards that are left alone, because they are not in the backup.
        notes_of_others: Notes that belong to a spreadsheet the backup does not know, while
            it has them as notes of another one.
        merge_note_types: See ``_import_decks``.

    Raises:
        _NotInBackup: There are more of them.
        _ImportFailed: It may work without merging the note types.
        _SameTab: It has to start again with other settings.
    """
    _give_new_guids(col, notes_of_others)
    _expect_content_for(col, plan.cards)
    # Anki only restores the review history of a card that does not exist.
    col.remove_cards_and_orphaned_notes(list(plan.cards - keep))
    decks_of_others = plan.owned - plan.decks
    anki_ops.remove_decks(col, set(_root_tree(col)) - decks_of_others, keep)
    displaced = _give_names_of_backup(col, plan.names, plan.local_decks, plan.owned)
    others = set(col.db.list("select id from cards"))
    in_package = _import_decks(col, package, merge_note_types)
    _keep_other_content(col)
    # Those that had no cards are not in the package, so they are created here.
    found = {tab: int(col.decks.id(name)) for tab, name in plan.names.items()}
    _give_names_back(col, displaced)
    _put_options_back(col, plan.other_decks)
    _look_for_same_tab(col, plan, found)

    restore_meta(plan.settings)
    relink_local_decks(col, found)
    # Those that were renamed since the backup are empty now.
    left = [deck_id for deck_id in plan.decks if anki_ops.own_deck(col, deck_id)]
    anki_ops.remove_empty_decks(col, left, keep=local_deck_ids(col).values())

    lost = _lost_cards(col, plan, others, in_package)
    guids = dict(col.db.all("select id, guid from notes"))
    in_backup = {guids.get(note_id) for note_id in in_package}
    claimed = {i for guid, i in plan.later_notes.items() if guid in in_backup}
    if lost or claimed - notes_of_others:
        raise _NotInBackup(lost, claimed)
    set_tabs(tabs)


def _look_for_same_tab(col: Any, plan: _Plan, found: dict[str, int]) -> None:
    """Compares the ``look_alikes`` with the restored decks."""
    for (old, new), present in plan.look_alikes.items():
        tree = anki_ops.deck_tree_ids(col, found[old])
        restored = _contents(col, anki_ops.note_ids_in_decks(col, tree))
        common = len(present & restored)
        if common and 2 * common >= min(len(present), len(restored)):
            raise _SameTab(old, new)


def _lost_cards(
    col: Any, plan: _Plan, others: set[int], in_package: set[int]
) -> set[int]:
    """
    Returns the cards that were replaced, although the backup does not have them.

    A restore is often meant to get rid of what the add-on has created since then, and the
    next synchronization creates it again. So that does not count.

    Args:
        others: The cards that existed before the import.
        in_package: The notes in the package.
    """
    present = set(col.db.list("select id from cards"))
    now = _cards_by_id(col, plan.prefixes)

    def is_same(card_id: int) -> bool:
        both = (cards.get(card_id) for cards in (plan.known, now))
        # It may have been made for another spreadsheet that had this deck then.
        return len({card.origin.tab for card in both if card} - {None}) < 2

    same = {card_id for card_id in plan.cards & present if is_same(card_id)}
    # Decks that were created again, or on another computer, have cards with other ids.
    # Each of them stands for one card only: there may be copies, and not all in the backup.
    restored = Counter(now[i].origin for i in present - others - same if i in now)
    lost = plan.cards - same
    missing = {
        card_id: plan.known[card_id]
        for card_id in sorted(lost & plan.known.keys())
        if plan.known[card_id].origin.tab
    }

    def is_unlikely(card_id: int) -> tuple[bool, bool]:
        """If there are copies, those the user has somewhere else are more likely older."""
        return card_id not in plan.new_cards, not missing[card_id].is_at_home

    for card_id in sorted(missing, key=is_unlikely):
        origin = missing[card_id].origin
        if restored[origin]:
            restored[origin] -= 1
            lost.remove(card_id)
    # Version 3.0.3 lost track of some notes, and made them again. The backup has the older
    # ones, but in decks and with note types that do not tell where they are from.
    tabs = defaultdict(set)
    for card in now.values():
        if card.note_id in in_package:
            tabs[card.content].add(card.origin.tab)

    def is_copy(card: _Card) -> bool:
        # Two spreadsheets may have the same row.
        tab = card.origin.tab
        return any(tab is None or other in (tab, None) for other in tabs[card.content])

    copies = {i for i in lost & plan.later_cards if is_copy(plan.known[i])}
    return lost - plan.new_cards - copies


def replace_decks(
    col: Any,
    stored: dict[str, Any],
    tabs: dict[str, str | None],
    created: float | None,
    package: str,
) -> int:
    """
    Replaces decks and settings. If something is raised, the decks are as before.

    A backup does not always have every card that existed when it was made: older versions
    left out those that were in a filtered deck, or in a deck outside of the root deck.
    And the user may have added cards of their own since. All of these stay.

    Args:
        stored: The settings in the backup. The present ones must know all of its decks
            (see ``backup_settings.learn_decks``).
        tabs: Which tab of each spreadsheet was connected, by deck key. ``stored`` may
            have another one that turned out to be the same (see ``with_present_tabs``).
        created: When the backup was made.
        package: Path of the Anki package in the backup.

    Returns:
        Number of cards that stayed.
    """
    present = get_meta()
    plan = _plan(col, stored, created)
    keep: set[int] = set()
    notes_of_others: set[int] = set()
    merge = True
    try:
        while True:
            try:
                col.db.transact(
                    partial(
                        _replace_everything,
                        col,
                        plan,
                        tabs,
                        package,
                        keep,
                        notes_of_others,
                        merge,
                    )
                )
                return len(keep)
            except _NotInBackup as e:
                # Only the import could tell what is in the package.
                if e.card_ids <= keep and e.notes_of_others <= notes_of_others:
                    raise
                keep.update(e.card_ids)
                notes_of_others.update(e.notes_of_others)
            except _ImportFailed:
                # A note that stays has another note type than in the backup, for example
                # because its question became a cloze. Anki cannot merge the two.
                if not merge:
                    raise
                merge = False
            finally:
                anki_ops.reread_note_types(col)
    except _SameTab as e:
        unite_tabs(present, e.old, e.new)
        restore_meta(present)
        stored = with_other_tab(stored, e.old, e.new)
        return replace_decks(col, stored, tabs, created, package)
    finally:
        # "Undo" would only bring back the decks, without the settings they belong to.
        anki_ops.forget_undo_history(col)
