"""
A restore has put the deck in a backup next to the present one of a spreadsheet, because
both have different questions. Each synchronization goes on with the one whose questions are
in the spreadsheet then.
"""

import pytest
from anki.collection import Collection

from src import anki_ops
from src import backup_decks
from src import backup_system as bs
from src import config_manager as cm
from src import deck_manager
from src import paths
from src.decks import ensure_local_deck
from src.decks import own_area
from src.note_type_marks import Marks
from src.sync import syncDecks
from tests import tabs
from tests.tabs import rows
from tests.tabs import sync

pytestmark = pytest.mark.integration

FIRST, SECOND = "Sheets2Anki::Biology", "Sheets2Anki::Biology_2"
HAS_OTHERS = "But you already have notes with these, in another deck."


@pytest.fixture
def publish(web):
    """
    Puts questions into the only tab, and returns its link: that of the button "Share", or
    the one that names the tab.
    """

    def put(questions, gid=None, **options):
        links = {
            g: tabs.publish(web, "S1", questions, gid=g, **options) for g in (None, "0")
        }
        return links[gid]

    return put


@pytest.fixture
def replace(col, publish, add_deck, students, study_new, dialogs, folder, tmp_path):
    """
    Creates a backup, and goes on with the rows of another unit. Nothing in Anki tells that
    both have been in the same tab.
    """

    def go_on(
        first, second, gid=None, by_hand=False, other_link=False, kept=None, **options
    ):
        """
        Args:
            kept: Questions of still older rows. The user has refused to delete their notes.
        """
        students("Ana", "Bia")
        cm.set_auto_backup_config(enabled=False)
        if kept:
            add_deck(publish(kept, gid, **options))
            assert sync() == {"created": len(kept)}
            study_new(20)
            if not gid:
                dialogs.answer(True)  # It is the right tab.
        link = publish(first, gid, **options)
        if not kept:
            add_deck(link)
        assert sync() == {"created": len(first)}
        study_new(30)
        bs.create_backup(tmp_path / "b.zip", with_deck=True)
        if by_hand:
            # Both have the same note types then.
            anki_ops.remove_decks(col, own_area(col, "S1"))
        else:
            deck_manager._disconnect(link, delete_local_data=True)
        if other_link:
            gid = None if gid else "0"
        link = publish(second, gid, **options)
        if not by_hand:
            add_deck(link)
        assert sync() == {"created": len(second)}
        study_new(40)

    return go_on


@pytest.fixture
def restore(replace, tmp_path):
    """Restores the backup of the first unit, after the rows were replaced."""

    def put_back(*questions, **options):
        replace(*questions, **options)
        restored = bs.restore_backup(tmp_path / "b.zip")
        assert restored.separate_decks == ("Biology",)
        assert connected_deck() == SECOND
        return restored

    return put_back


@pytest.fixture
def move_all(col):
    """Moves the cards with some questions to one deck."""

    def move(questions, deck_name):
        ids = (i for text in questions for i in col.find_cards(f'"QUESTION:{text}"'))
        col.set_deck([*ids], col.decks.id(deck_name))

    return move


def connected_deck(deck_key="S1"):
    """Returns the name of the deck that a spreadsheet goes on with."""
    return cm.get_remote_decks()[deck_key]["local_deck_name"]


def intervals_in(col, deck_name):
    """Yields the questions of the add-on's notes in a deck, each with its interval."""
    for note_id in col.find_notes(f'"deck:{deck_name}" "note:Sheets2Anki - *"'):
        note = col.get_note(note_id)
        yield note["QUESTION"], note.cards()[0].ivl


def places(col):
    """Returns the interval and the deck of each question."""
    return {
        note["QUESTION"]: (card.ivl, col.decks.name(card.did))
        for note in map(col.get_note, col.find_notes(""))
        for card in note.cards()
    }


def history(first, second):
    """Returns the intervals of the questions of both units."""
    return dict.fromkeys(first.values(), 30) | dict.fromkeys(second.values(), 40)


@pytest.mark.parametrize("by_hand", [False, True])
@pytest.mark.parametrize("gid", [None, "0"])
@pytest.mark.parametrize("count", [12, 5])
def test_the_former_rows_are_back(publish, restore, intervals, by_hand, gid, count):
    """
    The user has put them back into the tab, and then the others again. If there was a
    question, the answer would be "no", and nothing would be synchronized.
    """
    first, second = rows("unit 1", count), rows("unit 2", count)
    restore(first, second, gid=gid, by_hand=by_hand)

    publish(first)
    [result] = syncDecks().deck_results

    # Regression: the notes of the second unit got these questions. With many rows, or the
    # link of the button "Share", there was a question first.
    assert result.stats.unchanged == count
    [warning] = result.stats.warnings
    assert (
        f"more of the questions in '{FIRST}' now than of those in '{SECOND}'" in warning
    )
    assert connected_deck() == FIRST
    assert intervals() == history(first, second)

    first |= {1: "corrected", count + 1: "new"}
    publish(first)
    assert sync() == {"created": 1, "updated": 1, "unchanged": count - 1}
    expected = history(first, second) | {"new": 0}
    assert intervals() == expected
    for questions, name in ((second, SECOND), (first, FIRST), (second, SECOND)):
        publish(questions)
        assert sync() == {"unchanged": len(questions)}
        assert connected_deck() == name
        assert intervals() == expected


@pytest.mark.parametrize("by_hand", [False, True])
@pytest.mark.parametrize("gid", [None, "0"])
@pytest.mark.parametrize("count", [13, 30])
def test_notes_that_the_user_has_kept(publish, restore, intervals, by_hand, gid, count):
    """
    Their rows were gone before the backup already. So they tell nothing about what is in the
    spreadsheet now, although there are more of them than of the others.
    """
    kept = {100 + n: text for n, text in rows("unit 0", count).items()}
    first, second = rows("unit 1"), rows("unit 2")
    restore(first, second, gid=gid, by_hand=by_hand, kept=kept)
    expected = history(first, second) | dict.fromkeys(kept.values(), 20)

    for questions, name in ((first, FIRST), (second, SECOND), (first, FIRST)):
        for corrected in ({n: f"corrected {n}" for n in range(1, 6)}, {}):
            publish(questions | corrected)
            # Regression: it did not go on with the other deck, but asked whether the notes
            # should get these questions.
            assert sync() == {"updated": 5, "unchanged": 7}
        assert connected_deck() == name
        assert intervals() == expected


