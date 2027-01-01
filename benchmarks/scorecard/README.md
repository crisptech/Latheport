# Scorecard

Scripts that measure Latheport and its libraries against other programs, taking turns on the same files. They need Windows, and most need VLC 3.0.24 or LibreOffice installed beside FFmpeg. Results are JSON files in `results`; `report.py` prints one as tables. Each script's first lines say how to run it.

The numbers in the names are the order in which the parts were written.

| Script | What it measures |
|---|---|
| `corpus.py`, `framenum.py` | make the test videos: a time code or a frame number in every picture |
| `players.py`, `measure.py` | launch to first picture, seek, processor, memory and dropped frames, for each player |
| `m1.py` | how soon the first picture shows |
| `m2.py`, `m3.py` | H.264 on the graphics card, and on the processor |
| `m6.py`, `m6avi.py`, `m6flv.py`, `m6ts.py` | Matroska and WebM, AVI, FLV, and MPEG transport and program streams |
| `m6sound.py`, `m6dsp.py` | sound files; speed with the pitch kept, and the equalizer |
| `m7player.py`, `m7bplayer.py`, `m7baccuracy.py` | the player window, and whether its controls land on the right frame |
| `m7dvisual.py` | the music visualizer |
| `m8tray.py` | the notification-area icon |
| `m10editor.py`, `m10reelport.py`, `m10accuracy.py`, `m10probe.py` | the editor's playing, its frames, and reading a file's facts |
| `m10colours.py`, `m10cross.py`, `m10into.py` | colours between video and pictures |
| `m12.py` | which decoder each player picks for each kind of video |
| `m13.py` | streams from the web |
| `m14.py`, `m14_latheport.py` | DVDs and Blu-rays |
| `m15.py` and the other `m15_*` | cameras, microphones and recording |
| `m16_word.py`, `m16_wordkinds.py`, `m16_docs.py` | Word, OpenDocument and RTF as PDF |
| `m16_sheets.py`, `m16_sheetscore.py`, `m16_sheetreport.py` | spreadsheets into other formats |
| `m16_sheetgen.py`, `m16_sheetpages.py`, `m16_excelpdf.ps1` | spreadsheets as PDF, against Excel's own |
| `m16_slides.py`, `m16_odpwrite.py`, `m16_pptxwrite.py`, `m16_pptx_try.py` | presentations as PDF, `.odp` and `.pptx` |
| `m16_meta.py`, `m16_metafiles.py`, `m16_winapi.py` | Windows metafiles |
| `m16_measure.py`, `m16_routes.py`, `lo_baseline.py` | the conversions LibreOffice used to do |
