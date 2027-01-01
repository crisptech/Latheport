"""Apple Pages, Numbers and Keynote as the preview picture Apple stores in the file (M16 16l).

A modern .pages, .numbers or .key is a zip of Index/*.iwa blocks plus a JPEG of the first page or slide
(preview.jpg; preview-web.jpg and preview-micro.jpg are smaller copies). An older .pages holds
QuickLook/Preview.pdf and QuickLook/Thumbnail.jpg. Nothing here reads the content (Latheport 2.0 reads only the
preview; formats.PREVIEW_ONLY says so for the other outputs). PNG and JPG are the largest stored picture,
or the stored PDF drawn at twice its size; PDF is the stored PDF as it is, or the picture on one page of its own
size."""

import io
import zipfile
import zlib
from pathlib import Path, PurePosixPath

from ..errors import ConversionError
from ..losses import MAJOR, loss
from ..registry import converter
from ..safety import read_capped

IWORK = {"pages", "numbers", "key"}
MEMBER_LIMIT = 48 << 20  # one preview picture or PDF; Apple's are 1 KB to 300 KB
PIXEL_LIMIT = 64_000_000
PICTURE_EXT = {".jpg", ".jpeg", ".png"}
PDF_ZOOM = 2

_ONLY_PREVIEW = loss("Only the preview Apple saved in the file is kept: the first page or slide as a picture, "
                     "with no other pages, no text to select and no cell values", weight=MAJOR)


def _is_preview(name: str) -> bool:
    p = PurePosixPath(name.replace("\\", "/"))
    low = p.name.lower()
    stem, ext = low.rsplit(".", 1) if "." in low else (low, "")
    return f".{ext}" in PICTURE_EXT and stem.startswith(("preview", "thumbnail")) and "__macosx" not in name.lower()


def _is_pdf(name: str) -> bool:
    low = name.replace("\\", "/").lower()
    return low.endswith("quicklook/preview.pdf") or low == "preview.pdf"


def _fail(src: Path, why: str) -> ConversionError:
    return ConversionError(f"{src.name}: {why}")


def _member(zf: zipfile.ZipFile, info: zipfile.ZipInfo, src: Path) -> bytes:
    if info.file_size > MEMBER_LIMIT:
        raise _fail(src, f"its preview ({info.filename}) says it is {info.file_size >> 20} MB, which is too big to "
                         "be a real preview (the file is damaged or made to fill memory)")
    try:
        with zf.open(info) as fin:
            return read_capped(fin, info.filename, MEMBER_LIMIT)
    except ConversionError:
        raise
    except (zipfile.BadZipFile, zlib.error, EOFError, OSError, NotImplementedError, RuntimeError) as exc:
        raise _fail(src, f"its preview ({info.filename}) can't be read ({exc}); the file looks damaged") from None


def _size(data: bytes) -> tuple[int, int] | None:
    from PIL import Image
    try:
        with Image.open(io.BytesIO(data)) as im:
            return im.size
    except Exception:  # noqa: BLE001 - a damaged picture is skipped; another one may be fine
        return None


def find_preview(src: Path) -> tuple[bytes | None, bytes | None]:
    """(picture bytes, PDF bytes) stored in the package: the largest picture, and the PDF if there is one."""
    if src.is_dir():
        raise _fail(src, "this is a package folder, not a single file. Zip the folder (or copy the file as it "
                         "comes from Pages, Numbers or Keynote) and try again")
    try:
        zf = zipfile.ZipFile(src)
    except (zipfile.BadZipFile, OSError) as exc:
        raise _fail(src, f"isn't a readable Apple iWork file ({exc}). It may be damaged or cut short") from None
    with zf:
        infos = zf.infolist()
        if any(i.flag_bits & 1 for i in infos):
            raise _fail(src, "is password-protected; Latheport can't open it. Remove the password in "
                             "Pages, Numbers or Keynote and save a copy")
        pdf = None
        for info in infos:
            if _is_pdf(info.filename):
                pdf = _member(zf, info, src)
                if not pdf.lstrip().startswith(b"%PDF"):
                    pdf = None
                break
        best, area = None, 0
        for info in infos:
            if not _is_preview(info.filename):
                continue
            data = _member(zf, info, src)
            dims = _size(data)
            if dims and dims[0] * dims[1] > area:
                best, area = data, dims[0] * dims[1]
    if best is None and pdf is None:
        raise _fail(src, "has no preview picture inside, so Latheport has nothing to show from it. Open it in "
                         "Pages, Numbers or Keynote and export it from there")
    return best, pdf


def _opened(data: bytes, src: Path):
    from PIL import Image
    try:
        im = Image.open(io.BytesIO(data))
        if im.width * im.height > PIXEL_LIMIT:
            raise _fail(src, "its preview picture is far bigger than a real one (the file is damaged)")
        im.load()
    except ConversionError:
        raise
    except Exception as exc:  # noqa: BLE001 - Pillow raises many kinds for a damaged picture
        raise _fail(src, f"its preview picture is damaged ({exc})") from None
    return im


def _drawn_pdf(pdf: bytes, src: Path):
    from .. import pdfium
    try:
        with pdfium.opened(pdf, src.name) as doc:
            if not len(doc):
                raise _fail(src, "its preview PDF has no pages")
            return pdfium.render(doc[0], PDF_ZOOM)
    except ConversionError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise _fail(src, f"its preview PDF can't be drawn ({exc})") from None


@converter(inputs=IWORK, outputs={"png", "jpg", "pdf"}, cost=2, terminal=True, notes=lambda s, d, o: [_ONLY_PREVIEW])
def iwork_preview(src: Path, dst: Path, src_fmt: str, dst_fmt: str) -> None:
    picture, pdf = find_preview(src)
    if dst_fmt == "pdf":
        if pdf is not None:
            dst.write_bytes(pdf)
            return
        img = _opened(picture, src)
        img.convert("RGB").save(dst, "PDF", resolution=72.0)  # one page, as many points as the picture has pixels
        return
    if pdf is not None:
        img = _drawn_pdf(pdf, src)
    else:
        img = _opened(picture, src)
    if dst_fmt == "png":
        (img if img.mode in ("RGB", "L") else img.convert("RGB")).save(dst, "PNG")
    elif pdf is None and picture[:3] == b"\xff\xd8\xff" and img.mode in ("RGB", "L"):
        dst.write_bytes(picture)  # already a JPEG: as it is, not compressed a second time
    else:
        img.convert("RGB").save(dst, "JPEG", quality=92)
