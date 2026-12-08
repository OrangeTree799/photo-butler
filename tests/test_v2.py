r"""照片管家 2.0 端到端测试：P0 修复、图像处理、工作台、三分类结算、HTTP API。

运行：runtime\python.exe tests\test_v2.py
"""

from __future__ import annotations

import contextlib
import http.client
import io
import json
import os
import shutil
import struct
import sys
import threading
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path
from unittest import mock

from PIL import Image
from PIL.TiffImagePlugin import IFDRational

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))
sys.path.insert(0, str(BASE / "tests"))

from photobutler import cleaner, config, exifread_lite, fsutils, imaging, importer, ledger, media, memories, paths, stats, webapp, workspace, xmp  # noqa: E402
import fixtures  # noqa: E402

RUN_DIR = BASE / ".testtmp"


@contextlib.contextmanager
def tmpdir():
    RUN_DIR.mkdir(parents=True, exist_ok=True)
    path = RUN_DIR / ("v2_" + uuid.uuid4().hex[:8])
    path.mkdir()
    try:
        yield path
    finally:
        shutil.rmtree(path, ignore_errors=True)


def make_real_jpg(
    path: Path,
    size: tuple[int, int] = (320, 240),
    color: tuple[int, int, int] = (90, 140, 200),
    dt_text: str = "2026:11:20 10:15:30",
    orientation: int = 1,
    sharp_pattern: bool = False,
) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    im = Image.new("RGB", size, color)
    if sharp_pattern:
        px = im.load()
        for y in range(20, size[1] - 20, 4):
            for x in range(20, size[0] - 20, 4):
                px[x, y] = (250, 250, 250)
                px[x + 1, y + 1] = (10, 10, 10)
    exif = im.getexif()
    exif[0x010F] = "NIKON CORPORATION"
    exif[0x0110] = "NIKON Z 6"
    exif[0x0112] = orientation
    exif[0x0132] = dt_text
    ex_ifd = exif.get_ifd(0x8769)
    ex_ifd[0x9003] = dt_text
    ex_ifd[0x829A] = IFDRational(1, 500)
    ex_ifd[0x829D] = IFDRational(18, 10)
    ex_ifd[0x8827] = 400
    ex_ifd[0x920A] = IFDRational(50, 1)
    ex_ifd[0xA434] = "NIKKOR Z 50mm f/1.8 S"
    im.save(path, format="JPEG", quality=92, exif=exif.tobytes())
    return path


def make_nef_with_preview(path: Path, dt_text: str = "2026:11:20 10:15:30") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    tiff = fixtures.build_tiff(dt_text=dt_text)
    buf = io.BytesIO()
    Image.new("RGB", (240, 160), (40, 120, 80)).save(buf, format="JPEG", quality=85)
    path.write_bytes(tiff + b"\x00" * 64 + buf.getvalue())
    return path


def fake_recycle(paths):
    ok = 0
    errs = []
    for p in paths:
        pp = Path(p)
        if pp.exists():
            pp.unlink()
            ok += 1
        else:
            errs.append(f"missing: {p}")
    return ok, errs


class TestP0Fixes(unittest.TestCase):
    def test_extended_exif_fields(self):
        with tmpdir() as td:
            jpg = make_real_jpg(Path(td) / "DSC_0001.JPG")
            info = exifread_lite.read_exif(jpg)
            self.assertIsNotNone(info)
            self.assertEqual(info.exposure, "1/500s")
            self.assertEqual(info.fnumber, "f/1.8")
            self.assertEqual(info.iso, 400)
            self.assertEqual(info.focal, "50mm")
            self.assertIn("50mm", info.lens)

    def test_full_exif_nikon_makernote_and_focal35(self):
        with tmpdir() as td:
            # 1) 测试 Nikon MakerNote (0x927C -> 0x0084) 镜头规格 + 全量 EXIF
            im = Image.new("RGB", (200, 120), (80, 90, 100))
            exif = im.getexif()
            exif[0x010F] = "NIKON CORPORATION"
            exif[0x0110] = "NIKON Z6"
            ex_ifd = exif.get_ifd(0x8769)
            ex_ifd[0x8822] = 3        # A 光圈优先
            ex_ifd[0x9207] = 5        # 矩阵测光
            ex_ifd[0x9204] = IFDRational(-2, 3)  # -0.7 EV
            ex_ifd[0xA403] = 0        # 自动白平衡
            ex_ifd[0x9209] = 16       # 未闪光
            ex_ifd[0x920A] = IFDRational(80, 1)
            # 构造标准 Nikon Type 3 MakerNote: "Nikon\x00\x02\x10\x00\x00" + big-endian TIFF header + tag 0x0084
            lens_bytes = struct.pack(">8I", 28, 1, 80, 1, 33, 10, 56, 10)
            mn_ifd = struct.pack(">HHII", 0x0084, 5, 4, 26)  # value offset = 8 (header) + 2 (count) + 12 (entry) + 4 (next) = 26
            mn_tiff = b"MM\x00*\x00\x00\x00\x08" + struct.pack(">H", 1) + mn_ifd + struct.pack(">I", 0) + lens_bytes
            ex_ifd[0x927C] = b"Nikon\x00\x02\x10\x00\x00" + mn_tiff

            nikon_jpg = Path(td) / "NIKON_TEST.JPG"
            im.save(nikon_jpg, format="JPEG", exif=exif.tobytes())
            info = exifread_lite.read_exif(nikon_jpg)
            self.assertIsNotNone(info)
            self.assertEqual(info.lens, "28-80mm f/3.3-5.6")
            self.assertEqual(info.exposure_program, "A 光圈优先")
            self.assertEqual(info.metering_mode, "矩阵测光")
            self.assertEqual(info.exposure_bias, "-0.7 EV")
            self.assertEqual(info.white_balance, "自动")
            self.assertEqual(info.flash, "未闪光")
            self.assertEqual((info.width, info.height), (200, 120))

            # 2) 测试 Canon EOS R50 等效 35mm 焦距换算 (38 * 1.6 -> 61mm)
            im2 = Image.new("RGB", (160, 100), (80, 90, 100))
            ex2 = im2.getexif()
            ex2[0x010F] = "Canon"
            ex2[0x0110] = "Canon EOS R50"
            ex2_ifd = ex2.get_ifd(0x8769)
            ex2_ifd[0x920A] = IFDRational(38, 1)
            r50_jpg = Path(td) / "R50.JPG"
            im2.save(r50_jpg, format="JPEG", exif=ex2.tobytes())
            info2 = exifread_lite.read_exif(r50_jpg)
            self.assertEqual(info2.focal, "38mm")
            self.assertEqual(info2.focal35, "61mm")
            self.assertEqual(info2.focal_display, "38mm (等效 61mm)")

    def test_fallback_dir_no_case_collision(self):
        with mock.patch.dict(os.environ, {"APPDATA": "", "LOCALAPPDATA": ""}):
            fb = ledger._fallback_base()
            self.assertNotEqual(fb.name.lower(), "photobutler")

    def test_merge_split_ledger(self):
        with tmpdir() as td:
            lib = Path(td) / "lib"
            (lib / "原片").mkdir(parents=True)
            main_lg = ledger.ledger_for(lib)
            main_lg.add_file("b1", "src1", lib / "原片" / "A.NEF", "raw", "h1", 100, 1)
            main_lg.close()

            split_lg = ledger.ledger_for(lib / "原片")
            b2 = split_lg.start_batch("copy", "E:", str(lib / "原片"), 2)
            split_lg.add_file(b2, "src1", lib / "原片" / "A.NEF", "raw", "h1", 100, 1)  # duplicate
            split_lg.add_file(b2, "src2", lib / "原片" / "B.NEF", "raw", "h2", 200, 1)  # new
            split_lg.log_op(b2, "copy", "src2", "dst2")
            split_lg.finish_batch(b2, 2)
            split_lg.close()

            res = ledger.merge_split_ledger(lib)
            self.assertTrue(res["merged"])
            self.assertEqual(res["files"], 1)
            self.assertEqual(res["batches"], 1)
            self.assertFalse((lib / "原片" / ".photo-butler" / "ledger.db").exists())
            self.assertTrue(Path(res["backup_split"]).is_file())
            self.assertTrue(list((lib / ".photo-butler" / "backup").glob("ledger_*_before_merge_*.db")))

            merged = ledger.ledger_for(lib)
            try:
                self.assertEqual(merged.stats()["files"], 2)
            finally:
                merged.close()

    def test_cross_year_same_stem_not_falsely_protected(self):
        with tmpdir() as td:
            lib = Path(td) / "lib"
            old_dir = lib / "原片" / "2024" / "2024-01-01"
            new_dir = lib / "原片" / "2026" / "2026-11-20"
            fixtures.make_pair(old_dir, "DSC_0001", "2024:01:01 10:00:00")
            fixtures.make_pair(new_dir, "DSC_0001", "2026:11:20 10:00:00")

            lg = ledger.ledger_for(lib)
            try:
                cleaner.build_baseline(lib, lg)
                (new_dir / "DSC_0001.JPG").unlink()
                scan = cleaner.scan(lib, lg, cleaner.CleanOptions(search_global=True))
                self.assertEqual({c.path for c in scan.candidates}, {new_dir / "DSC_0001.NEF"})
            finally:
                lg.close()


