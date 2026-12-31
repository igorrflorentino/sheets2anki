"""Debug logging for the Sheets2Anki addon.

Messages are only recorded while Debug Mode is on. They go to the console, to memory and
to a log file in the add-on folder, which is rotated so it cannot grow without limit.
"""

import contextlib
import os
import re
from datetime import datetime

from . import paths

MAX_LOG_BYTES = 5 * 1024 * 1024
_OLD = ".old"  # added to the name of the log when it gets too long
# Such a link is enough to open a shared spreadsheet, or to run the script of the image
# processor, so logs only keep its start: users attach these files to public bug reports.
_LINK_ID = re.compile(
    r"(/(?:spreadsheets/(?:u/\d+/)?d/(?:e/)?|macros/(?:[^/\s]+/)*?s/))([\w-]{4})[\w-]+"
)
_KEY_PARAM = re.compile(r"([?&]key=)[^&\s]+")


def redact(message: str) -> str:
    """Hides the ids of spreadsheets and scripts, and API keys, in a log message."""
    message = _LINK_ID.sub(r"\1\2…", message)
    return _KEY_PARAM.sub(r"\1…", message)


class DebugManager:
    """Centralized debug manager for Sheets2Anki."""

    def __init__(self) -> None:
        self.messages: list[str] = []
        self.is_debug_enabled = False
        self._meta_signature: tuple[str, int, int] | None = None

    def refresh(self) -> bool:
        """Re-reads the Debug Mode setting if ``meta.json`` changed since last time."""
        path = paths.meta_path()
        try:
            stat = os.stat(path)
        except OSError:
            self._meta_signature = None
            self.is_debug_enabled = False
            return False
        signature = (path, stat.st_mtime_ns, stat.st_size)
        if signature != self._meta_signature:
            self._meta_signature = signature
            self.is_debug_enabled = self._read_setting()
        return self.is_debug_enabled

    @staticmethod
    def _read_setting() -> bool:
        from . import config_manager

        try:
            return bool(config_manager.get_meta()["config"]["debug"])
        except config_manager.MetaStoreError:
            return False

    def add_message(self, message: str, category: str = "DEBUG") -> None:
        """Records a message if Debug Mode is on."""
        if not self.refresh():
            return
        timestamp = datetime.now().strftime("%H:%M:%S.%f")[:-3]
        line = f"[{timestamp}] [{category}] {redact(message)}"
        self.messages.append(line)
        # A Windows console without Unicode support cannot print every message.
        with contextlib.suppress(OSError, ValueError):
            print(line)
        self._write(line + "\n")

    @staticmethod
    def _write(text: str) -> None:
        path = paths.debug_log_path()
        try:
            if os.path.exists(path) and os.path.getsize(path) > MAX_LOG_BYTES:
                os.replace(path, path + _OLD)
            with open(path, "a", encoding="utf-8") as f:
                f.write(text)
        except OSError as e:
            # Logging must never break a sync, and cannot log its own failure.
            print(f"[DEBUG_FILE] Error writing log: {e}")

    def initialize_log_file(self) -> None:
        """Starts a new session in the log file, if Debug Mode is on."""
        if not self.refresh():
            return
        from .config_manager import should_accumulate_logs

        if should_accumulate_logs() and os.path.exists(paths.debug_log_path()):
            line = "=" * 60
            self._write(f"\n{line}\n=== NEW DEBUG SESSION - {_now()} ===\n{line}\n")
        else:
            self.clear_log_file()

    def clear_log_file(self) -> bool:
        """
        Deletes everything that was logged.

        Returns:
            False if that was not possible.
        """
        path = paths.debug_log_path()
        try:
            for old in (path, path + _OLD):
                if os.path.exists(old):
                    os.remove(old)
        except OSError as e:
            print(f"[DEBUG_FILE] Error deleting log: {e}")
            return False
        self._write(f"=== SHEETS2ANKI DEBUG LOG - {_now()} ===\n")
        return True


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


debug_manager = DebugManager()


def add_debug_message(message: str, category: str = "DEBUG") -> None:
    """Records a debug message (does nothing unless Debug Mode is on)."""
    debug_manager.add_message(message, category)


def is_debug_enabled() -> bool:
    """Checks if Debug Mode is on."""
    return debug_manager.refresh()


def clear_debug_messages() -> None:
    """Clears the messages kept in memory."""
    debug_manager.messages.clear()


def initialize_debug_log() -> None:
    """Starts a new session in the log file."""
    debug_manager.initialize_log_file()


def get_debug_log_path() -> str:
    """Returns the debug log file path."""
    return paths.debug_log_path()


def clear_debug_log() -> bool:
    """Deletes everything that was logged. Returns False if that was not possible."""
    return debug_manager.clear_log_file()
