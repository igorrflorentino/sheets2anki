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
                "remote_decks": {"A": {"remote_deck_name": "Bio", "note_types": None}},
                "user_preferencies": {"x": 1},
                "students": {"student_sync_enabled": True, "enabled_students": ["Ana"]},
            }
        )

        meta = cm.get_meta()
        assert meta["decks"] == {
            "A": {"remote_deck_name": "Bio", "note_types": {}, "is_sync": True}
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

    def test_sync_status(self, deck):
        assert cm.update_deck_sync_status(URL, success=False) is True
        assert cm.get_deck_info(URL)["last_sync"] is None

        assert cm.update_deck_sync_status(URL) is True
        first = cm.get_deck_info(URL)
        assert first["first_sync"] == first["last_sync"] > 0

        assert cm.update_deck_sync_status(URL) is False
        assert cm.get_deck_info(URL)["sync_count"] == 2
        assert cm.get_deck_info(URL)["first_sync"] == first["first_sync"]

    def test_disconnecting_remembers_what_reconnecting_needs(self, deck):
        cm.register_note_types(URL, {5: "Sheets2Anki - Bio - Ana - Basic"})

        cm.disconnect_deck(URL)

        assert cm.get_remote_decks() == {}
        assert cm.get_disconnected_decks() == {
            deck: {
                "local_deck_id": 10,
                "remote_deck_name": "Bio",
                "note_types": {"5": "Sheets2Anki - Bio - Ana - Basic"},
            }
        }
        cm.add_remote_deck(URL, cm.create_deck_info(URL, 10, "x", "Bio"))
        assert cm.get_disconnected_decks() == {}

    def test_disconnecting_can_forget_everything(self, deck):
        cm.disconnect_deck(URL, remember=False)

        assert cm.get_disconnected_decks() == {}

    def test_note_types_are_forgotten_everywhere(self, deck):
        other = URL.replace("SHEET1", "SHEET2")
        cm.add_remote_deck(other, cm.create_deck_info(other, 11, "x", "Chem"))
        for url in (URL, other):
            cm.register_note_types(url, {5: "a", 6: "b"})
        cm.disconnect_deck(other)

        cm.unregister_note_types([5, 7])

        assert cm.get_deck_note_type_ids(URL) == {"6": "b"}
        assert cm.get_disconnected_decks()["SHEET2"]["note_types"] == {"6": "b"}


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
        [(10, 5, (10, 5)), ("20", 0, (20, 1)), ("soon", [], (60, 3)), (-4, 2, (1, 2))],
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

        assert cm.get_auto_backup_directory() == os.path.expanduser("~/my backups")
        assert os.path.isdir(os.path.expanduser("~/my backups"))

    def test_an_impossible_folder_is_not_replaced(self, tmp_path):
        """A backup in a temporary folder is a backup the user will not find."""
        (tmp_path / "file").write_text("")
        cm.set_auto_backup_config(directory=str(tmp_path / "file" / "backups"))

        with pytest.raises(OSError):
            cm.get_auto_backup_directory()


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

    def test_key_of_an_older_version(self):
        cm.update_settings(ai_assistance_api_key="old", ai_assistance_api_keys={})

        config = cm.get_ai_assistance_config()
        assert config["api_key"] == "old"
        assert config["api_keys"] == {"gemini": "old"}

        cm.set_ai_assistance_config(service="claude", api_key="c-key")
        assert cm.get_ai_assistance_config()["api_keys"] == {
            "gemini": "old",
            "claude": "c-key",
        }

    def test_a_key_can_be_deleted(self):
        cm.set_ai_assistance_config(api_key="g-key")
        cm.set_ai_assistance_config(api_key="")

        config = cm.get_ai_assistance_config()
        assert (config["api_key"], config["api_keys"]) == ("", {})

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
