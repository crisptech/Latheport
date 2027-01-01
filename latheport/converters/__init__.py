# Importing a module registers its converters. Engine-free modules come first so
# they win ties against engine-backed routes of equal cost.
# isort: off
from . import (  # noqa: F401
    archives,
    cad,
    comics,
    contacts,
    data,
    writing,  # Markdown, HTML, plain text and Word among each other through bookport
    sheets,  # spreadsheets into each other through officeport
    wordpages,  # Word, OpenDocument text, RTF, Hangul, WordPerfect and plain text to PDF through officeport
    packages,  # .pptm/.potx/.ppsx and .xlsm/.xltx rewritten by officeport
    slides,  # PowerPoint, OpenDocument presentations and drawings, Visio to PDF through officeport
    ebooks,
    email,
    fonts,
    images,
    iwork,  # Pages, Numbers and Keynote as Apple's stored preview
    maps,
    markup,
    media,
    medical,
    models,
    notebooks,
    pdf,
    pictures,
    subtitles,
    smart,  # last: its steps need a smart tool installed
)
# isort: on
