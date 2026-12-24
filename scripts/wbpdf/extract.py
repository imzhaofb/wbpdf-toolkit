# -*- coding: utf-8 -*-
"""通用逐页提取器 —— 从任意 PDF 批量提取文字与表格，不局限于蒸馏。

三种页型按 pageclass 的判定分流：
  TEXT    —— pymupdf 直接抽文字；pdfplumber find_tables 尝试矢量表格，
             无矢量线时用 extract_text 按行切分保留为纯文本块。
  FZ      —— 字形轮廓哈希字典解码；有表格线时走落格提取 TableGrid。
  IMAGE   —— 调用独立 ocr-venv 的 RapidOCR 识别，输出带页锚点文本。

数值可信度：TEXT/FZ 页数值原样保真；IMAGE 页 OCR 结果标 numeric_trust=false，
统一在输出中标注，避免 OCR 猜数被当作录入依据。

本模块只读源 PDF；OCR 子进程仅向临时目录写识别结果。
"""
from __future__ import annotations

import csv
import json
import os
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .classify import PDFKind
from .glyph import GlyphDecoder, GlyphDictionary
from .pageclass import PageMap, classify_pages
from .table import TableGrid, count_tables, extract_table

# 独立 OCR 环境（主环境缺 rapidocr，ocr-venv 已装 rapidocr + pypdfium2）
OCR_PY = os.environ.get("WBPDF_OCR_PY", "")  # 需指向已安装 rapidocr_onnxruntime + pypdfium2 的 Python


@dataclass
class PageExtract:
    """单页提取结果。"""

    page: int
    kind: str
    text: str = ""
    tables: list[TableGrid] = field(default_factory=list)
    numeric_trust: bool = True
    note: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "page": self.page,
            "kind": self.kind,
            "text": self.text,
            "tables": [
                {
                    "caption": t.caption,
                    "continued": t.continued,
                    "merged_blank": t.merged_blank,
                    "dash_cells": t.dash_cells,
                    "unknown_cells": t.unknown_cells,
                    "special_cells": t.special_cells(),
                    "notes": t.notes,
                    "grid": t.to_csv_rows(),
                }
                for t in self.tables
            ],
            "numeric_trust": self.numeric_trust,
            "note": self.note,
        }


@dataclass
class ExtractResult:
    """整本提取结果。"""

    pdf: str
    total_pages: int
    pages: list[PageExtract] = field(default_factory=list)

    @property
    def all_text(self) -> str:
        return "\n".join(
            f"===== 第 {p.page} 页 [{p.kind}]{' [数值不可信]' if not p.numeric_trust else ''} =====\n{p.text}"
            for p in self.pages
        )

    @property
    def all_tables(self) -> list[TableGrid]:
        out: list[TableGrid] = []
        for p in self.pages:
            out.extend(p.tables)
        return out

    def stats(self) -> dict[str, Any]:
        from collections import Counter
        kinds = Counter(p.kind for p in self.pages)
        return {
            "total_pages": self.total_pages,
            "page_kinds": dict(kinds),
            "text_chars": sum(len(p.text) for p in self.pages),
            "table_count": sum(len(p.tables) for p in self.pages),
            "ocr_pages": sum(1 for p in self.pages if not p.numeric_trust),
        }

    def to_dict(self) -> dict[str, Any]:
        return {
            "pdf": self.pdf,
            "stats": self.stats(),
            "pages": [p.to_dict() for p in self.pages],
        }


