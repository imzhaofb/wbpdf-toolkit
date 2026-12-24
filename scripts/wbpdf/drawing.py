# -*- coding: utf-8 -*-
"""工程图纸读取：PDF/图片页、DXF、DWG（外部转换旁路）。

许可证与复用边界：
  - The-Bubbler（InPoint-Automation/The-Bubbler）为 GPLv3+。本模块不复制其源码，
    只在本机存在该仓库时于运行时导入 ``bubbler.reader.pipeline.extract_hits``，
    用作 OCR/气泡识别引擎；不可用时自动降级为低置信度文本层解析。
  - ezdxf 为 MIT，用于 DXF 解析。
  - Pillow 为 HPND，用于 overlay PNG；PyMuPDF 为 AGPL/商业双授权，用于页面渲染。
  - ODA File Converter（免费软件）/ LibreDWG dwg2dxf / maiyulao-cad（AGPL-3.0）
    仅作为【外部进程】调用，不复制源码、不静态链接。

v2.0 增强：
  - DXF 块递归：INSERT 经 virtual_entities() 展开（含嵌套块、ATTRIB），
    覆盖 LWPOLYLINE / POLYLINE / SPLINE / ELLIPSE / POINT 等实体；
    同时读取 paperspace 布局页。
  - DWG 无头轨：本机存在 ODA File Converter 或 dwg2dxf 时自动转 DXF 再解析，
    缺失时维持原有「明确不支持 + 转换指引」。
  - 数值核对门禁：DIMENSION 的显示文字与几何测量值（get_measurement）比对，
    不一致（假尺寸）即标 needs_review 并计入 numeric_gate。

输出原则：所有低可靠结果都标 ``needs_review``，不臆造尺寸/公差。
"""
from __future__ import annotations

import glob
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pymupdf

DEFAULT_BUBBLER = ""  # 由环境变量 WBPDF_BUBBLER_PATH 或参数指定
MAX_BLOCK_DEPTH = 8

DWG_GUIDANCE = [
    "本工具默认不直接读取 DWG：ezdxf 只读 DXF，不读 DWG。",
    "转换后再执行 drawing <输出.dxf>。可用 ODA File Converter（免费软件，需自行安装）或 LibreDWG 的 dwg2dxf。",
    "本机若已安装 ODA File Converter / dwg2dxf，会自动转换后解析；也可用 WBPDF_ODA_CONVERTER / WBPDF_DWG2DXF 指定可执行文件。",
    "转换后请核对尺寸文字与单位；CAD 转换可能丢失代理对象、自定义字体或注释性尺寸。",
]

_DIM_PATTERNS = (
    ("diameter", re.compile(r"(?:Ø|⌀|Phi\s*)\s*\d+(?:\.\d+)?", re.I)),
    ("thread", re.compile(r"\bM\d+(?:\.\d+)?(?:\s*[x×]\s*\d+(?:\.\d+)?)?", re.I)),
    ("surface_finish", re.compile(r"\bRa\s*\d+(?:\.\d+)?", re.I)),
    ("fit", re.compile(r"\b(?:H7|h6|g6|f7|k6|js6|J7|K7)\b")),
    ("linear", re.compile(r"\d+(?:\.\d+)?\s*(?:±\s*\d+(?:\.\d+)?)?")),
)

# 只把这些实体类型写入结构化输出；其余类型仅计数
_STRUCTURED_TYPES = {
    "LINE", "CIRCLE", "ARC", "TEXT", "MTEXT", "DIMENSION", "ATTRIB",
    "LWPOLYLINE", "POLYLINE", "SPLINE", "ELLIPSE", "POINT",
}


def _jsonable(value: Any) -> Any:
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, (list, tuple)):
        return [_jsonable(v) for v in value]
    if isinstance(value, dict):
        return {
            str(k): _jsonable(v) for k, v in value.items()
            if not str(k).startswith("_")
        }
    return str(value)


