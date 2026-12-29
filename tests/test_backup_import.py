"""
Restoring notes that still exist.

They do if one of their cards stays: the backup does not have it, or the user moved it to
another deck. Anki's importer leaves such notes alone (backup_import.py).
"""

import copy

import pytest
from anki.collection import Collection

from src import backup_decks
from src import backup_import
from src import backup_system as bs
from src import paths
from tests.backups import ROW
from tests.backups import ROW_2
from tests.test_full_restore import move_to_filtered_deck

pytestmark = pytest.mark.integration


class NoteType:
    """Changes a note type like the user can in Anki."""

    def __init__(self, col, note_type_id) -> None:
        self.models, self.id = col.models, note_type_id

    def _change(self, change, *args):
        note_type = self.models.get(self.id)
        change(note_type, *args)
        self.models.update_dict(note_type)

    def _part(self, parts, name):
        [part] = [p for p in self.models.get(self.id)[parts] if p["name"] == name]
        return part

    def add_field(self, name):
        self._change(self.models.add_field, self.models.new_field(name))

    def remove_field(self, name):
        self._change(self.models.remove_field, self._part("flds", name))

    def add_card_type(self, name, front="ANSWER"):
        added = self.models.new_template(name)
        added["qfmt"], added["afmt"] = f"{name}: {{{{{front}}}}}", "{{QUESTION}}"
        self._change(self.models.add_template, added)

    def remove_card_type(self, name):
        self._change(self.models.remove_template, self._part("tmpls", name))

    def rename_card_type(self, name, new_name):
        self._part("tmpls", name)["name"] = new_name
        self._change(lambda _: None)

    def move_card_type_to_the_front(self, name):
        change = self.models.reposition_template
        self._change(change, self._part("tmpls", name), 0)


@pytest.fixture
def deck(connect, students):
    students("Ana")
    connected = connect()
    connected.sync(ROW, ROW_2)
    return connected


@pytest.fixture
def note_type(col, deck):
    """The one of the notes from the spreadsheet."""
    return NoteType(col, deck.notes()["Ana_1"].mid)


@pytest.fixture
def path(tmp_path):
    return tmp_path / "b.zip"


def study_all(col, interval):
    """Gives each card another interval, beginning with this one."""
    for days, card_id in enumerate(sorted(col.find_cards("")), start=interval):
        change = "update cards set type = 2, queue = 2, reps = 9, ivl = ? where id = ?"
        col.db.execute(change, days, card_id)


def intervals(col, search=""):
    """Returns the intervals of cards, by the first field and the card type."""
    return {
        (card.note().fields[0], card.template()["name"]): card.ivl
        for card in map(col.get_card, col.find_cards(search))
    }


def names_of_note_types(col):
    return {note_type.name for note_type in col.models.all_names_and_ids()}


def write(col, note, **texts):
    for name, text in texts.items():
        note[name] = text
    col.update_note(note)


