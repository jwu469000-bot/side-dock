"""Generate SideDock.ico and place a SideDock shortcut on the Windows Desktop."""

from __future__ import annotations

import sys
from pathlib import Path

from PIL import Image
from PySide6.QtWidgets import QApplication
import win32com.client

from icon_helper import make_tray_icon


def main() -> None:
    app = QApplication(sys.argv)
    proj_dir = Path(__file__).resolve().parent
    ico_path = proj_dir / "side_dock.ico"
    png_tmp = proj_dir / "_icon_tmp.png"

    pm = make_tray_icon(256).pixmap(256, 256)
    pm.save(str(png_tmp), "PNG")
    img = Image.open(png_tmp).convert("RGBA")
    img.save(
        str(ico_path),
        format="ICO",
        sizes=[(256, 256), (128, 128), (64, 64), (48, 48), (32, 32), (16, 16)],
    )
    png_tmp.unlink(missing_ok=True)

    python_dir = Path(sys.executable).parent
    pythonw = python_dir / "pythonw.exe"
    target = str(pythonw if pythonw.exists() else Path(sys.executable))

    shell = win32com.client.Dispatch("WScript.Shell")
    desktop = Path(shell.SpecialFolders("Desktop"))
    lnk_path = desktop / "SideDock.lnk"

    sc = shell.CreateShortcut(str(lnk_path))
    sc.TargetPath = target
    sc.Arguments = f'"{proj_dir / "main.py"}"'
    sc.WorkingDirectory = str(proj_dir)
    sc.IconLocation = f"{ico_path},0"
    sc.Description = "SideDock — 桌面右侧隐藏式 Dock 栏（快速截图 / 剪贴板 / 软件快捷方式）"
    sc.Save()

    print(f"ICON: {ico_path} ({ico_path.stat().st_size} bytes)")
    print(f"SHORTCUT: {lnk_path}")
    app.quit()


if __name__ == "__main__":
    main()
