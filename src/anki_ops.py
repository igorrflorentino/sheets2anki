"""Collection helpers that address decks and notes by id.

Anki's search syntax treats ``_`` and ``*`` in deck and note type names as wildcards, so
``deck:"Bio_1"`` also matches "Bio-1". And ``col.decks.get(id)`` returns the *Default*
deck for an id that no longer exists. Both have deleted cards the user never meant to
touch, so code that reads or removes anything goes through these helpers instead.
"""

from collections.abc import Iterable
from typing import Any

from .naming import PREFIX

DEFAULT_DECK_ID = 1


def get_deck(col: Any, deck_id: Any) -> dict[str, Any] | None:
    """Returns the deck with this id, or None if it does not exist."""
    if not deck_id:
        return None
    deck: dict[str, Any] | None = col.decks.get(int(deck_id), default=False)
    return deck


def own_deck(col: Any, deck_id: Any) -> dict[str, Any] | None:
    """Like ``get_deck``, but never returns Anki's Default deck."""
    if not deck_id or int(deck_id) == DEFAULT_DECK_ID:
        return None
    return get_deck(col, deck_id)


def deck_tree_ids(col: Any, deck_id: Any) -> list[int]:
    """Returns the ids of a deck and all its subdecks (empty if it does not exist)."""
    if own_deck(col, deck_id) is None:
        return []
    return [int(did) for did in col.decks.deck_and_child_ids(int(deck_id))]


def _placeholders(ids: Iterable[int]) -> str:
    # The ids are integers from Anki; they never come from user text.
    return ",".join(str(int(i)) for i in ids)


def _ids_from_cards(col: Any, query: str, deck_ids: Iterable[int]) -> list[int]:
    """
    Runs a query for the cards that belong to these decks.

    A card in a filtered deck has its real deck in ``odid``. The filtered deck itself
    does not own it, even if it was created below one of these decks.

    Args:
        query: SQL with ``{}`` in place of the condition for the cards.
    """
    decks = _placeholders(deck_ids)
    if not decks:
        return []
    condition = f"((odid = 0 and did in ({decks})) or odid in ({decks}))"
    ids: list[int] = col.db.list(query.format(condition))
    return ids


def note_ids_in_decks(col: Any, deck_ids: Iterable[int]) -> list[int]:
    """Returns the notes with a card that belongs to these decks."""
    return _ids_from_cards(col, "select distinct nid from cards where {}", deck_ids)


def card_ids_in_decks(col: Any, deck_ids: Iterable[int]) -> list[int]:
    """Returns the cards that belong to these decks."""
    return _ids_from_cards(col, "select id from cards where {}", deck_ids)


def note_type_ids_in_decks(col: Any, deck_ids: Iterable[int]) -> list[int]:
    """Returns the note types of the notes with a card that belongs to these decks."""
    query = (
        "select distinct mid from notes where id in (select nid from cards where {})"
    )
    return _ids_from_cards(col, query, deck_ids)


def home_deck_id(card: Any) -> int:
    """Returns the deck a card belongs to, ignoring a temporary filtered deck."""
    return int(card.odid or card.did)


def remove_decks(col: Any, deck_ids: Iterable[Any]) -> int:
    """
    Removes decks with their cards, the same way Anki does: a note goes when its last
    card goes, and cards that only visit a filtered deck go home.

    Exactly these decks are removed. Anki also removes everything below a deck, so one
    that still contains a deck not in the list stays, without cards.

    Returns:
        Number of notes removed.
    """
    doomed = {int(did) for did in deck_ids if own_deck(col, did)}
    before = int(col.note_count())
    col.remove_cards_and_orphaned_notes(card_ids_in_decks(col, doomed))
    whole_trees = [did for did in doomed if doomed.issuperset(deck_tree_ids(col, did))]
    if whole_trees:
        col.decks.remove(whole_trees)
    return before - int(col.note_count())


def remove_unused_note_types(col: Any, note_type_ids: Iterable[Any]) -> list[int]:
    """
    Removes the given note types when they are the add-on's own and hold no notes.

    Anki asks for a one-way AnkiWeb sync after a note type was removed.

    Returns:
        Ids that no longer exist afterwards (removed now, or already missing).
    """
    gone = []
    for raw_id in note_type_ids:
        note_type = col.models.get(int(raw_id))
        if note_type is None:
            gone.append(int(raw_id))
        elif note_type["name"].startswith(PREFIX) and not col.models.use_count(
            note_type
        ):
            col.models.remove(note_type["id"])
            gone.append(int(raw_id))
    return gone


def remove_empty_subdecks(
    col: Any, deck_ids: Iterable[Any], keep: Iterable[Any] = ()
) -> int:
    """
    Removes subdecks without cards below each of the given decks, deepest first.

    Args:
        keep: Decks that stay even when empty, as do the decks above them. Filtered
            decks always stay: they are empty most of the time.

    Returns:
        Number of subdecks removed.
    """
    kept = {int(did) for did in keep if did}
    removed = 0
    for root_id in deck_ids:
        children = [did for did in deck_tree_ids(col, root_id) if did != int(root_id)]
        children.sort(key=lambda did: col.decks.name(did).count("::"), reverse=True)
        for did in children:
            tree = deck_tree_ids(col, did)
            if kept & set(tree) or any(col.decks.is_filtered(d) for d in tree):
                continue
            if not card_ids_in_decks(col, tree):
                col.decks.remove([did])
                removed += 1
    return removed


def add_on_note_type_ids(col: Any) -> set[int]:
    """Returns the note types created by the add-on, for any deck."""
    return {
        int(entry.id)
        for entry in col.models.all_names_and_ids()
        if entry.name.startswith(PREFIX)
    }


def note_ids_of_types(col: Any, note_type_ids: Iterable[int]) -> list[int]:
    """Returns the notes of these note types, in any deck."""
    ids = _placeholders(list(note_type_ids))
    return col.db.list(f"select id from notes where mid in ({ids})") if ids else []
