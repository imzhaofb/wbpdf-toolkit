# -*- coding: utf-8 -*-
"""字形字典台账与保守自动匹配（v1.7.0，仅任务 A）。

设计目标：把"靠文件名猜字典"改为"可登记、可查询、可验证、保守自动匹配"。

三条铁律：
  1. 不修改 70 份源字典；台账是旁路派生文件（scripts/data/dict_registry.json）。
  2. 自动匹配只在【唯一高置信】时采用；低置信绝不静默采用，返回候选与原因。
  3. 匹配依据是 CFF 轮廓哈希集合的重叠，不是字体名、不是文件名、不是年份猜测。

台账字段 sha256 + mtime 自动生成；来源 PDF 路径在无用户映射时写"待补"；
维护人/复核人写"待人工核对"，不臆造。
"""
from __future__ import annotations

import gzip
import hashlib
import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

from .glyph import GlyphDictionary, GlyphDecoder

# ---- 匹配阈值（样张校准值，见模块末尾说明）---------------------------------
DEFAULT_THRESHOLDS: dict[str, float] = {
    "min_overlap": 30,        # 观测哈希重叠数下限（plan 初值 30）
    "min_observed_coverage": 0.95,  # top1 观测覆盖下限（plan 初值 0.95）
    "min_margin": 0.05,       # top1-top2 观测覆盖差下限（plan 初值 0.10，样张校准为 0.05）
}
UNKNOWN_SOURCE = "待补"
UNKNOWN_REVIEWER = "待人工核对"

_DATA_DIR = Path(__file__).resolve().parent.parent / "data"


