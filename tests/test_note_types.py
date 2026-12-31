"""Note types of connected decks: ownership, creation, renaming and templates."""

import copy
import json
import re
import unicodedata

import pytest

from src import anki_ops
from src import config_manager as cm
from src import decks
from src import naming
from src import note_types
from src import templates_and_definitions as cols
from src.naming import parse_note_type_name
from src.note_type_marks import Marks
from src.note_type_marks import put_mark
from tests.conftest import without_marks
from tests.test_backup_import import NoteType

DECK = "Biology"


@pytest.mark.unit
class TestNames:
    @pytest.mark.parametrize(
        ("student", "kind", "name"),
        [
            ("Ana", "Basic", "Sheets2Anki - Biology - Ana - Basic"),
            ("Ana - Silva", "Cloze", "Sheets2Anki - Biology - Ana - Silva - Cloze"),
            (None, "Reverse", "Sheets2Anki - Biology - Reverse"),
        ],
    )
    def test_names_can_be_read_back(self, student, kind, name):
        assert naming.note_type_name(DECK, student, kind) == name
        assert parse_note_type_name(name, DECK) == (student, kind)

    @pytest.mark.parametrize(
        ("name", "deck", "students", "expected"),
        [
            # The deck name itself contains the separator.
            ("Sheets2Anki - A - B - Ana - Basic", "A - B", (), ("Ana", "Basic")),
            # The deck was renamed, but the note type was not: known students help.
            ("Sheets2Anki - Old - Ana - Basic", "New", ("Ana",), ("Ana", "Basic")),
            (
                "Sheets2Anki - Old - Ana - Silva - Basic",
                "New",
                ("Silva", "Ana - Silva"),
                ("Ana - Silva", "Basic"),
            ),
            ("Sheets2Anki - Old - Ana - Basic", "New", (), None),
            ("Sheets2Anki - Old - Ana - Basic", None, (), None),
            ("Sheets2Anki - Biology - Ana - Basic+", DECK, (), None),
            ("Basic", DECK, (), None),
            ("Other - Biology - Ana - Basic", DECK, (), None),
        ],
    )
    def test_unclear_names(self, name, deck, students, expected):
        assert parse_note_type_name(name, deck, students) == expected

    @pytest.mark.parametrize(
        ("name", "expected"),
        [
            ("Biology - Ana - Basic", ("Sheets2Anki - Biology", False)),
            ("Biology - Bia - Silva - Cloze", ("Sheets2Anki - Biology", False)),
            ("Biology - Reverse", ("Sheets2Anki - Biology", False)),
            ("Biology - Ana - Basic-0a1b2", ("Sheets2Anki - Biology", True)),
            ("Biology - Ana - Basic+", ("Sheets2Anki - Biology", True)),
            (
                "Biology #conflict1 - Ana - Basic",
                ("Sheets2Anki - Biology #conflict1", False),
            ),
            ("Biology 2 - Ana - Basic", ("", False)),
            ("Biology - Ana - Basic copy", ("", False)),
        ],
    )
    def test_what_those_of_one_spreadsheet_have_in_common(self, name, expected):
        assert naming.series_of(f"Sheets2Anki - {name}", "Biology") == expected

    @pytest.mark.parametrize(
        ("name", "student", "expected"),
        [
            ("Sheets2Anki - Biology - Ana - Basic", "Ana", "Biology"),
            ("Sheets2Anki - Biology #conflict2 - Ana - Basic+", "Ana", "Biology"),
            ("Sheets2Anki - Bio - Ana - Ana - Basic-0a1b2", "Ana", "Bio - Ana"),
            ("Sheets2Anki - Biology - Ana - Silva - Basic", "Ana - Silva", "Biology"),
            ("Sheets2Anki - Biology - Ana - Basic", "Bia", None),
            ("Sheets2Anki - Biology - Ana - Cloze", "Ana", None),
            ("Biology - Ana - Basic", "Ana", None),
            ("My cards about Biology - Ana - Basic", "Ana", None),
            ("My favorite", "Ana", None),
        ],
    )
    def test_the_title_in_it(self, name, student, expected):
        assert naming.title_in(name, student, "Basic") == expected

    @pytest.mark.parametrize("name", ["José", " JOSÉ ", "Jose\u0301"])
    def test_spellings_of_the_same_name(self, name):
        """For Anki, these are the same."""
        assert naming.folded(name) == "josé"
        assert naming.folded(naming.note_key("José", "7", "Basic")).startswith(
            naming.key_prefix(name)
        )


