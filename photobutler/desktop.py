"""桌面集成：独立浏览器窗口启动、单实例复用、零 tkinter 原生 Windows 文件/目录框。"""

from __future__ import annotations

import ctypes
import json
import os
import subprocess
import threading
import time
import urllib.parse
import urllib.request
import webbrowser
from ctypes import wintypes
from pathlib import Path

from .config import config_path


def find_app_browser() -> tuple[str, str] | None:
    """查找本机可用于 `--app` 独立窗口模式的 Edge 或 Chrome。"""
    if os.name != "nt":
        return None
    candidates = [
        ("edge", Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "Microsoft" / "Edge" / "Application" / "msedge.exe"),
        ("edge", Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Microsoft" / "Edge" / "Application" / "msedge.exe"),
        ("edge", Path(os.environ.get("LocalAppData", "")) / "Microsoft" / "Edge" / "Application" / "msedge.exe"),
        ("chrome", Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe"),
        ("chrome", Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "Google" / "Chrome" / "Application" / "chrome.exe"),
    ]
    for kind, p in candidates:
        if p and p.is_file():
            return kind, str(p)
    return None


def open_app_window(url: str) -> str:
    """用 Edge/Chrome 独立应用模式打开 URL，找不到则退回系统默认浏览器。"""
    found = find_app_browser()
    if found:
        kind, exe = found
        profile = config_path().parent / f"{kind}_app_profile"
        profile.mkdir(parents=True, exist_ok=True)
        args = [
            exe,
            f"--app={url}",
            "--window-size=1380,880",
            f"--user-data-dir={profile}",
            "--no-first-run",
            "--no-default-browser-check",
        ]
        try:
            creation = 0x00000008  # DETACHED_PROCESS
            subprocess.Popen(args, creationflags=creation, close_fds=True)
            return kind
        except OSError:
            pass
    webbrowser.open(url)
    return "browser"


def _server_state_path() -> Path:
    return config_path().parent / "server.json"


def _read_server_state() -> dict | None:
    p = _server_state_path()
    if not p.is_file():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def write_server_state(port: int, token: str) -> None:
    p = _server_state_path()
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(
            json.dumps({"pid": os.getpid(), "port": port, "token": token, "started": time.time()}),
            encoding="utf-8",
        )
    except OSError:
        pass


def clear_server_state(port: int) -> None:
    p = _server_state_path()
    try:
        data = _read_server_state()
        if data and data.get("port") == port and data.get("pid") == os.getpid():
            p.unlink(missing_ok=True)
    except OSError:
        pass


def try_existing_server() -> tuple[int, str] | None:
    state = _read_server_state()
    if not state:
        return None
    port = state.get("port")
    token = state.get("token")
    if not port or not token:
        return None
    url = f"http://127.0.0.1:{port}/api/ping?token={urllib.parse.quote(str(token))}"
    try:
        with urllib.request.urlopen(url, timeout=1.0) as resp:
            if resp.status == 200:
                data = json.loads(resp.read().decode("utf-8"))
                if data.get("ok"):
                    return int(port), str(token)
    except Exception:
        pass
    return None


# ---------- 原生 Win32 / COM 文件与文件夹对话框（零 tkinter，PyInstaller .exe 兼容） ----------


class _GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", wintypes.DWORD),
        ("Data2", wintypes.WORD),
        ("Data3", wintypes.WORD),
        ("Data4", ctypes.c_ubyte * 8),
    ]

    @classmethod
    def from_str(cls, text: str) -> "_GUID":
        import uuid

        u = uuid.UUID(text)
        b = u.bytes_le
        g = cls()
        ctypes.memmove(ctypes.byref(g), b, 16)
        return g


class _COMDLG_FILTERSPEC(ctypes.Structure):
    _fields_ = [("pszName", wintypes.LPCWSTR), ("pszSpec", wintypes.LPCWSTR)]


_CLSID_FileOpenDialog = _GUID.from_str("{DC1C5A9C-E88A-4dde-A5A1-60F82A20AEF7}")
_IID_IFileOpenDialog = _GUID.from_str("{D57C7288-D4AD-4768-BE02-9D969532D960}")
_IID_IShellItem = _GUID.from_str("{43826d1e-e718-42ee-bc55-a1e261c37bfe}")

_CLSCTX_INPROC_SERVER = 1
_COINIT_APARTMENTTHREADED = 0x2
_SIGDN_FILESYSPATH = 0x80058000
_FOS_PICKFOLDERS = 0x00000020
_FOS_FORCEFILESYSTEM = 0x00000040
_FOS_ALLOWMULTISELECT = 0x00000200
_FOS_PATHMUSTEXIST = 0x00000800
_FOS_FILEMUSTEXIST = 0x00001000
_ERROR_CANCELLED = 0x800704C7


def _com_vtable_fn(obj_ptr: ctypes.c_void_p, index: int, restype, *argtypes):
    vtbl = ctypes.cast(obj_ptr, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
    proto = ctypes.WINFUNCTYPE(restype, ctypes.c_void_p, *argtypes)
    return proto(vtbl[index])


def _com_release(obj_ptr: ctypes.c_void_p | None) -> None:
    if obj_ptr:
        try:
            _com_vtable_fn(obj_ptr, 2, wintypes.ULONG)(obj_ptr)
        except Exception:
            pass


def _shell_item_path(shell_item: ctypes.c_void_p, ole32) -> str:
    psz = wintypes.LPWSTR()
    fn_name = _com_vtable_fn(shell_item, 5, ctypes.HRESULT, wintypes.DWORD, ctypes.POINTER(wintypes.LPWSTR))
    hr = fn_name(shell_item, _SIGDN_FILESYSPATH, ctypes.byref(psz))
    if hr < 0 or not psz:
        return ""
    try:
        return str(psz.value or "")
    finally:
        ole32.CoTaskMemFree(psz)


def _run_file_open_dialog(
    *,
    pick_folders: bool,
    multi: bool,
    title: str,
    initial: str,
) -> list[str]:
    if os.name != "nt":
        return []
    ole32 = ctypes.windll.ole32
    shell32 = ctypes.windll.shell32

    ole32.CoInitializeEx.argtypes = [ctypes.c_void_p, wintypes.DWORD]
    ole32.CoInitializeEx.restype = ctypes.HRESULT
    ole32.CoUninitialize.argtypes = []
    ole32.CoUninitialize.restype = None
    ole32.CoTaskMemFree.argtypes = [ctypes.c_void_p]
    ole32.CoTaskMemFree.restype = None
    ole32.CoCreateInstance.argtypes = [
        ctypes.POINTER(_GUID),
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(_GUID),
        ctypes.POINTER(ctypes.c_void_p),
    ]
    ole32.CoCreateInstance.restype = ctypes.HRESULT

    shell32.SHCreateItemFromParsingName.argtypes = [
        wintypes.LPCWSTR,
        ctypes.c_void_p,
        ctypes.POINTER(_GUID),
        ctypes.POINTER(ctypes.c_void_p),
    ]
    shell32.SHCreateItemFromParsingName.restype = ctypes.HRESULT

    hr_init = ole32.CoInitializeEx(None, _COINIT_APARTMENTTHREADED)
    if hr_init < 0 and (hr_init & 0xFFFFFFFF) != 0x80010106:  # RPC_E_CHANGED_MODE
        raise OSError(f"CoInitializeEx failed: 0x{hr_init & 0xFFFFFFFF:08x}")
    need_uninit = hr_init >= 0

    dlg = ctypes.c_void_p()
    folder_item = ctypes.c_void_p()
    try:
        hr = ole32.CoCreateInstance(
            ctypes.byref(_CLSID_FileOpenDialog),
            None,
            _CLSCTX_INPROC_SERVER,
            ctypes.byref(_IID_IFileOpenDialog),
            ctypes.byref(dlg),
        )
        if hr < 0 or not dlg:
            raise OSError(f"CoCreateInstance failed: 0x{hr & 0xFFFFFFFF:08x}")

        get_opts = _com_vtable_fn(dlg, 10, ctypes.HRESULT, ctypes.POINTER(wintypes.DWORD))
        set_opts = _com_vtable_fn(dlg, 9, ctypes.HRESULT, wintypes.DWORD)
        opts = wintypes.DWORD()
        get_opts(dlg, ctypes.byref(opts))
        new_opts = opts.value | _FOS_FORCEFILESYSTEM | _FOS_PATHMUSTEXIST
        if pick_folders:
            new_opts |= _FOS_PICKFOLDERS
        else:
            new_opts |= _FOS_FILEMUSTEXIST
            if multi:
                new_opts |= _FOS_ALLOWMULTISELECT
        set_opts(dlg, new_opts)

        if title:
            set_title = _com_vtable_fn(dlg, 17, ctypes.HRESULT, wintypes.LPCWSTR)
            set_title(dlg, title)

        if not pick_folders:
            specs = (_COMDLG_FILTERSPEC * 2)(
                ("图片文件", "*.jpg;*.jpeg;*.png;*.tif;*.tiff;*.webp;*.bmp"),
                ("所有文件", "*.*"),
            )
            set_types = _com_vtable_fn(dlg, 4, ctypes.HRESULT, wintypes.UINT, ctypes.POINTER(_COMDLG_FILTERSPEC))
            set_types(dlg, 2, specs)

        if initial and os.path.isdir(initial):
            hr_item = shell32.SHCreateItemFromParsingName(
                os.path.abspath(initial),
                None,
                ctypes.byref(_IID_IShellItem),
                ctypes.byref(folder_item),
            )
            if hr_item >= 0 and folder_item:
                set_folder = _com_vtable_fn(dlg, 12, ctypes.HRESULT, ctypes.c_void_p)
                set_folder(dlg, folder_item)

        show_fn = _com_vtable_fn(dlg, 3, ctypes.HRESULT, wintypes.HWND)
        hr_show = show_fn(dlg, None)
        if (hr_show & 0xFFFFFFFF) == _ERROR_CANCELLED:
            return []
        if hr_show < 0:
            raise OSError(f"Dialog Show failed: 0x{hr_show & 0xFFFFFFFF:08x}")

        results: list[str] = []
        if multi and not pick_folders:
            arr = ctypes.c_void_p()
            get_results = _com_vtable_fn(dlg, 27, ctypes.HRESULT, ctypes.POINTER(ctypes.c_void_p))
            if get_results(dlg, ctypes.byref(arr)) >= 0 and arr:
                try:
                    get_count = _com_vtable_fn(arr, 7, ctypes.HRESULT, ctypes.POINTER(wintypes.DWORD))
                    get_at = _com_vtable_fn(arr, 8, ctypes.HRESULT, wintypes.DWORD, ctypes.POINTER(ctypes.c_void_p))
                    cnt = wintypes.DWORD()
                    if get_count(arr, ctypes.byref(cnt)) >= 0:
                        for i in range(cnt.value):
                            item = ctypes.c_void_p()
                            if get_at(arr, i, ctypes.byref(item)) >= 0 and item:
                                try:
                                    p = _shell_item_path(item, ole32)
                                    if p:
                                        results.append(p)
                                finally:
                                    _com_release(item)
                finally:
                    _com_release(arr)
        else:
            item = ctypes.c_void_p()
            get_result = _com_vtable_fn(dlg, 20, ctypes.HRESULT, ctypes.POINTER(ctypes.c_void_p))
            if get_result(dlg, ctypes.byref(item)) >= 0 and item:
                try:
                    p = _shell_item_path(item, ole32)
                    if p:
                        results.append(p)
                finally:
                    _com_release(item)
        return results
    finally:
        _com_release(folder_item)
        _com_release(dlg)
        if need_uninit:
            ole32.CoUninitialize()


def _run_in_sta(fn) -> list[str]:
    box: dict[str, object] = {"res": []}

    def worker() -> None:
        try:
            box["res"] = fn()
        except Exception:
            box["res"] = []

    t = threading.Thread(target=worker, daemon=True)
    t.start()
    t.join(timeout=180)
    res = box.get("res")
    return list(res) if isinstance(res, list) else []


def pick_folder_dialog(title: str = "选择文件夹", initial: str = "") -> str:
    """弹出 Windows 原生选择文件夹对话框（在独立 STA 线程中调用 COM）。"""
    picked = _run_in_sta(lambda: _run_file_open_dialog(pick_folders=True, multi=False, title=title, initial=initial))
    return picked[0] if picked else ""


def pick_files_dialog(title: str = "选择精修成品图片", initial: str = "") -> list[str]:
    """弹出 Windows 原生多选图片对话框（在独立 STA 线程中调用 COM）。"""
    return _run_in_sta(lambda: _run_file_open_dialog(pick_folders=False, multi=True, title=title, initial=initial))
