"""The dialog with the settings of the AI buttons."""

import json
import threading
import urllib.error

import pytest
from aqt.qt import QLineEdit
from aqt.qt import QTimer

from src import ai_prompts
from src.compat import DialogAccepted
from src.config_manager import get_ai_assistance_config
from src.config_manager import set_ai_assistance_config
from src.config_manager import update_settings
from src.ui import ai_assistance_config_dialog as module
from src.ui.ai_assistance_config_dialog import AIAssistanceConfigDialog
from src.ui.ai_assistance_config_dialog import show_ai_assistance_config_dialog

pytestmark = pytest.mark.integration


@pytest.fixture
def settings(col):
    """Claude is set up."""
    set_ai_assistance_config(
        enabled=True, service="claude", model="claude-1", api_key="claude-key"
    )


@pytest.fixture
def dialog(settings):
    dialog = AIAssistanceConfigDialog()
    dialog.show()
    yield dialog
    dialog.close()


@pytest.fixture
def models(web):
    """Queues the models of a service."""

    def queue(*names):
        reply = {"data": [{"id": n, "display_name": n.title()} for n in names]}
        web.respond(web.response(json.dumps(reply), "application/json"))

    return queue


def options(combo) -> dict[str, str]:
    return {combo.itemData(i): combo.itemText(i) for i in range(combo.count())}


def templates(col) -> str:
    """Returns the card templates of all note types."""
    return json.dumps([note_type["tmpls"] for note_type in col.models.all()])


# =============================================================================
# SERVICE, KEY AND MODEL
# =============================================================================


def test_stored_settings_are_shown(dialog):
    assert dialog.enable_checkbox.isChecked()
    assert not dialog.mobile_checkbox.isChecked()
    assert dialog.service_buttons["claude"].isChecked()
    assert dialog.language_combo.currentData() == "en_us"
    assert dialog.api_key_input.text() == "claude-key"
    assert options(dialog.model_combo) == {"claude-1": "claude-1"}
    shown = dialog.prompt_edits["prompt_checker"].toPlainText()
    assert shown == ai_prompts.AI_CHECKER_PROMPTS["en_us"]


def test_the_key_is_hidden(dialog, click):
    assert dialog.api_key_input.echoMode() == QLineEdit.EchoMode.Password
    click(dialog, "Show")
    assert dialog.api_key_input.echoMode() == QLineEdit.EchoMode.Normal
    click(dialog, "Hide")
    assert dialog.api_key_input.echoMode() == QLineEdit.EchoMode.Password


def test_every_service_has_its_own_key(dialog, click, web, models):
    # Regression: the key of one service was sent to the others.
    click(dialog, "OpenAI")

    assert dialog.api_key_input.text() == ""
    assert options(dialog.model_combo) == {}

    dialog.api_key_input.setText("openai-key")
    click(dialog, "OpenAI")  # again
    click(dialog, "Claude")
    assert dialog.api_key_input.text() == "claude-key"
    assert options(dialog.model_combo) == {"claude-1": "claude-1"}
    # What was typed is still there.
    click(dialog, "OpenAI")
    assert dialog.api_key_input.text() == "openai-key"

    models("gpt-1")
    click(dialog, "Fetch Models")
    assert web.requests[0].get_header("Authorization") == "Bearer openai-key"


def test_models(dialog, click, models):
    models("claude-2", "claude-1")

    click(dialog, "Fetch Models")

    assert options(dialog.model_combo) == {
        "claude-2": "Claude-2",
        "claude-1": "Claude-1",
    }
    # The choice did not change.
    assert dialog.model_combo.currentData() == "claude-1"
    assert dialog.model_status.text() == "✓ Found 2 models"

    models("claude-3", "claude-2")
    click(dialog, "Fetch Models")
    assert dialog.model_combo.currentData() == "claude-3"


def test_models_need_a_key(dialog, click, web, dialogs):
    dialog.api_key_input.setText("  ")

    click(dialog, "Fetch Models")

    assert "enter your API key first" in dialogs.text
    assert web.requests == []


def test_models_cannot_be_loaded(dialog, click, web, dialogs):
    web.respond(urllib.error.URLError("no route"))

    click(dialog, "Fetch Models")

    assert "Connection error: no route" in dialogs.text
    assert "could not be loaded" in dialog.model_status.text()
    assert dialog.fetch_button.isEnabled()
    assert dialog.model_combo.currentData() == "claude-1"


