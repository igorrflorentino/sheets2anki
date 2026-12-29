"""A full restore brings the decks of a backup back, and never loses anything else."""

import contextlib
import dataclasses
import itertools
import json
import types
from pathlib import Path

import pytest

from src import anki_ops
from src import backup_decks
from src import backup_system as bs
from src import config_manager as cm
from src import decks
from src import meta_store
from src import naming
from src.backup_import import Imported
from src.backup_import import Twin
from src.backup_system import BackupError
from src.deck_options import apply_automatic_deck_options_system
from src.note_type_marks import Marks
from src.note_type_marks import put_mark
from src.note_type_marks import read_marks
from src.note_types import create_model
from src.note_types import update_existing_note_type_templates
from src.remote_deck import comparable
from src.templates_and_definitions import KEPT_TAG
from tests.backups import ROW
from tests.backups import ROW_2
from tests.backups import ROW_3
from tests.backups import deck_name
from tests.backups import deck_names
from tests.backups import edit_decks
from tests.backups import edit_zip
from tests.backups import old_backup
from tests.backups import rows_in
from tests.backups import state
from tests.conftest import without_marks

pytestmark = pytest.mark.integration


@pytest.fixture
def deck(connect, students, study, folder):
    """A synchronized deck with a studied card."""
    students("Ana")
    connected = connect()
    connected.sync(ROW, ("2", "Q2?", "A2!", "true", "Ana"))
    study(connected.notes()["Ana_1"], interval=30, reviews=7)
    return connected


def parts_of_note_types(col):
    """Returns the names of all fields and card types, by the id of the note type."""
    return {
        note_type["id"]: [
            part["name"] for part in note_type["flds"] + note_type["tmpls"]
        ]
        for note_type in col.models.all()
    }


def move_to_filtered_deck(col, search):
    """Studies some cards in a filtered deck, and returns its id."""
    deck_id = col.decks.new_filtered("Cram")
    config = col.decks.get(deck_id)
    config["terms"] = [[search, 100, 0]]
    col.decks.save(config)
    col.sched.rebuild_filtered_deck(deck_id)
    return deck_id


def add_card_type(col, note, name="Mine", field="ANSWER"):
    """Adds a card type to the note type of a note, as the user can do."""
    note_type, added = note.note_type(), col.models.new_template(name)
    added["qfmt"], added["afmt"] = f"{{{{{field}}}}}", "{{QUESTION}}"
    col.models.add_template(note_type, added)
    col.models.update_dict(note_type)


def add_copy(col, note, deck_name):
    """Adds a copy of a note, like "Create Copy" in Anki."""
    copy = col.new_note(note.note_type())
    copy.fields, copy.tags = [*note.fields], [*note.tags]
    col.add_note(copy, col.decks.id(deck_name))
    return copy


def made_card(
    tab,
    question="Q?",
    note_id=0,
    is_certain=True,
    is_at_home=True,
    is_foreign=False,
    texts=(("ANSWER", "A!"),),
    tags=(),
    row=1,
    number=0,
):
    """A card the add-on made from a row, as a restore sees it."""
    note = {"ID": f"Ana_{row}", "QUESTION": question, **dict(texts)}
    return backup_decks._Card(
        origin=backup_decks._Origin(tab, f"Ana_{row}", number),
        question=question,
        fields=list(note),
        values="\x1f".join(note.values()),
        tags=frozenset(tags),
        note_id=note_id,
        guid=f"guid {note_id}",
        is_certain=is_certain,
        is_at_home=is_at_home,
        is_foreign=is_foreign,
        note_type_id=0,
        deck_id=0,
    )


