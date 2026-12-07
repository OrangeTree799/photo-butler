"""测试用素材生成：手搓最小 TIFF / JPEG（含 EXIF），不依赖 Pillow。"""

from __future__ import annotations

import struct
from pathlib import Path

ASCII = 2
SHORT = 3
LONG = 4
RATIONAL = 5


def _padded(data: bytes) -> bytes:
    if len(data) % 2:
        data += b"\0"
    return data


def _ifd(entries, data_start: int):
    """entries: [(tag, type, count, payload)]，返回 (IFD 字节, 数据池)。"""
    out = struct.pack("<H", len(entries))
    pool = b""
    for tag, typ, count, payload in entries:
        if len(payload) <= 4:
            value = payload.ljust(4, b"\0")
        else:
            value = struct.pack("<I", data_start + len(pool))
            pool += _padded(payload)
        out += struct.pack("<HHI", tag, typ, count) + value
    out += struct.pack("<I", 0)
    return out, pool


def _pool_size(entries) -> int:
    return sum(len(_padded(p)) for _, _, _, p in entries if len(p) > 4)


def build_tiff(
    dt_text: str = "2026:10:28 14:20:12",
    make: str = "NIKON CORPORATION",
    model: str = "NIKON Z 6_2",
    gps: tuple[float, float] | None = None,
    offset: str = "+08:00",
) -> bytes:
    def text(value: str) -> bytes:
        return value.encode("utf-8") + b"\0"

    def rationals(values) -> bytes:
        out = b""
        for num, den in values:
            out += struct.pack("<II", num, den)
        return out

    ifd0 = [
        (0x010F, ASCII, len(text(make)), text(make)),
        (0x0110, ASCII, len(text(model)), text(model)),
        (0x0132, ASCII, len(text(dt_text)), text(dt_text)),
        (0x0112, SHORT, 1, struct.pack("<H", 1)),
    ]
    exif = [
        (0x9003, ASCII, len(text(dt_text)), text(dt_text)),
        (0x9004, ASCII, len(text(dt_text)), text(dt_text)),
        (0x9011, ASCII, len(text(offset)), text(offset)),
    ]
    gps_entries = []
    if gps is not None:
        lat, lon = gps
        lat_abs, lon_abs = abs(lat), abs(lon)

        def to_rational(deg: float):
            d = int(deg)
            m_float = (deg - d) * 60
            m = int(m_float)
            s = round((m_float - m) * 60 * 100)
            return [(d, 1), (m, 1), (s, 100)]

        gps_entries = [
            (1, ASCII, 2, b"N\0" if lat >= 0 else b"S\0"),
            (2, RATIONAL, 3, rationals(to_rational(lat_abs))),
            (3, ASCII, 2, b"E\0" if lon >= 0 else b"W\0"),
            (4, RATIONAL, 3, rationals(to_rational(lon_abs))),
        ]

    ifd0.append((0x8769, LONG, 1, struct.pack("<I", 0)))
    if gps_entries:
        ifd0.append((0x8825, LONG, 1, struct.pack("<I", 0)))

    ifd0_size = 2 + 12 * len(ifd0) + 4
    exif_size = 2 + 12 * len(exif) + 4
    gps_size = (2 + 12 * len(gps_entries) + 4) if gps_entries else 0

    ifd0_off = 8
    pool0 = ifd0_off + ifd0_size
    pool0_size = _pool_size(ifd0)
    exif_off = ifd0_off + ifd0_size + pool0_size
    pool1 = exif_off + exif_size
    gps_off = pool1 + _pool_size(exif)
    pool2 = gps_off + gps_size

    # 回填指针
    ifd0_final = []
    for tag, typ, count, payload in ifd0:
        if tag == 0x8769:
            payload = struct.pack("<I", exif_off)
        elif tag == 0x8825:
            payload = struct.pack("<I", gps_off)
        ifd0_final.append((tag, typ, count, payload))

    b0, p0 = _ifd(ifd0_final, pool0)
    b1, p1 = _ifd(exif, pool1)
    body = b0 + p0 + b1 + p1
    if gps_entries:
        b2, p2 = _ifd(gps_entries, pool2)
        body += b2 + p2
    header = b"II" + struct.pack("<H", 42) + struct.pack("<I", 8)
    return header + body


def build_jpeg(tiff: bytes) -> bytes:
    app1 = b"Exif\x00\x00" + tiff
    seg = b"\xff\xe1" + struct.pack(">H", len(app1) + 2) + app1
    return b"\xff\xd8" + seg + b"\xff\xdb" + struct.pack(">H", 4) + b"\x00\x00" + b"\xff\xd9"


def make_nef(path: Path, dt_text: str, model: str = "NIKON Z 6_2") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(build_tiff(dt_text=dt_text, model=model))
    return path


def make_jpg(path: Path, dt_text: str, model: str = "NIKON Z 6_2") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(build_jpeg(build_tiff(dt_text=dt_text, model=model)))
    return path


def make_pair(folder: Path, stem: str, dt_text: str, model: str = "NIKON Z 6_2") -> tuple[Path, Path]:
    nef = make_nef(folder / f"{stem}.NEF", dt_text, model)
    jpg = make_jpg(folder / f"{stem}.JPG", dt_text, model)
    return nef, jpg


def make_card(root: Path) -> dict:
    """造一张卡：两天三场，含 4 组 RAW+JPG 和一张纯 RAW。"""
    dcim = root / "DCIM" / "100NIKON"
    files = {}
    files["a"] = make_pair(dcim, "DSC_0001", "2026:10:28 09:12:03")
    files["b"] = make_pair(dcim, "DSC_0002", "2026:10:28 09:15:40")
    files["c"] = make_pair(dcim, "DSC_0003", "2026:10:28 18:40:11")
    files["d"] = make_pair(dcim, "DSC_0004", "2026:10:29 08:05:00")
    # 纯 RAW 拍摄（没有 JPG），用来验证“永不误删”
    files["raw_only"] = make_nef(dcim / "DSC_0100.NEF", "2026:10:30 12:00:00")
    return {"root": root, "dcim": dcim, "files": files}
