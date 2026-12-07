"""Windows 回收站删除（系统 API，无第三方依赖）。"""

from __future__ import annotations

import ctypes
import os
import subprocess
from ctypes import wintypes

FO_DELETE = 3
FOF_SILENT = 0x0004
FOF_NOCONFIRMATION = 0x0010
FOF_ALLOWUNDO = 0x0040
FOF_NOERRORUI = 0x0400
FOF_WANTNUKEWARNING = 0x4000


class _SHFILEOPSTRUCTW(ctypes.Structure):
    _fields_ = [
        ("hwnd", wintypes.HWND),
        ("wFunc", wintypes.UINT),
        ("pFrom", wintypes.LPCWSTR),
        ("pTo", wintypes.LPCWSTR),
        ("fFlags", ctypes.c_uint16),
        ("fAnyOperationsAborted", wintypes.BOOL),
        ("hNameMappings", ctypes.c_void_p),
        ("lpszProgressTitle", wintypes.LPCWSTR),
    ]


def recycle_paths(paths: list[str | os.PathLike]) -> tuple[int, list[str]]:
    """把文件送进回收站。返回 (成功数, 错误信息)。"""
    items = [os.path.abspath(str(p)) for p in paths]
    if not items:
        return 0, []
    ok = 0
    errors: list[str] = []
    # 单个失败不影响其它，因此逐个调用；比一次传一大串更稳
    for path in items:
        if not os.path.exists(path):
            errors.append(f"文件已不存在：{path}")
            continue
        try:
            source = path + "\0\0"
            op = _SHFILEOPSTRUCTW()
            op.hwnd = None
            op.wFunc = FO_DELETE
            op.pFrom = source
            op.pTo = None
            op.fFlags = FOF_ALLOWUNDO | FOF_NOCONFIRMATION | FOF_SILENT | FOF_NOERRORUI | FOF_WANTNUKEWARNING
            op.fAnyOperationsAborted = False
            result = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op))
            if result != 0 or op.fAnyOperationsAborted:
                errors.append(f"回收站操作失败（代码 {result}）：{os.path.basename(path)}")
            else:
                ok += 1
        except Exception as exc:  # noqa: BLE001 - 系统调用兜底
            errors.append(f"回收站异常：{path} {exc}")
    return ok, errors


def open_recycle_bin() -> None:
    try:
        subprocess.Popen(["explorer.exe", "shell:RecycleBinFolder"])
    except OSError:
        pass
