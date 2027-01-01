# Player

Open a video or song with Latheport (*Open with*, or drop it on the program) and it plays in a window of its own. To make it your default player, see [settings](settings.md#default-apps).

- [Keys](#keys)
- [The window](#the-window)
- [Playlist](#playlist)
- [Subtitles](#subtitles), [chapters, speed and frames](#chapters-speed-and-frames)
- [Discs](#discs)
- [From the web](#from-the-web): links, streams, radio, IPTV
- [Network cameras](#network-cameras)
- [What it plays](#what-it-plays)

## Keys

| Key | What it does |
| --- | --- |
| Space | Play or pause |
| Left, Right | 5 s back or on (Ctrl: 30 s) |
| Up, Down, mouse wheel | Volume |
| M | Mute |
| F, Alt+Enter, double-click | Full screen (Esc leaves it) |
| Home | Back to the start |
| N, P | Next or previous file in the playlist |
| Page Down, Page Up | Next or previous chapter |
| C | Chapter menu |
| V | Subtitles: the next choice (off, the video's own, files beside it) |
| G, H | Subtitles 50 ms sooner or later |
| ], [ | Faster or slower (0.25x to 4x, pitch kept) |
| =, Backspace | Normal speed |
| L | A-B loop: start, end, off |
| . , | One frame on or back (pauses) |
| S | Screenshot of the frame (PNG, the video's own size) |
| I | Pick a colour from the picture (pauses; Esc puts the eyedropper away) |
| Arrows, Enter | In a DVD's menu: pick a button, press it (or click it) |
| T | A DVD's title menu |
| D | A DVD's disc menu |
| Ctrl+L | Playlist |
| Ctrl+M | Mini player (small, always on top) |
| Ctrl+O | Open files |
| Ctrl+Shift+O | Open a folder |
| Ctrl+D | Open a disc (a DVD or Blu-ray folder, an .iso image, a drive) |
| Ctrl+N | Open an address (a link to a video or a song on the web) |
| Ctrl+V | Play the link (or the files) copied |
| Ctrl+S | Save the playlist (M3U8) |

Right-click the picture for everything the player does, each with its key.

## The window

- **The bar** at the bottom has play and pause, the time line, the speed, the chapters, the playlist, the volume, the mini player and full screen. It hides while a video plays and the mouse rests.
- **Convert...** and **Edit...** open the file in the main window.
- **Songs** show their cover, from the file or from a `cover.jpg` or `folder.jpg` beside it. A song without one shows a visualizer: **Bars**, **Levels** or **Off**, picked in the right-click menu or in Settings.
- **Resume:** a file of 3 minutes or more starts where you left it. Home goes back to the start. Nothing is kept for a file left in its last 5%. The places of the last 200 files are kept.
- **Mini player** (Ctrl+M): a small window, always on top, in the corner of the screen.

## Playlist

Open several files, a folder or an M3U or M3U8 playlist and they play one after another. A folder's files play in the order Explorer shows them. Files you drop on the window are added to the end; one on its own plays straight away.

Ctrl+L shows the list. Double-click a file to play it, right-click it to take it out. *Save* writes an M3U8 that names the files relative to itself, so the folder can move.

## Subtitles

A subtitle file beside the video shows when the video opens: one named after it (`film.srt`, `film.en.srt`) or in a `Subs` folder. Without one, the video's own default track does.

- The right-click menu's *Subtitles* lists every track, with *Open a subtitle file...*. V goes to the next one.
- Drop a subtitle file on a playing video to show it.
- G and H move them 50 ms sooner or later, for this video.
- If letters come out wrong, pick another *Text encoding of subtitle files*.

Files: SubRip, ASS, SSA, WebVTT, SAMI, TTML, SBV, SubViewer, MicroDVD, MPL2, Blu-ray `.sup` and VobSub `.idx` with `.sub`. In the video: SRT, ASS, WebVTT, Blu-ray, DVD, DVB and XSUB.

## Chapters, speed and frames

- **Chapters** (MKV, MP4 and discs) are marked on the time line and listed by the chapters button. Page Up more than 1.5 s into a chapter goes back to its start.
- **Speed** goes from 0.25x to 4x with the pitch kept.
- **A-B loop:** press L at the start of a part and again at its end, and it plays over and over. A third L ends it.
- **Screenshots** (S) go to your Pictures folder, named after the file and the time (`film 00-01-02.033.png`).

## Discs

*Open disc…* (Ctrl+D) takes a DVD or Blu-ray folder or a disc drive. *Open files…* takes an `.iso` image. Dropping one on the player works too.

- **DVD:** starts as the disc does, with its menus. The arrows and Enter (or the mouse) press buttons. The right-click menu has *Title menu*, *Disc menu*, *Resume* and *Titles*.
- **Blu-ray:** the main film plays, and the disc's other titles fill the playlist, longest first. Blu-ray menus are not shown.
- **Protected discs** are refused.

Discs were checked from images and folders, not yet with a real drive. Discs can't be converted.

## From the web

Ctrl+N opens an address. You can also paste one with Ctrl+V or drag a link from your browser onto the window.

Only the address is sent, with Latheport's name and version: no cookies and nothing about you. A site whose certificate Windows doesn't trust is never opened. When an address can't be played, the window says why.

- **Videos and songs** start while the rest is still coming. A dropped connection is picked up again.
- **Streams** (HLS `.m3u8` and DASH `.mpd`) change the picture quality with your connection. The right-click menu names the one playing. Streams locked with DRM are refused.
- **Live streams** show *Live* where the length goes, and the time line is the part the stream still keeps.
- **Internet radio** plays from a station's address or a list (`.pls`, `.asx`, `.xspf`, `.m3u`), in MP3, AAC, Ogg Vorbis, Opus or FLAC. The song playing shows as the title.
- **IPTV lists** (M3U with channel groups) open with the channels sorted into their groups. Type in *Filter channels* to find one. N and P switch channels.

About IPTV lists:

- Nothing in a list is fetched until you play it. Channel logos and programme guides are never downloaded.
- Channels over HTTP, HLS, DASH, RTSP and UDP to a local address play. Multicast doesn't yet.
- A channel that doesn't answer is marked *no answer*, and the next one isn't started for you.
- A list from the web can't name files on your PC or on a network share.

## Network cameras

An IP camera's `rtsp://` address plays like any other link: H.264 or HEVC pictures with AAC, Opus or G.711 sound, about 0.6 s behind the camera.

- If the camera asks for a password, a box asks you for it. It is kept only while the player is open, never saved.
- Some cameras take only a password sent readable on the network. That one is sent only after you tick the box that says so.
- When a camera stops answering, the player tries again on its own, 6 times over about 15 seconds.
- Secure cameras (`rtsps://`) and multicast aren't supported yet.

For the webcam on your PC, see [camera](camera.md).

## What it plays

| | Formats |
|---|---|
| Video files | MP4, MOV, MKV, WebM, AVI, TS, M2TS, MPG, VOB, FLV |
| Sound files | MP3, M4A, AAC, FLAC, WAV, Ogg, Opus, MKA, AC3, DTS |
| With FFmpeg | WMV, ASF, DV, OGV, 3GP, DivX, MXF, WMA, AIFF, WavPack, and Xvid or DNxHR inside other files |

- The graphics card decodes the picture where it can. Latheport's own decoders or FFmpeg take over where it can't.
- Interlaced DVDs and TV recordings are shown at 50 or 60 pictures a second.
- Without FFmpeg, a file that needs it says so and offers to install it. If only the sound needs it, the video plays anyway.
