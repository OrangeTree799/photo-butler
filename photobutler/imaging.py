"""图像处理与缓存：缩略图、高清预览、RAW 内嵌预览提取、锐度评分、直方图。"""

from __future__ import annotations

import contextlib
import hashlib
import io
import os
import shutil
import threading
from pathlib import Path

import numpy as np
from PIL import Image, ImageOps

from . import media
from .fsutils import atomic_write_bytes
from .ledger import norm

RAW_PREVIEW_SCAN_BYTES = 8 * 1024 * 1024
DEFAULT_CACHE_LIMIT_BYTES = 500 * 1024 * 1024


_inflight_guard = threading.Lock()
_inflight_locks: dict[str, list] = {}
_thumb_sem = threading.Semaphore(max(2, min(6, os.cpu_count() or 4)))


@contextlib.contextmanager
def _singleflight(key: str):
    with _inflight_guard:
        entry = _inflight_locks.get(key)
        if entry is None:
            entry = [threading.Lock(), 0]
            _inflight_locks[key] = entry
        entry[1] += 1
    lock = entry[0]
    try:
        with lock:
            yield
    finally:
        with _inflight_guard:
            entry[1] -= 1
            if entry[1] <= 0 and _inflight_locks.get(key) is entry:
                _inflight_locks.pop(key, None)


def _cache_key(path: Path, max_dim: int, quality: int, extra: str = "") -> str:
    st = path.stat()
    raw = f"{norm(path)}|{st.st_mtime_ns}|{st.st_size}|{max_dim}|{quality}|{extra}"
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()


def extract_raw_preview_image(path: Path, target_dim: int = 0) -> Image.Image | None:
    """从 RAW/NEF/CR2/ARW 等文件首部提取最大内嵌预览并直接返回转正后的 RGB Image。"""
    try:
        size = path.stat().st_size
        with open(path, "rb") as fh:
            data = fh.read(min(size, RAW_PREVIEW_SCAN_BYTES))
    except OSError:
        return None

    best_idx = -1
    best_area = 0
    pos = 0
    checked = 0
    # 第一轮仅探测偏移与尺寸，不完整解码/重编码，选面积最大的内嵌 JPEG
    while checked < 16:
        idx = data.find(b"\xff\xd8\xff", pos)
        if idx < 0:
            break
        pos = idx + 3
        checked += 1
        try:
            with Image.open(io.BytesIO(data[idx:])) as im:
                w, h = im.size
                area = w * h
                if area > best_area and w >= 120 and h >= 90:
                    best_area = area
                    best_idx = idx
        except Exception:
            continue

    if best_idx < 0:
        return None
    try:
        with Image.open(io.BytesIO(data[best_idx:])) as im:
            if target_dim > 0:
                try:
                    im.draft("RGB", (target_dim * 2, target_dim * 2))
                except Exception:
                    pass
            transposed = ImageOps.exif_transpose(im)
            return transposed.convert("RGB")
    except Exception:
        return None


def extract_raw_preview(path: Path) -> bytes | None:
    """从 RAW/NEF/CR2/ARW 等文件首部提取最大的内嵌 JPEG 预览图。"""
    im = extract_raw_preview_image(path, target_dim=0)
    if im is None:
        return None
    try:
        out = io.BytesIO()
        im.save(out, format="JPEG", quality=90)
        return out.getvalue()
    finally:
        im.close()


def _open_image_for_dim(path: str | Path, max_dim: int = 0) -> Image.Image | None:
    p = Path(path)
    if media.classify(p) == media.KIND_RAW:
        return extract_raw_preview_image(p, target_dim=max_dim)
    try:
        with Image.open(p) as im:
            if max_dim > 0 and p.suffix.lower() in (".jpg", ".jpeg"):
                try:
                    im.draft("RGB", (max_dim * 2, max_dim * 2))
                except Exception:
                    pass
            transposed = ImageOps.exif_transpose(im)
            return transposed.convert("RGB")
    except Exception:
        return None