def test_the_marks_of_the_other_deck(col, restore, remote_deck):
    """
    They would tell other computers to go on with that one. A note type without a note does
    not lead to any deck.
    """
    first = rows("unit 1")
    restore(first, rows("unit 2") | {13: "{{c1::unit 2}}"})
    col.remove_notes(col.find_notes("QUESTION:*c1*"))
    marked = Marks(col).of("S1#").keys()
    [in_use] = {col.get_note(i).mid for i in col.find_notes('"QUESTION:unit 2*"')}
    assert in_use in marked
    assert len(marked) == 2

    table = ([str(i), q, "a", "true", "Ana"] for i, q in first.items())
    _, name, _ = ensure_local_deck(col, "S1", remote_deck(*table))

    assert name == connected_deck() == FIRST
    assert Marks(col).of("S1#").keys() == marked - {in_use}


@pytest.mark.parametrize("count", [12, 5])
@pytest.mark.parametrize("gid", [None, "0"])
def test_the_backup_has_the_other_kind_of_link(
    publish, replace, intervals, tmp_path, gid, count
):
    """Then it is not certain at first that both units come from the same tab."""
    first, second = rows("unit 1", count), rows("unit 2", count)
    replace(first, second, gid=gid, other_link=True)
    restored = bs.restore_backup(tmp_path / "b.zip")
    assert restored.other_links == ("Biology",)
    assert connected_deck() == FIRST

    # Regression: there was a question, or the restored notes got those of the second unit.
    for questions, name in ((second, SECOND), (first, FIRST), (second, SECOND)):
        publish(questions)
        assert sync() == {"unchanged": count}
        assert connected_deck() == name
        assert intervals() == history(first, second)


@pytest.mark.parametrize("gid", [None, "0"])
def test_a_new_connection(publish, restore, add_deck, intervals, gid):
    """
    The rows have changed since then, but nothing was synchronized yet. The window could not
    know which deck they would belong to.
    """
    first, second = rows("unit 1"), rows("unit 2")
    restore(first, second, gid=gid)
    link = publish(second, gid)
    deck_manager._disconnect(link, delete_local_data=True)
    assert add_deck(link) != FIRST

    publish(first)

    # Regression: all notes were created again.
    assert sync() == {"unchanged": 12}
    assert connected_deck() == FIRST
    assert intervals() == dict.fromkeys(first.values(), 30)


def test_the_rows_are_back_before_the_first_synchronization(
    publish, add_deck, students, study_new, intervals
):
    """
    The user has connected the spreadsheet with the other kind of link while there were
    other rows. So this looked like another tab.
    """
    students("Ana")
    cm.set_auto_backup_config(enabled=False)
    link = publish(rows("unit 1"))
    add_deck(link)
    assert sync() == {"created": 12}
    study_new(30)
    deck_manager._disconnect(link, delete_local_data=False)
    assert add_deck(publish(rows("unit 2"), "0")) == SECOND
    publish(rows("unit 1") | {13: "new"})

    [result] = syncDecks().deck_results

    assert result.stats.created == 13
    # Regression: nobody said so.
    [warning] = result.stats.warnings
    assert "12 note(s) were created, although another deck has one" in warning
    assert "These may belong to another spreadsheet or tab" in warning
    assert sorted(intervals(FIRST).values()) == [30] * 12
    assert sync() == {"unchanged": 13}


@pytest.mark.parametrize("by_hand", [False, True])
@pytest.mark.parametrize("gid", [None, "0"])
def test_another_restore(publish, restore, add_deck, intervals, tmp_path, by_hand, gid):
    """
    The settings do not know the notes of the second unit any more, and some rows of the
    first one were deleted. The backup has these, too.
    """
    first, second = rows("unit 1"), rows("unit 2", 9)
    restore(first, second, gid=gid, by_hand=by_hand)
    publish(first)
    assert sync() == {"unchanged": 12}
    link = publish({n: text for n, text in first.items() if n > 3}, gid)
    deck_manager._disconnect(link, delete_local_data=True)
    add_deck(link)
    assert sync() == {"created": 9}

    restored = bs.restore_backup(tmp_path / "b.zip")

    # Regression: those of the second unit with the same IDs were taken for corrected ones,
    # so they were gone, and nobody said so.
    assert (restored.kept_cards, restored.deleted_cards) == (9, 0)
    assert intervals() == history(first, second)


def test_another_spreadsheet(col, web, publish, add_deck, students, tmp_path):
    """Its deck is restored as always: the next synchronization creates its new note again."""
    students("Ana")
    cm.set_auto_backup_config(enabled=False)
    add_deck(publish(rows("unit 1")))
    add_deck(tabs.publish(web, "S2", rows("other", 3), title="Physics"))
    assert sync() == {"created": 15}
    bs.create_backup(tmp_path / "b.zip", with_deck=True)
    anki_ops.remove_decks(col, own_area(col, "S1"))
    publish(rows("unit 2"))
    tabs.publish(web, "S2", rows("other", 4), title="Physics")
    assert sync() == {"created": 12 + 1, "unchanged": 3}

    restored = bs.restore_backup(tmp_path / "b.zip")

    assert restored.separate_decks == ("Biology",)
    assert (restored.kept_cards, restored.deleted_cards) == (12, 1)
    assert sync() == {"created": 1, "unchanged": 12 + 3}


