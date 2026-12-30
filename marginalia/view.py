"""The page view: continuous scrolling, zoom, selection, annotation tools,
pictures and interactive signature placement."""
from __future__ import annotations

import bisect
import math
from collections import OrderedDict

from PySide6.QtCore import QEvent, QPointF, QRect, QRectF, QSize, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import (
    QColor,
    QDesktopServices,
    QGuiApplication,
    QImage,
    QPainter,
    QPainterPath,
    QPalette,
    QPen,
)
from PySide6.QtWidgets import QAbstractScrollArea, QInputDialog, QMenu, QMessageBox

from .document import MOVABLE, RESIZABLE, PdfDocument

MARKUP = ("highlight", "underline", "strikeout")
SHAPES = ("rect", "ellipse", "line", "arrow")
TOOLS = ("select",) + MARKUP + ("note", "text", "ink") + SHAPES + ("redact",)

DEFAULT_COLORS = {
    "highlight": "#ffe14d",
    "underline": "#1f9d55",
    "strikeout": "#e02424",
    "note": "#ffb020",
    "text": "#1a56db",
    "ink": "#1a56db",
    "rect": "#e02424",
    "ellipse": "#e02424",
    "line": "#e02424",
    "arrow": "#e02424",
    "redact": "#000000",
}

_Cur = Qt.CursorShape
_HANDLE_CURSORS = {
    "move": _Cur.SizeAllCursor,
    "tl": _Cur.SizeFDiagCursor,
    "br": _Cur.SizeFDiagCursor,
    "tr": _Cur.SizeBDiagCursor,
    "bl": _Cur.SizeBDiagCursor,
}
MIN_SIDE = 12.0  # points; nothing is resized smaller than this


def pixmap_to_qimage(pix, dpr: float = 1.0) -> QImage:
    fmt = QImage.Format.Format_RGBA8888 if pix.alpha else QImage.Format.Format_RGB888
    img = QImage(pix.samples, pix.width, pix.height, pix.stride, fmt).copy()
    img.setDevicePixelRatio(dpr)
    return img


