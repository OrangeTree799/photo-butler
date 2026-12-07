"""SQLite 台账：记住“哪颗 RAW 导入时是配对的”，作为清理时的安全依据。"""

from __future__ import annotations

import hashlib
import os
import shutil
import sqlite3
import tempfile
import threading
import uuid
from datetime import datetime
from pathlib import Path

META_DIR = ".photo-butler"
DB_NAME = "ledger.db"


def norm(path: str | Path) -> str:
    return os.path.normcase(os.path.abspath(str(path)))


def ledger_dir(root: str | Path) -> Path:
    return Path(root) / META_DIR


def _fallback_name(root: str | Path) -> str:
    return hashlib.sha1(os.path.normcase(os.path.abspath(str(root))).encode("utf-8")).hexdigest()[:12]


def _fallback_base() -> Path:
    roaming = os.environ.get("APPDATA")
    local = os.environ.get("LOCALAPPDATA")
    candidates = []
    if roaming:
        candidates.append(Path(roaming) / "PhotoButler")
    if local:
        candidates.append(Path(local) / "PhotoButler")
    candidates.append(Path(__file__).resolve().parent.parent / "_local_meta")
    candidates.append(Path(tempfile.gettempdir()) / "PhotoButler")
    for base in candidates:
        try:
            base.mkdir(parents=True, exist_ok=True)
            probe = base / f".write_probe_{os.getpid()}_{uuid.uuid4().hex[:6]}"
            probe.write_text("", encoding="utf-8")
            probe.unlink(missing_ok=True)
            return base
        except OSError:
            continue
    raise RuntimeError("图库元数据目录不可写，备用目录也全部不可写。")


def _writable(path: Path) -> bool:
    try:
        path.mkdir(parents=True, exist_ok=True)
        probe = path / f".write_probe_{os.getpid()}_{uuid.uuid4().hex[:6]}"
        probe.write_text("", encoding="utf-8")
        probe.unlink(missing_ok=True)
        return True
    except OSError:
        return False


def report_dir(root: str | Path) -> Path:
    lib = Path(root) / META_DIR / "reports"
    if _writable(lib):
        return lib
    fallback = _fallback_base() / "reports" / _fallback_name(root)
    fallback.mkdir(parents=True, exist_ok=True)
    _log(f"图库报告目录不可写，改用：{fallback}")
    return fallback


def session_dir(root: str | Path) -> Path:
    lib = Path(root) / META_DIR / "sessions"
    if _writable(lib):
        return lib
    fallback = _fallback_base() / "sessions" / _fallback_name(root)
    fallback.mkdir(parents=True, exist_ok=True)
    _log(f"图库选片目录不可写，改用：{fallback}")
    return fallback


def meta_root(root: str | Path) -> Path:
    """图库元数据目录；图库不可写时自动换到备用目录。"""
    lib = Path(root) / META_DIR
    if _writable(lib):
        return lib
    fallback = _fallback_base() / "meta" / _fallback_name(root)
    fallback.mkdir(parents=True, exist_ok=True)
    _log(f"图库元数据目录不可写，改用：{fallback}")
    return fallback


def cache_dir(root: str | Path) -> Path:
    path = meta_root(root) / "cache"
    path.mkdir(parents=True, exist_ok=True)
    return path


def cull_marks_dir(root: str | Path) -> Path:
    path = meta_root(root) / "cull_marks"
    path.mkdir(parents=True, exist_ok=True)
    return path


def memories_meta_dir(root: str | Path) -> Path:
    path = meta_root(root) / "memories"
    path.mkdir(parents=True, exist_ok=True)
    return path


def ledger_for(root: str | Path) -> "Ledger":
    d = ledger_dir(root)
    try:
        d.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise RuntimeError(f"无法创建台账目录：{d}\n{exc}") from exc
    try:
        return Ledger(d / DB_NAME)
    except RuntimeError as exc:
        text = str(exc).lower()
        if "readonly" not in text and "只读" not in text:
            raise
        fallback = _fallback_db(root)
        _log(f"图库台账不可写，改用备用台账：{fallback}")
        ledger = Ledger(fallback)
        ledger.fallback = True
        return ledger


