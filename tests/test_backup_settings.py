"""What a restore makes of the settings in a backup and the present ones."""

import copy
from types import SimpleNamespace

import pytest

from src import backup_decks
from src import config_manager as cm
from src import note_type_marks
from src.backup_settings import changed_tabs
from src.backup_settings import go_back_to_deck
from src.backup_settings import learn_decks
from src.backup_settings import settings_to_restore
from src.backup_settings import tell_tabs_apart
from src.backup_settings import unite_tabs
from src.backup_settings import with_former_links
from src.backup_settings import with_present_tabs
from src.backup_settings import with_united_tab
from src.note_type_marks import Marks

pytestmark = pytest.mark.unit

# Those of a collection without any note type
NO_MARKS = Marks(SimpleNamespace(models=SimpleNamespace(all=list)))


def entry(deck=None, *note_types, gid=None, others=(), unclear=None, **fields):
    """What is known of a spreadsheet whose local deck has the id ``deck``."""
    return {
        "remote_deck_name": "Biology",
        "local_deck_id": deck,
        "local_deck_name": "Sheets2Anki::Biology",
        "other_deck_ids": list(others),
        "note_types": {str(i): f"name of {i}" for i in note_types},
        "unclear_notes": {str(i): [] for i in note_types} | (unclear or {}),
        "sheet_gid": gid,
        "followed_gid": None,
        "deletion_declined": False,
        **fields,
    }


def settings(connected=None, disconnected=None, **sections):
    """Settings with some decks, connected ones by spreadsheet and others by tab."""
    decks = {"decks": connected or {}, "disconnected_decks": disconnected or {}}
    return cm.complete_meta({**decks, **sections})


def known(meta):
    """The local deck and note types of each spreadsheet."""
    return {
        key: (info["local_deck_id"], info["other_deck_ids"], [*info["note_types"]])
        for key, info in cm.known_decks(meta).items()
    }


