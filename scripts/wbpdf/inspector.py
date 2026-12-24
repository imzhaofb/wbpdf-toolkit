# -*- coding: utf-8 -*-
"""pdf-inspector 桥接层 —— 可选的高速预筛与逐页 OCR 路由，而非核心解码器。

定位（来自实测，2026-12-15）：
  pdf-inspector（firecrawl，Rust）擅长在 10-50ms 内把 PDF 分为
  text_based / scanned / image_based / mixed，并给出置信度与 pages_needing_ocr。
  但它【只看有无文本操作符 Tj/TJ】，不检查 ToUnicode 映射是否可用。

  实测：GB/T 150.2-2024（方正书版，无 ToUnicode）被它判为 text_based(0.88)，
  抽取结果是逐字符拆开、插换行的文本（'I \\nC \\nS \\n2 \\n3...'），
  表格版面信息丢失——直接拿它替换核心解码会破坏国标数值原样保真。

因此本模块的角色是：
  1. 快速预筛分区：scanned/image_based → 直接建议在 wbpdf 走 OCR 分支；
  2. 交叉验证：当它判 text_based 而 wbpdf 判 fzbookmaker-glyph 时，
     以 wbpdf 的四特征为准（本模块明确标注该分歧），不覆盖核心判型；
  3. positioned text / markdown 供人工对照，不作为数值表录入依据；
  4. 编码问题检测（v2.0）：process_pdf 的 has_encoding_issues / cmap_gaps 给出
     「ToUnicode CMap 缺项、被插值、无法映射」的字体级证据；
  5. 逐页 OCR 路由（v2.0）：把 pdf-inspector 的 pages_needing_ocr 与
     ocr_reasons_by_page 与 wbpdf 逐页判型合并，产出每页的唯一分流决策。
     规则铁律：方正字形页永远走 glyph-decode（四特征优先，禁止 OCR）。

设计原则：pdf-inspector 是【可选依赖】——未安装时 tools 全部降级为不可用，
不影响 wbpdf 核心（classify / glyph / table / compare）运行。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class InspectorVerdict:
    """pdf-inspector 的判型结果与对 wbpdf 的建议。"""

    available: bool
    pdf_type: str = ""
    confidence: float = 0.0
    pages: int = 0
    pages_needing_ocr: list = None
    raw: Any = None
    agrees_with_wbpdf: bool | None = None
    note: str = ""

    def report(self) -> str:
        if not self.available:
            return "pdf-inspector：未安装（pip install pdf-inspector），核心功能不受影响"
        lines = [
            f"pdf-inspector 判型：{self.pdf_type}（置信 {self.confidence:.2f}，{self.pages} 页）",
        ]
        if self.pages_needing_ocr:
            lines.append(f"  需 OCR 的页：{self.pages_needing_ocr}")
        if self.agrees_with_wbpdf is not None:
            lines.append(f"与 wbpdf 判型一致性：{'一致' if self.agrees_with_wbpdf else '分歧（以 wbpdf 四特征为准）'}")
        if self.note:
            lines.append(f"说明：{self.note}")
        return "\n".join(lines)


@dataclass
class EncodingIssue:
    """字体级编码问题证据（来自 pdf-inspector 的 cmap_gaps）。

    font          字体 BaseFont 名（或资源名）
    codes         通过该 CMap 显示的码数（含重复）
    interpolated  无映射条目、按相邻已映射码插值读取的码数
    unmapped      无映射且无法读取的码数（文本中表现为 U+FFFD）
    """

    font: str
    codes: int = 0
    interpolated: int = 0
    unmapped: int = 0

    @property
    def severity(self) -> str:
        if self.unmapped > 0:
            return "high"
        if self.interpolated > 0:
            return "medium"
        return "low"

    def to_dict(self) -> dict[str, Any]:
        return {
            "font": self.font,
            "codes": self.codes,
            "interpolated": self.interpolated,
            "unmapped": self.unmapped,
            "severity": self.severity,
        }


@dataclass
class DeepVerdict:
    """process_pdf 的深度体检结果：编码问题 + 逐页 OCR 原因 + 版面特征。"""

    available: bool
    pdf_type: str = ""
    confidence: float = 0.0
    pages: int = 0
    pages_needing_ocr: list[int] = field(default_factory=list)   # 1-based（process_pdf 口径）
    ocr_reasons: dict[int, list[str]] = field(default_factory=dict)  # 1-based 页码 -> 原因
    pages_with_tables: list[int] = field(default_factory=list)
    pages_with_columns: list[int] = field(default_factory=list)
    has_encoding_issues: bool = False
    encoding_issues: list[EncodingIssue] = field(default_factory=list)
    is_complex_layout: bool = False
    note: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "available": self.available,
            "pdf_type": self.pdf_type,
            "confidence": round(self.confidence, 3),
            "pages": self.pages,
            "pages_needing_ocr": list(self.pages_needing_ocr),
            "ocr_reasons": {str(k): list(v) for k, v in sorted(self.ocr_reasons.items())},
            "pages_with_tables": list(self.pages_with_tables),
            "pages_with_columns": list(self.pages_with_columns),
            "has_encoding_issues": self.has_encoding_issues,
            "encoding_issues": [e.to_dict() for e in self.encoding_issues],
            "is_complex_layout": self.is_complex_layout,
            "note": self.note,
        }

    def report(self) -> str:
        if not self.available:
            return "pdf-inspector：未安装（pip install pdf-inspector），深度体检不可用；核心功能不受影响"
        lines = [
            f"pdf-inspector 深度体检：{self.pdf_type}（置信 {self.confidence:.2f}，{self.pages} 页）",
            f"  编码问题：{'有' if self.has_encoding_issues else '无'}"
            + (f"（{len(self.encoding_issues)} 个字体）" if self.encoding_issues
               else "（未给出字体级明细）" if self.has_encoding_issues else ""),
        ]
        for e in self.encoding_issues[:10]:
            lines.append(f"    - {e.font}：codes={e.codes} interpolated={e.interpolated} "
                         f"unmapped={e.unmapped} [{e.severity}]")
        if len(self.encoding_issues) > 10:
            lines.append(f"    …（其余 {len(self.encoding_issues) - 10} 个字体省略）")
        if self.pages_needing_ocr:
            lines.append(f"  需 OCR 的页（{len(self.pages_needing_ocr)}）：{self.pages_needing_ocr[:30]}"
                         + (" …" if len(self.pages_needing_ocr) > 30 else ""))
        for page, rs in list(sorted(self.ocr_reasons.items()))[:10]:
            lines.append(f"    p{page}: {', '.join(rs)}")
        if self.is_complex_layout:
            lines.append(f"  版面：复杂（多栏页 {len(self.pages_with_columns)}，表格页 {len(self.pages_with_tables)}）")
        if self.note:
            lines.append(f"说明：{self.note}")
        return "\n".join(lines)


@dataclass
class RouteDecision:
    """单页分流决策。route ∈ {glyph-decode, text, ocr}。"""

    page: int
    wbpdf_kind: str
    route: str
    inspector_needs_ocr: bool = False
    reasons: list[str] = field(default_factory=list)
    note: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "page": self.page,
            "wbpdf_kind": self.wbpdf_kind,
            "route": self.route,
            "inspector_needs_ocr": self.inspector_needs_ocr,
            "reasons": list(self.reasons),
            "note": self.note,
        }


@dataclass
class RoutePlan:
    """整本逐页路由计划：合并 wbpdf 四特征判型与 pdf-inspector OCR 路由。"""

    path: str
    inspector_available: bool
    decisions: list[RouteDecision] = field(default_factory=list)
    encoding_issues: list[EncodingIssue] = field(default_factory=list)
    has_encoding_issues: bool = False
    warnings: list[str] = field(default_factory=list)

    def counts(self) -> dict[str, int]:
        out: dict[str, int] = {}
        for d in self.decisions:
            out[d.route] = out.get(d.route, 0) + 1
        return out

    def route_of(self, page: int) -> str | None:
        for d in self.decisions:
            if d.page == page:
                return d.route
        return None

    def pages(self, route: str) -> list[int]:
        return [d.page for d in self.decisions if d.route == route]

    def to_dict(self) -> dict[str, Any]:
        return {
            "path": self.path,
            "inspector_available": self.inspector_available,
            "counts": self.counts(),
            "has_encoding_issues": self.has_encoding_issues,
            "encoding_issues": [e.to_dict() for e in self.encoding_issues],
            "warnings": list(self.warnings),
            "pages": [d.to_dict() for d in self.decisions],
        }

    def report(self) -> str:
        c = self.counts()
        lines = [
            f"文件：{self.path}",
            f"逐页路由：字形解码 {c.get('glyph-decode', 0)} / 文本层 {c.get('text', 0)} / OCR {c.get('ocr', 0)}",
            f"pdf-inspector：{'可用' if self.inspector_available else '未安装（仅按 wbpdf 判型路由）'}",
        ]
        if self.has_encoding_issues:
            lines.append(f"编码问题：{len(self.encoding_issues)} 个字体（见 --json 明细）")
        for w in self.warnings:
            lines.append(f"警告：{w}")
        for route in ("ocr", "glyph-decode"):
            nums = self.pages(route)
            if nums and len(nums) <= 30:
                lines.append(f"  {route}: {nums}")
            elif nums:
                lines.append(f"  {route}: {nums[:30]} …(+{len(nums) - 30})")
        return "\n".join(lines)


def available() -> bool:
    """检测 pdf-inspector 是否可导入。"""
    try:
        import pdf_inspector  # noqa: F401
        return True
    except ImportError:
        return False


def inspect(pdf_path: str, wbpdf_kind: str | None = None) -> InspectorVerdict:
    """用 pdf-inspector 做快速判型，并与 wbpdf 判型交叉验证。

    Args:
        pdf_path: PDF 路径。
        wbpdf_kind: wbpdf 的判型字符串（PDFKind.value），用于一致性标注。

    Returns:
        InspectorVerdict。未安装时返回 available=False 的降级结果。
    """
    if not available():
        return InspectorVerdict(available=False)

    import pdf_inspector as pi

    c = pi.classify_pdf(pdf_path)
    pdf_type = getattr(c, "pdf_type", "")
    conf = float(getattr(c, "confidence", 0.0))
    # 字段名是 page_count（repr 里的 pages 仅为展示别名）
    pages = int(getattr(c, "page_count", 0) or getattr(c, "pages", 0))
    ocr_pages = getattr(c, "pages_needing_ocr", None) or []

    agrees = None
    note = ""
    if wbpdf_kind is not None:
        kind_map = {
            "text": "text_based",
            "scanned": "scanned",
            "fzbookmaker-glyph": "text_based",
        }
        expected = kind_map.get(wbpdf_kind, "")
        if wbpdf_kind == "fzbookmaker-glyph":
            # 数值上 pdf-inspector 会说 text_based，但结论实质冲突：
            # 它认为可直接抽取，wbpdf 认为必须字形解码。必须标为分歧。
            agrees = False
            note = ("pdf-inspector 仅看文本操作符、不检查 ToUnicode，"
                    "将无映射的方正 PDF 判为 text_based 并会直接抽取；"
                    "wbpdf 四特征判为字形编码型、须走字典解码——结论冲突，以 wbpdf 为准。")
        else:
            agrees = (pdf_type == expected)
            if not agrees:
                note = (f"pdf-inspector={pdf_type} 与 wbpdf={wbpdf_kind} 不一致；"
                        "以 wbpdf 四特征判型为准。")

    if pdf_type in ("scanned", "image_based"):
        note = (note + " " if note else "") + "建议走 OCR 分支（Indra / PP-OCRv6）。"

    return InspectorVerdict(
        available=True, pdf_type=pdf_type, confidence=conf, pages=pages,
        pages_needing_ocr=list(ocr_pages), raw=c,
        agrees_with_wbpdf=agrees, note=note.strip(),
    )


def deep_inspect(pdf_path: str) -> DeepVerdict:
    """深度体检：编码问题（cmap_gaps）+ 逐页 OCR 原因 + 版面特征。

    走 process_pdf（会真正解码文本，比 classify_pdf 慢，但对中小文件在秒级）。
    未安装时返回 available=False。
    """
    if not available():
        return DeepVerdict(available=False)

    import pdf_inspector as pi

    r = pi.process_pdf(pdf_path)
    issues: list[EncodingIssue] = []
    for g in (getattr(r, "cmap_gaps", None) or []):
        issues.append(EncodingIssue(
            font=str(getattr(g, "font", "") or ""),
            codes=int(getattr(g, "codes", 0) or 0),
            interpolated=int(getattr(g, "interpolated", 0) or 0),
            unmapped=int(getattr(g, "unmapped", 0) or 0),
        ))
    reasons: dict[int, list[str]] = {}
    for item in (getattr(r, "ocr_reasons_by_page", None) or []):
        page = int(getattr(item, "page", 0) or 0)
        rs = [str(x) for x in (getattr(item, "reasons", None) or [])]
        if page:
            reasons[page] = rs

    note = ""
    if issues:
        note = "编码问题由 pdf-inspector 的 ToUnicode CMap 检查给出；不等同于 wbpdf 四特征判型。"
    return DeepVerdict(
        available=True,
        pdf_type=str(getattr(r, "pdf_type", "") or ""),
        confidence=float(getattr(r, "confidence", 0.0) or 0.0),
        pages=int(getattr(r, "page_count", 0) or 0),
        pages_needing_ocr=[int(x) for x in (getattr(r, "pages_needing_ocr", None) or [])],
        ocr_reasons=reasons,
        pages_with_tables=[int(x) for x in (getattr(r, "pages_with_tables", None) or [])],
        pages_with_columns=[int(x) for x in (getattr(r, "pages_with_columns", None) or [])],
        has_encoding_issues=bool(getattr(r, "has_encoding_issues", False)),
        encoding_issues=issues,
        is_complex_layout=bool(getattr(r, "is_complex_layout", False)),
        note=note,
    )


def ocr_route(pdf_path: str, page_map: Any, deep: DeepVerdict | None = None) -> RoutePlan:
    """逐页路由：合并 wbpdf 逐页判型与 pdf-inspector 的 OCR 需求/编码问题。

    路由规则（铁律优先）：
      1. wbpdf 判 fzbookmaker-glyph → 永远 glyph-decode（即使 pdf-inspector 报
         suspected_garbled_text 要求 OCR，也不得改走 OCR——方正书版 OCR 会猜数）；
      2. wbpdf 判 scanned → ocr；
      3. wbpdf 判 text 且 pdf-inspector 该页 needs_ocr / 有原因 → ocr（文本层疑似乱码，
         直接抽取不可信；由调用方决定是否真的跑 OCR 或仅标记 numeric_trust=false）；
      4. 其余 → text。

    Args:
        pdf_path: PDF 路径。
        page_map: wbpdf.pageclass.PageMap（含 pages 列表，每项有 page / kind.value）。
        deep: 预计算的 DeepVerdict；None 则内部调用 deep_inspect。
    """
    deep = deep if deep is not None else deep_inspect(pdf_path)
    plan = RoutePlan(
        path=pdf_path,
        inspector_available=deep.available,
        encoding_issues=list(deep.encoding_issues),
        has_encoding_issues=deep.has_encoding_issues,
    )
    need_ocr = set(deep.pages_needing_ocr)
    reasons = deep.ocr_reasons

    for pv in getattr(page_map, "pages", []):
        page = int(getattr(pv, "page"))
        kind = getattr(pv, "kind")
        kind_v = getattr(kind, "value", str(kind))
        rs = list(reasons.get(page, []))
        need = page in need_ocr
        note = ""
        if kind_v == "fzbookmaker-glyph":
            route = "glyph-decode"
            if need or rs:
                note = ("pdf-inspector 报 OCR 需求（%s），但方正页按 wbpdf 四特征走字形解码；"
                        "禁止 OCR 猜数，以 wbpdf 为准。" % (", ".join(rs) if rs else "needs_ocr"))
        elif kind_v == "scanned":
            route = "ocr"
            note = "wbpdf 判为扫描/图片页，走 OCR；OCR 数值不可信，须回看原页。"
        else:
            if need or rs:
                route = "ocr"
                note = ("wbpdf 判为文本层，但 pdf-inspector 检出编码/乱码问题（%s）；"
                        "文本层直接抽取不可信，改走 OCR 或人工核对。"
                        % (", ".join(rs) if rs else "needs_ocr"))
            else:
                route = "text"
        plan.decisions.append(RouteDecision(
            page=page, wbpdf_kind=kind_v, route=route,
            inspector_needs_ocr=need, reasons=rs, note=note,
        ))

    if not deep.available:
        plan.warnings.append("pdf-inspector 未安装，路由仅依据 wbpdf 四特征判型（无编码问题/OCR 原因证据）。")
    elif deep.has_encoding_issues and not deep.pages_needing_ocr:
        names = ", ".join(e.font for e in deep.encoding_issues[:3])
        plan.warnings.append(
            f"存在字体级编码缺口（{len(deep.encoding_issues)} 个字体：{names}），"
            "但无页面级 OCR 需求；文本抽取可能缺字，关键数值请回原页核对。")
    return plan


def extract_markdown(pdf_path: str, pages: list[int] | None = None) -> str:
    """用 pdf-inspector 抽取 Markdown，供人工对照（非数值录入依据）。"""
    if not available():
        raise RuntimeError("pdf-inspector 未安装，无法抽取 Markdown")
    import pdf_inspector as pi

    result = pi.extract_pages_markdown(pdf_path, pages=pages)
    if isinstance(result, (list, tuple)):
        parts = []
        for item in result:
            md = getattr(item, "markdown", None)
            if md is not None:
                parts.append(md)
            elif isinstance(item, str):
                parts.append(item)
        return "\n".join(parts)
    return str(result)
