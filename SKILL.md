---
name: wbpdf-toolkit
description: "读取、提取、编辑 PDF 与工程图纸的自建工具箱：国标 / 方正书版难读 PDF 走字形保真链，英文标准走 OpenDataLoader 检索旁路，工程图纸覆盖 PDF/图片/DXF 与 DWG 无头转换。当需要准确提取文字与表格、全文检索、按页溯源审计、核对差异、英文标准检索/问答、或读取工程图纸标注时使用。覆盖三分支判型、逐页路由、方正字形解码、表格落格与诊断降级、全文导出/检索、CSV 逐行审计、DXF 块递归与数值门禁、DWG 转换旁路；用途门禁保证检索链产出 numeric_trust=false 不可入库。"
description_zh: "PDF/图纸读取提取工具箱：国标与方正书版难读 PDF 判型分流、字形解码、表格落格、全文检索、溯源审计；英文标准检索旁路（numeric_trust=false）；DXF 块递归与 DWG 无头转换。"
description_en: "Self-built PDF/drawing toolkit: type routing, glyph decoding, table digitization, full-text search, row-level audit, English-standard retrieval bypass (numeric_trust=false), DXF block recursion and DWG headless conversion."
display_name: PDF 全谱系处理工具箱
display_name_en: wbpdf Toolkit
agent_created: true
version: 2.0.0
author: WorkBuddy
category: documents
allowed-tools: "Read, Write, Edit, Bash, Glob, Grep"
---

# PDF 读取提取工具箱（wbpdf）

一个自包含的 PDF 处理工具箱，把"判型 → 分流 → 提取 → 核对 → 写回"固化成可复用命令。**核心使命：数值原样保真，不靠 OCR 猜数。** 国标 / 工程标准里的温度、应力、化学成分等数值错一位就是错误数据，任何"看起来像"的推断都禁止。

**v2.0 总原则：功能集中，流程分流，门禁隔离。** 检索用途（英文标准 RAG/问答/引用）与数值入库用途严格分流：检索链（`rag`）产出统一带 `numeric_trust: false`，数值入库命令（`compare` / `audit`）见到该标记即拒绝（退出码 3）。

## 何时使用

- 从 PDF 提取文字或表格（含普通 PDF、扫描件、国标 / 工程标准）。
- 处理"页面显示正常、复制出来乱码"的方正书版 PDF。
- 混合型 PDF（部分页方正字形、部分页图片、部分页文本层）。
- 逐页路由：合并 wbpdf 四特征判型与 pdf-inspector 的编码问题/OCR 原因，给出每页唯一分流决策（`route`）。
- 英文标准检索 / 问答 / 引用：用 `rag` 旁路抽 Markdown/JSON（`numeric_trust: false`，禁止入库）。
- 表格数字化：表头 / 表注 / 合并单元格 / 跨页续表。
- 核对提取值与库内数据差异、安全写回编辑 CSV；按页码/键列/值列从原页逐行审计 CSV。
- 全文导出与检索：按页范围导出可读文本，用字面量或正则查找片段并返回页码/行号/上下文。
- 工程图纸读取：PDF 图纸页/图片、DXF（含块递归与 paperspace）、DWG（本机有 ODA/dwg2dxf 自动转换，否则给指引）；输出结构化标注 JSON 与 overlay PNG。
- 像 Acrobat 一样处理文档：合并 / 拆分 / 提取页 / 旋转删页 / 插空白页 / AES-256 加密 / 涂黑 / 水印 / 书签 / 渲染预览；并能在方正页按解码后的文字搜索涂黑。
- **页面操作后保真复核**（`verify`）：证明合并/拆分/压缩/加密没有改坏方正页解码结果——材质数据入库前的最后一道闸。

## 工具位置与运行方式（重要）

工具代码、字形字典、测试全部随本技能自包含，位于**本技能目录下的 `scripts/`**。所有命令先 `cd` 到该目录再执行：

```
SCRIPT_DIR = <本技能目录>/scripts
默认路径：~/.workbuddy-ai/skills/wbpdf-toolkit/scripts（以实际安装位置为准）
默认字形字典：scripts/data/glyph_dict_fzbookmaker.json（相对 scripts/）
```

```bash
cd "<技能目录>/scripts"
python -m wbpdf.cli <子命令> ...
```

依赖：`pymupdf pdfplumber fonttools pillow reportlab`；可选 `pdf-inspector`（编码缺口检测）、`pyhanko`（数字签名，MIT）、`ezdxf`（DXF 读取，MIT）、`opendataloader-pdf`（检索链，需 Java 11+）。图片页 OCR 需独立环境，用环境变量 `WBPDF_OCR_PY` 指向已装 `rapidocr_onnxruntime` + `pypdfium2` 的 Python，仅 `--do-ocr` 时用到。工程图纸标注识别可选 The-Bubbler（GPLv3+，用 `WBPDF_BUBBLER_PATH` 指定目录，仅在运行时导入，不复制源码）；缺失时自动降级为低置信度文本层解析。

