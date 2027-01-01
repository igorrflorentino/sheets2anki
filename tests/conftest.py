"""
Shared fixtures: the tests run against the real Anki libraries.

``aqt`` and ``anki`` are the installed packages, Qt runs with its offscreen platform, and
every test that asks for ``col`` gets a real, empty collection. Only four things are
replaced, because they would leave the test process:

- the main window (``MainWindow`` below), which holds the collection;
- the network: ``web`` serves the spreadsheets a test defines and refuses the rest;
- modal dialogs: ``dialogs`` answers them, as nobody is there to click;
- the add-on folder, so ``meta.json`` and the logs go to a temporary directory.

The JavaScript of the cards runs too: ``card_page`` shows them with the scripts of Anki's
reviewer, in the web engine Anki uses.
"""

import functools
import http.server
import io
import json
import os
import shutil
import sys
import threading
import types
import urllib.error
import urllib.parse
import urllib.request
import weakref
from email.message import Message
from pathlib import Path
from unittest.mock import MagicMock
from unittest.mock import create_autospec

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
# The web engine cannot start its sandbox in most containers, and finds no graphics card.
os.environ.setdefault("QTWEBENGINE_DISABLE_SANDBOX", "1")
os.environ.setdefault("QTWEBENGINE_CHROMIUM_FLAGS", "--disable-gpu")
if sys.platform == "win32":
    # Without a screen, Qt does not find the fonts of Windows. Each letter would be a box.
    fonts = os.path.join(os.environ["SYSTEMROOT"], "Fonts")
    os.environ.setdefault("QT_QPA_FONTDIR", fonts)

import anki.lang

# Parts of ``aqt`` translate texts while they are imported.
anki.lang.set_lang("en_US")

import _aqt
import aqt
import aqt.addons
import aqt.main
import aqt.profiles
import aqt.progress
import aqt.taskman
import pytest
from anki.collection import Collection
from anki.httpclient import HttpClient
from aqt import gui_hooks
from aqt.qt import QAbstractButton
from aqt.qt import QAction
from aqt.qt import QApplication
from aqt.qt import QDeadlineTimer
from aqt.qt import QDialog
from aqt.qt import QEventLoop
from aqt.qt import QFileDialog
from aqt.qt import QInputDialog
from aqt.qt import QLabel
from aqt.qt import QMainWindow
from aqt.qt import QMenu
from aqt.qt import QMessageBox
from aqt.qt import QTextEdit
from aqt.qt import QUrl
from aqt.qt import QWebEnginePage
from aqt.qt import QWebEngineProfile
from aqt.qt import QWebEngineUrlRequestInterceptor
from aqt.qt import sip

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# Kept in a module variable: Qt crashes if the application object is garbage collected.
_APP = QApplication.instance() or QApplication(["anki"])


def _part(anki_class: type, *methods: str) -> types.SimpleNamespace:
    """
    A part of the main window with some methods of the real class, which do nothing.

    A method Anki does not have, or a call it would not accept, fails here too.
    """

    def method(name: str):
        # Bound to anything, so that the signature is the one callers see.
        return create_autospec(types.MethodType(getattr(anki_class, name), object()))

    return types.SimpleNamespace(**{name: method(name) for name in methods})


class MainWindow(QMainWindow):
    """Anki's main window, reduced to what the add-on uses."""

    def __init__(self) -> None:
        super().__init__()
        self.app = _APP
        self.taskman = aqt.taskman.TaskManager(self)
        self.progress = aqt.progress.ProgressManager(self)
        self.start(None)

    def weakref(self):
        return weakref.proxy(self)

    def start(self, col) -> None:
        """Puts the window in the state it has after a profile was opened."""
        self.col = col
        self.state = "deckBrowser"
        self.pm = _part(aqt.profiles.ProfileManager, "sync_auth")
        self.addonManager = _part(aqt.addons.AddonManager, "setConfigAction")
        self.reviewer = types.SimpleNamespace(web=MagicMock())
        self.form = types.SimpleNamespace(menuTools=QMenu(self))
        window = _part(aqt.main.AnkiQt, "reset", "on_sync_button_clicked")
        self.reset = window.reset
        self.on_sync_button_clicked = window.on_sync_button_clicked


