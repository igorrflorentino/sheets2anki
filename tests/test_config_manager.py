"""Settings and connected decks stored in ``meta.json``."""

import json
import os
import pathlib
import unicodedata

import pytest

from src import ai_prompts
from src import config_manager as cm

pytestmark = pytest.mark.unit

ROOT = pathlib.Path(__file__).resolve().parent.parent
URL = "https://docs.google.com/spreadsheets/d/SHEET1/edit?usp=sharing"
# A folder that only another system than this one knows
FOREIGN = "/Users/ana/Backups" if os.name == "nt" else "C:\\Users\\ana\\Backups"


@pytest.fixture
def meta_file(addon_dir):
    """Writes ``meta.json`` directly, as an older version or Anki would."""

    def write(data):
        (addon_dir / "meta.json").write_text(json.dumps(data), encoding="utf-8")

    return write


@pytest.fixture
def deck():
    """A connected deck, without a collection."""
    cm.add_remote_deck(URL, cm.create_deck_info(URL, 10, "Sheets2Anki::Bio", "Bio"))
    return "SHEET1"


class TestDefaults:
    def test_config_json_matches_the_code(self):
        shipped = json.loads((ROOT / "config.json").read_text("utf-8"))

        assert shipped == cm.DEFAULT_CONFIG

    def test_a_new_installation_gets_the_defaults(self):
        assert cm.get_meta() == cm.DEFAULT_CONFIG

    def test_defaults_cannot_be_changed_by_accident(self):
        meta = cm.get_meta()
        meta["students"]["enabled_students"].append("Ana")
        meta["config"]["ai_assistance_api_keys"]["claude"] = "key"
        meta["decks"]["x"] = {}

        assert cm.get_meta() == cm.DEFAULT_CONFIG
        assert cm.DEFAULT_CONFIG["students"]["enabled_students"] == []