@pytest.mark.parametrize("by_hand", [False, True])
@pytest.mark.parametrize("gid", [None, "0"])
@pytest.mark.parametrize("add_again", [False, True])
@pytest.mark.parametrize("common", [0, 5])
def test_the_user_takes_the_restore_back(
    publish, restore, add_deck, intervals, by_hand, gid, add_again, common
):
    """
    The rows of the first unit are back, maybe with some of the second one. So the
    spreadsheet has gone on with the restored deck. The safety backup has the other one.
    """
    first, second = rows("unit 1", 16), rows("unit 2")
    restored = restore(first, second, gid=gid, by_hand=by_hand)
    link = publish(first, gid)
    if add_again:
        add_deck(link)
    assert sync() == {"unchanged": 16}
    assert connected_deck() == FIRST
    repeated = {n: second[n - 20] for n in range(21, 21 + common)}
    if common:
        publish(first | repeated)
        assert sync() == {"created": common, "unchanged": 16}
    expected = history(first, {}) | dict.fromkeys(repeated.values(), 0)

    again = bs.restore_backup(restored.safety_backup)

    # Regression: the notes in the backup got into this deck, too, and nobody said so. Then
    # the next synchronization deleted those of the first unit with other IDs.
    assert again.separate_decks == ("Biology",)
    assert (again.kept_cards, again.deleted_cards) == (16 + common, 0)
    # The deck of the second unit had this name when the backup was made.
    assert connected_deck() == FIRST
    decks = {FIRST: history({}, second), SECOND: expected}
    assert {name: intervals(name) for name in decks} == decks
    for questions, name in (
        (second, FIRST),
        (first | repeated, SECOND),
        (second, FIRST),
    ):
        publish(questions)
        assert sync() == {"unchanged": len(questions)}
        assert connected_deck() == name
        assert {name: intervals(name) for name in decks} == decks


class TestGoingBack:
    """
    The rows of the first unit are back, so a synchronization has gone on with the restored
    deck. The user restores the backup that it made right before that.
    """

    @staticmethod
    def settings(col):
        """Returns what the settings tell about the notes of each tab."""
        found = {}
        for tab, info in cm.decks_by_tab(cm.get_meta()).items():
            foreign = cm.foreign_notes(info)
            questions = {col.get_note(i)["QUESTION"] for i in foreign}
            found[tab] = info["local_deck_name"], questions, {*info["note_types"]}
        return found

    @pytest.fixture
    def backup(self, col, publish, replace, tmp_path):
        """
        Creates it, and goes on with the other deck.

        Returns:
            Its path, the rows of both units, and what it has.
        """

        def create(**options):
            first, second = rows("unit 1", 16), rows("unit 2")
            replace(first, second, **options)
            bs.restore_backup(tmp_path / "b.zip")
            is_second = connected_deck() == SECOND
            publish(first if is_second else second)
            bs.create_backup(tmp_path / "auto.zip", with_deck=True)
            before = places(col), self.settings(col)
            assert sync() == {"unchanged": 16 if is_second else 12}
            assert connected_deck() == (FIRST if is_second else SECOND)
            col.db.execute("update cards set ivl = 99")
            return tmp_path / "auto.zip", first, second, before

        return create

    @pytest.fixture
    def check(self, col, publish, dialogs):
        """Puts the rows of both units into the tab in turns. Everything stays where it is."""

        def go_on(first, second):
            before, count = places(col), len(dialogs.texts)
            for questions, name in ((first, FIRST), (second, SECOND), (first, FIRST)):
                publish(questions)
                # Regression: if the units had both kinds of links, four were deleted.
                assert sync() == {"unchanged": len(questions)}
                assert connected_deck() == name
                assert places(col) == before
            assert not any("Replace Questions?" in t for t in dialogs.texts[count:])

        return go_on

    @pytest.mark.parametrize("by_hand", [False, True])
    @pytest.mark.parametrize(
        ("deck", "name"),
        [
            (FIRST, FIRST),
            # The user has changed the decks since, or deleted one.
            (FIRST, "Sheets2Anki::Mine"),
            (FIRST, "Mine"),
            (FIRST, f"{SECOND}::Mine"),
            (FIRST, None),
            (SECOND, "Sheets2Anki::Mine"),
            (SECOND, "Mine"),
            (SECOND, f"{FIRST}::Mine"),
            (SECOND, None),
        ],
    )
    def test_everything_is_as_it_was(self, col, backup, check, by_hand, deck, name):
        path, first, second, (before, settings) = backup(by_hand=by_hand)
        deck_id = col.decks.id(deck)
        if name:
            col.decks.rename(deck_id, name)
        else:
            anki_ops.remove_decks(col, anki_ops.deck_tree_ids(col, deck_id))

        restored = bs.restore_backup(path)

        # Regression: if the second deck was gone, the notes of the first unit stayed as they
        # were now, and got a third one.
        assert places(col) == before
        assert self.settings(col) == settings
        assert restored.separate_decks == ()
        assert (restored.kept_cards, restored.deleted_cards) == (0, 0)
        check(first, second)

    @pytest.mark.parametrize("gid", [None, "0"])
    def test_both_kinds_of_links(self, col, backup, check, gid):
        """
        The units had different ones. So the settings had two tabs, and the restore has
        connected that of the first unit again. The next synchronization has made one of them.
        """
        path, first, second, before = backup(gid=gid, other_link=True)
        assert (len(before[1]), len(self.settings(col))) == (2, 1)
        ids = {name: col.decks.id(name) for name in (FIRST, SECOND)}

        restored = bs.restore_backup(path)

        assert (places(col), self.settings(col)) == before
        assert {name: col.decks.id(name) for name in ids} == ids
        assert (restored.kept_cards, restored.deleted_cards) == (0, 0)
        check(first, second)

    @pytest.mark.parametrize("gid", [None, "0"])
    @pytest.mark.parametrize("by_hand", [False, True])
    def test_new_rows_stay(self, col, publish, backup, check, gid, by_hand):
        """The spreadsheet goes on with the other deck, so it would not create them again."""
        path, first, second, (before, _) = backup(gid=gid, by_hand=by_hand)
        first |= {20: "unit 1 new", 21: "unit 1 newer"}
        publish(first)
        assert sync() == {"created": 2, "unchanged": 16}

        restored = bs.restore_backup(path)

        after = places(col)
        # Regression: they were gone.
        new = {text: after.pop(text) for text in ("unit 1 new", "unit 1 newer")}
        assert after == before
        assert {deck.partition("::Ana::")[0] for _, deck in new.values()} == {FIRST}
        assert (restored.kept_cards, restored.deleted_cards) == (2, 0)
        assert restored.separate_decks == ("Biology",)
        check(first, second)

    @pytest.mark.parametrize("deck", [None, "Mine"])
    @pytest.mark.parametrize("by_hand", [False, True])
    @pytest.mark.parametrize("text", ["{} new", "{} {{{{c1::new}}}}"])
    def test_both_units_get_new_rows(
        self, col, publish, backup, check, text, by_hand, deck
    ):
        """
        Those of the first one were there before the restore, perhaps with a note type that
        the backup does not have. The user may have moved their cards. The rows of the
        second one have the same IDs.
        """
        path, first, second, _ = backup(by_hand=by_hand)
        first |= {20: text.format("unit 1"), 21: text.format("another 1")}
        publish(first)
        assert sync() == {"created": 2, "unchanged": 16}
        if deck:
            for number in (20, 21):
                [note_id] = col.find_notes(f"ID:Ana_{number}")
                col.set_deck(col.card_ids_of_note(note_id), col.decks.id(deck))
        bs.restore_backup(path)
        before = places(col)

        second |= {20: text.format("unit 2"), 21: text.format("another 2")}
        publish(second)

        assert sync() == {"created": 2, "unchanged": 12}
        after = places(col)
        new = {after.pop(second[number])[1] for number in (20, 21)}
        assert {name.partition("::Ana::")[0] for name in new} == {SECOND}
        assert after == before
        check(first, second)

    def test_new_rows_of_another_spreadsheet(self, col, web, publish, backup, add_deck):
        """The next synchronization creates them again, as after every restore."""
        path, _, second, _ = backup()
        others = rows("other", 3)
        add_deck(tabs.publish(web, "S2", others, title="Physics"))
        assert sync() == {"created": 3, "unchanged": 16}
        publish(second)
        bs.create_backup(path, with_deck=True)
        before = places(col)
        tabs.publish(web, "S2", others | {4: "other 4"}, title="Physics")
        assert sync() == {"created": 1, "unchanged": 12 + 3}
        assert connected_deck() == SECOND

        restored = bs.restore_backup(path)

        assert connected_deck() == FIRST
        assert places(col) == before
        assert (restored.kept_cards, restored.deleted_cards) == (0, 1)
        assert sync() == {"created": 1, "unchanged": 12 + 3}

    @pytest.mark.parametrize("by_hand", [False, True])
    def test_moved_notes_stay_where_they_are(
        self, col, backup, move_all, check, by_hand
    ):
        """The user has moved some of both units since. They are as they are now."""
        path, first, second, (before, _) = backup(by_hand=by_hand)
        moved = {*first.values()}.union(second.values())
        moved = {text for text in moved if text.endswith(("4", "7"))}
        assert len(moved) == 5
        move_all(moved, "Mine")

        restored = bs.restore_backup(path)

        assert places(col) == before | dict.fromkeys(moved, (99, "Mine"))
        assert (restored.kept_cards, restored.deleted_cards) == (0, 0)
        check(first, second)

    def test_a_failure_after_that(self, col, backup, monkeypatch):
        """It has gone back to the former deck, and set the other one aside."""
        path, *_ = backup()
        before = cm.get_meta(), Marks(col).to_save(), places(col)
        steps, set_aside = [], backup_decks._set_aside

        def fail(col, plan, *args):
            set_aside(col, plan, *args)
            steps.append((bool(plan.aside), connected_deck()))
            raise RuntimeError("something went wrong")

        monkeypatch.setattr(backup_decks, "_set_aside", fail)

        with pytest.raises(RuntimeError, match="something went wrong"):
            bs.restore_backup(path)

        assert steps == [(True, SECOND)]
        assert (cm.get_meta(), Marks(col).to_save(), places(col)) == before


