"""
The only tab of a spreadsheet gets the rows of several units, one after the other. Between
them, the user restores backups. Each unit keeps its notes, and a deck of its own.
"""

import pytest

from src import anki_ops
from src import backup_system as bs
from src import config_manager as cm
from src import deck_manager
from src.decks import own_area
from src.templates_and_definitions import KEPT_TAG
from tests.tabs import rows
from tests.tabs import sync
from tests.test_side_by_side import FIRST
from tests.test_side_by_side import SECOND
from tests.test_side_by_side import connected_deck
from tests.test_side_by_side import intervals_in
from tests.test_side_by_side import places
from tests.test_side_by_side import publish  # noqa: F401
from tests.test_two_computers import use  # noqa: F401

pytestmark = pytest.mark.integration

THIRD = "Sheets2Anki::Biology_3"
BOTH_LINKS = pytest.mark.parametrize("gid", [None, "0"])
# The rows of all units may have the same IDs.
IDS = pytest.mark.parametrize("step", [0, 100])


def units(step):
    """Returns the rows of three units."""
    return [
        {step * unit + n: text for n, text in rows(f"unit {unit}").items()}
        for unit in (1, 2, 3)
    ]


def other_link(gid):
    return None if gid else "0"


def in_decks(col):
    """Returns the interval and the local deck of each question. None is there twice."""
    found = places(col)
    assert len(found) == col.note_count()
    return {q: (ivl, deck.partition("::Ana")[0]) for q, (ivl, deck) in found.items()}


def kept_notes(col):
    return [*col.find_notes(f"tag:{KEPT_TAG}")]


def notes(unit, interval, deck):
    """Returns what ``in_decks`` has for a unit."""
    return dict.fromkeys(unit.values(), (interval, deck))


@pytest.fixture(autouse=True)
def prepared(students):
    students("Ana")
    cm.set_auto_backup_config(enabled=False)


@pytest.fixture
def connect(publish, add_deck, study_new, tmp_path):  # noqa: F811
    """
    Connects the spreadsheet with the rows of a unit, after disconnecting it with the data
    of the former one. Then it creates a backup.
    """

    def go_on(unit, interval, gid=None):
        for link in [
            info["remote_deck_url"] for info in cm.get_remote_decks().values()
        ]:
            deck_manager._disconnect(link, delete_local_data=True)
        add_deck(publish(unit, gid))
        assert sync() == {"created": len(unit)}
        study_new(interval)
        path = tmp_path / f"{interval}.zip"
        bs.create_backup(path, with_deck=True)
        return path

    return go_on


@pytest.fixture
def check(col, publish):  # noqa: F811
    """Puts the rows of all units into the tab in turns. All notes stay as they are."""

    def go_on(*decks):
        before = in_decks(col)
        for unit, name in [*decks, *decks]:
            publish(unit)
            assert sync() == {"unchanged": len(unit)}
            assert connected_deck() == name
            assert in_decks(col) == before

    return go_on


@pytest.fixture
def mix(col, publish, study_new, dialogs):  # noqa: F811
    """Puts the rows of another unit into the tab, and keeps the notes of the first one."""

    def go_on(unit, gid):
        publish(unit)
        if not gid:
            dialogs.answer(True)  # It is the right tab.
        assert sync() == {"created": 12}
        assert "Delete Notes?" in dialogs.text
        study_new(40)
        assert {deck for _, deck in in_decks(col).values()} == {FIRST}
        assert len(kept_notes(col)) == 12

    return go_on


