"""Right-edge invisible click trigger, floating vertical SideDock UI, dialogs, and tray controller."""

from __future__ import annotations

import ctypes
import os
from pathlib import Path

from PySide6.QtCore import (
    QEasingCurve,
    QPoint,
    QPropertyAnimation,
    QRect,
    QRectF,
    QSize,
    Qt,
    QTimer,
    QVariantAnimation,
    Signal,
)
from PySide6.QtGui import (
    QAction,
    QColor,
    QDragEnterEvent,
    QDropEvent,
    QGuiApplication,
    QIcon,
    QKeyEvent,
    QMouseEvent,
    QPainter,
    QPen,
)
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QDialog,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QSystemTrayIcon,
    QVBoxLayout,
    QWidget,
)

from clipboard_manager import ClipboardPanel, ClipboardService
from config import AppShortcut, ConfigStore, is_startup_enabled, set_startup_enabled
from icon_helper import (
    discover_installed_shortcuts,
    get_app_icon,
    launch_app,
    make_clipboard_icon,
    make_collapse_icon,
    make_keep_awake_icon,
    make_plus_icon,
    make_record_icon,
    make_screenshot_folder_icon,
    make_screenshot_icon,
    make_settings_icon,
    make_tray_icon,
    open_file_location,
    resolve_shortcut_file,
)
from screen_recorder import ScreenRecorderController
from screenshot_tool import ScreenshotOverlay, show_toast

HWND_TOPMOST = -1
SWP_NOSIZE = 0x0001
SWP_NOMOVE = 0x0002
SWP_NOACTIVATE = 0x0010

# Windows SetThreadExecutionState flags for keeping system & display awake
ES_CONTINUOUS = 0x80000000
ES_SYSTEM_REQUIRED = 0x00000001
ES_DISPLAY_REQUIRED = 0x00000002


def _apply_keep_awake(enabled: bool) -> bool:
    """Prevent or restore Windows sleep & screen-off via SetThreadExecutionState."""
    try:
        flags = (
            ES_CONTINUOUS | ES_SYSTEM_REQUIRED | ES_DISPLAY_REQUIRED
            if enabled
            else ES_CONTINUOUS
        )
        res = ctypes.windll.kernel32.SetThreadExecutionState(ctypes.c_uint32(flags))
        return res != 0
    except Exception:
        return False


def _get_rightmost_screen():
    screens = QGuiApplication.screens()
    if not screens:
        return QGuiApplication.primaryScreen()
    return max(screens, key=lambda s: s.geometry().right())


def _ensure_topmost_no_activate(widget: QWidget) -> None:
    try:
        hwnd = int(widget.winId())
        ctypes.windll.user32.SetWindowPos(
            hwnd,
            HWND_TOPMOST,
            0,
            0,
            0,
            0,
            SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE,
        )
    except Exception:
        pass


DARK_DIALOG_QSS = """
QDialog {
    background-color: #161923;
    color: #F1F5F9;
    font-family: 'Microsoft YaHei UI', 'Segoe UI', sans-serif;
}
QLabel {
    color: #E2E8F0;
    font-size: 13px;
}
QLineEdit, QSpinBox {
    background-color: #1F2433;
    color: #F8FAFC;
    border: 1px solid #334155;
    border-radius: 8px;
    padding: 6px 10px;
    font-size: 13px;
}
QLineEdit:focus, QSpinBox:focus {
    border: 1px solid #38BDF8;
}
QListWidget {
    background-color: #1C202E;
    color: #F1F5F9;
    border: 1px solid #2D3548;
    border-radius: 10px;
    padding: 4px;
    outline: none;
}
QListWidget::item {
    padding: 6px 8px;
    border-radius: 7px;
}
QListWidget::item:hover {
    background-color: rgba(255, 255, 255, 16);
}
QListWidget::item:selected {
    background-color: rgba(56, 189, 248, 55);
    color: #FFFFFF;
}
QPushButton {
    background-color: #272E40;
    color: #F1F5F9;
    border: 1px solid #384158;
    border-radius: 8px;
    padding: 7px 14px;
    font-size: 13px;
    font-weight: 600;
}
QPushButton:hover {
    background-color: #333D54;
}
QPushButton#primary {
    background-color: #0284C7;
    border: 1px solid #0EA5E9;
    color: #FFFFFF;
}
QPushButton#primary:hover {
    background-color: #0EA5E9;
}
QCheckBox {
    color: #E2E8F0;
    font-size: 13px;
    spacing: 8px;
}
"""


