# 📸 Sheets2Anki Image Processor

Anki cannot read images that are placed in the cells of a spreadsheet. The Image Processor
turns them into links before each synchronization:

- It finds the images in the **"IMAGE"** column of the tab that is synchronized.
- It uploads them to ImgBB, a free image host.
- It writes an `<img>` tag for each of them into the **"HTML IMAGE"** column.
- It never changes or deletes your original images.

> Everybody who knows the link of an image on ImgBB can open it. Do not use it for images
> that have to stay private.

## Setup (once for all your spreadsheets)

### 1. Get an ImgBB API key

1. Go to [api.imgbb.com](https://api.imgbb.com) and create a free account.
2. Copy your API key.

### 2. Install the script in your Google account

1. In Anki, open **Tools → Sheets2Anki → Configure Image Processor** (`Ctrl+Shift+M`).
2. Enter the **ImgBB API key**.
3. Click **Copy Script to Clipboard**. The script only accepts requests with the key you
   entered, so that nobody else can use it.
4. Go to [script.google.com](https://script.google.com) and click **New project**.
5. Replace the code in the editor with the script, and save it.
6. Click **Deploy → New deployment** and choose:
   - **Type**: Web app
   - **Execute as**: Me
   - **Who has access**: Anyone
7. Click **Deploy**, and authorize the script. It needs access to your spreadsheets.
8. Copy the **Web App URL**. It looks like `https://script.google.com/macros/s/.../exec`.

### 3. Finish the configuration in Anki

1. Paste the **Web App URL**.
2. Click **Test Configuration**.
3. Check **Enable automatic image processing**, and save.

## Using it

1. Add the columns `IMAGE` and `HTML IMAGE` to the first row of your tab, if they are
   missing. The template has both.
2. Insert images with **Insert → Image → Image in cell** into the `IMAGE` column.
3. Synchronize in Anki.

The names `ID` and `HTML IMAGE` have to be spelled exactly like this, in capital letters.
Rows without an ID are skipped, as in the synchronization.

Rows whose `HTML IMAGE` cell is filled are skipped, too, so each image is uploaded once. To
process an image again, for example because you replaced it, clear that cell.

In each synchronization, the script works for up to 90 seconds for each deck. If there are
more images, the next synchronization goes on with the rest.

## Updating the script

The script does not update itself. **Test Configuration** tells whether another version is
installed. You also have to update it when you change the ImgBB API key.

1. In Anki, open **Configure Image Processor** and click **Copy Script to Clipboard**.
2. Open your project at [script.google.com](https://script.google.com), replace the code
   with the new script, and save it.
3. Click **Deploy → Manage deployments → Edit**, choose **Version: New version**, and click
   **Deploy**. The Web App URL stays the same.

> A new deployment, instead of a new version of the existing one, gets another URL. The old
> URL then keeps running the old script.

## How it works

Before a deck is downloaded, the add-on sends the script the id of the spreadsheet, the tab
that is synchronized, and the ImgBB API key. The script opens the spreadsheet with your
Google account, uploads the new images and writes their links. The add-on reports what it
could not process as a warning, and synchronizes the deck anyway.

The code of the script is in [`src/image_processor_script.py`](../src/image_processor_script.py).

## Troubleshooting

| Message or problem | Solution |
| :--- | :--- |
| "Another version of the script is installed" | See [Updating the script](#updating-the-script). |
| "The script only accepts the ImgBB API key it was copied with" | Copy the script again and update it, as described above. |
| "The Google account of the script cannot open the spreadsheet" | The account in which you installed the script needs permission to edit the spreadsheet. |
| "The tab … has images, but no column 'HTML IMAGE'" (or 'ID') | Add a column with exactly this name to the first row of the tab. |
| "The rows of the spreadsheet were moved during the upload" | Somebody edited the spreadsheet meanwhile. Synchronize again. |
| "The reply is not in the expected format" | The Web App has to be deployed with **Who has access: Anyone**. |
| "ImgBB: …" | ImgBB refused the image. The text after the colon says why. |
| An image is not found | Insert it with **Insert → Image → Image in cell**. Images that float over the cells cannot be found. The row also needs an ID. |
| An old image is still shown | Clear the `HTML IMAGE` cell of the row, and synchronize. |
