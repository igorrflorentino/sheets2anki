"""Bringing the settings of a backup together with the present ones.

A backup does not know what happened since then: which API keys are in use, which
spreadsheets were connected, and what these have in Anki now. And the present settings may
not know what the backup does, because they were damaged, or the add-on was installed again.

Nothing here reads or changes a file. All settings have the structure of ``meta.json``, as
``complete_meta`` returns it. Decks are compared by tab (see ``config_manager.tab_key``).
"""

import copy
from collections.abc import Iterable
from typing import Any

from .config_manager import SECRET_SETTINGS
from .config_manager import add_foreign_notes
from .config_manager import add_knowledge
from .config_manager import decks_by_tab
from .config_manager import foreign_notes
from .config_manager import local_deck_candidates
from .config_manager import remove_local_decks
from .config_manager import set_local_deck
from .config_manager import spreadsheet_of
from .config_manager import tab_in_use
from .config_manager import tab_key
from .config_manager import tab_of
from .config_manager import what_is_remembered
from .note_type_marks import Marks
from .sheet_url import link_to

# What a tab without notes in Anki has in the settings
NO_NOTES: dict[str, Any] = {
    "local_deck_id": None,
    "other_deck_ids": [],
    "note_types": {},
    "unclear_notes": {},
}


def with_former_links(
    current: dict[str, Any], stored: dict[str, Any]
) -> dict[str, Any]:
    """
    Returns the present settings in which local decks belong to the same tab as in a backup,
    if the one that has them now had none then.

    A synchronization may go on with the deck that the same tab has under another link (see
    ``decks.ensure_local_deck``). Without this, the restored notes would count as those of
    one tab, and the present ones as those of another. If both had a deck, the restore finds
    out itself that they have to go back to these.
    """
    then = decks_by_tab(stored)
    without_deck = {tab for tab, info in then.items() if not info["local_deck_id"]}
    for tab in then:
        now = decks_by_tab(current)
        for here in without_deck & now.keys() - {tab}:
            is_same_spreadsheet = spreadsheet_of(here) == spreadsheet_of(tab)
            is_same_deck = now[here]["local_deck_id"] == then[tab]["local_deck_id"]
            if tab not in without_deck and is_same_spreadsheet and is_same_deck:
                current = with_other_tab(current, here, tab)
    return current


def tell_tabs_apart(
    stored: dict[str, Any], current: dict[str, Any], marks: Marks
) -> tuple[dict[str, Any], dict[str, Any]]:
    """
    Returns the settings of a backup and the present ones, with the same tab for the same
    link.

    A link that names no tab leads to the first one. That may have been another one when the
    backup was made, or on the computer where it was made. Then one that names the tab
    replaces it, as far as the decks, the note types and their marks tell which one it is.
    """
    now, then = decks_by_tab(current), decks_by_tab(stored)
    for tab in [tab for tab in then if tab in now and tab.endswith("#")]:
        if _have_same_notes(now[tab], then[tab]):
            continue
        here = _tab_of_notes(tab, now[tab], then, marks)
        there = _tab_of_notes(tab, then[tab], now, marks)
        # If nothing tells it for one of them, both count as the same, except if the tab of
        # the other one has a deck of its own there.
        if here is None:
            here = tab if there in now else there
        if there is None:
            there = tab if here in then else here
        if here and there and here != there:
            if here not in now:
                current = with_other_tab(current, tab, here)
            if there not in then:
                stored = with_other_tab(stored, tab, there)
    return stored, current


def _tab_of_notes(
    tab: str, info: dict[str, Any], others: dict[str, dict[str, Any]], marks: Marks
) -> str | None:
    """
    Returns the key of the tab that the notes of a deck come from, whose link names none, or
    None if nothing tells it.

    Args:
        others: The decks in the other settings. One of them may have these notes.
    """
    gid = marks.gid_of(tab, dict.fromkeys(map(int, info["note_types"]), 1))
    if gid:
        return tab_key(tab, gid)
    for other, its in others.items():
        if spreadsheet_of(other) == spreadsheet_of(tab) and _have_same_notes(info, its):
            return other
    return None if gid is None else tab


