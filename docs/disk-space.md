# Disk space

☰ → *Disk space…* shows what takes up a drive or folder. It is also in the notification area's menu, and as `Latheport.exe --space D:\Downloads`.

Pick a drive or *Choose a folder...*. Nothing is changed while it looks: 100,000 files take about a third of a second on our test PC.

## The lists

| List | What it shows |
|---|---|
| *Folders* | what's inside, biggest first; double-click to go in |
| *Biggest files* | the biggest files anywhere under this folder |
| *By kind* | video, pictures, sound, documents, archives, programs, system files, other |
| *Old and large* | files of 10 MB and more, not changed for a year |
| *Duplicates* | files of 1 MB and more that are identical byte for byte |

## The map

Every file is a tile sized by what it takes on the drive and coloured by its kind. Click a tile to pick it in the list, double-click to go in. Click a kind under the map and only that kind keeps its colour.

## Getting space back

- *Move to Recycle Bin...* asks first, saying how many files and how much space. Windows' own folders, program folders, Latheport itself and anything the Recycle Bin can't take are never moved.
- *Make smaller...* opens the picked files in Latheport's window, ready to compress or convert.
- *Show in folder* opens File Explorer on it.

## How sizes are counted

Sizes are what you get back by removing the file.

- A file with several names (a hard link) counts once, and links to other places aren't followed.
- Compressed files count what they take, not what they hold.
- Tiny files kept inside the drive's file table count nothing.
- OneDrive files that are only online count nothing, and looking never downloads them.
