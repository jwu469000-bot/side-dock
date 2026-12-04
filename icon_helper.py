"""Windows icon extraction, .lnk resolution, app launching, and custom vector icons."""

from __future__ import annotations

import ctypes
import os
import subprocess
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QFileInfo, QPointF, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QIcon, QImage, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import QFileIconProvider

try:
    import win32com.client
    import win32con
    import win32gui
    import win32ui

    HAS_PYWIN32 = True
except Exception:
    HAS_PYWIN32 = False


_icon_provider: QFileIconProvider | None = None


def _get_icon_provider() -> QFileIconProvider:
    global _icon_provider
    if _icon_provider is None:
        _icon_provider = QFileIconProvider()
    return _icon_provider


@dataclass
class ResolvedShortcut:
    name: str
    path: str
    args: str = ""
    working_dir: str = ""
    icon_path: str = ""


def resolve_shortcut_file(file_path: str) -> ResolvedShortcut:
    """Resolve a .lnk or regular file into launch metadata."""
    p = Path(file_path)
    name = p.stem

    if p.suffix.lower() == ".lnk" and HAS_PYWIN32:
        try:
            shell = win32com.client.Dispatch("WScript.Shell")
            sc = shell.CreateShortcut(str(p))
            target = (sc.TargetPath or "").strip()
            args = (sc.Arguments or "").strip()
            working_dir = (sc.WorkingDirectory or "").strip()
            icon_loc = (sc.IconLocation or "").strip()
            icon_file = ""
            if icon_loc:
                candidate = icon_loc.split(",")[0].strip().strip('"')
                if candidate and os.path.exists(candidate):
                    icon_file = candidate
            if target and os.path.exists(target):
                return ResolvedShortcut(
                    name=name,
                    path=target,
                    args=args,
                    working_dir=working_dir or str(Path(target).parent),
                    icon_path=icon_file or str(p),
                )
        except Exception:
            pass

    return ResolvedShortcut(
        name=name,
        path=str(p),
        args="",
        working_dir=str(p.parent) if p.is_file() else str(p),
        icon_path=str(p),
    )


def _hicon_to_qpixmap(hicon: int, size: int = 48) -> QPixmap | None:
    if not HAS_PYWIN32 or not hicon:
        return None
    hdc = None
    mem_dc = None
    bmp = None
    try:
        hdc = win32gui.GetDC(0)
        mem_dc = win32ui.CreateDCFromHandle(hdc)
        compat_dc = mem_dc.CreateCompatibleDC()
        bmp = win32ui.CreateBitmap()
        bmp.CreateCompatibleBitmap(mem_dc, size, size)
        compat_dc.SelectObject(bmp)

        # Fill with transparent/black and draw icon with alpha
        win32gui.DrawIconEx(
            compat_dc.GetHandleOutput(),
            0,
            0,
            hicon,
            size,
            size,
            0,
            None,
            win32con.DI_NORMAL,
        )
        bmp_info = bmp.GetInfo()
        bmp_bytes = bmp.GetBitmapBits(True)
        qimg = QImage(
            bmp_bytes,
            bmp_info["bmWidth"],
            bmp_info["bmHeight"],
            QImage.Format.Format_ARGB32,
        ).copy()
        compat_dc.DeleteDC()
        return QPixmap.fromImage(qimg)
    except Exception:
        return None
    finally:
        if bmp is not None:
            try:
                win32gui.DeleteObject(bmp.GetHandle())
            except Exception:
                pass
        if mem_dc is not None:
            try:
                mem_dc.DeleteDC()
            except Exception:
                pass
        if hdc:
            try:
                win32gui.ReleaseDC(0, hdc)
            except Exception:
                pass


def _extract_exe_icon_win32(path: str, size: int = 48) -> QPixmap | None:
    """Try PrivateExtractIconsW for crisp 48x48/64x64 Windows icons."""
    if not HAS_PYWIN32 or not os.path.exists(path):
        return None
    try:
        user32 = ctypes.windll.user32
        hicons = (ctypes.c_void_p * 1)()
        icon_ids = (ctypes.c_uint * 1)()
        count = user32.PrivateExtractIconsW(
            str(path),
            0,
            size,
            size,
            hicons,
            icon_ids,
            1,
            0,
        )
        if count and hicons[0]:
            hicon = int(hicons[0])
            try:
                pm = _hicon_to_qpixmap(hicon, size)
                if pm and not pm.isNull():
                    return pm
            finally:
                win32gui.DestroyIcon(hicon)
    except Exception:
        pass
    return None


