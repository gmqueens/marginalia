"""End-to-end tests that drive the real window with synthetic mouse and
keyboard input (on Qt's offscreen platform, so no display is needed)."""
import pymupdf
import pytest
from PySide6.QtCore import QEvent, QPointF, Qt
from PySide6.QtGui import QColor, QGuiApplication, QImage, QKeyEvent, QMouseEvent
from PySide6.QtWidgets import QApplication, QInputDialog

from marginalia import images, signature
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


def test_paste_picture_then_move_resize_undo_and_delete(win, picture):
    view = win.view()
    QGuiApplication.clipboard().setText("just words")
    win.paste()
    assert types(view) == [] and "no picture" in win.statusBar().currentMessage()
    QGuiApplication.clipboard().setImage(picture)
    win.act_paste.trigger()
    assert types(view) == ["Stamp"] and view.has_selected_annot() and view.pdf.modified
    r = view.pdf.annotations(0)[0]["rect"]
    assert (r[2] - r[0]) / (r[3] - r[1]) == pytest.approx(2.0, abs=0.01)  # 200x100 keeps its shape
    assert (r[2] - r[0]) == pytest.approx(150, abs=1)  # natural size at 96 dpi
    # drag the body to move it
    cx, cy = (r[0] + r[2]) / 2, (r[1] + r[3]) / 2
    drag(view, 0, (cx, cy), (cx + 60, cy + 90))
    m = view.pdf.annotations(0)[0]["rect"]
    assert m[0] == pytest.approx(r[0] + 60, abs=1) and m[1] == pytest.approx(r[1] + 90, abs=1)
    # drag the bottom-right corner to enlarge it; the top-left corner stays put
    drag(view, 0, (m[2], m[3]), (m[2] + 100, m[3] + 10))
    g = view.pdf.annotations(0)[0]["rect"]
    assert g[2] - g[0] == pytest.approx(m[2] - m[0] + 100, abs=2)
    assert (g[2] - g[0]) / (g[3] - g[1]) == pytest.approx(2.0, abs=0.01)
    assert g[:2] == pytest.approx(m[:2], abs=0.5)
    # drag the top-left corner inwards to shrink it; the bottom-right corner stays put
    drag(view, 0, (g[0], g[1]), (g[0] + 120, g[1] + 60))
    s = view.pdf.annotations(0)[0]["rect"]
    assert s[2] - s[0] == pytest.approx(g[2] - g[0] - 120, abs=2) and s[2:] == pytest.approx(g[2:], abs=0.5)
    # it can never be dragged off the page
    drag(view, 0, ((s[0] + s[2]) / 2, (s[1] + s[3]) / 2), (5000, 5000))
    edge = view.pdf.annotations(0)[0]["rect"]
    pw, ph = view.pdf.sizes[0]
    assert edge[2] == pytest.approx(pw, abs=0.5) and edge[3] <= ph + 0.5
    win.act_undo.trigger()
    win.act_undo.trigger()
    assert view.pdf.annotations(0)[0]["rect"] == pytest.approx(g, abs=0.5)
    assert win.save()
    doc = pymupdf.open(view.pdf.path)
    assert [a.type[1] for a in doc[0].annots()] == ["Stamp"]
    doc.close()
    # still adjustable after saving: click selects it, Delete removes it
    click(view, 0, (g[0] + g[2]) / 2, (g[1] + g[3]) / 2)
    assert view.has_selected_annot()
    key(view, Qt.Key.Key_Delete)
    assert types(view) == []


def test_picture_from_file_and_comments_panel(win, picture, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QFileDialog

    view = win.view()
    view.goto_page(1)
    path = str(tmp_path / "photo.jpg")
    assert picture.convertToFormat(QImage.Format.Format_RGB888).save(path, "JPG")
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *a, **k: (path, ""))
    win.act_insert_image.trigger()
    assert types(view, 1) == ["Stamp"] and types(view, 0) == []
    r = view.pdf.annotations(1)[0]["rect"]
    assert 0 <= r[0] and r[2] <= view.pdf.sizes[1][0]
    win.sidebar.setCurrentWidget(win.sidebar.comments)
    assert win.sidebar.comments.item(0).text() == "Picture · page 2"


