"""
Configuration manager for the Sheets2Anki addon.

``meta.json`` is the source of truth for user settings and connected decks. All access
goes through ``get_meta`` / ``save_meta`` (see ``meta_store`` for the storage itself).
Defaults live in ``DEFAULT_CONFIG`` and are merged in on every read, so a getter returns
the same value whether or not the user ever opened the matching dialog.

Writers must change only the fields they own on a freshly read ``meta``: writing back a
copy read earlier undoes whatever other steps of a sync stored in the meantime.
"""

import copy
import time
from collections.abc import Iterable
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
    from .sheet_url import get_spreadsheet_id_from_url
except ImportError:  # pragma: no cover - direct import
    from debug import add_debug_message
    from sheet_url import get_spreadsheet_id_from_url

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
        "ai_assistance_api_key": "",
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
    # Decks disconnected without deleting their notes. Connecting the spreadsheet again
    # continues with the same local deck and note types.
    "disconnected_decks": {},
}

DEFAULT_META = DEFAULT_CONFIG

# Settings that give access to the user's accounts. They stay in meta.json: backups leave
# them out.
SECRET_SETTINGS = (
    "ai_assistance_api_key",
    "ai_assistance_api_keys",
    "image_processor_imgbb_key",
)


def add_debug_msg(message: str, category: str = "CONFIG") -> None:
    """Local helper for debug messages."""
    add_debug_message(message, category)


# =============================================================================
# META ACCESS
# =============================================================================


def get_deck_id(url: str) -> str:
    """Returns the spreadsheet id, which keys a deck in ``meta["decks"]``."""
    return get_spreadsheet_id_from_url(url)


def _as_dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def complete_meta(meta: dict[str, Any]) -> dict[str, Any]:
    """
    Migrates legacy keys and fills every missing setting with its default.

    Changes ``meta`` itself, and returns it.
    """
    legacy_decks = meta.pop("remote_decks", None)
    meta.pop("user_preferencies", None)
    decks = _as_dict(meta.get("decks")) or _as_dict(legacy_decks)
    disconnected = _as_dict(meta.get("disconnected_decks"))
    for deck_info in (*decks.values(), *disconnected.values()):
        deck_info["note_types"] = _as_dict(deck_info.get("note_types"))
    for deck_info in decks.values():
        deck_info.setdefault("is_sync", True)
    meta["decks"] = decks
    meta["disconnected_decks"] = disconnected

    for section in ("config", "students"):
        stored = _as_dict(meta.get(section))
        for key, value in DEFAULT_CONFIG[section].items():
            if stored.get(key) is None:
                stored[key] = copy.deepcopy(value)
        meta[section] = stored
    meta["students"].pop("student_sync_enabled", None)
    # A second switch, without which the first one had no effect
    if meta["config"].pop("image_processor_auto_process", True) is False:
        meta["config"]["image_processor_enabled"] = False
    return meta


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


def save_sync_selection(deck_keys: Iterable[str]) -> None:
    """Remembers which connected decks the user selected for synchronization."""
    selected = set(deck_keys)
    meta = get_meta()
    for deck_key, deck_info in meta["decks"].items():
        deck_info["is_sync"] = deck_key in selected
    save_meta(meta)


def add_remote_deck(url: str, deck_info: dict[str, Any]) -> None:
    """Connects a deck."""
    meta = get_meta()
    deck_key = get_deck_id(url)
    meta["decks"][deck_key] = deck_info
    meta["disconnected_decks"].pop(deck_key, None)
    save_meta(meta)


def create_deck_info(
    url: str,
    local_deck_id: int,
    local_deck_name: str,
    remote_deck_name: str,
    **additional_info: Any,
) -> dict[str, Any]:
    """Builds the entry stored in ``meta["decks"]`` for a new deck."""
    deck_info = {
        "remote_deck_url": url,
        "local_deck_id": local_deck_id,
        "local_deck_name": local_deck_name,
        "remote_deck_name": remote_deck_name,
        "note_types": {},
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


def disconnect_deck(url: str, remember: bool = True) -> None:
    """
    Disconnects a deck. Local notes are not touched.

    Args:
        remember: Keep track of which local deck and note types belong to the
            spreadsheet, so that connecting it again does not start from zero.
    """
    meta = get_meta()
    deck_key = get_deck_id(url)
    deck_info = meta["decks"].pop(deck_key, None)
    if deck_info is None:
        return
    if remember:
        kept = ("local_deck_id", "remote_deck_name", "note_types")
        meta["disconnected_decks"][deck_key] = {k: deck_info.get(k) for k in kept}
    save_meta(meta)


def get_disconnected_decks() -> dict[str, dict[str, Any]]:
    """Returns what is remembered of disconnected decks, by spreadsheet id."""
    decks: dict[str, dict[str, Any]] = get_meta()["disconnected_decks"]
    return decks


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


def register_note_types(url: str, note_types: dict[Any, str]) -> None:
    """Adds or renames note types registered for a deck."""
    meta = get_meta()
    deck_info = meta["decks"].get(get_deck_id(url))
    if deck_info is None:
        return
    deck_info["note_types"].update({str(i): name for i, name in note_types.items()})
    save_meta(meta)


def unregister_note_types(note_type_ids: list[int]) -> None:
    """Forgets note types in every deck, after they were removed from Anki."""
    gone = {str(i) for i in note_type_ids}
    meta = get_meta()
    for deck_info in (*meta["decks"].values(), *meta["disconnected_decks"].values()):
        for note_type_id in gone & set(deck_info["note_types"]):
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
    """Returns ``(timeout_in_seconds, attempts)`` for spreadsheet downloads."""
    config = get_meta()["config"]

    def positive(key: str) -> int:
        try:
            return max(1, int(config[key]))
        except (TypeError, ValueError):
            return int(DEFAULT_CONFIG["config"][key])

    return positive("sync_timeout_seconds"), positive("max_sync_retries")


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
    if backup_type is not None and backup_type not in BACKUP_TYPES:
        backup_type = "simple"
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
        directory = Path(configured).expanduser()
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
    # Older versions had a single key, which belongs to the service selected then. Never
    # offer it to another service once there is one key per service.
    api_keys = config["ai_assistance_api_keys"] or {
        service: config["ai_assistance_api_key"]
    }

    def prompt(setting: str, prompts: dict[str, str]) -> str:
        stored = custom_prompt(prompts, config[setting])
        return stored or default_prompt(prompts, language)

    return {
        "enabled": config["ai_assistance_enabled"],
        "service": service,
        "model": config["ai_assistance_model"],
        "api_key": api_keys.get(service, ""),
        "api_keys": {name: key for name, key in api_keys.items() if key},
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
    prompt: str | None = None,
    prompt_ask: str | None = None,
    prompt_checker: str | None = None,
    mobile_enabled: bool | None = None,
    language: str | None = None,
) -> bool:
    """
    Saves AI Assistance settings. None keeps the stored value; an empty prompt goes
    back to the default one. The API key is stored for the selected service.

    Returns:
        False if the settings could not be saved.
    """
    if service is not None and service not in AI_SERVICES:
        service = "gemini"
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
    changes: dict[str, Any] = {k: v for k, v in values.items() if v is not None}
    try:
        current = get_ai_assistance_config()
        target = service or current["service"]
        keys = current["api_keys"]
        if api_key is not None:
            keys = {**keys, target: api_key}
        changes["ai_assistance_api_keys"] = {k: v for k, v in keys.items() if v}
        changes["ai_assistance_api_key"] = keys.get(target, "")
        update_settings(**changes)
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
