"""Keeps Anki's window alive during slow work.

Network calls go to a worker thread. Only pure functions may run there: Anki's collection
is not thread-safe and must stay on the main thread. Slow work on the collection blocks
the window, so what explains the delay must be painted before.
"""

import contextlib
import threading
from collections.abc import Callable
from typing import Any

from .compat import QApplication
from .compat import QEventLoop
from .compat import QTimer
from .compat import mw

_POLL_MS = 20
# How long the window system may take to show a new window
PAINT_MS = 150


class OperationCancelled(Exception):
    """The user cancelled the operation, or Anki is closing."""


def run_off_thread(
    func: Callable[..., Any],
    *args: Any,
    is_cancelled: Callable[[], bool] = lambda: False,
    **kwargs: Any,
) -> Any:
    """
    Calls ``func`` on a worker thread and returns its result once it is done.

    The caller waits, but Qt keeps processing events, so the window repaints and a
    Cancel button still answers. The worker is a daemon: it never delays Anki's exit.

    Args:
        is_cancelled: Checked while waiting. Once it returns True the result of
            ``func`` is abandoned.

    Raises:
        OperationCancelled: ``is_cancelled`` returned True, or Anki is closing.
        Exception: Whatever ``func`` raises.
    """
    if QApplication.instance() is None:
        return func(*args, **kwargs)

    outcome: dict[str, Any] = {}

    def work() -> None:
        try:
            outcome["result"] = func(*args, **kwargs)
        except BaseException as e:  # re-raised below, on the caller's thread
            outcome["error"] = e

    worker = threading.Thread(target=work, name="sheets2anki-net", daemon=True)
    worker.start()

    loop = QEventLoop()

    def poll() -> None:
        if is_cancelled() or not worker.is_alive():
            loop.quit()

    timer = QTimer()
    timer.timeout.connect(poll)
    timer.start(_POLL_MS)
    if worker.is_alive():
        loop.exec()
    timer.stop()

    # The loop also ends when the application quits, with the request still running. And
    # the caller may have cancelled in the moment in which the worker finished.
    if worker.is_alive() or is_cancelled():
        raise OperationCancelled("The operation was cancelled.")
    if "error" in outcome:
        raise outcome["error"]
    return outcome["result"]


def run_in_background(
    func: Callable[..., Any],
    *args: Any,
    on_done: Callable[[Any, Exception | None], None],
) -> None:
    """
    Calls ``func`` on a worker thread and returns at once.

    Args:
        on_done: Called on the main thread with the result and the error of ``func``.
            One of them is None.
    """

    def work() -> None:
        result = error = None
        try:
            result = func(*args)
        except Exception as e:
            error = e
        # The window no longer exists if Anki was closed in the meantime.
        with contextlib.suppress(RuntimeError):
            mw.taskman.run_on_main(lambda: on_done(result, error))

    threading.Thread(target=work, name="sheets2anki-net", daemon=True).start()


def wait_until_painted() -> None:
    """Gives a window that was just opened the time to appear."""
    loop = QEventLoop()
    QTimer.singleShot(PAINT_MS, loop.quit)
    loop.exec()