@pytest.mark.parametrize("change", ["close", "service"])
def test_the_user_does_not_wait_for_the_models(dialog, click, monkeypatch, change):
    # Regression: Anki froze until the service answered.
    answer = threading.Event()
    monkeypatch.setattr(
        module, "get_available_models", lambda *_: answer.wait(20) and [{}]
    )

    def go_on():
        assert not dialog.fetch_button.isEnabled()
        assert dialog.fetch_button.text() == "Loading..."
        if change == "close":
            dialog.reject()
        else:
            click(dialog, "Gemini")

    QTimer.singleShot(50, go_on)
    try:
        click(dialog, "Fetch Models")
    finally:
        answer.set()

    assert dialog.fetch_button.text() == "Fetch Models"
    if change == "service":
        assert options(dialog.model_combo) == {}
        assert "Click 'Fetch Models'" in dialog.model_status.text()


# =============================================================================
# PROMPTS
# =============================================================================


def test_language_changes_the_default_prompts(dialog, dialogs, click):
    dialog.prompt_edits["prompt_ask"].setPlainText("My own {question}")

    dialog.language_combo.setCurrentIndex(dialog.language_combo.findData("pt_br"))

    shown = {k: edit.toPlainText() for k, edit in dialog.prompt_edits.items()}
    assert shown == {
        "prompt": ai_prompts.AI_HELP_PROMPTS["pt_br"],
        "prompt_ask": "My own {question}",
        "prompt_checker": ai_prompts.AI_CHECKER_PROMPTS["pt_br"],
    }

    click(dialog, "Reset to Default")
    shown = dialog.prompt_edits["prompt_ask"].toPlainText()
    assert shown == ai_prompts.AI_ASK_PROMPTS["pt_br"]


def test_default_prompts_are_not_stored(dialog, dialogs, click):
    # Regression: they were, so the prompts kept their language and their mistakes.
    dialog.prompt_edits["prompt_ask"].setPlainText("My own {question}")
    dialog.prompt_edits["prompt_checker"].setPlainText("")

    click(dialog, "Save")
    set_ai_assistance_config(language="es_la")

    config = get_ai_assistance_config()
    assert config["prompt"] == ai_prompts.AI_HELP_PROMPTS["es_la"]
    assert config["prompt_ask"] == "My own {question}"
    assert config["prompt_checker"] == ai_prompts.AI_CHECKER_PROMPTS["es_la"]


# =============================================================================
# SAVING
# =============================================================================


def test_save(col, connect, dialogs, click, mw):
    connect().sync(("1", "Q", "A"))
    assert "ai-help-btn" not in templates(col)

    def fill_in(dialog):
        dialog.show()
        dialog.enable_checkbox.setChecked(True)
        click(dialog, "OpenAI")
        dialog.api_key_input.setText(" openai-key\n")
        dialog.model_combo.addItem("GPT", "gpt-1")
        dialog.language_combo.setCurrentIndex(1)
        click(dialog, "Save")
        return dialog.result()

    dialogs.answer(fill_in)

    assert show_ai_assistance_config_dialog(mw) is True

    config = get_ai_assistance_config()
    assert config["enabled"] and not config["mobile_enabled"]
    assert (config["service"], config["model"]) == ("openai", "gpt-1")
    assert config["api_key"] == "openai-key"
    assert config["language"] == "pt_br"
    assert "AI buttons are now enabled." in dialogs.text
    # Regression: the cards changed only with the next synchronization.
    assert "ai-help-btn" in templates(col)
    assert "openai-key" not in templates(col)
    mw.reset.assert_called_once()


def test_cancel(settings, dialogs):
    assert show_ai_assistance_config_dialog() is False
    assert get_ai_assistance_config()["model"] == "claude-1"


def test_the_keys_of_all_services_are_saved(dialog, dialogs, click):
    # Regression: only the one on the screen was, without a word about the others.
    click(dialog, "OpenAI")
    dialog.api_key_input.setText(" openai-key ")
    click(dialog, "Gemini")
    dialog.api_key_input.setText(" ")
    click(dialog, "Claude")
    dialog.api_key_input.setText("new-key")

    click(dialog, "Save")

    keys = {"claude": "new-key", "openai": "openai-key"}
    assert get_ai_assistance_config()["api_keys"] == keys


def test_a_key_that_stays_in_the_cards(
    col, connect, settings, dialogs, click, monkeypatch
):
    # Regression: the message said that it had been removed.
    set_ai_assistance_config(mobile_enabled=True)
    connect().sync(("1", "Q", "A"))
    dialog = AIAssistanceConfigDialog()
    dialog.mobile_checkbox.setChecked(False)

    def fail(*_, **__):
        raise RuntimeError("boom")

    monkeypatch.setattr(col.models, "update_dict", fail)
    click(dialog, "Save")

    assert "was removed from your cards" not in dialogs.text
    assert "could not be removed from these card types:" in dialogs.text
    assert "Sheets2Anki - Biology - [MISSING_STUDENT] - Basic: Card 1" in dialogs.text


