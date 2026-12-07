"""运行路径与打包环境兼容助手（源码态 vs PyInstaller frozen 态）。"""

from __future__ import annotations

import os
import sys
import uuid
from pathlib import Path


def is_frozen() -> bool:
    """是否为 PyInstaller 等冻结打包后的可执行运行态。"""
    return bool(getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"))


def resource_dir() -> Path:
    """只读静态资源根目录（web/、assets/）：打包态指向 _MEIPASS，源码态指向项目根目录。"""
    if is_frozen():
        return Path(sys._MEIPASS)  # type: ignore[attr-defined]
    return Path(__file__).resolve().parent.parent


def app_data_dir() -> Path:
    """用户可写应用数据目录（配置、日志、服务状态）。"""
    candidates: list[Path] = []
    local = os.environ.get("LOCALAPPDATA")
    roaming = os.environ.get("APPDATA")
    if local:
        candidates.append(Path(local) / "PhotoButler")
    if roaming:
        candidates.append(Path(roaming) / "PhotoButler")
    candidates.append(Path.home() / ".photo-butler")
    for cand in candidates:
        try:
            cand.mkdir(parents=True, exist_ok=True)
            return cand
        except OSError:
            continue
    return Path.home()


def _dir_writable(d: Path) -> bool:
    probe: Path | None = None
    try:
        d.mkdir(parents=True, exist_ok=True)
        probe = d / f".probe_{os.getpid()}_{uuid.uuid4().hex[:6]}"
        probe.write_text("", encoding="utf-8")
        return True
    except OSError:
        return False
    finally:
        if probe is not None:
            try:
                probe.unlink(missing_ok=True)
            except OSError:
                pass


def log_file_path() -> Path:
    """运行日志路径：打包态写入 AppData，源码态优先写入项目目录（不可写时回退）。"""
    if not is_frozen():
        src_root = resource_dir()
        if _dir_writable(src_root):
            return src_root / "launch.log"
    return app_data_dir() / "launch.log"


def crash_file_path() -> Path:
    """崩溃堆栈输出路径。"""
    if not is_frozen():
        src_root = resource_dir()
        if _dir_writable(src_root):
            return src_root / "启动错误.txt"
    return app_data_dir() / "crash.log"