@dataclass
class Entity:
    type: str
    text: str = ""
    bbox: list[float] = field(default_factory=list)
    confidence: float = 0.0
    source: str = ""
    detail: dict[str, Any] = field(default_factory=dict)
    needs_review: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "type": self.type, "text": self.text, "bbox": self.bbox,
            "confidence": round(self.confidence, 3), "source": self.source,
            "detail": _jsonable(self.detail), "needs_review": self.needs_review,
        }


@dataclass
class DrawingResult:
    source: str
    kind: str
    pages: list[dict[str, Any]] = field(default_factory=list)
    engines: dict[str, Any] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    unsupported: bool = False
    guidance: list[str] = field(default_factory=list)

    @property
    def needs_review(self) -> bool:
        if self.unsupported:
            return True
        return any(p.get("needs_review") for p in self.pages)

    def numeric_gate(self) -> dict[str, Any]:
        """汇总各页 numeric_gate（尺寸显示值 vs 几何测量值的核对门禁）。"""
        checked = mismatch = 0
        details: list[dict[str, Any]] = []
        for p in self.pages:
            g = p.get("numeric_gate") or {}
            checked += int(g.get("checked", 0) or 0)
            mismatch += int(g.get("mismatch", 0) or 0)
            details.extend(g.get("mismatches") or [])
        return {"checked": checked, "mismatch": mismatch, "mismatches": details}

    def to_dict(self) -> dict[str, Any]:
        return {
            "source": self.source,
            "kind": self.kind,
            "needs_review": self.needs_review,
            "engines": _jsonable(self.engines),
            "warnings": self.warnings,
            "unsupported": self.unsupported,
            "guidance": self.guidance,
            "pages": self.pages,
            "summary": {
                "pages": len(self.pages),
                "entities": sum(len(p.get("entities", [])) for p in self.pages),
                "flagged": sum(1 for p in self.pages if p.get("needs_review")),
                "numeric_gate": self.numeric_gate(),
            },
        }


def _bubbler_engine(path: str | None, enabled: bool) -> dict[str, Any]:
    candidate = path or os.environ.get("WBPDF_BUBBLER_PATH") or DEFAULT_BUBBLER
    info: dict[str, Any] = {
        "enabled": enabled,
        "path": candidate,
        "available": False,
        "reason": "",
        "license": "GPLv3+（外部运行时复用，未拷贝进主包）",
    }
    if not enabled:
        info["reason"] = "调用方禁用 Bubbler"
        return info
    if not Path(candidate).is_dir():
        info["reason"] = "未找到本机 The-Bubbler 仓库"
        return info
    if str(candidate) not in sys.path:
        sys.path.insert(0, str(candidate))
    try:
        from bubbler.config import CFG_DEFAULT  # type: ignore
        from bubbler.reader.pipeline import extract_hits  # type: ignore
        info["available"] = True
        info["config"] = {
            "vision_assist": bool(CFG_DEFAULT.get("vision_assist", True)),
            "vision_region": bool(CFG_DEFAULT.get("vision_region", True)),
            "vision_dpi": int(CFG_DEFAULT.get("vision_dpi", 200)),
            "vision_vlm": bool(CFG_DEFAULT.get("vision_vlm", False)),
        }
        info["_extract"] = extract_hits
        info["_cfg"] = CFG_DEFAULT
    except Exception as e:
        info["reason"] = f"{type(e).__name__}: {e}"
    return info


def _textlayer_entities(page: Any, dpi: int) -> list[Entity]:
    out: list[Entity] = []
    scale = 72.0 / float(dpi or 72)
    try:
        words = page.get_text("words")
    except Exception:
        words = []
    for w in words:
        text = str(w[4]).strip()
        hit_type = ""
        for name, pattern in _DIM_PATTERNS:
            if pattern.search(text):
                hit_type = name
                break
        if not hit_type:
            continue
        bbox = [round(float(v) * scale, 2) for v in w[:4]]
        out.append(Entity(
            type=hit_type, text=text, bbox=bbox, confidence=0.55,
            source="textlayer-fallback",
            detail={"note": "仅文本层正则提取，未做图形/公差上下文校验"},
            needs_review=True,
        ))
    return out


