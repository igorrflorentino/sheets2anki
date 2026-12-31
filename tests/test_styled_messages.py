"""Message boxes."""

import pytest
from aqt.qt import QApplication
from aqt.qt import QLabel
from aqt.qt import QPushButton
from aqt.qt import Qt
from aqt.qt import QTextEdit
from PyQt6.QtTest import QTest

from src.compat import DialogAccepted
from src.compat import DialogRejected
from src.styled_messages import StyledMessageBox

pytestmark = pytest.mark.unit


def button(dialog, text):
    return next(b for b in dialog.findChildren(QPushButton) if b.text() == text)


@pytest.mark.parametrize("kind", ["information", "success", "warning", "critical"])
def test_messages(dialogs, kind):
    getattr(StyledMessageBox, kind)(None, "Title", "Text", "Details")

    [text] = dialogs.texts
    assert "Title" in text and "Text" in text
    [dialog] = dialogs.shown
    assert len(dialog.findChildren(QPushButton)) == 1
    dialog.show()
    button(dialog, "OK").click()
    assert not dialog.isVisible()
    assert dialog.result() == DialogAccepted


def test_text_is_never_read_as_html():
    dialog = StyledMessageBox(
        None, "<b>T</b>", "<img src=x> & {{c1::a}}", "info", "<i>line</i>\nline 2"
    )

    labels = {label.text(): label for label in dialog.findChildren(QLabel)}
    assert labels["<img src=x> & {{c1::a}}"].textFormat() == Qt.TextFormat.PlainText
    assert dialog.findChild(QTextEdit).toPlainText() == "<i>line</i>\nline 2"


@pytest.mark.parametrize("lines, scrolls", [(1, False), (10, False), (200, True)])
def test_details_fit_on_the_screen(lines, scrolls):
    # Regression: the box grew with the text, so its button could be below the screen.
    text = "\n".join(["File x, line 1"] * lines)
    dialog = StyledMessageBox(None, "T", "Text", "error", text)
    details = dialog.findChild(QTextEdit)

    dialog.show()

    assert dialog.height() < 600
    assert (details.verticalScrollBar().maximum() > 0) is scrolls
    # For a bug report
    details.selectAll()
    assert details.textCursor().selectedText().count("File") == lines
    assert dialog.focusWidget() is button(dialog, "OK")


@pytest.mark.parametrize("answer", [True, False])
def test_question(dialogs, answer):
    dialogs.answer(answer)

    assert StyledMessageBox.question(None, "T", "Sure?") is answer


@pytest.mark.parametrize("destructive, default", [(False, "Go"), (True, "Stay")])
def test_enter_never_destroys_anything(dialogs, destructive, default):
    StyledMessageBox.question(
        None, "T", "Sure?", yes_text="Go", no_text="Stay", destructive=destructive
    )

    [dialog] = dialogs.shown
    assert button(dialog, default).isDefault()
    dialog.show()
    assert dialog.focusWidget() is button(dialog, default)
    button(dialog, "Stay").click()
    assert dialog.result() == DialogRejected
    dialog.show()
    button(dialog, "Go").click()
    assert dialog.result() == DialogAccepted


@pytest.mark.parametrize("destructive", [False, True])
def test_enter_in_the_details_presses_the_default_button(destructive):
    # Regression: it pressed the other one, "Delete", after a click into the details.
    dialog = StyledMessageBox(
        None, "T", "Sure?", "question", "Details", "Go", "Stay", destructive
    )
    dialog.show()
    QApplication.setActiveWindow(dialog)
    QApplication.processEvents()
    details = dialog.findChild(QTextEdit)

    details.setFocus(Qt.FocusReason.MouseFocusReason)
    QTest.keyClick(details, Qt.Key.Key_Return)

    assert not dialog.isVisible()
    assert dialog.result() == (DialogRejected if destructive else DialogAccepted)