class TestDecksWithTheSameName:
    """A restored deck has the name of a present one with the notes of another unit."""

    @IDS
    @BOTH_LINKS
    def test_a_restore_had_set_it_aside(self, col, connect, check, gid, step):
        """So no spreadsheet uses it."""
        one, two, three = units(step)
        first = connect(one, 30, gid)
        second = connect(two, 40, gid)
        connect(three, 50, gid)
        bs.restore_backup(second)
        expected = notes(two, 40, FIRST) | notes(three, 50, SECOND)
        assert in_decks(col) == expected

        restored = bs.restore_backup(first)

        # Regression: the first two units were in one deck.
        expected |= notes(one, 30, FIRST) | notes(two, 40, THIRD)
        assert in_decks(col) == expected
        assert (restored.kept_cards, restored.deleted_cards) == (24, 0)
        assert restored.separate_decks == ("Biology",)
        check((one, FIRST), (two, THIRD), (three, SECOND))

    @IDS
    @BOTH_LINKS
    def test_the_restore_sets_it_aside(
        self, col, publish, connect, study_new, check, tmp_path, gid, step  # noqa: F811
    ):
        """The spreadsheet goes on with the deck that it had when the backup was made."""
        one, two, three = units(step)
        first = connect(one, 30, gid)
        connect(two, 40, gid)
        bs.restore_backup(first)
        bs.create_backup(tmp_path / "both.zip", with_deck=True)
        both = in_decks(col)
        assert (both, connected_deck()) == (
            notes(one, 30, FIRST) | notes(two, 40, SECOND),
            SECOND,
        )
        publish(one)
        assert sync() == {"unchanged": 12}
        anki_ops.remove_decks(col, own_area(col, "S1"))
        publish(three)
        assert sync() == {"created": 12}
        study_new(50)
        assert in_decks(col) == notes(two, 40, SECOND) | notes(three, 50, FIRST)

        restored = bs.restore_backup(tmp_path / "both.zip")

        # Regression: the first and the third unit were in one deck.
        assert in_decks(col) == both | notes(three, 50, THIRD)
        assert (restored.kept_cards, restored.deleted_cards) == (12, 0)
        check((one, FIRST), (two, SECOND), (three, THIRD))

    @IDS
    @BOTH_LINKS
    @pytest.mark.parametrize("has_other_link", [False, True])
    def test_another_computer_had_made_it(
        self,
        col,
        use,  # noqa: F811
        publish,  # noqa: F811
        add_deck,
        connect,
        study_new,
        check,
        tmp_path,
        gid,
        step,
        has_other_link,
    ):
        """The settings in the backup do not know that the spreadsheet had a deck."""
        one, two, _ = units(step)
        connect(one, 20, gid)
        anki_ops.remove_decks(col, own_area(col, "S1"))
        use("B")
        add_deck(publish(one, other_link(gid) if has_other_link else gid))
        assert sync() == {"created": 12}
        study_new(30)
        use("A")
        bs.create_backup(tmp_path / "b.zip", with_deck=True)
        assert in_decks(col) == notes(one, 30, FIRST)
        anki_ops.remove_decks(col, anki_ops.deck_tree_ids(col, col.decks.id(FIRST)))
        connect(two, 40, other_link(gid))

        restored = bs.restore_backup(tmp_path / "b.zip")

        # Regression: both units were in one deck.
        assert in_decks(col) == notes(one, 30, FIRST) | notes(two, 40, SECOND)
        assert (restored.kept_cards, restored.deleted_cards) == (12, 0)
        assert restored.separate_decks == ("Biology",)
        check((two, SECOND), (one, FIRST))

    def test_there_is_nothing_else(self, col, connect):
        """A restore had set it aside, and the user has deleted the other one since."""
        one, two, three = units(100)
        first, second, _ = connect(one, 30), connect(two, 40), connect(three, 50)
        bs.restore_backup(second)
        anki_ops.remove_decks(col, own_area(col, "S1"))
        assert in_decks(col) == notes(two, 40, FIRST)

        restored = bs.restore_backup(first)

        assert (restored.kept_cards, restored.deleted_cards) == (12, 0)
        assert in_decks(col) == notes(one, 30, FIRST) | notes(two, 40, SECOND)

    @BOTH_LINKS
    def test_it_also_has_kept_notes(self, col, connect, mix, check, tmp_path, gid):
        """These are those of the unit in the backup, so they say nothing about the deck."""
        one, two, three = units(100)
        first = connect(one, 30, gid)
        mix(three, gid)
        bs.create_backup(tmp_path / "both.zip", with_deck=True)
        connect(two, 50, gid)
        bs.restore_backup(tmp_path / "both.zip")
        expected = notes(three, 40, FIRST) | notes(two, 50, SECOND)
        assert in_decks(col) == expected | notes(one, 30, FIRST)

        restored = bs.restore_backup(first)

        expected = (
            notes(one, 30, FIRST) | notes(two, 50, SECOND) | notes(three, 40, THIRD)
        )
        assert in_decks(col) == expected
        assert (restored.kept_cards, restored.deleted_cards) == (24, 0)
        check((one, FIRST), (two, SECOND), (three, THIRD))

    @pytest.mark.parametrize("deck", [FIRST, f"{FIRST}::Ana", f"{FIRST}::My own"])
    def test_the_user_has_put_a_card_into_it(
        self, col, connect, check, add_basic, deck
    ):
        """
        So it is the user's own deck now, which keeps its name. A synchronization finds the
        notes of each unit all the same.
        """
        one, two, three = units(100)
        first, second, _ = connect(one, 30), connect(two, 40), connect(three, 50)
        bs.restore_backup(second)
        own_note = add_basic(deck)

        restored = bs.restore_backup(first)

        assert (restored.kept_cards, restored.deleted_cards) == (24 + 1, 0)
        [card] = own_note.cards()
        assert col.decks.name(card.did) == deck
        col.remove_notes([own_note.id])
        expected = notes(one, 30, FIRST) | notes(two, 40, FIRST)
        assert in_decks(col) == expected | notes(three, 50, SECOND)
        check((one, FIRST), (two, FIRST), (three, SECOND))

    def test_the_backup_has_the_same_deck(
        self, col, publish, connect, students, dialogs  # noqa: F811
    ):
        """
        So notes that stay belong there, although they are from another unit. Here, they are
        those of a student that the backup turns off.
        """
        one, two, _ = units(100)
        first = connect(one, 30, "0")
        students("Ana", "Bia")
        publish(two, "0", students="Ana, Bia")
        dialogs.answer(True)  # Delete the notes of the first unit.
        assert sync() == {"created": 24, "deleted": 12}

        restored = bs.restore_backup(first)

        assert (restored.kept_cards, restored.separate_decks) == (12, ())
        assert dict(intervals_in(col, FIRST)) == (
            dict.fromkeys(one.values(), 30) | dict.fromkeys(two.values(), 0)
        )

    @IDS
    def test_a_question_of_both_units(self, col, publish, connect, step):  # noqa: F811
        """Each of them has a note for it, also if both have the same ID."""
        one, two, _ = units(step)
        one[500] = two[500] = "common"
        first = connect(one, 30)
        connect(two, 40)

        restored = bs.restore_backup(first)

        assert (restored.kept_cards, restored.deleted_cards) == (13, 0)
        for deck, unit, interval in ((FIRST, one, 30), (SECOND, two, 40)):
            publish(unit)
            assert sync() == {"unchanged": 13}
            assert connected_deck() == deck
            assert dict(intervals_in(col, deck)) == dict.fromkeys(
                unit.values(), interval
            )