def open_image_rgb(path: str | Path) -> Image.Image | None:
    """打开任意支持的图像（含 RAW 内嵌预览），自动按 EXIF 方向旋转并转为 RGB。"""
    return _open_image_for_dim(path, max_dim=0)


def _atomic_write(target: Path, data: bytes) -> None:
    atomic_write_bytes(target, data)


def get_cached_jpeg(
    path: str | Path,
    cache_root: str | Path,
    max_dim: int,
    quality: int = 84,
) -> bytes | None:
    """获取或生成指定最大边长的缓存 JPEG 字节。"""
    p = Path(path)
    if not p.is_file():
        return None
    key = _cache_key(p, max_dim, quality)
    cached = Path(cache_root) / key[:2] / f"{key}.jpg"
    if cached.is_file():
        try:
            return cached.read_bytes()
        except OSError:
            pass

    with _singleflight(key):
        if cached.is_file():
            try:
                return cached.read_bytes()
            except OSError:
                pass
        is_thumb = 0 < max_dim <= 640
        if is_thumb:
            _thumb_sem.acquire()
        try:
            im = _open_image_for_dim(p, max_dim=max_dim)
            if im is None:
                return None
            try:
                if max_dim > 0:
                    resample = Image.Resampling.BILINEAR if max_dim <= 480 else Image.Resampling.LANCZOS
                    im.thumbnail((max_dim, max_dim), resample)
                buf = io.BytesIO()
                im.save(buf, format="JPEG", quality=quality, optimize=False)
                data = buf.getvalue()
            finally:
                im.close()
        finally:
            if is_thumb:
                _thumb_sem.release()
        try:
            _atomic_write(cached, data)
        except OSError:
            pass
        return data


def get_full_jpeg(path: str | Path, cache_root: str | Path) -> tuple[bytes | None, str]:
    """获取 100% 原分辨率 JPEG：普通正置 JPG 直接直出原字节，旋转 JPG 或 RAW 自动转正缓存。"""
    p = Path(path)
    if not p.is_file():
        return None, "image/jpeg"
    ext = p.suffix.lower()
    if ext in (".jpg", ".jpeg"):
        info = media.file_exif(p)
        if not info or info.orientation == 1:
            try:
                return p.read_bytes(), "image/jpeg"
            except OSError:
                return None, "image/jpeg"
    data = get_cached_jpeg(p, cache_root, max_dim=0, quality=92)
    return data, "image/jpeg"


def slim_jpeg_bytes(path: str | Path, max_dim: int = 2560, quality: int = 82) -> bytes:
    """轻度瘦身 JPEG 编码：按 EXIF 转正并重置 Orientation=1，保留 EXIF 与 ICC，防反向膨胀。"""
    p = Path(path)
    ext = p.suffix.lower()
    with Image.open(p) as im:
        exif = im.getexif()
        orig_orient = exif.get(0x0112, 1)
        icc_profile = im.info.get("icc_profile")
        transposed = ImageOps.exif_transpose(im)
        exif[0x0112] = 1

        if transposed.mode in ("RGBA", "LA") or (transposed.mode == "P" and "transparency" in transposed.info):
            rgba = transposed.convert("RGBA")
            bg = Image.new("RGB", rgba.size, (255, 255, 255))
            bg.paste(rgba, mask=rgba.split()[3])
            rgb = bg
        else:
            rgb = transposed.convert("RGB")

        resized = False
        if max_dim > 0 and max(rgb.size) > max_dim:
            rgb.thumbnail((max_dim, max_dim), Image.Resampling.LANCZOS)
            resized = True

        save_kw: dict = {
            "format": "JPEG",
            "quality": int(quality),
            "optimize": True,
            "subsampling": "4:2:0",
        }
        if icc_profile:
            save_kw["icc_profile"] = icc_profile
        try:
            exif_bytes = exif.tobytes()
        except Exception:
            exif_bytes = b""

        buf = io.BytesIO()
        if exif_bytes:
            try:
                rgb.save(buf, exif=exif_bytes, **save_kw)
            except Exception:
                buf = io.BytesIO()
                rgb.save(buf, **save_kw)
        else:
            rgb.save(buf, **save_kw)
        out_bytes = buf.getvalue()

    if not resized and ext in (".jpg", ".jpeg") and orig_orient == 1:
        try:
            if len(out_bytes) >= p.stat().st_size:
                return p.read_bytes()
        except OSError:
            pass
    return out_bytes