def _bubbler_entities(page: Any, engine: dict[str, Any]) -> list[Entity]:
    if not engine.get("available"):
        return []
    cfg = dict(engine.get("_cfg") or {})
    cfg.update({"vision_vlm": False, "vision_gpu": False, "vision_ocr": True})
    hits = engine["_extract"](page, cfg, include_bare=True)
    if not hits:
        return []
    out: list[Entity] = []
    for h in hits:
        if not isinstance(h, dict):
            continue
        rect = h.get("rect") or []
        bbox = [round(float(v), 2) for v in rect[:4]] if len(rect) >= 4 else []
        text = str(h.get("raw") or h.get("v") or "").strip()
        conf = 0.85 if str(h.get("sb") or "").upper() != "BARE" else 0.62
        out.append(Entity(
            type=str(h.get("tp") or "CALLOUT"), text=text, bbox=bbox,
            confidence=conf, source="the-bubbler",
            detail={"sb": h.get("sb"), "tolerance": h.get("t"), "cg": h.get("cg")},
            needs_review=conf < 0.7 or not bbox,
        ))
    return out


def _draw_overlay_image(page: Any, entities: list[Entity], out_path: str, dpi: int) -> None:
    from PIL import Image, ImageDraw, ImageFont

    pix = page.get_pixmap(dpi=int(dpi), alpha=False)
    img = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
    draw = ImageDraw.Draw(img)
    scale = float(dpi) / 72.0
    try:
        font = ImageFont.load_default()
    except Exception:
        font = None
    for i, e in enumerate(entities, start=1):
        if len(e.bbox) != 4:
            continue
        box = [int(round(float(v) * scale)) for v in e.bbox]
        color = "#e45756" if e.needs_review else "#2b6cb0"
        draw.rectangle(box, outline=color, width=2)
        label = f"{i}:{e.text[:18]}"
        draw.text((box[0], max(0, box[1] - 14)), label, fill=color, font=font)
    Path(out_path).parent.mkdir(parents=True, exist_ok=True)
    img.save(out_path)


def _read_pdf_pages(
    path: str,
    pages: list[int] | None,
    dpi: int,
    overlay: str | None,
    engine: dict[str, Any],
) -> DrawingResult:
    doc = pymupdf.open(path)
    total = doc.page_count
    indices = [p - 1 for p in pages] if pages else list(range(total))
    for idx in indices:
        if idx < 0 or idx >= total:
            doc.close()
            raise ValueError(f"页码越界：{idx + 1}（共 {total} 页）")
    result = DrawingResult(source=path, kind="pdf", engines=engine)
    for idx in indices:
        page = doc[idx]
        bub = _bubbler_entities(page, engine)
        fallback = _textlayer_entities(page, dpi)
        entities = bub or fallback
        source = "the-bubbler" if bub else ("textlayer-fallback" if fallback else "none")
        overlay_page = None
        if overlay:
            overlay_page = overlay
            if len(indices) > 1:
                p = Path(overlay)
                overlay_page = str(p.with_name(f"{p.stem}_p{idx + 1}{p.suffix}"))
            _draw_overlay_image(page, entities, overlay_page, dpi)
        flagged = not entities or any(e.needs_review for e in entities)
        result.pages.append({
            "page": idx + 1,
            "size": [round(float(page.rect.width), 2), round(float(page.rect.height), 2)],
            "source": source,
            "entities": [e.to_dict() for e in entities],
            "overlay": overlay_page,
            "needs_review": flagged,
            "review_reason": (
                "未识别到工程标注" if not entities
                else "含低置信度文本层回退结果" if not bub and fallback
                else ""
            ),
        })
    doc.close()
    return result