def test_pictures_are_encoded_sensibly(qapp, picture, tmp_path):
    data, size = images.encode(picture)
    assert data.startswith(b"\x89PNG")  # transparency needs PNG
    # a small JPEG file is embedded exactly as it is
    path = str(tmp_path / "small.jpg")
    picture.convertToFormat(QImage.Format.Format_RGB888).save(path, "JPG")
    data, size = images.from_file(path)
    assert data == open(path, "rb").read() and (size.width(), size.height()) == (200, 100)
    # a huge noisy photograph is scaled down and stored as JPEG
    import random

    rnd = random.Random(1)
    small = QImage(400, 300, QImage.Format.Format_RGB32)
    for y in range(300):
        for x in range(400):
            small.setPixelColor(x, y, QColor(rnd.randrange(256), rnd.randrange(256), rnd.randrange(256)))
    photo = small.scaled(4000, 3000, Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.SmoothTransformation)
    data, size = images.encode(photo)
    assert data[:2] == b"\xff\xd8" and (size.width(), size.height()) == (3000, 2250)
    assert pymupdf.Pixmap(data).width == 3000
    # ...also when it merely carries an (entirely opaque) alpha channel, as clipboard pictures do
    data, _ = images.encode(photo.convertToFormat(QImage.Format.Format_ARGB32))
    assert data[:2] == b"\xff\xd8"
    holed = photo.convertToFormat(QImage.Format.Format_ARGB32)
    holed.setPixelColor(2999, 2249, QColor(0, 0, 0, 0))
    assert images.encode(holed)[0].startswith(b"\x89PNG")
    assert images.from_file(str(tmp_path / "missing.png")) is None
    assert not images.is_image_file(str(tmp_path / "missing.png"))


def test_delete_pages_from_the_pages_panel(win):
    view, thumbs = win.view(), win.sidebar.thumbs
    view.goto_page(2)
    assert win.act_delete_page.isEnabled()
    # select the first and the last page, then press Delete in the panel
    thumbs.clearSelection()
    thumbs.item(0).setSelected(True)
    thumbs.item(2).setSelected(True)
    assert win.sidebar.selected_pages() == [0, 2]
    key(thumbs, Qt.Key.Key_Delete)
    assert view.pdf.page_count == 1 and thumbs.count() == 1
    assert win.page_total.text().strip() == "/ 1" and win.page_spin.maximum() == 1
    assert view.pdf.words(0)[1][4] == "2" and view.current_page() == 0
    assert "Deleted 2 pages" in win.statusBar().currentMessage()
    assert view.pdf.modified and win.tabs.tabText(0).startswith("●")
    # the last page cannot be deleted
    assert not win.act_delete_page.isEnabled()
    thumbs.setCurrentRow(0)
    win.sidebar.delete_selected_pages()
    assert view.pdf.page_count == 1 and "at least one page" in win.statusBar().currentMessage()
    # undo brings both pages back, everywhere
    win.act_undo.trigger()
    assert view.pdf.page_count == 3 and thumbs.count() == 3 and win.page_total.text().strip() == "/ 3"
    assert [view.pdf.words(p)[1][4] for p in range(3)] == ["1", "2", "3"]
    win.act_redo.trigger()
    assert view.pdf.page_count == 1
    win.act_undo.trigger()
    # Edit > Delete Page removes the page selected in the panel
    thumbs.setCurrentRow(1)
    assert view.current_page() == 1
    win.act_delete_page.trigger()
    assert [view.pdf.words(p)[1][4] for p in range(view.pdf.page_count)] == ["1", "3"]
    assert win.save()
    doc = pymupdf.open(view.pdf.path)
    assert doc.page_count == 2
    doc.close()
    QApplication.processEvents()
    assert thumbs.count() == 2 and not view.pdf.modified


