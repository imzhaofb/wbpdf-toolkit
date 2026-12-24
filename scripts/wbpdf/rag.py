# -*- coding: utf-8 -*-
"""英文标准检索链（rag）—— 与国标数值保真链物理隔离的旁路（v2.0）。

定位：
  知识库里约 236 份英文标准（ASME / EN / ISO / ASM Handbook）的用途是
  条款检索 / 问答 / RAG 引用，而不是数值入库。本模块把 OpenDataLoader PDF
  （Apache-2.0，Java 11+ / Python 3.11+）封装成 wbpdf 的一个可选旁路：

  - Fast 本地模式（默认）：确定性、无 GPU、无云调用，输出 Markdown / JSON；
  - 局部 Hybrid 模式（--hybrid）：只允许对显式页范围或面积阈值启用，
    禁止对 4.4 GB 语料库默认全量 Hybrid；
  - 注入过滤与脱敏（--sanitize）：去除零宽/双向控制字符、可疑指令行，
    脱敏邮箱 / URL / 电话 / 身份证号（不碰裸数字，避免误伤标准数值）。

用途门禁（核心不变式）：
  本模块所有产出（JSON 顶层、元素级、Markdown 头、旁路 meta 文件）统一带
  ``numeric_trust: false``、``source_chain: "rag"``、``engine`` 标记。
  数值入库命令（compare / audit）会校验输入来源，见到该标记即拒绝并非零退出，
  提示「检索链产出不可作为数值录入依据，请回原页核对」。

依赖降级：
  OpenDataLoader 为可选依赖。未安装 / Java 缺失 / Python 版本不足时，
  ``available()`` 返回 False，``rag`` 子命令给出安装指引并非零退出，
  其余子命令（classify / glyph / table / compare / audit / drawing 等）完全不受影响。
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

ENGINE = "opendataloader"
SOURCE_CHAIN = "rag"
GATE_META_SUFFIX = ".wbpdf_meta.json"
DEFAULT_MAX_FILE_MB = 1024.0
HYBRID_MODE = "docling-fast"

GATE_FLAGS = {"numeric_trust": False, "source_chain": SOURCE_CHAIN}


class RagUnavailable(RuntimeError):
    """OpenDataLoader 检索链不可用（依赖 / Java / Python 版本缺失）。"""


# --------------------------------------------------------------------------- #
# 环境检测
# --------------------------------------------------------------------------- #
def _python_version() -> tuple[int, int, int]:
    v = sys.version_info
    return (v.major, v.minor, v.micro)


def _java_info() -> dict[str, Any]:
    """探测 java -version（版本输出在 stderr）。"""
    exe = os.environ.get("WBPDF_JAVA") or shutil.which("java")
    if not exe:
        return {"available": False, "path": "", "version": "", "major": None, "ok": False}
    try:
        proc = subprocess.run([exe, "-version"], capture_output=True, text=True,
                              timeout=20, encoding="utf-8", errors="replace")
        text = (proc.stderr or "") + (proc.stdout or "")
        m = re.search(r'version\s+"?(\d+(?:\.\d+)*)', text)
        major = None
        ver = ""
        if m:
            ver = m.group(1)
            parts = ver.split(".")
            major = int(parts[0])
            if major == 1 and len(parts) > 1:  # 1.8 形式
                major = int(parts[1])
        return {
            "available": True, "path": exe, "version": ver or text.strip()[:60],
            "major": major, "ok": bool(major is not None and major >= 11),
        }
    except Exception as e:  # pragma: no cover - 环境相关
        return {"available": False, "path": exe, "version": f"{type(e).__name__}: {e}",
                "major": None, "ok": False}


def _odl_module() -> Any | None:
    try:
        import opendataloader_pdf  # type: ignore
        return opendataloader_pdf
    except Exception:
        return None


def _odl_version(mod: Any) -> str:
    if mod is None:
        return ""
    try:
        return str(getattr(mod, "__version__", "") or "")
    except Exception:
        return ""


def _hybrid_extra_installed() -> bool:
    """Hybrid 后端的真实依赖（docling）是否已装；仅看 HybridServer 类存在会误报。"""
    import importlib.util
    return importlib.util.find_spec("docling") is not None


def available() -> bool:
    """三项齐备才可用：Python 3.11+、opendataloader_pdf 可导入、Java 11+。"""
    if sys.version_info < (3, 11):
        return False
    if _odl_module() is None:
        return False
    return bool(_java_info().get("ok"))


def doctor() -> dict[str, Any]:
    """体检：返回 Python / OpenDataLoader / Java / Hybrid 的就绪状态与指引。"""
    py = _python_version()
    py_ok = py >= (3, 11)
    mod = _odl_module()
    odl_ok = mod is not None
    java = _java_info()
    hybrid_ok = bool(odl_ok and hasattr(mod, "HybridServer") and _hybrid_extra_installed())
    ready = bool(py_ok and odl_ok and java.get("ok"))
    guidance: list[str] = []
    if not py_ok:
        guidance.append("需要 Python 3.11+；当前 %s" % ".".join(map(str, py)))
    if not odl_ok:
        guidance.append("安装检索链：pip install -U opendataloader-pdf")
    if not java.get("ok"):
        guidance.append("需要 Java 11+（Adoptium JDK 11+）；可用 WBPDF_JAVA 指定 java 可执行文件路径")
    if odl_ok and not hybrid_ok:
        guidance.append("局部 Hybrid 需额外安装：pip install -U \"opendataloader-pdf[hybrid]\"")
    return {
        "ready": ready,
        "python": {"version": ".".join(map(str, py)), "ok": py_ok, "required": ">=3.11"},
        "opendataloader": {"installed": odl_ok, "version": _odl_version(mod),
                           "module": "opendataloader_pdf"},
        "java": java,
        "hybrid": {"available": hybrid_ok, "extra": "docling"},
        "guidance": guidance,
    }


def doctor_report(info: dict[str, Any] | None = None) -> str:
    info = info or doctor()
    py, odl, java, hyb = info["python"], info["opendataloader"], info["java"], info["hybrid"]
    lines = [
        "wbpdf rag 检索链体检",
        f"  就绪：{'是' if info['ready'] else '否'}",
        f"  Python：{py['version']}（要求 {py['required']}）{'✓' if py['ok'] else '✗'}",
        f"  OpenDataLoader：{'已安装 ' + odl['version'] if odl['installed'] else '未安装'}"
        f"{'✓' if odl['installed'] else '✗'}",
        f"  Java：{(java.get('version') or '未找到')}{'✓' if java.get('ok') else '✗'}"
        + (f"（{java.get('path')}）" if java.get("path") else ""),
        f"  Hybrid：{'可用' if hyb['available'] else '不可用（Fast 本地模式不受影响）'}",
    ]
    if info["guidance"]:
        lines.append("  指引：")
        lines.extend(f"    - {g}" for g in info["guidance"])
    return "\n".join(lines)


# --------------------------------------------------------------------------- #
# 输入约束
# --------------------------------------------------------------------------- #
def validate_hybrid_scope(hybrid: bool, pages: str | None,
                          picture_area_threshold: float | None) -> None:
    """局部 Hybrid 必须显式限定范围：页范围或面积阈值至少给一个。"""
    if not hybrid:
        return
    if not pages and picture_area_threshold is None:
        raise ValueError(
            "--hybrid 必须显式指定 --pages 或 --picture-area-threshold；"
            "禁止对全量语料默认 Hybrid（成本与耗时不可控）。")


def check_file_size(path: str | Path, max_mb: float | None = DEFAULT_MAX_FILE_MB) -> None:
    """单文件上限保护；超过即拒绝（建议先 --pages 分片）。"""
    if max_mb is None or max_mb <= 0:
        return
    size_mb = Path(path).stat().st_size / (1024 * 1024)
    if size_mb > max_mb:
        raise ValueError(
            f"文件 {Path(path).name} 为 {size_mb:.1f} MB，超过上限 {max_mb:.0f} MB；"
            "请先 --pages 分片或调高 --max-file-size。")


# --------------------------------------------------------------------------- #
# 脱敏与注入过滤（纯函数，可单测）
# --------------------------------------------------------------------------- #
_INVISIBLE_RE = re.compile(r"[\u200b-\u200f\u202a-\u202e\u2060-\u2064\u2066-\u206f\ufeff\u00ad]")
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_INJECTION_PATTERNS = (
    re.compile(r"(?i)\bignore\s+(?:all\s+)?(?:previous|above|prior)\s+instructions?\b[^\n]*"),
    re.compile(r"(?i)\bdisregard\s+(?:all\s+)?(?:previous|above|prior)\s+instructions?\b[^\n]*"),
    re.compile(r"(?i)\b(?:reveal|show|print)\s+(?:the\s+)?system\s+prompt\b[^\n]*"),
    re.compile(r"(?im)^\s*(?:system|assistant)\s*:[^\n]*"),
    re.compile(r"<\|[^|>\n]{0,40}\|>"),
    re.compile(r"(?i)\bnew\s+instructions?\s*:[^\n]*"),
)
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_URL_RE = re.compile(r"https?://[^\s<>)\]]+")
# 电话：必须带分隔符或 + 前缀，避免误伤标准里的裸数字
_PHONE_RE = re.compile(r"(?<!\d)(?:\+\d{1,3}[\s.-]?)?(?:\(?\d{2,4}\)?[\s.-])\d{3,4}[\s.-]\d{3,4}(?!\d)")
_IDCARD_RE = re.compile(r"(?<!\d)\d{17}[\dXx](?!\d)")


@dataclass
class SanitizeStats:
    invisible_removed: int = 0
    control_removed: int = 0
    injection_hits: int = 0
    emails: int = 0
    urls: int = 0
    phones: int = 0
    id_cards: int = 0

    def to_dict(self) -> dict[str, int]:
        return {
            "invisible_removed": self.invisible_removed,
            "control_removed": self.control_removed,
            "injection_hits": self.injection_hits,
            "emails": self.emails,
            "urls": self.urls,
            "phones": self.phones,
            "id_cards": self.id_cards,
        }

    @property
    def total(self) -> int:
        return (self.invisible_removed + self.control_removed + self.injection_hits
                + self.emails + self.urls + self.phones + self.id_cards)


def sanitize_text(text: str) -> tuple[str, SanitizeStats]:
    """清洗检索链文本：去不可见/控制字符、过滤可疑指令行、脱敏敏感串。

    原则：只做「删/替换」的确定性处理，不改写任何数字；裸数字（标准数值）
    不会被电话/身份证规则误伤（规则要求分隔符或 18 位定长）。
    """
    st = SanitizeStats()
    if not text:
        return text, st

    def _drop_invisible(m: re.Match) -> str:
        st.invisible_removed += 1
        return ""

    def _drop_control(m: re.Match) -> str:
        st.control_removed += 1
        return ""

    out = _INVISIBLE_RE.sub(_drop_invisible, text)
    out = _CONTROL_RE.sub(_drop_control, out)

    for pat in _INJECTION_PATTERNS:
        def _hit(m: re.Match) -> str:
            st.injection_hits += 1
            return "[可疑指令已过滤]"
        out = pat.sub(_hit, out)

    def _redact(kind: str, repl: str):
        def _f(m: re.Match) -> str:
            setattr(st, kind, getattr(st, kind) + 1)
            return repl
        return _f

    out = _EMAIL_RE.sub(_redact("emails", "[REDACTED_EMAIL]"), out)
    out = _URL_RE.sub(_redact("urls", "[REDACTED_URL]"), out)
    out = _PHONE_RE.sub(_redact("phones", "[REDACTED_PHONE]"), out)
    out = _IDCARD_RE.sub(_redact("id_cards", "[REDACTED_ID]"), out)
    return out, st


def _sanitize_payload(payload: Any, stats: SanitizeStats) -> Any:
    """递归清洗 JSON 里的所有字符串字段。"""
    if isinstance(payload, str):
        clean, st = sanitize_text(payload)
        stats.invisible_removed += st.invisible_removed
        stats.control_removed += st.control_removed
        stats.injection_hits += st.injection_hits
        stats.emails += st.emails
        stats.urls += st.urls
        stats.phones += st.phones
        stats.id_cards += st.id_cards
        return clean
    if isinstance(payload, list):
        return [_sanitize_payload(x, stats) for x in payload]
    if isinstance(payload, dict):
        return {k: _sanitize_payload(v, stats) for k, v in payload.items()}
    return payload


# --------------------------------------------------------------------------- #
# 用途门禁标记
# --------------------------------------------------------------------------- #
def _mark_element(el: Any, gate: dict[str, Any]) -> Any:
    if isinstance(el, dict):
        out = dict(el)
        out.update(gate)
        if isinstance(out.get("kids"), list):
            out["kids"] = [_mark_element(k, gate) for k in out["kids"]]
        return out
    return el


def inject_gate(payload: Any, engine: str = ENGINE) -> Any:
    """给检索链产出统一注入用途门禁标记（顶层 + 元素级）。

    门禁键始终覆盖输入里已有的同名键，避免被源数据伪造为 true。
    """
    gate = {"numeric_trust": False, "source_chain": SOURCE_CHAIN, "engine": engine}
    if isinstance(payload, dict):
        out = dict(payload)
        out.update(gate)
        if isinstance(out.get("kids"), list):
            out["kids"] = [_mark_element(k, gate) for k in out["kids"]]
        return out
    if isinstance(payload, list):
        return [_mark_element(x, gate) for x in payload]
    return payload


def gate_meta_path(path: str | Path) -> Path:
    return Path(str(path) + GATE_META_SUFFIX)


def write_gate_meta(path: str | Path, meta: dict[str, Any]) -> Path:
    p = gate_meta_path(path)
    p.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    return p


def read_gate_meta(path: str | Path) -> dict[str, Any] | None:
    """读取某文件的用途门禁元数据：JSON 自带字段优先，其次旁路 meta 文件。"""
    p = Path(path)
    if p.suffix.lower() == ".json" and p.exists():
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(data, dict) and ("numeric_trust" in data or "source_chain" in data):
                return {"numeric_trust": data.get("numeric_trust"),
                        "source_chain": data.get("source_chain"),
                        "engine": data.get("engine", "")}
        except Exception:
            pass
    side = gate_meta_path(p)
    if side.exists():
        try:
            data = json.loads(side.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
        except Exception:
            return None
    return None


def check_numeric_input(path: str | Path) -> tuple[bool, str]:
    """数值入库门禁：检索链产出（numeric_trust=false / source_chain=rag）一律拒绝。"""
    meta = read_gate_meta(path)
    if not meta:
        return True, ""
    if meta.get("numeric_trust") is False or meta.get("source_chain") == SOURCE_CHAIN:
        return False, (
            f"用途门禁：{Path(path).name} 来自检索链（numeric_trust=false / source_chain=rag），"
            "不可作为数值录入依据；请回原页核对或用国标保真链重新提取。")
    return True, ""


# --------------------------------------------------------------------------- #
# 抽取主流程
# --------------------------------------------------------------------------- #
@dataclass
class RagResult:
    pdf: str
    out_dir: str
    engine: str = ENGINE
    gate: dict[str, Any] = field(default_factory=lambda: dict(GATE_FLAGS))
    files: dict[str, str] = field(default_factory=dict)
    pages: str | None = None
    hybrid: bool = False
    ocr_lang: str | None = None
    stats: dict[str, Any] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    meta_files: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "pdf": self.pdf,
            "out_dir": self.out_dir,
            "engine": self.engine,
            "numeric_trust": False,
            "source_chain": SOURCE_CHAIN,
            "gate": self.gate,
            "files": self.files,
            "pages": self.pages,
            "hybrid": self.hybrid,
            "ocr_lang": self.ocr_lang,
            "stats": self.stats,
            "warnings": self.warnings,
            "meta_files": self.meta_files,
        }

    def report(self) -> str:
        lines = [
            f"检索链抽取完成（engine={self.engine}，numeric_trust=false）：{Path(self.pdf).name}",
            f"  输出目录：{self.out_dir}",
        ]
        for k, v in self.files.items():
            lines.append(f"  {k}: {v}")
        if self.stats:
            lines.append(f"  统计：{json.dumps(self.stats, ensure_ascii=False)}")
        for w in self.warnings:
            lines.append(f"  警告：{w}")
        lines.append("  门禁：本产出仅用于检索/问答/引用，禁止进入数值入库流程。")
        return "\n".join(lines)


def _parse_pages(pages: str, total: int) -> list[int]:
    """解析 '1-20,25' 形式的 1-based 页范围，返回去重排序列表。"""
    out: list[int] = []
    for part in str(pages).split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            a, b = part.split("-", 1)
            a, b = int(a), int(b)
            if a > b:
                raise ValueError(f"页范围倒置：{part}")
            out.extend(range(a, b + 1))
        else:
            out.append(int(part))
    out = sorted({p for p in out if 1 <= p <= total})
    if not out:
        raise ValueError(f"页范围无效或超出 1..{total}：{pages}")
    return out


def _slice_pdf(pdf: str, pages: list[int], out_pdf: Path) -> None:
    """用 PyMuPDF 把指定页切片成临时 PDF（用于 --pages，避免依赖引擎的页参数）。"""
    import pymupdf

    src = pymupdf.open(pdf)
    dst = pymupdf.open()
    for p in pages:
        dst.insert_pdf(src, from_page=p - 1, to_page=p - 1)
    dst.save(str(out_pdf))
    dst.close()
    src.close()


def _default_engine(kwargs: dict[str, Any]) -> None:
    """默认引擎：调用 opendataloader_pdf.convert(**kwargs)。

    opendataloader_pdf 内部固定执行 ``java``，只从 PATH 查找；若设置了
    ``WBPDF_JAVA``，这里把其所在目录前置到 PATH，使便携 JRE 也能被引擎使用。
    """
    mod = _odl_module()
    if mod is None:
        raise RagUnavailable("opendataloader_pdf 未安装")
    java = os.environ.get("WBPDF_JAVA")
    if java:
        jdir = str(Path(java).parent)
        cur = os.environ.get("PATH", "")
        if jdir not in cur.split(os.pathsep):
            os.environ["PATH"] = jdir + os.pathsep + cur
    mod.convert(**kwargs)


def _find_outputs(out_dir: Path, stem: str) -> dict[str, str]:
    files: dict[str, str] = {}
    for key, ext in (("markdown", ".md"), ("json", ".json"), ("text", ".txt"),
                     ("html", ".html"), ("pdf", ".pdf")):
        cand = out_dir / f"{stem}{ext}"
        if cand.exists():
            files[key] = str(cand)
    if not files:
        for cand in sorted(out_dir.iterdir()):
            if cand.suffix.lower() in (".md", ".json", ".txt", ".html"):
                files[cand.suffix.lower().lstrip(".")] = str(cand)
    return files


def convert(
    pdf: str,
    out_dir: str,
    *,
    formats: str = "markdown,json",
    pages: str | None = None,
    hybrid: bool = False,
    ocr_lang: str | None = None,
    picture_area_threshold: float | None = None,
    sanitize: bool = False,
    use_struct_tree: bool = False,
    password: str | None = None,
    max_file_mb: float | None = DEFAULT_MAX_FILE_MB,
    engine: Callable[[dict[str, Any]], None] | None = None,
) -> RagResult:
    """检索链抽取：调用 OpenDataLoader，输出带用途门禁标记的 Markdown / JSON。

    Args:
        pdf: 源 PDF 路径（只读，不改动）。
        out_dir: 输出目录（工作区内）。
        formats: 逗号分隔，markdown / json / text / html / pdf。
        pages: 1-based 页范围，如 ``"1-20"``、``"42,43"``；None 为全书。
        hybrid: 是否启用局部 Hybrid（必须同时给 pages 或 picture_area_threshold）。
        ocr_lang: Hybrid OCR 语言（en / ch_sim / "ch_sim,en"），按单本判定。
        picture_area_threshold: 图片面积阈值（Hybrid 局部增强范围）。
        sanitize: 是否启用注入过滤与脱敏（引擎自带 + 本模块后处理）。
        use_struct_tree: 是否用 Tagged PDF 结构树。
        password: 已加密 PDF 的密码。
        max_file_mb: 单文件上限（MB）；None 或 <=0 关闭。
        engine: 仅测试注入用；默认调用 opendataloader_pdf.convert。
    """
    src = Path(pdf)
    if not src.exists():
        raise FileNotFoundError(f"PDF 不存在：{pdf}")
    validate_hybrid_scope(hybrid, pages, picture_area_threshold)
    check_file_size(src, max_file_mb)

    out_path = Path(out_dir)
    out_path.mkdir(parents=True, exist_ok=True)
    eng = engine or _default_engine
    if engine is None and not available():
        raise RagUnavailable(
            "检索链不可用：\n" + doctor_report() + "\n"
            "其余子命令不受影响；未安装 OpenDataLoader 时请使用国标保真链命令。")

    warnings: list[str] = []
    if ocr_lang and not hybrid:
        warnings.append("--ocr-lang 仅在 --hybrid 下生效；Fast 本地模式忽略该参数。")
    if hybrid and not (picture_area_threshold or pages):
        raise ValueError("--hybrid 必须显式限定范围")

    work_pdf = src
    page_list: list[int] | None = None
    tmp_dir: Path | None = None
    if pages:
        import pymupdf

        d = pymupdf.open(str(src))
        total = d.page_count
        d.close()
        page_list = _parse_pages(pages, total)
        if len(page_list) != total:
            tmp_dir = out_path / "_tmp_slice"
            tmp_dir.mkdir(parents=True, exist_ok=True)
            work_pdf = tmp_dir / f"{src.stem}__p{pages.replace(',', '_').replace('-', '_')}.pdf"
            _slice_pdf(str(src), page_list, work_pdf)

    kwargs: dict[str, Any] = {
        "input_path": [str(work_pdf)],
        "output_dir": str(out_path),
        "format": formats,
    }
    if hybrid:
        kwargs["hybrid"] = HYBRID_MODE
    if sanitize:
        kwargs["sanitize"] = True
    if use_struct_tree:
        kwargs["use_struct_tree"] = True
    if password:
        kwargs["password"] = password

    # picture-area-threshold / ocr-lang 是 Hybrid 后端启动参数，不在 convert() 签名内；
    # 真实引擎路径下须自起 HybridServer，并把 hybrid_url 传给 convert()。
    hybrid_server = None
    if hybrid:
        server_args: list[str] = []
        if ocr_lang:
            server_args += ["--ocr-lang", ocr_lang]
        if picture_area_threshold is not None:
            server_args += ["--picture-area-threshold", str(float(picture_area_threshold))]
        if server_args:
            if engine is None:
                mod = _odl_module()
                if mod is None or not hasattr(mod, "HybridServer"):
                    raise RagUnavailable(
                        "局部 Hybrid 需额外安装：pip install -U \"opendataloader-pdf[hybrid]\"")
                hybrid_server = mod.HybridServer(args=server_args)
                try:
                    hybrid_server.start()
                except Exception as e:
                    raise RagUnavailable(
                        "局部 Hybrid 后端启动失败：%s\n"
                        "请安装 Hybrid 依赖：pip install -U \"opendataloader-pdf[hybrid]\"；"
                        "或去掉 --hybrid 改用 Fast 本地模式。" % e) from e
                kwargs["hybrid_url"] = hybrid_server.url
            else:
                kwargs["hybrid_args"] = server_args  # 桩引擎/测试：仅透传，不真启动服务

    try:
        eng(kwargs)
    finally:
        if hybrid_server is not None:
            try:
                hybrid_server.stop()
            except Exception:
                pass

    files = _find_outputs(out_path, work_pdf.stem)
    if not files and work_pdf != src:
        # 有些引擎按切片后的临时文件名命名，已在同目录，故此处仍为空才告警
        warnings.append("未在输出目录找到引擎产物文件。")

    stats: dict[str, Any] = {}
    sanitize_stats = SanitizeStats()
    gate = {"numeric_trust": False, "source_chain": SOURCE_CHAIN, "engine": ENGINE}

    # ---- JSON 后处理：门禁标记 + 可选脱敏 + 页码回映 ----
    json_file = files.get("json")
    if json_file and Path(json_file).exists():
        try:
            payload = json.loads(Path(json_file).read_text(encoding="utf-8"))
            if sanitize:
                payload = _sanitize_payload(payload, sanitize_stats)
            if page_list is not None and work_pdf != src:
                payload = _remap_pages(payload, page_list)
            payload = inject_gate(payload, ENGINE)
            Path(json_file).write_text(
                json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception as e:
            warnings.append(f"JSON 后处理失败：{type(e).__name__}: {e}")

    # ---- Markdown 后处理：门禁头 + 可选脱敏 ----
    md_file = files.get("markdown")
    if md_file and Path(md_file).exists():
        try:
            text = Path(md_file).read_text(encoding="utf-8")
            if sanitize:
                text, st2 = sanitize_text(text)
                sanitize_stats.invisible_removed += st2.invisible_removed
                sanitize_stats.control_removed += st2.control_removed
                sanitize_stats.injection_hits += st2.injection_hits
                sanitize_stats.emails += st2.emails
                sanitize_stats.urls += st2.urls
                sanitize_stats.phones += st2.phones
                sanitize_stats.id_cards += st2.id_cards
            header = (f"<!-- wbpdf gate: numeric_trust=false source_chain=rag engine={ENGINE} "
                      f"source={src.name} -->\n")
            Path(md_file).write_text(header + text, encoding="utf-8")
        except Exception as e:
            warnings.append(f"Markdown 后处理失败：{type(e).__name__}: {e}")

    if sanitize:
        stats["sanitize"] = sanitize_stats.to_dict()

    # ---- 旁路门禁 meta（每个产物一份） ----
    meta_files: list[str] = []
    for f in files.values():
        mp = write_gate_meta(f, {**gate, "source_pdf": str(src),
                                 "pages": pages, "hybrid": hybrid})
        meta_files.append(str(mp))

    if tmp_dir is not None:
        try:
            shutil.rmtree(tmp_dir, ignore_errors=True)
        except Exception:
            pass

    return RagResult(
        pdf=str(src), out_dir=str(out_path), engine=ENGINE, gate=gate, files=files,
        pages=pages, hybrid=hybrid, ocr_lang=ocr_lang, stats=stats,
        warnings=warnings, meta_files=meta_files,
    )


def _remap_pages(payload: Any, page_list: list[int]) -> Any:
    """把切片后 1-based 页码回映为原 PDF 页码（处理 OpenDataLoader 的 'page number' 键）。"""
    def _map_obj(obj: Any) -> Any:
        if isinstance(obj, list):
            return [_map_obj(x) for x in obj]
        if isinstance(obj, dict):
            out = {}
            for k, v in obj.items():
                if k in ("page number", "page_number", "page") and isinstance(v, int):
                    out[k] = page_list[v - 1] if 1 <= v <= len(page_list) else v
                else:
                    out[k] = _map_obj(v)
            return out
        return obj

    return _map_obj(payload)
