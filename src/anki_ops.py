"""Collection helpers that address decks and notes by id.

Anki's search syntax treats ``_`` and ``*`` in deck and note type names as wildcards, so
``deck:"Bio_1"`` also matches "Bio-1". And ``col.decks.get(id)`` returns the *Default*
deck for an id that no longer exists. Both have deleted cards the user never meant to
touch, so code that reads or removes anything goes through these helpers instead.
"""

from collections import Counter
from collections import defaultdict
from collections.abc import Callable
from collections.abc import Iterable
from collections.abc import Iterator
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


def default_deck_tree_ids(col: Any) -> list[int]:
    """Returns the ids of Anki's Default deck and of what the user placed below it."""
    return [int(did) for did in col.decks.deck_and_child_ids(DEFAULT_DECK_ID)]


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


def card_ids_in_decks(
    col: Any, deck_ids: Iterable[int], note_type_ids: Iterable[int] | None = None
) -> list[int]:
    """Returns the cards that belong to these decks, optionally of some note types."""
    query = "select id from cards where {}"
    if note_type_ids is not None:
        mids = _placeholders(note_type_ids)
        query += f" and nid in (select id from notes where mid in ({mids}))"
    return _ids_from_cards(col, query, deck_ids)


def note_type_ids_in_decks(col: Any, deck_ids: Iterable[int]) -> list[int]:
    """Returns the note types of the notes with a card that belongs to these decks."""
    query = (
        "select distinct mid from notes where id in (select nid from cards where {})"
    )
    return _ids_from_cards(col, query, deck_ids)


def home_deck_id(card: Any) -> int:
    """Returns the deck a card belongs to, ignoring a temporary filtered deck."""
    return int(card.odid or card.did)


def empty_decks(col: Any, deck_ids: Iterable[int]) -> set[int]:
    """
    Returns those of these decks that have no cards, and nothing below them but others that
    have none. Cards that only visit a filtered deck belong to the one they came from.
    """
    empty = set(deck_ids)
    query = "select distinct case odid when 0 then did else odid end from cards"
    empty -= set(_ids_from_cards(col, query + " where {}", empty))
    return {did for did in empty if empty.issuperset(deck_tree_ids(col, did))}


def remove_decks(
    col: Any, deck_ids: Iterable[Any], keep_cards: Iterable[int] = ()
) -> int:
    """
    Removes decks with their cards, the same way Anki does: a note goes when its last
    card goes, and cards that only visit a filtered deck go home.

    Exactly these decks are removed. Anki also removes everything below a deck, so one
    that still contains a deck not in the list stays, without cards.

    Args:
        keep_cards: Cards that stay, and their decks with them.

    Returns:
        Number of notes removed.
    """
    doomed = {int(did) for did in deck_ids if own_deck(col, did)}
    before = int(col.note_count())
    cards = set(card_ids_in_decks(col, doomed)) - set(keep_cards)
    col.remove_cards_and_orphaned_notes(list(cards))
    if empty := empty_decks(col, doomed):
        col.decks.remove(list(empty))
    return before - int(col.note_count())


def remove_notes_from_decks(
    col: Any, note_ids: Iterable[int], deck_ids: Iterable[int]
) -> None:
    """
    Removes the cards of these notes that belong to these decks.

    A note goes with its last card. If the user moved one somewhere else, both stay.
    """
    in_decks = set(card_ids_in_decks(col, deck_ids))
    cards = [
        card_id
        for note_id in note_ids
        for card_id in col.card_ids_of_note(note_id)
        if card_id in in_decks
    ]
    col.remove_cards_and_orphaned_notes(cards)


def force_one_way_sync_if_restored(col: Any) -> None:
    """
    Keeps AnkiWeb from merging the collection if it has cards or notes again that had been
    deleted.

    Anki remembers what was deleted, and does not tell AnkiWeb a second time. So once the
    user deletes one of them again, the numbers of cards differ, and synchronizing fails
    with an error, on each device. Only a one-way synchronization makes all of them forget.
    """
    again = col.db.scalar(
        "select 1 from graves where type = 0 and oid in (select id from cards) "
        "or type = 1 and oid in (select id from notes) limit 1"
    )
    if again:
        col.set_schema_modified()


def forget_undo_history(col: Any) -> None:
    """
    Makes sure that nothing that happened so far can be undone, or done again.

    Anki keeps the steps of a transaction that was rolled back. "Undo" and "Redo" would
    apply them to a collection that never saw them.
    """
    # Anki drops the history when SQL changes the collection behind its back.
    col.db.execute("update cards set usn = usn where 0")


def reread_note_types(col: Any) -> None:
    """
    Makes Anki read the note types from the collection again.

    It keeps those it has read before, and does not notice when the import of a package or
    a transaction that is rolled back changes them.
    """
    col.models._clear_cache()


def in_transaction[T](col: Any, change: Callable[[], T]) -> T:
    """Undoes what a function changed in the collection if it raises something."""
    results: list[T] = []
    try:
        col.db.transact(lambda: results.append(change()))
    except BaseException:
        reread_note_types(col)
        # Anki would still offer to undo the steps, or to do them again.
        forget_undo_history(col)
        raise
    return results[0]


