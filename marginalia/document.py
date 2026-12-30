"""PDF document model.

Wraps a PyMuPDF document and owns every edit, the undo/redo journal and
saving. Nothing in here touches Qt, so it can be tested headlessly.

Coordinates are PDF points in the page's *displayed* orientation (origin at
the top-left). Pages that carry a /Rotate flag are de-rotated the first time
they are edited so that display and annotation coordinates agree.

Redaction is a two-step affair, as in other PDF editors: areas are first
*marked* (standard Redact annotations, shown as red crossed boxes) and the
marked content is only removed from the document when the marks are applied.
"""
from __future__ import annotations

import getpass
import os
import shutil
import tempfile
from contextlib import contextmanager

import pymupdf

#: Annotation types whose rectangle can simply be moved.
MOVABLE = {"Text", "FreeText", "Square", "Circle", "Stamp"}
#: Annotation types that can also be resized (by dragging a corner).
RESIZABLE = {"Stamp"}
#: Subject stored with a redaction mark that was made by selecting text.
TEXT_MARK = "marginalia:text"

_MARKUP = {
    "highlight": "add_highlight_annot",
    "underline": "add_underline_annot",
    "strikeout": "add_strikeout_annot",
}


class PasswordRequired(Exception):
    """The PDF is encrypted and no (or a wrong) password was supplied."""


class RedactionError(Exception):
    """Marked content could not be removed reliably; nothing was changed."""


