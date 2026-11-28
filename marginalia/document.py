"""PDF document model.

Wraps a PyMuPDF document and owns every edit, the undo/redo journal and
saving. Nothing in here touches Qt, so it can be tested headlessly.

Coordinates are PDF points in the page's *displayed* orientation (origin at
the top-left). Pages that carry a /Rotate flag are de-rotated the first time
they are edited so that display and annotation coordinates agree.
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

_MARKUP = {
    "highlight": "add_highlight_annot",
    "underline": "add_underline_annot",
    "strikeout": "add_strikeout_annot",
}


class PasswordRequired(Exception):
    """The PDF is encrypted and no (or a wrong) password was supplied."""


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
        return self._reader[pno]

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
        lo, hi = sorted((ia, ib))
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
    def _op(self, name: str, pno: int):
        """Run one undoable edit on page *pno*; yields the (de-rotated) page."""
        if self._journal:
            self.doc.journal_start_op(name)
        try:
            page = self.doc[pno]
            if page.rotation:
                page.remove_rotation()
            yield page
        finally:
            if self._journal:
                self.doc.journal_stop_op()
        if self._pos < self._saved:
            self._saved = -1  # the saved state is no longer reachable
        self._pos += 1
        self._words.pop(pno, None)
        self._links.pop(pno, None)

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

    def delete_annot(self, pno: int, xref: int) -> None:
        with self._op("delete", pno) as page:
            page.delete_annot(page.load_annot(xref))

    def move_annot(self, pno: int, xref: int, dx: float, dy: float) -> None:
        with self._op("move", pno) as page:
            annot = page.load_annot(xref)
            annot.set_rect(annot.rect + (dx, dy, dx, dy))
            annot.update()

    def set_annot_content(self, pno: int, xref: int, text: str) -> None:
        with self._op("edit", pno) as page:
            annot = page.load_annot(xref)
            annot.set_info(content=text)
            annot.update()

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
        self._words.clear()
        self._links.clear()
        return True

    def redo(self) -> bool:
        if not self.can_redo():
            return False
        self.doc.journal_redo()
        self._pos += 1
        self._words.clear()
        self._links.clear()
        return True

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
