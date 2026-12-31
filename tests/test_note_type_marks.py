"""Marks in the note types of the add-on that tell for which spreadsheet each was made."""

import copy
import json

import pytest
from anki.collection import ExportAnkiPackageOptions
from anki.collection import ImportAnkiPackageOptions
from anki.collection import ImportAnkiPackageRequest

from src import anki_ops
from src import config_manager as cm
from src import decks
from src import note_types
from src.backup_settings import tell_tabs_apart
from src.backup_settings import with_present_tabs
from src.naming import BASIC
from src.naming import CLOZE
from src.note_type_marks import Mark
from src.note_type_marks import Marks
from src.note_type_marks import flag_restored
from src.note_type_marks import move_marks
from src.note_type_marks import put_mark
from src.note_type_marks import read_marks
from src.note_type_marks import remove_later_marks
from src.note_type_marks import remove_mark
from src.note_type_marks import remove_wrong_marks
from src.note_type_marks import with_other_tabs
from tests.conftest import counts
from tests.conftest import without_marks

pytestmark = pytest.mark.integration

KEY = "sheets2anki"


@pytest.fixture
def add_type(col):
    """Adds a note type for Ana, marked for a tab: ``add_type("S1#7")`` returns its id."""

    def add(tab="S1#7", kind=BASIC):
        note_type = note_types.create_model(col, f"For {tab}", kind)
        put_mark(col, note_type["id"], tab, "Ana", kind)
        return note_type["id"]

    return add


@pytest.fixture
def no_one_way_sync(col):
    """Makes sure that AnkiWeb does not need a one-way synchronization afterwards."""
    col.db.execute("update col set scm = 0, ls = 1")
    yield
    assert not col.schema_changed()


