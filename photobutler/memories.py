"""旅游回忆相册与成片画廊业务层。

核心职责：
  1. 结算时自动将「只留 JPG」移入 `回忆\\<年份>\\<批次名>\\`，并将「精修」相机 JPG 硬链接入回忆（0 额外空间）；
  2. 为历史旧批次一键补建回忆相册；
  3. 从 `成片\\` 按基名+防跨年撞号规则自动同步精修成品进回忆，并安全替换对应的未修相机 JPG（绝不伤 `原片\\`）；
  4. 支持手动选择成品文件加入回忆相册；
  5. 支持「轻度瘦身（默认 2560px / 82% / 保留 EXIF，精修成品默认原分辨率）」或「原图不缩图」打成 ZIP 并做完整性校验；
  6. 提供 `成片\\` 画廊列表与原片对照（Before/After）查询。
"""

from __future__ import annotations

import base64
import csv
import json
import os
import re
import shutil
import threading
import uuid
import zipfile
from datetime import datetime
from pathlib import Path

from . import cleaner, imaging, media
from .config import library_dirs
from .fsutils import atomic_write_json, is_year_dir, link_or_copy, quick_hash, strip_export_suffix
from .ledger import (
    Ledger,
    auto_backup_meta,
    ledger_for,
    memories_meta_dir,
    meta_root,
    norm,
    report_dir,
)
from .recycle import recycle_paths

EXPORT_IMAGE_EXTS = frozenset({".jpg", ".jpeg", ".png", ".tif", ".tiff", ".bmp", ".webp"})
MEM_IMAGE_EXTS = EXPORT_IMAGE_EXTS | media.KEEPER_EXTS
MEM_ROLES = frozenset({"edited", "pick_orig", "jpg_only"})

_STRIP_SUFFIXES = cleaner.RENAME_SUFFIXES + ("-成品", "_成品", "-成片", "_成片")
_ZIP_TS_RE = re.compile(r"^(.+?)(?:_(\d{8}_\d{6}))?$")
_DATE_PREFIX_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})")


def encode_memory_id(rel_path: str) -> str:
    norm_rel = rel_path.replace("\\", "/").strip("/")
    return base64.urlsafe_b64encode(norm_rel.encode("utf-8")).decode("ascii").rstrip("=")


def decode_memory_id(memory_id: str) -> str:
    pad = "=" * (-len(memory_id) % 4)
    return base64.urlsafe_b64decode((memory_id + pad).encode("ascii")).decode("utf-8")


_is_year_dir = is_year_dir
_strip_export_suffix = strip_export_suffix
_link_or_copy = link_or_copy


def _batch_date_prefix(batch_name: str) -> str:
    m = _DATE_PREFIX_RE.match(batch_name or "")
    return m.group(1) if m else ""


def memory_dir_for_rel(library_root: str | Path, rel_path: str) -> Path:
    dirs = library_dirs(library_root)
    memories_root = dirs["memories"].resolve()
    clean_rel = rel_path.replace("\\", "/").strip("/")
    if not clean_rel:
        raise ValueError("无效的回忆相册相对路径")
    target = (memories_root / clean_rel).resolve()
    if target == memories_root or not target.is_relative_to(memories_root):
        raise ValueError("非法的回忆相册路径")
    return target


def resolve_memory_dir(
    library_root: str | Path,
    memory_id: str,
    must_exist: bool = True,
) -> tuple[Path, str]:
    dirs = library_dirs(library_root)
    memories_root = dirs["memories"].resolve()
    try:
        rel = decode_memory_id(memory_id).replace("\\", "/").strip("/")
    except Exception as exc:
        raise ValueError("无效的回忆相册 ID") from exc
    if not rel:
        raise ValueError("无效的回忆相册路径")
    target = (memories_root / rel).resolve()
    if target == memories_root or not target.is_relative_to(memories_root):
        raise ValueError("非法的回忆相册路径")
    if must_exist and not target.is_dir():
        raise FileNotFoundError(f"回忆相册目录不存在：{target}")
    return target, rel


def _meta_path(library_root: str | Path, memory_id: str) -> Path:
    return memories_meta_dir(library_root) / f"{memory_id}.json"


def _load_meta(library_root: str | Path, memory_id: str, rel_path: str = "") -> dict:
    path = _meta_path(library_root, memory_id)
    default = {"rel_path": rel_path, "items": {}, "packs": []}
    if not path.is_file():
        return default
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            items = data.get("items")
            packs = data.get("packs")
            return {
                "rel_path": str(data.get("rel_path") or rel_path),
                "items": dict(items) if isinstance(items, dict) else {},
                "packs": list(packs) if isinstance(packs, list) else [],
            }
    except (OSError, ValueError, TypeError):
        pass
    return default


def _save_meta(library_root: str | Path, memory_id: str, data: dict) -> None:
    path = _meta_path(library_root, memory_id)
    atomic_write_json(path, data)


def _unique_dst(dst_dir: Path, filename: str) -> Path:
    cand = dst_dir / filename
    if not cand.exists():
        return cand
    stem = Path(filename).stem
    ext = Path(filename).suffix
    idx = 1
    while True:
        alt = dst_dir / f"{stem}_{idx}{ext}"
        if not alt.exists():
            return alt
        idx += 1


def _move_file_safe(src: Path, dst_dir: Path) -> tuple[Path, str]:
    """安全移动文件到目标目录；同内容去重删源，异内容自动加后缀不覆盖。"""
    dst_dir.mkdir(parents=True, exist_ok=True)
    dst = dst_dir / src.name
    if dst.exists():
        try:
            if os.path.samefile(src, dst):
                return dst, "exists"
        except OSError:
            pass
        try:
            src_size = src.stat().st_size
            if dst.stat().st_size == src_size and quick_hash(src, src_size) == quick_hash(dst, src_size):
                src.unlink()
                return dst, "deduped"
        except OSError:
            pass
        dst = _unique_dst(dst_dir, src.name)
    try:
        os.replace(src, dst)
    except OSError:
        shutil.move(str(src), str(dst))
    return dst, "moved"


def _remove_memory_file_safe(path: Path, deleter=None) -> str:
    """安全移除回忆相册内被替换的旧文件：硬链接直接解绑（不伤原片），唯一副本进回收站。"""
    if not path.exists():
        return "missing"
    try:
        nlink = path.stat().st_nlink
    except OSError:
        nlink = 1
    if nlink > 1:
        path.unlink()
        return "unlinked"
    del_fn = deleter or recycle_paths
    ok, _errs = del_fn([path])
    return "recycled" if ok > 0 and not path.exists() else "failed"


