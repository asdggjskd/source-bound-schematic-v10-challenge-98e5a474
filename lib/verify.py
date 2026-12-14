"""Structural, evidence, editability, and layout verification."""
from __future__ import annotations

from collections import defaultdict
import hashlib
import math
from pathlib import Path
import re
import xml.etree.ElementTree as ET

from .evidence import evidence_is_valid
from .chartbind import resolve_panel_chart
from .svg import EDGE_ORDER


def _check(check, ok, detail=""):
    return {"check": check, "result": "pass" if ok else "fail", "detail": str(detail)}


def _has_evidence(value):
    evidence = value.get("evidence")
    return bool(evidence) if not isinstance(evidence, dict) else bool(evidence)


def structural_validation(graph):
    checks, critical, uncertainty = [], [], []
    kind = graph.get("kind") or graph.get("diagram_type") or "schematic"
    checks.append(_check("Explicit intermediate representation kind", bool(graph.get("kind") or graph.get("diagram_type")), kind))
    if kind == "edit":
        edit = graph.get("edit") or {}
        source = edit.get("source_svg") or graph.get("source_svg")
        operations = edit.get("operations") or []
        checks.append(_check("Editable source SVG supplied", bool(source), source or "missing edit.source_svg"))
        source_path = Path(source) if source else None
        if source_path and not source_path.is_absolute():
            source_path = Path(graph.get("case_dir", ".")) / source_path
        source_exists = bool(source_path and source_path.is_file())
        checks.append(_check("Editable source SVG exists", source_exists, str(source_path) if source_path else "missing"))
        checks.append(_check("At least one source-preserving edit operation", bool(operations), f"operations={len(operations)}"))
        if not source:
            critical.append("Missing edit.source_svg")
        elif not source_exists:
            critical.append(f"Editable source SVG not found: {source}")
        if not operations:
            critical.append("No SVG edit operations supplied")
        ids = []
        for index, operation in enumerate(operations, 1):
            oid = str(operation.get("id") or f"operation-{index}")
            ids.append(oid)
            if not operation.get("target") and not operation.get("target_id"):
                critical.append(f"{oid}: missing target element ID")
            if not (operation.get("op") or operation.get("action")):
                critical.append(f"{oid}: missing operation")
        if len(ids) != len(set(ids)):
            critical.append("Duplicate edit operation IDs")
        checks.append(_check("Unique edit operation IDs", len(ids) == len(set(ids)), f"operations={len(ids)}"))
        return checks, critical, uncertainty
    if kind == "chart":
        panels = graph.get("panels") or [graph]
        total_series, total_rows, missing_values = 0, 0, 0
        series_ids, series_names = [], {}
        for panel_index, panel in enumerate(panels):
            pid = str(panel.get("id") or f"panel-{panel_index + 1}")
            chart = resolve_panel_chart(graph, panel)
            chart_type = chart.get("type") or graph.get("chart_type") or "bar"
            if chart_type not in ("bar", "line", "scatter"):
                critical.append(f"{pid}: unsupported chart type {chart_type}")
            if chart_type == "bar" and chart.get("x_scale") == "linear":
                critical.append(f"{pid}: bar charts require categorical x, not an unimplemented linear bar scale")
            for axis in ("x", "y"):
                spec = dict((chart.get("axes") or {}).get(axis) or {})
                for key in ("label", "unit", "min", "max", "ticks"):
                    if key not in spec and chart.get(f"{axis}_{key}") is not None:
                        spec[key] = chart.get(f"{axis}_{key}")
                low, high = spec.get("min"), spec.get("max")
                if low is not None and not _is_number(low) or high is not None and not _is_number(high):
                    critical.append(f"{pid}: {axis} axis min/max must be finite")
                elif low is not None and high is not None and float(low) >= float(high):
                    critical.append(f"{pid}: {axis} axis min must be smaller than max")
                if spec.get("ticks") is not None:
                    ticks = spec["ticks"]
                    if not isinstance(ticks, list) or not ticks or any(not _is_number(tick) for tick in ticks):
                        critical.append(f"{pid}: {axis} axis ticks must be a non-empty finite numeric list")
                    elif low is not None and high is not None and any(float(tick) < float(low) or float(tick) > float(high) for tick in ticks):
                        critical.append(f"{pid}: {axis} axis ticks exceed the explicit domain")
            if not _axis_label_present(chart, "x") or not _axis_label_present(chart, "y"): 
                uncertainty.append(f"{pid}: axis title or unit is not fully specified; verify against task/source.")
            series_list = panel.get("series") if panel.get("series") is not None else graph.get("series") or []
            if not series_list:
                critical.append(f"{pid}: chart panel has no data series")
            total_series += len(series_list)
            for series_index, series in enumerate(series_list, 1):
                sid = str(series.get("id") or f"series-{series_index}")
                series_ids.append(f"{pid}/{sid}")
                if not series.get("name"):
                    critical.append(f"{pid}/{sid}: missing legend name")
                elif sid in series_names and series_names[sid] != str(series.get("name")):
                    critical.append(f"{pid}/{sid}: stable series ID has inconsistent names across panels")
                series_names[sid] = str(series.get("name") or sid)
                rows = series.get("rows") or []
                if not rows:
                    critical.append(f"{pid}/{sid}: series has no source rows")
                total_rows += len(rows)
                for row_index, row in enumerate(rows, 1):
                    row_id = f"{pid}/{sid}/row-{row_index}"
                    if "x" not in row or "y" not in row:
                        critical.append(f"{row_id}: x and y keys are required; null y denotes a source missing value")
                    if row.get("x") is None or row.get("x") == "":
                        critical.append(f"{row_id}: x is missing; no synthetic None/empty category is allowed")
                    if chart.get("x_scale") == "linear" and not _is_number(row.get("x")):
                        critical.append(f"{row_id}: explicit linear x scale requires a finite numeric x value")
                    if isinstance(row.get("x"), (int, float)) and not _is_number(row.get("x")):
                        critical.append(f"{row_id}: x must be finite")
                    if row.get("y") is None:
                        missing_values += 1
                        uncertainty.append(f"{row_id}: missing y value is left unrendered, not replaced by zero.")
                    elif not _is_number(row.get("y")):
                        critical.append(f"{row_id}: y must be a finite number or an explicitly missing null")
                    for error_role in ("err", "err_minus", "err_plus"):
                        if row.get(error_role) is not None and (not _is_number(row.get(error_role)) or float(row[error_role]) < 0):
                            critical.append(f"{row_id}: {error_role} must be a finite non-negative number")
                    if row.get("n") is not None and not _is_number(row.get("n")):
                        critical.append(f"{row_id}: n must be finite when supplied")
        for panel_index, panel in enumerate(panels):
            pid = str(panel.get("id") or f"panel-{panel_index + 1}")
            chart = resolve_panel_chart(graph, panel)
            chart_type = chart.get("type") or graph.get("chart_type") or "bar"
            series_list = panel.get("series") if panel.get("series") is not None else graph.get("series") or []
            annotations = panel.get("annotations") if panel.get("annotations") is not None else graph.get("annotations") or []
            panel_rows = [row for series in series_list for row in (series.get("rows") or [])]
            numeric_x = chart_type != "bar" and chart.get("x_scale") != "category" and all(_is_number(row.get("x")) for row in panel_rows)
            categories = []
            for row in panel_rows:
                category = str(row.get("x", ""))
                if category not in categories:
                    categories.append(category)
            y_values = []
            for row in panel_rows:
                if _is_number(row.get("y")):
                    y = float(row["y"])
                    symmetric = float(row["err"]) if _is_number(row.get("err")) else 0.0
                    minus = float(row["err_minus"]) if _is_number(row.get("err_minus")) else symmetric
                    plus = float(row["err_plus"]) if _is_number(row.get("err_plus")) else symmetric
                    y_values.extend([y - minus, y + plus])
            for axis, values, include_zero in (("y", y_values, chart_type == "bar"), ("x", [float(row["x"]) for row in panel_rows if _is_number(row.get("x"))] if numeric_x else [], False)):
                if axis == "x" and not numeric_x:
                    continue
                low, high, ticks = _effective_axis_domain(chart, axis, values, include_zero=include_zero)
                if low >= high:
                    critical.append(f"{pid}: effective {axis} domain is reversed or zero-width after automatic/explicit limits: [{low}, {high}]")
                elif any(tick < low or tick > high for tick in ticks):
                    critical.append(f"{pid}: {axis} ticks exceed the effective domain [{low}, {high}]")
            for annotation_index, annotation in enumerate(annotations, 1):
                aid = str(annotation.get("id") or f"annotation-{annotation_index}")
                ax, ay = annotation.get("x"), annotation.get("y")
                if ax is not None and numeric_x and not _is_number(ax):
                    critical.append(f"{pid}/{aid}: annotation x must be numeric on a linear x scale")
                if ax is not None and not numeric_x and str(ax) not in categories:
                    critical.append(f"{pid}/{aid}: annotation x category is absent from the source data")
                if ay is not None and not _is_number(ay):
                    critical.append(f"{pid}/{aid}: annotation y must be a finite number")
        checks.append(_check("Chart contains data series", total_series > 0, f"series={total_series}"))
        checks.append(_check("Chart contains source rows", total_rows > 0, f"rows={total_rows}, missing_values={missing_values}"))
        checks.append(_check("Unique panel/series IDs", len(series_ids) == len(set(series_ids)), f"series={len(series_ids)}"))
        if total_series == 0 or total_rows == 0:
            critical.append("Chart requires at least one series and one source row")
        if len(series_ids) != len(set(series_ids)):
            critical.append("Duplicate chart series IDs")
        return checks, critical, uncertainty
    if graph.get("panels"):
        panels = list(graph.get("panels") or [])
        panel_ids = [str(panel.get("id") or f"panel-{index}") for index, panel in enumerate(panels, 1)]
        checks.append(_check("Unique schematic panel IDs", len(panel_ids) == len(set(panel_ids)), f"panels={len(panels)}"))
        if len(panel_ids) != len(set(panel_ids)):
            critical.append("Duplicate schematic panel IDs")
        if graph.get("nodes") or graph.get("entities"):
            critical.append("With schematic panels, assign every node to a panel; only cross-panel edges may remain top-level")
        if graph.get("zones"):
            critical.append("With schematic panels, zones must be panel-local; shared zones are not silently rendered")
        node_panels = {
            str(node.get("id")): str(panel.get("id") or f"panel-{index}")
            for index, panel in enumerate(panels, 1)
            for node in (panel.get("nodes") or panel.get("entities") or [])
        }
        annotation_ids = [str(annotation.get("id") or f"annotation-{index}") for panel in panels for index, annotation in enumerate(panel.get("annotations") or [], 1)] + [str(annotation.get("id") or f"annotation-top-{index}") for index, annotation in enumerate(graph.get("annotations") or [], 1)]
        checks.append(_check("Unique schematic annotation IDs", len(annotation_ids) == len(set(annotation_ids)), f"annotations={len(annotation_ids)}"))
        if len(annotation_ids) != len(set(annotation_ids)):
            critical.append("Duplicate schematic annotation IDs across panels")
        for index, panel in enumerate(panels, 1):
            if not (panel.get("nodes") or panel.get("entities")):
                critical.append(f"{panel_ids[index - 1]}: panel has no scientific entities")
            for edge_index, edge in enumerate(panel.get("edges") or panel.get("relations") or [], 1):
                if not edge.get("id"):
                    critical.append(f"{panel_ids[index - 1]}: edge {edge_index} requires an explicit globally unique ID")
                src, dst = str(edge.get("src", edge.get("source"))), str(edge.get("dst", edge.get("target")))
                if node_panels.get(src) != panel_ids[index - 1] or node_panels.get(dst) != panel_ids[index - 1]:
                    critical.append(f"{edge.get('id') or edge_index}: panel-local edge endpoints must both belong to {panel_ids[index - 1]}; move cross-panel relations to top level")
        for edge_index, edge in enumerate(graph.get("edges") or graph.get("relations") or [], 1):
            if not edge.get("id"):
                critical.append(f"Cross-panel edge {edge_index} requires an explicit globally unique ID")
            src, dst = str(edge.get("src", edge.get("source"))), str(edge.get("dst", edge.get("target")))
            if src in node_panels and dst in node_panels and node_panels[src] == node_panels[dst]:
                critical.append(f"{edge.get('id') or edge_index}: same-panel relationship must be stored inside its panel, not as a cross-panel edge")
        combined = dict(graph)
        combined["nodes"] = [node for panel in panels for node in (panel.get("nodes") or panel.get("entities") or [])]
        combined["edges"] = list(graph.get("edges") or graph.get("relations") or []) + [edge for panel in panels for edge in (panel.get("edges") or panel.get("relations") or [])]
        combined.pop("panels", None)
        nested_checks, nested_critical, nested_uncertainty = structural_validation(combined)
        return checks + nested_checks, critical + nested_critical, uncertainty + nested_uncertainty
    nodes = graph.get("nodes") or graph.get("entities") or []
    edges = graph.get("edges") or graph.get("relations") or []
    ids = [str(n.get("id", "")) for n in nodes]
    id_set = set(ids)
    checks.append(_check("At least one scientific entity", bool(nodes), f"entities={len(nodes)}"))
    checks.append(_check("Unique stable entity IDs", len(ids) == len(id_set) and all(ids), f"entities={len(ids)}"))
    checks.append(_check("Entity IDs are SVG-safe", all(re.fullmatch(r"[A-Za-z][A-Za-z0-9_.-]*", nid) for nid in ids), "Expected [A-Za-z][A-Za-z0-9_.-]*"))
    checks.append(_check("Every entity has a display label", all(n.get("label") or n.get("name") for n in nodes), f"entities={len(nodes)}"))
    if not nodes:
        critical.append("No scientific entities supplied")
    if len(ids) != len(id_set) or not all(ids):
        critical.append("Missing or duplicate entity IDs")
    edge_ids, dangling, unknown = [], [], []
    for index, edge in enumerate(edges, 1):
        eid = str(edge.get("id") or f"edge-{index}")
        edge_ids.append(eid)
        src, dst = str(edge.get("src", edge.get("source", ""))), str(edge.get("dst", edge.get("target", "")))
        if src not in id_set or dst not in id_set:
            dangling.append(eid)
        if edge.get("kind") not in EDGE_ORDER:
            unknown.append(eid)
        direction = edge.get("direction")
        if direction is None:
            critical.append(f"{eid}: explicit direction is required; no forward/bidirectional default is allowed")
        if direction is not None and direction not in ("forward", "reverse", "bidirectional"):
            critical.append(f"{eid}: unsupported direction {direction}")
        if edge.get("kind") == "bind" and direction not in (None, "bidirectional"):
            critical.append(f"{eid}: binding must be bidirectional")
    checks.append(_check("Relationship directions explicit", all(edge.get("direction") in ("forward", "reverse", "bidirectional") for edge in edges), "Every edge must declare forward, reverse, or bidirectional."))
    checks.append(_check("Relationship endpoints closed", not dangling, f"dangling={dangling}"))
    checks.append(_check("Relationship types have explicit semantics", not unknown, f"unknown={unknown}; allowed={list(EDGE_ORDER)}"))
    checks.append(_check("Unique relationship IDs", len(edge_ids) == len(set(edge_ids)), f"relationships={len(edge_ids)}"))
    if dangling:
        critical.append(f"Dangling relationship endpoints: {dangling}")
    if unknown:
        critical.append(f"Unknown relationship types: {unknown}")
    if len(edge_ids) != len(set(edge_ids)):
        critical.append("Duplicate relationship IDs")
    return checks, critical, uncertainty


