# Marginalia

A PDF reader, annotator and signer for the Linux desktop. Built with Qt
(PySide6) and PyMuPDF; runs natively on Wayland and X11.

## What it does

**Read**
- Continuous scrolling, tabs, page thumbnails, document outline
- Zoom with Ctrl+scroll, touchpad pinch, fit width / fit page; crisp on HiDPI
- Search across the document, select and copy text, follow links
- Remembers the page you were on in each file; opens password-protected PDFs
- Print through the system print dialog

**Annotate** — standard PDF annotations that other readers also show
- Highlight, underline, strikethrough (drag across text, or select then right-click)
- Sticky notes, typed text, freehand drawing, rectangle, ellipse, line, arrow
- Pick a colour per tool; move, edit or delete annotations; full undo/redo
- A Comments panel listing every annotation in the document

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
| Zoom in / out / actual / fit width / fit page | Ctrl+= / Ctrl+- / Ctrl+0 / Ctrl+1 / Ctrl+2 |
| Select, Highlight, Underline, Strikethrough | V, H, U, K |
| Note, Text, Draw | N, T, D |
| Rectangle, Ellipse, Line, Arrow | R, O, L, A |
| Sign | Ctrl+Shift+G |
| Back to Select / cancel | Esc |
| Delete selected annotation | Delete |
| Sidebar / full screen | F9 / F11 |

Middle-button drag pans the page.

## Where things are kept

- Saved signatures: `~/.local/share/Marginalia/Marginalia/signatures` (owner-only)
- Settings and recent files: `~/.config/Marginalia/Marginalia.conf`

## Notes

- Saving rewrites the file atomically (temp file, then rename). The undo
  history ends at each save.
- Saving changes to a PDF that already carries a certificate-based signature
  invalidates that signature; Marginalia warns before doing so.

## Licence

Marginalia is free software, released under the GNU Affero General Public
License, version 3 or (at your option) any later version. See
[LICENSE](LICENSE). It comes with no warranty.

It builds on PyMuPDF (AGPL-3.0, or a commercial licence from Artifex) and
PySide6 / Qt for Python (LGPL-3.0).
