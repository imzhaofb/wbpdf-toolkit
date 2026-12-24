# -*- coding: utf-8 -*-
"""进阶能力：表单 / 数字签名 / PDF/A 结构预检。

选型（全部先查过 GitHub，不重复造轮子）：
  - 表单读写：PyMuPDF 原生 Widget API（add_widget / widgets / bake）。
  - 数字签名：pyHanko（MIT，GitHub mvalvekens/pyhanko，PKCS#12 + PAdES 基线，增量签名不破坏原签名）。
  - PDF/A 预检：本模块做结构审计（字体嵌入、加密、XMP 声明、OutputIntent、
    脚本、XFA、图片 DPI 等）；正式合规判定仍需 veraPDF / Adobe Preflight，
    转换需 Ghostscript——本机未安装，如实标注不伪装成“已通过 PDF/A”。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pymupdf

from .doc import _open

_TYPE_ZH = {
    "text": "文本框",
    "checkbox": "复选框",
    "radiobutton": "单选钮",
    "combobox": "下拉框",
    "listbox": "列表框",
    "signature": "签名域",
    "button": "按钮",
    "unknown": "未知",
}


def _wtype_name(t: int) -> str:
    consts = {
        "text": pymupdf.PDF_WIDGET_TYPE_TEXT,
        "checkbox": pymupdf.PDF_WIDGET_TYPE_CHECKBOX,
        "radiobutton": pymupdf.PDF_WIDGET_TYPE_RADIOBUTTON,
        "combobox": pymupdf.PDF_WIDGET_TYPE_COMBOBOX,
        "listbox": pymupdf.PDF_WIDGET_TYPE_LISTBOX,
        "signature": pymupdf.PDF_WIDGET_TYPE_SIGNATURE,
        "button": pymupdf.PDF_WIDGET_TYPE_BUTTON,
    }
    for k, v in consts.items():
        if t == v:
            return k
    return "unknown"


# --------------------------------------------------------------------------
# 表单（Acrobat：填写和签名）
# --------------------------------------------------------------------------

def forms_list(src: str | Path, password: str | None = None) -> list[dict]:
    """列出全部表单字段（页码、字段名、类型、当前值、状态）。"""
    doc = _open(src, password)
    try:
        out: list[dict] = []
        for pno in range(doc.page_count):
            for w in doc[pno].widgets():
                t = _wtype_name(w.field_type)
                states = None
                if t in ("checkbox", "radiobutton"):
                    try:
                        states = w.button_states()
                    except Exception:
                        states = None
                out.append({
                    "page": pno + 1,
                    "name": w.field_name,
                    "type": t,
                    "type_zh": _TYPE_ZH.get(t, t),
                    "value": w.field_value,
                    "rect": [round(v, 1) for v in (w.rect.x0, w.rect.y0, w.rect.x1, w.rect.y1)],
                    "states": states,
                })
        return out
    finally:
        doc.close()


def forms_report(fields: list[dict]) -> str:
    if not fields:
        return "该 PDF 不含可填写表单字段。"
    lines = [f"表单字段：{len(fields)} 个"]
    for f in fields:
        lines.append(f"  p{f['page']}  {f['name']}  [{f['type_zh']}]  值={f['value']!r}  "
                     f"位置={f['rect']}")
    return "\n".join(lines)


def fill_forms(src: str | Path, out: str | Path, values: dict[str, Any],
               flatten: bool = False, password: str | None = None) -> dict:
    """按字段名填值。values: {"name":"张三","agree":true}；flatten=True 后固化为页面内容。"""
    doc = _open(src, password)
    try:
        hit: list[str] = []
        missing: list[str] = []
        skipped: list[str] = []
        names_seen = set()
        for pno in range(doc.page_count):
            for w in doc[pno].widgets():
                names_seen.add(w.field_name)
                if w.field_name not in values:
                    continue
                t = _wtype_name(w.field_type)
                val = values[w.field_name]
                if t == "checkbox":
                    w.field_value = w.on_state() if bool(val) else "Off"
                    w.update()
                elif t == "signature":
                    skipped.append(f"{w.field_name}（签名域须用 sign 命令）")
                    continue
                elif t in ("radiobutton", "combobox", "listbox", "text", "button"):
                    if isinstance(val, (list, tuple)):
                        val = val[0] if val else ""
                    w.field_value = str(val)
                    w.update()
                else:
                    skipped.append(f"{w.field_name}（类型 {t} 不支持）")
                    continue
                hit.append(w.field_name)
        missing = sorted(set(values) - names_seen)
        if missing:
            raise ValueError(f"字段不存在：{missing}（文件内字段：{sorted(names_seen)}）")
        if flatten:
            doc.bake()
        doc.save(str(out), garbage=3, deflate=True)
        return {"out": str(out), "filled": hit, "skipped": skipped, "flatten": flatten}
    finally:
        doc.close()


# --------------------------------------------------------------------------
# 数字签名（pyHanko）
# --------------------------------------------------------------------------

def _cert_subject(cert: Any) -> str:
    """从 pyHanko 的证书对象里只取主题常用名，避免打印整份证书。"""
    try:
        native = cert.native
        if isinstance(native, dict) and "tbs_certificate" in native:
            native = native["tbs_certificate"].get("subject", native)
        if isinstance(native, dict):
            for key in ("common_name", "organization_name", "organizational_unit_name"):
                if native.get(key):
                    return str(native[key])
            return str(dict(native))
        return str(native)
    except Exception:
        return str(cert)


def sign(src: str | Path, out: str | Path, pfx: str | Path, passphrase: str = "",
         field_name: str = "Signature1", reason: str = "", location: str = "",
         contact: str = "", signer_name: str = "", md_algorithm: str = "sha256",
         existing_fields_only: bool = False) -> dict:
    """用 PKCS#12 证书给 PDF 做增量签名（不破坏既有签名）。依赖 pyHanko。"""
    try:
        from pyhanko.pdf_utils.incremental_writer import IncrementalPdfFileWriter
        from pyhanko.sign import PdfSignatureMetadata, sign_pdf, signers
    except ImportError as e:  # pragma: no cover
        raise RuntimeError("数字签名需安装 pyHanko：python -m pip install pyhanko") from e

    signer = signers.SimpleSigner.load_pkcs12(
        str(pfx), passphrase=passphrase.encode("utf-8") if passphrase else None
    )
    meta = PdfSignatureMetadata(
        field_name=field_name, md_algorithm=md_algorithm,
        reason=reason or None, location=location or None,
        contact_info=contact or None, name=signer_name or None,
    )
    Path(out).parent.mkdir(parents=True, exist_ok=True)
    with open(src, "rb") as fh:
        writer = IncrementalPdfFileWriter(fh)
        with open(out, "wb") as ofh:
            sign_pdf(writer, meta, signer=signer, output=ofh,
                     existing_fields_only=existing_fields_only)
    return {"out": str(out), "field": field_name, "md": md_algorithm}


