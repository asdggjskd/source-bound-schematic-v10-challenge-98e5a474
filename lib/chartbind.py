"""Compile explicit chart-to-table bindings without interpreting the science.

``compile_chart_bindings(graph, manifest)`` inspects ``graph.chart.binding``
and each ``panel.chart.binding`` on chart graphs.  A panel binding overrides
an inherited graph binding; a panel with no applicable binding (or an explicit
null binding) is left completely untouched.  Bound panels receive a newly compiled
``series`` list.  Existing series objects with matching ids are used only as
style/metadata templates; their rows and evidence are replaced.

Bindings select physical table rows and name every scientific role explicitly.
The compiler does not infer error-bar or sample-size columns and performs no
statistical calculations.  Numeric strings become finite floats, categorical
x values remain strings, and empty/common NA cells become ``None``.  Invalid
numeric values and duplicate ``(panel, series, x)`` keys are reported.

The return value is ``(audit, errors)``.  ``audit`` is a list containing one
record per non-null binding.  Each record has ``panel``, ``source``,
``selected_rows``, ``compiled_series``, ``compiled_rows``, and
``consumed_cells``; ``selection`` additionally records whether all rows were
selected by default or an explicit physical-row list was used, including the
requested list and selected/available spans.  ``consumed_cells`` is a list of
precise cell references with their binding role.  ``compiled_series`` is the
ordered id list and ``compiled_rows`` counts generated series rows (so wide
layouts with several series count each series row).

Compilation is atomic per panel: if a binding reports an error, that panel's
previous series are retained, while other panels can still compile.  The audit
record then has ``status == "error"`` and zero compiled counts.  In long
layout, ``series.order`` ranks observed categories; unlisted categories are
retained in first-appearance order rather than silently discarded.

Integer column selectors are one-based physical columns.  Their evidence uses
the stable field name ``column_N`` (and their raw physical cell), as required
for the subsequent caseio compatibility layer.  No files are read or written.
"""
from __future__ import annotations

import math


_MISSING = frozenset({"", "na", "n/a", "#na", "#n/a", "nan", "<na>", "null", "none"})
_OPTIONAL_ROLES = ("err", "err_minus", "err_plus", "n")


def _quote(value):
    """Return the complete raw cell as an evidence quote."""
    if value is None:
        return ""
    return value if isinstance(value, str) else str(value)


def _missing(value):
    return value is None or (
        isinstance(value, str) and value.strip().casefold() in _MISSING
    )


def _parse_value(value, role):
    """Parse a cell, returning ``(value, error_reason)``.

    Only x may be categorical.  The caller supplies the role; no role is
    inferred from a header or from neighboring values.
    """
    if _missing(value):
        return None, None
    if isinstance(value, str):
        try:
            number = float(value.strip())
        except ValueError:
            if role == "x":
                return value, None
            return None, "expected a finite number"
        if not math.isfinite(number):
            return None, "non-finite numeric value"
        return number, None
    if isinstance(value, bool):
        if role == "x":
            return str(value), None
        return None, "expected a finite number, got a boolean"
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        if role == "x":
            return str(value), None
        return None, "expected a finite number"
    if not math.isfinite(number):
        return None, "non-finite numeric value"
    return number, None


def _x_key(value):
    """Type-aware key used solely for duplicate source-point detection."""
    if value is None:
        return ("null", None)
    if isinstance(value, float):
        return ("number", value)
    return ("category", value)


def _span(rows):
    if not rows:
        return None
    return [min(rows), max(rows)]


def _find_table(manifest, binding):
    source = binding.get("source")
    if not isinstance(source, str) or not source:
        return None, "binding.source must be a non-empty exact table source string."
    candidates = []
    for table in manifest.get("tables", []):
        if not isinstance(table, dict):
            continue
        if source == table.get("source") or source == table.get("source_path"):
            candidates.append(table)
    sheet_supplied = binding.get("sheet") is not None
    if sheet_supplied:
        sheet = binding.get("sheet")
        candidates = [table for table in candidates if table.get("sheet") == sheet]
    if not candidates:
        available = [
            {"source": table.get("source"), "sheet": table.get("sheet")}
            for table in manifest.get("tables", [])
            if isinstance(table, dict)
        ]
        return None, (
            f"table source={source!r}, sheet={binding.get('sheet')!r} was not found; "
            f"available source/sheet pairs: {available!r}."
        )
    if not sheet_supplied and len(candidates) != 1:
        sheets = [table.get("sheet") for table in candidates]
        return None, (
            f"table source={source!r} is ambiguous across sheets {sheets!r}; "
            "binding.sheet is required."
        )
    if len(candidates) != 1:
        return None, f"table source={source!r}, sheet={binding.get('sheet')!r} is ambiguous."
    table = candidates[0]
    if not isinstance(table.get("columns"), list):
        return None, f"table source={source!r} has no valid columns list."
    if not isinstance(table.get("rows"), list):
        return None, f"table source={source!r} has no valid rows list."
    return table, None


