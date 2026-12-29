"""
Two computers with the same collection, as if both always synchronized with AnkiWeb.

Each has settings of its own, so it does not know what the other one connected. Everything
goes through the window that connects a spreadsheet, and the whole synchronization.
"""

import pytest

from src import anki_ops
from src import backup_system
from src import config_manager as cm
from src import deck_manager
from src.decks import own_area
from src.sync import syncDecks
from src.ui.add_deck_dialog import AddDeckDialog

pytestmark = pytest.mark.integration

HEADERS = ("ID", "QUESTION", "ANSWER", "SYNC", "STUDENTS")
FIRST, SECOND = "Sheets2Anki::Biology", "Sheets2Anki::Biology_2"


class Questions(list):
    """What the add-on asked. The user says yes to everything, or no."""

    reply = True

    def ask(self, _parent, title, text, detailed_text="", **_):
        self.append(f"{title}\n{text}\n{detailed_text}")
        return self.reply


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

    def sheet(sheet_id, questions, students="Ana", title="Biology", gid=None):
        rows = [[str(i), q, "a", "true", students] for i, q in questions.items()]
        web.sheet(sheet_id, [HEADERS, *rows], title, gid)
        return web.url(sheet_id) if gid is None else _link(sheet_id, gid)

    return sheet


def _link(sheet_id, gid):
    return f"https://docs.google.com/spreadsheets/d/{sheet_id}/edit?gid={gid}#gid={gid}"


@pytest.fixture
def add_deck(col):
    """Connects a spreadsheet in the window, and returns the deck that it announces."""

    def connect(link):
        dialog = AddDeckDialog()
        dialog.show()
        dialog.url_edit.setText(link)
        dialog.validation_timer.stop()
        dialog.validation_timer.timeout.emit()
        name = dialog.name_preview.text()
        assert dialog.add_button.isEnabled(), dialog.status_label.text()
        dialog.add_button.click()
        dialog.close()
        return name

    return connect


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


def sync():
    """Synchronizes all connected spreadsheets, and returns what happened to the notes."""
    report = syncDecks()
    assert not report.errors
    names = ("created", "updated", "deleted", "unchanged")
    counts = {name: getattr(report.total_stats, name) for name in names}
    return {name: count for name, count in counts.items() if count}


def in_deck(col, sheet_id):
    """Returns what the questions in the deck of a spreadsheet begin with."""
    area = own_area(col, sheet_id)
    return {
        col.get_note(note_id)["QUESTION"].split()[0]
        for note_id in anki_ops.note_ids_in_decks(col, area)
    }


def rows(text, count=12):
    return {number: f"{text} {number}" for number in range(1, count + 1)}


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

    def test_the_advice_if_another_tab_is_the_first_one_now(
        self, use, publish, add_deck, content, asked
    ):
        """
        The add-on asks before it replaces the questions. If the user follows the advice,
        the spreadsheet goes on with its deck, on both computers.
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

        for computer in "AB":
            use(computer)
            assert sync() == {}
            assert "the button 'Share' always leads to the first tab" in asked.pop()
            cm.disconnect_deck(link)
            assert add_deck(with_gid) == FIRST
            assert sync() == {"unchanged": 12}

        assert content() == before
        use("C")
        assert add_deck(link) == SECOND
        assert sync() == {"created": 12}
        assert content().items() >= before.items()
        assert not asked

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
        asked.reply = False
        publish("S1", {n: f"new {n}" for n in range(11, 41)})
        assert sync() == {"created": 30}
        assert "no longer contains 3 of the 3 notes" in asked.pop()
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
