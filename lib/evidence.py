"""Evidence extraction and exact source-location checks."""
from __future__ import annotations

from decimal import Decimal, InvalidOperation
from pathlib import Path
import re

from .caseio import norm_text
from .chartbind import resolve_panel_chart


def as_evidence_list(value):
    if value is None:
        return []
    if isinstance(value, list):
        return [v for v in value if isinstance(v, dict)]
    return [value] if isinstance(value, dict) else []


def _base_item(evidence, claim, element_id, element_type, role="claim", label=None, value=None, **context):
    item = dict(evidence)
    item.update({"claim": claim, "element_id": element_id, "element_type": element_type, "role": role})
    item.update(context)
    if label is not None:
        item["label"] = str(label)
    if value is not None:
        item["value"] = value
    if "source" not in item and isinstance(item.get("file"), str):
        item["source"] = item["file"]
    if "field" not in item and isinstance(item.get("column"), str):
        item["field"] = item["column"]
    if "paragraph" not in item and "para_id" in item:
        item["paragraph"] = item["para_id"]
    return item


def _axis_display(chart, axis):
    axes = chart.get("axes") or {}
    label = str(chart.get(f"{axis}_label") or (axes.get(axis) or {}).get("label") or "")
    unit = str(chart.get(f"{axis}_unit") or (axes.get(axis) or {}).get("unit") or "")
    return f"{label} ({unit})" if label and unit and unit not in label else label or unit


def _panel_series(graph, panel):
    return panel.get("series") if panel.get("series") is not None else graph.get("series") or []


def _panel_annotations(graph, panel):
    return panel.get("annotations") if panel.get("annotations") is not None else graph.get("annotations") or []


