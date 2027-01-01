# Security

Latheport opens files people download from anywhere, so a file that makes it read, write or run something it shouldn't is a security bug. Examples: a file that writes outside the output folder when extracted, pulls other files from the computer into its output, or makes Latheport contact a server.

## What Latheport does about it

- Archives extract only inside their folder: no escaping names, links or device files, nothing overwritten, and a disk-space budget against archive bombs.
- A file may pull in pictures only from its own folder or one level up; an SVG only the pictures carried inside it. Included files and bibliographies (LaTeX, reStructuredText, AsciiDoc, Org, Typst, DocBook, man pages) follow the same rule, and FFmpeg reads local files only.
- Engines are found on PATH or by full path, never in the current folder.
- Compressed pictures and maps (`.svgz`, `.kmz`) are refused past 512 MB unpacked.
- PDF pages are drawn with at most 150 million pixels, however big the page says it is.
- PostScript and EPS run in bookport's own interpreter, which can't open, run, rename or delete files and stops a program that runs too long or nests too deep.
- The open window takes files only from the same Windows account.
- An update is downloaded only when you click *Update now*, only from this repository's releases on GitHub, and kept only if its size and SHA-256 match what GitHub lists. It unpacks only into its own folder beside the app, and a zip with any file outside its `Latheport` folder is refused.
- Watch folders write only into the `Converted` folder inside the watched folder.

## When Latheport uses the network

Your files and facts about you are never sent. Latheport connects only for these:

| What | When |
|---|---|
| The update check: a request for GitHub's latest-release page | once a day from the window, unless you turn it off in Settings |
| Downloads: an update, FFmpeg, a smart tool | after you agree |
| The player: web addresses, streams, internet radio, IPTV channels | when you open or play one. Entries of a list are not fetched until you play them |
| The player: network cameras (RTSP) | when you open one. A password you type is sent to that camera only |
| The Markdown window: a picture from the web | when you click it |

Sites whose certificate Windows doesn't trust are not opened. The update check's answer is shown as a link only if it leads to github.com/crisptech or github.com/puretechteam.

`tests/test_hardening.py` and `tests/test_archive_safety.py` build hostile files in code and check each of these.

## Reporting

Please don't open a public issue. Use **Security → Report a vulnerability** on this repository's GitHub page, which only the maintainers can see. Include the file that triggers it, if you can, and what it makes Latheport do.

You'll get a reply within a week. Fixes ship in a new release, and the changelog credits you unless you'd rather it didn't.

## Supported versions

Only the latest release gets fixes.

FFmpeg, which Latheport can call, is a separate program. Report problems in it to its own project.