def get_app_icon(path: str, icon_path: str = "", size: int = 48) -> QIcon:
    """Return a crisp QIcon for an application or file."""
    candidates = [c for c in (icon_path, path) if c and os.path.exists(c)]
    for cand in candidates:
        ext = Path(cand).suffix.lower()
        if ext in (".png", ".ico", ".svg", ".jpg", ".jpeg", ".bmp"):
            icon = QIcon(cand)
            if not icon.isNull():
                return icon
        if ext in (".exe", ".dll"):
            pm = _extract_exe_icon_win32(cand, size=size)
            if pm and not pm.isNull():
                return QIcon(pm)

    provider = _get_icon_provider()
    for cand in candidates:
        icon = provider.icon(QFileInfo(cand))
        if not icon.isNull():
            return icon

    return make_fallback_app_icon(Path(path).stem if path else "A")


def make_fallback_app_icon(label: str, size: int = 48) -> QIcon:
    pm = QPixmap(size, size)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setBrush(QColor("#3B82F6"))
    p.setPen(Qt.PenStyle.NoPen)
    p.drawRoundedRect(QRectF(2, 2, size - 4, size - 4), 11, 11)
    p.setPen(QColor("#FFFFFF"))
    font = p.font()
    font.setBold(True)
    font.setPixelSize(int(size * 0.44))
    p.setFont(font)
    ch = (label.strip()[:1] or "?").upper()
    p.drawText(QRectF(0, 0, size, size), Qt.AlignmentFlag.AlignCenter, ch)
    p.end()
    return QIcon(pm)


def launch_app(path: str, args: str = "", working_dir: str = "") -> tuple[bool, str]:
    """Launch an application, shortcut, file, or folder cleanly on Windows."""
    if not path:
        return False, "路径为空"
    if not os.path.exists(path) and not path.startswith(("http://", "https://", "ms-")):
        return False, f"找不到目标文件:\n{path}"

    cwd = working_dir if (working_dir and os.path.isdir(working_dir)) else None
    if cwd is None and os.path.isfile(path):
        cwd = str(Path(path).parent)

    try:
        if args:
            # ShellExecuteW handles UAC elevation, .lnk, .exe with args seamlessly
            res = ctypes.windll.shell32.ShellExecuteW(None, "open", path, args, cwd, 1)
            if res > 32:
                return True, ""
            subprocess.Popen(f'"{path}" {args}', cwd=cwd, shell=True)
            return True, ""
        os.startfile(path)  # type: ignore[attr-defined]
        return True, ""
    except Exception as exc:
        try:
            subprocess.Popen([path], cwd=cwd)
            return True, ""
        except Exception as exc2:
            return False, f"无法启动程序: {exc2 or exc}"


def open_file_location(path: str) -> None:
    if os.path.exists(path):
        subprocess.Popen(["explorer", "/select,", os.path.normpath(path)])


def discover_installed_shortcuts() -> list[tuple[str, str]]:
    """Scan Start Menu and Desktop for .lnk shortcuts so users can add installed apps in 1 click."""
    roots = [
        Path(os.environ.get("ProgramData", r"C:\ProgramData"))
        / "Microsoft"
        / "Windows"
        / "Start Menu"
        / "Programs",
        Path(os.environ.get("APPDATA", ""))
        / "Microsoft"
        / "Windows"
        / "Start Menu"
        / "Programs",
        Path.home() / "Desktop",
        Path(os.environ.get("PUBLIC", r"C:\Users\Public")) / "Desktop",
    ]

    skip_keywords = ("uninstall", "卸载", "readme", "help", "帮助", "manual", "license", "documentation")
    seen: dict[str, str] = {}
    for root in roots:
        if not root.exists():
            continue
        try:
            for lnk in root.rglob("*.lnk"):
                stem = lnk.stem.strip()
                lower = stem.lower()
                if not stem or any(k in lower for k in skip_keywords):
                    continue
                if lower not in seen:
                    seen[lower] = str(lnk)
        except Exception:
            continue

    items = [(Path(p).stem, p) for p in seen.values()]
    items.sort(key=lambda x: x[0].lower())
    return items


# ---------------------------------------------------------------------------
# Built-in crisp vector icons (zero external asset dependencies)
# ---------------------------------------------------------------------------

