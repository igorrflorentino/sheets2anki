"""The Google Apps Script that turns the images of a spreadsheet into links.

The user copies it from the configuration dialog into their Google account, where
``image_processor`` calls it. Raise ``SCRIPT_VERSION`` with every change: the dialog then
asks users of an older version to copy it again.
"""

import base64
import hashlib

SCRIPT_VERSION = "4.0"

_SCRIPT = r"""/**
 * Sheets2Anki Image Processor - Google Apps Script
 *
 * Anki cannot read the images in the cells of a spreadsheet. This script uploads them to
 * ImgBB, and writes their links into another column of the tab that is synchronized:
 *
 *   - "IMAGE" column: your images. The script never changes it.
 *   - "HTML IMAGE" column: receives an <img> tag for each image.
 *
 * Rows without an "ID" are skipped, as in the synchronization, and so are those whose
 * "HTML IMAGE" cell is filled. To process an image again, for example because you
 * replaced it, clear that cell.
 *
 * Installation, once for all your spreadsheets:
 *   1. https://script.google.com > New project > paste this script > Save
 *   2. Deploy > New deployment > Web app > Execute as: Me, Who has access: Anyone
 *   3. Copy the Web App URL into Sheets2Anki
 *
 * Update: paste the new script over the old one > Save > Deploy > Manage deployments >
 * Edit > Version: New version > Deploy. The Web App URL stays the same.
 */

const VERSION = "@@VERSION@@";

// This script can open all your spreadsheets, and anybody can send it requests. It only
// answers those that contain your ImgBB API key. This is the SHA-256 hash of the key that
// was entered in Sheets2Anki when you copied the script.
const KEY_HASH = "@@KEY_HASH@@";

// Sheets2Anki waits two minutes. The next synchronization goes on with the rest.
const MAX_SECONDS = 90;

// ============================================================================
// REQUESTS
// ============================================================================

/**
 * Handles the requests of Sheets2Anki.
 *
 * Request: { "imgbb_api_key": "...", "spreadsheet_id": "...", "sheet_gid": "0" }
 *   Without a spreadsheet_id, it only checks the key. Without a sheet_gid, it takes the
 *   first tab, as the synchronization does.
 * Reply: { "version": "...", "success": true, "message": "...", "errors": [], ... }
 */
function doPost(e) {
  try {
    const request = JSON.parse(e.postData.contents);
    checkKey_(request.imgbb_api_key);
    if (!request.spreadsheet_id) {
      return reply_({ success: true, message: "The script is ready." });
    }
    const sheet = findSheet_(request.spreadsheet_id, request.sheet_gid);
    return reply_(processImages_(sheet, request.imgbb_api_key));
  } catch (error) {
    return reply_({ success: false, message: error.message });
  }
}

/**
 * Lets you see in a browser that the Web App works.
 */
function doGet() {
  return reply_({ success: true, message: "The Sheets2Anki Image Processor is ready." });
}

function reply_(result) {
  return ContentService
    .createTextOutput(JSON.stringify(Object.assign({ version: VERSION }, result)))
    .setMimeType(ContentService.MimeType.JSON);
}

function checkKey_(key) {
  const hash = Utilities.computeDigest(
    Utilities.DigestAlgorithm.SHA_256, String(key || ""), Utilities.Charset.UTF_8
  );
  if (Utilities.base64Encode(hash) !== KEY_HASH) {
    throw new Error(
      "The script only accepts the ImgBB API key it was copied with. Copy it again from " +
      "'Configure Image Processor' in Sheets2Anki, and deploy a new version of it."
    );
  }
}

// ============================================================================
// SPREADSHEET
// ============================================================================

/**
 * Returns the tab that is synchronized.
 */
function findSheet_(spreadsheetId, gid) {
  let sheets;
  try {
    sheets = SpreadsheetApp.openById(spreadsheetId).getSheets();
  } catch (error) {
    throw new Error(
      "The Google account of the script cannot open the spreadsheet. It needs permission " +
      "to edit it. " + error.message
    );
  }
  const sheet = gid
    ? sheets.find((candidate) => String(candidate.getSheetId()) === String(gid))
    : sheets.find((candidate) => !candidate.isSheetHidden());
  if (!sheet) {
    throw new Error("The spreadsheet no longer has the tab that is synchronized.");
  }
  return sheet;
}

/**
 * Returns the names of the columns.
 */
function readNames_(sheet) {
  const width = Math.max(sheet.getLastColumn(), 1);
  return sheet.getRange(1, 1, 1, width).getValues()[0].map((cell) => String(cell).trim());
}

/**
 * Returns the number of a column that Sheets2Anki reads too, or 0. As there, capital
 * letters matter, and the last one counts if there are several with this name.
 */
function findColumn_(sheet, name) {
  return readNames_(sheet).lastIndexOf(name) + 1;
}

/**
 * Returns the number of the column with the images, or 0. Only this script reads it.
 */
function findImageColumn_(sheet) {
  return readNames_(sheet).map((name) => name.toUpperCase()).lastIndexOf("IMAGE") + 1;
}

/**
 * Returns the cells of a column below its header.
 */
function readColumn_(sheet, column) {
  const height = sheet.getLastRow() - 1;
  if (!column || height < 1) {
    return [];
  }
  return sheet.getRange(2, column, height, 1).getValues().map((row) => row[0]);
}

function isImage_(value) {
  return Boolean(value) && typeof value.getContentUrl === "function";
}

// ============================================================================
// IMAGES
// ============================================================================

/**
 * Uploads the images of a tab that have no link yet, and writes their links.
 */
function processImages_(sheet, apiKey) {
  const start = Date.now();
  const idColumn = findColumn_(sheet, "ID");
  const tagColumn = findColumn_(sheet, "HTML IMAGE");
  const ids = readColumn_(sheet, idColumn);
  const tags = readColumn_(sheet, tagColumn);
  const errors = [];
  let found = 0;
  let processed = 0;
  let done = 0;
  let left = 0;

  readColumn_(sheet, findImageColumn_(sheet)).forEach((image, index) => {
    if (!isImage_(image)) {
      return;
    }
    if (!idColumn || !tagColumn) {
      throw new Error(
        "The tab '" + sheet.getName() + "' has images, but no column '" +
        (idColumn ? "HTML IMAGE" : "ID") + "'. Add a column with exactly this name to " +
        "the first row."
      );
    }
    if (!String(ids[index]).trim()) {
      return;
    }
    found++;
    if (String(tags[index]).trim()) {
      done++;
      return;
    }
    if (Date.now() - start > MAX_SECONDS * 1000) {
      left++;
      return;
    }
    const row = index + 2;
    try {
      writeLink_(sheet, row, ids[index], upload_(image, apiKey, "sheets2anki_row" + row));
      processed++;
    } catch (error) {
      errors.push("Row " + row + ": " + String(error.message).slice(0, 200));
    }
  });

  return {
    success: errors.length === 0 && left === 0,
    message: describe_(processed, done, left, errors),
    images_found: found,
    images_processed: processed,
    already_processed: done,
    errors: errors,
  };
}

/**
 * Writes the link of an image into its row.
 */
function writeLink_(sheet, row, id, url) {
  // The upload took a while. Meanwhile, somebody may have moved rows or columns.
  SpreadsheetApp.flush();
  const idColumn = findColumn_(sheet, "ID");
  const tagColumn = findColumn_(sheet, "HTML IMAGE");
  const isSameRow =
    idColumn && String(sheet.getRange(row, idColumn).getValue()) === String(id);
  if (!isSameRow || !tagColumn) {
    throw new Error("The rows of the spreadsheet were moved during the upload.");
  }
  sheet.getRange(row, tagColumn).setValue(
    '<img src="' + url + '" style="max-width: 400px; height: auto;">'
  );
  // Otherwise Google may write it later, after the upload of the next image.
  SpreadsheetApp.flush();
}

function describe_(processed, done, left, errors) {
  const parts = [];
  if (processed) {
    parts.push(processed + " uploaded");
  }
  if (done) {
    parts.push(done + " uploaded earlier");
  }
  if (left) {
    parts.push(left + " left for the next synchronization");
  }
  if (errors.length) {
    parts.push(errors.length + " failed (" + errors[0] + ")");
  }
  return parts.length ? "Images: " + parts.join(", ") : "No images";
}

/**
 * Uploads an image to ImgBB and returns its address.
 */
function upload_(image, apiKey, name) {
  const blob = UrlFetchApp.fetch(image.getContentUrl()).getBlob();
  const response = UrlFetchApp.fetch("https://api.imgbb.com/1/upload", {
    method: "post",
    payload: { key: apiKey, image: Utilities.base64Encode(blob.getBytes()), name: name },
    muteHttpExceptions: true,
  });
  let reply = {};
  try {
    reply = JSON.parse(response.getContentText());
  } catch (error) {
    // Not from ImgBB itself, but for example from a proxy. The status tells enough.
  }
  if (!reply.success) {
    const reason = reply.error && reply.error.message;
    throw new Error("ImgBB: " + (reason || "HTTP " + response.getResponseCode()));
  }
  return reply.data.url;
}
"""


def script_for(imgbb_api_key: str) -> str:
    """Returns the script. It only accepts requests that contain this key."""
    key_hash = base64.b64encode(hashlib.sha256(imgbb_api_key.encode()).digest())
    return _SCRIPT.replace("@@VERSION@@", SCRIPT_VERSION).replace(
        "@@KEY_HASH@@", key_hash.decode()
    )
