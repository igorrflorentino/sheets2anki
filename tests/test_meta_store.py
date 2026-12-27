"""``meta.json`` must survive crashes, damage and failed writes."""

import json
import os

import pytest

from src import meta_store
from src.meta_store import MetaStoreError

pytestmark = pytest.mark.unit

GOOD = {"decks": {"id": {"remote_deck_name": "Biologia ção"}}}


@pytest.fixture
def meta(addon_dir):
    return addon_dir / "meta.json"


def files(folder):
    return sorted(path.name for path in folder.iterdir())


def test_there_is_no_file_at_first():
    assert meta_store.load() is None


def test_saved_data_is_read_back(meta, addon_dir):
    meta_store.save(GOOD)

    assert meta_store.load() == GOOD
    assert "ção" in meta.read_text(encoding="utf-8")
    assert files(addon_dir) == ["meta.json"]


def test_the_previous_version_is_kept(meta, addon_dir):
    meta_store.save(GOOD)
    meta_store.save({"decks": {}})

    assert json.loads((addon_dir / "meta.json.bak").read_text("utf-8")) == GOOD


def test_saving_the_same_data_writes_nothing(meta, addon_dir, monkeypatch):
    meta_store.save(GOOD)
    monkeypatch.setattr(meta_store, "_write_atomic", None)

    meta_store.save(json.loads(json.dumps(GOOD)))

    assert files(addon_dir) == ["meta.json"]


@pytest.mark.parametrize("damage", ['{"decks": {"id"', "", "[]", "\x00\x00"])
def test_a_damaged_file_is_restored_from_the_backup(meta, addon_dir, damage):
    meta_store.save(GOOD)
    meta_store.save({"decks": {}})
    meta.write_text(damage, encoding="utf-8")

    assert meta_store.load() == GOOD
    assert json.loads(meta.read_text("utf-8")) == GOOD
    set_aside = [f for f in addon_dir.iterdir() if ".corrupt-" in f.name]
    assert [f.read_text("utf-8") for f in set_aside] == [damage]


def test_damage_without_a_backup_is_never_overwritten(meta):
    meta.write_text("{damaged", encoding="utf-8")

    with pytest.raises(MetaStoreError, match="no usable backup"):
        meta_store.load()
    with pytest.raises(MetaStoreError, match="no usable backup"):
        meta_store.save(GOOD)
    assert meta.read_text("utf-8") == "{damaged"


def test_a_damaged_file_can_be_replaced_on_purpose(meta, addon_dir):
    meta.write_text("{damaged", encoding="utf-8")

    meta_store.save(GOOD, replace_damaged=True)

    assert meta_store.load() == GOOD
    kept = [f.read_text("utf-8") for f in addon_dir.iterdir() if ".corrupt-" in f.name]
    assert kept == ["{damaged"]


def test_a_failed_repair_is_reported(meta, monkeypatch):
    meta_store.save(GOOD)
    meta_store.save({"decks": {}})
    meta.write_text("{damaged", encoding="utf-8")

    def full_disk(*_):
        raise OSError("No space left on device")

    monkeypatch.setattr(meta_store.shutil, "copy2", full_disk)

    with pytest.raises(MetaStoreError, match="Cannot repair .* No space left"):
        meta_store.load()
    assert meta.read_text("utf-8") == "{damaged"


def test_an_unreadable_file_is_reported(meta):
    meta.mkdir()

    with pytest.raises(MetaStoreError, match="Cannot read"):
        meta_store.load()


def test_a_failed_write_leaves_the_old_file(meta, addon_dir, monkeypatch):
    meta_store.save(GOOD)

    def fail(*_):
        raise OSError("disk error")

    monkeypatch.setattr(os, "replace", fail)

    with pytest.raises(MetaStoreError, match="disk error"):
        meta_store.save({"decks": {}})
    assert json.loads(meta.read_text("utf-8")) == GOOD
    assert files(addon_dir) == ["meta.json"]


def test_data_that_is_not_json_leaves_the_old_file(meta):
    meta_store.save(GOOD)

    with pytest.raises(MetaStoreError):
        meta_store.save({"decks": {1, 2}})
    assert meta_store.load() == GOOD


class TestLockedFile:
    """On Windows another program may hold the file for a moment."""

    @staticmethod
    def lock(monkeypatch, times):
        replace = os.replace
        attempts = []

        def locked(source, target):
            attempts.append(target)
            if len(attempts) <= times:
                raise PermissionError("in use")
            replace(source, target)

        monkeypatch.setattr(os, "replace", locked)
        monkeypatch.setattr(meta_store.time, "sleep", lambda _: None)

    def test_is_tried_again(self, monkeypatch):
        self.lock(monkeypatch, times=2)

        meta_store.save(GOOD)

        assert meta_store.load() == GOOD

    def test_is_reported_in_the_end(self, monkeypatch, addon_dir):
        self.lock(monkeypatch, times=99)

        with pytest.raises(MetaStoreError, match="in use"):
            meta_store.save(GOOD)
        assert files(addon_dir) == []
