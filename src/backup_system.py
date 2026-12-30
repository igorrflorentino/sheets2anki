"""Backups: creating, listing and restoring them.

A backup is a ZIP file with the settings and, if it is a complete one, the decks with
all cards, their review history and media as an Anki package:

- ``backup_info.json``: version of the format, what the file contains, and what the note
  types were made for (see ``note_type_marks``);
- ``config/meta.json``: the add-on's sections of ``meta.json``, without API keys;
- ``sheets2anki_deck.apkg``: the decks.

Everything here reports failure by raising. A backup that silently misses something is
worse than none, because the user finds out when it is needed.
"""

import contextlib
import copy
import json
import os
import sqlite3
import tempfile
import zipfile
from collections import defaultdict
from collections.abc import Collection
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from dataclasses import replace
from datetime import datetime
from functools import partial
from pathlib import Path
from typing import Any

from . import anki_ops
from .backup_decks import export_decks
from .backup_decks import replace_decks
from .backup_import import BackupError
from .backup_settings import changed_tabs
from .backup_settings import is_key_in_cards
from .backup_settings import learn_decks
from .backup_settings import settings_to_restore
from .backup_settings import tell_tabs_apart
from .backup_settings import with_former_links
from .backup_settings import with_present_tabs
from .compat import mw
from .decks import apply_marks
from .decks import local_deck
from .decks import relink_local_decks
from .later_notes import LaterNotes
from .note_type_marks import Mark
from .note_type_marks import Marks
from .note_type_marks import read_marks
from .note_type_marks import with_other_tabs
from .note_types import update_existing_note_type_templates

try:
    from .config_manager import DEFAULT_CONFIG
    from .config_manager import SECRET_SETTINGS
    from .config_manager import complete_meta
    from .config_manager import decks_by_tab
    from .config_manager import get_auto_backup_config
    from .config_manager import get_auto_backup_directory
    from .config_manager import get_meta
    from .config_manager import get_meta_or_defaults
    from .config_manager import known_decks
    from .config_manager import restore_meta
    from .config_manager import set_local_deck
    from .config_manager import undone_on_failure
    from .debug import add_debug_message
except ImportError:  # pragma: no cover - direct import
    from config_manager import DEFAULT_CONFIG
    from config_manager import SECRET_SETTINGS
    from config_manager import complete_meta
    from config_manager import decks_by_tab
    from config_manager import get_auto_backup_config
    from config_manager import get_auto_backup_directory
    from config_manager import get_meta
    from config_manager import get_meta_or_defaults
    from config_manager import known_decks
    from config_manager import restore_meta
    from config_manager import set_local_deck
    from config_manager import undone_on_failure
    from debug import add_debug_message

FORMAT_VERSION = "2.0"
INFO_FILE = "backup_info.json"
SETTINGS_FILE = "config/meta.json"
DECK_FILE = "sheets2anki_deck.apkg"
# The decks in packages of versions up to 3.0.3, which used Anki's old exporter
_OLD_COLLECTION = "collection.anki21"

AUTO = "auto"
MANUAL = "manual"
SAFETY = "safety"
KINDS = (AUTO, MANUAL, SAFETY)
_PREFIX = "sheets2anki_backup_"


# On Windows, a file stays as long as another program reads it, such as a virus scanner.
# Then the folder is not removed, but a backup or a restore has succeeded all the same.
_temporary_folder = partial(tempfile.TemporaryDirectory, ignore_cleanup_errors=True)


def _log(message: str) -> None:
    add_debug_message(message, "BACKUP")


def _collection() -> Any:
    if not mw or not mw.col:
        raise BackupError("Anki is not ready. Please try again in a few moments.")
    return mw.col


# =============================================================================
# CREATING
# =============================================================================


