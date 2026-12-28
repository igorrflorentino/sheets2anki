"""Slow calls run on a worker while the window stays responsive."""

import threading
import time

import pytest
from aqt.qt import QTimer

from src import background
from src.background import OperationCancelled
from src.background import run_off_thread

pytestmark = pytest.mark.unit


def test_the_result_comes_from_another_thread():
    def work(a, b=0):
        return a + b, threading.current_thread()

    result, thread = run_off_thread(work, 1, b=2)

    assert result == 3
    assert thread is not threading.current_thread()
    assert thread.daemon


def test_errors_reach_the_caller():
    def fail():
        raise ValueError("boom")

    with pytest.raises(ValueError, match="boom"):
        run_off_thread(fail)


def test_events_are_processed_while_waiting():
    release = threading.Event()
    QTimer.singleShot(0, release.set)

    # Without a running event loop the timer never fires, and this returns False.
    assert run_off_thread(release.wait, 5) is True


def test_the_user_can_cancel():
    release = threading.Event()
    started = time.monotonic()

    with pytest.raises(OperationCancelled):
        run_off_thread(release.wait, 5, is_cancelled=lambda: True)

    assert time.monotonic() - started < 2
    release.set()


def test_cancelled_in_the_moment_in_which_the_call_ends():
    # Regression: the result was used, although the user had cancelled.
    cancelled = threading.Event()

    def cancel_during_the_last_check():
        cancelled.set()
        time.sleep(0.1)

    QTimer.singleShot(0, cancel_during_the_last_check)
    with pytest.raises(OperationCancelled):
        run_off_thread(cancelled.wait, 5, is_cancelled=cancelled.is_set)


def test_a_finished_call_is_not_cancelled():
    calls = []

    def is_cancelled():
        calls.append(1)
        return False

    assert run_off_thread(lambda: "done", is_cancelled=is_cancelled) == "done"


def test_without_an_application_it_just_calls(monkeypatch):
    class NoApplication:
        @staticmethod
        def instance():
            return None

    monkeypatch.setattr(background, "QApplication", NoApplication)

    assert run_off_thread(threading.current_thread) is threading.current_thread()