class TestOldFiles:
    def test_old_keys_are_converted(self, meta_file):
        meta_file(
            {
                "remote_decks": {
                    "a1b2c3": {"remote_deck_url": URL, "remote_deck_name": "Bio"},
                },
                "user_preferencies": {"x": 1},
                "students": {"student_sync_enabled": True, "enabled_students": ["Ana"]},
            }
        )

        meta = cm.get_meta()
        assert meta["decks"] == {
            "SHEET1": {
                "remote_deck_url": URL,
                "remote_deck_name": "Bio",
                "local_deck_id": None,
                "local_deck_name": "Sheets2Anki::Bio",
                "other_deck_ids": [],
                "sheet_gid": None,
                "followed_gid": None,
                "note_types": {},
                "unclear_notes": {},
                "note_types_checked": False,
                "deletion_declined": False,
                "is_sync": True,
            }
        }
        assert "remote_decks" not in meta
        assert "user_preferencies" not in meta
        assert "student_sync_enabled" not in meta["students"]
        assert cm.get_enabled_students() == ["Ana"]

    def test_missing_and_empty_settings_get_their_default(self, meta_file):
        meta_file({"config": {"deck_options_mode": None, "debug": True}, "decks": []})

        assert cm.get_deck_options_mode() == "shared"
        assert cm.get_meta()["config"]["debug"] is True
        assert cm.get_remote_decks() == {}

    def test_a_deck_that_is_stored_twice(self, meta_file):
        """Once with a key of an old version. The other entry is the one in use."""
        old, new = (
            {"remote_deck_url": URL, "remote_deck_name": name}
            for name in ("old", "new")
        )
        for sections in (
            {"decks": {"a1b2": old, "SHEET1": new}},
            {"decks": {"SHEET1": new, "a1b2": old}},
            {"decks": {"SHEET1": new}, "remote_decks": {"a1b2": old}},
        ):
            meta_file(sections)

            assert cm.get_remote_decks().keys() == {"SHEET1"}
            assert cm.get_deck_remote_name(URL) == "new"

    @pytest.mark.parametrize(
        ("info", "local_deck_id"),
        [
            ({"last_sync": None}, None),
            ({"last_sync": "2026-01-02T03:04:05"}, 10),
            ({}, 10),
            # It lost the time if another deck got a new name in the same synchronization.
            ({"last_sync": None, "note_types": {"5": "Sheets2Anki - Bio"}}, 10),
            # Only this version stores the other decks.
            ({"last_sync": None, "other_deck_ids": []}, 10),
        ],
    )
    def test_a_deck_that_was_never_synchronized(self, meta_file, info, local_deck_id):
        """
        Version 3.0.3 had connected it to the deck with its title. That may have the notes
        of another spreadsheet, which was disconnected and forgotten.
        """
        info = {"remote_deck_url": URL, "local_deck_id": 10, **info}
        meta_file({"decks": {"SHEET1": info}})

        assert cm.get_remote_decks()["SHEET1"]["local_deck_id"] == local_deck_id
        cm.update_deck_info("SHEET1", local_deck_id=11)
        assert cm.get_remote_decks()["SHEET1"]["local_deck_id"] == 11

    @pytest.mark.parametrize("link", [None, "", 5, "https://example.com"])
    def test_a_deck_without_its_link(self, meta_file, link):
        meta_file({"decks": {"SHEET1": {"remote_deck_url": link}}})

        info = cm.get_remote_decks()["SHEET1"]
        assert cm.get_deck_id(info["remote_deck_url"]) == "SHEET1"
        assert info["remote_deck_name"] == "SHEET1"
        assert info["local_deck_name"] == "Sheets2Anki::SHEET1"

    def test_names_that_are_no_text(self, meta_file):
        info = {
            "remote_deck_url": URL,
            "remote_deck_name": 2024,
            "local_deck_name": 2025,
            "note_types": {"7": 8},
        }
        meta_file({"decks": {"SHEET1": info}, "disconnected_decks": {"SHEET2": info}})

        for stored in cm.get_known_decks().values():
            assert stored["remote_deck_name"] == "2024"
            assert stored["local_deck_name"] == "2025"
            assert stored["note_types"] == {"7": "8"}

    @pytest.mark.parametrize("damaged", [None, "x", ["x"], 5])
    def test_damaged_entries_do_not_matter(self, meta_file, damaged):
        # Regression: a single one kept all decks from being synchronized.
        good = {
            "remote_deck_url": URL,
            "local_deck_id": 5,
            "note_types": {"7": "Sheets2Anki - Bio - Ana - Basic", "x": damaged},
            "note_types_checked": damaged,
            "deletion_declined": damaged,
        }
        meta_file(
            {
                "decks": {"SHEET1": good, "SHEET2": damaged},
                "disconnected_decks": {"SHEET3": damaged, "SHEET4": {"note_types": 1}},
                "students": {
                    "enabled_students": ["Ana", damaged],
                    "sync_history": {"Ana": damaged},
                },
                "config": {"auto_backup_max_files": damaged, "ankiweb_sync_mode": "x"},
                "options_groups": {"a": [9, damaged, 1, True], "b": damaged, "c": [1]},
            }
        )

        meta = cm.get_meta()
        assert meta["decks"].keys() == {"SHEET1"}
        assert cm.get_deck_local_id(URL) == 5
        assert list(cm.get_deck_note_type_ids(URL)) == ["7"]
        assert cm.get_deck_info(URL)["note_types_checked"] is False
        assert cm.get_deck_info(URL)["deletion_declined"] is False
        assert meta["disconnected_decks"] == {
            "SHEET4#": {
                "note_types": {},
                "unclear_notes": {},
                "note_types_checked": False,
                "deletion_declined": False,
                "local_deck_id": None,
                "other_deck_ids": [],
                "sheet_gid": None,
                "followed_gid": None,
                "remote_deck_url": "",
                "remote_deck_name": "",
                "local_deck_name": "",
            }
        }
        assert cm.get_options_groups() == {"a": [9, 5] if damaged == 5 else [9]}
        assert "Ana" in cm.get_enabled_students()
        assert cm.get_auto_backup_config()["max_files"] in (50, damaged)
        assert cm.get_ankiweb_sync_mode() == "none"
        cm.update_student_sync_history({"Ana"})
        assert cm.get_students_with_sync_history() == {"Ana"}

    @pytest.mark.parametrize("damaged", [None, "x", 2**63, -1, 1.5, True])
    def test_numbers_that_are_not_ids(self, meta_file, damaged):
        # Regression: Anki refuses such a number, so no deck was synchronized any more.
        info = {
            "remote_deck_url": URL,
            "local_deck_id": damaged,
            "other_deck_ids": [damaged, 5],
            "note_types": {"7": "a", str(2**63): "b", "0": "c"},
            "sync_count": damaged,
        }
        meta_file({"decks": {"SHEET1": info}})

        stored = cm.get_remote_decks()["SHEET1"]
        assert stored["local_deck_id"] is None
        assert stored["other_deck_ids"] == [5]
        assert stored["note_types"] == {"7": "a"}
        assert cm.update_deck_sync_status(URL) is True
        assert type(cm.get_remote_decks()["SHEET1"]["sync_count"]) is int

    @pytest.mark.parametrize("damaged", [None, 5, ["x"], "x"])
    def test_a_damaged_history(self, meta_file, damaged):
        history = {"Ana": {"total_syncs": damaged, "first_sync": damaged}}
        meta_file({"students": {"sync_history": history}})

        cm.update_student_sync_history({"Ana"})

        [entry] = cm.get_global_student_config()["sync_history"].values()
        assert entry["total_syncs"] == (6 if damaged == 5 else 1)

    @pytest.mark.parametrize("damaged", [None, 5, ["x"]])
    def test_a_key_that_is_no_text(self, meta_file, damaged):
        keys = {"gemini": "SECRET", "claude": damaged}
        meta_file({"config": {"ai_assistance_api_keys": keys}})

        assert cm.get_ai_assistance_config()["api_keys"] == {"gemini": "SECRET"}

        meta_file({"config": {"ai_assistance_api_key": damaged}})

        assert type(cm.get_ai_assistance_config()["api_key"]) is str

    def test_keys_of_anki_are_kept(self, meta_file, addon_dir):
        meta_file({"mod": 5, "disabled": False, "config": {"unknown": 1}})
        cm.set_timer_position("hidden")

        stored = json.loads((addon_dir / "meta.json").read_text("utf-8"))
        assert (stored["mod"], stored["disabled"]) == (5, False)
        assert stored["config"]["unknown"] == 1

    def test_damage_is_not_mistaken_for_an_empty_configuration(self, addon_dir):
        (addon_dir / "meta.json").write_text("{damaged", encoding="utf-8")

        with pytest.raises(cm.MetaStoreError):
            cm.get_remote_decks()