@pytest.mark.integration
class TestDeckNoteTypes:
    def types(self, col, deck):
        return note_types.DeckNoteTypes(
            col, deck.url, anki_ops.deck_tree_ids(col, deck.deck_id)
        )

    def test_types_are_created_once_and_registered(self, col, connect):
        deck = connect()
        found = self.types(col, deck)

        created = found.get("Ana", "Cloze")

        assert created["name"] == "Sheets2Anki - Biology - Ana - Cloze"
        assert created["type"] == 1
        assert [field["name"] for field in created["flds"]] == cols.NOTE_FIELDS
        assert deck.info["note_types"] == {str(created["id"]): created["name"]}
        # There cannot be notes of another spreadsheet.
        assert deck.info["unclear_notes"] == {str(created["id"]): []}
        assert found.unexamined == set()
        assert self.types(col, deck).get("Ana", "Cloze")["id"] == created["id"]

    def test_a_deleted_type_is_created_again(self, col, connect):
        deck = connect()
        first = self.types(col, deck).get("Ana", "Basic")
        col.models.remove(first["id"])

        second = self.types(col, deck).get("Ana", "Basic")

        assert second["id"] != first["id"]
        assert col.models.get(second["id"])["name"] == first["name"]

    def test_a_type_renamed_in_anki_is_still_found(self, col, connect):
        deck = connect()
        created = self.types(col, deck).get("Ana", "Basic")
        created["name"] = "My favorite"
        col.models.update_dict(created)

        assert self.types(col, deck).get("Ana", "Basic")["id"] == created["id"]

    @pytest.fixture
    def add_notes(self, col):
        """Adds notes of a note type to a deck."""

        def add(note_type_id, count, deck_id=1):
            for _ in range(count):
                note = col.new_note(col.models.get(note_type_id))
                note["QUESTION"] = "q"
                col.add_note(note, deck_id)

        return add

    def test_of_several_types_the_one_with_most_notes_is_used(
        self, col, connect, add_notes
    ):
        deck = connect()
        name = naming.note_type_name(DECK, "Ana", "Basic")
        ids = [note_types.create_model(col, name, "Basic")["id"] for _ in range(4)]
        cm.register_note_types(deck.url, dict.fromkeys(ids, name))
        assert self.types(col, deck).get("Ana", "Basic")["id"] == ids[0]

        add_notes(ids[0], 1)
        add_notes(ids[1], 2)
        assert self.types(col, deck).get("Ana", "Basic")["id"] == ids[1]

        # Those in the deck come first.
        subdeck = col.decks.id("Sheets2Anki::Biology::Ana")
        add_notes(ids[2], 1, subdeck)
        assert self.types(col, deck).get("Ana", "Basic")["id"] == ids[2]
        add_notes(ids[3], 2, subdeck)
        assert self.types(col, deck).get("Ana", "Basic")["id"] == ids[3]

        # Regression: the notes of the others got it, too, which forces a one-way
        # synchronization with AnkiWeb, and removes card types the user added.
        assert self.types(col, deck).get("Ana", "Basic", ids[1])["id"] == ids[1]
        assert self.types(col, deck).get("Bia", "Basic", ids[1])["id"] not in ids
        assert self.types(col, deck).get("Ana", "Cloze", ids[1])["id"] not in ids

    @pytest.fixture
    def of_another(self, col):
        """A note type of another spreadsheet, to which the user has added a card type."""
        name = naming.note_type_name("Physics", "Ana", "Basic")
        note_type_id = note_types.create_model(col, name, "Basic")["id"]
        NoteType(col, note_type_id).add_card_type("Mine")
        put_mark(col, note_type_id, "SHEET2#", "Ana", "Basic")
        return copy.deepcopy(col.models.get(note_type_id))

    @staticmethod
    def card_types(note_type):
        return [card_type["name"] for card_type in note_type["tmpls"]]

    def test_a_card_type_that_the_user_added(self, col, connect, of_another):
        """
        A note with this note type gets another one, but must not lose the card of this card
        type. So the new one has it, too.
        """
        deck = connect()

        created = self.types(col, deck).get("Ana", "Basic", of_another["id"])

        # Regression: it had nothing but the card type of the add-on.
        assert self.card_types(created) == ["Card 1", "Mine"]
        assert created["id"] != of_another["id"]
        assert created["name"] == "Sheets2Anki - Biology - Ana - Basic"
        assert deck.info["note_types"] == {str(created["id"]): created["name"]}
        assert deck.info["unclear_notes"] == {str(created["id"]): []}
        assert [*Marks(col).of("SHEET1#")] == [created["id"]]
        assert col.models.get(of_another["id"]) == of_another
        # All other notes with this note type get the same one.
        again = self.types(col, deck).get("Ana", "Basic", of_another["id"])
        assert again["id"] == created["id"]

    def test_only_notes_with_an_added_card_type_get_one_that_has_it(
        self, col, connect, of_another
    ):
        deck = connect()
        types = self.types(col, deck)
        first, bias = (types.get(student, "Basic") for student in ("Ana", "Bia"))
        NoteType(col, bias["id"]).add_card_type("Mine")
        cm.register_note_types(deck.url, {123: first["name"]})  # gone from Anki

        second = self.types(col, deck).get("Ana", "Basic", of_another["id"])

        assert second["id"] not in (first["id"], bias["id"])
        types = self.types(col, deck)
        assert types.get("Ana", "Basic")["id"] == first["id"]
        assert types.get("Ana", "Basic", of_another["id"])["id"] == second["id"]
        # The user adds one with the same name here, too.
        NoteType(col, first["id"]).add_card_type("Mine")
        types = self.types(col, deck)
        assert types.get("Ana", "Basic", of_another["id"])["id"] == first["id"]

    def test_several_note_types_with_the_added_card_type(
        self, col, connect, of_another, add_notes
    ):
        """That for new notes comes first, whatever the order in the settings is."""
        deck = connect()
        name = naming.note_type_name(DECK, "Ana", "Basic")
        ids = [note_types.create_model(col, name, "Basic")["id"] for _ in range(2)]
        for note_type_id in ids:
            NoteType(col, note_type_id).add_card_type("Mine")
        cm.register_note_types(deck.url, dict.fromkeys(ids, name))
        add_notes(ids[1], 1, col.decks.id("Sheets2Anki::Biology::Ana"))

        types = self.types(col, deck)

        assert types.get("Ana", "Basic")["id"] == ids[1]
        assert types.get("Ana", "Basic", of_another["id"])["id"] == ids[1]

    def test_an_added_card_type_with_the_name_of_ours(self, col, connect, of_another):
        """Then the one of the add-on has another name. That of new notes is not the same."""
        changed = NoteType(col, of_another["id"])
        changed.rename_card_type("Card 1", "Study")
        changed.rename_card_type("Mine", "Card 1")
        types = self.types(col, connect())
        for_new_notes = types.get("Ana", "Basic")
        assert self.card_types(for_new_notes) == ["Card 1"]

        # Regression: the notes got this one, and lost the cards of a card type.
        created = types.get("Ana", "Basic", of_another["id"])

        assert created["id"] != for_new_notes["id"]
        assert self.card_types(created) == ["Study", "Card 1"]

    def test_an_added_card_type_and_another_kind(self, col, connect, of_another):
        """A note type for clozes cannot have others."""
        types = self.types(col, connect())
        template = cols.create_card_template(is_cloze=False, is_reverse=True)

        reverse = types.get("Ana", "Reverse", of_another["id"])
        cloze = types.get("Ana", "Cloze", of_another["id"])

        assert self.card_types(reverse) == ["Card 1", "Mine"]
        assert reverse["tmpls"][0]["qfmt"] == template["qfmt"]
        assert self.card_types(cloze) == ["Cloze"]
        assert self.card_types(types.get("Ana", "Basic", cloze["id"])) == ["Card 1"]

    def test_the_note_type_with_an_added_card_type_is_incomplete(
        self, col, connect, of_another
    ):
        changed = NoteType(col, of_another["id"])
        changed.remove_field("TOPIC")
        changed.add_field("My notes")

        created = self.types(col, connect()).get("Ana", "Basic", of_another["id"])

        fields = {field["name"] for field in created["flds"]}
        assert fields == {*cols.NOTE_FIELDS, "My notes"}
        assert self.card_types(created) == ["Card 1", "Mine"]

    def test_a_marked_type_comes_before_one_with_more_notes_elsewhere(
        self, col, connect, add_notes
    ):
        """
        The user may have moved the notes of another unit of a course, which a restore has
        brought back. Those in the deck come first in any case.
        """
        deck = connect()
        name = naming.note_type_name(DECK, "Ana", "Basic")
        marked, restored = (
            note_types.create_model(col, name, "Basic")["id"] for _ in range(2)
        )
        cm.register_note_types(deck.url, {marked: name, restored: name})
        put_mark(col, marked, f"{deck.key}#", "Ana", "Basic")
        add_notes(restored, 3)
        assert self.types(col, deck).get("Ana", "Basic")["id"] == marked

        add_notes(restored, 1, col.decks.id("Sheets2Anki::Biology::Ana"))
        assert self.types(col, deck).get("Ana", "Basic")["id"] == restored

    def test_a_registered_type_without_notes_gives_way(
        self, col, connect, students, add_notes
    ):
        """What version 3.0.3 leaves behind when a deck is connected again."""
        deck = connect()
        students("Ana")
        name = naming.note_type_name(DECK, "Ana", "Basic")
        used, empty = (note_types.create_model(col, name, "Basic")["id"] for _ in "12")
        cm.register_note_types(deck.url, {empty: name})
        assert self.types(col, deck).get("Ana", "Basic")["id"] == empty
        add_notes(used, 1)

        types = self.types(col, deck)
        types.adopt_by_name(lambda note_type_id: note_type_id == used)
        types.save()

        assert types.get("Ana", "Basic")["id"] == used
        assert deck.info["note_types"] == {str(empty): name, str(used): name}
        # From now on, the registration alone tells.
        types = self.types(col, deck)
        types.adopt_by_name(lambda _: pytest.fail("nothing is lost"))
        assert types.get("Ana", "Basic")["id"] == used

    @pytest.fixture
    def lost(self, col, students):
        """Creates note types that ``meta.json`` does not mention."""
        students("Ana")
        found = {}
        for student in ("Ana", "Bia"):
            for kind in ("Basic", "Cloze"):
                name = naming.note_type_name(DECK, student, kind)
                found[student, kind] = note_types.create_model(col, name, kind)["id"]
        return found

    def test_types_missing_in_the_configuration_are_adopted(self, col, connect, lost):
        deck = connect()
        asked = []

        found = self.types(col, deck)
        found.adopt_by_name(lambda note_type_id: asked.append(note_type_id) or True)
        # The user may not want what is in the spreadsheet now.
        assert deck.info["note_types"] == {}
        found.save()

        # Nobody has heard of Bia.
        assert asked == [lost["Ana", "Basic"], lost["Ana", "Cloze"]]
        assert found.registered == set(asked)
        assert found.owners[lost["Ana", "Cloze"]] == ("Ana", "Cloze")
        assert deck.info["note_types"] == {
            str(lost["Ana", kind]): f"Sheets2Anki - Biology - Ana - {kind}"
            for kind in ("Basic", "Cloze")
        }
        assert found.get("Ana", "Basic")["id"] == lost["Ana", "Basic"]
        self.types(col, deck).adopt_by_name(lambda _: pytest.fail("nothing is lost"))

    def test_every_note_type_is_judged_alone(self, col, connect, students, lost):
        deck = connect()
        students("Ana", "Bia")
        ids = {lost["Ana", "Cloze"], lost["Bia", "Basic"]}

        found = self.types(col, deck)
        found.adopt_by_name(ids.__contains__)

        assert found.registered == ids

    def test_whatever_anki_and_the_add_on_added_to_their_names(
        self, col, connect, students
    ):
        # Regression: on another computer, the notes of the second of two spreadsheets with
        # the same title were not found. Its note types had another name than expected.
        students("Ana")
        first, second = connect("S1", DECK), connect("S2", f"{DECK} #conflict1")
        names = [
            "Sheets2Anki - Biology #conflict1 - Ana - Basic",
            "Sheets2Anki - Biology #conflict3 - Ana - Cloze-bd618",
            "Sheets2Anki - BIOLOGY - ANA - Reverse+",
        ]
        ids = {
            note_types.create_model(col, name, "Basic")["id"]: name.split(" - ")[-1][:5]
            for name in names
        }
        others = [
            "Sheets2Anki - Biology 2 - Ana - Basic",
            "Sheets2Anki - Biology #conflict - Ana - Basic",
            "Sheets2Anki - Biology - Ana - Basic copy",
            "Sheets2Anki - Biology - Eva - Basic",
            "Sheets2Anki - Biology - Basic",
        ]
        for name in others:
            note_types.create_model(col, name, "Basic")

        for deck in (first, second):
            found = self.types(col, deck)
            found.adopt_by_name(lambda _: True)
            found.save()
            registered = {
                int(note_type_id): name
                for note_type_id, name in deck.info["note_types"].items()
            }
            title = deck.info["remote_deck_name"]
            assert registered == {
                i: f"Sheets2Anki - {title} - Ana - {kind}"
                for i in ids
                for kind in naming.KINDS
                if kind.startswith(ids[i])
            }
            deck.forget()

    def test_spellings_of_the_title_and_the_students(self, col):
        """Anki stores names in one Unicode form, and ignores case when it compares them."""
        name = "Sheets2Anki - Química - ana - Basic"
        created = note_types.create_model(col, name, "Basic")["id"]
        title = unicodedata.normalize("NFD", "Química")

        # The first ones are those who are enabled.
        found = note_types.note_types_by_title(col, title, ["Ana", "ANA"])

        assert found == {created: ("Ana", "Basic")}

    def test_those_made_for_the_same_spreadsheet(self, col, connect):
        """Others with this title have note types that go with each other as well."""
        title = "Química #conflict1"
        deck = connect("S1", unicodedata.normalize("NFD", title))
        one, two = (
            {
                note_types.create_model(col, f"Sheets2Anki - {name}", "Basic")["id"]
                for name in (f"{prefix} - Ana - Basic", f"{prefix} - Eva - Cloze")
            }
            for prefix in ("Química", title)
        )

        found = self.types(col, deck)

        assert [found.series_of(i) for i in sorted(one | two)] == [one, one, two, two]

    @pytest.mark.parametrize("tab", ["S1#7", "S2#"])
    def test_an_empty_one_that_is_marked_for_another_tab(self, col, connect, tab):
        """That one may get notes again, and would take those of this one for its own."""
        deck = connect("S1")
        # Another computer made it since. The settings of this one do not know it.
        name = naming.note_type_name(DECK, "Ana", "Basic")
        empty = note_types.create_model(col, name, "Basic")["id"]
        put_mark(col, empty, tab, "Ana", "Basic")

        created = self.types(col, deck).get("Ana", "Basic")

        assert created["id"] != empty
        assert Marks(col).of(tab).keys() == {empty}

    def test_types_of_another_spreadsheet_are_not(self, col, connect, lost, add_notes):
        deck = connect()
        add_notes(lost["Ana", "Basic"], 1)

        found = self.types(col, deck)
        found.adopt_by_name(lambda _: False)

        assert deck.info["note_types"] == {}
        created = found.get("Ana", "Basic")
        assert created["id"] not in lost.values()
        # Anki keeps names unique. The registered one tells whose note type it is.
        name = "Sheets2Anki - Biology - Ana - Basic"
        assert created["name"].startswith(name) and created["name"] != name
        assert deck.info["note_types"] == {str(created["id"]): name}

        # One without notes can be used, whoever had it.
        assert found.get("Ana", "Cloze")["id"] == lost["Ana", "Cloze"]
        assert self.types(col, connect("S2", DECK)).get("Ana", "Cloze")["id"] not in (
            created["id"],
            lost["Ana", "Cloze"],
        )

    def test_types_of_the_user_are_not_registered(self, col, connect):
        # Older versions registered every note type with a card in the local deck.
        deck = connect()
        mine = col.models.by_name("Basic")["id"]
        renamed = self.types(col, deck).get("Ana", "Basic")
        renamed["name"] = "My favorite"
        col.models.update_dict(renamed)
        copy = col.models.copy(renamed)
        copy["name"] = "Sheets2Anki - Biology - Ana - Basic copy"
        col.models.update_dict(copy)
        cm.register_note_types(
            deck.url, {mine: "Basic", copy["id"]: copy["name"], 77: "gone"}
        )

        assert self.types(col, deck).registered == {renamed["id"], copy["id"]}

    @pytest.mark.parametrize("has_marks", [True, False])
    def test_types_of_other_decks_are_told_apart(self, col, connect, has_marks):
        first, second = connect("S1", "One"), connect("S2", "Two")
        mine = self.types(col, first).get("Ana", "Basic")["id"]
        shared = self.types(col, first).get("Bia", "Basic")["id"]
        other = self.types(col, second).get("Ana", "Basic")["id"]
        cm.register_note_types(second.url, {shared: "x"})
        if not has_marks:
            without_marks(col)
        decks.apply_marks(col)

        types = self.types(col, first)
        assert types.registered == {mine, shared}
        assert types.exclusive == ({mine, shared} if has_marks else {mine})
        assert types.foreign == {other}

        cm.disconnect_deck(second.url)
        assert self.types(col, first).foreign == {other}

    def test_every_student_ever_seen_is_known(self, students):
        students("Ana", available_students=["Ana", "Bia"])
        cm.update_student_sync_history({"Caio"})

        assert note_types.known_students() == [
            "Ana",
            "Bia",
            "Caio",
            cols.DEFAULT_STUDENT,
        ]