class TestReading:
    def test_what_is_stored(self, col, add_type):
        """
        This must never change: other computers, shared decks and backups have it, too.
        """
        note_type_id = add_type("S1#7", CLOZE)
        mark = {
            "spreadsheet": "3696ad59777e09d5",
            "gid": "7",
            "student": "Ana",
            "kind": "Cloze",
        }

        assert col.models.get(note_type_id)[KEY] == {"id": note_type_id, **mark}
        assert Marks(col).to_save() == {str(note_type_id): mark}

    def test_links_with_and_without_the_tab(self, col, add_type):
        first, seventh, eighth, other = map(add_type, ("S1#", "S1#7", "S1#8", "S2#7"))
        marks = Marks(col)

        assert (marks.of("S1#").keys(), marks.of("S1#7").keys()) == ({first}, {seventh})
        # A link that names no tab leads to the first one, whatever its number is.
        assert marks.in_doubt("S1#").keys() == {seventh, eighth}
        assert marks.in_doubt("S1#7").keys() == {first}
        assert marks.of_others("S1#") == {other}
        assert marks.of_others("S1#7") == {eighth, other}
        assert marks.of_others("S3#") == {first, seventh, eighth, other}
        assert {tab: {*found} for tab, found in marks.tabs_of("S1").items()} == {
            "S1#": {first},
            "S1#7": {seventh},
            "S1#8": {eighth},
        }
        assert marks.tabs_of("S3") == {}

    def test_what_was_made_for_an_unknown_tab(self, col, add_type):
        first, seventh, eighth, other = map(add_type, ("S1#", "S1#7", "S1#8", "S2#7"))
        marks = Marks(col)

        assert marks.of_unknown(["S1#", "S2#7"]) == {}
        assert marks.of_unknown(["S1#7", "S2#"]).keys() == {eighth}
        assert marks.of_unknown(["S1#8"]).keys() == {seventh, other}
        assert marks.of_unknown([]).keys() == {first, seventh, eighth, other}
        assert len({*marks.of_unknown([]).values()}) == 4
        assert add_type("S2#7") and len({*Marks(col).of_unknown([]).values()}) == 4

    @pytest.mark.parametrize("made_for", ["S1#", "S1#7", "S1#8", "S2#7"])
    def test_the_tab_of_a_mark(self, add_type, col, made_for):
        """The gid is a part of the tab, also if there is none."""
        note_type_id = add_type(made_for)
        mark = read_marks(Marks(col).to_save())[str(note_type_id)]

        tabs = ("S1#", "S1#7", "S1#8", "S2#", "S2#7", "S3#7")
        assert [tab for tab in tabs if mark.is_of(tab)] == [made_for]

    @pytest.mark.parametrize(
        ("notes", "expected"),
        [
            ({"S1#": 5}, ""),
            ({"S1#7": 1}, "7"),
            # Only the link on another computer named it.
            ({"S1#": 2, "S1#7": 3}, "7"),
            # The user has moved some notes from the deck of another tab.
            ({"S1#7": 3, "S1#8": 4}, "8"),
            ({"S1#7": 2, "S1#": 3}, ""),
            ({"S1#7": 4, "S1#8": 4}, None),
            ({"S1#7": 4, "S1#8": 3, "S1#": 1}, None),
            ({"S2#7": 5}, None),
            ({}, None),
        ],
    )
    def test_the_tab_of_most_notes(self, col, add_type, notes, expected):
        counts = {add_type(tab): count for tab, count in notes.items()}
        # It does not tell anything.
        counts[note_types.create_model(col, "Without a mark", BASIC)["id"]] = 99
        add_type("S1#9")

        marks = Marks(col)

        assert {marks.gid_of(tab, counts) for tab in ("S1#", "S1#7")} == {expected}

    @pytest.mark.parametrize(
        ("tab", "made_for", "expected"),
        [
            ("S1#0", ["S1#7", "S1#7"], "S1#7"),
            ("S1#0", ["S1#"], "S1#"),
            ("S1#0", ["S1#7", "S1#8"], "S1#0"),
            ("S1#0", ["S1#0", "S1#7", "S1#7"], "S1#0"),
            ("S1#0", ["S2#7"], "S1#0"),
            ("S1#0", [], "S1#0"),
            ("S1#", ["S1#7"], "S1#7"),
            ("S1#", ["S1#", "S1#7", "S1#7"], "S1#"),
        ],
    )
    def test_a_tab_that_was_replaced(self, col, add_type, tab, made_for, expected):
        """Its note types are those of another one now."""
        note_type_ids = [add_type(made) for made in made_for]
        add_type("S1#9")

        assert Marks(col).went_on_as(tab, [*note_type_ids, 5]) == expected

    @pytest.mark.parametrize(
        "change",
        [
            {"spreadsheet": ""},
            {"spreadsheet": None},
            {"student": ""},
            {"kind": "Image Occlusion"},
            {"kind": None},
            {"id": 1},
            {"id": None},
        ],
    )
    def test_what_is_not_complete_does_not_count(self, col, add_type, change):
        note_type = copy.deepcopy(col.models.get(add_type()))
        note_type[KEY].update(change)
        col.models.update_dict(note_type)

        marks = Marks(col)

        assert not marks.of("S1#7") and not marks.of_others("S2#")

    @pytest.mark.parametrize("value", [None, "", "S1#7", 7, [], {}])
    def test_what_is_no_mark_does_not_count(self, col, add_type, value):
        """Whoever stored it."""
        note_type = copy.deepcopy(col.models.get(add_type()))
        note_type[KEY] = value
        col.models.update_dict(note_type)

        assert not Marks(col).tabs_of("S1")

    def test_a_note_type_the_user_copied_is_not_ours(self, col, add_type):
        """ "Clone" in Anki copies everything."""
        note_type_id = add_type()
        clone = col.models.copy(col.models.get(note_type_id))
        assert clone[KEY] == col.models.get(note_type_id)[KEY]

        assert Marks(col).of("S1#7").keys() == {note_type_id}
        assert not Marks(col).of_others("S1#7")

    def test_a_note_type_from_a_package(self, col, add_type, tmp_path):
        """If its id is taken, Anki gives it another one, and stores the old one."""
        old = add_type()
        note = col.new_note(col.models.get(old))
        note["QUESTION"] = "q"
        col.add_note(note, col.decks.id("Shared"))
        path = str(tmp_path / "shared.apkg")
        col.export_anki_package(
            out_path=path, options=ExportAnkiPackageOptions(), limit=None
        )
        col.remove_notes([note.id])
        # Now they cannot be the same one any more.
        changed = copy.deepcopy(col.models.get(old))
        col.models.add_field(changed, col.models.new_field("Mine"))
        changed.pop(KEY)
        col.models.update_dict(changed)

        options = ImportAnkiPackageOptions(merge_notetypes=False)
        col.import_anki_package(
            ImportAnkiPackageRequest(package_path=path, options=options)
        )

        [imported] = {col.get_note(i).mid for i in col.find_notes("")}
        assert imported != old
        marks = Marks(col).of("S1#7")
        assert marks.keys() == {imported}
        # A backup may have been made when it had the old id.
        remove_later_marks(col, [imported], {str(old): marks[imported]})
        assert Marks(col).of("S1#7") == marks
        # From then on, the mark has the new id. So a copy of this one is not ours either.
        put_mark(col, imported, "S1#7", "Ana", BASIC)
        assert col.models.get(imported)[KEY]["id"] == imported


