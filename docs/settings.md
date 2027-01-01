# Settings

☰ → *Settings* has everything in one window. Each setting takes effect as you change it.

- [Right-click menu](#right-click-menu)
- [Default apps](#default-apps)
- [Notification area](#notification-area)
- [Start menu](#start-menu)
- [Updates](#updates)
- [Keyboard, text size and contrast](#keyboard-text-size-and-contrast)
- [Back to the default](#back-to-the-default)

## Right-click menu

Tick *“Open with Latheport” in the right-click menu*. Explorer then shows:

- **Open with Latheport** on files and folders: they open in the window, ready to convert.
- **Extract with Latheport** on archives, which unpacks straight away. Several archives are extracted as one batch.
- **View with Latheport** on 3D models and CAD parts.

On Windows 11 it's under *Show more options*.

If Windows asks *Do you want to open this file?* when you extract a downloaded archive, another program has registered itself for that kind of archive without marking it safe to open; the *Type* line names it. Click *Open*, or tick *Unblock* in the file's Properties first to skip the question.

## Default apps

*Make Latheport a default app...* offers Latheport to Windows as a player for videos and music and for Markdown files, then opens Windows' Default apps page. Windows leaves the choice to you.

To pick it for a kind of file, right-click one, choose *Open with* → *Choose another app*, pick **Latheport** and click **Always**. *Remove from Default apps* takes it all out again and leaves every app you chose as it was.

| | Kinds |
|---|---|
| Video and music (42) | MP4, M4V, MOV, MKV, WebM, AVI, TS, MTS, M2TS, MPG, MPEG, VOB, FLV, F4V, OGV, WMV, ASF, DV, 3GP, 3G2, DivX, MXF, MP3, MP2, MPA, M4A, M4B, AAC, FLAC, WAV, Ogg, OGA, Opus, MKA, AC3, EAC3, EC3, DTS, WMA, AIFF, AIF, WavPack |
| Markdown (6) | MD, MARKDOWN, MDOWN, MKD, MKDN, MDWN |

It is set for your Windows account only, with no administrator rights. In a terminal: `latheport-cli defaults` and `latheport-cli defaults --remove`.

## Notification area

The first time you close the window, Latheport asks whether to keep it by the clock. Kept there, closing the window only hides it, and [watched folders](converting.md#watch-folders) go on converting.

Right-click the icon for *Open file...*, the last 10 files, the player's controls while something plays, *Open editors*, *Pick a colour*, *Disk space...*, *Settings...* and *Quit Latheport*.

*Start with Windows* starts Latheport there, with no window, when you sign in.

## Start menu

Tick *A shortcut in the Start menu*, then type "Latheport" in Start. If you move Latheport to another folder, the shortcut, the right-click menu and Default apps follow it the next time you open it there.

Windows shows notifications with buttons only for programs with a Start menu shortcut. Without one, notifications are plain.

## Updates

Once a day the window asks GitHub whether a newer Latheport is out. Nothing is downloaded without your click, and nothing about you or your files is sent.

1. **Update now** downloads it, checks it against the SHA-256 GitHub lists and unpacks it next to your copy.
2. **Restart to update** opens the new version in the same folder.

Your old copy is kept until the new one has opened, and comes back by itself if it doesn't. *Not now* hides that version for good, *Later* keeps a downloaded update for the next restart.

Turn it off with *Check for updates once a day*. *Check for updates* in the notification area's menu asks right away. **Update now** came in 1.5: from 1.4 or earlier, download the zip yourself once.

## Keyboard, text size and contrast

- In every window Tab moves between the buttons, and a ring shows where you are.
- Latheport follows *Text size* and *Contrast themes* from Windows' Settings → Accessibility. Open Latheport again after changing the text size.
- While a video plays or a camera records, the screen stays on. While files convert or export, the PC doesn't go to sleep by itself.

## Back to the default

Right-click any slider, number, list, tick box, colour or curve, in any window, and choose *Reset to …*. The menu says what the default is, and in the editors Undo takes it back. The menu key does the same.
