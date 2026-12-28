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
from .note_types import note_type_kinds
from .templates_and_definitions import identifier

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


def _covered_cards(col: Any, deck_keys: Iterable[str]) -> set[int]:
    """
    Returns the cards a backup is about.

    They are all cards below the root deck and, where the user moved one of these decks
    somewhere else, the cards the add-on created in it. The others are the user's own.
    """
    cards = set(anki_ops.card_ids_in_decks(col, _root_tree(col)))
    note_types = note_type_kinds(col)
    for deck_key in deck_keys:
        area = own_area(col, deck_key)
        cards.update(anki_ops.card_ids_in_decks(col, area, note_types))
    return cards


def _export_decks(col: Any, deck_keys: Iterable[str], path: Path) -> bool:
    """
    Exports the decks as an Anki package.

    Returns:
        False if there are no cards to export.
    """
    from anki.cards import CardId
    from anki.collection import CardIdsLimit
    from anki.collection import ExportAnkiPackageOptions

    card_ids = _covered_cards(col, deck_keys)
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
            "created_at": datetime.now().astimezone().isoformat(),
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
        has_deck = DECK_FILE in archive.namelist()
    if not isinstance(info, dict) or not isinstance(settings, dict):
        raise BackupError("This is not a Sheets2Anki backup, or it is damaged.")
    if info.get("version") != FORMAT_VERSION:
        raise BackupError("The backup was made by an incompatible version.")
    if info.get("apkg_included") and not has_deck:
        raise BackupError(
            "The backup should contain decks, but they are missing. It is damaged."
        )
    return Contents(complete_meta(settings), has_deck, _created(info))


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
            names = archive.namelist()
            status = path.stat()
    except BackupError:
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


@dataclass(frozen=True)
class Restored:
    """The result of a restore."""

    safety_backup: str  # path of a backup of the state before
    kept_cards: int = 0  # cards that stayed although the backup does not have them


def _with_current_secrets(settings: dict[str, Any]) -> dict[str, Any]:
    """
    Completes the settings of a backup with the present API keys.

    Backups of older versions contain keys. They are only used where there is none now.
    """
    settings = copy.deepcopy(settings)
    current = get_meta_or_defaults()["config"]
    for name in SECRET_SETTINGS:
        stored = settings["config"][name]
        settings["config"][name] = (
            {**stored, **current[name]}  # one key for each service
            if isinstance(stored, dict)
            else current[name] or stored
        )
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


def restore_settings(path: str | Path) -> Restored:
    """
    Restores the settings and the list of connected decks. Notes are not touched.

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
    return Restored(safety_backup)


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
    request = ImportAnkiPackageRequest(package_path=path, options=options)
    try:
        col.import_anki_package(request)
    except Exception as e:
        raise BackupError(
            f"The decks in the backup cannot be imported. It may be damaged.\n\n{e}"
        ) from e
    anki_ops.reread_note_types(col)


class _CardsNotInBackup(BackupError):
    """Cards would be lost that are not in the backup."""

    def __init__(self, card_ids: set[int]) -> None:
        super().__init__(
            f"Nothing was restored, because {len(card_ids)} card(s) that are not in the "
            "backup would be lost."
        )
        self.card_ids = card_ids


def _origins(col: Any) -> dict[int, tuple[str | int, str, int]]:
    """
    Returns what the add-on made its cards from: the spreadsheet, or the deck if it is not
    connected, the key of the note, and the number of the card in the note.

    Notes without a key are not from a spreadsheet, whatever their note type is.
    """
    deck_keys = {
        deck_id: deck_key
        for deck_key in get_meta_or_defaults()["decks"]
        for deck_id in own_area(col, deck_key)
    }
    query = (
        "select c.id, case c.odid when 0 then c.did else c.odid end, c.ord, n.flds"
        " from cards c join notes n on n.id = c.nid where n.mid = ?"
    )
    origins: dict[int, tuple[str | int, str, int]] = {}
    for note_type_id in note_type_kinds(col):
        fields = [field["name"] for field in col.models.get(note_type_id)["flds"]]
        if identifier not in fields:
            continue
        position = fields.index(identifier)
        for card_id, deck_id, number, values in col.db.execute(query, note_type_id):
            key = values.split("\x1f")[position].strip()
            if key:
                deck = deck_keys.get(deck_id, deck_id)
                origins[card_id] = (deck, key, number)
    return origins


def _replace_everything(
    col: Any, contents: Contents, package: str, keep: set[int]
) -> None:
    """
    Replaces decks and settings. Only complete if nothing is raised.

    Args:
        keep: Cards that are left alone, because they are not in the backup.

    Raises:
        _CardsNotInBackup: There are more of them.
    """
    in_backup = contents.settings["decks"]
    connected = [key for key in get_meta_or_defaults()["decks"] if key in in_backup]
    cards = _covered_cards(col, connected)
    origins = _origins(col)
    # Anki only restores the review history of a card that does not exist.
    col.remove_cards_and_orphaned_notes(list(cards - keep))
    anki_ops.remove_decks(col, _root_tree(col), keep)
    _import_decks(col, package)
    restore_meta(_with_current_secrets(contents.settings))
    relink_local_decks(col, were_imported=True)

    lost = cards - set(col.db.list("select id from cards"))
    if contents.created is not None:
        # What the add-on has created since then goes: a restore is often meant to get rid
        # of it. The id of a card is the time when it was created, in milliseconds.
        lost -= {card for card in origins if card > contents.created * 1000}
    if lost:
        # Decks that were created again, or on another computer, have other ids.
        restored = set(_origins(col).values())
        lost = {card for card in lost if origins.get(card) not in restored}
    if lost:
        raise _CardsNotInBackup(lost)


def _replace_what_is_in_backup(col: Any, contents: Contents, package: str) -> int:
    """
    Replaces decks and settings, or changes nothing if something is raised.

    A backup does not always have every card that existed when it was made: older versions
    left out those that were in a filtered deck, or in a deck outside of the root deck.
    And the user may have added cards of their own since. All of these stay.

    Returns:
        Number of cards that stayed.
    """
    keep: set[int] = set()
    try:
        while True:
            try:
                with _settings_undone_on_failure():
                    col.db.transact(
                        lambda: _replace_everything(col, contents, package, keep)
                    )
                return len(keep)
            except _CardsNotInBackup as e:
                # Only the import could tell what is in the package.
                if e.card_ids <= keep:
                    raise
                keep.update(e.card_ids)
            finally:
                anki_ops.reread_note_types(col)
    finally:
        # "Undo" would only bring back the decks, without the settings they belong to.
        anki_ops.forget_undo_history(col)


def restore_backup(path: str | Path) -> Restored:
    """
    Restores a complete backup: replaces the decks and the settings.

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
        with _open(path) as archive:
            package = archive.extract(DECK_FILE, folder)
        safety_backup = _create_safety_backup(col, with_deck=True)
        kept_cards = _replace_what_is_in_backup(col, contents, package)
    _log(f"Backup restored from {path}")
    return Restored(safety_backup, kept_cards)
