"""SideDock entry point with single-instance IPC guard."""

from __future__ import annotations

import sys

from PySide6.QtCore import Qt
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import QApplication

from clipboard_manager import ClipboardService
from config import ConfigStore
from dock_window import DockWindow
from screenshot_tool import show_toast

SERVER_NAME = "SideDock_SingleInstance_v1"


def notify_existing_instance() -> bool:
    """If another SideDock instance is already running, ask it to reveal the Dock."""
    sock = QLocalSocket()
    sock.connectToServer(SERVER_NAME)
    if sock.waitForConnected(250):
        sock.write(b"SHOW")
        sock.flush()
        sock.waitForBytesWritten(250)
        sock.disconnectFromServer()
        return True
    return False


def main() -> int:
    QApplication.setHighDpiScaleFactorRoundingPolicy(
        Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
    )
    app = QApplication(sys.argv)
    app.setApplicationName("SideDock")
    app.setQuitOnLastWindowClosed(False)

    if notify_existing_instance():
        return 0

    # Start IPC server for future single-instance notifications
    QLocalServer.removeServer(SERVER_NAME)
    server = QLocalServer(app)
    server.listen(SERVER_NAME)

    store = ConfigStore()
    clipboard_service = ClipboardService(max_items=store.settings.max_clipboard_items)
    dock = DockWindow(store, clipboard_service)

    def on_new_connection() -> None:
        conn = server.nextPendingConnection()
        if conn is None:
            return
        conn.waitForReadyRead(200)
        msg = bytes(conn.readAll()).decode("utf-8", errors="ignore").strip()
        conn.close()
        if msg == "SHOW":
            dock.show_dock()

    server.newConnection.connect(on_new_connection)

    # Brief non-intrusive startup toast so user knows SideDock is ready on the right edge
    if "--silent" not in sys.argv:
        show_toast("SideDock 已就绪：鼠标移至屏幕最右侧并点击即可呼出", duration_ms=3200)

    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