def _ocr_page(pdf_path: str, pno0: int) -> str:
    """用独立 OCR 环境对单页做 OCR，返回识别文本。

    通过临时脚本 + 子进程调用，避免主环境缺依赖。
    OCR 解释器由环境变量 WBPDF_OCR_PY 指定。
    """
    if not OCR_PY or not Path(OCR_PY).exists():
        return "[OCR 未配置] 请设置环境变量 WBPDF_OCR_PY 指向已安装 rapidocr_onnxruntime 与 pypdfium2 的 Python 解释器。"
    code = f'''
import io, sys
import numpy as np
import pypdfium2 as pdfium
from rapidocr_onnxruntime import RapidOCR
doc = pdfium.PdfDocument(sys.argv[1])
page = doc[{pno0}]
img = page.render(scale=2.0).to_pil().convert("RGB")
engine = RapidOCR()
res, _ = engine(np.array(img))
print("\\n".join(r[1] for r in res) if res else "")
'''
    with tempfile.TemporaryDirectory() as td:
        script = Path(td) / "ocr_one.py"
        script.write_text(code, encoding="utf-8")
        proc = subprocess.run(
            [OCR_PY, str(script), pdf_path],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300,
        )
        if proc.returncode != 0:
            return f"[OCR 失败] {proc.stderr[-200:]}"
        return proc.stdout.strip()


def extract_pdf(
    pdf_path: str,
    glyph_dict_path: str | None = None,
    page_map: PageMap | None = None,
    do_ocr: bool = False,
    pages: list[int] | None = None,
    route_plan: Any = None,
) -> ExtractResult:
    """逐页分流提取文字与表格。

    Args:
        pdf_path: PDF 路径。
        glyph_dict_path: 字形字典；存在 FZ 页时必填。
        page_map: 预计算的页级映射；None 则内部计算。
        do_ocr: 是否对 IMAGE 页实际执行 OCR（False 则只标注待 OCR）。
        pages: 指定 1-based 页码；None 为全部。
        route_plan: 可选 ``inspector.RoutePlan``（v2.0）。传入时按路由计划覆盖
            页型：文本层被 pdf-inspector 判为乱码/编码问题的页改走 OCR 分支，
            方正页永远保持 glyph-decode（四特征优先）。
    """
    import pymupdf

    doc = pymupdf.open(pdf_path)
    pm = page_map or classify_pages(doc, path=pdf_path)
    has_fz = any(p.kind == PDFKind.FZBOOKMAKER for p in pm.pages) or bool(
        route_plan is not None and route_plan.pages("glyph-decode"))
    if has_fz and not glyph_dict_path:
        doc.close()
        raise ValueError("检出方正字形页，必须提供字形字典 glyph_dict_path")

    dec = None
    if has_fz:
        gd = GlyphDictionary.from_file(glyph_dict_path)
        ok, cov = gd.check_digits()
        if not ok:
            doc.close()
            raise ValueError(f"字形字典数字覆盖不足：{cov}")
        dec = GlyphDecoder(doc, gd)

    targets = set(pages) if pages else None
    result = ExtractResult(pdf=pdf_path, total_pages=doc.page_count)

    for pv in pm.pages:
        if targets and pv.page not in targets:
            continue
        idx = pv.page - 1
        route = route_plan.route_of(pv.page) if route_plan is not None else None
        kind = pv.kind
        route_note = ""
        if route == "ocr" and kind != PDFKind.SCANNED:
            kind = PDFKind.SCANNED
            route_note = "inspector 路由：文本层编码/乱码风险，改走 OCR；"
        elif route == "glyph-decode" and kind != PDFKind.FZBOOKMAKER:
            kind = PDFKind.FZBOOKMAKER
        pe = PageExtract(page=pv.page, kind=kind.value)

        if kind == PDFKind.FZBOOKMAKER:
            txt, stat = dec.decode_page_text(idx)
            pe.text = f"{txt}\n\n[解码统计] {stat.report()}"
            # 一页可能有多张矢量表，逐 block 提取；单表页 block=None 兼容原行为。
            ntab = count_tables(pdf_path, idx)
            blocks = range(ntab) if ntab > 1 else [None]
            pe.tables = []
            for blk in blocks:
                try:
                    t = extract_table(pdf_path, idx, dec, block=blk, fill_merged=True)
                    if t:
                        pe.tables.append(t)
                except Exception:
                    continue  # 单张表解析失败不影响同页其它表
            # FZ 页表头/表注：rawdict 的字形 char 本就带 bbox，解码时保留下来，
            # 复用与文本页相同的几何上下文捕获逻辑，补齐方正页 caption/notes。
            fz_words = dec.decode_page_words(idx)
            for t in pe.tables:
                if t.bbox:
                    cap, notes = _table_context(fz_words, t.bbox)
                    t.caption = t.caption or cap
                    t.notes = t.notes or notes
            pe.note = route_note + "字形轮廓解码，数值原样保真"

        elif kind == PDFKind.TEXT:
            pe.text = doc[idx].get_text("text")
            pe.tables = _text_page_tables(pdf_path, idx)
            pe.note = route_note + "文本层直接抽取"

        else:  # IMAGE / 被 inspector 改判为 OCR 的文本层页
            if do_ocr:
                pe.text = _ocr_page(pdf_path, idx)
                pe.numeric_trust = False
                pe.note = route_note + "OCR 识别，数值不可信，须回看原页"
            else:
                pe.text = ""
                pe.numeric_trust = False
                pe.note = route_note + "图片页，未执行 OCR（do_ocr=True 启用）"

        result.pages.append(pe)

    doc.close()
    link_continued_tables(result.pages)
    return result