class TestTheSameTabUnderAnotherLink:
    """A link that names no tab leads to the first one."""

    def test_it_is_connected_with_another_link_now(self):
        stored = settings({"S1": entry(10, 1)})
        before = copy.deepcopy(stored)
        current = settings({"S1": entry(10, 1, 2, gid="0")})

        result = with_present_tabs(stored, current, NO_MARKS)

        link = "https://docs.google.com/spreadsheets/d/S1/edit?gid=0#gid=0"
        info = result["decks"]["S1"]
        assert (info["remote_deck_url"], info["sheet_gid"]) == (link, "0")
        assert stored == before

    def test_the_link_names_no_tab_now(self):
        """And that of the backup named none either, but went on with one."""
        stored = settings({}, {"S1#0": entry(10, 1, gid="0", followed_gid="5")})
        current = settings({"S1": entry(10, 1)})

        result = with_present_tabs(stored, current, NO_MARKS)

        [info] = result["disconnected_decks"].values()
        link = "https://docs.google.com/spreadsheets/d/S1/edit"
        assert (info["remote_deck_url"], info["sheet_gid"]) == (link, None)
        assert info["followed_gid"] is None

    @pytest.mark.parametrize("gid", [None, "0"])
    def test_another_computer_names_it(self, gid):
        """So the links lead to the same tab, whatever deck it has now."""
        followed = {"followed_gid": "0"} if gid is None else {}
        stored = settings({"S1": entry(10, 1, gid=gid, **followed)})
        now = "0" if gid is None else None
        followed = {"followed_gid": "0"} if now is None else {}
        current = settings({"S1": entry(11, 2, gid=now, **followed)})

        result = with_present_tabs(stored, current, NO_MARKS)

        assert result["decks"]["S1"]["sheet_gid"] == now

    @pytest.mark.parametrize("gid", [None, "0"])
    def test_it_was_disconnected_then(self, gid):
        now = "0" if gid is None else None
        stored = settings({}, {"S1": entry(10, 1, gid=gid), "S2": entry(20, 2)})
        current = settings({}, {"S1": entry(None, 1, gid=now, others=[10])})

        result = with_present_tabs(stored, current, NO_MARKS)

        decks = result["disconnected_decks"]
        assert {tab: info["sheet_gid"] for tab, info in decks.items()} == {
            f"S1#{now or ''}": now,
            "S2#": None,
        }

    @pytest.mark.parametrize(
        "other",
        [
            {"S1": entry(11, 1, gid="0")},
            {"S1": entry(10, 2, gid="0")},
            {"S2": entry(10, 1, gid="0")},
        ],
    )
    def test_it_is_not_the_same(self, other):
        stored = settings({"S1": entry(10, 1)})

        assert with_present_tabs(stored, settings(other), NO_MARKS) == stored

    @pytest.mark.parametrize(("then", "now"), [([1], []), ([], [1]), ([], [])])
    def test_one_was_not_synchronized_yet(self, then, now):
        """So it has no note types. The deck is enough."""
        stored = settings({"S1": entry(10, *then)})
        current = settings({"S1": entry(10, *now, gid="0")})

        result = with_present_tabs(stored, current, NO_MARKS)

        assert result["decks"]["S1"]["sheet_gid"] == "0"

    def test_both_links_are_known(self):
        """Then they lead to two tabs, even if they have something in common."""
        one = settings({"S1": entry(10, 1)})
        both = settings({"S1": entry(10, 1, gid="0")}, {"S1": entry(10, 1)})

        assert with_present_tabs(one, both, NO_MARKS) == one
        assert with_present_tabs(both, one, NO_MARKS) == both

    def test_the_connected_one_comes_first(self):
        """And each tab of today only stands for one of then."""
        stored = settings({"S1": entry(10, 1)}, {"S1": entry(10, 1, gid="5")})
        now = {f"S1#{gid}": entry(10, 1, gid=gid) for gid in "78"}
        current = settings({"S1": entry(10, 1, gid="0")}, now)

        result = with_present_tabs(stored, current, NO_MARKS)

        assert list(cm.decks_by_tab(result)) == ["S1#8", "S1#0"]

    @pytest.mark.parametrize("connected", ["old", "new", "none"])
    def test_it_was_found_out_later(self, connected):
        decks = {
            "old": entry(None, 1, others=[9]),
            "new": entry(10, 2, gid="0", unclear={"2": [5]}),
        }
        is_connected = {"S1": decks.pop(connected)} if connected in decks else {}
        meta = settings(is_connected, {f"S1#{k}": v for k, v in decks.items()})

        unite_tabs(meta, "S1#", "S1#0")

        key = "S1" if connected in ("old", "new") else "S1#0"
        assert known(meta) == {key: (10, [9], ["2", "1"])}
        info = cm.known_decks(meta)[key]
        assert (info["sheet_gid"], info["unclear_notes"]) == ("0", {"2": [5], "1": []})

    def test_the_link_is_that_of_the_tab(self):
        old = entry(
            10, 1, remote_deck_url="the link of the first tab", followed_gid="0"
        )
        meta = settings({"S1": old}, {"S1#0": entry(11, 2, gid="0")})

        unite_tabs(meta, "S1#", "S1#0")

        [info] = cm.known_decks(meta).values()
        link = "https://docs.google.com/spreadsheets/d/S1/edit?gid=0#gid=0"
        assert (info["remote_deck_url"], info["followed_gid"]) == (link, None)

    @pytest.mark.parametrize("connected", ["old", "new", "none"])
    @pytest.mark.parametrize(("old", "new"), [("", "0"), ("0", "")])
    def test_the_backup_knows_both(self, connected, old, new):
        """Regression: the restore failed, because the present settings only had one then."""
        decks = {
            "old": entry(10, 1, gid=old or None, others=[9]),
            "new": entry(None, 2, gid=new or None, local_deck_name="Another"),
        }
        is_connected = {"S1": decks.pop(connected)} if connected in decks else {}
        gids = {"old": old, "new": new}
        disconnected = {f"S1#{gids[key]}": info for key, info in decks.items()}
        stored = settings(is_connected, disconnected)
        before = copy.deepcopy(stored)

        result = with_united_tab(stored, f"S1#{old}", f"S1#{new}")

        key = "S1" if is_connected else f"S1#{new}"
        assert known(result) == {key: (10, [9], ["2", "1"])}
        info = cm.known_decks(result)[key]
        assert info["local_deck_name"] == "Sheets2Anki::Biology"
        assert (info["sheet_gid"] or "") == new
        assert stored == before

    @pytest.mark.parametrize("is_connected", [False, True])
    def test_the_backup_knows_one(self, is_connected):
        deck = entry(10, 1)
        stored = settings(*({"S1": deck}, {}) if is_connected else ({}, {"S1#": deck}))
        before = copy.deepcopy(stored)

        result = with_united_tab(stored, "S1#", "S1#0")

        assert known(result) == {"S1" if is_connected else "S1#0": (10, [], ["1"])}
        [info] = cm.known_decks(result).values()
        assert info["sheet_gid"] == "0"
        assert stored == before

    def test_a_restore_starts_again_with_one(self):
        """The marks in the backup name it, too: its settings may not know all note types."""
        mark = note_type_marks.Mark(note_type_marks._hidden("S1"), "", "Ana", "Basic")
        start = backup_decks._Start(
            present=settings({"S1": entry(10, 1, gid="0")}, {"S1#": entry(11, 2)}),
            stored=settings({"S1": entry(11, 2)}),
            marks={"3": mark},
        )

        backup_decks._unite(start, [("S1#", "S1#0")])

        for meta in (start.present, start.stored):
            [info] = cm.known_decks(meta).values()
            assert info["sheet_gid"] == "0"
        assert start.marks["3"].is_of("S1#0")


