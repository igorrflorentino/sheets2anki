"""
Two computers with the same collection, as if both always synchronized with AnkiWeb.

Each has settings of its own, so it does not know what the other one connected. Everything
goes through the window that connects a spreadsheet, and the whole synchronization.
"""

import functools

import pytest

from src import anki_ops
from src import backup_system
from src import config_manager as cm
from src import deck_manager
from src.decks import own_area
from src.note_type_marks import Marks
from src.sync import syncDecks
from tests import tabs
from tests.backups import old_backup
from tests.conftest import without_marks
from tests.tabs import rows
from tests.tabs import sync

pytestmark = pytest.mark.integration

FIRST, SECOND = "Sheets2Anki::Biology", "Sheets2Anki::Biology_2"


class Questions(list):
    """
    What the add-on asked. The user says yes to everything, or no, or only no to the question
    with the title ``refused``.
    """

    reply = True
    refused = None

    def ask(self, _parent, title, text, detailed_text="", **_):
        self.append(f"{title}\n{text}\n{detailed_text}")
        return self.reply and title != self.refused


@pytest.fixture(autouse=True)
def asked(monkeypatch):
    questions = Questions()
    monkeypatch.setattr("src.styled_messages.StyledMessageBox.question", questions.ask)
    return questions


@pytest.fixture
def use(col, students):
    """Goes to another computer: ``use("B")``. The first one is A."""
    settings, present = {}, ["A"]

    def switch(name):
        settings[present.pop()] = cm.get_meta()
        present.append(name)
        cm.save_meta(settings.get(name) or cm.complete_meta({}))
        if name not in settings:
            prepare()

    def prepare():
        students("Ana", "Bia")
        cm.set_auto_backup_config(enabled=False)

    prepare()
    return switch


@pytest.fixture
def publish(web):
    """Publishes the questions of some rows as a spreadsheet, and returns its link."""
    return functools.partial(tabs.publish, web)


@pytest.fixture
def delete_deck(monkeypatch):
    """Disconnects a spreadsheet, and deletes its local data."""

    def delete(link):
        choice = (True, [link], True)
        monkeypatch.setattr(deck_manager, "show_disconnect_dialog", lambda _: choice)
        deck_manager.removeRemoteDeck()

    return delete


@pytest.fixture
def content(col, study):
    """Studies new notes, and returns the text and the reviews of all notes."""

    def notes():
        found = {}
        for note in map(col.get_note, col.find_notes("")):
            [card] = note.cards()
            found[note.id] = (note["ID"], note["QUESTION"], card.reps or 7)
            if not card.reps:
                study(note)
        return found

    return notes


def in_deck(col, sheet_id):
    """Returns what the questions in the deck of a spreadsheet begin with."""
    area = own_area(col, sheet_id)
    return {
        col.get_note(note_id)["QUESTION"].split()[0]
        for note_id in anki_ops.note_ids_in_decks(col, area)
    }


