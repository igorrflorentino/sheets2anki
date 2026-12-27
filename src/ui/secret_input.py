"""Input fields for keys."""

from ..compat import EchoModeNormal
from ..compat import EchoModePassword
from ..compat import QHBoxLayout
from ..compat import QLineEdit
from ..compat import QPushButton


def make_secret_row(line_edit: QLineEdit) -> QHBoxLayout:
    """Hides the text of a field. Returns a row of the field and a button to show it."""

    def show(visible: bool) -> None:
        line_edit.setEchoMode(EchoModeNormal if visible else EchoModePassword)
        button.setText("Hide" if visible else "Show")

    button = QPushButton()
    button.setCheckable(True)
    button.setAutoDefault(False)
    button.toggled.connect(show)
    show(False)
    row = QHBoxLayout()
    row.addWidget(line_edit, 1)
    row.addWidget(button)
    return row
