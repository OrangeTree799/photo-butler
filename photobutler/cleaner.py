"""孤立 RAW 清理。

核心安全思路：
  1. 台账里把“导入时就有同名 JPG”的 RAW 标记为 pair_status=1；纯 RAW 拍摄标记 0，
     这些永远不会被动。
  2. 扫描时先做目录健康检查，找不到 JPG 的目录整体降级为“仅提示”。
  3. 全库回查同名 JPG（可能被你挪到“精选”子文件夹），找到就不删。
  4. 默认进回收站，并且先出报告。
"""

from __future__ import annotations

import csv
import os
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from . import media
from .ledger import Ledger, norm, report_dir
from .recycle import recycle_paths

STATUS_PAIRED = "paired"
STATUS_ORPHAN = "orphan"
STATUS_UNTRACKED = "untracked"
STATUS_MOVED = "moved"
STATUS_PROTECTED = "protected"

# 常见“另存/导出”后缀：JPG 被改名后仍能认出来，避免误删 RAW
RENAME_SUFFIXES = (
    "-1", "_1", "-2", "_2", "-01", "_01",
    "-edit", "_edit", "-编辑", "_编辑", "-修", "_修",
    " (1)", "(1)", "_enhanced", "-enhanced", "-Enhanced",
    "_hdr", "-hdr", "-HDR", "_p", "-p",
)


@dataclass
class CleanOptions:
    allow_untracked: bool = False   # 允许处理台账里没有记录的 RAW（老照片库谨慎开启）
    search_global: bool = True      # 全库回查同名 JPG
    mark_orphans_at_baseline: bool = False


@dataclass
class Candidate:
    path: Path
    size: int
    status: str
    note: str = ""


@dataclass
class CleanScan:
    root: Path
    raws: int = 0
    keepers: int = 0
    paired: int = 0
    candidates: list[Candidate] = field(default_factory=list)
    report_only: list[Candidate] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    dirs_scanned: int = 0

    @property
    def orphan_count(self) -> int:
        return len(self.candidates)

    @property
    def orphan_size(self) -> int:
        return sum(c.size for c in self.candidates)


@dataclass
class CleanResult:
    mode: str = "report"
    deleted: int = 0
    failed: int = 0
    bytes_freed: int = 0
    errors: list[str] = field(default_factory=list)
    report_path: Path | None = None

    def summary(self) -> str:
        if self.mode == "report":
            return f"只生成报告，未删除任何文件（候选 {self.deleted} 个）"
        label = "移入回收站" if self.mode == "recycle" else "永久删除"
        return f"{label} {self.deleted} 个，释放 {media.human_size(self.bytes_freed)}，失败 {self.failed}"


def _dir_key(path: Path) -> str:
    return os.path.normcase(str(path.parent))


