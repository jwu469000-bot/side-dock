"""Clipboard history monitor service and sleek dark-glass flyout manager panel."""

from __future__ import annotations

import hashlib
import json
import uuid
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QBuffer, QIODevice, QObject, QPoint, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QImage, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from config import CLIPBOARD_FILE, CLIPBOARD_IMG_DIR, ensure_dirs
from screenshot_tool import show_toast


@dataclass
class ClipboardEntry:
    id: str
    kind: str  # "text" or "image"
    text: str = ""
    image_file: str = ""
    width: int = 0
    height: int = 0
    timestamp: str = ""
    pinned: bool = False
    digest: str = ""


class ClipboardService(QObject):
    """Monitors the system clipboard for text & image changes and persists history."""

    changed = Signal()

    def __init__(self, max_items: int = 100, parent: QObject | None = None) -> None:
        super().__init__(parent)
        ensure_dirs()
        self.max_items = max_items
        self.items: list[ClipboardEntry] = []
        self._suppress_digest: str | None = None
        self._load()

        self._clipboard = QApplication.clipboard()
        self._clipboard.dataChanged.connect(self._on_clipboard_changed)

    def _load(self) -> None:
        if not CLIPBOARD_FILE.exists():
            return
        try:
            raw = json.loads(CLIPBOARD_FILE.read_text(encoding="utf-8"))
        except Exception:
            return
        loaded: list[ClipboardEntry] = []
        for item in raw:
            if not isinstance(item, dict):
                continue
            kind = item.get("kind", "text")
            if kind == "image":
                img_path = CLIPBOARD_IMG_DIR / str(item.get("image_file", ""))
                if not img_path.is_file():
                    continue
            loaded.append(
                ClipboardEntry(
                    id=str(item.get("id") or uuid.uuid4().hex[:10]),
                    kind=kind,
                    text=str(item.get("text", "")),
                    image_file=str(item.get("image_file", "")),
                    width=int(item.get("width", 0)),
                    height=int(item.get("height", 0)),
                    timestamp=str(item.get("timestamp", "")),
                    pinned=bool(item.get("pinned", False)),
                    digest=str(item.get("digest", "")),
                )
            )
        self.items = loaded
        self._sort_items()
        before = len(self.items)
        self._trim()
        if len(self.items) != before:
            self._save()

    def set_max_items(self, max_items: int) -> None:
        self.max_items = max(10, min(500, int(max_items)))
        before = len(self.items)
        self._trim()
        if len(self.items) != before:
            self._save()
            self.changed.emit()

    def _save(self) -> None:
        ensure_dirs()
        tmp = CLIPBOARD_FILE.with_suffix(".tmp")
        tmp.write_text(
            json.dumps([asdict(x) for x in self.items], ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        tmp.replace(CLIPBOARD_FILE)

    def _sort_items(self) -> None:
        # Pinned items stay on top, preserving relative recency within each group
        pinned = [x for x in self.items if x.pinned]
        normal = [x for x in self.items if not x.pinned]
        self.items = pinned + normal

    def _trim(self) -> None:
        pinned = [x for x in self.items if x.pinned]
        normal = [x for x in self.items if not x.pinned]
        overflow = normal[self.max_items :]
        normal = normal[: self.max_items]
        for old in overflow:
            self._remove_image_file(old)
        self.items = pinned + normal

    @staticmethod
    def _remove_image_file(entry: ClipboardEntry) -> None:
        if entry.kind == "image" and entry.image_file:
            p = CLIPBOARD_IMG_DIR / entry.image_file
            try:
                if p.exists():
                    p.unlink()
            except OSError:
                pass

    def _on_clipboard_changed(self) -> None:
        mime = self._clipboard.mimeData()
        if mime is None:
            return

        now_str = datetime.now().strftime("%m-%d %H:%M")

        if mime.hasImage():
            img = self._clipboard.image()
            if img.isNull():
                return
            buf = QBuffer()
            buf.open(QIODevice.OpenModeFlag.WriteOnly)
            img.save(buf, "PNG")
            raw_bytes = bytes(buf.data())
            if not raw_bytes:
                return
            digest = "img:" + hashlib.sha256(raw_bytes).hexdigest()[:24]
            if digest == self._suppress_digest:
                self._suppress_digest = None
                return

            existing = next((x for x in self.items if x.digest == digest), None)
            if existing is not None:
                self.items.remove(existing)
                existing.timestamp = now_str
                self.items.insert(0, existing)
            else:
                entry_id = uuid.uuid4().hex[:10]
                fname = f"{entry_id}.png"
                (CLIPBOARD_IMG_DIR / fname).write_bytes(raw_bytes)
                entry = ClipboardEntry(
                    id=entry_id,
                    kind="image",
                    image_file=fname,
                    width=img.width(),
                    height=img.height(),
                    timestamp=now_str,
                    pinned=False,
                    digest=digest,
                )
                self.items.insert(0, entry)

            self._sort_items()
            self._trim()
            self._save()
            self.changed.emit()
            return

        if mime.hasText():
            text = self._clipboard.text()
            if not text or not text.strip():
                return
            digest = "txt:" + hashlib.sha256(text.encode("utf-8", errors="ignore")).hexdigest()[:24]
            if digest == self._suppress_digest:
                self._suppress_digest = None
                return

            existing = next((x for x in self.items if x.digest == digest), None)
            if existing is not None:
                self.items.remove(existing)
                existing.timestamp = now_str
                self.items.insert(0, existing)
            else:
                entry = ClipboardEntry(
                    id=uuid.uuid4().hex[:10],
                    kind="text",
                    text=text,
                    timestamp=now_str,
                    pinned=False,
                    digest=digest,
                )
                self.items.insert(0, entry)

            self._sort_items()
            self._trim()
            self._save()
            self.changed.emit()

    def copy_to_clipboard(self, entry_id: str) -> bool:
        entry = next((x for x in self.items if x.id == entry_id), None)
        if entry is None:
            return False
        self._suppress_digest = entry.digest
        if entry.kind == "text":
            self._clipboard.setText(entry.text)
            show_toast("✓ 文本已复制到剪贴板")
            return True
        if entry.kind == "image":
            img_path = CLIPBOARD_IMG_DIR / entry.image_file
            img = QImage(str(img_path))
            if not img.isNull():
                self._clipboard.setImage(img)
                show_toast("✓ 图片已复制到剪贴板")
                return True
        self._suppress_digest = None
        return False

    def toggle_pin(self, entry_id: str) -> None:
        for item in self.items:
            if item.id == entry_id:
                item.pinned = not item.pinned
                break
        self._sort_items()
        self._save()
        self.changed.emit()

    def delete_item(self, entry_id: str) -> None:
        target = next((x for x in self.items if x.id == entry_id), None)
        if target is None:
            return
        self._remove_image_file(target)
        self.items.remove(target)
        self._save()
        self.changed.emit()

    def clear_unpinned(self) -> None:
        for item in self.items:
            if not item.pinned:
                self._remove_image_file(item)
        self.items = [x for x in self.items if x.pinned]
        self._save()
        self.changed.emit()


class ClipboardCard(QFrame):
    """Clickable card representing one clipboard item."""

    clicked = Signal(str)
    pin_toggled = Signal(str)
    deleted = Signal(str)

    def __init__(self, entry: ClipboardEntry, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._entry_id = entry.id
        self.setObjectName("clipCard")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setStyleSheet(
            """
            QFrame#clipCard {
                background-color: rgba(255, 255, 255, 13);
                border: 1px solid rgba(255, 255, 255, 18);
                border-radius: 10px;
            }
            QFrame#clipCard:hover {
                background-color: rgba(56, 189, 248, 28);
                border: 1px solid rgba(56, 189, 248, 105);
            }
            QPushButton#miniBtn {
                background: transparent;
                color: #94A3B8;
                border: none;
                border-radius: 5px;
                font-size: 12px;
                padding: 2px 5px;
            }
            QPushButton#miniBtn:hover {
                background: rgba(255, 255, 255, 25);
                color: #F8FAFC;
            }
            """
        )

        root = QVBoxLayout(self)
        root.setContentsMargins(10, 8, 10, 8)
        root.setSpacing(5)

        # Header meta row
        top = QHBoxLayout()
        top.setSpacing(6)
        tag_text = "图片" if entry.kind == "image" else "文本"
        tag_color = "#38BDF8" if entry.kind == "image" else "#A78BFA"
        tag = QLabel(tag_text)
        tag.setStyleSheet(
            f"color: {tag_color}; font-size: 10px; font-weight: 700; "
            "background: rgba(255,255,255,14); border-radius: 4px; padding: 1px 5px;"
        )
        top.addWidget(tag)

        meta_str = (
            f"{entry.width}×{entry.height} · {entry.timestamp}"
            if entry.kind == "image"
            else f"{len(entry.text)} 字 · {entry.timestamp}"
        )
        meta = QLabel(meta_str)
        meta.setStyleSheet("color: #94A3B8; font-size: 10px;")
        top.addWidget(meta)
        top.addStretch()

        pin_btn = QPushButton("★" if entry.pinned else "☆")
        pin_btn.setObjectName("miniBtn")
        pin_btn.setToolTip("取消置顶" if entry.pinned else "置顶")
        if entry.pinned:
            pin_btn.setStyleSheet(
                "QPushButton#miniBtn { color: #FBBF24; background: transparent; border: none; font-size: 13px; padding: 1px 5px; }"
            )
        pin_btn.clicked.connect(lambda: self.pin_toggled.emit(self._entry_id))

        del_btn = QPushButton("✕")
        del_btn.setObjectName("miniBtn")
        del_btn.setToolTip("删除")
        del_btn.clicked.connect(lambda: self.deleted.emit(self._entry_id))

        top.addWidget(pin_btn)
        top.addWidget(del_btn)
        root.addLayout(top)

        # Content body
        if entry.kind == "image":
            img_lbl = QLabel()
            img_path = CLIPBOARD_IMG_DIR / entry.image_file
            pm = QPixmap(str(img_path))
            if not pm.isNull():
                scaled = pm.scaled(
                    290,
                    110,
                    Qt.AspectRatioMode.KeepAspectRatio,
                    Qt.TransformationMode.SmoothTransformation,
                )
                img_lbl.setPixmap(scaled)
                img_lbl.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
            else:
                img_lbl.setText("[图片已失效]")
                img_lbl.setStyleSheet("color: #94A3B8; font-size: 12px;")
            root.addWidget(img_lbl)
        else:
            preview = entry.text.strip().replace("\r\n", "\n")
            lines = preview.splitlines()
            if len(lines) > 3:
                preview = "\n".join(lines[:3]) + " …"
            if len(preview) > 150:
                preview = preview[:150] + "…"
            txt = QLabel(preview)
            txt.setWordWrap(True)
            txt.setStyleSheet(
                "color: #F1F5F9; font-size: 12px; line-height: 1.35; "
                "font-family: 'Microsoft YaHei UI', 'Segoe UI', sans-serif;"
            )
            txt.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
            root.addWidget(txt)

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit(self._entry_id)
        super().mousePressEvent(event)


class ClipboardPanel(QWidget):
    """Floating dark frosted-glass clipboard manager panel anchored to the left of the Dock."""

    item_copied = Signal()

    def __init__(self, service: ClipboardService, parent: QWidget | None = None) -> None:
        super().__init__(
            parent,
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool,
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self._service = service
        self._filter_mode = "all"  # all | text | image | pinned
        self.setFixedSize(350, 480)

        self._build_ui()
        self._service.changed.connect(self._refresh_list)
        self._refresh_list()

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(14, 14, 14, 14)
        outer.setSpacing(10)

        # Header
        header = QHBoxLayout()
        title = QLabel("剪贴板管理")
        title.setStyleSheet(
            "color: #F8FAFC; font-size: 15px; font-weight: 700; "
            "font-family: 'Microsoft YaHei UI', sans-serif;"
        )
        self._count_lbl = QLabel("0")
        self._count_lbl.setStyleSheet(
            "color: #38BDF8; font-size: 11px; font-weight: 700; "
            "background: rgba(56, 189, 248, 28); border-radius: 8px; padding: 2px 7px;"
        )

        clear_btn = QPushButton("清空")
        clear_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        clear_btn.setToolTip("清空所有未置顶记录")
        clear_btn.setStyleSheet(
            "QPushButton { background: rgba(255,255,255,14); color: #CBD5E1; border: none; "
            "border-radius: 6px; padding: 4px 10px; font-size: 11px; }"
            "QPushButton:hover { background: rgba(239,68,68,160); color: #FFFFFF; }"
        )
        clear_btn.clicked.connect(self._service.clear_unpinned)

        close_btn = QPushButton("✕")
        close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        close_btn.setStyleSheet(
            "QPushButton { background: transparent; color: #94A3B8; border: none; "
            "border-radius: 6px; padding: 3px 7px; font-size: 12px; }"
            "QPushButton:hover { background: rgba(255,255,255,20); color: #FFFFFF; }"
        )
        close_btn.clicked.connect(self.hide)

        header.addWidget(title)
        header.addWidget(self._count_lbl)
        header.addStretch()
        header.addWidget(clear_btn)
        header.addWidget(close_btn)
        outer.addLayout(header)

        # Search bar
        self._search = QLineEdit()
        self._search.setPlaceholderText("搜索剪贴板历史...")
        self._search.setClearButtonEnabled(True)
        self._search.setStyleSheet(
            "QLineEdit { background: rgba(255,255,255,14); color: #F8FAFC; "
            "border: 1px solid rgba(255,255,255,24); border-radius: 8px; "
            "padding: 6px 10px; font-size: 12px; font-family: 'Microsoft YaHei UI', sans-serif; }"
            "QLineEdit:focus { border: 1px solid #38BDF8; background: rgba(255,255,255,20); }"
        )
        self._search.textChanged.connect(self._refresh_list)
        outer.addWidget(self._search)

        # Filter pills
        tabs = QHBoxLayout()
        tabs.setSpacing(6)
        self._tab_buttons: dict[str, QPushButton] = {}
        for mode, label in (("all", "全部"), ("text", "文本"), ("image", "图片"), ("pinned", "置顶")):
            btn = QPushButton(label)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda _checked=False, m=mode: self._set_filter(m))
            self._tab_buttons[mode] = btn
            tabs.addWidget(btn)
        tabs.addStretch()
        outer.addLayout(tabs)
        self._update_tab_styles()

        # Scroll area for cards
        self._scroll = QScrollArea()
        self._scroll.setWidgetResizable(True)
        self._scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._scroll.setStyleSheet(
            """
            QScrollArea { background: transparent; }
            QScrollBar:vertical {
                background: transparent; width: 5px; margin: 2px 0;
            }
            QScrollBar::handle:vertical {
                background: rgba(255, 255, 255, 45); border-radius: 2px; min-height: 24px;
            }
            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
            """
        )
        self._container = QWidget()
        self._container.setStyleSheet("background: transparent;")
        self._cards_layout = QVBoxLayout(self._container)
        self._cards_layout.setContentsMargins(0, 0, 4, 0)
        self._cards_layout.setSpacing(8)
        self._scroll.setWidget(self._container)
        outer.addWidget(self._scroll)

        tip = QLabel("点击任意条目即可重新复制到剪贴板")
        tip.setAlignment(Qt.AlignmentFlag.AlignCenter)
        tip.setStyleSheet("color: #64748B; font-size: 11px;")
        outer.addWidget(tip)

    def _set_filter(self, mode: str) -> None:
        self._filter_mode = mode
        self._update_tab_styles()
        self._refresh_list()

    def _update_tab_styles(self) -> None:
        for mode, btn in self._tab_buttons.items():
            active = mode == self._filter_mode
            if active:
                btn.setStyleSheet(
                    "QPushButton { background: rgba(56,189,248,55); color: #38BDF8; "
                    "border: 1px solid rgba(56,189,248,110); border-radius: 7px; "
                    "padding: 3px 10px; font-size: 11px; font-weight: 600; }"
                )
            else:
                btn.setStyleSheet(
                    "QPushButton { background: rgba(255,255,255,10); color: #94A3B8; "
                    "border: 1px solid transparent; border-radius: 7px; "
                    "padding: 3px 10px; font-size: 11px; }"
                    "QPushButton:hover { background: rgba(255,255,255,22); color: #E2E8F0; }"
                )

    def _refresh_list(self) -> None:
        while self._cards_layout.count():
            child = self._cards_layout.takeAt(0)
            w = child.widget()
            if w is not None:
                w.deleteLater()

        query = self._search.text().strip().lower()
        filtered: list[ClipboardEntry] = []
        for item in self._service.items:
            if self._filter_mode == "text" and item.kind != "text":
                continue
            if self._filter_mode == "image" and item.kind != "image":
                continue
            if self._filter_mode == "pinned" and not item.pinned:
                continue
            if query:
                if item.kind == "text" and query not in item.text.lower():
                    continue
                if item.kind == "image" and query not in "图片 image png screenshot":
                    continue
            filtered.append(item)

        self._count_lbl.setText(str(len(self._service.items)))

        if not filtered:
            empty = QLabel("暂无剪贴板记录\n复制文本或图片后会自动保存在这里")
            empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
            empty.setStyleSheet("color: #64748B; font-size: 12px; padding: 48px 16px;")
            self._cards_layout.addWidget(empty)
        else:
            for entry in filtered:
                card = ClipboardCard(entry, self._container)
                card.clicked.connect(self._on_card_clicked)
                card.pin_toggled.connect(self._service.toggle_pin)
                card.deleted.connect(self._service.delete_item)
                self._cards_layout.addWidget(card)
        self._cards_layout.addStretch()

    def _on_card_clicked(self, entry_id: str) -> None:
        if self._service.copy_to_clipboard(entry_id):
            self.item_copied.emit()

    def show_beside(self, dock_rect_top_left: QPoint, dock_height: int, screen_geo) -> None:
        x = dock_rect_top_left.x() - self.width() - 12
        y = dock_rect_top_left.y() + (dock_height - self.height()) // 2
        y = max(screen_geo.top() + 16, min(screen_geo.bottom() - self.height() - 16, y))
        x = max(screen_geo.left() + 16, x)
        self.move(x, y)
        self._refresh_list()
        self.show()
        self.raise_()
        self.activateWindow()

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setBrush(QColor(22, 25, 34, 240))
        p.setPen(QPen(QColor(255, 255, 255, 32), 1.2))
        p.drawRoundedRect(self.rect().adjusted(1, 1, -1, -1), 16, 16)
        p.end()

    def keyPressEvent(self, event) -> None:  # noqa: N802
        if event.key() == Qt.Key.Key_Escape:
            self.hide()
        super().keyPressEvent(event)