class TestCards:
    @pytest.mark.parametrize("added", ["Mine", "Other"])
    def test_a_card_type_was_removed_since(self, col, deck, note_type, path, added):
        """
        Regression: its cards came back without their review history. The notes stayed
        because of another card type, so Anki generated the missing cards again.
        """
        note_type.add_card_type("Mine")
        study_all(col, 10)
        then = intervals(col)
        bs.create_backup(path, with_deck=True)
        note_type.remove_card_type("Mine")
        note_type.add_card_type(added)
        study_all(col, 50)
        since = intervals(col, f"card:{added}")

        assert bs.restore_backup(path).kept_cards == len(since) == 2

        if added == "Mine":  # Anki gives the one in the backup another name.
            then = {
                (key, name.replace("Mine", "Mine+")): days
                for (key, name), days in then.items()
            }
        assert intervals(col) == then | since
        assert deck.sync(ROW, ROW_2).unchanged == 2

    def test_the_other_card_was_moved_away(self, col, deck, note_type, path):
        """Regression: this one also came back without its review history."""
        note_type.add_card_type("Mine")
        study_all(col, 10)
        then = intervals(col)
        home = {col.decks.name(card.did) for card in deck.notes()["Ana_1"].cards()}
        bs.create_backup(path, with_deck=True)
        note_type.remove_card_type("Mine")
        corrected = ("1", "Corrected?", "A!", "true", "Ana")
        deck.sync(corrected, ROW_2)
        note = deck.notes()["Ana_1"]
        col.set_deck(note.card_ids(), col.decks.id("Exam"))
        study_all(col, 50)
        moved = intervals(col, "deck:Exam")

        assert bs.restore_backup(path).kept_cards == 0

        assert intervals(col) == then | moved
        note.load()
        assert note["QUESTION"] == "Corrected?"
        moved_card, restored = note.cards()
        assert col.decks.name(moved_card.did) == "Exam"
        assert {col.decks.name(restored.did)} == home
        assert deck.sync(corrected, ROW_2).unchanged == 2

    def test_a_card_that_the_backup_does_not_have(self, col, deck, note_type, path):
        """The note had no text for this card type then."""
        note_type.add_field("Hint")
        note_type.add_card_type("Mine", front="Hint")
        first, second = (deck.notes()[key] for key in ("Ana_1", "Ana_2"))
        write(col, second, Hint="then")
        study_all(col, 10)
        assert len(intervals(col)) == 3
        bs.create_backup(path, with_deck=True)
        write(col, first, Hint="now")
        note_type.remove_card_type("Mine")
        col.set_deck(first.card_ids(), col.decks.id("Exam"))

        bs.restore_backup(path)

        assert intervals(col, "card:Mine") == {
            ("Ana_1", "Mine"): 0,
            ("Ana_2", "Mine"): 12,
        }

    def test_a_note_that_was_created_again(self, col, deck, note_type, path):
        """
        It was deleted since the backup, so the restored one never had a card of the card
        type that was added after that.
        """
        study_all(col, 10)
        then = intervals(col)
        bs.create_backup(path, with_deck=True)
        col.remove_notes([deck.notes()["Ana_1"].id])
        assert deck.sync(ROW, ROW_2).created == 1
        note_type.add_card_type("Mine")
        study_all(col, 50)
        kept = intervals(col)["Ana_2", "Mine"]

        restored = bs.restore_backup(path)

        assert (restored.kept_cards, restored.deleted_cards) == (1, 1)
        # Regression: the first one was missing, also after the next synchronization.
        added = {("Ana_1", "Mine"): 0, ("Ana_2", "Mine"): kept}
        assert intervals(col) == then | added
        assert deck.sync(ROW, ROW_2).unchanged == 2

    def test_only_one_card_of_another_note_stays(self, col, deck, note_type, path):
        """
        The row has another note since the backup, and the user moved one of its cards. The
        other one is replaced with that of the restored note.
        """
        note_type.add_card_type("Mine")
        study_all(col, 10)
        then = sorted(col.find_cards("ID:Ana_1"))
        bs.create_backup(path, with_deck=True)
        col.remove_notes([deck.notes()["Ana_1"].id])
        assert deck.sync(ROW, ROW_2).created == 1
        [moved] = col.find_cards("ID:Ana_1 card:Mine")
        col.set_deck([moved], col.decks.id("Exam"))

        bs.restore_backup(path)

        # Regression: this note got a new card for the one that was replaced.
        assert col.find_cards("deck:Exam") == [moved]
        assert sorted(col.find_cards("ID:Ana_1")) == [*then, moved]

    def test_a_card_type_is_back(self, col, deck, note_type, path):
        """Anki gives all notes a card of each card type, so the restore does, too."""
        note_type.add_card_type("Mine")
        bs.create_backup(path, with_deck=True)
        note_type.remove_card_type("Mine")
        copy = col.new_note(deck.notes()["Ana_1"].note_type())
        copy.fields = [*deck.notes()["Ana_1"].fields]
        copy["ANSWER"] = "changed"
        col.add_note(copy, col.decks.id("Exam"))
        col.db.execute("update notes set usn = 5, mod = 5")

        bs.restore_backup(path)

        assert len(col.find_cards("deck:Exam")) == 2
        copy.load()
        assert (copy.usn, copy.mod) == (5, 5)  # The note itself did not change.

    def test_a_text_is_back(self, col, deck, note_type, path):
        """With it, there is a card of a card type that was added since."""
        note_type.add_field("Hint")
        note = deck.notes()["Ana_1"]
        write(col, note, Hint="then")
        bs.create_backup(path, with_deck=True)
        note.load()
        write(col, note, Hint="")
        note_type.add_card_type("Mine", front="Hint")
        note_type.add_card_type("Other")
        assert intervals(col, "ID:Ana_1").keys() == {
            ("Ana_1", "Card 1"),
            ("Ana_1", "Other"),
        }

        bs.restore_backup(path)

        assert intervals(col, "ID:Ana_1").keys() == {
            ("Ana_1", "Card 1"),
            ("Ana_1", "Mine"),
            ("Ana_1", "Other"),
        }


