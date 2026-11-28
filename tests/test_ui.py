"""End-to-end tests that drive the real window with synthetic mouse and
keyboard input (on Qt's offscreen platform, so no display is needed)."""
import pymupdf
import pytest
from PySide6.QtCore import QEvent, QPointF, Qt
from PySide6.QtGui import QColor, QGuiApplication, QImage, QKeyEvent, QMouseEvent
from PySide6.QtWidgets import QApplication, QInputDialog

from marginalia import signature
from marginalia.mainwindow import MainWindow
from marginalia.signature import SignaturePad, SignatureStore

LEFT = Qt.MouseButton.LeftButton
NONE = Qt.MouseButton.NoButton


def at(view, pno, x, y) -> QPointF:
    """Viewport position of a point given in page coordinates."""
    return view._page_rect_to_viewport(pno, (x, y, x, y)).topLeft()


def mouse(widget, kind, pos, button=LEFT, buttons=LEFT):
    gpos = QPointF(widget.mapToGlobal(pos.toPoint()))
    QApplication.sendEvent(widget, QMouseEvent(kind, pos, gpos, button, buttons, Qt.KeyboardModifier.NoModifier))


def drag(view, pno, start, end, steps=6):
    vp = view.viewport()
    a, b = at(view, pno, *start), at(view, pno, *end)
    mouse(vp, QEvent.Type.MouseButtonPress, a)
    for i in range(1, steps + 1):
        mouse(vp, QEvent.Type.MouseMove, a + (b - a) * (i / steps), NONE, LEFT)
    mouse(vp, QEvent.Type.MouseButtonRelease, b, LEFT, NONE)


def click(view, pno, x, y):
    vp = view.viewport()
    pos = at(view, pno, x, y)
    mouse(vp, QEvent.Type.MouseButtonPress, pos)
    mouse(vp, QEvent.Type.MouseButtonRelease, pos, LEFT, NONE)


def key(widget, k):
    QApplication.sendEvent(widget, QKeyEvent(QEvent.Type.KeyPress, k, Qt.KeyboardModifier.NoModifier))


def word(view, text, pno=0):
    return next(w for w in view.pdf.words(pno) if w[4] == text)


def types(view, pno=0):
    return [a["type"] for a in view.pdf.annotations(pno)]


@pytest.fixture
def win(qapp, pdf_path, tmp_path):
    window = MainWindow()
    window.store = SignatureStore(str(tmp_path / "signatures"))
    window.resize(1200, 900)
    window.show()
    assert window.open_file(pdf_path)
    qapp.processEvents()
    yield window
    for view in window.views():
        view.pdf._saved = view.pdf._pos  # nothing to confirm on close
    window.close()
    window.deleteLater()
    qapp.processEvents()


def test_open_populates_window(win):
    view = win.view()
    assert win.tabs.count() == 1 and view.pdf.page_count == 3
    assert win.page_spin.maximum() == 3 and win.page_total.text().strip() == "/ 3"
    assert win.sidebar.thumbs.count() == 3
    assert win.sidebar.outline.topLevelItemCount() == 2
    assert view.zoom_mode == "width" and win.zoom_box.currentText() == "Fit Width"
    assert not win.act_save.isEnabled() and not win.act_undo.isEnabled()
    assert win.open_file(view.pdf.path) and win.tabs.count() == 1  # no duplicate tab


def test_highlight_by_dragging_over_text(win):
    view = win.view()
    win.set_tool("highlight")
    quick, lazy = word(view, "quick"), word(view, "lazy")
    drag(view, 0, (quick[0] + 2, quick[1] + 5), (lazy[2] - 2, lazy[1] + 5))
    assert types(view) == ["Highlight"]
    rect = view.pdf.annotations(0)[0]["rect"]
    assert rect[0] < quick[0] + 3 and rect[2] > lazy[2] - 3
    assert win.act_save.isEnabled() and win.tabs.tabText(0).startswith("●")
    win.act_undo.trigger()
    assert types(view) == [] and not win.act_save.isEnabled()
    win.act_redo.trigger()
    assert types(view) == ["Highlight"]