def _is_mem_image(path: Path) -> bool:
    return path.is_file() and path.suffix.lower() in MEM_IMAGE_EXTS


def _scan_dir_images(directory: Path) -> list[Path]:
    if not directory.is_dir():
        return []
    out: list[Path] = []
    try:
        for entry in sorted(directory.iterdir(), key=lambda p: p.name.lower()):
            if _is_mem_image(entry):
                out.append(entry)
    except OSError:
        pass
    return out


def _picked_stems_for_batch(library_root: str | Path, batch_name: str) -> set[str]:
    picked_dir = library_dirs(library_root)["picked"] / batch_name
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


def _orig_raw_stems_for_rel(library_root: str | Path, rel_path: str) -> tuple[set[str], dict[str, Path]]:
    orig_dir = library_dirs(library_root)["originals"] / rel_path
    raw_stems: set[str] = set()
    orig_by_stem: dict[str, Path] = {}
    if not orig_dir.is_dir():
        return raw_stems, orig_by_stem
    for p in media.walk_media(orig_dir, recursive=True):
        if p.parent.name.lower() == "output" and p.parent != orig_dir:
            continue
        kind = media.classify(p)
        stem = p.stem.lower()
        if kind == media.KIND_RAW:
            raw_stems.add(stem)
            orig_by_stem.setdefault(stem, p)
        elif kind == media.KIND_KEEPER:
            orig_by_stem[stem] = p
    return raw_stems, orig_by_stem


def _exif_date_str(path: Path) -> str:
    info = media.file_exif(path)
    if info and info.dt:
        return info.dt.strftime("%Y-%m-%d")
    return ""


def _scan_export_files(exports_dir: Path) -> tuple[list[dict], dict[str, list[dict]]]:
    items: list[dict] = []
    by_stem: dict[str, list[dict]] = {}
    if not exports_dir.is_dir():
        return items, by_stem
    for dirpath, dirnames, filenames in os.walk(exports_dir):
        dirnames[:] = sorted(d for d in dirnames if not d.startswith(".") and d not in media.SKIP_DIRS)
        for fname in sorted(filenames):
            p = Path(dirpath) / fname
            if p.suffix.lower() not in EXPORT_IMAGE_EXTS:
                continue
            try:
                rel = str(p.relative_to(exports_dir)).replace("\\", "/")
                parts = rel.split("/")
                folder = parts[0] if len(parts) > 1 else "根目录"
                st = p.stat()
            except (OSError, ValueError):
                continue
            stem_low = p.stem.lower()
            base_stem = _strip_export_suffix(stem_low)
            rec = {
                "path": p,
                "rel_path": rel,
                "folder": folder,
                "name": p.name,
                "stem": p.stem,
                "stem_lower": stem_low,
                "base_stem": base_stem,
                "size": st.st_size,
                "mtime": st.st_mtime,
                "mtime_ns": st.st_mtime_ns,
            }
            items.append(rec)
            by_stem.setdefault(base_stem, []).append(rec)
            if stem_low != base_stem:
                by_stem.setdefault(stem_low, []).append(rec)
    return items, by_stem


def _match_export_for_shot(
    stem_low: str,
    shot_date: str,
    batch_name: str,
    batch_date: str,
    export_by_stem: dict[str, list[dict]],
) -> tuple[dict | None, str]:
    raw_cands = export_by_stem.get(stem_low) or []
    if not raw_cands:
        return None, ""

    # 去重（同一个文件可能同时挂在 base_stem 和 stem_low 下）
    seen_paths: set[str] = set()
    cands: list[dict] = []
    for c in raw_cands:
        key = norm(c["path"])
        if key not in seen_paths:
            seen_paths.add(key)
            cands.append(c)

    bname_low = (batch_name or "").lower()
    # 1. 目录名/相对路径直接命中批次名
    if bname_low:
        dir_hits = [c for c in cands if bname_low in c["rel_path"].lower()]
        if len(dir_hits) == 1:
            return dir_hits[0], "dir"

    # 2. 按 EXIF 拍摄日期消歧（防跨年 DSC_0001 撞号）
    ref_date = shot_date or batch_date
    if ref_date:
        dated_hits: list[dict] = []
        unknown_hits: list[dict] = []
        for c in cands:
            c_date = c.get("exif_date")
            if c_date is None:
                c_date = _exif_date_str(c["path"])
                c["exif_date"] = c_date
            if c_date == ref_date:
                dated_hits.append(c)
            elif not c_date:
                unknown_hits.append(c)
        if len(dated_hits) == 1:
            return dated_hits[0], "date"
        if len(cands) == 1 and len(unknown_hits) == 1:
            return unknown_hits[0], "single_no_date"
        if len(cands) == 1 and not dated_hits and not unknown_hits:
            return None, "date_mismatch"
        return None, "ambiguous"

    # 3. 双方都无日期时仅当唯一候选才匹配
    if len(cands) == 1:
        return cands[0], "single"
    return None, "ambiguous"


def _infer_role(
    file_path: Path,
    meta_items: dict,
    export_by_stem: dict[str, list[dict]],
    picked_stems: set[str],
    orig_raw_stems: set[str],
) -> tuple[str, dict]:
    key = file_path.name.lower()
    rec = meta_items.get(key)
    if isinstance(rec, dict) and rec.get("role") in MEM_ROLES:
        return rec["role"], rec

    stem_low = file_path.stem.lower()
    base_stem = _strip_export_suffix(stem_low)
    cands = export_by_stem.get(base_stem) or export_by_stem.get(stem_low) or []
    for c in cands:
        try:
            if os.path.samefile(file_path, c["path"]):
                return "edited", {"role": "edited", "orig_stem": base_stem, "source_path": str(c["path"])}
        except OSError:
            pass
    if base_stem != stem_low and cands:
        return "edited", {"role": "edited", "orig_stem": base_stem, "source_path": str(cands[0]["path"])}

    if base_stem in picked_stems or base_stem in orig_raw_stems:
        return "pick_orig", {"role": "pick_orig", "orig_stem": base_stem}
    return "jpg_only", {"role": "jpg_only", "orig_stem": base_stem}