class TestFullRestore:
    def test_everything_is_as_it_was(self, col, deck, study, folder, tmp_path):
        path = tmp_path / "b.zip"
        bs.create_backup(path, with_deck=True)
        before = state(col)
        notes = deck.notes()
        study(notes["Ana_1"], interval=1, reviews=99)
        deck.sync(("1", "changed", "A!", "true", "Ana"), ("3", "new", "n"))
        assert state(col) != before

        restored = bs.restore_backup(path)

        assert state(col) == before
        assert restored.kept_cards == 0
        assert deck.info["local_deck_name"] == "Sheets2Anki::Biology"
        assert deck.sync(ROW, ("2", "Q2?", "A2!", "true", "Ana")).unchanged == 2
        assert Path(restored.safety_backup).parent == folder
        assert bs.read_backup(restored.safety_backup).has_deck

    @pytest.mark.parametrize("now", ["studied", "deleted", "never had them"])
    def test_ankiweb_cannot_merge_it(self, col, deck, study, tmp_path, now):
        """
        Anki does not tell AnkiWeb twice that something was deleted. So once one of the cards
        was deleted again, each synchronization ended with an error.
        """
        bs.create_backup(tmp_path / "b.zip", with_deck=True)
        study(deck.notes()["Ana_1"], interval=99)
        if now != "studied":
            col.remove_notes([note.id for note in deck.notes().values()])
        if now == "never had them":  # as on a new computer
            col.db.execute("delete from graves")
        col.db.execute("update col set scm = 0, ls = 1")  # It was synchronized before.

        bs.restore_backup(tmp_path / "b.zip")

        assert deck.notes()["Ana_1"].cards()[0].ivl == 30
        assert col.schema_changed() == (now != "never had them")

    def test_the_safety_backup_brings_the_state_back(self, col, deck, study, tmp_path):
        path = tmp_path / "b.zip"
        bs.create_backup(path, with_deck=True)
        study(deck.notes()["Ana_1"], interval=200, reviews=50)
        latest = state(col)

        safety_backup = bs.restore_backup(path).safety_backup
        assert state(col) != latest
        bs.restore_backup(safety_backup)

        assert state(col) == latest

    @pytest.mark.parametrize("name", ["Sheets2Anki::Bio", "Medicine::Bio"])
    def test_a_deck_that_was_disconnected_since(self, col, deck, study, tmp_path, name):
        # Regression: outside of the root deck, it was connected again, but did not get its
        # review history back.
        path = tmp_path / "b.zip"
        col.decks.rename(deck.deck_id, name)
        bs.create_backup(path, with_deck=True)
        before = state(col)
        study(deck.notes()["Ana_1"], interval=200, reviews=50)
        cm.disconnect_deck(deck.url)
        latest = state(col)

        restored = bs.restore_backup(path)
        assert state(col) == before
        assert col.decks.name(deck.deck_id) == name

        bs.restore_backup(restored.safety_backup)
        assert state(col) == latest

    @pytest.mark.parametrize("old, new", [("Bio", "Biology"), ("Medicine::Bio", "Bio")])
    def test_a_deck_that_was_renamed_since(self, col, deck, study, tmp_path, old, new):
        # Regression: outside of the root deck, the one with the new name stayed, empty.
        path = tmp_path / "b.zip"
        col.decks.rename(deck.deck_id, old)
        bs.create_backup(path, with_deck=True)
        before = deck_names(col), state(col)
        study(deck.notes()["Ana_1"], interval=200, reviews=50)
        col.decks.rename(deck.deck_id, new)
        latest = deck_names(col) - {"Medicine"}, state(col)

        restored = bs.restore_backup(path)
        assert (deck_names(col), state(col)) == before

        bs.restore_backup(restored.safety_backup)
        assert (deck_names(col) - {"Medicine"}, state(col)) == latest

    def test_a_card_of_the_user_in_a_deck_that_was_renamed_since(
        self, col, deck, add_basic, tmp_path
    ):
        """It stays next to the others."""
        bs.create_backup(tmp_path / "b.zip", with_deck=True)
        col.decks.rename(deck.deck_id, "Medicine::Bio")
        [card] = add_basic("Medicine::Bio::Mine").cards()

        bs.restore_backup(tmp_path / "b.zip")

        assert not col.decks.id_for_name("Medicine::Bio")
        card.load()
        assert col.decks.name(card.did) == "Sheets2Anki::Biology::Mine"

    def test_empty_decks_of_the_user(self, col, deck, tmp_path):
        """They stay, also those that the backup does not know."""
        col.decks.id("Mine::Old")
        bs.create_backup(tmp_path / "b.zip", with_deck=True)
        col.decks.id("Mine::New")

        bs.restore_backup(tmp_path / "b.zip")

        assert {"Mine", "Mine::Old", "Mine::New"} <= deck_names(col)

    def test_a_deck_that_was_created_since(self, col, deck, connect, study, tmp_path):
        """The user had deleted it before the backup, which has another one."""
        connect("SHEET2", "Physics").sync(ROW)
        col.decks.remove([deck.deck_id])
        bs.create_backup(tmp_path / "b.zip", with_deck=True)
        decks.ensure_local_deck(col, deck.key)
        deck.sync(ROW, ROW_2)
        study(deck.notes()["Ana_1"], interval=88)
        before = state(col)

        # Regression: they were deleted if the other spreadsheet had the same row.
        assert bs.restore_backup(tmp_path / "b.zip").kept_cards == 2
        assert state(col) == before
        assert deck.sync(ROW, ROW_2).unchanged == 2

    @pytest.mark.parametrize("is_moved", [False, True])
    def test_a_note_type_nobody_knows(self, col, deck, tmp_path, is_moved):
        """Version 3.0.3 lost track of some. The notes are still those of the backup."""
        deck.as_in_303(note_types={})
        bs.create_backup(tmp_path / "b.zip", with_deck=True)
        if is_moved:
            [card] = deck.notes()["Ana_1"].cards()
            col.set_deck([card.id], col.decks.id("Mine"))
        before = state(col)

        assert bs.restore_backup(tmp_path / "b.zip").kept_cards == 0
        assert state(col) == before

    def test_only_the_deck_tells_where_a_card_is_from(self, col, deck, tmp_path):
        """And that is another one now. It is still the same card."""
        note = deck.notes()["Ana_1"]
        deck.as_in_303(note_types={})
        bs.create_backup(tmp_path / "b.zip", with_deck=True)
        before = state(col)
        col.set_deck(note.card_ids(), col.decks.id("Sheets2Anki::Mine"))

        assert bs.restore_backup(tmp_path / "b.zip").kept_cards == 0
        assert state(col) == before

    @pytest.mark.parametrize("name", ["Science::Physics", "Sheets2Anki::Physics"])
    @pytest.mark.parametrize("since_then", ["synchronized", "renamed", "deleted"])
    def test_a_deck_without_cards(self, col, deck, connect, tmp_path, name, since_then):
        empty = connect("SHEET2", "Physics")
        col.decks.rename(empty.deck_id, name)
        deck_id = empty.deck_id
        bs.create_backup(tmp_path / "b.zip", with_deck=True)
        before = deck_names(col), state(col)
        if since_then == "deleted":
            col.decks.remove([deck_id])
        else:
            empty.sync(ROW)
        if since_then == "renamed":
            col.decks.rename(deck_id, "Mine")

        bs.restore_backup(tmp_path / "b.zip")

        # Regression: below the root deck, it was gone, with the name the user gave it.
        assert (deck_names(col), state(col)) == before
        assert deck_name(col, empty) == name

    def test_a_deck_only_the_backup_knows(
        self, col, deck, study, damage_settings, tmp_path
    ):
        """The settings are damaged, or the add-on was installed again."""
        # Regression: outside of the root deck, the cards stayed as they were. And if the
        # deck had another name now, the spreadsheet got an empty one.
        path = tmp_path / "b.zip"
        col.decks.rename(deck.deck_id, "Medicine::Bio")
        bs.create_backup(path, with_deck=True)
        before = state(col)
        study(deck.notes()["Ana_1"], interval=200, reviews=50)
        col.decks.rename(deck.deck_id, "Medicine::Biology")
        latest = state(col)
        damage_settings()

        restored = bs.restore_backup(path)
        assert state(col) == before
        assert col.decks.name(deck.deck_id) == "Medicine::Bio"

        bs.restore_backup(restored.safety_backup)
        assert state(col) == latest
        assert col.decks.name(deck.deck_id) == "Medicine::Biology"

    def test_an_unknown_deck_with_another_id(
        self, col, deck, add_basic, study, damage_settings, tmp_path
    ):
        """It is found by its name, although the user has added a card to it."""
        name = "Medicine::Bio"
        col.decks.rename(deck.deck_id, name)
        bs.create_backup(tmp_path / "b.zip", with_deck=True)
        before = state(col)
        study(deck.notes()["Ana_1"], interval=99)
        col.decks.rename(deck.deck_id, "old")
        own = add_basic(name)
        col.decks.rename(col.decks.id_for_name("old::Ana"), f"{name}::Ana")
        col.decks.remove([deck.deck_id])
        damage_settings()

        assert bs.restore_backup(tmp_path / "b.zip").kept_cards == 0

        assert [row for row in state(col) if row[0] != own.id] == before
        assert col.decks.name(own.cards()[0].did) == name

    @pytest.mark.parametrize("since_then", ["studied elsewhere", "disconnected"])
    def test_cards_the_addon_created_since(self, col, deck, tmp_path, since_then):
        """They do not stay next to those of the backup. The next sync creates them again."""
        bs.create_backup(tmp_path / "b.zip", with_deck=True)
        before = state(col)
        new = ("3", "new", "n", "true", "Ana")
        assert deck.sync(ROW, ("2", "Q2?", "A2!", "true", "Ana"), new).created == 1
        if since_then == "disconnected":
            cm.disconnect_deck(deck.url)
        else:
            move_to_filtered_deck(col, "deck:Sheets2Anki")

        restored = bs.restore_backup(tmp_path / "b.zip")

        assert (state(col), restored.kept_cards) == (before, 0)
        assert restored.deleted_cards == 1

    @pytest.mark.parametrize("row", ["2", "3"])
    @pytest.mark.parametrize("change", ["QUESTION", "ANSWER", "MNEMONIC", "tags"])
    def test_a_copy_the_user_changed(self, col, deck, study, tmp_path, row, change):
        """
        With "Create Copy" in Anki's browser. Regression: it was deleted, although no
        synchronization creates it again.
        """
        bs.create_backup(tmp_path / "b.zip", with_deck=True)
        assert deck.sync(ROW, ROW_2, ROW_3).created == 1
        original = deck.notes()[f"Ana_{row}"]
        copy = col.new_note(original.note_type())
        copy.fields = [*original.fields]
        if change == "tags":
            copy.tags = [*original.tags, "exam"]
        else:
            copy[change] = "my own"
        col.add_note(copy, original.cards()[0].did)
        study(copy, interval=99)

        restored = bs.restore_backup(tmp_path / "b.zip")

        assert (restored.kept_cards, restored.deleted_cards) == (1, 1)
        assert [card.ivl for card in col.get_note(copy.id).cards()] == [99]
        assert col.card_count() == 3

    @pytest.mark.parametrize("row", ["2", "3"])
    def test_a_copy_the_user_did_not_change(self, col, deck, tmp_path, row):
        """It would stay next to the note of its row."""
        bs.create_backup(tmp_path / "b.zip", with_deck=True)
        before = state(col)
        deck.sync(ROW, ROW_2, ROW_3)
        original = deck.notes()[f"Ana_{row}"]
        add_copy(col, original, col.decks.name(original.cards()[0].did))

        restored = bs.restore_backup(tmp_path / "b.zip")

        assert (state(col), restored.kept_cards) == (before, 0)
        assert restored.deleted_cards == (2 if row == "3" else 1)

    def test_a_cloze_added_since(self, col, deck, tmp_path):
        """The note is older, but the next synchronization creates its card again."""
        old = ("1", "{{c1::one}} and two", "", "true", "Ana")
        new = ("1", "{{c1::one}} and {{c2::two}}", "", "true", "Ana")
        deck.sync(old, ROW_2)
        bs.create_backup(tmp_path / "b.zip", with_deck=True)
        before = state(col)
        deck.sync(new, ROW_2)
        assert len(deck.notes()["Ana_1"].cards()) == 2

        restored = bs.restore_backup(tmp_path / "b.zip")

        assert (state(col), restored.kept_cards) == (before, 0)
        deck.sync(new, ROW_2)
        assert len(deck.notes()["Ana_1"].cards()) == 2

    @pytest.mark.parametrize("is_first", [False, True])
    def test_a_card_type_added_since(self, col, deck, tmp_path, is_first):
        """
        Regression: its cards were deleted. Synchronizing only creates new notes. And if the
        user had put it first, the other cards were not restored: Anki does not import a
        card if another one of the note has its number.
        """
        bs.create_backup(tmp_path / "b.zip", with_deck=True)
        add_card_type(col, deck.notes()["Ana_1"])
        if is_first:
            note_type = deck.notes()["Ana_1"].note_type()
            col.models.reposition_template(note_type, note_type["tmpls"][1], 0)
            col.models.update_dict(note_type)
        assert deck.sync(ROW, ROW_2, ROW_3).created == 1

        def mine():
            cards = [col.get_card(i) for i in sorted(col.find_cards("card:Mine"))]
            return [(card.id, card.ivl, card.note()["ID"]) for card in cards]

        for days, card_id in enumerate(col.find_cards("card:Mine"), start=80):
            col.db.execute("update cards set ivl = ? where id = ?", days, card_id)
        before = [card for card in mine() if card[2] != "Ana_3"]
        col.db.execute("update cards set ivl = 1 where ivl = 30")

        restored = bs.restore_backup(tmp_path / "b.zip")

        assert (restored.kept_cards, restored.deleted_cards) == (2, 2)
        assert mine() == before
        assert len(before) == 2
        assert [30] == [c.ivl for c in deck.notes()["Ana_1"].cards() if c.ivl < 80]
        assert deck.sync(ROW, ROW_2, ROW_3).created == 1
        assert len(deck.notes()["Ana_3"].cards()) == 2

    def test_card_types_that_replaced_ours(self, col, deck, tmp_path):
        """Their cards stay, although the notes do not have an older one any more."""
        bs.create_backup(tmp_path / "b.zip", with_deck=True)
        for name, field in (("Mine", "ANSWER"), ("Mine too", "ID")):
            add_card_type(col, deck.notes()["Ana_1"], name, field)
        note_type = deck.notes()["Ana_1"].note_type()
        col.models.remove_template(note_type, note_type["tmpls"][0])
        col.models.update_dict(note_type)
        mine = sorted(col.find_cards("card:Mine*"))
        assert len(mine) == col.card_count() == 4

        restored = bs.restore_backup(tmp_path / "b.zip")

        assert (restored.kept_cards, restored.deleted_cards) == (4, 0)
        assert sorted(col.find_cards("card:Mine*")) == mine
        assert [c.ivl for c in deck.notes()["Ana_1"].cards()].count(30) == 1
        assert col.card_count() == 6

    def test_a_copy_has_a_card_type_added_since(self, col, deck, tmp_path):
        """
        Regression: the card of the original was deleted without a word. The backup has the
        copy, which is in a deck of the user, but not its new card.
        """
        original = deck.notes()["Ana_1"]
        add_copy(col, original, "Medicine")
        bs.create_backup(tmp_path / "b.zip", with_deck=True)
        add_card_type(col, original)
        mine = sorted(col.find_cards("card:Mine"))
        assert len(mine) == 3

        restored = bs.restore_backup(tmp_path / "b.zip")

        assert (restored.kept_cards, restored.deleted_cards) == (2, 0)
        assert sorted(col.find_cards("card:Mine")) == mine

    @pytest.mark.parametrize("name", ["Sheets2Anki::Exam", "Exam"])
    def test_a_later_copy_has_a_card_type_added_since(self, col, deck, tmp_path, name):
        """The backup has the same note, but not this card of it."""
        bs.create_backup(tmp_path / "b.zip", with_deck=True)
        original = deck.notes()["Ana_1"]
        add_card_type(col, original)
        copy = add_copy(col, original, "Sheets2Anki::Exam")
        cards = copy.card_ids()
        col.set_deck(cards[1:], col.decks.id(name))

        restored = bs.restore_backup(tmp_path / "b.zip")

        # Regression: only the added card of the copy stayed, and nobody said so.
        assert col.get_note(copy.id).card_ids() == cards
        in_root_deck = {"Sheets2Anki::Exam": 4, "Exam": 3}[name]
        assert (restored.kept_cards, restored.deleted_cards) == (in_root_deck, 0)

    @pytest.mark.parametrize("moved", [[], [1], [2], [1, 2]])
    def test_a_new_note_with_two_cards(self, col, deck, tmp_path, moved):
        """
        Regression: if the user had moved one of them, only the other one was deleted. But
        a synchronization creates none for a note that exists.
        """
        bs.create_backup(tmp_path / "b.zip", with_deck=True)
        new = ("3", "{{c1::one}} and {{c2::two}}", "", "true", "Ana")
        deck.sync(ROW, ROW_2, new)
        for number in moved:
            col.set_deck(col.find_cards(f"card:{number}"), col.decks.id("Exam"))
        cards = col.find_cards("ID:Ana_3")

        restored = bs.restore_backup(tmp_path / "b.zip")

        assert restored.deleted_cards == (0 if moved else 2)
        assert col.find_cards("ID:Ana_3") == (cards if moved else [])
        assert deck.sync(ROW, ROW_2, new).created == (0 if moved else 1)
        assert len(col.find_cards("ID:Ana_3")) == 2

    @pytest.mark.parametrize("student", ["Bia", "[MISSING_STUDENT]"])
    def test_a_student_the_backup_turns_off(
        self, col, deck, students, study, tmp_path, student
    ):
        """Regression: their cards were deleted, and not created again."""
        students("Ana", sync_missing_students_notes=False)
        bs.create_backup(tmp_path / "b.zip", with_deck=True)
        name = "" if student == "[MISSING_STUDENT]" else student
        students("Ana", *filter(None, [name]), sync_missing_students_notes=True)
        rows = (ROW, ROW_2, ROW_3, ("4", "Q4?", "A4!", "true", name))
        assert deck.sync(*rows).created == 2
        study(deck.notes()[f"{student}_4"], interval=99)

        restored = bs.restore_backup(tmp_path / "b.zip")

        assert (restored.kept_cards, restored.deleted_cards) == (1, 1)
        # Their note type has no notes from the backup, so it is still certain whose it is.
        kept = deck.notes()[f"{student}_4"]
        assert kept.mid in Marks(col).of(f"{deck.key}#")
        assert deck.sync(*rows).created == 1
        kept.load()
        assert kept.cards()[0].ivl == 99

    def test_the_name_of_the_note_type_tells_no_student(self, col, deck, tmp_path):
        """Versions before 3.0.0 made such ones."""
        note_type_id = str(deck.notes()["Ana_1"].mid)
        note_types = {note_type_id: "Sheets2Anki - Biology - Basic"}
        deck.as_in_303(note_types=note_types)
        bs.create_backup(tmp_path / "b.zip", with_deck=True)
        before = state(col)
        new = col.new_note(deck.notes()["Ana_1"].note_type())
        new.fields = [*deck.notes()["Ana_1"].fields]
        new["ID"], new["QUESTION"] = "Ana_3", "Q3?"
        col.add_note(new, deck.notes()["Ana_1"].cards()[0].did)

        restored = bs.restore_backup(tmp_path / "b.zip")

        assert (restored.kept_cards, restored.deleted_cards) == (0, 1)
        assert state(col) == before

    def test_a_note_the_user_kept(self, col, deck, study, tmp_path):
        """Its row is gone, but the user refused to delete it."""
        rows = (ROW, ROW_2)
        bs.create_backup(tmp_path / "b.zip", with_deck=True)
        assert deck.sync(*rows, ROW_3, ("4", "Q4?", "A4!", "true", "Ana")).created == 2
        kept = deck.notes()["Ana_3"]
        study(kept, interval=99)
        kept.tags.append("SHEETS2ANKI::Kept")
        col.update_note(kept)

        restored = bs.restore_backup(tmp_path / "b.zip")

        # Regression: it was deleted, although no synchronization creates it again.
        assert (restored.kept_cards, restored.deleted_cards) == (1, 1)
        assert deck.notes().keys() == {"Ana_1", "Ana_2", "Ana_3"}
        assert deck.notes()["Ana_3"].cards()[0].ivl == 99

    @pytest.mark.parametrize("is_known", [True, False])
    @pytest.mark.parametrize(
        ("changes", "tags", "kept"),
        [
            ({}, [], 0),
            ({}, ["leech", "SHEETS2ANKI::Topics::other"], 0),
            ({}, ["marked"], 0),  # The older one has it, too.
            ({}, ["exam"], 1),
            ({"QUESTION": "another"}, [], 1),
            ({"ANSWER": "another"}, [], 1),
            ({"MNEMONIC": "my own"}, [], 1),
        ],
    )
    def test_a_copy_made_since(
        self, col, deck, tmp_path, is_known, changes, tags, kept
    ):
        """
        Version 3.0.3 made notes again if it had lost track of them, sometimes in another
        deck. The backup has the older one.
        """
        original = deck.notes()["Ana_1"]
        original.tags.append("marked")
        col.update_note(original)
        if not is_known:
            cm.update_deck_info(deck.key, note_types={})
        bs.create_backup(tmp_path / "b.zip", with_deck=True)
        before = state(col)
        copy = col.new_note(original.note_type())
        texts = {"ID": "Ana_1", "QUESTION": "Q?", "ANSWER": "A!", **changes}
        for name, text in texts.items():
            copy[name] = text
        copy.tags = tags
        col.add_note(copy, col.decks.id("Sheets2Anki::Other"))

        restored = bs.restore_backup(tmp_path / "b.zip")

        assert restored.kept_cards == kept
        assert [card for card in state(col) if card[0] != copy.id] == before
        assert col.card_count() == 2 + kept

    @pytest.mark.parametrize("is_made_again", [False, True])
    def test_one_of_two_copies_is_not_in_the_backup(
        self, col, deck, study, tmp_path, is_made_again
    ):
        """An older version left it out, because it was in a filtered deck."""

        def make_copy():
            copy = col.new_note(deck.notes()["Ana_1"].note_type())
            copy["ID"], copy["QUESTION"], copy["ANSWER"] = ROW[0:3]
            copy["ID"] = "Ana_1"
            col.add_note(copy, deck.deck_id)
            return study(copy, interval=77)

        copy = make_copy()
        cram = move_to_filtered_deck(col, f"cid:{copy.id}")
        old_backup(col, tmp_path / "old.zip", created_at=None)
        col.decks.remove([cram])
        before = state(col)
        if is_made_again:  # Then the cards have other ids than those in the backup.
            col.decks.remove([deck.deck_id])
            decks.ensure_local_deck(col, deck.key)
            deck.sync(ROW, ROW_2)
            copy = make_copy()

        restored = bs.restore_backup(tmp_path / "old.zip")

        # Regression: the other one was taken for it, so it was deleted without a word.
        assert restored.kept_cards == 1
        assert col.get_card(copy.id).ivl == 77
        others = [row for row in state(col) if row[5] != copy.id]
        assert others == [row for row in before if row[6] != 77]

    def test_a_deck_that_was_deleted_since(self, col, deck, add_basic, tmp_path):
        """The safety backup knows nothing of its cards, so it does not delete them."""
        path = tmp_path / "b.zip"
        add_basic("Sheets2Anki::Mine")
        col.decks.rename(deck.deck_id, "Medicine::Bio")
        bs.create_backup(path, with_deck=True)
        before = state(col)
        col.decks.remove([deck.deck_id])

        restored = bs.restore_backup(path)
        assert (state(col), restored.kept_cards) == (before, 0)

        # Regression: it did not count them.
        assert bs.restore_backup(restored.safety_backup).kept_cards == 2
        assert state(col) == before
        assert deck.sync(ROW, ("2", "Q2?", "A2!", "true", "Ana")).unchanged == 2

    def test_a_disconnected_deck(self, col, deck, connect, tmp_path):
        """Connected again, the spreadsheet goes on with the deck from the backup."""
        col.decks.rename(deck.deck_id, "My biology")
        cm.disconnect_deck(deck.url)
        bs.create_backup(tmp_path / "b.zip", with_deck=True)
        old_id = col.decks.id_for_name("My biology")
        anki_ops.remove_decks(col, anki_ops.deck_tree_ids(col, old_id))

        bs.restore_backup(tmp_path / "b.zip")

        assert connect().info["local_deck_name"] == "My biology"
        assert deck.deck_id != old_id
        assert deck.sync(ROW, ("2", "Q2?", "A2!", "true", "Ana")).unchanged == 2

    def test_the_options_group_was_replaced_since(self, col, deck, tmp_path):
        def options():
            return col.decks.config_dict_for_deck_id(deck.deck_id)

        apply_automatic_deck_options_system()
        group = options()
        group["new"]["perDay"] = 77
        col.decks.update_config(group)
        bs.create_backup(tmp_path / "b.zip", with_deck=True)
        col.decks.remove_config(group["id"])
        apply_automatic_deck_options_system()
        assert options()["new"]["perDay"] == 20

        # Regression: the next sync applied the new one again.
        bs.restore_backup(tmp_path / "b.zip")
        apply_automatic_deck_options_system()

        assert (options()["id"], options()["new"]["perDay"]) == (group["id"], 77)

    def test_a_backup_without_decks_deletes_nothing(self, col, deck, tmp_path, folder):
        """It used to delete the deck, and then report success."""
        path = tmp_path / "b.zip"
        bs.create_backup(path, with_deck=False)
        before = state(col)

        with pytest.raises(BackupError, match="only settings"):
            bs.restore_backup(path)

        assert state(col) == before
        assert not folder.exists()

    @pytest.mark.parametrize(
        ("step", "has_begun"),
        [
            ("restore_meta", False),
            ("import_next_to", True),
            ("relink_local_decks", True),
            ("generate_missing_cards", True),
        ],
    )
    def test_a_failure_half_way_changes_nothing(
        self, col, deck, study, tmp_path, monkeypatch, step, has_begun
    ):
        path = tmp_path / "b.zip"
        bs.create_backup(path, with_deck=True)
        study(deck.notes()["Ana_1"], interval=77)
        cm.set_timer_position("hidden")
        before, meta = state(col), cm.get_meta()
        last_step = col.undo_status().undo

        def fail(*_, **__):
            raise RuntimeError("something went wrong")

        monkeypatch.setattr(backup_decks, step, fail)

        with pytest.raises(RuntimeError, match="something went wrong"):
            bs.restore_backup(path)

        assert state(col) == before
        assert cm.get_meta() == meta
        # Regression: these steps were undone already, and redoing them deleted all.
        assert col.undo_status().undo == ("" if has_begun else last_step)
        assert not col.undo_status().redo
        assert deck.sync(ROW, ("2", "Q2?", "A2!", "true", "Ana")).unchanged == 2

    @pytest.mark.parametrize(
        ("failing", "is_restored"),
        [(1, False), (2, True)],
        ids=["with the decks", "at the end"],
    )
    def test_the_undo_history_cannot_be_dropped(
        self, col, deck, study, tmp_path, monkeypatch, failing, is_restored
    ):
        path = tmp_path / "b.zip"
        bs.create_backup(path, with_deck=True)
        restored = state(col), cm.get_timer_position()
        study(deck.notes()["Ana_1"], interval=77)
        cm.set_timer_position("hidden")
        changed = state(col), cm.get_timer_position()
        forget, calls = anki_ops.forget_undo_history, itertools.count(1)

        def fail_once(col):
            if next(calls) == failing:
                raise RuntimeError("something went wrong")
            forget(col)

        monkeypatch.setattr(anki_ops, "forget_undo_history", fail_once)
        # Regression: afterwards, the decks were restored, but not the settings. Or both
        # were, but the restore seemed to have failed.
        fails = pytest.raises(RuntimeError)
        with contextlib.nullcontext() if is_restored else fails:
            bs.restore_backup(path)

        now = state(col), cm.get_timer_position()
        assert now == (restored if is_restored else changed)

    @pytest.mark.parametrize("restore", [bs.restore_backup, bs.restore_settings])
    def test_the_disk_becomes_full(self, col, deck, tmp_path, monkeypatch, restore):
        # Regression: putting the settings back needed space, too. So those of the backup
        # stayed, with the decks from before.
        path = tmp_path / "b.zip"
        bs.create_backup(path, with_deck=True)
        deck.sync(("1", "changed", "A!", "true", "Ana"))
        col.decks.rename(deck.deck_id, "Sheets2Anki::Renamed")
        cm.set_timer_position("hidden")
        before, meta = state(col), cm.get_meta()
        write = meta_store._write_atomic
        left = 0

        def limited_disk(path, data):
            nonlocal left
            if left == 0:
                raise OSError("No space left on device")
            left -= 1
            write(path, data)

        monkeypatch.setattr(meta_store, "_write_atomic", limited_disk)
        with pytest.raises(cm.MetaStoreError, match="No space left"):
            restore(path)
        for possible in itertools.count():
            left = possible
            with contextlib.suppress(cm.MetaStoreError):
                restore(path)
                break
            assert (state(col), cm.get_meta()) == (before, meta)

        assert possible > 2  # The settings and their copy, more than once
        assert cm.get_meta() != meta

    @pytest.mark.parametrize("restore", [bs.restore_backup, bs.restore_settings])
    def test_damaged_settings_stay_damaged_after_a_failure(
        self, deck, damage_settings, tmp_path, monkeypatch, restore
    ):
        # Regression: they became the defaults, as if no spreadsheet was connected.
        bs.create_backup(tmp_path / "b.zip", with_deck=True)
        damage_settings()

        def fail(*_, **__):
            raise RuntimeError("something went wrong")

        monkeypatch.setattr(bs, "relink_local_decks", fail)
        with pytest.raises(RuntimeError, match="something went wrong"):
            restore(tmp_path / "b.zip")

        with pytest.raises(cm.MetaStoreError):
            cm.get_meta()

    def test_without_a_safety_backup_nothing_happens(self, col, deck, tmp_path):
        path = tmp_path / "b.zip"
        bs.create_backup(path, with_deck=True)
        (tmp_path / "file").touch()
        cm.set_auto_backup_config(directory=str(tmp_path / "file" / "x"))
        before = state(col)

        with pytest.raises(BackupError, match="Nothing was restored"):
            bs.restore_backup(path)

        assert state(col) == before

    def test_it_cannot_be_undone(self, col, deck, connect, tmp_path):
        """That would leave the settings of the backup with the decks from before."""
        path = tmp_path / "b.zip"
        bs.create_backup(path, with_deck=True)
        connect("SHEET2", "Physics").sync(ROW)
        cm.set_timer_position("hidden")  # so that the cards are changed at the end
        update_existing_note_type_templates(col)

        bs.restore_backup(path)

        assert not col.undo_status().undo

    @pytest.mark.parametrize("info", [{}, {"created_at": None}, {"created_at": "?"}])
    def test_cards_an_old_backup_left_out_stay(
        self, col, deck, connect, study, tmp_path, info
    ):
        # Regression: they were deleted, because the backup claims to have everything.
        moved = connect("SHEET2", "Physics")
        moved.sync(ROW)
        study(moved.notes()["Ana_1"], interval=365, reviews=50)
        col.decks.rename(col.decks.get(moved.deck_id), "Medicine::Physics")
        in_filtered_deck = deck.notes()["Ana_1"].cards()[0].id
        cram = move_to_filtered_deck(col, f"cid:{in_filtered_deck}")
        old_backup(col, tmp_path / "old.zip", **info)
        study(deck.notes()["Ana_2"], interval=3)
        col.decks.remove([cram])
        before = {row[5]: row for row in state(col)}

        restored = bs.restore_backup(tmp_path / "old.zip")

        after = {row[5]: row for row in state(col)}
        assert restored.kept_cards == 2
        assert after.keys() == before.keys()
        assert after[in_filtered_deck] == before[in_filtered_deck]
        (card,) = moved.notes()["Ana_1"].cards()
        assert after[card.id] == before[card.id]
        # The one that is in the backup is what it was then.
        assert deck.notes()["Ana_2"].cards()[0].ivl == 0
        for connected in (deck, moved):
            rows = [ROW, ("2", "Q2?", "A2!", "true", "Ana")][: len(connected.notes())]
            assert connected.sync(*rows).unchanged == len(rows)

    @pytest.mark.parametrize("own_deck", ["Sheets2Anki::Mine", "Sheets2Anki::Biology"])
    def test_cards_of_the_user_since_then_stay(
        self, col, deck, add_basic, study, tmp_path, own_deck
    ):
        bs.create_backup(tmp_path / "b.zip", with_deck=True)
        before = state(col)
        card = study(add_basic(own_deck), interval=44)
        deck.sync(("1", "changed", "A!", "true", "Ana"), ("3", "new", "n"))

        restored = bs.restore_backup(tmp_path / "b.zip")

        assert restored.kept_cards == 1
        assert col.get_card(card.id).ivl == 44
        assert col.decks.name(col.get_card(card.id).did) == own_deck
        assert [row for row in state(col) if row[5] != card.id] == before

    def test_pictures(self, col, deck, add_basic, tmp_path):
        picture = Path(col.media.dir(), col.media.write_data("cell.png", b"a picture"))
        add_basic("Sheets2Anki::Biology", f'<img src="{picture.name}">')
        bs.create_backup(tmp_path / "b.zip", with_deck=True)
        picture.unlink()

        bs.restore_backup(tmp_path / "b.zip")

        assert picture.read_bytes() == b"a picture"

    @pytest.mark.parametrize("fails", [False, True])
    def test_note_types_are_read_again(self, col, deck, tmp_path, monkeypatch, fails):
        # Regression: Anki kept using those it had read before the import.
        (note_type_id,) = [int(i) for i in deck.info["note_types"]]

        def font_size():
            return col.models.get(note_type_id)["flds"][0]["size"]

        def make_newer(db):
            """Anki only replaces note types that are older."""
            note_types = json.loads(db.execute("select models from col").fetchone()[0])
            note_types[str(note_type_id)]["mod"] += 1000
            note_types[str(note_type_id)]["flds"][0]["size"] = 77
            db.execute("update col set models = ?", (json.dumps(note_types),))

        def fail(*_, **__):
            assert font_size() == 77
            raise RuntimeError("something went wrong")

        old_backup(col, tmp_path / "old.zip")
        edit_decks(tmp_path / "old.zip", make_newer)
        if fails:
            monkeypatch.setattr(backup_decks, "relink_local_decks", fail)
        size = font_size()

        with contextlib.suppress(RuntimeError):
            bs.restore_backup(tmp_path / "old.zip")

        assert font_size() == (size if fails else 77)

    def test_a_note_type_without_an_id(self, col, deck, tmp_path):
        """The user renamed the field."""
        bs.create_backup(tmp_path / "b.zip", with_deck=True)
        note_type = deck.notes()["Ana_1"].note_type()
        [field] = [f for f in note_type["flds"] if f["name"] == "ID"]
        col.models.rename_field(note_type, field, "Key")
        col.models.update_dict(note_type)
        before = state(col)

        restored = bs.restore_backup(tmp_path / "b.zip")

        assert (state(col), restored.kept_cards) == (before, 0)

    @pytest.mark.parametrize("is_known", [True, False])
    def test_a_deck_that_was_created_again(
        self, col, deck, study, students, tmp_path, is_known
    ):
        """
        Its cards have other ids than those in the backup, and may be older than it. This
        is also what a backup from another computer looks like.
        """
        rows = (ROW, ("5", "{{c1::a}} and {{c2::b}}", "", "true", "Ana"))
        deck.sync(*rows)
        if not is_known:  # The user removed the student from the list. The notes stay.
            cm.save_global_student_config([], available_students=[])
        bs.create_backup(tmp_path / "old.zip", with_deck=True)
        students("Ana")
        old = state(col)
        col.decks.remove([deck.deck_id])
        decks.ensure_local_deck(col, deck.key)
        assert deck.sync(*rows).created == 2
        study(deck.notes()["Ana_5"], interval=5)
        if not is_known:
            cm.save_global_student_config([], available_students=[])
        new = state(col)
        assert {row[5] for row in old}.isdisjoint(row[5] for row in new)

        restored = bs.restore_backup(tmp_path / "old.zip")
        assert (state(col), restored.kept_cards) == (old, 0)

        restored = bs.restore_backup(restored.safety_backup)
        assert (state(col), restored.kept_cards) == (new, 0)
        students("Ana")
        assert deck.sync(*rows).unchanged == 2

    @pytest.mark.parametrize("own_id", ["", "mine", "Ana's own", "Bia_1"])
    @pytest.mark.parametrize("name", ["Sheets2Anki::Biology", "Mine"])
    def test_notes_that_are_not_from_a_spreadsheet_stay(
        self, col, deck, study, tmp_path, own_id, name
    ):
        """The user added them by hand, with a note type of the add-on."""
        # Regression: those with an ID were deleted, and the add-on said nothing. No
        # synchronization creates them again, because there is no student with this name.
        bs.create_backup(tmp_path / "b.zip", with_deck=True)
        before = state(col)
        note = col.new_note(deck.notes()["Ana_1"].note_type())
        note["ID"], note["QUESTION"] = own_id, "mine"
        col.add_note(note, col.decks.id(name))
        study(note, interval=44)
        [own] = [row for row in state(col) if row[0] == note.id]

        restored = bs.restore_backup(tmp_path / "b.zip")

        assert restored.kept_cards == (name != "Mine")
        assert state(col) == [*before, own]

    def test_cards_of_the_user_next_to_a_moved_deck_are_not_touched(
        self, col, deck, add_basic, study, tmp_path
    ):
        # Regression: a restore deleted everything the user had added below it.
        col.decks.rename(col.decks.get(deck.deck_id), "Medicine::Biology")
        old = study(add_basic("Medicine::Biology::Mine"), interval=44)
        bs.create_backup(tmp_path / "b.zip", with_deck=True)
        study(old.note(), interval=55)
        new = add_basic("Medicine::Biology::Mine", "newer").cards()[0]
        study(deck.notes()["Ana_1"], interval=1)

        restored = bs.restore_backup(tmp_path / "b.zip")

        assert restored.kept_cards == 0
        assert col.get_card(old.id).ivl == 55
        assert col.decks.name(col.get_card(new.id).did) == "Medicine::Biology::Mine"
        assert deck.notes()["Ana_1"].cards()[0].ivl == 30

    def test_if_those_cards_cannot_stay_nothing_is_restored(
        self, col, deck, add_basic, tmp_path, monkeypatch
    ):
        bs.create_backup(tmp_path / "b.zip", with_deck=True)
        add_basic("Sheets2Anki::Mine")
        before = state(col)
        remove_decks = anki_ops.remove_decks
        monkeypatch.setattr(
            anki_ops, "remove_decks", lambda col, ids, _: remove_decks(col, ids)
        )

        with pytest.raises(BackupError, match=r"1 card\(s\) .* would be lost"):
            bs.restore_backup(tmp_path / "b.zip")

        assert state(col) == before

    @pytest.mark.parametrize("has_other_type", [False, True])
    def test_part_of_a_note_may_be_missing(
        self, col, deck, study, tmp_path, has_other_type
    ):
        deck.sync(("5", "{{c1::a}} and {{c2::b}}", "", "true", "Ana"))
        first, second = deck.notes()["Ana_5"].cards()
        study(first.note(), interval=20)
        col.db.execute("update notes set mod = 1000")
        old_backup(col, tmp_path / "old.zip")
        # As some versions of Anki did when the card was in a filtered deck.
        delete = f"delete from cards where id = {first.id}"
        edit_decks(tmp_path / "old.zip", lambda db: db.execute(delete))
        deck.sync(("5", "{{c1::a}} and {{c2::changed}}", "", "true", "Ana"))
        if has_other_type:  # Then Anki does not import the other card, either.
            own_type = col.models.copy(first.note_type())
            col.db.execute(
                "update notes set mid = ? where id = ?", own_type["id"], first.nid
            )
        else:
            own_type = first.note_type()
        note_types = parts_of_note_types(col)
        col.db.execute("update notes set mod = 2000")

        restored = bs.restore_backup(tmp_path / "old.zip")

        assert restored.kept_cards == (2 if has_other_type else 1)
        note = deck.notes()["Ana_5"]
        assert [card.id for card in note.cards()] == [first.id, second.id]
        assert note.cards()[0].ivl == 20
        content = "changed" if has_other_type else "b"
        assert note["QUESTION"] == f"{{{{c1::a}}}} and {{{{c2::{content}}}}}"
        assert (note.mod == 2000) == has_other_type
        assert note.mid == own_type["id"]
        assert parts_of_note_types(col) == note_types

    @pytest.mark.parametrize("parent", ["Sheets2Anki", "Sheets2Anki::Biology"])
    def test_the_default_deck_below_the_root_deck(
        self, col, deck, study, add_basic, tmp_path, parent
    ):
        in_it, below_it = add_basic("Default"), add_basic("Default::Mine")
        study(in_it, interval=200)
        col.decks.id("Default::Empty")
        col.decks.reparent([1], col.decks.id(parent))
        path = tmp_path / "b.zip"
        bs.create_backup(path, with_deck=True)
        before = state(col)
        since = add_basic(f"{parent}::Default", "since then")
        study(in_it, interval=1)

        bs.restore_backup(path)

        assert [row for row in state(col) if row[5] != since.cards()[0].id] == before
        assert col.decks.name(1) == f"{parent}::Default"
        assert {in_it.cards()[0].did, since.cards()[0].did} == {1}
        assert col.decks.name(below_it.cards()[0].did) == f"{parent}::Default::Mine"
        assert deck.sync(ROW, ("2", "Q2?", "A2!", "true", "Ana")).unchanged == 2

    def test_other_decks_of_the_user_are_not_touched(
        self, col, deck, add_basic, study, tmp_path
    ):
        path = tmp_path / "b.zip"
        kept = add_basic("Medicine", "mine")
        study(kept, interval=44)
        bs.create_backup(path, with_deck=True)
        study(kept, interval=55)

        bs.restore_backup(path)

        assert kept.cards()[0].ivl == 55

    def test_decks_the_user_moved_are_included(self, col, deck, study, tmp_path):
        """Only the decks below "Sheets2Anki" used to be in the backup."""
        col.decks.rename(col.decks.get(deck.deck_id), "Medicine::Bio")
        path = tmp_path / "b.zip"
        bs.create_backup(path, with_deck=True)
        before = state(col)
        study(deck.notes()["Ana_1"], interval=1)

        bs.restore_backup(path)

        assert state(col) == before
        assert deck.info["local_deck_name"] == "Medicine::Bio"
        assert col.decks.name(deck.deck_id) == "Medicine::Bio"

    def test_on_another_computer(self, col, deck, connect, tmp_path):
        """There, nothing exists yet, and Anki assigns new ids to the decks."""
        path = tmp_path / "b.zip"
        bs.create_backup(path, with_deck=True)
        before = state(col)
        anki_ops.remove_decks(col, decks.own_area(col, deck.key))
        anki_ops.remove_unused_note_types(col, cm.get_deck_note_type_ids(deck.url))
        cm.save_meta({"decks": {}})

        bs.restore_backup(path)

        assert state(col) == before
        assert deck.sync(ROW, ("2", "Q2?", "A2!", "true", "Ana")).unchanged == 2

    def test_cards_the_user_moved_away_meanwhile(
        self, col, deck, add_basic, study, tmp_path
    ):
        """They are in no deck that is replaced, so the notes stay exactly as they are."""
        path = tmp_path / "b.zip"
        own = add_basic("Sheets2Anki::Mine")
        bs.create_backup(path, with_deck=True)
        notes = [deck.notes()["Ana_1"], own]
        for note in notes:
            col.set_deck([note.cards()[0].id], col.decks.id("Mine"))
            study(note, interval=99)
            note.fields[1] = "changed"
            note.tags = ["mine"]
            col.update_note(note)
        before = {row[5]: row for row in state(col)}
        times = "select id, mod from notes where tags = ' mine '"
        changed_at = col.db.all(times)

        bs.restore_backup(path)

        # Regression: they got their old content back. The safety backup did not have the
        # new one, because it did not have these cards.
        assert col.note_count() == 3
        after = {row[5]: row for row in state(col)}
        for card in (notes[0].cards()[0].id, notes[1].cards()[0].id):
            assert after[card] == before[card]
        assert col.db.all(times) == changed_at

    def test_one_card_of_a_note_moved_away(self, col, deck, study, tmp_path):
        """The other one is replaced, and it has to fit the content of the note."""
        path = tmp_path / "b.zip"
        deck.sync(ROW, ("5", "{{c1::a}} and {{c2::b}}", "", "true", "Ana"))
        first, second = deck.notes()["Ana_5"].cards()
        study(first.note(), interval=20)
        bs.create_backup(path, with_deck=True)
        col.set_deck([first.id], col.decks.id("Mine"))
        deck.sync(ROW, ("5", "{{c1::changed}}", "", "true", "Ana"))
        study(first.note(), interval=99)
        col.remove_cards_and_orphaned_notes([second.id])
        latest = state(col)

        restored = bs.restore_backup(path)

        note = deck.notes()["Ana_5"]
        assert [(c.id, c.ivl) for c in note.cards()] == [(first.id, 99), (second.id, 0)]
        assert col.decks.name(note.cards()[0].did) == "Mine"

        bs.restore_backup(restored.safety_backup)
        assert [row for row in state(col) if row[5] != second.id] == latest

    def test_a_question_became_a_cloze(self, col, deck, tmp_path):
        # Regression: if its card was in another deck, Anki could not merge the two note
        # types, and the backup was refused.
        path = tmp_path / "b.zip"
        bs.create_backup(path, with_deck=True)
        before = state(col)
        [card] = deck.notes()["Ana_2"].cards()
        col.set_deck([card.id], col.decks.id("Exam"))
        cloze_row = ("2", "{{c1::Q2}}?", "A2!", "true", "Ana")
        deck.sync(("1", "changed", "A!", "true", "Ana"), cloze_row)
        [cloze] = [row for row in state(col) if row[5] == card.id]
        assert cloze[2] != before[1][2]

        assert bs.restore_backup(path).kept_cards == 0

        assert state(col) == [before[0], cloze]
        assert deck.sync(ROW, cloze_row).unchanged == 2

    def test_an_id_that_the_user_has_changed(self, col, deck, tmp_path):
        """It is still the same note, so none of the user's own stays next to it."""
        bs.create_backup(tmp_path / "b.zip", with_deck=True)
        before = state(col)
        note = deck.notes()["Ana_1"]
        note["ID"] = "Ana_7"
        col.update_note(note)

        restored = bs.restore_backup(tmp_path / "b.zip")

        assert state(col) == before
        assert restored.kept_cards == 0

    def test_a_note_type_that_anki_has_to_add(self, col, deck, add_basic, tmp_path):
        """
        It has another field now, and Anki must not merge the note types, because one of the
        user's own has fewer fields.
        """
        own_type = add_basic(deck_name(col, deck)).note_type()
        path = tmp_path / "b.zip"
        bs.create_backup(path, with_deck=True)
        col.models.remove_field(own_type, own_type["flds"][1])
        own_type["tmpls"][0]["afmt"] = "text"
        col.models.update_dict(own_type)
        note_type = deck.notes()["Ana_1"].note_type()
        col.models.add_field(note_type, col.models.new_field("Added later"))
        col.models.update_dict(note_type)
        rows = [("1", "Corrected?", "A!", "true", "Ana"), ROW_2]
        deck.sync(*rows)
        add_basic(deck_name(col, deck), "since then")

        assert bs.restore_backup(path).kept_cards == 1  # Everything was done twice.

        # Regression: this was not registered. So the note seemed to be from another
        # spreadsheet, and the row got a new one.
        added = deck.notes()["Ana_1"].mid
        assert added != note_type["id"]
        assert deck.info["unclear_notes"][str(added)] == []
        assert all(col.models.get(int(i)) for i in deck.info["note_types"])
        assert deck.sync(*rows).updated == 1
        [card] = deck.notes()["Ana_1"].cards()
        assert (card.note()["QUESTION"], card.reps) == ("Corrected?", 7)

    @pytest.mark.parametrize("is_foreign", [False, True])
    def test_notes_that_may_be_from_another_spreadsheet(
        self, col, deck, tmp_path, is_foreign
    ):
        """The settings in the backup know them, and the present ones do not any more."""
        note = deck.notes()["Ana_2"]
        examined = {str(note.mid): []}
        unclear = {cm.ANY_NOTE_TYPE if is_foreign else str(note.mid): [note.id]}
        cm.update_deck_info(deck.key, unclear_notes={**examined, **unclear})
        bs.create_backup(tmp_path / "b.zip", with_deck=True)
        cm.update_deck_info(deck.key, unclear_notes=examined)

        bs.restore_backup(tmp_path / "b.zip")

        assert deck.info["unclear_notes"] == {**examined, **unclear}
        assert deck.sync(ROW).deleted == 0

    def test_a_later_note_that_may_be_from_another_spreadsheet(
        self, col, deck, tmp_path
    ):
        """It stays, and the settings in the backup know nothing of it."""
        bs.create_backup(tmp_path / "b.zip", with_deck=True)
        note = col.new_note(deck.notes()["Ana_1"].note_type())
        note["ID"], note["QUESTION"] = "Ana_3", "From another one?"
        col.add_note(note, col.decks.id("Mine"))
        unclear = {str(note.mid): [note.id]}
        cm.update_deck_info(deck.key, unclear_notes=unclear)

        bs.restore_backup(tmp_path / "b.zip")

        assert deck.info["unclear_notes"] == unclear
        assert deck.sync(ROW, ROW_2, ROW_3).created == 1
        assert col.get_note(note.id)["QUESTION"] == "From another one?"

    @pytest.mark.parametrize("deleted_since", [False, True])
    def test_cards_in_a_filtered_deck(self, col, deck, tmp_path, deleted_since):
        cram = move_to_filtered_deck(col, "deck:Sheets2Anki")
        path = tmp_path / "b.zip"
        bs.create_backup(path, with_deck=True)
        before = state(col)
        if deleted_since:
            col.decks.remove([cram])

        bs.restore_backup(path)

        assert state(col) == before
        cards = [card for note in deck.notes().values() for card in note.cards()]
        homes = {col.decks.name(card.odid) for card in cards}
        assert len(cards) == 2
        assert all(name.startswith("Sheets2Anki::Biology::Ana") for name in homes)

    def test_note_types_that_changed_since_are_not_duplicated(
        self, col, deck, tmp_path
    ):
        path = tmp_path / "b.zip"
        bs.create_backup(path, with_deck=True)
        note_type = col.models.get(deck.notes()["Ana_1"].mid)
        col.models.add_field(note_type, col.models.new_field("Added later"))
        note_type["tmpls"][0]["qfmt"] += "<!-- newer -->"
        col.models.update_dict(note_type)
        count = len(col.models.all_names_and_ids())

        bs.restore_backup(path)

        assert len(col.models.all_names_and_ids()) == count
        assert deck.sync(ROW, ("2", "Q2?", "A2!", "true", "Ana")).unchanged == 2

    @pytest.mark.parametrize("removed", ["field", "card type"])
    def test_a_note_type_of_the_user_that_changed_since(
        self, col, deck, study, tmp_path, removed
    ):
        """
        Regression: Anki put back what the user had removed, for their notes in other
        decks, too.
        """
        note_type = col.models.by_name("Basic (and reversed card)")
        in_backup, elsewhere = (col.new_note(note_type) for _ in range(2))
        for note, name in ((in_backup, "Sheets2Anki::Mine"), (elsewhere, "Languages")):
            note["Front"], note["Back"] = name, "text"
            col.add_note(note, col.decks.id(name))
            study(note, interval=50)
        bs.create_backup(tmp_path / "b.zip", with_deck=True)
        if removed == "field":
            col.models.remove_field(note_type, note_type["flds"][1])
            for number, template in enumerate(note_type["tmpls"]):
                template["qfmt"], template["afmt"] = f"{number} {{{{Front}}}}", "text"
        else:
            col.models.remove_template(note_type, note_type["tmpls"][1])
        col.models.update_dict(note_type)
        note_types = parts_of_note_types(col)
        cards = [(card.id, card.ivl) for card in elsewhere.cards()]

        bs.restore_backup(tmp_path / "b.zip")

        assert note_types.items() <= parts_of_note_types(col).items()
        assert [(card.id, card.ivl) for card in elsewhere.cards()] == cards
        # The one in the backup has a note type of its own now.
        [note_id] = col.find_notes("deck:Sheets2Anki::Mine")
        assert col.get_note(note_id)["Back"] == "text"
        assert [card.ivl for card in col.get_note(note_id).cards()] == [50, 0]
        assert deck.sync(ROW, ROW_2).unchanged == 2

    def test_a_backup_of_an_older_version(self, col, deck, study, tmp_path):
        meta = cm.get_meta()
        del meta["config"]["ai_assistance_api_keys"]
        meta["config"]["ai_assistance_api_key"] = "old key"
        old_backup(col, tmp_path / "old.zip", meta)
        before = [row[:3] + row[5:8] for row in state(col)]
        study(deck.notes()["Ana_1"], interval=1)

        bs.restore_backup(tmp_path / "old.zip")

        assert [row[:3] + row[5:8] for row in state(col)] == before
        assert cm.get_ai_assistance_config()["api_key"] == "old key"
        assert not (tmp_path / "addon" / "config.json").exists()

    def test_note_types_without_a_mark(self, col, deck, add_basic, tmp_path):
        """Only those of the add-on tell that their notes were restored."""
        without_marks(col)
        add_basic("Sheets2Anki::Mine")
        old_backup(col, tmp_path / "old.zip")

        bs.restore_backup(tmp_path / "old.zip")

        assert Marks(col).restored == {int(i) for i in deck.info["note_types"]}

    def test_notes_that_stay_but_get_their_old_content(self, col, deck, tmp_path):
        """The backup may have had notes of another spreadsheet with this note type."""
        old_backup(col, tmp_path / "old.zip")
        note_type = deck.notes()["Ana_1"].note_type()
        assert note_type["id"] in Marks(col).of(f"{deck.key}#")
        added = col.models.new_template("Mine")
        added["qfmt"], added["afmt"] = "{{ANSWER}}", "{{QUESTION}}"
        col.models.add_template(note_type, added)
        col.models.update_dict(note_type)

        assert bs.restore_backup(tmp_path / "old.zip").kept_cards == 2

        assert note_type["id"] in Marks(col).restored
        assert not Marks(col).of(f"{deck.key}#")


