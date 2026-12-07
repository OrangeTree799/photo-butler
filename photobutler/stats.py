"""拍照年度数据统计（基于增量 EXIF 缓存，纯本地秒开）。"""

from __future__ import annotations

import json
import os
from collections import Counter
from datetime import datetime
from pathlib import Path

from . import media, memories, workspace
from .config import library_dirs
from .fsutils import atomic_write_json
from .ledger import ledger_for, meta_root, norm


def _parse_mm(text: str) -> float:
    t = (text or "").strip().lower().rstrip("m")
    if not t:
        return 0.0
    try:
        return float(t)
    except ValueError:
        return 0.0


def _parse_fnum(text: str) -> float:
    t = (text or "").strip().lower()
    if t.startswith("f/"):
        t = t[2:]
    if not t:
        return 0.0
    try:
        return float(t)
    except ValueError:
        return 0.0


def _load_cache(path: Path) -> dict[str, dict]:
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_cache(path: Path, data: dict[str, dict]) -> None:
    try:
        atomic_write_json(path, data, indent=None)
    except OSError:
        pass


def _extract_summary(primary: Path, secondary: Path | None) -> dict:
    st = primary.stat()
    item = media.make_item(primary, with_exif=True)
    info = item.exif if item else None
    if secondary and (not info or not info.dt or not info.lens):
        sec_info = media.file_exif(secondary)
        if sec_info:
            if not info:
                info = sec_info
            else:
                if not info.dt and sec_info.dt:
                    info.dt = sec_info.dt
                if not info.lens and sec_info.lens:
                    info.lens = sec_info.lens
                if not info.camera and sec_info.camera:
                    info.make = sec_info.make
                    info.model = sec_info.model

    taken = (info.dt if info and info.dt else None) or (item.taken if item else datetime.fromtimestamp(st.st_mtime))
    return {
        "mtime_ns": st.st_mtime_ns,
        "size": st.st_size,
        "year": f"{taken.year:04d}",
        "month": f"{taken.month:02d}",
        "camera": (info.camera if info else "") or "未知机身",
        "lens": (info.lens if info else "") or "未知镜头",
        "focal_mm": _parse_mm(info.focal if info else ""),
        "focal35_mm": _parse_mm(info.focal35 if info else ""),
        "fnumber_val": _parse_fnum(info.fnumber if info else ""),
        "iso": int(info.iso) if info and info.iso else 0,
    }


def _ranked_list(counter: Counter, total: int, limit: int = 10) -> list[dict]:
    if total <= 0:
        return []
    return [
        {"name": name, "count": cnt, "pct": round(cnt * 100.0 / total, 1)}
        for name, cnt in counter.most_common(limit)
    ]


