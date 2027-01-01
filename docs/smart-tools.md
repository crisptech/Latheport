# Smart tools

Four tools run a model on your computer. Your files are never sent anywhere.

None of them is in the download. Each is downloaded once, the first time it's needed, after asking and showing its size. It is checked against its pinned SHA-256 and kept in Latheport's own folder. ONNX Runtime, which runs them, comes with the first (15 MB).

| Tool | What it does | Download |
|---|---|---|
| Background remover | takes a picture's background out, makes it white or black, or blurs it | 190 MB ([BiRefNet](https://github.com/ZhengPeng7/BiRefNet), MIT) |
| Upscaler | makes pictures 2 or 4 times bigger with sharp edges drawn in | 5 MB ([Real-ESRGAN](https://github.com/xinntao/Real-ESRGAN), BSD-3) |
| Text reader (OCR) | turns a picture's text into a text file, and makes scanned PDFs searchable | 10 MB ([PaddleOCR](https://github.com/PaddlePaddle/PaddleOCR), Apache-2.0) |
| Speech recognition | writes down what's said in sound or video, as subtitles or a transcript | 80 MB ([Whisper](https://github.com/openai/whisper) base, MIT) |

| Tool | In the window | In a terminal |
|---|---|---|
| Background remover | *Background* under *Adjust* in [quick edits](quick-edits.md) | `--background remove` |
| Upscaler | *Upscale* in Options | `--upscale 2` |
| Text reader | convert a picture to txt; *Copy the text in it*; *Make searchable* for PDFs | `--to txt`, `--searchable yes` |
| Speech recognition | convert to srt, vtt, ass or txt; *Subtitles of what's said* | `--subtitles-from speech`, `--speech-subs burn` |

- The text reader knows Latin letters: English, French, German, Spanish and 28 more languages.
- Speech recognition knows 99 languages. It hears which one, or you set *Language* (`--language`).
- They use at most three quarters of the processor's cores.

☰ → *Engines…* lists them, and can install each ahead of time.