# The add-on binds ``aqt.mw`` when it is imported, as it does in Anki.
aqt.mw = MainWindow()

# The repository root is the add-on itself (its ``__init__.py`` needs a parent package),
# so ``src`` is made importable on its own.
if "src" not in sys.modules:
    _package = types.ModuleType("src")
    _package.__path__ = [os.path.join(REPO_ROOT, "src")]
    sys.modules["src"] = _package


class _AddOnFolder:
    """
    Keeps pytest from importing the ``__init__.py`` in the repository root.

    pytest takes a folder with such a file for a package of tests. This one is the entry
    point for Anki, and can only be imported as part of another package.
    """

    @staticmethod
    @pytest.hookimpl(tryfirst=True)
    def pytest_collect_directory(path: Path, parent: pytest.Collector):
        if path == Path(REPO_ROOT):
            return pytest.Dir.from_parent(parent, path=path)
        return None


def pytest_configure(config: pytest.Config) -> None:
    # As a hook of this file, it would only be asked about the folders below ``tests``.
    config.pluginmanager.register(_AddOnFolder())


@pytest.hookimpl(tryfirst=True)
def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    """Marks the tests that start the web engine as slow."""
    for item in items:
        if "card_page" in getattr(item, "fixturenames", ()):
            item.add_marker(pytest.mark.slow)


# =============================================================================
# ENVIRONMENT (always active)
# =============================================================================


class DialogRobot:
    """Answers modal dialogs and remembers what they said."""

    def __init__(self) -> None:
        self.shown: list[QDialog] = []
        self.texts: list[str] = []
        self._answers: list = []

    def answer(self, *replies) -> None:
        """
        Queues replies, one per dialog.

        A reply is True (accept), False (reject), a result code, or a function that
        receives the dialog, operates it, and returns one of the former.
        """
        self._answers.extend(replies)

    def _exec(self, dialog: QDialog) -> int:
        self.shown.append(dialog)
        labels = [label.text() for label in dialog.findChildren(QLabel)]
        longer = [edit.toPlainText() for edit in dialog.findChildren(QTextEdit)]
        self.texts.append("\n".join([dialog.windowTitle(), *labels, *longer]))
        reply = self._answers.pop(0) if self._answers else False
        if callable(reply):
            reply = reply(dialog)
        return int(reply or 0)

    @property
    def text(self) -> str:
        """Everything all dialogs said so far."""
        return "\n".join(self.texts)

    @property
    def pending(self) -> int:
        """Number of queued replies no dialog asked for."""
        return len(self._answers)


@pytest.fixture(autouse=True)
def dialogs(monkeypatch):
    """Answers modal dialogs, which would otherwise wait forever."""
    robot = DialogRobot()
    for dialog_class in (QDialog, QMessageBox):
        monkeypatch.setattr(dialog_class, "exec", lambda dialog: robot._exec(dialog))
    # Qt opens these itself. The user cancels them, unless the test replaces them again.
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *_, **__: "")
    for name in ("getOpenFileName", "getSaveFileName"):
        monkeypatch.setattr(QFileDialog, name, lambda *_, **__: ("", ""))
    for name in ("getText", "getItem"):
        monkeypatch.setattr(QInputDialog, name, lambda *_, **__: ("", False))
    yield robot
    assert robot.pending == 0, "The test queued a reply that no dialog asked for."


