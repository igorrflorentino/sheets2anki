"""Local decks of spreadsheets: connecting, finding, renaming."""

import pytest

from src import anki_ops
from src import config_manager as cm
from src import decks
from src import templates_and_definitions as cols
from src.deck_options import apply_automatic_deck_options_system
from src.decks import connect_deck
from src.decks import ensure_local_deck
from src.decks import get_subdeck_name
from src.note_type_marks import Marks
from src.note_type_marks import move_marks
from src.note_type_marks import put_mark
from src.note_type_marks import remove_later_marks
from tests.conftest import counts
from tests.conftest import without_marks

pytestmark = pytest.mark.integration

ROW = ("1", "q", "a", "true", "Ana")
OTHER_ROW = ("1", "something else", "b", "true", "Ana")


@pytest.fixture(autouse=True)
def ana(students):
    students("Ana")


def rows(text, count=5, first=0):
    numbers = range(first, first + count)
    return [(str(n), f"{text} {n}", "a", "true", "Ana") for n in numbers]


def deck_name(col, deck):
    return col.decks.name(deck.deck_id)


def options_of(col, deck):
    return col.decks.config_dict_for_deck_id(deck.deck_id)


class TestSubdeckNames:
    def test_every_level(self):
        row = {"IMPORTANCE": "High", "TOPIC": "A::B: c", "SUBTOPIC": " x/y  z! "}

        assert get_subdeck_name("Main::Deck", row, "Ana::B") == (
            "Main::Deck::Ana_B::High::A_B_ c::xy z::[MISSING_CONCEPT]"
        )

    def test_without_student(self):
        assert get_subdeck_name("Main", {}).startswith("Main::[MISSING_IMPORTANCE]::")

    def test_cells_without_usable_characters(self):
        assert get_subdeck_name("M", {"TOPIC": "???"}).split("::")[2] == (
            "[MISSING_TOPIC]"
        )


class TestConnecting:
    def test_a_new_spreadsheet_gets_a_new_deck(self, col, web):
        info = connect_deck(col, web.url("S1"), "Biology", is_test_deck=True)

        assert info["local_deck_name"] == "Sheets2Anki::Biology"
        assert info["remote_deck_name"] == "Biology"
        assert info["is_test_deck"] is True
        assert cm.get_remote_decks() == {"S1": info}
        assert col.decks.name(info["local_deck_id"]) == "Sheets2Anki::Biology"

    def test_a_deck_of_the_user_is_never_taken_over(self, col, web, add_basic):
        """Connecting used to reuse a deck of the same name, and later empty it."""
        mine = add_basic("Sheets2Anki::Biology")
        add_basic("Sheets2Anki::Biology_2::Child")

        info = connect_deck(col, web.url("S1"), "Biology")

        assert info["local_deck_name"] == "Sheets2Anki::Biology_3"
        assert mine.cards()[0].did != info["local_deck_id"]

    @pytest.mark.parametrize("row", [None, ROW])
    def test_an_empty_deck_is_used(self, col, connect, remote_deck, row):
        connect("S2", "Physics").sync(ROW)
        existing = col.decks.id("sheets2anki::BIOLOGY")

        assert connect("S1", content=row and remote_deck(row)).deck_id == existing

    def test_a_filtered_deck_is_not_used(self, col, web):
        col.decks.new_filtered("Sheets2Anki::Biology")

        info = connect_deck(col, web.url("S1"), "Biology")

        assert info["local_deck_name"] == "Sheets2Anki::Biology_2"

    def test_equal_titles_do_not_share_a_deck(self, connect, col):
        first = connect("S1", "Biology")
        second = connect("S2", "BIOLOGY")
        third = connect("S3", "Biology")

        assert first.info["remote_deck_name"] == "Biology"
        assert second.info["remote_deck_name"] == "BIOLOGY #conflict1"
        assert third.info["remote_deck_name"] == "Biology #conflict2"
        assert len({d.deck_id for d in (first, second, third)}) == 3

    def test_a_missing_title(self):
        assert (
            decks.resolve_remote_name_conflict(
                "https://docs.google.com/spreadsheets/d/S1/edit", " "
            )
            == "RemoteDeck"
        )