class TestKeptNotes:
    """
    The user refused to delete the notes of the first unit when the rows of the second one
    came. So one deck has the notes of both, and the backup those of the first one.
    """

    @BOTH_LINKS
    @pytest.mark.parametrize("gone", [0, 2, 9])
    def test_the_former_deck_was_deleted(
        self, col, connect, mix, study, check, gid, gone
    ):
        """It came back with another id."""
        one, two, _ = units(100)
        first = connect(one, 30, gid)
        anki_ops.remove_decks(col, own_area(col, "S1"))
        bs.restore_backup(first)
        mix(two, gid)
        for note_id in (kept := kept_notes(col)):
            study(col.get_note(note_id), 99)
        col.remove_notes(kept[:gone])

        restored = bs.restore_backup(first)

        # Regression: they stayed as they were, in the deck of the second unit. Only those
        # that the user had deleted got a deck of their own.
        assert in_decks(col) == notes(one, 30, FIRST) | notes(two, 40, SECOND)
        assert kept_notes(col) == []
        assert (restored.kept_cards, restored.deleted_cards) == (12, 0)
        assert restored.separate_decks == ("Biology",)
        check((two, SECOND), (one, FIRST))

    @BOTH_LINKS
    @pytest.mark.parametrize("has_other_link", [False, True])
    def test_they_were_created_again(
        self, col, connect, mix, check, gid, has_other_link
    ):
        """Before that, the user had connected the spreadsheet again."""
        one, two, _ = units(100)
        first = connect(one, 30, gid)
        gid = other_link(gid) if has_other_link else gid
        connect(one, 35, gid)
        mix(two, gid)

        restored = bs.restore_backup(first)

        # Regression: the first unit was there twice.
        assert in_decks(col) == notes(one, 30, FIRST) | notes(two, 40, SECOND)
        assert (restored.kept_cards, restored.deleted_cards) == (12, 0)
        assert restored.separate_decks == ("Biology",)
        check((two, SECOND), (one, FIRST))

    @BOTH_LINKS
    def test_the_user_has_changed_them(self, col, connect, mix, gid):
        """The backup does not have what the user has added, so these copies stay."""
        one, two, _ = units(100)
        first = connect(one, 30, gid)
        connect(one, 35, gid)
        mix(two, gid)
        tagged, changed, *_ = map(col.get_note, kept_notes(col))
        tagged.add_tag("mine")
        changed["ANSWER"] = "b"
        col.update_notes([tagged, changed])

        restored = bs.restore_backup(first)

        assert restored.kept_cards == 12 + 2
        assert kept_notes(col) == [tagged.id, changed.id]
        col.remove_notes(kept_notes(col))
        assert in_decks(col) == notes(one, 30, FIRST) | notes(two, 40, SECOND)

    @BOTH_LINKS
    def test_the_user_has_moved_them(
        self, col, publish, connect, study_new, check, gid  # noqa: F811
    ):
        """
        They were in a deck of the user's own when the rows of the first unit and its deck
        were deleted. Since then, the user has moved them to that of the second one.
        """
        one, two, _ = units(100)
        first = connect(one, 30, gid)
        moved = [i for n in (4, 5, 6) for i in col.find_cards(f'"QUESTION:unit 1 {n}"')]
        col.set_deck(moved, col.decks.id("Mine"))
        col.decks.remove([col.decks.id(FIRST)])
        publish(two)
        assert sync() == {"created": 12}
        study_new(40)
        assert len(kept_notes(col)) == 3
        col.set_deck(moved, col.decks.id(FIRST))

        restored = bs.restore_backup(first)

        # Regression: these three stayed in the deck of the second unit.
        assert in_decks(col) == notes(one, 30, FIRST) | notes(two, 40, SECOND)
        assert (restored.kept_cards, restored.deleted_cards) == (12, 0)
        check((two, SECOND), (one, FIRST))


