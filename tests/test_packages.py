"""Building the .ankiaddon packages, checking them, and installing them in Anki."""

import importlib
import json
import runpy
import sys
import zipfile
from pathlib import Path
from types import SimpleNamespace

import aqt.addons
import pytest
from aqt.qt import QAction

pytestmark = pytest.mark.integration

ROOT = Path(__file__).parent.parent
MODE_FILE = "src/templates_and_definitions.py"


@pytest.fixture(autouse=True)
def _scripts(monkeypatch):
    """Makes the scripts importable, as they are for each other when one is run."""
    monkeypatch.setattr(sys, "path", [str(ROOT / "scripts"), *sys.path])


@pytest.fixture
def builder():
    return importlib.import_module("build_packages")


@pytest.fixture
def validate():
    return importlib.import_module("validate_packages").validate_package


@pytest.fixture
def small_root(tmp_path):
    """The folder of a very small add-on, as it looks on the computer of a developer."""
    root = tmp_path / "add-on"
    manifest = {"package": "sheets2anki", "name": "Sheets2Anki", "version": "1.2.3"}
    files = {
        "__init__.py": "",
        "manifest.json": json.dumps(manifest),
        "config.json": "{}",
        "README.md": "Über",
        "LICENSE": "MIT",
        "pyproject.toml": '[project]\nversion = "1.2.3"\n',
        "src/__init__.py": "",
        MODE_FILE: "# IS_DEVELOPMENT_MODE\nIS_DEVELOPMENT_MODE = True\n",
        # What must stay on this computer
        "meta.json": '{"api_key": "SECRET"}',
        "user_files/meta.json.bak": '{"api_key": "SECRET"}',
        "debug_sheets2anki.log": "SECRET",
        "src/.DS_Store": "SECRET",
        "src/notes.txt": "SECRET",
        "src/ui/__pycache__/x.cpython-313.pyc": "SECRET",
        "libs/bs4/__init__.py": "",
        "tests/test_x.py": "",
    }
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return root


def read(package: Path) -> dict[str, str]:
    with zipfile.ZipFile(package) as file:
        return {name: file.read(name).decode() for name in file.namelist()}


# =============================================================================
# BUILDING
# =============================================================================


@pytest.mark.parametrize("kind", ["ankiweb", "standalone"])
def test_contents(builder, small_root, tmp_path, kind):
    path = builder.build(kind, tmp_path / "build", small_root)

    files = read(path)
    assert set(files) == {
        "__init__.py",
        "manifest.json",
        "config.json",
        "README.md",
        "LICENSE",
        "src/__init__.py",
        MODE_FILE,
    }
    assert "SECRET" not in "".join(files.values())
    assert files[MODE_FILE].endswith("\nIS_DEVELOPMENT_MODE = False\n")
    assert files["README.md"] == "Über"
    # The repository itself stays in development mode.
    assert "= True" in (small_root / MODE_FILE).read_text()


def test_manifests(builder, small_root, tmp_path, monkeypatch):
    monkeypatch.setattr(builder.time, "time", lambda: 1800000000.5)
    ankiweb, standalone = (
        json.loads(read(builder.build(kind, tmp_path, small_root))["manifest.json"])
        for kind in builder.PACKAGES
    )

    essential = {
        "package": "sheets2anki",
        "name": "Sheets2Anki",
        "human_version": "1.2.3",
    }
    assert ankiweb == essential
    # Regression: the time was the same in every release.
    assert standalone == {**essential, "version": "1.2.3", "mod": 1800000000}


@pytest.mark.parametrize(
    "file, text, message",
    [
        ("LICENSE", None, "LICENSE"),
        ("src/broken.py", "def x(:", "broken.py: invalid syntax"),
        (MODE_FILE, "IS_DEVELOPMENT_MODE = False\n", "does not set"),
        ("pyproject.toml", '[project]\nversion = "1.2.4"\n', "versions differ"),
    ],
)
def test_problems_are_errors(builder, small_root, tmp_path, file, text, message):
    """Regression: a missing file or a development build was only a printed remark."""
    if text is None:
        (small_root / file).unlink()
    else:
        (small_root / file).write_text(text)

    with pytest.raises(builder.BuildError, match=message):
        builder.build("ankiweb", tmp_path / "build", small_root)

    assert not list(tmp_path.glob("build/*"))


# =============================================================================
# CHECKING
# =============================================================================


@pytest.mark.parametrize(
    "file, text, message",
    [
        ("config.json", None, "Missing: config.json"),
        ("src/__pycache__/x.pyc", "", "Does not belong in a package: src/__pycache__"),
        ("meta.json", "{}", "Does not belong in a package: meta.json"),
        ("src/../../x.py", "", "Does not belong in a package: src/../../x.py"),
        (MODE_FILE, "\nIS_DEVELOPMENT_MODE = True\n", "development mode is on"),
        ("src/x.py", "x = = 1", "src/x.py: invalid syntax"),
        ("manifest.json", None, "Missing: manifest.json"),
        ("manifest.json", "{", "manifest.json: Expecting"),
        ("manifest.json", "[]", "not a JSON object"),
        ("manifest.json", '{"name": "x"}', "'package' is missing"),
        ("manifest.json", '{"package": "x", "mod": "1"}', "'mod' has the wrong type"),
    ],
)
def test_a_bad_package(
    builder, validate, small_root, tmp_path, capsys, file, text, message
):
    files = read(builder.build("ankiweb", tmp_path, small_root))
    files[file] = text
    bad = tmp_path / "bad.ankiaddon"
    with zipfile.ZipFile(bad, "w") as package:
        for name, content in files.items():
            if content is not None:
                package.writestr(name, content)

    assert any(message in problem for problem in validate(bad))

    main = importlib.import_module("validate_packages").main
    assert main([str(bad)]) == 1
    assert message in capsys.readouterr().out