详细的完整原理与全部实验教训见 `references/PDF处理提示词.md`；命令与模块说明见 `references/README.md`。仅在需要处理深层细节时加载这两份参考。

## 核心工作流

### 第 1 步：判型（所有工作的入口）

PDF 分三种，判错型后面全错。**先判型，再分流。**

| 类型 | 识别特征 | 策略 |
|---|---|---|
| `fzbookmaker-glyph`（方正字形型） | 字体名含 `FzBookMaker` + Type1/CFF 子集 + Encoding Custom（含 `/Differences`）+ **无 ToUnicode**（四条同时满足） | 字形轮廓哈希字典解码；**禁用 OCR** |
| `text`（文本层型） | 常规文本层、复制正常 | 直接抽取，零 OCR |
| `scanned`（扫描 / 图片型） | 无文本层，整页图像 | OCR（数值须回原页核对） |

```bash
python -m wbpdf.cli classify "文件.pdf"                       # 整本判型（单一类型）
python -m wbpdf.cli pageclass "文件.pdf" --json out/pc.json   # 逐页判型（混合型必用）
python -m wbpdf.cli inspect "文件.pdf" [--deep]               # 可选：pdf-inspector 交叉验证 + 编码问题/OCR 原因
python -m wbpdf.cli route "文件.pdf" --json out/route.json    # 逐页路由：四特征 + inspector 编码/OCR 原因 → 每页唯一决策
```

**混合型 PDF 必须用 `pageclass`。** 实测 GB/T 20878-2024 是 51 方正页 + 10 文本页 + 6 图片页，`classify` 会把整本强判为方正型导致大量页走错分支。`pageclass` 逐页打标签是唯一正确入口。

**判型冲突规则**：`pdf-inspector` 只看有无文本操作符（Tj/TJ），不检查 ToUnicode，会把方正 PDF 误判为 `text_based`；与 wbpdf 四特征冲突时，**以 wbpdf 四特征为准**，它的分歧只作标注。

**逐页路由（v2.0）**：`route` 合并 wbpdf 逐页判型与 pdf-inspector 的 `pages_needing_ocr` / `ocr_reasons_by_page`（如 `suspected_garbled_text`）与 `has_encoding_issues` / `cmap_gaps`：
- 方正页 → 永远 `glyph-decode`（即使 inspector 报 OCR 需求，也禁止 OCR 猜数）；
- 扫描页 → `ocr`；
- 文本页被 inspector 报乱码/编码问题 → `ocr`（直接抽取不可信）；
- 其余 → `text`。
`extract --route` 按该计划覆盖页型；`--deep` 输出字体级编码问题明细。实测 GB/T 150.2：方正页 p42 被 inspector 报 `suspected_garbled_text` 仍走字形解码，文本页 p72 因乱码改走 OCR。

### 第 2 步：按分支提取

```bash
# 通用提取（日常主入口）：逐页分流，文本页抽字+表格，方正页解码落格，图片页按需 OCR
python -m wbpdf.cli extract "文件.pdf" --dict data/glyph_dict_fzbookmaker.json \
  --md out.md --json out.json --tables-csv tables.csv [--do-ocr]

# 方正页专项读取
python -m wbpdf.cli read "文件.pdf" --dict data/glyph_dict_fzbookmaker.json \
  --pages 42 43 --tables --out out.md --json out.json

# 校验字典：数字 0-9 必须全 25 页命中
python -m wbpdf.cli dict-check data/glyph_dict_fzbookmaker.json
```

**方正字形解码机理**：方正书版把数字 / 拉丁存入符号库，字形名 `G21/G22` 无语义、按页随机切分子集——逐页密码不通用。唯一稳定锚点是同一字符的矢量轮廓全篇相同，故用轮廓哈希作键建全篇字典，一次认读固化、同族复用。哈希算法：fontTools 解析 CFF → RecordingPen 取轮廓 → 曲线按 steps=10 展平为点列 → 坐标取两位小数 → repr 后 md5 前 10 位。默认字典来自 GB/T 150.2-2024 认读固化（21 字形、数字全 25 页命中）；换族标准需重新认读固化。

```bash
# 无字典时：从样本页生成待认读骨架（人工填字符后固化）
python -m wbpdf.cli build-dict "文件.pdf" --start 31 --end 57 --out skeleton.json
```

**字典台账与自动匹配（v1.7.0，任务 A）**：库内现有 **70 份**标准专用字典，不再靠文件名猜用哪份。`dict` 子命令登记台账并做**保守自动匹配**——只在唯一高置信时采纳，否则非零退出并列候选，绝不静默采用低置信字典。