class TestConnectedDecks:
    def test_information_of_a_deck(self, deck):
        assert cm.get_deck_id(URL) == deck
        assert cm.get_deck_local_id(URL) == 10
        assert cm.get_deck_local_name(URL) == "Sheets2Anki::Bio"
        assert cm.get_deck_remote_name(URL) == "Bio"
        assert cm.get_active_decks() == cm.get_remote_decks()
        assert not cm.is_deck_disconnected(URL)

    def test_a_link_of_another_kind_finds_the_same_deck(self, deck):
        other = "https://docs.google.com/spreadsheets/u/1/d/SHEET1/view#gid=3"

        assert cm.get_deck_info(other) == cm.get_deck_info(URL)

    def test_an_unknown_deck(self):
        assert cm.get_deck_info(URL) is None
        assert cm.get_deck_local_id(URL) is None
        assert cm.get_deck_local_name(URL) is None
        assert cm.get_deck_remote_name(URL) is None
        assert cm.get_deck_note_type_ids(URL) == {}
        assert cm.is_deck_disconnected(URL)
        assert cm.update_deck_info("SHEET1", is_sync=False) is False
        assert cm.update_deck_sync_status(URL) is False
        cm.register_note_types(URL, {1: "x"})
        cm.disconnect_deck(URL)
        assert cm.get_meta() == cm.DEFAULT_CONFIG

    def test_partial_updates_do_not_undo_each_other(self, deck):
        """A sync used to write back a copy read at its start."""
        cm.register_note_types(URL, {5: "Sheets2Anki - Bio - Ana - Basic"})
        assert cm.update_deck_info(deck, remote_deck_name="Biology")
        cm.update_deck_sync_status(URL)

        info = cm.get_deck_info(URL)
        assert info["note_types"] == {"5": "Sheets2Anki - Bio - Ana - Basic"}
        assert info["remote_deck_name"] == "Biology"
        assert info["sync_count"] == 1

    def test_all_decks_can_be_replaced(self, deck):
        cm.save_remote_decks({})

        assert cm.get_remote_decks() == {}

    def test_sync_status(self, deck, monkeypatch):
        def times():
            info = cm.get_deck_info(URL)
            return info["first_sync"], info["last_sync"], info["sync_count"]

        monkeypatch.setattr(cm.time, "time", lambda: 1000.5)
        assert cm.update_deck_sync_status(URL, success=False) is True
        assert times() == (None, None, 0)

        assert cm.update_deck_sync_status(URL) is True
        assert times() == (1000, 1000, 1)

        monkeypatch.setattr(cm.time, "time", lambda: 2000)
        assert cm.update_deck_sync_status(URL) is False
        assert times() == (1000, 2000, 2)

    def test_every_profile_has_a_deck_of_its_own(self, deck):
        for deck_id in (11, 12, 10):
            cm.update_deck_info(deck, note_types_checked=True)
            cm.link_local_deck(deck, deck_id, f"Deck {deck_id}")
            assert cm.get_deck_info(URL)["note_types_checked"] is False
        cm.update_deck_info(deck, note_types_checked=True)
        cm.link_local_deck(deck, 10, "Deck 10")
        assert cm.get_deck_info(URL)["note_types_checked"] is True

        info = cm.get_deck_info(URL)
        assert (info["local_deck_id"], info["local_deck_name"]) == (10, "Deck 10")
        assert info["other_deck_ids"] == [11, 12]

        # In a backup, there may be none yet.
        cm.set_local_deck(info, None, "Bio")
        cm.set_local_deck(info, 12, "Bio")
        assert info["other_deck_ids"] == [10, 11]

    def test_disconnecting_remembers_what_reconnecting_needs(self, deck):
        cm.register_note_types(URL, {5: "Sheets2Anki - Bio - Ana - Basic"})

        key = cm.disconnect_deck(URL)

        assert cm.get_remote_decks() == {}
        assert cm.get_disconnected_decks() == {
            key: {
                "local_deck_id": 10,
                "local_deck_name": "Sheets2Anki::Bio",
                "other_deck_ids": [],
                "sheet_gid": None,
                "followed_gid": None,
                "remote_deck_url": URL,
                "remote_deck_name": "Bio",
                "note_types": {"5": "Sheets2Anki - Bio - Ana - Basic"},
                "unclear_notes": {},
                "note_types_checked": False,
                "deletion_declined": False,
            }
        }
        cm.add_remote_deck(URL, cm.create_deck_info(URL, 10, "x", "Bio"))
        assert cm.get_disconnected_decks() == {}

    def test_each_tab_is_remembered(self, deck):
        # Regression: only the last one was. Going back to the first one created a new
        # deck, with new notes.
        cm.save_options_groups({deck: [5], "shared": [6]})
        for gid in (None, "0", "7"):
            info = cm.create_deck_info(URL, 10, "x", "Bio")
            cm.add_remote_deck(URL, {**info, "sheet_gid": gid})
            key = cm.disconnect_deck(URL)
            assert key == cm.tab_key(deck, gid)
            assert cm.spreadsheet_of(key) == deck
        assert list(cm.get_known_decks()) == ["SHEET1#", "SHEET1#0", "SHEET1#7"]

        cm.forget_deck("SHEET1#0")
        assert list(cm.get_known_decks()) == ["SHEET1#", "SHEET1#7"]
        assert cm.get_options_groups() == {deck: [5], "shared": [6]}

        cm.add_remote_deck(URL, cm.create_deck_info(URL, 10, "x", "Bio"), "SHEET1#7")
        assert list(cm.get_known_decks()) == [deck]

    def test_a_disconnected_deck_can_be_forgotten(self, deck):
        cm.save_options_groups({deck: [5], "shared": [6]})
        key = cm.disconnect_deck(URL)
        assert cm.disconnect_deck(URL) == key
        assert list(cm.get_disconnected_decks()) == [key]

        cm.forget_deck(key)

        assert cm.get_disconnected_decks() == {}
        assert cm.get_options_groups() == {"shared": [6]}

    @pytest.mark.parametrize(
        "gid, key", [(None, "SHEET1#"), ("0", "SHEET1#0"), ("x", "SHEET1#")]
    )
    def test_the_tab_decides_about_the_key(self, meta_file, gid, key):
        """Whatever the settings say, for example those of a test version."""
        meta_file({"disconnected_decks": {"SHEET1": {"sheet_gid": gid}}})

        assert list(cm.get_disconnected_decks()) == [key]

    def test_a_connected_tab_is_not_disconnected_too(self, meta_file):
        """If the settings say both, only one of the entries would be kept up to date."""
        meta_file(
            {
                "decks": {"SHEET1": {"sheet_gid": "7", "local_deck_id": 10}},
                "disconnected_decks": {
                    f"SHEET1#{gid}": {"sheet_gid": gid} for gid in ("6", "7")
                },
            }
        )

        assert list(cm.get_disconnected_decks()) == ["SHEET1#6"]
        assert cm.get_deck_info(URL)["local_deck_id"] == 10

    def test_a_deck_belongs_to_one_spreadsheet(self, deck):
        # Regression: a restore gave the deck of a spreadsheet to another one, too. Each
        # of them overwrote and deleted the notes of the other.
        cm.link_local_deck(deck, 11, "x")
        cm.disconnect_deck(URL)
        for sheet_id, deck_id in (("SHEET2", 12), ("SHEET3", 13)):
            url = URL.replace("SHEET1", sheet_id)
            cm.add_remote_deck(url, cm.create_deck_info(url, deck_id, "y", "Chem"))

        def known():
            return {
                key: (info["local_deck_id"], info["other_deck_ids"])
                for key, info in cm.get_known_decks().items()
            }

        assert known() == {
            "SHEET1#": (11, [10]),
            "SHEET2": (12, []),
            "SHEET3": (13, []),
        }
        cm.link_local_deck("SHEET2", 10, "y")
        assert known() == {
            "SHEET1#": (11, []),
            "SHEET2": (10, [12]),
            "SHEET3": (13, []),
        }
        cm.link_local_deck("SHEET1#", 13, "x")
        assert known() == {
            "SHEET1#": (13, [11]),
            "SHEET2": (10, [12]),
            "SHEET3": (None, []),
        }

    def test_decks_by_tab(self, deck):
        """The key of a connected deck does not tell which tab it is."""
        cm.disconnect_deck(URL)
        info = cm.create_deck_info(URL, 10, "x", "Bio", sheet_gid="7")
        cm.add_remote_deck(URL, info)
        meta = cm.get_meta()

        assert list(cm.keys_by_tab(meta).items()) == [
            ("SHEET1#", "SHEET1#"),
            ("SHEET1#7", deck),
        ]
        assert cm.decks_by_tab(meta) == {
            "SHEET1#": meta["disconnected_decks"]["SHEET1#"],
            "SHEET1#7": meta["decks"][deck],
        }

    @pytest.mark.parametrize(
        ("gid", "followed", "tab"),
        [
            (None, None, "SHEET1#"),
            ("7", None, "SHEET1#7"),
            (None, "8", "SHEET1#8"),
            ("7", "8", "SHEET1#7"),
        ],
    )
    def test_the_tab_in_use(self, deck, gid, followed, tab):
        """What the link here names comes first. It is the only thing the user has chosen."""
        cm.update_deck_info(deck, sheet_gid=gid, followed_gid=followed)

        assert cm.tab_in_use(deck, cm.get_deck_info(URL)) == tab
        assert cm.tab_of(deck, cm.get_deck_info(URL)) == f"SHEET1#{gid or ''}"

    @pytest.mark.parametrize(
        ("stored", "gid"),
        [(7, "7"), *((x, None) for x in ("", "x", "-1", 1.5, [], {}, True))],
    )
    def test_a_tab_that_is_no_number(self, deck, stored, gid):
        cm.update_deck_info(deck, sheet_gid=stored, followed_gid=stored)

        info = cm.get_deck_info(URL)
        assert (info["sheet_gid"], info["followed_gid"]) == (gid, gid)

    def test_note_types_are_forgotten_everywhere(self, deck):
        other = URL.replace("SHEET1", "SHEET2")
        cm.add_remote_deck(other, cm.create_deck_info(other, 11, "x", "Chem"))
        for url in (URL, other):
            cm.register_note_types(url, {5: "a", 6: "b"}, {"5": [], "6": []})
        cm.disconnect_deck(other)

        cm.unregister_note_types([5, 7])

        for info in (cm.get_deck_info(URL), cm.get_disconnected_decks()["SHEET2#"]):
            assert info["note_types"] == {"6": "b"}
            assert info["unclear_notes"] == {"6": []}

    def test_unclear_notes(self, deck):
        cm.register_note_types(URL, {5: "a", 6: "b"})
        assert cm.get_deck_info(URL)["unclear_notes"] == {}

        damaged = {"5": [3, "x", True, 1], "6": None, "7": [8], "0": [4, None]}
        cm.update_deck_info(deck, unclear_notes=damaged)

        info = cm.get_deck_info(URL)
        assert info["unclear_notes"] == {"5": [3, 1], "6": [], cm.ANY_NOTE_TYPE: [4]}
        assert cm.unclear_notes(info) == {1, 3, 4}
        assert cm.foreign_notes(info) == {4}
        cm.register_note_types(URL, {7: "c"})
        assert cm.get_deck_info(URL)["unclear_notes"] == info["unclear_notes"]