def _read_image(path: str, dpi: int, overlay: str | None, engine: dict[str, Any]) -> DrawingResult:
    doc = pymupdf.open(path)
    if doc.page_count != 1:
        doc.close()
        raise ValueError("图片应只生成一页")
    page = doc[0]
    bub = _bubbler_entities(page, engine)
    entities = bub
    overlay_page = overlay
    if overlay:
        _draw_overlay_image(page, entities, overlay, dpi)
    result = DrawingResult(source=path, kind="image", engines=engine)
    result.pages.append({
        "page": 1,
        "size": [round(float(page.rect.width), 2), round(float(page.rect.height), 2)],
        "source": "the-bubbler" if bub else "none",
        "entities": [e.to_dict() for e in entities],
        "overlay": overlay_page,
        "needs_review": not bub or any(e.needs_review for e in entities),
        "review_reason": (
            "图片页未获得 OCR/气泡识别结果，需人工核对" if not bub
            else "" if all(not e.needs_review for e in entities)
            else "存在低置信度识别"
        ),
    })
    doc.close()
    return result


# --------------------------------------------------------------------------- #
# DWG → DXF 外部转换（无头轨）
# --------------------------------------------------------------------------- #
@dataclass
class DwgConversion:
    dxf_path: str
    engine: str
    workdir: str


def external_dwg_tools() -> dict[str, str]:
    """探测本机可用的 DWG 外部工具（仅探测，不调用）。"""
    tools: dict[str, str] = {}
    oda_cands = [os.environ.get("WBPDF_ODA_CONVERTER") or "", shutil.which("ODAFileConverter") or ""]
    oda_cands += sorted(glob.glob(r"C:\Program Files\ODA\*\ODAFileConverter.exe"))
    oda_cands += sorted(glob.glob(r"C:\Program Files (x86)\ODA\*\ODAFileConverter.exe"))
    oda = next((c for c in oda_cands if c and Path(c).exists()), "")
    if oda:
        tools["oda"] = oda
    dwg2dxf = os.environ.get("WBPDF_DWG2DXF") or shutil.which("dwg2dxf") or ""
    if dwg2dxf and Path(dwg2dxf).exists():
        tools["dwg2dxf"] = dwg2dxf
    maiyulao = (os.environ.get("WBPDF_MAIYULAO_CAD")
                or shutil.which("maiyulao-cad") or shutil.which("maiyulaocad") or "")
    if maiyulao and Path(maiyulao).exists():
        tools["maiyulao_cad"] = maiyulao
    return tools


def convert_dwg_to_dxf(dwg_path: str) -> DwgConversion:
    """把 DWG 转成临时 DXF：优先 ODA File Converter，其次 LibreDWG dwg2dxf。

    仅作为外部进程调用（不复制/链接其源码）。失败抛 RuntimeError。
    调用方用完后应清理返回的 workdir。
    """
    src = Path(dwg_path)
    tools = external_dwg_tools()
    if not tools.get("oda") and not tools.get("dwg2dxf"):
        raise RuntimeError(
            "未找到 DWG→DXF 转换器（ODA File Converter 或 LibreDWG dwg2dxf）；"
            "可设置 WBPDF_ODA_CONVERTER / WBPDF_DWG2DXF 指定可执行文件。")
    workdir = tempfile.mkdtemp(prefix="wbpdf_dwg_")
    out_dir = Path(workdir) / "out"
    out_dir.mkdir(parents=True, exist_ok=True)

    if tools.get("oda"):
        try:
            in_dir = Path(workdir) / "in"
            in_dir.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, in_dir / src.name)
            cmd = [tools["oda"], str(in_dir), str(out_dir), "ACAD2018", "DXF", "0", "1", src.name]
            subprocess.run(cmd, capture_output=True, text=True, timeout=300)
            cands = sorted(list(out_dir.glob("*.dxf")) + list(out_dir.glob("*.DXF")))
            if cands:
                return DwgConversion(dxf_path=str(cands[0]), engine="ODA File Converter",
                                     workdir=workdir)
        except Exception:
            pass

    if tools.get("dwg2dxf"):
        target = out_dir / (src.stem + ".dxf")
        try:
            subprocess.run([tools["dwg2dxf"], "-o", str(target), str(src)],
                           capture_output=True, text=True, timeout=300)
            if not target.exists():
                subprocess.run([tools["dwg2dxf"], str(src)], cwd=str(out_dir),
                               capture_output=True, text=True, timeout=300)
                cands = sorted(list(out_dir.glob("*.dxf")) + list(out_dir.glob("*.DXF")))
                if cands:
                    target = cands[0]
            if target.exists():
                return DwgConversion(dxf_path=str(target), engine="LibreDWG dwg2dxf",
                                     workdir=workdir)
        except Exception:
            pass

    shutil.rmtree(workdir, ignore_errors=True)
    raise RuntimeError("DWG→DXF 转换失败：转换器执行未产生 DXF 文件。")


