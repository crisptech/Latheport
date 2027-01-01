<p align="center"><img src="latheport/assets/icon.png" alt="" width="96"></p>

# Latheport

Play, convert, compress, edit or extract any file. Drop it in, pick a format, done. By Crisp Tech, for Windows.

<p align="center">
  <img src="screenshots/latheport.png" alt="Latheport 2.0.0: the photo editor with a sunset photo, its layers beside it, and how fast files open against VLC" width="840">
</p>

## Get it

Download **`Latheport-<version>-windows.zip`** (80 MB) from the [latest release](https://github.com/crisptech/Latheport/releases/latest), unzip it, and run **`Latheport\Latheport.exe`**. There is no installer. Keep the exe and its `_internal` folder together.

Converting and exporting sound and video needs FFmpeg, a separate free program. Latheport offers to install it the first time you need it (about 200 MB, once).

It needs Windows 10 or 11, 64-bit. There is no download for Mac or Linux yet.

## What it does

- **Converts** pictures, video, sound, documents, spreadsheets, slides, PDFs, ebooks, 3D models, CAD parts, fonts, archives and more, and tells you what a format can't keep. [Converting](docs/converting.md), [every format](docs/formats.md)
- **Plays** video, music, DVDs and Blu-rays, web addresses, internet radio, IPTV lists and network cameras. [Player](docs/player.md)
- **Edits photos** on layers, with Photoshop files in and out. [Photo editor](docs/photo-editor.md)
- **Edits video** on a timeline, with colour, titles, green screen and captions. [Video editor](docs/video-editor.md)
- **Edits sound**, with repairs, effects, a spectrum and a multitrack window. [Sound editor](docs/sound-editor.md)
- **Makes quick changes** while converting: crop, adjust, add text, hide a face, trim, reorder PDF pages. [Quick edits](docs/quick-edits.md)
- **Reads and writes Markdown**, side by side with the finished page. [Markdown](docs/markdown.md)
- **Shows what fills a drive**, and helps you get the space back. [Disk space](docs/disk-space.md)
- **Records your webcam and microphone.** [Camera](docs/camera.md)
- **Picks a colour** from anywhere on the screen, with its name. [Pick a colour](docs/pick-a-colour.md)

The default app, right-click menu, notification area, updates and shortcuts are in [Settings](docs/settings.md).

## Convert a file

Drop files or folders on the window, choose a format and click **Convert**. The most common choice for that file is already picked. The result lands next to the original and never overwrites anything.

In a terminal:

```
latheport-cli photo.heic --to png
latheport-cli archive.rar --extract
latheport-cli report.docx --list
```

More: [command line](docs/command-line.md).

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="screenshots/after_converting_dark.png">
    <img src="screenshots/after_converting_light.png" alt="After converting a two-part GLB model to STL: the status line says the parts were merged, and Details lists what STL couldn't keep and the checks: parts 2 to 1 as noted, triangles and size the same" width="760">
  </picture>
</p>

After every conversion Latheport opens the result and compares it with the original. [What it checks](docs/converting.md#what-latheport-checks)

## Smart tools

Four tools run a model on your computer: background remover, upscaler, text reader (OCR) and speech recognition. Each is downloaded once, after asking, the first time you use it. Your files are never sent anywhere. [Smart tools](docs/smart-tools.md)

## What it can't do

- **Formats:** DWG, Visio 2003-2010 (`.vsd`), Microsoft Works, CorelDRAW and Publisher files aren't read, and `.doc`, `.xls` and `.ppt` are read but not written. [The full list](docs/formats.md#not-supported)
- **Locked files:** protected discs, DRM streams and books, and encrypted archives are refused, never unlocked.
- **HDR:** HDR video is shown in an ordinary screen's colours.

## Uninstall

☰ → *Settings* → *Uninstall Latheport...*, or Windows' **Settings → Apps → Installed apps**. A window lists everything that goes, lets you keep your settings or engines, and checks that nothing is left. What you made with Latheport stays. [Uninstalling](docs/uninstalling.md)

## Help

Questions, a file that won't convert, or an idea: join us on **[Discord](https://discord.gg/dRMRGCG9Fk)** (also under ☰ → *Help and chat on Discord*), or open an issue. Security problems: see [SECURITY.md](SECURITY.md).

What changed: [CHANGELOG.md](CHANGELOG.md). Working on the code: [CONTRIBUTING.md](CONTRIBUTING.md) and [development](docs/development.md).

## Built on

These libraries were written for Latheport and can be used on their own:

| Library | What it does |
|---|---|
| [reelport](https://github.com/crisptech/reelport) | plays sound and video, and draws the editors' picture |
| [officeport](https://github.com/crisptech/officeport) | Office documents, spreadsheets and slides |
| [bookport](https://github.com/crisptech/bookport) | ebooks, markup languages, PostScript and PDF writing |
| [pixport](https://github.com/crisptech/pixport) | camera RAW, HEIC, JPEG XL, EXR and photo editing |
| [meshport](https://github.com/crisptech/meshport) | 3D models and CAD parts |
| [packport](https://github.com/crisptech/packport) | archives and disk images |
| [typeport](https://github.com/crisptech/typeport) | fonts and text |
| [diskport](https://github.com/crisptech/diskport) | looks through drives |
| [puretech-tray](https://github.com/crisptech/puretech-tray) | notification-area icon and notifications |

## License

Latheport's own code is MIT, see [LICENSE](LICENSE). The Windows download also contains other people's libraries, each under its own license, listed in its `licenses` folder. One of them, the x265 HEIC encoder inside pillow-heif, is under the GPL (version 2 or later), so the download as a whole is distributed under the GPL's terms. More: [licenses](docs/development.md#licenses).