@pytest.mark.usefixtures("no_one_way_sync")
class TestWriting:
    def test_what_is_stored(self, col, add_type):
        note_type_id = add_type("SECRET-ID#7", CLOZE)

        [(found, mark)] = Marks(col).of("SECRET-ID#7").items()

        assert found == note_type_id
        assert (mark.gid, mark.owner) == ("7", ("Ana", CLOZE))
        # Who gets a shared deck must not get access to the spreadsheet with it.
        assert "SECRET-ID" not in json.dumps(col.models.get(note_type_id)[KEY])

    def test_nothing_is_lost_when_anki_is_closed(self, col, add_type):
        note_type_id = add_type()
        name = col.models.get(note_type_id)["name"]
        col.close()
        col.reopen()

        assert Marks(col).of("S1#7").keys() == {note_type_id}
        note_type = col.models.get(note_type_id)
        note_type["name"] = f"{name}, renamed"
        col.models.update_dict(note_type)
        assert Marks(col).of("S1#7").keys() == {note_type_id}

    @pytest.mark.parametrize(
        ("before", "link", "expected"),
        [
            ("S1#", "S1#7", "S1#7"),
            # This link tells less.
            ("S1#7", "S1#", "S1#7"),
            ("S1#7", "S1#7", "S1#7"),
        ],
    )
    def test_the_tab_is_only_named_once(self, col, add_type, before, link, expected):
        note_type_id = add_type(before)

        put_mark(col, note_type_id, link, "Ana", BASIC)

        assert Marks(col).tabs_of("S1").keys() == {expected}

    @pytest.mark.parametrize(
        ("before", "tab"),
        [
            ("S1#", "S1#7"),
            ("S1#7", "S1#9"),
            ("S1#7", "S1#"),
        ],
    )
    def test_another_tab_goes_on_with_them(self, col, add_type, before, tab):
        moved, stays, other = add_type(before), add_type("S1#8"), add_type("S2#8")
        without = note_types.create_model(col, "Without a mark", BASIC)["id"]

        move_marks(col, [moved, other, without, 5], tab)

        assert Marks(col).of(tab).keys() == {moved}
        assert Marks(col).of("S1#8").keys() == {stays}
        assert Marks(col).of("S2#8").keys() == {other}
        assert len(Marks(col).to_save()) == 3

    def test_nothing_is_written_without_a_change(self, col, add_type, monkeypatch):
        """AnkiWeb would have to send the note type again."""
        note_type_id = add_type()
        without = note_types.create_model(col, "Without", BASIC)["id"]
        monkeypatch.setattr(col.models, "update_dict", None)

        put_mark(col, note_type_id, "S1#7", "Ana", BASIC)
        move_marks(col, [note_type_id], "S1#7")
        remove_later_marks(col, [without], {})

    def test_a_failure_leaves_no_mark(self, col, monkeypatch):
        """Not even in the copy of the note types that Anki keeps in memory."""
        note_type_id = note_types.create_model(col, "New", BASIC)["id"]

        def fail(*_, **__):
            raise RuntimeError("full disk")

        with monkeypatch.context() as patch:
            patch.setattr(col.models, "update_dict", fail)
            with pytest.raises(RuntimeError):
                put_mark(col, note_type_id, "S1#7", "Ana", BASIC)

        assert not Marks(col).of("S1#7")

    def test_a_broken_card_template_does_not_matter(self, col, add_type):
        """The user may have changed it. Anki refuses to save such a note type."""
        note_type = copy.deepcopy(col.models.get(add_type("S1#")))
        note_type["tmpls"][0]["qfmt"] = "{{Nope}}"
        col.models.update_dict(note_type, skip_checks=True)

        put_mark(col, note_type["id"], "S1#7", "Ana", BASIC)

        assert Marks(col).of("S1#7").keys() == {note_type["id"]}
        [template] = col.models.get(note_type["id"])["tmpls"]
        assert template["qfmt"] == "{{Nope}}"


