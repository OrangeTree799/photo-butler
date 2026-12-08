"""文件类型识别、时间解析、目录扫描。"""

from __future__ import annotations

from collections import OrderedDict
import os
import threading
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

from .exifread_lite import ExifInfo, read_exif

RAW_EXTS = frozenset({
    ".nef", ".nrw", ".cr2", ".cr3", ".arw", ".srf", ".sr2", ".raf", ".dng",
    ".orf", ".rw2", ".pef", ".srw", ".raw", ".3fr", ".mef", ".mos", ".mrw",
    ".x3f", ".erf", ".kdc", ".dcr", ".iiq", ".cap", ".rwl",
})
KEEPER_EXTS = frozenset({".jpg", ".jpeg", ".heic", ".heif"})
VIDEO_EXTS = frozenset({".mov", ".mp4", ".mts", ".m2ts", ".avi", ".insv", ".lrv"})
SIDECAR_EXTS = frozenset({".xmp", ".aae", ".dop", ".pp3", ".thm", ".xml"})

KIND_RAW = "raw"
KIND_KEEPER = "keeper"
KIND_VIDEO = "video"
KIND_SIDECAR = "sidecar"
KIND_OTHER = "other"

SKIP_DIRS = frozenset({
    "$RECYCLE.BIN", "System Volume Information", ".photo-butler",
    ".git", "node_modules", "__pycache__",
})

# 有界线程安全 LRU 缓存：(路径, 大小, 修改时间ns) -> ExifInfo|None
_EXIF_CACHE_LIMIT = 20000
_exif_cache_lock = threading.Lock()
_exif_cache: OrderedDict[tuple[str, int, int], ExifInfo | None] = OrderedDict()


def classify(path: str | Path) -> str:
    ext = Path(path).suffix.lower()
    if ext in RAW_EXTS:
        return KIND_RAW
    if ext in KEEPER_EXTS:
        return KIND_KEEPER
    if ext in VIDEO_EXTS:
        return KIND_VIDEO
    if ext in SIDECAR_EXTS:
        return KIND_SIDECAR
    return KIND_OTHER


def stem_key(path: str | Path) -> str:
    """用于配对的基名：小写、去扩展名。"""
    return Path(path).stem.lower()


def file_exif(
    path: str | Path,
    *,
    size: int | None = None,
    mtime_ns: int | None = None,
) -> ExifInfo | None:
    p = Path(path)
    if size is None or mtime_ns is None:
        try:
            st = p.stat()
            size = st.st_size
            mtime_ns = st.st_mtime_ns
        except OSError:
            return None
    key = (os.path.normcase(str(p)), int(size), int(mtime_ns))
    with _exif_cache_lock:
        if key in _exif_cache:
            _exif_cache.move_to_end(key)
            return _exif_cache[key]
    info = read_exif(p)
    with _exif_cache_lock:
        _exif_cache[key] = info
        _exif_cache.move_to_end(key)
        while len(_exif_cache) > _EXIF_CACHE_LIMIT:
            _exif_cache.popitem(last=False)
    return info


def clear_exif_cache() -> None:
    with _exif_cache_lock:
        _exif_cache.clear()


@dataclass
class FileItem:
    path: Path
    size: int
    kind: str
    mtime: datetime
    exif: ExifInfo | None = None
    taken: datetime | None = None
    time_source: str = "mtime"

    @property
    def ext(self) -> str:
        return self.path.suffix.lower()

    @property
    def name(self) -> str:
        return self.path.name

    @property
    def stem(self) -> str:
        return self.path.stem


def _dt_from_name(name: str) -> datetime | None:
    """从文件名猜时间，如 IMG_20261028_142012 / DSC_20261028。"""
    digits = "".join(ch for ch in Path(name).stem if ch.isdigit())
    for size, fmt in ((14, "%Y%m%d%H%M%S"), (12, "%Y%m%d%H%M"), (8, "%Y%m%d")):
        if len(digits) >= size:
            chunk = digits[:size]
            try:
                dt = datetime.strptime(chunk, fmt)
            except ValueError:
                continue
            if 1990 <= dt.year <= 2100:
                return dt
    return None


