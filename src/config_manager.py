"""
Configuration manager for the Sheets2Anki addon.

``meta.json`` is the source of truth for user settings and connected decks. All access
goes through ``get_meta`` / ``save_meta`` (see ``meta_store`` for the storage itself).
Defaults live in ``DEFAULT_CONFIG`` and are merged in on every read, so a getter returns
the same value whether or not the user ever opened the matching dialog.

Writers must change only the fields they own on a freshly read ``meta``: writing back a
copy read earlier undoes whatever other steps of a sync stored in the meantime.
"""

import contextlib
import copy
import os
import time
from collections.abc import Container
from collections.abc import Iterable
from contextlib import AbstractContextManager
from pathlib import Path
from typing import Any

from . import meta_store
from . import naming
from .ai_prompts import AI_ASK_PROMPTS
from .ai_prompts import AI_CHECKER_PROMPTS
from .ai_prompts import AI_HELP_PROMPTS
from .ai_prompts import custom_prompt
from .ai_prompts import default_prompt
from .meta_store import MetaStoreError

try:
    from .debug import add_debug_message
    from .sheet_url import extract_spreadsheet_id_from_url
    from .sheet_url import get_spreadsheet_id_from_url
    from .sheet_url import link_to
except ImportError:  # pragma: no cover - direct import
    from debug import add_debug_message
    from sheet_url import extract_spreadsheet_id_from_url
    from sheet_url import get_spreadsheet_id_from_url
    from sheet_url import link_to

DECK_OPTIONS_MODES = ("shared", "individual", "manual")
ANKIWEB_SYNC_MODES = ("none", "sync")
TIMER_POSITIONS = ("top_middle", "between_sections", "hidden")
BACKUP_TYPES = ("simple", "complete")
AI_SERVICES = ("gemini", "claude", "openai")

DEFAULT_CONFIG: dict[str, Any] = {
    "config": {
        "debug": False,
        "accumulate_logs": True,
        # Downloads from Google Sheets
        "max_sync_retries": 3,
        "sync_timeout_seconds": 60,
        "deck_options_mode": "shared",  # one of DECK_OPTIONS_MODES
        "ankiweb_sync_mode": "none",  # one of ANKIWEB_SYNC_MODES
        "timer_position": "between_sections",  # one of TIMER_POSITIONS
        # Automatic backup before each sync
        "auto_backup_enabled": True,
        "auto_backup_directory": "",  # empty = Documents/Sheets2Anki/AutoBackups
        "auto_backup_max_files": 50,
        "auto_backup_type": "simple",  # one of BACKUP_TYPES
        # AI Assistance (an empty prompt means "use the default for the language")
        "ai_assistance_enabled": False,
        "ai_assistance_service": "gemini",  # one of AI_SERVICES
        "ai_assistance_model": "",
        "ai_assistance_api_keys": {},  # one key per service
        "ai_help_prompt": "",
        "ai_ask_prompt": "",
        "ai_checker_prompt": "",
        "ai_assistance_mobile_enabled": False,  # embeds the API key in the cards
        "ai_assistance_language": "en_us",
        # Image processor
        "image_processor_enabled": False,
        "image_processor_imgbb_key": "",
        "image_processor_webapp_url": "",
    },
    "students": {
        "available_students": [],
        "enabled_students": [],
        # Off by default: turning it on lets a sync delete notes.
        "auto_remove_disabled_students": False,
        "sync_missing_students_notes": True,
        # {student: {"first_sync": ts, "last_sync": ts, "total_syncs": n}}
        "sync_history": {},
    },
    "decks": {},
    # Decks disconnected without deleting their notes, by tab (see ``tab_key``). Connecting
    # the tab again continues with the same local deck and note types.
    "disconnected_decks": {},
    # {purpose: [ids]} of the options groups the add-on created (see ``options_groups``).
    # Each profile of Anki has its own.
    "options_groups": {},
}

DEFAULT_META = DEFAULT_CONFIG

# What is kept of a disconnected deck, in case the spreadsheet is connected again
_REMEMBERED = (
    "local_deck_id",
    "local_deck_name",
    "other_deck_ids",
    "sheet_gid",
    "remote_deck_url",
    "remote_deck_name",
    "note_types",
    "unclear_notes",
    "deletion_declined",
)

# ``unclear_notes`` has the ids of note types as keys. This one is for notes a restored
# backup brought back that are from another spreadsheet, whatever their note types are.
ANY_NOTE_TYPE = "0"

# Settings that are one of several values
_CHOICES: dict[str, tuple[str, ...]] = {
    "deck_options_mode": DECK_OPTIONS_MODES,
    "ankiweb_sync_mode": ANKIWEB_SYNC_MODES,
    "timer_position": TIMER_POSITIONS,
    "auto_backup_type": BACKUP_TYPES,
    "ai_assistance_service": AI_SERVICES,
}

# Settings that give access to the user's accounts. They stay in meta.json: backups leave
# them out.
SECRET_SETTINGS = ("ai_assistance_api_keys", "image_processor_imgbb_key")

