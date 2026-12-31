"""Settings of the buttons AI Help, AI Ask and AI Checker."""

from typing import Any

from ..ai_prompts import AI_ASK_PROMPTS
from ..ai_prompts import AI_CHECKER_PROMPTS
from ..ai_prompts import AI_HELP_PROMPTS
from ..ai_prompts import custom_prompt
from ..ai_prompts import default_prompt
from ..ai_service import AIServiceError
from ..ai_service import get_available_models
from ..background import OperationCancelled
from ..background import run_off_thread
from ..compat import AlignLeft
from ..compat import DialogAccepted
from ..compat import Frame_NoFrame
from ..compat import QButtonGroup
from ..compat import QCheckBox
from ..compat import QDialog
from ..compat import QFrame
from ..compat import QHBoxLayout
from ..compat import QLabel
from ..compat import QLineEdit
from ..compat import QPushButton
from ..compat import QRadioButton
from ..compat import QScrollArea
from ..compat import QTabWidget
from ..compat import QTextEdit
from ..compat import QVBoxLayout
from ..compat import QWidget
from ..compat import mw
from ..compat import safe_exec_dialog
from ..config_manager import AI_SERVICES
from ..config_manager import get_ai_assistance_config
from ..config_manager import set_ai_assistance_config
from ..note_types import card_types_with_api_key
from ..screen_fit import resize_within_screen
from ..styled_messages import StyledMessageBox
from ..theme import base_dialog_qss
from ..theme import get_colors
from ..theme import make_header
from ..theme import primary_button_qss
from ..theme import secondary_button_qss
from .after_saving import apply_to_cards
from .after_saving import show_settings_not_saved
from .scroll_safe import ScrollSafeComboBox
from .secret_input import make_secret_row

_SERVICE_NAMES = {"gemini": "🔮 Gemini", "claude": "🧠 Claude", "openai": "💬 OpenAI"}
_LANGUAGES = {
    "en_us": "🇺🇸 English (US)",
    "pt_br": "🇧🇷 Português (Brasil)",
    "es_la": "🇪🇸 Español (Latinoamérica)",
}
# Setting, button, default prompts, and how to write a prompt of one's own
_CARD_HINT = "Use {card_content} as placeholder for the card content."
_PROMPTS = (
    ("prompt", "🤖 AI Help", AI_HELP_PROMPTS, _CARD_HINT),
    (
        "prompt_ask",
        "💬 AI Ask",
        AI_ASK_PROMPTS,
        "Use {card_content} and {question} as placeholders.",
    ),
    ("prompt_checker", "🔍 AI Checker", AI_CHECKER_PROMPTS, _CARD_HINT),
)
_MOBILE_WARNING = (
    "⚠️ Security warning: phones and AnkiWeb cannot use this add-on, so your API key is "
    "written into the card templates in plain text. They are part of your Anki "
    "collection: the key goes to AnkiWeb, to every device of your account, and into any "
    "deck you export or share. Anyone who can read the cards can use the key, and so can "
    "scripts in your spreadsheets and in the decks of others. Turn this on only if you "
    "accept that, and prefer a key with a low limit that you can replace."
)
_KEY_REMOVED = (
    "Your API key was removed from your cards in this profile of Anki. Synchronize with "
    "AnkiWeb to remove it from there and from your other devices, too. If you use the "
    "add-on in other profiles, synchronize your decks there: until then, their cards "
    "still contain the key.\n\n"
    "Backups, and decks you exported or shared in the meantime, contain it as well: if "
    "anyone else has them, replace it on the website of the service."
)
_KEY_LEFT = (
    "⚠️ Your API key could not be removed from these card types:\n{names}\n\n"
    "Remove it by hand (Tools → Manage Note Types → Cards), or replace the key on the "
    "website of the service."
)
_OTHER_DEVICES = "Synchronize with AnkiWeb to use the buttons on your other devices."
_OTHER_KEY = (
    "⚠️ These card types contain another API key:\n{names}\n\n"
    "The add-on does not change copies you made. Replace the key in them by hand (Tools → "
    "Manage Note Types → Cards)."
)


