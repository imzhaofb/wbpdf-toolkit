# -*- coding: utf-8 -*-
"""溯源审计：从 PDF 原页重抽表格，逐行核对 CSV 值。

输入契约：
  - PDF：原始标准文件（文本页 / 方正字形页均可，后者需 --dict）。
  - CSV：每行一个待核对记录。
  - 页码列：可为纯数字，也可含 ``PDF p.13`` / ``第13页``；取首个匹配页码。
  - 键列：可重复传入多个；同一表格行必须同时满足所有键列。
  - 值列：只与同一表格行中的单元格严格比较（允许尾注 ``*`` 与全/半角差异）。

选型说明：
  - pandas 为 BSD-3-Clause，功能足够，但本模块只需读取 CSV 与输出 JSON/CSV，
    使用标准库 csv 可避免新增运行时依赖，故不采用。
  - 表格重抽复用本技能既有 ``extract_tables_verbose``，保证与 dump/table 同一套
    方正解码、几何落格、合并格展开规则。
"""
from __future__ import annotations

import csv
import json
import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pymupdf

from .glyph import GlyphDecoder, GlyphDictionary
from .table import extract_tables_verbose, norm as _table_norm

_DASH = frozenset({"", "-", "--", "—", "–", "－", "/", "//", "/-", "-/", "／", "∕", "待补", "待人工核对"})
_PAGE_PATTERNS = (
    re.compile(r"PDF\s*p\.?\s*(\d{1,5})", re.I),
    re.compile(r"(?<![A-Za-z])p\.?\s*(\d{1,5})", re.I),
    re.compile(r"第\s*(\d{1,5})\s*页"),
)


def _clean(value: Any) -> str:
    if value is None:
        return ""
    text = unicodedata.normalize("NFKC", str(value)).strip()
    return _table_norm(text)


def _value(value: Any) -> str:
    text = _clean(value)
    return text.rstrip("*＊")


def _key_tokens(value: Any) -> list[str]:
    text = _clean(value)
    if not text:
        return []
    return [t for t in re.split(r"[-－—]", text) if t]


_NUM = r"[-+]?\d+(?:\.\d+)?"
_RANGE_SPLIT = re.compile(r"(?:[~～＞<>≥≤]|(?<=\d)-(?=\d))")


def _value_matches(expected: str, cell: str) -> bool:
    """严格相等，或数值与区间端点相等（1173/1176 单值，3880.2 区间下限/上限）。"""
    if expected == cell:
        return True
    if not re.fullmatch(_NUM, expected):
        return False
    tokens = [t for t in _RANGE_SPLIT.split(cell) if t]
    return any(re.fullmatch(_NUM, t) and t == expected for t in tokens)


def parse_page(value: Any) -> int | None:
    """从页码列解析 1-based 页码；失败返回 None。"""
    text = unicodedata.normalize("NFKC", str(value or "")).strip()
    if text.isdigit():
        return int(text)
    for pattern in _PAGE_PATTERNS:
        m = pattern.search(text)
        if m:
            return int(m.group(1))
    return None


def resolve_column(headers: list[str], requested: str) -> str:
    """支持精确列名，也支持用前缀/规范化名定位（如 Rm_min 定位 Rm_min\\nMPa）。"""
    if requested in headers:
        return requested
    r = _clean(requested).lower()
    matches = [h for h in headers if _clean(h).lower().startswith(r)]
    if len(matches) == 1:
        return matches[0]
    if len(matches) > 1:
        raise ValueError(f"列名 {requested!r} 匹配多个字段：{matches}")
    matches = [h for h in headers if r in _clean(h).lower()]
    if len(matches) == 1:
        return matches[0]
    raise ValueError(f"CSV 中找不到列 {requested!r}；可用列：{headers}")


@dataclass
class Candidate:
    table: int
    row: int
    match: str
    cells: list[str]

    def to_dict(self) -> dict[str, Any]:
        return {"table": self.table, "row": self.row, "match": self.match, "cells": self.cells}


