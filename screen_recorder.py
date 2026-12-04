"""Screen recording module: region/fullscreen selector, H.264 MP4 & GIF recording, and floating controls."""

from __future__ import annotations

import ctypes
import queue
import shutil
import tempfile
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path

import cv2
import numpy as np
from PIL import Image
from PySide6.QtCore import QObject, QPoint, QPointF, QRect, Qt, QTimer, Signal
from PySide6.QtGui import (
    QColor,
    QCursor,
    QFont,
    QGuiApplication,
    QImage,
    QKeyEvent,
    QMouseEvent,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QPolygonF,
)
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QPushButton,
    QWidget,
)

from icon_helper import open_file_location
from screenshot_tool import show_toast

WDA_EXCLUDEFROMCAPTURE = 0x00000011
VK_LBUTTON = 0x01


def _exclude_from_capture(widget: QWidget) -> None:
    """Exclude overlay/control widgets from Windows screen capture (Win10 2004+ / Win11)."""
    try:
        hwnd = int(widget.winId())
        ctypes.windll.user32.SetWindowDisplayAffinity(hwnd, WDA_EXCLUDEFROMCAPTURE)
    except Exception:
        pass


def _is_left_mouse_down() -> bool:
    try:
        return bool(ctypes.windll.user32.GetAsyncKeyState(VK_LBUTTON) & 0x8000)
    except Exception:
        return False


