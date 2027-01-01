"""
Backups with notes of a spreadsheet that their settings do not know.

Version 3.0.3 forgot a spreadsheet when it was disconnected, but left its notes in Anki. The
next one with the same title got its deck and its note types, and replaced its notes. After a
restore, both have notes again, and only their questions tell whose they are.
"""

import dataclasses
from pathlib import Path

import pytest

from src import anki_ops
from src import backup_system as bs
from src import config_manager as cm
from src import decks
from src import naming
from src.note_type_marks import put_mark
from src.note_types import create_model
from tests.backups import deck_name
from tests.backups import old_backup
from tests.conftest import ConnectedDeck
from tests.test_backup_import import NoteType

pytestmark = pytest.mark.integration

DECK = "Sheets2Anki::Biology"
FIRST = [(str(i), f"First {i}?", "A", "true", "Ana") for i in range(1, 6)]
SECOND = [(str(i), f"Second {i}?", "B", "true", "Ana") for i in range(3, 8)]
CORRECTED = [(i, f"{question} Really?", *others) for i, question, *others in FIRST]


def notes_in(col, deck=DECK):
    """The questions of the notes in a deck, with the number of reviews."""
    tree = anki_ops.deck_tree_ids(col, col.decks.id_for_name(deck))
    notes = map(col.get_note, anki_ops.note_ids_in_decks(col, tree))
    return sorted((note["QUESTION"], note.cards()[0].reps) for note in notes)


def studied(rows, reviews):
    return [(row[1], reviews) for row in rows]


def register(connected, note_type_id):
    """Version 3.0.3 did so after a synchronization."""
    name = naming.note_type_name("Biology", "Ana", naming.BASIC)
    registered = {**connected.info["note_types"], str(note_type_id): name}
    connected.as_in_303(note_types=registered)


@dataclasses.dataclass
class History:
    second: ConnectedDeck
    before: Path  # The backup from before the second spreadsheet was connected
    after: Path  # The one from after that, but before it was synchronized


@pytest.fixture
def sheet(col, connect, students, study, tmp_path):
    """
    The first spreadsheet. Each card was reviewed once, and the notes have a field of the
    user's own.
    """
    cm.set_auto_backup_config(directory=str(tmp_path / "backups"))
    students("Ana")
    connected = connect("SHEET1")
    connected.sync(*FIRST)
    [note_type_id] = connected.info["note_types"]
    note_type = col.models.get(int(note_type_id))
    col.models.add_field(note_type, col.models.new_field("Mine"))
    col.models.update_dict(note_type)
    for note in connected.notes().values():
        study(note, reviews=1)
    # The ids are the time in milliseconds. What is restored later is not from today.
    col.db.execute("update cards set id = id - 10000, nid = nid - 10000")
    col.db.execute("update notes set id = id - 10000")
    return connected


@pytest.fixture
def make_history(col, connect, study, sheet, tmp_path):
    """
    The second one replaced the notes of the first one: they were deleted, and others
    created, or they got another content. Each of its cards was reviewed twice.
    """

    def make(notes_were: str, rows=SECOND) -> History:
        [note_type_id] = sheet.info["note_types"]
        notes = list(sheet.notes().values())
        sheet.forget()
        old_backup(col, tmp_path / "before.zip")
        second = connect("SHEET2")
        old_backup(col, tmp_path / "after.zip")

        if notes_were == "created":
            col.remove_notes([note.id for note in notes])
        for note, row in zip(notes, rows, strict=True):
            note["ID"], note["QUESTION"], note["ANSWER"] = f"Ana_{row[0]}", *row[1:3]
            if notes_were == "overwritten":
                col.update_note(note)
        register(second, note_type_id)
        assert second.sync(*rows).deleted == 0
        for note in second.notes().values():
            study(note, reviews=2)
        assert notes_in(col) == studied(rows, 2)
        return History(second, tmp_path / "before.zip", tmp_path / "after.zip")

    return make


@pytest.fixture(params=["created", "overwritten"])
def history(request, make_history):
    return make_history(request.param)


@pytest.fixture
def mixed(col, history):
    """
    The second one had no notes when the backup was restored. So those of the first one came
    into its deck, as at that time.
    """
    col.remove_notes([note.id for note in history.second.notes().values()])
    assert bs.restore_backup(history.after).kept_cards == 0
    assert notes_in(col) == studied(FIRST, 1)
    return history


@pytest.mark.parametrize("backup", ["before", "after"])
class TestForgottenSpreadsheet:
    """The second one has no notes in any of these backups, and keeps what it has now."""

    @pytest.mark.parametrize("times", [1, 2])
    def test_both_have_notes(self, col, history, backup, times):
        # Regression: the next synchronization deleted the restored notes, or overwrote
        # them.
        for _ in range(times):
            restored = bs.restore_backup(getattr(history, backup))
            assert restored.kept_cards == 5

        for _ in range(2):
            assert notes_in(col) == studied(FIRST, 1)
            assert notes_in(col, f"{DECK}_2") == studied(SECOND, 2)
            stats = history.second.sync(*SECOND)
            assert (stats.unchanged, stats.deleted, stats.warnings) == (5, 0, [])

    def test_they_have_a_row_in_common(self, col, history, study, backup):
        rows = [FIRST[0], *SECOND]
        history.second.sync(*rows)
        study(history.second.notes()["Ana_1"], reviews=2)

        assert bs.restore_backup(getattr(history, backup)).kept_cards == 6

        assert notes_in(col) == studied(FIRST, 1)
        assert notes_in(col, f"{DECK}_2") == studied(rows, 2)

    def test_a_restored_note_was_moved(self, col, history, backup):
        path = getattr(history, backup)
        bs.restore_backup(path)
        [note_id] = col.find_notes('"QUESTION:First 3?"')
        col.set_deck(col.get_note(note_id).card_ids(), col.decks.id("Mine"))

        assert bs.restore_backup(path).kept_cards == 5

        # Regression: it came back next to the moved one.
        assert notes_in(col, "Mine") == studied(FIRST[2:3], 1)
        assert notes_in(col) == studied(FIRST[:2] + FIRST[3:], 1)
        assert notes_in(col, f"{DECK}_2") == studied(SECOND, 2)

    def test_the_second_one_is_somewhere_else(self, col, history, backup):
        """Then the backup is not about it."""
        col.decks.rename(history.second.deck_id, "Mine")

        assert bs.restore_backup(getattr(history, backup)).kept_cards == 0

        assert notes_in(col) == studied(FIRST, 1)
        assert notes_in(col, "Mine") == studied(SECOND, 2)

    @pytest.mark.parametrize("is_synchronized", [False, True])
    def test_the_first_one_is_connected_again(
        self, col, history, backup, connect, remote_deck, is_synchronized
    ):
        """It goes on where it was."""
        bs.restore_backup(getattr(history, backup))
        if is_synchronized:
            history.second.sync(*SECOND)

        first = connect("SHEET1", content=remote_deck(*FIRST))

        for connected, rows in ((first, FIRST), (history.second, SECOND)):
            stats = connected.sync(*rows)
            assert (stats.created, stats.deleted) == (0, 0)
        assert notes_in(col) == studied(FIRST, 1)
        assert notes_in(col, f"{DECK}_2") == studied(SECOND, 2)

    def test_the_second_one_is_disconnected(self, history, backup):
        """If it was connected then, it is again."""
        cm.disconnect_deck(history.second.url)

        bs.restore_backup(getattr(history, backup))

        assert (history.second.key in cm.get_remote_decks()) == (backup == "after")
        if backup == "after":
            assert history.second.sync(*SECOND).unchanged == 5

    def test_a_field_was_removed_since(self, col, history, backup):
        """The first attempt adds it again, and is undone."""
        note_type = history.second.notes()["Ana_3"].note_type()
        col.models.remove_field(note_type, note_type["flds"][-1])
        col.models.update_dict(note_type)
        assert "Mine" not in history.second.notes()["Ana_3"]

        bs.restore_backup(getattr(history, backup))

        assert "Mine" in history.second.notes()["Ana_3"]
        assert history.second.sync(*SECOND).unchanged == 5
        assert notes_in(col) == studied(FIRST, 1)

    @pytest.mark.parametrize("is_synchronized", [False, True])
    def test_going_back(self, col, history, backup, is_synchronized):
        """The safety backup has the notes of the second one, maybe with the same ids."""
        restored = bs.restore_backup(getattr(history, backup))
        if is_synchronized:
            history.second.sync(*SECOND)

        restored = bs.restore_backup(restored.safety_backup)

        assert restored.kept_cards == 5  # Those of the first one are not in it.
        for _ in range(2):
            assert history.second.sync(*SECOND).unchanged == 5
            everywhere = sorted(notes_in(col, "Sheets2Anki"))
            assert everywhere == studied(FIRST, 1) + studied(SECOND, 2)

    def test_restoring_the_settings(self, col, history, backup):
        """In these, the note type belongs to the second one."""
        restored = bs.restore_backup(getattr(history, backup))
        present = notes_in(col, "Sheets2Anki")

        bs.restore_settings(restored.safety_backup)

        assert history.second.sync(*SECOND).deleted == 0
        assert {*present} <= {*notes_in(col, "Sheets2Anki")}


