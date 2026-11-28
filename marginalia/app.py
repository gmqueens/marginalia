"""Application entry point.

Only one instance runs per user: opening another PDF from the file manager
hands the path to the running window, which shows it in a new tab.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

from PySide6.QtCore import QCoreApplication, QUrl
from PySide6.QtGui import QIcon
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import QApplication

from . import __version__

DATA_DIR = Path(__file__).parent / "data"


def _server_name() -> str:
    return f"marginalia-{os.getuid()}"


def _send_to_running_instance(paths: list[str]) -> bool:
    socket = QLocalSocket()
    socket.connectToServer(_server_name())
    if not socket.waitForConnected(300):
        return False
    socket.write(("\n".join(paths) + "\n").encode())
    socket.waitForBytesWritten(1000)
    socket.disconnectFromServer()
    return True


def _listen(window) -> QLocalServer:
    QLocalServer.removeServer(_server_name())  # clear a stale socket from a crash
    server = QLocalServer(window)
    server.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)

    def on_connection() -> None:
        socket = server.nextPendingConnection()
        socket.waitForReadyRead(1000)
        for line in bytes(socket.readAll().data()).decode(errors="replace").splitlines():
            if line.strip():
                window.open_file(line.strip())
        socket.deleteLater()
        window.showNormal()
        window.raise_()
        window.activateWindow()

    server.newConnection.connect(on_connection)
    server.listen(_server_name())
    return server


def main(argv: list[str] | None = None) -> int:
    QCoreApplication.setOrganizationName("Marginalia")
    QCoreApplication.setApplicationName("Marginalia")
    QCoreApplication.setApplicationVersion(__version__)
    app = QApplication(sys.argv if argv is None else argv)
    app.setDesktopFileName("marginalia")  # ties the window to its launcher on Wayland
    app.setWindowIcon(QIcon(str(DATA_DIR / "marginalia.svg")))

    paths = []
    for arg in app.arguments()[1:]:
        if arg.startswith("-"):
            continue
        path = QUrl(arg).toLocalFile() if arg.startswith("file:") else arg
        paths.append(os.path.abspath(path))

    if _send_to_running_instance(paths):
        return 0

    from .mainwindow import MainWindow

    window = MainWindow()
    _listen(window)
    window.show()
    for path in paths:
        window.open_file(path)
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