def test_two_notes_whose_ids_are_taken(col, add_basic):
    """Each gets another id, and keeps its cards."""
    notes = [add_basic("Mine", text) for text in ("a", "b", "c", "d")]
    ids = {"a": -5, "b": -1004, "c": 5, "d": 1004}
    cards = {note["Front"]: note.card_ids() for note in notes}
    for note in notes:
        new_id = ids[note["Front"]]
        aside = backup_import._ASIDE if new_id < 0 else ""
        change = "update notes set id = ?, guid = guid || ? where id = ?"
        col.db.execute(change, new_id, aside, note.id)
        col.db.execute("update cards set nid = ? where nid = ?", new_id, note.id)

    backup_import._put_back(col)

    found = {note["Front"]: note for note in map(col.get_note, col.find_notes(""))}
    assert {text: note.card_ids() for text, note in found.items()} == cards
    assert (found["a"].id, found["b"].id) == (5, 1004)
    assert {note.guid for note in found.values()} == {note.guid for note in notes}


def test_what_a_package_has_of_a_note_that_stayed(col, deck, note_type, path):
    """A filtered deck tells nothing about the spreadsheet of a note, but its home deck."""
    note = deck.notes()["Ana_1"]
    [card] = note.cards()
    assert move_to_filtered_deck(col, f"nid:{note.id}") != card.did
    backup_decks.export_decks(col, set(), path)
    write(col, note, QUESTION="Other?")
    col.set_deck(note.card_ids(), col.decks.id("Mine"))

    imported = backup_import.import_next_to(col, str(path), True, set())

    assert imported.twins[note.id][1:] == ({note_type.id}, card.did, ("Ana_1", "Q?"))


class TestTexts:
    @pytest.mark.parametrize("is_moved", [False, True])
    def test_a_field_was_removed_since(self, col, deck, note_type, path, is_moved):
        """Regression: the field came back, but was empty in notes that had stayed."""
        note_type.add_field("Hint")
        write(col, deck.notes()["Ana_1"], Hint="my own")
        bs.create_backup(path, with_deck=True)
        note_type.remove_field("Hint")
        note = deck.notes()["Ana_1"]
        write(col, note, ANSWER="now")
        if is_moved:
            col.set_deck(note.card_ids(), col.decks.id("Exam"))
        else:
            note_type.add_card_type("Other")

        bs.restore_backup(path)

        note.load()
        assert (note["Hint"], note["ANSWER"]) == ("my own", "now" if is_moved else "A!")

    @pytest.mark.parametrize(
        "then, now, expected",
        [(None, "new", "new"), ("", "new", "new"), ("old", "new", "old")],
    )
    def test_the_user_wrote_something_since(
        self, col, deck, note_type, path, then, now, expected
    ):
        """
        Regression: a card of a card type that was added since stayed, but not the text that
        it asks for.
        """
        if then is not None:
            note_type.add_field("Hint")
            write(col, deck.notes()["Ana_1"], Hint=then)
        bs.create_backup(path, with_deck=True)
        if then is None:
            note_type.add_field("Hint")
        note = deck.notes()["Ana_1"]
        note.tags.append("later")
        write(col, note, Hint=now, ANSWER="changed")
        note_type.add_card_type("Other", front="Hint")
        study_all(col, 50)

        assert bs.restore_backup(path).kept_cards == 1

        note.load()
        assert (note["Hint"], note["ANSWER"], note.has_tag("later")) == (
            expected,
            "A!",
            False,
        )
        assert intervals(col, "card:Other") == {("Ana_1", "Other"): 52}
        assert deck.sync(ROW, ROW_2).unchanged == 2

    def test_ankiweb_gets_to_know_it(self, col, deck, note_type, path):
        """Otherwise, the other devices would keep the texts of today."""
        bs.create_backup(path, with_deck=True)
        changed, unchanged = deck.notes()["Ana_1"], deck.notes()["Ana_2"]
        write(col, changed, ANSWER="changed")
        note_type.add_card_type("Other")
        col.db.execute("update notes set usn = 5, mod = 5")  # They were synchronized.

        bs.restore_backup(path)

        changed.load()
        unchanged.load()
        assert (changed["ANSWER"], changed.usn, changed.mod > 5) == ("A!", -1, True)
        assert (unchanged.usn, unchanged.mod) == (5, 5)