def collect_evidence(graph):
    items = []
    kind = graph.get("kind") or graph.get("diagram_type") or "schematic"
    if kind == "edit":
        for index, operation in enumerate(graph.get("edit", {}).get("operations", []), 1):
            eid = str(operation.get("id") or f"operation-{index}")
            claim = f"SVG edit {operation.get('op', operation.get('action', 'change'))} on {operation.get('target', 'missing target')}"
            replacement = operation.get("value", operation.get("text")) if (operation.get("op") or operation.get("action")) in ("set_text", "rename") else None
            for evidence in as_evidence_list(operation.get("evidence")):
                items.append(_base_item(evidence, claim, eid, "edit_operation", label=str(replacement) if replacement is not None else None))
        return items
    if kind == "chart":
        for panel_index, panel in enumerate(graph.get("panels") or [graph]):
            panel_id = str(panel.get("id") or f"panel-{panel_index + 1}")
            chart = resolve_panel_chart(graph, panel)
            for axis in ("x", "y"):
                for evidence in as_evidence_list(chart.get(f"{axis}_evidence")):
                    items.append(_base_item(evidence, f"{axis}-axis label/unit for {panel_id}", f"{panel_id}:{axis}", "axis", axis, label=_axis_display(chart, axis)))
            for series_index, series in enumerate(_panel_series(graph, panel), 1):
                sid = str(series.get("id") or f"series-{series_index}")
                series_key = f"{panel_id}/{sid}"
                for evidence in as_evidence_list(series.get("evidence")):
                    items.append(_base_item(evidence, f"legend series {series.get('name', sid)} in {panel_id}", series_key, "series", label=series.get("name")))
                for row_index, row in enumerate(series.get("rows") or [], 1):
                    rid = f"{series_key}/row-{row_index}"
                    evidence_value = row.get("evidence")
                    per_field = isinstance(evidence_value, dict) and any(k in evidence_value for k in ("x", "y", "err", "err_minus", "err_plus", "n")) and "quote" not in evidence_value
                    for role in ("x", "y", "err", "err_minus", "err_plus", "n"):
                        if role not in row:
                            continue
                        source_items = as_evidence_list(evidence_value.get(role)) if per_field else as_evidence_list(evidence_value)
                        for evidence in source_items:
                            items.append(_base_item(evidence, f"{role} value in {rid}", f"{rid}:{role}", "data", role, value=row.get(role), missing_value=row.get(role) is None))
            for annotation_index, annotation in enumerate(_panel_annotations(graph, panel), 1):
                aid = str(annotation.get("id") or f"annotation-{annotation_index}")
                for evidence in as_evidence_list(annotation.get("evidence")):
                    items.append(_base_item(evidence, f"annotation {annotation.get('text', aid)}", f"{panel_id}/{aid}", "annotation", label=annotation.get("text")))
        return items
    if graph.get("panels"):
        for panel_index, panel in enumerate(graph.get("panels") or [], 1):
            pid = str(panel.get("id") or f"panel-{panel_index}")
            if panel.get("title"):
                for evidence in as_evidence_list(panel.get("evidence")):
                    items.append(_base_item(evidence, f"panel title {panel.get('title')}", f"{pid}:title", "panel", label=panel.get("title")))
            for node in panel.get("nodes") or panel.get("entities") or []:
                nid = str(node.get("id", ""))
                label = node.get("label", node.get("name", ""))
                for evidence in as_evidence_list(node.get("evidence")):
                    items.append(_base_item(evidence, f"scientific entity {label}", nid, "entity", label=label, panel_id=pid))
            for zone in panel.get("zones") or []:
                zid = f"{pid}/{zone.get('id', '')}"
                label = zone.get("label", zone.get("id", ""))
                for evidence in as_evidence_list(zone.get("evidence")):
                    items.append(_base_item(evidence, f"compartment {label}", zid, "entity", label=label, panel_id=pid))
            for edge_index, edge in enumerate(panel.get("edges") or panel.get("relations") or [], 1):
                eid = str(edge.get("id") or f"edge-{panel_index}-{edge_index}")
                src, dst = edge.get("src", edge.get("source")), edge.get("dst", edge.get("target"))
                direction = edge.get("direction") or ("bidirectional" if edge.get("kind") == "bind" else "forward")
                arrow = "<->" if direction == "bidirectional" else "<-" if direction == "reverse" else "->"
                claim = f"relationship {src} {arrow} {dst}; kind={edge.get('kind', 'missing')}"
                for evidence in as_evidence_list(edge.get("evidence")):
                    items.append(_base_item(evidence, claim, eid, "relationship", src=str(src), dst=str(dst), relation_kind=edge.get("kind"), direction=direction, panel_id=pid))
            for annotation_index, annotation in enumerate(panel.get("annotations") or [], 1):
                aid = str(annotation.get("id") or f"annotation-{panel_index}-{annotation_index}")
                for evidence in as_evidence_list(annotation.get("evidence")):
                    items.append(_base_item(evidence, f"annotation {annotation.get('text', aid)}", aid, "annotation", label=annotation.get("text")))
        for index, edge in enumerate(graph.get("edges") or graph.get("relations") or [], 1):
            eid = str(edge.get("id") or f"cross-edge-{index}")
            src, dst = edge.get("src", edge.get("source")), edge.get("dst", edge.get("target"))
            direction = edge.get("direction") or ("bidirectional" if edge.get("kind") == "bind" else "forward")
            arrow = "<->" if direction == "bidirectional" else "<-" if direction == "reverse" else "->"
            claim = f"relationship {src} {arrow} {dst}; kind={edge.get('kind', 'missing')}"
            for evidence in as_evidence_list(edge.get("evidence")):
                items.append(_base_item(evidence, claim, eid, "relationship", src=str(src), dst=str(dst), relation_kind=edge.get("kind"), direction=direction, panel_id=None))
        for index, annotation in enumerate(graph.get("annotations") or [], 1):
            aid = str(annotation.get("id") or f"annotation-{index}")
            for evidence in as_evidence_list(annotation.get("evidence")):
                items.append(_base_item(evidence, f"annotation {annotation.get('text', aid)}", aid, "annotation", label=annotation.get("text")))
        return items
    for node in graph.get("nodes") or graph.get("entities") or []:
        nid = str(node.get("id", ""))
        label = node.get("label", node.get("name", ""))
        for evidence in as_evidence_list(node.get("evidence")):
            items.append(_base_item(evidence, f"scientific entity {label}", nid, "entity", label=label))
    for zone in graph.get("zones") or []:
        zid = str(zone.get("id", ""))
        label = zone.get("label", zid)
        for evidence in as_evidence_list(zone.get("evidence")):
            items.append(_base_item(evidence, f"compartment {label}", zid, "entity", label=label))
    for index, edge in enumerate(graph.get("edges") or graph.get("relations") or [], 1):
        eid = str(edge.get("id") or f"edge-{index}")
        src, dst = edge.get("src", edge.get("source")), edge.get("dst", edge.get("target"))
        direction = edge.get("direction") or ("bidirectional" if edge.get("kind") == "bind" else "forward")
        arrow = "<->" if direction == "bidirectional" else "<-" if direction == "reverse" else "->"
        claim = f"relationship {src} {arrow} {dst}; kind={edge.get('kind', 'missing')}"
        for evidence in as_evidence_list(edge.get("evidence")):
            items.append(_base_item(evidence, claim, eid, "relationship", src=str(src), dst=str(dst), relation_kind=edge.get("kind"), direction=direction, panel_id=None))
    for index, annotation in enumerate(graph.get("annotations") or [], 1):
        aid = str(annotation.get("id") or f"annotation-{index}")
        for evidence in as_evidence_list(annotation.get("evidence")):
            items.append(_base_item(evidence, f"annotation {annotation.get('text', aid)}", aid, "annotation", label=annotation.get("text")))
    return items