class TestStudents:
    def test_names_are_unique_and_in_one_unicode_form(self):
        decomposed = unicodedata.normalize("NFD", "José")
        cm.save_global_student_config(["José", decomposed, "Ana", "Ana"])

        assert cm.get_enabled_students() == ["José", "Ana"]
        assert cm.get_global_student_config()["available_students"] == ["José", "Ana"]

    def test_only_given_values_change(self):
        cm.save_global_student_config(
            ["Ana"], ["Ana", "Bia"], True, sync_missing_students_notes=False
        )
        cm.save_global_student_config(["Bia"])

        assert cm.get_enabled_students() == ["Bia"]
        assert cm.get_global_student_config()["available_students"] == ["Ana", "Bia"]
        assert cm.is_auto_remove_disabled_students() is True
        assert cm.is_sync_missing_students_notes() is False

    def test_history(self):
        cm.update_student_sync_history(set())
        assert cm.get_students_with_sync_history() == set()

        cm.update_student_sync_history({"Ana", "Bia"})
        cm.update_student_sync_history({"Ana"})
        cm.remove_students_from_sync_history({"Bia", "Unknown"})

        assert cm.get_students_with_sync_history() == {"Ana"}
        # There are two ways to write an accented letter.
        cm.update_student_sync_history({unicodedata.normalize("NFD", "José")})
        assert cm.get_students_with_sync_history() == {"Ana", "José"}
        cm.remove_students_from_sync_history({"José"})
        assert cm.get_students_with_sync_history() == {"Ana"}
        entry = cm.get_global_student_config()["sync_history"]["Ana"]
        assert entry["total_syncs"] == 2
        assert entry["first_sync"] <= entry["last_sync"]