def _draw_cursor_on_pixmap(pm: QPixmap, local_pos: QPoint, pressed: bool) -> None:
    """Draw a crisp HiDPI pointer arrow (and subtle click ripple when pressed) onto the captured frame."""
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    x, y = float(local_pos.x()), float(local_pos.y())

    if pressed:
        p.setPen(QPen(QColor(239, 68, 68, 210), 2.0))
        p.setBrush(QColor(239, 68, 68, 55))
        p.drawEllipse(QPointF(x, y), 11.0, 11.0)

    arrow = QPolygonF(
        [
            QPointF(x, y),
            QPointF(x, y + 17.0),
            QPointF(x + 4.3, y + 13.2),
            QPointF(x + 7.6, y + 20.0),
            QPointF(x + 10.2, y + 18.8),
            QPointF(x + 6.8, y + 12.0),
            QPointF(x + 12.2, y + 12.0),
        ]
    )
    p.setPen(QPen(QColor(15, 23, 42, 230), 1.5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
    p.setBrush(QColor(255, 255, 255, 245))
    p.drawPolygon(arrow)
    p.end()


def _format_duration(seconds: float) -> str:
    total = max(0, int(seconds))
    mins, secs = divmod(total, 60)
    hrs, mins = divmod(mins, 60)
    if hrs:
        return f"{hrs:02d}:{mins:02d}:{secs:02d}"
    return f"{mins:02d}:{secs:02d}"


class ClickableToast(QWidget):
    """Toast notification that opens Explorer to the saved recording when clicked."""

    def __init__(self, text: str, file_path: str, duration_ms: int = 4800) -> None:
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
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._file_path = file_path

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
        self.move(geo.center().x() - self.width() // 2, geo.top() + 36)
        QTimer.singleShot(duration_ms, self.close)

    def mousePressEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton and self._file_path:
            open_file_location(self._file_path)
            self.close()

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setBrush(QColor(22, 26, 36, 240))
        p.setPen(QPen(QColor(52, 211, 153, 165), 1.3))
        p.drawRoundedRect(self.rect().adjusted(1, 1, -1, -1), 12, 12)
        p.end()


_active_click_toasts: list[ClickableToast] = []


def show_saved_toast(text: str, file_path: str) -> None:
    t = ClickableToast(text, file_path)
    _active_click_toasts.append(t)
    t.destroyed.connect(lambda: _active_click_toasts.remove(t) if t in _active_click_toasts else None)
    t.show()


class RecordRegionOverlay(QWidget):
    """Dimmed screen selector for picking a recording region or starting full-screen recording."""

    confirmed = Signal(object, QRect, str, bool, bool)  # screen, local_rect, fmt ("mp4"|"gif"), show_cursor, is_fullscreen
    cancelled = Signal()

    def __init__(self, default_fmt: str = "mp4") -> None:
        super().__init__(
            None,
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool,
        )
        self._screen = QGuiApplication.screenAt(QCursor.pos()) or QGuiApplication.primaryScreen()
        self._screen_geo = self._screen.geometry()
        self._full_pixmap: QPixmap = self._screen.grabWindow(0)
        self._dpr: float = float(self._full_pixmap.devicePixelRatio() or 1.0)

        self._fmt = default_fmt
        self._show_cursor = True
        self._dragging = False
        self._moving_sel = False
        self._origin = QPoint()
        self._move_offset = QPoint()
        self._selection = QRect()

        self.setGeometry(self._screen_geo)
        self.setCursor(Qt.CursorShape.CrossCursor)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

        self._top_bar = self._build_top_bar()
        self._top_bar.move((self._screen_geo.width() - self._top_bar.width()) // 2, 22)

        self._sel_bar = self._build_selection_bar()
        self._sel_bar.hide()

    def _bar_qss(self) -> str:
        return """
            QWidget {
                background-color: rgba(20, 24, 34, 242);
                border: 1px solid rgba(255, 255, 255, 40);
                border-radius: 11px;
            }
            QLabel {
                background: transparent;
                border: none;
                color: #CBD5E1;
                font-size: 12px;
                font-family: 'Microsoft YaHei UI', 'Segoe UI', sans-serif;
            }
            QPushButton {
                background: rgba(255, 255, 255, 12);
                color: #F1F5F9;
                border: 1px solid transparent;
                border-radius: 7px;
                padding: 5px 11px;
                font-size: 12px;
                font-weight: 600;
                font-family: 'Microsoft YaHei UI', 'Segoe UI', sans-serif;
            }
            QPushButton:hover {
                background: rgba(255, 255, 255, 28);
            }
            QPushButton:checked {
                background: rgba(56, 189, 248, 55);
                border: 1px solid rgba(56, 189, 248, 130);
                color: #38BDF8;
            }
            QPushButton#recBtn {
                background: #DC2626;
                color: #FFFFFF;
            }
            QPushButton#recBtn:hover {
                background: #EF4444;
            }
            QPushButton#cancelBtn:hover {
                background: rgba(239, 68, 68, 170);
            }
        """

    def _build_top_bar(self) -> QWidget:
        bar = QWidget(self)
        bar.setStyleSheet(self._bar_qss())
        layout = QHBoxLayout(bar)
        layout.setContentsMargins(12, 7, 10, 7)
        layout.setSpacing(8)

        hint = QLabel("拖动框选录制区域，或直接点击全屏录制")
        layout.addWidget(hint)

        self._top_fmt_btn = QPushButton(f"格式: {self._fmt.upper()}")
        self._top_fmt_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._top_fmt_btn.clicked.connect(self._toggle_fmt)
        layout.addWidget(self._top_fmt_btn)

        self._top_cur_btn = QPushButton("鼠标: 开")
        self._top_cur_btn.setCheckable(True)
        self._top_cur_btn.setChecked(True)
        self._top_cur_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._top_cur_btn.clicked.connect(self._toggle_cursor)
        layout.addWidget(self._top_cur_btn)

        btn_full = QPushButton("● 全屏录制")
        btn_full.setObjectName("recBtn")
        btn_full.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_full.clicked.connect(self._start_fullscreen)
        layout.addWidget(btn_full)

        btn_cancel = QPushButton("✕")
        btn_cancel.setObjectName("cancelBtn")
        btn_cancel.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_cancel.clicked.connect(self._cancel)
        layout.addWidget(btn_cancel)

        bar.adjustSize()
        return bar

    def _build_selection_bar(self) -> QWidget:
        bar = QWidget(self)
        bar.setStyleSheet(self._bar_qss())
        layout = QHBoxLayout(bar)
        layout.setContentsMargins(8, 6, 8, 6)
        layout.setSpacing(6)

        self._sel_fmt_btn = QPushButton(self._fmt.upper())
        self._sel_fmt_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._sel_fmt_btn.clicked.connect(self._toggle_fmt)
        layout.addWidget(self._sel_fmt_btn)

        self._sel_cur_btn = QPushButton("鼠标: 开")
        self._sel_cur_btn.setCheckable(True)
        self._sel_cur_btn.setChecked(True)
        self._sel_cur_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._sel_cur_btn.clicked.connect(self._toggle_cursor)
        layout.addWidget(self._sel_cur_btn)

        btn_start = QPushButton("● 开始录制")
        btn_start.setObjectName("recBtn")
        btn_start.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_start.clicked.connect(self._start_region)
        layout.addWidget(btn_start)

        btn_cancel = QPushButton("✕")
        btn_cancel.setObjectName("cancelBtn")
        btn_cancel.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_cancel.clicked.connect(self._cancel)
        layout.addWidget(btn_cancel)

        bar.adjustSize()
        return bar

    def _toggle_fmt(self) -> None:
        self._fmt = "gif" if self._fmt == "mp4" else "mp4"
        label = self._fmt.upper()
        self._top_fmt_btn.setText(f"格式: {label}")
        self._sel_fmt_btn.setText(label)
        self._top_bar.adjustSize()
        self._sel_bar.adjustSize()

    def _toggle_cursor(self) -> None:
        self._show_cursor = not self._show_cursor
        txt = "鼠标: 开" if self._show_cursor else "鼠标: 关"
        self._top_cur_btn.setChecked(self._show_cursor)
        self._top_cur_btn.setText(txt)
        self._sel_cur_btn.setChecked(self._show_cursor)
        self._sel_cur_btn.setText(txt)

    def start(self) -> None:
        self.showFullScreen()
        self.raise_()
        self.activateWindow()

    def _start_fullscreen(self) -> None:
        full_rect = QRect(0, 0, self.width(), self.height())
        self.hide()
        self.confirmed.emit(self._screen, full_rect, self._fmt, self._show_cursor, True)
        self.deleteLater()

    def _start_region(self) -> None:
        rect = self._selection.normalized()
        if rect.width() < 24 or rect.height() < 24:
            show_toast("请框选更大的录制区域（至少 24×24）")
            return
        self.hide()
        self.confirmed.emit(self._screen, rect, self._fmt, self._show_cursor, False)
        self.deleteLater()

    def _cancel(self) -> None:
        self.hide()
        self.cancelled.emit()
        self.deleteLater()

    def _position_selection_bar(self) -> None:
        rect = self._selection.normalized()
        if rect.width() < 16 or rect.height() < 16:
            self._sel_bar.hide()
            return
        self._sel_bar.adjustSize()
        tw, th = self._sel_bar.width(), self._sel_bar.height()
        x = max(8, min(self.width() - tw - 8, rect.right() - tw + 1))
        y = rect.bottom() + 10
        if y + th > self.height() - 8:
            y = rect.top() - th - 10
        if y < 8:
            y = rect.bottom() - th - 10
        self._sel_bar.move(x, y)
        self._sel_bar.show()
        self._sel_bar.raise_()

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        p.drawPixmap(self.rect(), self._full_pixmap)

        mask = QColor(0, 0, 0, 125)
        rect = self._selection.normalized()
        if rect.width() > 4 and rect.height() > 4:
            w, h = self.width(), self.height()
            p.fillRect(0, 0, w, rect.top(), mask)
            p.fillRect(0, rect.bottom() + 1, w, h - rect.bottom() - 1, mask)
            p.fillRect(0, rect.top(), rect.left(), rect.height(), mask)
            p.fillRect(rect.right() + 1, rect.top(), w - rect.right() - 1, rect.height(), mask)

            pen = QPen(QColor("#FB7185"), 2)
            p.setPen(pen)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRect(rect)

            p.setBrush(QColor("#FFFFFF"))
            p.setPen(QPen(QColor("#DC2626"), 1.5))
            for pt in (rect.topLeft(), rect.topRight(), rect.bottomLeft(), rect.bottomRight()):
                p.drawEllipse(pt, 4, 4)

            phys_w = int(round(rect.width() * self._dpr)) & ~1
            phys_h = int(round(rect.height() * self._dpr)) & ~1
            badge = f"{phys_w} × {phys_h} · {self._fmt.upper()}"
            font = QFont("Segoe UI", 9, QFont.Weight.DemiBold)
            p.setFont(font)
            fm = p.fontMetrics()
            bw, bh = fm.horizontalAdvance(badge) + 14, fm.height() + 8
            bx = rect.left()
            by = rect.top() - bh - 6
            if by < 6:
                by = rect.top() + 6
            brect = QRect(bx, by, bw, bh)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(15, 23, 42, 225))
            p.drawRoundedRect(brect, 6, 6)
            p.setPen(QColor("#F8FAFC"))
            p.drawText(brect, Qt.AlignmentFlag.AlignCenter, badge)
        else:
            p.fillRect(self.rect(), mask)
        p.end()

    def mousePressEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.RightButton:
            self._cancel()
            return
        if event.button() == Qt.MouseButton.LeftButton:
            pos = event.position().toPoint()
            sel = self._selection.normalized()
            if sel.width() > 8 and sel.height() > 8 and sel.contains(pos):
                self._moving_sel = True
                self._move_offset = pos - sel.topLeft()
                self._selection = sel
                self._sel_bar.hide()
                self.setCursor(Qt.CursorShape.SizeAllCursor)
            else:
                self._dragging = True
                self._origin = pos
                self._selection = QRect(pos, pos)
                self._sel_bar.hide()
            self.update()

    def mouseMoveEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        pos = event.position().toPoint()
        if self._dragging:
            self._selection = QRect(self._origin, pos).normalized()
            self.update()
        elif self._moving_sel:
            tl = pos - self._move_offset
            nx = max(0, min(self.width() - self._selection.width(), tl.x()))
            ny = max(0, min(self.height() - self._selection.height(), tl.y()))
            self._selection.moveTopLeft(QPoint(nx, ny))
            self.update()
        else:
            sel = self._selection.normalized()
            if sel.width() > 8 and sel.height() > 8 and sel.contains(pos):
                self.setCursor(Qt.CursorShape.SizeAllCursor)
            else:
                self.setCursor(Qt.CursorShape.CrossCursor)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self._dragging = False
            self._moving_sel = False
            self.setCursor(Qt.CursorShape.CrossCursor)
            self._position_selection_bar()
            self.update()

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            sel = self._selection.normalized()
            if sel.width() >= 24 and sel.height() >= 24 and sel.contains(event.position().toPoint()):
                self._start_region()

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802
        if event.key() == Qt.Key.Key_Escape:
            self._cancel()
        elif event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            if self._selection.normalized().width() >= 24:
                self._start_region()
            else:
                self._start_fullscreen()


class RecordingBorderOverlay(QWidget):
    """Click-through glowing red recording boundary painted just outside the captured region."""

    BORDER = 3

    def __init__(self, global_rect: QRect) -> None:
        super().__init__(
            None,
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowDoesNotAcceptFocus
            | Qt.WindowType.WindowTransparentForInput,
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self._paused = False
        b = self.BORDER
        self.setGeometry(global_rect.adjusted(-b, -b, b, b))

    def set_paused(self, paused: bool) -> None:
        self._paused = paused
        self.update()

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        _exclude_from_capture(self)

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        color = QColor("#F59E0B") if self._paused else QColor("#EF4444")
        pen = QPen(color, 2.2, Qt.PenStyle.DashLine)
        p.setPen(pen)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRect(self.rect().adjusted(1, 1, -2, -2))
        p.end()


class RecordingControlBar(QWidget):
    """Floating draggable REC control bar excluded from capture via WDA_EXCLUDEFROMCAPTURE."""

    pause_toggled = Signal()
    stop_requested = Signal()
    cancel_requested = Signal()

    def __init__(self, fmt: str, anchor_rect: QRect, is_fullscreen: bool) -> None:
        super().__init__(
            None,
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowDoesNotAcceptFocus,
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)

        self._paused = False
        self._blink_on = True
        self._drag_offset: QPoint | None = None

        self.setStyleSheet(
            """
            QLabel {
                color: #F8FAFC;
                font-size: 13px;
                font-weight: 700;
                font-family: 'Cascadia Mono', 'Consolas', 'Segoe UI', monospace;
            }
            QLabel#fmtBadge {
                color: #38BDF8;
                background: rgba(56, 189, 248, 28);
                border-radius: 5px;
                padding: 2px 6px;
                font-size: 10px;
                font-family: 'Segoe UI', sans-serif;
            }
            QPushButton {
                background: rgba(255, 255, 255, 16);
                color: #F1F5F9;
                border: none;
                border-radius: 7px;
                padding: 5px 10px;
                font-size: 12px;
                font-weight: 600;
                font-family: 'Microsoft YaHei UI', 'Segoe UI', sans-serif;
            }
            QPushButton:hover {
                background: rgba(255, 255, 255, 32);
            }
            QPushButton#stopBtn {
                background: #DC2626;
                color: #FFFFFF;
            }
            QPushButton#stopBtn:hover {
                background: #EF4444;
            }
            QPushButton#cancelBtn:hover {
                background: rgba(239, 68, 68, 160);
            }
            """
        )

        layout = QHBoxLayout(self)
        layout.setContentsMargins(12, 7, 10, 7)
        layout.setSpacing(8)

        self._dot = QLabel("●")
        self._dot.setStyleSheet("color: #EF4444; font-size: 14px;")
        layout.addWidget(self._dot)

        self._time_lbl = QLabel("00:00")
        layout.addWidget(self._time_lbl)

        fmt_lbl = QLabel(fmt.upper())
        fmt_lbl.setObjectName("fmtBadge")
        layout.addWidget(fmt_lbl)

        self._btn_pause = QPushButton("⏸ 暂停")
        self._btn_pause.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_pause.clicked.connect(self.pause_toggled.emit)
        layout.addWidget(self._btn_pause)

        self._btn_stop = QPushButton("⏹ 保存")
        self._btn_stop.setObjectName("stopBtn")
        self._btn_stop.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_stop.clicked.connect(self.stop_requested.emit)
        layout.addWidget(self._btn_stop)

        btn_cancel = QPushButton("✕")
        btn_cancel.setObjectName("cancelBtn")
        btn_cancel.setToolTip("取消录制并丢弃")
        btn_cancel.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_cancel.clicked.connect(self.cancel_requested.emit)
        layout.addWidget(btn_cancel)

        self.adjustSize()

        screen = QGuiApplication.screenAt(anchor_rect.center()) or QGuiApplication.primaryScreen()
        geo = screen.availableGeometry()
        if is_fullscreen:
            x = geo.center().x() - self.width() // 2
            y = geo.top() + 18
        else:
            x = max(geo.left() + 8, min(geo.right() - self.width() - 8, anchor_rect.center().x() - self.width() // 2))
            y = anchor_rect.bottom() + 12
            if y + self.height() > geo.bottom() - 8:
                y = anchor_rect.top() - self.height() - 12
            if y < geo.top() + 8:
                y = geo.top() + 16
        self.move(x, y)

        self._blink_timer = QTimer(self)
        self._blink_timer.setInterval(550)
        self._blink_timer.timeout.connect(self._on_blink)
        self._blink_timer.start()

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        _exclude_from_capture(self)

    def _on_blink(self) -> None:
        if self._paused:
            self._dot.setStyleSheet("color: #F59E0B; font-size: 14px;")
            return
        self._blink_on = not self._blink_on
        color = "#EF4444" if self._blink_on else "rgba(239, 68, 68, 70)"
        self._dot.setStyleSheet(f"color: {color}; font-size: 14px;")

    def update_elapsed(self, seconds: float) -> None:
        self._time_lbl.setText(_format_duration(seconds))

    def set_paused(self, paused: bool) -> None:
        self._paused = paused
        self._btn_pause.setText("▶ 继续" if paused else "⏸ 暂停")
        self._on_blink()

    def set_saving(self) -> None:
        self._blink_timer.stop()
        self._dot.setStyleSheet("color: #38BDF8; font-size: 14px;")
        self._btn_pause.setEnabled(False)
        self._btn_stop.setEnabled(False)
        self._btn_stop.setText("保存中...")

    def mousePressEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_offset = event.globalPosition().toPoint() - self.frameGeometry().topLeft()

    def mouseMoveEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if self._drag_offset is not None and (event.buttons() & Qt.MouseButton.LeftButton):
            self.move(event.globalPosition().toPoint() - self._drag_offset)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        self._drag_offset = None

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setBrush(QColor(20, 24, 34, 242))
        border_color = QColor(245, 158, 11, 145) if self._paused else QColor(239, 68, 68, 145)
        p.setPen(QPen(border_color, 1.3))
        p.drawRoundedRect(self.rect().adjusted(1, 1, -1, -1), 14, 14)
        p.end()


class ScreenRecorderController(QObject):
    """Coordinates selection overlay, real-time frame capture, background MP4/GIF encoding, and UI controls."""

    state_changed = Signal(bool)  # True while recording or selecting
    _encode_finished = Signal(bool, str, str, str)  # ok, dest_path, duration_str, err

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._save_dir = ""
        self._target_fps = 20
        self._recording = False
        self._selecting = False
        self._paused = False
        self._discard = False

        self._selector: RecordRegionOverlay | None = None
        self._border: RecordingBorderOverlay | None = None
        self._control_bar: RecordingControlBar | None = None

        self._screen = None
        self._local_rect = QRect()
        self._global_rect = QRect()
        self._fmt = "mp4"
        self._show_cursor = True
        self._actual_fps = 20
        self._frame_size: tuple[int, int] = (0, 0)

        self._start_mono = 0.0
        self._pause_started = 0.0
        self._paused_total = 0.0
        self._frames_queued = 0

        self._frame_queue: queue.Queue[np.ndarray | None] | None = None
        self._worker_thread: threading.Thread | None = None

        self._capture_timer = QTimer(self)
        self._capture_timer.timeout.connect(self._capture_tick)

        self._encode_finished.connect(self._on_encode_finished)

    @property
    def is_recording(self) -> bool:
        return self._recording

    @property
    def is_active(self) -> bool:
        return self._recording or self._selecting or self._worker_thread is not None

    def begin_selection(self, save_dir: str, fps: int = 20) -> None:
        if self._recording:
            self.stop_recording(discard=False)
            return
        if self.is_active:
            return
        self._save_dir = save_dir
        self._target_fps = max(10, min(30, int(fps)))
        self._selecting = True
        self.state_changed.emit(True)

        self._selector = RecordRegionOverlay(default_fmt=self._fmt)
        self._selector.confirmed.connect(self._start_recording)
        self._selector.cancelled.connect(self._on_selection_cancelled)
        self._selector.start()

    def _on_selection_cancelled(self) -> None:
        self._selector = None
        self._selecting = False
        self.state_changed.emit(False)

    def _start_recording(
        self,
        screen,
        local_rect: QRect,
        fmt: str,
        show_cursor: bool,
        is_fullscreen: bool,
    ) -> None:
        self._selector = None
        self._screen = screen
        self._local_rect = local_rect.normalized()
        s_geo = screen.geometry()
        self._global_rect = QRect(
            s_geo.x() + self._local_rect.x(),
            s_geo.y() + self._local_rect.y(),
            self._local_rect.width(),
            self._local_rect.height(),
        )
        self._fmt = fmt
        self._show_cursor = show_cursor
        self._actual_fps = 12 if fmt == "gif" else self._target_fps
        self._paused = False
        self._discard = False
        self._frame_size = (0, 0)

        # Wait briefly so the dimmed region-selection overlay fully disappears before capturing frame 1
        QTimer.singleShot(120, lambda: self._begin_capture_session(is_fullscreen))

    def _begin_capture_session(self, is_fullscreen: bool) -> None:
        self._selecting = False
        # Grab one probe frame to lock exact even physical dimensions
        probe = self._grab_bgr_frame()
        if probe is None:
            show_toast("✕ 无法捕获屏幕画面，录制取消")
            self.state_changed.emit(False)
            return
        h_even, w_even = probe.shape[:2]
        self._frame_size = (w_even, h_even)

        ext = "gif" if self._fmt == "gif" else "mp4"
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
        dest_dir = Path(self._save_dir)
        dest_path = dest_dir / f"Recording_{stamp}.{ext}"
        temp_path = Path(tempfile.gettempdir()) / f"sidedock_rec_{uuid.uuid4().hex[:10]}.{ext}"

        self._frame_queue = queue.Queue(maxsize=90)
        self._worker_thread = threading.Thread(
            target=self._encoder_loop,
            args=(self._frame_queue, temp_path, dest_path, self._fmt, self._actual_fps, (w_even, h_even)),
            daemon=True,
        )
        self._worker_thread.start()

        if not is_fullscreen:
            self._border = RecordingBorderOverlay(self._global_rect)
            self._border.show()

        self._control_bar = RecordingControlBar(self._fmt, self._global_rect, is_fullscreen)
        self._control_bar.pause_toggled.connect(self.toggle_pause)
        self._control_bar.stop_requested.connect(lambda: self.stop_recording(discard=False))
        self._control_bar.cancel_requested.connect(lambda: self.stop_recording(discard=True))
        self._control_bar.show()

        self._recording = True
        self._start_mono = time.perf_counter()
        self._paused_total = 0.0
        self._frames_queued = 0

        # Enqueue initial frame immediately
        self._frame_queue.put_nowait(probe)
        self._frames_queued = 1

        self._capture_timer.start(max(25, int(round(1000.0 / self._actual_fps))))
        self.state_changed.emit(True)

    def _elapsed_seconds(self) -> float:
        now = time.perf_counter()
        paused = self._paused_total + ((now - self._pause_started) if self._paused else 0.0)
        return max(0.0, now - self._start_mono - paused)

    def _grab_bgr_frame(self) -> np.ndarray | None:
        if self._screen is None:
            return None
        r = self._local_rect
        pm = self._screen.grabWindow(0, r.x(), r.y(), r.width(), r.height())
        if pm.isNull():
            return None

        if self._show_cursor:
            cur = QCursor.pos()
            if self._global_rect.contains(cur):
                local_cur = cur - self._global_rect.topLeft()
                _draw_cursor_on_pixmap(pm, local_cur, _is_left_mouse_down())

        img = pm.toImage().convertToFormat(QImage.Format.Format_RGB32)
        w, h = img.width(), img.height()
        if self._frame_size != (0, 0):
            w_even, h_even = self._frame_size
            if w < w_even or h < h_even:
                return None
        else:
            w_even, h_even = w & ~1, h & ~1
        if w_even < 16 or h_even < 16:
            return None

        stride_px = img.bytesPerLine() // 4
        arr = np.frombuffer(img.constBits(), dtype=np.uint8).reshape((h, stride_px, 4))
        return np.ascontiguousarray(arr[:h_even, :w_even, :3])

    def _capture_tick(self) -> None:
        if not self._recording or self._paused or self._frame_queue is None:
            return

        elapsed = self._elapsed_seconds()
        if self._control_bar is not None:
            self._control_bar.update_elapsed(elapsed)

        # GIF safety cap (~50 seconds at 12fps) so RAM stays bounded
        if self._fmt == "gif" and self._frames_queued >= 600:
            show_toast("GIF 已达到单次最大时长（50秒），正在自动保存...")
            self.stop_recording(discard=False)
            return

        target_frames = max(1, int(elapsed * self._actual_fps) + 1)
        need = target_frames - self._frames_queued
        if need <= 0:
            return

        frame = self._grab_bgr_frame()
        if frame is None:
            return

        repeat = min(4, need)
        for _ in range(repeat):
            try:
                self._frame_queue.put_nowait(frame)
                self._frames_queued += 1
            except queue.Full:
                break

    def toggle_pause(self) -> None:
        if not self._recording:
            return
        if not self._paused:
            self._paused = True
            self._pause_started = time.perf_counter()
        else:
            self._paused_total += time.perf_counter() - self._pause_started
            self._paused = False
        if self._border is not None:
            self._border.set_paused(self._paused)
        if self._control_bar is not None:
            self._control_bar.set_paused(self._paused)

    def stop_recording(self, discard: bool = False) -> None:
        if not self._recording:
            return
        self._recording = False
        self._discard = discard
        self._capture_timer.stop()

        if self._border is not None:
            self._border.close()
            self._border.deleteLater()
            self._border = None

        if self._control_bar is not None:
            if discard:
                self._control_bar.close()
                self._control_bar.deleteLater()
                self._control_bar = None
            else:
                self._control_bar.set_saving()

        if self._frame_queue is not None:
            # Put sentinel to flush encoder worker cleanly
            while True:
                try:
                    self._frame_queue.put(None, timeout=0.2)
                    break
                except queue.Full:
                    try:
                        self._frame_queue.get_nowait()
                    except queue.Empty:
                        pass

    def wait_for_finish(self, timeout: float | None = None) -> None:
        th = self._worker_thread
        if th is not None and th.is_alive():
            th.join(timeout=timeout)

    def _encoder_loop(
        self,
        q: queue.Queue[np.ndarray | None],
        temp_path: Path,
        dest_path: Path,
        fmt: str,
        fps: int,
        frame_size: tuple[int, int],
    ) -> None:
        w, h = frame_size
        frames_written = 0
        err_msg = ""

        if fmt == "mp4":
            writer = None
            for fourcc, api in (
                ("H264", cv2.CAP_MSMF),
                ("avc1", cv2.CAP_MSMF),
                ("mp4v", cv2.CAP_ANY),
            ):
                cand = cv2.VideoWriter(str(temp_path), api, cv2.VideoWriter_fourcc(*fourcc), float(fps), (w, h))
                if cand.isOpened():
                    writer = cand
                    break
                cand.release()

            if writer is None:
                err_msg = "视频编码器初始化失败"
                # Drain queue until sentinel
                while q.get() is not None:
                    pass
            else:
                try:
                    while True:
                        item = q.get()
                        if item is None:
                            break
                        if not self._discard:
                            writer.write(item)
                            frames_written += 1
                except Exception as exc:
                    err_msg = str(exc)
                finally:
                    writer.release()

            if self._discard or err_msg or frames_written == 0:
                temp_path.unlink(missing_ok=True)
                self._encode_finished.emit(False, "", "", "" if self._discard else (err_msg or "未录制到画面"))
                return

            try:
                dest_path.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(temp_path), str(dest_path))
                dur_str = _format_duration(frames_written / float(fps))
                self._encode_finished.emit(True, str(dest_path), dur_str, "")
            except Exception as exc:
                temp_path.unlink(missing_ok=True)
                self._encode_finished.emit(False, "", "", f"保存视频失败: {exc}")
            return

        # GIF encoding path
        pil_frames: list[Image.Image] = []
        max_w = 960
        try:
            while True:
                item = q.get()
                if item is None:
                    break
                if self._discard:
                    continue
                rgb = item[:, :, ::-1]
                im = Image.fromarray(rgb)
                if im.width > max_w:
                    new_h = max(2, int(round(im.height * (max_w / im.width))))
                    im = im.resize((max_w, new_h), Image.Resampling.BILINEAR)
                pil_frames.append(im.quantize(colors=256, method=Image.Quantize.FASTOCTREE))
                frames_written += 1
        except Exception as exc:
            err_msg = str(exc)

        if self._discard or err_msg or not pil_frames:
            self._encode_finished.emit(False, "", "", "" if self._discard else (err_msg or "未录制到画面"))
            return

        try:
            dest_path.parent.mkdir(parents=True, exist_ok=True)
            pil_frames[0].save(
                str(dest_path),
                save_all=True,
                append_images=pil_frames[1:],
                duration=int(round(1000.0 / fps)),
                loop=0,
                optimize=True,
            )
            dur_str = _format_duration(frames_written / float(fps))
            self._encode_finished.emit(True, str(dest_path), dur_str, "")
        except Exception as exc:
            self._encode_finished.emit(False, "", "", f"保存 GIF 失败: {exc}")

    def _on_encode_finished(self, ok: bool, dest_path: str, dur_str: str, err: str) -> None:
        self._recording = False
        self._capture_timer.stop()
        if self._border is not None:
            self._border.close()
            self._border.deleteLater()
            self._border = None
        if self._control_bar is not None:
            self._control_bar.close()
            self._control_bar.deleteLater()
            self._control_bar = None

        self._frame_queue = None
        self._worker_thread = None
        self.state_changed.emit(False)

        if self._discard:
            show_toast("已取消录制")
            return
        if ok and dest_path:
            fname = Path(dest_path).name
            show_saved_toast(f"✓ 录屏已保存 ({dur_str}) · 点击打开: {fname}", dest_path)
        elif err:
            show_toast(f"✕ 录制失败: {err}", duration_ms=3200)
