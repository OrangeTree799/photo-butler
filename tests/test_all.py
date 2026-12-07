"""端到端测试：EXIF 解析 → 分组 → 导入 → 清理。

运行：python tests/test_all.py
"""

from __future__ import annotations

import contextlib
import shutil
import sys
import unittest
import uuid
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))
sys.path.insert(0, str(BASE / "tests"))

from photobutler import cleaner, importer, media  # noqa: E402
from photobutler.ledger import ledger_for  # noqa: E402
import fixtures  # noqa: E402

RUN_DIR = BASE / ".testtmp"


@contextlib.contextmanager
def tmpdir():
    RUN_DIR.mkdir(parents=True, exist_ok=True)
    path = RUN_DIR / ("t" + uuid.uuid4().hex[:8])
    path.mkdir()
    try:
        yield path
    finally:
        shutil.rmtree(path, ignore_errors=True)


class TestExif(unittest.TestCase):
    def test_nef_datetime(self):
        with tmpdir() as td:
            path = fixtures.make_nef(Path(td) / "DSC_0001.NEF", "2026:10:28 14:20:12")
            info = media.file_exif(path)
            self.assertIsNotNone(info)
            self.assertEqual(info.dt, datetime(2026, 10, 28, 14, 20, 12))
            self.assertIn("NIKON", info.make)
            self.assertIn("Z 6", info.model)
            self.assertEqual(info.offset, "+08:00")

    def test_jpeg_gps(self):
        with tmpdir() as td:
            path = Path(td) / "DSC_0001.JPG"
            path.write_bytes(fixtures.build_jpeg(fixtures.build_tiff(
                dt_text="2026:10:28 09:12:03", gps=(22.2819, 114.1582)
            )))
            info = media.file_exif(path)
            self.assertIsNotNone(info)
            self.assertEqual(info.dt, datetime(2026, 10, 28, 9, 12, 3))
            self.assertIsNotNone(info.gps)
            self.assertAlmostEqual(info.gps[0], 22.2819, places=3)
            self.assertAlmostEqual(info.gps[1], 114.1582, places=3)

    def test_broken_file_is_safe(self):
        with tmpdir() as td:
            path = Path(td) / "broken.NEF"
            path.write_bytes(b"II*\x00" + b"\xff" * 40)
            self.assertIsNone(media.file_exif(path))


class TestGrouping(unittest.TestCase):
    def test_sessions(self):
        with tmpdir() as td:
            card = Path(td) / "card"
            fixtures.make_card(card)
            media.clear_exif_cache()
            items = media.scan_items([card])
            groups = importer.build_groups(items, importer.ImportOptions(gap_hours=4))
            names = [g.name for g in groups]
            self.assertEqual(names, ["2026-10-28", "2026-10-28_02", "2026-10-29", "2026-10-30"])
            self.assertEqual(groups[0].count, 4)   # 两对 RAW+JPG
            self.assertEqual(groups[3].count, 1)   # 纯 RAW

    def test_timezone_shift(self):
        with tmpdir() as td:
            card = Path(td) / "card"
            fixtures.make_pair(card, "DSC_0001", "2026:10:28 23:30:00")
            media.clear_exif_cache()
            items = media.scan_items([card])
            groups = importer.build_groups(items, importer.ImportOptions(tz_shift=2))
            self.assertEqual(groups[0].name, "2026-10-29")


class ImportCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tmpdir()
        self.base = self._tmp.__enter__()
        self.card = self.base / "card"
        fixtures.make_card(self.card)
        self.lib = self.base / "lib"
        media.clear_exif_cache()
        self.items = media.scan_items([self.card])

    def tearDown(self):
        self._tmp.__exit__(None, None, None)

    def _run(self, opts=None):
        opts = opts or importer.ImportOptions()
        groups = importer.build_groups(self.items, opts)
        ledger = ledger_for(self.lib)
        try:
            return importer.execute(groups, self.lib, opts, ledger, all_items=self.items)
        finally:
            ledger.close()

    def test_import_structure_and_ledger(self):
        report = self._run()
        self.assertEqual(report.copied, 9)
        self.assertEqual(report.failed, 0)
        self.assertTrue((self.lib / "2026" / "2026-10-28" / "DSC_0001.NEF").exists())
        self.assertTrue((self.lib / "2026" / "2026-10-28_02" / "DSC_0003.JPG").exists())
        self.assertTrue((self.lib / "2026" / "2026-10-30" / "DSC_0100.NEF").exists())

        ledger = ledger_for(self.lib)
        try:
            paired = ledger.pair_status(self.lib / "2026" / "2026-10-28" / "DSC_0001.NEF")
            lone = ledger.pair_status(self.lib / "2026" / "2026-10-30" / "DSC_0100.NEF")
        finally:
            ledger.close()
        self.assertEqual(paired, 1)
        self.assertEqual(lone, 0)

    def test_reimport_skips_duplicates(self):
        self._run()
        report = self._run()
        self.assertEqual(report.copied, 0)
        self.assertEqual(report.skipped_duplicate, 9)

    def test_move_mode(self):
        opts = importer.ImportOptions(copy_only=False)
        report = self._run(opts)
        self.assertEqual(report.moved, 9)
        self.assertFalse((self.card / "DCIM" / "100NIKON" / "DSC_0001.NEF").exists())
        self.assertTrue((self.lib / "2026" / "2026-10-28" / "DSC_0001.NEF").exists())

    def test_rename_files(self):
        opts = importer.ImportOptions(rename_files=True)
        self._run(opts)
        names = sorted(p.name for p in (self.lib / "2026" / "2026-10-28").iterdir())
        self.assertTrue(all(n.startswith("20261028_") for n in names), names)
        self.assertTrue(any(n.endswith(".NEF") for n in names))
        self.assertTrue(any(n.endswith(".JPG") for n in names))
        # 改名后 RAW 与 JPG 的基名必须仍然一致，否则配对就断了
        stems = [Path(n).stem for n in names]
        self.assertEqual(len(stems), len(set(stems)) * 2)


class CleanCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tmpdir()
        self.base = self._tmp.__enter__()
        self.card = self.base / "card"
        fixtures.make_card(self.card)
        self.lib = self.base / "lib"
        media.clear_exif_cache()
        self.items = media.scan_items([self.card])
        self.groups = importer.build_groups(self.items, importer.ImportOptions())
        ledger = ledger_for(self.lib)
        try:
            importer.execute(self.groups, self.lib, importer.ImportOptions(), ledger, all_items=self.items)
        finally:
            ledger.close()

    def tearDown(self):
        self._tmp.__exit__(None, None, None)

    def _scan(self, **kwargs):
        ledger = ledger_for(self.lib)
        try:
            return cleaner.scan(self.lib, ledger, cleaner.CleanOptions(**kwargs))
        finally:
            ledger.close()

    def test_orphan_detected(self):
        (self.lib / "2026" / "2026-10-28" / "DSC_0001.JPG").unlink()
        scan = self._scan()
        paths = {c.path.name for c in scan.candidates}
        self.assertEqual(paths, {"DSC_0001.NEF"})

    def test_raw_only_is_protected(self):
        scan = self._scan()
        self.assertEqual(scan.candidates, [])
        names = {c.path.name for c in scan.report_only}
        self.assertIn("DSC_0100.NEF", names)
        self.assertTrue(any(c.status == cleaner.STATUS_PROTECTED for c in scan.report_only))

    def test_moved_jpg_not_deleted(self):
        keep = self.lib / "2026" / "精选"
        keep.mkdir(parents=True, exist_ok=True)
        src = self.lib / "2026" / "2026-10-28" / "DSC_0002.JPG"
        src.rename(keep / "DSC_0002.JPG")
        scan = self._scan()
        self.assertEqual(scan.candidates, [])
        moved = [c for c in scan.report_only if c.path.name == "DSC_0002.NEF"]
        self.assertEqual(len(moved), 1)
        self.assertEqual(moved[0].status, cleaner.STATUS_MOVED)

    def test_renamed_jpg_not_deleted(self):
        folder = self.lib / "2026" / "2026-10-28"
        (folder / "DSC_0001.JPG").rename(folder / "DSC_0001-1.JPG")
        scan = self._scan()
        self.assertEqual(scan.candidates, [])
        moved = [c for c in scan.report_only if c.path.name == "DSC_0001.NEF"]
        self.assertEqual(len(moved), 1)
        self.assertEqual(moved[0].status, cleaner.STATUS_MOVED)

    def test_recycle_via_fake_deleter(self):
        (self.lib / "2026" / "2026-10-28" / "DSC_0001.JPG").unlink()
        scan = self._scan()
        removed = []

        def fake(paths):
            for p in paths:
                Path(p).unlink()
                removed.append(p)
            return len(paths), []

        ledger = ledger_for(self.lib)
        try:
            result = cleaner.execute(scan.candidates, "recycle", ledger, self.lib, deleter=fake)
        finally:
            ledger.close()
        self.assertEqual(result.deleted, 1)
        self.assertEqual(len(removed), 1)
        self.assertFalse((self.lib / "2026" / "2026-10-28" / "DSC_0001.NEF").exists())
        # 已被删除的文件不应再次成为候选
        self.assertEqual(self._scan().candidates, [])

    def test_report_mode_writes_csv(self):
        (self.lib / "2026" / "2026-10-28" / "DSC_0001.JPG").unlink()
        scan = self._scan()
        ledger = ledger_for(self.lib)
        try:
            result = cleaner.execute(scan.candidates, "report", ledger, self.lib)
        finally:
            ledger.close()
        self.assertTrue(result.report_path and result.report_path.exists())
        self.assertTrue((self.lib / "2026" / "2026-10-28" / "DSC_0001.NEF").exists())


class UntrackedCase(unittest.TestCase):
    def test_untracked_needs_opt_in(self):
        with tmpdir() as td:
            lib = Path(td) / "lib"
            folder = lib / "old"
            fixtures.make_pair(folder, "IMG_0001", "2020:05:01 10:00:00")
            fixtures.make_pair(folder, "IMG_0002", "2020:05:01 10:05:00")
            (folder / "IMG_0001.JPG").unlink()

            ledger = ledger_for(lib)
            try:
                safe = cleaner.scan(lib, ledger, cleaner.CleanOptions())
                self.assertEqual(safe.candidates, [])
                self.assertTrue(any(c.status == cleaner.STATUS_UNTRACKED for c in safe.report_only))

                risky = cleaner.scan(lib, ledger, cleaner.CleanOptions(allow_untracked=True))
                self.assertEqual({c.path.name for c in risky.candidates}, {"IMG_0001.NEF"})
            finally:
                ledger.close()

    def test_baseline(self):
        with tmpdir() as td:
            lib = Path(td) / "lib"
            folder = lib / "2021"
            fixtures.make_pair(folder, "DSC_1000", "2021:03:02 11:00:00")
            fixtures.make_nef(folder / "DSC_1001.NEF", "2021:03:02 11:10:00")

            ledger = ledger_for(lib)
            try:
                stats = cleaner.build_baseline(lib, ledger)
                self.assertEqual(stats["raws"], 2)
                self.assertEqual(stats["with_keeper"], 1)
                self.assertEqual(stats["without_keeper"], 1)
                self.assertEqual(ledger.pair_status(folder / "DSC_1000.NEF"), 1)
                self.assertEqual(ledger.pair_status(folder / "DSC_1001.NEF"), 0)

                (folder / "DSC_1000.JPG").unlink()
                scan = cleaner.scan(lib, ledger, cleaner.CleanOptions())
                self.assertEqual({c.path.name for c in scan.candidates}, {"DSC_1000.NEF"})
            finally:
                ledger.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