def _axis_label_present(chart, axis):
    axes = chart.get("axes") or {}
    return bool(chart.get(f"{axis}_label") or axes.get(axis, {}).get("label"))


def _is_number(value):
    try:
        return not isinstance(value, bool) and math.isfinite(float(value))
    except (TypeError, ValueError):
        return False


def _effective_axis_domain(chart, axis, values, include_zero=False):
    from .chart import _scale
    spec = dict((chart.get("axes") or {}).get(axis) or {})
    for key in ("min", "max", "ticks"):
        if key not in spec and chart.get(f"{axis}_{key}") is not None:
            spec[key] = chart[f"{axis}_{key}"]
    low, high, ticks = _scale(values, include_zero=include_zero)
    if _is_number(spec.get("min")):
        low = float(spec["min"])
    if _is_number(spec.get("max")):
        high = float(spec["max"])
    if isinstance(spec.get("ticks"), list) and spec["ticks"] and all(_is_number(tick) for tick in spec["ticks"]):
        ticks = [float(tick) for tick in spec["ticks"]]
    return low, high, ticks


def _expected_evidence(graph):
    expected = []
    kind = graph.get("kind") or graph.get("diagram_type") or "schematic"
    if kind == "edit":
        for index, operation in enumerate(graph.get("edit", {}).get("operations", []), 1):
            oid = str(operation.get("id") or f"operation-{index}")
            expected.append((oid, "edit_operation", f"operation {oid}"))
        return expected
    if kind == "chart":
        panels = graph.get("panels") or [graph]
        for panel_index, panel in enumerate(panels):
            pid = str(panel.get("id") or f"panel-{panel_index + 1}")
            chart = resolve_panel_chart(graph, panel)
            for axis in ("x", "y"):
                if _axis_label_present(chart, axis) or chart.get(f"{axis}_unit"):
                    expected.append((f"{pid}:{axis}", "axis", f"{axis}-axis {pid}"))
            series_list = panel.get("series") if panel.get("series") is not None else graph.get("series") or []
            for series_index, series in enumerate(series_list, 1):
                sid = str(series.get("id") or f"series-{series_index}")
                series_key = f"{pid}/{sid}"
                expected.append((series_key, "series", f"series {series.get('name', sid)} in {pid}"))
                for row_index, row in enumerate(series.get("rows") or [], 1):
                    rid = f"{series_key}/row-{row_index}"
                    for role in ("x", "y", "err", "err_minus", "err_plus", "n"):
                        if role in row:
                            expected.append((f"{rid}:{role}", "data", f"{role} value in {rid}"))
            annotations = panel.get("annotations") if panel.get("annotations") is not None else graph.get("annotations") or []
            for annotation_index, annotation in enumerate(annotations, 1):
                aid = str(annotation.get("id") or f"annotation-{annotation_index}")
                expected.append((f"{pid}/{aid}", "annotation", f"annotation {aid} in {pid}"))
        return expected
    if graph.get("panels"):
        for panel_index, panel in enumerate(graph.get("panels") or [], 1):
            pid = str(panel.get("id") or f"panel-{panel_index}")
            if panel.get("title"):
                expected.append((f"{pid}:title", "panel", f"panel title {panel.get('title')}"))
            for node in panel.get("nodes") or panel.get("entities") or []:
                nid = str(node.get("id", ""))
                expected.append((nid, "entity", f"entity {node.get('label', node.get('name', nid))}"))
            for zone in panel.get("zones") or []:
                zid = f"{pid}/{zone.get('id', '')}"
                expected.append((zid, "entity", f"compartment {zone.get('label', zone.get('id'))} in {pid}"))
            for index, edge in enumerate(panel.get("edges") or panel.get("relations") or [], 1):
                eid = str(edge.get("id") or f"edge-{panel_index}-{index}")
                expected.append((eid, "relationship", f"relationship {eid}"))
            for index, annotation in enumerate(panel.get("annotations") or [], 1):
                aid = str(annotation.get("id") or f"annotation-{panel_index}-{index}")
                expected.append((aid, "annotation", f"annotation {aid}"))
        for index, edge in enumerate(graph.get("edges") or graph.get("relations") or [], 1):
            eid = str(edge.get("id") or f"cross-edge-{index}")
            expected.append((eid, "relationship", f"relationship {eid}"))
        for index, annotation in enumerate(graph.get("annotations") or [], 1):
            aid = str(annotation.get("id") or f"annotation-{index}")
            expected.append((aid, "annotation", f"annotation {aid}"))
        return expected
    for node in graph.get("nodes") or graph.get("entities") or []:
        nid = str(node.get("id", ""))
        expected.append((nid, "entity", f"entity {node.get('label', node.get('name', nid))}"))
    for zone in graph.get("zones") or []:
        zid = str(zone.get("id", ""))
        expected.append((zid, "entity", f"compartment {zone.get('label', zid)}"))
    for index, edge in enumerate(graph.get("edges") or graph.get("relations") or [], 1):
        eid = str(edge.get("id") or f"edge-{index}")
        expected.append((eid, "relationship", f"relationship {eid}"))
    for index, annotation in enumerate(graph.get("annotations") or [], 1):
        aid = str(annotation.get("id") or f"annotation-{index}")
        expected.append((aid, "annotation", f"annotation {aid}"))
    return expected