def _select_records(table, binding):
    """Select records in manifest/source order, never in request-list order."""
    errors = []
    records_by_row = {}
    source_order = []
    for index, record in enumerate(table.get("rows", []), 1):
        if not isinstance(record, dict):
            errors.append(f"table data record {index} is not an object.")
            continue
        row = record.get("row")
        if not isinstance(row, int) or isinstance(row, bool) or row < 1:
            errors.append(f"table data record {index} has invalid physical row {row!r}.")
            continue
        if row in records_by_row:
            errors.append(f"table contains duplicate physical row {row}.")
            continue
        records_by_row[row] = record
        source_order.append(row)

    default_all = "rows" not in binding or binding.get("rows") is None
    requested = binding.get("rows")
    requested_rows = None
    requested_set = None
    missing_rows = []
    if default_all:
        selected = [records_by_row[row] for row in source_order]
    else:
        if not isinstance(requested, list):
            errors.append("binding.rows must be a list of one-based physical row integers.")
            requested = []
        requested_rows = list(requested)
        requested_set = set()
        for row in requested:
            if not isinstance(row, int) or isinstance(row, bool) or row < 1:
                errors.append(f"binding.rows contains invalid physical row {row!r}.")
                continue
            requested_set.add(row)
        missing_rows = sorted(requested_set.difference(records_by_row))
        if missing_rows:
            errors.append(
                f"requested physical rows are absent from the table: {missing_rows}; "
                f"available rows: {source_order}."
            )
        selected = [records_by_row[row] for row in source_order if row in requested_set]

    selected_rows = [record["row"] for record in selected]
    selection = {
        "mode": "all_data_rows" if default_all else "explicit",
        "requested_rows": requested_rows,
        "available_rows": list(source_order),
        "available_row_span": _span(source_order),
        "selected_row_span": _span(selected_rows),
        "selected_row_count": len(selected_rows),
        "missing_rows": missing_rows,
    }
    return selected, selected_rows, selection, errors


def _resolve_column(columns, specification, role):
    if not isinstance(specification, dict) or "column" not in specification:
        return None, f"{role} must be an object containing a column selector."
    selector = specification["column"]
    if isinstance(selector, bool):
        return None, f"{role}.column must be an exact header string or a physical integer, not boolean."
    if isinstance(selector, int):
        if selector < 1 or selector > len(columns):
            return None, (
                f"{role}.column physical index {selector} is outside 1..{len(columns)}; "
                f"available headers: {columns!r}."
            )
        index = selector - 1
        return {
            "index": index,
            "field": f"column_{selector}",
            "header": columns[index],
            "by_header": False,
        }, None
    if isinstance(selector, str):
        matches = [index for index, header in enumerate(columns) if header == selector]
        if not matches:
            return None, (
                f"{role}.column header {selector!r} was not found (exact, case-sensitive match required); "
                f"available headers: {columns!r}."
            )
        if len(matches) != 1:
            return None, f"{role}.column header {selector!r} is ambiguous at physical columns {[i + 1 for i in matches]}."
        index = matches[0]
        return {
            "index": index,
            "field": selector,
            "header": columns[index],
            "by_header": True,
        }, None
    return None, f"{role}.column has unsupported selector {selector!r}; use an exact header or physical integer."