```bash
python -m wbpdf.cli dict list [--json out.json] [--refresh]   # 列出 70 份字典台账
python -m wbpdf.cli dict info glyph_dict_fz_1174              # 查单份：sha256/标准号/数字模式/页数声明/维护状态
python -m wbpdf.cli dict index [--out data/dict_hash_index.json.gz]  # 哈希倒排索引（可选）
python -m wbpdf.cli dict match "文件.pdf" [--pages 10-12] [--json report.json]  # 匹配；不采纳返回码 2

# 五个命令支持 --dict auto（显式 --dict <路径> 行为不变）
python -m wbpdf.cli table "文件.pdf" --dict auto --page 12 ...
python -m wbpdf.cli read "文件.pdf" --dict auto ...
python -m wbpdf.cli dump "文件.pdf" --dict auto ...
python -m wbpdf.cli find "文件.pdf" "关键词" --dict auto ...
python -m wbpdf.cli audit "文件.pdf" "库.csv" --dict auto ...   # 关键列/值列参数照旧
```

台账 `scripts/data/dict_registry.json` 为旁路派生文件，含 sha256 + mtime + 标准号 + 字符/哈希数 + 数字模式；来源 PDF 路径无用户映射时写"待补"，维护人/复核人写"待人工核对"，不臆造、不修改 70 份源字典。

**匹配判据与保守阈值**（依据 CFF 轮廓哈希重叠，样张校准值）：从 FZ 页抽观测哈希集合 `O`，对每份字典算 `overlap=|O∩D|`、`observed_coverage=|O∩D|/|O|`、`dict_coverage=|O∩D|/|D|`、`margin=top1.obs_cov−top2.obs_cov`。自动采纳须**同时**满足 `overlap≥30`、`observed_coverage≥0.95`、`margin≥0.05`，且目标页确为 FZ 字形页。校准说明：plan 建议 margin 初值 0.10，实测 1175 p5 正确字典 obs_cov=1.0、次优 0.9466（margin=0.0534），照搬 0.10 会误拒正确字典，故下调至 0.05；正确字典在 1174/1175/1176 全本与页范围共 6 组样张 obs_cov 恒为 1.0。非 FZ 页、小字形页、跨标准共享轮廓疑似的，均非零退出并列 top5 候选与原因，用户可从候选复制显式 `--dict`。`dict list/info/match` 全程不联网。

**铁律：OCR 转录的数值不可作为录入依据。** 必须回看官方原页，或标记 `numeric_trust: false`。

### 第 3 步：表格难点处理

| 难点 | 处理方式 | 状态 |
|---|---|---|
| 表头 / 表注 | `TableGrid` 的 `caption` / `notes` 从 bbox 上下方词块捕获 | **文本页 + 方正页均已实现**：方正页用 `GlyphDecoder.decode_page_words()` 保留字形 bbox（rawdict char 本就带坐标），复用同一套几何上下文捕获。表题依赖实际版面，若表题不在表格上方独立行则可能捕获到页眉 |
| 合并单元格 / 留空 | 文本页用 `extract_table_native()`（PyMuPDF Table，按格 bbox 几何精确展开：合并格值重复写到跨到的每行/每列，`fill_merged=True`），修复 pdfplumber 复杂合并格粘连误读；留空另用 `merged_blank` 统计；建库用 `material_rows(identity_cols)` 让标识列继承、数值列留空 | 已实现 |
| **横杠 / 空值语义** | `cell_kind()` 把每格分为 `value / dash / unknown / blank`；JSON 输出 `dash_cells`、`unknown_cells`、`special_cells`（带 r/c 坐标） | 已实现，见下 |
| 跨页表格 | `link_continued_tables()` 表头重合度 ≥60% 标记续表，只标记不强并 | 已实现 |
| 多表 / 表题错位 | 表题按 bbox 就近归属 | 文本页已实现 |

```bash
python -m wbpdf.cli table "文件.pdf" --dict data/glyph_dict_fzbookmaker.json \
  --page 42 --block 0 --csv t.csv

# 诊断 / 降级重建 / 合并格展开（方正页表格落格失败时按顺序试）
python -m wbpdf.cli table "文件.pdf" --dict data/glyph_dict_fz_1174.json \
  --page 12 --mode geometry --fill-merged --debug --json t.json
python -m wbpdf.cli table "文件.pdf" --dict data/glyph_dict_fz_1175.json \
  --page 5 --mode textflow --debug
```

`table` 的 `--debug` 输出横线/竖线、列几何 x 区间、行带 y 区间、合并格分布、字形捕获率、整表/各列置信度与未成表原因；`--mode auto|geometry|textflow` 分别是几何优先+降级、强制几何切格、强制文本流聚类。0 表、未成表、低置信度伪表、多表未指定 `--block` 均返回非零退出码并给出原因。实测 1174 p10–p12、1175 p5、1527 p4、1176 p5–p7 均可落格。

**建材质库 / 数值库时的空值规则（务必区分三类"空"）**：