@pytest.mark.integration
class TestMatchingCardTypes:
    @pytest.mark.parametrize(
        ("old", "new", "expected"),
        [
            ("OURS", "OURS", [0]),
            ("OURS Mine", "Mine OURS", [1, 0]),
            ("OURS", "Mine OURS", [-1, 0]),
            ("OURS Mine", "Another Mine OURS", [-1, 1, 0]),
            # The user has replaced ours in one of them. Its cards do not get lost.
            ("Mine OURS", "First Mine", [1, 0]),
            ("First Mine", "OURS Mine", [0, 1]),
            ("OURS Mine", "OURS", [0]),
            ("OURS First Second", "OURS Third Fourth", [0, 1, 2]),
        ],
    )
    @pytest.mark.parametrize("ours", [("Card 1", "Card 1"), ("Card 1", "Study")])
    def test_which_cards_go_on(self, old, new, expected, ours):
        """Whatever the user calls the card type of the add-on, the cards go together."""
        template = cols.create_card_template(is_cloze=False, is_reverse=False)

        def note_type(names, name_of_ours):
            card_types = [
                (
                    {"name": name_of_ours, **template}
                    if name == "OURS"
                    else {"name": name, "qfmt": "{{ANSWER}}", "afmt": ""}
                )
                for name in names.split()
            ]
            return {"tmpls": card_types}

        for names in (ours, ours[::-1]):
            before, after = map(note_type, (old, new), names)
            found = note_types.matching_card_types(before, after, "Basic")
            assert found == expected

    def test_a_card_type_of_the_user_has_the_name_of_ours(self):
        template = cols.create_card_template(is_cloze=False, is_reverse=False)
        mine = {"qfmt": "{{ANSWER}}", "afmt": ""}
        old = {"tmpls": [{"name": "Study", **template}, {"name": "Card 1", **mine}]}
        new = {"tmpls": [{"name": "Card 1", **mine}, {"name": "Front", **template}]}

        assert note_types.matching_card_types(old, new, "Basic") == [1, 0]
        assert note_types.matching_card_types(new, old, "Basic") == [1, 0]