@pytest.mark.parametrize("by_hand", [False, True])
@pytest.mark.parametrize("deck", [FIRST, SECOND])
@pytest.mark.parametrize("name", ["Exam::Unit", "Sheets2Anki::Unit"])
def test_a_backup_has_the_other_deck_too(
    col, publish, restore, tmp_path, by_hand, deck, name
):
    """That is the one with the rows that are not in the spreadsheet at the moment."""
    first, second = rows("unit 1"), rows("unit 2")
    restore(first, second, by_hand=by_hand)
    if deck == SECOND:
        publish(first)
        assert sync() == {"unchanged": 12}
    assert connected_deck() != deck
    col.decks.rename(col.decks.id(deck), name)
    bs.create_backup(tmp_path / "both.zip", with_deck=True)
    before = places(col)
    col.decks.remove([d.id for d in col.decks.all_names_and_ids() if d.id != 1])
    assert places(col) == {}

    bs.restore_backup(tmp_path / "both.zip")

    # Regression: it was only there if the user had left it below "Sheets2Anki".
    assert places(col) == before
    for questions in (first, second, first):
        publish(questions)
        assert sync() == {"unchanged": 12}
        assert places(col) == before


@pytest.mark.parametrize(("gid", "count"), [(None, 3), (None, 9), ("0", 10)])
def test_only_the_last_notes_of_a_unit_are_left(
    col, publish, restore, intervals, move_all, dialogs, gid, count
):
    """
    The user has moved them to a deck of their own, and deleted the others. Its rows are back
    in the spreadsheet. That does not mean that the notes of the present unit have only been
    corrected.
    """
    first, second = rows("unit 1", count + 4), rows("unit 2", count)
    restore(first, second, gid=gid)
    left = {number: text for number, text in first.items() if number > count}
    move_all(left.values(), "Mine")
    col.decks.remove([col.decks.id(FIRST)])
    expected = history(left, second)
    assert intervals() == expected

    publish(first)
    dialogs.answer(False)

    # Regression: they got the questions of the other unit, and nobody asked.
    assert sync() == {}
    assert "Replace Questions?" in dialogs.text
    assert connected_deck() == SECOND
    assert intervals() == expected