class TestNoteTypes:
    @pytest.mark.parametrize(
        ("then", "now", "is_same"),
        [
            ("1 Front, 2 Back", "1 Question, 2 Back", True),  # renamed
            ("1 Front, 2 Back", "1 Front, 3 Back", False),  # removed, and added again
            ("1 Front, 2 Back", "2 Back, 1 Front", False),
            ("1 Front, 2 Back", "1 Front", False),
            # Older versions of Anki did not give them an id.
            ("0 Front, 0 Back", "1 Front, 2 Back", True),
            ("1 Front, 2 Back", "0 Front, 0 Back", True),
            ("0 Front, 0 Back", "1 Front, 2 Question", False),
            ("1 Front, 2 Back", "0 Front, 0 Question", False),
            ("0 Front, 0 Back", "0 Front, 0 Question", False),
        ],
    )
    @pytest.mark.parametrize("kind", ["flds", "tmpls"])
    def test_which_parts_are_the_same(self, kind, then, now, is_same):
        def note_type(parts):
            pairs = (part.split() for part in parts.split(", "))
            changed = [{"id": int(i) or None, "name": name} for i, name in pairs]
            return {"flds": [], "tmpls": [], kind: changed}

        found = backup_import._has_same_parts(note_type(then), note_type(now))
        assert found == is_same

    @pytest.fixture
    def own_type(self, col):
        """One of the user's own, for a note next to the decks of the spreadsheets."""
        note_type = NoteType(col, col.models.by_name("Basic (and reversed card)")["id"])
        note = col.new_note(col.models.get(note_type.id))
        note["Front"], note["Back"] = "Mine", "text"
        col.add_note(note, col.decks.id("Sheets2Anki::Mine"))
        return note_type

    @pytest.mark.parametrize(
        "lacking, stay",
        [
            ("", []),
            ("the order", []),
            ("card type", ["Ana_1", "Ana_2"]),
            ("field", ["Ana_1"]),
        ],
    )
    def test_anki_must_not_merge_them(
        self, col, deck, note_type, own_type, path, lacking, stay
    ):
        """
        One of the user's own would get back what they removed, so Anki adds new versions of
        all that changed. The notes only stay as they are if they have no place for what is
        in the backup.

        Regression: the cards that stayed prevented Anki from restoring the others.
        """
        note_type.add_card_type("Old")
        note_type.add_field("Hint")
        write(col, deck.notes()["Ana_1"], Hint="my own")
        study_all(col, 10)
        then = intervals(col)
        bs.create_backup(path, with_deck=True)
        note_types = names_of_note_types(col)
        own_type.remove_card_type("Card 2")
        if lacking == "the order":
            note_type.move_card_type_to_the_front("Old")
        if lacking == "card type":
            note_type.remove_card_type("Old")
        if lacking == "field":
            note_type.remove_field("Hint")
        note_type.add_card_type("Other")
        study_all(col, 50)
        kept = {
            (key, name): days
            for (key, name), days in intervals(col, "note:Sheets2Anki*").items()
            if key in stay or name == "Other"
        }

        restored = bs.restore_backup(path)

        restored_cards = {card: then[card] for card in then if card[0] not in stay}
        assert intervals(col) == restored_cards | kept
        assert restored.kept_cards == len(kept)
        assert names_of_note_types(col) == note_types | {"Basic (and reversed card)+"}
        assert deck.sync(ROW, ROW_2).unchanged == 2

    @pytest.mark.parametrize(
        ("can_merge", "is_renamed"), [(True, False), (True, True), (False, False)]
    )
    def test_a_backup_that_comes_back_from_another_computer(
        self,
        col,
        mw,
        own_type,
        add_basic,
        path,
        tmp_path,
        monkeypatch,
        can_merge,
        is_renamed,
    ):
        """
        There, the user has note types of their own with the same names. So Anki had to
        rename those of this computer when the backup was restored.
        """
        name = "Basic (and reversed card)"

        def add(collection, front, deck):
            """Adds a note with only one card: the other one asks for the back."""
            note = collection.new_note(collection.models.by_name(name))
            note["Front"] = front
            collection.add_note(note, collection.decks.id(deck))

        add(col, "one", "Sheets2Anki::Mine")
        add(col, "two", "French")
        basic = add_basic("Sheets2Anki::Mine").mid
        study_all(col, 10)
        cards, names = intervals(col), names_of_note_types(col)
        bs.create_backup(path, with_deck=True)
        if can_merge:
            # The user may have got such a template with a shared deck.
            broken = col.models.get(basic)
            broken["tmpls"][0]["afmt"] = "{{Gone}}"
            col.models.update_dict(broken, skip_checks=True)
        else:
            NoteType(col, basic).remove_field("Back")
        before = [copy.deepcopy(col.models.get(i)) for i in (own_type.id, basic)]

        there = Collection(str(tmp_path / "there.anki2"))
        with monkeypatch.context() as patch:
            patch.setattr(mw, "col", there)
            patch.setattr(paths, "addon_dir", lambda: str(tmp_path))
            bs.restore_backup(path)
            add(there, "three", "Sheets2Anki::Mine")
            changed = there.models.get(own_type.id)
            changed["css"], changed["tmpls"][1]["qfmt"] = "p {}", "{{Front}}{{Back}}"
            if is_renamed:
                # Regression: the backup could not be restored.
                changed["tmpls"][0]["name"], changed["tmpls"][1]["name"] = "2", "1"
                there.models.rename_field(changed, changed["flds"][0], "Before")
                there.models.rename_field(changed, changed["flds"][1], "Front")
            there.models.update_dict(changed)
            there.db.execute("update notetypes set mtime_secs = mtime_secs + 100")
            bs.create_backup(path, with_deck=True)
        there.close()
        # A bug in Anki: now it creates the cards again when the design changes.
        col.fix_integrity()
        bs.restore_backup(path)

        # Regression: all notes with these note types had the names and the design from there.
        for note_type in before:
            now = col.models.get(note_type["id"])
            assert {**now, "mod": 0, "usn": 0} == {**note_type, "mod": 0, "usn": 0}
        added = {f"{name}+"} if can_merge else {f"{name}+", "Basic+"}
        assert names_of_note_types(col) == names | added
        from_there = {("one", "Card 2"): 0, ("three", "Card 1"): 0}
        assert intervals(col) == cards | from_there

    def test_the_cards_of_clozes_have_no_names(self, col, deck, own_type, path):
        """If the user moved one away, the note gets the other one back."""
        deck.sync(ROW, ("2", "{{c1::one}} and {{c2::two}}", "", "true", "Ana"))
        note = deck.notes()["Ana_2"]
        study_all(col, 10)
        bs.create_backup(path, with_deck=True)
        first, second = note.cards()
        note_types = names_of_note_types(col)
        # Anki must not merge the note types (see above).
        own_type.remove_card_type("Card 2")
        changed = NoteType(col, note.mid)
        changed.add_field("Hint")
        changed.rename_card_type("Cloze", "Mine")
        col.set_deck([second.id], col.decks.id("Exam"))
        study_all(col, 50)
        second.load()

        assert bs.restore_backup(path).kept_cards == 0

        assert [(card.id, card.ivl) for card in note.cards()] == [
            (first.id, first.ivl),
            (second.id, second.ivl),
        ]
        assert names_of_note_types(col) == note_types | {"Basic (and reversed card)+"}

    @pytest.mark.parametrize("is_moved", [False, True])
    def test_a_question_became_a_cloze(self, col, deck, note_type, path, is_moved):
        """
        Regression: if its card was in another deck, Anki could not merge the note types. So
        the notes that stayed because of a card type existed twice.
        """
        study_all(col, 10)
        then = intervals(col)
        bs.create_backup(path, with_deck=True)
        note_types = names_of_note_types(col)
        cloze = ("2", "{{c1::Q2}}?", "A2!", "true", "Ana")
        if is_moved:
            col.set_deck(deck.notes()["Ana_2"].card_ids(), col.decks.id("Exam"))
        deck.sync(ROW, cloze)
        note_type.add_card_type("Other")
        study_all(col, 50)
        now = intervals(col)

        assert bs.restore_backup(path).kept_cards == 1

        if is_moved:
            then["Ana_2", "Cloze"] = now["Ana_2", "Cloze"]
            del then["Ana_2", "Card 1"]
        else:  # Now it is a note with this card type, too.
            then["Ana_2", "Other"] = 0
        assert intervals(col) == then | {("Ana_1", "Other"): now["Ana_1", "Other"]}
        assert names_of_note_types(col) >= note_types
        assert deck.sync(ROW, cloze).unchanged == (2 if is_moved else 1)