# ---- 台账构建/加载 -----------------------------------------------------------
def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fp:
        for chunk in iter(lambda: fp.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _source_standard(dict_id: str, meta: dict) -> str:
    """从文件名/来源文本推断标准号；推断不出写"待补"，不猜测年份。"""
    m = re.search(r"fz_(\d+(?:_\d+)*)", dict_id)
    if m:
        return "GB/T " + m.group(1).replace("_", ".")
    text = str(meta.get("来源", "")) + " " + str(meta.get("适用范围", ""))
    m = re.search(r"(GB/?T\s*\d+(?:[.\-]\d+)*)", text)
    if m:
        return re.sub(r"\s+", " ", m.group(1))
    return UNKNOWN_SOURCE


def _build_entry(path: Path, source_path_override: str | None = None) -> dict:
    gd = GlyphDictionary.from_file(path)
    st = path.stat()
    meta = gd.meta
    pages_meta = meta.get("页数") if isinstance(meta.get("页数"), dict) else {}
    hashes = set(gd.h2c.keys())
    digits = {c: gd.coverage([c]).get(c, 0) for c in "0123456789"}
    entry = {
        "dict_id": path.stem,
        "path": source_path_override or str(path),
        "file": path.name,
        "sha256": _sha256(path),
        "size_bytes": st.st_size,
        "mtime": datetime.fromtimestamp(st.st_mtime, timezone.utc).isoformat(),
        "source_standard": _source_standard(path.stem, meta),
        "source_pdf_path": UNKNOWN_SOURCE,
        "source_url": UNKNOWN_SOURCE,
        "说明": meta.get("说明", ""),
        "来源": meta.get("来源", ""),
        "适用范围": meta.get("适用范围", ""),
        "生成时间": meta.get("生成时间", ""),
        "declared_pages": pages_meta,
        "digit_mode": meta.get("数字字形", "未声明"),
        "digit_note": meta.get("数字说明", ""),
        "revision": meta.get("修订", []),
        "char_count": len(gd.c2h),
        "hash_count": len(hashes),
        "digit_coverage_pages": digits,
        "hash_count_incl_variants": len(hashes),  # h2c 已含主哈希+其他哈希
        "maintainer": UNKNOWN_REVIEWER,
        "reviewer": UNKNOWN_REVIEWER,
    }
    return entry


def build_registry(data_dir: str | Path | None = None,
                   out_path: str | Path | None = None) -> dict:
    """扫描 data_dir 下全部 glyph_dict_*.json，生成台账（不修改源字典）。

    data_dir 默认 scripts/data。out_path 默认 <data_dir>/dict_registry.json。
    """
    ddir = Path(data_dir) if data_dir else _DATA_DIR
    files = sorted(ddir.glob("glyph_dict_*.json"))
    if not files:
        raise FileNotFoundError(f"未发现字形字典：{ddir}/glyph_dict_*.json")
    entries: dict[str, dict] = {}
    for f in files:
        entries[f.stem] = _build_entry(f)
    registry = {
        "schema_version": "1.0",
        "tool": "wbpdf-toolkit",
        "tool_version": "1.7.0",
        "built_at": datetime.now(timezone.utc).isoformat(),
        "data_dir": str(ddir),
        "count": len(entries),
        "source_pdf_mapping": UNKNOWN_SOURCE,
        "thresholds": dict(DEFAULT_THRESHOLDS),
        "dictionaries": entries,
    }
    op = Path(out_path) if out_path else ddir / "dict_registry.json"
    op.write_text(json.dumps(registry, ensure_ascii=False, indent=2), encoding="utf-8")
    return registry


def load_registry(path: str | Path | None = None) -> dict:
    """读取台账；path 省略则取 scripts/data/dict_registry.json。"""
    p = Path(path) if path else _DATA_DIR / "dict_registry.json"
    if not p.exists():
        raise FileNotFoundError(f"台账不存在：{p}（先运行 dict list --refresh 生成）")
    return json.loads(p.read_text(encoding="utf-8"))


def dict_info(dict_id: str, registry: dict | None = None,
              data_dir: str | Path | None = None) -> dict:
    """按 dict_id 或文件路径返回元数据。dict_id 可为 stem 或 .json 路径。"""
    reg = registry or load_registry()
    key = Path(dict_id).stem if str(dict_id).endswith(".json") else dict_id
    if key not in reg["dictionaries"]:
        raise KeyError(f"字典不存在：{dict_id}（可用 dict list 查看全部 {reg['count']} 份）")
    return reg["dictionaries"][key]


# ---- 哈希倒排索引 ------------------------------------------------------------
def _dict_hash_sets(registry: dict, data_dir: str | Path | None = None) -> dict[str, set[str]]:
    """从源字典读取每份字典的哈希集合（读源字典，不用台账缓存哈希）。"""
    ddir = Path(data_dir) if data_dir else Path(registry.get("data_dir", _DATA_DIR))
    out: dict[str, set[str]] = {}
    for did, ent in registry["dictionaries"].items():
        p = Path(ent["path"])
        if not p.is_absolute():
            p = ddir / p.name
        gd = GlyphDictionary.from_file(p)
        out[did] = set(gd.h2c.keys())
    return out


def index_hashes(registry: dict | None = None, data_dir: str | Path | None = None) -> tuple[dict, dict]:
    """构建哈希倒排索引：hash -> [dict_id,...]；返回 (index, hash_sets)。

    index 仅供查询；hash_sets 供 match_pdf 计算 dict_coverage。
    """
    reg = registry or load_registry()
    sets = _dict_hash_sets(reg, data_dir)
    idx: dict[str, list[str]] = {}
    for did, hs in sets.items():
        for h in hs:
            idx.setdefault(h, []).append(did)
    return idx, sets


def write_index(index: dict, out_path: str | Path | None = None) -> Path:
    """把倒排索引写成 json.gz（可选）。"""
    p = Path(out_path) if out_path else _DATA_DIR / "dict_hash_index.json.gz"
    with gzip.open(p, "wt", encoding="utf-8") as fp:
        json.dump(index, fp, ensure_ascii=False)
    return p


# ---- 观测哈希抽取 ------------------------------------------------------------
def observed_hashes(doc: Any, pages: Iterable[int] | None = None,
                    require_fz: bool = True) -> tuple[set[str], dict]:
    """从 PDF 抽取 FZ 页的轮廓哈希观测集合。

    pages 为 0-based 页索引（None=全部页）。require_fz=True 时只取判型为
    FZBOOKMAKER 的页；小字形页/纯文本页/扫描页不得冒充 FZ 证据。

    返回 (obs_hashes, diagnose)。diagnose 含 FZ 页数、非 FZ 页数、跳过原因。
    """
    from .classify import PDFKind
    from .pageclass import classify_page

    if pages is None:
        pages = range(doc.page_count)
    fz_pages: list[int] = []
    skipped: dict[str, int] = {}
    for pno in pages:
        verdict = classify_page(doc, pno)
        if verdict.kind == PDFKind.FZBOOKMAKER and verdict.has_fz and verdict.no_tounicode:
            fz_pages.append(pno)
        else:
            skipped[verdict.kind.value] = skipped.get(verdict.kind.value, 0) + 1
    diag = {
        "requested_pages": len(list(pages)) if not isinstance(pages, range) else doc.page_count,
        "fz_pages": len(fz_pages),
        "skipped_pages": skipped,
        "fz_page_numbers": [p + 1 for p in fz_pages],
    }
    obs: set[str] = set()
    if fz_pages:
        dec = GlyphDecoder(doc, GlyphDictionary())  # 空字典即可：哈希独立于字典内容
        for pno in fz_pages:
            for g in dec.page_glyphs(pno):
                if g.get("is_fz") and g.get("hash"):
                    obs.add(g["hash"])
    diag["observed_hash_count"] = len(obs)
    return obs, diag


# ---- 保守匹配 ----------------------------------------------------------------
def match_pdf(pdf: str | Path, pages: str | None = None,
              registry: dict | None = None, data_dir: str | Path | None = None,
              thresholds: dict | None = None) -> dict:
    """对目标 PDF 做保守字典匹配。

    pages 采用 1-based "1,5-7" 语法（None=全部页）。
    返回 dict：selected(dict_id 或 None)、accepted、candidates(top5)、
    reasons、thresholds、diagnose。绝不静默采用低置信候选。
    """
    import pymupdf
    from .doc import parse_pages

    reg = registry or load_registry()
    th = dict(DEFAULT_THRESHOLDS)
    if thresholds:
        th.update(thresholds)
    doc = pymupdf.open(str(pdf))
    try:
        pno_list = parse_pages(pages, doc.page_count) if pages else None
        obs, diag = observed_hashes(doc, pno_list)
    finally:
        doc.close()

    hash_sets = _dict_hash_sets(reg, data_dir)
    candidates: list[dict] = []
    for did, hs in hash_sets.items():
        overlap = len(obs & hs)
        if overlap == 0:
            continue
        oc = overlap / len(obs) if obs else 0.0
        dc = overlap / len(hs) if hs else 0.0
        candidates.append({
            "dict_id": did,
            "path": reg["dictionaries"][did]["path"],
            "source_standard": reg["dictionaries"][did]["source_standard"],
            "overlap_count": overlap,
            "observed_coverage": round(oc, 6),
            "dict_coverage": round(dc, 6),
            "dict_hash_count": len(hs),
        })
    candidates.sort(key=lambda c: (-c["observed_coverage"], -c["overlap_count"],
                                   -c["dict_coverage"], c["dict_id"]))

    reasons: list[str] = []
    selected = None
    flags: dict[str, Any] = {}
    if diag["fz_pages"] == 0:
        reasons.append("目标页非 FZ 字形页（扫描/纯文本页），不构成字典匹配证据")
    elif len(obs) < th["min_overlap"]:
        reasons.append(f"观测字形不足：{len(obs)} < {th['min_overlap']}（小字形页证据不足）")
    elif not candidates:
        reasons.append("无任何字典哈希重叠，疑似跨标准新字形或字典未覆盖")
    else:
        top1 = candidates[0]
        top2 = candidates[1] if len(candidates) > 1 else None
        margin = top1["observed_coverage"] - (top2["observed_coverage"] if top2 else 0.0)
        flags = {
            "top1": top1["dict_id"],
            "top1_observed_coverage": top1["observed_coverage"],
            "top1_overlap": top1["overlap_count"],
            "top2": top2["dict_id"] if top2 else None,
            "top2_observed_coverage": top2["observed_coverage"] if top2 else 0.0,
            "margin": round(margin, 6),
        }
        if top1["overlap_count"] < th["min_overlap"]:
            reasons.append(f"top1 重叠数不足：{top1['overlap_count']} < {th['min_overlap']}")
        if top1["observed_coverage"] < th["min_observed_coverage"]:
            reasons.append(
                f"top1 观测覆盖不足：{top1['observed_coverage']:.4f} < "
                f"{th['min_observed_coverage']}（字典未覆盖当前页全部观测字形）"
            )
        if margin < th["min_margin"]:
            reasons.append(
                f"top1/top2 区分度不足：margin={margin:.4f} < {th['min_margin']}"
                "（疑似跨标准共享轮廓，禁止自动采纳）"
            )
        if not reasons:
            selected = top1["dict_id"]
            flags["decision"] = "auto_selected_unique_high_confidence"

    return {
        "pdf": str(pdf),
        "pages": pages or "all",
        "accepted": selected is not None,
        "selected": selected,
        "candidates": candidates[:5],
        "thresholds": th,
        "reasons": reasons,
        "diagnose": diag,
        "flags": flags,
    }


def match_report(result: dict, out_path: str | Path | None = None) -> str:
    """把 match_pdf 结果转成人读报告；可选写 JSON。"""
    lines = [
        f"目标 PDF：{result['pdf']}",
        f"匹配页：{result['pages']}  FZ页={result['diagnose']['fz_pages']} "
        f"观测哈希={result['diagnose']['observed_hash_count']}",
        f"判定：{'自动采纳 ' + str(result['selected']) if result['accepted'] else '不采纳（需人工指定 --dict）'}",
        f"阈值：overlap>={result['thresholds']['min_overlap']} "
        f"obs_cov>={result['thresholds']['min_observed_coverage']} "
        f"margin>={result['thresholds']['min_margin']}",
        "候选 top5：",
    ]
    for i, c in enumerate(result["candidates"], 1):
        lines.append(
            f"  {i}. {c['dict_id']:32s} obs_cov={c['observed_coverage']:.4f} "
            f"overlap={c['overlap_count']:4d} dict_cov={c['dict_coverage']:.4f} "
            f"[{c['source_standard']}]"
        )
    if result["reasons"]:
        lines.append("未采纳原因：")
        for r in result["reasons"]:
            lines.append(f"  - {r}")
    text = "\n".join(lines)
    if out_path:
        Path(out_path).write_text(
            json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    return text


# ---- 阈值说明（样张校准，写入台账与文档）-----------------------------------
# plan 初值 margin>=0.10；实测样张 1175 p5 正确字典 obs_cov=1.0、次优 0.9466，
# margin=0.0534 < 0.10，若照搬初值会把正确字典误判为"区分度不足"。校准依据：
#   1) 正确字典在 1174/1175/1176 全本与页范围共 6 组样张中 obs_cov 恒为 1.0；
#   2) 次优候选均 <0.95（全本）或 <=0.9466（页范围），仍留有可区分间隙；
#   3) 保守底线保留：obs_cov>=0.95 且 overlap>=30 且 margin>=0.05 三条件同时满足
#      才自动采纳，任一不满足即非零退出并列候选。
# 该校准不改变"低置信绝不静默采用"的铁律。

__all__ = [
    "build_registry", "load_registry", "dict_info", "index_hashes", "write_index",
    "observed_hashes", "match_pdf", "match_report", "DEFAULT_THRESHOLDS",
]