@pytest.mark.parametrize("by_hand", [False, True])
def test_both_units_have_other_ids(publish, restore, intervals, by_hand):
    """A question may also be corrected at the same time."""
    first = rows("unit 1")
    second = {100 + number: text for number, text in rows("unit 2", 15).items()}
    restore(first, second, by_hand=by_hand)

    for questions, name in ((first, FIRST), (second, SECOND), (first, FIRST)):
        for corrected in ("corrected", questions[min(questions)]):
            publish(questions | {min(questions): corrected})
            assert sync() == {"updated": 1, "unchanged": len(questions) - 1}
        assert connected_deck() == name
        assert intervals() == history(first, second)


@pytest.mark.parametrize("by_hand", [False, True])
def test_few_of_the_former_rows_are_back(publish, restore, intervals, by_hand):
    """That is no reason to go on with the other deck. But the user should know of it."""
    first = rows("unit 1")
    second = {100 + number: text for number, text in rows("unit 2").items()}
    restore(first, second, by_hand=by_hand)

    publish(second | {number: first[number] for number in (1, 2, 3)})
    [result] = syncDecks().deck_results

    assert (result.stats.created, result.stats.unchanged) == (3, 12)
    [warning] = result.stats.warnings
    assert "3 note(s) were created, although another deck has one" in warning
    assert connected_deck() == SECOND
    assert intervals(f"{FIRST}::*") == dict.fromkeys(first.values(), 30)


@pytest.mark.parametrize("by_hand", [False, True])
@pytest.mark.parametrize(("of_first", "deck"), [(7, FIRST), (6, SECOND)])
def test_some_rows_of_each_unit(
    publish, restore, intervals, dialogs, by_hand, of_first, deck
):
    """They have the same IDs. Most reviews stay with their questions in the fitting deck."""
    first, second = rows("unit 1"), rows("unit 2")
    restore(first, second, by_hand=by_hand)
    mixed = {n: (first if n <= of_first else second)[n] for n in first}
    publish(mixed)
    dialogs.answer(False)

    # Regression: nobody asked about the others.
    assert sync() == {}
    assert HAS_OTHERS in dialogs.text
    assert connected_deck() == deck
    assert intervals() == history(first, second)

    dialogs.answer(True)
    same = max(of_first, 6)
    assert sync() == {"updated": 12 - same, "unchanged": same}
    assert connected_deck() == deck
    assert len(intervals()) == 12 + same
    assert sync() == {"unchanged": 12}


@pytest.mark.parametrize("by_hand", [False, True])
def test_all_rows_of_both_units(publish, restore, intervals, by_hand):
    """
    The present deck stays, although the other one has more of them. All notes go on where
    they are.
    """
    first = rows("unit 1", 15)
    second = {100 + number: text for number, text in rows("unit 2").items()}
    restore(first, second, by_hand=by_hand)

    publish(first | second)
    [result] = syncDecks().deck_results

    assert result.stats.unchanged == 27
    assert result.stats.warnings == []
    publish(first | second | {1: "corrected 1", 101: "corrected 101"})
    assert sync() == {"updated": 2, "unchanged": 25}
    assert connected_deck() == SECOND
    assert (len(intervals(f"{FIRST}::*")), len(intervals(f"{SECOND}::*"))) == (15, 12)


@pytest.mark.parametrize("by_hand", [False, True])
@pytest.mark.parametrize("left", [8, 3])
def test_most_rows_were_corrected(publish, restore, by_hand, left):
    """The present deck stays, unless the other one has more of the rows."""
    first = rows("unit 1", 5)
    second = {100 + number: text for number, text in rows("unit 2", 20).items()}
    restore(first, second, by_hand=by_hand)
    corrected = {number: f"corrected {number}" for number in range(101 + left, 121)}

    publish(second | corrected | {number: first[number] for number in (1, 2, 3)})

    assert sync() == {"updated": 20 - left, "unchanged": left + 3}
    assert connected_deck() == SECOND


def test_only_the_notes_in_the_other_deck_count(col, publish, restore):
    """The user has moved half of the restored ones to a third deck."""
    first = rows("unit 1", 16)
    second = {100 + number: text for number, text in rows("unit 2").items()}
    students = {n: "Bia" if 8 < n <= 16 else "Ana" for n in first | second}
    restore(first, second, students=students)
    col.decks.rename(col.decks.id(f"{FIRST}::Bia"), "Exam::Bia")

    left = {n: first[n] for n in (1, 2, 3, 4, 9, 10, 11, 12)}
    corrected = {number: f"corrected {number}" for number in range(106, 113)}
    publish(left | second | corrected, students=students)

    # Together, there are more than those five of the present deck.
    assert sync() == {"updated": 7, "unchanged": 5 + 8}
    assert connected_deck() == SECOND


def test_all_rows_of_both_units_on_another_computer(publish, restore, intervals):
    """
    Its settings know a deck that does not exist any more, and nothing of the restore. It goes
    on with the same one, although the other one has more cards.
    """
    first = rows("unit 1", 15)
    second = {100 + number: text for number, text in rows("unit 2").items()}
    restore(first, second)
    cm.update_deck_info("S1", local_deck_id=1234, unclear_notes={})

    publish(first | second)

    assert sync() == {"unchanged": 27}
    assert connected_deck() == SECOND
    assert intervals() == history(first, second)


@pytest.mark.parametrize("gid", [None, "0"])
@pytest.mark.parametrize("count", [12, 5])
def test_the_other_computer_was_ahead(
    mw,
    publish,
    add_deck,
    students,
    study_new,
    intervals,
    monkeypatch,
    tmp_path,
    gid,
    count,
):
    """
    The user carries backups from one computer to the other, instead of AnkiWeb. So the
    present deck is outdated, not the one in the backup.
    """

    def synchronize(questions):
        students("Ana")
        cm.set_auto_backup_config(enabled=False)
        add_deck(publish(questions, gid))
        assert sync() == {"created": count}

    first, second = rows("unit 1", count), rows("unit 2", count)
    synchronize(first)
    study_new(30)
    there = Collection(str(tmp_path / "there.anki2"))
    with monkeypatch.context() as patch:
        patch.setattr(mw, "col", there)
        patch.setattr(paths, "addon_dir", lambda: str(tmp_path))
        synchronize(second)
        there.db.execute("update cards set ivl = 40")
        bs.create_backup(tmp_path / "b.zip", with_deck=True)
    there.close()
    restored = bs.restore_backup(tmp_path / "b.zip")
    assert restored.separate_decks == ("Biology",)

    assert sync() == {"unchanged": count}

    # Regression: the notes of the first unit got these questions.
    assert intervals() == history(first, second)
    assert intervals(connected_deck()) == dict.fromkeys(second.values(), 40)