# The largest number Anki accepts as an id
_MAX_ID = 2**63 - 1


def add_debug_msg(message: str, category: str = "CONFIG") -> None:
    """Local helper for debug messages."""
    add_debug_message(message, category)


# =============================================================================
# META ACCESS
# =============================================================================


def get_deck_id(url: str) -> str:
    """Returns the spreadsheet id, which keys a deck in ``meta["decks"]``."""
    return get_spreadsheet_id_from_url(url)


def tab_key(deck_key: str, gid: str | None) -> str:
    """
    Returns the key of a tab in ``meta["disconnected_decks"]``.

    Only one tab of a spreadsheet can be connected, but each that ever was has a deck of its
    own. A link that names no tab leads to the first one, and does not tell which one that
    is. So this counts as another tab.

    Args:
        deck_key: The key of any deck of the spreadsheet, connected or not.
    """
    return f"{spreadsheet_of(deck_key)}#{gid or ''}"


def tab_of(deck_key: str, deck_info: dict[str, Any]) -> str:
    """Returns the ``tab_key`` of a deck, connected or not."""
    return tab_key(deck_key, deck_info.get("sheet_gid"))


def tab_in_use(deck_key: str, deck_info: dict[str, Any]) -> str:
    """
    Returns the ``tab_key`` of the tab that a connected deck is synchronized with. If the
    link here does not name it, the one on another computer may (see ``decks.choose_tab``).
    """
    return tab_key(deck_key, deck_info["sheet_gid"] or deck_info.get("followed_gid"))


def spreadsheet_of(deck_key: str) -> str:
    """Returns the spreadsheet id of a deck, connected or not."""
    return deck_key.partition("#")[0]


def _as_dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _complete_section(stored: Any, defaults: dict[str, Any]) -> dict[str, Any]:
    """Gives every setting that is missing, or that cannot be used, its default."""
    section = _as_dict(stored)
    for key, default in defaults.items():
        value = section.get(key)
        if type(value) is not type(default) or value not in _CHOICES.get(key, (value,)):
            section[key] = copy.deepcopy(default)
    return section


def _is_id(value: Any) -> bool:
    return type(value) is int and 0 < value <= _MAX_ID


def _ids(stored: Any) -> list[int]:
    return [value for value in stored if _is_id(value)] if type(stored) is list else []


def _deck_entries(stored: Any) -> dict[str, dict[str, Any]]:
    """
    Returns the usable entries of a dictionary of decks.

    One that is damaged must not keep the other decks from being synchronized.
    """
    entries = {k: v for k, v in _as_dict(stored).items() if isinstance(v, dict)}
    for deck_info in entries.values():
        deck_info["note_types"] = {
            note_type_id: str(name)
            for note_type_id, name in _as_dict(deck_info.get("note_types")).items()
            if note_type_id.isdecimal() and _is_id(int(note_type_id))
        }
        is_old = "other_deck_ids" not in deck_info
        # Version 3.0.3 sometimes lost ``last_sync``, but only a synchronization gave a deck
        # its note types.
        is_new = deck_info.get("last_sync", 0) is None and not deck_info["note_types"]
        if is_old and is_new:
            # That version connected it to the deck with its title. That deck may have the
            # notes of another spreadsheet, so the next synchronization looks for the right
            # one.
            deck_info["local_deck_id"] = None
        deck_info["unclear_notes"] = {
            note_type_id: _ids(note_ids)
            for note_type_id, note_ids in _as_dict(
                deck_info.get("unclear_notes")
            ).items()
            if note_type_id in deck_info["note_types"] or note_type_id == ANY_NOTE_TYPE
        }
        if not _is_id(deck_info.get("local_deck_id")):
            deck_info["local_deck_id"] = None
        for name in ("note_types_checked", "deletion_declined"):
            deck_info[name] = deck_info.get(name) is True
        deck_info["other_deck_ids"] = _ids(deck_info.get("other_deck_ids"))
        for name in ("sheet_gid", "followed_gid"):
            gid = str(deck_info.get(name))
            deck_info[name] = gid if gid.isdecimal() else None
        if type(deck_info.get("sync_count", 0)) is not int:
            deck_info["sync_count"] = 0
        for name in ("remote_deck_name", "local_deck_name", "remote_deck_url"):
            deck_info[name] = str(deck_info.get(name) or "")
    return entries


def _complete_decks(stored: Any) -> dict[str, dict[str, Any]]:
    """Returns the connected decks, each under the id of its spreadsheet."""
    decks: dict[str, dict[str, Any]] = {}
    for stored_key, deck_info in _deck_entries(stored).items():
        url = deck_info["remote_deck_url"]
        # Old versions had keys that say nothing about the spreadsheet.
        key = extract_spreadsheet_id_from_url(url)
        if key is None:
            key, url = stored_key, link_to(stored_key)
        if key != stored_key and key in decks:
            continue
        name = deck_info["remote_deck_name"] or key
        local_name = deck_info["local_deck_name"] or naming.local_deck_name(name)
        deck_info["remote_deck_url"] = url
        deck_info["remote_deck_name"] = name
        deck_info["local_deck_name"] = local_name
        deck_info.setdefault("is_sync", True)
        decks[key] = deck_info
    return decks


