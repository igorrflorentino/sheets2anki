"""Backups: creating, listing and restoring them.

A backup is a ZIP file with the settings and, if it is a complete one, the decks with
all cards, their review history and media as an Anki package:

- ``backup_info.json``: version of the format and what the file contains;
- ``config/meta.json``: the add-on's sections of ``meta.json``, without API keys;
- ``sheets2anki_deck.apkg``: the decks.

Everything here reports failure by raising. A backup that silently misses something is
worse than none, because the user finds out when it is needed.
"""

import copy
import json
import os
import tempfile
import zipfile
from collections.abc import Iterable
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from . import anki_ops
from . import naming
from .compat import mw
from .decks import own_area
from .decks import relink_local_decks

try:
    from .config_manager import DEFAULT_CONFIG
    from .config_manager import SECRET_SETTINGS
    from .config_manager import complete_meta
    from .config_manager import get_auto_backup_config
    from .config_manager import get_auto_backup_directory
    from .config_manager import get_meta
    from .config_manager import get_meta_or_defaults
    from .config_manager import restore_meta
    from .debug import add_debug_message
except ImportError:  # pragma: no cover - direct import
    from config_manager import DEFAULT_CONFIG
    from config_manager import SECRET_SETTINGS
    from config_manager import complete_meta
    from config_manager import get_auto_backup_config
    from config_manager import get_auto_backup_directory
    from config_manager import get_meta
    from config_manager import get_meta_or_defaults
    from config_manager import restore_meta
    from debug import add_debug_message

FORMAT_VERSION = "2.0"
INFO_FILE = "backup_info.json"
SETTINGS_FILE = "config/meta.json"
DECK_FILE = "sheets2anki_deck.apkg"

AUTO = "auto"
MANUAL = "manual"
SAFETY = "safety"
KINDS = (AUTO, MANUAL, SAFETY)
_PREFIX = "sheets2anki_backup_"


class BackupError(Exception):
    """A backup could not be created or restored. The message is meant for the user."""


def _log(message: str) -> None:
    add_debug_message(message, "BACKUP")


def _collection() -> Any:
    if not mw or not mw.col:
        raise BackupError("Anki is not ready. Please try again in a few moments.")
    return mw.col


# =============================================================================
# CREATING
# =============================================================================


def _root_tree(col: Any) -> list[int]:
    root = col.decks.by_name(naming.ROOT_DECK)
    return anki_ops.deck_tree_ids(col, root["id"]) if root else []


def _covered_decks(col: Any, deck_keys: Iterable[str]) -> set[int]:
    """Returns the root deck and the given connected decks, wherever they are now."""
    decks = set(_root_tree(col))
    for deck_key in deck_keys:
        decks.update(own_area(col, deck_key))
    return decks


def _export_decks(col: Any, deck_keys: Iterable[str], path: Path) -> bool:
    """
    Exports the decks as an Anki package.

    Returns:
        False if there are no cards to export.
    """
    from anki.cards import CardId
    from anki.collection import CardIdsLimit
    from anki.collection import ExportAnkiPackageOptions

    card_ids = anki_ops.card_ids_in_decks(col, _covered_decks(col, deck_keys))
    if not card_ids:
        return False
    col.export_anki_package(
        out_path=str(path),
        options=ExportAnkiPackageOptions(
            with_scheduling=True, with_deck_configs=True, with_media=True, legacy=False
        ),
        limit=CardIdsLimit([CardId(card_id) for card_id in card_ids]),
    )
    return True


def _settings_to_save(col: Any, meta: dict[str, Any]) -> dict[str, Any]:
    settings = {section: copy.deepcopy(meta[section]) for section in DEFAULT_CONFIG}
    for name in SECRET_SETTINGS:
        settings["config"].pop(name)
    # After a restore the decks have new ids, and only the name finds them again.
    for deck_info in settings["decks"].values():
        deck = anki_ops.own_deck(col, deck_info.get("local_deck_id"))
        if deck:
            deck_info["local_deck_name"] = deck["name"]
    return settings


def _write_backup(
    col: Any, meta: dict[str, Any], target: Path, with_deck: bool
) -> bool:
    """See ``create_backup``."""
    unfinished = target.with_suffix(".tmp")
    with tempfile.TemporaryDirectory() as folder:
        deck_path = Path(folder) / DECK_FILE
        has_deck = with_deck and _export_decks(col, meta["decks"], deck_path)
        info = {
            "version": FORMAT_VERSION,
            "created_at": datetime.now().isoformat(),
            "apkg_included": has_deck,
            "config_only": not with_deck,
        }
        settings = _settings_to_save(col, meta)
        try:
            with zipfile.ZipFile(unfinished, "w", zipfile.ZIP_DEFLATED) as archive:
                archive.writestr(INFO_FILE, json.dumps(info, indent=2))
                archive.writestr(
                    SETTINGS_FILE, json.dumps(settings, indent=2, ensure_ascii=False)
                )
                if has_deck:
                    archive.write(deck_path, DECK_FILE)
            os.replace(unfinished, target)
        finally:
            unfinished.unlink(missing_ok=True)
    _log(f"Backup created: {target}")
    return has_deck


