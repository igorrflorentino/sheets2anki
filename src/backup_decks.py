"""The decks in a backup: exporting them, and replacing the present ones with them.

Anki can only tell what is in a package by importing it. So a restore removes what the
backup is about, imports the package, and looks at the result. Whatever would be lost was
not in the package: then all is undone and done again, without touching those cards.
"""

import copy
import re
from collections import defaultdict
from collections.abc import Container
from collections.abc import Iterable
from collections.abc import Mapping
from dataclasses import dataclass
from dataclasses import field
from functools import cache
from functools import partial
from itertools import count
from pathlib import Path
from typing import Any
from typing import NamedTuple

from . import anki_ops
from . import naming
from .backup_import import BackupError
from .backup_import import Imported
from .backup_import import ImportFailed
from .backup_import import Twin
from .backup_import import generate_missing_cards
from .backup_import import give_new_guids
from .backup_import import import_next_to
from .backup_settings import go_back_to_deck
from .backup_settings import settings_to_restore
from .backup_settings import unite_tabs
from .backup_settings import with_united_tab
from .backup_settings import without_notes
from .config_manager import ANY_NOTE_TYPE
from .config_manager import add_foreign_notes
from .config_manager import decks_by_tab
from .config_manager import foreign_notes
from .config_manager import get_meta
from .config_manager import local_deck_candidates
from .config_manager import remove_local_decks
from .config_manager import restore_meta
from .config_manager import save_meta
from .config_manager import spreadsheet_of
from .config_manager import tab_in_use
from .config_manager import tab_of
from .config_manager import unclear_notes
from .config_manager import was_never_synchronized
from .decks import deck_owners
from .decks import existing_local_decks
from .decks import local_deck
from .decks import local_deck_ids
from .decks import main_deck_name
from .decks import relink_local_decks
from .decks import set_notes_aside
from .later_notes import LaterNotes
from .note_sync import is_managed_tag
from .note_type_marks import Mark
from .note_type_marks import Marks
from .note_type_marks import flag_restored
from .note_type_marks import remove_later_marks
from .note_type_marks import remove_wrong_marks
from .note_type_marks import with_other_tabs
from .note_types import added_card_types
from .note_types import known_students
from .note_types import note_type_kinds
from .note_types import note_type_owners
from .remote_deck import FEW_NOTES
from .remote_deck import comparable
from .remote_deck import is_almost_none
from .templates_and_definitions import DEFAULT_STUDENT
from .templates_and_definitions import KEPT_TAG
from .templates_and_definitions import identifier
from .templates_and_definitions import question
from .templates_and_definitions import sanity_check

# What Anki stores of a deck that does not belong to its options and texts
_IDENTITY = ("id", "name", "mod", "usn")
# Whether its subdecks are hidden in the list of decks, and in the Browser
_LOOK = ("collapsed", "browserCollapsed")
# HTML tags around a question that only change its look, and punctuation at its end. The
# questions have no spaces (see ``comparable``).
_TAG = (
    r"</?(?:b|big|br|center|div|em|font|h\d|i|p|small|span|strong|u)"
    r"(?:(?:align|class|color|dir|face|id|lang|size|style)=[^>]*)?/?>"
)
_DECORATION = re.compile(rf"^(?:{_TAG})+|(?:{_TAG}|[.:?])+$", re.IGNORECASE)


# =============================================================================
# WHAT A BACKUP IS ABOUT
# =============================================================================


def _root_tree(col: Any) -> list[int]:
    root = col.decks.by_name(naming.ROOT_DECK)
    return anki_ops.deck_tree_ids(col, root["id"]) if root else []


def _decks_of(col: Any, tabs: Container[str]) -> set[int]:
    """Returns the local decks of these tabs, with their subdecks."""
    return {deck_id for deck_id, tab in deck_owners(col).items() if tab in tabs}


def _covered_cards(col: Any, decks: Iterable[int]) -> set[int]:
    """
    Returns the cards a restore replaces.

    They are all cards below the root deck and, where the user moved one of these local
    decks somewhere else, the cards the add-on created in it. The others are the user's own.
    """
    ours = anki_ops.card_ids_in_decks(col, decks, note_type_kinds(col))
    return {*anki_ops.card_ids_in_decks(col, _root_tree(col)), *ours}


def export_decks(col: Any, tabs: Container[str], path: Path) -> bool:
    """
    Exports the decks as an Anki package, and the cards that are in other decks: the user
    moved them there, or the deck of a tab that has another one now (see
    ``decks.ensure_local_deck``). A restore only adds these if they do not exist any more.

    Returns:
        False if there are no cards to export.
    """
    from anki.cards import CardId
    from anki.collection import CardIdsLimit
    from anki.collection import ExportAnkiPackageOptions

    known = _cards_by_id(col, _prefixes(get_meta()))
    card_ids = _covered_cards(col, _decks_of(col, tabs))
    card_ids.update(
        card_id
        for card_id, card in known.items()
        if card.certain_tab in tabs or card.is_foreign
    )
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

    # None if it is not known. If only the mark of the note type tells that it is from none
    # of those in the settings, this is no key of a tab (see ``Marks.of_unknown``).
    tab: str | None
    key: str  # of the note
    number: int | str  # of the cloze, or the name of a card type that the user added


class _Card(NamedTuple):
    """A card the add-on made."""

    origin: _Origin
    question: str  # as ``comparable`` returns it
    fields: list[str]  # the names of those of its note
    values: str  # what Anki stores for them
    tags: frozenset[str]
    note_id: int
    guid: str
    is_certain: bool  # There is no doubt that it is from this tab.
    is_at_home: bool  # in a deck of this tab, with a note type of this tab
    is_foreign: bool  # The tab is not known, but one it is not from is.
    note_type_id: int
    deck_id: int  # of the deck it belongs to

    @property
    def certain_tab(self) -> str | None:
        return self.origin.tab if self.is_certain else None

    @property
    def is_kept(self) -> bool:
        """The user refused to delete it after its row was gone."""
        return KEPT_TAG in self.tags

    def is_unchanged_copy(self, original: "_Card") -> bool:
        """
        Checks whether the note has nothing that another one of the same row lacks: no other
        text, and no tag of the user.

        It does not matter if only one of both has a text in SANITY CHECK: versions up to
        3.1.0 ignored this column of the template, so the notes in their backups lack it.
        """

        def texts(card: _Card) -> dict[str, str]:
            texts = anki_ops.texts_by_field(card.fields, card.values)
            return {n: comparable(text) for n, text in texts.items() if text.strip()}

        mine, others = texts(self), texts(original)
        if sanity_check not in mine.keys() & others.keys():
            mine.pop(sanity_check, None)
            others.pop(sanity_check, None)
        tags = {tag for tag in self.tags - original.tags if not is_managed_tag(tag)}
        return not tags - {"leech"} and mine == others

    @property
    def content(self) -> tuple[str, str, int | str]:
        """What tells whether two cards are the same if the tab is not known."""
        return self.origin.key, self.question, self.origin.number

    @property
    def row(self) -> tuple[str, str]:
        """What tells whether notes come from the same spreadsheet."""
        return self.origin.key, self.question


class _KnownTabs:
    """What the settings and the marks tell about the tabs that the cards are from."""

    def __init__(self, col: Any) -> None:
        tabs = decks_by_tab(get_meta())
        self._others = Marks(col).of_unknown(tabs)
        self._decks = deck_owners(col, in_use=True)
        self._unclear: dict[str, set[int]] = {}
        self._examined: dict[str, set[str]] = {}
        self._of_type: dict[int, set[str]] = defaultdict(set)
        self.foreign_notes: set[int] = set()
        for tab, info in tabs.items():
            self._unclear[tab] = unclear_notes(info)
            self._examined[tab] = info["unclear_notes"].keys() - {ANY_NOTE_TYPE}
            self.foreign_notes |= foreign_notes(info)
            for note_type_id in info["note_types"]:
                self._of_type[int(note_type_id)].add(tab)

    def of_type(self, note_type_id: int) -> set[str]:
        return self._of_type[note_type_id]

    def of_card(
        self, note_type_id: int, deck_id: int, note_id: int
    ) -> tuple[str | None, bool]:
        """
        Returns the tab a card is from, if it is known, and whether that is certain: version
        3.0.3 forgot spreadsheets, and gave their decks and note types to others.
        """
        if other := self._others.get(note_type_id):
            return other, True
        tabs, tab = self._of_type[note_type_id], self._decks.get(deck_id)
        is_certain = tab in tabs
        if tabs and not is_certain:
            # The user may have moved it into the deck of another spreadsheet.
            tab = next(iter(tabs)) if len(tabs) == 1 else None
        if not tab or note_id in self._unclear[tab]:
            return None, False
        # A synchronization examines the notes in other decks that have a note type of the
        # tab, and registers the note types of all its notes in the local deck.
        examined = self._examined[tab]
        is_certain |= str(note_type_id) in examined if tabs else not examined
        return tab, is_certain