class TestTheSameSpreadsheet:
    """Its notes are never made again, whichever of the computers made them."""

    @pytest.mark.parametrize("title", ["Biology", "Medicine"])
    @pytest.mark.parametrize("corrected", [0, 5, 10])
    @pytest.mark.parametrize(
        "links", [(None, None), ("0", "0"), (None, "0"), ("0", None)]
    )
    def test_the_second_computer(
        self, use, publish, add_deck, content, links, corrected, title
    ):
        # Regression: after the title or half of the questions had changed, or with the link
        # of the button "Share" on one of them, all notes were made again.
        questions = rows("q")
        add_deck(publish("S1", questions, gid=links[0]))
        assert sync() == {"created": 12}
        before = content()
        questions |= {n: f"corrected {n}" for n in range(1, corrected + 1)}
        link_a, link_b = (publish("S1", questions, "Ana", title, gid) for gid in links)
        assert (link_a == link_b) == (links[0] == links[1])

        use("B")
        add_deck(link_b)
        assert "created" not in sync()

        assert content().keys() == before.keys()
        assert {reviews for _, _, reviews in content().values()} == {7}
        assert sync() == {"unchanged": 12}
        use("A")
        assert sync() == {"unchanged": 12}

    @pytest.mark.parametrize("links", [(None, None), ("0", "0"), ("0", None)])
    def test_all_questions_were_corrected(self, use, publish, add_deck, content, links):
        """It is the same tab: the link names it, or is the same as before."""
        link_a, _ = (publish("S1", rows("q"), gid=gid) for gid in links)
        add_deck(link_a)
        assert sync() == {"created": 12}
        before = content()
        for gid in links:
            link_b = publish("S1", rows("corrected"), gid=gid)

        use("B")
        add_deck(link_b)
        assert sync() == {"updated": 12}

        assert content().keys() == before.keys()
        use("A")
        assert sync() == {"unchanged": 12}

    @pytest.mark.parametrize("gid", ["0", None])
    def test_it_was_not_synchronized_here(
        self, use, publish, add_deck, content, asked, gid
    ):
        # Regression: this computer had a deck for the spreadsheet, but no notes. On another
        # one, the notes in it went on with a copy of the tab. If the user then connected the
        # original again here, all of them were made again.
        link = publish("S1", rows("q"))
        assert add_deck(link) == FIRST
        use("B")
        for tab in ("0", "7"):
            add_deck(publish("S1", rows("q"), gid=tab))
            sync()
            cm.disconnect_deck(link)
        before = content()

        use("A")
        cm.disconnect_deck(link)
        assert add_deck(publish("S1", rows("q"), gid=gid)) == FIRST

        assert sync() == {"unchanged": 12}
        assert content() == before
        assert not asked

    @pytest.mark.parametrize("gids", [("0", None), (None, "0")])
    def test_its_deck_was_deleted_on_the_other_computer(
        self, use, publish, add_deck, delete_deck, content, gids
    ):
        """
        There, it was added again with the other kind of link. Here, the settings remember
        what the first link led to, but nothing is left of it.
        """
        first, second = (publish("S1", rows("q"), gid=gid) for gid in gids)
        for name in "AB":
            use(name)
            add_deck(first)
            sync()
        delete_deck(first)
        add_deck(second)
        assert sync() == {"created": 12}
        before = content()

        use("A")
        for link in (second, first, second):
            cm.disconnect_deck(first)
            # Regression: with the first link, all notes were made again in another deck.
            assert add_deck(link) == FIRST
            assert sync() == {"unchanged": 12}
        assert content() == before

    def test_the_advice_if_another_tab_is_the_first_one_now(
        self, use, publish, add_deck, content, asked
    ):
        """
        The add-on asks before it replaces the questions. If the user follows the advice on
        one of the computers, the spreadsheet goes on with its deck on both.
        """
        link = publish("S1", rows("old"))
        for computer in "AB":
            use(computer)
            assert add_deck(link) == FIRST
            sync()
        before = content()
        publish("S1", rows("new"))
        with_gid = publish("S1", rows("old"), gid="0")
        asked.reply = False

        assert sync() == {}
        assert "the button 'Share' always leads to the first tab" in asked.pop()
        cm.disconnect_deck(link)
        assert add_deck(with_gid) == FIRST
        for computer in "BA":
            use(computer)
            assert sync() == {"unchanged": 12}

        assert content() == before
        use("C")
        assert add_deck(link) == SECOND
        assert sync() == {"created": 12}
        assert content().items() >= before.items()
        assert not asked

    @pytest.mark.parametrize("computer", ["A", "B"])
    @pytest.mark.parametrize("change", ["numbered again", "kept", "moved"])
    def test_the_rows_changed_before_the_link(
        self, col, use, publish, add_deck, content, asked, change, computer
    ):
        """
        The user has the link of the button "Share", and takes the one in the address bar
        after the rows got other numbers, or after those of most notes were gone.
        """
        # Regression: this counted as another tab, so all notes were made again.
        old, new = rows("old", 40), {n: f"new {n}" for n in (101, 102, 103)}
        add_deck(publish("S1", old))
        sync()
        content()
        if change == "numbered again":
            new = {1: "new"} | {n + 1: question for n, question in old.items()}
        else:
            publish("S1", old | new)
            assert sync() == {"created": 3, "unchanged": 40}
        if change == "moved":
            col.set_deck(col.find_cards("old"), col.decks.id("Last year"))
        before = content()
        publish("S1", new)
        asked.reply = False
        expected = {} if change == "numbered again" else {"unchanged": 3}
        assert sync() == expected
        assert len(asked) == (change != "moved")

        link = publish("S1", new, gid="0")
        if computer == "A":
            cm.disconnect_deck(link)
        else:
            use("B")
        assert add_deck(link) == FIRST
        assert sync() == expected

        assert content() == before

    @pytest.mark.parametrize("change", ["kept", "moved"])
    def test_the_advice_if_most_notes_are_older(
        self, col, use, publish, add_deck, content, asked, change
    ):
        """Like above, but the user has kept most notes, or has put them somewhere else."""
        # Regression: these are from rows that were gone, so nothing told which tab the deck
        # belongs to. The user followed the advice, and all notes were made again.
        old, new = rows("old", 30), {n: f"new {n}" for n in range(101, 113)}
        link = publish("S1", old)
        assert add_deck(link) == FIRST
        sync()
        if change == "moved":
            col.set_deck(col.find_cards(""), col.decks.id("Last year"))
        asked.refused = "Delete Notes?"
        publish("S1", new)
        assert sync() == {"created": 12}
        before = content()
        publish("S1", rows("another tab"))
        with_gid = publish("S1", new, gid="0")
        asked.reply = False
        assert sync() == {}
        assert "the button 'Share' always leads to the first tab" in asked.pop()
        asked.clear()

        cm.disconnect_deck(link)
        assert add_deck(with_gid) == FIRST
        assert sync() == {"unchanged": 12}

        assert content() == before
        assert len(asked) == (change == "kept")

    @pytest.mark.parametrize("name", ["A", "C"])
    def test_a_tab_in_front_of_the_first_one(
        self, use, publish, add_deck, content, name
    ):
        # Regression: the link of the button "Share" leads to the tab of the next year now.
        # So the other computers continued with the deck of the first one for it.
        share_link = publish("S1", rows("old"))
        add_deck(share_link)
        assert sync() == {"created": 12}
        before = content()
        publish("S1", rows("new"))

        use("B")
        add_deck(publish("S1", rows("new"), gid="7"))
        assert sync() == {"created": 12}
        use(name)
        if name == "A":
            cm.disconnect_deck(share_link)
        add_deck(share_link)
        assert sync() == {"unchanged": 12}

        assert before.items() <= content().items()
        if name == "C":
            use("A")
            assert sync() == {"updated": 12}  # It was connected all the time.
        for computer in ("B", name, "A", "B"):
            use(computer)
            assert sync() == {"unchanged": 12}

    @pytest.mark.parametrize("links", [(None, None), (None, "0"), ("0", None)])
    @pytest.mark.parametrize("corrected", [0, 12])
    @pytest.mark.parametrize("is_renamed", [False, True])
    def test_a_new_student(
        self, col, use, publish, add_deck, content, links, corrected, is_renamed
    ):
        """
        The other computer knows a note type that this one has never heard of. The user may
        have given it another name.
        """
        questions = rows("q")
        for name, gid in zip("AB", links, strict=True):
            use(name)
            add_deck(publish("S1", questions, gid=gid))
            sync()
        use("A")
        for gid in links:
            publish("S1", questions, "Ana, Bia", gid=gid)
        assert sync() == {"created": 12, "unchanged": 12}
        if is_renamed:
            note_type_id = col.models.id_for_name("Sheets2Anki - Biology - Bia - Basic")
            note_type = {**col.models.get(note_type_id), "name": "Mine"}
            col.models.update_dict(note_type)
        before = content()
        questions |= {n: f"corrected {n}" for n in range(1, corrected + 1)}
        for gid in links:
            publish("S1", questions, "Ana, Bia", gid=gid)

        use("B")

        assert sync() == ({"updated": 24} if corrected else {"unchanged": 24})
        assert content().keys() == before.keys()

    @pytest.mark.parametrize("links", [(None, "0"), ("0", None)])
    @pytest.mark.parametrize("names", ["Ana", "Ana, Bia"])
    @pytest.mark.parametrize("is_corrected", [False, True])
    def test_moved_notes_of_a_new_note_type(
        self, col, use, publish, add_deck, content, asked, links, names, is_corrected
    ):
        """The other computer made it, and the user moved all the notes that have it."""
        questions = rows("q")
        for name, gid in zip("AB", links, strict=True):
            use(name)
            add_deck(publish("S1", questions, gid=gid))
            sync()
        before = content()
        if names == "Ana":
            questions |= {n: f"{{{{c1::cloze}}}} {n}" for n in range(21, 33)}
        for gid in links:
            publish("S1", questions, names, gid=gid)
        assert sync() == {"created": 12, "unchanged": 12}
        new = [note_id for note_id in content() if note_id not in before]
        cards = [card_id for i in new for card_id in col.get_note(i).card_ids()]
        col.set_deck(cards, col.decks.id("Mine"))
        before = content()
        if is_corrected:
            questions = {n: f"corrected {text}" for n, text in questions.items()}
        for gid in links:
            publish("S1", questions, names, gid=gid)

        # Regression: they were created again, or only if the user declined first.
        use("A")
        if is_corrected:
            asked.reply = False
            assert sync() == {}
            asked.reply = True
        assert sync() == {"updated" if is_corrected else "unchanged": 24}

        assert content().keys() == before.keys()
        assert {*col.decks.cids(col.decks.id("Mine"))} == {*cards}
        use("B")
        assert sync() == {"unchanged": 24}

    @pytest.mark.parametrize("links", [(None, "0"), ("0", None)])
    def test_a_new_note_type_with_a_name_of_the_user(
        self, col, use, publish, add_deck, content, links
    ):
        """
        This computer has no other notes in the deck that tell that both links lead to the
        same tab.
        """
        questions = rows("q")
        for name, gid in zip("AB", links, strict=True):
            use(name)
            add_deck(publish("S1", questions, gid=gid))
            sync()
        col.set_deck(col.find_cards(""), col.decks.id("Mine"))
        for gid in links:
            publish("S1", questions, "Ana, Bia", gid=gid)
        assert sync() == {"created": 12, "unchanged": 12}
        note_type_id = col.models.id_for_name("Sheets2Anki - Biology - Bia - Basic")
        col.models.update_dict({**col.models.get(note_type_id), "name": "Mine"})
        before = content()

        use("A")

        assert sync() == {"unchanged": 24}
        assert content().keys() == before.keys()

    @pytest.mark.parametrize("link", ["share", "tab"])
    @pytest.mark.parametrize("name", ["A", "C"])
    def test_a_new_student_before_it_is_connected(
        self, use, publish, add_deck, content, name, link
    ):
        # Regression: the link that names no tab had made the new note type. So it counted
        # as one of another tab, and all notes were made again in a second deck.
        def published(students):
            gids = {"tab": "0", "share": None}
            return {
                name: publish("S1", rows("q"), students, gid=gid)
                for name, gid in gids.items()
            }

        links = published("Bia")
        add_deck(links["tab"])
        sync()
        use("B")
        add_deck(links["share"])
        published("Ana, Bia")
        assert sync() == {"created": 12, "unchanged": 12}
        before = content()

        use(name)
        if name == "A":
            cm.disconnect_deck(links["tab"])
        assert add_deck(links[link]) == FIRST
        assert cm.get_disconnected_decks() == {}
        assert sync() == {"unchanged": 24}
        assert content().keys() == before.keys()

    @pytest.mark.parametrize("corrected", [3, 6, 10])
    def test_notes_in_a_deck_of_their_own(
        self, col, use, publish, add_deck, content, corrected
    ):
        """The user moved some. Then most of their questions were corrected."""
        questions = rows("q", 40)
        link = publish("S1", questions)
        add_deck(link)
        sync()
        before = content()
        moved = [i for i, note in before.items() if int(note[0].split("_")[1]) <= 10]
        cards = [card_id for i in moved for card_id in col.get_note(i).card_ids()]
        col.set_deck(cards, col.decks.id("Difficult"))
        questions |= {n: f"corrected {n}" for n in range(1, corrected + 1)}
        publish("S1", questions)

        use("B")
        add_deck(link)

        assert sync() == {"updated": corrected, "unchanged": 40 - corrected}
        assert content().keys() == before.keys()
        assert {*col.decks.cids(col.decks.id("Difficult"))} == {*cards}


