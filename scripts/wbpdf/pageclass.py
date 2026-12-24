# -*- coding: utf-8 -*-
"""逐页判型器 —— 解决混合型 PDF 的判型失效问题。

背景：classify() 是整本单标签（抽样若干页聚合四特征），对"图片页 + 方正字形页 +
文本层页共存"的混合 PDF 会把单一标签强加给全书，导致非方正页走错解码分支。

本模块对【每一页】独立判定，输出页级分流映射。判定规则：
  FZ      —— 检出 FzBookMaker 且无 ToUnicode（四特征中字体名 + 无映射为主判据）
  IMAGE   —— 文本量极低（< 40 字符），无论图片覆盖与否，都需走 OCR
  TEXT    —— 文本层充足且无方正字体，可直接抽取

注意：本模块只读，不改动源 PDF；判定结果是确定性的，不依赖运行时 AI 推断。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .classify import PDFKind, _has_tounicode, _is_cff_subset, _is_custom_encoding

FZ_MARK = "FzBookMaker"
MIN_TEXT_CHARS = 40


@dataclass
class PageVerdict:
    """单页判型结果。"""

    page: int                    # 1-based 页码
    kind: PDFKind
    text_chars: int = 0
    has_fz: bool = False
    no_tounicode: bool = False
    feature_score: int = 0       # 四特征命中数
    image_ratio: float = 0.0     # 图片覆盖面积占比 0~1

    @property
    def needs_ocr(self) -> bool:
        return self.kind == PDFKind.SCANNED


@dataclass
class PageMap:
    """整本页级分流映射。"""

    path: str
    total_pages: int
    pages: list[PageVerdict] = field(default_factory=list)

    def counts(self) -> dict[str, int]:
        out = {k.value: 0 for k in PDFKind}
        for p in self.pages:
            out[p.kind.value] += 1
        return out

    def is_mixed(self) -> bool:
        """出现两种及以上页型即为混合型。"""
        return len([v for v in self.counts().values() if v > 0]) >= 2

    def pages_of(self, kind: PDFKind) -> list[int]:
        """返回指定页型的 1-based 页码列表。"""
        return [p.page for p in self.pages if p.kind == kind]

    def report(self) -> str:
        c = self.counts()
        lines = [
            f"文件：{self.path}",
            f"总页数：{self.total_pages}",
            f"页型分布：方正字形 {c[PDFKind.FZBOOKMAKER.value]} / "
            f"文本层 {c[PDFKind.TEXT.value]} / 图片需OCR {c[PDFKind.SCANNED.value]}",
            f"混合型：{'是' if self.is_mixed() else '否'}",
        ]
        if self.is_mixed():
            for kind in PDFKind:
                nums = self.pages_of(kind)
                if nums:
                    shown = ", ".join(str(x) for x in nums[:12])
                    more = f" …(+{len(nums)-12})" if len(nums) > 12 else ""
                    lines.append(f"  {kind.value}: {shown}{more}")
        return "\n".join(lines)


def classify_page(doc: Any, pno: int) -> PageVerdict:
    """对单页判型（pno 为 0-based 索引）。"""
    pg = doc[pno]
    try:
        text = pg.get_text("text").strip()
    except Exception:
        text = ""
    nchar = len(text)

    has_fz = False
    no_tu = False
    score = 0
    try:
        fonts = pg.get_fonts(full=True)
    except Exception:
        fonts = []
    feat = {"font_name": False, "cff_subset": False,
            "custom_encoding": False, "no_tounicode": False}
    for f in fonts:
        xref, basefont = f[0], f[3] or ""
        if FZ_MARK not in basefont:
            continue
        feat["font_name"] = True
        has_fz = True
        if _is_cff_subset(doc, xref):
            feat["cff_subset"] = True
        if _is_custom_encoding(doc, xref):
            feat["custom_encoding"] = True
        if not _has_tounicode(doc, xref):
            feat["no_tounicode"] = True
            no_tu = True
    score = sum(1 for v in feat.values() if v)

    # 判定优先级：方正字形 > 图片/低文本 > 文本层
    if has_fz and no_tu and score >= 2:
        kind = PDFKind.FZBOOKMAKER
    elif nchar < MIN_TEXT_CHARS:
        kind = PDFKind.SCANNED
    else:
        kind = PDFKind.TEXT

    # 图片覆盖占比（仅作诊断，不参与判定）
    img_ratio = 0.0
    try:
        area = abs(pg.rect.width * pg.rect.height)
        if area > 0:
            cover = 0.0
            for im in pg.get_image_info(xrefs=False):
                bb = im.get("bbox")
                if bb:
                    cover += abs((bb[2] - bb[0]) * (bb[3] - bb[1]))
            img_ratio = min(1.0, cover / area)
    except Exception:
        pass

    return PageVerdict(
        page=pno + 1, kind=kind, text_chars=nchar, has_fz=has_fz,
        no_tounicode=no_tu, feature_score=score, image_ratio=round(img_ratio, 2),
    )


def classify_pages(doc: Any, path: str = "") -> PageMap:
    """对整本 PDF 逐页判型，返回页级分流映射。"""
    pm = PageMap(path=path, total_pages=doc.page_count)
    for pno in range(doc.page_count):
        pm.pages.append(classify_page(doc, pno))
    return pm
