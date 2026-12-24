# maiyulao-cad 只读旁路评估（P1-2）

> 评估日期：2026-12-24 ｜ 依据：`daugf2527/maiyulao-cad` 官方 README（GitHub 只读核验）、本项目 `drawing.py` 现有 DWG 无头轨
> 结论：**可作为「免 AutoCAD 直读 DWG + 查假尺寸 + 算量」的外部只读旁路，但不得并入主包、不得作为数值入库依据。**

## 1. 项目事实（官方自述，未独立复现）

| 项 | 内容 |
|---|---|
| 仓库 | `daugf2527/maiyulao-cad` |
| 语言 / 形态 | Rust；约 21 MB 单文件；Windows / macOS / Linux / Android |
| 许可 | **v12+ 为 AGPL-3.0-only**（闭源商用需授权）；v11.7.0 及以前为 MIT |
| 核心能力 | 不装 AutoCAD / 天正即可直读 DWG / DXF；解码几何、块、图层、文字；支持天正五类构件（墙、门、窗、柱、尺寸）、GB/ISO/DIN/JIS/KS 标题栏、`.shx` 钢筋字体 |
| 审图 / 算量 | **查假尺寸**（标注 1500 实画 1200 可检出）、自动算量（块计数 / 线长 / 净面积 CSV）、版本差异红线、DWG 批量转可搜索矢量 PDF |
| 接入方式 | CLI / Python / Node / Docker / MCP（`maiyulao-cad mcp`） |
| 精度边界（官方自述） | 523 份历史 DXF 验证中 364 份有稳定面积基准，其中 **18 处超差**；关键工程量仍需独立复核 |

## 2. 与 wbpdf 现有能力的关系

wbpdf v2.0 的 DWG 无头轨已实现：

```
DWG →（ODA File Converter / LibreDWG dwg2dxf 外部进程）→ DXF
    → ezdxf 块递归（INSERT 展开，含嵌套块 / ATTRIB / 多段线 / 样条 / 椭圆）
    → 数值核对门禁（DIMENSION 显示文字 vs get_measurement，检出假尺寸）
```

| 维度 | wbpdf 现有轨（ODA/dwg2dxf + ezdxf） | maiyulao-cad |
|---|---|---|
| 依赖 | 需本机 ODA File Converter 或 dwg2dxf | 单文件自带，无外部依赖 |
| DWG 直读 | 先转 DXF，可能丢代理对象 / 自定义字体 / 注释性尺寸 | 原生解码，声称覆盖天正五类构件与 `.shx` |
| 几何 / 文字提取 | 有（ezdxf，含块递归） | 有 |
| 查假尺寸 | 有（线性/半径/直径/角度等 DIMENSION 的显示值 vs 测量值） | 有（官方主打能力） |
| 算量（块计数/线长/面积） | 无（可基于实体自行统计） | 有（CSV 输出） |
| 版本差异 / 批量转 PDF | 无 | 有 |
| 许可风险 | 低（外部免费工具；ezdxf MIT） | **高（v12+ AGPL-3.0-only）** |
| 数值可信度 | 转换后回原图核对 | 官方自述 18/364 超差，同样需复核 |

**定位结论**：两者不是替代关系。wbpdf 现有轨是「格式转换 + 实体级解析 + 本地数值门禁」；maiyulao-cad 的增量价值在于 **原生 DWG 语义（天正构件、假尺寸、算量、版本差异）**，适合作为**外部只读审图旁路**。

## 3. 许可与合规分析（关键）

1. **AGPL-3.0-only 的网络传染性**：若把 maiyulao-cad 作为库链接进主包，或以网络服务形式向第三方提供其修改版，主包需以 AGPL 开源。wbpdf 为自建工具箱、未来可能对外提供服务，**不得复制其源码、不得静态/动态链接**。
2. **独立进程调用边界**：以 CLI 子进程或独立 MCP 服务调用，只交换文件/标准输出，属于「聚合」而非「衍生作品」，不传染主包（与 The-Bubbler GPLv3+ 的既有处理一致）。
3. **商用授权**：闭源商用场景需向作者取得授权；v11.7.0 及以前为 MIT，但功能较旧，需自行核验是否满足需求。
4. **归因**：所有产出需注明「由 maiyulao-cad 生成」，不把其能力说成 wbpdf 自研。

## 4. 集成方案对比

| 方案 | 做法 | 优点 | 缺点 | 建议 |
|---|---|---|---|---|
| A. 外部 CLI 只读调用 | `subprocess` 调 `maiyulao-cad`（若本机已安装），解析其 JSON/CSV 输出，标注 `engine=maiyulao-cad`、`numeric_trust=false`、`needs_review=true` | 隔离彻底、可随时卸载、无传染 | 需本机安装；输出 schema 需适配 | **推荐** |
| B. 独立 MCP 服务 | 单独启动 `maiyulao-cad mcp`，由 Agent 调用 | 工具化、可复用 | 多一层进程与配置；仍需人工复核 | 可选 |
| C. 源码/库集成 | 引入 Rust crate 或复制源码 | 性能最好 | **AGPL 传染 + 维护成本高** | **不推荐** |

`drawing.py` 已内置工具探测 `external_dwg_tools()`（识别 `WBPDF_MAIYULAO_CAD` / PATH 中的 `maiyulao-cad`），仅用于提示本机可用工具，不自动调用、不打包。

## 5. 风险与验证要求

1. **精度风险**：官方自述 523 份 DXF 中 364 份有稳定面积基准、18 处超差；算量与假尺寸结论只作线索，**必须回原图核对**。
2. **数值门禁**：maiyulao-cad 产出不得进入 `compare` / `audit` 的数值入库流程，需打 `numeric_trust=false`（沿用 rag 链门禁机制）。
3. **实测要求**：接入前对 `2d_3d_drawing practice` 的 738 个 DWG 抽样（建议 ≥30 份）与 wbpdf 现有 ODA/dwg2dxf 轨对照：实体数、图层、标注文字、假尺寸检出、算量差异。
4. **版本与许可锁定**：记录所用版本号与许可；v12+ 按 AGPL 处理，v11.7.0 及以前按 MIT 处理但需确认功能。

## 6. 建议（结论）

- **P1 旁路，不默认启用**：本机存在 `maiyulao-cad` 时，作为 `drawing` 的可选外部引擎之一，输出统一标 `engine` / `needs_review` / `numeric_trust=false`。
- **不并入主包、不复制源码、不链接**：只通过外部进程或 MCP 调用。
- **先评估后接入**：完成第 5 节抽样对照并记录差异后，再决定是否在 `drawing` 增加 `--engine maiyulao` 开关。
- 当前版本（v2.0.0）仅完成本评估与工具探测，**未接入调用**。
