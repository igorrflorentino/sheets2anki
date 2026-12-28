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
import math
import os
import tempfile
import zipfile
from collections.abc import Iterable
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from dataclasses import replace
from datetime import datetime
from functools import partial
from pathlib import Path
from typing import Any

from . import anki_ops
from . import naming
from .compat import mw
from .decks import local_deck
from .decks import local_deck_ids
from .decks import own_area
from .decks import relink_local_decks
from .note_types import note_type_kinds
from .note_types import update_existing_note_type_templates
from .templates_and_definitions import identifier

try:
    from .config_manager import DEFAULT_CONFIG
    from .config_manager import SECRET_SETTINGS
    from .config_manager import complete_meta
    from .config_manager import get_auto_backup_config
    from .config_manager import get_auto_backup_directory
    from .config_manager import get_meta
    from .config_manager import get_meta_or_defaults
    from .config_manager import known_decks
    from .config_manager import remember_unknown_decks
    from .config_manager import restore_meta
    from .config_manager import set_local_deck
    from .config_manager import undone_on_failure
    from .debug import add_debug_message
except ImportError:  # pragma: no cover - direct import
    from config_manager import DEFAULT_CONFIG
    from config_manager import SECRET_SETTINGS
    from config_manager import complete_meta
    from config_manager import get_auto_backup_config
    from config_manager import get_auto_backup_directory
    from config_manager import get_meta
    from config_manager import get_meta_or_defaults
    from config_manager import known_decks
    from config_manager import remember_unknown_decks
    from config_manager import restore_meta
    from config_manager import set_local_deck
    from config_manager import undone_on_failure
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

    They are all cards below the root deck and, where the user moved the deck of one of
    these spreadsheets somewhere else, the cards the add-on created in it. The others are
    the user's own.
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
    col, meta = _collection(), get_meta()
    target = Path(path)
    unfinished = target.with_suffix(".tmp")
    with tempfile.TemporaryDirectory() as folder:
        deck_path = Path(folder) / DECK_FILE
        has_deck = with_deck and _export_decks(col, known_decks(meta), deck_path)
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
    # Why some cards do not have the restored settings yet. The next sync applies them.
    problems: tuple[str, ...] = ()
    # The backup had mobile support turned on, and it was not restored.
    lacks_mobile_support: bool = False


def _with_current_secrets(stored: dict[str, Any]) -> dict[str, Any]:
    """
    Returns the section ``config`` of a backup with the present API keys.

    Backups of older versions contain keys. They are only used where there is none now.
    """
    current = get_meta()["config"]
    config = copy.deepcopy(stored)
    for name in SECRET_SETTINGS:
        config[name] = (
            {**stored[name], **current[name]}  # one key for each service
            if isinstance(stored[name], dict)
            else current[name] or stored[name]
        )
    if current["ai_assistance_api_keys"] and not _is_key_in_cards(current):
        # The user may have turned this off to protect the key.
        config["ai_assistance_mobile_enabled"] = False
    return config


def _is_key_in_cards(config: dict[str, Any]) -> bool:
    names = ("ai_assistance_enabled", "ai_assistance_mobile_enabled")
    return all(config[name] for name in names)


def _with_ids_of(other: dict[str, Any], deck_info: dict[str, Any]) -> dict[str, Any]:
    """
    Adds the local decks and note types a spreadsheet has at another time: those in the
    backup come back, and those of today may be in another profile of Anki, which has the
    same settings.
    """
    if deck_info.get("sheet_gid") != other.get("sheet_gid"):
        return deck_info  # Those are for the rows of another tab.
    ids = {
        *deck_info["other_deck_ids"],
        *other["other_deck_ids"],
        other["local_deck_id"],
    }
    return {
        **deck_info,
        "other_deck_ids": sorted(ids - {deck_info["local_deck_id"], None}),
        "note_types": {**other["note_types"], **deck_info["note_types"]},
    }


def _settings_to_restore(stored: dict[str, Any]) -> dict[str, Any]:
    """
    Returns the settings of a backup, and with them what it cannot know: the present API
    keys, the spreadsheets that were connected since, and what they have in Anki now.
    """
    current = get_meta()
    now, then = known_decks(current), known_decks(stored)
    decks, disconnected = (
        {
            key: _with_ids_of(
                now.get(key, info), _with_ids_of(then.get(key, info), info)
            )
            for key, info in {**current[section], **stored[section]}.items()
        }
        for section in ("decks", "disconnected_decks")
    )
    groups = {**current["options_groups"]}
    for purpose, ids in stored["options_groups"].items():
        # The last one that exists is in use: that of the backup, if the decks come back.
        groups[purpose] = [i for i in groups.get(purpose, ()) if i not in ids] + ids
    return copy.deepcopy(
        {
            **stored,
            "config": _with_current_secrets(stored["config"]),
            "decks": decks,
            "disconnected_decks": {
                key: info for key, info in disconnected.items() if key not in decks
            },
            "options_groups": groups,
        }
    )


