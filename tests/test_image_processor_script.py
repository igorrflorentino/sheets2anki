"""The Google Apps Script, in a JavaScript engine with replacements for Google's services."""

import base64
import hashlib
import json

import pytest
from PyQt6.QtCore import QObject
from PyQt6.QtCore import pyqtSlot
from PyQt6.QtQml import QJSEngine

from src.image_processor_script import SCRIPT_VERSION
from src.image_processor_script import script_for

pytestmark = pytest.mark.unit

# What the script uses of https://developers.google.com/apps-script/reference
# (Only variables declared with "var" exist outside of the code that declares them.)
GOOGLE = r"""
var now = 0;  // milliseconds
Date.now = () => now;

var LogOfUploads = [];
var onUpload = () => {};
var replyOfImgBB = (payload) => ({
  code: 200, text: JSON.stringify({ success: true, data: { url: "https://i.ibb.co/" + payload.name } })
});

function image(content) {
  return { valueType: "IMAGE", getContentUrl: () => "https://google/" + content };
}

var Range = class {
  constructor(sheet, row, column, height, width) {
    if (row < 1 || column < 1 || height < 1 || width < 1) throw new Error("Invalid range");
    Object.assign(this, { sheet, row, column, height, width });
  }
  getValues() {
    const cell = (row, column) => {
      const cells = this.sheet.read()[row - 1] || [];
      return cells[column - 1] === undefined ? "" : cells[column - 1];
    };
    return Array.from({ length: this.height }, (_, y) =>
      Array.from({ length: this.width }, (_, x) => cell(this.row + y, this.column + x)));
  }
  getValue() { return this.getValues()[0][0]; }
  setValue(value) {
    const write = (rows) => { rows[this.row - 1][this.column - 1] = value; };
    write(this.sheet.read());
    pending.push(() => write(this.sheet.rows));
  }
};

// What a script writes reaches the tab with a flush(), or when the script ends. And what
// others change after it has read a tab, it only sees after a flush().
var pending = [];
var copies = new Map();

var Sheet = class {
  constructor(name, gid, rows, hidden) { Object.assign(this, { name, gid, rows, hidden }); }
  read() {
    if (!copies.has(this)) copies.set(this, this.rows.map((row) => [...row]));
    return copies.get(this);
  }
  getName() { return this.name; }
  getSheetId() { return this.gid; }
  isSheetHidden() { return Boolean(this.hidden); }
  getLastRow() { return this.read().length; }
  getLastColumn() { return Math.max(0, ...this.read().map((row) => row.length)); }
  getRange(row, column, height = 1, width = 1) {
    return new Range(this, row, column, height, width);
  }
};

var spreadsheets = {};
var SpreadsheetApp = {
  openById: (id) => {
    if (!spreadsheets[id]) throw new Error("You do not have permission.");
    return { getSheets: () => spreadsheets[id] };
  },
  flush: () => {
    pending.splice(0).forEach((write) => write());
    copies.clear();
  },
};

var UrlFetchApp = {
  fetch: (url, options) => {
    if (url.startsWith("https://google/")) {
      if (url.endsWith("broken")) throw new Error("Request failed. ".repeat(50));
      return { getBlob: () => ({ getBytes: () => url.slice(15) }) };
    }
    if (url !== "https://api.imgbb.com/1/upload") throw new Error("Unknown address " + url);
    if (options.method !== "post" || !options.muteHttpExceptions) throw new Error("Options");
    LogOfUploads.push(options.payload);
    onUpload(options.payload);
    const { code, text } = replyOfImgBB(options.payload);
    return { getResponseCode: () => code, getContentText: () => text };
  },
};

var Utilities = {
  DigestAlgorithm: { SHA_256: "SHA_256" },
  Charset: { UTF_8: "UTF_8" },
  computeDigest: (algorithm, text, charset) => ({ digest: [algorithm, charset], text }),
  base64Encode: (data) =>
    data.digest ? python.hash(data.digest.join(), data.text) : "base64:" + data,
};

var ContentService = {
  MimeType: { JSON: "JSON" },
  createTextOutput: (text) => ({ setMimeType: (type) => ({ text, type }) }),
};
"""


class Python(QObject):
    """The functions that JavaScript itself does not have."""

    @pyqtSlot(str, str, result=str)
    def hash(self, algorithm: str, text: str) -> str:
        """What ``Utilities.computeDigest`` and ``base64Encode`` make of a text."""
        assert algorithm == "SHA_256,UTF_8"
        return base64.b64encode(hashlib.sha256(text.encode()).digest()).decode()