def signatures(src: str | Path) -> list[dict]:
    """读取并校验全部数字签名：完整性 / 有效性 / 信任状态。"""
    import logging
    import warnings

    warnings.filterwarnings("ignore")
    logging.getLogger("pyhanko_certvalidator").setLevel(logging.CRITICAL)
    try:
        from pyhanko.pdf_utils.reader import PdfFileReader
        from pyhanko.sign.validation import validate_pdf_signature
    except ImportError as e:  # pragma: no cover
        raise RuntimeError("签名校验需安装 pyHanko：python -m pip install pyhanko") from e

    results: list[dict] = []
    prev_disable = logging.root.manager.disable
    logging.disable(logging.CRITICAL)  # 静默自签证书的信任路径告警（trusted=False 已如实标注）
    try:
        with open(src, "rb") as fh:
            reader = PdfFileReader(fh)
            try:
                sigs = reader.embedded_signatures
            except Exception:
                sigs = []
            for sig in sigs:
                item: dict[str, Any] = {"field": sig.field_name}
                try:
                    cert = getattr(sig, "signer_cert", None)
                    item["signer"] = _cert_subject(cert) if cert is not None else ""
                except Exception:
                    item["signer"] = ""
                try:
                    st = validate_pdf_signature(sig)
                    item.update({
                        "intact": bool(st.intact), "valid": bool(st.valid),
                        "trusted": bool(st.trusted),
                        "summary": str(st.summary()).replace("\n", " "),
                        "coverage": str(getattr(st, "coverage", "")),
                        "error": None,
                    })
                except Exception as e:
                    item.update({"intact": False, "valid": False, "trusted": False,
                                 "summary": "", "coverage": "",
                                 "error": f"{type(e).__name__}: {e}"})
                results.append(item)
    finally:
        logging.disable(prev_disable)
    return results


