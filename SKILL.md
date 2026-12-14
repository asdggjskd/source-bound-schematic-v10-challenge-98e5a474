---
name: source-bound-schematic
description: Use when asked to create or edit an editable scientific schematic, mechanism, process, or source-data figure from supplied materials. Reads /input/case.json and writes editable SVG, rendered PDF/PNG, evidence, and /app/output/result.json.
---

## Workflow

1. Read `/input/case.json`, `/input/task.md`, and the original `output_contract`. Use actual file names, scientific content, dimensions, formats, and limits; never assume a hidden case or use external facts.
2. Run `python3 /skills/weekly-skill/run.py --case /input/case.json --out /app/output --prepare` once. Inspect `materials.json`, `probe.json`, and the original sources. Do not rely on filenames or captions alone.
3. Establish the target before constructing the graph: target Figure/panels, primary biological sources when specified, actual chart source table, and editable SVG source. Put task-specified biological sources in `target.primary_sources`; other documents may locate the figure but cannot replace those sources for biological claims.
4. Create `/app/work/graph.json` using `schema/graph.schema.json`, then run `python3 /skills/weekly-skill/run.py --case /input/case.json --out /app/output --graph /app/work/graph.json`. Do not use the automatic phrase extractor as a substitute for scientific review.
5. Inspect the final PNG and `result.json`, correct failed evidence/structure/edit/data-binding checks, and rerun. Preserve source spelling, capitalization, Greek symbols, units, precision, and explicit uncertainty.

## Figure relationships and panels

- Open the actual images in `materials.json files[].rendered_pages`; render a missing target page with `pdftoppm` when necessary. Caption and nearby text locate a figure and may support explicit textual claims, but cannot establish an unstated arrow, branch, compartment, feedback loop, or direction.
- For text-supported elements, use exact `evidence` with `source`, `quote`, and page/paragraph or physical table row/field. For figure-only entities and relationships, first record a compact root `visual_observations[]` item after actual inspection, then reference it as `evidence: {"observation":"OBS_ID"}`. Do not invent a caption quote.
- An entity observation records `id, source, page, panel_id, type:"entity", label, findings`. A connector observation records `id, source, page, panel_id, type:"connector", src, dst, kind, direction, findings`; `findings` states the visible endpoints and arrowhead/flat-bar/line evidence. These IDs reference observations only; do not duplicate the whole graph in `visual_review`.
- Use stable globally unique node/edge/annotation IDs. Relations require explicit `forward`, `reverse`, or `bidirectional`; never infer activation merely from an arrow or default a missing direction. Distinguish activate, inhibit, bind, modify, transport, contain, and sequence.
- For subfigures, use `panels[]` with panel-local nodes/edges/zones/annotations. Only true cross-panel edges remain top-level. Every relationship must map to its own editable `edge-ID` and `path-ID`; a source list without a drawn path is incomplete.
- `visual_review[]` remains available for additional page-audit notes. Observation-first records themselves satisfy page-review provenance for the sources/pages they actually use; irrelevant reference PDFs do not require visual review.

## Source-data charts

Prefer an explicit `chart.binding` (or panel-local binding) over manually transcribing a large table. The runner deterministically compiles `series[].rows[]` and exact cell evidence before rendering. Select every required physical source row and role; do not omit a treatment/series or borrow a same-row value from another column.

Wide-table example:

```json
{"layout":"wide","source":"data.csv","rows":[2,3,4],"x":{"column":"group"},"series":[{"id":"control","name":"Control","y":{"column":"Control"},"err_minus":{"column":"Control SD"},"err_plus":{"column":"Control SD"}},{"id":"treated","name":"Treated","y":{"column":3}}]}
```

Long-table binding uses `layout:"long"`, `x:{column}`, `series:{column:"treatment",order:[...]}`, `y:{column}`, and optional `err`, `err_minus`, `err_plus`, or `n` column selectors. A column is an exact header or a one-based physical integer; use integers for duplicate headers. `sheet` is required when source sheets are ambiguous. The compiler preserves source row order and rejects missing rows, ambiguous columns, nonnumeric y, and duplicate series/x records.

- Supply source-backed axis labels and units. Explicit `axes.x/y.min/max/ticks` or `x_/y_` equivalents are honored. Numeric line charts sort by x by default; use `x_order:"source"` only when source sequence is the intended scientific order.
- `err` is symmetric; `err_minus` and `err_plus` preserve asymmetric source limits. Never convert SD, SEM, CI, percentages, or units, calculate statistics, interpolate, turn missing values into zero, or invent significance. Real blank/NA cells remain unrendered with evidence.
- Series IDs are stable across panels; the same ID keeps one color and marker regardless of local order. Manual `series.rows` remains supported for small datasets when exact x/y/error/n evidence is supplied.

## Source-preserving SVG editing

- Set `kind:"edit"`, `edit.source_svg`, and ID-targeted operations (`set_text`, `set_attribute`, `set_style`, `move`, `remove`). Preserve the original input and every untouched layer, ID, def, style, text run, comment, and processing instruction; do not rasterize or redraw it as a substitute.
- Target the exact `text`/`tspan` run. A parent with child text runs is rejected by default; `whole_text:true` changes only the parent's own text and still preserves child runs. Replacement text must occur exactly in its task/source evidence.
- Visual CSS edits verify the final effective style, including inline styles and simple stylesheet `!important` rules. Geometry and style changes are allowed only on their targets. Unexpected differences in untouched semantic subtrees fail validation.

## Required outputs

- `/app/output/figure.svg` (or contract-specified SVG), real `figure.pdf` and `figure.png`; text and stable IDs remain editable.
- `graph.json`, `entities.json`, `relations.json`, `data_map.json`, `materials.json`, `probe.json`, `visual_review.json`, `visual_observations.json`, source hashes, binding/edit provenance, change records, and `result.json`.
- `result.json` mirrors every original `output_contract` key at the root plus `case_id`; `parse.status` and `case_status` describe different states.

## Failure handling

- Missing required input, unresolved source binding, invalid panel scope, or dangling relation: write `missing_information`, use `blocked`, and stop the dependent step.
- Missing or contradictory scientific evidence: record `uncertainty` or `missing_information`; do not create a plausible entity, value, unit, relation, or CSS success claim.
- Font or renderer substitution follows the recorded fallback chain. Budget pressure preserves the current valid editable artifacts and honest partial result. No runtime external APIs.

## Final validation

Confirm every contract field is filled; text/table/observation evidence matches its locator; primary sources are respected; all selected source rows are compiled; every relationship has the correct editable path and direction; charts preserve series, axes, missing values and error bounds; untouched SVG subtrees are unchanged; PDF/PNG open and the preview is non-blank. Finish only with artifacts in `/app/output`.
