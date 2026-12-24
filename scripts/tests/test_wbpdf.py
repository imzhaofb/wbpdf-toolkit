# -*- coding: utf-8 -*-
"""wbpdf 自动化测试：判型 / 字典 / 字形解码 / 多重集比对。

用真实的 GB/T 150.2-2024 PDF 与已固化字典做端到端验证。
运行： python tests/test_wbpdf.py
"""
import os
import sys
from collections import Counter

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pymupdf

from wbpdf.classify import classify, PDFKind
from wbpdf.glyph import GlyphDecoder, GlyphDictionary, glyph_hash, glyph_segments
from wbpdf.compare import multiset_compare, flatten_values
from wbpdf.table import TableGrid, cell_kind, norm

ROOT = os.environ.get("WBPDF_TEST_ROOT", "")
PDF = os.path.join(ROOT, "GB", "GBT 150.2_2024_压力容器 第2部分：材料.pdf")
DICT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                    "data", "glyph_dict_fzbookmaker.json")

passed = 0
failed = 0


def check(name, cond, detail=""):
    global passed, failed
    if cond:
        passed += 1
        print(f"  PASS  {name}" + (f"  ({detail})" if detail else ""))
    else:
        failed += 1
        print(f"  FAIL  {name}  {detail}")


def main():
    if not ROOT or not os.path.isdir(ROOT):
        print("未设置 WBPDF_TEST_ROOT（含 GB/ASME 等子目录的样例根目录），跳过真实样例回归。")
        print("用法：WBPDF_TEST_ROOT=<样例根目录> python tests/test_wbpdf.py")
        return 0
    print("== 1. 字典自检 ==")
    gd = GlyphDictionary.from_file(DICT)
    ok, cov = gd.check_digits()
    check("字典加载", len(gd) >= 21, f"{len(gd)} 字形")
    check("数字 0-9 全覆盖", ok, str(cov))

    print("== 2. 判型 ==")
    doc = pymupdf.open(PDF)
    cls = classify(doc, page_index=41)
    check("判为方正书版字形型", cls.kind == PDFKind.FZBOOKMAKER, f"{cls.kind.value}, {cls.score}/4")
    check("四特征全中", cls.score == 4, str(cls.features))

    print("== 3. 字形解码（数据字体覆盖率）==")
    dec = GlyphDecoder(doc, gd)
    # 数据字体（FzBookMaker2DlFont2）的 21 个字形必须全部命中字典
    for pno in [41, 42, 43, 44]:
        maps, stat = dec.page_map(pno)
        data_font = maps.get("FzBookMaker2DlFont2", {})
        decoded_vals = [v for k, v in data_font.items() if v != "?"]
        # 数据字体的每个字符码都应被解码（空格不计）
        undecoded = [k for k, v in data_font.items() if v == "?" and k != 32]
        check(f"p{pno+1} 数据字体全解码",
              len(undecoded) == 0 and len(decoded_vals) >= 20,
              f"解码 {len(decoded_vals)} / 未解 {len(undecoded)} / 全页known {stat.known}")

    # 抽查：解码后的文本里应出现合理的数字串
    txt, _ = dec.decode_page_text(41)
    has_digits = any(ch.isdigit() for ch in txt)
    check("解码文本含可读数字", has_digits, repr(txt[:60]))
    doc.close()

    print("== 4. 多重集比对 ==")
    r = multiset_compare(["100", "200", "125", "125"], ["200", "100", "125"])
    check("漏录重复值被捕获", r.only_in_source == ["125"], str(r.only_in_source))
    r2 = multiset_compare(["1", "2", "3"], ["3", "2", "1"])
    check("行序不同不误报", r2.ok, r2.report().replace("\n", " "))
    r3 = multiset_compare(["100", "200"], ["100", "200", "300"])
    check("末尾截断/多录被捕获", r3.only_in_target == ["300"], str(r3.only_in_target))

    print("== 5. 单元格空值语义 ==")
    check("横杠占位被识别", cell_kind("—") == "dash" and cell_kind("/-") == "dash"
          and cell_kind("//") == "dash", "—, /-, //")
    check("含数字不误判为占位", cell_kind("50/100") == "value" and cell_kind("08") == "value")
    check("留空/未知字形分类", cell_kind("  ") == "blank" and cell_kind("GB?T") == "unknown")
    check("norm 不再静默吞掉 ?", norm("GB?T14976") == "GB?T14976", repr(norm("GB?T14976")))
    tg = TableGrid(page=1, grid=[["08", "930", "—", "", "?30"],
                                 ["10", "920", "—", "—", "325"]])
    check("特殊格统计统一", (tg.dash_cells, tg.merged_blank, tg.unknown_cells) == (3, 1, 1),
          f"dash={tg.dash_cells} blank={tg.merged_blank} unknown={tg.unknown_cells}")
    check("特殊格坐标可定位", len(tg.special_cells()) == 4, str(tg.special_cells()[:2]))
    mg = TableGrid(page=1, grid=[["代号", "标准", "20", "800"],
                                 ["S30408", "NB/T", "147", ""],
                                 ["", "", "140", "—"],
                                 ["S30403", "NB/T", "130", ""]])
    rows = mg.material_rows(identity_cols=[0, 1], header_rows=1)
    check("合并格向下继承", rows[2][0] == "S30408" and rows[2][1] == "NB/T", str(rows[2]))
    check("数值真空不继承", rows[1][3] == "" and rows[3][3] == "", "800℃列保持空")
    check("横杠不被覆盖", rows[2][3] == "—", repr(rows[2][3]))

    print("== 5b. 文本页原生表格（合并格几何展开）==")
    from wbpdf.table import extract_table_native
    p1173 = os.path.join(ROOT, "GB", "GBT 1173_2013_铸造铝合金.pdf")
    p3880 = os.path.join(ROOT, "GB", "GBT 3880.2_2024_一般工业用铝及铝合金板、带材 第2部分：力学性能.pdf")
    t13 = extract_table_native(p1173, 12) if os.path.exists(p1173) else None
    check("1173 表3 提取为 34×8", bool(t13) and len(t13.grid) == 34 and t13.n_cols == 8,
          str((len(t13.grid), t13.n_cols)) if t13 else "None")
    check("1173 合并牌号/代号按行展开",
          bool(t13) and t13.grid[2][2] == "ZL101" and t13.grid[3][2] == "ZL101"
          and t13.grid[2][1] == "ZAlSi7Mg",
          str(t13.grid[3][:4]) if t13 else "")
    t7 = extract_table_native(p3880, 6) if os.path.exists(p3880) else None
    check("3880.2 跨行合并格展开(Rm 重复到第二行)",
          bool(t7) and t7.grid[4][0] == "1A99" and t7.grid[5][0] == "1A99"
          and t7.grid[4][4] == "≥60" and t7.grid[5][4] == "≥60",
          str([t7.grid[4][:5], t7.grid[5][:5]]) if t7 else "None")
    check("3880.2 跨列合并表头展开",
          bool(t7) and t7.grid[0][4] == t7.grid[0][7] == "室温拉伸试验结果",
          str(t7.grid[0]) if t7 else "")

    print("== 5c. P0-1 表格落格：诊断 / 几何 / 文本流 / 合并格 ==")
    import unicodedata
    from wbpdf.table import extract_tables_verbose, detect_ruling_lines, norm as _norm

    def flat(s):
        return _norm(unicodedata.normalize("NFKC", str(s)))

    GB = os.path.join(ROOT, "GB")
    DICT_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data")

    def tables(pdfname, dictname, page, **kw):
        path = os.path.join(GB, pdfname)
        doc = pymupdf.open(path)
        dec = GlyphDecoder(doc, GlyphDictionary.from_file(os.path.join(DICT_DIR, dictname)))
        res = extract_tables_verbose(path, page - 1, decoder=dec, **kw)
        doc.close()
        return res

    r1174 = tables("GBT 1174_2022_铸造轴承合金.pdf", "glyph_dict_fz_1174.json", 12)
    t1174 = r1174["tables"][0]
    check("1174 p12 几何落格 9×8 / 置信度", (t1174.n_rows, t1174.n_cols) == (9, 8)
          and t1174.method == "geometry" and t1174.confidence >= 0.9,
          f"{t1174.n_rows}×{t1174.n_cols} {t1174.method} {t1174.confidence}")
    check("1174 p12 表头列顺序正确", flat(t1174.grid[0][1]) == "合金牌号"
          and flat(t1174.grid[1][4]).startswith("抗拉强度"), str([flat(c) for c in t1174.grid[1][:6]]))
    check("1174 p12 数值逐格正确（0.3/90 末行）",
          flat(t1174.grid[8][6]) == "0.3" and flat(t1174.grid[8][7]) == "90",
          str([flat(c) for c in t1174.grid[8]]))
    r1174p10 = tables("GBT 1174_2022_铸造轴承合金.pdf", "glyph_dict_fz_1174.json", 10, block=2)
    t1174p10 = r1174p10["tables"][r1174p10["selected"]]
    r1174p11 = tables("GBT 1174_2022_铸造轴承合金.pdf", "glyph_dict_fz_1174.json", 11, block=0)
    t1174p11 = r1174p11["tables"][r1174p11["selected"]]
    check("1174 p10/p11 多表页按 block 落格",
          (t1174p10.n_rows, t1174p10.n_cols) == (15, 7)
          and any(flat(c) == "ZCuSn5Pb5Zn5" for row in t1174p10.grid for c in row)
          and (t1174p11.n_rows, t1174p11.n_cols) == (16, 7)
          and any(flat(c) == "ZCuPb20Sn5" for row in t1174p11.grid for c in row),
          f"p10={t1174p10.n_rows}×{t1174p10.n_cols} p11={t1174p11.n_rows}×{t1174p11.n_cols}")

    r1175 = tables("GBT 1175_2018_铸造锌合金.pdf", "glyph_dict_fz_1175.json", 5)
    t1175 = r1175["tables"][0]
    check("1175 p5 原 0 表 -> 18×7 成表", (t1175.n_rows, t1175.n_cols) == (18, 7)
          and t1175.method == "geometry", f"{t1175.n_rows}×{t1175.n_cols} {t1175.method}")
    check("1175 p5 首行数值 175/0.5/80",
          [flat(t1175.grid[1][i]) for i in (4, 5, 6)] == ["175", "0.5", "80"],
          str([flat(c) for c in t1175.grid[1]]))
    r1175f = tables("GBT 1175_2018_铸造锌合金.pdf", "glyph_dict_fz_1175.json", 5,
                    mode="textflow", fill_merged=False)
    tf = r1175f["tables"][0]
    check("1175 p5 textflow 降级重建（≥7 列且含 175）",
          tf.method == "textflow" and tf.n_cols >= 7
          and any(flat(c) == "175" for row in tf.grid for c in row),
          f"{tf.n_rows}×{tf.n_cols} conf={tf.confidence}")
    r1175no = tables("GBT 1175_2018_铸造锌合金.pdf", "glyph_dict_fz_1175.json", 1)
    check("无表页非零退出语义（0 表 + 原因）",
          not r1175no["tables"] and bool(r1175no["diagnostics"].get("reason")),
          str(r1175no["diagnostics"].get("reason"))[:80])

    r1527 = tables("GBT 1527_2017_铜及铜合金拉制管.pdf", "glyph_dict_fz_1527.json", 4, block=0)
    t1527 = r1527["tables"][0]
    check("1527 p4 表1 几何落格 14×8 且多行文本分层",
          (t1527.n_rows, t1527.n_cols) == (14, 8)
          and "软化退火" in " ".join(flat(c) for c in t1527.grid[3]),
          f"{t1527.n_rows}×{t1527.n_cols}")
    r1527b = tables("GBT 1527_2017_铜及铜合金拉制管.pdf", "glyph_dict_fz_1527.json", 4, block=1)
    t1527b = r1527b["tables"][r1527b["selected"]]
    check("1527 p4 表2 6×5 / ≤100 落格",
          (t1527b.n_rows, t1527b.n_cols) == (6, 5)
          and "≤100" in [flat(c) for c in t1527b.grid[1]],
          str([flat(c) for c in t1527b.grid[1]]))

    r1176 = tables("GBT 1176_2013_铸造铜及铜合金.pdf", "glyph_dict_fz_1176.json", 5,
                   fill_merged=True)
    t1176 = r1176["tables"][0]
    joined = " ".join(flat(c) for row in t1176.grid for c in row)
    check("1176 p5 旋转内容页 15×14 / 数字与元素符号正确",
          (t1176.n_rows, t1176.n_cols) == (15, 14)
          and "ZCuSn3Zn8Pb6Ni1" in joined and "2.0~4.0" in joined,
          f"{t1176.n_rows}×{t1176.n_cols} {joined[:60]}")
    check("1176 p5 合并表头父级值重复到跨列",
          all(flat(c) == "主要元素含量(质量分数)/%"
              for c in t1176.grid[0][3:]),
          str([flat(c) for c in t1176.grid[0][:5]]))
    check("诊断含横竖线/列几何/行带/合并格与置信度",
          r1174["diagnostics"]["lines"]["h_segments"] > 0
          and r1174["diagnostics"]["lines"]["v_segments"] > 0
          and bool(t1174.diagnostics.get("x_intervals"))
          and bool(t1174.diagnostics.get("y_bands"))
          and bool(t1174.merged_spans)
          and len(t1174.col_confidence) == t1174.n_cols,
          f"lines={r1174['diagnostics']['lines']['h_segments']}/{r1174['diagnostics']['lines']['v_segments']}")

    print("== 5d. P0-2 全文导出与检索 ==")
    from wbpdf.fulltext import load_fulltext, search_fulltext

    ASM = os.path.join(ROOT, "ASME", "ASM Handbook V- 2 Properties and Selection.. Nonferrous Alloys and Special-Purpose Materials.pdf")
    asm = load_fulltext(ASM, pages_spec="600-700")
    ashits = search_fulltext(asm, "Poisson's ratio", context=1)
    check("ASM Vol2 600-700 命中 Poisson's ratio（含 p623）",
          len(ashits) >= 1 and any(h.page == 623 for h in ashits)
          and all(h.snippet and h.line > 0 for h in ashits),
          f"hits={len(ashits)}, pages={sorted({h.page for h in ashits})[:12]}")
    curly = search_fulltext(asm, "Poisson’s   ratio", context=0)
    check("弯引号/多余空白归一后仍命中 p623",
          any(h.page == 623 for h in curly),
          f"hits={len(curly)}")
    regex_hits = search_fulltext(asm, r"Poisson.s\s+ratio", context=0, regex=True)
    check("--regex 模式命中同一批页",
          {h.page for h in regex_hits} == {h.page for h in ashits},
          f"pages={sorted({h.page for h in regex_hits})[:12]}")
    fzdump = load_fulltext(
        PDF, pages_spec="42",
        dict_path=os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                               "data", "glyph_dict_fz_150_2.json"),
    )
    check("方正页 dump 走字形解码并保留页型",
          fzdump.pages[0].kind == "fzbookmaker-glyph"
          and "GB/T150.2" in fzdump.pages[0].text
          and fzdump.pages[0].chars > 500,
          f"{fzdump.pages[0].kind} chars={fzdump.pages[0].chars}")

    print("== 5e. P0-3 溯源审计 ==")
    import csv as _csv
    from wbpdf.audit import audit_pdf

    LIB = os.environ.get("WBPDF_TEST_LIB_DIR", os.path.join(ROOT, "std_tables"))
    DATA_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data")
    AUDIT_CASES = [
        ("GBT 1173_2013_铸造铝合金.pdf", "有色_GBT1173.csv", "glyph_dict_fz_1173.json"),
        ("GBT 1176_2013_铸造铜及铜合金.pdf", "有色_GBT1176.csv", "glyph_dict_fz_1176.json"),
        ("GBT 3880.2_2024_一般工业用铝及铝合金板、带材 第2部分：力学性能.pdf",
         "有色_GBT3880.2.csv", None),
    ]
    audited = []
    for pdfname, csvname, gd_name in AUDIT_CASES:
        audited.append(audit_pdf(
            os.path.join(GB, pdfname), os.path.join(LIB, csvname),
            "力学出处", ["牌号", "工艺状态", "规格"], "Rm_min",
            dict_path=os.path.join(DATA_DIR, gd_name) if gd_name else None,
        ))
    check("有色合金库 294/294 逐行原页审计",
          sum(r.stats["total"] for r in audited) == 294
          and sum(r.stats["hit"] for r in audited) == 294
          and sum(r.stats["miss"] for r in audited) == 0,
          str([r.stats for r in audited]))
    bad_csv = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                           "out", "_test_audit_bad.csv")
    os.makedirs(os.path.dirname(bad_csv), exist_ok=True)
    src_csv = os.path.join(LIB, "有色_GBT1173.csv")
    with open(src_csv, encoding="utf-8-sig", newline="") as fp:
        reader = _csv.DictReader(fp)
        fields = reader.fieldnames
        rows = list(reader)
    value_field = next(f for f in fields if f.startswith("Rm_min"))
    rows[0][value_field] = "156"
    with open(bad_csv, "w", encoding="utf-8-sig", newline="") as fp:
        writer = _csv.DictWriter(fp, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)
    bad_audit = audit_pdf(
        os.path.join(GB, "GBT 1173_2013_铸造铝合金.pdf"), bad_csv,
        "力学出处", ["牌号", "工艺状态", "规格"], "Rm_min",
        dict_path=os.path.join(DATA_DIR, "glyph_dict_fz_1173.json"),
    )
    miss = [r for r in bad_audit.rows if r.status == "miss"]
    check("人为改错 1 值能报未命中并给排查行",
          len(miss) == 1 and miss[0].expected == "156"
          and bool(miss[0].candidates),
          f"miss={len(miss)} candidates={len(miss[0].candidates) if miss else 0}")

    print("== 5f. 阶段二：drawing 图纸读取 ==")
    from wbpdf.drawing import read_drawing, _bubbler_engine

    bubbler_engine = _bubbler_engine(None, True)
    check("The-Bubbler 外部运行时可导入（不拷贝 GPL 源码）",
          bubbler_engine["available"] and "GPLv3" in bubbler_engine["license"],
          str(bubbler_engine.get("reason") or bubbler_engine["path"]))
    import ezdxf
    draw_dir = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                            "out", "_test_drawing")
    os.makedirs(draw_dir, exist_ok=True)
    dxf_path = os.path.join(draw_dir, "sample.dxf")
    dxf_doc = ezdxf.new("R2010")
    dxf_msp = dxf_doc.modelspace()
    dxf_msp.add_line((0, 0), (100, 0))
    dxf_msp.add_circle((50, 30), 15)
    dxf_msp.add_text("Ø20 H7", dxfattribs={"height": 5}).set_placement((10, 40))
    dxf_doc.saveas(dxf_path)
    dxf_result = read_drawing(dxf_path, overlay=os.path.join(draw_dir, "sample.png"))
    check("DXF 经 ezdxf 解析并输出 overlay PNG",
          dxf_result.kind == "dxf"
          and dxf_result.to_dict()["summary"]["entities"] >= 3
          and os.path.exists(os.path.join(draw_dir, "sample.png")),
          str(dxf_result.to_dict()["summary"]))
    sample_dwg = os.environ.get("WBPDF_TEST_DWG", os.path.join(ROOT, "drawings", "JDA00000.DWG"))
    dwg_result = read_drawing(sample_dwg)
    check("DWG 明确不支持并给转换指引",
          dwg_result.unsupported and len(dwg_result.guidance) >= 2
          and any("dxf" in g.lower() for g in dwg_result.guidance),
          str(dwg_result.guidance[:1]))

    print("== 6. Acrobat 工作流与保真复核 ==")
    from wbpdf import doc as docops

    tmp = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "out", "_test_doc")
    os.makedirs(tmp, exist_ok=True)
    check("页号解析", docops.parse_pages("1,3-5", 5) == [0, 2, 3, 4], str(docops.parse_pages("1,3-5", 5)))

    ex = os.path.join(tmp, "ex.pdf")
    r = docops.extract_pages(PDF, "42,43", ex)
    v = docops.verify(PDF, ex, DICT, "42,43", "1,2")
    check("提取页后方正解码保真", v.ok and len(v.pairs) == 2,
          v.report().replace("\n", " | "))

    cp = os.path.join(tmp, "cp.pdf")
    docops.compress(ex, cp, level="strong")
    v2 = docops.verify(ex, cp, DICT)
    check("强压缩后仍保真", v2.ok, v2.report().replace("\n", " | "))

    rt = os.path.join(tmp, "rot.pdf")
    docops.arrange(ex, rt, rotate="1:90")
    v3 = docops.verify(ex, rt, DICT)
    drt = docops._open(rt)
    rot_ok = drt[0].rotation == 90
    drt.close()
    check("旋转后仍保真", v3.ok and rot_ok, v3.report().replace("\n", " | "))

    rd = os.path.join(tmp, "red.pdf")
    rr = docops.redact(ex, rd, "S30408", dict_path=DICT)
    d2 = pymupdf.open(rd)
    dec2 = GlyphDecoder(d2, gd)
    after_txt, _ = dec2.decode_page_text(0)
    d2.close()
    check("方正页按解码文字命中并涂黑", len(rr.hits) >= 1 and rr.residual == 0,
          f"hits={len(rr.hits)} residual={rr.residual}")
    check("涂黑后文字确已消失", "S30408" not in after_txt, "S30408 残留")

    enc = os.path.join(tmp, "enc.pdf")
    docops.protect(ex, enc, user_pw="u123", owner_pw="o123", allow="print,copy")
    raw = pymupdf.open(enc)
    enc_flag = raw.needs_pass != 0
    raw.close()
    dec = os.path.join(tmp, "dec.pdf")
    ur = docops.unprotect(enc, dec, password="u123")
    v4 = docops.verify(ex, dec, DICT)
    check("AES-256 加密并解密后保真", enc_flag and ur["was_encrypted"] and v4.ok,
          f"encrypted={enc_flag} roundtrip={v4.ok}")

    wm = os.path.join(tmp, "wm.pdf")
    docops.watermark(ex, wm, "内部资料")
    dw = pymupdf.open(wm)
    has_wm = "内部资料" in dw[0].get_text()
    dw.close()
    check("水印写入可读文本", has_wm, "get_text 未见水印")

    png = os.path.join(tmp, "p1.png")
    pr = docops.render(ex, png, page=1, dpi=72)
    check("渲染输出 PNG", os.path.exists(png) and os.path.getsize(png) > 1000 and pr["width"] > 0,
          f"{pr['width']}x{pr['height']}")

    mg = os.path.join(tmp, "mg.pdf")
    mr = docops.merge([ex, ex], mg)
    dm = pymupdf.open(mg)
    toc_len = len(dm.get_toc())
    dm.close()
    check("合并带书签", mr["pages"] == 4 and toc_len == 2, f"pages={mr['pages']} toc={toc_len}")

    print("== 7. 表单 / 数字签名 / PDF/A 预检 ==")
    import datetime
    import warnings

    warnings.filterwarnings("ignore")
    from wbpdf import advanced

    form_pdf = os.path.join(tmp, "form.pdf")
    fd = pymupdf.open()
    fp = fd.new_page()
    w1 = pymupdf.Widget()
    w1.field_name, w1.field_type, w1.field_value = "name", pymupdf.PDF_WIDGET_TYPE_TEXT, ""
    w1.rect, w1.field_label = pymupdf.Rect(50, 50, 200, 80), "姓名"
    fp.add_widget(w1)
    w2 = pymupdf.Widget()
    w2.field_name, w2.field_type, w2.field_value = "agree", pymupdf.PDF_WIDGET_TYPE_CHECKBOX, False
    w2.rect = pymupdf.Rect(50, 100, 70, 120)
    fp.add_widget(w2)
    fd.save(form_pdf)
    fd.close()

    fields = advanced.forms_list(form_pdf)
    check("表单字段列举", [(f["name"], f["type"]) for f in fields] == [("name", "text"), ("agree", "checkbox")],
          str([(f["name"], f["type"]) for f in fields]))

    filled = os.path.join(tmp, "form_filled.pdf")
    fr = advanced.fill_forms(form_pdf, filled, {"name": "李四", "agree": True})
    vals = {f["name"]: f["value"] for f in advanced.forms_list(filled)}
    check("表单填写生效", vals.get("name") == "李四" and vals.get("agree") == "Yes", str(vals))

    flat = os.path.join(tmp, "form_flat.pdf")
    advanced.fill_forms(form_pdf, flat, {"name": "李四", "agree": True}, flatten=True)
    check("表单固化后无字段", len(advanced.forms_list(flat)) == 0, "bake 后字段数")

    # 自签证书 + 签名 + 验签
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.hazmat.primitives.serialization import pkcs12
    from cryptography.x509.oid import NameOID

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    subj = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "wbpdf test signer")])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(subj).issuer_name(subj)
            .public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(now - datetime.timedelta(days=1))
            .not_valid_after(now + datetime.timedelta(days=365))
            .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
            .sign(key, hashes.SHA256()))
    p12_path = os.path.join(tmp, "signer.p12")
    with open(p12_path, "wb") as fh:
        fh.write(pkcs12.serialize_key_and_certificates(
            b"wbpdf", key, cert, None, serialization.BestAvailableEncryption(b"pass123")))

    signed = os.path.join(tmp, "signed.pdf")
    advanced.sign(filled, signed, p12_path, "pass123", field_name="Sig1", reason="测试")
    sigs = advanced.signatures(signed)
    check("数字签名并验签通过", len(sigs) == 1 and sigs[0]["intact"] and sigs[0]["valid"]
          and sigs[0]["signer"] == "wbpdf test signer",
          advanced.signatures_report(sigs))
    check("自签证书如实标为未受信任", sigs and sigs[0]["trusted"] is False, str(sigs[0].get("trusted")))

    pf = advanced.preflight(ex)
    check("PDF/A 结构预检有结果", len(pf.items) >= 6 and 0 <= pf.score <= 100,
          f"score={pf.score} ok={pf.ok}")
    pf_enc = advanced.preflight(enc, password="u123")
    enc_fail = [i for i in pf_enc.items if i.level == "fail" and i.name == "加密"]
    check("预检识别加密不合规", len(enc_fail) == 1 and not pf_enc.ok, str(pf_enc.score))

    print("== 7. 非 FZ 方正 CID ToUnicode 错乱检测 / 修复 ==")
    from wbpdf.cidfix import scan_doc, patch_pdf
    from wbpdf.glyph import GlyphDecoder as _GD

    PDF1174 = os.path.join(ROOT, "GB", "GBT 1174_2022_铸造轴承合金.pdf")
    DICT1174 = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                            "data", "glyph_dict_fz_1174.json")
    d1174 = pymupdf.open(PDF1174)
    sc = scan_doc(d1174)
    check("1174 CID ToUnicode 错乱检出且全部可修（同文档+目视表+槽位规则）",
          sc["summary"]["errors"] == 8 and sc["summary"]["fixable"] == 8
          and sc["summary"]["needs_font"] == 0
          and any(f["basefont"].startswith("E-HZ9") and f["code"] == 72
                  and f["fix"] == "Ｇ" for f in sc["findings"])
          and any(f["code"] == 6728 and f["fix"] == "*" and f["fix_source"] == "manual_outline_context"
                  for f in sc["findings"])
          and any(f["code"] == 394 and f["fix"] == "-" and f["fix_source"] == "manual_outline_context"
                  for f in sc["findings"])
          and any(f["code"] == 83 and f["fix"] == "Ｒ" and f["fix_source"] == "pku_ordering_rule"
                  for f in sc["findings"]),
          str(sc["summary"]))
    gd1174 = GlyphDictionary.from_file(DICT1174)
    dec1174 = _GD(d1174, gd1174)
    t2, _ = dec1174.decode_page_text(1)
    check("1174 解码第2页消除 犌犅犜 且含 ＧＢ／Ｔ",
          not any(c in t2 for c in "犌犅犜") and "ＧＢ／Ｔ" in t2, repr(t2[:24]))
    fk = fu = 0
    for i, pg in enumerate(d1174):
        if any("FzBookMaker" in (x[3] or "") for x in pg.get_fonts(full=True)):
            _, st = dec1174.decode_page_text(i)
            fk += st.known; fu += st.unknown
    check("修复后 FZ 页解码不回退（8097/0）", fk == 8097 and fu == 0, f"{fk}/{fu}")
    d1174.close()
    fixed_pdf = os.path.join(tmp, "cidfix_1174.pdf")
    patch_pdf(PDF1174, fixed_pdf)
    dfix = pymupdf.open(fixed_pdf)
    check("修复副本 ToUnicode 不再含 犌犅犜",
          not any(c in dfix[1].get_text("text") for c in "犌犅犜")
          and "ＧＢ／Ｔ" in dfix[1].get_text("text"))
    from wbpdf.cidfix import _pku_fullwidth, FOUNDER_CID_MANUAL_FIX
    check("PKUE1 槽位规则（CID 1–127 = 全角 ASCII，CID=ASCII+1）",
          _pku_fullwidth(66) == "Ａ" and _pku_fullwidth(73) == "Ｈ"
          and _pku_fullwidth(125) == "｜" and _pku_fullwidth(200) is None)
    check("目视确认表 7 条固化（- / ｜ / ϕ / ‴ / │ / ─ / *）",
          len(FOUNDER_CID_MANUAL_FIX) == 7
          and FOUNDER_CID_MANUAL_FIX[("PKUF1", 427)] == "ϕ"
          and FOUNDER_CID_MANUAL_FIX[("PKUF1", 653)] == "‴"
          and FOUNDER_CID_MANUAL_FIX[("PKUO1", 6218)] == "│"
          and FOUNDER_CID_MANUAL_FIX[("PKUO1", 6219)] == "─")
    dfix.close()

    print("== 8. 字典台账与保守自动匹配（v1.7.0 任务 A）==")
    from wbpdf import dictdb
    DATA_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data")
    GB = os.path.join(ROOT, "GB")
    P1174 = os.path.join(GB, "GBT 1174_2022_铸造轴承合金.pdf")
    P1175 = os.path.join(GB, "GBT 1175_2018_铸造锌合金.pdf")
    P1176 = os.path.join(GB, "GBT 1176_2013_铸造铜及铜合金.pdf")
    reg_test = os.path.join(tmp, "dict_registry_test.json")
    reg = dictdb.build_registry(out_path=reg_test)
    check("台账扫描到 69 份字典", reg["count"] == 69, str(reg["count"]))
    e1174 = reg["dictionaries"]["glyph_dict_fz_1174"]
    import hashlib as _hl
    real_sha = _hl.sha256(open(os.path.join(DATA_DIR, "glyph_dict_fz_1174.json"), "rb").read()).hexdigest()
    check("台账 sha256 可复算一致", e1174["sha256"] == real_sha)
    check("台账标准号从文件名推断", e1174["source_standard"] == "GB/T 1174")
    check("来源PDF路径默认待补", e1174["source_pdf_path"] == "待补")
    check("维护人默认待人工核对", e1174["maintainer"] == "待人工核对")
    info = dictdb.dict_info("glyph_dict_fz_1175", reg)
    check("dict_info 数字模式=无", info["digit_mode"] == "无")
    idx, _sets = dictdb.index_hashes(reg)
    check("哈希倒排索引非空", len(idx) > 5000, f"{len(idx)} 哈希")
    # 正例：三本样张全本 + 页范围均选中对应字典
    for name, pdf, pages, expect in [
        ("1174全本", P1174, None, "glyph_dict_fz_1174"),
        ("1175全本", P1175, None, "glyph_dict_fz_1175"),
        ("1176全本", P1176, None, "glyph_dict_fz_1176"),
        ("1174p10-12", P1174, "10-12", "glyph_dict_fz_1174"),
        ("1175p5", P1175, "5", "glyph_dict_fz_1175"),
        ("1176p5-7", P1176, "5-7", "glyph_dict_fz_1176"),
    ]:
        r = dictdb.match_pdf(pdf, pages=pages, registry=reg)
        check(f"auto匹配 {name}", r["accepted"] and r["selected"] == expect,
              f"选中={r['selected']} margin={r['flags'].get('margin')}")
    # 反例：纯文本页与不存在字典场景均非零退出
    r_txt = dictdb.match_pdf(
        os.path.join(ROOT, "ASME", "ASM Handbook V- 2 Properties and Selection.. Nonferrous Alloys and Special-Purpose Materials.pdf"),
        pages="10-12", registry=reg)
    check("非FZ页拒绝自动采纳", not r_txt["accepted"] and bool(r_txt["reasons"]))
    r_small = dictdb.match_pdf(P1176, pages="1", registry=reg,
                               thresholds={"min_overlap": 99999})
    check("阈值不满足时拒绝", not r_small["accepted"])

    print(f"\n结果：{passed} 通过 / {failed} 失败")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