def _fallback_db(root: str | Path) -> Path:
    key = hashlib.sha1(os.path.normcase(os.path.abspath(str(root))).encode("utf-8")).hexdigest()[:12]
    local = os.environ.get("LOCALAPPDATA")
    roaming = os.environ.get("APPDATA")
    candidates = []
    if roaming:
        candidates.append(Path(roaming) / "PhotoButler" / "ledgers")
    if local:
        candidates.append(Path(local) / "PhotoButler" / "ledgers")
    candidates.append(Path(__file__).resolve().parent.parent / "_local_meta" / "ledgers")
    candidates.append(Path(tempfile.gettempdir()) / "PhotoButler" / "ledgers")
    for base in candidates:
        try:
            base.mkdir(parents=True, exist_ok=True)
            probe = base / f".write_probe_{os.getpid()}_{uuid.uuid4().hex[:6]}"
            probe.write_text("", encoding="utf-8")
            probe.unlink(missing_ok=True)
            return base / f"{key}.db"
        except OSError:
            continue
    raise RuntimeError("图库台账不可写，备用台账目录也全部不可写（LocalAppData / Roaming / Temp 均失败）。")


def _log(message: str) -> None:
    try:
        from .paths import log_file_path

        path = log_file_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as fh:
            fh.write(f"{datetime.now():%Y-%m-%d %H:%M:%S} [ledger] {message}\n")
    except OSError:
        pass