class TestReconnecting:
    def test_the_history_continues(self, col, connect, study):
        deck = connect()
        deck.sync(ROW)
        card = study(deck.notes()["Ana_1"])
        col.decks.rename(deck.deck_id, "My name")
        cm.disconnect_deck(deck.url)

        again = connect()

        assert again.info["local_deck_name"] == "My name"
        assert again.sync(ROW).unchanged == 1
        assert col.get_card(card.id).ivl == 30

    def test_an_older_version_connected_it(self, connect):
        deck = connect()
        deck.sync(ROW)
        deck.as_in_303()
        cm.disconnect_deck(deck.url)

        again = connect()

        assert again.sync(ROW).unchanged == 1
        assert again.info["deletion_declined"] is False

    def test_the_spreadsheet_was_renamed_meanwhile(self, col, connect, study):
        deck = connect()
        deck.sync(ROW)
        study(deck.notes()["Ana_1"])
        cm.disconnect_deck(deck.url)

        again = connect(name="Biology 2")

        assert deck_name(col, again) == "Sheets2Anki::Biology 2"
        assert set(again.info["note_types"].values()) == {
            "Sheets2Anki - Biology 2 - Ana - Basic"
        }
        assert again.sync(ROW).unchanged == 1

    def test_the_deck_was_deleted_meanwhile(self, col, connect):
        deck = connect()
        deck.sync(ROW)
        old_id = deck.deck_id
        cm.disconnect_deck(deck.url)
        anki_ops.remove_decks(col, anki_ops.deck_tree_ids(col, old_id))

        again = connect()

        assert again.deck_id != old_id
        assert again.sync(ROW).created == 1

    def test_the_deck_is_not_shared_with_another_spreadsheet(self, col, connect):
        deck = connect("S1")
        deck.sync(ROW)
        cm.disconnect_deck(deck.url)

        other = connect("S2")

        assert other.deck_id != deck_id_of(cm.get_disconnected_decks()["S1#"])
        assert deck_name(col, other) == "Sheets2Anki::Biology_2"
        assert connect("S1").deck_id != other.deck_id

    @pytest.mark.parametrize("is_known_to_both", [False, True])
    def test_another_spreadsheet_has_the_deck_now(self, col, connect, is_known_to_both):
        """Version 3.0.3 put two spreadsheets with the same title into one deck."""
        first, second = connect("S1"), connect("S2", "Physics")
        shared = first.deck_id
        cm.disconnect_deck(first.url)
        if is_known_to_both:
            cm.update_deck_info(second.key, local_deck_id=shared)
        else:
            cm.link_local_deck(second.key, shared, "Sheets2Anki::Biology")

        again = connect("S1")

        assert second.deck_id == shared
        assert deck_name(col, again) == "Sheets2Anki::Biology_2"

    @pytest.mark.parametrize("own_ids", [[], ["mine", "77", ""]])
    def test_notes_of_a_forgotten_deck_are_adopted(
        self, col, connect, study, remote_deck, own_ids
    ):
        """
        For example after ``meta.json`` was deleted. It does not matter if the user added
        more notes by hand, with the same note type.
        """
        deck = connect()
        deck.sync(ROW)
        deck_id = deck.deck_id
        note = deck.notes()["Ana_1"]
        study(note)
        for own_id in own_ids:
            mine = col.new_note(note.note_type())
            mine["ID"], mine["QUESTION"] = own_id, "mine"
            col.add_note(mine, deck_id)
        deck.forget()

        again = connect(content=remote_deck(ROW))

        assert again.deck_id == deck_id
        assert again.sync(ROW).unchanged == 1
        assert col.note_count() == 1 + len(own_ids)

    @pytest.mark.parametrize("row, name", [(ROW, "Biology"), (OTHER_ROW, "Biology_2")])
    def test_a_forgotten_deck_is_adopted_by_its_content(
        self, col, connect, web, remote_deck, row, name
    ):
        # Regression: version 3.0.3 did not remember a disconnected deck. Another
        # spreadsheet with the same title got it, and deleted the notes in it.
        first = connect("S1")
        first.sync(ROW)
        first.forget()
        url, content = web.url("S2"), remote_deck(row)
        expected = f"Sheets2Anki::{name}"

        preview = decks.preview_local_deck(col, url, "Biology", content)
        info = connect_deck(col, url, "Biology", content)

        assert preview == (expected, row == ROW)
        assert info["local_deck_name"] == expected

    @pytest.mark.parametrize(
        "content, name",
        [(None, "Biology_2"), (OTHER_ROW, "Biology_2"), (ROW, "Biology")],
    )
    def test_notes_with_another_title(self, col, connect, remote_deck, content, name):
        """Only the content of the spreadsheet tells whether they are from it."""
        deck = connect("S1", "Physics")
        deck.sync(ROW)
        col.decks.rename(deck.deck_id, "Sheets2Anki::Biology")
        deck.forget()

        again = connect("S2", content=content and remote_deck(content))

        assert deck_name(col, again) == f"Sheets2Anki::{name}"

    @pytest.mark.parametrize("gid", [None, "0"])
    def test_the_deck_is_gone_but_not_its_notes(
        self, col, connect, remote_deck, study, gid
    ):
        # Regression: the note types were forgotten as well, so the notes the user had
        # moved elsewhere were not recognized. The next sync made a copy of each.
        deck = connect()
        deck.sync(ROW)
        note = deck.notes()["Ana_1"]
        study(note)
        cm.disconnect_deck(deck.url)
        col.set_deck([card.id for card in note.cards()], col.decks.id("Mine"))
        col.decks.remove([deck_id_of(cm.get_disconnected_decks()["SHEET1#"])])

        again = connect(name="Biology 2", gid=gid, content=remote_deck(ROW))

        assert deck_name(col, again) == "Sheets2Anki::Biology 2"
        assert not cm.get_disconnected_decks()
        assert again.sync(ROW).unchanged == 1
        assert col.note_count() == 1
        [name] = again.info["note_types"].values()
        assert name == note.note_type()["name"]
        assert name == "Sheets2Anki - Biology 2 - Ana - Basic"

    TAB_7, TAB_8 = (
        [("1", "What is DNA?", "a molecule", "true", "Ana")],
        [("1", "What is an acid?", "it donates protons", "true", "Ana")],
    )

    @pytest.fixture
    def biology(self, connect, remote_deck):
        """A spreadsheet of which one tab was connected."""
        deck = connect("S1", gid="7", content=remote_deck(*self.TAB_7))
        deck.sync(*self.TAB_7)
        return deck

    def test_another_tab_gets_a_deck_of_its_own(
        self, col, connect, biology, remote_deck, study
    ):
        # Regression: "disconnect the deck and add the link of the right tab" wrote the
        # questions of that tab into the notes of the first one, if their ids were equal.
        note = biology.notes()["Ana_1"]
        study(note)
        first_id = biology.deck_id
        cm.disconnect_deck(biology.url)
        content = remote_deck(*self.TAB_8)
        other_link = biology.url.replace("gid=7", "gid=8")

        preview = decks.preview_local_deck(col, other_link, "Biology", content)
        other = connect("S1", gid="8", content=content)

        assert preview == ("Sheets2Anki::Biology_2", False)
        assert (deck_name(col, other), other.info["sheet_gid"]) == (preview[0], "8")
        assert other.sync(*self.TAB_8).created == 1
        assert col.get_note(note.id)["QUESTION"] == "What is DNA?"

        # The first tab finds its deck again, too.
        cm.disconnect_deck(other.url)
        again = connect("S1", gid="7", content=remote_deck(*self.TAB_7))
        assert again.deck_id == first_id
        assert again.sync(*self.TAB_7).unchanged == 1
        assert note.id in {n.id for n in again.notes().values()}

    @pytest.mark.parametrize("gid, content", [("7", TAB_8), ("8", TAB_7), (None, None)])
    def test_the_same_tab_goes_on(
        self, col, connect, biology, remote_deck, gid, content
    ):
        """Its rows may have changed, or its link: the first tab has several."""
        deck_id = biology.deck_id
        col.decks.rename(deck_id, "My biology")
        cm.disconnect_deck(biology.url)

        content = remote_deck(*content) if content else None
        again = connect("S1", gid=gid, content=content)

        assert (again.deck_id, again.info["sheet_gid"]) == (deck_id, gid)

    @pytest.mark.parametrize("is_deleted", [False, True])
    def test_a_disconnected_deck_without_notes(self, col, connect, is_deleted):
        """Only the link tells that it belongs to the same spreadsheet."""
        deck = connect("S1", gid="7")
        cm.disconnect_deck(deck.url)
        if is_deleted:
            col.decks.remove([deck_id_of(cm.get_disconnected_decks()["S1#7"])])

        again = connect("S1")

        assert deck_name(col, again) == "Sheets2Anki::Biology"
        assert [*cm.get_disconnected_decks()] == ["S1#7"] * is_deleted

    def test_a_failure_while_the_marks_change(
        self, col, connect, remote_deck, students, monkeypatch
    ):
        """The user replaced the tab by a copy, and connects it again."""
        students("Ana", "Bia")
        content = [(str(n), f"q{n}", "a", "true", "Ana, Bia") for n in range(3)]
        deck = connect("S1", gid="0", content=remote_deck(*content))
        deck.sync(*content)
        cm.disconnect_deck(deck.url)
        update = col.models.update_dict

        def fail_after_the_first_mark(*args, **options):
            if Marks(col).of("S1#7"):
                raise OSError("The disk is full")
            return update(*args, **options)

        with monkeypatch.context() as patch:
            patch.setattr(col.models, "update_dict", fail_after_the_first_mark)
            with pytest.raises(OSError):
                connect("S1", gid="7", content=remote_deck(*content))
        assert len(Marks(col).of("S1#0")) == 2

        # Regression: only one student went on with the notes, and the other one got a second
        # deck.
        again = connect("S1", gid="7", content=remote_deck(*content))
        assert again.sync(*content).unchanged == 6

    @pytest.mark.parametrize("count", [2, 5])
    def test_two_tabs_in_turns(self, col, connect, remote_deck, count):
        # Regression: only the last one was remembered, so the other one started from zero.
        tabs = {"7": rows("DNA", count), "8": rows("acid", count)}
        found = []
        for gid, content in 2 * [*tabs.items()]:
            deck = connect("S1", gid=gid, content=remote_deck(*content))
            stats = deck.sync(*content)
            found.append((deck_name(col, deck), stats.created, stats.unchanged))
            cm.disconnect_deck(deck.url)

        first, second = "Sheets2Anki::Biology", "Sheets2Anki::Biology_2"
        assert found[:2] == [(first, count, 0), (second, count, 0)]
        assert found[2:] == [(first, 0, count), (second, 0, count)]

    def test_tabs_that_may_be_the_same(self, col, connect, remote_deck):
        """
        One link of the first tab names it, the other one does not. And a tab with the same
        rows may be a copy, or the same one with a new number. What is in them now tells.
        """
        content = {gid: remote_deck(*rows(f"tab {gid}")) for gid in ("7", None, "9")}
        for gid in ("7", None):
            deck = connect("S1", gid=gid, content=content[gid])
            deck.sync(*rows(f"tab {gid}"))
            cm.disconnect_deck(deck.url)
        link = deck.url

        def in_doubt(url, gid):
            return decks.tabs_in_doubt(col, url, content[gid])

        assert in_doubt(f"{link}#gid=7", None) == {}  # They were connected before.
        assert in_doubt(link, None) == {}
        assert in_doubt(link, "7") == {"S1#7": "7"}  # This is the first one now.
        assert in_doubt(f"{link}#gid=8", "9") == {"S1#": None}
        assert in_doubt(f"{link}#gid=8", "7") == {"S1#": None, "S1#7": "7"}
        assert in_doubt(link.replace("S1", "S2"), "7") == {}
        without_marks(col)
        cm.forget_deck("S1#")
        assert in_doubt(link, "9") == {"S1#7": "7"}
        assert in_doubt(f"{link}#gid=8", "9") == {}
        assert decks.tabs_in_doubt(col, link, remote_deck()) == {}

    @pytest.fixture
    def goes_on(self, col, connect, remote_deck):
        """
        Tells whether a tab goes on with the deck that the spreadsheet had with a link that
        names none. Each letter is a row.
        """

        def rows_of(letters):
            return [(name, f"question {name}", "a", "true", "Ana") for name in letters]

        def ask(current, older, linked, first):
            """
            Args:
                current: The rows of the last synchronization.
                older: Rows before that. The user has moved their notes out of the deck.
                linked: The rows of the tab that the link names now.
                first: Those of the tab that the other link leads to now.
            """
            deck = connect("S1")
            deck.sync(*rows_of(older))
            col.set_deck(col.find_cards(""), col.decks.id("Mine"))
            deck.sync(*rows_of(current))
            cm.disconnect_deck(deck.url)
            now = {"S1#": remote_deck(*rows_of(first))}
            content = remote_deck(*rows_of(linked))
            link = f"{deck.url}#gid=7"
            assert decks.tabs_in_doubt(col, link, content) == {"S1#": None}
            return decks.preview_local_deck(col, link, "Biology", content, now)[1]

        return ask

    @pytest.mark.parametrize(
        ("current", "older", "linked", "first", "expected"),
        [
            # What was there last tells first, although it is less.
            ("abc", "defgh", "defgh", "abc", False),
            ("abc", "defgh", "abc", "defgh", True),
            # If it is in neither of them now, the older notes tell.
            ("xyz", "defgh", "defgh", "abc", True),
            ("xyz", "defgh", "abc", "defgh", False),
            # The other one has more of them, although most of its rows are others.
            ("abcdefghij", "", "abcd", "abcdeklmnopqrstuvwxyz", False),
            ("abcdefghij", "", "abcde", "abcdeklmnopqrstuvwxyz", True),
        ],
    )
    def test_the_first_tab_has_other_rows(
        self, goes_on, current, older, linked, first, expected
    ):
        """What the notes come from is in the tab of the link, or in the first one."""
        # Regression: if the user had kept many older notes, all of them counted. So the tab
        # got a second deck, and all of its notes were made again.
        assert goes_on(current, older, linked, first) == expected

    @pytest.mark.parametrize(
        ("current", "older", "expected"),
        [
            ("ab", "", True),
            ("abc", "", False),
            ("a", "b", True),
            ("a", "bc", False),
        ],
    )
    def test_all_questions_are_others(self, goes_on, current, older, expected):
        """
        The linked tab is the first one, but has other questions. If there were only one or
        two, the user may have changed them. If not, another tab was the first one.
        """
        # Regression: that took ten questions. The notes of fewer got those of this tab, also
        # in the decks of the user.
        assert goes_on(current, older, "xyz", "xyz") == expected

    @pytest.mark.parametrize("is_known", [False, True])
    def test_a_hint_that_the_questions_are_others(
        self, col, connect, remote_deck, is_known
    ):
        """It is only for a tab that gets a new deck."""
        old, new = rows("old", 12), rows("new", 12)
        for gid, content in [(None, old), ("7", new)][: 1 + is_known]:
            deck = connect("S1", gid=gid, content=remote_deck(*content))
            deck.sync(*content)
            cm.disconnect_deck(deck.url)

        link, content = f"{deck.url.partition('#')[0]}#gid=7", remote_deck(*new)
        name = decks.deck_with_other_questions(col, link, content, {"S1#": content})

        assert name == ("" if is_known else "Sheets2Anki::Biology")

    @pytest.mark.parametrize("gid, column", [("7", 1), ("7", 2), (None, 2)])
    def test_an_old_copy_of_a_tab(self, connect, remote_deck, gid, column):
        """It fits the notes better than the original does, where a cell was corrected."""
        copied = rows("DNA")
        original = connect("S1", gid=gid, content=remote_deck(*copied))
        original.sync(*copied)
        deck_id = original.deck_id
        cm.disconnect_deck(original.url)
        corrected = [[*row] for row in copied]
        corrected[0][column] = "corrected"
        other_tabs = {f"S1#{gid or ''}": remote_deck(*corrected)}

        copy = connect(
            "S1", gid="8", content=remote_deck(*copied), other_tabs=other_tabs
        )

        assert copy.deck_id != deck_id

    @pytest.fixture
    def first_tab(self, col, connect, remote_deck):
        """
        The link here did not name it. The one on another computer did, and tells that it is
        tab 7.
        """
        deck = connect("S1", content=remote_deck(*self.TAB_7))
        deck.sync(*self.TAB_7)
        cm.disconnect_deck(deck.url)
        move_marks(col, Marks(col).of("S1#"), "S1#7")
        return deck

    @pytest.mark.parametrize(
        ("link", "in_doubt"), [("", {"S1#7": "7"}), ("#gid=7", {}), ("#gid=8", {})]
    )
    def test_a_tab_that_only_the_marks_name(
        self, col, first_tab, remote_deck, link, in_doubt
    ):
        """
        Another one may be the first now. If only the link told, that one would go on with
        the notes, and tab 7 would start from zero.
        """
        content = remote_deck(*self.TAB_8)

        assert decks.tabs_in_doubt(col, first_tab.url + link, content) == in_doubt

        [(key, info)] = cm.get_disconnected_decks().items()
        assert (key, info["sheet_gid"]) == ("S1#7", "7")

    @pytest.mark.parametrize("gid", [None, "7"])
    def test_an_entry_without_a_deck(self, col, web, connect, remote_deck, gid):
        """It tells nothing. The spreadsheet goes on with the one that has the notes."""
        content = remote_deck(*self.TAB_7)
        deck = connect("S1", gid="0", content=content)
        deck.sync(*self.TAB_7)
        deck_id = deck.deck_id
        empty = cm.create_deck_info(deck.url, None, "", "Biology", sheet_gid=None)
        meta = cm.get_meta()
        meta["disconnected_decks"]["S1#"] = empty
        cm.save_meta(meta)
        cm.disconnect_deck(deck.url)
        assert [*cm.get_disconnected_decks()] == ["S1#", "S1#0"]

        link = web.url("S1") + (f"#gid={gid}" if gid else "")
        in_doubt = decks.tabs_in_doubt(col, link, content)
        other_tabs = dict.fromkeys(in_doubt, content)
        again = connect("S1", gid=gid, content=content, other_tabs=other_tabs)

        assert in_doubt == {"S1#0": "0"}
        assert (again.deck_id, again.info["sheet_gid"]) == (deck_id, gid)

    @pytest.fixture
    def gone(self, col, connect, remote_deck):
        """
        Returns the information about two tabs: one whose link names it, and the first one of
        that time. The deck and the notes of the first one do not exist here any more.
        """
        entries = []
        for gid, content in (("7", self.TAB_7), (None, self.TAB_8)):
            deck = connect("S1", gid=gid, content=remote_deck(*content))
            deck.sync(*content)
            entries.append(deck.info)
            cm.disconnect_deck(deck.url)
        deck_id = entries[1]["local_deck_id"]
        anki_ops.remove_decks(col, anki_ops.deck_tree_ids(col, deck_id))
        return entries

    @pytest.mark.parametrize("is_downloaded", [True, False])
    def test_a_link_of_a_tab_that_is_gone(
        self, col, web, connect, remote_deck, gone, is_downloaded
    ):
        """The user has put the other tab in front, and that one still has its deck."""
        tab, first = gone
        link, content = web.url("S1"), remote_deck(*self.TAB_7)
        assert decks.tabs_in_doubt(col, link, content) == {"S1#7": "7"}
        other_tabs = {"S1#7": content} if is_downloaded else {}

        again = connect("S1", content=content, other_tabs=other_tabs)

        assert again.deck_id == tab["local_deck_id"]
        assert again.info["deletion_declined"] is not is_downloaded
        # The link is still the one that the user has chosen here. What is known of its
        # former tab stays, in case the notes come back from another computer.
        assert again.info["sheet_gid"] is None
        assert first["local_deck_id"] in again.info["other_deck_ids"]
        assert first["note_types"].keys() <= again.info["note_types"].keys()
        assert counts(again.sync(*self.TAB_7)) == {"unchanged": len(self.TAB_7)}

    def test_a_tab_that_is_gone_and_cannot_be_read(self, connect, gone):
        """Nothing tells that it is the other one now."""
        tab, _ = gone
        again = connect("S1", content=None)
        assert again.deck_id != tab["local_deck_id"]
        assert not again.info["deletion_declined"]

    @pytest.mark.parametrize("is_declined", [False, True])
    def test_what_is_known_of_a_tab_that_is_gone(
        self, connect, remote_deck, gone, is_declined
    ):
        """It has other rows than the other tab, so it starts anew."""
        meta = cm.get_meta()
        meta["disconnected_decks"]["S1#"]["deletion_declined"] = is_declined
        cm.save_meta(meta)

        again = connect("S1", content=remote_deck(*self.TAB_8))

        assert again.info["deletion_declined"] is is_declined
        assert again.sync(*self.TAB_8).created == len(self.TAB_8)

    def test_two_entries_of_one_tab(self, col, connect, remote_deck):
        """It has two decks, and the marks tell which one it goes on with."""
        entries = []
        for gid, content in (("7", self.TAB_8), (None, self.TAB_7)):
            deck = connect("S1", gid=gid, content=remote_deck(*content))
            deck.sync(*content)
            entries.append(deck.info)
            cm.update_deck_info("S1", deletion_declined=gid is not None)
            cm.disconnect_deck(deck.url)
        move_marks(col, Marks(col).of("S1#"), "S1#7")

        again = connect("S1", gid="7", content=remote_deck(*self.TAB_7))

        assert cm.get_disconnected_decks() == {}
        ids = [info["local_deck_id"] for info in entries]
        assert (again.deck_id, again.info["other_deck_ids"]) == (ids[1], [ids[0]])
        types = {i for info in entries for i in info["note_types"]}
        assert again.info["note_types"].keys() == types
        assert again.info["deletion_declined"]

    @pytest.fixture
    def marked(self, col, connect, remote_deck, students):
        """Returns a deck whose note types were made for the given tabs."""
        row = ["1", "q1", "a", "true", "Ana, Bia"]

        def make(*others, **tabs):
            content = [row, *others]
            students(*tabs)
            deck = connect("S1", content=remote_deck(*content))
            deck.sync(*content)
            without_marks(col)
            for note_type_id, name in deck.info["note_types"].items():
                [student] = (student for student in tabs if student in name)
                put_mark(col, int(note_type_id), tabs[student], student, "Basic")
            assert Marks(col).tabs_of("S1").keys() == {*tabs.values()}
            return deck

        return make

    def test_one_deck_of_two_tabs(self, col, connect, marked):
        """
        The user has put another tab in front. So the deck of a link that names none has
        the note types of both, and stays with this link.
        """
        deck_id = (deck := marked(Ana="S1#7", Bia="S1#8")).deck_id
        cm.disconnect_deck(deck.url)

        again = connect("S1")

        assert (again.deck_id, again.info["sheet_gid"]) == (deck_id, None)
        assert cm.get_disconnected_decks() == {}
        assert Marks(col).tabs_of("S1").keys() == {"S1#7", "S1#8"}

    def test_a_copy_of_two_tabs(self, col, connect, marked, remote_deck):
        """It goes on with all notes, whichever link their note types were made for."""
        deck_id = (deck := marked(Ana="S1#7", Bia="S1#")).deck_id
        cm.disconnect_deck(deck.url)
        content = remote_deck(["1", "q1", "a", "true", "Ana, Bia"])

        copy = connect("S1", gid="8", content=content, other_tabs={"S1#": content})

        assert copy.deck_id == deck_id
        assert Marks(col).tabs_of("S1").keys() == {"S1#8"}

    def test_a_note_type_of_two_tabs(self, col, connect, marked, remote_deck):
        """It does not go with one of them, because it is not certain whose it is."""
        deck = marked(Ana="S1#7", Bia="S1#")
        cm.disconnect_deck(deck.url)
        [shared] = map(str, Marks(col).of("S1#"))
        meta = cm.get_meta()
        info = cm.create_deck_info("", 77, "Other", "Other", sheet_gid="9")
        info["note_types"] = {shared: "Sheets2Anki - Other - Bia - Basic"}
        info["unclear_notes"] = {shared: []}
        meta["disconnected_decks"]["S1#9"] = info
        cm.save_meta(meta)
        content = remote_deck(["1", "q1", "a", "true", "Ana, Bia"])

        connect("S1", gid="8", content=content, other_tabs={"S1#": content})

        assert Marks(col).tabs_of("S1").keys() == {"S1#8", "S1#"}

    def test_a_link_of_version_303(self, col, connect, marked, remote_deck):
        """
        That version always used the first tab, whatever its link names. So only the marks
        tell the gid, and the user did not replace a link that names it.
        """
        deck = marked(Ana="S1#7", Bia="S1#7")
        link = deck.url
        cm.update_deck_info("S1", remote_deck_url=f"{link}#gid=5")
        cm.disconnect_deck(link)
        content = remote_deck(["1", "q1", "a", "true", "Ana, Bia"])

        again = connect("S1", content=content, other_tabs={"S1#7": content})

        assert (again.info["sheet_gid"], again.info["followed_gid"]) == (None, "7")
        assert Marks(col).tabs_of("S1").keys() == {"S1#7"}

    def test_all_notes_are_in_a_deck_of_the_user(
        self, col, connect, marked, remote_deck
    ):
        """
        On another computer, the link names the tab. So the marks tell that it is the same
        one, although all questions are others now.
        """
        deck_id = (deck := marked(Ana="S1#7", Bia="S1#7")).deck_id
        col.set_deck(col.find_cards(""), col.decks.id("Mine"))
        cm.disconnect_deck(deck.url)

        again = connect("S1", gid="7", content=remote_deck(*self.TAB_8))

        assert again.deck_id == deck_id
        assert cm.get_disconnected_decks() == {}

    def test_a_subdeck_of_another_link(self, col, connect, marked, remote_deck):
        """The user has moved the notes for which the other link had made a note type."""
        deck_id = (deck := marked(Ana="S1#7", Bia="S1#")).deck_id
        subdeck = col.decks.by_name("Sheets2Anki::Biology::Bia")
        col.decks.rename(subdeck, "Mine::Biology::Bia")
        cm.disconnect_deck(deck.url)

        again = connect("S1", content=remote_deck(["1", "q1", "a", "true", "Ana, Bia"]))

        assert again.deck_id == deck_id
        assert cm.get_disconnected_decks() == {}

    def test_a_deck_of_two_links(self, col, marked, remote_deck):
        """
        Only one of them named the tab. That is enough on a new computer: the other one may
        lead to another tab by now.
        """
        deck = marked(Ana="S1#", Bia="S1#7")
        cm.forget_deck(cm.disconnect_deck(deck.url))

        in_doubt = decks.tabs_in_doubt(col, deck.url, remote_deck(*self.TAB_8))

        assert in_doubt == {"S1#7": "7"}

    @pytest.mark.parametrize(
        "moved, gid", [([], "7"), (["Ana"], None), (["Ana", "Bia"], "7")]
    )
    def test_the_notes_that_tell_the_tab(self, col, marked, moved, gid):
        """Those in the deck do. If the user has moved them all, those elsewhere do."""
        row = ["2", "q2", "a", "true", "Ana"]
        deck = marked(row, Ana="S1#7", Bia="S1#")

        for student in moved:
            subdeck = col.decks.by_name(f"Sheets2Anki::Biology::{student}")
            col.decks.rename(subdeck, f"Mine::{student}")

        assert decks.gid_in_use(col, deck.key) == gid

    def test_the_notes_that_tell_whose_the_note_types_are(self, col, marked):
        """Those that the user has moved out of the deck do not, although they are more."""
        rows = [[str(n), f"q{n}", "a", "true", "Ana"] for n in (2, 3)]
        rows.append(["4", "q4", "a", "true", "Caio"])
        deck = marked(*rows, Ana="S1#7", Bia="S1#", Caio="S1#8")
        subdeck = col.decks.by_name("Sheets2Anki::Biology::Ana")
        col.decks.rename(subdeck, "Mine::Ana")

        decks.apply_marks(col)

        assert len(deck.info["note_types"]) == 3

    def test_a_deck_without_notes(self, col, marked):
        """The marks of its note types still tell which tab it is for."""
        deck = marked(Ana="S1#7", Bia="S1#7")

        col.remove_notes(col.find_notes(""))

        assert decks.gid_in_use(col, deck.key) == "7"

    @pytest.mark.parametrize(
        "gid, is_compared, is_certain",
        [("8", False, False), ("8", True, True), ("7", False, True)],
        ids=["another tab", "the same content", "the same tab"],
    )
    def test_the_first_deletion_after_another_tab(
        self, connect, remote_deck, gid, is_compared, is_certain
    ):
        """
        The user is asked if only the questions tell that it is the one from before. If both
        have the same content now, that is certain.
        """
        rows_there = rows("DNA")
        content = remote_deck(*rows_there)
        first = connect("S1", gid="7", content=content)
        first.sync(*rows_there)
        deck_id = first.deck_id
        cm.disconnect_deck(first.url)
        other_tabs = {"S1#7": content} if is_compared else {}

        deck = connect("S1", gid=gid, content=content, other_tabs=other_tabs)

        assert deck.deck_id == deck_id
        asked = []
        stats = deck.sync(*rows_there[1:], confirm_deletion=lambda *a: asked.append(a))
        assert (stats.unchanged, stats.deleted) == (4, int(is_certain))
        assert asked == ([] if is_certain else [("Sheets2Anki::Biology", 1, 5, [])])

    @pytest.mark.parametrize("older", [0, 10])
    def test_two_tabs_that_were_put_together(self, connect, remote_deck, older):
        """
        The new one goes on with the one that has most of its notes. Those of rows that were
        gone before do not count.
        """
        small, large = rows("DNA", 5)[3:], rows("DNA", 5)[:3]
        kept = [(f"old {n}", "?", "a", "true", "Ana") for n in range(older)]
        ids = []
        for gid, content in (("7", small), ("8", large)):
            deck = connect("S1", gid=gid, content=remote_deck(*content))
            if gid == "7" and kept:
                deck.sync(*kept)
            deck.sync(*content)
            ids.append(deck.deck_id)
            cm.disconnect_deck(deck.url)

        both = connect("S1", gid="9", content=remote_deck(*small, *large))

        assert both.deck_id == ids[1]
        assert cm.get_disconnected_decks().keys() == {"S1#7"}

    @pytest.mark.parametrize("gid", ["7", "8"])
    def test_notes_that_may_be_of_another_spreadsheet(
        self, connect, remote_deck, biology, gid
    ):
        """They say nothing about the one that had their note type at last."""
        old = [(f"old {n}", "?", "a", "true", "Ana") for n in range(3)]
        biology.sync(*self.TAB_7, *old)
        notes = biology.notes()
        [note_type_id] = {note.mid for note in notes.values()}
        unclear = {str(note_type_id): [notes[f"Ana_{row[0]}"].id for row in old]}
        cm.update_deck_info("S1", unclear_notes=unclear)
        deck_id = biology.deck_id
        cm.disconnect_deck(biology.url)

        again = connect("S1", gid=gid, content=remote_deck(*self.TAB_7))

        assert again.deck_id == deck_id
        assert again.info["unclear_notes"] == unclear

    def test_a_title_that_cannot_be_read(self, connect, remote_deck):
        """It gets the one it had when it was connected the last time."""
        first = connect("S1", "Physics", gid="7")
        first.sync(ROW)
        cm.disconnect_deck(first.url)
        connected = [
            connect("S2", "Biology"),
            connect("S1", "Biology", gid="8", content=remote_deck(OTHER_ROW)),
            connect("S3", "Chemistry"),
        ]
        assert connected[1].info["remote_deck_name"] == "Biology #conflict1"
        for deck in connected:
            cm.disconnect_deck(deck.url)

        assert decks.known_title(first.url, None) == "Biology"
        assert decks.known_title(first.url, "New") == "New"
        assert decks.known_title(first.url.replace("S1", "S4"), None) == (
            "Spreadsheet S4"
        )

    def test_notes_of_another_one_in_a_deck_with_its_name(self, col, connect):
        """The names of their note types say that they are of a "Biology". It is another."""
        first = connect("S1")
        first.sync(ROW, ("2", "q2", "a", "true", "Ana"))
        col.decks.rename(first.deck_id, "Mine")
        card = first.notes()["Ana_1"].cards()[0]
        col.set_deck([card.id], col.decks.id("Sheets2Anki::Biology::Ana"))
        cm.disconnect_deck(first.url)

        assert deck_name(col, connect("S2")) == "Sheets2Anki::Biology_2"


