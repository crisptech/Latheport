# Converting

Every format is listed in [formats](formats.md). The same things from a terminal: [command line](command-line.md).

## In the window

1. Drop files or folders on the window, or press Ctrl+O.
2. Choose a format. The most common one for that file is already picked, and next time Latheport remembers yours.
3. Click **Convert**, or press Ctrl+Enter.

- The result lands next to the original and never overwrites anything (`photo (1).png`).
- Archives also get **Extract here**.
- While it runs, **Convert** turns into **Cancel** (or press Esc). Closing the window mid-conversion asks first.
- Drop more files while it's busy and they wait in a list under the window. Select one and press Delete to take it out. *Cancel* stops the list too.

When there's no direct conversion, Latheport chains steps, for example docx → pdf → png. If a step needs FFmpeg or a [smart tool](smart-tools.md) you don't have, Latheport offers to install it. ☰ → *Engines…* shows what is installed.

Some results are a **folder**: a PDF of several pages or a DICOM of several frames saved as pictures, and OBJ or USD models that have textures or materials.

## What a format can't keep

Point at a format in the list to see the route it takes (*via PDF*) and what gets lost, for example *"JPG has no transparency: see-through areas become white"*.

After converting, the status line says the most important of those. **Details** shows the whole report: the route, the tools that did each step, what was left out and what was checked. *Copy report* puts it on the clipboard.

When there's more than one way to get there, Latheport takes the route that keeps the most, even when it is a step longer. An old Excel workbook goes to JSON through XLSX (every sheet), not through CSV (the first sheet only).

## Options and presets

The **Options** bar under the format opens a panel beside the window. It shows only what the chosen format takes.

| For | Options |
|---|---|
| Pictures | quality, largest size, colour depth (8 or 16 bits) for PNG and TIFF from RAW, EXR, HDR and XCF |
| Video | quality, size, frame rate |
| Sound | bitrate, even loudness (-14 LUFS for streaming, -23 for TV), *Effects* kept in the sound editor |
| Video and sound | *Start at* and *End at*, *Fit in* a size (10 MB for Discord, 25 MB for email), *Speed* from 0.25x to 4x, *Pitch*, *Backwards* |
| PDF pages | resolution |
| CAD parts | mesh detail |
| Ebooks made into PDFs | page size, text size |
| Smart tools | *Upscale*, *Make searchable*, *Subtitles from*, *Subtitles of what's said*, *Language* |

Lists of sizes, frame rates and bitrates also take a value you type.

Presets set several at once: *Default*, *Smaller for email and web*, *Best quality*, *For phones and social*, *Ready for 3D printing*. *+ Save as preset* keeps your own.

Your choices are remembered, except the ones meant for the files at hand (*Start at*, *End at*, *Speed*, *Backwards* and the smart tools', but not *Language*).

Pictures, videos and PDFs also get **Edit…**: see [quick edits](quick-edits.md).

## 3D preview

Drop one 3D model or CAD part and it shows right in the window. Drag to turn it, right-drag to move it, scroll to zoom.

The button in its corner (or a double-click) opens it in a big window with a wireframe view, its size, parts, triangles and materials. Animated models play, and there you can pause, move along the timeline or pick which take to play.

## Watch folders

☰ → *Watch folders…*: add a folder and pick what its files become. While Latheport is open, anything that lands there is converted into a `Converted` folder inside it, once it has finished arriving. The original stays, and files that were there before are left alone.

- To keep it going after closing the window, keep Latheport in the [notification area](settings.md#notification-area). A file that fails then shows a notification.
- A folder that isn't there (renamed, or on a drive that isn't plugged in) shows as *not there* and is watched again once it's back.
- From a terminal: `latheport-cli watch Downloads --to pdf`.

## What Latheport checks

Every conversion is checked afterwards: Latheport opens the result the way the next program would and compares what it can measure with the original. It shows measured facts, never a score.

| Kind | Measured before and after |
|---|---|
| Pictures | width, height, frames (and the length of an animation), transparency |
| PDF, XPS | pages (a folder of page images counts its images) |
| Audio, video | length (within half a second, or a frame for a cut), sound tracks, picture size, and the file size and loudness you asked for (needs FFmpeg) |
| 3D models | parts, triangles, size (in metres; not for OBJ, PLY and OFF, which name no unit), animation, skeletons and blend shapes |
| Data, tables | tables (sheets), records |
| Subtitles, fonts | subtitles, glyphs (and the fonts in a collection) |
| Archives, comics | files, pages |
| Maps, contacts, DICOM | places and tracks, contacts and events, frames |
| Ebooks | words (within 3%), also when a book becomes a PDF, Word, RTF, HTML, Markdown or text file |

A difference the route said it would make (*Parts: 4 → 1*, for STL) is expected. Any other difference, or a result that doesn't open, is a warning: the file is kept, and the status line turns amber and says what didn't match. Files bigger than 200 MB aren't read again just to check them.
