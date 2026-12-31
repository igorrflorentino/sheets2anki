"""``meta.json`` must survive crashes, damage and failed writes."""

import codecs
import json
import os
import shutil
import types
import zipfile
from pathlib import Path

import pytest
from aqt.addons import AddonInfo
from aqt.addons import AddonManager
from aqt.qt import QAction

from src import config_manager
from src import meta_store
from src import paths
from src.meta_store import MetaStoreError

pytestmark = pytest.mark.unit

GOOD = {"decks": {"id": {"remote_deck_name": "Biologia ção"}}}
NEWER = {"decks": {}}
DAMAGE = ['{"decks": {"id"', "", "[]", "\x00\x00"]


@pytest.fixture
def meta(addon_dir):
    return addon_dir / "meta.json"


@pytest.fixture
def meta_copy(addon_dir):
    return addon_dir / "user_files" / "meta.json.bak"


def files(folder):
    return sorted(path.name for path in folder.rglob("*") if path.is_file())


def set_aside(folder):
    return [f.read_text("utf-8") for f in folder.iterdir() if ".corrupt-" in f.name]


def test_the_sections_are_those_of_the_settings():
    assert set(meta_store.SECTIONS) == set(config_manager.DEFAULT_CONFIG)


def test_there_is_no_file_at_first():
    assert meta_store.load() is None


def test_saved_data_is_read_back(meta, meta_copy, addon_dir):
    meta_store.save(GOOD)

    assert meta_store.load() == GOOD
    assert "ção" in meta.read_text(encoding="utf-8")
    assert meta_copy.read_text("utf-8") == meta.read_text("utf-8")
    assert files(addon_dir) == ["meta.json", "meta.json.bak"]


def test_nothing_that_was_deleted_stays_in_the_copy(meta_copy):
    meta_store.save({"config": {"ai_assistance_api_keys": {"claude": "SECRET"}}})
    meta_store.save({"config": {"ai_assistance_api_keys": {}}})

    assert "SECRET" not in meta_copy.read_text("utf-8")


def test_saving_the_same_data_writes_nothing(monkeypatch):
    meta_store.save(GOOD)
    monkeypatch.setattr(meta_store, "_write_atomic", None)

    meta_store.save(json.loads(json.dumps(GOOD)))
    meta_store.check()


@pytest.mark.parametrize("damage", DAMAGE)
def test_a_damaged_file_is_restored_from_the_copy(meta, addon_dir, damage):
    meta_store.save(NEWER)
    meta_store.save(GOOD)
    meta.write_text(damage, encoding="utf-8")

    assert meta_store.load() == GOOD
    assert json.loads(meta.read_text("utf-8")) == GOOD
    assert set_aside(addon_dir) == [damage]


@pytest.mark.parametrize("copy", [None, *DAMAGE, '{"mod": 5}'])
def test_damage_without_a_copy_is_never_overwritten(meta, meta_copy, copy):
    meta.write_text("{damaged", encoding="utf-8")
    if copy is not None:
        meta_copy.parent.mkdir()
        meta_copy.write_text(copy, encoding="utf-8")

    for function in (meta_store.load, meta_store.check):
        with pytest.raises(MetaStoreError, match="no usable copy"):
            function()
    with pytest.raises(MetaStoreError, match="no usable copy"):
        meta_store.save(GOOD)
    assert meta.read_text("utf-8") == "{damaged"


def test_a_damaged_file_can_be_replaced_on_purpose(meta, addon_dir):
    meta.write_text("{damaged", encoding="utf-8")

    meta_store.save(GOOD, replace_damaged=True)

    assert meta_store.load() == GOOD
    assert set_aside(addon_dir) == ["{damaged"]


def test_the_copy_is_not_needed_to_save(meta, addon_dir):
    (addon_dir / "user_files").write_text("not a folder")

    meta_store.save(GOOD)

    assert json.loads(meta.read_text("utf-8")) == GOOD