def create_backup(path: str | Path, with_deck: bool) -> bool:
    """
    Creates a backup.

    Args:
        with_deck: Make a complete backup: save the decks, not only the settings.

    Returns:
        Whether the backup contains decks. False if there are none yet.

    Raises:
        Exception: No backup was created.
    """
    return _write_backup(_collection(), get_meta(), Path(path), with_deck)


def _new_path(kind: str, with_deck: bool) -> Path:
    content = "full" if with_deck else "simple"
    name = f"{_PREFIX}{kind}_{content}_{datetime.now():%Y%m%d_%H%M%S}"
    folder = Path(get_auto_backup_directory())
    path = folder / f"{name}.zip"
    number = 1
    while path.exists():
        number += 1
        path = folder / f"{name}_{number}.zip"
    return path


def create_backup_in_folder(kind: str, with_deck: bool) -> tuple[str, bool]:
    """
    Creates a backup in the backup folder.

    Args:
        kind: ``AUTO``, ``MANUAL`` or ``SAFETY``.
        with_deck: See ``create_backup``.

    Returns:
        ``(path, has_deck)``

    Raises:
        Exception: No backup was created.
    """
    path = _new_path(kind, with_deck)
    return str(path), create_backup(path, with_deck)


def create_auto_backup() -> str | None:
    """
    Creates the backup before a sync, and deletes the oldest automatic ones.

    Returns:
        Path of the backup, or None if automatic backups are turned off.

    Raises:
        Exception: No backup was created.
    """
    config = get_auto_backup_config()
    if not config["enabled"]:
        return None
    path, _ = create_backup_in_folder(AUTO, config["type"] == "complete")
    _rotate(Path(path).parent, max(1, int(config["max_files"])))
    return path


def _rotate(folder: Path, max_files: int) -> None:
    """Deletes the oldest automatic backups. Manual and safety backups stay."""
    backups = sorted(
        folder.glob(f"{_PREFIX}{AUTO}_*.zip"),
        key=lambda path: path.stat().st_mtime,
        reverse=True,
    )
    for path in backups[max_files:]:
        try:
            path.unlink()
        except OSError as e:
            _log(f"Cannot delete the old backup {path.name}: {e}")


# =============================================================================
# READING
# =============================================================================


@dataclass(frozen=True)
class Contents:
    """What is in a backup file."""

    settings: dict[str, Any]  # went through ``complete_meta``
    has_deck: bool


def read_backup(path: str | Path) -> Contents:
    """
    Reads and checks a backup.

    Raises:
        BackupError: The file is damaged, or no backup at all.
    """
    try:
        with zipfile.ZipFile(path) as archive:
            info = json.loads(archive.read(INFO_FILE))
            settings = json.loads(archive.read(SETTINGS_FILE))
            has_deck = DECK_FILE in archive.namelist()
    except OSError as e:
        raise BackupError(f"The backup file cannot be read: {e}") from e
    except (KeyError, ValueError, zipfile.BadZipFile) as e:
        raise BackupError("This is not a Sheets2Anki backup, or it is damaged.") from e
    if not isinstance(info, dict) or not isinstance(settings, dict):
        raise BackupError("This is not a Sheets2Anki backup, or it is damaged.")
    if info.get("version") != FORMAT_VERSION:
        raise BackupError("The backup was made by an incompatible version.")
    if info.get("apkg_included") and not has_deck:
        raise BackupError(
            "The backup should contain decks, but they are missing. It is damaged."
        )
    return Contents(complete_meta(settings), has_deck)


@dataclass(frozen=True)
class BackupFile:
    """A backup in the backup folder."""

    path: Path
    kind: str
    has_deck: bool
    size: int
    created: datetime


@dataclass(frozen=True)
class FolderSummary:
    """The backup folder at a glance."""

    backups: list[BackupFile]  # newest first
    other_files: int

    def count(self, kind: str, has_deck: bool) -> int:
        """Returns the number of backups of a kind, complete or not."""
        return sum(b.kind == kind and b.has_deck == has_deck for b in self.backups)

    def size(self, *kinds: str) -> int:
        """Returns the size of all backups of these kinds, in bytes."""
        return sum(b.size for b in self.backups if b.kind in kinds)


def _kind_of(name: str) -> str:
    kinds = (kind for kind in (AUTO, SAFETY) if name.startswith(f"{_PREFIX}{kind}_"))
    return next(kinds, MANUAL)


