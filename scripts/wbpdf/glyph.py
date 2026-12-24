# -*- coding: utf-8 -*-
"""字形轮廓解码引擎 —— 治国标「显示正常、复制乱码」的核心武器。

原理（来自核对指南 + 方正说明书互证）：
  · 方正书版把数字/拉丁存入符号库，字形名 G21/G22 无语义，按页随机切子集
    → 逐页字符码密码不通用；
  · 唯一稳定锚点：同一字符的矢量轮廓在全篇完全一致
    → 用轮廓哈希作键，建立全篇通用字典；
  · 字典一次认读固化，即可跨同族 PDF 复用。

本模块提供：
  GlyphDictionary  字典存取与自检（数字 0~9 覆盖率）
  GlyphDecoder     逐页把「字符码 → 字形名 → 轮廓哈希 → 真字符」
  build_dictionary 从样本页批量聚类生成待认读字典
"""
from __future__ import annotations

import hashlib
import json
import re
from collections import defaultdict
from dataclasses import dataclass, field
from io import BytesIO
from pathlib import Path
from typing import Any, Iterable

# 轮廓展开精度：与字典生成端保持一致（steps=10，坐标 round 2 位）
CURVE_STEPS = 10
ROUND_DIGITS = 2
HASH_LEN = 10


def glyph_segments(charstring: Any, steps: int = CURVE_STEPS) -> list[tuple] | None:
    """把 CFF charstring 展开为 (操作码, 点) 序列。曲线离散化为直线段。"""
    from fontTools.pens.recordingPen import RecordingPen

    pen = RecordingPen()
    try:
        charstring.draw(pen)
    except Exception:
        return None
    pts: list[tuple] = []
    cur = None
    for op, args in pen.value:
        if op == "moveTo":
            cur = args[-1]
            pts.append(("M", cur))
        elif op == "lineTo":
            cur = args[-1]
            pts.append(("L", cur))
        elif op == "curveTo":
            p0 = cur
            p1, p2, p3 = args[-3], args[-2], args[-1]
            for i in range(1, steps + 1):
                t = i / steps
                u = 1 - t
                pts.append(("L", (
                    u**3 * p0[0] + 3 * u * u * t * p1[0] + 3 * u * t * t * p2[0] + t**3 * p3[0],
                    u**3 * p0[1] + 3 * u * u * t * p1[1] + 3 * u * t * t * p2[1] + t**3 * p3[1],
                )))
            cur = p3
        elif op == "qCurveTo":
            p0 = cur
            for i in range(len(args) - 1):
                c = args[i]
                e = args[i + 1] if i + 1 < len(args) else args[-1]
                for j in range(1, steps + 1):
                    t = j / steps
                    u = 1 - t
                    pts.append(("L", (
                        u * u * p0[0] + 2 * u * t * c[0] + t * t * e[0],
                        u * u * p0[1] + 2 * u * t * c[1] + t * t * e[1],
                    )))
                p0 = e
            cur = args[-1]
        elif op == "closePath":
            pts.append(("Z", None))
    return pts


def glyph_hash(segments: list[tuple] | None, steps: int = CURVE_STEPS) -> str | None:
    """对轮廓点列取稳定哈希（md5 前 10 位），与页码/字体名/字符码无关。"""
    if not segments:
        return None
    flat = [
        (op, tuple(round(v, ROUND_DIGITS) for v in pt) if pt else None)
        for op, pt in segments
    ]
    return hashlib.md5(repr(flat).encode()).hexdigest()[:HASH_LEN]