def evidence_validation(graph, evidence_items):
    grouped = defaultdict(list)
    for item in evidence_items:
        grouped[(item.get("element_id"), item.get("element_type"))].append(item)
    checks = []
    expected = _expected_evidence(graph)
    covered = 0
    for element_id, element_type, label in expected:
        candidates = grouped.get((element_id, element_type), [])
        valid = any(evidence_is_valid(item) for item in candidates)
        covered += int(valid)
        checks.append(_check(f"Evidence: {label}", valid, f"evidence_items={len(candidates)}"))
    checks.append(_check("Evidence coverage for every required element", covered == len(expected), f"covered={covered}/{len(expected)}"))
    all_valid = all(evidence_is_valid(item) for item in evidence_items)
    checks.append(_check("Every supplied evidence quote matches source", all_valid, f"items={len(evidence_items)}, invalid={sum(not evidence_is_valid(i) for i in evidence_items)}"))
    return checks, covered == len(expected) and all_valid


def visual_review_validation(graph, manifest):
    observations = graph.get("visual_observations") or []
    # Observation-first records are also the actual page-review audit; a second
    # transcription in visual_review is optional and kept for compatibility.
    records = list(graph.get("visual_review") or []) + list(observations)
    checks = []
    files = manifest.get("files", [])
    reviewed_paths = set()
    def matching_files(source):
        matches = [f for f in files if Path(f.get("name", "")).name.casefold() == Path(source).name.casefold()]
        if len(matches) > 1:
            normalized = source.replace("/", "\\").casefold()
            matches = [f for f in matches if str(f.get("path", "")).replace("/", "\\").casefold().endswith(normalized)]
        return matches
    for index, review in enumerate(records, 1):
        source = str(review.get("source", ""))
        matches = matching_files(source)
        source_ok = len(matches) == 1
        is_pdf = source_ok and matches[0].get("suffix") == ".pdf"
        page = review.get("page") if is_pdf else review.get("page", 1)
        page_ok = str(page).isdigit() and int(page) > 0
        if is_pdf and page_ok:
            known_pages = matches[0].get("pdf_pages", [])
            page_ok = any(str(p.get("page")) == str(page) for p in known_pages) if known_pages else True
        hash_ok = source_ok and (not review.get("sha256") or review.get("sha256") == matches[0].get("sha256"))
        findings = review.get("findings") or review.get("observations")
        ok = source_ok and page_ok and hash_ok and bool(findings)
        if ok:
            reviewed_paths.add(matches[0].get("path"))
        checks.append(_check(f"Visual source review {index}", ok, f"source={source}; page={page}; source_ok={source_ok}; page_ok={page_ok}; hash_ok={hash_ok}; findings_recorded={bool(findings)}"))
    observation_paths = set()
    for observation in observations:
        for match in matching_files(str(observation.get("source", ""))):
            observation_paths.add(match.get("path"))
    for file in files:
        required = file.get("visual_review_required") and (not observations or file.get("path") in observation_paths)
        if required:
            covered = file.get("path") in reviewed_paths
            checks.append(_check(f"Required visual review: {file.get('name')}", covered, "Each visual source used by target observations needs a valid source/page/finding record."))
    return checks