def archive_from_settle(
    library_root: str | Path,
    rel_path: str,
    pick_shots: list[dict],
    jpg_shots: list[dict],
    ledger: Ledger | None = None,
    batch_op_id: str = "",
) -> dict:
    """结算联动归档到 `回忆\\<年份>\\<批次名>\\`：只留 JPG 移动，精修相机 JPG 硬链接。"""
    mem_dir = memory_dir_for_rel(library_root, rel_path)
    memory_id = encode_memory_id(rel_path)

    has_pick_jpg = any(s.get("jpg_path") and Path(s["jpg_path"]).is_file() for s in pick_shots)
    has_only_jpg = any(
        s.get("jpg_path")
        and Path(s["jpg_path"]).is_file()
        and (not s.get("raw_path") or not Path(s["raw_path"]).exists())
        for s in jpg_shots
    )
    if not has_pick_jpg and not has_only_jpg:
        return {
            "memory_id": memory_id,
            "memory_dir": str(mem_dir) if mem_dir.is_dir() else "",
            "moved_jpg": 0,
            "linked_pick": 0,
            "archived": 0,
        }

    mem_dir.mkdir(parents=True, exist_ok=True)
    meta = _load_meta(library_root, memory_id, rel_path=rel_path)
    items_meta = meta["items"]
    now_iso = datetime.now().isoformat(timespec="seconds")

    linked_pick = 0
    moved_jpg = 0

    for s in pick_shots:
        jp = s.get("jpg_path") or ""
        if not jp:
            continue
        src_jpg = Path(jp)
        if not src_jpg.is_file():
            continue
        dst = mem_dir / src_jpg.name
        op = _link_or_copy(src_jpg, dst)
        if op in ("linked", "copied", "exists"):
            linked_pick += 1
        items_meta[dst.name.lower()] = {
            "role": "pick_orig",
            "stem": dst.stem.lower(),
            "orig_stem": src_jpg.stem.lower(),
            "source_path": str(src_jpg),
            "orig_path": str(src_jpg),
            "updated_at": now_iso,
        }
        if ledger and op in ("linked", "copied"):
            ledger.log_op(batch_op_id, "link_memory_v2", src_jpg, dst)

    for s in jpg_shots:
        jp = s.get("jpg_path") or ""
        if not jp:
            continue
        src_jpg = Path(jp)
        if not src_jpg.is_file():
            continue
        # 防误删保护：若同名 RAW 仍存在（删除失败/取消），不把 JPG 移走以免制造孤立 RAW
        rp = s.get("raw_path") or ""
        if rp and Path(rp).exists():
            continue
        dst, op = _move_file_safe(src_jpg, mem_dir)
        moved_jpg += 1
        items_meta[dst.name.lower()] = {
            "role": "jpg_only",
            "stem": dst.stem.lower(),
            "orig_stem": src_jpg.stem.lower(),
            "source_path": str(src_jpg),
            "orig_path": "",
            "updated_at": now_iso,
        }
        if ledger:
            ledger.log_op(batch_op_id, f"move_memory_v2:{op}", src_jpg, dst)

    _save_meta(library_root, memory_id, meta)
    return {
        "memory_id": memory_id,
        "memory_dir": str(mem_dir),
        "moved_jpg": moved_jpg,
        "linked_pick": linked_pick,
        "archived": linked_pick + moved_jpg,
    }


def list_unbackfilled_batches(library_root: str | Path) -> list[dict]:
    """查找 `原片\\` 下尚未建回忆相册或仍有独立 JPG 未移入回忆的批次。"""
    from . import workspace

    batches = workspace.list_batches(library_root)
    memories_root = library_dirs(library_root)["memories"]
    candidates: list[dict] = []
    for b in batches:
        if b["status"] == "empty" or b["jpg_count"] <= 0:
            continue
        mem_dir = memories_root / b["rel_path"]
        mem_files = _scan_dir_images(mem_dir)
        # 尚未建目录，或原片里还有独立 JPG（jpg_count > pair_count + picked_count 的情况，或简单比较）
        mem_stems = {_strip_export_suffix(p.stem.lower()) for p in mem_files}
        needs = (not mem_dir.is_dir()) or (len(mem_stems) < b["jpg_count"])
        if needs:
            candidates.append({
                "id": b["id"],
                "name": b["name"],
                "rel_path": b["rel_path"],
                "year": b["year"],
                "jpg_count": b["jpg_count"],
                "raw_count": b["raw_count"],
                "picked_count": b["picked_count"],
                "has_memory": mem_dir.is_dir(),
                "memory_count": len(mem_files),
            })
    return candidates


def backfill_memory_from_batch(
    library_root: str | Path,
    batch_id: str,
    sync_exports: bool = True,
    deleter=None,
    progress=None,
) -> dict:
    """为历史老批次一键补建回忆相册：独立留念 JPG 移入、有 RAW/已精选的相机 JPG 硬链接，并可选同步成片。"""
    from . import workspace

    batch = workspace.get_batch_photos(library_root, batch_id)
    rel_path = batch["rel_path"]
    shots = batch["shots"]
    mem_dir = memory_dir_for_rel(library_root, rel_path)
    memory_id = encode_memory_id(rel_path)

    mem_dir.mkdir(parents=True, exist_ok=True)
    meta = _load_meta(library_root, memory_id, rel_path=rel_path)
    items_meta = meta["items"]
    now_iso = datetime.now().isoformat(timespec="seconds")

    moved_jpg = 0
    linked_pick = 0

    lg: Ledger | None = None
    try:
        lg = ledger_for(library_root)
        op_id = lg.start_batch("backfill_memory", batch["path"], str(mem_dir), len(shots))
        for idx, s in enumerate(shots, 1):
            if progress and idx % 20 == 0:
                progress(f"补建回忆 {batch['name']}：{idx}/{len(shots)} …")
            jp = s.get("jpg_path") or ""
            if not jp:
                continue
            src_jpg = Path(jp)
            if not src_jpg.is_file():
                continue

            stem_low = src_jpg.stem.lower()
            # 如果已有对应成品在回忆里，就不再塞回未修相机 JPG
            already_edited = any(
                isinstance(v, dict)
                and v.get("role") == "edited"
                and (v.get("orig_stem") == stem_low or v.get("stem") == stem_low)
                and (mem_dir / fname).is_file()
                for fname, v in items_meta.items()
            )
            if already_edited:
                continue

            has_raw = bool(s.get("raw_path") and Path(s["raw_path"]).is_file())
            if not has_raw and not s.get("in_picked"):
                dst, op = _move_file_safe(src_jpg, mem_dir)
                moved_jpg += 1
                items_meta[dst.name.lower()] = {
                    "role": "jpg_only",
                    "stem": dst.stem.lower(),
                    "orig_stem": stem_low,
                    "source_path": str(src_jpg),
                    "orig_path": "",
                    "updated_at": now_iso,
                }
                lg.log_op(op_id, f"backfill_move:{op}", src_jpg, dst)
            else:
                dst = mem_dir / src_jpg.name
                op = _link_or_copy(src_jpg, dst)
                linked_pick += 1
                items_meta[dst.name.lower()] = {
                    "role": "pick_orig",
                    "stem": dst.stem.lower(),
                    "orig_stem": stem_low,
                    "source_path": str(src_jpg),
                    "orig_path": str(src_jpg),
                    "updated_at": now_iso,
                }
                if op in ("linked", "copied"):
                    lg.log_op(op_id, "backfill_link", src_jpg, dst)

        _save_meta(library_root, memory_id, meta)
        lg.finish_batch(op_id, moved_jpg + linked_pick)
    finally:
        if lg is not None:
            lg.close()

    sync_res = {"matched": 0, "replaced": 0, "added": 0, "ambiguous": []}
    if sync_exports:
        sync_res = sync_exports_to_memory(library_root, memory_id, deleter=deleter, progress=progress)

    return {
        "memory_id": memory_id,
        "name": batch["name"],
        "rel_path": rel_path,
        "memory_dir": str(mem_dir),
        "moved_jpg": moved_jpg,
        "linked_pick": linked_pick,
        "sync": sync_res,
    }


