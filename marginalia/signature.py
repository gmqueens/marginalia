"""Signatures: draw, type or import one, and keep them for reuse.

Saved signatures are transparent PNG files in the user's data directory
(``~/.local/share/Marginalia/Marginalia/signatures``), readable only by the owner.
"""
from __future__ import annotations

import os
import time

from PySide6.QtCore import QBuffer, QByteArray, QIODevice, QPointF, QRectF, QSize, QStandardPaths, Qt
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontDatabase,
    QFontMetricsF,
    QIcon,
    QImage,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    qRgb,
)
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFontComboBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

INK_COLORS = {"Black": "#111111", "Blue": "#12327a"}
_SCRIPT_FONTS = ("Z003", "URW Chancery L", "Apple Chancery", "Lucida Handwriting", "Purisa", "Comic Neue")


# ------------------------------------------------------------ image helpers
def to_png(img: QImage) -> bytes:
    data = QByteArray()
    buf = QBuffer(data)
    buf.open(QIODevice.OpenModeFlag.WriteOnly)
    img.save(buf, "PNG")
    buf.close()
    return bytes(data.data())


def trim(img: QImage, pad: int = 6) -> QImage:
    """Crop away fully transparent borders."""
    if img.isNull() or not img.hasAlphaChannel():
        return img
    scale = max(1.0, max(img.width(), img.height()) / 256.0)
    small = img.scaled(
        max(1, round(img.width() / scale)),
        max(1, round(img.height() / scale)),
        Qt.AspectRatioMode.IgnoreAspectRatio,
        Qt.TransformationMode.SmoothTransformation,
    ).convertToFormat(QImage.Format.Format_Alpha8)
    w, h, bpl = small.width(), small.height(), small.bytesPerLine()
    bits = bytes(small.constBits())
    x0, y0, x1, y1 = w, h, -1, -1
    for y in range(h):
        row = bits[y * bpl : y * bpl + w]
        stripped = row.lstrip(b"\x00")
        if not stripped:
            continue
        first = w - len(stripped)
        last = len(row.rstrip(b"\x00")) - 1
        x0, x1 = min(x0, first), max(x1, last)
        y0, y1 = min(y0, y), max(y1, y)
    if x1 < 0:
        return img
    left = max(0, int(x0 * scale) - pad)
    top = max(0, int(y0 * scale) - pad)
    right = min(img.width(), int((x1 + 1) * scale) + pad)
    bottom = min(img.height(), int((y1 + 1) * scale) + pad)
    return img.copy(left, top, right - left, bottom - top)


def white_to_transparent(img: QImage) -> QImage:
    """Turn a scan or photo of a signature on paper into ink on transparency."""
    img = img.convertToFormat(QImage.Format.Format_ARGB32)
    ink = img.convertToFormat(QImage.Format.Format_Grayscale8)
    ink.invertPixels()  # dark ink -> high values
    ink = ink.convertToFormat(QImage.Format.Format_Indexed8)

    def curve(v: int) -> int:  # drop paper texture, make ink solid
        return 0 if v < 45 else 255 if v > 150 else round((v - 45) * 255 / 105)

    ink.setColorTable([qRgb(curve(i), curve(i), curve(i)) for i in range(256)])
    img.setAlphaChannel(ink.convertToFormat(QImage.Format.Format_Grayscale8))
    return img


def render_typed(text: str, family: str, color: QColor) -> QImage:
    font = QFont(family)
    font.setPixelSize(96)
    metrics = QFontMetricsF(font)
    bounds = metrics.boundingRect(text).adjusted(-16, -16, 16, 16)
    img = QImage(
        max(1, int(bounds.width())), max(1, int(bounds.height())), QImage.Format.Format_ARGB32_Premultiplied
    )
    img.fill(Qt.GlobalColor.transparent)
    painter = QPainter(img)
    painter.setRenderHint(QPainter.RenderHint.TextAntialiasing)
    painter.setFont(font)
    painter.setPen(color)
    painter.drawText(QPointF(-bounds.left(), -bounds.top()), text)
    painter.end()
    return trim(img)


