"""图库工作台与三分类选片引擎（照片管家 2.0 核心业务层）。

一个拍摄批次对应 `原片\\<年份>\\<批次名>` 下的目录；
选片标记实时保存在 `.photo-butler\\cull_marks\\<batch_id>.json` 中，
标记过程不修改硬盘上的任何照片；点击“完成并结算”后一次性完成：
  - pick（精修）：硬链接 JPG+RAW 到 `精选\\<批次名>`，可选写 .xmp 5星标记
  - jpg（只留JPG）：把对应 RAW 移入回收站，保留原片 JPG
  - trash（废片）：把 JPG+RAW 一起移入回收站
  - 未标：原封不动
"""

from __future__ import annotations

import base64
import concurrent.futures
import csv
import hashlib
import json
import os
import shutil
from datetime import datetime
from pathlib import Path

from . import imaging, media, memories, xmp
from .config import library_dirs
from .fsutils import atomic_write_json, is_year_dir, link_or_copy, strip_export_suffix
from .ledger import Ledger, auto_backup_meta, cache_dir, cull_marks_dir, has_split_ledger, ledger_for, norm, report_dir
from .recycle import recycle_paths

EXPORT_IMAGE_EXTS = frozenset({".jpg", ".jpeg", ".png", ".tif", ".tiff", ".bmp", ".webp"})
VALID_MARKS = frozenset({"pick", "jpg", "trash"})


def encode_batch_id(rel_path: str) -> str:
    norm_rel = rel_path.replace("\\", "/").strip("/")
    return base64.urlsafe_b64encode(norm_rel.encode("utf-8")).decode("ascii").rstrip("=")


def decode_batch_id(batch_id: str) -> str:
    pad = "=" * (-len(batch_id) % 4)
    return base64.urlsafe_b64decode((batch_id + pad).encode("ascii")).decode("utf-8")


def resolve_batch_dir(library_root: str | Path, batch_id: str) -> tuple[Path, str]:
    dirs = library_dirs(library_root)
    originals = dirs["originals"].resolve()
    try:
        rel = decode_batch_id(batch_id)
    except Exception as exc:
        raise ValueError("无效的批次 ID") from exc
    target = (originals / rel).resolve()
    if target == originals or not target.is_relative_to(originals):
        raise ValueError("非法的批次路径")
    if not target.is_dir():
        raise FileNotFoundError(f"批次目录不存在：{target}")
    return target, rel.replace("\\", "/")


_is_year_dir = is_year_dir
_strip_export_suffix = strip_export_suffix
_link_or_copy = link_or_copy


def _discover_batch_dirs(originals_dir: Path) -> list[tuple[Path, str, str]]:
    """返回 [(目录Path, 相对原片的rel_path, year)]。"""
    if not originals_dir.is_dir():
        return []
    found: list[tuple[Path, str, str]] = []
    try:
        top_entries = sorted(originals_dir.iterdir(), key=lambda p: p.name.lower())
    except OSError:
        return []

    for entry in top_entries:
        if not entry.is_dir() or entry.name.startswith(".") or entry.name in media.SKIP_DIRS:
            continue
        if _is_year_dir(entry.name):
            try:
                children = sorted(entry.iterdir(), key=lambda p: p.name.lower())
            except OSError:
                continue
            for sub in children:
                if not sub.is_dir() or sub.name.startswith(".") or sub.name in media.SKIP_DIRS:
                    continue
                found.append((sub, f"{entry.name}/{sub.name}", entry.name))
        else:
            found.append((entry, entry.name, ""))
    return found


def _export_stems(exports_dir: Path) -> set[str]:
    stems: set[str] = set()
    if not exports_dir.is_dir():
        return stems
    for _dirpath, dirnames, filenames in os.walk(exports_dir):
        dirnames[:] = [d for d in dirnames if not d.startswith(".") and d not in media.SKIP_DIRS]
        for fname in filenames:
            ext = os.path.splitext(fname)[1].lower()
            if ext in EXPORT_IMAGE_EXTS:
                stem = os.path.splitext(fname)[0].lower()
                stems.add(stem)
                stems.add(_strip_export_suffix(stem))
    return stems


def _load_marks_file(library_root: str | Path, batch_id: str) -> dict:
    path = cull_marks_dir(library_root) / f"{batch_id}.json"
    if not path.is_file():
        return {"marks": {}, "viewed": [], "last_index": 0, "updated_at": ""}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            marks = {
                str(k): str(v)
                for k, v in (data.get("marks") or {}).items()
                if v in VALID_MARKS
            }
            viewed = list(dict.fromkeys(str(k) for k in (data.get("viewed") or []) if k))
            return {
                "marks": marks,
                "viewed": viewed,
                "last_index": int(data.get("last_index") or 0),
                "updated_at": str(data.get("updated_at") or ""),
            }
    except (OSError, ValueError, TypeError):
        pass
    return {"marks": {}, "viewed": [], "last_index": 0, "updated_at": ""}


def _save_marks_file(library_root: str | Path, batch_id: str, data: dict) -> None:
    path = cull_marks_dir(library_root) / f"{batch_id}.json"
    if not data.get("marks") and not data.get("viewed"):
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass
        return
    atomic_write_json(path, data)


def _scan_batch_files(batch_dir: Path) -> list[Path]:
    files: list[Path] = []
    for p in media.walk_media(batch_dir, recursive=True):
        if p.parent.name.lower() == "output" and p.parent != batch_dir:
            continue
        files.append(p)
    return files


def _picked_stems_in_dir(picked_dir: Path) -> set[str]:
    stems: set[str] = set()
    if not picked_dir.is_dir():
        return stems
    try:
        for p in picked_dir.iterdir():
            if p.is_file() and media.classify(p) in (media.KIND_KEEPER, media.KIND_RAW):
                stems.add(p.stem.lower())
    except OSError:
        pass
    return stems


