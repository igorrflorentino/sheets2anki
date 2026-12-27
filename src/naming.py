"""Names of the decks, note types and options groups that Sheets2Anki creates.

This is the only place that builds or parses those names. Deck and student names may
themselves contain the " - " separator, so parsing needs the known deck name; splitting
on the separator alone cannot tell "Ana - Silva" from deck "X - Ana", student "Silva".
"""

import unicodedata
from collections.abc import Iterable

ROOT_DECK = "Sheets2Anki"
PREFIX = f"{ROOT_DECK} - "
BASIC = "Basic"
CLOZE = "Cloze"
REVERSE = "Reverse"
KINDS = (BASIC, CLOZE, REVERSE)

SHARED_OPTIONS = f"{PREFIX}Default Options"
ROOT_OPTIONS = f"{PREFIX}Root Options"


def nfc(text: str) -> str:
    """Returns text in the Unicode form Anki stores. Names only compare equal in it."""
    return unicodedata.normalize("NFC", text)


def note_type_name(deck: str, student: str | None, kind: str) -> str:
    """Builds ``Sheets2Anki - {deck} - {student} - {kind}``."""
    middle = f"{deck} - {student}" if student else deck
    return f"{PREFIX}{middle} - {kind}"


def parse_note_type_name(
    name: str, deck: str | None, students: Iterable[str] = ()
) -> tuple[str | None, str] | None:
    """
    Splits a note type name into student and kind.

    Args:
        name: Note type name.
        deck: Remote name of the deck it belongs to, when known.
        students: Known students, used when the name does not start with ``deck``
            (for example after an interrupted rename).

    Returns:
        ``(student, kind)``, with student None for a note type without one, or None
        when the name does not belong to the add-on or cannot be split safely.
    """
    kind = next((k for k in KINDS if name.endswith(f" - {k}")), None)
    if kind is None or not name.startswith(PREFIX):
        return None
    middle = name[len(PREFIX) : -len(f" - {kind}")]
    if deck:
        if middle == deck:
            return None, kind
        if middle.startswith(f"{deck} - "):
            return middle[len(deck) + 3 :], kind
    matches = [s for s in students if s and middle.endswith(f" - {s}")]
    if matches:
        return max(matches, key=len), kind
    return None


def options_group_name(mode: str, deck: str | None) -> str | None:
    """Returns the options group for a deck, or None in manual mode."""
    if mode == "manual":
        return None
    if mode == "individual" and deck:
        return f"{PREFIX}{deck}"
    return SHARED_OPTIONS


def local_deck_name(remote_name: str) -> str:
    """Returns the default local deck name for a remote deck."""
    return f"{ROOT_DECK}::{remote_name}"
