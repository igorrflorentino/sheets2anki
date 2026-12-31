"""Restoring a backup from before a spreadsheet went on with another link, or another tab."""

import pytest
from anki.collection import Collection

from src import anki_ops
from src import backup_decks
from src import backup_system as bs
from src import config_manager as cm
from src import deck_manager
from src import decks
from src import paths
from src.backup_import import import_next_to
from src.note_type_marks import Marks
from src.note_type_marks import move_marks
from tests import tabs
from tests.backups import ROW
from tests.backups import ROW_2
from tests.backups import ROW_3
from tests.backups import deck_name
from tests.backups import deck_names
from tests.backups import old_backup
from tests.backups import state
from tests.tabs import rows
from tests.tabs import sync

pytestmark = pytest.mark.integration

FIRST, SECOND = "Sheets2Anki::Biology", "Sheets2Anki::Biology_2"


@pytest.mark.parametrize("before, now", [(None, "0"), ("0", None)])
class TestTheSameTabUnderAnotherLink:
    """
    One of the links of a spreadsheet does not name the tab. The user disconnected it since
    the backup, and added it again with the other link. It keeps this one: the tab may have
    been deleted that the one in the backup leads to.
    """

    @pytest.fixture
    def path(self, col, connect, students, study, folder, tmp_path, before):
        students("Ana")
        deck = connect("S1", gid=before)
        deck.sync(ROW, ROW_2)
        study(deck.notes()["Ana_1"], interval=30)
        bs.create_backup(tmp_path / "b.zip", with_deck=True)
        return tmp_path / "b.zip"

    @pytest.fixture
    def add_again(self, col, connect, study, now):
        """Connects it with other notes than before, whose decks may be left."""

        def connect_again(is_deleted, *rows):
            for info in cm.get_remote_decks().values():
                cm.disconnect_deck(info["remote_deck_url"])
            if is_deleted:
                [tab] = cm.get_disconnected_decks()
                area = decks.own_area(col, tab)
                cm.forget_deck(tab)
                anki_ops.remove_decks(col, area)
            again = connect("S1", gid=now)
            again.sync(*rows)
            study(again.notes()["Ana_1"], interval=99)
            return again

        return connect_again

    @pytest.mark.parametrize("is_deleted", [False, True])
    def test_a_full_restore(self, col, path, add_again, now, is_deleted):
        # Regression: the spreadsheet had two decks, and two notes for each row.
        again = add_again(is_deleted, ROW, ROW_2, ROW_3)

        restored = bs.restore_backup(path)

        assert restored.kept_cards == 0
        assert (restored.kept_links, restored.other_links) == (("Biology",), ())
        assert [row[3].split("\x1f")[0] for row in state(col)] == ["Ana_1", "Ana_2"]
        assert again.notes()["Ana_1"].cards()[0].ivl == 30
        assert again.info["sheet_gid"] == now
        assert again.sync(ROW, ROW_2).unchanged == 2
        others = (deck_names(col) - {"Default"}) - {deck_name(col, again)}
        assert all(name.startswith("Sheets2Anki::Biology::Ana") for name in others)
        assert cm.get_disconnected_decks() == {}

    @pytest.mark.parametrize("is_deleted", [False, True])
    def test_it_was_not_connected_then(
        self, col, path, add_again, tmp_path, now, is_deleted
    ):
        """It stays connected, with the link it has now."""
        [info] = cm.get_remote_decks().values()
        cm.disconnect_deck(info["remote_deck_url"])
        bs.create_backup(path, with_deck=True)
        before = state(col)
        again = add_again(is_deleted, ROW, ROW_2)

        assert bs.restore_backup(path).kept_cards == 0

        assert state(col) == before
        assert (again.info["sheet_gid"], cm.get_disconnected_decks()) == (now, {})
        assert again.sync(ROW, ROW_2).unchanged == 2

    def test_it_was_not_synchronized_yet(
        self, col, connect, students, folder, tmp_path, before, now
    ):
        """
        This is the automatic backup before that. So all of its cards were created since, and
        go, whatever its link is now.
        """
        students("Ana")
        connect("S2", "Physics").sync(ROW)
        deck = connect("S1", gid=before)
        bs.create_backup(tmp_path / "b.zip", with_deck=True)
        deck.sync(ROW, ROW_2)
        cm.disconnect_deck(deck.url)
        again = connect("S1", gid=now)
        assert again.sync(ROW, ROW_2).unchanged == 2

        restored = bs.restore_backup(tmp_path / "b.zip")

        # Regression: they stayed, but the spreadsheet got another deck.
        assert (restored.kept_cards, restored.deleted_cards) == (0, 2)
        assert (restored.kept_links, restored.other_links) == (("Biology",), ())
        assert (deck_name(col, again), again.info["sheet_gid"]) == (FIRST, now)
        assert cm.get_disconnected_decks() == {}
        assert again.sync(ROW, ROW_2).created == 2

    def test_all_questions_were_changed_since(self, col, path, add_again, now):
        """Its deck and note types are still the same."""
        then = state(col)
        again = add_again(False, ROW, ROW_2)
        rows = [(*row[0:1], f"new {row[1]}", *row[2:]) for row in (ROW, ROW_2)]
        assert again.sync(*rows).updated == 2

        assert bs.restore_backup(path).kept_cards == 0

        assert state(col) == then
        assert (again.info["sheet_gid"], cm.get_disconnected_decks()) == (now, {})
        assert again.sync(ROW, ROW_2).unchanged == 2

    @pytest.mark.parametrize("is_deleted", [False, True])
    def test_restoring_the_settings(
        self, col, path, add_again, remote_deck, before, now, is_deleted
    ):
        """
        If nothing in Anki tells that it is the same tab, the next synchronization finds it
        out.
        """
        again = add_again(is_deleted, ROW, ROW_2)
        latest, deck_id = state(col), again.deck_id

        restored = bs.restore_settings(path)

        decks.ensure_local_deck(col, again.key, remote_deck(ROW, ROW_2))
        gid = before if is_deleted else now
        assert (again.deck_id, again.info["sheet_gid"]) == (deck_id, gid)
        assert Marks(col).tabs_of("S1").keys() == {f"S1#{gid or ''}"}
        assert restored.kept_links == (() if is_deleted else ("Biology",))
        assert again.sync(ROW, ROW_2).unchanged == 2
        assert state(col) == latest

    def test_the_settings_were_lost_in_between(
        self, web, add_deck, students, folder, tmp_path, before, now
    ):
        """The user goes back to the state before the restore, and to the first link."""

        # Regression: the settings then also knew the tab in the backup, but no notes of it.
        # So with its link, everything started from zero.
        def connect_again(gid):
            for info in cm.get_remote_decks().values():
                cm.disconnect_deck(info["remote_deck_url"])
            return add_deck(tabs.publish(web, "S1", rows("q"), gid=gid)), sync()

        students("Ana")
        cm.set_auto_backup_config(enabled=False)
        assert connect_again(before) == (FIRST, {"created": 12})
        bs.create_backup(tmp_path / "b.zip", with_deck=True)
        # Its decks do not exist any more, because a restore creates them again.
        old = bs.restore_backup(tmp_path / "b.zip").safety_backup
        cm.save_meta(cm.complete_meta({}))
        cm.set_auto_backup_config(enabled=False, directory=str(folder))
        students("Ana")
        assert connect_again(now) == (FIRST, {"unchanged": 12})

        bs.restore_backup(bs.restore_backup(old).safety_backup)

        assert cm.get_disconnected_decks() == {}
        for gid in (before, now):
            assert connect_again(gid) == (FIRST, {"unchanged": 12})

    def test_it_is_another_tab(self, col, path, connect, study, before, now):
        """It has other questions, so it keeps its deck and its notes."""
        row = ("1", "something else", "x", "true", "Ana")
        [info] = cm.get_remote_decks().values()
        area = decks.own_area(col, "S1")
        cm.forget_deck(cm.disconnect_deck(info["remote_deck_url"]))
        anki_ops.remove_decks(col, area)
        other = connect("S1", "Other tab", gid=now)
        other.sync(row)
        study(other.notes()["Ana_1"], interval=99)
        [latest] = state(col)

        restored = bs.restore_backup(path)

        assert restored.kept_cards == 1
        assert len(state(col)) == 3
        assert latest in state(col)
        [deck_key] = cm.get_disconnected_decks()
        assert (deck_key, cm.get_remote_decks()["S1"]["sheet_gid"]) == (
            f"S1#{now or ''}",
            before,
        )


