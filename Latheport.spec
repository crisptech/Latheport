# PyInstaller build: pyinstaller Latheport.spec
# Produces dist/Latheport/ with Latheport.exe (the window, and the terminal tool behind
# latheport-cli.exe, which packaging/release.py adds).
import re

from PyInstaller.utils.hooks import collect_data_files, collect_submodules

ICON = "latheport/assets/icon.ico"
SOURCES = ["**/*.c", "**/*.h", "**/*.pyx", "**/*.pxd", "**/*.pyi"]  # build leftovers, never loaded
DATAS = [("latheport/assets", "latheport/assets")]
DATAS += collect_data_files("ezdxf", excludes=SOURCES)  # fonts and templates loaded at runtime
DATAS += collect_data_files("pydicom", excludes=["**/test_files/**", "**/charset_files/**"])
DATAS += collect_data_files("bookport", excludes=SOURCES)  # the fonts its PDFs embed, hyphenation data

BINARIES = []
# The player: reelport.dll beside its Python package (where reelport.dll_path() and quickplay look for it).
# REELPORT_DLL picks a build; otherwise the installed package's own.
import os

import reelport

BINARIES += [(os.environ.get("REELPORT_DLL") or str(reelport.dll_path()), "reelport")]
# The folder that holds the reelport package: an editable install (a development checkout) is found only
# through an import hook, which the build's own module search does not follow.
REELPORT_HOME = os.path.dirname(os.path.dirname(os.path.abspath(reelport.__file__)))
# The notification area's icon (tray.py): puretech-tray, the same way while it is an editable install.
import puretech_tray

TRAY_HOME = os.path.dirname(os.path.dirname(os.path.abspath(puretech_tray.__file__)))
# pixport: Pick a colour's named colours (pixport.colour's names.tsv.gz) are data, and while pixport is an editable
# install its folder goes on the search path the same way
import pixport

PIXPORT_HOME = os.path.dirname(os.path.dirname(os.path.abspath(pixport.__file__)))
DATAS += [(os.path.join(PIXPORT_HOME, "pixport", "colour", "names.tsv.gz"), "pixport/colour")]
# Word pages and workbooks: officeport (Python) measures text with typeport, which loads typeport.dll from beside its
# own package (ctypes, so the build can't see it): the DLL goes into typeport/. Both are editable installs while
# unreleased, so their folders go on the search path the same way.
import officeport
import typeport

OFFICEPORT_HOME = os.path.dirname(os.path.dirname(os.path.abspath(officeport.__file__)))
TYPEPORT_HOME = os.path.dirname(os.path.dirname(os.path.abspath(typeport.__file__)))
BINARIES += [(os.path.join(os.path.dirname(os.path.abspath(typeport.__file__)), "typeport.dll"), "typeport")]

# Disk space (space/): diskport.dll beside its package, the same way
import diskport

DISKPORT_HOME = os.path.dirname(os.path.dirname(os.path.abspath(diskport.__file__)))
BINARIES += [(str(diskport.dll_path()), "diskport")]

MODULES = (collect_submodules("latheport") + collect_submodules("meshport") + collect_submodules("packport")
           + collect_submodules("bookport") + collect_submodules("pixport")  # pixport.raw loads its decoders by name
           + collect_submodules("officeport") + ["typeport", "diskport"]
           + collect_submodules("puretech_tray")  # its toast and shortcut parts load on first use
           + ["pydicom.pixels.decoders", "jpeg_ls", "lz4.frame", "lz4.block", "backports.zstd", "packport.cfb", "vtracer", "brotli"])
# PyMuPDF (AGPL) is only the tests' second opinion on PDFs: Latheport reads them with PDFium.
# unittest stays: pyparsing (under ezdxf) imports it, and without it every DXF conversion failed
EXCLUDES = ["tkinter", "pydoc_data", "test", "pymupdf", "fitz", "pymupdf4llm", "pymupdf_layout",
            "onnxruntime", "matplotlib", "IPython", "pytest"]
# Nothing in Latheport uses these, but other packages import them when a build machine has them
# installed: Beautiful Soup takes lxml (Latheport parses HTML with Python's own parser), and
# scipy brings a second copy of OpenBLAS (~60 MB).
EXCLUDES += ["scipy", "lxml", "openpyxl", "et_xmlfile"]
# Build tools, debuggers and tests that nothing here calls. pygments comes in only for Markdown's
# code highlighting, which no conversion turns on (it does without pygments when it isn't there).
EXCLUDES += ["setuptools", "pkg_resources", "distutils", "pygments", "numpy.f2py", "numpy.testing", "asyncio",
             "pdb", "doctest", "pydoc", "_pyrepl"]

# The window needs QtCore/QtGui/QtWidgets/QtNetwork, QtSvg (SVGs into PDFs and pictures) and the
# qwindows platform plugin. PySide6's hook also ships plugins that drag in Quick/QML (virtual
# keyboard), a PDF reader, image plugins for PDF and SVG, TLS backends with their own OpenSSL,
# and a software OpenGL renderer.
QT_DROP = re.compile(r"""(?ix)
    PySide6[\\/](
        opengl32sw\.dll
      | Qt6(Qml\w*|Quick\w*|Pdf|VirtualKeyboard|OpenGL)\.dll
      | translations[\\/]
      | plugins[\\/](tls|networkinformation|platforminputcontexts|generic|iconengines|styles)[\\/]
      | plugins[\\/]platforms[\\/]q(direct2d|minimal|offscreen)\.dll
      | plugins[\\/]imageformats[\\/]q(pdf|svg|icns|tga|tiff|wbmp)\.dll
    )
    | ^lib(ssl|crypto)-3-x64\.dll$        # OpenSSL copy used only by Qt's TLS plugin
""")


def slim(toc):
    return [entry for entry in toc if not QT_DROP.search(entry[0])]


# latheport-cli.exe isn't built here: it's a small native launcher (packaging/launcher, built by
# release.py) that runs Latheport.exe --cli on its console, so Latheport's code is in the
# download once, not once per program (each PyInstaller exe carries its own copy of it).
# optimize=2 leaves docstrings and asserts out of the code it packs: 15% off the archive inside the exe
gui = Analysis(["packaging/gui_entry.py"], pathex=[".", REELPORT_HOME, TRAY_HOME, PIXPORT_HOME, OFFICEPORT_HOME, TYPEPORT_HOME, DISKPORT_HOME], hiddenimports=MODULES + ["reelport"], datas=DATAS,
               binaries=BINARIES, excludes=EXCLUDES, optimize=2)
gui.binaries, gui.datas = slim(gui.binaries), slim(gui.datas)

gui_exe = EXE(PYZ(gui.pure), gui.scripts, [], exclude_binaries=True, name="Latheport",
              console=False, icon=ICON, upx=False)

COLLECT(gui_exe, gui.binaries, gui.datas, name="Latheport", upx=False)