def sync_exports_to_memory(
    library_root: str | Path,
    memory_id: str,
    deleter=None,
    progress=None,
) -> dict:
    """从 `成片\\` 按基名+防跨年撞号规则自动同步精修成品进回忆，并安全替换旧相机 JPG。"""
    dirs = library_dirs(library_root)
    mem_dir, rel_path = resolve_memory_dir(library_root, memory_id, must_exist=True)
    batch_name = mem_dir.name
    batch_date = _batch_date_prefix(batch_name)

    meta = _load_meta(library_root, memory_id, rel_path=rel_path)
    items_meta = meta["items"]
    now_iso = datetime.now().isoformat(timespec="seconds")

    _, export_by_stem = _scan_export_files(dirs["exports"])
    picked_stems = _picked_stems_for_batch(library_root, batch_name)
    orig_raw_stems, orig_by_stem = _orig_raw_stems_for_rel(library_root, rel_path)

    mem_files = _scan_dir_images(mem_dir)
    # 待匹配的候选基名：回忆目录现有图片 + 精选目录图片（若回忆还缺某张精修原图，也一并补进成片）
    candidates_by_stem: dict[str, dict] = {}
    for p in mem_files:
        role, rec = _infer_role(p, items_meta, export_by_stem, picked_stems, orig_raw_stems)
        base_stem = rec.get("orig_stem") or _strip_export_suffix(p.stem.lower())
        shot_date = _exif_date_str(p)
        candidates_by_stem[base_stem] = {
            "stem_low": base_stem,
            "existing_path": p,
            "role": role,
            "shot_date": shot_date,
            "orig_path": rec.get("orig_path") or str(orig_by_stem.get(base_stem) or p),
        }

    for p_stem in sorted(picked_stems):
        if p_stem not in candidates_by_stem:
            orig_p = orig_by_stem.get(p_stem)
            shot_date = _exif_date_str(orig_p) if orig_p else batch_date
            candidates_by_stem[p_stem] = {
                "stem_low": p_stem,
                "existing_path": None,
                "role": "pick_orig",
                "shot_date": shot_date,
                "orig_path": str(orig_p) if orig_p else "",
            }

    matched = 0
    replaced = 0
    added = 0
    skipped_same = 0
    ambiguous: list[str] = []

    lg: Ledger | None = None
    try:
        lg = ledger_for(library_root)
        op_id = lg.start_batch("sync_exports_memory", str(dirs["exports"]), str(mem_dir), len(candidates_by_stem))
        total = len(candidates_by_stem)
        for idx, (stem_low, info) in enumerate(sorted(candidates_by_stem.items()), 1):
            if progress and idx % 15 == 0:
                progress(f"同步成片 {idx}/{total} …")
            exp, reason = _match_export_for_shot(
                stem_low, info["shot_date"], batch_name, batch_date, export_by_stem
            )
            if not exp:
                if reason == "ambiguous":
                    ambiguous.append(stem_low)
                continue

            exp_path: Path = exp["path"]
            dst = mem_dir / exp_path.name
            old_path: Path | None = info["existing_path"]

            if old_path and old_path.exists():
                try:
                    if os.path.samefile(old_path, exp_path):
                        items_meta[old_path.name.lower()] = {
                            "role": "edited",
                            "stem": old_path.stem.lower(),
                            "orig_stem": stem_low,
                            "source_path": str(exp_path),
                            "orig_path": info["orig_path"],
                            "updated_at": now_iso,
                        }
                        skipped_same += 1
                        continue
                except OSError:
                    pass
                try:
                    e_size = exp_path.stat().st_size
                    if (
                        old_path.name.lower() == dst.name.lower()
                        and old_path.stat().st_size == e_size
                        and quick_hash(old_path, e_size) == quick_hash(exp_path, e_size)
                    ):
                        items_meta[old_path.name.lower()] = {
                            "role": "edited",
                            "stem": old_path.stem.lower(),
                            "orig_stem": stem_low,
                            "source_path": str(exp_path),
                            "orig_path": info["orig_path"],
                            "updated_at": now_iso,
                        }
                        skipped_same += 1
                        continue
                except OSError:
                    pass

            if old_path and old_path.exists():
                if old_path.name.lower() == dst.name.lower():
                    _remove_memory_file_safe(old_path, deleter=deleter)
                    op = _link_or_copy(exp_path, dst)
                else:
                    op = _link_or_copy(exp_path, dst)
                    _remove_memory_file_safe(old_path, deleter=deleter)
                items_meta.pop(old_path.name.lower(), None)
                replaced += 1
            else:
                op = _link_or_copy(exp_path, dst)
                added += 1

            matched += 1
            items_meta[dst.name.lower()] = {
                "role": "edited",
                "stem": dst.stem.lower(),
                "orig_stem": stem_low,
                "source_path": str(exp_path),
                "orig_path": info["orig_path"],
                "updated_at": now_iso,
            }
            if op in ("linked", "copied"):
                lg.log_op(op_id, "sync_export_memory", exp_path, dst)

        _save_meta(library_root, memory_id, meta)
        lg.finish_batch(op_id, matched)
    finally:
        if lg is not None:
            lg.close()

    return {
        "memory_id": memory_id,
        "name": batch_name,
        "matched": matched,
        "replaced": replaced,
        "added": added,
        "skipped_same": skipped_same,
        "ambiguous": ambiguous,
    }