class TestADeckThatGoesOnWithAnotherLink:
    """
    A synchronization went on with the deck that the same tab had under another link. When
    the backup was made, the link that is connected now had none.
    """

    @pytest.fixture
    def stored(self):
        return settings({"S1": entry(None, gid="0")}, {"S1#": entry(10, 1)})

    def test_it_gets_the_former_link(self, stored):
        current = settings({"S1": entry(10, 1, gid="0")})
        before = copy.deepcopy(current)

        result = with_former_links(current, stored)

        [info] = result["decks"].values()
        link = "https://docs.google.com/spreadsheets/d/S1/edit"
        assert (info["remote_deck_url"], info["sheet_gid"]) == (link, None)
        assert result["disconnected_decks"] == {}
        assert known(result) == known(current)
        assert current == before

    @pytest.mark.parametrize("is_connected", [False, True])
    def test_both_change_places(self, stored, is_connected):
        """The other link has another deck now."""
        first, other = entry(10, 1, gid="0"), entry(20, 2)
        current = (
            settings({"S1": first}, {"S1#": other})
            if is_connected
            else settings({"S1": other}, {"S1#0": first})
        )

        result = with_former_links(current, stored)

        decks = {
            tab: info["local_deck_id"] for tab, info in cm.decks_by_tab(result).items()
        }
        assert decks == {"S1#": 10, "S1#0": 20}
        [info] = result["decks"].values()
        assert info["local_deck_id"] == (10 if is_connected else 20)

    @pytest.mark.parametrize(
        "current",
        [
            # It has the link of the backup already.
            settings({"S1": entry(10, 1)}, {"S1#0": entry(20, 2, gid="0")}),
            # It has another deck.
            settings({"S1": entry(20, 1, gid="0")}),
            # The backup does not know this link. So this may be another tab.
            settings({"S1": entry(10, 1, gid="5")}),
            # That is another spreadsheet.
            settings({"S2": entry(10, 1, gid="0")}),
            settings({"S1": entry(None, gid="0")}, {"S1#": entry(None)}),
        ],
    )
    def test_nothing_to_change(self, stored, current):
        stored["decks"]["S2"] = entry(None, gid="0")

        assert with_former_links(current, stored) == current

    def test_each_had_a_deck(self):
        """The restore finds out itself that both go back to these."""
        stored = settings({"S1": entry(20, 2, gid="0")}, {"S1#": entry(10, 1)})
        current = settings({"S1": entry(10, 1, gid="0")})

        assert with_former_links(current, stored) == current

    def test_none_has_a_deck(self):
        stored = settings({"S1": entry(None, gid="0")}, {"S1#": entry(None)})
        current = settings({"S1": entry(None, gid="0")})

        assert with_former_links(current, stored) == current


