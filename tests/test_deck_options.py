"""Options groups (presets) applied to connected decks."""

import pytest
from anki.collection import Collection

from src import config_manager as cm
from src import deck_options
from src import decks
from src.deck_options import apply_automatic_deck_options_system

pytestmark = pytest.mark.integration

SHARED = "Sheets2Anki - Default Options"
ROOT = "Sheets2Anki - Root Options"


@pytest.fixture
def option_of(col):
    """Returns the name of the options group of a deck."""

    def name(deck_name):
        deck = col.decks.by_name(deck_name)
        return col.decks.config_dict_for_deck_id(deck["id"])["name"]

    return name


@pytest.fixture
def synced(col):
    """Makes the collection look synchronized with AnkiWeb."""

    def mark():
        col.db.execute("update col set scm = 0, ls = 1")
        assert not col.schema_changed()

    return mark


def groups(col):
    return {group["name"]: group for group in col.decks.all_config()}


def test_shared_mode(col, connect, option_of):
    deck = connect()
    col.decks.id("Sheets2Anki::Biology::Ana::Topic")
    col.decks.id("Sheets2Anki::My own deck")

    result = apply_automatic_deck_options_system()

    assert result == {
        "success": True,
        "mode": "shared",
        "root_deck_updated": True,
        "remote_decks_updated": 1,
        "cleaned_groups": 0,
        "errors": [],
        "message": "Options applied to 1 deck(s), 0 unused group(s) removed",
    }
    assert option_of("Sheets2Anki::Biology") == SHARED
    assert option_of("Sheets2Anki::Biology::Ana::Topic") == SHARED
    assert option_of("Sheets2Anki") == ROOT
    assert option_of("Sheets2Anki::My own deck") == "Default"
    limits = groups(col)
    assert (limits[SHARED]["new"]["perDay"], limits[SHARED]["rev"]["perDay"]) == (
        20,
        200,
    )
    assert (limits[ROOT]["new"]["perDay"], limits[ROOT]["rev"]["perDay"]) == (30, 150)
    assert limits["Default"]["new"]["perDay"] == 20
    assert deck.deck_id


def test_individual_mode(connect, option_of):
    connect("S1", "One")
    connect("S2", "Two")
    cm.set_deck_options_mode("individual")

    assert apply_automatic_deck_options_system()["remote_decks_updated"] == 2

    assert option_of("Sheets2Anki::One") == "Sheets2Anki - One"
    assert option_of("Sheets2Anki::Two") == "Sheets2Anki - Two"


def test_manual_mode_changes_nothing(col, connect, option_of):
    connect()
    cm.set_deck_options_mode("manual")

    result = apply_automatic_deck_options_system()

    assert result["success"]
    assert "Manual mode" in result["message"]
    assert deck_options.apply_options_to_deck("SHEET1") is False
    assert option_of("Sheets2Anki::Biology") == "Default"
    assert set(groups(col)) == {"Default"}


def test_a_nested_deck_keeps_its_own_options(col, connect, option_of):
    connect("S1", "Outer")
    inner = connect("S2", "Inner")
    col.decks.rename(inner.deck_id, "Sheets2Anki::Outer::Inner")
    cm.set_deck_options_mode("individual")

    apply_automatic_deck_options_system()

    assert option_of("Sheets2Anki::Outer") == "Sheets2Anki - Outer"
    assert option_of("Sheets2Anki::Outer::Inner") == "Sheets2Anki - Inner"


def test_changes_of_the_user_are_kept(col, connect):
    connect()
    apply_automatic_deck_options_system()
    group = groups(col)[SHARED]
    group["new"]["perDay"] = 99
    col.decks.update_config(group)

    apply_automatic_deck_options_system()

    assert groups(col)[SHARED]["new"]["perDay"] == 99


def test_a_group_the_user_renamed_stays_in_use(col, connect, option_of):
    # Regression: the next sync created another group, with the default limits.
    connect()
    apply_automatic_deck_options_system()
    for name, new_name in ((SHARED, "My settings"), (ROOT, "All my decks")):
        group = groups(col)[name]
        group["name"] = new_name
        col.decks.update_config(group)

    assert apply_automatic_deck_options_system()["success"]

    assert set(groups(col)) == {"Default", "My settings", "All my decks"}
    assert option_of("Sheets2Anki::Biology") == "My settings"
    assert option_of("Sheets2Anki") == "All my decks"