class TestBackups:
    """A backup tells what the note types were made for."""

    def test_what_it_has(self, col, add_type):
        first, second = add_type("S1#"), add_type("S2#7", CLOZE)
        note_types.create_model(col, "Without a mark", BASIC)

        saved = json.loads(json.dumps(Marks(col).to_save()))

        assert read_marks(saved) == {
            str(first): Marks(col).of("S1#")[first],
            str(second): Marks(col).of("S2#7")[second],
        }

    @pytest.mark.parametrize(
        "saved",
        [None, "x", 7, ["x"], {"1": None}, {"1": "x"}, {"1": {"student": "Ana"}}],
    )
    def test_what_is_no_mark_does_not_count(self, saved):
        """Older backups have none."""
        assert read_marks(saved) == {}

    def test_a_tab_with_another_link_now(self, col, add_type):
        """The settings in the backup get the links of today, so these get them, too."""
        ids = [str(add_type(tab)) for tab in ("S1#", "S1#7", "S2#", "S3#4")]
        marks = read_marks(Marks(col).to_save())

        renamed = with_other_tabs(marks, {"S1#": "S1#0", "S1#7": "S1#", "S3#4": "S3#5"})

        for note_type_id, tab in zip(ids, ("S1#0", "S1#", "S2#", "S3#5"), strict=True):
            assert renamed[note_type_id].is_of(tab)
            assert renamed[note_type_id].owner == marks[note_type_id].owner
        assert with_other_tabs(marks, {}) == marks

    def test_two_tabs_that_went_on_as_one(self, col, add_type):
        """Only one of them gets its link: the one that was connected last."""

        def entry(gid):
            info = cm.create_deck_info("", 5, "Biology", "Biology", sheet_gid=gid)
            return {**info, "note_types": {str(add_type("S1#7")): "Biology"}}

        entries = {f"S1#{gid}": entry(gid) for gid in "034"}
        stored = cm.complete_meta({"disconnected_decks": entries})

        now = with_present_tabs(stored, cm.complete_meta({}), Marks(col))

        assert [*now["disconnected_decks"]] == ["S1#0", "S1#3", "S1#7"]

    @pytest.mark.parametrize(
        ("then", "now", "expected"),
        [
            ("S1#7", "S1#", ("7", None)),
            ("S1#", "S1#7", (None, "7")),
            ("S1#8", "S1#7", ("8", "7")),
            # It is the same tab, or nothing tells that it is another one.
            ("S1#7", "S1#7", (None, None)),
            ("S1#", "S1#", (None, None)),
            ("S1#7", "S2#", (None, None)),
            ("S2#", "S1#7", (None, None)),
            # The backup already has another deck for it.
            ("S1#9", "S1#", (None, None)),
        ],
    )
    def test_a_link_that_led_to_another_tab(self, col, add_type, then, now, expected):
        def entry(tab, gid=None):
            info = cm.create_deck_info("", None, "Biology", "Biology", sheet_gid=gid)
            return {**info, "note_types": {str(add_type(tab)): "Biology"}}

        other = {"S1#9": entry("S1#9", "9")}
        stored = {"decks": {"S1": entry(then)}, "disconnected_decks": other}
        current = {"decks": {"S1": entry(now)}}

        found = tell_tabs_apart(
            cm.complete_meta(stored), cm.complete_meta(current), Marks(col)
        )

        gids = tuple(meta["decks"]["S1"]["sheet_gid"] for meta in found)
        assert gids == expected

    @pytest.mark.parametrize("in_use", ["7", "8"])
    def test_a_link_that_names_no_tab(self, col, add_type, in_use):
        """
        It only names the one that the marks tell if this one is connected here. Otherwise,
        the next synchronization finds that out.
        """

        def entry(gid, *note_type_ids):
            info = cm.create_deck_info("", None, "Biology", "Biology", sheet_gid=gid)
            return {**info, "note_types": dict.fromkeys(map(str, note_type_ids), "")}

        stored = cm.complete_meta({"decks": {"S1": entry(None, add_type("S1#7"))}})
        current = cm.complete_meta({"decks": {"S1": entry(in_use)}})

        now = with_present_tabs(stored, current, Marks(col))

        expected = "7" if in_use == "7" else None
        assert now["decks"]["S1"]["sheet_gid"] == expected

    @pytest.mark.parametrize(
        ("then", "stays"),
        [
            ("S1#7", True),
            # It is the same tab: one link did not name it, or it went on as another one.
            ("S1#", True),
            ("S1#8", True),
            ("S2#7", False),
            (None, False),
        ],
    )
    @pytest.mark.usefixtures("no_one_way_sync")
    def test_a_later_one_is_removed(self, col, add_type, then, stays):
        note_type_id, other = add_type(), add_type()
        before = {str(other): Marks(col).of("S1#7")[other]}
        if then:
            example = add_type(then)
            before[str(note_type_id)] = Marks(col).of(then)[example]

        remove_later_marks(col, [note_type_id], before)

        marked = Marks(col).of("S1#7")
        assert (note_type_id in marked) == stays and other in marked
        assert (KEY in col.models.get(note_type_id)) == stays

    @pytest.mark.parametrize(
        "change", [{"student": "Bia"}, {"kind": CLOZE}], ids=["student", "kind"]
    )
    def test_one_for_other_notes_is_removed(self, col, add_type, change):
        note_type_id = add_type()
        mark = Marks(col).of("S1#7")[note_type_id]

        remove_later_marks(
            col, [note_type_id], {str(note_type_id): mark._replace(**change)}
        )

        assert not Marks(col).of("S1#7")

    @pytest.mark.parametrize(
        ("tabs", "known_tabs", "stays"),
        [
            (["S1#7"], ["S1#7", "S1#8"], True),
            ([], ["S1#7"], True),
            # The tab was replaced by another one since then.
            (["S1#8"], [], False),
            # The link named no tab, but the one on another computer did.
            (["S1#"], ["S1#", "S1#8"], True),
            # Both have a deck.
            (["S1#"], ["S1#", "S1#7"], False),
            (["S1#7", "S1#"], ["S1#", "S1#7"], False),
            (["S2#8"], ["S2#7"], True),
        ],
    )
    @pytest.mark.usefixtures("no_one_way_sync")
    def test_one_for_another_tab_is_removed(
        self, col, add_type, tabs, known_tabs, stays
    ):
        note_type_id, first, other = add_type("S1#7"), add_type("S1#"), add_type("S1#7")
        without = note_types.create_model(col, "Without a mark", BASIC)["id"]
        having = dict.fromkeys(map(str, (note_type_id, first, without)), tabs)

        remove_wrong_marks(col, having, known_tabs)

        marks = Marks(col)
        assert (note_type_id in marks.of("S1#7")) == stays and other in marks.of("S1#7")
        # Nobody has named the tab of this one.
        assert marks.of("S1#").keys() == {first}

    @pytest.mark.usefixtures("no_one_way_sync")
    def test_what_a_restore_leaves_behind(self, col, add_type):
        """If a note type has no mark, other computers have to look at its notes again."""
        marked, unmarked, other = add_type(), add_type(), add_type()
        remove_later_marks(col, [unmarked, other], {})

        flag_restored(col, [marked, unmarked])

        # This must never change, either.
        assert col.models.get(unmarked)[KEY] == {"restored": True}
        assert Marks(col).restored == {unmarked}
        assert Marks(col).of("S1#7").keys() == {marked}
        put_mark(col, unmarked, "S1#7", "Ana", BASIC)
        assert Marks(col).restored == set()
        assert Marks(col).of("S1#7").keys() == {marked, unmarked}

    def test_a_tab_goes_on_with_another_deck(self, col, add_type):
        """The note types of the former one look like restored ones."""
        former, present = add_type("S1#7"), add_type("S1#7")

        remove_mark(col, former)

        marks = Marks(col)
        assert marks.restored == {former}
        assert marks.of("S1#7").keys() == {present}