def make_screenshot_icon(size: int = 32, color: str = "#38BDF8") -> QIcon:
    pm = QPixmap(size, size)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)

    pen = QPen(QColor(color), 2.3, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
    p.setPen(pen)
    m = size * 0.18
    L = size * 0.22
    r = size - m

    # 4 viewfinder corners
    # Top-left
    p.drawLine(QPointF(m, m + L), QPointF(m, m))
    p.drawLine(QPointF(m, m), QPointF(m + L, m))
    # Top-right
    p.drawLine(QPointF(r - L, m), QPointF(r, m))
    p.drawLine(QPointF(r, m), QPointF(r, m + L))
    # Bottom-left
    p.drawLine(QPointF(m, r - L), QPointF(m, r))
    p.drawLine(QPointF(m, r), QPointF(m + L, r))
    # Bottom-right
    p.drawLine(QPointF(r - L, r), QPointF(r, r))
    p.drawLine(QPointF(r, r), QPointF(r, r - L))

    # Inner lens / capture dot
    p.setBrush(QColor(color))
    p.setPen(Qt.PenStyle.NoPen)
    c = size * 0.5
    rad = size * 0.14
    p.drawEllipse(QPointF(c, c), rad, rad)
    p.end()
    return QIcon(pm)


def make_record_icon(size: int = 32, recording: bool = False) -> QIcon:
    """Crisp concentric REC / stop-recording icon for screen recording."""
    pm = QPixmap(size, size)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)

    color = QColor("#EF4444" if recording else "#FB7185")
    c = size * 0.5

    # Outer ring
    pen = QPen(color, 2.2)
    p.setPen(pen)
    p.setBrush(QColor(239, 68, 68, 45) if recording else Qt.BrushStyle.NoBrush)
    p.drawEllipse(QPointF(c, c), size * 0.36, size * 0.36)

    # Inner REC dot (idle) or Stop square (recording)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(color)
    if recording:
        side = size * 0.30
        p.drawRoundedRect(QRectF(c - side / 2, c - side / 2, side, side), 3.0, 3.0)
    else:
        p.drawEllipse(QPointF(c, c), size * 0.18, size * 0.18)

    p.end()
    return QIcon(pm)


