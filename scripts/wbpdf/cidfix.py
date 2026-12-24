# -*- coding: utf-8 -*-
"""非 FZ 方正 CID 子集字体的 ToUnicode 映射错乱：检测与轮廓/参考映射修复原型。

背景（实测 GB/T 1174-2022 第 2 页）：
  方正书版 PDF 的正文/页眉还使用另一类「Founder PKU*」CID 子集字体
  （Type0 + CIDFontType0/CFF + Identity-H，带 ToUnicode）。它们的 ToUnicode
  由制作工具生成，部分条目把 ASCII 槽位的字形映成生僻 CJK / PUA / 全角：
    E-HZ9-PK7483a5：CID 67 -> 犅(U+7285)，CID 72 -> 犌(U+728C)，CID 85 -> 犜(U+729C)
  而同一 PDF 内同一 ROS（Founder/PKUE1）同 CID 的另一子集字体 E-BZ9-PK748344
  的 ToUnicode 是正确的全角映射：
    CID 67 -> Ｂ(U+FF22)，CID 72 -> Ｇ(U+FF27)，CID 85 -> Ｔ(U+FF34)
  CID-keyed CFF 的 CID 在相同 ROS 下语义稳定，因此可用「同 ROS + 同 CID」的
  可信映射（或本地参考完整字库的 cmap→CID 表）校正，不靠猜。

检测口径（非 FZ 字体，一票即报）：
  - pua：ToUnicode 映到私用区 U+E000–U+F8FF；
  - ascii_slot_to_cjk：CID/码位 ≤ 0x7F（ASCII 槽）却映到 CJK 统一表意（U+3400–U+9FFF）；
  - compat_ideo：ASCII 槽映到 CJK 兼容表意（U+F900–U+FAFF）。
  另输出低风险 width_fullwidth：ASCII 槽映到全角 ASCII（U+FF01–FF5E）——通常是
  制作工具的全角化，不判错，仅提示可做 NFKC 归一。

修复优先级：
  1) 本地参考完整方正字库（--ref-font，仅本地使用、不随工具分发）：CFF ROS 匹配，
     cmap 的 Unicode→GID + charset GID→CID 得到 CID→Unicode；
  2) 同一 PDF 内其它非 FZ CID 子集字体（同 ROS + 同 CID）的非异常映射（证据明确时）；
  3) 人工目视确认表 FOUNDER_CID_MANUAL_FIX（轮廓渲染 + 页内上下文认读）；
  4) PKUE1 全角 ASCII 槽位规则（CID 1–127，CID = ASCII + 1）；
  5) 仍无：如实列 needs_font（所需 ROS / 嵌入字体名），不硬猜。
  注：2026-12-16 起以上 1)–4) 已覆盖库内 38 本错乱 PDF 的全部 1356 条错乱条目。

本模块只读源 PDF；patch_pdf() 只写新文件。
"""
from __future__ import annotations

import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from io import BytesIO
from pathlib import Path
from typing import Any, Iterable

FZ_MARK = "FzBookMaker"

# ---------------------------------------------------------------- 已知编码规则 / 人工目视确认表
# Founder PKU* 是方正书版自有 CID 排序（与 Adobe-GB1 不同：Adobe-GB1 的 ASCII 比例字在
# CID 1–95，而 PKUE1 把 CID 1–127 用作「全角 ASCII」槽位，CID = ASCII 码 + 1，
# 例如 CID 66→Ａ、CID 73→Ｈ、CID 125→｜）。2026-12-16 对全库 38 本错乱 PDF 的 283 条
# 「无同文档证据」条目逐条核对：跨文档一致候选 100% 符合该规律，并抽样用嵌入 CFF
# 轮廓 + 页内上下文目视确认（GB/T 1174 页眉 ＧＢ／Ｔ、GB/T 16507.4 公式绝对值竖线等）。
def _pku_fullwidth(cid: int) -> str | None:
    """PKUE1 全角 ASCII 槽位规则：CID 1–127 → 全角 ASCII（CID = ASCII 码 + 1）。"""
    if not 1 <= cid <= 127:
        return None
    cp = cid - 1
    if 33 <= cp <= 126:
        return chr(cp + 0xFEE0)
    if cp == 32:
        return "\u3000"
    return None


