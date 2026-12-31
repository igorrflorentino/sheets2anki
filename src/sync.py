"""Synchronizes connected decks with their spreadsheets.

This module only knows the order of the steps, shows what is going on, and reports what
happened. What a sync does to the notes of a deck is up to ``note_sync``.

1. Ask before the data of disabled students is deleted. "No" ends the sync.
2. Create the automatic backup.
3. Update the card templates, and remove the data of those students.
4. For each deck: download the spreadsheet, follow its title, update the notes.
5. Remove empty subdecks and apply the deck options.

A step or a deck that fails is reported, and the others go on. Only without the backup
the user asked for, they decide whether to go on.
"""

import traceback
from collections.abc import Callable
from collections.abc import Iterable
from typing import Any
from typing import NamedTuple

from . import anki_ops
from .ankiweb_sync import execute_ankiweb_sync_if_configured
from .ankiweb_sync import one_way_sync_notice
from .background import OperationCancelled
from .background import run_off_thread
from .background import wait_until_painted
from .backup_system import create_auto_backup
from .compat import mw
from .config_manager import get_auto_backup_config
from .config_manager import get_deck_id
from .config_manager import get_image_processor_config
from .config_manager import get_remote_decks
from .config_manager import update_deck_sync_status
from .config_manager import update_student_sync_history
from .debug import add_debug_message
from .debug import clear_debug_messages
from .debug import initialize_debug_log
from .deck_options import apply_automatic_deck_options_system
from .decks import apply_marks
from .decks import apply_remote_title
from .decks import check_note_types
from .decks import choose_tab
from .decks import current_name
from .decks import ensure_local_deck
from .decks import local_deck
from .decks import local_deck_ids
from .decks import own_area
from .image_processor import ImageProcessorError
from .image_processor import process_images
from .note_sync import OTHER_IDS
from .note_sync import OTHER_NOTES
from .note_sync import OTHER_QUESTIONS
from .note_sync import OTHER_ROWS
from .note_sync import SAME_IDS
from .note_sync import NoteSync
from .note_sync import disabled_students_hint
from .note_types import update_existing_note_type_templates
from .remote_deck import RemoteDeck
from .remote_deck import getRemoteDeck
from .sheet_url import RemoteDeckError
from .sheet_url import download_settings_for
from .sheet_url import fetch_spreadsheet_title
from .student_manager import count_student_notes
from .student_manager import get_students_to_remove
from .student_manager import remove_student_data
from .styled_messages import StyledMessageBox
from .sync_report import generate_detailed_html_view  # noqa: F401  (facade)
from .sync_report import generate_errors_view  # noqa: F401  (facade)
from .sync_report import generate_simplified_view  # noqa: F401  (facade)
from .sync_stats import DeckSyncResult
from .sync_stats import SyncReport
from .sync_stats import SyncStats
from .templates_and_definitions import KEPT_TAG
from .ui.data_removal_confirmation import confirm_data_removal
from .ui.sync_progress_dialog import SyncProgressDialog
from .ui.sync_summary_dialog import SyncSummaryDialog

# Length of the progress bar for one deck, and for everything after the last one
_BAR_PER_DECK = 100


class _Question(NamedTuple):
    """What the user is asked before many reviews may get lost."""

    title: str
    text: str  # with the ``count`` of the notes, and the name of the ``deck``
    details: str
    yes: str
    no: str


