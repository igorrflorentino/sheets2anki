"""Importing the package of a backup into a collection that still has some of its notes.

A restore keeps the cards that the backup does not have, and those that the user moved to
other decks. So their notes stay, too. Anki's importer would only add to them what they
lack: it leaves out a card if another one of the note has its number, generates new cards
instead of using those in the package while it merges note types, and imports nothing at all
if a note has a note type of another kind now.

So during the import, no note looks like one in the package. After that, each note that
stayed and its twin from the package become one.
"""

from collections import defaultdict
from collections.abc import Container
from collections.abc import Iterable
from typing import Any
from typing import NamedTuple

from . import anki_ops
from .remote_deck import comparable
from .templates_and_definitions import NOTE_FIELDS
from .templates_and_definitions import identifier
from .templates_and_definitions import question

# What the notes that exist have at the end of their guids meanwhile. Their ids are negative.
_ASIDE = " aside"

# The name of a card type, or the number of a cloze
_CardType = str | int


class BackupError(Exception):
    """A backup could not be created or restored. The message is meant for the user."""


class ImportFailed(BackupError):
    """Anki could not import the decks, or not without damage."""

    def __init__(self, reason: object) -> None:
        super().__init__(
            f"The decks in the backup cannot be imported. It may be damaged.\n\n{reason}"
        )


class Twin(NamedTuple):
    """What a package has of a note that existed before the import."""

    note_id: int
    note_type_ids: set[int]  # its id, and the one in the package if that is another
    deck_id: int  # of its first card
    row: tuple[str, str]  # the key and the question, as ``comparable`` returns it


class Imported(NamedTuple):
    """The notes in a package, after it was imported."""

    notes: set[int]  # All of them, also those that existed before
    twins: dict[int, Twin]  # of those that existed before
    restored: set[int]  # Those that have the content they have in the package
    incomplete: set[int]  # Those in the collection that had already lacked some cards


def import_next_to(
    col: Any, path: str, merge_note_types: bool, replaced: set[int]
) -> Imported:
    """
    Imports an Anki package into a collection with some notes that may be in it, too. All
    cards that exist stay.

    Args:
        merge_note_types: Adapt the note types that changed since the backup, for example
            because the user added a field. Otherwise Anki adds those of the backup under
            another name.
        replaced: The notes that get the content they have in the package, if they still
            exist. The others only get back what they lack: cards, and the texts in fields
            that were removed since.

    Raises:
        ImportFailed: What was changed has to be undone.
    """
    before = _NoteTypes(col)
    own_note_types = _own_note_types(col)
    cards = {*col.db.list("select id from cards")}
    incomplete = _incomplete_notes(col)
    # If the id of a note is taken, Anki also mixes up the card types of its cards.
    col.db.execute("update notes set guid = guid || ?, id = -id", _ASIDE)
    col.db.execute("update cards set nid = -nid")
    _import_package(col, path, merge_note_types)
    cards.update(col.db.list("select id from cards where nid > 0"))
    _keep_own_note_types(col, own_note_types)
    # While Anki changes note types, it generates all missing cards of the notes. They would
    # be in the place of those in the package, or hide that some are missing.
    now = col.db.list("select id from cards")
    generated = [(card_id,) for card_id in now if card_id not in cards]
    col.db.executemany("delete from cards where id = ?", generated)
    present = dict(col.db.all("select guid, id from notes where id < 0"))
    imported = dict(col.db.all("select guid, id from notes where id > 0"))
    twins = {
        note_id: present[guid + _ASIDE]
        for guid, note_id in imported.items()
        if guid + _ASIDE in present
    }
    _give_present_note_types(col, twins)
    in_package = _read_twins(col, twins)
    # Its question, or the user, may have given a note another type since. Then it stays as
    # it is.
    types = dict(col.db.all("select id, mid from notes"))
    same = {i: note_id for i, note_id in twins.items() if types[i] == types[note_id]}
    _unite_cards(col, same)
    changed = _unite_contents(col, same, replaced, before)
    col.db.executemany("delete from cards where nid = ?", [(i,) for i in twins])
    col.db.executemany("delete from notes where id = ?", [(i,) for i in twins])
    _put_back(col)
    col.after_note_updates(changed, mark_modified=True, generate_cards=False)
    for note_type_id in _NoteTypes(col).fields.keys() - before.fields.keys():
        if not col.models.use_count(col.models.get(note_type_id)):
            col.models.remove(note_type_id)

    guids = col.db.all("select id, guid from notes")
    notes = {note_id for note_id, guid in guids if guid in imported}
    stayed, united = ({-i for i in found.values()} for found in (twins, same))
    restored = (notes - stayed) | (united & replaced)
    return Imported(notes, in_package, restored, incomplete)


def _import_package(col: Any, path: str, merge_note_types: bool) -> None:
    from anki.collection import ImportAnkiPackageOptions
    from anki.collection import ImportAnkiPackageRequest

    options = ImportAnkiPackageOptions(
        merge_notetypes=merge_note_types, with_scheduling=True, with_deck_configs=True
    )
    try:
        request = ImportAnkiPackageRequest(package_path=path, options=options)
        col.import_anki_package(request)
    except Exception as e:
        raise ImportFailed(e) from e
    anki_ops.reread_note_types(col)


