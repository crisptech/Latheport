from codecs import BOM_UTF32_BE, BOM_UTF32_LE

from latheport.textfile import read_text


def test_read_utf32_files_with_bom(tmp_path):
    path = tmp_path / "names.csv"
    text = "name,city\n🌍,Zürich\n"
    for bom, encoding in [(BOM_UTF32_LE, "utf-32-le"), (BOM_UTF32_BE, "utf-32-be")]:
        path.write_bytes(bom + text.encode(encoding))
        assert read_text(path) == text