class FakeWeb:
    """Google Sheets, as far as the add-on can tell."""

    def __init__(self) -> None:
        self.requests: list[urllib.request.Request] = []
        self._sheets: dict[tuple[str, str | None], str | None] = {}
        self._titles: dict[str, str] = {}
        self._custom: list = []

    def sheet(
        self, sheet_id: str, rows, title: str | None = None, gid: str | None = None
    ) -> str:
        """
        Publishes a spreadsheet and returns its link.

        Args:
            rows: TSV text, or a list of rows whose first one is the header.
            gid: The tab with these rows. Without it, they are in all others.
        """
        if not isinstance(rows, str):
            rows = "\r\n".join("\t".join(row) for row in rows)
        self._sheets[sheet_id, gid] = rows
        if title is not None:
            self._titles[sheet_id] = title
        return self.url(sheet_id)

    def delete_tab(self, sheet_id: str, gid: str) -> None:
        """From then on, a link that names it leads nowhere."""
        self._sheets[sheet_id, gid] = None

    @staticmethod
    def url(sheet_id: str) -> str:
        """Returns the link of a spreadsheet, as copied from the browser."""
        return f"https://docs.google.com/spreadsheets/d/{sheet_id}/edit?usp=sharing"

    def respond(self, reply) -> None:
        """Queues a reply for the next request: a response or an exception."""
        self._custom.append(reply)

    @staticmethod
    def response(body, content_type="text/plain", url="https://docs.google.com/x"):
        """Builds what ``urlopen`` returns."""
        headers = Message()
        headers["Content-Type"] = content_type
        data = body if isinstance(body, bytes) else body.encode()
        return urllib.request.addinfourl(io.BytesIO(data), headers, url, 200)

    def urlopen(self, request, timeout=None, **_):
        """Replaces ``urllib.request.urlopen``."""
        if isinstance(request, str):
            request = urllib.request.Request(request)
        assert timeout, "A request without a timeout can hang forever."
        self.requests.append(request)
        if self._custom:
            reply = self._custom.pop(0)
            if isinstance(reply, Exception):
                raise reply
            return reply

        url = request.full_url
        parts = urllib.parse.urlsplit(url)
        sheet_id, page = parts.path.split("/")[-2:]
        if page == "edit" and sheet_id in self._titles:
            title = f"<title>{self._titles[sheet_id]} - Google Sheets</title>"
            return self.response(title, "text/html", url)
        if page == "export":
            [gid] = urllib.parse.parse_qs(parts.query).get("gid", [None])
            first_tab = self._sheets.get((sheet_id, None))
            tsv = self._sheets.get((sheet_id, gid), first_tab)
            if tsv is not None:
                return self.response(tsv, "text/tab-separated-values", url)
            if (sheet_id, gid) in self._sheets:
                raise urllib.error.HTTPError(url, 400, "Bad Request", Message(), None)
        raise urllib.error.HTTPError(url, 404, "Not Found", Message(), None)


@pytest.fixture(autouse=True)
def web(monkeypatch):
    """Replaces the network."""

    def refuse(_client, url, **_):
        raise OSError(f"The tests must not use the network: {url}")

    fake = FakeWeb()
    monkeypatch.setattr(urllib.request, "urlopen", fake.urlopen)
    # Anki's own one, with which the add-on asks for AnkiWeb
    monkeypatch.setattr(HttpClient, "get", refuse)
    yield fake
    # A cancelled download goes on. It must neither reach the real network nor the next test.
    for thread in threading.enumerate():
        if thread.name == "sheets2anki-net":
            thread.join(10)


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch):
    """Nobody looks at the windows, so nothing has to wait until they are painted."""
    from src import background

    monkeypatch.setattr(background, "PAINT_MS", 0)


def wait_until(condition, seconds: float = 5):
    """Lets Qt work until ``condition()`` is true, and returns its value."""
    deadline = QDeadlineTimer(int(seconds * 1000))
    while not (value := condition()):
        assert not deadline.hasExpired(), "This did not happen in time."
        _APP.processEvents(QEventLoop.ProcessEventsFlag.WaitForMoreEvents, 10)
    return value


@pytest.fixture(name="wait_until")
def wait_until_fixture():
    """Lets Qt work until a condition is true: ``wait_until(lambda: ...)``."""
    return wait_until


@pytest.fixture
def click():
    """Clicks a button of a dialog: ``click(dialog, "Save")``."""

    def click_button(dialog: QDialog, text: str) -> None:
        buttons = [
            button
            for button in dialog.findChildren(QAbstractButton)
            if text in button.text() and button.window() is dialog  # no message box
        ]
        assert len(buttons) == 1, [b.text() for b in buttons]
        assert buttons[0].isEnabled()
        buttons[0].click()

    return click_button