class TestImagingAndWorkspace(unittest.TestCase):
    def test_imaging_preview_rotation_sharpness_hist(self):
        with tmpdir() as td:
            cache = Path(td) / "cache"
            rot_jpg = make_real_jpg(Path(td) / "rot.jpg", size=(200, 100), orientation=6)
            sharp_jpg = make_real_jpg(Path(td) / "sharp.jpg", size=(240, 180), sharp_pattern=True)
            blur_jpg = make_real_jpg(Path(td) / "blur.jpg", size=(240, 180), sharp_pattern=False)
            nef = make_nef_with_preview(Path(td) / "raw.NEF")

            thumb = imaging.get_cached_jpeg(rot_jpg, cache, max_dim=120)
            self.assertIsNotNone(thumb)
            with Image.open(io.BytesIO(thumb)) as im:
                self.assertGreater(im.height, im.width)  # orientation=6 rotated 200x100 -> vertical

            raw_thumb = imaging.get_cached_jpeg(nef, cache, max_dim=180)
            self.assertIsNotNone(raw_thumb)

            self.assertGreater(
                imaging.sharpness_score(sharp_jpg, cache),
                imaging.sharpness_score(blur_jpg, cache),
            )
            hist = imaging.image_histogram(sharp_jpg, cache)
            self.assertIsNotNone(hist)
            self.assertEqual(len(hist["luma"]), 64)

    def test_workspace_cull_settle_strip_and_exports(self):
        with tmpdir() as td:
            lib = Path(td) / "lib"
            batch_dir = lib / "原片" / "2026" / "2026-11-20_测试"
            exports = lib / "成片"
            exports.mkdir(parents=True)

            # 2 张连拍 + 1 张留JPG + 1 张废片 + 1 张纯RAW + 1 张未标
            make_real_jpg(batch_dir / "DSC_0001.JPG", dt_text="2026:11:20 10:00:00")
            make_nef_with_preview(batch_dir / "DSC_0001.NEF", dt_text="2026:11:20 10:00:00")
            make_real_jpg(batch_dir / "DSC_0002.JPG", dt_text="2026:11:20 10:00:01")
            make_nef_with_preview(batch_dir / "DSC_0002.NEF", dt_text="2026:11:20 10:00:01")
            make_real_jpg(batch_dir / "DSC_0003.JPG", dt_text="2026:11:20 10:05:00")
            make_nef_with_preview(batch_dir / "DSC_0003.NEF", dt_text="2026:11:20 10:05:00")
            make_real_jpg(batch_dir / "DSC_0004.JPG", dt_text="2026:11:20 10:06:00")
            make_nef_with_preview(batch_dir / "DSC_0004.NEF", dt_text="2026:11:20 10:06:00")
            make_nef_with_preview(batch_dir / "DSC_0005.NEF", dt_text="2026:11:20 10:07:00")
            make_real_jpg(exports / "DSC_0001-1.jpg")

            empty_dir = lib / "原片" / "2026" / "2026-11-21_空"
            empty_dir.mkdir(parents=True)

            batches = workspace.list_batches(lib)
            self.assertEqual(len(batches), 2)
            b = next(x for x in batches if x["name"] == "2026-11-20_测试")
            b_empty = next(x for x in batches if x["name"] == "2026-11-21_空")
            self.assertEqual(b_empty["status"], "empty")

            photos = workspace.get_batch_photos(lib, b["id"], burst_gap_sec=2.5)
            shots = {s["stem"]: s for s in photos["shots"]}
            self.assertEqual(shots["DSC_0001"]["burst_id"], shots["DSC_0002"]["burst_id"])
            self.assertGreater(shots["DSC_0001"]["burst_id"], 0)
            self.assertEqual(shots["DSC_0003"]["burst_id"], 0)
            self.assertTrue(shots["DSC_0001"]["in_exports"])

            workspace.save_marks(lib, b["id"], {
                shots["DSC_0001"]["key"]: "pick",
                shots["DSC_0002"]["key"]: "jpg",
                shots["DSC_0003"]["key"]: "trash",
            }, last_index=1)

            preview = workspace.preview_settle(lib, b["id"])
            self.assertEqual(preview["counts"]["pick"], 1)
            self.assertEqual(preview["counts"]["jpg"], 1)
            self.assertEqual(preview["counts"]["trash"], 1)
            self.assertEqual(preview["counts"]["unmarked"], 2)

            res = workspace.settle_batch(lib, b["id"], write_xmp=True, deleter=fake_recycle)
            self.assertEqual(res["picked"], 1)
            self.assertEqual(res["stripped_raw"], 1)
            self.assertEqual(res["trashed_shots"], 1)
            self.assertTrue((lib / "精选" / "2026-11-20_测试" / "DSC_0001.JPG").exists())
            self.assertTrue((lib / "精选" / "2026-11-20_测试" / "DSC_0001.xmp").exists())
            self.assertTrue((batch_dir / "DSC_0002.JPG").exists())
            self.assertFalse((batch_dir / "DSC_0002.NEF").exists())
            self.assertFalse((batch_dir / "DSC_0003.JPG").exists())
            self.assertFalse((batch_dir / "DSC_0003.NEF").exists())
            # 未标记的 DSC_0004 和 纯 RAW DSC_0005 保持不动
            self.assertTrue((batch_dir / "DSC_0004.JPG").exists())
            self.assertTrue((batch_dir / "DSC_0004.NEF").exists())
            self.assertTrue((batch_dir / "DSC_0005.NEF").exists())

            # 整批只留 JPG：应只删 DSC_0004.NEF，不动精选 DSC_0001.NEF 和 纯RAW DSC_0005.NEF
            strip_res = workspace.strip_batch_raws(lib, b["id"], keep_picked=True, deleter=fake_recycle)
            self.assertEqual(strip_res["deleted"], 1)
            self.assertTrue((batch_dir / "DSC_0001.NEF").exists())
            self.assertFalse((batch_dir / "DSC_0004.NEF").exists())
            self.assertTrue((batch_dir / "DSC_0005.NEF").exists())

            # 删除空目录
            workspace.delete_empty_batch(lib, b_empty["id"])
            self.assertFalse(empty_dir.exists())

            # 列表应显示 精选 1 张、已出片 1/1
            batches_after = workspace.list_batches(lib)
            self.assertEqual(len(batches_after), 1)
            self.assertEqual(batches_after[0]["picked_count"], 1)
            self.assertEqual(batches_after[0]["exported_count"], 1)


class TestWebAppApi(unittest.TestCase):
    def test_end_to_end_http_api(self):
        with tmpdir() as td:
            lib = Path(td) / "lib"
            card = Path(td) / "card"
            (lib / "原片").mkdir(parents=True)
            make_real_jpg(card / "DCIM" / "100NIKON" / "DSC_0101.JPG", dt_text="2026:11:25 09:00:00")
            make_nef_with_preview(card / "DCIM" / "100NIKON" / "DSC_0101.NEF", dt_text="2026:11:25 09:00:00")
            make_real_jpg(card / "DCIM" / "100NIKON" / "DSC_0102.JPG", dt_text="2026:11:25 09:00:01")
            make_nef_with_preview(card / "DCIM" / "100NIKON" / "DSC_0102.NEF", dt_text="2026:11:25 09:00:01")
            make_real_jpg(card / "DCIM" / "100NIKON" / "DSC_0103.JPG", dt_text="2026:11:25 09:05:00")
            make_nef_with_preview(card / "DCIM" / "100NIKON" / "DSC_0103.NEF", dt_text="2026:11:25 09:05:00")

            with mock.patch.object(workspace, "recycle_paths", side_effect=fake_recycle), \
                 mock.patch.object(cleaner, "recycle_paths", side_effect=fake_recycle):
                server, state, port = webapp.start_server(port=0, auto_exit=False)
                with state.lock:
                    state.cfg["library_root"] = str(lib)
                    state.cfg["last_lib"] = str(lib)
                t = threading.Thread(target=server.serve_forever, daemon=True)
                t.start()
                try:
                    base = f"http://127.0.0.1:{port}"
                    hdrs = {"X-PB-Token": state.token}

                    # 未带 token 必须 403
                    try:
                        urllib.request.urlopen(f"{base}/api/overview", timeout=3)
                        self.fail("expected 403")
                    except urllib.error.HTTPError as exc:
                        self.assertEqual(exc.code, 403)
                        exc.close()

                    def call(path, method="GET", body=None):
                        data = json.dumps(body).encode("utf-8") if body is not None else None
                        req = urllib.request.Request(
                            f"{base}{path}",
                            data=data,
                            headers={**hdrs, **({"Content-Type": "application/json"} if data else {})},
                            method=method,
                        )
                        with urllib.request.urlopen(req, timeout=5) as resp:
                            ctype = resp.headers.get("Content-Type", "")
                            raw = resp.read()
                            return json.loads(raw.decode("utf-8")) if "json" in ctype else raw

                    def run_job(path, body):
                        job_id = call(path, "POST", body)["job_id"]
                        for _ in range(80):
                            j = call(f"/api/job/{job_id}")
                            if j["status"] == "done":
                                return j["result"]
                            if j["status"] == "error":
                                self.fail(f"job error: {j['error']}")
                            time.sleep(0.05)
                        self.fail("job timeout")

                    ov = call("/api/overview")
                    self.assertEqual(ov["health"]["library_root"], str(lib))
                    self.assertIn("picked", ov["dirs"])
                    self.assertIn("cache", ov["health"])

                    scan = run_job("/api/import/scan", {"sources": [str(card)]})
                    self.assertEqual(len(scan["groups"]), 1)
                    g = scan["groups"][0]

                    # 预览图接口可用
                    thumb = call(f"/api/img/thumb?path={urllib.parse.quote(g['samples'][0])}")
                    self.assertTrue(thumb.startswith(b"\xff\xd8"))

                    imp = run_job("/api/import/execute", {
                        "scan_id": scan["scan_id"],
                        "group_names": {g["key"]: f"{g['date']}_银杏"},
                        "copy_only": True,
                        "verify": True,
                    })
                    self.assertEqual(imp["copied"], 6)
                    bid = imp["created_batches"][0]["id"]

                    photos = call(f"/api/batch/{bid}/photos")
                    self.assertEqual(len(photos["shots"]), 3)
                    s1, s2, _s3 = photos["shots"]
                    self.assertGreater(s1["burst_id"], 0)

                    hist = call(f"/api/img/histogram?path={urllib.parse.quote(s1['preview_path'])}")
                    self.assertEqual(len(hist["luma"]), 64)
                    self.assertIn("tone_tag", hist)
                    self.assertTrue(isinstance(hist["tips"], list) and len(hist["tips"]) >= 1)

                    roi_res = call(f"/api/batch/{bid}/roi-sharpness", "POST", {
                        "keys": [s1["key"], s2["key"]],
                        "roi": [0.2, 0.2, 0.8, 0.8],
                    })
                    self.assertIn(s1["key"], roi_res["scores"])

                    call(f"/api/batch/{bid}/marks", "POST", {
                        "updates": {s1["key"]: "pick", s2["key"]: "jpg"},
                        "viewed": [s1["key"], s2["key"]],
                        "last_index": 1,
                    })
                    sp_all = call(f"/api/batch/{bid}/settle-preview?auto_pick_unmarked=1&only_viewed=0")
                    self.assertEqual(sp_all["counts"]["pick"], 2)  # s1 + unmarked _s3
                    self.assertEqual(sp_all["unviewed_auto_pick_count"], 1)

                    sp_viewed = call(f"/api/batch/{bid}/settle-preview?auto_pick_unmarked=1&only_viewed=1")
                    self.assertEqual(sp_viewed["counts"]["pick"], 1)
                    self.assertEqual(sp_viewed["counts"]["unmarked"], 1)

                    settle_res = run_job(f"/api/batch/{bid}/settle", {
                        "write_xmp": False,
                        "auto_pick_unmarked": True,
                        "only_viewed": True,
                    })
                    self.assertEqual(settle_res["picked"], 1)
                    self.assertEqual(settle_res["stripped_raw"], 1)
                    self.assertTrue((lib / "精选" / "2026-11-25_银杏" / "DSC_0101.JPG").is_file())
                    self.assertFalse((lib / "原片" / "2026" / "2026-11-25_银杏" / "DSC_0102.NEF").exists())
                    self.assertTrue((lib / "原片" / "2026" / "2026-11-25_银杏" / "DSC_0103.NEF").is_file())

                    # 拍照统计接口
                    st_res = run_job("/api/stats", {"year": "2026", "refresh": False})
                    self.assertEqual(st_res["total_shots"], 3)
                    self.assertEqual(st_res["picked_shots"], 1)

                    # 造一个未进精选的孤立 RAW（DSC_0103）测试体检页精确勾选清理
                    (lib / "原片" / "2026" / "2026-11-25_银杏" / "DSC_0103.JPG").unlink()
                    cscan = run_job("/api/clean/scan", {"search_global": True, "allow_untracked": False})
                    self.assertEqual(cscan["orphan_count"], 1)
                    self.assertEqual(cscan["candidates"][0]["name"], "DSC_0103.NEF")
                    cexec = run_job("/api/clean/execute", {
                        "scan_id": cscan["scan_id"],
                        "paths": [cscan["candidates"][0]["path"]],
                        "mode": "recycle",
                    })
                    self.assertEqual(cexec["deleted"], 1)

                    cleared = call("/api/cache/clear", "POST", {})
                    self.assertGreaterEqual(cleared["deleted_files"], 1)
                finally:
                    server.shutdown()
                    server.server_close()

    def test_web_api_import_selected_dates(self):
        with tmpdir() as td:
            lib = Path(td) / "lib"
            card = Path(td) / "card"
            (lib / "原片").mkdir(parents=True)
            dates = [
                ("2026:10:01 10:00:00", "DSC_1001"),
                ("2026:10:02 11:00:00", "DSC_1002"),
                ("2026:10:03 12:00:00", "DSC_1003"),
            ]
            for dt_text, stem in dates:
                make_real_jpg(card / "DCIM" / "100NIKON" / f"{stem}.JPG", dt_text=dt_text)
                make_nef_with_preview(card / "DCIM" / "100NIKON" / f"{stem}.NEF", dt_text=dt_text)

            server, state, port = webapp.start_server(port=0, auto_exit=False)
            with state.lock:
                state.cfg["library_root"] = str(lib)
                state.cfg["last_lib"] = str(lib)
            t = threading.Thread(target=server.serve_forever, daemon=True)
            t.start()
            try:
                base = f"http://127.0.0.1:{port}"
                hdrs = {"X-PB-Token": state.token}

                def call(path, method="GET", body=None):
                    data = json.dumps(body).encode("utf-8") if body is not None else None
                    req = urllib.request.Request(
                        f"{base}{path}",
                        data=data,
                        headers={**hdrs, **({"Content-Type": "application/json"} if data else {})},
                        method=method,
                    )
                    with urllib.request.urlopen(req, timeout=5) as resp:
                        ctype = resp.headers.get("Content-Type", "")
                        raw = resp.read()
                        return json.loads(raw.decode("utf-8")) if "json" in ctype else raw

                def run_job(path, body):
                    job_id = call(path, "POST", body)["job_id"]
                    for _ in range(80):
                        j = call(f"/api/job/{job_id}")
                        if j["status"] == "done":
                            return j["result"]
                        if j["status"] == "error":
                            self.fail(f"job error: {j['error']}")
                        time.sleep(0.05)
                    self.fail("job timeout")

                scan = run_job("/api/import/scan", {"sources": [str(card)]})
                groups = scan["groups"]
                self.assertEqual(len(groups), 3)
                by_date = {g["date"]: g for g in groups}
                self.assertEqual(set(by_date.keys()), {"2026-10-01", "2026-10-02", "2026-10-03"})

                # 未选择任何批次应返回 400
                with self.assertRaises(urllib.error.HTTPError) as cm:
                    call("/api/import/execute", "POST", {
                        "scan_id": scan["scan_id"],
                        "selected_keys": [],
                    })
                self.assertEqual(cm.exception.code, 400)
                cm.exception.close()

                # 仅导入 10-01 与 10-03
                g1, g2, g3 = by_date["2026-10-01"], by_date["2026-10-02"], by_date["2026-10-03"]
                imp1 = run_job("/api/import/execute", {
                    "scan_id": scan["scan_id"],
                    "selected_keys": [g1["key"], g3["key"]],
                    "group_names": {g1["key"]: "2026-10-01_出发", g3["key"]: "2026-10-03_返程"},
                    "copy_only": True,
                    "verify": True,
                })
                self.assertEqual(imp1["copied"], 4)
                self.assertEqual(len(imp1["created_batches"]), 2)
                self.assertEqual(set(imp1["imported_keys"]), {g1["key"], g3["key"]})

                year_dir = lib / "原片" / "2026"
                self.assertTrue((year_dir / "2026-10-01_出发").is_dir())
                self.assertTrue((year_dir / "2026-10-03_返程").is_dir())
                self.assertFalse((year_dir / "2026-10-02").exists())

                # 使用同一个 scan_id 续导 10-02
                imp2 = run_job("/api/import/execute", {
                    "scan_id": scan["scan_id"],
                    "selected_keys": [g2["key"]],
                    "group_names": {g2["key"]: "2026-10-02_途中"},
                    "copy_only": True,
                    "verify": True,
                })
                self.assertEqual(imp2["copied"], 2)
                self.assertEqual(len(imp2["created_batches"]), 1)
                self.assertEqual(imp2["imported_keys"], [g2["key"]])
                self.assertTrue((year_dir / "2026-10-02_途中" / "DSC_1002.JPG").is_file())
                self.assertTrue((year_dir / "2026-10-02_途中" / "DSC_1002.NEF").is_file())
            finally:
                server.shutdown()
                server.server_close()


