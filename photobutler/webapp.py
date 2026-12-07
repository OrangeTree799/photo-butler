"""照片管家本地 Web 服务：仅绑定 127.0.0.1，Cookie + Header + Host 三重安全校验。"""

from __future__ import annotations

import hmac
import json
import os
import secrets
import select
import socket
import subprocess
import threading
import time
import urllib.parse
import uuid
from dataclasses import replace
from http import cookies
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import cleaner, desktop, importer, media, memories, paths, stats, workspace
from .config import (
    DIR_KEY_DEFAULTS,
    has_valid_library,
    library_dirs,
    load_config,
    resolve_library_root,
    sanitize_dirname,
    save_config,
    save_library_dir_names,
)
from .imaging import (
    clear_cache,
    get_cached_jpeg,
    get_full_jpeg,
    image_histogram,
    prune_cache_if_needed,
    roi_sharpness_score,
    sharpness_score,
)
from .jobs import JobManager
from .ledger import auto_backup_meta, cache_dir, ledger_for, merge_split_ledger, norm
from .recycle import open_recycle_bin

WEB_DIR = paths.resource_dir() / "photobutler" / "web"
ASSETS_DIR = paths.resource_dir() / "assets"


class AppState:
    def __init__(self, token: str, auto_exit: bool = True) -> None:
        self.token = token
        self.auto_exit = auto_exit
        self.lock = threading.Lock()
        self.cfg = load_config()
        self.jobs = JobManager()
        self.extra_roots: list[Path] = []
        self.import_scans: dict[str, dict] = {}
        self.source_cleanups: dict[str, dict] = {}
        self.clean_scans: dict[str, dict] = {}
        self.started_at = time.time()
        self.last_heartbeat = time.time()
        self.bye_at: float | None = None
        self.active_streams = 0
        self.exit_reason = ""
        self.shutdown_event = threading.Event()
        self._img_counter = 0
        self._prune_lock = threading.Lock()

    def touch_activity(self) -> None:
        with self.lock:
            self.last_heartbeat = time.time()
            self.bye_at = None

    def maybe_prune_cache(self, cdir: Path) -> None:
        with self.lock:
            self._img_counter += 1
            should = (self._img_counter % 60 == 0)
        if not should:
            return

        def run() -> None:
            if not self._prune_lock.acquire(blocking=False):
                return
            try:
                prune_cache_if_needed(cdir)
            finally:
                self._prune_lock.release()

        threading.Thread(target=run, daemon=True).start()

    def library_root(self) -> Path | None:
        with self.lock:
            return resolve_library_root(self.cfg)

    def require_library_root(self) -> Path:
        with self.lock:
            lib = resolve_library_root(self.cfg)
        if lib is None or not lib.is_dir():
            raise ValueError("尚未设置有效图库目录，请先在引导页或「设置」中指定图库目录")
        return lib

    def register_extra_root(self, p: Path) -> None:
        rp = p.resolve()
        with self.lock:
            if rp not in self.extra_roots:
                self.extra_roots.append(rp)
                if len(self.extra_roots) > 30:
                    self.extra_roots = self.extra_roots[-30:]

    def is_allowed_path(self, raw_path: str) -> Path | None:
        if not raw_path:
            return None
        try:
            target = Path(raw_path).resolve()
        except OSError:
            return None
        lib = self.library_root()
        if lib is not None:
            try:
                lib_res = lib.resolve()
                if target == lib_res or target.is_relative_to(lib_res):
                    return target
            except OSError:
                pass
        with self.lock:
            for root in self.extra_roots:
                if target == root or target.is_relative_to(root):
                    return target
        return None


def _should_auto_exit(
    state: AppState,
    now: float,
    *,
    bye_grace: float = 4.0,
    startup_grace: float = 90.0,
    idle_timeout: float = 180.0,
) -> str | None:
    if state.jobs.active_count > 0:
        return None
    with state.lock:
        active_streams = state.active_streams
        bye_at = state.bye_at
        last_hb = state.last_heartbeat
        started_at = state.started_at
    if active_streams > 0:
        return None
    if bye_at is not None and (now - bye_at) > bye_grace and last_hb < bye_at:
        return "bye"
    if (now - started_at) > startup_grace and (now - last_hb) > idle_timeout:
        return "idle_timeout"
    return None


def _serialize_candidate(c: cleaner.Candidate) -> dict:
    return {
        "path": str(c.path),
        "name": c.path.name,
        "dir": str(c.path.parent),
        "size": c.size,
        "size_human": media.human_size(c.size),
        "status": c.status,
        "note": c.note,
    }


def _register_source_cleanup(
    state: AppState,
    allowed_roots: list[str],
    verified_files: list[dict],
    ledger_only_files: list[dict] | None = None,
) -> dict:
    """将后端核验通过的可清理源文件登记为权威白名单并返回摘要。"""
    ledger_only_files = ledger_only_files or []
    verified_map = {norm(x["src"]): dict(x) for x in verified_files if x.get("src")}
    ledger_map = {norm(x["src"]): dict(x) for x in ledger_only_files if x.get("src")}
    cleanup_id = ""
    if verified_map or ledger_map:
        cleanup_id = uuid.uuid4().hex[:10]
        with state.lock:
            state.source_cleanups[cleanup_id] = {
                "allowed_roots": list(allowed_roots),
                "verified": verified_map,
                "ledger_only": ledger_map,
            }
    all_items = list(verified_map.values()) + list(ledger_map.values())
    drives = sorted({
        os.path.splitdrive(os.path.abspath(f["src"]))[0].upper()
        for f in all_items
        if os.path.splitdrive(os.path.abspath(f["src"]))[0]
    })
    has_removable = any(media.is_removable_path(f["src"]) for f in all_items)
    v_bytes = sum(int(x.get("size") or 0) for x in verified_map.values())
    return {
        "cleanup_id": cleanup_id,
        "cleanup_count": len(verified_map),
        "cleanup_bytes": v_bytes,
        "cleanup_bytes_human": media.human_size(v_bytes),
        "cleanup_has_removable": has_removable,
        "cleanup_drives": drives,
        "cleanup_files": [
            {
                "src": x["src"],
                "name": x.get("name") or Path(x["src"]).name,
                "date": x.get("date") or "",
                "size": int(x.get("size") or 0),
                "size_human": x.get("size_human") or media.human_size(int(x.get("size") or 0)),
                "kind_status": x.get("kind_status") or "verified_on_disk",
            }
            for x in verified_map.values()
        ],
    }