def test_a_group_the_user_renamed_in_one_of_two_profiles(
    col, mw, connect, option_of, tmp_path
):
    # Regression: only the group of the last synchronization was known. In the other
    # profile, the next one created another group, with the default limits.
    connect()
    apply_automatic_deck_options_system()
    group = groups(col)[SHARED]
    group["name"] = "My settings"
    col.decks.update_config(group)
    mw.col = Collection(str(tmp_path / "other.anki2"))
    decks.ensure_local_deck(mw.col, "SHEET1")
    apply_automatic_deck_options_system()
    assert set(groups(mw.col)) == {"Default", ROOT, SHARED}
    mw.col.close()

    mw.col = col
    apply_automatic_deck_options_system()

    assert option_of("Sheets2Anki::Biology") == "My settings"
    assert SHARED not in groups(col)


def test_a_new_spreadsheet_with_the_title_of_an_old_one(col, connect, option_of):
    """Each spreadsheet has its own options, also after it was disconnected."""
    cm.set_deck_options_mode("individual")
    old = connect("S1", "Biology")
    apply_automatic_deck_options_system()
    group = groups(col)["Sheets2Anki - Biology"]
    group["new"]["perDay"] = 77
    col.decks.update_config(group)
    cm.disconnect_deck(old.url)

    connect("S2", "Biology")
    apply_automatic_deck_options_system()

    assert option_of("Sheets2Anki::Biology") == "Sheets2Anki - Biology"
    assert option_of("Sheets2Anki::Biology_2") == "Sheets2Anki - Biology_2"
    limits = {name: group["new"]["perDay"] for name, group in groups(col).items()}
    assert limits["Sheets2Anki - Biology"] == 77
    assert limits["Sheets2Anki - Biology_2"] == 20


def test_the_last_of_several_groups_is_in_use(col, connect, option_of):
    """A restored backup may bring one back that the user had deleted."""
    connect()
    ids = [col.decks.add_config(name)["id"] for name in ("First", "Last")]
    cm.save_options_groups({SHARED: ids})

    apply_automatic_deck_options_system()

    assert option_of("Sheets2Anki::Biology") == "Last"


def test_a_group_the_user_deleted_is_created_again(col, connect, option_of):
    connect()
    apply_automatic_deck_options_system()
    col.decks.remove_config(groups(col)[SHARED]["id"])

    apply_automatic_deck_options_system()

    assert option_of("Sheets2Anki::Biology") == SHARED


def test_groups_are_found_by_name_after_an_update(col, connect):
    """Older versions did not store their ids."""
    connect()
    apply_automatic_deck_options_system()
    before = {name: group["id"] for name, group in groups(col).items()}
    cm.save_options_groups({})

    apply_automatic_deck_options_system()

    assert {name: group["id"] for name, group in groups(col).items()} == before
    assert cm.get_options_groups() == {name: [before[name]] for name in (SHARED, ROOT)}


def test_the_root_deck_was_renamed(col, connect, option_of):
    # Regression: every sync created an empty deck "Sheets2Anki" again.
    connect()
    col.decks.rename(col.decks.id_for_name("Sheets2Anki"), "Study")

    result = apply_automatic_deck_options_system()

    assert (result["success"], result["root_deck_updated"]) == (True, False)
    assert option_of("Study::Biology") == SHARED
    assert {deck.name for deck in col.decks.all_names_and_ids()} == {
        "Default",
        "Study",
        "Study::Biology",
    }


def test_filtered_decks_have_no_options(col, connect):
    connect()
    filtered = col.decks.new_filtered("Sheets2Anki::Biology::Cram")

    assert apply_automatic_deck_options_system()["success"]
    assert "conf" not in col.decks.get(filtered)