# 全库 7 个「无任何跨文档候选」的 (Ordering, CID) 条目：由嵌入子集 CFF 轮廓直接渲染成图，
# 结合页内上下文与同族稳定映射目视认读后固化（未用 OCR 猜读；证据见 out/cidfix/B_诊断报告.md）：
#   PKUE1 394 = '-'  : "Hot-rolled plates"、"2017-02-28" 的短连字符（同族 CID 223 为更宽的 '－'）
#   PKUE1 125 = '｜' : 公式绝对值竖线（GB/T 16507.4 A.17 式），与槽位规则 CID 125 一致
#   PKUF1 427 = 'ϕ'  : "试样直径为 ϕ12 mm / ϕ426 mm" 的直体 phi；同族 CID 452 稳定映射为花体 'φ'
#   PKUF1 653 = '‴'  : "需要惯性矩（I‴）" 的三撇上标（轮廓为 3 个斜撇）
#   PKUO1 6218 = '│'、6219 = '─' : 牌号成分图/表中的竖线、横线线元
#   PKUO1 6728 = '*'  : 表头“有“*”符号…”与表中 60*、65* 的六瓣星形脚注星号
FOUNDER_CID_MANUAL_FIX: dict[tuple[str, int], str] = {
    ("PKUE1", 394): "-",
    ("PKUE1", 125): "\uff5c",
    ("PKUF1", 427): "\u03d5",
    ("PKUF1", 653): "\u2034",
    ("PKUO1", 6218): "\u2502",
    ("PKUO1", 6219): "\u2500",
    ("PKUO1", 6728): "*",
}


# ---------------------------------------------------------------- CMap 解析
def parse_tounicode(data: bytes) -> dict[int, str]:
    """解析 ToUnicode CMap，返回 {code: 目标字符串}。支持 bfchar 与 bfrange。"""
    s = data.decode("latin-1", errors="replace")

    def hex_to_str(h: str) -> str:
        h = re.sub(r"\s+", "", h)
        if len(h) % 4 == 0:
            return "".join(chr(int(h[i:i + 4], 16)) for i in range(0, len(h), 4))
        return chr(int(h, 16))

    out: dict[int, str] = {}
    # bfchar
    for block in re.findall(r"beginbfchar(.*?)endbfchar", s, re.S):
        for a, b in re.findall(r"<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>", block):
            out[int(a, 16)] = hex_to_str(b)
    # bfrange
    for block in re.findall(r"beginbfrange(.*?)endbfrange", s, re.S):
        # 先匹配 <a> <b> <c> 或 [<..> ...]
        for m in re.finditer(
            r"<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>\s*(<([0-9A-Fa-f]+)>|\[(.*?)\])",
            block, re.S,
        ):
            a, b = int(m.group(1), 16), int(m.group(2), 16)
            if m.group(4) is not None:
                base = hex_to_str(m.group(4))
                if len(base) == 1:
                    start = ord(base)
                    for k in range(b - a + 1):
                        if a + k > 0x10FFFF:
                            break
                        out[a + k] = chr(start + k)
                else:
                    for k in range(b - a + 1):
                        out[a + k] = base
            else:
                arr = re.findall(r"<([0-9A-Fa-f]+)>", m.group(5) or "")
                for k, h in enumerate(arr[: b - a + 1]):
                    out[a + k] = hex_to_str(h)
    return out


def _fmt_hex(n: int, width: int = 4) -> str:
    return f"{n:0{width}X}"


# ---------------------------------------------------------------- 异常判定
def anomaly_kind(cid: int, uni: str) -> str | None:
    """对单个 (CID/码位, ToUnicode 目标字符) 判定异常类型；正常返回 None。"""
    if not uni or len(uni) != 1:
        return None
    u = ord(uni)
    if 0xE000 <= u <= 0xF8FF:
        return "pua"
    if cid <= 0x7F:
        if 0x3400 <= u <= 0x9FFF:
            return "ascii_slot_to_cjk"
        if 0xF900 <= u <= 0xFAFF:
            return "ascii_slot_to_compat"
    return None


