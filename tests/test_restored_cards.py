"""What a full restore finds out about single cards, before and after the import."""

import contextlib
import dataclasses
import itertools
import types

import pytest

from src import backup_decks
from src import config_manager as cm
from src import naming
from src.backup_import import Imported
from src.backup_import import Twin
from src.note_type_marks import Marks
from src.note_type_marks import put_mark
from src.note_type_marks import read_marks
from src.note_types import create_model
from src.remote_deck import comparable
from src.templates_and_definitions import KEPT_TAG
from tests.backups import ROW

pytestmark = pytest.mark.integration


@pytest.fixture
def deck(connect, students, study, folder):
    """A synchronized deck with a studied card."""
    students("Ana")
    connected = connect()
    connected.sync(ROW, ("2", "Q2?", "A2!", "true", "Ana"))
    study(connected.notes()["Ana_1"], interval=30, reviews=7)
    return connected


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
    deck_id=0,
    student="Ana",
):
    """A card the add-on made from a row, as a restore sees it."""
    note = {"ID": f"{student}_{row}", "QUESTION": question, **dict(texts)}
    return backup_decks._Card(
        origin=backup_decks._Origin(tab, f"{student}_{row}", number),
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
        deck_id=deck_id,
    )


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

    def test_the_question_was_corrected_since(self, deck, lost):
        """If it is not certain where a card is from, it may be another one."""
        both, same = deck.notes().values(), self.card(question="Q2?", row=2)
        assert lost(self.card(question="other"), same, restored=both) == set()
        uncertain = self.card(question="other", is_certain=False)
        assert lost(uncertain, same, restored=both) == {1}
        assert lost(self.card(is_certain=False)) == set()

    def test_the_rows_were_replaced_since(self, lost):
        """The user is told how many of the new cards are deleted. The others stay."""
        same, *others = (self.card(question=text) for text in ("Q?", "other", "more"))
        # Regression: the card in the backup counted as an older version of this one.
        assert lost(others[0], new=[1]) == {1}
        assert lost(others[0], later=[1]) == {1}
        assert lost(others[0]) == {1}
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
        # One in another deck may be from rows that the tab had before.
        cards = (same, corrected, another._replace(is_at_home=False))
        assert lost(*cards, later=[1, 2, 3], restored=both) == {3}
        others = (self.card(question="better"), self.card(question="Q2?", row=2))
        assert lost(*others, later=[1, 2]) == {1, 2}

    def test_the_one_with_the_same_question_is_the_same(self, col, deck, note, lost):
        """The backup has two cards that were made from this row."""
        copy = col.new_note(note.note_type())
        copy.fields = [*note.fields]
        copy["QUESTION"] = "another"
        col.add_note(copy, note.cards()[0].did)
        both = (note, copy, deck.notes()["Ana_2"])
        same = self.card(question="Q2?", row=2)

        for question, rest in (("Q?", "another"), ("another", "Q?")):
            certain = self.card(question=question)
            uncertain = self.card(question=rest, is_certain=False)
            assert lost(certain, uncertain, restored=both) == set()
            assert lost(certain, certain, uncertain, restored=both) == {3}
            # That one comes first, although it is the later one.
            corrected = self.card(question="corrected")
            assert lost(corrected, uncertain, same, restored=both) == set()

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
            ("S1#", "S1#0", {}, True),
            ("S1#0", "S1#", {}, True),
            ("S1#7", "S1#0", {}, False),
            ("S1#", "S2#0", {}, False),
            # The backup knows this one, too.
            ("S1#", "S1#0", {"S1#0": 6}, False),
            # Regression: it had no deck then, but this did not count.
            ("S1#", "S1#0", {"S1#0": None}, True),
        ],
    )
    @pytest.mark.parametrize("has_deck", [False, True])
    def test_tabs_that_may_be_the_same(
        self, col, deck, old, new, others, is_alike, has_deck
    ):
        def settings(decks):
            entries = {
                tab: {"sheet_gid": tab.partition("#")[2] or None, "local_deck_id": i}
                for tab, i in decks.items()
            }
            return cm.complete_meta({"decks": {}, "disconnected_decks": entries})

        note = deck.notes()["Ana_1"]
        cm.save_meta(settings({new: 6}))
        cards = {1: made_card(new, note_id=note.id)}

        found = backup_decks._look_alikes(
            col, {old: [5] if has_deck else []}, cards, settings({old: 5} | others)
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
        plan = types.SimpleNamespace(look_alikes=alike, other_decks_in_use={})
        found, in_package = {"SHEET1#": deck.deck_id}, {*col.find_notes("")}

        expected = pytest.raises(backup_decks._SameTab)
        with expected if is_same else contextlib.nullcontext():
            backup_decks._compare_with_backup(
                col, plan, cm.complete_meta({}), found, in_package
            )

    def test_only_the_notes_in_the_backup_tell_it(self, col, connect, students):
        """Two others have stayed in the deck. They have the present questions."""
        students("Ana")
        deck = connect()
        deck.sync(*((n, f"Q{n}", "", "true", "Ana") for n in "1234"))
        content = {(f"Ana_{n}", f"Q{n}") for n in "12"}
        plan = types.SimpleNamespace(
            look_alikes={("SHEET1#", "SHEET1#0"): content}, other_decks_in_use={}
        )
        notes = deck.notes()
        arguments = col, plan, cm.complete_meta({}), {"SHEET1#": deck.deck_id}

        backup_decks._compare_with_backup(
            *arguments, {notes["Ana_3"].id, notes["Ana_4"].id}
        )
        with pytest.raises(backup_decks._SameTab):
            backup_decks._compare_with_backup(
                *arguments, {notes["Ana_1"].id, notes["Ana_4"].id}
            )

    @pytest.mark.parametrize(
        ("present", "in_both", "restored", "are_others"),
        [
            (3, 0, 12, True),
            (12, 0, 3, True),
            # They are too few to tell something.
            (2, 0, 12, False),
            (12, 0, 2, False),
            # The smaller one may be a part of the other one.
            (30, 2, 21, True),
            (30, 2, 20, False),
            (21, 2, 30, True),
            (20, 2, 30, False),
            # Regression: a single one was enough to delete all cards of a new unit.
            (100, 1, 5, True),
            (4, 1, 4, True),
            (3, 1, 4, False),
        ],
    )
    def test_whether_a_tab_has_other_questions_now(
        self, present, in_both, restored, are_others
    ):
        """The rows may have other IDs, and there may be a note of each row for two."""
        students = ("Ana", "Bia")
        then = {(f"{name}_{n}", f"q{n}") for name in students for n in range(restored)}
        questions = [f"{'q' if n < in_both else 'new '}{n}" for n in range(present)]
        now = [
            made_card("S1#", text, row=n, student=name)
            for name in students
            for n, text in enumerate(questions, 1)
        ]

        assert backup_decks._has_other_notes(now, then, {"guid"}, False) == are_others

    @pytest.mark.parametrize(("in_both", "are_others"), [(1, True), (2, False)])
    def test_whether_a_tab_has_other_notes_now(self, in_both, are_others):
        """All questions are others. But if a backup is from another computer, the user may
        have replaced those of the same notes there."""
        then = {(f"Ana_{n}", f"q{n}") for n in range(11)}
        now = [made_card("S1#", f"new {n}", note_id=n, row=n) for n in range(11)]
        now += [card._replace(guid=f"copy of {card.guid}") for card in now]
        guids = {"guid of another note", *(f"guid {n}" for n in range(in_both))}

        assert backup_decks._has_other_notes(now, then, guids, False) == are_others

    @pytest.mark.parametrize(
        ("present", "in_both", "restored", "are_others"),
        [
            (12, 5, 12, True),
            (12, 6, 12, False),
            (5, 5, 11, True),
            (6, 6, 12, False),
            (11, 5, 5, True),
            (1, 0, 1, True),
            (1, 1, 1, False),
            (2, 0, 0, True),
            (0, 0, 2, False),
        ],
    )
    def test_the_deck_in_the_backup_is_here_too(
        self, present, in_both, restored, are_others
    ):
        """
        So both may stay as they are. Units that share some questions must not get into one
        deck. But two computers may have created the same notes.
        """
        then = {(f"Ana_{n}", f"q{n}") for n in range(restored)}
        questions = [f"{'q' if n < in_both else 'new '}{n}" for n in range(present)]
        now = [made_card("S1#", text, row=n) for n, text in enumerate(questions)]

        assert backup_decks._has_other_notes(now, then, set(), True) == are_others

    @pytest.mark.parametrize(
        ("before", "after", "are_others"),
        [
            ("Where is {}?", "<b>Where is {}?</b>", False),
            ("Where is {}?", '<div class="big">where is {}</div>', False),
            ("Where is {}?", "<P>Where is {}?</P><br />", False),
            ("where is {}", "Where is {}.", False),
            ("Where is {}?", "Where was {}?", True),
            # Regression: only letters and digits counted. But signs may be what tells the
            # units apart, so all cards of the present one were deleted.
            ("{} + 7 = ?", "{} - 7 = ?", True),
            (r"\(x^{}\)", r"\(x_{}\)", True),
            ("x<sup>{}</sup>", "x<sub>{}</sub>", True),
            ("The <u>cat</u> has {}", "The cat <u>has</u> {}", True),
            ("<math><msup>x{}</msup></math>", "<math><msub>x{}</msub></math>", True),
            ("Cross Aa and AA: {}", "Cross aa and aa: {}", True),
            ("\u0915\u093f {}", "\u0915\u0940 {}", True),
            # Only the picture tells what the question is.
            ('What is it? <img src="a{}">', 'What is it? <img src="b{}">', True),
            (
                'What? <svg><path d="M{}"/></svg>',
                'What? <svg><path d="N{}"/></svg>',
                True,
            ),
            (
                'What is it? <img src="a{}">',
                '<b>What is it? <img src="a{}"></b>',
                False,
            ),
        ],
    )
    def test_questions_that_look_different(self, before, after, are_others):
        """No row has exactly the same question. Some are the same nevertheless."""
        then = {(f"Ana_{n}", comparable(before.format(n))) for n in range(20)}
        now, renumbered = (
            [
                made_card("S1#", comparable(after.format(n)), row=n, student=student)
                for n in range(20)
            ]
            for student in ("Ana", "Bia")
        )

        assert backup_decks._has_other_notes(now, then, set(), False) == are_others
        assert backup_decks._has_other_notes(renumbered, then, set(), False)

    def test_questions_with_nothing_but_signs(self):
        first, second = (
            [made_card("S1#", symbol, row=n) for n, symbol in enumerate(symbols)]
            for symbols in (("+", "-", ".", "?"), ("<", "%", "...", "??"))
        )
        then = {card.row for card in first}

        assert backup_decks._has_other_notes(second, then, set(), False)
        assert not backup_decks._has_other_notes(first, then, set(), False)

    def test_which_cards_are_compared(self):
        """Those that tell which rows the tab has now."""
        cards = [
            made_card("S1#", "a", deck_id=5),
            made_card("S1#", "b", deck_id=6),
            made_card("S1#", "kept", tags=[KEPT_TAG], deck_id=5),
            made_card("S1#", "with another note type", is_at_home=False, deck_id=5),
            made_card("S1#", "perhaps", is_certain=False, deck_id=5),
            made_card("S1#", "in another deck", deck_id=7),
            made_card("S2#", "of another one", deck_id=5),
            made_card(None, "unknown", deck_id=5),
        ]
        plan = types.SimpleNamespace(known=dict(enumerate(cards)))

        assert backup_decks._certain_cards(plan, "S1#", {5, 6}) == cards[:2]
        assert backup_decks._certain_cards(plan, "S1#", set()) == []

    def test_going_back_to_the_former_deck(self):
        """What the backup does not have of the present one stays there."""
        cards = [
            made_card("S1#", "in the backup", note_id=1, deck_id=20),
            made_card("S1#", "new", note_id=2, deck_id=20),
            made_card("S1#", "new in a subdeck", note_id=3, deck_id=21),
            made_card("S1#", "new in the former one", note_id=4, deck_id=10),
            made_card("S2#", "new", note_id=5, deck_id=30),
            made_card("S1#", "is not replaced", note_id=6, deck_id=20),
            made_card("S1#", "Q?", note_id=7, deck_id=20, tags=[KEPT_TAG]),
            made_card("S1#", "Q?", note_id=8, deck_id=20),
            made_card("S1#", "Q 2?", note_id=9, deck_id=20, tags=[KEPT_TAG]),
        ]
        former = {"local_deck_id": 10, "local_deck_name": "Former"}
        stored = cm.complete_meta({"decks": {"S1": former}})
        now = {"local_deck_id": 20, "other_deck_ids": [10]}
        present = cm.complete_meta({"decks": {"S1": now}})
        plan = types.SimpleNamespace(
            stored=stored,
            known=dict(enumerate(cards, 1)),
            cards={1, 2, 3, 4, 5, 7, 8, 9},
            local_decks={"S1#": [20, 10]},
            other_decks_in_use={"S1#": {20, 21}},
        )
        start = backup_decks._Start(present, stored, {})

        # A kept note may be a copy of one in the backup. Another one may only have the same
        # question, because units share some.
        rows = {("Ana_1", "Q?")}
        found = backup_decks._OtherDeck(plan, ["S1#"], {"guid 1"}, rows)
        backup_decks._go_back(start, found)

        assert start.kept == backup_decks._Kept(
            {2, 3, 8, 9}, separate={"S1#"}, aside={"S1#": {20, 21}}
        )
        info = present["decks"]["S1"]
        assert (info["local_deck_id"], info["other_deck_ids"]) == (10, [])

    def test_which_notes_are_set_aside(self, col, connect, students):
        """
        Those of the tab, wherever they are, and all in its present deck. But if the backup
        has a note as one of the tab, that is right.
        """
        students("Ana")
        deck = connect("S1")
        deck.sync(*((n, f"Q{n}", "", "true", "Ana") for n in "12345"))
        ids = {key: note.id for key, note in deck.notes().items()}
        made = backup_decks._cards_by_id(col, ("ana_",)).values()
        cards = {card.origin.key: card for card in made}
        [home] = {card.deck_id for card in cards.values()}
        before = [
            cards["Ana_1"],
            cards["Ana_2"]._replace(deck_id=7),
            cards["Ana_3"]._replace(is_certain=False),
            cards["Ana_4"]._replace(is_certain=False, deck_id=7),
            cards["Ana_5"],
        ]
        plan = types.SimpleNamespace(
            aside={"S1#": {home}}, prefixes=("ana_",), known=dict(enumerate(before))
        )

        backup_decks._set_aside(col, plan, cm.get_meta(), {ids["Ana_5"]})

        foreign = {ids[key] for key in ("Ana_1", "Ana_2", "Ana_3")}
        assert cm.foreign_notes(deck.info) == foreign

    @pytest.mark.parametrize(
        ("then", "moved", "expected"),
        [
            ("present", "", None),
            # Regression: this one is still there, but a synchronization has gone on with
            # another one since. A restore put both units into that.
            ("former", "", {"present", "present::Ana"}),
            ("gone", "", {"present", "present::Ana"}),
            # The user has moved one of them into the other one.
            ("former", "former", {"present", "present::Ana"}),
            ("former", "present", {"former::present", "former::present::Ana"}),
        ],
    )
    def test_the_tab_has_another_deck_now(self, col, connect, then, moved, expected):
        ids = {name: int(col.decks.id(name)) for name in ("present", "former")}
        ids["gone"] = 1234
        for name in ids.keys() - {"gone"}:
            col.decks.id(f"{name}::Ana")
        deck = connect("S1")
        cm.set_local_deck(info := deck.info, ids["present"], "present")
        info["other_deck_ids"] = [ids["former"]]
        cm.update_deck_info(deck.key, **info)
        if moved:
            [other] = {"present", "former"} - {moved}
            col.decks.rename(col.decks.get(ids[moved]), f"{other}::{moved}")
        entry = {"local_deck_id": ids[then], "local_deck_name": then}
        stored = cm.complete_meta({"decks": {"S1": entry}})
        local_decks = {"S1#": [ids["present"], ids["former"]]}

        found = backup_decks._other_decks_in_use(col, local_decks, stored)

        names = {tab: {*map(col.decks.name, decks)} for tab, decks in found.items()}
        assert names == ({"S1#": expected} if expected else {})

    @pytest.mark.parametrize(
        ("before", "in_both", "since", "are_most"),
        [(4, 2, 9, True), (5, 2, 9, False), (1, 1, 0, True), (0, 0, 9, False)],
    )
    def test_whether_the_backup_has_the_notes(self, before, in_both, since, are_most):
        """It cannot have those that were created after it."""
        created = 1000
        cards = [
            made_card("S1#", note_id=created * 1000 + n)
            for n in range(1 - before, since + 1)
        ]
        guids = {card.guid for card in cards[:in_both]} | {"another"}

        assert backup_decks._are_among(cards, guids, created) == are_most
        # Older versions did not say when they made a backup.
        same = 2 * in_both >= before + since
        assert backup_decks._are_among(cards, guids, None) == same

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


class TestDecksWithTheSameName:
    """
    Whether a present deck got the notes of another one, only because that has the same name
    in the backup.
    """

    @pytest.fixture
    def place(self, col):
        """Returns the deck where the add-on puts notes, below a local deck."""
        levels = "Ana::Importance::Topic::Subtopic::Concept"
        return lambda name: col.decks.id(f"Sheets2Anki::{name}::{levels}")

    @pytest.mark.parametrize(
        ("before", "gone", "came", "is_mixed"),
        [
            (range(12), [], range(20, 32), True),
            (range(12), [], [], False),
            # It only has what is in the backup now.
            (range(12), range(12), range(20, 32), False),
            (range(40), range(1, 40), {0, *range(50, 61)}, False),
            # Some notes are in both.
            (range(12), [], {0, *range(20, 31)}, True),
            (range(12), [], {0, 1, *range(20, 30)}, False),
            (range(40), [], {0, 1, *range(50, 60)}, False),
            (range(12), [], {0, 1, *range(20, 58)}, False),
        ],
    )
    def test_the_notes_tell_it(self, col, place, before, gone, came, is_mixed):
        """
        Args:
            before: The notes that were in the deck.
            gone: Those of them that did not stay there.
            came: Those that the package has in a deck with its name.
        """
        deck_id, stay = place("Biology"), {*before} - {*gone}
        now = {i: made_card("S1#", note_id=i, deck_id=deck_id) for i in {*came} | stay}
        in_place = [made_card("S1#", note_id=i, deck_id=deck_id) for i in before]
        main = col.decks.id("Sheets2Anki::Biology")
        plan = types.SimpleNamespace(prefixes=("ana_",), in_place={main: in_place})
        twins = {i: Twin(i, set(), deck_id, ("", "")) for i in stay & {*came}}

        mixed = backup_decks._mixed_decks(
            col, plan, now, Imported({*came}, twins, set(), set())
        )

        expected = {main: [now[i] for i in now if i in came]}
        assert mixed == (expected if is_mixed else {})

    def test_the_package_has_the_present_notes_elsewhere(self, col, place):
        """They stay all the same, so they do not tell what came into their deck."""
        deck_id, other = place("Biology"), place("Biology_2")
        now = {i: made_card("S1#", note_id=i, deck_id=deck_id) for i in range(24)}
        main = col.decks.id("Sheets2Anki::Biology")
        in_place = [now[i] for i in range(12)]
        plan = types.SimpleNamespace(prefixes=("ana_",), in_place={main: in_place})
        twins = {i: Twin(i, set(), other, ("", "")) for i in range(12)}

        mixed = backup_decks._mixed_decks(
            col, plan, now, Imported({*now}, twins, set(), set())
        )

        assert mixed == {main: [now[i] for i in range(12, 24)]}

    @pytest.mark.parametrize("has_own_cards", [False, True])
    def test_which_notes_tell_about_a_deck(self, col, place, add_basic, has_own_cards):
        """
        Those that the add-on has put there. It is another matter if a deck is one of the
        user's own.
        """
        names = "Used", "Aside", "No tab"
        used, aside, no_tab = map(place, names)
        mains = [col.decks.id(f"Sheets2Anki::{name}") for name in names]
        users = {mains[0]: "S1#", col.decks.id("Sheets2Anki::Another"): "S2#"}
        cards = [
            made_card("S1#", "a", deck_id=used),
            made_card("S1#", "kept", deck_id=used, tags=[KEPT_TAG]),
            made_card("S2#", "moved", deck_id=used, is_at_home=False),
            made_card("S3#", "has no other deck", deck_id=used, is_at_home=False),
            made_card("S1#", "set aside", deck_id=aside, is_at_home=False),
            made_card("S2#", "moved", deck_id=aside, is_at_home=False),
            made_card(None, "foreign", deck_id=no_tab, is_at_home=False),
            made_card("S1#", "moved", deck_id=no_tab, is_at_home=False),
            made_card("S1#", "elsewhere", deck_id=col.decks.id("Mine")),
        ]
        if has_own_cards:
            for name in names:
                add_basic(f"Sheets2Anki::{name}")

        found = backup_decks._cards_in_place(
            col,
            dict(enumerate(cards)),
            users,
            {aside: "S1#", mains[1]: "S1#"},
            ("ana_",),
        )

        expected = {mains[0]: [cards[0], cards[3]], mains[1]: [cards[4]]}
        assert found == expected | ({} if has_own_cards else {mains[2]: [cards[6]]})

    @pytest.mark.parametrize(
        ("tab", "names", "count", "kept"),
        [
            # The settings in the backup do not know the deck that the tab had.
            ("S1#", {}, 3, "tab"),
            ("S1#", {}, 2, None),  # They are too few to tell something.
            ("S1#", {"S1#": "Another"}, 3, "deck"),
            (None, {}, 1, "deck"),
        ],
    )
    def test_what_is_kept_apart(self, col, tab, names, count, kept):
        users = {5: tab} if tab else {}
        its = [made_card("S1#", f"a{n}", note_id=n) for n in range(count)]
        came = [made_card("S1#", f"b{n}", note_id=20 + n) for n in range(12)]
        plan = types.SimpleNamespace(users=users, in_place={5: its}, names=names)
        found = {None: None, "tab": backup_decks._OtherNotes}
        expected = found.get(kept, backup_decks._NotInBackup)

        with pytest.raises(expected) if kept else contextlib.nullcontext() as raised:
            backup_decks._keep_decks_apart(col, plan, {5: came}, set())

        if kept == "tab":
            assert raised.value.tabs == [tab]
        elif kept:
            assert raised.value.found == backup_decks._Kept(decks={5})

    def test_a_part_of_the_rows_is_the_same(self, col):
        """Then it is the deck of that tab, although most of its rows are others now."""
        its = [made_card("S1#", f"a{n}", note_id=n) for n in range(12)]
        came = [
            *its[:3],
            *(made_card("S1#", f"b{n}", note_id=20 + n) for n in range(9)),
        ]
        plan = types.SimpleNamespace(users={5: "S1#"}, in_place={5: its}, names={})

        backup_decks._keep_decks_apart(col, plan, {5: came}, set())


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
    ("made_for", "tab", "followed", "is_registered", "is_left"),
    [
        ("S1#", "S1#", None, False, False),
        ("S1#0", "S1#0", None, False, False),
        # The spreadsheet has another tab, whose notes may be the ones in the backup.
        ("S1#7", "S1#", None, False, True),
        ("S1#", "S1#0", None, False, True),
        ("S2#", "S1#", None, False, True),
        # Another computer names the tab that the link here leads to, ...
        ("S1#7", "S1#", "7", False, False),
        # ... or did so when the backup was made, but not here.
        ("S1#7", "S1#", None, True, False),
        ("S1#", "S1#0", None, True, False),
    ],
)
def test_marks_that_are_about_other_notes(
    col, made_for, tab, followed, is_registered, is_left
):
    """In the backup, the tab has other notes, so they do not tell which notes are its own."""
    note_type = create_model(col, "Sheets2Anki - Biology - Ana - Basic", naming.BASIC)
    put_mark(col, note_type["id"], made_for, "Ana", naming.BASIC)
    [mark] = read_marks(Marks(col).to_save()).values()
    info = {"sheet_gid": tab.partition("#")[2] or None, "followed_gid": followed}
    present = {"decks": {"S1": info}, "disconnected_decks": {}}
    then = {**info, "note_types": {"5": note_type["name"]} if is_registered else {}}
    stored = {"decks": {"S1": then}, "disconnected_decks": {}}
    cards = {1: made_card(tab), 2: made_card("S9#")._replace(note_type_id=5)}
    plan = types.SimpleNamespace(present=present, known=cards)

    left = backup_decks._without_marks_of({"0": mark, "5": mark}, plan, stored, tab)

    # Its present notes have the first note type, so this one tells nothing in any case.
    assert left == ({"5": mark} if is_left else {})


@pytest.mark.parametrize("numbers", itertools.permutations(range(3)))
def test_the_names_of_decks_that_stay(col, numbers):
    """
    Those whose name a restored deck has get another one, but only these. Regression: Anki
    returns the decks in any order. So the first one sometimes got the name of the second one,
    which then had to have a third name.
    """
    names = ("A", "A_2", "A::x")
    ids = [int(col.decks.id(f"restore {number}")) for number in range(3)]
    parents = (None, None, ids[0])
    displaced = [
        backup_decks._Displaced(ids[n], parents[n], ("A", "A_2", "x")[n], False)
        for n in numbers
    ]
    col.decks.id("A::x")  # the restored ones

    backup_decks._give_names_back(col, displaced)

    assert [*map(col.decks.name, ids)] == ["A_3", "A_2", "A_3::x"]
    assert {*names} < {deck.name for deck in col.decks.all_names_and_ids()}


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