class EdgeTriggerWindow(QWidget):
    """
    Hidden-mode right-edge indicator pill flush against the right edge of the screen.
    Shows a sleek slim sky-blue rounded vertical bar at rest, gently widens/brightens
    on hover, and opens the full Dock when left-clicked.
    """

    triggered = Signal()

    def __init__(self, trigger_width: int = 8) -> None:
        super().__init__(
            None,
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowDoesNotAcceptFocus,
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setMouseTracking(True)
        self._trigger_width = max(6, min(24, trigger_width))
        self._hover_progress = 0.0  # 0.0 (rest) -> 1.0 (hovered)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip("点击展开 SideDock")

        self._hover_anim = QVariantAnimation(self)
        self._hover_anim.setDuration(140)
        self._hover_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._hover_anim.valueChanged.connect(self._on_hover_anim)

        self.reposition()

        # Keep topmost passively so newly opened windows don't bury the edge bar
        self._topmost_timer = QTimer(self)
        self._topmost_timer.setInterval(4000)
        self._topmost_timer.timeout.connect(self._keep_on_top)
        self._topmost_timer.start()

    def _on_hover_anim(self, value) -> None:
        self._hover_progress = float(value)
        self.update()

    def set_trigger_width(self, width: int) -> None:
        self._trigger_width = max(4, min(24, width))
        self.reposition()

    def reposition(self) -> None:
        screen = _get_rightmost_screen()
        geo = screen.availableGeometry()
        # Sleek centered vertical pill (~38% of screen height, matching hidden-mode bar)
        bar_h = max(180, min(400, int(geo.height() * 0.38)))
        win_w = max(14, self._trigger_width + 4)
        x = geo.right() - win_w + 1
        y = geo.top() + (geo.height() - bar_h) // 2
        self.setGeometry(x, y, win_w, bar_h)

    def _keep_on_top(self) -> None:
        if self.isVisible():
            _ensure_topmost_no_activate(self)

    def showEvent(self, event) -> None:  # noqa: N802
        self._hover_progress = 0.0
        super().showEvent(event)
        _ensure_topmost_no_activate(self)

    def enterEvent(self, event) -> None:  # noqa: N802
        self._hover_anim.stop()
        self._hover_anim.setStartValue(self._hover_progress)
        self._hover_anim.setEndValue(1.0)
        self._hover_anim.start()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802
        self._hover_anim.stop()
        self._hover_anim.setStartValue(self._hover_progress)
        self._hover_anim.setEndValue(0.0)
        self._hover_anim.start()
        super().leaveEvent(event)

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)

        # Barely-non-zero hit area so clicking anywhere along the right edge feels effortless
        p.fillRect(self.rect(), QColor(0, 0, 0, 1))

        t = self._hover_progress
        base_w = max(5.0, min(10.0, float(self._trigger_width) * 0.72))
        pill_w = base_w + 3.0 * t
        margin_v = 4.0
        right_inset = 2.0
        pill_x = self.width() - pill_w - right_inset
        pill_rect = QRectF(pill_x, margin_v, pill_w, self.height() - margin_v * 2)
        radius = pill_w / 2.0

        # Soft outer glow on hover
        if t > 0.02:
            glow_rect = pill_rect.adjusted(-2.5, -2.0, 1.5, 2.0)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(125, 211, 252, int(65 * t)))
            p.drawRoundedRect(glow_rect, radius + 2.0, radius + 2.0)

        # Sky-blue translucent rounded vertical bar (visible on both dark and light wallpapers)
        fill_alpha = int(175 + 70 * t)
        p.setBrush(QColor(135, 206, 255, fill_alpha))
        p.setPen(QPen(QColor(15, 23, 42, int(75 + 25 * t)), 1.0))
        p.drawRoundedRect(pill_rect, radius, radius)
        p.end()

    def mousePressEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self.triggered.emit()