def _sane_score(uni: str) -> int:
    """可信映射打分：ASCII 可打印 > 全角 ASCII > 常见标点/CJK > 生僻 CJK > PUA。"""
    if not uni:
        return -1000
    u = ord(uni[0])
    if 0xE000 <= u <= 0xF8FF:
        return -1000
    if 0x20 <= u <= 0x7E:
        return 100
    if 0xFF01 <= u <= 0xFF5E:
        return 80
    if 0x3000 <= u <= 0x303F or 0x2000 <= u <= 0x206F:
        return 60
    if 0x4E00 <= u <= 0x9FFF:
        # 常见汉字（U+4E00–U+9FFF 前段/GB2312 常用字视为更可信）
        return 50 if u <= 0x7FFF else 20
    if 0x3400 <= u <= 0x4DBF:
        return 30
    return 10


def _is_fullwidth_ascii(cid: int, uni: str) -> bool:
    return bool(uni and len(uni) == 1 and cid <= 0x7F and 0xFF01 <= ord(uni) <= 0xFF5E)


# ---------------------------------------------------------------- 字体信息
@dataclass
class CidFontInfo:
    basefont: str
    ros: tuple[str, str, int] | None
    cids: list[int]                 # gid 顺序的 CID 列表（不含 .notdef）
    tounicode: dict[int, str]       # code -> char（Identity-H: code 即 CID）
    xrefs: set[int] = field(default_factory=set)
    tu_xrefs: set[int] = field(default_factory=set)
    embedded_ext: str = ""
    is_identity_h: bool = False
    pages: set[int] = field(default_factory=set)


def _parse_cid_names(charset: Iterable[str]) -> list[int]:
    out = []
    for gn in charset:
        if gn == ".notdef":
            continue
        m = re.fullmatch(r"cid(\d+)", gn)
        if m:
            out.append(int(m.group(1)))
        elif gn.isdigit():
            out.append(int(gn))
        else:
            out.append(-1)
    return out


def _font_info_from_doc(doc: Any, xref: int, basefont: str) -> CidFontInfo | None:
    """解析 Type0/CIDFontType0 且内嵌 CFF 的非 FZ 字体；不是则返回 None。"""
    try:
        enc = doc.xref_get_key(xref, "Encoding")
        enc_name = enc[1] if enc else ""
        desc = doc.xref_get_key(xref, "DescendantFonts")
        if not desc or desc[0] != "array":
            return None
        m = re.search(r"(\d+)\s+0\s+R", desc[1])
        if not m:
            return None
        desc_xref = int(m.group(1))
        d_obj = doc.xref_object(desc_xref, compressed=False)
        if "CIDFontType0" not in d_obj:
            return None
        ros_m = re.search(
            r"/CIDSystemInfo\s*<<(.*?)>>", d_obj, re.S
        )
        ros = None
        if ros_m:
            reg = re.search(r"/Registry\s*\(([^)]*)\)", ros_m.group(1))
            ordg = re.search(r"/Ordering\s*\(([^)]*)\)", ros_m.group(1))
            sup = re.search(r"/Supplement\s*(\d+)", ros_m.group(1))
            if reg and ordg:
                ros = (reg.group(1), ordg.group(1), int(sup.group(1)) if sup else 0)
        tu = doc.xref_get_key(xref, "ToUnicode")
        tu_map: dict[int, str] = {}
        tu_xrefs: set[int] = set()
        if tu and tu[0] == "xref":
            tx = int(tu[1].split()[0])
            tu_xrefs.add(tx)
            try:
                tu_map = parse_tounicode(doc.xref_stream(tx) or b"")
            except Exception:
                tu_map = {}
        cids: list[int] = []
        ext = ""
        try:
            _, ext, _, buf = doc.extract_font(xref)
            if buf:
                from fontTools.cffLib import CFFFontSet

                fs = CFFFontSet()
                fs.decompile(BytesIO(buf), None)
                td = fs[fs.fontNames[0]]
                if ros is None:
                    r = getattr(td, "ROS", None)
                    if r:
                        ros = (str(r[0]), str(r[1]), int(r[2]))
                cids = _parse_cid_names(getattr(td, "charset", []) or [])
        except Exception:
            pass
        if not cids and not tu_map:
            return None
        return CidFontInfo(
            basefont=basefont, ros=ros, cids=cids, tounicode=tu_map,
            xrefs={xref}, tu_xrefs=tu_xrefs, embedded_ext=ext or "",
            is_identity_h=("Identity-H" in (basefont or "") or "Identity-H" in enc_name),
        )
    except Exception:
        return None


