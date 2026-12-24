# -*- coding: utf-8 -*-
"""wbpdf 命令行入口。

用法示例：
  python -m wbpdf.cli classify <pdf>
  python -m wbpdf.cli read <pdf> --dict data/glyph_dict_fzbookmaker.json --out out.md --json out.json
  python -m wbpdf.cli dict-check <dict>
  python -m wbpdf.cli table <pdf> --dict <dict> --page 42 --block 0 --csv t.csv
  python -m wbpdf.cli dump <pdf> --pages 600-700 --json --out dump.json
  python -m wbpdf.cli find <pdf> "Poisson's ratio" --pages 600-700 -C 2
  python -m wbpdf.cli audit <pdf> <csv> --page-col 力学出处 --key-col 牌号 --value-col Rm_min
  python -m wbpdf.cli drawing <pdf|jpg|dxf|dwg> --pages 1 --json out.json --overlay out.png
  python -m wbpdf.cli compare --src a.csv --tgt b.csv --skip 4 --log diff.csv
"""
from __future__ import annotations

import argparse
import csv
import sys
from pathlib import Path

from .classify import classify
from .compare import flatten_values, multiset_compare
from .pageclass import classify_pages
from .glyph import GlyphDictionary, build_dictionary
from .inspector import inspect, InspectorVerdict
from .readwrite import (
    append_diff_log,
    export_csv,
    export_json,
    export_markdown,
    read_pdf,
)
from . import doc as docops


def cmd_classify(args: argparse.Namespace) -> int:
    import pymupdf

    doc = pymupdf.open(args.pdf)
    cls = classify(doc, page_index=args.page)
    doc.close()
    print(cls.report())
    return 0


def cmd_extract(args: argparse.Namespace) -> int:
    """通用提取：逐页分流，输出文字与表格。"""
    from .extract import (
        extract_pdf, export_extract_json, export_extract_markdown, export_all_tables_csv,
    )

    route_plan = None
    if getattr(args, "route", False):
        import pymupdf

        from .inspector import ocr_route

        d = pymupdf.open(args.pdf)
        pm = classify_pages(d, path=args.pdf)
        d.close()
        route_plan = ocr_route(args.pdf, pm)

    result = extract_pdf(
        args.pdf,
        glyph_dict_path=args.dict,
        do_ocr=args.do_ocr,
        pages=args.page,
        route_plan=route_plan,
    )
    print(result.all_text[:3000])
    print("\n=== 提取统计 ===")
    for k, v in result.stats().items():
        print(f"  {k}: {v}")
    if args.md:
        export_extract_markdown(result, args.md)
        print(f"Markdown 已写入：{args.md}")
    if args.json:
        export_extract_json(result, args.json)
        print(f"JSON 已写入：{args.json}")
    if args.tables_csv:
        export_all_tables_csv(result, args.tables_csv)
        print(f"表格 CSV 已写入：{args.tables_csv}")
    return 0


def cmd_dump(args: argparse.Namespace) -> int:
    """全文导出：文本页直接抽取，方正页按字形字典解码。"""
    from .fulltext import load_fulltext, write_dump

    dict_path, is_auto = _resolve_dict_arg(args)
    if is_auto and dict_path is None:
        return 2
    try:
        result = load_fulltext(
            args.pdf, pages_spec=args.pages, dict_path=dict_path,
            password=args.password,
        )
        write_dump(result, args.out, args.json)
    except Exception as e:
        print(f"错误：{e}", file=sys.stderr)
        return 1
    return 0


def cmd_find(args: argparse.Namespace) -> int:
    """全文检索：输出页码、行号与上下文片段；无命中返回 1。"""
    from .fulltext import load_fulltext, search_fulltext, write_hits

    if args.context < 0:
        print("错误：-C/--context 不能为负数", file=sys.stderr)
        return 1
    dict_path, is_auto = _resolve_dict_arg(args)
    if is_auto and dict_path is None:
        return 2
    try:
        result = load_fulltext(
            args.pdf, pages_spec=args.pages, dict_path=dict_path,
            password=args.password,
        )
        hits = search_fulltext(
            result, args.pattern, context=args.context, regex=args.regex,
        )
        write_hits(result, hits, args.out, args.json, args.pattern, args.regex)
    except Exception as e:
        print(f"错误：{e}", file=sys.stderr)
        return 1
    return 0 if hits else 1


def cmd_audit(args: argparse.Namespace) -> int:
    """按 CSV 行重抽 PDF 原页，严格核对键列与值列。"""
    from .audit import audit_pdf, write_audit_csv, write_audit_json

    # 用途门禁：检索链产出不得作为数值审计依据
    if not _gate_numeric_inputs([args.pdf, args.csv]):
        return 3

    dict_path, is_auto = _resolve_dict_arg(args)
    if is_auto and dict_path is None:
        return 2
    try:
        result = audit_pdf(
            args.pdf, args.csv, args.page_col, args.key_cols, args.value_col,
            dict_path=dict_path, password=args.password,
        )
        print(result.report())
        if args.json:
            write_audit_json(result, args.json)
            print(f"JSON -> {args.json}")
        if args.audit_csv:
            write_audit_csv(result, args.audit_csv)
            print(f"未命中 CSV -> {args.audit_csv}")
    except Exception as e:
        print(f"错误：{e}", file=sys.stderr)
        return 1
    return 0 if result.miss_count == 0 else 1


