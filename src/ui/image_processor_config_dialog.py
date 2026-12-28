"""Settings of the Image Processor, and instructions to install its script."""

import re
from collections.abc import Callable
from typing import Any

from ..background import OperationCancelled
from ..background import run_off_thread
from ..compat import AlignLeft
from ..compat import DialogAccepted
from ..compat import Frame_NoFrame
from ..compat import QCheckBox
from ..compat import QDialog
from ..compat import QGroupBox
from ..compat import QHBoxLayout
from ..compat import QLabel
from ..compat import QLineEdit
from ..compat import QPushButton
from ..compat import QScrollArea
from ..compat import QVBoxLayout
from ..compat import QWidget
from ..compat import TextFormat_PlainText
from ..compat import copy_text
from ..compat import mw
from ..compat import safe_exec_dialog
from ..config_manager import get_image_processor_config
from ..config_manager import set_image_processor_config
from ..image_processor import ImageProcessorError
from ..image_processor import check_imgbb_key
from ..image_processor import check_web_app
from ..image_processor_script import script_for
from ..screen_fit import resize_within_screen
from ..styled_messages import StyledMessageBox
from ..theme import base_dialog_qss
from ..theme import get_colors
from ..theme import make_header
from ..theme import primary_button_qss
from ..theme import secondary_button_qss
from .after_saving import show_settings_not_saved
from .secret_input import make_secret_row

_WEB_APP_URL = re.compile(r"https://script\.google\.com/[\w./-]+/exec", re.ASCII)
_KEY_HELP = (
    "Get your free API key at <a href='https://api.imgbb.com'>api.imgbb.com</a>. Everybody "
    "who knows the link of an image on ImgBB can open it."
)
_INSTALLATION = (
    "<ol style='margin-left: -20px;'>"
    "<li>Enter your ImgBB API key above, then copy the script.</li>"
    "<li>Go to <a href='https://script.google.com'>script.google.com</a> → New project → "
    "replace the code with the script → Save.</li>"
    "<li>Deploy → New deployment → Web app → Execute as: Me → Who has access: Anyone → "
    "Deploy.</li>"
    "<li>Copy the Web App URL and paste it below.</li>"
    "</ol>"
    "To update the script, paste it over the old one, then: Deploy → Manage deployments → "
    "Edit → Version: New version → Deploy."
)
_TEST_HELP = "Checks the API key and the Web App."