def _complete_disconnected_decks(stored: Any) -> dict[str, dict[str, Any]]:
    """Returns what is remembered of disconnected decks, each under the key of its tab."""
    entries = _deck_entries(stored)
    return {tab_of(key, deck_info): deck_info for key, deck_info in entries.items()}


def _complete_students(stored: Any) -> dict[str, Any]:
    students = _complete_section(stored, DEFAULT_CONFIG["students"])
    for key in ("available_students", "enabled_students"):
        students[key] = [name for name in students[key] if isinstance(name, str)]
    students["sync_history"] = {
        name: {k: v for k, v in _as_dict(entry).items() if type(v) is int}
        for name, entry in students["sync_history"].items()
    }
    students.pop("student_sync_enabled", None)
    return students


def _complete_config(stored: Any) -> dict[str, Any]:
    config = _complete_section(stored, DEFAULT_CONFIG["config"])
    keys = {
        service: key
        for service, key in config["ai_assistance_api_keys"].items()
        if key and isinstance(key, str)
    }
    # Older versions had a single key, which belongs to the service selected then. It
    # must never go to another service. If there are others, too, the user went back to
    # such a version for a while, and this one is newer.
    if single_key := config.pop("ai_assistance_api_key", None):
        keys[config["ai_assistance_service"]] = str(single_key)
    config["ai_assistance_api_keys"] = keys
    # The same setting had this name once. Nothing has read it since.
    config.pop("ai_help_api_key", None)
    # A second switch, without which the first one had no effect
    if config.pop("image_processor_auto_process", True) is False:
        config["image_processor_enabled"] = False
    return config


def _complete_options_groups(stored: Any) -> dict[str, list[int]]:
    # 1 is the group Anki itself comes with.
    groups = {
        name: [group_id for group_id in _ids(ids) if group_id != 1]
        for name, ids in _as_dict(stored).items()
    }
    return {name: ids for name, ids in groups.items() if ids}


def complete_meta(meta: dict[str, Any]) -> dict[str, Any]:
    """
    Converts what older versions stored, and fills in defaults.

    Changes ``meta`` itself, and returns it.
    """
    legacy_decks = meta.pop("remote_decks", None)
    meta.pop("user_preferencies", None)
    meta["decks"] = _complete_decks(meta.get("decks") or legacy_decks)
    disconnected = _complete_disconnected_decks(meta.get("disconnected_decks"))
    for deck_key, deck_info in meta["decks"].items():
        disconnected.pop(tab_of(deck_key, deck_info), None)
    meta["disconnected_decks"] = disconnected
    meta["students"] = _complete_students(meta.get("students"))
    meta["config"] = _complete_config(meta.get("config"))
    meta["options_groups"] = _complete_options_groups(meta.get("options_groups"))
    return meta


def check_meta() -> None:
    """
    Makes sure that ``meta.json`` is not damaged, before Anki writes to it.

    If it is damaged beyond repair, every function that needs it says so.
    """
    with contextlib.suppress(MetaStoreError):
        meta_store.check()


def get_meta() -> dict[str, Any]:
    """
    Loads user settings and connected decks, with defaults filled in.

    Raises:
        MetaStoreError: ``meta.json`` is damaged beyond automatic recovery. Defaults are
            deliberately not returned: acting on them would treat every connected deck
            as gone.
    """
    return complete_meta(meta_store.load() or {})


def save_meta(meta: dict[str, Any]) -> None:
    """
    Saves ``meta.json``.

    Raises:
        MetaStoreError: Nothing was written.
    """
    meta_store.save(meta)


def get_meta_or_defaults() -> dict[str, Any]:
    """
    Like ``get_meta``, but returns the defaults when ``meta.json`` is damaged.

    Only for finding and restoring a backup, which has to work in exactly that case.
    """
    try:
        return get_meta()
    except MetaStoreError as e:
        add_debug_msg(f"Settings are not readable: {e}")
        return complete_meta({})


def undone_on_failure() -> AbstractContextManager[None]:
    """Puts the settings back exactly as they were if the block raises."""
    return meta_store.undone_on_failure()


def restore_meta(complete: dict[str, Any]) -> None:
    """
    Replaces the add-on's own sections of ``meta.json``, the keys of ``DEFAULT_CONFIG``.

    Anki keeps data of its own in the file, such as the installed version. That
    describes this installation, so it stays.

    Args:
        complete: Data that went through ``complete_meta``.

    Raises:
        MetaStoreError: Nothing was written.
    """
    meta = get_meta_or_defaults()
    meta.update({section: complete[section] for section in DEFAULT_CONFIG})
    meta_store.save(meta, replace_damaged=True)


