# -*- coding: utf-8 -*-
"""全文导出与检索（dump / find）。

设计取舍：
  - 文本层页使用项目已依赖的 PyMuPDF ``page.get_text()``。PyPI / GitHub 均标注
    AGPL-3.0 或 Artifex 商业双授权；不额外引入外部二进制。
  - 方正书版字形页复用 ``GlyphDecoder``，避免直接搜索 PDF 原始文本层时被伪 ASCII
    字形码误导。
  - 未采用 pdfgrep（GPL-2.0+）：它是独立命令行工具，无法复用本技能的方正解码，
    也难以统一页码、片段与 JSON 输出契约。
  - 图片页默认不 OCR；返回空文本并在 note / stats 中显式标注，避免臆造内容。
"""
from __future__ import annotations

import bisect
import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pymupdf

from .classify import PDFKind
from .glyph import GlyphDecoder, GlyphDictionary
from .pageclass import classify_page

_QUOTE_MAP = str.maketrans({
    "\u2018": "'", "\u2019": "'", "\u02bc": "'",
    "\u201c": '"', "\u201d": '"',
})


def _normalise_newlines(text: str) -> str:
    return str(text).replace("\r\n", "\n").replace("\r", "\n")


def fold_with_map(text: str) -> tuple[str, list[int]]:
    """返回（折叠文本, 折叠字符->原文下标）。

    折叠内容：NFKC、casefold、弯引号归一到 ASCII，连续空白压成单个空格。
    这样 ``Poisson's ratio`` 可命中跨行、全角或弯引号变体；下标映射用于把命中
    位置还原到原文页码/行号，避免只返回“归一化后”的片段。
    """
    text = _normalise_newlines(text).translate(_QUOTE_MAP)
    folded_chars: list[str] = []
    folded_map: list[int] = []
    for i, ch in enumerate(text):
        for c in unicodedata.normalize("NFKC", ch).casefold():
            folded_chars.append(c)
            folded_map.append(i)

    out: list[str] = []
    out_map: list[int] = []
    prev_space = False
    for c, original in zip(folded_chars, folded_map):
        if c.isspace():
            if not prev_space:
                out.append(" ")
                out_map.append(original)
            prev_space = True
        else:
            out.append(c)
            out_map.append(original)
            prev_space = False
    return "".join(out), out_map


def _line_starts(text: str) -> list[int]:
    starts = [0]
    for i, ch in enumerate(text):
        if ch == "\n":
            starts.append(i + 1)
    return starts


@dataclass
class PageText:
    """单页全文结果。text 始终为可直接检索/导出的可读文本。"""

    page: int
    kind: str
    text: str = ""
    note: str = ""
    chars: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "page": self.page,
            "kind": self.kind,
            "chars": self.chars,
            "note": self.note,
            "text": self.text,
        }


@dataclass
class FullTextResult:
    pdf: str
    total_pages: int
    pages: list[PageText] = field(default_factory=list)
    stats: dict[str, Any] = field(default_factory=dict)

    @property
    def selected_pages(self) -> list[int]:
        return [p.page for p in self.pages]

    def plain_text(self) -> str:
        blocks: list[str] = []
        for p in self.pages:
            header = f"===== 第 {p.page} 页 [{p.kind}] ====="
            body = p.text if p.text else f"[{p.note or '无文本'}]"
            blocks.append(f"{header}\n{body}")
        return "\n\n".join(blocks) + "\n"

    def to_dict(self) -> dict[str, Any]:
        return {
            "pdf": self.pdf,
            "total_pages": self.total_pages,
            "selected_pages": self.selected_pages,
            "stats": self.stats,
            "pages": [p.to_dict() for p in self.pages],
        }


