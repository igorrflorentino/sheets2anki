"""Helpers for the tests of backups."""

import contextlib
import json
import sqlite3
import zipfile
from datetime import datetime

from anki.exporting import AnkiPackageExporter

from src import anki_ops
from src import backup_system as bs
from src import config_manager as cm
from src import decks

ROW = ("1", "Q?", "A!", "true", "Ana")
ROW_2 = ("2", "Q2?", "A2!", "true", "Ana")
ROW_3 = ("3", "Q3?", "A3!", "true", "Ana")


def state(col):
    """Everything a restore must bring back, except the ids of decks."""
    cards = col.db.all(
        "select n.id, n.guid, n.mid, n.flds, n.tags, c.id, c.ivl, c.reps, c.due, c.did "
        "from notes n join cards c on c.nid = n.id order by c.id"
    )
    return [[*card[:-1], col.decks.name(card[-1])] for card in cards]


def deck_name(col, connected):
    return col.decks.name(connected.deck_id)


def rows_in(col, connected):
    """The IDs of all notes in the area of a spreadsheet, and "mine" for the user's own."""
    area = decks.own_area(col, connected.key)
    notes = map(col.get_note, anki_ops.note_ids_in_decks(col, area))
    return sorted(note["ID"] if "ID" in note else note["Front"] for note in notes)


def deck_names(col):
    """Returns the names of all decks but the root deck, which may be empty."""
    return {deck["name"] for deck in col.decks.all()} - {"Sheets2Anki"}


def old_backup(col, path, meta=None, **info):
    """
    Creates a complete backup the way version 3.0.3 did: with Anki's old exporter, only
    with the decks below the root deck, and with API keys.
    """
    exporter = AnkiPackageExporter(col)
    exporter.did = col.decks.id("Sheets2Anki")
    exporter.includeSched = True
    exporter.includeMedia = True
    package = path.with_suffix(".apkg")
    exporter.exportInto(str(package))
    info = {
        "version": "2.0",
        "addon_version": "2.0",  # Versions 3.0.0 to 3.0.3 stored this.
        "created_at": datetime.now().isoformat(),
        "apkg_included": True,
        "config_only": False,
        **info,
    }
    with zipfile.ZipFile(path, "w") as archive:
        archive.write(package, bs.DECK_FILE)
        archive.writestr(bs.INFO_FILE, json.dumps(info))
        archive.writestr(bs.SETTINGS_FILE, json.dumps(meta or cm.get_meta()))
        archive.writestr("config/config.json", '{"config": {"debug": true}}')


def edit_decks(path, change):
    """Calls ``change`` with the database in a backup of ``old_backup``."""
    package, collection = path.with_suffix(".edit"), path.with_suffix(".sqlite")
    with zipfile.ZipFile(path) as archive:
        package.write_bytes(archive.read(bs.DECK_FILE))
    with zipfile.ZipFile(package) as archive:
        collection.write_bytes(archive.read("collection.anki21"))
    with contextlib.closing(sqlite3.connect(collection)) as db, db:
        change(db)
    edit_zip(package, **{"collection.anki21": collection.read_bytes()})
    edit_zip(path, **{bs.DECK_FILE: package.read_bytes()})


def edit_zip(path, **changes):
    """Rewrites members of a ZIP file. None removes one."""
    with zipfile.ZipFile(path) as archive:
        members = {name: archive.read(name) for name in archive.namelist()}
    for name, content in changes.items():
        members[name] = content
    with zipfile.ZipFile(path, "w") as archive:
        for name, content in members.items():
            if content is not None:
                archive.writestr(name, content)