class TestACopyOfTheTab:
    """
    The user has connected a copy of the tab since the backup. It went on with the deck, and
    then it changed.
    """

    @pytest.fixture
    def publish(self, web):
        def publish_tab(gid, questions, students="Ana"):
            return tabs.publish(web, "S1", questions, students, gid=gid)

        return publish_tab

    @pytest.fixture
    def intervals(self, col, study):
        """Studies the new notes, and returns the intervals of all of a deck by row."""

        def study_new(interval, deck=FIRST):
            for note in map(col.get_note, col.find_notes("is:new")):
                study(note, interval)
            notes = map(col.get_note, col.find_notes(f"deck:{deck}"))
            return {int(note["ID"][4:]): note.cards()[0].ivl for note in notes}

        return study_new

    @pytest.fixture
    def connect_again(self, add_deck):
        """Connects another tab instead of the present one, and synchronizes it."""

        def change_link(link):
            [info] = cm.get_remote_decks().values()
            cm.disconnect_deck(info["remote_deck_url"])
            return add_deck(link), sync()

        return change_link

    def test_a_note_type_that_was_deleted(
        self, col, publish, add_deck, connect_again, students, dialogs, tmp_path
    ):
        """
        Its former mark is back. But the link that the user replaced since the backup does
        not tell any more which tab is used.
        """
        cm.set_auto_backup_config(enabled=False)
        students("Ana", "Bia", "Caio", auto_remove_disabled_students=True)
        add_deck(publish("0", rows("q"), "Ana, Bia, Caio"))
        assert sync() == {"created": 36}
        bs.create_backup(tmp_path / "b.zip", with_deck=True)
        first_tab = publish(None, rows("q"), "Ana, Bia, Caio")
        assert connect_again(first_tab) == (FIRST, {"unchanged": 36})
        students("Ana")
        dialogs.answer(True)
        assert sync() == {"unchanged": 12}
        assert (col.note_count(), len(Marks(col).of("S1#"))) == (12, 1)

        bs.restore_backup(tmp_path / "b.zip")

        publish(None, rows("q", 13), "Ana, Bia, Caio")
        assert sync() == {"created": 3, "unchanged": 36}

    @pytest.fixture
    def path(
        self, publish, add_deck, connect_again, students, intervals, tmp_path, gid
    ):
        """A backup from before, with 12 studied cards."""
        students("Ana")
        cm.set_auto_backup_config(enabled=False)
        add_deck(publish(gid, rows("q")))
        assert sync() == {"created": 12}
        intervals(30)
        bs.create_backup(tmp_path / "b.zip", with_deck=True)
        copy = publish("7", rows("q"))
        assert connect_again(copy) == (FIRST, {"unchanged": 12})
        publish("7", {**rows("q"), 1: "corrected 1", 13: "new 13"})
        assert sync() == {"created": 1, "updated": 1, "unchanged": 11}
        intervals(40)
        return tmp_path / "b.zip"

    @pytest.fixture
    def restore(self, path, folder, is_complete, is_lost):
        def restore_backup():
            if is_lost:
                cm.save_meta(cm.complete_meta({}))
                cm.set_auto_backup_config(directory=str(folder))
            restored = (bs.restore_backup if is_complete else bs.restore_settings)(path)
            cm.set_auto_backup_config(enabled=False)
            return restored

        return restore_backup

    @pytest.mark.parametrize("is_lost", [False, True])
    @pytest.mark.parametrize("is_complete", [True, False])
    @pytest.mark.parametrize("gid", [None, "0"])
    def test_it_goes_on(self, restore, intervals, gid, is_complete, is_lost):
        # Regression: the first tab was connected again, but its notes had become those of
        # the copy. So the next synchronization made all of them again.
        restored = restore()

        changes = {"created": 1, "updated": 1, "unchanged": 11}
        assert sync() == (changes if is_complete else {"unchanged": 13})
        assert sync() == {"unchanged": 13}
        then = dict.fromkeys(range(1, 13), 30)
        assert intervals(40) == {**then, 13: 40}
        # If the link in the backup names no tab, and the settings do not know the copy, the
        # marks of the note types tell which one it is.
        is_followed = gid is None and is_lost
        assert restored.kept_links == (() if is_followed else ("Biology",))
        assert restored.other_links == ()
        [info] = cm.get_remote_decks().values()
        assert (info["sheet_gid"], info["followed_gid"]) == (
            (None, "7") if is_followed else ("7", None)
        )

    @pytest.mark.parametrize("is_connected", [False, True])
    @pytest.mark.parametrize(("gid", "is_lost"), [(None, False)])
    @pytest.mark.parametrize("is_complete", [True, False])
    def test_the_link_does_not_tell_which_one_it_was(
        self, publish, connect_again, restore, intervals, is_complete, is_connected
    ):
        """
        The first tab was connected again since, and maybe the copy after that. But the deck
        in the backup is the one that the copy has now.
        """
        first_tab = publish(None, rows("q"))
        assert connect_again(first_tab) == (SECOND, {"created": 12})
        intervals(50, SECOND)
        if is_connected:
            corrected = {**rows("q"), 1: "corrected 1", 13: "new 13"}
            again = connect_again(publish("7", corrected))
            assert again == (FIRST, {"unchanged": 13})

        restored = restore()

        # Regression: another statement said that the link was the one in the backup.
        assert restored.other_links == ()
        assert restored.kept_links == ("Biology",) * is_connected
        assert restored.new_links == ("Biology",) * (not is_connected)
        assert (restored.kept_cards, restored.deleted_cards) == (
            (12, 1) if is_complete else (0, 0)
        )
        changes = {"created": 1, "updated": 1, "unchanged": 11}
        assert sync() == (changes if is_complete else {"unchanged": 13})
        then = dict.fromkeys(range(1, 13), 30)
        assert intervals(40) == {**then, 13: 40}
        assert connect_again(first_tab) == (SECOND, {"unchanged": 12})
        assert intervals(60, SECOND) == dict.fromkeys(range(1, 13), 50)

    @pytest.mark.parametrize(("gid", "is_complete"), [("0", True)])
    @pytest.mark.parametrize("is_lost", [False, True])
    def test_restored_cards_get_the_ids_of_others(
        self, col, path, publish, connect_again, restore, gid
    ):
        """
        The copy has the notes of the backup. So those that come back get other ids. By
        chance, some of these are the ones of notes that they replace, but of other rows.
        """
        assert connect_again(publish(gid, rows("q"))) == (SECOND, {"created": 12})
        *copy, added = sorted(col.find_notes(f"deck:{FIRST}"))
        ids = [note_id + 999 for note_id in copy]
        later = [added + 10_000 + n for n in range(7)]
        replaced = sorted(col.find_notes(f"deck:{SECOND}"))
        for old, new in zip([*replaced, added], [*ids[6:], *later], strict=True):
            col.db.execute("update notes set id = -? where id = ?", new, old)
            col.db.execute(
                "update cards set id = -?1, nid = -?1 where nid = ?2", new, old
            )
        col.db.execute("update notes set id = -id where id < 0")
        col.db.execute("update cards set id = -id, nid = -nid where id < 0")

        restored = restore()

        assert (restored.kept_cards, restored.deleted_cards) == (13, 0)
        assert {*col.find_notes("")} == {*copy, later[-1], *ids}
        assert {col.get_note(i).cards()[0].ivl for i in ids} == {30}
        assert sync() == {"unchanged": 12}

    @pytest.mark.parametrize("is_connected", [False, True])
    @pytest.mark.parametrize(("gid", "is_lost"), [("0", False), ("0", True)])
    @pytest.mark.parametrize("is_complete", [True, False])
    def test_both_have_a_deck(
        self,
        col,
        path,
        publish,
        connect_again,
        restore,
        intervals,
        gid,
        is_complete,
        is_connected,
    ):
        """
        The first tab was connected again since, and maybe the copy after that. The backup is
        only about the first one.
        """
        assert connect_again(publish(gid, rows("q"))) == (SECOND, {"created": 12})
        copy = intervals(50)
        if is_connected:
            corrected = {**rows("q"), 1: "corrected 1", 13: "new 13"}
            again = connect_again(publish("7", corrected))
            assert again == (FIRST, {"unchanged": 13})

        restored = restore()

        assert restored.kept_cards == (13 if is_complete else 0)
        # If both have notes with the same note type now, it must not have a mark.
        assert bool(Marks(col).of("S1#7")) != is_complete
        assert sync() == {"unchanged": 12}
        [info] = cm.get_remote_decks().values()
        assert info["sheet_gid"] == gid
        found = {
            tuple(found.values())
            for name in deck_names(col)
            if name.count("::") == 1 and (found := intervals(50, name))
        }
        first_tab = (30 if is_complete else 50,) * 12
        assert found == {tuple(copy.values()), first_tab}


