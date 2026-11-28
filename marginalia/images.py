"""Getting pictures from the clipboard or from files ready to place on a page.

Every function returns ``(data, size)``: encoded image bytes that MuPDF can
embed, and the picture's size in pixels.
"""
from __future__ import annotations

import os

from PySide6.QtCore import QBuffer, QByteArray, QIODevice, QMimeData, QSize, Qt
from PySide6.QtGui import QImage, QImageIOHandler, QImageReader

#: Longer pictures are scaled down; 3000 px is 10 inches at 300 dpi.
MAX_SIDE = 3000
#: Above this size a PNG is worth comparing against a JPEG.
_BIG_PNG = 1_500_000
#: Files in these formats are embedded untouched when they are small enough.
_KEEP_AS_IS = {"png", "jpeg", "jpg"}
_KEEP_BYTES = 8 * 1024 * 1024


def _save(img: QImage, fmt: str, quality: int = -1) -> bytes:
    data = QByteArray()
    buf = QBuffer(data)
    buf.open(QIODevice.OpenModeFlag.WriteOnly)
    img.save(buf, fmt, quality)
    buf.close()
    return bytes(data.data())


def _is_opaque(img: QImage) -> bool:
    if not img.hasAlphaChannel():
        return True
    alpha = img.convertToFormat(QImage.Format.Format_Alpha8)
    width, stride = alpha.width(), alpha.bytesPerLine()
    bits = memoryview(alpha.constBits())
    return all(min(bits[y * stride : y * stride + width]) == 255 for y in range(alpha.height()))


def encode(img: QImage) -> tuple[bytes, QSize] | None:
    """Encode a picture for embedding: PNG, or JPEG for large photographs."""
    if img.isNull():
        return None
    if max(img.width(), img.height()) > MAX_SIDE:
        img = img.scaled(
            MAX_SIDE,
            MAX_SIDE,
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
    data = _save(img, "PNG")
    # Screenshots and drawings stay lossless. A photograph is several times
    # smaller as a JPEG, and nobody can tell the difference.
    if len(data) > _BIG_PNG and _is_opaque(img):
        jpeg = _save(img.convertToFormat(QImage.Format.Format_RGB888), "JPG", 90)
        if jpeg and len(jpeg) * 3 < len(data):
            data = jpeg
    return data, img.size()


def is_image_file(path: str) -> bool:
    return os.path.isfile(path) and bool(QImageReader.imageFormat(path))


def from_file(path: str) -> tuple[bytes, QSize] | None:
    reader = QImageReader(path)
    reader.setAutoTransform(True)  # honour the camera's orientation flag
    if not reader.canRead():
        return None
    fmt = bytes(reader.format()).decode().lower()
    size = reader.size()
    upright = reader.transformation() == QImageIOHandler.Transformation.TransformationNone
    if (
        fmt in _KEEP_AS_IS
        and upright
        and size.isValid()
        and max(size.width(), size.height()) <= MAX_SIDE
        and os.path.getsize(path) <= _KEEP_BYTES
    ):
        with open(path, "rb") as fh:
            return fh.read(), size
    return encode(reader.read())


def from_mime(mime: QMimeData | None) -> tuple[bytes, QSize] | None:
    """The picture on the clipboard (or in a drop), if there is one."""
    if mime is None:
        return None
    for url in mime.urls():  # an image file copied in the file manager
        if url.isLocalFile() and is_image_file(url.toLocalFile()):
            return from_file(url.toLocalFile())
    if mime.hasImage():
        img = mime.imageData()
        if isinstance(img, QImage):
            return encode(img)
    return None


def file_filter() -> str:
    patterns = sorted({f"*.{bytes(f).decode().lower()}" for f in QImageReader.supportedImageFormats()})
    return f"Images ({' '.join(patterns)});;All files (*)"