@dataclass
class AuditRowResult:
    row: int
    page: int | None
    keys: list[str]
    expected: str
    status: str                      # hit | miss | skipped
    reason: str = ""
    table: int | None = None
    table_row: int | None = None
    cell: str = ""
    candidates: list[Candidate] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "row": self.row, "page": self.page, "keys": self.keys,
            "expected": self.expected, "status": self.status, "reason": self.reason,
            "table": self.table, "table_row": self.table_row, "cell": self.cell,
            "candidates": [c.to_dict() for c in self.candidates],
        }


@dataclass
class AuditResult:
    pdf: str
    csv: str
    page_col: str
    key_cols: list[str]
    value_col: str
    rows: list[AuditRowResult] = field(default_factory=list)
    stats: dict[str, Any] = field(default_factory=dict)

    @property
    def hit_count(self) -> int:
        return sum(1 for r in self.rows if r.status == "hit")

    @property
    def miss_count(self) -> int:
        return sum(1 for r in self.rows if r.status == "miss")

    def to_dict(self) -> dict[str, Any]:
        return {
            "pdf": self.pdf,
            "csv": self.csv,
            "page_col": self.page_col,
            "key_cols": self.key_cols,
            "value_col": self.value_col,
            "stats": self.stats,
            "rows": [r.to_dict() for r in self.rows],
        }

    def report(self) -> str:
        s = self.stats
        lines = [
            f"审计：{self.hit_count}/{len(self.rows)} 命中，"
            f"{self.miss_count} 未命中，{s.get('skipped', 0)} 跳过",
            f"PDF：{self.pdf}",
            f"CSV：{self.csv}",
            f"列：页码={self.page_col} 键={self.key_cols} 值={self.value_col}",
        ]
        if self.miss_count:
            lines.append("未命中明细：")
            for r in self.rows:
                if r.status != "miss":
                    continue
                lines.append(f"  row {r.row} p{r.page} keys={r.keys} expected={r.expected} :: {r.reason}")
                for c in r.candidates[:3]:
                    lines.append(f"    候选 t{c.table} r{c.row} [{c.match}] {c.cells}")
        return "\n".join(lines)


def _keys_match(row_cells: list[str], key_values: list[str]) -> tuple[bool, str]:
    for key in key_values:
        tokens = _key_tokens(key)
        if not tokens:
            continue
        for token in tokens:
            if not any(token in cell for cell in row_cells):
                return False, f"键片段 {token!r} 不在同一行"
    return True, ""


def _find_in_page(
    tables: list[dict[str, Any]],
    key_values: list[str],
    expected: str,
) -> tuple[dict[str, Any] | None, int | None, int | None, str, list[Candidate]]:
    candidates: list[Candidate] = []
    for ti, table in enumerate(tables):
        grid = table["grid"]
        for ri, cells in enumerate(grid):
            norm_cells = [_clean(c) for c in cells]
            ok, why = _keys_match(norm_cells, key_values)
            if not ok:
                continue
            values = [_value(c) for c in norm_cells]
            ci = next((i for i, v in enumerate(values) if _value_matches(expected, v)), None)
            if ci is not None:
                return table, ri, ci, "", []
            candidates.append(Candidate(
                table=ti, row=ri, match="键命中/值不符",
                cells=[c for c in cells if str(c).strip()][:8],
            ))
    # 第二遍：值命中但键不完全一致，作为“漏收排查”线索。
    for ti, table in enumerate(tables):
        for ri, cells in enumerate(table["grid"]):
            values = [_value(c) for c in cells]
            if not any(_value_matches(expected, v) for v in values):
                continue
            norm_cells = [_clean(c) for c in cells]
            matched = [k for k in key_values if k and all(t in "".join(norm_cells) for t in _key_tokens(k))]
            candidates.append(Candidate(
                table=ti, row=ri, match=f"值命中/键仅部分匹配({len(matched)}/{len([k for k in key_values if k])})",
                cells=[c for c in cells if str(c).strip()][:8],
            ))
    return None, None, None, "同页表格中未找到键与值同时命中的行", candidates


