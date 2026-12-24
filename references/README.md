# wbpdf —— WorkBuddy 自建 PDF 读写编辑工具箱

把此前分析的「七份资料 + 方正说明书 + 字形解码核对指南」落成一套可运行工具，专治
国标/工程标准里**显示正常、复制乱码**的方正书版矢量 PDF，并扩展到全文检索、逐行溯源审计与工程图纸读取。核心原则：**数值原样保真，不靠 OCR 猜数**。

## 设计：三分支判型分流

| 判型 | 特征 | 读取策略 |
|---|---|---|
| `fzbookmaker-glyph` | 字体含 FzBookMaker + CFF 子集 + Custom 编码 + 无 ToUnicode（四条同时满足） | 字形轮廓哈希字典解码；禁用 OCR |
| `text` | 常规文本层 | 直接抽取，零 OCR |
| `scanned` | 扫描/图片版 | 预留 OCR 接口（Indra / PP-OCRv6 / PaddleOCR-VL） |

判型器位于 `wbpdf/classify.py`，四特征逐项给出证据，缺一即退回常规抽取。

## 核心机制（字形轮廓解码）

1. 方正书版把数字/拉丁存入符号库，字形名 `G21/G22` 无语义、按页随机切子集 → 逐页密码不通用。
2. 唯一稳定锚点：**同一字符的矢量轮廓全篇相同** → 用轮廓哈希作键建全篇字典。
3. 字典一次认读固化（键与页码/字体名/字符码无关），同族 PDF 直接复用；数字 0–9 须全覆盖才算合格。
4. 落格以矢量表格线定行列，字符按中心点落格，纵向合并格只在中心行出现，不推断不复制。
5. 与库内数据按**值序列多重集**比对，暴露重复值漏录、末尾截断、行序差异三类隐蔽错误。

## 安装

```bash
python -m pip install pymupdf pdfplumber fonttools pillow reportlab ezdxf
# 可选：pdf-inspector 交叉预筛（未安装不影响核心功能）
python -m pip install pdf-inspector
# 可选：英文标准检索链 rag（需 Python 3.11+ 与 Java 11+；未安装不影响其余子命令）
python -m pip install -U opendataloader-pdf
python -m pip install -U "opendataloader-pdf[hybrid]"   # 仅局部 Hybrid 需要
# 可选：本机 The-Bubbler（GPLv3+）用于图纸 OCR/气泡识别，不打包进主技能
# 用环境变量 WBPDF_BUBBLER_PATH 指定 The-Bubbler 目录
# 可选：DWG 无头轨的外部转换器 ODA File Converter / LibreDWG dwg2dxf（外部进程调用）
```

## 可选层：pdf-inspector 交叉预筛

`wbpdf/inspector.py` 把 firecrawl 的 pdf-inspector 作为**可选前置预筛**接入，定位是补充而非替换：

- **它擅长**：10-50ms 快速判 text_based / scanned / image_based / mixed，给置信度与 `pages_needing_ocr`；对扫描件分区有参考价值。
- **它的盲区**：只看有无文本操作符 Tj/TJ，**不检查 ToUnicode 映射**。实测 GB/T 150.2-2024（方正书版、无 ToUnicode）被它误判为 `text_based(0.88)`，抽取结果是逐字符拆开、插换行的文本（`I \nC \nS \n2 \n3...`），表格版面丢失。
- **因此规则**：当它判 `text_based` 而 wbpdf 判 `fzbookmaker-glyph` 时，**以 wbpdf 四特征为准**，inspector 的分歧被明确标注，不覆盖核心判型；数值表录入仍只走字形字典 + 落格 + 多重集比对。

```bash
python -m wbpdf.cli inspect "GBT 150.2_2024.pdf" [--deep]
python -m wbpdf.cli route "GBT 150.2_2024.pdf" --json route.json   # 逐页路由：四特征 + 编码/OCR 原因
```

## 检索链（v2.0）：英文标准 RAG 旁路与用途门禁

