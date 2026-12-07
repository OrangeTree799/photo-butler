"""导入整理：按拍摄时间分组、建日期文件夹、复制并校验、写台账。"""

from __future__ import annotations

import os
import shutil
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

from . import media
from .fsutils import quick_hash
from .ledger import Ledger, report_dir
from .media import FileItem, human_size


def safe_name(text: str) -> str:
    text = (text or "").strip()
    for ch in '<>:"/\\|?*\r\n\t':
        text = text.replace(ch, "_")
    text = text.strip(" .")
    return text or "未命名"


@dataclass
class ImportOptions:
    copy_only: bool = True          # True=复制（卡上留底），False=移动
    verify: bool = True             # 复制后逐个校验
    rename_files: bool = False      # 统一改成 20261028_143012_0001.NEF
    gap_hours: float = 4.0          # 同一日期内，间隔超过这个小时数就拆成 _02
    tz_shift: float = 0.0           # 相机时钟偏移修正（小时）
    backup_root: Path | None = None  # 第二份备份目录
    recursive: bool = True


@dataclass
class Group:
    key: str
    name: str
    start: datetime
    end: datetime
    items: list[FileItem] = field(default_factory=list)

    @property
    def count(self) -> int:
        return len(self.items)

    @property
    def raw_count(self) -> int:
        return sum(1 for i in self.items if i.kind == media.KIND_RAW)

    @property
    def keeper_count(self) -> int:
        return sum(1 for i in self.items if i.kind == media.KIND_KEEPER)

    @property
    def video_count(self) -> int:
        return sum(1 for i in self.items if i.kind == media.KIND_VIDEO)

    @property
    def size(self) -> int:
        return sum(i.size for i in self.items)

    @property
    def span(self) -> str:
        if self.start.date() != self.end.date():
            return f"{self.start:%m-%d %H:%M} → {self.end:%m-%d %H:%M}"
        return f"{self.start:%H:%M} → {self.end:%H:%M}"


def _effective(item: FileItem, tz_shift: float) -> datetime:
    return media.shift_time(item.taken or item.mtime, tz_shift)


def build_groups(items: list[FileItem], opts: ImportOptions) -> list[Group]:
    usable = [i for i in items if i.kind in (media.KIND_RAW, media.KIND_KEEPER, media.KIND_VIDEO)]
    usable.sort(key=lambda i: (_effective(i, opts.tz_shift), str(i.path).lower()))
    groups: list[Group] = []
    gap = timedelta(hours=opts.gap_hours) if opts.gap_hours and opts.gap_hours > 0 else None
    current: list[FileItem] = []
    for item in usable:
        if current:
            prev_dt = _effective(current[-1], opts.tz_shift)
            this_dt = _effective(item, opts.tz_shift)
            if this_dt.date() != prev_dt.date() or (gap and this_dt - prev_dt > gap):
                groups.append(_make_group(current, opts))
                current = []
        current.append(item)
    if current:
        groups.append(_make_group(current, opts))

    # 同一天多个场次时，默认名字加 _02、_03，用户可在预览里改
    seen: dict[str, int] = {}
    for group in groups:
        base = group.name
        seen[base] = seen.get(base, 0) + 1
        if seen[base] > 1:
            group.name = f"{base}_{seen[base]:02d}"
    return groups


def _make_group(items: list[FileItem], opts: ImportOptions) -> Group:
    times = [_effective(i, opts.tz_shift) for i in items]
    start, end = min(times), max(times)
    name = f"{start:%Y-%m-%d}"
    return Group(key=f"{start:%Y%m%d%H%M%S}-{len(items)}", name=name, start=start, end=end, items=items)


def ensure_unique_group_names(groups: list[Group]) -> None:
    used: set[str] = set()
    for group in groups:
        base = safe_name(group.name)
        name = base
        n = 2
        while name.lower() in used:
            name = f"{base}_{n:02d}"
            n += 1
        group.name = name
        used.add(name.lower())