def test_how_many_cards_have_stayed(col, replace, add_basic, tmp_path):
    """Nobody wanted to replace those that the user had moved to another deck."""
    replace(rows("unit 1"), rows("unit 2"))
    col.set_deck(col.find_cards('"QUESTION:unit 2 1"'), col.decks.id("Mine"))
    add_basic(f"{FIRST}::Mine")

    restored = bs.restore_backup(tmp_path / "b.zip")

    assert (restored.kept_cards, restored.deleted_cards) == (12, 0)
    assert col.card_count() == 25


@pytest.mark.parametrize("name", ["Exam", "Sheets2Anki::Exam"])
@pytest.mark.parametrize("by_hand", [False, True])
def test_subdecks_that_the_user_moved(
    col, publish, restore, intervals, dialogs, by_hand, name
):
    """
    They are part of the present deck, although they have the only questions that are still in
    the spreadsheet. So it does not go on with the one they are in.
    """
    students = {number: "Ana" if number < 9 else "Bia" for number in range(1, 13)}
    second = rows("unit 2")
    restore(rows("unit 1"), second, by_hand=by_hand, students=students)
    col.decks.rename(col.decks.id(f"{SECOND}::Ana"), f"{name}::Ana")
    of_ana = {number: second[number] for number in range(1, 9)}

    publish({**rows("unit 3"), **of_ana}, students=students)
    dialogs.answer(True)
    sync()

    assert connected_deck() == SECOND
    assert intervals(name) == dict.fromkeys(of_ana.values(), 40)
    assert {*intervals(SECOND)} == {f"unit 3 {number}" for number in range(9, 13)}


@pytest.mark.parametrize("by_hand", [False, True])
def test_the_user_renamed_the_restored_deck(col, publish, restore, intervals, by_hand):
    first, second = rows("unit 1"), rows("unit 2")
    restore(first, second, by_hand=by_hand)
    col.decks.rename(col.decks.id(FIRST), "Exam::Unit 1")

    publish(first)

    assert sync() == {"unchanged": 12}
    assert connected_deck() == "Exam::Unit 1"
    assert intervals() == history(first, second)


@pytest.mark.parametrize("by_hand", [False, True])
@pytest.mark.parametrize("count", [12, 5])
@pytest.mark.parametrize("renamed", [FIRST, SECOND])
@pytest.mark.parametrize("subdeck", ["", "::Mine"])
def test_a_card_of_the_user_in_a_renamed_deck(
    col, publish, restore, intervals, add_basic, by_hand, count, renamed, subdeck
):
    """
    The spreadsheet may also have another title now. All decks below "Sheets2Anki" are those
    of the add-on.
    """
    first, second = rows("unit 1", count), rows("unit 2", count)
    restore(first, second, gid="0", by_hand=by_hand)
    names = {FIRST: FIRST, SECOND: SECOND, renamed: "Sheets2Anki::Last year"}
    col.decks.rename(col.decks.id(renamed), names[renamed])
    mine = add_basic(names[renamed] + subdeck)

    for questions, deck in ((first, FIRST), (second, SECOND), (first, FIRST)):
        publish(questions)
        # Regression: there was a question, or a few notes got those of the others.
        assert sync() == {"unchanged": count}
        assert connected_deck() == names[deck]
        found = {q: i for name in names.values() for q, i in intervals_in(col, name)}
        assert found == history(first, second)

    assert col.get_note(mine.id)["Front"] == "mine"


@pytest.mark.parametrize("by_hand", [False, True])
@pytest.mark.parametrize("count", [12, 5])
@pytest.mark.parametrize("name", ["School::Ana", "School::Biology::Ana"])
def test_a_card_of_the_user_next_to_the_subdecks(
    col, publish, restore, dialogs, move_all, add_basic, by_hand, count, name
):
    """
    The deck is not below "Sheets2Anki". So it may be one of their own, to which they have
    moved the subdecks. Then it is not for the add-on to use it.
    """
    first, second = rows("unit 1", count), rows("unit 2", count)
    restore(first, second, gid="0", by_hand=by_hand)
    col.decks.rename(col.decks.id(f"{FIRST}::Ana"), name)
    add_basic(name.removesuffix("::Ana"))
    publish(first)
    dialogs.answer(False)

    # Regression: a few notes got the questions of the others, and nobody asked.
    assert sync() == {}
    assert HAS_OTHERS in dialogs.text
    assert connected_deck() == SECOND

    # The user does what the window says.
    move_all(second.values(), "Mine")
    for questions in (first, second, first):
        publish(questions)
        assert sync() == {"unchanged": count}
        assert dict(intervals_in(col, "*")) == history(first, second)


@pytest.mark.parametrize("by_hand", [False, True])
@pytest.mark.parametrize("count", [20, 12, 9])
@pytest.mark.parametrize(
    ("moved", "name", "expected"),
    [
        (FIRST, f"{SECOND}::Unit 1", f"{SECOND}::Unit 1"),
        (SECOND, f"{FIRST}::Unit 2", FIRST),
    ],
)
def test_one_deck_is_inside_of_the_other(
    col, publish, restore, intervals, by_hand, count, moved, name, expected
):
    """The user has moved it there. Its cards stay as they are, too."""
    first, second = rows("unit 1"), rows("unit 2", count)
    restore(first, second, by_hand=by_hand)
    col.decks.rename(col.decks.id(moved), name)

    for questions in (first, second, first):
        publish(questions)
        # Regression: those without a row were deleted, if they were only a few.
        assert sync() == {"unchanged": len(questions)}
        assert intervals() == history(first, second)

    assert connected_deck() == expected