# --------------------------------------------------------------------------- #
# DXF 解析：块递归 + 数值核对门禁
# --------------------------------------------------------------------------- #
def _parse_dim_display(text: str) -> float | None:
    """从 DIMENSION 的显示文字中解析主数值（去掉 Ø/R/±公差/配合代号等修饰）。"""
    s = (text or "").strip()
    if not s:
        return None
    s = s.replace("Ø", "").replace("⌀", "").replace("φ", "").replace("Φ", "")
    s = re.sub(r"^\s*[Rr]\s*", "", s)
    # 去掉 ± 公差或 +0.1/-0.2 形式的后半段
    s = re.split(r"±|\+/-|\+\s*\d|−\s*\d|-\s*\d", s, maxsplit=1)[0]
    m = re.search(r"[-+]?\d+(?:\.\d+)?", s)
    return float(m.group(0)) if m else None


def _dim_mismatch(displayed: float, measurement: float) -> bool:
    """显示值与几何测量值是否不一致（假尺寸）。容差取 max(0.01, 0.1%)。"""
    tol = max(0.01, abs(measurement) * 1e-3)
    return abs(displayed - measurement) > tol


def _entity_from_dxf(e: Any, block: str = "") -> Entity | None:
    t = e.dxftype()
    detail: dict[str, Any] = {"layer": getattr(e.dxf, "layer", "")}
    if block:
        detail["block"] = block
    text = ""
    needs_review = False
    try:
        if t == "LINE":
            detail["start"] = [e.dxf.start.x, e.dxf.start.y]
            detail["end"] = [e.dxf.end.x, e.dxf.end.y]
        elif t in ("CIRCLE", "ARC"):
            detail["center"] = [e.dxf.center.x, e.dxf.center.y]
            detail["radius"] = float(e.dxf.radius)
            if t == "ARC":
                detail["start_angle"] = float(getattr(e.dxf, "start_angle", 0) or 0)
                detail["end_angle"] = float(getattr(e.dxf, "end_angle", 0) or 0)
        elif t in ("TEXT", "ATTRIB"):
            text = str(e.dxf.text or "")
            detail["insert"] = [e.dxf.insert.x, e.dxf.insert.y]
        elif t == "MTEXT":
            text = str(e.text or "")
            detail["insert"] = [e.dxf.insert.x, e.dxf.insert.y]
        elif t == "DIMENSION":
            text = str(e.dxf.get("text", "") or "")
            try:
                meas = e.get_measurement()
                if isinstance(meas, (int, float)):
                    detail["measurement"] = round(float(meas), 4)
            except Exception:
                pass
            disp = _parse_dim_display(text)
            meas = detail.get("measurement")
            if disp is not None and isinstance(meas, (int, float)):
                detail["displayed"] = disp
                if _dim_mismatch(disp, float(meas)):
                    needs_review = True
                    detail["dimension_mismatch"] = {
                        "displayed": disp, "measurement": round(float(meas), 4),
                        "delta": round(abs(disp - float(meas)), 4),
                    }
            elif not text:
                needs_review = True  # 无文字且无测量，需回看
        elif t == "LWPOLYLINE":
            pts = [(float(x), float(y)) for x, y in e.get_points("xy")]
            detail["points"] = [[round(x, 4), round(y, 4)] for x, y in pts]
            detail["closed"] = bool(getattr(e, "closed", False))
        elif t == "POLYLINE":
            detail["points"] = [[round(float(v.dxf.location.x), 4),
                                 round(float(v.dxf.location.y), 4)] for v in e.vertices]
        elif t == "SPLINE":
            detail["control_points"] = [[round(float(p[0]), 4), round(float(p[1]), 4)]
                                        for p in e.control_points]
        elif t == "ELLIPSE":
            c = e.dxf.center
            detail["center"] = [c.x, c.y]
            detail["major_axis"] = [e.dxf.major_axis.x, e.dxf.major_axis.y]
            detail["ratio"] = float(e.dxf.ratio)
        elif t == "POINT":
            p = e.dxf.location
            detail["location"] = [p.x, p.y]
        else:
            return None
    except Exception as ex:
        detail["error"] = str(ex)
    return Entity(type=t, text=text, bbox=[], confidence=0.9, source="ezdxf",
                  detail=detail, needs_review=needs_review)