class TestV21Features(unittest.TestCase):
    def test_roi_sharpness_advice_and_cache_prune(self):
        with tmpdir() as td:
            cache = Path(td) / "cache"
            # 左半边纯平灰，右半边高对比棋盘格
            split_path = Path(td) / "split.jpg"
            im = Image.new("RGB", (400, 200), (120, 120, 120))
            px = im.load()
            for y in range(20, 180, 2):
                for x in range(220, 380, 2):
                    px[x, y] = (250, 250, 250)
                    px[x + 1, y + 1] = (10, 10, 10)
            im.save(split_path, format="JPEG", quality=95)

            blur_score = imaging.roi_sharpness_score(split_path, (0.05, 0.1, 0.45, 0.9))
            sharp_score = imaging.roi_sharpness_score(split_path, (0.55, 0.1, 0.95, 0.9))
            self.assertGreater(sharp_score, blur_score * 5 + 10)

            # 过曝建议 / 普通暗图 / 高 ISO 夜景防误判
            over_path = make_real_jpg(Path(td) / "over.jpg", color=(255, 255, 255))
            over_hist = imaging.image_histogram(over_path, cache)
            self.assertIn("溢出", over_hist["tone_tag"])

            dark_path = make_real_jpg(Path(td) / "dark.jpg", color=(18, 18, 18))
            low_iso_exif = exifread_lite.ExifInfo(iso=100, exposure="1/125s")
            dark_hist = imaging.image_histogram(dark_path, cache, exif=low_iso_exif)
            self.assertIn("暗", dark_hist["tone_tag"])

            night_exif = exifread_lite.ExifInfo(iso=3200, exposure="15s")
            night_hist = imaging.image_histogram(dark_path, cache, exif=night_exif)
            self.assertIn("夜景", night_hist["tone_tag"])

            # 缓存统计、上限淘汰与一键清空
            st_before = imaging.cache_stats(cache)
            self.assertGreater(st_before["files"], 0)
            deleted = imaging.prune_cache_if_needed(cache, max_bytes=100)
            self.assertGreater(deleted, 0)
            cleared = imaging.clear_cache(cache)
            self.assertEqual(imaging.cache_stats(cache)["files"], 0)
            self.assertGreaterEqual(cleared["deleted_files"], 0)

    def test_auto_pick_unmarked_and_only_viewed_settle(self):
        with tmpdir() as td:
            lib = Path(td) / "lib"
            bdir = lib / "原片" / "2026" / "2026-11-28_测试"
            for idx, name in enumerate(("DSC_0001", "DSC_0002", "DSC_0003", "DSC_0004"), 1):
                make_real_jpg(bdir / f"{name}.JPG", dt_text=f"2026:11:28 10:0{idx}:00")
                make_nef_with_preview(bdir / f"{name}.NEF", dt_text=f"2026:11:28 10:0{idx}:00")

            bid = workspace.list_batches(lib)[0]["id"]
            photos = {s["stem"]: s for s in workspace.get_batch_photos(lib, bid)["shots"]}

            # 只标 0001 留JPG、0002 废片；0003 已看未标；0004 未看未标
            workspace.save_marks(
                lib,
                bid,
                {photos["DSC_0001"]["key"]: "jpg", photos["DSC_0002"]["key"]: "trash"},
                viewed_keys=[photos["DSC_0001"]["key"], photos["DSC_0002"]["key"], photos["DSC_0003"]["key"]],
            )

            p_all = workspace.preview_settle(lib, bid, auto_pick_unmarked=True, only_viewed=False)
            self.assertEqual(p_all["counts"]["pick"], 2)
            self.assertEqual(p_all["unviewed_auto_pick_count"], 1)

            p_view = workspace.preview_settle(lib, bid, auto_pick_unmarked=True, only_viewed=True)
            self.assertEqual(p_view["counts"]["pick"], 1)
            self.assertEqual(p_view["counts"]["unmarked"], 1)

            res = workspace.settle_batch(
                lib, bid, auto_pick_unmarked=True, only_viewed=True, deleter=fake_recycle
            )
            self.assertEqual(res["picked"], 1)
            self.assertTrue((lib / "精选" / "2026-11-28_测试" / "DSC_0003.JPG").is_file())
            self.assertFalse((lib / "精选" / "2026-11-28_测试" / "DSC_0004.JPG").exists())
            self.assertTrue((bdir / "DSC_0004.JPG").is_file())
            self.assertTrue((bdir / "DSC_0004.NEF").is_file())

    def test_stats_compute_and_cache(self):
        with tmpdir() as td:
            lib = Path(td) / "lib"
            d1 = lib / "原片" / "2025" / "2025-10-01_旧游"
            d2 = lib / "原片" / "2026" / "2026-11-20_秋色"
            make_real_jpg(d1 / "DSC_0001.JPG", dt_text="2025:10:01 08:00:00")
            make_real_jpg(d2 / "DSC_0002.JPG", dt_text="2026:11:20 14:00:00")
            make_nef_with_preview(d2 / "DSC_0002.NEF", dt_text="2026:11:20 14:00:00")
            make_real_jpg(d2 / "DSC_0003.JPG", dt_text="2026:11:20 14:05:00")
            make_real_jpg(lib / "精选" / "2026-11-20_秋色" / "DSC_0002.JPG")
            make_real_jpg(lib / "成片" / "DSC_0002-1.jpg")

            all_st = stats.compute_stats(lib, year="all")
            self.assertEqual(all_st["total_shots"], 3)
            self.assertEqual(all_st["years"], ["2026", "2025"])

            y26 = stats.compute_stats(lib, year="2026")
            self.assertEqual(y26["total_shots"], 2)  # RAW+JPG 算 1 次快门
            self.assertEqual(y26["picked_shots"], 1)
            self.assertEqual(y26["exported_shots"], 1)
            self.assertEqual(y26["pick_rate_pct"], 50.0)
            self.assertEqual(y26["export_rate_pct"], 100.0)
            # 命中缓存后再跑一次结果一致
            y26_cached = stats.compute_stats(lib, year="2026", force_refresh=False)
            self.assertEqual(y26_cached["total_shots"], 2)


class TestV211Hardening(unittest.TestCase):
    def test_auto_backup_meta_rolling_retention(self):
        with tmpdir() as td:
            lib = Path(td) / "lib"
            lg = ledger.ledger_for(lib)
            lg.add_file("b1", "s1", lib / "原片" / "A.NEF", "raw", "h1", 10, 1)
            lg.close()
            marks_dir = ledger.cull_marks_dir(lib)
            (marks_dir / "batch1.json").write_text('{"marks":{"a":"jpg"}}', encoding="utf-8")

            created = []
            for _ in range(5):
                b = ledger.auto_backup_meta(lib, keep=3)
                self.assertIsNotNone(b)
                created.append(b)
                time.sleep(0.02)

            auto_dirs = [p for p in (lib / ".photo-butler" / "backup" / "auto").iterdir() if p.is_dir()]
            self.assertEqual(len(auto_dirs), 3)
            newest = sorted(auto_dirs, key=lambda p: p.name)[-1]
            self.assertTrue((newest / "ledger.db").is_file())
            self.assertTrue((newest / "cull_marks" / "batch1.json").is_file())

    def test_link_or_copy_checks_quick_hash_on_same_size(self):
        with tmpdir() as td:
            src = Path(td) / "src.jpg"
            dst = Path(td) / "dst.jpg"
            src.write_bytes(b"A" * 2048)
            dst.write_bytes(b"B" * 2048)  # 同大小不同内容
            op = workspace._link_or_copy(src, dst)
            self.assertIn(op, ("linked", "copied"))
            self.assertEqual(dst.read_bytes(), b"A" * 2048)
            # 再次调用内容一致则直接返回 exists
            self.assertEqual(workspace._link_or_copy(src, dst), "exists")

    def test_preview_settle_items_and_unviewed_count(self):
        with tmpdir() as td:
            lib = Path(td) / "lib"
            bdir = lib / "原片" / "2026" / "2026-11-29_核对"
            make_real_jpg(bdir / "DSC_0001.JPG", dt_text="2026:11:29 10:00:00")
            make_nef_with_preview(bdir / "DSC_0001.NEF", dt_text="2026:11:29 10:00:00")
            make_real_jpg(bdir / "DSC_0002.JPG", dt_text="2026:11:29 10:01:00")
            make_nef_with_preview(bdir / "DSC_0002.NEF", dt_text="2026:11:29 10:01:00")
            make_real_jpg(bdir / "DSC_0003.JPG", dt_text="2026:11:29 10:02:00")

            bid = workspace.list_batches(lib)[0]["id"]
            shots = {s["stem"]: s for s in workspace.get_batch_photos(lib, bid)["shots"]}
            workspace.save_marks(
                lib,
                bid,
                {shots["DSC_0001"]["key"]: "jpg", shots["DSC_0002"]["key"]: "trash"},
                viewed_keys=[shots["DSC_0001"]["key"], shots["DSC_0002"]["key"]],
            )
            pv = workspace.preview_settle(lib, bid, auto_pick_unmarked=True, only_viewed=True)
            self.assertEqual(pv["unviewed_unmarked_count"], 1)
            self.assertEqual(pv["counts"]["unmarked"], 1)
            self.assertEqual(len(pv["items"]["jpg"]), 1)
            self.assertEqual(pv["items"]["jpg"][0]["raw_name"], "DSC_0001.NEF")
            self.assertEqual(len(pv["items"]["trash"]), 1)
            self.assertEqual(pv["items"]["unmarked"], ["DSC_0003"])

    def test_webapp_security_token_redirect_host_and_method(self):
        with tmpdir() as td:
            lib = Path(td) / "lib"
            (lib / "原片").mkdir(parents=True)
            server, state, port = webapp.start_server(port=0, auto_exit=False)
            with state.lock:
                state.cfg["library_root"] = str(lib)
                state.cfg["last_lib"] = str(lib)
            t = threading.Thread(target=server.serve_forever, daemon=True)
            t.start()
            try:
                # 1) GET /?token=... 应 302 跳转至 / 并种下 HttpOnly Cookie
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                conn.request("GET", f"/?token={urllib.parse.quote(state.token)}")
                r1 = conn.getresponse()
                r1.read()
                self.assertEqual(r1.status, 302)
                self.assertEqual(r1.getheader("Location"), "/")
                set_cookie = r1.getheader("Set-Cookie") or ""
                self.assertIn(f"pb_token={state.token}", set_cookie)
                self.assertIn("HttpOnly", set_cookie)
                conn.close()

                # 2) 用 Cookie 请求干净的 / 应返回 200 HTML
                conn2 = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                conn2.request("GET", "/", headers={"Cookie": f"pb_token={state.token}"})
                r2 = conn2.getresponse()
                body2 = r2.read()
                self.assertEqual(r2.status, 200)
                self.assertIn(b"<title>", body2)
                conn2.close()

                # 3) 伪造 Host 头必须 403
                conn3 = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                conn3.request("GET", "/api/ping", headers={"Host": "evil.example", "X-PB-Token": state.token})
                r3 = conn3.getresponse()
                r3.read()
                self.assertEqual(r3.status, 403)
                conn3.close()

                # 4) GET 方式调 delete-empty 不可触发（404）
                conn4 = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                conn4.request("GET", "/api/batch/abc/delete-empty", headers={"X-PB-Token": state.token})
                r4 = conn4.getresponse()
                r4.read()
                self.assertEqual(r4.status, 404)
                conn4.close()
            finally:
                server.shutdown()
                server.server_close()