_ANOTHER_TAB = (
    "The link of the button 'Share' always leads to the first tab. If you added this deck "
    "with it, and another tab is the first one now, {}. Put the tabs back in order, and "
    "synchronize again. Or disconnect this deck without deleting its local data, and add it "
    "again with the link in the address bar of your browser while its tab is open."
)
_REPLACEMENTS = {
    OTHER_IDS: _Question(
        "Replace Questions?",
        "The questions of {count} notes have other IDs in the spreadsheet of '{deck}' now."
        "\n\nSynchronize anyway? Their review history stays with the former IDs. It goes to "
        "other questions, or gets lost.",
        "The ID tells which note belongs to a row, so it always has to stay with its "
        "question. A new row needs an ID that no row had before, wherever you insert it."
        "\n\nIf the rows were numbered again, or the column got another number format, keep "
        "the notes. Give the rows their former IDs, for example with the version history in "
        "Google Sheets, and synchronize again.\n\n"
        "If they are copies, keep the notes, too, and use the former rows again instead. If "
        "several students share a row, write all their names into its 'STUDENTS' cell.\n\n"
        "If each row still has its ID, and you only corrected the texts, synchronize anyway."
        "\n\n" + _ANOTHER_TAB.format("keep the notes, too"),
        "SYNCHRONIZE ANYWAY",
        "KEEP NOTES",
    ),
    OTHER_QUESTIONS: _Question(
        "Replace Questions?",
        "Almost all questions of {count} notes are others in the spreadsheet of '{deck}' "
        "now.\n\nReplace them? The notes keep the review history of the old questions.",
        "This is right if you reworded, formatted or translated the questions.\n\n"
        "If they are new questions, keep the notes. Give the new rows IDs that no row had "
        "before, and synchronize again.\n\n"
        + _ANOTHER_TAB.format("keep the notes, too"),
        "REPLACE QUESTIONS",
        "KEEP NOTES",
    ),
    OTHER_NOTES: _Question(
        "Replace Questions?",
        "{count} notes in '{deck}' have other questions in the spreadsheet now. But you "
        "already have notes with these, in another deck.\n\nReplace the questions anyway? "
        "The notes keep the review history of the old ones.",
        "Perhaps the rows of an earlier unit are back. To go on with its notes, keep those in "
        "this deck, and move them to a deck of your own, too. Use the Browser for that: if "
        "you move the whole deck, it stays connected. Then synchronize again.",
        "REPLACE QUESTIONS",
        "KEEP NOTES",
    ),
    SAME_IDS: _Question(
        "Replace Questions?",
        "Other rows have the IDs of {count} notes in the spreadsheet of '{deck}' now.\n\n"
        "Replace the questions? The notes keep the review history of the old ones.",
        "The rows with the old questions are still there, too. But they are not marked for "
        "synchronization any more, or are for another student now, or above the others. Only "
        "one row can have the ID of a note.\n\n"
        "If the others have new questions, keep the notes. Give these rows IDs that no row "
        "had before, and synchronize again.\n\n"
        "If they only have the old ones in other words, replace them.",
        "REPLACE QUESTIONS",
        "KEEP NOTES",
    ),
    OTHER_ROWS: _Question(
        "Is This the Right Tab?",
        "The spreadsheet has almost none of the {count} notes in '{deck}' any more, but "
        "other rows.\n\nSynchronize anyway?",
        "This is right if you replaced the rows on purpose. You are asked about the old "
        "notes in the next step.\n\n" + _ANOTHER_TAB.format("change nothing"),
        "SYNCHRONIZE ANYWAY",
        "CHANGE NOTHING",
    ),
}

_is_running = False


def syncDecks(
    selected_deck_names: Iterable[str] | None = None,
    selected_deck_urls: Iterable[str] | None = None,
) -> SyncReport | None:
    """
    Synchronizes connected decks, and shows the result.

    Args:
        selected_deck_names: Names of local decks.
        selected_deck_urls: Links of spreadsheets. They take precedence over the names.
            Without either, all connected decks are synchronized.

    Returns:
        What happened, or None if there was nothing to do or the user declined.
    """
    global _is_running
    if _is_running:
        return None
    if not mw or not mw.col:
        StyledMessageBox.warning(
            None,
            "Anki Not Ready",
            "Anki is not ready. Please try again in a few moments.",
        )
        return None
    _is_running = True
    try:
        return _sync_and_report(selected_deck_names, selected_deck_urls)
    finally:
        _is_running = False


def _sync_and_report(
    names: Iterable[str] | None, urls: Iterable[str] | None
) -> SyncReport | None:
    clear_debug_messages()
    initialize_debug_log()
    names = None if names is None else list(names)
    deck_keys = _select_decks(names, urls)
    if not deck_keys:
        _show_no_decks_message(names)
        return None

    run = _SyncRun(deck_keys)
    try:
        has_result = run.execute()
    finally:
        run.dialog.dismiss()
    if not has_result:
        return None
    summary = SyncSummaryDialog(run.report, mw)
    summary.exec()
    summary.deleteLater()
    if not run.report.was_cancelled:
        execute_ankiweb_sync_if_configured()
    return run.report


def _select_decks(names: list[str] | None, urls: Iterable[str] | None) -> list[str]:
    """Returns the keys of the decks to synchronize, each once."""
    remote_decks = get_remote_decks()
    if urls is not None:
        keys = dict.fromkeys(get_deck_id(url) for url in urls)
        return [key for key in keys if key in remote_decks]
    if names is None:
        return list(remote_decks)
    keys_by_name = []
    for key, info in remote_decks.items():
        if {info["local_deck_name"], current_name(mw.col, info)}.intersection(names):
            keys_by_name.append(key)
    return keys_by_name