def _own_note_types(col: Any) -> list[dict[str, Any]]:
    """Returns the user's own note types."""
    of_add_on = anki_ops.add_on_note_type_ids(col)
    return [n for n in col.models.all() if int(n["id"]) not in of_add_on]


def _is_same_part(part: dict[str, Any], other: dict[str, Any]) -> bool:
    """
    Checks whether Anki takes two fields, or two card types, for the same one. Those from
    older versions have no id.
    """
    if part.get("id") and other.get("id"):
        return bool(part["id"] == other["id"])
    return bool(part["name"] == other["name"])


def _has_same_parts(note_type: dict[str, Any], other: dict[str, Any]) -> bool:
    """Checks whether two versions of a note type have the same fields and card types."""
    return all(
        len(note_type[key]) == len(other[key])
        and all(map(_is_same_part, note_type[key], other[key]))
        for key in ("flds", "tmpls")
    )


def _keep_own_note_types(col: Any, note_types: list[dict[str, Any]]) -> None:
    """
    Gives the user's own note types the names and the design back that they had before an
    import. The package may have newer ones if the backup comes from another computer. Anki
    then uses these for all notes with the note type, in other decks, too.

    Args:
        note_types: What ``_own_note_types`` returned before.

    Raises:
        ImportFailed: Such notes would also get back what the user has removed.
    """
    models = col.models
    changed = [n for n in note_types if models.get(n["id"]) != n]
    if not all(_has_same_parts(models.get(n["id"]), n) for n in changed):
        raise ImportFailed("Some of your own note types would change.")

    def store(note_type: dict[str, Any], suffix: str = "") -> None:
        renamed = {**note_type, "name": note_type["name"] + suffix}
        models.update_dict(renamed, skip_checks=True)

    # One that is new here may have the name of one of these now. And if fields have other
    # names there, Anki also changes these in the design, but not the second time.
    names = {n["name"].casefold() for n in changed}
    for note_type in changed:
        store(note_type, _ASIDE)
    for note_type in models.all():
        if note_type["name"].casefold() in names:
            store(note_type, "+")
    for note_type in changed:
        store(note_type)


class _NoteTypes:
    """The names in the note types of the collection, as they are at the moment."""

    def __init__(self, col: Any) -> None:
        note_types = {int(note_type["id"]): note_type for note_type in col.models.all()}
        self.fields = {
            i: [field["name"] for field in note_type["flds"]]
            for i, note_type in note_types.items()
        }
        # Empty if the cards are clozes: these only have numbers.
        self.card_types = {
            i: [] if note_type["type"] else [t["name"] for t in note_type["tmpls"]]
            for i, note_type in note_types.items()
        }
        self.originals = {
            i: {i, note_type.get("originalId")} - {None}
            for i, note_type in note_types.items()
        }

    def name_of(self, note_type_id: int, number: int) -> _CardType:
        names = self.card_types[note_type_id]
        return names[number] if number < len(names) else number

    def number_of(self, note_type_id: int, card_type: _CardType) -> int | None:
        if isinstance(card_type, int):
            return card_type
        names = self.card_types[note_type_id]
        return names.index(card_type) if card_type in names else None

    def are_versions(self, first: int, second: int) -> bool:
        """
        Checks whether Anki added one of these note types with the notes of the other one,
        because it was not allowed to merge the two.
        """
        return not self.originals[first].isdisjoint(self.originals[second])


def _give_present_note_types(col: Any, twins: dict[int, int]) -> None:
    """
    If Anki had to add another version of a note type, gives its notes the one that their
    twins have, unless they would lose something.

    Args:
        twins: The notes that existed before the import, with the ids they have meanwhile,
            by the id of the one from the package.
    """
    note_types = _NoteTypes(col)
    query = "select mid, flds from notes where id = ?"
    for restored, note_id in twins.items():
        then, content = col.db.first(query, restored)
        now, _ = col.db.first(query, note_id)
        if then == now or not note_types.are_versions(then, now):
            continue
        fields = note_types.fields[now]
        texts = anki_ops.texts_by_field(note_types.fields[then], content)
        numbers = [
            (note_types.number_of(now, note_types.name_of(then, number)), card_id)
            for card_id, number in col.db.all(
                "select id, ord from cards where nid = ?", restored
            )
        ]
        lost = {name for name, text in texts.items() if text}.difference(fields)
        if lost or any(number is None for number, _ in numbers):
            continue
        content = "\x1f".join(texts.get(name, "") for name in fields)
        change = "update notes set mid = ?, flds = ? where id = ?"
        col.db.execute(change, now, content, restored)
        col.db.executemany("update cards set ord = ? where id = ?", numbers)