class AIAssistanceConfigDialog(QDialog):
    """Lets the user choose a service, its key and model, and the prompts."""

    def __init__(self, parent: Any = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Configure AI Assistance")
        self.setMinimumSize(550, 400)
        resize_within_screen(self, 650, 700)
        self.config = get_ai_assistance_config()
        self.colors = get_colors()
        self.setStyleSheet(self._stylesheet() + base_dialog_qss(self.colors))

        # What was typed for each service, so that switching back does not lose it
        self._keys: dict[str, str] = dict(self.config["api_keys"])
        self._shown_service = self.config["service"]

        content = QWidget()
        content.setObjectName("content")
        sections = QVBoxLayout(content)
        sections.setSpacing(15)
        sections.setContentsMargins(10, 10, 10, 10)
        sections.addWidget(
            make_header(
                self.colors,
                "AI Assistance Configuration",
                "Configure settings for the AI Help, AI Ask, and AI Checker buttons.",
            )
        )
        self.enable_checkbox = QCheckBox(
            "Enable AI buttons on cards (Help, Ask, Checker)"
        )
        self.enable_checkbox.setChecked(self.config["enabled"])
        sections.addWidget(self.enable_checkbox)
        for section in (
            self._make_mobile_section(),
            self._make_service_section(),
            self._make_language_section(),
            self._make_key_section(),
            self._make_model_section(),
            self._make_prompt_section(),
        ):
            sections.addWidget(section)

        scroll_area = QScrollArea()
        scroll_area.setWidgetResizable(True)
        scroll_area.setFrameShape(Frame_NoFrame)
        scroll_area.setWidget(content)
        layout = QVBoxLayout(self)
        layout.setSpacing(10)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.addWidget(scroll_area)
        layout.addLayout(self._make_buttons())

    # =========================================================================
    # INTERFACE
    # =========================================================================

    def _stylesheet(self) -> str:
        c = self.colors
        return f"""
            QDialog, QScrollArea, QWidget#content {{ background-color: {c['bg']}; }}
            QLabel, QCheckBox, QRadioButton {{
                color: {c['text']};
                font-size: 12pt;
                spacing: 8px;
            }}
            QCheckBox::indicator, QRadioButton::indicator {{
                width: 18px;
                height: 18px;
            }}
            QFrame#section, QFrame#warning {{
                background-color: {c['card_bg']};
                border: 1px solid {c['border']};
                border-radius: 12px;
            }}
            QFrame#warning {{
                background-color: {c['warning_bg']};
                border-color: {c['accent_warning']};
            }}
            QLabel#title {{ font-size: 13pt; font-weight: bold; }}
            QLabel#hint {{ font-size: 10pt; color: {c['text_secondary']}; }}
            QLabel#warningText {{ font-size: 10pt; }}
            QLineEdit, QComboBox, QTextEdit {{
                background-color: {c['input_bg']};
                color: {c['text']};
                border: 1px solid {c['border']};
                border-radius: 6px;
                padding: 10px;
                font-size: 12pt;
            }}
            QTextEdit {{ font-size: 11pt; }}
            QComboBox::drop-down {{ border: none; padding-right: 10px; }}
            QComboBox QAbstractItemView {{
                background-color: {c['input_bg']};
                color: {c['text']};
                selection-background-color: {c['accent_primary']};
            }}
            QFrame#section QPushButton {{
                background-color: {c['button_bg']};
                color: {c['text']};
                border: 1px solid {c['border']};
                border-radius: 6px;
                padding: 9px 15px;
                font-size: 12pt;
            }}
            QFrame#section QPushButton:hover {{
                background-color: {c['button_hover']};
            }}
            QTabWidget::pane {{
                border: 1px solid {c['border']};
                border-radius: 6px;
                background-color: {c['card_bg']};
            }}
            QTabBar::tab {{
                background-color: {c['button_bg']};
                color: {c['text']};
                padding: 8px 16px;
                border: 1px solid {c['border']};
                border-bottom: none;
                border-top-left-radius: 6px;
                border-top-right-radius: 6px;
                margin-right: 2px;
            }}
            QTabBar::tab:selected {{
                background-color: {c['card_bg']};
                font-weight: bold;
            }}
        """

    def _make_section(self, title: str) -> tuple[QFrame, QVBoxLayout]:
        frame = QFrame()
        frame.setObjectName("section")
        layout = QVBoxLayout(frame)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(12)
        layout.addWidget(self._make_label(title, "title"))
        return frame, layout

    @staticmethod
    def _make_label(text: str, kind: str) -> QLabel:
        label = QLabel(text)
        label.setObjectName(kind)
        label.setWordWrap(True)
        return label

    def _make_mobile_section(self) -> QFrame:
        frame = QFrame()
        frame.setObjectName("warning")
        layout = QVBoxLayout(frame)
        layout.setContentsMargins(16, 12, 16, 12)
        layout.setSpacing(6)
        self.mobile_checkbox = QCheckBox(
            "Enable mobile support (embed API key in cards)"
        )
        self.mobile_checkbox.setChecked(self.config["mobile_enabled"])
        layout.addWidget(self.mobile_checkbox)
        layout.addWidget(self._make_label(_MOBILE_WARNING, "warningText"))
        return frame

    def _make_service_section(self) -> QFrame:
        frame, layout = self._make_section("AI Service")
        row = QHBoxLayout()
        row.setSpacing(15)
        self.service_group = QButtonGroup(self)
        self.service_buttons = {}
        for service in AI_SERVICES:
            button = QRadioButton(_SERVICE_NAMES[service])
            button.setChecked(service == self._shown_service)
            self.service_group.addButton(button)
            self.service_buttons[service] = button
            row.addWidget(button)
        row.addStretch()
        layout.addLayout(row)
        self.service_group.buttonClicked.connect(self._show_service)
        return frame

    def _make_language_section(self) -> QFrame:
        frame, layout = self._make_section("Language")
        self.language_combo = ScrollSafeComboBox()
        for language, name in _LANGUAGES.items():
            self.language_combo.addItem(name, language)
        index = self.language_combo.findData(self.config["language"])
        self.language_combo.setCurrentIndex(max(index, 0))
        self.language_combo.currentIndexChanged.connect(self._translate_prompts)
        layout.addWidget(self.language_combo)
        return frame

    def _make_key_section(self) -> QFrame:
        frame, layout = self._make_section("API Key")
        self.api_key_input = QLineEdit(self.config["api_key"])
        self.api_key_input.setPlaceholderText("Enter your API key...")
        layout.addLayout(make_secret_row(self.api_key_input))
        return frame

    def _make_model_section(self) -> QFrame:
        frame, layout = self._make_section("Model")
        self.model_combo = ScrollSafeComboBox()
        self.fetch_button = QPushButton("Fetch Models")
        self.fetch_button.setStyleSheet(primary_button_qss(self.colors))
        self.fetch_button.clicked.connect(self._fetch_models)
        row = QHBoxLayout()
        row.addWidget(self.model_combo, 1)
        row.addWidget(self.fetch_button)
        layout.addLayout(row)
        self.model_status = self._make_label("", "hint")
        layout.addWidget(self.model_status)
        self._show_stored_model()
        return frame

    def _make_prompt_section(self) -> QFrame:
        frame, layout = self._make_section("Custom Prompts")
        self.prompt_edits: dict[str, QTextEdit] = {}
        tabs = QTabWidget()
        for setting, button, _, hint in _PROMPTS:
            edit = QTextEdit()
            edit.setAcceptRichText(False)
            edit.setPlainText(self.config[setting])
            edit.setMinimumHeight(150)
            self.prompt_edits[setting] = edit
            tab = QWidget()
            tab_layout = QVBoxLayout(tab)
            tab_layout.addWidget(self._make_label(hint, "hint"))
            tab_layout.addWidget(edit, 1)
            tabs.addTab(tab, button)
        layout.addWidget(tabs)
        reset_button = QPushButton("↻ Reset to Default")
        reset_button.clicked.connect(self._reset_prompts)
        layout.addWidget(reset_button, alignment=AlignLeft)
        return frame

    def _make_buttons(self) -> QHBoxLayout:
        cancel_button = QPushButton("Cancel")
        cancel_button.setStyleSheet(secondary_button_qss(self.colors))
        cancel_button.clicked.connect(self.reject)
        self.save_button = QPushButton("✓ Save")
        self.save_button.setStyleSheet(primary_button_qss(self.colors, "success"))
        self.save_button.setDefault(True)
        self.save_button.clicked.connect(self._save)
        row = QHBoxLayout()
        row.setContentsMargins(10, 10, 10, 0)
        row.addStretch()
        row.addWidget(cancel_button)
        row.addWidget(self.save_button)
        return row

    # =========================================================================
    # SERVICE, KEY AND MODEL
    # =========================================================================

    def _service(self) -> str:
        """Returns the selected service."""
        selected = self.service_group.checkedButton()
        return next(s for s, b in self.service_buttons.items() if b is selected)

    def _show_service(self) -> None:
        """Shows the key and the model of the service that was just selected."""
        service = self._service()
        if service == self._shown_service:
            return
        self._keys[self._shown_service] = self.api_key_input.text()
        self._shown_service = service
        self.api_key_input.setText(self._keys.get(service, ""))
        self._show_stored_model()

    def _show_stored_model(self) -> None:
        self.model_combo.clear()
        model = self.config["model"]
        if model and self._service() == self.config["service"]:
            self.model_combo.addItem(model, model)
        self.model_status.setText("Click 'Fetch Models' to see the available models.")

    def _fetch_models(self) -> None:
        """Loads the models the service offers for the key."""
        service = self._service()
        api_key = self.api_key_input.text().strip()
        if not api_key:
            StyledMessageBox.warning(
                self, "API Key Required", "Please enter your API key first."
            )
            return

        self.fetch_button.setEnabled(False)
        self.fetch_button.setText("Loading...")
        self.model_status.setText("Fetching models...")
        try:
            models = run_off_thread(
                get_available_models,
                service,
                api_key,
                is_cancelled=lambda: not self.isVisible() or self._service() != service,
            )
            self._show_models(models)
        except OperationCancelled:
            pass  # The user went on to another service, or closed the dialog.
        except AIServiceError as e:
            self.model_status.setText("✗ The models could not be loaded.")
            StyledMessageBox.critical(self, "Failed to Fetch Models", str(e))
        finally:
            self.fetch_button.setEnabled(True)
            self.fetch_button.setText("Fetch Models")

    def _show_models(self, models: list[dict[str, str]]) -> None:
        selected = self.model_combo.currentData()
        self.model_combo.clear()
        for model in models:
            self.model_combo.addItem(model["name"], model["id"])
        index = self.model_combo.findData(selected)
        self.model_combo.setCurrentIndex(max(index, 0))
        self.model_status.setText(f"✓ Found {len(models)} models")

    # =========================================================================
    # PROMPTS
    # =========================================================================

    def _reset_prompts(self) -> None:
        language = self.language_combo.currentData()
        for setting, _, prompts, _ in _PROMPTS:
            edit = self.prompt_edits[setting]
            edit.setPlainText(default_prompt(prompts, language))

    def _translate_prompts(self) -> None:
        """Changes the language of the prompts that the user did not write."""
        language = self.language_combo.currentData()
        for setting, _, prompts, _ in _PROMPTS:
            edit = self.prompt_edits[setting]
            if not custom_prompt(prompts, edit.toPlainText()):
                edit.setPlainText(default_prompt(prompts, language))

    # =========================================================================
    # SAVING
    # =========================================================================

    def _save(self) -> None:
        enabled = self.enable_checkbox.isChecked()
        api_key = self.api_key_input.text().strip()
        model = self.model_combo.currentData() or ""
        if enabled and not api_key:
            StyledMessageBox.warning(
                self,
                "API Key Required",
                "Please enter an API key to enable AI Assistance.",
            )
            return
        if enabled and not model:
            StyledMessageBox.warning(
                self,
                "Model Required",
                "Please select a model (click 'Fetch Models' first).",
            )
            return

        self._keys[self._service()] = api_key
        # A default prompt is stored as "", so it follows the language and updates.
        prompts = {
            setting: custom_prompt(defaults, self.prompt_edits[setting].toPlainText())
            for setting, _, defaults, _ in _PROMPTS
        }
        mobile_enabled = self.mobile_checkbox.isChecked()
        had_key = bool(card_types_with_api_key(mw.col))
        if not set_ai_assistance_config(
            enabled=enabled,
            service=self._service(),
            model=model,
            api_keys={name: key.strip() for name, key in self._keys.items()},
            mobile_enabled=mobile_enabled,
            language=self.language_combo.currentData(),
            **prompts,
        ):
            show_settings_not_saved(self)
            return

        def get_hint() -> str:
            if enabled and mobile_enabled:
                others = card_types_with_api_key(mw.col, other_than=api_key)
                hint = _OTHER_KEY.format(names="\n".join(others)) if others else ""
                return f"{_OTHER_DEVICES}\n\n{hint}".strip()
            left = card_types_with_api_key(mw.col)
            if left:
                return _KEY_LEFT.format(names="\n".join(left))
            return _KEY_REMOVED if had_key else ""

        apply_to_cards(
            self,
            "AI Assistance Configuration Saved",
            f"AI buttons are now {'enabled' if enabled else 'disabled'}.",
            get_hint,
        )
        self.accept()


def show_ai_assistance_config_dialog(parent: Any = None) -> bool:
    """Shows the dialog. Returns whether the user saved the settings."""
    return safe_exec_dialog(AIAssistanceConfigDialog(parent)) == DialogAccepted