@pytest.mark.parametrize("backup", ["before", "after"])
@pytest.mark.parametrize("notes_were", ["created", "overwritten"])
def test_both_begin_with_the_same_row(col, make_history, notes_were, backup):
    """Such as an example. If the notes were overwritten, both even have the same one."""
    example, others = FIRST[:1], SECOND[1:]
    rows = example + others
    history = make_history(notes_were, rows)

    # Regression: then the second one seemed to have notes in the backup. So all of them
    # replaced its present ones, and not only the example.
    assert bs.restore_backup(getattr(history, backup)).deleted_cards == 0

    expected = studied(FIRST, 1) + studied(others, 2)
    if notes_were == "created":
        expected += studied(example, 2)
    for _ in range(2):
        assert notes_in(col, "Sheets2Anki") == sorted(expected)
        assert history.second.sync(*rows).unchanged == 5


def test_a_later_backup_has_others_with_the_same_guids(col, history, study, tmp_path):
    """If the notes were overwritten, it has those of the second one instead."""
    bs.create_backup(tmp_path / "since.zip", with_deck=True)
    for note in history.second.notes().values():
        study(note, reviews=9)
    assert bs.restore_backup(history.after).kept_cards == 5
    [note_id] = col.find_notes('"QUESTION:First 3?"')
    col.set_deck(col.get_note(note_id).card_ids(), col.decks.id("Mine"))

    bs.restore_backup(tmp_path / "since.zip")

    assert notes_in(col, "Mine") == studied(FIRST[2:3], 1)
    everywhere = sorted(notes_in(col, "Sheets2Anki"))
    assert everywhere == studied(FIRST[:2] + FIRST[3:], 1) + studied(SECOND, 2)
    assert history.second.sync(*SECOND).unchanged == 5


@pytest.mark.parametrize("is_synchronized", [False, True])
def test_only_the_first_one_was_connected_since(
    col, sheet, connect, study, remote_deck, tmp_path, is_synchronized
):
    """Its notes are in the backup, so they get the state they had then."""
    sheet.forget()
    old_backup(col, tmp_path / "b.zip")
    again = connect("SHEET1", content=remote_deck(*FIRST))
    if is_synchronized:
        again.sync(*FIRST)
    for note in sheet.notes().values():
        study(note, reviews=2)

    assert bs.restore_backup(tmp_path / "b.zip").kept_cards == 0

    assert again.sync(*FIRST).unchanged == 5
    assert col.decks.name(again.deck_id) == DECK
    assert notes_in(col, "Sheets2Anki") == notes_in(col) == studied(FIRST, 1)


def test_the_second_one_was_connected_since(col, sheet, connect, tmp_path):
    """It has no notes yet, and does not get those of the first one."""
    deck_id = sheet.deck_id
    sheet.forget()
    old_backup(col, tmp_path / "b.zip")
    col.decks.remove([deck_id])
    second = connect("SHEET2")

    bs.restore_backup(tmp_path / "b.zip")

    assert notes_in(col) == studied(FIRST, 1)
    assert col.decks.name(second.deck_id) == f"{DECK}_2"
    assert second.sync(*SECOND).created == 5