def list_batches(library_root: str | Path) -> list[dict]:
    """扫描 `原片/` 下全部拍摄批次，汇总文件数、占用空间、选片进度、精选与成片状态。"""
    dirs = library_dirs(library_root)
    originals = dirs["originals"]
    picked_root = dirs["picked"]
    export_stems = _export_stems(dirs["exports"])

    # 从台账取已精选 RAW 路径，用于识别历史名称不一致的精选批次（如旧目录迁移改名后的批次）
    picked_raw_set: set[str] = set()
    try:
        lg = ledger_for(library_root)
        try:
            picked_raw_set = lg.picked_paths()
        finally:
            lg.close()
    except Exception:
        picked_raw_set = set()

    batches: list[dict] = []
    for batch_dir, rel_path, year in _discover_batch_dirs(originals):
        batch_id = encode_batch_id(rel_path)
        files = _scan_batch_files(batch_dir)

        raw_count = 0
        jpg_count = 0
        video_count = 0
        total_bytes = 0
        first_jpg = ""
        first_raw = ""
        shot_stems: set[str] = set()
        raw_stems: set[str] = set()
        jpg_stems: set[str] = set()
        ledger_picked_stems: set[str] = set()

        for p in files:
            kind = media.classify(p)
            if kind == media.KIND_SIDECAR:
                continue
            try:
                total_bytes += p.stat().st_size
            except OSError:
                pass
            stem = p.stem.lower()
            if kind == media.KIND_RAW:
                raw_count += 1
                raw_stems.add(stem)
                shot_stems.add(stem)
                if not first_raw:
                    first_raw = str(p)
                if norm(p) in picked_raw_set:
                    ledger_picked_stems.add(stem)
            elif kind == media.KIND_KEEPER:
                jpg_count += 1
                jpg_stems.add(stem)
                shot_stems.add(stem)
                if not first_jpg:
                    first_jpg = str(p)
            elif kind == media.KIND_VIDEO:
                video_count += 1

        shot_count = len(shot_stems)
        pair_count = len(raw_stems & jpg_stems)
        cover_path = first_jpg or first_raw

        picked_dir = picked_root / batch_dir.name
        picked_dir_stems = _picked_stems_in_dir(picked_dir) if picked_dir.is_dir() else set()
        effective_picked_stems = picked_dir_stems or ledger_picked_stems
        picked_count = len(effective_picked_stems)
        exported_count = len(effective_picked_stems & export_stems) if effective_picked_stems else 0

        marks_data = _load_marks_file(library_root, batch_id)
        marks = marks_data["marks"]
        pick_m = sum(1 for v in marks.values() if v == "pick")
        jpg_m = sum(1 for v in marks.values() if v == "jpg")
        trash_m = sum(1 for v in marks.values() if v == "trash")
        total_marked = pick_m + jpg_m + trash_m

        if raw_count + jpg_count + video_count == 0:
            status = "empty"
            status_label = "空文件夹"
            primary_action = "delete_empty"
            primary_label = "删除空目录"
        elif total_marked > 0:
            status = "culling"
            status_label = f"选片中 ({total_marked}/{shot_count})"
            primary_action = "cull"
            primary_label = "继续选片"
        elif picked_count > 0:
            status = "picked"
            if exported_count >= picked_count:
                status_label = f"已出片 {exported_count}/{picked_count}"
            elif exported_count > 0:
                status_label = f"修图中 {exported_count}/{picked_count}"
            else:
                status_label = f"待修图 ({picked_count}张精选)"
            primary_action = "open_picked" if picked_dir.is_dir() else "cull"
            primary_label = "打开精选去修图" if picked_dir.is_dir() else "查看选片"
        elif raw_count == 0 and jpg_count > 0:
            status = "jpg_only"
            status_label = "仅 JPG 归档"
            primary_action = "cull"
            primary_label = "浏览 / 挑选"
        else:
            status = "new"
            status_label = "未选片"
            primary_action = "cull"
            primary_label = "开始选片"

        mem_dir = dirs["memories"] / rel_path
        mem_count = sum(1 for p in mem_dir.iterdir() if p.is_file() and p.suffix.lower() in memories.MEM_IMAGE_EXTS) if mem_dir.is_dir() else 0
        mem_zip_count = 0
        if mem_dir.parent.is_dir():
            for zp in mem_dir.parent.glob(f"{batch_dir.name}*.zip"):
                m = memories._ZIP_TS_RE.match(zp.stem)
                if (m.group(1) if m else zp.stem) == batch_dir.name:
                    mem_zip_count += 1

        batches.append({
            "id": batch_id,
            "rel_path": rel_path,
            "name": batch_dir.name,
            "year": year,
            "path": str(batch_dir),
            "raw_count": raw_count,
            "jpg_count": jpg_count,
            "video_count": video_count,
            "shot_count": shot_count,
            "pair_count": pair_count,
            "total_bytes": total_bytes,
            "total_human": media.human_size(total_bytes),
            "cover_path": cover_path,
            "picked_dir": str(picked_dir) if picked_dir.is_dir() else "",
            "picked_count": picked_count,
            "exported_count": exported_count,
            "memory_id": batch_id,
            "memory_dir": str(mem_dir) if mem_dir.is_dir() else "",
            "memory_count": mem_count,
            "memory_zip_count": mem_zip_count,
            "marks": {
                "pick": pick_m,
                "jpg": jpg_m,
                "trash": trash_m,
                "total": total_marked,
                "last_index": marks_data["last_index"],
            },
            "status": status,
            "status_label": status_label,
            "primary_action": primary_action,
            "primary_label": primary_label,
        })

    batches.sort(key=lambda b: b["name"].lower(), reverse=True)
    return batches


def _shot_key(batch_dir: Path, parent: Path, stem: str) -> str:
    rel_parent = ""
    try:
        rp = parent.relative_to(batch_dir)
        if str(rp) != ".":
            rel_parent = str(rp).replace("\\", "/") + "/"
    except ValueError:
        pass
    return f"{rel_parent}{stem.lower()}"


def _parse_ev(text: str) -> float | None:
    t = (text or "").strip().upper().replace("EV", "").strip()
    if not t:
        return None
    try:
        return float(t)
    except ValueError:
        return None


def _parse_exposure_sec(text: str) -> float | None:
    t = (text or "").strip().lower().rstrip("s").strip()
    if not t:
        return None
    try:
        if "/" in t:
            num, den = t.split("/", 1)
            d = float(den)
            return float(num) / d if d > 0 else None
        val = float(t)
        return val if val > 0 else None
    except ValueError:
        return None


