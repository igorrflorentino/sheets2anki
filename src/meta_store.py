"""Safe storage for ``meta.json``, used by ``config_manager`` only.

``meta.json`` holds every connected deck and the note type ids that tie Anki notes to
spreadsheet rows, so losing it costs the user their setup. This module guarantees that:

- a write is atomic: a crash leaves either the old file or the new one, never half;
- there is a copy of the last good file, used when the main one is damaged or has lost
  the add-on's data: Anki writes to the file too, and takes a damaged one for empty;
- a damaged file is never silently replaced by defaults: it is set aside, and writes are
  refused while there is nothing trustworthy to build on.
"""

import codecs
import contextlib
import json
import os
import shutil
import tempfile
import time
from collections.abc import Iterable
from collections.abc import Iterator
from typing import Any

from . import paths

# What the add-on keeps in the file. The rest belongs to Anki.
SECTIONS = ("config", "students", "decks", "disconnected_decks", "options_groups")
# On Windows a virus scanner or the search indexer may hold the file for an instant.
_REPLACE_ATTEMPTS = 5
_REPLACE_WAIT_SECONDS = 0.05


class MetaStoreError(Exception):
    """``meta.json`` could not be read or written safely."""


def _read_json(path: str) -> dict[str, Any]:
    # Some editors put a byte order mark in front.
    with open(path, encoding="utf-8-sig") as f:
        data = json.load(f)
    if not isinstance(data, dict):
        raise ValueError("the top level must be an object")
    return data


def _set_aside(path: str) -> None:
    """Keeps a copy of a damaged file next to the original."""
    shutil.copy2(path, f"{path}.corrupt-{time.strftime('%Y%m%d-%H%M%S')}")


def _has_settings(data: dict[str, Any]) -> bool:
    return any(section in data for section in SECTIONS)


def _read_copy() -> dict[str, Any] | None:
    """Returns the copy of ``meta.json``, or None if there is no usable one."""
    try:
        data = _read_json(paths.meta_copy_path())
    except (OSError, ValueError):
        return None
    return data if _has_settings(data) else None


def _write_copy(data: dict[str, Any]) -> None:
    path = paths.meta_copy_path()
    # Saving the file itself worked, so this is no reason to report a failure.
    with contextlib.suppress(OSError):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        _write_atomic(path, data)


def load() -> dict[str, Any] | None:
    """
    Reads ``meta.json``.

    Returns:
        The stored data, or None when there is no file yet.

    Raises:
        MetaStoreError: The file is damaged and there is no usable copy.
    """
    path = paths.meta_path()
    data: dict[str, Any] = {}
    try:
        data = _read_json(path)
    except FileNotFoundError:
        pass
    except OSError as e:
        raise MetaStoreError(f"Cannot read meta.json: {e}") from e
    except ValueError as damage:
        return _recover(path, damage)
    if not _has_settings(data) and (copy := _read_copy()):
        # The file was damaged, and Anki replaced it before the add-on could repair it.
        data = {**copy, **data}
        _repair(path, data)
    return data or None


def _recover(path: str, damage: Exception) -> dict[str, Any]:
    """Restores the last good copy after ``meta.json`` turned out to be damaged."""
    copy = _read_copy()
    if copy is None:
        raise MetaStoreError(
            f"meta.json is damaged ({damage}) and there is no usable copy of it. "
            f"Restore a Sheets2Anki backup, or delete {path} to start over."
        ) from damage
    _repair(path, copy)
    return copy


def _repair(path: str, data: dict[str, Any]) -> None:
    try:
        if os.path.exists(path):
            _set_aside(path)
        _write_atomic(path, data)
    except OSError as e:
        raise MetaStoreError(f"Cannot repair meta.json: {e}") from e


def check() -> None:
    """
    Repairs ``meta.json`` if necessary, and brings the copy up to date.

    To be called when Anki starts, before it writes to the file itself: it does so for
    example when it looks for updates of the add-ons.

    Raises:
        MetaStoreError: The file is damaged and there is no usable copy.
    """
    # If Anki ended in the middle of a restore, it is not known how far that got. Nothing is
    # put back, because the decks may be those of the backup already.
    _delete(_saved_files().values())
    data = load()
    if not data or not _has_settings(data):
        return
    if _has_byte_order_mark(paths.meta_path()):
        with contextlib.suppress(OSError):
            _write_atomic(paths.meta_path(), data)  # Anki cannot read such a file.
    if data != _read_copy():
        _write_copy(data)


def _has_byte_order_mark(path: str) -> bool:
    with open(path, "rb") as f:
        return f.read(len(codecs.BOM_UTF8)) == codecs.BOM_UTF8


def _saved_files() -> dict[str, str]:
    """Returns where ``undone_on_failure`` saves the files."""
    files = (paths.meta_path(), paths.meta_copy_path())
    return {path: f"{path}.before" for path in files}


@contextlib.contextmanager
def undone_on_failure() -> Iterator[None]:
    """
    Puts ``meta.json`` and its copy back exactly as they were if the block raises.

    They are saved before anything changes, so that this works on a full disk, too. And a
    file that is damaged stays so: it must not turn into one with the defaults, which
    looks like an installation without any decks.

    Raises:
        MetaStoreError: They could not be saved. The block did not run.
    """
    saved_files = _saved_files()
    existed = [path for path in saved_files if os.path.exists(path)]
    try:
        for path in existed:
            shutil.copy2(path, saved_files[path])
    except OSError as e:
        _delete(saved_files.values())
        raise MetaStoreError(f"Cannot save the present settings: {e}") from e
    try:
        yield
    except BaseException:
        for path, saved in saved_files.items():
            if path in existed:
                _replace(saved, path)
            else:
                _delete([path])
        raise
    _delete(saved_files.values())


def _delete(files: Iterable[str]) -> None:
    for path in files:
        with contextlib.suppress(OSError):
            os.unlink(path)


def _replace(source: str, target: str) -> None:
    for attempt in range(1, _REPLACE_ATTEMPTS + 1):
        try:
            os.replace(source, target)
            return
        except PermissionError:
            if attempt == _REPLACE_ATTEMPTS:
                raise
            time.sleep(_REPLACE_WAIT_SECONDS)


def _to_text(data: dict[str, Any]) -> str:
    text = json.dumps(data, indent=4, ensure_ascii=False)
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:  # half a character, which JSON allows and UTF-8 does not
        text = json.dumps(data, indent=4)
    return text


def _write_atomic(path: str, data: dict[str, Any]) -> None:
    folder = os.path.dirname(path)
    text = _to_text(data)
    fd, tmp = tempfile.mkstemp(prefix=".meta-", suffix=".tmp", dir=folder)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        _replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def save(data: dict[str, Any], replace_damaged: bool = False) -> None:
    """
    Writes ``meta.json`` atomically, and then the copy of it.

    Args:
        replace_damaged: Also write when the present file is damaged beyond repair. Only
            for data that does not depend on it, such as a restored backup.

    Raises:
        MetaStoreError: Nothing was written. The previous file is untouched.
    """
    path = paths.meta_path()
    is_damaged = False
    # Reading first refuses to overwrite a damaged file that could still be repaired.
    try:
        if data == load():
            return
    except MetaStoreError:
        if not replace_damaged:
            raise
        is_damaged = True
    try:
        if is_damaged:
            _set_aside(path)
        _write_atomic(path, data)
    except (OSError, TypeError, ValueError) as e:
        raise MetaStoreError(f"Cannot write meta.json: {e}") from e
    _write_copy(data)