def _setting(key: str) -> Any:
    return get_meta()["config"][key]


def update_settings(**values: Any) -> None:
    """Writes settings to ``meta["config"]``, leaving everything else as it is."""
    meta = get_meta()
    meta["config"].update(values)
    save_meta(meta)


def _try_update_settings(values: dict[str, Any]) -> bool:
    """Writes settings and reports failure as False, for dialogs that show it."""
    try:
        update_settings(**values)
        return True
    except MetaStoreError as e:
        add_debug_msg(f"Error saving settings: {e}")
        return False


# =============================================================================
# CONNECTED DECKS
# =============================================================================


def get_remote_decks() -> dict[str, dict[str, Any]]:
    """Returns the connected decks as ``{spreadsheet_id: deck_info}``."""
    decks: dict[str, dict[str, Any]] = get_meta()["decks"]
    return decks


def save_remote_decks(remote_decks: dict[str, dict[str, Any]]) -> None:
    """Replaces all connected decks. During a sync, use ``update_deck_info``."""
    meta = get_meta()
    meta["decks"] = remote_decks
    save_meta(meta)


def get_deck_info(url: str) -> dict[str, Any] | None:
    """Returns the stored information of a deck, or None if it is not connected."""
    return get_remote_decks().get(get_deck_id(url))


def update_deck_info(deck_key: str, **fields: Any) -> bool:
    """
    Changes some fields of one connected deck, on freshly read data.

    Returns:
        False if the deck is not connected (any more).
    """
    meta = get_meta()
    deck_info = meta["decks"].get(deck_key)
    if deck_info is None:
        return False
    deck_info.update(fields)
    save_meta(meta)
    return True


def set_local_deck(
    deck_info: dict[str, Any], deck_id: int | None, deck_name: str
) -> None:
    """
    Changes the local deck in what is known of a spreadsheet.

    All profiles of Anki share these settings, but each has decks of its own. So the one
    before is remembered: it is the local deck in the profile where it exists.
    """
    before = deck_info["local_deck_id"]
    others = {before, *deck_info["other_deck_ids"]}
    deck_info["other_deck_ids"] = sorted(others - {deck_id, None})
    deck_info["local_deck_id"] = deck_id
    deck_info["local_deck_name"] = deck_name
    if deck_id != before:
        deck_info["note_types_checked"] = False  # Each profile has some of its own.


def link_local_deck(deck_key: str, deck_id: int, deck_name: str) -> None:
    """
    Stores which deck in Anki is the local deck of a spreadsheet, connected or not (see
    ``known_decks`` for the key).

    It cannot be the one of another spreadsheet any more: each of them would overwrite the
    notes of the other.
    """
    meta = get_meta()
    decks = known_decks(meta)
    own = decks.pop(deck_key)
    set_local_deck(own, deck_id, deck_name)
    for deck_info in decks.values():
        remove_local_decks(deck_info, {deck_id})
    save_meta(meta)


def remove_local_decks(deck_info: dict[str, Any], deck_ids: Container[int]) -> None:
    """Forgets that some decks are the local deck of a spreadsheet."""
    if deck_info["local_deck_id"] in deck_ids:
        deck_info["local_deck_id"] = None
    others = deck_info["other_deck_ids"]
    deck_info["other_deck_ids"] = [i for i in others if i not in deck_ids]


def local_deck_candidates(deck_info: dict[str, Any]) -> list[int]:
    """
    Returns the ids a local deck may have. The first one that exists in a collection is in
    use there (see ``set_local_deck``).
    """
    ids = (deck_info["local_deck_id"], *reversed(deck_info["other_deck_ids"]))
    return [deck_id for deck_id in ids if deck_id]


def add_knowledge(deck_info: dict[str, Any], other: dict[str, Any]) -> None:
    """
    Adds the local decks and note types of another entry to those known of a spreadsheet.
    What it has itself comes first.
    """
    ids = {*local_deck_candidates(deck_info), *local_deck_candidates(other)}
    deck_info["other_deck_ids"] = sorted(ids - {deck_info["local_deck_id"]})
    added = other["note_types"].keys() - deck_info["note_types"].keys()
    for name in ("note_types", "unclear_notes"):
        new = {i: value for i, value in other[name].items() if i in added}
        deck_info[name] = {**deck_info[name], **new}
    if added:
        add_foreign_notes(deck_info, foreign_notes(other))


def unclear_notes(deck_info: dict[str, Any]) -> set[int]:
    """Returns the notes that may be from another spreadsheet, whatever the reason is."""
    return {i for note_ids in deck_info["unclear_notes"].values() for i in note_ids}


def foreign_notes(deck_info: dict[str, Any]) -> set[int]:
    """Returns those that a restored backup brought back (see ``ANY_NOTE_TYPE``)."""
    return {*deck_info["unclear_notes"].get(ANY_NOTE_TYPE, ())}