def load_fulltext(
    pdf_path: str,
    pages_spec: str | None = None,
    dict_path: str | None = None,
    password: str | None = None,
) -> FullTextResult:
    """逐页导出可读文本。pages_spec 采用 1-based ``1,3-5`` 语法。"""
    from .doc import parse_pages

    doc = pymupdf.open(str(pdf_path))
    total = doc.page_count
    if doc.needs_pass:
        if not password:
            doc.close()
            raise PermissionError("PDF 已加密，请提供 --password")
        if not doc.authenticate(password):
            doc.close()
            raise PermissionError("PDF 密码错误")
    try:
        indices = parse_pages(pages_spec, total)
    except Exception:
        doc.close()
        raise

    # 只判型被选中的页：ASM Vol 2 这类 3000+ 页文档不应为 100 页检索扫描全书。
    verdicts = {i + 1: classify_page(doc, i) for i in indices}
    fz_pages = [i + 1 for i in indices if verdicts[i + 1].kind == PDFKind.FZBOOKMAKER]
    if fz_pages and not dict_path:
        doc.close()
        shown = ", ".join(str(p) for p in fz_pages[:12])
        more = f" …(+{len(fz_pages) - 12})" if len(fz_pages) > 12 else ""
        raise ValueError(f"选中页含方正字形页（{shown}{more}），必须提供 --dict")

    decoder = None
    if dict_path:
        gd = GlyphDictionary.from_file(dict_path)
        ok, cov = gd.check_digits()
        if not ok:
            doc.close()
            raise ValueError(f"字形字典数字覆盖不足：{cov}")
        decoder = GlyphDecoder(doc, gd)

    pages: list[PageText] = []
    for i in indices:
        pno = i + 1
        verdict = verdicts[pno]
        if verdict.kind == PDFKind.FZBOOKMAKER:
            text, _stat = decoder.decode_page_text(i)
            note = "方正字形解码，数值原样保真"
        elif verdict.kind == PDFKind.TEXT:
            text = doc[i].get_text("text")
            note = "文本层直接抽取"
        else:
            text = ""
            note = "图片页未执行 OCR，内容待人工核对"
        text = _normalise_newlines(text)
        pages.append(PageText(
            page=pno, kind=verdict.kind.value, text=text,
            note=note, chars=len(text),
        ))

    kind_counts: dict[str, int] = {}
    for p in pages:
        kind_counts[p.kind] = kind_counts.get(p.kind, 0) + 1
    stats = {
        "selected": len(pages),
        "kinds": kind_counts,
        "text_chars": sum(p.chars for p in pages),
        "image_pages_without_ocr": kind_counts.get(PDFKind.SCANNED.value, 0),
    }
    doc.close()
    return FullTextResult(pdf=str(pdf_path), total_pages=total, pages=pages, stats=stats)


@dataclass
class Hit:
    """一处检索命中，页码与行号均指原文。"""

    page: int
    line: int
    column: int
    match: str
    snippet: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "page": self.page, "line": self.line, "column": self.column,
            "match": self.match, "snippet": self.snippet,
        }


def _snippet(text: str, start: int, end: int, context: int) -> tuple[int, int, str]:
    starts = _line_starts(text)
    lines = text.split("\n")
    if not lines:
        lines = [""]
    first = bisect.bisect_right(starts, start) - 1
    last = bisect.bisect_right(starts, max(start, end - 1)) - 1
    first = max(0, first)
    last = min(len(lines) - 1, last)
    lo = max(0, first - context)
    hi = min(len(lines) - 1, last + context)
    marked = set(range(first, last + 1))
    out = []
    for i in range(lo, hi + 1):
        prefix = ">" if i in marked else " "
        out.append(f"{prefix} {i + 1}: {lines[i]}")
    return first + 1, start - starts[first] + 1, "\n".join(out)


def search_fulltext(
    result: FullTextResult,
    pattern: str,
    context: int = 2,
    regex: bool = False,
) -> list[Hit]:
    """在已导出的文本中检索；默认忽略大小写，并归一引号/全角/跨行空白。"""
    flags = re.IGNORECASE
    needle, _ = fold_with_map(pattern)
    compiled = re.compile(needle if regex else re.escape(needle), flags)
    hits: list[Hit] = []
    for page in result.pages:
        if not page.text:
            continue
        folded, mapping = fold_with_map(page.text)
        for m in compiled.finditer(folded):
            if not mapping or m.start() >= len(mapping):
                continue
            o_start = mapping[m.start()]
            o_end = mapping[min(m.end() - 1, len(mapping) - 1)] + 1
            line_no, column, snippet = _snippet(page.text, o_start, o_end, context)
            hits.append(Hit(
                page=page.page, line=line_no, column=column,
                match=page.text[o_start:o_end].strip() or m.group(0),
                snippet=snippet,
            ))
    return hits


def write_dump(result: FullTextResult, out: str | None, as_json: bool) -> None:
    payload: str | None = None
    if as_json:
        import json
        payload = json.dumps(result.to_dict(), ensure_ascii=False, indent=2) + "\n"
    else:
        payload = result.plain_text()
    if out:
        Path(out).write_text(payload, encoding="utf-8")
    else:
        print(payload, end="")


def write_hits(
    result: FullTextResult,
    hits: list[Hit],
    out: str | None,
    as_json: bool,
    pattern: str,
    regex: bool,
) -> None:
    if as_json:
        import json
        payload = json.dumps({
            "pdf": result.pdf,
            "pattern": pattern,
            "regex": regex,
            "total_pages": result.total_pages,
            "selected_pages": result.selected_pages,
            "count": len(hits),
            "hits": [h.to_dict() for h in hits],
        }, ensure_ascii=False, indent=2) + "\n"
    else:
        lines = [f"命中 {len(hits)} 处："]
        for h in hits:
            lines.append(f"p{h.page} L{h.line} C{h.column}: {h.match}")
            lines.append(h.snippet)
        payload = "\n".join(lines) + "\n"
    if out:
        Path(out).write_text(payload, encoding="utf-8")
    else:
        print(payload, end="")