class _PanelCompiler:
    """Internal per-panel compiler; all public errors remain plain strings."""

    def __init__(self, panel_id, table, records, existing_series):
        self.panel_id = panel_id
        self.table = table
        self.records = records
        self.existing = {}
        for series in existing_series:
            if isinstance(series, dict) and series.get("id") is not None:
                self.existing.setdefault(str(series["id"]), series)
        self.errors = []
        self.consumed = []

    def error(self, message):
        self.errors.append(f"panel {self.panel_id!r}: {message}")

    def column(self, specification, role):
        column, error = _resolve_column(self.table.get("columns", []), specification, role)
        if error:
            self.error(error)
        return column

    def raw(self, record, column):
        # Always read the selected physical position. Header-derived dictionaries
        # may contain aliases such as column_N and must never change the binding.
        raw = record.get("raw")
        if isinstance(raw, (list, tuple)) and column["index"] < len(raw):
            return raw[column["index"]]
        cells = record.get("cells") or []
        if column["index"] < len(cells):
            return cells[column["index"]].get("value")
        return None

    def evidence(self, record, column, raw):
        return {
            "source": self.table.get("source"),
            "sheet": self.table.get("sheet"),
            "row": record["row"],
            "field": f"column_{column['index'] + 1}",
            "physical_column": column["index"] + 1,
            "quote": _quote(raw),
        }

    def consume(self, evidence, column, role, series_id):
        item = dict(evidence)
        item.update({
            "physical_column": column["index"] + 1,
            "role": role,
            "series": series_id,
        })
        self.consumed.append(item)

    def cell(self, record, column, role, series_id):
        raw = self.raw(record, column)
        evidence = self.evidence(record, column, raw)
        self.consume(evidence, column, role, series_id)
        value, reason = _parse_value(value=raw, role=role)
        if reason:
            self.error(
                f"series {series_id!r}, physical row {record['row']}, role {role}, "
                f"column {column['field']!r}: {reason}; raw cell {_quote(raw)!r}."
            )
        return value, evidence

    def header_evidence(self, column, series_id):
        raw = column["header"]
        evidence = {
            "source": self.table.get("source"),
            "sheet": self.table.get("sheet"),
            "row": (self.table.get("header") or {}).get("row", 1),
            "field": f"column_{column['index'] + 1}",
            "physical_column": column["index"] + 1,
            "quote": _quote(raw),
        }
        self.consume(evidence, column, "series", series_id)
        return evidence

    def series_template(self, series_id, name, specification=None):
        template = dict(self.existing.get(series_id, {}))
        template.pop("rows", None)
        template.pop("evidence", None)
        template["id"] = series_id
        template["name"] = name
        # Styling may be kept in the manual series template.  These two common
        # style keys are also accepted on a wide binding without interpreting them.
        if isinstance(specification, dict):
            for key in ("color", "marker"):
                if key in specification:
                    template[key] = specification[key]
        return template

    @staticmethod
    def check_duplicate(seen, value, row, series_id, error):
        key = _x_key(value)
        if key in seen:
            error(
                f"series {series_id!r}: duplicate (panel, series, x) key for x={value!r}; "
                f"physical rows {seen[key]} and {row}."
            )
        else:
            seen[key] = row

    def wide(self, binding):
        x_column = self.column(binding.get("x"), "x")
        specifications = binding.get("series")
        if not isinstance(specifications, list):
            self.error("wide binding.series must be a list.")
            return []

        prepared = []
        seen_ids = set()
        for index, specification in enumerate(specifications, 1):
            if not isinstance(specification, dict):
                self.error(f"wide binding.series item {index} must be an object.")
                continue
            raw_id = specification.get("id")
            if raw_id is None or str(raw_id) == "":
                self.error(f"wide binding.series item {index} requires a non-empty id.")
                raw_id = f"series-{index}"
            series_id = str(raw_id)
            if series_id in seen_ids:
                self.error(f"wide binding contains duplicate series id {series_id!r}.")
            seen_ids.add(series_id)
            name = str(specification.get("name") if specification.get("name") is not None else series_id)
            series = self.series_template(series_id, name, specification)
            y_column = self.column(specification.get("y"), f"series {series_id!r}.y")
            optional_columns = {}
            for role in _OPTIONAL_ROLES:
                if role in specification and specification.get(role) is not None:
                    optional_columns[role] = self.column(
                        specification.get(role), f"series {series_id!r}.{role}"
                    )
            if y_column is not None:
                series["evidence"] = self.header_evidence(y_column, series_id)
            prepared.append((series_id, series, y_column, optional_columns))

        for series_id, series, y_column, optional_columns in prepared:
            rows = []
            seen_x = {}
            if x_column is None or y_column is None:
                series["rows"] = rows
                continue
            for record in self.records:
                x_value, x_evidence = self.cell(record, x_column, "x", series_id)
                y_value, y_evidence = self.cell(record, y_column, "y", series_id)
                evidence = {"x": x_evidence, "y": y_evidence}
                row = {"x": x_value, "y": y_value, "evidence": evidence}
                for role, column in optional_columns.items():
                    if column is None:
                        continue
                    value, cell_evidence = self.cell(record, column, role, series_id)
                    row[role] = value
                    evidence[role] = cell_evidence
                self.check_duplicate(seen_x, x_value, record["row"], series_id, self.error)
                rows.append(row)
            series["rows"] = rows
        return [series for _, series, _, _ in prepared]

    def long(self, binding):
        x_column = self.column(binding.get("x"), "x")
        series_specification = binding.get("series")
        if not isinstance(series_specification, dict):
            self.error("long binding.series must be an object containing column and optional order.")
            return []
        category_column = self.column(series_specification, "series")
        y_column = self.column(binding.get("y"), "y")
        optional_columns = {}
        for role in _OPTIONAL_ROLES:
            if role in binding and binding.get(role) is not None:
                optional_columns[role] = self.column(binding.get(role), role)
        order = series_specification.get("order")
        order_names = []
        if order is not None:
            if not isinstance(order, list):
                self.error("long binding.series.order must be a list of category values.")
                order = None
            else:
                seen_order = set()
                for value in order:
                    if isinstance(value, (dict, list)):
                        self.error(f"long binding.series.order contains non-scalar category {value!r}.")
                        continue
                    name = _quote(value)
                    if name in seen_order:
                        self.error(f"long binding.series.order contains duplicate category {name!r}.")
                    seen_order.add(name)
                    order_names.append(name)
        if x_column is None or category_column is None or y_column is None:
            return []

        by_category = {}
        first_appearance = []
        seen_x = {}
        for record in self.records:
            raw_category = self.raw(record, category_column)
            category_evidence = self.evidence(record, category_column, raw_category)
            provisional_name = None if _missing(raw_category) else _quote(raw_category)
            self.consume(category_evidence, category_column, "series", provisional_name)
            if provisional_name is None:
                self.error(
                    f"physical row {record['row']}: the long series category is missing; "
                    "the record cannot be assigned to a series."
                )
                continue
            series_id = provisional_name
            if series_id not in by_category:
                series = self.series_template(series_id, series_id)
                series["evidence"] = category_evidence
                series["rows"] = []
                by_category[series_id] = series
                first_appearance.append(series_id)
            series = by_category[series_id]

            x_value, x_evidence = self.cell(record, x_column, "x", series_id)
            y_value, y_evidence = self.cell(record, y_column, "y", series_id)
            evidence = {"x": x_evidence, "y": y_evidence}
            row = {"x": x_value, "y": y_value, "evidence": evidence}
            for role, column in optional_columns.items():
                if column is None:
                    continue
                value, cell_evidence = self.cell(record, column, role, series_id)
                row[role] = value
                evidence[role] = cell_evidence
            duplicate_seen = seen_x.setdefault(series_id, {})
            self.check_duplicate(duplicate_seen, x_value, record["row"], series_id, self.error)
            series["rows"].append(row)

        ranked = [name for name in order_names if name in by_category]
        ranked_set = set(ranked)
        ranked.extend(name for name in first_appearance if name not in ranked_set)
        return [by_category[name] for name in ranked]


