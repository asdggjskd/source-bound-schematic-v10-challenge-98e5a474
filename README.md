# Source-bound scientific schematic Skill

从实际科研材料生成或编辑可追溯的 SVG，并由同一最终 SVG 导出 PDF 和 PNG。语义判断由调用 Agent 完成；脚本负责材料索引、证据回查、确定性布局、数据映射、保源编辑、导出与状态判定。运行期不调用外部 API。

## 调用

每次只处理一个案例，可从任意当前目录调用：

```bash
python3 /skills/weekly-skill/run.py --case /input/case.json --out /app/output --prepare
python3 /skills/weekly-skill/run.py --case /input/case.json --out /app/output --graph /app/work/graph.json
```

第一阶段写 `materials.json`、`probe.json` 和中间状态 `result.json`。Agent 阅读原始文件及材料索引后，按 `schema/graph.schema.json` 建立 `graph.json`。第二阶段重读原案例契约，不依赖当前目录或第一阶段缓存。`--task` 可显式指定任务文件。不带 `--graph` 时仅接受案例内嵌中间表示、`/app/work/graph.json` 或保守的逐字关系短语；自动短语结果仍需科学复核。

## 中间表示

- `schematic / mechanism / process`：`nodes + edges + zones`。节点有稳定 ID、原始标签、类型与证据；边明确 `src/dst/kind/direction`。机制图可指定区室、层级和位置；流程图保留分支、反馈和时序。`panels[]` 支持独立子图及跨面板关系，panel 内保留 nodes/edges/zones/annotations，顶层 edges 可连接不同 panel 的节点。
- `chart`：可用 `chart.binding` 从 wide/long 源表按物理行列编译系列，也兼容手工 `series + rows`。支持 `err` 或 `err_minus/err_plus`、显式坐标域/刻度、数值 x 排序及源顺序、跨面板稳定系列样式。每个值和真实空/NA 单元格均保留逐字段证据；不错列、不漏选源行，不置零、插值、换算或统计。
- `edit`：`edit.source_svg + operations`。操作按元素 ID 执行 `set_text / set_attribute / set_style / move / remove`；原输入不改写。文本运行、有效 CSS/transform 和未触碰语义子树均有后置校验；多 run 父文本默认拒绝扁平化，目标之外的差异会使交付失败。

`contract_values` 仅用于标准结果骨架未覆盖的 organizer 自定义字段，值必须来自真实结果。不得借该字段绕过证据或状态校验。

## 输出

标准文件名为 `figure.svg`、`figure.pdf`、`figure.png`；契约中的 `const`/`filename` 或 `graph.filenames` 可指定其他安全 basename。另交付：

- `brief.json`：实际画布、语言、导出参数和输入哈希；
- `graph.json`、`entities.json`、`relations.json`：可复绘中间表示；
- `data_map.json`：图元到面板、系列、源行和证据的映射；
- `materials.json`：页/段文本、原始表格单元格、图片登记、可编辑源及解析异常；
- `probe.json`：实际 Python 库及版本、外部命令、选中字体和本次执行代码的聚合 SHA-256；
- `visual_review.json` 与 `visual_observations.json`：实际查看记录及被元素证据引用的紧凑观察；图内实体/关系可引用 observation ID，无需伪造 caption quote；
- `result.json`：标准骨架、原始 `output_contract` 全部根字段、逐元素证据、验证、修改记录、不确定性和缺失信息。

## PDF 源图视觉复核

`materials.json` 为 PDF 登记每页文本字符数，并在准备阶段将相关图页渲染到 `/app/work/source-pages/`（本地验证时使用输出目录旁的 `work/`）。页选择优先匹配任务指定的 Figure/Fig./图编号及相邻页，再覆盖其他图页，单个 PDF 最多 12 页。实际路径和图像哈希记录在 `files[].rendered_pages`。文本提取不能恢复图中箭头、区室、分支和反馈，Agent 必须打开这些页面，再按需查看目标 panel 的局部放大图。目标页未自动生成时可手动执行：

```bash
pdftoppm -f N -l N -singlefile -r 200 -png SOURCE.pdf /app/work/source-page-N
```

caption 用于定位和交叉核对，不能代替源图。实际查看后以 `visual_observations[]` 记录来源、页码、panel、可见标签或连接端点/方向/glyph，再由元素 `evidence.observation` 引用。`visual_review[]` 可补充其他审计记录。图表数值优先使用实际源数据，像素估读仅在任务明确要求数字化时使用，并须标记近似值和不确定性。

## 证据与状态

PDF/文本引用按来源文件和页或段回查；表格引用按文件、物理行、列和原始单元格回查，XLSX 保留真实 sheet 名及空白行后的物理行号。匹配仅做 Unicode 兼容归一化与空白折叠，不使用相似度、全文通配或缺行整列搜索。显示标签必须在自己的引用中出现，数值必须与完整来源上下文一致，空/NA 也必须定位到真实缺失单元格。观察证据核对来源页、panel、端点、类型和方向；指定 `target.primary_sources` 时按完整文件身份检查。同名文件必须用可区分的相对或绝对路径隔离。

`parse.status` 只描述输入解析；`case_status` 只描述任务完成。缺少必需输入或结构无法解析时为 `blocked`；证据、布局或导出未通过时为 `incomplete`；运行异常为 `failed`。只有结构、证据、SVG、PDF/PNG、布局和必填契约字段均通过时才为 `complete`。

## 依赖与降级

核心解析和 SVG 生成使用 Python 标准库；Pillow 用于真实字体量宽和 PNG 检查。PDF 文本优先由 `pdftotext` 提取，缺省时尝试 PyMuPDF。导出依次尝试 CairoSVG、`rsvg-convert`、LibreOffice、PyMuPDF；PNG 可由 CairoSVG、`pdftoppm` 或 PyMuPDF 生成。字体由 `fc-list` 和常见系统路径发现，缺字体时记录替代。没有渲染器时保留可编辑 SVG 和失败检查，不伪造 PDF/PNG。

## 最小示例

`examples/` 内的名称、材料和数值全部为**虚构示例**，不是正式案例或预生成答案。每个子目录包含输入、中间表示和调用说明；正式使用时必须重新读取实际材料并生成新的中间表示。

## 边界

本 Skill 不选择统计方法、不补造缺失科研内容、不将艺术插画替代机制图，也不保证任意复杂拓扑自动达到出版级布局。布局或科学含义存在疑问时应保留不确定性并由研究者确认；不能以格式检查通过代替科学审查。