class TestNewComputer:
    """AnkiWeb has the collection, but not the settings of the add-on."""

    @pytest.fixture
    def use(self, connect, remote_deck):
        """Connects a tab with these rows and synchronizes it."""

        def connect_and_sync(sheet_id, gid, content):
            deck = connect(sheet_id, gid=gid, content=remote_deck(*content))
            deck.sync(*content)
            return deck

        return connect_and_sync

    @pytest.fixture(params=["3.0.3", "this version"])
    def forget_settings(self, col, students, request):
        """Forgets them after one of these versions has made the notes."""

        def forget():
            enabled = cm.get_enabled_students()
            cm.save_meta(cm.complete_meta({}))
            students(*enabled)
            if request.param == "3.0.3":
                without_marks(col)

        return forget

    @staticmethod
    def notes(col):
        """Returns what a new note would change."""
        found = map(col.get_note, col.db.list("select id from notes"))
        return {
            note.id: (note.fields[:2], note.mid, note.cards()[0].did) for note in found
        }

    @pytest.mark.parametrize("on_the_new_one", [(0, 1), (1, 0), (1,)])
    @pytest.mark.parametrize(
        ("tabs", "at_once"),
        [
            ([("S1", None), ("S2", None)], True),
            ([("S1", None), ("S2", None)], False),
            ([("S1", "0"), ("S1", "7")], False),
        ],
        ids=["two at once", "last year and this year", "two tabs"],
    )
    def test_two_with_the_same_title(
        self, col, use, forget_settings, tabs, at_once, on_the_new_one
    ):
        # Regression: the note types of the second one have another name than expected. Its
        # notes were not found, and made again.
        contents = [rows("old"), rows("new")]

        def use_all(numbers):
            for number in numbers:
                deck = use(*tabs[number], contents[number])
                if not at_once:
                    cm.disconnect_deck(deck.url)

        use_all((0, 1))
        before = self.notes(col)
        assert len(before) == 10
        forget_settings()
        col.db.execute("update col set scm = 0, ls = 1")

        use_all(on_the_new_one)

        assert self.notes(col) == before
        assert not col.schema_changed()

    # What the copy has instead of the rows of the original
    COPIES = {
        "a few": rows("question", 4),
        "less": rows("question", 8),
        "more": rows("question", 10) + [["x", "new", "a", "true", "Ana"]],
        "corrected": rows("new", 1) + rows("question", 10)[1:],
        "another student": [[*row[:4], "Ana, Bia"] for row in rows("question", 8)],
        "half": rows("question", 5)
        + [[f"x{n}", "q", "", "true", "Ana"] for n in range(5)],
    }

    @pytest.mark.parametrize("order", [(0, 1), (1, 0)])
    @pytest.mark.parametrize("renamed", [(), (0,), (1,), (0, 1)])
    @pytest.mark.parametrize("copy", COPIES)
    def test_a_copy_of_the_spreadsheet(
        self, col, students, use, forget_settings, copy, renamed, order
    ):
        # Regression: the one that was connected first got the deck with the name that the
        # add-on gave it, or else the larger one, although the other one had its rows.
        students("Ana", "Bia")
        contents = [rows("question", 10), self.COPIES[copy]]
        decks = [use(f"S{n}", None, contents[n]).deck_id for n in (0, 1)]
        for number in renamed:
            col.decks.rename(decks[number], f"Mine {number}")
        before = {note_id: note[:2] for note_id, note in self.notes(col).items()}
        forget_settings()

        found = {n: use(f"S{n}", None, contents[n]).deck_id for n in order}

        assert [found[0], found[1]] == decks
        after = {note_id: note[:2] for note_id, note in self.notes(col).items()}
        assert after == before

    @pytest.mark.parametrize("name", ["Sheets2Anki::Biology", "Mine"])
    @pytest.mark.parametrize("is_back", [False, True])
    def test_most_notes_are_of_rows_that_were_gone(
        self, col, use, forget_settings, name, is_back
    ):
        """
        The user has kept them. So they do not tell whose the deck is, unless the rows are
        back, and those of the others gone.
        """
        first, second = rows("first", 10, 50), rows("second")
        deck = use("S1", None, first)
        stats = deck.sync(*second, confirm_replacement=lambda *_: True)
        assert counts(stats) == {"created": 5}
        col.decks.rename(deck_id := deck.deck_id, name)
        before = self.notes(col)
        forget_settings()

        # Regression: it got another deck, and all notes were made again.
        deck = use("S1", None, first if is_back else second)

        assert deck.deck_id == deck_id
        # If the rows of the others are gone now, they may be, too.
        after = self.notes(col)
        assert after.items() <= before.items()
        assert len(after) >= (10 if is_back else 15)

    @pytest.mark.parametrize("order", [(0, 1), (1, 0)])
    def test_a_copy_of_a_spreadsheet_without_its_former_rows(
        self, col, use, forget_settings, order
    ):
        """The user has kept the notes of these rows, which the copy never had."""
        contents = [rows("question", 10), rows("question", 8)]
        first = use("S0", None, rows("old", 20, 50))
        stats = first.sync(*contents[0], confirm_replacement=lambda *_: True)
        assert counts(stats) == {"created": 10}
        expected = [first.deck_id, use("S1", None, contents[1]).deck_id]
        before = self.notes(col)
        forget_settings()

        # Regression: the deck of the copy seemed to fit the original better.
        found = {n: use(f"S{n}", None, contents[n]).deck_id for n in order}

        assert [found[0], found[1]] == expected
        assert self.notes(col) == before

    @pytest.mark.parametrize("student", ["Ana & Bia", "A: 1/2", "x::y", "É?"])
    def test_a_name_that_is_no_level_of_a_deck(
        self, col, students, use, forget_settings, student
    ):
        students(student)
        content = [[*row[:4], student] for row in rows("question")]
        deck_id = use("S1", None, content).deck_id
        col.decks.rename(deck_id, "Mine")
        forget_settings()

        assert use("S1", None, content).deck_id == deck_id

    @pytest.mark.parametrize("change", ["renamed", "own card"])
    @pytest.mark.parametrize("corrected", [0, 2, 4])
    def test_a_deck_the_user_changed(
        self, col, use, forget_settings, add_basic, change, corrected
    ):
        # Regression: another deck was made. The notes went on where they were, until most
        # of their questions were corrected.
        content = rows("question")
        deck_id = use("S1", None, content).deck_id
        if change == "renamed":
            col.decks.rename(deck_id, "Medicine::My biology")
        else:
            add_basic("Sheets2Anki::Biology::Ana")
        before = self.notes(col)
        forget_settings()

        deck = use("S1", None, content)
        assert (deck.deck_id, self.notes(col)) == (deck_id, before)

        content[:corrected] = rows("corrected", corrected)
        stats = deck.sync(*content, confirm_replacement=lambda *_: True)
        assert stats.updated == corrected
        assert self.notes(col).keys() == before.keys()

    @pytest.mark.parametrize(
        ("name", "is_its_own"),
        [
            ("Sheets2Anki::Biology_2", True),
            ("Sheets2Anki::biology+", True),
            ("Sheets2Anki::Biology #conflict1", True),
            ("Sheets2Anki::Biology 2", False),
            ("Biology", False),
        ],
    )
    def test_a_deck_with_cards_of_the_user(
        self, col, use, forget_settings, add_basic, name, is_its_own
    ):
        """If the add-on did not name it, the notes go on there, but it stays the user's."""
        content = rows("question")
        deck_id = use("S1", None, content).deck_id
        col.decks.rename(deck_id, name)
        add_basic(f"{name}::Mine")
        before = self.notes(col)
        forget_settings()

        deck = use("S1", None, content)

        assert deck_name(col, deck) == (name if is_its_own else "Sheets2Anki::Biology")
        assert self.notes(col) == before

    @pytest.mark.parametrize(
        ("names", "expected"),
        [
            (("Sheets2Anki::Biology", "Mine"), 0),
            (("Mine", "Sheets2Anki::Biology"), 1),
            (("Mine", "Other"), 1),
            (("Other", "Mine"), 1),
        ],
    )
    def test_the_user_made_two_decks_of_it(
        self, col, use, forget_settings, names, expected
    ):
        """
        The first one has 2, the other one 3 of the notes. The one with the name the add-on
        gave it counts, then the one with most of them.
        """
        content = rows("question")
        first = use("S1", None, content)
        notes, sub = first.notes(), "::Ana::A::B::C::D"
        col.decks.rename(first.deck_id, "Old")
        for number in range(5):
            ids = [card.id for card in notes[f"Ana_{number}"].cards()]
            col.set_deck(ids, col.decks.id(names[number > 1] + sub))
        col.decks.remove([first.deck_id])
        forget_settings()

        assert deck_name(col, use("S1", None, content)) == names[expected]

    def test_decks_that_only_look_like_it(self, col, use, forget_settings):
        """The user moved the notes: the levels are not those of the add-on."""
        content = rows("question", 1)
        [note] = use("S1", None, content).notes().values()
        col.set_deck([c.id for c in note.cards()], col.decks.id("Mine::1::2::3::4::5"))
        col.decks.remove([col.decks.id("Sheets2Anki::Biology")])
        before = self.notes(col)
        forget_settings()

        deck = use("S1", None, content)

        assert deck_name(col, deck) == "Sheets2Anki::Biology"
        assert self.notes(col) == before

    @pytest.mark.parametrize(
        "count, is_subdeck, is_adopted",
        [(4, True, True), (5, True, False), (5, False, True)],
    )
    @pytest.mark.parametrize("name", ["Sheets2Anki::Biology", "Mine"])
    def test_a_deck_with_notes_of_another_one(
        self, col, students, use, name, count, is_subdeck, is_adopted
    ):
        """
        The user moved a subdeck of that one there. If the deck has as many notes of both,
        neither gets it, and the notes stay where they are.
        """
        contents = {"S1": rows("first"), "S2": rows("second")}
        before = {key: use(key, None, rows) for key, rows in contents.items()}
        cards = [note.card_ids()[0] for note in before["S2"].notes().values()]
        own_id = before["S1"].deck_id
        col.decks.rename(own_id, name)
        moved_to = get_subdeck_name(name, {}, "Ana") if is_subdeck else name
        col.set_deck(cards[:count], col.decks.id(moved_to))
        notes = self.notes(col)
        cm.save_meta(cm.complete_meta({}))
        students("Ana")

        after = {key: use(key, None, rows).deck_id for key, rows in contents.items()}

        assert (after["S1"] == own_id) == is_adopted
        assert after["S2"] != own_id
        assert self.notes(col) == notes

    def test_a_copy_does_not_get_a_deck_without_subdecks(self, col, students, use):
        """The user put all cards of the original into the deck itself."""
        content = rows("question")
        deck_id = use("S1", None, content).deck_id
        col.set_deck(col.find_cards(""), deck_id)
        before = self.notes(col)
        cm.save_meta(cm.complete_meta({}))
        students("Ana")

        assert use("S2", None, content).deck_id != deck_id

        assert len(self.notes(col)) == 2 * len(content)
        assert self.notes(col).items() >= before.items()

    @pytest.mark.parametrize("are_renamed", [False, True])
    @pytest.mark.parametrize("is_deleted", [False, True])
    def test_what_the_marks_tell_about_other_tabs(
        self, col, use, forget_settings, remote_deck, are_renamed, is_deleted
    ):
        content = rows("question")
        deck = use("S1", "7", content)
        deck_id = deck.deck_id
        [note_type_id] = map(int, deck.info["note_types"])
        if are_renamed:
            note_type = {**col.models.get(note_type_id), "name": "My favorite"}
            col.models.update_dict(note_type)
        if is_deleted:
            cards = col.find_cards("")
            col.set_deck(cards, col.decks.id("Mine"))
            col.decks.remove([deck_id])
        forget_settings()
        is_marked = bool(Marks(col).of("S1#7"))

        found = decks.tabs_in_doubt(
            col, deck.url.replace("gid=7", "gid=8"), remote_deck(*content)
        )

        assert found == ({"S1#7": "7"} if is_marked else {})
        for info in cm.get_disconnected_decks().values():
            title = "Spreadsheet S1" if are_renamed else "Biology"
            assert info["remote_deck_name"] == title
            assert info["local_deck_id"] == (None if is_deleted else deck_id)
            assert {*info["note_types"]} == {str(note_type_id)}


