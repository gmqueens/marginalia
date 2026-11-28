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