class TestConnectedSince:
    """The backup knows nothing of a spreadsheet that was connected later."""

    @pytest.fixture
    def path(self, deck, tmp_path):
        bs.create_backup(tmp_path / "b.zip", with_deck=True)
        return tmp_path / "b.zip"

    @pytest.fixture
    def later(self, path, connect, study):
        later = connect("SHEET2", "Physics")
        later.sync(ROW)
        study(later.notes()["Ana_1"], interval=99, reviews=9)
        return later

    @pytest.mark.parametrize("restore", [bs.restore_backup, bs.restore_settings])
    @pytest.mark.parametrize("name", ["Sheets2Anki::Physics", "Mine::Physics"])
    def test_it_stays(self, col, deck, later, path, name, restore):
        # Regression: a full restore disconnected it, and deleted its cards if they were
        # below the root deck. The question before promised something else.
        col.decks.rename(later.deck_id, name)
        before = state(col)

        restore(path)

        assert state(col) == before
        assert cm.get_remote_decks().keys() == {deck.key, later.key}
        assert col.decks.name(later.deck_id) == name
        assert later.sync(ROW).unchanged == 1

    @pytest.mark.parametrize("restore", [bs.restore_backup, bs.restore_settings])
    def test_it_stays_disconnected(self, col, deck, connect, later, path, restore):
        cm.disconnect_deck(later.url)
        before = state(col)

        restore(path)

        assert state(col) == before
        assert cm.get_remote_decks().keys() == {deck.key}
        assert connect("SHEET2", "Physics").sync(ROW).unchanged == 1

    def test_it_has_the_name_of_a_deck_in_the_backup(
        self, col, deck, add_basic, later, path
    ):
        """Anki would put the cards of both into the same deck."""
        add_basic("Sheets2Anki::Biology_2")
        before = state(col)
        for connected, name in ((deck, "Biology old"), (later, "Biology")):
            col.decks.rename(connected.deck_id, f"Sheets2Anki::{name}")
            decks.ensure_local_deck(col, connected.key)

        bs.restore_backup(path)

        assert deck.info["local_deck_name"] == "Sheets2Anki::Biology"
        assert later.info["local_deck_name"] == "Sheets2Anki::Biology_3"
        for connected in (deck, later):
            area = decks.own_area(col, connected.key)
            assert set(anki_ops.note_ids_in_decks(col, area)) == {
                note.id for note in connected.notes().values()
            }
        assert [row[:9] for row in state(col)] == [row[:9] for row in before]

    def test_connected_again_since(self, col, connect, deck, tmp_path):
        """In the backup it is disconnected, and had another name and note type."""
        cm.disconnect_deck(deck.url)
        path = tmp_path / "disconnected.zip"
        bs.create_backup(path, with_deck=True)
        before = state(col)
        [old_note_types] = [i["note_types"] for i in cm.get_known_decks().values()]
        anki_ops.remove_decks(col, decks.own_area(col, deck.key))
        anki_ops.remove_unused_note_types(col, old_note_types)
        deck.forget()
        again = connect(deck.key, "Life")
        again.sync(ROW, ROW_3)
        [new_note_type] = again.info["note_types"]

        # The card of row 3 stays, because it is not connected in the backup. So the next
        # synchronization would not create it again.
        assert bs.restore_backup(path).kept_cards == 1
        [new] = [row for row in state(col) if str(row[2]) == new_note_type]
        assert new[3].startswith("Ana_3\x1f")
        assert [row for row in state(col) if row != new] == before
        assert again.info["note_types"].keys() == {new_note_type, *old_note_types}
        assert again.info["local_deck_name"] == "Sheets2Anki::Biology"

    @pytest.mark.parametrize("question", ["Q?", "another"])
    def test_a_card_in_the_deck_of_the_other_spreadsheet(
        self, col, deck, later, path, study, question
    ):
        """The user moved it there."""
        # Regression: it was deleted, because the restored spreadsheet has a row with the
        # same ID. But that is another one.
        later.sync(("1", question, "A!", "true", "Ana"))
        moved = study(later.notes()["Ana_1"], interval=88)
        col.set_deck([moved.id], deck.deck_id)
        new = deck.sync(ROW, ROW_2, ROW_3)
        assert (new.created, new.deleted) == (1, 0)
        other = study(deck.notes()["Ana_3"], interval=77)
        col.set_deck([other.id], later.deck_id)

        restored = bs.restore_backup(path)

        assert restored.kept_cards == 2
        assert [col.get_card(card.id).ivl for card in (moved, other)] == [88, 77]
        assert deck.sync(ROW, ROW_2, ROW_3).unchanged == 3
        assert later.sync(("1", question, "A!", "true", "Ana")).unchanged == 1
        assert col.card_count() == 4

    def test_its_deck_was_renamed_since(
        self, col, deck, connect, remote_deck, tmp_path
    ):
        """
        The settings had been lost when the backup was made. So only the marks of the note
        types tell whose notes are in it.
        """
        path, content = tmp_path / "forgotten.zip", remote_deck(ROW, ROW_2)
        cm.forget_deck(cm.disconnect_deck(deck.url))
        bs.create_backup(path, with_deck=True)
        before = state(col)
        again = connect(deck.key, content=content)
        col.decks.rename(again.deck_id, "Sheets2Anki::Mine")

        restored = bs.restore_backup(path)

        assert (restored.kept_cards, restored.deleted_cards) == (0, 0)
        # Regression: this one stayed, but empty, and its notes were in another deck.
        assert not col.decks.by_name("Sheets2Anki::Mine")
        decks.ensure_local_deck(col, again.key, content)
        assert deck_name(col, again) == "Sheets2Anki::Biology"
        assert len(rows_in(col, again)) == 2
        assert again.sync(ROW, ROW_2).unchanged == 2
        assert state(col) == before

    @pytest.mark.parametrize("name", ["Sheets2Anki::Mine", "Mine"])
    def test_a_deck_without_cards(self, col, connect, path, name):
        empty = connect("SHEET2", "Physics")
        deck_id = empty.deck_id
        col.decks.rename(deck_id, name)

        bs.restore_backup(path)

        # Regression: below the root deck, it was gone, with the name the user gave it.
        assert (empty.deck_id, deck_name(col, empty)) == (deck_id, name)

    def test_the_deck_was_empty_and_has_another_name_now(
        self, col, deck, connect, tmp_path
    ):
        """Two spreadsheets with one title. Without the first, the other one gets its name."""
        # Regression: both had the same deck after the restore.
        second = connect("SHEET2", "Biology")
        name = deck_name(col, second)
        assert name != "Sheets2Anki::Biology"
        bs.create_backup(tmp_path / "b.zip", with_deck=True)
        before = state(col)
        anki_ops.remove_decks(col, decks.own_area(col, deck.key))
        deck.forget()
        col.decks.rename(second.deck_id, "Sheets2Anki::Biology")
        second.sync(ROW_3)

        bs.restore_backup(tmp_path / "b.zip")

        assert state(col) == before
        assert deck_name(col, deck) == "Sheets2Anki::Biology"
        assert deck_name(col, second) == name
        assert rows_in(col, second) == []

    def test_a_deck_that_did_not_exist(self, col, deck, connect, later, tmp_path):
        """It must not get the deck of another spreadsheet that has its old name."""
        path = tmp_path / "new.zip"
        col.decks.remove([deck.deck_id])
        cm.disconnect_deck(deck.url)
        col.decks.rename(later.deck_id, "Sheets2Anki::Biology")
        bs.create_backup(path, with_deck=True)

        bs.restore_backup(path)

        assert decks.local_deck_ids(col) == {later.key: later.deck_id}
        assert deck_name(col, later) == "Sheets2Anki::Biology"


