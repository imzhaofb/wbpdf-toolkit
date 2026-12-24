# -*- coding: utf-8 -*-
"""Acrobat 工作流层：整理 / 合并 / 拆分 / 安全 / 涂黑 / 水印 / 渲染。

分工：
  extract.py —— “读得对”：方正书版字形解码、逐页分流、表格落格。
  doc.py     —— “做得像 Acrobat”：页面组织、加密、涂黑、标注、预览。

两条硬规则：
  1. 所有写操作只输出新文件，绝不覆盖源 PDF。
  2. 涉及文本定位（涂黑/替换）时，方正页必须走字形解码；直接拿 PDF 原始
     文本层搜索只会命中乱码——Acrobat 的搜索/涂黑在方正页上正是因此失效。
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

import pymupdf

from .classify import PDFKind
from .glyph import GlyphDecoder, GlyphDictionary
from .pageclass import classify_page

CJK_FONT = "china-s"  # PyMuPDF 内置简体中文字体，用于水印/批注/替换文字


# --------------------------------------------------------------------------
# 页号解析与通用开关
# --------------------------------------------------------------------------

def parse_pages(spec: str | None, total: int) -> list[int]:
    """把 "1,3-5,8" 解析成 0-based 页索引列表；None/"all" 表示全部。"""
    if spec is None or str(spec).strip().lower() in ("", "all"):
        return list(range(total))
    out: list[int] = []
    for part in str(spec).split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            a, b = part.split("-", 1)
            start, end = int(a), int(b)
            if start > end:
                raise ValueError(f"页范围倒置：{part}")
            out.extend(range(start - 1, end))
        else:
            out.append(int(part) - 1)
    for i in out:
        if i < 0 or i >= total:
            raise ValueError(f"页号越界：{i + 1}（共 {total} 页）")
    if not out:
        raise ValueError("页号列表为空")
    return out


def _open(path: str | Path, password: str | None = None) -> Any:
    doc = pymupdf.open(str(path))
    # 注意：authenticate() 之后 is_encrypted 会变 False（MuPDF 认证后不再视为加密），
    # 所以必须在认证前记录原文件是否加密，否则 unprotect/info 会误报“未加密”。
    was_encrypted = bool(doc.needs_pass)
    if doc.needs_pass:
        if not password:
            doc.close()
            raise PermissionError(f"文件已加密，需提供 --password：{path}")
        if not doc.authenticate(password):
            doc.close()
            raise PermissionError(f"密码错误：{path}")
    doc.was_encrypted = was_encrypted
    return doc


def _titles(path: str | Path) -> str:
    return Path(path).stem


# --------------------------------------------------------------------------
# 信息（Acrobat 文档属性）
# --------------------------------------------------------------------------

def info(path: str | Path, password: str | None = None) -> dict:
    """文档属性 + 页型分布 + 书签 + 附件。"""
    from .pageclass import classify_pages

    doc = _open(path, password)
    try:
        pm = classify_pages(doc, path=str(path))
        counts = pm.counts()
        toc = doc.get_toc(simple=True)
        page0 = doc[0].rect if doc.page_count else pymupdf.Rect()
        meta = {k: v for k, v in (doc.metadata or {}).items() if v}
        try:
            emb = doc.embfile_names()
        except Exception:
            emb = []
        return {
            "path": str(path),
            "pages": doc.page_count,
            "size": [round(page0.width, 1), round(page0.height, 1)],
            "encrypted": bool(getattr(doc, "was_encrypted", doc.is_encrypted)),
            "metadata": meta,
            "toc": toc,
            "attachments": list(emb),
            "page_kinds": counts,
            "is_mixed": pm.is_mixed(),
        }
    finally:
        doc.close()


def info_report(d: dict) -> str:
    lines = [f"文件：{d['path']}", f"页数：{d['pages']}    页面尺寸：{d['size'][0]} x {d['size'][1]} pt"]
    lines.append(f"加密：{'是' if d['encrypted'] else '否'}")
    if d["metadata"]:
        m = d["metadata"]
        lines.append("文档属性：" + "；".join(f"{k}={v}" for k, v in list(m.items())[:6]))
    lines.append(f"书签：{len(d['toc'])} 条    附件：{len(d['attachments'])} 个")
    lines.append("页型分布：" + " / ".join(f"{k} {v}" for k, v in d["page_kinds"].items()))
    if d["is_mixed"]:
        lines.append("提示：混合型 PDF，需逐页分流（用 pageclass 查看每页类型）")
    return "\n".join(lines)


# --------------------------------------------------------------------------
# 整理（Acrobat：组织页面）
# --------------------------------------------------------------------------

def extract_pages(src: str | Path, pages: str, out: str | Path, password: str | None = None) -> dict:
    """提取指定页到新文件，保持原顺序。"""
    doc = _open(src, password)
    try:
        idx = parse_pages(pages, doc.page_count)
        dst = pymupdf.open()
        dst.insert_pdf(doc)  # 先整本拷入以保留书签/元数据
        keep = set(idx)
        # 先删除不在 keep 中的页，避免 select 打乱书签页码映射
        for i in range(doc.page_count - 1, -1, -1):
            if i not in keep:
                dst.delete_page(i)
        dst.save(str(out), garbage=3, deflate=True)
        dst.close()
        return {"out": str(out), "pages": len(idx), "kept": [i + 1 for i in idx]}
    finally:
        doc.close()


def merge(sources: Iterable[str | Path], out: str | Path, bookmarks: bool = True,
          password: str | None = None) -> dict:
    """合并多个 PDF；每个源文件生成一条一级书签（Acrobat Combine 行为）。"""
    dst = pymupdf.open()
    toc: list[list] = []
    entries = []
    for s in sources:
        src = _open(s, password)
        try:
            start = dst.page_count
            dst.insert_pdf(src)
            entries.append({"src": str(s), "from": start + 1, "to": dst.page_count})
            if bookmarks:
                toc.append([1, _titles(s), start + 1])
        finally:
            src.close()
    if toc:
        dst.set_toc(toc)
    dst.save(str(out), garbage=3, deflate=True)
    dst.close()
    return {"out": str(out), "pages": entries[-1]["to"] if entries else 0, "sources": entries}


def split(src: str | Path, out_dir: str | Path, every: int | None = None,
          ranges: str | None = None, password: str | None = None) -> dict:
    """拆分：按每 N 页，或按给定范围（"1-3,4-6"）。"""
    doc = _open(src, password)
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    names: list[str] = []
    try:
        total = doc.page_count
        if ranges:
            groups = [parse_pages(r.strip(), total) for r in ranges.split(",") if r.strip()]
            # 允许 "1-3,4-6" 这种顶层拆法；逗号既分页也分组，这里按 ";" 优先
            if ";" in ranges:
                groups = [parse_pages(r, total) for r in ranges.split(";") if r.strip()]
        elif every:
            if every < 1:
                raise ValueError("every 必须 >= 1")
            groups = [list(range(i, min(i + every, total))) for i in range(0, total, every)]
        else:
            raise ValueError("split 需要 --every 或 --ranges")
        for g in groups:
            if not g:
                continue
            part = pymupdf.open()
            keep = set(g)
            part.insert_pdf(doc)
            for i in range(total - 1, -1, -1):
                if i not in keep:
                    part.delete_page(i)
            fn = out_dir / f"{Path(src).stem}_p{g[0] + 1}-{g[-1] + 1}.pdf"
            part.save(str(fn), garbage=3, deflate=True)
            part.close()
            names.append(str(fn))
        return {"out_dir": str(out_dir), "parts": names, "count": len(names)}
    finally:
        doc.close()


def arrange(src: str | Path, out: str | Path, *, keep: str | None = None,
            delete: str | None = None, rotate: str | None = None,
            blank_after: str | None = None, password: str | None = None) -> dict:
    """整理页面：keep（保留）/ delete（删除）/ rotate（“页号:角度”）/ blank_after（插入空白页）。

    页号均指原文件 1-based 页号；旋转先作用于原页，再做保留/删除。
    blank_after 指原页号之后插入一张同尺寸空白页。
    """
    doc = _open(src, password)
    try:
        total = doc.page_count
        rotated: list[int] = []
        if rotate:
            for item in rotate.split(","):
                item = item.strip()
                if not item:
                    continue
                pno_s, deg_s = item.split(":")
                i = int(pno_s) - 1
                deg = int(deg_s) % 360
                if deg not in (0, 90, 180, 270):
                    raise ValueError(f"旋转角度只支持 90 的倍数：{deg}")
                if not (0 <= i < total):
                    raise ValueError(f"页号越界：{pno_s}")
                doc[i].set_rotation(deg)
                rotated.append(i + 1)

        if keep and delete:
            raise ValueError("keep 与 delete 不能同时使用")
        if keep:
            keep_idx = parse_pages(keep, total)
            keep_set = set(keep_idx)
            for i in range(total - 1, -1, -1):
                if i not in keep_set:
                    doc.delete_page(i)
        elif delete:
            for i in sorted(parse_pages(delete, total), reverse=True):
                doc.delete_page(i)

        inserted = []
        if blank_after:
            # 从后往前插，避免前面插入导致后面页号偏移
            targets = sorted({int(x) for x in blank_after.split(",") if x.strip()}, reverse=True)
            for t in targets:
                # 找到原页 t 在当前文档中的位置：若未被删除，最多偏移 = 已插入数
                pos = min(t, doc.page_count)
                src_rect = doc[max(pos - 1, 0)].rect
                doc.new_page(pno=pos, width=src_rect.width, height=src_rect.height)
                inserted.append(t + 1)

        doc.save(str(out), garbage=3, deflate=True)
        return {"out": str(out), "pages": doc.page_count,
                "rotated": rotated, "blank_inserted_after": sorted(inserted)}
    finally:
        doc.close()


def compress(src: str | Path, out: str | Path, level: str = "balanced",
             password: str | None = None) -> dict:
    """无损压缩（不降采样图片、不丢字体）。level: light / balanced / strong。"""
    before = os.path.getsize(src)
    doc = _open(src, password)
    try:
        opts = {
            "light": dict(garbage=1, deflate=True),
            "balanced": dict(garbage=3, deflate=True, clean=True),
            "strong": dict(garbage=4, deflate=True, clean=True,
                           deflate_images=True, deflate_fonts=True),
        }[level]
        doc.save(str(out), **opts)
    finally:
        doc.close()
    after = os.path.getsize(out)
    return {"out": str(out), "before": before, "after": after,
            "ratio": round(after / before, 3) if before else 0.0}


# --------------------------------------------------------------------------
# 安全（Acrobat：保护 / 删除安全设置）
# --------------------------------------------------------------------------

_ALLOW = {
    "print": pymupdf.PDF_PERM_PRINT,
    "print-hq": pymupdf.PDF_PERM_PRINT_HQ,
    "copy": pymupdf.PDF_PERM_COPY,
    "accessibility": pymupdf.PDF_PERM_ACCESSIBILITY,
    "annotate": pymupdf.PDF_PERM_ANNOTATE,
    "form": pymupdf.PDF_PERM_FORM,
    "modify": pymupdf.PDF_PERM_MODIFY,
    "assemble": pymupdf.PDF_PERM_ASSEMBLE,
}


def protect(src: str | Path, out: str | Path, user_pw: str = "",
            owner_pw: str = "", allow: str = "print,copy,accessibility",
            password: str | None = None) -> dict:
    """AES-256 加密。allow 逗号分隔，或 "all"/"none"。"""
    if not owner_pw:
        raise ValueError("必须提供 owner 密码（--owner-password）")
    if allow.strip().lower() == "all":
        perms = -1
    elif allow.strip().lower() == "none":
        perms = 0
    else:
        perms = 0
        for a in allow.split(","):
            a = a.strip().lower()
            if not a:
                continue
            if a not in _ALLOW:
                raise ValueError(f"未知权限：{a}（可选：{', '.join(_ALLOW)}）")
            perms |= _ALLOW[a]
    doc = _open(src, password)
    try:
        doc.save(str(out), encryption=pymupdf.PDF_ENCRYPT_AES_256,
                 owner_pw=owner_pw, user_pw=user_pw, permissions=perms,
                 garbage=3, deflate=True)
        return {"out": str(out), "encryption": "AES-256",
                "user_password": bool(user_pw), "allow": allow}
    finally:
        doc.close()


def unprotect(src: str | Path, out: str | Path, password: str) -> dict:
    """解密另存（需用户或所有者密码）。"""
    doc = _open(src, password)
    try:
        was = bool(getattr(doc, "was_encrypted", doc.is_encrypted))
        doc.save(str(out), encryption=pymupdf.PDF_ENCRYPT_NONE, garbage=3, deflate=True)
        return {"out": str(out), "was_encrypted": was}
    finally:
        doc.close()


# --------------------------------------------------------------------------
# 涂黑 / 替换（Acrobat：密文标记 + 编辑文本）
# --------------------------------------------------------------------------

@dataclass
class RedactHit:
    page: int
    kind: str
    text: str
    rect: tuple[float, float, float, float]


@dataclass
class RedactResult:
    query: str
    hits: list[RedactHit] = field(default_factory=list)
    residual: int = 0
    replaced: int = 0
    skipped_pages: list[str] = field(default_factory=list)

    def report(self) -> str:
        lines = [f"检索“{self.query}”：命中 {len(self.hits)} 处"]
        for h in self.hits[:12]:
            r = h.rect
            lines.append(f"  p{h.page} [{h.kind}] ({r[0]:.0f},{r[1]:.0f})-({r[2]:.0f},{r[3]:.0f}) {h.text}")
        if len(self.hits) > 12:
            lines.append(f"  …另有 {len(self.hits) - 12} 处")
        if self.skipped_pages:
            lines.append("跳过：" + "；".join(self.skipped_pages))
        if self.replaced:
            lines.append(f"替换写入 {self.replaced} 处（字体 {CJK_FONT}，原样式不复原）")
        lines.append("复核：" + ("残留 0 处 ✓" if self.residual == 0 else f"仍有 {self.residual} 处 ✗ 需检查"))
        return "\n".join(lines)


def _fz_lines(dec: GlyphDecoder, idx: int) -> list[dict]:
    """按几何行结构解码方正页，返回 [{"text","chars":[{ch,x0,top,x1,bottom}]}]。

    texttrace 的 gid 路径同时适用于方正字体与带 ToUnicode 的 CID 字体，
    不再依赖 rawdict 的不可靠 Unicode 猜测。
    """
    return dec.page_lines(idx)


def _find_in_fz(dec: GlyphDecoder, idx: int, query: str) -> list[tuple[str, tuple]]:
    """在方正页解码后的文本里定位 query，返回 [(命中文本, 合并 bbox)]。"""
    hits: list[tuple[str, tuple]] = []
    q = query.strip()
    if not q:
        return hits
    for line in _fz_lines(dec, idx):
        text = line["text"]
        start = 0
        while True:
            pos = text.find(q, start)
            if pos < 0:
                break
            seg = line["chars"][pos:pos + len(q)]
            if seg:
                rect = (min(c["x0"] for c in seg) - 0.6, min(c["top"] for c in seg) - 0.6,
                        max(c["x1"] for c in seg) + 0.6, max(c["bottom"] for c in seg) + 0.6)
                hits.append((q, rect))
            start = pos + len(q)
    return hits


def redact(src: str | Path, out: str | Path, query: str, pages: str | None = None,
           dict_path: str | Path | None = None, password: str | None = None,
           replacement: str | None = None, fontsize: float = 9.0) -> RedactResult:
    """按“人眼看到的文字”涂黑（或替换）。

    - 文本页：PyMuPDF 原生 search_for。
    - 方正字形页：必须给 --dict，先做字形解码再定位；否则原始文本层是乱码，
      检索会 0 命中——这正是 Acrobat 在这类国标 PDF 上搜不到字的原因。
    - 图片页（扫描件）：无文本层，标为跳过（需先 OCR；OCR 结果不可信，不做自动涂黑）。
    - 涂黑是真正删除内容流字符，不是白框遮盖。
    """
    doc = _open(src, password)
    dec = None
    gd = None
    res = RedactResult(query=query)
    try:
        total = doc.page_count
        target = parse_pages(pages, total)
        # 只在用到方正页时才加载/校验字典
        kinds = {i: classify_page(doc, i).kind for i in target}
        if any(k == PDFKind.FZBOOKMAKER for k in kinds.values()):
            if not dict_path:
                raise ValueError("该页为方正字形页，检索/涂黑必须提供字形字典 --dict")
            gd = GlyphDictionary.from_file(dict_path)
            dec = GlyphDecoder(doc, gd)

        for i in target:
            pg = doc[i]
            kind = kinds[i]
            found: list[tuple[str, tuple]] = []
            if kind == PDFKind.FZBOOKMAKER:
                found = _find_in_fz(dec, i, query)
            elif kind == PDFKind.TEXT:
                for r in pg.search_for(query):
                    found.append((query, (r.x0, r.y0, r.x1, r.y1)))
            else:
                res.skipped_pages.append(f"p{i + 1} 图片页需 OCR")
                continue
            for text, rect in found:
                res.hits.append(RedactHit(page=i + 1, kind=kind.value, text=text, rect=rect))
                annot = pg.add_redact_annot(pymupdf.Rect(*rect),
                                            text=replacement or None,
                                            fontname=CJK_FONT if replacement else None,
                                            fontsize=fontsize if replacement else None)
                annot.update()
            if found:
                pg.apply_redactions(images=pymupdf.PDF_REDACT_IMAGE_NONE)
                if replacement:
                    res.replaced += len(found)

        # 复核：涂黑后重搜，必须为 0
        if res.hits:
            for i in target:
                if kinds[i] == PDFKind.FZBOOKMAKER:
                    res.residual += len(_find_in_fz(dec, i, query))
                elif kinds[i] == PDFKind.TEXT:
                    res.residual += len(doc[i].search_for(query))
            doc.save(str(out), garbage=3, deflate=True)
        return res
    finally:
        doc.close()


# --------------------------------------------------------------------------
# 水印 / 渲染
# --------------------------------------------------------------------------

def _approx_width(text: str, fontsize: float) -> float:
    w = 0.0
    for ch in text:
        w += fontsize if ord(ch) > 0x2E80 else fontsize * 0.55
    return w


def watermark(src: str | Path, out: str | Path, text: str, pages: str | None = None,
              opacity: float = 0.15, fontsize: float | None = None,
              angle: float = 45.0, color: tuple = (0.5, 0.5, 0.5),
              password: str | None = None) -> dict:
    """斜向半透明水印（Acrobat：添加水印）。"""
    doc = _open(src, password)
    try:
        targets = parse_pages(pages, doc.page_count)
        for i in targets:
            pg = doc[i]
            pg.insert_rotation = 0
            w, h = pg.rect.width, pg.rect.height
            fs = fontsize or max(18.0, min(w, h) / max(len(text), 1) * 1.1)
            cx, cy = (pg.rect.x0 + pg.rect.x1) / 2, (pg.rect.y0 + pg.rect.y1) / 2
            tw = _approx_width(text, fs)
            start = pymupdf.Point(cx - tw / 2, cy + fs * 0.35)
            pg.insert_text(start, text, fontname=CJK_FONT, fontsize=fs,
                           color=color, fill_opacity=opacity, overlay=True,
                           morph=(pymupdf.Point(cx, cy), pymupdf.Matrix(angle)))
        doc.save(str(out), garbage=3, deflate=True)
        return {"out": str(out), "pages": len(targets), "text": text}
    finally:
        doc.close()


def render(src: str | Path, out: str | Path, page: int = 1, dpi: int = 150,
           password: str | None = None) -> dict:
    """页面渲染为 PNG（Acrobat：导出为图像 / 预览）。"""
    doc = _open(src, password)
    try:
        if not (1 <= page <= doc.page_count):
            raise ValueError(f"页号越界：{page}（共 {doc.page_count} 页）")
        pix = doc[page - 1].get_pixmap(dpi=dpi)
        Path(out).parent.mkdir(parents=True, exist_ok=True)
        pix.save(str(out))
        return {"out": str(out), "page": page, "width": pix.width, "height": pix.height, "dpi": dpi}
    finally:
        doc.close()


# --------------------------------------------------------------------------
# 书签（Acrobat：编辑书签）
# --------------------------------------------------------------------------

def set_bookmarks(src: str | Path, out: str | Path, entries: Iterable[Iterable],
                  password: str | None = None) -> dict:
    """写入书签。entries 形如 [[1,"第一章",1],[2,"1.1",3],…]（level,title,page）。"""
    doc = _open(src, password)
    try:
        toc = [[int(lv), str(title), int(pno)] for lv, title, pno in entries]
        for _, _, pno in toc:
            if not (1 <= pno <= doc.page_count):
                raise ValueError(f"书签页码越界：{pno}")
        doc.set_toc(toc)
        doc.save(str(out), garbage=3, deflate=True)
        return {"out": str(out), "bookmarks": len(toc)}
    finally:
        doc.close()


# --------------------------------------------------------------------------
# 保真复核（针对材质数据：页面操作后必须证明没改坏）
# --------------------------------------------------------------------------

def _sha16(text: str) -> str:
    import hashlib

    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def page_fingerprints(path: str | Path, dict_path: str | Path | None = None,
                      pages: str | None = None, password: str | None = None) -> list[dict]:
    """逐页指纹：判型 + 解码全文哈希 + 已知/未知字形数。

    方正页用字形字典解码后取哈希；文本页直接取文本层；图片页记空串。
    改动前后指纹相同，才说明页面操作没有动到内容。
    """
    doc = _open(path, password)
    try:
        idx = parse_pages(pages, doc.page_count)
        kinds = {i: classify_page(doc, i).kind for i in idx}
        dec = None
        if any(k == PDFKind.FZBOOKMAKER for k in kinds.values()):
            if not dict_path:
                raise ValueError("该文件含方正字形页，指纹/复核必须提供字形字典 --dict")
            dec = GlyphDecoder(doc, GlyphDictionary.from_file(dict_path))
        out: list[dict] = []
        for i in idx:
            kind = kinds[i]
            if kind == PDFKind.FZBOOKMAKER:
                text, stat = dec.decode_page_text(i)
                known, unknown = stat.known, stat.unknown
            elif kind == PDFKind.TEXT:
                text = doc[i].get_text("text")
                known = len(text.replace("\n", "").replace(" ", ""))
                unknown = 0
            else:
                text, known, unknown = "", 0, 0
            out.append({
                "page": i + 1, "kind": kind.value, "chars": len(text.replace("\n", "")),
                "known": known, "unknown": unknown, "fp": _sha16(text),
            })
        return out
    finally:
        doc.close()


@dataclass
class VerifyResult:
    pairs: list[dict] = field(default_factory=list)
    ok: bool = True

    def report(self) -> str:
        lines = [f"保真复核：{sum(1 for p in self.pairs if p['same'])}/{len(self.pairs)} 页一致"]
        for p in self.pairs:
            mark = "✓" if p["same"] else "✗"
            extra = "" if p["same"] else f"  源 {p['src_fp']} -> 产物 {p['out_fp']}"
            if p["unknown_out"] > p["unknown_in"]:
                extra += f"  未知字形 {p['unknown_in']}→{p['unknown_out']} 增多"
            lines.append(f"  {mark} 源p{p['src_page']} -> 产物p{p['out_page']} [{p['kind']}] "
                         f"{p['chars_in']} 字{extra}")
        lines.append("结论：" + ("通过，内容未被改动 ✓" if self.ok else "存在不一致 ✗ 需回查"))
        return "\n".join(lines)


def verify(src: str | Path, out: str | Path, dict_path: str | Path | None = None,
           src_pages: str | None = None, out_pages: str | None = None,
           password: str | None = None) -> VerifyResult:
    """比对原文件与产物中对应页的解码指纹，确认页面操作无损。

    src_pages/out_pages 用 1-based 页范围（如 "42,43" / "1,2"），默认按同序全量对应。
    """
    fp_in = page_fingerprints(src, dict_path, src_pages, password)
    fp_out = page_fingerprints(out, dict_path, out_pages, password)
    if len(fp_in) != len(fp_out):
        raise ValueError(f"页数不匹配：源 {len(fp_in)} 页，产物 {len(fp_out)} 页（用 --src-pages/--out-pages 指定对应）")
    res = VerifyResult()
    for a, b in zip(fp_in, fp_out):
        same = a["fp"] == b["fp"] and a["unknown"] == b["unknown"]
        res.pairs.append({
            "src_page": a["page"], "out_page": b["page"], "kind": a["kind"],
            "same": same, "src_fp": a["fp"], "out_fp": b["fp"],
            "chars_in": a["chars"], "chars_out": b["chars"],
            "unknown_in": a["unknown"], "unknown_out": b["unknown"],
        })
        if not same:
            res.ok = False
    return res
