"""Editable, source-bound SVG charts with stable series and mark provenance."""
from __future__ import annotations

import math
import re

from .chartbind import resolve_panel_chart
from .fonts import FontMetrics
from .svg import SVGBuilder, _line, _path, _rect, _text, esc, num


def _number(value):
    if value is None or isinstance(value, bool):
        return None
    try:
        result = float(value)
        return result if math.isfinite(result) else None
    except (TypeError, ValueError):
        return None


def _nice_number(value):
    if value <= 0:
        return 1.0
    exponent = math.floor(math.log10(value))
    fraction = value / (10 ** exponent)
    nice = 1 if fraction <= 1 else 2 if fraction <= 2 else 2.5 if fraction <= 2.5 else 5 if fraction <= 5 else 10
    return nice * 10 ** exponent


def _scale(values, include_zero=False, tick_count=6):
    values = [v for v in values if v is not None and math.isfinite(v)]
    if not values:
        values = [0.0, 1.0]
    low, high = min(values), max(values)
    if include_zero:
        low, high = min(0.0, low), max(0.0, high)
    if low == high:
        padding = abs(low) * 0.1 or 1.0
        low, high = low - padding, high + padding
    step = _nice_number((high - low) / max(2, tick_count - 1))
    nice_low = math.floor(low / step) * step
    nice_high = math.ceil(high / step) * step
    ticks, current = [], nice_low
    for _ in range(100):
        if current > nice_high + step * 0.01:
            break
        ticks.append(0.0 if abs(current) < step * 1e-10 else current)
        current += step
    return nice_low, nice_high, ticks


def _axis_spec(chart, axis):
    spec = dict((chart.get("axes") or {}).get(axis) or {})
    for key in ("label", "unit", "min", "max", "ticks"):
        if key not in spec and chart.get(f"{axis}_{key}") is not None:
            spec[key] = chart[f"{axis}_{key}"]
    return spec


def _resolve_axis(values, spec, include_zero=False):
    low, high, ticks = _scale(values, include_zero=include_zero)
    if _number(spec.get("min")) is not None:
        low = _number(spec["min"])
    if _number(spec.get("max")) is not None:
        high = _number(spec["max"])
    if spec.get("ticks") is not None:
        ticks = [_number(value) for value in spec["ticks"]]
    return low, high, ticks


def _interpolate(value, low, high, start, end, reverse=False):
    if high == low:
        return (start + end) / 2
    ratio = (float(value) - low) / (high - low)
    if reverse:
        ratio = 1 - ratio
    return start + ratio * (end - start)


def _tick(value):
    if abs(value) >= 10000 or (abs(value) < 0.001 and value != 0):
        return f"{value:.2e}"
    return f"{value:.6f}".rstrip("0").rstrip(".")


def _safe(value):
    value = re.sub(r"[^A-Za-z0-9_.-]+", "-", str(value)).strip("-")
    return value or "item"


def _axis_label(chart, axis):
    spec = _axis_spec(chart, axis)
    label = str(chart.get(f"{axis}_label") or spec.get("label") or "")
    unit = str(chart.get(f"{axis}_unit") or spec.get("unit") or "")
    return f"{label} ({unit})" if label and unit and unit not in label else label or unit


def _point_shape(mark_id, cx, cy, size, color, shape):
    if shape == "square":
        return _rect(cx - size, cy - size, 2 * size, 2 * size, id=mark_id, fill=color, stroke="white", stroke_width=0.8)
    if shape == "triangle":
        points = f"{num(cx)},{num(cy - size - 1)} {num(cx + size + 1)},{num(cy + size)} {num(cx - size - 1)},{num(cy + size)}"
        return f'<polygon id="{esc(mark_id)}" points="{points}" fill="{esc(color)}" stroke="white" stroke-width="0.8"/>'
    return f'<circle id="{esc(mark_id)}" cx="{num(cx)}" cy="{num(cy)}" r="{num(size)}" fill="{esc(color)}" stroke="white" stroke-width="0.8"/>'


def _series_styles(graph, panels, style):
    templates = {}
    for panel in panels:
        for index, series in enumerate(panel.get("series") if panel.get("series") is not None else graph.get("series") or [], 1):
            sid = str(series.get("id") or f"series-{index}")
            templates.setdefault(sid, series)
    ordered = sorted(templates)
    return {
        sid: {
            "color": templates[sid].get("color") or style["palette"][ordered.index(sid) % len(style["palette"])],
            "marker": templates[sid].get("marker") or ("circle", "square", "triangle")[ordered.index(sid) % 3],
        }
        for sid in ordered
    }


