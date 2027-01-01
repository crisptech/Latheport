# Video editor

Open it with ☰ → *Video editor…*, *Open editors* in the notification area's menu, or `Latheport.exe --video film.mp4`.

It cuts videos, pictures and sound on a timeline with as many tracks as you like. The files you put in are never changed. The graphics card draws everything, so what plays is what is exported.

It needs a graphics card with DirectX 11. FFmpeg writes the exports and reads what Latheport can't.

## Timeline

| Key | What it does |
|---|---|
| J, K, L | Play backwards, stop, play |
| Q, W | Begin or end a clip at the play head |
| Ctrl+K | Cut |
| Shift+Del | Delete and close the gap |
| 1 to 9 | Switch camera, in a sequence of several cameras |
| Ctrl+Shift+M | Show all the cameras at once |

- Drag clips in from Explorer. The tools over the tracks trim, ripple, roll, slip and slide.
- Clips can be grouped or put into a sequence of their own.
- Undo goes back up to 300 steps.

## Picture and colour

- Place, size, turn, crop, opacity, 27 ways of mixing, masks, a green screen, titles and adjustment layers.
- Speed, also backwards and changing as it goes.
- Transitions: drag either end to set how long it runs on that side of the cut.
- Colour: exposure to vibrance, wheels, curves, a single colour range, looks from `.cube` files, and scopes.
- Nearly every number takes keyframes: click the diamond beside it.

HDR video (HDR10, HLG) is shown in an ordinary screen's colours while you edit. The *HDR* preset under *Export…* writes HDR.

## Sound

Levels and pans take keyframes, and *Rack…* on every sound track holds the [sound editor](sound-editor.md)'s effects. *Edit its sound…* on a clip opens that part in the sound editor, and *Use in the video* there puts it back.

## Tools that do the looking

All of these run on your computer.

- *Cut where the scene changes* and *Cut out the silences…*
- *Hold the picture still*
- *Keep something in the frame…*, to make an upright video of a wide one
- *Measure the noise*, under *Noise*
- **Several cameras:** choose the files of one event in the list, right-click and make a sequence of them. They are lined up by their sound.
- **Captions** from a subtitle file or from what is said (a [smart tool](smart-tools.md)). They go out as SRT or WebVTT, or in the picture.

## Projects and other editors

Projects are `.lpvideo` files, plain text anyone can read. Timelines go to and from other editors as Final Cut Pro 7 XML (for Premiere Pro and DaVinci Resolve), OpenTimelineIO and EDL. Latheport says what each of them can't carry.

## Export

*Export…* starts from one of 15 presets. You can then change the kind of file and video, size, frame rate (1 to 240), quality or bitrate, 8 or 10 bits, HDR and the sound. The last settings come back the next time.

| | |
|---|---|
| Video | H.264, HEVC, H.266 (VVC), AV1, VP9, ProRes, DNxHR, FFV1 |
| Pictures | GIF, numbered pictures |
| Sound only | WAV, FLAC, MP3, M4A |

- The graphics card's encoder is used where there is one.
- Tick *Open its folder when it's done* to see the file in Explorer once it is made.

**H.266** makes the smallest files: 44 % smaller than HEVC in our test, at nearly the same quality. It is always 10 bits, and few players, phones and websites play it yet; Latheport does. The processor makes it, so it takes much longer than HEVC on a graphics card. Set it by quality: a high bitrate takes up to three times as long and looks almost the same.