class TestDeckOptions:
    @pytest.mark.parametrize(
        ("mode", "group"),
        [
            ("shared", "Sheets2Anki - Default Options"),
            ("individual", "Sheets2Anki - Bio"),
            ("manual", None),
        ],
    )
    def test_the_mode_decides_the_group(self, deck, mode, group):
        cm.set_deck_options_mode(mode)

        assert cm.get_deck_options_mode() == mode
        assert cm.get_deck_configurations_package_name(URL) == group

    def test_an_invalid_mode_is_refused(self):
        with pytest.raises(ValueError, match="Invalid mode"):
            cm.set_deck_options_mode("other")

    def test_wrong_names_are_corrected(self, deck):
        cm.update_deck_info(deck, local_deck_configurations_package_name="wrong")

        assert cm.ensure_deck_configurations_consistency() == 1
        assert cm.ensure_deck_configurations_consistency() == 0


class TestSettings:
    def test_timer_position(self):
        cm.set_timer_position("top_middle")

        assert cm.get_timer_position() == "top_middle"
        with pytest.raises(ValueError, match="Invalid position"):
            cm.set_timer_position("left")

    def test_ankiweb_mode(self):
        assert cm.get_ankiweb_sync_mode() == "none"
        cm.set_ankiweb_sync_config("sync")

        assert cm.get_ankiweb_sync_mode() == "sync"
        with pytest.raises(ValueError, match="Invalid mode"):
            cm.set_ankiweb_sync_config("disabled")

    @pytest.mark.parametrize(
        ("timeout", "attempts", "expected"),
        [(10, 5, (10, 5)), (20, 0, (20, 1)), ("soon", [], (60, 3)), (-4, 2, (1, 2))],
    )
    def test_download_settings(self, timeout, attempts, expected):
        cm.update_settings(sync_timeout_seconds=timeout, max_sync_retries=attempts)

        assert cm.get_download_settings() == expected