class AppsScript:
    """A deployed copy of the script."""

    def __init__(self, key: str) -> None:
        self._engine = QJSEngine()
        self._python = Python()
        python = self._engine.newQObject(self._python)
        self._engine.globalObject().setProperty("python", python)
        self.js(GOOGLE)
        self.js(script_for(key))

    def js(self, code: str):
        """Runs code and returns its value."""
        result = self._engine.evaluate(code)
        assert not result.isError(), f"{result.toString()} (line {_line(result)})"
        return result.toVariant()

    def add_tab(self, name, gid, rows: str, sheet_id="SHEET1", hidden=False) -> None:
        """Adds a tab to a spreadsheet. The rows are written in JavaScript."""
        tab = f"new Sheet({json.dumps(name)}, {gid}, {rows}, {json.dumps(hidden)})"
        self.js(
            f"(spreadsheets.{sheet_id} = spreadsheets.{sheet_id} || []).push({tab})"
        )

    def cells(self, tab=0) -> list:
        """Returns the rows of a tab. Images appear as "IMAGE"."""
        text = self.js(
            f"JSON.stringify(spreadsheets.SHEET1[{tab}].rows.map((row) =>"
            " row.map((cell) => cell.valueType || cell)))"
        )
        return json.loads(text)

    def post(self, **request) -> dict:
        """Sends a request like the add-on, and returns the reply."""
        event = {"postData": {"contents": json.dumps(request)}}
        return self._reply(f"doPost({json.dumps(event)})")

    def get(self) -> dict:
        """Opens the address of the script like a browser."""
        return self._reply("doGet()")

    def run(self, gid=None) -> dict:
        """Processes the images of a spreadsheet."""
        return self.post(imgbb_api_key="KEY", spreadsheet_id="SHEET1", sheet_gid=gid)

    def _reply(self, call: str) -> dict:
        reply = json.loads(self.js(f"JSON.stringify({call})"))
        self.js("SpreadsheetApp.flush()")
        assert reply["type"] == "JSON"
        return json.loads(reply["text"])


def _line(error) -> int:
    return error.property("lineNumber").toInt()


def tag(row: int) -> str:
    url = f"https://i.ibb.co/sheets2anki_row{row}"
    return f'<img src="{url}" style="max-width: 400px; height: auto;">'


@pytest.fixture
def script():
    return AppsScript("KEY")


# =============================================================================
# REQUESTS
# =============================================================================


def test_a_browser(script):
    assert script.get() == {
        "version": SCRIPT_VERSION,
        "success": True,
        "message": "The Sheets2Anki Image Processor is ready.",
    }


def test_a_test_of_the_settings(script):
    reply = script.post(imgbb_api_key="KEY")

    assert (reply["success"], reply["version"]) == (True, SCRIPT_VERSION)


@pytest.mark.parametrize("key", [{}, {"imgbb_api_key": "OTHER"}])
def test_only_the_right_key_is_accepted(script, key):
    # Anybody can send requests to the address of the script.
    script.add_tab("Notes", 0, '[["ID", "IMAGE", "HTML IMAGE"], ["1", image("a")]]')

    reply = script.post(spreadsheet_id="SHEET1", **key)

    assert not reply["success"]
    assert "only accepts the ImgBB API key it was copied with" in reply["message"]
    assert script.js("LogOfUploads.length") == 0


def test_the_key_itself_is_not_in_the_script():
    assert "SECRET-KEY" not in script_for("SECRET-KEY")
    assert "@@" not in script_for("SECRET-KEY")


def test_a_key_with_accents():
    script = AppsScript("chave-é")

    assert script.post(imgbb_api_key="chave-é")["success"]


def test_an_odd_request(script):
    reply = script._reply('doPost({ postData: { contents: "{" } })')

    assert not reply["success"] and reply["message"]


# =============================================================================
# TABS AND COLUMNS
# =============================================================================


