"""Restoring a backup from before a spreadsheet went on with another link, or another tab."""

import pytest

from src import anki_ops
from src import backup_system as bs
from src import config_manager as cm
from src import decks
from src.note_type_marks import Marks
from src.note_type_marks import move_marks
from tests import tabs
from tests.backups import ROW
from tests.backups import ROW_2
from tests.backups import ROW_3
from tests.backups import deck_name
from tests.backups import deck_names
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

        assert restored.kept_links == ("Biology",)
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


def test_the_tab_has_a_deck_of_its_own_now(col, web, add_deck, students, tmp_path):
    """
    The link in the backup names no tab, but the mark does, because another computer uses the
    one of the tab. Since then, the user has done so here, too, with a new deck, and has put
    another tab in front. So the restored notes only belong to the first link.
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
    add_deck(tabs.publish(web, "S1", rows("first tab")))
    assert sync() == {"created": 12}

    assert bs.restore_backup(tmp_path / "b.zip").kept_cards == 12

    # Both have the same content. But a change of the tab only changes its own notes.
    disconnect()
    add_deck(link)
    assert sync() == {"unchanged": 12}
    tabs.publish(web, "S1", rows("q", 10), gid="7")
    assert sync() == {"deleted": 2, "unchanged": 10}
    assert [*cm.get_disconnected_decks()] == ["S1#"]
    assert len(col.find_notes(f"deck:{FIRST}")) == 12