class Ledger:
    def __init__(self, db_path: str | Path):
        self.path = Path(db_path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self.fallback = False
        try:
            self.conn = sqlite3.connect(str(self.path), check_same_thread=False, timeout=8)
        except sqlite3.Error as exc:
            raise RuntimeError(f"打不开台账数据库：{self.path}\n{exc}") from exc
        self.conn.row_factory = sqlite3.Row
        try:
            self._init()
        except sqlite3.OperationalError as exc:
            try:
                self.conn.close()
            except Exception:
                pass
            raise RuntimeError(
                f"打不开台账数据库：{self.path}\n\n"
                "常见原因：\n"
                "1. 另一个“照片管家”窗口正占用这个台账；\n"
                "2. 这个文件夹没有写权限。\n\n"
                "请关掉其它窗口再试。仍然不行，可以把 ledger.db 删掉让它重建"
                "（只丢配对记录，不影响照片）。\n\n"
                f"原始错误：{exc}"
            ) from exc

    def _init(self) -> None:
        with self._lock:
            # 单用户本地台账，用普通回滚日志就够了；避免 WAL 在受限目录/杀软下建不了 -wal 文件
            try:
                self.conn.execute("PRAGMA journal_mode=DELETE")
            except sqlite3.OperationalError:
                pass
            with self.conn:
                self.conn.executescript(
                    """
                CREATE TABLE IF NOT EXISTS files(
                    id INTEGER PRIMARY KEY,
                    quick_hash TEXT NOT NULL,
                    size INTEGER NOT NULL,
                    kind TEXT NOT NULL,
                    ext TEXT,
                    src_path TEXT,
                    dst_path TEXT,
                    pair_status INTEGER,
                    batch TEXT,
                    imported_at TEXT,
                    deleted_at TEXT
                );
                CREATE INDEX IF NOT EXISTS idx_files_hash ON files(quick_hash, size);
                CREATE INDEX IF NOT EXISTS idx_files_path ON files(dst_path);
                CREATE TABLE IF NOT EXISTS batches(
                    id TEXT PRIMARY KEY,
                    mode TEXT, src TEXT, dst TEXT,
                    started TEXT, finished TEXT,
                    total INTEGER, done INTEGER
                );
                CREATE TABLE IF NOT EXISTS ops(
                    id INTEGER PRIMARY KEY,
                    batch TEXT, action TEXT, src TEXT, dst TEXT, ts TEXT, note TEXT
                );
                CREATE TABLE IF NOT EXISTS picks(
                    dst_path TEXT PRIMARY KEY,
                    raw_path TEXT,
                    label TEXT,
                    created TEXT
                );
                """
            )
            # 真写一条再删：只拿锁不够，必须逼 SQLite 建日志文件，才能发现“目录不让新建文件”
            try:
                self.conn.execute("CREATE TABLE IF NOT EXISTS _write_probe(x INTEGER)")
                self.conn.execute("INSERT INTO _write_probe VALUES (1)")
                self.conn.execute("DROP TABLE _write_probe")
                self.conn.commit()
            except sqlite3.OperationalError as exc:
                try:
                    self.conn.close()
                except Exception:
                    pass
                raise RuntimeError(f"台账只读：{self.path}（{exc}）") from exc

    # ---------- 文件 ----------

    def has_hash(self, quick_hash: str, size: int) -> bool:
        with self._lock:
            row = self.conn.execute(
                "SELECT 1 FROM files WHERE quick_hash=? AND size=? AND deleted_at IS NULL LIMIT 1",
                (quick_hash, size),
            ).fetchone()
        return row is not None

    def find_hash_status(self, quick_hash: str, size: int) -> str | None:
        """查询指纹在台账中的状态：active / deleted / None。"""
        with self._lock:
            row = self.conn.execute(
                "SELECT deleted_at FROM files WHERE quick_hash=? AND size=? ORDER BY id DESC LIMIT 1",
                (quick_hash, size),
            ).fetchone()
        if not row:
            return None
        return "active" if row[0] is None else "deleted"

    def add_file(
        self,
        batch: str,
        src_path: str | Path,
        dst_path: str | Path,
        kind: str,
        quick_hash: str,
        size: int,
        pair_status: int | None = None,
    ) -> None:
        with self._lock, self.conn:
            self.conn.execute(
                """INSERT INTO files(quick_hash,size,kind,ext,src_path,dst_path,pair_status,batch,imported_at)
                   VALUES(?,?,?,?,?,?,?,?,?)""",
                (
                    quick_hash, size, kind, Path(dst_path).suffix.lower(),
                    str(src_path), norm(dst_path), pair_status, batch,
                    datetime.now().isoformat(timespec="seconds"),
                ),
            )

    def pair_status(self, dst_path: str | Path) -> int | None:
        with self._lock:
            row = self.conn.execute(
                "SELECT pair_status FROM files WHERE dst_path=? AND deleted_at IS NULL "
                "ORDER BY id DESC LIMIT 1",
                (norm(dst_path),),
            ).fetchone()
        if not row:
            return None
        return row[0]

    def status_map(self) -> dict[str, int]:
        """一次取回全部配对状态，扫描大图库时避免逐张查询。"""
        with self._lock:
            rows = self.conn.execute(
                "SELECT dst_path, pair_status FROM files "
                "WHERE deleted_at IS NULL AND pair_status IS NOT NULL AND dst_path IS NOT NULL"
            ).fetchall()
        return {row[0]: row[1] for row in rows}

    def upsert_pairs(self, items: list[tuple[str | Path, int, int]]) -> None:
        """批量补录配对状态：先按路径删旧记录，再整批插入。"""
        if not items:
            return
        rows = [
            ("", size, "raw", Path(path).suffix.lower(), "", norm(path), status, "baseline",
             datetime.now().isoformat(timespec="seconds"))
            for path, status, size in items
        ]
        with self._lock, self.conn:
            for start in range(0, len(rows), 500):
                chunk = rows[start:start + 500]
                keys = [(r[5],) for r in chunk]
                self.conn.executemany("DELETE FROM files WHERE dst_path=?", keys)
                self.conn.executemany(
                    """INSERT INTO files(quick_hash,size,kind,ext,src_path,dst_path,pair_status,batch,imported_at)
                       VALUES(?,?,?,?,?,?,?,?,?)""",
                    chunk,
                )

    def upsert_pair(self, dst_path: str | Path, status: int, size: int = 0, kind: str = "raw") -> None:
        key = norm(dst_path)
        with self._lock, self.conn:
            row = self.conn.execute(
                "SELECT id FROM files WHERE dst_path=? AND deleted_at IS NULL ORDER BY id DESC LIMIT 1",
                (key,),
            ).fetchone()
            if row:
                self.conn.execute("UPDATE files SET pair_status=? WHERE id=?", (status, row[0]))
            else:
                self.conn.execute(
                    """INSERT INTO files(quick_hash,size,kind,ext,src_path,dst_path,pair_status,batch,imported_at)
                       VALUES(?,?,?,?,?,?,?,?,?)""",
                    ("", size, kind, Path(dst_path).suffix.lower(), "", key, status, "baseline",
                     datetime.now().isoformat(timespec="seconds")),
                )

    def mark_deleted(self, dst_path: str | Path) -> None:
        with self._lock, self.conn:
            self.conn.execute(
                "UPDATE files SET deleted_at=? WHERE dst_path=? AND deleted_at IS NULL",
                (datetime.now().isoformat(timespec="seconds"), norm(dst_path)),
            )

    def known_paths(self) -> set[str]:
        with self._lock:
            rows = self.conn.execute(
                "SELECT dst_path FROM files WHERE deleted_at IS NULL AND dst_path IS NOT NULL"
            ).fetchall()
        return {r[0] for r in rows}

    # ---------- 精选 ----------

    def add_pick(self, dst_path: str | Path, raw_path: str | Path = "", label: str = "") -> None:
        with self._lock, self.conn:
            self.conn.execute(
                "INSERT OR REPLACE INTO picks(dst_path, raw_path, label, created) VALUES(?,?,?,?)",
                (norm(dst_path), norm(raw_path) if raw_path else "", label,
                 datetime.now().isoformat(timespec="seconds")),
            )

    def picked_paths(self) -> set[str]:
        """所有已进精选的 RAW 原片路径（规范化），清理时要保护。"""
        with self._lock:
            rows = self.conn.execute(
                "SELECT raw_path FROM picks WHERE raw_path IS NOT NULL AND raw_path <> ''"
            ).fetchall()
        return {r[0] for r in rows}

    # ---------- 批次 / 操作记录 ----------

    def start_batch(self, mode: str, src: str, dst: str, total: int = 0) -> str:
        batch_id = datetime.now().strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:4]
        with self._lock, self.conn:
            self.conn.execute(
                "INSERT INTO batches(id,mode,src,dst,started,total,done) VALUES(?,?,?,?,?,?,0)",
                (batch_id, mode, src, dst, datetime.now().isoformat(timespec="seconds"), total),
            )
        return batch_id

    def finish_batch(self, batch_id: str, done: int) -> None:
        with self._lock, self.conn:
            self.conn.execute(
                "UPDATE batches SET finished=?, done=? WHERE id=?",
                (datetime.now().isoformat(timespec="seconds"), done, batch_id),
            )

    def log_op(self, batch: str, action: str, src: str, dst: str = "", note: str = "") -> None:
        with self._lock, self.conn:
            self.conn.execute(
                "INSERT INTO ops(batch,action,src,dst,ts,note) VALUES(?,?,?,?,?,?)",
                (batch, action, str(src), str(dst), datetime.now().isoformat(timespec="seconds"), note),
            )

    def recent_ops(self, limit: int = 200) -> list[dict]:
        with self._lock:
            rows = self.conn.execute(
                "SELECT * FROM ops ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
        return [dict(r) for r in rows]

    def stats(self) -> dict:
        with self._lock:
            total = self.conn.execute(
                "SELECT COUNT(*) FROM files WHERE deleted_at IS NULL"
            ).fetchone()[0]
            paired = self.conn.execute(
                "SELECT COUNT(*) FROM files WHERE deleted_at IS NULL AND pair_status=1"
            ).fetchone()[0]
        return {"files": total, "paired": paired}

    def close(self) -> None:
        try:
            with self._lock:
                self.conn.close()
        except Exception:
            pass


def has_split_ledger(library_root: str | Path) -> bool:
    """检查原片目录下是否遗留了分裂出来的独立台账。"""
    from .config import library_dirs

    split_db = library_dirs(library_root)["originals"] / META_DIR / DB_NAME
    return split_db.is_file()


def merge_split_ledger(library_root: str | Path) -> dict:
    """将误写进 原片/.photo-butler/ledger.db 的台账安全合并回主台账并备份。"""
    from .config import library_dirs

    root = Path(library_root)
    split_db = library_dirs(root)["originals"] / META_DIR / DB_NAME
    if not split_db.is_file():
        return {"merged": False, "reason": "未发现分裂台账", "files": 0, "batches": 0, "ops": 0, "picks": 0}

    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    backup_dir = root / META_DIR / "backup"
    backup_dir.mkdir(parents=True, exist_ok=True)

    main_db = ledger_dir(root) / DB_NAME
    if main_db.is_file():
        shutil.copy2(main_db, backup_dir / f"ledger_main_before_merge_{stamp}.db")
    shutil.copy2(split_db, backup_dir / f"ledger_originals_before_merge_{stamp}.db")

    main = ledger_for(root)
    added = {"files": 0, "batches": 0, "ops": 0, "picks": 0}
    src = sqlite3.connect(str(split_db), timeout=8)
    src.row_factory = sqlite3.Row
    try:
        with main._lock, main.conn:
            existing_files = {
                (r[0] or "", r[1] or "", r[2] or 0)
                for r in main.conn.execute("SELECT dst_path, quick_hash, size FROM files").fetchall()
            }
            for r in src.execute(
                "SELECT quick_hash,size,kind,ext,src_path,dst_path,pair_status,batch,imported_at,deleted_at FROM files"
            ):
                key = (r["dst_path"] or "", r["quick_hash"] or "", r["size"] or 0)
                if key in existing_files:
                    continue
                existing_files.add(key)
                main.conn.execute(
                    """INSERT INTO files(quick_hash,size,kind,ext,src_path,dst_path,pair_status,batch,imported_at,deleted_at)
                       VALUES(?,?,?,?,?,?,?,?,?,?)""",
                    (
                        r["quick_hash"], r["size"], r["kind"], r["ext"],
                        r["src_path"], r["dst_path"], r["pair_status"],
                        r["batch"], r["imported_at"], r["deleted_at"],
                    ),
                )
                added["files"] += 1

            existing_batches = {
                r[0] for r in main.conn.execute("SELECT id FROM batches").fetchall()
            }
            for r in src.execute("SELECT id,mode,src,dst,started,finished,total,done FROM batches"):
                if r["id"] in existing_batches:
                    continue
                existing_batches.add(r["id"])
                main.conn.execute(
                    "INSERT INTO batches(id,mode,src,dst,started,finished,total,done) VALUES(?,?,?,?,?,?,?,?)",
                    (r["id"], r["mode"], r["src"], r["dst"], r["started"], r["finished"], r["total"], r["done"]),
                )
                added["batches"] += 1

            existing_ops = {
                (r[0] or "", r[1] or "", r[2] or "", r[3] or "", r[4] or "")
                for r in main.conn.execute("SELECT batch,action,src,dst,ts FROM ops").fetchall()
            }
            for r in src.execute("SELECT batch,action,src,dst,ts,note FROM ops"):
                key = (r["batch"] or "", r["action"] or "", r["src"] or "", r["dst"] or "", r["ts"] or "")
                if key in existing_ops:
                    continue
                existing_ops.add(key)
                main.conn.execute(
                    "INSERT INTO ops(batch,action,src,dst,ts,note) VALUES(?,?,?,?,?,?)",
                    (r["batch"], r["action"], r["src"], r["dst"], r["ts"], r["note"]),
                )
                added["ops"] += 1

            existing_picks = {
                r[0] for r in main.conn.execute("SELECT dst_path FROM picks").fetchall()
            }
            for r in src.execute("SELECT dst_path,raw_path,label,created FROM picks"):
                if r["dst_path"] in existing_picks:
                    continue
                existing_picks.add(r["dst_path"])
                main.conn.execute(
                    "INSERT INTO picks(dst_path,raw_path,label,created) VALUES(?,?,?,?)",
                    (r["dst_path"], r["raw_path"], r["label"], r["created"]),
                )
                added["picks"] += 1
    finally:
        src.close()
        main.close()

    bak_path = split_db.with_name(f"ledger.db.merged_{stamp}.bak")
    split_db.rename(bak_path)
    _log(f"已合并分裂台账 {split_db} -> {main_db}：+{added['files']} files, +{added['batches']} batches, +{added['ops']} ops")
    return {"merged": True, "backup_split": str(bak_path), **added}


def auto_backup_meta(library_root: str | Path, keep: int = 5) -> Path | None:
    """结算或清理前自动滚动备份 ledger.db、cull_marks 与 memories 元数据，默认保留最近 5 份。"""
    meta = meta_root(library_root)
    db = meta / DB_NAME
    marks_dir = meta / "cull_marks"
    mem_dir = meta / "memories"
    has_marks = marks_dir.is_dir() and any(marks_dir.iterdir())
    has_mem = mem_dir.is_dir() and any(mem_dir.iterdir())
    if not db.is_file() and not has_marks and not has_mem:
        return None

    auto_root = meta / "backup" / "auto"
    auto_root.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S") + "_" + uuid.uuid4().hex[:4]
    dst = auto_root / stamp
    dst.mkdir(parents=True, exist_ok=True)
    if db.is_file():
        shutil.copy2(db, dst / DB_NAME)
    if has_marks:
        shutil.copytree(marks_dir, dst / "cull_marks", dirs_exist_ok=True)
    if has_mem:
        shutil.copytree(mem_dir, dst / "memories", dirs_exist_ok=True)

    # 滚动淘汰旧备份，保留最新 keep 份
    if keep > 0:
        dirs = sorted((p for p in auto_root.iterdir() if p.is_dir()), key=lambda p: p.name, reverse=True)
        for old in dirs[keep:]:
            shutil.rmtree(old, ignore_errors=True)
    return dst