class TestV22MemoriesAndGallery(unittest.TestCase):
    @staticmethod
    def _make_textured_jpg(
        path: Path,
        size: tuple[int, int] = (3600, 2400),
        dt_text: str = "2026:11:20 10:15:30",
        orientation: int = 1,
        quality: int = 95,
    ) -> Path:
        import numpy as np

        path.parent.mkdir(parents=True, exist_ok=True)
        rng = np.random.default_rng(42)
        arr = rng.integers(0, 255, size=(size[1], size[0], 3), dtype=np.uint8)
        im = Image.fromarray(arr, mode="RGB")
        exif = im.getexif()
        exif[0x010F] = "NIKON CORPORATION"
        exif[0x0110] = "NIKON Z6"
        exif[0x0112] = orientation
        exif[0x0132] = dt_text
        ex_ifd = exif.get_ifd(0x8769)
        ex_ifd[0x9003] = dt_text
        ex_ifd[0x920A] = IFDRational(50, 1)
        im.save(path, format="JPEG", quality=quality, exif=exif.tobytes())
        return path

    def test_settle_archive_to_memories_and_raw_failure_guard(self):
        with tmpdir() as td:
            lib = Path(td) / "lib"
            bdir = lib / "原片" / "2026" / "2026-11-28_旅行"
            make_real_jpg(bdir / "DSC_0001.JPG", dt_text="2026:11:28 10:00:00")
            make_nef_with_preview(bdir / "DSC_0001.NEF", dt_text="2026:11:28 10:00:00")
            make_real_jpg(bdir / "DSC_0002.JPG", dt_text="2026:11:28 10:05:00")
            make_nef_with_preview(bdir / "DSC_0002.NEF", dt_text="2026:11:28 10:05:00")
            make_real_jpg(bdir / "DSC_0003.JPG", dt_text="2026:11:28 10:10:00")
            make_nef_with_preview(bdir / "DSC_0003.NEF", dt_text="2026:11:28 10:10:00")

            bid = workspace.list_batches(lib)[0]["id"]
            shots = {s["stem"]: s for s in workspace.get_batch_photos(lib, bid)["shots"]}
            workspace.save_marks(
                lib,
                bid,
                {
                    shots["DSC_0001"]["key"]: "pick",
                    shots["DSC_0002"]["key"]: "jpg",
                    shots["DSC_0003"]["key"]: "jpg",
                },
                viewed_keys=[s["key"] for s in shots.values()],
            )

            # 模拟 DSC_0003.NEF 删除失败：只应移走 DSC_0002.JPG，DSC_0003.JPG 必须留在原片防孤立 RAW
            def partial_fail_recycle(paths):
                ok = 0
                errs = []
                for p in paths:
                    pp = Path(p)
                    if pp.name == "DSC_0003.NEF":
                        errs.append("simulated locked file")
                        continue
                    if pp.exists():
                        pp.unlink()
                        ok += 1
                return ok, errs

            res = workspace.settle_batch(
                lib, bid, archive_to_memories=True, deleter=partial_fail_recycle
            )
            self.assertEqual(res["memory_linked_pick"], 1)
            self.assertEqual(res["memory_moved_jpg"], 1)

            mem_dir = lib / "回忆" / "2026" / "2026-11-28_旅行"
            self.assertTrue((mem_dir / "DSC_0001.JPG").is_file())
            self.assertTrue((mem_dir / "DSC_0002.JPG").is_file())
            self.assertFalse((mem_dir / "DSC_0003.JPG").exists())
            # 原片：0001 保留 RAW+JPG；0002 JPG 已移走、NEF 已删；0003 仍保留防孤立
            self.assertTrue((bdir / "DSC_0001.JPG").is_file())
            self.assertTrue((bdir / "DSC_0001.NEF").is_file())
            self.assertFalse((bdir / "DSC_0002.JPG").exists())
            self.assertFalse((bdir / "DSC_0002.NEF").exists())
            self.assertTrue((bdir / "DSC_0003.JPG").is_file())

    def test_backfill_and_sync_exports_with_cross_year_guard(self):
        with tmpdir() as td:
            lib = Path(td) / "lib"
            bdir = lib / "原片" / "2026" / "2026-11-20_秋游"
            # 0001: 精修(有RAW+在精选); 0002: 独立留念JPG(无RAW)
            make_real_jpg(bdir / "DSC_0001.JPG", dt_text="2026:11:20 10:00:00")
            make_nef_with_preview(bdir / "DSC_0001.NEF", dt_text="2026:11:20 10:00:00")
            make_real_jpg(bdir / "DSC_0002.JPG", dt_text="2026:11:20 11:00:00")
            make_real_jpg(lib / "精选" / "2026-11-20_秋游" / "DSC_0001.JPG", dt_text="2026:11:20 10:00:00")

            # 成片：2026 年的 DSC_0001-1.jpg 与 2024 年撞号 DSC_0002-1.jpg
            exp_26 = make_real_jpg(lib / "成片" / "2026-11-20_秋游" / "DSC_0001-1.jpg", dt_text="2026:11:20 10:00:00")
            make_real_jpg(lib / "成片" / "2024-01-01_旧事" / "DSC_0002-1.jpg", dt_text="2024:01:01 09:00:00")

            bid = workspace.list_batches(lib)[0]["id"]
            bf = memories.backfill_memory_from_batch(lib, bid, sync_exports=True, deleter=fake_recycle)
            self.assertEqual(bf["moved_jpg"], 1)
            self.assertEqual(bf["linked_pick"], 1)
            self.assertEqual(bf["sync"]["matched"], 1)
            self.assertEqual(bf["sync"]["replaced"], 1)

            mem_dir = lib / "回忆" / "2026" / "2026-11-20_秋游"
            # 0001 未修相机JPG应被成品 DSC_0001-1.jpg 替换，且不伤原片 DSC_0001.JPG
            self.assertFalse((mem_dir / "DSC_0001.JPG").exists())
            self.assertTrue((mem_dir / "DSC_0001-1.jpg").is_file())
            self.assertTrue((bdir / "DSC_0001.JPG").is_file())
            self.assertTrue(os.path.samefile(mem_dir / "DSC_0001-1.jpg", exp_26))
            # 2024 年的撞号 DSC_0002-1.jpg 不应误替换 2026 年的留念 DSC_0002.JPG
            self.assertTrue((mem_dir / "DSC_0002.JPG").is_file())
            self.assertFalse((mem_dir / "DSC_0002-1.jpg").exists())

            photos = memories.get_memory_photos(lib, bf["memory_id"])
            roles = {p["name"]: p["role"] for p in photos["photos"]}
            self.assertEqual(roles["DSC_0001-1.jpg"], "edited")
            self.assertEqual(roles["DSC_0002.JPG"], "jpg_only")
            p_edited = next(p for p in photos["photos"] if p["name"] == "DSC_0001-1.jpg")
            self.assertTrue(p_edited["orig_path"].endswith("DSC_0001.JPG"))

    def test_add_files_replace_safety_and_slim_pack_zip(self):
        with tmpdir() as td:
            import zipfile

            lib = Path(td) / "lib"
            orig_dir = lib / "原片" / "2026" / "2026-11-22_海边"
            mem_dir = lib / "回忆" / "2026" / "2026-11-22_海边"
            exp_dir = lib / "成片" / "海边"

            # 1) 留念大图（含旋转 orientation=6，检验转正与瘦身体积下降 + EXIF 保留）
            snap_src = self._make_textured_jpg(
                mem_dir / "DSC_0010.JPG", size=(3600, 2400), dt_text="2026:11:22 15:00:00", orientation=6
            )
            snap_orig_bytes = snap_src.stat().st_size

            # 2) 待修相机 JPG（唯一副本无硬链接，测试手动加入成品时必须走回收站而非直接失踪）
            make_real_jpg(mem_dir / "DSC_0011.JPG", dt_text="2026:11:22 15:10:00")
            # 原片中放一个无关底片确认打包清理绝不碰原片和成片
            orig_keep = make_real_jpg(orig_dir / "DSC_0099.JPG", dt_text="2026:11:22 16:00:00")
            edited_big = self._make_textured_jpg(
                exp_dir / "DSC_0011-1.jpg", size=(3200, 2000), dt_text="2026:11:22 15:10:00", orientation=1
            )

            mem_id = memories.encode_memory_id("2026/2026-11-22_海边")
            recycled_log: list[Path] = []

            def track_recycle(paths):
                for p in paths:
                    recycled_log.append(Path(p))
                return fake_recycle(paths)

            add_res = memories.add_files_to_memory(
                lib, mem_id, [edited_big], replace_existing=True, deleter=track_recycle
            )
            self.assertEqual(add_res["replaced"], 1)
            self.assertTrue(any(p.name == "DSC_0011.JPG" for p in recycled_log))
            self.assertTrue((mem_dir / "DSC_0011-1.jpg").is_file())

            # 默认轻度瘦身打包：留念图缩到 <=2560px，精修成品保留原分辨率 3200x2000
            pack_slim = memories.pack_memory(
                lib, mem_id, mode="slim", max_dim=2560, quality=82, shrink_edited=False, overwrite=True
            )
            self.assertTrue(pack_slim["verified"])
            self.assertEqual(pack_slim["slim_count"], 1)
            self.assertEqual(pack_slim["orig_count"], 1)
            self.assertLess(pack_slim["zip_bytes"], pack_slim["src_bytes"])

            with zipfile.ZipFile(pack_slim["zip_path"], "r") as zf:
                self.assertIsNone(zf.testzip())
                # 留念图已转正且长边 <= 2560，保留 EXIF
                with Image.open(io.BytesIO(zf.read("2026-11-22_海边/DSC_0010.JPG"))) as im_s:
                    self.assertEqual(max(im_s.size), 2560)
                    # orientation=6 转正后高 > 宽，且 orientation 重置为 1
                    self.assertGreater(im_s.height, im_s.width)
                    self.assertEqual(im_s.getexif().get(0x0112), 1)
                    self.assertEqual(im_s.getexif().get(0x0132), "2026:11:22 15:00:00")
                    self.assertLess(len(zf.read("2026-11-22_海边/DSC_0010.JPG")), snap_orig_bytes)
                # 精修成品默认保留 3200x2000 原尺寸
                with Image.open(io.BytesIO(zf.read("2026-11-22_海边/DSC_0011-1.jpg"))) as im_e:
                    self.assertEqual(im_e.size, (3200, 2000))

            # 勾选 shrink_edited=True 后，精修也应缩到 2560，且 recycle_after_pack 只清回忆目录，不碰原片和成片
            pack_all_slim = memories.pack_memory(
                lib,
                mem_id,
                mode="slim",
                max_dim=2560,
                quality=82,
                shrink_edited=True,
                overwrite=False,
                recycle_after_pack=True,
                deleter=fake_recycle,
            )
            self.assertEqual(pack_all_slim["slim_count"], 2)
            self.assertEqual(pack_all_slim["recycled_count"], 2)
            self.assertFalse(mem_dir.exists())
            self.assertTrue(Path(pack_all_slim["zip_path"]).is_file())
            self.assertTrue(orig_keep.is_file())
            self.assertTrue(edited_big.is_file())

    def test_exports_gallery_orig_lookup_and_stats_no_double_count(self):
        with tmpdir() as td:
            lib = Path(td) / "lib"
            orig_dir = lib / "原片" / "2026" / "2026-11-25_银杏"
            make_real_jpg(orig_dir / "DSC_0001.JPG", dt_text="2026:11:25 09:00:00")
            make_nef_with_preview(orig_dir / "DSC_0001.NEF", dt_text="2026:11:25 09:00:00")
            # 0002 只留 JPG 已经从原片移去回忆
            make_real_jpg(lib / "回忆" / "2026" / "2026-11-25_银杏" / "DSC_0002.JPG", dt_text="2026:11:25 09:05:00")
            # 0001 相机 JPG 硬链接在回忆里，同时成片里有 DSC_0001-1.jpg
            workspace._link_or_copy(
                orig_dir / "DSC_0001.JPG",
                lib / "回忆" / "2026" / "2026-11-25_银杏" / "DSC_0001.JPG",
            )
            make_real_jpg(lib / "成片" / "2026-11-25_银杏" / "DSC_0001-1.jpg", dt_text="2026:11:25 09:00:00")

            exp = memories.list_exports(lib)
            self.assertEqual(exp["total"], 1)
            self.assertTrue(exp["items"][0]["orig_path"].endswith("DSC_0001.JPG"))

            st = stats.compute_stats(lib, year="2026")
            # 0001 (在原片，与回忆硬链接不重复算) + 0002 (已移去回忆) = 2 次快门
            self.assertEqual(st["total_shots"], 2)
            self.assertEqual(st["jpg_only_shots"], 1)

    def test_v22_http_api_end_to_end(self):
        with tmpdir() as td:
            lib = Path(td) / "lib"
            bdir = lib / "原片" / "2026" / "2026-11-26_西湖"
            make_real_jpg(bdir / "DSC_0201.JPG", dt_text="2026:11:26 10:00:00")
            make_nef_with_preview(bdir / "DSC_0201.NEF", dt_text="2026:11:26 10:00:00")
            make_real_jpg(bdir / "DSC_0202.JPG", dt_text="2026:11:26 10:05:00")
            make_real_jpg(lib / "精选" / "2026-11-26_西湖" / "DSC_0201.JPG", dt_text="2026:11:26 10:00:00")
            exp_img = make_real_jpg(lib / "成片" / "2026-11-26_西湖" / "DSC_0201-1.jpg", dt_text="2026:11:26 10:00:00")
            extra_img = make_real_jpg(Path(td) / "outside_edit.jpg", dt_text="2026:11:26 10:15:00")

            with mock.patch.object(memories, "recycle_paths", side_effect=fake_recycle):
                server, state, port = webapp.start_server(port=0, auto_exit=False)
                with state.lock:
                    state.cfg["library_root"] = str(lib)
                    state.cfg["last_lib"] = str(lib)
                state.register_extra_root(extra_img.parent)
                t = threading.Thread(target=server.serve_forever, daemon=True)
                t.start()
                try:
                    base = f"http://127.0.0.1:{port}"
                    hdrs = {"X-PB-Token": state.token}

                    def call(path, method="GET", body=None):
                        data = json.dumps(body).encode("utf-8") if body is not None else None
                        req = urllib.request.Request(
                            f"{base}{path}",
                            data=data,
                            headers={**hdrs, **({"Content-Type": "application/json"} if data else {})},
                            method=method,
                        )
                        with urllib.request.urlopen(req, timeout=5) as resp:
                            return json.loads(resp.read().decode("utf-8"))

                    def run_job(path, body):
                        job_id = call(path, "POST", body)["job_id"]
                        for _ in range(80):
                            j = call(f"/api/job/{job_id}")
                            if j["status"] == "done":
                                return j["result"]
                            if j["status"] == "error":
                                self.fail(f"job error: {j['error']}")
                            time.sleep(0.05)
                        self.fail("job timeout")

                    exps = call("/api/exports")
                    self.assertEqual(exps["total"], 1)
                    self.assertTrue(exps["items"][0]["orig_path"].endswith("DSC_0201.JPG"))

                    mems0 = call("/api/memories")
                    self.assertEqual(len(mems0["unbackfilled"]), 1)
                    bid = mems0["unbackfilled"][0]["id"]

                    bf = run_job("/api/memory/backfill", {"batch_ids": [bid], "sync_exports": True})
                    self.assertEqual(bf["moved_jpg"], 1)
                    self.assertEqual(bf["synced_exports"], 1)
                    mem_id = bf["items"][0]["memory_id"]

                    add_res = call(f"/api/memory/{mem_id}/add-files", "POST", {"paths": [str(extra_img)]})
                    self.assertEqual(add_res["added"], 1)

                    photos = call(f"/api/memory/{mem_id}/photos")
                    self.assertEqual(len(photos["photos"]), 3)

                    pack_res = run_job(f"/api/memory/{mem_id}/pack", {
                        "mode": "original",
                        "overwrite": True,
                        "recycle_after_pack": False,
                    })
                    self.assertTrue(pack_res["verified"])
                    self.assertEqual(pack_res["count"], 3)
                    self.assertTrue(Path(pack_res["zip_path"]).is_file())
                    self.assertTrue(exp_img.is_file())
                finally:
                    server.shutdown()
                    server.server_close()