class DockIconButton(QPushButton):
    """Sleek 48x48 rounded icon button used inside SideDock."""

    def __init__(
        self,
        icon: QIcon,
        tooltip: str,
        icon_px: int = 28,
        accent_bg: str = "rgba(255, 255, 255, 22)",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setIcon(icon)
        self.setIconSize(QSize(icon_px, icon_px))
        self.setToolTip(tooltip)
        self.setFixedSize(48, 48)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._accent_bg = accent_bg
        self._active = False
        self._apply_style()

    def set_active(self, active: bool) -> None:
        self._active = active
        self._apply_style()

    def _apply_style(self) -> None:
        if self._active:
            bg = "rgba(56, 189, 248, 55)"
            border = "1px solid rgba(56, 189, 248, 140)"
        else:
            bg = "transparent"
            border = "1px solid transparent"
        self.setStyleSheet(
            f"""
            QPushButton {{
                background-color: {bg};
                border: {border};
                border-radius: 13px;
            }}
            QPushButton:hover {{
                background-color: {self._accent_bg};
                border: 1px solid rgba(255, 255, 255, 36);
            }}
            QPushButton:pressed {{
                background-color: rgba(56, 189, 248, 65);
            }}
            """
        )


class AddAppDialog(QDialog):
    """Dialog allowing users to browse any local executable/shortcut or pick from Start Menu apps."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("添加软件快捷方式")
        self.setMinimumSize(460, 500)
        self.setStyleSheet(DARK_DIALOG_QSS)
        self.selected_files: list[str] = []

        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 16)
        layout.setSpacing(12)

        # Browse arbitrary local file section
        top_row = QHBoxLayout()
        hint = QLabel("选择任意本地程序（.exe / .lnk / .bat）或从下方已安装应用列表挑选：")
        hint.setWordWrap(True)
        top_row.addWidget(hint)
        layout.addLayout(top_row)

        browse_btn = QPushButton("📂  浏览本地文件 / 任意软件 (.exe, .lnk)...")
        browse_btn.setObjectName("primary")
        browse_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        browse_btn.clicked.connect(self._browse_files)
        layout.addWidget(browse_btn)

        # Search bar for installed shortcuts
        self._search = QLineEdit()
        self._search.setPlaceholderText("🔍  搜索已安装的桌面 / 开始菜单软件...")
        self._search.setClearButtonEnabled(True)
        self._search.textChanged.connect(self._filter_list)
        layout.addWidget(self._search)

        self._list = QListWidget()
        self._list.setIconSize(QSize(26, 26))
        self._list.setSelectionMode(QListWidget.SelectionMode.ExtendedSelection)
        self._list.itemDoubleClicked.connect(lambda _item: self._accept_selection())
        layout.addWidget(self._list)

        self._all_shortcuts = discover_installed_shortcuts()
        self._populate_list(self._all_shortcuts)

        # Footer buttons
        footer = QHBoxLayout()
        tip = QLabel("提示：也可以直接把桌面图标拖到侧边 Dock 上")
        tip.setStyleSheet("color: #64748B; font-size: 11px;")
        footer.addWidget(tip)
        footer.addStretch()

        cancel_btn = QPushButton("取消")
        cancel_btn.clicked.connect(self.reject)

        add_btn = QPushButton("添加到 Dock")
        add_btn.setObjectName("primary")
        add_btn.clicked.connect(self._accept_selection)

        footer.addWidget(cancel_btn)
        footer.addWidget(add_btn)
        layout.addLayout(footer)

    def _populate_list(self, items: list[tuple[str, str]]) -> None:
        self._list.clear()
        for name, path in items:
            item = QListWidgetItem(get_app_icon(path, size=32), name)
            item.setData(Qt.ItemDataRole.UserRole, path)
            item.setToolTip(path)
            self._list.addItem(item)

    def _filter_list(self, text: str) -> None:
        q = text.strip().lower()
        if not q:
            self._populate_list(self._all_shortcuts)
            return
        filtered = [(n, p) for n, p in self._all_shortcuts if q in n.lower()]
        self._populate_list(filtered)

    def _browse_files(self) -> None:
        files, _ = QFileDialog.getOpenFileNames(
            self,
            "选择要添加到侧边 Dock 的软件或快捷方式",
            str(Path.home() / "Desktop"),
            "程序与快捷方式 (*.exe *.lnk *.bat *.cmd *.url);;所有文件 (*.*)",
        )
        if files:
            self.selected_files = files
            self.accept()

    def _accept_selection(self) -> None:
        chosen = [item.data(Qt.ItemDataRole.UserRole) for item in self._list.selectedItems()]
        if not chosen:
            QMessageBox.information(self, "提示", "请先选择至少一个软件，或点击上方按钮浏览本地文件。")
            return
        self.selected_files = chosen
        self.accept()


class SettingsDialog(QDialog):
    """Settings modal for SideDock trigger, auto-hide, screenshot directory, and Windows startup."""

    def __init__(self, store: ConfigStore, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("SideDock 设置")
        self.setMinimumWidth(420)
        self.setStyleSheet(DARK_DIALOG_QSS)
        self._store = store

        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 18, 20, 18)
        layout.setSpacing(14)

        # Trigger width
        row_w = QHBoxLayout()
        row_w.addWidget(QLabel("最右侧点击触发区域宽度 (像素):"))
        self._spin_w = QSpinBox()
        self._spin_w.setRange(4, 24)
        self._spin_w.setValue(store.settings.trigger_width)
        row_w.addStretch()
        row_w.addWidget(self._spin_w)
        layout.addLayout(row_w)

        # Max clipboard history items
        row_cb = QHBoxLayout()
        row_cb.addWidget(QLabel("剪贴板最多保留条数:"))
        self._spin_cb = QSpinBox()
        self._spin_cb.setRange(10, 500)
        self._spin_cb.setValue(store.settings.max_clipboard_items)
        row_cb.addStretch()
        row_cb.addWidget(self._spin_cb)
        layout.addLayout(row_cb)

        # Recording FPS
        row_fps = QHBoxLayout()
        row_fps.addWidget(QLabel("MP4 录屏帧率 (FPS):"))
        self._spin_fps = QSpinBox()
        self._spin_fps.setRange(10, 30)
        self._spin_fps.setValue(store.settings.recording_fps)
        row_fps.addStretch()
        row_fps.addWidget(self._spin_fps)
        layout.addLayout(row_fps)

        # Checkboxes
        self._chk_blur = QCheckBox("点击侧边栏外部时自动隐藏 Dock")
        self._chk_blur.setChecked(store.settings.auto_hide_on_blur)
        layout.addWidget(self._chk_blur)

        self._chk_launch = QCheckBox("点击快捷方式启动软件后自动隐藏 Dock")
        self._chk_launch.setChecked(store.settings.auto_hide_on_launch)
        layout.addWidget(self._chk_launch)

        self._chk_startup = QCheckBox("随 Windows 开机自动启动")
        self._chk_startup.setChecked(is_startup_enabled())
        layout.addWidget(self._chk_startup)

        # Unified screenshot & recording save dir
        layout.addWidget(QLabel("默认截图与录屏保存文件夹:"))
        dir_row = QHBoxLayout()
        self._dir_edit = QLineEdit(store.settings.screenshot_save_dir)
        pick_btn = QPushButton("选择...")
        pick_btn.clicked.connect(self._pick_dir)
        dir_row.addWidget(self._dir_edit)
        dir_row.addWidget(pick_btn)
        layout.addLayout(dir_row)

        # Buttons
        btns = QHBoxLayout()
        btns.addStretch()
        cancel_btn = QPushButton("取消")
        cancel_btn.clicked.connect(self.reject)
        save_btn = QPushButton("保存设置")
        save_btn.setObjectName("primary")
        save_btn.clicked.connect(self._save)
        btns.addWidget(cancel_btn)
        btns.addWidget(save_btn)
        layout.addLayout(btns)

    def _pick_dir(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "选择截图与录屏保存文件夹", self._dir_edit.text())
        if folder:
            self._dir_edit.setText(folder)

    def _save(self) -> None:
        self._store.settings.trigger_width = self._spin_w.value()
        self._store.settings.max_clipboard_items = self._spin_cb.value()
        self._store.settings.recording_fps = self._spin_fps.value()
        self._store.settings.auto_hide_on_blur = self._chk_blur.isChecked()
        self._store.settings.auto_hide_on_launch = self._chk_launch.isChecked()
        self._store.settings.screenshot_save_dir = self._dir_edit.text().strip() or self._store.settings.screenshot_save_dir
        self._store.save()
        set_startup_enabled(self._chk_startup.isChecked())
        self.accept()


class DockWindow(QWidget):
    """Main floating right-side glass Dock bar."""

    DOCK_WIDTH = 72
    MARGIN_RIGHT = 10

    def __init__(self, store: ConfigStore, clipboard_service: ClipboardService) -> None:
        super().__init__(
            None,
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool,
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAcceptDrops(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

        self._store = store
        self._clipboard_service = clipboard_service
        self._clipboard_panel = ClipboardPanel(clipboard_service)
        self._clipboard_panel.item_copied.connect(self._on_clipboard_item_copied)
        self._screenshot_overlay: ScreenshotOverlay | None = None
        self._recorder = ScreenRecorderController(self)
        self._recorder.state_changed.connect(self._on_recorder_state_changed)

        self._busy_modal = False
        self._is_hiding = False
        self._keep_awake = False  # Always starts OFF on every launch / reboot
        self._anim = QPropertyAnimation(self, b"pos", self)
        self._anim.setDuration(190)
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._anim.finished.connect(self._on_anim_finished)

        self._trigger = EdgeTriggerWindow(store.settings.trigger_width)
        self._trigger.triggered.connect(self.show_dock)

        self._build_ui()
        self._rebuild_shortcuts()

        # Monitor app focus loss to auto-hide dock smoothly when clicking outside
        app = QApplication.instance()
        if app is not None:
            app.applicationStateChanged.connect(self._on_app_state_changed)

        # React to screen resolution changes
        primary = QGuiApplication.primaryScreen()
        if primary is not None:
            primary.geometryChanged.connect(lambda _g: self._trigger.reposition())

        self._setup_tray()

        # Keep-awake periodic heartbeat so display/system stay continuously awake when enabled
        self._keep_awake_timer = QTimer(self)
        self._keep_awake_timer.setInterval(45_000)
        self._keep_awake_timer.timeout.connect(self._keep_awake_heartbeat)
        self._sync_keep_awake_state(apply_os=True)

        # Start completely hidden — only right-edge indicator bar is active
        self.hide()
        self._trigger.show()

    def _build_ui(self) -> None:
        self.setStyleSheet(
            """
            QToolTip {
                background-color: #0F172A;
                color: #F8FAFC;
                border: 1px solid rgba(56, 189, 248, 120);
                border-radius: 6px;
                padding: 4px 8px;
                font-size: 12px;
                font-family: 'Microsoft YaHei UI', 'Segoe UI', sans-serif;
            }
            QMenu {
                background-color: #181C28;
                color: #F1F5F9;
                border: 1px solid rgba(255, 255, 255, 35);
                border-radius: 10px;
                padding: 6px;
                font-size: 12px;
                font-family: 'Microsoft YaHei UI', sans-serif;
            }
            QMenu::item {
                padding: 6px 16px;
                border-radius: 6px;
            }
            QMenu::item:selected {
                background-color: rgba(56, 189, 248, 65);
            }
            QMenu::separator {
                height: 1px;
                background: rgba(255, 255, 255, 22);
                margin: 4px 8px;
            }
            """
        )

        root = QVBoxLayout(self)
        root.setContentsMargins(12, 14, 12, 14)
        root.setSpacing(6)
        root.setAlignment(Qt.AlignmentFlag.AlignHCenter)

        # 1. Built-in Tools: Screenshot, Screen Record, Screenshot Folder, Clipboard & Keep-Awake
        self._btn_screenshot = DockIconButton(
            make_screenshot_icon(30),
            "快速截图（框选 / 全屏）",
            icon_px=28,
            accent_bg="rgba(56, 189, 248, 42)",
        )
        self._btn_screenshot.clicked.connect(self.start_screenshot)

        self._btn_record = DockIconButton(
            make_record_icon(30, recording=False),
            f"屏幕录制（区域 / 全屏 · MP4 / GIF）\n保存位置: {self._store.settings.screenshot_save_dir}",
            icon_px=28,
            accent_bg="rgba(239, 68, 68, 48)",
        )
        self._btn_record.clicked.connect(self.start_or_stop_recording)
        self._btn_record.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self._btn_record.customContextMenuRequested.connect(self._show_record_menu)

        self._btn_shot_folder = DockIconButton(
            make_screenshot_folder_icon(30),
            f"截图与录屏保存文件夹\n{self._store.settings.screenshot_save_dir}",
            icon_px=28,
            accent_bg="rgba(251, 191, 36, 42)",
        )
        self._btn_shot_folder.clicked.connect(self.open_screenshot_folder)

        self._btn_clipboard = DockIconButton(
            make_clipboard_icon(30),
            "剪贴板管理（文本 & 图片历史）",
            icon_px=28,
            accent_bg="rgba(167, 139, 250, 42)",
        )
        self._btn_clipboard.clicked.connect(self.toggle_clipboard_panel)

        self._btn_keep_awake = DockIconButton(
            make_keep_awake_icon(30, active=False),
            "屏幕常亮 / 防休眠（已关闭）\n点击开启，保持电脑运行且不熄屏",
            icon_px=28,
            accent_bg="rgba(245, 158, 11, 48)",
        )
        self._btn_keep_awake.clicked.connect(self.toggle_keep_awake)

        root.addWidget(self._btn_screenshot, alignment=Qt.AlignmentFlag.AlignHCenter)
        root.addWidget(self._btn_record, alignment=Qt.AlignmentFlag.AlignHCenter)
        root.addWidget(self._btn_shot_folder, alignment=Qt.AlignmentFlag.AlignHCenter)
        root.addWidget(self._btn_clipboard, alignment=Qt.AlignmentFlag.AlignHCenter)
        root.addWidget(self._btn_keep_awake, alignment=Qt.AlignmentFlag.AlignHCenter)
        root.addWidget(self._make_divider())

        # 2. Custom App Shortcuts Scroll Area
        self._scroll = QScrollArea()
        self._scroll.setWidgetResizable(True)
        self._scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self._scroll.setStyleSheet(
            """
            QScrollArea { background: transparent; }
            QScrollBar:vertical { background: transparent; width: 3px; }
            QScrollBar::handle:vertical { background: rgba(255,255,255,45); border-radius: 1px; }
            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
            """
        )
        self._apps_widget = QWidget()
        self._apps_widget.setStyleSheet("background: transparent;")
        self._apps_layout = QVBoxLayout(self._apps_widget)
        self._apps_layout.setContentsMargins(0, 2, 0, 2)
        self._apps_layout.setSpacing(6)
        self._apps_layout.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignHCenter)
        self._scroll.setWidget(self._apps_widget)
        root.addWidget(self._scroll)

        root.addWidget(self._make_divider())

        # 3. Bottom controls: Add App, Settings, Collapse
        self._btn_add = DockIconButton(
            make_plus_icon(26),
            "添加软件快捷方式（也支持直接拖入图标）",
            icon_px=24,
            accent_bg="rgba(52, 211, 153, 42)",
        )
        self._btn_add.clicked.connect(self.open_add_app_dialog)

        self._btn_settings = DockIconButton(
            make_settings_icon(24),
            "设置",
            icon_px=22,
        )
        self._btn_settings.clicked.connect(self.open_settings_dialog)

        self._btn_collapse = DockIconButton(
            make_collapse_icon(22),
            "收起侧边栏 (Esc)",
            icon_px=20,
        )
        self._btn_collapse.clicked.connect(self.hide_dock)

        root.addWidget(self._btn_add, alignment=Qt.AlignmentFlag.AlignHCenter)
        root.addWidget(self._btn_settings, alignment=Qt.AlignmentFlag.AlignHCenter)
        root.addWidget(self._btn_collapse, alignment=Qt.AlignmentFlag.AlignHCenter)

    @staticmethod
    def _make_divider() -> QFrame:
        line = QFrame()
        line.setFixedSize(36, 1)
        line.setStyleSheet("background-color: rgba(255, 255, 255, 26);")
        return line

    def _setup_tray(self) -> None:
        self._tray = QSystemTrayIcon(make_tray_icon(64), self)
        self._tray.setToolTip("SideDock — 滑动鼠标到屏幕最右侧并点击以呼出")
        menu = QMenu()
        menu.setStyleSheet(self.styleSheet())

        act_show = QAction("显示侧边 Dock", self)
        act_show.triggered.connect(self.show_dock)

        act_shot = QAction("快速截图", self)
        act_shot.triggered.connect(self.start_screenshot)

        self._act_record = QAction("屏幕录制（MP4 / GIF）", self)
        self._act_record.triggered.connect(self.start_or_stop_recording)

        act_shot_dir = QAction("打开截图与录屏文件夹", self)
        act_shot_dir.triggered.connect(self.open_screenshot_folder)

        act_clip = QAction("打开剪贴板管理", self)
        act_clip.triggered.connect(self._show_dock_and_clipboard)

        self._act_keep_awake = QAction("屏幕常亮（防休眠 / 防熄屏）", self)
        self._act_keep_awake.setCheckable(True)
        self._act_keep_awake.setChecked(self._keep_awake)
        self._act_keep_awake.triggered.connect(self.toggle_keep_awake)

        act_add = QAction("添加软件快捷方式...", self)
        act_add.triggered.connect(self.open_add_app_dialog)

        act_settings = QAction("设置...", self)
        act_settings.triggered.connect(self.open_settings_dialog)

        act_quit = QAction("退出 SideDock", self)
        act_quit.triggered.connect(self.quit_app)

        menu.addAction(act_show)
        menu.addAction(act_shot)
        menu.addAction(self._act_record)
        menu.addAction(act_shot_dir)
        menu.addAction(act_clip)
        menu.addAction(self._act_keep_awake)
        menu.addSeparator()
        menu.addAction(act_add)
        menu.addAction(act_settings)
        menu.addSeparator()
        menu.addAction(act_quit)

        self._tray.setContextMenu(menu)
        self._tray.activated.connect(self._on_tray_activated)
        self._tray.show()

    def _on_tray_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason in (
            QSystemTrayIcon.ActivationReason.Trigger,
            QSystemTrayIcon.ActivationReason.DoubleClick,
        ):
            if self.isVisible():
                self.hide_dock()
            else:
                self.show_dock()

    def _show_dock_and_clipboard(self) -> None:
        if not self.isVisible():
            self.show_dock()
        QTimer.singleShot(210, self._open_clipboard_panel)

    def _rebuild_shortcuts(self) -> None:
        while self._apps_layout.count():
            child = self._apps_layout.takeAt(0)
            w = child.widget()
            if w is not None:
                w.deleteLater()

        if not self._store.shortcuts:
            empty_btn = QPushButton("＋")
            empty_btn.setFixedSize(44, 44)
            empty_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            empty_btn.setToolTip("点击添加常用软件快捷方式")
            empty_btn.setStyleSheet(
                """
                QPushButton {
                    background: rgba(255, 255, 255, 6);
                    color: #64748B;
                    border: 1.5px dashed rgba(148, 163, 184, 90);
                    border-radius: 13px;
                    font-size: 18px;
                }
                QPushButton:hover {
                    border-color: #34D399;
                    color: #34D399;
                    background: rgba(52, 211, 153, 20);
                }
                """
            )
            empty_btn.clicked.connect(self.open_add_app_dialog)
            self._apps_layout.addWidget(empty_btn, alignment=Qt.AlignmentFlag.AlignHCenter)
        else:
            for sc in self._store.shortcuts:
                icon = get_app_icon(sc.path, sc.icon_path, size=48)
                btn = DockIconButton(icon, f"{sc.name}\n(右键管理快捷方式)", icon_px=34)
                btn.clicked.connect(lambda _c=False, s=sc: self._launch_shortcut(s))
                btn.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
                btn.customContextMenuRequested.connect(
                    lambda pos, b=btn, s=sc: self._show_shortcut_menu(b, pos, s)
                )
                self._apps_layout.addWidget(btn, alignment=Qt.AlignmentFlag.AlignHCenter)

        self._resize_and_reposition(keep_visible=self.isVisible())

    def _compute_target_geometry(self) -> tuple[QRect, QPoint]:
        screen = _get_rightmost_screen()
        geo = screen.availableGeometry()

        n_apps = max(1, len(self._store.shortcuts))
        apps_needed_h = n_apps * 54 + 4
        max_dock_h = int(geo.height() * 0.84)
        fixed_chrome_h = 28 + (5 * 54) + (3 * 54) + 34  # margins + top5 + bottom3 + dividers
        scroll_h = min(apps_needed_h, max(60, max_dock_h - fixed_chrome_h))
        self._scroll.setFixedHeight(scroll_h)

        dock_h = min(max_dock_h, fixed_chrome_h + scroll_h)
        target_x = geo.right() - self.DOCK_WIDTH - self.MARGIN_RIGHT + 1
        target_y = geo.top() + (geo.height() - dock_h) // 2
        offscreen_pos = QPoint(geo.right() + 6, target_y)
        return QRect(target_x, target_y, self.DOCK_WIDTH, dock_h), offscreen_pos

    def _resize_and_reposition(self, keep_visible: bool) -> None:
        rect, _ = self._compute_target_geometry()
        self.setFixedSize(rect.width(), rect.height())
        if keep_visible:
            self.move(rect.topLeft())

    def show_dock(self) -> None:
        if self.isVisible() and not self._is_hiding:
            self.raise_()
            self.activateWindow()
            return

        self._is_hiding = False
        self._trigger.hide()
        target_rect, offscreen_pos = self._compute_target_geometry()
        self.setFixedSize(target_rect.width(), target_rect.height())

        self._anim.stop()

        self.move(offscreen_pos)
        self.show()
        self.raise_()
        self.activateWindow()

        self._anim.setStartValue(offscreen_pos)
        self._anim.setEndValue(target_rect.topLeft())
        self._anim.start()

    def hide_dock(self) -> None:
        self._clipboard_panel.hide()
        self._btn_clipboard.set_active(False)

        if not self.isVisible():
            self._trigger.reposition()
            self._trigger.show()
            return

        self._is_hiding = True
        _, offscreen_pos = self._compute_target_geometry()
        self._anim.stop()
        self._anim.setStartValue(self.pos())
        self._anim.setEndValue(offscreen_pos)
        self._anim.start()

    def _on_anim_finished(self) -> None:
        if self._is_hiding:
            self._finish_hide()

    def _finish_hide(self) -> None:
        self._is_hiding = False
        self.hide()
        self._trigger.reposition()
        self._trigger.show()

    def _on_app_state_changed(self, state: Qt.ApplicationState) -> None:
        if (
            state != Qt.ApplicationState.ApplicationActive
            and self.isVisible()
            and not self._busy_modal
            and self._store.settings.auto_hide_on_blur
        ):
            self.hide_dock()

    # ------------------------------------------------------------------
    # Features: Screenshot, Clipboard, Shortcuts, Settings
    # ------------------------------------------------------------------

    def start_screenshot(self) -> None:
        self._busy_modal = True
        self._clipboard_panel.hide()
        self._btn_clipboard.set_active(False)
        self.hide()
        self._trigger.hide()

        # Give Windows ~180ms to fully repaint without the dock before grabbing screen
        QTimer.singleShot(180, self._launch_screenshot_overlay)

    def _launch_screenshot_overlay(self) -> None:
        self._screenshot_overlay = ScreenshotOverlay(self._store.settings.screenshot_save_dir)
        self._screenshot_overlay.finished.connect(self._on_screenshot_finished)
        self._screenshot_overlay.start()

    def _on_screenshot_finished(self) -> None:
        self._screenshot_overlay = None
        self._busy_modal = False
        self._trigger.reposition()
        self._trigger.show()

    def toggle_clipboard_panel(self) -> None:
        if self._clipboard_panel.isVisible():
            self._clipboard_panel.hide()
            self._btn_clipboard.set_active(False)
        else:
            self._open_clipboard_panel()

    def _open_clipboard_panel(self) -> None:
        screen = _get_rightmost_screen()
        geo = screen.availableGeometry()
        self._clipboard_panel.show_beside(self.pos(), self.height(), geo)
        self._btn_clipboard.set_active(True)

    def _on_clipboard_item_copied(self) -> None:
        self.hide_dock()

    def _launch_shortcut(self, sc: AppShortcut) -> None:
        ok, err = launch_app(sc.path, sc.args, sc.working_dir)
        if not ok:
            self._busy_modal = True
            QMessageBox.warning(self, "启动失败", err)
            self._busy_modal = False
            return
        if self._store.settings.auto_hide_on_launch:
            self.hide_dock()

    def _show_shortcut_menu(self, btn: QPushButton, pos: QPoint, sc: AppShortcut) -> None:
        self._busy_modal = True
        menu = QMenu(self)
        act_open = menu.addAction("▶  打开程序")
        act_loc = menu.addAction("📂  打开所在文件夹")
        menu.addSeparator()
        act_up = menu.addAction("↑  上移")
        act_down = menu.addAction("↓  下移")
        act_rename = menu.addAction("✎  重命名")
        menu.addSeparator()
        act_remove = menu.addAction("🗑  移除快捷方式")

        chosen = menu.exec(btn.mapToGlobal(pos))
        if chosen == act_open:
            self._busy_modal = False
            self._launch_shortcut(sc)
            return
        elif chosen == act_loc:
            open_file_location(sc.path)
        elif chosen == act_up:
            if self._store.move_shortcut(sc.id, -1):
                self._rebuild_shortcuts()
        elif chosen == act_down:
            if self._store.move_shortcut(sc.id, 1):
                self._rebuild_shortcuts()
        elif chosen == act_rename:
            new_name, ok = QInputDialog.getText(self, "重命名快捷方式", "名称:", text=sc.name)
            if ok and new_name.strip():
                self._store.rename_shortcut(sc.id, new_name.strip())
                self._rebuild_shortcuts()
        elif chosen == act_remove:
            self._store.remove_shortcut(sc.id)
            self._rebuild_shortcuts()
            show_toast(f"已移除「{sc.name}」")
        self._busy_modal = False

    def _add_files_as_shortcuts(self, file_paths: list[str]) -> int:
        added = 0
        for raw_path in file_paths:
            if not raw_path or not os.path.exists(raw_path):
                continue
            resolved = resolve_shortcut_file(raw_path)
            sc = AppShortcut.create(
                name=resolved.name,
                path=resolved.path,
                args=resolved.args,
                working_dir=resolved.working_dir,
                icon_path=resolved.icon_path,
            )
            self._store.add_shortcut(sc)
            added += 1
        if added:
            self._rebuild_shortcuts()
            show_toast(f"✓ 已添加 {added} 个软件快捷方式")
        return added

    def open_add_app_dialog(self) -> None:
        self._busy_modal = True
        dlg = AddAppDialog(self if self.isVisible() else None)
        if dlg.exec() == QDialog.DialogCode.Accepted and dlg.selected_files:
            self._add_files_as_shortcuts(dlg.selected_files)
        self._busy_modal = False

    def start_or_stop_recording(self) -> None:
        if self._recorder.is_recording:
            self._recorder.stop_recording(discard=False)
            if self.isVisible():
                self.hide_dock()
            return
        if self._recorder.is_active or self._busy_modal:
            return
        self._busy_modal = True
        self._clipboard_panel.hide()
        self._btn_clipboard.set_active(False)
        self.hide()
        self._trigger.hide()
        QTimer.singleShot(180, self._launch_recorder_selector)

    def _launch_recorder_selector(self) -> None:
        self._recorder.begin_selection(
            save_dir=self._store.settings.screenshot_save_dir,
            fps=self._store.settings.recording_fps,
        )

    def _on_recorder_state_changed(self, active: bool) -> None:
        is_rec = self._recorder.is_recording
        self._btn_record.setIcon(make_record_icon(30, recording=is_rec))
        self._btn_record.set_active(is_rec)
        if is_rec:
            self._btn_record.setToolTip("正在录制屏幕 · 点击立即停止并保存")
            self._act_record.setText("⏹ 停止录制并保存")
        else:
            self._btn_record.setToolTip(
                f"屏幕录制（区域 / 全屏 · MP4 / GIF）\n保存位置: {self._store.settings.screenshot_save_dir}"
            )
            self._act_record.setText("屏幕录制（MP4 / GIF）")

        if not active:
            self._busy_modal = False
            if not self.isVisible():
                self._trigger.reposition()
                self._trigger.show()
        elif is_rec:
            # Recording started: release modal lock & restore right-edge bar so Dock stays usable
            self._busy_modal = False
            if not self.isVisible():
                self._trigger.reposition()
                self._trigger.show()

    def _show_record_menu(self, pos: QPoint) -> None:
        self._busy_modal = True
        menu = QMenu(self)
        act_toggle = menu.addAction(
            "⏹  停止并保存录制" if self._recorder.is_recording else "●  开始屏幕录制"
        )
        act_folder = menu.addAction("📂  打开截图与录屏文件夹")
        chosen = menu.exec(self._btn_record.mapToGlobal(pos))
        self._busy_modal = False
        if chosen == act_toggle:
            self.start_or_stop_recording()
        elif chosen == act_folder:
            self.open_screenshot_folder()

    def open_screenshot_folder(self) -> None:
        folder = Path(self._store.settings.screenshot_save_dir)
        try:
            folder.mkdir(parents=True, exist_ok=True)
            os.startfile(str(folder))  # type: ignore[attr-defined]
        except Exception as exc:
            self._busy_modal = True
            QMessageBox.warning(self, "打开失败", f"无法打开保存文件夹:\n{folder}\n\n{exc}")
            self._busy_modal = False
            return
        if self._store.settings.auto_hide_on_launch:
            self.hide_dock()

    def open_settings_dialog(self) -> None:
        self._busy_modal = True
        dlg = SettingsDialog(self._store, self if self.isVisible() else None)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self._trigger.set_trigger_width(self._store.settings.trigger_width)
            self._clipboard_service.set_max_items(self._store.settings.max_clipboard_items)
            self._btn_shot_folder.setToolTip(
                f"截图与录屏保存文件夹\n{self._store.settings.screenshot_save_dir}"
            )
            if not self._recorder.is_recording:
                self._btn_record.setToolTip(
                    f"屏幕录制（区域 / 全屏 · MP4 / GIF）\n保存位置: {self._store.settings.screenshot_save_dir}"
                )
            show_toast("✓ 设置已保存")
        self._busy_modal = False

    def _keep_awake_heartbeat(self) -> None:
        if self._keep_awake:
            _apply_keep_awake(True)

    def _sync_keep_awake_state(self, apply_os: bool = True) -> None:
        enabled = self._keep_awake
        if apply_os:
            _apply_keep_awake(enabled)
        if enabled:
            if not self._keep_awake_timer.isActive():
                self._keep_awake_timer.start()
        else:
            self._keep_awake_timer.stop()

        self._btn_keep_awake.setIcon(make_keep_awake_icon(30, active=enabled))
        self._btn_keep_awake.set_active(enabled)
        if enabled:
            self._btn_keep_awake.setToolTip("屏幕常亮：已开启（防休眠 & 防熄屏）\n点击关闭")
            self._trigger.setToolTip("点击展开 SideDock（屏幕常亮中）")
            self._tray.setToolTip("SideDock — 屏幕常亮已开启（防休眠 / 防熄屏）")
        else:
            self._btn_keep_awake.setToolTip("屏幕常亮 / 防休眠（已关闭）\n点击开启，保持电脑运行且不熄屏")
            self._trigger.setToolTip("点击展开 SideDock")
            self._tray.setToolTip("SideDock — 滑动鼠标到屏幕最右侧并点击以呼出")
        if hasattr(self, "_act_keep_awake"):
            self._act_keep_awake.setChecked(enabled)

    def toggle_keep_awake(self) -> None:
        self._keep_awake = not self._keep_awake
        self._sync_keep_awake_state(apply_os=True)
        if self._keep_awake:
            show_toast("☀ 已开启屏幕常亮（电脑正常运行且不会熄屏/休眠）", duration_ms=2400)
        else:
            show_toast("🌙 已关闭屏幕常亮，恢复系统电源设置", duration_ms=2000)

    def quit_app(self) -> None:
        if self._recorder.is_recording:
            self._recorder.stop_recording(discard=False)
        self._recorder.wait_for_finish()
        self._keep_awake_timer.stop()
        _apply_keep_awake(False)
        self._tray.hide()
        self._clipboard_panel.close()
        self._trigger.close()
        self.close()
        QApplication.quit()

    # ------------------------------------------------------------------
    # Painting, Drag & Drop, Keyboard
    # ------------------------------------------------------------------

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = self.rect().adjusted(1, 1, -1, -1)
        p.setBrush(QColor(20, 23, 32, 238))
        p.setPen(QPen(QColor(255, 255, 255, 34), 1.2))
        p.drawRoundedRect(rect, 22, 22)
        p.end()

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:  # noqa: N802
        if event.mimeData().hasUrls():
            event.acceptProposedAction()

    def dropEvent(self, event: QDropEvent) -> None:  # noqa: N802
        paths = [u.toLocalFile() for u in event.mimeData().urls() if u.isLocalFile()]
        if paths:
            self._add_files_as_shortcuts(paths)

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802
        if event.key() == Qt.Key.Key_Escape:
            self.hide_dock()
        super().keyPressEvent(event)
