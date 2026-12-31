"""Names of the decks, note types, options groups and notes that Sheets2Anki creates.

This is the only place that builds or parses those names. Deck and student names may
themselves contain the " - " separator, so parsing needs the known deck name; splitting
on the separator alone cannot tell "Ana - Silva" from deck "X - Ana", student "Silva".
"""

import re
import unicodedata
from collections.abc import Container
from collections.abc import Iterable
from typing import NamedTuple

ROOT_DECK = "Sheets2Anki"
PREFIX = f"{ROOT_DECK} - "
BASIC = "Basic"
CLOZE = "Cloze"
REVERSE = "Reverse"
KINDS = (BASIC, CLOZE, REVERSE)

REVERSE_SUFFIX = "_REV"

# The end of a note type's name. Anki adds one of the signs to a name it has already.
KIND_ENDING = re.compile(rf" - ({'|'.join(KINDS)})(?:\++|(?:-[0-9a-f]{{5}})+)?$")
# The end of a remote name, if another connected spreadsheet has the same title
_CONFLICT = r" #conflict\d+"

SHARED_OPTIONS = f"{PREFIX}Default Options"
ROOT_OPTIONS = f"{PREFIX}Root Options"


def nfc(text: str) -> str:
    """Returns text in the Unicode form Anki stores. Names only compare equal in it."""
    return unicodedata.normalize("NFC", text)


def folded(text: str) -> str:
    """Returns text in a form in which names only differ if Anki tells them apart."""
    return nfc(text).strip().casefold()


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


def title_of(remote_name: str) -> str:
    """Returns the title of a spreadsheet, given the name it has in the add-on."""
    return re.sub(f"{_CONFLICT}$", "", remote_name)


def numbered_name(title: str, number: int) -> str:
    """Returns the remote name of a spreadsheet if others with its title are connected."""
    return f"{title} #conflict{number}"


def split_note_type_name(name: str, title: str) -> tuple[str | None, str] | None:
    """
    Like ``parse_note_type_name``, for a note type that is not registered, given the title
    of a spreadsheet it may belong to.

    Its name may have an addition: if there are two spreadsheets with the same title, that
    depends on which one was connected first.
    """
    ending = KIND_ENDING.search(name)
    if ending is None or not name.startswith(PREFIX):
        return None
    middle = re.fullmatch(
        rf"{re.escape(title)}(?:{_CONFLICT})?(?: - (.+))?",
        name[len(PREFIX) : ending.start()],
        re.IGNORECASE,  # as Anki compares names
    )
    return (middle[1], ending[1]) if middle else None


def title_in(name: str, student: str, kind: str) -> str | None:
    """
    Returns the title in the name of a note type, given for whom it was made, or None if the
    user renamed it.
    """
    ending = KIND_ENDING.search(name)
    if ending is None or ending[1] != kind or not name.startswith(PREFIX):
        return None
    title, separator, _ = name[len(PREFIX) : ending.start()].rpartition(f" - {student}")
    return title_of(title) if separator else None


def series_of(name: str, title: str) -> tuple[str, bool]:
    """
    Returns what note types made for the same spreadsheet have in common, given the title it
    has, even if there are others with this title.
    """
    split = split_note_type_name(name, title)
    ending = KIND_ENDING.search(name)
    if split is None or ending is None:
        return "", False
    student, kind = split
    start = name[: ending.start()]
    return start.removesuffix(f" - {student}"), ending[0] != f" - {kind}"


class KeyParts(NamedTuple):
    """The parts of a note's ID field."""

    student: str
    row_id: str
    is_reverse: bool


def note_key(student: str, row_id: str, kind: str) -> str:
    """Builds the ID field of a note: ``{student}_{row id}``, with ``_REV``."""
    return f"{student}_{row_id}{REVERSE_SUFFIX if kind == REVERSE else ''}"


def key_prefix(student: str) -> str:
    """Returns how the keys of a student's notes start, once they are ``folded``."""
    return f"{folded(student)}_"


def split_key(key: str, known_ids: Container[str]) -> list[KeyParts]:
    """
    Returns every way to split a note key so that its row id is a known one.

    "Ana_B_1" may be row "1" of student "Ana_B" or row "B_1" of student "Ana".
    """
    bases = [(key, False)]
    if key.endswith(REVERSE_SUFFIX):
        bases.append((key.removesuffix(REVERSE_SUFFIX), True))
    return [
        KeyParts(base[:position], base[position + 1 :], is_reverse)
        for base, is_reverse in bases
        for position, character in enumerate(base)
        if character == "_" and base[position + 1 :] in known_ids
    ]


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