def add_foreign_notes(deck_info: dict[str, Any], note_ids: Iterable[int]) -> None:
    """Remembers more of the ``foreign_notes``."""
    if notes := foreign_notes(deck_info).union(note_ids):
        deck_info["unclear_notes"][ANY_NOTE_TYPE] = sorted(notes)


def save_sync_selection(deck_keys: Iterable[str]) -> None:
    """Remembers which connected decks the user selected for synchronization."""
    selected = set(deck_keys)
    meta = get_meta()
    for deck_key, deck_info in meta["decks"].items():
        deck_info["is_sync"] = deck_key in selected
    save_meta(meta)


def add_remote_deck(url: str, deck_info: dict[str, Any], before: str = "") -> None:
    """
    Connects a deck.

    Args:
        before: The key of the disconnected deck it continues, if that was another tab.
            What is remembered of the same tab goes anyway (see ``complete_meta``).
    """
    meta = get_meta()
    meta["decks"][get_deck_id(url)] = deck_info
    meta["disconnected_decks"].pop(before, None)
    save_meta(meta)


def create_deck_info(
    url: str,
    local_deck_id: int | None,
    local_deck_name: str,
    remote_deck_name: str,
    **additional_info: Any,
) -> dict[str, Any]:
    """Builds the entry stored in ``meta["decks"]`` for a new deck."""
    deck_info: dict[str, Any] = {
        "remote_deck_url": url,
        # The tab that is synchronized although the link does not name it: the one on
        # another computer does (see ``decks.choose_tab``)
        "followed_gid": None,
        "local_deck_id": local_deck_id,
        "local_deck_name": local_deck_name,
        "other_deck_ids": [],  # see ``set_local_deck``
        "remote_deck_name": remote_deck_name,
        "note_types": {},
        # Notes with these note types that may come from another spreadsheet, by note type.
        # One that is missing here was not examined yet (see ``note_sync``).
        "unclear_notes": {},
        # This version has synchronized the local deck, so nothing is left of what version
        # 3.0.3 stored of note types (see ``decks.check_note_types``).
        "note_types_checked": False,
        # The user refused to delete notes that are not in the spreadsheet any more, or to
        # replace their questions. So the next deletion needs their consent, too.
        "deletion_declined": False,
        "is_test_deck": False,
        "is_sync": True,
        "local_deck_configurations_package_name": naming.options_group_name(
            get_deck_options_mode(), remote_deck_name
        ),
        "created_at": int(time.time()),
        "last_sync": None,  # None = never synchronized
        "first_sync": None,
        "sync_count": 0,
    }
    deck_info.update(additional_info)
    return deck_info


def update_deck_sync_status(deck_url: str, success: bool = True) -> bool:
    """
    Records a finished synchronization.

    Returns:
        True if the deck had never been synchronized before.
    """
    meta = get_meta()
    deck_info = meta["decks"].get(get_deck_id(deck_url))
    if deck_info is None:
        return False
    was_new = deck_info.get("last_sync") is None
    if success:
        now = int(time.time())
        if deck_info.get("first_sync") is None:
            deck_info["first_sync"] = now
        deck_info["last_sync"] = now
        deck_info["sync_count"] = deck_info.get("sync_count", 0) + 1
        save_meta(meta)
    return was_new


def get_deck_local_name(url: str) -> str | None:
    """Returns the stored local deck name."""
    return (get_deck_info(url) or {}).get("local_deck_name")


def get_deck_remote_name(url: str) -> str | None:
    """Returns the stored remote deck name (never touches the network)."""
    return (get_deck_info(url) or {}).get("remote_deck_name")


def get_deck_local_id(url: str) -> int | None:
    """Returns the id of the local deck, if the deck is connected."""
    return (get_deck_info(url) or {}).get("local_deck_id")


def disconnect_deck(url: str) -> str:
    """
    Disconnects a deck. Local notes are not touched.

    Which local deck and note types belong to the tab is remembered, so that connecting it
    again does not start from zero.

    Returns:
        The key of the disconnected deck.
    """
    meta = get_meta()
    deck_key = get_deck_id(url)
    deck_info = meta["decks"].pop(deck_key, {})
    tab = tab_of(deck_key, deck_info)
    if deck_info:
        meta["disconnected_decks"][tab] = what_is_remembered(deck_info)
        save_meta(meta)
    return tab


def forget_deck(deck_key: str) -> None:
    """Forgets a disconnected deck, for example because its notes were deleted."""
    meta = get_meta()
    meta["disconnected_decks"].pop(deck_key, None)
    spreadsheet = spreadsheet_of(deck_key)
    if spreadsheet not in map(spreadsheet_of, known_decks(meta)):
        meta["options_groups"].pop(spreadsheet, None)
    save_meta(meta)


def what_is_remembered(deck_info: dict[str, Any]) -> dict[str, Any]:
    """Returns what is kept of a deck when it is disconnected."""
    return {name: deck_info.get(name) for name in _REMEMBERED}