class TestV22OpenSourceAndEnhancements(unittest.TestCase):
    @staticmethod
    def _make_shot_jpg(
        path: Path,
        dt_text: str,
        ev_rational: tuple[int, int] = (0, 1),
        exp_rational: tuple[int, int] = (1, 125),
        fnum_rational: tuple[int, int] = (28, 10),
        focal_rational: tuple[int, int] = (50, 1),
        iso: int = 200,
    ) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        im = Image.new("RGB", (240, 160), (70, 95, 130))
        exif = im.getexif()
        exif[0x010F] = "NIKON CORPORATION"
        exif[0x0110] = "NIKON Z6"
        exif[0x0132] = dt_text
        ex_ifd = exif.get_ifd(0x8769)
        ex_ifd[0x9003] = dt_text
        ex_ifd[0x9204] = IFDRational(*ev_rational)
        ex_ifd[0x829A] = IFDRational(*exp_rational)
        ex_ifd[0x829D] = IFDRational(*fnum_rational)
        ex_ifd[0x920A] = IFDRational(*focal_rational)
        ex_ifd[0x8827] = iso
        im.save(path, format="JPEG", quality=90, exif=exif.tobytes())
        return path

    def test_needs_setup_onboarding_and_custom_dirs_http(self):
        with tmpdir() as td:
            lib = Path(td) / "MyPhotoLib"
            cfg_file = Path(td) / "AppData" / "PhotoButler" / "config.json"
            with mock.patch.object(config, "config_path", return_value=cfg_file):
                server, state, port = webapp.start_server(port=0, auto_exit=False)
                with state.lock:
                    state.cfg["library_root"] = ""
                    state.cfg["last_lib"] = ""
                t = threading.Thread(target=server.serve_forever, daemon=True)
                t.start()
                try:
                    base = f"http://127.0.0.1:{port}"
                    hdrs = {"X-PB-Token": state.token}

                    def call(path, method="GET", body=None):
                        data = json.dumps(body).encode("utf-8") if body is not None else None
                        req = urllib.request.Request(
                            f"{base}{path}",
                            data=data,
                            headers={**hdrs, **({"Content-Type": "application/json"} if data else {})},
                            method=method,
                        )
                        with urllib.request.urlopen(req, timeout=5) as resp:
                            return resp.status, json.loads(resp.read().decode("utf-8"))

                    st, ov = call("/api/overview")
                    self.assertEqual(st, 200)
                    self.assertTrue(ov["needs_setup"])
                    self.assertEqual(ov["dirs"], {})

                    with self.assertRaises(urllib.error.HTTPError) as ctx:
                        call("/api/exports")
                    self.assertEqual(ctx.exception.code, 400)
                    ctx.exception.close()

                    st2, saved = call("/api/settings", "POST", {
                        "library_root": str(lib),
                        "init_dirs": True,
                        "dir_originals": "RAW",
                        "dir_picked": "Selects",
                        "dir_exports": "Exports",
                        "dir_memories": "Memories",
                    })
                    self.assertEqual(st2, 200)
                    self.assertFalse(saved["needs_setup"])
                    for sub in ("RAW", "Selects", "Exports", "Memories", ".photo-butler"):
                        self.assertTrue((lib / sub).is_dir(), sub)

                    st3, ov2 = call("/api/overview")
                    self.assertEqual(st3, 200)
                    self.assertFalse(ov2["needs_setup"])
                    self.assertEqual(Path(ov2["dirs"]["originals"]), lib / "RAW")
                    self.assertEqual(Path(ov2["dirs"]["picked"]), lib / "Selects")
                    self.assertEqual(Path(ov2["dirs"]["exports"]), lib / "Exports")
                    self.assertEqual(Path(ov2["dirs"]["memories"]), lib / "Memories")
                finally:
                    server.shutdown()
                    server.server_close()

    def test_custom_dirs_full_pipeline_and_stats(self):
        with tmpdir() as td:
            lib = Path(td) / "lib_custom"
            lib.mkdir()
            config.save_library_dir_names(lib, {
                "dir_originals": "RAW",
                "dir_picked": "Selects",
                "dir_exports": "Exports",
                "dir_memories": "Memories",
            })
            bdir = lib / "RAW" / "2026" / "2026-06-01_Coast"
            self._make_shot_jpg(bdir / "IMG_001.JPG", "2026:06:01 09:00:00")
            make_nef_with_preview(bdir / "IMG_001.NEF", dt_text="2026:06:01 09:00:00")
            self._make_shot_jpg(bdir / "IMG_002.JPG", "2026:06:01 09:01:00")
            make_nef_with_preview(bdir / "IMG_002.NEF", dt_text="2026:06:01 09:01:00")
            self._make_shot_jpg(lib / "Exports" / "2026-06-01_Coast" / "IMG_001-1.jpg", "2026:06:01 09:00:00")

            batches = workspace.list_batches(lib)
            self.assertEqual(len(batches), 1)
            bid = batches[0]["id"]

            workspace.save_marks(lib, bid, {
                "img_001": "pick",
                "img_002": "jpg",
            })
            with mock.patch.object(workspace, "recycle_paths", side_effect=fake_recycle):
                settle_res = workspace.settle_batch(
                    lib, bid, write_xmp=True, auto_pick_unmarked=False, only_viewed=False, archive_to_memories=True
                )
            self.assertEqual(settle_res["picked"], 1)
            self.assertEqual(settle_res["stripped_raw"], 1)
            self.assertTrue((lib / "Selects" / "2026-06-01_Coast" / "IMG_001.NEF").is_file())
            self.assertTrue((lib / "Selects" / "2026-06-01_Coast" / "IMG_001.xmp").is_file())
            self.assertTrue((lib / "Memories" / "2026" / "2026-06-01_Coast" / "IMG_002.JPG").is_file())

            sync_res = memories.sync_exports_to_memory(lib, settle_res["memory_id"])
            self.assertEqual(sync_res["matched"], 1)
            pack_res = memories.pack_memory(lib, settle_res["memory_id"], mode="original", overwrite=True)
            self.assertTrue(pack_res["verified"])
            self.assertEqual(pack_res["count"], 2)

            st = stats.compute_stats(lib, year="2026", force_refresh=True)
            self.assertEqual(st["total_shots"], 2)
            self.assertEqual(st["picked_shots"], 1)
            self.assertEqual(st["exported_shots"], 1)

    def test_hdr_bracket_detection_and_scene_segmentation(self):
        with tmpdir() as td:
            lib = Path(td) / "lib_hdr"
            bdir = lib / "原片" / "2026" / "2026-07-01_Scene"
            # 场景 1：3 张包围曝光（EV -2 / 0 / +2，1 秒间隔）
            self._make_shot_jpg(bdir / "DSC_0001.JPG", "2026:07:01 08:00:00", ev_rational=(-2, 1), exp_rational=(1, 500))
            self._make_shot_jpg(bdir / "DSC_0002.JPG", "2026:07:01 08:00:01", ev_rational=(0, 1), exp_rational=(1, 125))
            self._make_shot_jpg(bdir / "DSC_0003.JPG", "2026:07:01 08:00:02", ev_rational=(2, 1), exp_rational=(1, 30))
            # 场景 2（间隔 45 分钟）：2 张普通连拍（同 EV 同快门）
            self._make_shot_jpg(bdir / "DSC_0004.JPG", "2026:07:01 08:45:00", ev_rational=(0, 1), exp_rational=(1, 250))
            self._make_shot_jpg(bdir / "DSC_0005.JPG", "2026:07:01 08:45:01", ev_rational=(0, 1), exp_rational=(1, 250))

            bid = workspace.encode_batch_id("2026/2026-07-01_Scene")
            data = workspace.get_batch_photos(lib, bid, burst_gap_sec=2.5, scene_gap_min=30.0)
            shots = {s["stem"]: s for s in data["shots"]}
            self.assertTrue(shots["DSC_0001"]["is_bracket"])
            self.assertTrue(shots["DSC_0002"]["is_bracket"])
            self.assertTrue(shots["DSC_0003"]["is_bracket"])
            self.assertFalse(shots["DSC_0004"]["is_bracket"])
            self.assertFalse(shots["DSC_0005"]["is_bracket"])

            self.assertEqual(len(data["scenes"]), 2)
            self.assertEqual(data["scenes"][0]["count"], 3)
            self.assertEqual(data["scenes"][1]["count"], 2)
            self.assertEqual(shots["DSC_0001"]["scene_id"], 1)
            self.assertEqual(shots["DSC_0004"]["scene_id"], 2)

    def test_bidirectional_xmp_import_and_non_destructive_update(self):
        with tmpdir() as td:
            lib = Path(td) / "lib_xmp"
            bdir = lib / "原片" / "2026" / "2026-07-02_XMP"
            p1 = self._make_shot_jpg(bdir / "IMG_001.JPG", "2026:07:02 10:00:00")
            p2 = self._make_shot_jpg(bdir / "IMG_002.JPG", "2026:07:02 10:00:10")
            p3 = self._make_shot_jpg(bdir / "IMG_003.JPG", "2026:07:02 10:00:20")
            # 造 3 份不同 XMP（含 Lightroom crs: 字段以验证无损保留）
            p1.with_suffix(".xmp").write_text(
                '<x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">'
                '<rdf:Description xmlns:xmp="http://ns.adobe.com/xap/1.0/" xmlns:crs="http://ns.adobe.com/camera-raw-settings/1.0/" '
                'xmp:Rating="4" crs:Exposure2012="+0.50"/></rdf:RDF></x:xmpmeta>',
                encoding="utf-8",
            )
            p2.with_suffix(".xmp").write_text(
                '<x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">'
                '<rdf:Description xmlns:xmp="http://ns.adobe.com/xap/1.0/" xmp:Rating="2"/></rdf:RDF></x:xmpmeta>',
                encoding="utf-8",
            )
            p3.with_suffix(".xmp").write_text(
                '<x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">'
                '<rdf:Description xmlns:xmp="http://ns.adobe.com/xap/1.0/" xmp:Rating="-1"/></rdf:RDF></x:xmpmeta>',
                encoding="utf-8",
            )

            bid = workspace.encode_batch_id("2026/2026-07-02_XMP")
            # 手动把 img_002 设为 pick，验证 import_xmp_marks 默认不覆盖已有手动标记
            workspace.save_marks(lib, bid, {"img_002": "pick"})
            data = workspace.get_batch_photos(lib, bid)
            self.assertEqual(data["xmp_available_count"], 3)

            imp = workspace.import_xmp_marks(lib, bid, overwrite_existing=False)
            self.assertEqual(imp["imported"], 2)
            self.assertEqual(imp["skipped"], 1)
            self.assertEqual(imp["marks"]["img_001"], "pick")
            self.assertEqual(imp["marks"]["img_002"], "pick")
            self.assertEqual(imp["marks"]["img_003"], "trash")

            # 无损更新 XMP Rating：保留 crs:Exposure2012="+0.50"
            self.assertFalse(xmp.write_xmp_rating(p1, 5, overwrite_rating=False))
            self.assertTrue(xmp.write_xmp_rating(p1, 5, overwrite_rating=True))
            updated_text = p1.with_suffix(".xmp").read_text(encoding="utf-8")
            self.assertIn('crs:Exposure2012="+0.50"', updated_text)
            self.assertIn('xmp:Rating="5"', updated_text)

    def test_concurrent_atomic_write_bytes(self):
        with tmpdir() as td:
            target = Path(td) / "concurrent.bin"
            errors: list[Exception] = []

            def worker(tid: int) -> None:
                try:
                    for i in range(20):
                        payload = f"worker-{tid}-iter-{i}-".encode("utf-8") * 32
                        fsutils.atomic_write_bytes(target, payload)
                except Exception as exc:  # noqa: BLE001
                    errors.append(exc)

            threads = [threading.Thread(target=worker, args=(idx,)) for idx in range(12)]
            for th in threads:
                th.start()
            for th in threads:
                th.join()

            self.assertEqual(errors, [])
            self.assertTrue(target.is_file())
            self.assertTrue(target.read_bytes().startswith(b"worker-"))

    def test_static_js_routes_and_path_traversal_blocked(self):
        server, state, port = webapp.start_server(port=0, auto_exit=False)
        t = threading.Thread(target=server.serve_forever, daemon=True)
        t.start()
        try:
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            conn.request("GET", "/js/main.js")
            r1 = conn.getresponse()
            body1 = r1.read()
            self.assertEqual(r1.status, 200)
            self.assertIn("javascript", r1.getheader("Content-Type", "").lower())
            self.assertIn(b"DOMContentLoaded", body1)

            for bad_path in ("/js/../webapp.py", "/js/..%2Fwebapp.py", "/js/nonexistent.js", "/js/main.txt"):
                conn.request("GET", bad_path)
                r_bad = conn.getresponse()
                r_bad.read()
                self.assertEqual(r_bad.status, 404, bad_path)
            conn.close()
        finally:
            server.shutdown()
            server.server_close()

    def test_frozen_paths_detection(self):
        with tmpdir() as td:
            with mock.patch.object(sys, "frozen", True, create=True), \
                 mock.patch.object(sys, "_MEIPASS", str(td), create=True):
                self.assertTrue(paths.is_frozen())
                self.assertEqual(paths.resource_dir(), Path(td))


