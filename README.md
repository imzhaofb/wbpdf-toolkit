# wbpdf-toolkit

面向**中文国标 / 工程标准 / 工程图纸**的 PDF 数值保真处理工具箱：把「判型 → 分流 → 提取 → 核对 → 写回」固化成可复用命令。

> 核心使命：**数值原样保真，不靠 OCR 猜数。** 国标里的温度、应力、化学成分错一位就是错误数据，任何“看起来像”的推断都禁止。

## 特性（v2.0）

- **三路判型 + 逐页路由**：方正书版字形页 / 文本层页 / 扫描图片页；合并 `pdf-inspector` 的编码缺口与 OCR 原因，输出每页唯一决策（`route`）。
- **方正字形解码**：以 CFF 字形轮廓哈希为锚点建立字典，解决“显示正常、复制乱码”的方正书版 PDF；随包附带 69 份分册字典，数字与符号原样保真。
- **表格与检索**：表格落格（合并单元格、跨页续表、表头/表注）、全文导出与检索、按页溯源逐行审计、差异比对、安全写回 CSV。
- **页面操作 + 保真复核**：合并 / 拆分 / 提取页 / 旋转删页 / 加密 / 涂黑 / 水印 / 书签 / 渲染；`verify` 证明操作后解码结果未变。
- **英文标准检索旁路（`rag`）**：可选接入 OpenDataLoader 抽取 Markdown/JSON；产出统一带 `numeric_trust: false`，`compare` / `audit` 见到该标记即拒绝（退出码 3），检索与入库严格分流。
- **工程图纸**：DXF 块递归展开（嵌套 `INSERT` / `ATTRIB`）、paperspace 分页、**尺寸文字 vs 几何测量数值核对门禁**（检出假尺寸）；DWG 无头转换（ODA / LibreDWG）或明确降级指引。
- **文档高级操作**：表单、数字签名（pyhanko）、预检、CID ToUnicode 错乱检测与修复。

## 安装

要求 Python 3.10+（`rag` 检索链要求 3.11+ 与 Java 11+）。

```bash
git clone https://github.com/imzhaofb/wbpdf-toolkit.git
cd wbpdf-toolkit/scripts
python -m pip install -r requirements.txt
```

可选依赖（按需）：

```bash
python -m pip install pdf-inspector                 # 编码缺口检测与逐页路由增强
python -m pip install ezdxf                         # DXF / DWG 读取
python -m pip install pyhanko                       # 数字签名
python -m pip install -U opendataloader-pdf         # 英文标准检索链 rag
python -m pip install -U "opendataloader-pdf[hybrid]"  # 局部 Hybrid（体积大）
```

可选外部工具：

- **OCR**：独立环境安装 `rapidocr_onnxruntime` + `pypdfium2`，用 `WBPDF_OCR_PY` 指向其 Python 解释器。
- **DWG 转换**：ODA File Converter 或 LibreDWG `dwg2dxf`（用 `WBPDF_ODA_CONVERTER` / `WBPDF_DWG2DXF` 指定）。
- **图纸气泡识别**：The-Bubbler（GPLv3+，运行时导入，不随包分发；用 `WBPDF_BUBBLER_PATH` 指定）。

## 快速开始

```bash
cd wbpdf-toolkit/scripts

python -m wbpdf.cli --help
python -m wbpdf.cli classify "标准.pdf"                 # 判型
python -m wbpdf.cli route "标准.pdf" --json route.json   # 逐页路由
python -m wbpdf.cli extract "标准.pdf" --dict data/glyph_dict_fzbookmaker.json --out out/
python -m wbpdf.cli read "标准.pdf" --pages 42 --out p42.txt
python -m wbpdf.cli audit "标准.pdf" data.csv --page-col p --key-col k --value-col v
python -m wbpdf.cli drawing "零件.dxf" --json dxf.json --overlay dxf.png
python -m wbpdf.cli rag-doctor                          # 检索链体检
python -m wbpdf.cli rag "英文标准.pdf" --pages 1-20 --out out.md --json out.json
```

完整命令与模块说明见 `references/README.md`，原理与实验记录见 `references/PDF处理提示词.md`，技能入口说明见 `SKILL.md`。

## 目录结构

```
wbpdf-toolkit/
├── SKILL.md                     # 技能主说明（供 Agent 加载）
├── references/                  # 命令手册、原理与评估文档
└── scripts/
    ├── wbpdf/                   # 核心库（18 个模块）
    ├── data/                    # 69 份字形字典与台账
    ├── tests/                   # 自动化回归
    └── requirements.txt
```

## 测试

```bash
cd scripts

# 自包含回归（合成样例；未设置真实样例时自动跳过真实文件段）
python tests/test_v2.py

# 追加真实样例检查（自备对应 PDF）
WBPDF_TEST_PDF="/path/to/GBT 150.2-2024.pdf" python tests/test_v2.py

# 既有全量回归（需自备样例根目录，内含 GB/、ASME/ 等子目录）
WBPDF_TEST_ROOT="/path/to/standards" python tests/test_wbpdf.py
```

## 环境变量

| 变量 | 用途 |
|---|---|
| `WBPDF_OCR_PY` | 独立 OCR 环境的 Python 解释器 |
| `WBPDF_JAVA` | Java 可执行文件（`rag` 使用） |
| `WBPDF_BUBBLER_PATH` | The-Bubbler 目录 |
| `WBPDF_ODA_CONVERTER` / `WBPDF_DWG2DXF` | DWG 转换器路径 |
| `WBPDF_TEST_PDF` / `WBPDF_TEST_ROOT` / `WBPDF_TEST_DWG` / `WBPDF_TEST_LIB_DIR` | 测试样例路径 |

## 数据与隐私

- 仓库不含任何密钥、账号或私密路径；文档与测试中的个人路径已移除，样例改为环境变量指定。
- `data/glyph_dict_*.json` 仅包含「字形轮廓哈希 → 字符」映射与统计元数据，不含原始标准正文。
- 工具默认只读源文件，产出写入指定输出目录。

## 许可与边界

- 本仓库代码采用 MIT 许可（见 `LICENSE`）。
- 第三方依赖遵循各自许可：**PyMuPDF 为 AGPL-3.0（或商业许可）**，分发或商用请自行评估合规；`ezdxf`（MIT）、`fonttools`（MIT）、`pdfplumber`（MIT）、`pyhanko`（MIT）、`OpenDataLoader`（Apache-2.0）、`pdf-inspector`（MIT）。
- 可选外部工具 The-Bubbler 为 GPLv3+，仅运行时调用、不复制源码；`maiyulao-cad` 仅做过评估，未接入调用。
- 数值声明：OCR 结果统一标记 `numeric_trust: false`；方正字形页永远走字形解码，禁止 OCR 猜数。