class TestTakingARestoreBack:
    """The safety backup knows what the first restore has brought back."""

    @IDS
    @BOTH_LINKS
    @pytest.mark.parametrize("has_other_link", [False, True])
    @pytest.mark.parametrize("since", [[], [2], [1], [1, 2], [2, 1]])
    def test_two_units(
        self,
        col,
        connect,
        publish,  # noqa: F811
        check,
        gid,
        step,
        has_other_link,
        since,
    ):
        """
        Args:
            since: The units that were synchronized after the first restore.
        """
        both = one, two, _ = units(step)
        first = connect(one, 30, gid)
        connect(two, 40, other_link(gid) if has_other_link else gid)
        restored = bs.restore_backup(first)
        assert in_decks(col) == notes(one, 30, FIRST) | notes(two, 40, SECOND)
        for number in since:
            publish(both[number - 1])
            assert sync() == {"unchanged": 12}

        again = bs.restore_backup(restored.safety_backup)

        # Regression: if both had different kinds of links, and the rows of the second one
        # were synchronized last, it was there twice, also in the deck of the first one.
        assert in_decks(col) == notes(one, 30, SECOND) | notes(two, 40, FIRST)
        assert (again.kept_cards, again.deleted_cards) == (12, 0)
        links = ("Biology",) if has_other_link else ()
        assert (restored.other_links, again.other_links) == (links, links)
        check((two, FIRST), (one, SECOND))

    @BOTH_LINKS
    def test_the_same_unit(self, col, connect, gid):
        """The user has connected it again, each time with the other kind of link."""
        one, *_ = units(0)
        first = connect(one, 30, gid)
        connect(one, 40, other_link(gid))
        restored = bs.restore_backup(first)
        connect(one, 50, gid)

        again = bs.restore_backup(restored.safety_backup)

        # Regression: it was there twice, because the safety backup knew both links.
        assert in_decks(col) == notes(one, 40, FIRST)
        assert (again.kept_cards, again.deleted_cards) == (0, 0)
        assert connected_deck() == FIRST
        assert sync() == {"unchanged": 12}


@pytest.mark.parametrize("was_synchronized", [False, True])
def test_the_connected_link_had_no_deck(
    col,
    publish,  # noqa: F811
    connect,
    add_deck,
    study_new,
    tmp_path,
    was_synchronized,
):
    """
    When the backup was made, the notes had the other kind of link. Since then, their rows
    are back, and they were created again.
    """
    one, two, _ = units(0)
    connect(one, 30)
    [info] = cm.get_remote_decks().values()
    deck_manager._disconnect(info["remote_deck_url"], delete_local_data=False)
    add_deck(publish(two, "0"))
    if was_synchronized:
        assert sync() == {"created": 12}
    assert connected_deck() == SECOND
    anki_ops.remove_decks(col, own_area(col, "S1"))
    bs.create_backup(tmp_path / "b.zip", with_deck=True)
    anki_ops.remove_decks(col, own_area(col, "S1#"))
    publish(one)
    assert sync() == {"created": 12}
    study_new(40)

    restored = bs.restore_backup(tmp_path / "b.zip")

    # Regression: the unit was there twice.
    assert in_decks(col) == notes(one, 30, FIRST)
    assert (restored.kept_cards, restored.deleted_cards) == (0, 0)
    assert connected_deck() == FIRST
    assert sync() == {"unchanged": 12}