def _have_same_notes(info: dict[str, Any], other: dict[str, Any]) -> bool:
    """
    Checks whether two entries of the same spreadsheet are about the same notes: they have a
    common deck, and a common note type if both were synchronized.
    """
    decks = {*local_deck_candidates(info)} & {*local_deck_candidates(other)}
    then, now = info["note_types"].keys(), other["note_types"].keys()
    return bool(decks and (not then or not now or then & now))


def with_present_tabs(
    stored: dict[str, Any], current: dict[str, Any], marks: Marks
) -> dict[str, Any]:
    """
    Returns the settings of a backup with the present links of the spreadsheets whose notes
    come from another tab now, or from the same one under another link.

    The user may have replaced the tab with a copy, or the whole spreadsheet with a file. So
    the link in the backup may lead to a tab that is outdated, or does not exist any more.
    The deck went on with the other one if that has the deck and a note type of the first one
    now. If the settings were lost since then, only the marks of the note types tell. But a
    link that names no tab only gets one that is in use here: apart from that, each
    synchronization finds out what the marks tell (see ``decks.choose_tab``).
    """
    now, then = decks_by_tab(current), decks_by_tab(stored)
    new = [tab for tab in reversed(now) if tab not in then]  # the connected one first
    for old in [tab for tab in reversed(then) if tab not in now]:
        same = [tab for tab in new if _is_continued(old, then[old], tab, now[tab])]
        marked = marks.went_on_as(old, map(int, then[old]["note_types"]))
        if marked in new or not old.endswith("#"):
            same.append(marked)
        tab = next(iter(same), old)
        if tab not in then:
            stored = with_other_tab(stored, old, tab)
            then[tab] = then.pop(old)
            new = [other for other in new if other != tab]
    return stored


def _is_continued(
    old: str, old_info: dict[str, Any], tab: str, info: dict[str, Any]
) -> bool:
    if tab_in_use(old, old_info) == tab_in_use(tab, info):
        return True  # Only one of both links names the tab.
    is_same_spreadsheet = spreadsheet_of(old) == spreadsheet_of(tab)
    return is_same_spreadsheet and _have_same_notes(old_info, info)


def changed_tabs(before: dict[str, Any], after: dict[str, Any]) -> dict[str, str]:
    """
    Returns which tabs of a backup have another link in the second settings, as ``{old:
    new}`` (see ``with_present_tabs``).
    """
    # A deck belongs to one tab only. Without one, there are no notes to tell apart.
    tabs = {info["local_deck_id"]: tab for tab, info in decks_by_tab(after).items()}
    found = {
        tab: tabs[info["local_deck_id"]]
        for tab, info in decks_by_tab(before).items()
        if info["local_deck_id"]
    }
    return {old: new for old, new in found.items() if old != new}


def with_other_tab(stored: dict[str, Any], old: str, new: str) -> dict[str, Any]:
    """
    Returns settings with the link of another tab for one of the tabs. If they have the other
    one, too, both change places.
    """
    stored = copy.deepcopy(stored)
    tabs, disconnected = decks_by_tab(stored), stored["disconnected_decks"]
    links = {old: new, new: old} if new in tabs else {old: new}
    left = {tab: disconnected.pop(tab) for tab in links if tab in disconnected}
    for tab, link in links.items():
        tabs[tab].update(_link_of(link))
    disconnected.update({links[tab]: info for tab, info in left.items()})
    return stored


def _link_of(tab: str) -> dict[str, str | None]:
    """Returns the fields of a deck that tell which tab it is synchronized with."""
    spreadsheet, _, gid = tab.partition("#")
    return {
        "remote_deck_url": link_to(spreadsheet, gid),
        "sheet_gid": gid or None,
        "followed_gid": None,
    }