| 格内容 | 语义 | 建库处理 |
|---|---|---|
| `—` / `-` / `/-` / `//` | 标准印出来的，表示"无规定 / 不适用" | **保留**，存为 `—` 或 `NULL`+状态列"不适用"；**绝不可当 0 或空串** |
| 真留空 `""` | 合并单元格延续或原本未印 | 保留为空，不推断填充；合并表头行一般不入库 |
| `?` | 字形未解码 | **不可当空**；以 `?` 原样保留，回看原页认读后再入库 |

实测 GB/T 699-2015 表2（力学性能，PDF 第 7 页）：31×13 格，提取出 55 个 `—`、20 个合并表头空格、0 个未解码格；08 钢行 `930 / — / — / 325 / 195 / 33 / 60 / — / 131 / —` 原样保真。`norm()` 早期会删 `?`（把 `GB?T` 变成 `GBT`），已修复。

**建库时合并格与真空格处理相反**——用 `TableGrid.material_rows(identity_cols, header_rows)`：
- 标识列（牌号、统一数字代号、标准、厚度档）跨行合并的下半格 → **向下继承父格值**，否则行残缺；
- 数值列（各温度下的应力/化学成分）的空格是"标准未给值" → **保持空，不继承、不填 0**；
- `—` 原样保留，既不继承也不当空。

```python
rows = t.material_rows(identity_cols=[0, 1, 2], header_rows=2)  # 前2行多级表头跳过
```
覆盖实例：GB/T 4732.2 表B.6（代号/标准跨行合并 + 高温列真空）、GB/T 700 表1/表2（牌号跨行 + 厚度档跨列 + `—` + 真空）、GB/T 150.2 表C.1（温度段真空）、GB/T 1173 表3 / 1176 表3 / 3880.2 表1（复杂合并格按行分行，已产出 294 行示例数据）。

**折线图不是表格**：如 GB/T 700 附录A 图A.1（冲击吸收功-试样宽度折线），`find_tables` 无表格线可依，工具不提取其数值。此类只能标注"图形页"，人工读点或另行数字化，禁止当作表格值录入。

**警示：表格落格的行列索引是实测校准过的，禁止凭坐标直觉改动。** 曾按"xs 列边界 / ys 行边界"的直觉改索引，实测输出变成大量空列和重复值，已回退。

### 第 4 步：核对差异与安全写回

- 值序列**多重集比对**：不按行号对齐，比对值的多重集，能暴露重复值漏录、末尾截断、行序差异。返回码 2 = 有差异（预期信号，非错误）。
- 写回前自动备份 CSV（`.bak_<tag>`）；差异登记编号 `E-xx`（原页值 / 库内值 / 证据 / 处置 / 状态）。
- 只按标准给的数据收录，不推断；存疑列入核对表提疑，不改库。

```bash
python -m wbpdf.cli compare --src page.csv --tgt db.csv --skip 4 --header --log diffs.csv
```

### 第 5 步：全文导出、检索与溯源审计

```bash
# 全文导出：文本页直抽，方正页须给 --dict，未 OCR 的图片页显式标注
python -m wbpdf.cli dump "文件.pdf" --pages 600-700 --json --out dump.json

# 全文检索：页码、行号、上下文片段；默认忽略大小写并归一弯引号/全角/跨行空白
python -m wbpdf.cli find "ASM Handbook Vol2.pdf" "Poisson's ratio" --pages 600-700 -C 2 --json
python -m wbpdf.cli find "文件.pdf" "Poisson.s\s+ratio" --regex --pages 600-700

# CSV 逐行溯源审计：从原页重抽表格，按页码/键列/值列严格匹配
python -m wbpdf.cli audit "GB.pdf" "库.csv" \
  --page-col 力学出处 --key-col 牌号 --key-col 工艺状态 --key-col 规格 \
  --value-col Rm_min --dict data/glyph_dict_fz_1173.json --json audit.json
```

`find` 无命中返回 1；`audit` 有未命中返回 1。`audit` 的页码列支持 `PDF p.13` 或纯数字；值比较允许全/半角、尾注 `*` 和数值区间端点（如 CSV 下限 `55` 对原页 `55~95`），不匹配的键或值会输出候选行供漏收排查。实测示例库 294/294 命中，人为改错 1 值能报未命中。

### 第 6 步：工程图纸读取

```bash
# PDF 图纸页 / 图片：The-Bubbler 不可用时自动降级为低置信度文本层解析
python -m wbpdf.cli drawing "图纸.pdf" --pages 1 --dpi 200 \
  --json drawing.json --overlay drawing.png

# DXF：ezdxf 解析（含 INSERT 块递归展开、ATTRIB、LWPOLYLINE/POLYLINE/SPLINE/ELLIPSE/POINT、
#      paperspace 布局页）并输出 overlay；--pages 1=modelspace，2..=paperspace
python -m wbpdf.cli drawing "零件.dxf" --json dxf.json --overlay dxf.png

# DWG：本机有 ODA File Converter / LibreDWG dwg2dxf 时自动转 DXF 再解析；
#      没有则返回明确不支持 + 转换指引（--no-convert 可禁用自动转换）
python -m wbpdf.cli drawing "零件.dwg" --json dwg.json
```