class PdfDocument:
    def __init__(self, path: str, password: str | None = None, author: str | None = None):
        self.path = os.path.abspath(path)
        self.password = password
        self.author = author or getpass.getuser()
        self._load()

    # ------------------------------------------------------------------ load
    def _load(self) -> None:
        doc = pymupdf.open(self.path)
        if not doc.is_pdf:
            doc.close()
            raise ValueError("Only PDF files are supported.")
        if doc.needs_pass and not (self.password and doc.authenticate(self.password)):
            doc.close()
            raise PasswordRequired(self.path)
        self.doc = doc
        try:
            doc.journal_enable()
            self._journal = True
        except Exception:
            self._journal = False
        self._reader = None  # pristine second handle, see _text_page()
        self._reader_pages: dict[int, int] = {}  # page xref -> page number in it
        self._batching = False  # inside batch(): edits join one undo step
        self._pos = 0  # number of applied operations
        self._saved = 0  # value of _pos at the last save
        self._words: dict[int, list] = {}
        self._links: dict[int, list] = {}
        self.sizes = [(p.rect.width, p.rect.height) for p in doc]

    def close(self) -> None:
        if self._reader is not None:
            self._reader.close()
            self._reader = None
        self.doc.close()

    def _text_page(self, pno: int):
        """The page to extract text from.

        PyMuPDF briefly rewrites /Rotate while extracting text from a rotated
        page, which the undo journal forbids outside an operation. A page
        that is still rotated has never been edited (editing de-rotates it),
        so its text can safely come from an untouched second handle.
        """
        page = self.doc[pno]
        if not (page.rotation and self._journal):
            return page
        if self._reader is None:
            self._reader = pymupdf.open(self.path)
            if self._reader.needs_pass:
                self._reader.authenticate(self.password)
            self._reader_pages = {
                self._reader.page_xref(i): i for i in range(self._reader.page_count)
            }
        # Pages may have been deleted since the file was read, so look the
        # page up by its object number rather than its position.
        original = self._reader_pages.get(self.doc.page_xref(pno))
        return page if original is None else self._reader[original]

    # ------------------------------------------------------------ properties
    @property
    def page_count(self) -> int:
        return len(self.sizes)

    @property
    def modified(self) -> bool:
        return self._pos != self._saved

    @property
    def name(self) -> str:
        return os.path.basename(self.path)

    @property
    def has_digital_signatures(self) -> bool:
        try:
            return self.doc.get_sigflags() > 0
        except Exception:
            return False

    def toc(self) -> list:
        try:
            return self.doc.get_toc()
        except Exception:
            return []

    # -------------------------------------------------------------- reading
    def render(self, pno: int, scale: float, clip=None) -> pymupdf.Pixmap:
        """Render a page (or just the *clip* rectangle of it) at *scale*."""
        return self.doc[pno].get_pixmap(
            matrix=pymupdf.Matrix(scale, scale), clip=pymupdf.Rect(clip) if clip else None, alpha=False
        )

    def words(self, pno: int) -> list:
        words = self._words.get(pno)
        if words is None:
            page = self._text_page(pno)
            words = page.get_text("words")
            if page.rotation:  # extraction reports unrotated coordinates
                m = page.rotation_matrix
                words = [tuple(pymupdf.Rect(w[:4]) * m) + tuple(w[4:]) for w in words]
            self._words[pno] = words
        return words

    def links(self, pno: int) -> list:
        links = self._links.get(pno)
        if links is None:
            links = []
            page = self.doc[pno]
            m = page.rotation_matrix
            for ln in page.get_links():
                links.append(
                    {
                        "rect": tuple(ln["from"] * m),
                        "page": ln.get("page", -1) if ln["kind"] == pymupdf.LINK_GOTO else -1,
                        "uri": ln.get("uri", "") if ln["kind"] == pymupdf.LINK_URI else "",
                    }
                )
            self._links[pno] = links
        return links

    def link_at(self, pno: int, pt) -> dict | None:
        x, y = pt
        for ln in self.links(pno):
            r = ln["rect"]
            if r[0] <= x <= r[2] and r[1] <= y <= r[3] and (ln["page"] >= 0 or ln["uri"]):
                return ln
        return None

    def search(self, pno: int, text: str) -> list:
        page = self._text_page(pno)
        m = page.rotation_matrix
        return [tuple(r * m) for r in page.search_for(text)]

    # ------------------------------------------------------- text selection
    @staticmethod
    def _dist2(w, x: float, y: float) -> float:
        dx = max(w[0] - x, 0.0, x - w[2])
        dy = max(w[1] - y, 0.0, y - w[3])
        return dx * dx + dy * dy

    def word_at(self, pno: int, pt, tolerance: float = 1.5) -> int | None:
        x, y = pt
        for i, w in enumerate(self.words(pno)):
            if w[0] - tolerance <= x <= w[2] + tolerance and w[1] - tolerance <= y <= w[3] + tolerance:
                return i
        return None

    def nearest_word(self, pno: int, pt) -> int | None:
        words = self.words(pno)
        if not words:
            return None
        x, y = pt
        return min(range(len(words)), key=lambda i: self._dist2(words[i], x, y))

    def text_selection(self, pno: int, a, b) -> tuple[list, str]:
        """Words between points *a* and *b* in reading order.

        Returns one rectangle per text line plus the selected text.
        """
        ia, ib = self.nearest_word(pno, a), self.nearest_word(pno, b)
        if ia is None or ib is None:
            return [], ""
        return self._lines(pno, *sorted((ia, ib)))

    def _lines(self, pno: int, lo: int, hi: int) -> tuple[list, str]:
        """Words *lo* to *hi* of a page as one rectangle per line, plus their text."""
        lines: list = []
        for w in self.words(pno)[lo : hi + 1]:
            key = (w[5], w[6])
            if lines and lines[-1][0] == key:
                r = lines[-1][1]
                r[0], r[1] = min(r[0], w[0]), min(r[1], w[1])
                r[2], r[3] = max(r[2], w[2]), max(r[3], w[3])
                lines[-1][2].append(w[4])
            else:
                lines.append([key, [w[0], w[1], w[2], w[3]], [w[4]]])
        rects = [tuple(ln[1]) for ln in lines]
        text = "\n".join(" ".join(ln[2]) for ln in lines)
        return rects, text

    # A selection that may run over several pages is a pair of positions,
    # each a (page, word index); the text between them, inclusive, is selected.
    def word_position(self, pno: int, pt) -> tuple[int, int]:
        """The position of the word nearest to a point on a page."""
        index = self.nearest_word(pno, pt)
        return (pno, 0 if index is None else index)

    def page_end(self, pno: int) -> tuple[int, int]:
        """The position of the last word on a page."""
        return (pno, max(0, len(self.words(pno)) - 1))

    def text_bounds(self) -> tuple | None:
        """Positions of the first and the last word in the document, or None
        if it has no text at all (a scan without a text layer, say)."""
        pages = range(self.page_count)
        first = next((p for p in pages if self.words(p)), None)
        if first is None:
            return None
        last = next(p for p in reversed(pages) if self.words(p))
        return (first, 0), self.page_end(last)

    def _range_slice(self, start, end, pno: int) -> tuple[int, int] | None:
        if not start[0] <= pno <= end[0]:
            return None
        count = len(self.words(pno))
        lo = start[1] if pno == start[0] else 0
        hi = min(end[1] if pno == end[0] else count - 1, count - 1)
        return (lo, hi) if lo <= hi else None

    def range_rects(self, start, end, pno: int) -> list:
        """Line rectangles of the part of a selection that lies on page *pno*."""
        part = self._range_slice(start, end, pno)
        return self._lines(pno, *part)[0] if part else []

    def range_spans(self, start, end) -> list:
        """A selection as [(page, line rectangles)], pages without any left out."""
        spans = ((pno, self.range_rects(start, end, pno)) for pno in range(start[0], end[0] + 1))
        return [(pno, rects) for pno, rects in spans if rects]

    def range_text(self, start, end) -> str:
        parts = []
        for pno in range(start[0], end[0] + 1):
            part = self._range_slice(start, end, pno)
            if part:
                parts.append(self._lines(pno, *part)[1])
        return "\n".join(parts)

    # ---------------------------------------------------------- annotations
    def annotations(self, pno: int) -> list[dict]:
        page = self.doc[pno]
        rot = page.rotation_matrix
        out = []
        for a in page.annots():
            kind = a.type[1]
            if kind == "Popup":
                continue
            info = a.info
            out.append(
                {
                    "xref": a.xref,
                    "type": kind,
                    "rect": tuple(a.rect * rot),
                    "content": info.get("content", "") or "",
                    "author": info.get("title", "") or "",
                }
            )
        return out

    def annot_at(self, pno: int, pt, tolerance: float = 2.0) -> dict | None:
        x, y = pt
        for a in reversed(self.annotations(pno)):
            r = a["rect"]
            if r[0] - tolerance <= x <= r[2] + tolerance and r[1] - tolerance <= y <= r[3] + tolerance:
                return a
        return None

    # --------------------------------------------------------------- editing
    @contextmanager
    def batch(self, name: str):
        """Make every edit inside the block one single undoable step."""
        if self._batching:
            yield
            return
        with self._journal_op(name):
            self._batching = True
            try:
                yield
            finally:
                self._batching = False

    @contextmanager
    def _journal_op(self, name: str):
        """Run one undoable edit of any kind."""
        if self._batching:  # part of a bigger step that is already open
            yield
            return
        if self._journal:
            self.doc.journal_start_op(name)
        try:
            yield
        except BaseException:
            if self._journal:
                self._abandon_op()
            self._words.clear()
            self._links.clear()
            raise
        if self._journal:
            self.doc.journal_stop_op()
        if self._pos < self._saved:
            self._saved = -1  # the saved state is no longer reachable
        self._pos += 1

    def _abandon_op(self) -> None:
        """Roll back the edit in progress, leaving no trace in the history."""
        try:
            pdf = pymupdf._as_pdf_document(self.doc)
            pymupdf.mupdf.pdf_abandon_operation(pdf)
            pymupdf.mupdf.pdf_sync_open_pages(pdf)  # loaded pages must forget the edit too
        except Exception:  # not available: at least close the operation
            self.doc.journal_stop_op()

    @contextmanager
    def _op(self, name: str, pno: int):
        """Run one undoable edit on page *pno*; yields the (de-rotated) page."""
        with self._journal_op(name):
            page = self.doc[pno]
            if page.rotation:
                page.remove_rotation()
            yield page
        self._words.pop(pno, None)
        self._links.pop(pno, None)

    def _pages_changed(self) -> None:
        """Pages were added or removed: everything keyed by page number is stale."""
        self.sizes = [(p.rect.width, p.rect.height) for p in self.doc]
        self._words.clear()
        self._links.clear()

    def _finish(self, annot, color=None, width: float | None = None, fill=None) -> int:
        if color is not None or fill is not None:
            annot.set_colors(stroke=color, fill=fill)
        if width is not None:
            annot.set_border(width=width)
        annot.set_info(title=self.author)
        annot.update()
        return annot.xref

    @staticmethod
    def _line_quad(rect) -> pymupdf.Quad:
        """Quad for one line of text, oriented along the reading direction.

        MuPDF pads markup along the quad's baseline, so a line that runs up
        the page (clearly taller than wide) gets a quad turned to match.
        """
        r = pymupdf.Rect(rect)
        if r.height > 2.5 * r.width:
            return pymupdf.Quad(r.bl, r.tl, r.br, r.tr)
        return r.quad

    def add_markup(self, pno: int, kind: str, rects: list, color) -> int:
        quads = [self._line_quad(r) for r in rects]
        with self._op(kind, pno) as page:
            annot = getattr(page, _MARKUP[kind])(quads=quads)
            return self._finish(annot, color)

    def add_note(self, pno: int, pt, text: str, color) -> int:
        with self._op("note", pno) as page:
            annot = page.add_text_annot(pymupdf.Point(pt), text, icon="Note")
            return self._finish(annot, color)

    def add_freetext(self, pno: int, pt, text: str, fontsize: float, color) -> int:
        lines = text.split("\n")
        width = max(pymupdf.get_text_length(ln, "helv", fontsize) for ln in lines) + 8
        height = len(lines) * fontsize * 1.25 + 6
        x, y = pt
        pw, ph = self.sizes[pno]
        x = max(0.0, min(x, pw - width))
        y = max(0.0, min(y, ph - height))
        rect = pymupdf.Rect(x, y, x + width, y + height)
        with self._op("text", pno) as page:
            annot = page.add_freetext_annot(
                rect, text, fontsize=fontsize, fontname="helv", text_color=color
            )
            annot.set_info(title=self.author)
            annot.update()
            return annot.xref

    def add_ink(self, pno: int, strokes: list, color, width: float) -> int:
        with self._op("draw", pno) as page:
            annot = page.add_ink_annot([[tuple(p) for p in s] for s in strokes])
            return self._finish(annot, color, width)

    def add_shape(self, pno: int, kind: str, a, b, color, width: float) -> int:
        with self._op(kind, pno) as page:
            if kind in ("rect", "ellipse"):
                rect = pymupdf.Rect(a, b).normalize()
                annot = page.add_rect_annot(rect) if kind == "rect" else page.add_circle_annot(rect)
                return self._finish(annot, color, width)
            annot = page.add_line_annot(pymupdf.Point(a), pymupdf.Point(b))
            if kind == "arrow":
                annot.set_line_ends(pymupdf.PDF_ANNOT_LE_NONE, pymupdf.PDF_ANNOT_LE_CLOSED_ARROW)
                return self._finish(annot, color, width, fill=color)
            return self._finish(annot, color, width)

    def insert_signature(self, pno: int, rect, png: bytes) -> None:
        """Stamp a signature image into the page content (not an annotation)."""
        with self._op("signature", pno) as page:
            page.insert_image(pymupdf.Rect(rect), stream=png, keep_proportion=True, overlay=True)

    def add_image(self, pno: int, rect, data: bytes) -> int:
        """Place an image (PNG, JPEG, ...) on the page as a stamp annotation,
        which keeps it movable and resizable afterwards."""
        try:  # checked first: an edit that fails half-way cannot be undone
            pymupdf.Pixmap(data)
        except Exception:
            raise ValueError("This image format is not supported.") from None
        with self._op("image", pno) as page:
            annot = page.add_stamp_annot(pymupdf.Rect(rect), stamp=data)
            annot.set_info(title=self.author)
            annot.update()
            # MuPDF labels every picture "Image Stamp"; that is not a comment.
            self.doc.xref_set_key(annot.xref, "Contents", "null")
            return annot.xref

    def delete_annot(self, pno: int, xref: int) -> None:
        with self._op("delete", pno) as page:
            page.delete_annot(page.load_annot(xref))

    def move_annot(self, pno: int, xref: int, dx: float, dy: float) -> None:
        with self._op("move", pno) as page:
            annot = page.load_annot(xref)
            annot.set_rect(annot.rect + (dx, dy, dx, dy))
            annot.update()

    def resize_annot(self, pno: int, xref: int, rect) -> None:
        with self._op("resize", pno) as page:
            annot = page.load_annot(xref)
            annot.set_rect(pymupdf.Rect(rect))
            annot.update()

    def set_annot_content(self, pno: int, xref: int, text: str) -> None:
        with self._op("edit", pno) as page:
            annot = page.load_annot(xref)
            annot.set_info(content=text)
            annot.update()

    # ------------------------------------------------------------- redaction
    def add_redaction(self, pno: int, rects: list, fill=(0.0, 0.0, 0.0), text: bool = False) -> list[int]:
        """Mark areas for redaction; nothing is removed until the marks are applied.

        *text* says the rectangles are lines of selected text: applying such
        a mark removes exactly the characters inside it, whereas a drawn box
        removes everything it touches.
        """
        xrefs = []
        with self._op("mark for redaction", pno) as page:
            for rect in rects:
                annot = page.add_redact_annot(pymupdf.Rect(rect), fill=fill, cross_out=True)
                annot.set_info(title=self.author, subject=TEXT_MARK if text else "")
                annot.update()
                xrefs.append(annot.xref)
        return xrefs

    def _has_annots(self, pno: int) -> bool:
        return self.doc.xref_get_key(self.doc.page_xref(pno), "Annots")[0] != "null"

    def redaction_marks(self) -> dict[int, int]:
        """Number of redaction marks waiting to be applied, by page."""
        marks = {}
        for pno in range(self.doc.page_count):
            if not self._has_annots(pno):
                continue
            count = sum(1 for _ in self.doc[pno].annots(types=[pymupdf.PDF_ANNOT_REDACT]))
            if count:
                marks[pno] = count
        return marks

    def clear_redactions(self) -> int:
        """Drop every redaction mark without redacting anything."""
        marks = self.redaction_marks()
        if marks:
            with self._journal_op("clear redaction marks"):
                for pno in marks:
                    page = self.doc[pno]
                    for xref in [a.xref for a in page.annots(types=[pymupdf.PDF_ANNOT_REDACT])]:
                        page.delete_annot(page.load_annot(xref))
        return sum(marks.values())

    def apply_redactions(self) -> tuple[int, int]:
        """Remove everything under the redaction marks, on every page.

        Returns (marks applied, pages affected). It is one undoable step;
        if any page cannot be redacted reliably the whole step is rolled
        back and RedactionError is raised.
        """
        marks = self.redaction_marks()
        if marks:
            with self._journal_op("redact"):
                for pno in marks:
                    page = self.doc[pno]
                    if page.rotation:
                        page.remove_rotation()
                    self._redact_page(page)
            self._words.clear()
            self._links.clear()
        return sum(marks.values()), len(marks)

    @staticmethod
    def _chars(page) -> list:
        """Every character on the page, in content order: (char, centre, box)."""
        chars = []
        for block in page.get_text("rawdict", flags=pymupdf.TEXT_PRESERVE_WHITESPACE)["blocks"]:
            for line in block.get("lines", ()):
                for span in line["spans"]:
                    for ch in span["chars"]:
                        box = pymupdf.Rect(ch["bbox"])
                        chars.append((ch["c"], (box.tl + box.br) / 2, box))
        return chars

    @staticmethod
    def _letters(chars) -> list:
        return [c[0] for c in chars if not c[0].isspace()]

    @staticmethod
    def _within(letters: list, allowed: list) -> bool:
        """Is *letters* what is left of *allowed* after taking some away?"""
        rest = iter(allowed)
        return all(letter in rest for letter in letters)

    @staticmethod
    def _redact_pass(page, items: list, images: int, graphics: int, text: int) -> None:
        if not items:
            return
        for rect, fill in items:
            page.add_redact_annot(rect, fill=fill, cross_out=False)
        page.apply_redactions(images=images, graphics=graphics, text=text)

    def _redact_page(self, page) -> None:
        R = pymupdf
        failed = RedactionError(
            f"The text marked on page {page.number + 1} could not be removed reliably, so nothing was "
            "redacted. Drawing a redaction box over it instead may work."
        )
        marks = []  # (area, fill colour, made by selecting text?)
        for annot in page.annots(types=[R.PDF_ANNOT_REDACT]):
            fill = (annot.colors or {}).get("fill") or (0.0, 0.0, 0.0)
            marks.append((R.Rect(annot.rect), tuple(fill), annot.info.get("subject") == TEXT_MARK))
        areas = [m[0] for m in marks]

        def marked(rect) -> bool:
            return any(R.Rect(rect).intersects(area) for area in areas)

        # The marks themselves go, and so does everything else lying on a
        # marked area: comments, pictures, form fields and links would
        # otherwise survive on top of the black box.
        for xref in [a.xref for a in page.annots() if a.type[0] == R.PDF_ANNOT_REDACT or marked(a.rect)]:
            page.delete_annot(page.load_annot(xref))
        for widget in [w for w in page.widgets() if marked(w.rect)]:
            page.delete_widget(widget)
        for link in [ln for ln in page.get_links() if marked(ln["from"])]:
            page.delete_link(link)

        # --- marks made by selecting text: remove exactly those characters
        chars = self._chars(page)
        images = [R.Rect(info["bbox"]) for info in page.get_image_info()]
        doomed: set[int] = set()
        slivers, bars, boxes = [], [], []
        for area, fill, is_text in marks:
            inside = [i for i, c in enumerate(chars) if c[1] in area] if is_text else []
            if not inside:
                boxes.append((area, fill))
                continue
            # MuPDF 1.28 forgets the width of the first character it removes
            # from the middle of a string, which pulls the rest of the line
            # to the left. Taking the space before the word along keeps
            # that slip down to the width of a space.
            first = inside[0]
            if first and chars[first - 1][0].isspace() and abs(chars[first - 1][2].x1 - chars[first][2].x0) < 0.5:
                inside.insert(0, first - 1)
            doomed.update(inside)
            # MuPDF removes every character whose box a redaction touches,
            # and the boxes of neighbouring lines overlap. So the text goes
            # with a sliver through the centres of just these characters...
            xs = [chars[i][1].x for i in inside]
            ys = [chars[i][1].y for i in inside]
            slivers.append((R.Rect(min(xs) - 0.3, min(ys) - 0.5, max(xs) + 0.3, max(ys) + 0.5), False))
            # ...and the visible bar is laid down separately, without
            # touching any text.
            bars.append([R.Rect(area), fill, any(area.intersects(img) for img in images)])

        if slivers:
            self._redact_pass(page, slivers, R.PDF_REDACT_IMAGE_NONE, R.PDF_REDACT_LINE_ART_NONE, R.PDF_REDACT_TEXT_REMOVE)
            expected = self._letters(c for i, c in enumerate(chars) if i not in doomed)
            chars = self._chars(page)
            if self._letters(chars) != expected:  # never trust, always check
                # Some glyphs (Type 3 fonts) are not where their box says.
                # Redacting the whole marked area gets those too, at the
                # price of nicking a tightly set neighbouring line.
                whole = [(rect, False) for rect, _, _ in bars]
                self._redact_pass(
                    page, whole, R.PDF_REDACT_IMAGE_NONE, R.PDF_REDACT_LINE_ART_NONE, R.PDF_REDACT_TEXT_REMOVE
                )
                chars = self._chars(page)
                if not self._within(self._letters(chars), expected):
                    raise failed
                expected = self._letters(chars)
            for bar in bars:
                rect, _, over_image = bar
                if over_image:
                    continue  # over a scan the pixels of the whole line must go
                rect.y0 += 0.08 * rect.height  # stay clear of the descenders of the line above
                slipped = [c[2].x0 for c in chars if c[1] in rect and not c[0].isspace()]
                if slipped:  # never hide text that is still in the document
                    rect.x1 = max(rect.x0 + 1.0, min(slipped))
            self._redact_pass(
                page,
                [(rect, fill) for rect, fill, _ in bars],
                R.PDF_REDACT_IMAGE_PIXELS,
                R.PDF_REDACT_LINE_ART_REMOVE_IF_COVERED,
                R.PDF_REDACT_TEXT_NONE,
            )
            chars = self._chars(page)
            if self._letters(chars) != expected:
                raise failed

        # --- drawn boxes: everything they touch goes
        if boxes:
            must_go = {i for i, c in enumerate(chars) if any(c[1] in area for area, _ in boxes)}
            allowed = self._letters(c for i, c in enumerate(chars) if i not in must_go)
            self._redact_pass(
                page, boxes, R.PDF_REDACT_IMAGE_PIXELS, R.PDF_REDACT_LINE_ART_REMOVE_IF_TOUCHED, R.PDF_REDACT_TEXT_REMOVE
            )
            if not self._within(self._letters(self._chars(page)), allowed):
                raise failed

    # ----------------------------------------------------------------- pages
    def delete_pages(self, pnos) -> None:
        """Remove the given pages (0-based). A PDF must keep at least one."""
        pnos = sorted({int(p) for p in pnos})
        if not pnos:
            return
        if pnos[0] < 0 or pnos[-1] >= self.page_count:
            raise IndexError("No such page.")
        if len(pnos) >= self.page_count:
            raise ValueError("A PDF needs at least one page.")
        with self._journal_op("delete pages"):
            self.doc.delete_pages(pnos)
        self._pages_changed()

    # ------------------------------------------------------------- undo/redo
    def can_undo(self) -> bool:
        return self._journal and bool(self.doc.journal_can_do()["undo"])

    def can_redo(self) -> bool:
        return self._journal and bool(self.doc.journal_can_do()["redo"])

    def undo(self) -> bool:
        if not self.can_undo():
            return False
        self.doc.journal_undo()
        self._pos -= 1
        self._after_history()
        return True

    def redo(self) -> bool:
        if not self.can_redo():
            return False
        self.doc.journal_redo()
        self._pos += 1
        self._after_history()
        return True

    def _after_history(self) -> None:
        if self.doc.page_count != len(self.sizes):  # a page deletion was (un)done
            self._pages_changed()
        else:
            self._words.clear()
            self._links.clear()

    # ----------------------------------------------------------------- save
    def save(self, path: str | None = None) -> None:
        """Write the document and reload it from disk.

        MuPDF silently drops later edits when a journalled document is saved
        more than once, so every save is a full write to a temporary file
        that atomically replaces the target, followed by a fresh load. The
        undo history therefore ends at each save.
        """
        target = os.path.abspath(path) if path else self.path
        folder = os.path.dirname(target)
        fd, tmp = tempfile.mkstemp(prefix=".marginalia-", suffix=".pdf", dir=folder)
        os.close(fd)
        try:
            self.doc.save(tmp, garbage=1, deflate=True, encryption=pymupdf.PDF_ENCRYPT_KEEP)
            if os.path.exists(target):
                shutil.copymode(target, tmp)
            else:
                umask = os.umask(0)
                os.umask(umask)
                os.chmod(tmp, 0o666 & ~umask)
            os.replace(tmp, target)
        except Exception:
            if os.path.exists(tmp):
                os.unlink(tmp)
            raise
        self.close()
        self.path = target
        self._load()