def _same_source(item_source, segment_source, segment_path=None):
    if not item_source:
        return False
    item = str(item_source).replace("/", "\\").strip().casefold()
    if segment_path and ("\\" in item or ":" in item):
        actual = str(segment_path).replace("/", "\\").casefold()
        return actual == item or actual.endswith("\\" + item.lstrip("\\"))
    return Path(str(item_source)).name.casefold() == Path(str(segment_source)).name.casefold()


def _locator_matches(evidence, segment):
    for key in ("page", "paragraph", "para_id"):
        if key in evidence and evidence[key] is not None:
            segment_key = "paragraph" if key == "para_id" else key
            if segment_key not in segment or str(segment[segment_key]) != str(evidence[key]):
                return False
    return True


def _numeric_in_quote(value, quote):
    if value is None or isinstance(value, bool):
        return None
    try:
        wanted = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None
    text = norm_text(quote)
    for token in re.findall(r"(?<![\w.])[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?", text):
        try:
            if Decimal(token) == wanted:
                return True
        except InvalidOperation:
            pass
    return False


def _category_in_quote(value, quote, exact_cell):
    wanted = norm_text(value).casefold()
    haystack = norm_text(quote).casefold()
    if exact_cell:
        return wanted == haystack
    return bool(re.search(r"(?<![\w])" + re.escape(wanted) + r"(?![\w])", haystack))


def _source_is_unambiguous(item, manifest):
    source = item.get("source")
    same_basename = [f for f in manifest.get("files", []) if Path(str(source)).name.casefold() == Path(f.get("name")).name.casefold()]
    if not same_basename:
        return True
    matches = [f for f in same_basename if _same_source(source, f.get("name"), f.get("path"))]
    return len(matches) == 1