def svg_validation(svg_path: Path, graph, metadata):
    checks = []
    try:
        root = ET.parse(svg_path).getroot()
    except Exception as exc:
        return [_check("Editable SVG is well-formed", False, f"{type(exc).__name__}: {exc}")]
    elements = list(root.iter())
    ids = [element.get("id") for element in elements if element.get("id")]
    texts = [element for element in elements if element.tag.split("}")[-1] == "text"]
    layers = [element for element in elements if element.get("id", "").startswith("layer-")]
    kind = graph.get("kind") or graph.get("diagram_type") or "schematic"
    checks.append(_check("Editable SVG is well-formed", True, f"elements={len(elements)}"))
    checks.append(_check("SVG element IDs are unique", len(ids) == len(set(ids)), f"ids={len(ids)}"))
    checks.append(_check("SVG text remains editable", bool(texts), f"text_elements={len(texts)}"))
    if kind != "edit":
        checks.append(_check("SVG has semantic layers", len(layers) >= 5, f"layers={len(layers)}"))
    if kind not in ("chart", "edit"):
        nodes = ([node for panel in graph.get("panels") or [] for node in (panel.get("nodes") or panel.get("entities") or [])] if graph.get("panels") else (graph.get("nodes") or graph.get("entities") or []))
        missing = [str(n.get("id")) for n in nodes if not any(element.get("id") == f"node-{n.get('id')}" for element in elements)]
        checks.append(_check("Every entity maps to an SVG group", not missing, f"missing={missing}"))
        checks.append(_check("Every entity has an editable text label", len(texts) >= len(nodes), f"labels={len(texts)}, entities={len(nodes)}"))
        edges = (list(graph.get("edges") or graph.get("relations") or []) + [edge for panel in graph.get("panels") or [] for edge in (panel.get("edges") or panel.get("relations") or [])]) if graph.get("panels") else (graph.get("edges") or graph.get("relations") or [])
        by_id = {element.get("id"): element for element in elements if element.get("id")}
        missing_edges, mismatched_edges = [], []
        for index, edge in enumerate(edges, 1):
            eid = str(edge.get("id") or f"edge-{index}")
            group, path = by_id.get(f"edge-{eid}"), by_id.get(f"path-{eid}")
            if group is None or path is None:
                missing_edges.append(eid)
                continue
            expected = {
                "data-src": str(edge.get("src", edge.get("source"))),
                "data-dst": str(edge.get("dst", edge.get("target"))),
                "data-kind": str(edge.get("kind")),
                "data-direction": str(edge.get("direction")),
            }
            if any(group.get(key) != value for key, value in expected.items()) or path.get("fill") != "none":
                mismatched_edges.append(eid)
            if edge.get("kind") == "inhibit":
                direction = edge.get("direction")
                required_bars = []
                if direction in ("forward", "bidirectional"):
                    required_bars.append(f"inhibition-bar-{eid}")
                if direction in ("reverse", "bidirectional"):
                    required_bars.append(f"inhibition-bar-start-{eid}")
                if any(bar not in by_id for bar in required_bars):
                    mismatched_edges.append(eid)
            else:
                end_markers = {"activate": "arrow-activate", "bind": "arrow-bind", "modify": "arrow-modify", "transport": "arrow-transport", "contain": "arrow-contain", "sequence": "arrow-sequence"}
                start_markers = {"activate": "arrow-activate-start", "bind": "arrow-bind-start", "modify": "arrow-modify", "transport": "arrow-transport-start", "contain": "arrow-contain", "sequence": "arrow-sequence-start"}
                direction, kind_name = edge.get("direction"), edge.get("kind")
                if direction in ("forward", "bidirectional") and path.get("marker-end") != f"url(#{end_markers[kind_name]})":
                    mismatched_edges.append(eid)
                if direction in ("reverse", "bidirectional") and path.get("marker-start") != f"url(#{start_markers[kind_name]})":
                    mismatched_edges.append(eid)
        checks.append(_check("Every relationship maps to its SVG group and path", not missing_edges, f"missing={missing_edges}; relationships={len(edges)}"))
        checks.append(_check("Relationship SVG semantics match graph", not mismatched_edges, f"mismatched={sorted(set(mismatched_edges))}"))
    if kind == "chart":
        rendered = [item for item in metadata.get("data_map", []) if item.get("rendered")]
        missing = [item["mark"] for item in rendered if not any(element.get("id") == item["mark"] for element in elements)]
        checks.append(_check("Every rendered data mark maps to SVG", not missing, f"marks={len(rendered)}, missing={missing}"))
    if kind == "edit":
        checks.append(_check("Source-preserving edit operations resolved", not metadata.get("edit_errors"), metadata.get("edit_errors") or "all targets resolved"))
        checks.append(_check("Untouched source IDs remain present", not metadata.get("missing_source_ids"), metadata.get("missing_source_ids") or "all non-removed source IDs preserved"))
        checks.append(_check("No raster replacement was introduced", not metadata.get("raster_replacement_added"), "editable source elements retained"))
        checks.append(_check("Untouched source subtrees are semantically unchanged", not metadata.get("unexpected_diffs"), metadata.get("unexpected_diffs") or "no unexpected diffs"))
        checks.append(_check("Text runs and effective styles satisfy edit postconditions", not metadata.get("text_run_errors") and all(item.get("confirmed") for item in metadata.get("effective_styles") or []), {"text_run_errors": metadata.get("text_run_errors") or [], "effective_styles": metadata.get("effective_styles") or []}))
        source_path = Path(metadata.get("source_path", ""))
        source_unchanged = source_path.is_file() and hashlib.sha256(source_path.read_bytes()).hexdigest() == metadata.get("source_sha256")
        checks.append(_check("Original editable source remains unchanged", source_unchanged, str(source_path)))
    checks.append(_check("Node layout has no overlaps", not metadata.get("overlaps"), metadata.get("overlaps") or "none"))
    checks.append(_check("Text and nodes remain inside canvas", not metadata.get("overflows"), metadata.get("overflows") or "none"))
    return checks