def add_files_to_memory(
    library_root: str | Path,
    memory_id: str,
    file_paths: list[str | Path],
    replace_existing: bool = True,
    deleter=None,
) -> dict:
    """手动将指定精修成品图片加入回忆相册，可选替换同基名的旧未修 JPG。"""
    mem_dir, rel_path = resolve_memory_dir(library_root, memory_id, must_exist=True)
    meta = _load_meta(library_root, memory_id, rel_path=rel_path)
    items_meta = meta["items"]
    now_iso = datetime.now().isoformat(timespec="seconds")

    _, orig_by_stem = _orig_raw_stems_for_rel(library_root, rel_path)
    existing_files = _scan_dir_images(mem_dir)
    existing_by_base: dict[str, list[Path]] = {}
    for ep in existing_files:
        existing_by_base.setdefault(_strip_export_suffix(ep.stem.lower()), []).append(ep)

    added = 0
    replaced = 0
    skipped = 0
    errors: list[str] = []

    for raw_p in file_paths:
        src = Path(raw_p)
        if not src.is_file() or src.suffix.lower() not in EXPORT_IMAGE_EXTS:
            errors.append(f"不支持或不存在的文件：{src.name}")
            continue
        base_stem = _strip_export_suffix(src.stem.lower())
        dst = mem_dir / src.name
        try:
            if dst.exists() and os.path.samefile(src, dst):
                skipped += 1
                continue
        except OSError:
            pass

        old_hits = existing_by_base.get(base_stem) or []
        removed_old = False
        if replace_existing and old_hits:
            for old_p in list(old_hits):
                if not old_p.exists():
                    continue
                try:
                    if os.path.samefile(old_p, src):
                        continue
                except OSError:
                    pass
                old_rec = items_meta.get(old_p.name.lower()) or {}
                if old_rec.get("role") == "edited" and old_p.name.lower() != dst.name.lower():
                    continue
                if old_p.name.lower() == dst.name.lower():
                    _remove_memory_file_safe(old_p, deleter=deleter)
                    removed_old = True
                else:
                    # 非同名替换先链接新图，成功后再移除旧图
                    pass

        try:
            op = _link_or_copy(src, dst)
        except OSError as exc:
            errors.append(f"{src.name}: {exc}")
            continue

        if replace_existing and old_hits:
            for old_p in list(old_hits):
                if not old_p.exists():
                    continue
                try:
                    if os.path.samefile(old_p, dst):
                        continue
                except OSError:
                    pass
                old_rec = items_meta.get(old_p.name.lower()) or {}
                if old_rec.get("role") == "edited":
                    continue
                _remove_memory_file_safe(old_p, deleter=deleter)
                items_meta.pop(old_p.name.lower(), None)
                removed_old = True

        if removed_old:
            replaced += 1
        elif op in ("linked", "copied"):
            added += 1
        else:
            skipped += 1

        items_meta[dst.name.lower()] = {
            "role": "edited",
            "stem": dst.stem.lower(),
            "orig_stem": base_stem,
            "source_path": str(src),
            "orig_path": str(orig_by_stem.get(base_stem) or ""),
            "updated_at": now_iso,
        }

    _save_meta(library_root, memory_id, meta)
    return {"memory_id": memory_id, "added": added, "replaced": replaced, "skipped": skipped, "errors": errors}


def _zip_datetime(path: Path) -> tuple[int, int, int, int, int, int]:
    try:
        dt = datetime.fromtimestamp(path.stat().st_mtime)
    except OSError:
        dt = datetime.now()
    if dt.year < 1980:
        return (1980, 1, 1, 0, 0, 0)
    return (dt.year, dt.month, dt.day, dt.hour, dt.minute, dt.second)