def scan(root: str | Path, ledger: Ledger | None, opts: CleanOptions, progress=None) -> CleanScan:
    rootp = Path(root)
    result = CleanScan(root=rootp)
    if not rootp.is_dir():
        result.warnings.append(f"目录不存在：{rootp}")
        return result

    keepers_dir: dict[tuple[str, str], list[Path]] = {}
    keepers_stem: dict[str, list[Path]] = {}
    raw_paths: list[Path] = []
    dir_keepers: dict[str, int] = {}
    dir_raws: dict[str, int] = {}

    for p in media.walk_media(rootp, recursive=True):
        kind = media.classify(p)
        if kind == media.KIND_KEEPER:
            key = (os.path.normcase(str(p.parent)), p.stem.lower())
            keepers_dir.setdefault(key, []).append(p)
            keepers_stem.setdefault(p.stem.lower(), []).append(p)
            dir_keepers[_dir_key(p)] = dir_keepers.get(_dir_key(p), 0) + 1
            result.keepers += 1
        elif kind == media.KIND_RAW:
            raw_paths.append(p)
            dir_raws[_dir_key(p)] = dir_raws.get(_dir_key(p), 0) + 1
            result.raws += 1

    if progress:
        progress(f"扫描到 {result.raws} 个 RAW、{result.keepers} 个 JPG/HEIC")

    dirs_with_few_keepers = {d for d, n in dir_raws.items() if dir_keepers.get(d, 0) == 0}
    if dirs_with_few_keepers:
        result.warnings.append(
            f"{len(dirs_with_few_keepers)} 个文件夹里一张 JPG 都没有，这些目录整体按“仅提示”处理"
        )
    if result.keepers == 0 and result.raws > 0:
        result.warnings.append("整个图库没有找到任何 JPG/HEIC —— 请确认盘符/路径是否正确，本工具不会删除任何文件")

    scanned = 0
    statuses = ledger.status_map() if ledger else {}
    picked = ledger.picked_paths() if ledger else set()
    for raw in raw_paths:
        scanned += 1
        if progress and scanned % 200 == 0:
            progress(f"检查 {scanned}/{result.raws} …")
        dkey = (_dir_key(raw), raw.stem.lower())
        if keepers_dir.get(dkey):
            result.paired += 1
            continue

        if norm(raw) in picked:
            result.report_only.append(
                Candidate(raw, _size(raw), STATUS_PROTECTED, "已进精选，受保护")
            )
            continue

        if opts.search_global:
            elsewhere = _matching_date_hit(raw, keepers_stem.get(raw.stem.lower()))
            if elsewhere:
                result.report_only.append(
                    Candidate(raw, _size(raw), STATUS_MOVED, f"同名 JPG 在别的文件夹：{elsewhere.parent}")
                )
                continue
            renamed = _find_renamed(raw, keepers_stem)
            if renamed:
                result.report_only.append(
                    Candidate(raw, _size(raw), STATUS_MOVED, f"疑似同名 JPG 被改名：{renamed.name}")
                )
                continue

        status = statuses.get(norm(raw))
        if status == 0:
            result.report_only.append(
                Candidate(raw, _size(raw), STATUS_PROTECTED, "台账记录为纯 RAW 拍摄，已保护")
            )
            continue
        if status == 1:
            result.candidates.append(Candidate(raw, _size(raw), STATUS_ORPHAN, "台账里原本有同名 JPG"))
            continue

        # 台账里没有：老照片库或手工拷进来的文件
        if not opts.allow_untracked:
            result.report_only.append(
                Candidate(raw, _size(raw), STATUS_UNTRACKED, "台账里没有记录（可用“建立基线”补录）")
            )
            continue
        if dir_keepers.get(_dir_key(raw), 0) == 0:
            result.report_only.append(
                Candidate(raw, _size(raw), STATUS_UNTRACKED, "同目录没有 JPG，疑似卡未挂载/路径错误，跳过")
            )
            continue
        result.candidates.append(
            Candidate(raw, _size(raw), STATUS_ORPHAN, "台账外文件，同目录仍有其它 JPG，按规则判定为孤立")
        )
    result.dirs_scanned = len(dir_raws)
    return result


def _size(path: Path) -> int:
    try:
        return path.stat().st_size
    except OSError:
        return 0


def _exif_date(path: Path) -> str | None:
    info = media.file_exif(path)
    if info and info.dt:
        return info.dt.strftime("%Y-%m-%d")
    return None


def _matching_date_hit(raw: Path, hits: list[Path] | None) -> Path | None:
    """防止不同年份/日期的 DSC_0001 同名撞号误保护；同一目录或日期一致或无 EXIF 时才视为匹配。"""
    if not hits:
        return None
    raw_dir = os.path.normcase(str(raw.parent))
    raw_date = _exif_date(raw)
    for cand in hits:
        if os.path.normcase(str(cand.parent)) == raw_dir:
            return cand
        if raw_date is None:
            return cand
        cand_date = _exif_date(cand)
        if cand_date is None or cand_date == raw_date:
            return cand
    return None


