"""The scripts of the developers: file length, and the runner of the tests."""

import importlib
import importlib.util
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

pytestmark = pytest.mark.unit

ROOT = Path(__file__).parent.parent


# =============================================================================
# FILE LENGTH
# =============================================================================


@pytest.fixture
def check_loc(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    return importlib.import_module("check_loc")


@pytest.fixture
def project(tmp_path):
    """A project in which files may have three lines."""
    root = tmp_path / "project"
    files = {
        "pyproject.toml": "[tool.sheets2anki]\nmax-file-lines = 3\n",
        "__init__.py": "",
        "src/ui/dialog.py": "1\n2\n3\n",
        "README.md": "1\n2\n3\n4\n",
        "libs/bs4/builder.py": "1\n2\n3\n4\n",
        ".venv/lib/site.py": "1\n2\n3\n4\n",
        "htmlcov/index.html": "1\n2\n3\n4\n",
        "tools/node_modules/x/index.js": "1\n2\n3\n4\n",
    }
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    return root


def test_files_within_the_limit(check_loc, project, capsys):
    assert check_loc.main(project) == 0
    assert capsys.readouterr().out == "2 files checked, the longest has 3 lines\n"


@pytest.mark.parametrize(
    "name", ["src/ui/dialog.py", "main.py", "tools/new/x.js", "src/build/steps.py"]
)
def test_a_file_that_is_too_long(check_loc, project, capsys, name):
    path = project / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("1\n2\n3\n4")  # The last line counts without a line break, too.

    assert check_loc.main(project) == 1
    assert capsys.readouterr().out == f"{Path(name)}: 4 lines, 3 are allowed\n"


def test_this_repository(check_loc, capsys):
    assert check_loc.main() == 0
    assert "files checked" in capsys.readouterr().out


# =============================================================================
# RUNNER OF THE TESTS
# =============================================================================


@pytest.fixture
def run_tests(monkeypatch):
    """Runs the runner with some arguments, and returns those that pytest receives."""
    spec = importlib.util.spec_from_file_location(
        "run_tests", ROOT / "tests" / "run_tests.py"
    )
    runner = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(runner)
    commands = []

    def run(command, cwd, check):
        assert cwd == ROOT
        commands.append(command)
        return SimpleNamespace(returncode=5)

    monkeypatch.setattr(runner.subprocess, "run", run)

    def call(*arguments: str) -> list[str]:
        # The CI relies on the exit code.
        assert runner.main(list(arguments)) == 5
        assert commands[-1][:3] == [sys.executable, "-m", "pytest"]
        return commands[-1][3:]

    call.main = runner.main
    return call


@pytest.mark.parametrize(
    "arguments, expected",
    [
        ([], []),
        (["--unit"], ["-m", "unit"]),
        (["--integration"], ["-m", "integration"]),
        (["--fast"], ["-m", "not slow"]),
        # Regression: only the last of two choices had an effect.
        (["--fast", "--unit"], ["-m", "(unit) and not slow"]),
        (["--unit", "--integration"], ["-m", "unit or integration"]),
        (["--verbose"], ["--capture=no"]),
        (["-f", "sync", "-k", "empty"], ["-k", "empty", "tests/test_sync.py"]),
    ],
)
def test_choosing_tests(run_tests, arguments, expected):
    assert run_tests(*arguments) == expected


def test_the_web_engine_is_slow(card_page, request):
    """``--fast`` leaves this test out."""
    assert request.node.get_closest_marker("slow")


@pytest.mark.parametrize("name", ["sync", "sync.py", "test_sync", "test_sync.py"])
def test_names_of_test_files(run_tests, name):
    """Regression: the runner looked for "test_test_sync.py"."""
    assert run_tests("--file", name) == ["tests/test_sync.py"]


def test_coverage_of_all_tests_must_be_sufficient(run_tests):
    command = run_tests("--coverage")

    assert "--cov" in command
    # This would replace the minimum in pyproject.toml.
    assert not [part for part in command if "fail-under" in part]


@pytest.mark.parametrize("choice", [["--unit"], ["--file", "sync"], ["-k", "x"]])
def test_coverage_of_a_few_tests_is_only_shown(run_tests, choice):
    command = run_tests("--coverage", *choice)

    assert "--cov" in command
    assert "--cov-fail-under=0" in command


def test_listing_the_tests(run_tests, capsys):
    assert run_tests.main(["--info"]) == 0

    lines = capsys.readouterr().out.splitlines()
    assert {line.split()[0] for line in lines} == {
        path.name for path in ROOT.glob("tests/test_*.py")
    }
    # All of them have a description.
    assert all(len(line.split()) > 1 for line in lines)
