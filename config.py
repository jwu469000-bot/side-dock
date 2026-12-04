"""Configuration and persistent storage for SideDock."""

from __future__ import annotations

import json
import os
import sys
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

APP_NAME = "SideDock"

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
CLIPBOARD_IMG_DIR = DATA_DIR / "clipboard_images"
CONFIG_FILE = DATA_DIR / "config.json"
CLIPBOARD_FILE = DATA_DIR / "clipboard_history.json"


def ensure_dirs() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    CLIPBOARD_IMG_DIR.mkdir(parents=True, exist_ok=True)


def default_screenshot_dir() -> str:
    pictures = Path.home() / "Pictures" / "SideDockScreenshots"
    return str(pictures)


@dataclass
class AppShortcut:
    id: str
    name: str
    path: str
    args: str = ""
    working_dir: str = ""
    icon_path: str = ""

    @staticmethod
    def create(name: str, path: str, args: str = "", working_dir: str = "", icon_path: str = "") -> "AppShortcut":
        return AppShortcut(
            id=uuid.uuid4().hex[:10],
            name=name,
            path=path,
            args=args,
            working_dir=working_dir,
            icon_path=icon_path,
        )


@dataclass
class DockSettings:
    trigger_width: int = 8
    auto_hide_on_blur: bool = True
    auto_hide_on_launch: bool = True
    max_clipboard_items: int = 100
    screenshot_save_dir: str = field(default_factory=default_screenshot_dir)
    recording_fps: int = 20


class ConfigStore:
    """Loads and persists shortcuts and settings."""

    def __init__(self) -> None:
        ensure_dirs()
        self.settings = DockSettings()
        self.shortcuts: list[AppShortcut] = []
        self.load()

    def load(self) -> None:
        if not CONFIG_FILE.exists():
            self.save()
            return
        try:
            raw = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
        except Exception:
            return

        s_raw: dict[str, Any] = raw.get("settings", {})
        self.settings = DockSettings(
            trigger_width=max(4, min(24, int(s_raw.get("trigger_width", 8)))),
            auto_hide_on_blur=bool(s_raw.get("auto_hide_on_blur", True)),
            auto_hide_on_launch=bool(s_raw.get("auto_hide_on_launch", True)),
            max_clipboard_items=max(10, min(500, int(s_raw.get("max_clipboard_items", 100)))),
            screenshot_save_dir=str(s_raw.get("screenshot_save_dir") or default_screenshot_dir()),
            recording_fps=max(10, min(30, int(s_raw.get("recording_fps", 20)))),
        )

        loaded_shortcuts: list[AppShortcut] = []
        for item in raw.get("shortcuts", []):
            if not isinstance(item, dict) or not item.get("path"):
                continue
            loaded_shortcuts.append(
                AppShortcut(
                    id=str(item.get("id") or uuid.uuid4().hex[:10]),
                    name=str(item.get("name") or Path(item["path"]).stem),
                    path=str(item["path"]),
                    args=str(item.get("args", "")),
                    working_dir=str(item.get("working_dir", "")),
                    icon_path=str(item.get("icon_path", "")),
                )
            )
        self.shortcuts = loaded_shortcuts

    def save(self) -> None:
        ensure_dirs()
        payload = {
            "settings": asdict(self.settings),
            "shortcuts": [asdict(sc) for sc in self.shortcuts],
        }
        tmp = CONFIG_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(CONFIG_FILE)

    def add_shortcut(self, shortcut: AppShortcut) -> None:
        self.shortcuts.append(shortcut)
        self.save()

    def remove_shortcut(self, shortcut_id: str) -> None:
        self.shortcuts = [s for s in self.shortcuts if s.id != shortcut_id]
        self.save()

    def rename_shortcut(self, shortcut_id: str, new_name: str) -> None:
        for s in self.shortcuts:
            if s.id == shortcut_id:
                s.name = new_name.strip() or s.name
                break
        self.save()

    def move_shortcut(self, shortcut_id: str, delta: int) -> bool:
        idx = next((i for i, s in enumerate(self.shortcuts) if s.id == shortcut_id), -1)
        if idx == -1:
            return False
        new_idx = idx + delta
        if not (0 <= new_idx < len(self.shortcuts)):
            return False
        self.shortcuts[idx], self.shortcuts[new_idx] = self.shortcuts[new_idx], self.shortcuts[idx]
        self.save()
        return True


def get_startup_shortcut_path() -> Path:
    appdata = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
    return (
        Path(appdata)
        / "Microsoft"
        / "Windows"
        / "Start Menu"
        / "Programs"
        / "Startup"
        / f"{APP_NAME}.lnk"
    )


def is_startup_enabled() -> bool:
    return get_startup_shortcut_path().exists()


def set_startup_enabled(enabled: bool) -> bool:
    lnk_path = get_startup_shortcut_path()
    try:
        if enabled:
            import win32com.client

            lnk_path.parent.mkdir(parents=True, exist_ok=True)
            python_dir = Path(sys.executable).parent
            pythonw = python_dir / "pythonw.exe"
            exe = str(pythonw if pythonw.exists() else Path(sys.executable))
            main_py = str(BASE_DIR / "main.py")
            ico_path = BASE_DIR / "side_dock.ico"

            shell = win32com.client.Dispatch("WScript.Shell")
            sc = shell.CreateShortcut(str(lnk_path))
            sc.TargetPath = exe
            sc.Arguments = f'"{main_py}" --silent'
            sc.WorkingDirectory = str(BASE_DIR)
            if ico_path.exists():
                sc.IconLocation = f"{ico_path},0"
            sc.Description = "SideDock 开机自启动快捷方式"
            sc.Save()
            return lnk_path.exists()
        else:
            if lnk_path.exists():
                lnk_path.unlink()
            return True
    except Exception:
        return False