class TestMovedByTheUser:
    """
    The user moved a card from the deck of one spreadsheet directly into that of another one.
    Then version 3.0.3 registered its note type for both.
    """

    ROWS = (("1", "p1", "", "true", "Ana"), ("2", "p2", "", "true", "Ana"))

    @pytest.fixture
    def physics(self, deck, connect):
        """The other spreadsheet."""
        physics = connect("SHEET2", "Physics")
        physics.sync(*self.ROWS)
        self.forget_progress(deck, physics)
        return physics

    @staticmethod
    def forget_progress(*connected):
        """Version 3.0.3 did not store what this one knows after a synchronization."""
        for one in connected:
            one.as_in_303()

    @staticmethod
    def move(col, card, deck):
        """The next synchronization with version 3.0.3 followed."""
        col.set_deck([card.id], deck.deck_id)
        name = "Sheets2Anki - Biology - Ana - Basic"
        cm.register_note_types(deck.url, {card.note().mid: name})

    def test_since(self, col, deck, physics, study, tmp_path):
        before = state(col)
        old_backup(col, tmp_path / "old.zip")
        self.move(col, study(physics.notes()["Ana_1"], interval=88), deck)

        # Regression: it stayed where it was, as if the backup had the card of the other one.
        assert bs.restore_backup(tmp_path / "old.zip").kept_cards == 0
        assert state(col) == before

    def test_created_since(self, col, deck, physics, study, tmp_path):
        old_backup(col, tmp_path / "old.zip")
        rows = (*self.ROWS, ("3", "p3", "", "true", "Ana"))
        physics.sync(*rows)
        self.forget_progress(deck, physics)
        card = study(physics.notes()["Ana_3"], interval=77)
        self.move(col, card, deck)

        # Regression: it was deleted, like the cards that are where the add-on put them.
        assert bs.restore_backup(tmp_path / "old.zip").kept_cards == 1
        assert col.get_card(card.id).ivl == 77
        assert physics.sync(*rows).unchanged == 3

    def test_moved_back_since(self, col, deck, physics, study, tmp_path):
        card = physics.notes()["Ana_1"].cards()[0]
        self.move(col, card, deck)
        before = state(col)
        old_backup(col, tmp_path / "old.zip")
        col.set_deck([card.id], card.did)
        study(card.note(), interval=88)

        assert bs.restore_backup(tmp_path / "old.zip").kept_cards == 0
        assert state(col) == before

    @pytest.mark.parametrize("restore", [bs.restore_backup, bs.restore_settings])
    def test_the_backup_has_it(self, col, deck, physics, tmp_path, restore):
        """Whose it is does not depend on the version that made the backup."""
        [own], [other] = deck.info["note_types"], physics.info["note_types"]
        self.move(col, physics.notes()["Ana_1"].cards()[0], deck)
        old_backup(col, tmp_path / "old.zip")

        restore(tmp_path / "old.zip")

        assert deck.info["note_types"].keys() == {own}
        assert physics.info["note_types"].keys() == {other}
        assert (
            deck.sync(ROW, ROW_2).unchanged == physics.sync(*self.ROWS).unchanged == 2
        )


