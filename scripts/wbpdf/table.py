# -*- coding: utf-8 -*-
"""表格落格器 —— 以矢量表格线定行列，按字符中心点落格。

来自核对指南第 4 步与 cmp_150.py 的经验：
  · 用 pdfplumber 的 find_tables().cells 取行列边界（以线为准，不用合并单元格猜测）；
  · 每个字符按中心点落进 (行带, 列带)，纵向合并格只在中心所在行出现，不推断不复制；
  · 一页两表时按 bbox 的 x 排序显式取第 0/1 个，避免邻表行混入。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Callable

import pdfplumber


@dataclass
class TableGrid:
    """一张表的行列网格：grid[row][col] 为落格后的字符串。

    caption   —— 表上方抬头（表号 + 标题），不含连续正文。
    notes     —— 表下方注释行列表（"注："开头或表脚注）。
    continued —— 是否为跨页续表（表头与前页一致、本页缺表号）。
    merged_blank —— 留空格数（合并单元格延续或真实空值；只统计，不推断填充）。
    dash_cells —— 横杠占位数（"无/不适用"，不可当空值或 0）。
    unknown_cells —— 含未解码字形 '?' 的格数（须回看原页认读）。
    """

    page: int
    grid: list[list[str]]
    x_edges: list[float] = field(default_factory=list)
    y_edges: list[float] = field(default_factory=list)
    bbox: tuple = ()
    caption: str = ""
    notes: list[str] = field(default_factory=list)
    continued: bool = False
    merged_blank: int = 0
    dash_cells: int = 0
    unknown_cells: int = 0
    # ---- 1.6.0 新增：提取方式 / 置信度 / 诊断信息（默认值保持旧调用兼容）----
    method: str = ""                  # native | geometry | textflow
    confidence: float = 1.0           # 整表置信度 0~1
    col_confidence: list[float] = field(default_factory=list)  # 每列置信度 0~1
    merged_spans: list[dict] = field(default_factory=list)     # 合并格: {r0,c0,r1,c1,value}
    diagnostics: dict = field(default_factory=dict)

    def __post_init__(self) -> None:
        # 统一口径：三类特殊格统一由 cell_kind 统计，调用方传入值不参与。
        kinds = [cell_kind(c) for row in self.grid for c in row]
        self.merged_blank = kinds.count("blank")
        self.dash_cells = kinds.count("dash")
        self.unknown_cells = kinds.count("unknown")

    def cell_kinds(self) -> list[list[str]]:
        """返回与 grid 同形状的语义矩阵。"""
        return [[cell_kind(c) for c in row] for row in self.grid]

    def special_cells(self) -> list[dict]:
        """返回横杠/未知字形的 (行,列) 坐标，便于回看原页核对。"""
        return [
            {"r": ri, "c": ci, "kind": kind, "value": value}
            for ri, row in enumerate(self.grid)
            for ci, value in enumerate(row)
            if (kind := cell_kind(value)) in ("dash", "unknown")
        ]

    def material_rows(
        self,
        identity_cols: list[int],
        header_rows: int = 0,
    ) -> list[list[str]]:
        """建库行：标识列向下继承合并格，数值列原样保留。

        这是建材质库/数值库的关键区分——两种"空"处理方式相反：
          · 标识列（牌号、标准、厚度档等）的空格多为跨行合并的下半格，
            必须向下继承父格值，否则每行数据残缺（S30408 跨两行 → 两行都该有 S30408）；
          · 数值列（各温度下的应力/化学成分）的空格是"标准未给值"，
            绝不可继承、不可填 0，必须保持空；
          · 横杠 '—' 原样保留为占位符，既不继承也不当空（标准明确表示不适用）。

        Args:
            identity_cols: 需要向下继承的列号（0-based），如 [0, 1, 2]。
            header_rows: 前 N 行为表头，不参与继承（多级表头跳过）。
        """
        out = [list(r) for r in self.grid]
        for c in identity_cols:
            last = ""
            for ri in range(header_rows, len(out)):
                row = out[ri]
                v = row[c].strip() if c < len(row) else ""
                if v:
                    last = row[c]
                elif last:
                    if c < len(row):
                        row[c] = last
                    else:
                        row.append(last)
        return out

    @property
    def n_rows(self) -> int:
        return len(self.grid)

    @property
    def n_cols(self) -> int:
        return max((len(r) for r in self.grid), default=0)

    def rows(self, drop_empty: bool = True) -> list[list[str]]:
        if not drop_empty:
            return self.grid
        return [r for r in self.grid if any(c.strip() for c in r)]

    def to_csv_rows(self) -> list[list[str]]:
        return [[norm(c) for c in r] for r in self.rows()]


def norm(s: str) -> str:
    """规范化单元格：仅去空白，不删除 '?'。

    早期版本在此处 replace('?', '')，会把未解码字形静默吞掉：
    'GB?T14976' 变成 'GBT14976'、'/-' 变成空。占位符必须保留，
    由 cell_kind() 显式分类后再交给上层决定如何处理。
    """
    return re.sub(r"\s+", "", s)


# 国标表格中表示"无 / 不适用 / 未规定"的占位记号。
# 只匹配纯记号；含数字的 "50/100" 等仍按普通值处理。
DASH_TOKENS = frozenset({"-", "--", "—", "–", "－", "/", "//", "/-", "-/", "／", "∕"})


def cell_kind(s: str) -> str:
    """单元格语义分类。

    value   —— 有实际内容（文字/数字/含数字的复合记号）
    dash    —— 横杠占位，表示"无/不适用"，不可当空值或 0
    unknown —— 含未解码字形 '?'，须回看原页认读
    blank   —— 留空（合并单元格延续或真实空值，工具不推断）
    """
    t = str(s).strip()
    if not t:
        return "blank"
    if "?" in t:
        return "unknown"
    if t in DASH_TOKENS:
        return "dash"
    return "value"


def find_bands(page: Any, block: int | None = None) -> tuple[list[float], list[float], tuple]:
    """用 pdfplumber 表格线取行边界(ys)与列边界(xs)。

    返回 (x_edges, y_edges, bbox)。一页多表按 x 排序后由 block 指定。
    """
    tabs = page.find_tables()
    if not tabs:
        return [], [], ()
    tabs = sorted(tabs, key=lambda t: t.bbox[0])
    if len(tabs) > 1:
        if block is None:
            raise ValueError(f"该页有 {len(tabs)} 张表，请指定 block=0/1/...")
        tab = tabs[block]
    else:
        tab = tabs[0]
    cells = [c for c in tab.cells if None not in c]
    xs = sorted({round(v, 1) for c in cells for v in (c[0], c[2])})
    ys = sorted({round(v, 1) for c in cells for v in (c[1], c[3])})
    return xs, ys, tab.bbox


def count_tables(pdf_path: str, page_index: int) -> int:
    """返回该页的矢量表格数（0 表示无表）。供逐页提取时遍历一页多表。"""
    import pdfplumber

    try:
        with pdfplumber.open(pdf_path) as pdf:
            return len(pdf.pages[page_index].find_tables())
    except Exception:
        return 0


def extract_table_native(
    pdf_path: str,
    page_index: int,
    block: int | None = None,
    fill_merged: bool = True,
) -> TableGrid | None:
    """用 PyMuPDF 原生表格识别提取文本页表格（合并格按几何精确展开）。

    为什么不用 pdfplumber 单独做主路径：实测 GB/T 3880.2-2024 表1（复杂合并格）
    时 pdfplumber 的行列带被合并格打乱，出现 "1A901080A"（两格粘连）、
    "≥6060~90"（两格合并）等误读；PyMuPDF Table 的 rows/cells 保留每个格的
    精确 bbox，合并格在同一 bbox 下重复出现，可精确还原"合并单元格分行"。

    Args:
        fill_merged: True 时把合并格的值重复写入它跨到的每一行/每一列
            （对应项目铁律"合并单元格一律分行，父级信息每行重复写"）；
            False 时只保留左上角格，其余留空。
    """
    import pymupdf

    doc = pymupdf.open(pdf_path)
    try:
        pg = doc[page_index]
        tabs = sorted(list(pg.find_tables().tables),
                      key=lambda t: (round(t.bbox[0], 1), round(t.bbox[1], 1)))
        if not tabs:
            return None
        if len(tabs) > 1:
            if block is None:
                raise ValueError(f"该页有 {len(tabs)} 张表，请指定 block=0/1/...")
            tab = tabs[block]
        else:
            tab = tabs[0]
        raw = tab.extract() or []
        if not raw:
            return None
        cells_all = [c for c in tab.cells if c]
        xs = sorted({round(float(c[0]), 1) for c in cells_all} |
                    {round(float(c[2]), 1) for c in cells_all})
        ys = sorted({round(float(c[1]), 1) for c in cells_all} |
                    {round(float(c[3]), 1) for c in cells_all})
        if len(xs) < 2 or len(ys) < 2:
            return None
        nrow, ncol = len(ys) - 1, len(xs) - 1
        grid = [["" for _ in range(ncol)] for _ in range(nrow)]

        def _span(edges: list[float], lo: float, hi: float) -> list[int]:
            return [i for i in range(len(edges) - 1)
                    if edges[i] >= lo - 0.6 and edges[i + 1] <= hi + 0.6]

        # 合并格的 bbox 只在锚点行出现（续行 row.cells 为 None），
        # 但锚点格的 bbox 已跨到所有被合并的行/列——按 bbox 落在哪些
        # 行列带里展开，即可精确还原"合并单元格分行"。
        for ri, row in enumerate(tab.rows):
            for ci, cell in enumerate(row.cells):
                if cell is None:
                    continue
                val = ""
                if ri < len(raw) and ci < len(raw[ri]) and raw[ri][ci] not in (None, ""):
                    val = norm(str(raw[ri][ci]))
                if not val:
                    continue
                rows_span = _span(ys, float(cell[1]), float(cell[3])) or [ri]
                cols_span = _span(xs, float(cell[0]), float(cell[2])) or [ci]
                targets = rows_span if fill_merged else rows_span[:1]
                col_targets = cols_span if fill_merged else cols_span[:1]
                for r_ in targets:
                    for c_ in col_targets:
                        if 0 <= r_ < nrow and 0 <= c_ < ncol:
                            grid[r_][c_] = val
        return TableGrid(page=page_index, grid=grid, bbox=tab.bbox)
    finally:
        doc.close()


def _band_index(edges: list[float], value: float) -> int | None:
    """返回 value 落在第几个带（0-based），越界返回 None。"""
    for i in range(len(edges) - 1):
        if edges[i] <= value < edges[i + 1]:
            return i
    return None


def extract_table(
    pdf_path: str,
    page_index: int,
    decoder: Any,
    block: int | None = None,
    reverse_cols: bool | None = None,
    mode: str = "auto",
    fill_merged: bool = False,
) -> TableGrid | None:
    """从指定页提取一张表并按字形字典解码（方正字形页）。

    1.6.0 重写：旧实现把 pdfplumber 的 x 带当行、y 带当列（转置），且
    pdfplumber 坐标与 PyMuPDF texttrace 坐标在 mediabox 带偏移的页面
    （GB/T 1176 p5-7）不一致，导致 IndexError / 列错乱 / 转置输出。
    现改为：PyMuPDF find_tables 的 cells（与字形同坐标系）→ 按文字方向
    旋到阅读坐标系 → 解码字形按中心落入 cell bbox → 合并格按几何展开。
    mode: auto（几何优先，失败降级 textflow）/ geometry / textflow。
    reverse_cols 参数仅为旧签名兼容保留，已不再使用。
    """
    res = extract_tables_verbose(
        pdf_path, page_index, decoder=decoder, block=block,
        mode=mode, fill_merged=fill_merged,
    )
    tabs = res.get("tables") or []
    if not tabs:
        return None
    if block is None:
        return tabs[0]
    if 0 <= block < len(tabs):
        return tabs[block]
    return None


# ===========================================================================
# 1.6.0 表格提取新实现：文字方向 / 线检测 / 几何切格 / 文本流聚类 / 诊断
# ===========================================================================

def _round1(v: float) -> float:
    return round(float(v), 1)


def dominant_text_dir(page: Any) -> tuple[int, int]:
    """页面主文字方向（来自 texttrace 的 dir）：(1,0) 水平，(0,-1) 竖排向上等。"""
    counts: dict[tuple[int, int], int] = {}
    for tr in page.get_texttrace():
        d = tr.get("dir") or (1.0, 0.0)
        key = (int(round(d[0])), int(round(d[1])))
        counts[key] = counts.get(key, 0) + 1
    if not counts:
        return (1, 0)
    return max(counts, key=counts.get)


def _dir_of_glyphs(glyphs: list[dict], fallback: tuple[int, int]) -> tuple[int, int]:
    counts: dict[tuple[int, int], int] = {}
    for g in glyphs:
        d = g.get("dir")
        if d:
            key = (int(round(d[0])), int(round(d[1])))
            counts[key] = counts.get(key, 0) + 1
    if not counts:
        return fallback
    return max(counts, key=counts.get)


def _transform_bbox(bbox: tuple, direction: tuple[int, int]) -> tuple[float, float, float, float]:
    """把页面坐标 (x0,y0,x1,y1)（y 向下）变换到阅读坐标系。"""
    x0, y0, x1, y1 = (float(v) for v in bbox)
    if direction == (0, -1):      # 文字自下而上（页面内容逆时针旋转 90°）
        return (-y1, x0, -y0, x1)
    if direction == (-1, 0):      # 旋转 180°
        return (-x1, -y1, -x0, -y0)
    if direction == (0, 1):       # 文字自上而下
        return (y0, -x1, y1, -x0)
    return (x0, y0, x1, y1)


def _glyph_reading_box(g: dict, direction: tuple[int, int]) -> tuple[float, float, float, float]:
    return _transform_bbox((g["x0"], g["top"], g["x1"], g["bottom"]), direction)


def _cluster_edges(vals: list[float], tol: float = 0.8) -> list[float]:
    """把相近的边界坐标聚成一条边（去重，返回均值升序）。"""
    if not vals:
        return []
    vals = sorted(vals)
    groups: list[list[float]] = [[vals[0]]]
    for v in vals[1:]:
        if v - groups[-1][-1] <= tol:
            groups[-1].append(v)
        else:
            groups.append([v])
    return [sum(g) / len(g) for g in groups]


def _nearest_edge(edges: list[float], v: float) -> int:
    return min(range(len(edges)), key=lambda i: abs(edges[i] - v))


def _assemble_cell_text(glyphs: list[dict], direction: tuple[int, int]) -> str:
    """把落在同一单元格内的解码字形按阅读顺序拼成文本。

    先按纵向重叠（≥50% 较小字高）分行，行内按 x 排序；多行之间用空格连接
    （如表头「抗拉强度\\nRm/MPa」→「抗拉强度 Rm/MPa」）。不插入臆测字符，
    未解码字形 '?' 原样保留。
    """
    items = []
    for g in glyphs:
        t = g.get("text", "")
        if not t:
            continue
        u0, v0, u1, v1 = _glyph_reading_box(g, direction)
        items.append({"u0": u0, "v0": v0, "u1": u1, "v1": v1, "t": t})
    if not items:
        return ""
    items.sort(key=lambda it: ((it["v0"] + it["v1"]) / 2, it["u0"]))
    lines: list[dict] = []
    for it in items:
        placed = False
        ic = (it["v0"] + it["v1"]) / 2
        ih = max(1e-3, it["v1"] - it["v0"])
        for ln in lines:
            # 以行中心距判定同行：部分字体 bbox 高度是字号两倍（如 1527 的
            # E-BZ9），单看纵向重叠会把相邻两行粘成一行；中心距 ≤ 0.45 倍
            # 较大字高可同时兼容下标/全角括号（中心差 2~3pt）与 8.4pt 行距。
            if abs(ic - ln["c"]) <= 0.45 * max(ih, ln["h"]):
                ln["items"].append(it)
                ln["c"] = (ln["c"] * ln["n"] + ic) / (ln["n"] + 1)
                ln["n"] += 1
                ln["h"] = max(ln["h"], ih)
                ln["v0"] = min(ln["v0"], it["v0"])
                ln["v1"] = max(ln["v1"], it["v1"])
                placed = True
                break
        if not placed:
            lines.append({"c": ic, "h": ih, "n": 1, "v0": it["v0"], "v1": it["v1"], "items": [it]})
    lines.sort(key=lambda ln: ln["c"])
    out = []
    for ln in lines:
        ln["items"].sort(key=lambda it: it["u0"])
        s = "".join(it["t"] for it in ln["items"]).strip()
        if s:
            out.append(s)
    return " ".join(out)


def _compute_confidence(grid: list[list[str]], capture: float) -> tuple[float, list[float]]:
    """置信度：整表 = 字形落格捕获率 × 解码可信度；每列 = 该列无 '?' 的字符占比。

    capture: 落在表 bbox 内的解码字形中，成功落入某个单元格的比例。
    """
    ncol = max((len(r) for r in grid), default=0)
    col_conf: list[float] = []
    for c in range(ncol):
        chars = 0
        unk = 0
        for r in grid:
            if c < len(r):
                for ch in r[c]:
                    if ch.isspace():
                        continue
                    chars += 1
                    if ch == "?":
                        unk += 1
        col_conf.append(round(1.0 - (unk / chars), 3) if chars else 1.0)
    conf = max(0.0, min(1.0, 0.6 * capture + 0.4 * (sum(col_conf) / len(col_conf) if col_conf else 0.0)))
    return round(conf, 3), col_conf


def detect_ruling_lines(page: Any, tol: float = 1.5, min_len: float = 8.0) -> dict:
    """检测页面矢量横/竖线（来自 get_drawings 的线段/矩形），供诊断与几何回退。"""
    hs: list[tuple[float, float, float]] = []  # (y, x0, x1)
    vs: list[tuple[float, float, float]] = []  # (x, y0, y1)
    n_draw = 0
    for d in page.get_drawings():
        n_draw += 1
        for item in d.get("items", []) or []:
            op = item[0]
            if op == "l":
                p1, p2 = item[1], item[2]
                if abs(p1.y - p2.y) <= tol and abs(p2.x - p1.x) >= min_len:
                    hs.append((_round1((p1.y + p2.y) / 2), _round1(min(p1.x, p2.x)), _round1(max(p1.x, p2.x))))
                elif abs(p1.x - p2.x) <= tol and abs(p2.y - p1.y) >= min_len:
                    vs.append((_round1((p1.x + p2.x) / 2), _round1(min(p1.y, p2.y)), _round1(max(p1.y, p2.y))))
            elif op == "re":
                r = item[1]
                x0, y0, x1, y1 = _round1(r.x0), _round1(r.y0), _round1(r.x1), _round1(r.y1)
                if x1 - x0 >= min_len:
                    hs.append((y0, x0, x1))
                    hs.append((y1, x0, x1))
                if y1 - y0 >= min_len:
                    vs.append((x0, y0, y1))
                    vs.append((x1, y0, y1))

    def _cluster(segs: list[tuple[float, float, float]]) -> list[dict]:
        segs = sorted(segs, key=lambda s: s[0])
        groups: list[list[tuple[float, float, float]]] = []
        for s in segs:
            if groups and abs(s[0] - groups[-1][-1][0]) <= tol:
                groups[-1].append(s)
            else:
                groups.append([s])
        out = []
        for g in groups:
            out.append({
                "pos": _round1(sum(s[0] for s in g) / len(g)),
                "from": _round1(min(s[1] for s in g)),
                "to": _round1(max(s[2] for s in g)),
                "count": len(g),
            })
        return out

    return {
        "drawings": n_draw,
        "h_segments": len(hs),
        "v_segments": len(vs),
        "h_lines": _cluster(hs),
        "v_lines": _cluster(vs),
    }


def _table_from_cells(
    page: Any,
    tab: Any,
    items: list[dict],
    direction: tuple[int, int],
    fill_merged: bool,
    source: str,
) -> tuple[TableGrid, dict]:
    """通用几何落格：tab 提供 cells（PyMuPDF Table 或线聚类结果），items 为
    字形/词块（页面坐标）。返回 (TableGrid, 诊断 dict)。"""
    # 1) 收集锚点 cell（row, col, bbox）并变换到阅读坐标系
    anchors: list[dict] = []
    raw_cells = []
    for ri, row in enumerate(tab.rows):
        cells = getattr(row, "cells", None) or []
        for ci, cell in enumerate(cells):
            if cell is None:
                continue
            x0, y0, x1, y1 = (float(v) for v in cell)
            if x1 - x0 < 0.5 or y1 - y0 < 0.5:
                continue
            raw_cells.append((x0, y0, x1, y1))
            tb = _transform_bbox((x0, y0, x1, y1), direction)
            anchors.append({"ri": ri, "ci": ci, "bbox": tb})
    if not anchors:
        return None, {"status": "no_cells", "reason": "未解析到任何单元格 bbox"}
    xs = _cluster_edges([v for a in anchors for v in (a["bbox"][0], a["bbox"][2])])
    ys = _cluster_edges([v for a in anchors for v in (a["bbox"][1], a["bbox"][3])])
    if len(xs) < 2 or len(ys) < 2:
        return None, {"status": "no_cells", "reason": f"列/行边界不足（xs={len(xs)} ys={len(ys)}）"}
    nrow, ncol = len(ys) - 1, len(xs) - 1
    grid = [["" for _ in range(ncol)] for _ in range(nrow)]
    spans: list[dict] = []

    # 2) 字形/词块按中心点落入锚点 cell
    tbl_box = _transform_bbox((tab.bbox[0], tab.bbox[1], tab.bbox[2], tab.bbox[3]), direction)
    in_bbox = 0
    assigned = 0
    cell_glyphs: dict[tuple[int, int], list[dict]] = {}
    for it in items:
        u0, v0, u1, v1 = _glyph_reading_box(it, direction)
        cu, cv = (u0 + u1) / 2, (v0 + v1) / 2
        if not (tbl_box[0] - 1 <= cu <= tbl_box[2] + 1 and tbl_box[1] - 1 <= cv <= tbl_box[3] + 1):
            continue
        if not it.get("text", "").strip():
            continue
        in_bbox += 1
        hit = None
        for a in anchors:
            b = a["bbox"]
            if b[0] - 0.8 <= cu <= b[2] + 0.8 and b[1] - 0.8 <= cv <= b[3] + 0.8:
                hit = a
                break
        if hit is not None:
            cell_glyphs.setdefault((hit["ri"], hit["ci"]), []).append(it)
            assigned += 1

    # 3) 组装单元格文本 + 合并格几何展开
    for a in anchors:
        ri, ci = a["ri"], a["ci"]
        b = a["bbox"]
        c0 = _nearest_edge(xs, b[0])
        c1 = _nearest_edge(xs, b[2])
        r0 = _nearest_edge(ys, b[1])
        r1 = _nearest_edge(ys, b[3])
        if c1 <= c0:
            c1 = c0 + 1
        if r1 <= r0:
            r1 = r0 + 1
        c0, c1 = max(0, c0), min(ncol, c1)
        r0, r1 = max(0, r0), min(nrow, r1)
        txt = _assemble_cell_text(cell_glyphs.get((ri, ci), []), direction)
        if (r1 - r0) > 1 or (c1 - c0) > 1:
            spans.append({"r0": r0, "c0": c0, "r1": r1, "c1": c1, "value": txt})
        if not txt:
            continue
        if fill_merged:
            for r_ in range(r0, r1):
                for c_ in range(c0, c1):
                    grid[r_][c_] = txt
        else:
            grid[r0][c0] = txt

    capture = (assigned / in_bbox) if in_bbox else 0.0
    conf, col_conf = _compute_confidence(grid, capture)
    nonempty = sum(1 for r in grid for c in r if c.strip())
    diag = {
        "method": source,
        "status": "ok" if nonempty else "empty",
        "reason": "" if nonempty else "表格区域内未解码到任何文本",
        "bbox": [_round1(v) for v in tab.bbox],
        "rows": nrow, "cols": ncol,
        "cells": len(anchors),
        "merged": sum(1 for s in spans if (s["r1"] - s["r0"]) > 1 or (s["c1"] - s["c0"]) > 1),
        "merged_spans": spans,
        "x_intervals": [[_round1(xs[i]), _round1(xs[i + 1])] for i in range(ncol)],
        "y_bands": [[_round1(ys[i]), _round1(ys[i + 1])] for i in range(nrow)],
        "glyphs_in_bbox": in_bbox,
        "glyphs_assigned": assigned,
        "capture": round(capture, 3),
        "nonempty_cells": nonempty,
        "confidence": conf,
        "col_confidence": col_conf,
        "direction": list(direction),
    }
    tg = TableGrid(
        page=0, grid=grid, x_edges=[_round1(v) for v in xs], y_edges=[_round1(v) for v in ys],
        bbox=tuple(tab.bbox), method=source, confidence=conf,
        col_confidence=col_conf, merged_spans=spans, diagnostics=diag,
    )
    return tg, diag


class _LineTable:
    """把检测到的横/竖线当作一个最简 Table（rows[].cells）以复用 _table_from_cells。"""
    def __init__(self, xs: list[float], ys: list[float], bbox: tuple):
        self.bbox = bbox
        self.rows = []
        for ri in range(len(ys) - 1):
            cells = []
            for ci in range(len(xs) - 1):
                cells.append((xs[ci], ys[ri], xs[ci + 1], ys[ri + 1]))
            self.rows.append(type("R", (), {"cells": cells})())


def _line_geometry_tables(page: Any) -> list[_LineTable]:
    """无 PyMuPDF Table 时的几何回退：由横/竖线位置构成规则网格。

    仅处理「横竖线各自成组、覆盖范围一致」的规则表；合并格无法识别（诊断中注明）。
    """
    lines = detect_ruling_lines(page)
    h = [ln for ln in lines["h_lines"] if ln["count"] >= 1]
    v = [ln for ln in lines["v_lines"] if ln["count"] >= 1]
    if len(h) < 2 or len(v) < 2:
        return []
    xs = sorted({ln["pos"] for ln in v})
    ys = sorted({ln["pos"] for ln in h})
    if len(xs) < 2 or len(ys) < 2:
        return []
    bbox = (xs[0], ys[0], xs[-1], ys[-1])
    return [_LineTable(xs, ys, bbox)]


def _build_textflow_grid(
    items: list[dict], direction: tuple[int, int], source: str
) -> tuple[TableGrid | None, dict]:
    """文本流聚类重建表：y 分行、x 对齐成列、字号/字体分层写入诊断。

    items: 词块/字形（页面坐标，含 text,x0,top,x1,bottom[,font,size]）。
    不臆造内容：'?' 原样保留并计入列置信度。
    """
    chunks: list[dict] = []
    for it in items:
        t = it.get("text", "")
        if not t or not t.strip():
            continue
        u0, v0, u1, v1 = _glyph_reading_box(it, direction)
        chunks.append({
            "u0": u0, "v0": v0, "u1": u1, "v1": v1, "text": t.strip(),
            "font": it.get("font", ""), "size": it.get("size", round(v1 - v0, 1)),
        })
    if not chunks:
        return None, {"status": "no_text", "reason": "页面没有可用的文本块"}

    # 超宽块（表题、页眉、脚注）会吞掉所有列，聚类前剔除；仍写入诊断说明。
    widths = sorted(max(1e-3, c["u1"] - c["u0"]) for c in chunks)
    median_w = widths[len(widths) // 2] if widths else 1.0
    wide = [c for c in chunks if (c["u1"] - c["u0"]) > 2.5 * median_w]
    chunks = [c for c in chunks if (c["u1"] - c["u0"]) <= 2.5 * median_w]
    if not chunks:
        return None, {"status": "no_text", "reason": "页面文本块均为超宽文本（表题/页眉），无可用列结构"}

    # 1) y 分行（中心距判定）
    chunks.sort(key=lambda c: ((c["v0"] + c["v1"]) / 2, c["u0"]))
    rows: list[dict] = []
    for c in chunks:
        placed = False
        cc = (c["v0"] + c["v1"]) / 2
        ch = max(1e-3, c["v1"] - c["v0"])
        for row in rows:
            # 与单元格内分行同口径：以中心距为准，避免大字高字形（17pt）
            # 把相邻 8pt 行粘成一行（1175 p5 实测问题）。
            if abs(cc - row["c"]) <= 0.5 * max(ch, row["h"]):
                row["items"].append(c)
                row["c"] = (row["c"] * row["n"] + cc) / (row["n"] + 1)
                row["n"] += 1
                row["h"] = max(row["h"], ch)
                row["v0"] = min(row["v0"], c["v0"])
                row["v1"] = max(row["v1"], c["v1"])
                placed = True
                break
        if not placed:
            rows.append({"c": cc, "h": ch, "n": 1, "v0": c["v0"], "v1": c["v1"], "items": [c]})
    rows.sort(key=lambda r: r["c"])
    if len(rows) < 2:
        return None, {"status": "not_table", "reason": f"文本仅 {len(rows)} 行，未形成表格行结构"}

    # 2) 行内相邻字符合并成块（同一行内字符间隙 <= 0.35 * 字高 视为同一块）
    def _merge_line_chunks(row: dict) -> list[dict]:
        its = sorted(row["items"], key=lambda c: c["u0"])
        out: list[dict] = []
        for c in its:
            if out:
                prev = out[-1]
                gap = c["u0"] - prev["u1"]
                h = max(1.0, prev["v1"] - prev["v0"])
                if gap <= 0.35 * h and abs((c["v0"] + c["v1"]) / 2 - (prev["v0"] + prev["v1"]) / 2) <= 0.5 * h:
                    prev["text"] += c["text"]
                    prev["u1"] = max(prev["u1"], c["u1"])
                    prev["v0"] = min(prev["v0"], c["v0"])
                    prev["v1"] = max(prev["v1"], c["v1"])
                    continue
            out.append(dict(c))
        return out

    row_chunks = [_merge_line_chunks(r) for r in rows]

    # 3) 列聚类：按 x 区间重叠把各行的块归并成列。
    #    行内合并后仍可能把整行脚注粘成几百 pt 的超宽块，必须在聚类前剔除，
    #    否则它会与所有列重叠、把 7 列吞成 1 列（1175 p5 实测）。
    merged_widths = sorted(max(1e-3, c["u1"] - c["u0"]) for rc in row_chunks for c in rc)
    med_merged = merged_widths[len(merged_widths) // 2] if merged_widths else 1.0
    max_w = max(100.0, 5.0 * med_merged)
    dropped = [(c["u0"], c["u1"], c["text"][:20])
               for rc in row_chunks for c in rc if (c["u1"] - c["u0"]) > max_w]
    all_chunks = sorted(
        [c for rc in row_chunks for c in rc if (c["u1"] - c["u0"]) <= max_w],
        key=lambda c: c["u0"],
    )
    if len(all_chunks) < 4:
        return None, {"status": "not_table", "reason": "可用文本块过少，未形成多列表格"}
    cols: list[dict] = []
    for c in all_chunks:
        w = max(1e-3, c["u1"] - c["u0"])
        best = None
        best_ov = 0.0
        for col in cols:
            ov = min(col["u1"], c["u1"]) - max(col["u0"], c["u0"])
            if ov > 0 and ov / w > best_ov:
                best_ov = ov / w
                best = col
        if best is not None and best_ov >= 0.45:
            best["u0"] = min(best["u0"], c["u0"])
            best["u1"] = max(best["u1"], c["u1"])
            best["chunks"].append(c)
        else:
            cols.append({"u0": c["u0"], "u1": c["u1"], "chunks": [c]})
    cols.sort(key=lambda col: (col["u0"] + col["u1"]) / 2)
    # 合并中心接近的列（如不同行里同一列的左右两段文本）
    merged_cols: list[dict] = []
    for col in cols:
        if merged_cols:
            prev = merged_cols[-1]
            overlap = min(prev["u1"], col["u1"]) - max(prev["u0"], col["u0"])
            wmin = max(1e-3, min(prev["u1"] - prev["u0"], col["u1"] - col["u0"]))
            if overlap >= 0.5 * wmin:
                prev["u0"] = min(prev["u0"], col["u0"])
                prev["u1"] = max(prev["u1"], col["u1"])
                prev["chunks"].extend(col["chunks"])
                continue
        merged_cols.append(col)
    cols = merged_cols
    if len(cols) < 2:
        return None, {"status": "not_table", "reason": f"文本仅形成 {len(cols)} 列，未形成多列表格"}

    # 4) 列边界：相邻列中点作为分界
    centers = [(c["u0"] + c["u1"]) / 2 for c in cols]
    bounds = [-1e9] + [(centers[i] + centers[i + 1]) / 2 for i in range(len(centers) - 1)] + [1e9]
    nrow, ncol = len(rows), len(cols)
    grid = [["" for _ in range(ncol)] for _ in range(nrow)]
    align_ok = [[True] * ncol for _ in range(nrow)]
    for ri, rc in enumerate(row_chunks):
        for c in rc:
            cu = (c["u0"] + c["u1"]) / 2
            ci = 0
            while ci < ncol - 1 and cu > bounds[ci + 1]:
                ci += 1
            cell = grid[ri][ci]
            sep = " " if cell and c["u0"] - cols[ci]["u1"] > 0 else ""
            grid[ri][ci] = (cell + sep + c["text"]).strip()
            # 对齐判定：块中心须落在该列最终 x 区间内（容差 25% 列宽）
            col_w = max(1.0, cols[ci]["u1"] - cols[ci]["u0"])
            if not (cols[ci]["u0"] - 0.25 * col_w <= cu <= cols[ci]["u1"] + 0.25 * col_w):
                align_ok[ri][ci] = False

    col_conf = []
    for ci in range(ncol):
        flags = [align_ok[ri][ci] for ri in range(nrow) if grid[ri][ci]]
        align = sum(flags) / len(flags) if flags else 1.0
        chars = [ch for ri in range(nrow) for ch in grid[ri][ci] if not ch.isspace()]
        unk = sum(1 for ch in chars if ch == "?")
        col_conf.append(round(align * (1.0 - (unk / len(chars) if chars else 0.0)), 3))
    conf = round(sum(col_conf) / len(col_conf) * 0.9, 3)  # 文本流无网格线约束，封顶 0.9
    # 字号/字体分层
    fonts = sorted({c["font"] for c in all_chunks if c.get("font")})
    sizes = sorted({round(float(c["size"]), 1) for c in all_chunks if c.get("size")})
    xs = [round(c["u0"], 1) for c in cols] + [round(c["u1"], 1) for c in cols]
    ys = [round(r["v0"], 1) for r in rows] + [round(r["v1"], 1) for r in rows]
    diag = {
        "method": source,
        "status": "ok",
        "reason": "",
        "rows": nrow, "cols": ncol,
        "merged": 0,
        "merged_spans": [],
        "x_intervals": [[round(c["u0"], 1), round(c["u1"], 1)] for c in cols],
        "y_bands": [[round(r["v0"], 1), round(r["v1"], 1)] for r in rows],
        "fonts": fonts[:12],
        "font_sizes": sizes[:12],
        "confidence": conf,
        "col_confidence": col_conf,
        "note": "文本流聚类重建（无表格线约束，表头/跨列合并格无法识别，建议目视核对）"
                + (f"；剔除超宽文本块 {len(wide) + len(dropped)} 个（表题/页眉/脚注）"
                   if wide or dropped else ""),
        "direction": list(direction),
    }
    bbox = (min(c["u0"] for c in chunks), min(c["v0"] for c in chunks),
            max(c["u1"] for c in chunks), max(c["v1"] for c in chunks))
    tg = TableGrid(
        page=0, grid=grid, x_edges=xs, y_edges=ys, bbox=bbox,
        method=source, confidence=conf, col_confidence=col_conf, diagnostics=diag,
    )
    return tg, diag


def _word_items(page: Any) -> list[dict]:
    """PyMuPDF 词块 -> 统一 item 结构（text/x0/top/x1/bottom/font/size）。"""
    out = []
    size_map: dict[tuple[int, int], tuple[str, float]] = {}
    try:
        raw = page.get_text("rawdict")
        for blk in raw.get("blocks", []):
            for ln in blk.get("lines", []):
                for sp in ln.get("spans", []):
                    for ch in sp.get("chars", []):
                        b = ch.get("bbox")
                        if b:
                            size_map[(round(b[0], 1), round(b[1], 1))] = (sp.get("font", ""), sp.get("size", 0.0))
    except Exception:
        pass
    for w in page.get_text("words"):
        x0, y0, x1, y1, word = w[0], w[1], w[2], w[3], w[4]
        font, size = size_map.get((round(x0, 1), round(y0, 1)), ("", y1 - y0))
        out.append({"text": word, "x0": x0, "top": y0, "x1": x1, "bottom": y1,
                    "font": font, "size": size or (y1 - y0)})
    return out


def _fz_items(page: Any, glyphs: list[dict]) -> list[dict]:
    """方正页解码字形 -> item（保留字符 bbox；font 为字体短名）。"""
    rect = page.rect
    out = []
    for g in glyphs:
        if g["x1"] <= g["x0"] or g["bottom"] <= g["top"]:
            continue
        cx = (g["x0"] + g["x1"]) / 2
        cy = (g["top"] + g["bottom"]) / 2
        if not (rect.x0 - 2 <= cx <= rect.x1 + 2 and rect.y0 - 2 <= cy <= rect.y1 + 2):
            continue  # 页外杂散字形
        out.append({"text": g["text"], "x0": g["x0"], "top": g["top"], "x1": g["x1"],
                    "bottom": g["bottom"], "font": g.get("font", ""),
                    "size": round(min(g["x1"] - g["x0"], g["bottom"] - g["top"]), 1),
                    "dir": g.get("dir")})
    return out


def extract_tables_verbose(
    pdf_path: str,
    page_index: int,
    decoder: Any = None,
    block: int | None = None,
    mode: str = "auto",
    fill_merged: bool = False,
) -> dict:
    """带诊断的表格提取（CLI table / 内部调用）。

    返回 dict:
      page, kind (fz|text), mode, tables: [TableGrid], selected: int|None,
      diagnostics: {lines, tables:[...], reason, ...}
    """
    import pymupdf

    doc = pymupdf.open(pdf_path)
    try:
        pg = doc[page_index]
        is_fz = any("FzBookMaker" in (f[3] or "") for f in pg.get_fonts(full=True))
        page_dir = dominant_text_dir(pg)
        lines = detect_ruling_lines(pg)
        mt = pg.find_tables()
        mt_tabs = sorted(list(mt.tables), key=lambda t: (round(t.bbox[0], 1), round(t.bbox[1], 1)))
        line_tabs = _line_geometry_tables(pg) if not mt_tabs else []
        diag: dict[str, Any] = {
            "page": page_index + 1,
            "page_size": [round(pg.rect.width, 1), round(pg.rect.height, 1)],
            "rotation": pg.rotation,
            "kind": "fz" if is_fz else "text",
            "mode": mode,
            "text_direction": list(page_dir),
            "lines": {
                "drawings": lines["drawings"],
                "h_segments": lines["h_segments"],
                "v_segments": lines["v_segments"],
                "h_positions": [ln["pos"] for ln in lines["h_lines"]][:80],
                "v_positions": [ln["pos"] for ln in lines["v_lines"]][:80],
            },
            "tables_detected": len(mt_tabs),
            "tables": [],
            "reason": "",
        }
        if is_fz and decoder is None:
            diag["reason"] = "方正字形页需要提供字形字典 --dict"
            return {"page": page_index + 1, "kind": "fz", "mode": mode, "tables": [],
                    "selected": None, "diagnostics": diag}

        glyphs = decoder.page_glyphs(page_index) if is_fz else []
        items = _fz_items(pg, glyphs) if is_fz else _word_items(pg)

        tables: list[TableGrid] = []
        table_diags: list[dict] = []
        low_conf_note = ""

        def _add(tg: TableGrid | None, d: dict) -> None:
            if tg is not None:
                tg.page = page_index + 1
                tables.append(tg)
            table_diags.append(d)

        if mode == "auto" and not is_fz:
            # 文本页主路径保持 PyMuPDF 原生 Table（与 1.5.1 结果零差异）
            if mt_tabs:
                if len(mt_tabs) > 1 and block is None:
                    diag["reason"] = f"multiple_tables: 该页有 {len(mt_tabs)} 张表，请用 --block 指定（0..{len(mt_tabs)-1}）"
                    diag["tables"] = [{"status": "need_block", "bbox": [round(v, 1) for v in t.bbox],
                                       "rows": t.row_count, "cols": t.col_count} for t in mt_tabs]
                    return {"page": page_index + 1, "kind": "text", "mode": mode, "tables": [],
                            "selected": None, "diagnostics": diag}
                try:
                    from .table import extract_table_native
                    tg = extract_table_native(pdf_path, page_index, block=block, fill_merged=fill_merged)
                except ValueError as e:
                    diag["reason"] = str(e)
                    return {"page": page_index + 1, "kind": "text", "mode": mode, "tables": [],
                            "selected": None, "diagnostics": diag}
                if tg is not None:
                    tg.method = "native"
                    nonempty = sum(1 for r in tg.grid for c in r if c.strip())
                    capture = 1.0 if nonempty else 0.0
                    conf, col_conf = _compute_confidence(tg.grid, capture)
                    tg.confidence, tg.col_confidence = conf, col_conf
                    tg.diagnostics = {
                        "method": "native", "status": "ok", "rows": tg.n_rows, "cols": tg.n_cols,
                        "confidence": conf, "col_confidence": col_conf,
                        "note": "PyMuPDF 原生 Table（按线几何切格，合并格按 bbox 展开）",
                    }
                    _add(tg, dict(tg.diagnostics, bbox=[round(v, 1) for v in tg.bbox]))
            if not tables:
                # 原生失败 → 几何 → 文本流
                for m in ("geometry", "textflow"):
                    got = _extract_by_mode(mt_tabs or line_tabs, items, page_dir, m, fill_merged)
                    if got:
                        for tg, d in got:
                            _add(tg, d)
                        if tables and (m == "geometry" or tables[0].confidence >= 0.6):
                            break
                        if tables and tables[0].confidence < 0.6:
                            tables.clear()
                            table_diags.clear()
        else:
            if mode == "auto":
                # 方正页：几何优先，失败降级 textflow
                got = _extract_fz_mode(mt_tabs or line_tabs, items, glyphs, page_dir, "geometry", fill_merged)
                for tg, d in got:
                    _add(tg, d)
                ok_tabs = [t for t in tables if t.confidence >= 0.5 and any(c.strip() for r in t.grid for c in r)]
                if not ok_tabs:
                    tables.clear()
                    table_diags.clear()
                    got = _extract_fz_mode([], items, glyphs, page_dir, "textflow", fill_merged)
                    for tg, d in got:
                        # auto 模式：文本流重建须达到最低可信门槛，否则视为未成表。
                        # 实测封面页（1175 p1）会聚出 9×6 的伪表（置信度 0.55），
                        # 不允许把封面当表格静默返回。
                        if tg is not None and tg.confidence >= 0.6 and (
                                diag["tables_detected"] > 0
                                or (len(diag["lines"]["h_positions"]) >= 2
                                    and len(diag["lines"]["v_positions"]) >= 2)):
                            _add(tg, d)
                        elif tg is not None:
                            low_conf_note = (f"textflow_low_confidence: 文本流重建 "
                                             f"{tg.n_rows}×{tg.n_cols} 置信度 {tg.confidence} "
                                             f"或页面无线索（无表格线），判定未成表")
            else:
                src_tabs = (mt_tabs or line_tabs) if mode == "geometry" else []
                got = _extract_fz_mode(src_tabs, items, glyphs, page_dir, mode, fill_merged)
                for tg, d in got:
                    _add(tg, d)

        diag["tables"] = table_diags
        # 选择 block
        selected: int | None = None
        if tables:
            if len(tables) > 1 and block is None:
                diag["reason"] = f"multiple_tables: 该页有 {len(tables)} 张表，请用 --block 指定（0..{len(tables)-1}）"
                return {"page": page_index + 1, "kind": diag["kind"], "mode": mode, "tables": [],
                        "selected": None, "diagnostics": diag}
            if block is not None:
                if 0 <= block < len(tables):
                    selected = block
                else:
                    diag["reason"] = f"block_out_of_range: --block {block} 超出范围（共 {len(tables)} 张表）"
                    return {"page": page_index + 1, "kind": diag["kind"], "mode": mode, "tables": [],
                            "selected": None, "diagnostics": diag}
            else:
                selected = 0

        if not tables:
            if not diag["reason"]:
                diag["reason"] = low_conf_note or _explain_no_table(diag, is_fz, len(items))
        elif selected is not None:
            tg = tables[selected]
            if not any(c.strip() for r in tg.grid for c in r):
                diag["reason"] = "empty_grid: 表格已检出但所有单元格为空（文字未落入网格）"
                return {"page": page_index + 1, "kind": diag["kind"], "mode": mode, "tables": [],
                        "selected": None, "diagnostics": diag}

        return {"page": page_index + 1, "kind": diag["kind"], "mode": mode,
                "tables": tables, "selected": selected, "diagnostics": diag}
    finally:
        doc.close()


def _extract_fz_mode(
    mt_tabs: list[Any], items: list[dict], glyphs: list[dict],
    page_dir: tuple[int, int], mode: str, fill_merged: bool,
) -> list[tuple[TableGrid, dict]]:
    out: list[tuple[TableGrid, dict]] = []
    if mode == "geometry":
        tabs = list(mt_tabs)
        if not tabs:
            return out
        for ti, tab in enumerate(tabs):
            inside = [g for g in glyphs if tab.bbox[0] - 1 <= (g["x0"] + g["x1"]) / 2 <= tab.bbox[2] + 1
                      and tab.bbox[1] - 1 <= (g["top"] + g["bottom"]) / 2 <= tab.bbox[3] + 1]
            direction = _dir_of_glyphs(inside, page_dir)
            tg, d = _table_from_cells(None, tab, items, direction, fill_merged, "geometry")
            d["table_index"] = ti
            if tg is not None:
                out.append((tg, d))
        return out
    # textflow：整页字形聚类
    direction = page_dir
    tg, d = _build_textflow_grid(items, direction, "textflow")
    if tg is not None:
        out.append((tg, d))
    else:
        out.append((None, d))
    return out


def _extract_by_mode(
    mt_tabs: list[Any], items: list[dict], page_dir: tuple[int, int],
    mode: str, fill_merged: bool,
) -> list[tuple[TableGrid, dict]]:
    """文本页 geometry / textflow 提取。"""
    out: list[tuple[TableGrid, dict]] = []
    if mode == "geometry":
        if mt_tabs:
            for ti, tab in enumerate(mt_tabs):
                inside = [it for it in items
                          if tab.bbox[0] - 1 <= (it["x0"] + it["x1"]) / 2 <= tab.bbox[2] + 1
                          and tab.bbox[1] - 1 <= (it["top"] + it["bottom"]) / 2 <= tab.bbox[3] + 1]
                direction = page_dir
                tg, d = _table_from_cells(None, tab, inside, direction, fill_merged, "geometry")
                d["table_index"] = ti
                if tg is not None:
                    out.append((tg, d))
        if not out:
            tg, d = _build_textflow_grid(items, page_dir, "textflow")
            out.append((tg, d) if tg is not None else (None, d))
        return out
    tg, d = _build_textflow_grid(items, page_dir, "textflow")
    out.append((tg, d) if tg is not None else (None, d))
    return out


def _explain_no_table(diag: dict, is_fz: bool, n_items: int) -> str:
    ln = diag["lines"]
    if ln["drawings"] == 0:
        return "no_lines: 页面无矢量绘图对象（无表格线）；若为文字表格可尝试 --mode textflow"
    if ln["h_segments"] < 2 or ln["v_segments"] < 2:
        return (f"lines_insufficient: 线检测不足（横线段={ln['h_segments']}，竖线段={ln['v_segments']}），"
                f"未形成闭合网格；可尝试 --mode textflow")
    if diag["tables_detected"] == 0:
        return (f"no_closed_grid: 检测到横线 {len(ln['h_positions'])} 个位置 / 竖线 {len(ln['v_positions'])} 个位置，"
                f"但未构成闭合表格单元（线条不连续或错位）；可尝试 --mode textflow")
    return f"table_not_formed: 表格识别未产出有效单元格（页面文本项 {n_items} 个）"


def format_diagnostics(res: dict) -> str:
    """把 extract_tables_verbose 的诊断输出为人类可读文本（table --debug）。"""
    d = res.get("diagnostics", {})
    lines = d.get("lines", {})
    out = []
    out.append(f"=== 页面诊断 p{d.get('page')} ===")
    out.append(f"页型: {d.get('kind')}  页面尺寸: {d.get('page_size')}  旋转: {d.get('rotation')}°  "
               f"文字主方向: {tuple(d.get('text_direction', (1, 0)))}  模式: {d.get('mode')}")
    out.append(f"[线检测] 绘图对象 {lines.get('drawings', 0)} 个 → 横线段 {lines.get('h_segments', 0)} 条 "
               f"({len(lines.get('h_positions', []))} 个 y 位置), 竖线段 {lines.get('v_segments', 0)} 条 "
               f"({len(lines.get('v_positions', []))} 个 x 位置)")
    if lines.get("h_positions"):
        out.append("  横线 y: " + ", ".join(f"{v:.1f}" for v in lines["h_positions"][:40]))
    if lines.get("v_positions"):
        out.append("  竖线 x: " + ", ".join(f"{v:.1f}" for v in lines["v_positions"][:40]))
    out.append(f"[表格识别] PyMuPDF find_tables 检出 {d.get('tables_detected', 0)} 张")
    for i, td in enumerate(d.get("tables", [])):
        st = td.get("status", "?")
        out.append(f"  表{i}: {st} 方法={td.get('method', '')} bbox={td.get('bbox')} "
                   f"{td.get('rows', '?')}行×{td.get('cols', '?')}列 cells={td.get('cells', '?')} "
                   f"合并格={td.get('merged', 0)} 置信度={td.get('confidence', '?')} 列置信度={td.get('col_confidence', [])}")
        if td.get("x_intervals"):
            out.append("    列几何 x 区间: " + " ".join(f"[{a:.1f},{b:.1f}]" for a, b in td["x_intervals"]))
        if td.get("y_bands"):
            out.append("    行带 y 区间: " + " ".join(f"[{a:.1f},{b:.1f}]" for a, b in td["y_bands"]))
        if td.get("merged_spans"):
            ms = td["merged_spans"][:8]
            out.append("    合并格分布: " + "; ".join(
                f"r{m['r0']}-{m['r1']-1}/c{m['c0']}-{m['c1']-1}={m['value'][:12]!r}" for m in ms)
                + (" …" if len(td["merged_spans"]) > 8 else ""))
        if td.get("glyphs_in_bbox") is not None:
            out.append(f"    字形捕获: {td.get('glyphs_assigned')}/{td.get('glyphs_in_bbox')} "
                       f"capture={td.get('capture')} 非空格={td.get('nonempty_cells')} 方向={td.get('direction')}")
        if td.get("fonts") or td.get("font_sizes"):
            out.append(f"    字体分层: {td.get('fonts')} 字号: {td.get('font_sizes')}")
        if td.get("note"):
            out.append(f"    说明: {td['note']}")
        if td.get("reason"):
            out.append(f"    原因: {td['reason']}")
    if d.get("reason"):
        out.append(f"[结论] 未成表：{d['reason']}")
    elif res.get("tables"):
        t = res["tables"][res.get("selected") or 0]
        out.append(f"[结论] 成表：{t.n_rows}行×{t.n_cols}列 方法={t.method} 置信度={t.confidence} "
                   f"列置信度={t.col_confidence}")
    return "\n".join(out)