def deck_id_of(info):
    return info["local_deck_id"]


class TestLocalDeck:
    def test_a_renamed_deck_is_the_same_deck(self, col, connect):
        deck = connect()
        deck_id = deck.deck_id
        col.decks.rename(deck_id, "Elsewhere::Bio")

        assert ensure_local_deck(col, deck.key) == (deck_id, "Elsewhere::Bio", False)
        assert deck.info["local_deck_name"] == "Elsewhere::Bio"

    def test_a_deleted_deck_is_created_again(self, col, connect):
        deck = connect()
        old_id = deck.deck_id
        col.decks.remove([old_id])

        new_id, name, was_created = ensure_local_deck(col, deck.key)

        assert (name, was_created) == ("Sheets2Anki::Biology", True)
        assert new_id == deck.deck_id != old_id

    def test_the_default_deck_is_replaced(self, col, connect):
        """Older versions could store it for a deck that had been deleted."""
        deck = connect()
        col.decks.remove([deck.deck_id])
        cm.update_deck_info(deck.key, local_deck_id=1, local_deck_name="Default")

        assert ensure_local_deck(col, deck.key)[2] is True
        assert deck.deck_id != 1

    @pytest.mark.parametrize("row, name", [(ROW, "Biology"), (OTHER_ROW, "Biology_2")])
    def test_a_deck_with_the_same_notes_is_not_doubled(
        self, col, connect, remote_deck, row, name
    ):
        """The local deck was deleted, and another one has its name now."""
        first, second = connect("S1", "Physics"), connect("S2", "Biology")
        second.sync(ROW)
        in_anki = second.deck_id
        second.forget()
        col.decks.remove([first.deck_id])
        cm.update_deck_info(first.key, remote_deck_name="Biology")

        deck_id, *found = ensure_local_deck(col, first.key, remote_deck(row))

        assert found == [f"Sheets2Anki::{name}", row != ROW]
        assert (deck_id == in_anki) == (row == ROW)

    @pytest.mark.parametrize("row", [ROW, OTHER_ROW])
    def test_a_deck_that_was_imported_again(self, col, connect, remote_deck, row):
        """
        It has another id then. The user may have renamed its note types, and corrected all
        questions: the marks tell.
        """
        deck = connect(gid="7")
        deck.sync(ROW)
        [note] = deck.notes().values()
        note_type = note.note_type()
        note_type["name"] = "Mine"
        col.models.update_dict(note_type)
        old_id = deck.deck_id
        col.decks.rename(old_id, "Exported")
        subdeck = get_subdeck_name("Sheets2Anki::Biology", {}, "Ana")
        col.set_deck([card.id for card in note.cards()], col.decks.id(subdeck))
        new_id = col.decks.id("Sheets2Anki::Biology")
        col.decks.remove([old_id])

        found = ensure_local_deck(col, deck.key, remote_deck(row))

        assert found == (new_id, "Sheets2Anki::Biology", False)

    @pytest.mark.parametrize("gid", [None, "7"])
    @pytest.mark.parametrize("told_by", ["marks", "questions"])
    def test_a_deck_that_another_computer_brought_back(
        self, col, connect, remote_deck, gid, told_by
    ):
        """
        It was deleted here, or a restore on the other computer gave it another id. It has
        the name that the user gave it.
        """
        deck = connect(gid=gid)
        deck.sync(ROW)
        col.decks.rename(deck.deck_id, "Medicine::Bio")
        deck_id = deck.deck_id
        content = remote_deck(ROW)
        if told_by == "marks":
            content = None
        else:
            without_marks(col)
        cm.update_deck_info(deck.key, local_deck_id=12345)

        # Regression: only decks with the title of the spreadsheet were looked at. So it got
        # a new one, and all notes were created again.
        found = ensure_local_deck(col, deck.key, content)

        assert found == (deck_id, "Medicine::Bio", False)

    @pytest.fixture
    def came_later(self, col, connect):
        """
        Synchronizes a spreadsheet on another computer. Here, it was connected before the
        collection came from there, so its deck here does not exist any more.
        """

        def prepare(gid_there, gid, title="Biology 2027", older=()):
            there = connect("S1", gid=gid_there)
            if older:
                there.sync(*older)
            there.sync(ROW, confirm_replacement=lambda *_: True)
            deck_id = there.deck_id
            cm.forget_deck(cm.disconnect_deck(there.url))
            url = there.url.partition("#")[0] + (f"#gid={gid}" if gid else "")
            name = f"Sheets2Anki::{title}"
            info = cm.create_deck_info(url, 12345, name, title, sheet_gid=gid)
            cm.add_remote_deck(url, info)
            return deck_id

        return prepare

    @pytest.mark.parametrize("gids", [(None, None), (None, "0"), ("0", None)])
    def test_most_notes_in_it_are_of_rows_that_were_gone(
        self, col, came_later, remote_deck, gids
    ):
        """The user has kept them, so they do not tell whose the deck is."""
        deck_id = came_later(*gids, older=rows("old", first=50))
        assert len(col.find_notes(f"tag:{cols.KEPT_TAG}")) == 5

        # Regression: if only one of the links named the tab, all notes were made again.
        found_id, *_ = ensure_local_deck(col, "S1", remote_deck(ROW))

        assert found_id == deck_id

    @pytest.mark.parametrize("gids", [(None, None), (None, "0"), ("0", None)])
    @pytest.mark.parametrize("title", ["Biology", "Biology 2027"])
    def test_the_collection_came_later(
        self, col, came_later, remote_deck, students, gids, title
    ):
        # Regression: if the title had changed, and only one of the links named the tab, it
        # got a second deck, and all notes were made again.
        deck_id = came_later(*gids, title)

        found = ensure_local_deck(col, "S1", remote_deck(ROW))

        assert found == (deck_id, "Sheets2Anki::Biology", False)

    @pytest.mark.parametrize(
        ("gids", "row", "is_known"),
        [
            ((None, "0"), OTHER_ROW, False),
            (("7", "8"), ROW, False),
            ((None, "0"), ROW, True),
        ],
    )
    def test_another_tab_came_later(
        self, col, came_later, remote_deck, gids, row, is_known
    ):
        """If the settings know the other one, the notes are its own."""
        deck_id = came_later(*gids)
        if is_known:
            [note_type_id] = Marks(col).of(f"S1#{gids[0] or ''}")
            meta = cm.get_meta()
            other = cm.create_deck_info("", None, "Gone", "Biology", sheet_gid=gids[0])
            meta["disconnected_decks"]["S2#"] = other | {
                "note_types": {str(note_type_id): "x"}
            }
            cm.save_meta(meta)

        found_id, name, was_created = ensure_local_deck(col, "S1", remote_deck(row))

        assert (name, was_created) == ("Sheets2Anki::Biology 2027", True)
        assert found_id != deck_id

    def test_a_copy_with_the_other_kind_of_link(
        self, col, came_later, connect, remote_deck
    ):
        """A mark that names the tab tells more than one that does not."""
        deck_id = came_later("7", "7", "Biology")
        col.decks.rename(deck_id, "Medicine::Bio")
        other = connect("S2")
        other.sync(ROW)
        [note_type_id] = map(int, other.info["note_types"])
        put_mark(col, note_type_id, "S1#", "Ana", "Basic")
        cm.forget_deck(cm.disconnect_deck(other.url))

        found = ensure_local_deck(col, "S1", remote_deck(ROW))

        assert found == (deck_id, "Medicine::Bio", False)

    @pytest.mark.parametrize("name", ["Sheets2Anki::Biology", "Medicine::Bio"])
    def test_the_tab_that_is_followed(self, col, connect, remote_deck, name):
        """
        The link here names no tab, but the one on another computer does. All questions were
        corrected there.
        """
        deck = connect("S1")
        deck.sync(ROW)
        [note_type_id] = map(int, deck.info["note_types"])
        put_mark(col, note_type_id, "S1#7", "Ana", "Basic")
        col.decks.rename(deck.deck_id, name)
        deck_id = deck.deck_id
        cm.update_deck_info(deck.key, followed_gid="7", local_deck_id=12345)

        found = ensure_local_deck(col, deck.key, remote_deck(OTHER_ROW))

        assert found == (deck_id, name, False)

    def test_the_name_a_deck_has_now(self, col, connect):
        deck = connect()
        col.decks.rename(deck.deck_id, "Renamed")
        assert decks.current_name(col, deck.info) == "Renamed"

        col.decks.remove([deck.deck_id])
        assert decks.current_name(col, deck.info) == "Sheets2Anki::Biology"