def _show_no_decks_message(names: list[str] | None) -> None:
    if get_remote_decks():
        StyledMessageBox.warning(
            mw,
            "Decks Not Found",
            "None of the selected decks were found in the configuration.",
            detailed_text=f"Selected decks: {', '.join(names)}" if names else "",
        )
    else:
        StyledMessageBox.information(
            mw,
            "No Remote Decks",
            "No remote decks configured for synchronization.",
        )


def _download(settings: dict[str, Any]) -> tuple[RemoteDeck, str | None]:
    """Returns a spreadsheet and its title. Runs on a worker thread."""
    return getRemoteDeck(**settings), fetch_spreadsheet_title(settings["url"])


class _Deck:
    """A deck, and what is known about its synchronization so far."""

    def __init__(self, key: str) -> None:
        info = get_remote_decks()[key]
        self.key = key
        self.url = info["remote_deck_url"]
        self.name = current_name(mw.col, info)
        self.stats = SyncStats()
        self.was_new = False


class _SyncRun:
    """One synchronization: its progress window and its report."""

    def __init__(self, deck_keys: list[str]) -> None:
        self.col = mw.col
        self.deck_keys = deck_keys
        self.report = SyncReport(total_decks=len(deck_keys))
        self.dialog = SyncProgressDialog(_BAR_PER_DECK * (len(deck_keys) + 1), mw)

    def execute(self) -> bool:
        """
        Runs all steps, and waits until the user closes the progress window.

        Returns:
            False if there is nothing to report, because the user declined to go on or
            closed Anki.
        """
        had_schema_changes = self.col.schema_changed()
        self.dialog.show()
        wait_until_painted()
        try:
            # Another computer may have made note types for students who are disabled here.
            self._step("Reading the note types", lambda: apply_marks(self.col))
            # Everything that can be declined comes before the first change.
            students = self._ask_for_students_to_remove()
            if students is None or not self._create_backup():
                return False
            self._prepare(students)
            for number, deck_key in enumerate(self.deck_keys):
                self._check_cancelled()
                self._sync_deck(_Deck(deck_key), number * _BAR_PER_DECK)
        except OperationCancelled:
            self.report.was_cancelled = True
        else:
            self.dialog.set_value(self.dialog.bar.maximum())
        if mw.col is not self.col:
            return False
        self._finalize()
        if notice := one_way_sync_notice(had_schema_changes):
            self.report.notices.append(notice)
        self.dialog.finish(self._result_title())
        return mw.col is self.col

    # -- helpers --------------------------------------------------------------

    def _log(self, message: str) -> None:
        add_debug_message(message, "SYNC")
        self.dialog.log(message)

    def _is_cancelled(self) -> bool:
        # The collection goes away if Anki is closed while the sync waits.
        return self.dialog.was_cancelled or mw.col is not self.col

    def _check_cancelled(self) -> None:
        if self._is_cancelled():
            raise OperationCancelled("The synchronization was cancelled.")

    def _step(self, name: str, action: Callable[[], Any]) -> None:
        """Runs a step that belongs to no deck. If it fails, the sync goes on."""
        try:
            action()
        except Exception as e:
            add_debug_message(traceback.format_exc(), "SYNC")
            self.report.errors.append(f"{name}: {e}")
            self._log(f"⚠️ {name} failed (continuing...)")

    # -- before the decks -----------------------------------------------------

    def _ask_for_students_to_remove(self) -> set[str] | None:
        """
        Returns the disabled students whose data is to be removed, or None if the user
        declined.
        """
        students = get_students_to_remove()
        if not students:
            return students
        counts = count_student_notes(self.col, students)
        with_notes = {student: count for student, count in counts.items() if count}
        if with_notes and not confirm_data_removal(with_notes, self.dialog):
            return None
        return students

    def _create_backup(self) -> bool:
        """
        Creates the automatic backup, if it is turned on.

        Returns:
            False if it failed and the user does not want to go on without it.
        """
        if not get_auto_backup_config()["enabled"]:
            return True
        self._log("💾 Creating backup...")
        try:
            create_auto_backup()
        except Exception as e:
            add_debug_message(traceback.format_exc(), "SYNC")
            self.report.errors.append(f"Automatic backup: {e}")
            self._log("⚠️ Automatic backup failed")
            return StyledMessageBox.question(
                self.dialog,
                "Backup Failed",
                "The automatic backup could not be created. Synchronize without it?",
                detailed_text=str(e),
                yes_text="SYNCHRONIZE ANYWAY",
                no_text="CANCEL SYNC",
                destructive=True,
            )
        self._log("✅ Automatic backup created")
        return True

    def _prepare(self, students: set[str]) -> None:
        self._step("Checking the note types", lambda: check_note_types(self.col))
        self._step("Updating the card templates", self._update_templates)
        self._check_cancelled()
        self._step(
            "Removing data of disabled students", lambda: self._remove_data(students)
        )

    def _update_templates(self) -> None:
        self._log("🎨 Updating card templates...")
        updated, errors = update_existing_note_type_templates(self.col)
        self.report.errors.extend(errors)
        self._log(f"✅ Templates updated ({updated} types)")

    def _remove_data(self, students: set[str]) -> None:
        removed = remove_student_data(self.col, students) if students else {}
        if not removed:
            self._log("🧹 Cleanup verification: OK")
        else:
            self._log(f"🧹 Removed data for {len(removed)} disabled student(s)")
            self.report.notices.append(
                f"Removed {sum(removed.values())} note(s) of disabled students: "
                f"{', '.join(removed)}"
            )

    # -- one deck -------------------------------------------------------------

    def _sync_deck(self, deck: _Deck, bar_start: int) -> None:
        """Synchronizes a deck and adds the result to the report, however it ends."""
        problem: str | None = None
        try:
            self._sync_notes(deck, bar_start)
        except OperationCancelled:
            problem = "Cancelled before it was finished. The rest follows next time."
            raise
        except RemoteDeckError as e:
            problem = "Synchronization failed"
            deck.stats.add_error(str(e))
            self._log(f"❌ {deck.name}: Sync failed - {e}")
        except Exception as e:
            problem = "Synchronization failed"
            add_debug_message(traceback.format_exc(), "SYNC")
            deck.stats.add_error(f"Unexpected error: {e!r}")
            self._log(f"🔥 {deck.name}: Unexpected error - {e!r}")
        else:
            if deck.stats.has_errors():
                problem = "Finished with errors"
                count = deck.stats.errors
                self._log(f"⚠️ {deck.name}: Finished with {count} error(s)")
            elif deck.stats.refused:
                self._log(f"⏸️ {deck.name}: Nothing was changed")
            else:
                self._log(f"✅ {deck.name}: Synchronization finished")
        finally:
            self.report.add_deck_result(
                DeckSyncResult(
                    deck_name=deck.name,
                    deck_key=deck.key,
                    deck_url=deck.url,
                    success=problem is None,
                    stats=deck.stats,
                    was_new_deck=deck.was_new,
                    error_message=problem,
                )
            )
            self.dialog.set_value(bar_start + _BAR_PER_DECK)

    def _sync_notes(self, deck: _Deck, bar_start: int) -> None:
        gid = choose_tab(self.col, deck.key)
        self._process_images(deck, gid)
        remote_deck = self._download_deck(deck, gid)
        former = deck.name
        before = local_deck(self.col, get_remote_decks()[deck.key])
        deck_id, deck.name, was_created = ensure_local_deck(
            self.col, deck.key, remote_deck
        )
        if before and before["id"] != deck_id:
            self._log(f"↪️ {deck.name}: Goes on instead of '{before['name']}'")
            deck.stats.warnings.append(
                f"The spreadsheet has more of the questions in '{deck.name}' now than of "
                f"those in '{before['name']}'. So it goes on with that deck, and the other one "
                f"stays as it is."
            )
        if was_created:
            self._log(f"♻️ Deck created again: '{deck.name}'")
            if self.col.decks.by_name(former) and former != deck.name:
                deck.stats.warnings.append(
                    f"'{former}' is not the deck of this spreadsheet any more. So it has "
                    f"one of its own now, '{deck.name}'."
                )

        self._log(f"⚙️ {deck.name}: Processing data...")

        def show_progress(done: int, total: int) -> None:
            value = bar_start + _BAR_PER_DECK * done // total
            if value > self.dialog.bar.value():
                self.dialog.set_value(value)
                self._check_cancelled()

        note_sync = NoteSync(
            self.col,
            remote_deck,
            deck.url,
            self._confirm_deletion,
            self._confirm_replacement,
            show_progress,
        )
        note_sync.stats.warnings.extend(deck.stats.warnings)
        deck.stats = note_sync.stats
        try:
            note_sync.run()
        finally:
            # Some of their notes may exist even if the rest failed.
            update_student_sync_history(note_sync.synced_students)
        deck.was_new = update_deck_sync_status(deck.url)

    def _process_images(self, deck: _Deck, gid: str | None) -> None:
        if not get_image_processor_config()["enabled"]:
            return
        self._log(f"📸 {deck.name}: Processing images...")
        try:
            message = process_images(deck.url, gid, self._is_cancelled)
            self._log(f"📸 {deck.name}: {message}")
        except ImageProcessorError as e:
            deck.stats.warnings.append(f"Not all images were processed. {e}")
            self._log(f"⚠️ {deck.name}: Not all images were processed. {e}")

    def _download_deck(self, deck: _Deck, gid: str | None) -> RemoteDeck:
        """Downloads a tab. If the spreadsheet was renamed, the deck is renamed too."""
        self._log(f"📥 {deck.name}: Downloading data...")
        remote_deck: RemoteDeck
        remote_deck, title = run_off_thread(
            _download,
            download_settings_for(deck.url, gid),
            is_cancelled=self._is_cancelled,
        )
        self._check_cancelled()
        if renamed := apply_remote_title(self.col, deck.url, title):
            self._log(f"🏷️ {renamed[0]} → {renamed[1]}: Name updated automatically")
        return remote_deck

    def _confirm_deletion(
        self, deck_name: str, count: int, total: int, disabled: list[str]
    ) -> bool:
        return StyledMessageBox.question(
            self.dialog,
            "Delete Notes?",
            f"The spreadsheet no longer contains {count} of the {total} notes in "
            f"'{deck_name}'{disabled_students_hint(disabled)}.\n\n"
            f"Delete them, with their review history?",
            detailed_text=(
                "This is right if you removed those rows, or students, on purpose.\n\n"
                "If something went wrong in the spreadsheet, or the rows only have other IDs "
                "now, keep the notes, correct the spreadsheet and synchronize again.\n\n"
                "If the rows are in another tab now, keep the notes, too. Then disconnect this "
                "deck without deleting its local data, and add that tab. The notes go on there "
                "with their review history, if the rows have the same IDs, and you have not "
                "studied them there yet.\n\n"
                f"If they are those of another spreadsheet, or a copy you made in Anki, "
                f"keep them. They get the tag '{KEPT_TAG}', so that you find them in the "
                f"Browser. Move them to a deck of their own: there, they stay as they are, "
                f"and you are not asked again."
            ),
            yes_text=f"DELETE {count} NOTE{'' if count == 1 else 'S'}",
            no_text="KEEP NOTES",
            destructive=True,
        )

    def _confirm_replacement(self, deck_name: str, count: int, reason: str) -> bool:
        question = _REPLACEMENTS[reason]
        return StyledMessageBox.question(
            self.dialog,
            question.title,
            question.text.format(count=count, deck=deck_name),
            detailed_text=question.details,
            yes_text=question.yes,
            no_text=question.no,
            destructive=True,
        )

    # -- after the decks ------------------------------------------------------

    def _finalize(self) -> None:
        """Tidies up, also after a sync that was cancelled."""
        self._step("Removing empty subdecks", self._remove_empty_subdecks)
        self._step("Configuring the deck options", self._apply_deck_options)
        self._log("🔄 Refreshing interface...")
        mw.reset()

    def _remove_empty_subdecks(self) -> None:
        self._log("🧹 Cleaning up empty subdecks...")
        remote_decks = get_remote_decks()
        anki_ops.remove_empty_decks(
            self.col,
            [did for deck_key in remote_decks for did in own_area(self.col, deck_key)],
            keep=local_deck_ids(self.col).values(),
        )

    def _apply_deck_options(self) -> None:
        self._log("⚙️ Configuring deck options...")
        result = apply_automatic_deck_options_system()
        self.report.errors.extend(
            f"Deck options: {error}" for error in result["errors"]
        )

    def _result_title(self) -> str:
        report = self.report
        if report.was_cancelled:
            title = "🛑 Synchronization Cancelled"
        elif report.is_complete:
            title = "✅ Synchronization Complete!"
        elif report.has_failed:
            title = "❌ Synchronization Failed"
        else:
            title = "⚠️ Synchronization Completed with Issues"
        return (
            f"{title}\nResults: {report.successful_decks}/{report.total_decks} decks "
            f"synchronized without errors."
        )
