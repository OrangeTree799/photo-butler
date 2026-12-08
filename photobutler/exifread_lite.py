"""极简 EXIF 读取器（只用标准库）。

覆盖：
  * JPEG / HEIC 里内嵌的 EXIF（APP1）
  * TIFF 结构的 RAW：NEF / NRW / ARW / CR2 / DNG / ORF / RW2 / PEF / SRW ...
  * 其它容器（RAF / CR3 等）首部内嵌 Exif 块的兜底扫描

只取本工具需要的字段：拍摄时间、时区偏移、厂商 / 机型、GPS、方向。
读不到就返回 None，由上层用文件时间兜底，绝不抛异常打断批处理。
"""

from __future__ import annotations

import struct
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path


class ExifError(Exception):
    """EXIF 结构异常（内部使用）。"""


_TYPE_SIZE = {1: 1, 2: 1, 3: 2, 4: 4, 5: 8, 6: 1, 7: 1, 8: 2, 9: 4, 10: 8, 11: 4, 12: 8, 13: 4}


@dataclass
class ExifInfo:
    dt: datetime | None = None
    dt_text: str = ""
    offset: str = ""
    make: str = ""
    model: str = ""
    gps: tuple[float, float] | None = None
    orientation: int = 1
    source: str = "exif"
    exposure: str = ""
    fnumber: str = ""
    iso: int = 0
    focal: str = ""
    focal35: str = ""
    lens: str = ""
    exposure_program: str = ""
    metering_mode: str = ""
    exposure_bias: str = ""
    white_balance: str = ""
    flash: str = ""
    width: int = 0
    height: int = 0

    @property
    def camera(self) -> str:
        text = " ".join(x for x in (self.make, self.model) if x).strip()
        return text

    @property
    def focal_display(self) -> str:
        if not self.focal:
            return self.focal35 or ""
        if self.focal35 and self.focal35 != self.focal:
            return f"{self.focal} (等效 {self.focal35})"
        return self.focal

    def to_dict(self) -> dict:
        return {
            "dt": self.dt.isoformat() if self.dt else "",
            "dt_text": self.dt_text,
            "offset": self.offset,
            "make": self.make,
            "model": self.model,
            "gps": [self.gps[0], self.gps[1]] if self.gps else None,
            "orientation": self.orientation,
            "source": self.source,
            "exposure": self.exposure,
            "fnumber": self.fnumber,
            "iso": self.iso,
            "focal": self.focal,
            "focal35": self.focal35,
            "lens": self.lens,
            "exposure_program": self.exposure_program,
            "metering_mode": self.metering_mode,
            "exposure_bias": self.exposure_bias,
            "white_balance": self.white_balance,
            "flash": self.flash,
            "width": self.width,
            "height": self.height,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "ExifInfo":
        dt_val = None
        dt_raw = str(data.get("dt") or "")
        if dt_raw:
            try:
                dt_val = datetime.fromisoformat(dt_raw)
            except ValueError:
                dt_val = None
        gps_raw = data.get("gps")
        gps_val = (
            (float(gps_raw[0]), float(gps_raw[1]))
            if isinstance(gps_raw, (list, tuple)) and len(gps_raw) == 2
            else None
        )
        return cls(
            dt=dt_val,
            dt_text=str(data.get("dt_text") or ""),
            offset=str(data.get("offset") or ""),
            make=str(data.get("make") or ""),
            model=str(data.get("model") or ""),
            gps=gps_val,
            orientation=int(data.get("orientation") or 1),
            source=str(data.get("source") or "exif"),
            exposure=str(data.get("exposure") or ""),
            fnumber=str(data.get("fnumber") or ""),
            iso=int(data.get("iso") or 0),
            focal=str(data.get("focal") or ""),
            focal35=str(data.get("focal35") or ""),
            lens=str(data.get("lens") or ""),
            exposure_program=str(data.get("exposure_program") or ""),
            metering_mode=str(data.get("metering_mode") or ""),
            exposure_bias=str(data.get("exposure_bias") or ""),
            white_balance=str(data.get("white_balance") or ""),
            flash=str(data.get("flash") or ""),
            width=int(data.get("width") or 0),
            height=int(data.get("height") or 0),
        )


class _Src:
    def read(self, off: int, size: int) -> bytes:  # pragma: no cover - 接口
        raise NotImplementedError


class _Buf(_Src):
    __slots__ = ("d",)

    def __init__(self, data: bytes):
        self.d = data

    def read(self, off: int, size: int) -> bytes:
        if off < 0 or size < 0 or off + size > len(self.d):
            raise ExifError("EXIF 越界")
        return self.d[off:off + size]


class _File(_Src):
    __slots__ = ("fh", "size")

    def __init__(self, fh, size: int):
        self.fh = fh
        self.size = size

    def read(self, off: int, size: int) -> bytes:
        if off < 0 or size < 0 or off + size > self.size:
            raise ExifError("EXIF 越界")
        self.fh.seek(off)
        chunk = self.fh.read(size)
        if len(chunk) != size:
            raise ExifError("读取不完整")
        return chunk


def _numbers(typ: int, raw: bytes, endian: str) -> list:
    """把原始字节解成数字列表；有理数返回 (分子, 分母)。"""
    if typ in (1, 6, 7):
        return list(raw)
    if typ == 2:
        return []
    fmt = {3: "H", 4: "I", 8: "h", 9: "i", 11: "f", 12: "d", 13: "I"}.get(typ)
    if fmt:
        step = struct.calcsize(fmt)
        n = len(raw) // step
        if n <= 0:
            return []
        return list(struct.unpack(endian + fmt * n, raw[: n * step]))
    if typ in (5, 10):
        pair_fmt = endian + ("II" if typ == 5 else "ii")
        return [struct.unpack(pair_fmt, raw[i:i + 8]) for i in range(0, len(raw) - 7, 8)]
    return []


def _first(typ: int, raw: bytes, endian: str):
    vals = _numbers(typ, raw, endian)
    return vals[0] if vals else None


def _ifd(src: _Src, off: int, endian: str):
    """遍历一个 IFD，产出 (tag, type, raw)。"""
    count = struct.unpack(endian + "H", src.read(off, 2))[0]
    if count > 1000:
        raise ExifError("IFD 条目异常")
    base = off + 2
    for i in range(count):
        entry = src.read(base + i * 12, 12)
        tag, typ, cnt = struct.unpack(endian + "HHI", entry[:8])
        size = _TYPE_SIZE.get(typ, 0) * cnt
        if size <= 0:
            continue
        value_field = entry[8:12]
        if size <= 4:
            raw = value_field[:size]
        else:
            ptr = struct.unpack(endian + "I", value_field)[0]
            raw = src.read(ptr, size)
        yield tag, typ, raw


def _parse_tiff(src: _Src) -> tuple[dict[int, tuple[int, bytes]], str]:
    header = src.read(0, 8)
    if header[:2] == b"II":
        endian = "<"
    elif header[:2] == b"MM":
        endian = ">"
    else:
        raise ExifError("不是 TIFF 结构")
    magic, ifd0 = struct.unpack(endian + "HI", header[2:8])
    if ifd0 == 0:
        raise ExifError("缺少 IFD0")
    tags: dict[int, tuple[int, bytes]] = {}
    seen: set[int] = set()
    stack = [ifd0]
    while stack:
        off = stack.pop()
        if off < 8 or off in seen or off > 1 << 34:
            continue
        seen.add(off)
        if len(seen) > 16:
            break
        for tag, typ, raw in _ifd(src, off, endian):
            tags.setdefault(tag, (typ, raw))
            if tag in (0x8769, 0x8825, 0xA005, 0x014A):
                ptr = _first(4, raw, endian)
                if isinstance(ptr, int) and ptr > 8:
                    stack.append(ptr)
    if magic not in (42, 0x4F52, 0x5352, 85):
        # 有些 RAW 用私有魔数，但 IFD 仍然可读，继续尝试
        pass
    return tags, endian


def _gps(tags: dict[int, tuple[int, bytes]], endian: str) -> tuple[float, float] | None:
    if not all(t in tags for t in (1, 2, 3, 4)):
        return None

    def sexagesimal(tag: int) -> float | None:
        typ, raw = tags[tag]
        values = _numbers(typ, raw, endian)
        if len(values) < 3:
            return None
        parts = []
        for v in values[:3]:
            if isinstance(v, tuple):
                num, den = v
                if den == 0:
                    return None
                parts.append(num / den)
            else:
                parts.append(float(v))
        return parts[0] + parts[1] / 60.0 + parts[2] / 3600.0

    lat = sexagesimal(2)
    lon = sexagesimal(4)
    if lat is None or lon is None:
        return None
    lat_ref = tags[1][1][:1].decode("latin-1", "ignore").upper()
    lon_ref = tags[3][1][:1].decode("latin-1", "ignore").upper()
    if lat_ref == "S":
        lat = -lat
    if lon_ref == "W":
        lon = -lon
    return (lat, lon)


def _parse_dt(text: str) -> datetime | None:
    text = (text or "").strip()
    if len(text) < 16:
        return None
    for fmt in ("%Y:%m:%d %H:%M:%S", "%Y-%m-%d %H:%M:%S", "%Y:%m:%d %H:%M", "%Y:%m:%d"):
        try:
            dt = datetime.strptime(text[:19], fmt)
        except ValueError:
            continue
        if 1970 <= dt.year <= 2100:
            return dt
    return None


def _txt(tags: dict[int, tuple[int, bytes]], tag: int) -> str:
    item = tags.get(tag)
    if not item:
        return ""
    return item[1].split(b"\x00")[0].decode("utf-8", "ignore").strip()


def _rational_float(tags: dict[int, tuple[int, bytes]], tag: int, endian: str) -> float | None:
    item = tags.get(tag)
    if not item:
        return None
    val = _first(item[0], item[1], endian)
    if isinstance(val, tuple):
        num, den = val
        if not den:
            return None
        return num / den
    if isinstance(val, (int, float)):
        return float(val)
    return None


def _format_exposure(sec: float | None) -> str:
    if sec is None or sec <= 0:
        return ""
    if sec >= 1.0:
        return f"{sec:g}s"
    recip = round(1.0 / sec)
    if recip >= 2 and abs(1.0 / recip - sec) / sec < 0.08:
        return f"1/{recip}s"
    return f"{sec:.3g}s"


def _format_fnumber(fn: float | None) -> str:
    if fn is None or fn <= 0:
        return ""
    rounded = round(fn, 1)
    if abs(rounded - round(rounded)) < 0.05:
        return f"f/{int(round(rounded))}"
    return f"f/{rounded:g}"


def _format_focal(mm: float | None) -> str:
    if mm is None or mm <= 0:
        return ""
    if abs(mm - round(mm)) < 0.1:
        return f"{int(round(mm))}mm"
    return f"{mm:.1f}mm"


_EXPOSURE_PROGRAMS = {
    1: "M 手动",
    2: "P 程序自动",
    3: "A 光圈优先",
    4: "S 快门优先",
    5: "创意模式",
    6: "运动模式",
    7: "人像模式",
    8: "风景模式",
}

_METERING_MODES = {
    1: "平均测光",
    2: "中央重点",
    3: "点测光",
    4: "多点测光",
    5: "矩阵测光",
    6: "局部测光",
}


def _fmt_num(val: float) -> str:
    if abs(val - round(val)) < 0.05:
        return str(int(round(val)))
    return f"{val:.1f}".rstrip("0").rstrip(".")


def _format_lens_spec(vals: list[float]) -> str:
    if len(vals) < 4:
        return ""
    min_fl, max_fl, min_f, max_f = vals[:4]
    if min_fl <= 0:
        return ""
    fl_part = f"{_fmt_num(min_fl)}mm" if max_fl <= 0 or abs(min_fl - max_fl) < 0.1 else f"{_fmt_num(min_fl)}-{_fmt_num(max_fl)}mm"
    if min_f > 0:
        f_part = f"f/{_fmt_num(min_f)}" if max_f <= 0 or abs(min_f - max_f) < 0.05 else f"f/{_fmt_num(min_f)}-{_fmt_num(max_f)}"
        return f"{fl_part} {f_part}"
    return fl_part


def _parse_nikon_lens(tags: dict[int, tuple[int, bytes]]) -> str:
    mn = tags.get(0x927C)
    if not mn:
        return ""
    raw = mn[1]
    if not raw.startswith(b"Nikon\x00") or len(raw) <= 18:
        return ""
    tiff_data = raw[10:]
    if tiff_data[:2] not in (b"II", b"MM"):
        return ""
    try:
        mn_tags, mn_endian = _parse_tiff(_Buf(tiff_data))
    except (ExifError, struct.error):
        return ""
    lens_item = mn_tags.get(0x0084)
    if not lens_item:
        return ""
    vals = _numbers(lens_item[0], lens_item[1], mn_endian)
    floats = [v[0] / v[1] if isinstance(v, tuple) and v[1] else float(v) for v in vals if not (isinstance(v, tuple) and v[1] == 0)]
    return _format_lens_spec(floats)


def _infer_focal35(focal_mm: float | None, model: str, make: str) -> str:
    if not focal_mm or focal_mm <= 0:
        return ""
    m = (model or "").upper()
    mk = (make or "").upper()
    crop = 0.0
    if "CANON" in mk or "EOS" in m:
        if any(k in m for k in ("R50", "R100", "R10", "R7", "EOS M", "80D", "90D", "77D", "70D", "800D", "750D", "700D", "650D", "200D", "250D")):
            crop = 1.6
    elif "NIKON" in mk:
        if any(k in m for k in ("Z 50", "Z50", "Z FC", "ZFC", "Z 30", "Z30", "D7500", "D7200", "D7100", "D7000", "D5600", "D5500", "D5300", "D5200", "D3500", "D3400", "D3300", "D500")):
            crop = 1.5
    if crop <= 0:
        return ""
    return _format_focal(round(focal_mm * crop))


def _extract(tags: dict[int, tuple[int, bytes]], endian: str) -> ExifInfo:
    info = ExifInfo()
    info.make = _txt(tags, 0x010F)
    info.model = _txt(tags, 0x0110)
    info.offset = _txt(tags, 0x9011) or _txt(tags, 0x9010) or _txt(tags, 0x9012)
    for tag in (0x9003, 0x9004, 0x0132):
        text = _txt(tags, tag)
        dt = _parse_dt(text)
        if dt is not None:
            info.dt = dt
            info.dt_text = text
            break
    orientation = tags.get(0x0112)
    if orientation:
        val = _first(orientation[0], orientation[1], endian)
        if isinstance(val, int) and 1 <= val <= 8:
            info.orientation = val
    info.gps = _gps(tags, endian)
    info.exposure = _format_exposure(_rational_float(tags, 0x829A, endian))
    info.fnumber = _format_fnumber(_rational_float(tags, 0x829D, endian))
    iso_item = tags.get(0x8827)
    if iso_item:
        iso_val = _first(iso_item[0], iso_item[1], endian)
        if isinstance(iso_val, (int, float)) and iso_val > 0:
            info.iso = int(iso_val)
    focal_mm = _rational_float(tags, 0x920A, endian)
    info.focal = _format_focal(focal_mm)
    f35 = tags.get(0xA405)
    if f35:
        f35_val = _first(f35[0], f35[1], endian)
        if isinstance(f35_val, (int, float)) and f35_val > 0:
            info.focal35 = _format_focal(float(f35_val))
    if not info.focal35 and focal_mm:
        info.focal35 = _infer_focal35(focal_mm, info.model, info.make)

    info.lens = _txt(tags, 0xA434)
    if not info.lens:
        info.lens = _parse_nikon_lens(tags)
    if not info.lens and 0xA432 in tags:
        spec_item = tags[0xA432]
        vals = _numbers(spec_item[0], spec_item[1], endian)
        floats = [v[0] / v[1] if isinstance(v, tuple) and v[1] else float(v) for v in vals if not (isinstance(v, tuple) and v[1] == 0)]
        info.lens = _format_lens_spec(floats)

    ep = tags.get(0x8822)
    if ep:
        ep_val = _first(ep[0], ep[1], endian)
        if isinstance(ep_val, int):
            info.exposure_program = _EXPOSURE_PROGRAMS.get(ep_val, "")
    mm = tags.get(0x9207)
    if mm:
        mm_val = _first(mm[0], mm[1], endian)
        if isinstance(mm_val, int):
            info.metering_mode = _METERING_MODES.get(mm_val, "")
    ev = _rational_float(tags, 0x9204, endian)
    if ev is not None:
        info.exposure_bias = "0 EV" if abs(ev) < 0.05 else f"{ev:+.1f} EV"
    wb = tags.get(0xA403)
    if wb:
        wb_val = _first(wb[0], wb[1], endian)
        if wb_val == 0:
            info.white_balance = "自动"
        elif wb_val == 1:
            info.white_balance = "手动"
    fl = tags.get(0x9209)
    if fl:
        fl_val = _first(fl[0], fl[1], endian)
        if isinstance(fl_val, int):
            info.flash = "已闪光" if (fl_val & 1) else "未闪光"

    px = tags.get(0xA002)
    py = tags.get(0xA003)
    if px and py:
        w = _first(px[0], px[1], endian)
        h = _first(py[0], py[1], endian)
        if isinstance(w, int) and isinstance(h, int) and w > 0 and h > 0:
            info.width, info.height = w, h
    return info


def _from_jpeg(src: _File) -> ExifInfo | None:
    """渐进跳读 JPEG 段头：优先仅读前 64 KB，按需跳读至最多 4 MB。"""
    limit = min(src.size, 4 * 1024 * 1024)
    head = src.read(0, min(limit, 65536))
    head_len = len(head)

    def read_at(off: int, length: int) -> bytes:
        if off < 0 or length < 0 or off + length > limit:
            return b""
        if off + length <= head_len:
            return head[off:off + length]
        return src.read(off, length)

    i = 2
    info: ExifInfo | None = None
    sof_w = 0
    sof_h = 0
    while i + 2 <= limit:
        b0 = read_at(i, 1)
        if not b0:
            break
        if b0[0] != 0xFF:
            i += 1
            continue
        b1 = read_at(i + 1, 1)
        if not b1:
            break
        marker = b1[0]
        if marker == 0xFF:
            i += 1
            continue
        if marker in (0xD8, 0x01) or 0xD0 <= marker <= 0xD7:
            i += 2
            continue
        if marker in (0xD9, 0xDA):
            break
        len_raw = read_at(i + 2, 2)
        if len(len_raw) < 2:
            break
        seg_len = int.from_bytes(len_raw, "big")
        if seg_len < 2:
            break
        if marker == 0xE1 and seg_len >= 8 and read_at(i + 4, 6) == b"Exif\x00\x00":
            body = read_at(i + 10, seg_len - 8)
            if len(body) == seg_len - 8:
                tags, endian = _parse_tiff(_Buf(body))
                info = _extract(tags, endian)
        elif marker in (0xC0, 0xC1, 0xC2, 0xC3) and seg_len >= 7:
            sof_raw = read_at(i + 5, 4)
            if len(sof_raw) == 4:
                sof_h, sof_w = struct.unpack(">HH", sof_raw)
        if info is not None and sof_w > 0:
            break
        i += 2 + seg_len
    if info is not None and (info.width <= 0 or info.height <= 0) and sof_w > 0 and sof_h > 0:
        if info.orientation in (5, 6, 7, 8):
            info.width, info.height = sof_h, sof_w
        else:
            info.width, info.height = sof_w, sof_h
    return info


def _from_embedded(src: _File) -> ExifInfo | None:
    """在文件首部搜索内嵌 Exif 块，用于 RAF / CR3 / HEIC 之类的容器（先 128 KB，必要时 2 MB）。"""
    fast_cap = min(src.size, 131072)
    window = src.read(0, fast_cap)
    idx = window.find(b"Exif\x00\x00")
    if idx < 0 and src.size > fast_cap:
        window = src.read(0, min(src.size, 2 * 1024 * 1024))
        idx = window.find(b"Exif\x00\x00")
    if idx < 0:
        return None
    tags, endian = _parse_tiff(_Buf(window[idx + 6:]))
    return _extract(tags, endian)


def read_exif(path: str | Path) -> ExifInfo | None:
    """读取 EXIF；任何异常都吞掉并返回 None。"""
    p = Path(path)
    try:
        size = p.stat().st_size
        if size < 16:
            return None
        with open(p, "rb") as fh:
            head = fh.read(16)
            src = _File(fh, size)
            if head[:2] == b"\xff\xd8":
                return _from_jpeg(src)
            if head[:2] in (b"II", b"MM"):
                tags, endian = _parse_tiff(src)
                return _extract(tags, endian)
            return _from_embedded(src)
    except (OSError, ExifError, struct.error, ValueError, MemoryError):
        return None