def _error_bounds(row):
    symmetric = _number(row.get("err"))
    minus = _number(row.get("err_minus")) if row.get("err_minus") is not None else symmetric
    plus = _number(row.get("err_plus")) if row.get("err_plus") is not None else symmetric
    return minus or 0.0, plus or 0.0


def render_chart(graph, font, style):
    metrics = FontMetrics(font)
    panels = list(graph.get("panels") or [graph])
    canvas = graph.get("canvas") or {}
    multi = len(panels) > 1
    width = int(canvas.get("width") or (1600 if multi else style["canvas"]["width"]))
    columns = 2 if multi else 1
    rows_count = math.ceil(len(panels) / columns)
    height = int(canvas.get("height") or max(style["canvas"]["height"], 420 * rows_count + 120))
    builder = SVGBuilder(width, height, graph.get("title"), font["family"])
    builder.add("background", _rect(0, 0, width, height, id="canvas-background", fill="white"))
    title_offset = 74 if graph.get("title") else 20
    if graph.get("title"):
        builder.add("labels", _text(width / 2, 48, graph["title"], id="figure-heading", text_anchor="middle", font_size=style["font"]["title_size"], font_weight="bold"))
    grid_w, grid_h = width / columns, (height - title_offset - 20) / rows_count
    data_map, scales, overflows = [], [], []
    series_styles = _series_styles(graph, panels, style)
    for panel_index, panel in enumerate(panels):
        pid = str(panel.get("id") or f"panel-{panel_index + 1}")
        col, row = panel_index % columns, panel_index // columns
        px, py, pw, ph = col * grid_w, title_offset + row * grid_h, grid_w, grid_h
        chart = resolve_panel_chart(graph, panel)
        series_list = list(panel.get("series") if panel.get("series") is not None else graph.get("series") or [])
        chart_type = str(chart.get("type") or graph.get("chart_type") or "bar").casefold()
        if chart_type not in ("bar", "line", "scatter"):
            chart_type = "bar"
        panel_title = str(panel.get("title") or "") if multi else ""
        panel_label = str(panel.get("label") or (chr(65 + panel_index) if multi else ""))
        if panel_label:
            builder.add("labels", _text(px + 12, py + 28, panel_label, id=f"panel-label-{pid}", font_size=20, font_weight="bold"))
        if panel_title:
            builder.add("labels", _text(px + 46, py + 27, panel_title, id=f"panel-title-{pid}", font_size=17, font_weight="bold"))
        legend_x, legend_y, legend_rows = px + 88, py + 55, 1
        for series_index, series in enumerate(series_list):
            sid = str(series.get("id") or f"series-{series_index + 1}")
            name = str(series.get("name") or sid)
            color, shape = series_styles[sid]["color"], series_styles[sid]["marker"]
            item_width = metrics.width(name, 12) + 44
            if legend_x + item_width > px + pw - 24:
                legend_x, legend_y = px + 88, legend_y + 22
                legend_rows += 1
            if chart_type == "bar":
                builder.add("legend", _rect(legend_x, legend_y - 6, 24, 12, id=f"legend-swatch-{pid}-{sid}", fill=color, fill_opacity=0.88, stroke=color, stroke_width=0.8))
            else:
                builder.add("legend", _line(legend_x, legend_y, legend_x + 24, legend_y, id=f"legend-swatch-{pid}-{sid}", stroke=color, stroke_width=3 if chart_type == "line" else 0))
                builder.add("legend", _point_shape(f"legend-marker-{pid}-{sid}", legend_x + 12, legend_y, 4.5, color, shape))
            builder.add("legend", _text(legend_x + 31, legend_y + 4, name, id=f"legend-label-{pid}-{sid}", font_size=12))
            legend_x += item_width
        plot_left, plot_right = px + 88, px + pw - 32
        plot_top, plot_bottom = py + 76 + (legend_rows - 1) * 22, py + ph - 82
        if plot_bottom <= plot_top + 80:
            overflows.append(f"{pid}: insufficient plot height")
            plot_bottom = plot_top + 80
        all_rows = [(series, data_row) for series in series_list for data_row in series.get("rows", [])]
        y_values = []
        for _, data_row in all_rows:
            y = _number(data_row.get("y"))
            if y is not None:
                minus, plus = _error_bounds(data_row)
                y_values.extend([y - minus, y + plus])
        y_low, y_high, y_ticks = _resolve_axis(y_values, _axis_spec(chart, "y"), include_zero=chart_type == "bar")
        numeric_x = chart_type != "bar" and chart.get("x_scale") != "category"
        for _, data_row in all_rows:
            if data_row.get("x") is not None and _number(data_row.get("x")) is None:
                numeric_x = False
        categories = []
        if not numeric_x:
            for _, data_row in all_rows:
                category = str(data_row.get("x", ""))
                if category not in categories:
                    categories.append(category)
            if not categories:
                categories = [""]
            x_low, x_high, x_ticks = 0, max(1, len(categories) - 1), list(range(len(categories)))
        else:
            x_low, x_high, x_ticks = _resolve_axis([_number(data_row.get("x")) for _, data_row in all_rows], _axis_spec(chart, "x"))

        def ypix(value):
            return _interpolate(value, y_low, y_high, plot_top, plot_bottom, reverse=True)

        def xpix(value):
            if numeric_x:
                return _interpolate(value, x_low, x_high, plot_left, plot_right)
            index = categories.index(str(value)) if str(value) in categories else 0
            return plot_left + (index + 0.5) / len(categories) * (plot_right - plot_left)

        for tick_index, tick in enumerate(y_ticks):
            y = ypix(tick)
            builder.add("edges", _line(plot_left, y, plot_right, y, id=f"grid-{pid}-y-{tick_index}", stroke=style["colors"]["grid"], stroke_width=0.8))
            builder.add("labels", _text(plot_left - 10, y + 4, _tick(tick), id=f"tick-{pid}-y-{tick_index}", text_anchor="end", font_size=style["font"]["tick_size"]))
        builder.add("edges", _line(plot_left, plot_top, plot_left, plot_bottom, id=f"axis-{pid}-y", stroke="#53657A", stroke_width=1.2))
        builder.add("edges", _line(plot_left, plot_bottom, plot_right, plot_bottom, id=f"axis-{pid}-x", stroke="#53657A", stroke_width=1.2))
        if numeric_x:
            for tick_index, tick in enumerate(x_ticks):
                x = xpix(tick)
                builder.add("edges", _line(x, plot_bottom, x, plot_bottom + 5, id=f"tick-mark-{pid}-x-{tick_index}", stroke="#53657A", stroke_width=1))
                builder.add("labels", _text(x, plot_bottom + 23, _tick(tick), id=f"tick-{pid}-x-{tick_index}", text_anchor="middle", font_size=style["font"]["tick_size"]))
        else:
            spacing = (plot_right - plot_left) / len(categories)
            rotate = any(metrics.width(category, 11) > spacing * 0.9 for category in categories)
            for tick_index, category in enumerate(categories):
                x = xpix(category)
                attrs = {"id": f"tick-{pid}-x-{tick_index}", "font_size": 11, "text_anchor": "end" if rotate else "middle"}
                if rotate:
                    attrs["transform"] = f"rotate(-35 {num(x)} {num(plot_bottom + 24)})"
                builder.add("labels", _text(x, plot_bottom + 24, category, **attrs))
        x_label, y_label = _axis_label(chart, "x"), _axis_label(chart, "y")
        if x_label:
            builder.add("labels", _text((plot_left + plot_right) / 2, plot_bottom + 61, x_label, id=f"axis-label-{pid}-x", text_anchor="middle", font_size=14, font_weight="bold"))
        if y_label:
            builder.add("labels", _text(plot_left - 63, (plot_top + plot_bottom) / 2, y_label, id=f"axis-label-{pid}-y", text_anchor="middle", font_size=14, font_weight="bold", transform=f"rotate(-90 {num(plot_left - 63)} {num((plot_top + plot_bottom) / 2)})"))
        for series_index, series in enumerate(series_list):
            sid = str(series.get("id") or f"series-{series_index + 1}")
            color, shape = series_styles[sid]["color"], series_styles[sid]["marker"]
            line_segments, current_segment = [], []
            indexed_rows = list(enumerate(series.get("rows") or [], 1))
            if chart_type == "line" and numeric_x and chart.get("x_order") != "source":
                indexed_rows.sort(key=lambda item: (_number(item[1].get("x")) is None, _number(item[1].get("x")) if _number(item[1].get("x")) is not None else 0, item[0]))
            for row_index, data_row in indexed_rows:
                x_value, y_value = data_row.get("x"), _number(data_row.get("y"))
                mark_id = f"mark-{_safe(pid)}-{_safe(sid)}-{row_index}"
                source_evidence = data_row.get("evidence") or {}
                y_evidence = source_evidence.get("y") if isinstance(source_evidence, dict) else None
                map_item = {"mark": mark_id, "panel": pid, "series": sid, "row": row_index, "source_row": (y_evidence or {}).get("row") if isinstance(y_evidence, dict) else None, "x": data_row.get("x"), "y": data_row.get("y"), "err": data_row.get("err"), "err_minus": data_row.get("err_minus"), "err_plus": data_row.get("err_plus"), "n": data_row.get("n"), "source": source_evidence}
                if y_value is None or x_value is None:
                    map_item["rendered"] = False
                    map_item["reason"] = "Missing/non-numeric source value; no mark drawn and no zero substituted."
                    data_map.append(map_item)
                    if current_segment:
                        line_segments.append(current_segment)
                        current_segment = []
                    continue
                cx, cy = xpix(x_value), ypix(y_value)
                if chart_type == "bar":
                    count = max(1, len(series_list))
                    spacing = (plot_right - plot_left) / len(categories)
                    bar_width = spacing * 0.76 / count
                    cx += (series_index - (count - 1) / 2) * bar_width
                map_item.update({"rendered": True, "svg_x": round(cx, 3), "svg_y": round(cy, 3)})
                data_map.append(map_item)
                mark_content = []
                if chart_type == "bar":
                    baseline = ypix(min(max(0, y_low), y_high))
                    mark_content.append(_rect(cx - bar_width * 0.43, min(cy, baseline), bar_width * 0.86, abs(baseline - cy), id=mark_id, fill=color, fill_opacity=0.88, stroke=color, stroke_width=0.8))
                else:
                    mark_content.append(_point_shape(mark_id, cx, cy, 4.2 if chart_type == "line" else 5.2, color, shape))
                    if chart_type == "line":
                        current_segment.append((cx, cy, row_index))
                minus, plus = _error_bounds(data_row)
                if data_row.get("err") is not None or data_row.get("err_minus") is not None or data_row.get("err_plus") is not None:
                    top, bottom = ypix(y_value + plus), ypix(y_value - minus)
                    stem_id, top_id, bottom_id = f"error-{mark_id}", f"error-top-{mark_id}", f"error-bottom-{mark_id}"
                    mark_content.append(_line(cx, top, cx, bottom, id=stem_id, stroke=color, stroke_width=1.3))
                    mark_content.append(_line(cx - 4, top, cx + 4, top, id=top_id, stroke=color, stroke_width=1.3))
                    mark_content.append(_line(cx - 4, bottom, cx + 4, bottom, id=bottom_id, stroke=color, stroke_width=1.3))
                    map_item["error_geometry"] = {"minus": minus, "plus": plus, "top": round(top, 3), "bottom": round(bottom, 3), "svg_ids": [stem_id, top_id, bottom_id]}
                builder.add("nodes", f'<g id="group-{mark_id}" data-panel="{esc(pid)}" data-series="{esc(sid)}" data-source-row="{row_index}">' + "".join(mark_content) + "</g>")
            if chart_type == "line":
                if current_segment:
                    line_segments.append(current_segment)
                for segment_index, segment in enumerate(line_segments, 1):
                    if len(segment) >= 2:
                        d = "M " + " L ".join(f"{num(x)} {num(y)}" for x, y, _ in segment)
                        builder.add("edges", _path(d, id=f"series-line-{pid}-{sid}-{segment_index}", fill="none", stroke=color, stroke_width=2.2, stroke_linejoin="round"))
        annotations = panel.get("annotations") if panel.get("annotations") is not None else graph.get("annotations") or []
        for annotation_index, annotation in enumerate(annotations, 1):
            aid = str(annotation.get("id") or f"annotation-{annotation_index}")
            ax, ay = annotation.get("x"), annotation.get("y")
            x = xpix(ax) if ax is not None and ((numeric_x and _number(ax) is not None) or (not numeric_x and str(ax) in categories)) else plot_left + 12
            y = ypix(ay) if _number(ay) is not None else plot_top + 18 + (annotation_index - 1) * 20
            builder.add("annotations", _text(x, y - 9, annotation.get("text", ""), id=f"{_safe(pid)}-{_safe(aid)}", text_anchor="middle", font_size=12, font_weight="bold", fill=annotation.get("color", "#5D6B82")))
        scales.append({"panel": pid, "type": chart_type, "x_scale": "linear" if numeric_x else "category", "x_range": [x_low, x_high] if numeric_x else categories, "x_ticks": x_ticks if numeric_x else categories, "y_range": [y_low, y_high], "y_ticks": y_ticks})
    metadata = {"canvas": {"width": width, "height": height}, "nodes": {}, "overlaps": [], "overflows": overflows, "data_map": data_map, "chart_scales": scales, "renderer": "editable_source_value_chart"}
    return builder.render(), metadata, []
