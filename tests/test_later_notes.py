"""What the notes that were created since a backup tell about its settings (later_notes.py)."""

import copy

import pytest

from src import config_manager as cm
from src import naming
from src import note_type_marks
from src.later_notes import LaterNotes

pytestmark = pytest.mark.integration

ROWS = [
    ("1", "First?", "A", "true", "Ana"),
    ("2", "Second?", "A", "true", "Ana"),
    ("1", "First?", "A", "true", "Bia"),
]
# When the backup was made, in seconds. The id of a note is a time in milliseconds.
CREATED = 1_000
TAB = "SHEET1#"


class Collection:
    """A deck with three notes, and settings of a backup that know it."""

    def __init__(self, col, deck) -> None:
        self.col, self.deck = col, deck
        self.deck_id = deck.deck_id
        self.notes = {key: note.id for key, note in deck.notes().items()}
        self.types = {key: str(note.mid) for key, note in deck.notes().items()}
        self.stored = cm.get_meta()
        deck.forget()

    def set_older(self, *keys):
        """The other notes were created since the backup."""
        for number, (key, note_id) in enumerate(self.notes.items()):
            new_id = (1 if key in keys else 1_000_001) + number
            self.col.db.execute("update notes set id = ? where id = ?", new_id, note_id)
            self.col.db.execute(
                "update cards set nid = ? where nid = ?", new_id, note_id
            )
            self.notes[key] = new_id

    def judge(self, created=CREATED):
        later_notes = LaterNotes(self.col, cm.get_meta(), self.stored, created)
        before = copy.deepcopy(self.stored)
        info = later_notes.without_replaced()["decks"]["SHEET1"]
        assert self.stored == before
        deck = self.col.decks.get(self.deck_id)
        known = {key for key, i in self.types.items() if i in info["note_types"]}
        foreign = cm.foreign_notes(info)
        return {
            "is replaced": later_notes.have_replaced(TAB, deck),
            "deck": info["local_deck_id"] == self.deck_id,
            "note types": sorted({key.split("_")[0] for key in known}),
            "foreign": sorted(key for key, i in self.notes.items() if i in foreign),
        }


@pytest.fixture
def collection(col, connect, students):
    students("Ana", "Bia")
    deck = connect()
    deck.sync(*ROWS)
    deck.as_in_303()
    return Collection(col, deck)


ALL_KNOWN = {
    "is replaced": False,
    "deck": True,
    "note types": ["Ana", "Bia"],
    "foreign": [],
}
NOTHING_KNOWN = {"is replaced": True, "deck": False, "note types": [], "foreign": []}


def test_all_were_there(collection):
    collection.set_older("Ana_1", "Ana_2", "Bia_1")
    assert collection.judge() == ALL_KNOWN


def test_none_was_there(collection):
    collection.set_older()
    assert collection.judge() == NOTHING_KNOWN


def test_a_backup_without_a_date(collection):
    collection.set_older()
    assert collection.judge(created=None) == ALL_KNOWN


def test_nobody_knows_the_note_types(collection):
    """Version 3.0.3 may have lost track of them. Their names tell that they matter."""
    collection.set_older()
    collection.stored["decks"]["SHEET1"]["note_types"] = {}
    assert collection.judge() == NOTHING_KNOWN


def test_one_student_has_none_from_that_time(collection):
    collection.set_older("Bia_1")
    assert collection.judge() == {
        **ALL_KNOWN,
        "note types": ["Bia"],
        "foreign": ["Ana_1", "Ana_2"],
    }


def test_a_note_type_with_an_older_note(collection):
    collection.set_older("Ana_1")
    assert collection.judge() == {
        **ALL_KNOWN,
        "note types": ["Ana"],
        "foreign": ["Ana_2", "Bia_1"],
    }


def test_a_note_made_by_hand(col, collection):
    """Its ID does not start with a student, so it is not from any spreadsheet."""
    collection.set_older("Ana_1")
    note = col.get_note(collection.notes["Ana_1"])
    note["ID"] = "7"
    col.update_note(note)

    assert collection.judge() == NOTHING_KNOWN


@pytest.mark.parametrize("is_deeper", [False, True])
def test_an_older_note_was_moved_into_the_deck(col, collection, is_deeper):
    """
    The add-on puts all notes into subdecks on a certain level. So it tells nothing about the
    deck, but its note type is still that of the spreadsheet.
    """
    collection.set_older("Ana_1")
    note = col.get_note(collection.notes["Ana_1"])
    deck_id = collection.deck_id
    if is_deeper:
        deck_id = col.decks.id(f"{col.decks.name(note.cards()[0].did)}::Mine")
    col.set_deck(note.card_ids(), deck_id)

    assert collection.judge() == {
        "is replaced": True,
        "deck": False,
        "note types": ["Ana"],
        "foreign": ["Ana_2"],
    }