class TestTheSameTabWithAnotherLink:
    """
    A backup was restored in which the link of a spreadsheet does not name the tab. The user
    had added it again since, with a link that does.
    """

    @pytest.fixture
    def restore(self, connect):
        def disconnect_and_restore(before, now, title="Biology 2", older=()):
            deck = connect("S1", gid=before)
            if older:
                deck.sync(*older)
            deck.sync(ROW)
            deck_id = deck.deck_id
            cm.disconnect_deck(deck.url)
            url = deck.url.partition("#")[0] + (f"#gid={now}" if now else "")
            name = f"Sheets2Anki::{title}"
            info = cm.create_deck_info(url, None, name, title, sheet_gid=now)
            info["note_types"] = {"5": "of the present one"}
            cm.add_remote_deck(url, info)
            return deck, deck_id

        return disconnect_and_restore

    @pytest.mark.parametrize("before, now", [(None, "0"), ("0", None)])
    @pytest.mark.parametrize("title", ["Biology", "Biology 2"])
    def test_it_goes_on(self, col, restore, remote_deck, study, before, now, title):
        # Regression: it started from zero, next to the notes it had.
        deck, deck_id = restore(before, now, title)
        [note_id] = col.find_notes("")
        study(col.get_note(note_id))

        found = ensure_local_deck(col, deck.key, remote_deck(ROW))

        assert found == (deck_id, f"Sheets2Anki::{title}", False)
        assert cm.get_disconnected_decks() == {}
        assert deck.info["sheet_gid"] == now
        assert deck.info["remote_deck_name"] == title
        name = f"Sheets2Anki - {title} - Ana - Basic"
        assert {name, "of the present one"} == {*deck.info["note_types"].values()}
        assert deck.sync(ROW).unchanged == 1
        assert col.get_note(note_id).cards()[0].ivl == 30

    def test_most_of_its_notes_are_older(self, col, restore, remote_deck):
        """The user refused to delete them when their rows were gone."""
        # Regression: they hid that the others are from this tab.
        older = [(str(n), f"old {n}", "a", "true", "Ana") for n in range(2, 7)]
        deck, deck_id = restore("0", None, older=older)
        assert len(col.find_notes(f"tag:{cols.KEPT_TAG}")) == 5

        found_id, *_ = ensure_local_deck(col, deck.key, remote_deck(ROW))

        assert found_id == deck_id

    def test_the_first_deletion_needs_consent(self, col, restore, remote_deck):
        """It may be another tab after all, with some of the same rows."""
        deck, _ = restore(None, "0")

        ensure_local_deck(col, deck.key, remote_deck(ROW, OTHER_ROW))

        assert deck.info["deletion_declined"] is True

    def test_it_has_a_deck_already(self, col, restore, remote_deck):
        deck, _ = restore(None, "0")
        deck_id = col.decks.id("Mine")
        cm.update_deck_info(deck.key, local_deck_id=deck_id)
        remembered = cm.get_disconnected_decks()

        found = ensure_local_deck(col, deck.key, remote_deck(ROW))

        assert found == (deck_id, "Mine", False)
        assert cm.get_disconnected_decks() == remembered

    @pytest.mark.parametrize(
        "before, now, row", [(None, "0", OTHER_ROW), ("7", "8", ROW)]
    )
    def test_it_is_another_tab(self, col, restore, remote_deck, before, now, row):
        deck, deck_id = restore(before, now)
        remembered = cm.get_disconnected_decks()

        found_id, _, was_created = ensure_local_deck(col, deck.key, remote_deck(row))

        assert found_id != deck_id
        assert was_created
        assert cm.get_disconnected_decks() == remembered

    def test_nothing_is_left_of_it(self, col, restore, remote_deck):
        deck, deck_id = restore(None, "0")
        col.decks.remove([deck_id])
        remembered = cm.get_disconnected_decks()

        assert ensure_local_deck(col, deck.key, remote_deck(ROW))[2]
        assert cm.get_disconnected_decks() == remembered