def cmd_drawing(args: argparse.Namespace) -> int:
    """图纸读取：PDF/图片/DXF 结构化输出 + overlay；DWG 给出转换指引。"""
    import json as _json
    from pathlib import Path

    from .drawing import read_drawing

    try:
        ext = Path(args.file).suffix.lower()
        selected: list[int] | None = None
        if args.pages and ext in (".pdf", ".png", ".jpg", ".jpeg", ".bmp", ".tif", ".tiff", ".webp"):
            import pymupdf
            d = pymupdf.open(args.file)
            total = d.page_count
            d.close()
            selected = [i + 1 for i in docops.parse_pages(args.pages, total)]
        elif args.pages and ext in (".dxf", ".dwg"):
            selected = [int(x) for x in args.pages.replace(" ", "").split(",") if x]
        result = read_drawing(
            args.file, pages=selected, dpi=args.dpi, overlay=args.overlay,
            bubbler_path=args.bubbler, use_bubbler=not args.no_bubbler,
            convert_dwg=not args.no_convert,
        )
        payload = _json.dumps(result.to_dict(), ensure_ascii=False, indent=2) + "\n"
        if args.json:
            Path(args.json).write_text(payload, encoding="utf-8")
            print(f"JSON -> {args.json}", file=sys.stderr)
        else:
            print(payload, end="")
        print(f"图纸读取：{result.kind} needs_review={result.needs_review} "
              f"实体={result.to_dict()['summary']['entities']}", file=sys.stderr)
    except Exception as e:
        print(f"错误：{e}", file=sys.stderr)
        return 1
    return 2 if result.unsupported else 0


def cmd_pageclass(args: argparse.Namespace) -> int:
    """逐页判型：输出页级分流映射，识别混合型 PDF。"""
    import pymupdf

    doc = pymupdf.open(args.pdf)
    pm = classify_pages(doc, path=args.pdf)
    doc.close()
    print(pm.report())
    if args.json:
        import json
        payload = {
            "path": pm.path,
            "total_pages": pm.total_pages,
            "counts": pm.counts(),
            "is_mixed": pm.is_mixed(),
            "pages": [
                {"page": p.page, "kind": p.kind.value,
                 "text_chars": p.text_chars, "has_fz": p.has_fz,
                 "no_tounicode": p.no_tounicode,
                 "feature_score": p.feature_score,
                 "image_ratio": p.image_ratio}
                for p in pm.pages
            ],
        }
        Path(args.json).write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        print(f"\n页级映射已写入：{args.json}")
    return 0


def cmd_inspect(args: argparse.Namespace) -> int:
    """pdf-inspector 交叉验证：先跑 wbpdf 判型，再与 inspector 对比。"""
    import pymupdf

    doc = pymupdf.open(args.pdf)
    cls = classify(doc, page_index=args.page)
    doc.close()
    verdict: InspectorVerdict = inspect(args.pdf, wbpdf_kind=cls.kind.value)
    print(cls.report())
    print()
    print(verdict.report())
    if getattr(args, "deep", False):
        from .inspector import deep_inspect
        print()
        print(deep_inspect(args.pdf).report())
    return 0


