"""
Modern Backup & Restore Dialog for Sheets2Anki.

This module provides a comprehensive dialog for managing backups with:
- Simple backup (configuration only)
- Complete backup (configuration + deck data)
- Restore functionality
- Auto-backup configuration
"""

import html
import os
import traceback
from collections.abc import Callable
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from .. import backup_system
from ..ankiweb_sync import one_way_sync_notice
from ..ankiweb_sync import one_way_sync_warning
from ..background import wait_until_painted
from ..compat import APPLICATION_MODAL
from ..compat import QButtonGroup
from ..compat import QCheckBox
from ..compat import QDialog
from ..compat import QFileDialog
from ..compat import QFrame
from ..compat import QHBoxLayout
from ..compat import QLabel
from ..compat import QLineEdit
from ..compat import QProgressDialog
from ..compat import QPushButton
from ..compat import QRadioButton
from ..compat import QScrollArea
from ..compat import QVBoxLayout
from ..compat import QWidget
from ..compat import ScrollBarAlwaysOff
from ..compat import TextFormat_RichText
from ..compat import mw
from ..compat import safe_exec_dialog
from ..config_manager import get_auto_backup_config
from ..config_manager import get_auto_backup_directory
from ..config_manager import set_auto_backup_config
from ..debug import add_debug_message
from ..note_types import card_types_with_api_key
from ..screen_fit import breakable
from ..screen_fit import resize_within_screen
from ..styled_messages import StyledMessageBox
from ..theme import base_dialog_qss
from ..theme import get_colors
from ..theme import make_header
from ..theme import primary_button_qss
from ..theme import secondary_button_qss
from .after_saving import describe_old_design
from .scroll_safe import ScrollSafeSpinBox