class TestLinksOfARestoredBackup:
    @pytest.fixture
    def two(self, connect):
        """A spreadsheet that was disconnected, and one that is connected."""
        first = connect("S1")
        first.sync(ROW)
        first_id = first.deck_id
        cm.disconnect_deck(first.url)
        return first_id, connect("S2", "Physics")

    @staticmethod
    def change_all(**fields):
        meta = cm.get_meta()
        for info in cm.known_decks(meta).values():
            info.update(fields)
        cm.save_meta(meta)

    @staticmethod
    def candidates():
        known = cm.get_known_decks().items()
        return {key: cm.local_deck_candidates(info) for key, info in known}

    def test_two_with_the_same_name(self, col, connect):
        """The deck is for the one that is connected."""
        first = connect("S1")
        deck_id = first.deck_id
        cm.disconnect_deck(first.url)
        connect("S2", "Physics")
        self.change_all(local_deck_id=77, local_deck_name="Sheets2Anki::Biology")

        decks.relink_local_decks(col)

        assert self.candidates() == {"S1#": [77], "S2": [deck_id, 77]}

    @pytest.mark.parametrize("has_marks", [True, False])
    def test_two_with_the_same_deck(self, col, two, has_marks):
        """The note types may tell whose it is. If not, the connected one gets it."""
        # Regression: both kept it. Each of them overwrote the notes of the other.
        first_id, second = two
        second_id = second.deck_id
        if not has_marks:
            without_marks(col)
        self.change_all(local_deck_id=first_id)

        decks.relink_local_decks(col)

        expected = {"S1#": [], "S2": [first_id]}
        if has_marks:
            expected = {"S1#": [first_id], "S2": [second_id]}
        assert self.candidates() == expected

    def test_what_is_certain(self, col, two):
        """The other one does not get the deck, although its settings say so."""
        first_id, second = two
        second_id = second.deck_id
        self.change_all(local_deck_id=second_id)

        decks.relink_local_decks(col, {"S1#": second_id})

        assert self.candidates() == {"S1#": [second_id], "S2": []}
        info = cm.get_disconnected_decks()["S1#"]
        assert info["local_deck_name"] == "Sheets2Anki::Physics"

    @pytest.mark.parametrize("may_be_mixed", [False, True])
    @pytest.mark.parametrize("has_marks", [False, True])
    def test_a_deck_with_cards_of_the_user(
        self, col, two, add_basic, has_marks, may_be_mixed
    ):
        first_id, _ = two
        if not has_marks:
            without_marks(col)
        add_basic("Sheets2Anki::Biology")
        self.change_all(local_deck_id=77)

        decks.relink_local_decks(col, may_be_mixed=may_be_mixed)

        is_found = first_id in self.candidates()["S1#"]
        assert is_found is (has_marks or may_be_mixed)

    @pytest.mark.parametrize(
        ("has_notes", "sheet_id", "count", "is_found"),
        [
            (True, "S1", 2, False),
            (True, "S1", 1, True),
            (True, "S2", 2, True),
            (False, "S1", 0, True),
        ],
    )
    def test_a_deck_that_was_set_aside(
        self, col, connect, has_notes, sheet_id, count, is_found
    ):
        """
        Its name is no proof that another tab of the spreadsheet has it.

        Args:
            count: How many of its notes are foreign for a tab of the other spreadsheet.
        """
        first = connect("S1")
        first.sync(ROW, ("2", "Q2?", "A2!", "true", "Ana"))
        first_id, notes = first.deck_id, [note.id for note in first.notes().values()]
        cm.disconnect_deck(first.url)
        connect("S2", "Physics")
        self.change_all(local_deck_id=77)
        meta = cm.get_meta()
        for key, info in cm.known_decks(meta).items():
            if cm.spreadsheet_of(key) == sheet_id:
                cm.add_foreign_notes(info, notes[:count])
        cm.save_meta(meta)
        if not has_notes:
            col.remove_notes(notes)

        decks.relink_local_decks(col)

        assert (first_id in self.candidates()["S1#"]) is is_found

    def test_a_deck_with_nothing_else_is_not_mixed(self, col, two, add_basic):
        first_id, _ = two
        col.decks.remove([first_id])
        add_basic("Sheets2Anki::Biology")

        decks.relink_local_decks(col, may_be_mixed=True)

        assert self.candidates()["S1#"] == [first_id]


class TestProfiles:
    """All profiles of Anki share the settings, but not the decks."""

    @pytest.fixture
    def moved(self, col, connect):
        """A deck the user moved, after another profile was synchronized."""
        deck = connect()
        col.decks.rename(deck.deck_id, "My biology")
        deck_id = deck.deck_id
        cm.link_local_deck(deck.key, 77, "Sheets2Anki::Biology")
        return deck, deck_id

    def test_each_of_them_has_its_own_deck(self, col, moved):
        # Regression: only the deck of the last synchronization was known. In the other
        # profile, the next one created a second deck.
        deck, deck_id = moved
        assert (deck.info["local_deck_id"], deck.info["other_deck_ids"]) == (
            77,
            [deck_id],
        )

        assert decks.current_name(col, deck.info) == "My biology"
        assert decks.own_area(col, deck.key) == [deck_id]
        assert ensure_local_deck(col, deck.key) == (deck_id, "My biology", False)
        assert (deck.info["local_deck_id"], deck.info["other_deck_ids"]) == (
            deck_id,
            [77],
        )

    def test_the_last_one_that_exists_counts(self, col, connect):
        deck = connect()
        ids = [col.decks.id(name) for name in ("Old", "New", "Gone")]
        col.decks.remove([ids.pop()])
        cm.update_deck_info(deck.key, local_deck_id=77, other_deck_ids=[*ids, 88, 1])

        assert decks.current_name(col, deck.info) == "New"

    def test_connecting_again(self, col, connect, moved):
        deck, deck_id = moved
        cm.disconnect_deck(deck.url)

        again = connect()

        assert (again.deck_id, again.info["other_deck_ids"]) == (deck_id, [77])

    def test_another_tab_there(self, col, connect, remote_deck):
        """What the settings know about it says nothing about a tab in this profile."""
        deck = connect("S1", gid="7")
        cm.disconnect_deck(deck.url)
        remembered = cm.get_disconnected_decks()
        col.decks.remove([remembered["S1#7"]["local_deck_id"]])

        other = connect("S1", gid="8", content=remote_deck(ROW))

        assert cm.get_disconnected_decks() == remembered
        assert other.info["other_deck_ids"] == []

    def test_another_spreadsheet_does_not_get_the_deck(self, col, connect, moved):
        deck, deck_id = moved
        col.decks.rename(deck_id, "Sheets2Anki::Physics")

        assert deck_name(col, connect("S2", "Physics")) == "Sheets2Anki::Physics_2"

    def test_a_renamed_spreadsheet(self, col, connect, moved):
        deck, deck_id = moved
        col.decks.rename(deck_id, "Sheets2Anki::Biology")

        decks.apply_remote_title(col, deck.url, "Bio 2")

        assert col.decks.name(deck_id) == "Sheets2Anki::Bio 2"


class TestArea:
    def test_decks_of_other_spreadsheets_are_left_out(self, col, connect):
        outer = connect("S1", "Outer")
        inner = connect("S2", "Inner")
        col.decks.rename(inner.deck_id, "Sheets2Anki::Outer::Sub::Inner")
        sub = col.decks.id("Sheets2Anki::Outer::Sub")
        deep = col.decks.id("Sheets2Anki::Outer::Sub::Inner::Deep")

        assert decks.own_area(col, "S1") == [outer.deck_id, sub]
        assert decks.own_area(col, "S2") == [inner.deck_id, deep]
        assert decks.deck_owners(col) == {
            outer.deck_id: "S1#",
            sub: "S1#",
            inner.deck_id: "S2#",
            deep: "S2#",
        }

    def test_the_owners_of_all_decks(self, col, connect):
        """Every deck a tab ever had is its own, unless it is the one of another tab now."""
        first = connect("S1", "Biology", gid="7")
        first_id = first.deck_id
        cm.disconnect_deck(first.url)
        names = ("Old", "Old::Sub", "Old::Sub::Deep", "Default::Sub", "Mine::Old", "X")
        ids = {name: col.decks.id(name) for name in names}
        # Another device may write the name of the parent in another way.
        name = "OLD\x1fsub\x1fDeep"
        col.db.execute("update decks set name = ? where id = ?", name, ids[names[2]])
        second = connect("S2", "Physics", gid="8")
        third = connect("S3", "Chemistry")
        col.decks.reparent([1], second.deck_id)
        meta = cm.get_meta()
        meta["disconnected_decks"]["S1#7"].update(
            local_deck_id=99, other_deck_ids=[third.deck_id, ids["Old"], first_id]
        )
        meta["decks"]["S2"]["other_deck_ids"] = [first_id]
        cm.save_meta(meta)

        assert decks.deck_owners(col) == {
            first_id: "S1#7",
            ids["Old"]: "S1#7",
            ids["Old::Sub"]: "S1#7",
            ids["Old::Sub::Deep"]: "S1#7",
            second.deck_id: "S2#8",
            third.deck_id: "S3#",
        }
        assert decks.deck_owners(col, in_use=True) == {
            first_id: "S1#7",
            second.deck_id: "S2#8",
            third.deck_id: "S3#",
        }

    def test_decks_of_disconnected_spreadsheets_are_left_out(self, col, connect):
        # Regression: they were deleted together with the deck above them, although the
        # user had been told that they stay.
        outer, inner = connect("S1", "Outer"), connect("S2", "Inner")
        col.decks.rename(inner.deck_id, "Sheets2Anki::Outer::Inner")
        cm.disconnect_deck(inner.url)

        assert decks.own_area(col, "S1") == [outer.deck_id]

    def test_the_default_deck_is_left_out(self, col, connect):
        # Regression: a sync removed "empty" decks below the local deck. Below this one,
        # it deleted the user's cards.
        deck = connect()
        col.decks.reparent([1], deck.deck_id)
        col.decks.id("Sheets2Anki::Biology::Default::Mine")

        assert decks.own_area(col, deck.key) == [deck.deck_id]

    def test_a_deck_below_the_default_deck(self, col, connect):
        deck = connect()
        col.decks.reparent([deck.deck_id], 1)
        sub = col.decks.id("Default::Biology::Sub")

        assert decks.own_area(col, deck.key) == [deck.deck_id, sub]