def make_clipboard_icon(size: int = 32, color: str = "#A78BFA") -> QIcon:
    pm = QPixmap(size, size)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)

    pen = QPen(QColor(color), 2.1, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
    p.setPen(pen)
    p.setBrush(Qt.BrushStyle.NoBrush)

    # Board body
    body = QRectF(size * 0.22, size * 0.22, size * 0.56, size * 0.64)
    p.drawRoundedRect(body, 4.5, 4.5)

    # Clip top
    clip = QRectF(size * 0.36, size * 0.13, size * 0.28, size * 0.15)
    p.setBrush(QColor("#181A22"))
    p.drawRoundedRect(clip, 3, 3)

    # Lines inside
    p.drawLine(QPointF(size * 0.34, size * 0.46), QPointF(size * 0.66, size * 0.46))
    p.drawLine(QPointF(size * 0.34, size * 0.59), QPointF(size * 0.66, size * 0.59))
    p.drawLine(QPointF(size * 0.34, size * 0.72), QPointF(size * 0.54, size * 0.72))
    p.end()
    return QIcon(pm)


def make_screenshot_folder_icon(size: int = 32, color: str = "#FBBF24") -> QIcon:
    pm = QPixmap(size, size)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)

    pen = QPen(QColor(color), 2.1, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
    p.setPen(pen)
    p.setBrush(Qt.BrushStyle.NoBrush)

    # Folder silhouette with tab on top-left
    folder = QPainterPath()
    folder.moveTo(size * 0.14, size * 0.30)
    folder.lineTo(size * 0.14, size * 0.24)
    folder.quadTo(size * 0.14, size * 0.20, size * 0.19, size * 0.20)
    folder.lineTo(size * 0.40, size * 0.20)
    folder.lineTo(size * 0.48, size * 0.28)
    folder.lineTo(size * 0.81, size * 0.28)
    folder.quadTo(size * 0.86, size * 0.28, size * 0.86, size * 0.33)
    folder.lineTo(size * 0.86, size * 0.76)
    folder.quadTo(size * 0.86, size * 0.81, size * 0.81, size * 0.81)
    folder.lineTo(size * 0.19, size * 0.81)
    folder.quadTo(size * 0.14, size * 0.81, size * 0.14, size * 0.76)
    folder.closeSubpath()
    p.drawPath(folder)

    # Subtle mountain + sun glyph inside folder to denote screenshot/image folder
    inner_pen = QPen(QColor(color), 1.7, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
    p.setPen(inner_pen)
    mt = QPainterPath()
    mt.moveTo(size * 0.24, size * 0.70)
    mt.lineTo(size * 0.42, size * 0.51)
    mt.lineTo(size * 0.55, size * 0.64)
    mt.lineTo(size * 0.65, size * 0.54)
    mt.lineTo(size * 0.76, size * 0.70)
    p.drawPath(mt)

    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(color))
    p.drawEllipse(QPointF(size * 0.64, size * 0.43), size * 0.055, size * 0.055)
    p.end()
    return QIcon(pm)


def make_keep_awake_icon(size: int = 32, active: bool = False) -> QIcon:
    """Monitor with glowing sun icon for Screen Keep-Awake (防休眠/防熄屏)."""
    import math

    pm = QPixmap(size, size)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)

    color = QColor("#F59E0B" if active else "#94A3B8")
    pen = QPen(color, 2.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
    p.setPen(pen)
    p.setBrush(QColor(245, 158, 11, 34) if active else Qt.BrushStyle.NoBrush)

    # Monitor bezel
    bezel = QRectF(size * 0.13, size * 0.16, size * 0.74, size * 0.52)
    p.drawRoundedRect(bezel, 4.5, 4.5)

    # Monitor stand
    p.drawLine(QPointF(size * 0.50, size * 0.68), QPointF(size * 0.50, size * 0.82))
    p.drawLine(QPointF(size * 0.34, size * 0.82), QPointF(size * 0.66, size * 0.82))

    # Sun glyph inside monitor
    cx, cy = size * 0.50, size * 0.42
    r_core = size * 0.095
    if active:
        p.setBrush(color)
        p.setPen(Qt.PenStyle.NoPen)
        p.drawEllipse(QPointF(cx, cy), r_core, r_core)
        ray_pen = QPen(color, 1.8, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
        p.setPen(ray_pen)
        for i in range(8):
            ang = i * (math.pi / 4.0)
            p.drawLine(
                QPointF(cx + math.cos(ang) * (r_core + size * 0.045), cy + math.sin(ang) * (r_core + size * 0.045)),
                QPointF(cx + math.cos(ang) * (r_core + size * 0.095), cy + math.sin(ang) * (r_core + size * 0.095)),
            )
    else:
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(color, 1.8, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.drawEllipse(QPointF(cx, cy), r_core, r_core)
        for i in range(4):
            ang = i * (math.pi / 2.0)
            p.drawLine(
                QPointF(cx + math.cos(ang) * (r_core + size * 0.045), cy + math.sin(ang) * (r_core + size * 0.045)),
                QPointF(cx + math.cos(ang) * (r_core + size * 0.085), cy + math.sin(ang) * (r_core + size * 0.085)),
            )
    p.end()
    return QIcon(pm)


def make_plus_icon(size: int = 28, color: str = "#34D399") -> QIcon:
    pm = QPixmap(size, size)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    pen = QPen(QColor(color), 2.4, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
    p.setPen(pen)
    c = size * 0.5
    d = size * 0.26
    p.drawLine(QPointF(c - d, c), QPointF(c + d, c))
    p.drawLine(QPointF(c, c - d), QPointF(c, c + d))
    p.end()
    return QIcon(pm)


def make_settings_icon(size: int = 26, color: str = "#94A3B8") -> QIcon:
    pm = QPixmap(size, size)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    pen = QPen(QColor(color), 2.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
    p.setPen(pen)
    p.setBrush(Qt.BrushStyle.NoBrush)

    c = size * 0.5
    p.drawEllipse(QPointF(c, c), size * 0.16, size * 0.16)
    import math

    for i in range(8):
        ang = i * (math.pi / 4.0)
        x1 = c + math.cos(ang) * size * 0.26
        y1 = c + math.sin(ang) * size * 0.26
        x2 = c + math.cos(ang) * size * 0.37
        y2 = c + math.sin(ang) * size * 0.37
        p.drawLine(QPointF(x1, y1), QPointF(x2, y2))
    p.end()
    return QIcon(pm)


def make_collapse_icon(size: int = 24, color: str = "#94A3B8") -> QIcon:
    pm = QPixmap(size, size)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    pen = QPen(QColor(color), 2.2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
    p.setPen(pen)
    path = QPainterPath()
    path.moveTo(size * 0.38, size * 0.26)
    path.lineTo(size * 0.64, size * 0.50)
    path.lineTo(size * 0.38, size * 0.74)
    p.drawPath(path)
    p.end()
    return QIcon(pm)


def make_tray_icon(size: int = 64) -> QIcon:
    pm = QPixmap(size, size)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    s = size / 64.0
    # Rounded dark pill background
    p.setBrush(QColor("#1E293B"))
    p.setPen(QPen(QColor("#38BDF8"), 3.0 * s))
    p.drawRoundedRect(QRectF(4 * s, 4 * s, size - 8 * s, size - 8 * s), 16 * s, 16 * s)
    # Right-side dock bar inside
    p.setBrush(QColor("#38BDF8"))
    p.setPen(Qt.PenStyle.NoPen)
    p.drawRoundedRect(QRectF(size * 0.62, size * 0.20, size * 0.18, size * 0.60), 5 * s, 5 * s)
    # Subtle dots on left
    p.setBrush(QColor("#A78BFA"))
    p.drawEllipse(QPointF(size * 0.34, size * 0.36), 5.5 * s, 5.5 * s)
    p.setBrush(QColor("#34D399"))
    p.drawEllipse(QPointF(size * 0.34, size * 0.64), 5.5 * s, 5.5 * s)
    p.end()
    return QIcon(pm)