@pytest.mark.parametrize("is_copy", [True, False])
def test_the_tab_has_a_deck_of_its_own_now(
    col, web, add_deck, students, tmp_path, is_copy
):
    """
    The link in the backup names no tab, but the mark does, because another computer uses the
    one of the tab. Since then, the user has done so here, too, with a new deck, and has put
    another tab in front. If that is a copy, the restored notes only belong to the first
    link. Otherwise, they are those of the tab, and the first one keeps its present notes.
    """

    def disconnect():
        [info] = cm.get_remote_decks().values()
        return cm.disconnect_deck(info["remote_deck_url"])

    students("Ana")
    cm.set_auto_backup_config(enabled=False)
    add_deck(tabs.publish(web, "S1", rows("q")))
    assert sync() == {"created": 12}
    [note_type_id] = Marks(col).of("S1#")
    move_marks(col, [note_type_id], "S1#7")
    bs.create_backup(tmp_path / "b.zip", with_deck=True)
    anki_ops.remove_decks(col, decks.own_area(col, tab := disconnect()))
    cm.forget_deck(tab)
    col.models.remove(note_type_id)
    link = tabs.publish(web, "S1", rows("q"), gid="7")
    add_deck(link)
    assert sync() == {"created": 12}
    disconnect()
    first_tab = rows("q", 13) if is_copy else rows("first tab")
    add_deck(tabs.publish(web, "S1", first_tab))
    assert sync() == {"created": len(first_tab)}

    restored = bs.restore_backup(tmp_path / "b.zip")

    # Regression: the present notes of the first tab were always deleted.
    assert (restored.kept_cards, restored.deleted_cards) == (12, int(is_copy))
    assert restored.separate_decks == ("Biology",) * (not is_copy)
    # A change of the tab only changes its own notes.
    disconnect()
    add_deck(link)
    assert sync() == {"unchanged": 12}
    tabs.publish(web, "S1", rows("q", 10), gid="7")
    assert sync() == {"deleted": 2, "unchanged": 10}
    assert [*cm.get_disconnected_decks()] == ["S1#"]
    of_tab, of_first_tab = (SECOND, FIRST) if is_copy else (FIRST, SECOND)
    assert len(col.find_notes(f"deck:{of_tab}")) == 10
    notes = map(col.get_note, col.find_notes(f"deck:{of_first_tab}"))
    assert {n["QUESTION"] for n in notes} == {
        question for i, question in first_tab.items() if i <= 12
    }