class TestRenaming:
    def test_types_follow_the_deck(self, col, connect, students):
        students("Ana")
        deck = connect(name="Bio")
        deck.sync(["1", "q", "a", "true", "Ana"])
        cm.register_note_types(deck.url, {77: "not one of ours", 78: "Sheets2Anki - ?"})
        (type_id,) = {note.mid for note in deck.notes().values()}

        assert note_types.rename_deck_in_note_types(col, deck.url, "Bio", "Bio 2") == 1

        assert col.models.get(type_id)["name"] == "Sheets2Anki - Bio 2 - Ana - Basic"
        assert deck.info["note_types"] == {
            str(type_id): "Sheets2Anki - Bio 2 - Ana - Basic",
            "77": "not one of ours",
            "78": "Sheets2Anki - ?",
        }

    def test_a_type_that_is_gone_from_anki(self, col, connect, students):
        students("Ana")
        deck = connect(name="Bio")
        cm.register_note_types(deck.url, {5: "Sheets2Anki - Bio - Ana - Basic"})

        assert note_types.rename_deck_in_note_types(col, deck.url, "Bio", "New") == 0
        assert deck.info["note_types"] == {"5": "Sheets2Anki - New - Ana - Basic"}


@pytest.mark.integration
class TestTemplateUpdate:
    def outdated(self, col, name, kind="Basic"):
        """Creates a note type as an older version would have left it."""
        note_type = note_types.create_model(col, name, kind)
        question = "{{cloze:QUESTION}}" if kind == "Cloze" else "{{QUESTION}}"
        note_type["tmpls"][0].update(qfmt=question, afmt=question + "{{ANSWER}}")
        col.models.update_dict(note_type)
        return note_type["id"]

    def front(self, col, note_type_id):
        return col.models.get(note_type_id)["tmpls"][0]["qfmt"]

    def test_every_type_of_the_add_on_is_updated(self, col, connect):
        deck = connect()
        basic = self.outdated(col, "Sheets2Anki - Gone - Ana - Basic")
        cloze = self.outdated(col, "Sheets2Anki - Gone - Ana - Cloze", "Cloze")
        reverse = self.outdated(col, "Renamed by the user", "Reverse")
        cm.register_note_types(
            deck.url, {reverse: "Sheets2Anki - Biology - Ana - Reverse"}
        )
        copy = self.outdated(col, "Sheets2Anki - Gone - Ana - Basic copy")
        users = col.models.by_name("Basic")["tmpls"]

        assert note_types.update_existing_note_type_templates(col) == (3, [])

        for type_id, kind in ((basic, "Basic"), (cloze, "Cloze"), (reverse, "Reverse")):
            expected = cols.create_card_template(
                is_cloze=kind == "Cloze", is_reverse=kind == "Reverse"
            )
            assert self.front(col, type_id) == expected["qfmt"]
        assert self.front(col, copy) == "{{QUESTION}}"
        assert col.models.by_name("Basic")["tmpls"] == users
        assert note_types.update_existing_note_type_templates(col) == (0, [])

    def test_no_one_way_sync_is_caused(self, col):
        self.outdated(col, "Sheets2Anki - Gone - Ana - Basic")
        col.db.execute("update col set scm = 0, ls = 1")

        note_types.update_existing_note_type_templates(col)

        assert not col.schema_changed()

    def test_missing_fields_are_added(self, col):
        note_type = note_types.create_model(col, "Sheets2Anki - Old - Basic", "Basic")
        field = next(f for f in note_type["flds"] if f["name"] == cols.sanity_check)
        note_type["tmpls"][0].update(qfmt="{{QUESTION}}", afmt="{{ANSWER}}")
        col.models.remove_field(note_type, field)
        col.models.update_dict(note_type)

        assert note_types.update_existing_note_type_templates(col) == (1, [])
        names = [f["name"] for f in col.models.get(note_type["id"])["flds"]]
        assert cols.sanity_check in names

    @pytest.mark.parametrize("is_first", [False, True])
    @pytest.mark.parametrize("is_renamed", [False, True])
    @pytest.mark.parametrize("front", ["{{ANSWER}}?", "copy"])
    def test_other_card_types_belong_to_the_user(
        self, col, is_first, is_renamed, front
    ):
        # Regression: whichever was in the first place was overwritten.
        note_type = note_types.create_model(col, "Sheets2Anki - X - Basic", "Basic")
        (own,) = note_type["tmpls"]
        if is_renamed:
            own["name"] = "Question"
        extra = col.models.new_template("Card 2")
        if front == "copy":  # as with "Add Card Type" in Anki
            front = own["qfmt"].replace("orange", "green")
        extra.update(qfmt=front, afmt="{{QUESTION}} mine")
        col.models.add_template(note_type, extra)
        if is_first and not (is_renamed and "CONTEXT" in front):  # cannot be told apart
            col.models.reposition_template(note_type, extra, 0)
        col.models.update_dict(note_type)
        cm.set_timer_position("hidden")

        assert note_types.update_existing_note_type_templates(col) == (1, [])

        card_types = {t["name"]: t for t in col.models.get(note_type["id"])["tmpls"]}
        wanted = cols.create_card_template()
        name = "Question" if is_renamed else "Card 1"
        assert card_types[name]["qfmt"] == wanted["qfmt"]
        assert card_types[name]["afmt"] == wanted["afmt"]
        assert card_types["Card 2"]["qfmt"] == front
        assert card_types["Card 2"]["afmt"] == "{{QUESTION}} mine"

    def test_the_card_of_the_add_on_was_replaced(self, col):
        """Whoever has cards of their own design in its place can keep them."""
        note_type = note_types.create_model(col, "Sheets2Anki - X - Basic", "Basic")
        note_type["tmpls"][0].update(qfmt="{{QUESTION}}", afmt="{{ANSWER}}")
        extra = col.models.new_template("Card 2")
        extra.update(qfmt="{{ANSWER}}", afmt="{{QUESTION}}")
        col.models.add_template(note_type, extra)
        col.models.update_dict(note_type)

        assert note_types.update_existing_note_type_templates(col) == (0, [])
        assert self.front(col, note_type["id"]) == "{{QUESTION}}"

    def test_one_failure_does_not_stop_the_others(self, col, monkeypatch):
        bad = self.outdated(col, "Sheets2Anki - A - Basic")
        good = self.outdated(col, "Sheets2Anki - B - Basic")
        update = col.models.update_dict

        def fail_for_one(note_type, **options):
            if note_type["id"] == bad:
                raise RuntimeError("boom")
            return update(note_type, **options)

        monkeypatch.setattr(col.models, "update_dict", fail_for_one)

        assert note_types.update_existing_note_type_templates(col) == (
            1,
            ["Sheets2Anki - A - Basic: boom"],
        )
        assert "CONTEXT" in self.front(col, good)
        # The failure is not forgotten: the next sync tries again.
        monkeypatch.undo()
        assert self.front(col, bad) == "{{QUESTION}}"