# -------------------------------------------------------------------- store
class SignatureStore:
    def __init__(self, folder: str | None = None):
        if folder is None:
            base = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.AppDataLocation)
            folder = os.path.join(base, "signatures")
        self.folder = folder

    def paths(self) -> list[str]:
        if not os.path.isdir(self.folder):
            return []
        return sorted(
            os.path.join(self.folder, f) for f in os.listdir(self.folder) if f.lower().endswith(".png")
        )

    def add(self, png: bytes) -> str:
        os.makedirs(self.folder, mode=0o700, exist_ok=True)
        stamp = time.strftime("%Y%m%d-%H%M%S")
        path = os.path.join(self.folder, f"signature-{stamp}.png")
        n = 1
        while os.path.exists(path):
            n += 1
            path = os.path.join(self.folder, f"signature-{stamp}-{n}.png")
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as fh:
            fh.write(png)
        return path

    def delete(self, path: str) -> None:
        if os.path.dirname(os.path.abspath(path)) == os.path.abspath(self.folder):
            os.remove(path)

    @staticmethod
    def read(path: str) -> bytes:
        with open(path, "rb") as fh:
            return fh.read()

    @staticmethod
    def preview(path: str, size: QSize = QSize(180, 64)) -> QIcon:
        """The signature on a white card, so dark ink shows in dark themes."""
        card = QPixmap(size * 2)
        card.fill(QColor("white"))
        sig = QPixmap(path)
        if not sig.isNull():
            sig = sig.scaled(
                card.size() - QSize(16, 16),
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
            painter = QPainter(card)
            painter.drawPixmap((card.width() - sig.width()) // 2, (card.height() - sig.height()) // 2, sig)
            painter.end()
        card.setDevicePixelRatio(2.0)
        return QIcon(card)


# --------------------------------------------------------------------- pad
class SignaturePad(QWidget):
    """A sheet of paper to sign on with the mouse, touchpad or a stylus."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.strokes: list[list[QPointF]] = []
        self.color = QColor(INK_COLORS["Black"])
        self.pen_width = 2.6
        self.setMinimumSize(560, 220)
        self.setCursor(Qt.CursorShape.CrossCursor)

    def is_empty(self) -> bool:
        return not self.strokes

    def clear(self) -> None:
        self.strokes.clear()
        self.update()

    def undo_stroke(self) -> None:
        if self.strokes:
            self.strokes.pop()
            self.update()

    def set_color(self, color: QColor) -> None:
        self.color = QColor(color)
        self.update()

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.strokes.append([event.position()])
            self.update()

    def mouseMoveEvent(self, event) -> None:
        if event.buttons() & Qt.MouseButton.LeftButton and self.strokes:
            self.strokes[-1].append(event.position())
            self.update()

    @staticmethod
    def _path(points: list[QPointF]) -> QPainterPath:
        path = QPainterPath(points[0])
        if len(points) == 1:
            path.lineTo(points[0] + QPointF(0.01, 0.01))
            return path
        for i in range(1, len(points) - 1):  # smooth through the midpoints
            path.quadTo(points[i], (points[i] + points[i + 1]) / 2)
        path.lineTo(points[-1])
        return path

    def _draw(self, painter: QPainter) -> None:
        pen = QPen(self.color, self.pen_width)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        for stroke in self.strokes:
            painter.drawPath(self._path(stroke))

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor("white"))
        base = self.height() * 0.72
        guide = QPen(QColor(0, 0, 0, 70), 1, Qt.PenStyle.DashLine)
        painter.setPen(guide)
        painter.drawLine(QPointF(24, base), QPointF(self.width() - 24, base))
        painter.drawText(QPointF(26, base - 8), "✕")
        self._draw(painter)

    def to_image(self, scale: float = 3.0) -> QImage:
        bounds = QRectF()
        for stroke in self.strokes:
            bounds = bounds.united(self._path(stroke).boundingRect())
        pad = self.pen_width + 2
        bounds = bounds.adjusted(-pad, -pad, pad, pad)
        img = QImage(
            max(1, int(bounds.width() * scale)),
            max(1, int(bounds.height() * scale)),
            QImage.Format.Format_ARGB32_Premultiplied,
        )
        img.fill(Qt.GlobalColor.transparent)
        painter = QPainter(img)
        painter.scale(scale, scale)
        painter.translate(-bounds.topLeft())
        self._draw(painter)
        painter.end()
        return img


# ------------------------------------------------------------------ dialogs
class CreateSignatureDialog(QDialog):
    """Draw, type or import a signature. ``png`` holds the result."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("New Signature")
        self.png: bytes | None = None
        self._imported: QImage | None = None

        self.tabs = QTabWidget()
        layout = QVBoxLayout(self)
        layout.addWidget(self.tabs)

        # Draw
        draw = QWidget()
        self.pad = SignaturePad()
        clear = QPushButton("Clear")
        clear.clicked.connect(self.pad.clear)
        undo = QPushButton("Undo Stroke")
        undo.clicked.connect(self.pad.undo_stroke)
        row = QHBoxLayout()
        row.addWidget(QLabel("Sign above the line."))
        row.addStretch()
        row.addWidget(undo)
        row.addWidget(clear)
        box = QVBoxLayout(draw)
        box.addWidget(self.pad, 1)
        box.addLayout(row)
        self.tabs.addTab(draw, "Draw")

        # Type
        typed = QWidget()
        self.name_edit = QLineEdit()
        self.name_edit.setPlaceholderText("Your name")
        self.font_box = QFontComboBox()
        families = set(QFontDatabase.families())
        for family in _SCRIPT_FONTS:
            if family in families:
                self.font_box.setCurrentFont(QFont(family))
                break
        self.typed_preview = QLabel()
        self.typed_preview.setMinimumHeight(150)
        self.typed_preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.typed_preview.setStyleSheet("background: white; border: 1px solid palette(mid);")
        self.name_edit.textChanged.connect(self._update_typed)
        self.font_box.currentFontChanged.connect(self._update_typed)
        row = QHBoxLayout()
        row.addWidget(self.name_edit, 2)
        row.addWidget(self.font_box, 1)
        box = QVBoxLayout(typed)
        box.addLayout(row)
        box.addWidget(self.typed_preview, 1)
        self.tabs.addTab(typed, "Type")

        # Image
        image = QWidget()
        choose = QPushButton("Choose Image…")
        choose.clicked.connect(self._choose_image)
        self.transparent_box = QCheckBox("Remove the paper background")
        self.transparent_box.setChecked(True)
        self.transparent_box.toggled.connect(self._update_image)
        self.image_preview = QLabel("Pick a photo or scan of your signature.")
        self.image_preview.setMinimumHeight(170)
        self.image_preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.image_preview.setStyleSheet("background: white; color: #555; border: 1px solid palette(mid);")
        row = QHBoxLayout()
        row.addWidget(choose)
        row.addWidget(self.transparent_box)
        row.addStretch()
        box = QVBoxLayout(image)
        box.addLayout(row)
        box.addWidget(self.image_preview, 1)
        self.tabs.addTab(image, "Image")

        # Ink colour + buttons
        self.color_box = QComboBox()
        self.color_box.addItems(list(INK_COLORS))
        self.color_box.currentTextChanged.connect(self._color_changed)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self._accept)
        buttons.rejected.connect(self.reject)
        row = QHBoxLayout()
        row.addWidget(QLabel("Ink:"))
        row.addWidget(self.color_box)
        row.addStretch()
        row.addWidget(buttons)
        layout.addLayout(row)

    def _ink(self) -> QColor:
        return QColor(INK_COLORS[self.color_box.currentText()])

    def _color_changed(self) -> None:
        self.pad.set_color(self._ink())
        self._update_typed()

    def _typed_image(self) -> QImage | None:
        text = self.name_edit.text().strip()
        if not text:
            return None
        return render_typed(text, self.font_box.currentFont().family(), self._ink())

    def _show(self, label: QLabel, img: QImage | None) -> None:
        if img is None or img.isNull():
            label.setPixmap(QPixmap())
            return
        pix = QPixmap.fromImage(img).scaled(
            label.size() - QSize(24, 24),
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
        label.setPixmap(pix)

    def _update_typed(self) -> None:
        self._show(self.typed_preview, self._typed_image())

    def _image_result(self) -> QImage | None:
        if self._imported is None:
            return None
        img = self._imported
        if self.transparent_box.isChecked():
            img = trim(white_to_transparent(img))
        return img

    def _update_image(self) -> None:
        self._show(self.image_preview, self._image_result())

    def _choose_image(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Choose Signature Image", "", "Images (*.png *.jpg *.jpeg *.bmp *.webp)"
        )
        if not path:
            return
        img = QImage(path)
        if img.isNull():
            QMessageBox.warning(self, "New Signature", "That file could not be read as an image.")
            return
        if img.width() > 1600:
            img = img.scaledToWidth(1600, Qt.TransformationMode.SmoothTransformation)
        self._imported = img
        self._update_image()

    def _accept(self) -> None:
        index = self.tabs.currentIndex()
        if index == 0:
            img = None if self.pad.is_empty() else self.pad.to_image()
        elif index == 1:
            img = self._typed_image()
        else:
            img = self._image_result()
        if img is None or img.isNull():
            QMessageBox.information(self, "New Signature", "There is no signature to save yet.")
            return
        self.png = to_png(img)
        self.accept()


class ManageSignaturesDialog(QDialog):
    """List saved signatures; pick one to place, add new ones, delete old ones."""

    def __init__(self, store: SignatureStore, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Signatures")
        self.store = store
        self.chosen: str | None = None

        self.list = QListWidget()
        self.list.setIconSize(QSize(180, 64))
        self.list.setSpacing(4)
        self.list.itemDoubleClicked.connect(lambda _: self._use())
        new = QPushButton("New…")
        new.clicked.connect(self._new)
        self.delete_button = QPushButton("Delete")
        self.delete_button.clicked.connect(self._delete)
        self.use_button = QPushButton("Place on Page")
        self.use_button.setDefault(True)
        self.use_button.clicked.connect(self._use)
        close = QPushButton("Close")
        close.clicked.connect(self.reject)
        row = QHBoxLayout()
        row.addWidget(new)
        row.addWidget(self.delete_button)
        row.addStretch()
        row.addWidget(close)
        row.addWidget(self.use_button)
        layout = QVBoxLayout(self)
        layout.addWidget(self.list)
        layout.addLayout(row)
        self.resize(420, 380)
        self._refresh()

    def _refresh(self) -> None:
        self.list.clear()
        for i, path in enumerate(self.store.paths(), 1):
            item = QListWidgetItem(self.store.preview(path), f"Signature {i}")
            item.setData(Qt.ItemDataRole.UserRole, path)
            self.list.addItem(item)
        if self.list.count():
            self.list.setCurrentRow(self.list.count() - 1)
        has = self.list.count() > 0
        self.delete_button.setEnabled(has)
        self.use_button.setEnabled(has)

    def _current(self) -> str | None:
        item = self.list.currentItem()
        return item.data(Qt.ItemDataRole.UserRole) if item else None

    def _new(self) -> None:
        dialog = CreateSignatureDialog(self)
        if dialog.exec() == QDialog.DialogCode.Accepted and dialog.png:
            self.store.add(dialog.png)
            self._refresh()

    def _delete(self) -> None:
        path = self._current()
        if not path:
            return
        answer = QMessageBox.question(self, "Signatures", "Delete this saved signature?")
        if answer == QMessageBox.StandardButton.Yes:
            self.store.delete(path)
            self._refresh()

    def _use(self) -> None:
        self.chosen = self._current()
        if self.chosen:
            self.accept()