class TestAnotherSpreadsheet:
    """
    This year's has the same title as last year's, and the same row ids. Each of the two has
    its own notes, whatever a computer knows about them.
    """

    @pytest.fixture
    def last_year(self, publish):
        return publish("OLD", rows("old", 20))

    @pytest.mark.parametrize("gone", ["moved", "deck deleted", "notes deleted"])
    def test_last_years_notes_are_not_in_its_deck_any_more(
        self, col, use, publish, add_deck, content, last_year, gone
    ):
        # Regression: this computer took the notes of this year for them. They all got last
        # year's content.
        add_deck(last_year)
        sync()
        if gone == "moved":
            col.set_deck(col.find_cards(""), col.decks.id("Archive"))
        elif gone == "deck deleted":
            col.decks.remove([col.decks.id(FIRST)])
        else:
            col.remove_notes(col.find_notes(""))
        olds = content()

        use("B")
        add_deck(publish("NEW", rows("new")))
        sync()
        news = {i: note for i, note in content().items() if i not in olds}
        assert len(news) == 12

        use("A")
        result = sync()
        assert result == ({"unchanged": 20} if olds else {"created": 20})
        assert content().items() >= news.items()
        # The empty deck had become the one of this year.
        assert in_deck(col, "OLD") == (set() if olds else {"old"})
        use("B")
        assert sync() == {"unchanged": 12}
        assert in_deck(col, "NEW") == {"new"}

    def test_deleting_the_data_of_last_years_one(
        self, col, use, publish, add_deck, delete_deck, content, last_year
    ):
        """This computer does not know that its deck is the one of this year now."""
        # Regression: this deleted the notes of this year.
        add_deck(last_year)
        sync()
        col.set_deck(col.find_cards(""), col.decks.id("Archive"))
        use("B")
        add_deck(publish("NEW", rows("new")))
        sync()
        before = content()

        use("A")
        delete_deck(last_year)

        assert not cm.get_known_decks()
        assert content() == before
        use("B")
        assert sync() == {"unchanged": 12}

    @pytest.mark.parametrize("text", ["old", "new"])
    def test_going_back_on_the_other_computer(
        self, tmp_path, col, use, publish, add_deck, content, last_year, text
    ):
        """Its backup has the notes of this year, but its settings do not know them."""
        add_deck(last_year)
        sync()
        col.set_deck(col.find_cards(""), col.decks.id("Archive"))
        use("B")
        add_deck(publish("NEW", rows(text)))
        sync()
        before = content()
        use("A")
        backup = tmp_path / "backup.zip"
        backup_system.create_backup(backup, with_deck=True)
        settings = backup_system.read_backup(backup).settings
        assert settings["decks"]["OLD"]["local_deck_id"] is None

        assert not backup_system.restore_backup(backup).problems

        for _ in range(2):
            use("A")
            assert sync() == {"unchanged": 20}
            assert in_deck(col, "OLD") == set()
            use("B")
            assert sync() == {"unchanged": 12}
            assert in_deck(col, "NEW") == {text}
            assert content() == before

    @pytest.mark.parametrize("corrected", [0, 5])
    def test_a_copy_that_has_a_new_student(
        self, use, publish, add_deck, content, corrected
    ):
        # Regression: on the other computer, last year's one took the notes of the student
        # who only this year's one has, and vice versa.
        questions = rows("q")
        last_year = publish("OLD", questions)
        for name in "BA":
            use(name)
            add_deck(last_year)
            sync()
        questions |= {n: f"corrected {n}" for n in range(1, corrected + 1)}
        this_year = publish("NEW", questions, "Ana, Bia")
        assert add_deck(this_year) == f"{FIRST} #conflict1"
        assert sync() == {"created": 24, "unchanged": 12}
        before = content()

        use("B")
        assert sync() == {"unchanged": 12}
        add_deck(this_year)
        assert sync() == {"unchanged": 36}

        assert content() == before
        use("A")
        assert sync() == {"unchanged": 36}

    def test_a_copy_that_replaced_it(
        self, use, publish, add_deck, delete_deck, content
    ):
        """The other computer still has last year's one, whose notes are gone."""
        # Regression: it took over the deck of this year.
        questions = rows("q")
        last_year = publish("OLD", questions)
        for name in "BA":
            use(name)
            add_deck(last_year)
            sync()
        delete_deck(last_year)
        assert not content()
        questions |= {1: "corrected", **{n: f"new {n}" for n in range(13, 17)}}
        add_deck(publish("NEW", questions))
        sync()
        before = content()
        assert len(before) == 16

        use("B")
        [result] = syncDecks().deck_results
        assert result.stats.created == 12
        # Regression: nobody told the user why.
        assert result.stats.warnings == [
            f"'{FIRST}' is not the deck of this spreadsheet any more. So it has one of its "
            f"own now, '{SECOND}'."
        ]

        assert content().items() >= before.items()
        use("A")
        assert sync() == {"unchanged": 16}