def _cards_by_id(col: Any, prefixes: tuple[str, ...]) -> dict[int, _Card]:
    """
    Returns the cards the add-on made.

    Args:
        prefixes: How the keys of their notes start (see ``naming.key_prefix``). The user
            may have made notes with the same note types by hand.
    """
    known = _KnownTabs(col)
    owners = deck_owners(col)
    query = (
        "select c.id, case c.odid when 0 then c.did else c.odid end, c.ord,"
        " n.id, n.guid, n.flds, n.tags"
        " from cards c join notes n on n.id = c.nid where n.mid = ?"
    )
    found = {}
    for note_type_id, kind in note_type_kinds(col).items():
        note_type = col.models.get(note_type_id)
        fields = [field["name"] for field in note_type["flds"]]
        added = added_card_types(note_type, kind)
        tabs = known.of_type(note_type_id)
        rows = col.db.execute(query, note_type_id)
        for card_id, deck_id, number, note_id, guid, values, tags in rows:
            texts = anki_ops.texts_by_field(fields, values)
            key = texts.get(identifier, "").strip()
            if not naming.folded(key).startswith(prefixes):
                continue
            tab, is_certain = known.of_card(note_type_id, deck_id, note_id)
            found[card_id] = _Card(
                origin=_Origin(
                    tab, key, added.get(number, number if note_type["type"] else 0)
                ),
                question=comparable(texts.get(question, "")),
                fields=fields,
                values=values,
                tags=frozenset(tags.casefold().split()),
                note_id=note_id,
                guid=guid,
                is_certain=is_certain,
                is_at_home=owners.get(deck_id) == tab and tab in tabs,
                is_foreign=tab is None and note_id in known.foreign_notes,
                note_type_id=note_type_id,
                deck_id=deck_id,
            )
    return found


def _guids(col: Any, note_ids: Container[int]) -> set[str]:
    """Returns the guids of some notes."""
    all_guids = col.db.all("select id, guid from notes")
    return {guid for note_id, guid in all_guids if note_id in note_ids}


def _contents(col: Any, note_ids: Iterable[int]) -> set[tuple[str, str]]:
    """Returns the keys of notes with their questions."""
    values = anki_ops.field_values(col, note_ids, identifier, question)
    return {(key, comparable(text)) for key, text in values}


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
    col: Any, names: Iterable[str], own: Container[int], others: Container[int]
) -> list[dict[str, Any]]:
    """
    Returns the decks into which Anki would import the decks with these names, although they
    are others: those with the same name, and filtered ones, which cannot have subdecks.

    Args:
        own: The decks that get these names.
        others: Decks that are among them in any case.
    """
    taken = {name.casefold() for name in names}
    above = {parent for name in taken for parent in _parents(name)}

    def is_one(deck: dict[str, Any]) -> bool:
        if int(deck["id"]) in own:
            return False
        is_taken = deck["name"].casefold() in (taken | above if deck["dyn"] else taken)
        return is_taken or int(deck["id"]) in others

    return [deck for deck in col.decks.all() if is_one(deck)]


def _decks_that_go_on(
    col: Any,
    names: dict[str, str],
    local_decks: dict[str, list[int]],
    doomed: Container[int],
) -> dict[int, str]:
    """
    Returns the local decks that get the cards from the backup, with their names in it.

    They keep their ids: that is how the settings of other computers with this collection
    know them. If a tab has several, it is the one in use. But if another one has the right
    name already, and stays in any case, that is where the user has cards of their own.

    Args:
        names, local_decks: See ``_Plan``.
        doomed: The decks that would not stay.
    """
    found = {}
    for tab, name in names.items():
        decks = local_decks[tab]
        staying = (
            deck_id
            for deck_id in decks
            if deck_id not in doomed
            and col.decks.name(deck_id).casefold() == name.casefold()
        )
        if decks:
            found[next(staying, decks[0])] = name
    return found


def _make_room(
    col: Any,
    plan: "_Plan",
    going_on: dict[int, str],
    doomed: set[int],
    keep_cards: set[int],
) -> list[_Displaced]:
    """
    Removes the decks that are replaced, and gives those that go on the names they have in
    the backup. Anki goes by the name, and puts the cards into the deck that has it.

    Args:
        going_on: See ``_decks_that_go_on``.
        doomed: The decks to remove, unless they go on.
        keep_cards: Cards that stay, and their decks with them.

    Returns:
        All others that have such a name. For the time being, they have another one.
    """
    in_the_way = _in_the_way(col, plan.names.values(), going_on, plan.apart)
    now = {deck_id: col.decks.name(deck_id) for deck_id in going_on}
    now |= {int(deck["id"]): deck["name"] for deck in in_the_way}
    owned = plan.owned | plan.in_place.keys()
    displaced = [_displaced(deck, now, owned) for deck in in_the_way]
    # All of them first get names that nothing in the package has, so that no name is taken.
    # And Anki also removes everything below a deck.
    numbers = count()
    for deck_id in going_on:
        col.decks.rename(deck_id, f"{naming.ROOT_DECK} restore {next(numbers)}")
    anki_ops.remove_decks(col, doomed - going_on.keys(), keep_cards)
    displaced = [d for d in displaced if anki_ops.get_deck(col, d.deck_id)]
    for deck in displaced:
        col.decks.rename(deck.deck_id, f"{naming.ROOT_DECK} restore {next(numbers)}")
    # Anki creates missing parents, so they come first.
    for deck_id, name in sorted(going_on.items(), key=lambda deck: deck[1].count("::")):
        col.decks.rename(deck_id, name)
        _reset(col, deck_id)
    return displaced


def _reset(col: Any, deck_id: int) -> None:
    """
    Gives a deck the options and texts of a new one. If it exists, Anki only takes over
    from a package what differs from these.
    """
    deck = col.decks.get(deck_id)
    kept = {name: deck[name] for name in (*_IDENTITY, *_LOOK)}
    col.decks.update_dict({**col.decks.new_deck_legacy(False), **kept})


def _displaced(
    deck: dict[str, Any], names: dict[int, str], owned: Container[int]
) -> _Displaced:
    """
    Args:
        names: The present names of all decks that get another one.
        owned: Those that the add-on has made.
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
    Ends what ``_make_room`` began.

    If a name is taken, one of both decks gets a number: the restored one if the other is the
    user's own, and else the other one.

    Args:
        displaced: Anki returns the decks in any order.
    """

    def free_name(name: str) -> str:
        number = 2
        while col.decks.by_name(f"{name}_{number}"):
            number += 1
        return f"{name}_{number}"

    def is_taken(deck: _Displaced) -> bool:
        return col.decks.by_name(deck.name) is not None

    # Those whose name is free come first, or another one might get it.
    for deck in sorted(displaced, key=is_taken):
        name = deck.name
        if deck.parent_id:
            name = f"{col.decks.name(deck.parent_id)}::{name}"
        restored = col.decks.by_name(name)
        if restored and deck.is_users:
            col.decks.rename(restored["id"], free_name(name))
        col.decks.rename(
            deck.deck_id, free_name(name) if restored and not deck.is_users else name
        )


def _cards_below(col: Any, deck_id: int) -> list[int]:
    """Returns the cards in a deck and its subdecks."""
    return anki_ops.card_ids_in_decks(col, anki_ops.deck_tree_ids(col, deck_id))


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

    present: dict[str, Any]  # the settings
    stored: dict[str, Any]  # those in the backup
    created: float | None  # when the backup was made, in seconds
    tabs: set[str]  # whose notes and decks are replaced
    apart: set[int]  # those of the tabs that are kept, and ``_Kept.decks``
    separate: set[str]  # see ``_Kept``
    names: dict[str, str]  # of the local decks in the backup, by tab
    local_decks: dict[str, list[int]]  # those of these tabs now
    users: dict[int, str]  # the tabs that use a local deck now, by its id
    decks: set[int]  # the same, with their subdecks
    owned: set[int]  # all decks that belong to any spreadsheet
    other_decks: list[dict[str, Any]]  # that the backup is not about
    cards: set[int]  # that are replaced
    known: dict[int, _Card]  # see ``_cards_by_id``
    rows: dict[str | None, set[tuple[str, str]]]  # that certainly are from a tab
    in_use: set[str | None]  # The tabs with notes in their local decks
    in_place: dict[int, list[_Card]]  # by local deck (see ``_cards_in_place``)
    # Those the add-on has created since the backup, unless they are from other tabs
    later_cards: set[int]
    new_cards: set[int]  # Those of them that do not stay (see ``_new_cards``)
    prefixes: tuple[str, ...]  # of the keys of all known students
    # The notes of spreadsheets that the backup does not know, by guid
    later_notes: dict[str, int]
    # The content of tabs that may be the same as one in the backup: ``{(old, new): …}``
    look_alikes: dict[tuple[str, str], set[tuple[str, str]]]
    # The present decks of tabs that had another one when the backup was made
    other_decks_in_use: dict[str, set[int]]
    aside: dict[str, set[int]]  # see ``_Kept``