class TestAutomaticBackup:
    def test_settings(self):
        assert cm.set_auto_backup_config(False, "/tmp/x", 7, "complete")
        assert cm.set_auto_backup_config(backup_type="unknown")

        assert cm.get_auto_backup_config() == {
            "enabled": False,
            "directory": "/tmp/x",
            "max_files": 7,
            "type": "simple",
        }
        assert cm.set_auto_backup_config(directory="")
        assert cm.get_auto_backup_config()["directory"] == ""

    def test_a_failure_is_reported(self, read_only):
        assert cm.set_auto_backup_config(enabled=False) is False

    def test_the_default_folder_is_in_documents(self):
        folder = pathlib.Path(cm.get_auto_backup_directory())

        assert folder.is_dir()
        assert folder.parts[-3:] == ("Documents", "Sheets2Anki", "AutoBackups")

    def test_a_chosen_folder(self):
        cm.set_auto_backup_config(directory="~/my backups")

        folder = pathlib.Path.home() / "my backups"
        assert cm.get_auto_backup_directory() == str(folder)
        assert folder.is_dir()

    def test_an_impossible_folder_is_not_replaced(self, tmp_path):
        """A backup in a temporary folder is a backup the user will not find."""
        (tmp_path / "file").write_text("")
        cm.set_auto_backup_config(directory=str(tmp_path / "file" / "backups"))

        with pytest.raises(OSError):
            cm.get_auto_backup_directory()

    @pytest.mark.parametrize("folder", [FOREIGN, "Backups", "~nobody_here/Backups"])
    def test_a_folder_of_another_computer(self, tmp_path, monkeypatch, folder):
        # Regression: it became a folder below the one Anki was started from.
        monkeypatch.chdir(tmp_path)
        cm.set_auto_backup_config(directory=folder)
        before = sorted(tmp_path.iterdir())

        with pytest.raises(OSError, match="not a folder of this computer"):
            cm.get_auto_backup_directory()
        assert sorted(tmp_path.iterdir()) == before