class TestDeckRenamedSince:
    """
    Version 3.0.3 then created another deck for the second one. The old one still has the
    notes of the first one.
    """

    @pytest.fixture(params=["Sheets2Anki::Bio", "Bio"])
    def name(self, request):
        return request.param

    @staticmethod
    def rename_deck(col, connect, second, note_type_id, name):
        """Then the second one gets a new deck, and notes with the old note type."""
        col.decks.rename(second.deck_id, name)
        second.forget()
        second = connect("SHEET2")
        register(second, note_type_id)
        second.sync(*SECOND)
        return second

    @pytest.fixture(params=["registered", "not examined", "lost"])
    def second(self, request, col, sheet, connect, study, tmp_path, name):
        """It may also have lost track of the note types."""
        [note_type_id] = sheet.info["note_types"]
        sheet.forget()
        second = connect("SHEET2")
        old_backup(col, tmp_path / "b.zip")
        second = self.rename_deck(col, connect, second, note_type_id, name)
        for note in second.notes().values():
            study(note, reviews=2)
        if request.param != "registered":
            second.as_in_303()
        if request.param == "lost":
            cm.update_deck_info(second.key, note_types={})
        assert notes_in(col) == studied(SECOND, 2)
        assert notes_in(col, name) == studied(FIRST, 1)
        return second

    @pytest.mark.parametrize("times", [1, 2])
    def test_both_have_notes(self, col, second, study, tmp_path, name, times):
        # Regression: those in the old deck counted as notes of the second one, so the
        # next synchronization deleted those in the backup.
        for note_id in col.find_notes(f'"deck:{name}::*"'):
            study(col.get_note(note_id), reviews=1)

        for _ in range(times):
            assert bs.restore_backup(tmp_path / "b.zip").kept_cards == 5

        for _ in range(2):
            assert notes_in(col) == studied(FIRST, 1)
            assert notes_in(col, f"{DECK}_2") == studied(SECOND, 2)
            assert second.sync(*SECOND).unchanged == 5
        assert col.decks.id_for_name(name) is None

    def test_a_card_of_the_users_own(self, col, second, add_basic, tmp_path, name):
        """It stays in the old deck."""
        card = add_basic(name).cards()[0]

        kept = bs.restore_backup(tmp_path / "b.zip").kept_cards

        assert kept == (6 if name.startswith("Sheets2Anki") else 5)
        assert col.decks.name(col.get_card(card.id).did) == name
        assert anki_ops.card_ids_in_decks(
            col, anki_ops.deck_tree_ids(col, col.decks.id_for_name(name))
        ) == [card.id]
        assert notes_in(col) == studied(FIRST, 1)
        assert second.sync(*SECOND).unchanged == 5

    @pytest.mark.parametrize("is_synchronized", [False, True])
    def test_the_first_one_is_connected_again(
        self, col, second, connect, remote_deck, tmp_path, is_synchronized
    ):
        """It goes on where it was."""
        bs.restore_backup(tmp_path / "b.zip")
        if is_synchronized:
            second.sync(*SECOND)

        first = connect("SHEET1", content=remote_deck(*FIRST))

        assert col.decks.name(first.deck_id) == DECK
        for connected, rows in ((first, FIRST), (second, SECOND)):
            stats = connected.sync(*rows)
            assert (stats.created, stats.deleted) == (0, 0)
        assert notes_in(col) == studied(FIRST, 1)
        assert notes_in(col, f"{DECK}_2") == studied(SECOND, 2)

    @pytest.mark.parametrize("is_synchronized", [False, True])
    def test_going_back(self, col, second, tmp_path, name, is_synchronized):
        restored = bs.restore_backup(tmp_path / "b.zip")
        if is_synchronized:
            second.sync(*SECOND)

        # Regression: if no synchronization had examined the notes yet, those of the first
        # one were there twice.
        assert bs.restore_backup(restored.safety_backup).kept_cards == 0

        for _ in range(2):
            assert notes_in(col) == studied(SECOND, 2)
            assert notes_in(col, name) == studied(FIRST, 1)
            assert second.sync(*SECOND).unchanged == 5
        assert col.card_count() == 10

    @pytest.mark.parametrize("is_later", [False, True])
    def test_a_note_was_edited(self, col, second, tmp_path, name, is_later):
        """
        It is replaced like all others. But if the settings in the backup do not tell that
        it is from the first one, it may be another note, so it stays.
        """
        is_unknown = not second.info["unclear_notes"] and second.info["note_types"]
        path = bs.restore_backup(tmp_path / "b.zip").safety_backup
        if is_later:
            path = tmp_path / "later.zip"
            bs.create_backup(path, with_deck=True)
        [note_id] = col.find_notes('"QUESTION:First 1?"')
        note = col.get_note(note_id)
        note["QUESTION"] = "Mine"
        col.update_note(note)

        stay = int(bool(is_unknown and not is_later))
        assert bs.restore_backup(path).kept_cards == stay

        assert notes_in(col, DECK if is_later else name) == studied(FIRST, 1)
        assert len(col.find_notes("QUESTION:Mine")) == stay
        assert col.card_count() == 10 + stay
        assert second.sync(*SECOND).unchanged == 5

    def test_the_deck_of_another_one_below_it(
        self, col, second, connect, tmp_path, name
    ):
        """The user moved it there. That spreadsheet was connected since the backup."""
        third = connect("SHEET3", "Physics")
        third.sync(*FIRST)
        col.decks.rename(third.deck_id, f"{name}::Physics")

        kept = bs.restore_backup(tmp_path / "b.zip").kept_cards

        assert kept == (10 if name.startswith("Sheets2Anki") else 5)
        assert notes_in(col) == studied(FIRST, 1)
        assert notes_in(col, f"{DECK}_2") == studied(SECOND, 2)
        assert notes_in(col, name) == studied(FIRST, 0)
        assert third.sync(*FIRST).unchanged == second.sync(*SECOND).unchanged == 5

    def test_the_second_one_has_no_notes(self, col, second, tmp_path, name):
        """Then it goes on in the state of the backup."""
        col.remove_notes([note.id for note in second.notes().values()])

        assert bs.restore_backup(tmp_path / "b.zip").kept_cards == 0

        assert col.decks.name(second.deck_id) == DECK
        assert notes_in(col, "Sheets2Anki") == notes_in(col) == studied(FIRST, 1)
        assert col.decks.id_for_name(name) is None
        stats = second.sync(*SECOND)
        assert (stats.created, stats.deleted) == (5, 0)

    def test_a_third_one_had_that_name(self, col, connect, sheet, add_basic, tmp_path):
        """It gets it back, although the user has added a card to the old deck."""
        [note_type_id] = sheet.info["note_types"]
        third, name = connect("SHEET3", "Physics"), "Sheets2Anki::Physics"
        third.sync(*SECOND)
        sheet.forget()
        second = connect("SHEET2")
        old_backup(col, tmp_path / "b.zip")
        col.decks.rename(third.deck_id, "Sheets2Anki::Mine")
        second = self.rename_deck(col, connect, second, note_type_id, name)
        [card] = add_basic(name).cards()

        assert bs.restore_backup(tmp_path / "b.zip").kept_cards == 6

        assert col.decks.name(third.deck_id) == name
        assert notes_in(col, name) == studied(SECOND, 0)
        assert notes_in(col) == studied(FIRST, 1)
        assert col.decks.name(col.get_card(card.id).did) == f"{name}_2"
        for connected in (second, third):
            assert connected.sync(*SECOND).unchanged == 5

    @pytest.mark.parametrize("is_examined", [False, True])
    def test_the_first_one_was_still_connected(
        self, col, connect, sheet, study, tmp_path, name, is_examined
    ):
        """Then the backup tells whose notes they are."""
        [note_type_id] = sheet.info["note_types"]
        old_backup(col, tmp_path / "b.zip")
        sheet.forget()
        second = self.rename_deck(col, connect, connect("SHEET2"), note_type_id, name)
        if not is_examined:
            second.as_in_303()
        for note in [*map(col.get_note, col.find_notes("QUESTION:First*"))]:
            study(note, reviews=1)

        bs.restore_backup(tmp_path / "b.zip")

        assert col.decks.name(sheet.deck_id) == DECK
        assert notes_in(col) == studied(FIRST, 1)
        assert notes_in(col, f"{DECK}_2") == studied(SECOND, 0)
        assert col.card_count() == 10
        for connected, rows in ((sheet, FIRST), (second, SECOND)):
            assert connected.sync(*rows).unchanged == 5

    @pytest.mark.parametrize("is_examined", [False, True])
    @pytest.mark.parametrize("is_in_backup", [False, True])
    def test_the_first_one_was_connected_since(
        self, col, connect, students, study, tmp_path, name, is_examined, is_in_backup
    ):
        """
        Its notes are not in the backup, and nothing would create them again. They stay as
        they are in the old deck, although it was that of the second one at that time.
        """
        students("Ana")
        second = connect("SHEET2")
        second.sync(*SECOND)
        [note_type_id] = second.info["note_types"]
        for note in second.notes().values():
            study(note, reviews=2)
        # Whether version 3.0.3 had registered the note type
        second.as_in_303(**({} if is_in_backup else {"note_types": {}}))
        old_backup(col, tmp_path / "b.zip")
        second.forget()
        first = connect("SHEET1")
        register(first, note_type_id)
        col.remove_notes(col.find_notes(""))
        first.sync(*FIRST)
        first.forget()
        second = self.rename_deck(col, connect, connect("SHEET2"), note_type_id, name)
        if not is_examined:
            second.as_in_303()

        kept = bs.restore_backup(tmp_path / "b.zip").kept_cards

        assert kept == (5 if name.startswith("Sheets2Anki") else 0)
        # Regression: if no synchronization had examined the notes yet, the next one deleted
        # those of the first one.
        for _ in range(2):
            assert notes_in(col) == studied(SECOND, 2)
            assert notes_in(col, name) == studied(FIRST, 0)
            stats = second.sync(*SECOND)
            assert (stats.unchanged, stats.deleted, stats.warnings) == (5, 0, [])