def target_dir(root: str | Path, group: Group) -> Path:
    return Path(root) / f"{group.start.year:04d}" / group.name


@dataclass
class ImportReport:
    batch: str = ""
    total: int = 0
    copied: int = 0
    moved: int = 0
    skipped_existing: int = 0
    skipped_duplicate: int = 0
    failed: int = 0
    backed_up: int = 0
    bytes_copied: int = 0
    folders: list[Path] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    report_path: Path | None = None
    verified_sources: list[dict] = field(default_factory=list)

    def summary(self) -> str:
        lines = [
            f"共 {self.total} 个文件",
            f"新导入 {self.copied + self.moved}（复制 {self.copied} / 移动 {self.moved}）",
            f"跳过：已存在 {self.skipped_existing}，重复 {self.skipped_duplicate}",
            f"失败 {self.failed}",
            f"写入 {human_size(self.bytes_copied)}，共 {len(self.folders)} 个文件夹",
        ]
        if self.backed_up:
            lines.append(f"备份 {self.backed_up} 个文件")
        return "\n".join(lines)


def _unique_target(dst: Path, qh: str, size: int, taken: set[str] | None = None) -> tuple[Path | None, str]:
    """返回 (可用路径, 状态)。状态：ok / exists_same / renamed / full。"""
    taken = taken or set()

    def free(path: Path) -> bool:
        return not path.exists() and os.path.normcase(str(path)) not in taken

    if free(dst):
        return dst, "ok"
    try:
        if dst.exists() and dst.stat().st_size == size and quick_hash(dst) == qh:
            return dst, "exists_same"
    except OSError:
        pass
    stem, suffix = dst.stem, dst.suffix
    for n in range(1, 1000):
        cand = dst.with_name(f"{stem}_{n}{suffix}")
        if free(cand):
            return cand, "renamed"
    return None, "full"


