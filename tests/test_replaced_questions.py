"""What a sync asks before the reviews of many notes end up with other questions."""

import pytest

from src import config_manager
from src import templates_and_definitions as cols
from src.note_sync import OTHER_IDS
from src.note_sync import OTHER_NOTES
from src.note_sync import OTHER_QUESTIONS
from src.note_sync import OTHER_ROWS
from src.note_sync import SAME_IDS
from src.note_type_marks import flag_restored
from src.note_type_marks import move_marks
from src.note_type_marks import put_mark
from src.note_type_marks import remove_mark
from src.sync import _REPLACEMENTS
from tests.conftest import HEADERS
from tests.conftest import counts
from tests.conftest import without_marks
from tests.test_note_sync import kind_of_type

pytestmark = pytest.mark.integration


@pytest.fixture
def deck(connect, students):
    """A connected spreadsheet with the students Ana and Bia enabled."""
    students("Ana", "Bia")
    return connect()


class TestOtherQuestions:
    """
    The reviews of a note belong to its question. So a sync must not give many notes the
    questions of others without asking.
    """

    DECK = "Sheets2Anki::Biology"
    IDS = range(1, 13)

    @staticmethod
    def rows(text, ids=IDS, student="Ana"):
        return [[str(i), f"{text} {i}", "a", "true", student] for i in ids]

    @pytest.fixture
    def confirm(self):
        """Says no by default, and remembers what it was asked."""

        class Question(list):
            reply = False

            def __call__(self, *args):
                self.append(args)
                return self.reply

        return Question()

    @staticmethod
    def everything(col):
        tables = ("notes", "cards", "notetypes")
        return [col.db.all(f"select * from {table} order by id") for table in tables]

    def test_the_first_tab_is_another_one_now(self, col, deck, confirm):
        deck.sync(*self.rows("old"))
        before = self.everything(col)
        rows = self.rows("new", range(5, 30))

        # Regression: eight notes got other questions, and the other four were deleted.
        stats = deck.sync(*rows, confirm_replacement=confirm)

        assert confirm == [(self.DECK, 12, OTHER_QUESTIONS)]
        assert counts(stats) == {}
        assert "almost all questions in the spreadsheet are others" in stats.warnings[0]
        assert self.everything(col) == before
        confirm.reply = True
        stats = deck.sync(*rows, confirm_deletion=confirm, confirm_replacement=confirm)
        assert counts(stats) == {"created": 17, "updated": 8, "deleted": 4}
        assert confirm.pop() == (self.DECK, 4, 12, [])
        assert len(confirm) == 2
        stats = deck.sync(*rows, confirm_replacement=confirm)
        assert counts(stats) == {"unchanged": 25} and len(confirm) == 2

    @pytest.mark.parametrize(
        ("ids", "new"),
        [
            (range(2, 14), "1"),
            ([f"0{i}" for i in range(12)], "1"),
            (range(20, 32), "7a"),
        ],
    )
    def test_the_rows_have_other_ids(self, col, deck, confirm, ids, new):
        """
        There is a new row at the top, or the column got another number format. It does not
        matter if no row has the ID of any note.
        """
        rows = self.rows("q")
        deck.sync(*rows)
        before = self.everything(col)
        moved = [[str(i), *row[1:]] for i, row in zip(ids, rows, strict=True)]
        moved.append([new, "new", "a", "true", "Ana"])

        stats = deck.sync(*moved, confirm_replacement=confirm)

        assert confirm == [(self.DECK, 12, OTHER_IDS)]
        assert counts(stats) == {}
        assert "questions of 12 notes have other IDs in the" in stats.warnings[0]
        assert self.everything(col) == before
        # The user gives them their former IDs back.
        stats = deck.sync(*rows, confirm_replacement=confirm)
        assert counts(stats) == {"unchanged": 12} and not stats.warnings
        assert len(confirm) == 1

    @pytest.mark.parametrize(("place", "is_asked"), [(9, True), (10, False)])
    def test_a_few_rows_have_other_ids(self, deck, confirm, place, is_asked):
        """There is a new row near the end."""
        rows = self.rows("q")
        deck.sync(*rows)
        rows.insert(place, ["", "new", "a", "true", "Ana"])
        moved = [[str(number), *row[1:]] for number, row in enumerate(rows, 1)]

        # Regression: the user was only asked if there were at least ten.
        stats = deck.sync(*moved, confirm_replacement=confirm)

        assert confirm == [(self.DECK, 3, OTHER_IDS)] * is_asked
        changes = {} if is_asked else {"created": 1, "updated": 2, "unchanged": 10}
        assert counts(stats) == changes

    @pytest.mark.parametrize(("gid", "count"), [(None, 2), (None, 3), ("0", 9)])
    def test_all_of_a_few_questions_are_others(
        self, connect, students, confirm, gid, count
    ):
        """The user may have rewritten them. But a link without a tab may lead elsewhere."""
        students("Ana")
        deck = connect(gid=gid)
        deck.sync(*self.rows("old", range(count)))

        # Regression: the user was only asked if there were at least ten.
        stats = deck.sync(*self.rows("new", range(12)), confirm_replacement=confirm)

        is_asked = count == 3
        assert confirm == [(self.DECK, 3, OTHER_QUESTIONS)] * is_asked
        changes = {} if is_asked else {"created": 12 - count, "updated": count}
        assert counts(stats) == changes

    @pytest.mark.parametrize(("unchanged", "is_asked"), [(1, True), (2, False)])
    def test_most_questions_were_corrected(self, deck, confirm, unchanged, is_asked):
        rows = self.rows("old")
        deck.sync(*rows)

        stats = deck.sync(
            *rows[:unchanged],
            *self.rows("new", range(unchanged + 1, 13)),
            confirm_replacement=confirm,
        )

        assert len(confirm) == is_asked
        assert stats.updated == (0 if is_asked else 10)

    @pytest.mark.parametrize(
        ("unchanged", "corrected", "is_asked"),
        [(2, 0, False), (1, 1, False), (1, 2, True), (0, 1, True)],
    )
    def test_most_rows_were_deleted(
        self, connect, students, confirm, unchanged, corrected, is_asked
    ):
        """There is another question about these."""
        students("Ana")
        deck = connect(gid="0")
        rows = self.rows("q", range(40))
        deck.sync(*rows)
        new = self.rows("new", range(unchanged, unchanged + corrected))

        stats = deck.sync(*rows[:unchanged], *new, confirm_replacement=confirm)

        assert confirm == [(self.DECK, 40, OTHER_QUESTIONS)] * is_asked
        gone = 40 - unchanged - corrected
        text = (
            "Nothing in this" if is_asked else f"no longer contains {gone} of 40 notes"
        )
        assert text in stats.warnings[0]

    def test_some_rows_are_not_synchronized_any_more(self, deck, confirm):
        """They have the same questions, but those of all the others were replaced."""
        rows = self.rows("q", range(1, 31))
        deck.sync(*rows)
        switched_off = [[*row[:3], "false", *row[4:]] for row in rows[12:]]

        deck.sync(*self.rows("new"), *switched_off, confirm_replacement=confirm)

        assert confirm == [(self.DECK, 12, OTHER_QUESTIONS)]

    @pytest.mark.parametrize(
        ("gid", "left", "new", "is_asked"),
        [
            (None, 1, 1, True),
            (None, 3, 12, True),
            (None, 4, 12, False),
            (None, 3, 0, False),
            ("0", 1, 12, False),
        ],
    )
    def test_a_few_rows_are_in_both_tabs(
        self, col, connect, students, confirm, gid, left, new, is_asked
    ):
        """Each tab begins with an example, and the link may lead to another one now."""
        students("Ana")
        deck = connect(gid=gid)
        rows = self.rows("q", range(31))
        deck.sync(*rows)
        before = self.everything(col)
        others = self.rows("new", range(40, 40 + new))

        # Regression: the user was only asked if there were none.
        stats = deck.sync(*rows[:left], *others, confirm_replacement=confirm)

        assert confirm == [(self.DECK, 31, OTHER_ROWS)] * is_asked
        assert (self.everything(col) == before) == is_asked
        assert counts(stats).get("created", 0) == (0 if is_asked else new)

    @pytest.fixture
    def sync_new_rows(self, confirm):
        """Synchronizes rows with other IDs. The user does not want to delete any note."""

        def sync(deck, *rows, first=20):
            refused = []
            rows += (*self.rows("new", range(first, first + 12)),)
            stats = deck.sync(
                *rows,
                confirm_deletion=lambda *args: refused.append(args),
                confirm_replacement=confirm,
            )
            return counts(stats), [count for _, count, *_ in refused], stats.warnings

        return sync

    def test_all_rows_are_others(self, col, deck, confirm, sync_new_rows):
        """
        None of them has the ID of a note, so no review ends up with another question. But
        the link names no tab, so another one may be the first one now.
        """
        deck.sync(*self.rows("old"))
        before = self.everything(col)

        # Regression: the user was only asked whether to delete the old notes. If not, the
        # deck also got the notes of the other tab.
        changes, refused, [warning] = sync_new_rows(deck)

        assert (changes, refused) == ({}, [])
        assert confirm == [(self.DECK, 12, OTHER_ROWS)]
        assert "almost none of the 12 notes any more. Nothing in this deck" in warning
        assert self.everything(col) == before
        confirm.reply = True
        assert sync_new_rows(deck)[:2] == ({"created": 12}, [12])
        assert sync_new_rows(deck)[:2] == ({"unchanged": 12}, [12])
        assert len(confirm) == 2
        # Those that the user has kept do not count any more.
        col.remove_notes(col.find_notes("new"))
        assert sync_new_rows(deck)[:2] == ({"created": 12}, [12])
        assert len(confirm) == 2
        confirm.reply = False
        assert sync_new_rows(deck, first=40)[0] == {}
        assert confirm[2:] == [(self.DECK, 12, OTHER_ROWS)]

    @pytest.mark.parametrize("is_moved", [False, True])
    def test_rows_that_were_gone_before(self, col, deck, confirm, is_moved):
        """
        The user keeps the notes of the last unit, or has moved them to another deck. In the
        present one, some rows are deleted, and others are new.
        """
        confirm.reply = True
        deck.sync(*self.rows("last", range(40)))
        if is_moved:
            col.set_deck(col.find_cards(""), col.decks.id("Mine"))
        rows = self.rows("q", range(101, 108))
        deck.sync(*rows, confirm_replacement=confirm)
        assert len(confirm) == (not is_moved)
        confirm.clear()

        # Regression: the user was asked whether this is the right tab, because it has
        # "almost none of the 7 notes any more".
        new = self.rows("q", [108])
        stats = deck.sync(*rows[:4], *new, confirm_replacement=confirm)

        assert not confirm
        changes = {"created": 1, "unchanged": 4} | ({"deleted": 3} if is_moved else {})
        assert counts(stats) == changes

    @pytest.mark.parametrize("gid", ["0", None])
    def test_all_rows_are_others_in_the_tab_of_the_link(
        self, col, connect, students, confirm, sync_new_rows, gid
    ):
        """If the link here names none, the one on another computer may."""
        students("Ana")
        deck = connect(gid=gid)
        deck.sync(*self.rows("old"))
        if gid is None:
            move_marks(col, map(int, deck.info["note_types"]), "SHEET1#0")

        assert sync_new_rows(deck)[:2] == ({"created": 12}, [12])
        assert not confirm

    @pytest.mark.parametrize("count", [2, 12])
    def test_all_rows_are_others_but_some_notes_were_moved(
        self, col, deck, confirm, sync_new_rows, count
    ):
        """These stay in the deck of the user, whatever the rows say."""
        deck.sync(*self.rows("old"))
        cards = [note.cards()[0].id for note in deck.notes().values()]
        col.set_deck(cards[:count], col.decks.id("Mine"))

        changes, refused, _ = sync_new_rows(deck)

        assert confirm == [(self.DECK, 10, OTHER_ROWS)] * (count == 2)
        assert (changes, refused) == ({} if confirm else {"created": 12}, [])

    @pytest.mark.parametrize("count", [2, 3])
    def test_a_few_rows_are_others(self, deck, confirm, sync_new_rows, count):
        deck.sync(*self.rows("old", range(count)))

        changes, _, _ = sync_new_rows(deck)

        assert bool(confirm) == (count > 2)
        assert changes == ({} if confirm else {"created": 12, "deleted": 2})

    def test_all_rows_are_for_another_student(
        self, deck, students, confirm, sync_new_rows
    ):
        """No row asks for a note any more, but two still have the questions of some."""
        students("Ana", "Bia", auto_remove_disabled_students=True)
        deck.sync(*self.rows("old"))

        changes, refused, _ = sync_new_rows(deck, *self.rows("old", [1, 2], "Bia"))

        assert (changes, refused) == ({"created": 14}, [12])
        assert not confirm

    @pytest.fixture
    def made_elsewhere(self, col, connect):
        """
        Makes notes as if another computer had added the spreadsheet: they are in a deck of
        their own, and their note types have the same marks.
        """

        def make(*rows, title="Another title"):
            other = connect("OTHER", title)
            other.sync(*rows)
            note_types = map(int, other.info["note_types"])
            config_manager.forget_deck(config_manager.disconnect_deck(other.url))
            for note_type_id in note_types:
                kind = kind_of_type(col, note_type_id)
                put_mark(col, note_type_id, "SHEET1#", "Ana", kind)
            return col.find_cards(f'"deck:Sheets2Anki::{title}"')

        return make

    @pytest.fixture
    def restored_elsewhere(self, col, made_elsewhere):
        """
        Makes notes as if a restore on another computer had put the deck of an earlier unit
        next to that of the present one. The settings here do not know it.
        """

        def make(*rows):
            cards = made_elsewhere(*rows, title="Earlier")
            remove_mark(col, col.get_card(cards[0]).note_type()["id"])
            return cards

        return make

    @pytest.mark.parametrize("is_moved", [False, True])
    @pytest.mark.parametrize(
        ("start", "synchronized", "reason"),
        [
            (1, "true", OTHER_QUESTIONS),
            (31, "true", OTHER_ROWS),
            (31, "false", OTHER_ROWS),
        ],
    )
    def test_notes_that_another_computer_made(
        self, col, deck, confirm, made_elsewhere, is_moved, start, synchronized, reason
    ):
        """
        The user has added another tab there, with the link of the button "Share", too. It
        is the first one now.
        """
        deck.sync(*self.rows("old"))
        new = self.rows("new", range(start, start + 32))
        there = new[12:] if start == 1 else new[:16]
        cards = made_elsewhere(*there)
        for row in there:
            row[3] = synchronized
        if is_moved:
            col.set_deck(cards, col.decks.id("Mine"))
        before = self.everything(col)

        # Regression: they have the questions of most rows. So nothing was asked, and the
        # notes in this deck got other questions, or were deleted.
        stats = deck.sync(*new, confirm_replacement=confirm)

        assert confirm == [(self.DECK, 12, reason)] * (not is_moved)
        assert (self.everything(col) == before) == (not is_moved)
        # But those that the user moved there tell that it is the right tab.
        assert bool(counts(stats)) == is_moved

    @pytest.mark.parametrize("is_moved", [False, True])
    @pytest.mark.parametrize("has_earlier_unit", [False, True])
    def test_another_computer_was_the_first(
        self,
        col,
        deck,
        confirm,
        made_elsewhere,
        restored_elsewhere,
        is_moved,
        has_earlier_unit,
    ):
        """
        It has a deck of its own, where the notes have the corrected questions. That of an
        earlier unit does not matter.
        """
        rows = self.rows("q")
        deck.sync(*rows)
        if has_earlier_unit:
            restored_elsewhere(*self.rows("earlier"))
        rows[:4] = self.rows("corrected", range(1, 5))
        cards = made_elsewhere(*rows)
        if is_moved:
            col.set_deck(cards, col.decks.id("Mine"))

        stats = deck.sync(*rows, confirm_replacement=confirm)

        # Nobody knows that those in a deck of the user's own come from there.
        assert confirm == [(self.DECK, 4, OTHER_NOTES)] * is_moved
        assert counts(stats) == ({} if is_moved else {"updated": 4, "unchanged": 8})

    @pytest.mark.parametrize("place", ["Sheets2Anki::Earlier", "Mine"])
    def test_some_rows_of_an_earlier_unit(
        self, col, deck, confirm, restored_elsewhere, place
    ):
        """These notes have the questions of its rows, so the others must not get them."""
        rows, earlier = self.rows("q"), self.rows("earlier")
        deck.sync(*rows)
        col.set_deck(restored_elsewhere(*earlier), col.decks.id(place))

        stats = deck.sync(*earlier[:4], *rows[4:], confirm_replacement=confirm)

        assert confirm == [(self.DECK, 4, OTHER_NOTES)]
        assert counts(stats) == {}

    def test_a_note_of_another_computer_goes_on(
        self, col, deck, confirm, made_elsewhere
    ):
        """
        The user has deleted the one here, and moved that one. It does not tell that the
        others are not from the deck of the other computer.
        """
        rows = self.rows("q")
        deck.sync(*rows)
        rows[:4] = self.rows("corrected", range(1, 5))
        cards = made_elsewhere(*rows)
        [moved] = (i for i in cards if col.get_card(i).note()["ID"] == "Ana_12")
        col.set_deck([moved], col.decks.id("Mine"))
        col.remove_notes([deck.notes()["Ana_12"].id])

        stats = deck.sync(*rows, confirm_replacement=confirm)

        assert confirm == []
        assert counts(stats) == {"updated": 4, "unchanged": 8}
        assert "Ana_12" not in deck.notes()

    def test_rows_of_another_spreadsheet(self, col, connect, deck, confirm):
        """Its notes do not count, also if a restore has removed all marks."""
        rows, others = self.rows("q"), self.rows("other")
        other = connect("SHEET2", "Chemistry")
        deck.sync(*rows)
        other.sync(*others)
        without_marks(col)
        flag_restored(col, (n.mid for d in (deck, other) for n in d.notes().values()))

        stats = deck.sync(*others[:4], *rows[4:], confirm_replacement=confirm)

        assert confirm == []
        assert counts(stats) == {"updated": 4, "unchanged": 8}

    @pytest.mark.parametrize("place", ["Sheets2Anki::Biology", "Mine"])
    def test_some_notes_that_get_the_questions_of_others(
        self, col, deck, confirm, made_elsewhere, place
    ):
        """
        The user has moved these to a deck of their own, and maybe also some of the first
        ones. As long as there are only a few, it does not matter.
        """
        rows = self.rows("q")
        deck.sync(*rows)
        there = [*self.rows("corrected", range(1, 4)), *rows[3:]]
        cards = made_elsewhere(*there)
        col.set_deck(cards, col.decks.id("Mine"))
        note_type = col.get_card(cards[0]).note_type()
        # Nobody knows whether they come from the spreadsheet.
        remove_mark(col, note_type["id"])
        config_manager.register_note_types(
            deck.url, {note_type["id"]: "Sheets2Anki - Biology - Ana - Basic"}
        )
        assert counts(deck.sync(*rows)) == {"unchanged": 12}
        notes = deck.notes()
        cards = [notes[f"Ana_{n}"].cards()[0].id for n in range(1, 5)]
        col.set_deck(cards, col.decks.id(place))
        rows[:2] = there[:2]
        rows[3][1] = "a question that no note has"

        stats = deck.sync(*rows, confirm_replacement=confirm)

        assert confirm == []
        assert counts(stats) == {"updated": 3, "unchanged": 9}
        rows[:3] = self.rows("again", range(1, 4))
        assert counts(deck.sync(*rows)) == {"updated": 3, "unchanged": 9}
        rows[:3] = there[:3]
        stats = deck.sync(*rows, confirm_replacement=confirm)
        assert confirm == [(self.DECK, 3, OTHER_NOTES)] and counts(stats) == {}

    def test_another_student_on_a_computer_with_an_older_version(
        self, col, deck, students, confirm
    ):
        """
        It has made notes of the new rows, but only for that student. That does not mean that
        the notes of the other one are from these rows, too.
        """
        deck.sync(*self.rows("old"))
        settings = config_manager.get_meta()
        students("Bia")
        new = self.rows("new", student="Ana, Bia")
        assert deck.sync(*new).created == 12
        config_manager.save_meta(settings)
        without_marks(col)
        before = self.everything(col)

        # Regression: half of the notes had the questions of the rows. So nothing was asked,
        # and the others got these, too.
        stats = deck.sync(*new, confirm_replacement=confirm)

        assert confirm == [(self.DECK, 12, OTHER_QUESTIONS)]
        assert counts(stats) == {} and self.everything(col) == before

    def test_rows_of_notes_that_another_computer_made_have_other_ids(
        self, col, deck, confirm, made_elsewhere
    ):
        """Their reviews must not end up with other questions, either. No row has 31 now."""
        rows, new = self.rows("old"), self.rows("new", range(31, 47))
        deck.sync(*rows)
        made_elsewhere(*new)
        before = self.everything(col)
        moved = [[str(n), *row[1:]] for n, row in enumerate(new, 32)]

        deck.sync(*rows, *moved, confirm_replacement=confirm)

        assert confirm == [(self.DECK, 16, OTHER_IDS)]
        assert self.everything(col) == before

    def test_the_warnings_after_a_refusal(self, deck, confirm):
        """What would happen to the notes does not matter then."""
        rows = self.rows("q", range(30))
        deck.sync(*rows)
        assert "no longer contains 12 of 30" in deck.sync(*rows[12:]).warnings[0]
        moved = [[str(n), *row[1:]] for n, row in enumerate(rows[12:])]

        # Regression: another one said that the rows get notes of their own, and that the
        # user should delete the old ones.
        stats = deck.sync(*moved, confirm_replacement=confirm)

        [warning] = stats.warnings
        assert "the questions of 18 notes have other IDs" in warning
        assert (counts(stats), stats.refused) == ({}, 1)
        confirm.reply = True
        stats = deck.sync(*moved, confirm_replacement=confirm)
        assert "the rows get notes of their own" in stats.warnings[0]
        assert stats.created and not stats.refused

    @pytest.mark.parametrize("gid", [None, "0"])
    @pytest.mark.parametrize("count", [3, 4, 9, 10])
    @pytest.mark.parametrize("left", [0, 1])
    def test_the_advice_to_give_them_new_ids(
        self, connect, students, confirm, gid, count, left
    ):
        """The next unit had the IDs of the last one, and the user wants to keep its notes."""
        students("Ana")
        deck = connect(gid=gid)
        rows = self.rows("old", range(1, count + 1))
        deck.sync(*rows)
        others = self.rows("new", range(left + 1, 14))
        deck.sync(*rows[:left], *others, confirm_replacement=confirm)
        # If the link names the tab, the user may have rewritten a few.
        is_asked = count >= 10 or (not gid and (count > 3 or not left))
        assert confirm == [(self.DECK, count, OTHER_QUESTIONS)] * is_asked
        if not is_asked:
            return
        confirm.clear()
        others = [[str(100 + int(number)), *row] for number, *row in others]

        # Regression: those of a small deck were deleted without a question.
        stats = deck.sync(
            *rows[:left],
            *others,
            confirm_deletion=lambda *args: confirm.append(args),
            confirm_replacement=lambda *_: True,
        )

        assert confirm == [(self.DECK, count - left, count, [])]
        assert "deleted" not in counts(stats) and len(deck.notes()) == count + 13 - left

    def test_the_question_that_was_announced(self, deck, students, confirm):
        """
        "Is This the Right Tab?" says that the next step is about the old notes. That must be
        true even if they are only a small part of the deck.
        """
        names = ("Ana", "Bia", "Carl", "Dora", "Eva", "Finn")
        students(*names)
        example = [["1", "example", "a", "true", ", ".join(names)]]
        deck.sync(*example, *self.rows("q", range(2, 6)))
        confirm.reply = True

        # Regression: it did not come, and they were deleted.
        stats = deck.sync(
            *example,
            *self.rows("new", range(11, 15)),
            confirm_deletion=confirm,
            confirm_replacement=confirm,
        )

        assert confirm == [(self.DECK, 10, OTHER_ROWS), (self.DECK, 4, 10, [])]
        assert counts(stats) == {"created": 4, "deleted": 4, "unchanged": 6}

    def test_no_other_question_announces_one(self, deck, confirm):
        """The first row is gone, and all others were numbered again."""
        rows = self.rows("q")
        deck.sync(*rows)
        confirm.reply = True

        stats = deck.sync(
            *([str(int(number) - 1), *row] for number, *row in rows[1:]),
            confirm_deletion=confirm,
            confirm_replacement=confirm,
        )

        assert confirm == [(self.DECK, 11, OTHER_IDS)]
        assert counts(stats) == {"updated": 11, "deleted": 1}

    @pytest.mark.parametrize("left", [0, 1, 2])
    @pytest.mark.parametrize("is_enabled", [False, True])
    def test_most_rows_of_one_student_were_deleted(
        self, deck, students, confirm, left, is_enabled
    ):
        """Those of another one were there all the time, so no other tab is the first one."""
        students("Ana", *["Bia"] * is_enabled)
        rows, others = self.rows("q", range(5)), self.rows("other", range(5, 9), "Bia")
        deck.sync(*rows, *others)

        # Regression: the user was asked whether this is the right tab, but not about the
        # notes, although the window said that this would come next.
        stats = deck.sync(
            *rows[:left], *others, confirm_deletion=confirm, confirm_replacement=confirm
        )

        is_large = left < 2 and not is_enabled
        total = 9 if is_enabled else 5
        assert confirm == [(self.DECK, 5 - left, total, [])] * is_large
        assert stats.deleted == (0 if is_large else 5 - left)

    def test_a_deletion_after_a_refusal(self, deck, confirm):
        """
        The user has given the rows their former IDs back, but not all. Even a small deletion
        may be a mistake then.
        """
        rows = self.rows("q", range(1, 31))
        deck.sync(*rows)
        moved = [[str(int(number) + 1), *row] for number, *row in rows]
        deck.sync(*rows[:20], *moved[20:], confirm_replacement=confirm)
        assert confirm.pop() == (self.DECK, 10, OTHER_IDS)
        assert deck.info["deletion_declined"] is True
        corrected = [*rows[:29], ["131", *rows[29][1:]]]

        # Regression: it was deleted without a question.
        stats = deck.sync(
            *corrected, confirm_deletion=confirm, confirm_replacement=confirm
        )

        assert confirm == [(self.DECK, 1, 30, [])]
        assert counts(stats) == {"created": 1, "unchanged": 29}
        confirm.reply = True
        stats = deck.sync(*corrected, confirm_deletion=confirm)
        assert counts(stats) == {"deleted": 1, "unchanged": 30}
        assert deck.info["deletion_declined"] is False

    def test_all_rows_are_gone(self, col, deck, confirm):
        """That there is no row at all is no reason to delete anything."""
        deck.sync(*self.rows("old"))

        stats = deck.sync(confirm_replacement=confirm)

        assert "no valid rows" in stats.error_details[0]
        assert not confirm

    def test_the_other_tab_has_other_students(self, col, connect, students, confirm):
        """The notes of a row without their student stay, but they tell what tab it is."""
        students("Ana", "Bia")
        deck = connect(gid="0")
        deck.sync(*self.rows("old", range(6)), *self.rows("old", range(6, 12), "Bia"))
        before = self.everything(col)
        rows = [*self.rows("new", range(8)), *self.rows("new", range(8, 12), "Bia")]
        rows[11][3] = "false"

        # Regression: nine notes got other questions, because only their questions counted.
        stats = deck.sync(*rows, confirm_replacement=confirm)

        assert confirm == [(self.DECK, 12, OTHER_QUESTIONS)]
        assert counts(stats) == {} and self.everything(col) == before
        confirm.reply = True
        stats = deck.sync(*rows, confirm_replacement=confirm)
        assert counts(stats) == {"created": 2, "updated": 9}
        assert deck.sync(*rows, confirm_replacement=confirm).unchanged == 11
        assert len(confirm) == 2

    def test_the_rows_have_the_ids_of_other_students(self, col, deck, confirm):
        """Each one belongs to another student than the one above."""
        names = ["Ana", "Bia"] * 6
        rows = [[str(n), f"q{n}", "a", "true", who] for n, who in enumerate(names)]
        deck.sync(*rows)
        before = self.everything(col)
        moved = [[str(number + 1), *row[1:]] for number, row in enumerate(rows)]

        # Regression: all rows got new notes, and those with the reviews stayed behind.
        stats = deck.sync(*moved, confirm_replacement=confirm)

        assert confirm == [(self.DECK, 12, OTHER_IDS)]
        assert counts(stats) == {} and self.everything(col) == before
        confirm.reply = True
        stats = deck.sync(*moved, confirm_deletion=confirm, confirm_replacement=confirm)
        assert counts(stats) == {"created": 12, "deleted": 1}
        assert confirm.pop() == (self.DECK, 1, 12, [])
        assert deck.sync(*moved, confirm_replacement=confirm).unchanged == 12
        assert len(confirm) == 2

    def test_a_note_that_stays_does_not_hide_the_others(self, deck, confirm):
        """All that have a row were numbered again, but these are only a few."""
        rows = self.rows("q", range(1, 5))
        deck.sync(*rows, ["9", "old", "a", "true", "Ana"])
        moved = [[str(n % 4 + 1), *row[1:]] for n, row in enumerate(rows, 1)]
        moved.append(["9", "new", "a", "false", "Ana"])

        deck.sync(*moved, confirm_replacement=confirm)

        assert confirm == [(self.DECK, 4, OTHER_IDS)]

    def test_notes_in_a_deck_of_the_user_do_not_hide_them(self, col, deck, confirm):
        # Regression: only the two that have the ID of a row counted. So they got other
        # questions, although the user had just refused that.
        rows = self.rows("q")
        deck.sync(*rows)
        moved = [[str(n + 10), *row[1:]] for n, row in enumerate(rows, 1)]
        deck.sync(*moved, confirm_replacement=confirm)
        cards = [note.cards()[0].id for note in deck.notes().values()]
        col.set_deck(cards, col.decks.id("Mine"))
        before = self.everything(col)

        stats = deck.sync(*moved, confirm_replacement=confirm)

        assert confirm == [(self.DECK, 12, OTHER_IDS)] * 2
        assert counts(stats) == {} and self.everything(col) == before

    @pytest.mark.parametrize("others", ["of another student", "not synchronized"])
    def test_other_rows_have_the_same_questions(self, deck, students, confirm, others):
        """Each student has rows of their own, or some rows are drafts."""
        students("Ana")
        rows = self.rows("q", range(1, 31))
        end = ["true", "Bia"] if "student" in others else ["false", "Ana"]
        same = [[f"draft {row[0]}", *row[1:3], *end] for row in rows]
        deck.sync(*rows, *same)
        questions = []

        # Regression: the user was told that the questions of 3 notes have other IDs.
        stats = deck.sync(
            *rows[3:],
            *same,
            confirm_replacement=confirm,
            confirm_deletion=lambda *question: questions.append(question) or True,
        )

        assert not confirm
        assert questions == [(self.DECK, 3, 30, [])]
        assert counts(stats) == {"deleted": 3, "unchanged": 27}

    def test_the_rows_of_another_student_have_the_same_questions(self, deck, confirm):
        """They have notes of their own, so nothing tells that they were others before."""
        rows = self.rows("q", range(1, 31))
        same = [[f"b {row[0]}", *row[1:4], "Bia"] for row in rows]
        deck.sync(*rows, *same)

        stats = deck.sync(
            *rows[3:], *same, confirm_replacement=confirm, confirm_deletion=confirm
        )

        assert not confirm
        assert counts(stats) == {"deleted": 3, "unchanged": 57}

    def test_rows_that_a_student_lost(self, deck, students, confirm):
        """They have the same IDs. The user wants their notes to be deleted."""
        students("Ana", auto_remove_disabled_students=True)
        rows = self.rows("q", range(1, 31))
        deck.sync(*rows)
        for row in rows[:3]:
            row[4] = "Bia"

        stats = deck.sync(*rows, confirm_replacement=confirm, confirm_deletion=confirm)

        assert not confirm
        assert counts(stats) == {"deleted": 3, "unchanged": 27}

    @pytest.mark.parametrize("ids", ["the same IDs", "other IDs"])
    @pytest.mark.parametrize("column", ["question", "answer"])
    @pytest.mark.parametrize("enabled", [["Ana"], ["Ana", "Bia"]])
    def test_corrections_for_one_student(
        self, deck, students, confirm, enabled, column, ids
    ):
        """Each has rows of their own, and those of the other one have the former texts."""
        students(*enabled)
        rows = self.rows("q", range(1, 31))
        prefix = "b " if "other" in ids else ""
        others = [[f"{prefix}{row[0]}", *row[1:4], "Bia"] for row in rows]
        deck.sync(*rows, *others)
        for row in rows[:3]:
            row[1 if column == "question" else 2] = f"better {row[0]}"

        # Regression: the user was told that other rows have these IDs, or that the questions
        # have other ones. Until they agreed, nothing in this deck was synchronized any more.
        stats = deck.sync(*rows, *others, confirm_replacement=confirm)

        assert not confirm
        assert stats.updated == 3 and stats.created == stats.deleted == 0

    @pytest.mark.parametrize("others", ["of another student", "not synchronized"])
    @pytest.mark.parametrize("answer", ["a", "better"])
    def test_other_ids_and_other_answers(
        self, col, deck, students, confirm, others, answer
    ):
        """Other rows have the same questions, with the former answers or the new ones."""
        students("Ana")
        rows = self.rows("q")
        end = ["true", "Bia"] if "student" in others else ["false", "Ana"]
        same = [[f"draft {row[0]}", *row[1:3], *end] for row in rows]
        deck.sync(*rows, *same)
        before = self.everything(col)
        moved = [[str(n), row[1], "better", *row[3:]] for n, row in enumerate(rows, 2)]
        moved += [[*row[:2], answer, *end] for row in same]

        # Regression: nobody asked if no row had the former answers any more. So all notes
        # got the question of another one.
        stats = deck.sync(
            ["1", "new", "a", "true", "Ana"], *moved, confirm_replacement=confirm
        )

        assert confirm == [(self.DECK, 12, OTHER_IDS)]
        assert counts(stats) == {} and self.everything(col) == before

    @pytest.mark.parametrize("answer", ["a", "another one"])
    @pytest.mark.parametrize("removes", [False, True])
    def test_a_student_got_copies_of_the_rows(
        self, col, deck, students, confirm, answer, removes
    ):
        """Before, both had the same rows. The copies have other IDs."""
        students("Ana", "Bia", auto_remove_disabled_students=removes)
        rows = self.rows("q", range(1, 5), "Ana, Bia") + self.rows("q", range(5, 31))
        deck.sync(*rows)
        before = self.everything(col)
        copies = [[f"b {row[0]}", row[1], answer, "true", "Bia"] for row in rows[:4]]
        for row in rows[:4]:
            row[4] = "Ana"

        # Regression: nobody told that Bia has to start again with these questions, nor that
        # the notes with the reviews were deleted.
        stats = deck.sync(
            *rows, *copies, confirm_replacement=confirm, confirm_deletion=confirm
        )

        assert confirm == [(self.DECK, 4, OTHER_IDS)]
        assert counts(stats) == {} and self.everything(col) == before
        # The user gives them their former IDs back.
        same_ids = [[row[0].removeprefix("b "), *row[1:]] for row in copies]
        stats = deck.sync(*same_ids, *rows, confirm_replacement=confirm)
        assert len(confirm) == 1 and stats.created == stats.deleted == 0
        assert deck.notes()["Bia_4"]["ANSWER"] == answer
        # Or both share the rows again.
        for row in rows[:4]:
            row[4] = "Bia, Ana"
        # Regression: the question only told about the former IDs, which are there twice then.
        # So each synchronization reported an error.
        stats = deck.sync(*rows, confirm_replacement=confirm)
        assert len(confirm) == 1 and not stats.warnings
        assert counts(stats).keys() <= {"updated", "unchanged"}
        assert "names into its 'STUDENTS' cell" in _REPLACEMENTS[OTHER_IDS].details

    @pytest.mark.parametrize("count", [3, 7])
    @pytest.mark.parametrize("column", ["question", "answer", "topic"])
    def test_copies_that_are_adapted_later(self, deck, confirm, column, count):
        """The user has agreed that this student starts again with them."""
        headers = (*HEADERS, "TOPIC")
        rows = [[*row, "Heart"] for row in self.rows("q", student="Ana, Bia")]
        for row in rows:
            row[2] = f"answer {row[0]}"
        deck.sync(*rows, headers=headers)
        copies = [[f"b {row[0]}", *row[1:4], "Bia", row[5]] for row in rows]
        for row in rows:
            row[4] = "Ana"
        confirm.reply = True
        stats = deck.sync(*rows, *copies, headers=headers, confirm_replacement=confirm)
        assert confirm == [(self.DECK, 12, OTHER_IDS)]
        assert counts(stats) == {"created": 12, "unchanged": 12}
        for row in copies[:count]:
            row[{"question": 1, "answer": 2, "topic": 5}[column]] = f"for {row[0]}"

        # Regression: if most were changed, the user was told again that these questions have
        # other IDs now.
        confirm.reply = False
        stats = deck.sync(*rows, *copies, headers=headers, confirm_replacement=confirm)

        assert len(confirm) == 1
        assert counts(stats) == {"updated": count, "unchanged": 24 - count}

    @pytest.mark.parametrize("other", ["Ana", "Bia"])
    @pytest.mark.parametrize("column", ["question", "answer", "topic"])
    def test_the_former_version_of_some_rows(self, deck, confirm, column, other):
        """It is still there, above the present one, with the same ID."""
        headers = (*HEADERS, "TOPIC")
        rows = [[*row, "Heart"] for row in self.rows("q")]
        for row in rows:
            row[2] = f"answer {row[0]}"
        deck.sync(*rows, headers=headers)
        former = [[*row[:4], other, row[5]] for row in rows[:3]]
        for row in rows[:3]:
            row[{"question": 1, "answer": 2, "topic": 5}[column]] = f"new {row[0]}"

        # Regression: the user was told that other rows have the IDs of these notes.
        stats = deck.sync(*former, *rows, headers=headers, confirm_replacement=confirm)

        assert not confirm
        new = {"created": 3} if other == "Bia" else {}
        assert counts(stats) == new | {"updated": 3, "unchanged": 9, "errors": 1}
        assert "Duplicate IDs" in stats.error_details[0]

    @staticmethod
    def about(concept, first=1, student="Ana", sync="true", answer="{} of {}"):
        """Makes rows with the questions that there are for each concept, which comes last."""
        names = enumerate(("Cause", "Symptoms", "Treatment", "Prognosis"), first)
        return [
            [str(i), f"{name}?", answer.format(name, concept), sync, student, concept]
            for i, name in names
        ]

    @pytest.mark.parametrize("enabled", [["Ana"], ["Ana", "Bia"]])
    @pytest.mark.parametrize("asthma", ["gone", "switched off", "for Bia"])
    @pytest.mark.parametrize("answer", ["{} of {}", "see the book"])
    def test_the_next_concept(self, deck, students, confirm, answer, asthma, enabled):
        """Each has the same questions. Ana only has the rows of one at a time."""
        students(*enabled)
        headers = (*HEADERS, "CONCEPT")
        rest = [[*row, ""] for row in self.rows("q", range(101, 131))]
        deck.sync(*self.about("Asthma", answer=answer), *rest, headers=headers)
        former = {
            "gone": [],
            "switched off": self.about("Asthma", sync="false", answer=answer),
            "for Bia": self.about("Asthma", student="Bia", answer=answer),
        }[asthma]
        rows = [*former, *self.about("Gout", 5, answer=answer), *rest]
        confirm.reply = True

        # Regression: the user was told that these questions have other IDs now.
        stats = deck.sync(
            *rows,
            headers=headers,
            confirm_replacement=confirm,
            confirm_deletion=lambda *_: True,
        )

        # If only the concept is another one, it may be the same one with another name.
        is_asked = (asthma, answer) == ("gone", "see the book")
        assert confirm == [(self.DECK, 4, OTHER_IDS)] * is_asked
        assert stats.deleted == (4 if asthma == "gone" else 0)
        assert stats.created == (8 if (asthma, len(enabled)) == ("for Bia", 2) else 4)
        assert stats.updated == 0 and stats.unchanged == 30

    def lessons(self, *names, answer="{} of {}"):
        """
        Numbers the rows and the lessons from 1. Each lesson has the same questions, and its
        concept is only its number.
        """
        rows = [
            row
            for name in names
            for row in self.about(name, sync="true", answer=answer)
        ]
        return [
            [str(i + 1), *row[1:5], f"Lesson {i // 4 + 1}", f"{row[1]} {row[5]}"]
            for i, row in enumerate(rows)
        ]

    @pytest.mark.parametrize("answer", ["{} of {}", "see below"])
    @pytest.mark.parametrize(
        ("names", "count"), [("nabc", 12), ("anbc", 8), ("acb", 8), ("ac", 4)]
    )
    def test_the_numbers_of_lessons(self, col, deck, confirm, names, count, answer):
        """The user has inserted, moved or deleted one, and numbered everything again."""
        headers = (*HEADERS, "CONCEPT", "COMPLEMENTARY INFO")
        former = self.lessons(*"abc", answer=answer)
        deck.sync(*former, headers=headers)
        before = self.everything(col)
        rows = self.lessons(*names, answer=answer)

        # Regression: nobody asked, and the reviews went on with the cards of other lessons.
        stats = deck.sync(*rows, headers=headers, confirm_replacement=confirm)

        assert confirm == [(self.DECK, count, OTHER_IDS)]
        assert counts(stats) == {} and self.everything(col) == before
        # The rows get their former IDs back. So only the lessons have other numbers now.
        ids = {row[-1]: row[0] for row in former}
        rows = [[ids.get(row[-1], f"new {row[0]}"), *row[1:]] for row in rows]
        stats = deck.sync(
            *rows,
            headers=headers,
            confirm_replacement=confirm,
            confirm_deletion=lambda *_: True,
        )
        # Regression: without telling answers, the user was told that these are other IDs.
        assert len(confirm) == 1
        assert stats.created == (4 if "n" in names else 0)
        assert stats.deleted == (4 if names == "ac" else 0)
        texts = {note["ID"]: note[headers[-1]] for note in deck.notes().values()}
        assert texts == {f"Ana_{row[0]}": row[-1] for row in rows}

    @pytest.mark.parametrize(("column", "value"), [(3, "false"), (4, "Bia")])
    def test_a_new_lesson_above_those_that_are_over(
        self, col, deck, students, confirm, column, value
    ):
        """They are switched off, or for another student. The new one has their first IDs."""
        students("Ana")
        headers = (*HEADERS, "CONCEPT", "COMPLEMENTARY INFO")
        deck.sync(*self.lessons(*"abc"), headers=headers)
        before = self.everything(col)
        rows = self.lessons(*"nabc")
        for row in rows[4:]:
            row[column] = value

        # Regression: nobody asked, and the reviews went on with the new lesson.
        stats = deck.sync(*rows, headers=headers, confirm_replacement=confirm)

        assert confirm == [(self.DECK, 12, OTHER_IDS)]
        assert counts(stats) == {} and self.everything(col) == before

    def test_a_noun_above_and_new_examples(self, col, deck, confirm):
        """All have the same question, and few answers. The IDs are the numbers of the rows."""
        headers = (*HEADERS, "CONCEPT", "EXAMPLE 1")
        nouns = ["der Tisch", "die Lampe", "das Haus", "der Baum", "die Katze"]

        def rows(nouns, example=""):
            texts = [(*noun.split(), example.format(noun)) for noun in nouns]
            return [
                [str(i), "Gender?", answer, "true", "Ana", noun, text]
                for i, (answer, noun, text) in enumerate(texts, 1)
            ]

        deck.sync(*rows(nouns), headers=headers)
        before = self.everything(col)

        # Regression: nobody asked, and the reviews went on with other nouns.
        stats = deck.sync(
            *rows(["die Milch", *nouns], "{} here"),
            headers=headers,
            confirm_replacement=confirm,
        )

        assert confirm == [(self.DECK, 5, OTHER_IDS)]
        assert counts(stats) == {} and self.everything(col) == before
        # Below the others, it changes none of their IDs.
        stats = deck.sync(
            *rows([*nouns, "die Milch"], "{} here"),
            headers=headers,
            confirm_replacement=confirm,
        )
        assert len(confirm) == 1
        assert counts(stats) == {"created": 1, "updated": 5}

    @pytest.mark.parametrize("removes", [False, True])
    def test_copies_with_a_topic_of_their_own(
        self, col, deck, students, confirm, removes
    ):
        """Before, both had the same rows. Then the user has made some for one of them."""
        students("Ana", "Bia", auto_remove_disabled_students=removes)
        headers = (*HEADERS, "TOPIC")
        rows = [[*row, "Heart"] for row in self.rows("q", range(1, 31), "Ana, Bia")]
        for row in rows:
            row[2] = f"answer {row[0]}"
        deck.sync(*rows, headers=headers)
        before = self.everything(col)
        copies = [[f"b {row[0]}", *row[1:4], "Bia", "For Bia"] for row in rows[:8]]
        for row in rows[:8]:
            row[4] = "Ana"

        # Regression: nobody told that Bia has to start again with these questions, nor that
        # the notes with the reviews were deleted.
        stats = deck.sync(
            *rows,
            *copies,
            headers=headers,
            confirm_replacement=confirm,
            confirm_deletion=confirm,
        )

        assert confirm == [(self.DECK, 8, OTHER_IDS)]
        assert counts(stats) == {} and self.everything(col) == before

    @pytest.mark.parametrize(
        "text",
        [("Is {} true?", ""), ("{{{{c1::Statement}}}} {}", "")],
        ids=["yes", "c1"],
    )
    @pytest.mark.parametrize("others", ["for Bia", "switched off", "above"])
    def test_another_name_of_a_topic(self, deck, confirm, text, others):
        """The answers, or the clozes, tell that these are the same cards."""
        headers = (*HEADERS, "TOPIC")
        question, _ = text

        def rows(topic, first=1, sync="true", student="Ana"):
            answers = ("", "") if "c1" in question else ("yes", "no")
            return [
                [
                    str(i + first),
                    question.format(i),
                    answers[i % 2],
                    sync,
                    student,
                    topic,
                ]
                for i in range(12)
            ]

        former = {
            "for Bia": rows("Heart", 101, student="Bia"),
            "switched off": rows("Heart", 101, "false"),
            "above": rows("Heart"),
        }[others]
        deck.sync(*former, *rows("Heart"), headers=headers)

        # Regression: the user was told that the questions have other IDs, or that other rows
        # have their IDs, and nothing was synchronized.
        stats = deck.sync(
            *former, *rows("Cor"), headers=headers, confirm_replacement=confirm
        )

        assert not confirm
        assert stats.updated == 12 and stats.created == 0

    def test_two_students_change_their_concepts(self, deck, confirm):
        headers = (*HEADERS, "CONCEPT")
        rows = self.about("Asthma") + self.about("Gout", 5, "Bia")
        deck.sync(*rows, headers=headers)
        for row in rows:
            row[4] = "Ana" if row[4] == "Bia" else "Bia"

        # Regression: the user was told that the questions of these notes have other IDs.
        stats = deck.sync(*rows, headers=headers, confirm_replacement=confirm)

        assert not confirm
        assert counts(stats) == {"created": 8}

    def test_deleted_rows_with_the_questions_of_others(self, deck, students, confirm):
        """Those of another concept are for a student who is not enabled."""
        students("Ana")
        headers = (*HEADERS, "CONCEPT")
        rest = [[*row, ""] for row in self.rows("q", range(101, 131))]
        rows = [*rest, *self.about("Gout", 5, "Bia")]
        deck.sync(*rows, *self.about("Asthma"), headers=headers)

        # Regression: the user was asked about it, as if the questions had other IDs.
        stats = deck.sync(*rows, headers=headers, confirm_deletion=confirm)

        assert not confirm
        assert counts(stats) == {"deleted": 4, "unchanged": 30}

    def test_better_answers_to_questions_for_each_concept(self, deck, confirm):
        """Those of the other student have the same IDs, and still the former answers."""
        headers = (*HEADERS, "CONCEPT")

        def rows(student, answer="{} of {}"):
            asthma = self.about("Asthma", 1, student, answer=answer)
            return [*asthma, *self.about("Gout", 5, student, answer=answer)]

        deck.sync(*rows("Bia"), *rows("Ana"), headers=headers)

        # Regression: the user was told that other rows have the IDs of these notes.
        stats = deck.sync(
            *rows("Bia"),
            *rows("Ana", "better {} of {}"),
            headers=headers,
            confirm_replacement=confirm,
        )

        assert not confirm
        assert stats.updated == stats.unchanged == 8

    def test_another_name_of_the_topic_and_other_ids(self, col, deck, confirm):
        """The answers are still the same. So these are no other cards."""
        headers = (*HEADERS, "TOPIC")
        rows = [[*row, "Heart"] for row in self.rows("q")]
        for row in rows:
            row[2] = f"answer {row[0]}"
        deck.sync(*rows, headers=headers)
        before = self.everything(col)
        rows.insert(0, ["", "new", "new", "true", "Ana", ""])
        moved = [[str(n), *row[1:5], "Cardiology"] for n, row in enumerate(rows, 1)]

        stats = deck.sync(*moved, headers=headers, confirm_replacement=confirm)

        assert confirm == [(self.DECK, 12, OTHER_IDS)]
        assert counts(stats) == {} and self.everything(col) == before

    @pytest.mark.parametrize(("count", "is_asked"), [(3, False), (12, True)])
    def test_the_former_rows_with_other_ids(self, col, deck, confirm, count, is_asked):
        """
        They are switched off. If only a few of the others have the same answers in other
        words, they are the same cards. But all may be the same words in another language.
        """
        german = [[str(i), f"Wort {i}", f"word {i}", "true", "Ana"] for i in self.IDS]
        deck.sync(*german)
        before = self.everything(col)
        former = [[f"de {row[0]}", *row[1:3], "false", "Ana"] for row in german]
        rows = [[*row] for row in german]
        for row in rows[:count]:
            row[1] = f"palavra {row[0]}"

        # Regression: the user was also asked if they had only corrected a few.
        stats = deck.sync(*former, *rows, confirm_replacement=confirm)

        assert confirm == [(self.DECK, 12, OTHER_IDS)] * is_asked
        if is_asked:
            assert counts(stats) == {} and self.everything(col) == before
        else:
            assert counts(stats) == {"updated": 3, "unchanged": 9}

    def test_copies_of_rows_that_are_switched_off(self, deck, confirm):
        """The user may not know that notes belong to the ID, and not to the question."""
        rows = self.rows("q")
        deck.sync(*rows)
        off = [[*row[:3], "false", "Ana"] for row in rows]
        copies = [[f"2026-{row[0]}", *row[1:]] for row in rows]

        # Regression: each question was there twice, and nobody told.
        stats = deck.sync(*off, *copies, confirm_replacement=confirm)

        assert confirm == [(self.DECK, 12, OTHER_IDS)] and counts(stats) == {}
        confirm.reply = True
        stats = deck.sync(*off, *copies, confirm_replacement=confirm)
        assert counts(stats) == {"created": 12}
        # That does not matter any more.
        copies[0][1] = "corrected"
        stats = deck.sync(*off, *copies, confirm_replacement=confirm)
        assert counts(stats) == {"updated": 1, "unchanged": 11}
        assert len(confirm) == 2

    @pytest.mark.parametrize("name", ["Ana_B", "ana", "Ana B"])
    def test_names_that_are_almost_the_same(self, col, deck, students, confirm, name):
        """Those of Ana have the same questions, but tell nothing about this student."""
        students("Ana", name)
        rows = self.rows("q", student=name)
        others = [[f"a {row[0]}", *row[1:4], "Ana"] for row in rows]
        deck.sync(*rows, *others)
        before = self.everything(col)
        rows.insert(0, ["", "new", "a", "true", name])
        moved = [[str(n), *row[1:]] for n, row in enumerate(rows, 1)]

        # Regression: nobody asked, and the notes got the questions of others.
        deck.sync(*moved, *others, confirm_replacement=confirm)

        assert confirm == [(self.DECK, 12, OTHER_IDS)]
        assert self.everything(col) == before

    @pytest.mark.parametrize("new", [1, 12])
    @pytest.mark.parametrize(
        ("column", "value"), [(3, "false"), (4, "Bia")], ids=["SYNC", "STUDENTS"]
    )
    def test_new_rows_above_a_unit_that_is_over(
        self, col, deck, students, confirm, column, value, new
    ):
        """
        The IDs are the numbers of the rows. Those of the last unit are not marked any more, or
        are for another student now. So its notes stay as they are.
        """
        students("Ana")
        rows = self.rows("q", range(1, 31))
        deck.sync(*rows)
        for row in rows[20:]:
            row[column] = value
        assert counts(deck.sync(*rows)) == {"unchanged": 20}
        rows[20:20] = self.rows("new", range(new))
        moved = [[str(n), *row[1:]] for n, row in enumerate(rows, 1)]
        before = self.everything(col)

        # Regression: their notes got the texts of the new rows, without a question.
        stats = deck.sync(*moved, confirm_replacement=confirm)

        assert confirm == [(self.DECK, 10, OTHER_IDS)]
        assert counts(stats) == {} and self.everything(col) == before
        confirm.reply = True
        assert deck.sync(*moved, confirm_replacement=confirm).updated
        # What the user has agreed to is over.
        stats = deck.sync(*moved, confirm_replacement=confirm)
        assert counts(stats) == {"unchanged": 20 + new}
        assert len(confirm) == 2

    def test_new_rows_above_those_of_one_student(self, deck, confirm):
        """Each has rows of their own with the same questions, which tell nothing."""
        rows = self.rows("q", range(1, 13))
        others = [
            [str(n + 12), row[1], "a", "true", "Bia"] for n, row in enumerate(rows, 1)
        ]
        deck.sync(*rows, *others)
        for row in others:
            row[3] = "false"
        others[:0] = self.rows("new", range(12), "Bia")
        moved = [[str(n), *row[1:]] for n, row in enumerate([*rows, *others], 1)]

        stats = deck.sync(*moved, confirm_replacement=confirm)

        assert confirm == [(self.DECK, 12, OTHER_IDS)]
        assert counts(stats) == {}

    @pytest.mark.parametrize(("count", "is_asked"), [(2, False), (3, True)])
    def test_rows_that_are_not_synchronized_have_other_ids(
        self, deck, confirm, count, is_asked
    ):
        """Their notes stay only because of these rows."""
        rows = self.rows("q", range(1, 31))
        deck.sync(*rows)
        for row in rows[-count:]:
            row[3] = "false"
        assert counts(deck.sync(*rows)) == {"unchanged": 30 - count}
        for row in rows[-count:]:
            row[0] = f"2026-{row[0]}"

        # Regression: they were deleted, with their reviews.
        stats = deck.sync(*rows, confirm_replacement=confirm, confirm_deletion=confirm)

        assert confirm == ([(self.DECK, count, 30, [])] if is_asked else [])
        assert stats.deleted == (0 if is_asked else count)

    def test_rows_of_one_student_are_not_synchronized(self, deck, confirm):
        """They have other IDs, too. The other student has the same questions."""
        rows, others = self.rows("q"), self.rows("q", range(20, 32), "Bia")
        for row, other in zip(rows, others, strict=True):
            other[1] = row[1]
        rest = self.rows("rest", range(100, 130))
        deck.sync(*rows, *others, *rest)
        off = [[f"2026-{row[0]}", *row[1:3], "false", "Ana"] for row in rows[:4]]

        # Regression: the notes of Ana were deleted without a question.
        stats = deck.sync(*off, *rows[4:], *others, *rest, confirm_deletion=confirm)

        assert confirm == [(self.DECK, 4, 54, [])]
        assert counts(stats) == {"unchanged": 50}

    def test_two_students_take_turns(self, col, deck, confirm):
        """With a new row, all that follow have the number of one of the other student."""
        rows = self.rows("q", range(1, 25))
        for row in rows[::2]:
            row[4] = "Bia"
        deck.sync(*rows)
        rows[6:6] = self.rows("new", [0])
        moved = [[str(n), *row[1:]] for n, row in enumerate(rows, 1)]
        before = self.everything(col)

        # Regression: the rows got new notes, and the old ones stayed next to them.
        stats = deck.sync(*moved, confirm_replacement=confirm)

        assert confirm == [(self.DECK, 18, OTHER_IDS)]
        assert counts(stats) == {} and self.everything(col) == before

    @pytest.mark.parametrize("change", ["clozes", "reverse", "answers", "nothing"])
    def test_notes_that_stayed_after_a_yes(self, deck, confirm, change):
        """
        There are rows for another student at the top now, and all have new numbers. So nothing
        asks for the former notes any more. What the user changes in the rows afterwards does
        not mean that they have other IDs.
        """
        rows = [[*row, ""] for row in self.rows("q", range(1, 7))]
        headers = (*HEADERS, "REVERSE")
        deck.sync(*rows, headers=headers)
        rows = [[str(n), *row[1:]] for n, row in enumerate(rows, 7)]
        others = [[*row, ""] for row in self.rows("new", range(1, 7), "Bia")]
        confirm.reply = True
        stats = deck.sync(*others, *rows, headers=headers, confirm_replacement=confirm)
        assert confirm == [(self.DECK, 6, OTHER_IDS)]
        assert counts(stats) == {"created": 12}

        for row in rows:
            if change == "clozes":
                row[1] = f"{{{{c1::{row[1]}}}}}"
            elif change == "reverse":
                row[5] = "true"
            elif change == "answers":
                row[2] = "better"
        for _ in range(2):
            stats = deck.sync(
                *others, *rows, headers=headers, confirm_replacement=confirm
            )
        assert len(confirm) == 1
        assert counts(stats) == {"unchanged": 18 if change == "reverse" else 12}

    def test_reverse_notes_that_stayed_after_a_yes(self, deck, confirm):
        """Their rows have other IDs now, and are switched off. The new ones have no REVERSE."""
        headers = (*HEADERS, "REVERSE")
        rows = [[*row, "true"] for row in self.rows("q", range(1, 7))]
        deck.sync(*rows, headers=headers)
        rows = [
            *([*row, ""] for row in self.rows("new", range(1, 7))),
            *([str(n), *row[1:3], "", *row[4:]] for n, row in enumerate(rows, 7)),
        ]
        confirm.reply = True
        stats = deck.sync(*rows, headers=headers, confirm_replacement=confirm)
        assert confirm == [(self.DECK, 12, OTHER_IDS)]
        assert counts(stats) == {"updated": 6}

        # They do not matter any more, or every synchronization would ask again.
        stats = deck.sync(*rows, headers=headers, confirm_replacement=confirm)
        assert len(confirm) == 1
        assert counts(stats) == {"unchanged": 6}

    def test_only_the_reverse_notes_are_left(self, col, deck, confirm):
        """The user has deleted the others. Now other rows have the IDs."""
        headers = (*HEADERS, "REVERSE")
        rows = [[*row, "true"] for row in self.rows("q", range(1, 7))]
        deck.sync(*rows, headers=headers)
        notes = deck.notes()
        basic = [notes[key].id for key in notes if not key.endswith("_REV")]
        col.remove_notes(basic)
        before = self.everything(col)
        rows = [
            *([*row, "true"] for row in self.rows("new", range(1, 7))),
            *([str(n), *row[1:3], "", *row[4:]] for n, row in enumerate(rows, 7)),
        ]

        stats = deck.sync(*rows, headers=headers, confirm_replacement=confirm)

        assert confirm == [(self.DECK, 6, OTHER_IDS)]
        assert counts(stats) == {} and self.everything(col) == before

    def test_another_student_since_the_rows_were_numbered_again(
        self, deck, students, confirm
    ):
        """The notes of the first one stay. They only matter if this one is back."""
        students("Ana")
        rows = self.rows("q", student="Ana, Bia")
        deck.sync(*rows)
        moved = [[str(n % 12 + 1), *row[1:]] for n, row in enumerate(rows, 1)]

        students("Bia")
        stats = deck.sync(*moved, confirm_replacement=confirm)

        assert not confirm
        assert counts(stats) == {"created": 12}
        students("Ana", "Bia")
        assert not counts(deck.sync(*moved, confirm_replacement=confirm))
        assert confirm == [(self.DECK, 12, OTHER_IDS)]

    def test_a_subdeck_that_the_user_moved(self, col, deck, confirm):
        """Its notes are where the add-on puts those of a spreadsheet, but in another deck."""
        rows = self.rows("q", range(30))
        deck.sync(*rows)
        col.decks.rename(col.decks.id("Sheets2Anki::Biology::Ana"), "Exam::Ana")
        new = range(30, 33)
        deck.sync(*rows, *self.rows("new", new))

        # Regression: only the new ones counted, so the user was told that almost all
        # questions are others now.
        stats = deck.sync(
            *rows, *self.rows("corrected", new), confirm_replacement=confirm
        )

        assert not confirm
        assert counts(stats) == {"unchanged": 30, "updated": 3}

    @pytest.mark.parametrize("gid", [None, "0"])
    @pytest.mark.parametrize("name", ["Exam::Ana", "Sheets2Anki::Old::Ana", "Mine"])
    def test_an_earlier_unit_in_another_place(
        self, col, connect, students, confirm, gid, name
    ):
        """The user has dragged the subdeck of the student to another deck."""
        students("Ana")
        deck = connect(gid=gid)
        rest = self.rows("rest", range(21, 41))
        deck.sync(*self.rows("old"))
        col.decks.rename(col.decks.id(f"{self.DECK}::Ana"), name)
        deck.sync(*rest)
        deck.sync(*self.rows("new"), *rest)
        before = self.everything(col)

        # Regression: nobody asked if its name still looks like that of a subdeck of the
        # add-on. So the new notes got the questions of the old ones.
        stats = deck.sync(*self.rows("old"), *rest, confirm_replacement=confirm)

        assert confirm == [(self.DECK, 12, OTHER_NOTES)]
        assert counts(stats) == {} and self.everything(col) == before

    @pytest.mark.parametrize("count", [2, 3, 9])
    @pytest.mark.parametrize("keeps_others", [False, True])
    def test_an_earlier_unit_is_back(
        self, col, connect, students, confirm, count, keeps_others
    ):
        """
        The user had moved its notes to another deck before their rows were gone. Those of the
        present unit may still be there, but switched off.
        """
        students("Ana")
        deck = connect(gid="0")

        def move():
            notes = deck.notes()
            cards = [notes[f"Ana_{n}"].cards()[0].id for n in range(1, count + 1)]
            col.set_deck(cards, col.decks.id("Mine"))
            return {col.get_card(card_id).nid for card_id in cards}

        rows = self.rows("old")
        deck.sync(*rows)
        old = move()
        deck.sync(*rows[count:])
        new = self.rows("new", range(1, count + 1))
        assert deck.sync(*new, *rows[count:]).created == count
        before = self.everything(col)
        if keeps_others:
            rows = [*([*row[:3], "false", "Ana"] for row in new), *rows]

        # Regression: the new notes got the questions of the old ones, which are still there.
        stats = deck.sync(*rows, confirm_replacement=confirm)

        is_asked = count >= 3
        assert confirm == [(self.DECK, count, OTHER_NOTES)] * is_asked
        stats.errors = 0  # "Duplicate IDs", if the others are there
        if not is_asked:
            assert counts(stats) == {"updated": count, "unchanged": 12 - count}
            return
        assert counts(stats) == {} and self.everything(col) == before
        assert f"the questions of {count} notes in other decks" in stats.warnings[0]
        # The user moves the new ones, too.
        new = move()
        stats = deck.sync(*rows, confirm_replacement=confirm)
        stats.errors = 0
        assert counts(stats) == {"unchanged": 12} and len(confirm) == 1
        questions = {i: col.get_note(i)["QUESTION"].split()[0] for i in old | new}
        assert questions == dict.fromkeys(old, "old") | dict.fromkeys(new, "new")

    @pytest.fixture(params=["switched off", "for another student", "above", "disabled"])
    def with_old_rows(self, request, students):
        """Adds the rows of the last unit to those of the next one, which have the same IDs."""

        def add(rows, new):
            sync, student = "true", "Ana"
            if request.param == "switched off":
                sync = "false"
            elif request.param != "above":
                student = "Bia"
            if request.param == "disabled":
                students("Ana")
            return [*([*row[:3], sync, student] for row in rows), *new]

        return add

    @pytest.mark.parametrize("gid", [None, "0"])
    @pytest.mark.parametrize("count", [2, 3, 12])
    def test_new_rows_with_the_same_ids(
        self, col, connect, students, confirm, with_old_rows, gid, count
    ):
        """The former rows are still there, but are not synchronized for Ana any more."""
        students("Ana", "Bia")
        deck = connect(gid=gid)
        rows = self.rows("old")
        deck.sync(*rows)
        notes = {note.id: text for text, note in deck.notes().items()}
        before = self.everything(col)
        numbers = range(1, count + 1)
        new = with_old_rows(rows[:count], self.rows("new", numbers)) + rows[count:]

        # Regression: the notes got the new questions, and the user only read about "Duplicate
        # IDs". Without the new rows, they would have stayed.
        stats = deck.sync(*new, confirm_replacement=confirm)

        if count == 2:
            assert not confirm and stats.updated == 2
            return
        assert confirm == [(self.DECK, count, SAME_IDS)]
        assert counts(stats) == {"errors": 1}
        assert f"other rows have the IDs of {count} notes" in stats.warnings[0]
        assert self.everything(col) == before
        # The user gives the new rows other IDs.
        moved = with_old_rows(rows[:count], self.rows("new", range(21, 21 + count)))
        stats = deck.sync(*moved, *rows[count:], confirm_replacement=confirm)
        assert len(confirm) == 1 and stats.deleted == stats.updated == 0
        assert {i: col.get_note(i)["ID"] for i in notes} == notes
        assert deck.notes()["Ana_1"]["QUESTION"] == "old 1"
        assert deck.notes()["Ana_21"]["QUESTION"] == "new 21"

    def test_new_rows_in_other_words(self, col, deck, confirm):
        """The user has kept the former ones, but switched off."""
        rows = self.rows("old")
        deck.sync(*rows)
        off = [[*row[:3], "false", row[4]] for row in rows]
        new = self.rows("new")
        confirm.reply = True

        assert deck.sync(*off, *new, confirm_replacement=confirm).updated == 12

        assert confirm == [(self.DECK, 12, SAME_IDS)]
        # The note belongs to the new row from then on, wherever the other one is.
        for present in (off + new, new + off, new):
            stats = deck.sync(*present, confirm_replacement=confirm)
            assert stats.unchanged == 12
        # But if only the former ones are left, their IDs lead to other questions again.
        deck.sync(*rows, confirm_replacement=confirm)
        assert confirm[1:] == [(self.DECK, 12, OTHER_QUESTIONS)]

    @pytest.mark.parametrize("gid", [None, "0"])
    @pytest.mark.parametrize("question", ["Definition?", ""])
    @pytest.mark.parametrize("change", ["other IDs", "same IDs"])
    def test_rows_with_the_same_question(
        self, col, connect, students, confirm, gid, question, change
    ):
        """The concept on the card tells which one is meant. Only the answers differ here."""
        students("Ana")
        deck = connect(gid=gid)

        def make(names, sync="true"):
            rows = enumerate(names, 1)
            return [[str(i), question, name, sync, "Ana"] for i, name in rows]

        names = [f"concept {i}" for i in range(20)]
        deck.sync(*make(names))
        before = self.everything(col)
        if change == "other IDs":
            rows, reason = make(["new", *names]), OTHER_IDS
        else:
            others = [f"other {i}" for i in range(20)]
            rows, reason = make(names, "false") + make(others), SAME_IDS

        # Regression: nobody asked, and all notes got the answer of another concept.
        deck.sync(*rows, confirm_replacement=confirm)

        assert confirm == [(self.DECK, 20, reason)]
        assert self.everything(col) == before
        # To correct the answers is no such change.
        corrected = make([f"{name}, corrected" for name in names])
        assert deck.sync(*corrected, confirm_replacement=confirm).updated == 20
        assert len(confirm) == 1

    @pytest.mark.parametrize("change", ["other IDs", "same IDs"])
    @pytest.mark.parametrize("style", ["statements", "no answers", "clozes"])
    def test_rows_with_the_same_question_and_answer(
        self, col, deck, confirm, style, change
    ):
        """
        The concept is a statement that is right or wrong, or the only thing that is on the
        card. Or each row hides another word of a sentence.
        """
        words = [f"word{i:02}" for i in range(40)]
        sentence = " ".join(words)

        def make(words, sync="true"):
            """Makes rows with ID, QUESTION, ANSWER, SYNC, STUDENTS and CONCEPT."""
            for i, word in enumerate(words, 1):
                if style == "clozes":
                    hidden = sentence.replace(word, f"{{{{c1::{word}}}}}")
                    yield [str(i), hidden, "", sync, "Ana", ""]
                else:
                    answer = "" if style == "no answers" else str(i % 3 == 0)
                    yield [str(i), "Definition?", answer, sync, "Ana", word]

        headers = (*HEADERS, "CONCEPT")
        before = [*make(words[:20])]
        deck.sync(*before, headers=headers)
        everything = self.everything(col)
        if change == "other IDs":
            rows = [*make([words[30], *words[:20]])]
            for row, former in zip(rows[1:], before, strict=True):
                row[2] = former[2]
        else:
            rows = [*make(words[:20], "false"), *make(words[20:])]

        # Regression: nobody asked, and the reviews of each went on with another card.
        deck.sync(*rows, headers=headers, confirm_replacement=confirm)

        reason = OTHER_IDS if change == "other IDs" else SAME_IDS
        assert confirm == [(self.DECK, 20, reason)]
        assert self.everything(col) == everything
        # To correct the statements, or to add an answer, is no such change.
        for row in before:
            row[2] += "."
            row[5] += "."
        stats = deck.sync(*before, headers=headers, confirm_replacement=confirm)
        assert counts(stats) == {"updated": 20} and len(confirm) == 1

    def test_the_same_words_in_another_language(self, col, deck, confirm):
        """Those of the last course are switched off, and the others have the same IDs."""

        def make(language, sync):
            words = enumerate(["house", "tree", "car", "dog"], 1)
            return [[str(i), w, f"{language} {w}", sync, "Ana"] for i, w in words]

        deck.sync(*make("German", "true"))
        before = self.everything(col)
        rows = make("German", "false") + make("Spanish", "true")

        # Regression: nobody asked, because the questions are the same.
        deck.sync(*rows, confirm_replacement=confirm)

        assert confirm == [(self.DECK, 4, SAME_IDS)]
        assert self.everything(col) == before

    def test_rows_with_the_same_question_are_switched_off(self, col, deck, confirm):
        """They also have other IDs now. No note is to be changed, but all would be deleted."""
        rows = [[str(i), "Definition?", f"a{i}", "true", "Ana"] for i in range(1, 9)]
        others = self.rows("q", range(101, 141))
        deck.sync(*rows, *others)
        moved = [[f"0{number}", *row[:2], "false", "Ana"] for number, *row in rows]

        # Regression: they were deleted without a question.
        deck.sync(*moved, *others, confirm_deletion=confirm)

        assert confirm == [(self.DECK, 8, 48, [])]

    def test_copies_that_the_user_made(self, col, deck, confirm):
        """They have no IDs, so they do not tell whether the rows have other ones now."""
        rows = self.rows("q")
        deck.sync(*rows)
        for note in deck.notes().values():
            copy = col.new_note(note.note_type())
            copy["QUESTION"] = note["QUESTION"]
            col.add_note(copy, col.decks.id("Mine"))
            col.remove_notes([note.id])

        stats = deck.sync(*rows, confirm_replacement=confirm)

        assert counts(stats) == {"created": 12}
        assert not confirm

    def test_old_notes_in_a_deck_of_the_user(self, col, deck, confirm):
        """They do not count if another note tells that this is still the same tab."""
        confirm.reply = True
        rows = self.rows("q")
        deck.sync(*rows)
        cards = [note.cards()[0].id for note in deck.notes().values()]
        col.set_deck(cards, col.decks.id("Mine"))
        new = [[str(n + 100), *row[1:]] for n, row in enumerate(rows, 1)]
        assert deck.sync(*new, confirm_replacement=confirm).created == 12
        assert len(confirm) == 1

        new[0][1] = "corrected"
        stats = deck.sync(*new, confirm_replacement=confirm)

        assert counts(stats) == {"updated": 1, "unchanged": 11}
        assert len(confirm) == 1

    @pytest.mark.parametrize("change", ["students", "rows"])
    def test_nothing_is_synchronized(self, deck, students, confirm, change):
        """Then no question ends up with other reviews."""
        rows = self.rows("q")
        deck.sync(*rows)
        moved = [[str(n % 12 + 1), *row[1:]] for n, row in enumerate(rows, 1)]
        if change == "students":
            students("Bia")
        else:
            moved = [[*row[:3], "false", *row[4:]] for row in moved]

        stats = deck.sync(*moved, confirm_replacement=confirm)

        assert not confirm
        assert not stats.has_changes()

    def test_notes_the_user_kept_before_do_not_count(self, deck, confirm):
        """The add-on asks about these again anyway."""
        rows = self.rows("q", range(40))
        deck.sync(*rows)
        assert cols.KEPT_TAG in deck.sync(rows[0]).warnings[0]

        rows[0][1] = "corrected"
        stats = deck.sync(rows[0], confirm_replacement=confirm)

        assert not confirm
        assert counts(stats) == {"updated": 1}

    @pytest.mark.parametrize(
        ("gid", "count", "off"), [(None, 3, 0), ("0", 10, 0), ("0", 10, 6)]
    )
    def test_notes_the_user_kept_are_no_proof(
        self, col, connect, students, confirm, gid, count, off
    ):
        """
        Their rows are back. That does not mean that the other notes in the deck are from
        these rows, too. Some of these may not be synchronized any more.
        """
        students("Ana")
        deck = connect(gid=gid)
        rows = self.rows("first", range(1, 31))
        deck.sync(*rows)
        second = self.rows("second", range(1, count + 1))
        stats = deck.sync(*second, confirm_replacement=lambda *_: True)
        assert counts(stats) == {"updated": count}
        before = self.everything(col)
        for row in rows[count - off : count]:
            row[3] = "false"

        # Regression: the notes of the second rows got the questions of the first ones.
        stats = deck.sync(*rows, confirm_replacement=confirm)

        assert confirm == [(self.DECK, count, OTHER_QUESTIONS)]
        assert counts(stats) == {} and self.everything(col) == before

    def test_notes_that_stay_do_not_count(self, deck, students, confirm):
        """Those of a disabled student stay as they are, whatever the rows say."""
        deck.sync(*self.rows("q", student="Ana, Bia"))
        students("Ana")
        deck.sync(*self.rows("new", student="Bia"), *self.rows("mine", range(20, 23)))

        rows = [*self.rows("mine", [20]), *self.rows("corrected", [21, 22])]
        stats = deck.sync(
            *self.rows("new", student="Bia"), *rows, confirm_replacement=confirm
        )

        assert not confirm
        assert counts(stats) == {"updated": 2, "unchanged": 1}

    def test_what_is_only_judged_once(self, col, deck, confirm):
        """
        Which notes in other decks are ours is decided in the first sync after an update,
        and then remembered. The questions of another tab must not decide.
        """
        rows = self.rows("old", range(1, 31))
        deck.sync(*rows)
        notes = deck.notes()
        cards = [notes[f"Ana_{i}"].cards()[0].id for i in range(1, 6)]
        col.set_deck(cards, col.decks.id("Difficult"))
        deck.as_in_303()

        deck.sync(*self.rows("new", range(1, 31)), confirm_replacement=confirm)

        assert len(confirm) == 1
        assert deck.info["unclear_notes"] == {}
        rows[0][1] = "corrected"
        stats = deck.sync(*rows, confirm_replacement=confirm)
        assert counts(stats) == {"unchanged": 29, "updated": 1}

    def test_what_a_refused_sync_found_out(self, deck, confirm):
        """The settings were lost, and half of the rows are numbered again."""
        rows = self.rows("q", range(1, 27))
        deck.sync(*rows, *self.rows("q", (30, 31), "Bia"))
        deck.as_in_303(note_types={})
        before = deck.info
        corrected = self.rows("corrected", (30, 31), "Bia")
        moved = [["1", "new", "a", "true", "Ana"], *rows[13:]]
        moved += [[str(i), *row[1:]] for i, row in enumerate(rows[:12], 2)]

        stats = deck.sync(*moved, *corrected, confirm_replacement=confirm)

        assert confirm == [(self.DECK, 12, OTHER_IDS)] and counts(stats) == {}
        assert deck.info == before | {"deletion_declined": True}
        # Regression: the settings knew the note type of Ana from then on. So the other one
        # counted as that of another spreadsheet, and Bia got new notes.
        stats = deck.sync(*rows, *corrected, confirm_replacement=confirm)
        assert counts(stats) == {"unchanged": 26, "updated": 2}