def _settings_to_save(col: Any, meta: dict[str, Any]) -> dict[str, Any]:
    settings = {section: copy.deepcopy(meta[section]) for section in DEFAULT_CONFIG}
    for name in SECRET_SETTINGS:
        settings["config"].pop(name)
    for deck_info in known_decks(settings).values():
        # After a restore the decks have new ids, and only the name finds them again. If
        # there is no deck, the name may belong to another one.
        deck = local_deck(col, deck_info)
        set_local_deck(
            deck_info,
            int(deck["id"]) if deck else None,
            deck["name"] if deck else deck_info["local_deck_name"],
        )
    return settings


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
    col = _collection()
    apply_marks(col)
    meta = get_meta()
    target = Path(path)
    unfinished = target.with_suffix(".tmp")
    with _temporary_folder() as folder:
        deck_path = Path(folder) / DECK_FILE
        has_deck = with_deck and export_decks(col, decks_by_tab(meta), deck_path)
        info = {
            "version": FORMAT_VERSION,
            "created_at": datetime.now().astimezone().isoformat(),
            "apkg_included": has_deck,
            "config_only": not with_deck,
            "note_type_marks": Marks(col).to_save(),
        }
        settings = _settings_to_save(col, meta)
        try:
            with zipfile.ZipFile(unfinished, "w", zipfile.ZIP_DEFLATED) as archive:
                archive.writestr(INFO_FILE, json.dumps(info, indent=2))
                archive.writestr(SETTINGS_FILE, json.dumps(settings, indent=2))
                if has_deck:
                    archive.write(deck_path, DECK_FILE)
            os.replace(unfinished, target)
        finally:
            unfinished.unlink(missing_ok=True)
    _log(f"Backup created: {target}")
    return has_deck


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
    _rotate(Path(path), config["max_files"])
    return path


def _rotate(newest: Path, max_files: int) -> None:
    """
    Deletes the oldest automatic backups. Manual and safety backups stay.

    Args:
        newest: The backup that was just made. It stays, too, even if the clock of the
            computer was wrong before, and the others seem to be newer.
    """
    backups = newest.parent.glob(f"{_PREFIX}{AUTO}_*.zip")
    others = sorted(
        (path for path in backups if path != newest and path.is_file()),
        key=lambda path: path.stat().st_mtime,
        reverse=True,
    )
    for path in others[max(0, max_files - 1) :]:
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
    created: float | None  # seconds since 1970, or None if it is not known
    marks: dict[str, Mark]  # of the note types, by id


@contextmanager
def _open(path: str | Path) -> Iterator[zipfile.ZipFile]:
    """Opens a backup. If it cannot be read, a ``BackupError`` says so."""
    try:
        with zipfile.ZipFile(path) as archive:
            yield archive
    except OSError as e:
        raise BackupError(f"The backup file cannot be read: {e}") from e
    except Exception as e:  # Which one it is depends on the byte that is damaged.
        raise BackupError("This is not a Sheets2Anki backup, or it is damaged.") from e


def _created(info: dict[str, Any]) -> float | None:
    try:
        # Older versions did not store the time zone. It is most likely the same.
        return datetime.fromisoformat(str(info.get("created_at"))).timestamp()
    except ValueError:
        return None


def read_backup(path: str | Path) -> Contents:
    """
    Reads and checks a backup.

    Raises:
        BackupError: The file is damaged, or no backup at all.
    """
    with _open(path) as archive:
        info = json.loads(archive.read(INFO_FILE))
        settings = json.loads(archive.read(SETTINGS_FILE))
        has_deck = _has_exported_decks(archive, info)
    if not isinstance(info, dict) or not isinstance(settings, dict):
        raise BackupError("This is not a Sheets2Anki backup, or it is damaged.")
    if info.get("version") != FORMAT_VERSION:
        raise BackupError("The backup was made by an incompatible version.")
    if info.get("apkg_included") and not has_deck:
        raise BackupError(
            "The backup should contain decks, but they are missing. It is damaged."
        )
    settings = complete_meta(settings)
    if has_deck and "addon_version" in info:  # Only versions up to 3.0.3 stored this.
        _correct_deck_names(settings, path)
    marks = read_marks(info.get("note_type_marks"))
    return Contents(settings, has_deck, _created(info), marks)


def _has_exported_decks(backup: zipfile.ZipFile, info: dict[str, Any]) -> bool:
    """
    Checks whether there are decks in a backup.

    If Anki could not export them, version 3.0.3 saved the part that there was, and reported
    success. The decks are complete if only pictures are missing. Otherwise, there is just a
    note that asks for a newer version of Anki, or nothing at all.

    Args:
        info: What the backup says about itself.
    """
    if DECK_FILE not in backup.namelist():
        return False
    if info.get("apkg_included"):
        return True
    with backup.open(DECK_FILE) as package:
        if not zipfile.is_zipfile(package):
            return False
        with zipfile.ZipFile(package) as archive:
            return _OLD_COLLECTION in archive.namelist()