class TestCardsInOtherDecks:
    """
    The user may have moved cards of a spreadsheet to decks of their own. A complete backup
    has them, too, but a restore leaves these decks alone.
    """

    @pytest.fixture
    def moved(self, col, deck, study):
        note = deck.notes()["Ana_1"]
        col.set_deck(note.card_ids(), col.decks.id("My own::Difficult"))
        assert deck.sync(ROW, ROW_2).unchanged == 2
        study(note, interval=99)
        return note

    @pytest.fixture
    def path(self, moved, add_basic, tmp_path):
        """That of a complete backup."""
        add_basic("My own::Difficult")
        bs.create_backup(tmp_path / "b.zip", with_deck=True)
        return tmp_path / "b.zip"

    def test_on_another_computer(self, col, deck, moved, path):
        """Regression: they were not in the backup. The next sync created them as new."""
        before = [card for card in state(col) if card[3].startswith("Ana_")]
        TestNamesInOldBackups.lose_everything(col)

        restored = bs.restore_backup(path)

        assert (restored.kept_cards, restored.deleted_cards) == (0, 0)
        assert state(col) == before
        assert deck.sync(ROW, ROW_2).unchanged == 2

    @pytest.mark.parametrize("is_renamed", [False, True])
    def test_those_that_are_still_there_stay_as_they_are(
        self, col, deck, moved, study, path, is_renamed
    ):
        study(moved, interval=120)
        options = col.decks.add_config("Hard")
        parent, own = (
            col.decks.by_name(name) for name in ("My own", "My own::Difficult")
        )
        for one in (parent, own):
            col.decks.set_config_id_for_deck_dict(one, options["id"])
        if is_renamed:
            col.decks.rename(parent["id"], "Hard")
        before, decks_before = state(col), deck_names(col)

        restored = bs.restore_backup(path)

        assert (restored.kept_cards, restored.deleted_cards) == (0, 0)
        assert state(col) == before
        assert deck_names(col) == decks_before
        for one in (parent, own):
            assert col.decks.config_dict_for_deck_id(one["id"])["name"] == "Hard"
        assert deck.sync(ROW, ROW_2).unchanged == 2

    @pytest.mark.parametrize("since_then", ["moved back", "deleted", "created again"])
    def test_the_others_come_back(self, col, deck, moved, study, path, since_then):
        before = state(col)
        if since_then == "moved back":
            study(moved, interval=120)
            col.set_deck(moved.card_ids(), deck.deck_id)
        else:
            col.remove_notes([moved.id])
        if since_then == "created again":
            assert deck.sync(ROW, ROW_2).created == 1

        restored = bs.restore_backup(path)

        assert (restored.kept_cards, restored.deleted_cards) == (0, 0)
        assert state(col) == before
        assert deck.sync(ROW, ROW_2).unchanged == 2

    @pytest.mark.parametrize("is_examined", [True, False])
    def test_what_may_be_of_another_spreadsheet(
        self, col, deck, study, tmp_path, is_examined
    ):
        """
        It is not in the backup, and stays as it is. So does one that no synchronization
        with this version had examined at that time.
        """
        note = deck.notes()["Ana_1"]
        col.set_deck(note.card_ids(), col.decks.id("Mine"))
        [note_type_id] = deck.info["note_types"]
        unclear = {note_type_id: [note.id]}
        deck.as_in_303(**({"unclear_notes": unclear} if is_examined else {}))
        bs.create_backup(tmp_path / "b.zip", with_deck=True)
        cm.update_deck_info(deck.key, unclear_notes={**unclear, "0": [note.id]})
        study(note, interval=120)
        before = state(col)

        restored = bs.restore_backup(tmp_path / "b.zip")

        assert (restored.kept_cards, restored.deleted_cards) == (0, 0)
        assert state(col) == before
        assert note.id in cm.unclear_notes(deck.info)

        TestNamesInOldBackups.lose_everything(col)
        bs.restore_backup(tmp_path / "b.zip")
        assert [card[3][:5] for card in state(col)] == ["Ana_2"]

    def test_what_is_known_now_of_those_that_stay(self, deck, moved, path):
        """The backup has the same note, but they do not come from there."""
        [note_type_id] = deck.info["note_types"]
        unclear = {note_type_id: [moved.id, deck.notes()["Ana_2"].id]}
        cm.update_deck_info(deck.key, unclear_notes=unclear)

        bs.restore_backup(path)

        assert deck.info["unclear_notes"] == {note_type_id: [moved.id]}


class TestLostCards:
    """
    Which of the replaced cards the backup does not have. Here, all were made from row 1,
    and their ids are 1, 2, ... After the import, there is one card from this row, which
    has another id.
    """

    @staticmethod
    def card(tab="SHEET1#", question="Q?", **options):
        return made_card(tab, question, **options)

    @pytest.fixture
    def note(self, deck):
        """That of the card after the import."""
        return deck.notes()["Ana_1"]

    @pytest.fixture
    def lost(self, col, note):
        """
        Args of the function:
            back: The cards that have the same id after the import, by id.
            staying: The numbers of those that are not replaced.
        """

        def find(*replaced, later=(), new=(), restored=(note,), back=(), staying=()):
            from_backup = {card_id for each in restored for card_id in each.card_ids()}
            others = {*col.db.list("select id from cards")} - from_backup
            known = {**dict(enumerate(replaced, start=1)), **dict(back)}
            plan = dataclasses.replace(
                backup_decks._plan(col, cm.get_meta(), None, backup_decks._Kept()),
                cards=known.keys() - {*staying},
                known=known,
                later_cards={*later, *new},
                new_cards={*new},
            )
            in_package = {each.id for each in restored}
            now = backup_decks._cards_by_id(col, plan.prefixes)
            return backup_decks._missing_cards(
                col, plan, others, now, in_package, set()
            )

        return find

    @pytest.fixture
    def nobody_knows(self, col, deck, note):
        """Nothing tells which spreadsheet the restored card is from."""
        deck.as_in_303(note_types={})
        col.set_deck(note.card_ids(), col.decks.id("Mine"))

    def test_there_is_one_in_the_backup(self, lost):
        assert lost(self.card(), self.card(question="other")) == {2}

    def test_there_was_one_before(self, lost):
        """It is not from the backup."""
        assert lost(self.card(), restored=()) == {1}
        assert lost(self.card(), later=[1], restored=()) == {1}

    def test_those_that_are_created_again_come_first(self, lost):
        assert lost(self.card(), self.card(), new=[2]) == {1}

    def test_those_in_the_deck_come_first(self, lost):
        assert lost(self.card(is_at_home=False), self.card()) == {1}

    def test_there_was_a_copy(self, note, lost):
        """The backup has only one of the notes. Its guid tells which one that is."""
        original = self.card()._replace(guid=note.guid)
        assert lost(original, self.card()) == {2}
        assert lost(self.card(), original) == {1}
        # Regression: if two computers restored the same note, both have the same guid.
        assert lost(original, original) == {2}

    def test_the_question_was_corrected_since(self, lost):
        """If it is not certain where a card is from, it may be another one."""
        assert lost(self.card(question="other")) == set()
        assert lost(self.card(question="other", is_certain=False)) == {1}
        assert lost(self.card(is_certain=False)) == set()

    def test_the_rows_were_replaced_since(self, lost):
        """The user is told how many of the new cards are deleted."""
        same, *others = (self.card(question=text) for text in ("Q?", "other", "more"))
        # Regression: the card in the backup counted as an older version of this one.
        assert lost(others[0], new=[1]) == {1}
        assert lost(others[0], later=[1]) == {1}
        assert lost(*others, same, new=[1, 2, 3]) == {1, 2}
        # One of two copies has the question of the row in the backup.
        assert lost(others[0], same, new=[1, 2]) == {1}
        assert lost(others[0], same, later=[1, 2]) == {1}
        assert lost(others[0], new=[1], restored=()) == {1}

    def test_some_questions_were_corrected_since(self, deck, lost):
        """
        The notes are not those in the backup, for example because their deck was deleted in
        between. But if at least half of the questions are the same, so are the rows.
        """
        same, corrected = self.card(), self.card(question="better", row=2)
        another = self.card(question="another", row=3)
        both = deck.notes().values()

        assert lost(same, corrected, later=[1, 2], restored=both) == set()
        cards = (same, corrected, another)
        assert lost(*cards, later=[1, 2, 3], restored=both) == {2, 3}
        # Only those that are replaced tell, and only those that come from the backup.
        assert lost(*cards, later=[1, 2, 3], restored=both, staying=[3]) == set()
        others = (self.card(question="better"), self.card(question="Q2?", row=2))
        assert lost(*others, later=[1, 2]) == {1, 2}

    def test_the_one_with_the_same_question_is_the_same(self, col, note, lost):
        """The backup has two cards that were made from this row."""
        copy = col.new_note(note.note_type())
        copy.fields = [*note.fields]
        copy["QUESTION"] = "another"
        col.add_note(copy, note.cards()[0].did)
        both = (note, copy)

        for question, rest in (("Q?", "another"), ("another", "Q?")):
            certain = self.card(question=question)
            uncertain = self.card(question=rest, is_certain=False)
            assert lost(certain, uncertain, restored=both) == set()
            assert lost(certain, certain, uncertain, restored=both) == {3}
            # That one comes first, although it is the later one.
            corrected = self.card(question="corrected")
            assert lost(corrected, uncertain, restored=both) == set()

    def test_one_card_of_a_copy_stays(self, deck, note, lost):
        """Then the others do, too, although the backup has the same ones."""
        (first,), (second,) = (each.card_ids() for each in deck.notes().values())
        copied, added = (self.card(note_id=7, number=n) for n in (0, "Mine"))
        back = {first: self.card(note_id=note.id)}

        assert lost(copied, later=[1], back=back) == set()
        assert lost(copied, added, later=[1, 2], back=back) == {1, 2}
        assert lost(copied, added, later=[1, 2], back=back, staying=[2]) == {1}
        # The next synchronization creates them again.
        assert lost(copied, added, new=[1, 2], back=back) == {2}
        # The backup has the copy, too, but this card was created since.
        back[second] = self.card(note_id=7, question="Q2?", row=2)
        both = deck.notes().values()
        assert lost(copied, later=[1], restored=both, back=back) == {1}

    def test_unknown_ones_are_compared_by_question(self, lost, nobody_knows):
        same, other = self.card(None), self.card(None, "other", note_id=1)
        # Both may be the user's if they are not newer than the backup.
        assert lost(same, other) == {1, 2}
        assert lost(same, other, later=[1, 2]) == {2}

    @pytest.mark.parametrize("question", ["Q?", "other"])
    def test_only_the_present_one_is_known(self, lost, nobody_knows, question):
        # Regression: with the same question, it counted as a copy, and was deleted without
        # a word. But the one in the backup may be another spreadsheet's.
        assert lost(self.card(question=question), later=[1]) == {1}

    def test_only_the_one_in_the_backup_is_known(self, lost):
        assert lost(self.card(None), later=[1]) == set()
        assert lost(self.card(None, "other"), later=[1]) == {1}
        assert lost(self.card("SHEET2#"), later=[1]) == {1}