def check_evidence_item(item, manifest):
    quote = item.get("quote")
    result = {"source_match": False, "label_match": None, "value_match": None, "detail": ""}
    if not item.get("source"):
        result["detail"] = "Evidence source is required; whole-material wildcard matching is disabled."
        return result
    missing_data = item.get("element_type") == "data" and item.get("missing_value")
    if not isinstance(quote, str) or (not quote.strip() and not missing_data):
        result["detail"] = "Evidence quote is empty."
        return result
    if not _source_is_unambiguous(item, manifest):
        result["detail"] = "Source basename is ambiguous; provide the exact input path."
        return result
    normalized_quote = norm_text(quote)
    matched_context = None
    is_table = any(k in item for k in ("row", "field", "column"))
    if is_table:
        if item.get("row") is None:
            result["detail"] = "A physical table row is required; column-only wildcard matching is disabled."
            return result
        if item.get("element_type") == "data" and not (item.get("field") or item.get("column")):
            result["detail"] = "Plotted data require an exact row and column; whole-row numeric borrowing is disabled."
            return result
        for table in manifest.get("tables", []):
            if not _same_source(item.get("source"), table.get("source"), table.get("source_path")):
                continue
            if item.get("sheet") and item.get("sheet") != table.get("sheet"):
                continue
            rows = [r for r in table.get("rows", []) if str(r.get("row")) == str(item["row"])]
            if table.get("header") and str(table["header"].get("row")) == str(item["row"]):
                rows.insert(0, table["header"])
            field = item.get("field") or item.get("column")
            physical_column = item.get("physical_column")
            for row in rows:
                if physical_column is not None:
                    cells = row.get("cells") or []
                    try:
                        index = int(physical_column) - 1
                    except (TypeError, ValueError):
                        continue
                    if index < 0 or index >= len(cells):
                        continue
                    haystack = str(cells[index].get("value", ""))
                elif field:
                    if field not in row.get("values", {}):
                        continue
                    haystack = str(row["values"][field])
                else:
                    haystack = ", ".join(str(v) for v in row.get("raw", []))
                quote_matches = normalized_quote == norm_text(haystack) if field else (normalized_quote == norm_text(haystack) or normalized_quote in norm_text(haystack))
                if quote_matches:
                    result["source_match"] = True
                    matched_context = haystack
                    break
            if result["source_match"]:
                break
    else:
        if not any(item.get(k) is not None for k in ("page", "paragraph", "para_id")):
            result["detail"] = "A page or paragraph locator is required; whole-file wildcard matching is disabled."
            return result
        for segment in manifest.get("segments", []):
            if not _same_source(item.get("source"), segment.get("source"), segment.get("source_path")):
                continue
            if not _locator_matches(item, segment):
                continue
            if normalized_quote in norm_text(segment.get("text")):
                result["source_match"] = True
                matched_context = segment.get("text")
                break
    if item.get("label") is not None:
        result["label_match"] = norm_text(item["label"]).casefold() in normalized_quote.casefold()
    if item.get("element_type") == "data":
        role = item.get("role")
        value_context = matched_context if matched_context is not None else quote
        if item.get("missing_value"):
            result["value_match"] = norm_text(value_context).strip().casefold() in {"", "na", "n/a", "#na", "#n/a", "nan", "<na>", "null", "none"}
        elif role in ("y", "err", "err_minus", "err_plus", "n"):
            quoted_value = _numeric_in_quote(item.get("value"), quote)
            context_value = _numeric_in_quote(item.get("value"), value_context)
            result["value_match"] = quoted_value if value_context == quote else bool(quoted_value and context_value)
        elif role == "x":
            value = item.get("value")
            numeric_x = isinstance(value, (int, float)) and not isinstance(value, bool) or bool(re.fullmatch(r"[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?", str(value)))
            if numeric_x:
                quoted_value = _numeric_in_quote(value, quote)
                context_value = _numeric_in_quote(value, value_context)
                result["value_match"] = quoted_value if value_context == quote else bool(quoted_value and context_value)
            else:
                result["value_match"] = _category_in_quote(value, value_context, bool(item.get("field") or item.get("column")))
    if not result["source_match"]:
        result["detail"] = "Quote was not found at the stated source and precise locator."
    elif result["label_match"] is False:
        result["detail"] = "Display label/unit does not occur in its evidence quote (case/whitespace-insensitive check)."
    elif result["value_match"] is False:
        result["detail"] = "Plotted value does not equal the raw value in its evidence quote."
    else:
        result["detail"] = "Quote, precise locator, and displayed value match."
    return result