@pytest.mark.parametrize("by_hand", [False, True])
@pytest.mark.parametrize("count", [20, 12, 9])
def test_all_cards_are_in_one_deck(
    publish, restore, intervals, move_all, by_hand, count
):
    """The user has moved them there."""
    first, second = rows("unit 1"), rows("unit 2", count)
    restore(first, second, by_hand=by_hand)
    level = "::".join(f"[MISSING_{n}]" for n in ("IMPORTANCE", "TOPIC", "SUBTOPIC"))
    move_all(first.values(), f"{SECOND}::Ana::{level}::[MISSING_CONCEPT]")

    for questions in (first, second, first):
        publish(questions)
        assert sync() == {"unchanged": len(questions)}
        assert intervals() == history(first, second)

    assert connected_deck() == SECOND


def test_some_cards_are_in_the_other_deck(publish, restore, intervals, move_all):
    """The user has moved them there, although their rows are not those of that deck."""
    first, second = rows("unit 1"), rows("unit 2", 20)
    restore(first, second)
    level = "::".join(f"[MISSING_{n}]" for n in ("IMPORTANCE", "TOPIC", "SUBTOPIC"))
    moved = [second[number] for number in (1, 2, 18, 19, 20)]
    move_all(moved, f"{FIRST}::Ana::{level}::[MISSING_CONCEPT]")

    for questions, name in ((first, FIRST), (second, SECOND), (first, FIRST)):
        publish(questions)
        assert sync() == {"unchanged": len(questions)}
        assert connected_deck() == name
        assert intervals() == history(first, second)


@pytest.mark.parametrize("by_hand", [False, True])
def test_a_new_row_with_the_id_of_the_other_unit(publish, restore, intervals, by_hand):
    """The first unit had no row of this student. That note is not one the user moved."""
    first, second = rows("unit 1", 8), rows("unit 2", 12)
    students = {number: "Ana" if number < 9 else "Bia" for number in range(1, 13)}
    restore(first, second, by_hand=by_hand, students=students)

    publish(first | {9: "new"}, students=students)

    assert sync() == {"created": 1, "unchanged": 8}
    assert connected_deck() == FIRST
    assert intervals() == history(first, second) | {"new": 0}


@pytest.mark.parametrize("by_hand", [False, True])
def test_the_user_deletes_the_deck_it_goes_on_with(
    col, publish, restore, intervals, by_hand
):
    """The former ones are not those of the spreadsheet any more, so it is made anew."""
    first, second = rows("unit 1"), rows("unit 2")
    restore(first, second, by_hand=by_hand)
    of_another_profile = 1234
    others = [col.decks.id("Sheets2Anki::Former"), of_another_profile]
    cm.update_deck_info("S1", other_deck_ids=others)
    publish(first)
    assert sync() == {"unchanged": 12}
    assert cm.get_remote_decks()["S1"]["other_deck_ids"] == [of_another_profile]

    anki_ops.remove_decks(col, own_area(col, "S1"))

    assert sync() == {"created": 12}
    assert connected_deck() == FIRST
    assert intervals() == history(first, second) | dict.fromkeys(first.values(), 0)


@pytest.mark.parametrize("by_hand", [False, True])
def test_another_spreadsheet_has_the_restored_deck(
    web, publish, restore, add_deck, intervals, dialogs, by_hand
):
    """It has not been synchronized yet. So nothing in Anki tells that the deck is taken."""
    first, second = rows("unit 1"), rows("unit 2")
    restore(first, second, by_hand=by_hand)
    assert add_deck(tabs.publish(web, "S2", first, title="Copy")) == FIRST

    publish(first)
    dialogs.answer(False)

    assert sync() == {"updated": 12}
    assert "Replace Questions?" in dialogs.text or "Right Tab?" in dialogs.text
    assert (connected_deck("S1"), connected_deck("S2")) == (SECOND, FIRST)
    assert intervals() == history(first, second)


@pytest.mark.parametrize("by_hand", [False, True])
@pytest.mark.parametrize("has_moved_notes", [False, True])
def test_the_user_deletes_the_present_deck(
    col, publish, restore, intervals, move_all, by_hand, has_moved_notes
):
    """The name of the other one does not tell what it is, because they have renamed it."""
    first, second = rows("unit 1"), rows("unit 2")
    restore(first, second, by_hand=by_hand)
    moved = [second[number] for number in (1, 2, 3)] if has_moved_notes else []
    move_all(moved, "Mine")
    anki_ops.remove_decks(col, own_area(col, "S1"))
    col.decks.rename(col.decks.id(FIRST), "Exam::Unit 1")

    publish(first)

    # Regression: all notes were made anew, because the deleted ones had other note types.
    assert sync() == {"unchanged": 12}
    assert connected_deck() == "Exam::Unit 1"
    assert intervals() == history(first, {text: text for text in moved})


def test_the_user_has_moved_all_notes(col, publish, restore, intervals, move_all):
    """They go on where they are, and the empty deck is not replaced by the other one."""
    first, second = rows("unit 1"), rows("unit 2")
    restore(first, second)
    move_all(second.values(), "Mine")
    anki_ops.remove_decks(col, own_area(col, "S1"))

    assert sync() == {"unchanged": 12}
    assert connected_deck() == SECOND
    assert intervals() == history(first, second)

    publish(first)

    assert sync() == {"unchanged": 12}
    assert connected_deck() == FIRST
    assert intervals() == history(first, second)


@pytest.mark.parametrize("keeps_first", [False, True])
def test_rows_of_neither_unit(
    publish, restore, intervals, dialogs, move_all, keeps_first
):
    """
    The user is asked, as always. Those of the first one may still be there, too, but
    switched off, and the user has moved its notes to a deck of their own.
    """
    first, second = rows("unit 1"), rows("unit 2")
    restore(first, second)
    if keeps_first:
        move_all(first.values(), "Mine")

    publish(
        rows("unit 3") | {1: first[1], 2: first[2]},
        switched_off=first if keeps_first else (),
    )
    dialogs.answer(False)

    assert sync() == {}
    assert "Replace Questions?" in dialogs.text or "Right Tab?" in dialogs.text
    # Only the notes for the first two rows are there. That is no reason to look for others.
    assert "in another deck" not in dialogs.text
    assert connected_deck() == SECOND
    assert intervals() == history(first, second)