def _walk_dxf_space(space: Any, max_depth: int = MAX_BLOCK_DEPTH
                    ) -> tuple[list[Entity], dict[str, int], dict[str, Any]]:
    """遍历一个 DXF 空间：INSERT 经 virtual_entities() 递归展开（含嵌套块/ATTRIB）。"""
    entities: list[Entity] = []
    counts: dict[str, int] = {}
    block_stats: dict[str, Any] = {"inserts": 0, "expanded": 0, "max_depth": 0, "blocks": []}
    blocks: set[str] = set()

    def visit(ent: Any, depth: int, block: str) -> None:
        t = ent.dxftype()
        counts[t] = counts.get(t, 0) + 1
        if t == "INSERT":
            block_stats["inserts"] += 1
            name = str(getattr(ent.dxf, "name", "") or "")
            blocks.add(name)
            block_stats["max_depth"] = max(block_stats["max_depth"], depth)
            if depth < max_depth:
                try:
                    subs = list(ent.virtual_entities())
                except Exception:
                    subs = []
                for sub in subs:
                    visit(sub, depth + 1, name)
                block_stats["expanded"] += 1
            try:
                for att in (getattr(ent, "attribs", None) or []):
                    visit(att, depth, name)
            except Exception:
                pass
            return
        if t not in _STRUCTURED_TYPES:
            return
        obj = _entity_from_dxf(ent, block)
        if obj is not None:
            entities.append(obj)

    for e in space:
        visit(e, 0, "")
    block_stats["blocks"] = sorted(blocks)
    return entities, counts, block_stats