@pytest.fixture
def read_only(monkeypatch):
    """Makes it impossible to write ``meta.json``, as on a full disk."""
    from src import meta_store

    def fail(*_, **__):
        raise meta_store.MetaStoreError("No space left on device")

    monkeypatch.setattr(meta_store, "save", fail)


@pytest.fixture
def damage_settings(addon_dir):
    """Damages ``meta.json`` beyond repair: ``damage_settings()``."""

    def damage() -> None:
        shutil.rmtree(addon_dir / "user_files", ignore_errors=True)
        (addon_dir / "meta.json").write_text("{damaged")

    return damage


@pytest.fixture(autouse=True)
def addon_dir(tmp_path, monkeypatch):
    """Points the add-on at an empty folder of its own."""
    from src import debug
    from src import paths

    folder = tmp_path / "addon"
    folder.mkdir()
    monkeypatch.setattr(paths, "addon_dir", lambda: str(folder))
    # No test may write to the real Documents folder either.
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))
    debug.clear_debug_messages()
    return folder


@pytest.fixture(autouse=True)
def mw():
    """The main window, without an open collection."""
    aqt.mw.start(None)
    yield aqt.mw
    aqt.mw.start(None)


@pytest.fixture
def js_hook():
    """The hook for messages from the cards. Forgets what a test connected to Anki."""
    hooks = gui_hooks.webview_did_receive_js_message, gui_hooks.profile_did_open
    before = [list(hook._hooks) for hook in hooks]
    yield hooks[0]
    for hook, functions in zip(hooks, before, strict=True):
        hook._hooks[:] = functions


@pytest.fixture
def addon_manager(mw, tmp_path, monkeypatch):
    """Anki's own list of add-ons, with an empty folder."""
    folder = tmp_path / "addons21"
    folder.mkdir()
    monkeypatch.setattr(sys, "path", [*sys.path])  # Anki adds the folder to it.
    monkeypatch.setattr(aqt.addons, "send_to_trash", shutil.rmtree)
    window = types.SimpleNamespace(
        pm=types.SimpleNamespace(addonFolder=lambda: str(folder)),
        form=types.SimpleNamespace(actionAdd_ons=QAction()),
    )
    mw.addonManager = aqt.addons.AddonManager(window)
    return mw.addonManager


@pytest.fixture
def col(mw, tmp_path):
    """A real, empty collection, open in the main window."""
    collection = Collection(str(tmp_path / "collection.anki2"))
    mw.col = collection
    yield collection
    collection.close()


# =============================================================================
# CONNECTED DECKS
# =============================================================================

HEADERS = ("ID", "QUESTION", "ANSWER", "SYNC", "STUDENTS")
FULL = (*HEADERS, "REVERSE", "TOPIC")


def _read(rows, headers, url: str):
    """Builds a RemoteDeck. SYNC is "true" and other cells are empty if left out."""
    from src.data_processor import build_remote_deck_from_tsv
    from src.data_processor import parse_tsv_data

    full = []
    for row in rows:
        defaults = ["true" if h == "SYNC" else "" for h in headers]
        full.append([*row, *defaults[len(row) :]])
    tsv = "\r\n".join("\t".join(row) for row in [headers, *full])
    return build_remote_deck_from_tsv(parse_tsv_data(tsv), url)


@pytest.fixture
def remote_deck():
    """The content of a spreadsheet: ``remote_deck(["1", "q", "a"])``."""
    return lambda *rows, headers=HEADERS: _read(rows, headers, "")


def without_marks(col) -> None:
    """Makes the note types look as if version 3.0.3 had made them."""
    from src.note_type_marks import remove_later_marks

    remove_later_marks(col, [entry.id for entry in col.models.all_names_and_ids()], {})