class TestV22PlusEnhancements(unittest.TestCase):
    @staticmethod
    def _http_call(port: int, token: str, path: str, method: str = "GET", body: dict | None = None) -> tuple[int, dict]:
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        hdrs = {"X-PB-Token": token}
        raw_body = None
        if body is not None:
            raw_body = json.dumps(body).encode("utf-8")
            hdrs["Content-Type"] = "application/json"
        conn.request(method, path, body=raw_body, headers=hdrs)
        resp = conn.getresponse()
        raw = resp.read()
        status = resp.status
        conn.close()
        return status, (json.loads(raw.decode("utf-8")) if raw else {})

    @classmethod
    def _run_job(cls, port: int, token: str, path: str, body: dict) -> dict:
        st, res = cls._http_call(port, token, path, "POST", body)
        if st != 200:
            raise AssertionError(f"HTTP {st}: {res}")
        job_id = res["job_id"]
        for _ in range(100):
            jst, j = cls._http_call(port, token, f"/api/job/{job_id}")
            if jst != 200:
                raise AssertionError(f"job HTTP {jst}: {j}")
            if j["status"] == "done":
                return j["result"]
            if j["status"] == "error":
                raise AssertionError(f"job error: {j['error']}")
            time.sleep(0.05)
        raise AssertionError("job timeout")

    def test_import_verify_and_safe_delete_sources(self):
        with tmpdir() as td:
            lib = Path(td) / "lib"
            card = Path(td) / "card"
            (lib / "原片").mkdir(parents=True)
            dcim = card / "DCIM" / "100NIKON"
            p1 = make_real_jpg(dcim / "DSC_0001.JPG", color=(20, 30, 40), dt_text="2026:10:10 09:00:00")
            p2 = make_real_jpg(dcim / "DSC_0002.JPG", color=(80, 90, 100), dt_text="2026:10:11 09:00:00")
            p3 = make_real_jpg(dcim / "DSC_0003.JPG", color=(140, 150, 160), dt_text="2026:10:12 09:00:00")
            cfg_file = dcim / "CAMERA.CFG"
            cfg_file.write_text("KEEP_ME=1", encoding="utf-8")

            # 先将 p1、p2 导入电脑；然后模拟 p2 在电脑端被删（仅留台账历史）
            lg = ledger.ledger_for(lib)
            try:
                opts = importer.ImportOptions(copy_only=True, verify=True)
                init_items = [it for it in (media.make_item(p1), media.make_item(p2)) if it]
                init_groups = importer.build_groups(init_items, opts)
                importer.execute(init_groups, lib / "原片", opts, lg, all_items=init_items)
                dst_p1 = lib / "原片" / "2026" / "2026-10-10" / "DSC_0001.JPG"
                dst_p2 = lib / "原片" / "2026" / "2026-10-11" / "DSC_0002.JPG"
                self.assertTrue(dst_p1.is_file())
                self.assertTrue(dst_p2.is_file())
                dst_p2.unlink()
                lg.mark_deleted(dst_p2)
            finally:
                lg.close()

            server, state, port = webapp.start_server(port=0, auto_exit=False)
            with state.lock:
                state.cfg["library_root"] = str(lib)
                state.cfg["last_lib"] = str(lib)
            t = threading.Thread(target=server.serve_forever, daemon=True)
            t.start()
            try:
                scan = self._run_job(port, state.token, "/api/import/scan", {"sources": [str(card)]})
                ver = self._run_job(port, state.token, "/api/import/verify-existing", {"scan_id": scan["scan_id"]})
                self.assertEqual(ver["verified_count"], 1)
                self.assertEqual(ver["ledger_only_count"], 1)
                self.assertEqual(ver["new_count"], 1)
                self.assertEqual(Path(ver["verified_files"][0]["src"]).name, "DSC_0001.JPG")
                self.assertEqual(Path(ver["ledger_only_files"][0]["src"]).name, "DSC_0002.JPG")

                # 非白名单文件 / 未开启 include_ledger_only 时应拦截返回 400
                st_bad, _ = self._http_call(port, state.token, "/api/import/delete-sources", "POST", {
                    "cleanup_id": ver["cleanup_id"],
                    "paths": [str(cfg_file), str(p2), str(p3)],
                    "include_ledger_only": False,
                })
                self.assertEqual(st_bad, 400)

                # 删除前二次复核护栏：电脑端 p1 临时不见时，绝不删卡上 p1
                dst_p1_bak = dst_p1.with_suffix(".JPG.bak")
                dst_p1.rename(dst_p1_bak)
                del_guard = self._run_job(port, state.token, "/api/import/delete-sources", {
                    "cleanup_id": ver["cleanup_id"],
                    "paths": [str(p1)],
                })
                self.assertEqual(del_guard["deleted"], 0)
                self.assertEqual(del_guard["skipped_unsafe"], 1)
                self.assertTrue(p1.is_file())

                # 恢复电脑端 p1，模拟存储卡直删，确认只删 p1 且保留其余文件与目录
                dst_p1_bak.rename(dst_p1)
                with mock.patch.object(media, "is_removable_path", return_value=True):
                    del_ok = self._run_job(port, state.token, "/api/import/delete-sources", {
                        "cleanup_id": ver["cleanup_id"],
                        "paths": [str(p1)],
                    })
                self.assertEqual(del_ok["deleted"], 1)
                self.assertEqual(del_ok["unlinked"], 1)
                self.assertFalse(p1.exists())
                self.assertTrue(p2.is_file())
                self.assertTrue(p3.is_file())
                self.assertTrue(cfg_file.is_file())
                self.assertTrue(dcim.is_dir())

                # 仅导入 p3，验证导入完成返回的 cleanup_id 可安全清理本次刚导入的源片
                g3 = next(g for g in scan["groups"] if g["date"] == "2026-10-12")
                imp = self._run_job(port, state.token, "/api/import/execute", {
                    "scan_id": scan["scan_id"],
                    "selected_keys": [g3["key"]],
                    "copy_only": True,
                    "verify": True,
                })
                self.assertEqual(imp["copied"], 1)
                self.assertTrue(bool(imp["cleanup_id"]))
                self.assertEqual(imp["cleanup_count"], 1)

                with mock.patch.object(media, "is_removable_path", return_value=True):
                    del_p3 = self._run_job(port, state.token, "/api/import/delete-sources", {
                        "cleanup_id": imp["cleanup_id"],
                        "paths": [str(p3)],
                    })
                self.assertEqual(del_p3["deleted"], 1)
                self.assertFalse(p3.exists())
                self.assertTrue(cfg_file.is_file())
                self.assertTrue(p2.is_file())
            finally:
                server.shutdown()
                server.server_close()

            # 直接验证本地磁盘分支走 recycle_paths（deleter）
            recycled_calls: list[Path] = []

            def rec_fn(paths_arg):
                for x in paths_arg:
                    Path(x).unlink()
                    recycled_calls.append(Path(x))
                return len(paths_arg), []

            local_f = dcim / "LOCAL_TEST.JPG"
            lib_match = lib / "原片" / "2026" / "2026-10-10" / "DSC_0001.JPG"
            local_f.write_bytes(lib_match.read_bytes())
            res_local = importer.delete_verified_sources(
                [{"src": str(local_f), "matched_dst": str(lib_match), "size": local_f.stat().st_size, "kind_status": "verified_on_disk"}],
                [card],
                lib,
                deleter=rec_fn,
                removable_checker=lambda _: False,
            )
            self.assertEqual(res_local["recycled"], 1)
            self.assertEqual(res_local["unlinked"], 0)
            self.assertEqual(len(recycled_calls), 1)
            self.assertFalse(local_f.exists())

    def test_verify_and_delete_blocks_samefile_and_library_paths(self):
        with tmpdir() as td:
            lib = Path(td) / "lib"
            bdir = lib / "原片" / "2026" / "2026-10-15_测试"
            p1 = make_real_jpg(bdir / "DSC_0001.JPG", dt_text="2026:10:15 10:00:00", color=(60, 120, 180))

            items = media.scan_items([bdir], recursive=True)
            groups = importer.build_groups(items, importer.ImportOptions())
            lg = ledger.ledger_for(lib)
            try:
                ver = importer.verify_sources_against_library(groups, lib, lg)
                self.assertEqual(ver["verified_count"], 0)

                res_lib = importer.delete_verified_sources(
                    [{"src": str(p1), "matched_dst": str(p1), "size": p1.stat().st_size, "kind_status": "verified_on_disk"}],
                    [lib],
                    lib,
                    ledger=lg,
                    removable_checker=lambda _: True,
                )
                self.assertEqual(res_lib["deleted"], 0)
                self.assertGreaterEqual(res_lib["skipped_unsafe"], 1)
                self.assertTrue(p1.is_file())

                ext = Path(td) / "ext" / "DSC_0001.JPG"
                ext.parent.mkdir(parents=True, exist_ok=True)
                ext.write_bytes(p1.read_bytes())
                res_same = importer.delete_verified_sources(
                    [{"src": str(ext), "matched_dst": str(ext), "size": ext.stat().st_size, "kind_status": "verified_on_disk"}],
                    [ext.parent],
                    lib,
                    ledger=lg,
                    removable_checker=lambda _: True,
                )
                self.assertEqual(res_same["deleted"], 0)
                self.assertGreaterEqual(res_same["skipped_unsafe"], 1)
                self.assertTrue(ext.is_file())
            finally:
                lg.close()

    def test_settle_preview_default_auto_pick_is_false(self):
        with tmpdir() as td:
            lib = Path(td) / "lib"
            bdir = lib / "原片" / "2026" / "2026-11-28_默认"
            make_real_jpg(bdir / "DSC_0001.JPG", dt_text="2026:11:28 11:00:00")
            make_nef_with_preview(bdir / "DSC_0001.NEF", dt_text="2026:11:28 11:00:00")
            bid = workspace.list_batches(lib)[0]["id"]

            server, state, port = webapp.start_server(port=0, auto_exit=False)
            with state.lock:
                state.cfg["library_root"] = str(lib)
                state.cfg["last_lib"] = str(lib)
            t = threading.Thread(target=server.serve_forever, daemon=True)
            t.start()
            try:
                st, preview = self._http_call(port, state.token, f"/api/batch/{bid}/settle-preview")
                self.assertEqual(st, 200)
                self.assertFalse(preview["auto_pick_unmarked"])
                self.assertEqual(preview["counts"]["pick"], 0)
                self.assertEqual(preview["counts"]["unmarked"], 1)
            finally:
                server.shutdown()
                server.server_close()

    def test_settle_unmarked_three_modes(self):
        with tmpdir() as td:
            lib = Path(td) / "lib"
            bdir = lib / "原片" / "2026" / "2026-11-28_扫街"
            for stem, dt in [("DSC_0101", "2026:11:28 10:00:00"), ("DSC_0102", "2026:11:28 10:05:00"), ("DSC_0103", "2026:11:28 10:10:00")]:
                make_real_jpg(bdir / f"{stem}.JPG", dt_text=dt)
                make_nef_with_preview(bdir / f"{stem}.NEF", dt_text=dt)

            bid = workspace.list_batches(lib)[0]["id"]
            shots = workspace.get_batch_photos(lib, bid)["shots"]
            s1, s2, _s3 = shots
            workspace.save_marks(lib, bid, {s1["key"]: "jpg"}, viewed_keys=[s1["key"], s2["key"]])

            p_keep = workspace.preview_settle(lib, bid, auto_pick_unmarked=False, only_viewed=False)
            self.assertEqual(p_keep["total_unmarked_count"], 2)
            self.assertEqual(p_keep["viewed_unmarked_count"], 1)
            self.assertEqual(p_keep["counts"], {"pick": 0, "jpg": 1, "trash": 0, "unmarked": 2})

            p_viewed = workspace.preview_settle(lib, bid, auto_pick_unmarked=True, only_viewed=True)
            self.assertEqual(p_viewed["counts"], {"pick": 1, "jpg": 1, "trash": 0, "unmarked": 1})

            p_all = workspace.preview_settle(lib, bid, auto_pick_unmarked=True, only_viewed=False)
            self.assertEqual(p_all["counts"], {"pick": 2, "jpg": 1, "trash": 0, "unmarked": 0})

            res = workspace.settle_batch(
                lib, bid, auto_pick_unmarked=False, only_viewed=False, deleter=fake_recycle
            )
            self.assertEqual(res["picked"], 0)
            self.assertEqual(res["stripped_raw"], 1)
            self.assertFalse((lib / "精选" / "2026-11-28_扫街").exists())
            self.assertTrue((bdir / "DSC_0102.NEF").is_file())
            self.assertTrue((bdir / "DSC_0103.NEF").is_file())

    def test_xmp_realtime_rating_and_batch_export(self):
        with tmpdir() as td:
            lib = Path(td) / "lib"
            bdir = lib / "原片" / "2026" / "2026-11-29_夜景"
            for stem, dt in [("DSC_0201", "2026:11:29 19:00:00"), ("DSC_0202", "2026:11:29 19:05:00"), ("DSC_0203", "2026:11:29 19:10:00")]:
                make_real_jpg(bdir / f"{stem}.JPG", dt_text=dt)
                make_nef_with_preview(bdir / f"{stem}.NEF", dt_text=dt)

            # 预埋带 LR 调色参数的 .xmp 及精选副本
            xmp_orig = bdir / "DSC_0201.xmp"
            xmp_orig.write_text(
                '<x:xmpmeta xmlns:x="adobe:ns:meta/">\n'
                ' <rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">\n'
                '  <rdf:Description rdf:about="" xmlns:xmp="http://ns.adobe.com/xap/1.0/" '
                'xmlns:crs="http://ns.adobe.com/camera-raw-settings/1.0/" crs:Exposure2012="+0.50"/>\n'
                ' </rdf:RDF>\n'
                '</x:xmpmeta>\n',
                encoding="utf-8",
            )
            picked_dir = lib / "精选" / "2026-11-29_夜景"
            picked_dir.mkdir(parents=True)
            shutil.copy2(bdir / "DSC_0201.NEF", picked_dir / "DSC_0201.NEF")

            bid = workspace.list_batches(lib)[0]["id"]
            server, state, port = webapp.start_server(port=0, auto_exit=False)
            with state.lock:
                state.cfg["library_root"] = str(lib)
                state.cfg["last_lib"] = str(lib)
            t = threading.Thread(target=server.serve_forever, daemon=True)
            t.start()
            try:
                st_p, photos = self._http_call(port, state.token, f"/api/batch/{bid}/photos")
                self.assertEqual(st_p, 200)
                s1, s2, s3 = photos["shots"]

                # 实时打 4 星，保留 LR 调色参数并同步精选目录
                st_r4, r4 = self._http_call(port, state.token, f"/api/batch/{bid}/xmp-rating", "POST", {
                    "key": s1["key"],
                    "rating": 4,
                })
                self.assertEqual(st_r4, 200)
                self.assertEqual(r4["xmp_rating"], 4)
                txt1 = xmp_orig.read_text(encoding="utf-8")
                self.assertIn('crs:Exposure2012="+0.50"', txt1)
                self.assertIn('xmp:Rating="4"', txt1)
                self.assertTrue((picked_dir / "DSC_0201.xmp").is_file())
                self.assertIn('xmp:Rating="4"', (picked_dir / "DSC_0201.xmp").read_text(encoding="utf-8"))

                # 清星 (0 星) 与非法值 6
                st_r0, r0 = self._http_call(port, state.token, f"/api/batch/{bid}/xmp-rating", "POST", {
                    "key": s1["key"],
                    "rating": 0,
                })
                self.assertEqual(st_r0, 200)
                self.assertEqual(r0["xmp_rating"], 0)
                self.assertIn('crs:Exposure2012="+0.50"', xmp_orig.read_text(encoding="utf-8"))
                self.assertIn('xmp:Rating="0"', xmp_orig.read_text(encoding="utf-8"))

                st_bad, _ = self._http_call(port, state.token, f"/api/batch/{bid}/xmp-rating", "POST", {
                    "key": s1["key"],
                    "rating": 6,
                })
                self.assertEqual(st_bad, 400)

                # 三分类批量导出 .xmp 并清空标记后回读验证
                self._http_call(port, state.token, f"/api/batch/{bid}/marks", "POST", {
                    "updates": {s1["key"]: "pick", s2["key"]: "jpg", s3["key"]: "trash"},
                })
                st_exp, exp = self._http_call(port, state.token, f"/api/batch/{bid}/export-xmp", "POST", {})
                self.assertEqual(st_exp, 200)
                self.assertEqual(exp["written"], 3)
                self.assertEqual(xmp.read_xmp_meta(bdir / "DSC_0201.NEF")["rating"], 5)
                self.assertEqual(xmp.read_xmp_meta(bdir / "DSC_0202.NEF")["rating"], 3)
                self.assertEqual(xmp.read_xmp_meta(bdir / "DSC_0203.NEF")["rating"], -1)

                self._http_call(port, state.token, f"/api/batch/{bid}/marks", "POST", {
                    "updates": {s1["key"]: "", s2["key"]: "", s3["key"]: ""},
                })
                st_imp, imp = self._http_call(port, state.token, f"/api/batch/{bid}/import-xmp", "POST", {})
                self.assertEqual(st_imp, 200)
                self.assertEqual(imp["imported"], 3)
                self.assertEqual(imp["marks"][s1["key"]], "pick")
                self.assertEqual(imp["marks"][s2["key"]], "jpg")
                self.assertEqual(imp["marks"][s3["key"]], "trash")
            finally:
                server.shutdown()
                server.server_close()