def signatures_report(items: list[dict]) -> str:
    if not items:
        return "未发现数字签名。"
    lines = [f"数字签名：{len(items)} 个"]
    for i, s in enumerate(items, 1):
        if s.get("error"):
            lines.append(f"  {i}. 域 {s['field']}  校验异常：{s['error']}")
            continue
        ok = s["intact"] and s["valid"]
        lines.append(
            f"  {i}. 域 {s['field']}  签名者={s['signer']}  "
            f"完整性={'通过' if s['intact'] else '失败'}  有效={'是' if s['valid'] else '否'}  "
            f"信任={'是' if s['trusted'] else '否（无信任根/自签）'}  "
            f"覆盖={s['coverage']}  摘要={s['summary']}"
        )
    return "\n".join(lines)


# --------------------------------------------------------------------------
# PDF/A 结构预检
# --------------------------------------------------------------------------

@dataclass
class PreflightItem:
    level: str   # pass / warn / fail
    name: str
    detail: str


@dataclass
class PreflightResult:
    path: str
    profile: str
    items: list[PreflightItem] = field(default_factory=list)
    score: int = 100

    @property
    def ok(self) -> bool:
        return not any(i.level == "fail" for i in self.items)

    def report(self) -> str:
        mark = {"pass": "✓", "warn": "!", "fail": "✗"}
        lines = [f"预检（{self.profile} 结构审计）：{self.path}",
                 f"评分：{self.score}/100  结论：{'通过结构预检' if self.ok else '未通过（见 ✗ 项）'}"]
        for i in self.items:
            lines.append(f"  {mark.get(i.level, '?')} {i.name}：{i.detail}")
        lines.append("说明：这是结构审计，不是 veraPDF 合规认证；正式 PDF/A 合规判定需 veraPDF/Adobe Preflight，"
                     "转换为 PDF/A 需 Ghostscript（本机未安装）。")
        return "\n".join(lines)