def test_deleting_a_page_resets_what_pointed_at_it(win, signature_png, monkeypatch):
    view = win.view()
    monkeypatch.setattr(QInputDialog, "getMultiLineText", lambda *a, **k: ("keep me", True))
    view.goto_page(2)
    win.set_tool("note")
    click(view, 2, 300, 300)
    win.set_tool("select")
    click(view, 2, 300, 300)
    assert view.has_selected_annot()
    win.search_edit.setText("lazy")
    win.find(True)
    view.begin_signature(signature_png)
    view.delete_pages([0])
    assert not view.has_selected_annot() and not view.is_placing_signature()
    assert view.pdf.annotations(1)[0]["content"] == "keep me"
    win.find(True)
    assert view._hit is not None and view._hit[0] < 2
    view.grab()  # paints without tripping over stale page numbers
    QApplication.processEvents()
    assert set(view._cache) <= {0, 1}


def test_redact_tool_marks_text_and_areas_then_applies(win, monkeypatch):
    view = win.view()
    win.search_edit.setText("quick")
    win.find(True)
    assert view._hit == (0, 0)
    win.tool_actions["redact"].trigger()
    assert view.tool == "redact"
    a, b = word(view, "quick"), word(view, "fox")
    drag(view, 0, (a[0] + 2, (a[1] + a[3]) / 2), (b[2] - 2, (b[1] + b[3]) / 2))  # starts on text
    drag(view, 0, (300, 500), (420, 560))  # starts on empty paper: a box
    assert types(view) == ["Redact", "Redact"] and view.pdf.modified
    assert "nothing is removed" in win.statusBar().currentMessage()
    win.sidebar.setCurrentWidget(win.sidebar.comments)
    assert win.sidebar.comments.item(0).text() == "Redaction mark · page 1"
    assert "quick" in [w[4] for w in view.pdf.words(0)]  # marked, not removed

    asked = []
    monkeypatch.setattr(win, "_ask", lambda title, text, buttons: asked.append(buttons) or "Cancel")
    win.act_apply_redactions.trigger()
    assert asked == [["Redact", "Cancel"]] and types(view) == ["Redact", "Redact"]
    monkeypatch.setattr(win, "_ask", lambda *a: "Redact")
    win.act_apply_redactions.trigger()
    left = [w[4] for w in view.pdf.words(0)]
    assert types(view) == [] and not {"quick", "brown", "fox"} & set(left)
    assert {"The", "jumps", "lazy"} <= set(left)
    assert win.tool == "select" and "Applied 2 redactions" in win.statusBar().currentMessage()
    assert win.sidebar.comments.item(0).text().startswith("No comments")
    win.find(True)
    assert view._hit[0] == 1  # the first page no longer has a match
    win.act_undo.trigger()
    assert types(view) == ["Redact", "Redact"] and "quick" in [w[4] for w in view.pdf.words(0)]
    # a mark can be selected and removed like any other annotation
    click(view, 0, 360, 530)
    key(view, Qt.Key.Key_Delete)
    assert types(view) == ["Redact"]
    win.act_clear_redactions.trigger()
    assert types(view) == [] and "Removed 1 redaction mark" in win.statusBar().currentMessage()
    win.act_apply_redactions.trigger()
    assert "Nothing is marked" in win.statusBar().currentMessage()


def test_saving_with_unapplied_redaction_marks_asks_first(win, monkeypatch):
    view = win.view()
    path = view.pdf.path

    def first_page_text():
        doc = pymupdf.open(path)
        text, marks = doc[0].get_text(), [a.type[1] for a in doc[0].annots()]
        doc.close()
        return text, marks

    win.set_tool("redact")
    a = word(view, "lazy")
    drag(view, 0, (a[0] + 1, (a[1] + a[3]) / 2), (a[2] - 1, (a[1] + a[3]) / 2))
    assert types(view) == ["Redact"]
    answers = iter(["Cancel", "Save With Marks", "Apply and Save"])
    asked = []
    monkeypatch.setattr(win, "_ask", lambda title, text, buttons: asked.append(title) or next(answers))
    assert not win.save() and view.pdf.modified and first_page_text()[1] == []
    assert win.save()
    assert first_page_text() == (first_page_text()[0], ["Redact"]) and "lazy" in first_page_text()[0]
    view.pdf._saved = -1  # pretend something else changed
    assert win.save()
    text, marks = first_page_text()
    assert marks == [] and "lazy" not in text and "quick brown fox" in text
    assert asked == ["Redactions Not Applied"] * 3
    assert win.save() and len(asked) == 3  # nothing pending: no more questions