def make_handler(state: AppState):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args) -> None:
            return

        def _send(self, code: int, body: bytes, content_type: str, extra_headers: dict | None = None) -> None:
            self.send_response(code)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            if extra_headers:
                for k, v in extra_headers.items():
                    self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def _json(self, code: int, payload: dict | list) -> None:
            raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self._send(code, raw, "application/json; charset=utf-8")

        def _read_json(self) -> dict:
            length = int(self.headers.get("Content-Length") or "0")
            if length <= 0:
                return {}
            raw = self.rfile.read(min(length, 8 * 1024 * 1024))
            try:
                data = json.loads(raw.decode("utf-8"))
                return data if isinstance(data, dict) else {}
            except ValueError:
                return {}

        def _valid_host(self) -> bool:
            host = (self.headers.get("Host") or "").strip().lower()
            if not host:
                return True
            if host.startswith("["):
                host = host.split("]")[0] + "]"
            else:
                host = host.split(":")[0]
            return host in ("127.0.0.1", "localhost", "[::1]")

        def _authorized(self, query: dict) -> bool:
            q_tok = (query.get("token") or [""])[0]
            if q_tok and hmac.compare_digest(q_tok, state.token):
                return True
            h_tok = self.headers.get("X-PB-Token", "")
            if h_tok and hmac.compare_digest(h_tok, state.token):
                return True
            raw_cookie = self.headers.get("Cookie", "")
            if raw_cookie:
                c = cookies.SimpleCookie()
                try:
                    c.load(raw_cookie)
                except Exception:
                    return False
                morsel = c.get("pb_token")
                if morsel and hmac.compare_digest(morsel.value, state.token):
                    return True
            return False

        def do_GET(self) -> None:
            if not self._valid_host():
                self._send(403, b"Forbidden Host", "text/plain; charset=utf-8")
                return
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path
            query = urllib.parse.parse_qs(parsed.query)

            if path == "/" or path == "/index.html":
                q_tok = (query.get("token") or [""])[0]
                if q_tok and hmac.compare_digest(q_tok, state.token):
                    self.send_response(302)
                    self.send_header("Location", "/")
                    self.send_header("Set-Cookie", f"pb_token={state.token}; HttpOnly; SameSite=Strict; Path=/")
                    self.send_header("Cache-Control", "no-store")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                if not self._authorized(query):
                    self._send(403, b"Forbidden", "text/plain; charset=utf-8")
                    return
                index_file = WEB_DIR / "index.html"
                if not index_file.is_file():
                    self._send(500, b"Missing web/index.html", "text/plain")
                    return
                self._send(200, index_file.read_bytes(), "text/html; charset=utf-8")
                return

            if path == "/styles.css":
                f = WEB_DIR / "styles.css"
                if f.is_file():
                    self._send(200, f.read_bytes(), "text/css; charset=utf-8")
                else:
                    self._send(404, b"", "text/plain")
                return

            if path.startswith("/js/"):
                rel = path[len("/js/"):]
                if not rel or "/" in rel or "\\" in rel or ".." in rel or not rel.endswith(".js"):
                    self._send(404, b"Not Found", "text/plain")
                    return
                js_root = (WEB_DIR / "js").resolve()
                try:
                    target = (js_root / rel).resolve()
                except OSError:
                    self._send(404, b"Not Found", "text/plain")
                    return
                if not target.is_relative_to(js_root) or not target.is_file():
                    self._send(404, b"Not Found", "text/plain")
                    return
                self._send(200, target.read_bytes(), "application/javascript; charset=utf-8")
                return

            if path == "/favicon.ico":
                ico = ASSETS_DIR / "icon.ico"
                if ico.is_file():
                    self._send(200, ico.read_bytes(), "image/x-icon")
                else:
                    self._send(204, b"", "image/x-icon")
                return

            if path.startswith("/api/"):
                if not self._authorized(query):
                    self._json(403, {"error": "未授权访问"})
                    return
                self._handle_api_get(path, query)
                return

            self._send(404, b"Not Found", "text/plain")

        def do_POST(self) -> None:
            if not self._valid_host():
                self._json(403, {"error": "非法 Host"})
                return
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path
            query = urllib.parse.parse_qs(parsed.query)
            if not path.startswith("/api/"):
                self._send(404, b"Not Found", "text/plain")
                return
            if not self._authorized(query):
                self._json(403, {"error": "未授权访问"})
                return
            self._handle_api_post(path, query)

        def _handle_sse(self) -> None:
            self.close_connection = True
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache, no-store")
            self.send_header("Connection", "keep-alive")
            self.send_header("X-Accel-Buffering", "no")
            self.end_headers()
            with state.lock:
                state.active_streams += 1
                state.last_heartbeat = time.time()
                state.bye_at = None
            try:
                self.wfile.write(b": connected\n\n")
                self.wfile.flush()
                last_ping = time.time()
                while not state.shutdown_event.is_set():
                    try:
                        readable, _, _ = select.select([self.connection], [], [], 1.0)
                    except (OSError, ValueError):
                        break
                    if readable:
                        try:
                            prev_timeout = self.connection.gettimeout()
                            self.connection.settimeout(0.1)
                            try:
                                data = self.connection.recv(64)
                            finally:
                                self.connection.settimeout(prev_timeout)
                            if not data:
                                break
                        except (BlockingIOError, TimeoutError, socket.timeout):
                            pass
                        except OSError:
                            break
                    now = time.time()
                    if now - last_ping >= 15.0:
                        self.wfile.write(b": ping\n\n")
                        self.wfile.flush()
                        last_ping = now
                        state.touch_activity()
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
                pass
            finally:
                with state.lock:
                    state.active_streams = max(0, state.active_streams - 1)

        def _handle_api_get(self, path: str, query: dict) -> None:
            try:
                if path == "/api/ping":
                    self._json(200, {"ok": True, "pid": os.getpid()})
                    return

                if path == "/api/events":
                    self._handle_sse()
                    return

                state.touch_activity()

                if path == "/api/overview":
                    cards = [{"root": r, "desc": d} for r, d in media.detect_cards()]
                    with state.lock:
                        cfg_copy = dict(state.cfg)
                    if not has_valid_library(cfg_copy):
                        self._json(200, {
                            "needs_setup": True,
                            "config": cfg_copy,
                            "dirs": {},
                            "health": {},
                            "batches": [],
                            "cards": cards,
                        })
                        return
                    lib = state.require_library_root()
                    batches = workspace.list_batches(lib)
                    health = workspace.library_health(lib, batches=batches)
                    dirs_obj = library_dirs(lib, cfg_copy)
                    cfg_copy["library_root"] = str(lib)
                    self._json(200, {
                        "needs_setup": False,
                        "config": cfg_copy,
                        "dirs": {k: str(v) for k, v in dirs_obj.items()},
                        "health": health,
                        "batches": batches,
                        "cards": cards,
                    })
                    return

                if path == "/api/cards":
                    cards = [{"root": r, "desc": d} for r, d in media.detect_cards()]
                    self._json(200, {"cards": cards})
                    return

                if path.startswith("/api/job/"):
                    job_id = path[len("/api/job/"):]
                    job = state.jobs.get(job_id)
                    if not job:
                        self._json(404, {"error": "任务不存在"})
                        return
                    self._json(200, job)
                    return

                if path.startswith("/api/batch/") and path.endswith("/photos"):
                    batch_id = path[len("/api/batch/"):-len("/photos")].strip("/")
                    lib = state.require_library_root()
                    with state.lock:
                        gap = float(state.cfg.get("burst_gap_sec", 2.5) or 2.5)
                        scene_gap = float(state.cfg.get("scene_gap_min", 30) or 0)
                    data = workspace.get_batch_photos(lib, batch_id, burst_gap_sec=gap, scene_gap_min=scene_gap)
                    self._json(200, data)
                    return

                if path.startswith("/api/batch/") and path.endswith("/settle-preview"):
                    batch_id = path[len("/api/batch/"):-len("/settle-preview")].strip("/")
                    lib = state.require_library_root()
                    auto_pick = (query.get("auto_pick_unmarked") or ["0"])[0] not in ("0", "false", "False")
                    only_viewed = (query.get("only_viewed") or ["0"])[0] in ("1", "true", "True")
                    self._json(200, workspace.preview_settle(
                        lib, batch_id, auto_pick_unmarked=auto_pick, only_viewed=only_viewed
                    ))
                    return

                if path == "/api/exports":
                    lib = state.require_library_root()
                    self._json(200, memories.list_exports(lib))
                    return

                if path == "/api/memories":
                    lib = state.require_library_root()
                    self._json(200, memories.list_memories(lib))
                    return

                if path.startswith("/api/memory/") and path.endswith("/photos"):
                    mem_id = path[len("/api/memory/"):-len("/photos")].strip("/")
                    lib = state.require_library_root()
                    self._json(200, memories.get_memory_photos(lib, mem_id))
                    return

                if path in ("/api/img/thumb", "/api/img/preview", "/api/img/full", "/api/img/histogram"):
                    raw_p = (query.get("path") or [""])[0]
                    allowed = state.is_allowed_path(raw_p)
                    if not allowed or not allowed.is_file():
                        self._send(404, b"Image not found", "text/plain")
                        return
                    lib = state.require_library_root()
                    cdir = cache_dir(lib)
                    if path == "/api/img/histogram":
                        hist = image_histogram(allowed, cdir, exif=media.file_exif(allowed))
                        if not hist:
                            self._json(404, {"error": "无法计算直方图"})
                            return
                        self._json(200, hist)
                        return
                    if path == "/api/img/thumb":
                        data = get_cached_jpeg(allowed, cdir, max_dim=380, quality=80)
                    elif path == "/api/img/preview":
                        data = get_cached_jpeg(allowed, cdir, max_dim=1800, quality=86)
                    else:
                        data, _ctype = get_full_jpeg(allowed, cdir)
                    state.maybe_prune_cache(cdir)
                    if not data:
                        self._send(415, b"Unsupported image", "text/plain")
                        return
                    self.send_response(200)
                    self.send_header("Content-Type", "image/jpeg")
                    self.send_header("Content-Length", str(len(data)))
                    self.send_header("Cache-Control", "private, max-age=3600")
                    self.end_headers()
                    self.wfile.write(data)
                    return

                self._json(404, {"error": "未知接口"})
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                return
            except FileNotFoundError as exc:
                self._json(404, {"error": str(exc)})
            except ValueError as exc:
                self._json(400, {"error": str(exc)})
            except Exception as exc:  # noqa: BLE001
                try:
                    self._json(500, {"error": str(exc)})
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                    pass

        def _handle_api_post(self, path: str, _query: dict) -> None:
            try:
                body = self._read_json()

                if path == "/api/heartbeat":
                    state.touch_activity()
                    self._json(200, {"ok": True})
                    return

                if path == "/api/bye":
                    with state.lock:
                        state.bye_at = time.time()
                    self._json(200, {"ok": True})
                    return

                state.touch_activity()

                if path == "/api/settings":
                    with state.lock:
                        if "library_root" in body and str(body["library_root"]).strip():
                            lib_str = str(body["library_root"]).strip()
                            lib_path = Path(lib_str)
                            if body.get("init_dirs", True):
                                lib_path.mkdir(parents=True, exist_ok=True)
                            state.cfg["library_root"] = lib_str
                            state.cfg["last_lib"] = lib_str
                        for k, default in DIR_KEY_DEFAULTS.items():
                            if k in body:
                                state.cfg[k] = sanitize_dirname(body.get(k), default)
                        if "write_xmp" in body:
                            state.cfg["write_xmp"] = bool(body["write_xmp"])
                        if "burst_gap_sec" in body:
                            try:
                                state.cfg["burst_gap_sec"] = max(0.5, min(30.0, float(body["burst_gap_sec"])))
                            except (TypeError, ValueError):
                                pass
                        if "scene_gap_min" in body:
                            try:
                                state.cfg["scene_gap_min"] = max(0, min(720, int(body["scene_gap_min"])))
                            except (TypeError, ValueError):
                                pass
                        if "external_viewer" in body:
                            state.cfg["external_viewer"] = str(body["external_viewer"] or "").strip()
                        if "pack_max_dim" in body:
                            try:
                                state.cfg["pack_max_dim"] = max(800, min(12000, int(body["pack_max_dim"])))
                            except (TypeError, ValueError):
                                pass
                        if "pack_quality" in body:
                            try:
                                state.cfg["pack_quality"] = max(50, min(98, int(body["pack_quality"])))
                            except (TypeError, ValueError):
                                pass
                        if "pack_shrink_edited" in body:
                            state.cfg["pack_shrink_edited"] = bool(body["pack_shrink_edited"])

                        cur_lib = resolve_library_root(state.cfg)
                        if cur_lib is not None and cur_lib.is_dir():
                            dirs_map = library_dirs(cur_lib, state.cfg)
                            state.cfg["last_dst"] = str(dirs_map["originals"])
                            if body.get("init_dirs", True):
                                for dk in ("originals", "picked", "exports", "memories", "meta"):
                                    dirs_map[dk].mkdir(parents=True, exist_ok=True)
                            if any(k in body for k in DIR_KEY_DEFAULTS):
                                saved_names = save_library_dir_names(cur_lib, state.cfg)
                                state.cfg.update(saved_names)
                        save_config(state.cfg)
                        cfg_copy = dict(state.cfg)

                    if has_valid_library(cfg_copy):
                        lib = state.require_library_root()
                        dirs_obj = library_dirs(lib, cfg_copy)
                        self._json(200, {
                            "needs_setup": False,
                            "config": cfg_copy,
                            "dirs": {k: str(v) for k, v in dirs_obj.items()},
                            "health": workspace.library_health(lib),
                        })
                    else:
                        self._json(200, {
                            "needs_setup": True,
                            "config": cfg_copy,
                            "dirs": {},
                            "health": {},
                        })
                    return

                if path == "/api/pick-folder":
                    title = str(body.get("title") or "选择文件夹")
                    initial = str(body.get("initial") or "")
                    chosen = desktop.pick_folder_dialog(title, initial)
                    if chosen:
                        state.register_extra_root(Path(chosen))
                    self._json(200, {"path": chosen})
                    return

                if path == "/api/pick-files":
                    title = str(body.get("title") or "选择精修成品图片")
                    lib = state.library_root()
                    default_exp = str(library_dirs(lib)["exports"]) if lib else ""
                    initial = str(body.get("initial") or default_exp)
                    chosen_list = desktop.pick_files_dialog(title, initial)
                    for item in chosen_list:
                        state.register_extra_root(Path(item).parent)
                    self._json(200, {"paths": chosen_list})
                    return

                if path == "/api/open-folder":
                    p = str(body.get("path") or "").strip()
                    allowed = state.is_allowed_path(p)
                    if not allowed or not allowed.exists():
                        self._json(404, {"error": "目录不存在或无权打开"})
                        return
                    if os.name == "nt":
                        os.startfile(str(allowed))
                    self._json(200, {"ok": True})
                    return

                if path == "/api/open-external":
                    p = str(body.get("path") or "").strip()
                    allowed = state.is_allowed_path(p)
                    if not allowed or not allowed.is_file():
                        self._json(404, {"error": "文件不存在"})
                        return
                    with state.lock:
                        viewer = str(state.cfg.get("external_viewer") or "").strip()
                    if viewer and Path(viewer).is_file():
                        subprocess.Popen([viewer, str(allowed)], close_fds=True)
                    elif os.name == "nt":
                        os.startfile(str(allowed))
                    self._json(200, {"ok": True})
                    return

                if path == "/api/open-recycle-bin":
                    open_recycle_bin()
                    self._json(200, {"ok": True})
                    return

                if path == "/api/import/scan":
                    state.require_library_root()
                    sources = [str(s).strip() for s in (body.get("sources") or []) if str(s).strip()]
                    if not sources:
                        self._json(400, {"error": "请先选择来源文件夹或存储卡"})
                        return
                    for s in sources:
                        if os.path.isdir(s):
                            state.register_extra_root(Path(s))
                    gap_hours = float(body.get("gap_hours", 4.0) or 0.0)
                    tz_shift = float(body.get("tz_shift", 0.0) or 0.0)
                    opts = importer.ImportOptions(gap_hours=gap_hours, tz_shift=tz_shift)

                    def work(progress):
                        media.clear_exif_cache()
                        items: list[media.FileItem] = []
                        seen: set[str] = set()
                        for src in sources:
                            if not os.path.isdir(src):
                                continue
                            for item in media.scan_items([src], recursive=True, progress=progress):
                                k = os.path.normcase(str(item.path))
                                if k in seen:
                                    continue
                                seen.add(k)
                                items.append(item)
                        groups = importer.build_groups(items, opts)
                        scan_id = uuid.uuid4().hex[:10]
                        with state.lock:
                            state.import_scans[scan_id] = {
                                "sources": list(sources),
                                "items": items,
                                "groups": groups,
                            }
                        out_groups = []
                        for g in groups:
                            jpgs = [str(i.path) for i in g.items if i.kind == media.KIND_KEEPER]
                            raws = [str(i.path) for i in g.items if i.kind == media.KIND_RAW]
                            samples = (jpgs or raws)[:4]
                            out_groups.append({
                                "key": g.key,
                                "name": g.name,
                                "date": f"{g.start:%Y-%m-%d}",
                                "year": f"{g.start.year:04d}",
                                "count": g.count,
                                "raw_count": g.raw_count,
                                "keeper_count": g.keeper_count,
                                "video_count": g.video_count,
                                "size": g.size,
                                "size_human": media.human_size(g.size),
                                "span": g.span,
                                "samples": samples,
                            })
                        return {"scan_id": scan_id, "total": len(items), "groups": out_groups}

                    job_id = state.jobs.start("import_scan", work)
                    self._json(200, {"job_id": job_id})
                    return

                if path == "/api/import/execute":
                    lib = state.require_library_root()
                    scan_id = str(body.get("scan_id") or "")
                    with state.lock:
                        saved = state.import_scans.get(scan_id)
                    if not saved:
                        self._json(400, {"error": "扫描预览已失效，请重新预览"})
                        return
                    custom_names = body.get("group_names") or {}
                    has_selected = "selected_keys" in body and body.get("selected_keys") is not None
                    if has_selected:
                        raw_selected = body.get("selected_keys")
                        if not isinstance(raw_selected, list):
                            self._json(400, {"error": "selected_keys 参数格式错误"})
                            return
                        selected_set = {str(k) for k in raw_selected}
                        groups: list[importer.Group] = [
                            replace(g) for g in saved["groups"] if g.key in selected_set
                        ]
                        if not groups:
                            self._json(400, {"error": "请至少选择一个要导入的日期批次"})
                            return
                    else:
                        groups = [replace(g) for g in saved["groups"]]
                    for g in groups:
                        if g.key in custom_names and str(custom_names[g.key]).strip():
                            g.name = importer.safe_name(str(custom_names[g.key]))
                    importer.ensure_unique_group_names(groups)
                    backup_str = str(body.get("backup_root") or "").strip()
                    opts = importer.ImportOptions(
                        copy_only=bool(body.get("copy_only", True)),
                        verify=bool(body.get("verify", True)),
                        rename_files=bool(body.get("rename_files", False)),
                        gap_hours=float(body.get("gap_hours", 4.0) or 0.0),
                        tz_shift=float(body.get("tz_shift", 0.0) or 0.0),
                        backup_root=Path(backup_str) if backup_str else None,
                    )
                    originals = library_dirs(lib)["originals"]

                    def work(progress):
                        originals.mkdir(parents=True, exist_ok=True)
                        lg = ledger_for(lib)
                        try:
                            rep = importer.execute(
                                groups, originals, opts, lg, progress=progress, all_items=saved["items"]
                            )
                        finally:
                            lg.close()
                        created = []
                        for folder in rep.folders:
                            try:
                                rel = str(folder.relative_to(originals)).replace("\\", "/")
                                created.append({
                                    "id": workspace.encode_batch_id(rel),
                                    "name": folder.name,
                                    "path": str(folder),
                                })
                            except ValueError:
                                pass
                        cleanup_meta = _register_source_cleanup(
                            state,
                            list(saved.get("sources") or []),
                            rep.verified_sources,
                        )
                        return {
                            "summary": rep.summary(),
                            "copied": rep.copied,
                            "moved": rep.moved,
                            "skipped_existing": rep.skipped_existing,
                            "skipped_duplicate": rep.skipped_duplicate,
                            "failed": rep.failed,
                            "backed_up": rep.backed_up,
                            "bytes_copied_human": media.human_size(rep.bytes_copied),
                            "report_path": str(rep.report_path) if rep.report_path else "",
                            "errors": rep.errors[:20],
                            "created_batches": created,
                            "imported_keys": [g.key for g in groups],
                            **cleanup_meta,
                        }

                    job_id = state.jobs.start("import_execute", work)
                    self._json(200, {"job_id": job_id})
                    return

                if path == "/api/import/verify-existing":
                    lib = state.require_library_root()
                    scan_id = str(body.get("scan_id") or "")
                    with state.lock:
                        saved = state.import_scans.get(scan_id)
                    if not saved:
                        self._json(400, {"error": "扫描预览已失效，请重新扫描"})
                        return

                    def work(progress):
                        lg = ledger_for(lib)
                        try:
                            res = importer.verify_sources_against_library(
                                saved["groups"], lib, lg, progress=progress
                            )
                        finally:
                            lg.close()
                        cleanup_meta = _register_source_cleanup(
                            state,
                            list(saved.get("sources") or []),
                            res["verified_files"],
                            res["ledger_only_files"],
                        )
                        return {
                            **res,
                            "cleanup_id": cleanup_meta["cleanup_id"],
                        }

                    job_id = state.jobs.start("import_verify", work)
                    self._json(200, {"job_id": job_id})
                    return

                if path == "/api/import/delete-sources":
                    lib = state.require_library_root()
                    cleanup_id = str(body.get("cleanup_id") or "")
                    paths = body.get("paths")
                    include_ledger_only = bool(body.get("include_ledger_only", False))
                    if not isinstance(paths, list) or not paths:
                        self._json(400, {"error": "请至少勾选一个要删除的源文件"})
                        return
                    with state.lock:
                        entry = state.source_cleanups.get(cleanup_id)
                    if not entry:
                        self._json(400, {"error": "清理清单已过期，请重新扫描或核实"})
                        return

                    targets: list[dict] = []
                    seen_keys: set[str] = set()
                    rejected = 0
                    with state.lock:
                        verified_map = entry["verified"]
                        ledger_map = entry["ledger_only"]
                        for raw_p in paths:
                            k = norm(str(raw_p))
                            if k in seen_keys:
                                continue
                            seen_keys.add(k)
                            item = verified_map.get(k)
                            if item is None and include_ledger_only:
                                item = ledger_map.get(k)
                            if item is not None:
                                targets.append(dict(item))
                            else:
                                rejected += 1
                    if not targets:
                        self._json(400, {"error": "没有符合安全白名单的可删除文件"})
                        return

                    allowed_roots = list(entry["allowed_roots"])

                    def work(progress):
                        lg = ledger_for(lib)
                        try:
                            res = importer.delete_verified_sources(
                                targets, allowed_roots, lib, ledger=lg, progress=progress
                            )
                        finally:
                            lg.close()
                        with state.lock:
                            for dp in res.get("deleted_paths") or []:
                                dk = norm(dp)
                                entry["verified"].pop(dk, None)
                                entry["ledger_only"].pop(dk, None)
                        return {**res, "rejected": rejected}

                    job_id = state.jobs.start("import_delete_sources", work)
                    self._json(200, {"job_id": job_id})
                    return

                if path.startswith("/api/batch/") and path.endswith("/marks"):
                    batch_id = path[len("/api/batch/"):-len("/marks")].strip("/")
                    lib = state.require_library_root()
                    res = workspace.save_marks(
                        lib,
                        batch_id,
                        body.get("updates") or {},
                        last_index=body.get("last_index"),
                        viewed_keys=body.get("viewed"),
                    )
                    self._json(200, res)
                    return

                if path.startswith("/api/batch/") and path.endswith("/import-xmp"):
                    batch_id = path[len("/api/batch/"):-len("/import-xmp")].strip("/")
                    lib = state.require_library_root()
                    overwrite = bool(body.get("overwrite_existing", False))
                    res = workspace.import_xmp_marks(lib, batch_id, overwrite_existing=overwrite)
                    self._json(200, res)
                    return

                if path.startswith("/api/batch/") and path.endswith("/xmp-rating"):
                    batch_id = path[len("/api/batch/"):-len("/xmp-rating")].strip("/")
                    lib = state.require_library_root()
                    key = str(body.get("key") or "").strip()
                    rating = body.get("rating")
                    if not key or isinstance(rating, bool) or not isinstance(rating, int) or not (0 <= rating <= 5):
                        self._json(400, {"error": "无效的 XMP 星级参数"})
                        return
                    try:
                        res = workspace.set_shot_xmp_rating(lib, batch_id, key, rating)
                        self._json(200, res)
                    except ValueError as exc:
                        self._json(400, {"error": str(exc)})
                    return

                if path.startswith("/api/batch/") and path.endswith("/export-xmp"):
                    batch_id = path[len("/api/batch/"):-len("/export-xmp")].strip("/")
                    lib = state.require_library_root()
                    overwrite = bool(body.get("overwrite_existing", True))
                    res = workspace.export_xmp_from_marks(lib, batch_id, overwrite_existing=overwrite)
                    self._json(200, res)
                    return

                if path.startswith("/api/batch/") and path.endswith("/roi-sharpness"):
                    batch_id = path[len("/api/batch/"):-len("/roi-sharpness")].strip("/")
                    lib = state.require_library_root()
                    target_keys = list(body.get("keys") or [])
                    roi_raw = body.get("roi") or [0.25, 0.25, 0.75, 0.75]
                    if not isinstance(roi_raw, (list, tuple)) or len(roi_raw) != 4:
                        self._json(400, {"error": "无效的区域参数"})
                        return
                    roi = tuple(float(v) for v in roi_raw)
                    data = workspace.get_batch_photos(lib, batch_id)
                    shot_map = {s["key"]: s for s in data["shots"]}
                    scores: dict[str, float] = {}
                    for k in target_keys[:8]:
                        s = shot_map.get(k)
                        if s:
                            scores[k] = roi_sharpness_score(s["preview_path"], roi)
                    self._json(200, {"scores": scores, "roi": list(roi)})
                    return

                if path.startswith("/api/batch/") and path.endswith("/sharpness"):
                    batch_id = path[len("/api/batch/"):-len("/sharpness")].strip("/")
                    lib = state.require_library_root()
                    target_keys = set(body.get("keys") or [])
                    cdir = cache_dir(lib)

                    def work(progress):
                        data = workspace.get_batch_photos(lib, batch_id)
                        shots = data["shots"]
                        if target_keys:
                            targets = [s for s in shots if s["key"] in target_keys]
                        else:
                            targets = [s for s in shots if s["burst_id"] > 0] or shots[:80]
                        scores: dict[str, float] = {}
                        for idx, s in enumerate(targets, 1):
                            if idx % 10 == 0 or idx == len(targets):
                                progress(f"评估清晰度 {idx}/{len(targets)} …")
                            scores[s["key"]] = sharpness_score(s["preview_path"], cdir)
                        return {"scores": scores}

                    job_id = state.jobs.start("sharpness", work)
                    self._json(200, {"job_id": job_id})
                    return

                if path.startswith("/api/batch/") and path.endswith("/settle"):
                    batch_id = path[len("/api/batch/"):-len("/settle")].strip("/")
                    lib = state.require_library_root()
                    with state.lock:
                        default_xmp = bool(state.cfg.get("write_xmp", False))
                    write_xmp = bool(body.get("write_xmp", default_xmp))
                    auto_pick = bool(body.get("auto_pick_unmarked", False))
                    only_viewed = bool(body.get("only_viewed", False))
                    archive_to_memories = bool(body.get("archive_to_memories", False))

                    def work(progress):
                        return workspace.settle_batch(
                            lib,
                            batch_id,
                            write_xmp=write_xmp,
                            auto_pick_unmarked=auto_pick,
                            only_viewed=only_viewed,
                            archive_to_memories=archive_to_memories,
                            progress=progress,
                        )

                    job_id = state.jobs.start("settle", work)
                    self._json(200, {"job_id": job_id})
                    return

                if path == "/api/memory/backfill":
                    lib = state.require_library_root()
                    batch_ids = [str(b).strip() for b in (body.get("batch_ids") or []) if str(b).strip()]
                    if not batch_ids:
                        self._json(400, {"error": "请至少选择一个批次"})
                        return
                    sync_exports = bool(body.get("sync_exports", True))

                    def work(progress):
                        results = []
                        total_moved = 0
                        total_linked = 0
                        total_synced = 0
                        for idx, bid in enumerate(batch_ids, 1):
                            progress(f"补建回忆相册 {idx}/{len(batch_ids)} …")
                            r = memories.backfill_memory_from_batch(
                                lib, bid, sync_exports=sync_exports, progress=progress
                            )
                            results.append(r)
                            total_moved += r["moved_jpg"]
                            total_linked += r["linked_pick"]
                            total_synced += (r.get("sync") or {}).get("matched", 0)
                        return {
                            "count": len(results),
                            "moved_jpg": total_moved,
                            "linked_pick": total_linked,
                            "synced_exports": total_synced,
                            "items": results,
                        }

                    job_id = state.jobs.start("memory_backfill", work)
                    self._json(200, {"job_id": job_id})
                    return

                if path.startswith("/api/memory/") and path.endswith("/sync-exports"):
                    mem_id = path[len("/api/memory/"):-len("/sync-exports")].strip("/")
                    lib = state.require_library_root()

                    def work(progress):
                        return memories.sync_exports_to_memory(lib, mem_id, progress=progress)

                    job_id = state.jobs.start("memory_sync", work)
                    self._json(200, {"job_id": job_id})
                    return

                if path.startswith("/api/memory/") and path.endswith("/add-files"):
                    mem_id = path[len("/api/memory/"):-len("/add-files")].strip("/")
                    lib = state.require_library_root()
                    raw_paths = [str(p).strip() for p in (body.get("paths") or []) if str(p).strip()]
                    allowed_paths: list[Path] = []
                    for rp in raw_paths:
                        ap = state.is_allowed_path(rp)
                        if ap and ap.is_file():
                            allowed_paths.append(ap)
                    if not allowed_paths:
                        self._json(400, {"error": "没有可添加的有效图片文件"})
                        return
                    replace_existing = bool(body.get("replace_existing", True))
                    res = memories.add_files_to_memory(lib, mem_id, allowed_paths, replace_existing=replace_existing)
                    self._json(200, res)
                    return

                if path.startswith("/api/memory/") and path.endswith("/pack"):
                    mem_id = path[len("/api/memory/"):-len("/pack")].strip("/")
                    lib = state.require_library_root()
                    mode = str(body.get("mode") or "slim")
                    with state.lock:
                        def_dim = int(state.cfg.get("pack_max_dim", 2560) or 2560)
                        def_q = int(state.cfg.get("pack_quality", 82) or 82)
                        def_se = bool(state.cfg.get("pack_shrink_edited", False))
                    try:
                        max_dim = max(800, min(12000, int(body.get("max_dim", def_dim))))
                    except (TypeError, ValueError):
                        max_dim = def_dim
                    try:
                        quality = max(50, min(98, int(body.get("quality", def_q))))
                    except (TypeError, ValueError):
                        quality = def_q
                    shrink_edited = bool(body.get("shrink_edited", def_se))
                    overwrite = bool(body.get("overwrite", False))
                    recycle_after = bool(body.get("recycle_after_pack", False))
                    if body.get("save_defaults"):
                        with state.lock:
                            state.cfg["pack_max_dim"] = max_dim
                            state.cfg["pack_quality"] = quality
                            state.cfg["pack_shrink_edited"] = shrink_edited
                            save_config(state.cfg)

                    def work(progress):
                        return memories.pack_memory(
                            lib,
                            mem_id,
                            mode=mode,
                            max_dim=max_dim,
                            quality=quality,
                            shrink_edited=shrink_edited,
                            overwrite=overwrite,
                            recycle_after_pack=recycle_after,
                            progress=progress,
                        )

                    job_id = state.jobs.start("memory_pack", work)
                    self._json(200, {"job_id": job_id})
                    return

                if path.startswith("/api/batch/") and path.endswith("/strip-raws"):
                    batch_id = path[len("/api/batch/"):-len("/strip-raws")].strip("/")
                    lib = state.require_library_root()
                    keep_picked = bool(body.get("keep_picked", True))

                    def work(progress):
                        return workspace.strip_batch_raws(lib, batch_id, keep_picked=keep_picked, progress=progress)

                    job_id = state.jobs.start("strip_raws", work)
                    self._json(200, {"job_id": job_id})
                    return

                if path.startswith("/api/batch/") and path.endswith("/delete-empty"):
                    batch_id = path[len("/api/batch/"):-len("/delete-empty")].strip("/")
                    lib = state.require_library_root()
                    self._json(200, workspace.delete_empty_batch(lib, batch_id))
                    return

                if path == "/api/clean/scan":
                    lib = state.require_library_root()
                    opts = cleaner.CleanOptions(
                        allow_untracked=bool(body.get("allow_untracked", False)),
                        search_global=bool(body.get("search_global", True)),
                    )

                    def work(progress):
                        lg = ledger_for(lib)
                        try:
                            scan = cleaner.scan(lib, lg, opts, progress=progress)
                        finally:
                            lg.close()
                        scan_id = uuid.uuid4().hex[:10]
                        with state.lock:
                            state.clean_scans[scan_id] = {
                                "candidates": {norm(c.path): c for c in scan.candidates}
                            }
                        return {
                            "scan_id": scan_id,
                            "raws": scan.raws,
                            "keepers": scan.keepers,
                            "paired": scan.paired,
                            "orphan_count": scan.orphan_count,
                            "orphan_size_human": media.human_size(scan.orphan_size),
                            "warnings": scan.warnings,
                            "candidates": [_serialize_candidate(c) for c in scan.candidates],
                            "report_only": [_serialize_candidate(c) for c in scan.report_only[:300]],
                        }

                    job_id = state.jobs.start("clean_scan", work)
                    self._json(200, {"job_id": job_id})
                    return

                if path == "/api/clean/execute":
                    lib = state.require_library_root()
                    scan_id = str(body.get("scan_id") or "")
                    selected_paths = [str(p) for p in (body.get("paths") or [])]
                    mode = str(body.get("mode") or "recycle")
                    if mode not in ("recycle", "delete", "report"):
                        self._json(400, {"error": "不支持的清理模式"})
                        return
                    with state.lock:
                        saved = state.clean_scans.get(scan_id)
                    if not saved:
                        self._json(400, {"error": "扫描结果已过期，请重新扫描"})
                        return
                    cand_map: dict[str, cleaner.Candidate] = saved["candidates"]
                    targets = [cand_map[norm(p)] for p in selected_paths if norm(p) in cand_map]
                    if not targets:
                        self._json(400, {"error": "请至少勾选一个要清理的文件"})
                        return

                    def work(progress):
                        if mode != "report":
                            try:
                                auto_backup_meta(lib, keep=5)
                            except OSError:
                                pass
                        lg = ledger_for(lib)
                        try:
                            res = cleaner.execute(targets, mode, lg, lib, progress=progress)
                        finally:
                            lg.close()
                        return {
                            "summary": res.summary(),
                            "deleted": res.deleted,
                            "failed": res.failed,
                            "bytes_freed_human": media.human_size(res.bytes_freed),
                            "errors": res.errors[:20],
                            "report_path": str(res.report_path) if res.report_path else "",
                        }

                    job_id = state.jobs.start("clean_execute", work)
                    self._json(200, {"job_id": job_id})
                    return

                if path == "/api/clean/baseline":
                    lib = state.require_library_root()
                    mark = bool(body.get("mark_orphans", False))

                    def work(progress):
                        lg = ledger_for(lib)
                        try:
                            return cleaner.build_baseline(lib, lg, mark_orphans=mark, progress=progress)
                        finally:
                            lg.close()

                    job_id = state.jobs.start("clean_baseline", work)
                    self._json(200, {"job_id": job_id})
                    return

                if path == "/api/clean/merge-ledger":
                    lib = state.require_library_root()
                    self._json(200, merge_split_ledger(lib))
                    return

                if path == "/api/stats":
                    lib = state.require_library_root()
                    year = str(body.get("year") or "all")
                    refresh = bool(body.get("refresh", False))

                    def work(progress):
                        return stats.compute_stats(lib, year=year, force_refresh=refresh, progress=progress)

                    job_id = state.jobs.start("stats", work)
                    self._json(200, {"job_id": job_id})
                    return

                if path == "/api/cache/clear":
                    lib = state.require_library_root()
                    res = clear_cache(cache_dir(lib))
                    self._json(200, res)
                    return

                self._json(404, {"error": "未知接口"})
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                return
            except FileNotFoundError as exc:
                self._json(404, {"error": str(exc)})
            except ValueError as exc:
                self._json(400, {"error": str(exc)})
            except Exception as exc:  # noqa: BLE001
                try:
                    self._json(500, {"error": str(exc)})
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                    pass

    return Handler


