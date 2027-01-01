# Command line

In the download the program is `latheport-cli.exe`. Installed with pip, it is `latheport`, as written here. `--help` lists every option.

## Converting

```
latheport photo.heic --to png          # writes photo.png next to it
latheport *.wav --to mp3 -o out        # a batch, into a folder
latheport report.docx --list           # what can this become?
latheport clip.mov --to gif --plan     # the route and what it can't keep; converts nothing
latheport project --to 7z              # compress a folder
latheport archive.rar --extract        # unpack
latheport watch Downloads --to pdf     # convert what lands in Downloads, until Ctrl+C
```

- Files are never overwritten.
- `-y` installs missing engines without asking.
- Ctrl+C stops a conversion cleanly.
- After each file, what was lost and what was checked are printed under it.

## Settings

A setting only applies where the conversion takes it. `latheport presets` lists the presets (yours too) and every setting.

```
latheport *.jpg --to webp --preset "Smaller for email and web"
latheport scan.pdf --to png --dpi 300
latheport bracket.step --to stl --detail fine
```

**Pictures**

```
latheport IMG_2041.jpg --to jpg --rotate right --crop 4:5
latheport dusk.jpg --to jpg --adjust brightness=15,warmth=20 --straighten -2.5
latheport receipt.jpg --to pdf --enhance page               # a photo of a page, cleaned up
latheport cake.jpg --to jpg --text "Happy birthday" --watermark "my-site.example"
latheport meme.png --to png --text "top text" --text "bottom text" --text-style meme
latheport street.jpg --to jpg --hide pixelate:40,55,12,8    # how:left,top,width,height in %
latheport product.jpg --to png --background remove          # a smart tool
latheport old-logo.png --to png --upscale 4                 # a smart tool
```

**Video and sound**

```
latheport talk.mp4 --to mp4 --start 1:30 --end 5:00 --target-size 10   # cut it and fit it in 10 MB
latheport talk.mp4 --to mp4 --speed 1.5                     # voices keep their pitch
latheport clip.mp4 --to mp4 --reverse yes --end 0:10
latheport part1.mp4 part2.mp4 --to mp4 --join
latheport walk.mp4 --to mp4 --watermark-image logo.png --watermark-opacity 40
latheport interview.mp3 --to srt --language en              # subtitles of what's said
latheport talk.mp4 --to mp4 --speech-subs burn              # ...or burned into the video
```

**PDF**

```
latheport report.pdf --to pdf --pages 3,1-2,5r              # pages 3, 1, 2 and 5 (turned a quarter right)
latheport a.pdf b.pdf --to pdf --join --compress smaller
latheport book.pdf --to pdf --split 1                       # one PDF for each page
latheport scan.pdf --to pdf --searchable yes
```

## Other commands

```
latheport play film.mkv                # also a folder, a playlist, a disc or a web address
latheport view chair.fbx               # look at a 3D model
latheport notes.md                     # open a Markdown file
latheport engines --install ffmpeg
latheport defaults                     # offer Latheport as a default app (--remove: stop)
latheport colour "#C2410C"             # a colour in nine formats, with its name (--pick, --find teal)
latheport uninstall --dry-run          # what removing Latheport takes out
```

`Latheport.exe` takes `--photo`, `--video`, `--sound` and `--space` with a file or folder, `--tray` to start in the notification area, and `--uninstall`.

## JSON for scripts

`--json` prints only JSON on stdout, one object a line, always UTF-8:

- after converting: route, steps, notes, checks and warnings
- with `--plan`: route, steps, notes, settings and the engines it needs
- with `--list`: every target, its kind, its route and the engines it needs
- for a file that fails: `{"source", "error"}`

The exit code is 0 when everything converted, 1 when something failed and 2 for bad arguments.

## From Python

```python
from latheport import Report, convert

report = Report()
path = convert("photo.heic", "jpg", report=report, options={"quality": 80})
```

`convert` returns the path written and fills in the report. `plan` and `extract` are there too.