def _detect_bracket_group(group_shots: list[dict]) -> tuple[bool, str]:
    """根据 EXIF 焦距/光圈一致性 + EV 或快门阶梯变化，识别包围曝光 (AEB/HDR) 连拍组。"""
    if not (2 <= len(group_shots) <= 9):
        return False, ""
    focals = {s["exif"].get("focal") for s in group_shots if s["exif"].get("focal")}
    fnums = {s["exif"].get("fnumber") for s in group_shots if s["exif"].get("fnumber")}
    if len(focals) > 1 or len(fnums) > 1:
        return False, ""

    evs = [_parse_ev(s["exif"].get("exposure_bias", "")) for s in group_shots]
    valid_evs = [v for v in evs if v is not None]
    if len(valid_evs) == len(group_shots) and len({round(v, 2) for v in valid_evs}) >= 2:
        if (max(valid_evs) - min(valid_evs)) >= 0.3:
            return True, "包围曝光 (HDR)"

    isos = {int(s["exif"].get("iso") or 0) for s in group_shots if s["exif"].get("iso")}
    exps = [_parse_exposure_sec(s["exif"].get("exposure", "")) for s in group_shots]
    valid_exps = [v for v in exps if v is not None and v > 0]
    if len(isos) <= 1 and len(valid_exps) == len(group_shots):
        if len({round(v, 6) for v in valid_exps}) >= 2 and (max(valid_exps) / min(valid_exps)) >= 1.8:
            return True, "包围曝光 (HDR)"
    return False, ""


def _scan_batch_entries(
    batch_dir: Path,
) -> tuple[dict[tuple[str, str], dict], dict[tuple[str, str], Path]]:
    """单次 os.scandir 递归扫描批次目录，同时构建照片分组与 .xmp 侧车映射。"""
    grouped: dict[tuple[str, str], dict] = {}
    xmp_map: dict[tuple[str, str], Path] = {}
    if not batch_dir.is_dir():
        return grouped, xmp_map

    stack: list[Path] = [batch_dir]
    while stack:
        cur = stack.pop()
        try:
            with os.scandir(cur) as it:
                entries = sorted(it, key=lambda e: e.name)
        except OSError:
            continue
        dir_key = os.path.normcase(str(cur))
        subdirs: list[Path] = []
        for entry in entries:
            name = entry.name
            try:
                is_dir = entry.is_dir(follow_symlinks=False)
            except OSError:
                continue
            if is_dir:
                if name.startswith(".") or name in media.SKIP_DIRS:
                    continue
                if name.lower() == "output" and cur != batch_dir:
                    continue
                subdirs.append(Path(entry.path))
                continue

            stem, ext = os.path.splitext(name)
            ext_low = ext.lower()
            stem_low = stem.lower()
            if ext_low == ".xmp":
                xmp_map.setdefault((dir_key, stem_low), Path(entry.path))
                continue

            p = Path(entry.path)
            kind = media.classify(p)
            if kind not in (media.KIND_KEEPER, media.KIND_RAW):
                continue
            try:
                st = entry.stat(follow_symlinks=False)
                size = st.st_size
                mtime_ns = st.st_mtime_ns
            except OSError:
                st = None
                size = 0
                mtime_ns = 0

            gkey = (dir_key, stem_low)
            rec = grouped.get(gkey)
            if rec is None:
                rec = {
                    "key": _shot_key(batch_dir, cur, stem),
                    "dir_key": dir_key,
                    "stem": stem,
                    "stem_low": stem_low,
                    "jpg": None,
                    "raw": None,
                    "jpg_size": 0,
                    "raw_size": 0,
                    "jpg_mtime_ns": 0,
                    "raw_mtime_ns": 0,
                    "jpg_stat": None,
                    "raw_stat": None,
                }
                grouped[gkey] = rec
            if kind == media.KIND_KEEPER:
                if rec["jpg"] is None:
                    rec["jpg"] = p
                    rec["jpg_size"] = size
                    rec["jpg_mtime_ns"] = mtime_ns
                    rec["jpg_stat"] = st
            else:
                if rec["raw"] is None:
                    rec["raw"] = p
                    rec["raw_size"] = size
                    rec["raw_mtime_ns"] = mtime_ns
                    rec["raw_stat"] = st
        for sub in reversed(subdirs):
            stack.append(sub)
    return grouped, xmp_map


def _batch_exif_cache_path(library_root: str | Path, batch_dir: Path) -> Path:
    digest = hashlib.sha1(os.path.normcase(str(batch_dir.resolve())).encode("utf-8")).hexdigest()[:20]
    return cache_dir(library_root) / "exif_batches" / f"{digest}.json"


def _load_batch_exif_cache(cache_path: Path) -> dict[str, dict]:
    if not cache_path.is_file():
        return {}
    try:
        raw = json.loads(cache_path.read_text(encoding="utf-8"))
        if isinstance(raw, dict) and raw.get("v") == 1 and isinstance(raw.get("entries"), dict):
            return raw["entries"]
    except (OSError, ValueError, TypeError):
        pass
    return {}


def _save_batch_exif_cache(cache_path: Path, entries: dict[str, dict]) -> None:
    try:
        atomic_write_json(cache_path, {"v": 1, "entries": entries})
    except OSError:
        pass


def _empty_exif_dict() -> dict:
    return {
        "camera": "",
        "lens": "",
        "focal": "",
        "focal35": "",
        "focal_display": "",
        "fnumber": "",
        "exposure": "",
        "iso": 0,
        "exposure_program": "",
        "metering_mode": "",
        "exposure_bias": "",
        "white_balance": "",
        "flash": "",
        "width": 0,
        "height": 0,
        "orientation": 1,
    }


def _exif_to_shot_dict(info) -> dict:
    if not info:
        return _empty_exif_dict()
    return {
        "camera": info.camera,
        "lens": info.lens,
        "focal": info.focal or info.focal35,
        "focal35": info.focal35,
        "focal_display": info.focal_display,
        "fnumber": info.fnumber,
        "exposure": info.exposure,
        "iso": info.iso,
        "exposure_program": info.exposure_program,
        "metering_mode": info.metering_mode,
        "exposure_bias": info.exposure_bias,
        "white_balance": info.white_balance,
        "flash": info.flash,
        "width": info.width,
        "height": info.height,
        "orientation": info.orientation,
    }


def _shot_sig(rec: dict) -> list:
    jpg: Path | None = rec["jpg"]
    raw: Path | None = rec["raw"]
    primary = jpg or raw
    prim_size = rec["jpg_size"] if jpg else rec["raw_size"]
    prim_mtime = rec["jpg_mtime_ns"] if jpg else rec["raw_mtime_ns"]
    return [
        os.path.normcase(str(primary)) if primary else "",
        int(prim_size),
        int(prim_mtime),
        os.path.normcase(str(raw)) if raw else "",
        int(rec["raw_size"]) if raw else 0,
        int(rec["raw_mtime_ns"]) if raw else 0,
    ]