class TestKeptNotes:
    """The rows of some notes are gone. On one computer, the user refused to delete them."""

    @pytest.fixture
    def link(self, publish, add_deck, asked):
        link = publish("S1", rows("old", 3))
        add_deck(link)
        sync()
        asked.refused = "Delete Notes?"
        publish("S1", {n: f"new {n}" for n in range(11, 41)})
        assert sync() == {"created": 30}
        assert "no longer contains 3 of the 3 notes" in asked.pop()
        assert "Is This the Right Tab?" in asked.pop()
        return link

    def test_the_other_computer_asks_too(self, use, add_deck, content, asked, link):
        before = content()

        # Regression: they are a small part of the deck now, so it deleted them at once.
        use("B")
        add_deck(link)
        assert sync() == {"unchanged": 30}

        assert "no longer contains 3 of the 33 notes" in asked.pop()
        assert not asked
        assert content() == before

    def test_in_a_deck_of_their_own(
        self, col, use, publish, add_deck, content, asked, link
    ):
        """There, they stay as they are, also if other rows get their numbers."""
        before = content()
        col.set_deck(col.find_cards("old"), col.decks.id("Last year"))
        numbers = (1, 2, *range(11, 41))
        publish("S1", {n: f"new {n}" for n in numbers})

        # Regression: they got the text of these rows.
        use("B")
        add_deck(link)
        assert sync() == {"created": 2, "unchanged": 30}

        assert not asked
        assert content().items() >= before.items()
        use("A")
        assert sync() == {"unchanged": 32}


class TestKeptNotesOfAnotherTab:
    """
    Another tab is the first one now, so rows are gone. The user does what the add-on says:
    they keep the notes, and add the tab that has these rows, on any computer.
    """

    @pytest.fixture(autouse=True)
    def link(self, use, publish, add_deck, content, asked):
        """The link of the button "Share". The notes of its tab are studied."""
        link = publish("S1", rows("old", 30))
        assert add_deck(link) == FIRST
        sync()
        content()
        asked.refused = "Delete Notes?"
        return link

    @pytest.fixture
    def connect(self, use, publish, add_deck, link):
        """Adds a tab on a computer: ``connect("B", questions, "7")``."""

        def connect_tab(computer, questions, gid=None):
            use(computer)
            if cm.get_remote_decks():
                cm.disconnect_deck(link)
            return add_deck(publish("S1", questions, gid=gid))

        return connect_tab

    @pytest.mark.parametrize("computer", ["A", "B"])
    @pytest.mark.parametrize("count", [3, 10, 20])
    def test_both_have_some_rows(
        self, publish, content, asked, connect, count, computer
    ):
        """The other tab, which is for the exam, has some of the questions."""
        before = content()
        publish("S1", rows("old", count))
        assert sync() == {"unchanged": count}
        assert f"no longer contains {30 - count} of the 30 notes" in asked.pop()

        # Regression: the few notes that had a row were from both, and fitted the other tab
        # better. So the right one got a new deck, and all notes were made again.
        assert connect(computer, rows("old", 30), "0") == FIRST
        assert sync() == {"unchanged": 30}

        assert content() == before
        assert not asked

    @pytest.mark.parametrize("computer", ["A", "B"])
    @pytest.mark.parametrize("is_moved", [False, True])
    def test_no_row_is_in_both(
        self, col, publish, content, asked, connect, link, is_moved, computer
    ):
        """
        The other tab has the next unit, or the old rows are in an archive now. The deck has
        the new notes, too, so it goes on with their tab.
        """
        new = {number: f"new {number}" for number in range(31, 51)}
        publish("S1", new)
        assert sync() == {"created": 20}
        assert "no longer contains 30 of the 30 notes" in asked.pop()
        assert "Is This the Right Tab?" in asked.pop()
        if is_moved:
            col.set_deck(col.find_cards("old"), col.decks.id("Last year"))
        before = content()

        # Regression: the notes stayed where they were, and all of them were made again.
        assert connect(computer, rows("old", 30), "7") == SECOND
        assert sync() == {"updated": 30}

        assert content() == before
        assert in_deck(col, "S1") == (set() if is_moved else {"old"})
        assert sync() == {"unchanged": 30}
        assert connect(computer, new) == FIRST
        assert sync() == {"unchanged": 20}
        assert content() == before
        assert not asked