class ImageProcessorConfigDialog(QDialog):
    """Lets the user set up and test the upload of images."""

    def __init__(self, parent: Any = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Configure Image Processor")
        self.setMinimumSize(700, 400)
        resize_within_screen(self, 750, 700)
        self.colors = get_colors()
        self.setStyleSheet(self._stylesheet() + base_dialog_qss(self.colors))
        config = get_image_processor_config()

        content = QWidget()
        content.setObjectName("content")
        sections = QVBoxLayout(content)
        sections.setSpacing(15)
        sections.setContentsMargins(10, 10, 10, 10)
        sections.addWidget(
            make_header(
                self.colors,
                "Automatic Image Processing",
                "Before each synchronization, the images in the 'IMAGE' column of your "
                "spreadsheets are uploaded to ImgBB, and their links are written into the "
                "'HTML IMAGE' column.",
            )
        )
        self.enable_checkbox = QCheckBox("Enable automatic image processing")
        self.enable_checkbox.setChecked(config["enabled"])
        sections.addWidget(self.enable_checkbox)
        sections.addWidget(self._make_key_section(config["imgbb_api_key"]))
        sections.addWidget(self._make_script_section(config["webapp_url"]))
        sections.addWidget(self._make_test_section())
        sections.addStretch()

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
            QLabel {{ color: {c['text']}; font-size: 12pt; }}
            QCheckBox {{
                color: {c['text']};
                background-color: {c['card_bg']};
                border: 1px solid {c['border']};
                border-radius: 8px;
                padding: 12px;
                spacing: 8px;
                font-size: 13pt;
                font-weight: bold;
            }}
            QCheckBox::indicator {{ width: 18px; height: 18px; }}
            QLineEdit {{
                background-color: {c['input_bg']};
                color: {c['text']};
                border: 1px solid {c['border']};
                border-radius: 6px;
                padding: 8px 12px;
                font-size: 12pt;
            }}
            QLineEdit:focus {{ border-color: {c['accent_primary']}; }}
            QGroupBox QPushButton {{
                background-color: {c['button_bg']};
                color: {c['text']};
                border: 1px solid {c['border']};
                border-radius: 6px;
                padding: 8px 12px;
                font-size: 12pt;
            }}
            QGroupBox QPushButton:hover {{ background-color: {c['button_hover']}; }}
        """

    def _make_text(self, html: str) -> QLabel:
        accent = self.colors["accent_primary"]
        label = QLabel(html.replace("<a ", f"<a style='color: {accent};' "))
        label.setWordWrap(True)
        label.setOpenExternalLinks(True)
        return label

    def _make_action(self, text: str, function: Callable[[], None]) -> QPushButton:
        button = QPushButton(text)
        button.setStyleSheet(primary_button_qss(self.colors))
        button.clicked.connect(lambda _: function())
        return button

    def _make_key_section(self, key: str) -> QGroupBox:
        self.key_input = QLineEdit(key)
        self.key_input.setPlaceholderText("Enter your ImgBB API key...")
        section = QGroupBox("ImgBB API Key")
        layout = QVBoxLayout(section)
        layout.setSpacing(10)
        layout.addWidget(self._make_text(_KEY_HELP))
        layout.addLayout(make_secret_row(self.key_input))
        return section

    def _make_script_section(self, url: str) -> QGroupBox:
        self.url_input = QLineEdit(url)
        self.url_input.setPlaceholderText("https://script.google.com/macros/s/.../exec")
        section = QGroupBox("Google Apps Script (once for all your spreadsheets)")
        layout = QVBoxLayout(section)
        layout.setSpacing(10)
        layout.addWidget(self._make_text(_INSTALLATION))
        layout.addWidget(
            self._make_action("Copy Script to Clipboard", self._copy_script)
        )
        layout.addWidget(self._make_text("<b>Web App URL</b>"))
        layout.addWidget(self.url_input)
        return section

    def _make_test_section(self) -> QGroupBox:
        self.test_button = self._make_action("Test Configuration", self._test)
        self.test_result = QLabel(_TEST_HELP)
        self.test_result.setTextFormat(TextFormat_PlainText)
        self.test_result.setWordWrap(True)
        for field in (self.key_input, self.url_input):
            # The result is only valid for what was tested.
            field.textChanged.connect(lambda _: self.test_result.setText(_TEST_HELP))
        section = QGroupBox("Test")
        layout = QVBoxLayout(section)
        layout.setSpacing(10)
        layout.addWidget(self.test_button, alignment=AlignLeft)
        layout.addWidget(self.test_result)
        return section

    def _make_buttons(self) -> QHBoxLayout:
        cancel_button = QPushButton("Cancel")
        cancel_button.setStyleSheet(secondary_button_qss(self.colors))
        cancel_button.clicked.connect(self.reject)
        save_button = QPushButton("✓ Save")
        save_button.setStyleSheet(primary_button_qss(self.colors, "success"))
        save_button.setDefault(True)
        save_button.clicked.connect(lambda _: self._save())
        row = QHBoxLayout()
        row.setContentsMargins(10, 10, 10, 0)
        row.addStretch()
        row.addWidget(cancel_button)
        row.addWidget(save_button)
        return row

    # =========================================================================
    # SCRIPT
    # =========================================================================

    def _entered(self) -> tuple[str, str]:
        """Returns the key and the URL."""
        return self.key_input.text().strip(), self.url_input.text().strip()

    def _copy_script(self) -> None:
        key, _ = self._entered()
        if not key:
            StyledMessageBox.warning(
                self,
                "ImgBB API Key Required",
                "Please enter your ImgBB API key first. The script only answers requests "
                "with this key, so that nobody else can use it.",
            )
            return
        copy_text(script_for(key))
        StyledMessageBox.success(
            self,
            "Script Copied!",
            "The Google Apps Script has been copied to your clipboard.",
            "Go to script.google.com to paste it. This window stays open.\n\n"
            "If you change the ImgBB API key later, copy the script again.",
        )

    # =========================================================================
    # TEST
    # =========================================================================

    def _test(self) -> None:
        self.test_button.setEnabled(False)
        self.test_result.clear()
        try:
            self._run_test(*self._entered())
        except OperationCancelled:
            pass  # The user closed the dialog, or changed what is being tested.
        except ImageProcessorError as e:
            self._report(f"❌ {e}")
        finally:
            self.test_button.setEnabled(True)

    def _run_test(self, key: str, url: str) -> None:
        if not key or not url:
            raise ImageProcessorError(
                "Enter the ImgBB API key and the Web App URL first."
            )
        self._check("ImgBB API key", check_imgbb_key, key)
        self._report("✓ The ImgBB API key is valid.")
        is_current = self._check("Web App", check_web_app, url, key)
        self._report("✓ The Web App answers.")
        if is_current:
            self._report("✅ Everything works. You can save the settings.")
        else:
            self._report(
                "⚠️ Another version of the script is installed. Copy the script and "
                "update it as described above."
            )

    def _check(self, what: str, function: Callable[..., Any], *args: str) -> Any:
        self._report(f"Checking the {what}...")
        tested = self._entered()
        return run_off_thread(
            function,
            *args,
            is_cancelled=lambda: not self.isVisible() or self._entered() != tested,
        )

    def _report(self, line: str) -> None:
        """Shows a line. It replaces the one that said what was being checked."""
        lines = self.test_result.text().splitlines()
        if lines and lines[-1].startswith("Checking"):
            lines.pop()
        self.test_result.setText("\n".join([*lines, line]))

    # =========================================================================
    # SAVING
    # =========================================================================

    def _save(self) -> None:
        enabled = self.enable_checkbox.isChecked()
        key, url = self._entered()
        problem = ""
        if enabled and not key:
            problem = "The ImgBB API key is missing."
        elif enabled and not _WEB_APP_URL.fullmatch(url):
            problem = (
                "The Web App URL is missing or incomplete. It looks like this:\n"
                "https://script.google.com/macros/s/.../exec"
            )
        if problem:
            StyledMessageBox.warning(self, "Missing Configuration", problem)
            return
        if not set_image_processor_config(enabled, key, url):
            show_settings_not_saved(self)
            return
        StyledMessageBox.success(
            self,
            "Configuration Saved",
            (
                "Images are now processed before each synchronization."
                if enabled
                else "Images are no longer processed."
            ),
        )
        self.accept()


def show_image_processor_config() -> bool:
    """Shows the dialog. Returns whether the user saved the settings."""
    return safe_exec_dialog(ImageProcessorConfigDialog(mw)) == DialogAccepted
