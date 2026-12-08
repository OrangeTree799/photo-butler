"""双向 XMP 侧车读写：兼容 Lightroom / Capture One / FastRawViewer / lap / facet。"""

from __future__ import annotations

import os
import re
import xml.etree.ElementTree as ET
from pathlib import Path

from .fsutils import atomic_write_bytes

XMP_NS = "http://ns.adobe.com/xap/1.0/"
RDF_NS = "http://www.w3.org/1999/02/22-rdf-syntax-ns#"


def find_xmp_sidecar(photo_path: str | Path) -> Path | None:
    """查找同目录同名 .xmp（兼容大小写扩展名）。"""
    p = Path(photo_path)
    direct = p.with_suffix(".xmp")
    if direct.is_file():
        return direct
    if os.name == "nt":
        # Windows 文件系统默认大小写不敏感，直接跳过全目录扫描避免 O(N^2) stat
        return None
    upper = p.with_suffix(".XMP")
    if upper.is_file():
        return upper
    parent = p.parent
    if not parent.is_dir():
        return None
    target_stem = p.stem.lower()
    try:
        with os.scandir(parent) as it:
            for entry in it:
                name = entry.name
                stem, ext = os.path.splitext(name)
                if ext.lower() == ".xmp" and stem.lower() == target_stem and entry.is_file():
                    return Path(entry.path)
    except OSError:
        pass
    return None


def _parse_rating(raw: str | None) -> int | None:
    if raw is None:
        return None
    s = str(raw).strip()
    if not s:
        return None
    try:
        val = int(float(s))
    except ValueError:
        return None
    if -1 <= val <= 5:
        return val
    return None


def read_xmp_file(sidecar: Path) -> dict | None:
    """直接读取已知路径的 .xmp 侧车，供批量扫描复用以免重复查盘。"""
    try:
        text = sidecar.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return None

    rating: int | None = None
    label: str = ""
    try:
        root = ET.fromstring(text)
        rating_attr = f"{{{XMP_NS}}}Rating"
        label_attr = f"{{{XMP_NS}}}Label"
        for elem in root.iter():
            if rating is None:
                if rating_attr in elem.attrib:
                    rating = _parse_rating(elem.attrib.get(rating_attr))
                elif elem.tag == rating_attr and elem.text:
                    rating = _parse_rating(elem.text)
            if not label:
                if label_attr in elem.attrib:
                    label = str(elem.attrib.get(label_attr) or "").strip()
                elif elem.tag == label_attr and elem.text:
                    label = elem.text.strip()
            if rating is not None and label:
                break
    except ET.ParseError:
        m_rate = re.search(r'(?:xmp|xap):Rating\s*=\s*["\'](-?\d+)["\']', text)
        if m_rate:
            rating = _parse_rating(m_rate.group(1))
        m_lbl = re.search(r'(?:xmp|xap):Label\s*=\s*["\']([^"\']+)["\']', text)
        if m_lbl:
            label = m_lbl.group(1).strip()

    if rating is None and not label:
        return None
    return {
        "path": str(sidecar),
        "rating": rating,
        "label": label,
    }


def read_xmp_meta(photo_path: str | Path, sidecar: Path | None = None) -> dict | None:
    """读取照片旁 .xmp 里的 Rating 与 Label；不存在或无效返回 None。"""
    target = sidecar if sidecar is not None else find_xmp_sidecar(photo_path)
    if target is None:
        return None
    return read_xmp_file(target)

    rating: int | None = None
    label: str = ""
    try:
        root = ET.fromstring(text)
        rating_attr = f"{{{XMP_NS}}}Rating"
        label_attr = f"{{{XMP_NS}}}Label"
        for elem in root.iter():
            if rating is None:
                if rating_attr in elem.attrib:
                    rating = _parse_rating(elem.attrib.get(rating_attr))
                elif elem.tag == rating_attr and elem.text:
                    rating = _parse_rating(elem.text)
            if not label:
                if label_attr in elem.attrib:
                    label = str(elem.attrib.get(label_attr) or "").strip()
                elif elem.tag == label_attr and elem.text:
                    label = elem.text.strip()
            if rating is not None and label:
                break
    except ET.ParseError:
        m_rate = re.search(r'(?:xmp|xap):Rating\s*=\s*["\'](-?\d+)["\']', text)
        if m_rate:
            rating = _parse_rating(m_rate.group(1))
        m_lbl = re.search(r'(?:xmp|xap):Label\s*=\s*["\']([^"\']+)["\']', text)
        if m_lbl:
            label = m_lbl.group(1).strip()

    if rating is None and not label:
        return None
    return {
        "path": str(sidecar),
        "rating": rating,
        "label": label,
    }


