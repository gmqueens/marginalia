"""Sidebar: page thumbnails, document outline and the list of comments."""
from __future__ import annotations

from collections import deque

from PySide6.QtCore import QSize, Qt, QTimer
from PySide6.QtGui import QColor, QIcon, QPixmap
from PySide6.QtWidgets import QListView, QListWidget, QListWidgetItem, QTabWidget, QTreeWidget, QTreeWidgetItem

from .view import PdfView, pixmap_to_qimage

THUMB_WIDTH = 132

# PDF annotation type -> the name the toolbar uses for it
KIND_NAMES = {
    "Text": "Sticky note",
    "FreeText": "Text",
    "StrikeOut": "Strikethrough",
    "Square": "Rectangle",
    "Circle": "Ellipse",
    "Ink": "Drawing",
}


class Sidebar(QTabWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.view: PdfView | None = None
        self._queue: deque[int] = deque()
        self._annots: dict[int, list] | None = None  # None = not scanned yet

        self.thumbs = QListWidget()
        self.thumbs.setViewMode(QListView.ViewMode.IconMode)
        self.thumbs.setMovement(QListView.Movement.Static)
        self.thumbs.setResizeMode(QListView.ResizeMode.Adjust)
        self.thumbs.setSpacing(10)
        self.thumbs.setIconSize(QSize(THUMB_WIDTH, int(THUMB_WIDTH * 1.42)))
        self.thumbs.currentRowChanged.connect(self._thumb_chosen)

        self.outline = QTreeWidget()
        self.outline.setHeaderHidden(True)
        self.outline.itemClicked.connect(self._outline_chosen)

        self.comments = QListWidget()
        self.comments.setWordWrap(True)
        self.comments.setAlternatingRowColors(True)
        self.comments.setSpacing(3)
        self.comments.itemClicked.connect(self._comment_chosen)

        self.addTab(self.thumbs, "Pages")
        self.addTab(self.outline, "Outline")
        self.addTab(self.comments, "Comments")
        self.currentChanged.connect(self._tab_changed)

        self._timer = QTimer(self)
        self._timer.setInterval(5)
        self._timer.timeout.connect(self._render_some)
        self.setMinimumWidth(190)

    # ----------------------------------------------------------------- view
    def set_view(self, view: PdfView | None) -> None:
        self.view = view
        self._timer.stop()
        self._queue.clear()
        self._annots = None
        self.thumbs.blockSignals(True)
        self.thumbs.clear()
        self.outline.clear()
        self.comments.clear()
        if view is not None:
            blank = QPixmap(THUMB_WIDTH, int(THUMB_WIDTH * 1.42))
            blank.fill(QColor("white"))
            placeholder = QIcon(blank)
            for pno in range(view.pdf.page_count):
                item = QListWidgetItem(placeholder, str(pno + 1))
                item.setTextAlignment(Qt.AlignmentFlag.AlignHCenter)
                self.thumbs.addItem(item)
            self.thumbs.setCurrentRow(view.current_page())
            self._queue.extend(range(view.pdf.page_count))
            self._timer.start()
            self._build_outline()
            if self.currentWidget() is self.comments:
                self._build_comments()
        self.thumbs.blockSignals(False)

    def refresh(self, pno: int) -> None:
        """A page changed (or everything, when *pno* is negative)."""
        if self.view is None:
            return
        if pno < 0:
            self._queue.clear()
            self._queue.extend(range(self.view.pdf.page_count))
            self._annots = None
        else:
            self._queue.appendleft(pno)
            if self._annots is not None:
                self._annots[pno] = self.view.pdf.annotations(pno)
        self._timer.start()
        if self.currentWidget() is self.comments:
            self._build_comments()

    def set_current_page(self, pno: int) -> None:
        self.thumbs.blockSignals(True)
        self.thumbs.setCurrentRow(pno)
        self.thumbs.blockSignals(False)

    # ----------------------------------------------------------- thumbnails
    def _render_some(self) -> None:
        if self.view is None or not self._queue:
            self._timer.stop()
            return
        pdf = self.view.pdf
        dpr = self.devicePixelRatioF()
        for _ in range(2):
            if not self._queue:
                break
            pno = self._queue.popleft()
            item = self.thumbs.item(pno)
            if item is None:
                continue
            width = pdf.sizes[pno][0] or 1.0
            img = pixmap_to_qimage(pdf.render(pno, THUMB_WIDTH * dpr / width), dpr)
            item.setIcon(QIcon(QPixmap.fromImage(img)))

    def _thumb_chosen(self, row: int) -> None:
        if self.view is not None and row >= 0:
            self.view.goto_page(row)

    # -------------------------------------------------------------- outline
    def _build_outline(self) -> None:
        parents: dict[int, QTreeWidgetItem] = {}
        for level, title, page, *_ in self.view.pdf.toc():
            item = QTreeWidgetItem([title])
            item.setData(0, Qt.ItemDataRole.UserRole, page - 1)
            parent = parents.get(level - 1)
            if parent is not None:
                parent.addChild(item)
            else:
                self.outline.addTopLevelItem(item)
            parents[level] = item
        self.setTabEnabled(1, self.outline.topLevelItemCount() > 0)

    def _outline_chosen(self, item: QTreeWidgetItem) -> None:
        page = item.data(0, Qt.ItemDataRole.UserRole)
        if self.view is not None and page is not None and page >= 0:
            self.view.goto_page(page)

    # ------------------------------------------------------------- comments
    def _tab_changed(self) -> None:
        if self.currentWidget() is self.comments and self.view is not None:
            self._build_comments()

    def _build_comments(self) -> None:
        pdf = self.view.pdf
        if self._annots is None:
            self._annots = {pno: pdf.annotations(pno) for pno in range(pdf.page_count)}
        self.comments.clear()
        for pno in sorted(self._annots):
            for a in self._annots[pno]:
                text = f"{KIND_NAMES.get(a['type'], a['type'])} · page {pno + 1}"
                if a["content"]:
                    text += f"\n{a['content']}"
                item = QListWidgetItem(text)
                if a["author"]:
                    item.setToolTip(f"Added by {a['author']}")
                item.setData(Qt.ItemDataRole.UserRole, (pno, a["xref"]))
                self.comments.addItem(item)
        if not self.comments.count():
            item = QListWidgetItem("No comments in this document yet.")
            item.setFlags(Qt.ItemFlag.NoItemFlags)
            self.comments.addItem(item)

    def _comment_chosen(self, item: QListWidgetItem) -> None:
        data = item.data(Qt.ItemDataRole.UserRole)
        if self.view is not None and data:
            self.view.goto_annot(*data)
