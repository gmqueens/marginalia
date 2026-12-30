"""Model tests: every edit must survive a save and a fresh open."""
import os

import pymupdf
import pytest

from marginalia.document import PasswordRequired, PdfDocument

RED = (1.0, 0.0, 0.0)


def reopen_types(path, pno=0):
    doc = pymupdf.open(path)
    page = doc[pno]
    types = [a.type[1] for a in page.annots()]
    images = len(page.get_images())
    doc.close()
    return types, images


def test_open_and_read(pdf_path):
    pdf = PdfDocument(pdf_path)
    assert pdf.page_count == 3
    assert not pdf.modified
    assert [t[1] for t in pdf.toc()] == ["First", "Second", "Second, part two"]
    assert pdf.search(0, "quick brown")
    assert pdf.render(0, 1.0).width == 595


def test_text_selection_spans_lines(pdf_path):
    pdf = PdfDocument(pdf_path)
    words = pdf.words(0)
    quick = next(w for w in words if w[4] == "quick")
    bottom = next(w for w in words if w[4] == "bottom")
    rects, text = pdf.text_selection(0, (quick[0] + 1, quick[1] + 1), (bottom[0] + 1, bottom[1] + 1))
    assert len(rects) == 2
    assert text.startswith("quick brown fox") and text.endswith("the bottom")


def test_every_annotation_kind_survives_save(pdf_path, signature_png):
    pdf = PdfDocument(pdf_path, author="Tester")
    rects, _ = pdf.text_selection(0, (80, 135), (200, 135))
    pdf.add_markup(0, "highlight", rects, (1, 0.9, 0.3))
    pdf.add_markup(0, "underline", rects, RED)
    pdf.add_markup(0, "strikeout", rects, RED)
    pdf.add_note(0, (300, 300), "Check this", (1, 0.7, 0.1))
    pdf.add_freetext(0, (100, 400), "Typed text\nsecond line", 12, (0, 0, 1))
    pdf.add_ink(0, [[(100, 500), (150, 520), (200, 500)]], (0, 0, 1), 2.0)
    pdf.add_shape(0, "rect", (60, 560), (160, 620), RED, 2.0)
    pdf.add_shape(0, "ellipse", (180, 560), (280, 620), RED, 2.0)
    pdf.add_shape(0, "line", (300, 560), (380, 620), RED, 2.0)
    pdf.add_shape(0, "arrow", (400, 560), (480, 620), RED, 2.0)
    pdf.insert_signature(0, (350, 700, 520, 760), signature_png)
    assert pdf.modified
    pdf.save()
    assert not pdf.modified

    types, images = reopen_types(pdf_path)
    assert types == [
        "Highlight", "Underline", "StrikeOut", "Text", "FreeText", "Ink",
        "Square", "Circle", "Line", "Line",
    ]  # fmt: skip
    assert images == 1
    assert {a["author"] for a in pdf.annotations(0)} == {"Tester"}


def test_repeated_saves_keep_all_edits(pdf_path):
    """Regression: MuPDF drops later edits on repeated incremental saves."""
    pdf = PdfDocument(pdf_path)
    for i in range(3):
        pdf.add_shape(0, "rect", (60, 100 + 60 * i), (160, 140 + 60 * i), RED, 1.0)
        pdf.save()
        assert reopen_types(pdf_path)[0] == ["Square"] * (i + 1)


def test_undo_redo_then_save(pdf_path):
    pdf = PdfDocument(pdf_path)
    pdf.add_note(0, (100, 100), "one", RED)
    pdf.add_note(0, (200, 100), "two", RED)
    assert pdf.undo()
    assert len(pdf.annotations(0)) == 1
    assert pdf.modified
    assert pdf.redo() and len(pdf.annotations(0)) == 2
    assert pdf.undo() and pdf.undo()
    assert not pdf.modified and not pdf.can_undo()
    pdf.redo()
    pdf.save()
    assert reopen_types(pdf_path)[0] == ["Text"]


def test_undo_past_save_point_stays_modified(pdf_path):
    pdf = PdfDocument(pdf_path)
    pdf.add_note(0, (100, 100), "one", RED)
    pdf.save()
    assert not pdf.can_undo()  # history ends at each save
    pdf.add_note(0, (200, 100), "two", RED)
    pdf.undo()
    assert not pdf.modified