def execute(
    groups: list[Group],
    root: str | Path,
    opts: ImportOptions,
    ledger: Ledger,
    progress=None,
    all_items: list[FileItem] | None = None,
) -> ImportReport:
    root = Path(root)
    report = ImportReport()
    ensure_unique_group_names(groups)
    total = sum(g.count for g in groups)
    report.total = total
    batch = ledger.start_batch("move" if not opts.copy_only else "copy", "", str(root), total)
    report.batch = batch

    # 配对信息：同目录同基名才算一对
    pair_index: dict[tuple[str, str], list[FileItem]] = {}
    for item in (all_items or [i for g in groups for i in g.items]):
        key = (os.path.normcase(str(item.path.parent)), item.stem.lower())
        pair_index.setdefault(key, []).append(item)

    def is_paired(item: FileItem) -> bool:
        if item.kind != media.KIND_RAW:
            return False
        peers = pair_index.get((os.path.normcase(str(item.path.parent)), item.stem.lower()), [])
        return any(p.kind == media.KIND_KEEPER for p in peers)

    # 侧车文件：按 (目录, 基名) 索引
    sidecars: dict[tuple[str, str], list[Path]] = {}
    if all_items:
        for item in all_items:
            if item.kind == media.KIND_SIDECAR:
                sidecars.setdefault(
                    (os.path.normcase(str(item.path.parent)), item.stem.lower()), []
                ).append(item.path)

    done = 0
    used: set[str] = set()
    for group in groups:
        folder = target_dir(root, group)
        try:
            folder.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            report.failed += group.count
            report.errors.append(f"无法创建 {folder}: {exc}")
            done += group.count
            continue
        report.folders.append(folder)
        counter = 0
        stem_seq: dict[str, int] = {}
        for item in sorted(group.items, key=lambda i: (_effective(i, opts.tz_shift), i.name.lower())):
            done += 1
            if progress and (done % 10 == 0 or done == total):
                progress(f"导入中 {done}/{total} …")
            # RAW 和 JPG 必须用同一个序号，才能在改名后还配得上对
            key = item.stem.lower()
            if key not in stem_seq:
                counter += 1
                stem_seq[key] = counter
            seq = stem_seq[key]
            try:
                qh = quick_hash(item.path, item.size)
            except OSError as exc:
                report.failed += 1
                report.errors.append(f"读取失败 {item.path}: {exc}")
                continue

            if ledger.has_hash(qh, item.size):
                report.skipped_duplicate += 1
                ledger.log_op(batch, "skip_duplicate", item.path, note="台账中已有")
                continue

            if opts.rename_files and item.taken:
                dt = _effective(item, opts.tz_shift)
                dst_name = f"{dt:%Y%m%d_%H%M%S}_{seq:04d}{item.path.suffix}"
            else:
                dst_name = item.name
            dst, status = _unique_target(folder / dst_name, qh, item.size, used)
            if dst is None:
                report.failed += 1
                report.errors.append(f"同名文件过多，跳过 {item.name}")
                continue
            if status == "exists_same":
                report.skipped_existing += 1
                ledger.add_file(batch, item.path, dst, item.kind, qh, item.size,
                                1 if is_paired(item) else 0)
                if opts.copy_only and dst.is_file():
                    report.verified_sources.append({
                        "src": str(item.path),
                        "dst": str(dst),
                        "matched_dst": str(dst),
                        "size": item.size,
                        "date": f"{group.start:%Y-%m-%d}",
                        "group_key": group.key,
                        "kind_status": "verified_on_disk",
                    })
                continue
            used.add(os.path.normcase(str(dst)))

            try:
                tmp = dst.with_name(dst.name + ".part")
                shutil.copy2(item.path, tmp)
                if opts.verify:
                    if tmp.stat().st_size != item.size or quick_hash(tmp) != qh:
                        tmp.unlink(missing_ok=True)
                        raise OSError("校验不一致")
                os.replace(tmp, dst)
            except OSError as exc:
                report.failed += 1
                report.errors.append(f"复制失败 {item.path.name}: {exc}")
                continue

            if opts.copy_only:
                report.copied += 1
                if opts.verify or dst.is_file():
                    report.verified_sources.append({
                        "src": str(item.path),
                        "dst": str(dst),
                        "matched_dst": str(dst),
                        "size": item.size,
                        "date": f"{group.start:%Y-%m-%d}",
                        "group_key": group.key,
                        "kind_status": "verified_on_disk",
                    })
            else:
                try:
                    item.path.unlink()
                except OSError as exc:
                    report.errors.append(f"已复制但删不掉源文件 {item.path.name}: {exc}")
                report.moved += 1
            report.bytes_copied += item.size
            ledger.add_file(batch, item.path, dst, item.kind, qh, item.size,
                            1 if is_paired(item) else 0)
            ledger.log_op(batch, "copy" if opts.copy_only else "move", item.path, dst)

            # 侧车文件跟着走
            for sc in sidecars.get((os.path.normcase(str(item.path.parent)), item.stem.lower()), []):
                sc_dst = folder / (dst.stem + sc.suffix.lower())
                try:
                    if not sc_dst.exists():
                        shutil.copy2(sc, sc_dst)
                        sc_dst_size = sc_dst.stat().st_size
                        if opts.verify and sc_dst_size != sc.stat().st_size:
                            raise OSError("侧车校验不一致")
                except OSError as exc:
                    report.errors.append(f"侧车复制失败 {sc.name}: {exc}")

            if opts.backup_root:
                try:
                    rel = dst.relative_to(root)
                    backup_dst = Path(opts.backup_root) / rel
                    backup_dst.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(dst, backup_dst)
                    if opts.verify and backup_dst.stat().st_size != dst.stat().st_size:
                        raise OSError("备份校验不一致")
                    report.backed_up += 1
                except (OSError, ValueError) as exc:
                    report.errors.append(f"备份失败 {dst.name}: {exc}")

    ledger.finish_batch(batch, done)
    report.report_path = write_report(report, root)
    return report