class TestItsDeckWasTakenOver:
    """
    The first one was still connected when the backup was made. Then the second one got its
    deck and its note type, and replaced its notes.
    """

    @pytest.fixture(params=["created", "overwritten"])
    def second(self, request, col, sheet, connect, study, tmp_path):
        [note_type_id] = sheet.info["note_types"]
        sheet.as_in_303()
        old_backup(col, tmp_path / "b.zip")
        notes = sheet.notes()
        sheet.forget()
        second = connect("SHEET2")
        for number, *texts, _, _ in (
            SECOND[:3] if request.param == "overwritten" else []
        ):
            note = notes.pop(f"Ana_{number}")
            note["QUESTION"], note["ANSWER"] = texts
            col.update_note(note)
        col.remove_notes([note.id for note in notes.values()])
        register(second, note_type_id)
        assert second.sync(*SECOND).created == len(notes)
        for note in second.notes().values():
            study(note, reviews=2)
        assert notes_in(col, "Sheets2Anki") == notes_in(col) == studied(SECOND, 2)
        return second

    @pytest.mark.parametrize("times", [1, 2])
    @pytest.mark.parametrize("is_connected_again", [False, True])
    @pytest.mark.parametrize("state", ["lost", "registered", "examined"])
    def test_both_have_notes(
        self, col, sheet, second, connect, tmp_path, state, is_connected_again, times
    ):
        # Regression: those with an ID that the first one has, too, were lost. And then
        # nothing was restored, because the notes that stayed seemed to be lost.
        if state == "lost":
            second.as_in_303(note_types={})
        elif state == "registered":
            second.as_in_303()
        if is_connected_again:
            connect("SHEET1")

        for _ in range(times):
            assert bs.restore_backup(tmp_path / "b.zip").kept_cards == 5

        for unchanged in (0 if state == "lost" else 5, 5):
            assert notes_in(col) == studied(FIRST, 1)
            assert notes_in(col, f"{DECK}_2") == studied(SECOND, 2)
            assert sheet.sync(*FIRST).unchanged == 5
            stats = second.sync(*SECOND)
            # They may get a note type of their own first.
            assert (stats.created, stats.unchanged) == (0, unchanged)
            assert (stats.deleted, stats.warnings) == (0, [])
        assert col.card_count() == 10

    @pytest.mark.parametrize("is_synchronized", [False, True])
    @pytest.mark.parametrize("is_connected_again", [False, True])
    def test_going_back(
        self,
        col,
        sheet,
        second,
        connect,
        tmp_path,
        is_connected_again,
        is_synchronized,
    ):
        second.as_in_303(note_types={})
        if is_connected_again:
            connect("SHEET1")
        path = bs.restore_backup(tmp_path / "b.zip").safety_backup
        if is_synchronized:
            assert second.sync(*SECOND).updated == 5  # They get their own note type.

        # Regression: the first one got the content of the second one.
        assert bs.restore_backup(path).kept_cards == 5

        # Regression: and the second one lost its deck, and then its notes.
        assert col.decks.name(second.deck_id) == DECK
        for unchanged in (0, 5):
            assert notes_in(col) == studied(SECOND, 2)
            assert notes_in(col, sheet.info["local_deck_name"]) == studied(FIRST, 1)
            assert sheet.sync(*FIRST).unchanged == 5
            stats = second.sync(*SECOND)
            assert (stats.created, stats.unchanged) == (0, unchanged)
            assert (stats.deleted, stats.warnings) == (0, [])
        assert col.card_count() == 10


class TestOnlyTheBackupKnowsTheDeck:
    """
    The first one was still connected when the backup was made. Then the second one got its
    deck and its note type, and replaced its notes. But the settings do not tell that any
    more: it was disconnected, too, or it has another deck now, because the user had renamed
    this one, and version 3.0.3 created all notes again.
    """

    @pytest.fixture
    def path(self, col, sheet, tmp_path):
        sheet.as_in_303()
        old_backup(col, tmp_path / "b.zip")
        return tmp_path / "b.zip"

    @pytest.fixture
    def synchronize(self, col, remote_deck):
        def run(connected, *rows):
            decks.ensure_local_deck(col, connected.key, remote_deck(*rows))
            return connected.sync(*rows)

        return run

    @pytest.fixture
    def replace(self, col, sheet, connect, study):
        """Lets another one replace the notes of Ana. It has reviewed each card twice."""

        def replace_notes(key, *rows):
            note_type_id = sheet.notes()["Ana_1"].mid
            col.remove_notes(col.find_notes("ID:Ana_*"))
            sheet.forget()
            second = connect(key)
            register(second, note_type_id)
            assert second.sync(*rows).created == len(rows)
            for note_id in col.find_notes("ID:Ana_*"):
                study(col.get_note(note_id), reviews=2)
            second.as_in_303()
            return second

        return replace_notes

    @pytest.fixture(params=["disconnected", "renamed"])
    def second(self, request, col, path, replace, connect, remote_deck):
        """The deck that was replaced, and a function that connects the second one again."""
        second = replace("SHEET2", *SECOND)
        deck_id = second.deck_id
        if request.param == "disconnected":
            second.forget()
            return deck_id, lambda: connect("SHEET2", content=remote_deck(*SECOND))

        [note_type_id] = second.info["note_types"]
        # That version did not look into other decks.
        col.db.execute("update notes set flds = 'hidden' || flds")
        second = TestDeckRenamedSince.rename_deck(
            col, connect, second, note_type_id, "Sheets2Anki::Bio"
        )
        col.db.execute("update notes set flds = replace(flds, 'hidden', '')")
        second.as_in_303()
        assert notes_in(col) == studied(SECOND, 0)
        return deck_id, lambda: second

    @pytest.mark.parametrize("restore", [bs.restore_settings, bs.restore_backup])
    def test_both_go_on(self, col, sheet, path, second, synchronize, restore):
        # Regression: the first one got the deck back. So its next synchronization replaced
        # the notes of the second one, or the restore deleted them already.
        deck_id, connect_again = second
        reviews = 0 if restore is bs.restore_settings else 1

        restore(path)

        for _ in range(2):
            assert notes_in(col, col.decks.name(deck_id)) == studied(SECOND, 2)
            stats = synchronize(sheet, *FIRST)
            assert (stats.updated, stats.deleted, stats.warnings) == (0, 0, [])
        assert stats.unchanged == 5
        stats = synchronize(connect_again(), *SECOND)
        assert (stats.created, stats.deleted, stats.warnings) == (0, 0, [])
        assert notes_in(col, col.decks.name(deck_id)) == studied(SECOND, 2)
        assert notes_in(col, deck_name(col, sheet)) == studied(FIRST, reviews)

    @pytest.mark.parametrize("restore", [bs.restore_settings, bs.restore_backup])
    def test_an_older_note_is_left(
        self, col, sheet, students, replace, synchronize, tmp_path, restore
    ):
        """
        That proves that the deck and this note are those of the first one. The other notes
        still are the second one's.
        """
        students("Ana", "Bia")
        rows = [*FIRST, ("8", "First 8?", "A", "true", "Bia")]
        assert sheet.sync(*rows).created == 1
        sheet.as_in_303()
        old_backup(col, tmp_path / "b.zip")
        replace("SHEET2", *SECOND).forget()

        restore(tmp_path / "b.zip")

        for _ in range(2):
            assert synchronize(sheet, *rows).deleted == 0
        assert notes_in(col, "Sheets2Anki")[-5:] == studied(SECOND, 2)
        reviews = 0 if restore is bs.restore_settings else 1
        first = sorted([*studied(FIRST, reviews), ("First 8?", 0)])
        assert notes_in(col, "Sheets2Anki")[:-5] == first

    def test_the_backup_lacks_the_deck(
        self, col, sheet, replace, synchronize, tmp_path
    ):
        """
        The user had moved it, and version 3.0.3 only saved decks below the root deck. Then
        that version created all notes again, and the user deleted the first ones.
        """
        col.decks.rename(sheet.deck_id, "Bio")
        sheet.as_in_303()
        old_backup(col, tmp_path / "b.zip")
        col.decks.remove([sheet.deck_id])
        assert synchronize(sheet, *FIRST).created == 5
        assert deck_name(col, sheet) == DECK
        replace("SHEET2", *SECOND).forget()

        assert bs.restore_backup(tmp_path / "b.zip").kept_cards == 5

        assert sheet.info["local_deck_id"] is None
        for created in (5, 0):
            stats = synchronize(sheet, *FIRST)
            assert (stats.created, stats.updated, stats.deleted) == (created, 0, 0)
            assert notes_in(col) == studied(SECOND, 2)
        assert notes_in(col, deck_name(col, sheet)) == studied(FIRST, 0)

    @pytest.mark.parametrize("has_marks", [False, True])
    def test_its_own_notes(self, col, sheet, path, replace, synchronize, has_marks):
        """Version 3.0.3 created them again when it was disconnected and connected again."""
        again = replace("SHEET1", *FIRST)
        deck_id = again.deck_id
        if has_marks:
            again.sync(*FIRST)
            cm.forget_deck(cm.disconnect_deck(again.url))
        else:
            again.forget()

        bs.restore_settings(path)

        assert sheet.info["local_deck_id"] == (deck_id if has_marks else None)
        assert synchronize(sheet, *FIRST).unchanged == 5
        assert sheet.deck_id == deck_id
        assert notes_in(col, "Sheets2Anki") == studied(FIRST, 2)