def check_visual_observation(item, graph, manifest):
    """Validate a compact observation reference without a fabricated text quote."""
    result = {"source_match": False, "label_match": None, "value_match": None, "observation_match": False, "detail": ""}
    observation_id = item.get("observation")
    records = [record for record in graph.get("visual_observations") or [] if str(record.get("id")) == str(observation_id)]
    if not observation_id or len(records) != 1:
        result["detail"] = "Evidence observation must reference one unique visual_observations ID."
        return result
    record = records[0]
    expected_panel = item.get("panel_id")
    source = record.get("source")
    item["source"] = source
    item["page"] = record.get("page")
    item["panel_id"] = record.get("panel_id", record.get("panel"))
    files = [file for file in manifest.get("files", []) if _same_source(source, file.get("name"), file.get("path"))]
    source_ok = len(files) == 1
    page_ok = source_ok and str(record.get("page", "")).isdigit() and int(record["page"]) > 0
    if source_ok and files[0].get("suffix") == ".pdf" and page_ok:
        pages = files[0].get("pdf_pages") or []
        page_ok = any(str(page.get("page")) == str(record.get("page")) for page in pages) if pages else str(record.get("page")).isdigit() and int(record["page"]) > 0
    findings_ok = bool(record.get("findings"))
    panel_ok = not expected_panel or (record.get("panel_id", record.get("panel")) is not None and str(record.get("panel_id", record.get("panel"))) == str(expected_panel))
    relation_ok = True
    label_match = None
    if item.get("element_type") == "relationship":
        relation_ok = (
            str(record.get("type", "connector")) in ("connector", "relationship")
            and str(record.get("src")) == str(item.get("src"))
            and str(record.get("dst")) == str(item.get("dst"))
            and str(record.get("kind", record.get("relation"))) == str(item.get("relation_kind"))
            and str(record.get("direction")) == str(item.get("direction"))
        )
    elif item.get("element_type") == "entity":
        label_match = norm_text(record.get("label", "")).casefold() == norm_text(item.get("label", "")).casefold()
        relation_ok = str(record.get("type", "entity")) in ("entity", "compartment", "label")
    result["label_match"] = label_match
    ok = source_ok and page_ok and findings_ok and panel_ok and relation_ok and label_match is not False
    result["source_match"] = source_ok and page_ok
    result["observation_match"] = ok
    result["detail"] = (
        "Visual observation source/page, panel, observed element and findings match."
        if ok else
        f"observation_id={observation_id}; source_ok={source_ok}; page_ok={page_ok}; findings={findings_ok}; panel_ok={panel_ok}; relation_ok={relation_ok}; label_match={label_match}"
    )
    return result


def _primary_source_ok(item, graph, manifest):
    target = graph.get("target") or {}
    primary = target.get("primary_sources") or graph.get("primary_sources") or []
    if not primary or item.get("element_type") not in ("entity", "relationship"):
        return True
    files = manifest.get("files", [])
    evidence_files = [file for file in files if _same_source(item.get("source"), file.get("name"), file.get("path"))]
    if len(evidence_files) != 1:
        return False
    evidence_path = Path(evidence_files[0].get("path", "")).resolve()
    for candidate in primary:
        primary_files = [file for file in files if _same_source(candidate, file.get("name"), file.get("path"))]
        if len(primary_files) == 1 and Path(primary_files[0].get("path", "")).resolve() == evidence_path:
            return True
    return False


def verify_all_evidence(graph, manifest):
    items = collect_evidence(graph)
    for item in items:
        if item.get("observation"):
            item.update(check_visual_observation(item, graph, manifest))
        else:
            item.update(check_evidence_item(item, manifest))
        if not _primary_source_ok(item, graph, manifest):
            item["source_match"] = False
            item["detail"] = "Scientific claim is not anchored in target.primary_sources."
    return items


def evidence_is_valid(item):
    return bool(item.get("source_match")) and item.get("label_match") is not False and item.get("value_match") is not False and item.get("observation_match") is not False