def test_move_edit_delete(pdf_path):
    pdf = PdfDocument(pdf_path)
    xref = pdf.add_note(0, (100, 100), "first", RED)
    before = pdf.annotations(0)[0]["rect"]
    pdf.move_annot(0, xref, 50, 25)
    after = pdf.annotations(0)[0]["rect"]
    assert after[0] == pytest.approx(before[0] + 50, abs=0.5)
    assert after[1] == pytest.approx(before[1] + 25, abs=0.5)
    pdf.set_annot_content(0, xref, "changed")
    assert pdf.annotations(0)[0]["content"] == "changed"
    assert pdf.annot_at(0, (after[0] + 2, after[1] + 2))["xref"] == xref
    pdf.delete_annot(0, xref)
    assert pdf.annotations(0) == []
    pdf.save()
    assert reopen_types(pdf_path)[0] == []


def test_save_as_keeps_original_untouched(pdf_path, tmp_path):
    pdf = PdfDocument(pdf_path)
    pdf.add_note(0, (100, 100), "copy only", RED)
    copy = str(tmp_path / "copy.pdf")
    pdf.save(copy)
    assert pdf.path == copy
    assert reopen_types(copy)[0] == ["Text"]
    assert reopen_types(pdf_path)[0] == []
    assert not [f for f in os.listdir(tmp_path) if f.startswith(".marginalia-")]


def test_rotated_page_annotations_land_where_drawn(tmp_path):
    path = str(tmp_path / "rotated.pdf")
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((72, 100), "Sideways heading", fontsize=16)
    page.set_rotation(90)
    doc.save(path)
    doc.close()

    pdf = PdfDocument(path)
    assert pdf.sizes[0] == (842, 595)
    word = pdf.words(0)[0]
    assert word[2] - word[0] < word[3] - word[1]  # shown sideways: taller than wide
    assert pdf.search(0, "Sideways")[0] == pytest.approx(word[:4], abs=1.0)
    rects, text = pdf.text_selection(0, (word[0] + 1, word[1] + 1), (word[2] - 1, word[3] - 1))
    assert text == "Sideways"
    pdf.add_markup(0, "highlight", rects, (1, 1, 0))
    # The page was de-rotated for editing; nothing may have moved on screen.
    assert pdf.words(0)[0][:4] == pytest.approx(word[:4], abs=0.5)
    shown = pdf.annotations(0)[0]["rect"]
    for got, want in zip(shown, rects[0]):
        assert got == pytest.approx(want, abs=7.0)  # highlights are padded a little
    pdf.undo()
    assert pdf.words(0)[0][:4] == pytest.approx(word[:4], abs=0.5)


def test_password_protected(tmp_path):
    path = str(tmp_path / "locked.pdf")
    doc = pymupdf.open()
    doc.new_page().insert_text((72, 100), "secret")
    doc.save(path, encryption=pymupdf.PDF_ENCRYPT_AES_256, user_pw="test-pw", owner_pw="test-owner")
    doc.close()
    with pytest.raises(PasswordRequired):
        PdfDocument(path)
    with pytest.raises(PasswordRequired):
        PdfDocument(path, "nope")
    pdf = PdfDocument(path, "test-pw")
    pdf.add_note(0, (100, 200), "still locked after save", RED)
    pdf.save()
    check = pymupdf.open(path)
    assert check.needs_pass and check.authenticate("test-pw")
    assert len(list(check[0].annots())) == 1


def test_picture_can_be_moved_resized_and_survives_save(pdf_path, picture):
    from marginalia import images

    data, size = images.encode(picture)
    assert (size.width(), size.height()) == (200, 100)
    pdf = PdfDocument(pdf_path)
    xref = pdf.add_image(0, (100, 300, 300, 400), data)
    assert pdf.annotations(0)[0]["type"] == "Stamp"
    pix = pdf.render(0, 1.0)
    assert pix.pixel(200, 350) == (255, 0, 0)  # the red block
    assert pix.pixel(105, 305) == (255, 255, 255)  # its transparent surround shows the page
    pdf.resize_annot(0, xref, (100, 300, 400, 450))
    pdf.move_annot(0, xref, 20, 10)
    assert pdf.annotations(0)[0]["rect"] == pytest.approx((120, 310, 420, 460), abs=0.5)
    assert pdf.render(0, 1.0).pixel(270, 385) == (255, 0, 0)
    pdf.undo()
    pdf.undo()
    assert pdf.annotations(0)[0]["rect"] == pytest.approx((100, 300, 300, 400), abs=0.5)
    pdf.redo()
    pdf.save()
    assert reopen_types(pdf_path)[0] == ["Stamp"]
    # It is still an adjustable picture after a save and a fresh open.
    again = PdfDocument(pdf_path)
    annot = again.annotations(0)[0]
    assert annot["rect"] == pytest.approx((100, 300, 400, 450), abs=0.5)
    again.resize_annot(0, annot["xref"], (100, 300, 200, 350))
    assert again.render(0, 1.0).pixel(150, 325) == (255, 0, 0)
    with pytest.raises(ValueError):
        again.add_image(0, (0, 0, 50, 50), b"this is not a picture")
    assert len(again.annotations(0)) == 1