@pytest.mark.parametrize("is_shared", [False, True])
def test_a_note_got_the_content_of_another_spreadsheet(
    col, sheet, connect, study, tmp_path, is_shared
):
    """
    The backup knows both. Since then, the user had moved a note into the deck of the second
    one, which got a row with the same ID.
    """
    second = connect("SHEET2", "Physics")
    second.sync(*SECOND[1:])
    [note_type_id] = sheet.info["note_types"]
    if is_shared:
        register(second, note_type_id)
    old_backup(col, tmp_path / "b.zip")
    note = sheet.notes()["Ana_3"]
    col.set_deck(note.card_ids(), second.notes()["Ana_4"].cards()[0].did)
    note["QUESTION"], note["ANSWER"] = SECOND[0][1:3]
    col.update_note(note)
    study(note, reviews=3)
    register(second, note_type_id)
    assert second.sync(*SECOND).unchanged == 5

    assert bs.restore_backup(tmp_path / "b.zip").kept_cards == 1

    for unchanged in (4, 5):
        assert notes_in(col) == studied(FIRST, 1)
        assert second.notes()["Ana_3"]["QUESTION"] == "Second 3?"
        assert second.notes()["Ana_3"].cards()[0].reps == 3
        assert sheet.sync(*FIRST).unchanged == 5
        stats = second.sync(*SECOND)  # The note gets the note type of the others first.
        assert (stats.created, stats.unchanged) == (0, unchanged)


@pytest.mark.parametrize("times", [1, 2])
@pytest.mark.parametrize("goes_back", [False, True])
def test_the_second_one_was_synchronized_in_that_deck(
    col, sheet, connect, study, tmp_path, times, goes_back
):
    """This version did not touch the notes of the first one."""
    sheet.forget()
    second = connect("SHEET2")
    old_backup(col, tmp_path / "b.zip")
    assert second.sync(*SECOND).created == 5
    for note_id in col.find_notes("QUESTION:Second*"):
        study(col.get_note(note_id), reviews=2)
    assert notes_in(col) == studied(FIRST, 1) + studied(SECOND, 2)

    safety_backups = []
    for _ in range(times):
        restored = bs.restore_backup(tmp_path / "b.zip")
        assert restored.kept_cards == 5
        safety_backups.append(restored.safety_backup)

    for _ in range(2):
        assert notes_in(col) == studied(FIRST, 1)
        assert notes_in(col, f"{DECK}_2") == studied(SECOND, 2)
        assert second.sync(*SECOND).unchanged == 5
    if goes_back:
        assert bs.restore_backup(safety_backups[0]).kept_cards == 0
        for _ in range(2):
            assert notes_in(col) == studied(FIRST, 1) + studied(SECOND, 2)
            assert second.sync(*SECOND).unchanged == 5


def test_the_backup_has_other_notes_of_the_second_one(
    col, sheet, connect, study, tmp_path
):
    """They have another note type, so they do not tell whose the rest is."""
    [note_type_id] = sheet.info["note_types"]
    first = [note.id for note in sheet.notes().values()]
    clozes = [
        (str(i), f"{{{{c1::Cloze {i}}}}}", "", "true", "Ana") for i in range(11, 16)
    ]
    sheet.forget()
    second = connect("SHEET2")
    assert second.sync(*clozes).created == 5
    for note_id in col.find_notes("QUESTION:*Cloze*"):
        study(col.get_note(note_id), reviews=2)
    second.as_in_303(note_types={})
    old_backup(col, tmp_path / "b.zip")
    in_backup = notes_in(col)
    col.remove_notes(first)
    register(second, note_type_id)
    assert second.sync(*clozes, *SECOND).created == 5

    assert bs.restore_backup(tmp_path / "b.zip").kept_cards == 0

    assert notes_in(col) == in_backup
    stats = second.sync(*clozes, *SECOND)
    assert (stats.created, stats.unchanged, stats.deleted) == (5, 5, 0)


class TestInOneDeck:
    """What if notes of both are in the deck of the second one?"""

    def test_synchronizing(self, col, mixed):
        stats = mixed.second.sync(*SECOND)

        assert (stats.created, stats.deleted) == (5, 0)
        [warning] = stats.warnings
        assert "Ana_3, Ana_4, Ana_5" in warning
        assert notes_in(col) == studied(FIRST, 1) + studied(SECOND, 0)
        assert mixed.second.sync(*SECOND).unchanged == 5

    @pytest.mark.parametrize("has_notes", [False, True])
    def test_a_backup_of_both(self, col, mixed, connect, tmp_path, has_notes):
        """It knows whose notes they are, but the settings after a new start do not."""
        bs.create_backup(tmp_path / "later.zip", with_deck=True)
        mixed.second.forget()
        col.decks.remove([col.decks.id_for_name("Sheets2Anki")])
        second = connect("SHEET2")
        if has_notes:
            second.sync(*SECOND)

        bs.restore_backup(tmp_path / "later.zip")

        assert second.sync(*SECOND).deleted == 0
        everywhere = notes_in(col, "Sheets2Anki")
        assert everywhere == studied(FIRST, 1) + studied(SECOND, 0)

    def test_a_deck_of_the_users_own_with_that_name(
        self, col, mixed, add_basic, tmp_path
    ):
        """The deck only gets another name if notes of the first one came into it."""
        deck_id = mixed.second.deck_id
        col.decks.rename(deck_id, "Aside")
        add_basic(DECK)
        old_backup(col, tmp_path / "own.zip", meta={"decks": {}})
        col.decks.remove([col.decks.id_for_name(DECK)])
        col.decks.rename(deck_id, DECK)

        bs.restore_backup(tmp_path / "own.zip")

        assert col.decks.name(deck_id) == DECK
        assert mixed.second.sync(*SECOND).deleted == 0


