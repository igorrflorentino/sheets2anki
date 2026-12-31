"""Dialog in which the user connects a spreadsheet as a new deck.

The link is checked while the user types: the spreadsheet is downloaded in the background,
and its content is shown before anything is created.
"""

from typing import Any

from ..background import OperationCancelled
from ..background import run_off_thread
from ..compat import AlignCenter
from ..compat import DialogAccepted
from ..compat import QDialog
from ..compat import QGroupBox
from ..compat import QHBoxLayout
from ..compat import QLabel
from ..compat import QLineEdit
from ..compat import QProgressBar
from ..compat import QPushButton
from ..compat import QTimer
from ..compat import QVBoxLayout
from ..compat import QWidget
from ..compat import TextFormat_PlainText
from ..compat import mw
from ..compat import safe_exec
from ..config_manager import MetaStoreError
from ..config_manager import get_deck_info
from ..config_manager import get_deck_local_name
from ..config_manager import get_download_settings
from ..debug import add_debug_message
from ..decks import connect_deck
from ..decks import current_name
from ..decks import deck_with_other_questions
from ..decks import deck_with_same_questions
from ..decks import known_title
from ..decks import preview_local_deck
from ..decks import resolve_remote_name_conflict
from ..decks import tabs_in_doubt
from ..remote_deck import NotADeckError
from ..remote_deck import RemoteDeck
from ..remote_deck import getRemoteDeck
from ..screen_fit import fill_dialog
from ..screen_fit import move_into_screen
from ..screen_fit import resize_to_contents
from ..sheet_url import NoReplyError
from ..sheet_url import RemoteDeckError
from ..sheet_url import extract_gid
from ..sheet_url import extract_spreadsheet_id_from_url
from ..sheet_url import fetch_spreadsheet_title
from ..styled_messages import StyledMessageBox
from ..theme import base_dialog_qss
from ..theme import get_colors
from ..theme import make_header
from ..theme import primary_button_qss
from ..theme import secondary_button_qss

_TYPING_PAUSE_MS = 1200
_OTHER_TAB = (
    "\n\nThe link points to one tab of the spreadsheet. If your questions are in "
    "another one, open that tab and copy the link again."
)
_NOT_COMPARED = (
    "This spreadsheet was connected with another link before. What that one leads to could "
    "not be downloaded, so the add-on cannot compare the two ({}). Check below whether it "
    "goes on with the right deck, or paste the link again for another try."
)
_ALREADY_REGISTERED = (
    "Already registered as: {}. Only one tab of a spreadsheet can be connected at a time. To "
    "use another one, disconnect that deck first, without deleting its local data."
)
_SAME_TITLE = "Another deck is already called '{}', so this one becomes '{}'."
_OTHER_QUESTIONS = (
    "The notes in '{}' have other questions, so this tab gets a deck of its own. If it is "
    "the same tab as before, paste the link of the button 'Share' instead: then the add-on "
    "goes on with that deck."
)
_SAME_QUESTIONS = (
    "'{}' has questions of this tab, too, but it belongs to another one. So this tab gets a "
    "deck of its own, and its questions start from zero there. Only notes that you kept when "
    "their rows were gone go on, with their review history."
)


def _download(
    url: str, timeout: int, attempts: int, gid: str | None
) -> tuple[RemoteDeck, str | None]:
    """Returns a spreadsheet and its title. Runs on a worker thread."""
    remote_deck = getRemoteDeck(url, timeout, attempts, gid)
    return remote_deck, fetch_spreadsheet_title(url)


def _download_others(
    url: str, timeout: int, attempts: int, in_doubt: dict[str, str | None]
) -> tuple[dict[str, RemoteDeck], str]:
    """
    Downloads the ``tabs_in_doubt``. Runs on a worker thread.

    Returns:
        ``(tabs, problem)``. Those that do not exist any more, or have no deck, are missing.
        So are those without a reply, but then ``problem`` tells why.
    """
    found = {}
    problem = ""
    for key, gid in in_doubt.items():
        try:
            found[key] = getRemoteDeck(url, timeout, attempts, gid)
        except NoReplyError as e:
            problem = str(e)
        except RemoteDeckError:
            pass
    return found, problem