class TestPlanning:
    """What a restore finds out before it changes anything."""

    def test_names_of_the_decks_in_the_backup(self):
        """None is for two spreadsheets, and the connected one is right."""

        def entry(deck_id, name):
            return {"local_deck_id": deck_id, "local_deck_name": name}

        connected = {"S1": entry(1, "A"), "S2": entry(None, "B")}
        others = {"S3": entry(3, ""), "S4": entry(4, "a"), "S5": entry(5, "C")}
        stored = cm.complete_meta({"decks": connected, "disconnected_decks": others})
        tabs = cm.decks_by_tab(stored).keys()

        names = backup_decks._names_in_backup(stored, tabs)
        assert names == {"S1#": "A", "S5#": "C"}
        names = backup_decks._names_in_backup(stored, tabs - {"S1#"})
        assert names == {"S4#": "a", "S5#": "C"}

    @pytest.mark.parametrize(
        ("old", "new", "others", "is_alike"),
        [
            ("S1#", "S1#0", [], True),
            ("S1#0", "S1#", [], True),
            ("S1#7", "S1#0", [], False),
            ("S1#", "S2#0", [], False),
            ("S1#", "S1#0", ["S1#0"], False),  # The backup knows this one, too.
        ],
    )
    @pytest.mark.parametrize("has_deck", [False, True])
    def test_tabs_that_may_be_the_same(
        self, col, deck, old, new, others, is_alike, has_deck
    ):
        def settings(*tabs):
            gids = {tab: tab.partition("#")[2] or None for tab in tabs}
            entries = {tab: {"sheet_gid": gid} for tab, gid in gids.items()}
            return cm.complete_meta({"decks": {}, "disconnected_decks": entries})

        note = deck.notes()["Ana_1"]
        cm.save_meta(settings(new))
        cards = {1: made_card(new, note_id=note.id)}

        found = backup_decks._look_alikes(
            col, {old: [5] if has_deck else []}, cards, settings(old, *others)
        )

        content = {(old, new): {("Ana_1", "Q?")}}
        assert found == (content if is_alike and not has_deck else {})

    @pytest.mark.parametrize(
        ("present", "restored", "is_same"),
        [
            ("12", "12", True),
            ("1", "1234", True),
            ("1234", "1", True),
            ("1256", "1234", True),
            ("1567", "1234", False),
            ("12678", "12345", False),
            ("5", "1234", False),
            ("", "12", False),
            ("12", "", False),
        ],
    )
    def test_whether_they_are_the_same(
        self, col, connect, students, present, restored, is_same
    ):
        """That is the case if they have half of the questions of the smaller one."""
        students("Ana")
        deck = connect()
        deck.sync(*((n, f"Q{n} {{{{c1::x}}}}", "", "true", "Ana") for n in restored))
        # Versions differ in how they write clozes and spaces.
        content = {(f"Ana_{n}", f"Q{n}x") for n in present}
        alike = {("SHEET1#", "SHEET1#0"): content}
        plan = types.SimpleNamespace(look_alikes=alike, rows_in_other_decks={})
        found = {"SHEET1#": deck.deck_id}

        expected = pytest.raises(backup_decks._SameTab)
        with expected if is_same else contextlib.nullcontext():
            backup_decks._compare_with_backup(col, plan, found)

    @pytest.mark.parametrize(
        ("present", "in_both", "restored", "are_others"),
        [
            (3, 0, 12, True),
            (12, 0, 3, True),
            # They are too few to tell something.
            (2, 0, 12, False),
            (12, 0, 2, False),
            # The smaller one may be a part of the other one.
            (30, 1, 11, True),
            (30, 1, 10, False),
            (11, 1, 30, True),
            (10, 1, 30, False),
        ],
    )
    def test_whether_a_tab_has_other_questions_now(
        self, present, in_both, restored, are_others
    ):
        """The rows may have other IDs, and there may be a note of each row for two."""
        students = ("Ana", "Bia")
        then = {(f"{name}_{n}", f"q{n}") for name in students for n in range(restored)}
        questions = [f"{'q' if n < in_both else 'new '}{n}" for n in range(present)]
        now = {
            (f"{name}_{n + 1}", text): {f"guid of {name} {n}"}
            for name in students
            for n, text in enumerate(questions)
        }

        assert backup_decks._has_other_notes(now, then, {"guid"}) == are_others

    @pytest.mark.parametrize(("in_both", "are_others"), [(1, True), (2, False)])
    def test_whether_a_tab_has_other_notes_now(self, in_both, are_others):
        """All questions are others. But if a backup is from another computer, the user may
        have replaced those of the same notes there."""
        then = {(f"Ana_{n}", f"q{n}") for n in range(11)}
        now = {(f"Ana_{n}", f"new {n}"): {f"guid {n}", f"copy {n}"} for n in range(11)}
        guids = {"guid of another note", *(f"guid {n}" for n in range(in_both))}

        assert backup_decks._has_other_notes(now, then, guids) == are_others

    @pytest.mark.parametrize(
        ("before", "after", "are_others"),
        [
            ("Where is {}?", "<b>Where is {}?</b>", False),
            ("Where is {}?", '<div class="big">where&nbsp;is<br>{}</div>', False),
            ("<i>Where</i> is {}", "Where is {}.", False),
            ("Where is {}?", "Where was {}?", True),
            # Only the picture tells what the question is.
            ('What is it? <img src="a{}">', 'What is it? <img src="b{}">', True),
            (
                'What is it? <img src="a{}">',
                '<b>What is it?</b> <img src="a{}">',
                False,
            ),
        ],
    )
    def test_questions_with_another_format(self, before, after, are_others):
        """The rows are the same ones, but almost none has exactly the same question."""
        then = {(f"Ana_{n}", comparable(before.format(n))) for n in range(20)}
        now = {(f"Ana_{n}", comparable(after.format(n))): {"guid"} for n in range(20)}
        renumbered = {(f"Bia_{n}", text): {"guid"} for n, (_, text) in enumerate(now)}

        assert backup_decks._has_other_notes(now, then, set()) == are_others
        assert backup_decks._has_other_notes(renumbered, then, set())

    def test_questions_without_words(self):
        """There are decks about symbols."""
        first, second = (
            {(f"Ana_{n}", symbol): {"guid"} for n, symbol in enumerate(symbols)}
            for symbols in ("+-*/", "<=>%")
        )

        assert backup_decks._has_other_notes(second, {*first}, set())
        assert not backup_decks._has_other_notes(first, {*first}, set())

    def test_which_questions_are_compared(self):
        """If the local deck is the same, a restore takes its notes back in any case."""
        entries = {"S1#": {"local_deck_id": 1}, "S2#": {"local_deck_id": 2}}
        stored = cm.complete_meta({"decks": {}, "disconnected_decks": entries})
        cards = [
            made_card("S1#", "a", note_id=1),
            made_card("S1#", "a", note_id=2),
            made_card("S1#", "kept", tags=[KEPT_TAG]),
            made_card("S1#", "elsewhere", is_at_home=False),
            made_card("S1#", "perhaps", is_certain=False),
            made_card("S2#", "b"),
            made_card(None, "c"),
        ]

        found = backup_decks._rows_in_other_decks(
            {"S1#": [5], "S2#": [6, 2]}, dict(enumerate(cards)), stored
        )

        assert found == {"S1#": {cards[0].row: {"guid 1", "guid 2"}}}

    def test_what_tells_the_cards_of_a_note_apart(self, col, deck):
        """It must not depend on the order that the user has given the card types."""
        deck.sync(ROW, ("2", "{{c1::a}} {{c3::b}}", "A2!", "true", "Ana"))
        note_type, mine = deck.notes()["Ana_1"].note_type(), col.models.new_template(
            "Mine"
        )
        mine["qfmt"] = "{{ANSWER}}"
        col.models.add_template(note_type, mine)
        col.models.reposition_template(note_type, mine, 0)
        col.models.update_dict(note_type)

        cards = backup_decks._cards_by_id(col, ("ana_",)).values()

        numbers = {(card.origin.key, card.origin.number) for card in cards}
        assert numbers == {("Ana_1", "Mine"), ("Ana_1", 0), ("Ana_2", 0), ("Ana_2", 2)}

    @pytest.mark.parametrize("is_marked", [True, False])
    def test_a_note_type_that_anki_added_again(self, col, is_marked):
        """It has another id now. The mark of the one in the backup is still a proof."""
        card = made_card("S1#", question="corrected", note_id=1)
        plan = types.SimpleNamespace(
            known={1: card},
            later_notes={card.guid: 1},
            rows={},
            separate=set(),
            stored=cm.complete_meta({}),
        )
        twin = Twin(note_id=9, note_type_ids={5, 6}, deck_id=0, row=("Ana_1", "old"))
        imported = Imported({9}, {card.note_id: twin}, set(), set())
        mark = types.SimpleNamespace(is_of=lambda tab: tab == "S1#")
        marks = {"5": mark} if is_marked else {}

        same = backup_decks._same_in_backup(col, plan, {}, imported, marks)

        assert same == ({1} if is_marked else set())

    def test_the_first_note_of_a_row(self, deck):
        """That is the oldest one, in whatever order the cards come."""
        tab, settings = f"{deck.key}#", cm.get_meta()
        first = made_card(tab, note_id=1000, tags=["exam"])
        cards = {3: made_card(tab, note_id=1002), 2: first}

        new = backup_decks._new_cards(settings, settings, {tab}, cards, {2, 3}, 0.5)

        assert new == {2, 3}

    def test_students_only_one_of_both_knows(self):
        """Their notes are also those of the add-on."""
        note_types = {"7": "Sheets2Anki - Biology - Caio - Basic"}
        remembered = {"S1#": {"remote_deck_name": "Biology", "note_types": note_types}}
        present = cm.complete_meta({"students": {"available_students": ["Ana"]}})
        stored = cm.complete_meta(
            {
                "disconnected_decks": remembered,
                "students": {"sync_history": {"Bia": {}}},
            }
        )

        for settings in ((present, stored), (stored, present)):
            assert {"ana_", "bia_", "caio_"} <= {*backup_decks._prefixes(*settings)}

    def test_notes_of_spreadsheets_the_backup_does_not_know(self):
        # Note 1 has a card in the deck of another one, and nobody knows whose note 3 is. Of
        # note 4, only one spreadsheet is known that it is not from. Note 5 may be from
        # another one than it seems.
        cards = [made_card(tab, note_id=i) for tab, i in (("S1#", 1), ("S2#", 1))]
        cards += [made_card("S2#", note_id=2), made_card(None, note_id=3)]
        cards += [made_card(None, note_id=4, is_foreign=True)]
        cards += [made_card("S2#", note_id=5, is_certain=False)]
        # Nobody knows for certain that note 6 is not from the first one.
        cards += [made_card("S1#", note_id=6, is_certain=False)]
        cards += [made_card("S2#", note_id=6)]
        # Only its mark tells whose note 7 is, so the backup may have the same one.
        cards += [made_card("?#", note_id=7)]

        found = backup_decks._notes_of_other_tabs(
            dict(enumerate(cards)), {"S1#"}, {"S1#", "S2#"}
        )

        assert found == {"guid 2": 2, "guid 4": 4}


FIRST, SECOND = made_card("S1#"), made_card("S2#")
PERHAPS_FIRST = made_card("S1#", is_certain=False)
PERHAPS_SECOND = made_card("S2#", is_certain=False)
UNKNOWN, FOREIGN = made_card(None), made_card(None, is_foreign=True)


@pytest.mark.parametrize(
    ("before", "after", "is_same"),
    [
        (FIRST, FIRST, True),
        (FIRST, SECOND, False),
        # Only what was certain may be lost.
        (FIRST, PERHAPS_SECOND, False),
        (PERHAPS_FIRST, SECOND, True),
        (UNKNOWN, SECOND, True),
        # The backup does not know the spreadsheet that the present one is from.
        (FIRST, UNKNOWN, False),
        (FIRST, FOREIGN, False),
        (FOREIGN, SECOND, True),
        (FOREIGN, UNKNOWN, True),
        (FOREIGN, SECOND._replace(question="other"), False),
        (FOREIGN, FOREIGN._replace(question="other"), True),
    ],
)
def test_a_card_and_the_one_with_its_id(before, after, is_same):
    assert backup_decks._is_same(before, after, {before.guid}) == is_same


def test_a_note_that_is_also_in_the_backup():
    """Only the notes of spreadsheets that it does not know can be others."""
    assert backup_decks._is_same(FIRST, UNKNOWN, {"another"})
    assert backup_decks._is_same(FIRST, FOREIGN, {"another"})
    assert backup_decks._is_same(FOREIGN, SECOND._replace(question="other"), set())


def test_cards_that_have_the_id_of_another_one():
    """What was left alone cannot be another one, but Anki may have changed its content."""
    known = dict.fromkeys(range(1, 5), FIRST)
    others = {1: FIRST, 2: SECOND, 3: SECOND, 4: SECOND._replace(question="other")}
    plan = types.SimpleNamespace(known={**known, 5: FIRST}, later_notes={})
    kept = backup_decks._Kept(cards={3, 4})

    assert backup_decks._changed_cards(plan, others, kept) == {2, 4}