def test_select_text_then_copy_and_mark_up(win):
    view = win.view()
    quick, fox = word(view, "quick"), word(view, "fox")
    drag(view, 0, (quick[0] + 2, quick[1] + 5), (fox[2] - 2, fox[1] + 5))
    assert view.selected_text() == "quick brown fox"
    view.copy_selection()
    assert QGuiApplication.clipboard().text() == "quick brown fox"
    view.markup_selection("underline")
    assert types(view) == ["Underline"] and view.selected_text() == ""


def test_drawing_tools(win, monkeypatch):
    view = win.view()
    win.set_tool("ink")
    drag(view, 0, (100, 400), (220, 440))
    win.set_tool("rect")
    drag(view, 0, (100, 480), (220, 540))
    win.set_tool("arrow")
    drag(view, 0, (260, 480), (360, 540))
    monkeypatch.setattr(QInputDialog, "getMultiLineText", lambda *a, **k: ("Remember this", True))
    win.set_tool("note")
    click(view, 0, 400, 300)
    win.set_tool("text")
    click(view, 0, 100, 600)
    assert types(view) == ["Ink", "Square", "Line", "Text", "FreeText"]
    assert view.pdf.annotations(0)[3]["content"] == "Remember this"
    key(view, Qt.Key.Key_Escape)
    assert win.tool == "select" and win.tool_actions["select"].isChecked()


def test_select_move_and_delete_annotation(win, monkeypatch):
    view = win.view()
    monkeypatch.setattr(QInputDialog, "getMultiLineText", lambda *a, **k: ("note", True))
    win.set_tool("note")
    click(view, 0, 300, 300)
    win.set_tool("select")
    before = view.pdf.annotations(0)[0]["rect"]
    cx, cy = (before[0] + before[2]) / 2, (before[1] + before[3]) / 2
    drag(view, 0, (cx, cy), (cx + 80, cy + 40))
    after = view.pdf.annotations(0)[0]["rect"]
    assert after[0] == pytest.approx(before[0] + 80, abs=2)
    assert after[1] == pytest.approx(before[1] + 40, abs=2)
    assert view.has_selected_annot()
    key(view, Qt.Key.Key_Delete)
    assert types(view) == []


def test_sign_place_resize_apply_and_save(win, signature_png):
    view = win.view()
    path = win.store.add(signature_png)
    assert win.store.paths() == [path]
    win.sign()  # exactly one saved signature: arms placement directly
    assert view.is_placing_signature()
    click(view, 0, 400, 700)
    placed = view._float["rect"]
    assert placed.center().x() == pytest.approx(400, abs=1)
    assert placed.width() / placed.height() == pytest.approx(3.0, abs=0.05)
    # move it, then grow it from the bottom-right corner
    drag(view, 0, (400, 700), (380, 720))
    r = view._float["rect"]
    assert r.center().x() == pytest.approx(380, abs=1) and r.center().y() == pytest.approx(720, abs=1)
    drag(view, 0, (r.right(), r.bottom()), (r.right() + 60, r.bottom() + 20))
    grown = view._float["rect"]
    assert grown.width() == pytest.approx(r.width() + 60, abs=2)
    assert grown.width() / grown.height() == pytest.approx(3.0, abs=0.05)
    assert grown.left() == pytest.approx(r.left(), abs=0.5)
    key(view, Qt.Key.Key_Return)
    assert not view.is_placing_signature() and view.pdf.modified
    assert win.save()
    doc = pymupdf.open(view.pdf.path)
    page = doc[0]
    images = page.get_images(full=True)
    assert len(images) == 1
    bbox = page.get_image_bbox(images[0])
    assert bbox.x0 == pytest.approx(grown.left(), abs=1) and bbox.width == pytest.approx(grown.width(), abs=1)
    doc.close()
    assert not win.act_save.isEnabled() and not win.tabs.tabText(0).startswith("●")


def test_signature_cancel_leaves_document_alone(win, signature_png):
    view = win.view()
    view.begin_signature(signature_png)
    click(view, 0, 300, 300)
    key(view, Qt.Key.Key_Escape)
    assert not view.is_placing_signature() and not view.pdf.modified


def test_search_walks_through_every_page(win):
    view = win.view()
    win.search_edit.setText("lazy")
    pages = []
    for _ in range(4):
        win.find(True)
        pages.append(view._hit[0])
    assert pages == [0, 1, 2, 0]
    win.find(False)
    assert view._hit[0] == 2
    win.search_edit.setText("zebra")
    win.find(True)
    assert view._hit is None and "No matches" in win.statusBar().currentMessage()


