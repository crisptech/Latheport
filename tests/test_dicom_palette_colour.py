"""DICOM pictures that keep their colours in a table (PALETTE COLOR) come out in those colours."""

from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from latheport.errors import ConversionError
from latheport.pipeline import convert

GREEN_AT_5 = (np.zeros(256, np.uint8), np.eye(256, dtype=np.uint8)[5] * 255, np.zeros(256, np.uint8))


def _dicom(path: Path, pixels: np.ndarray, photometric: str, palette=None, entry_bits: int = 16, frames: int = 1) -> Path:
    from pydicom.dataset import FileDataset, FileMetaDataset
    from pydicom.uid import ExplicitVRLittleEndian, generate_uid

    meta = FileMetaDataset()
    meta.TransferSyntaxUID = ExplicitVRLittleEndian
    meta.MediaStorageSOPClassUID = "1.2.840.10008.5.1.4.1.1.7"
    meta.MediaStorageSOPInstanceUID = generate_uid()
    ds = FileDataset(str(path), {}, file_meta=meta, preamble=b"\0" * 128)
    ds.SOPClassUID, ds.SOPInstanceUID = meta.MediaStorageSOPClassUID, meta.MediaStorageSOPInstanceUID
    ds.Modality = "OT"
    samples = 3 if photometric == "RGB" else 1
    ds.Rows, ds.Columns = pixels.shape[-3:-1] if samples == 3 else pixels.shape[-2:]
    ds.SamplesPerPixel, ds.PhotometricInterpretation = samples, photometric
    ds.BitsAllocated = ds.BitsStored = 8
    ds.HighBit, ds.PixelRepresentation = 7, 0
    if samples == 3:
        ds.PlanarConfiguration = 0
    if frames > 1:
        ds.NumberOfFrames = frames
    for name, table in zip(("Red", "Green", "Blue"), palette or ()):
        setattr(ds, f"{name}PaletteColorLookupTableDescriptor", [256, 0, entry_bits])
        values = np.asarray(table, np.uint16) * 257 if entry_bits == 16 else np.asarray(table, np.uint8)
        setattr(ds, f"{name}PaletteColorLookupTableData", values.tobytes())
        ds[f"{name}PaletteColorLookupTableData"].VR = "OW"
    ds.PixelData = pixels.tobytes()
    ds["PixelData"].VR = "OB"
    ds.save_as(str(path), enforce_file_format=True)
    return path


def _indexes() -> np.ndarray:
    pixels = np.full((8, 8), 5, np.uint8)
    pixels[0, 0] = 0
    return pixels


@pytest.mark.parametrize("entry_bits", [16, 8])
def test_a_colour_table_picture_comes_out_in_its_colours(tmp_path, entry_bits):
    src = _dicom(tmp_path / "pal.dcm", _indexes(), "PALETTE COLOR", GREEN_AT_5, entry_bits)

    with Image.open(convert(src, "png", out_dir=tmp_path / "out")) as img:
        rgb = img.convert("RGB")
        assert rgb.getpixel((4, 4)) == (0, 255, 0)
        assert rgb.getpixel((0, 0)) == (0, 0, 0)


def test_every_frame_of_a_colour_table_series_gets_the_table(tmp_path):
    pixels = np.stack([np.full((8, 8), 5, np.uint8), np.zeros((8, 8), np.uint8)])
    src = _dicom(tmp_path / "pal.dcm", pixels, "PALETTE COLOR", GREEN_AT_5, frames=2)

    out = convert(src, "png", out_dir=tmp_path / "out")

    colours = []
    for frame in sorted(out.iterdir()):
        with Image.open(frame) as img:
            colours.append(img.convert("RGB").getpixel((4, 4)))
    assert colours == [(0, 255, 0), (0, 0, 0)]


def test_a_colour_table_picture_without_its_tables_says_so(tmp_path):
    src = _dicom(tmp_path / "pal.dcm", _indexes(), "PALETTE COLOR")

    with pytest.raises(ConversionError, match="colour table"):
        convert(src, "png", out_dir=tmp_path / "out")


def test_control_an_rgb_picture_keeps_its_colour(tmp_path):
    red = np.zeros((8, 8, 3), np.uint8)
    red[..., 0] = 255
    src = _dicom(tmp_path / "rgb.dcm", red, "RGB")

    with Image.open(convert(src, "png", out_dir=tmp_path / "out")) as img:
        assert img.convert("RGB").getpixel((4, 4)) == (255, 0, 0)


def test_control_a_grey_picture_is_still_scaled_for_viewing(tmp_path):
    src = _dicom(tmp_path / "grey.dcm", _indexes(), "MONOCHROME2")

    with Image.open(convert(src, "png", out_dir=tmp_path / "out")) as img:
        grey = img.convert("L")
        assert (grey.getpixel((0, 0)), grey.getpixel((4, 4))) == (0, 255)