def test_a_note_in_the_deck_of_another_one(col, sheet, connect, tmp_path):
    """
    After the user had moved it there, version 3.0.3 registered its note type for both, and
    deleted it. The backup is from before that.
    """
    second = connect("SHEET2", "Physics")
    second.sync(*SECOND)
    [note_type_id] = sheet.info["note_types"]
    moved = sheet.notes()["Ana_1"]
    col.set_deck(moved.card_ids(), second.deck_id)
    old_backup(col, tmp_path / "b.zip")
    register(second, note_type_id)
    col.remove_notes([moved.id])

    bs.restore_backup(tmp_path / "b.zip")

    assert second.sync(*SECOND).deleted == 0
    assert notes_in(col, second.info["local_deck_name"])[0] == ("First 1?", 1)
    assert sheet.sync(*FIRST[1:]).unchanged == 4


class TestACopyOfIt:
    """
    This year's spreadsheet is a copy of the first one, with another title. More and more of
    its rows are marked for sync.
    """

    @pytest.fixture
    def copy(self, sheet, connect):
        sheet.forget()
        copy = connect("COPY", "Biology 2026")
        assert copy.sync(*FIRST[:2]).created == 2
        return copy

    def test_rows_were_added_since(self, col, copy, tmp_path):
        bs.create_backup(tmp_path / "b.zip", with_deck=True)
        assert copy.sync(*FIRST).created == 3

        restored = bs.restore_backup(tmp_path / "b.zip")

        # Regression: they counted as copies of the forgotten notes, so the message did not
        # tell that they were deleted.
        assert (restored.kept_cards, restored.deleted_cards) == (0, 3)
        assert notes_in(col) == studied(FIRST, 1)
        assert copy.sync(*FIRST).created == 3

    def test_it_was_disconnected_then(self, col, copy, connect, study, tmp_path):
        """So the next synchronization does not create the notes again."""
        cm.disconnect_deck(copy.url)
        bs.create_backup(tmp_path / "b.zip", with_deck=True)
        copy = connect("COPY", "Biology 2026")
        assert copy.sync(*FIRST).created == 3
        for note in copy.notes().values():
            study(note, reviews=9)

        restored = bs.restore_backup(tmp_path / "b.zip")

        # Regression: the new ones were deleted.
        assert (restored.kept_cards, restored.deleted_cards) == (3, 0)
        now = [*studied(FIRST[:2], 0), *studied(FIRST[2:], 9)]
        assert notes_in(col, copy.info["local_deck_name"]) == now
        assert notes_in(col) == studied(FIRST, 1)

    def test_the_user_moved_new_ones(self, col, copy, study, tmp_path):
        bs.create_backup(tmp_path / "b.zip", with_deck=True)
        copy.sync(*FIRST)
        moved = [copy.notes()[f"Ana_{i}"] for i in (3, 4, 5)]
        for note in moved:
            study(note, reviews=9)
            col.set_deck(note.card_ids(), col.decks.id("Sheets2Anki::Exam"))

        restored = bs.restore_backup(tmp_path / "b.zip")

        # Regression: they were deleted.
        assert (restored.kept_cards, restored.deleted_cards) == (3, 0)
        assert notes_in(col, "Sheets2Anki::Exam") == studied(FIRST[2:], 9)
        assert copy.sync(*FIRST).unchanged == 5


class TestConnectedAgainSince:
    """
    The first spreadsheet is connected now, but not in the backup, which has its notes. It
    was only connected on another computer then, or version 3.0.3 had forgotten it.
    """

    KNOWN_BY = pytest.mark.parametrize(
        ("has_marks", "corrected"),
        # With marks, or because at least half of the questions are the same
        [(True, 0), (True, 2), (True, 5), (False, 0), (False, 2)],
    )

    @pytest.fixture
    def path(self, col, sheet, tmp_path, has_marks):
        path = tmp_path / "b.zip"
        if has_marks:
            cm.forget_deck(cm.disconnect_deck(sheet.url))
            bs.create_backup(path, with_deck=True)
        else:
            sheet.forget()
            old_backup(col, path)
        return path

    @pytest.fixture
    def rows(self, corrected):
        """What is in the spreadsheet now."""
        return CORRECTED[:corrected] + FIRST[corrected:]

    @pytest.fixture
    def again(self, path, rows, corrected, connect, study):
        """Since then, some questions were corrected, and each card was reviewed twice."""
        again = connect("SHEET1")
        assert again.sync(*FIRST).unchanged == 5
        stats = again.sync(*rows, confirm_replacement=self.agree)
        assert (stats.updated, stats.created) == (corrected, 0)
        for note in again.notes().values():
            study(note, reviews=2)
        assert len(again.notes()) == 5
        return again

    @staticmethod
    def agree(*_):
        """If all questions are others, the add-on asks. That is right here."""
        return True

    @KNOWN_BY
    def test_nothing_else(self, col, path, rows, again):
        restored = bs.restore_backup(path)

        # Regression: after all questions were corrected, the restored notes seemed to be
        # those of another spreadsheet, although they had marks. So there were two of each.
        assert (restored.kept_cards, restored.deleted_cards) == (0, 0)
        assert notes_in(col) == studied(FIRST, 1)
        assert again.sync(*rows, confirm_replacement=self.agree).created == 0
        assert notes_in(col) == sorted(studied(rows, 1))

    @pytest.mark.parametrize("key", ["Ana_1", "Ana_5"])
    @KNOWN_BY
    def test_a_note_was_moved(self, col, path, rows, again, key):
        moved = again.notes()[key]
        col.set_deck(moved.card_ids(), col.decks.id("Mine"))

        restored = bs.restore_backup(path)

        # Regression: it came back next to the moved one.
        assert (restored.kept_cards, restored.deleted_cards) == (0, 0)
        assert notes_in(col, "Mine") == [(moved["QUESTION"], 2)]
        assert notes_in(col) == [i for i in studied(FIRST, 1) if key[-1] not in i[0]]
        assert again.sync(*rows, confirm_replacement=self.agree).created == 0
        assert {question for question, _ in notes_in(col)} < {row[1] for row in rows}

    @KNOWN_BY
    def test_a_card_type_was_added(self, col, path, rows, again):
        """So all notes stay, and their other cards come back."""
        note_type = NoteType(col, again.notes()["Ana_1"].mid)
        note_type.add_card_type("Mine")

        restored = bs.restore_backup(path)

        # Regression: all came back next to them.
        assert (restored.kept_cards, restored.deleted_cards) == (5, 0)
        assert notes_in(col) == studied(FIRST, 1)
        assert again.sync(*rows, confirm_replacement=self.agree).created == 0
        assert notes_in(col) == sorted(studied(rows, 1))

    @pytest.mark.parametrize(("has_marks", "corrected"), [(False, 3)])
    @pytest.mark.parametrize("are_moved", [False, True])
    def test_nothing_tells_whose_they_are(
        self, col, path, rows, again, study, are_moved
    ):
        """
        Those with other questions may be another spreadsheet's. So both stay. Rows that
        were added since are no proof, although their notes have the same note type.
        """
        rows = [
            *rows,
            *([str(i), f"New {i}?", "A!", "true", "Ana"] for i in range(6, 9)),
        ]
        assert again.sync(*rows).created == 3
        for note in again.notes().values():
            study(note, reviews=2)
            if are_moved:
                col.set_deck(note.card_ids(), col.decks.id("Mine"))

        restored = bs.restore_backup(path)

        assert restored.deleted_cards == 0
        if are_moved:
            assert notes_in(col, "Mine") == sorted(studied(rows, 2))
            assert notes_in(col) == studied(FIRST[:3], 1)
        else:
            assert restored.kept_cards == 6
            others = sorted(studied(rows[:3] + rows[5:], 2))
            assert notes_in(col, again.info["local_deck_name"]) == others
            assert notes_in(col) == studied(FIRST, 1)
        assert again.sync(*rows).unchanged == 8
        assert len(col.find_notes("")) == 11

    @pytest.mark.parametrize(("has_marks", "corrected"), [(False, 3)])
    def test_the_others_tell_whose_they_are(self, col, path, rows, again):
        """The user moved those with other questions, and all that come back are the same."""
        moved = [again.notes()[f"Ana_{number}"] for number in range(1, 4)]
        for note in moved:
            col.set_deck(note.card_ids(), col.decks.id("Mine"))

        restored = bs.restore_backup(path)

        assert (restored.kept_cards, restored.deleted_cards) == (0, 0)
        assert notes_in(col, "Mine") == sorted(studied(CORRECTED[:3], 2))
        assert notes_in(col) == studied(FIRST[3:], 1)
        assert again.sync(*rows).unchanged == 5