class AddDeckDialog(QDialog):
    """Asks for the link of a spreadsheet, shows what is in it, and connects it."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Add Remote Deck")
        self.setModal(True)

        self.title = ""
        self.remote_deck: RemoteDeck | None = None
        self.other_tabs: dict[str, RemoteDeck] = {}  # see ``_download_others``
        self._edits = 0  # how often the link was changed
        self.validation_timer = QTimer(self)
        self.validation_timer.setSingleShot(True)
        self.resize_timer = QTimer(self)
        self.resize_timer.setSingleShot(True)

        # Get colors based on current theme
        self.colors = get_colors()

        self._setup_styles()
        self.setStyleSheet(self.styleSheet() + base_dialog_qss(self.colors))
        self._setup_ui()
        self._connect_signals()
        self._adjust_dialog_size()

    def _setup_styles(self):
        """Sets up the dialog's stylesheet."""
        self.setStyleSheet(f"""
            QDialog {{
                background-color: {self.colors['background']};
            }}
            QGroupBox {{
                font-weight: bold;
                font-size: 13px;
                color: {self.colors['text_primary']};
                border: 1px solid {self.colors['border']};
                border-radius: 8px;
                margin-top: 12px;
                padding-top: 12px;
                background-color: {self.colors['background']};
            }}
            QGroupBox::title {{
                subcontrol-origin: margin;
                left: 12px;
                padding: 0 8px;
                background-color: {self.colors['background']};
            }}
            QLineEdit {{
                padding: 12px 16px;
                font-size: 13px;
                border: 2px solid {self.colors['border']};
                border-radius: 8px;
                background-color: {self.colors['background']};
                color: {self.colors['text_primary']};
            }}
            QLineEdit:focus {{
                border-color: {self.colors['primary']};
                background-color: {self.colors['primary_light']};
            }}
            QLineEdit:disabled {{
                background-color: {self.colors['background_secondary']};
                color: {self.colors['text_muted']};
            }}
            QLabel {{
                color: {self.colors['text_primary']};
            }}
        """)

    def _setup_ui(self):
        """Sets up the modern user interface."""
        main_layout = QVBoxLayout()
        main_layout.setSpacing(16)

        # ===== HEADER SECTION =====
        header_widget = self._create_header()
        main_layout.addWidget(header_widget)

        # ===== STEP 1: URL INPUT =====
        step1_group = self._create_step1_section()
        main_layout.addWidget(step1_group)

        # ===== STEP 2: PREVIEW (Initially hidden) =====
        self.step2_group = self._create_step2_section()
        self.step2_group.setVisible(False)
        main_layout.addWidget(self.step2_group)

        # ===== PROGRESS BAR =====
        self.progress_bar = self._create_progress_bar()
        main_layout.addWidget(self.progress_bar)

        # ===== SPACER =====
        main_layout.addStretch()

        fill_dialog(self, main_layout, self._create_buttons())

    def _create_header(self):
        """Creates the gradient header banner (consistent with the other dialogs)."""
        return make_header(
            self.colors,
            "Add Remote Deck",
            "Connect a Google Sheets spreadsheet to sync flashcards automatically.",
        )

    def _create_step1_section(self):
        """Creates Step 1: URL input section."""
        group = QGroupBox("Step 1: Paste Spreadsheet URL")
        layout = QVBoxLayout()
        layout.setSpacing(12)
        layout.setContentsMargins(16, 20, 16, 16)

        # Help text
        help_text = QLabel(
            "💡 <b>How to get the URL:</b> Open your Google Sheets spreadsheet, "
            'click <b>Share</b>, set access to <b>"Anyone with the link"</b>, '
            "then copy the URL from your browser."
        )
        help_text.setStyleSheet(f"""
            font-size: 11px;
            color: {self.colors['text_secondary']};
            background-color: {self.colors['background_secondary']};
            padding: 10px 12px;
            border-radius: 6px;
            line-height: 1.5;
        """)
        help_text.setWordWrap(True)
        layout.addWidget(help_text)

        # URL input container
        input_container = QWidget()
        input_layout = QHBoxLayout(input_container)
        input_layout.setContentsMargins(0, 0, 0, 0)
        input_layout.setSpacing(8)

        # URL input field
        self.url_edit = QLineEdit()
        self.url_edit.setPlaceholderText("https://docs.google.com/spreadsheets/d/...")
        self.url_edit.setMinimumHeight(44)
        input_layout.addWidget(self.url_edit)

        # Status indicator button (visual only)
        self.status_indicator = QLabel("⚪")
        self.status_indicator.setFixedSize(32, 32)
        self.status_indicator.setAlignment(AlignCenter)
        self.status_indicator.setStyleSheet(f"""
            font-size: 16px;
            background-color: {self.colors['background_secondary']};
            border-radius: 16px;
        """)
        input_layout.addWidget(self.status_indicator)

        layout.addWidget(input_container)

        self.status_label = QLabel("")
        self.status_label.setTextFormat(TextFormat_PlainText)
        self.status_label.setWordWrap(True)
        self.status_label.setStyleSheet(f"""
            font-size: 12px;
            color: {self.colors['text_secondary']};
            padding: 4px 0;
        """)
        layout.addWidget(self.status_label)

        group.setLayout(layout)
        return group

    def _create_step2_section(self):
        """Creates Step 2: Preview section."""
        group = QGroupBox("Step 2: Review Deck Details")
        layout = QVBoxLayout()
        layout.setSpacing(12)
        layout.setContentsMargins(16, 20, 16, 16)

        # Statistics container
        self.stats_widget = QWidget()
        stats_layout = QHBoxLayout(self.stats_widget)
        stats_layout.setContentsMargins(0, 0, 0, 0)
        stats_layout.setSpacing(16)

        # We'll add stat cards dynamically
        self.stats_layout = stats_layout
        layout.addWidget(self.stats_widget)

        # Conflict warning (initially hidden)
        self.conflict_warning = QLabel("")
        self.conflict_warning.setTextFormat(TextFormat_PlainText)
        self.conflict_warning.setVisible(False)
        self.conflict_warning.setStyleSheet(f"""
            font-size: 12px;
            color: {self.colors['text_primary']};
            background-color: {self.colors['warning_light']};
            border: 1px solid {self.colors['warning']};
            border-radius: 6px;
            padding: 10px 14px;
        """)
        self.conflict_warning.setWordWrap(True)
        layout.addWidget(self.conflict_warning)

        # Deck name preview section
        name_section = QWidget()
        name_layout = QVBoxLayout(name_section)
        name_layout.setContentsMargins(0, 8, 0, 0)
        name_layout.setSpacing(6)

        self.name_label = QLabel("")
        self.name_label.setStyleSheet(f"""
            font-size: 11px;
            color: {self.colors['text_secondary']};
            font-weight: bold;
        """)
        name_layout.addWidget(self.name_label)

        self.name_preview = QLabel("")
        self.name_preview.setTextFormat(TextFormat_PlainText)
        self.name_preview.setStyleSheet(f"""
            font-size: 14px;
            font-weight: bold;
            color: {self.colors['primary']};
            background-color: {self.colors['primary_light']};
            padding: 12px 16px;
            border-radius: 6px;
            border: 1px solid {self.colors['primary']};
        """)
        self.name_preview.setWordWrap(True)
        name_layout.addWidget(self.name_preview)

        layout.addWidget(name_section)

        group.setLayout(layout)
        return group

    def _create_stat_card(self, icon, value, label):
        """Creates a statistics card widget."""
        card = QWidget()
        card.setObjectName("statCard")
        card.setStyleSheet(f"""
            QWidget#statCard {{
                background-color: {self.colors['background_secondary']};
                border-radius: 8px;
                min-width: 110px;
            }}
        """)

        layout = QVBoxLayout(card)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(8)

        # Icon and value
        value_label = QLabel(f"{icon} {value}")
        value_label.setStyleSheet(f"""
            QLabel {{
                font-size: 16px;
                font-weight: bold;
                color: {self.colors['text_primary']};
            }}
        """)
        value_label.setAlignment(AlignCenter)
        value_label.setWordWrap(True)
        layout.addWidget(value_label)

        # Label
        text_label = QLabel(label)
        text_label.setStyleSheet(f"""
            QLabel {{
                font-size: 10px;
                color: {self.colors['text_secondary']};
            }}
        """)
        text_label.setAlignment(AlignCenter)
        text_label.setWordWrap(True)
        layout.addWidget(text_label)

        return card

    def _create_progress_bar(self):
        """Creates a modern progress bar."""
        progress = QProgressBar()
        progress.setVisible(False)
        progress.setMaximumHeight(4)
        progress.setTextVisible(False)
        progress.setStyleSheet(f"""
            QProgressBar {{
                border: none;
                background-color: {self.colors['border_light']};
                border-radius: 2px;
            }}
            QProgressBar::chunk {{
                background-color: {self.colors['primary']};
                border-radius: 2px;
            }}
        """)
        return progress

    def _create_buttons(self):
        """Creates the button section."""
        layout = QHBoxLayout()

        # Cancel button
        self.cancel_button = QPushButton("Cancel")
        self.cancel_button.setMinimumHeight(40)
        self.cancel_button.setMinimumWidth(100)
        self.cancel_button.setStyleSheet(secondary_button_qss(self.colors))

        # Add button
        self.add_button = QPushButton("✓ Add Deck")
        self.add_button.setEnabled(False)
        # Otherwise Enter after the link would press the first button, "Cancel".
        self.add_button.setDefault(True)
        self.add_button.setMinimumHeight(40)
        self.add_button.setMinimumWidth(140)
        self.add_button.setStyleSheet(primary_button_qss(self.colors, "success"))

        layout.addStretch()
        layout.addWidget(self.cancel_button)
        layout.addWidget(self.add_button)

        return layout

    def _connect_signals(self) -> None:
        """Connects interface signals."""
        self.validation_timer.timeout.connect(self._validate_url)
        self.resize_timer.timeout.connect(self._adjust_size)
        self.url_edit.textChanged.connect(self._on_url_changed)
        self.add_button.clicked.connect(self._add_deck)
        self.cancel_button.clicked.connect(self.reject)

    def _adjust_dialog_size(self) -> None:
        """Adjusts the window to its content, once Qt has laid it out."""
        self.resize_timer.start(10)

    def _adjust_size(self) -> None:
        # The five statistics need more room than the link.
        resize_to_contents(self, 720 if self.step2_group.isVisible() else 520)
        move_into_screen(self)

    def done(self, result: int) -> None:
        """Closes the dialog. A check that is still running ends by itself."""
        self.validation_timer.stop()
        super().done(result)

    # -- checking the link ----------------------------------------------------

    def _url(self) -> str:
        return self.url_edit.text().strip()

    def _on_url_changed(self) -> None:
        """Starts over: whatever was shown belongs to the previous link."""
        self._edits += 1
        self.validation_timer.stop()
        self.add_button.setEnabled(False)
        self.step2_group.setVisible(False)
        self.title = ""
        self.remote_deck = None
        self._adjust_dialog_size()
        try:
            self._check_url(self._url())
        except MetaStoreError as e:
            self._show_status(f"Error: {e}", "error")

    def _check_url(self, url: str) -> None:
        """Tells what is wrong with a link, or prepares its download."""
        if not url:
            self._show_status("Waiting for URL...", "waiting")
        elif not url.startswith(("http://", "https://")):
            self._show_status("URL must start with http:// or https://", "error")
        elif "docs.google.com/spreadsheets/d/e/" in url:
            self._show_status(
                "This link belongs to a published copy. Open the spreadsheet itself and "
                "copy the link from the address bar.",
                "error",
            )
        elif extract_spreadsheet_id_from_url(url) is None:
            self._show_status("Please enter a valid Google Sheets URL", "error")
        elif deck_info := get_deck_info(url):
            name = current_name(mw.col, deck_info)
            self._show_status(_ALREADY_REGISTERED.format(name), "error")
        else:
            self._show_status("Validating URL...", "validating")
            self.validation_timer.start(_TYPING_PAUSE_MS)

    def _validate_url(self) -> None:
        """Downloads the spreadsheet and shows what is in it."""
        url = self._url()
        gid = extract_gid(url)
        edits = self._edits

        def is_outdated() -> bool:
            # The link may be the same again. Then, another check follows.
            return self._edits != edits or not self.isVisible()

        self._show_progress(True)
        try:
            where = (url, *get_download_settings())
            self.remote_deck, title = run_off_thread(
                _download, *where, gid, is_cancelled=is_outdated
            )
            in_doubt = tabs_in_doubt(mw.col, url, self.remote_deck)
            self.other_tabs, problem = run_off_thread(
                _download_others, *where, in_doubt, is_cancelled=is_outdated
            )
            self.title = known_title(url, title)
            self._show_deck_preview(self.remote_deck)
            if problem:
                self._show_status(_NOT_COMPARED.format(problem), "warning")
            else:
                self._show_status("URL validated successfully!", "success")
            self.add_button.setEnabled(True)
        except OperationCancelled:
            pass  # the link was edited meanwhile, or the dialog closed
        except (RemoteDeckError, MetaStoreError) as e:
            hint = _OTHER_TAB if gid and isinstance(e, NotADeckError) else ""
            self._show_status(f"Error: {e}{hint}", "error")
        finally:
            self._show_progress(False)

    def _show_progress(self, show: bool) -> None:
        self.progress_bar.setRange(0, 0)
        self.progress_bar.setVisible(show)
        self._adjust_dialog_size()

    def _show_status(self, message: str, status: str) -> None:
        """Shows a message below the link, with an icon next to it."""
        colors = self.colors
        icon, color, background = {
            "waiting": ("⚪", "text_secondary", "background_secondary"),
            "validating": ("🔄", "primary", "primary_light"),
            "success": ("✅", "success", "success_light"),
            "warning": ("⚠️", "text_primary", "warning_light"),
            "error": ("❌", "error", "error_light"),
        }[status]
        self.status_indicator.setText(icon)
        self.status_indicator.setStyleSheet(f"""
            font-size: 16px;
            background-color: {colors[background]};
            border-radius: 16px;
        """)
        self.status_label.setText(message)
        self.status_label.setStyleSheet(f"""
            font-size: 12px;
            color: {colors[color]};
            padding: 4px 0;
            font-weight: {'bold' if status in ('success', 'error') else 'normal'};
        """)

    # -- preview --------------------------------------------------------------

    def _show_deck_preview(self, remote_deck: RemoteDeck) -> None:
        """Shows statistics of the spreadsheet and the deck it will be connected to."""
        while item := self.stats_layout.takeAt(0):
            if widget := item.widget():
                widget.deleteLater()
        stats = remote_deck.get_statistics()
        for icon, key, label in (
            ("📝", "valid_note_lines", "Questions"),
            ("👥", "unique_students_count", "Students"),
            ("🎯", "total_potential_anki_notes", "Anki Notes"),
            ("🫥", "invalid_note_lines", "Invalid Rows"),
            ("👻", "ignored_ghost_rows", "Ghost Rows"),
        ):
            card = self._create_stat_card(icon, str(stats[key]), label)
            self.stats_layout.addWidget(card)
        self.stats_layout.addStretch()

        self._show_deck_name(remote_deck)
        self.step2_group.setVisible(True)
        self._adjust_dialog_size()

    def _show_deck_name(self, remote_deck: RemoteDeck) -> None:
        """Shows which deck the spreadsheet gets, and why it does not get another one."""
        url, others = self._url(), self.other_tabs
        name, exists = preview_local_deck(mw.col, url, self.title, remote_deck, others)
        warnings = []
        if not exists:
            remote_name = resolve_remote_name_conflict(url, self.title)
            if remote_name != self.title:
                warnings.append(_SAME_TITLE.format(self.title, remote_name))
            if other := deck_with_other_questions(mw.col, url, remote_deck, others):
                warnings.append(_OTHER_QUESTIONS.format(other))
            elif other := deck_with_same_questions(mw.col, url, remote_deck):
                warnings.append(_SAME_QUESTIONS.format(other))
        self.name_label.setText(
            "Continues with your existing deck:"
            if exists
            else "Deck will be created as:"
        )
        self.name_preview.setText(name)
        self.conflict_warning.setText("\n\n".join(f"⚠️ {text}" for text in warnings))
        self.conflict_warning.setVisible(bool(warnings))

    # -- adding ---------------------------------------------------------------

    def _add_deck(self) -> None:
        """Connects the spreadsheet and closes the dialog."""
        url = self._url()
        try:
            connect_deck(mw.col, url, self.title, self.remote_deck, self.other_tabs)
        except Exception as e:
            add_debug_message(f"Error adding {url}: {e!r}", "ADD_DECK")
            StyledMessageBox.critical(
                self,
                "Error Adding Deck",
                "An unexpected error occurred while adding the deck.",
                detailed_text=str(e),
            )
            return
        self.accept()

    def get_deck_info(self) -> dict[str, Any]:
        """Returns the link and the local name of the added deck."""
        url = self._url()
        return {"url": url, "name": get_deck_local_name(url)}


def show_add_deck_dialog(parent=None) -> tuple[bool, dict[str, Any] | None]:
    """
    Shows the dialog for adding a new remote deck.

    Returns:
        ``(was_added, deck_info)`` (see ``AddDeckDialog.get_deck_info``)
    """
    dialog = AddDeckDialog(parent)
    if safe_exec(dialog) == DialogAccepted:
        return True, dialog.get_deck_info()
    return False, None