def without_notes(stored: dict[str, Any], tab: str) -> dict[str, Any]:
    """Returns settings in which a tab was connected, but not synchronized yet."""
    stored = copy.deepcopy(stored)
    decks_by_tab(stored)[tab].update(copy.deepcopy(NO_NOTES))
    return stored


def unite_tabs(current: dict[str, Any], old: str, new: str) -> None:
    """
    Makes one of two tabs in the present settings, after they turned out to be the same.
    From then on it has the second key, connected or not.
    """
    now = decks_by_tab(current)
    united = now[new]
    add_knowledge(united, now[old])
    if current["disconnected_decks"].pop(old, None) is None:
        # The first one is connected, so the other one is not.
        current["decks"][spreadsheet_of(old)].update({**united, **_link_of(new)})
        del current["disconnected_decks"][new]


def with_united_tab(stored: dict[str, Any], old: str, new: str) -> dict[str, Any]:
    """
    Returns the settings of a backup with the link of another tab for one of the tabs, after
    they turned out to be the same. If they have the other one, too, it had no deck.
    """
    stored = copy.deepcopy(stored)
    then = decks_by_tab(stored)
    if new not in then:
        return with_other_tab(stored, old, new)
    set_local_deck(then[new], then[old]["local_deck_id"], then[old]["local_deck_name"])
    unite_tabs(stored, old, new)
    return stored


def learn_decks(current: dict[str, Any], stored: dict[str, Any]) -> None:
    """
    Adds to the present settings what only the backup knows of the decks. The tabs that are
    missing are added as if they had been disconnected.

    A deck that belongs to another tab now stays with that one. If both had it, each of them
    would overwrite the notes of the other.
    """
    now, then = decks_by_tab(current), decks_by_tab(stored)
    for tab in reversed(then):  # the connected ones first
        others = [info for key, info in now.items() if key != tab]
        learned = _without_what_others_have(then[tab], others)
        if tab in now:
            add_knowledge(now[tab], learned)
        else:
            now[tab] = current["disconnected_decks"][tab] = learned


def _without_what_others_have(
    deck_info: dict[str, Any], others: Iterable[dict[str, Any]]
) -> dict[str, Any]:
    info = what_is_remembered(copy.deepcopy(deck_info))
    decks = {*local_deck_candidates(info)}
    lost, shared = set(), set()
    for other in others:
        shared.update(other["note_types"])
        if taken := decks.intersection(local_deck_candidates(other)):
            # The notes in it went with the deck.
            remove_local_decks(info, taken)
            lost.update(other["note_types"])
    types = {i: name for i, name in info["note_types"].items() if i not in lost}
    # If another tab has the same note type, the notes must be examined again.
    unclear = info["unclear_notes"].items()
    examined = {i: notes for i, notes in unclear if i not in shared}
    return {**info, "note_types": types, "unclear_notes": examined}


def go_back_to_deck(
    current: dict[str, Any], stored: dict[str, Any], tab: str, decks: set[int]
) -> None:
    """
    Lets a tab in the present settings have the local deck again that it has in a backup.

    Args:
        current: The present settings, after ``learn_decks``. If they do not know that deck,
            it does not exist any more, or belongs to another tab now.
        decks: The other local decks of the tab, which it forgets. The backup may have them
            as those of the same tab under another link: a synchronization goes on with
            these, too.
    """
    now, then = decks_by_tab(current), decks_by_tab(stored)
    info, its = now[tab], then[tab]
    others = {key: other for key, other in then.items() if key != tab}
    info.update(_without_what_others_have(info, others.values()))
    remove_local_decks(info, decks)
    if its["local_deck_id"] in local_deck_candidates(info):
        set_local_deck(info, its["local_deck_id"], its["local_deck_name"])
    for key, other in others.items():
        if not decks.isdisjoint(local_deck_candidates(other)):
            present = (value for name, value in now.items() if name != key)
            add_knowledge(now[key], _without_what_others_have(other, present))