def _create_safety_backup(stored: dict[str, Any], with_deck: bool) -> str:
    """
    Saves the present state.

    Args:
        stored: The settings in the backup that is about to be restored.
    """
    # Settings that are damaged beyond repair are what a restore has to fix. From here on,
    # they count as the defaults.
    meta = get_meta_or_defaults()
    # Then, or if the add-on was installed again, only the backup knows which decks in
    # Anki are those of a spreadsheet.
    remember_unknown_decks(meta, known_decks(stored))
    restore_meta(meta)
    try:
        path, _ = create_backup_in_folder(SAFETY, with_deck)
        return path
    except Exception as e:
        raise BackupError(
            f"Nothing was restored, because the current state could not be saved "
            f"first: {e}"
        ) from e


def _apply_to_cards(col: Any, stored: dict[str, Any], restored: Restored) -> Restored:
    """
    Brings the cards up to date with the settings that were restored.

    Args:
        stored: The settings in the backup.
        restored: The result so far. The restore itself is complete, whatever happens here.
    """
    try:
        _, problems = update_existing_note_type_templates(col, may_add_fields=False)
    except Exception as e:
        problems = [str(e) or repr(e)]
    is_on = _is_key_in_cards(get_meta()["config"])
    return replace(
        restored,
        problems=tuple(problems),
        lacks_mobile_support=_is_key_in_cards(stored["config"]) and not is_on,
    )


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
        safety_backup = _create_safety_backup(contents.settings, with_deck=False)
        restore_meta(_settings_to_restore(contents.settings))
        relink_local_decks(col)
    _log(f"Settings restored from {path}")
    return _apply_to_cards(col, contents.settings, Restored(safety_backup))


class _ImportFailed(BackupError):
    """Anki could not import the decks, or not without damage."""

    def __init__(self, reason: object) -> None:
        super().__init__(
            f"The decks in the backup cannot be imported. It may be damaged.\n\n{reason}"
        )