def pack_memory(
    library_root: str | Path,
    memory_id: str,
    mode: str = "slim",
    max_dim: int = 2560,
    quality: int = 82,
    shrink_edited: bool = False,
    overwrite: bool = False,
    recycle_after_pack: bool = False,
    deleter=None,
    progress=None,
) -> dict:
    """将回忆相册打包为 ZIP（默认轻度瘦身 2560px/82%/保留EXIF，精修成品默认原分辨率），校验通过后才落盘。"""
    if mode not in ("slim", "original"):
        raise ValueError("不支持的打包模式，仅支持 slim 或 original")
    max_dim = max(800, min(12000, int(max_dim)))
    quality = max(50, min(98, int(quality)))

    dirs = library_dirs(library_root)
    mem_dir, rel_path = resolve_memory_dir(library_root, memory_id, must_exist=True)
    files = _scan_dir_images(mem_dir)
    if not files:
        raise ValueError("该回忆相册里没有可打包的图片")

    meta = _load_meta(library_root, memory_id, rel_path=rel_path)
    items_meta = meta["items"]
    _, export_by_stem = _scan_export_files(dirs["exports"])
    picked_stems = _picked_stems_for_batch(library_root, mem_dir.name)
    orig_raw_stems, _ = _orig_raw_stems_for_rel(library_root, rel_path)

    base_zip = mem_dir.parent / f"{mem_dir.name}.zip"
    if base_zip.exists() and not overwrite:
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        final_zip = mem_dir.parent / f"{mem_dir.name}_{stamp}.zip"
    else:
        final_zip = base_zip
    final_zip.parent.mkdir(parents=True, exist_ok=True)
    tmp_zip = final_zip.with_name(
        f".{final_zip.name}.{os.getpid()}.{threading.get_ident()}.{uuid.uuid4().hex[:6]}.tmp"
    )

    src_bytes = 0
    slim_count = 0
    orig_count = 0
    used_names: set[str] = set()
    records: list[tuple[str, str, int, int]] = []

    try:
        with zipfile.ZipFile(tmp_zip, "w", compression=zipfile.ZIP_STORED) as zf:
            total = len(files)
            for idx, p in enumerate(files, 1):
                if progress and (idx == 1 or idx % 5 == 0 or idx == total):
                    progress(f"正在打包 {idx}/{total}：{p.name}")
                role, _ = _infer_role(p, items_meta, export_by_stem, picked_stems, orig_raw_stems)
                do_slim = (mode == "slim") and (shrink_edited or role != "edited")

                orig_size = p.stat().st_size
                src_bytes += orig_size

                if do_slim:
                    data = imaging.slim_jpeg_bytes(p, max_dim=max_dim, quality=quality)
                    out_name = p.name if p.suffix.lower() in (".jpg", ".jpeg") else f"{p.stem}.jpg"
                    slim_count += 1
                    tag = "瘦身"
                else:
                    data = p.read_bytes()
                    out_name = p.name
                    orig_count += 1
                    tag = "原图"

                if out_name.lower() in used_names:
                    stem_n = Path(out_name).stem
                    ext_n = Path(out_name).suffix
                    n = 1
                    while f"{stem_n}_{n}{ext_n}".lower() in used_names:
                        n += 1
                    out_name = f"{stem_n}_{n}{ext_n}"
                used_names.add(out_name.lower())

                arcname = f"{mem_dir.name}/{out_name}"
                zi = zipfile.ZipInfo(arcname, date_time=_zip_datetime(p))
                zi.compress_type = zipfile.ZIP_STORED
                zf.writestr(zi, data)
                records.append((p.name, tag, orig_size, len(data)))

        if progress:
            progress("正在校验压缩包完整性…")
        with zipfile.ZipFile(tmp_zip, "r") as zf:
            bad = zf.testzip()
            infos = zf.infolist()
            if bad is not None or len(infos) != len(files) or any(i.file_size <= 0 for i in infos):
                raise RuntimeError(f"压缩包完整性校验失败（异常条目：{bad or '数量不匹配'}），未改动任何原文件")

        os.replace(tmp_zip, final_zip)
    except Exception:
        try:
            tmp_zip.unlink(missing_ok=True)
        except OSError:
            pass
        raise

    zip_bytes = final_zip.stat().st_size
    saved_bytes = max(0, src_bytes - zip_bytes)
    saved_pct = round(saved_bytes * 100.0 / src_bytes, 1) if src_bytes > 0 else 0.0

    # 写 CSV 报告与台账记录
    out_dir = report_dir(library_root)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    rep_path = out_dir / f"打包回忆_{mem_dir.name}_{stamp}.csv"
    with rep_path.open("w", newline="", encoding="utf-8-sig") as fh:
        writer = csv.writer(fh)
        writer.writerow(["原文件名", "打包方式", "原大小(字节)", "包内大小(字节)"])
        for row in records:
            writer.writerow(row)

    meta["packs"].append({
        "zip_name": final_zip.name,
        "zip_path": str(final_zip),
        "mode": mode,
        "max_dim": max_dim,
        "quality": quality,
        "shrink_edited": shrink_edited,
        "count": len(files),
        "src_bytes": src_bytes,
        "zip_bytes": zip_bytes,
        "created_at": datetime.now().isoformat(timespec="seconds"),
    })
    _save_meta(library_root, memory_id, meta)

    lg: Ledger | None = None
    try:
        lg = ledger_for(library_root)
        op_id = lg.start_batch("pack_memory", str(mem_dir), str(final_zip), len(files))
        lg.log_op(op_id, f"pack_memory:{mode}", mem_dir, final_zip, note=f"{len(files)}张")
        lg.finish_batch(op_id, len(files))
    except Exception:
        pass
    finally:
        if lg is not None:
            lg.close()

    recycled_count = 0
    if recycle_after_pack:
        try:
            auto_backup_meta(library_root, keep=5)
        except OSError:
            pass
        mem_root_resolved = mem_dir.resolve()
        targets = [p for p in files if p.resolve().is_relative_to(mem_root_resolved)]
        if targets:
            if progress:
                progress(f"校验通过，正在将 {len(targets)} 张回忆散图移入回收站…")
            ok, _errs = (deleter or recycle_paths)(targets)
            recycled_count = ok
            # 若目录里已无任何文件，安全清理空目录（同级 .zip 不受影响）
            try:
                if not any(mem_dir.iterdir()):
                    mem_dir.rmdir()
            except OSError:
                pass

    return {
        "memory_id": memory_id,
        "name": mem_dir.name,
        "rel_path": rel_path,
        "zip_path": str(final_zip),
        "zip_name": final_zip.name,
        "mode": mode,
        "max_dim": max_dim,
        "quality": quality,
        "shrink_edited": shrink_edited,
        "count": len(files),
        "slim_count": slim_count,
        "orig_count": orig_count,
        "src_bytes": src_bytes,
        "src_human": media.human_size(src_bytes),
        "zip_bytes": zip_bytes,
        "zip_human": media.human_size(zip_bytes),
        "saved_bytes": saved_bytes,
        "saved_human": media.human_size(saved_bytes),
        "saved_pct": saved_pct,
        "verified": True,
        "recycled_count": recycled_count,
        "report_path": str(rep_path),
    }


def _discover_memory_entries(memories_root: Path) -> list[dict]:
    """扫描 `回忆\\` 下全部相册目录与同级已生成的 ZIP 包（支持仅有 ZIP 无散图的历史相册）。"""
    if not memories_root.is_dir():
        return []
    entries_by_rel: dict[str, dict] = {}

    def ensure_entry(rel: str, name: str, year: str, path: Path) -> dict:
        rec = entries_by_rel.get(rel)
        if rec is None:
            rec = {
                "rel_path": rel,
                "name": name,
                "year": year,
                "dir_path": path,
                "dir_exists": path.is_dir(),
                "zips": [],
            }
            entries_by_rel[rel] = rec
        return rec

    def scan_level(parent: Path, year: str) -> None:
        try:
            children = sorted(parent.iterdir(), key=lambda p: p.name.lower())
        except OSError:
            return
        for child in children:
            if child.name.startswith(".") or child.name in media.SKIP_DIRS:
                continue
            if child.is_dir():
                if not year and _is_year_dir(child.name):
                    scan_level(child, child.name)
                else:
                    rel = f"{year}/{child.name}" if year else child.name
                    rec = ensure_entry(rel, child.name, year, child)
                    rec["dir_exists"] = True
            elif child.is_file() and child.suffix.lower() == ".zip":
                m = _ZIP_TS_RE.match(child.stem)
                base_name = m.group(1) if m else child.stem
                rel = f"{year}/{base_name}" if year else base_name
                rec = ensure_entry(rel, base_name, year, parent / base_name)
                try:
                    st = child.stat()
                    rec["zips"].append({
                        "name": child.name,
                        "path": str(child),
                        "size": st.st_size,
                        "size_human": media.human_size(st.st_size),
                        "mtime_iso": datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d %H:%M"),
                    })
                except OSError:
                    pass

    scan_level(memories_root, "")
    return list(entries_by_rel.values())