class TestUnusedGroups:
    def test_are_removed_when_a_one_way_sync_is_due(self, col, connect):
        connect()
        cm.set_deck_options_mode("individual")
        apply_automatic_deck_options_system()
        col.decks.add_config("Sheets2Anki - my own preset")
        cm.set_deck_options_mode("shared")
        assert col.schema_changed()

        assert apply_automatic_deck_options_system()["cleaned_groups"] == 1

        assert set(groups(col)) == {
            "Default",
            ROOT,
            SHARED,
            "Sheets2Anki - my own preset",
        }

    def test_the_name_tells_whose_they_are(self, col, connect):
        """One that the user renamed is theirs, even if no deck uses it any more."""
        cm.set_deck_options_mode("individual")
        for key, title in (("S1", "Biology"), ("S2", "Biology"), ("S3", "Physics")):
            deck = connect(key, title)
            cm.update_deck_info(deck.key, remote_deck_name=title)
        apply_automatic_deck_options_system()
        group = groups(col)["Sheets2Anki - Physics"]
        group["name"] = "My settings"
        col.decks.update_config(group)
        assert "Sheets2Anki - Biology_2" in groups(col)
        cm.set_deck_options_mode("shared")

        assert apply_automatic_deck_options_system()["cleaned_groups"] == 2

        assert set(groups(col)) == {"Default", ROOT, SHARED, "My settings"}

    @pytest.mark.parametrize(
        "mode, name", [("individual", "Sheets2Anki - Physics"), ("shared", SHARED)]
    )
    def test_the_deck_will_be_created_again(self, col, connect, mode, name):
        # Regression: if a deck had been deleted, and only others were synchronized, or
        # nothing could be downloaded, what the user had set for it was lost.
        deck = connect("S1", "Physics")
        cm.set_deck_options_mode(mode)
        apply_automatic_deck_options_system()
        group = groups(col)[name]
        group["new"]["perDay"] = 7
        col.decks.update_config(group)
        col.decks.remove([deck.deck_id])

        assert apply_automatic_deck_options_system()["cleaned_groups"] == 0

        decks.ensure_local_deck(col, deck.key)
        apply_automatic_deck_options_system()
        options = col.decks.config_dict_for_deck_id(deck.deck_id)
        assert (options["name"], options["new"]["perDay"]) == (name, 7)

    def test_never_cause_a_one_way_sync(self, col, connect, synced):
        connect()
        cm.set_deck_options_mode("individual")
        apply_automatic_deck_options_system()
        cm.set_deck_options_mode("shared")
        synced()

        assert apply_automatic_deck_options_system()["cleaned_groups"] == 0

        assert not col.schema_changed()
        assert "Sheets2Anki - Biology" in groups(col)


def test_a_failure_is_reported(col, connect, monkeypatch):
    connect()

    def fail(*_):
        raise RuntimeError("boom")

    monkeypatch.setattr(deck_options, "apply_options_to_deck", fail)

    result = apply_automatic_deck_options_system()

    assert result["success"] is False
    assert result["errors"] == ["Biology: boom"]
    assert result["message"].endswith(", 1 error(s)")


def test_a_deck_that_was_deleted_or_has_no_name(col, connect, option_of):
    """The next synchronization creates the deck again, and gives it its options."""
    deleted, nameless = connect("SHEET1", "Biology"), connect("SHEET2", "Physics")
    col.decks.remove([deleted.deck_id])
    cm.update_deck_info(nameless.key, remote_deck_name=None)

    result = apply_automatic_deck_options_system()

    assert (result["success"], result["remote_decks_updated"]) == (True, 1)
    assert option_of("Sheets2Anki::Physics") == SHARED


def test_without_decks_nothing_is_created(col):
    result = apply_automatic_deck_options_system()

    assert result["success"]
    assert set(groups(col)) == {"Default"}
    assert "Sheets2Anki" not in {d.name for d in col.decks.all_names_and_ids()}


def test_without_a_collection():
    assert apply_automatic_deck_options_system()["message"] == "Anki not available"
    assert deck_options.cleanup_orphaned_deck_option_groups() == 0
    assert deck_options.apply_options_to_deck("SHEET1") is False


def test_an_unknown_deck(col):
    assert deck_options.apply_options_to_deck("SHEET1") is False