def sharpness_score(path: str | Path, cache_root: str | Path) -> float:
    """计算本地局部清晰度评分（中心 70% 区域拉普拉斯方差），用于连拍对比参考。"""
    p = Path(path)
    if not p.is_file():
        return 0.0
    key = _cache_key(p, 800, 0, extra="sharp")
    score_file = Path(cache_root) / "scores" / f"{key}.txt"
    if score_file.is_file():
        try:
            return float(score_file.read_text(encoding="utf-8").strip())
        except (OSError, ValueError):
            pass

    im = open_image_rgb(p)
    if im is None:
        return 0.0
    try:
        im.thumbnail((800, 800), Image.Resampling.BILINEAR)
        gray = im.convert("L")
        arr = np.asarray(gray, dtype=np.float32)
    finally:
        im.close()

    h, w = arr.shape
    if h < 12 or w < 12:
        return 0.0
    y0, y1 = int(h * 0.15), int(h * 0.85)
    x0, x1 = int(w * 0.15), int(w * 0.85)
    sub = arr[y0:y1, x0:x1]
    if sub.shape[0] < 4 or sub.shape[1] < 4:
        sub = arr
    lap = (
        4.0 * sub[1:-1, 1:-1]
        - sub[:-2, 1:-1]
        - sub[2:, 1:-1]
        - sub[1:-1, :-2]
        - sub[1:-1, 2:]
    )
    score = round(float(np.var(lap)), 2)
    try:
        score_file.parent.mkdir(parents=True, exist_ok=True)
        score_file.write_text(str(score), encoding="utf-8")
    except OSError:
        pass
    return score


def roi_sharpness_score(path: str | Path, roi: tuple[float, float, float, float]) -> float:
    """在 1:1 原始像素上对指定归一化区域 (x0, y0, x1, y1) 计算局部锐度分（不缩图）。"""
    p = Path(path)
    if not p.is_file():
        return 0.0
    im = open_image_rgb(p)
    if im is None:
        return 0.0
    try:
        w, h = im.size
        x0, y0, x1, y1 = roi
        x0 = max(0.0, min(0.99, float(x0)))
        y0 = max(0.0, min(0.99, float(y0)))
        x1 = max(x0 + 0.01, min(1.0, float(x1)))
        y1 = max(y0 + 0.01, min(1.0, float(y1)))
        px0, py0 = int(round(x0 * w)), int(round(y0 * h))
        px1, py1 = int(round(x1 * w)), int(round(y1 * h))
        # 若区域过大则取中心 1200x1200 的 1:1 原像素，既保持原分辨率又秒算
        if px1 - px0 > 1200:
            cx = (px0 + px1) // 2
            px0, px1 = cx - 600, cx + 600
        if py1 - py0 > 1200:
            cy = (py0 + py1) // 2
            py0, py1 = cy - 600, cy + 600
        if px1 - px0 < 8 or py1 - py0 < 8:
            return 0.0
        cropped = im.crop((px0, py0, px1, py1)).convert("L")
        arr = np.asarray(cropped, dtype=np.float32)
    finally:
        im.close()

    lap = (
        4.0 * arr[1:-1, 1:-1]
        - arr[:-2, 1:-1]
        - arr[2:, 1:-1]
        - arr[1:-1, :-2]
        - arr[1:-1, 2:]
    )
    return round(float(np.var(lap)), 2)


