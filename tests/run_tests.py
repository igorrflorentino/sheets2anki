#!/usr/bin/env python3
"""
Runs the tests of Sheets2Anki.

  python tests/run_tests.py                  all tests
  python tests/run_tests.py --unit           only the unit tests
  python tests/run_tests.py --integration    only the integration tests
  python tests/run_tests.py --fast           without the tests in the web engine
  python tests/run_tests.py --file sync      only tests/test_sync.py
  python tests/run_tests.py --function name  only tests with this in their name
  python tests/run_tests.py --coverage       with a coverage report
  python tests/run_tests.py --info           lists the test files

With --coverage, all tests together have to cover as much as pyproject.toml demands.
"""

import argparse
import ast
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TESTS = ROOT / "tests"


def _parse(arguments: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--unit", action="store_true")
    parser.add_argument("--integration", action="store_true")
    parser.add_argument("--fast", action="store_true")
    parser.add_argument("--file", "-f", metavar="NAME")
    parser.add_argument("--function", "-k", metavar="NAME")
    parser.add_argument("--coverage", action="store_true")
    parser.add_argument("--verbose", "-v", action="store_true")
    parser.add_argument("--info", action="store_true")
    return parser.parse_args(arguments)


def _test_file(name: str) -> str:
    """Finds a test file by its name, or by the name of what it tests."""
    return f"tests/test_{Path(name).stem.removeprefix('test_')}.py"


def _selection(options: argparse.Namespace) -> list[str]:
    """Returns the arguments for pytest that choose the tests. There are none for all."""
    markers = [name for name in ("unit", "integration") if getattr(options, name)]
    expression = " or ".join(markers)
    if options.fast:
        expression = f"({expression}) and not slow" if markers else "not slow"
    selection = ["-m", expression] if expression else []
    if options.function:
        selection += ["-k", options.function]
    if options.file:
        selection.append(_test_file(options.file))
    return selection


def pytest_command(options: argparse.Namespace) -> list[str]:
    """Returns the command that runs the tests the options ask for."""
    selection = _selection(options)
    command = [sys.executable, "-m", "pytest", *selection]
    if options.verbose:
        command.append("--capture=no")
    if options.coverage:
        command += ["--cov", "--cov-report=term-missing:skip-covered"]
        command.append("--cov-report=html")
        if selection:
            # A few tests cannot cover everything.
            command.append("--cov-fail-under=0")
    return command


def list_test_files() -> None:
    """Prints the test files with the first line of their descriptions."""
    for path in sorted(TESTS.glob("test_*.py")):
        description = ast.get_docstring(ast.parse(path.read_text(encoding="utf-8")))
        print(f"{path.name:35} {(description or '').partition('\n')[0]}")


def main(arguments: list[str] | None = None) -> int:
    """Runs the tests and returns the exit code of pytest."""
    options = _parse(arguments)
    if options.info:
        list_test_files()
        return 0
    command = pytest_command(options)
    print(" ".join(command), flush=True)
    return subprocess.run(command, cwd=ROOT, check=False).returncode


if __name__ == "__main__":
    sys.exit(main())