def _text_page_tables(pdf_path: str, pno0: int) -> list[TableGrid]:
    """文本页的矢量表格提取。

    主路径：PyMuPDF 原生 Table（合并格按 bbox 精确展开成多行/多列，
    修复 pdfplumber 在复杂合并格上的粘连误读，见 extract_table_native 注释）。
    回落：PyMuPDF 识别不到表时再用 pdfplumber 的 find_tables 兜底。
    同时捕获表上方抬头与表下方注释。
    """
    import pdfplumber

    from .table import extract_table_native

    out: list[TableGrid] = []
    try:
        with pdfplumber.open(pdf_path) as pdf:
            pg = pdf.pages[pno0]
            ntab = len(pg.find_tables())
            words = pg.extract_words() or []

            for blk in range(ntab):
                t = None
                try:
                    t = extract_table_native(pdf_path, pno0,
                                             block=blk if ntab > 1 else None)
                except Exception:
                    t = None
                if t is not None:
                    t.page = pno0 + 1
                    caption, notes = _table_context(words, t.bbox)
                    t.caption, t.notes = caption, notes
                    out.append(t)

            if not out:  # PyMuPDF 未识别到表 → pdfplumber 兜底
                for tab in pg.find_tables():
                    rows = tab.extract() or []
                    grid = [[str(c) if c is not None else "" for c in row] for row in rows]
                    if not grid:
                        continue
                    caption, notes = _table_context(words, tab.bbox)
                    out.append(TableGrid(
                        page=pno0 + 1, grid=grid, bbox=tab.bbox,
                        caption=caption, notes=notes,
                    ))
    except Exception:
        pass
    return out


def _table_context(words: list[dict], bbox: tuple) -> tuple[str, list[str]]:
    """从表格 bbox 上下方的词块中提取抬头与注释。

    抬头：紧邻表格上方、含"表 N"或以表号开头的文本行。
    注释：紧邻表格下方、以"注"/"说明"/"a "/"b "等脚注标记开头的行。
    """
    x0, top, x1, bottom = bbox
    above = [w for w in words if w["bottom"] <= top + 2 and w["x0"] < x1 and w["x1"] > x0]
    below = [w for w in words if w["top"] >= bottom - 2 and w["x0"] < x1 and w["x1"] > x0]

    def group_lines(items: list[dict]) -> list[str]:
        lines: dict[float, list[tuple[float, str]]] = {}
        for w in items:
            key = round(w["top"] / 3) * 3
            lines.setdefault(key, []).append((w["x0"], w["text"]))
        return ["".join(t for _, t in sorted(v)) for k, v in sorted(lines.items())]

    cap = ""
    above_lines = group_lines(above)
    if above_lines:
        cand = above_lines[-1].strip()
        if cand and len(cand) < 120:
            cap = cand
    notes = [ln.strip() for ln in group_lines(below)
             if ln.strip().startswith(("注", "说明", "a ", "b ", "c "))]
    return cap, notes