@pytest.mark.parametrize(
    ("rows", "known", "are_from_it"),
    [
        ("1", "", False),
        ("1", "12", True),
        # If there are only a few, all have to be known, ...
        ("12", "1", False),
        ("12", "123", True),
        # ... and else half of them.
        ("123", "1", False),
        ("123", "12", True),
        ("1234", "12", True),
        ("12345", "12", False),
    ],
)
def test_whether_restored_cards_are_from_a_spreadsheet(rows, known, are_from_it):
    present = {made_card("S1#", question=number).row for number in known}
    present_rows = {"S1#": present, "S2#": {FIRST.row}}
    plan = types.SimpleNamespace(rows=present_rows, separate=set())
    found = {made_card(None, question=number).row for number in rows}

    assert backup_decks._are_from(plan, "S1#", found) == are_from_it
    assert not backup_decks._are_from(plan, "S3#", found)
    # If the backup has other notes of the tab, those that both have prove nothing.
    plan.separate.add("S1#")
    assert not backup_decks._are_from(plan, "S1#", found)


@pytest.mark.parametrize(
    ("made_for", "tab", "followed", "is_left"),
    [
        ("S1#", "S1#", None, False),
        ("S1#0", "S1#0", None, False),
        # The spreadsheet has another tab, whose notes may be the ones in the backup.
        ("S1#7", "S1#", None, True),
        ("S1#", "S1#0", None, True),
        ("S2#", "S1#", None, True),
        # Another computer names the tab that the link here leads to.
        ("S1#7", "S1#", "7", False),
    ],
)
def test_marks_that_are_about_other_notes(col, made_for, tab, followed, is_left):
    """In the backup, the tab has other notes, so they do not tell which notes are its own."""
    note_type = create_model(col, "Sheets2Anki - Biology - Ana - Basic", naming.BASIC)
    put_mark(col, note_type["id"], made_for, "Ana", naming.BASIC)
    [mark] = read_marks(Marks(col).to_save()).values()
    info = {"sheet_gid": tab.partition("#")[2] or None, "followed_gid": followed}
    present = {"decks": {"S1": info}, "disconnected_decks": {}}
    cards = {1: made_card(tab), 2: made_card("S9#")._replace(note_type_id=5)}
    plan = types.SimpleNamespace(present=present, known=cards)

    left = backup_decks._without_marks_of({"0": mark, "5": mark}, plan, tab)

    # Its present notes have the first note type, so this one tells nothing in any case.
    assert left == ({"5": mark} if is_left else {})


def test_what_has_to_be_kept():
    kept = backup_decks._Kept(cards={1}, notes={2}, tabs={"S1#"})
    assert not kept.learn(backup_decks._Kept({1}, {2}, {"S1#"}))

    for more in ({"cards": {3}}, {"notes": {4}}, {"tabs": {"S2#"}}):
        assert kept.learn(backup_decks._Kept(**more))
        assert not kept.learn(backup_decks._Kept(**more))

    assert kept == backup_decks._Kept({1, 3}, {2, 4}, {"S1#", "S2#"})
    kept.learn(backup_decks._Kept(separate={"S1#"}))
    assert kept.separate == {"S1#"}


def test_the_spreadsheet_of_a_card(col, deck, connect):
    """
    The user may have moved it into the deck of another one. And version 3.0.3 used the same
    note types for all spreadsheets with one title, and forgot some of both.
    """
    note_types = deck.info["note_types"]
    second, third = connect("S2", "Physics"), connect("S3", "Chemistry")
    before = col.decks.id("Before")
    cm.update_deck_info(deck.key, other_deck_ids=[before])
    [card] = deck.notes()["Ana_1"].cards()
    nobody = (None, False, False)

    def tabs():
        """The tab, whether that is certain, and whether the card is at home."""
        found = []
        for deck_id in (deck.deck_id, before, second.deck_id, third.deck_id, 1):
            col.set_deck([card.id], deck_id)
            made = backup_decks._cards_by_id(col, ("ana_",))[card.id]
            assert made.content == ("Ana_1", "Q?", 0)
            assert made.certain_tab == (made.origin.tab if made.is_certain else None)
            found.append((made.origin.tab, made.is_certain, made.is_at_home))
        return found

    first = f"{deck.key}#"
    here = (first, True, True)
    assert tabs() == [here, here, *3 * [(first, True, False)]]
    # No synchronization has examined the notes yet, or only those with another note type.
    other = {"99": naming.note_type_name("Biology", "Ana", "Cloze")}
    for more, unclear in (({}, {}), (other, {"99": []})):
        cm.update_deck_info(
            deck.key, note_types={**note_types, **more}, unclear_notes=unclear
        )
        assert tabs() == [here, (first, False, True), *3 * [(first, False, False)]]
    cm.register_note_types(second.url, note_types)
    assert tabs() == [here, nobody, ("S2#", True, True), nobody, nobody]
    for url in (deck.url, second.url):
        cm.update_deck_info(cm.get_deck_id(url), note_types={}, unclear_notes={})
    rest = [("S2#", True, False), ("S3#", True, False), nobody]
    assert tabs() == [(first, True, False), nobody, *rest]
    # A synchronization has registered the note types of the notes it knows.
    cm.update_deck_info(deck.key, note_types=other, unclear_notes={"99": []})
    assert tabs() == [(first, False, False), nobody, *rest]
    # That it knows notes that a restored backup brought back proves nothing.
    foreign = {cm.ANY_NOTE_TYPE: [1]}
    cm.update_deck_info(deck.key, note_types={}, unclear_notes=foreign)
    assert tabs() == [(first, True, False), nobody, *rest]
    assert backup_decks._cards_by_id(col, ("bia_",)) == {}


def test_a_note_that_is_not_from_a_spreadsheet(col, deck, connect):
    """Nothing else is known of it, unless it is in the deck of the one it is from."""
    second = connect("S2", "Physics")
    note = deck.notes()["Ana_1"]
    cm.update_deck_info(second.key, unclear_notes={cm.ANY_NOTE_TYPE: [note.id]})
    cm.register_note_types(second.url, deck.info["note_types"])

    def found():
        [card_id] = note.card_ids()
        card = backup_decks._cards_by_id(col, ("ana_",))[card_id]
        return card.origin.tab, card.is_foreign

    assert found() == (f"{deck.key}#", False)
    col.set_deck(note.card_ids(), second.deck_id)
    assert found() == (None, True)


class TestNamesInOldBackups:
    """
    Version 3.0.3 saved the name it had asked Anki for. If that one was taken, or the user
    changed it before the next synchronization, the deck had another one.
    """

    @staticmethod
    def with_name(connected, name):
        meta = cm.get_meta()
        meta["decks"][connected.key]["local_deck_name"] = name
        return meta

    @staticmethod
    def lose_everything(col):
        """As on another computer."""
        col.decks.remove([deck["id"] for deck in col.decks.all()])
        anki_ops.remove_unused_note_types(col, anki_ops.add_on_note_type_ids(col))
        cm.save_meta({"decks": {}})

    @pytest.mark.parametrize("on_another_computer", [False, True])
    def test_a_deck_the_user_renamed(self, col, deck, tmp_path, on_another_computer):
        # Regression: the spreadsheet got an empty deck with the old name.
        old_name = deck_name(col, deck)
        col.decks.rename(deck.deck_id, "Sheets2Anki::Bio 2025")
        old_backup(col, tmp_path / "old.zip", self.with_name(deck, old_name))
        before = state(col)
        if on_another_computer:
            self.lose_everything(col)

        bs.restore_backup(tmp_path / "old.zip")

        assert deck.info["local_deck_name"] == "Sheets2Anki::Bio 2025"
        assert deck_name(col, deck) == "Sheets2Anki::Bio 2025"
        assert state(col) == before
        assert deck.sync(ROW, ROW_2).unchanged == 2

    @pytest.mark.parametrize("on_another_computer", [False, True])
    def test_a_name_that_was_taken(
        self, col, deck, connect, remote_deck, tmp_path, on_another_computer
    ):
        """Another spreadsheet with the same title had the deck before."""
        # Regression: the new one got that deck. The next synchronization deleted its notes.
        deck.forget()
        row = ("7", "new", "n", "true", "Ana")
        new = connect("NEW", "Biology", content=remote_deck(row))
        new.sync(row)
        col.decks.rename(new.deck_id, "Sheets2Anki::Biology+")
        meta = self.with_name(new, "Sheets2Anki::Biology")
        old_backup(col, tmp_path / "old.zip", meta)
        before = state(col)
        if on_another_computer:
            self.lose_everything(col)

        bs.restore_backup(tmp_path / "old.zip")

        assert deck_name(col, new) == "Sheets2Anki::Biology+"
        assert rows_in(col, new) == ["Ana_7"]
        assert state(col) == before

    def test_a_deck_that_was_left_out(self, col, deck, add_basic, tmp_path):
        """They only had decks below the root deck. The others are found by their names."""
        add_basic("Sheets2Anki::Mine")
        deck_id = deck.deck_id
        col.decks.rename(deck_id, "Medicine::Bio")
        meta = self.with_name(deck, "Medicine::Bio")
        meta["decks"][deck.key]["local_deck_id"] = 999  # in another collection
        old_backup(col, tmp_path / "old.zip", meta)
        cm.save_meta({"decks": {}})

        bs.restore_settings(tmp_path / "old.zip")

        assert decks.local_deck_ids(col) == {deck.key: deck_id}

    @pytest.mark.parametrize("damage", ["no archive", "no collection", "no decks"])
    def test_names_that_cannot_be_read(self, col, deck, tmp_path, damage):
        """That is no reason to refuse the settings."""
        path = tmp_path / "old.zip"
        old_backup(col, path)
        if damage == "no archive":
            edit_zip(path, **{bs.DECK_FILE: b"PK damaged"})
        elif damage == "no collection":
            package = path.with_suffix(".apkg")
            edit_zip(package, **{"collection.anki21": None})
            edit_zip(path, **{bs.DECK_FILE: package.read_bytes()})
        else:
            edit_decks(path, lambda db: db.execute("update col set decks = '{'"))
        cm.set_timer_position("hidden")

        bs.restore_settings(path)

        assert cm.get_timer_position() == "between_sections"
        assert deck.info["local_deck_name"] == "Sheets2Anki::Biology"
        assert deck.sync(ROW, ROW_2).unchanged == 2


class TestNamesThatAreTaken:
    """Other decks have the names of those in the backup now."""

    @staticmethod
    def use_own_options(col, name, new_limit=7):
        """Gives a deck an options group, a description and a limit of its own."""
        group = col.decks.add_config(f"Options of {name}")
        deck = col.decks.by_name(name)
        text = f"{name}: {new_limit}"
        own = {"conf": group["id"], "desc": text, "newLimit": new_limit}
        col.decks.update_dict({**deck, **own})
        return deck["id"]

    @staticmethod
    def options(col, deck_id):
        """Everything of a deck that a restore must not change."""
        deck = col.decks.get(deck_id)
        return {k: v for k, v in deck.items() if k not in ("mod", "usn")}

    @pytest.mark.parametrize("is_renamed", [False, True])
    def test_a_deck_of_the_user(
        self, col, deck, add_basic, study, tmp_path, is_renamed
    ):
        # Regression: the cards of both were in one deck, with the options of the backup.
        # "Delete local data" would have deleted those of the user.
        col.decks.rename(deck.deck_id, "Medicine")
        bs.create_backup(tmp_path / "b.zip", with_deck=True)
        before = state(col)
        if is_renamed:
            col.decks.rename(deck.deck_id, "Medicine 2025")
        else:
            anki_ops.remove_decks(col, decks.own_area(col, deck.key))
        card = study(add_basic("Medicine"), interval=44)
        own_id = self.use_own_options(col, "Medicine")
        options = self.options(col, own_id)

        restored = bs.restore_backup(tmp_path / "b.zip")

        assert restored.kept_cards == 0
        assert self.options(col, own_id) == options
        assert (col.get_card(card.id).did, col.get_card(card.id).ivl) == (own_id, 44)
        assert deck_name(col, deck) == "Medicine_2"
        assert rows_in(col, deck) == ["Ana_1", "Ana_2"]
        now = [row for row in state(col) if row[5] != card.id]
        assert [row[:-1] for row in now] == [row[:-1] for row in before]

    @pytest.fixture
    def inner(self, col, deck, connect, tmp_path):
        """In the backup, there is one deck below the other."""
        inner = connect("SHEET2", "Physics")
        inner.sync(ROW)
        col.decks.rename(deck.deck_id, "Uni::Medicine")
        col.decks.rename(inner.deck_id, "Uni::Medicine::Physics")
        bs.create_backup(tmp_path / "b.zip", with_deck=True)
        col.decks.rename(inner.deck_id, "Physics now")
        col.decks.rename(deck.deck_id, "Medicine now")
        return inner

    def test_decks_below_each_other(self, col, deck, inner, add_basic, tmp_path):
        """Cards of the user stay in the decks they are in, whoever these belong to."""
        in_ours = {name: add_basic(name) for name in ("Medicine now", "Physics now")}
        in_own = {n: add_basic(n) for n in ("Uni::Medicine", "Uni::Medicine::Physics")}
        ids = {name: note.cards()[0].did for name, note in in_own.items()}
        col.decks.id("Uni::Medicine_2")

        bs.restore_backup(tmp_path / "b.zip")

        assert {name: col.decks.name(deck_id) for name, deck_id in ids.items()} == {
            name: name for name in ids
        }
        assert [note.cards()[0].did for note in in_own.values()] == [*ids.values()]
        assert deck_name(col, deck) == "Uni::Medicine_3"
        assert deck_name(col, inner) == "Uni::Medicine_3::Physics"
        assert rows_in(col, deck) == ["Ana_1", "Ana_2", "mine"]
        assert rows_in(col, inner) == ["Ana_1", "mine"]
        # Regression: the renamed decks stayed, with nothing but these cards.
        homes = [note.cards()[0].did for note in in_ours.values()]
        assert homes == [deck.deck_id, inner.deck_id]
        assert not col.decks.id_for_name("Medicine now")

    def test_a_spreadsheet_that_was_connected_since(
        self, col, deck, inner, connect, study, tmp_path
    ):
        """Its subdeck has the name of another one in the backup."""
        since = connect("SHEET3", "Chemistry")
        since.sync(ROW, ROW_2)
        col.decks.rename(since.deck_id, "Uni::Medicine")
        card = study(since.notes()["Ana_1"], interval=88)
        col.set_deck([card.id], col.decks.id("Uni::Medicine::Physics"))

        bs.restore_backup(tmp_path / "b.zip")

        # Regression: this card was in the deck of the other spreadsheet.
        assert deck_name(col, since) == "Uni::Medicine_2"
        assert col.decks.name(col.get_card(card.id).did) == "Uni::Medicine_2::Physics"
        assert rows_in(col, since) == rows_in(col, deck) == ["Ana_1", "Ana_2"]
        assert deck_name(col, inner) == "Uni::Medicine::Physics"
        assert rows_in(col, inner) == ["Ana_1"]
        assert inner.sync(ROW).unchanged == 1

    @pytest.mark.parametrize("name", ["Sheets2Anki::Biology", "Sheets2Anki::biology"])
    def test_a_deck_the_spreadsheet_had_before(
        self, col, deck, connect, remote_deck, add_basic, tmp_path, name
    ):
        """It has another one now. The user has cards in both."""
        bs.create_backup(tmp_path / "b.zip", with_deck=True)
        before = deck.deck_id
        col.decks.rename(before, name)
        other_row = ("1", "something else", "x", "true", "Ana")
        cm.disconnect_deck(deck.url)
        connect("OTHER", content=remote_deck(other_row)).sync(other_row)
        now = col.decks.id("Medicine")
        meta = cm.get_meta()
        [info] = meta["disconnected_decks"].values()
        cm.set_local_deck(info, now, "Medicine")
        cm.save_meta(meta)
        cards = [add_basic(col.decks.name(i)).cards()[0] for i in (before, now)]

        bs.restore_backup(tmp_path / "b.zip")

        assert deck.deck_id == before
        assert deck_name(col, deck) == "Sheets2Anki::Biology"
        assert [col.get_card(card.id).did for card in cards] == [before, now]
        assert col.decks.name(now) == "Medicine"
        assert rows_in(col, deck) == ["Ana_1", "Ana_2", "mine"]

    @pytest.mark.parametrize("is_outer_first", [False, True])
    def test_the_outer_deck_gets_its_name_first(
        self, col, deck, connect, tmp_path, is_outer_first
    ):
        """Else Anki would create another one with its name."""
        others = [connect("SHEET2", "Physics"), deck]
        outer, inner = others[::-1] if is_outer_first else others
        names = {"Uni": outer, "Uni::Medicine": inner}
        for name, each in names.items():
            col.decks.rename(each.deck_id, name)
        bs.create_backup(tmp_path / "b.zip", with_deck=True)
        for each in names.values():
            col.decks.rename(each.deck_id, f"Now {each.key}")
        ids = {name: each.deck_id for name, each in names.items()}

        bs.restore_backup(tmp_path / "b.zip")

        assert {deck_name(col, each): each.deck_id for each in names.values()} == ids
        assert not [d["name"] for d in col.decks.all() if "Now" in d["name"]]

    @pytest.mark.parametrize(
        ("name", "in_backup"),
        [
            ("Uni", "Uni::Bio"),
            ("Uni::BIO", "Uni::Bio"),
            ("Uni", "Uni::Medicine::Bio"),
        ],
    )
    def test_a_filtered_deck(self, col, deck, tmp_path, name, in_backup):
        """It cannot have subdecks, and nothing can be imported into it."""
        col.decks.rename(deck.deck_id, in_backup)
        bs.create_backup(tmp_path / "b.zip", with_deck=True)
        before = state(col)
        col.decks.rename(deck.deck_id, "Bio")
        col.decks.remove([col.decks.id_for_name("Uni")])
        filtered = col.decks.new_filtered(name)

        bs.restore_backup(tmp_path / "b.zip")

        assert deck_name(col, deck) == in_backup
        assert state(col) == before
        assert col.decks.is_filtered(filtered)
        assert col.decks.name(filtered) == f"{name}_2"

    def test_decks_below_the_root_deck(self, col, deck, connect, tmp_path):
        """
        The root deck is a part of the backup. The other one belongs to a spreadsheet that
        was connected since, although it is in the backup, too.
        """
        names = ("Sheets2Anki", "Sheets2Anki::Uni")
        col.decks.rename(deck.deck_id, "Sheets2Anki::Uni::Bio")
        ids = [self.use_own_options(col, name, 5) for name in names]
        then = [self.options(col, deck_id) for deck_id in ids]
        bs.create_backup(tmp_path / "b.zip", with_deck=True)
        since = connect("SHEET2", "Physics")
        cm.link_local_deck(since.key, ids[1], names[1])
        since.sync(ROW)
        for name in names:
            self.use_own_options(col, name)
        now = [self.options(col, deck_id) for deck_id in ids]
        assert then != now

        bs.restore_backup(tmp_path / "b.zip")

        assert [self.options(col, deck_id) for deck_id in ids] == [then[0], now[1]]

    @pytest.mark.parametrize("on_another_computer", [False, True])
    def test_decks_above_that_of_a_spreadsheet(
        self, col, deck, tmp_path, on_another_computer
    ):
        """They are the user's own, and the restored deck goes below them again."""
        # Regression: Anki took over their options and texts from the backup.
        names = ("Uni", "Uni::Medicine")
        col.decks.rename(deck.deck_id, "Uni::Medicine::Bio")
        for name in names:
            self.use_own_options(col, name, 5)
        bs.create_backup(tmp_path / "b.zip", with_deck=True)
        if on_another_computer:
            TestNamesInOldBackups.lose_everything(col)
            col.decks.id("Uni::Medicine")
        ids = [self.use_own_options(col, name) for name in names]
        before = [self.options(col, deck_id) for deck_id in ids]

        bs.restore_backup(tmp_path / "b.zip")

        assert [self.options(col, deck_id) for deck_id in ids] == before
        assert deck_name(col, deck) == "Uni::Medicine::Bio"