def _resolve_shot_meta(rec: dict) -> tuple[str, list, float, str, str, dict]:
    jpg: Path | None = rec["jpg"]
    raw: Path | None = rec["raw"]
    primary = jpg or raw
    prim_stat = rec["jpg_stat"] if jpg else rec["raw_stat"]
    item = media.make_item(primary, with_exif=True, stat_res=prim_stat) if primary else None
    info = item.exif if item else None
    if (not info or not info.dt) and raw and jpg:
        raw_info = media.file_exif(
            raw,
            size=rec["raw_size"] if rec["raw_stat"] is not None else None,
            mtime_ns=rec["raw_mtime_ns"] if rec["raw_stat"] is not None else None,
        )
        if raw_info and raw_info.dt:
            info = raw_info
    taken = (info.dt if info and info.dt else None) or (item.taken if item else datetime.now())
    return (
        rec["key"],
        _shot_sig(rec),
        taken.timestamp(),
        taken.strftime("%Y-%m-%d %H:%M:%S"),
        taken.strftime("%H:%M:%S"),
        _exif_to_shot_dict(info),
    )


def _build_shots(
    library_root: str | Path,
    batch_dir: Path,
    burst_gap_sec: float = 2.5,
    scene_gap_min: float = 30.0,
) -> tuple[list[dict], list[dict]]:
    dirs = library_dirs(library_root)
    picked_dir = dirs["picked"] / batch_dir.name
    picked_stems = _picked_stems_in_dir(picked_dir)
    export_stems = _export_stems(dirs["exports"])

    grouped, xmp_map = _scan_batch_entries(batch_dir)
    recs = [r for r in grouped.values() if (r["jpg"] or r["raw"]) is not None]

    cache_path = _batch_exif_cache_path(library_root, batch_dir)
    cached_entries = _load_batch_exif_cache(cache_path)
    meta_by_key: dict[str, tuple[list, float, str, str, dict]] = {}
    misses: list[dict] = []

    for rec in recs:
        sig = _shot_sig(rec)
        cached = cached_entries.get(rec["key"])
        if (
            isinstance(cached, dict)
            and cached.get("sig") == sig
            and isinstance(cached.get("exif"), dict)
            and isinstance(cached.get("taken_ts"), (int, float))
        ):
            meta_by_key[rec["key"]] = (
                sig,
                float(cached["taken_ts"]),
                str(cached.get("taken_iso") or ""),
                str(cached.get("taken_time") or ""),
                cached["exif"],
            )
        else:
            misses.append(rec)

    if misses:
        if len(misses) >= 8:
            workers = min(8, max(2, os.cpu_count() or 4))
            with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
                resolved = list(pool.map(_resolve_shot_meta, misses))
        else:
            resolved = [_resolve_shot_meta(r) for r in misses]
        for key, sig, t_ts, t_iso, t_time, exif_dict in resolved:
            meta_by_key[key] = (sig, t_ts, t_iso, t_time, exif_dict)

    active_keys = {r["key"] for r in recs}
    if misses or set(cached_entries.keys()) != active_keys:
        next_cache = {
            key: {
                "sig": meta_by_key[key][0],
                "taken_ts": meta_by_key[key][1],
                "taken_iso": meta_by_key[key][2],
                "taken_time": meta_by_key[key][3],
                "exif": meta_by_key[key][4],
            }
            for key in active_keys
            if key in meta_by_key
        }
        _save_batch_exif_cache(cache_path, next_cache)

    shots: list[dict] = []
    for rec in recs:
        jpg: Path | None = rec["jpg"]
        raw: Path | None = rec["raw"]
        stem_low = rec["stem_low"]
        _sig, taken_ts, taken_iso, taken_time, exif_dict = meta_by_key[rec["key"]]
        sidecar = xmp_map.get((rec["dir_key"], stem_low))
        xmp_meta = xmp.read_xmp_file(sidecar) if sidecar is not None else None
        shots.append({
            "key": rec["key"],
            "stem": rec["stem"],
            "jpg_path": str(jpg) if jpg else "",
            "raw_path": str(raw) if raw else "",
            "preview_path": str(jpg or raw),
            "jpg_size": rec["jpg_size"],
            "raw_size": rec["raw_size"],
            "total_size": rec["jpg_size"] + rec["raw_size"],
            "taken_ts": taken_ts,
            "taken_iso": taken_iso,
            "taken_time": taken_time,
            "in_picked": stem_low in picked_stems,
            "in_exports": stem_low in export_stems,
            "xmp_rating": xmp_meta["rating"] if xmp_meta else None,
            "xmp_label": xmp_meta["label"] if xmp_meta else "",
            "xmp_suggested_mark": xmp.suggest_mark_from_xmp(xmp_meta) or "",
            "is_bracket": False,
            "bracket_reason": "",
            "scene_id": 1,
            "exif": exif_dict,
        })

    shots.sort(key=lambda s: (s["taken_ts"], s["stem"].lower()))

    # 连续时间差 <= burst_gap_sec 且不少于 2 张的识别为连拍组
    gap = max(0.0, float(burst_gap_sec))
    burst_id = 0
    i = 0
    while i < len(shots):
        j = i + 1
        while j < len(shots) and (shots[j]["taken_ts"] - shots[j - 1]["taken_ts"]) <= gap:
            j += 1
        if j - i >= 2:
            burst_id += 1
            size = j - i
            group_slice = shots[i:j]
            is_bracket, bracket_reason = _detect_bracket_group(group_slice)
            for k in range(i, j):
                shots[k]["burst_id"] = burst_id
                shots[k]["burst_index"] = k - i + 1
                shots[k]["burst_size"] = size
                shots[k]["is_bracket"] = is_bracket
                shots[k]["bracket_reason"] = bracket_reason
        else:
            shots[i]["burst_id"] = 0
            shots[i]["burst_index"] = 0
            shots[i]["burst_size"] = 0
        i = j

    # 按时间间隔自动划分场景分段（如间隔 > scene_gap_min 分钟切新场景）
    scenes: list[dict] = []
    if shots:
        gap_sec = max(0.0, float(scene_gap_min)) * 60.0
        cur_id = 1
        cur_keys = [shots[0]["key"]]
        start_idx = 0
        shots[0]["scene_id"] = cur_id
        for idx in range(1, len(shots)):
            if gap_sec > 0 and (shots[idx]["taken_ts"] - shots[idx - 1]["taken_ts"]) > gap_sec:
                scenes.append({
                    "id": cur_id,
                    "start_time": shots[start_idx]["taken_time"][:5],
                    "end_time": shots[idx - 1]["taken_time"][:5],
                    "count": len(cur_keys),
                    "first_key": cur_keys[0],
                    "keys": cur_keys,
                })
                cur_id += 1
                start_idx = idx
                cur_keys = []
            shots[idx]["scene_id"] = cur_id
            cur_keys.append(shots[idx]["key"])
        scenes.append({
            "id": cur_id,
            "start_time": shots[start_idx]["taken_time"][:5],
            "end_time": shots[-1]["taken_time"][:5],
            "count": len(cur_keys),
            "first_key": cur_keys[0],
            "keys": cur_keys,
        })
    return shots, scenes