def cmd_route(args: argparse.Namespace) -> int:
    """逐页路由：wbpdf 四特征判型 + pdf-inspector 编码问题/OCR 原因 -> 分流决策。"""
    import json as _json

    import pymupdf

    from .inspector import ocr_route

    doc = pymupdf.open(args.pdf)
    pm = classify_pages(doc, path=args.pdf)
    doc.close()
    plan = ocr_route(args.pdf, pm)
    print(plan.report())
    if args.json:
        Path(args.json).write_text(
            _json.dumps(plan.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"路由 JSON -> {args.json}")
    return 0


def _gate_numeric_inputs(paths: list[str]) -> bool:
    """数值入库门禁：检索链产出（numeric_trust=false）不得进入 compare / audit。"""
    from .rag import check_numeric_input

    for p in paths:
        ok, msg = check_numeric_input(p)
        if not ok:
            print(msg, file=sys.stderr)
            return False
    return True


def cmd_rag(args: argparse.Namespace) -> int:
    """英文标准检索链：OpenDataLoader 旁路抽取，产出统一带 numeric_trust=false。"""
    import shutil as _shutil

    from .rag import RagUnavailable, convert, write_gate_meta

    out_dir = args.out_dir or str(Path.cwd() / (Path(args.pdf).stem + "_rag"))
    try:
        result = convert(
            args.pdf, out_dir,
            formats=args.format,
            pages=args.pages,
            hybrid=args.hybrid,
            ocr_lang=args.ocr_lang,
            picture_area_threshold=args.picture_area_threshold,
            sanitize=args.sanitize,
            use_struct_tree=args.struct_tree,
            password=args.password,
            max_file_mb=args.max_file_size,
        )
    except RagUnavailable as e:
        print(f"错误：{e}", file=sys.stderr)
        return 2
    except Exception as e:
        print(f"错误：{e}", file=sys.stderr)
        return 1

    print(result.report())
    meta = {**result.gate, "source_pdf": result.pdf, "pages": result.pages}
    if args.out:
        if "markdown" not in result.files:
            print("警告：未生成 Markdown，--out 未写出", file=sys.stderr)
        else:
            Path(args.out).parent.mkdir(parents=True, exist_ok=True)
            _shutil.copyfile(result.files["markdown"], args.out)
            write_gate_meta(args.out, meta)
            print(f"Markdown -> {args.out}")
    if args.json:
        if "json" not in result.files:
            print("警告：未生成 JSON，--json 未写出", file=sys.stderr)
        else:
            Path(args.json).parent.mkdir(parents=True, exist_ok=True)
            _shutil.copyfile(result.files["json"], args.json)
            write_gate_meta(args.json, meta)
            print(f"JSON -> {args.json}")
    return 0


def cmd_rag_doctor(args: argparse.Namespace) -> int:
    """检索链体检：Python / OpenDataLoader / Java / Hybrid 是否就绪。"""
    import json as _json

    from .rag import doctor, doctor_report

    info = doctor()
    print(doctor_report(info))
    if args.json:
        Path(args.json).write_text(
            _json.dumps(info, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"体检 JSON -> {args.json}")
    return 0 if info["ready"] else 2


def cmd_dict_check(args: argparse.Namespace) -> int:
    gd = GlyphDictionary.from_file(args.dict)
    ok, cov = gd.check_digits()
    print(f"字典字符数：{len(gd)}")
    print("数字覆盖页数：", cov)
    print("校验：" + ("通过（数字 0-9 全覆盖）✓" if ok else "未通过 ✗"))
    return 0 if ok else 1


def cmd_build_dict(args: argparse.Namespace) -> int:
    import pymupdf

    doc = pymupdf.open(args.pdf)
    pages = list(range(args.start, args.end))
    skeleton = build_dictionary(doc, pages, min_pages=args.min_pages)
    doc.close()
    Path(args.out).write_text(
        __import__("json").dumps(skeleton, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(f"已生成待认读字典骨架：{len(skeleton)} 个高频字形簇 -> {args.out}")
    print("请为每个簇的「字符」字段填入目视认读结果后，再用于解码。")
    return 0


# ---- 字典台账与自动匹配（v1.7.0 任务 A）-------------------------------------
def _auto_dict_path(pdf: str, pages: str | None) -> str | None:
    """--dict auto 的解析入口：保守匹配，成功返回字典绝对路径，失败返回 None。

    使用模块级缓存避免同一进程多次重建台账。失败原因与候选已打印到 stderr。
    """
    from .dictdb import match_pdf, match_report
    reg = _auto_dict_path._registry  # type: ignore[attr-defined]
    result = match_pdf(pdf, pages=pages, registry=reg)
    if not result["accepted"]:
        print(match_report(result), file=sys.stderr)
        print("\n错误：--dict auto 未达唯一高置信，未自动采用任何字典。", file=sys.stderr)
        print("请按候选复制 --dict <路径> 显式指定，或核对目标页是否为 FZ 字形页。", file=sys.stderr)
        return None
    did = result["selected"]
    entry = reg["dictionaries"][did]
    p = Path(entry["path"])
    if not p.is_absolute():
        p = Path(reg.get("data_dir", "")) / p.name
    print(f"[auto] 选中字典 {did}（{entry['source_standard']}，"
          f"obs_cov={result['flags']['top1_observed_coverage']}，"
          f"margin={result['flags']['margin']}）", file=sys.stderr)
    return str(p)


def _resolve_dict_arg(args: argparse.Namespace) -> tuple[str | None, bool]:
    """统一解析 --dict：显式路径原样返回；'auto' 走保守匹配。

    返回 (dict_path, is_auto)。is_auto=True 且 dict_path=None 表示匹配失败，
    调用方须返回非零退出码。
    """
    value = getattr(args, "dict", None)
    if value != "auto":
        return value, False
    # 惰性加载台账（dict match 子命令已加载时复用）
    reg = getattr(_auto_dict_path, "_registry", None)
    if reg is None:
        from .dictdb import load_registry
        reg = load_registry()
        _auto_dict_path._registry = reg  # type: ignore[attr-defined]
    # table/read 用 --page/--pages；dump/find 用 --pages；audit 全本（页来自 CSV）
    pages = None
    if getattr(args, "cmd", None) == "table":
        pages = str(getattr(args, "page", ""))
    else:
        pv = getattr(args, "pages", None)
        if isinstance(pv, list):
            pages = ",".join(str(x) for x in pv)
        else:
            pages = pv
    return _auto_dict_path(args.pdf, pages), True


def cmd_dict(args: argparse.Namespace) -> int:
    import json as _json

    from .dictdb import build_registry, load_registry, dict_info, index_hashes, write_index, match_report

    sub = args.dict_cmd
    try:
        if sub == "list":
            reg = build_registry(out_path=args.out) if args.refresh else load_registry(args.registry)
            rows = reg["dictionaries"]
            if args.json:
                Path(args.json).write_text(_json.dumps(reg, ensure_ascii=False, indent=2), encoding="utf-8")
                print(f"台账 JSON -> {args.json}")
            else:
                print(f"字典台账：{reg['count']} 份（schema {reg['schema_version']}，"
                      f"构建于 {reg['built_at']}）")
                print(f"{'dict_id':<28} {'标准':<14} {'哈希':>6} {'字符':>6} {'数字模式':<8} "
                      f"{'声明页':<10} {'来源PDF':<8}")
                for did, e in rows.items():
                    dp = e.get("declared_pages", {})
                    print(f"{did:<28} {e['source_standard']:<14} {e['hash_count']:>6} "
                          f"{e['char_count']:>6} {e['digit_mode']:<8} "
                          f"{str(dp.get('总页','?'))+'/'+str(dp.get('FZ页','?')):<10} "
                          f"{e['source_pdf_path']:<8}")
            return 0
        if sub == "info":
            reg = load_registry(args.registry)
            info = dict_info(args.dict_id, reg)
            if args.json:
                Path(args.json).write_text(_json.dumps(info, ensure_ascii=False, indent=2), encoding="utf-8")
                print(f"字典详情 JSON -> {args.json}")
            else:
                print(f"dict_id：{info['dict_id']}")
                for k in ("file", "source_standard", "source_pdf_path", "sha256", "size_bytes",
                          "mtime", "char_count", "hash_count", "digit_mode", "digit_note",
                          "declared_pages", "生成时间", "来源", "适用范围", "revision",
                          "maintainer", "reviewer"):
                    v = info.get(k, "")
                    if isinstance(v, (dict, list)):
                        v = _json.dumps(v, ensure_ascii=False)
                    print(f"  {k}: {v}")
            return 0
        if sub == "index":
            reg = load_registry(args.registry)
            idx, _sets = index_hashes(reg)
            p = write_index(idx, args.out)
            print(f"哈希倒排索引：{len(idx)} 个哈希 -> {p}")
            return 0
        if sub == "match":
            reg = load_registry(args.registry)
            _auto_dict_path._registry = reg  # type: ignore[attr-defined]
            from .dictdb import match_pdf
            result = match_pdf(args.pdf, pages=args.pages, registry=reg)
            print(match_report(result, out_path=args.json))
            if args.json:
                print(f"\n匹配报告 JSON -> {args.json}")
            return 0 if result["accepted"] else 2
    except Exception as e:
        print(f"错误：{e}", file=sys.stderr)
        return 1
    return 1


def cmd_read(args: argparse.Namespace) -> int:
    dict_path, is_auto = _resolve_dict_arg(args)
    if is_auto and dict_path is None:
        return 2
    pages = [int(p) - 1 for p in args.pages] if args.pages else None
    report = read_pdf(args.pdf, dict_path, pages=pages, with_tables=args.tables)
    print(report.summary())
    if args.out:
        export_markdown(report, args.out)
        print(f"Markdown -> {args.out}")
    if args.json:
        export_json(report, args.json)
        print(f"JSON -> {args.json}")
    return 0


def cmd_table(args: argparse.Namespace) -> int:
    import json as _json

    import pymupdf

    from .glyph import GlyphDecoder
    from .table import extract_tables_verbose, format_diagnostics

    doc = pymupdf.open(args.pdf)
    page_index = args.page - 1
    if page_index < 0 or page_index >= doc.page_count:
        doc.close()
        print(f"错误：--page {args.page} 超出范围（1..{doc.page_count}）", file=sys.stderr)
        return 1
    dict_path, is_auto = _resolve_dict_arg(args)
    if is_auto and dict_path is None:
        doc.close()
        return 2
    dec = None
    is_fz = any("FzBookMaker" in (f[3] or "") for f in doc[page_index].get_fonts(full=True))
    if dict_path:
        gd = GlyphDictionary.from_file(dict_path)
        dec = GlyphDecoder(doc, gd)
    elif is_fz:
        doc.close()
        print("错误：该页为方正字形页，必须提供字形字典 --dict（或用 --dict auto）", file=sys.stderr)
        return 1
    res = extract_tables_verbose(
        args.pdf, page_index, decoder=dec, block=args.block,
        mode=args.mode, fill_merged=args.fill_merged,
    )
    doc.close()
    diag = res["diagnostics"]
    if args.debug:
        print(format_diagnostics(res))
        print()
    if not res["tables"]:
        if not args.debug:
            print(f"未成表（p{args.page}）：{diag.get('reason') or '未检出表格'}")
        return 1
    tg = res["tables"][res["selected"] or 0]
    print(f"表 p{args.page} 方法={tg.method} {tg.n_rows}行×{tg.n_cols}列 "
          f"置信度={tg.confidence} 列置信度={tg.col_confidence}")
    rows = tg.to_csv_rows()
    for r in rows:
        print(" | ".join(r))
    if args.csv:
        export_csv(tg, args.csv)
        print(f"CSV -> {args.csv}")
    if args.json:
        payload = {
            "page": args.page,
            "method": tg.method,
            "confidence": tg.confidence,
            "col_confidence": tg.col_confidence,
            "merged_spans": tg.merged_spans,
            "diagnostics": diag,
            "grid": rows,
        }
        Path(args.json).write_text(_json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"JSON -> {args.json}")
    return 0


def cmd_compare(args: argparse.Namespace) -> int:
    # 用途门禁：检索链产出不得进入数值比对/入库
    if not _gate_numeric_inputs([args.src, args.tgt]):
        return 3

    def load(path: str) -> list[str]:
        with open(path, encoding="utf-8-sig") as fp:
            rows = list(csv.reader(fp))
        data = rows[1:] if args.header else rows
        return flatten_values(data, skip=args.skip)

    src = load(args.src)
    tgt = load(args.tgt)
    result = multiset_compare(src, tgt)
    print(result.report())
    if args.log:
        print(append_diff_log(args.log, result, note=args.note))
    return 0 if result.ok else 2


def cmd_info(args: argparse.Namespace) -> int:
    d = docops.info(args.pdf, password=args.password)
    print(docops.info_report(d))
    if args.json:
        Path(args.json).write_text(
            __import__("json").dumps(d, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        print(f"已写入：{args.json}")
    return 0


def cmd_merge(args: argparse.Namespace) -> int:
    r = docops.merge(args.pdfs, args.out, bookmarks=not args.no_bookmarks, password=args.password)
    print(f"已合并 {len(r['sources'])} 个文件，共 {r['pages']} 页 -> {r['out']}")
    for e in r["sources"]:
        print(f"  书签 p{e['from']}-{e['to']}: {Path(e['src']).stem}")
    return 0


def cmd_split(args: argparse.Namespace) -> int:
    r = docops.split(args.pdf, args.out_dir, every=args.every, ranges=args.ranges,
                     password=args.password)
    print(f"已拆为 {r['count']} 个文件 -> {r['out_dir']}")
    for p in r["parts"]:
        print(" ", p)
    return 0


def cmd_arrange(args: argparse.Namespace) -> int:
    r = docops.arrange(args.pdf, args.out, keep=args.keep, delete=args.delete,
                       rotate=args.rotate, blank_after=args.blank_after,
                       password=args.password)
    print(f"整理完成：{r['pages']} 页 -> {r['out']}")
    if r["rotated"]:
        print("  已旋转页：", r["rotated"])
    if r["blank_inserted_after"]:
        print("  空白页插在原页之后：", r["blank_inserted_after"])
    return 0


def cmd_extract_pages(args: argparse.Namespace) -> int:
    r = docops.extract_pages(args.pdf, args.pages, args.out, password=args.password)
    print(f"已提取 {r['pages']} 页 {r['kept']} -> {r['out']}")
    return 0


def cmd_compress(args: argparse.Namespace) -> int:
    r = docops.compress(args.pdf, args.out, level=args.level, password=args.password)
    print(f"{r['before']} -> {r['after']} 字节（{r['ratio']:.1%}）-> {r['out']}")
    return 0


def cmd_protect(args: argparse.Namespace) -> int:
    r = docops.protect(args.pdf, args.out, user_pw=args.user_password,
                       owner_pw=args.owner_password, allow=args.allow,
                       password=args.password)
    print(f"已加密（{r['encryption']}），允许：{r['allow']} -> {r['out']}")
    return 0


def cmd_unprotect(args: argparse.Namespace) -> int:
    r = docops.unprotect(args.pdf, args.out, password=args.password)
    print(f"已解密（原加密={r['was_encrypted']}）-> {r['out']}")
    return 0


def cmd_redact(args: argparse.Namespace) -> int:
    r = docops.redact(args.pdf, args.out, args.query, pages=args.page,
                      dict_path=args.dict, password=args.password,
                      replacement=args.replacement)
    print(r.report())
    if args.out:
        print(f"输出 -> {args.out}")
    return 0 if r.residual == 0 else 2


def cmd_watermark(args: argparse.Namespace) -> int:
    r = docops.watermark(args.pdf, args.out, args.text, pages=args.page,
                         opacity=args.opacity, fontsize=args.fontsize,
                         angle=args.angle, password=args.password)
    print(f"水印已写入 {r['pages']} 页 -> {r['out']}")
    return 0


def cmd_render(args: argparse.Namespace) -> int:
    r = docops.render(args.pdf, args.out, page=args.page, dpi=args.dpi,
                      password=args.password)
    print(f"p{r['page']} -> {r['out']}（{r['width']}x{r['height']} @ {r['dpi']}dpi）")
    return 0


def cmd_bookmarks(args: argparse.Namespace) -> int:
    import json as _json

    entries = _json.loads(Path(args.toc).read_text(encoding="utf-8"))
    r = docops.set_bookmarks(args.pdf, args.out, entries, password=args.password)
    print(f"已写入 {r['bookmarks']} 条书签 -> {r['out']}")
    return 0


def cmd_verify(args: argparse.Namespace) -> int:
    r = docops.verify(args.src, args.out, dict_path=args.dict,
                      src_pages=args.src_pages, out_pages=args.out_pages,
                      password=args.password)
    print(r.report())
    return 0 if r.ok else 2


def cmd_forms(args: argparse.Namespace) -> int:
    from . import advanced

    fields = advanced.forms_list(args.pdf, password=args.password)
    print(advanced.forms_report(fields))
    if args.json:
        Path(args.json).write_text(__import__("json").dumps(fields, ensure_ascii=False, indent=2),
                                   encoding="utf-8")
        print(f"已写入：{args.json}")
    return 0


def cmd_fill_forms(args: argparse.Namespace) -> int:
    import json as _json

    from . import advanced

    values = _json.loads(Path(args.values).read_text(encoding="utf-8"))
    r = advanced.fill_forms(args.pdf, args.out, values, flatten=args.flatten,
                            password=args.password)
    print(f"已填写 {len(r['filled'])} 个字段：{r['filled']}")
    if r["skipped"]:
        print("跳过：", r["skipped"])
    if r["flatten"]:
        print("已固化（bake）为页面内容")
    print(f"输出 -> {r['out']}")
    return 0


def cmd_sign(args: argparse.Namespace) -> int:
    from . import advanced

    r = advanced.sign(args.pdf, args.out, args.pfx, passphrase=args.password_pfx,
                      field_name=args.field, reason=args.reason, location=args.location,
                      contact=args.contact, signer_name=args.name, md_algorithm=args.md)
    print(f"已签名（域 {r['field']}，{r['md']}）-> {r['out']}")
    return 0


def cmd_sig_check(args: argparse.Namespace) -> int:
    from . import advanced

    items = advanced.signatures(args.pdf)
    print(advanced.signatures_report(items))
    if args.json:
        Path(args.json).write_text(__import__("json").dumps(items, ensure_ascii=False, indent=2),
                                   encoding="utf-8")
    return 0 if all((s.get("intact") and s.get("valid")) for s in items) and items else 2


def cmd_cid_scan(args: argparse.Namespace) -> int:
    """非 FZ 方正 CID 子集字体 ToUnicode 错乱检测（可选修复另存新 PDF）。"""
    import json as _json

    try:
        from .cidfix import (
            build_ref_from_font_files, format_findings_report, patch_pdf, scan_doc,
        )
    except Exception as e:
        print(f"cidfix 模块不可用：{e}")
        return 1
    if args.patch:
        r = patch_pdf(args.pdf, args.patch, ref_fonts=args.ref_font)
        print(format_findings_report(r))
        print(f"已写出修复副本：{r['out']}（重写 ToUnicode 流 {r['patched_tounicode_streams']} 个）")
        if args.json:
            Path(args.json).write_text(_json.dumps(r, ensure_ascii=False, indent=2), encoding="utf-8")
        return 0
    import pymupdf

    doc = pymupdf.open(args.pdf)
    ref_table = build_ref_from_font_files(args.ref_font) if args.ref_font else None
    r = scan_doc(doc, ref_table=ref_table)
    doc.close()
    print(format_findings_report(r))
    if args.json:
        Path(args.json).write_text(_json.dumps({
            "summary": r["summary"],
            "findings": r["findings"],
            "needs_fonts": r["needs_fonts"],
        }, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0


def cmd_preflight(args: argparse.Namespace) -> int:
    from . import advanced

    r = advanced.preflight(args.pdf, password=args.password, profile=args.profile)
    print(r.report())
    if args.json:
        import json as _json

        Path(args.json).write_text(_json.dumps({
            "path": r.path, "profile": r.profile, "score": r.score, "ok": r.ok,
            "items": [{"level": i.level, "name": i.name, "detail": i.detail} for i in r.items],
        }, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0 if r.ok else 2


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="wbpdf", description="WorkBuddy 自建 PDF 读写编辑工具箱")
    sub = p.add_subparsers(dest="cmd", required=True)

    c = sub.add_parser("classify", help="判型：方正字形 / 文本层 / 扫描件")
    c.add_argument("pdf")
    c.add_argument("--page", type=int, default=None, help="指定页(1-based)")
    c.set_defaults(func=cmd_classify)

    c = sub.add_parser("pageclass", help="逐页判型：输出页级分流映射，识别混合型 PDF")
    c.add_argument("pdf")
    c.add_argument("--json", default=None, help="导出页级映射到 JSON")
    c.set_defaults(func=cmd_pageclass)

    c = sub.add_parser("inspect", help="pdf-inspector 交叉验证判型（可选依赖）")
    c.add_argument("pdf")
    c.add_argument("--page", type=int, default=None, help="指定页(1-based)")
    c.add_argument("--deep", action="store_true",
                   help="附加深度体检：编码问题（cmap_gaps）+ 逐页 OCR 原因 + 版面特征")
    c.set_defaults(func=cmd_inspect)

    c = sub.add_parser("route", help="逐页路由：wbpdf 判型 + pdf-inspector 编码问题/OCR 原因 -> 分流决策")
    c.add_argument("pdf")
    c.add_argument("--json", default=None, help="导出路由计划 JSON")
    c.set_defaults(func=cmd_route)

    c = sub.add_parser("rag", help="英文标准检索链：OpenDataLoader 旁路抽取（numeric_trust=false，禁止入库）")
    c.add_argument("pdf")
    c.add_argument("--out-dir", default=None, help="输出目录（默认 <PDF名>_rag/）")
    c.add_argument("--format", default="markdown,json", help="输出格式，逗号分隔（markdown,json,text,html）")
    c.add_argument("--pages", default=None, help="页范围，如 1-20 或 42,43")
    c.add_argument("--hybrid", action="store_true",
                   help="局部 Hybrid（须同时给 --pages 或 --picture-area-threshold）")
    c.add_argument("--ocr-lang", default=None, help="Hybrid OCR 语言（en / ch_sim / ch_sim,en）")
    c.add_argument("--picture-area-threshold", type=float, default=None,
                   help="Hybrid 图片面积阈值（0~1）")
    c.add_argument("--sanitize", action="store_true", help="注入过滤与脱敏（邮箱/URL/电话/身份证）")
    c.add_argument("--struct-tree", action="store_true", help="使用 Tagged PDF 结构树")
    c.add_argument("--password", default=None)
    c.add_argument("--max-file-size", type=float, default=1024.0, help="单文件上限 MB（默认 1024）")
    c.add_argument("--out", default=None, help="Markdown 输出文件（可选，复制自输出目录）")
    c.add_argument("--json", default=None, help="JSON 输出文件（可选，复制自输出目录）")
    c.set_defaults(func=cmd_rag)

    c = sub.add_parser("rag-doctor", help="检索链体检：Python/OpenDataLoader/Java/Hybrid 是否就绪")
    c.add_argument("--json", default=None)
    c.set_defaults(func=cmd_rag_doctor)

    c = sub.add_parser("dict", help="字典台账与保守自动匹配（list/info/index/match）")
    dc = c.add_subparsers(dest="dict_cmd", required=True)

    dsub = dc.add_parser("list", help="列出台账中的全部字典（默认 69 份）")
    dsub.add_argument("--json", default=None, help="导出完整台账 JSON")
    dsub.add_argument("--refresh", action="store_true", help="重新扫描字典目录生成台账")
    dsub.add_argument("--out", default=None, help="--refresh 时台账输出路径")
    dsub.add_argument("--registry", default=None, help="指定台账 JSON 路径")
    dsub.set_defaults(func=cmd_dict)

    dsub = dc.add_parser("info", help="查看某份字典元数据（dict_id 或 .json 路径）")
    dsub.add_argument("dict_id")
    dsub.add_argument("--json", default=None, help="导出详情 JSON")
    dsub.add_argument("--registry", default=None)
    dsub.set_defaults(func=cmd_dict)

    dsub = dc.add_parser("index", help="构建哈希倒排索引 hash -> [dict_id]（json.gz）")
    dsub.add_argument("--out", default=None, help="索引输出路径")
    dsub.add_argument("--registry", default=None)
    dsub.set_defaults(func=cmd_dict)

    dsub = dc.add_parser("match", help="为 PDF 保守自动匹配字典（不采纳低置信）")
    dsub.add_argument("pdf")
    dsub.add_argument("--pages", default=None, help="页范围，如 10-12；默认全部页")
    dsub.add_argument("--json", default=None, help="匹配报告 JSON 输出路径")
    dsub.add_argument("--registry", default=None)
    dsub.set_defaults(func=cmd_dict)

    c = sub.add_parser("dict-check", help="校验字形字典数字覆盖")
    c.add_argument("dict")
    c.set_defaults(func=cmd_dict_check)

    c = sub.add_parser("build-dict", help="从样本页生成待认读字典骨架")
    c.add_argument("pdf")
    c.add_argument("--start", type=int, required=True, help="起始页(0-based)")
    c.add_argument("--end", type=int, required=True, help="结束页(不含,0-based)")
    c.add_argument("--min-pages", type=int, default=3)
    c.add_argument("--out", default="glyph_skeleton.json")
    c.set_defaults(func=cmd_build_dict)

    c = sub.add_parser("read", help="统一读取：自动分流并导出")
    c.add_argument("pdf")
    c.add_argument("--dict", default=None, help="字形字典（方正型必填；auto=保守自动匹配）")
    c.add_argument("--pages", nargs="*", help="页号列表(1-based)，默认全部")
    c.add_argument("--tables", action="store_true", help="同时落格提取表格")
    c.add_argument("--out", default=None, help="Markdown 输出")
    c.add_argument("--json", default=None, help="JSON 输出")
    c.set_defaults(func=cmd_read)

    c = sub.add_parser("table", help="提取单页表格（字形解码落格；--debug 诊断 / --mode 降级重建）")
    c.add_argument("pdf")
    c.add_argument("--dict", default=None, help="字形字典（方正页必填；auto=保守自动匹配；文本页可省）")
    c.add_argument("--page", type=int, required=True, help="页号(1-based)")
    c.add_argument("--block", type=int, default=None, help="一页多表取第几张(0起)")
    c.add_argument("--csv", default=None)
    c.add_argument("--json", default=None, help="导出 JSON（含置信度/诊断/网格）")
    c.add_argument("--mode", choices=["auto", "geometry", "textflow"], default="auto",
                   help="auto=几何优先失败降级 textflow；geometry=按线几何切格；textflow=按文本行/字块聚类重建")
    c.add_argument("--fill-merged", action="store_true",
                   help="合并格按几何展开，父级值重复写入所跨每一行/列")
    c.add_argument("--debug", action="store_true",
                   help="输出线检测/列几何/行带/合并格/置信度诊断与未成表原因")
    c.set_defaults(func=cmd_table)

    c = sub.add_parser("dump", help="全文导出（文本层直取 / 方正字形解码，支持页范围与 JSON）")
    c.add_argument("pdf")
    c.add_argument("--dict", default=None, help="字形字典（选中页含方正字形时必填；auto=保守自动匹配）")
    c.add_argument("--password", default=None, help="已加密 PDF 的密码")
    c.add_argument("--pages", default=None, help="页范围，如 1,3-5 或 600-700；默认全部")
    fmt = c.add_mutually_exclusive_group()
    fmt.add_argument("--txt", action="store_true", help="输出纯文本（默认）")
    fmt.add_argument("--json", action="store_true", help="输出 JSON（页码/页型/文本）")
    c.add_argument("--out", default=None, help="输出文件；省略则写 stdout")
    c.set_defaults(func=cmd_dump)

    c = sub.add_parser("find", help="全文检索：页码、行号、上下文片段，支持正则与页范围")
    c.add_argument("pdf")
    c.add_argument("pattern")
    c.add_argument("-C", "--context", type=int, default=2, help="上下文行数（默认 2）")
    c.add_argument("--pages", default=None, help="页范围，如 1,3-5 或 600-700；默认全部")
    c.add_argument("--dict", default=None, help="字形字典（选中页含方正字形时必填；auto=保守自动匹配）")
    c.add_argument("--password", default=None, help="已加密 PDF 的密码")
    c.add_argument("--regex", action="store_true", help="把 pattern 作为正则表达式")
    c.add_argument("--json", action="store_true", help="输出 JSON")
    c.add_argument("--out", default=None, help="输出文件；省略则写 stdout")
    c.set_defaults(func=cmd_find)

    c = sub.add_parser("audit", help="溯源审计：按 CSV 行重抽 PDF 原页并严格匹配键/值")
    c.add_argument("pdf")
    c.add_argument("csv")
    c.add_argument("--page-col", required=True, help="页码列名（可含 PDF p.N，取首个页码）")
    c.add_argument("--key-col", action="append", required=True, help="键列名，可重复传入")
    c.add_argument("--value-col", required=True, help="待核对值列名（支持前缀，如 Rm_min）")
    c.add_argument("--dict", default=None, help="字形字典（选中页含方正字形时必填；auto=保守自动匹配）")
    c.add_argument("--password", default=None, help="已加密 PDF 的密码")
    c.add_argument("--json", default=None, help="审计结果 JSON 输出路径")
    c.add_argument("--csv-out", dest="audit_csv", default=None, help="未命中明细 CSV 输出路径")
    c.set_defaults(func=cmd_audit)

    c = sub.add_parser("drawing", help="工程图纸读取：PDF/图片/DXF 结构化 JSON + overlay，DWG 自动/指引转换")
    c.add_argument("file", help="pdf / 图片 / dxf / dwg")
    c.add_argument("--pages", default=None, help="PDF/图片/DXF 页码，如 1,3-5；DXF/DWG 为页序号(1=modelspace)")
    c.add_argument("--dpi", type=int, default=200, help="PDF/图片渲染 DPI（默认 200）")
    c.add_argument("--overlay", default=None, help="overlay PNG 输出路径")
    c.add_argument("--json", default=None, help="结构化 JSON 输出路径；省略则写 stdout")
    c.add_argument("--bubbler", default=None, help="本机 The-Bubbler 仓库路径（可选）")
    c.add_argument("--no-bubbler", action="store_true", help="禁用 The-Bubbler，仅用低置信度文本层回退")
    c.add_argument("--no-convert", action="store_true",
                   help="禁用 DWG 自动转换（本机有 ODA File Converter / dwg2dxf 时默认自动转 DXF）")
    c.set_defaults(func=cmd_drawing)

    c = sub.add_parser("compare", help="值序列多重集比对")
    c.add_argument("--src", required=True, help="原页 CSV")
    c.add_argument("--tgt", required=True, help="库内 CSV")
    c.add_argument("--skip", type=int, default=0, help="跳过前 N 列")
    c.add_argument("--header", action="store_true", help="首行是表头")
    c.add_argument("--log", default=None, help="差异登记 CSV")
    c.add_argument("--note", default="")
    c.set_defaults(func=cmd_compare)

    c = sub.add_parser("extract", help="通用提取：逐页分流提取文字与表格")
    c.add_argument("pdf")
    c.add_argument("--dict", default=None, help="字形字典（含方正页时必填）")
    c.add_argument("--do-ocr", action="store_true", help="对图片页实际执行 OCR")
    c.add_argument("--page", type=int, action="append", default=None, help="指定页(1-based,可重复)")
    c.add_argument("--route", action="store_true",
                   help="启用 pdf-inspector 逐页路由（文本层乱码改走 OCR；方正页仍字形解码）")
    c.add_argument("--md", default=None, help="导出 Markdown")
    c.add_argument("--json", default=None, help="导出 JSON")
    c.add_argument("--tables-csv", default=None, help="所有表格合并导出 CSV")
    c.set_defaults(func=cmd_extract)

    # ---------------- Acrobat 工作流层 ----------------

    c = sub.add_parser("info", help="文档属性：页数/尺寸/加密/书签/页型分布")
    c.add_argument("pdf")
    c.add_argument("--password", default=None)
    c.add_argument("--json", default=None)
    c.set_defaults(func=cmd_info)

    c = sub.add_parser("merge", help="合并多个 PDF（每个源文件生成书签）")
    c.add_argument("out", help="输出 PDF")
    c.add_argument("pdfs", nargs="+", help="源 PDF 列表")
    c.add_argument("--no-bookmarks", action="store_true")
    c.add_argument("--password", default=None)
    c.set_defaults(func=cmd_merge)

    c = sub.add_parser("split", help="拆分：每 N 页或指定范围")
    c.add_argument("pdf")
    c.add_argument("--out-dir", required=True)
    c.add_argument("--every", type=int, default=None, help="每 N 页一个文件")
    c.add_argument("--ranges", default=None, help='分组范围，如 "1-3;4-6"')
    c.add_argument("--password", default=None)
    c.set_defaults(func=cmd_split)

    c = sub.add_parser("arrange", help="整理页面：保留/删除/旋转/插空白页")
    c.add_argument("pdf")
    c.add_argument("-o", "--out", required=True)
    c.add_argument("--keep", default=None, help="保留页，如 1,3-5")
    c.add_argument("--delete", default=None, help="删除页")
    c.add_argument("--rotate", default=None, help='旋转，如 "1:90,2:180"')
    c.add_argument("--blank-after", default=None, help="在这些原页后插空白页，如 3,7")
    c.add_argument("--password", default=None)
    c.set_defaults(func=cmd_arrange)

    c = sub.add_parser("extract-pages", help="提取指定页到新文件")
    c.add_argument("pdf")
    c.add_argument("--pages", required=True, help="页范围，如 1,3-5")
    c.add_argument("-o", "--out", required=True)
    c.add_argument("--password", default=None)
    c.set_defaults(func=cmd_extract_pages)

    c = sub.add_parser("compress", help="无损压缩（不降采样、不丢字体）")
    c.add_argument("pdf")
    c.add_argument("-o", "--out", required=True)
    c.add_argument("--level", choices=["light", "balanced", "strong"], default="balanced")
    c.add_argument("--password", default=None)
    c.set_defaults(func=cmd_compress)

    c = sub.add_parser("protect", help="AES-256 加密并设置权限")
    c.add_argument("pdf")
    c.add_argument("-o", "--out", required=True)
    c.add_argument("--user-password", default="", help="打开密码（可空）")
    c.add_argument("--owner-password", required=True, help="权限密码（必填）")
    c.add_argument("--allow", default="print,copy,accessibility",
                   help="允许项：print,copy,accessibility,annotate,form,modify,assemble / all / none")
    c.add_argument("--password", default=None, help="源文件打开密码")
    c.set_defaults(func=cmd_protect)

    c = sub.add_parser("unprotect", help="解密另存")
    c.add_argument("pdf")
    c.add_argument("-o", "--out", required=True)
    c.add_argument("--password", required=True)
    c.set_defaults(func=cmd_unprotect)

    c = sub.add_parser("redact", help="按文字涂黑（方正页走字形解码，真删内容流）")
    c.add_argument("pdf")
    c.add_argument("-o", "--out", default=None)
    c.add_argument("--query", required=True, help="要涂黑的文字（解码后可读文本）")
    c.add_argument("--dict", default=None, help="字形字典（方正页必填）")
    c.add_argument("--page", default=None, help="页范围，如 1,3-5")
    c.add_argument("--replacement", default=None, help="替换文字（等同 Acrobat 编辑文本）")
    c.add_argument("--password", default=None)
    c.set_defaults(func=cmd_redact)

    c = sub.add_parser("watermark", help="添加斜向半透明水印")
    c.add_argument("pdf")
    c.add_argument("-o", "--out", required=True)
    c.add_argument("--text", required=True)
    c.add_argument("--page", default=None, help="页范围，默认全部")
    c.add_argument("--opacity", type=float, default=0.15)
    c.add_argument("--fontsize", type=float, default=None)
    c.add_argument("--angle", type=float, default=45.0)
    c.add_argument("--password", default=None)
    c.set_defaults(func=cmd_watermark)

    c = sub.add_parser("render", help="页面渲染为 PNG")
    c.add_argument("pdf")
    c.add_argument("-o", "--out", required=True)
    c.add_argument("--page", type=int, default=1)
    c.add_argument("--dpi", type=int, default=150)
    c.add_argument("--password", default=None)
    c.set_defaults(func=cmd_render)

    c = sub.add_parser("bookmarks", help="写入书签（JSON: [[level,title,page],…]）")
    c.add_argument("pdf")
    c.add_argument("--toc", required=True, help="书签 JSON 文件")
    c.add_argument("-o", "--out", required=True)
    c.add_argument("--password", default=None)
    c.set_defaults(func=cmd_bookmarks)

    c = sub.add_parser("verify", help="保真复核：比对源与产物的逐页解码指纹")
    c.add_argument("src")
    c.add_argument("out")
    c.add_argument("--dict", default=None, help="字形字典（含方正页必填）")
    c.add_argument("--src-pages", default=None, help="源页范围，默认全部")
    c.add_argument("--out-pages", default=None, help="产物页范围，默认全部")
    c.add_argument("--password", default=None)
    c.set_defaults(func=cmd_verify)

    c = sub.add_parser("forms", help="列出表单字段（AcroForm）")
    c.add_argument("pdf")
    c.add_argument("--password", default=None)
    c.add_argument("--json", default=None)
    c.set_defaults(func=cmd_forms)

    c = sub.add_parser("fill-forms", help="按字段名填写表单（可固化 bake）")
    c.add_argument("pdf")
    c.add_argument("--values", required=True, help='JSON 文件，如 {"name":"张三","agree":true}')
    c.add_argument("-o", "--out", required=True)
    c.add_argument("--flatten", action="store_true", help="填写后固化为页面内容")
    c.add_argument("--password", default=None)
    c.set_defaults(func=cmd_fill_forms)

    c = sub.add_parser("sign", help="用 PKCS#12 证书数字签名（pyHanko，增量签名）")
    c.add_argument("pdf")
    c.add_argument("-o", "--out", required=True)
    c.add_argument("--pfx", required=True, help=".p12/.pfx 证书文件")
    c.add_argument("--password-pfx", default="", help="证书密码")
    c.add_argument("--field", default="Signature1", help="签名字段名")
    c.add_argument("--reason", default="")
    c.add_argument("--location", default="")
    c.add_argument("--contact", default="")
    c.add_argument("--name", default="")
    c.add_argument("--md", default="sha256")
    c.set_defaults(func=cmd_sign)

    c = sub.add_parser("sig-check", help="校验数字签名：完整性/有效性/信任")
    c.add_argument("pdf")
    c.add_argument("--json", default=None)
    c.set_defaults(func=cmd_sig_check)

    c = sub.add_parser("cid-scan", help="非 FZ 方正 CID 子集字体 ToUnicode 错乱检测 / 修复")
    c.add_argument("pdf")
    c.add_argument("--patch", default=None, help="输出修复后的新 PDF（不改源文件）")
    c.add_argument("--ref-font", action="append", default=None, help="本地参考完整方正字库（可重复）")
    c.add_argument("--json", default=None, help="导出检测 JSON")
    c.set_defaults(func=cmd_cid_scan)

    c = sub.add_parser("preflight", help="PDF/A 结构预检（字体/加密/XMP/OutputIntent/脚本/DPI）")
    c.add_argument("pdf")
    c.add_argument("--password", default=None)
    c.add_argument("--profile", default="pdfa-2b")
    c.add_argument("--json", default=None)
    c.set_defaults(func=cmd_preflight)

    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