class TestAnotherTabUnderTheSameLink:
    """A link that names no tab may lead to another one now, or on another computer."""

    def test_the_first_one_is_known(self):
        """The one that the backup is about was connected with its own link since."""
        stored = settings({"S1": entry(10, 1, followed_gid="5")})
        now = entry(20, 2, followed_gid="5")
        current = settings({"S1": now}, {"S1": entry(10, 1, gid="0")})
        before = copy.deepcopy(stored)

        then, now = tell_tabs_apart(stored, current, NO_MARKS)

        assert (now, stored) == (current, before)
        link = "https://docs.google.com/spreadsheets/d/S1/edit?gid=0#gid=0"
        expected = entry(10, 1, gid="0", remote_deck_url=link)
        assert then["decks"] == cm.complete_meta({"decks": {"S1": expected}})["decks"]

    @pytest.mark.parametrize("is_connected", [True, False])
    def test_the_backup_is_from_another_computer(self, is_connected):
        """The present settings only know one of the tabs, and the backup knows both."""
        stored = settings({"S1": entry(20, 2)}, {"S1#0": entry(10, 1, gid="0")})
        mine = entry(10, 1)
        current = settings({"S1": mine}) if is_connected else settings({}, {"S1": mine})

        then, now = tell_tabs_apart(stored, current, NO_MARKS)

        assert then == stored
        assert [*cm.decks_by_tab(now)] == ["S1#0"]
        assert ("S1" in now["decks"]) == is_connected

    def test_it_led_to_each_of_both(self):
        stored = settings({"S1": entry(10, 1)}, {"S1#5": entry(20, 2, gid="5")})
        current = settings({"S1": entry(20, 2)}, {"S1#0": entry(10, 1, gid="0")})

        then, now = tell_tabs_apart(stored, current, NO_MARKS)

        decks = {
            tab: info["local_deck_id"] for tab, info in cm.decks_by_tab(then).items()
        }
        assert decks == {"S1#0": 10, "S1#5": 20}
        decks = {
            tab: info["local_deck_id"] for tab, info in cm.decks_by_tab(now).items()
        }
        assert decks == {"S1#0": 10, "S1#5": 20}

    @pytest.mark.parametrize(
        ("now", "others"),
        [
            # Nothing tells that it is another one.
            (entry(20, 2), {}),
            (entry(20, 2), {"S1#0": entry(10, 3, gid="0")}),
            (entry(20, 2), {"S1#0": entry(30, 1, gid="0")}),
            (entry(20, 2), {"S2": entry(10, 1, gid="0")}),
            # It has the same notes, whatever the others have.
            (entry(10, 1), {"S1#0": entry(10, 1, gid="0")}),
            (entry(20, 1, 2, others=[10]), {"S1#0": entry(10, 1, gid="0")}),
        ],
    )
    def test_it_is_the_same_one(self, now, others):
        stored, current = settings({"S1": entry(10, 1)}), settings({"S1": now}, others)

        assert tell_tabs_apart(stored, current, NO_MARKS) == (stored, current)
        assert tell_tabs_apart(current, stored, NO_MARKS) == (current, stored)

    def test_a_link_that_names_the_tab(self):
        """Then it is certain, whatever has happened to its deck."""
        stored = settings({"S1": entry(10, 1, gid="5")})
        now = {"S1#0": entry(10, 1, gid="0")}
        current = settings({"S1": entry(20, 2, gid="5")}, now)

        assert tell_tabs_apart(stored, current, NO_MARKS) == (stored, current)


def test_which_tabs_have_another_link_now():
    """Each deck belongs to one tab only."""
    then = settings(
        {"S1": entry(1, "11"), "S2": entry(2, gid="5"), "S3": entry()},
        {"S1#7": entry(3, gid="7"), "S4#": entry()},
    )
    now = settings(
        {"S1": entry(1, "11", gid="0"), "S2": entry(2, gid="5"), "S3": entry(gid="4")},
        {"S1#8": entry(3, gid="8"), "S4#": entry()},
    )

    assert changed_tabs(then, now) == {"S1#": "S1#0", "S1#7": "S1#8"}
    assert changed_tabs(then, then) == {}