@pytest.mark.parametrize("gid", ["7", ""])
def test_both_tabs_have_other_rows_now(
    col, web, add_deck, students, study_new, intervals, tmp_path, gid
):
    """
    The backup has notes of the first tab, which another computer knows by its number. Since
    then, this tab has got other rows, and another one is the first now.
    """
    students("Ana")
    cm.set_auto_backup_config(enabled=False)

    def connect_instead(questions, gid=None):
        for info in cm.get_remote_decks().values():
            cm.disconnect_deck(info["remote_deck_url"])
        name = add_deck(tabs.publish(web, "S1", questions, gid=gid))
        return name, sync()

    assert connect_instead(rows("before")) == (FIRST, {"created": 12})
    study_new(30)
    [note_type_id] = Marks(col).of("S1#")
    move_marks(col, [note_type_id], f"S1#{gid}")
    bs.create_backup(tmp_path / "b.zip", with_deck=True)
    [info] = cm.get_remote_decks().values()
    tab = cm.disconnect_deck(info["remote_deck_url"])
    anki_ops.remove_decks(col, decks.own_area(col, tab))
    cm.forget_deck(tab)
    col.models.remove(note_type_id)
    assert connect_instead(rows("now"), "7") == (FIRST, {"created": 12})
    study_new(40)
    assert connect_instead(rows("first tab")) == (SECOND, {"created": 12})
    study_new(50)

    restored = bs.restore_backup(tmp_path / "b.zip")

    # Regression: both units of the tab were in one deck, and each row had two notes.
    third = "Sheets2Anki::Biology_3"
    expected = {
        FIRST: dict.fromkeys(rows("before").values(), 30),
        SECOND: dict.fromkeys(rows("first tab").values(), 50),
        third: dict.fromkeys(rows("now").values(), 40),
    }
    assert {name: intervals(name) for name in expected} == expected
    assert restored.kept_cards == 24
    assert connect_instead(rows("now"), "7") == (third, {"unchanged": 12})
    assert {name: intervals(name) for name in expected} == expected