def press(view, pos, modifiers=Qt.KeyboardModifier.NoModifier):
    vp = view.viewport()
    gpos = QPointF(vp.mapToGlobal(pos.toPoint()))
    QApplication.sendEvent(vp, QMouseEvent(QEvent.Type.MouseButtonPress, pos, gpos, LEFT, LEFT, modifiers))


def move(view, pos):
    mouse(view.viewport(), QEvent.Type.MouseMove, pos, NONE, LEFT)


def release(view, pos):
    mouse(view.viewport(), QEvent.Type.MouseButtonRelease, pos, LEFT, NONE)


def centre(view, text, pno=0) -> QPointF:
    w = word(view, text, pno)
    return at(view, pno, (w[0] + w[2]) / 2, (w[1] + w[3]) / 2)


def test_select_all_copies_and_marks_up_the_whole_document(win):
    view = win.view()
    win.set_tool("highlight")
    win.act_select_all.trigger()
    everything = view.selected_text()
    assert win.tool == "select" and "All text selected" in win.statusBar().currentMessage()
    assert everything.startswith("Page 1\nMarginalia test document") and everything.endswith("bottom of this page.")
    assert [everything.count(f"Page {n}") for n in (1, 2, 3)] == [1, 1, 1] and everything.count("lazy") == 3
    view.grab()  # paints the selection on the visible pages only
    assert set(view._sel["rects"]) <= {0, 1}
    win.act_copy.trigger()
    assert QGuiApplication.clipboard().text() == everything
    view.markup_selection("highlight")
    assert [types(view, p) for p in range(3)] == [["Highlight"]] * 3 and view.selected_text() == ""
    win.act_undo.trigger()  # one step, although three pages were marked
    assert [types(view, p) for p in range(3)] == [[]] * 3 and not view.pdf.can_undo()
    key(view, Qt.Key.Key_Escape)
    win.act_select_all.trigger()
    key(view, Qt.Key.Key_Escape)
    assert view.selected_text() == ""


def test_select_all_without_text_says_so(win, tmp_path):
    path = str(tmp_path / "scan.pdf")
    doc = pymupdf.open()
    doc.new_page()
    doc.save(path)
    doc.close()
    assert win.open_file(path)
    win.act_select_all.trigger()
    assert win.view().selected_text() == "" and "no text" in win.statusBar().currentMessage()


def test_drag_selection_runs_on_to_the_next_page(win):
    view = win.view()
    start, end = centre(view, "quick", 0), centre(view, "brown", 1)
    press(view, start)
    move(view, start + QPointF(30, 0))
    assert view.selected_text() == "quick brown"
    move(view, end)  # may well be below the window: the position still counts
    text = view.selected_text()
    assert text.startswith("quick brown fox") and text.endswith("Page 2\nMarginalia test document\nThe quick brown")
    move(view, start + QPointF(30, 0))  # and back again
    assert view.selected_text() == "quick brown"
    move(view, end)
    release(view, end)
    assert view.selected_text() == text and not view._scroll_timer.isActive()
    # the same drag with the highlighter marks both pages in one step
    win.set_tool("highlight")
    press(view, centre(view, "quick", 0))
    move(view, centre(view, "brown", 1))
    release(view, centre(view, "brown", 1))
    assert types(view, 0) == ["Highlight"] and types(view, 1) == ["Highlight"]
    win.act_undo.trigger()
    assert types(view, 0) == [] and types(view, 1) == []