class TestLearning:
    """The present settings may not know what the backup does."""

    def test_an_unknown_deck(self):
        """It is only added, not connected."""
        stored = settings({"S1": entry(10, 1, last_sync=5)}, {"S1": entry(11, gid="7")})
        meta = settings({"S2": entry(20, 2)})

        learn_decks(meta, stored)

        assert known(meta) == {
            "S1#": (10, [], ["1"]),
            "S1#7": (11, [], []),
            "S2": (20, [], ["2"]),
        }
        learned = meta["disconnected_decks"]["S1#"]
        assert "last_sync" not in learned
        learned["unclear_notes"]["1"].append(5)
        assert stored["decks"]["S1"]["unclear_notes"] == {"1": []}

    @pytest.mark.parametrize("is_connected", [True, False])
    def test_a_known_deck(self, is_connected):
        """What it has now comes first."""
        now = entry(12, 2, unclear={"2": [7]})
        meta = settings({"S1": now}) if is_connected else settings({}, {"S1": now})

        learn_decks(meta, settings({"S1": entry(10, 1, 2, others=[9])}))

        key = "S1" if is_connected else "S1#"
        assert known(meta) == {key: (12, [9, 10], ["2", "1"])}
        unclear = cm.known_decks(meta)[key]["unclear_notes"]
        assert unclear == {"2": [7], "1": []}

    @pytest.mark.parametrize("types", [(), (2,), (1,), (1, 2)])
    def test_notes_of_another_spreadsheet(self, types):
        """
        The present settings are right, except if they do not know all note types. They are
        incomplete then.
        """
        meta = settings({"S1": entry(10, *types, unclear={cm.ANY_NOTE_TYPE: [7]})})
        stored = settings({"S1": entry(10, 1, unclear={cm.ANY_NOTE_TYPE: [6]})})

        learn_decks(meta, stored)

        foreign = cm.foreign_notes(meta["decks"]["S1"])
        assert foreign == ({7} if 1 in types else {6, 7})

    @pytest.mark.parametrize("is_known", [True, False])
    def test_the_deck_of_another_spreadsheet(self, is_known):
        """
        In version 3.0.3, a new spreadsheet with the same title got the deck and the note
        types of the one before.
        """
        # Regression: both had this deck. Each of them overwrote the notes of the other.
        others = {"S1": entry(None, 3)} if is_known else {}
        meta = settings({"S2": entry(10, 1, 2)}, others)

        learn_decks(meta, settings({"S1": entry(10, 1, 4, others=[9])}))

        assert known(meta)["S2"] == (10, [], ["1", "2"])
        types = ["3", "4"] if is_known else ["4"]
        assert known(meta)["S1#"] == (None, [9], types)

    def test_two_with_the_same_deck(self):
        """In settings of version 3.0.3, the connected one is right."""
        meta = settings()

        learn_decks(meta, settings({"S1": entry(10, 1)}, {"S2": entry(10, 1, 2)}))

        assert known(meta) == {"S1#": (10, [], ["1"]), "S2#": (None, [], ["2"])}

    def test_a_note_type_of_another_spreadsheet(self):
        """Version 3.0.3 used one for two decks. So the notes elsewhere may be of both."""
        meta = settings({"S2": entry(20, 1)})

        learn_decks(meta, settings({"S1": entry(10, 1, 2)}))

        assert known(meta)["S1#"] == (10, [], ["1", "2"])
        assert meta["disconnected_decks"]["S1#"]["unclear_notes"] == {"2": []}


class TestGoingBackToADeck:
    """The spreadsheet has the deck 20 now, but it had 10 when the backup was made."""

    def test_the_former_one(self):
        stored = settings({"S1": entry(10, 1, local_deck_name="Sheets2Anki::Former")})
        current = settings({"S1": entry(20, 1, 2, others=(10,))})

        go_back_to_deck(current, stored, "S1#", {20})

        assert known(current) == {"S1": (10, [], ["1", "2"])}
        assert current["decks"]["S1"]["local_deck_name"] == "Sheets2Anki::Former"

    def test_another_spreadsheet_has_it_now(self):
        stored = settings({"S1": entry(10, 1)})
        current = settings({"S1": entry(20, 1), "S2": entry(10, 2)})

        go_back_to_deck(current, stored, "S1#", {20})

        assert known(current) == {"S1": (None, [], ["1"]), "S2": (10, [], ["2"])}

    def test_it_had_the_present_one_with_another_link(self):
        """A synchronization has made one tab of both since. The deck 30 is another one's."""
        other = entry(20, 2, others=(30,), gid="0")
        stored = settings({"S1": entry(10, 1)}, {"S1#0": other})
        now = {"S1": entry(20, 1, 2, others=(10,)), "S2": entry(30, 3)}
        current = settings(now, {"S1#0": entry(gid="0")})

        go_back_to_deck(current, stored, "S1#", {20})

        assert known(current) == {
            "S1": (10, [], ["1"]),
            "S1#0": (None, [20], ["2"]),
            "S2": (30, [], ["3"]),
        }

    def test_what_another_spreadsheet_had(self):
        """It does not get that back if it belongs to others now (see ``LaterNotes``)."""
        stored = settings({"S1": entry(10, 1), "S2": entry(30, 3)})
        current = settings({"S1": entry(20, 1, others=(10,)), "S2": entry()})

        go_back_to_deck(current, stored, "S1#", {20})

        assert known(current) == {"S1": (10, [], ["1"]), "S2": (None, [], [])}