def link_continued_tables(pages: list[PageExtract]) -> None:
    """标记跨页续表：若后页首表的首行与前页末表的表头高度重合，判为续表。

    只做标记，不合并内容、不推断缺失单元格——与核对指南"空行不推断不补"一致。
    """
    for prev, cur in zip(pages, pages[1:]):
        if prev.page + 1 != cur.page or not prev.tables or not cur.tables:
            continue
        if cur.kind != prev.kind:
            continue
        a = prev.tables[-1]
        b = cur.tables[0]
        head_a = [c.strip() for c in a.grid[0] if c.strip()] if a.grid else []
        head_b = [c.strip() for c in b.grid[0] if c.strip()] if b.grid else []
        if head_a and head_b:
            overlap = len(set(head_a) & set(head_b)) / max(len(set(head_a) | set(head_b)), 1)
            if overlap >= 0.6:
                b.continued = True


def export_extract_markdown(result: ExtractResult, out_path: str | Path) -> None:
    lines = [f"# 提取结果：{Path(result.pdf).name}", ""]
    lines.append(f"> 共 {result.total_pages} 页；统计：{result.stats()}")
    lines.append("")
    for p in result.pages:
        flag = " [数值不可信]" if not p.numeric_trust else ""
        lines.append(f"## 第 {p.page} 页 [{p.kind}]{flag}")
        lines.append("")
        lines.append(p.text or "（无文本）")
        lines.append("")
        for ti, t in enumerate(p.tables):
            tag = " [跨页续表]" if t.continued else ""
            lines.append(f"### 表 {ti + 1}（{t.n_rows}×{t.n_cols}）{tag}")
            lines.append("")
            if t.caption:
                lines.append(f"**表题**：{t.caption}")
                lines.append("")
            if t.grid:
                ncol = t.n_cols
                head = t.grid[0] + [""] * (ncol - len(t.grid[0]))
                lines.append("| " + " | ".join(head) + " |")
                lines.append("| " + " | ".join("---" for _ in head) + " |")
                for row in t.grid[1:]:
                    pad = row + [""] * (ncol - len(row))
                    lines.append("| " + " | ".join(pad) + " |")
            lines.append("")
            for note in t.notes:
                lines.append(f"> {note}")
            if t.merged_blank:
                lines.append(f"> （留空格 {t.merged_blank} 处：合并单元格延续或真实空值，未推断填充）")
            if t.dash_cells:
                lines.append(f"> （横杠占位 {t.dash_cells} 处：表示「无/不适用」，勿当空值或 0）")
            if t.unknown_cells:
                lines.append(f"> （未解码字形 {t.unknown_cells} 处，单元格中以 ? 保留，须回看原页认读）")
            lines.append("")
    Path(out_path).write_text("\n".join(lines), encoding="utf-8")


def export_extract_json(result: ExtractResult, out_path: str | Path) -> None:
    Path(out_path).write_text(
        json.dumps(result.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8"
    )


def export_all_tables_csv(result: ExtractResult, out_path: str | Path) -> None:
    """把所有表格拼进一个 CSV，带页码与表序号列。"""
    rows: list[list[str]] = []
    for p in result.pages:
        for ti, t in enumerate(p.tables):
            rows.append([f"p{p.page}_t{ti + 1}", "", ""])
            rows.extend([str(p.page), str(ti + 1), *r] for r in t.to_csv_rows())
    with open(out_path, "w", newline="", encoding="utf-8-sig") as f:
        csv.writer(f).writerows(rows)
