"""Input fields that keep their value while the user scrolls a window.

Qt changes the value of a field when the mouse wheel turns above it. Whoever only wants to
see the rest of a window does not notice that, and saves another setting.
"""

from ..compat import QComboBox
from ..compat import QSpinBox
from ..compat import QWheelEvent
from ..compat import not_none


class ScrollSafeComboBox(QComboBox):
    """A list to choose from. The mouse wheel scrolls the window around it."""

    def wheelEvent(self, event: QWheelEvent | None) -> None:
        not_none(event).ignore()


class ScrollSafeSpinBox(QSpinBox):
    """A field for a number. The mouse wheel scrolls the window around it."""

    def wheelEvent(self, event: QWheelEvent | None) -> None:
        not_none(event).ignore()