class TestAnotherUnit:
    """
    Each unit has a tab of its own, and the present one comes first. So the link of the
    button "Share" leads to another one now than when the backup was made.
    """

    UNIT_1, UNIT_2 = rows("unit 1"), rows("unit 2")

    @pytest.fixture
    def connect_again(self, web, add_deck):
        """Connects a tab instead of the present one, and returns the name of its deck."""

        def change_link(questions, gid=None):
            cm.disconnect_deck(web.url("S1"))
            return add_deck(tabs.publish(web, "S1", questions, gid=gid))

        return change_link

    @pytest.fixture
    def path(self, col, web, connect, students, study_new, folder, tmp_path, is_old):
        """A backup that was made in the first unit."""
        students("Ana")
        cm.set_auto_backup_config(enabled=False)
        tabs.publish(web, "S1", self.UNIT_1)
        deck = connect("S1")
        assert sync() == {"created": 12}
        study_new(30)
        if is_old:
            deck.as_in_303()
            old_backup(col, tmp_path / "b.zip")
        else:
            bs.create_backup(tmp_path / "b.zip", with_deck=True)
        return tmp_path / "b.zip"

    @pytest.fixture
    def restore(self, col, web, path, add_deck, connect_again, study_new, before):
        """Goes on with the second unit, and then restores the backup."""
        area = decks.own_area(col, "S1")
        note_types = [*map(int, cm.get_remote_decks()["S1"]["note_types"])]
        link = tabs.publish(web, "S1", self.UNIT_2)
        if before == "deck deleted":
            anki_ops.remove_decks(col, area)
        if before == "notes deleted":
            col.remove_notes(col.find_notes(""))
        if before == "disconnected":
            cm.forget_deck(cm.disconnect_deck(link))
            anki_ops.remove_decks(col, area)
            anki_ops.remove_unused_note_types(col, note_types)
            add_deck(link)
        if before == "connected":
            assert connect_again(self.UNIT_1, gid="0") == FIRST
            assert sum(sync().values()) == 12
            assert connect_again(self.UNIT_2) == SECOND
        assert sync() == {"created": 12}
        study_new(40)
        return lambda: bs.restore_backup(path)

    @pytest.mark.parametrize("is_old", [False, True])
    @pytest.mark.parametrize("before", ["deck deleted", "disconnected"])
    def test_both_stay(self, restore, intervals, connect_again):
        """Nothing in Anki tells any more that the user has replaced the first one."""
        # Regression: the cards of the second one were deleted, and nobody said so.
        restored = restore()

        assert (restored.kept_cards, restored.deleted_cards) == (12, 0)
        assert restored.separate_decks == ("Biology",)
        both = dict.fromkeys(self.UNIT_1.values(), 30)
        both |= dict.fromkeys(self.UNIT_2.values(), 40)
        assert intervals() == both
        assert sync() == {"unchanged": 12}
        # The first one goes on with the link of its tab.
        for gid, unit, name in (("0", self.UNIT_1, FIRST), (None, self.UNIT_2, SECOND)):
            assert connect_again(unit, gid) == name
            assert sum(sync().values()) == 12
            assert sync() == {"unchanged": 12}
            assert intervals() == both

    @pytest.mark.parametrize("is_old", [False, True])
    @pytest.mark.parametrize("before", ["deck deleted", "disconnected"])
    def test_the_questions_were_only_reworded(self, web, dialogs, restore, intervals):
        """The window tells how the present notes get the history of those in the backup."""
        assert restore().separate_decks == ("Biology",)

        deck_manager._disconnect(web.url("S1"), delete_local_data=True)
        assert restore().separate_decks == ()

        dialogs.answer(True)
        assert sync() == {"updated": 12}
        assert "Replace Questions?" in dialogs.text
        assert intervals() == dict.fromkeys(self.UNIT_2.values(), 30)

    @pytest.mark.parametrize("is_old", [False, True])
    def test_a_backup_from_another_computer(
        self, web, mw, monkeypatch, path, tmp_path, dialogs, intervals
    ):
        """The user carries backups from one computer to the other, instead of AnkiWeb."""
        there = Collection(str(tmp_path / "there.anki2"))
        with monkeypatch.context() as patch:
            patch.setattr(mw, "col", there)
            patch.setattr(paths, "addon_dir", lambda: str(tmp_path))
            there.decks.id("Mine")
            bs.restore_backup(path)
            tabs.publish(web, "S1", self.UNIT_2)
            dialogs.answer(True)
            assert sync() == {"updated": 12}
            bs.create_backup(path, with_deck=True)
        there.close()

        restored = bs.restore_backup(path)

        # Regression: the notes were there twice, because the deck has another id there.
        assert (restored.kept_cards, restored.deleted_cards) == (0, 0)
        assert restored.separate_decks == ()
        assert intervals() == dict.fromkeys(self.UNIT_2.values(), 30)
        assert sync() == {"unchanged": 12}

    @pytest.mark.parametrize("is_old", [False, True])
    @pytest.mark.parametrize("before", ["notes deleted"])
    def test_in_the_same_deck(self, restore, intervals):
        """The user may want to go back because it was a mistake to replace the first one."""
        restored = restore()

        # Regression: it said that no card was deleted.
        assert (restored.kept_cards, restored.deleted_cards) == (0, 12)
        assert restored.separate_decks == ()
        assert intervals() == dict.fromkeys(self.UNIT_1.values(), 30)

    @pytest.mark.parametrize(("is_old", "before"), [(False, "connected")])
    def test_the_first_one_has_its_own_link(self, restore, intervals):
        """This is the one that the spreadsheet gets."""
        restored = restore()

        # Regression: one statement said that it was as in the backup, and another one that
        # it was not.
        assert restored.new_links == ("Biology",)
        assert (restored.other_links, restored.kept_links) == ((), ())
        [info] = cm.get_remote_decks().values()
        assert (info["sheet_gid"], info["local_deck_name"]) == ("0", FIRST)
        assert restored.kept_cards == 12
        assert len(intervals()) == 24