def _correct_deck_names(settings: dict[str, Any], path: str | Path) -> None:
    """
    Stores in the settings of an old backup which decks it has, and what they were called.

    Older versions saved the names they had asked Anki for. If one was taken, or the user
    changed it, the deck had another one. And they only saved decks below the root deck.
    """
    try:
        names = _deck_names(path)
    except Exception as e:  # Which one it is depends on the byte that is damaged.
        _log(f"The names of the decks in {path} are not known: {e!r}")
        return
    for deck_info in known_decks(settings).values():
        deck_id = deck_info["local_deck_id"]
        name = names.get(deck_id)
        set_local_deck(
            deck_info,
            deck_id if name else None,
            name or deck_info["local_deck_name"],
        )


def _deck_names(path: str | Path) -> dict[int | None, str]:
    """Returns the names of the decks in a backup of an older version, by id."""
    with _temporary_folder() as folder:
        with _open(path) as archive:
            package = archive.extract(DECK_FILE, folder)
        with zipfile.ZipFile(package) as archive:
            collection = archive.extract(_OLD_COLLECTION, folder)
        with contextlib.closing(sqlite3.connect(collection)) as db:
            [(decks,)] = db.execute("select decks from col")
    return {int(deck_id): deck["name"] for deck_id, deck in json.loads(decks).items()}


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
        with _open(path) as archive:
            info = json.loads(archive.read(INFO_FILE))
            has_deck = _has_exported_decks(archive, info)
            status = path.stat()
    except BackupError:
        return None
    return BackupFile(
        path=path,
        kind=_kind_of(path.name),
        has_deck=has_deck,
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


@dataclass(frozen=True)
class Restored:
    """The result of a restore."""

    safety_backup: str  # path of a backup of the state before
    kept_cards: int = 0  # cards that stayed although the backup does not have them
    deleted_cards: int = 0  # cards that the add-on had created since the backup
    # Why some cards do not have the restored settings yet. The next sync applies them.
    problems: tuple[str, ...] = ()
    # The backup had mobile support turned on, and it was not restored.
    lacks_mobile_support: bool = False
    # Titles of the connected spreadsheets that have the link of the backup again, which may
    # lead to another tab than the one before
    other_links: tuple[str, ...] = ()
    # Titles of those that kept their link, which may lead to another tab than the one in the
    # backup, because their notes come from there now (see ``with_present_tabs``)
    kept_links: tuple[str, ...] = ()
    # Titles of those that have neither link now, but that of the tab which the notes in the
    # backup come from (see ``tell_tabs_apart``), or have gone on with
    new_links: tuple[str, ...] = ()
    # Titles of those that kept their present deck next to the one in the backup, because
    # that has other questions
    separate_decks: tuple[str, ...] = ()


def _prepare(
    col: Any, contents: Contents, with_deck: bool
) -> tuple[dict[str, Any], dict[str, Any], dict[str, str | None], str]:
    """
    Tells the present settings about all decks in a backup, and saves the present state.

    Args:
        with_deck: The decks are about to be replaced, too.

    Returns:
        ``(stored, before, tabs, path)``: the settings in the backup with the tabs of today
        (see ``with_present_tabs``), the present ones as they were before, the tabs that
        were connected (see ``_finish``), and the path of the safety backup.
    """
    marks = Marks(col)
    # Settings that are damaged beyond repair are what a restore has to fix. From here on,
    # they count as the defaults.
    present = get_meta_or_defaults()
    before = with_former_links(present, contents.settings)
    changed = _tabs(present).items() - _tabs(before).items()
    stored, before = tell_tabs_apart(contents.settings, before, marks)
    # Then, or if the add-on was installed again, only the backup knows which decks in
    # Anki are those of a spreadsheet.
    stored = with_present_tabs(stored, before, marks)
    restore_meta(before)
    later_notes = LaterNotes(col, before, stored, contents.created)
    meta = get_meta()
    learn_decks(meta, later_notes.without_replaced())
    restore_meta(meta)
    relink_local_decks(
        col, may_be_mixed=with_deck, is_replaced=later_notes.have_replaced
    )
    try:
        path, _ = create_backup_in_folder(SAFETY, with_deck)
    except Exception as e:
        raise BackupError(
            f"Nothing was restored, because the current state could not be saved "
            f"first: {e}"
        ) from e
    return stored, before, {**_tabs(before), **dict(changed)}, path


def _tabs(settings: dict[str, Any]) -> dict[str, str | None]:
    return {key: info["sheet_gid"] for key, info in settings["decks"].items()}


def _finish(
    col: Any,
    stored: dict[str, Any],
    tabs: dict[str, str | None],
    restored: Restored,
    separate: Collection[str] = (),
) -> Restored:
    """
    Brings the cards up to date with the settings that were restored, and compares these with
    those in the backup and with those before.

    Args:
        stored: The settings in the backup.
        tabs: Those that were connected before, by the key of the spreadsheet.
        restored: The result so far. The restore itself is complete, whatever happens here.
        separate: The tabs whose restored notes got a deck of their own.
    """
    try:
        meta, then = get_meta(), _tabs(stored)
        titles = defaultdict(list)
        for key, gid in _tabs(meta).items():
            changes = gid != tabs.get(key, gid), gid != then.get(key, gid)
            titles[changes].append(meta["decks"][key]["remote_deck_name"])
        restored = replace(
            restored,
            lacks_mobile_support=is_key_in_cards(stored["config"])
            and not is_key_in_cards(meta["config"]),
            other_links=tuple(titles[True, False]),
            kept_links=tuple(titles[False, True]),
            new_links=tuple(titles[True, True]),
            separate_decks=tuple(
                info["remote_deck_name"]
                for tab, info in decks_by_tab(meta).items()
                if tab in separate
            ),
        )
        _, problems = update_existing_note_type_templates(col, may_add_fields=False)
    except Exception as e:
        problems = [str(e) or repr(e)]
    return replace(restored, problems=tuple(problems))


def restore_settings(path: str | Path) -> Restored:
    """
    Restores the settings and the list of connected decks, and applies them to the cards.
    Notes and their review history are not touched.

    Raises:
        Exception: Nothing was changed.
    """
    col = _collection()
    contents = read_backup(path)
    with undone_on_failure():
        stored, _, tabs, safety_backup = _prepare(col, contents, with_deck=False)
        meta = settings_to_restore(get_meta(), stored, with_decks=False)
        restore_meta(meta)
        later_notes = LaterNotes(col, meta, stored, contents.created)
        relink_local_decks(col, is_replaced=later_notes.have_replaced)
    _log(f"Settings restored from {path}")
    return _finish(col, contents.settings, tabs, Restored(safety_backup))


def restore_backup(path: str | Path) -> Restored:
    """
    Restores a complete backup: replaces the decks and the settings, and applies the
    settings to the cards.

    Raises:
        Exception: Nothing was changed.
    """
    col = _collection()
    contents = read_backup(path)
    settings = contents.settings
    if not contents.has_deck:
        raise BackupError(
            "This backup contains only settings, no decks. Nothing was changed. Use "
            "'Restore Settings' to restore it."
        )
    # If the marks name a tab, some computer uses it. So does this one if its link names none.
    marks = Marks(col)
    left_tabs = {tab for tab in decks_by_tab(settings) if not marks.of(tab)}
    with _temporary_folder() as folder, undone_on_failure():
        with _open(path) as archive:
            package = archive.extract(DECK_FILE, folder)
        stored, before, tabs, safety_backup = _prepare(col, contents, with_deck=True)
        known_tabs = decks_by_tab(before).keys() | left_tabs
        marks_then = with_other_tabs(contents.marks, changed_tabs(settings, stored))
        replaced = replace_decks(
            col, stored, known_tabs, marks_then, contents.created, package
        )
    _log(f"Backup restored from {path}: {replaced}")
    restored = Restored(safety_backup, replaced.kept, replaced.deleted)
    restored = _finish(col, settings, tabs, restored, replaced.separate)
    # Only the last changes of the card templates are left there. The next synchronization
    # would make them again.
    with contextlib.suppress(Exception):
        anki_ops.forget_undo_history(col)
    return restored