def _find_renamed(raw: Path, keepers_stem: dict[str, list[Path]]) -> Path | None:
    base = raw.stem.lower()
    for suffix in RENAME_SUFFIXES:
        hit = _matching_date_hit(raw, keepers_stem.get(base + suffix))
        if hit:
            return hit
    return None


def execute(
    candidates: list[Candidate],
    mode: str,
    ledger: Ledger | None,
    root: str | Path,
    deleter=None,
    progress=None,
) -> CleanResult:
    result = CleanResult(mode=mode)
    rootp = Path(root)
    batch = ledger.start_batch(mode, str(rootp), "", len(candidates)) if ledger else ""

    if mode == "report":
        result.deleted = len(candidates)
        result.report_path = write_csv(rootp, candidates, result)
        return result

    if mode == "delete":
        for cand in candidates:
            try:
                size = _size(cand.path)
                os.remove(cand.path)
                result.deleted += 1
                result.bytes_freed += size
                if ledger:
                    ledger.mark_deleted(cand.path)
                    ledger.log_op(batch, "delete", cand.path)
            except OSError as exc:
                result.failed += 1
                result.errors.append(f"{cand.path.name}: {exc}")
        result.report_path = write_csv(rootp, candidates, result)
    else:  # recycle
        ok, errors = (deleter or recycle_paths)([c.path for c in candidates])
        result.deleted = ok
        result.failed = len(candidates) - ok
        result.errors.extend(errors)
        if ledger:
            for cand in candidates:
                if cand.path.exists():
                    continue
                ledger.mark_deleted(cand.path)
                ledger.log_op(batch, "recycle", cand.path)
                result.bytes_freed += cand.size
        result.report_path = write_csv(rootp, candidates, result)

    if ledger:
        ledger.finish_batch(batch, result.deleted)
    if progress:
        progress(result.summary())
    return result


def write_csv(root: str | Path, candidates: list[Candidate], result: CleanResult | None = None) -> Path:
    out_dir = report_dir(root)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    path = out_dir / f"RAW清理_{stamp}.csv"
    with path.open("w", newline="", encoding="utf-8-sig") as fh:
        writer = csv.writer(fh)
        writer.writerow(["状态", "文件名", "所在目录", "大小(字节)", "说明"])
        for cand in candidates:
            writer.writerow([cand.status, cand.path.name, str(cand.path.parent), cand.size, cand.note])
    return path


def build_baseline(
    root: str | Path,
    ledger: Ledger,
    mark_orphans: bool = False,
    progress=None,
) -> dict:
    """给已有图库补录配对状态：有同名 JPG→1（可清理），没有→0（保护）。"""
    rootp = Path(root)
    pairs: dict[tuple[str, str], int] = {}
    raws: list[Path] = []
    for p in media.walk_media(rootp, recursive=True):
        kind = media.classify(p)
        if kind == media.KIND_KEEPER:
            key = (os.path.normcase(str(p.parent)), p.stem.lower())
            pairs[key] = pairs.get(key, 0) + 1
        elif kind == media.KIND_RAW:
            raws.append(p)

    with_keeper = 0
    without = 0
    batch: list[tuple[Path, int, int]] = []
    for i, raw in enumerate(raws, 1):
        has = pairs.get((os.path.normcase(str(raw.parent)), raw.stem.lower()), 0) > 0
        status = 1 if (has or mark_orphans) else 0
        batch.append((raw, status, _size(raw)))
        if has:
            with_keeper += 1
        else:
            without += 1
        if len(batch) >= 500:
            ledger.upsert_pairs(batch)
            batch.clear()
        if progress and i % 200 == 0:
            progress(f"建立基线 {i}/{len(raws)} …")
    if batch:
        ledger.upsert_pairs(batch)

    return {
        "raws": len(raws),
        "with_keeper": with_keeper,
        "without_keeper": without,
        "marked_orphans": mark_orphans,
    }
