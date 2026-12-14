# 示例输入与调用

以下名称、材料和数值全部为**虚构示例**，仅用于说明接口，不是正式案例、金标准或预生成答案。

在本 Skill 根目录运行：

```bash
python3 run.py --case examples/concept/case.json --out /tmp/example-concept --prepare
python3 run.py --case examples/concept/case.json --out /tmp/example-concept --graph examples/concept/graph.json
python3 run.py --case examples/chart/case.json --out /tmp/example-chart --graph examples/chart/graph.json
python3 run.py --case examples/edit/case.json --out /tmp/example-edit --graph examples/edit/graph.json
```

`concept` 演示显式关系与证据；`chart` 演示原始 CSV 单元格到图元的映射；`edit` 的 `source_svg.txt` 是为遵守文本包限制而使用的 SVG 文本示例，实际案例可直接指定真实 `.svg` 文件。每次输出均需查看 `result.json` 和真实渲染预览。
