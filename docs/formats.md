# Formats

What Latheport reads and writes. Everything is built in except sound and video, which use FFmpeg, and the four [smart tools](smart-tools.md). Where there is no direct way, Latheport chains steps by itself.

- [Pictures](#pictures)
- [Sound, video and subtitles](#sound-video-and-subtitles)
- [Documents](#documents)
- [Spreadsheets](#spreadsheets)
- [Presentations and drawings](#presentations-and-drawings)
- [PDF](#pdf)
- [Markdown, HTML and markup](#markdown-html-and-markup)
- [Ebooks and comics](#ebooks-and-comics)
- [3D models and CAD](#3d-models-and-cad)
- [Archives and disk images](#archives-and-disk-images)
- [Everything else](#everything-else)
- [Not supported](#not-supported)

## Pictures

| From | To |
|---|---|
| png jpg webp gif bmp tiff ico heic avif jp2 tga qoi dds icns pcx ppm sgi xbm psd cur xpm | each other |
| any picture | svg (traced into vector shapes), txt (its text, read by a smart tool), video |
| svg svgz, PDF-compatible ai | pictures, pdf |
| dng cr2 cr3 nef arw orf rw2 raf (camera RAW), xcf exr hdr jxl | png jpg tiff |
| png jpg tiff | jxl exr hdr |
| eps ps | pdf, pictures, svg, dxf |
| pictures, pdf | eps |
| emf wmf | png svg pdf (text stays text in pdf and svg) |

- RAW comes out at the camera's full size, 16 bits a channel in PNG and TIFF, or 8 if you choose.
- A JPG becomes a JPEG XL about 17% smaller without changing a pixel, and can be turned back into the very same JPG.
- Photos keep their details (camera, date, place) and colour profile in jpg, png, webp, tiff, heic and avif. The picture is turned upright first.
- A file named for the wrong format (a JPEG saved as `.png`) is converted as what it really is, and the report says so.

## Sound, video and subtitles

| | Formats |
|---|---|
| Sound | mp3 wav flac ogg opus m4a m4b aac wma aiff ac3 amr mka caf mp2 au, m4r (iPhone ringtone, first 40 s) |
| Sound, read only | ape dsf dff |
| Video | mp4 mkv webm mov avi wmv flv f4v asf vob m4v mpg ts 3gp ogv |
| Video, read only | mxf rm rmvb 3g2 |
| From video | gif, animated webp, sound, the subtitle track |
| Subtitles | srt vtt ass ssa sbv sub (MicroDVD) ttml dfxp smi, all to each other |
| From sound and video | subtitles or txt of what's said (a smart tool) |

- Cut, fit in a size, even out loudness, or join several into one, also into the same format.
- Colours stay as players show them. A video that doesn't say which colours it uses is read as BT.709 from 1280 pixels wide or 577 lines tall, and as BT.601 below. The new file says which it uses, except in AVI, WMV, ASF and OGV, which can't.

## Documents

| From | To |
|---|---|
| docx docm dotx, odt, rtf | pdf, docx, odt, rtf, txt, html, md |
| doc dot (Word 97-2003) | pdf, docx |
| hwp hwpx (Hangul) | pdf, docx, odt, rtf, txt |
| wpd wp5 w51 (WordPerfect 5.0 and later) | pdf, docx, odt, rtf, txt |
| txt | pdf, docx, odt, rtf, html, md |
| pdf | docx, odt (rebuilt as editable text), txt |
| pages (Apple) | png, jpg, pdf |

- PDFs are laid out as pages with searchable text and the fonts embedded. What isn't laid out yet is named in the report.
- Word, OpenDocument and RTF keep their look between each other: headings, links, lists, tables, pictures, notes, shapes, text boxes and charts.
- To html, md and txt, headings, lists, tables with merged cells, links, pictures and footnotes are kept.
- docm and dotx become docx with every part kept and the macros left out.
- Hangul equations, charts, polygons and curves aren't drawn yet, and HWP 3 and locked files are refused.
- WordPerfect pictures and some rare symbols aren't read yet, and password files are refused.
- Apple's Pages, Numbers and Keynote files give only the first page or slide of the preview saved inside the file.

## Spreadsheets

| From | To |
|---|---|
| xlsx xlsm xltx xlsb xls ods csv dbf | pdf, laid out as Excel prints them |
| xlsx xlsm xltx xlsb csv dbf | ods |
| xlsb ods dbf, xls | xlsx |
| xlsm xltx | xlsx, every part kept, the macros left out |
| xlsm xltx xlsb ods dbf | csv (the first sheet) |
| numbers (Apple) | png, jpg, pdf |

- Kept: values, formulas with their results, formats, merged cells, hidden rows and sheets, frozen panes, names, comments, drop-down lists, filters, protection, conditional formatting, pictures, shapes, charts and the page setup.
- Macros and form controls are left out, and the report says so.

## Presentations and drawings

| From | To |
|---|---|
| pptx pptm potx ppsx ppt pps pot odp | pdf, one page per shown slide |
| pptx pptm potx ppsx ppt pps vsdx odg | odp |
| ppt pps odp odg vsdx | pptx |
| pptm potx ppsx | pptx, every part kept, the macros left out |
| vsdx (Visio), odg | pdf, png, svg |
| key (Apple) | png, jpg, pdf |

- Kept: masters and layouts, theme colours and fonts, shapes, pictures, tables, charts and speaker notes. SmartArt is drawn in PDFs. What isn't drawn or written yet is named in the report.

## PDF

| From | To |
|---|---|
| pdf | pictures (a folder, for several pages), txt, svg, eps, docx, odt, dxf |
| pictures, txt, html, md, xps, oxps | pdf |
| pdf | pdf: choose, order and turn pages, join, split, compress, make scans searchable |

- txt becomes a PDF line by line as it is, in Courier New on Letter pages with 2 cm margins.

## Markdown, HTML and markup

| From | To |
|---|---|
| md, html | each other, docx, odt, rtf, pdf |
| mht mhtml (saved pages) | html, pdf |
| ipynb (Jupyter) | md, html, pdf, docx |
| tex rst org adoc wiki typ dbk man textile | each other, md, html, docx, odt, epub |

- Markdown is read as GitHub reads it: tables, task lists, alerts, footnotes, heading anchors and bare links.
- Equations (TeX, Typst, MathML, Word's) and BibTeX citations come along.
- Saved pages, notebooks and Markdown come out with nothing that runs or loads from the web when opened.
- Markup that refers to pictures comes out as a folder with them.

## Ebooks and comics

| From | To |
|---|---|
| epub mobi azw3 azw fb2 fbz lit pdb lrf htmlz txtz pml pmlz rb tcr snb | each other, pdf, docx, rtf, html, md, txt |
| chm | the same |
| html docx odt rtf md txt pdf | ebooks |
| cbz cbr cb7 cbt | each other, pdf, fixed-layout epub, mobi and azw3 |
| pdf, a folder of pictures | cbz (pdf also cb7 and cbt) |
| djvu | pdf (searchable, with bookmarks), txt, pictures |

- Books locked with DRM are refused, never unlocked.
- Comics keep their pages as they are, in reading order.

## 3D models and CAD

| From | To |
|---|---|
| stl obj ply off glb gltf 3mf dae fbx 3ds usd usdz abc | each other |
| blend | all of them |
| step stp iges igs brep (CAD) | all of them, with *Mesh detail* coarse, normal or fine |
| dxf | svg, pdf, png |
| svg, pdf (vector drawings) | dxf |

- Parts, names, colours and textures are kept where the format can hold them.
- Animation is kept between FBX, glTF, USD and Alembic, and read from 3DS and blend. Skeletons and blend shapes are kept between FBX, glTF and USD, and read from blend.
- **FBX:** binary and ASCII, 2006 onward. **Alembic:** the Ogawa kind (2013 onward). **blend:** Blender 2.8 onward, with modifiers, curves, text and metaballs.
- **CAD to STL** gives closed meshes. A part whose faces don't meet is named in the report.
- **Which way is up:** STL and 3MF are written Z-up, so models stand upright in slicers. The others are Y-up.
- **Size:** STL and 3MF are in millimetres, and glTF, COLLADA, FBX, USD and Alembic name their own units, so a model keeps its real size: a 20 mm part is 0.02 m in a GLB. OBJ, PLY and OFF name no unit, so a 20 mm part is 20 in them.

## Archives and disk images

| | Formats |
|---|---|
| Make, from any file or folder | zip 7z rar tar tar.gz tar.bz2 tar.xz tar.zst tar.lz4 gz bz2 xz zst lz4 br lzma z cpio iso wim |
| Extract | all of those, and cab arj lzh rpm deb ar msi msp xar pkg zipx chm lit, split archives (.001, .r00) |
| Disk images | dmg vhd vhdx vmdk vdi qcow2 img squashfs udf apfs hfs: the files on them, a folder per partition (FAT, NTFS, ext2/3/4, HFS+, APFS) |
| Packages that are zips | jar war ear apk aab ipa xpi crx vsix nupkg whl appx msix |

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="../screenshots/extracting_dark.png">
    <img src="../screenshots/extracting_light.png" alt="Extracting a 100 MB 7z archive: the status line counts the megabytes unpacked so far, and Convert has become Cancel" width="400">
  </picture>
</p>

Extracting is careful with archives from the internet:

- Nothing lands outside the folder, and links are left out.
- Names Windows can't hold are renamed (`a:b` becomes `a_b`, `CON.txt` becomes `_CON.txt`).
- Files never overwrite each other (`a (1).txt`).
- An archive that would fill the disk stops before it does.
- Anything left out is reported.

Password-protected archives, BitLocker, LUKS and encrypted DMGs are refused with a message.

RAR and CBR are written uncompressed in the RAR 4 format every reader opens, because RAR's own compression is proprietary. If WinRAR is installed, Latheport uses it and the archives come out compressed.

## Everything else

| Kind | From | To |
|---|---|---|
| Email | eml, msg (Outlook) | pdf, html, txt, with a list of attachments; scripts and tracking pixels taken out |
| Maps and GPS | gpx kml kmz geojson | each other, csv (one row per point) |
| Contacts and calendars | vcf, ics | csv, json, and back; Google and Outlook CSV exports are understood |
| Medical | DICOM (.dcm or no extension) | png, jpg, tiff and more; several frames to a folder, gif, tiff or pdf; its header to json |
| Data | json jsonl yaml toml xml ini plist csv tsv xlsx sqlite | each other |
| Fonts | ttf otf woff woff2 | each other; ttc collections to their fonts |

When reading CSV as data, Latheport understands Excel's separator line: `sep=;` on the very first line means the columns are separated by semicolons. A single tab character after `sep=` works too. The declaration is skipped, so the next row supplies the column names.

When writing JSON or JSON Lines, NaN and infinite numbers become `null`, with a note naming the fields that changed.

When reading JSON Lines, a malformed record's error names its line in the file (including blank lines) and its column.

## Not supported

**Not read:**

- DWG and Parquet
- Visio 2003-2010 (`.vsd`), Microsoft Works (`.wps`), CorelDRAW (`.cdr`) and Publisher (`.pub`): no description of these formats was ever published
- DICOMs compressed with *JPEG Lossless* (Process 14)

**Read but not written:**

- `.doc`, `.xls` and `.ppt`: choose `.docx`, `.xlsx` or `.pptx`, which every Word, Excel and PowerPoint since 2007 opens
- Office files with macros and templates (docm, dotx, xlsm, potx)
- Apple Pages, Numbers and Keynote, `.blend`, APE and RealMedia
- `.odg` from `.vsdx`: choose PDF, SVG or PNG

A file that is damaged, locked or of a kind Latheport doesn't read is refused with a sentence saying why.