class TestAiAssistance:
    def test_each_service_has_its_own_key(self):
        assert cm.set_ai_assistance_config(service="gemini", api_key="g-key")
        assert cm.set_ai_assistance_config(service="claude", api_key="c-key")

        assert cm.get_ai_assistance_config()["api_key"] == "c-key"
        cm.set_ai_assistance_config(service="gemini")
        assert cm.get_ai_assistance_config()["api_key"] == "g-key"
        # Regression: this used to be the key of another service.
        cm.set_ai_assistance_config(service="openai")
        assert cm.get_ai_assistance_config()["api_key"] == ""

    def test_key_of_an_older_version(self, meta_file):
        old = {
            "ai_assistance_service": "gemini",
            "ai_assistance_api_key": "old",
            "ai_help_api_key": "older",
        }
        meta_file({"config": old})

        config = cm.get_ai_assistance_config()
        assert config["api_key"] == "old"
        assert config["api_keys"] == {"gemini": "old"}
        # Regression: it stayed there, and in the backups, for good.
        assert "older" not in str(cm.get_meta())

        cm.set_ai_assistance_config(service="claude", api_key="c-key")
        assert cm.get_ai_assistance_config()["api_keys"] == {
            "gemini": "old",
            "claude": "c-key",
        }

    def test_a_key_entered_in_an_older_version(self, meta_file):
        """The user went back to it for a while. Its key is the newer one."""
        config = {
            "ai_assistance_service": "gemini",
            "ai_assistance_api_key": "new",
            "ai_assistance_api_keys": {"gemini": "old", "claude": "c-key"},
        }
        meta_file({"config": config})

        assert cm.get_ai_assistance_config()["api_keys"] == {
            "gemini": "new",
            "claude": "c-key",
        }

    def test_a_key_can_be_deleted(self):
        cm.set_ai_assistance_config(api_key="g-key")
        cm.set_ai_assistance_config(api_key="")

        config = cm.get_ai_assistance_config()
        assert (config["api_key"], config["api_keys"]) == ("", {})
        assert cm.get_meta()["config"]["ai_assistance_api_keys"] == {}

    def test_prompts_follow_the_language_until_customized(self):
        cm.set_ai_assistance_config(language="pt_br")
        config = cm.get_ai_assistance_config()
        assert config["prompt"] == ai_prompts.AI_HELP_PROMPTS["pt_br"]
        assert config["prompt_ask"] == ai_prompts.AI_ASK_PROMPTS["pt_br"]
        assert config["prompt_checker"] == ai_prompts.AI_CHECKER_PROMPTS["pt_br"]

        cm.set_ai_assistance_config(prompt="p", prompt_ask="a", prompt_checker="c")
        config = cm.get_ai_assistance_config()
        assert config["prompt"] == "p"
        assert (config["prompt_ask"], config["prompt_checker"]) == ("a", "c")

        cm.set_ai_assistance_config(prompt="", language="unknown")
        assert (
            cm.get_ai_assistance_config()["prompt"]
            == ai_prompts.AI_HELP_PROMPTS["en_us"]
        )

    @pytest.mark.parametrize("language", ai_prompts.AI_CHECKER_PROMPTS)
    def test_default_prompts_of_older_versions(self, language):
        # Regression: the dialog used to store the default prompt as if it were custom.
        # Some of them had mistakes, and all had the indentation of the source code.
        stored = {}
        for setting, prompts in (
            ("ai_help_prompt", ai_prompts.AI_HELP_PROMPTS),
            ("ai_ask_prompt", ai_prompts.AI_ASK_PROMPTS),
            ("ai_checker_prompt", ai_prompts.AI_CHECKER_PROMPTS),
        ):
            text = prompts[language]
            text = text.replace("Verdict<", "Veredict<")
            text = text.replace("need correction.", "need correction.</h2>")
            text = text.replace("A que exemplos", "Que exemplos")
            stored[setting] = "\n".join(f"        {line} " for line in text.split("\n"))
        cm.update_settings(ai_assistance_language="es_la", **stored)

        config = cm.get_ai_assistance_config()

        assert config["prompt"] == ai_prompts.AI_HELP_PROMPTS["es_la"]
        assert config["prompt_ask"] == ai_prompts.AI_ASK_PROMPTS["es_la"]
        assert config["prompt_checker"] == ai_prompts.AI_CHECKER_PROMPTS["es_la"]

    def test_a_custom_prompt_is_never_changed(self):
        prompt = "<h2>Veredict</h2>\n   my own\n"
        cm.set_ai_assistance_config(prompt_checker=prompt)

        assert cm.get_ai_assistance_config()["prompt_checker"] == prompt

    def test_an_unknown_service_is_replaced(self):
        cm.set_ai_assistance_config(True, "other", "model", mobile_enabled=True)

        config = cm.get_ai_assistance_config()
        assert (config["enabled"], config["mobile_enabled"]) == (True, True)
        assert (config["service"], config["model"]) == ("gemini", "model")

    def test_a_failure_is_reported(self, read_only):
        assert cm.set_ai_assistance_config(enabled=True) is False


class TestImageProcessor:
    def test_settings(self):
        assert cm.set_image_processor_config(True, "key", "https://x")
        assert cm.set_image_processor_config(webapp_url="https://y")

        assert cm.get_image_processor_config() == {
            "enabled": True,
            "imgbb_api_key": "key",
            "webapp_url": "https://y",
        }

    @pytest.mark.parametrize("second_switch", [True, False])
    def test_there_used_to_be_a_second_switch(self, second_switch):
        cm.update_settings(
            image_processor_enabled=True, image_processor_auto_process=second_switch
        )

        assert cm.get_image_processor_config()["enabled"] is second_switch
        # Once the user turns the processor on again, the old switch has no say.
        cm.set_image_processor_config(enabled=True)
        assert cm.get_image_processor_config()["enabled"] is True