class TestARestoredBackup:
    """
    The user restores a complete backup on computer A. Its settings then know whose the
    restored notes are, but those of computer B do not.
    """

    @pytest.fixture
    def path(self, tmp_path):
        return tmp_path / "backup.zip"

    @pytest.mark.parametrize("is_synchronized", [False, True])
    def test_a_copy_of_the_tab_went_on_since(
        self, use, publish, add_deck, content, path, is_synchronized
    ):
        """Only computer B has connected the copy."""
        add_deck(publish("S1", rows("q"), gid="0"))
        assert sync() == {"created": 12}
        content()
        backup_system.create_backup(path, with_deck=True)
        use("B")
        assert add_deck(publish("S1", rows("q"), gid="7")) == FIRST
        publish("S1", {**rows("q"), 1: "corrected 1", 13: "new 13"}, gid="7")
        assert sync() == {"created": 1, "updated": 1, "unchanged": 11}
        use("A")
        if is_synchronized:
            assert sync() == {"created": 12}

        assert backup_system.restore_backup(path).kept_cards == 13

        # Regression: the restored notes counted as those of the copy, too. So computer A
        # deleted the one for its new row, and computer B created all of its notes again.
        before = content()
        assert len(before) == 25
        for name in "ABAB":
            use(name)
            assert sync() == {"unchanged": 12 if name == "A" else 13}
        assert content() == before

    @pytest.mark.parametrize("order", ["AB", "BA"])
    def test_both_have_created_a_deck(
        self, col, use, publish, add_deck, content, path, check_in_turns, order
    ):
        """
        The other one did so before AnkiWeb had sent it this one, and for other rows. The
        backup is from there.
        """
        add_deck(publish("S1", rows("one")))
        assert sync() == {"created": 12}
        content()
        without_marks(col)
        use("B")
        add_deck(publish("S1", rows("two")))
        assert sync() == {"created": 12}
        before = content()
        backup_system.create_backup(path, with_deck=True)
        col.db.execute("update cards set reps = 9")
        use("A")

        assert backup_system.restore_backup(path).separate_decks == ()

        assert content() == before
        assert in_deck(col, "S1") == {"two"}
        check_in_turns(lambda text: publish("S1", rows(text)), order)

    @pytest.fixture
    def two_units(self, col, use, publish, add_deck, delete_deck, content, path):
        """
        Restores the backup of a unit on computer A after its rows were replaced. So there
        are two decks. Returns a function that puts the rows of one of them into the tab.
        """

        def publish_tab(text):
            return {g: publish("S1", rows(text), gid=g) for g in (None, "0")}

        def restore(gid_a, gid_b, by_hand=False):
            links = publish_tab("one")
            add_deck(links[gid_a])
            assert sync() == {"created": 12}
            content()
            use("B")
            add_deck(links[gid_b])
            assert sync() == {"unchanged": 12}
            use("A")
            backup_system.create_backup(path, with_deck=True)
            if by_hand:
                anki_ops.remove_decks(col, own_area(col, "S1"))
            else:
                delete_deck(links[gid_a])
            publish_tab("two")
            if not by_hand:
                add_deck(links[gid_a])
            assert sync() == {"created": 12}
            content()
            restored = backup_system.restore_backup(path)
            assert restored.separate_decks == ("Biology",)
            assert len(content()) == 24
            return publish_tab

        return restore

    @pytest.fixture
    def check_in_turns(self, col, use, content, asked):
        """
        Puts the rows of both units into the tab in turns. Both computers go on with the one
        whose questions are there, whoever is the first.
        """

        def check(
            publish_tab, order="AB", first=FIRST, second=SECOND, turns="one two one"
        ):
            before = content()
            asked.clear()
            for text in turns.split():
                deck = {"one": first, "two": second}[text]
                publish_tab(text)
                for name in order:
                    use(name)
                    assert sum(sync().values()) == 12
                    assert cm.get_remote_decks()["S1"]["local_deck_name"] == deck
                    assert content() == before
                    # None counts as one that the user had moved before its row was deleted.
                    assert not col.find_notes('"tag:sheets2anki::kept"')
            # Regression: they asked whether to replace the questions.
            assert asked == []

        return check

    @pytest.mark.parametrize("order", ["AB", "BA"])
    @pytest.mark.parametrize(("gid_a", "gid_b"), [(None, "0"), ("0", None)])
    @pytest.mark.parametrize("by_hand", [False, True])
    @pytest.mark.parametrize("turns", ["one two one", "two one two"])
    def test_two_units_in_the_same_tab(
        self, two_units, check_in_turns, order, gid_a, gid_b, by_hand, turns
    ):
        # Regression: with the rows of the second unit, computer B still went on with the
        # restored notes. So it asked whether to replace their questions, although the other
        # notes have these.
        check_in_turns(two_units(gid_a, gid_b, by_hand), order, turns=turns)

    @pytest.mark.parametrize("order", ["AB", "BA"])
    @pytest.mark.parametrize("went_on", ["A", "B", "BA"])
    @pytest.mark.parametrize("has_new_row", [False, True])
    def test_a_backup_from_before_the_other_unit_was_back(
        self,
        col,
        use,
        two_units,
        publish,
        check_in_turns,
        content,
        path,
        order,
        went_on,
        has_new_row,
    ):
        """
        Some computers have gone on with the other deck since then. Computer A restores the
        backup that it made right before that.
        """
        publish_tab = two_units(None, None)
        backup_system.create_backup(path, with_deck=True)
        before = content()
        publish_tab("one")
        if has_new_row:
            publish("S1", {**rows("one"), 20: "one more"})
        for name in went_on:
            use(name)
            assert sync()["unchanged"] >= 12
        col.db.execute("update cards set reps = 9")
        use("A")

        restored = backup_system.restore_backup(path)

        after = content()
        assert (after.items() >= before.items()) and len(after) == 24 + has_new_row
        assert restored.kept_cards == has_new_row
        assert cm.get_remote_decks()["S1"]["local_deck_name"] == SECOND
        if has_new_row:
            col.remove_notes(col.find_notes('"QUESTION:one more"'))
        check_in_turns(publish_tab, order)

    @pytest.mark.parametrize("order", ["AB", "BA"])
    def test_some_rows_of_the_other_unit(
        self, use, two_units, publish, content, asked, order
    ):
        """The second computer has gone on with that one, but the first one has not yet."""
        publish_tab = two_units(None, None)
        for name, text in zip(order, ("two", "one"), strict=True):
            use(name)
            publish_tab(text)
            assert sync() == {"unchanged": 12}
        before = content()
        asked.clear()
        asked.reply = False
        publish("S1", rows("two") | {i: f"one {i}" for i in range(1, 6)})

        use(order[0])

        assert sync() == {}
        [question] = asked
        assert f"5 notes in '{SECOND}' have other questions" in question
        assert "in another deck" in question
        assert content() == before

    def test_one_unit_is_inside_of_the_other(self, col, two_units, check_in_turns):
        """The user has moved its deck there."""
        publish_tab = two_units(None, None)
        col.decks.rename(col.decks.id(FIRST), inside := f"{SECOND}::One")

        check_in_turns(publish_tab, first=inside)

    @pytest.mark.parametrize("order", ["AB", "BA"])
    @pytest.mark.parametrize("by_hand", [False, True])
    def test_some_cards_are_in_the_other_deck(
        self, col, two_units, check_in_turns, order, by_hand
    ):
        """The user has moved them there, although their rows are not those of that deck."""
        publish_tab = two_units(None, None, by_hand)
        [deck_id] = {card.did for card in map(col.get_card, col.find_cards("one 1"))}
        col.set_deck(col.find_cards('"QUESTION:two 1" or "QUESTION:two 2"'), deck_id)

        check_in_turns(publish_tab, order)

    @pytest.mark.parametrize("name", ["A", "B"])
    @pytest.mark.parametrize("keeps_others", [False, True])
    def test_the_user_has_moved_the_notes_of_both(
        self, col, use, two_units, content, asked, publish, name, keeps_others
    ):
        """The rows of the other unit may also be there, but switched off."""
        two_units(None, "0")
        use(name)
        sync()
        col.set_deck(col.find_cards(""), col.decks.id("Mine"))
        before = content()
        asked.clear()

        for text, other in (("one", "two"), ("two", "one"), ("one", "two")):
            others = rows(other) if keeps_others else ()
            for gid in (None, "0"):
                publish("S1", rows(text), gid=gid, switched_off=others)
            # Regression: on computer B, the notes of the second unit got the questions of
            # the first one.
            assert sync() == {"unchanged": 12}
            assert content() == before
        assert asked == []

    @pytest.mark.parametrize("name", ["A", "B"])
    def test_moved_notes_of_both_have_the_same_question(
        self, col, use, two_units, content, publish, name
    ):
        """The present unit goes on with its own one."""
        two_units(None, "0")
        use(name)
        sync()
        col.set_deck(col.find_cards(""), col.decks.id("Mine"))
        restored = col.get_note(*col.find_notes('"QUESTION:one 1"'))
        restored["QUESTION"] = "two 1"
        col.update_note(restored)
        before = content()
        corrected = {**rows("two"), 1: "two 1, corrected"}

        for questions in (rows("two"), corrected):
            for gid in (None, "0"):
                publish("S1", questions, gid=gid)
            sync()

        changed = {i: text for i, text in content().items() if text != before[i]}
        assert [*changed.values()] == [("Ana_1", "two 1, corrected", 7)]
        assert restored.id not in changed

    @pytest.mark.parametrize("name", ["A", "B", "C"])
    def test_only_a_few_notes_of_a_unit_are_left(
        self, col, use, add_deck, two_units, content, asked, name
    ):
        """
        The user has moved them to a deck of their own, and deleted the others. Its rows are
        back. That does not mean that the notes of the other unit have only been corrected.
        Computer C only knows that one.
        """
        publish_tab = two_units(None, None)
        use(name)
        if name == "C":
            add_deck(publish_tab("two")[None])
        assert sync() == {"unchanged": 12}
        gone = [("one", i) for i in range(1, 10)] + [("two", i) for i in range(10, 13)]
        for text, number in gone:
            col.remove_notes(col.find_notes(f'"QUESTION:{text} {number}"'))
        col.set_deck(col.find_cards("QUESTION:one*"), col.decks.id("Mine"))
        col.decks.remove([col.decks.id(FIRST)])
        before = content()
        assert len(before) == 12
        asked.clear()
        asked.reply = False

        publish_tab("one")

        # Regression: they got the questions of the other unit.
        assert sync() == {}
        assert [text.partition("\n")[0] for text in asked] == ["Replace Questions?"]
        assert content() == before

    def test_the_other_computer_has_changed_the_deck(
        self, col, use, publish, add_deck, delete_deck, path
    ):
        """This one goes on with it, too, and the marks are the same afterwards."""
        clozes = {13: "{{c1::one}}"}
        link = publish("S1", rows("one"))
        add_deck(link)
        sync()
        use("B")
        add_deck(link)
        use("A")
        backup_system.create_backup(path, with_deck=True)
        delete_deck(link)
        publish("S1", rows("two") | clozes)
        add_deck(link)
        assert sync() == {"created": 13}
        publish("S1", rows("two"))
        assert sync() == {"deleted": 1, "unchanged": 12}
        backup_system.restore_backup(path)
        use("B")
        assert sync() == {"unchanged": 12}
        publish("S1", rows("one"))
        use("A")
        assert sync() == {"unchanged": 12}
        marked = Marks(col).of("S1#").keys()
        assert len(marked) == 2  # That for clozes has no note.

        for name in "BA":
            use(name)
            assert sync() == {"unchanged": 12}
            assert cm.get_remote_decks()["S1"]["local_deck_name"] == FIRST
            assert Marks(col).of("S1#").keys() == marked

    @pytest.fixture
    def last_year(self, col, use, publish, connect, content, moved, path):
        """
        Version 3.0.3 forgot last year's spreadsheet, and deleted its notes. The one of this
        year got its deck and its note type. That was so on both computers.
        """
        first = connect("OLD")
        publish("OLD", rows("old", 8))
        assert sync() == {"created": 8}
        content()
        # The ids are the time in milliseconds. What is restored later is not from today.
        col.db.execute("update cards set id = id - 10000, nid = nid - 10000")
        col.db.execute("update notes set id = id - 10000")
        note_types = first.info["note_types"]
        first.as_in_303()
        old_backup(col, path)
        cards = [first.notes()[f"Ana_{row}"].cards()[0].id for row in moved]
        col.set_deck(cards, col.decks.id("Exam"))
        col.remove_notes([note.id for note in first.notes().values()])
        first.forget()

        second = connect("NEW")
        second.as_in_303(note_types=note_types)
        settings = cm.get_meta()
        publish("NEW", rows("new", 4))
        assert sync() == {"created": 4}
        without_marks(col)
        for name in "BA":
            use(name)
            cm.save_meta(settings)
            assert sync() == {"unchanged": 4}

    # If the user had moved some of them, they stay, and the note type never got a mark.
    @pytest.mark.parametrize("moved", [(), (5, 6, 7)])
    def test_the_notes_of_last_year(
        self, col, use, publish, content, path, last_year, moved
    ):
        assert bool(Marks(col).to_save()) == (not moved)
        backup_system.restore_backup(path)
        before = content()
        assert len(before) == 12

        # Regression: it looked as if the user had moved them out of the deck of this year.
        # So they got the content of new rows with their numbers.
        use("B")
        publish("NEW", rows("new", 8))
        assert sync() == {"created": 4, "unchanged": 4}

        after = content()
        assert after.items() >= before.items()
        use("A")
        changes = {"created": len(moved)} if moved else {}
        assert sync() == {**changes, "unchanged": 16 - len(moved)}
        assert content().items() >= after.items()
        for name in "BA":
            use(name)
            assert sync() == {"unchanged": 8 if name == "B" else 16}


