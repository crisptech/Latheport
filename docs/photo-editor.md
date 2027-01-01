# Photo editor

Open it with ☰ → *Photo editor…*, *Open editors* in the notification area's menu, or `Latheport.exe --photo picture.psd`.

It opens Photoshop files (PSD, PSB) with their layers, camera RAW and every picture Latheport reads. It saves PSD, PSB, `.lpphoto` (its own, with everything still changeable) or a flat PNG, JPEG, TIFF and more.

A photo's details (date, camera, place) stay with it, except in a TIFF, OpenEXR, HDR, BMP, GIF, Targa or PDF. The editor says so when they don't.

*New…* (Ctrl+N) starts an empty picture: pick a usual size for a screen, a post or paper, or type your own, and see its shape, its size in print and the memory it takes. *Open…* or a drop opens one.

## Layers

At the right. Drag to order, double-click a name to change it, set the mode and opacity, group, clip and add masks.

- Adjustments (curves, levels, hue and 13 more), text, shapes, filters and styles can be changed at any time.
- *File* → *Link a picture as a layer…* puts in a picture that follows its file.
- A camera RAW opened as a layer keeps its exposure, warmth and tones changeable.

## Tools

At the left, each with its letter.

- [ and ] change a brush's size, the number keys its opacity. Alt does the opposite or takes a colour.
- A pen tablet's pressure sets the size or the strength. *Pen: tilt* makes the mark broader when you tilt the pen.
- *Select* makes selections bigger, softer or fitted to hair. *The subject* finds the subject for you with a [smart tool](smart-tools.md).
- *Remove and fill the gap* (Shift+Backspace) takes out what is selected and makes up what is behind it from the rest of the picture.
- *Liquify* (Y) pushes the picture about. *Put back* undoes it where you paint.

Undo goes back up to 500 steps.

## The same steps on many files

*Steps* → *Record* writes down what you do with menus, adjustments, filters and layers (not strokes by hand). *Run on files…* does the same to many pictures and saves new files, never over the old ones.

## The .lpphoto file

An `.lpphoto` is a ZIP that any program can read:

| File | What it holds |
|---|---|
| `picture.json` | size, bits and the layers, bottom first |
| `<number>.npy` | a layer's pixels, a NumPy array of rows x columns x red, green, blue, alpha |
| `<number>-mask.npy` | that layer's mask |
| `profile.icc` | the colour profile |
| `details.exif` | date, camera, place |
| `look.png` | the picture as it looks |