def test_the_other_computer_is_behind(
    col, web, mw, add_deck, students, intervals, study_new, monkeypatch, tmp_path
):
    """
    The user carries backups from one computer to the other, instead of AnkiWeb. Each has
    made its own notes, and most rows were replaced in between.
    """
    first = rows("unit 1")
    second = {**rows("unit 2"), 1: first[1], 2: first[2]}

    def synchronize(questions):
        students("Ana")
        cm.set_auto_backup_config(enabled=False)
        add_deck(tabs.publish(web, "S1", questions))
        assert sync() == {"created": 12}

    synchronize(second)
    study_new(40)
    there = Collection(str(tmp_path / "there.anki2"))
    with monkeypatch.context() as patch:
        patch.setattr(mw, "col", there)
        patch.setattr(paths, "addon_dir", lambda: str(tmp_path))
        synchronize(first)
        bs.create_backup(tmp_path / "b.zip", with_deck=True)
    there.close()

    restored = bs.restore_backup(tmp_path / "b.zip")

    # Regression: those with other questions were gone, and nobody said so.
    assert (restored.kept_cards, restored.deleted_cards) == (10, 0)
    expected = dict.fromkeys(second.values(), 40) | dict.fromkeys(first.values(), 0)
    assert intervals() == expected


@pytest.mark.parametrize("then, now", [(None, None), (None, "0"), ("0", None)])
def test_both_units_have_a_question_in_common(
    col, web, add_deck, students, intervals, study_new, tmp_path, then, now
):
    """
    The deck of the first unit is gone, the rows of the tab are replaced, and the user adds
    it again, maybe with the other kind of link.
    """
    common = {12: "{{c1::Both}} units"}  # the only note with its note type
    first, second = ({**rows(text), **common} for text in ("unit 1", "unit 2"))

    def publish(questions):
        """Both links lead to the only tab."""
        return {g: tabs.publish(web, "S1", questions, gid=g) for g in (None, "0")}

    def synchronize_new(link, interval):
        add_deck(link)
        assert sync() == {"created": 12}
        study_new(interval)

    students("Ana")
    cm.set_auto_backup_config(enabled=False)
    synchronize_new(publish(first)[then], 30)
    bs.create_backup(tmp_path / "b.zip", with_deck=True)
    anki_ops.remove_decks(col, decks.own_area(col, "S1"))
    cm.disconnect_deck(web.url("S1"))
    synchronize_new(publish(second)[now], 40)

    restored = bs.restore_backup(tmp_path / "b.zip")

    assert (restored.kept_cards, restored.deleted_cards) == (12, 0)
    assert restored.separate_decks == ("Biology",)
    # Regression: the notes of both were in the connected deck, and those of the first unit
    # got the text of later rows. Or those of the second one lost the common question.
    assert intervals(FIRST) == dict.fromkeys(first.values(), 30)
    assert intervals(SECOND) == dict.fromkeys(second.values(), 40)
    assert sync() == {"unchanged": 12}
    publish({**second, 1: "corrected", 13: "new"})
    assert sync() == {"created": 1, "updated": 1, "unchanged": 11}
    assert intervals(FIRST) == dict.fromkeys(first.values(), 30)