def preflight(src: str | Path, password: str | None = None,
              profile: str = "pdfa-2b") -> PreflightResult:
    """对 PDF 做 PDF/A 取向的结构预检，返回逐项结果与 0–100 评分。"""
    res = PreflightResult(path=str(src), profile=profile)
    doc = _open(src, password)
    try:
        add = res.items.append
        # 1 加密
        if getattr(doc, "was_encrypted", doc.is_encrypted):
            add(PreflightItem("fail", "加密", "PDF/A 禁止加密；请先 unprotect 解密"))
        else:
            add(PreflightItem("pass", "加密", "未加密"))

        # 2 字体嵌入
        unembedded: set[str] = set()
        fonts_all: set[str] = set()
        for pg in doc:
            for fnt in pg.get_fonts(full=True):
                # (xref, ext, type, basefont, name, encoding, referencer)
                ext, basefont = fnt[1], fnt[3]
                fonts_all.add(basefont)
                if ext == "n/a":
                    unembedded.add(basefont)
        if not fonts_all:
            add(PreflightItem("warn", "字体", "未发现字体（纯图像或空文档）"))
        elif unembedded:
            add(PreflightItem("fail", "字体嵌入", f"未嵌入字体 {len(unembedded)} 个：{sorted(unembedded)[:6]}"))
        else:
            add(PreflightItem("pass", "字体嵌入", f"全部 {len(fonts_all)} 个字体已嵌入"))

        # 3 XMP / PDF/A 声明
        xmp = doc.get_xml_metadata() or ""
        part = re.search(r"pdfaid:part[^>]*>([^<]+)<", xmp)
        conf = re.search(r"pdfaid:conformance[^>]*>([^<]+)<", xmp)
        if part:
            add(PreflightItem("pass", "XMP 声明", f"pdfaid:part={part.group(1).strip()} "
                                                    f"conformance={conf.group(1).strip() if conf else '?'}"))
        else:
            add(PreflightItem("warn", "XMP 声明", "缺少 XMP 元数据或未声明 pdfaid:part（不满足 PDF/A 标识要求）"))

        # 4 OutputIntent
        cat = doc.pdf_catalog()
        try:
            oi = doc.xref_get_key(cat, "OutputIntents")
        except Exception:
            oi = ("null", "null")
        if oi[0] == "null":
            add(PreflightItem("warn", "OutputIntent", "缺少输出意图（PDF/A-2 对设备相关色彩要求 OutputIntent）"))
        else:
            add(PreflightItem("pass", "OutputIntent", f"存在：{oi[0]} {str(oi[1])[:60]}"))

        # 5 脚本 / 自动动作
        js_hits: list[str] = []
        for key in ("Names/JavaScript", "OpenAction", "AA"):
            try:
                t, v = doc.xref_get_key(cat, key)
            except Exception:
                continue
            if t != "null" and (t == "xref" or "/JS" in str(v) or key == "Names/JavaScript"):
                js_hits.append(key)
        if js_hits:
            add(PreflightItem("fail", "脚本/动作", f"存在 {js_hits}；PDF/A 禁止 JavaScript 与自动动作"))
        else:
            add(PreflightItem("pass", "脚本/动作", "无文档级 JavaScript/OpenAction"))

        # 6 XFA
        try:
            xt, _ = doc.xref_get_key(cat, "AcroForm/XFA")
        except Exception:
            xt = "null"
        if xt != "null":
            add(PreflightItem("fail", "XFA", "含 XFA 表单，PDF/A 不允许"))
        else:
            add(PreflightItem("pass", "XFA", "无 XFA"))

        # 7 图片分辨率
        low = 0
        total_img = 0
        for pg in doc:
            try:
                infos = pg.get_image_info(xrefs=True)
            except Exception:
                infos = []
            for info in infos:
                total_img += 1
                w, h = info.get("width", 0), info.get("height", 0)
                bb = info.get("bbox") or (0, 0, 0, 0)
                bw = bb[2] - bb[0]
                if bw > 0 and w:
                    dpi = w / (bw / 72.0)
                    if dpi < 150:
                        low += 1
        if total_img and low:
            add(PreflightItem("warn", "图片分辨率", f"{low}/{total_img} 张图片 <150 DPI（印刷预检项）"))
        elif total_img:
            add(PreflightItem("pass", "图片分辨率", f"{total_img} 张图片均 ≥150 DPI"))
        else:
            add(PreflightItem("pass", "图片分辨率", "无位图"))

        # 8 页面尺寸一致性
        sizes = {round(pg.rect.width, 1) for pg in doc} | {round(pg.rect.height, 1) for pg in doc}
        widths = {round(pg.rect.width, 1) for pg in doc}
        if len(widths) > 1:
            add(PreflightItem("warn", "页面尺寸", "页面尺寸不一致（印刷预检项）"))
        else:
            add(PreflightItem("pass", "页面尺寸", f"{len(doc)} 页尺寸一致"))

        # 9 其它信息
        add(PreflightItem("pass", "文件信息",
                          f"PDF 格式 {doc.metadata.get('format', '?')}，页数 {doc.page_count}"))

        # 评分
        fails = sum(1 for i in res.items if i.level == "fail")
        warns = sum(1 for i in res.items if i.level == "warn")
        res.score = max(0, 100 - 25 * fails - 5 * warns)
        return res
    finally:
        doc.close()
