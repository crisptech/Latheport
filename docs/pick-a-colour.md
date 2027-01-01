# Pick a colour

Press **Win+Alt+C** anywhere, or choose *Pick a colour* in ☰ or in the notification area's menu. A see-through overlay covers every monitor, with a loupe by the pointer.

| Key or mouse | What it does |
|---|---|
| Click, Enter, Space | Pick the pixel |
| Arrow keys | Move one real pixel (Shift: ten) |
| Wheel, + and - | Zoom the loupe, 1x to 32x |
| Esc, right click | Cancel |

The colour is copied as HEX, unless you choose another format in Settings, and the **Pick a colour** window shows it.

## The window

Nine formats, each with a copy button. Type a colour in any of them, or a name, to look it up.

| Format | Example |
|---|---|
| RGB | `194, 65, 12` |
| HEX | `#C2410C` |
| HSV | `(17.5°, 93.8%, 76.1%)` |
| HSL | `(17.5°, 88.3%, 40.4%)` |
| CMYK | `(0.0%, 66.5%, 93.8%, 23.9%)` |
| CSS rgb | `rgb(194, 65, 12)` |
| CSS hsl | `hsl(17, 88%, 40%)` |
| Android ARGB | `#FFC2410C` |
| GLSL | `vec3(0.761, 0.255, 0.047)` |

- **Its name:** the nearest of 32,502 named colours (CSS, the xkcd survey and color-names), by how different they look (CIEDE2000), and its contrast against black and white text.
- **Where it was:** the pixel's place on the desktop and on its monitor, in real pixels. Monitors left of or above the main one have negative desktop coordinates.
- **History** (F9): every pick, searchable by name, code or coordinates. *Copy in ChromaClick's picks* copies ChromaClick's picks in; its file is only read.
- **Harmonies** (F7): complementary, analogous, triadic, split-complementary, tetradic, shades and tints.
- **Colour index** (F8): all the named colours, searchable.
- F12 picks again.

## From a video

In the [player](player.md), I pauses and gives an eyedropper over the picture. It picks the video's own pixel, not the screen's, into the same history.

## Settings

The shortcut (on or off, and which keys), what a pick copies, the loupe's zoom and how much the overlay darkens the screen.

In a terminal: `latheport-cli colour "#C2410C"`, `latheport-cli colour --pick`, `latheport-cli colour --find teal`.