class GlyphDictionary:
    """轮廓哈希 → 字符 的字典，负责加载、查询、覆盖自检与持久化。"""

    def __init__(self, data: dict | None = None):
        self.meta: dict = {}
        self.h2c: dict[str, str] = {}      # 哈希 -> 字符
        self.c2h: dict[str, str] = {}      # 字符 -> 主哈希（用于覆盖率核对）
        self.char_hashes: dict[str, list[str]] = {}  # 字符 -> 全部哈希（多字型：标题黑体/正文宋体等）
        self.pages: dict[str, set[int]] = defaultdict(set)
        self.declared_pages: dict[str, int] = {}  # 哈希 -> 字典声明的命中页数（权威值）
        if data is not None:
            self.load_dict(data)

    @classmethod
    def from_file(cls, path: str | Path) -> "GlyphDictionary":
        with open(path, encoding="utf-8") as fp:
            data = json.load(fp)
        obj = cls()
        obj.load_dict(data)
        obj.meta["_path"] = str(path)
        return obj

    def _register(self, char: str, h: str, info: dict | None = None) -> None:
        self.h2c[h] = char
        self.c2h.setdefault(char, h)
        hs = self.char_hashes.setdefault(char, [])
        if h not in hs:
            hs.append(h)
        if isinstance(info, dict):
            # 页数是字典固化的权威命中数；页码列表可能只是抽样示例
            if info.get("页数") is not None:
                try:
                    self.declared_pages[h] = max(self.declared_pages.get(h, 0), int(info["页数"]))
                except (TypeError, ValueError):
                    pass
            for p in info.get("页码", []) or []:
                try:
                    self.pages[h].add(int(p))
                except (TypeError, ValueError):
                    pass

    def load_dict(self, data: dict) -> None:
        """兼容字典结构：

        {'字形': {char: {'哈希': h, '页数': n, '页码': [...],
                          '其他哈希': [{'哈希': h2, '页数': n2, '页码': [...]}]}}}
        或 {hash: char}。

        同一字符在不同字型（如标题黑体 vs 正文宋体）下轮廓不同 → 多个哈希
        都指向同一字符；主哈希存 '哈希'，其余存 '其他哈希'。
        """
        self.meta = {k: v for k, v in data.items() if k not in ("字形",)}
        if "字形" in data and isinstance(data["字形"], dict):
            for char, info in data["字形"].items():
                if isinstance(info, dict):
                    entries: list[dict] = []
                    h = info.get("哈希")
                    if h:
                        entries.append(info)
                    for extra in info.get("其他哈希", []) or []:
                        if isinstance(extra, dict) and extra.get("哈希"):
                            entries.append(extra)
                    for ent in entries:
                        self._register(char, str(ent["哈希"]), ent)
                elif isinstance(info, str) and info:
                    self._register(char, info)
        else:
            for h, char in data.items():
                if isinstance(char, str):
                    self._register(char, h)

    def decode(self, h: str | None) -> str:
        """哈希解码为字符；未知返回 '?'。"""
        if not h:
            return "?"
        return self.h2c.get(h, "?")

    def coverage(self, chars: Iterable[str] = "0123456789") -> dict[str, int]:
        """返回各字符的字典命中页数（0 表示缺失）。

        单字型时优先取字典声明的页数；多字型（同一字符多个哈希）时取
        全部哈希的页码并集与各哈希声明页数的较大值，避免重复计页。
        """
        out: dict[str, int] = {}
        for c in chars:
            hs = self.char_hashes.get(c) or []
            if not hs:
                out[c] = 0
                continue
            if len(hs) == 1:
                h = hs[0]
                out[c] = (self.declared_pages[h] if h in self.declared_pages
                          else len(self.pages.get(h, set())))
                continue
            union: set[int] = set()
            decl = 0
            for h in hs:
                union |= self.pages.get(h, set())
                decl = max(decl, self.declared_pages.get(h, 0))
            out[c] = max(len(union), decl)
        return out

    def check_digits(self, min_pages: int = 20) -> tuple[bool, dict[str, int]]:
        """硬校验：数字 0~9 必须都在字典中且页数达标。

        例外：字典显式声明 "数字字形" 为 "无" 或 "部分" 时——该文档的
        FZ 子集字体不承载或只承载部分数字，其余数字由带 ToUnicode 的其它
        字体承载（如 GB/T 1175 全部、GB/T 1174 部分）——FZ 字典天然缺数字，
        数字自检不适用，返回通过但 cov 仍如实报告各数字覆盖页数。
        """
        cov = self.coverage()
        ok = all(c in self.c2h and cov.get(c, 0) >= min_pages for c in "0123456789")
        if not ok and self.meta.get("数字字形") in ("无", "部分"):
            return True, cov
        return ok, cov

    def to_file(self, path: str | Path) -> None:
        """导出为标准字典结构（含多字型 其他哈希）。"""
        out = {
            "说明": "wbpdf 字形轮廓哈希字典（键为 charstring 展开点列 md5 前10位）",
            "字形": {},
        }
        for char, hs in self.char_hashes.items():
            if not hs:
                continue
            h0 = hs[0]
            item: dict = {
                "哈希": h0,
                "页数": self.declared_pages.get(h0, len(self.pages.get(h0, set()))),
                "页码": sorted(self.pages.get(h0, set())),
            }
            others = [
                {
                    "哈希": h,
                    "页数": self.declared_pages.get(h, len(self.pages.get(h, set()))),
                    "页码": sorted(self.pages.get(h, set())),
                }
                for h in hs[1:]
            ]
            if others:
                item["其他哈希"] = others
            out["字形"][char] = item
        for k, v in self.meta.items():
            if k in ("说明", "字形") or k.startswith("_"):
                continue
            out[k] = v
        with open(path, "w", encoding="utf-8") as fp:
            json.dump(out, fp, ensure_ascii=False, indent=1)

    def __len__(self) -> int:
        return len(self.h2c)