def test_delete_pages_undo_redo_and_save(pdf_path):
    pdf = PdfDocument(pdf_path)
    pdf.add_note(2, (100, 300), "on the last page", RED)

    def numbers():
        return [pdf.words(p)[1][4] for p in range(pdf.page_count)]

    pdf.delete_pages([0, 1])
    assert pdf.page_count == 1 and numbers() == ["3"] and len(pdf.sizes) == 1
    assert pdf.annotations(0)[0]["content"] == "on the last page"
    with pytest.raises(ValueError):
        pdf.delete_pages([0])  # a PDF needs at least one page
    pdf.undo()
    assert numbers() == ["1", "2", "3"] and pdf.modified
    assert [t[2] for t in pdf.toc()] == [1, 2, 3]
    pdf.delete_pages([1])
    assert numbers() == ["1", "3"]
    pdf.undo()
    pdf.redo()
    pdf.save()
    assert not pdf.modified and numbers() == ["1", "3"]
    check = pymupdf.open(pdf_path)
    assert check.page_count == 2 and len(list(check[1].annots())) == 1
    check.close()


def test_rotated_page_still_reads_after_a_page_before_it_is_deleted(tmp_path):
    path = str(tmp_path / "mixed.pdf")
    doc = pymupdf.open()
    for n in range(3):
        doc.new_page().insert_text((72, 90), f"Sheet{n + 1}", fontsize=20)
    doc[2].set_rotation(90)
    doc.save(path)
    doc.close()
    pdf = PdfDocument(path)
    pdf.delete_pages([0])
    assert [pdf.words(p)[0][4] for p in range(2)] == ["Sheet2", "Sheet3"]
    assert pdf.search(1, "Sheet3") and not pdf.search(1, "Sheet2")


def file_contains(path, needle: str) -> bool:
    """Is *needle* anywhere in the file: raw bytes, any object or (decoded)
    stream, or the text of any page?"""
    with open(path, "rb") as fh:
        found = needle.encode() in fh.read()
    doc = pymupdf.open(path)
    for xref in range(1, doc.xref_length()):
        found = found or needle in doc.xref_object(xref)
        if doc.xref_is_stream(xref):
            found = found or needle.encode() in doc.xref_stream(xref)
    found = found or any(needle in page.get_text() for page in doc)
    doc.close()
    return found


@pytest.fixture
def tight_pdf(tmp_path):
    """Three lines set so tightly that their character boxes overlap, a
    picture and a blue square."""
    path = str(tmp_path / "tight.pdf")
    doc = pymupdf.open()
    page = doc.new_page()
    for i, line in enumerate(["Line one ALPHA here", "Line two SECRETWORD here", "Line three GAMMA here"]):
        page.insert_text((72, 100 + i * 12), line, fontsize=12)
    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 100, 100), False)
    pix.set_rect(pix.irect, (0, 200, 0))
    page.insert_image(pymupdf.Rect(72, 300, 272, 500), pixmap=pix)
    page.draw_rect(pymupdf.Rect(400, 300, 450, 350), color=(0, 0, 1), fill=(0, 0, 1))
    doc.save(path)
    doc.close()
    return path


def mark_word(pdf, text, pno=0):
    w = next(w for w in pdf.words(pno) if w[4] == text)
    mid = (w[1] + w[3]) / 2
    rects, selected = pdf.text_selection(pno, (w[0] + 1, mid), (w[2] - 1, mid))
    assert selected == text
    return pdf.add_redaction(pno, rects, text=True), w