def write_report(report: ImportReport, root: str | Path) -> Path:
    out_dir = report_dir(root)
    path = out_dir / f"导入报告_{datetime.now():%Y%m%d_%H%M%S}.txt"
    lines = [
        f"导入时间：{datetime.now():%Y-%m-%d %H:%M:%S}",
        f"批次：{report.batch}",
        report.summary(),
        "",
        "文件夹：",
    ]
    lines += [f"  {p}" for p in report.folders]
    if report.errors:
        lines += ["", "问题："] + [f"  {e}" for e in report.errors[:500]]
    path.write_text("\n".join(lines), encoding="utf-8")
    return path


def _index_library_sizes(originals_dir: Path, progress=None) -> dict[int, list[Path]]:
    """仅用 os.scandir 读取文件大小建立索引，跳过隐藏/元数据目录。"""
    size_map: dict[int, list[Path]] = {}
    if not originals_dir.is_dir():
        return size_map
    stack = [originals_dir]
    scanned = 0
    while stack:
        cur = stack.pop()
        try:
            with os.scandir(cur) as it:
                for entry in it:
                    name = entry.name
                    if name.startswith("."):
                        continue
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            stack.append(Path(entry.path))
                        elif entry.is_file(follow_symlinks=False):
                            sz = entry.stat(follow_symlinks=False).st_size
                            size_map.setdefault(sz, []).append(Path(entry.path))
                            scanned += 1
                            if progress and scanned % 500 == 0:
                                progress(f"正在索引电脑图库大小（{scanned} 个文件）…")
                    except OSError:
                        continue
        except OSError:
            continue
    return size_map


def verify_sources_against_library(
    groups: list[Group],
    library_root: str | Path,
    ledger: Ledger,
    progress=None,
) -> dict:
    """快速核实扫描分组中的源文件哪些已在电脑图库实盘存在、哪些仅在台账历史中有记录。"""
    from .config import library_dirs

    originals = library_dirs(library_root)["originals"]
    if progress:
        progress("正在索引电脑图库文件…")
    size_map = _index_library_sizes(originals, progress=progress)

    lib_hash_cache: dict[str, str] = {}

    def _lib_hash(p: Path, size: int) -> str | None:
        key = os.path.normcase(str(p))
        if key not in lib_hash_cache:
            try:
                lib_hash_cache[key] = quick_hash(p, size)
            except OSError:
                return None
        return lib_hash_cache[key]

    verified_files: list[dict] = []
    ledger_only_files: list[dict] = []
    groups_summary: list[dict] = []
    new_count = 0
    total_items = sum(g.count for g in groups)
    checked = 0

    for g in groups:
        date_str = f"{g.start:%Y-%m-%d}"
        g_verified = 0
        g_verified_size = 0
        g_ledger = 0
        g_ledger_size = 0
        g_new = 0
        for item in g.items:
            checked += 1
            if progress and (checked % 25 == 0 or checked == total_items):
                progress(f"正在核实指纹 {checked}/{total_items} …")
            if not item.path.is_file():
                continue

            cands = size_map.get(item.size)
            qh: str | None = None
            matched_dst: Path | None = None
            if cands:
                try:
                    qh = quick_hash(item.path, item.size)
                except OSError:
                    continue
                item_norm = os.path.normcase(os.path.abspath(str(item.path)))
                for cand in cands:
                    if os.path.normcase(os.path.abspath(str(cand))) == item_norm:
                        continue
                    try:
                        if os.path.samefile(item.path, cand):
                            continue
                    except OSError:
                        pass
                    if _lib_hash(cand, item.size) == qh:
                        matched_dst = cand
                        break

            if matched_dst is not None:
                verified_files.append({
                    "src": str(item.path),
                    "name": item.name,
                    "dst": str(matched_dst),
                    "matched_dst": str(matched_dst),
                    "size": item.size,
                    "size_human": human_size(item.size),
                    "date": date_str,
                    "group_key": g.key,
                    "kind_status": "verified_on_disk",
                })
                g_verified += 1
                g_verified_size += item.size
                continue

            if qh is None:
                try:
                    qh = quick_hash(item.path, item.size)
                except OSError:
                    continue
            st = ledger.find_hash_status(qh, item.size)
            if st is not None:
                ledger_only_files.append({
                    "src": str(item.path),
                    "name": item.name,
                    "dst": "",
                    "matched_dst": "",
                    "size": item.size,
                    "size_human": human_size(item.size),
                    "date": date_str,
                    "group_key": g.key,
                    "kind_status": "ledger_only",
                    "ledger_state": st,
                })
                g_ledger += 1
                g_ledger_size += item.size
            else:
                g_new += 1
                new_count += 1

        groups_summary.append({
            "key": g.key,
            "date": date_str,
            "name": g.name,
            "total": g.count,
            "verified_count": g_verified,
            "verified_size": g_verified_size,
            "verified_size_human": human_size(g_verified_size),
            "ledger_only_count": g_ledger,
            "ledger_only_size": g_ledger_size,
            "ledger_only_size_human": human_size(g_ledger_size),
            "new_count": g_new,
        })

    all_cleanable = verified_files + ledger_only_files
    drives = sorted({os.path.splitdrive(os.path.abspath(f["src"]))[0].upper() for f in all_cleanable if os.path.splitdrive(os.path.abspath(f["src"]))[0]})
    has_removable = any(media.is_removable_path(f["src"]) for f in all_cleanable)
    v_size = sum(f["size"] for f in verified_files)
    l_size = sum(f["size"] for f in ledger_only_files)

    return {
        "verified_files": verified_files,
        "ledger_only_files": ledger_only_files,
        "groups_summary": groups_summary,
        "verified_count": len(verified_files),
        "verified_size": v_size,
        "verified_size_human": human_size(v_size),
        "ledger_only_count": len(ledger_only_files),
        "ledger_only_size": l_size,
        "ledger_only_size_human": human_size(l_size),
        "new_count": new_count,
        "has_removable": has_removable,
        "drives": drives,
    }