@dataclass
class DecodeStat:
    """单页解码统计。"""

    page: int
    known: int = 0
    unknown: int = 0
    fonts: dict[str, int] = field(default_factory=dict)

    def report(self) -> str:
        return (f"p{page_label(self.page)}: 已知 {self.known} / 未知 {self.unknown} "
                f"/ 字体 {len(self.fonts)}")


def page_label(idx0: int) -> int:
    """0-based 页号转 1-based（报告用）。"""
    return idx0 + 1


def resolve_font_key(maps: dict, font_name: str) -> str | None:
    """把 rawdict 的 span 字体名解析为 page_map 的键（get_fonts 完整 BaseFont）。

    MuPDF rawdict 会把长字体名截断到 24 字符：例如完整 BaseFont
    'SGTDZM+FzBookMaker0DlFont00536873149' 在 span 里变成
    'FzBookMaker0DlFont005368'，丢掉子集后缀，导致精确匹配失败、
    整页按 '?' 输出（历史隐患：150.2 第42页 128 个未知字形即部分源于此）。
    先精确匹配；失败时按前缀匹配，且仅当该页命中唯一键时采用
    （每页每个字族只有一份子集，实测 4 本国标均唯一、无歧义）。
    """
    short = font_name.split("+")[-1]
    if short in maps:
        return short
    cands = [k for k in maps if k.startswith(short)]
    return cands[0] if len(cands) == 1 else None