@pytest.mark.parametrize("is_disconnected", [False, True])
def test_the_rows_of_the_first_unit_come_back(
    col, web, add_deck, students, intervals, study_new, tmp_path, is_disconnected
):
    """Both are in the same tab, but the user only marks the rows of the present one."""
    first, both = rows("q"), rows("q", 24)
    second = {number: both[number] for number in both.keys() - first.keys()}
    students("Ana")
    cm.set_auto_backup_config(enabled=False)
    add_deck(link := tabs.publish(web, "S1", first))
    assert sync() == {"created": 12}
    study_new(30)
    bs.create_backup(tmp_path / "b.zip", with_deck=True)
    if is_disconnected:
        deck_manager._disconnect(link, delete_local_data=True)
    else:
        anki_ops.remove_decks(col, decks.own_area(col, "S1"))
    tabs.publish(web, "S1", second)
    if is_disconnected:
        add_deck(link)
    assert sync() == {"created": 12}
    study_new(40)
    restored = bs.restore_backup(tmp_path / "b.zip")
    assert restored.separate_decks == ("Biology",)
    assert sync() == {"unchanged": 12}

    tabs.publish(web, "S1", both)

    # Regression: they were created again, next to those with the review history.
    assert sync() == {"unchanged": 24}
    assert intervals(FIRST) == dict.fromkeys(first.values(), 30)
    assert intervals(SECOND) == dict.fromkeys(second.values(), 40)


