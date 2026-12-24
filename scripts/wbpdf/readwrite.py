# -*- coding: utf-8 -*-
"""读写编辑统一入口 —— 把判型、解码、落格、比对串成可调用的工作流，
并提供安全写回（备份 + 差异登记 + 不推断）。

对应核对指南第 8 节复核规范：
  · 改动前备份 CSV（.bak_<简述>）；
  · 差异登记编号 E-xx，写清原页值/库内值/证据/处置/状态；
  · 只按标准收录，不做推断。
"""
from __future__ import annotations

import csv
import json
import shutil
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from .classify import classify, PDFKind
from .compare import CompareResult, multiset_compare
from .glyph import GlyphDecoder, GlyphDictionary
from .table import TableGrid, extract_table


@dataclass
class ReadReport:
    """一次读取的完整结果。"""

    pdf: str
    kind: str
    classification_report: str
    pages_read: int = 0
    text: str = ""
    tables: list[TableGrid] = field(default_factory=list)
    decode_stats: list[str] = field(default_factory=list)

    def summary(self) -> str:
        return (f"文件：{self.pdf}\n判型：{self.kind}\n"
                f"读取页数：{self.pages_read}\n表格数：{len(self.tables)}\n"
                f"文本字符：{len(self.text)}")


def read_pdf(
    pdf_path: str,
    glyph_dict_path: str | None = None,
    pages: list[int] | None = None,
    with_tables: bool = False,
) -> ReadReport:
    """统一读取入口：按判型自动选择抽取策略。

    Args:
        pdf_path: PDF 路径。
        glyph_dict_path: 字形字典路径；方正型必填，其余可选。
        pages: 指定 0-based 页号；None 为全部。
        with_tables: 是否同时落格提取表格（仅方正型有意义）。
    """
    import pymupdf

    doc = pymupdf.open(pdf_path)
    cls = classify(doc)
    report = ReadReport(pdf=pdf_path, kind=cls.kind.value,
                        classification_report=cls.report())

    if cls.kind == PDFKind.FZBOOKMAKER:
        if not glyph_dict_path:
            doc.close()
            raise ValueError("方正书版型 PDF 必须提供字形字典 glyph_dict_path")
        gd = GlyphDictionary.from_file(glyph_dict_path)
        ok, cov = gd.check_digits()
        if not ok:
            doc.close()
            raise ValueError(f"字形字典数字覆盖不足，无法保证数值保真：{cov}")
        dec = GlyphDecoder(doc, gd)
        targets = pages if pages is not None else list(range(doc.page_count))
        chunks = []
        for idx in targets:
            if idx < 0 or idx >= doc.page_count:
                continue
            txt, stat = dec.decode_page_text(idx)
            chunks.append(f"\n===== 第 {idx + 1} 页 =====\n{txt}")
            report.decode_stats.append(stat.report())
            if with_tables:
                tg = extract_table(pdf_path, idx, dec)
                if tg:
                    report.tables.append(tg)
            report.pages_read += 1
        report.text = "".join(chunks)

    elif cls.kind == PDFKind.TEXT:
        targets = pages if pages is not None else list(range(doc.page_count))
        chunks = []
        for idx in targets:
            if 0 <= idx < doc.page_count:
                chunks.append(f"\n===== 第 {idx + 1} 页 =====\n{doc[idx].get_text('text')}")
                report.pages_read += 1
        report.text = "".join(chunks)

    else:  # SCANNED
        report.text = (
            "[扫描/图片版 PDF] 无可用文本层。\n"
            "建议接入 OCR：端侧 Indra / PP-OCRv6（批量、隐私），"
            "或云端 PaddleOCR-VL / OXR（复杂版面）。"
        )

    doc.close()
    return report


def export_markdown(report: ReadReport, out_path: str | Path) -> None:
    """导出为 Markdown（含判型说明与解码统计）。"""
    lines = [
        f"# PDF 读取报告：{Path(report.pdf).name}",
        "",
        "## 判型",
        "```",
        report.classification_report,
        "```",
        "",
        f"- 读取页数：{report.pages_read}",
        f"- 表格数：{len(report.tables)}",
        "",
    ]
    if report.decode_stats:
        lines += ["## 解码统计", "```"]
        lines += report.decode_stats
        lines += ["```", ""]
    if report.tables:
        lines += ["## 表格（字形解码）"]
        for i, tg in enumerate(report.tables, 1):
            lines += [f"### 表 {i}（第 {tg.page + 1} 页）", ""]
            for row in tg.to_csv_rows():
                lines.append("| " + " | ".join(row) + " |")
            lines.append("")
    lines += ["## 正文", "", report.text]
    Path(out_path).write_text("\n".join(lines), encoding="utf-8")


def export_json(report: ReadReport, out_path: str | Path) -> None:
    """导出为 LLM-ready JSON。"""
    data = {
        "pdf": report.pdf,
        "kind": report.kind,
        "classification": report.classification_report,
        "pages_read": report.pages_read,
        "decode_stats": report.decode_stats,
        "tables": [
            {"page": tg.page + 1, "rows": tg.to_csv_rows(),
             "bbox": list(tg.bbox) if tg.bbox else []}
            for tg in report.tables
        ],
        "text": report.text,
    }
    Path(out_path).write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def export_csv(table: TableGrid, out_path: str | Path) -> None:
    """导出单张表为 CSV。"""
    with open(out_path, "w", newline="", encoding="utf-8-sig") as fp:
        csv.writer(fp).writerows(table.to_csv_rows())


def append_diff_log(
    log_path: str | Path,
    diffs: CompareResult,
    note: str = "",
    operator: str = "wbpdf",
) -> str:
    """把比对差异登记为 E-xx 编号的核对记录（追加，不覆盖）。"""
    log = Path(log_path)
    log.parent.mkdir(parents=True, exist_ok=True)
    existing = 0
    if log.exists():
        with open(log, encoding="utf-8-sig") as fp:
            for row in csv.reader(fp):
                if row and row[0].startswith("E-"):
                    try:
                        existing = max(existing, int(row[0][2:]))
                    except ValueError:
                        pass
    ts = datetime.now().strftime("%Y-%m-%d %H:%M")
    rows = []
    for v in diffs.only_in_source:
        existing += 1
        rows.append([f"E-{existing:02d}", ts, "原页有/库内漏录", v, "", note, "待复核", operator])
    for v in diffs.only_in_target:
        existing += 1
        rows.append([f"E-{existing:02d}", ts, "库内有/原页无据", "", v, note, "待复核", operator])
    if rows:
        is_new = not log.exists()
        with open(log, "a", newline="", encoding="utf-8-sig") as fp:
            w = csv.writer(fp)
            if is_new:
                w.writerow(["编号", "时间", "类型", "原页值", "库内值", "证据/备注", "状态", "操作者"])
            w.writerows(rows)
    return f"登记 {len(rows)} 条差异到 {log}"


def safe_write_csv(path: str | Path, rows: list[list[str]], backup_tag: str = "") -> str:
    """安全写回 CSV：写入前先备份为 .bak_<tag>，返回备份路径。"""
    p = Path(path)
    if not p.exists():
        raise FileNotFoundError(f"待改文件不存在：{p}")
    tag = backup_tag or datetime.now().strftime("%Y%m%d_%H%M%S")
    bak = p.with_suffix(p.suffix + f".bak_{tag}")
    shutil.copy2(p, bak)
    with open(p, "w", newline="", encoding="utf-8-sig") as fp:
        csv.writer(fp).writerows(rows)
    return f"已备份至 {bak}，并写回 {p}"