@pytest.mark.parametrize("stored", [None, {}, {"mod": 5}])
def test_a_new_installation_has_no_copy(meta, addon_dir, stored):
    if stored is not None:
        meta.write_text(json.dumps(stored), encoding="utf-8")

    meta_store.check()

    assert "meta.json.bak" not in files(addon_dir)


def test_settings_of_an_older_version_are_copied(meta, meta_copy):
    """It kept no copy. The first start of this one does."""
    meta.write_text(json.dumps(GOOD), encoding="utf-8")

    meta_store.check()

    assert json.loads(meta_copy.read_text("utf-8")) == GOOD


def test_a_failed_repair_is_reported(meta, monkeypatch):
    meta_store.save(GOOD)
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


def test_a_failed_write_leaves_the_old_file(meta, meta_copy, addon_dir, monkeypatch):
    meta_store.save(GOOD)

    def fail(*_):
        raise OSError("disk error")

    monkeypatch.setattr(os, "replace", fail)

    with pytest.raises(MetaStoreError, match="disk error"):
        meta_store.save(NEWER)
    assert json.loads(meta.read_text("utf-8")) == GOOD
    assert json.loads(meta_copy.read_text("utf-8")) == GOOD
    assert files(addon_dir) == ["meta.json", "meta.json.bak"]


def test_data_that_is_not_json_leaves_the_old_file(meta):
    meta_store.save(GOOD)

    with pytest.raises(MetaStoreError):
        meta_store.save({"decks": {1, 2}})
    assert meta_store.load() == GOOD


def test_a_byte_order_mark_does_no_harm(meta):
    # Regression: some editors write one. Anki takes such a file for an empty one, and the
    # add-on took it for damaged: the last changes of the user were lost.
    meta_store.save(NEWER)
    meta.write_text(json.dumps(GOOD), encoding="utf-8-sig")

    assert meta_store.load() == GOOD
    assert meta.read_bytes().startswith(codecs.BOM_UTF8)

    meta_store.check()

    assert json.loads(meta.read_text("utf-8")) == GOOD


def test_half_a_character_does_no_harm(meta):
    # Regression: JSON allows it, UTF-8 does not. No setting could be saved any more.
    meta.write_text('{"decks": {"id": {"remote_deck_name": "ção \\ud83d"}}}', "utf-8")
    data = meta_store.load()

    meta_store.save({**data, "config": {}})

    assert meta_store.load() == {
        "decks": {"id": {"remote_deck_name": "ção \ud83d"}},
        "config": {},
    }


class TestUndoneOnFailure:
    """A restore that fails must leave the settings exactly as they were."""

    class Failure(Exception):
        pass

    @staticmethod
    def contents(folder):
        paths = (path for path in folder.rglob("*") if path.is_file())
        return {path.name: path.read_bytes() for path in paths}

    @staticmethod
    def nothing(_meta, _meta_copy):
        pass

    @staticmethod
    def without_copy(meta, _):
        meta.write_text(json.dumps(GOOD), encoding="utf-8")

    @staticmethod
    def with_copy(_meta, _meta_copy):
        meta_store.save(GOOD)

    @staticmethod
    def damaged(meta, _):
        meta.write_text("{damaged", encoding="utf-8")

    @pytest.mark.parametrize("prepare", [nothing, without_copy, with_copy, damaged])
    def test_everything_is_as_before(self, meta, meta_copy, addon_dir, prepare):
        # Regression: a damaged file became one with the defaults, which looks like an
        # installation without any decks.
        prepare(meta, meta_copy)
        before = self.contents(addon_dir)

        with pytest.raises(self.Failure), meta_store.undone_on_failure():
            meta_store.save(NEWER, replace_damaged=True)
            assert json.loads(meta.read_text("utf-8")) == NEWER
            raise self.Failure

        after = self.contents(addon_dir)
        # What was set aside stays: it is only a copy of the damaged file.
        assert {n: c for n, c in after.items() if ".corrupt-" not in n} == before

    def test_nothing_is_undone_after_a_success(self, addon_dir):
        meta_store.save(GOOD)

        with meta_store.undone_on_failure():
            meta_store.save(NEWER)

        assert meta_store.load() == NEWER
        assert files(addon_dir) == ["meta.json", "meta.json.bak"]

    def test_the_disk_becomes_full_meanwhile(self, addon_dir, monkeypatch):
        # Regression: putting the settings back wrote them again, which needs space.
        meta_store.save(GOOD)
        before = self.contents(addon_dir)

        with pytest.raises(self.Failure), meta_store.undone_on_failure():
            meta_store.save(NEWER)
            monkeypatch.setattr(meta_store, "_write_atomic", self.full_disk)
            monkeypatch.setattr(meta_store.shutil, "copy2", self.full_disk)
            raise self.Failure

        assert self.contents(addon_dir) == before

    @staticmethod
    def full_disk(*_):
        raise OSError("No space left on device")

    def test_the_disk_is_full_already(self, addon_dir, monkeypatch):
        def copy_a_part(_, target):
            Path(target).write_text('{"decks', encoding="utf-8")
            self.full_disk()

        meta_store.save(GOOD)
        before = self.contents(addon_dir)
        monkeypatch.setattr(meta_store.shutil, "copy2", copy_a_part)

        with (
            pytest.raises(MetaStoreError, match="present settings: No space left"),
            meta_store.undone_on_failure(),
        ):
            pytest.fail("Nothing may change if it could not be undone.")

        assert self.contents(addon_dir) == before

    def test_anki_ended_in_the_middle(self, meta, addon_dir):
        meta_store.save(GOOD)
        shutil.copy(meta, f"{meta}.before")

        meta_store.check()

        assert files(addon_dir) == ["meta.json", "meta.json.bak"]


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