`drawing` 输出结构化 JSON：页码/实体类型/文字/bbox/置信度/来源/`needs_review`/`block_stats`/`numeric_gate`，以及引擎状态与告警。低置信度实体、未识别页、DWG 无转换器均标 `needs_review`。

**数值核对门禁（v2.0）**：DIMENSION 的显示文字（`text` 覆盖值）与几何测量值（`get_measurement()`）比对，差异超过 `max(0.01, 0.1%)` 即判为疑似假尺寸，标 `needs_review` 并写入 `numeric_gate.mismatches`（含 displayed / measurement / delta / layer / block）。实测：标注 1500 实画 100 的线性尺寸被检出。`numeric_gate` 汇总在 `summary.numeric_gate`。

**DWG 无头轨（v2.0）**：`external_dwg_tools()` 探测 `WBPDF_ODA_CONVERTER` / `WBPDF_DWG2DXF` / PATH / 常见安装目录；找到后以**外部进程**转换（ODA File Converter 或 LibreDWG `dwg2dxf`），不复制/链接其源码。转换结果可能丢失代理对象、自定义字体或注释性尺寸，关键尺寸须回原图核对。`maiyulao-cad`（AGPL-3.0-only）仅做评估与探测，不自动调用，详见 `references/maiyulao-cad-评估.md`。

许可证边界：The-Bubbler 为 GPLv3+，只在本机仓库存在时运行时导入 `bubbler.reader.pipeline.extract_hits`，**不复制其代码进主包**；ezdxf 为 MIT。

### 第 7 步：英文标准检索旁路（rag）与用途门禁（v2.0）

面向英文标准（ASME / EN / ISO / ASM Handbook）的**检索 / 问答 / 引用**用途，走 OpenDataLoader PDF 旁路；与国标数值保真链**物理隔离**。

```bash
python -m wbpdf.cli rag-doctor                      # 体检：Python/OpenDataLoader/Java/Hybrid 是否就绪

# 基础：本地 Fast（默认，确定性、无 GPU、无云调用）
python -m wbpdf.cli rag "ASME BPVC VIII.1.pdf" --format markdown,json \
  --out out.md --json out.json --pages 1-20

# 注入过滤与脱敏（零宽字符、可疑指令行、邮箱/URL/电话/身份证；不碰裸数字）
python -m wbpdf.cli rag "EN 13445-3.pdf" --sanitize --out out.md

# 局部 Hybrid：必须显式 --pages 或 --picture-area-threshold，禁止全量 Hybrid
python -m wbpdf.cli rag "ASM Handbook Vol.01.pdf" --hybrid --pages 42-45 \
  --ocr-lang en --out out.md --json out.json
```

**用途门禁（核心不变式）**：
- `rag` 所有产出统一带 `numeric_trust: false`、`source_chain: "rag"`、`engine`：JSON 顶层 + 元素级、Markdown 头注释、旁路 meta `<文件>.wbpdf_meta.json`；
- `compare` / `audit` 读取输入前先校验门禁，命中 `numeric_trust: false` 或 `source_chain: "rag"` 即拒绝并**退出码 3**，提示「检索链产出不可作为数值录入依据，请回原页核对」；
- 强制约束：`--hybrid` 必须给页范围或面积阈值；`--max-file-size` 默认 1024 MB；`--pages` 经 PyMuPDF 切片后回映原页码；`--ocr-lang` 按单本判定（英文 `en` / 中文 `ch_sim` / 双语 `ch_sim,en`）；
- 依赖可选：未安装 OpenDataLoader / Java 11+ / Python 3.11+ 时 `rag` 退出码 2 并打印体检指引，其余子命令完全不受影响。
- 明确不引入：Hybrid 的 AI 表格 / 公式数值推断（与「不靠 OCR/模型猜数」铁律冲突）。

> 功能集中、流程分流、门禁隔离：门禁隔离的是数据流与产出物，不要求代码包物理分离。

## Acrobat 工作流层（整理 / 安全 / 编辑 / 预览）

对标 Acrobat 的常规工作流，全部为**新建输出文件**，不覆盖源 PDF。验证口径参考 GitHub `storytold/pdfcraft`（纯 Rust clean-room 重写 Acrobat，已提供 CLI/MCP）与 `TargetZero1/paperbat`；本工具箱不重写渲染器，用 PyMuPDF（MuPDF）做引擎，独有增量是**方正字形感知**。

