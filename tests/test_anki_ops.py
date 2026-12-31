"""Deck and note helpers must never reach anything but the decks they were given."""

import pytest

from src import anki_ops
from src import note_types

pytestmark = pytest.mark.integration


@pytest.fixture
def filtered(col):
    """Gathers cards in a filtered deck: ``filtered("Cram", "deck:X")``."""

    def build(name, search):
        deck_id = col.decks.new_filtered(name)
        config = col.decks.get(deck_id)
        config["terms"] = [[search, 100, 0]]
        col.decks.save(config)
        col.sched.rebuild_filtered_deck(deck_id)
        return deck_id

    return build


def names(col):
    return {deck.name for deck in col.decks.all_names_and_ids()}


class TestLookup:
    def test_a_missing_deck_is_not_the_default_deck(self, col):
        """Anki's own lookup returns "Default" for an id that no longer exists."""
        assert col.decks.get(12345)["name"] == "Default"

        assert anki_ops.get_deck(col, 12345) is None
        assert anki_ops.get_deck(col, None) is None
        assert anki_ops.deck_tree_ids(col, 12345) == []

    def test_the_default_deck_is_never_the_add_ons(self, col, add_basic):
        note = add_basic("Default")

        assert anki_ops.get_deck(col, 1)["name"] == "Default"
        assert anki_ops.own_deck(col, 1) is None
        assert anki_ops.own_deck(col, "1") is None
        assert anki_ops.deck_tree_ids(col, 1) == []
        assert anki_ops.remove_decks(col, [1, 12345, None]) == 0
        assert col.get_note(note.id)

    def test_trees_are_found_by_id(self, col):
        root = col.decks.id("Bio_1")
        child = col.decks.id("Bio_1::Child")
        col.decks.id("Bio-1::Other")
        col.decks.id("Bio_10")

        assert anki_ops.deck_tree_ids(col, root) == [root, child]

    def test_nothing_is_in_no_decks(self, col, add_basic):
        add_basic("Deck")

        assert anki_ops.note_ids_in_decks(col, []) == []
        assert anki_ops.card_ids_in_decks(col, []) == []
        assert anki_ops.note_type_ids_in_decks(col, []) == []
        assert anki_ops.note_counts(col, []) == {}
        assert anki_ops.note_ids_of_types(col, []) == []


class TestFilteredDecks:
    def test_cards_belong_to_their_home_deck(self, col, add_basic, filtered):
        inside = add_basic("Bio::Child", "inside")
        outside = add_basic("Other", "outside")
        cram = filtered("Bio::Cram", "deck:Bio::Child or deck:Other")
        tree = anki_ops.deck_tree_ids(col, col.decks.id("Bio"))
        assert cram in tree
        assert {c.did for n in (inside, outside) for c in n.cards()} == {cram}

        assert anki_ops.note_ids_in_decks(col, tree) == [inside.id]
        assert anki_ops.card_ids_in_decks(col, tree) == [inside.cards()[0].id]
        assert anki_ops.note_type_ids_in_decks(col, tree) == [inside.mid]
        assert anki_ops.note_counts(col, tree) == {inside.mid: 1}
        assert anki_ops.home_deck_id(inside.cards()[0]) == col.decks.id("Bio::Child")

    def test_removing_a_deck_sends_visitors_home(self, col, add_basic, filtered):
        inside = add_basic("Bio::Child", "inside")
        outside = add_basic("Other", "outside")
        filtered("Bio::Cram", "deck:Bio::Child or deck:Other")
        tree = anki_ops.deck_tree_ids(col, col.decks.id("Bio"))

        assert anki_ops.remove_decks(col, tree) == 1

        assert col.find_notes("") == [outside.id]
        assert outside.cards()[0].did == col.decks.id("Other")
        assert inside.id not in col.find_notes("")
        assert names(col) == {"Default", "Other"}

    def test_visiting_cards_do_not_survive_their_home(self, col, add_basic, filtered):
        add_basic("Bio")
        filtered("Cram", "deck:Bio")

        assert anki_ops.remove_decks(col, [col.decks.id("Bio")]) == 1

        assert col.card_count() == 0
        assert names(col) == {"Default", "Cram"}