def resolve_panel_chart(graph, panel):
    """Merge chart configuration without discarding inherited axis fields."""
    chart = dict(graph.get("chart") or {})
    local = panel.get("chart") or {} if panel is not graph else {}
    base_axes = chart.get("axes") or {}
    local_axes = local.get("axes") or {}
    chart.update({key: value for key, value in local.items() if key != "axes"})
    if base_axes or local_axes:
        chart["axes"] = {
            axis: {**(base_axes.get(axis) or {}), **(local_axes.get(axis) or {})}
            for axis in set(base_axes) | set(local_axes)
        }
    return chart


def _effective_series(graph, panel):
    if panel is graph:
        value = graph.get("series")
    elif panel.get("series") is not None:
        value = panel.get("series")
    else:
        value = graph.get("series")
    if value is None:
        return [], None
    if not isinstance(value, list):
        return [], "effective series must be a list when a binding is present."
    return value, None


def compile_chart_bindings(graph, manifest):
    """Compile all explicit bindings on a chart graph in place.

    Parameters are the graph IR and the caseio-style manifest containing
    ``tables``.  The function returns ``(audit, errors)`` as detailed in the
    module docstring.  Non-chart graphs and panels without an applicable
    binding are deliberate no-ops.  Errors are descriptive strings rather than
    exceptions for malformed bindings or source values.
    """
    audit, errors = [], []
    if not isinstance(graph, dict):
        return audit, ["graph must be an object."]
    if graph.get("kind") != "chart":
        return audit, errors
    if not isinstance(manifest, dict) or not isinstance(manifest.get("tables"), list):
        return audit, ["manifest.tables must be a list."]

    graph_chart = graph.get("chart") if isinstance(graph.get("chart"), dict) else {}
    graph_binding = graph_chart.get("binding")
    raw_panels = graph.get("panels")
    if raw_panels is not None and not isinstance(raw_panels, list):
        return audit, ["graph.panels must be a list when present."]
    panels = raw_panels if raw_panels else [graph]

    for panel_index, panel in enumerate(panels, 1):
        if not isinstance(panel, dict):
            errors.append(f"panel {panel_index} must be an object; binding was not compiled.")
            continue
        panel_id = str(panel.get("id") or f"panel-{panel_index}")
        if panel is graph:
            panel_chart = graph_chart
        else:
            panel_chart = panel.get("chart") if isinstance(panel.get("chart"), dict) else {}
        binding = panel_chart["binding"] if "binding" in panel_chart else graph_binding
        if binding is None:
            continue

        record = {
            "panel": panel_id,
            "source": binding.get("source") if isinstance(binding, dict) else None,
            "sheet": binding.get("sheet") if isinstance(binding, dict) else None,
            "layout": binding.get("layout") if isinstance(binding, dict) else None,
            "selected_rows": [],
            "compiled_series": [],
            "compiled_rows": 0,
            "consumed_cells": [],
            "selection": None,
            "status": "error",
        }
        audit.append(record)
        if not isinstance(binding, dict):
            message = f"panel {panel_id!r}: binding must be an object or null."
            errors.append(message)
            record["errors"] = [message]
            record["error_count"] = 1
            continue

        table, table_error = _find_table(manifest, binding)
        if table_error:
            message = f"panel {panel_id!r}: {table_error}"
            errors.append(message)
            record["errors"] = [message]
            record["error_count"] = 1
            continue
        record["source"] = table.get("source")
        record["sheet"] = table.get("sheet")

        records, selected_rows, selection, selection_errors = _select_records(table, binding)
        record["selected_rows"] = selected_rows
        record["selection"] = selection
        existing, series_error = _effective_series(graph, panel)
        local_errors = [f"panel {panel_id!r}: {message}" for message in selection_errors]
        if series_error:
            local_errors.append(f"panel {panel_id!r}: {series_error}")

        compiler = _PanelCompiler(panel_id, table, records, existing)
        layout = binding.get("layout")
        layout = layout.casefold() if isinstance(layout, str) else layout
        record["layout"] = layout
        if layout == "wide":
            compiled = compiler.wide(binding)
        elif layout == "long":
            compiled = compiler.long(binding)
        else:
            compiler.error("binding.layout must be exactly 'wide' or 'long'.")
            compiled = []
        local_errors.extend(compiler.errors)
        record["consumed_cells"] = compiler.consumed
        record["consumed_cell_count"] = len(compiler.consumed)

        if local_errors:
            # De-duplicate repeated messages while retaining their first order.
            local_errors = list(dict.fromkeys(local_errors))
            errors.extend(local_errors)
            record["errors"] = local_errors
            record["error_count"] = len(local_errors)
            continue

        if panel is graph:
            graph["series"] = compiled
        else:
            panel["series"] = compiled
        record["compiled_series"] = [str(series.get("id")) for series in compiled]
        record["compiled_rows"] = sum(len(series.get("rows", [])) for series in compiled)
        record["compiled_rows_by_series"] = {
            str(series.get("id")): len(series.get("rows", [])) for series in compiled
        }
        record["status"] = "compiled"
        record["error_count"] = 0

    return audit, errors