class TestRenamedSpreadsheet:
    def rename(self, col, deck, title):
        return decks.apply_remote_title(col, deck.url, title)

    def test_everything_follows(self, col, connect, study):
        cm.set_deck_options_mode("individual")
        deck = connect()
        deck.sync(ROW, ("2", "{{c1::x}}", "", "true", "Ana"))
        study(deck.notes()["Ana_1"])
        apply_automatic_deck_options_system()
        group = options_of(col, deck)
        group["new"]["perDay"] = 7
        col.decks.update_config(group)

        assert self.rename(col, deck, "Bio 2") == ("Biology", "Bio 2")

        assert deck.info["remote_deck_name"] == "Bio 2"
        assert deck.info["local_deck_name"] == "Sheets2Anki::Bio 2"
        assert deck.info["local_deck_configurations_package_name"] == (
            "Sheets2Anki - Bio 2"
        )
        assert deck_name(col, deck) == "Sheets2Anki::Bio 2"
        for note_type_id, name in deck.info["note_types"].items():
            assert col.models.get(int(note_type_id))["name"] == name
            assert name.startswith("Sheets2Anki - Bio 2 - Ana - ")
        groups = {g["name"]: g["new"]["perDay"] for g in col.decks.all_config()}
        assert groups["Sheets2Anki - Bio 2"] == 7
        assert "Sheets2Anki - Biology" not in groups
        assert deck.sync(ROW, ("2", "{{c1::x}}", "", "true", "Ana")).unchanged == 2

    @pytest.mark.parametrize("title", [None, "", "Biology"])
    def test_nothing_changes(self, col, connect, title):
        """An unreadable title used to rename the deck to a made-up name."""
        deck = connect()
        before = cm.get_meta()

        assert self.rename(col, deck, title) is None
        assert cm.get_meta() == before

    def test_a_conflict_suffix_is_not_a_new_title(self, col, connect):
        connect("S1", "Biology")
        second = connect("S2", "Biology")

        assert self.rename(col, second, "Biology") is None
        assert second.info["remote_deck_name"] == "Biology #conflict1"

    def test_a_conflict_suffix_goes_when_the_title_is_free(self, col, connect):
        # Regression: the suffix stayed for ever.
        first = connect("S1", "Biology")
        second = connect("S2", "Biology")
        second.sync(ROW)
        self.rename(col, first, "Botany")

        assert self.rename(col, second, "Biology") == (
            "Biology #conflict1",
            "Biology",
        )

        assert deck_name(col, second) == "Sheets2Anki::Biology"
        assert second.info["local_deck_name"] == "Sheets2Anki::Biology"
        (name,) = second.info["note_types"].values()
        assert name == "Sheets2Anki - Biology - Ana - Basic"
        assert second.sync(ROW).unchanged == 1
        assert self.rename(col, second, "Biology") is None

    def test_a_conflict_suffix_stays_while_the_old_deck_exists(self, col, connect):
        first = connect("S1", "Biology")
        second = connect("S2", "Biology")
        first.sync(ROW)
        cm.disconnect_deck(first.url)

        assert self.rename(col, second, "Biology") is None

        col.decks.remove([col.decks.id("Sheets2Anki::Biology")])
        assert self.rename(col, second, "Biology") is not None
        assert deck_name(col, second) == "Sheets2Anki::Biology"

    def test_a_name_of_the_user_is_kept(self, col, connect):
        deck = connect()
        col.decks.rename(deck.deck_id, "Mine")

        self.rename(col, deck, "Bio 2")

        assert deck_name(col, deck) == "Mine"
        assert deck.info["remote_deck_name"] == "Bio 2"

    def test_an_occupied_name_is_not_merged(self, col, connect, add_basic):
        deck = connect()
        add_basic("Sheets2Anki::Bio 2")

        self.rename(col, deck, "Bio 2")

        assert deck_name(col, deck) == "Sheets2Anki::Biology"

    def test_only_the_case_changed(self, col, connect):
        deck = connect()

        self.rename(col, deck, "BIOLOGY")

        assert deck_name(col, deck) == "Sheets2Anki::BIOLOGY"

    def test_only_the_deck_part_of_a_name_changes(self, col, connect, students):
        """Every occurrence of the old name used to be replaced."""
        students("Bio Ana")
        deck = connect("S1", "Bio")
        deck.sync(("1", "q", "a", "true", "Bio Ana"))

        self.rename(col, deck, "Chem")

        (name,) = deck.info["note_types"].values()
        assert name == "Sheets2Anki - Chem - Bio Ana - Basic"
        assert deck.notes()["Bio Ana_1"].note_type()["name"] == name

    def test_a_preset_of_the_user_keeps_its_name(self, col, connect):
        cm.set_deck_options_mode("individual")
        deck = connect()
        col.decks.add_config("Sheets2Anki - Bio 2")
        col.decks.add_config("Sheets2Anki - Biology")

        self.rename(col, deck, "Bio 2")

        names = {group["name"] for group in col.decks.all_config()}
        assert {"Sheets2Anki - Bio 2", "Sheets2Anki - Biology"} <= names

    @pytest.fixture
    def two_decks_with_one_group(self, col, connect):
        """Version 3.0.3 neither made titles unique nor stored the options groups."""
        cm.set_deck_options_mode("individual")
        first, second = connect("S1", "Biology"), connect("S2", "Physics")
        cm.update_deck_info(second.key, remote_deck_name="Biology")
        group = col.decks.add_config("Sheets2Anki - Biology")
        group["new"]["perDay"] = 77
        col.decks.update_config(group)
        for deck in (first, second):
            col.decks.set_config_id_for_deck_dict(
                col.decks.get(deck.deck_id), group["id"]
            )
        return first, second, group

    @pytest.mark.parametrize("disconnected", [False, True])
    def test_an_options_group_two_decks_use(
        self, col, two_decks_with_one_group, disconnected
    ):
        # Regression: the first deck lost its options, and the second one kept the name.
        first, second, group = two_decks_with_one_group
        if disconnected:
            first_id = first.deck_id
            cm.disconnect_deck(first.url)

        self.rename(col, second, "Chemistry")
        apply_automatic_deck_options_system()

        own = options_of(col, second)
        assert (own["name"], own["new"]["perDay"]) == ("Sheets2Anki - Chemistry", 77)
        deck_id = first_id if disconnected else first.deck_id
        kept = col.decks.config_dict_for_deck_id(deck_id)
        assert (kept["name"], kept["id"]) == ("Sheets2Anki - Biology", group["id"])

    def test_a_group_the_user_renamed_is_still_the_decks(self, col, connect):
        # Regression: the deck got a new group, and lost the options of the user.
        cm.set_deck_options_mode("individual")
        deck = connect()
        apply_automatic_deck_options_system()
        group = options_of(col, deck)
        group["name"] = "My settings"
        col.decks.update_config(group)

        self.rename(col, deck, "Bio 2")
        apply_automatic_deck_options_system()

        now = options_of(col, deck)
        assert (now["name"], now["id"]) == ("My settings", group["id"])
        assert cm.get_options_groups()[deck.key] == [group["id"]]

    def test_two_decks_with_one_title_get_a_group_each(
        self, col, two_decks_with_one_group
    ):
        first, second, group = two_decks_with_one_group

        for _ in range(2):
            apply_automatic_deck_options_system()

            assert options_of(col, first)["id"] == group["id"]
            own = options_of(col, second)
            assert (own["name"], own["new"]["perDay"]) == (
                "Sheets2Anki - Biology_2",
                77,
            )

    def test_a_group_with_a_number(self, col, two_decks_with_one_group):
        _, second, _ = two_decks_with_one_group
        apply_automatic_deck_options_system()
        assert options_of(col, second)["name"] == "Sheets2Anki - Biology_2"

        self.rename(col, second, "Chemistry")

        assert options_of(col, second)["name"] == "Sheets2Anki - Chemistry"

    def test_the_name_of_another_group(self, col, connect):
        """After an update from a version that did not store the ids."""
        cm.set_deck_options_mode("individual")
        deck = connect()
        apply_automatic_deck_options_system()
        group = options_of(col, deck)
        cm.save_options_groups({})
        col.decks.add_config("Sheets2Anki - Bio 2")

        self.rename(col, deck, "Bio 2")
        apply_automatic_deck_options_system()

        own = options_of(col, deck)
        assert (own["name"], own["id"]) == ("Sheets2Anki - Bio 2_2", group["id"])

    def test_a_deck_with_options_of_the_user(self, col, connect):
        cm.set_deck_options_mode("individual")
        deck = connect()
        mine = col.decks.add_config("Mine")
        col.decks.set_config_id_for_deck_dict(col.decks.get(deck.deck_id), mine["id"])

        self.rename(col, deck, "Bio 2")
        assert options_of(col, deck)["name"] == "Mine"
        assert cm.get_options_groups() == {}

        # What the mode says counts, as before.
        apply_automatic_deck_options_system()
        assert options_of(col, deck)["name"] == "Sheets2Anki - Bio 2"

    @pytest.mark.parametrize("connected", [False, True])
    def test_the_title_of_another_spreadsheet(self, col, connect, connected):
        # Regression: the deck got the options of the other spreadsheet, and the limits the
        # user had chosen for it were lost.
        cm.set_deck_options_mode("individual")
        other, deck = connect("S1", "Chemistry"), connect("S2", "Biology")
        apply_automatic_deck_options_system()
        group = options_of(col, deck)
        group["new"]["perDay"] = 77
        col.decks.update_config(group)
        if not connected:
            cm.disconnect_deck(other.url)

        self.rename(col, deck, "Chemistry")
        apply_automatic_deck_options_system()

        own = options_of(col, deck)
        assert (own["id"], own["new"]["perDay"]) == (group["id"], 77)
        title = "Chemistry #conflict1" if connected else "Chemistry_2"
        assert own["name"] == f"Sheets2Anki - {title}"

    def test_manual_mode(self, col, connect):
        """Then the options groups belong to the user, whatever they are called."""
        cm.set_deck_options_mode("manual")
        deck = connect()
        group = col.decks.add_config("Sheets2Anki - Biology")
        col.decks.set_config_id_for_deck_dict(col.decks.get(deck.deck_id), group["id"])

        self.rename(col, deck, "Bio 2")

        assert options_of(col, deck)["name"] == "Sheets2Anki - Biology"
        assert cm.get_options_groups() == {}

    def test_the_local_deck_is_gone(self, col, connect):
        deck = connect()
        col.decks.remove([deck.deck_id])

        assert self.rename(col, deck, "Bio 2") == ("Biology", "Bio 2")
        assert ensure_local_deck(col, deck.key)[1] == "Sheets2Anki::Bio 2"


