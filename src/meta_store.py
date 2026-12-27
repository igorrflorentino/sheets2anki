"""Safe storage for ``meta.json``, used by ``config_manager`` only.

``meta.json`` holds every connected deck and the note type ids that tie Anki notes to
spreadsheet rows, so losing it costs the user their setup. This module guarantees that:

- a write is atomic: a crash leaves either the old file or the new one, never half;
- the last good file is kept as ``meta.json.bak`` and used when the main one is damaged;
- a damaged file is never silently replaced by defaults: it is set aside, and writes are
  refused while there is nothing trustworthy to build on.
"""

import contextlib
import json
import os
import shutil
import tempfile
import time
from typing import Any

from . import paths

BACKUP_SUFFIX = ".bak"
# On Windows a virus scanner or the search indexer may hold the file for an instant.
_REPLACE_ATTEMPTS = 5
_REPLACE_WAIT_SECONDS = 0.05


class MetaStoreError(Exception):
    """``meta.json`` could not be read or written safely."""


def _read_json(path: str) -> dict[str, Any]:
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    if not isinstance(data, dict):
        raise ValueError("the top level must be an object")
    return data


def _set_aside(path: str) -> None:
    """Keeps a copy of a damaged file next to the original."""
    shutil.copy2(path, f"{path}.corrupt-{time.strftime('%Y%m%d-%H%M%S')}")


def load() -> dict[str, Any] | None:
    """
    Reads ``meta.json``.

    Returns:
        The stored data, or None when there is no file yet.

    Raises:
        MetaStoreError: The file is damaged and there is no usable backup.
    """
    path = paths.meta_path()
    if not os.path.exists(path):
        return None
    try:
        return _read_json(path)
    except OSError as e:
        raise MetaStoreError(f"Cannot read meta.json: {e}") from e
    except ValueError as damage:
        return _recover(path, damage)


def _recover(path: str, damage: Exception) -> dict[str, Any]:
    """Restores the last good copy after ``meta.json`` turned out to be damaged."""
    try:
        data = _read_json(path + BACKUP_SUFFIX)
    except (OSError, ValueError):
        raise MetaStoreError(
            f"meta.json is damaged ({damage}) and there is no usable backup of it. "
            f"Restore a Sheets2Anki backup, or delete {path} to start over."
        ) from damage
    try:
        _set_aside(path)
        _write_atomic(path, data)
    except OSError as e:
        raise MetaStoreError(f"Cannot repair meta.json: {e}") from e
    return data


def _replace(source: str, target: str) -> None:
    for attempt in range(1, _REPLACE_ATTEMPTS + 1):
        try:
            os.replace(source, target)
            return
        except PermissionError:
            if attempt == _REPLACE_ATTEMPTS:
                raise
            time.sleep(_REPLACE_WAIT_SECONDS)


def _write_atomic(path: str, data: dict[str, Any]) -> None:
    folder = os.path.dirname(path)
    fd, tmp = tempfile.mkstemp(prefix=".meta-", suffix=".tmp", dir=folder)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=4, ensure_ascii=False)
            f.flush()
            os.fsync(f.fileno())
        _replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def save(data: dict[str, Any], replace_damaged: bool = False) -> None:
    """
    Writes ``meta.json`` atomically, keeping the previous version as a backup.

    Args:
        replace_damaged: Also write when the present file is damaged beyond repair. Only
            for data that does not depend on it, such as a restored backup.

    Raises:
        MetaStoreError: Nothing was written. The previous file is untouched.
    """
    path = paths.meta_path()
    # Reading first refuses to overwrite a damaged file that could still be repaired.
    try:
        previous = load()
    except MetaStoreError:
        if not replace_damaged:
            raise
        previous = None
    if data == previous:
        return
    try:
        if previous is None and os.path.exists(path):
            _set_aside(path)
        if previous is not None:
            _write_atomic(path + BACKUP_SUFFIX, previous)
        _write_atomic(path, data)
    except (OSError, TypeError, ValueError) as e:
        raise MetaStoreError(f"Cannot write meta.json: {e}") from e