class TestAnotherTab:
    """
    Two tabs of one spreadsheet are like two spreadsheets. But a link that names no tab may
    lead to the one that another link names. So what is in them now tells.
    """

    TABS = [("7", "8"), ("7", None), (None, "8")]

    @pytest.mark.parametrize("tabs", TABS)
    @pytest.mark.parametrize("is_copy", [False, True])
    def test_each_has_its_own_notes(
        self, use, publish, add_deck, content, tabs, is_copy
    ):
        # Regression: a copy of a tab took over the deck of the original, on this and on any
        # other computer, and deleted its notes.
        add_deck(publish("S1", rows("first"), gid=tabs[0]))
        sync()
        before = content()
        questions = rows("first", 10) | {n: f"more {n}" for n in range(20, 24)}
        second = publish("S1", questions if is_copy else rows("second"), gid=tabs[1])

        use("B")
        assert add_deck(second) == SECOND
        assert sync() == {"created": 14 if is_copy else 12}
        both = content()

        for name in "AB":
            use(name)
            assert sync().keys() == {"unchanged"}
        assert content() == both
        assert both.items() >= before.items()

    @pytest.mark.parametrize("tabs", TABS)
    def test_in_a_deck_that_was_empty(self, use, publish, add_deck, content, tabs):
        """It belongs to the tab that the first computer has. But no row counted yet."""
        add_deck(publish("S1", rows("first"), "Caio", gid=tabs[0]))
        assert sync() == {}
        use("B")
        assert add_deck(publish("S1", rows("second"), gid=tabs[1])) == FIRST
        assert sync() == {"created": 12}
        before = content()

        # Regression: the notes got the content of the first tab.
        use("A")
        publish("S1", rows("first"), gid=tabs[0])
        assert sync() == {"created": 12}

        both = content()
        assert both.items() >= before.items()
        for name in "BA":
            use(name)
            assert sync() == {"unchanged": 12}
        assert content() == both

    def test_the_same_rows_in_both(self, col, use, publish, add_deck, content, asked):
        """
        The user has copied those of the other tab, which only computer B has connected. If
        computer A went on with that deck, it would also follow the other tab from then on.
        """
        add_deck(publish("S1", rows("first")))
        assert sync() == {"created": 12}
        content()
        use("B")
        add_deck(publish("S1", rows("second"), gid="7"))
        assert sync() == {"created": 12}
        before = content()
        use("A")
        asked.clear()
        asked.reply = False

        publish("S1", rows("second"))

        assert sync() == {}
        assert len(asked) == 1
        assert in_deck(col, "S1") == {"first"}
        assert content() == before

    @pytest.mark.parametrize("tabs", TABS)
    def test_a_note_type_without_a_note(self, use, publish, add_deck, content, tabs):
        """
        It has the name that this tab needs. But if the other one gets a row for the student
        again, all notes of it would be judged as those of the other one.
        """
        add_deck(publish("S1", rows("first"), "Bia", gid=tabs[0]))
        sync()
        only_row = {99: "first 99"}
        publish("S1", only_row, "Ana", gid=tabs[0])
        assert sync() == {"created": 1, "deleted": 12}

        use("B")
        add_deck(publish("S1", rows("second"), "Bia", gid=tabs[1]))
        assert sync() == {"created": 12}
        before = content()

        use("A")
        publish("S1", only_row, "Ana, Bia", gid=tabs[0])
        assert sync() == {"created": 1, "unchanged": 1}
        assert content().items() >= before.items()
        use("B")
        assert sync() == {"unchanged": 12}

    def test_each_was_the_first_one(self, use, publish, add_deck, content, asked):
        """
        The user had the links that name both tabs, and then that of the button "Share". It
        led to another one on each computer. So the marks do not tell the tabs apart.
        """
        first, second = rows("first"), rows("second", 20)

        def connect(questions, gid=None):
            for info in cm.get_remote_decks().values():
                cm.disconnect_deck(info["remote_deck_url"])
            return add_deck(publish("S1", questions, gid=gid))

        for computer in "AB":
            use(computer)
            assert connect(second, "5") == FIRST
            sync()
            assert connect(first, "0") == SECOND
            sync()
        before = content()
        use("A")
        assert connect(first) == SECOND
        assert sync() == {"unchanged": 12}
        use("B")
        assert connect(second) == FIRST
        assert sync() == {"unchanged": 20}

        # Regression: the notes of both tabs counted as those of the first one here. So it
        # seemed to be another one, and all its notes were made again.
        use("A")
        assert connect(first, "0") == SECOND
        assert sync() == {"unchanged": 12}

        assert content() == before
        assert not asked