# ---------------------------------------------------------------- 参考字库
def build_ref_from_font_files(files: Iterable[str | Path]) -> dict[tuple, dict[int, str]]:
    """从本地完整方正 CFF/OTF 字库构建 {(Registry,Ordering): {CID: 字符}}。

    仅本地使用、不打包分发。需要字体同时含 CFF charset(GID→CID) 与 cmap(Unicode→GID)。
    若字体无 cmap（纯 CID CFF）则跳过并在返回值 _notes 说明。
    """
    from fontTools.cffLib import CFFFontSet
    from fontTools.ttLib import TTFont

    table: dict[tuple, dict[int, str]] = defaultdict(dict)
    notes: dict[str, str] = {}
    for f in files:
        p = Path(f)
        try:
            tt = TTFont(str(p), lazy=True)
            if "CFF " not in tt:
                notes[str(p)] = "非 CFF/OTF 字体，跳过"
                tt.close()
                continue
            cff = tt["CFF "].cff
            td = cff[cff.fontNames[0]]
            ros = getattr(td, "ROS", None)
            if not ros:
                notes[str(p)] = "非 CID-keyed CFF，跳过"
                tt.close()
                continue
            key = (str(ros[0]), str(ros[1]))
            charset = getattr(td, "charset", []) or []
            gid2cid: list[int] = []
            for gn in charset:
                m = re.fullmatch(r"cid(\d+)", gn or "")
                gid2cid.append(int(m.group(1)) if m else -1)
            cmap = tt.getBestCmap() or {}
            n = 0
            for cp, gname in cmap.items():
                gid = tt.getGlyphID(gname)
                if 0 <= gid < len(gid2cid) and gid2cid[gid] >= 0:
                    table[key][gid2cid[gid]] = chr(cp)
                    n += 1
            notes[str(p)] = f"ROS={ros}, 映射 {n} 条"
            tt.close()
        except Exception as e:
            notes[str(p)] = f"解析失败：{e}"
    table["_notes"] = notes  # type: ignore[assignment]
    return table