@pytest.mark.parametrize("by_hand", [False, True])
@pytest.mark.parametrize(
    ("sheet_id", "gid", "title"),
    [("S1", "7", "Biology"), ("S1", "7", "Unit 1"), ("S2", None, "Copy of Biology")],
)
@pytest.mark.parametrize("corrected", [0, 5])
def test_the_former_rows_are_elsewhere(
    web,
    publish,
    restore,
    add_deck,
    intervals,
    by_hand,
    sheet_id,
    gid,
    title,
    corrected,
):
    """
    As the window advises after a restore, the user adds the tab, or the copy of the
    spreadsheet, that has the questions in the backup.
    """
    first, second = rows("unit 1"), rows("unit 2")
    restore(first, second, by_hand=by_hand)
    cm.disconnect_deck(web.url("S1"))
    first |= {number: f"corrected {number}" for number in range(1, corrected + 1)}

    link = tabs.publish(web, sheet_id, first, title=title, gid=gid)

    # Regression: they started from zero, because nothing but their questions tells that
    # these are the same ones.
    assert add_deck(link) == FIRST
    changes = sync()
    assert changes.get("created", 0) == changes.get("deleted", 0) == 0
    assert intervals() == history(first, second)
    assert sync() == {"unchanged": 12}


@pytest.mark.parametrize("by_hand", [False, True])
def test_few_of_the_former_rows_are_elsewhere(
    col, web, restore, add_deck, intervals, by_hand
):
    """Then the notes may be from something else. But the user should know of them."""
    first, second = rows("unit 1"), rows("unit 2")
    restore(first, second, by_hand=by_hand)
    questions = {**rows("exam"), **{number: first[number] for number in (1, 2, 3)}}
    # One that is gone since then does not matter.
    col.remove_notes(col.find_notes(f'"QUESTION:{first.pop(12)}"'))
    add_deck(tabs.publish(web, "S2", questions, title="Exam"))

    [_, result] = syncDecks().deck_results

    assert result.stats.created == 12
    # Regression: nobody said so.
    [warning] = result.stats.warnings
    assert "3 note(s) were created, although another deck has one" in warning
    assert history(first, second).items() <= intervals("Sheets2Anki::Biology*").items()


@pytest.mark.parametrize("gid", [None, "0"])
class TestCardsThatWereElsewhere:
    """
    When the backup was made, the user had some cards of the spreadsheet in a deck of their
    own. Then its deck got lost, and a synchronization has created the others again. The deck
    where they are now is no other one than that in the backup.
    """

    @pytest.fixture
    def prepare(self, col, publish, add_deck, students, study_new, tmp_path):
        """Returns a function that restores the backup and checks that all is as before."""

        def cards():
            notes = [*map(col.get_note, col.find_notes(""))]
            found = {
                note["ID"]: (card.ivl, col.decks.name(card.did))
                for note in notes
                for card in note.cards()
            }
            assert len(found) == len(notes)
            return found

        def begin(gid, move, names="Ana"):
            students("Ana", "Bia")
            cm.set_auto_backup_config(enabled=False)
            questions = rows("question")
            link = publish(questions, gid, students=names)
            add_deck(link)
            assert sync() == {"created": 12}
            study_new(20)
            move()
            before = cards()
            bs.create_backup(tmp_path / "b.zip", with_deck=True)

            def check(deleted=0):
                restored = bs.restore_backup(tmp_path / "b.zip")

                # Regression: the cards that the synchronization has created stayed, in a
                # deck next to the restored one. So there were two for each row.
                assert (restored.kept_cards, restored.deleted_cards) == (0, deleted)
                assert restored.separate_decks == ()
                assert cards() == before and connected_deck() == FIRST
                publish(questions, gid, students=names)
                assert sync() == {"unchanged": 12}

            return link, check

        return begin

    @pytest.mark.parametrize("by_hand", [False, True])
    def test_a_student_in_a_deck_of_the_user(
        self, col, prepare, add_deck, gid, by_hand
    ):
        """The synchronization goes on with this deck. It has the only notes of the rows."""
        names = {number: "Ana" if number < 7 else "Bia" for number in range(1, 13)}
        ids = col.decks.id

        def move():
            col.decks.reparent([ids(f"{FIRST}::Ana")], ids("My studies"))

        link, check = prepare(gid, move, names)
        if by_hand:
            col.decks.remove([ids(FIRST)])
        else:
            deck_manager._disconnect(link, delete_local_data=True)
            add_deck(link)
        assert sync() == {"created": 6, "unchanged": 6}
        assert connected_deck() == "My studies"

        check()

    @pytest.mark.parametrize("count", [1, 6, 11])
    def test_the_user_has_moved_them_back(self, col, prepare, move_all, gid, count):
        questions = [*rows("question").values()][:count]
        _, check = prepare(gid, lambda: move_all(questions, "Difficult"))
        [deck_id] = {card.did for card in _cards(col, "question 12")}
        name = col.decks.name(deck_id)
        anki_ops.remove_decks(col, anki_ops.deck_tree_ids(col, col.decks.id(FIRST)))
        assert sync() == {"created": 12 - count, "unchanged": count}
        move_all(questions, name)

        check()

    @pytest.mark.parametrize("new", [0, 2, 12])
    def test_all_of_them(self, col, publish, prepare, study_new, gid, new):
        """The deck of the add-on was empty, so the user has deleted it."""
        ids = col.decks.id
        _, check = prepare(
            gid, lambda: col.decks.reparent([ids(f"{FIRST}::Ana")], ids("My studies"))
        )
        col.decks.remove([ids(FIRST)])
        publish(rows("question", 12 + new), gid)
        assert sync().get("created", 0) == new
        assert connected_deck() == "My studies"
        study_new(30)

        # Regression: the window said that the backup has other questions.
        check(deleted=new)


def _cards(col, question):
    return map(col.get_card, col.find_cards(f'"QUESTION:{question}"'))