class TestSettings:
    """The marks correct what the settings know (see ``decks.apply_marks``)."""

    ROWS = tuple((str(n), f"q{n}", "a", "true", "Ana") for n in range(3))

    @pytest.fixture(autouse=True)
    def ana(self, students):
        students("Ana")

    def test_a_note_type_is_marked_as_soon_as_it_exists(self, col, connect):
        """If the synchronization fails then, its notes are on their own."""
        deck = connect("S1", gid="7")

        created = note_types.DeckNoteTypes(col, deck.url, []).get("Ana", BASIC)

        [(note_type_id, mark)] = Marks(col).of("S1#7").items()
        assert note_type_id == created["id"]
        assert mark == Mark(mark.spreadsheet, "7", "Ana", BASIC)

    def test_those_of_version_303_are_marked_later(self, col, connect):
        """The sync has to look at the notes before."""
        deck = connect("S1")
        deck.sync(*self.ROWS)
        [note_type_id] = map(int, deck.info["note_types"])
        deck.as_in_303()
        decks.apply_marks(col)
        assert not Marks(col).of("S1#")

        deck.sync(*self.ROWS)

        assert Marks(col).of("S1#").keys() == {note_type_id}

    def test_a_name_that_tells_no_student(self, col, connect):
        """The settings are damaged."""
        deck = connect("S1")
        deck.sync(*self.ROWS)
        without_marks(col)
        [note_type_id] = map(int, deck.info["note_types"])
        cm.update_deck_info("S1", note_types={str(note_type_id): "Nothing"})
        types = note_types.DeckNoteTypes(col, deck.url, [deck.deck_id])
        types.examined({note_type_id: set()})

        types.mark()

        assert KEY not in col.models.get(note_type_id)

    def test_a_sheet_without_a_row_that_counts(self, col, connect):
        """Then nobody looks at the notes that they have in other decks."""
        deck = connect("S1")
        deck.sync(*self.ROWS)
        deck.as_in_303()

        deck.sync(*((*row[:3], "false", "Ana") for row in self.ROWS))

        assert not Marks(col).of("S1#")
        deck.sync(*self.ROWS)
        assert Marks(col).of("S1#")

    def test_a_sheet_without_a_row_and_the_other_link(self, col, connect):
        """The mark names no tab, so nobody knows yet whether it was made for this one."""
        deck = connect("S1", gid="7")
        deck.sync(*self.ROWS)
        [note_type_id] = map(int, deck.info["note_types"])
        without_marks(col)
        put_mark(col, note_type_id, "S1#", "Ana", BASIC)
        cm.update_deck_info(deck.key, unclear_notes={})

        deck.sync(*((*row[:3], "false", "Ana") for row in self.ROWS))

        assert Marks(col).of("S1#").keys() == {note_type_id}
        deck.sync(*self.ROWS)
        assert Marks(col).of("S1#7").keys() == {note_type_id}

    def test_a_renamed_type_that_was_made_for_the_other_link(self, col, connect):
        """Only the mark tells for which student and kind it is."""
        deck = connect("S1", gid="7")
        deck.sync(*self.ROWS)
        notes = deck.notes()
        note_type = notes["Ana_1"].note_type()
        note_type["name"] = "My favourite"
        col.models.update_dict(note_type)
        without_marks(col)
        put_mark(col, note_type["id"], "S1#", "Ana", BASIC)
        cm.update_deck_info(deck.key, note_types={}, unclear_notes={})
        col.set_deck(notes["Ana_1"].card_ids(), col.decks.id("Mine"))

        stats = deck.sync(*self.ROWS, ("3", "q3", "a", "true", "Ana"))

        assert counts(stats) == {"created": 1, "unchanged": 3}
        assert {note.mid for note in deck.notes().values()} == {note_type["id"]}

    @pytest.mark.parametrize("is_connected", [True, False])
    def test_they_win_over_the_settings(self, col, connect, is_connected):
        first, second = connect("S1"), connect("S2", "Physics")
        for deck in (first, second):
            deck.sync(*self.ROWS)
        own, others = first.info["note_types"], second.info["note_types"]
        cm.update_deck_info("S1", note_types=others)
        cm.update_deck_info("S2", unclear_notes={})
        if not is_connected:
            cm.disconnect_deck(first.url)

        decks.apply_marks(col)

        known = {
            info["remote_deck_name"]: info for info in cm.get_known_decks().values()
        }
        assert known["Biology"]["note_types"] == own
        assert known["Physics"]["note_types"] == others
        # Whoever marked it has looked at all its notes.
        assert known["Physics"]["unclear_notes"] == {i: [] for i in others}

    @pytest.mark.parametrize(
        "name", ["Nothing", "Sheets2Anki - Biology - Bia - Cloze", "Mine - Basic"]
    )
    def test_they_tell_the_student_and_the_kind(self, col, connect, name):
        """Whatever the settings say, and even if the user has renamed the note type."""
        deck = connect("S1")
        deck.sync(*self.ROWS)
        note_type = deck.notes()["Ana_1"].note_type()
        note_type["name"] = "Mine"
        col.models.update_dict(note_type)
        cm.update_deck_info("S1", note_types={str(note_type["id"]): name})

        stats = deck.sync(*self.ROWS, ("3", "q3", "a", "true", "Ana"))

        assert counts(stats) == {"created": 1, "unchanged": 3}
        assert {note.mid for note in deck.notes().values()} == {note_type["id"]}
        name = "Sheets2Anki - Biology - Ana - Basic"
        assert deck.info["note_types"] == {str(note_type["id"]): name}

    def test_a_deck_with_notes_of_the_user(self, col, connect, add_basic):
        """There are no others, but they do not tell that it is another one's."""
        deck = connect("S1")
        deck.sync(*self.ROWS)
        [first, *_] = deck.notes().values()
        add_basic(col.decks.name(first.cards()[0].did))
        col.remove_notes([note.id for note in deck.notes().values()])
        before = deck.deck_id

        decks.apply_marks(col)

        assert deck.deck_id == before

    def test_a_type_that_another_deck_has(self, col, connect, add_type):
        """
        The link names no tab. The marks tell that it leads to tab 7, but the settings remember
        that one with another deck. So what is only marked stays with it.
        """
        deck = connect("S1")
        deck.sync(*self.ROWS)
        [note_type_id] = map(int, deck.info["note_types"])
        put_mark(col, note_type_id, "S1#7", "Ana", BASIC)
        info = cm.create_deck_info(deck.url, None, "Other", "Biology", sheet_gid="7")
        meta = cm.get_meta()
        meta["disconnected_decks"]["S1#7"] = cm.what_is_remembered(info)
        cm.save_meta(meta)
        area = anki_ops.deck_tree_ids(col, deck.deck_id)

        for is_remembered in (True, False):
            other = add_type("S1#7", CLOZE)
            decks.apply_marks(col)
            gid = decks.choose_tab(col, "S1")
            types = note_types.DeckNoteTypes(col, deck.url, area)
            types.adopt_by_name(lambda _: False)

            assert gid == (None if is_remembered else "7")
            assert (other in types.registered) != is_remembered
            assert note_type_id in types.registered
            cm.forget_deck("S1#7")

    @pytest.mark.parametrize("is_connected", [True, False])
    def test_the_link_of_another_computer_names_the_tab(
        self, col, connect, add_type, is_connected
    ):
        # Regression: a note type that was made for a link without a tab counted as one of
        # this deck, too. But it is from another tab, which is the first one now.
        deck, other = connect("S1"), connect("S2", "Physics")
        deck.sync(*self.ROWS)
        [note_type_id] = map(int, deck.info["note_types"])
        put_mark(col, note_type_id, "S1#7", "Ana", BASIC)
        same, wrong, made_here = map(add_type, ("S1#7", "S1#8", "S1#"))
        cm.register_note_types(deck.url, {wrong: "1", made_here: "2"})
        add_type("S1#")
        # Version 3.0.3 registered it for another spreadsheet, too.
        cm.register_note_types(other.url, {note_type_id: "3"})
        if not is_connected:
            cm.disconnect_deck(deck.url)

        decks.apply_marks(col)

        known = {
            tab: {*map(int, info["note_types"])}
            for tab, info in cm.decks_by_tab(cm.get_meta()).items()
        }
        assert known == {"S1#": {note_type_id, same, made_here}, "S2#": set()}

    def test_only_another_computer_synchronized_a_deck(self, col, connect):
        """It is disconnected now. So only the notes in it tell which tab it belongs to."""
        deck = connect("S1")
        deck.sync(*self.ROWS)
        [note_type_id] = map(int, deck.info["note_types"])
        put_mark(col, note_type_id, "S1#7", "Ana", BASIC)
        cm.update_deck_info("S1", note_types={})
        cm.disconnect_deck(deck.url)

        decks.apply_marks(col)

        [info] = cm.get_known_decks().values()
        assert [*map(int, info["note_types"])] == [note_type_id]

    @pytest.mark.parametrize("is_in_the_deck", [True, False])
    def test_notes_that_the_user_moved(self, col, connect, add_type, is_in_the_deck):
        """
        The link names no tab. These notes tell that it is tab 7, also if they are at another
        level of the deck, or in another one. In their place, there are two of tab 8 now.
        """
        deck = connect("S1")
        deck.sync(*self.ROWS)
        [note_type_id] = map(int, deck.info["note_types"])
        put_mark(col, note_type_id, "S1#7", "Ana", BASIC)
        cards, other = [*col.find_cards("")], add_type("S1#8")
        place = col.get_card(cards[0]).did
        if is_in_the_deck:
            col.set_deck(cards[1:], deck.deck_id)
            cm.register_note_types(
                deck.url, {other: "Sheets2Anki - Biology - Ana - Basic"}
            )
        else:
            col.set_deck(cards, col.decks.id("Mine"))
        for question in ("other 1", "other 2"):
            note = col.new_note(col.models.get(other))
            note["QUESTION"] = question
            col.add_note(note, place)

        decks.apply_marks(col)

        assert [*map(int, deck.info["note_types"])] == [note_type_id]
        assert decks.gid_in_use(col, "S1") == "7"
        assert (decks.local_deck(col, deck.info) is not None) == is_in_the_deck

    def test_a_correction_is_stored(self, col, connect, add_type):
        deck = connect("S1", gid="7")
        ours, other = add_type("S1#7"), add_type("S1#8")
        cm.register_note_types(deck.url, {other: "1"})

        note_types.DeckNoteTypes(col, deck.url, [])

        assert [*map(int, deck.info["note_types"])] == [ours]

    def test_a_mark_that_names_no_tab(self, col, connect, add_type):
        """Another tab was the first one when it was made. The settings know which one."""
        deck = connect("S1")
        deck.sync(*self.ROWS)
        ours, other = {*map(int, deck.info["note_types"])}, add_type("S1#", CLOZE)
        info = cm.create_deck_info(deck.url, None, "Other", "Biology", sheet_gid="7")
        info["note_types"] = {str(other): "Sheets2Anki - Biology - Ana - Cloze"}
        meta = cm.get_meta()
        meta["disconnected_decks"]["S1#7"] = cm.what_is_remembered(info)
        cm.save_meta(meta)

        decks.apply_marks(col)
        types = note_types.DeckNoteTypes(col, deck.url, [deck.deck_id])
        types.adopt_by_name(lambda _: True)

        assert types.registered == ours
        assert {*map(int, deck.info["note_types"])} == ours
        assert info["note_types"] == cm.get_known_decks()["S1#7"]["note_types"]

    def test_what_is_known_about_unclear_notes_stays(self, col, connect):
        deck = connect("S1")
        deck.sync(*self.ROWS)
        [note_type_id] = deck.info["note_types"]
        cm.update_deck_info("S1", unclear_notes={note_type_id: [7]})

        decks.apply_marks(col)

        assert deck.info["unclear_notes"] == {note_type_id: [7]}

    @pytest.mark.parametrize(
        ("unclear", "tab", "is_examined"),
        [
            ([], None, False),
            # Those that were unclear do not exist any more.
            ([5], None, False),
            # As long as one of them does, there is no mark that could be missing.
            (["Ana_1", 5], None, True),
            ([], "SHEET1#", True),
            ([], "SHEET1#7", True),
            ([], "SHEET2#", False),
        ],
    )
    def test_a_mark_that_is_missing(self, col, connect, unclear, tab, is_examined):
        """A restore on another computer has removed it. So its notes are examined again."""
        deck = connect()
        deck.sync(*self.ROWS)
        note = deck.notes()["Ana_1"]
        without_marks(col)
        ids = [
            note.id if unclear_id == "Ana_1" else unclear_id for unclear_id in unclear
        ]
        cm.update_deck_info(deck.key, unclear_notes={str(note.mid): ids})
        if tab:
            put_mark(col, note.mid, tab, "Ana", BASIC)

        types = note_types.DeckNoteTypes(col, deck.url, [deck.deck_id])

        assert types.unclear_notes == ({*ids} if is_examined else set())
        # The note type of another spreadsheet is not looked at at all.
        is_ours = tab != "SHEET2#"
        assert types.unexamined == (
            {note.mid} if is_ours and not is_examined else set()
        )

    def test_a_note_type_of_two_spreadsheets(self, col, connect):
        """Its notes in other decks are not looked at. If only one has it, they are again."""
        deck, other = connect("S1"), connect("S2")
        deck.sync(*self.ROWS)
        note = deck.notes()["Ana_1"]
        without_marks(col)
        cm.update_deck_info("S1", unclear_notes={str(note.mid): [note.id]})
        cm.update_deck_info("S2", note_types=deck.info["note_types"])

        types = note_types.DeckNoteTypes(col, deck.url, [deck.deck_id])
        assert not types.unclear_notes | types.unexamined
        types.save()

        cm.update_deck_info("S2", note_types={})
        types = note_types.DeckNoteTypes(col, deck.url, [deck.deck_id])
        assert types.unexamined == {note.mid}
        assert other.info["unclear_notes"] == {}

    def test_notes_that_may_be_of_another_one(self, col, connect):
        """Then the note type does not get a mark, because it would be wrong for these."""
        deck = connect("S1")
        deck.sync(*self.ROWS)
        note = deck.notes()["Ana_1"]
        without_marks(col)
        cm.update_deck_info("S1", unclear_notes={str(note.mid): [note.id]})
        types = note_types.DeckNoteTypes(col, deck.url, [deck.deck_id])

        types.mark()
        assert not Marks(col).of("S1#")

        types.settle(note.id)
        types.save()
        types.mark()
        # Since the others were examined, a restore on another computer may have brought back
        # more of them.
        assert not Marks(col).of("S1#")

        deck.sync(*self.ROWS)
        assert Marks(col).of("S1#").keys() == {note.mid}