class GlyphDecoder:
    """逐页解码器：字符码 → 字形名 → 轮廓哈希 → 真字符。

    流程严格对应核对指南第 4 步：
      PDF /Encoding Differences 得到 code→glyphname；
      extract_font + CFF 得到 glyphname→轮廓哈希；
      字典得到 哈希→真字符。
    """

    def __init__(self, doc: Any, dictionary: GlyphDictionary):
        self.doc = doc
        self.dict = dictionary
        self._font_cache: dict[int, dict[str, str]] = {}  # xref -> glyphname->hash
        self._blank_cache: dict[int, set[str]] = {}       # xref -> 空轮廓字形名集合
        self._charset_cache: dict[int, list[str]] = {}    # xref -> GID 顺序的字形名表
        self._cidfix_cache: dict[tuple[int, int], str] | None = None  # (xref,code)->修正字符

    def _cid_fix(self) -> dict[tuple[int, int], str]:
        """非 FZ 方正 CID 子集字体的 ToUnicode 错乱修正表（惰性扫描整本）。"""
        if self._cidfix_cache is None:
            try:
                from .cidfix import build_fix_map_for_doc

                self._cidfix_cache = build_fix_map_for_doc(self.doc)
            except Exception:
                self._cidfix_cache = {}
        return self._cidfix_cache

    def _font_charset(self, xref: int) -> list[str]:
        """CFF charset（GID 顺序，含 .notdef）。GID 即下标，用于把 texttrace
        的 glyph id 还原成字形名。"""
        if xref in self._charset_cache:
            return self._charset_cache[xref]
        names: list[str] = []
        try:
            from fontTools.cffLib import CFFFontSet

            _, _, _, buf = self.doc.extract_font(xref)
            if buf:
                fs = CFFFontSet()
                fs.decompile(BytesIO(buf), None)
                td = fs[fs.fontNames[0]]
                names = list(getattr(td, "charset", []) or [])
        except Exception:
            pass
        self._charset_cache[xref] = names
        return names

    def _glyph_hashes(self, xref: int) -> dict[str, str]:
        """解析字体 CFF，得到 {字形名: 轮廓哈希}。按 xref 缓存。"""
        if xref in self._font_cache:
            return self._font_cache[xref]
        result: dict[str, str] = {}
        blanks: set[str] = set()
        self._blank_cache[xref] = blanks
        try:
            from fontTools.cffLib import CFFFontSet

            _, _, _, buf = self.doc.extract_font(xref)
            if not buf:
                return result
            fs = CFFFontSet()
            fs.decompile(BytesIO(buf), None)
            td = fs[fs.fontNames[0]]
            cs = td.CharStrings
            for i, gname in enumerate(list(getattr(td, "charset", []) or [])):
                if gname == ".notdef":
                    continue
                try:
                    segs = glyph_segments(cs[gname])
                except Exception:
                    continue
                if not segs or not any(op != "Z" for op, _ in segs):
                    blanks.add(gname)  # 空轮廓（空白占位字形）
                    continue
                h = glyph_hash(segs)
                if h:
                    result[gname] = h
        except Exception:
            pass
        self._font_cache[xref] = result
        return result

    def _font_gid_map(self, xref: int) -> list[str]:
        """返回 GID 下标 -> 字形名的列表（缺失时回退空表）。"""
        return self._font_charset(xref)

    def _font_xrefs(self, pg: Any) -> dict[str, int]:
        """本页字体短名 -> xref（同名多份子集时取字形表更长的一份）。"""
        d: dict[str, int] = {}
        for x in pg.get_fonts(full=True):
            short = (x[3] or "").split("+")[-1]
            if short not in d or len(self._font_charset(x[0])) > len(self._font_charset(d[short])):
                d[short] = x[0]
        return d

    def _font_xrefs_multi(self, pg: Any) -> dict[str, list[int]]:
        """本页字体短名 -> [xref,...]（同一页可能有多个不同子集标签的同名字体）。"""
        d: dict[str, list[int]] = {}
        for x in pg.get_fonts(full=True):
            short = (x[3] or "").split("+")[-1]
            d.setdefault(short, []).append(x[0])
        return d

    def _pick_xref(self, xrefs: list[int], gids: list[int]) -> int:
        """同名字体多子集时，按本 span 的 gid 全部落在字形表内且可解析来挑 xref。"""
        if len(xrefs) == 1:
            return xrefs[0]
        best = xrefs[0]
        best_score = -1
        for x in xrefs:
            cs = self._font_charset(x)
            if not cs:
                continue
            g2h = self._glyph_hashes(x)
            if any(not (0 <= g < len(cs)) for g in gids):
                continue
            score = sum(1 for g in gids if (cs[g] != ".notdef"))
            if score > best_score:
                best, best_score = x, score
        return best

    def page_glyphs(self, idx: int) -> list[dict]:
        """逐字符解码（texttrace 路径，可靠版）。

        为什么不再用 rawdict 的 char['c']：MuPDF 对无 ToUnicode 的自定义
        Encoding 字体，char['c'] 是它按“字形名”猜的 Unicode（如把 G 开头的
        方正字形名 GB7 猜成 U+2556 '╖'），与 /Differences 的字符码无关，
        因此无法可靠回到 glyphname。texttrace 直接给出 glyph id，而 CFF
        charset 按 GID 排列，gid -> charset[gid] -> 轮廓哈希 完全确定
        （三本实测 8943 个方正字符 0 错位）。
        非方正字体（CID/Identity-H/ToUnicode）直接用 MuPDF 解码出的 Unicode。

        返回每字符：{"text","hash","font","is_fz","x0","top","x1","bottom"}。
        """
        pg = self.doc[idx]
        fmulti = self._font_xrefs_multi(pg)
        font_keys = self._font_xrefs(pg)
        out: list[dict] = []
        for t in pg.get_texttrace():
            key = resolve_font_key(font_keys, t.get("font", ""))
            if key is None:
                continue
            xref = self._pick_xref(fmulti.get(key) or [font_keys[key]], [int(it[1]) for it in t.get("chars", [])])
            is_fz = "FzBookMaker" in key
            if is_fz:
                charset = self._font_charset(xref)
                g2h = self._glyph_hashes(xref)
            else:
                charset, g2h = [], {}
            for item in t.get("chars", []):
                u, gid = int(item[0]), int(item[1])
                bbox = item[3]
                h = None
                if is_fz:
                    gname = charset[gid] if 0 <= gid < len(charset) else None
                    h = g2h.get(gname) if gname else None
                    if h:
                        text = self.dict.decode(h)
                    elif gname and gname in (self._blank_cache.get(xref) or ()):
                        text = " "  # 空轮廓字形：空白占位（非缺字）
                    else:
                        text = "?"
                else:
                    # 非 FZ 方正 CID 子集字体：ToUnicode 错乱项用同 ROS+CID 可信映射校正
                    fixed = self._cid_fix().get((xref, gid))
                    if fixed is not None:
                        text = fixed
                    elif 0 < u < 0x110000 and not (0xD800 <= u <= 0xDFFF):
                        text = chr(u)
                    else:
                        text = "?"
                out.append({
                    "text": text, "hash": h, "font": key, "is_fz": is_fz,
                    "x0": bbox[0], "top": bbox[1], "x1": bbox[2], "bottom": bbox[3],
                    "dir": tuple(round(float(v), 1) for v in (t.get("dir") or (1.0, 0.0))),
                })
        return out

    def page_lines(self, idx: int) -> list[dict]:
        """按几何把解码字符归行：同基线（纵向重叠>50%）为一行，行内按 x 排序。

        旋转 90° 的竖排文本（如横置宽表，字符同列、纵向逐字叠放）单独
        按「同列相邻」链成竖行，字符按自下而上（top 降序）读取——GB/T 150.2
        第 42 页表 C.4 的牌号 S30408 即此类，否则每字一行、检索/涂黑漏命中。
        """
        glyphs = self.page_glyphs(idx)
        gl = [g for g in glyphs if g["x1"] > g["x0"] and g["bottom"] > g["top"]]
        gl.sort(key=lambda g: ((g["top"] + g["bottom"]) / 2, g["x0"]))
        n = len(gl)
        # ---- 1) 竖排链：同列（x 中心接近）且纵向相邻（字高步进 0.3~0.8 倍） ----
        vnext: list[list[int]] = [[] for _ in range(n)]
        for i in range(n):
            gi = gl[i]
            wi = gi["x1"] - gi["x0"]
            hi = gi["bottom"] - gi["top"]
            ci = (gi["x0"] + gi["x1"]) / 2
            yi = (gi["top"] + gi["bottom"]) / 2
            for j in range(i + 1, n):
                gj = gl[j]
                if gj["top"] - gi["bottom"] > 0.9 * hi and gj["top"] > gi["bottom"]:
                    break
                wj = gj["x1"] - gj["x0"]
                hj = gj["bottom"] - gj["top"]
                cj = (gj["x0"] + gj["x1"]) / 2
                yj = (gj["top"] + gj["bottom"]) / 2
                if abs(ci - cj) > 0.25 * max(wi, wj):
                    continue
                # 宽度/字号需相近，避免把跨行柱状数字误粘
                if not (0.6 <= wi / wj <= 1.6 and 0.6 <= hi / hj <= 1.6):
                    continue
                d = abs(yj - yi)
                if 0.3 * min(hi, hj) <= d <= 0.8 * min(hi, hj):
                    vnext[i].append(j)
                    vnext[j].append(i)
        vert_used = [False] * n
        vlines: list[list[dict]] = []
        for i in range(n):
            if vert_used[i] or not vnext[i]:
                continue
            stack = [i]
            comp = []
            vert_used[i] = True
            while stack:
                u = stack.pop()
                comp.append(u)
                for v in vnext[u]:
                    if not vert_used[v]:
                        vert_used[v] = True
                        stack.append(v)
            if len(comp) >= 2:
                # 竖排自下而上：top 降序（仅单链；若有分叉按列排序）
                comp.sort(key=lambda k: -((gl[k]["top"] + gl[k]["bottom"]) / 2))
                vlines.append([gl[k] for k in comp])
            else:
                for k in comp:
                    vert_used[k] = False
        # 仅纯单链才视为竖排（防止网格交点误连）；重新校验相邻连续性
        vkeep: list[list[dict]] = []
        for chs in vlines:
            ok = True
            for a, b in zip(chs, chs[1:]):
                ha, hb = a["bottom"] - a["top"], b["bottom"] - b["top"]
                d = abs((a["top"] + a["bottom"]) / 2 - (b["top"] + b["bottom"]) / 2)
                if not (0.3 * min(ha, hb) <= d <= 0.8 * min(ha, hb)):
                    ok = False
                    break
            if ok:
                vkeep.append(chs)
        in_vert = {id(c) for chs in vkeep for c in chs}

        rest = [g for g in gl if id(g) not in in_vert]
        lines: list[dict] = []
        for g in rest:
            gh = g["bottom"] - g["top"]
            gy = (g["top"] + g["bottom"]) / 2
            best = None
            for ln in reversed(lines[-12:]):
                overlap = min(ln["bottom"], g["bottom"]) - max(ln["top"], g["top"])
                hmin = max(1.0, min(ln["bottom"] - ln["top"], gh))
                if overlap >= 0.5 * hmin and abs(gy - (ln["top"] + ln["bottom"]) / 2) < 0.75 * max(gh, ln["bottom"] - ln["top"]):
                    best = ln
                    break
            if best is None:
                lines.append({"top": g["top"], "bottom": g["bottom"], "chars": [g]})
            else:
                best["chars"].append(g)
                best["top"] = min(best["top"], g["top"])
                best["bottom"] = max(best["bottom"], g["bottom"])
        out: list[dict] = []
        for ln in lines:
            chars = sorted(ln["chars"], key=lambda c: c["x0"])
            out.append({
                "text": "".join(c["text"] for c in chars),
                "chars": [{"ch": c["text"], "x0": c["x0"], "top": c["top"],
                           "x1": c["x1"], "bottom": c["bottom"]} for c in chars],
                "vertical": False,
                "_top": ln["top"],
                "_x0": min(c["x0"] for c in chars),
            })
        for chs in vkeep:
            out.append({
                "text": "".join(c["text"] for c in chs),
                "chars": [{"ch": c["text"], "x0": c["x0"], "top": c["top"],
                           "x1": c["x1"], "bottom": c["bottom"]} for c in chs],
                "vertical": True,
                "_top": min(c["top"] for c in chs),
                "_x0": min(c["x0"] for c in chs),
            })
        out.sort(key=lambda ln: (ln["_top"], ln["_x0"]))
        for ln in out:
            ln.pop("_top", None)
            ln.pop("_x0", None)
        return out

    @staticmethod
    def _code_to_glyph(doc: Any, xref: int) -> dict[int, str]:
        """从 /Encoding /Differences 解析 {字符码: 字形名}。"""
        c2g: dict[int, str] = {}
        try:
            enc = doc.xref_get_key(xref, "Encoding")
            if not enc or enc[0] == "null":
                return c2g
            if enc[0] == "xref":
                ex = int(enc[1].split()[0])
                obj = doc.xref_object(ex, compressed=False)
            else:
                obj = str(enc[1])
            m = re.search(r"/Differences\s*\[(.*?)\]", obj, re.S)
            if not m:
                return c2g
            cur = 0
            for tok in m.group(1).split():
                if re.fullmatch(r"-?\d+", tok):
                    cur = int(tok)
                elif tok.startswith("/"):
                    c2g[cur] = tok[1:]
                    cur += 1
        except Exception:
            pass
        return c2g

    def page_map(self, idx: int) -> tuple[dict[str, dict[int, str]], DecodeStat]:
        """返回 (字体短名 -> {字符码: 真字符}, 解码统计)。"""
        stat = DecodeStat(page=idx)
        out: dict[str, dict[int, str]] = {}
        pg = self.doc[idx]
        for f in pg.get_fonts(full=True):
            xref, basefont = f[0], f[3]
            short = (basefont or "").split("+")[-1]
            c2g = self._code_to_glyph(self.doc, xref)
            if not c2g:
                continue
            g2h = self._glyph_hashes(xref)
            mapping: dict[int, str] = {}
            for code, gname in c2g.items():
                h = g2h.get(gname)
                if not h:
                    continue
                ch = self.dict.decode(h)
                mapping[code] = ch
                if ch == "?":
                    stat.unknown += 1
                else:
                    stat.known += 1
            mapping[32] = " "  # 空格不在 Differences 中
            out[short] = mapping
            stat.fonts[short] = len(mapping)
        return out, stat

    def decode_page_text(self, idx: int) -> tuple[str, DecodeStat]:
        """把整页文本层按字形字典还原为可读文本。

        未收录字形一律输出 "?" 并计入 stat.unknown——绝不回退为原始 glyph 码
        （原始码常落在 ASCII 区，会伪装成 !"#$ 这类“看似正常”的符号，
        比问号更危险）。
        """
        stat = DecodeStat(page=idx)
        lines = self.page_lines(idx)
        buf: list[str] = []
        for ln in lines:
            for c in ln["chars"]:
                t = c["ch"]
                buf.append(t)
                if t == "?":
                    stat.unknown += 1
                elif not t.isspace():
                    stat.known += 1
            buf.append("\n")
        for g in self.page_glyphs(idx):
            stat.fonts[g["font"]] = stat.fonts.get(g["font"], 0) + 1
        return "".join(buf), stat

    def decode_page_words(self, idx: int) -> list[dict]:
        """解码整页并保留每个字符的 bbox，供表头/表注的几何定位使用。

        每个词块形如 {"text","x0","top","x1","bottom","font"}，字段与
        pdfplumber.extract_words() 对齐，可直接喂给表格上下文捕获函数。
        """
        words: list[dict] = []
        for g in self.page_glyphs(idx):
            words.append({
                "text": g["text"], "x0": g["x0"], "top": g["top"],
                "x1": g["x1"], "bottom": g["bottom"], "font": g["font"],
            })
        return words