class PdfView(QAbstractScrollArea):
    pageChanged = Signal(int)
    zoomChanged = Signal(float)
    documentChanged = Signal(int)  # page number, or -1 when anything may have changed
    pagesChanged = Signal()  # pages were removed or brought back
    applyRedactionsRequested = Signal()  # from a redaction mark's context menu
    toolChanged = Signal(str)
    message = Signal(str)

    MARGIN = 16
    GAP = 14
    MIN_ZOOM = 0.1
    MAX_ZOOM = 6.0
    CACHE_BYTES = 320 * 1024 * 1024
    MAX_PAGE_PIXELS = 16_000_000  # larger pages get a sharp tile for the visible part

    def __init__(self, pdf: PdfDocument, colors: dict, style: dict, parent=None):
        super().__init__(parent)
        self.pdf = pdf
        self.colors = colors  # tool name -> QColor, shared with the main window
        self.style = style  # {"width": float, "fontsize": float}, shared too
        self.zoom = 1.0
        self.zoom_mode = "width"
        self.tool = "select"

        self._rects: list[QRectF] = []
        self._tops: list[float] = []
        self._cache: OrderedDict[int, tuple[QImage, float]] = OrderedDict()  # page -> (image, scale)
        self._cache_bytes = 0
        self._tiles: dict[int, tuple[QRectF, QImage, float]] = {}  # page -> (area, image, scale)
        self._render_timer = QTimer(self)
        self._render_timer.setSingleShot(True)
        self._render_timer.setInterval(0)
        self._render_timer.timeout.connect(self._render_next)
        self._page = 0

        self._drag: dict | None = None
        self._pan = None
        # Text selection: {"start": (page, word), "end": (page, word)} plus
        # per-page rectangles and the text, both worked out only when needed.
        self._sel: dict | None = None
        self._anchor: tuple | None = None  # (page, point) where selecting last began
        self._scroll_timer = QTimer(self)  # scrolls while a selection is dragged past the edge
        self._scroll_timer.setInterval(30)
        self._scroll_timer.timeout.connect(self._autoscroll)
        self._selected: tuple[int, int] | None = None  # (page, annotation xref)
        self._pending_sig: dict | None = None  # chosen, waiting for a click
        self._float: dict | None = None  # placed, still adjustable
        self._hover = None

        self._search_text = ""
        self._hits: dict[int, list] = {}
        self._hit: tuple[int, int] | None = None

        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOn)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.viewport().setMouseTracking(True)
        self.verticalScrollBar().setSingleStep(48)
        self.horizontalScrollBar().setSingleStep(48)
        self._relayout()

    # ------------------------------------------------------------- geometry
    def _relayout(self) -> None:
        z = self.zoom
        vp = self.viewport().size()
        widest = max((w for w, _ in self.pdf.sizes), default=1.0) * z
        content_w = max(widest + 2 * self.MARGIN, vp.width())
        y = float(self.MARGIN)
        self._rects, self._tops = [], []
        for w, h in self.pdf.sizes:
            self._rects.append(QRectF((content_w - w * z) / 2, y, w * z, h * z))
            self._tops.append(y)
            y += h * z + self.GAP
        content_h = y - self.GAP + self.MARGIN
        vbar, hbar = self.verticalScrollBar(), self.horizontalScrollBar()
        vbar.setRange(0, max(0, int(content_h - vp.height())))
        vbar.setPageStep(vp.height())
        hbar.setRange(0, max(0, int(content_w - vp.width())))
        hbar.setPageStep(vp.width())

    def _scroll(self) -> QPointF:
        return QPointF(self.horizontalScrollBar().value(), self.verticalScrollBar().value())

    def _index_at(self, content_y: float) -> int:
        return max(0, bisect.bisect_right(self._tops, content_y) - 1)

    def _to_page(self, pos: QPointF, pno: int | None = None, clamp: bool = False):
        """Viewport position -> (page, (x, y) in points), or None off-page."""
        if not self._rects:
            return None
        c = pos + self._scroll()
        if pno is None:
            pno = self._index_at(c.y())
        r = self._rects[pno]
        w, h = self.pdf.sizes[pno]
        x, y = (c.x() - r.left()) / self.zoom, (c.y() - r.top()) / self.zoom
        if clamp:
            return pno, (min(max(x, 0.0), w), min(max(y, 0.0), h))
        if 0 <= x <= w and 0 <= y <= h:
            return pno, (x, y)
        return None

    def _page_rect_to_viewport(self, pno: int, rect) -> QRectF:
        r, z, s = self._rects[pno], self.zoom, self._scroll()
        return QRectF(
            r.left() + rect[0] * z - s.x(),
            r.top() + rect[1] * z - s.y(),
            (rect[2] - rect[0]) * z,
            (rect[3] - rect[1]) * z,
        )

    def current_page(self) -> int:
        if not self._rects:
            return 0
        return self._index_at(self.verticalScrollBar().value() + self.viewport().height() * 0.4)

    def goto_page(self, pno: int) -> None:
        if self._rects:
            pno = min(max(pno, 0), len(self._rects) - 1)
            self.verticalScrollBar().setValue(int(self._tops[pno] - self.MARGIN / 2))

    def ensure_visible(self, pno: int, rect) -> None:
        target = self._page_rect_to_viewport(pno, rect)
        vp = QRectF(self.viewport().rect())
        if vp.contains(target):
            return
        s = self._scroll()
        self.verticalScrollBar().setValue(int(s.y() + target.center().y() - vp.height() * 0.35))
        self.horizontalScrollBar().setValue(int(s.x() + target.center().x() - vp.width() / 2))

    # ----------------------------------------------------------------- zoom
    def set_zoom(self, zoom: float, anchor: QPointF | None = None, mode: str = "custom") -> None:
        zoom = min(max(zoom, self.MIN_ZOOM), self.MAX_ZOOM)
        self.zoom_mode = mode
        if not self._rects:
            self.zoom = zoom
            return
        if anchor is None:
            anchor = QPointF(self.viewport().width() / 2, 0)
        c = anchor + self._scroll()
        pno = self._index_at(c.y())
        r = self._rects[pno]
        px, py = (c.x() - r.left()) / self.zoom, (c.y() - r.top()) / self.zoom
        self.zoom = zoom  # cached images stay on screen, scaled, until re-rendered
        self._relayout()
        r = self._rects[pno]
        self.horizontalScrollBar().setValue(round(r.left() + px * zoom - anchor.x()))
        self.verticalScrollBar().setValue(round(r.top() + py * zoom - anchor.y()))
        self.viewport().update()
        self.zoomChanged.emit(self.zoom)

    def zoom_in(self) -> None:
        self.set_zoom(self.zoom * 1.2)

    def zoom_out(self) -> None:
        self.set_zoom(self.zoom / 1.2)

    def fit_width(self) -> None:
        if not self.pdf.sizes:
            return
        widest = max(w for w, _ in self.pdf.sizes)
        self.set_zoom((self.viewport().width() - 2 * self.MARGIN) / widest, mode="width")

    def fit_page(self) -> None:
        if not self.pdf.sizes:
            return
        pno = self.current_page()
        w, h = self.pdf.sizes[pno]
        vp = self.viewport().size()
        zoom = min((vp.width() - 2 * self.MARGIN) / w, (vp.height() - 2 * self.MARGIN) / h)
        self.set_zoom(zoom, mode="page")
        self.goto_page(pno)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if self.zoom_mode == "width":
            self.fit_width()
        elif self.zoom_mode == "page":
            self.fit_page()
        else:
            self.set_zoom(self.zoom)

    def scrollContentsBy(self, dx: int, dy: int) -> None:
        self.viewport().update()
        self._schedule_render()
        d = self._drag
        if d and d["kind"] == "text":  # the text moved under a held mouse button
            d["moved"] = True
            self._extend_selection(d["pos"])
        page = self.current_page()
        if page != self._page:
            self._page = page
            self.pageChanged.emit(page)

    # ------------------------------------------------------------ rendering
    # Painting never waits for MuPDF. It draws whatever image it has for a
    # page (scaled if the zoom changed since) and a zero-interval timer then
    # renders what is missing, one job per event-loop turn: visible pages
    # first, then the neighbours so that scrolling finds them ready.
    def _full_scale(self) -> float:
        return self.zoom * self.devicePixelRatioF()

    def _base_scale(self, pno: int) -> float:
        w, h = self.pdf.sizes[pno]
        cap = math.sqrt(self.MAX_PAGE_PIXELS / max(1.0, w * h))
        return min(self._full_scale(), cap)

    def _visible_pages(self) -> list[int]:
        if not self._rects:
            return []
        top = self.verticalScrollBar().value()
        bottom = top + self.viewport().height()
        pno, pages = self._index_at(top), []
        while pno < len(self._rects) and self._rects[pno].top() < bottom:
            pages.append(pno)
            pno += 1
        return pages

    def _visible_clip(self, pno: int) -> QRectF:
        """The part of a page inside the viewport, in points."""
        s, vp, r, z = self._scroll(), self.viewport().size(), self._rects[pno], self.zoom
        v = QRectF(s.x(), s.y(), vp.width(), vp.height()).intersected(r)
        return QRectF((v.left() - r.left()) / z, (v.top() - r.top()) / z, v.width() / z, v.height() / z)

    def _base_fresh(self, pno: int) -> bool:
        entry = self._cache.get(pno)
        return entry is not None and abs(entry[1] - self._base_scale(pno)) < 1e-9

    def _needs_tile(self, pno: int) -> bool:
        return self._base_scale(pno) < self._full_scale() - 1e-9

    def _tile_fresh(self, pno: int) -> bool:
        clip = self._visible_clip(pno)
        if clip.width() < 1 or clip.height() < 1:
            return True
        tile = self._tiles.get(pno)
        return (
            tile is not None
            and abs(tile[2] - self._full_scale()) < 1e-9
            and tile[0].contains(clip.adjusted(0.5, 0.5, -0.5, -0.5))
        )

    def _render_base(self, pno: int) -> None:
        scale = self._base_scale(pno)
        img = pixmap_to_qimage(self.pdf.render(pno, scale))
        old = self._cache.pop(pno, None)
        if old is not None:
            self._cache_bytes -= old[0].sizeInBytes()
        self._cache[pno] = (img, scale)
        self._cache_bytes += img.sizeInBytes()
        while self._cache_bytes > self.CACHE_BYTES and len(self._cache) > 1:
            _, (evicted, _scale) = self._cache.popitem(last=False)
            self._cache_bytes -= evicted.sizeInBytes()

    def _render_tile(self, pno: int) -> None:
        clip = self._visible_clip(pno)
        w, h = self.pdf.sizes[pno]
        mx, my = clip.width() * 0.3, clip.height() * 0.3
        clip = clip.adjusted(-mx, -my, mx, my).intersected(QRectF(0, 0, w, h))
        if clip.width() < 1 or clip.height() < 1:
            return
        scale = self._full_scale()
        pix = self.pdf.render(pno, scale, (clip.left(), clip.top(), clip.right(), clip.bottom()))
        area = QRectF(pix.x / scale, pix.y / scale, pix.width / scale, pix.height / scale)
        self._tiles[pno] = (area, pixmap_to_qimage(pix), scale)

    def _schedule_render(self) -> None:
        if not self._render_timer.isActive():
            self._render_timer.start()

    def _render_next(self) -> None:
        if self.pdf.doc.is_closed:
            return
        visible = self._visible_pages()
        if not visible:
            return
        for pno in list(self._tiles):
            if pno not in visible:
                del self._tiles[pno]
        neighbours = [p for p in (visible[-1] + 1, visible[0] - 1) if 0 <= p < len(self._rects)]
        for pno in visible + neighbours:
            if not self._base_fresh(pno):
                self._render_base(pno)
                break
            if pno in visible and self._needs_tile(pno) and not self._tile_fresh(pno):
                self._render_tile(pno)
                break
        else:
            return  # everything is up to date
        self.viewport().update()
        self._render_timer.start()

    def _invalidate(self, pno: int = -1) -> None:
        if pno < 0:  # keep showing the old images until the new ones arrive
            self._cache = OrderedDict((k, (img, -1.0)) for k, (img, _) in self._cache.items())
            self._tiles.clear()
            self._schedule_render()
        else:  # an edit: redraw that page right away so it never flickers
            self._tiles.pop(pno, None)
            self._render_base(pno)
            if pno in self._visible_pages() and self._needs_tile(pno):
                self._render_tile(pno)
        self.viewport().update()

    def _qcolor(self, tool: str) -> QColor:
        return QColor(self.colors.get(tool) or DEFAULT_COLORS.get(tool, "#e02424"))

    def _rgb(self, tool: str) -> tuple:
        c = self._qcolor(tool)
        return (c.redF(), c.greenF(), c.blueF())

    def paintEvent(self, event) -> None:
        p = QPainter(self.viewport())
        palette = self.palette()
        p.fillRect(event.rect(), palette.color(QPalette.ColorRole.Window).darker(112))
        if not self._rects:
            return
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        s = self._scroll()
        p.translate(-s.x(), -s.y())
        top, bottom = s.y(), s.y() + self.viewport().height()
        z = self.zoom
        accent = palette.color(QPalette.ColorRole.Highlight)
        full = self._full_scale()
        stale = False
        pno = self._index_at(top)
        while pno < len(self._rects) and self._rects[pno].top() < bottom:
            r = self._rects[pno]
            p.fillRect(r.translated(0, 2).adjusted(-1, -1, 1, 1), QColor(0, 0, 0, 40))
            p.fillRect(r, QColor("white"))
            entry = self._cache.get(pno)
            if entry is not None:
                self._cache.move_to_end(pno)
                p.drawImage(r, entry[0])
            tile = self._tiles.get(pno)
            if tile is not None and abs(tile[2] - full) < 1e-9:
                c = tile[0]
                p.drawImage(
                    QRectF(r.left() + c.left() * z, r.top() + c.top() * z, c.width() * z, c.height() * z),
                    tile[1],
                )
            if not self._base_fresh(pno) or (self._needs_tile(pno) and not self._tile_fresh(pno)):
                stale = True
            p.save()
            p.translate(r.topLeft())
            p.scale(z, z)
            self._paint_overlays(p, pno, accent)
            p.restore()
            pno += 1
        if stale:
            self._schedule_render()

    def _paint_overlays(self, p: QPainter, pno: int, accent: QColor) -> None:
        p.setPen(Qt.PenStyle.NoPen)
        # search hits
        if self._search_text:
            for i, rect in enumerate(self._page_hits(pno)):
                current = self._hit == (pno, i)
                p.setBrush(QColor(255, 140, 0, 150) if current else QColor(255, 220, 0, 90))
                p.drawRect(QRectF(rect[0], rect[1], rect[2] - rect[0], rect[3] - rect[1]))
        # text selection (or the markup being dragged out)
        if self._sel and self._sel["start"][0] <= pno <= self._sel["end"][0]:
            color = QColor(accent)
            color.setAlpha(90)
            if self._drag and self._drag["kind"] == "text" and self.tool in MARKUP + ("redact",):
                color = self._qcolor(self.tool)
                color.setAlpha(120)
            p.setBrush(color)
            for rect in self._sel_rects(pno):
                p.drawRect(QRectF(rect[0], rect[1], rect[2] - rect[0], rect[3] - rect[1]))
        p.setBrush(Qt.BrushStyle.NoBrush)
        d = self._drag
        if d and d.get("pno") == pno:
            if d["kind"] == "ink" and len(d["pts"]) > 1:
                pen = QPen(self._qcolor("ink"), self.style["width"])
                pen.setCapStyle(Qt.PenCapStyle.RoundCap)
                pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
                p.setPen(pen)
                path = QPainterPath(QPointF(*d["pts"][0]))
                for pt in d["pts"][1:]:
                    path.lineTo(QPointF(*pt))
                p.drawPath(path)
            elif d["kind"] == "shape":
                p.setPen(QPen(self._qcolor(self.tool), self.style["width"]))
                a, b = QPointF(*d["a"]), QPointF(*d["b"])
                if self.tool == "redact":
                    fill = self._qcolor("redact")
                    fill.setAlpha(110)
                    pen = QPen(QColor("#e02424"), 1.2)
                    pen.setCosmetic(True)
                    p.setPen(pen)
                    p.setBrush(fill)
                    p.drawRect(QRectF(a, b).normalized())
                    p.setBrush(Qt.BrushStyle.NoBrush)
                elif self.tool == "rect":
                    p.drawRect(QRectF(a, b).normalized())
                elif self.tool == "ellipse":
                    p.drawEllipse(QRectF(a, b).normalized())
                else:
                    p.drawLine(a, b)
        # selected annotation (following the mouse while it is moved or resized)
        if self._selected and self._selected[0] == pno:
            annot = self._selected_annot()
            if annot:
                rect = QRectF(QPointF(*annot["rect"][:2]), QPointF(*annot["rect"][2:]))
                resizable = annot["type"] in RESIZABLE
                if d and d["kind"] in ("move", "resize"):
                    rect = d["rect"]
                    if d.get("img") is not None and rect != d["rect0"]:
                        p.setOpacity(0.6)
                        p.drawImage(rect, d["img"])
                        p.setOpacity(1.0)
                pen = QPen(accent, 1.5, Qt.PenStyle.DashLine)
                pen.setCosmetic(True)
                p.setPen(pen)
                p.drawRect(rect if resizable else rect.adjusted(-2, -2, 2, 2))
                if resizable:
                    self._paint_handles(p, rect, accent)
        # signature: ghost under the cursor, or placed and adjustable
        if self._pending_sig and self._hover and self._hover[0] == pno:
            p.setOpacity(0.55)
            p.drawImage(self._default_sig_rect(pno, self._hover[1]), self._pending_sig["img"])
            p.setOpacity(1.0)
        f = self._float
        if f and f["pno"] == pno:
            p.drawImage(f["rect"], f["img"])
            pen = QPen(accent, 1.5, Qt.PenStyle.DashLine)
            pen.setCosmetic(True)
            p.setPen(pen)
            p.drawRect(f["rect"])
            self._paint_handles(p, f["rect"], accent)

    def _paint_handles(self, p: QPainter, rect: QRectF, accent: QColor) -> None:
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(accent)
        h = 4.5 / self.zoom
        for corner in (rect.topLeft(), rect.topRight(), rect.bottomLeft(), rect.bottomRight()):
            p.drawRect(QRectF(corner.x() - h, corner.y() - h, 2 * h, 2 * h))
        p.setBrush(Qt.BrushStyle.NoBrush)

    # ---------------------------------------------------------------- tools
    def set_tool(self, tool: str) -> None:
        if tool not in TOOLS:
            tool = "select"
        if tool != "select":
            self.cancel_signature()
            self._select_annot(None)
        if tool != self.tool:
            self.tool = tool
            self.toolChanged.emit(tool)
        self._update_cursor()

    def _update_cursor(self, shape=None) -> None:
        if shape is None:
            if self._pending_sig or self.tool in SHAPES + ("ink", "note", "text", "redact"):
                shape = _Cur.CrossCursor
            elif self.tool in MARKUP:
                shape = _Cur.IBeamCursor
            else:
                shape = _Cur.ArrowCursor
        self.viewport().setCursor(shape)

    def _clear_selection(self) -> None:
        if self._sel:
            self._sel = None
            self.viewport().update()

    def _select_annot(self, sel: tuple[int, int] | None) -> None:
        if sel != self._selected:
            self._selected = sel
            self.viewport().update()

    def _selected_annot(self) -> dict | None:
        if not self._selected:
            return None
        pno, xref = self._selected
        if pno >= self.pdf.page_count:
            return None
        for a in self.pdf.annotations(pno):
            if a["xref"] == xref:
                return a
        return None

    def _selected_rect(self):
        annot = self._selected_annot()
        return annot["rect"] if annot else None

    # ------------------------------------------------- moving and resizing
    def _handle_hit(self, pno: int, rect: QRectF, pos: QPointF) -> str | None:
        """Which part of a rectangle on page *pno* is under viewport *pos*:
        a corner ("tl", "tr", "bl", "br"), the inside ("move") or nothing."""
        r = self._page_rect_to_viewport(pno, (rect.left(), rect.top(), rect.right(), rect.bottom()))
        corners = {
            "tl": r.topLeft(),
            "tr": r.topRight(),
            "bl": r.bottomLeft(),
            "br": r.bottomRight(),
        }
        for name, corner in corners.items():
            if (pos - corner).manhattanLength() <= 12:
                return name
        return "move" if r.contains(pos) else None

    def _moved(self, pno: int, r0: QRectF, dx: float, dy: float) -> QRectF:
        """*r0* shifted by (dx, dy), kept on the page."""
        pw, ph = self.pdf.sizes[pno]
        x = min(max(r0.left() + dx, 0.0), max(0.0, pw - r0.width()))
        y = min(max(r0.top() + dy, 0.0), max(0.0, ph - r0.height()))
        return QRectF(x, y, r0.width(), r0.height())

    def _resized(self, pno: int, r0: QRectF, mode: str, pt) -> QRectF:
        """*r0* with corner *mode* dragged to *pt*: the opposite corner stays
        put, the proportions are kept and the result stays on the page."""
        pw, ph = self.pdf.sizes[pno]
        aspect = r0.width() / max(r0.height(), 1e-6)
        left, top = mode in ("tl", "bl"), mode in ("tl", "tr")
        anchor_x = r0.right() if left else r0.left()
        anchor_y = r0.bottom() if top else r0.top()
        room_x = anchor_x if left else pw - anchor_x
        room_y = anchor_y if top else ph - anchor_y
        width = max(abs(pt[0] - anchor_x), abs(pt[1] - anchor_y) * aspect)
        width = min(width, room_x, room_y * aspect)
        width = max(width, MIN_SIDE, MIN_SIDE * aspect)
        height = width / aspect
        x = anchor_x - width if left else anchor_x
        y = anchor_y - height if top else anchor_y
        return QRectF(x, y, width, height)

    def _snapshot(self, pno: int, rect: QRectF) -> QImage | None:
        """What is currently drawn in *rect*, to preview a move or resize."""
        entry = self._cache.get(pno)
        if entry is None:
            return None
        img = entry[0]
        s = img.width() / max(self.pdf.sizes[pno][0], 1e-6)
        area = QRect(
            int(rect.left() * s), int(rect.top() * s), math.ceil(rect.width() * s), math.ceil(rect.height() * s)
        ).intersected(img.rect())
        return img.copy(area) if not area.isEmpty() else None

    def _begin_annot_drag(self, kind: str, pno: int, annot: dict, pt, mode: str = "move") -> None:
        rect = QRectF(QPointF(*annot["rect"][:2]), QPointF(*annot["rect"][2:]))
        self._drag = {
            "kind": kind,
            "mode": mode,
            "pno": pno,
            "xref": annot["xref"],
            "start": pt,
            "rect0": rect,
            "rect": QRectF(rect),
            "img": self._snapshot(pno, rect) if annot["type"] in RESIZABLE else None,
        }

    # ------------------------------------------------------- text selection
    def _select_range(self, start, end) -> None:
        """Select the text from one (page, word) position to another."""
        sel = {"start": start, "end": end, "rects": {}, "text": None}
        pages = [start[0], end[0]] + list(range(start[0] + 1, end[0]))
        has_text = any(self.pdf.range_rects(start, end, pno) for pno in pages)
        self._sel = sel if has_text else None
        self.viewport().update()

    def _sel_rects(self, pno: int) -> list:
        sel = self._sel
        rects = sel["rects"].get(pno)
        if rects is None:
            rects = sel["rects"][pno] = self.pdf.range_rects(sel["start"], sel["end"], pno)
        return rects

    def selected_text(self) -> str:
        sel = self._sel
        if not sel:
            return ""
        if sel["text"] is None:
            busy = sel["end"][0] - sel["start"][0] > 20  # many pages take a moment
            if busy:
                QGuiApplication.setOverrideCursor(_Cur.WaitCursor)
            try:
                sel["text"] = self.pdf.range_text(sel["start"], sel["end"])
            finally:
                if busy:
                    QGuiApplication.restoreOverrideCursor()
        return sel["text"]

    def select_all(self) -> bool:
        """Select all the text in the document."""
        bounds = self.pdf.text_bounds()
        if bounds is None:
            self.message.emit("This document has no text that can be selected")
            return False
        self.set_tool("select")
        self._select_annot(None)
        self._drag = None
        self._select_range(*bounds)
        self.message.emit("All text selected — Ctrl+C copies it")
        return True

    def _position_at(self, pos: QPointF) -> tuple[int, int]:
        """The (page, word) position a viewport point stands for. Between
        two pages, or beside one, that is the nearest end of the page."""
        c = pos + self._scroll()
        pno = self._index_at(c.y())
        r = self._rects[pno]
        if c.y() > r.bottom():
            return self.pdf.page_end(pno)
        if c.y() < r.top():
            return (pno, 0)
        return self.pdf.word_position(*self._to_page(pos, pno, clamp=True))

    def _extend_selection(self, pos: QPointF) -> None:
        """Select from where the drag began to viewport position *pos*."""
        d = self._drag
        ends = sorted((self.pdf.word_position(d["pno"], d["a"]), self._position_at(pos)))
        self._select_range(*ends)

    def _begin_text_drag(self, pno: int, pt, pos: QPointF, moved: bool = False) -> None:
        self._drag = {"kind": "text", "pno": pno, "a": pt, "press": pos, "pos": pos, "moved": moved}

    def _autoscroll_speed(self, pos: QPointF) -> int:
        """Pixels to scroll per tick while the mouse is held at *pos*: the
        further past the top or bottom edge, the faster."""
        edge, height = 8, self.viewport().height()
        if pos.y() < edge:
            return -min(60, int(5 + (edge - pos.y()) * 0.5))
        if pos.y() > height - edge:
            return min(60, int(5 + (pos.y() - (height - edge)) * 0.5))
        return 0

    def _autoscroll(self) -> None:
        d = self._drag
        speed = self._autoscroll_speed(d["pos"]) if d and d["kind"] == "text" and d["moved"] else 0
        if not speed:
            self._scroll_timer.stop()
            return
        vbar = self.verticalScrollBar()
        vbar.setValue(vbar.value() + speed)  # scrollContentsBy() extends the selection

    def has_selected_annot(self) -> bool:
        return self._selected is not None

    def _edited(self, pno: int) -> None:
        self._invalidate(pno)
        self.documentChanged.emit(pno)

    # ---------------------------------------------------------------- mouse
    def mousePressEvent(self, event) -> None:
        pos = event.position()
        if event.button() == Qt.MouseButton.MiddleButton:
            self._pan = (pos, self._scroll())
            self.viewport().setCursor(_Cur.ClosedHandCursor)
            return
        if event.button() != Qt.MouseButton.LeftButton:
            return
        self.setFocus()
        if self._float:
            mode = self._float_hit(pos)
            if mode:
                self._drag = {
                    "kind": "float",
                    "mode": mode,
                    "pno": self._float["pno"],
                    "start": self._to_page(pos, self._float["pno"], clamp=True)[1],
                    "rect0": QRectF(self._float["rect"]),
                }
            else:
                self.commit_signature()
            return
        hit = self._to_page(pos)
        if self._pending_sig:
            if hit:
                self._place_signature(*hit)
            return
        if self.tool == "select":  # a corner handle of the selected picture
            annot = self._selected_annot()
            if annot and annot["type"] in RESIZABLE:
                pno = self._selected[0]
                rect = QRectF(QPointF(*annot["rect"][:2]), QPointF(*annot["rect"][2:]))
                mode = self._handle_hit(pno, rect, pos)
                if mode and mode != "move":
                    pt = self._to_page(pos, pno, clamp=True)[1]
                    self._begin_annot_drag("resize", pno, annot, pt, mode)
                    return
        shift = bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier)
        if self.tool == "select" and shift and self._anchor and self._anchor[0] < self.pdf.page_count:
            # Shift+click: select from where the last selection began to here,
            # however far the view was scrolled in between.
            self._select_annot(None)
            self._begin_text_drag(*self._anchor, pos, moved=True)
            self._extend_selection(pos)
            return
        if not hit:
            self._clear_selection()
            self._select_annot(None)
            return
        pno, pt = hit
        tool = self.tool
        if tool == "select":
            link = self.pdf.link_at(pno, pt)
            if link:
                self._follow(link)
                return
            annot = self.pdf.annot_at(pno, pt)
            if annot:
                self._clear_selection()
                self._select_annot((pno, annot["xref"]))
                if annot["type"] in MOVABLE:
                    self._begin_annot_drag("move", pno, annot, pt)
                return
            self._select_annot(None)
            self._clear_selection()
            self._anchor = (pno, pt)
            self._begin_text_drag(pno, pt, pos)
        elif tool in MARKUP:
            self._clear_selection()
            self._begin_text_drag(pno, pt, pos)
        elif tool == "redact":
            self._clear_selection()
            if self.pdf.word_at(pno, pt) is not None:  # starting on text: mark the text
                self._begin_text_drag(pno, pt, pos)
            else:  # starting anywhere else: draw a box
                self._drag = {"kind": "shape", "pno": pno, "a": pt, "b": pt}
        elif tool == "ink":
            self._drag = {"kind": "ink", "pno": pno, "pts": [pt]}
        elif tool in SHAPES:
            self._drag = {"kind": "shape", "pno": pno, "a": pt, "b": pt}
        elif tool in ("note", "text"):
            self._drag = {"kind": "click", "pno": pno, "a": pt}

    def mouseMoveEvent(self, event) -> None:
        pos = event.position()
        if self._pan:
            start, scroll = self._pan
            delta = pos - start
            self.horizontalScrollBar().setValue(int(scroll.x() - delta.x()))
            self.verticalScrollBar().setValue(int(scroll.y() - delta.y()))
            return
        d = self._drag
        if not d:
            self._hover_at(pos)
            return
        pno = d["pno"]
        kind = d["kind"]
        if kind == "text":  # may run on to other pages, and scrolls at the edges
            d["pos"] = pos
            if not d["moved"] and (pos - d["press"]).manhattanLength() > 4:
                d["moved"] = True
            if d["moved"]:
                self._extend_selection(pos)
                if self._autoscroll_speed(pos) and not self._scroll_timer.isActive():
                    self._scroll_timer.start()
            self.viewport().update()
            return
        pt = self._to_page(pos, pno, clamp=True)[1]
        if kind == "ink":
            d["pts"].append(pt)
        elif kind == "shape":
            d["b"] = pt
        elif kind == "move":
            d["rect"] = self._moved(pno, d["rect0"], pt[0] - d["start"][0], pt[1] - d["start"][1])
        elif kind == "resize":
            d["rect"] = self._resized(pno, d["rect0"], d["mode"], pt)
        elif kind == "float":
            self._drag_float(d, pt)
        self.viewport().update()

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.MiddleButton and self._pan:
            self._pan = None
            self._update_cursor()
            return
        if event.button() != Qt.MouseButton.LeftButton or not self._drag:
            return
        d, self._drag = self._drag, None
        self._scroll_timer.stop()
        pno, kind = d["pno"], d["kind"]
        if kind == "text":
            if self.tool in MARKUP and self._sel:
                self.markup_selection(self.tool)
            elif self.tool == "redact" and self._sel:
                self.redact_selection()
        elif kind == "ink":
            if len(d["pts"]) > 1:
                self.pdf.add_ink(pno, [d["pts"]], self._rgb("ink"), self.style["width"])
                self._edited(pno)
        elif kind == "shape":
            a, b = d["a"], d["b"]
            if self.tool == "redact":
                if abs(a[0] - b[0]) > 2 and abs(a[1] - b[1]) > 2:
                    box = (min(a[0], b[0]), min(a[1], b[1]), max(a[0], b[0]), max(a[1], b[1]))
                    self._mark_redaction([(pno, [box])], text=False)
            elif abs(a[0] - b[0]) + abs(a[1] - b[1]) > 4:
                self.pdf.add_shape(pno, self.tool, a, b, self._rgb(self.tool), self.style["width"])
                self._edited(pno)
        elif kind == "click":
            self._add_text_at(pno, d["a"])
        elif kind == "move":
            dx, dy = d["rect"].left() - d["rect0"].left(), d["rect"].top() - d["rect0"].top()
            if abs(dx) + abs(dy) > 0.5:
                self.pdf.move_annot(pno, d["xref"], dx, dy)
                self._edited(pno)
        elif kind == "resize":
            r, r0 = d["rect"], d["rect0"]
            if abs(r.width() - r0.width()) + abs(r.height() - r0.height()) > 0.5:
                self.pdf.resize_annot(pno, d["xref"], (r.left(), r.top(), r.right(), r.bottom()))
                self._edited(pno)
        self.viewport().update()

    def mouseDoubleClickEvent(self, event) -> None:
        if event.button() != Qt.MouseButton.LeftButton or self.tool != "select" or self._float:
            return
        hit = self._to_page(event.position())
        if not hit:
            return
        pno, pt = hit
        annot = self.pdf.annot_at(pno, pt)
        if annot:
            self._drag = None
            self._select_annot((pno, annot["xref"]))
            if annot["type"] not in RESIZABLE and annot["type"] != "Redact":  # nothing to edit there
                self.edit_selected_annot()
            return
        index = self.pdf.word_at(pno, pt)
        if index is not None:
            self._drag = None
            self._anchor = (pno, pt)
            self._select_range((pno, index), (pno, index))

    def _hover_at(self, pos: QPointF) -> None:
        hit = self._to_page(pos)
        if self._pending_sig:
            self._hover = hit
            self.viewport().update()
            return
        if self._float:
            self._update_cursor(_HANDLE_CURSORS.get(self._float_hit(pos), _Cur.ArrowCursor))
            return
        if self.tool == "select":
            annot = self._selected_annot()
            if annot and annot["type"] in MOVABLE:
                rect = QRectF(QPointF(*annot["rect"][:2]), QPointF(*annot["rect"][2:]))
                mode = self._handle_hit(self._selected[0], rect, pos)
                if mode and (mode == "move" or annot["type"] in RESIZABLE):
                    self._update_cursor(_HANDLE_CURSORS[mode])
                    return
        if self.tool == "redact" and hit and self.pdf.word_at(*hit) is not None:
            self._update_cursor(_Cur.IBeamCursor)
            return
        if self.tool != "select" or not hit:
            self._update_cursor()
            return
        pno, pt = hit
        if self.pdf.link_at(pno, pt):
            self._update_cursor(_Cur.PointingHandCursor)
        elif self.pdf.annot_at(pno, pt):
            self._update_cursor(_Cur.PointingHandCursor)
        elif self.pdf.word_at(pno, pt) is not None:
            self._update_cursor(_Cur.IBeamCursor)
        else:
            self._update_cursor()

    def wheelEvent(self, event) -> None:
        if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            steps = event.angleDelta().y() / 120.0
            if steps:
                self.set_zoom(self.zoom * (1.1**steps), anchor=event.position())
            event.accept()
            return
        super().wheelEvent(event)

    def viewportEvent(self, event) -> bool:
        # Touchpad pinch-to-zoom (delivered as native gestures on Wayland).
        if event.type() == QEvent.Type.NativeGesture:
            if event.gestureType() == Qt.NativeGestureType.ZoomNativeGesture:
                self.set_zoom(self.zoom * (1.0 + event.value()), anchor=event.position())
                return True
        if event.type() == QEvent.Type.Leave and self._hover:
            self._hover = None
            self.viewport().update()
        return super().viewportEvent(event)

    def keyPressEvent(self, event) -> None:
        key = event.key()
        vbar = self.verticalScrollBar()
        page = int(self.viewport().height() * 0.9)
        if key == Qt.Key.Key_Escape:
            if self._float or self._pending_sig:
                self.cancel_signature()
                self.message.emit("Signature cancelled")
            elif self.tool != "select":
                self.set_tool("select")
            else:
                self._clear_selection()
                self._select_annot(None)
        elif key in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and self._float:
            self.commit_signature()
        elif key in (Qt.Key.Key_Delete, Qt.Key.Key_Backspace) and self._selected:
            self.delete_selected_annot()
        elif key in (Qt.Key.Key_PageDown, Qt.Key.Key_Space):
            vbar.setValue(vbar.value() + page)
        elif key == Qt.Key.Key_PageUp:
            vbar.setValue(vbar.value() - page)
        elif key == Qt.Key.Key_Down:
            vbar.setValue(vbar.value() + vbar.singleStep())
        elif key == Qt.Key.Key_Up:
            vbar.setValue(vbar.value() - vbar.singleStep())
        elif key == Qt.Key.Key_Right:
            self.goto_page(self.current_page() + 1)
        elif key == Qt.Key.Key_Left:
            self.goto_page(self.current_page() - 1)
        elif key == Qt.Key.Key_Home:
            vbar.setValue(0)
        elif key == Qt.Key.Key_End:
            vbar.setValue(vbar.maximum())
        else:
            super().keyPressEvent(event)

    def contextMenuEvent(self, event) -> None:
        if self._float or self._pending_sig:
            return
        hit = self._to_page(QPointF(event.pos()))
        annot = self.pdf.annot_at(*hit) if hit and not self._sel else None
        menu = QMenu(self)
        if annot and annot["type"] == "Redact":
            self._select_annot((hit[0], annot["xref"]))
            menu.addAction("Apply Redactions…", self.applyRedactionsRequested.emit)
            menu.addAction("Remove This Mark", self.delete_selected_annot)
        elif annot:
            self._select_annot((hit[0], annot["xref"]))
            menu.addAction("Edit Note…", self.edit_selected_annot)
            menu.addAction("Delete", self.delete_selected_annot)
        elif self._sel:
            menu.addAction("Copy", self.copy_selection)
            menu.addSeparator()
            menu.addAction("Highlight", lambda: self.markup_selection("highlight"))
            menu.addAction("Underline", lambda: self.markup_selection("underline"))
            menu.addAction("Strikethrough", lambda: self.markup_selection("strikeout"))
            menu.addSeparator()
            menu.addAction("Mark for Redaction", self.redact_selection)
        else:
            return
        menu.exec(event.globalPos())

    # -------------------------------------------------------------- actions
    def copy_selection(self) -> None:
        if self._sel:
            QGuiApplication.clipboard().setText(self.selected_text())
            self.message.emit("Copied to clipboard")

    def _take_selection(self) -> list:
        """The selection as [(page, line rectangles)]; it is cleared."""
        sel, self._sel = self._sel, None
        return self.pdf.range_spans(sel["start"], sel["end"]) if sel else []

    def _edited_pages(self, pages: list) -> None:
        if len(pages) <= 3:
            for pno in pages:
                self._edited(pno)
        else:  # too many to redraw on the spot
            self._invalidate()
            self.documentChanged.emit(-1)

    def markup_selection(self, kind: str) -> None:
        spans = self._take_selection()
        if spans:
            with self.pdf.batch(kind):  # one undo step, however many pages
                for pno, rects in spans:
                    self.pdf.add_markup(pno, kind, rects, self._rgb(kind))
            self._edited_pages([pno for pno, _ in spans])

    # ------------------------------------------------------------ redaction
    def _mark_redaction(self, spans: list, text: bool) -> None:
        with self.pdf.batch("mark for redaction"):
            for pno, rects in spans:
                self.pdf.add_redaction(pno, rects, self._rgb("redact"), text=text)
        self._edited_pages([pno for pno, _ in spans])
        self.message.emit("Marked for redaction — nothing is removed until you choose Apply Redactions")

    def redact_selection(self) -> None:
        """Mark the selected text for redaction."""
        spans = self._take_selection()
        if spans:
            self._mark_redaction(spans, text=True)

    def _content_changed(self) -> None:
        """Text may have gone anywhere in the document."""
        self._selected = self._sel = None
        self._hits, self._hit = {}, None
        self._invalidate()
        self.documentChanged.emit(-1)

    def apply_redactions(self) -> tuple[int, int]:
        """Remove everything under the redaction marks: (marks, pages).
        Raises RedactionError, leaving the document untouched, if it cannot."""
        self.cancel_signature()
        done = self.pdf.apply_redactions()
        if done[0]:
            self._content_changed()
        return done

    def clear_redactions(self) -> int:
        count = self.pdf.clear_redactions()
        if count:
            self._content_changed()
        return count

    def _add_text_at(self, pno: int, pt) -> None:
        if self.tool == "note":
            text, ok = QInputDialog.getMultiLineText(self, "Sticky Note", "Note:")
            if ok and text.strip():
                self.pdf.add_note(pno, pt, text.strip(), self._rgb("note"))
                self._edited(pno)
        else:
            text, ok = QInputDialog.getMultiLineText(self, "Add Text", "Text to place on the page:")
            if ok and text.strip():
                self.pdf.add_freetext(pno, pt, text.rstrip(), self.style["fontsize"], self._rgb("text"))
                self._edited(pno)

    def edit_selected_annot(self) -> None:
        if not self._selected:
            return
        pno, xref = self._selected
        current = next((a for a in self.pdf.annotations(pno) if a["xref"] == xref), None)
        if current is None:
            return
        text, ok = QInputDialog.getMultiLineText(
            self, f"{current['type']} Note", "Note:", current["content"]
        )
        if ok and text != current["content"]:
            self.pdf.set_annot_content(pno, xref, text)
            self._edited(pno)

    def delete_selected_annot(self) -> None:
        if not self._selected:
            return
        pno, xref = self._selected
        self._selected = None
        self.pdf.delete_annot(pno, xref)
        self._edited(pno)

    def goto_annot(self, pno: int, xref: int) -> None:
        self._selected = (pno, xref)
        rect = self._selected_rect()
        if rect:
            self.ensure_visible(pno, rect)
        self.viewport().update()

    def undo(self) -> None:
        count = self.pdf.page_count
        if self.pdf.undo():
            self._after_history(count)

    def redo(self) -> None:
        count = self.pdf.page_count
        if self.pdf.redo():
            self._after_history(count)

    def _after_history(self, count: int) -> None:
        if self.pdf.page_count != count:  # a page deletion was undone or redone
            self._pages_changed()
            return
        self._content_changed()

    # ---------------------------------------------------------------- pages
    def delete_pages(self, pnos) -> bool:
        """Remove pages (0-based numbers); undoable until the next save."""
        count = self.pdf.page_count
        pnos = sorted({p for p in pnos if 0 <= p < count})
        if not pnos:
            return False
        if len(pnos) >= count:
            self.message.emit("A PDF needs at least one page, so not every page can be deleted")
            return False
        self.pdf.delete_pages(pnos)
        self._pages_changed(goto=min(pnos[0], self.pdf.page_count - 1))
        what = f"page {pnos[0] + 1}" if len(pnos) == 1 else f"{len(pnos)} pages"
        self.message.emit(f"Deleted {what} — Undo (Ctrl+Z) brings it back until you save")
        return True

    def _pages_changed(self, goto: int | None = None) -> None:
        """The number of pages changed: forget everything keyed by page number."""
        self.cancel_signature()
        self._drag = self._sel = self._selected = self._hover = self._anchor = None
        self._cache.clear()
        self._cache_bytes = 0
        self._tiles.clear()
        self._hits, self._hit = {}, None
        self._relayout()
        if self.zoom_mode == "width":
            self.fit_width()
        elif self.zoom_mode == "page":
            self.fit_page()
        if goto is not None:
            self.goto_page(goto)
        self._page = self.current_page()
        self._schedule_render()
        self.viewport().update()
        self.pagesChanged.emit()

    # ------------------------------------------------------------- pictures
    def insert_image(self, data: bytes, size: QSize) -> bool:
        """Put a picture on the page in view, selected and ready to adjust."""
        if not self._rects or size.isEmpty():
            return False
        self.cancel_signature()
        self.set_tool("select")
        self._clear_selection()
        pno = self.current_page()
        pw, ph = self.pdf.sizes[pno]
        # Natural size at 96 dpi, but never more than a good part of the page.
        scale = min(72.0 / 96.0, pw * 0.6 / size.width(), ph * 0.5 / size.height())
        w, h = size.width() * scale, size.height() * scale
        clip = self._visible_clip(pno)
        centre = clip.center() if clip.width() > 1 and clip.height() > 1 else QPointF(pw / 2, ph / 2)
        rect = self._moved(pno, QRectF(centre.x() - w / 2, centre.y() - h / 2, w, h), 0.0, 0.0)
        try:
            xref = self.pdf.add_image(pno, (rect.left(), rect.top(), rect.right(), rect.bottom()), data)
        except Exception as exc:
            self.message.emit(f"That picture could not be added ({exc})")
            return False
        self._edited(pno)
        self._select_annot((pno, xref))
        self.message.emit("Drag the picture to move it, drag a corner to resize, Delete removes it")
        return True

    def reload(self) -> None:
        """Call after the document was saved (it is re-read from disk)."""
        self._selected = None
        self._invalidate()
        self.documentChanged.emit(-1)

    def _follow(self, link: dict) -> None:
        if link["page"] >= 0:
            self.goto_page(link["page"])
        elif link["uri"]:
            answer = QMessageBox.question(
                self, "Open Link", f"Open this link in your browser?\n\n{link['uri']}"
            )
            if answer == QMessageBox.StandardButton.Yes:
                QDesktopServices.openUrl(QUrl(link["uri"]))

    # ------------------------------------------------------------ signature
    def begin_signature(self, png: bytes) -> None:
        """Arm signature placement: the next click on a page drops it."""
        img = QImage.fromData(png)
        if img.isNull():
            self.message.emit("That signature image could not be read")
            return
        self.cancel_signature()
        self.set_tool("select")
        self._clear_selection()
        self._select_annot(None)
        self._pending_sig = {"png": png, "img": img}
        self._update_cursor()
        self.message.emit("Click where the signature should go")

    def _default_sig_rect(self, pno: int, pt) -> QRectF:
        img = self._pending_sig["img"]
        pw, ph = self.pdf.sizes[pno]
        width = min(170.0, pw * 0.5)
        height = width * img.height() / max(1, img.width())
        if height > 90.0:
            height = 90.0
            width = height * img.width() / max(1, img.height())
        x = min(max(pt[0] - width / 2, 0.0), pw - width)
        y = min(max(pt[1] - height / 2, 0.0), ph - height)
        return QRectF(x, y, width, height)

    def _place_signature(self, pno: int, pt) -> None:
        rect = self._default_sig_rect(pno, pt)
        self._float = {"pno": pno, "rect": rect, **self._pending_sig}
        self._pending_sig = None
        self._hover = None
        self._update_cursor()
        self.viewport().update()
        self.message.emit("Drag to move, drag a corner to resize — Enter applies, Esc cancels")

    def _float_hit(self, pos: QPointF) -> str | None:
        return self._handle_hit(self._float["pno"], self._float["rect"], pos)

    def _drag_float(self, d: dict, pt) -> None:
        if d["mode"] == "move":
            dx, dy = pt[0] - d["start"][0], pt[1] - d["start"][1]
            self._float["rect"] = self._moved(d["pno"], d["rect0"], dx, dy)
        else:
            self._float["rect"] = self._resized(d["pno"], d["rect0"], d["mode"], pt)

    def commit_signature(self) -> None:
        f, self._float = self._float, None
        if not f:
            return
        r = f["rect"]
        self.pdf.insert_signature(f["pno"], (r.left(), r.top(), r.right(), r.bottom()), f["png"])
        self._update_cursor()
        self._edited(f["pno"])
        self.message.emit("Signature applied — save the document to keep it")

    def cancel_signature(self) -> None:
        if self._float or self._pending_sig:
            self._float = None
            self._pending_sig = None
            self._hover = None
            self._update_cursor()
            self.viewport().update()

    def is_placing_signature(self) -> bool:
        return bool(self._float or self._pending_sig)

    # --------------------------------------------------------------- search
    def _page_hits(self, pno: int) -> list:
        hits = self._hits.get(pno)
        if hits is None:
            hits = self.pdf.search(pno, self._search_text) if self._search_text else []
            self._hits[pno] = hits
        return hits

    def clear_search(self) -> None:
        self._search_text, self._hits, self._hit = "", {}, None
        self.viewport().update()

    def find(self, text: str, forward: bool = True) -> bool:
        """Jump to the next (or previous) match; returns False if none."""
        text = text.strip()
        if text != self._search_text:
            self._search_text, self._hits, self._hit = text, {}, None
        if not text:
            self.viewport().update()
            return False
        count = self.pdf.page_count
        start = self._hit[0] if self._hit else self.current_page()
        step = 1 if forward else -1
        for offset in range(count + 1):
            pno = (start + step * offset) % count
            hits = self._page_hits(pno)
            if not hits:
                continue
            if offset == 0 and self._hit:
                index = self._hit[1] + step
                if not 0 <= index < len(hits):
                    continue
            else:
                index = 0 if forward else len(hits) - 1
            self._hit = (pno, index)
            self.ensure_visible(pno, hits[index])
            self.viewport().update()
            return True
        self._hit = None
        self.viewport().update()
        return False
