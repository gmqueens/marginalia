"""Main window: tabs, toolbars, menus and everything that ties them together."""
from __future__ import annotations

import json
import os

from PySide6.QtCore import QPointF, QRectF, QSettings, QSizeF, QStandardPaths, Qt, QUrl
from PySide6.QtGui import QAction, QActionGroup, QColor, QGuiApplication, QKeySequence, QPainter
from PySide6.QtPrintSupport import QPrintDialog, QPrinter
from PySide6.QtWidgets import (
    QColorDialog,
    QComboBox,
    QDialog,
    QDockWidget,
    QDoubleSpinBox,
    QFileDialog,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPushButton,
    QSizePolicy,
    QSpinBox,
    QStackedWidget,
    QTabWidget,
    QToolBar,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from . import __version__, images
from .document import PasswordRequired, PdfDocument, RedactionError
from .icons import icon, swatch
from .sidebar import Sidebar
from .signature import CreateSignatureDialog, ManageSignaturesDialog, SignatureStore
from .view import DEFAULT_COLORS, MARKUP, SHAPES, PdfView, pixmap_to_qimage

APP_NAME = "Marginalia"
ZOOM_PRESETS = ["Fit Width", "Fit Page", "50%", "75%", "100%", "125%", "150%", "200%", "300%", "400%"]
PALETTE = ["#ffe14d", "#8be28b", "#7cc7ff", "#ff9ecf", "#ffb020", "#e02424", "#1a56db", "#1f9d55", "#111111"]

# (tool, menu label, icon, shortcut)
TOOL_DEFS = [
    ("select", "&Select", "select", "V"),
    ("highlight", "&Highlight", "highlight", "H"),
    ("underline", "&Underline", "underline", "U"),
    ("strikeout", "Stri&kethrough", "strikeout", "K"),
    ("note", "Sticky &Note", "note", "N"),
    ("text", "Add &Text", "text", "T"),
    ("ink", "&Draw", "ink", "D"),
    ("rect", "&Rectangle", "rect", "R"),
    ("ellipse", "&Ellipse", "ellipse", "O"),
    ("line", "&Line", "line", "L"),
    ("arrow", "&Arrow", "arrow", "A"),
    ("redact", "Reda&ct", "redact", "X"),
]


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.settings = QSettings()
        self.store = SignatureStore()
        self.colors = {
            tool: QColor(self.settings.value(f"colors/{tool}", default))
            for tool, default in DEFAULT_COLORS.items()
        }
        self.style = {
            "width": float(self.settings.value("style/width", 2.0)),
            "fontsize": float(self.settings.value("style/fontsize", 12.0)),
        }
        self.tool = "select"
        self._warned_signed: set[str] = set()

        self.tabs = QTabWidget()
        self.tabs.setDocumentMode(True)
        self.tabs.setTabsClosable(True)
        self.tabs.setMovable(True)
        self.tabs.tabCloseRequested.connect(self.close_tab)
        self.tabs.currentChanged.connect(self._tab_changed)

        self.stack = QStackedWidget()
        self.stack.addWidget(self._welcome_page())
        self.stack.addWidget(self.tabs)
        self.setCentralWidget(self.stack)

        self.sidebar = Sidebar()
        self.dock = QDockWidget("Navigation", self)
        self.dock.setObjectName("sidebar")
        self.dock.setWidget(self.sidebar)
        self.dock.setFeatures(QDockWidget.DockWidgetFeature.DockWidgetMovable)
        self.addDockWidget(Qt.DockWidgetArea.LeftDockWidgetArea, self.dock)

        self._build_actions()
        self._build_toolbars()
        self._build_menus()
        self.statusBar()
        self.setAcceptDrops(True)
        self.resize(1200, 860)
        geometry = self.settings.value("window/geometry")
        if geometry:
            self.restoreGeometry(geometry)
        state = self.settings.value("window/state")
        if state:
            self.restoreState(state)
        self._sync()

    # ---------------------------------------------------------------- setup
    def _welcome_page(self) -> QWidget:
        page = QWidget()
        title = QLabel(APP_NAME)
        font = title.font()
        font.setPointSizeF(font.pointSizeF() * 2.2)
        font.setBold(True)
        title.setFont(font)
        hint = QLabel("Open a PDF to read, annotate and sign it.\nYou can also drop files anywhere on this window.")
        hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        button = QPushButton("Open PDF…")
        button.clicked.connect(self.open_dialog)
        layout = QVBoxLayout(page)
        layout.addStretch(2)
        for widget in (title, hint, button):
            layout.addWidget(widget, 0, Qt.AlignmentFlag.AlignHCenter)
            layout.addSpacing(10)
        layout.addStretch(3)
        return page

    def _action(self, text, slot, shortcut=None, icon_name=None, tip=None) -> QAction:
        action = QAction(text, self)
        if icon_name:
            action.setIcon(icon(icon_name))
        if shortcut:
            action.setShortcut(QKeySequence(shortcut))
        label = text.replace("&", "").rstrip("…")
        if shortcut and not isinstance(shortcut, QKeySequence.StandardKey):
            label += f" ({shortcut})"
        action.setToolTip(tip or label)
        action.triggered.connect(lambda *_: slot())
        return action

    def _build_actions(self) -> None:
        Std = QKeySequence.StandardKey
        a = self._action
        self.act_open = a("&Open…", self.open_dialog, Std.Open, "open")
        self.act_save = a("&Save", self.save, Std.Save, "save")
        self.act_save_as = a("Save &As…", self.save_as, "Ctrl+Shift+S")
        self.act_print = a("&Print…", self.print_document, Std.Print, "print")
        self.act_close = a("&Close Tab", lambda: self.close_tab(self.tabs.currentIndex()), "Ctrl+W")
        self.act_quit = a("&Quit", self.close, "Ctrl+Q")

        self.act_undo = a("&Undo", lambda: self._with_view(PdfView.undo), Std.Undo, "undo")
        self.act_redo = a("&Redo", lambda: self._with_view(PdfView.redo), "Ctrl+Shift+Z", "redo")
        self.act_copy = a("&Copy", lambda: self._with_view(PdfView.copy_selection), Std.Copy)
        self.act_select_all = a("Select &All", lambda: self._with_view(PdfView.select_all), Std.SelectAll)
        self.act_paste = a("&Paste Picture", self.paste, Std.Paste)
        self.act_insert_image = a(
            "&Picture…", self.insert_image_dialog, "I", "image", "Add a picture from a file (I)"
        )
        self.act_delete_page = a("Delete Pa&ge", self.delete_page, None, "trash")
        self.act_apply_redactions = a("Appl&y Redactions…", self.apply_redactions, "Ctrl+Shift+R")
        self.act_clear_redactions = a("Clear Redaction &Marks", self.clear_redactions)
        self.act_delete = a("&Delete Annotation", lambda: self._with_view(PdfView.delete_selected_annot))
        self.act_find = a("&Find…", self._focus_search, Std.Find, "search")
        self.act_find_next = a("Find &Next", lambda: self.find(True), "F3")
        self.act_find_prev = a("Find Pre&vious", lambda: self.find(False), "Shift+F3")
        self.act_author = a("Annotation &Author…", self._set_author)

        self.act_zoom_in = a("Zoom &In", lambda: self._with_view(PdfView.zoom_in), "Ctrl+=", "zoomin")
        self.act_zoom_out = a("Zoom &Out", lambda: self._with_view(PdfView.zoom_out), "Ctrl+-", "zoomout")
        self.act_actual = a("&Actual Size", lambda: self._with_view(lambda v: v.set_zoom(1.0)), "Ctrl+0")
        self.act_fit_width = a("Fit &Width", lambda: self._with_view(PdfView.fit_width), "Ctrl+1", "fitwidth")
        self.act_fit_page = a("Fit &Page", lambda: self._with_view(PdfView.fit_page), "Ctrl+2", "fitpage")
        self.act_prev = a("Pre&vious Page", lambda: self._step_page(-1), None, "up", "Previous page")
        self.act_next = a("&Next Page", lambda: self._step_page(1), None, "down", "Next page")
        self.act_sidebar = a("&Sidebar", self._toggle_sidebar, "F9", "sidebar")
        self.act_sidebar.setCheckable(True)
        self.act_sidebar.setChecked(True)
        self.act_fullscreen = a("&Full Screen", self._toggle_fullscreen, "F11")

        self.tool_group = QActionGroup(self)
        self.tool_actions: dict[str, QAction] = {}
        for tool, label, icon_name, key in TOOL_DEFS:
            action = a(label, lambda t=tool: self.set_tool(t), key, icon_name)
            action.setCheckable(True)
            self.tool_group.addAction(action)
            self.tool_actions[tool] = action
        self.tool_actions["select"].setChecked(True)

        self.act_sign = a("&Sign…", self.sign, "Ctrl+Shift+G", "sign", "Place a signature (Ctrl+Shift+G)")
        self.act_new_signature = a("&New Signature…", self.new_signature)
        self.act_manage_signatures = a("&Manage Signatures…", self.manage_signatures)

        self._doc_actions = [
            self.act_save, self.act_save_as, self.act_print, self.act_close, self.act_find,
            self.act_find_next, self.act_find_prev, self.act_zoom_in, self.act_zoom_out,
            self.act_actual, self.act_fit_width, self.act_fit_page, self.act_prev, self.act_next,
            self.act_sign, self.act_select_all, self.act_paste, self.act_insert_image, self.act_apply_redactions,
            self.act_clear_redactions, *self.tool_actions.values(),
        ]  # fmt: skip

    def _build_toolbars(self) -> None:
        main = QToolBar("Main")
        main.setObjectName("main-toolbar")
        main.setMovable(False)
        self.addToolBar(main)
        main.addActions([self.act_open, self.act_save, self.act_print])
        main.addSeparator()
        main.addActions([self.act_undo, self.act_redo])
        main.addSeparator()
        main.addAction(self.act_sidebar)
        main.addActions([self.act_prev, self.act_next])
        self.page_spin = QSpinBox()
        self.page_spin.setKeyboardTracking(False)
        self.page_spin.setMinimumWidth(64)
        self.page_spin.setToolTip("Go to page")
        self.page_spin.valueChanged.connect(self._page_spin_changed)
        self.page_total = QLabel(" / 0 ")
        main.addWidget(self.page_spin)
        main.addWidget(self.page_total)
        main.addSeparator()
        main.addAction(self.act_zoom_out)
        self.zoom_box = QComboBox()
        self.zoom_box.setEditable(True)
        self.zoom_box.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.zoom_box.addItems(ZOOM_PRESETS)
        self.zoom_box.setMinimumWidth(110)
        self.zoom_box.setToolTip("Zoom")
        self.zoom_box.activated.connect(lambda _: self._zoom_box_changed())
        self.zoom_box.lineEdit().returnPressed.connect(self._zoom_box_changed)
        main.addWidget(self.zoom_box)
        main.addActions([self.act_zoom_in, self.act_fit_width, self.act_fit_page])
        spacer = QWidget()
        spacer.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        main.addWidget(spacer)
        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("Find in document")
        self.search_edit.setClearButtonEnabled(True)
        self.search_edit.setMaximumWidth(260)
        self.search_edit.addAction(icon("search"), QLineEdit.ActionPosition.LeadingPosition)
        self.search_edit.returnPressed.connect(lambda: self.find(True))
        self.search_edit.textChanged.connect(self._search_text_changed)
        main.addWidget(self.search_edit)

        self.addToolBarBreak()
        tools = QToolBar("Annotate")
        tools.setObjectName("annotate-toolbar")
        tools.setMovable(False)
        tools.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.addToolBar(tools)
        for tool, *_ in TOOL_DEFS:
            if tool == "redact":
                continue  # gets a button with a menu, below
            tools.addAction(self.tool_actions[tool])
            if tool in SHAPES:  # their icons say it all, and the toolbar stays short
                tools.widgetForAction(self.tool_actions[tool]).setToolButtonStyle(
                    Qt.ToolButtonStyle.ToolButtonIconOnly
                )
            if tool in ("select", "strikeout", "ink"):
                tools.addSeparator()
        tools.addSeparator()
        tools.addAction(self.act_insert_image)
        self.redact_button = QToolButton()
        self.redact_button.setDefaultAction(self.tool_actions["redact"])
        self.redact_button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.redact_button.setPopupMode(QToolButton.ToolButtonPopupMode.MenuButtonPopup)
        redact_menu = QMenu(self.redact_button)
        redact_menu.addActions([self.act_apply_redactions, self.act_clear_redactions])
        self.redact_button.setMenu(redact_menu)
        tools.addWidget(self.redact_button)
        tools.addSeparator()
        self.color_button = QToolButton()
        self.color_button.setToolTip("Colour for the current tool")
        self.color_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        menu = QMenu(self.color_button)
        for value in PALETTE:
            menu.addAction(swatch(QColor(value)), value, lambda v=value: self._set_color(QColor(v)))
        menu.addSeparator()
        menu.addAction("More Colours…", self._pick_color)
        self.color_button.setMenu(menu)
        tools.addWidget(self.color_button)
        self.width_spin = QDoubleSpinBox()
        self.width_spin.setRange(0.5, 12.0)
        self.width_spin.setSingleStep(0.5)
        self.width_spin.setDecimals(1)
        self.width_spin.setSuffix(" pt")
        self.width_spin.setToolTip("Line width for drawing and shapes")
        self.width_spin.setValue(self.style["width"])
        self.width_spin.valueChanged.connect(self._width_changed)
        tools.addWidget(self.width_spin)
        tools.addSeparator()
        self.sign_button = QToolButton()
        self.sign_button.setDefaultAction(self.act_sign)
        self.sign_button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.sign_button.setPopupMode(QToolButton.ToolButtonPopupMode.MenuButtonPopup)
        self.sign_menu = QMenu(self.sign_button)
        self.sign_menu.aboutToShow.connect(lambda: self._fill_sign_menu(self.sign_menu))
        self.sign_button.setMenu(self.sign_menu)
        tools.addWidget(self.sign_button)

    def _build_menus(self) -> None:
        bar = self.menuBar()
        m = bar.addMenu("&File")
        m.addAction(self.act_open)
        self.recent_menu = m.addMenu("Open &Recent")
        self.recent_menu.aboutToShow.connect(self._fill_recent_menu)
        m.addSeparator()
        m.addActions([self.act_save, self.act_save_as])
        m.addSeparator()
        m.addAction(self.act_print)
        m.addSeparator()
        m.addActions([self.act_close, self.act_quit])

        m = bar.addMenu("&Edit")
        m.addActions([self.act_undo, self.act_redo])
        m.addSeparator()
        m.addActions([self.act_select_all, self.act_copy, self.act_paste, self.act_delete])
        m.addSeparator()
        m.addAction(self.act_delete_page)
        m.addSeparator()
        m.addActions([self.act_find, self.act_find_next, self.act_find_prev])
        m.addSeparator()
        m.addAction(self.act_author)

        m = bar.addMenu("&View")
        m.addActions([self.act_zoom_in, self.act_zoom_out, self.act_actual, self.act_fit_width, self.act_fit_page])
        m.addSeparator()
        m.addActions([self.act_prev, self.act_next])
        m.addSeparator()
        m.addActions([self.act_sidebar, self.act_fullscreen])

        m = bar.addMenu("&Annotate")
        m.addActions(list(self.tool_actions.values()))
        m.addSeparator()
        m.addAction(self.act_insert_image)
        m.addSeparator()
        m.addActions([self.act_apply_redactions, self.act_clear_redactions])

        m = bar.addMenu("&Sign")
        m.aboutToShow.connect(lambda menu=m: self._fill_sign_menu(menu))

        m = bar.addMenu("&Help")
        m.addAction("&About", self._about)

    # ---------------------------------------------------------------- state
    def view(self) -> PdfView | None:
        widget = self.tabs.currentWidget()
        return widget if isinstance(widget, PdfView) else None

    def views(self) -> list[PdfView]:
        return [self.tabs.widget(i) for i in range(self.tabs.count())]

    def _with_view(self, fn) -> None:
        view = self.view()
        if view is not None:
            fn(view)

    def _sync(self) -> None:
        """Bring every control in line with the current tab."""
        view = self.view()
        has = view is not None
        self.stack.setCurrentIndex(1 if self.tabs.count() else 0)
        for action in self._doc_actions:
            action.setEnabled(has)
        for widget in (self.page_spin, self.zoom_box, self.search_edit, self.color_button, self.width_spin):
            widget.setEnabled(has)
        self.act_undo.setEnabled(has and view.pdf.can_undo())
        self.act_redo.setEnabled(has and view.pdf.can_redo())
        self.act_save.setEnabled(has and view.pdf.modified)
        self.act_copy.setEnabled(has)
        self.act_delete.setEnabled(has)
        self.act_delete_page.setEnabled(has and view.pdf.page_count > 1)
        for i, v in enumerate(self.views()):
            self.tabs.setTabText(i, ("● " if v.pdf.modified else "") + v.pdf.name)
            self.tabs.setTabToolTip(i, v.pdf.path)
        if has:
            star = "*" if view.pdf.modified else ""
            self.setWindowTitle(f"{view.pdf.name}{star} — {APP_NAME}")
            self.page_spin.blockSignals(True)
            self.page_spin.setRange(1, max(1, view.pdf.page_count))
            self.page_spin.setValue(view.current_page() + 1)
            self.page_spin.blockSignals(False)
            self.page_total.setText(f" / {view.pdf.page_count} ")
            self._show_zoom(view)
        else:
            self.setWindowTitle(APP_NAME)
            self.page_total.setText(" / 0 ")
        self._show_color()

    def _show_zoom(self, view: PdfView) -> None:
        text = {"width": "Fit Width", "page": "Fit Page"}.get(view.zoom_mode, f"{round(view.zoom * 100)}%")
        self.zoom_box.blockSignals(True)
        self.zoom_box.setEditText(text)
        self.zoom_box.blockSignals(False)

    def _show_color(self) -> None:
        tool = self.tool if self.tool in self.colors else "highlight"
        self.color_button.setIcon(swatch(self.colors[tool], 18))

    def _tab_changed(self) -> None:
        view = self.view()
        self.sidebar.set_view(view)
        if view is not None:
            view.set_tool(self.tool)
            view.setFocus()
        self._sync()

    # ----------------------------------------------------------------- files
    def open_dialog(self) -> None:
        folder = self.settings.value("last_dir", "") or QStandardPaths.writableLocation(
            QStandardPaths.StandardLocation.DocumentsLocation
        )
        paths, _ = QFileDialog.getOpenFileNames(self, "Open PDF", folder, "PDF documents (*.pdf);;All files (*)")
        for path in paths:
            self.open_file(path)

    def open_file(self, path: str) -> bool:
        if path.startswith("file:"):
            path = QUrl(path).toLocalFile()
        path = os.path.abspath(path)
        for i, v in enumerate(self.views()):
            if v.pdf.path == path:
                self.tabs.setCurrentIndex(i)
                return True
        author = self.settings.value("author", "") or None
        password = None
        while True:
            try:
                pdf = PdfDocument(path, password, author)
                break
            except PasswordRequired:
                prompt = "This document is protected. Password:" if password is None else "Wrong password. Try again:"
                password, ok = QInputDialog.getText(self, os.path.basename(path), prompt, QLineEdit.EchoMode.Password)
                if not ok:
                    return False
            except Exception as exc:
                QMessageBox.warning(self, "Open PDF", f"Could not open\n{path}\n\n{exc}")
                return False
        view = PdfView(pdf, self.colors, self.style)
        view.pageChanged.connect(lambda p, v=view: self._page_changed(v, p))
        view.zoomChanged.connect(lambda _, v=view: self._zoom_changed(v))
        view.documentChanged.connect(lambda p, v=view: self._document_changed(v, p))
        view.pagesChanged.connect(lambda v=view: self._pages_changed(v))
        view.applyRedactionsRequested.connect(self.apply_redactions)
        view.toolChanged.connect(self._tool_changed_in_view)
        view.message.connect(lambda text: self.statusBar().showMessage(text, 6000))
        index = self.tabs.addTab(view, pdf.name)
        self.tabs.setCurrentIndex(index)
        self._sync()
        last_page = self._positions().get(path)
        if last_page:
            view.goto_page(int(last_page))
        self._remember_recent(path)
        self.settings.setValue("last_dir", os.path.dirname(path))
        return True

    def _positions(self) -> dict:
        try:
            return json.loads(self.settings.value("positions", "{}"))
        except (TypeError, ValueError):
            return {}

    def _remember_position(self, view: PdfView) -> None:
        positions = self._positions()
        positions.pop(view.pdf.path, None)
        positions[view.pdf.path] = view.current_page()
        while len(positions) > 200:
            positions.pop(next(iter(positions)))
        self.settings.setValue("positions", json.dumps(positions))

    def _recent(self) -> list[str]:
        value = self.settings.value("recent", [])
        if isinstance(value, str):
            value = [value]
        return [p for p in (value or []) if p]

    def _remember_recent(self, path: str) -> None:
        recent = [p for p in self._recent() if p != path]
        self.settings.setValue("recent", [path] + recent[:11])

    def _fill_recent_menu(self) -> None:
        self.recent_menu.clear()
        recent = [p for p in self._recent() if os.path.exists(p)]
        for path in recent:
            self.recent_menu.addAction(os.path.basename(path), lambda p=path: self.open_file(p)).setToolTip(path)
        if not recent:
            self.recent_menu.addAction("No recent documents").setEnabled(False)
        self.recent_menu.setToolTipsVisible(True)

    def save(self) -> bool:
        view = self.view()
        return self._save(view, view.pdf.path) if view else False

    def save_as(self) -> bool:
        view = self.view()
        if not view:
            return False
        base, ext = os.path.splitext(view.pdf.path)
        path, _ = QFileDialog.getSaveFileName(self, "Save PDF As", f"{base}-signed{ext}", "PDF documents (*.pdf)")
        if not path:
            return False
        if not path.lower().endswith(".pdf"):
            path += ".pdf"
        return self._save(view, path)

    def _save(self, view: PdfView, path: str) -> bool:
        view.commit_signature()
        pdf = view.pdf
        pending = sum(pdf.redaction_marks().values())
        if pending:  # a mark looks final to the hurried eye, and is anything but
            self.tabs.setCurrentWidget(view)
            marks = "1 redaction mark that has" if pending == 1 else f"{pending} redaction marks that have"
            answer = self._ask(
                "Redactions Not Applied",
                f"“{pdf.name}” has {marks} not been applied. What is marked is still in the "
                "document and anyone who opens the saved file can read it.",
                ["Apply and Save", "Save With Marks", "Cancel"],
            )
            if answer == "Apply and Save":
                if not self.apply_redactions(confirm=False):
                    return False
            elif answer != "Save With Marks":
                return False
        if pdf.has_digital_signatures and pdf.path not in self._warned_signed:
            answer = QMessageBox.warning(
                self,
                "Digitally Signed Document",
                "This PDF carries a certificate-based digital signature. Saving changes will "
                "invalidate that signature.\n\nSave anyway?",
                QMessageBox.StandardButton.Save | QMessageBox.StandardButton.Cancel,
            )
            if answer != QMessageBox.StandardButton.Save:
                return False
            self._warned_signed.add(pdf.path)
        try:
            pdf.save(path)
        except Exception as exc:
            QMessageBox.critical(self, "Save", f"Could not save\n{path}\n\n{exc}")
            return False
        view.reload()
        self._remember_recent(pdf.path)
        self.statusBar().showMessage(f"Saved {pdf.path}", 6000)
        self._sync()
        return True

    def _confirm_close(self, view: PdfView) -> bool:
        if view.is_placing_signature():
            view.cancel_signature()
        if not view.pdf.modified:
            return True
        self.tabs.setCurrentWidget(view)
        B = QMessageBox.StandardButton
        answer = QMessageBox.question(
            self, "Unsaved Changes", f"Save changes to “{view.pdf.name}” before closing?",
            B.Save | B.Discard | B.Cancel, B.Save,
        )  # fmt: skip
        if answer == B.Save:
            return self._save(view, view.pdf.path)
        return answer == B.Discard

    def close_tab(self, index: int) -> bool:
        view = self.tabs.widget(index)
        if view is None or not self._confirm_close(view):
            return False
        self._remember_position(view)
        self.tabs.removeTab(self.tabs.indexOf(view))
        view.pdf.close()
        view.deleteLater()
        self._sync()
        return True

    def closeEvent(self, event) -> None:
        for view in self.views():
            if not self._confirm_close(view):
                event.ignore()
                return
            self._remember_position(view)
        self.settings.setValue("window/geometry", self.saveGeometry())
        self.settings.setValue("window/state", self.saveState())
        event.accept()

    def dragEnterEvent(self, event) -> None:
        if any(u.isLocalFile() for u in event.mimeData().urls()):
            event.acceptProposedAction()

    def dropEvent(self, event) -> None:
        for url in event.mimeData().urls():
            if not url.isLocalFile():
                continue
            path = url.toLocalFile()
            if self.view() is not None and images.is_image_file(path):
                self._insert_image(images.from_file(path))  # a picture dropped onto the page
            else:
                self.open_file(path)

    def print_document(self) -> None:
        view = self.view()
        if not view:
            return
        pdf = view.pdf
        printer = QPrinter(QPrinter.PrinterMode.HighResolution)
        printer.setDocName(pdf.name)
        dialog = QPrintDialog(printer, self)
        dialog.setMinMax(1, pdf.page_count)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        first = printer.fromPage() or 1
        last = printer.toPage() or pdf.page_count
        painter = QPainter(printer)
        try:
            for n, pno in enumerate(range(first - 1, last)):
                if n:
                    printer.newPage()
                img = pixmap_to_qimage(pdf.render(pno, 200 / 72))
                area = QRectF(painter.viewport())
                size = QSizeF(img.size()).scaled(area.size(), Qt.AspectRatioMode.KeepAspectRatio)
                origin = QPointF(area.center().x() - size.width() / 2, area.center().y() - size.height() / 2)
                painter.drawImage(QRectF(origin, size), img)
        finally:
            painter.end()

    # --------------------------------------------------------- view signals
    def _page_changed(self, view: PdfView, pno: int) -> None:
        if view is self.view():
            self.page_spin.blockSignals(True)
            self.page_spin.setValue(pno + 1)
            self.page_spin.blockSignals(False)
            self.sidebar.set_current_page(pno)

    def _zoom_changed(self, view: PdfView) -> None:
        if view is self.view():
            self._show_zoom(view)

    def _document_changed(self, view: PdfView, pno: int) -> None:
        if view is self.view():
            self.sidebar.refresh(pno)
        self._sync()

    def _pages_changed(self, view: PdfView) -> None:
        if view is self.view():
            self.sidebar.set_view(view)  # thumbnails, outline and comments all shift
        self._sync()

    def _tool_changed_in_view(self, tool: str) -> None:
        self.tool = tool
        self.tool_actions[tool].setChecked(True)
        self._show_color()

    # -------------------------------------------------------------- controls
    def set_tool(self, tool: str) -> None:
        self.tool = tool
        self.tool_actions[tool].setChecked(True)
        self._with_view(lambda v: v.set_tool(tool))
        self._show_color()
        hints = {
            "highlight": "Drag across text to highlight it",
            "underline": "Drag across text to underline it",
            "strikeout": "Drag across text to strike it through",
            "note": "Click where the sticky note should go",
            "text": "Click where the text should start",
            "ink": "Draw freehand on the page",
            "redact": "Drag across text, or drag a box over anything else, to mark it for redaction",
        }
        if tool in hints:
            self.statusBar().showMessage(hints[tool] + " — Esc returns to Select", 6000)

    def _set_color(self, color: QColor) -> None:
        tool = self.tool if self.tool in self.colors else "highlight"
        self.colors[tool] = color
        self.settings.setValue(f"colors/{tool}", color.name())
        self._show_color()

    def _pick_color(self) -> None:
        tool = self.tool if self.tool in self.colors else "highlight"
        color = QColorDialog.getColor(self.colors[tool], self, "Annotation Colour")
        if color.isValid():
            self._set_color(color)

    def _width_changed(self, value: float) -> None:
        self.style["width"] = value
        self.settings.setValue("style/width", value)

    def _page_spin_changed(self, value: int) -> None:
        self._with_view(lambda v: v.goto_page(value - 1))

    def _step_page(self, step: int) -> None:
        self._with_view(lambda v: v.goto_page(v.current_page() + step))

    def _zoom_box_changed(self) -> None:
        view = self.view()
        if not view:
            return
        text = self.zoom_box.currentText().strip().lower()
        if text == "fit width":
            view.fit_width()
        elif text == "fit page":
            view.fit_page()
        else:
            try:
                view.set_zoom(float(text.rstrip("%").strip()) / 100.0)
            except ValueError:
                self._show_zoom(view)
        view.setFocus()

    def _toggle_sidebar(self) -> None:
        self.dock.setVisible(self.act_sidebar.isChecked())

    def _toggle_fullscreen(self) -> None:
        if self.isFullScreen():
            self.showNormal()
        else:
            self.showFullScreen()

    def _focus_search(self) -> None:
        self.search_edit.setFocus()
        self.search_edit.selectAll()

    def _search_text_changed(self, text: str) -> None:
        if not text:
            self._with_view(PdfView.clear_search)

    def find(self, forward: bool = True) -> None:
        view = self.view()
        text = self.search_edit.text()
        if not view or not text.strip():
            return
        if not view.find(text, forward):
            self.statusBar().showMessage(f"No matches for “{text.strip()}”", 6000)

    def _set_author(self) -> None:
        current = self.settings.value("author", "") or (self.view().pdf.author if self.view() else "")
        name, ok = QInputDialog.getText(
            self, "Annotation Author", "Name stored with the comments you add:", text=current
        )
        if ok and name.strip():
            self.settings.setValue("author", name.strip())
            for view in self.views():
                view.pdf.author = name.strip()

    # ---------------------------------------------------- pictures and pages
    def _insert_image(self, picture) -> None:
        view = self.view()
        if view is None:
            return
        if picture is None:
            self.statusBar().showMessage("That picture could not be read", 6000)
            return
        self.set_tool("select")
        view.insert_image(*picture)
        view.setFocus()

    def paste(self) -> None:
        if self.view() is None:
            return
        picture = images.from_mime(QGuiApplication.clipboard().mimeData())
        if picture is None:
            self.statusBar().showMessage("There is no picture on the clipboard to paste", 6000)
            return
        self._insert_image(picture)

    def insert_image_dialog(self) -> None:
        if self.view() is None:
            return
        folder = self.settings.value("last_image_dir", "") or QStandardPaths.writableLocation(
            QStandardPaths.StandardLocation.PicturesLocation
        )
        path, _ = QFileDialog.getOpenFileName(self, "Add Picture", folder, images.file_filter())
        if path:
            self.settings.setValue("last_image_dir", os.path.dirname(path))
            self._insert_image(images.from_file(path))

    def _ask(self, title: str, text: str, buttons: list[str]) -> str | None:
        """A warning with custom buttons; the last one is the way out."""
        box = QMessageBox(QMessageBox.Icon.Warning, title, text, QMessageBox.StandardButton.NoButton, self)
        made = {}
        for label in buttons:
            last = label == buttons[-1]
            role = QMessageBox.ButtonRole.RejectRole if last else QMessageBox.ButtonRole.AcceptRole
            made[box.addButton(label, role)] = label
            if last:
                box.setEscapeButton(next(reversed(made)))
                box.setDefaultButton(next(reversed(made)))
        box.exec()
        return made.get(box.clickedButton())

    def apply_redactions(self, confirm: bool = True) -> bool:
        view = self.view()
        if view is None:
            return False
        marks = view.pdf.redaction_marks()
        count = sum(marks.values())
        if not count:
            self.statusBar().showMessage(
                "Nothing is marked for redaction — mark text or areas with the Redact tool first", 6000
            )
            return False
        what = "the redaction mark" if count == 1 else f"the {count} redaction marks"
        where = "" if len(marks) == 1 else f" on {len(marks)} pages"
        if confirm and self._ask(
            "Apply Redactions",
            f"Remove everything under {what}{where}?\n\n"
            "Marked text, the marked parts of images, and drawings, comments, pictures, links and "
            "form fields that a mark touches are deleted from the document, not just covered.\n\n"
            "You can undo this until you save. After saving it cannot be brought back.",
            ["Redact", "Cancel"],
        ) != "Redact":
            return False
        try:
            view.apply_redactions()
        except RedactionError as exc:
            QMessageBox.critical(self, "Apply Redactions", str(exc))
            return False
        self.set_tool("select")
        done = "1 redaction" if count == 1 else f"{count} redactions"
        self.statusBar().showMessage(f"Applied {done} — save the document to make it permanent", 8000)
        return True

    def clear_redactions(self) -> None:
        view = self.view()
        if view is not None:
            count = view.clear_redactions()
            text = f"Removed {count} redaction mark{'s' if count != 1 else ''}" if count else "There are no redaction marks"
            self.statusBar().showMessage(text, 6000)

    def delete_page(self) -> None:
        """Delete the pages selected in the Pages panel (or the one in view)."""
        view = self.view()
        if view is not None:
            view.delete_pages(self.sidebar.selected_pages() or [view.current_page()])

    # ------------------------------------------------------------ signatures
    def _fill_sign_menu(self, menu: QMenu) -> None:
        menu.clear()
        has_view = self.view() is not None
        for i, path in enumerate(self.store.paths(), 1):
            action = menu.addAction(self.store.preview(path), f"Signature {i}", lambda p=path: self._place(p))
            action.setEnabled(has_view)
        if not menu.isEmpty():
            menu.addSeparator()
        menu.addAction(self.act_new_signature)
        menu.addAction(self.act_manage_signatures)

    def _place(self, path: str) -> None:
        view = self.view()
        if view:
            self.set_tool("select")
            view.begin_signature(self.store.read(path))
            view.setFocus()

    def sign(self) -> None:
        """Toolbar button: use the only signature, or let the user choose."""
        paths = self.store.paths()
        if not paths:
            self.new_signature()
        elif len(paths) == 1:
            self._place(paths[0])
        else:
            self.manage_signatures()

    def new_signature(self) -> None:
        dialog = CreateSignatureDialog(self)
        if dialog.exec() == QDialog.DialogCode.Accepted and dialog.png:
            self._place(self.store.add(dialog.png))

    def manage_signatures(self) -> None:
        dialog = ManageSignaturesDialog(self.store, self)
        if dialog.exec() == QDialog.DialogCode.Accepted and dialog.chosen:
            self._place(dialog.chosen)

    def _about(self) -> None:
        QMessageBox.about(
            self,
            f"About {APP_NAME}",
            f"<b>{APP_NAME}</b> {__version__}<br>Read, annotate and sign PDF documents on Linux."
            "<br><br>Built with Qt (PySide6) and PyMuPDF.",
        )