def get_batch_photos(
    library_root: str | Path,
    batch_id: str,
    burst_gap_sec: float = 2.5,
    scene_gap_min: float = 30.0,
) -> dict:
    batch_dir, rel_path = resolve_batch_dir(library_root, batch_id)
    shots, scenes = _build_shots(
        library_root,
        batch_dir,
        burst_gap_sec=burst_gap_sec,
        scene_gap_min=scene_gap_min,
    )
    marks_data = _load_marks_file(library_root, batch_id)
    marks = marks_data["marks"]
    viewed_set = set(marks_data.get("viewed") or [])
    for s in shots:
        s["mark"] = marks.get(s["key"], "")
        s["viewed"] = s["key"] in viewed_set
    xmp_count = sum(1 for s in shots if s.get("xmp_suggested_mark"))
    return {
        "batch_id": batch_id,
        "name": batch_dir.name,
        "rel_path": rel_path,
        "path": str(batch_dir),
        "picked_dir": str(library_dirs(library_root)["picked"] / batch_dir.name),
        "last_index": min(max(0, marks_data["last_index"]), max(0, len(shots) - 1)),
        "viewed_count": sum(1 for s in shots if s["viewed"]),
        "xmp_available_count": xmp_count,
        "scenes": scenes,
        "shots": shots,
    }


def _sync_shot_xmp_rating(shot: dict, picked_dir: Path, rating: int, overwrite_existing: bool = True) -> tuple[bool, Path | None]:
    """无损写入单张照片的 .xmp 星级，并同步已有精选副本与同组侧车。"""
    raw_str = shot.get("raw_path") or ""
    jpg_str = shot.get("jpg_path") or ""
    primary_str = raw_str or jpg_str
    if not primary_str:
        return False, None
    primary = Path(primary_str)
    if not primary.is_file():
        return False, None

    changed = _write_xmp_rating(primary, rating, overwrite_rating=overwrite_existing)
    if raw_str and jpg_str:
        jpg_sidecar = xmp.find_xmp_sidecar(jpg_str)
        if jpg_sidecar is not None:
            _write_xmp_rating(jpg_str, rating, overwrite_rating=overwrite_existing)
    if picked_dir.is_dir():
        picked_target = picked_dir / primary.name
        if picked_target.is_file():
            _write_xmp_rating(picked_target, rating, overwrite_rating=overwrite_existing)
    return changed, xmp.find_xmp_sidecar(primary) or primary.with_suffix(".xmp")


def set_shot_xmp_rating(
    library_root: str | Path,
    batch_id: str,
    key: str,
    rating: int,
) -> dict:
    """实时设置单张照片的 XMP 星级（0~5 星），无损保留既有 LR 调色参数。"""
    if isinstance(rating, bool) or not isinstance(rating, int) or not (0 <= rating <= 5):
        raise ValueError("星级必须为 0 到 5 的整数")
    batch = get_batch_photos(library_root, batch_id)
    shot = next((s for s in batch["shots"] if s["key"] == key), None)
    if shot is None:
        raise ValueError("找不到对应的照片记录")
    picked_dir = Path(batch["picked_dir"])
    _sync_shot_xmp_rating(shot, picked_dir, rating, overwrite_existing=True)
    primary_str = shot.get("raw_path") or shot.get("jpg_path")
    meta = xmp.read_xmp_meta(primary_str) if primary_str else None
    sidecar = xmp.find_xmp_sidecar(primary_str) if primary_str else None
    return {
        "key": key,
        "xmp_rating": rating,
        "xmp_label": (meta or {}).get("label", ""),
        "xmp_suggested_mark": xmp.suggest_mark_from_xmp(meta) or "",
        "xmp_path": str(sidecar) if sidecar else "",
    }


def export_xmp_from_marks(
    library_root: str | Path,
    batch_id: str,
    overwrite_existing: bool = True,
) -> dict:
    """按当前选片三分类批量写入 .xmp 星标（精修 5星 / 只留JPG 3星 / 废片 拒绝）。"""
    mark_to_rating = {"pick": 5, "jpg": 3, "trash": -1}
    batch = get_batch_photos(library_root, batch_id)
    picked_dir = Path(batch["picked_dir"])
    written = 0
    skipped = 0
    total_marked = 0
    for shot in batch["shots"]:
        rating = mark_to_rating.get(shot.get("mark") or "")
        if rating is None:
            continue
        total_marked += 1
        changed, sidecar = _sync_shot_xmp_rating(shot, picked_dir, rating, overwrite_existing=overwrite_existing)
        if changed or (sidecar and sidecar.is_file() and not overwrite_existing):
            if changed:
                written += 1
            else:
                skipped += 1
        else:
            skipped += 1
    return {
        "written": written,
        "skipped": skipped,
        "total_marked": total_marked,
    }


def import_xmp_marks(
    library_root: str | Path,
    batch_id: str,
    overwrite_existing: bool = False,
) -> dict:
    """按 .xmp 侧车里的 Rating/Label 批量预填选片标记（默认跳过已手动标记的照片）。"""
    batch = get_batch_photos(library_root, batch_id)
    data = _load_marks_file(library_root, batch_id)
    marks = data["marks"]
    imported = 0
    skipped = 0
    for s in batch["shots"]:
        suggested = s.get("xmp_suggested_mark") or ""
        if not suggested:
            continue
        k = s["key"]
        if not overwrite_existing and marks.get(k) in VALID_MARKS:
            skipped += 1
            continue
        marks[k] = suggested
        imported += 1
    data["updated_at"] = datetime.now().isoformat(timespec="seconds")
    _save_marks_file(library_root, batch_id, data)
    return {
        "imported": imported,
        "skipped": skipped,
        "marks": marks,
        "counts": {
            "pick": sum(1 for v in marks.values() if v == "pick"),
            "jpg": sum(1 for v in marks.values() if v == "jpg"),
            "trash": sum(1 for v in marks.values() if v == "trash"),
            "total": len(marks),
        },
    }