class TestRemoval:
    def test_decks_without_cards(self, col, add_basic, filtered):
        """Anki removes everything below a deck. So that must not have cards, either."""
        add_basic("With cards")
        add_basic("Above::With cards")
        add_basic("Visited")
        cram = filtered("Cram", "deck:Visited")
        for name in ("Empty::Child", "Not listed::Child"):
            col.decks.id(name)
        listed = {deck["name"] for deck in col.decks.all()} - {"Not listed::Child"}
        ids = [col.decks.id_for_name(name) for name in listed]
        assert cram in ids

        empty = anki_ops.empty_decks(col, ids)

        assert {col.decks.name(deck_id) for deck_id in empty} == {
            "Default",
            "Empty",
            "Empty::Child",
            "Cram",
        }
        assert anki_ops.empty_decks(col, []) == set()

    def test_a_deck_takes_only_its_own_notes(self, col, add_basic):
        for deck in ("Bio_1", "Bio_1::Child"):
            add_basic(deck)
        kept = [add_basic(deck).id for deck in ("Bio-1", "Bio_10", "Default")]

        tree = anki_ops.deck_tree_ids(col, col.decks.id("Bio_1"))
        assert anki_ops.remove_decks(col, tree) == 2

        assert sorted(col.find_notes("")) == sorted(kept)
        assert names(col) == {"Default", "Bio-1", "Bio_10"}

    def test_decks_below_that_are_not_listed_stay(self, col, add_basic):
        add_basic("Bio")
        add_basic("Bio::Own")
        kept = add_basic("Bio::Mine::Deep")
        doomed = [col.decks.id(name) for name in ("Bio::Own", "Bio")]

        assert anki_ops.remove_decks(col, doomed) == 2

        assert col.find_notes("") == [kept.id]
        assert names(col) == {"Default", "Bio", "Bio::Mine", "Bio::Mine::Deep"}

    def test_a_note_goes_with_its_last_card(self, col):
        note = col.new_note(col.models.by_name("Basic (and reversed card)"))
        note["Front"], note["Back"] = "a", "b"
        col.add_note(note, col.decks.id("Bio"))
        col.set_deck([note.cards()[1].id], col.decks.id("Mine"))

        assert anki_ops.remove_decks(col, [col.decks.id("Bio")]) == 0

        assert [col.decks.name(card.did) for card in note.cards()] == ["Mine"]

    def test_only_unused_note_types_of_the_add_on_go(self, col, add_basic):
        unused = note_types.create_model(col, "Sheets2Anki - X - Ana - Basic", "Basic")
        used = note_types.create_model(col, "Sheets2Anki - X - Bia - Basic", "Basic")
        note = col.new_note(used)
        note["ID"] = "Bia_1"
        col.add_note(note, 1)
        users = col.models.by_name("Basic")["id"]

        # The last one is not in this collection. It may be in that of another profile.
        removed = anki_ops.remove_unused_note_types(
            col, [str(unused["id"]), used["id"], users, 999]
        )

        assert removed == [unused["id"]]
        assert col.models.get(unused["id"]) is None
        assert col.models.get(used["id"])
        assert col.models.get(users)

    def test_empty_decks(self, col, add_basic, filtered):
        root = col.decks.id("Bio")
        add_basic("Bio::Full::Deep")
        col.decks.id("Bio::Empty::Deeper::Deepest")
        nested = col.decks.id("Bio::Group::Nested")
        add_basic("Other")
        filtered("Bio::Filters::Cram", "deck:nothing")
        col.decks.id("Unrelated::Empty")

        tree = anki_ops.deck_tree_ids(col, root)
        removed = anki_ops.remove_empty_decks(
            col, [*tree, *tree], keep=[root, nested, None]
        )

        assert removed == 3
        assert names(col) == {
            "Default",
            "Bio",
            "Bio::Full",
            "Bio::Full::Deep",
            "Bio::Group",
            "Bio::Group::Nested",
            "Bio::Filters",
            "Bio::Filters::Cram",
            "Other",
            "Unrelated",
            "Unrelated::Empty",
        }

    def test_a_deck_is_not_empty_while_its_cards_are_elsewhere(
        self, col, add_basic, filtered
    ):
        add_basic("Bio::Child")
        filtered("Cram", "deck:Bio")

        tree = anki_ops.deck_tree_ids(col, col.decks.id("Bio"))
        assert anki_ops.remove_empty_decks(col, tree) == 0
        assert "Bio::Child" in names(col)

    def test_the_default_deck_stays_wherever_it_is(self, col, add_basic):
        # Anki would only empty it, but delete everything below it.
        col.decks.reparent([1], col.decks.id("Bio::Empty"))
        col.decks.id("Bio::Empty::Default::Mine")
        tree = col.decks.deck_and_child_ids(col.decks.id("Bio"))
        assert 1 in tree and 1 in anki_ops.default_deck_tree_ids(col)

        assert anki_ops.remove_empty_decks(col, tree) == 1

        assert names(col) == {"Bio", "Bio::Empty", "Bio::Empty::Default"}

    def test_notes_only_lose_their_cards_in_the_decks(self, col, filtered):
        notes = []
        for deck in ("Bio", "Bio::Child", "Mine"):
            note = col.new_note(col.models.by_name("Basic (and reversed card)"))
            note["Front"], note["Back"] = "a", "b"
            col.add_note(note, col.decks.id(deck))
            notes.append(note)
        both, one_elsewhere, elsewhere = notes
        moved = one_elsewhere.cards()[1].id
        col.set_deck([moved], col.decks.id("Mine"))
        filtered("Cram", "deck:Bio")
        tree = anki_ops.deck_tree_ids(col, col.decks.id("Bio"))

        anki_ops.remove_notes_from_decks(col, [note.id for note in notes], tree)

        assert not col.find_cards(f"nid:{both.id}")
        assert [card.id for card in one_elsewhere.cards()] == [moved]
        assert len(elsewhere.cards()) == 2
        assert col.note_count() == 2