class TestDeckOfAnotherOne:
    """
    A deck was empty, so another spreadsheet got it on another computer. The settings of this
    one do not know that, but the marks of the note types tell.
    """

    IN_PLACE = get_subdeck_name("Sheets2Anki::Biology", {}, "Ana")

    @pytest.fixture
    def biology(self, connect):
        """The spreadsheet that had the deck, with one note."""
        deck = connect("S1")
        deck.sync(ROW)
        return deck

    def move_others(self, col, connect, deck_name):
        """Moves the notes of the other one into the deck."""
        physics = connect("S2", "Physics")
        physics.sync(ROW)
        col.set_deck(physics.notes()["Ana_1"].card_ids(), col.decks.id(deck_name))

    def test_it_only_has_the_others_notes(self, col, connect, biology):
        col.remove_notes(col.find_notes(""))
        self.move_others(col, connect, self.IN_PLACE)
        before = biology.info

        decks.check_note_types(col)

        # Nothing else changes. The next synchronization makes a deck for it.
        assert biology.info == {**before, "local_deck_id": None}
        assert before["local_deck_id"] and not before["other_deck_ids"]

    def test_only_the_others_notes_are_certain(
        self, col, connect, biology, students, remote_deck
    ):
        """Then the questions of the rest prove nothing: one may be a copy of the other."""
        deck_id = biology.deck_id
        self.move_others(col, connect, self.IN_PLACE)
        unmarked = [*map(int, cm.get_remote_decks()["S2"]["note_types"])]
        remove_later_marks(col, unmarked, {})
        cm.save_meta(cm.complete_meta({}))
        students("Ana")

        assert connect("S2", content=remote_deck(ROW)).deck_id != deck_id
        assert connect("S1", content=remote_deck(ROW)).deck_id == deck_id

    def test_the_user_moved_them_there(self, col, connect, biology):
        """The add-on does not put cards directly into a local deck."""
        col.remove_notes(col.find_notes(""))
        self.move_others(col, connect, "Sheets2Anki::Biology")

        decks.check_note_types(col)

        assert cm.local_deck_candidates(biology.info) == [biology.deck_id]

    @pytest.mark.parametrize("known_by", ["mark", "name", "settings"])
    def test_it_has_notes_of_both(self, col, connect, biology, known_by):
        note_type_id = biology.notes()["Ana_1"].mid
        if known_by != "mark":
            remove_later_marks(col, [note_type_id], {})
        if known_by == "name":
            cm.update_deck_info("S1", note_types={})
        elif known_by == "settings":
            renamed = {**col.models.get(note_type_id), "name": "Mine"}
            col.models.update_dict(renamed)
        self.move_others(col, connect, self.IN_PLACE)

        decks.check_note_types(col)

        assert cm.local_deck_candidates(biology.info) == [biology.deck_id]


class TestNoteTypesOfOthers:
    """
    Version 3.0.3 registered the note types of all cards directly in a local deck, also of
    those the user had moved there. Then it gave them the title of this spreadsheet.
    """

    OWN_NAME = "Sheets2Anki - Biology - Ana - Basic"
    OTHER_NAME = "Sheets2Anki - Physics - Ana - Basic"
    BIOLOGY = "Sheets2Anki::Biology"
    # Where the add-on puts the cards
    IN_PLACE = get_subdeck_name(BIOLOGY, {}, "Ana")

    @pytest.fixture
    def connect_old(self, connect):
        """Connects and synchronizes a spreadsheet, and stores what version 3.0.3 knows."""

        def connect_with(sheet_id, title, *rows):
            deck = connect(sheet_id, title)
            deck.sync(*rows)
            deck.as_in_303()
            return deck

        return connect_with

    @pytest.fixture
    def biology(self, connect_old):
        """The spreadsheet, with five notes."""
        return connect_old("S1", "Biology", *rows("biology", 5))

    @pytest.fixture
    def own(self, biology):
        """Its note type."""
        [note_type_id] = map(int, biology.info["note_types"])
        return note_type_id

    @pytest.fixture
    def other(self, connect_old, biology, own):
        """The note type of another one, with ten notes. It is registered for both."""
        physics = connect_old("S2", "Physics", *rows("physics", 10))
        [note_type_id] = map(int, physics.info["note_types"])
        self.register(biology, note_type_id)
        return note_type_id

    def register(self, deck, note_type_id):
        cm.register_note_types(deck.url, {note_type_id: self.OWN_NAME})

    def move(self, col, note_type_id, deck, count=1):
        """Moves some of the cards that are not in a deck of Biology yet."""
        cards = col.find_cards(f"mid:{note_type_id} -deck:{self.BIOLOGY}")
        col.set_deck(cards[:count], col.decks.id(deck))

    def rename(self, col, note_type_id, name):
        note_type = col.models.get(note_type_id)
        note_type["name"] = name
        col.models.update_dict(note_type)

    def registered(self, col, deck_key="S1"):
        """The note types that stay registered. Nothing else may change."""
        before = cm.get_known_decks()
        decks.check_note_types(col)
        after = cm.get_known_decks()
        note_types = {*map(int, after[deck_key]["note_types"])}
        for info in (*before.values(), *after.values()):
            del info["note_types"]
        assert before == after
        return note_types

    @pytest.mark.parametrize("name", [OWN_NAME, OTHER_NAME])
    @pytest.mark.parametrize("is_forgotten", [False, True])
    def test_a_card_was_moved(self, col, web, own, other, is_forgotten, name):
        self.move(col, other, self.BIOLOGY)
        # It gave the note type in Anki another name, too, if this spreadsheet came last.
        self.rename(col, other, name)
        if is_forgotten:
            cm.forget_deck(cm.disconnect_deck(web.url("S2")))

        assert self.registered(col) == {own}
        if not is_forgotten:
            assert self.registered(col, "S2") == {other}

    def test_disconnected(self, col, biology, own, other):
        """The note type still belongs to the other one only."""
        self.move(col, other, self.BIOLOGY)

        assert self.registered(col, cm.disconnect_deck(biology.url)) == {own}

    @pytest.mark.parametrize(
        "deck, count, stays",
        [(IN_PLACE, 4, False), (IN_PLACE, 5, True), (f"{BIOLOGY}::Ana", 9, False)],
    )
    def test_cards_in_subdecks(self, col, own, other, deck, count, stays):
        """The user may have moved them there. But most have the right note type."""
        self.move(col, other, self.BIOLOGY)
        self.move(col, other, deck, count)

        assert self.registered(col) == ({own, other} if stays else {own})

    @pytest.mark.parametrize("count, stays", [(0, False), (1, True)])
    def test_no_other_notes_of_this_kind(self, col, connect_old, other, count, stays):
        """Then nothing tells whose the notes in the subdecks are."""
        clozes = [(str(n), "a {{c1::b}}", "", "true", "Ana") for n in range(5)]
        zoology = connect_old("S3", "Zoology", *clozes)
        self.register(zoology, other)
        self.move(col, other, "Sheets2Anki::Zoology")
        self.move(col, other, self.IN_PLACE.replace("Biology", "Zoology"), count)

        assert (other in self.registered(col, "S3")) == stays

    @pytest.mark.parametrize("is_registered", [True, False])
    def test_the_cards_went_back(self, col, own, other, is_registered):
        """All of them are in the deck of the other spreadsheet."""
        if not is_registered:
            cm.update_deck_info("S2", note_types={})

        assert self.registered(col) == {own}

    def test_the_cards_are_in_a_deck_of_the_user(self, col, own, other):
        """That says nothing. The synchronization looks at their questions."""
        self.move(col, other, "Mine", 10)

        assert self.registered(col) == {own, other}

    @pytest.mark.parametrize("name", ["Sheets2Anki - mine", OTHER_NAME])
    def test_all_notes_have_another_note_type(self, col, connect, own, name):
        """The user renamed it, or the spreadsheet had the title that another one has now."""
        connect("S2", "Physics")
        self.rename(col, own, name)

        assert self.registered(col) == {own}

    @pytest.mark.parametrize("name, created", [(OTHER_NAME, 0), (OWN_NAME, 1)])
    def test_the_other_one_is_connected_again(
        self, col, web, connect, remote_deck, biology, other, name, created
    ):
        """
        Version 3.0.3 had forgotten it, and nothing was synchronized since. If the note type
        has another title now, nothing tells whose the note is that the user moved.
        """
        self.move(col, other, self.BIOLOGY)
        self.rename(col, other, name)
        deck_id = cm.get_remote_decks()["S2"]["local_deck_id"]
        cm.forget_deck(cm.disconnect_deck(web.url("S2")))
        content = rows("physics", 10)

        again = connect("S2", "Physics", content=remote_deck(*content))

        # Regression: it got another deck with new notes, because all notes with this
        # note type counted as those of the present one.
        assert again.deck_id == deck_id
        stats = again.sync(*content)
        assert (stats.created, stats.deleted) == (created, 0)
        assert biology.sync(*rows("biology", 5)).unchanged == 5

    def test_a_name_that_says_nothing(self, col, own):
        """Version 3.0.3 registered some note types with the name that the user gave them."""
        cm.update_deck_info("S1", note_types={str(own): "Mine"})

        assert self.registered(col) == {own}

    @pytest.mark.parametrize("name", [OWN_NAME, "Sheets2Anki - mine", OTHER_NAME])
    def test_all_cards_were_moved(self, col, biology, own, name):
        """Whose they are is not certain any more, but their questions tell."""
        self.rename(col, own, name)
        cards = col.find_cards(f"mid:{own}")
        col.set_deck(cards, biology.deck_id)

        assert self.registered(col) == set()
        stats = biology.sync(*rows("biology", 5))
        assert (stats.created, stats.deleted) == (0, 0)
        assert col.find_cards(f"deck:{self.BIOLOGY}") == cards

    def test_all_cards_of_a_kind_were_moved(self, col, connect_old):
        content = (*rows("zoology", 3), ("9", "a {{c1::b}}", "", "true", "Ana"))
        zoology = connect_old("S3", "Zoology", *content)
        cloze = zoology.notes()["Ana_9"]
        note_types = {*map(int, zoology.info["note_types"])}
        col.set_deck(cloze.card_ids(), zoology.deck_id)

        assert self.registered(col, "S3") == note_types - {cloze.mid}
        assert zoology.sync(*content).created == 0
        assert zoology.notes()["Ana_9"].id == cloze.id

    @pytest.mark.parametrize("is_examined", [True, False])
    def test_what_this_version_registered(self, col, own, other, is_examined):
        """Then it is right, wherever the user moved the cards."""
        self.move(col, other, self.BIOLOGY)
        if is_examined:
            cm.update_deck_info("S1", unclear_notes={str(other): []})
        else:
            cm.update_deck_info("S1", note_types_checked=True)

        assert self.registered(col) == {own, other}

    def test_this_version_was_used_in_another_profile(self, col, biology, own, other):
        self.move(col, other, self.BIOLOGY)
        there = {"local_deck_id": 77, "note_types_checked": True}
        cm.update_deck_info("S1", other_deck_ids=[biology.deck_id], **there)

        assert self.registered(col) == {own}

    def test_the_notes_are_in_a_former_deck(self, col, biology, own):
        """It has another place now, but nobody moved the cards out of their subdecks."""
        former = col.decks.get(biology.deck_id)
        col.decks.rename(former, "Mine::Old::Biology")
        name = self.BIOLOGY
        in_use = {"local_deck_id": col.decks.id(name), "local_deck_name": name}
        cm.update_deck_info("S1", other_deck_ids=[former["id"]], **in_use)

        assert self.registered(col) == {own}

    def test_the_local_deck_was_deleted(self, col, biology, own, other):
        col.decks.remove([biology.deck_id])

        assert self.registered(col) == {own}