def _describe(path: Path) -> BackupFile | None:
    if path.suffix != ".zip" or not path.name.startswith("sheets2anki_"):
        return None
    try:
        with zipfile.ZipFile(path) as archive:
            names = archive.namelist()
        status = path.stat()
    except (OSError, zipfile.BadZipFile):
        return None
    if INFO_FILE not in names:
        return None
    return BackupFile(
        path=path,
        kind=_kind_of(path.name),
        has_deck=DECK_FILE in names,
        size=status.st_size,
        created=datetime.fromtimestamp(status.st_mtime),
    )


def summarize_backup_folder() -> FolderSummary:
    """
    Lists the backups in the backup folder.

    Raises:
        OSError: The folder cannot be used.
    """
    files = [p for p in Path(get_auto_backup_directory()).iterdir() if p.is_file()]
    backups = [backup for backup in map(_describe, files) if backup]
    backups.sort(key=lambda backup: backup.created, reverse=True)
    return FolderSummary(backups, other_files=len(files) - len(backups))


def format_size(size: float) -> str:
    """Returns a size in bytes for people."""
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024:
            return f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} TB"


# =============================================================================
# RESTORING
# =============================================================================


def _with_current_secrets(settings: dict[str, Any]) -> dict[str, Any]:
    """Completes the settings of a backup with the API keys, which are not in it."""
    settings = copy.deepcopy(settings)
    current = get_meta_or_defaults()["config"]
    for name in SECRET_SETTINGS:
        # Backups of older versions do contain them.
        settings["config"][name] = settings["config"][name] or current[name]
    return settings


def _create_safety_backup(col: Any, with_deck: bool) -> str:
    try:
        path = _new_path(SAFETY, with_deck)
        # Damaged settings cannot be saved, and are what a restore has to fix.
        _write_backup(col, get_meta_or_defaults(), path, with_deck)
        return str(path)
    except Exception as e:
        raise BackupError(
            f"Nothing was restored, because the current state could not be saved "
            f"first: {e}"
        ) from e


@contextmanager
def _settings_undone_on_failure() -> Iterator[None]:
    """Puts the settings back if the block raises."""
    before = get_meta_or_defaults()
    try:
        yield
    except BaseException:
        if get_meta_or_defaults() != before:
            restore_meta(before)
        raise


def restore_settings(path: str | Path) -> str:
    """
    Restores the settings and the list of connected decks. Notes are not touched.

    Returns:
        Path of a backup of the settings as they were before.

    Raises:
        Exception: Nothing was changed.
    """
    col = _collection()
    contents = read_backup(path)
    safety_backup = _create_safety_backup(col, with_deck=False)
    with _settings_undone_on_failure():
        restore_meta(_with_current_secrets(contents.settings))
        relink_local_decks(col)
    _log(f"Settings restored from {path}")
    return safety_backup


def _import_decks(col: Any, path: str) -> None:
    from anki.collection import ImportAnkiPackageOptions
    from anki.collection import ImportAnkiPackageRequest
    from anki.import_export_pb2 import IMPORT_ANKI_PACKAGE_UPDATE_CONDITION_ALWAYS

    options = ImportAnkiPackageOptions(
        # Note types that changed since the backup are adapted, not duplicated.
        merge_notetypes=True,
        # Notes the user moved to a deck that is not replaced still get their content.
        update_notes=IMPORT_ANKI_PACKAGE_UPDATE_CONDITION_ALWAYS,
        with_scheduling=True,
        with_deck_configs=True,
    )
    col.import_anki_package(
        ImportAnkiPackageRequest(package_path=path, options=options)
    )


def _replace_everything(col: Any, contents: Contents, package: str) -> None:
    """Replaces decks and settings. Only complete if nothing is raised."""
    undo_step = col.add_custom_undo_entry("Restore Sheets2Anki backup")
    in_backup = contents.settings["decks"]
    connected = [key for key in get_meta_or_defaults()["decks"] if key in in_backup]
    anki_ops.remove_decks(col, _covered_decks(col, connected))
    _import_decks(col, package)
    # One step: undoing only the import would leave the user without any decks.
    col.merge_undo_entries(undo_step)
    restore_meta(_with_current_secrets(contents.settings))
    relink_local_decks(col, were_imported=True)


def restore_backup(path: str | Path) -> str:
    """
    Restores a complete backup: replaces the decks and the settings.

    Returns:
        Path of a complete backup of the state before.

    Raises:
        Exception: Nothing was changed.
    """
    col = _collection()
    contents = read_backup(path)
    if not contents.has_deck:
        raise BackupError(
            "This backup contains only settings, no decks. Nothing was changed. Use "
            "'Restore Settings' to restore it."
        )
    with tempfile.TemporaryDirectory() as folder:
        with zipfile.ZipFile(path) as archive:
            package = archive.extract(DECK_FILE, folder)
        safety_backup = _create_safety_backup(col, with_deck=True)
        with _settings_undone_on_failure():
            # A failure half way through must not leave the user without decks.
            col.db.transact(lambda: _replace_everything(col, contents, package))
    _log(f"Backup restored from {path}")
    return safety_backup