class TestNotes:
    def test_the_content_of_some_fields(self, col, add_basic):
        first, second = add_basic("A", "one"), add_basic("B", "two")
        first["Back"] = "x"
        col.update_note(first)
        ids = [second.id, first.id]

        assert list(anki_ops.field_values(col, ids, "Front", "Back")) == [
            ("two", ""),
            ("one", "x"),
        ]
        assert list(anki_ops.field_values(col, ids, "Front", "ID")) == []

    @pytest.mark.parametrize(
        ("stored", "texts"),
        [
            ("one\x1ftwo", ["one", "two"]),
            ("one\x1f", ["one", ""]),
            # Damaged notes: nothing else works with them before Anki checks the database.
            ("one", ["one", ""]),
            ("one\x1ftwo\x1fthree", ["one", "two"]),
        ],
    )
    def test_the_texts_of_a_note(self, col, add_basic, stored, texts):
        note_id = add_basic("A").id
        col.db.execute("update notes set flds = ? where id = ?", stored, note_id)
        note = col.get_note(note_id)

        assert [anki_ops.text_of(note, name) for name in ("Front", "Back")] == texts
        assert anki_ops.text_of(note, "ID") == ""
        found = anki_ops.field_values(col, [note_id], "Front", "Back")
        assert [*found] == [tuple(texts)]
        found = anki_ops.texts_by_field(["Front", "Back"], stored)
        assert [*found.values()] == texts

    def test_whether_all_notes_of_a_type_are_in_some_decks(self, col, add_basic):
        note = add_basic("A")
        a, b = col.decks.id("A"), col.decks.id("B")
        unused = col.models.by_name("Cloze")["id"]

        assert anki_ops.hold_all_notes_of(col, [a, b], note.mid)
        assert not anki_ops.hold_all_notes_of(col, [b], note.mid)
        assert anki_ops.hold_all_notes_of(col, [b], unused)

    def test_the_decks_of_a_note_type(self, col, add_basic, filtered):
        note_type_id = [add_basic(name) for name in "AAB"][0].mid
        filtered("Cram", "deck:A")
        unused = col.models.by_name("Cloze")["id"]

        counts = {col.decks.id("A"): 2, col.decks.id("B"): 1}
        assert anki_ops.card_counts(col, [note_type_id, unused]) == counts
        assert anki_ops.card_counts(col, [unused]) == {}
        assert anki_ops.card_counts(col, []) == {}

    def test_the_note_types_of_each_deck(self, col, add_basic, filtered):
        assert anki_ops.note_counts_by_deck(col) == {}
        basic = [add_basic(name) for name in "AAB"][0].mid
        two_cards = col.new_note(col.models.by_name("Cloze"))
        two_cards["Text"] = "{{c1::one}} {{c2::two}}"
        col.add_note(two_cards, col.decks.id("A"))
        filtered("Cram", "deck:A")

        assert anki_ops.note_counts_by_deck(col) == {
            col.decks.id("A"): {basic: 2, two_cards.mid: 1},
            col.decks.id("B"): {basic: 1},
        }

    def test_the_notes_of_each_deck(self, col, add_basic, filtered):
        """A note is only in one of them, wherever its other cards are."""
        first, second, third = (add_basic(name) for name in "AAB")
        two_cards = col.new_note(col.models.by_name("Cloze"))
        two_cards["Text"] = "{{c1::one}} {{c2::two}}"
        col.add_note(two_cards, col.decks.id("B"))
        col.set_deck([two_cards.cards()[0].id], col.decks.id("A"))
        filtered("Cram", "deck:A")
        a, b = col.decks.id("A"), col.decks.id("B")

        assert anki_ops.notes_by_deck(col, [first.mid]) == {
            (first.mid, a): {first.id, second.id},
            (first.mid, b): {third.id},
        }
        assert anki_ops.notes_by_deck(col, [first.mid, two_cards.mid]) == {
            (first.mid, a): {first.id, second.id},
            (first.mid, b): {third.id},
            (two_cards.mid, a): {two_cards.id},
        }
        assert anki_ops.notes_by_deck(col, []) == {}


@pytest.mark.parametrize(
    ("kind", "is_forced"), [("card", True), ("note", True), ("deck", False)]
)
def test_what_ankiweb_cannot_merge(col, add_basic, kind, is_forced):
    """Something that Anki remembers as deleted exists again."""
    note = add_basic("Deck")
    [card] = note.cards()
    ids = {"card": card.id, "note": note.id, "deck": card.did}
    col.db.execute("update col set scm = 0, ls = 1")  # It was synchronized before.

    anki_ops.force_one_way_sync_if_restored(col)
    assert not col.schema_changed()

    col.db.execute(
        "insert into graves (usn, oid, type) values (0, ?, ?)",
        ids[kind],
        [*ids].index(kind),
    )
    anki_ops.force_one_way_sync_if_restored(col)
    assert col.schema_changed() == is_forced


def test_note_types_of_the_add_on(col):
    created = note_types.create_model(col, "Sheets2Anki - X - Cloze", "Cloze")
    col.models.add_dict(
        {**col.models.by_name("Basic"), "id": 0, "name": "Sheets2AnkiX"}
    )

    assert anki_ops.add_on_note_type_ids(col) == {created["id"]}