def save_marks(
    library_root: str | Path,
    batch_id: str,
    updates: dict[str, str],
    last_index: int | None = None,
    viewed_keys: list[str] | None = None,
) -> dict:
    resolve_batch_dir(library_root, batch_id)
    data = _load_marks_file(library_root, batch_id)
    marks = data["marks"]
    for k, v in (updates or {}).items():
        if v in VALID_MARKS:
            marks[str(k)] = v
        elif v == "" or v is None:
            marks.pop(str(k), None)
    if viewed_keys:
        viewed = list(dict.fromkeys([*(data.get("viewed") or []), *(str(k) for k in viewed_keys if k)]))
        data["viewed"] = viewed
    if last_index is not None:
        data["last_index"] = max(0, int(last_index))
    data["updated_at"] = datetime.now().isoformat(timespec="seconds")
    _save_marks_file(library_root, batch_id, data)
    return {
        "pick": sum(1 for v in marks.values() if v == "pick"),
        "jpg": sum(1 for v in marks.values() if v == "jpg"),
        "trash": sum(1 for v in marks.values() if v == "trash"),
        "total": len(marks),
        "viewed_count": len(data.get("viewed") or []),
        "last_index": data["last_index"],
    }


def _classify_for_settle(
    shots: list[dict],
    auto_pick_unmarked: bool = False,
    only_viewed: bool = False,
) -> dict:
    pick_shots: list[dict] = []
    jpg_shots: list[dict] = []
    trash_shots: list[dict] = []
    untouched: list[dict] = []
    auto_picked_count = 0
    unviewed_auto_pick_count = 0

    for s in shots:
        m = s.get("mark", "")
        if m == "pick":
            pick_shots.append(s)
        elif m == "jpg":
            jpg_shots.append(s)
        elif m == "trash":
            trash_shots.append(s)
        else:
            if auto_pick_unmarked:
                if only_viewed and not s.get("viewed"):
                    untouched.append(s)
                else:
                    pick_shots.append(s)
                    auto_picked_count += 1
                    if not s.get("viewed"):
                        unviewed_auto_pick_count += 1
            else:
                untouched.append(s)

    return {
        "pick": pick_shots,
        "jpg": jpg_shots,
        "trash": trash_shots,
        "untouched": untouched,
        "auto_picked_count": auto_picked_count,
        "unviewed_auto_pick_count": unviewed_auto_pick_count,
    }


def preview_settle(
    library_root: str | Path,
    batch_id: str,
    auto_pick_unmarked: bool = False,
    only_viewed: bool = False,
) -> dict:
    batch = get_batch_photos(library_root, batch_id)
    shots = batch["shots"]
    groups = _classify_for_settle(shots, auto_pick_unmarked=auto_pick_unmarked, only_viewed=only_viewed)
    freed_jpg_raw = 0
    freed_trash = 0
    raw_strip_eligible = 0

    for s in groups["jpg"]:
        if s["raw_path"] and s["jpg_path"]:
            raw_strip_eligible += 1
            freed_jpg_raw += s["raw_size"]
    for s in groups["trash"]:
        freed_trash += s["total_size"]

    total_freed = freed_jpg_raw + freed_trash
    unviewed_unmarked = sum(1 for s in shots if not s.get("mark") and not s.get("viewed"))
    total_unmarked = sum(1 for s in shots if not s.get("mark"))
    viewed_unmarked = sum(1 for s in shots if not s.get("mark") and s.get("viewed"))

    def _pick_entry(s: dict) -> dict:
        files = [Path(p).name for p in (s["jpg_path"], s["raw_path"]) if p]
        return {
            "stem": s["stem"],
            "files": " + ".join(files),
            "size_human": media.human_size(s["total_size"]),
            "auto": not bool(s.get("mark")),
        }

    def _jpg_entry(s: dict) -> dict:
        return {
            "stem": s["stem"],
            "raw_name": Path(s["raw_path"]).name if s["raw_path"] else "",
            "size_human": media.human_size(s["raw_size"]),
        }

    def _trash_entry(s: dict) -> dict:
        files = [Path(p).name for p in (s["jpg_path"], s["raw_path"]) if p]
        return {
            "stem": s["stem"],
            "files": " + ".join(files),
            "size_human": media.human_size(s["total_size"]),
        }

    return {
        "batch_id": batch_id,
        "name": batch["name"],
        "picked_dir": batch["picked_dir"],
        "memory_dir": str(library_dirs(library_root)["memories"] / batch["rel_path"]),
        "counts": {
            "pick": len(groups["pick"]),
            "jpg": len(groups["jpg"]),
            "trash": len(groups["trash"]),
            "unmarked": len(groups["untouched"]),
        },
        "auto_picked_count": groups["auto_picked_count"],
        "unviewed_auto_pick_count": groups["unviewed_auto_pick_count"],
        "unviewed_unmarked_count": unviewed_unmarked,
        "total_unmarked_count": total_unmarked,
        "viewed_unmarked_count": viewed_unmarked,
        "viewed_count": batch["viewed_count"],
        "total_shots": len(shots),
        "auto_pick_unmarked": auto_pick_unmarked,
        "only_viewed": only_viewed,
        "raw_strip_eligible": raw_strip_eligible,
        "freed_jpg_raw": freed_jpg_raw,
        "freed_trash": freed_trash,
        "total_bytes_freed": total_freed,
        "total_freed_human": media.human_size(total_freed),
        "items": {
            "pick": [_pick_entry(s) for s in groups["pick"]],
            "jpg": [_jpg_entry(s) for s in groups["jpg"]],
            "trash": [_trash_entry(s) for s in groups["trash"]],
            "unmarked": [s["stem"] for s in groups["untouched"]],
        },
    }


_write_xmp_rating = xmp.write_xmp_rating