def delete_verified_sources(
    targets: list[dict],
    allowed_roots: list[str | Path],
    library_root: str | Path,
    ledger: Ledger | None = None,
    deleter=None,
    removable_checker=None,
    progress=None,
) -> dict:
    """按五重安全护栏删除已核验源片：仅删白名单内单个媒体文件，绝不碰目录及其他文件。"""
    from .recycle import recycle_paths

    del_fn = deleter or recycle_paths
    rem_fn = removable_checker or media.is_removable_path

    root_prefixes: list[str] = []
    for r in allowed_roots or []:
        r_abs = os.path.normcase(os.path.abspath(str(r)))
        if r_abs:
            root_prefixes.append(r_abs if r_abs.endswith(os.sep) else r_abs + os.sep)

    lib_abs = os.path.normcase(os.path.abspath(str(library_root))) if library_root else ""
    lib_prefix = (lib_abs if lib_abs.endswith(os.sep) else lib_abs + os.sep) if lib_abs else ""

    deleted_paths: list[str] = []
    errors: list[str] = []
    recycled = 0
    unlinked = 0
    skipped_unsafe = 0
    failed = 0
    bytes_freed = 0

    batch_id = ledger.start_batch("delete_source", "", str(library_root), len(targets)) if ledger else ""
    total = len(targets)

    for idx, entry in enumerate(targets, 1):
        if progress and (idx % 10 == 0 or idx == total):
            progress(f"安全清理源片 {idx}/{total} …")
        src_str = str(entry.get("src") or "")
        if not src_str:
            skipped_unsafe += 1
            continue
        p = Path(src_str)
        p_norm = os.path.normcase(os.path.abspath(src_str))

        # 护栏 1：必须在允许的扫描来源目录内，且绝不允许删除图库根目录内部文件
        if not root_prefixes or not any(p_norm.startswith(pref) for pref in root_prefixes):
            skipped_unsafe += 1
            errors.append(f"超出来源目录边界，已拦截：{p.name}")
            continue
        if lib_abs and (p_norm == lib_abs or p_norm.startswith(lib_prefix)):
            skipped_unsafe += 1
            errors.append(f"目标位于电脑图库内，已拦截保护：{p.name}")
            continue

        # 护栏 2：只能是普通单个文件（绝不删目录或符号链接）
        if not p.exists() or not p.is_file() or p.is_symlink():
            skipped_unsafe += 1
            errors.append(f"目标不是有效普通文件，已跳过：{p.name}")
            continue

        # 护栏 3：实盘核验项删除前再次确认电脑图库目标仍在且大小一致（严禁自匹配）
        kind_status = str(entry.get("kind_status") or "verified_on_disk")
        matched_dst = str(entry.get("matched_dst") or entry.get("dst") or "")
        expected_size = int(entry.get("size") or 0)
        if kind_status == "verified_on_disk":
            mp = Path(matched_dst) if matched_dst else None
            try:
                mp_norm = os.path.normcase(os.path.abspath(str(mp))) if mp else ""
                same_target = bool(mp and (mp_norm == p_norm or os.path.samefile(p, mp)))
                ok_match = bool(mp and not same_target and mp.is_file() and mp.stat().st_size == expected_size)
            except OSError:
                ok_match = False
            if not ok_match:
                skipped_unsafe += 1
                errors.append(f"电脑图库对应文件已不存在或已变动，保护源片未删：{p.name}")
                continue

        try:
            actual_size = p.stat().st_size
        except OSError:
            actual_size = expected_size

        # 护栏 4：按是否可移动盘分流（存储卡直接 unlink；本地硬盘进回收站）
        try:
            if rem_fn(p):
                os.unlink(p)
                unlinked += 1
            else:
                ok_cnt, del_errs = del_fn([p])
                if ok_cnt != 1:
                    failed += 1
                    errors.extend(del_errs or [f"移入回收站失败：{p.name}"])
                    continue
                recycled += 1
            bytes_freed += actual_size
            deleted_paths.append(src_str)
            if ledger:
                ledger.log_op(batch_id, "delete_source", src_str, matched_dst, note=kind_status)
        except OSError as exc:
            failed += 1
            errors.append(f"删除失败 {p.name}: {exc}")

    if ledger:
        ledger.finish_batch(batch_id, len(deleted_paths))

    # 护栏 5：写出清理审计清单
    report_path: Path | None = None
    try:
        out_dir = report_dir(library_root)
        report_path = out_dir / f"源卡清理清单_{datetime.now():%Y%m%d_%H%M%S}.txt"
        lines = [
            f"清理时间：{datetime.now():%Y-%m-%d %H:%M:%S}",
            f"已删除：{len(deleted_paths)} 个文件（回收站 {recycled} / 存储卡直删 {unlinked}），释放 {human_size(bytes_freed)}",
            f"安全跳过：{skipped_unsafe}，失败：{failed}",
            "",
            "已删除源文件：",
            *[f"  {s}" for s in deleted_paths[:1000]],
        ]
        if errors:
            lines += ["", "提示/问题："] + [f"  {e}" for e in errors[:500]]
        report_path.write_text("\n".join(lines), encoding="utf-8")
    except OSError:
        report_path = None

    return {
        "deleted": len(deleted_paths),
        "recycled": recycled,
        "unlinked": unlinked,
        "skipped_unsafe": skipped_unsafe,
        "failed": failed,
        "bytes_freed": bytes_freed,
        "bytes_freed_human": human_size(bytes_freed),
        "deleted_paths": deleted_paths,
        "errors": errors[:50],
        "report_path": str(report_path) if report_path else "",
    }