class TestTheNoteTypeOfAnotherOne:
    """
    The user keeps the notes of the first spreadsheet under another name. Version 3.0.3 gave
    those of the second one, which has the same title, the same note type. The first one was
    only connected again after the backup. A synchronization has given its notes a note type
    of their own since.
    """

    LAST_YEAR = "Sheets2Anki::Last year"

    @pytest.fixture(params=["version 3.0.3", "is registered", "this version"])
    def second(self, request, col, sheet, connect, study, use_note_type, tmp_path):
        """
        Version 3.0.3 only registered the note type for the second one if the user had moved
        a card of the first one directly into its local deck.
        """
        [note_type_id] = sheet.info["note_types"]
        col.decks.rename(sheet.deck_id, self.LAST_YEAR)
        sheet.forget()
        second = connect("SHEET2")
        second.sync(*SECOND)
        use_note_type(int(note_type_id), *second.notes().values())
        for note in second.notes().values():
            study(note, reviews=2)
        second.as_in_303(note_types={})
        if request.param == "is registered":
            register(second, note_type_id)
        if request.param != "this version":
            old_backup(col, tmp_path / "b.zip")
        assert second.sync(*SECOND).unchanged == 5
        # Now, the settings know that the others are not from this one.
        assert len(cm.unclear_notes(second.info)) == 5
        if request.param == "this version":
            bs.create_backup(tmp_path / "b.zip", with_deck=True)
        return second

    @pytest.fixture(params=[0, 2])
    def rows(self, request):
        return CORRECTED[: request.param] + FIRST[request.param :]

    @pytest.fixture
    def first(self, col, second, rows, connect, remote_deck, study):
        first = connect("SHEET1", content=remote_deck(*FIRST))
        assert deck_name(col, first) == self.LAST_YEAR
        assert first.sync(*FIRST).created == 0
        stats = first.sync(*rows, confirm_replacement=lambda *_: True)
        assert (stats.created, stats.refused) == (0, 0)
        for note in first.notes().values():
            study(note, reviews=9)
        own = {note.mid for note in first.notes().values()}
        assert own.isdisjoint(note.mid for note in second.notes().values())
        # So there is no reason for the second one to remember them any longer.
        assert second.sync(*SECOND).unchanged == 5
        assert not cm.unclear_notes(second.info)
        return first

    def test_nothing_else(self, col, first, second, rows, tmp_path):
        restored = bs.restore_backup(tmp_path / "b.zip")

        # Regression: the restored notes seemed to be those of the second one. So the
        # present ones stayed next to them.
        assert (restored.kept_cards, restored.deleted_cards) == (0, 0)
        assert notes_in(col, self.LAST_YEAR) == studied(FIRST, 1)
        assert first.sync(*rows).created == 0
        # Both have the same note type again. But each only changes its own notes.
        assert first.sync(*rows[1:]).deleted == 1
        assert second.sync(*SECOND).unchanged == 5
        assert second.sync(*SECOND[1:]).deleted == 1
        assert notes_in(col, self.LAST_YEAR) == sorted(studied(rows[1:], 1))
        assert notes_in(col) == studied(SECOND[1:], 2)

    def test_a_note_was_moved(self, col, first, rows, tmp_path):
        col.set_deck(first.notes()["Ana_3"].card_ids(), col.decks.id("Mine"))

        restored = bs.restore_backup(tmp_path / "b.zip")

        assert (restored.kept_cards, restored.deleted_cards) == (0, 0)
        assert notes_in(col, "Mine") == studied(FIRST[2:3], 9)
        assert notes_in(col, self.LAST_YEAR) == studied(FIRST[:2] + FIRST[3:], 1)
        assert first.sync(*rows).created == 0

    @pytest.mark.parametrize("rows", [3], indirect=True)
    def test_nothing_tells_whose_they_are(self, col, first, second, rows, tmp_path):
        """They have the note type of the second one, and most questions are others."""
        restored = bs.restore_backup(tmp_path / "b.zip")

        # Regression: if the backup had been made by this version, the present ones were
        # gone, and the next synchronization created them again.
        assert (restored.kept_cards, restored.deleted_cards) == (5, 0)
        both = sorted(studied(FIRST, 1) + studied(rows, 9))
        decks = {self.LAST_YEAR, first.info["local_deck_name"]}
        assert sorted(note for name in decks for note in notes_in(col, name)) == both
        assert first.sync(*rows).unchanged == 5
        assert second.sync(*SECOND).unchanged == 5
        assert sorted(note for name in decks for note in notes_in(col, name)) == both

    @pytest.mark.parametrize("rows", [4], indirect=True)
    @pytest.mark.parametrize("key", ["Ana_1", "Ana_5"])
    def test_a_note_was_moved_from_these(self, col, first, rows, key, tmp_path):
        """If its question is the same, there is one of it. If not, there are two."""
        moved = first.notes()[key]
        col.set_deck(moved.card_ids(), col.decks.id("Mine"))

        bs.restore_backup(tmp_path / "b.zip")

        assert notes_in(col, "Mine") == [(moved["QUESTION"], 9)]
        assert first.sync(*rows).unchanged == 5
        assert len(col.find_notes("First")) == (10 if key == "Ana_1" else 9)

    def test_its_deck_was_renamed_since(self, request, col, first, rows, tmp_path):
        """So the restored notes have a deck of their own, and those of today stay."""
        col.set_deck(first.notes()["Ana_3"].card_ids(), col.decks.id("Mine"))
        col.decks.rename(first.deck_id, "Sheets2Anki::Older")

        bs.restore_backup(tmp_path / "b.zip")

        assert notes_in(col, "Mine") == studied(FIRST[2:3], 9)
        assert notes_in(col, "Sheets2Anki::Older") == studied(rows[:2] + rows[3:], 9)
        # The moved one does not come back, unless the backup says that it is from the
        # second one.
        is_registered = "is registered" in request.node.name
        restored = FIRST if is_registered else FIRST[:2] + FIRST[3:]
        assert notes_in(col, self.LAST_YEAR) == studied(restored, 1)
        assert first.sync(*rows).unchanged == 5

    def test_a_card_type_was_added(self, col, first, rows, tmp_path):
        """So they stay as they are."""
        NoteType(col, first.notes()["Ana_1"].mid).add_card_type("Mine")

        restored = bs.restore_backup(tmp_path / "b.zip")

        assert (restored.kept_cards, restored.deleted_cards) == (10, 0)
        assert notes_in(col, self.LAST_YEAR) == sorted(studied(rows, 9))
        assert first.sync(*rows).unchanged == 5