@pytest.mark.integration
class TestApiKeyInCards:
    KEY = 'SECRET"q" \\ </script>{{x}} é'

    @pytest.fixture
    def note_type(self, col):
        """A note type with the key in it."""
        cm.set_ai_assistance_config(enabled=True, mobile_enabled=True, api_key=self.KEY)
        note_type = note_types.create_model(col, "Sheets2Anki - X - Basic", "Basic")
        assert "SECRET" in note_type["tmpls"][0]["afmt"]
        return note_type

    def everything(self, col):
        return json.dumps([note_type["tmpls"] for note_type in col.models.all()])

    @pytest.mark.parametrize("off", ["enabled", "mobile_enabled"])
    def test_it_is_removed_wherever_it_is(self, col, note_type, off):
        # Regression: it stayed in copies of the cards, while a message said otherwise.
        copy = col.models.copy(note_type)
        card_type = col.models.new_template("Card 2")
        afmt = "MINE" + note_type["tmpls"][0]["afmt"]
        card_type.update(qfmt="{{ANSWER}}", afmt=afmt)
        col.models.add_template(note_type, card_type)
        col.models.update_dict(note_type)
        lacks_field = note_types.create_model(col, "Sheets2Anki - Y - Basic", "Basic")
        field = next(f for f in lacks_field["flds"] if f["name"] == cols.tags_3)
        col.models.remove_field(lacks_field, field)
        col.models.update_dict(lacks_field)
        assert note_types.card_types_with_api_key(col) == [
            "Sheets2Anki - X - Basic: Card 1",
            "Sheets2Anki - X - Basic: Card 2",
            "Sheets2Anki - X - Basic copy: Card 1",
            "Sheets2Anki - Y - Basic: Card 1",
        ]
        cm.set_ai_assistance_config(**{off: False})

        updated, problems = note_types.update_existing_note_type_templates(
            col, may_add_fields=False
        )

        assert updated == 1
        assert problems == [f"Sheets2Anki - Y - Basic: lacks {cols.tags_3}"]
        assert "SECRET" not in self.everything(col)
        assert note_types.card_types_with_api_key(col) == []
        # Nothing else in the user's own cards has changed.
        changed = col.models.get(copy["id"])["tmpls"][0]["afmt"]
        assert changed == copy["tmpls"][0]["afmt"].replace(
            cols._js_string(self.KEY), '""'
        )
        assert "MINE" in col.models.get(note_type["id"])["tmpls"][1]["afmt"]
        # "Undo" would bring it back.
        assert not col.undo_status().undo

    @pytest.mark.parametrize(
        "script",
        [
            # as in the versions from 3.0.0 to 3.0.3
            "// AI Help Config (embedded for mobile support)\nvar AI_CONFIG = {\n"
            '  service: "gemini",\n  model: "gemini-2.5-flash",\n'
            '  apiKey: "SECRET\\"1\\"",\n  prompt_help: _b64decode("QUJD"),',
            # before that
            "var AI_CONFIG = {\n  service: 'claude',\n  model: 'claude-x',\n"
            "  apiKey: 'SECRET',\n  prompt_help: ``,",
        ],
    )
    def test_cards_of_older_versions(self, col, script):
        note_type = col.models.by_name("Basic")
        note_type["tmpls"][0]["afmt"] = f"{{{{Back}}}}<script>{script}</script>"
        note_type["tmpls"][0]["qfmt"] = "{{Front}}<script>apiKey: 'not ours'</script>"
        col.models.update_dict(note_type)
        assert note_types.card_types_with_api_key(col) == ["Basic: Card 1"]

        assert note_types.update_existing_note_type_templates(col) == (0, [])

        (card_type,) = col.models.by_name("Basic")["tmpls"]
        assert "SECRET" not in card_type["afmt"]
        assert '  apiKey: "",\n  prompt_help' in card_type["afmt"]
        assert "not ours" in card_type["qfmt"]
        assert note_types.card_types_with_api_key(col) == []

    def test_cards_that_need_it_keep_it(self, col, note_type):
        copy = col.models.copy(note_type)
        assert col.undo_status().undo

        assert note_types.update_existing_note_type_templates(col) == (0, [])

        assert "SECRET" in col.models.get(note_type["id"])["tmpls"][0]["afmt"]
        assert "SECRET" in col.models.get(copy["id"])["tmpls"][0]["afmt"]
        assert col.undo_status().undo

    def test_a_failure(self, col, note_type, monkeypatch):
        copy = col.models.copy(note_type)
        cm.set_ai_assistance_config(mobile_enabled=False)
        update = col.models.update_dict

        def fail_for_one(note_type, **options):
            if note_type["id"] == copy["id"]:
                raise RuntimeError("boom")
            return update(note_type, **options)

        monkeypatch.setattr(col.models, "update_dict", fail_for_one)

        assert note_types.update_existing_note_type_templates(col) == (
            1,
            ["Sheets2Anki - X - Basic copy: still contains your API key. boom"],
        )
        assert note_types.card_types_with_api_key(col) == [
            "Sheets2Anki - X - Basic copy: Card 1"
        ]


