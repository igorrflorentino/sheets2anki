"""Keeps windows on the screen, so that their buttons can always be reached.

On a laptop with an enlarged display, a window often has less than 650 pixels for its
height.
"""

from .compat import Frame_NoFrame
from .compat import LayoutRequest
from .compat import NoFocus
from .compat import QEvent
from .compat import QLayout
from .compat import QScrollArea
from .compat import QSize
from .compat import QVBoxLayout
from .compat import QWidget
from .compat import not_none
from .theme import MARGIN
from .theme import SPACE_ELEMENT
from .theme import get_colors
from .theme import scrollbar_qss

# In pixels
_TITLE_BAR = 40  # Its real height is only known once a window is on the screen.
_SMALLEST_AREA = 120
_GAP = 24  # between the contents and the buttons


class _Contents(QWidget):
    def heightForWidth(self, width: int) -> int:
        """Tells when the area has to scroll. Lists and long texts get smaller first."""
        return not_none(self.layout()).minimumHeightForWidth(width)


class ShrinkableArea(QScrollArea):
    """
    Everything in a window except its buttons.

    The window becomes as large as it would without this area. But where it has to be
    smaller, the contents get a scroll bar, and the buttons stay visible.
    """

    def __init__(self, layout: QLayout) -> None:
        super().__init__()
        self._contents = _Contents()
        self._contents.setObjectName("shrinkableContents")
        self._contents.setLayout(layout)
        self.setObjectName("shrinkableArea")
        self.setStyleSheet(
            "QScrollArea#shrinkableArea { border: none; background: transparent; }"
            "QWidget#shrinkableContents { background: transparent; }"
            + scrollbar_qss(get_colors())
        )
        self.setFrameShape(Frame_NoFrame)
        self.setFocusPolicy(NoFocus)  # The first of the contents gets it instead.
        self.setWidgetResizable(True)
        self.setWidget(self._contents)

    def sizeHint(self) -> QSize:
        return self._contents.sizeHint()

    def minimumSizeHint(self) -> QSize:
        scroll_bar = not_none(self.verticalScrollBar()).sizeHint().width()
        smallest = self._contents.minimumSizeHint()
        return QSize(
            smallest.width() + scroll_bar, min(smallest.height(), _SMALLEST_AREA)
        )

    def hasHeightForWidth(self) -> bool:
        return self._contents.hasHeightForWidth()

    def heightForWidth(self, width: int) -> int:
        return not_none(self._contents.layout()).heightForWidth(width)

    def event(self, event: QEvent | None) -> bool:
        if not_none(event).type() == LayoutRequest:
            self.updateGeometry()  # The contents may need another size now.
        return super().event(event)


def breakable(text: str) -> str:
    """
    Lets a label break its lines after a backslash, as it does after a slash. The path of
    a file on Windows is often longer than a line.
    """
    return text.replace("\\", "\\\u200b")  # followed by a space without any width


def fill_dialog(dialog: QWidget, contents: QLayout, buttons: QLayout) -> None:
    """Puts the contents into a dialog, and below them what must always be visible."""
    contents.setContentsMargins(MARGIN, MARGIN, MARGIN, 0)
    buttons.setContentsMargins(MARGIN, _GAP, MARGIN, MARGIN)
    buttons.setSpacing(SPACE_ELEMENT)
    layout = QVBoxLayout(dialog)
    layout.setSpacing(0)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.addWidget(ShrinkableArea(contents), 1)
    layout.addLayout(buttons)


def _screen_area(window: QWidget) -> tuple[int, int, int, int]:
    """Returns left, top, right and bottom of the space for windows on a screen."""
    opener = window if window.isVisible() else window.parentWidget() or window
    area = not_none(opener.screen()).availableGeometry()
    return area.x(), area.y(), area.x() + area.width(), area.y() + area.height()


def resize_within_screen(window: QWidget, width: int, height: int) -> None:
    """Resizes a window. If the screen has less space, it takes all there is."""
    left, top, right, bottom = _screen_area(window)
    window.resize(min(width, right - left), min(height, bottom - top - _TITLE_BAR))


def resize_to_contents(window: QWidget, min_width: int) -> None:
    """Makes a window as large as its texts need. Qt itself would cut off long ones."""
    width = max(min(window.sizeHint().width(), window.maximumWidth()), min_width)
    resize_within_screen(window, width, window.heightForWidth(width))


def move_into_screen(window: QWidget) -> None:
    """Moves a window that has grown beyond the edges of the screen."""
    left, top, right, bottom = _screen_area(window)
    frame = window.frameGeometry()
    x = max(left, min(frame.x(), right - frame.width()))
    y = max(top, min(frame.y(), bottom - frame.height()))
    if (x, y) != (frame.x(), frame.y()):
        window.move(x, y)