@pytest.mark.parametrize(("text", "gid"), [("q", "0"), ("other", None)])
def test_several_spreadsheets(
    col, web, add_deck, students, folder, tmp_path, monkeypatch, text, gid
):
    """
    Since the backup, all of them got new decks, and another kind of link or other rows. Each
    attempt to restore them imports the whole package, so one has to find that out for all.
    """
    titles = ("Biology", "Chemistry", "Physics")
    attempts = []

    def connect_all(text, gid=None):
        for title in titles:
            questions = rows(f"{title} {text}")
            add_deck(tabs.publish(web, title, questions, title=title, gid=gid))
        assert sync() == {"created": 36}

    def import_package(*args):
        attempts.append(args)
        return import_next_to(*args)

    students("Ana")
    cm.set_auto_backup_config(enabled=False)
    connect_all("q")
    bs.create_backup(tmp_path / "b.zip", with_deck=True)
    for title in titles:
        area, info = decks.own_area(col, title), cm.get_remote_decks()[title]
        cm.forget_deck(cm.disconnect_deck(web.url(title)))
        anki_ops.remove_decks(col, area)
        anki_ops.remove_unused_note_types(col, info["note_types"])
    connect_all(text, gid)
    monkeypatch.setattr(backup_decks, "import_next_to", import_package)

    restored = bs.restore_backup(tmp_path / "b.zip")

    # Regression: it began again for each of them. With many decks, this took minutes.
    assert len(attempts) == 2
    assert restored.kept_links == (titles if gid else ())
    assert restored.separate_decks == (() if gid else titles)
    assert restored.kept_cards == (0 if gid else 36)
    assert sync() == {"unchanged": 36}