def start_server(port: int = 0, auto_exit: bool = True) -> tuple[ThreadingHTTPServer, AppState, int]:
    token = secrets.token_urlsafe(16)
    state = AppState(token=token, auto_exit=auto_exit)
    ThreadingHTTPServer.allow_reuse_address = True
    ThreadingHTTPServer.daemon_threads = True
    server = ThreadingHTTPServer(("127.0.0.1", port), make_handler(state))
    actual_port = int(server.server_address[1])
    return server, state, actual_port


def launch(port: int = 0, open_browser: bool = True, log_fn=None) -> int:
    """启动本地 Web 服务并在独立窗口打开界面（若已有实例则直接唤出）。"""
    if open_browser and port == 0:
        existing = desktop.try_existing_server()
        if existing:
            ex_port, ex_token = existing
            url = f"http://127.0.0.1:{ex_port}/?token={urllib.parse.quote(ex_token)}"
            kind = desktop.open_app_window(url)
            if log_fn:
                log_fn(f"reused existing web server port={ex_port} via={kind}")
            return 0

    server, state, actual_port = start_server(port=port, auto_exit=open_browser)
    desktop.write_server_state(actual_port, state.token)
    url = f"http://127.0.0.1:{actual_port}/?token={urllib.parse.quote(state.token)}"
    if log_fn:
        log_fn(f"web server listening on 127.0.0.1:{actual_port}")

    if state.auto_exit:
        def watchdog() -> None:
            while not state.shutdown_event.is_set():
                time.sleep(2.0)
                reason = _should_auto_exit(state, time.time())
                if reason is not None:
                    state.exit_reason = reason
                    if log_fn:
                        log_fn(f"auto_exit reason={reason}")
                    break
            state.shutdown_event.set()
            try:
                server.shutdown()
            except Exception:
                pass

        threading.Thread(target=watchdog, daemon=True).start()

    if open_browser:
        kind = desktop.open_app_window(url)
        if log_fn:
            log_fn(f"opened app window via={kind}")
    else:
        print(f"照片管家本地服务已启动：{url}", flush=True)

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        state.shutdown_event.set()
        desktop.clear_server_state(actual_port)
        try:
            server.server_close()
        except Exception:
            pass
    return 0