def _dxf_overlay(entities: list[Entity], out_path: str) -> None:
    """按解析出的实体绘制简单线框 overlay（LINE / 圆 / 多段线 / 文字）。"""
    from PIL import Image, ImageDraw, ImageFont

    pts: list[tuple[float, float]] = []

    def add(x: float, y: float) -> None:
        pts.append((float(x), float(y)))

    for e in entities:
        d = e.detail
        if e.type == "LINE":
            s, t = d.get("start"), d.get("end")
            if s and t:
                add(*s); add(*t)
        elif e.type in ("CIRCLE", "ARC"):
            c, r = d.get("center"), d.get("radius")
            if c and r is not None:
                add(c[0] - r, c[1] - r); add(c[0] + r, c[1] + r)
        elif e.type in ("TEXT", "MTEXT", "ATTRIB"):
            ins = d.get("insert")
            if ins:
                add(*ins)
        elif e.type in ("LWPOLYLINE", "POLYLINE", "SPLINE"):
            for p in (d.get("points") or d.get("control_points") or []):
                add(*p)
        elif e.type == "ELLIPSE":
            c = d.get("center")
            if c:
                add(*c)

    if not pts:
        pts = [(0.0, 0.0), (1.0, 1.0)]
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    x0, x1, y0, y1 = min(xs), max(xs), min(ys), max(ys)
    w, h = 1400, max(700, int(1400 * max(1.0, (y1 - y0) / max(1e-9, x1 - x0))))
    img = Image.new("RGB", (w, h), "white")
    draw = ImageDraw.Draw(img)
    pad = 40
    s = min((w - 2 * pad) / max(1e-9, x1 - x0), (h - 2 * pad) / max(1e-9, y1 - y0))

    def pt(x: float, y: float) -> tuple[int, int]:
        return (int(pad + (x - x0) * s), int(h - pad - (y - y0) * s))

    try:
        font = ImageFont.load_default()
    except Exception:
        font = None

    for e in entities:
        d = e.detail
        color = "#e45756" if e.needs_review else "#222222"
        try:
            if e.type == "LINE" and d.get("start") and d.get("end"):
                draw.line([pt(*d["start"]), pt(*d["end"])], fill=color, width=2)
            elif e.type in ("CIRCLE", "ARC") and d.get("center") and d.get("radius") is not None:
                c, r = d["center"], float(d["radius"])
                draw.ellipse([pt(c[0] - r, c[1] + r), pt(c[0] + r, c[1] - r)],
                             outline=color, width=2)
            elif e.type in ("LWPOLYLINE", "POLYLINE", "SPLINE"):
                pl = d.get("points") or d.get("control_points") or []
                if len(pl) >= 2:
                    draw.line([pt(*p) for p in pl], fill="#222222", width=2)
            elif e.type in ("TEXT", "MTEXT", "ATTRIB") and d.get("insert"):
                draw.text(pt(*d["insert"]), (e.text or "")[:80], fill="#2b6cb0", font=font)
        except Exception:
            continue
    Path(out_path).parent.mkdir(parents=True, exist_ok=True)
    img.save(out_path)


def _dxf_page(page: int, kind: str, entities: list[Entity], counts: dict[str, int],
              block_stats: dict[str, Any], overlay: str | None) -> dict[str, Any]:
    mismatches = []
    for e in entities:
        if e.type == "DIMENSION" and isinstance(e.detail, dict) and e.detail.get("dimension_mismatch"):
            mm = dict(e.detail["dimension_mismatch"])
            mm["layer"] = e.detail.get("layer", "")
            mm["block"] = e.detail.get("block", "")
            mismatches.append(mm)
    dim_total = sum(1 for e in entities if e.type == "DIMENSION")
    return {
        "page": page,
        "kind": kind,
        "entity_counts": counts,
        "block_stats": block_stats,
        "entities": [e.to_dict() for e in entities],
        "overlay": overlay,
        "numeric_gate": {
            "checked": dim_total,
            "mismatch": len(mismatches),
            "mismatches": mismatches,
        },
        "needs_review": any(e.needs_review for e in entities) or bool(mismatches),
        "review_reason": (
            f"检出 {len(mismatches)} 处尺寸文字与几何测量不一致（疑似假尺寸），须回看原图" if mismatches
            else "存在无文字或未测出值的 DIMENSION 实体，需回看原图"
            if any(e.needs_review for e in entities) else ""
        ),
    }