class TestTabs:
    ROWS = '[["ID", "IMAGE", "HTML IMAGE"], ["1", image("a"), ""]]'

    @pytest.fixture(autouse=True)
    def tabs(self, script):
        script.add_tab("Old", 5, self.ROWS, hidden=True)
        script.add_tab("Biology", 7, self.ROWS)
        script.add_tab("Notes", 0, self.ROWS)

    @pytest.mark.parametrize(
        "gid, expected",
        [
            ("0", [False, False, True]),
            ("7", [False, True, False]),
            # The tab that the synchronization reads if the link names none
            (None, [False, True, False]),
        ],
    )
    def test_the_synchronized_tab(self, script, gid, expected):
        # Regression: it was always the one called "Notes".
        assert script.run(gid)["images_processed"] == 1

        assert [script.cells(tab)[1][2] != "" for tab in range(3)] == expected

    def test_a_tab_that_was_deleted(self, script):
        reply = script.run("99")

        assert not reply["success"]
        assert "no longer has the tab" in reply["message"]


def test_no_permission(script):
    reply = script.run()

    assert not reply["success"]
    assert "cannot open the spreadsheet" in reply["message"]
    assert "You do not have permission." in reply["message"]


@pytest.mark.parametrize(
    "rows",
    [
        "[]",
        '[["ID", "IMAGE", "HTML IMAGE"]]',
        '[["ID", "QUESTION"], ["1", "q"]]',
        # Without images, the column for the links is not missed.
        '[["ID", "IMAGE"], ["1", ""], ["2", "text"], ["3", 5], ["4", true]]',
    ],
)
def test_nothing_to_do(script, rows):
    script.add_tab("Notes", 0, rows)

    reply = script.run()

    assert (reply["success"], reply["message"]) == (True, "No images")


@pytest.mark.parametrize(
    "headers, missing",
    [
        # Regression: this was reported as a success.
        ('["ID", "IMAGE"]', "HTML IMAGE"),
        # Regression: the script used this column, but the add-on does not read it.
        ('["ID", "IMAGE", "Html Image"]', "HTML IMAGE"),
        ('["Id", "IMAGE", "HTML IMAGE"]', "ID"),
        ('["", "IMAGE", "HTML IMAGE"]', "ID"),
    ],
)
def test_a_missing_column(script, headers, missing):
    script.add_tab("Cards", 0, f'[{headers}, ["1", image("a"), ""]]')

    reply = script.run()

    assert not reply["success"]
    assert (
        f"The tab 'Cards' has images, but no column '{missing}'. Add a column with "
        "exactly this name" in reply["message"]
    )
    assert script.js("LogOfUploads.length") == 0


# =============================================================================
# IMAGES
# =============================================================================


def test_new_images_get_a_link(script):
    script.add_tab(
        "Notes",
        0,
        """[
          ["ID", " HTML IMAGE ", "Image", "QUESTION"],
          ["1", "", image("a"), "q"],
          ["2", "", "", "q"],
          ["3", "<img src='mine'>", image("c"), "q"],
          ["4", " ", image("d"), "q"],
        ]""",
    )

    reply = script.run()

    assert reply == {
        "version": SCRIPT_VERSION,
        "success": True,
        "message": "Images: 2 uploaded, 1 uploaded earlier",
        "images_found": 3,
        "images_processed": 2,
        "already_processed": 1,
        "errors": [],
    }
    assert script.cells()[1:] == [
        ["1", tag(2), "IMAGE", "q"],
        ["2", "", "", "q"],
        ["3", "<img src='mine'>", "IMAGE", "q"],
        ["4", tag(5), "IMAGE", "q"],
    ]
    assert json.loads(script.js("JSON.stringify(LogOfUploads)")) == [
        {"key": "KEY", "image": "base64:a", "name": "sheets2anki_row2"},
        {"key": "KEY", "image": "base64:d", "name": "sheets2anki_row5"},
    ]
    assert script.run()["message"] == "Images: 3 uploaded earlier"


def test_the_last_column_with_a_name_counts(script):
    # As in the synchronization
    script.add_tab(
        "Notes",
        0,
        '[["ID", "HTML IMAGE", "IMAGE", "Image", "ID", "HTML IMAGE"],'
        ' ["", "", "", image("a"), "1", ""], ["2", "", "", image("b"), "", ""],'
        ' ["", "", image("c"), "", "3", ""]]',
    )

    assert script.run()["message"] == "Images: 1 uploaded"

    assert script.cells()[1:] == [
        ["", "", "", "IMAGE", "1", tag(2)],
        ["2", "", "", "IMAGE", "", ""],
        ["", "", "IMAGE", "", "3", ""],
    ]