def _exposure_seconds(text: str) -> float:
    t = (text or "").strip().lower().rstrip("s")
    if not t:
        return 0.0
    try:
        if "/" in t:
            a, b = t.split("/", 1)
            return float(a) / float(b) if float(b) else 0.0
        return float(t)
    except ValueError:
        return 0.0


def _build_edit_advice(
    mean_luma: float,
    p05: float,
    p95: float,
    clip_high: float,
    clip_low: float,
    rgb_mean: tuple[float, float, float],
    exif=None,
) -> tuple[str, list[str]]:
    iso = getattr(exif, "iso", 0) if exif else 0
    exp_sec = _exposure_seconds(getattr(exif, "exposure", "") if exif else "")
    is_night = (iso >= 1600) or (exp_sec >= 0.8) or (clip_low > 28.0 and p95 < 185.0 and mean_luma < 58.0)

    tips: list[str] = []
    tone_tag = "曝光均衡"

    if clip_high >= 2.5:
        tone_tag = "高光有溢出"
        tips.append(f"高光溢出 {clip_high:.1f}%，建议进 LR 后 高光 -45 ~ -70 拉回亮部细节")
    elif p95 >= 242 and clip_high < 2.5:
        tips.append("亮部接近顶边，可微调 高光 -15 ~ -30 保留高光层次")

    if is_night:
        if tone_tag == "曝光均衡":
            tone_tag = "夜景 / 低光"
        tips.append("识别为夜景/低光场景：避免大拉阴影产生彩色噪点，建议优先做降噪并适度压高光/保氛围")
    else:
        if mean_luma < 72:
            tone_tag = "整体偏暗" if tone_tag == "曝光均衡" else tone_tag
            tips.append("画面整体偏暗，建议 LR 曝光 +0.3 ~ +0.7 EV、阴影 +25 ~ +45")
        elif clip_low >= 8.0:
            if tone_tag == "曝光均衡":
                tone_tag = "暗部偏死黑"
            tips.append(f"暗部死黑 {clip_low:.1f}%，可尝试 阴影 +25 ~ +40、黑色色阶 +10 找回暗部细节")
        elif mean_luma > 185:
            tone_tag = "整体偏亮" if tone_tag == "曝光均衡" else tone_tag
            tips.append("画面整体偏亮，可 曝光 -0.3 ~ -0.6 EV 增强厚重感与色彩饱和")

        if (p95 - p05) < 125 and mean_luma >= 65:
            if tone_tag == "曝光均衡":
                tone_tag = "反差偏平"
            tips.append("直方图集中在中间偏平，建议 对比度 +15 ~ +25 或用去朦胧/黑白场拉开层次")

    r_m, g_m, b_m = rgb_mean
    if max(abs(r_m - g_m), abs(b_m - g_m)) > 6 and not is_night:
        if b_m - r_m > 18:
            tips.append("画面略偏冷（偏蓝），若非刻意风格可 色温向右微暖 (+200~+400K)")
        elif r_m - b_m > 24:
            tips.append("画面略偏暖（偏黄），可按需要 色温向左微冷 (-200~-400K)")

    if not tips:
        tips.append("直方图分布均衡，亮暗过渡完整，进 LR 后按个人审美微调色彩与反差即可。")
    return tone_tag, tips[:4]