def test_notes_in_a_filtered_deck(col, collection):
    """They come back from there."""
    collection.set_older()
    deck_id = col.decks.new_filtered("Now")
    filtered = col.decks.get(deck_id)
    filtered["terms"] = [["", 100, 0]]
    col.decks.save(filtered)
    col.sched.rebuild_filtered_deck(deck_id)
    assert {col.get_card(i).did for i in col.find_cards("")} == {deck_id}

    assert collection.judge() == NOTHING_KNOWN


def test_fields_in_another_order(col, collection):
    collection.set_older("Bia_1")
    for note_type_id in {*map(int, collection.types.values())}:
        note_type = col.models.get(note_type_id)
        col.models.reposition_field(note_type, note_type["flds"][0], 3)
        col.models.update_dict(note_type)

    assert collection.judge()["foreign"] == ["Ana_1", "Ana_2"]


def test_a_deck_without_notes(col, collection):
    """It may be the one that the spreadsheet had."""
    col.remove_notes([*collection.notes.values()])
    assert collection.judge() == ALL_KNOWN


def test_a_deleted_note_type(col, collection):
    """Nothing is wrong with what the settings tell of it."""
    collection.set_older("Bia_1")
    note_type_id = int(collection.types["Ana_1"])
    col.models.remove(note_type_id)

    assert collection.judge() == ALL_KNOWN


def test_the_field_with_the_id_was_renamed(col, collection):
    """Then it is not possible to tell what is from the add-on."""
    collection.set_older("Bia_1")
    note_type = col.models.get(int(collection.types["Ana_1"]))
    note_type["flds"][0]["name"] = "Number"
    col.models.update_dict(note_type)

    assert collection.judge() == ALL_KNOWN


class TestKnownNow:
    """The present settings, or the marks, tell more than the backup."""

    @pytest.fixture
    def connected(self, connect, collection):
        collection.set_older()
        connected = connect()
        assert connected.deck_id == collection.deck_id
        return connected

    def test_the_deck(self, connected, collection):
        """So the notes in it are those of the spreadsheet, and so are their types."""
        assert connected.info["note_types"] == {}
        assert collection.judge() == ALL_KNOWN

    def test_notes_that_are_unclear(self, connected, collection):
        """They prove nothing, although they are in that deck."""
        ids = [collection.notes[key] for key in ("Ana_1", "Ana_2")]
        cm.update_deck_info(connected.key, unclear_notes={cm.ANY_NOTE_TYPE: ids})

        assert collection.judge() == {**ALL_KNOWN, "note types": ["Bia"]}

        ids.append(collection.notes["Bia_1"])
        cm.update_deck_info(connected.key, unclear_notes={cm.ANY_NOTE_TYPE: ids})
        # Nobody has to learn what the present settings know of the deck.
        judged = {**NOTHING_KNOWN, "deck": True}
        assert collection.judge() == judged

    def test_a_note_type_that_was_not_examined(self, connect, collection):
        """There is nothing to learn from the backup about this one either."""
        collection.set_older()
        note_type_id = collection.types["Ana_1"]
        cm.update_deck_info(
            connect("SHEET1", "Physics").key, note_types={note_type_id: "Mine"}
        )

        assert collection.judge() == {**NOTHING_KNOWN, "note types": ["Ana"]}

    def test_the_deck_of_another_one(self, connect, collection):
        collection.set_older("Bia_1")
        other = connect("SHEET2")
        assert other.deck_id == collection.deck_id

        assert collection.judge() == {**ALL_KNOWN, "note types": ["Bia"]}

    @pytest.mark.parametrize("where", ["present", "stored"])
    def test_an_examined_note_type(self, connect, collection, where):
        """This version gives it to nobody else."""
        collection.set_older()
        stored = collection.stored["decks"]["SHEET1"]
        note_type_id = collection.types["Ana_1"]
        unclear = {note_type_id: [collection.notes["Ana_2"]]}
        if where == "present":
            known = {note_type_id: stored["note_types"][note_type_id]}
            deck = connect("SHEET1", "Physics")
            cm.update_deck_info(deck.key, note_types=known, unclear_notes=unclear)
        else:
            stored["unclear_notes"] = unclear

        # What is unclear already is not judged again.
        judged = {**ALL_KNOWN, "note types": ["Ana"], "foreign": ["Bia_1"]}
        assert collection.judge() == judged

    @pytest.mark.parametrize("tab", [TAB, "SHEET2#"])
    def test_a_marked_note_type(self, col, collection, tab):
        """It proves something, or its notes are certainly those of another one."""
        collection.set_older()
        note_type_id = int(collection.types["Ana_1"])
        note_type_marks.put_mark(col, note_type_id, tab, "Ana", naming.BASIC)

        judged = collection.judge()

        if tab == TAB:
            assert judged == {**ALL_KNOWN, "note types": ["Ana"], "foreign": ["Bia_1"]}
        else:
            assert judged == {**NOTHING_KNOWN, "note types": ["Ana"]}