```bash
# 文档属性 / 页型分布 / 书签 / 加密状态
python -m wbpdf.cli info "文件.pdf" [--json info.json]

# 整理（Acrobat 组织页面）
python -m wbpdf.cli merge out.pdf a.pdf b.pdf            # 合并，自动为每个源文件建一条书签
python -m wbpdf.cli split "文件.pdf" --every 10 --out-dir parts/
python -m wbpdf.cli split "文件.pdf" --ranges "1-3;4-6" --out-dir parts/
python -m wbpdf.cli extract-pages "文件.pdf" --pages 42,43 -o out.pdf
python -m wbpdf.cli arrange "文件.pdf" --keep 1,3-5 --rotate "1:90" --blank-after 3 -o out.pdf
python -m wbpdf.cli bookmarks "文件.pdf" --toc toc.json -o out.pdf   # [[level,title,page],…]

# 安全（AES-256，Standard V5 R6）
python -m wbpdf.cli protect "文件.pdf" -o enc.pdf --owner-password o123 --user-password u123 \
  --allow print,copy,accessibility
python -m wbpdf.cli unprotect enc.pdf -o dec.pdf --password u123
python -m wbpdf.cli compress "文件.pdf" -o small.pdf --level strong   # 纯无损：garbage+deflate，不降采样、不丢字体

# 编辑：涂黑（真删内容流）/ 替换 / 水印
python -m wbpdf.cli redact "文件.pdf" --query "S30408" --dict data/glyph_dict_fzbookmaker.json -o red.pdf
python -m wbpdf.cli redact "文件.pdf" --query "旧文字" --replacement "新文字" -o out.pdf
python -m wbpdf.cli watermark "文件.pdf" --text "内部资料" -o wm.pdf --opacity 0.15 --angle 45
python -m wbpdf.cli render "文件.pdf" --page 1 --dpi 150 -o p1.png
```

**关键能力：方正页的搜索 / 涂黑。** Acrobat 在国标方正 PDF 上搜索中文/数字基本是 0 命中，因为文本层无 ToUnicode、复制出来是乱码。本工具在方正页走 `GlyphDecoder` 解码后按“人眼看到的文字”定位并涂黑，实测 `S30408` 命中 1 处、涂黑后残留 0 处。文本页走原生 `search_for`；图片页标注“需 OCR”并跳过（OCR 数值不可信，不做自动涂黑）。

**保真复核命令（材质数据入库前必跑）**：

```bash
python -m wbpdf.cli verify "原文件.pdf" "产物.pdf" --dict data/glyph_dict_fzbookmaker.json \
  [--src-pages 42,43 --out-pages 1,2]
```

逐页比较判型、解码全文 SHA-256 前 16 位、已知/未知字形数。实测通过项：提取页、强压缩、旋转、AES-256 加解密往返均 2/2 页一致；未知字形数增多即判不一致。返回码 2 = 不一致。

**边界（如实）**：
- 水印/替换文字用内置 `china-s` 字体，不还原原字体样式；替换仅用于普通文本页，方正页替换后会丢失原字形风格。
- 真实矢量文本编辑（内容流级改字、保留原字体）未实现；表单/签名/预检见下节。
- `decode_page_text` 对未收录字形一律输出 `?` 并计入 `unknown`；绝不回退原始 glyph 码（原始码可能落在 ASCII 区，伪装成 `!"#$`，比问号更危险）。

### 表单 / 数字签名 / PDF-A 结构预检（已实现，见 `wbpdf/advanced.py`）

```bash
python -m wbpdf.cli forms "表.pdf" [--json f.json]                 # 列出 AcroForm 字段（文本/复选/单选/下拉/列表/签名域）
python -m wbpdf.cli fill-forms "表.pdf" --values vals.json -o out.pdf [--flatten]
#   vals.json: {"name":"张三","agree":true}；flatten 走 doc.bake() 固化为页面内容
python -m wbpdf.cli sign "文件.pdf" -o signed.pdf --pfx cert.p12 --password-pfx *** \
  --field Sig1 --reason "审批" --location "CN"                    # pyHanko 增量签名（sha256，PAdES 基线可用）
python -m wbpdf.cli sig-check signed.pdf [--json sig.json]         # 完整性/有效/信任三元组；返回码 2=异常
python -m wbpdf.cli preflight "文件.pdf" [--password …] [--profile pdfa-2b] [--json pf.json]
```

**能力与边界**：
- 表单：PyMuPDF 原生 Widget API；复选框 `true→Yes`、`false→Off`；签名域不填，提示改走 `sign`；`--flatten` 后字段不再可编辑（bake）。
- 签名：pyHanko（MIT，GitHub mvalvekens/pyhanko，v0.38.2）；**增量签名**，支持多次签名不互相破坏；自签证书如实报 `trusted=False`，不冒充受信任。
- 预检：**结构审计**（加密、字体嵌入、XMP/pdfaid、OutputIntent、JS/OpenAction、XFA、图片 DPI、页面尺寸），0–100 分；**不是 veraPDF 合规认证**，PDF/A 转换需 Ghostscript（本机未装）。
- **真矢量文本编辑仍未实现（已暂缓）**：目前“替换”是 `redact --replacement`（删字重排，用内置字体，非原字体/原位重排）；内容流级字符级编辑（或方正页同字体字码互换）尚未做，暂缓开工；需要时优先调 `pdfcraft-cli`/Paperbat。