def test_rows_without_an_id_are_skipped(script):
    """They are not synchronized, and nothing would tell if they are moved."""
    script.add_tab(
        "Notes",
        0,
        '[["ID", "IMAGE", "HTML IMAGE"], ["", image("a"), ""], [" ", image("b"), ""],'
        ' ["0", image("c"), ""], [5, image("d"), ""]]',
    )

    assert script.run()["message"] == "Images: 2 uploaded"

    assert [row[2] for row in script.cells()[1:]] == ["", "", tag(4), tag(5)]


@pytest.fixture
def three_images(script):
    script.add_tab(
        "Notes",
        0,
        '[["ID", "IMAGE", "HTML IMAGE"],'
        ' ["1", image("a")], ["2", image("b")], ["3", image("c")]]',
    )


@pytest.mark.parametrize(
    "code, text, reason",
    [
        (400, '{"error": {"message": "Rate limit reached."}}', "Rate limit reached."),
        (400, '{"error": {}}', "HTTP 400"),
        (502, "<html>Bad Gateway</html>", "HTTP 502"),
    ],
)
def test_a_failed_upload(script, three_images, code, text, reason):
    # Regression: it only appeared in Google's own log.
    script.js(
        "const works = replyOfImgBB;"
        "replyOfImgBB = (payload) => payload.image === 'base64:b'"
        f" ? {{ code: {code}, text: {json.dumps(text)} }} : works(payload); 1"
    )

    reply = script.run()

    assert not reply["success"]
    assert reply["message"] == f"Images: 2 uploaded, 1 failed (Row 3: ImgBB: {reason})"
    assert reply["errors"] == [f"Row 3: ImgBB: {reason}"]
    assert [row[2:] for row in script.cells()[1:]] == [[tag(2)], [], [tag(4)]]


def test_an_image_that_cannot_be_read(script):
    script.add_tab(
        "Notes", 0, '[["ID", "IMAGE", "HTML IMAGE"], ["1", image("broken")]]'
    )

    reply = script.run()

    [error] = reply["errors"]
    assert error.startswith("Row 2: Request failed.")
    assert len(error) < 220
    assert not reply["success"]


def test_the_rest_is_left_for_the_next_time(script, three_images):
    # The add-on does not wait longer than two minutes for the reply.
    script.js("onUpload = () => { now += 50 * 1000; }; 1")

    reply = script.run()

    assert not reply["success"]
    assert reply["message"] == "Images: 2 uploaded, 1 left for the next synchronization"
    assert script.run()["message"] == "Images: 1 uploaded, 2 uploaded earlier"


def test_a_new_column_during_the_upload(script, three_images):
    # Regression: the links replaced the images themselves.
    script.js(
        "onUpload = (payload) => { if (payload.image === 'base64:b')"
        " spreadsheets.SHEET1[0].rows.forEach((row) => row.unshift('')); }; 1"
    )

    assert script.run()["success"]

    assert script.cells() == [
        ["", "ID", "IMAGE", "HTML IMAGE"],
        ["", "1", "IMAGE", tag(2)],
        ["", "2", "IMAGE", tag(3)],
        ["", "3", "IMAGE", tag(4)],
    ]


@pytest.mark.parametrize("change", ["'Links'", "''"])
def test_the_column_for_the_links_goes_during_the_upload(script, three_images, change):
    script.js(
        f"onUpload = () => {{ spreadsheets.SHEET1[0].rows[0][2] = {change}; }}; 1"
    )

    reply = script.run()

    assert not reply["success"]
    assert "were moved during the upload" in reply["errors"][0]
    assert [row[1:] for row in script.cells()[1:]] == [["IMAGE"]] * 3


def test_rows_that_move_during_the_upload(script, three_images):
    """The link of one image must never end up next to another one."""
    script.js(
        "onUpload = (payload) => { if (payload.image === 'base64:b')"
        " spreadsheets.SHEET1[0].rows.splice(1, 0, ['0', '', '']); }; 1"
    )

    reply = script.run()

    assert not reply["success"]
    assert "The rows of the spreadsheet were moved" in reply["errors"][0]
    assert script.cells()[1:] == [
        ["0", "", ""],
        ["1", "IMAGE", tag(2)],
        ["2", "IMAGE"],
        ["3", "IMAGE"],
    ]
    # Everything is in its place after the next time.
    script.js("onUpload = () => {}; 1")
    script.run()
    assert [row[2] for row in script.cells()[1:]] == ["", tag(2), tag(4), tag(5)]