def audit_pdf(
    pdf_path: str,
    csv_path: str,
    page_col: str,
    key_cols: list[str],
    value_col: str,
    dict_path: str | None = None,
    password: str | None = None,
) -> AuditResult:
    """逐行重抽原页并严格匹配；同页结果在一次运行内缓存。"""
    with open(csv_path, encoding="utf-8-sig", newline="") as fp:
        reader = csv.DictReader(fp)
        headers = reader.fieldnames or []
        source_rows = list(reader)
    if not headers:
        raise ValueError("CSV 无表头")

    page_c = resolve_column(headers, page_col)
    value_c = resolve_column(headers, value_col)
    key_cs = [resolve_column(headers, k) for k in key_cols]

    doc = pymupdf.open(pdf_path)
    if doc.needs_pass:
        if not password:
            doc.close()
            raise PermissionError("PDF 已加密，请提供 --password")
        if not doc.authenticate(password):
            doc.close()
            raise PermissionError("PDF 密码错误")
    decoder = None
    if dict_path:
        gd = GlyphDictionary.from_file(dict_path)
        decoder = GlyphDecoder(doc, gd)

    page_cache: dict[int, list[dict[str, Any]]] = {}
    results: list[AuditRowResult] = []
    for i, row in enumerate(source_rows, start=2):
        page = parse_page(row.get(page_c, ""))
        expected = _value(row.get(value_c, ""))
        keys = [_clean(row.get(k, "")) for k in key_cs]
        if page is None:
            results.append(AuditRowResult(i, None, keys, expected, "skipped",
                                          "页码列无法解析页码"))
            continue
        if not expected or expected in _DASH:
            results.append(AuditRowResult(i, page, keys, expected, "skipped",
                                          "值列为空或占位符"))
            continue
        if page < 1 or page > doc.page_count:
            results.append(AuditRowResult(i, page, keys, expected, "miss",
                                          f"页码超出 PDF 范围（共 {doc.page_count} 页）"))
            continue
        if page not in page_cache:
            res = extract_tables_verbose(
                pdf_path, page - 1, decoder=decoder, mode="auto", fill_merged=True,
            )
            page_cache[page] = [
                {
                    "index": ti,
                    "grid": [[str(c) for c in row] for row in t.grid],
                    "method": t.method,
                    "confidence": t.confidence,
                }
                for ti, t in enumerate(res.get("tables") or [])
            ]
        tables = page_cache[page]
        if not tables:
            results.append(AuditRowResult(i, page, keys, expected, "miss",
                                          "原页未抽出表格"))
            continue
        tab, tr, tc, reason, candidates = _find_in_page(tables, keys, expected)
        if tab is None:
            results.append(AuditRowResult(i, page, keys, expected, "miss",
                                          reason, candidates=candidates))
        else:
            results.append(AuditRowResult(
                i, page, keys, expected, "hit", "",
                table=tab.get("index"),
                table_row=tr, cell=tab["grid"][tr][tc] if tab.get("grid") else "",
            ))
    doc.close()

    stats = {
        "total": len(results),
        "hit": sum(1 for r in results if r.status == "hit"),
        "miss": sum(1 for r in results if r.status == "miss"),
        "skipped": sum(1 for r in results if r.status == "skipped"),
        "pages_extracted": len(page_cache),
        "tables_extracted": sum(len(v) for v in page_cache.values()),
    }
    return AuditResult(
        pdf=pdf_path, csv=csv_path, page_col=page_c,
        key_cols=key_cs, value_col=value_c, rows=results, stats=stats,
    )


def write_audit_json(result: AuditResult, out: str | Path) -> None:
    Path(out).write_text(
        json.dumps(result.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8"
    )


def write_audit_csv(result: AuditResult, out: str | Path) -> None:
    fields = ["row", "page", "keys", "expected", "status", "reason", "table", "table_row", "cell", "candidate"]
    with open(out, "w", encoding="utf-8-sig", newline="") as fp:
        writer = csv.DictWriter(fp, fieldnames=fields)
        writer.writeheader()
        for r in result.rows:
            if r.status == "hit":
                continue
            writer.writerow({
                "row": r.row, "page": r.page, "keys": " | ".join(r.keys),
                "expected": r.expected, "status": r.status, "reason": r.reason,
                "table": r.table if r.table is not None else "",
                "table_row": r.table_row if r.table_row is not None else "",
                "cell": r.cell,
                "candidate": "; ".join(
                    f"t{c.table}r{c.row}[{c.match}]" for c in r.candidates[:3]
                ),
            })