def _import_decks(col: Any, path: str, merge_note_types: bool) -> None:
    """
    Imports an Anki package.

    Args:
        merge_note_types: Adapt the note types that changed since the backup, for example
            because the user added a field. Otherwise Anki adds those of the backup under
            another name, and leaves notes alone that have another note type now.

    Raises:
        _ImportFailed: What was changed has to be undone.
    """
    from anki.collection import ImportAnkiPackageOptions
    from anki.collection import ImportAnkiPackageRequest
    from anki.import_export_pb2 import IMPORT_ANKI_PACKAGE_UPDATE_CONDITION_IF_NEWER

    options = ImportAnkiPackageOptions(
        merge_notetypes=merge_note_types,
        update_notes=IMPORT_ANKI_PACKAGE_UPDATE_CONDITION_IF_NEWER,
        with_scheduling=True,
        with_deck_configs=True,
    )
    request = ImportAnkiPackageRequest(package_path=path, options=options)
    before = dict(col.db.all("select id, mid from notes"))
    try:
        col.import_anki_package(request)
    except Exception as e:
        raise _ImportFailed(e) from e
    after = dict(col.db.all("select id, mid from notes"))
    if any(after.get(note) != note_type for note, note_type in before.items()):
        # Anki makes one note type of both, with the fields and cards of each of them.
        raise _ImportFailed("Some notes would get another note type.")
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
    Returns what the add-on made its cards from: the spreadsheet, or the deck if that is
    not known, the key of the note, and the number of the card in the note.

    Notes without a key are not from a spreadsheet, whatever their note type is.
    """
    deck_keys = {
        deck_id: deck_key
        for deck_key in known_decks(get_meta())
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


def _make_room(col: Any, settings: dict[str, Any], in_backup: dict[str, str]) -> None:
    """
    Renames the local decks of other spreadsheets that have the name of one in the backup.
    Anki goes by the name, and would put the cards of both into the same deck.
    """
    names = {name.casefold() for name in in_backup.values()}
    for key, info in known_decks(settings).items():
        deck = local_deck(col, info)
        if key in in_backup or deck is None:
            continue
        name, number = deck["name"], 1
        while name.casefold() in names or (number > 1 and col.decks.by_name(name)):
            number += 1
            name = f"{deck['name']}_{number}"
        if number > 1:
            col.decks.rename(deck, name)


def _expect_content_for(col: Any, card_ids: set[int]) -> None:
    """
    Lets a package replace the content of the notes these cards belong to, if they stay
    because of another card.

    Anki only does so if the note in the package was changed later. So these get a time
    before all others, and the rest of the user's notes is not touched.
    """
    notes = {
        (note_id,)
        for card_id, note_id in col.db.all("select id, nid from cards")
        if card_id in card_ids
    }
    col.db.executemany("update notes set mod = -mod where id = ?", list(notes))


def _keep_other_content(col: Any) -> None:
    """Puts back the time of those notes that were not in the package."""
    col.db.execute("update notes set mod = -mod where mod < 0")


@dataclass(frozen=True)
class _Plan:
    """What a full restore has to replace."""

    settings: dict[str, Any]
    names: dict[str, str]  # of the local decks in the backup, by spreadsheet
    decks: list[int]  # those of today, with their subdecks, wherever they are
    cards: set[int]
    # Those of them the add-on has created since the backup for the same spreadsheets
    new_cards: set[int]
    origins: dict[int, tuple[str | int, str, int]]


def _plan(col: Any, contents: Contents) -> _Plan:
    """Finds out what the backup replaces, as long as nothing has changed yet."""
    spreadsheets = known_decks(contents.settings)
    origins = _origins(col)
    # The id of a card is the time when it was created, in milliseconds.
    created = math.inf if contents.created is None else contents.created * 1000
    connected = contents.settings["decks"]
    return _Plan(
        settings=_settings_to_restore(contents.settings),
        names={
            key: info["local_deck_name"]
            for key, info in spreadsheets.items()
            if info["local_deck_id"]  # It existed.
        },
        decks=[deck_id for key in spreadsheets for deck_id in own_area(col, key)],
        cards=_covered_cards(col, spreadsheets),
        new_cards={
            card
            for card, (origin, _, _) in origins.items()
            if origin in connected and card > created
        },
        origins=origins,
    )


def _replace_everything(
    col: Any, plan: _Plan, package: str, keep: set[int], merge_note_types: bool
) -> None:
    """
    Replaces decks and settings. Only complete if nothing is raised.

    Args:
        package: Path of the Anki package in the backup.
        keep: Cards that are left alone, because they are not in the backup.
        merge_note_types: See ``_import_decks``.

    Raises:
        _CardsNotInBackup: There are more of them.
        _ImportFailed: It may work without merging the note types.
    """
    _expect_content_for(col, plan.cards)
    # Anki only restores the review history of a card that does not exist.
    col.remove_cards_and_orphaned_notes(list(plan.cards - keep))
    anki_ops.remove_decks(col, _root_tree(col), keep)
    _make_room(col, plan.settings, plan.names)
    _import_decks(col, package, merge_note_types)
    _keep_other_content(col)
    restore_meta(plan.settings)
    relink_local_decks(col, plan.names)
    # Those that were renamed since the backup are empty now.
    left = [deck_id for deck_id in plan.decks if anki_ops.own_deck(col, deck_id)]
    anki_ops.remove_empty_decks(col, left, keep=local_deck_ids(col).values())

    # A restore is often meant to get rid of what the add-on has created since then, and the
    # next synchronization creates it again. So that does not count as lost.
    lost = plan.cards - set(col.db.list("select id from cards")) - plan.new_cards
    if lost:
        # Decks that were created again, or on another computer, have other ids.
        restored = set(_origins(col).values())
        lost = {card for card in lost if plan.origins.get(card) not in restored}
    if lost:
        raise _CardsNotInBackup(lost)


def _replace_what_is_in_backup(col: Any, contents: Contents, package: str) -> int:
    """
    Replaces decks and settings. If something is raised, the decks are as before.

    A backup does not always have every card that existed when it was made: older versions
    left out those that were in a filtered deck, or in a deck outside of the root deck.
    And the user may have added cards of their own since. All of these stay.

    Returns:
        Number of cards that stayed.
    """
    plan = _plan(col, contents)
    keep: set[int] = set()
    merge = True
    try:
        while True:
            try:
                col.db.transact(
                    partial(_replace_everything, col, plan, package, keep, merge)
                )
                return len(keep)
            except _CardsNotInBackup as e:
                # Only the import could tell what is in the package.
                if e.card_ids <= keep:
                    raise
                keep.update(e.card_ids)
            except _ImportFailed:
                # A note that stays has another note type than in the backup, for example
                # because its question became a cloze. Anki cannot merge the two.
                if not merge:
                    raise
                merge = False
            finally:
                anki_ops.reread_note_types(col)
    finally:
        # "Undo" would only bring back the decks, without the settings they belong to.
        anki_ops.forget_undo_history(col)


def restore_backup(path: str | Path) -> Restored:
    """
    Restores a complete backup: replaces the decks and the settings, and applies the
    settings to the cards.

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
    with tempfile.TemporaryDirectory() as folder, undone_on_failure():
        with _open(path) as archive:
            package = archive.extract(DECK_FILE, folder)
        safety_backup = _create_safety_backup(contents.settings, with_deck=True)
        kept_cards = _replace_what_is_in_backup(col, contents, package)
    _log(f"Backup restored from {path}")
    restored = _apply_to_cards(
        col, contents.settings, Restored(safety_backup, kept_cards)
    )
    anki_ops.forget_undo_history(col)
    return restored