## 作为库调用（接入其他流程）

```python
from wbpdf import classify, classify_pages, extract_pdf, read_pdf, \
    GlyphDictionary, multiset_compare
report = extract_pdf("文件.pdf", glyph_dict_path="data/glyph_dict_fzbookmaker.json")
print(report.stats())
```

## 必须遵守的教训

1. **GitHub 优先**：找工具 / 技能 / 库先查 GitHub，再查技能市场与普通网页（用户明确要求）。
2. **不重复造轮子，归因准确**：核心算法与字形字典来自此前 WorkBuddy AI 会话，本工具是其工程化封装；不要把别人的成果说成自己的。
3. **实测优先于直觉**：任何"我觉得应该这样改"都先用真实 PDF 跑对照。
4. **诚实标注边界**：方正页表头捕获未实现、OCR 数值不可信、图片页 OCR 需独立环境——如实说，不谎称全绿。
5. **不改用户数据目录**：源资料库只读、零写入；工具与产出放工作区。

## 验证

```bash
cd "<技能目录>/scripts"
python tests/test_wbpdf.py    # 85 项既有回归，须全过
python tests/test_v2.py       # 50 项 v2.0 新增回归（路由 / rag 门禁 / DXF 块递归与数值门禁）
```

测试语料（示例，需自备标准 PDF）：GB/T 150.2-2024（附录 C 数值表，字形字典来源）、GB/T 20878-2024（混合型）、GBT 1299-2025（文本+图片）、TSG 31-2025（扫描型）。

交付前：跑回归测试确认无破坏；如实说明"做了什么 + 还差什么 + 已知边界"；数值结论都要有原页或字典解码证据。

## 方正字形字典库与 1.5.0 更新记录

- 2026-12-15：批量扩展方正书版字形字典到库内 65 本标准分册（`data/glyph_dict_fz_<tag>.json`），全部整本回验未知字形 = 0；矩形/线段字形（表格边线、分数横线、绝对值竖线、大括号部件）按上下文逐个目视认读，未用 OCR 猜读。
- 解码器修复：同一页多个 BaseFont 短名相同但子集标签不同的 FzBookMaker 字体，改按 span 的 gid 覆盖度选 xref（修复 150.3/151/2026.2/25198/5310 等整页/成片未知）；空轮廓字形按空格（空白占位）处理；非方正 CID 子集 ToUnicode 修复模块 `wbpdf/cidfix.py` 默认参与解码。
- 已知残余：跨文档共享轮廓哈希的字形（如数字 0 与大写字母 O 共用同一轮廓）在个别标准（如 GB/T 17616-2025）里可能按另一文档的首选字符输出，需按分册人工复核；84 个 CID 无候选条目待 `方正CID 5.01(GBK).iso` 到位后补齐（详见 `out/cidfix/B_诊断报告.md`，不在技能包内）。

## 1.5.1 更新记录（2026-12-16）

- 子任务 B（非 FZ 方正 CID 子集字体 ToUnicode 错乱）闭环：库内 38 本错乱 PDF 的 1356 条错乱全部可确定性修复（未解 0），不再依赖外部 `方正CID 5.01(GBK).iso`。
  - 同文档同 ROS+同 CID 稳定映射 989 条；
  - PKUE1 全角 ASCII 槽位规则（CID 1–127，CID=ASCII+1）283 条；
  - 轮廓渲染+页内上下文目视确认表 `FOUNDER_CID_MANUAL_FIX` 7 个唯一对（按 PDF 计 84 条）：PKUE1 394=`-`、125=`｜`；PKUF1 427=`ϕ`、653=`‴`；PKUO1 6218=`│`、6219=`─`、6728=`*`。
- `wbpdf/cidfix.py` 新增 `_pku_fullwidth()` 与 `FOUNDER_CID_MANUAL_FIX`；回归 48/48 通过。
- 外部资料结论：Adobe-GB1 排序与 Founder PKU* 不同且不含 CID→Unicode 映射，不适用；方正超大字符集 TTF（FZSongS/FZKaiS）无 PKU CID 排序，仅作本地轮廓比对参考（不打包）。

## 1.6.0 更新记录（2026-12-16）

