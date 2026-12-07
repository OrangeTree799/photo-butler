"""公共文件系统工具：线程安全原子写、内容指纹、硬链接或复制、批次/后缀规范化。"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import threading
import time
import uuid
from pathlib import Path

HEAD_TAIL = 256 * 1024
_WRITE_LOCKS_GUARD = threading.Lock()
_WRITE_LOCKS: dict[str, threading.Lock] = {}


def _target_lock(target: Path) -> threading.Lock:
    key = os.path.normcase(os.path.abspath(str(target)))
    with _WRITE_LOCKS_GUARD:
        lk = _WRITE_LOCKS.get(key)
        if lk is None:
            lk = threading.Lock()
            _WRITE_LOCKS[key] = lk
            if len(_WRITE_LOCKS) > 2048:
                # 仅清理未被占用的旧锁
                idle = [k for k, v in _WRITE_LOCKS.items() if k != key and not v.locked()]
                for k in idle[:1024]:
                    _WRITE_LOCKS.pop(k, None)
        return lk


def quick_hash(path: str | Path, size: int | None = None) -> str:
    """尺寸 + 首尾 256KB 的指纹，足够区分照片，且比全量哈希快得多。"""
    p = Path(path)
    if size is None:
        size = p.stat().st_size
    digest = hashlib.sha1()
    digest.update(str(size).encode())
    with open(p, "rb") as fh:
        digest.update(fh.read(HEAD_TAIL))
        if size > HEAD_TAIL * 2:
            fh.seek(-HEAD_TAIL, os.SEEK_END)
            digest.update(fh.read(HEAD_TAIL))
    return digest.hexdigest()


def atomic_write_bytes(target: str | Path, data: bytes) -> None:
    """多线程安全的原子写字节：同路径互斥 + 临时文件带 pid+tid+随机后缀 + Windows replace 短重试。"""
    t = Path(target)
    t.parent.mkdir(parents=True, exist_ok=True)
    lk = _target_lock(t)
    tmp = t.with_name(f".{t.name}.{os.getpid()}.{threading.get_ident()}.{uuid.uuid4().hex[:6]}.tmp")
    with lk:
        try:
            tmp.write_bytes(data)
            for attempt in range(5):
                try:
                    os.replace(tmp, t)
                    return
                except PermissionError:
                    if attempt == 4:
                        raise
                    time.sleep(0.01 * (attempt + 1))
        except Exception:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
            raise


def atomic_write_json(target: str | Path, data: dict | list, indent: int = 2) -> None:
    """多线程安全的原子写 UTF-8 JSON。"""
    payload = json.dumps(data, ensure_ascii=False, indent=indent).encode("utf-8")
    atomic_write_bytes(target, payload)


def link_or_copy(src: Path, dst: Path) -> str:
    """优先建立同盘硬链接（0 额外占用），已存在则比对 quick_hash，跨盘退回复制。"""
    if dst.exists():
        try:
            if os.path.samefile(src, dst):
                return "exists"
        except OSError:
            pass
        try:
            src_size = src.stat().st_size
            if dst.stat().st_size == src_size and quick_hash(src, src_size) == quick_hash(dst, src_size):
                return "exists"
            dst.unlink()
        except OSError:
            pass
    dst.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.link(src, dst)
        return "linked"
    except OSError:
        shutil.copy2(src, dst)
        return "copied"


def is_year_dir(name: str) -> bool:
    return len(name) == 4 and name.isdigit() and 1990 <= int(name) <= 2100


_EXPORT_RENAME_SUFFIXES = (
    "-1", "_1", "-2", "_2", "-01", "_01",
    "-edit", "_edit", "-编辑", "_编辑", "-修", "_修",
    " (1)", "(1)", "_enhanced", "-enhanced", "-Enhanced",
    "_hdr", "-hdr", "-HDR", "_p", "-p",
    "-成品", "_成品", "-成片", "_成片",
)


def strip_export_suffix(stem_lower: str) -> str:
    """剥离成片/另存常见的后缀（如 -1、_edit、_成品 等），用于匹配原图基名。"""
    s = (stem_lower or "").lower()
    for suffix in _EXPORT_RENAME_SUFFIXES:
        low = suffix.lower()
        if s.endswith(low) and len(s) > len(low):
            return s[: -len(low)]
    return s
