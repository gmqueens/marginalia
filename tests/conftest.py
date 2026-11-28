import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pymupdf
import pytest
from PySide6.QtCore import QCoreApplication, QStandardPaths
from PySide6.QtWidgets import QApplication

TEXT = [
    "Marginalia test document",
    "The quick brown fox jumps over the lazy dog.",
    "Signatures go at the bottom of this page.",
]


@pytest.fixture(scope="session")
def qapp():
    QStandardPaths.setTestModeEnabled(True)  # keep real settings and signatures untouched
    QCoreApplication.setOrganizationName("MarginaliaTest")
    QCoreApplication.setApplicationName("MarginaliaTest")
    app = QApplication.instance() or QApplication([])
    yield app


@pytest.fixture
def pdf_path(tmp_path):
    doc = pymupdf.open()
    for n in range(3):
        page = doc.new_page()
        page.insert_text((72, 90), f"Page {n + 1}", fontsize=20)
        for i, line in enumerate(TEXT):
            page.insert_text((72, 140 + i * 28), line, fontsize=13)
    doc.set_toc([[1, "First", 1], [1, "Second", 2], [2, "Second, part two", 3]])
    path = tmp_path / "sample.pdf"
    doc.save(path)
    doc.close()
    return str(path)


@pytest.fixture
def signature_png():
    pix = pymupdf.Pixmap(pymupdf.csRGB, (0, 0, 240, 80), 1)
    pix.clear_with(0)
    for x in range(20, 220):
        for dy in range(4):
            pix.set_pixel(x, 40 + dy, (10, 30, 120, 255))
    return pix.tobytes("png")


@pytest.fixture
def picture(qapp):
    """A 200x100 picture: a red block on a transparent background."""
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QColor, QImage, QPainter

    img = QImage(200, 100, QImage.Format.Format_ARGB32)
    img.fill(Qt.GlobalColor.transparent)
    painter = QPainter(img)
    painter.fillRect(50, 20, 100, 60, QColor("red"))
    painter.end()
    return img