def list_memories(library_root: str | Path) -> dict:
    """列出全部旅游回忆相册（含 ZIP 归档包与可同步成片提醒）以及可补建的旧批次。"""
    dirs = library_dirs(library_root)
    memories_root = dirs["memories"]
    _, export_by_stem = _scan_export_files(dirs["exports"])
    entries = _discover_memory_entries(memories_root)

    items: list[dict] = []
    for ent in entries:
        rel_path = ent["rel_path"]
        mem_id = encode_memory_id(rel_path)
        mem_dir: Path = ent["dir_path"]
        meta = _load_meta(library_root, mem_id, rel_path=rel_path)
        items_meta = meta["items"]
        picked_stems = _picked_stems_for_batch(library_root, ent["name"])
        orig_raw_stems, _ = _orig_raw_stems_for_rel(library_root, rel_path)
        batch_date = _batch_date_prefix(ent["name"])

        files = _scan_dir_images(mem_dir) if ent["dir_exists"] else []
        edited_cnt = 0
        pick_orig_cnt = 0
        jpg_only_cnt = 0
        total_bytes = 0
        cover_path = ""
        pending_exports = 0

        for p in files:
            try:
                total_bytes += p.stat().st_size
            except OSError:
                pass
            role, rec = _infer_role(p, items_meta, export_by_stem, picked_stems, orig_raw_stems)
            if role == "edited":
                edited_cnt += 1
                if not cover_path:
                    cover_path = str(p)
            elif role == "pick_orig":
                pick_orig_cnt += 1
            else:
                jpg_only_cnt += 1

            if role != "edited":
                base_stem = rec.get("orig_stem") or _strip_export_suffix(p.stem.lower())
                if base_stem in export_by_stem:
                    exp, _ = _match_export_for_shot(base_stem, "", ent["name"], batch_date, export_by_stem)
                    if exp:
                        pending_exports += 1

        if not cover_path and files:
            cover_path = str(files[0])

        zips = sorted(ent["zips"], key=lambda z: z["mtime_iso"], reverse=True)
        items.append({
            "id": mem_id,
            "name": ent["name"],
            "rel_path": rel_path,
            "year": ent["year"],
            "path": str(mem_dir),
            "dir_exists": ent["dir_exists"],
            "cover_path": cover_path,
            "total_count": len(files),
            "edited_count": edited_cnt,
            "pick_orig_count": pick_orig_cnt,
            "jpg_only_count": jpg_only_cnt,
            "total_bytes": total_bytes,
            "total_human": media.human_size(total_bytes),
            "zips": zips,
            "zip_count": len(zips),
            "pending_exports_count": pending_exports,
        })

    items.sort(key=lambda x: x["name"].lower(), reverse=True)
    return {
        "memories_dir": str(memories_root),
        "items": items,
        "unbackfilled": list_unbackfilled_batches(library_root),
    }


def get_memory_photos(library_root: str | Path, memory_id: str) -> dict:
    """获取单个回忆相册的详细照片列表、角色标签、原片对照路径与 ZIP 归档信息。"""
    dirs = library_dirs(library_root)
    mem_dir, rel_path = resolve_memory_dir(library_root, memory_id, must_exist=False)
    batch_name = mem_dir.name
    batch_date = _batch_date_prefix(batch_name)

    meta = _load_meta(library_root, memory_id, rel_path=rel_path)
    items_meta = meta["items"]
    _, export_by_stem = _scan_export_files(dirs["exports"])
    picked_stems = _picked_stems_for_batch(library_root, batch_name)
    orig_raw_stems, orig_by_stem = _orig_raw_stems_for_rel(library_root, rel_path)

    files = _scan_dir_images(mem_dir)
    photos: list[dict] = []
    pending_exports = 0

    for p in files:
        role, rec = _infer_role(p, items_meta, export_by_stem, picked_stems, orig_raw_stems)
        base_stem = rec.get("orig_stem") or _strip_export_suffix(p.stem.lower())
        item = media.make_item(p, with_exif=True)
        info = item.exif if item else None
        taken = (info.dt if info and info.dt else None) or (item.taken if item else datetime.now())
        try:
            size = p.stat().st_size
        except OSError:
            size = 0

        orig_path = rec.get("orig_path") or ""
        if orig_path and not Path(orig_path).is_file():
            orig_path = ""
        if not orig_path and role == "edited" and base_stem in orig_by_stem:
            orig_path = str(orig_by_stem[base_stem])
        if orig_path:
            try:
                if os.path.samefile(p, orig_path):
                    orig_path = ""
            except OSError:
                pass

        if role != "edited" and base_stem in export_by_stem:
            exp, _ = _match_export_for_shot(base_stem, taken.strftime("%Y-%m-%d"), batch_name, batch_date, export_by_stem)
            if exp:
                pending_exports += 1

        photos.append({
            "name": p.name,
            "stem": p.stem,
            "path": str(p),
            "size": size,
            "size_human": media.human_size(size),
            "role": role,
            "taken_ts": taken.timestamp(),
            "taken_iso": taken.strftime("%Y-%m-%d %H:%M:%S"),
            "orig_path": orig_path,
            "exif": _serialize_exif(info),
        })

    photos.sort(key=lambda x: (x["taken_ts"], x["name"].lower()))

    zips = []
    if mem_dir.parent.is_dir():
        for zp in sorted(mem_dir.parent.glob(f"{batch_name}*.zip"), key=lambda x: x.stat().st_mtime, reverse=True):
            m = _ZIP_TS_RE.match(zp.stem)
            if (m.group(1) if m else zp.stem) != batch_name:
                continue
            st = zp.stat()
            zips.append({
                "name": zp.name,
                "path": str(zp),
                "size": st.st_size,
                "size_human": media.human_size(st.st_size),
                "mtime_iso": datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d %H:%M"),
            })

    default_zip = mem_dir.parent / f"{batch_name}.zip"
    return {
        "memory_id": memory_id,
        "name": batch_name,
        "rel_path": rel_path,
        "path": str(mem_dir),
        "dir_exists": mem_dir.is_dir(),
        "default_zip_path": str(default_zip),
        "zip_exists": default_zip.is_file(),
        "zips": zips,
        "pending_exports_count": pending_exports,
        "photos": photos,
    }


