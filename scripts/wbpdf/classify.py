# -*- coding: utf-8 -*-
"""判型分流器 —— 决定一份 PDF 走哪条读取路径。

这是工具的第一道闸门，直接来自《方正书版 PDF 字形解码核对指南》第 1 节：
四个特征必须【同时】满足才判为方正书版字形编码型；缺一则退回常规抽取。

判型结果决定后续全部处理策略，判错会导致数值表被 OCR 猜错或文本层乱码被误当成功。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from enum import Enum
from typing import Any


class PDFKind(str, Enum):
    """PDF 的三种处理类型。"""

    FZBOOKMAKER = "fzbookmaker-glyph"  # 方正书版字形编码：显示正常、复制乱码
    TEXT = "text"                      # 常规文本层：可直接抽取
    SCANNED = "scanned"                # 扫描/图片版：需 OCR


@dataclass
class Classification:
    """判型结果，含四特征逐项证据，便于复核。"""

    kind: PDFKind
    score: int                          # 命中特征数 0~4
    reasons: list[str] = field(default_factory=list)
    features: dict[str, bool] = field(default_factory=dict)
    data_fonts: list[str] = field(default_factory=list)
    recommendation: str = ""

    @property
    def needs_glyph_dict(self) -> bool:
        return self.kind == PDFKind.FZBOOKMAKER

    def report(self) -> str:
        lines = [
            f"判型：{self.kind.value}",
            f"命中特征：{self.score}/4",
        ]
        labels = {
            "font_name": "字体名含 FzBookMaker",
            "cff_subset": "字体为 Type1/CFF 子集",
            "custom_encoding": "Encoding 为 Custom（含 /Differences）",
            "no_tounicode": "无 ToUnicode（复制乱码）",
        }
        for key, label in labels.items():
            mark = "✓" if self.features.get(key) else "✗"
            lines.append(f"  [{mark}] {label}")
        for r in self.reasons:
            lines.append(f"  · {r}")
        if self.data_fonts:
            lines.append(f"  数据字体候选：{', '.join(self.data_fonts[:5])}")
        lines.append(f"  建议：{self.recommendation}")
        return "\n".join(lines)


def _has_tounicode(doc: Any, xref: int) -> bool:
    """判断字体是否带 ToUnicode CMap。"""
    try:
        tu = doc.xref_get_key(xref, "ToUnicode")
        return bool(tu and tu[0] != "null")
    except Exception:
        return False


def _is_custom_encoding(doc: Any, xref: int) -> bool:
    """判断字体 Encoding 是否含 /Differences（自定义编码）。"""
    try:
        enc = doc.xref_get_key(xref, "Encoding")
        if not enc or enc[0] == "null":
            return False
        if enc[0] == "xref":
            ex = int(enc[1].split()[0])
            obj = doc.xref_object(ex, compressed=False)
        else:
            obj = str(enc[1])
        return "/Differences" in obj
    except Exception:
        return False


def _is_cff_subset(doc: Any, xref: int) -> bool:
    """判断字体是否为 CFF/Type1C 子集。"""
    try:
        _, ext, _, buf = doc.extract_font(xref)
        return (ext or "").lower() in {"cff", "Type1C".lower()} or bool(buf and buf[:1] == b"\x01")
    except Exception:
        return False


def classify(doc: Any, page_index: int | None = None, sample_pages: int = 5) -> Classification:
    """对 PDF 判型。

    Args:
        doc: pymupdf.Document 对象。
        page_index: 指定检查某页；None 则抽取前后若干页作样本。
        sample_pages: 抽样页数上限（首尾均匀取样）。

    Returns:
        Classification，含四特征证据与处理建议。
    """
    import pymupdf  # noqa: F401  确保调用方已安装

    n = doc.page_count
    if n == 0:
        return Classification(PDFKind.SCANNED, 0, ["空文档"], recommendation="无法判型，按扫描件处理")

    if page_index is not None:
        pages = [max(0, min(page_index, n - 1))]
    else:
        if n <= sample_pages:
            pages = list(range(n))
        else:
            step = (n - 1) / max(1, sample_pages - 1)
            pages = sorted({int(round(i * step)) for i in range(sample_pages)})

    features = {"font_name": False, "cff_subset": False,
                "custom_encoding": False, "no_tounicode": False}
    reasons: list[str] = []
    data_fonts: list[str] = []
    text_chars_total = 0

    for pno in pages:
        pg = doc[pno]
        # 文本量：判断是否为扫描件
        try:
            text_chars_total += len(pg.get_text("text").strip())
        except Exception:
            pass

        found = False
        for f in pg.get_fonts(full=True):
            xref, _, basefont = f[0], f[2], f[3]
            name = basefont or ""
            if "FzBookMaker" not in name:
                continue
            found = True
            features["font_name"] = True
            data_fonts.append(name)
            if _is_cff_subset(doc, xref):
                features["cff_subset"] = True
            if _is_custom_encoding(doc, xref):
                features["custom_encoding"] = True
            if not _has_tounicode(doc, xref):
                features["no_tounicode"] = True
        if found:
            reasons.append(f"第 {pno + 1} 页检出 FzBookMaker 字体")

    score = sum(1 for v in features.values() if v)

    # 四条同时满足 => 方正书版字形编码型
    if score == 4:
        return Classification(
            PDFKind.FZBOOKMAKER, score, reasons, features, sorted(set(data_fonts)),
            "走字形轮廓哈希字典解码；禁止对数值表使用 OCR 或常规文本抽取",
        )

    # 非方正型：看文本量决定 text / scanned
    if text_chars_total < 40 * len(pages):
        return Classification(
            PDFKind.SCANNED, score,
            reasons + [f"样本页平均文本量偏低（{text_chars_total} 字符 / {len(pages)} 页）"],
            features, sorted(set(data_fonts)),
            "走 OCR 分支（端侧 Indra / PP-OCRv6，或云端 PaddleOCR-VL）",
        )

    return Classification(
        PDFKind.TEXT, score,
        reasons + [f"样本页文本量充足（{text_chars_total} 字符）"],
        features, sorted(set(data_fonts)),
        "直接抽取文本层，零 OCR；如含表格用 TableGrid 落格",
    )