@pytest.mark.integration
def test_names_that_existed_already(col):
    """Anki alters them, for example if two spreadsheets have the same title."""
    note_types.create_model(col, "Sheets2Anki - X - Cloze", "Cloze")
    second = note_types.create_model(col, "Sheets2Anki - X - Cloze", "Cloze")
    assert re.fullmatch("Sheets2Anki - X - Cloze-[0-9a-f]{5}", second["name"])
    note_types.create_model(col, "Sheets2Anki - X - Reverse++", "Reverse")
    note_types.create_model(col, "Sheets2Anki - X - Reverse copy", "Reverse")
    note_types.create_model(col, "Mine - Basic", "Basic")

    kinds = note_types.note_type_kinds(col).values()

    assert sorted(kinds) == ["Cloze", "Cloze", "Reverse"]


@pytest.mark.integration
@pytest.mark.parametrize("position", cm.TIMER_POSITIONS)
@pytest.mark.parametrize("kind", naming.KINDS)
@pytest.mark.parametrize("ai", ["off", "desktop", "mobile"])
def test_anki_accepts_every_template(col, position, kind, ai):
    """Anki refuses a template with an unknown field or an unclosed section."""
    cm.set_timer_position(position)
    cm.set_ai_assistance_config(
        enabled=ai != "off", api_key="KEY{{x}}", mobile_enabled=ai == "mobile"
    )
    note_type = note_types.create_model(col, "Sheets2Anki - X - " + kind, kind)
    note = col.new_note(note_type)
    for name in cols.NOTE_FIELDS:
        note[name] = f"<{name}> value"
    note["QUESTION"] = "The {{c1::sun}}"
    col.add_note(note, 1)

    (card,) = note.cards()
    front, back = card.question(), card.answer()

    assert "Invalid" not in front + back
    assert ("timer" in front.lower()) is (position != "hidden")
    shown = "REVERSE" if kind == naming.REVERSE else "QUESTION"
    assert ("The" if shown == "QUESTION" else "<REVERSE> value") in front
    assert "<ANSWER> value" not in front
    assert ("<ANSWER> value" in back) is (kind != naming.REVERSE)
    assert ("requestAIHelp" in back) is (ai != "off")
    assert "requestAIHelp" not in front
    assert ("KEY" in back) is (ai == "mobile")