def _read_twins(col: Any, twins: dict[int, int]) -> dict[int, Twin]:
    """
    Returns what the package has of the notes that existed before, by their own ids.

    Args:
        twins: See ``_give_present_note_types``.
    """
    note_types = _NoteTypes(col)
    query = (
        "select n.mid, n.flds, case c.odid when 0 then c.did else c.odid end"
        " from notes n join cards c on c.nid = n.id where n.id = ? order by c.ord"
    )
    found = {}
    for restored, note_id in twins.items():
        note_type_id, content, deck_id = col.db.first(query, restored)
        texts = anki_ops.texts_by_field(note_types.fields[note_type_id], content)
        row = texts.get(identifier, ""), comparable(texts.get(question, ""))
        ids = note_types.originals[note_type_id]
        found[-note_id] = Twin(restored, ids, deck_id, row)
    return found


def _unite_cards(col: Any, twins: dict[int, int]) -> None:
    """
    Gives notes the cards that they lack from their twins, which have the same note type.

    Args:
        twins: See ``_give_present_note_types``.
    """
    found: dict[int, dict[int, int]] = defaultdict(dict)
    for card_id, note_id, number in col.db.execute("select id, nid, ord from cards"):
        found[note_id][number] = card_id
    moved = [
        (note_id, card_id)
        for restored, note_id in twins.items()
        for number, card_id in found[restored].items()
        if number not in found[note_id]
    ]
    col.db.executemany("update cards set nid = ? where id = ?", moved)


def _unite_contents(
    col: Any, twins: dict[int, int], replaced: Container[int], before: _NoteTypes
) -> list[int]:
    """
    Gives notes the content of their twins, which have the same note type, or only what they
    lack (see ``import_next_to``).

    If the user wrote something into a field of their own that was empty then, or did not
    exist, it stays.

    Args:
        twins: See ``_give_present_note_types``.
        before: The note types before the import.

    Returns:
        The notes that were changed, with their own ids.
    """
    note_types = _NoteTypes(col)
    query = "select mid, flds, tags from notes where id = ?"
    changes = []
    for restored, note_id in twins.items():
        note_type_id, content, tags = col.db.first(query, restored)
        _, own_content, own_tags = col.db.first(query, note_id)
        fields = note_types.fields[note_type_id]
        then = anki_ops.texts_by_field(fields, content)
        now = anki_ops.texts_by_field(fields, own_content)
        if -note_id in replaced:
            own = {name: now[name] for name in fields if name not in NOTE_FIELDS}
            texts = then | {name: then[name] or text for name, text in own.items()}
        else:
            is_back = {*fields}.difference(before.fields[note_type_id])
            texts, tags = now | {name: then[name] for name in is_back}, own_tags
        content = "\x1f".join(texts.values())
        if (content, tags) != (own_content, own_tags):
            changes.append((content, tags, note_id))
    col.db.executemany("update notes set flds = ?, tags = ? where id = ?", changes)
    return [-note_id for *_, note_id in changes]


def _put_back(col: Any) -> None:
    """
    Gives the notes that existed before the import their guids and ids again. If one from
    the package has such an id, it gets another one.
    """
    imported = col.db.list("select id from notes where id > 0")
    present = {-i for i in col.db.list("select id from notes where id < 0")}
    taken = present.union(imported)
    new_ids = []
    for note_id in imported:
        if note_id in present:
            new_id = note_id
            while new_id in taken:
                new_id += 999  # Like Anki
            taken.add(new_id)
            new_ids.append((new_id, note_id))
    col.db.executemany("update notes set id = ? where id = ?", new_ids)
    col.db.executemany("update cards set nid = ? where nid = ?", new_ids)
    col.db.execute(
        "update notes set id = -id, guid = substr(guid, 1, length(guid) - ?)"
        " where id < 0",
        len(_ASIDE),
    )
    col.db.execute("update cards set nid = -nid where nid < 0")


def _incomplete_notes(col: Any) -> set[int]:
    """
    Returns the notes without a card of some card type. Those with clozes do not count: which
    cards they have depends on the text.
    """
    card_types = {
        int(note_type["id"]): len(note_type["tmpls"])
        for note_type in col.models.all()
        if not note_type["type"]
    }
    rows = col.db.execute(
        "select n.id, n.mid, count() from notes n join cards c on c.nid = n.id"
        " group by n.id"
    )
    return {
        note_id
        for note_id, note_type_id, count in rows
        if count < card_types.get(note_type_id, 0)
    }


def generate_missing_cards(col: Any, imported: Imported) -> None:
    """
    Gives notes a card of each card type that is new for them, like Anki does whenever one is
    added: the user may have added it since the backup, or the backup has brought it back.

    Notes that stayed with only some of their cards get none for the others. Those were
    replaced with the cards of another note in the backup.
    """
    lacking = _incomplete_notes(col) - (imported.incomplete - imported.notes)
    col.after_note_updates([*lacking], mark_modified=False, generate_cards=True)


def give_new_guids(col: Any, note_ids: Iterable[int]) -> None:
    """
    Lets a package add other notes next to these. Two notes with the same guid count as the
    same one, whatever they contain now.
    """
    from anki.utils import guid64

    notes = [col.get_note(note_id) for note_id in note_ids]
    for note in notes:
        note.guid = guid64()
    col.update_notes(notes)