@pytest.mark.parametrize("was_enabled", [True, False])
def test_there_was_no_key_in_the_cards(
    was_enabled, col, connect, settings, dialogs, click
):
    set_ai_assistance_config(enabled=was_enabled)
    connect().sync(("1", "Q", "A"))

    click(AIAssistanceConfigDialog(), "Save")

    assert "Configuration Saved" in dialogs.text
    assert "removed" not in dialogs.text


@pytest.mark.parametrize("enabled", [True, False])
def test_the_key_leaves_the_cards(enabled, col, connect, settings, dialogs, click):
    # Regression: it stayed there until the next synchronization, without a word.
    set_ai_assistance_config(mobile_enabled=True)
    connect().sync(("1", "Q", "A"))
    col.models.copy(next(m for m in col.models.all() if "Sheets2Anki" in m["name"]))
    assert templates(col).count("claude-key") == 2
    dialog = AIAssistanceConfigDialog()
    if enabled:
        dialog.mobile_checkbox.setChecked(False)
    else:
        dialog.enable_checkbox.setChecked(False)

    click(dialog, "Save")

    assert "claude-key" not in templates(col)
    assert "Your API key was removed from your cards" in dialogs.text
    assert "Synchronize with AnkiWeb" in dialogs.text
    # Regression: it only spoke of all cards, but there may be more in other profiles.
    assert "If you use the add-on in other profiles" in dialogs.text


def test_mobile_support(col, connect, dialog, dialogs, click):
    connect().sync(("1", "Q", "A"))
    dialog.mobile_checkbox.setChecked(True)

    click(dialog, "Save")

    assert "claude-key" in templates(col)
    assert "use the buttons on your other devices" in dialogs.text
    assert "contain another API key" not in dialogs.text


def test_a_copy_keeps_the_old_key(col, connect, settings, dialogs, click):
    # Regression: there was not a word about it. The user replaces a key because the old
    # one must not be used any more.
    set_ai_assistance_config(mobile_enabled=True)
    connect().sync(("1", "Q", "A"))
    note_type = next(m for m in col.models.all() if "Sheets2Anki" in m["name"])
    copy = col.models.copy(note_type)
    dialog = AIAssistanceConfigDialog()
    dialog.api_key_input.setText("new-key")

    click(dialog, "Save")

    assert "claude-key" not in json.dumps(col.models.get(note_type["id"]))
    assert "claude-key" in json.dumps(col.models.get(copy["id"]))
    assert "These card types contain another API key:" in dialogs.text
    assert f"{copy['name']}: Card 1" in dialogs.text
    assert f"{note_type['name']}: Card 1" not in dialogs.text


def test_note_types_that_need_a_synchronization(col, connect, dialog, dialogs, click):
    connect().sync(("1", "Q", "A"))
    [note_type] = [m for m in col.models.all() if m["name"].startswith("Sheets2Anki")]
    field = next(f for f in note_type["flds"] if f["name"] == "CAREERS")
    col.models.remove_field(note_type, field)
    col.models.update_dict(note_type)
    col.db.execute("update col set scm = 0, ls = 1")
    assert not col.schema_changed()

    click(dialog, "Save")

    assert "still have the old settings" in dialogs.text
    assert f"{note_type['name']}: lacks CAREERS" in dialogs.text
    # Otherwise AnkiWeb would ask which side to overwrite.
    assert not col.schema_changed()


@pytest.mark.parametrize("missing", ["key", "model"])
def test_incomplete_settings(missing, dialog, dialogs, click):
    if missing == "key":
        dialog.api_key_input.setText(" ")
    else:
        dialog.model_combo.clear()

    click(dialog, "Save")

    assert ("enter an API key" if missing == "key" else "select a model") in (
        dialogs.text
    )
    assert dialog.isVisible()
    # They are fine as long as the buttons are off.
    dialog.enable_checkbox.setChecked(False)
    click(dialog, "Save")
    assert dialog.result() == DialogAccepted


def test_settings_cannot_be_saved(dialog, dialogs, click, read_only):
    # Regression: the dialog said they had been saved.
    click(dialog, "Save")

    assert "Settings Not Saved" in dialogs.text
    assert "AI buttons are now" not in dialogs.text
    assert dialog.isVisible()


def test_key_of_an_older_version(col, click):
    update_settings(ai_assistance_api_key="old-key")
    dialog = AIAssistanceConfigDialog()

    assert dialog.api_key_input.text() == "old-key"
    click(dialog, "Claude")
    assert dialog.api_key_input.text() == ""
    click(dialog, "Gemini")
    assert dialog.api_key_input.text() == "old-key"