def test_zoom_and_navigation(win):
    view = win.view()
    view.set_zoom(1.5)
    assert win.zoom_box.currentText() == "150%"
    win.page_spin.setValue(3)
    assert view.current_page() == 2
    win.zoom_box.setEditText("80")
    win._zoom_box_changed()
    assert view.zoom == pytest.approx(0.8) and view.current_page() == 2
    win.act_fit_page.trigger()
    assert view.zoom_mode == "page" and view.current_page() == 2
    win.act_prev.trigger()
    assert win.page_spin.value() == 2


def test_comments_panel_lists_and_jumps(win, monkeypatch):
    view = win.view()
    view.pdf.add_note(2, (100, 100), "on the last page", (1, 0, 0))
    view._edited(2)
    win.sidebar.setCurrentWidget(win.sidebar.comments)
    assert win.sidebar.comments.count() == 1
    item = win.sidebar.comments.item(0)
    assert item.text() == "Sticky note · page 3\non the last page"
    win.sidebar._comment_chosen(item)
    assert view.current_page() == 2 and view.has_selected_annot()


def test_signature_pad_and_store(qapp, tmp_path):
    pad = SignaturePad()
    pad.resize(560, 220)
    assert pad.is_empty()
    mouse(pad, QEvent.Type.MouseButtonPress, QPointF(60, 120))
    for x in range(70, 300, 10):
        mouse(pad, QEvent.Type.MouseMove, QPointF(x, 120 + (x % 40) - 20), NONE, LEFT)
    img = pad.to_image()
    assert not pad.is_empty() and img.width() > 600 and img.hasAlphaChannel()
    assert img.pixelColor(0, 0).alpha() == 0

    store = SignatureStore(str(tmp_path / "sigs"))
    first = store.add(signature.to_png(img))
    second = store.add(signature.to_png(img))
    assert first != second and len(store.paths()) == 2
    assert not QImage(first).isNull()
    assert not store.preview(first).isNull()
    store.delete(first)
    assert store.paths() == [second]


def test_scanned_signature_becomes_transparent(qapp):
    scan = QImage(400, 200, QImage.Format.Format_RGB32)
    scan.fill(QColor(246, 244, 238))  # off-white paper
    for x in range(120, 300):
        for y in range(90, 96):
            scan.setPixelColor(x, y, QColor(20, 20, 60))
    out = signature.trim(signature.white_to_transparent(scan))
    assert out.width() < 240 and out.height() < 40  # cropped to the ink
    assert out.pixelColor(0, 0).alpha() == 0
    assert out.pixelColor(out.width() // 2, out.height() // 2).alpha() == 255
    typed = signature.render_typed("Ada Lovelace", "DejaVu Serif", QColor("#111111"))
    assert typed.width() > typed.height() > 10


def settle(qapp, view, limit=200):
    for _ in range(limit):
        qapp.processEvents()
        if not view._render_timer.isActive():
            return
    raise AssertionError("background rendering never settled")


def test_rendering_is_deferred_prefetched_and_capped(win, qapp):
    view = win.view()
    view.set_zoom(1.0)
    settle(qapp, view)
    visible = view._visible_pages()
    assert all(view._base_fresh(p) for p in visible)
    assert view._base_fresh(visible[-1] + 1)  # the next page is ready before it scrolls in
    assert not view._tiles

    view.set_zoom(6.0)  # far too large to hold as one image
    assert not view._base_fresh(0) and view._cache[0][0] is not None  # old image still shown
    settle(qapp, view)
    image, scale = view._cache[0]
    assert image.width() * image.height() <= view.MAX_PAGE_PIXELS * 1.01
    assert scale < view._full_scale() and view._tile_fresh(0)
    area, tile, tile_scale = view._tiles[0]
    assert tile_scale == view._full_scale() and area.contains(view._visible_clip(0).center())

    view.verticalScrollBar().setValue(view.verticalScrollBar().value() + 3000)
    assert not view._tile_fresh(view._visible_pages()[0])
    settle(qapp, view)
    assert all(view._tile_fresh(p) for p in view._visible_pages())

    view.pdf.add_shape(0, "rect", (60, 60), (120, 120), (1, 0, 0), 1.0)
    view._edited(0)
    assert view._base_fresh(0)  # edits redraw synchronously
