"""Region & full-screen quick screenshot overlay with floating action toolbar."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QPoint, QRect, Qt, QTimer, Signal
from PySide6.QtGui import (
    QColor,
    QCursor,
    QFont,
    QGuiApplication,
    QKeyEvent,
    QMouseEvent,
    QPainter,
    QPen,
    QPixmap,
)
from PySide6.QtWidgets import (
    QApplication,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QWidget,
)


class ToastBanner(QWidget):
    """Lightweight non-focus-stealing toast notification at top center of screen."""

    def __init__(self, text: str, duration_ms: int = 1800) -> None:
        super().__init__(
            None,
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowDoesNotAcceptFocus,
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(16, 10, 16, 10)
        lbl = QLabel(text)
        lbl.setStyleSheet(
            "QLabel { color: #F8FAFC; font-size: 13px; font-weight: 600; "
            "font-family: 'Microsoft YaHei UI', 'Segoe UI', sans-serif; }"
        )
        layout.addWidget(lbl)
        self.adjustSize()

        screen = QGuiApplication.screenAt(QCursor.pos()) or QGuiApplication.primaryScreen()
        geo = screen.availableGeometry()
        x = geo.center().x() - self.width() // 2
        y = geo.top() + 36
        self.move(x, y)

        QTimer.singleShot(duration_ms, self.close)

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setBrush(QColor(22, 26, 36, 236))
        p.setPen(QPen(QColor(56, 189, 248, 130), 1.2))
        p.drawRoundedRect(self.rect().adjusted(1, 1, -1, -1), 12, 12)
        p.end()


_active_toasts: list[ToastBanner] = []


def show_toast(text: str, duration_ms: int = 1800) -> None:
    toast = ToastBanner(text, duration_ms)
    _active_toasts.append(toast)
    toast.destroyed.connect(lambda: _active_toasts.remove(toast) if toast in _active_toasts else None)
    toast.show()


class ScreenshotOverlay(QWidget):
    """Full-screen dimmed overlay allowing drag-to-snip, full-screen capture, copy, and save."""

    finished = Signal()

    def __init__(self, default_save_dir: str) -> None:
        super().__init__(
            None,
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool,
        )
        self._save_dir = default_save_dir
        self._screen = QGuiApplication.screenAt(QCursor.pos()) or QGuiApplication.primaryScreen()
        self._screen_geo = self._screen.geometry()
        self._full_pixmap: QPixmap = self._screen.grabWindow(0)
        self._dpr: float = float(self._full_pixmap.devicePixelRatio() or 1.0)

        self._dragging = False
        self._moving_sel = False
        self._origin = QPoint()
        self._move_offset = QPoint()
        self._selection = QRect()

        self.setGeometry(self._screen_geo)
        self.setCursor(Qt.CursorShape.CrossCursor)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

        self._toolbar = self._build_toolbar()
        self._toolbar.hide()

        self._hint_label = QLabel("拖动鼠标框选截图区域  |  回车/双击复制  |  右键/ESC 取消", self)
        self._hint_label.setStyleSheet(
            "QLabel { background: rgba(15, 23, 42, 215); color: #E2E8F0; "
            "border: 1px solid rgba(255,255,255,35); border-radius: 10px; "
            "padding: 6px 14px; font-size: 12px; font-family: 'Microsoft YaHei UI', sans-serif; }"
        )
        self._hint_label.adjustSize()
        self._hint_label.move((self._screen_geo.width() - self._hint_label.width()) // 2, 22)

    def _build_toolbar(self) -> QWidget:
        bar = QWidget(self)
        bar.setStyleSheet(
            """
            QWidget {
                background-color: rgba(20, 24, 34, 242);
                border: 1px solid rgba(255, 255, 255, 40);
                border-radius: 10px;
            }
            QPushButton {
                background: transparent;
                color: #F1F5F9;
                border: none;
                border-radius: 6px;
                padding: 6px 11px;
                font-size: 12px;
                font-weight: 600;
                font-family: 'Microsoft YaHei UI', 'Segoe UI', sans-serif;
            }
            QPushButton:hover {
                background: rgba(255, 255, 255, 28);
            }
            QPushButton#primaryBtn {
                background: #0284C7;
                color: #FFFFFF;
            }
            QPushButton#primaryBtn:hover {
                background: #0EA5E9;
            }
            QPushButton#cancelBtn:hover {
                background: rgba(239, 68, 68, 170);
            }
            """
        )
        layout = QHBoxLayout(bar)
        layout.setContentsMargins(6, 5, 6, 5)
        layout.setSpacing(4)

        btn_full = QPushButton("全屏", bar)
        btn_full.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_full.clicked.connect(self._select_full_screen)

        btn_save = QPushButton("保存", bar)
        btn_save.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_save.clicked.connect(self._save_selection)

        btn_copy = QPushButton("✓ 复制", bar)
        btn_copy.setObjectName("primaryBtn")
        btn_copy.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_copy.clicked.connect(self._copy_selection)

        btn_cancel = QPushButton("✕", bar)
        btn_cancel.setObjectName("cancelBtn")
        btn_cancel.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_cancel.clicked.connect(self._cancel)

        layout.addWidget(btn_full)
        layout.addWidget(btn_save)
        layout.addWidget(btn_copy)
        layout.addWidget(btn_cancel)
        bar.adjustSize()
        return bar

    def start(self) -> None:
        self.showFullScreen()
        self.raise_()
        self.activateWindow()

    def _cropped_pixmap(self) -> QPixmap:
        rect = self._selection.normalized()
        if rect.width() < 2 or rect.height() < 2:
            return self._full_pixmap
        phys_rect = QRect(
            int(round(rect.x() * self._dpr)),
            int(round(rect.y() * self._dpr)),
            int(round(rect.width() * self._dpr)),
            int(round(rect.height() * self._dpr)),
        ).intersected(self._full_pixmap.rect())
        return self._full_pixmap.copy(phys_rect)

    def _position_toolbar(self) -> None:
        rect = self._selection.normalized()
        if rect.width() < 4 or rect.height() < 4:
            self._toolbar.hide()
            return
        self._toolbar.adjustSize()
        tw, th = self._toolbar.width(), self._toolbar.height()
        x = rect.right() - tw + 1
        x = max(8, min(self.width() - tw - 8, x))
        y = rect.bottom() + 10
        if y + th > self.height() - 8:
            y = rect.top() - th - 10
        if y < 8:
            y = rect.bottom() - th - 10
        self._toolbar.move(x, y)
        self._toolbar.show()
        self._toolbar.raise_()

    def _select_full_screen(self) -> None:
        self._selection = QRect(0, 0, self.width(), self.height())
        self._copy_selection()

    def _copy_selection(self) -> None:
        pm = self._cropped_pixmap()
        QApplication.clipboard().setPixmap(pm)
        self.hide()
        show_toast(f"✓ 截图已复制 ({pm.width()}×{pm.height()})")
        self.finished.emit()
        self.deleteLater()

    def _save_selection(self) -> None:
        pm = self._cropped_pixmap()
        QApplication.clipboard().setPixmap(pm)
        save_dir = Path(self._save_dir)
        save_dir.mkdir(parents=True, exist_ok=True)
        default_name = save_dir / f"Screenshot_{datetime.now().strftime('%Y%m%d_%H%M%S')}.png"
        self.hide()
        file_path, _ = QFileDialog.getSaveFileName(
            None,
            "保存截图",
            str(default_name),
            "PNG 图片 (*.png);;JPEG 图片 (*.jpg)",
        )
        if file_path:
            pm.save(file_path)
            show_toast(f"✓ 截图已保存并复制")
        else:
            show_toast("✓ 截图已复制到剪贴板")
        self.finished.emit()
        self.deleteLater()

    def _cancel(self) -> None:
        self.hide()
        self.finished.emit()
        self.deleteLater()

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        p.drawPixmap(self.rect(), self._full_pixmap)

        # Dark mask over whole screen
        mask_color = QColor(0, 0, 0, 125)
        rect = self._selection.normalized()
        if rect.width() > 2 and rect.height() > 2:
            # Draw 4 dimmed regions around selection to keep selected area crystal clear
            w, h = self.width(), self.height()
            p.fillRect(0, 0, w, rect.top(), mask_color)
            p.fillRect(0, rect.bottom() + 1, w, h - rect.bottom() - 1, mask_color)
            p.fillRect(0, rect.top(), rect.left(), rect.height(), mask_color)
            p.fillRect(rect.right() + 1, rect.top(), w - rect.right() - 1, rect.height(), mask_color)

            # Crisp glowing cyan selection frame
            pen = QPen(QColor("#38BDF8"), 2)
            p.setPen(pen)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRect(rect)

            # Corner anchor dots
            p.setBrush(QColor("#FFFFFF"))
            p.setPen(QPen(QColor("#0284C7"), 1.5))
            r = 4
            for pt in (rect.topLeft(), rect.topRight(), rect.bottomLeft(), rect.bottomRight()):
                p.drawEllipse(pt, r, r)

            # Size badge
            phys_w = int(round(rect.width() * self._dpr))
            phys_h = int(round(rect.height() * self._dpr))
            badge_text = f"{phys_w} × {phys_h}"
            font = QFont("Segoe UI", 9, QFont.Weight.DemiBold)
            p.setFont(font)
            fm = p.fontMetrics()
            bw = fm.horizontalAdvance(badge_text) + 14
            bh = fm.height() + 8
            bx = rect.left()
            by = rect.top() - bh - 6
            if by < 6:
                by = rect.top() + 6
            badge_rect = QRect(bx, by, bw, bh)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(15, 23, 42, 225))
            p.drawRoundedRect(badge_rect, 6, 6)
            p.setPen(QColor("#F8FAFC"))
            p.drawText(badge_rect, Qt.AlignmentFlag.AlignCenter, badge_text)
        else:
            p.fillRect(self.rect(), mask_color)
        p.end()

    def mousePressEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.RightButton:
            self._cancel()
            return
        if event.button() == Qt.MouseButton.LeftButton:
            pos = event.position().toPoint()
            sel = self._selection.normalized()
            if sel.width() > 4 and sel.height() > 4 and sel.contains(pos):
                self._moving_sel = True
                self._move_offset = pos - sel.topLeft()
                self._selection = sel
                self._toolbar.hide()
                self.setCursor(Qt.CursorShape.SizeAllCursor)
            else:
                self._dragging = True
                self._origin = pos
                self._selection = QRect(pos, pos)
                self._toolbar.hide()
                self._hint_label.hide()
            self.update()

    def mouseMoveEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        pos = event.position().toPoint()
        if self._dragging:
            self._selection = QRect(self._origin, pos).normalized()
            self.update()
        elif self._moving_sel:
            new_tl = pos - self._move_offset
            nx = max(0, min(self.width() - self._selection.width(), new_tl.x()))
            ny = max(0, min(self.height() - self._selection.height(), new_tl.y()))
            self._selection.moveTopLeft(QPoint(nx, ny))
            self.update()
        else:
            sel = self._selection.normalized()
            if sel.width() > 4 and sel.height() > 4 and sel.contains(pos):
                self.setCursor(Qt.CursorShape.SizeAllCursor)
            else:
                self.setCursor(Qt.CursorShape.CrossCursor)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self._dragging = False
            self._moving_sel = False
            self.setCursor(Qt.CursorShape.CrossCursor)
            self._position_toolbar()
            self.update()

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            sel = self._selection.normalized()
            if sel.width() > 4 and sel.height() > 4 and sel.contains(event.position().toPoint()):
                self._copy_selection()

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802
        if event.key() == Qt.Key.Key_Escape:
            self._cancel()
        elif event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            if self._selection.normalized().width() > 4:
                self._copy_selection()
        elif event.key() == Qt.Key.Key_S and (event.modifiers() & Qt.KeyboardModifier.ControlModifier):
            if self._selection.normalized().width() > 4:
                self._save_selection()