def settle_batch(
    library_root: str | Path,
    batch_id: str,
    write_xmp: bool = False,
    auto_pick_unmarked: bool = False,
    only_viewed: bool = False,
    archive_to_memories: bool = False,
    deleter=None,
    progress=None,
) -> dict:
    """执行三分类结算：精修进精选硬链接、只留JPG删RAW、废片全进回收站（可选同步归档到回忆）。"""
    batch = get_batch_photos(library_root, batch_id)
    shots = batch["shots"]
    picked_dir = Path(batch["picked_dir"])
    del_fn = deleter or recycle_paths

    groups = _classify_for_settle(shots, auto_pick_unmarked=auto_pick_unmarked, only_viewed=only_viewed)
    pick_shots = groups["pick"]
    jpg_shots = groups["jpg"]
    trash_shots = groups["trash"]

    try:
        auto_backup_meta(library_root, keep=5)
    except OSError:
        pass

    result = {
        "batch_id": batch_id,
        "name": batch["name"],
        "picked_dir": str(picked_dir),
        "picked": 0,
        "linked": 0,
        "copied": 0,
        "xmp_written": 0,
        "stripped_raw": 0,
        "trashed_shots": 0,
        "recycled_files": 0,
        "bytes_freed": 0,
        "memory_id": "",
        "memory_dir": "",
        "memory_archived": 0,
        "memory_moved_jpg": 0,
        "memory_linked_pick": 0,
        "errors": [],
        "report_path": "",
    }

    ledger: Ledger | None = None
    try:
        ledger = ledger_for(library_root)
        batch_op_id = ledger.start_batch("settle_v2", batch["path"], str(picked_dir), len(shots))

        if pick_shots:
            picked_dir.mkdir(parents=True, exist_ok=True)
        for idx, s in enumerate(pick_shots, 1):
            if progress and idx % 15 == 0:
                progress(f"归档精选 {idx}/{len(pick_shots)} …")
            try:
                dst_jpg = None
                if s["jpg_path"] and Path(s["jpg_path"]).is_file():
                    src_jpg = Path(s["jpg_path"])
                    dst_jpg = picked_dir / src_jpg.name
                    op = _link_or_copy(src_jpg, dst_jpg)
                    if op == "linked":
                        result["linked"] += 1
                    elif op == "copied":
                        result["copied"] += 1

                dst_raw = None
                if s["raw_path"] and Path(s["raw_path"]).is_file():
                    src_raw = Path(s["raw_path"])
                    dst_raw = picked_dir / src_raw.name
                    op = _link_or_copy(src_raw, dst_raw)
                    if op == "linked":
                        result["linked"] += 1
                    elif op == "copied":
                        result["copied"] += 1
                    if write_xmp:
                        if _write_xmp_rating(dst_raw, 5):
                            result["xmp_written"] += 1
                        _write_xmp_rating(src_raw, 5)
                    ledger.upsert_pair(src_raw, 1, s["raw_size"])

                ledger.add_pick(dst_jpg or dst_raw or "", s["raw_path"], batch["name"])
                result["picked"] += 1
            except OSError as exc:
                result["errors"].append(f"精选 {s['stem']}: {exc}")

        # 收集需要进回收站的文件（仅当存在对应 JPG 时才执行只留JPG，绝不误删纯 RAW）
        recycle_targets: list[Path] = []
        target_roles: list[tuple[str, dict, Path]] = []
        for s in jpg_shots:
            if s["raw_path"] and s["jpg_path"] and Path(s["raw_path"]).is_file() and Path(s["jpg_path"]).is_file():
                rp = Path(s["raw_path"])
                recycle_targets.append(rp)
                target_roles.append(("jpg", s, rp))
        for s in trash_shots:
            for p_str in (s["jpg_path"], s["raw_path"]):
                if p_str and Path(p_str).is_file():
                    p = Path(p_str)
                    recycle_targets.append(p)
                    target_roles.append(("trash", s, p))

        if recycle_targets:
            if progress:
                progress(f"移入回收站 {len(recycle_targets)} 个文件…")
            ok, errs = del_fn(recycle_targets)
            result["recycled_files"] = ok
            result["errors"].extend(errs)

        stripped_stems: set[str] = set()
        trashed_stems: set[str] = set()
        for role, s, p in target_roles:
            if p.exists():
                continue
            try:
                # 若精选文件夹里曾留下该文件的硬链接，一并清理
                stale = picked_dir / p.name
                if stale.exists():
                    stale.unlink()
            except OSError:
                pass
            if role == "jpg":
                result["bytes_freed"] += s["raw_size"]
                stripped_stems.add(s["key"])
                ledger.mark_deleted(p)
                ledger.log_op(batch_op_id, "strip_raw_v2", p)
            else:
                if p == Path(s["raw_path"]) if s["raw_path"] else False:
                    result["bytes_freed"] += s["raw_size"]
                    ledger.mark_deleted(p)
                else:
                    result["bytes_freed"] += s["jpg_size"]
                trashed_stems.add(s["key"])
                ledger.log_op(batch_op_id, "trash_v2", p)

        result["stripped_raw"] = len(stripped_stems)
        result["trashed_shots"] = len(trashed_stems)
        result["bytes_freed_human"] = media.human_size(result["bytes_freed"])

        if archive_to_memories:
            if progress:
                progress("正在归档 JPG 到回忆相册…")
            mem_res = memories.archive_from_settle(
                library_root,
                batch["rel_path"],
                pick_shots,
                jpg_shots,
                ledger=ledger,
                batch_op_id=batch_op_id,
            )
            result["memory_id"] = mem_res["memory_id"]
            result["memory_dir"] = mem_res["memory_dir"]
            result["memory_archived"] = mem_res["archived"]
            result["memory_moved_jpg"] = mem_res["moved_jpg"]
            result["memory_linked_pick"] = mem_res["linked_pick"]

        out_dir = report_dir(library_root)
        report_path = out_dir / f"结算_{batch['name']}_{datetime.now():%Y%m%d_%H%M%S}.csv"
        with report_path.open("w", newline="", encoding="utf-8-sig") as fh:
            writer = csv.writer(fh)
            writer.writerow(["分类", "文件名", "JPG路径", "RAW路径"])
            for s in pick_shots:
                writer.writerow(["精修", s["stem"], s["jpg_path"], s["raw_path"]])
            for s in jpg_shots:
                writer.writerow(["只留JPG", s["stem"], s["jpg_path"], s["raw_path"]])
            for s in trash_shots:
                writer.writerow(["废片", s["stem"], s["jpg_path"], s["raw_path"]])
        result["report_path"] = str(report_path)

        ledger.finish_batch(batch_op_id, result["picked"] + result["stripped_raw"] + result["trashed_shots"])
    finally:
        if ledger is not None:
            ledger.close()

    # 清除已结算的标记与已浏览记录（仅当目标文件确实不存在或已完成精修时清除）
    marks_data = _load_marks_file(library_root, batch_id)
    marks = marks_data["marks"]
    viewed_set = set(marks_data.get("viewed") or [])
    for s in pick_shots:
        marks.pop(s["key"], None)
        viewed_set.discard(s["key"])
    for s in jpg_shots:
        if not s["raw_path"] or not Path(s["raw_path"]).exists():
            marks.pop(s["key"], None)
            viewed_set.discard(s["key"])
    for s in trash_shots:
        if (not s["jpg_path"] or not Path(s["jpg_path"]).exists()) and (
            not s["raw_path"] or not Path(s["raw_path"]).exists()
        ):
            marks.pop(s["key"], None)
            viewed_set.discard(s["key"])
    marks_data["viewed"] = sorted(viewed_set)
    marks_data["last_index"] = 0
    _save_marks_file(library_root, batch_id, marks_data)

    return result


