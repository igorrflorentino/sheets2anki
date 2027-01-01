"""Keeps cards that have nothing to ask out of the reviews.

The user may mark a row for synchronization before it has a question. It gets its notes like any
other row: all of them together tell which spreadsheet a deck belongs to. But until there is
something to ask, its card is blank, so it is suspended.

Anki keeps a mark in such a card, next to its review history. It tells that the add-on has
suspended it, and not the user, also on other computers and after a backup was restored.
"""

import json
import re
from collections.abc import Callable
from collections.abc import Iterable
from typing import Any

from . import templates_and_definitions as cols
from .cloze import has_cloze_deletion
from .naming import CLOZE
from .naming import REVERSE
from .note_types import added_card_types

# What Anki stores as the ``queue`` of a suspended card
_SUSPENDED = -1
# The mark. Other add-ons may have data of their own in a card, and Anki accepts no more than
# this many bytes for all of them.
_KEY, _BLANK = "s2a", "blank"
_MAX_BYTES = 100
# What an editor may leave behind in a field that looks empty
_NOTHING = re.compile(r"(?:\s|&nbsp;|</?(?:br|div)\s*/?>)*", re.IGNORECASE)


def is_blank(kind: str, text_of: Callable[[str], str]) -> bool:
    """
    Checks whether a card has nothing to ask, because its row has no question yet.

    Without one, the card may still ask about a topic or a concept, if there is anything about
    it on the back. That is not so for the cards of a cloze note: without clozes, Anki only
    shows an error. But version 3.0.3 also made such notes of rows that only have clozes in
    their answer, and these cards work. Reverse cards have a question of their own.

    Args:
        kind: See ``naming.KINDS``.
        text_of: Returns the text in the field or column with this name.
    """

    def has_any(names: Iterable[str]) -> bool:
        return any(not _NOTHING.fullmatch(text_of(name)) for name in names)

    if kind == REVERSE or has_any([cols.question]):
        return False
    if kind == CLOZE and not has_cloze_deletion(text_of(cols.answer)):
        return True
    return not (has_any(cols.SUBJECTS) and has_any([cols.answer, *cols.DETAILS]))


def suspend(col: Any, note: Any, kind: str) -> list[Any]:
    """
    Suspends the cards of a blank note, except those that the user has suspended, and those of
    card types that they have added: only the user knows when they want to see these.

    Returns:
        The cards that were not suspended before.
    """
    added = added_card_types(note.note_type(), kind)
    ours = [card for card in note.cards() if card.ord not in added]
    marked = [card for card in ours if card.queue != _SUSPENDED and _put_mark(card)]
    for card in marked:
        card.queue = _SUSPENDED
    if marked:
        # Both in one step. Besides, Anki's ``suspend_cards`` refuses to work in a collection
        # that still has its first scheduler.
        col.update_cards(marked)
    return marked


def resume(col: Any, note: Any) -> bool:
    """
    Brings back the cards of a note that ``suspend`` has suspended, with the due dates that
    they had before. If the new question has fewer clozes, those of the others still have
    nothing to ask.

    Returns:
        Whether there were any. The user may have brought them back themselves.
    """
    marked = [card for card in note.cards() if _KEY in _data_of(card)]
    if note.note_type()["type"] == 1:  # with clozes
        clozes = note.cloze_numbers_in_fields()
        marked = [card for card in marked if card.ord + 1 in clozes]
    suspended = [card.id for card in marked if card.queue == _SUSPENDED]
    if suspended:
        col.sched.unsuspend_cards(suspended)
    # The marks go last. If anything fails before that, the next synchronization goes on here.
    for card in marked:
        card.load()
        _remove_mark(card)
        col.update_card(card)
    return bool(suspended)


def marked_notes(col: Any) -> set[int]:
    """Returns the notes with cards that ``suspend`` has suspended."""
    return {*col.db.list(f"select nid from cards where data like '%{_KEY}%'")}


def is_suspended(card: Any) -> bool:
    """Checks whether it was the add-on that has suspended a card."""
    return card.queue == _SUSPENDED and _KEY in _data_of(card)


def is_suspended_by_user(card: Any) -> bool:
    """Checks whether it was not the add-on, but the user, or Anki because of its lapses."""
    return card.queue == _SUSPENDED and not is_suspended(card)


def _data_of(card: Any) -> dict[str, Any]:
    data: dict[str, Any] = json.loads(card.custom_data or "{}")
    return data


def _put_mark(card: Any) -> bool:
    """
    Puts the mark into a card, if there is room for it. Without that, nobody would know that
    the card has to come back.
    """
    data = _as_json({**_data_of(card), _KEY: _BLANK})
    if has_room := len(data.encode()) <= _MAX_BYTES:
        card.custom_data = data
    return has_room


def _remove_mark(card: Any) -> None:
    data = _data_of(card)
    del data[_KEY]
    card.custom_data = _as_json(data)


def _as_json(data: dict[str, Any]) -> str:
    # Anki does not accept escaped letters, such as "\u00e9", in the keys.
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"))