# ---------------------------------------------------------------- 扫描 / 修复
def scan_doc(doc: Any, ref_table: dict | None = None) -> dict:
    """扫描整本 PDF 的非 FZ CID 子集字体，返回检测与可修复映射。

    返回:
      {
        "fonts": {basefont: {...证据...}},
        "findings": [...],
        "fixes": {(xref, code): 修正字符},
        "needs_fonts": [{"ros": "...", "font": "...", "codes": [...]}],
        "summary": {...}
      }
    """
    fonts: dict[str, CidFontInfo] = {}
    for pno in range(doc.page_count):
        try:
            fl = doc[pno].get_fonts(full=True)
        except Exception:
            continue
        for fitem in fl:
            xref, basefont = fitem[0], fitem[3] or ""
            if FZ_MARK in basefont:
                continue
            info = _font_info_from_doc(doc, xref, basefont)
            if not info:
                continue
            cur = fonts.get(basefont)
            if cur is None:
                info.pages = {pno + 1}
                fonts[basefont] = info
            else:
                cur.xrefs |= info.xrefs
                cur.tu_xrefs |= info.tu_xrefs
                cur.tounicode.update(info.tounicode)
                if not cur.cids:
                    cur.cids = info.cids
                if not cur.ros:
                    cur.ros = info.ros
                cur.pages.add(pno + 1)

    # 汇总 (ROS, CID) 的候选映射，用于同文档交叉校正
    cand: dict[tuple, list[tuple[str, int, str]]] = defaultdict(list)  # (ros,cid)->[(char, score, basefont)]
    for bf, info in fonts.items():
        if not info.ros:
            continue
        key = (info.ros[0], info.ros[1], info.ros[2])
        for cid, uni in info.tounicode.items():
            if cid == 0:
                continue
            cand[(key, cid)].append((uni, _sane_score(uni), bf))
    # 参考完整字库覆盖（优先级最高）
    ref_map: dict[tuple, dict[int, str]] = {}
    if ref_table:
        for k, v in ref_table.items():
            if k != "_notes" and isinstance(v, dict):
                ref_map[k] = v

    findings: list[dict] = []
    fixes: dict[tuple[int, int], str] = {}
    needs: dict[tuple, dict] = {}
    for bf, info in sorted(fonts.items(), key=lambda kv: min(kv[1].pages or {0})):
        if not (info.ros and info.ros[0] == "Founder"):
            continue  # 仅针对方正 Founder PKU* CID 子集；HiddenHorzOCR 等 PUA 层不在此列
        pages = sorted(info.pages)
        for cid, uni in sorted(info.tounicode.items()):
            if cid == 0:
                continue
            kind = anomaly_kind(cid, uni)
            fw = None
            if not kind and _is_fullwidth_ascii(cid, uni):
                fw = "width_fullwidth"
            if not kind and not fw:
                continue
            # 寻找可信候选
            fixed = None
            source = ""
            if info.ros:
                rk = info.ros
                rv = ref_map.get((rk[0], rk[1]))
                if rv and cid in rv and rv[cid] != uni and not anomaly_kind(cid, rv[cid]):
                    fixed, source = rv[cid], "local_ref_font"
                if fixed is None:
                    key = ((rk[0], rk[1], rk[2]), cid)
                    alt = sorted(
                        {(u, score, f) for u, score, f in cand.get(key, []) if u != uni and score > 0},
                        key=lambda t: (-t[1], t[2]),
                    )
                    if alt:
                        fixed, source = alt[0][0], f"same_doc:{alt[0][2]}"
                if fixed is None:
                    ch = FOUNDER_CID_MANUAL_FIX.get((rk[1], cid))
                    if ch and not anomaly_kind(cid, ch):
                        fixed, source = ch, "manual_outline_context"
                if fixed is None and rk[1] == "PKUE1":
                    ch = _pku_fullwidth(cid)
                    if ch and not anomaly_kind(cid, ch):
                        fixed, source = ch, "pku_ordering_rule"
            if kind:
                findings.append({
                    "severity": "error", "kind": kind, "basefont": bf,
                    "ros": "/".join(map(str, info.ros)) if info.ros else "",
                    "code": cid, "bad": uni, "bad_cp": f"U+{ord(uni):04X}",
                    "fix": fixed, "fix_source": source, "pages": pages,
                    "xrefs": sorted(info.xrefs),
                })
                if fixed:
                    for x in info.xrefs:
                        fixes[(x, cid)] = fixed
                else:
                    rk = "/".join(map(str, info.ros)) if info.ros else "未知ROS"
                    ent = needs.setdefault((rk, bf), {"ros": rk, "font": bf, "codes": [], "chars": []})
                    ent["codes"].append(cid)
                    ent["chars"].append(uni)
            elif fw:
                findings.append({
                    "severity": "warn", "kind": fw, "basefont": bf,
                    "ros": "/".join(map(str, info.ros)) if info.ros else "",
                    "code": cid, "bad": uni, "bad_cp": f"U+{ord(uni):04X}",
                    "fix": None, "fix_source": "", "pages": pages,
                    "xrefs": sorted(info.xrefs),
                })
    summary = {
        "cid_fonts": len(fonts),
        "founder_cid_fonts": sum(1 for i in fonts.values() if i.ros and i.ros[0] == "Founder"),
        "errors": sum(1 for f in findings if f["severity"] == "error"),
        "fixable": sum(1 for f in findings if f["severity"] == "error" and f["fix"]),
        "needs_font": sum(1 for f in findings if f["severity"] == "error" and not f["fix"]),
        "warnings_fullwidth": sum(1 for f in findings if f["severity"] == "warn"),
    }
    return {
        "fonts": fonts, "findings": findings, "fixes": fixes,
        "needs_fonts": list(needs.values()), "summary": summary,
    }