def _read_dxf(path: str, overlay: str | None, pages: list[int] | None = None) -> DrawingResult:
    try:
        import ezdxf  # type: ignore
    except Exception as e:
        raise RuntimeError("DXF 读取需要 ezdxf（MIT），请先安装：pip install ezdxf") from e
    doc = ezdxf.readfile(path)

    built: list[dict[str, Any]] = []
    ent, counts, bstats = _walk_dxf_space(doc.modelspace())
    ov = overlay
    if overlay and pages and len(pages) > 1:
        p = Path(overlay)
        ov = str(p.with_name(f"{p.stem}_p1{p.suffix}"))
    built.append(_dxf_page(1, "modelspace", ent, counts, bstats, ov))

    for layout in doc.layouts:
        if layout.name.lower() == "model":
            continue
        lents, lcounts, lstats = _walk_dxf_space(layout)
        if not lents and not lcounts:
            continue
        pno = len(built) + 1
        lov = None
        if overlay:
            p = Path(overlay)
            lov = str(p.with_name(f"{p.stem}_p{pno}{p.suffix}")) if (pages is None or len(pages) > 1) else overlay
        built.append(_dxf_page(pno, f"paperspace:{layout.name}", lents, lcounts, lstats, lov))

    if pages:
        total = len(built)
        for p in pages:
            if p < 1 or p > total:
                raise ValueError(f"DXF 页码越界：{p}（共 {total} 页：modelspace + paperspace）")
        selected = [b for b in built if b["page"] in pages]
    else:
        selected = built

    # overlay 只画选中的页
    if overlay:
        for b in selected:
            if b.get("overlay"):
                src_entities = [Entity(
                    type=e["type"], text=e.get("text", ""),
                    detail=e.get("detail", {}), needs_review=e.get("needs_review", False),
                ) for e in b["entities"]]
                _dxf_overlay(src_entities, b["overlay"])

    result = DrawingResult(source=path, kind="dxf", engines={"ezdxf": "installed"})
    result.pages = selected
    return result


def read_drawing(
    path: str,
    pages: list[int] | None = None,
    dpi: int = 200,
    overlay: str | None = None,
    bubbler_path: str | None = None,
    use_bubbler: bool = True,
    convert_dwg: bool = True,
) -> DrawingResult:
    ext = Path(path).suffix.lower()
    engine = _bubbler_engine(bubbler_path, use_bubbler)
    if ext == ".dwg":
        if convert_dwg:
            try:
                conv = convert_dwg_to_dxf(path)
            except RuntimeError as e:
                tools = external_dwg_tools()
                guidance = list(DWG_GUIDANCE)
                if tools:
                    guidance.append(f"已探测到外部工具但转换失败：{e}")
                return DrawingResult(
                    source=path, kind="dwg", unsupported=True,
                    guidance=guidance,
                    warnings=["未读取 DWG；未臆造图纸内容"],
                )
            try:
                result = _read_dxf(conv.dxf_path, overlay, pages)
            finally:
                shutil.rmtree(conv.workdir, ignore_errors=True)
            result.source = path
            result.kind = "dwg"
            result.engines["dwg_converter"] = conv.engine
            result.warnings.append(
                f"DWG 经 {conv.engine} 转换为 DXF 后解析；转换可能丢失代理对象、自定义字体或"
                "注释性尺寸，关键尺寸请回原图核对。")
            return result
        return DrawingResult(
            source=path, kind="dwg", unsupported=True,
            guidance=list(DWG_GUIDANCE),
            warnings=["未尝试读取 DWG（convert_dwg=False）；未臆造图纸内容"],
        )
    if ext in (".pdf",):
        result = _read_pdf_pages(path, pages, dpi, overlay, engine)
    elif ext in (".png", ".jpg", ".jpeg", ".bmp", ".tif", ".tiff", ".webp"):
        result = _read_image(path, dpi, overlay, engine)
    elif ext == ".dxf":
        result = _read_dxf(path, overlay, pages)
    else:
        raise ValueError(f"不支持的图纸格式：{ext}；支持 pdf/图片/dxf，DWG 需先转换")
    if not engine.get("available") and use_bubbler:
        result.warnings.append(f"The-Bubbler 不可用：{engine.get('reason')}；已降级为低置信度路径")
    return result