def _serialize_exif(info) -> dict:
    if not info:
        return {
            "camera": "",
            "lens": "",
            "focal": "",
            "focal_display": "",
            "fnumber": "",
            "exposure": "",
            "iso": 0,
            "width": 0,
            "height": 0,
        }
    return {
        "camera": info.camera or "",
        "lens": info.lens or "",
        "focal": info.focal or info.focal35 or "",
        "focal_display": info.focal_display or info.focal or "",
        "fnumber": info.fnumber or "",
        "exposure": info.exposure or "",
        "iso": int(info.iso or 0),
        "width": int(info.width or 0),
        "height": int(info.height or 0),
    }


def _load_exports_cache(path: Path) -> dict[str, dict]:
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_exports_cache(path: Path, data: dict[str, dict]) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, path)
    except OSError:
        pass


def _build_orig_index(originals_dir: Path) -> dict[str, list[dict]]:
    index: dict[str, list[dict]] = {}
    if not originals_dir.is_dir():
        return index
    for p in media.walk_media(originals_dir, recursive=True):
        kind = media.classify(p)
        if kind not in (media.KIND_KEEPER, media.KIND_RAW):
            continue
        batch_dir = p.parent
        index.setdefault(p.stem.lower(), []).append({
            "path": p,
            "is_jpg": kind == media.KIND_KEEPER,
            "batch_name": batch_dir.name,
            "batch_date": _batch_date_prefix(batch_dir.name),
        })
    return index


def _find_orig_for_export(rec: dict, taken_date: str, orig_index: dict[str, list[dict]]) -> str:
    cands = orig_index.get(rec["base_stem"]) or []
    if not cands:
        return ""

    # 优先选 JPG，同组再按目录名/日期消歧
    def pick_best(pool: list[dict]) -> Path:
        jpgs = [c for c in pool if c["is_jpg"]]
        return (jpgs[0] if jpgs else pool[0])["path"]

    rel_low = rec["rel_path"].lower()
    folder_hits = [c for c in cands if c["batch_name"].lower() in rel_low]
    if folder_hits:
        return str(pick_best(folder_hits))

    if taken_date:
        date_hits = [c for c in cands if c["batch_date"] == taken_date]
        if date_hits:
            return str(pick_best(date_hits))
        exif_hits = [c for c in cands if _exif_date_str(c["path"]) == taken_date]
        if exif_hits:
            return str(pick_best(exif_hits))

    if len({norm(c["path"].parent) for c in cands}) == 1:
        return str(pick_best(cands))
    return ""


def list_exports(library_root: str | Path) -> dict:
    """扫描 `成片\\` 下全部已有精修成品（增量缓存 EXIF + 原片对照 + 所属回忆相册状态）。"""
    dirs = library_dirs(library_root)
    exports_dir = dirs["exports"]
    raw_items, _ = _scan_export_files(exports_dir)
    orig_index = _build_orig_index(dirs["originals"])

    # 快速建立已有回忆相册中的文件集合（按 norm 路径和文件名+大小识别）
    mem_inodes: set[tuple[int, int]] = set()
    for ent in _discover_memory_entries(dirs["memories"]):
        if not ent["dir_exists"]:
            continue
        for mp in _scan_dir_images(ent["dir_path"]):
            try:
                st = mp.stat()
                if st.st_ino:
                    mem_inodes.add((st.st_dev, st.st_ino))
            except OSError:
                pass

    cache_file = meta_root(library_root) / "exports_cache.json"
    cache = _load_exports_cache(cache_file)
    new_cache: dict[str, dict] = {}
    dirty = False

    folder_counts: dict[str, int] = {}
    years_set: set[str] = set()
    total_bytes = 0
    out_items: list[dict] = []

    for rec in raw_items:
        p: Path = rec["path"]
        key = norm(p)
        cached = cache.get(key)
        if cached and cached.get("mtime_ns") == rec["mtime_ns"] and cached.get("size") == rec["size"]:
            meta_info = cached
        else:
            info = media.file_exif(p)
            taken = (info.dt if info and info.dt else None) or datetime.fromtimestamp(rec["mtime"])
            ex_dict = _serialize_exif(info)
            if (not ex_dict["width"] or not ex_dict["height"]) and p.suffix.lower() in EXPORT_IMAGE_EXTS:
                try:
                    from PIL import Image
                    with Image.open(p) as im:
                        ex_dict["width"], ex_dict["height"] = im.size
                except Exception:
                    pass
            meta_info = {
                "mtime_ns": rec["mtime_ns"],
                "size": rec["size"],
                "taken_ts": taken.timestamp(),
                "taken_iso": taken.strftime("%Y-%m-%d %H:%M:%S"),
                "taken_date": taken.strftime("%Y-%m-%d"),
                "year": f"{taken.year:04d}",
                "exif": ex_dict,
            }
            dirty = True
        new_cache[key] = meta_info

        total_bytes += rec["size"]
        folder_counts[rec["folder"]] = folder_counts.get(rec["folder"], 0) + 1
        if meta_info.get("year"):
            years_set.add(meta_info["year"])

        in_memories = False
        try:
            st = p.stat()
            if st.st_ino and (st.st_dev, st.st_ino) in mem_inodes:
                in_memories = True
        except OSError:
            pass

        orig_path = _find_orig_for_export(rec, meta_info.get("taken_date", ""), orig_index)
        out_items.append({
            "name": rec["name"],
            "stem": rec["stem"],
            "rel_path": rec["rel_path"],
            "folder": rec["folder"],
            "path": str(p),
            "size": rec["size"],
            "size_human": media.human_size(rec["size"]),
            "taken_ts": meta_info["taken_ts"],
            "taken_iso": meta_info["taken_iso"],
            "year": meta_info.get("year", ""),
            "exif": meta_info.get("exif") or {},
            "orig_path": orig_path,
            "in_memories": in_memories,
        })

    if dirty or len(new_cache) != len(cache):
        _save_exports_cache(cache_file, new_cache)

    out_items.sort(key=lambda x: (x["taken_ts"], x["name"].lower()), reverse=True)
    folders = [{"name": k, "count": v} for k, v in sorted(folder_counts.items(), key=lambda kv: kv[0].lower())]
    return {
        "exports_dir": str(exports_dir),
        "total": len(out_items),
        "total_bytes": total_bytes,
        "total_human": media.human_size(total_bytes),
        "folders": folders,
        "years": sorted(years_set, reverse=True),
        "items": out_items,
    }