def test_redacting_selected_text_removes_exactly_that_text(tight_pdf):
    assert file_contains(tight_pdf, "SECRETWORD")  # the check below means something
    pdf = PdfDocument(tight_pdf)
    _, w = mark_word(pdf, "SECRETWORD")
    assert [a["type"] for a in pdf.annotations(0)] == ["Redact"] and pdf.redaction_marks() == {0: 1}
    # A mark alone removes nothing, and survives a save as a mark.
    pdf.save()
    assert file_contains(tight_pdf, "SECRETWORD") and pdf.redaction_marks() == {0: 1}
    assert pdf.apply_redactions() == (1, 1)
    assert pdf.redaction_marks() == {} and pdf.annotations(0) == []
    words = [x[4] for x in pdf.words(0)]
    assert "SECRETWORD" not in words
    # the lines above and below overlap the marked one, yet lose nothing
    assert words == ["Line", "one", "ALPHA", "here", "Line", "two", "here", "Line", "three", "GAMMA", "here"]
    assert pdf.render(0, 1.0).pixel(int(w[0]) + 20, int((w[1] + w[3]) / 2)) == (0, 0, 0)  # the black bar
    pdf.undo()
    assert "SECRETWORD" in [x[4] for x in pdf.words(0)] and pdf.redaction_marks() == {0: 1}
    pdf.redo()
    pdf.save()
    assert not file_contains(tight_pdf, "SECRETWORD")
    assert file_contains(tight_pdf, "ALPHA") and file_contains(tight_pdf, "GAMMA")


def test_redaction_box_removes_all_it_touches_and_what_sits_on_top(tmp_path, picture):
    from marginalia import images

    path = str(tmp_path / "form.pdf")
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((72, 100), "Account TEXT-SECRET ends here", fontsize=12)
    page.insert_text((72, 600), "Unrelated closing line", fontsize=12)
    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 100, 100), False)
    pix.set_rect(pix.irect, (0, 200, 0))
    page.insert_image(pymupdf.Rect(72, 300, 272, 500), pixmap=pix)
    page.insert_link({"kind": pymupdf.LINK_URI, "from": pymupdf.Rect(72, 120, 200, 140), "uri": "https://example.invalid/LINK-SECRET"})
    field = pymupdf.Widget()
    field.field_name, field.field_type = "id", pymupdf.PDF_WIDGET_TYPE_TEXT
    field.rect, field.field_value = pymupdf.Rect(72, 150, 272, 170), "FIELD-SECRET"
    page.add_widget(field)
    doc.save(path)
    doc.close()

    pdf = PdfDocument(path)
    pdf.add_note(0, (100, 200), "NOTE-SECRET", RED)
    pdf.add_freetext(0, (100, 230), "FREE-SECRET", 12, RED)
    pdf.add_image(0, (100, 260, 200, 310), images.encode(picture)[0])
    pdf.add_note(0, (400, 700), "KEEP-NOTE", RED)
    pdf.save()
    secrets = ["TEXT-SECRET", "LINK-SECRET", "FIELD-SECRET", "NOTE-SECRET", "FREE-SECRET"]
    assert all(file_contains(path, s) for s in secrets)

    pdf.add_redaction(0, [(60, 80, 300, 460)])  # one box over the lot, and most of the image
    assert pdf.apply_redactions() == (1, 1)
    assert [a["content"] for a in pdf.annotations(0)] == ["KEEP-NOTE"]
    assert not list(pdf.doc[0].widgets()) and not pdf.links(0)
    assert [w[4] for w in pdf.words(0)] == ["Unrelated", "closing", "line"]
    pix = pdf.render(0, 1.0)
    assert pix.pixel(150, 400) == (0, 0, 0) and pix.pixel(150, 480) == (0, 200, 0)
    pdf.save()
    assert not any(file_contains(path, s) for s in secrets)
    assert file_contains(path, "KEEP-NOTE") and file_contains(path, "Unrelated")
    # the image itself was rewritten: its covered pixels are gone, not hidden
    check = pymupdf.open(path)
    stored = pymupdf.Pixmap(check, check[0].get_images()[0][0])
    assert stored.pixel(50, 50)[:3] != (0, 200, 0) and stored.pixel(50, 95)[:3] == (0, 200, 0)
    check.close()


