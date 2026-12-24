# -*- coding: utf-8 -*-
"""只读探测 PDF 的页级特征，找出混合型（方正字形页 / 图片页 / 文本层页共存）。

不改动源文件。输出每页：文本字符数、是否含 FzBookMaker、是否无 ToUnicode、
图片覆盖面积占比。用于验证 wbpdf 的逐页分流必要性。
"""
import sys
import pymupdf

FZ_MARK = "FzBookMaker"


def probe_page(doc, pno):
    pg = doc[pno]
    try:
        text = pg.get_text("text").strip()
    except Exception:
        text = ""
    nchar = len(text)

    fz = False
    no_tounicode = False
    try:
        fonts = pg.get_fonts(full=True)
    except Exception:
        fonts = []
    for f in fonts:
        xref, basefont = f[0], f[3] or ""
        if FZ_MARK not in basefont:
            continue
        fz = True
        try:
            tu = doc.xref_get_key(xref, "ToUnicode")
            if not tu or tu[0] == "null":
                no_tounicode = True
        except Exception:
            pass

    # 图片覆盖占比：图片矩形面积 / 页面面积
    img_ratio = 0.0
    try:
        page_area = abs(pg.rect.width * pg.rect.height)
        if page_area > 0:
            cover = 0.0
            for im in pg.get_image_info(xrefs=False):
                bb = im.get("bbox")
                if bb:
                    cover += abs((bb[2] - bb[0]) * (bb[3] - bb[1]))
            img_ratio = min(1.0, cover / page_area)
    except Exception:
        pass

    if fz and no_tounicode:
        kind = "FZ"
    elif nchar < 40:
        kind = "IMAGE"
    else:
        kind = "TEXT"
    return kind, nchar, fz, no_tounicode, round(img_ratio, 2)


def main(path, sample=None):
    doc = pymupdf.open(path)
    n = doc.page_count
    idxs = list(range(n)) if sample is None else [min(i, n - 1) for i in sample]
    rows = [probe_page(doc, i) for i in idxs]
    doc.close()

    from collections import Counter
    kinds = Counter(r[0] for r in rows)
    print(f"FILE: {path}")
    print(f"PAGES: {n}  SAMPLED: {len(rows)}")
    print(f"KINDS: {dict(kinds)}")
    print(f"FZ pages: {sum(1 for r in rows if r[2])}  no-ToUnicode: {sum(1 for r in rows if r[3])}")
    print(f"IMAGE-heavy(>0.5): {sum(1 for r in rows if r[4] > 0.5)}")
    print("SAMPLE rows (page1based, kind, chars, fz, noTU, imgRatio):")
    for i, r in zip(idxs, rows[:25]):
        print(f"  p{i+1}: {r[0]:5s} {r[1]:5d} fz={int(r[2])} noTU={int(r[3])} img={r[4]}")


if __name__ == "__main__":
    main(sys.argv[1])