class ConnectedDeck:
    """A connected spreadsheet, for tests of what a sync does to the notes."""

    def __init__(
        self, col, web, sheet_id, name, gid=None, content=None, **options
    ) -> None:
        from src import decks

        self._col = col
        self._web = web
        self.key = sheet_id
        self.url = web.url(sheet_id) + (f"#gid={gid}" if gid else "")
        decks.connect_deck(col, self.url, name, content, **options)

    @property
    def info(self) -> dict:
        """What ``meta.json`` says about the deck."""
        from src.config_manager import get_remote_decks

        return get_remote_decks()[self.key]

    @property
    def deck_id(self) -> int:
        """Id of the local deck."""
        return self.info["local_deck_id"]

    def sync(self, *rows, headers=HEADERS, **options):
        """
        Synchronizes the notes with these rows and returns the statistics.

        Rows shorter than the header are filled up (see ``_read``).
        """
        from src.data_processor import create_or_update_notes
        from src.decks import choose_tab

        remote = _read(rows, headers, self.url)
        choose_tab(self._col, self.key)
        return create_or_update_notes(self._col, remote, self.url, **options)

    def forget(self) -> None:
        """Disconnects it like version 3.0.3, which remembered nothing."""
        from src.config_manager import disconnect_deck
        from src.config_manager import forget_deck

        forget_deck(disconnect_deck(self.url))
        without_marks(self._col)

    def as_in_303(self, **info) -> None:
        """
        Makes it look as if only version 3.0.3 had synchronized it.

        Args:
            info: What else that version stored of the deck, or lost.
        """
        from src.config_manager import get_meta
        from src.config_manager import save_meta

        meta = get_meta()
        deck_info = meta["decks"][self.key]
        for name in (
            "sheet_gid",
            "followed_gid",
            "other_deck_ids",
            "unclear_notes",
            "note_types_checked",
            "deletion_declined",
        ):
            del deck_info[name]
        deck_info["last_sync"] = deck_info["last_sync"] or 1
        deck_info.update(info)
        save_meta(meta)
        without_marks(self._col)

    def notes(self) -> dict:
        """Returns the notes of the local deck by their ID field."""
        from src import anki_ops

        ids = anki_ops.note_ids_in_decks(
            self._col, anki_ops.deck_tree_ids(self._col, self.deck_id)
        )
        notes = [self._col.get_note(note_id) for note_id in ids]
        return {note["ID"]: note for note in notes if "ID" in note}


def counts(stats):
    """Returns what a sync did, for compact comparisons."""
    return {
        name: getattr(stats, name)
        for name in ("created", "updated", "deleted", "unchanged", "errors")
        if getattr(stats, name)
    }


@pytest.fixture
def connect(col, web):
    """
    Connects a spreadsheet: ``deck = connect("sheet-id", "Name")``. Optional are the id of
    the tab in the link (``gid``), what is in it (``content``, see ``remote_deck``), and
    what is in others (``other_tabs``, see ``connect_deck``).
    """
    return (
        lambda sheet_id="SHEET1", name="Biology", gid=None, content=None, **options: (
            ConnectedDeck(col, web, sheet_id, name, gid, content, **options)
        )
    )


@pytest.fixture
def add_deck(col):
    """
    Connects a spreadsheet in the window, and returns the deck that it announces:
    ``name = add_deck(link)``.
    """
    from src.ui.add_deck_dialog import AddDeckDialog

    def add(link):
        dialog = AddDeckDialog()
        dialog.show()
        dialog.url_edit.setText(link)
        dialog.validation_timer.stop()
        dialog.validation_timer.timeout.emit()
        name = dialog.name_preview.text()
        assert dialog.add_button.isEnabled(), dialog.status_label.text()
        dialog.add_button.click()
        dialog.close()
        return name

    return add


@pytest.fixture
def students():
    """Enables students: ``students("Ana", "Bia")``."""
    from src.config_manager import save_global_student_config

    def enable(*names, **options):
        save_global_student_config(list(names), **options)

    return enable


@pytest.fixture
def study(col):
    """Gives a note's first card a review history and returns the card."""

    def review(note, interval=30, reviews=7):
        card = note.cards()[0]
        card.type = 2
        card.queue = 2
        card.ivl = interval
        card.reps = reviews
        card.due = 50
        col.update_card(card)
        return card

    return review