class BackupDialog(QDialog):
    """
    Modern dialog for managing backups (create, restore, and auto-backup configuration).
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Backup & Restore - Sheets2Anki")
        self.setMinimumSize(700, 400)
        resize_within_screen(self, 750, 800)

        self._setup_colors()
        self._setup_ui()
        self._apply_styles()
        self.setStyleSheet(self.styleSheet() + base_dialog_qss(self.colors))
        self._load_current_settings()

    def _setup_colors(self):
        """Sets up color scheme based on theme."""
        self.colors = get_colors()

    def _apply_styles(self):
        """Applies the main stylesheet."""
        self.setStyleSheet(f"""
            QDialog {{
                background-color: {self.colors['bg']};
                color: {self.colors['text']};
            }}
            QScrollArea {{
                border: none;
                background-color: transparent;
            }}
            QScrollArea > QWidget > QWidget {{
                background-color: transparent;
            }}
        """)

    def _setup_ui(self):
        """Sets up the dialog interface."""
        main_layout = QVBoxLayout()
        main_layout.setSpacing(0)
        main_layout.setContentsMargins(0, 0, 0, 0)

        # Scrollable content area
        scroll_area = QScrollArea()
        scroll_area.setWidgetResizable(True)
        scroll_area.setHorizontalScrollBarPolicy(ScrollBarAlwaysOff)

        scroll_widget = QWidget()
        layout = QVBoxLayout(scroll_widget)
        layout.setSpacing(15)
        layout.setContentsMargins(20, 20, 20, 20)

        # Header section
        layout.addWidget(self._create_header())

        # Manual Backup Section
        layout.addWidget(self._create_manual_backup_section())

        # Restore Section
        layout.addWidget(self._create_restore_section())

        # Backup Directory Section (shared by all backup features)
        layout.addWidget(self._create_backup_directory_section())

        # Auto-Backup Configuration Section
        layout.addWidget(self._create_auto_backup_section())

        # Backup Info Section
        layout.addWidget(self._create_backup_info_section())

        layout.addStretch()

        scroll_area.setWidget(scroll_widget)
        main_layout.addWidget(scroll_area)

        # Bottom buttons
        main_layout.addWidget(self._create_bottom_buttons())

        self.setLayout(main_layout)
        # Otherwise Enter in a field would press the first button, and create a backup.
        # Qt only keeps to a default button that is in the window already.
        self.save_button.setDefault(True)

    def _create_header(self):
        """Creates the header section with gradient background."""
        return make_header(
            self.colors,
            "Backup & Restore",
            "Protect your data by creating backups of your Sheets2Anki configuration and decks. Enable automatic backups to run before each synchronization.",
        )

    def _create_manual_backup_section(self):
        """Creates the manual backup section."""
        section = self._create_section_frame(
            "Manual Backup", "Create a backup of your data now"
        )
        layout = section.layout()

        # Backup type cards
        cards_layout = QHBoxLayout()
        cards_layout.setSpacing(15)

        # Simple backup card
        simple_card = self._create_action_card(
            "Simple Backup",
            "Configuration files only",
            "Backs up your addon settings, remote deck links, and student configurations. "
            "Perfect for restoring after reinstalling the addon.",
            self.colors["accent_primary"],
            self._create_simple_backup,
        )
        cards_layout.addWidget(simple_card)

        # Complete backup card
        complete_card = self._create_action_card(
            "Complete Backup",
            "Configuration + Deck Data",
            "Backs up everything including your Sheets2Anki deck with all cards, those "
            "you moved to other decks, scheduling data, and media files.",
            self.colors["accent_success"],
            self._create_complete_backup,
        )
        cards_layout.addWidget(complete_card)

        layout.addLayout(cards_layout)
        return section

    def _create_restore_section(self):
        """Creates the restore section."""
        section = self._create_section_frame(
            "Restore Backup", "Recover from a previous backup"
        )
        layout = section.layout()

        # Restore type cards
        cards_layout = QHBoxLayout()
        cards_layout.setSpacing(15)

        # Restore config only
        config_card = self._create_action_card(
            "Restore Settings",
            "Configuration only",
            "Restores addon settings and remote deck links without modifying "
            "your Anki data. Creates a safety backup first.",
            self.colors["accent_warning"],
            self._restore_config_backup,
        )
        cards_layout.addWidget(config_card)

        # Full restore
        full_card = self._create_action_card(
            "Full Restore",
            "Complete data restore",
            "Restores everything including deck data. This will replace "
            "your current Sheets2Anki deck. Creates a safety backup first.",
            self.colors["accent_danger"],
            self._restore_full_backup,
        )
        cards_layout.addWidget(full_card)

        layout.addLayout(cards_layout)

        # Warning message
        warning_frame = QFrame()
        warning_frame.setObjectName("warningFrame")
        warning_frame.setStyleSheet(f"""
            QFrame#warningFrame {{
                background-color: {self.colors['warning_light']};
                border-left: 3px solid {self.colors['accent_warning']};
                border-radius: 4px;
                padding: 10px;
            }}
        """)
        warning_layout = QHBoxLayout(warning_frame)
        warning_label = QLabel(
            "⚠️ <b>Important:</b> Before any restore operation, a safety backup of your current "
            "state will be automatically created to prevent data loss."
        )
        warning_label.setStyleSheet(f"color: {self.colors['text']}; font-size: 12pt;")
        warning_label.setWordWrap(True)
        warning_layout.addWidget(warning_label)
        layout.addWidget(warning_frame)

        return section

    def _create_backup_directory_section(self):
        """Creates the backup directory configuration section."""
        section = self._create_section_frame(
            "Backup Directory",
            "Where backups are saved and searched for in Backup Status",
        )
        layout = section.layout()

        # Directory selection
        dir_frame = QFrame()
        dir_frame.setObjectName("dirFrame")
        dir_frame.setStyleSheet(f"""
            QFrame#dirFrame {{
                background-color: {self.colors['input_bg']};
                border-radius: 8px;
                padding: 10px;
            }}
        """)
        dir_layout = QVBoxLayout(dir_frame)
        dir_layout.setSpacing(8)

        dir_label = QLabel(
            "All backups (manual, automatic, and safety) will be saved to this directory:"
        )
        dir_label.setStyleSheet(
            f"font-size: 12pt; color: {self.colors['text_secondary']};"
        )
        dir_label.setWordWrap(True)
        dir_layout.addWidget(dir_label)

        dir_input_layout = QHBoxLayout()
        dir_input_layout.setSpacing(10)

        self.dir_input = QLineEdit()
        self.dir_input.setPlaceholderText("Default: Documents/Sheets2Anki/AutoBackups")
        self.dir_input.setStyleSheet(f"""
            QLineEdit {{
                background-color: {self.colors['card_bg']};
                border: none;
                border-bottom: 2px solid {self.colors['border']};
                border-radius: 0px;
                padding: 10px 12px;
                font-size: 12pt;
                color: {self.colors['text']};
            }}
            QLineEdit:focus {{
                border-bottom: 2px solid {self.colors['accent_primary']};
            }}
        """)
        dir_input_layout.addWidget(self.dir_input)

        browse_btn = QPushButton("Browse...")
        browse_btn.setStyleSheet(f"""
            QPushButton {{
                background-color: {self.colors['button_bg']};
                color: {self.colors['text']};
                border: none;
                border-radius: 6px;
                padding: 10px 20px;
                font-size: 12pt;
            }}
            QPushButton:hover {{
                background-color: {self.colors['button_hover']};
            }}
        """)
        browse_btn.clicked.connect(self._browse_directory)
        dir_input_layout.addWidget(browse_btn)

        dir_layout.addLayout(dir_input_layout)
        layout.addWidget(dir_frame)

        return section

    def _create_auto_backup_section(self):
        """Creates the auto-backup configuration section."""
        section = self._create_section_frame(
            "Automatic Backup", "Configure automatic backups before each sync"
        )
        layout = section.layout()

        # Enable/disable toggle
        enable_frame = QFrame()
        enable_frame.setObjectName("enableFrame")
        enable_frame.setStyleSheet(f"""
            QFrame#enableFrame {{
                background-color: {self.colors['input_bg']};
                border-radius: 8px;
                padding: 5px;
            }}
        """)
        enable_layout = QHBoxLayout(enable_frame)
        enable_layout.setContentsMargins(15, 10, 15, 10)

        self.auto_backup_check = QCheckBox("Enable automatic backup before each sync")
        self.auto_backup_check.setStyleSheet(f"""
            QCheckBox {{
                font-size: 12pt;
                font-weight: bold;
                color: {self.colors['text']};
                spacing: 8px;
            }}
        """)
        self.auto_backup_check.toggled.connect(self._on_auto_backup_toggled)
        enable_layout.addWidget(self.auto_backup_check)
        enable_layout.addStretch()
        layout.addWidget(enable_frame)

        # Auto backup type selection
        type_frame = QFrame()
        type_frame.setObjectName("autoTypeFrame")
        type_frame.setStyleSheet(f"""
            QFrame#autoTypeFrame {{
                background-color: {self.colors['input_bg']};
                border-radius: 8px;
                padding: 10px;
            }}
        """)
        type_layout = QVBoxLayout(type_frame)
        type_layout.setSpacing(8)

        type_label = QLabel("Backup type:")
        type_label.setStyleSheet(
            f"font-size: 12pt; color: {self.colors['text_secondary']};"
        )
        type_layout.addWidget(type_label)

        self.auto_type_group = QButtonGroup(self)

        type_buttons_layout = QHBoxLayout()
        type_buttons_layout.setSpacing(20)

        self.radio_simple = QRadioButton("⚙️ Simple (config only)")
        self.radio_simple.setStyleSheet(f"""
            QRadioButton {{
                font-size: 12pt;
                color: {self.colors['text']};
            }}
            QRadioButton::indicator {{
                width: 18px;
                height: 18px;
            }}
        """)
        self.auto_type_group.addButton(self.radio_simple, 0)
        type_buttons_layout.addWidget(self.radio_simple)

        self.radio_complete = QRadioButton("📚 Complete (config + deck)")
        self.radio_complete.setStyleSheet(f"""
            QRadioButton {{
                font-size: 12pt;
                color: {self.colors['text']};
            }}
            QRadioButton::indicator {{
                width: 18px;
                height: 18px;
            }}
        """)
        self.auto_type_group.addButton(self.radio_complete, 1)
        type_buttons_layout.addWidget(self.radio_complete)

        type_buttons_layout.addStretch()
        type_layout.addLayout(type_buttons_layout)

        self.auto_type_frame = type_frame
        layout.addWidget(type_frame)

        # Max files setting
        max_frame = QFrame()
        max_frame.setObjectName("maxFrame")
        max_frame.setStyleSheet(f"""
            QFrame#maxFrame {{
                background-color: {self.colors['input_bg']};
                border-radius: 8px;
                padding: 10px;
            }}
        """)
        max_layout = QHBoxLayout(max_frame)
        max_layout.setContentsMargins(15, 10, 15, 10)

        max_label = QLabel("Keep maximum backup files:")
        max_label.setStyleSheet(f"font-size: 12pt; color: {self.colors['text']};")
        max_layout.addWidget(max_label)

        self.max_files_spin = ScrollSafeSpinBox()
        self.max_files_spin.setRange(1, 99)
        self.max_files_spin.setValue(50)
        self.max_files_spin.setStyleSheet(f"""
            QSpinBox {{
                background-color: {self.colors['card_bg']};
                border: none;
                border-bottom: 2px solid {self.colors['border']};
                border-radius: 0px;
                padding: 8px 12px;
                font-size: 12pt;
                color: {self.colors['text']};
                min-width: 80px;
            }}
            QSpinBox::up-button, QSpinBox::down-button {{
                width: 20px;
                border: none;
            }}
        """)
        max_layout.addWidget(self.max_files_spin)

        max_layout.addStretch()

        self.max_frame = max_frame
        layout.addWidget(max_frame)

        return section

    def _create_backup_info_section(self):
        """Creates the backup information section."""
        section = self._create_section_frame(
            "Backup Status", "Current backup information"
        )
        layout = section.layout()

        info_frame = QFrame()
        info_frame.setObjectName("infoFrame")
        info_frame.setStyleSheet(f"""
            QFrame#infoFrame {{
                background-color: {self.colors['input_bg']};
                border-radius: 8px;
                padding: 15px;
            }}
        """)
        info_layout = QVBoxLayout(info_frame)
        info_layout.setSpacing(8)

        self.backup_status_label = QLabel("Loading backup information...")
        self.backup_status_label.setTextFormat(TextFormat_RichText)
        self.backup_status_label.setStyleSheet(f"""
            font-size: 12pt;
            color: {self.colors['text']};
            line-height: 1.5;
        """)
        self.backup_status_label.setWordWrap(True)
        info_layout.addWidget(self.backup_status_label)

        # Refresh button
        refresh_btn = QPushButton("Refresh Status")
        refresh_btn.setStyleSheet(f"""
            QPushButton {{
                background-color: {self.colors['accent_primary']};
                color: white;
                border: none;
                border-radius: 6px;
                padding: 8px 16px;
                font-size: 12pt;
            }}
            QPushButton:hover {{
                background-color: {self.colors['primary_dark']};
            }}
        """)
        refresh_btn.clicked.connect(self._refresh_backup_status)

        btn_layout = QHBoxLayout()
        btn_layout.addStretch()
        btn_layout.addWidget(refresh_btn)
        info_layout.addLayout(btn_layout)

        layout.addWidget(info_frame)

        # Load initial status
        self._refresh_backup_status()

        return section

    def _create_bottom_buttons(self):
        """Creates the bottom button bar."""
        button_frame = QFrame()
        button_frame.setObjectName("buttonBar")
        button_frame.setStyleSheet(f"""
            QFrame#buttonBar {{
                background-color: {self.colors['card_bg']};
                border-top: 1px solid {self.colors['border']};
                padding: 15px 20px;
            }}
        """)
        button_layout = QHBoxLayout(button_frame)
        button_layout.setContentsMargins(0, 0, 0, 0)

        # Save settings button
        self.save_button = QPushButton("✓ Save")
        self.save_button.setStyleSheet(primary_button_qss(self.colors, "success"))
        self.save_button.clicked.connect(self._save_settings)

        button_layout.addStretch()

        # Close button
        close_btn = QPushButton("Close")
        close_btn.setStyleSheet(secondary_button_qss(self.colors))
        close_btn.clicked.connect(self.accept)
        button_layout.addWidget(close_btn)
        button_layout.addWidget(self.save_button)

        return button_frame

    def _create_section_frame(self, title, subtitle):
        """Creates a styled section frame."""
        frame = QFrame()
        frame.setObjectName("sectionFrame")
        frame.setStyleSheet(f"""
            QFrame#sectionFrame {{
                background-color: {self.colors['card_bg']};
                border: 1px solid {self.colors['border']};
                border-radius: 12px;
            }}
        """)
        layout = QVBoxLayout(frame)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(12)

        # Section title
        title_label = QLabel(title)
        title_label.setStyleSheet(f"""
            font-size: 13pt;
            font-weight: bold;
            color: {self.colors['text']};
        """)
        layout.addWidget(title_label)

        # Section subtitle
        subtitle_label = QLabel(subtitle)
        subtitle_label.setStyleSheet(f"""
            font-size: 12pt;
            color: {self.colors['text_secondary']};
            margin-bottom: 5px;
        """)
        layout.addWidget(subtitle_label)

        return frame

    def _create_action_card(self, title, subtitle, description, accent_color, callback):
        """Creates a styled action card with button."""
        card = QFrame()
        card_id = f"actionCard_{title.replace(' ', '_')}"
        card.setObjectName(card_id)
        card.setStyleSheet(f"""
            QFrame#{card_id} {{
                background-color: {self.colors['input_bg']};
                border: none;
                border-radius: 10px;
            }}
        """)
        card_layout = QVBoxLayout(card)
        card_layout.setContentsMargins(15, 15, 15, 15)
        card_layout.setSpacing(8)

        # Title with icon
        title_label = QLabel(title)
        title_label.setStyleSheet(f"""
            font-size: 12pt;
            font-weight: bold;
            color: {self.colors['text']};
        """)
        card_layout.addWidget(title_label)

        # Subtitle
        subtitle_label = QLabel(subtitle)
        subtitle_label.setStyleSheet(f"""
            font-size: 12pt;
            font-weight: bold;
            color: {accent_color};
        """)
        card_layout.addWidget(subtitle_label)

        # Description
        desc_label = QLabel(description)
        desc_label.setStyleSheet(f"""
            font-size: 12pt;
            color: {self.colors['text_secondary']};
        """)
        desc_label.setWordWrap(True)
        card_layout.addWidget(desc_label)

        card_layout.addStretch()

        # Action button
        action_btn = QPushButton("Execute")
        action_btn.setStyleSheet(f"""
            QPushButton {{
                background-color: {accent_color};
                color: white;
                border: none;
                border-radius: 6px;
                padding: 10px 20px;
                font-size: 12pt;
                font-weight: bold;
            }}
            QPushButton:hover {{
                background-color: {self._darken_color(accent_color)};
            }}
        """)
        action_btn.clicked.connect(callback)
        card_layout.addWidget(action_btn)

        return card

    def _darken_color(self, hex_color):
        """Darkens a hex color by 15%."""
        hex_color = hex_color.lstrip("#")
        rgb = tuple(int(hex_color[i : i + 2], 16) for i in (0, 2, 4))
        darkened = tuple(max(0, int(c * 0.85)) for c in rgb)
        return f"#{darkened[0]:02x}{darkened[1]:02x}{darkened[2]:02x}"

    def _load_current_settings(self):
        """Shows the stored settings."""
        config = get_auto_backup_config()
        self.dir_input.setText(config["directory"])
        # Any number may be in the file, and Qt does not accept all of them.
        spin = self.max_files_spin
        spin.setValue(max(spin.minimum(), min(config["max_files"], spin.maximum())))
        if config["type"] == "complete":
            self.radio_complete.setChecked(True)
        else:
            self.radio_simple.setChecked(True)
        self.auto_backup_check.setChecked(config["enabled"])
        self._on_auto_backup_toggled(config["enabled"])

    def _on_auto_backup_toggled(self, enabled):
        """Handles auto-backup checkbox toggle."""
        self.auto_type_frame.setEnabled(enabled)
        self.max_frame.setEnabled(enabled)

    # -------------------------------------------------------------------------
    # Choosing files
    # -------------------------------------------------------------------------

    @staticmethod
    def _start_folder() -> str:
        """Returns the folder a file dialog opens with."""
        try:
            return get_auto_backup_directory()
        except OSError:
            # Such as a USB drive that is not connected. The user picks another one.
            return str(Path.home())

    def _browse_directory(self):
        """Lets the user pick the backup folder."""
        directory = QFileDialog.getExistingDirectory(
            self,
            "Select Backup Directory",
            self.dir_input.text() or self._start_folder(),
        )
        if directory:
            self.dir_input.setText(directory)

    def _get_open_filename(self):
        """Lets the user pick a backup file."""
        filename, _ = QFileDialog.getOpenFileName(
            self, "Select Backup File", self._start_folder(), "Zip Files (*.zip)"
        )
        return filename

    # -------------------------------------------------------------------------
    # Creating and restoring
    # -------------------------------------------------------------------------

    @contextmanager
    def _busy(self, message: str) -> Iterator[None]:
        """Shows a message while the block keeps the main thread busy."""
        window = QProgressDialog(message, "", 0, 0, self)
        window.setWindowTitle("Sheets2Anki")
        window.setCancelButton(None)
        window.setWindowModality(APPLICATION_MODAL)
        window.setStyleSheet(f"QLabel {{ color: {self.colors['text']}; }}")
        window.show()
        wait_until_painted()
        try:
            yield
        finally:
            window.close()
            window.deleteLater()

    def _run(self, message: str, failure: str, operation: Callable[[], Any]) -> Any:
        """
        Runs an operation on the main thread, where Anki's collection must be used.

        Returns:
            Its result, or None if it failed. The user has been told then.
        """
        try:
            with self._busy(message):
                return operation()
        except Exception as e:
            add_debug_message(traceback.format_exc(), "BACKUP")
            StyledMessageBox.critical(self, failure, str(e) or repr(e))
            return None

    def _create_simple_backup(self):
        """Creates a backup of the settings."""
        self._create_backup(with_deck=False)

    def _create_complete_backup(self):
        """Creates a backup of the settings and the decks."""
        self._create_backup(with_deck=True)

    def _create_backup(self, with_deck: bool) -> None:
        content = "configuration + deck data" if with_deck else "configuration only"
        result = self._run(
            f"Creating backup ({content})...\nThis may take a moment.",
            "Backup Failed",
            lambda: backup_system.create_backup_in_folder(
                backup_system.MANUAL, with_deck
            ),
        )
        if not result:
            return
        path, has_deck = result
        text = f"{'Complete' if has_deck else 'Simple'} backup created successfully!"
        if with_deck and not has_deck:
            text += "\n\nThere are no cards yet, so it contains only the configuration."
        secrets = "For your security, backups do not contain your API keys."
        if has_deck and card_types_with_api_key(mw.col):
            secrets = (
                "⚠️ Do not share this file: with mobile support turned on, your AI key is "
                "written into your cards, so it is also in this backup."
            )
        StyledMessageBox.success(
            self, "Backup Created", text, detailed_text=f"Location: {path}\n\n{secrets}"
        )
        self._refresh_backup_status()

    def _restore_config_backup(self):
        """Restores the settings of a backup."""
        path = self._get_open_filename()
        if not path or not StyledMessageBox.question(
            self,
            "Confirm Configuration Recovery",
            "Are you sure you want to restore the configuration?",
            detailed_text=(
                "This operation will:\n"
                "• Create a safety backup of your current settings\n"
                "• Restore all settings of the add-on, and apply them to the design of "
                "your cards\n"
                "• Connect the spreadsheets again that were connected then. Those you "
                "have connected since stay connected\n"
                "• Recreate the links between the spreadsheets and your local decks\n"
                "• NOT change your notes, cards or review history"
            ),
            yes_text="Restore",
            no_text="Cancel",
            destructive=True,
        ):
            return
        restored = self._run(
            "Restoring configuration from backup...",
            "Restore Failed",
            lambda: backup_system.restore_settings(path),
        )
        if restored:
            mw.reset()  # The card on the screen may have another design now.
            self._show_restored(
                "Settings restored successfully!\n\nYour notes, cards and review "
                "history were not changed.",
                restored,
            )

    def _restore_full_backup(self):
        """Restores the settings and the decks of a backup."""
        path = self._get_open_filename()
        warning = one_way_sync_warning("Restoring decks")
        if not path or not StyledMessageBox.question(
            self,
            "Confirm Restoration",
            "Are you sure you want to restore this backup?",
            detailed_text=(
                "This operation will:\n"
                "• Create a safety backup of your current state\n"
                "• Replace the 'Sheets2Anki' deck, everything below it, and the decks of "
                "the spreadsheets in the backup, even if you have moved or disconnected "
                "them. They get the review history they had then\n"
                "• Delete the cards the add-on has created since then for the same "
                "spreadsheets. The next synchronization creates them again as new cards, "
                "but only for rows that are still marked for it\n"
                "• Restore all settings of the add-on, and apply them to the design of "
                "your cards\n"
                "• Recreate the links between the spreadsheets and your local decks\n\n"
                "Spreadsheets you have connected since the backup stay connected, with "
                "their cards. Cards of your own that are not in the backup, and all your "
                "other decks, stay as they are, too. Only cards of the spreadsheets that you "
                "have deleted from there come back.\n\n"
                "Anki's 'Undo' does not work here: changes and reviews made since the "
                "backup are only in the safety backup afterwards."
                + (f"\n\n{warning}" if warning else "")
            ),
            yes_text="Restore",
            no_text="Cancel",
            destructive=True,
        ):
            return
        had_schema_changes = bool(mw and mw.col and mw.col.schema_changed())
        restored = self._run(
            "Restoring full backup (configuration + deck data)...\n"
            "This may take a moment.",
            "Restore Failed",
            lambda: backup_system.restore_backup(path),
        )
        mw.reset()  # Also after a failure: Anki has nothing left to undo.
        if restored:
            parts = ["Backup restored successfully!"]
            if restored.kept_cards:
                parts.append(
                    f"{restored.kept_cards} card(s) that are not in the backup were kept."
                )
            if restored.deleted_cards:
                parts.append(
                    f"{restored.deleted_cards} card(s) the add-on had created since the "
                    "backup were deleted. The next synchronization creates them again as "
                    "new cards, if their rows are still marked for it. The safety backup "
                    "has them with their review history."
                )
            parts.append(
                one_way_sync_notice(had_schema_changes, "The decks were replaced")
            )
            self._show_restored("\n\n".join(filter(None, parts)), restored)

    def _show_restored(self, text: str, restored: backup_system.Restored) -> None:
        """Reports a restore, and shows the settings that are in effect now."""
        self._load_current_settings()
        self._refresh_backup_status()
        details = [
            f"📦 Safety backup saved at:\n{restored.safety_backup}",
            "Your current API keys were kept. Those in a backup of an older version are "
            "only used where you had none.",
        ]
        if restored.other_links:
            titles = "\n".join(f"• {title}" for title in restored.other_links)
            details.append(
                "📑 As in the backup, these spreadsheets are connected with another link "
                f"than before, which may lead to another tab:\n{titles}"
            )
        if restored.kept_links:
            titles = "\n".join(f"• {title}" for title in restored.kept_links)
            details.append(
                "📑 These spreadsheets keep another link than the one in the backup, "
                "because their notes have gone on with it since then. It may lead to "
                "another tab. If you want the former one back, disconnect the spreadsheet, "
                f"and add it again with the link of that tab:\n{titles}"
            )
        if restored.new_links:
            titles = "\n".join(f"• {title}" for title in restored.new_links)
            details.append(
                "📑 These spreadsheets are connected with another link than before, and than "
                "in the backup. It leads to the tab that their notes in the backup come "
                "from, or have gone on with since then. If you want another one, disconnect "
                "the spreadsheet, and add it again with the link of that tab:\n"
                f"{titles}"
            )
        if restored.separate_decks:
            titles = "\n".join(f"• {title}" for title in restored.separate_decks)
            details.append(
                "📑 In the backup, these spreadsheets have other questions than in their "
                "present deck. So both decks are here now, next to each other. The next "
                "synchronization goes on with the one whose questions are in the spreadsheet "
                "then, and the other one stays as it is. To go on with that one, too, add the "
                "link of a tab that has its questions. If this tab is in the same "
                "spreadsheet, disconnect the present one first. If the questions were only "
                "reworded, disconnect the spreadsheet, and also delete its local data. Then "
                "restore this backup once more, and let the next synchronization replace the "
                f"questions:\n{titles}"
            )
        if restored.lacks_mobile_support:
            details.append(
                "⚠️ In the backup, the AI buttons also worked on your other devices. This "
                "was not restored, because it writes your API key into the cards. You can "
                "turn it on again in Configure AI Assistance."
            )
        if restored.problems:
            details.append(describe_old_design(restored.problems))
        StyledMessageBox.success(
            self, "Restore Complete", text, detailed_text="\n\n".join(details)
        )

    # -------------------------------------------------------------------------
    # Status and settings
    # -------------------------------------------------------------------------

    def _refresh_backup_status(self):
        """Refreshes the backup status display."""
        try:
            summary = backup_system.summarize_backup_folder()
        except OSError as e:
            reason = html.escape(breakable(str(e)))
            self.backup_status_label.setText(
                f"❌ The backup directory cannot be used: {reason}"
            )
            return
        self.backup_status_label.setText("<br>".join(self._status_lines(summary)))

    @staticmethod
    def _status_lines(summary: backup_system.FolderSummary) -> list[str]:
        """Describes the backup folder, as lines of HTML."""
        if not summary.backups and not summary.other_files:
            return [
                "📭 No files found in the backup directory.",
                "",
                "Create your first backup using the options above!",
            ]
        lines = ["🧮 <b>Countings:</b>"]
        for kind in backup_system.KINDS:
            for has_deck, content in ((True, "Full"), (False, "Simple")):
                count = summary.count(kind, has_deck)
                lines.append(f"• {kind.capitalize()} {content} Backups: {count}")
        lines.append(f"• Other files: {summary.other_files}")

        lines += ["", "💾 <b>Sizes:</b>"]
        for kind in backup_system.KINDS:
            size = backup_system.format_size(summary.size(kind))
            lines.append(f"• {kind.capitalize()} Backups: {size}")
        total = backup_system.format_size(summary.size(*backup_system.KINDS))
        lines.append(f"• All Backups: {total}")

        if summary.backups:
            latest = summary.backups[0]
            lines += [
                "",
                "🕐 <b>Latest backup:</b>",
                f"   {html.escape(latest.path.name)}",
                f"   Created: {latest.created:%Y-%m-%d %H:%M:%S}",
            ]
        return lines

    def _ensure_directory(self, directory: str) -> bool:
        """Checks the folder the user entered, creating it if they agree."""
        path = Path(os.path.expanduser(directory))
        if not path.is_absolute():
            StyledMessageBox.warning(
                self,
                "Invalid Directory",
                f"Please enter the full path of the directory:\n{directory}",
            )
            return False
        if path.is_dir():
            return True
        if not StyledMessageBox.question(
            self,
            "Directory Not Found",
            f"The directory does not exist:\n{directory}",
            detailed_text="Would you like to create it now?",
            yes_text="Create Directory",
            no_text="Cancel",
        ):
            return False
        try:
            path.mkdir(parents=True, exist_ok=True)
        except OSError as e:
            StyledMessageBox.critical(
                self, "Cannot Create Directory", f"Failed to create directory:\n{e}"
            )
            return False
        return True

    def _save_settings(self):
        """Saves the settings and closes the dialog."""
        directory = self.dir_input.text().strip()
        if directory and not self._ensure_directory(directory):
            return
        was_saved = set_auto_backup_config(
            enabled=self.auto_backup_check.isChecked(),
            directory=directory,
            max_files=self.max_files_spin.value(),
            backup_type="complete" if self.radio_complete.isChecked() else "simple",
        )
        if was_saved:
            self.accept()
        else:
            StyledMessageBox.critical(
                self,
                "Settings Not Saved",
                "The settings could not be written to the add-on's folder. Check that "
                "the disk is not full and that the folder is writable.",
            )


def show_backup_dialog():
    """
    Shows the backup management dialog.
    """
    dialog = BackupDialog(mw)
    safe_exec_dialog(dialog)