class TestTheSameDeck:
    """
    The local deck of a spreadsheet keeps its id, by which the settings of other computers
    know it. Everything else of it is as in the backup.
    """

    BIOLOGY = "Sheets2Anki::Biology"

    @staticmethod
    def options(col, deck):
        return TestNamesThatAreTaken.options(col, deck.deck_id)

    @staticmethod
    def set_limit(col, name, limit):
        """Gives a deck options and texts of its own, or without a limit those of a new one."""
        if limit:
            TestNamesThatAreTaken.use_own_options(col, name, limit)
        else:
            new = {"conf": 1, "desc": "", "newLimit": None}
            col.decks.update_dict({**col.decks.by_name(name), **new})

    @pytest.mark.parametrize("name", [BIOLOGY, "Sheets2Anki::Mine::Bio", "Medicine"])
    @pytest.mark.parametrize("then, now", [(None, 7), (5, None), (5, 7)])
    def test_its_options(self, col, deck, tmp_path, then, now, name):
        self.set_limit(col, self.BIOLOGY, then)
        before = self.options(col, deck)
        bs.create_backup(tmp_path / "b.zip", with_deck=True)
        self.set_limit(col, self.BIOLOGY, now)
        assert self.options(col, deck) != before
        col.decks.rename(deck.deck_id, name)

        bs.restore_backup(tmp_path / "b.zip")

        # Regression: it was another deck with the same name.
        assert self.options(col, deck) == before
        assert not col.decks.id_for_name("Sheets2Anki::Mine")

    def test_one_that_was_empty(self, col, deck, connect, tmp_path):
        """It is not in the package, so nothing tells what its options were."""
        empty = connect("SHEET2", "Physics")
        bs.create_backup(tmp_path / "b.zip", with_deck=True)
        empty.sync(ROW)
        self.set_limit(col, "Sheets2Anki::Physics", 7)
        before = self.options(col, empty)

        bs.restore_backup(tmp_path / "b.zip")

        assert self.options(col, empty) == before
        assert rows_in(col, empty) == []

    @pytest.mark.parametrize("is_hidden", [False, True])
    def test_whether_its_subdecks_are_hidden(self, col, deck, tmp_path, is_hidden):
        """That is as it was before the restore."""
        look = {"collapsed": is_hidden, "browserCollapsed": is_hidden}
        there = dict.fromkeys(look, not is_hidden)
        col.decks.update_dict({**col.decks.get(deck.deck_id), **there})
        bs.create_backup(tmp_path / "b.zip", with_deck=True)
        col.decks.update_dict({**col.decks.get(deck.deck_id), **look})

        bs.restore_backup(tmp_path / "b.zip")

        assert col.decks.get(deck.deck_id).items() >= look.items()

    def test_the_one_in_use(self, col, deck, tmp_path):
        """The spreadsheet had another one in between, which is left without cards."""
        bs.create_backup(tmp_path / "b.zip", with_deck=True)
        before, now = deck.deck_id, col.decks.id("Mine")
        cm.link_local_deck(deck.key, now, "Mine")
        assert cm.local_deck_candidates(deck.info) == [now, before]

        bs.restore_backup(tmp_path / "b.zip")

        assert (deck.deck_id, deck_name(col, deck)) == (now, self.BIOLOGY)
        assert not anki_ops.get_deck(col, before)


class TestCopyOfASpreadsheet:
    """
    Version 3.0.3 remembered nothing of a disconnected spreadsheet. When a copy of it was
    connected, it got the deck, with all notes.
    """

    @pytest.fixture(params=["this version", "version 3.0.3"])
    def path(self, request, col, deck, tmp_path):
        """The backup from before that."""
        path = tmp_path / "b.zip"
        if request.param == "this version":
            bs.create_backup(path, with_deck=True)
        else:
            deck.as_in_303()
            old_backup(col, path)
        return path

    @pytest.fixture(params=["Sheets2Anki::Biology", "Mine::Biology"])
    def copy(self, request, col, deck, path, connect, remote_deck, study):
        """It has one row more."""
        deck.forget()
        copy = connect("COPY", content=remote_deck(ROW, ROW_2, ROW_3))
        assert copy.sync(ROW, ROW_2, ROW_3).unchanged == 2
        for note in copy.notes().values():
            study(note, interval=99)
        col.decks.rename(copy.deck_id, request.param)
        return copy

    def test_restoring_the_settings(self, col, deck, copy, remote_deck, path):
        # Regression: both had this deck. The next synchronization of the older one deleted
        # the note of row 3.
        before, deck_id = state(col), copy.deck_id

        bs.restore_settings(path)

        assert decks.local_deck_ids(col) == {copy.key: deck_id}
        assert deck.info["note_types"] == {}  # Those in the backup belong to the copy.
        assert state(col) == before
        decks.ensure_local_deck(col, deck.key, remote_deck(ROW, ROW_2))
        assert deck.deck_id != deck_id
        assert deck.sync(ROW, ROW_2).created == 2
        assert copy.sync(ROW, ROW_2, ROW_3).unchanged == 3
        assert state(col)[:3] == before

    @pytest.mark.parametrize("since_then", ["", "older", "another note type"])
    def test_a_full_restore(self, col, deck, copy, path, since_then):
        """The copy is not in the backup, so it keeps its notes. The other one gets its own."""
        rows = [ROW, ROW_2, ROW_3]
        if since_then == "older":  # than those in the backup, which Anki prefers then
            col.db.execute("update notes set mod = 1000")
        elif since_then:
            rows[1] = ("2", "{{c1::Q2}}?", "A2!", "true", "Ana")
            assert copy.sync(*rows).updated == 1
        before, name = state(col), deck_name(col, copy)
        has_its_name = name == "Sheets2Anki::Biology"

        restored = bs.restore_backup(path)

        assert restored.kept_cards == (3 if has_its_name else 0)
        assert deck_name(col, deck) == "Sheets2Anki::Biology"
        assert deck_name(col, copy) == (f"{name}_2" if has_its_name else name)
        assert deck.sync(ROW, ROW_2).unchanged == 2
        assert copy.sync(*rows).unchanged == 3
        assert rows_in(col, deck) == ["Ana_1", "Ana_2"]
        assert rows_in(col, copy) == ["Ana_1", "Ana_2", "Ana_3"]
        assert [note["QUESTION"] for note in deck.notes().values()] == ["Q?", "Q2?"]
        assert deck.notes()["Ana_1"].cards()[0].ivl == 30
        # They are the same cards, but the notes have another guid.
        now = {row[5]: row for row in state(col)}
        assert [now[row[5]][2:-1] for row in before] == [row[2:-1] for row in before]


class TestOnlyTheMarksTell:
    """
    The settings do not know a spreadsheet: it was connected on another computer, or they
    were lost. But the marks of its note types tell that its notes are not those of any one
    that they know.
    """

    @pytest.fixture
    def copy(self, connect, study):
        """
        Synchronizes a copy of the first spreadsheet, and studies its notes, which are
        returned. The settings know nothing of that.
        """

        def synchronize(*rows, interval=99):
            copy = connect("COPY", "Biology 2026")
            copy.sync(*rows)
            notes = copy.notes()
            for note in notes.values():
                study(note, interval=interval)
            cm.forget_deck(cm.disconnect_deck(copy.url))
            return notes

        return synchronize

    def test_it_was_connected_since(self, col, deck, copy, tmp_path):
        bs.create_backup(tmp_path / "b.zip", with_deck=True)
        copy(ROW, ROW_2)
        before = state(col)

        restored = bs.restore_backup(tmp_path / "b.zip")

        # Regression: its cards counted as copies of those in the backup. So they were
        # deleted, and nobody told the user.
        assert (restored.kept_cards, restored.deleted_cards) == (2, 0)
        assert state(col) == before
        assert deck.sync(ROW, ROW_2).unchanged == 2
        assert state(col) == before

    def test_the_backup_has_its_notes(self, col, deck, copy, tmp_path):
        moved = copy(ROW, ROW_2)["Ana_2"]
        bs.create_backup(tmp_path / "b.zip", with_deck=True)
        before = {row[0]: row for row in state(col)}
        new = copy(ROW, ROW_2, ROW_3, interval=5)["Ana_3"]
        col.set_deck(moved.card_ids(), col.decks.id("Mine"))
        since = {row[0]: row for row in state(col)}

        restored = bs.restore_backup(tmp_path / "b.zip")

        # A synchronization does not create the new card again, because the spreadsheet is
        # not connected here. And the moved one is not in a deck that is restored.
        assert (restored.kept_cards, restored.deleted_cards) == (1, 0)
        stayed = {note.id: since[note.id] for note in (new, moved)}
        assert {row[0]: row for row in state(col)} == {**before, **stayed}

    def test_a_note_of_another_one_is_in_its_deck(
        self, col, deck, copy, connect, remote_deck, tmp_path
    ):
        """The user moved it there. Only its mark tells whose it is, not its question."""
        [card] = copy(ROW, ROW_2)["Ana_1"].cards()
        moved = deck.notes()["Ana_1"]
        col.set_deck(moved.card_ids(), card.did)
        bs.create_backup(tmp_path / "b.zip", with_deck=True)
        before = state(col)
        again = connect("COPY", "Biology 2026", content=remote_deck(ROW, ROW_2))

        restored = bs.restore_backup(tmp_path / "b.zip")

        assert (restored.kept_cards, restored.deleted_cards) == (0, 0)
        assert state(col) == before
        assert str(moved.mid) not in again.info["note_types"]
        for connected in (deck, again):
            assert connected.sync(ROW, ROW_2).unchanged == 2

    def test_a_deck_somewhere_else(self, col, deck, copy, tmp_path):
        """A backup is only about the decks that the settings know, and the root deck."""
        note = copy(ROW)["Ana_1"]
        deck_id = col.decks.id_for_name("Sheets2Anki::Biology 2026")
        col.decks.rename(deck_id, "Uni::Biology 2026")
        bs.create_backup(tmp_path / "b.zip", with_deck=True)
        before = state(col)
        col.remove_notes([note.id])

        bs.restore_backup(tmp_path / "b.zip")

        assert state(col) == [row for row in before if row[0] != note.id]

    def test_another_one_has_a_deck_with_that_name_now(
        self, col, deck, connect, study, tmp_path
    ):
        """The settings only know this year's spreadsheet, not that of last year."""
        last_year = cm.disconnect_deck(deck.url)
        cm.forget_deck(last_year)
        bs.create_backup(tmp_path / "b.zip", with_deck=True)
        before = state(col)
        col.decks.remove([col.decks.id_for_name("Sheets2Anki::Biology")])
        copy = connect("COPY")
        assert deck_name(col, copy) == "Sheets2Anki::Biology"
        assert copy.sync(ROW, ROW_2).created == 2
        for note in copy.notes().values():
            study(note, interval=99)
        since = state(col)

        restored = bs.restore_backup(tmp_path / "b.zip")

        assert (restored.kept_cards, restored.deleted_cards) == (2, 0)
        assert deck_name(col, copy) == "Sheets2Anki::Biology_2"
        assert copy.sync(ROW, ROW_2).unchanged == 2
        assert state(col)[:2] == before
        assert [row[:-1] for row in state(col)[2:]] == [row[:-1] for row in since]