def test_redaction_that_cannot_be_verified_changes_nothing(tight_pdf, monkeypatch):
    from marginalia.document import RedactionError

    pdf = PdfDocument(tight_pdf)
    mark_word(pdf, "SECRETWORD")
    pdf.add_redaction(0, [(72, 300, 172, 400)])
    real = PdfDocument._redact_pass

    def lazy(page, items, images, graphics, text):  # an engine that leaves the text in place
        real(page, items, images, graphics, pymupdf.PDF_REDACT_TEXT_NONE)

    monkeypatch.setattr(PdfDocument, "_redact_pass", staticmethod(lazy))
    position = pdf._pos
    with pytest.raises(RedactionError):
        pdf.apply_redactions()
    monkeypatch.undo()
    # rolled back completely: marks, text and picture are as they were
    assert pdf._pos == position and pdf.redaction_marks() == {0: 2}
    assert [a["type"] for a in pdf.annotations(0)] == ["Redact", "Redact"]
    assert "SECRETWORD" in [w[4] for w in pdf.words(0)]
    assert pdf.render(0, 1.0).pixel(100, 350) == (0, 200, 0) and not pdf.can_redo()
    assert pdf.apply_redactions() == (2, 1)  # and the real thing still works afterwards
    assert pdf.clear_redactions() == 0


def test_clear_redaction_marks(tight_pdf):
    pdf = PdfDocument(tight_pdf)
    mark_word(pdf, "ALPHA")
    pdf.add_redaction(0, [(72, 300, 172, 400)])
    pdf.add_note(0, (300, 600), "stays", RED)
    assert pdf.clear_redactions() == 2
    assert [a["type"] for a in pdf.annotations(0)] == ["Text"] and pdf.apply_redactions() == (0, 0)
    pdf.undo()
    assert pdf.redaction_marks() == {0: 2}


def test_selection_ranges_run_across_pages(tmp_path):
    path = str(tmp_path / "gaps.pdf")
    doc = pymupdf.open()
    for text in ("", "alpha beta gamma", "", "delta epsilon", ""):  # blank pages around and between
        page = doc.new_page()
        if text:
            page.insert_text((72, 100), text, fontsize=12)
            page.insert_text((72, 130), "second line", fontsize=12)
    doc.save(path)
    doc.close()
    pdf = PdfDocument(path)
    first, last = pdf.text_bounds()
    assert first == (1, 0) and last == (3, 3)
    assert pdf.range_text(first, last) == "alpha beta gamma\nsecond line\ndelta epsilon\nsecond line"
    spans = pdf.range_spans(first, last)
    assert [pno for pno, _ in spans] == [1, 3] and [len(rects) for _, rects in spans] == [2, 2]
    # part of one page to part of another, with an empty page in between
    start, end = pdf.word_position(1, (130, 98)), pdf.word_position(3, (80, 98))
    assert pdf.range_text(start, end) == "gamma\nsecond line\ndelta"
    assert pdf.range_rects(start, end, 2) == [] and pdf.range_rects(start, end, 0) == []
    # a position on a page without text selects nothing there
    assert pdf.range_text(pdf.word_position(0, (10, 10)), pdf.word_position(1, (75, 98))) == "alpha"
    assert pdf.range_text((2, 0), pdf.page_end(2)) == ""
    blank = str(tmp_path / "blank.pdf")
    doc = pymupdf.open()
    doc.new_page()
    doc.save(blank)
    doc.close()
    assert PdfDocument(blank).text_bounds() is None


def test_batch_makes_several_edits_one_undo_step(pdf_path):
    pdf = PdfDocument(pdf_path)
    pdf.add_note(0, (300, 300), "before", RED)
    with pdf.batch("highlight"):
        for pno, rects in pdf.range_spans(*pdf.text_bounds()):
            pdf.add_markup(pno, "highlight", rects, (1, 1, 0))
    assert [[a["type"] for a in pdf.annotations(p)] for p in range(3)] == [["Text", "Highlight"], ["Highlight"], ["Highlight"]]
    pdf.undo()
    assert [len(pdf.annotations(p)) for p in range(3)] == [1, 0, 0] and pdf.can_undo()
    pdf.redo()
    assert [len(pdf.annotations(p)) for p in range(3)] == [2, 1, 1]
    # if anything in a batch fails, none of it stays
    position = pdf._pos
    with pytest.raises(RuntimeError):
        with pdf.batch("underline"):
            pdf.add_markup(1, "underline", [(72, 130, 200, 145)], RED)
            raise RuntimeError("stop")
    assert pdf._pos == position and [len(pdf.annotations(p)) for p in range(3)] == [2, 1, 1]
    pdf.save()
    assert reopen_types(pdf_path, 2)[0] == ["Highlight"]