def settings_to_restore(
    current: dict[str, Any], stored: dict[str, Any], with_decks: bool
) -> dict[str, Any]:
    """
    Returns the settings of a backup, and with them what it cannot know: the present API
    keys, the spreadsheets that were connected since, and what all of them have in Anki.

    Args:
        current: The present settings, after ``learn_decks``.
        with_decks: The notes are those of the backup, too.
    """
    now, then = decks_by_tab(current), decks_by_tab(stored)

    def updated(tab: str, info: dict[str, Any]) -> dict[str, Any]:
        entries = [now[tab]]
        if with_decks and tab in then:
            entries.append(then[tab])
        return {**info, **_association(info, entries)}

    since = {k: v for k, v in current["decks"].items() if k not in stored["decks"]}
    # The first one of two spreadsheets with the same title gets the name without a number.
    decks = {
        key: updated(tab_of(key, info), info)
        for key, info in {**stored["decks"], **since}.items()
    }
    connected = {tab_of(key, info) for key, info in decks.items()}
    disconnected = {
        tab: updated(tab, what_is_remembered(info))
        for tab, info in now.items()
        if tab not in connected
    }
    return copy.deepcopy(
        {
            **stored,
            "config": _with_current_secrets(stored["config"], current["config"]),
            "decks": decks,
            "disconnected_decks": disconnected,
            "options_groups": _options_groups(current, stored),
        }
    )


def _association(
    deck_info: dict[str, Any], entries: list[dict[str, Any]]
) -> dict[str, Any]:
    """
    Returns what connects a tab with the decks and notes in Anki.

    Args:
        deck_info: Its entry in the restored settings, whose names are used.
        entries: The present one, and if its notes come back that of the backup.
    """
    names = {i: name for entry in entries for i, name in entry["note_types"].items()}
    names |= {i: name for i, name in deck_info["note_types"].items() if i in names}
    unclear = {}
    for i in names:
        having = [
            entry["unclear_notes"] for entry in entries if i in entry["note_types"]
        ]
        # A note type that was not examined in one of them has to be examined.
        if all(i in notes for notes in having):
            unclear[i] = sorted({note for notes in having for note in notes[i]})
    association = {
        "local_deck_id": entries[0]["local_deck_id"],
        "other_deck_ids": entries[0]["other_deck_ids"],
        "note_types": names,
        "unclear_notes": unclear,
        "note_types_checked": False,
        "deletion_declined": any(entry.get("deletion_declined") for entry in entries),
    }
    for entry in entries:
        add_foreign_notes(association, foreign_notes(entry))
    return association


def _options_groups(
    current: dict[str, Any], stored: dict[str, Any]
) -> dict[str, list[int]]:
    groups = {**current["options_groups"]}
    for purpose, ids in stored["options_groups"].items():
        # The last one that exists is in use: that of the backup, if the decks come back.
        groups[purpose] = [i for i in groups.get(purpose, ()) if i not in ids] + ids
    return groups


def _with_current_secrets(
    stored: dict[str, Any], current: dict[str, Any]
) -> dict[str, Any]:
    """
    Returns the section ``config`` of a backup with the present API keys.

    Backups of older versions contain keys. They are only used where there is none now.
    """
    config = {**stored}
    for name in SECRET_SETTINGS:
        config[name] = (
            {**stored[name], **current[name]}  # one key for each service
            if isinstance(stored[name], dict)
            else current[name] or stored[name]
        )
    if current["image_processor_imgbb_key"]:
        # It was entered together with this address, and maybe for a newer script.
        address = current["image_processor_webapp_url"]
        config["image_processor_webapp_url"] = (
            address or stored["image_processor_webapp_url"]
        )
    service = "ai_assistance_service"
    is_exposed = is_key_in_cards(current) and current[service] == config[service]
    if current["ai_assistance_api_keys"] and not is_exposed:
        # The user may have turned this off, or never turned it on, to protect the key.
        config["ai_assistance_mobile_enabled"] = False
    return config


def is_key_in_cards(config: dict[str, Any]) -> bool:
    """Checks whether the settings let the cards contain an API key."""
    names = ("ai_assistance_enabled", "ai_assistance_mobile_enabled")
    return all(config[name] for name in names)