def make_item(
    path: str | Path,
    with_exif: bool = True,
    *,
    stat_res: os.stat_result | None = None,
) -> FileItem | None:
    p = Path(path)
    if stat_res is None:
        try:
            st = p.stat()
        except OSError:
            return None
    else:
        st = stat_res
    kind = classify(p)
    mtime = datetime.fromtimestamp(st.st_mtime)
    item = FileItem(path=p, size=st.st_size, kind=kind, mtime=mtime)
    if with_exif and kind in (KIND_RAW, KIND_KEEPER):
        info = file_exif(p, size=st.st_size, mtime_ns=st.st_mtime_ns)
        if info and info.dt:
            item.exif = info
            item.taken = info.dt
            item.time_source = "exif"
            return item
    guess = _dt_from_name(p.name)
    if guess is not None:
        item.taken = guess
        item.time_source = "filename"
    else:
        item.taken = mtime
        item.time_source = "mtime"
    return item


def walk_media(root: str | Path, recursive: bool = True):
    """遍历目录，产出候选文件路径（含 RAW / JPG / 视频 / 侧车）。"""
    rootp = Path(root)
    if not rootp.is_dir():
        return
    if recursive:
        for dirpath, dirnames, filenames in os.walk(rootp):
            dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS and not d.startswith("."))
            for name in sorted(filenames):
                p = Path(dirpath) / name
                if classify(p) != KIND_OTHER:
                    yield p
    else:
        try:
            entries = sorted(rootp.iterdir())
        except OSError:
            return
        for p in entries:
            if p.is_file() and classify(p) != KIND_OTHER:
                yield p


def scan_items(roots, recursive: bool = True, progress=None) -> list[FileItem]:
    items: list[FileItem] = []
    seen: set[str] = set()
    for root in roots:
        for p in walk_media(root, recursive=recursive):
            key = os.path.normcase(str(p))
            if key in seen:
                continue
            seen.add(key)
            item = make_item(p)
            if item is None:
                continue
            items.append(item)
            if progress and len(items) % 25 == 0:
                progress(f"已读取 {len(items)} 个文件…")
    return items


def detect_cards() -> list[tuple[str, str]]:
    """探测插着的存储卡：返回 [(盘符根, 说明)]，找 DCIM 目录。"""
    found: list[tuple[str, str]] = []
    for letter in "DEFGHIJKLMNOPQRSTUVWXYZ":
        root = f"{letter}:\\"
        if not os.path.exists(root):
            continue
        dcim = os.path.join(root, "DCIM")
        if os.path.isdir(dcim):
            label = ""
            try:
                import ctypes
                buf = ctypes.create_unicode_buffer(261)
                ctypes.windll.kernel32.GetVolumeInformationW(
                    ctypes.c_wchar_p(root), buf, 261, None, None, None, None, 0
                )
                label = buf.value
            except Exception:
                label = ""
            desc = f"{letter}: {label}".strip()
            found.append((root, desc))
    return found


def human_size(num: int) -> str:
    value = float(num)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1024 or unit == "TB":
            return f"{value:.1f} {unit}" if unit != "B" else f"{int(value)} B"
        value /= 1024
    return f"{value:.1f} TB"


def shift_time(dt: datetime, hours: float) -> datetime:
    if not hours:
        return dt
    return dt + timedelta(hours=hours)


def is_removable_path(path: str | os.PathLike) -> bool:
    """判断路径是否位于 Windows 可移动存储卡（DRIVE_REMOVABLE）上。"""
    if os.name != "nt":
        return False
    try:
        drive = os.path.splitdrive(os.path.abspath(str(path)))[0]
        if not drive:
            return False
        import ctypes

        drive_type = ctypes.windll.kernel32.GetDriveTypeW(ctypes.c_wchar_p(drive + "\\"))
        return drive_type == 2  # DRIVE_REMOVABLE
    except Exception:
        return False