def suggest_mark_from_xmp(meta: dict | None) -> str | None:
    """把 XMP Rating / Label 映射为照片管家三分类标记：pick / jpg / trash。"""
    if not meta:
        return None
    rating = meta.get("rating")
    if isinstance(rating, int):
        if rating == -1:
            return "trash"
        if rating >= 4:
            return "pick"
        if 1 <= rating <= 3:
            return "jpg"
    label = str(meta.get("label") or "").strip().lower()
    if label in ("red", "reject", "rejected", "红", "废片"):
        return "trash"
    if label in ("green", "select", "selected", "approved", "绿", "精选"):
        return "pick"
    if label in ("yellow", "blue", "review", "second", "黄", "蓝"):
        return "jpg"
    return None


def _minimal_xmp(rating: int) -> str:
    return (
        '<?xpacket begin="" id="W5M0MpCehiHzreSzNTczkc9d"?>\n'
        '<x:xmpmeta xmlns:x="adobe:ns:meta/">\n'
        ' <rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">\n'
        '  <rdf:Description rdf:about=""\n'
        '    xmlns:xmp="http://ns.adobe.com/xap/1.0/"\n'
        f'    xmp:Rating="{int(rating)}"/>\n'
        ' </rdf:RDF>\n'
        '</x:xmpmeta>\n'
        '<?xpacket end="w"?>\n'
    )


def _patch_existing_xmp(text: str, rating: int) -> str | None:
    """在保留既有 crs:* / dc:* 等所有内容前提下，无损更新或插入 xmp:Rating。"""
    r_val = str(int(rating))
    # 1) 已有属性形式 xmp:Rating="..." 或 xap:Rating="..."
    attr_pat = re.compile(r'((?:xmp|xap):Rating\s*=\s*)(["\'])-?\d+(["\'])')
    if attr_pat.search(text):
        return attr_pat.sub(rf'\g<1>\g<2>{r_val}\g<3>', text, count=1)

    # 2) 已有子元素形式 <xmp:Rating>...</xmp:Rating>
    elem_pat = re.compile(r'(<(?:xmp|xap):Rating\b[^>]*>)\s*-?\d*\s*(</(?:xmp|xap):Rating>)')
    if elem_pat.search(text):
        return elem_pat.sub(rf'\g<1>{r_val}\g<2>', text, count=1)

    # 3) 插入到首个 <rdf:Description ...> 标签属性里
    desc_pat = re.compile(r'(<rdf:Description\b[^>]*?)(\s*/?>)')
    m = desc_pat.search(text)
    if not m:
        return None
    head, close = m.group(1), m.group(2)
    extra = f' xmp:Rating="{r_val}"'
    if "xmlns:xmp=" not in text and "xmlns:xap=" not in text:
        extra = f' xmlns:xmp="{XMP_NS}"' + extra
    return text[:m.start()] + head + extra + close + text[m.end():]


def write_xmp_rating(raw_path: str | Path, rating: int = 5, overwrite_rating: bool = False) -> bool:
    """写入或无损更新 .xmp 侧车评分。

    - 侧车不存在：新建最小标准 Adobe XMP。
    - 侧车已存在且 overwrite_rating=False：跳过返回 False，保护既有 LR 修图数据。
    - 侧车已存在且 overwrite_rating=True：无损更新 Rating，保留 crs:* 等调色字段。
    """
    p = Path(raw_path)
    existing = find_xmp_sidecar(p)
    if existing is None:
        target = p.with_suffix(".xmp")
        atomic_write_bytes(target, _minimal_xmp(rating).encode("utf-8"))
        return True
    if not overwrite_rating:
        return False
    try:
        orig = existing.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return False
    patched = _patch_existing_xmp(orig, rating)
    if patched is None or patched == orig:
        return False
    atomic_write_bytes(existing, patched.encode("utf-8"))
    return True