def test_a_package_with_its_files_in_a_folder(validate, tmp_path):
    """The usual mistake, which AnkiWeb refuses."""
    package = tmp_path / "x.ankiaddon"
    with zipfile.ZipFile(package, "w") as file:
        file.writestr("sheets2anki/__init__.py", "")

    problems = validate(package)

    assert "Missing: __init__.py" in problems
    assert "Does not belong in a package: sheets2anki/__init__.py" in problems


@pytest.mark.filterwarnings("ignore:Duplicate name")
def test_a_file_that_is_there_twice(builder, validate, small_root, tmp_path):
    path = builder.build("ankiweb", tmp_path, small_root)
    with zipfile.ZipFile(path, "a") as package:
        package.writestr("LICENSE", "other")

    assert validate(path) == ["More than once: LICENSE"]


def test_damaged_files(builder, validate, small_root, tmp_path):
    path = builder.build("ankiweb", tmp_path, small_root)
    data = path.read_bytes()

    path.write_bytes(data[:100])
    assert validate(path)[0].startswith("Cannot be opened")
    with zipfile.ZipFile(path.with_suffix(".zip"), "w") as package:
        package.writestr("LICENSE", "MIT")
    data = path.with_suffix(".zip").read_bytes()
    path.write_bytes(data.replace(b"MIT", b"XXX"))
    assert validate(path) == ["Damaged: LICENSE"]
    assert validate(tmp_path / "missing")[0].startswith("Cannot be opened")


# =============================================================================
# COMMANDS
# =============================================================================


@pytest.fixture
def output(tmp_path):
    return tmp_path / "build"


@pytest.mark.parametrize(
    "script, arguments, packages",
    [
        ("build_packages", ["both"], ["sheets2anki", "sheets2anki-standalone"]),
        ("create_ankiweb_package", [], ["sheets2anki"]),
        ("create_standalone_package", [], ["sheets2anki-standalone"]),
    ],
)
def test_commands(monkeypatch, output, capsys, script, arguments, packages):
    monkeypatch.setattr(sys, "argv", [script, *arguments, "--output", str(output)])

    with pytest.raises(SystemExit) as end:
        runpy.run_path(str(ROOT / "scripts" / f"{script}.py"), run_name="__main__")

    assert end.value.code == 0
    files = list(output.iterdir())
    assert {file.name for file in files} == {f"{name}.ankiaddon" for name in packages}
    assert "Built" in capsys.readouterr().out

    monkeypatch.setattr(sys, "argv", ["validate_packages", *map(str, files)])
    with pytest.raises(SystemExit) as end:
        runpy.run_path(
            str(ROOT / "scripts" / "validate_packages.py"), run_name="__main__"
        )
    assert end.value.code == 0
    assert capsys.readouterr().out.count(": OK") == len(files)


@pytest.mark.parametrize(
    "answer, count, exit_code",
    [("1", 1, 0), (" 2 ", 1, 0), ("3", 2, 0), ("4", 0, 1), ("", 0, 1)],
)
def test_choosing_a_package(builder, monkeypatch, output, answer, count, exit_code):
    monkeypatch.setattr("builtins.input", lambda _: answer)

    assert builder.main(["--output", str(output)]) == exit_code
    assert len(list(output.glob("*"))) == count


def test_a_release_tag_must_match(builder, output, capsys):
    """Regression: failures did not change the exit code, so nothing could rely on it."""
    arguments = ["ankiweb", "--output", str(output), "--tag"]

    assert builder.main([*arguments, "v0.0.1"]) == 1
    assert "does not match version" in capsys.readouterr().err
    assert not output.exists()
    assert builder.main([*arguments, f"v{builder.read_version()}"]) == 0


def test_validating_nothing(capsys):
    assert importlib.import_module("validate_packages").main([]) == 2
    assert "validate_packages.py <file>" in capsys.readouterr().out


# =============================================================================
# ANKI
# =============================================================================


@pytest.mark.parametrize("kind", ["ankiweb", "standalone"])
def test_anki_installs_and_loads_it(builder, mw, js_hook, tmp_path, monkeypatch, kind):
    folder = tmp_path / "addons21"
    folder.mkdir()
    window = SimpleNamespace(
        pm=SimpleNamespace(addonFolder=lambda: str(folder)),
        form=SimpleNamespace(actionAdd_ons=QAction()),
    )
    addons = aqt.addons.AddonManager(window)
    package = builder.build(kind, tmp_path)

    # AnkiWeb sends its own information with the file.
    sent = {"package": "123456", "mod": 5} if kind == "ankiweb" else None
    result = addons.install(str(package), manifest=sent)

    name = "123456" if kind == "ankiweb" else "sheets2anki"
    assert result == aqt.addons.InstallOk("Sheets2Anki", set(), compatible=True)
    assert addons.addon_meta(name).human_version == builder.read_version()
    try:
        importlib.import_module(name)

        (menu,) = (action.menu() for action in mw.form.menuTools.actions())
        names = [action.text() for action in menu.actions()]
        assert "Add New Remote Deck" in names
        assert "Import Test Deck" not in names
        assert mw.addonManager.setConfigAction.call_args.args[0] == name
    finally:
        for loaded in [n for n in sys.modules if n.split(".")[0] == name]:
            del sys.modules[loaded]