class TestAnkiWritesToTheFileToo:
    """
    It keeps the installed version there, among other things. It takes a damaged file for
    an empty one, and writes one without any settings of the add-on.
    """

    PACKAGE = "1234567890"

    @pytest.fixture
    def installed(self, mw, tmp_path, monkeypatch):
        """The folder of the add-on, among those of Anki's add-ons."""
        folder = tmp_path / "addons21" / self.PACKAGE
        folder.mkdir(parents=True)
        (folder / "__init__.py").touch()
        monkeypatch.setattr(paths, "addon_dir", lambda: str(folder))
        # The real one moves the folder to the trash.
        monkeypatch.setattr(
            AddonManager, "deleteAddon", lambda *_: shutil.rmtree(folder)
        )
        return folder

    @pytest.fixture
    def manager(self, mw, installed):
        window = types.SimpleNamespace(
            form=types.SimpleNamespace(actionAdd_ons=QAction(mw)),
            pm=types.SimpleNamespace(addonFolder=lambda: str(installed.parent)),
        )
        return AddonManager(window)

    def turn_off(self, manager, _):
        manager.toggleEnabled(self.PACKAGE, False)

    def look_for_updates(self, manager, _):
        info = AddonInfo(
            id=int(self.PACKAGE),
            modified=1700000000,
            min_version=250700,
            max_version=250900,
        )
        manager.update_supported_versions([info])

    def install_update(self, manager, tmp_path):
        package = tmp_path / "update.ankiaddon"
        with zipfile.ZipFile(package, "w") as archive:
            archive.writestr("__init__.py", "")
        manifest = {"package": self.PACKAGE, "name": "Sheets2Anki"}
        manager.install(str(package), manifest)

    @pytest.mark.parametrize("damage", [None, *DAMAGE[:2], DAMAGE[3]])
    @pytest.mark.parametrize("action", [turn_off, look_for_updates, install_update])
    def test_the_settings_survive(self, installed, manager, tmp_path, action, damage):
        file = installed / "meta.json"
        meta_store.save({**GOOD, "mod": 1})
        if damage is not None:
            file.write_text(damage, encoding="utf-8")

        action(self, manager, tmp_path)
        by_anki = json.loads(file.read_text("utf-8"))

        assert meta_store.load()["decks"] == GOOD["decks"]
        stored = json.loads(file.read_text("utf-8"))
        assert stored == {**GOOD, "mod": 1, **by_anki}
        assert not set_aside(installed) or damage is not None
