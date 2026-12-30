# Marginalia

A PDF reader, annotator, redactor and signer for the Linux desktop. Built with Qt
(PySide6) and PyMuPDF; runs natively on Wayland and X11.

## What it does

**Read**
- Continuous scrolling, tabs, page thumbnails, document outline
- Zoom with Ctrl+scroll, touchpad pinch, fit width / fit page; crisp on HiDPI
- Search across the document, select and copy text, follow links
- Select text over as many pages as you like: drag past the top or bottom edge and the
  view scrolls along, turn the mouse wheel while holding the button, or click where the
  selection should start, scroll, and Shift+click where it should end. Ctrl+A selects
  all the text in the document
- Remembers the page you were on in each file; opens password-protected PDFs
- Print through the system print dialog

**Annotate** — standard PDF annotations that other readers also show
- Highlight, underline, strikethrough (drag across text, or select then right-click)
- Sticky notes, typed text, freehand drawing, rectangle, ellipse, line, arrow
- Pictures: paste one from the clipboard (Ctrl+V), add one from a file or drop
  it onto the page, then drag it to move and drag a corner to resize. A picture
  stays adjustable after saving.
- Pick a colour per tool; move, edit or delete annotations; full undo/redo
- A Comments panel listing every annotation in the document

**Pages**
- Delete pages from the Pages panel: select one or several thumbnails
  (Ctrl/Shift+click), then press Delete or right-click. Undo brings them back
  until the next save.

**Redact** — removes content from the file; it does not just cover it
- Mark what has to go with the Redact tool: drag across text to mark exactly
  that text, or drag a box over anything else (part of a scan, a picture, a
  form field). Marks show as red crossed boxes and remove nothing yet.
- *Apply Redactions* then deletes what is marked: the text, the marked pixels
  of images, and any drawing, comment, picture, link or form field a mark
  touches. A filled bar is left in its place (black, or the colour you pick).
- The result is checked before it is kept. If the marked text cannot be
  removed reliably, nothing is changed and you are told.
- Applying can be undone until you save. Saving with marks that were never
  applied asks first, because a mark alone hides nothing.

**Sign**
- Draw a signature, type one, or import a photo/scan (paper background removed)
- Signatures are saved for reuse; place one with a click, drag to move, drag a
  corner to resize, Enter to apply
- This is a visual signature stamped into the page. It is not a
  certificate-based (cryptographic) digital signature.

## Install

```bash
./install.sh
```

This installs into `~/.local/share/marginalia` (no root needed), adds a
launcher to the app grid and registers Marginalia for PDF files. Use
`./install.sh --default` to also make it the default PDF application, and
`./install.sh --uninstall` to remove it.

Requires Python 3.10+ with the `venv` module (`sudo apt install python3-venv`
on Debian/Ubuntu).

## Run from a checkout

```bash
python3 -m venv .venv && .venv/bin/pip install -e ".[test]"
.venv/bin/marginalia some.pdf
.venv/bin/python -m pytest
```

## Keyboard

| Action | Keys |
| --- | --- |
| Open / Save / Save As / Print | Ctrl+O / Ctrl+S / Ctrl+Shift+S / Ctrl+P |
| Undo / Redo | Ctrl+Z / Ctrl+Shift+Z |
| Find, next, previous | Ctrl+F, F3, Shift+F3 |
| Select all text / copy the selection | Ctrl+A / Ctrl+C |
| Extend the selection to the mouse | Shift+click |
| Zoom in / out / actual / fit width / fit page | Ctrl+= / Ctrl+- / Ctrl+0 / Ctrl+1 / Ctrl+2 |
| Select, Highlight, Underline, Strikethrough | V, H, U, K |
| Note, Text, Draw | N, T, D |
| Rectangle, Ellipse, Line, Arrow | R, O, L, A |
| Paste a picture / add one from a file | Ctrl+V / I |
| Redact tool / apply redactions | X / Ctrl+Shift+R |
| Sign | Ctrl+Shift+G |
| Back to Select / cancel | Esc |
| Delete selected annotation or picture | Delete |
| Delete the pages selected in the Pages panel | Delete (in the panel) |
| Sidebar / full screen | F9 / F11 |

Middle-button drag pans the page.

## Where things are kept

- Saved signatures: `~/.local/share/Marginalia/Marginalia/signatures` (owner-only)
- Settings and recent files: `~/.config/Marginalia/Marginalia.conf`

## Notes

- Saving rewrites the file atomically (temp file, then rename). The undo
  history ends at each save.
- Redaction works on what is on the pages. It does not look at the document's
  properties (title, author), its outline titles or attached files. A drawn
  box removes every vector shape it touches as a whole, which can take a table
  rule or a background with it. After a word is redacted, the rest of that
  line can close up by about the width of a space.
- Saving changes to a PDF that already carries a certificate-based signature
  invalidates that signature; Marginalia warns before doing so.

## Licence

Marginalia is free software, released under the GNU Affero General Public
License, version 3 or (at your option) any later version. See
[LICENSE](LICENSE). It comes with no warranty.

It builds on PyMuPDF (AGPL-3.0, or a commercial licence from Artifex) and
PySide6 / Qt for Python (LGPL-3.0).