def _rebuild_cmap(info: CidFontInfo, tu_map: dict[int, str]) -> bytes:
    """生成标准 ToUnicode CMap 流（Identity-H）。"""
    reg, ordg, sup = info.ros if info.ros else ("Founder", "PKU", 0)
    lines = [
        "/CIDInit /ProcSet findresource begin",
        "12 dict begin",
        "begincmap",
        "/CIDSystemInfo << /Registry (%s) /Ordering (%s) /Supplement %d >> def" % (reg, ordg, sup),
        "/CMapName /wbpdf-fixed def",
        "/CMapVersion 1.000 def",
        "/CMapType 2 def",
        "1 begincodespacerange",
        "<0000> <FFFF>",
        "endcodespacerange",
    ]
    items = sorted(tu_map.items())
    for i in range(0, len(items), 100):
        chunk = items[i:i + 100]
        lines.append(f"{len(chunk)} beginbfchar")
        for code, ch in chunk:
            enc = "".join(_fmt_hex(ord(c)) for c in ch)
            lines.append(f"<{_fmt_hex(code)}> <{enc}>")
        lines.append("endbfchar")
    lines += ["endcmap", "CMapName currentdict /CMap defineresource pop", "end", "end"]
    return ("\n".join(lines) + "\n").encode("latin-1")


def patch_pdf(src_pdf: str | Path, out_pdf: str | Path,
              ref_fonts: Iterable[str | Path] | None = None) -> dict:
    """检测并写出修复后的新 PDF（只改错乱的 ToUnicode CMap，不动页面内容流）。

    返回 scan 结果摘要（fixes 应用数量）。若无可修项也会写出原样副本。
    """
    import pymupdf

    ref_table = build_ref_from_font_files(list(ref_fonts)) if ref_fonts else None
    doc = pymupdf.open(str(src_pdf))
    scan = scan_doc(doc, ref_table=ref_table)
    fixes = scan["fixes"]
    fonts: dict[str, CidFontInfo] = scan["fonts"]
    # 按字体聚合修正
    by_font: dict[str, dict[int, str]] = defaultdict(dict)
    for (xref, code), ch in fixes.items():
        for bf, info in fonts.items():
            if xref in info.xrefs:
                by_font[bf][code] = ch
                break
    patched = 0
    for bf, corr in by_font.items():
        info = fonts[bf]
        new_map = dict(info.tounicode)
        new_map.update(corr)
        new_stream = _rebuild_cmap(info, new_map)
        for tx in info.tu_xrefs:
            try:
                doc.update_stream(tx, new_stream)
                patched += 1
            except Exception:
                pass
    Path(out_pdf).parent.mkdir(parents=True, exist_ok=True)
    doc.save(str(out_pdf), garbage=3, deflate=True)
    doc.close()
    return {
        "src": str(src_pdf), "out": str(out_pdf),
        "summary": scan["summary"], "needs_fonts": scan["needs_fonts"],
        "patched_tounicode_streams": patched,
        "findings": scan["findings"][:200],
    }


def build_fix_map_for_doc(doc: Any) -> dict[tuple[int, int], str]:
    """供 GlyphDecoder 调用：返回 {(font_xref, code): 修正字符}。"""
    try:
        return scan_doc(doc)["fixes"]
    except Exception:
        return {}


def format_findings_report(result: dict) -> str:
    lines = []
    s = result.get("summary", {})
    lines.append(
        "非 FZ CID ToUnicode 检测：CID 字体 {cid_fonts} / 错乱 {errors}（可修 {fixable} / 缺参考字库 {needs_font}）/ 全角提示 {warnings_fullwidth}".format(**s)
    )
    for f in result.get("findings", []):
        if f["severity"] == "error":
            fx = f"→ {f['fix']} ({f['fix_source']})" if f["fix"] else "→ 待参考字库"
            lines.append(
                f"  [错误] p{','.join(map(str, f['pages'][:6]))} {f['basefont']} ROS={f['ros']} "
                f"CID {f['code']} = {f['bad']} ({f['bad_cp']}) {fx}"
            )
    for n in result.get("needs_fonts", []):
        lines.append(f"  [缺字库] ROS={n['ros']} 字体 {n['font']}，待校 CID {n['codes']} 字符 {''.join(n['chars'])}")
    return "\n".join(lines)