def image_histogram(path: str | Path, cache_root: str | Path, exif=None) -> dict | None:
    """计算 64-bin RGB + 亮度直方图、高光/暗部溢出比例及后期修图参考建议。"""
    p = Path(path)
    data = get_cached_jpeg(p, cache_root, max_dim=640, quality=80)
    if not data:
        return None
    try:
        with Image.open(io.BytesIO(data)) as im:
            arr = np.asarray(im.convert("RGB"), dtype=np.uint8)
    except Exception:
        return None

    bins = 64
    r_hist, _ = np.histogram(arr[:, :, 0], bins=bins, range=(0, 256))
    g_hist, _ = np.histogram(arr[:, :, 1], bins=bins, range=(0, 256))
    b_hist, _ = np.histogram(arr[:, :, 2], bins=bins, range=(0, 256))
    luma = (
        0.299 * arr[:, :, 0].astype(np.float32)
        + 0.587 * arr[:, :, 1].astype(np.float32)
        + 0.114 * arr[:, :, 2].astype(np.float32)
    )
    l_hist, _ = np.histogram(luma, bins=bins, range=(0, 256))

    peak = max(int(r_hist.max()), int(g_hist.max()), int(b_hist.max()), int(l_hist.max()), 1)

    def norm_bins(h: np.ndarray) -> list[float]:
        return [round(float(v) * 100.0 / peak, 1) for v in h]

    total = max(arr.shape[0] * arr.shape[1], 1)
    clip_high = float(np.sum(np.max(arr, axis=2) >= 253)) * 100.0 / total
    clip_low = float(np.sum(np.min(arr, axis=2) <= 2)) * 100.0 / total
    mean_luma = float(np.mean(luma))
    p05 = float(np.percentile(luma, 5))
    p95 = float(np.percentile(luma, 95))
    rgb_mean = (
        float(np.mean(arr[:, :, 0])),
        float(np.mean(arr[:, :, 1])),
        float(np.mean(arr[:, :, 2])),
    )
    tone_tag, tips = _build_edit_advice(mean_luma, p05, p95, clip_high, clip_low, rgb_mean, exif=exif)

    return {
        "r": norm_bins(r_hist),
        "g": norm_bins(g_hist),
        "b": norm_bins(b_hist),
        "luma": norm_bins(l_hist),
        "clip_high_pct": round(clip_high, 2),
        "clip_low_pct": round(clip_low, 2),
        "mean_luma": round(mean_luma, 1),
        "tone_tag": tone_tag,
        "tips": tips,
    }


def cache_stats(cache_root: str | Path) -> dict:
    root = Path(cache_root)
    files = 0
    total = 0
    if root.is_dir():
        for dp, _dns, fns in os.walk(root):
            for fn in fns:
                try:
                    total += os.path.getsize(os.path.join(dp, fn))
                    files += 1
                except OSError:
                    pass
    return {
        "files": files,
        "bytes": total,
        "human": media.human_size(total),
        "limit_mb": DEFAULT_CACHE_LIMIT_BYTES // (1024 * 1024),
    }


def clear_cache(cache_root: str | Path) -> dict:
    root = Path(cache_root)
    before = cache_stats(root)
    if root.is_dir():
        for child in list(root.iterdir()):
            try:
                if child.is_dir():
                    shutil.rmtree(child, ignore_errors=True)
                else:
                    child.unlink(missing_ok=True)
            except OSError:
                pass
    return {
        "deleted_files": before["files"],
        "bytes_freed": before["bytes"],
        "bytes_freed_human": before["human"],
    }


def prune_cache_if_needed(cache_root: str | Path, max_bytes: int = DEFAULT_CACHE_LIMIT_BYTES) -> int:
    root = Path(cache_root)
    if not root.is_dir():
        return 0
    entries: list[tuple[float, int, str]] = []
    total = 0
    for dp, _dns, fns in os.walk(root):
        for fn in fns:
            fp = os.path.join(dp, fn)
            try:
                st = os.stat(fp)
                total += st.st_size
                entries.append((st.st_mtime, st.st_size, fp))
            except OSError:
                pass
    if total <= max_bytes:
        return 0
    target = int(max_bytes * 0.8)
    entries.sort(key=lambda x: x[0])
    deleted = 0
    for _mtime, size, fp in entries:
        if total <= target:
            break
        try:
            os.unlink(fp)
            total -= size
            deleted += 1
        except OSError:
            pass
    return deleted