def get_disconnected_decks() -> dict[str, dict[str, Any]]:
    """Returns what is remembered of disconnected decks, by tab (see ``tab_key``)."""
    decks: dict[str, dict[str, Any]] = get_meta()["disconnected_decks"]
    return decks


def known_decks(meta: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """
    Returns the decks of all spreadsheets in these settings: the connected ones by
    spreadsheet id, the others by tab.
    """
    return {**meta["disconnected_decks"], **meta["decks"]}


def get_known_decks() -> dict[str, dict[str, Any]]:
    """Returns the decks of all spreadsheets, connected or not."""
    return known_decks(get_meta())


def keys_by_tab(meta: dict[str, Any]) -> dict[str, str]:
    """
    Returns the keys of ``known_decks`` by tab (see ``tab_key``), those of connected decks
    last. The key of a connected deck does not tell which tab it is.
    """
    return {tab_of(key, info): key for key, info in known_decks(meta).items()}


def decks_by_tab(meta: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Returns the decks of all spreadsheets like ``known_decks``, but all by tab."""
    decks = known_decks(meta)
    return {tab: decks[key] for tab, key in keys_by_tab(meta).items()}


def is_deck_disconnected(url: str) -> bool:
    """Checks that a deck is not in the configuration."""
    return get_deck_info(url) is None


def get_active_decks() -> dict[str, dict[str, Any]]:
    """Alias of ``get_remote_decks``: every connected deck is active."""
    return get_remote_decks()


# =============================================================================
# NOTE TYPE IDS
# =============================================================================


def get_deck_note_type_ids(url: str) -> dict[str, str]:
    """Returns ``{note_type_id: name}`` registered for a deck."""
    note_types: dict[str, str] = (get_deck_info(url) or {}).get("note_types", {})
    return note_types


def register_note_types(
    url: str,
    note_types: dict[Any, str],
    unclear_notes: dict[str, list[int]] | None = None,
) -> None:
    """
    Adds or renames note types registered for a deck.

    Args:
        unclear_notes: The new value of this setting, which belongs to all its note types. By
            default, it stays as it is.
    """
    meta = get_meta()
    deck_info = meta["decks"].get(get_deck_id(url))
    if deck_info is None:
        return
    deck_info["note_types"].update({str(i): name for i, name in note_types.items()})
    if unclear_notes is not None:
        deck_info["unclear_notes"] = unclear_notes
    save_meta(meta)


def unregister_note_types(
    note_type_ids: Iterable[int], deck_key: str | None = None
) -> None:
    """
    Forgets note types.

    Args:
        deck_key: The deck they do not belong to, connected or not. By default, they are
            forgotten in every deck, because they were removed from Anki.
    """
    gone = {str(i) for i in note_type_ids}
    meta = get_meta()
    for key, deck_info in known_decks(meta).items():
        for note_type_id in gone & deck_info["note_types"].keys():
            if deck_key in (None, key):
                del deck_info["note_types"][note_type_id]
    save_meta(meta)


# =============================================================================
# STUDENTS
# =============================================================================


def get_global_student_config() -> dict[str, Any]:
    """Returns the ``students`` section (see ``DEFAULT_CONFIG`` for its keys)."""
    students: dict[str, Any] = get_meta()["students"]
    return students


def unique_names(names: Iterable[str]) -> list[str]:
    """Returns each name once, in the Unicode form Anki and the spreadsheets use."""
    return list(dict.fromkeys(naming.nfc(name) for name in names))


def save_global_student_config(
    enabled_students: list[str],
    available_students: list[str] | None = None,
    auto_remove_disabled_students: bool | None = None,
    sync_missing_students_notes: bool | None = None,
) -> None:
    """Saves the student selection. Arguments left as None keep their stored value."""
    meta = get_meta()
    students = meta["students"]
    enabled = unique_names(enabled_students)
    if available_students is None:
        available_students = [*students["available_students"], *enabled]
    students["enabled_students"] = enabled
    students["available_students"] = unique_names(available_students)
    if auto_remove_disabled_students is not None:
        students["auto_remove_disabled_students"] = bool(auto_remove_disabled_students)
    if sync_missing_students_notes is not None:
        students["sync_missing_students_notes"] = bool(sync_missing_students_notes)
    save_meta(meta)


def get_enabled_students() -> list[str]:
    """Returns the students whose notes are synchronized."""
    return unique_names(get_global_student_config()["enabled_students"])


def is_auto_remove_disabled_students() -> bool:
    """Checks whether a sync removes the notes of disabled students."""
    return bool(get_global_student_config()["auto_remove_disabled_students"])


def is_sync_missing_students_notes() -> bool:
    """Checks whether rows with an empty STUDENTS column are synchronized."""
    return bool(get_global_student_config()["sync_missing_students_notes"])


def update_student_sync_history(students_synced: set[str]) -> None:
    """Records that these students were synchronized just now."""
    if not students_synced:
        return
    meta = get_meta()
    history = meta["students"]["sync_history"]
    now = int(time.time())
    for student in students_synced:
        entry = history.setdefault(student, {"first_sync": now, "total_syncs": 0})
        entry["last_sync"] = now
        entry["total_syncs"] = entry.get("total_syncs", 0) + 1
    save_meta(meta)


def get_students_with_sync_history() -> set[str]:
    """Returns every student that was ever synchronized and not cleaned up since."""
    return set(unique_names(get_global_student_config()["sync_history"]))


def remove_students_from_sync_history(students: set[str]) -> None:
    """Forgets students after their data was removed."""
    meta = get_meta()
    section = meta["students"]
    section["sync_history"] = {
        student: entry
        for student, entry in section["sync_history"].items()
        if naming.nfc(student) not in students
    }
    save_meta(meta)


# =============================================================================
# DECK OPTIONS
# =============================================================================


def get_deck_options_mode() -> str:
    """Returns "shared", "individual" or "manual"."""
    return str(_setting("deck_options_mode"))


def set_deck_options_mode(mode: str) -> None:
    """Sets the deck options mode and the options group of every connected deck."""
    if mode not in DECK_OPTIONS_MODES:
        raise ValueError(f"Invalid mode: {mode}. Use one of {DECK_OPTIONS_MODES}")
    meta = get_meta()
    meta["config"]["deck_options_mode"] = mode
    _apply_options_mode(meta)
    save_meta(meta)


def get_deck_configurations_package_name(url: str) -> str | None:
    """Returns the options group configured for a deck (None in manual mode)."""
    return (get_deck_info(url) or {}).get("local_deck_configurations_package_name")


def ensure_deck_configurations_consistency() -> int:
    """
    Corrects options group names that do not match the mode and the remote name.

    Returns:
        Number of decks corrected.
    """
    meta = get_meta()
    fixed = _apply_options_mode(meta)
    if fixed:
        save_meta(meta)
    return fixed


def get_options_groups() -> dict[str, list[int]]:
    """
    Returns the ids of the options groups the add-on created, by purpose.

    The last one that exists in a collection is in use there.
    """
    groups: dict[str, list[int]] = get_meta()["options_groups"]
    return groups


def save_options_groups(groups: dict[str, list[int]]) -> None:
    """Replaces what ``get_options_groups`` returns."""
    meta = get_meta()
    meta["options_groups"] = groups
    save_meta(meta)


def _apply_options_mode(meta: dict[str, Any]) -> int:
    mode = meta["config"]["deck_options_mode"]
    key = "local_deck_configurations_package_name"
    fixed = 0
    for deck_info in meta["decks"].values():
        expected = naming.options_group_name(mode, deck_info.get("remote_deck_name"))
        if key not in deck_info or deck_info[key] != expected:
            deck_info[key] = expected
            fixed += 1
    return fixed


# =============================================================================
# SINGLE SETTINGS
# =============================================================================


def get_timer_position() -> str:
    """Returns "top_middle", "between_sections" or "hidden"."""
    return str(_setting("timer_position"))


def set_timer_position(position: str) -> None:
    """Sets where the study timer is shown."""
    if position not in TIMER_POSITIONS:
        raise ValueError(
            f"Invalid position: {position}. Use one of: {list(TIMER_POSITIONS)}"
        )
    update_settings(timer_position=position)


def get_ankiweb_sync_mode() -> str:
    """Returns "none" or "sync"."""
    return str(_setting("ankiweb_sync_mode"))


def set_ankiweb_sync_config(mode: str) -> None:
    """Sets whether AnkiWeb is synchronized after the spreadsheets."""
    if mode not in ANKIWEB_SYNC_MODES:
        raise ValueError(f"Invalid mode: {mode}")
    update_settings(ankiweb_sync_mode=mode)


def set_debug_enabled(enabled: bool) -> None:
    """Turns Debug Mode on or off."""
    update_settings(debug=bool(enabled))


def should_accumulate_logs() -> bool:
    """Checks whether the debug log survives a new session."""
    return bool(_setting("accumulate_logs"))


def set_accumulate_logs(enabled: bool) -> None:
    """Sets whether the debug log survives a new session."""
    update_settings(accumulate_logs=bool(enabled))


def get_download_settings() -> tuple[int, int]:
    """
    Returns ``(timeout_in_seconds, attempts)`` for spreadsheet downloads.

    They can only be changed in the file itself, so they may be anything.
    """
    config = get_meta()["config"]
    timeout = min(max(1, config["sync_timeout_seconds"]), 600)
    return timeout, min(max(1, config["max_sync_retries"]), 10)


# =============================================================================
# AUTOMATIC BACKUP
# =============================================================================


def get_auto_backup_config() -> dict[str, Any]:
    """
    Returns the automatic backup settings: enabled, directory, max_files, type.

    They are the defaults if ``meta.json`` is damaged, which a backup can repair.
    """
    config = get_meta_or_defaults()["config"]
    return {
        "enabled": config["auto_backup_enabled"],
        "directory": config["auto_backup_directory"],
        "max_files": config["auto_backup_max_files"],
        "type": config["auto_backup_type"],
    }


def set_auto_backup_config(
    enabled: bool | None = None,
    directory: str | None = None,
    max_files: int | None = None,
    backup_type: str | None = None,
) -> bool:
    """
    Saves automatic backup settings. None keeps the stored value; an empty directory
    goes back to the default one.

    Returns:
        False if the settings could not be saved.
    """
    values = {
        "auto_backup_enabled": enabled,
        "auto_backup_directory": directory,
        "auto_backup_max_files": max_files,
        "auto_backup_type": backup_type,
    }
    return _try_update_settings({k: v for k, v in values.items() if v is not None})


def get_auto_backup_directory() -> str:
    """
    Returns the folder for automatic backups, creating it if necessary.

    Raises:
        OSError: The folder does not exist and cannot be created. There is no silent
            fallback: a backup in a temporary folder is a backup the user will not find.
    """
    configured = get_auto_backup_config()["directory"]
    if configured:
        # ``Path.expanduser`` would raise something else if there is no such user.
        directory = Path(os.path.expanduser(configured))
        if not directory.is_absolute():
            # Such as a Windows folder on a Mac, after settings were restored there. It
            # would become a folder somewhere below the current one.
            raise OSError(f"'{configured}' is not a folder of this computer")
    else:
        directory = Path.home() / "Documents" / "Sheets2Anki" / "AutoBackups"
    directory.mkdir(parents=True, exist_ok=True)
    return str(directory)


# =============================================================================
# AI ASSISTANCE
# =============================================================================


def get_ai_assistance_config() -> dict[str, Any]:
    """
    Returns the AI Assistance settings.

    Empty prompts are replaced by the default prompt of the configured language.
    """
    config = get_meta()["config"]
    language = config["ai_assistance_language"] or "en_us"
    service = config["ai_assistance_service"]
    api_keys = config["ai_assistance_api_keys"]

    def prompt(setting: str, prompts: dict[str, str]) -> str:
        stored = custom_prompt(prompts, config[setting])
        return stored or default_prompt(prompts, language)

    return {
        "enabled": config["ai_assistance_enabled"],
        "service": service,
        "model": config["ai_assistance_model"],
        "api_key": api_keys.get(service, ""),
        "api_keys": api_keys,
        "prompt": prompt("ai_help_prompt", AI_HELP_PROMPTS),
        "prompt_ask": prompt("ai_ask_prompt", AI_ASK_PROMPTS),
        "prompt_checker": prompt("ai_checker_prompt", AI_CHECKER_PROMPTS),
        "mobile_enabled": config["ai_assistance_mobile_enabled"],
        "language": language,
    }


def set_ai_assistance_config(
    enabled: bool | None = None,
    service: str | None = None,
    model: str | None = None,
    api_key: str | None = None,
    api_keys: dict[str, str] | None = None,
    prompt: str | None = None,
    prompt_ask: str | None = None,
    prompt_checker: str | None = None,
    mobile_enabled: bool | None = None,
    language: str | None = None,
) -> bool:
    """
    Saves AI Assistance settings. None keeps the stored value; an empty prompt goes
    back to the default one.

    Args:
        api_key: The key of the selected service.
        api_keys: The keys of all services.

    Returns:
        False if the settings could not be saved.
    """
    values = {
        "ai_assistance_enabled": enabled,
        "ai_assistance_service": service,
        "ai_assistance_model": model,
        "ai_help_prompt": prompt,
        "ai_ask_prompt": prompt_ask,
        "ai_checker_prompt": prompt_checker,
        "ai_assistance_mobile_enabled": mobile_enabled,
        "ai_assistance_language": language,
    }
    changes = {k: v for k, v in values.items() if v is not None}
    try:
        current = get_ai_assistance_config()
        target = service or current["service"]
        keys = current["api_keys"] if api_keys is None else api_keys
        if api_key is not None:
            keys = {**keys, target: api_key}
        update_settings(ai_assistance_api_keys=keys, **changes)
        return True
    except MetaStoreError as e:
        add_debug_msg(f"Error saving AI settings: {e}")
        return False


# =============================================================================
# IMAGE PROCESSOR
# =============================================================================


def get_image_processor_config() -> dict[str, Any]:
    """Returns the Image Processor settings."""
    config = get_meta()["config"]
    return {
        "enabled": config["image_processor_enabled"],
        "imgbb_api_key": config["image_processor_imgbb_key"],
        "webapp_url": config["image_processor_webapp_url"],
    }


def set_image_processor_config(
    enabled: bool | None = None,
    imgbb_api_key: str | None = None,
    webapp_url: str | None = None,
) -> bool:
    """
    Saves Image Processor settings. None keeps the stored value.

    Returns:
        False if the settings could not be saved.
    """
    values = {
        "image_processor_enabled": enabled,
        "image_processor_imgbb_key": imgbb_api_key,
        "image_processor_webapp_url": webapp_url,
    }
    return _try_update_settings({k: v for k, v in values.items() if v is not None})