@dataclass(frozen=True)
class _Kept:
    """What a restore has to leave alone. Only the import can tell what that is."""

    # Those that are not in the backup, or not as what they are now
    cards: set[int] = field(default_factory=set)
    # The notes that need another guid, because it has theirs for another note
    notes: set[int] = field(default_factory=set)
    # The tabs of which it has no notes, but those of another one in their local decks
    tabs: set[str] = field(default_factory=set)
    # Those that it knows, but with other notes than those in their present decks
    separate: set[str] = field(default_factory=set)
    # The present decks of those of them that get the one back that they had then. All else
    # that is in these decks stays there.
    aside: dict[str, set[int]] = field(default_factory=dict)
    # Local decks that are others than those with their names in the backup
    decks: set[int] = field(default_factory=set)

    def learn(self, more: "_Kept") -> bool:
        """Adds what else there is, and returns whether anything of it is new."""
        news = (
            more.cards - self.cards,
            more.notes - self.notes,
            more.tabs - self.tabs,
            more.decks - self.decks,
        )
        self.cards.update(more.cards)
        self.notes.update(more.notes)
        self.tabs.update(more.tabs)
        self.separate.update(more.separate)
        self.aside.update(more.aside)
        self.decks.update(more.decks)
        return any(news)


class _NotInBackup(BackupError):
    """Something would be lost that the backup does not have."""

    def __init__(self, found: _Kept) -> None:
        super().__init__(
            f"Nothing was restored, because {len(found.cards)} card(s) that are not in "
            "the backup would be lost."
        )
        self.found = found


class _SameTab(Exception):
    """Tabs in the backup turned out to be some that the present settings know, too."""

    def __init__(self, pairs: list[tuple[str, str]]) -> None:
        super().__init__(pairs)
        self.pairs = pairs  # Both names, first the one in the backup


class _OtherNotes(Exception):
    """The notes of some tabs in the backup have nothing in common with the present ones."""

    def __init__(
        self,
        plan: _Plan,
        tabs: list[str],
        guids: set[str],
        rows: set[tuple[str, str]],
    ) -> None:
        """
        Args:
            guids, rows: Those of all notes in the backup.
        """
        super().__init__(tabs)
        self.plan = plan
        self.tabs = tabs
        self._guids = guids
        self._rows = rows

    def has(self, card: _Card) -> bool:
        """
        Checks whether the backup has a note. If the user has not refused to delete it, it
        may be from a row of another unit that has the same question.
        """
        return card.guid in self._guids or (card.is_kept and card.row in self._rows)


class _OtherDeck(_OtherNotes):
    """
    The same, but the local deck that the tabs had then is still here, or the backup has the
    present one, too.
    """


def _prefixes(*settings: dict[str, Any]) -> tuple[str, ...]:
    """Returns how the keys of all students start that occur in these settings."""
    known = known_students()
    students: set[str] = set()
    for meta in settings:
        students.update(known_students(meta["students"]))
        for info in decks_by_tab(meta).values():
            owners = note_type_owners(info, known).values()
            students.update(student for student, _ in owners if student)
    return tuple(map(naming.key_prefix, students))


def _names_in_backup(stored: dict[str, Any], tabs: Container[str]) -> dict[str, str]:
    """
    Returns the names of the local decks of these tabs that existed. None occurs twice.
    """
    existing = {
        tab: info["local_deck_name"]
        for tab, info in decks_by_tab(stored).items()
        if tab in tabs and info["local_deck_id"] and info["local_deck_name"]
    }
    # The connected ones are last, so they win.
    by_name = {name.casefold(): tab for tab, name in existing.items()}
    return {tab: existing[tab] for tab in by_name.values()}


def _look_alikes(
    col: Any,
    local_decks: dict[str, list[int]],
    cards: dict[int, _Card],
    stored: dict[str, Any],
) -> dict[tuple[str, str], set[tuple[str, str]]]:
    """
    Returns the tabs that may be the same as one in the backup, with their content: one of
    both links did not name the tab, each only has a deck on one side, and that in the backup
    does not exist any more.
    """
    now, then = decks_by_tab(get_meta()), decks_by_tab(stored)
    notes = defaultdict(set)
    for card in cards.values():
        notes[card.origin.tab].add(card.note_id)
    had_deck = {tab for tab, info in then.items() if info["local_deck_id"]}
    return {
        (old, new): _contents(col, notes[new])
        for old, deck_ids in local_decks.items()
        for new in now
        if new not in had_deck
        and spreadsheet_of(old) == spreadsheet_of(new)
        and (then[old]["sheet_gid"] is None) != (now[new]["sheet_gid"] is None)
        and not deck_ids
    }


def _other_decks_in_use(
    col: Any, local_decks: dict[str, list[int]], stored: dict[str, Any]
) -> dict[str, set[int]]:
    """
    Returns the present decks of tabs that had another one when the backup was made, with
    their subdecks. See ``_Plan``.

    That one may still be there: a synchronization goes on with another deck if that has the
    questions in the spreadsheet (see ``decks.ensure_local_deck``).
    """
    then, owners = decks_by_tab(stored), deck_owners(col, in_use=True)
    found = {}
    for tab, deck_ids in local_decks.items():
        former = then[tab]["local_deck_id"]
        if former not in deck_ids[:1]:
            found[tab] = {deck_id for deck_id, owner in owners.items() if owner == tab}
            # The user may have moved one of both into the other one.
            below = anki_ops.deck_tree_ids(col, former)
            if not {*deck_ids[:1]} & {*below}:
                found[tab].difference_update(below)
    return found


def _main_decks(col: Any, prefixes: tuple[str, ...]) -> dict[int, int]:
    """
    Returns the local deck above each deck where the add-on puts notes, by the ids of these
    (see ``decks.main_deck_name``).

    Args:
        prefixes: See ``_Plan``.
    """
    students = [prefix[:-1] for prefix in prefixes]
    names = {int(d.id): d.name.casefold() for d in col.decks.all_names_and_ids()}
    ids = {name: deck_id for deck_id, name in names.items()}
    mains = {i: main_deck_name(name, students) for i, name in names.items()}
    return {deck_id: ids[main] for deck_id, main in mains.items() if main in ids}