class TestATabInFront:
    """
    Both computers have the link of the button "Share". Then the teacher puts a new tab in
    front. On computer B, the user keeps the notes and wants both: the former tab with the
    link that names it, as the add-on advises, and the new one with that of the button.
    """

    @pytest.fixture
    def back_up(self, use, tmp_path):
        """Makes a complete backup on both computers: ``A1.zip`` and ``B1.zip``."""

        def create(number):
            for computer in "AB":
                use(computer)
                path = tmp_path / f"{computer}{number}.zip"
                backup_system.create_backup(path, with_deck=True)

        return create

    @pytest.fixture(autouse=True)
    def connect(self, use, publish, add_deck, content, asked, back_up):
        """Gives this computer the link of a tab."""

        def connect_tab(questions, gid=None):
            for info in cm.get_remote_decks().values():
                cm.disconnect_deck(info["remote_deck_url"])
            return add_deck(publish("S1", questions, "Ana, Bia", gid=gid))

        for computer in "AB":
            use(computer)
            assert connect_tab(rows("old")) == FIRST
            sync()
        content()
        back_up(1)
        publish("S1", rows("new", 20), "Ana, Bia")
        asked.reply = False
        assert sync() == {}
        assert "Replace Questions" in asked.pop()
        assert connect_tab(rows("old"), "0") == FIRST
        assert sync() == {"unchanged": 24}
        back_up(2)
        assert connect_tab(rows("new", 20)) == SECOND
        assert sync() == {"created": 40}
        back_up(3)
        return connect_tab

    def test_new_rows(self, use, publish, content, asked):
        # Regression: computer A goes on with the former tab, because the marks name it. But
        # it also took over the note types of the new one, whose link names no tab. So its
        # notes got the text of the new rows.
        before = content()
        publish("S1", rows("old", 14), "Ana, Bia", gid="0")

        use("A")
        assert sync() == {"created": 4, "unchanged": 24}
        use("B")
        assert sync() == {"unchanged": 40}

        assert before.items() <= content().items()
        assert not asked

    @pytest.mark.parametrize("synchronized", [True, False])
    def test_the_other_computer_wants_both_too(
        self, use, connect, content, asked, synchronized
    ):
        before = content()
        use("A")
        if synchronized:
            assert sync() == {"unchanged": 24}

        assert connect(rows("new", 20)) == SECOND
        assert sync() == {"unchanged": 40}
        assert connect(rows("old"), "0") == FIRST
        assert sync() == {"unchanged": 24}

        assert content() == before
        assert not asked

    @pytest.mark.parametrize("is_complete", [True, False])
    @pytest.mark.parametrize(
        "backup, computer", [("B1", "B"), ("A2", "B"), ("B3", "A")]
    )
    def test_a_backup(
        self, use, content, asked, tmp_path, backup, computer, is_complete
    ):
        # Regression: the link of the button counted as the same tab as in the backup. So
        # the notes of one tab were replaced with those of the other.
        before = content()
        use(computer)
        restore = (
            backup_system.restore_backup
            if is_complete
            else backup_system.restore_settings
        )

        restore(tmp_path / f"{backup}.zip")

        for name in "ABAB":
            use(name)
            assert sync().keys() == {"unchanged"}
        assert content() == before
        assert not asked

    def test_going_back(self, use, connect, content, asked):
        """Computer A must not give the notes of the new tab the mark of the former one."""
        before = content()
        use("A")
        assert sync() == {"unchanged": 24}

        use("B")
        assert connect(rows("old"), "0") == FIRST
        assert sync() == {"unchanged": 24}
        assert connect(rows("new", 20)) == SECOND
        assert sync() == {"unchanged": 40}

        assert content() == before
        assert not asked