class TestKeepaliveAndAutoExit(unittest.TestCase):
    def test_sse_keepalive_prevents_idle_exit_and_tracks_disconnect(self) -> None:
        import http.client
        import time

        server, state, port = webapp.start_server(port=0, auto_exit=False)
        t = threading.Thread(target=server.serve_forever, daemon=True)
        t.start()
        c1 = None
        r1 = None
        c2 = None
        r2 = None
        try:
            c1 = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            c1.request("GET", f"/api/events?token={state.token}")
            r1 = c1.getresponse()
            self.assertEqual(r1.status, 200)
            self.assertIn("text/event-stream", r1.getheader("Content-Type", ""))
            first_line = r1.fp.readline()
            self.assertEqual(first_line, b": connected\n")

            deadline = time.time() + 2.0
            while state.active_streams < 1 and time.time() < deadline:
                time.sleep(0.05)
            self.assertEqual(state.active_streams, 1)

            # 模拟后台久置导致 heartbeat 超过 180 秒未到达：只要 SSE 仍在，绝不退出
            now = time.time()
            with state.lock:
                state.started_at = now - 300.0
                state.last_heartbeat = now - 300.0
            self.assertIsNone(webapp._should_auto_exit(state, now))

            # 打开第二个窗口连接，关闭第一个并模拟 /api/bye：第二个还在时也不退出
            c2 = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            c2.request("GET", f"/api/events?token={state.token}")
            r2 = c2.getresponse()
            self.assertEqual(r2.status, 200)
            self.assertEqual(r2.fp.readline(), b": connected\n")

            deadline = time.time() + 2.0
            while state.active_streams < 2 and time.time() < deadline:
                time.sleep(0.05)
            self.assertEqual(state.active_streams, 2)

            r1.close()
            r1 = None
            c1.close()
            c1 = None
            with state.lock:
                state.bye_at = now - 10.0
                state.last_heartbeat = now - 20.0
            deadline = time.time() + 2.0
            while state.active_streams > 1 and time.time() < deadline:
                time.sleep(0.05)
            self.assertEqual(state.active_streams, 1)
            self.assertIsNone(webapp._should_auto_exit(state, now))

            # 关闭最后一个连接后，active_streams 归零并按 bye / idle_timeout 正常判定
            r2.close()
            r2 = None
            c2.close()
            c2 = None
            deadline = time.time() + 2.0
            while state.active_streams > 0 and time.time() < deadline:
                time.sleep(0.05)
            self.assertEqual(state.active_streams, 0)
            self.assertEqual(webapp._should_auto_exit(state, now), "bye")

            # 无 bye 时：未满 180 秒不退出，超过 180 秒退出，有运行中 job 不退出
            with state.lock:
                state.bye_at = None
                state.started_at = now - 300.0
                state.last_heartbeat = now - 100.0
            self.assertIsNone(webapp._should_auto_exit(state, now))

            with state.lock:
                state.last_heartbeat = now - 200.0
            self.assertEqual(webapp._should_auto_exit(state, now), "idle_timeout")

            state.jobs.active_count = 1
            try:
                self.assertIsNone(webapp._should_auto_exit(state, now))
            finally:
                state.jobs.active_count = 0
        finally:
            if r1 is not None:
                r1.close()
            if c1 is not None:
                c1.close()
            if r2 is not None:
                r2.close()
            if c2 is not None:
                c2.close()
            state.shutdown_event.set()
            server.shutdown()
            server.server_close()