def compute_stats(
    library_root: str | Path,
    year: str = "all",
    force_refresh: bool = False,
    progress=None,
) -> dict:
    dirs = library_dirs(library_root)
    originals = dirs["originals"]
    picked_root = dirs["picked"]
    export_stems = workspace._export_stems(dirs["exports"])

    cache_file = meta_root(library_root) / "stats_cache.json"
    cache = {} if force_refresh else _load_cache(cache_file)
    new_cache: dict[str, dict] = {}

    picked_raw_set: set[str] = set()
    try:
        lg = ledger_for(library_root)
        try:
            picked_raw_set = lg.picked_paths()
        finally:
            lg.close()
    except Exception:
        picked_raw_set = set()

    batch_dirs = workspace._discover_batch_dirs(originals)
    shots: list[dict] = []
    seen_batch_stems: set[tuple[str, str]] = set()
    dirty = force_refresh

    for b_idx, (batch_dir, _rel, _yr) in enumerate(batch_dirs, 1):
        if progress and b_idx % 3 == 0:
            progress(f"统计扫描批次 {b_idx}/{len(batch_dirs)}：{batch_dir.name}")
        picked_stems = workspace._picked_stems_in_dir(picked_root / batch_dir.name)
        grouped: dict[tuple[str, str], dict] = {}
        for p in workspace._scan_batch_files(batch_dir):
            kind = media.classify(p)
            if kind not in (media.KIND_KEEPER, media.KIND_RAW):
                continue
            gkey = (os.path.normcase(str(p.parent)), p.stem.lower())
            rec = grouped.setdefault(gkey, {"stem": p.stem.lower(), "jpg": None, "raw": None})
            if kind == media.KIND_KEEPER and rec["jpg"] is None:
                rec["jpg"] = p
            elif kind == media.KIND_RAW and rec["raw"] is None:
                rec["raw"] = p

        for rec in grouped.values():
            jpg: Path | None = rec["jpg"]
            raw: Path | None = rec["raw"]
            primary = jpg or raw
            if primary is None:
                continue
            secondary = raw if (jpg and raw) else None
            key = norm(primary)
            try:
                st = primary.stat()
            except OSError:
                continue
            cached = cache.get(key)
            if cached and cached.get("mtime_ns") == st.st_mtime_ns and cached.get("size") == st.st_size:
                meta = cached
            else:
                meta = _extract_summary(primary, secondary)
                dirty = True
            new_cache[key] = meta

            seen_batch_stems.add((batch_dir.name.lower(), rec["stem"]))
            in_picked = (rec["stem"] in picked_stems) or (raw is not None and norm(raw) in picked_raw_set)
            in_exported = rec["stem"] in export_stems
            shots.append({
                **meta,
                "batch": batch_dir.name,
                "has_raw": raw is not None,
                "has_jpg": jpg is not None,
                "in_picked": in_picked,
                "in_exported": in_exported,
            })

    # 补充扫描已从原片移至 `回忆\\` 的独立留念 JPG，按 (批次名, 基名) 去重不重算硬链接
    for mem_dir, _rel, _yr in workspace._discover_batch_dirs(dirs["memories"]):
        b_key = mem_dir.name.lower()
        for p in memories._scan_dir_images(mem_dir):
            stem_low = p.stem.lower()
            base_stem = memories._strip_export_suffix(stem_low)
            if (b_key, stem_low) in seen_batch_stems or (b_key, base_stem) in seen_batch_stems:
                continue
            seen_batch_stems.add((b_key, base_stem))
            key = norm(p)
            try:
                st = p.stat()
            except OSError:
                continue
            cached = cache.get(key)
            if cached and cached.get("mtime_ns") == st.st_mtime_ns and cached.get("size") == st.st_size:
                meta = cached
            else:
                meta = _extract_summary(p, None)
                dirty = True
            new_cache[key] = meta
            shots.append({
                **meta,
                "batch": mem_dir.name,
                "has_raw": False,
                "has_jpg": True,
                "in_picked": False,
                "in_exported": (base_stem in export_stems) or (stem_low in export_stems),
            })

    if dirty or len(new_cache) != len(cache):
        _save_cache(cache_file, new_cache)

    years = sorted({s["year"] for s in shots if s.get("year")}, reverse=True)
    target_year = str(year or "all")
    filtered = shots if target_year == "all" else [s for s in shots if s.get("year") == target_year]

    total = len(filtered)
    raw_shots = sum(1 for s in filtered if s["has_raw"])
    jpg_only_shots = sum(1 for s in filtered if s["has_jpg"] and not s["has_raw"])
    picked_shots = sum(1 for s in filtered if s["in_picked"])
    exported_shots = sum(1 for s in filtered if s["in_exported"])
    batch_count = len({s["batch"] for s in filtered})

    month_counts = Counter(s["month"] for s in filtered)
    monthly = [{"month": f"{m:02d}", "label": f"{m}月", "count": month_counts.get(f"{m:02d}", 0)} for m in range(1, 13)]

    cameras = Counter(s["camera"] for s in filtered)
    lenses = Counter(s["lens"] for s in filtered)

    focal_bucket_names = [
        "<24mm 超广",
        "24-35mm 广角",
        "36-70mm 标准",
        "71-135mm 中焦",
        "136-200mm 长焦",
        ">200mm 超长焦",
    ]
    focal_b_cnt = Counter()
    exact_focals = Counter()
    ap_bucket_names = ["≤ f/2", "f/2.2 - f/4", "f/4.5 - f/8", "≥ f/9"]
    ap_b_cnt = Counter()
    iso_bucket_names = ["ISO ≤200", "ISO 201-800", "ISO 801-3200", "ISO >3200"]
    iso_b_cnt = Counter()

    for s in filtered:
        fl = s.get("focal35_mm") or s.get("focal_mm") or 0.0
        if fl > 0:
            if fl < 24:
                focal_b_cnt[focal_bucket_names[0]] += 1
            elif fl <= 35:
                focal_b_cnt[focal_bucket_names[1]] += 1
            elif fl <= 70:
                focal_b_cnt[focal_bucket_names[2]] += 1
            elif fl <= 135:
                focal_b_cnt[focal_bucket_names[3]] += 1
            elif fl <= 200:
                focal_b_cnt[focal_bucket_names[4]] += 1
            else:
                focal_b_cnt[focal_bucket_names[5]] += 1
            exact_focals[f"{int(round(fl))}mm"] += 1

        fv = s.get("fnumber_val") or 0.0
        if fv > 0:
            if fv <= 2.05:
                ap_b_cnt[ap_bucket_names[0]] += 1
            elif fv <= 4.05:
                ap_b_cnt[ap_bucket_names[1]] += 1
            elif fv <= 8.05:
                ap_b_cnt[ap_bucket_names[2]] += 1
            else:
                ap_b_cnt[ap_bucket_names[3]] += 1

        iso = s.get("iso") or 0
        if iso > 0:
            if iso <= 200:
                iso_b_cnt[iso_bucket_names[0]] += 1
            elif iso <= 800:
                iso_b_cnt[iso_bucket_names[1]] += 1
            elif iso <= 3200:
                iso_b_cnt[iso_bucket_names[2]] += 1
            else:
                iso_b_cnt[iso_bucket_names[3]] += 1

    def bucket_list(names: list[str], counter: Counter) -> list[dict]:
        denom = max(sum(counter.values()), 1)
        return [{"name": n, "count": counter[n], "pct": round(counter[n] * 100.0 / denom, 1)} for n in names]

    return {
        "year": target_year,
        "years": years,
        "total_shots": total,
        "raw_shots": raw_shots,
        "jpg_only_shots": jpg_only_shots,
        "batch_count": batch_count,
        "picked_shots": picked_shots,
        "exported_shots": exported_shots,
        "pick_rate_pct": round(picked_shots * 100.0 / total, 1) if total else 0.0,
        "export_rate_pct": round(exported_shots * 100.0 / picked_shots, 1) if picked_shots else 0.0,
        "monthly": monthly,
        "cameras": _ranked_list(cameras, total, 8),
        "lenses": _ranked_list(lenses, total, 10),
        "focal_buckets": bucket_list(focal_bucket_names, focal_b_cnt),
        "top_focals": _ranked_list(exact_focals, max(sum(exact_focals.values()), 1), 8),
        "aperture_buckets": bucket_list(ap_bucket_names, ap_b_cnt),
        "iso_buckets": bucket_list(iso_bucket_names, iso_b_cnt),
    }