class TestTheTabInUse:
    """
    The link on one computer names no tab, but the one on another computer does. Both have
    the same notes, so they must use the same tab.
    """

    @pytest.fixture(autouse=True)
    def first_tab(self, use, publish, add_deck):
        """Computer A gets the link of the button "Share"."""
        add_deck(publish("S1", rows("q")))
        assert sync() == {"created": 12}

    @pytest.fixture
    def connect(self, use, publish, add_deck):
        """Gives a computer the link of a tab that has the same rows as the present one."""

        def connect_again(computer, gid, questions):
            use(computer)
            for info in cm.get_remote_decks().values():
                cm.disconnect_deck(info["remote_deck_url"])
            assert add_deck(publish("S1", questions, gid=gid)) == FIRST

        return connect_again

    @pytest.mark.parametrize("order", ["AB", "BA"])
    def test_a_copy_that_replaced_it(
        self, use, publish, connect, content, asked, order
    ):
        # Regression: the computer whose link names no tab still used the original. So it
        # deleted the notes for the rows that only the copy has, and put the old questions
        # back.
        before = content()
        connect("B", "7", rows("q"))
        latest = {**rows("q"), 1: "corrected 1", 13: "new 13"}
        publish("S1", latest, gid="7")

        use(order[0])
        assert sync() == {"created": 1, "updated": 1, "unchanged": 11}
        use(order[1])
        assert sync() == {"unchanged": 13}

        after = content()
        assert after.keys() > before.keys()
        assert {q for _, q, _ in after.values()} == {*latest.values()}
        # Nobody is asked when a row is deleted later.
        del latest[13]
        publish("S1", latest, gid="7")
        use("A")
        assert sync() == {"unchanged": 12, "deleted": 1}
        assert not asked

    @pytest.mark.parametrize("reply", [True, False])
    def test_rows_that_only_the_former_one_has(
        self, use, publish, connect, content, asked, reply
    ):
        """The user decides, because nothing else tells them here that it is another tab."""
        connect("B", "7", rows("q"))
        publish("S1", rows("q", 11), gid="7")
        asked.reply = reply

        use("A")
        assert sync() == {"unchanged": 11} | ({"deleted": 1} if reply else {})

        assert len(asked) == 1 and "contains 1 of the 12 notes" in asked[0]
        assert len(content()) == (11 if reply else 12)
        use("B")
        assert sync() == {"unchanged": 11}
        assert len(asked) == (1 if reply else 2)

    def test_the_other_computer_gets_other_links(
        self, use, publish, connect, content, asked
    ):
        """First that of a copy of the copy, and then that of the button "Share"."""
        questions = rows("q")
        for number, gid in enumerate(("7", "8", None), 13):
            connect("B", gid, questions)
            questions |= {number: f"only in {gid}"}
            publish("S1", questions, gid=gid)

            use("A")
            assert sync() == {"created": 1, "unchanged": number - 1}
            use("B")
            assert sync() == {"unchanged": number}

        assert len(content()) == 15
        assert not asked

    def test_two_links_of_the_user(self, use, publish, connect, content, asked):
        """The one that names its tab asks before it deletes what only the other one has."""
        for computer in "AB":
            connect(computer, "7", rows("q"))
            assert sync() == {"unchanged": 12}
        connect("B", None, rows("q"))
        publish("S1", rows("q", 13))
        assert sync() == {"created": 1, "unchanged": 12}
        asked.reply = False

        use("A")
        assert sync() == {"unchanged": 12}

        assert len(asked) == 1 and "contains 1 of the 13 notes" in asked[0]
        assert len(content()) == 13
        # From then on, both use that tab.
        publish("S1", rows("q") | {14: "new 14"}, gid="7")
        use("B")
        assert sync() == {"created": 1, "unchanged": 12}
        assert len(content()) == 14
        assert len(asked) == 2

    def test_the_link_is_replaced_here(self, publish, connect, asked):
        """The user wants the first tab now, although another one had the same rows."""
        connect("A", "7", rows("q"))
        assert sync() == {"unchanged": 12}
        connect("A", None, rows("q"))
        publish("S1", rows("q", 11) | {13: "new 13"})

        assert sync() == {"created": 1, "unchanged": 11, "deleted": 1}

        assert not asked

    def test_the_tab_was_deleted(self, use, web, connect, content, asked):
        connect("B", "7", rows("q"))
        before = content()
        use("A")
        assert sync() == {"unchanged": 12}
        web.delete_tab("S1", "7")

        for computer in "AB":
            use(computer)
            for _ in range(2):
                [result] = syncDecks().deck_results
                [error] = result.stats.error_details
                assert "add it again with the link of the tab" in error
            connect(computer, None, rows("q"))
            for _ in range(2):
                assert sync() == {"unchanged": 12}

        assert content() == before
        assert not asked

    @pytest.mark.parametrize("gid", ["0", "7"])
    @pytest.mark.parametrize("order", ["A", "BA"])
    def test_a_backup_of_the_other_computer(
        self, col, use, publish, connect, content, asked, tmp_path, gid, order
    ):
        """The link in the backup names the tab, which is the first one or a copy of it."""
        connect("B", gid, rows("q"))
        latest = {**rows("q"), 13: "new 13"}
        publish("S1", latest, gid=gid)
        assert sync() == {"created": 1, "unchanged": 12}
        col.set_deck(col.find_cards("ID:Ana_1"), col.decks.id("Mine"))
        before = content()
        backup_system.create_backup(tmp_path / "b.zip", with_deck=True)

        use("A")
        backup_system.restore_backup(tmp_path / "b.zip")
        latest[1] = "corrected 1"
        for link in (gid, None) if gid == "0" else (gid,):
            publish("S1", latest, gid=link)

        # Regression: the restore removed the marks. So computer A used the first tab, where
        # the new row is missing, and created the note in the other deck again.
        use(order[0])
        assert sync() == {"updated": 1, "unchanged": 12}
        use("A")
        assert sync() == {"unchanged": 13}
        assert content().keys() == before.keys()
        assert not asked

    @pytest.mark.parametrize("count", [1, 5])
    def test_a_backup_from_before_the_first_clozes(
        self, use, publish, connect, content, asked, tmp_path, count
    ):
        # Regression: this computer did not know that the note type for clozes is one of this
        # deck, because the link of the other one names the tab. So a restore kept the notes
        # that had it, next to those in the backup.
        connect("B", "7", rows("q"))
        before = content()
        use("A")
        backup_system.create_backup(tmp_path / "a.zip", with_deck=True)
        clozes = {n: f"{{{{c1::cloze}}}} {n}" for n in range(1, count + 1)}
        publish("S1", rows("q") | clozes, gid="7")
        use("B")
        assert sync() == {"updated": count, "unchanged": 12 - count}

        use("A")
        restored = backup_system.restore_backup(tmp_path / "a.zip")

        assert restored.kept_cards == 0
        assert content() == before
        for name in "AB":
            use(name)
            sync()
            assert content().keys() == before.keys()
        assert not asked

    def test_a_third_computer(self, publish, connect, asked):
        """It uses the tab from the beginning, so nothing changes there."""
        connect("B", "7", rows("q"))
        connect("C", None, rows("q"))
        publish("S1", rows("q", 11), gid="7")

        assert sync() == {"unchanged": 11, "deleted": 1}

        assert not asked

    def test_a_new_student(self, col, use, publish, connect):
        """The new note type is one of the same tab."""
        connect("B", "7", rows("q"))
        publish("S1", rows("q"), "Ana, Bia", gid="7")

        use("A")
        assert sync() == {"created": 12, "unchanged": 12}

        assert Marks(col).tabs_of("S1").keys() == {"S1#7"}
        use("B")
        assert sync() == {"unchanged": 24}