def test_two_computers_disagree(col, sheet, connect, study, use_note_type, tmp_path):
    """
    Two connected spreadsheets had the same title. So version 3.0.3 used the same note type
    for both, and lost track of it. On this computer, the second one had its last notes. The
    other computer took them for those of the first one, and created new ones for the second
    one, but in the deck of the first one: there, the decks had each other's names.
    """
    second = connect("SHEET2", "Physics")
    second.sync(*SECOND)
    name = naming.note_type_name("Biology", "Ana", naming.BASIC)
    note_type_id = create_model(col, name, naming.BASIC)["id"]
    notes = second.notes().values()
    use_note_type(note_type_id, *notes)
    for note in notes:
        study(note, reviews=2)
    second.as_in_303(note_types={})
    old_backup(col, tmp_path / "b.zip")
    put_mark(col, note_type_id, "SHEET1#", "Ana", naming.BASIC)
    col.remove_notes([note.id for note in notes])
    assert second.sync(*SECOND).created == 5
    cards = [i for note in second.notes().values() for i in note.card_ids()]
    col.set_deck(cards, sheet.deck_id)

    restored = bs.restore_backup(tmp_path / "b.zip")

    # Regression: the new ones stayed next to those in the backup.
    assert (restored.kept_cards, restored.deleted_cards) == (0, 0)
    for _ in range(2):
        assert sheet.sync(*FIRST).unchanged == 5
        assert second.sync(*SECOND).created == 0
        assert notes_in(col) == studied(FIRST, 1)
        assert notes_in(col, "Sheets2Anki::Physics") == studied(SECOND, 2)


def test_a_note_of_the_first_one_is_no_copy(col, sheet, connect, study, tmp_path):
    """
    The user had moved it into the deck of the second one. Since then, they have moved it
    back, and the second one has got the same row. Its new note is somewhere else.
    """
    second = connect("SHEET2", "Physics")
    second.sync(*SECOND)
    first, home = sheet.notes()["Ana_1"], sheet.notes()["Ana_2"].cards()[0].did
    col.set_deck(first.card_ids(), second.deck_id)
    bs.create_backup(tmp_path / "b.zip", with_deck=True)
    col.set_deck(first.card_ids(), home)
    assert second.sync(FIRST[0], *SECOND).created == 1
    study(second.notes()["Ana_1"], reviews=9)
    col.set_deck(second.notes()["Ana_1"].card_ids(), col.decks.id("Sheets2Anki::Exam"))

    restored = bs.restore_backup(tmp_path / "b.zip")

    assert (restored.kept_cards, restored.deleted_cards) == (1, 0)
    for _ in range(2):
        assert second.sync(FIRST[0], *SECOND).unchanged == 6
        assert sheet.sync(*FIRST).unchanged == 5
    assert notes_in(col, "Sheets2Anki::Exam") == studied(FIRST[:1], 9)


class TestTheirOwnNotes:
    """Version 3.0.3 also lost track of the note types of connected spreadsheets."""

    @pytest.fixture
    def path(self, col, sheet, tmp_path):
        """A backup from such a time. Then, the note type was registered again."""
        [note_type_id] = sheet.info["note_types"]
        sheet.as_in_303(note_types={})
        old_backup(col, tmp_path / "b.zip")
        register(sheet, note_type_id)
        return tmp_path / "b.zip"

    @staticmethod
    def restore(sheet, path):
        """Returns how many notes are taken for those of another spreadsheet."""
        bs.restore_backup(path)
        return len(cm.foreign_notes(sheet.info))

    def test_some_questions_were_corrected_since(self, col, sheet, path):
        rows = CORRECTED[:2] + FIRST[2:]
        sheet.sync(*rows)

        assert self.restore(sheet, path) == 0

        stats = sheet.sync(*rows)
        assert (stats.updated, stats.unchanged) == (2, 3)
        assert notes_in(col) == sorted(studied(rows, 1))

    @pytest.mark.parametrize(
        ("count", "corrected", "is_same"),
        [(4, 2, True), (4, 3, False), (3, 1, True), (2, 1, False), (2, 0, True)],
    )
    def test_how_many_have_to_be_the_same(
        self, connect, study, tmp_path, col, students, count, corrected, is_same
    ):
        """That is half of them, or all if there are only a few."""
        students("Ana")
        sheet = connect("SHEET1")
        sheet.sync(*FIRST[:count])
        [note_type_id] = sheet.info["note_types"]
        sheet.as_in_303(note_types={})
        old_backup(col, tmp_path / "b.zip")
        register(sheet, note_type_id)
        now = CORRECTED[:corrected] + FIRST[corrected:count]
        stats = sheet.sync(*now, confirm_replacement=lambda *_: True)
        assert stats.updated == corrected

        foreign = self.restore(sheet, tmp_path / "b.zip")

        # In any case, those that did not change are its own.
        assert foreign == (0 if is_same else corrected)

    def test_another_backup_tells_whose_they_are(self, col, sheet, path, tmp_path):
        """What the user moved in between does not come back."""
        old_backup(col, tmp_path / "other.zip")
        sheet.sync(*CORRECTED[:3], *FIRST[3:])
        assert self.restore(sheet, path) == 3
        [note_id] = col.find_notes('"QUESTION:First 1?"')
        assert note_id in cm.foreign_notes(sheet.info)
        col.set_deck(col.get_note(note_id).card_ids(), col.decks.id("Mine"))

        bs.restore_backup(tmp_path / "other.zip")

        assert notes_in(col, "Mine") == studied(FIRST[:1], 1)
        assert notes_in(col) == studied(FIRST[1:], 1)

    @pytest.mark.parametrize("are_left", [False, True])
    def test_the_deck_was_deleted_since(self, col, sheet, path, are_left):
        """
        Nothing in Anki tells that they are from this spreadsheet, or only one note that is
        in another deck. But the next synchronization knows.
        """
        notes = sheet.notes()
        if are_left:
            col.set_deck(notes.pop("Ana_5").card_ids(), col.decks.id("Mine"))
        col.decks.remove([sheet.deck_id])
        rows = CORRECTED[:2] + FIRST[2:]

        assert self.restore(sheet, path) == len(notes)

        stats = sheet.sync(*rows)
        assert (stats.updated, stats.unchanged) == (2, 3)
        assert cm.foreign_notes(sheet.info) == set()
        reviewed = [*notes_in(col), *(notes_in(col, "Mine") if are_left else ())]
        assert reviewed == sorted(studied(rows, 1))

    def test_another_format(self, col, sheet, path):
        """Versions differ in how they write clozes and spaces."""
        for note in sheet.notes().values():
            note["QUESTION"] = note["QUESTION"].replace(" ", "\u00a0")
            col.update_note(note)

        assert self.restore(sheet, path) == 0
