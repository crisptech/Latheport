# Markdown

Latheport opens Markdown files in a window of their own, looking as GitHub shows them, in the light or dark theme.

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="../screenshots/markdown_dark.png">
    <img src="../screenshots/markdown_light.png" alt="The Markdown window in Side by side: the coloured source of a notes file on the left, the finished page on the right with a note, a task list, a table, a bar chart and Python code coloured by language" width="760">
  </picture>
</p>

Open a file with *Open file…* or *Recent* in the notification area's menu, run `latheport-cli notes.md`, or make Latheport its [default app](settings.md#default-apps). Files: `.md`, `.markdown`, `.mdown`, `.mkd`, `.mkdn`, `.mdwn`.

## Layouts

**View** shows the finished page, **Write** shows the source, and **Side by side** shows both, scrolling together. Ctrl+L goes round them. A file opens in the layout you used last.

## Writing

| Key | What it does |
|---|---|
| Ctrl+B, Ctrl+I | Bold, italic |
| Ctrl+K | Link |
| Ctrl+E | Code |
| Ctrl+F, Ctrl+H | Find, replace |
| Ctrl+Shift+O | Outline of the headings |
| Ctrl+S | Save |
| Alt+Left | Back, after following a link to another file |

- The page shows headings, tables, footnotes, notes and warnings (`> [!NOTE]`), emoji codes, coloured code, maths and pictures from your computer.
- Click a task's box on the page and the source changes with it.
- Paste or drop a picture and it is saved next to the file and linked.

## Saving

- Latheport saves only when you do. The file keeps its encoding and line endings, and a save that fails halfway leaves the old file whole.
- Unsaved changes are kept as a draft every few seconds and offered back if Latheport closed before you saved.
- If another program changes the file, it is reloaded. If you have unsaved changes, you choose: keep yours, load theirs, or compare the two.

*Convert…* in the title bar turns the file into a PDF, a Word file, a web page or anything else Markdown converts to.

## What it never does

- Run anything in the file. Scripts in its HTML are taken out.
- Fetch anything from the web unasked. A picture from the web shows only after you click it.
- Touch another computer's shared folders, unless the file itself was opened from one.

## Speed

Against VS Code 1.133 and its own preview, on the same PC, taking turns, medians of 7 runs. Times are from the double-click to the page on screen.

| | Latheport | VS Code |
| :-- | --: | --: |
| 200 KB file, View | 1.03 s | 2.35 s |
| 1 MB file, View | 1.15 s | 2.76 s |
| 1 MB file, Side by side | 1.12 s | 4.27 s |
| 1 MB file, the program already open, View | 0.63 s | 1.75 s |
| 1 MB file, the program already open, Side by side | 0.71 s | 2.15 s |
| Memory, 1 MB file, View | 213 MB | 1,759 MB |
| Memory, 1 MB file, Side by side | 101 MB | 2,214 MB |

In VS Code, Side by side means opening the file and then pressing F9 for its preview.