def build_dictionary(doc: Any, sample_pages: Iterable[int], min_pages: int = 3) -> dict:
    """从未认读样本页聚类出「哈希 → 出现页码」的候选字典骨架。

    认读流程：生成骨架后由人工/LLM 为每个哈希填字符，再落盘为标准字典。
    """
    clusters: dict[str, dict] = {}
    for pno in sample_pages:
        for f in doc[pno].get_fonts(full=True):
            xref, basefont = f[0], f[3]
            if "FzBookMaker" not in (basefont or ""):
                continue
            try:
                from fontTools.cffLib import CFFFontSet

                _, _, _, buf = doc.extract_font(xref)
                fs = CFFFontSet()
                fs.decompile(BytesIO(buf), None)
                td = fs[fs.fontNames[0]]
                cs = td.CharStrings
            except Exception:
                continue
            for gname in list(getattr(td, "charset", []) or []):
                if gname == ".notdef":
                    continue
                try:
                    h = glyph_hash(glyph_segments(cs[gname]))
                except Exception:
                    continue
                if not h:
                    continue
                c = clusters.setdefault(h, {"pages": set(), "glyph_names": set()})
                c["pages"].add(pno)
                c["glyph_names"].add(gname)
    out = {}
    for h, c in clusters.items():
        if len(c["pages"]) >= min_pages:
            out[h] = {"页数": len(c["pages"]), "页码": sorted(c["pages"]),
                      "字形名": sorted(c["glyph_names"]), "字符": ""}
    return out