@pytest.fixture
def intervals(col):
    """Returns the intervals of all notes, or of those in a deck, by question."""

    def find(deck_name="*"):
        notes = map(col.get_note, col.find_notes(f'"deck:{deck_name}"'))
        return {note["QUESTION"]: note.cards()[0].ivl for note in notes}

    return find


@pytest.fixture
def study_new(col, study):
    """Studies all new notes."""

    def study_all(interval):
        for note in map(col.get_note, col.find_notes("is:new")):
            study(note, interval)

    return study_all


@pytest.fixture
def use_note_type(col):
    """Gives notes another note type, like "Change Note Type" in Anki's browser."""

    def change(note_type_id, *notes):
        for note in notes:
            info = col.models.change_notetype_info(
                old_notetype_id=note.mid, new_notetype_id=note_type_id
            )
            info.input.note_ids.append(note.id)
            col.models.change_notetype_of_notes(info.input)

    return change


@pytest.fixture
def add_by_hand(col, deck):
    """
    Adds a note to the local deck of the fixture ``deck``, which each test file defines, with
    the note type of a synchronized one.
    """

    def add(note_id, question="mine"):
        note = col.new_note(next(iter(deck.notes().values())).note_type())
        note["ID"], note["QUESTION"] = note_id, question
        col.add_note(note, deck.deck_id)
        return note

    return add


@pytest.fixture
def folder(tmp_path, addon_dir):
    """The backup folder."""
    from src.config_manager import set_auto_backup_config

    path = tmp_path / "backups"
    set_auto_backup_config(directory=str(path))
    return path


@pytest.fixture
def add_basic(col):
    """Adds a note of the user's own: ``add_basic("Deck", "front")``."""

    def add(deck: str, front: str = "mine"):
        note = col.new_note(col.models.by_name("Basic"))
        note["Front"] = front
        col.add_note(note, col.decks.id(deck))
        return note

    return add


# =============================================================================
# CARDS ON THE SCREEN
# =============================================================================

MARKED_URL = "https://cdn.jsdelivr.net/npm/marked@9.1.6/marked.min.js"
MARKED_FILE = Path(__file__).parent / "data" / "marked-9.1.6.min.js"
_ANKI_WEB = Path(next(iter(_aqt.__path__))) / "data" / "web"


class _LocalFiles(http.server.SimpleHTTPRequestHandler):
    """Serves the web files of Anki, a page that loads them, and marked.js."""

    # "loads" are the scripts a card asked for. The one it may need is here, too: the
    # browser checks that it has the checksum the card expects.
    PAGE = b"""<!DOCTYPE html><html><head>
    <script>
    var bridgeCommand = function() {}, online = true, loads = [];
    document.head.appendChild = function(node) {
      if (node.src) loads.push(node.src);
      if (online && node.src === "%s") node.src = "/marked";
      return Node.prototype.appendChild.call(this, node);
    };
    </script>
    <script src="/js/mathjax.js"></script>
    <script>MathJax.loader.paths.mathjax = "/js/vendor/mathjax";</script>
    <script src="/js/vendor/mathjax/tex-chtml-full.js"></script>
    <script src="/js/reviewer.js"></script>
    </head><body class="card">
    <div id="_mark" hidden>&#x2605;</div><div id="_flag" hidden>&#x2691;</div>
    <div id="qa"></div>
    </body></html>""" % MARKED_URL.encode()

    def do_GET(self):
        fixed = {"/page": self.PAGE, "/marked": MARKED_FILE.read_bytes()}
        if self.path not in fixed:
            super().do_GET()
            return
        self.send_response(200)
        kind = "text/html" if self.path == "/page" else "text/javascript"
        self.send_header("Content-Type", f"{kind}; charset=utf-8")
        self.end_headers()
        self.wfile.write(fixed[self.path])

    def log_message(self, *_):
        pass