class TestCliEntrypoint(unittest.TestCase):
    def test_main_check_handles_cp1252_console(self):
        import subprocess

        env = os.environ.copy()
        env["PYTHONIOENCODING"] = "cp1252"
        env.pop("PYTHONUTF8", None)
        res = subprocess.run(
            [sys.executable, str(BASE / "main.py"), "--check"],
            cwd=str(BASE),
            env=env,
            capture_output=True,
            timeout=30,
        )
        self.assertEqual(res.returncode, 0, res.stderr.decode("utf-8", errors="replace"))
        out = res.stdout.decode("utf-8", errors="replace")
        self.assertIn("环境检查", out)
        self.assertIn("检查完成", out)


class TestCullPerformanceAndCache(unittest.TestCase):
    def test_large_batch_xmp_scan_and_disk_exif_cache(self):
        with tmpdir() as root:
            lib = root / "lib"
            batch_dir = lib / "原片" / "2026" / "2026-10-01_大批量测试"
            batch_dir.mkdir(parents=True)
            for i in range(200):
                stem = f"DSC_{1000 + i:04d}"
                jpg = batch_dir / f"{stem}.JPG"
                raw = batch_dir / f"{stem}.NEF"
                fixtures.make_jpg(jpg, dt_text=f"2026:10:01 10:{i // 60:02d}:{i % 60:02d}")
                raw.write_bytes(b"II*\x00\x08\x00\x00\x00\x00\x00")
            xmp.write_xmp_rating(batch_dir / "DSC_1005.NEF", rating=5)
            xmp.write_xmp_rating(batch_dir / "DSC_1012.JPG", rating=-1)

            media.clear_exif_cache()
            bid = workspace.encode_batch_id("2026/2026-10-01_大批量测试")
            t0 = time.perf_counter()
            res1 = workspace.get_batch_photos(lib, bid)
            elapsed = time.perf_counter() - t0
            self.assertEqual(len(res1["shots"]), 200)
            self.assertEqual(res1["xmp_available_count"], 2)
            self.assertLess(elapsed, 8.0)

            by_stem = {s["stem"]: s for s in res1["shots"]}
            self.assertEqual(by_stem["DSC_1005"]["xmp_rating"], 5)
            self.assertEqual(by_stem["DSC_1005"]["xmp_suggested_mark"], "pick")
            self.assertEqual(by_stem["DSC_1012"]["xmp_rating"], -1)
            self.assertEqual(by_stem["DSC_1012"]["xmp_suggested_mark"], "trash")

            cache_files = list((lib / ".photo-butler" / "cache" / "exif_batches").glob("*.json"))
            self.assertEqual(len(cache_files), 1)

            # 模拟重启：清空内存 EXIF 缓存，二次加载必须 100% 命中磁盘缓存
            media.clear_exif_cache()
            with mock.patch("photobutler.media.file_exif", side_effect=AssertionError("should hit disk exif cache")):
                res2 = workspace.get_batch_photos(lib, bid)
            self.assertEqual(len(res2["shots"]), 200)
            self.assertEqual(res2["shots"][0]["taken_iso"], res1["shots"][0]["taken_iso"])

            # 修改其中 1 张 JPG 字节后，仅该 1 张重新解析 EXIF，其余仍走缓存
            changed = batch_dir / "DSC_1000.JPG"
            im_c = Image.new("RGB", (320, 240), (10, 20, 30))
            ex_c = im_c.getexif()
            ex_c[0x0132] = "2026:10:02 09:30:00"
            im_c.save(changed, format="JPEG", exif=ex_c.tobytes())
            im_c.close()
            media.clear_exif_cache()
            seen_reparse: list[str] = []
            orig_file_exif = media.file_exif

            def tracked_file_exif(path, *args, **kwargs):
                seen_reparse.append(Path(path).name)
                return orig_file_exif(path, *args, **kwargs)

            with mock.patch("photobutler.media.file_exif", side_effect=tracked_file_exif):
                res3 = workspace.get_batch_photos(lib, bid)
            self.assertEqual(seen_reparse, ["DSC_1000.JPG"])
            by_stem3 = {s["stem"]: s for s in res3["shots"]}
            self.assertEqual(by_stem3["DSC_1000"]["exif"]["width"], 320)

    def test_progressive_jpeg_exif_with_large_leading_segment(self):
        with tmpdir() as root:
            base = root / "base.jpg"
            im = Image.new("RGB", (480, 320), (50, 80, 120))
            ex = im.getexif()
            ex[0x0132] = "2026:11:12 08:15:30"
            im.save(base, format="JPEG", exif=ex.tobytes())
            im.close()
            raw = base.read_bytes()
            # 在 SOI (FFD8) 之后插入 ~110 KB 的 APP2 填充段，迫使 EXIF 跨越首块 64 KB 窗口
            pad_payload = b"X" * 60000
            seg = b"\xff\xe2" + struct.pack(">H", len(pad_payload) + 2) + pad_payload
            large_jpg = root / "large_head.jpg"
            large_jpg.write_bytes(raw[:2] + seg + seg + raw[2:])

            info = exifread_lite.read_exif(large_jpg)
            self.assertIsNotNone(info)
            self.assertEqual(info.dt.strftime("%Y-%m-%d %H:%M:%S"), "2026-11-12 08:15:30")
            self.assertEqual((info.width, info.height), (480, 320))

    def test_draft_thumbnail_preserves_exif_orientation_and_singleflight(self):
        with tmpdir() as root:
            cdir = root / "cache"
            jpg = root / "rotated.jpg"
            im = Image.new("RGB", (1600, 900), (30, 120, 210))
            exif_obj = im.getexif()
            exif_obj[0x0112] = 6  # 顺时针旋转 90° -> 转正后应为竖图 (width < height)
            im.save(jpg, format="JPEG", quality=92, exif=exif_obj.tobytes())
            im.close()

            call_count = 0
            cnt_lock = threading.Lock()
            orig_open = imaging._open_image_for_dim

            def counted_open(path, max_dim=0):
                nonlocal call_count
                with cnt_lock:
                    call_count += 1
                time.sleep(0.05)
                return orig_open(path, max_dim=max_dim)

            results: list[bytes | None] = []
            with mock.patch("photobutler.imaging._open_image_for_dim", side_effect=counted_open):
                barrier = threading.Barrier(4)

                def worker():
                    barrier.wait()
                    results.append(imaging.get_cached_jpeg(jpg, cdir, max_dim=380, quality=80))

                threads = [threading.Thread(target=worker) for _ in range(4)]
                for th in threads:
                    th.start()
                for th in threads:
                    th.join()

            self.assertEqual(call_count, 1)
            self.assertEqual(len(results), 4)
            for data in results:
                self.assertIsNotNone(data)
                with Image.open(io.BytesIO(data)) as out_im:
                    w, h = out_im.size
                    self.assertLess(w, h)
                    self.assertLessEqual(max(w, h), 380)


if __name__ == "__main__":
    unittest.main(verbosity=2)
