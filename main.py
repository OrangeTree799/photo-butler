"""照片管家启动入口。"""

from __future__ import annotations

import faulthandler
import os
import sys
import traceback
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

from photobutler import paths  # noqa: E402


def log(message: str) -> None:
    try:
        log_path = paths.log_file_path()
        log_path.parent.mkdir(parents=True, exist_ok=True)
        with log_path.open("a", encoding="utf-8") as fh:
            fh.write(f"{datetime.now():%Y-%m-%d %H:%M:%S} {message}\n")
    except OSError:
        pass


def _ensure_utf8_stdio() -> None:
    """在非 UTF-8 控制台（如英文 Windows cp1252）下安全输出中文，避免 UnicodeEncodeError。"""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except (OSError, ValueError, AttributeError):
                pass


def run_check() -> int:
    """控制台自检：python main.py --check"""
    _ensure_utf8_stdio()
    print("照片管家 · 环境检查")
    print("Python :", sys.version.replace("\n", " "))
    print("解释器 :", sys.executable)
    print("工作目录:", os.getcwd())
    try:
        import sqlite3

        print("sqlite :", sqlite3.sqlite_version)
    except Exception as exc:  # noqa: BLE001
        print("sqlite : 失败 ->", exc)
        return 1
    try:
        import PIL  # noqa: F401
        import numpy  # noqa: F401

        print(f"图像引擎: OK (Pillow {PIL.__version__}, NumPy {numpy.__version__})")
    except Exception as exc:  # noqa: BLE001
        print("图像引擎: 失败 ->", exc)
        return 1
    try:
        from photobutler import desktop, exifread_lite, webapp  # noqa: F401
        from photobutler.config import load_config, resolve_library_root

        print("EXIF   : OK")
        res_dir = paths.resource_dir()
        web_index = res_dir / "photobutler" / "web" / "index.html"
        req_file = res_dir / "requirements.txt"
        print("前端页面:", "OK" if web_index.is_file() else f"缺失 ({web_index})")
        if not web_index.is_file():
            return 1
        if not paths.is_frozen():
            print("依赖清单:", "OK" if req_file.is_file() else f"缺失 ({req_file})")
        browser = desktop.find_app_browser()
        print("独立窗口:", f"OK ({browser[0]})" if browser else "未找到 Edge/Chrome，将使用默认浏览器")
        lib = resolve_library_root(load_config())
        if lib is None:
            print("默认图库: 未配置（首次启动将引导选择图库目录）")
        else:
            print("默认图库:", lib, "(存在)" if lib.is_dir() else "(未找到)")
    except Exception as exc:  # noqa: BLE001
        print("自检失败 ->", exc)
        return 1
    print("检查完成，环境正常。")
    return 0


def _diagnose() -> None:
    """把运行身份与图库可写性记入日志，方便排查权限问题。"""
    import getpass

    log(f"user={getpass.getuser()} cwd={os.getcwd()} frozen={paths.is_frozen()}")
    if os.name == "nt":
        try:
            import subprocess

            result = subprocess.run(
                ["whoami", "/groups"],
                capture_output=True,
                text=True,
                timeout=5,
                creationflags=0x08000000,
            )
            for line in result.stdout.splitlines():
                text = line.strip()
                if "Mandatory" in text:
                    log("token: " + text)
        except Exception as exc:
            log(f"whoami failed: {exc}")
    try:
        from photobutler.config import load_config, resolve_library_root

        lib = resolve_library_root(load_config())
        if lib is None:
            log("library writable: not configured")
            return
        if not lib.is_dir():
            log(f"library writable: missing ({lib})")
            return
        probe = lib / ".write_probe"
        probe.write_text("x", encoding="utf-8")
        probe.unlink()
        log("library writable: yes")
    except OSError as exc:
        log(f"library writable: no ({exc})")


def _show_fatal_dialog(detail: str, log_path: Path) -> None:
    msg = detail[-1500:] + f"\n\n日志文件：{log_path}"
    if os.name == "nt":
        try:
            import ctypes

            ctypes.windll.user32.MessageBoxW(0, msg, "照片管家启动失败", 0x10)
            return
        except Exception:
            pass
    print(msg, file=sys.stderr)


def main() -> None:
    _ensure_utf8_stdio()
    log(f"start python={sys.version.split()[0]} cwd={os.getcwd()} argv={sys.argv}")
    if "--check" in sys.argv:
        raise SystemExit(run_check())
    if "--merge-ledger" in sys.argv:
        from photobutler.config import load_config, resolve_library_root
        from photobutler.ledger import merge_split_ledger

        lib = resolve_library_root(load_config())
        if lib is None:
            print("尚未配置图库目录，无需合并台账。")
            raise SystemExit(1)
        res = merge_split_ledger(lib)
        print("台账合并结果:", res)
        raise SystemExit(0)

    crash_file = None
    log_path = paths.log_file_path()
    try:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        crash_file = log_path.open("a", encoding="utf-8")
        faulthandler.enable(crash_file)
    except OSError:
        crash_file = None

    try:
        _diagnose()
        from photobutler import webapp

        no_browser = "--no-browser" in sys.argv
        port = 0
        if "--port" in sys.argv:
            idx = sys.argv.index("--port")
            if idx + 1 < len(sys.argv):
                port = int(sys.argv[idx + 1])
        log(f"launch webapp open_browser={not no_browser} port={port}")
        webapp.launch(port=port, open_browser=not no_browser, log_fn=log)
        log("closed normally")
    except Exception:
        detail = traceback.format_exc()
        log("FATAL\n" + detail)
        try:
            cfile = paths.crash_file_path()
            cfile.parent.mkdir(parents=True, exist_ok=True)
            cfile.write_text(detail, encoding="utf-8")
        except OSError:
            pass
        _show_fatal_dialog(detail, log_path)
    finally:
        if crash_file is not None:
            try:
                crash_file.close()
            except Exception:
                pass


if __name__ == "__main__":
    main()