```bash
python -m wbpdf.cli rag-doctor                       # 体检 Python/OpenDataLoader/Java/Hybrid
python -m wbpdf.cli rag "ASME BPVC VIII.1.pdf" --format markdown,json --out out.md --json out.json
python -m wbpdf.cli rag "EN 13445-3.pdf" --sanitize --out out.md
python -m wbpdf.cli rag "ASM Vol.01.pdf" --hybrid --pages 42-45 --ocr-lang en --out out.md --json out.json
```

- 产出统一带 `numeric_trust: false`、`source_chain: "rag"`、`engine`（JSON 顶层与元素级、Markdown 头、旁路 meta）。
- `compare` / `audit` 命中该标记即拒绝并**退出码 3**；检索链产出不得作为数值录入依据。
- `--hybrid` 必须显式 `--pages` 或 `--picture-area-threshold`；`--max-file-size` 默认 1024 MB。
- Java 可用 `WBPDF_JAVA` 指定可执行文件（自动前置到 PATH）；`--picture-area-threshold` / `--ocr-lang` 由 `HybridServer` 启动参数承载，需装 `opendataloader-pdf[hybrid]`（docling/uvicorn/fastapi），缺依赖时退出码 2 并给指引。
- 依赖缺失时 `rag` 退出码 2 并打印体检指引；其余子命令不受影响。

## 命令速查

```bash
# 1) 判型（先看这份 PDF 该走哪条路）——整本单标签
python -m wbpdf.cli classify "GBT 150.2_2024.pdf"

# 1b) 逐页判型（混合型 PDF：图片页 + 方正字形页 + 文本层页共存）
python -m wbpdf.cli pageclass "GBT 20878_2024.pdf" --json out/pageclass.json
# 输出页型分布与页码清单；整本 classify() 会把混合型强加为单一标签，
# pageclass 对每页独立判定，是混合型文件的正确入口。

# 2) 校验字形字典（数字 0-9 必须全覆盖）
python -m wbpdf.cli dict-check data/glyph_dict_fzbookmaker.json

# 3) 从样本页生成待认读字典骨架（认读后填入字符字段）
python -m wbpdf.cli build-dict "GBT 150.2_2024.pdf" --start 31 --end 57 --out skeleton.json

# 4) 统一读取（自动分流）+ 导出 Markdown / JSON
python -m wbpdf.cli read "GBT 150.2_2024.pdf" \
  --dict data/glyph_dict_fzbookmaker.json --pages 42 43 --tables \
  --out out.md --json out.json

# 5) 单页表格落格解码
python -m wbpdf.cli table "GBT 150.2_2024.pdf" \
  --dict data/glyph_dict_fzbookmaker.json --page 42 --block 0 --csv t.csv

# 6) 值序列多重集比对，并登记差异 E-xx
python -m wbpdf.cli compare --src page.csv --tgt db.csv --skip 4 --header --log diffs.csv

# 7) 全文导出 / 检索（页码范围 + JSON + 正则）
python -m wbpdf.cli dump "文件.pdf" --pages 600-700 --json --out dump.json
python -m wbpdf.cli find "文件.pdf" "Poisson's ratio" --pages 600-700 -C 2 --json

# 8) CSV 逐行溯源审计（页码列 / 复合键列 / 值列）
python -m wbpdf.cli audit "GB.pdf" "库.csv" --page-col 力学出处 \
  --key-col 牌号 --key-col 工艺状态 --key-col 规格 --value-col Rm_min \
  --dict data/glyph_dict_fz_1173.json --json audit.json

# 9) 工程图纸读取（PDF/图片/DXF 块递归/paperspace；DWG 自动转换或给指引；含 numeric_gate）
python -m wbpdf.cli drawing "图纸.pdf" --pages 1 --json d.json --overlay d.png
python -m wbpdf.cli drawing "零件.dxf" --json dxf.json --overlay dxf.png
python -m wbpdf.cli drawing "零件.dwg" --json dwg.json

# 10) 字典台账与保守自动匹配（v1.7.0）：70 份标准字典，不再靠文件名猜
python -m wbpdf.cli dict list [--json out.json] [--refresh]
python -m wbpdf.cli dict info glyph_dict_fz_1174
python -m wbpdf.cli dict index [--out data/dict_hash_index.json.gz]
python -m wbpdf.cli dict match "文件.pdf" [--pages 10-12] [--json report.json]
# 五个命令支持 --dict auto：table / read / dump / find / audit
python -m wbpdf.cli table "文件.pdf" --dict auto --page 12 --csv t.csv
```