def strip_batch_raws(
    library_root: str | Path,
    batch_id: str,
    keep_picked: bool = True,
    deleter=None,
    progress=None,
) -> dict:
    """整批只留 JPG：保留所有 JPG，把有同名 JPG 的 RAW 移入回收站（纯 RAW 与已进精选的默认保留）。"""
    batch = get_batch_photos(library_root, batch_id)
    candidates = [
        s for s in batch["shots"]
        if s["jpg_path"] and s["raw_path"]
        and Path(s["jpg_path"]).is_file()
        and Path(s["raw_path"]).is_file()
        and not (keep_picked and s["in_picked"])
    ]
    result = {
        "batch_id": batch_id,
        "name": batch["name"],
        "candidates": len(candidates),
        "deleted": 0,
        "bytes_freed": 0,
        "bytes_freed_human": "0 B",
        "errors": [],
        "report_path": "",
    }
    if not candidates:
        return result

    try:
        auto_backup_meta(library_root, keep=5)
    except OSError:
        pass

    if progress:
        progress(f"正在将 {len(candidates)} 个 RAW 移入回收站…")
    targets = [Path(s["raw_path"]) for s in candidates]
    ok, errs = (deleter or recycle_paths)(targets)
    result["deleted"] = ok
    result["errors"].extend(errs)

    ledger = ledger_for(library_root)
    try:
        batch_op = ledger.start_batch("strip_batch_raws", batch["path"], "", len(candidates))
        for s in candidates:
            rp = Path(s["raw_path"])
            if not rp.exists():
                result["bytes_freed"] += s["raw_size"]
                ledger.mark_deleted(rp)
                ledger.log_op(batch_op, "strip_raw_batch", rp)
        ledger.finish_batch(batch_op, result["deleted"])
    finally:
        ledger.close()

    result["bytes_freed_human"] = media.human_size(result["bytes_freed"])
    out_dir = report_dir(library_root)
    report_path = out_dir / f"整批只留JPG_{batch['name']}_{datetime.now():%Y%m%d_%H%M%S}.csv"
    with report_path.open("w", newline="", encoding="utf-8-sig") as fh:
        writer = csv.writer(fh)
        writer.writerow(["结果", "基名", "保留的 JPG", "已删的 RAW"])
        for s in candidates:
            writer.writerow(["只留JPG", s["stem"], s["jpg_path"], s["raw_path"]])
    result["report_path"] = str(report_path)
    return result


def delete_empty_batch(library_root: str | Path, batch_id: str) -> dict:
    """仅当目录在 原片/ 下且内部没有任何文件时删除该空文件夹。"""
    batch_dir, _rel = resolve_batch_dir(library_root, batch_id)
    for _dp, _dns, fns in os.walk(batch_dir):
        if fns:
            raise ValueError("文件夹里还有文件，不能当作空目录删除。")
    shutil.rmtree(batch_dir)
    return {"deleted": True, "path": str(batch_dir), "name": batch_dir.name}


def library_health(library_root: str | Path, batches: list[dict] | None = None) -> dict:
    dirs = library_dirs(library_root)
    root = dirs["root"]
    probe_path = root if root.exists() else root.parent
    try:
        usage = shutil.disk_usage(str(probe_path))
        total_b, free_b = usage.total, usage.free
    except OSError:
        total_b = free_b = 0

    batches = batches if batches is not None else list_batches(library_root)
    empty_batches = [
        {"id": b["id"], "name": b["name"], "path": b["path"]}
        for b in batches
        if b["status"] == "empty"
    ]

    originals_bytes = sum(b["total_bytes"] for b in batches)
    originals_files = sum(b["raw_count"] + b["jpg_count"] + b["video_count"] for b in batches)

    memories_bytes = 0
    if dirs["memories"].is_dir():
        for dp, dns, fns in os.walk(dirs["memories"]):
            dns[:] = [d for d in dns if not d.startswith(".") and d not in media.SKIP_DIRS]
            for fn in fns:
                try:
                    memories_bytes += os.path.getsize(os.path.join(dp, fn))
                except OSError:
                    pass

    exports_count = 0
    exports_bytes = 0
    if dirs["exports"].is_dir():
        for dp, dns, fns in os.walk(dirs["exports"]):
            dns[:] = [d for d in dns if not d.startswith(".") and d not in media.SKIP_DIRS]
            for fn in fns:
                if os.path.splitext(fn)[1].lower() in EXPORT_IMAGE_EXTS:
                    exports_count += 1
                    try:
                        exports_bytes += os.path.getsize(os.path.join(dp, fn))
                    except OSError:
                        pass

    return {
        "library_root": str(root),
        "drive": root.drive or str(root),
        "disk_total": total_b,
        "disk_free": free_b,
        "disk_free_human": media.human_size(free_b),
        "disk_total_human": media.human_size(total_b),
        "disk_free_pct": round(free_b * 100.0 / total_b, 1) if total_b else 0.0,
        "batch_count": len(batches),
        "originals_bytes": originals_bytes,
        "originals_human": media.human_size(originals_bytes),
        "originals_files": originals_files,
        "memories_bytes": memories_bytes,
        "memories_human": media.human_size(memories_bytes),
        "exports_count": exports_count,
        "exports_bytes": exports_bytes,
        "exports_human": media.human_size(exports_bytes),
        "empty_batches": empty_batches,
        "has_split_ledger": has_split_ledger(library_root),
        "cache": imaging.cache_stats(cache_dir(library_root)),
    }