class TestDecks:
    """The notes stay, or those of the backup come back."""

    def test_what_the_notes_have_now_stays(self):
        stored = settings({"S1": entry(10, 1, remote_deck_name="Bio", is_sync=False)})
        now = entry(12, 1, 2, others=[10], unclear={"1": [5]})
        current = settings({"S1": {**now, "deletion_declined": True}})

        info = settings_to_restore(current, stored, with_decks=False)["decks"]["S1"]

        assert info["remote_deck_name"] == "Bio"
        assert info["is_sync"] is False
        assert (info["local_deck_id"], info["other_deck_ids"]) == (12, [10])
        assert list(info["note_types"]) == ["1", "2"]
        assert info["unclear_notes"] == {"1": [5], "2": []}
        # Regression: a refused deletion was forgotten, and the notes deleted.
        assert info["deletion_declined"] is True

    def test_the_names_are_those_of_the_backup(self):
        stored = settings({"S1": entry(10, 1)})
        current = settings({"S1": entry(10, 1, 2)})
        current["decks"]["S1"]["note_types"]["1"] = "renamed since"

        info = settings_to_restore(current, stored, with_decks=False)["decks"]["S1"]

        assert info["note_types"] == {"1": "name of 1", "2": "name of 2"}

    def test_the_notes_come_back(self):
        """Those of both may be there, so all that is known of them counts."""
        foreign = cm.ANY_NOTE_TYPE
        unclear = {"1": [5, 6], "4": [8], foreign: [1, 2]}
        stored = entry(10, 1, 3, 4, unclear=unclear, others=[9])
        del stored["unclear_notes"]["3"]
        unclear = {"1": [6, 7], foreign: [2, 3]}
        now = entry(12, 1, 2, 3, unclear=unclear, others=[11])

        result = settings_to_restore(
            settings({"S1": now}), settings({"S1": stored}), with_decks=True
        )

        info = result["decks"]["S1"]
        assert {*info["note_types"]} == {"1", "2", "3", "4"}
        unclear = {"1": [5, 6, 7], "2": [], "4": [8], foreign: [1, 2, 3]}
        assert info["unclear_notes"] == unclear
        # The decks are replaced later. Until then, these are right.
        assert (info["local_deck_id"], info["other_deck_ids"]) == (12, [11])

    @pytest.mark.parametrize(
        ("now", "then"), [(True, False), (False, True), (False, False)]
    )
    def test_a_refused_deletion(self, now, then):
        current, stored = (
            settings({"S1": entry(10, 1, deletion_declined=is_declined)})
            for is_declined in (now, then)
        )

        result = settings_to_restore(current, stored, with_decks=True)

        assert result["decks"]["S1"]["deletion_declined"] is (now or then)

    @pytest.mark.parametrize("with_decks", [True, False])
    def test_a_note_type_that_belongs_to_another_spreadsheet_now(self, with_decks):
        """The notes with it only come back in a full restore."""
        stored = settings({"S1": entry(10, 1, 2)})
        current = settings({"S2": entry(10, 1), "S1": entry(12, 2)})
        learn_decks(current, stored)

        decks = settings_to_restore(current, stored, with_decks)["decks"]

        assert {*decks["S1"]["note_types"]} == ({"1", "2"} if with_decks else {"2"})
        assert {*decks["S2"]["note_types"]} == {"1"}

    @pytest.mark.parametrize("with_decks", [True, False])
    def test_which_ones_are_connected(self, with_decks):
        """
        Those of the backup and those of today. If they are two tabs of a spreadsheet, that
        of the backup.
        """
        stored = settings({"S2": entry(20), "S1": entry(10)}, {"S3": entry(30)})
        current = settings(
            {"S1": entry(17, gid="7"), "S3": entry(30), "S4": entry(40)},
            {"S1": entry(10), "S2": entry(20), "S5": entry(50, last_sync=5)},
        )

        result = settings_to_restore(current, stored, with_decks)

        # In the order of the backup, on which the names depend if some titles are equal
        assert [*result["decks"]] == ["S2", "S1", "S3", "S4"]
        assert result["decks"]["S1"]["local_deck_id"] == 10
        assert {*result["disconnected_decks"]} == {"S1#7", "S5#"}
        assert "last_sync" not in result["disconnected_decks"]["S5#"]

    def test_nothing_is_shared(self):
        """A change of the result must not change what it was made of."""
        stored = settings({"S1": entry(10, 1)}, options_groups={"S1": [5]})
        current = settings({"S1": entry(10, 1)}, options_groups={"S2": [6]})
        before = copy.deepcopy((current, stored))

        result = settings_to_restore(current, stored, with_decks=True)
        result["decks"]["S1"]["note_types"].clear()
        result["config"]["ai_assistance_api_keys"]["claude"] = "x"
        for ids in result["options_groups"].values():
            ids.clear()

        assert (current, stored) == before

    def test_options_groups(self):
        """The last one that exists is in use: that of the backup."""
        stored = settings(options_groups={"S1": [5, 6], "S2": [7]})
        current = settings(options_groups={"S1": [6, 8], "S3": [9]})

        result = settings_to_restore(current, stored, with_decks=True)

        assert result["options_groups"] == {"S1": [8, 5, 6], "S2": [7], "S3": [9]}