class _LocalNetwork(QWebEngineUrlRequestInterceptor):
    """Blocks everything outside this computer."""

    def __init__(self) -> None:
        super().__init__()
        self.blocked: list[str] = []

    def interceptRequest(self, info) -> None:
        url = info.requestUrl()
        if url.host() not in ("", "127.0.0.1"):
            self.blocked.append(url.toString())
            info.block(True)


@pytest.fixture(scope="session")
def _browser():
    """The web engine, and a server for the files of Anki."""
    handler = functools.partial(_LocalFiles, directory=str(_ANKI_WEB))
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    profile = QWebEngineProfile()
    network = _LocalNetwork()
    profile.setUrlRequestInterceptor(network)
    yield types.SimpleNamespace(
        profile=profile,
        blocked=network.blocked,
        page=QUrl(f"http://127.0.0.1:{server.server_port}/page"),
    )
    server.shutdown()
    server.server_close()


class CardPage(QWebEnginePage):
    """
    A page that shows cards the way Anki's reviewer does, with the same scripts.

    Attributes:
        messages: What the cards sent with ``pycmd``.
        blocked: Addresses outside this computer that the page asked for.
        errors: Errors of the scripts.
    """

    def __init__(self, browser, on_computer: bool, online: bool) -> None:
        super().__init__(browser.profile)
        self.blocked = browser.blocked
        self.blocked.clear()
        self.errors: list[str] = []
        self._shown = 0
        loaded: list[bool] = []
        self.loadFinished.connect(loaded.append)
        self.load(browser.page)
        assert wait_until(lambda: loaded, 20) == [True]
        self.js(f"online = {json.dumps(online)}; var sent = [];")
        if on_computer:
            # Phones and browsers have no "pycmd".
            self.js("var pycmd = function(message) { sent.push(message); };")

    def javaScriptConsoleMessage(self, level, message, line, _source) -> None:
        is_error = level == self.JavaScriptConsoleMessageLevel.ErrorMessageLevel
        if is_error and "Failed to load resource" not in message:
            self.errors.append(f"{message} (line {line})")

    @property
    def messages(self) -> list[str]:
        return self.js("sent")

    def js(self, code: str):
        """Runs JavaScript and returns the value of its last expression."""
        result: list = []
        self.runJavaScript(code, result.append)
        return wait_until(lambda: result)[0]

    def eval(self, code: str) -> None:
        """Runs JavaScript, like the web views of Anki."""
        self.runJavaScript(code)

    def wait_for(self, code: str):
        """Waits until a JavaScript expression is true, and returns its value."""
        return wait_until(lambda: self.js(code))

    def text(self, selector: str) -> str:
        """Returns the visible text of an element."""
        return self.js(f"document.querySelector({json.dumps(selector)}).innerText")

    def is_visible(self, selector: str) -> bool:
        """Returns whether an element takes up space."""
        element = f"document.querySelector({json.dumps(selector)})"
        return self.js(f"!!{element} && {element}.getClientRects().length > 0")

    def show_question(self, html: str) -> None:
        """Shows the front of a card."""
        self._show("_showQuestion", html, "", "card card1")

    def show_answer(self, html: str) -> None:
        """Shows the back of a card."""
        self._show("_showAnswer", html, "card card1")

    def _show(self, function: str, html: str, *args: str) -> None:
        self._shown += 1
        done = f"onShownHook.push(function() {{ window.shown = {self._shown}; }});"
        html += f"<script>{done}</script>"
        self.js(f"{function}({', '.join(map(json.dumps, [html, *args]))})")
        self.wait_for(f"window.shown === {self._shown}")


@pytest.fixture
def card_page(_browser):
    """
    Opens pages that show cards: ``page = card_page()``.

    ``on_computer=False`` is a phone or a browser, ``online=False`` has no connection.
    """
    pages = []

    def open_page(on_computer: bool = True, online: bool = True) -> CardPage:
        pages.append(CardPage(_browser, on_computer, online))
        return pages[-1]

    yield open_page
    for page in pages:
        errors = page.errors
        sip.delete(page)  # before the profile
        assert errors == []