def _cards_in_place(
    col: Any,
    cards: dict[int, _Card],
    users: dict[int, str],
    aside: Mapping[int, str],
    prefixes: tuple[str, ...],
) -> dict[int, list[_Card]]:
    """
    Returns the cards that the add-on has put into each local deck. Those that the user has
    moved there, or refused to delete, tell nothing about it.

    If no tab uses a deck, and it also has other cards, it is one of the user's own.

    Args:
        users, prefixes: See ``_Plan``.
        aside: The decks that this restore sets aside, with their tabs (see ``_Kept``).
    """
    found, mains = defaultdict(list), _main_decks(col, prefixes)
    having_decks = {*users.values()}

    def is_moved(card: _Card) -> bool:
        tab = card.certain_tab
        is_elsewhere = tab in having_decks and tab != aside.get(card.deck_id)
        return is_elsewhere and not card.is_at_home

    for card in cards.values():
        main = mains.get(card.deck_id)
        if main and not card.is_kept and not is_moved(card):
            found[main].append(card)
    return {
        deck_id: its
        for deck_id, its in found.items()
        if deck_id in users
        or deck_id in aside
        or cards.keys() >= {*_cards_below(col, deck_id)}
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


def _new_cards(
    present: dict[str, Any],
    stored: dict[str, Any],
    names: Container[str],
    cards: dict[int, _Card],
    later_cards: set[int],
    created: float | None,
) -> set[int]:
    """
    Returns those of the ``later_cards`` that the next synchronization creates again, if
    their rows are still marked for it. A restore is often meant to get rid of them.

    The others stay: copies that the user has changed, cards of a card type that the user
    has added, those of students that the backup turns off, and those that the user refused
    to delete after their rows were gone. If one card of a new note stays, all of them do:
    a synchronization only creates whole notes.

    Args:
        present, stored: The settings, and those in the backup.
        names: See ``_Plan``.
        created: When the backup was made.
    """
    connected = {tab_of(key, info) for key, info in stored["decks"].items()}
    known = known_students()
    owners = {
        tab: note_type_owners(info, known)
        for tab, info in decks_by_tab(present).items()
        if tab in connected and tab in names
    }
    students = {*map(naming.folded, stored["students"]["enabled_students"])}
    if stored["students"]["sync_missing_students_notes"]:
        students.add(naming.folded(DEFAULT_STUDENT))
    # The first note of each row. If there are more, they are copies.
    first: dict[tuple[str | None, str], _Card] = {}
    for card in sorted(cards.values(), key=lambda card: card.note_id):
        first.setdefault((card.certain_tab, card.origin.key), card)

    def is_of_new_note(card: _Card) -> bool:
        return created is not None and card.note_id > created * 1000

    def is_made_again(card: _Card) -> bool:
        if card.certain_tab not in owners or not card.is_at_home or card.is_kept:
            return False
        student, _ = owners[card.certain_tab].get(card.note_type_id, (None, ""))
        if student and naming.folded(student) not in students:
            return False
        if isinstance(card.origin.number, str) and not is_of_new_note(card):
            return False
        return card.is_unchanged_copy(first[card.certain_tab, card.origin.key])

    made_again = {i for i in later_cards if is_made_again(cards[i])}
    staying = {
        card.note_id
        for card_id, card in cards.items()
        if card_id not in made_again and is_of_new_note(card)
    }
    return {i for i in made_again if cards[i].note_id not in staying}


def _notes_of_other_tabs(
    cards: dict[int, _Card], tabs: Container[str], known_tabs: Container[str]
) -> dict[str, int]:
    """
    Returns the notes that are from other tabs than these for certain, by guid.

    Args:
        known_tabs: Those in the settings. If only a mark tells that a note is from another
            one, the backup may have the same note, and not know it either.
    """
    known = (
        card
        for card in cards.values()
        if card.certain_tab in known_tabs or card.is_foreign
    )
    of_these = {card.note_id for card in cards.values() if card.origin.tab in tabs}
    others = (card for card in known if card.note_id not in of_these)
    return {card.guid: card.note_id for card in others}


def _take_decks_away(col: Any, stored: dict[str, Any], tabs: Iterable[str]) -> set[int]:
    """
    Lets tabs that are kept (see ``_Kept.tabs``) only have the local deck that is in use. If
    it is not the one in the backup, that one is replaced, because it has the notes of
    another spreadsheet.

    Returns:
        The decks they do not have any more, with their subdecks.
    """
    present, then = get_meta(), decks_by_tab(stored)
    now = decks_by_tab(present)
    left: set[int] = set()
    for tab in then.keys() & tabs:
        in_use = {deck["id"] for deck in existing_local_decks(col, now[tab])[:1]}
        others = {*local_deck_candidates(then[tab])} - in_use
        remove_local_decks(now[tab], others)
        left.update(i for did in others for i in anki_ops.deck_tree_ids(col, did))
    save_meta(present)
    return left - deck_owners(col).keys()


def _plan(
    col: Any, stored: dict[str, Any], created: float | None, kept: _Kept
) -> _Plan:
    tabs = decks_by_tab(stored).keys() - kept.tabs
    decks = _take_decks_away(col, stored, kept.tabs) | _decks_of(col, tabs)
    decks.update(*kept.aside.values())
    present = get_meta()
    now = decks_by_tab(present)

    def decks_of(tab: str) -> list[int]:
        return [int(deck["id"]) for deck in existing_local_decks(col, now[tab])]

    names = _names_in_backup(stored, tabs)
    local_decks = {tab: decks_of(tab) for tab in names}
    owners = deck_owners(col)
    replaced = decks.union(set(_root_tree(col)) - owners.keys())
    prefixes = _prefixes(present, stored)
    cards = _cards_by_id(col, prefixes)
    rows = defaultdict(set)
    for card in cards.values():
        rows[card.certain_tab].add(card.row)
    later_cards = _later_cards(cards, tabs, created)
    users = {deck_id: tab for tab in now for deck_id in decks_of(tab)[:1]}
    aside = {i: tab for tab, deck_ids in kept.aside.items() for i in deck_ids}
    return _Plan(
        present=present,
        stored=stored,
        created=created,
        tabs=tabs,
        apart={i for tab in kept.tabs for i in decks_of(tab)} | kept.decks,
        separate=kept.separate,
        names=names,
        local_decks=local_decks,
        users=users,
        decks=decks,
        owned={*owners, *decks},
        other_decks=[d for d in col.decks.all() if int(d["id"]) not in replaced],
        cards=_covered_cards(col, decks),
        known=cards,
        rows=rows,
        in_use={
            card.certain_tab
            for card in cards.values()
            if card.certain_tab == owners.get(card.deck_id)
        },
        in_place=_cards_in_place(col, cards, users, aside, prefixes),
        later_cards=later_cards,
        new_cards=_new_cards(present, stored, names, cards, later_cards, created),
        prefixes=prefixes,
        later_notes=_notes_of_other_tabs(cards, tabs, now),
        look_alikes=_look_alikes(col, local_decks, cards, stored),
        other_decks_in_use=_other_decks_in_use(col, local_decks, stored),
        aside=kept.aside,
    )


def _replace_everything(
    col: Any,
    plan: _Plan,
    known_tabs: Container[str],
    marks: dict[str, Mark],
    package: str,
    kept: _Kept,
    merge_note_types: bool,
) -> int:
    """
    Replaces decks and settings. Only complete if nothing is raised.

    Args:
        known_tabs, marks: See ``replace_decks``.
        package: Path of the Anki package in the backup.
        merge_note_types: See ``import_next_to``.

    Returns:
        See ``Replaced.deleted``.

    Raises:
        _NotInBackup: There is more that has to be kept.
        ImportFailed: It may work without merging the note types.
        _SameTab, _OtherNotes, _OtherDeck: It has to start again with other settings.
    """
    give_new_guids(col, kept.notes)
    replaced = _notes_of(col, plan.cards)
    # Anki only restores the review history of a card that does not exist.
    col.remove_cards_and_orphaned_notes(list(plan.cards - kept.cards))
    doomed = set(_root_tree(col)) - (plan.owned - plan.decks)
    going_on = _decks_that_go_on(
        col, plan.names, plan.local_decks, anki_ops.empty_decks(col, doomed)
    )
    before = [col.decks.get(deck_id) for deck_id in going_on]
    displaced = _make_room(col, plan, going_on, doomed, kept.cards)
    others = set(col.db.list("select id from cards"))
    decks_before = {int(deck["id"]) for deck in col.decks.all()}
    imported = import_next_to(col, package, merge_note_types, replaced)
    new_decks = {int(deck["id"]) for deck in col.decks.all()} - decks_before
    # Those that had no cards are not in the package, so they are created here.
    found = {tab: int(col.decks.id(name)) for tab, name in plan.names.items()}
    _give_names_back(col, displaced)
    # Those without cards in the backup are not in the package, so it told nothing of them.
    unknown = [d for d in before if others.issuperset(_cards_below(col, int(d["id"])))]
    _put_options_back(col, [*plan.other_decks, *unknown])
    stored = _with_added_note_types(col, plan.stored)
    _compare_with_backup(col, plan, stored, found, imported.notes)

    returned = _by_note_type(col, imported.restored)
    remove_later_marks(col, map(int, returned), marks)
    then = decks_by_tab(stored)
    having = {i: [t for t in then if i in then[t]["note_types"]] for i in returned}
    remove_wrong_marks(col, having, known_tabs)
    restore_meta(settings_to_restore(plan.present, stored, with_decks=True))
    flag_restored(col, map(int, returned.keys() & map(str, note_type_kinds(col))))
    _settle_notes(stored, returned)
    later_notes = LaterNotes(col, get_meta(), stored, plan.created)
    relink_local_decks(col, found, is_replaced=later_notes.have_replaced)
    _remove_empty_decks(col, plan, new_decks)
    _register_restored_notes(col, plan, others)
    _find_foreign_notes(col, plan, stored, others)
    _set_aside(col, plan, stored, imported.notes)
    now = _cards_by_id(col, plan.prefixes)
    deleted = _check_what_is_missing(col, plan, others, now, imported, marks, kept)
    # Only now it is certain which cards stay. If some do in a deck that the settings in the
    # backup know, they belong there.
    mixed = _mixed_decks(col, plan, now, imported)
    unknown_ones = mixed.keys() - found.values() - plan.apart
    _keep_decks_apart(col, plan, {i: mixed[i] for i in unknown_ones}, imported.notes)
    generate_missing_cards(col, imported)
    anki_ops.force_one_way_sync_if_restored(col)
    # "Undo" would only bring back the decks, without the settings they belong to.
    anki_ops.forget_undo_history(col)
    return deleted


def _compare_with_backup(
    col: Any,
    plan: _Plan,
    stored: dict[str, Any],
    found: dict[str, int],
    in_package: set[int],
) -> None:
    """
    Compares the notes in the restored decks with those of the same spreadsheets that were
    there before. A link that names no tab may have led to another one then. And the user may
    have replaced the rows of a tab.

    Args:
        stored: See ``_with_added_note_types``.
        found: The restored local decks, by tab.
        in_package: The notes in the package.

    Raises:
        _SameTab: Some of the ``look_alikes`` have at least half of the notes. There is at
            most one pair for each spreadsheet.
        _OtherDeck: Some tabs have to go back to the local deck that they had then.
        _OtherNotes: Some have almost none of these notes and questions any more.
    """

    def restored(tab: str) -> set[int]:
        tree = anki_ops.deck_tree_ids(col, found[tab])
        return in_package.intersection(anki_ops.note_ids_in_decks(col, tree))

    # Every attempt imports the whole package again, so none must stop at the first one.
    pairs: dict[str, tuple[str, str]] = {}
    for (old, new), present in plan.look_alikes.items():
        then = _contents(col, restored(old))
        common = len(present & then)
        if common and 2 * common >= min(len(present), len(then)):
            pairs.setdefault(spreadsheet_of(old), (old, new))
    if pairs:
        raise _SameTab([*pairs.values()])
    in_backup, by_note_type = _guids(col, in_package), _by_note_type(col, in_package)
    decks_then = decks_by_tab(stored)
    going_back, others = [], []
    for tab, decks in plan.other_decks_in_use.items():
        cards, notes = _certain_cards(plan, tab, decks), restored(tab)
        then_info = decks_then[tab]
        guids = _guids(col, notes)
        is_here = then_info["local_deck_id"] in plan.local_decks[tab]
        is_other = _has_other_notes(cards, _contents(col, notes), guids, is_here)
        # The user may have moved some of its notes out of the local deck. These do not tell
        # what the present one is. It may have been created since, for all rows.
        its_own = _certain_notes(then_info, by_note_type)
        known = _guids(col, its_own)
        rest = [card for card in cards if card.guid not in known]
        # Then it was next to the local deck, too.
        was_there = _are_among(rest, in_backup - guids, plan.created)
        # Without any note of the tab, it may have been the deck of another spreadsheet.
        if was_there or (is_here and its_own & notes and is_other):
            going_back.append(tab)
        elif is_other and not is_here:
            others.append(tab)
    if going_back:
        raise _OtherDeck(plan, going_back, in_backup, _contents(col, in_package))
    if others:
        raise _OtherNotes(plan, others, in_backup, _contents(col, in_package))


def _certain_cards(plan: _Plan, tab: str, decks: set[int]) -> list[_Card]:
    """
    Returns the cards of a tab in some of its decks, without those that the user kept when
    their rows were gone.
    """
    return [
        card
        for card in plan.known.values()
        if card.deck_id in decks
        and card.certain_tab == tab
        and card.is_at_home
        and not card.is_kept
    ]


def _are_among(cards: list[_Card], guids: set[str], created: float | None) -> bool:
    """
    Checks whether these are the guids of most notes, as far as they are older than the
    backup.
    """
    older = {
        card.guid for card in cards if created is None or card.note_id <= created * 1000
    }
    return bool(older) and 2 * len(older & guids) >= len(older)


def _has_other_notes(
    cards: list[_Card], then: set[tuple[str, str]], guids: set[str], is_here: bool
) -> bool:
    """
    Checks whether almost none of the questions in a deck is in the backup, too. That of a
    row may look a bit different now.

    Another computer has decks with other ids. If the user takes a backup from there, the
    notes may be the same ones, although their rows were replaced. But if the deck in the
    backup is here, too, both are only about the same rows if they share most questions.

    Args:
        cards: Those in the deck.
        then: The rows in the backup.
        guids: Those of the notes in the backup.
        is_here: The deck that has them in the backup still exists.
    """
    before, plain = {text for _, text in then}, {(i, _plain(text)) for i, text in then}
    same = {
        card.question
        for card in cards
        if card.question in before
        or (card.origin.key, _plain(card.question)) in plain
        or card.guid in guids
    }
    questions = {card.question for card in cards}
    if is_here and questions:
        return 2 * len(same) < max(len(questions), len(before))
    fewer = min(len(questions), len(before))
    return fewer >= FEW_NOTES and is_almost_none(len(same), fewer)


def _plain(question: str) -> str:
    """
    Returns a question without what never makes another one of it: the tags around it, a
    capital letter at its beginning, and punctuation at its end.

    All else may be what it is about, such as the sign in "7 + 1" and "7 - 1".
    """
    text = _DECORATION.sub("", question)
    return text[:1].casefold() + text[1:] or question


def _remove_empty_decks(col: Any, plan: _Plan, new_decks: set[int]) -> None:
    """
    Removes the decks that are empty after a restore: those that were renamed since the
    backup, and those of the package whose cards are somewhere else and stayed there.

    Local decks stay. But if the settings in the backup do not know the spreadsheet, its
    notes may have come back into another deck than the one that they were in now. The next
    synchronization finds them there (see ``decks.ensure_local_deck``).
    """
    keep = {*local_deck_ids(col).values()}
    not_known = plan.in_use - plan.tabs
    left = {
        int(deck["id"])
        for tab, info in decks_by_tab(get_meta()).items()
        if tab in not_known and (deck := local_deck(col, info))
    }
    own = {i for i in plan.decks | new_decks | left if anki_ops.own_deck(col, i)}
    anki_ops.remove_empty_decks(col, own, keep=keep - left)


def _with_added_note_types(col: Any, stored: dict[str, Any]) -> dict[str, Any]:
    """
    Returns the settings of the backup with the note types that Anki had to add under
    another id, because they were changed since. It remembers the id they had.
    """
    stored = copy.deepcopy(stored)
    for note_type_id in anki_ops.add_on_note_type_ids(col):
        original = str(col.models.get(note_type_id).get("originalId"))
        for info in decks_by_tab(stored).values():
            for known in (info["note_types"], info["unclear_notes"]):
                if original in known:
                    known.setdefault(str(note_type_id), known[original])
    return stored


def _notes_of(col: Any, card_ids: Container[int]) -> set[int]:
    rows = col.db.execute("select id, nid from cards")
    return {note_id for card_id, note_id in rows if card_id in card_ids}


def _by_note_type(col: Any, note_ids: Container[int]) -> dict[str, set[int]]:
    found = defaultdict(set)
    for note_id, note_type_id in col.db.execute("select id, mid from notes"):
        if note_id in note_ids:
            found[str(note_type_id)].add(note_id)
    return found


def _certain_notes(deck_info: dict[str, Any], notes: dict[str, set[int]]) -> set[int]:
    """
    Returns those of some notes that the backup has as those of a tab.

    Args:
        deck_info: Its entry in the settings of the backup.
        notes: They are in the package. The keys are the ids of their note types.
    """
    certain = set().union(*(notes[i] for i in deck_info["note_types"]))
    return certain - unclear_notes(deck_info)


def _settle_notes(stored: dict[str, Any], returned: dict[str, set[int]]) -> None:
    """
    Makes notes certain that the backup has as those of a tab. What the present settings
    say of them may be about other notes, which had the same ids.

    Args:
        stored: See ``_with_added_note_types``.
        returned: The notes in the package, by note type, without those in other decks of
            the user that stayed as they were.
    """
    meta, then = get_meta(), decks_by_tab(stored)
    for tab, info in decks_by_tab(meta).items():
        if tab in then:
            certain = _certain_notes(then[tab], returned)
            info["unclear_notes"] = {
                i: [note_id for note_id in note_ids if note_id not in certain]
                for i, note_ids in info["unclear_notes"].items()
            }
    save_meta(meta)


def _doubtful_cards(
    col: Any, plan: _Plan, stored: dict[str, Any], others: Container[int]
) -> dict[tuple[str, int, bool], list[_Card]]:
    """
    Returns the cards that the settings now take for those of a tab without any proof. The
    keys only tell which of them belong together. The first item is the tab.

    Args:
        stored: See ``_with_added_note_types``.
        others: The cards that existed before the import.
    """
    then = decks_by_tab(stored)
    # Only marks that the backup has, too, are left (see ``remove_later_marks``).
    marks = Marks(col)
    found = defaultdict(list)
    for card_id, card in _cards_by_id(col, plan.prefixes).items():
        tab = card.origin.tab
        if not tab:
            continue
        stayed = card_id in others
        if stayed:
            # Its deck may only now be the local deck of this tab again.
            before = plan.known.get(card_id)
            is_proven = not card.is_certain or (before and before.certain_tab == tab)
        else:
            is_registered = (
                tab in then and str(card.note_type_id) in then[tab]["note_types"]
            )
            is_proven = is_registered or card.note_type_id in marks.of(tab)
        if not is_proven:
            found[tab, card.note_type_id, stayed].append(card)
    return found


def _register_restored_notes(col: Any, plan: _Plan, others: Container[int]) -> None:
    """
    Registers the note types of the restored notes in the decks of spreadsheets that were
    connected since the backup, if their questions tell that they are from there.

    Version 3.0.3 used the same note types for two spreadsheets with one title. Then one of
    them got its own from a synchronization. But its notes in the backup have the others.

    Args:
        others: The cards that existed before the import.
    """
    meta, then, marks = get_meta(), decks_by_tab(plan.stored), Marks(col)
    owners, tabs = deck_owners(col), decks_by_tab(meta)
    names = {
        i: name for info in tabs.values() for i, name in info["note_types"].items()
    }
    rows = defaultdict(set)
    for card_id, card in _cards_by_id(col, plan.prefixes).items():
        tab = owners.get(card.deck_id)
        if card_id not in others and tab and tab not in then:
            rows[tab, card.note_type_id].add(card.row)
    for (tab, note_type_id), found in rows.items():
        is_marked = note_type_id in marks.of_others(tab)
        if not is_marked and _are_from(plan, tab, found):
            # If there is another one with its name, Anki has added a "+".
            name = names.get(str(note_type_id), col.models.get(note_type_id)["name"])
            tabs[tab]["note_types"].setdefault(str(note_type_id), name)
    save_meta(meta)


def _find_foreign_notes(
    col: Any, plan: _Plan, stored: dict[str, Any], others: Container[int]
) -> None:
    """
    Remembers which notes only seem to belong to a tab, so that no synchronization takes
    them for its own.

    Version 3.0.3 forgot a spreadsheet when it was disconnected, and gave its deck and its
    note types to the next one with the same title. So the settings are no proof. But the
    questions are: most must be those of the tab, or all if there are only a few.

    Args:
        stored: See ``_with_added_note_types``.
        others: The cards that existed before the import.
    """
    meta = get_meta()
    tabs = decks_by_tab(meta)
    # If a tab certainly had the same note right before, nothing else matters.
    known = {(card.certain_tab, card.guid, card.row) for card in plan.known.values()}
    for (tab, *_), cards in _doubtful_cards(col, plan, stored, others).items():
        if tab in tabs and not _are_from(plan, tab, {card.row for card in cards}):
            unknown = (c for c in cards if (tab, c.guid, c.row) not in known)
            add_foreign_notes(tabs[tab], (card.note_id for card in unknown))
    save_meta(meta)


def _set_aside(
    col: Any, plan: _Plan, stored: dict[str, Any], in_package: set[int]
) -> None:
    """
    Lets tabs that have their former deck again forget the notes that they had right before,
    so that the next synchronization can go on with these (see ``decks.set_notes_aside``).

    Args:
        stored: See ``_with_added_note_types``.
        in_package: The notes in the package.
    """
    if not plan.aside:
        return
    meta, now = get_meta(), _cards_by_id(col, plan.prefixes).values()
    in_backup = _by_note_type(col, in_package)
    for tab, decks in plan.aside.items():
        guids = {
            card.guid
            for card in plan.known.values()
            if card.certain_tab == tab or card.deck_id in decks
        }
        # The deck may be that of another tab again.
        notes = {
            card.note_id
            for card in now
            if card.guid in guids and card.origin.tab == tab
        }
        notes -= _certain_notes(decks_by_tab(stored)[tab], in_backup)
        set_notes_aside(col, decks_by_tab(meta)[tab], notes)
    save_meta(meta)


def _are_from(plan: _Plan, tab: str, rows: set[tuple[str, str]]) -> bool:
    """Checks whether these rows are from a tab, by those that certainly were before."""
    if tab in plan.separate:
        return False  # Both units of a course may have some questions in common.
    needed = len(rows) / (2 if len(rows) >= FEW_NOTES else 1)
    return len(rows & plan.rows.get(tab, set())) >= needed


def _check_what_is_missing(
    col: Any,
    plan: _Plan,
    others: Container[int],
    now: dict[int, _Card],
    imported: Imported,
    marks: Mapping[str, Mark],
    kept: _Kept,
) -> int:
    """
    Compares the cards with what there was before.

    Args:
        others: The cards that existed before the import.
        now: See ``_cards_by_id``.
        marks: See ``replace_decks``.
        kept: What was left alone.

    Returns:
        See ``Replaced.deleted``.

    Raises:
        _NotInBackup: There is more that has to be kept.
    """
    changed = _changed_cards(plan, now, kept)
    reused = changed | _reused_ids(plan, now)
    missing = _missing_cards(col, plan, others, now, imported.notes, reused)
    lost = missing - plan.new_cards
    notes = {plan.known[card_id].note_id for card_id in changed}
    notes |= _with_guids_of_others(col, plan, now, imported, marks)
    tabs = _tabs_to_keep(col, plan, others, now)
    # One after the other: Anki may have taken these notes for the ones that seem to be
    # missing, or put others in their place.
    if notes - kept.notes:
        raise _NotInBackup(_Kept(notes=notes))
    if tabs - kept.tabs:
        raise _NotInBackup(_Kept(tabs=tabs))
    if lost:
        raise _NotInBackup(_Kept(cards=lost))
    return len(missing)


def _mixed_decks(
    col: Any, plan: _Plan, now: dict[int, _Card], imported: Imported
) -> dict[int, list[_Card]]:
    """
    Returns the local decks with notes that stay which got those of another one, only because
    that has the same name in the backup. The values are the cards of that one.

    Args:
        now: See ``_cards_by_id``.
    """
    mains = _main_decks(col, plan.prefixes)
    are_there, came = defaultdict(set), defaultdict(list)
    for card in now.values():
        are_there[mains.get(card.deck_id)].add(card.guid)
        if card.note_id in imported.notes:
            twin = imported.twins.get(card.note_id)
            came[mains.get(twin.deck_id if twin else card.deck_id)].append(card)

    def is_mixed(deck_id: int) -> bool:
        before = {card.guid for card in plan.in_place[deck_id]}
        guids = {card.guid for card in came[deck_id]}
        if not guids or before & are_there[deck_id] <= guids:
            return False
        return is_almost_none(len(before & guids), min(len(before), len(guids)))

    return {deck_id: came[deck_id] for deck_id in plan.in_place if is_mixed(deck_id)}


def _keep_decks_apart(
    col: Any, plan: _Plan, mixed: dict[int, list[_Card]], in_package: set[int]
) -> None:
    """
    Starts again if a restored deck has the name of another one that stays.

    Args:
        mixed: See ``_mixed_decks``.
        in_package: The notes in the package.

    Raises:
        _OtherNotes: It is the deck of a tab. The settings in the backup do not know the one
            that this tab had then, because another computer had made it.
        _NotInBackup: It belongs to no tab any more: a restore has set it aside.
    """
    tabs, decks = [], set()
    for deck_id, came in mixed.items():
        tab, its = plan.users.get(deck_id), plan.in_place[deck_id]
        rows, guids = {card.row for card in came}, {card.guid for card in came}
        if not tab or tab in plan.names:
            decks.add(deck_id)
        elif _has_other_notes(its, rows, guids, is_here=False):
            tabs.append(tab)
    if tabs:
        in_backup = _guids(col, in_package)
        raise _OtherNotes(plan, tabs, in_backup, _contents(col, in_package))
    if decks:
        raise _NotInBackup(_Kept(decks=decks))


def _with_guids_of_others(
    col: Any,
    plan: _Plan,
    now: dict[int, _Card],
    imported: Imported,
    marks: Mapping[str, Mark],
) -> set[int]:
    """
    Returns the notes that have the guid of another one in the backup. Anki would take them
    for that one if they stay.

    Args:
        now: See ``_cards_by_id``.
        marks: See ``replace_decks``.
    """
    guids = dict(col.db.all("select id, guid from notes"))
    in_backup = {guids.get(note_id) for note_id in imported.notes}
    found = {i for guid, i in plan.later_notes.items() if guid in in_backup}
    found -= _same_in_backup(col, plan, now, imported, marks)
    # An earlier restore gave another id to a note, because one with new content had its id
    # and its guid. That one is in this backup.
    by_guid = {card.guid: card for card in now.values()}
    for before in plan.known.values():
        after = by_guid.get(before.guid, before)
        if before.note_id != after.note_id:
            found.add(before.note_id)
    return found


def _same_in_backup(
    col: Any,
    plan: _Plan,
    now: dict[int, _Card],
    imported: Imported,
    marks: Mapping[str, Mark],
) -> set[int]:
    """
    Returns those of the ``later_notes`` that the backup has, too, although it does not know
    their spreadsheet: that was only connected on another computer then, or version 3.0.3
    had forgotten it.

    Args:
        now: See ``_cards_by_id``.
        marks: See ``replace_decks``.
    """
    restored = {
        card.guid: card
        for card in now.values()
        if card.note_id in imported.notes and card.note_id not in imported.twins
    }
    # What the questions of those that are back have told (see ``_find_foreign_notes``)
    found = {(card.origin.tab, card.note_type_id) for card in restored.values()}
    # Two spreadsheets may have used the same note type, but not the same deck.
    owners = deck_owners(col)
    rows = defaultdict(set)
    for twin in imported.twins.values():
        for note_type_id in twin.note_type_ids:
            rows[note_type_id, owners.get(twin.deck_id)].add(twin.row)

    @cache
    def were_from(tab: str, note_type_id: int, owner: str | None) -> bool:
        """
        Checks whether the notes with this note type that the backup has in the deck of this
        owner are from a tab.
        """
        if mark := marks.get(str(note_type_id)):
            return mark.is_of(tab)
        return (tab, note_type_id) in found or _are_from(
            plan, tab, rows[note_type_id, owner]
        )

    def is_same(card: _Card) -> bool:
        twin, after = imported.twins.get(card.note_id), restored.get(card.guid)
        if not twin:
            return after is not None and _is_same(card, after, plan.later_notes)
        tab, owner = card.certain_tab, owners.get(twin.deck_id)
        if tab and _is_known_then(plan, twin, owner):
            return False
        return twin.row == card.row or (
            tab is not None
            and any(were_from(tab, i, owner) for i in twin.note_type_ids)
        )

    later = {*plan.later_notes.values()}
    cards = (card for card in plan.known.values() if card.note_id in later)
    return {card.note_id for card in cards if is_same(card)}


def _is_known_then(plan: _Plan, twin: Twin, owner: str | None) -> bool:
    """
    Checks whether the settings in the backup tell which tab a note in it is from.

    Args:
        owner: The tab that has the deck the note was in, if there is one.
    """
    ids = {*map(str, twin.note_type_ids)}
    return any(
        not ids.isdisjoint(info["note_types"])
        and twin.note_id not in unclear_notes(info)
        for tab, info in decks_by_tab(plan.stored).items()
        # Version 3.0.3 may have registered the note types of two spreadsheets for one.
        if owner in (tab, None)
    )


def _tabs_to_keep(
    col: Any, plan: _Plan, others: Container[int], now: dict[int, _Card]
) -> set[str]:
    """
    Returns the tabs whose local decks got notes of another spreadsheet, while the backup
    has none of their own: they were connected later, or not synchronized yet.

    The settings in the backup may just not tell that notes are their own.

    Args:
        others: The cards that existed before the import.
        now: See ``_cards_by_id``.
    """
    owners, known = deck_owners(col), decks_by_tab(get_meta())
    imported = [card for card_id, card in now.items() if card_id not in others]
    unclear = defaultdict(list)
    for card in imported:
        if card.origin.tab not in known and card.deck_id in owners:
            unclear[owners[card.deck_id]].append(card)
    # If a tab in the backup has no notes now, nothing would be lost, and those in the
    # backup may be its own after all. The next synchronization will tell.
    having_own = {card.origin.tab for card in imported}
    # One that was never synchronized had none then. If a note seems to be its own, both
    # spreadsheets have that row, such as an example.
    then = decks_by_tab(plan.stored)
    having_own -= {tab for tab in then if was_never_synchronized(then[tab])}
    certain = plan.in_use - having_own
    return {
        tab
        for tab, cards in unclear.items()
        if tab not in plan.tabs
        or (
            tab in certain
            and not _are_from(
                plan, tab, {card.row for card in cards if card.origin.tab is None}
            )
        )
    }


def _is_same(before: _Card, after: _Card, later_notes: Container[str]) -> bool:
    """
    Checks whether a card and one from the backup that has its id, or the guid of its note,
    are the same. The latter may be from another spreadsheet, which had this deck then.

    Args:
        later_notes: See ``_Plan``.
    """
    if before.guid in later_notes:
        # The backup does not know its tab. So there has to be a proof.
        if tab := before.certain_tab:
            return after.origin.tab == tab
        return after.is_foreign or before.row == after.row
    if before.origin.tab and not before.is_certain and before.row != after.row:
        return False
    return len({before.certain_tab, after.origin.tab} - {None}) < 2


def _changed_cards(plan: _Plan, now: dict[int, _Card], kept: _Kept) -> set[int]:
    """
    Returns the cards whose ids have cards of another spreadsheet now.

    Args:
        now: See ``_cards_by_id``.
        kept: What was left alone. The settings of the backup may take it for something
            else, but it did not change, unless the note got the content of another one.
    """
    return {
        card_id
        for card_id in plan.known.keys() & now.keys()
        if not _is_same(plan.known[card_id], now[card_id], plan.later_notes)
        and (card_id not in kept.cards or plan.known[card_id].row != now[card_id].row)
    }


def _reused_ids(plan: _Plan, now: dict[int, _Card]) -> set[int]:
    """
    Returns the ids that cards of other notes have now. If the id of a restored card is
    taken, Anki gives it another one. That may be the one of a card that was replaced.

    Args:
        now: See ``_cards_by_id``.
    """
    return {
        card_id
        for card_id in plan.known.keys() & now.keys()
        if plan.known[card_id].guid != now[card_id].guid
        and plan.known[card_id].origin.key != now[card_id].origin.key
    }


def _tabs_with_same_questions(
    plan: _Plan, now: dict[int, _Card], others: Container[int]
) -> set[str | None]:
    """
    Returns the tabs that have at least half of the questions in their deck in the backup,
    too. If one of the others there has the ID of a row, it was corrected since. Otherwise,
    the rows were replaced.

    Args:
        now: See ``_cards_by_id``.
        others: The cards that existed before the import.
    """
    before, after = defaultdict(set), defaultdict(set)
    for card_id in plan.cards & plan.known.keys():
        card = plan.known[card_id]
        if card.is_at_home:
            before[card.certain_tab].add(card.question)
    for card_id, card in now.items():
        if card_id not in others:
            after[card.origin.tab].add(card.question)
    return {
        tab
        for tab, questions in before.items()
        if 2 * len(questions & after[tab]) >= len(questions)
    }


def _restored_with_other_ids(
    plan: _Plan,
    card_ids: set[int],
    imported: list[_Card],
    corrected: Container[str | None],
) -> set[int]:
    """
    Returns the cards that were restored, but got other ids. So do those in decks that were
    created again, or on another computer, and those whose ids another card had.

    Each restored card stands for one card only: there may be copies, and not all of them in
    the backup.

    Args:
        corrected: See ``_tabs_with_same_questions``.
    """
    missing = {i: plan.known[i] for i in sorted(card_ids & plan.known.keys())}
    by_note = {(card.guid, card.content): card for card in imported}
    by_origin = defaultdict(list)
    for card in imported:
        by_origin[card.origin].append(card)
    found = set()
    for card_id, card in missing.items():
        # Two computers may have restored the same note, each with another id.
        restored = by_note.pop((card.guid, card.content), None)
        if restored and _is_same(card, restored, plan.later_notes):
            by_origin[restored.origin].remove(restored)
            found.add(card_id)

    def is_unlikely(card_id: int) -> tuple[bool, bool, bool]:
        """If there are copies, those the user has somewhere else are more likely older."""
        card = missing[card_id]
        has_same = any(c.question == card.question for c in by_origin[card.origin])
        return card_id not in plan.new_cards, not card.is_at_home, not has_same

    for card_id in sorted((i for i in missing if i not in found), key=is_unlikely):
        card = missing[card_id]
        candidates = by_origin[card.origin] if card.origin.tab else []
        fitting = [c for c in candidates if c.question == card.question]
        # In another deck, it may be from a unit of a course that was in this tab before.
        if not fitting and card.is_at_home and card.certain_tab in corrected:
            fitting = candidates
        if fitting:
            candidates.remove(fitting[-1])
            found.add(card_id)
    return found


def _missing_cards(
    col: Any,
    plan: _Plan,
    others: Container[int],
    now: dict[int, _Card],
    in_package: set[int],
    reused: set[int],
) -> set[int]:
    """
    Returns the cards that were replaced, although the backup does not have them.

    Args:
        others: The cards that existed before the import.
        now: See ``_cards_by_id``.
        in_package: The notes in the package.
        reused: The ids that other cards have now.
    """
    present = set(col.db.list("select id from cards"))
    same = (plan.cards & present) - reused
    imported = [now[i] for i in (present - same) & now.keys() if i not in others]
    missing = plan.cards - same
    corrected = _tabs_with_same_questions(plan, now, others)
    missing -= _restored_with_other_ids(plan, missing, imported, corrected)
    # Version 3.0.3 lost track of some notes, and made them again. The backup has the older
    # ones, but in decks and with note types that do not tell where they are from.
    in_backup = defaultdict(list)
    for card_id, card in now.items():
        if card.note_id in in_package and card_id not in plan.later_cards:
            in_backup[card.content].append(card)
    owners = deck_owners(col)

    def is_copy(card: _Card) -> bool:
        # Two spreadsheets may have the same row. If it is known which one the card is from,
        # one in the backup that may be from any proves nothing, unless it is in the deck of
        # this one: then the next synchronization goes on with it.
        return any(
            card.origin.tab
            in (None, original.origin.tab or owners.get(original.deck_id))
            and card.is_unchanged_copy(original)
            for original in in_backup[card.content]
        )

    copies = {i for i in missing & plan.later_cards if is_copy(plan.known[i])}
    # If one card of a note stays, all of them do (see ``_new_cards``).
    staying = (plan.known.keys() - plan.cards) | same | (missing - copies)
    staying = (staying - plan.new_cards) & plan.known.keys()
    notes = {plan.known[card_id].note_id for card_id in staying}
    return missing - {i for i in copies if plan.known[i].note_id not in notes}


def _without_marks_of(
    marks: dict[str, Mark], plan: _Plan, stored: dict[str, Any], tab: str
) -> dict[str, Mark]:
    """
    Returns the marks in a backup without those that would tell that notes there are the
    present ones of a tab, after they turned out to be others.
    """
    names = {tab, tab_in_use(tab, decks_by_tab(plan.present)[tab])}
    cards = plan.known.values()
    in_use = {str(card.note_type_id) for card in cards if card.certain_tab == tab}
    if tab in (then := decks_by_tab(stored)):
        # Another computer may have the other kind of link, and have marked these for its tab.
        in_use.update(then[tab]["note_types"])
    return {
        note_type_id: mark
        for note_type_id, mark in marks.items()
        if note_type_id not in in_use and not any(map(mark.is_of, names))
    }


class Replaced(NamedTuple):
    """What a restore did with the cards that are not in the backup."""

    kept: int  # Number of those that stayed
    # Number of the others, which the add-on had created since then (see ``_new_cards``)
    deleted: int
    # The tabs whose present deck stayed, too, because the backup has other questions for them
    separate: frozenset[str]


@dataclass
class _Start:
    """What a restore starts with. An attempt may tell that it has to be something else."""

    present: dict[str, Any]  # the settings
    stored: dict[str, Any]  # those in the backup
    marks: dict[str, Mark]  # see ``replace_decks``
    kept: _Kept = field(default_factory=_Kept)


def replace_decks(
    col: Any,
    stored: dict[str, Any],
    known_tabs: Container[str],
    marks: dict[str, Mark],
    created: float | None,
    package: str,
) -> Replaced:
    """
    Replaces decks and settings. If something is raised, the decks are as before.

    A backup does not always have every card that existed when it was made: older versions
    left out those that were in a filtered deck, or in a deck outside of the root deck.
    And the user may have added cards of their own since. All of these stay.

    Args:
        stored: The settings in the backup, with the tabs of today (see
            ``backup_settings.with_present_tabs``). The present ones must know all of its
            decks (see ``backup_settings.learn_decks``).
        known_tabs: See ``remove_wrong_marks``.
        marks: What the note types were made for, by id (see ``note_type_marks``). They name
            the tabs of today, too.
        created: When the backup was made.
        package: Path of the Anki package in the backup.
    """
    start = _Start(get_meta(), stored, marks)
    while True:
        try:
            return _replace_from(col, start, known_tabs, created, package)
        except _SameTab as e:
            _unite(start, e.pairs)
        except _OtherDeck as e:
            _go_back(start, e)
        except _OtherNotes as e:
            _keep_apart(start, e)


def _replace_from(
    col: Any,
    start: _Start,
    known_tabs: Container[str],
    created: float | None,
    package: str,
) -> Replaced:
    """
    Replaces decks and settings, see ``replace_decks``.

    Raises:
        _SameTab, _OtherDeck, _OtherNotes: It has to start with something else.
    """
    kept = copy.deepcopy(start.kept)
    merge = True
    while True:
        restore_meta(start.present)  # The last attempt may have changed them.
        plan = _plan(col, start.stored, created, kept)
        change = partial(
            _replace_everything,
            col,
            plan,
            known_tabs,
            start.marks,
            package,
            kept,
            merge,
        )
        try:
            deleted = anki_ops.in_transaction(col, change)
        except _NotInBackup as e:
            if not kept.learn(e.found):
                raise
        except ImportFailed:
            if not merge:
                raise
            merge = False
        else:
            stayed = {plan.known[i].deck_id for i in kept.cards & plan.known.keys()}
            aside = {tab for tab, decks in kept.aside.items() if decks & stayed}
            return Replaced(len(kept.cards), deleted, frozenset(kept.tabs | aside))


def _unite(start: _Start, pairs: list[tuple[str, str]]) -> None:
    """Makes one of two tabs, wherever a restore starts with both."""
    for old, new in pairs:
        unite_tabs(start.present, old, new)
        start.stored = with_united_tab(start.stored, old, new)
    start.marks = with_other_tabs(start.marks, dict(pairs))


def _go_back(start: _Start, found: _OtherDeck) -> None:
    """
    Lets tabs have the local deck again that they had when the backup was made, as a
    synchronization goes on with another one (see ``decks.ensure_local_deck``). What the
    backup does not have of the present one stays there.
    """
    plan = found.plan
    for tab in found.tabs:
        decks = plan.other_decks_in_use[tab]
        former = decks_by_tab(plan.stored)[tab]["local_deck_id"]
        others = {*plan.local_decks[tab]} - {former}
        go_back_to_deck(start.present, start.stored, tab, others)
        since = {
            card_id
            for card_id in plan.cards & plan.known.keys()
            if plan.known[card_id].deck_id in decks
            and not found.has(plan.known[card_id])
        }
        start.kept.learn(_Kept(since, separate={tab}, aside={tab: decks}))


def _keep_apart(start: _Start, found: _OtherNotes) -> None:
    """
    Lets tabs keep their present deck next to the one in the backup.

    That one gets all of its notes back. Some may be in the present deck: the user refused
    to delete them when the spreadsheet got other rows, or moved them there.
    """
    plan, tabs = found.plan, {*found.tabs}
    present, cards = decks_by_tab(start.present), set()
    for tab in tabs:
        start.marks = _without_marks_of(start.marks, plan, start.stored, tab)
        if tab in decks_by_tab(start.stored):
            start.stored = without_notes(start.stored, tab)
        its = {
            card_id: plan.known[card_id]
            for card_id in plan.cards & plan.known.keys()
            if plan.known[card_id].certain_tab == tab
        }
        restored = {card.note_id for card in its.values() if found.has(card)}
        add_foreign_notes(present[tab], restored)
        cards |= {i for i, card in its.items() if card.note_id not in restored}
    start.kept.learn(_Kept(cards, tabs=tabs, separate=tabs))