def remove_unused_note_types(col: Any, note_type_ids: Iterable[Any]) -> list[int]:
    """
    Removes the given note types when they are the add-on's own and hold no notes.

    Anki asks for a one-way AnkiWeb sync after a note type was removed.

    Returns:
        The ids of those that were removed. One that does not exist here is not among
        them, because it may be in the collection of another profile.
    """
    removed = []
    for raw_id in note_type_ids:
        note_type = col.models.get(int(raw_id))
        is_ours = note_type and note_type["name"].startswith(PREFIX)
        if is_ours and not col.models.use_count(note_type):
            col.models.remove(note_type["id"])
            removed.append(int(raw_id))
    return removed


def remove_empty_decks(
    col: Any, deck_ids: Iterable[int], keep: Iterable[Any] = ()
) -> int:
    """
    Removes those of the given decks that have no cards, deepest first.

    Anki also removes everything below a deck. So one stays if there is a card below it,
    or a deck that has to stay: filtered decks, which are empty most of the time, and
    Anki's Default deck.

    Args:
        keep: Further decks that stay even when empty.

    Returns:
        Number of decks removed.
    """
    kept = {DEFAULT_DECK_ID, *(int(did) for did in keep if did)}
    deepest_first = sorted(
        set(deck_ids), key=lambda did: col.decks.name(did).count("::"), reverse=True
    )
    removed = 0
    for did in deepest_first:
        tree = [int(d) for d in col.decks.deck_and_child_ids(did)]
        if kept.intersection(tree) or any(col.decks.is_filtered(d) for d in tree):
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


def notes_with_tag(col: Any, tag: str) -> set[int]:
    """
    Returns the notes with this tag, in any deck. In a damaged collection, some may have no
    note type any more. Anki cannot read these.
    """
    if not (notes := {*col.find_notes(f'"tag:{tag}"')}):
        return notes
    note_types = (int(entry.id) for entry in col.models.all_names_and_ids())
    return notes.intersection(note_ids_of_types(col, note_types))


def note_counts(col: Any, deck_ids: Iterable[int] | None = None) -> Counter[int]:
    """Returns the number of notes of each note type, optionally only in these decks."""
    if deck_ids is None:
        return Counter(dict(col.db.all("select mid, count() from notes group by mid")))
    query = "select mid from notes where id in (select nid from cards where {})"
    return Counter(_ids_from_cards(col, query, deck_ids))


def note_counts_by_deck(col: Any) -> dict[int, Counter[int]]:
    """Returns the number of notes of each note type in each deck that has cards."""
    query = (
        "select case odid when 0 then did else odid end, mid, count(distinct nid) "
        "from cards join notes on notes.id = nid group by 1, 2"
    )
    found: dict[int, Counter[int]] = defaultdict(Counter)
    for deck_id, note_type_id, count in col.db.all(query):
        found[deck_id][note_type_id] = count
    return found


def card_counts(col: Any, note_type_ids: Iterable[int]) -> Counter[int]:
    """Returns the number of cards of these note types in each deck."""
    query = (
        "select case odid when 0 then did else odid end, count() from cards "
        "where nid in (select id from notes where mid in ({})) group by 1"
    )
    return Counter(dict(col.db.all(query.format(_placeholders(note_type_ids)))))


def notes_by_deck(
    col: Any, note_type_ids: Iterable[int]
) -> dict[tuple[int, int], set[int]]:
    """
    Returns the notes of these note types by note type and deck. If the cards of a note are
    in several decks, only one of them counts.
    """
    query = (
        "select mid, min(case odid when 0 then did else odid end), nid "
        "from cards join notes on notes.id = nid where mid in ({}) group by nid"
    )
    found: dict[tuple[int, int], set[int]] = defaultdict(set)
    for note_type_id, deck_id, note_id in col.db.all(
        query.format(_placeholders(note_type_ids))
    ):
        found[note_type_id, deck_id].add(note_id)
    return found


def hold_all_notes_of(col: Any, deck_ids: Iterable[int], note_type_id: int) -> bool:
    """Checks whether no note of this note type is only in other decks."""
    notes = note_ids_of_types(col, [note_type_id])
    return set(notes) <= set(note_ids_in_decks(col, deck_ids))


def text_of(note: Any, name: str) -> str:
    """
    Returns the text of a note in a field, or "" if there is none: the user may have removed
    the field, and a damaged note may have too few texts until Anki checks the database.
    """
    try:
        return str(note[name])
    except (IndexError, KeyError):
        return ""


def texts_by_field(names: list[str], values: str) -> dict[str, str]:
    """
    Returns the texts of a note, as ``text_of`` does.

    Args:
        names: Those of all fields of its note type.
        values: What Anki stores for them in the database.
    """
    texts = zip(names, values.split("\x1f"), strict=False)
    return dict.fromkeys(names, "") | dict(texts)


def field_values(
    col: Any, note_ids: Iterable[int], *names: str
) -> Iterator[tuple[str, ...]]:
    """Yields the content of these fields, for each note that has all of them."""
    for note_id in note_ids:
        note = col.get_note(note_id)
        if all(name in note for name in names):
            yield tuple(text_of(note, name) for name in names)
