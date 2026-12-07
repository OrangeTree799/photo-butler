"""配置读写（图库路径、自定义四层目录名、偏好选项）。"""

from __future__ import annotations

import json
import os
from pathlib import Path

from .fsutils import atomic_write_json

DIR_KEY_DEFAULTS = {
    "dir_originals": "原片",
    "dir_picked": "精选",
    "dir_exports": "成片",
    "dir_memories": "回忆",
}

DEFAULTS = {
    "last_sources": [],
    "last_dst": "",
    "last_lib": "",
    "library_root": "",
    "copy_only": True,
    "verify": True,
    "rename_files": False,
    "gap_hours": 4.0,
    "tz_shift": 0.0,
    "backup_root": "",
    "allow_untracked": False,
    "search_global": True,
    "write_xmp": False,
    "burst_gap_sec": 2.5,
    "scene_gap_min": 30,
    "external_viewer": "",
    "pack_max_dim": 2560,
    "pack_quality": 82,
    "pack_shrink_edited": False,
    **DIR_KEY_DEFAULTS,
}

# 公开版本不预设私人本机路径；首次使用由引导弹窗让用户选择图库目录
DEFAULT_LIBRARY = ""

_INVALID_DIR_CHARS = set('\\/:*?"<>|\r\n\t')


def sanitize_dirname(name: str | None, fallback: str) -> str:
    """校验并规范化单级子目录名，拒绝路径分隔符、'.'/'..' 与非法字符。"""
    raw = str(name or "").strip()
    if not raw or raw in (".", ".."):
        return fallback
    if any(ch in _INVALID_DIR_CHARS for ch in raw):
        return fallback
    cleaned = raw.strip(" .")
    if not cleaned or cleaned in (".", ".."):
        return fallback
    return cleaned


def initial_library() -> str:
    if not DEFAULT_LIBRARY:
        return ""
    path = Path(DEFAULT_LIBRARY)
    return str(path) if path.is_dir() else ""


def resolve_library_root(cfg: dict) -> Path | None:
    """统一解析图库根目录：优先 library_root，其次 last_lib；均为空返回 None。"""
    for key in ("library_root", "last_lib"):
        val = str(cfg.get(key) or "").strip()
        if val:
            return Path(val)
    if DEFAULT_LIBRARY:
        return Path(DEFAULT_LIBRARY)
    return None


def has_valid_library(cfg: dict) -> bool:
    root = resolve_library_root(cfg)
    return bool(root is not None and root.is_dir())


def _read_library_dir_overrides(root: Path) -> dict[str, str]:
    dirs_file = root / ".photo-butler" / "dirs.json"
    if not dirs_file.is_file():
        return {}
    try:
        raw = json.loads(dirs_file.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return {}
        return {
            k: sanitize_dirname(raw.get(k), default)
            for k, default in DIR_KEY_DEFAULTS.items()
            if k in raw
        }
    except (OSError, ValueError):
        return {}


def save_library_dir_names(root: str | Path, cfg: dict) -> dict[str, str]:
    """把自定义四层子目录名持久化到图库 .photo-butler/dirs.json，返回规范化结果。"""
    r = Path(root)
    names = {
        k: sanitize_dirname(cfg.get(k), default)
        for k, default in DIR_KEY_DEFAULTS.items()
    }
    atomic_write_json(r / ".photo-butler" / "dirs.json", names)
    return names


def library_dirs(root: str | Path, cfg: dict | None = None) -> dict[str, Path]:
    """返回图库约定的标准子目录路径字典（支持 .photo-butler/dirs.json 与 cfg 自定义名称）。"""
    r = Path(root)
    names = dict(DIR_KEY_DEFAULTS)
    names.update(_read_library_dir_overrides(r))
    if cfg:
        for k, default in DIR_KEY_DEFAULTS.items():
            if k in cfg and str(cfg.get(k) or "").strip():
                names[k] = sanitize_dirname(cfg.get(k), default)
    # 防止四个目录互相同名导致数据混串
    used: set[str] = set()
    for k, default in DIR_KEY_DEFAULTS.items():
        val = names[k]
        if val.lower() in used:
            val = default
            names[k] = val
        used.add(val.lower())
    return {
        "root": r,
        "originals": r / names["dir_originals"],
        "picked": r / names["dir_picked"],
        "exports": r / names["dir_exports"],
        "memories": r / names["dir_memories"],
        "meta": r / ".photo-butler",
    }


def config_path() -> Path:
    base = os.environ.get("APPDATA") or os.environ.get("LOCALAPPDATA") or str(Path.home())
    return Path(base) / "PhotoButler" / "config.json"


def load_config() -> dict:
    cfg = dict(DEFAULTS)
    path = config_path()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            cfg.update({k: v for k, v in data.items() if k in DEFAULTS})
    except (OSError, ValueError):
        pass
    for k, default in DIR_KEY_DEFAULTS.items():
        cfg[k] = sanitize_dirname(cfg.get(k), default)
    return cfg


def save_config(cfg: dict) -> None:
    path = config_path()
    try:
        data = {k: cfg.get(k, DEFAULTS[k]) for k in DEFAULTS}
        for k, default in DIR_KEY_DEFAULTS.items():
            data[k] = sanitize_dirname(data.get(k), default)
        atomic_write_json(path, data)
    except OSError:
        pass