class TestSecrets:
    """The present ones win. A backup must not show one of them to others."""

    @staticmethod
    def restored(current, stored):
        result = settings_to_restore(
            settings(config=current), settings(config=stored), with_decks=False
        )
        return result["config"]

    def test_present_keys_win(self):
        config = self.restored(
            {"ai_assistance_api_keys": {"gemini": "new", "openai": "new"}},
            {"ai_assistance_api_keys": {"gemini": "old", "claude": "old"}},
        )

        keys = {"gemini": "new", "claude": "old", "openai": "new"}
        assert config["ai_assistance_api_keys"] == keys

    @pytest.mark.parametrize(("current", "restored"), [("new", "new"), ("", "old")])
    def test_the_present_imgbb_key_wins(self, current, restored):
        config = self.restored(
            {"image_processor_imgbb_key": current},
            {"image_processor_imgbb_key": "old"},
        )

        assert config["image_processor_imgbb_key"] == restored

    @pytest.mark.parametrize(
        ("key", "url", "restored"),
        [("new", "new", "new"), ("new", "", "old"), ("", "new", "old")],
    )
    def test_the_address_goes_with_the_imgbb_key(self, key, url, restored):
        # Regression: the present key was used with the address of an older script.
        config = self.restored(
            {"image_processor_imgbb_key": key, "image_processor_webapp_url": url},
            {"image_processor_webapp_url": "old"},
        )

        assert config["image_processor_webapp_url"] == restored

    @pytest.mark.parametrize(
        ("keys", "is_enabled", "is_mobile", "service", "is_restored"),
        [
            ({"claude": "k"}, True, True, "claude", True),
            ({"claude": "k"}, True, False, "claude", False),
            ({"claude": "k"}, False, True, "claude", False),
            # Regression: the key of Claude was written into the cards, although it had
            # never been there. The user has another one in use on the phone.
            ({"claude": "k", "gemini": "k"}, True, True, "gemini", False),
            ({}, False, False, "gemini", True),
        ],
    )
    def test_a_key_does_not_get_into_the_cards(
        self, keys, is_enabled, is_mobile, service, is_restored
    ):
        config = self.restored(
            {
                "ai_assistance_api_keys": keys,
                "ai_assistance_enabled": is_enabled,
                "ai_assistance_mobile_enabled": is_mobile,
                "ai_assistance_service": service,
            },
            {
                "ai_assistance_enabled": True,
                "ai_assistance_mobile_enabled": True,
                "ai_assistance_service": "claude",
            },
        )

        assert config["ai_assistance_mobile_enabled"] is is_restored
        assert config["ai_assistance_enabled"] is True