def test_dragging_past_the_edge_scrolls_and_keeps_selecting(win):
    view = win.view()
    vbar = view.verticalScrollBar()
    assert vbar.value() == 0
    start = centre(view, "quick", 0)
    below = QPointF(start.x(), view.viewport().height() + 60)
    press(view, start)
    move(view, start + QPointF(10, 10))
    assert not view._scroll_timer.isActive()  # still inside the window: nothing scrolls
    move(view, below)
    assert view._scroll_timer.isActive()
    seen = []
    for _ in range(400):
        view._autoscroll()  # what the timer does every 30 ms
        seen.append(view._sel["end"][0])
        if seen[-1] == 2:
            break
    assert vbar.value() > 0 and seen[0] <= 1 and seen[-1] == 2 and seen == sorted(seen)
    text = view.selected_text()
    # everything from the first word, through all of page 2, into page 3
    assert text.startswith("quick brown fox") and text.count("Page 2") == 1 and text.endswith("\nPage")
    # holding the mouse above the top edge scrolls back up, and the selection shrinks again
    above = QPointF(start.x(), -80)
    move(view, above)
    for _ in range(400):
        view._autoscroll()
        if vbar.value() == 0:
            break
    assert vbar.value() == 0 and view._sel["end"][0] == 0
    move(view, start + QPointF(10, 10))
    view._autoscroll()
    assert not view._scroll_timer.isActive()
    release(view, start + QPointF(10, 10))


def test_mouse_wheel_while_holding_the_button_extends_the_selection(win):
    from PySide6.QtCore import QPoint
    from PySide6.QtGui import QWheelEvent

    view = win.view()
    vp = view.viewport()
    pos = centre(view, "quick", 0)
    press(view, pos)
    assert view.selected_text() == ""
    for _ in range(12):  # scroll down with the button still held, without moving the mouse
        wheel = QWheelEvent(
            pos, QPointF(vp.mapToGlobal(pos.toPoint())), QPoint(), QPoint(0, -120), LEFT,
            Qt.KeyboardModifier.NoModifier, Qt.ScrollPhase.NoScrollPhase, False,
        )  # fmt: skip
        QApplication.sendEvent(vp, wheel)
    assert view.verticalScrollBar().value() > 0
    text = view.selected_text()
    assert text.startswith("quick") and view._sel["end"][0] >= 1 and "Page 2" in text
    release(view, pos)
    assert view.selected_text() == text


def test_shift_click_selects_from_the_last_click_across_a_scroll(win):
    view = win.view()
    click(view, 0, *((lambda w: ((w[0] + w[2]) / 2, (w[1] + w[3]) / 2))(word(view, "fox"))))
    assert view.selected_text() == ""
    view.goto_page(2)
    target = centre(view, "jumps", 2)
    press(view, target, Qt.KeyboardModifier.ShiftModifier)
    release(view, target)
    text = view.selected_text()
    assert text.startswith("fox jumps over") and text.endswith("Page 3\nMarginalia test document\nThe quick brown fox jumps")
    assert text.count("Page 2") == 1
    # another Shift+click moves the far end, keeping the same starting point
    nearer = centre(view, "Marginalia", 2)
    press(view, nearer, Qt.KeyboardModifier.ShiftModifier)
    release(view, nearer)
    assert view.selected_text().endswith("Page 3\nMarginalia")
    # double-click picks a word, and Shift+click then extends from that word
    view.goto_page(0)
    QApplication.sendEvent(
        view.viewport(),
        QMouseEvent(QEvent.Type.MouseButtonDblClick, centre(view, "lazy"), QPointF(), LEFT, LEFT, Qt.KeyboardModifier.NoModifier),
    )
    assert view.selected_text() == "lazy"
    press(view, centre(view, "quick"), Qt.KeyboardModifier.ShiftModifier)
    release(view, centre(view, "quick"))
    assert view.selected_text() == "quick brown fox jumps over the lazy"


def test_redaction_marks_from_a_selection_over_two_pages_undo_together(win):
    view = win.view()
    win.set_tool("redact")
    press(view, centre(view, "lazy", 0))
    move(view, centre(view, "Page", 1))
    release(view, centre(view, "Page", 1))
    assert set(types(view, 0)) == {"Redact"} and types(view, 1) == ["Redact"]
    assert view.pdf.redaction_marks() == {0: len(types(view, 0)), 1: 1}
    win.act_undo.trigger()
    assert types(view, 0) == [] and types(view, 1) == [] and not view.pdf.can_undo()