**`--dict auto` 说明**：依据 FZ 页 CFF 轮廓哈希重叠做保守匹配，仅在唯一高置信时采纳
（overlap≥30、observed_coverage≥0.95、margin≥0.05、目标为 FZ 页），否则退出码 2 并输出
top5 候选与未采纳原因；低置信绝不静默采用，可从候选复制显式 `--dict <路径>`。
显式 `--dict <路径>` 行为完全不变。台账 `data/dict_registry.json` 为派生文件，
来源 PDF 路径标"待补"、维护人标"待人工核对"，不修改 70 份源字典，全程不联网。
`dict match` 不采纳时返回码 2。阈值 margin 由初值 0.10 经样张校准为 0.05
（1175 p5 正确字典 margin=0.0534，照搬 0.10 会误拒）。任务 B（ASM 101 值审计）暂缓。

## 作为库调用（便于接入 Skills / MCP）

```python
from wbpdf import classify, read_pdf, GlyphDictionary, multiset_compare

report = read_pdf(pdf, glyph_dict_path="data/glyph_dict_fzbookmaker.json", with_tables=True)
print(report.kind, report.pages_read)
```

各核心函数均带类型标注与 docstring，可被 Skill 或 MCP Server 直接封装。

## 复核规范（硬约束）

- 改动前对 CSV 备份（`.bak_<tag>`），由 `safe_write_csv` 自动完成；
- 差异登记编号 E-xx，写清原页值/库内值/证据/处置/状态（`append_diff_log`）；
- **只按标准给的数据收录，不做推断**；存疑列入核对表提疑，不改库。

## 目录

- `wbpdf/classify.py` 判型分流（整本单标签）
- `wbpdf/pageclass.py` 逐页判型（混合型 PDF 页级分流）
- `wbpdf/glyph.py` 字形轮廓解码引擎（字典/解码器/聚类）
- `wbpdf/dictdb.py` 字典台账与保守自动匹配（v1.7.0 任务 A：registry / hash index / match）
- `wbpdf/inspector.py` pdf-inspector 可选桥接：判型交叉验证 / 编码问题（cmap_gaps）/ 逐页 OCR 路由（v2.0）
- `wbpdf/rag.py` 英文标准检索链与用途门禁（v2.0：OpenDataLoader 旁路 / sanitize / gate）
- `wbpdf/table.py` 表格落格、几何切格、文本流降级与诊断
- `wbpdf/compare.py` 多重集比对
- `wbpdf/fulltext.py` 全文导出与检索
- `wbpdf/audit.py` CSV 逐行溯源审计
- `wbpdf/drawing.py` 工程图纸读取（PDF/图片/DXF 块递归/DWG 无头转换/数值门禁；v2.0）
- `wbpdf/readwrite.py` 读写编辑工作流与安全写回
- `wbpdf/cli.py` 命令行入口
- `data/glyph_dict_fzbookmaker.json` 已固化的 21 字形字典（来自 GB/T 150.2-2024 认读）
- `data/glyph_dict_*.json` 实测 70 份标准专用字形字典（台账见 `data/dict_registry.json`）
- `tests/` 自动化测试

## 路径说明

安装位置以实际目录为准。
工具代码、字形字典、测试与台账均随技能自包含于 `scripts/` 下。
