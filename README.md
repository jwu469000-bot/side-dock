# SideDock — Windows 桌面右侧隐藏式 Dock 栏

一款轻量、高颜值的 Windows 桌面右侧悬浮 Dock 工具栏（基于 PySide6 原生开发）。

## 核心功能

1. **平时完全隐藏，右侧点击呼出**
   - 平时在桌面上完全不可见，零遮挡。
   - 将鼠标滑动到屏幕最右侧边缘并 **左键点击**，侧边 Dock 立即平滑滑出。
   - 点击外部区域、按下 `Esc`、点击收起按钮或启动软件后自动收起。
2. **快速截图**
   - 点击 Dock 顶部的截图图标，自动隐藏 Dock 并进入框选截图模式。
   - 支持自由拖动框选、移动选区、双击/回车复制、保存 PNG 或一键全屏截图。
   - 截图复制到剪贴板后会自动收录进剪贴板历史。
   - 点击 Dock 上的文件夹图标，或在系统托盘菜单中选择「打开截图与录屏文件夹」，即可打开当前设置的保存目录。
3. **剪贴板管理**
   - 自动记录系统复制的**文本**和**图片**历史（持久化保存，重启不丢失）。
   - 新安装默认保留 100 条未置顶记录，可在设置中调整为 10–500 条。降低上限时会立即清理较旧的未置顶记录，置顶记录单独保留。
   - 支持关键词搜索、按类型筛选（全部 / 文本 / 图片 / 置顶）、星标置顶、单条删除和一键清空未置顶项。
   - 点击任意历史条目即可重新复制到剪贴板并自动收起 Dock，方便直接 `Ctrl+V` 粘贴。
4. **手动添加任意软件快捷方式**
   - 点击 `+` 按钮，可通过「浏览本地文件」添加任意 `.exe` / `.lnk` / `.bat` / `.url` 程序，也可从自动扫描的开始菜单/桌面软件列表中搜索一键添加。
   - 支持**直接将桌面快捷方式或程序文件拖放**到 Dock 上添加。
   - 自动提取高清原生 Windows 应用图标；左键直接启动，右键可打开所在目录、上下排序、重命名或移除。
5. **系统托盘与开机自启**
   - 常驻右下角系统托盘，支持在「设置」中自定义触发边缘宽度、自动隐藏行为、默认截图目录及 Windows 开机自启。
6. **屏幕常亮与防休眠**
   - 从 Dock 或系统托盘开启，阻止 Windows 因空闲自动熄屏或休眠。
   - 每次启动时默认关闭。关闭开关或退出 SideDock 后，恢复 Windows 的正常电源行为。
7. **屏幕录制**
   - 从 Dock 或系统托盘进入录屏，选择区域或当前屏幕，导出 MP4 或 GIF。
   - 录制时可暂停、继续、保存或取消。MP4 帧率默认 20 FPS，可在设置中调整为 10–30 FPS。GIF 以 12 FPS 录制，单次约 50 秒。

## 安装与启动

在 Windows 上安装来自 python.org 的 Python 3.13 和 Git。 [下载 Python](https://www.python.org/downloads/) · [下载 Git](https://git-scm.com/download/win)

在 PowerShell 中运行以下命令。

```powershell
git clone https://github.com/jwu469000-bot/side-dock.git
cd side-dock
py -3.13 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe main.py
```

安装依赖后，可双击 `start_dock.vbs` 在后台启动，也可运行 `start_dock.bat`。如需创建桌面快捷方式，运行 `.\.venv\Scripts\python.exe create_desktop_shortcut.py`。

## 本地数据

设置、应用快捷方式和剪贴板历史保存在项目的 `data/` 目录。剪贴板文本历史以 JSON 存储，历史图片单独保存在 `data/clipboard_images/`。截图和录屏默认保存在 `%USERPROFILE%\Pictures\SideDockScreenshots`，可在设置中更改。

## 许可证

SideDock 源码采用 MIT 许可证，第三方依赖适用各自的许可证。 [许可证全文](LICENSE)