- P0-1 表格落格：`wbpdf/table.py` 增加几何切格/文本流聚类、`--debug` 诊断、`--mode` 降级、`--fill-merged` 合并格展开、整表与列置信度；0 表/低置信伪表/多表未指定返回非零退出码并说明原因。实测 1174 p10–p12、1175 p5、1527 p4、1176 p5–p7 结构正确；3880.2 与基线零差异，1173/1176 变化来自已记录的方正字形误标修正（非回归）。
- P0-2 全文：`wbpdf/fulltext.py` + `dump` / `find`，支持页码范围、JSON、正则、引号/全角/空白归一与原文行号片段。ASM Vol 2 `find "Poisson's ratio" --pages 600-700` 命中 12 处，含 p623。
- P0-3 审计：`wbpdf/audit.py` + `audit`，按页码/复合键/值列重抽原页逐行匹配，支持区间端点与漏收候选。示例库 294/294 命中，人为错值 1 项可报。
- 阶段二图纸：`wbpdf/drawing.py` + `drawing`，PDF/图片/DXF 输出结构化 JSON 与 overlay PNG；DWG 明确返回转换指引。The-Bubbler（GPLv3+）仅外部运行时导入，ezdxf（MIT）已安装并用于 DXF。
- 回归从 48 项扩展到 70 项，全部通过；证据图与审计 JSON 写在工作区，不改动源资料目录。

## 1.7.0 更新记录（2026-12-16）

- 任务 A：字典台账与保守自动匹配。`wbpdf/dictdb.py` 新增 `build_registry/load_registry/dict_info/index_hashes/match_pdf/match_report`；`scripts/data/dict_registry.json` 登记实测 70 份字典的 sha256+mtime+标准号+字符/哈希数+数字模式+维护状态，来源 PDF 路径标"待补"、维护人标"待人工核对"，不修改源字典。
- CLI 新增 `dict list/info/index/match`；`table/read/dump/find/audit` 支持 `--dict auto`（显式路径行为不变）。auto 仅在唯一高置信（overlap≥30、obs_cov≥0.95、margin≥0.05、目标为 FZ 页）时采纳，否则退出码 2 并列 top5 候选与原因，绝不静默采用低置信字典。
- 阈值 margin 由 plan 初值 0.10 经样张校准为 0.05（1175 p5 正确字典 margin=0.0534，照搬初值会误拒）；校准依据与铁律写在本文件与上文字段说明中。
- 验收：1174/1175/1176 全本及 p10–12/p5/p5–7 页范围 auto 均选中对应字典；auto 与显式字典的表格 JSON 逐页一致；非 FZ 文本页与不满足阈值场景均非零退出；回归从 70 项扩到 85 项，全部通过。
- 任务 B（ASM 101 值审计）按用户要求暂缓，资料补齐后启动；本版未实现 `asm-audit`。

## 2.0.0 更新记录（2026-12-24）

- **P0-1 逐页路由**：`inspector.py` 新增 `deep_inspect()`（`process_pdf` 的 `has_encoding_issues` / `cmap_gaps` 字体级编码问题 + `ocr_reasons_by_page` + 版面特征）与 `ocr_route()`（合并 wbpdf 四特征判型与 inspector OCR 需求，产出每页唯一路由）。铁律：方正页永远 `glyph-decode`，即使 inspector 报 `suspected_garbled_text` 也不得改走 OCR。CLI 新增 `route`，`inspect --deep`，`extract --route`。实测 GB/T 150.2：方正页 p42 保持字形解码，文本页 p72 因乱码改走 OCR。
- **P0-2 英文标准检索链**：新增 `wbpdf/rag.py` 与 `rag` / `rag-doctor` 子命令（OpenDataLoader 可选依赖，缺失时退出码 2 + 体检指引）。Fast 本地 / 局部 Hybrid（强制 `--pages` 或 `--picture-area-threshold`）/ `--sanitize` 注入过滤与脱敏 / `--max-file-size` 保护 / `--pages` 切片与页码回映。产出统一带 `numeric_trust:false` + `source_chain:"rag"`（JSON 顶层与元素级、Markdown 头、旁路 meta）。`compare` / `audit` 新增数值入库门禁：命中即拒绝并退出码 3。
- **P1-1 DWG 无头轨与 DXF 块递归**：`drawing.py` 新增 `external_dwg_tools()` / `convert_dwg_to_dxf()`（ODA File Converter 或 LibreDWG dwg2dxf，外部进程）；DXF 解析支持 `INSERT` 块递归（`virtual_entities()`，含嵌套块与 ATTRIB）、`LWPOLYLINE/POLYLINE/SPLINE/ELLIPSE/POINT`、paperspace 布局页；新增数值核对门禁（DIMENSION 显示值 vs `get_measurement()`，检出假尺寸并写入 `numeric_gate`）。无转换器时维持「明确不支持 + 指引」。
- **P1-2 maiyulao-cad 评估**：`references/maiyulao-cad-评估.md`（AGPL-3.0-only 边界、只读旁路方案对比、18/364 超差风险、抽样对照要求）；本版仅评估与探测，不自动调用。
- 验收：既有 85 项回归全过 + 新增 `tests/test_v2.py` 50 项全过。
